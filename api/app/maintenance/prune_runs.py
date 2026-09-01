#!/usr/bin/env python3
"""Plan and apply bounded retention of terminal scan runs.

The command is deliberately dry-run first. Applying a plan requires both
``--apply`` and an exact confirmation phrase. Database deletion is committed
one run at a time with an audit record in the same transaction. Artifact
cleanup follows the database commit and is best effort: a failed cleanup is
left as an ordinary orphan for ``reconcile_artifacts`` to recover later.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shlex
import signal
import socket
import stat
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Sequence

from app.maintenance.reconcile_artifacts import (
    Candidate as ArtifactCandidate,
)
from app.maintenance.reconcile_artifacts import (
    CandidateChangedError,
    _open_relative_directory,
    _remove_empty_relative_parents,
    _safe_key,
    _unlink_candidate,
)

DEFAULT_MIN_AGE_DAYS = 90
DEFAULT_MAX_DELETE = 100
DEFAULT_PRESERVE_NEWEST_PER_PROJECT = 5
DEFAULT_PRESERVE_NEWEST_PER_SOURCE = 2
MAX_DELETE_HARD_LIMIT = 1000
MAX_PRESERVE_COUNT = 1000
MAX_MIN_AGE_DAYS = 3650
APPLY_CONFIRMATION = "DELETE-ELIGIBLE-RUNS"
TERMINAL_RUN_STATUSES = ("COMPLETE", "FAILED")
ACTIVE_DERIVED_WORK_STATES = ("queued", "retrying", "evaluating")
AUDIT_RUN_ID_SAMPLE_LIMIT = 50
AUDIT_FAILURE_SAMPLE_LIMIT = 10
RETRYABLE_LOCK_SQLSTATES = frozenset({"40P01", "55P03"})
GLOBAL_LOCK_KEY = int.from_bytes(
    hashlib.blake2b(b"share-sentinel:run-retention", digest_size=8).digest(),
    "big",
    signed=True,
)


class RetentionBusyError(RuntimeError):
    """Another retention command holds the database-wide maintenance lock."""


class RetentionInterrupted(KeyboardInterrupt):
    """A termination signal requested a recoverable maintenance stop."""

    def __init__(self, signum: int) -> None:
        super().__init__(f"received signal {signum}")
        self.signum = signum


def _raise_retention_interrupt(signum: int, _frame) -> None:  # noqa: ANN001
    raise RetentionInterrupted(signum)


@dataclass(frozen=True)
class RetentionPolicy:
    cutoff: datetime
    min_age_days: int
    max_delete: int
    preserve_newest_per_project: int
    preserve_newest_per_source: int
    project_id: uuid.UUID | None = None

    def public_dict(self) -> dict[str, object]:
        return {
            "cutoff": self.cutoff.isoformat(),
            "min_age_days": self.min_age_days,
            "max_delete": self.max_delete,
            "preserve_newest_per_project": self.preserve_newest_per_project,
            "preserve_newest_per_source": self.preserve_newest_per_source,
            "project_id": str(self.project_id) if self.project_id else None,
            "terminal_statuses": list(TERMINAL_RUN_STATUSES),
        }


@dataclass(frozen=True)
class RunCandidate:
    id: uuid.UUID
    project_id: uuid.UUID
    project_name: str
    source_id: uuid.UUID | None
    name: str
    status: str
    created_at: datetime
    artifact_key: str | None
    artifact_size: int | None
    project_rank: int
    source_rank: int | None

    def public_dict(self) -> dict[str, object]:
        return {
            "id": str(self.id),
            "project_id": str(self.project_id),
            "project_name": self.project_name,
            "source_id": str(self.source_id) if self.source_id else None,
            "name": self.name,
            "status": self.status,
            "created_at": self.created_at.isoformat(),
            "artifact_present": self.artifact_key is not None,
            "artifact_size": self.artifact_size,
            "project_rank": self.project_rank,
            "source_rank": self.source_rank,
        }


@dataclass(frozen=True)
class RetentionPlan:
    candidates: tuple[RunCandidate, ...]
    eligible_total: int
    protected_counts: dict[str, int]

    @property
    def truncated(self) -> bool:
        return self.eligible_total > len(self.candidates)


def plan_sha256(plan: RetentionPlan, policy: RetentionPolicy) -> str:
    """Fingerprint the reviewed deletion set without a wall-clock-dependent cutoff."""

    payload = {
        "version": 1,
        "policy": {
            "min_age_days": policy.min_age_days,
            "max_delete": policy.max_delete,
            "preserve_newest_per_project": policy.preserve_newest_per_project,
            "preserve_newest_per_source": policy.preserve_newest_per_source,
            "project_id": str(policy.project_id) if policy.project_id else None,
            "terminal_statuses": list(TERMINAL_RUN_STATUSES),
        },
        "candidates": [
            {
                "id": str(candidate.id),
                "project_id": str(candidate.project_id),
                "source_id": str(candidate.source_id) if candidate.source_id else None,
                "name": candidate.name,
                "status": candidate.status,
                "created_at": candidate.created_at.isoformat(),
                "artifact_key": candidate.artifact_key,
                "artifact_size": candidate.artifact_size,
            }
            for candidate in plan.candidates
        ],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ArtifactCleanupResult:
    run_id: uuid.UUID
    key: str
    outcome: str
    error: str | None = None


PLAN_SQL = """
WITH ranked AS (
    SELECT
        run.id,
        run.project_id,
        project.name AS project_name,
        run.source_id,
        run.name,
        run.status::text AS status,
        run.created_at,
        run.artifact_key,
        run.artifact_size,
        run.ingest_progress,
        row_number() OVER (
            PARTITION BY run.project_id
            ORDER BY run.created_at DESC, run.id DESC
        ) AS project_rank,
        CASE
            WHEN run.source_id IS NULL THEN NULL
            ELSE row_number() OVER (
                PARTITION BY run.source_id
                ORDER BY run.created_at DESC, run.id DESC
            )
        END AS source_rank
    FROM scan_runs AS run
    JOIN projects AS project ON project.id = run.project_id
    WHERE run.status IN ('COMPLETE', 'FAILED')
      AND (%s::uuid IS NULL OR run.project_id = %s::uuid)
), aged AS (
    SELECT ranked.*
    FROM ranked
    WHERE ranked.created_at <= %s
), classified AS (
    SELECT
        aged.*,
        CASE
            WHEN aged.status = 'COMPLETE'
             AND aged.source_id IS NOT NULL
             AND COALESCE(
                 aged.ingest_progress #>> '{monitoring_findings,state}',
                 ''
             ) = ANY(%s) THEN 'active_run_findings_evaluation'
            WHEN EXISTS (
                SELECT 1
                FROM collection_sources AS source
                WHERE source.last_run_id = aged.id
            ) THEN 'source_last_run'
            WHEN EXISTS (
                SELECT 1
                FROM collection_sources AS source
                JOIN run_comparisons AS source_comparison
                  ON source_comparison.id = source.last_comparison_id
                WHERE source_comparison.baseline_run_id = aged.id
                   OR source_comparison.current_run_id = aged.id
            ) THEN 'source_last_comparison'
            WHEN EXISTS (
                SELECT 1
                FROM findings AS finding
                WHERE finding.status <> 'resolved'
                  AND finding.latest_run_id = aged.id
            ) THEN 'live_finding_latest_run'
            WHEN EXISTS (
                SELECT 1
                FROM run_comparisons AS comparison
                JOIN findings AS finding
                  ON finding.latest_comparison_id = comparison.id
                 AND finding.status <> 'resolved'
                WHERE comparison.baseline_run_id = aged.id
                   OR comparison.current_run_id = aged.id
            ) THEN 'live_finding_latest_comparison'
            WHEN EXISTS (
                SELECT 1
                FROM run_comparisons AS comparison
                WHERE comparison.state IN ('queued', 'running')
                  AND (
                      comparison.baseline_run_id = aged.id
                      OR comparison.current_run_id = aged.id
                  )
            ) THEN 'active_comparison'
            WHEN EXISTS (
                SELECT 1
                FROM run_comparisons AS comparison
                WHERE comparison.state = 'complete'
                  AND COALESCE(
                    comparison.summary #>> '{findings_evaluation,state}',
                    ''
                ) = ANY(%s)
                  AND (
                      comparison.baseline_run_id = aged.id
                      OR comparison.current_run_id = aged.id
                  )
            ) THEN 'active_comparison_findings_evaluation'
            WHEN aged.project_rank <= %s THEN 'preserve_newest_project'
            WHEN aged.source_id IS NOT NULL AND aged.source_rank <= %s
                THEN 'preserve_newest_source'
            ELSE NULL
        END AS protection_reason
    FROM aged
), eligible AS (
    SELECT classified.*
    FROM classified
    WHERE classified.protection_reason IS NULL
), selected AS (
    SELECT eligible.*
    FROM eligible
    ORDER BY created_at ASC, id ASC
    LIMIT %s
), protected_counts AS (
    SELECT protection_reason, count(*) AS protected_count
    FROM classified
    WHERE protection_reason IS NOT NULL
    GROUP BY protection_reason
)
SELECT
    selected.id,
    selected.project_id,
    selected.project_name,
    selected.source_id,
    selected.name,
    selected.status,
    selected.created_at,
    selected.artifact_key,
    selected.artifact_size,
    selected.project_rank,
    selected.source_rank,
    (SELECT count(*) FROM eligible) AS eligible_total,
    COALESCE(
        (
            SELECT jsonb_object_agg(protection_reason, protected_count)
            FROM protected_counts
        ),
        '{}'::jsonb
    ) AS protected_counts
FROM (VALUES (1)) AS seed(value)
LEFT JOIN selected ON TRUE
ORDER BY selected.created_at ASC NULLS LAST, selected.id ASC NULLS LAST
"""


def _database_url(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("DATABASE_URL is required")
    return normalized.replace("postgresql+psycopg://", "postgresql://", 1)


def _parse_project_id(value: str | None) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(value.strip())
    except (AttributeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("project id must be a UUID") from exc


def _candidate_from_row(row: Sequence[object]) -> RunCandidate:
    return RunCandidate(
        id=uuid.UUID(str(row[0])),
        project_id=uuid.UUID(str(row[1])),
        project_name=str(row[2]),
        source_id=uuid.UUID(str(row[3])) if row[3] is not None else None,
        name=str(row[4]),
        status=str(row[5]),
        created_at=row[6],  # type: ignore[arg-type]
        artifact_key=str(row[7]) if row[7] is not None else None,
        artifact_size=int(row[8]) if row[8] is not None else None,
        project_rank=int(row[9]),
        source_rank=int(row[10]) if row[10] is not None else None,
    )


def _set_local_timeouts(connection, *, lock_timeout_ms: int = 5000, statement_timeout_ms: int = 600000) -> None:
    connection.execute("SELECT set_config('lock_timeout', %s, true)", (f"{lock_timeout_ms}ms",))
    connection.execute(
        "SELECT set_config('statement_timeout', %s, true)",
        (f"{statement_timeout_ms}ms",),
    )


def _project_name(connection, project_id: uuid.UUID | None) -> str | None:
    if project_id is None:
        return None
    row = connection.execute(
        "SELECT name FROM projects WHERE id = %s",
        (project_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"project not found: {project_id}")
    return str(row[0])


def acquire_global_lock(connection) -> bool:
    row = connection.execute("SELECT pg_try_advisory_lock(%s)", (GLOBAL_LOCK_KEY,)).fetchone()
    return bool(row and row[0])


def release_global_lock(connection) -> None:
    connection.execute("SELECT pg_advisory_unlock(%s)", (GLOBAL_LOCK_KEY,))


def load_plan(connection, policy: RetentionPolicy) -> RetentionPlan:
    project_filter = str(policy.project_id) if policy.project_id else None
    rows = connection.execute(
        PLAN_SQL,
        (
            project_filter,
            project_filter,
            policy.cutoff,
            list(ACTIVE_DERIVED_WORK_STATES),
            list(ACTIVE_DERIVED_WORK_STATES),
            policy.preserve_newest_per_project,
            policy.preserve_newest_per_source,
            policy.max_delete,
        ),
    ).fetchall()
    if not rows:
        raise RuntimeError("retention planning query returned no metadata row")
    protected_counts = {
        str(reason): int(count)
        for reason, count in dict(rows[0][12] or {}).items()
    }
    return RetentionPlan(
        candidates=tuple(_candidate_from_row(row) for row in rows if row[0] is not None),
        eligible_total=int(rows[0][11]),
        protected_counts=protected_counts,
    )


def _try_lock_run(connection, run_id: uuid.UUID) -> bool:
    # This is intentionally identical to app.locking.lock_worker_job and the
    # API run-mutation lock so retention cannot race ingestion or re-upload.
    key = run_id.int % (2**63 - 1)
    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,)).fetchone()
    return bool(row and row[0])


def _lock_run_row(connection, run_id: uuid.UUID) -> RunCandidate | None:
    row = connection.execute(
        """
        SELECT
            run.id,
            run.project_id,
            project.name,
            run.source_id,
            run.name,
            run.status::text,
            run.created_at,
            run.artifact_key,
            run.artifact_size,
            0,
            NULL
        FROM scan_runs AS run
        JOIN projects AS project ON project.id = run.project_id
        WHERE run.id = %s
        FOR UPDATE OF run
        """,
        (run_id,),
    ).fetchone()
    return _candidate_from_row(row) if row is not None else None


def _lock_preserved_run_ids(
    connection,
    *,
    column: str,
    value: uuid.UUID,
    preserve_count: int,
) -> set[uuid.UUID]:
    if column not in {"project_id", "source_id"}:  # Internal SQL identifier guard.
        raise ValueError("unsupported preservation scope")
    rows = connection.execute(
        f"""
        SELECT id
        FROM scan_runs
        WHERE {column} = %s
          AND status IN ('COMPLETE', 'FAILED')
        ORDER BY created_at DESC, id DESC
        LIMIT %s
        FOR SHARE
        """,
        (value, preserve_count),
    ).fetchall()
    return {uuid.UUID(str(row[0])) for row in rows}


def _lock_sources_pointing_to_run(connection, run_id: uuid.UUID) -> bool:
    rows = connection.execute(
        """
        SELECT id
        FROM collection_sources
        WHERE last_run_id = %s
        ORDER BY id
        FOR SHARE
        """,
        (run_id,),
    ).fetchall()
    return bool(rows)


def _lock_sources_pointing_to_comparisons(
    connection,
    comparison_ids: Sequence[uuid.UUID],
) -> bool:
    if not comparison_ids:
        return False
    rows = connection.execute(
        """
        SELECT id
        FROM collection_sources
        WHERE last_comparison_id = ANY(%s)
        ORDER BY id
        FOR SHARE
        """,
        (list(comparison_ids),),
    ).fetchall()
    return bool(rows)


def _run_findings_evaluation_is_active(connection, run_id: uuid.UUID) -> bool:
    row = connection.execute(
        """
        SELECT ingest_progress #>> '{monitoring_findings,state}'
        FROM scan_runs
        WHERE id = %s
        """,
        (run_id,),
    ).fetchone()
    return bool(row and str(row[0] or "") in ACTIVE_DERIVED_WORK_STATES)


def _lock_comparisons_for_run(connection, run_id: uuid.UUID) -> list[tuple[uuid.UUID, str, str]]:
    rows = connection.execute(
        """
        SELECT id, state, summary #>> '{findings_evaluation,state}'
        FROM run_comparisons
        WHERE baseline_run_id = %s OR current_run_id = %s
        ORDER BY id
        FOR UPDATE
        """,
        (run_id, run_id),
    ).fetchall()
    return [
        (uuid.UUID(str(row[0])), str(row[1]), str(row[2] or ""))
        for row in rows
    ]


def _live_finding_protection_reason(
    connection,
    run_id: uuid.UUID,
    comparisons: Sequence[tuple[uuid.UUID, str, str]],
) -> str | None:
    direct_rows = connection.execute(
        """
        SELECT id, status
        FROM findings
        WHERE latest_run_id = %s
        ORDER BY id
        FOR SHARE
        """,
        (run_id,),
    ).fetchall()
    if any(str(row[1]) != "resolved" for row in direct_rows):
        return "live_finding_latest_run"

    if any(state in {"queued", "running"} for _, state, _ in comparisons):
        return "active_comparison"
    if any(
        state == "complete" and findings_state in ACTIVE_DERIVED_WORK_STATES
        for _, state, findings_state in comparisons
    ):
        return "active_comparison_findings_evaluation"
    comparison_ids = [comparison_id for comparison_id, _, _ in comparisons]
    if not comparison_ids:
        return None
    finding_rows = connection.execute(
        """
        SELECT id, status
        FROM findings
        WHERE latest_comparison_id = ANY(%s)
        ORDER BY id
        FOR SHARE
        """,
        (comparison_ids,),
    ).fetchall()
    return (
        "live_finding_latest_comparison"
        if any(str(row[1]) != "resolved" for row in finding_rows)
        else None
    )


def lock_and_revalidate_candidate(
    connection,
    candidate: RunCandidate,
    policy: RetentionPolicy,
) -> tuple[RunCandidate | None, str | None]:
    """Acquire worker-compatible locks and recheck every destructive predicate."""

    if not _try_lock_run(connection, candidate.id):
        return None, "run_busy"
    current = _lock_run_row(connection, candidate.id)
    if current is None:
        return None, "already_deleted"
    if current.status not in TERMINAL_RUN_STATUSES:
        return None, "status_changed"
    if current.created_at > policy.cutoff:
        return None, "age_changed"
    if policy.project_id is not None and current.project_id != policy.project_id:
        return None, "project_changed"

    if (
        current.status == "COMPLETE"
        and current.source_id is not None
        and _run_findings_evaluation_is_active(connection, current.id)
    ):
        return None, "active_run_findings_evaluation"
    if _lock_sources_pointing_to_run(connection, current.id):
        return None, "protected_source_last_run"
    comparisons = _lock_comparisons_for_run(connection, current.id)
    comparison_ids = [comparison_id for comparison_id, _, _ in comparisons]
    if _lock_sources_pointing_to_comparisons(connection, comparison_ids):
        return None, "protected_source_last_comparison"

    finding_protection = _live_finding_protection_reason(connection, current.id, comparisons)
    if finding_protection:
        return None, finding_protection

    protected_project = _lock_preserved_run_ids(
        connection,
        column="project_id",
        value=current.project_id,
        preserve_count=policy.preserve_newest_per_project,
    )
    if current.id in protected_project:
        return None, "protected_newest_project"
    if current.source_id is not None:
        protected_source = _lock_preserved_run_ids(
            connection,
            column="source_id",
            value=current.source_id,
            preserve_count=policy.preserve_newest_per_source,
        )
        if current.id in protected_source:
            return None, "protected_newest_source"
    return current, None


def _bounded_id_summary(values: Iterable[uuid.UUID], *, sample_limit: int = AUDIT_RUN_ID_SAMPLE_LIMIT) -> dict:
    normalized = sorted(str(value) for value in values)
    digest = hashlib.sha256("\n".join(normalized).encode("ascii")).hexdigest()
    return {
        "count": len(normalized),
        "sha256": digest,
        "sample": normalized[:sample_limit],
        "sample_truncated": len(normalized) > sample_limit,
    }


def _bounded_failure_summary(results: Iterable[ArtifactCleanupResult]) -> dict:
    failures = [result for result in results if result.outcome in {"changed", "failed"}]
    normalized = sorted(
        (str(result.run_id), result.key, result.outcome, result.error or "")
        for result in failures
    )
    digest_payload = "\n".join("\0".join(fields) for fields in normalized)
    return {
        "count": len(normalized),
        "sha256": hashlib.sha256(digest_payload.encode("utf-8")).hexdigest(),
        "sample": [
            {
                "run_id": run_id,
                "artifact_key": key,
                "outcome": outcome,
                "error": error or None,
            }
            for run_id, key, outcome, error in normalized[:AUDIT_FAILURE_SAMPLE_LIMIT]
        ],
        "sample_truncated": len(normalized) > AUDIT_FAILURE_SAMPLE_LIMIT,
    }


def _insert_audit(
    connection,
    *,
    action: str,
    batch_id: uuid.UUID,
    metadata: dict,
    project_id: uuid.UUID | None = None,
    project_name: str | None = None,
    object_type: str = "run_retention_batch",
    object_id: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO audit_events (
            project_id,
            project_ref,
            project_name_snapshot,
            action,
            object_type,
            object_id,
            metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
        """,
        (
            project_id,
            project_id,
            project_name,
            action,
            object_type,
            object_id or str(batch_id),
            json.dumps(metadata, separators=(",", ":"), sort_keys=True),
        ),
    )


def _delete_run_transaction(
    connection,
    candidate: RunCandidate,
    policy: RetentionPolicy,
    batch_id: uuid.UUID,
) -> tuple[RunCandidate | None, str | None]:
    try:
        _set_local_timeouts(connection)
        current, skip_reason = lock_and_revalidate_candidate(connection, candidate, policy)
    except Exception as exc:
        if getattr(exc, "sqlstate", None) not in RETRYABLE_LOCK_SQLSTATES:
            raise
        connection.rollback()
        return None, "database_lock_busy"
    if current is None:
        connection.rollback()
        return None, skip_reason

    _insert_audit(
        connection,
        action="RUN_RETENTION_DELETED",
        batch_id=batch_id,
        object_type="scan_run",
        object_id=str(current.id),
        project_id=current.project_id,
        project_name=current.project_name,
        metadata={
            "actor": "maintenance_cli",
            "batch_id": str(batch_id),
            "run_name": current.name,
            "status": current.status,
            "source_id": str(current.source_id) if current.source_id else None,
            "created_at": current.created_at.isoformat(),
            "artifact_present": current.artifact_key is not None,
            "artifact_size": current.artifact_size,
            "artifact_cleanup_state": "pending_best_effort" if current.artifact_key else "not_applicable",
            "policy": policy.public_dict(),
        },
    )
    deleted = connection.execute(
        "DELETE FROM scan_runs WHERE id = %s RETURNING id",
        (current.id,),
    ).fetchone()
    if deleted is None:
        connection.rollback()
        return None, "already_deleted"
    connection.commit()
    return current, None


def _absolute_storage_root(path: Path) -> Path:
    return path if path.is_absolute() else Path.cwd() / path


def _secure_artifact_stat(root: Path, key: str):
    parts = PurePosixPath(key).parts
    try:
        parent_fd = _open_relative_directory(root, parts[:-1])
    except FileNotFoundError:
        return None
    try:
        try:
            return os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
    finally:
        os.close(parent_fd)


def cleanup_artifact(
    root: Path,
    run_id: uuid.UUID,
    key: str,
    reference_check: Callable[[str], bool] | None = None,
) -> ArtifactCleanupResult:
    """Delete one now-unreferenced artifact without following symlinks."""

    try:
        normalized_key = _safe_key(key)
        absolute_root = _absolute_storage_root(root)
        root_stat = absolute_root.stat(follow_symlinks=False)
        if not stat.S_ISDIR(root_stat.st_mode):
            raise OSError("artifact storage root is not a directory")
        existing_stat = _secure_artifact_stat(absolute_root, normalized_key)
        if existing_stat is None:
            return ArtifactCleanupResult(run_id, normalized_key, "missing")
        if not stat.S_ISREG(existing_stat.st_mode):
            raise OSError("artifact key does not name a regular file")

        file_stat = existing_stat
        candidate = ArtifactCandidate(
            category="run_retention",
            key=normalized_key,
            path=absolute_root.joinpath(*PurePosixPath(normalized_key).parts),
            size_bytes=max(0, file_stat.st_size),
            modified_at=datetime.fromtimestamp(file_stat.st_mtime, tz=UTC),
            device=file_stat.st_dev,
            inode=file_stat.st_ino,
            modified_ns=file_stat.st_mtime_ns,
        )
        try:
            # No database transaction spans filesystem I/O. This callback
            # performs a final bounded lookup immediately before unlinking so
            # a duplicate/corrupt surviving pointer protects the artifact.
            if reference_check is not None:
                try:
                    still_referenced = reference_check(normalized_key)
                except Exception as exc:  # Fail closed on database uncertainty.
                    return ArtifactCleanupResult(
                        run_id,
                        normalized_key,
                        "failed",
                        (
                            "artifact reference check failed: "
                            f"{type(exc).__name__}: {exc}"
                        )[:512],
                    )
                if still_referenced:
                    return ArtifactCleanupResult(
                        run_id,
                        normalized_key,
                        "referenced",
                        "artifact key remains referenced by another scan run",
                    )
            _unlink_candidate(absolute_root, candidate)
        except CandidateChangedError as exc:
            # A concurrent reconciler may have removed the file after our
            # stat. Treat disappearance as successful convergence; otherwise
            # leave the replacement untouched for a later reconciliation.
            replacement_stat = _secure_artifact_stat(absolute_root, normalized_key)
            if replacement_stat is None:
                return ArtifactCleanupResult(run_id, normalized_key, "missing")
            return ArtifactCleanupResult(run_id, normalized_key, "changed", str(exc)[:512])
        _remove_empty_relative_parents(absolute_root, PurePosixPath(normalized_key).parts[:-1])
        return ArtifactCleanupResult(run_id, normalized_key, "deleted")
    except (OSError, ValueError) as exc:
        return ArtifactCleanupResult(
            run_id,
            str(key)[:512],
            "failed",
            f"{type(exc).__name__}: {exc}"[:512],
        )


def _cleanup_counts(results: Iterable[ArtifactCleanupResult]) -> dict[str, int]:
    counts = {"deleted": 0, "missing": 0, "referenced": 0, "changed": 0, "failed": 0}
    for result in results:
        counts[result.outcome] = counts.get(result.outcome, 0) + 1
    return counts


def _bounded_artifact_outcome_summary(
    results: Iterable[ArtifactCleanupResult],
    outcome: str,
) -> dict[str, object]:
    matches = sorted(
        (str(result.run_id), result.key)
        for result in results
        if result.outcome == outcome
    )
    digest = hashlib.sha256(
        "\n".join(f"{run_id}\0{key}" for run_id, key in matches).encode("utf-8")
    ).hexdigest()
    return {
        "count": len(matches),
        "sha256": digest,
        "sample": [
            {"run_id": run_id, "artifact_key": key}
            for run_id, key in matches[:AUDIT_FAILURE_SAMPLE_LIMIT]
        ],
        "sample_truncated": len(matches) > AUDIT_FAILURE_SAMPLE_LIMIT,
    }


def _artifact_outcome_summaries(
    results: Iterable[ArtifactCleanupResult],
) -> dict[str, dict[str, object]]:
    materialized = list(results)
    return {
        outcome: _bounded_artifact_outcome_summary(materialized, outcome)
        for outcome in ("deleted", "missing", "referenced", "changed", "failed")
    }


def _record_artifact_cleanup(
    connection,
    *,
    batch_id: uuid.UUID,
    plan_fingerprint: str,
    candidate: RunCandidate,
    result: ArtifactCleanupResult,
) -> None:
    _set_local_timeouts(connection)
    _insert_audit(
        connection,
        action="RUN_RETENTION_ARTIFACT_CLEANUP",
        batch_id=batch_id,
        object_type="scan_run_artifact",
        object_id=str(candidate.id),
        project_id=candidate.project_id,
        project_name=candidate.project_name,
        metadata={
            "actor": "maintenance_cli",
            "batch_id": str(batch_id),
            "plan_sha256": plan_fingerprint,
            "run_id": str(candidate.id),
            "artifact_key": result.key,
            "outcome": result.outcome,
            "error": result.error,
        },
    )
    connection.commit()


def artifact_is_referenced(connection, key: str) -> bool:
    """Perform the final bounded pointer check without spanning filesystem I/O."""

    try:
        _set_local_timeouts(connection)
        row = connection.execute(
            "SELECT 1 FROM scan_runs WHERE artifact_key = %s LIMIT 1",
            (key,),
        ).fetchone()
        connection.commit()
        return row is not None
    except Exception:
        connection.rollback()
        raise


def apply_plan(
    connection,
    plan: RetentionPlan,
    policy: RetentionPolicy,
    *,
    storage_root: Path,
    project_name: str | None,
    cleanup: Callable[
        [Path, uuid.UUID, str, Callable[[str], bool] | None],
        ArtifactCleanupResult,
    ] = cleanup_artifact,
    reference_check: Callable[[object, str], bool] = artifact_is_referenced,
) -> dict[str, object]:
    batch_id = uuid.uuid4()
    plan_fingerprint = plan_sha256(plan, policy)
    started_at = datetime.now(tz=UTC)
    _set_local_timeouts(connection)
    _insert_audit(
        connection,
        action="RUN_RETENTION_BATCH_STARTED",
        batch_id=batch_id,
        project_id=policy.project_id,
        project_name=project_name,
        metadata={
            "actor": "maintenance_cli",
            "host": socket.gethostname()[:255],
            "started_at": started_at.isoformat(),
            "policy": policy.public_dict(),
            "plan_sha256": plan_fingerprint,
            "eligible_total": plan.eligible_total,
            "selected_count": len(plan.candidates),
            "selected_run_ids": _bounded_id_summary(candidate.id for candidate in plan.candidates),
            "selection_truncated": plan.truncated,
            "protected_counts": plan.protected_counts,
        },
    )
    connection.commit()

    deleted: list[RunCandidate] = []
    skipped: dict[str, list[uuid.UUID]] = {}
    cleanup_results: list[ArtifactCleanupResult] = []
    try:
        for candidate in plan.candidates:
            current, skip_reason = _delete_run_transaction(connection, candidate, policy, batch_id)
            if current is None:
                skipped.setdefault(skip_reason or "unknown", []).append(candidate.id)
                continue
            deleted.append(current)
        # Keep filesystem latency outside all database deletion transactions.
        # If cleanup stalls or the process is interrupted, every artifact is
        # already an unreferenced object that reconcile_artifacts can recover.
        for current in deleted:
            if current.artifact_key:
                cleanup_result = cleanup(
                    storage_root,
                    current.id,
                    current.artifact_key,
                    lambda key: reference_check(connection, key),
                )
                cleanup_results.append(cleanup_result)
                _record_artifact_cleanup(
                    connection,
                    batch_id=batch_id,
                    plan_fingerprint=plan_fingerprint,
                    candidate=current,
                    result=cleanup_result,
                )
    except (Exception, KeyboardInterrupt) as exc:
        connection.rollback()
        try:
            _set_local_timeouts(connection)
            _insert_audit(
                connection,
                action=(
                    "RUN_RETENTION_BATCH_INTERRUPTED"
                    if isinstance(exc, KeyboardInterrupt)
                    else "RUN_RETENTION_BATCH_FAILED"
                ),
                batch_id=batch_id,
                project_id=policy.project_id,
                project_name=project_name,
                metadata={
                    "actor": "maintenance_cli",
                    "failed_at": datetime.now(tz=UTC).isoformat(),
                    "error_type": type(exc).__name__[:120],
                    "plan_sha256": plan_fingerprint,
                    "protected_counts": plan.protected_counts,
                    "selected_run_ids": _bounded_id_summary(
                        candidate.id for candidate in plan.candidates
                    ),
                    "deleted_run_ids": _bounded_id_summary(item.id for item in deleted),
                    "skipped_count": sum(len(values) for values in skipped.values()),
                    "artifact_cleanup": _cleanup_counts(cleanup_results),
                    "artifact_cleanup_outcomes": _artifact_outcome_summaries(cleanup_results),
                },
            )
            connection.commit()
        except Exception:  # noqa: BLE001 - preserve the primary maintenance failure.
            connection.rollback()
        raise

    completed_at = datetime.now(tz=UTC)
    cleanup_counts = _cleanup_counts(cleanup_results)
    skip_summary = {
        reason: _bounded_id_summary(run_ids)
        for reason, run_ids in sorted(skipped.items())
    }
    _set_local_timeouts(connection)
    _insert_audit(
        connection,
        action="RUN_RETENTION_BATCH_COMPLETED",
        batch_id=batch_id,
        project_id=policy.project_id,
        project_name=project_name,
        metadata={
            "actor": "maintenance_cli",
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "policy": policy.public_dict(),
            "plan_sha256": plan_fingerprint,
            "eligible_total_at_selection": plan.eligible_total,
            "selected_count": len(plan.candidates),
            "selected_run_ids": _bounded_id_summary(candidate.id for candidate in plan.candidates),
            "selection_truncated": plan.truncated,
            "protected_counts": plan.protected_counts,
            "deleted_run_ids": _bounded_id_summary(item.id for item in deleted),
            "skipped": skip_summary,
            "artifact_cleanup": cleanup_counts,
            "artifact_cleanup_outcomes": _artifact_outcome_summaries(cleanup_results),
            "artifact_cleanup_referenced": _bounded_artifact_outcome_summary(
                cleanup_results,
                "referenced",
            ),
            "artifact_cleanup_failures": _bounded_failure_summary(cleanup_results),
            "reconcile_required": bool(cleanup_counts["changed"] or cleanup_counts["failed"]),
        },
    )
    connection.commit()
    return {
        "batch_id": str(batch_id),
        "plan_sha256": plan_fingerprint,
        "started_at": started_at.isoformat(),
        "completed_at": completed_at.isoformat(),
        "deleted_run_ids": [str(item.id) for item in deleted],
        "deleted_count": len(deleted),
        "skipped": {reason: [str(run_id) for run_id in values] for reason, values in sorted(skipped.items())},
        "skipped_count": sum(len(values) for values in skipped.values()),
        "artifact_cleanup": cleanup_counts,
        "artifact_cleanup_referenced": [
            asdict(result)
            for result in cleanup_results
            if result.outcome == "referenced"
        ],
        "artifact_cleanup_failures": [asdict(result) for result in cleanup_results if result.outcome in {"changed", "failed"}],
        "reconcile_required": bool(cleanup_counts["changed"] or cleanup_counts["failed"]),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL", ""))
    parser.add_argument(
        "--storage-path",
        type=Path,
        default=Path(os.getenv("ARTIFACT_STORAGE_PATH", "/artifacts")),
    )
    parser.add_argument("--min-age-days", type=int, default=DEFAULT_MIN_AGE_DAYS)
    parser.add_argument("--max-delete", type=int, default=DEFAULT_MAX_DELETE)
    parser.add_argument(
        "--preserve-newest-per-project",
        type=int,
        default=DEFAULT_PRESERVE_NEWEST_PER_PROJECT,
    )
    parser.add_argument(
        "--preserve-newest-per-source",
        type=int,
        default=DEFAULT_PRESERVE_NEWEST_PER_SOURCE,
    )
    parser.add_argument("--project-id", type=_parse_project_id)
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="Explicitly acknowledge a global apply instead of a project-scoped batch",
    )
    parser.add_argument("--apply", action="store_true", help="Apply the bounded deletion plan")
    parser.add_argument(
        "--confirm",
        default="",
        metavar=APPLY_CONFIRMATION,
        help="Exact confirmation phrase required together with --apply",
    )
    parser.add_argument(
        "--reviewed-plan-sha256",
        default="",
        help="Exact plan fingerprint emitted by the reviewed dry run",
    )
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable report")
    args = parser.parse_args(argv)

    if not 1 <= args.min_age_days <= MAX_MIN_AGE_DAYS:
        parser.error(f"--min-age-days must be between 1 and {MAX_MIN_AGE_DAYS}")
    if not 1 <= args.max_delete <= MAX_DELETE_HARD_LIMIT:
        parser.error(f"--max-delete must be between 1 and {MAX_DELETE_HARD_LIMIT}")
    for argument in ("preserve_newest_per_project", "preserve_newest_per_source"):
        value = getattr(args, argument)
        if not 1 <= value <= MAX_PRESERVE_COUNT:
            parser.error(f"--{argument.replace('_', '-')} must be between 1 and {MAX_PRESERVE_COUNT}")
    if args.apply and args.confirm != APPLY_CONFIRMATION:
        parser.error(f"--apply requires --confirm {APPLY_CONFIRMATION}")
    if args.apply and not args.reviewed_plan_sha256:
        parser.error("--apply requires --reviewed-plan-sha256 from a fresh dry run")
    if args.reviewed_plan_sha256 and (
        len(args.reviewed_plan_sha256) != 64
        or any(character not in "0123456789abcdef" for character in args.reviewed_plan_sha256)
    ):
        parser.error("--reviewed-plan-sha256 must be exactly 64 lowercase hexadecimal characters")
    if args.apply and args.project_id is None and not args.all_projects:
        parser.error("global --apply requires --all-projects; prefer a project-scoped first batch")
    if args.project_id is not None and args.all_projects:
        parser.error("--all-projects cannot be combined with --project-id")
    if not args.apply and args.confirm:
        parser.error("--confirm is only valid with --apply")
    if not args.apply and args.reviewed_plan_sha256:
        parser.error("--reviewed-plan-sha256 is only valid with --apply")
    return args


def _base_report(policy: RetentionPolicy, plan: RetentionPlan, *, applied: bool) -> dict[str, object]:
    return {
        "applied": applied,
        "policy": policy.public_dict(),
        "eligible_total": plan.eligible_total,
        "selected_count": len(plan.candidates),
        "selection_truncated": plan.truncated,
        "plan_sha256": plan_sha256(plan, policy),
        "protected_counts": plan.protected_counts,
        "candidates": [candidate.public_dict() for candidate in plan.candidates],
    }


def _print_report(report: dict[str, object], *, json_output: bool) -> None:
    if json_output:
        print(json.dumps(report, separators=(",", ":"), sort_keys=True, default=str))
        return
    print(
        "Run retention "
        f"applied={report['applied']} eligible={report['eligible_total']} "
        f"selected={report['selected_count']} truncated={report['selection_truncated']} "
        f"plan_sha256={report['plan_sha256']} protected={report.get('protected_counts', {})}"
    )
    if not report["applied"] and report["selected_count"]:
        policy = report["policy"]
        if not isinstance(policy, dict):
            raise ValueError("retention report is missing its policy")
        scope = (
            ["--project-id", str(policy["project_id"])]
            if policy.get("project_id")
            else ["--all-projects"]
        )
        apply_command = shlex.join(
            [
                "python",
                "-m",
                "app.maintenance.prune_runs",
                "--min-age-days",
                str(policy["min_age_days"]),
                "--max-delete",
                str(policy["max_delete"]),
                "--preserve-newest-per-project",
                str(policy["preserve_newest_per_project"]),
                "--preserve-newest-per-source",
                str(policy["preserve_newest_per_source"]),
                *scope,
                "--apply",
                "--confirm",
                APPLY_CONFIRMATION,
                "--reviewed-plan-sha256",
                str(report["plan_sha256"]),
                "--json",
            ]
        )
        print(
            "Dry run only; review the JSON candidate set, then apply the exact "
            "same policy and scope with:\n"
            f"{apply_command}"
        )
    if report.get("applied"):
        print(
            f"Deleted={report.get('deleted_count', 0)} skipped={report.get('skipped_count', 0)} "
            f"artifact_cleanup={report.get('artifact_cleanup', {})}"
        )
        if report.get("reconcile_required"):
            print(
                "Some artifacts were not removed; run app.maintenance.reconcile_artifacts "
                "after investigating the reported failures.",
                file=sys.stderr,
            )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    connection = None
    locked = False
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _raise_retention_interrupt)
    try:
        import psycopg

        database_url = _database_url(args.database_url)
        policy = RetentionPolicy(
            cutoff=datetime.now(tz=UTC) - timedelta(days=args.min_age_days),
            min_age_days=args.min_age_days,
            max_delete=args.max_delete,
            preserve_newest_per_project=args.preserve_newest_per_project,
            preserve_newest_per_source=args.preserve_newest_per_source,
            project_id=args.project_id,
        )
        connection = psycopg.connect(
            database_url,
            connect_timeout=10,
            application_name="share-sentinel-run-retention",
        )
        locked = acquire_global_lock(connection)
        if not locked:
            connection.rollback()
            raise RetentionBusyError("another run-retention command is already active")
        connection.commit()
        _set_local_timeouts(connection)
        project_name = _project_name(connection, policy.project_id)
        plan = load_plan(connection, policy)
        connection.commit()
        report = _base_report(policy, plan, applied=args.apply)
        if args.apply:
            current_plan_sha256 = str(report["plan_sha256"])
            if not secrets.compare_digest(args.reviewed_plan_sha256, current_plan_sha256):
                raise ValueError(
                    "the live deletion plan no longer matches the reviewed fingerprint; "
                    "run a new dry run and review its candidates"
                )
            report.update(
                apply_plan(
                    connection,
                    plan,
                    policy,
                    storage_root=args.storage_path,
                    project_name=project_name,
                )
            )
        _print_report(report, json_output=args.json)
        if report.get("reconcile_required"):
            return 3
        return 0
    except (OSError, ValueError, RetentionBusyError) as exc:
        if connection is not None:
            connection.rollback()
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    except RetentionInterrupted as exc:
        if connection is not None:
            connection.rollback()
        print(f"FAIL: run retention interrupted by signal {exc.signum}", file=sys.stderr)
        return 128 + exc.signum
    except KeyboardInterrupt:
        if connection is not None:
            connection.rollback()
        print("FAIL: run retention interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports the database failure type.
        if connection is not None:
            connection.rollback()
        print(f"FAIL: run retention failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        if connection is not None:
            if locked:
                try:
                    release_global_lock(connection)
                    connection.commit()
                except Exception:  # noqa: BLE001 - process exit releases the session lock.
                    connection.rollback()
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
