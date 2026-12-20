"""Mock Graph -> real current worker/full or resumed job -> native ASGI reads.

Graph transport is an explicit in-process fixture. Database, disk artifact,
consumer checkpoints and API authorization/audit are real disposable resources.
"""

import hashlib
import os
from datetime import UTC, datetime
from types import SimpleNamespace

import psycopg
import pytest
from app import identity_contract as contract
from app.enums import RunStatus
from app.models import AuditEvent, ScanRun
from app.routers import identity_snapshots
from psycopg.types.json import Jsonb
from sqlalchemy import select, text
from test_identity_ingest_postgres import graph_collector_records

from worker import identity_ingest

pytest_plugins = ["security_contract_support"]


@pytest.mark.parametrize("resume", [False, True])
def test_current_worker_snapshot_survives_checkpoint_and_is_readable_only_after_terminal(
    security_data, tmp_path, monkeypatch, resume
):
    from worker import main

    data = security_data
    data.app.include_router(identity_snapshots.router)
    headers = data.credential("viewer")
    with data.factory.begin() as db:
        run = ScanRun(project_id=data.a.project, name="Synthetic mocked Graph API roundtrip")
        db.add(run)
        db.flush()
        run_id = run.id
        db.execute(
            text(
                "INSERT INTO policy_configuration_runtime(singleton,cutover_at) VALUES(true,now()-interval '1 day') ON CONFLICT(singleton) DO NOTHING"
            )
        )
    values, graph_auth = graph_collector_records(SimpleNamespace(run_id=str(run_id)))
    now = datetime.now(UTC).isoformat()
    meta = {
        "type": "run_meta",
        "schema_version": 2,
        "tool": "synthetic-identity-api",
        "tool_version": "1.0.0",
        "run_id": str(run_id),
        "started_at": now,
        "artifact_features": [contract.CONTRACT],
        "auth_context": graph_auth,
    }
    endpoint = {
        "type": "endpoint",
        "run_id": str(run_id),
        "endpoint_key": "synthetic-api.identity.invalid",
        "provider": "sharepoint",
    }
    stats = {"endpoints": 1, "resources": 0, "items": 0, "errors": 0}
    end = {"type": "run_end", "run_id": str(run_id), "finished_at": now, "stats": stats}
    artifact = b"".join(contract.canonical(value) + b"\n" for value in [meta, endpoint, *values, end])
    key = f"projects/{data.a.project}/runs/{run_id}/artifact.ndjson"
    disk = tmp_path / key
    disk.parent.mkdir(parents=True)
    disk.write_bytes(artifact)
    schema = data.engine.get_execution_options()["schema_translate_map"][None]
    url = os.environ["SECURITY_TEST_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)

    def connect():
        return psycopg.connect(
            url, options=f"-csearch_path={schema},public -cstatement_timeout=10000 -clock_timeout=5000"
        )

    context = main._normalize_collection_context(meta)
    with connect() as db:
        if resume:
            main.upsert_endpoint(db, str(run_id), endpoint)
            # Physical line4 includes meta, endpoint, header and first node.
            for record in values[:2]:
                identity_ingest.consume_record(db, str(run_id), record)
        db.execute(
            """UPDATE scan_runs SET status='UPLOADED',artifact_key=%s,artifact_size=%s,artifact_sha256=%s,
            artifact_content_type='application/x-ndjson',summary=%s,ingest_progress=%s,collection_context=%s WHERE id=%s""",
            (
                key,
                len(artifact),
                hashlib.sha256(artifact).hexdigest(),
                Jsonb(stats if resume else {name: 0 for name in stats}),
                Jsonb({"line_offset": 4 if resume else 0}),
                Jsonb(context),
                run_id,
            ),
        )

    prefix = f"/projects/{data.a.project}/runs/{run_id}/identity-snapshots"
    with data.client() as api:
        pending = api.get(prefix, headers=headers)
    assert pending.status_code == 409 and pending.json()["detail"]["code"] == "IDENTITY_INGEST_PENDING"
    monkeypatch.setattr(main, "ARTIFACT_STORAGE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "WORKER_HEARTBEAT_PATH", str(tmp_path / "heartbeat.json"))
    monkeypatch.setattr(main, "connect_database", connect)
    assert (
        main.process_job({"run_id": str(run_id), "project_id": str(data.a.project), "artifact_key": key}) == "complete"
    )
    assert main.process_job({"run_id": str(run_id)}) == "ignored"
    public_id = identity_ingest.snapshot_identifier(str(run_id), values[0]["snapshot_id"])
    header = contract.normalize_header(values[0])
    keys_by_kind = {node["kind"]: contract.normalize_node(node, header)["identity_key"] for node in values[1:3]}
    group_key, user_key = keys_by_kind["group"], keys_by_kind["user"]
    with data.client() as api:
        listing = api.get(prefix, headers=headers)
        nodes = api.get(prefix + f"/{public_id}/nodes", headers=headers)
        paths = api.get(
            prefix + f"/{public_id}/membership-paths",
            headers=headers,
            params={"subject_key": user_key, "group_key": group_key},
        )
    assert listing.status_code == nodes.status_code == paths.status_code == 200, paths.text
    item = listing.json()["items"][0]
    assert item["id"] == str(public_id) and item["run_reconciliation_confirmed"]
    assert item["issuer"]["id"] == graph_auth["tenant_id"] and item["issuer"]["cloud"] == graph_auth["cloud"]
    assert item["node_count"] == 2 and item["edge_count"] == 1 and item["state"] == "partial"
    assert {node["identity_key"] for node in nodes.json()["items"]} == {group_key, user_key}
    assert paths.json()["state"] == "observed_path" and paths.json()["effective_decision"] == "unknown"
    assert paths.json()["paths"][0]["identity_keys"] == [user_key, group_key]
    with data.factory() as db:
        stored = db.get(ScanRun, run_id)
        assert stored.status == RunStatus.COMPLETE and {key: stored.summary[key] for key in stats} == stats
        assert stored.ingest_progress["line_offset"] == len(values) + 3
        audits = db.scalars(select(AuditEvent).where(AuditEvent.object_id == str(run_id))).all()
        assert sum(event.action == "INGEST_COMPLETED" for event in audits) == 1
    assert disk.read_bytes() == artifact
