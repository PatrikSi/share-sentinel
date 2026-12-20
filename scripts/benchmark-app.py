#!/usr/bin/env python3
"""Synthetic-only PostgreSQL/ASGI benchmark. Never accepts an existing product DB."""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import importlib.metadata
import json
import logging
import math
import os
import platform
import re
import sys
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from profile_format import ProfileWriter, prune, sanitize_plan

SIZES = (10_000, 100_000, 1_000_000)
REQUEST_STATS = contextvars.ContextVar("benchmark_request_stats", default=None)
SEED_VERSION = "share-sentinel-synthetic-benchmark-v1"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["seed", "measure", "prune"])
    parser.add_argument("--application-root", type=Path, default=Path(__file__).resolve().parents[1] / "api")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3, choices=range(1, 11))
    parser.add_argument(
        "--max-seconds",
        type=int,
        default=600,
        choices=range(60, 1801),
        help="Stop admitting new samples at this elapsed budget; in-flight database timeouts still apply",
    )
    parser.add_argument(
        "--revision", required=True, help="Exact source commit; also records the actual Python source tree hash"
    )
    return parser.parse_args()


def configure(application_root: Path):
    from sqlalchemy.engine import make_url

    url = os.environ.get("BENCHMARK_DATABASE_URL", "")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or not re.fullmatch(
        r"ss_benchmark_[a-z0-9_]{1,48}", parsed.database or ""
    ):
        raise ValueError("BENCHMARK_DATABASE_URL must name a dedicated ss_benchmark_* PostgreSQL database")
    if parsed.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("benchmark PostgreSQL must be explicitly published on loopback")
    redis_url = os.environ.get("BENCHMARK_REDIS_URL", "")
    from urllib.parse import urlsplit

    redis = urlsplit(redis_url)
    if redis.scheme != "redis" or redis.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("BENCHMARK_REDIS_URL must identify a disposable loopback Redis")
    sys.path.insert(0, str(application_root.resolve()))
    from app import config

    # Do not read the repository .env or inherit a deployment configuration.
    settings = config.Settings(
        _env_file=None,
        app_env="testing",
        database_url=url,
        redis_url=redis_url,
        oidc_enabled=False,
        seed_admin_email=None,
        seed_admin_password=None,
        auth_cookie_secure=False,
        api_database_pool_size=10,
        api_database_max_overflow=10,
        auth_login_max_attempts=1000,
        jwt_secret="SyntheticBenchmarkJwtSecret012345678901234567890123456789",
        token_pepper="SyntheticBenchmarkPepper012345678901234567890123456789",
    )
    config.get_settings = lambda: settings
    return settings


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted((root / "app").rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def seed(settings) -> dict:
    from app.db import engine
    from app.enums import ProjectRole, RunStatus
    from app.models import (
        CollectionSource,
        Endpoint,
        Finding,
        Project,
        ProjectMember,
        Resource,
        RunComparison,
        ScanRun,
        User,
    )
    from app.security import hash_password
    from sqlalchemy import func, select, text
    from sqlalchemy.orm import Session

    now = datetime.now(tz=UTC)
    result = {"seed_version": SEED_VERSION, "datasets": []}
    with engine.begin() as connection:
        # A nonempty unrelated database fails rather than being reset/cleaned.
        if connection.execute(text("SELECT count(*) FROM projects")).scalar_one():
            raise ValueError("seed requires an empty, already-migrated dedicated benchmark database")
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS benchmark_manifest (id integer PRIMARY KEY CHECK(id=1), manifest jsonb NOT NULL)"
            )
        )
    with Session(engine) as db:
        user = User(
            email="synthetic-benchmark@example.com",
            password_hash=hash_password("SyntheticBenchmarkPassword123!"),
            is_active=True,
            is_approved=True,
        )
        db.add(user)
        db.flush()
        result["user_id"] = str(user.id)
        for size in SIZES:
            project = Project(name=f"Synthetic benchmark {size}")
            db.add(project)
            db.flush()
            db.add(ProjectMember(project_id=project.id, user_id=user.id, role=ProjectRole.ADMIN))
            source = CollectionSource(
                project_id=project.id,
                source_key=uuid.uuid4().hex,
                display_name="Synthetic collection",
                provider="smb",
                expected_interval_seconds=3600,
                last_success_at=now,
            )
            db.add(source)
            db.flush()
            runs = []
            for ordinal in range(50):
                count = size if ordinal == 49 else 0
                aggregate = {
                    "schema_version": 1,
                    "state": "complete",
                    "semantics": "active_normalized_items_v1",
                    "generated_at": now.isoformat(),
                    "items": count,
                    "files": count,
                    "directories": 0,
                    "file_types": 1 if count else 0,
                    "extensions": [{"ext": ".txt", "count": count}] if count else [],
                    "extensions_materialized": 1 if count else 0,
                    "extensions_truncated": False,
                    "extension_limit": 200,
                }
                run = ScanRun(
                    project_id=project.id,
                    source_id=source.id,
                    name=f"Synthetic observation {ordinal}",
                    status=RunStatus.COMPLETE,
                    created_at=now - timedelta(hours=50 - ordinal),
                    artifact_sha256="a" * 64,
                    summary={
                        "items": count,
                        "resources": 1000 if count else 0,
                        "endpoints": 20 if count else 0,
                        "errors": 0,
                        "_inventory_aggregate": aggregate,
                    },
                    collection_context={
                        "provider": "smb",
                        "metadata": {
                            "structural_complete": True,
                            "content_complete": True,
                            "files_included": True,
                            "permissions_assessed": False,
                        },
                    },
                )
                db.add(run)
                runs.append(run)
            db.flush()
            current = runs[-1]
            endpoints = []
            for ordinal in range(20):
                endpoint = Endpoint(
                    run_id=current.id,
                    endpoint_key=f"synthetic-endpoint-{ordinal}",
                    hostname=f"synthetic-host-{ordinal}",
                    provider="smb",
                )
                db.add(endpoint)
                endpoints.append(endpoint)
            db.flush()
            resources = []
            for ordinal in range(1000):
                resource = Resource(
                    run_id=current.id,
                    endpoint_id=endpoints[ordinal % 20].id,
                    resource_type="smb_share",
                    name=f"Synthetic resource {ordinal}",
                    access_level="readable",
                    provider="smb",
                    access_capabilities={
                        "file_create": {"status": "allowed" if ordinal % 10 == 0 else "denied"},
                        "_metadata": {"complete": True},
                    },
                    permission_summary={"state": "partial" if ordinal % 7 == 0 else "unknown"},
                    identity_key=hashlib.sha256(f"synthetic-resource-{ordinal}".encode()).hexdigest(),
                )
                db.add(resource)
                resources.append(resource)
            db.flush()
            # SQL generation keeps seed memory bounded even for the million-item case.
            for start in range(1, size + 1, 10_000):
                db.execute(
                    text("""INSERT INTO items(run_id,resource_id,path,name,is_dir,size_bytes,provider,deleted,identity_key)
                SELECT :run_id, (CAST(:resources AS bigint[]))[CASE WHEN g%10<8 THEN 1+g%8 ELSE 1+g%1000 END],
                    '/synthetic/item-'||g::text, 'synthetic-'||g::text||CASE WHEN g%7=0 THEN '.csv' ELSE '.txt' END,
                    g%23=0, CASE WHEN g%23=0 THEN NULL ELSE (g%1048576)::bigint END, 'smb', g%17=0,
                    lpad(to_hex(g),64,'0') FROM generate_series(CAST(:start AS integer),CAST(:end AS integer)) g"""),
                    {
                        "run_id": current.id,
                        "resources": [resource.id for resource in resources],
                        "start": start,
                        "end": min(size, start + 9_999),
                    },
                )
            totals = db.execute(
                text(
                    "SELECT count(*) FILTER(WHERE NOT deleted),count(*) FILTER(WHERE NOT deleted AND NOT is_dir),count(*) FILTER(WHERE NOT deleted AND is_dir) FROM items WHERE run_id=:run"
                ),
                {"run": current.id},
            ).one()
            extensions = db.execute(
                text(
                    "SELECT substring(name FROM '\\.[^.]+$') ext,count(*) FROM items WHERE run_id=:run AND NOT deleted AND NOT is_dir GROUP BY ext ORDER BY count(*) DESC,ext"
                ),
                {"run": current.id},
            ).all()
            aggregate = {
                **current.summary["_inventory_aggregate"],
                "items": totals[0],
                "files": totals[1],
                "directories": totals[2],
                "file_types": len(extensions),
                "extensions": [{"ext": extension, "count": count} for extension, count in extensions],
                "extensions_materialized": len(extensions),
            }
            current.summary = {**current.summary, "_inventory_aggregate": aggregate}
            source.last_run_id = current.id
            comparison = RunComparison(
                project_id=project.id,
                source_id=source.id,
                baseline_run_id=runs[-2].id,
                current_run_id=current.id,
                algorithm_version="resource-evidence-v3",
                options_hash="a" * 64,
                state="complete",
                compatibility={"status": "compatible", "structural_interpretable": True},
                summary={"total": 0},
            )
            db.add(comparison)
            db.flush()
            for ordinal in range(200):
                db.add(
                    Finding(
                        project_id=project.id,
                        source_id=source.id,
                        policy_id="smb.write_observed",
                        policy_version=1,
                        dedupe_key=hashlib.sha256(f"synthetic-finding-{ordinal}".encode()).hexdigest(),
                        title=f"Synthetic finding {ordinal}",
                        description="Synthetic retained evidence only",
                        severity="high" if ordinal % 5 == 0 else "low",
                        status="resolved" if ordinal % 7 == 0 else "open",
                        latest_run_id=current.id,
                        evidence={"state": "exact", "summary": "Synthetic fixture"},
                    )
                )
            db.flush()
            actual = db.execute(
                select(func.count()).select_from(Resource).where(Resource.run_id == current.id)
            ).scalar_one()
            readers = []
            for ordinal in range(20):
                reader = User(
                    email=f"synthetic-reader-{size}-{ordinal}@example.com",
                    password_hash=user.password_hash,
                    is_active=True,
                    is_approved=True,
                )
                db.add(reader)
                db.flush()
                db.add(ProjectMember(project_id=project.id, user_id=reader.id, role=ProjectRole.VIEWER))
                readers.append({"id": str(reader.id), "email": reader.email})
            result["datasets"].append(
                {
                    "items": size,
                    "project_id": str(project.id),
                    "run_id": str(current.id),
                    "comparison_id": str(comparison.id),
                    "resources": actual,
                    "retained_runs": 50,
                    "readers": readers,
                }
            )
            db.commit()
        db.execute(
            text("INSERT INTO benchmark_manifest(id,manifest) VALUES(1,CAST(:manifest AS jsonb))"),
            {"manifest": json.dumps(result)},
        )
        db.commit()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text("ANALYZE"))
    return {"seed_version": SEED_VERSION, "dataset_items": list(SIZES), "retained_runs_per_project": 50}


def percentile(values, quantile):
    """Empirical nearest-rank percentile; small cohorts remain explicitly small."""
    if not values or not 0 < quantile <= 1:
        raise ValueError("nonempty samples and a quantile in (0,1] are required")
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * quantile) - 1]


def measure(settings, args) -> Path:
    import sqlalchemy
    from fastapi import Request
    from fastapi.testclient import TestClient
    from sqlalchemy import event, text
    from sqlalchemy.pool import QueuePool

    class ObservedPool(QueuePool):
        def _do_get(self):
            start = time.perf_counter()
            result = super()._do_get()
            stats = REQUEST_STATS.get()
            if stats is not None:
                stats["pool_wait_ms"] += (time.perf_counter() - start) * 1000
            return result

    # Instrument creation instead of replacing engine.pool: replacement discards
    # SQLAlchemy's dialect/on-connect initialization (including LIKE escaping).
    if "app.db" in sys.modules:
        raise ValueError("measurement must start in its own fresh process")
    original_create = sqlalchemy.create_engine

    def observed_create(*args, **kwargs):
        kwargs["poolclass"] = ObservedPool
        return original_create(*args, **kwargs)

    sqlalchemy.create_engine = observed_create
    try:
        from app.db import engine
    finally:
        sqlalchemy.create_engine = original_create
    from app.main import app
    from app.security import make_access_token

    query_metrics = {}
    query_lock = threading.Lock()

    @event.listens_for(engine, "before_cursor_execute")
    def before(connection, cursor, statement, parameters, context, executemany):
        context._benchmark_started = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(connection, cursor, statement, parameters, context, executemany):
        stats = REQUEST_STATS.get()
        if stats is not None:
            stats["sql_queries"] += 1
            duration = (time.perf_counter() - context._benchmark_started) * 1000
            stats["sql_total_ms"] += duration
            fingerprint = hashlib.sha256(statement.encode()).hexdigest()
            stats["sql_fingerprints"].add(fingerprint)
            # Raw parameterised SQL lives only in this synthetic process long
            # enough to EXPLAIN a bounded allowlist; it is never an artifact.
            if (
                statement.lstrip().upper().startswith("SELECT")
                and any(phrase in statement for phrase in ("FROM items", "FROM resources"))
                and "FOR UPDATE" not in statement.upper()
            ):
                with query_lock:
                    if fingerprint in query_metrics or (len(query_metrics) < 128 and len(statement) < 65536):
                        old = query_metrics.get(fingerprint, {"count": 0, "total_ms": 0.0, "maximum_ms": 0.0})
                        query_metrics[fingerprint] = {
                            "statement": statement,
                            "parameters": parameters,
                            "count": old["count"] + 1,
                            "total_ms": old["total_ms"] + duration,
                            "maximum_ms": max(old["maximum_ms"], duration),
                        }

    with engine.connect() as connection:
        manifest = connection.execute(text("SELECT manifest FROM benchmark_manifest WHERE id=1")).scalar_one()
        database_version = connection.execute(text("SHOW server_version")).scalar_one()
    if manifest.get("seed_version") != SEED_VERSION:
        raise ValueError("benchmark seed marker does not match")
    uuid.UUID(manifest["user_id"])
    datasets = manifest.get("datasets")
    if not isinstance(datasets, list) or sorted(row.get("items", 0) for row in datasets) != list(SIZES):
        raise ValueError("benchmark dataset envelope does not match")
    for row in datasets:
        for key in ("project_id", "run_id", "comparison_id"):
            uuid.UUID(row[key])
        if not isinstance(row.get("readers"), list) or len(row["readers"]) != 20:
            raise ValueError("benchmark requires20distinctsyntheticreadersperdataset")
        for reader in row["readers"]:
            uuid.UUID(reader["id"])
            if not re.fullmatch(r"synthetic-reader-[0-9]+-[0-9]+@example\.com", reader["email"]):
                raise ValueError("invalid synthetic reader")
    active = {}
    lock = threading.Lock()

    @app.middleware("http")
    async def observe(request: Request, call_next):
        sample_id = request.headers.get("x-synthetic-benchmark-sample", "")
        with lock:
            stats = active.get(sample_id)
        token = REQUEST_STATS.set(stats)
        try:
            return await call_next(request)
        finally:
            REQUEST_STATS.reset(token)

    writer = ProfileWriter(args.output)
    deadline = time.monotonic() + args.max_seconds
    source_before = tree_hash(args.application_root)
    samples = []
    logging.disable(logging.CRITICAL)
    for dataset in manifest["datasets"]:
        project, run, comparison = dataset["project_id"], dataset["run_id"], dataset["comparison_id"]
        operations = [
            (
                "/auth/login",
                "/auth/login",
                {"email": "synthetic-benchmark@example.com", "password": "SyntheticBenchmarkPassword123!"},
            ),
            ("/projects/{project_id}/runs", f"/projects/{project}/runs?limit=50", None),
            ("/projects/{project_id}/inventory/stats", f"/projects/{project}/inventory/stats", None),
            ("/projects/{project_id}/inventory/items", f"/projects/{project}/inventory/items?limit=100", None),
            (
                "/projects/{project_id}/inventory/items/search",
                f"/projects/{project}/inventory/items?q=synthetic-999&limit=100",
                None,
            ),
            ("/projects/{project_id}/inventory/resources", f"/projects/{project}/inventory/resources?limit=200", None),
            ("/projects/{project_id}/runs/{run_id}", f"/projects/{project}/runs/{run}", None),
            ("/projects/{project_id}/findings", f"/projects/{project}/findings?limit=100", None),
            (
                "/projects/{project_id}/comparisons/{comparison_id}",
                f"/projects/{project}/comparisons/{comparison}",
                None,
            ),
        ]
        for readers in (1, 5, 20):

            def work(reader):
                identity = dataset["readers"][reader]
                token = make_access_token(identity["id"], session_version=1)
                with TestClient(app, raise_server_exceptions=False) as client:
                    for repetition in range(args.repetitions):
                        for label, path, body in operations:
                            scenario = "search" if label.endswith("/search") else "default"
                            route = label.removesuffix("/search") if scenario == "search" else label
                            if time.monotonic() >= deadline:
                                raise TimeoutError("synthetic profile admission budget expired")
                            if route == "/auth/login":
                                body = {"email": identity["email"], "password": "SyntheticBenchmarkPassword123!"}
                            stats = {
                                "sql_queries": 0,
                                "sql_total_ms": 0.0,
                                "pool_wait_ms": 0.0,
                                "sql_fingerprints": set(),
                            }
                            sample_id = uuid.uuid4().hex
                            with lock:
                                active[sample_id] = stats
                            started = time.perf_counter()
                            try:
                                response = client.request(
                                    "POST" if body else "GET",
                                    path,
                                    json=body,
                                    headers={
                                        "Authorization": "Bearer " + token,
                                        "x-synthetic-benchmark-sample": sample_id,
                                    },
                                )
                                sample = {
                                    "route_template": route,
                                    "scenario": scenario,
                                    "method": "POST" if body else "GET",
                                    "dataset_items": dataset["items"],
                                    "readers": readers,
                                    "sample": reader * args.repetitions + repetition,
                                    "phase": "first" if repetition == 0 else "warm",
                                    "duration_ms": (time.perf_counter() - started) * 1000,
                                    "status_code": response.status_code,
                                    "response_bytes": len(response.content),
                                    **stats,
                                    "sql_fingerprints": sorted(stats["sql_fingerprints"])[:32],
                                }
                                writer.write(sample)
                                with lock:
                                    samples.append(sample)
                            finally:
                                with lock:
                                    active.pop(sample_id, None)

            with ThreadPoolExecutor(max_workers=readers) as executor:
                list(executor.map(work, range(readers)))
    groups = defaultdict(list)
    for sample in samples:
        groups[(sample["dataset_items"], sample["readers"], sample["route_template"], sample["scenario"])].append(
            sample
        )
    summary = []
    for (size, readers, route, scenario), rows in sorted(groups.items()):
        summary.append(
            {
                "dataset_items": size,
                "readers": readers,
                "route_template": route,
                "scenario": scenario,
                "samples": len(rows),
                "p50_ms": round(percentile([row["duration_ms"] for row in rows], 0.5), 3),
                "p95_ms": round(percentile([row["duration_ms"] for row in rows], 0.95), 3),
                "maximum_ms": round(max(row["duration_ms"] for row in rows), 3),
                "non_2xx": sum(not 200 <= row["status_code"] < 300 for row in rows),
                "max_sql_queries": max(row["sql_queries"] for row in rows),
                "max_pool_wait_ms": round(max(row["pool_wait_ms"] for row in rows), 3),
            }
        )
    sql_plans = []
    for fingerprint, row in sorted(query_metrics.items(), key=lambda entry: entry[1]["total_ms"], reverse=True)[:10]:
        summary_row = {
            "fingerprint": fingerprint,
            "count": row["count"],
            "total_ms": round(row["total_ms"], 3),
            "maximum_ms": round(row["maximum_ms"], 3),
        }
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
                plan = connection.exec_driver_sql(
                    "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + row["statement"], row["parameters"]
                ).scalar_one()
                summary_row["plan"] = sanitize_plan(plan[0])
        except Exception:
            summary_row["plan_unavailable"] = True
        sql_plans.append(summary_row)
    source_after = tree_hash(args.application_root)
    return writer.close(
        {
            "application_revision": args.revision,
            "application_tree_sha256": source_before,
            "source_unchanged": source_before == source_after,
            "driver": "asgi-testclient",
            "python_version": platform.python_version(),
            "database_version": database_version.split()[0],
            "data_seed": SEED_VERSION,
            "package_versions": {
                key: importlib.metadata.version(key)
                for key in ("fastapi", "starlette", "sqlalchemy", "psycopg", "pydantic", "passlib", "redis")
            },
            "cpu_count": os.cpu_count(),
            "api_pool_size": 10,
            "api_pool_overflow": 10,
            "dataset_items": list(SIZES),
            "reader_levels": [1, 5, 20],
            "summary": summary,
            "sql_plans": sql_plans,
            "limitations": [
                "Synthetic PostgreSQL rows; ASGI includes real authentication/SQL/serialization, no HTTP/network/browser timings.",
                "First means first request in this cohort, not OS/PostgreSQL cold cache. No cache flush or customer capacity claim.",
                "Empirical sample percentiles only; runs are short and the shared host may have other work.",
            ],
        }
    )


def main() -> int:
    args = arguments()
    if not re.fullmatch(r"[0-9a-f]{7,64}", args.revision):
        raise ValueError("revision must be an exact source hash")
    if args.command == "prune":
        print(json.dumps({"removed": prune(args.output)}))
        return 0
    settings = configure(args.application_root)
    if args.command == "seed":
        print(json.dumps(seed(settings)))
        return 0
    prune(args.output)
    path = measure(settings, args)
    print(json.dumps({"profile_directory": str(path)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
