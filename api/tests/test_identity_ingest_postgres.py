"""Synthetic native identity storage/physical-replay/lifecycle constraints."""

import hashlib
import importlib.util
import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from app import identity_contract as contract
from app.db import Base
from app.identity_models import IdentityMembershipEdge, IdentitySnapshot, IdentitySnapshotNode  # noqa:F401
from app.models import Project, ScanRun
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).parents[2] / "worker"))
from worker import identity_ingest


@pytest.fixture(scope="module")
def store():
    url = os.getenv("IDENTITY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("IDENTITY_TEST_DATABASE_URL is not configured")
    schema = "identity_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as db:
        db.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema},public"},
        execution_options={"schema_translate_map": {None: schema}},
    )
    Base.metadata.create_all(engine)
    try:
        yield SimpleNamespace(
            engine=engine, url=url.replace("postgresql+psycopg://", "postgresql://", 1), schema=schema
        )
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def data(store):
    with Session(store.engine, expire_on_commit=False) as db:
        project = Project(name="identity-" + uuid.uuid4().hex)
        db.add(project)
        db.flush()
        run = ScanRun(project_id=project.id, name="Synthetic identities")
        db.add(run)
        db.commit()
    with psycopg.connect(store.url, options=f"-csearch_path={store.schema},public") as connection:
        yield SimpleNamespace(store=store, connection=connection, run_id=str(run.id), project_id=project.id)


def records(data, *, future=False):
    now = datetime.now(UTC) + (timedelta(days=1) if future else timedelta(seconds=-1))
    group, user = str(uuid.uuid4()), str(uuid.uuid4())
    header = {
        "type": "identity_snapshot",
        "contract": contract.CONTRACT,
        "run_id": data.run_id,
        "snapshot_id": str(uuid.uuid4()),
        "provider": "entra_id",
        "issuer": {"namespace": "entra_tenant", "id": str(uuid.uuid4()), "cloud": "global"},
        "scope_kind": "selected_groups",
        "roots": [{"native_id": group}],
        "started_at": now.isoformat(),
        "as_of": now.isoformat(),
        "expires_at": (now + timedelta(hours=1)).isoformat(),
        "provenance": {
            "method": "graph_groups_members_v1",
            "collector": "synthetic",
            "collector_version": "1.0.0",
            "consistency": "non_transactional_listing",
        },
    }
    normalized = contract.normalize_header(header)
    base = {"contract": contract.CONTRACT, "run_id": data.run_id, "snapshot_id": header["snapshot_id"]}
    nodes = [
        {**base, "type": "identity_node", "identity": {"native_id": value}, "kind": kind}
        for value, kind in [(group, "group"), (user, "user")]
    ]
    keys = [contract.normalize_node(value, normalized)["identity_key"] for value in nodes]
    edge = {
        **base,
        "type": "membership_edge",
        "parent_key": keys[0],
        "member_key": keys[1],
        "semantics": "direct_membership",
    }
    end = {
        **base,
        "type": "identity_snapshot_end",
        "completed_at": (now + timedelta(milliseconds=10)).isoformat(),
        "node_count": 2,
        "edge_count": 1,
        "retrieval_state": "complete",
        "semantic_completeness": "reported_complete",
    }
    return [header, *nodes, edge, end]


def graph_collector_records(data):
    sys.path.insert(0, str(Path(__file__).parents[2] / "collector"))
    from identity_snapshot import bundle_records
    from sharepoint.auth import GraphTokenContext
    from sharepoint.graph import GraphClient, GraphRunAttemptBudget
    from sharepoint.identities import IdentityCollectionConfig, collect_identity_snapshot

    root, user = str(uuid.uuid4()), str(uuid.uuid4())
    context = GraphTokenContext(
        access_token="synthetic-not-a-provider-token",
        auth_mode="token",
        auth_type="delegated",
        tenant_id=str(uuid.uuid4()),
        client_id=str(uuid.uuid4()),
        user_id=str(uuid.uuid4()),
        user_principal_name=None,
        scopes=("GroupMember.ReadBasic.All",),
        roles=(),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    class Response:
        status_code, headers = 200, {}

        def iter_content(self, chunk_size):
            yield json.dumps({"value": [{"id": user, "@odata.type": "#microsoft.graph.user"}]}).encode()

        def close(self):
            pass

    class Transport:
        def request(self, method, url, **kwargs):
            assert method == "GET" and f"groups/{root}/members" in url
            return Response()

    client = GraphClient(SimpleNamespace(supports_refresh=False), session=Transport(), initial_token_context=context)
    bundle = collect_identity_snapshot(
        client,
        context,
        IdentityCollectionConfig(groups=(root,)),
        run_id=data.run_id,
        attempt_budget=GraphRunAttemptBudget(1),
        collector_version="synthetic-integration",
    )
    return bundle_records(bundle), context.public_metadata()


def apply(data, values):
    for value in values:
        identity_ingest.consume_record(data.connection, data.run_id, value)


def snapshot(data):
    return data.connection.execute(
        "SELECT id,state,node_count,edge_count,declared_retrieval,consumed_retrieval,semantic_completeness,temporal_valid,limitations,digest FROM identity_snapshots WHERE run_id=%s",
        (data.run_id,),
    ).fetchone()


def test_identical_replay_and_checkpoint_resume_are_idempotent(data):
    values = records(data)
    apply(data, values[:3])
    data.connection.commit()  # Same point as a physical-line progress checkpoint.
    apply(data, values[:3])
    apply(data, values[3:])
    apply(data, values)
    identity_ingest.reconcile_run(data.connection, data.run_id)
    row = snapshot(data)
    assert row[1:8] == ("partial", 2, 1, "complete", "complete", "partial", True)
    assert "graph_v1_service_principal_membership_omission" in row[8]
    assert len(row[9]) == 64


def test_conflicting_node_preserves_original_and_degrades_complete_claim(data):
    values = records(data)
    apply(data, values[:3])
    changed = {**values[1], "display_name": "Changed source assertion"}
    with pytest.raises(ValueError, match="node_conflict"):
        apply(data, [changed])
    identity_ingest.note_record_error(data.connection, data.run_id, changed)
    apply(data, values[3:])
    row = snapshot(data)
    assert row[5] == "partial" and "consumer_identity_record_errors" in row[8]
    assert (
        data.connection.execute(
            "SELECT display_name FROM identity_snapshot_nodes WHERE snapshot_id=%s", (row[0],)
        ).fetchone()[0]
        is None
    )


def test_missing_end_and_mismatched_counts_never_publish_complete(data):
    values = records(data)
    apply(data, values[:-1])
    identity_ingest.reconcile_run(data.connection, data.run_id)
    row = snapshot(data)
    assert row[5] == "partial" and "identity_snapshot_end_missing" in row[8]
    # A resumed end can publish only the exact persisted set.
    wrong = {**values[-1], "node_count": 3}
    apply(data, [wrong])
    assert snapshot(data)[5] == "partial"


def test_future_provenance_and_cycles_are_explicit_unknown_inputs(data):
    values = records(data, future=True)
    apply(data, values[:3])
    self_edge = {**values[3], "member_key": values[3]["parent_key"]}
    apply(data, [values[3], self_edge, {**values[-1], "edge_count": 2}])
    row = snapshot(data)
    assert row[7] is False and row[5] == "partial"
    assert {"identity_provenance_clock_questionable", "membership_cycle_observed"} <= set(row[8])


def test_edges_cannot_reference_missing_or_cross_snapshot_nodes(data):
    values, other = records(data), records(data)
    apply(data, values[:3])
    apply(data, other[:3])
    bad = {
        **values[3],
        "member_key": contract.normalize_node(other[2], contract.normalize_header(other[0]))["identity_key"],
    }
    with pytest.raises(ValueError, match="nodes_required"):
        apply(data, [bad])
    assert (
        data.connection.execute(
            "SELECT count(*) FROM identity_membership_edges WHERE snapshot_id=%s", (snapshot(data)[0],)
        ).fetchone()[0]
        == 0
    )


def test_database_foreign_keys_also_reject_cross_snapshot_edges(data):
    values, other = records(data), records(data)
    apply(data, values[:3])
    apply(data, other[:3])
    identifier = identity_ingest.snapshot_identifier(data.run_id, values[0]["snapshot_id"])
    foreign_key = contract.normalize_node(other[2], contract.normalize_header(other[0]))["identity_key"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation), data.connection.transaction():
        data.connection.execute(
            """INSERT INTO identity_membership_edges(snapshot_id,edge_key,parent_key,member_key,semantics,payload)
            VALUES(%s,%s,%s,%s,'direct_membership','{}')""",
            (identifier, "f" * 64, values[3]["parent_key"], foreign_key),
        )
    assert (
        data.connection.execute(
            "SELECT count(*) FROM identity_membership_edges WHERE snapshot_id=%s", (identifier,)
        ).fetchone()[0]
        == 0
    )


def test_concurrent_header_writers_cannot_exceed_run_snapshot_cap(data):
    headers = [records(data)[0] for _ in range(5)]

    def write(header):
        with psycopg.connect(
            data.store.url,
            options=f"-csearch_path={data.store.schema},public -cstatement_timeout=10000 -clock_timeout=5000",
        ) as connection:
            try:
                identity_ingest.consume_record(connection, data.run_id, header)
                return "accepted"
            except ValueError as exc:
                assert str(exc) == "identity_snapshot_run_limit"
                return "bounded"

    with ThreadPoolExecutor(max_workers=5) as pool:
        outcomes = list(pool.map(write, headers))
    assert outcomes.count("accepted") == 4 and outcomes.count("bounded") == 1
    assert (
        data.connection.execute("SELECT count(*) FROM identity_snapshots WHERE run_id=%s", (data.run_id,)).fetchone()[0]
        == 4
    )


def test_snapshot_cap_and_no_new_rows_after_end(data):
    values = records(data)
    apply(data, values)
    late = {**values[2], "identity": {"native_id": str(uuid.uuid4())}}
    with pytest.raises(ValueError, match="after_end_or_limit"):
        apply(data, [late])
    for _ in range(3):
        apply(data, records(data)[:1])
    with pytest.raises(ValueError, match="run_limit"):
        apply(data, records(data)[:1])


def test_run_delete_cascades_nodes_and_edges(data):
    apply(data, records(data))
    identifier = snapshot(data)[0]
    data.connection.execute("DELETE FROM scan_runs WHERE id=%s", (data.run_id,))
    assert (
        data.connection.execute("SELECT count(*) FROM identity_snapshots WHERE id=%s", (identifier,)).fetchone()[0] == 0
    )
    assert (
        data.connection.execute(
            "SELECT count(*) FROM identity_snapshot_nodes WHERE snapshot_id=%s", (identifier,)
        ).fetchone()[0]
        == 0
    )
    assert (
        data.connection.execute(
            "SELECT count(*) FROM identity_membership_edges WHERE snapshot_id=%s", (identifier,)
        ).fetchone()[0]
        == 0
    )


def test_actual_migration_downgrade_reupgrade_is_valid_in_isolated_schema(store):
    path = Path(__file__).parents[1] / "alembic/versions/0026_identity_snapshots.py"
    spec = importlib.util.spec_from_file_location("identity_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with store.engine.begin() as connection:
        migration.op = SimpleNamespace(execute=connection.exec_driver_sql)
        migration.downgrade()
        migration.upgrade()
        migration.downgrade()
        migration.upgrade()


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize(
    "producer", ["raw_contract", "graph_collector", "undeclared_contract", "foreign_identity_node"]
)
def test_current_worker_full_artifact_and_resumed_identity_checkpoint(data, tmp_path, monkeypatch, resume, producer):
    from worker import main

    values, graph_auth = graph_collector_records(data) if producer == "graph_collector" else (records(data), None)
    meta = {
        "type": "run_meta",
        "schema_version": 2,
        "tool": "synthetic-identity",
        "tool_version": "1.0.0",
        "run_id": data.run_id,
        "started_at": datetime.now(UTC).isoformat(),
        "artifact_features": [contract.CONTRACT],
    }
    if producer == "undeclared_contract":
        meta["artifact_features"] = []
    if graph_auth is not None:
        meta["auth_context"] = graph_auth
    if producer == "foreign_identity_node":
        values[1]["run_id"] = str(uuid.uuid4())
    endpoint = {"type": "endpoint", "run_id": data.run_id, "endpoint_key": "identity-synthetic.invalid"}
    stats = {"endpoints": 1, "resources": 0, "items": 0, "errors": 0}
    end = {"type": "run_end", "run_id": data.run_id, "finished_at": datetime.now(UTC).isoformat(), "stats": stats}
    artifact = b"".join(contract.canonical(value) + b"\n" for value in [meta, endpoint, *values, end])
    key = f"projects/{data.project_id}/runs/{data.run_id}/artifact.ndjson"
    path = tmp_path / key
    path.parent.mkdir(parents=True)
    path.write_bytes(artifact)
    script = Path(__file__).parents[2] / "scripts/validate-ndjson.py"
    spec = importlib.util.spec_from_file_location("e5_validate_ndjson_tool", script)
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    if producer == "undeclared_contract":
        with pytest.raises(ValueError, match="declared feature identity_membership_v1"):
            validator.validate(path)
    elif producer == "foreign_identity_node":
        with pytest.raises(ValueError, match="identity_node_scope_or_kind_invalid"):
            validator.validate(path)
    else:
        validated_count, validated_types = validator.validate(path)
        assert validated_count == len(values) + 3 and validated_types["identity_snapshot"] == 1
    context = main._normalize_collection_context(meta)
    data.connection.execute(
        "INSERT INTO policy_configuration_runtime(singleton,cutover_at) VALUES(true,now()-interval '1 day') ON CONFLICT(singleton) DO NOTHING"
    )
    if resume:
        main.upsert_endpoint(data.connection, data.run_id, endpoint)
        if producer == "undeclared_contract":
            errors = [
                main.build_ingest_error_row(
                    data.run_id,
                    "error",
                    identity_ingest.ERROR_CODE,
                    "identity evidence requires schema_version2 and artifact feature identity_membership_v1",
                    None,
                    None,
                    None,
                )
            ]
            main.flush_error_batch(data.connection, errors)
        elif producer == "foreign_identity_node":
            apply(data, values[:1])
            identity_ingest.note_record_error(data.connection, data.run_id, values[1])
            errors = [
                main.build_ingest_error_row(
                    data.run_id, "error", identity_ingest.ERROR_CODE, "identity_record_run_mismatch", None, None, None
                )
            ]
            main.flush_error_batch(data.connection, errors)
        else:
            apply(data, values[:2])  # Header + first node committed with line4.
    data.connection.execute(
        """UPDATE scan_runs SET status='UPLOADED',artifact_key=%s,artifact_size=%s,artifact_sha256=%s,
        artifact_content_type='application/x-ndjson',summary=%s::jsonb,ingest_progress=%s::jsonb,collection_context=%s::jsonb WHERE id=%s""",
        (
            key,
            len(artifact),
            hashlib.sha256(artifact).hexdigest(),
            json.dumps(stats if resume else {name: 0 for name in stats}),
            json.dumps({"line_offset": 4 if resume else 0}),
            json.dumps(context),
            data.run_id,
        ),
    )
    data.connection.commit()
    monkeypatch.setattr(main, "ARTIFACT_STORAGE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "WORKER_HEARTBEAT_PATH", str(tmp_path / "heartbeat.json"))
    monkeypatch.setattr(
        main,
        "connect_database",
        lambda: psycopg.connect(
            data.store.url,
            options=f"-csearch_path={data.store.schema},public -cstatement_timeout=10000 -clock_timeout=5000",
        ),
    )
    result = main.process_job({"run_id": data.run_id, "project_id": str(data.project_id), "artifact_key": key})
    assert result == "complete"
    assert main.process_job({"run_id": data.run_id}) == "ignored"
    data.connection.commit()
    row = data.connection.execute(
        "SELECT status::text,summary,collection_context FROM scan_runs WHERE id=%s", (data.run_id,)
    ).fetchone()
    assert row[0] == "COMPLETE" and row[1]["endpoints"] == 1
    assessment = row[2]["metadata"]["identity_assessment"]
    if producer == "undeclared_contract":
        assert row[1]["errors"] >= 1
        assert assessment == {
            "contract": contract.CONTRACT,
            "snapshots": 0,
            "nodes": 0,
            "edges": 0,
            "record_error_diagnostics": 1,
            "state": "partial",
        }
        assert snapshot(data) is None
    elif producer == "foreign_identity_node":
        assert row[1]["errors"] >= 2 and assessment["nodes"] == 1 and assessment["edges"] == 0
        assert assessment["state"] == "partial" and assessment["record_error_diagnostics"] == 2
        assert snapshot(data)[1:4] == ("partial", 1, 0)
    else:
        assert row[1]["errors"] == 0 and assessment["nodes"] == 2
        assert snapshot(data)[1:4] == ("partial", 2, 1)
    if graph_auth is not None:
        assert row[2]["cloud"] == values[0]["issuer"]["cloud"] == graph_auth["cloud"]
        assert row[2]["tenant_id"] == values[0]["issuer"]["id"] == graph_auth["tenant_id"]
    policy_snapshot = data.connection.execute(
        "SELECT legacy_default FROM policy_evaluation_snapshots WHERE run_id=%s", (data.run_id,)
    ).fetchone()
    assert policy_snapshot == (False,)
