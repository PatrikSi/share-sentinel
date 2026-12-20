"""Bounded graph, hostile stored evidence, pagination and ACL joins."""

import uuid

import pytest
from app import identity_contract as contract
from app.identity_models import IdentitySnapshot, IdentitySnapshotNode
from app.models import (
    AuditEvent,
    Endpoint,
    PermissionAssessment,
    PermissionEntry,
    PermissionPrincipal,
    Resource,
    ScanRun,
)
from app.routers import identity_snapshots
from app.services import identity_evidence as service
from sqlalchemy import event, select
from test_identity_api_postgres import (
    SERVER_GUID,
    explanation,
    path,
    request_identity,
    seed_permission,
    seed_snapshot,
)

pytest_plugins = ["security_contract_support"]


@pytest.fixture
def identity_data(security_data):
    security_data.app.include_router(identity_snapshots.router)
    return security_data


def edge(parent, member):
    body = {"parent_key": parent, "member_key": member, "semantics": "direct_membership"}
    return {**body, "edge_key": contract.fingerprint(body), "attributes": {}}


def test_breadth_first_path_budget_is_shared_across_principals_and_queue_is_bounded():
    layers = [["subject"], *[[f"layer-{depth}-{index}" for index in range(4)] for depth in range(7)]]
    edges = [
        edge(parent, member)
        for previous, following in zip(layers, layers[1:])
        for member in previous
        for parent in following
    ]
    budget = [service.MAX_ANALYSIS_STATES]
    paths, reasons = service._find_paths(edges, "subject", "absent", budget=budget)
    assert paths == [] and budget == [0]
    assert "membership_analysis_state_limit_reached" in reasons
    assert "membership_frontier_limit_reached" in reasons
    # A second ACL principal does not receive another1000 states.
    paths, reasons = service._find_paths([edge("target", "subject")], "subject", "target", budget=budget)
    assert paths == [] and reasons == ["membership_analysis_state_limit_reached"]


def test_nonzero_paths_depth_and_total_path_caps_are_explicit():
    assert service._find_paths([], "subject", "subject") == ([], [])
    paths, reasons = service._find_paths([edge("subject", "subject")], "subject", "subject")
    assert paths[0]["edge_keys"] and "membership_cycle_observed" in reasons
    diamond = [
        value
        for index in range(20)
        for value in [edge(f"middle-{index}", "subject"), edge("target", f"middle-{index}")]
    ]
    paths, reasons = service._find_paths(diamond, "subject", "target")
    assert len(paths) == 10 and "membership_path_limit_reached" in reasons
    deep = [edge(str(index + 1), str(index)) for index in range(9)]
    paths, reasons = service._find_paths(deep, "0", "9")
    assert paths == [] and reasons == ["membership_depth_limit_reached"]


def test_actual_consumer_large_frontier_is_bounded_to1000_edges_before_analysis(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data, graph=False, extra_parents=1001)
    headers = data.credential("viewer")
    statements = []

    def observe(_connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "identity_membership_edges" in statement and statement.lstrip().startswith("SELECT"):
            statements.append(statement)

    event.listen(data.engine, "before_cursor_execute", observe)
    try:
        with data.client() as api:
            response = request_identity(api, data, snapshot, "paths", headers)
    finally:
        event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 200 and response.json()["visited_edges"] == 1000, response.text
    assert len(statements) == 1 and "LIMIT" in statements[0]
    assert response.json()["state"] == "unknown" and response.json()["truncated"]
    assert "membership_edge_limit_reached" in response.json()["limitations"]
    assert response.json()["analysis_states"] <= 1000


def test_token_disabled_and_deny_only_attributes_survive_paths_without_allow_promotion(identity_data):
    data = identity_data
    snapshot = seed_snapshot(
        data,
        provider="windows_sid",
        scope="windows_token",
        restricted=True,
        issuer={"namespace": "windows_machine_guid", "id": SERVER_GUID},
    )
    with data.client() as api:
        response = request_identity(api, data, snapshot, "paths", data.credential("viewer"))
    assert response.status_code == 200 and response.json()["state"] == "observed_path"
    result = response.json()
    assert result["effective_decision"] == "unknown"
    assert result["paths"][0]["token_attributes_restrict_allow"]
    assert result["paths"][0]["edges"][0]["attributes"] == {"enabled": False, "deny_only": True}


@pytest.mark.parametrize(
    "corruption", ["header-hash", "provenance-url", "issuer", "scope", "header-roots", "node-attributes", "node-key"]
)
def test_inconsistent_or_hostile_stored_json_fails_without_echo_or_success_audit(identity_data, corruption):
    data = identity_data
    snapshot = seed_snapshot(data)
    headers = data.credential("viewer")
    canary = "SYNTHETIC_PRIVATE_IDENTITY_CANARY"
    with data.factory.begin() as db:
        row = db.get(IdentitySnapshot, snapshot.id)
        if corruption in {"header-hash", "provenance-url", "issuer", "scope", "header-roots"}:
            header = dict(row.header)
            if corruption == "provenance-url":
                header["provenance"] = {**header["provenance"], "source": f"https://user:{canary}@example.invalid/"}
            elif corruption == "scope":
                header["scope_kind"] = "unsupported-scope"
            elif corruption == "header-roots":
                header["root_keys"] = ["a" * 64]
            else:
                header["issuer"] = {"namespace": "entra_tenant", "id": canary, "cloud": "global"}
            row.header = header
            if corruption != "header-hash":
                row.header_sha256 = contract.fingerprint(header)
        else:
            node = db.get(IdentitySnapshotNode, {"snapshot_id": snapshot.id, "identity_key": snapshot.user})
            if corruption == "node-key":
                node.native_id = str(uuid.uuid4())
            else:
                node.payload = {**node.payload, "attributes": {"enabled": canary * 30}}
    with data.client() as api:
        response = request_identity(api, data, snapshot, "nodes", headers)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "IDENTITY_EVIDENCE_INVALID"
    assert canary not in response.text and "items" not in response.json()
    with data.factory() as db:
        assert db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all() == []


@pytest.mark.parametrize("boundary", ["entry-run", "assessment-run", "principal-run", "resource-endpoint"])
def test_each_acl_join_independently_requires_the_run_owner(identity_data, boundary):
    data = identity_data
    snapshot = seed_snapshot(data)
    principal_id, assessment_id, entry_id = seed_permission(data, snapshot)
    with data.factory.begin() as db:
        if boundary == "entry-run":
            db.get(PermissionEntry, entry_id).run_id = data.b.run
        elif boundary == "assessment-run":
            db.get(PermissionAssessment, assessment_id).run_id = data.b.run
        elif boundary == "principal-run":
            db.get(PermissionPrincipal, principal_id).run_id = data.b.run
        else:
            db.get(Resource, data.a.resource).endpoint_id = db.scalar(
                select(Endpoint.id).where(Endpoint.run_id == data.b.run)
            )
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200 and response.json()["effective_decision"] == "unknown"
    assert response.json()["bindings"] == response.json()["direct_entries"] == []
    assert "FOREIGN_PRIVATE" not in response.text


@pytest.mark.parametrize("kind", ["nodes", "edges", "list"])
def test_page_cursors_expire_and_cannot_cross_operation_filter_or_artifact(identity_data, monkeypatch, kind):
    data = identity_data
    snapshot = seed_snapshot(data)
    if kind == "list":
        seed_snapshot(data)
    headers = data.credential("viewer")
    endpoint = (
        f"/projects/{data.a.project}/runs/{data.a.run}/identity-snapshots"
        if kind == "list"
        else path(data, snapshot, "/" + kind)
    )
    with data.client() as api:
        first = api.get(endpoint, headers=headers, params={"limit": 1})
        assert first.status_code == 200 and first.json()["next_cursor"]
        cursor = first.json()["next_cursor"]
        other = path(data, snapshot, "/edges" if kind != "edges" else "/nodes")
        rejected = api.get(other, headers=headers, params={"cursor": cursor})
        assert rejected.status_code == 400
        if kind == "edges":
            filtered = api.get(endpoint, headers=headers, params={"cursor": cursor, "parent_key": snapshot.group})
            assert filtered.status_code == 400

        with monkeypatch.context() as patch:
            patch.setattr(service, "CURSOR_TTL_SECONDS", -1)
            expired_cursor = api.get(endpoint, headers=headers, params={"limit": 1}).json()["next_cursor"]
        expired = api.get(endpoint, headers=headers, params={"cursor": expired_cursor})
        assert expired.status_code == 400 and expired.json()["detail"]["code"] == "IDENTITY_CURSOR_INVALID"
        with data.factory.begin() as db:
            db.get(ScanRun, data.a.run).artifact_key = "synthetic/reuploaded.ndjson"
        changed = api.get(endpoint, headers=headers, params={"cursor": cursor})
        assert changed.status_code == 400


@pytest.mark.parametrize(
    ("suffix", "params"),
    [
        ("/nodes", {"limit": 201}),
        ("/nodes", {"limit": 0}),
        ("/nodes", {"kind": "admin"}),
        ("/edges", {"parent_key": "f" * 63}),
        ("/edges", {"member_key": "G" * 64}),
        ("/nodes", {"cursor": "x" * 2049}),
        ("/membership-paths", {"subject_key": "x", "group_key": "b" * 64}),
    ],
)
def test_query_grammar_is_bounded_by_router_before_analysis(identity_data, suffix, params):
    data = identity_data
    snapshot = seed_snapshot(data)
    with data.client() as api:
        response = api.get(path(data, snapshot, suffix), headers=data.credential("viewer"), params=params)
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize(
    ("setting", "value", "status", "code"),
    [
        ("MAX_RESPONSE_BYTES", 200, 413, "IDENTITY_RESPONSE_LIMIT"),
        ("ANALYSIS_SECONDS", -1, 503, "IDENTITY_ANALYSIS_DEADLINE"),
    ],
)
def test_configured_output_or_deadline_guard_never_returns_partial_success(
    identity_data, monkeypatch, setting, value, status, code
):
    data = identity_data
    snapshot = seed_snapshot(data)
    headers = data.credential("viewer")
    monkeypatch.setattr(service, setting, value)
    with data.client() as api:
        response = request_identity(api, data, snapshot, "nodes", headers)
    assert response.status_code == status and response.json()["detail"]["code"] == code
    assert "items" not in response.json()
    with data.factory() as db:
        assert db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all() == []


def test_paged_lists_preserve_stable_order_without_omitting_or_duplicating_evidence(identity_data):
    data = identity_data
    snapshots = [seed_snapshot(data) for _ in range(4)]
    headers = data.credential("viewer")
    with data.client() as api:
        for endpoint, field, expected in [
            (
                f"/projects/{data.a.project}/runs/{data.a.run}/identity-snapshots",
                "id",
                sorted(str(value.id) for value in snapshots),
            ),
            (
                path(data, snapshots[0], "/nodes"),
                "identity_key",
                sorted([snapshots[0].user, snapshots[0].nested, snapshots[0].group]),
            ),
        ]:
            seen, cursor = [], None
            while True:
                result = api.get(
                    endpoint, headers=headers, params={"limit": 1, **({"cursor": cursor} if cursor else {})}
                )
                assert result.status_code == 200
                body = result.json()
                seen.extend(row[field] for row in body["items"])
                assert body["truncated"] == bool(body["next_cursor"])
                cursor = body["next_cursor"]
                if cursor is None:
                    break
            assert seen == expected


@pytest.mark.parametrize("large_rights", [False, True])
def test_matching_entry_count_and_byte_caps_are_explicit(identity_data, large_rights):
    data = identity_data
    snapshot = seed_snapshot(data)
    principal_id, assessment_id, _ = seed_permission(data, snapshot)
    with data.factory.begin() as db:
        db.add_all(
            PermissionEntry(
                run_id=data.a.run,
                assessment_id=assessment_id,
                principal_id=principal_id,
                entry_key=contract.fingerprint(["synthetic-entry", index]),
                entry_kind="grant",
                entry_effect="allow",
                inherited_state="explicit",
                normalized_rights=["x" * 128 for _ in range(32)] if large_rights else ["read"],
                evidence_hash="e" * 64,
                provider_details={},
            )
            for index in range(201)
        )
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200 and len(response.content) < service.MAX_RESPONSE_BYTES
    body = response.json()
    assert body["entries_truncated"] and body["truncated"]
    assert len(body["direct_entries"]) < 200 if large_rights else len(body["direct_entries"]) == 200
    assert "matching_permission_entry_limit_reached" in body["limitations"]
    assert body["effective_decision"] == "unknown"


def test_principal_path_caps_share_one_graph_collection(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data)
    principal_id, assessment_id, _ = seed_permission(data, snapshot)
    with data.factory.begin() as db:
        original = db.get(PermissionPrincipal, principal_id)
        for index in range(101):
            principal = PermissionPrincipal(
                run_id=data.a.run,
                principal_key=contract.fingerprint(["synthetic-principal", index]),
                provider=original.provider,
                identifier_namespace=original.identifier_namespace,
                authority=original.authority,
                native_id=original.native_id,
                kind=original.kind,
                resolution_state="resolved",
                aliases=[],
            )
            db.add(principal)
            db.flush()
            db.add(
                PermissionEntry(
                    run_id=data.a.run,
                    assessment_id=assessment_id,
                    principal_id=principal.id,
                    entry_key=contract.fingerprint(["synthetic-principal-entry", index]),
                    entry_kind="grant",
                    entry_effect="allow",
                    inherited_state="explicit",
                    normalized_rights=["read"],
                    evidence_hash="e" * 64,
                    provider_details={},
                )
            )
    queries = []

    def observe(_connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "identity_membership_edges" in statement and statement.lstrip().startswith("SELECT"):
            queries.append(statement)

    event.listen(data.engine, "before_cursor_execute", observe)
    try:
        with data.client() as api:
            response = explanation(api, data, snapshot)
    finally:
        event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["observed_acl_principals"] == 100 and body["principals_truncated"]
    assert len(body["paths"]) == 10 and len(body["bindings"]) == 10
    assert len(queries) == 3  # user frontier, nested frontier, terminal group.
    assert {"acl_principal_limit_reached", "membership_path_limit_reached"} <= set(body["limitations"])
    assert body["analysis_states"] <= 1000 and body["effective_decision"] == "unknown"


def test_missing_end_retains_explicit_partial_state_and_unknown_absence(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data, provider="windows_sid", graph=False, no_end=True)
    with data.client() as api:
        response = request_identity(api, data, snapshot, "paths", data.credential("viewer"))
    assert response.status_code == 200 and response.json()["state"] == "unknown"
    assert response.json()["snapshot"]["state"] == "partial"
    assert "identity_snapshot_end_missing" in response.json()["snapshot"]["limitations"]


@pytest.mark.parametrize("target", ["user", "absent"])
def test_group_target_must_be_an_observed_group_not_just_any_stable_key(identity_data, target):
    data = identity_data
    snapshot = seed_snapshot(data)
    with data.client() as api:
        response = api.get(
            path(data, snapshot, "/membership-paths"),
            headers=data.credential("viewer"),
            params={"subject_key": snapshot.user, "group_key": snapshot.user if target == "user" else "f" * 64},
        )
    assert response.status_code == (400 if target == "user" else 404)
    assert response.json()["detail"]["code"] == (
        "IDENTITY_GROUP_REQUIRED" if target == "user" else "IDENTITY_NODE_NOT_FOUND"
    )
