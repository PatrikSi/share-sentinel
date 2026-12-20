"""Durable create-only upload acknowledgement loss and real queue redelivery.

Only explicitly configured disposable PostgreSQL/Redis/artifact storage and a
worker Python with its locked dependencies are used. Acknowledgement loss is
injected at ASGI response.start after the actual upload/pointer/queue commits;
this is not a TCP proxy or production failure campaign.
"""

import gzip
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.config import get_settings
from app.enums import RunStatus
from app.models import AuditEvent, Endpoint, ScanRun
from app.routers import runs
from app.services import queue as queue_service
from app.services import storage
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

pytest_plugins = ["security_contract_support"]

WORKER_DRIVER = r"""
import json, os, sys
from pathlib import Path
import psycopg
sys.path.insert(0, str(Path.cwd().parent / 'worker'))
from worker import main
config = json.load(sys.stdin)
main.STREAM_NAME = config['stream']
main.connect_database = lambda: psycopg.connect(os.environ['SECURITY_TEST_DATABASE_URL'].replace('postgresql+psycopg://','postgresql://',1), options='-csearch_path='+config['schema']+',public -cstatement_timeout=10000 -clock_timeout=5000')
r = main.redis_client
group = 'synthetic-security-contract'
r.xgroup_create(config['stream'], group, id='0')
messages = r.xreadgroup(group, 'first', {config['stream']:'>'}, count=2)[0][1]
assert len(messages)==2
outcomes = [main.process_job(messages[0][1])]
assert outcomes==[config.get('outcome','complete')]
with main.connect_database() as db:
    first = db.execute('SELECT status::text,summary,artifact_sha256 FROM scan_runs WHERE id=%s',(config['run'],)).fetchone()
    first_counts = [db.execute('SELECT count(*) FROM '+table+' WHERE run_id=%s',(config['run'],)).fetchone()[0] for table in ('endpoints','resources','items','ingest_errors')]
# First consumer completed its DB work but did not acknowledge. Claim that
# exact pending entry, then also deliver the duplicate independently queued job.
claimed = r.xclaim(config['stream'], group, 'second', min_idle_time=0, message_ids=[messages[0][0]])
assert len(claimed)==1
outcomes.append(main.process_job(claimed[0][1]))
outcomes.append(main.process_job(messages[1][1]))
r.xack(config['stream'], group, messages[0][0], messages[1][0])
with main.connect_database() as db:
    final = db.execute('SELECT status::text,summary,artifact_sha256 FROM scan_runs WHERE id=%s',(config['run'],)).fetchone()
    final_counts = [db.execute('SELECT count(*) FROM '+table+' WHERE run_id=%s',(config['run'],)).fetchone()[0] for table in ('endpoints','resources','items','ingest_errors')]
assert first==final and first_counts==final_counts==config.get('counts',[1,0,0,0])
assert r.xpending(config['stream'],group)['pending']==0
print(json.dumps({'outcomes':outcomes,'counts':final_counts,'status':final[0]}))
"""


@pytest.mark.parametrize("transport", ["raw-ndjson", "multipart-ndjson", "raw-gzip"])
def test_lost_upload_ack_and_real_stream_redelivery_preserve_immutable_artifact(security_data, security_redis, monkeypatch, tmp_path, transport):
    executable = os.getenv("SECURITY_TEST_WORKER_PYTHON")
    if not executable:
        pytest.skip("SECURITY_TEST_WORKER_PYTHON must provide the worker's locked dependencies for the disposable campaign")
    data = security_data
    headers = data.credential("operator")
    with data.factory.begin() as db:
        # create_all does not execute migration 0023's cutover data insert.
        db.execute(text("INSERT INTO policy_configuration_runtime(singleton,cutover_at) VALUES(true,now()-interval '1 day') ON CONFLICT(singleton) DO NOTHING"))
    settings = get_settings().model_copy(update={"artifact_storage_path": str(tmp_path),
        "artifact_storage_min_free_bytes": 0, "artifact_storage_min_free_percent": 0})
    monkeypatch.setattr(runs, "get_settings", lambda: settings)
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    stream = "security:upload-delivery:" + data.prefix
    monkeypatch.setattr(queue_service, "_redis", security_redis)
    monkeypatch.setattr(queue_service, "STREAM_NAME", stream)
    monkeypatch.setattr(runs.rate_limiter, "_redis", security_redis)
    with data.client() as api:
        created = api.post(f"/projects/{data.a.project}/runs", headers=headers, json={"name": "Synthetic lost acknowledgement"})
        assert created.status_code == 200
        run_id = created.json()["id"]
    now = datetime.now(tz=UTC).isoformat()
    records = [
        {"type": "run_meta", "schema_version": 1, "tool": "synthetic-security", "tool_version": "1.0.0", "run_id": run_id, "started_at": now},
        {"type": "endpoint", "run_id": run_id, "endpoint_key": "synthetic-loopback.invalid", "hostname": "synthetic-loopback.invalid"},
        {"type": "run_end", "run_id": run_id, "finished_at": now, "stats": {"endpoints": 1, "resources": 0, "items": 0, "errors": 0}},
    ]
    artifact = b"".join(json.dumps(record).encode() + b"\n" for record in records)
    payload = gzip.compress(artifact, mtime=0) if transport == "raw-gzip" else artifact
    filename = "artifact.ndjson.gz" if transport == "raw-gzip" else "artifact.ndjson"
    content_type = "application/gzip" if transport == "raw-gzip" else "application/x-ndjson"
    path = f"/projects/{data.a.project}/runs/{run_id}/artifact"
    acknowledgement_lost = []

    async def lose_ack(scope, receive, send):
        async def send_without_ack(message):
            if scope["type"] == "http" and scope["path"] == path and message["type"] == "http.response.start":
                assert message["status"] == 200
                acknowledgement_lost.append(True)
                raise ConnectionResetError("Synthetic client acknowledgement channel closed")
            await send(message)
        await data.app(scope, receive, send_without_ack)

    try:
        with TestClient(lose_ack, raise_server_exceptions=False) as api:
            if transport == "multipart-ndjson":
                failed_ack = api.post(path, headers={**headers, "If-None-Match": "*"},
                    files={"file": (filename, payload, content_type)})
            else:
                failed_ack = api.post(path, headers={**headers, "If-None-Match": "*", "Content-Type": content_type,
                    "X-Artifact-Filename": filename}, content=payload)
        assert acknowledgement_lost == [True] and failed_ack.status_code == 500
        assert security_redis.xlen(stream) == 1
        with data.factory() as db:
            import uuid
            uploaded = db.get(ScanRun, uuid.UUID(run_id))
            assert uploaded.status == RunStatus.UPLOADED and uploaded.artifact_sha256 == hashlib.sha256(payload).hexdigest()
            key = uploaded.artifact_key
        stored = tmp_path / key
        assert stored.read_bytes() == payload
        before_files = sorted(str(file.relative_to(tmp_path)) for file in tmp_path.rglob("*") if file.is_file())
        with data.client() as api:
            retry = api.post(path, headers={**headers, "If-None-Match": "*", "Content-Type": content_type,
                "X-Artifact-Filename": filename}, content=b"different retry must never replace selected evidence")
            assert retry.status_code == 412
            metadata = api.get(f"/projects/{data.a.project}/runs/{run_id}", headers=headers)
            assert metadata.status_code == 200 and metadata.json()["artifact_sha256"] == hashlib.sha256(payload).hexdigest()
        assert stored.read_bytes() == payload and security_redis.xlen(stream) == 1
        assert before_files == sorted(str(file.relative_to(tmp_path)) for file in tmp_path.rglob("*") if file.is_file())
        original_job = security_redis.xrange(stream)[0][1]
        security_redis.xadd(stream, original_job)
        schema = data.engine.get_execution_options()["schema_translate_map"][None]
        environment = {**os.environ, "ARTIFACT_STORAGE_PATH": str(tmp_path), "WORKER_HEARTBEAT_PATH": str(tmp_path / "heartbeat.json")}
        result = subprocess.run([executable, "-c", WORKER_DRIVER], cwd=Path(__file__).parents[1], env=environment,
            input=json.dumps({"stream": stream, "schema": schema, "run": run_id}), text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr[-3000:]
        output = json.loads(result.stdout.splitlines()[-1])
        assert output == {"outcomes": ["complete", "ignored", "ignored"], "counts": [1, 0, 0, 0], "status": "COMPLETE"}
        assert stored.read_bytes() == payload
        with data.factory() as db:
            assert db.scalar(select(func.count()).select_from(Endpoint).where(Endpoint.run_id == uploaded.id)) == 1
            assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.object_id == run_id,
                AuditEvent.action == "INGEST_COMPLETED")) == 1
    finally:
        security_redis.delete(stream)  # Only this case's owned stream.


@pytest.mark.parametrize("corpus", ["missing-end", "foreign-run-header", "corrupt-gzip", "gzip-byte-limit", "ndjson-record-limit"])
def test_actual_worker_hostile_framing_has_safe_terminal_state_and_idempotent_redelivery(security_data, security_redis, monkeypatch, tmp_path, corpus):
    executable = os.getenv("SECURITY_TEST_WORKER_PYTHON")
    if not executable:
        pytest.skip("SECURITY_TEST_WORKER_PYTHON must provide the worker's locked dependencies for the disposable campaign")
    data = security_data
    headers = data.credential("operator")
    settings = get_settings().model_copy(update={"artifact_storage_path": str(tmp_path),
        "artifact_storage_min_free_bytes": 0, "artifact_storage_min_free_percent": 0})
    monkeypatch.setattr(runs, "get_settings", lambda: settings)
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    stream = "security:hostile-delivery:" + data.prefix
    monkeypatch.setattr(queue_service, "_redis", security_redis)
    monkeypatch.setattr(queue_service, "STREAM_NAME", stream)
    monkeypatch.setattr(runs.rate_limiter, "_redis", security_redis)
    with data.factory.begin() as db:
        db.execute(text("INSERT INTO policy_configuration_runtime(singleton,cutover_at) VALUES(true,now()-interval '1 day') ON CONFLICT(singleton) DO NOTHING"))
        run = ScanRun(project_id=data.a.project, name="Synthetic rejected artifact")
        db.add(run)
        db.flush()
        run_id = str(run.id)
    now = datetime.now(tz=UTC).isoformat()
    records = [
        {"type": "run_meta", "schema_version": 1, "tool": "synthetic-security", "tool_version": "1.0.0", "run_id": run_id, "started_at": now},
        {"type": "endpoint", "run_id": run_id, "endpoint_key": "synthetic-loopback.invalid"},
        {"type": "run_end", "run_id": run_id, "finished_at": now, "stats": {"endpoints": 1, "resources": 0, "items": 0, "errors": 0}},
    ]
    if corpus == "missing-end":
        records.pop()
    elif corpus == "foreign-run-header":
        import uuid
        records[0]["run_id"] = str(uuid.uuid4())
    elif corpus in {"gzip-byte-limit", "ndjson-record-limit"}:
        records[0]["padding"] = "x" * 8192
    payload = b"".join(json.dumps(record).encode() + b"\n" for record in records)
    compressed = corpus in {"corrupt-gzip", "gzip-byte-limit"}
    if compressed:
        payload = gzip.compress(payload, mtime=0)
    if corpus == "corrupt-gzip":
        payload = payload[:-8]
    filename = "artifact.ndjson.gz" if compressed else "artifact.ndjson"
    environment = {**os.environ, "ARTIFACT_STORAGE_PATH": str(tmp_path), "WORKER_HEARTBEAT_PATH": str(tmp_path / "heartbeat.json")}
    # Exercise the actual configured lower bounds with small controlled input,
    # rather than allocating the production maximum-sized hostile payload.
    if corpus == "gzip-byte-limit":
        environment["INGEST_GZIP_MAX_BYTES"] = "1024"
    if corpus == "ndjson-record-limit":
        environment["INGEST_MAX_RECORD_BYTES"] = "1024"
    # Existing import semantics bind producer run IDs to the authorized DB run;
    # a different producer header must never select another database run.
    rebound = corpus == "foreign-run-header"
    outcome, expected_status = ("complete", "COMPLETE") if rebound else ("failed", "FAILED")
    expected_counts = [1, 0, 0, 0] if rebound else [0, 0, 0, 0]
    try:
        with data.client() as api:
            uploaded = api.post(f"/projects/{data.a.project}/runs/{run_id}/artifact", headers={**headers,
                "If-None-Match": "*", "Content-Type": "application/gzip" if compressed else "application/x-ndjson",
                "X-Artifact-Filename": filename}, content=payload)
        assert uploaded.status_code == 200 and uploaded.json()["queued"] is True
        selected = tmp_path / uploaded.json()["artifact_key"]
        assert selected.read_bytes() == payload
        security_redis.xadd(stream, security_redis.xrange(stream)[0][1])
        schema = data.engine.get_execution_options()["schema_translate_map"][None]
        result = subprocess.run([executable, "-c", WORKER_DRIVER], cwd=Path(__file__).parents[1], env=environment,
            input=json.dumps({"stream": stream, "schema": schema, "run": run_id, "outcome": outcome, "counts": expected_counts}),
            text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stderr[-3000:]
        assert json.loads(result.stdout.splitlines()[-1]) == {"outcomes": [outcome, "ignored", "ignored"], "counts": expected_counts, "status": expected_status}
        assert selected.read_bytes() == payload
        with data.factory() as db:
            import uuid
            terminal = db.get(ScanRun, uuid.UUID(run_id))
            assert terminal.status.value == expected_status
            if not rebound:
                assert terminal.ingest_progress["retryable"] is False
                assert terminal.ingest_progress.get("next_retry_at") is None
            assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.object_id == run_id,
                AuditEvent.action == ("INGEST_COMPLETED" if rebound else "INGEST_FAILED"))) == 1
    finally:
        security_redis.delete(stream)
