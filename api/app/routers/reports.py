"""Authenticated downloads of bounded retained-evidence reports."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.db import get_db
from app.deps import AuthContext, get_auth_context, request_meta, require_project_role, require_token_scopes
from app.enums import ProjectRole
from app.rate_limit import RateLimiter
from app.redis_client import create_redis_client
from app.services.admission import AdmissionBackendUnavailable, LeaseAdmission
from app.services.audit import write_audit_event
from app.services.evidence_reports import (
    REPORT_CSP,
    REPORT_SCHEMA_VERSION,
    build_report,
    render_html,
    report_snapshot,
    serialize_json,
)
from app.token_scopes import SCOPE_READ_FINDINGS, SCOPE_READ_INVENTORY, SCOPE_READ_RUNS

router = APIRouter(prefix="/projects/{project_id}", tags=["reports"])
rate_limiter = RateLimiter()
_settings = get_settings()
report_admission = LeaseAdmission(
    min(_settings.api_inventory_export_max_concurrent, 4),
    redis_client=create_redis_client(), namespace="admission:evidence-report:leases", lease_seconds=300,
)


class ReportResponse(Response):
    """Keep the local memory slot until bytes leave the ASGI response."""

    def __init__(self, *args, release_slot, **kwargs):
        super().__init__(*args, **kwargs)
        self._release_slot = release_slot

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await run_in_threadpool(self._release_slot)


def _download_report(project_id, object_id, kind, format, request, db, auth):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    # Release the request's read/auth connection before acquiring a fresh
    # snapshot connection; single-connection deployments must still work.
    db.rollback()
    settings = get_settings()
    rate_limiter.check(
        request, "evidence_report", limit=settings.api_inventory_export_rate_limit,
        window_seconds=settings.api_inventory_export_rate_window_seconds,
        actor_key=f"evidence-report:{auth.token_id or auth.user_id}", fail_open=False,
    )
    try:
        lease = report_admission.acquire()
    except AdmissionBackendUnavailable:
        raise HTTPException(status_code=503, detail="report capacity backend unavailable", headers={"Retry-After": "30"}) from None
    if lease is None:
        raise HTTPException(status_code=503, detail="report capacity exhausted", headers={"Retry-After": "30"})
    try:
        with report_snapshot() as snapshot:
            report = build_report(snapshot, project_id, object_id, kind, auth)
        payload = render_html(report) if format == "html" else serialize_json(report)
        if not lease.renew():
            raise HTTPException(status_code=503, detail="report capacity lease expired; retry generation", headers={"Retry-After": "30"})
        write_audit_event(
            db, action="EVIDENCE_REPORT_GENERATED", object_type=kind, object_id=str(object_id),
            actor_user_id=auth.user_id, actor_token_id=auth.token_id, project_id=project_id,
            metadata={**request_meta(request), "report_id": report["report_id"], "schema_version": REPORT_SCHEMA_VERSION,
                      "format": format, "bytes": len(payload), "truncated": report["truncated"],
                      "sections": report["section_manifest"]},
        )
        db.commit()
        return ReportResponse(
            content=payload, media_type="text/html" if format == "html" else "application/json",
            release_slot=lease.release,
            headers={
                "Content-Disposition": f'attachment; filename="share-sentinel-{kind}-{object_id}.{format}"',
                "Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": REPORT_CSP, "Referrer-Policy": "no-referrer",
                "X-Share-Sentinel-Report-Id": report["report_id"],
                "X-Share-Sentinel-Report-Truncated": str(report["truncated"]).lower(),
                "X-Share-Sentinel-Report-Schema-Version": str(REPORT_SCHEMA_VERSION),
            },
        )
    except BaseException:
        lease.release()
        raise


@router.get("/findings/{finding_id}/report")
def finding_report(
    project_id: uuid.UUID, finding_id: uuid.UUID, request: Request,
    format: Literal["json", "html"] = Query(default="html"),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_FINDINGS, SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    return _download_report(project_id, finding_id, "finding", format, request, db, auth)


@router.get("/comparisons/{comparison_id}/report")
def comparison_report(
    project_id: uuid.UUID, comparison_id: uuid.UUID, request: Request,
    format: Literal["json", "html"] = Query(default="html"),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    return _download_report(project_id, comparison_id, "comparison", format, request, db, auth)
