import uuid
from copy import deepcopy
from pathlib import Path

import pytest
from app import identity_contract as contract


def header():
    return {
        "type": "identity_snapshot",
        "contract": contract.CONTRACT,
        "run_id": str(uuid.uuid4()),
        "snapshot_id": str(uuid.uuid4()),
        "provider": "entra_id",
        "issuer": {"namespace": "entra_tenant", "id": "11111111-1111-4111-8111-111111111111", "cloud": "global"},
        "scope_kind": "selected_groups",
        "roots": [{"native_id": "22222222-2222-4222-8222-222222222222"}],
        "started_at": "2026-12-20T00:00:00Z",
        "as_of": "2026-12-20T00:00:00Z",
        "expires_at": "2026-12-21T00:00:00Z",
        "provenance": {
            "method": "graph_groups_members_v1",
            "collector": "synthetic",
            "collector_version": "1.0.0",
            "consistency": "non_transactional_listing",
        },
    }


def node(raw_header, **changes):
    value = {
        "type": "identity_node",
        "contract": contract.CONTRACT,
        "run_id": raw_header["run_id"],
        "snapshot_id": raw_header["snapshot_id"],
        "identity": {"native_id": raw_header["roots"][0]["native_id"]},
        "kind": "group",
    }
    value.update(changes)
    return value


def test_identical_contract_in_all_component_build_contexts():
    root = Path(__file__).parents[2]
    assert (root / "api/app/identity_contract.py").read_bytes() == (
        root / "worker/worker/identity_contract.py"
    ).read_bytes()
    assert (root / "api/app/identity_contract.py").read_bytes() == (
        root / "collector/identity_contract.py"
    ).read_bytes()


def test_consumer_identity_key_ignores_names_and_producer_key():
    raw = header()
    normalized = contract.normalize_header(raw)
    first = contract.normalize_node(node(raw, display_name="First name"), normalized)
    changed = node(raw, display_name="Unrelated name")
    changed["identity"]["identity_key"] = "0" * 64
    second = contract.normalize_node(changed, normalized)
    assert first["identity_key"] == second["identity_key"]
    assert first["display_name"] != second["display_name"]


def test_tenant_cloud_native_identity_and_issuer_remain_distinct():
    raw = header()
    first = contract.normalize_header(raw)["root_keys"][0]
    for field, value in [("cloud", "gcc-high"), ("id", str(uuid.uuid4()))]:
        altered = deepcopy(raw)
        altered["issuer"][field] = value
        assert first != contract.normalize_header(altered)["root_keys"][0]
    normalized = contract.normalize_header(raw)
    other = node(raw)
    other["identity"]["issuer"] = {**raw["issuer"], "id": str(uuid.uuid4())}
    with pytest.raises(ValueError, match="cross_tenant"):
        contract.normalize_node(other, normalized)


@pytest.mark.parametrize(
    "mutation",
    ["unknown", "secret", "deep", "large", "naive", "backwards", "expiry", "provider", "scope", "method", "surrogate"],
)
def test_header_strict_bounds_metadata_and_time_contract(mutation):
    raw = header()
    if mutation == "unknown":
        raw["command"] = "run"
    elif mutation == "secret":
        raw["provenance"]["access_token"] = "synthetic"
    elif mutation == "deep":
        raw["provenance"]["nested"] = {"a": {"b": {"c": {"d": "x"}}}}
    elif mutation == "large":
        raw["provenance"]["value"] = "x" * 65537
    elif mutation == "naive":
        raw["as_of"] = "2026-12-20T00:00:00"
    elif mutation == "backwards":
        raw["as_of"] = "2026-12-19T00:00:00Z"
    elif mutation == "expiry":
        raw["expires_at"] = "2027-01-20T00:00:00Z"
    elif mutation == "provider":
        raw["provider"] = []
    elif mutation == "scope":
        raw["scope_kind"] = []
    elif mutation == "method":
        raw["provenance"]["method"] = []
    else:
        raw["provenance"]["collector"] = "bad\ud800"
    with pytest.raises(ValueError):
        contract.normalize_header(raw)


def test_extreme_valid_dates_fail_closed_without_overflow():
    raw = header()
    raw.update(started_at="9999-12-31T23:59:58Z", as_of="9999-12-31T23:59:58Z", expires_at="9999-12-31T23:59:59Z")
    assert contract.normalize_header(raw)["as_of"] == "9999-12-31T23:59:58+00:00"


@pytest.mark.parametrize(
    "value",
    [
        "https://user:SYNTHETIC_PASS@example.invalid/",
        "https://example.invalid/?access_token=synthetic",
        "https://example.invalid/#synthetic-token",
        "source https://example.invalid/path?sig=synthetic",
        "//user:synthetic@example.invalid/",
        "source \\\\synthetic.invalid\\share",
        "https://example.invalid/ordinary-documentation",
    ],
)
@pytest.mark.parametrize("nested", [False, True])
def test_provenance_rejects_url_values_without_echoing_source_or_credentials(value, nested):
    raw = header()
    raw["provenance"]["reference"] = {"values": [value]} if nested else value
    with pytest.raises(ValueError) as failure:
        contract.normalize_header(raw)
    assert str(failure.value) == "identity_url_metadata_rejected"


def test_provenance_accepts_bounded_plain_ids_versions_and_source_descriptions():
    raw = header()
    raw["provenance"].update(
        reference={"version": "2.0.0+build.17", "native_id": "S-1-5-21-1-2-3-1001"},
        evidence=["11111111-1111-4111-8111-111111111111", "selected-group GET observation"],
    )
    assert contract.normalize_header(raw)["provenance"]["reference"]["version"] == "2.0.0+build.17"


def test_windows_sid_does_not_infer_domainhood_from_local_sam_syntax():
    raw = header()
    raw.update(
        provider="windows_sid",
        issuer={"namespace": "windows_machine_guid", "id": str(uuid.uuid4())},
        scope_kind="windows_token",
        roots=[{"native_id": "s-1-5-21-1-2-3-01001"}],
    )
    normalized = contract.normalize_header(raw)
    identity = normalized["roots"][0]
    assert identity["native_id"] == "S-1-5-21-1-2-3-1001"
    assert identity["issuer"]["namespace"] == "windows_machine_guid"
    other = deepcopy(raw)
    other["issuer"]["id"] = str(uuid.uuid4())
    assert normalized["root_keys"] != contract.normalize_header(other)["root_keys"]
    native_node = node(
        raw,
        identity={
            "native_id": "S-1-5-21-1-2-3-1001",
            "issuer": {"namespace": "windows_domain_sid", "id": "S-1-5-21-1-2-3"},
        },
        kind="user",
    )
    with pytest.raises(ValueError, match="token_scope_issuer_mismatch"):
        contract.normalize_node(native_node, normalized)
    directory = deepcopy(raw)
    directory.update(
        scope_kind="windows_directory_import", issuer={"namespace": "windows_domain_sid", "id": "S-1-5-21-1-2-3"}
    )
    explicit = contract.normalize_header(directory)
    assert explicit["roots"][0]["issuer"]["namespace"] == "windows_domain_sid"
    directory["issuer"]["id"] = "S-1-5-21-4-5-6"
    with pytest.raises(ValueError, match="sid_issuer_mismatch"):
        contract.normalize_header(directory)
    # Built-in group SID meanings remain machine/server scoped.
    raw["roots"] = other["roots"] = [{"native_id": "S-1-5-32-544"}]
    assert contract.normalize_header(raw)["root_keys"] != contract.normalize_header(other)["root_keys"]


@pytest.mark.parametrize(
    "sid", ["S-1-5-21--1", "S-2-5-1", "S-1-281474976710656-1", "S-1-5-4294967296", "S-1-5-" + "-".join(["1"] * 16)]
)
def test_windows_sid_limits(sid):
    with pytest.raises(ValueError):
        contract.sid(sid)


def test_end_counts_types_and_collection_interval_are_bounded():
    raw = header()
    normalized = contract.normalize_header(raw)
    value = {
        "type": "identity_snapshot_end",
        "contract": contract.CONTRACT,
        "run_id": raw["run_id"],
        "snapshot_id": raw["snapshot_id"],
        "completed_at": "2026-12-20T00:01:00Z",
        "node_count": 1,
        "edge_count": 0,
        "retrieval_state": "complete",
        "semantic_completeness": "partial",
    }
    assert contract.normalize_end(value, normalized)["node_count"] == 1
    for changed in [
        {"node_count": True},
        {"edge_count": 10001},
        {"completed_at": "2026-12-22T00:00:00Z"},
        {"retrieval_state": []},
    ]:
        with pytest.raises(ValueError):
            contract.normalize_end({**value, **changed}, normalized)


def test_token_edges_require_explicit_enabled_and_deny_only_attributes():
    raw = header()
    raw.update(
        provider="windows_sid",
        issuer={"namespace": "windows_machine_guid", "id": str(uuid.uuid4())},
        scope_kind="windows_token",
        roots=[{"native_id": "S-1-5-21-1-2-3-1001"}],
    )
    normalized = contract.normalize_header(raw)
    value = {
        "type": "membership_edge",
        "contract": contract.CONTRACT,
        "run_id": raw["run_id"],
        "snapshot_id": raw["snapshot_id"],
        "parent_key": "a" * 64,
        "member_key": "b" * 64,
        "semantics": "token_observed",
    }
    with pytest.raises(ValueError, match="attributes_required"):
        contract.normalize_edge(value, normalized)
    edge = contract.normalize_edge({**value, "attributes": {"enabled": False, "deny_only": True}}, normalized)
    assert edge["attributes"]["deny_only"]
    with pytest.raises(ValueError, match="contradictory"):
        contract.normalize_edge({**value, "attributes": {"enabled": True, "deny_only": True}}, normalized)
