from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.comparison_contract import LEGACY_COMPARISON_ALGORITHM_WARNING
from app.db import get_db
from app.deps import AuthContext, get_auth_context, request_meta, require_project_role, require_token_scopes
from app.enums import ProjectRole
from app.models import CollectionSource, RunComparison, ScanRun
from app.pagination import (
    KeysetColumn,
    apply_keyset_pagination,
    paginate_rows,
    parse_datetime_cursor_value,
    parse_uuid_cursor_value,
)
from app.services.audit import write_audit_event
from app.services.source_coverage import load_comparison_references, load_run_coverage_snapshots, utc_datetime
from app.token_scopes import SCOPE_READ_INVENTORY, SCOPE_READ_RUNS, SCOPE_READ_SOURCES

router = APIRouter(prefix="/projects/{project_id}", tags=["coverage history"])
HISTORY_CURSOR = (
    KeysetColumn("created_at", ScanRun.created_at, direction="desc", parser=parse_datetime_cursor_value),
    KeysetColumn("id", ScanRun.id, direction="desc", parser=parse_uuid_cursor_value),
)
HISTORY_LIMITATIONS = [
    "This is retained source-linked history. Deleted runs and comparisons are not included.",
    "Source association usually occurs near terminal ingestion; active or unidentified attempts may be absent.",
    "Run timestamps identify run creation, not collection completion. New source identities have separate histories.",
    "A missing comparison is unavailable evidence, not proof of no changes or a first collection.",
    "Inventory counts are observations; fewer collected records do not establish reduced access or confirmed removals.",
]


def _audit_read(db, request, auth, project_id, *, action, object_type, object_id, metadata):
    write_audit_event(
        db, action=action, object_type=object_type, object_id=str(object_id), project_id=project_id,
        actor_user_id=auth.user_id, actor_token_id=auth.token_id,
        metadata={**request_meta(request), **metadata},
    )
    db.commit()


@router.get("/sources/{source_id}/runs/{run_id}", response_model=dict)
def source_run_reference(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_SOURCES, SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    """Validate a retained selection without loading run evidence JSON."""
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run = db.execute(select(
        ScanRun.id, ScanRun.source_id, ScanRun.name, ScanRun.status, ScanRun.created_at,
    ).where(
        ScanRun.project_id == project_id, ScanRun.source_id == source_id, ScanRun.id == run_id,
    )).one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="run not retained in this source")
    payload = {
        "id": str(run.id), "source_id": str(run.source_id), "name": run.name,
        "status": run.status.value if hasattr(run.status, "value") else str(run.status),
        "created_at": utc_datetime(run.created_at).isoformat() if run.created_at else None,
    }
    _audit_read(
        db, request, auth, project_id, action="SOURCE_RUN_REFERENCE_VIEWED", object_type="scan_run",
        object_id=run_id, metadata={"source_id": str(source_id)},
    )
    return payload


@router.get("/sources/{source_id}/history", response_model=dict)
def source_history(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_SOURCES, SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    source = db.execute(
        select(CollectionSource.id).where(CollectionSource.id == source_id, CollectionSource.project_id == project_id)
    ).scalar_one_or_none()
    if source is None:
        raise HTTPException(status_code=404, detail="source not found in project")
    stmt = select(ScanRun.id, ScanRun.created_at).where(
        ScanRun.project_id == project_id, ScanRun.source_id == source_id,
    )
    stmt = apply_keyset_pagination(stmt, HISTORY_CURSOR, cursor, limit)
    candidates = [SimpleNamespace(id=row.id, created_at=utc_datetime(row.created_at)) for row in db.execute(stmt).all()]
    rows, next_cursor = paginate_rows(candidates, HISTORY_CURSOR, limit)
    run_ids = [row.id for row in rows]
    snapshots = load_run_coverage_snapshots(db, project_id, run_ids)
    comparisons_by_run = {}
    if run_ids:
        latest_id = (
            select(RunComparison.id)
            .where(RunComparison.project_id == project_id, RunComparison.current_run_id == ScanRun.id)
            .order_by(RunComparison.created_at.desc(), RunComparison.id.desc())
            .limit(1).correlate(ScanRun).scalar_subquery()
        )
        references = db.execute(
            select(ScanRun.id, latest_id.label("comparison_id"))
            .where(ScanRun.project_id == project_id, ScanRun.id.in_(run_ids))
        ).all()
        comparisons = load_comparison_references(
            db, project_id, [row.comparison_id for row in references if row.comparison_id is not None],
        )
        comparisons_by_run = {row.id: comparisons.get(row.comparison_id) for row in references}
    limitations = list(HISTORY_LIMITATIONS)
    if any(run_id not in snapshots for run_id in run_ids):
        limitations.append("Some selected runs became unavailable during this request; refresh the retained history.")
    payload = {
        "source_id": str(source_id), "generated_at": datetime.now(tz=UTC).isoformat(),
        "history_scope": "retained_source_runs", "limitations": limitations,
        "items": [
            {"run": snapshots[run_id], "comparison": comparisons_by_run.get(run_id)}
            for run_id in run_ids if run_id in snapshots
        ],
        "next_cursor": next_cursor,
    }
    _audit_read(
        db, request, auth, project_id, action="SOURCE_HISTORY_VIEWED", object_type="collection_source",
        object_id=source_id, metadata={"limit": limit, "result_count": len(payload["items"])},
    )
    return payload


@router.get("/comparisons/{comparison_id}/coverage", response_model=dict)
def comparison_coverage(
    project_id: uuid.UUID,
    comparison_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    comparison = load_comparison_references(db, project_id, [comparison_id]).get(comparison_id)
    if comparison is None:
        raise HTTPException(status_code=404, detail="comparison not found in project")
    baseline_id = uuid.UUID(comparison["baseline_run_id"])
    current_id = uuid.UUID(comparison["current_run_id"])
    snapshots = load_run_coverage_snapshots(db, project_id, [baseline_id, current_id])
    baseline, current = snapshots.get(baseline_id), snapshots.get(current_id)
    limitations = [
        "Count differences describe retained inventory observations, not confirmed resource, permission, or access changes.",
        "Interpret each evidence dimension using the stored comparison compatibility and materialized change records.",
    ]
    if baseline is None or current is None:
        limitations.append("A referenced run is unavailable; collection coverage and observed count deltas are incomplete.")
    if comparison["state"] != "complete":
        limitations.append("The comparison is not complete; its compatibility and counts are preliminary.")
    if not comparison["algorithm_current"]:
        limitations.append(LEGACY_COMPARISON_ALGORITHM_WARNING)
    if not comparison["compatibility_available"]:
        limitations.append("Stored comparison compatibility could not be safely presented.")
    deltas = {}
    for field in ("endpoints", "resources", "items"):
        before = baseline["counts"][field] if baseline else None
        after = current["counts"][field] if current else None
        deltas[field] = after - before if before is not None and after is not None else None
    interpretations = ("structural_interpretable", "content_interpretable", "access_interpretable", "capability_interpretable")
    conclusions_available = bool(
        comparison["state"] == "complete" and comparison["algorithm_current"]
        and comparison["compatibility_available"] and baseline and current
        and baseline["status"] == "COMPLETE" and current["status"] == "COMPLETE"
        and any(comparison["compatibility"].get(field) is True for field in interpretations)
    )
    payload = {
        "comparison_id": str(comparison_id), "source_id": comparison["source_id"],
        "generated_at": datetime.now(tz=UTC).isoformat(), "baseline": baseline, "current": current,
        "compatibility": comparison["compatibility"],
        "algorithm": {"version": comparison["algorithm_version"], "current": comparison["algorithm_current"]},
        "comparison_state": comparison["state"], "conclusions_available": conclusions_available,
        "observed_count_deltas": deltas, "delta_semantics": "observed_inventory_counts_only", "limitations": limitations,
    }
    _audit_read(
        db, request, auth, project_id, action="COMPARISON_COVERAGE_VIEWED", object_type="run_comparison",
        object_id=comparison_id, metadata={"conclusions_available": conclusions_available},
    )
    return payload
