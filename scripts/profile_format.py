"""Private bounded profile artifacts: no bodies, credentials, paths or query values."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path

MAX_ROWS = 5_000
MAX_BYTES = 20 * 1024 * 1024
MAX_ROW_BYTES = 8_192
MAX_MANIFEST_BYTES = 256 * 1024
RETENTION_DAYS = 7
ROUTES = frozenset(
    {
        "/healthz",
        "worker:ingest",
        "/projects/{project_id}/inventory/extensions",
        "/projects/{project_id}/sources/{source_id}/history",
        "/projects/{project_id}/runs/{run_id}/resources/{resource_id}/access-evidence",
        "/auth/login",
        "/projects/{project_id}/runs",
        "/projects/{project_id}/runs/{run_id}",
        "/projects/{project_id}/inventory/stats",
        "/projects/{project_id}/inventory/items",
        "/projects/{project_id}/inventory/resources",
        "/projects/{project_id}/findings",
        "/projects/{project_id}/comparisons/{comparison_id}",
    }
)
FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")
NUMBERS = {
    "dataset_items",
    "readers",
    "sample",
    "duration_ms",
    "response_bytes",
    "status_code",
    "sql_queries",
    "sql_total_ms",
    "pool_wait_ms",
    "sql_failed_queries",
    "sql_failed_total_ms",
    "sql_attempted_queries",
    "sql_attempted_total_ms",
    "connection_acquire_ms",
    "connection_acquire_attempts",
    "connection_acquire_failures",
    "connection_failed_acquire_ms",
    "worker_peak_rss_bytes",
    "worker_sampled_peak_rss_bytes",
    "artifact_bytes",
    "artifact_records",
    "enqueued_to_dispatch_ms",
    "enqueued_to_ingest_commit_ms",
    "dispatch_to_complete_ms",
    "run_age_at_dispatch_ms",
}


def sanitize_sample(row: dict) -> dict:
    """Allowlist rather than attempting to redact arbitrary HAR/SQL/user content."""
    route = row.get("route_template", "")
    if not isinstance(route, str) or route not in ROUTES:
        raise ValueError("a bounded route template is required")
    scenario = row.get("scenario", "default")
    if scenario not in {"default", "search"} or (
        scenario == "search" and route != "/projects/{project_id}/inventory/items"
    ):
        raise ValueError("unsupported route scenario")
    result = {"route_template": route, "method": row.get("method", "GET"), "scenario": scenario}
    if result["method"] not in {"GET", "POST", "JOB"} or ((route == "worker:ingest") != (result["method"] == "JOB")):
        raise ValueError("unsupported sample method")
    outcome = row.get("outcome")
    if outcome is not None:
        if route != "worker:ingest" or outcome not in {"complete", "failed"}:
            raise ValueError("unsupported worker outcome")
        result["outcome"] = outcome
    for key in NUMBERS:
        value = row.get(key)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("profile metrics must be finite non-negative numbers")
            result[key] = value
    if "artifact_sha256" in row:
        if not isinstance(row["artifact_sha256"], str) or not FINGERPRINT.fullmatch(row["artifact_sha256"]):
            raise ValueError("invalid synthetic artifact hash")
        result["artifact_sha256"] = row["artifact_sha256"]
    phase = row.get("phase", "warm")
    if phase not in {"first", "warm"}:
        raise ValueError("unsupported profile phase")
    result["phase"] = phase
    fingerprints = row.get("sql_fingerprints", [])
    if (
        not isinstance(fingerprints, list)
        or len(fingerprints) > 32
        or any(not isinstance(value, str) or not FINGERPRINT.fullmatch(value) for value in fingerprints)
    ):
        raise ValueError("SQL samples require bounded fingerprints, never raw SQL")
    result["sql_fingerprints"] = fingerprints
    return result


def sanitize_plan(value: dict, *, depth: int = 0) -> dict:
    """Keep numeric plan evidence; predicates/expressions/parameters never leave memory."""
    if not isinstance(value, dict) or depth > 12:
        return {}
    result = {}
    for key in ("Node Type", "Relation Name", "Index Name", "Join Type", "Strategy"):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r"[a-zA-Z0-9_ -]{1,120}", item):
            result[key] = item
    for key in (
        "Actual Startup Time",
        "Actual Total Time",
        "Actual Rows",
        "Actual Loops",
        "Plan Rows",
        "Rows Removed by Filter",
        "Shared Hit Blocks",
        "Shared Read Blocks",
        "Temp Read Blocks",
        "Temp Written Blocks",
        "Planning Time",
        "Execution Time",
        "Workers Planned",
        "Workers Launched",
    ):
        item = value.get(key)
        if isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item) and item >= 0:
            result[key] = item
    if isinstance(value.get("Plan"), dict):
        result["Plan"] = sanitize_plan(value["Plan"], depth=depth + 1)
    if isinstance(value.get("Plans"), list):
        result["Plans"] = [sanitize_plan(child, depth=depth + 1) for child in value["Plans"][:32]]
    return result


def sanitize_metadata(value: dict) -> dict:
    result = {}
    for key, pattern in {
        "application_revision": r"[0-9a-f]{7,64}",
        "application_tree_sha256": r"[0-9a-f]{64}",
        "python_version": r"[0-9.]{3,30}",
        "database_version": r"[0-9.]{2,30}",
        "driver": r"asgi-testclient|http|worker-redis-process",
        "data_seed": r"share-sentinel-synthetic-benchmark-v[0-9]{1,3}",
    }.items():
        item = value.get(key)
        if item is not None:
            if not isinstance(item, str) or not re.fullmatch(pattern, item):
                raise ValueError("unsupported profile metadata")
            result[key] = item
    if isinstance(value.get("source_unchanged"), bool):
        result["source_unchanged"] = value["source_unchanged"]
    for key in ("cpu_count", "api_pool_size", "api_pool_overflow"):
        item = value.get(key)
        if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 65536:
            result[key] = item
    for key in ("dataset_items", "reader_levels"):
        item = value.get(key)
        if (
            isinstance(item, list)
            and len(item) <= 10
            and all(isinstance(n, int) and not isinstance(n, bool) and 0 < n <= 10_000_000 for n in item)
        ):
            result[key] = item
    result["package_versions"] = {}
    versions = value.get("package_versions", {})
    if isinstance(versions, dict):
        for key in ("fastapi", "starlette", "sqlalchemy", "psycopg", "pydantic", "passlib", "redis"):
            item = versions.get(key)
            if isinstance(item, str) and re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,40}", item):
                result["package_versions"][key] = item
    if value.get("cohort") in {"all", "search-aggregate", "sparse-all"}:
        result["cohort"] = value["cohort"]
    workload = value.get("workload")
    if workload in {"sparse-inventory-v1", "dense-permission-history-v1", "streamed-ingest-v1"}:
        result["workload"] = workload
    if isinstance(value.get("fixture_counts"), dict):
        result["fixture_counts"] = {
            key: value["fixture_counts"][key]
            for key in (
                "runs",
                "items",
                "resources",
                "permission_assessments",
                "permission_entries",
                "principals",
                "extensions_per_run",
            )
            if isinstance(value["fixture_counts"].get(key), int)
            and not isinstance(value["fixture_counts"][key], bool)
            and 0 <= value["fixture_counts"][key] <= 10_000_000
        }
    result["summary"] = []
    for row in value.get("summary", [])[:300]:
        base = sanitize_sample(
            {
                "route_template": row.get("route_template"),
                "dataset_items": row.get("dataset_items"),
                "readers": row.get("readers"),
                "method": "JOB" if row.get("route_template") == "worker:ingest" else "GET",
                "scenario": row.get("scenario", "default"),
            }
        )
        summary = {key: base[key] for key in ("route_template", "scenario", "dataset_items", "readers") if key in base}
        for key in (
            "samples",
            "p50_ms",
            "p95_ms",
            "maximum_ms",
            "non_2xx",
            "max_sql_queries",
            "max_pool_wait_ms",
            "failed_sql_queries",
            "max_response_bytes",
            "max_worker_peak_rss_bytes",
        ):
            item = row.get(key)
            if isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item) and item >= 0:
                summary[key] = item
        result["summary"].append(summary)
    result["sql_plans"] = []
    for row in value.get("sql_plans", [])[:10]:
        fingerprint = row.get("fingerprint", "")
        if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
            raise ValueError("invalid SQL fingerprint")
        safe = {"fingerprint": fingerprint}
        for key in ("count", "total_ms", "maximum_ms"):
            item = row.get(key)
            if isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item) and item >= 0:
                safe[key] = item
        safe["plan"] = sanitize_plan(row.get("plan", {}))
        safe["plan_unavailable"] = row.get("plan_unavailable") is True
        result["sql_plans"].append(safe)
    result["metric_semantics"] = {
        "sql_queries": "Successful cursor executions; legacy field.",
        "sql_total_ms": "Successful before/after cursor wall time; excludes result fetching and ORM work.",
        "sql_failed_queries": "Failed cursor executions observed after before_cursor_execute.",
        "sql_attempted_total_ms": "Successful plus observed failed cursor execution time; not complete database cost.",
        "pool_wait_ms": "Successful pool acquisition including connection creation; legacy field, not isolated queue wait.",
        "connection_acquire_ms": "All attempted pool acquisition time including creation/failures; not isolated queue wait.",
        "worker_peak_rss_bytes": "Linux child RUSAGE_SELF high-water RSS including imports; not whole container/DB memory.",
        "worker_sampled_peak_rss_bytes": "Parent samples owned child /proc status at 20ms; may miss shorter peaks.",
        "enqueued_to_dispatch_ms": "Redis stream ID server milliseconds to first owned XREADGROUP return, includes deliberate queue hold/imports.",
        "enqueued_to_ingest_commit_ms": "Redis stream ID milliseconds to first durable INGESTING commit, not a steady-state queue SLO.",
        "run_age_at_dispatch_ms": "Database run created_at to child dispatch wall clock; includes fixture/artifact preparation.",
        "duration_ms": "ASGI request wall time, or for worker samples parent process-start to child exit wall time.",
    }
    # Fixed collection limits, not caller-provided exception/request strings.
    result["limitations"] = [
        "Synthetic-only application/SQL measurements; no production capacity claim.",
        "First cohort request is not an OS/PostgreSQL cold-cache measurement.",
        "Short empirical samples on a shared host; no browser/network timings in ASGI samples.",
        "Pool timing includes connection acquisition/creation, not isolated queue wait. Backend source comparisons share the same locked candidate dependencies.",
    ]
    if value.get("driver") == "worker-redis-process":
        result["limitations"].append(
            "Fresh owned child per sample, deliberate250ms queue hold and real process_job; excludes continuously running dispatch loop, backlog saturation, network/provider collection, crash recovery and production SLOs."
        )
    return result


class ProfileWriter:
    def __init__(self, parent: Path):
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if parent.is_symlink():
            raise ValueError("profile parent must not be a symlink")
        self.path = parent / ("profile-" + uuid.uuid4().hex)
        self.path.mkdir(mode=0o700)
        descriptor = os.open(self.path / "samples.ndjson", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.stream = os.fdopen(descriptor, "wb")
        self.lock = threading.Lock()
        self.rows = self.bytes = self.omitted = 0
        self.created_at = datetime.now(tz=UTC)
        # A killed/failed run remains identifiable and eligible for retention.
        # Its initial counts are unknown, never represented as a successful run.
        self._manifest("in_progress", None, {})

    def _manifest(self, status: str, samples: dict | None, metadata: dict) -> None:
        manifest = {
            "schema_version": 1,
            "kind": "share-sentinel-private-profile",
            "status": status,
            "created_at": self.created_at.isoformat(),
            "expires_at": (self.created_at + timedelta(days=RETENTION_DAYS)).isoformat(),
            "limits": {"rows": MAX_ROWS, "bytes": MAX_BYTES, "retention_days": RETENTION_DAYS},
            "samples": samples,
            "metadata": metadata,
        }
        encoded = json.dumps(manifest, indent=2, allow_nan=False).encode() + b"\n"
        if len(encoded) > MAX_MANIFEST_BYTES or len(encoded) + self.bytes > MAX_BYTES:
            raise ValueError("profile metadata exceeds the total artifact byte budget")
        pending = self.path / "manifest.pending"
        descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, self.path / "manifest.json")
        finally:
            pending.unlink(missing_ok=True)

    def write(self, sample: dict) -> bool:
        row = (
            json.dumps(sanitize_sample(sample), separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
            + b"\n"
        )
        with self.lock:
            if (
                len(row) > MAX_ROW_BYTES
                or self.rows >= MAX_ROWS
                or self.bytes + len(row) > MAX_BYTES - MAX_MANIFEST_BYTES
            ):
                self.omitted += 1
                return False
            self.stream.write(row)
            self.rows += 1
            self.bytes += len(row)
            return True

    def close(self, metadata: dict) -> Path:
        safe_metadata = sanitize_metadata(metadata)
        with self.lock:
            self.stream.flush()
            os.fsync(self.stream.fileno())
            self.stream.close()
            self._manifest("complete", {"rows": self.rows, "bytes": self.bytes, "omitted": self.omitted}, safe_metadata)
            return self.path


def prune(parent: Path, *, now: datetime | None = None) -> int:
    """Remove only expired managed sample/manifest pairs; never follow links."""
    now = now or datetime.now(tz=UTC)
    removed = 0
    if not parent.exists() or parent.is_symlink():
        return 0
    for child in islice(parent.iterdir(), 1000):
        if child.is_symlink() or not child.is_dir() or not re.fullmatch(r"profile-[0-9a-f]{32}", child.name):
            continue
        manifest_path = child / "manifest.json"
        samples_path = child / "samples.ndjson"
        if any(path.is_symlink() or not path.is_file() for path in (manifest_path, samples_path)):
            continue
        if manifest_path.stat().st_size > 1024 * 1024:
            continue
        try:
            manifest = json.loads(manifest_path.read_text())
            expires = datetime.fromisoformat(manifest["expires_at"])
            if manifest.get("kind") != "share-sentinel-private-profile" or expires.tzinfo is None or expires > now:
                continue
            # Unexpected files may be user work: leave the entire directory alone.
            names = {path.name for path in islice(child.iterdir(), 4)}
            if names not in (
                {"manifest.json", "samples.ndjson"},
                {"manifest.json", "samples.ndjson", "manifest.pending"},
            ):
                continue
            pending = child / "manifest.pending"
            if pending.exists() or pending.is_symlink():
                if pending.is_symlink() or not pending.is_file() or pending.stat().st_size > MAX_MANIFEST_BYTES:
                    continue
                pending.unlink()
            samples_path.unlink()
            manifest_path.unlink()
            child.rmdir()
            removed += 1
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return removed
