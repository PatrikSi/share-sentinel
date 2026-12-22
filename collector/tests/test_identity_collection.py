import ctypes
import json
import os
import struct
import sys
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import collector_entrypoint
import identity_contract as contract
import pytest
import share_sentinel_identity as native_cli
import share_sentinel_sharepoint as cli
from identity_snapshot import bundle_records, load_bundle, write_bundle
from share_sentinel_collector import NDJSONWriter
from sharepoint import identities
from sharepoint.auth import GraphTokenContext, TokenAcquisitionError
from sharepoint.graph import GraphClient, GraphRunAttemptBudget
from sharepoint.identities import IdentityCollectionConfig, collect_identity_snapshot
from windows_identity import (
    _token_has_restrictions,
    private_windows_open,
    read_process_token,
    sid_from_buffer,
    token_snapshot,
)


class Response:
    def __init__(self, status, payload, headers=None):
        self.status_code, self.headers, self.raw = status, headers or {}, json.dumps(payload).encode()

    def iter_content(self, chunk_size):
        yield self.raw

    def close(self):
        pass


class Transport:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        return self.responses.pop(0)


def graph(responses, *, scopes=("GroupMember.ReadBasic.All",), max_attempts=1):
    context = GraphTokenContext(
        access_token="synthetic-token-never-record",
        auth_mode="token",
        auth_type="delegated",
        tenant_id=str(uuid.uuid4()),
        client_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        user_principal_name=None,
        scopes=scopes,
        roles=(),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    provider = SimpleNamespace(supports_refresh=False, acquire_token=lambda **kwargs: context)
    transport = Transport(responses)
    client = GraphClient(
        provider,
        session=transport,
        initial_token_context=context,
        sleep=lambda seconds: None,
        max_attempts=max_attempts,
    )
    return client, context, transport


def collect(responses, *, groups=None, config=None, scopes=("GroupMember.ReadBasic.All",), attempts=1, budget=500):
    groups = groups or (str(uuid.uuid4()),)
    config = config or IdentityCollectionConfig(groups=groups)
    client, context, transport = graph(responses, scopes=scopes, max_attempts=attempts)
    result = collect_identity_snapshot(
        client,
        context,
        config,
        run_id=str(uuid.uuid4()),
        attempt_budget=GraphRunAttemptBudget(budget).scoped("identity", config.max_http_attempts),
        collector_version="synthetic-1",
    )
    return result, transport


def member(native, kind="user"):
    return {"id": native, "@odata.type": "#microsoft.graph." + kind}


def test_selected_group_paging_is_get_only_id_type_and_no_token_in_evidence():
    root, user = str(uuid.uuid4()), str(uuid.uuid4())
    responses = [
        Response(
            200,
            {
                "value": [member(user)],
                "@odata.nextLink": f"https://graph.microsoft.com/v1.0/groups/{root}/members?$skiptoken=opaque",
            },
        ),
        Response(200, {"value": []}),
    ]
    result, transport = collect(responses, groups=(root,))
    assert result["end"]["retrieval_state"] == "complete" and result["end"]["semantic_completeness"] == "partial"
    assert result["end"]["node_count"] == 2 and result["end"]["edge_count"] == 1
    assert all(method == "GET" for method, _ in transport.calls)
    assert "$select=id" in transport.calls[0][1]
    assert b"synthetic-token-never-record" not in contract.canonical(result)
    assert "graph_v1_service_principal_membership_omission" in result["end"]["limitations"]


@pytest.mark.parametrize("later", [False, True])
def test_first_page_denial_and_later_denial_have_distinct_coverage(later):
    root, user = str(uuid.uuid4()), str(uuid.uuid4())
    responses = (
        [
            Response(
                200,
                {
                    "value": [member(user)],
                    "@odata.nextLink": f"https://graph.microsoft.com/v1.0/groups/{root}/members?page=2",
                },
            )
        ]
        if later
        else []
    ) + [Response(403, {"error": {"code": "Authorization_RequestDenied"}})]
    result, _ = collect(responses, groups=(root,))
    assert result["end"]["retrieval_state"] == ("partial" if later else "failed")
    assert "membership_permission_or_hidden_access_denied" in result["end"]["limitations"]


@pytest.mark.parametrize(
    "next_link",
    [
        "https://external.invalid/collect",
        "https://graph.microsoft.com/v1.0/users",
        "https://graph.microsoft.com/beta/groups/1/members",
    ],
)
def test_continuation_cannot_change_origin_or_selected_group_path(next_link):
    result, transport = collect([Response(200, {"value": [], "@odata.nextLink": next_link})])
    assert len(transport.calls) == 1
    assert result["end"]["retrieval_state"] == "partial"


def test_nested_cycle_is_recorded_once_and_depth_caps_stop_new_requests():
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    result, transport = collect(
        [Response(200, {"value": [member(b, "group")]}), Response(200, {"value": [member(a, "group")]})], groups=(a,)
    )
    assert len(transport.calls) == 2 and result["end"]["edge_count"] == 2
    config = IdentityCollectionConfig(groups=(a,), max_depth=1)
    result, transport = collect([Response(200, {"value": [member(b, "group")]})], config=config)
    assert len(transport.calls) == 1 and result["end"]["retrieval_state"] == "partial"
    assert "membership_depth_limit" in result["end"]["limitations"]


def test_retry_budget_counts_actual_429_attempts_and_stops():
    result, transport = collect(
        [Response(429, {"error": {"code": "TooManyRequests"}}, {"Retry-After": "0"})] * 2, attempts=5, budget=2
    )
    assert len(transport.calls) == 2
    assert result["end"]["retrieval_state"] == "failed"
    assert "membership_http_attempt_budget_exhausted" in result["end"]["limitations"]


def test_paging_cycle_and_per_group_page_limit_stop_before_next_request():
    root = str(uuid.uuid4())
    url = f"https://graph.microsoft.com/v1.0/groups/{root}/members?$select=id&$top=100"
    result, transport = collect([Response(200, {"value": [], "@odata.nextLink": url})], groups=(root,))
    assert len(transport.calls) == 1 and "pagination_cycle" in result["end"]["limitations"]
    responses = [
        Response(
            200, {"value": [], "@odata.nextLink": f"https://graph.microsoft.com/v1.0/groups/{root}/members?page={page}"}
        )
        for page in range(1, 101)
    ]
    result, transport = collect(responses, groups=(root,))
    assert len(transport.calls) == 100 and "identity_group_page_limit" in result["end"]["limitations"]


def test_deadline_before_first_request_is_not_assessed(monkeypatch):
    ticks = iter([0, 2])
    monkeypatch.setattr(identities.time, "monotonic", lambda: next(ticks))
    root = str(uuid.uuid4())
    result, transport = collect([], config=IdentityCollectionConfig(groups=(root,), max_seconds=1))
    assert not transport.calls and result["end"]["retrieval_state"] == "not_assessed"


def test_retry_wait_cannot_extend_identity_collection_past_its_deadline(monkeypatch):
    monkeypatch.setattr(identities.time, "monotonic", lambda: 0.0)
    root = str(uuid.uuid4())
    client, context, transport = graph(
        [Response(429, {}, {"Retry-After": "2"}), Response(200, {"value": []})], max_attempts=2
    )
    waits = []
    client._sleep = waits.append
    result = collect_identity_snapshot(
        client,
        context,
        IdentityCollectionConfig(groups=(root,), max_seconds=1),
        run_id=str(uuid.uuid4()),
        attempt_budget=GraphRunAttemptBudget(5),
        collector_version="synthetic",
    )
    assert len(transport.calls) == 1 and waits == []
    assert result["end"]["retrieval_state"] == "failed"
    assert "membership_deadline_limit" in result["end"]["limitations"]


def test_cloud_and_tenant_context_cannot_relabel_another_clients_evidence():
    client, context, transport = graph([])
    config = IdentityCollectionConfig(groups=(str(uuid.uuid4()),))
    for changed in [replace(context, cloud="gcc-high"), replace(context, tenant_id=str(uuid.uuid4()))]:
        with pytest.raises(ValueError, match="identity_graph_.*mismatch"):
            collect_identity_snapshot(
                client,
                changed,
                config,
                run_id=str(uuid.uuid4()),
                attempt_budget=GraphRunAttemptBudget(1),
                collector_version="synthetic",
            )
    assert not transport.calls


def test_missing_or_hidden_scopes_do_not_trigger_requests_or_permission_escalation():
    root = str(uuid.uuid4())
    result, transport = collect([], groups=(root,), scopes=("Sites.Read.All",))
    assert not transport.calls and result["end"]["retrieval_state"] == "not_assessed"
    result, transport = collect([], config=IdentityCollectionConfig(groups=(root,), hidden_membership=True))
    assert not transport.calls and "hidden_membership_permission_not_confirmed" in result["end"]["limitations"]
    result, transport = collect([Response(200, {"value": []})], groups=(root,), scopes=("GroupMember.Read.All",))
    assert len(transport.calls) == 1


def test_limits_and_unknown_objects_are_explicit_partial_evidence():
    root = str(uuid.uuid4())
    config = IdentityCollectionConfig(groups=(root,), max_nodes=1)
    result, _ = collect([Response(200, {"value": [member(str(uuid.uuid4()))]})], config=config)
    assert result["end"]["retrieval_state"] == "partial" and result["end"]["omitted_count"] == 1
    assert "identity_node_limit" in result["end"]["limitations"]
    result, _ = collect([Response(200, {"value": [{"id": str(uuid.uuid4())}]})], groups=(root,))
    assert any(node["kind"] == "unknown" for node in result["nodes"])
    assert "membership_object_type_unknown" in result["end"]["limitations"]


def test_cli_membership_scope_is_opt_in_and_hidden_scope_is_never_added():
    defaults = cli.parse_args(["--auth", "interactive", "--client-id", str(uuid.uuid4())])
    root = str(uuid.uuid4())
    selected = cli.parse_args(["--auth", "interactive", "--client-id", str(uuid.uuid4()), "--identity-group", root])
    assert "GroupMember.ReadBasic.All" not in " ".join(cli._build_auth_provider(defaults).scopes)
    scopes = cli._build_auth_provider(selected).scopes
    assert any(value.endswith("/GroupMember.ReadBasic.All") for value in scopes)
    assert all("Member.Read.Hidden" not in value for value in scopes)
    with pytest.raises(TokenAcquisitionError):
        cli.parse_args(["--auth", "token", "--identity-group", root, "--identity-group", root])
    with pytest.raises(TokenAcquisitionError):
        cli.parse_args(["--auth", "token", "--identity-hidden-membership"])


def test_identity_dispatch_preserves_explicit_mode_and_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(collector_entrypoint.sys, "argv", ["collector", "identity", "--help"])
    monkeypatch.setattr(collector_entrypoint.os, "execv", lambda executable, arguments: calls.append(arguments))
    collector_entrypoint.main()
    assert calls[0][1].endswith("share_sentinel_identity.py") and calls[0][2:] == ["--help"]


def token_bundle():
    return token_snapshot(
        collector_version="synthetic-1",
        read_token=lambda: {
            "user_sid": "S-1-5-21-1-2-3-1001",
            "machine_guid": str(uuid.uuid4()),
            "has_been_filtered": False,
            "groups": [("S-1-5-32-544", 0x10), ("S-1-1-0", 0x4)],
        },
    )[0]


def test_windows_import_preserves_source_clock_stable_issuer_and_deny_only(tmp_path):
    tmp_path.chmod(0o700)
    bundle = token_bundle()
    path = tmp_path / "snapshot.json"
    extra = {}
    if os.name == "nt":
        owner = read_process_token()["user_sid"]
        extra["private_open"] = lambda target: private_windows_open(target, owner)
    write_bundle(path, bundle, **extra)
    target_run = str(uuid.uuid4())
    imported = load_bundle(path, run_id=target_run)
    assert imported["header"]["as_of"] == bundle["header"]["as_of"]
    assert all(row["run_id"] == target_run for row in bundle_records(imported))
    assert any(row["attributes"]["deny_only"] for row in imported["edges"])
    assert "source_export_sha256" in imported["header"]["provenance"]
    with pytest.raises(FileExistsError):
        write_bundle(path, bundle, **extra)
    link = tmp_path / "link.json"
    try:
        link.symlink_to(path)
    except OSError:
        pass  # Windows symlink creation may require privileges, import tested below.
    else:
        with pytest.raises(ValueError, match="link_rejected"):
            load_bundle(link, run_id=target_run)


@pytest.mark.parametrize(
    "mutation", ["count", "cross_snapshot", "duplicate", "secret", "url", "missing_parent", "duplicate_json"]
)
def test_import_rejects_malformed_or_ambiguous_evidence(tmp_path, mutation):
    bundle = token_bundle()
    if mutation == "count":
        bundle["end"]["edge_count"] += 1
    elif mutation == "cross_snapshot":
        bundle["nodes"][0]["snapshot_id"] = str(uuid.uuid4())
    elif mutation == "duplicate":
        bundle["nodes"].append(bundle["nodes"][0])
    elif mutation == "secret":
        bundle["header"]["provenance"]["access_token"] = "synthetic"
    elif mutation == "url":
        bundle["header"]["provenance"]["reference"] = "source https://user:synthetic@example.invalid/?sig=synthetic"
    elif mutation == "missing_parent":
        bundle["edges"][0]["parent_key"] = "f" * 64
    path = tmp_path / "input.json"
    path.write_bytes(
        b'{"contract":"one","contract":"two"}' if mutation == "duplicate_json" else contract.canonical(bundle)
    )
    with pytest.raises(ValueError):
        load_bundle(path, run_id=str(uuid.uuid4()))


def test_ndjson_writer_preserves_identity_records_and_compact_refuses(tmp_path):
    bundle = token_bundle()
    path = tmp_path / "evidence.ndjson"
    writer = NDJSONWriter(str(path), False)
    for row in bundle_records(bundle):
        writer.emit(row)
    writer.close()
    assert [json.loads(row)["type"] for row in path.read_text().splitlines()] == [
        row["type"] for row in bundle_records(bundle)
    ]
    compact = NDJSONWriter(str(tmp_path / "evidence.json"), False)
    with pytest.raises(ValueError, match="requires NDJSON"):
        compact.emit(bundle["header"])
    with pytest.raises(OSError):
        compact.close(keep_output=False)


@pytest.mark.parametrize(
    "length, raw, expected",
    [(1, 0x5A5A5A00, False), (1, 0x5A5A5A01, True), (4, 0, False), (4, 0x100, True)],
)
def test_native_token_restriction_uses_only_returned_bytes(length, raw, expected):
    from ctypes import wintypes

    handle = object()

    def query(token, kind, output, capacity, returned):
        assert token is handle and kind == 21
        assert capacity == 4 and ctypes.cast(output, ctypes.c_void_p).value % 4 == 0
        ctypes.cast(output, ctypes.POINTER(ctypes.c_uint32)).contents.value = raw
        ctypes.cast(returned, ctypes.POINTER(wintypes.DWORD)).contents.value = length
        return True

    assert _token_has_restrictions(query, handle) is expected


@pytest.mark.parametrize("length", [0, 2, 3, 5])
def test_native_token_restriction_rejects_unexpected_lengths(length):
    from ctypes import wintypes

    def query(token, kind, output, capacity, returned):
        ctypes.cast(returned, ctypes.POINTER(wintypes.DWORD)).contents.value = length
        return True

    with pytest.raises(ValueError, match="native_token_restriction_buffer_invalid"):
        _token_has_restrictions(query, object())


def test_native_token_restriction_query_failure_does_not_imply_unfiltered():
    with pytest.raises(ValueError, match="native_token_query_failed"):
        _token_has_restrictions(lambda *args: False, object())


def test_native_sid_buffer_parser_bounds_actual_pointer_reads():
    raw = bytes([1, 2]) + (5).to_bytes(6, "big") + struct.pack("<II", 32, 544)
    buffer = ctypes.create_string_buffer(raw)
    start = ctypes.addressof(buffer)
    assert sid_from_buffer(start, start, len(raw)) == "S-1-5-32-544"
    with pytest.raises(ValueError, match="pointer_invalid"):
        sid_from_buffer(start - 1, start, len(raw))
    with pytest.raises(ValueError, match="bounds_invalid"):
        sid_from_buffer(start, start, len(raw) - 1)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses the native platform test")
def test_native_exporter_reports_platform_limit_without_output(tmp_path):
    with pytest.raises(ValueError, match="requires_windows"):
        read_process_token()
    output = tmp_path / "native.json"
    assert native_cli.main(["--output", str(output)]) == 2
    assert not output.exists()


@pytest.mark.parametrize(
    "drive_type,filesystem_flags,error", [(4, 8, "local_writable_drive"), (3, 0, "persistent_acls")]
)
def test_windows_private_export_rejects_network_or_non_acl_volume_before_create(
    tmp_path, monkeypatch, drive_type, filesystem_flags, error
):
    class Function:
        def __init__(self, callback):
            self.callback = callback

        def __call__(self, *args):
            return self.callback(*args)

    def volume(path, output, length):
        output.value = "C:\\"
        return True

    def information(*args):
        args[5]._obj.value = filesystem_flags
        return True

    kernel = SimpleNamespace(
        GetVolumePathNameW=Function(volume),
        GetDriveTypeW=Function(lambda root: drive_type),
        GetVolumeInformationW=Function(information),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace())
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kwargs: kernel, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError, match=error):
        private_windows_open(tmp_path / "new.json", "S-1-5-21-1-2-3-1001")
    assert not (tmp_path / "new.json").exists()


def mock_windows_export(monkeypatch, *, target="local", conversion_failure=False, deletion="ok", close=True):
    class Calls(list):
        pass

    calls = Calls()
    guid_path = "\\\\?\\Volume{11111111-1111-4111-8111-111111111111}\\private\\new.tmp"

    class Function:
        def __init__(self, callback):
            self.callback = callback

        def __call__(self, *args):
            return self.callback(*args)

    def parent(path, output, size):
        calls.append("parent_path")
        output.value = "C:\\"
        return True

    def drive(root):
        calls.append("parent_drive" if root == "C:\\" else "actual_drive")
        return 4 if target == "remote_drive" and root != "C:\\" else 3

    def flags(*args):
        calls.append("parent_flags")
        args[5]._obj.value = 8
        return True

    def descriptor(sddl, revision, output, size):
        calls.append("dacl")
        assert sddl.startswith("D:P(A;;FA;;;SY)")
        output._obj.value = 202
        return True

    def create(path, access, share, attributes, disposition, flags, template):
        calls.append("create")
        calls.access = access
        assert not share and disposition == 1
        assert attributes._obj.descriptor == 202
        return 101

    def actual_path(handle, output, size, mode):
        calls.append("handle_path")
        assert handle == 101 and mode == 1
        output.value = (
            "\\\\?\\UNC\\synthetic.invalid\\share\\new.tmp"
            if target == "unc"
            else "\\\\.\\Device\\synthetic"
            if target == "device"
            else guid_path
        )
        return 0 if target == "no_guid" else len(output.value)

    def actual_flags(*args):
        calls.append("actual_flags")
        assert args[0] == 101
        args[5]._obj.value = 0 if target == "non_acl" else 8
        return target != "volume_query_failed"

    def delete(handle, kind, value, size):
        calls.append("delete")
        assert handle == 101 and kind == 4 and value._obj.delete_file == 1 and size == 1
        if deletion == "raises":
            raise OSError("synthetic sensitive cleanup detail")
        return deletion != "fails"

    def close_handle(handle):
        calls.append("close")
        assert handle == 101
        return close

    def free(pointer):
        calls.append("free")
        assert pointer.value == 202

    def convert(handle, flags):
        calls.append("crt")
        assert handle == 101
        if conversion_failure:
            raise OSError("synthetic sensitive conversion detail")
        return 42

    kernel = SimpleNamespace(
        GetVolumePathNameW=Function(parent),
        GetDriveTypeW=Function(drive),
        GetVolumeInformationW=Function(flags),
        GetFinalPathNameByHandleW=Function(actual_path),
        GetVolumeInformationByHandleW=Function(actual_flags),
        SetFileInformationByHandle=Function(delete),
        CreateFileW=Function(create),
        CloseHandle=Function(close_handle),
        LocalFree=Function(free),
    )
    security = SimpleNamespace(ConvertStringSecurityDescriptorToSecurityDescriptorW=Function(descriptor))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=convert))
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, **kwargs: kernel if name == "kernel32" else security, raising=False
    )
    monkeypatch.setattr(sys, "platform", "win32")
    return calls


def test_opened_handle_is_verified_before_crt_conversion_or_any_data_write(tmp_path, monkeypatch):
    calls = mock_windows_export(monkeypatch)
    assert private_windows_open(tmp_path / "new.tmp", "S-1-5-21-1-2-3-1001") == 42
    assert calls.access & 0x10000 and calls.access & 0x80
    assert calls == [
        "parent_path",
        "parent_drive",
        "parent_flags",
        "dacl",
        "create",
        "handle_path",
        "actual_drive",
        "actual_flags",
        "crt",
        "free",
    ]


@pytest.mark.parametrize("target", ["unc", "device", "no_guid", "remote_drive", "non_acl", "volume_query_failed"])
def test_opened_handle_rejects_reparse_or_nonlocal_target_before_crt_and_deletes_empty_owned_file(
    tmp_path, monkeypatch, target
):
    calls = mock_windows_export(monkeypatch, target=target)
    with pytest.raises(ValueError):
        private_windows_open(tmp_path / "new.tmp", "S-1-5-21-1-2-3-1001")
    assert "create" in calls and "crt" not in calls and calls[-3:] == ["delete", "close", "free"]


def test_opened_handle_conversion_failure_deletes_empty_target_by_handle(tmp_path, monkeypatch):
    calls = mock_windows_export(monkeypatch, conversion_failure=True)
    with pytest.raises(OSError, match="synthetic sensitive conversion"):
        private_windows_open(tmp_path / "new.tmp", "S-1-5-21-1-2-3-1001")
    assert calls[-4:] == ["crt", "delete", "close", "free"]


@pytest.mark.parametrize("deletion,close", [("fails", True), ("raises", True), ("ok", False)])
def test_opened_handle_cleanup_failure_is_static_and_still_closes_handle(tmp_path, monkeypatch, deletion, close):
    calls = mock_windows_export(monkeypatch, target="unc", deletion=deletion, close=close)
    with pytest.raises(ValueError, match="^windows_export_empty_target_cleanup_incomplete$"):
        private_windows_open(tmp_path / "new.tmp", "S-1-5-21-1-2-3-1001")
    assert calls[-3:] == ["delete", "close", "free"]


def test_native_cli_reports_cleanup_incomplete_without_path_or_native_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(native_cli, "token_snapshot", lambda **kwargs: (token_bundle(), "S-1-5-21-1-2-3-1001"))

    def fail(*args, **kwargs):
        raise ValueError("windows_export_empty_target_cleanup_incomplete")

    monkeypatch.setattr(native_cli, "write_bundle", fail)
    output = tmp_path / "private-sensitive-name.json"
    assert native_cli.main(["--output", str(output)]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["error_code"] == "WINDOWS_IDENTITY_EXPORT_CLEANUP_INCOMPLETE"
    assert "Inspect the selected directory" in result["message"] and str(output) not in json.dumps(result)


@pytest.mark.skipif(sys.platform != "win32", reason="Requires the actual native Windows token/ACL APIs; no WAM/network")
def test_native_windows_process_token_and_private_export(tmp_path):
    output = tmp_path / "native-token.json"
    assert native_cli.main(["--output", str(output)]) == 0
    imported = load_bundle(output, run_id=str(uuid.uuid4()))
    assert imported["header"]["scope_kind"] == "windows_token"
    assert imported["end"]["semantic_completeness"] == "partial"
    assert "local_process_token_is_not_remote_smb_token" in imported["end"]["limitations"]
    # Verify the actual filesystem ACL, not POSIX chmod emulation on Windows.
    from ctypes import wintypes

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    security.GetNamedSecurityInfoW.restype = wintypes.DWORD
    security.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    security.GetSecurityDescriptorControl.restype = wintypes.BOOL
    security.GetSecurityDescriptorLength.argtypes = [ctypes.c_void_p]
    security.GetSecurityDescriptorLength.restype = wintypes.DWORD
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    acl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    assert (
        security.GetNamedSecurityInfoW(str(output), 1, 4, None, None, ctypes.byref(acl), None, ctypes.byref(descriptor))
        == 0
    )
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        assert security.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision))
        assert control.value & 0x1000  # SE_DACL_PROTECTED.
        size = security.GetSecurityDescriptorLength(descriptor)
        assert descriptor.value <= acl.value < descriptor.value + size <= descriptor.value + 65536
        acl_header = ctypes.string_at(acl.value, 8)
        acl_size, count = struct.unpack_from("<HH", acl_header, 2)
        assert count == 2 and acl.value + acl_size <= descriptor.value + size
        cursor, trustees = acl.value + 8, set()
        for _ in range(count):
            ace_type, flags, ace_size = struct.unpack("<BBH", ctypes.string_at(cursor, 4))
            assert ace_type == 0 and not flags and 8 <= ace_size <= acl.value + acl_size - cursor
            assert struct.unpack("<I", ctypes.string_at(cursor + 4, 4))[0] == 0x1F01FF
            trustees.add(sid_from_buffer(cursor + 8, cursor, ace_size))
            cursor += ace_size
        assert trustees == {"S-1-5-18", read_process_token()["user_sid"]}
    finally:
        kernel.LocalFree(descriptor)
