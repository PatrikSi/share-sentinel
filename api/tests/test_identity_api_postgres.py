"""Synthetic native consumer-to-ASGI identity evidence contracts."""

import hashlib
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from app import identity_contract as contract
from app.enums import ResourceType, RunStatus
from app.identity_models import IdentitySnapshot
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
from psycopg.types.json import Jsonb
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parents[2] / "worker"))
from worker import identity_ingest

pytest_plugins = ["security_contract_support"]
TENANT = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-4222-8222-222222222222"
GROUP = "33333333-3333-4333-8333-333333333333"
NESTED = "44444444-4444-4444-8444-444444444444"
DOMAIN = "S-1-5-21-10-20-30"
SERVER_GUID = "00112233-4455-6677-8899-aabbccddeeff"


def seed_snapshot(
    data,
    *,
    provider="entra_id",
    scope=None,
    issuer=None,
    graph=True,
    expired=False,
    foreign=False,
    snapshot_key=None,
    no_end=False,
    cycle=False,
    self_edge=False,
    expiry_seconds=None,
    extra_parents=0,
    restricted=False,
):
    subject = data.b if foreign else data.a
    scope = scope or ("selected_groups" if provider == "entra_id" else "windows_directory_import")
    issuer = issuer or (
        {"namespace": "entra_tenant", "id": TENANT, "cloud": "global"}
        if provider == "entra_id"
        else {"namespace": "windows_domain_sid", "id": DOMAIN}
    )
    user_native = USER if provider == "entra_id" else DOMAIN + "-1001"
    group_native = GROUP if provider == "entra_id" else DOMAIN + "-512"
    nested_native = NESTED if provider == "entra_id" else DOMAIN + "-513"
    if issuer["namespace"] in {"windows_server_guid", "windows_machine_guid"}:
        group_native, nested_native = "S-1-5-32-544", "S-1-5-32-545"
    as_of = datetime.now(UTC) - timedelta(hours=2 if expired else 0, minutes=1)
    header = {
        "type": "identity_snapshot",
        "contract": contract.CONTRACT,
        "run_id": str(subject.run),
        "snapshot_id": str(snapshot_key or uuid.uuid4()),
        "provider": provider,
        "issuer": issuer,
        "scope_kind": scope,
        "roots": [{"native_id": user_native if scope == "windows_token" else group_native}],
        "started_at": as_of.isoformat(),
        "as_of": as_of.isoformat(),
        "expires_at": (as_of + timedelta(hours=1)).isoformat(),
        "provenance": {
            "method": "synthetic_directory",
            "collector": "test-owned",
            "collector_version": "1.0.0",
            "consistency": "token_observation" if scope == "windows_token" else "imported_snapshot",
        },
    }
    if expiry_seconds is not None:
        header["expires_at"] = (datetime.now(UTC) + timedelta(seconds=expiry_seconds)).isoformat()
    normalized_header = contract.normalize_header(header)
    base = {"contract": contract.CONTRACT, "run_id": str(subject.run), "snapshot_id": header["snapshot_id"]}
    raw_nodes = [
        {**base, "type": "identity_node", "identity": {"native_id": native}, "kind": kind, "display_name": label}
        for native, kind, label in [
            (user_native, "user", "Synthetic subject"),
            (group_native, "group", "Synthetic target group"),
            (nested_native, "group", "Synthetic nested group"),
        ]
    ]
    if scope == "windows_token":
        for node in raw_nodes[1:]:
            node["attributes"] = {"enabled": not restricted, "deny_only": restricted}
    raw_nodes.extend(
        {
            **base,
            "type": "identity_node",
            "identity": {"native_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"synthetic-parent-{index}"))},
            "kind": "group",
            "display_name": f"Synthetic parent {index}",
        }
        for index in range(extra_parents)
    )
    values = [contract.normalize_node(node, normalized_header) for node in raw_nodes]
    user_key, group_key, nested_key = [node["identity_key"] for node in values[:3]]
    pairs = [(group_key, nested_key), (nested_key, user_key)] if graph else []
    if scope == "windows_token" and graph:
        pairs = [(group_key, user_key), (nested_key, user_key)]
    if cycle:
        pairs.append((nested_key, group_key))
    if self_edge:
        pairs.append((group_key, group_key))
    pairs.extend((node["identity_key"], user_key) for node in values[3:])
    raw_edges = [
        {
            **base,
            "type": "membership_edge",
            "parent_key": parent,
            "member_key": member,
            "semantics": "token_observed" if scope == "windows_token" else "direct_membership",
            **(
                {"attributes": {"enabled": not restricted, "deny_only": restricted}} if scope == "windows_token" else {}
            ),
        }
        for parent, member in pairs
    ]
    end = {
        **base,
        "type": "identity_snapshot_end",
        "completed_at": (as_of + timedelta(seconds=1)).isoformat(),
        "node_count": len(raw_nodes),
        "edge_count": len(raw_edges),
        "retrieval_state": "complete",
        "semantic_completeness": "reported_complete",
    }
    schema = data.engine.get_execution_options()["schema_translate_map"][None]
    url = os.environ["SECURITY_TEST_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(
        url, options=f"-csearch_path={schema},public -cstatement_timeout=5000 -clock_timeout=4000"
    ) as db:
        for record in [header, *raw_nodes, *raw_edges, *([] if no_end else [end])]:
            identity_ingest.consume_record(db, str(subject.run), record)
        summary = identity_ingest.reconcile_run(db, str(subject.run))
        context = {
            "provider": "sharepoint" if provider == "entra_id" else "smb",
            "metadata": {"identity_assessment": summary},
            "artifact_features": [contract.CONTRACT],
        }
        if provider == "entra_id":
            context.update(tenant_id=TENANT, cloud="global")
        db.execute(
            "UPDATE scan_runs SET status='COMPLETE',collection_context=%s WHERE id=%s", (Jsonb(context), subject.run)
        )
    return SimpleNamespace(
        id=identity_ingest.snapshot_identifier(str(subject.run), header["snapshot_id"]),
        source_key=header["snapshot_id"],
        run=subject.run,
        project=subject.project,
        user=user_key,
        group=group_key,
        nested=nested_key,
        user_native=user_native,
        group_native=group_native,
        header=normalized_header,
        provider=provider,
    )


@pytest.fixture
def identity_data(security_data):
    data = security_data
    data.app.include_router(identity_snapshots.router)
    return data


def path(data, snapshot, suffix=""):
    return f"/projects/{data.a.project}/runs/{data.a.run}/identity-snapshots/{snapshot.id}{suffix}"


def test_actual_consumer_snapshot_nodes_edges_and_nested_path_are_publicly_scoped(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data)
    headers = data.credential("viewer")
    with data.client() as api:
        listing = api.get(f"/projects/{data.a.project}/runs/{data.a.run}/identity-snapshots", headers=headers)
        assert listing.status_code == 200 and listing.json()["items"][0]["id"] == str(snapshot.id)
        meta = listing.json()["items"][0]
        assert meta["state"] == "partial" and meta["semantic_completeness"] == "partial"
        assert meta["run_reconciliation_confirmed"] and meta["freshness"] == "fresh"
        nodes = api.get(path(data, snapshot, "/nodes"), headers=headers)
        edges = api.get(path(data, snapshot, "/edges"), headers=headers)
        membership = api.get(
            path(data, snapshot, "/membership-paths"),
            headers=headers,
            params={"subject_key": snapshot.user, "group_key": snapshot.group},
        )
    assert nodes.status_code == edges.status_code == membership.status_code == 200
    assert len(nodes.json()["items"]) == 3 and len(edges.json()["items"]) == 2
    result = membership.json()
    assert result["state"] == "observed_path" and result["effective_decision"] == "unknown"
    assert result["paths"][0]["identity_keys"] == [snapshot.user, snapshot.nested, snapshot.group]
    assert result["historical_observation_only"] and len(result["paths"][0]["edge_keys"]) == 2
    for response in [listing, nodes, edges, membership]:
        assert response.headers["cache-control"] == "private, no-store"
        assert "FOREIGN_PRIVATE" not in response.text
    with data.factory() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all()
        assert len(events) == 4


@pytest.mark.parametrize("scope", ["selected_groups", "windows_directory_import", "windows_token"])
def test_scope_and_semantic_limits_do_not_create_current_membership_denials(identity_data, scope):
    data = identity_data
    provider = "entra_id" if scope == "selected_groups" else "windows_sid"
    issuer = {"namespace": "windows_machine_guid", "id": SERVER_GUID} if scope == "windows_token" else None
    snapshot = seed_snapshot(data, provider=provider, scope=scope, issuer=issuer, graph=False)
    with data.client() as api:
        response = api.get(
            path(data, snapshot, "/membership-paths"),
            headers=data.credential("viewer"),
            params={"subject_key": snapshot.user, "group_key": snapshot.group},
        )
    assert response.status_code == 200
    assert response.json()["state"] == ("not_observed" if scope == "windows_directory_import" else "unknown")
    assert response.json()["effective_decision"] == "unknown" and not response.json()["paths"]


@pytest.mark.parametrize("status", [RunStatus.PENDING_UPLOAD, RunStatus.UPLOADED, RunStatus.INGESTING])
def test_snapshot_end_never_publishes_details_before_run_terminal(identity_data, status):
    data = identity_data
    snapshot = seed_snapshot(data, provider="windows_sid")
    with data.factory.begin() as db:
        db.get(ScanRun, data.a.run).status = status
    with data.client() as api:
        response = api.get(path(data, snapshot, "/nodes"), headers=data.credential("viewer"))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "IDENTITY_INGEST_PENDING"
    assert "Synthetic subject" not in response.text and "items" not in response.json()


@pytest.mark.parametrize(
    ("expired", "cycle", "self_edge"), [(True, False, False), (False, True, False), (False, False, True)]
)
def test_stale_cycle_and_self_paths_are_bounded_and_never_implicit_zero_edge_membership(
    identity_data, expired, cycle, self_edge
):
    data = identity_data
    snapshot = seed_snapshot(data, provider="windows_sid", expired=expired, cycle=cycle, self_edge=self_edge)
    headers = data.credential("viewer")
    with data.client() as api:
        response = api.get(
            path(data, snapshot, "/membership-paths"),
            headers=headers,
            params={"subject_key": snapshot.group, "group_key": snapshot.group},
        )
    assert response.status_code == 200 and response.json()["effective_decision"] == "unknown"
    paths = response.json()["paths"]
    if cycle or self_edge:
        assert paths and all(value["edge_keys"] for value in paths)
        assert "membership_cycle_observed" in response.json()["limitations"]
    else:
        assert paths == [] and response.json()["state"] == "unknown"
        assert response.json()["snapshot"]["freshness"] == "stale"


def seed_permission(data, snapshot, *, authority=None, namespace=None, native_id=None, kind="group", huge=False):
    provider = "sharepoint" if snapshot.provider == "entra_id" else "smb"
    default_authority = (
        "entra_id:v1:" + contract.fingerprint({"tenant_id": TENANT, "site_id": None})
        if provider == "sharepoint"
        else "windows_sid"
    )
    with data.factory.begin() as db:
        resource = db.get(Resource, data.a.resource)
        resource.provider = provider
        resource.resource_type = ResourceType.SHAREPOINT_LIBRARY if provider == "sharepoint" else ResourceType.SMB_SHARE
        endpoint = db.get(Endpoint, resource.endpoint_id)
        endpoint.provider = provider
        if provider == "sharepoint":
            resource.provider_metadata = {"tenant_id": TENANT, "graph_cloud": "global"}
        else:
            guid = uuid.UUID(SERVER_GUID).hex
            endpoint.provider_metadata = {
                "identity_source": "server_guid",
                "identity_strength": "strong",
                "server_guid": guid,
                "provider_endpoint_id": "smb-server-guid:v1:" + hashlib.sha256(guid.encode()).hexdigest(),
            }
        assessment = PermissionAssessment(
            run_id=data.a.run,
            resource_id=resource.id,
            assessment_key=uuid.uuid4().hex * 2,
            subject_kind="resource",
            subject_key="c" * 64,
            provider=provider,
            semantics="synthetic_direct_permissions_v1",
            permission_surface="resource_acl",
            method="synthetic",
            assessment_state="complete",
            selection_scope="resource",
            selection_coverage="complete",
            retrieval_coverage="complete",
            provider_visibility="caller_dependent",
            semantic_coverage="direct_permissions",
            principal_resolution="complete",
            effective_access_status="unknown",
        )
        principal = PermissionPrincipal(
            run_id=data.a.run,
            provider=provider,
            principal_key=uuid.uuid4().hex * 2,
            identifier_namespace=namespace or ("entra_object_id" if provider == "sharepoint" else "windows_sid"),
            authority=authority or default_authority,
            native_id=native_id or snapshot.group_native,
            kind=kind,
            display_name="Synthetic target group",
            login_name=snapshot.group_native,
            email="same-name@example.com",
            resolution_state="resolved",
            aliases=["UNRELATED_PRIVATE_ALIAS" * 10000] if huge else [snapshot.group_native],
        )
        db.add_all([assessment, principal])
        db.flush()
        entry = PermissionEntry(
            run_id=data.a.run,
            assessment_id=assessment.id,
            principal_id=principal.id,
            entry_key=uuid.uuid4().hex * 2,
            entry_kind="grant",
            entry_effect="allow",
            inherited_state="explicit",
            normalized_rights=["UNRELATED_PRIVATE_RIGHT" * 10000] if huge else ["read"],
            evidence_hash="e" * 64,
            provider_details={"UNRELATED_PRIVATE_PROVIDER_FIELD": "z" * 200000} if huge else {},
        )
        db.add(entry)
        db.flush()
        return principal.id, assessment.id, entry.id


def explanation(api, data, snapshot, headers=None):
    return api.get(
        f"/projects/{data.a.project}/runs/{data.a.run}/resources/{data.a.resource}/identity-explanation",
        headers=headers or data.credential("viewer"),
        params={"snapshot_id": str(snapshot.id), "subject_key": snapshot.user},
    )


@pytest.mark.parametrize("provider", ["entra_id", "windows_sid"])
def test_resource_explanation_uses_exact_legacy_authority_and_keeps_effect_unknown(identity_data, provider):
    data = identity_data
    snapshot = seed_snapshot(data, provider=provider)
    principal_id, _, entry_id = seed_permission(data, snapshot)
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200
    result = response.json()
    assert len(result["bindings"]) == 1 and result["bindings"][0]["principal_id"] == principal_id
    assert result["direct_entries"][0]["id"] == entry_id and result["direct_entries"][0]["entry_effect"] == "allow"
    assert result["paths"][0]["identity_keys"] == [snapshot.user, snapshot.nested, snapshot.group]
    assert result["effective_decision"] == "unknown" and result["historical_observation_only"]


@pytest.mark.parametrize(
    "mismatch", ["authority", "namespace", "native", "cloud", "tenant", "resource-cloud", "missing-cloud"]
)
def test_names_and_aliases_never_bridge_entra_issuer_or_cloud_mismatch(identity_data, mismatch):
    data = identity_data
    snapshot = seed_snapshot(data)
    arguments = {
        "authority": {"authority": "entra_id:v1:" + "b" * 64},
        "namespace": {"namespace": "sharepoint_site_user"},
        "native": {"native_id": str(uuid.uuid4())},
    }.get(mismatch, {})
    seed_permission(data, snapshot, **arguments)
    with data.factory.begin() as db:
        run = db.get(ScanRun, data.a.run)
        if mismatch in {"cloud", "tenant", "missing-cloud"}:
            value = dict(run.collection_context)
            if mismatch == "cloud":
                value["cloud"] = "china"
            elif mismatch == "tenant":
                value["tenant_id"] = str(uuid.uuid4())
            else:
                value.pop("cloud")
            run.collection_context = value
        if mismatch == "resource-cloud":
            db.get(Resource, data.a.resource).provider_metadata = {"tenant_id": TENANT, "graph_cloud": "china"}
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200 and response.json()["effective_decision"] == "unknown"
    assert response.json()["bindings"] == response.json()["direct_entries"] == []


@pytest.mark.parametrize("binding", ["server-guid", "wrong-server", "weak-server", "machine-guid", "token"])
def test_windows_builtin_binding_requires_explicit_remote_server_scope(identity_data, binding):
    data = identity_data
    scope = "windows_token" if binding == "token" else "windows_directory_import"
    namespace = "windows_machine_guid" if binding in {"machine-guid", "token"} else "windows_server_guid"
    snapshot = seed_snapshot(
        data, provider="windows_sid", scope=scope, issuer={"namespace": namespace, "id": SERVER_GUID}
    )
    seed_permission(data, snapshot, kind="well_known")
    with data.factory.begin() as db:
        endpoint = db.get(Endpoint, db.get(Resource, data.a.resource).endpoint_id)
        if binding == "wrong-server":
            endpoint.provider_metadata = {**endpoint.provider_metadata, "server_guid": "f" * 32}
        elif binding == "weak-server":
            endpoint.provider_metadata = {**endpoint.provider_metadata, "identity_strength": "weak"}
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200
    assert bool(response.json()["bindings"]) is (binding == "server-guid")
    assert bool(response.json()["direct_entries"]) is (binding == "server-guid")
    assert response.json()["effective_decision"] == "unknown"


def test_large_legacy_permission_json_is_projected_before_decode_and_omissions_are_explicit(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data)
    seed_permission(data, snapshot, huge=True)
    with data.client() as api:
        response = explanation(api, data, snapshot)
    assert response.status_code == 200 and len(response.content) < 40000
    assert "UNRELATED_PRIVATE" not in response.text
    assert response.json()["direct_entries"][0]["rights_truncated"]
    assert response.json()["direct_entries"][0]["normalized_rights"] == []
    assert "permission_rights_projection_omitted" in response.json()["limitations"]


def test_cursor_filters_snapshot_digest_and_parent_scope_cannot_be_swapped(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data)
    other = seed_snapshot(data)
    headers = data.credential("viewer")
    with data.client() as api:
        first = api.get(path(data, snapshot, "/nodes"), headers=headers, params={"limit": 1})
        assert first.status_code == 200 and first.json()["next_cursor"]
        cursor = first.json()["next_cursor"]
        second = api.get(path(data, snapshot, "/nodes"), headers=headers, params={"limit": 1, "cursor": cursor})
        assert (
            second.status_code == 200
            and second.json()["items"][0]["identity_key"] != first.json()["items"][0]["identity_key"]
        )
        for selected, params in [
            (other, {"cursor": cursor}),
            (snapshot, {"cursor": cursor, "kind": "group"}),
            (snapshot, {"cursor": "A" + cursor[1:]}),
        ]:
            rejected = api.get(path(data, selected, "/nodes"), headers=headers, params=params)
            assert rejected.status_code == 400 and "items" not in rejected.json()
        with data.factory.begin() as db:
            db.get(IdentitySnapshot, snapshot.id).digest = "b" * 64
        changed = api.get(path(data, snapshot, "/nodes"), headers=headers, params={"cursor": cursor})
        assert changed.status_code == 400 and "items" not in changed.json()


ACTORS = [
    "anonymous",
    "disabled",
    "disabled-token",
    "unapproved",
    "unapproved-token",
    "revoked-session",
    "expired-session",
    "stale-session",
    "revoked-token",
    "expired-token",
    "outsider",
    "viewer",
    "operator",
    "admin",
    "reader-token",
    "operator-token",
    "admin-token",
    "wrong-scope-token",
    "sysadmin",
]


def request_identity(api, data, snapshot, operation, headers, *, run_id=None, resource_id=None):
    prefix = f"/projects/{data.a.project}/runs/{run_id or data.a.run}"
    if operation == "list":
        return api.get(prefix + "/identity-snapshots", headers=headers)
    if operation in {"nodes", "edges"}:
        return api.get(prefix + f"/identity-snapshots/{snapshot.id}/{operation}", headers=headers)
    if operation == "paths":
        return api.get(
            prefix + f"/identity-snapshots/{snapshot.id}/membership-paths",
            headers=headers,
            params={"subject_key": snapshot.user, "group_key": snapshot.group},
        )
    return api.get(
        prefix + f"/resources/{resource_id or data.a.resource}/identity-explanation",
        headers=headers,
        params={"snapshot_id": str(snapshot.id), "subject_key": snapshot.user},
    )


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("operation", ["list", "nodes", "edges", "paths", "explanation"])
def test_native_actor_role_scope_matrix_never_releases_denied_identity_data(identity_data, actor, operation):
    data = identity_data
    snapshot = seed_snapshot(data)
    if operation == "explanation":
        seed_permission(data, snapshot)
    headers = data.credential(actor)
    if actor in {
        "anonymous",
        "disabled",
        "disabled-token",
        "revoked-session",
        "expired-session",
        "stale-session",
        "revoked-token",
        "expired-token",
    }:
        expected = 401
    else:
        expected = (
            403 if actor in {"unapproved", "unapproved-token", "outsider", "wrong-scope-token", "sysadmin"} else 200
        )
    with data.client() as api:
        response = request_identity(api, data, snapshot, operation, headers)
    assert response.status_code == expected
    assert response.headers["cache-control"] == "private, no-store"
    with data.factory() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all()
        assert len(events) == int(expected == 200)
    if expected != 200:
        assert all(
            value not in response.text
            for value in ["Synthetic subject", "Synthetic target group", TENANT, "items", "direct_entries"]
        )


@pytest.mark.parametrize("operation", ["list", "nodes", "edges", "paths", "explanation"])
def test_foreign_run_snapshot_resource_and_producer_ids_are_not_transferred(identity_data, operation):
    data = identity_data
    source_key = uuid.uuid4()
    snapshot = seed_snapshot(data, snapshot_key=source_key)
    foreign = seed_snapshot(data, foreign=True, snapshot_key=source_key)
    assert snapshot.id != foreign.id
    headers = data.credential("admin")
    with data.client() as api:
        foreign_run = request_identity(
            api, data, foreign, operation, headers, run_id=data.b.run, resource_id=data.b.resource
        )
        assert foreign_run.status_code == 404
        if operation != "list":
            foreign_snapshot = request_identity(api, data, foreign, operation, headers)
            assert foreign_snapshot.status_code == 404
        if operation == "explanation":
            foreign_resource = request_identity(api, data, snapshot, operation, headers, resource_id=data.b.resource)
            assert foreign_resource.status_code == 404
        source_id = api.get(
            f"/projects/{data.a.project}/runs/{data.a.run}/identity-snapshots/{source_key}/nodes", headers=headers
        )
        assert source_id.status_code == 404
    assert "FOREIGN_PRIVATE" not in foreign_run.text


def test_missing_feature_or_failed_run_cannot_trust_publisher_reconciliation_metadata(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data, provider="windows_sid", graph=False)
    headers = data.credential("viewer")
    with data.factory.begin() as db:
        run = db.get(ScanRun, data.a.run)
        run.status = RunStatus.FAILED
        # A publisher can put this string in metadata. A failed transition
        # cannot certify the worker completed its run-level reconciliation.
        run.collection_context = {**run.collection_context, "metadata": {"identity_assessment": {"state": "complete"}}}
    with data.client() as api:
        response = request_identity(api, data, snapshot, "paths", headers)
    assert response.status_code == 200 and response.json()["state"] == "unknown"
    assert response.json()["snapshot"]["state"] == "partial"
    assert not response.json()["snapshot"]["run_reconciliation_confirmed"]


def test_missing_digest_and_unsupported_contract_have_controlled_detail_states(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data)
    headers = data.credential("viewer")
    with data.factory.begin() as db:
        db.get(IdentitySnapshot, snapshot.id).digest = None
    with data.client() as api:
        missing = request_identity(api, data, snapshot, "nodes", headers)
        assert missing.status_code == 409 and missing.json()["detail"]["code"] == "IDENTITY_SNAPSHOT_NOT_FINALIZED"
        with data.factory.begin() as db:
            db.get(IdentitySnapshot, snapshot.id).contract = "identity_membership_v2"
        unsupported = request_identity(api, data, snapshot, "nodes", headers)
        listing = request_identity(api, data, snapshot, "list", headers)
    assert unsupported.status_code == 409 and unsupported.json()["detail"]["code"] == "IDENTITY_CONTRACT_UNSUPPORTED"
    assert listing.status_code == 200 and listing.json()["items"][0]["supported"] is False
