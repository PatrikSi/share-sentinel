"""Bounded read models for retained collection coverage and provenance.

This module presents stored evidence; it does not infer permission changes or
recompute the worker's comparison authority from inventory cardinalities.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Text, case, cast, func, select
from sqlalchemy.orm import Session, aliased

from app.comparison_contract import comparison_algorithm_is_current
from app.models import RunComparison, ScanRun
from app.services.run_diagnostics import load_run_diagnostic_counts

MAX_COVERAGE_RUNS = 200
MAX_COMPATIBILITY_BYTES = 16 * 1024
MAX_COUNT = 2**63 - 1
COUNT_FIELDS = ("endpoints", "resources", "items", "errors")
CONTEXT_TEXT_FIELDS = {
    "source": 128, "provider": 32, "collection_mode": 128,
    "assessed_identity": 512, "auth_type": 64, "auth_mode": 64,
    "tenant_id": 256, "client_id": 256, "discovery_completeness": 128,
    "tool_version": 64, "sync_mode": 64,
}
COVERAGE_FLAGS = (
    "structural_complete", "content_complete", "files_included",
    "permissions_assessed", "permissions_complete",
)
COMPARISON_COUNT_FIELDS = ("appeared", "disappeared", "changed", "indeterminate", "total")
COMPARISON_EXACT_FIELDS = ("exact", "resource_summary_exact", "item_churn_computed")
COMPATIBILITY_BOOL_FIELDS = (
    "structural_interpretable", "content_interpretable", "access_context_comparable",
    "access_provider_coverage_complete", "capability_applicable", "capability_provider_coverage_complete",
    "smb_identity_required", "identity_applicable", "identity_scope_exact",
    "access_interpretable", "capability_interpretable", "direct_permissions_assessed",
    "direct_permissions_complete", "direct_permissions_interpretable", "direct_permissions_scope_exact",
)
MONITORING_TEXT_FIELDS = {"state": 32, "phase": 64, "reason": 256, "error_code": 128, "next_retry_at": 64}
MONITORING_COUNT_FIELDS = ("attempt_count", "observed", "resolved")


def bounded_json(expression, max_bytes: int):
    """Admit encoded JSON in SQL before the driver allocates/decodes it.

    Storage size is insufficient because compressed legacy JSON can expand
    dramatically. Callers normally pass individual primitive paths instead
    of an entire summary, collection context, or progress document.
    """

    return case((func.octet_length(cast(expression, Text)) <= max_bytes, expression), else_=None)


def utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    normalized = utc_datetime(value)
    return normalized.isoformat() if normalized else None


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def _bool(value: object) -> bool | None:
    return value if type(value) is bool else None


def _text(value: object, maximum: int) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= maximum else None


def _string_list(value: object, *, limit: int = 64, max_chars: int = 512) -> list[str] | None:
    if not isinstance(value, list) or len(value) > limit:
        return None
    if any(not isinstance(item, str) or len(item) > max_chars for item in value):
        return None
    return value


def _status(value: object) -> str:
    return str(getattr(value, "value", value))


def _run_coverage_projection():
    context = ScanRun.collection_context
    metadata = context["metadata"]
    monitoring = ScanRun.ingest_progress["monitoring_findings"]
    return (
        ScanRun.id, ScanRun.source_id, ScanRun.name, ScanRun.created_at, ScanRun.status,
        *(bounded_json(ScanRun.summary[field], 32).label(f"count_{field}") for field in COUNT_FIELDS),
        *(bounded_json(context[field], cap * 6 + 2).label(f"context_{field}")
          for field, cap in CONTEXT_TEXT_FIELDS.items()),
        *(bounded_json(context[field], 8192).label(f"context_{field}") for field in ("scopes", "roles")),
        bounded_json(context["partial"], 8).label("partial"),
        *(bounded_json(metadata[field], 8).label(field) for field in COVERAGE_FLAGS),
        bounded_json(metadata["inventory_ingest"]["status"], 128).label("inventory_ingest_status"),
        bounded_json(metadata["permission_ingest"]["status"], 128).label("permission_ingest_status"),
        bounded_json(metadata["collection"]["target_scope"]["target_count"], 32).label("context_target_count"),
        bounded_json(ScanRun.target_scope["target_count"], 32).label("fallback_target_count"),
        *(bounded_json(monitoring[field], cap * 6 + 2).label(f"monitoring_{field}")
          for field, cap in MONITORING_TEXT_FIELDS.items()),
        *(bounded_json(monitoring[field], 32).label(f"monitoring_{field}")
          for field in MONITORING_COUNT_FIELDS),
    )


def _coverage_payload(row) -> tuple[dict[str, Any], list[str]]:
    flags = {field: _bool(getattr(row, field)) for field in COVERAGE_FLAGS}
    partial = _bool(row.partial)
    reasons: list[str] = []
    if flags["structural_complete"] is not True:
        reasons.append("Structural coverage is incomplete or unavailable.")
    if flags["files_included"] is True and flags["content_complete"] is not True:
        reasons.append("Requested content enumeration is incomplete or unavailable.")
    if flags["files_included"] is None:
        reasons.append("Whether content enumeration was requested is unknown.")
    if partial is True:
        reasons.append("The retained collection context marks this snapshot partial.")
    elif partial is None:
        reasons.append("The retained collection completeness declaration is unavailable.")
    permissions_incomplete = flags["permissions_assessed"] is True and flags["permissions_complete"] is not True
    if permissions_incomplete:
        reasons.append("Direct permissions were assessed but their coverage is incomplete or unavailable.")
    elif flags["permissions_assessed"] is None and flags["permissions_complete"] is not True:
        reasons.append("Whether direct permissions were assessed is unknown.")
    run_status = _status(row.status)
    if run_status == "FAILED":
        state = "failed"
        reasons.append("Ingestion failed; retained counts and evidence may be incomplete.")
    elif run_status != "COMPLETE":
        state = "in_progress"
        reasons.append("Ingestion has not completed; counts and coverage are provisional.")
    elif permissions_incomplete or partial is True or flags["structural_complete"] is False or (
        flags["files_included"] is True and flags["content_complete"] is False
    ):
        state = "partial"
    elif partial is False and flags["structural_complete"] is True and (
        flags["files_included"] is False or
        (flags["files_included"] is True and flags["content_complete"] is True)
    ) and (flags["permissions_assessed"] is not None or flags["permissions_complete"] is True):
        state = "complete"
    else:
        state = "unknown"
    def dimension(complete):
        return "complete" if complete is True else "partial" if complete is False else "unknown"

    return {
        "state": state, "state_semantics": "inventory_and_assessed_permissions", **flags, "partial": partial,
        "dimensions": {
            "structural": dimension(flags["structural_complete"]),
            "content": "not_assessed" if flags["files_included"] is False else dimension(flags["content_complete"]),
            "direct_permissions": (
                "complete" if flags["permissions_complete"] is True
                else "not_assessed" if flags["permissions_assessed"] is False
                else dimension(flags["permissions_complete"])
            ),
        },
        "inventory_ingest_status": _text(row.inventory_ingest_status, 64),
        "permission_ingest_status": _text(row.permission_ingest_status, 64),
        "reasons": reasons,
    }, reasons


def load_run_coverage_snapshots(
    db: Session, project_id: uuid.UUID, run_ids: Sequence[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    """Load bounded retained evidence for already-selected project run IDs.

    Missing or cross-project runs are absent from the result. The caller must
    authorize the project; this helper independently enforces data scoping.
    Counts from summary JSON are not defaulted to zero when unavailable.
    """

    selected = list(dict.fromkeys(run_ids))
    if len(selected) > MAX_COVERAGE_RUNS:
        raise ValueError(f"coverage snapshots are limited to {MAX_COVERAGE_RUNS} runs")
    if not selected:
        return {}
    rows = db.execute(
        select(*_run_coverage_projection()).where(ScanRun.project_id == project_id, ScanRun.id.in_(selected))
    ).all()
    diagnostics = load_run_diagnostic_counts(db, [row.id for row in rows])
    snapshots = {}
    for row in rows:
        limitations: list[str] = []
        counts = {field: _count(getattr(row, f"count_{field}")) for field in COUNT_FIELDS}
        if any(value is None for value in counts.values()):
            limitations.append("Some summary counts are missing, invalid, or exceed the bounded evidence contract.")
        counts.update(diagnostics[row.id])
        if counts["errors"] is not None and counts["errors"] != (
            counts["actionable_issues"] + counts["connection_observations"]
        ):
            limitations.append("The stored diagnostic summary differs from currently retained diagnostic rows.")
        context = {
            field: _text(getattr(row, f"context_{field}"), cap) for field, cap in CONTEXT_TEXT_FIELDS.items()
        }
        context.update({
            field: _string_list(getattr(row, f"context_{field}"), limit=32, max_chars=256)
            for field in ("scopes", "roles")
        })
        context_available = any(value is not None for value in context.values())
        if not context_available:
            limitations.append("Collection context is unavailable, invalid, or too large to present safely.")
        coverage, _ = _coverage_payload(row)
        monitoring = {
            field: _text(getattr(row, f"monitoring_{field}"), cap)
            for field, cap in MONITORING_TEXT_FIELDS.items()
        }
        monitoring.update({field: _count(getattr(row, f"monitoring_{field}")) for field in MONITORING_COUNT_FIELDS})
        context_targets = _count(row.context_target_count)
        fallback_targets = _count(row.fallback_target_count)
        expected = context_targets if context_targets is not None else fallback_targets
        if context_targets is not None and fallback_targets is not None and context_targets != fallback_targets:
            expected = None
            limitations.append("Retained target-count declarations disagree; expected target coverage is unknown.")
        snapshots[row.id] = {
            "id": str(row.id), "source_id": str(row.source_id) if row.source_id else None,
            "name": row.name, "created_at": _iso(row.created_at), "status": _status(row.status),
            "counts": counts, "counts_provisional": _status(row.status) != "COMPLETE",
            "coverage": coverage, "context": context, "context_available": context_available,
            "monitoring": monitoring, "expected_declared_targets": expected, "limitations": limitations,
        }
    return snapshots


def _compatibility_payload(raw: object) -> tuple[dict[str, Any], bool]:
    if not isinstance(raw, dict):
        return {"status": "unknown", "reasons": ["Stored comparison compatibility is unavailable or too large."]}, False
    status = raw.get("status")
    reasons = _string_list(raw.get("reasons"))
    if status not in {"compatible", "partial", "incompatible"} or reasons is None:
        return {"status": "unknown", "reasons": ["Stored comparison compatibility is incomplete or invalid."]}, False
    result = {"status": status, "reasons": reasons}
    result.update({field: _bool(raw.get(field)) for field in COMPATIBILITY_BOOL_FIELDS})
    result["unsupported_access_providers"] = _string_list(raw.get("unsupported_access_providers"), limit=16, max_chars=32)
    return result, True


def load_comparison_references(
    db: Session, project_id: uuid.UUID, comparison_ids: Sequence[uuid.UUID],
) -> dict[uuid.UUID, dict[str, Any]]:
    selected = list(dict.fromkeys(comparison_ids))
    if len(selected) > MAX_COVERAGE_RUNS:
        raise ValueError(f"comparison references are limited to {MAX_COVERAGE_RUNS} rows")
    if not selected:
        return {}
    baseline = aliased(ScanRun)
    current = aliased(ScanRun)
    stmt = (
        select(
            RunComparison.id, RunComparison.source_id, RunComparison.baseline_run_id,
            RunComparison.current_run_id, RunComparison.state, RunComparison.algorithm_version,
            RunComparison.created_at, RunComparison.completed_at,
            baseline.name.label("baseline_name"), baseline.created_at.label("baseline_created_at"),
            baseline.status.label("baseline_status"),
            current.name.label("current_name"), current.created_at.label("current_created_at"),
            current.status.label("current_status"),
            bounded_json(RunComparison.compatibility, MAX_COMPATIBILITY_BYTES).label("compatibility"),
            *(bounded_json(RunComparison.summary[field], 32).label(f"summary_{field}")
              for field in COMPARISON_COUNT_FIELDS),
            *(bounded_json(RunComparison.summary[field], 8).label(f"summary_{field}")
              for field in COMPARISON_EXACT_FIELDS),
        )
        .select_from(RunComparison)
        .outerjoin(baseline, (baseline.id == RunComparison.baseline_run_id) & (baseline.project_id == project_id))
        .outerjoin(current, (current.id == RunComparison.current_run_id) & (current.project_id == project_id))
        .where(RunComparison.project_id == project_id, RunComparison.id.in_(selected))
    )
    references = {}
    for row in db.execute(stmt).all():
        compatibility, available = _compatibility_payload(row.compatibility)
        labels = {}
        for side in ("baseline", "current"):
            name = getattr(row, f"{side}_name")
            labels[f"{side}_run"] = None if name is None else {
                "id": str(getattr(row, f"{side}_run_id")), "name": name,
                "created_at": _iso(getattr(row, f"{side}_created_at")),
                "status": _status(getattr(row, f"{side}_status")),
            }
        references[row.id] = {
            "id": str(row.id), "source_id": str(row.source_id) if row.source_id else None,
            "baseline_run_id": str(row.baseline_run_id), "current_run_id": str(row.current_run_id),
            **labels, "state": row.state, "algorithm_version": row.algorithm_version,
            "algorithm_current": comparison_algorithm_is_current(row.algorithm_version),
            "created_at": _iso(row.created_at), "completed_at": _iso(row.completed_at),
            "compatibility": compatibility, "compatibility_available": available,
            "summary": {
                **{field: _count(getattr(row, f"summary_{field}")) for field in COMPARISON_COUNT_FIELDS},
                **{field: _bool(getattr(row, f"summary_{field}")) for field in COMPARISON_EXACT_FIELDS},
            },
        }
    return references
