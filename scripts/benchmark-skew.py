#!/usr/bin/env python3
"""Bounded dense evidence/history and real streamed-worker synthetic profiles.

Requires a separately created, empty ss_benchmark_* database. Never migrates,
resets or drops a database; never reads .env. Seed is deliberately fixed-size.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import resource
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from profile_format import ProfileWriter, prune

spec = importlib.util.spec_from_file_location("benchmark_app", Path(__file__).with_name("benchmark-app.py"))
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)
SEED = "share-sentinel-synthetic-benchmark-v2"
DENSE_RUNS = 50
ENTRIES_PER_ASSESSMENT = 1000


def source_hash(root, package):
    digest = hashlib.sha256()
    for path in sorted((root / package).rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def assert_source(root, package, expected):
    if not (root / package / "main.py").is_file() or (root / package).is_symlink():
        raise ValueError("mounted source package is absent or symlinked")
    actual = source_hash(root, package)
    if actual != expected:
        raise ValueError("mounted source does not match expected tree hash")
    return actual


def seed(settings):
    # Reuse the reviewed sparse seeder at only10k items, never the million-row
    # fixture. It refuses nonempty projects before inserting anything.
    benchmark.SIZES = (10_000,)
    benchmark.seed(settings)
    from app.db import engine
    from app.models import Endpoint, PermissionAssessment, Resource, ScanRun
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    with engine.connect() as connection:
        manifest = connection.execute(text("SELECT manifest FROM benchmark_manifest WHERE id=1")).scalar_one()
    row = manifest["datasets"][0]
    with Session(engine) as db:
        runs = list(
            db.query(ScanRun).filter(ScanRun.project_id == uuid.UUID(row["project_id"])).order_by(ScanRun.created_at)
        )
        assert len(runs) == DENSE_RUNS
        for run in runs:
            if str(run.id) == row["run_id"]:
                resources = list(db.query(Resource).filter(Resource.run_id == run.id).order_by(Resource.id).limit(2))
            else:
                endpoint = Endpoint(run_id=run.id, endpoint_key="synthetic-history.invalid", provider="smb")
                db.add(endpoint)
                db.flush()
                resources = [
                    Resource(
                        run_id=run.id,
                        endpoint_id=endpoint.id,
                        resource_type="smb_share",
                        name=f"Synthetic history {n}",
                        access_level="readable",
                        provider="smb",
                        identity_key=f"{n:064x}",
                    )
                    for n in range(2)
                ]
                db.add_all(resources)
                db.flush()
                db.execute(
                    text("""INSERT INTO items(run_id,resource_id,path,name,is_dir,size_bytes,provider,deleted,identity_key)
                  SELECT :run,(CAST(:resources AS bigint[]))[1+g%2],'/synthetic/history-'||g,'synthetic-'||g||'.ext'||lpad(g::text,4,'0')||repeat('x',200),false,1024,'smb',false,lpad(to_hex(g),64,'0')
                  FROM generate_series(1,200) g"""),
                    {"run": run.id, "resources": [r.id for r in resources]},
                )
            db.execute(
                text(
                    "UPDATE items SET name='synthetic-'||id||'.ext'||lpad((id%200)::text,4,'0')||repeat('x',200),provider_item_id='synthetic-provider-'||id,provider_parent_id='synthetic-parent-'||resource_id,web_url='https://synthetic.invalid/item/'||id WHERE run_id=:run"
                ),
                {"run": run.id},
            )
            totals = db.execute(
                text(
                    "SELECT count(*) FILTER(WHERE NOT deleted),count(*) FILTER(WHERE NOT deleted AND NOT is_dir),count(*) FILTER(WHERE NOT deleted AND is_dir) FROM items WHERE run_id=:run"
                ),
                {"run": run.id},
            ).one()
            extensions = db.execute(
                text(
                    "SELECT substring(name FROM '\\.[^.]+$') ext,count(*) FROM items WHERE run_id=:run AND NOT deleted AND NOT is_dir GROUP BY ext ORDER BY count(*) DESC,ext"
                ),
                {"run": run.id},
            ).all()
            aggregate = {
                "schema_version": 1,
                "state": "complete",
                "semantics": "active_normalized_items_v1",
                "generated_at": datetime.now(UTC).isoformat(),
                "items": totals[0],
                "files": totals[1],
                "directories": totals[2],
                "file_types": len(extensions),
                "extensions": [{"ext": ext, "count": count} for ext, count in extensions],
                "extensions_materialized": len(extensions),
                "extensions_truncated": False,
                "extension_limit": 2048,
            }
            run.summary = {
                "items": int(totals[0]),
                "resources": 2 if str(run.id) != row["run_id"] else 1000,
                "endpoints": 1,
                "errors": 0,
                "_inventory_aggregate": aggregate,
            }
            db.execute(
                text("""INSERT INTO permission_principals(run_id,provider,principal_key,identifier_namespace,authority,native_id,kind,resolution_state)
              SELECT :run,'smb',lpad(to_hex(g),64,'0'),'windows_sid','synthetic-domain','S-1-5-21-1-2-3-'||g,'user','resolved' FROM generate_series(1,100) g"""),
                {"run": run.id},
            )
            for library in resources:
                assessment = PermissionAssessment(
                    run_id=run.id,
                    resource_id=library.id,
                    assessment_key=hashlib.sha256(str(library.id).encode()).hexdigest(),
                    subject_kind="resource",
                    subject_key=library.identity_key,
                    provider="smb",
                    semantics="direct_permissions",
                    permission_surface="share",
                    method="synthetic",
                    assessment_state="partial",
                    selection_scope="selected_resources",
                    selection_coverage="complete",
                    retrieval_coverage="complete",
                    provider_visibility="partial",
                    semantic_coverage="direct_permissions",
                    principal_resolution="resolved",
                    effective_access_status="not_computed",
                    entries_observed=ENTRIES_PER_ASSESSMENT,
                    entries_emitted=ENTRIES_PER_ASSESSMENT,
                )
                db.add(assessment)
                db.flush()
                db.execute(
                    text("""INSERT INTO permission_entries(run_id,assessment_id,principal_id,entry_key,ordinal,entry_kind,entry_effect,normalized_rights,inherited_state,evidence_hash,provider_details)
                  SELECT :run,:assessment,p.id,lpad(to_hex(g),64,'0'),g,'access_control_entry',CASE WHEN g%10=0 THEN 'deny' ELSE 'allow' END,'["read_data"]'::jsonb,'explicit',repeat('a',64),jsonb_build_object('synthetic',true,'ordinal',g)
                  FROM generate_series(1,1000) g JOIN permission_principals p ON p.run_id=:run AND p.principal_key=lpad(to_hex(1+g%100),64,'0')"""),
                    {"run": run.id, "assessment": assessment.id},
                )
            db.commit()
        counts = {
            name: int(db.execute(text("SELECT count(*) FROM " + table)).scalar_one())
            for name, table in [
                ("runs", "scan_runs"),
                ("items", "items"),
                ("resources", "resources"),
                ("permission_assessments", "permission_assessments"),
                ("permission_entries", "permission_entries"),
                ("principals", "permission_principals"),
            ]
        }
        assert counts["permission_entries"] == 100_000 and counts["runs"] == 50 and counts["items"] == 19_800
        counts["extensions_per_run"] = 200
        row.update(items=counts["items"], resource_id=resources[0].id, source_id=str(runs[-1].source_id))
        # resources above belonged to current by chronological iteration.
        manifest.update(seed_version=SEED, fixture_counts=counts)
        db.execute(
            text("UPDATE benchmark_manifest SET manifest=CAST(:data AS jsonb) WHERE id=1"),
            {"data": json.dumps(manifest)},
        )
        db.commit()
    # Only the owned small benchmark database, no shared/global reset.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
        db.exec_driver_sql("ANALYZE")
    return counts


def operations(dataset, cohort="all"):
    project, run, resource_id = dataset["project_id"], dataset["run_id"], dataset["resource_id"]
    rows = [
        ("/projects/{project_id}/runs", f"/projects/{project}/runs?limit=50", None),
        ("/projects/{project_id}/runs/{run_id}", f"/projects/{project}/runs/{run}", None),
        ("/projects/{project_id}/inventory/stats", f"/projects/{project}/inventory/stats", None),
        ("/projects/{project_id}/inventory/extensions", f"/projects/{project}/inventory/extensions?limit=200", None),
        (
            "/projects/{project_id}/inventory/items/search",
            f"/projects/{project}/inventory/items?q=synthetic-provider-999&limit=100",
            None,
        ),
        (
            "/projects/{project_id}/runs/{run_id}/resources/{resource_id}/access-evidence",
            f"/projects/{project}/runs/{run}/resources/{resource_id}/access-evidence?entry_limit=100",
            None,
        ),
    ]

    if cohort == "all":
        return rows
    if cohort == "search-aggregate":
        return [
            row
            for row in rows
            if row[0]
            in {
                "/projects/{project_id}/inventory/stats",
                "/projects/{project_id}/inventory/extensions",
                "/projects/{project_id}/inventory/items/search",
            }
        ]
    raise ValueError("unsupported fixed benchmark cohort")


def worker_preflight(connection):
    """Fail before creating work if the owned DB is populated/unmigrated."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    if connection.execute(text("SELECT count(*) FROM projects")).scalar_one():
        raise ValueError("worker profile requires a fresh empty benchmark database")
    try:
        ready = connection.execute(
            text("SELECT count(*) FROM policy_configuration_runtime WHERE singleton=true")
        ).scalar_one()
    except DBAPIError:
        raise ValueError("worker profile requires current migrations and policy runtime marker") from None
    if ready != 1:
        raise ValueError("worker profile requires current migrations and policy runtime marker")


def worker_environment(parent):
    """Only OS basics and explicit validated owned lab URLs enter a child."""
    from urllib.parse import urlsplit

    from sqlalchemy.engine import make_url

    database = parent.get("BENCHMARK_DATABASE_URL", "")
    redis_url = parent.get("BENCHMARK_REDIS_URL", "")
    parsed = make_url(database)
    if (
        parsed.get_backend_name() != "postgresql"
        or not __import__("re").fullmatch(r"ss_benchmark_[a-z0-9_]{1,48}", parsed.database or "")
        or parsed.host not in {"127.0.0.1", "localhost", "::1"}
        or parsed.query
    ):
        raise ValueError("worker child requires an owned loopback benchmark PostgreSQL URL")
    redis = urlsplit(redis_url)
    if (
        redis.scheme != "redis"
        or redis.hostname not in {"127.0.0.1", "localhost", "::1"}
        or redis.query
        or redis.fragment
    ):
        raise ValueError("worker child requires an owned loopback benchmark Redis URL")
    result = {key: parent[key] for key in ("PATH", "HOME", "TMPDIR") if key in parent}
    result.update(
        BENCHMARK_DATABASE_URL=database,
        BENCHMARK_REDIS_URL=redis_url,
        DATABASE_URL=parsed.set(drivername="postgresql").render_as_string(hide_password=False),
        REDIS_URL=redis_url,
        PYTHONDONTWRITEBYTECODE="1",
    )
    return result


def prepare_worker_environment():
    # The internal command can also be invoked directly, so sanitize before
    # importing API configuration or the worker's module-global clients.
    environment = worker_environment(os.environ)
    os.environ.clear()
    os.environ.update(environment)


def start_worker(command, diagnostic):
    descriptor = os.open(diagnostic, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    def bounded_child_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))

    with os.fdopen(descriptor, "wb") as stream:
        return subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=stream,
            preexec_fn=bounded_child_output,
            env=worker_environment(os.environ),
        )


def worker_child(args):
    # Explicit source assertion before importing worker code; never assume a
    # Docker tag or --revision proves which bind-mounted source ran.
    assert_source(args.worker_root, "worker", args.expected_tree_sha256)
    sys.path.insert(0, str(args.worker_root))
    import psycopg
    import redis

    from worker import main

    captured = {}
    waiting_commit = False

    class Connection(psycopg.Connection):
        def commit(self):
            super().commit()
            if waiting_commit and "ingest_commit" not in captured:
                captured["ingest_commit"] = time.time()

    main.connect_database = lambda: Connection.connect(
        os.environ["BENCHMARK_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1),
        options="-cstatement_timeout=30000 -clock_timeout=3000",
    )
    original = main.update_run_status

    def status(connection, run_id, state, *values, **kwargs):
        nonlocal waiting_commit
        result = original(connection, run_id, state, *values, **kwargs)
        if state == "INGESTING":
            waiting_commit = True
        return result

    main.update_run_status = status
    main.ARTIFACT_STORAGE_PATH = str(args.artifact_root)
    main.WORKER_HEARTBEAT_PATH = str(args.artifact_root / "heartbeat.json")
    client = redis.Redis.from_url(os.environ["BENCHMARK_REDIS_URL"], decode_responses=True, socket_timeout=5)
    try:
        response = client.xreadgroup("synthetic-profile", "synthetic-profile", {args.stream: ">"}, count=1, block=5000)
        dispatched = time.time()
        if not response:
            raise RuntimeError("synthetic queue did not return an owned entry")
        identifier, fields = response[0][1][0]
        if fields.get("run_id") != args.run_id:
            raise RuntimeError("synthetic queue entry mismatch")
        enqueued = int(identifier.split("-", 1)[0]) / 1000
        result = main.process_job(fields)
        finished = time.time()
        if result != "complete":
            raise RuntimeError("synthetic worker did not complete")
        assert client.xack(args.stream, "synthetic-profile", identifier) == 1
        assert client.xpending(args.stream, "synthetic-profile")["pending"] == 0
        payload = {
            "outcome": result,
            "worker_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
            "enqueued_to_dispatch_ms": (dispatched - enqueued) * 1000,
            "enqueued_to_ingest_commit_ms": (captured["ingest_commit"] - enqueued) * 1000,
            "dispatch_to_complete_ms": (finished - dispatched) * 1000,
            "run_age_at_dispatch_ms": (dispatched - args.run_created) * 1000,
        }
        args.child_result.write_text(json.dumps(payload))
        args.child_result.chmod(0o600)
    finally:
        client.close()


def worker_measure(settings, args):
    if sys.platform != "linux":
        raise ValueError("worker RSS measurement requires Linux")
    import redis
    from app.db import engine
    from app.models import ScanRun
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    generator_spec = importlib.util.spec_from_file_location(
        "capacity", Path(__file__).with_name("generate-capacity-artifact.py")
    )
    generator = importlib.util.module_from_spec(generator_spec)
    generator_spec.loader.exec_module(generator)

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 12, 20, tzinfo=UTC)
            return value if tz is not None else value.replace(tzinfo=None)

    generator.datetime = FixtureClock
    with engine.connect() as connection:
        worker_preflight(connection)
    before = assert_source(args.worker_root, "worker", args.expected_tree_sha256)
    writer = ProfileWriter(args.output)
    import tempfile

    scratch = tempfile.TemporaryDirectory(prefix="c1-input-", dir=args.output)
    artifact_root = Path(scratch.name)
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)
    samples = []
    deadline = time.monotonic() + args.max_seconds
    try:
        for size in (10_000, 50_000):
            for repetition in range(args.repetitions):
                if time.monotonic() >= deadline:
                    raise TimeoutError("synthetic worker admission budget expired")
                # Dedicated run in the owned small fixture DB; no auto-comparison
                # source association: generator has no authoritative source.
                with Session(engine) as db:
                    from app.models import Project

                    project = Project(
                        id=uuid.uuid5(uuid.NAMESPACE_URL, f"synthetic-worker-project-{size}-{repetition}"),
                        name=f"Synthetic worker profile {size}-{repetition}",
                    )
                    db.add(project)
                    db.flush()
                    run = ScanRun(
                        id=uuid.uuid5(uuid.NAMESPACE_URL, f"synthetic-worker-run-{size}-{repetition}"),
                        project_id=project.id,
                        name="Synthetic streamed ingest",
                    )
                    db.add(run)
                    db.flush()
                    project_id, run_id = str(project.id), str(run.id)
                    db.commit()
                    created = db.get(ScanRun, run.id).created_at.timestamp()
                key = f"projects/{project_id}/runs/{run_id}/artifact.ndjson"
                path = artifact_root / key
                generated = generator.generate(
                    argparse.Namespace(
                        endpoints=1,
                        shares_per_endpoint=10,
                        items_per_share=size // 10,
                        run_id=uuid.UUID(run_id),
                        output=path,
                    )
                )
                with Session(engine) as db:
                    run = db.get(ScanRun, uuid.UUID(run_id))
                    from app.enums import RunStatus

                    run.status = RunStatus.UPLOADED
                    run.artifact_key = key
                    run.artifact_size = path.stat().st_size
                    run.artifact_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
                    run.artifact_content_type = "application/x-ndjson"
                    db.commit()
                stream = "ss:benchmark:" + uuid.uuid4().hex
                child_result = artifact_root / ("result-" + uuid.uuid4().hex + ".json")
                try:
                    client.xgroup_create(stream, "synthetic-profile", id="0", mkstream=True)
                    client.xadd(
                        stream,
                        {"run_id": run_id, "project_id": project_id, "artifact_key": key},
                        maxlen=4,
                        approximate=False,
                    )
                    time.sleep(0.25)  # Explicit synthetic queue hold; not overload.
                    command = [
                        sys.executable,
                        __file__,
                        "worker-child",
                        "--application-root",
                        str(args.application_root),
                        "--output",
                        str(args.output),
                        "--revision",
                        args.revision,
                        "--worker-root",
                        str(args.worker_root),
                        "--expected-tree-sha256",
                        before,
                        "--artifact-root",
                        str(artifact_root),
                        "--stream",
                        stream,
                        "--run-id",
                        run_id,
                        "--run-created",
                        str(created),
                        "--child-result",
                        str(child_result),
                    ]
                    started = time.perf_counter()
                    sampled_peak = 0
                    child_budget = min(180, max(0, deadline - time.monotonic()))
                    # Suppress raw worker logs (contain synthetic IDs/paths); no
                    # exception text becomes a retained profile artifact.
                    diagnostic = args.output / ("worker-diagnostic-" + uuid.uuid4().hex + ".log")
                    process = start_worker(command, diagnostic)
                    try:
                        while process.poll() is None:
                            if time.perf_counter() - started > child_budget:
                                raise TimeoutError("synthetic worker exceeded bounded child deadline")
                            try:
                                for line in Path(f"/proc/{process.pid}/status").read_text().splitlines():
                                    if line.startswith("VmRSS:"):
                                        sampled_peak = max(sampled_peak, int(line.split()[1]) * 1024)
                            except FileNotFoundError:
                                pass
                            time.sleep(0.02)
                        if process.returncode != 0:
                            raise RuntimeError("synthetic worker child failed; inspect only owned synthetic run state")
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=5)
                    sample = {
                        "route_template": "worker:ingest",
                        "method": "JOB",
                        "phase": "first",
                        "dataset_items": size,
                        "sample": repetition,
                        "readers": 1,
                        "duration_ms": (time.perf_counter() - started) * 1000,
                        "artifact_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "artifact_bytes": path.stat().st_size,
                        "artifact_records": generated[0],
                        "worker_sampled_peak_rss_bytes": sampled_peak,
                        **json.loads(child_result.read_text()),
                    }
                    with Session(engine) as db:
                        from app.models import Item
                        from sqlalchemy import func

                        actual = db.scalar(
                            select(func.count()).select_from(Item).where(Item.run_id == uuid.UUID(run_id))
                        )
                        assert actual == size and db.get(ScanRun, uuid.UUID(run_id)).status.value == "COMPLETE"
                    diagnostic.unlink()
                    writer.write(sample)
                    samples.append(sample)
                finally:
                    client.delete(stream)  # Only unguessable stream this process created.
                    # No artifact data/raw child files in final bounded profile.
                    import shutil

                    shutil.rmtree(artifact_root / "projects" / project_id)
                    child_result.unlink(missing_ok=True)
        (artifact_root / "heartbeat.json").unlink(missing_ok=True)
        (artifact_root / "projects").rmdir()
        after = source_hash(args.worker_root, "worker")
        return writer.close(
            {
                "application_revision": args.revision,
                "application_tree_sha256": before,
                "source_unchanged": before == after,
                "driver": "worker-redis-process",
                "data_seed": SEED,
                "workload": "streamed-ingest-v1",
                "python_version": __import__("platform").python_version(),
                "dataset_items": [10000, 50000],
                "reader_levels": [1],
                "summary": [
                    {
                        "route_template": "worker:ingest",
                        "dataset_items": size,
                        "readers": 1,
                        "samples": len(rows),
                        "p50_ms": benchmark.percentile([s["duration_ms"] for s in rows], 0.5),
                        "p95_ms": benchmark.percentile([s["duration_ms"] for s in rows], 0.95),
                        "maximum_ms": max(s["duration_ms"] for s in rows),
                        "max_worker_peak_rss_bytes": max(s["worker_peak_rss_bytes"] for s in rows),
                    }
                    for size in (10000, 50000)
                    if (rows := [s for s in samples if s["dataset_items"] == size])
                ],
            }
        )
    finally:
        client.close()
        scratch.cleanup()


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["seed", "measure", "worker", "worker-child"])
    parser.add_argument("--application-root", type=Path, required=True)
    parser.add_argument("--worker-root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--expected-tree-sha256", required=True)
    parser.add_argument("--cohort", choices=["all", "search-aggregate"], default="all")
    parser.add_argument("--repetitions", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--max-seconds", type=int, choices=range(60, 601), default=600)
    for key in ("artifact-root", "child-result"):
        parser.add_argument("--" + key, type=Path)
    for key in ("stream", "run-id"):
        parser.add_argument("--" + key)
    parser.add_argument("--run-created", type=float)
    return parser.parse_args()


def main():
    args = arguments()
    if not __import__("re").fullmatch(r"[0-9a-f]{7,64}", args.revision):
        raise ValueError("exact source revision required")
    if args.command == "worker-child":
        prepare_worker_environment()
        benchmark.configure(args.application_root)
        if not __import__("re").fullmatch(r"ss:benchmark:[a-f0-9]{32}", args.stream or ""):
            raise ValueError("synthetic stream name required")
        uuid.UUID(args.run_id)
        worker_child(args)
        return 0
    assert_source(
        args.worker_root if args.command == "worker" else args.application_root,
        "worker" if args.command == "worker" else "app",
        args.expected_tree_sha256,
    )
    settings = benchmark.configure(args.application_root)
    if args.command != "seed":
        prune(args.output)
    if args.command == "seed":
        result = seed(settings)
    elif args.command == "measure":
        benchmark.SIZES = (19800,)
        benchmark.SEED_VERSION = SEED
        benchmark.operations = lambda dataset: operations(dataset, args.cohort)
        args.workload = "dense-permission-history-v1"
        result = str(benchmark.measure(settings, args))
    else:
        result = str(worker_measure(settings, args))
    print(json.dumps({"result": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
