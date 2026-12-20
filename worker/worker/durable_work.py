"""Durable recovery claims, retry bounds, stream delivery and commit checkpoints.

The caller supplies connections, queue client, policy values and callbacks.
Database rows remain work authority; no environment or coordinator import.
"""

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
import redis


@dataclass(frozen=True)
class RetryPolicy:
    base_seconds: int
    max_seconds: int
    jitter_ratio: float


@dataclass(frozen=True)
class ClaimRuntime:
    connect_database: Callable
    consumer_name: str
    stale_ingesting_seconds: int
    aggregate_schema_version: int
    comparison_algorithm_version: str
    write_audit: Callable


@dataclass(frozen=True)
class StreamRuntime:
    client: Any
    stream_name: str
    group_name: str
    consumer_name: str
    pending_idle_ms: int


def should_ack_stream_result(result: str) -> bool:
    return result != "busy"


def advisory_lock_key(run_id: str) -> int:
    return uuid.UUID(run_id).int % (2**63 - 1)


def parse_summary(raw: Any) -> dict[str, int]:
    base = {"endpoints": 0, "resources": 0, "items": 0, "errors": 0}
    if not isinstance(raw, dict):
        return base
    for key in base:
        value = raw.get(key)
        if isinstance(value, int):
            base[key] = value
    return base


def parse_offset(raw: Any) -> int:
    if not isinstance(raw, dict):
        return 0
    value = raw.get("line_offset", 0)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def parse_attempt_count(raw: Any) -> int:
    if not isinstance(raw, dict):
        return 0
    value = raw.get("attempt_count", 0)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def parse_next_retry_at(raw: Any) -> datetime | None:
    if not isinstance(raw, dict):
        return None
    value = raw.get("next_retry_at")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _retry_backoff_seconds(attempt_count: int, *, policy: RetryPolicy, jitter_key: str | None = None) -> int:
    bounded_attempt = max(1, attempt_count)
    base_delay = max(1, policy.base_seconds)
    max_delay = max(1, policy.max_seconds)
    # Cap the exponent before exponentiation. Normal attempt counts are small,
    # but corrupted persisted progress plus an unsafe retry configuration must
    # not trigger pathological big-integer work merely to reach the max delay.
    exponent_cap = (max_delay // base_delay).bit_length() if base_delay < max_delay else 0
    exponent = min(max(0, bounded_attempt - 1), exponent_cap)
    capped_delay = min(max_delay, base_delay * (2**exponent))
    jitter_ratio = min(1.0, max(0.0, policy.jitter_ratio))
    if not jitter_key or jitter_ratio == 0:
        return capped_delay
    digest = hashlib.sha256(f"{jitter_key}:{bounded_attempt}".encode("utf-8")).digest()
    unit_interval = int.from_bytes(digest[:8], "big") / ((1 << 64) - 1)
    # Downward jitter retains the configured maximum retry budget while
    # spreading runs that failed during the same dependency outage.
    jittered = capped_delay * (1.0 - jitter_ratio * unit_interval)
    return max(1, int(round(jittered)))


def _commit_worker_checkpoint(
    conn: psycopg.Connection,
    *,
    checkpoint: Callable,
    phase: str,
    progress: bool = True,
) -> None:
    """Commit durable work and advance the watchdog only after commit succeeds."""

    conn.commit()
    checkpoint(phase=phase, progress=progress)


def discover_recoverable_runs(limit: int = 8, *, runtime: ClaimRuntime) -> list[dict[str, str]]:
    with runtime.connect_database() as conn:
        rows = conn.execute(
            """
            WITH candidates AS (
                SELECT id
                FROM scan_runs
                WHERE artifact_key IS NOT NULL
                  AND (
                      (
                          status = 'UPLOADED'
                          AND COALESCE(
                              CASE
                                  WHEN pg_input_is_valid(
                                      NULLIF(ingest_progress->>'next_retry_at', ''),
                                      'timestamp with time zone'
                                  )
                                  THEN NULLIF(ingest_progress->>'next_retry_at', '')::timestamptz
                              END,
                              TO_TIMESTAMP(0)
                          ) <= NOW()
                      )
                      OR (
                          status = 'INGESTING'
                          AND COALESCE(
                              CASE
                                  WHEN pg_input_is_valid(
                                      NULLIF(ingest_progress->>'heartbeat_at', ''),
                                      'timestamp with time zone'
                                  )
                                  THEN NULLIF(ingest_progress->>'heartbeat_at', '')::timestamptz
                              END,
                              created_at
                          ) <= NOW() - (%s * INTERVAL '1 second')
                      )
                  )
                ORDER BY created_at ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE scan_runs AS run
            SET status = 'INGESTING',
                ingest_progress = COALESCE(run.ingest_progress, '{}'::jsonb) || jsonb_build_object(
                    'heartbeat_at', NOW(),
                    'recovery_claimed_at', NOW(),
                    'recovery_claimed_by', %s::text
                )
            FROM candidates
            WHERE run.id = candidates.id
            RETURNING run.id::text, run.project_id::text, run.artifact_key
            """,
            (runtime.stale_ingesting_seconds, max(1, limit), runtime.consumer_name),
        ).fetchall()
    return [
        {
            "run_id": row[0],
            "project_id": row[1],
            "artifact_key": row[2],
        }
        for row in rows
    ]


def discover_unmaterialized_inventory_aggregates(limit: int = 1, *, runtime: ClaimRuntime) -> list[dict[str, str]]:
    """Find a bounded legacy aggregate repair candidate.

    Candidate selection is intentionally non-mutating. The per-run advisory
    lock in ``process_inventory_aggregate_job`` supplies cross-replica
    exclusion without making a run appear busy while it waits in a batch.
    Retry timestamps stored in the aggregate prevent a poison row from
    monopolizing every recovery pass.
    """

    with runtime.connect_database() as conn:
        rows = conn.execute(
            """
            SELECT id::text, project_id::text
            FROM scan_runs
            WHERE status = 'COMPLETE'
              AND NOT (
                  COALESCE(summary #>> '{_inventory_aggregate,state}', '') = 'complete'
                  AND COALESCE(summary #>> '{_inventory_aggregate,schema_version}', '') = %s
              )
              AND NOT (
                  COALESCE(summary #>> '{_inventory_aggregate,state}', '') = 'failed'
                  AND COALESCE(summary #>> '{_inventory_aggregate,schema_version}', '') = %s
              )
              AND COALESCE(
                  CASE
                      WHEN pg_input_is_valid(
                          NULLIF(summary #>> '{_inventory_aggregate,next_retry_at}', ''),
                          'timestamp with time zone'
                      )
                      THEN NULLIF(
                          summary #>> '{_inventory_aggregate,next_retry_at}', ''
                      )::timestamptz
                  END,
                  TO_TIMESTAMP(0)
              ) <= NOW()
            ORDER BY created_at, id
            LIMIT %s
            """,
            (
                str(runtime.aggregate_schema_version),
                str(runtime.aggregate_schema_version),
                max(1, min(int(limit), 10)),
            ),
        ).fetchall()
    return [
        {
            "job_type": "inventory_aggregate",
            "run_id": str(row[0]),
            "project_id": str(row[1]),
        }
        for row in rows
    ]


def discover_recoverable_monitoring_evaluations(limit: int = 8, *, runtime: ClaimRuntime) -> list[dict[str, str]]:
    """Claim bounded monitoring-only retries without re-ingesting artifacts."""

    with runtime.connect_database() as conn:
        rows = conn.execute(
            """
            WITH candidates AS (
                SELECT id
                FROM scan_runs
                WHERE status = 'COMPLETE'
                  AND source_id IS NOT NULL
                  AND (
                      (
                          COALESCE(ingest_progress #>> '{monitoring_findings,state}', '')
                              IN ('queued', 'retrying')
                          AND COALESCE(
                              CASE
                                  WHEN pg_input_is_valid(
                                      NULLIF(ingest_progress #>> '{monitoring_findings,next_retry_at}', ''),
                                      'timestamp with time zone'
                                  )
                                  THEN NULLIF(
                                      ingest_progress #>> '{monitoring_findings,next_retry_at}', ''
                                  )::timestamptz
                              END,
                              TO_TIMESTAMP(0)
                          ) <= NOW()
                      )
                      OR (
                          COALESCE(ingest_progress #>> '{monitoring_findings,state}', '') = 'evaluating'
                          AND COALESCE(
                              CASE
                                  WHEN pg_input_is_valid(
                                      NULLIF(ingest_progress->>'heartbeat_at', ''),
                                      'timestamp with time zone'
                                  )
                                  THEN NULLIF(ingest_progress->>'heartbeat_at', '')::timestamptz
                              END,
                              created_at
                          ) <= NOW() - (%s * INTERVAL '1 second')
                      )
                  )
                ORDER BY created_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE scan_runs AS run
            SET ingest_progress = COALESCE(run.ingest_progress, '{}'::jsonb)
                || jsonb_build_object(
                    'heartbeat_at', NOW(),
                    'monitoring_worker', %s::text,
                    'monitoring_findings',
                        COALESCE(run.ingest_progress->'monitoring_findings', '{}'::jsonb)
                        || jsonb_build_object(
                            'state', 'evaluating',
                            'phase', COALESCE(
                                run.ingest_progress #>> '{monitoring_findings,phase}',
                                'candidates'
                            ),
                            'recovery_claimed_at', NOW(),
                            'recovery_claimed_by', %s::text
                        )
                )
            FROM candidates
            WHERE run.id = candidates.id
            RETURNING run.id::text, run.project_id::text, run.source_id::text
            """,
            (
                runtime.stale_ingesting_seconds,
                max(1, min(int(limit), 100)),
                runtime.consumer_name,
                runtime.consumer_name,
            ),
        ).fetchall()
    return [
        {
            "job_type": "monitoring_evaluation",
            "run_id": str(row[0]),
            "project_id": str(row[1]),
            "source_id": str(row[2]),
        }
        for row in rows
    ]


def discover_recoverable_comparisons(limit: int = 8, *, runtime: ClaimRuntime) -> list[dict[str, str]]:
    with runtime.connect_database() as conn:
        rows = conn.execute(
            """
            WITH candidates AS (
                SELECT id
                FROM run_comparisons
                WHERE (
                        state = 'queued'
                        AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                      )
                   OR (
                        state = 'running'
                        AND COALESCE(heartbeat_at, started_at, created_at)
                            <= NOW() - (%s * INTERVAL '1 second')
                   )
                ORDER BY created_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE run_comparisons AS comparison
            SET state = 'running',
                heartbeat_at = NOW(),
                progress = COALESCE(comparison.progress, '{}'::jsonb) || jsonb_build_object(
                    'recovery_claimed_at', NOW(),
                    'recovery_claimed_by', %s::text,
                    'recovery_claimed_from_state', comparison.state,
                    'recovery_claim_attempt_count', comparison.attempt_count
                )
            FROM candidates
            WHERE comparison.id = candidates.id
            RETURNING comparison.id::text, comparison.project_id::text
            """,
            (runtime.stale_ingesting_seconds, max(1, limit), runtime.consumer_name),
        ).fetchall()
    return [
        {
            "job_type": "comparison",
            "comparison_id": row[0],
            "project_id": row[1],
        }
        for row in rows
    ]


def _degrade_obsolete_comparison_finding_evaluations(
    conn: psycopg.Connection,
    *,
    runtime: ClaimRuntime,
    limit: int,
) -> int:
    """Terminally quarantine legacy finding retries without evaluating their evidence."""

    rows = conn.execute(
        """
        WITH candidates AS (
            SELECT id
            FROM run_comparisons
            WHERE state = 'complete'
              AND algorithm_version IS DISTINCT FROM %s
              AND COALESCE(summary #>> '{findings_evaluation,state}', '')
                  IN ('queued', 'retrying', 'evaluating', 'degraded')
              AND COALESCE(summary #>> '{findings_evaluation,error_code}', '')
                  <> 'COMPARISON_ALGORITHM_OBSOLETE'
            ORDER BY completed_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
        )
        UPDATE run_comparisons AS comparison
        SET heartbeat_at = NOW(),
            progress = COALESCE(comparison.progress, '{}'::jsonb) || jsonb_build_object(
                'findings_evaluation_state', 'degraded'
            ),
            summary = jsonb_set(
                COALESCE(comparison.summary, '{}'::jsonb),
                '{findings_evaluation}',
                COALESCE(comparison.summary->'findings_evaluation', '{}'::jsonb)
                    || jsonb_build_object(
                        'state', 'degraded',
                        'next_retry_at', NULL,
                        'retryable', FALSE,
                        'error_code', 'COMPARISON_ALGORITHM_OBSOLETE',
                        'algorithm_version', comparison.algorithm_version,
                        'current_algorithm_version', %s::text
                    ),
                TRUE
            )
        FROM candidates
        WHERE comparison.id = candidates.id
        RETURNING comparison.id::text, comparison.project_id::text,
                  comparison.algorithm_version
        """,
        (runtime.comparison_algorithm_version, max(1, min(int(limit), 100)), runtime.comparison_algorithm_version),
    ).fetchall()
    for comparison_id, project_id, algorithm_version in rows:
        runtime.write_audit(
            conn,
            str(project_id),
            "COMPARISON_FINDINGS_EVALUATION_FAILED",
            "run_comparison",
            str(comparison_id),
            {
                "worker": runtime.consumer_name,
                "error_code": "COMPARISON_ALGORITHM_OBSOLETE",
                "reason": "algorithm_obsolete",
                "algorithm_version": str(algorithm_version or "unknown")[:128],
                "current_algorithm_version": runtime.comparison_algorithm_version,
            },
        )
    return len(rows)


def discover_recoverable_comparison_finding_evaluations(
    limit: int = 8, *, runtime: ClaimRuntime
) -> list[dict[str, str]]:
    """Claim derived finding retries while keeping a valid comparison visible."""

    with runtime.connect_database() as conn:
        _degrade_obsolete_comparison_finding_evaluations(conn, limit=limit, runtime=runtime)
        rows = conn.execute(
            """
            WITH candidates AS (
                SELECT id
                FROM run_comparisons
                WHERE state = 'complete'
                  AND algorithm_version = %s
                  AND (
                      (
                          COALESCE(summary #>> '{findings_evaluation,state}', '') IN ('queued', 'retrying')
                          AND COALESCE(
                              CASE
                                  WHEN pg_input_is_valid(
                                      NULLIF(summary #>> '{findings_evaluation,next_retry_at}', ''),
                                      'timestamp with time zone'
                                  )
                                  THEN NULLIF(
                                      summary #>> '{findings_evaluation,next_retry_at}', ''
                                  )::timestamptz
                              END,
                              TO_TIMESTAMP(0)
                          ) <= NOW()
                      )
                      OR (
                          COALESCE(summary #>> '{findings_evaluation,state}', '') = 'evaluating'
                          AND COALESCE(heartbeat_at, completed_at, created_at)
                              <= NOW() - (%s * INTERVAL '1 second')
                      )
                  )
                ORDER BY completed_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE run_comparisons AS comparison
            SET heartbeat_at = NOW(),
                summary = jsonb_set(
                    COALESCE(comparison.summary, '{}'::jsonb),
                    '{findings_evaluation}',
                    COALESCE(comparison.summary->'findings_evaluation', '{}'::jsonb)
                        || jsonb_build_object(
                            'state', 'evaluating',
                            'recovery_claimed_at', NOW(),
                            'recovery_claimed_by', %s::text
                        ),
                    TRUE
                )
            FROM candidates
            WHERE comparison.id = candidates.id
            RETURNING comparison.id::text, comparison.project_id::text
            """,
            (
                runtime.comparison_algorithm_version,
                runtime.stale_ingesting_seconds,
                max(1, min(int(limit), 100)),
                runtime.consumer_name,
            ),
        ).fetchall()
    return [
        {
            "job_type": "comparison_findings_evaluation",
            "comparison_id": str(row[0]),
            "project_id": str(row[1]),
        }
        for row in rows
    ]


def ensure_group(*, runtime: StreamRuntime) -> None:
    try:
        runtime.client.xgroup_create(runtime.stream_name, runtime.group_name, id="0", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def claim_stale_messages(
    start_id: str = "0-0", *, runtime: StreamRuntime
) -> tuple[str, list[tuple[str, dict[str, str]]]]:
    try:
        result = runtime.client.xautoclaim(
            runtime.stream_name,
            runtime.group_name,
            runtime.consumer_name,
            min_idle_time=runtime.pending_idle_ms,
            start_id=start_id,
            count=10,
        )
    except redis.RedisError:
        return start_id, []

    if not result:
        return start_id, []

    # redis-py returns (next_start_id, [(id, fields), ...], [deleted_ids])
    next_start_id = result[0] if len(result) > 0 else start_id
    messages = result[1] if len(result) > 1 else []
    return next_start_id, messages or []
