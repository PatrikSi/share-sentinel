"""Transactional settings publication and bounded, non-mutating previews."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.deps import AuthContext, require_project_role, revalidate_auth_context
from app.enums import ProjectRole
from app.locking import lock_project_admin_guard
from app.models import Project, ProjectMember, RefreshToken, RunComparison, ScanRun, User
from app.policy_contract import (
    CATALOGUE_HASH,
    CATALOGUE_VERSION,
    POLICY_IDS,
    apply_overrides,
    comparison_candidate,
    configuration_hash,
    default_configuration,
    effective_policy,
    policy_allows,
    run_candidate,
)
from app.policy_models import ProjectPolicyConfiguration, ProjectPolicyRevision
from app.services.audit import write_audit_event


def configuration_payload(configuration: dict, revision: int, updated_at: datetime | None) -> dict:
    configuration = apply_overrides(configuration, [])
    return {"schema_version": 1, "revision": revision, "catalogue_version": CATALOGUE_VERSION,
            "catalogue_hash": CATALOGUE_HASH, "configuration_hash": configuration_hash(configuration),
            "policies": [effective_policy(configuration, key) for key in POLICY_IDS], "updated_at": updated_at}


def validated_configuration(configuration: dict, digest: str) -> dict:
    try:
        value = apply_overrides(configuration, [])
        if configuration_hash(value) != digest:
            raise ValueError("Invalid policy configuration hash")
        return value
    except ValueError:
        raise HTTPException(503, {"code": "POLICY_CONFIGURATION_INVALID", "message": "Policy configuration is unavailable"}) from None


def current_configuration(db: Session, project_id: uuid.UUID) -> tuple[dict, int, datetime | None]:
    if db.execute(select(Project.id).where(Project.id == project_id)).scalar_one_or_none() is None:
        raise HTTPException(404, "project not found")
    row = db.execute(select(ProjectPolicyConfiguration).where(ProjectPolicyConfiguration.project_id == project_id)).scalar_one_or_none()
    if row is None:
        return default_configuration(), 0, None
    configuration = validated_configuration(row.configuration, row.configuration_hash)
    return configuration, row.revision, row.updated_at


def publish_configuration(db: Session, *, project_id: uuid.UUID, auth: AuthContext, expected_revision: int,
                          policies: list[dict], note: str, rollback_revision: int | None = None) -> dict:
    if auth.user_id is None or auth.token_id is not None:
        raise HTTPException(403, "user login required")
    require_project_role(project_id, ProjectRole.ADMIN, auth, db)
    lock_project_admin_guard(db, project_id)
    if db.execute(select(Project.id).where(Project.id == project_id)).scalar_one_or_none() is None:
        raise HTTPException(404, "project not found")
    defaults = default_configuration()
    db.execute(insert(ProjectPolicyConfiguration).values(project_id=project_id, revision=0,
        configuration=defaults, configuration_hash=configuration_hash(defaults)).on_conflict_do_nothing())
    head = db.execute(select(ProjectPolicyConfiguration).where(ProjectPolicyConfiguration.project_id == project_id)
                      .with_for_update().execution_options(populate_existing=True)).scalar_one()
    # Waiting on a concurrent publication is an authorization boundary too.
    # Keep mutable actor rows locked through publication, matching revocation
    # and project-admin mutation transactions. Acquire them only after the head
    # wait so a revocation that completed while waiting wins.
    db.execute(select(User.id).where(User.id == auth.user_id).with_for_update()).scalar_one_or_none()
    if auth.session_id is not None:
        db.execute(select(RefreshToken.id).where(RefreshToken.id == auth.session_id).with_for_update()).scalar_one_or_none()
    db.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == project_id,
        ProjectMember.user_id == auth.user_id).with_for_update()).scalar_one_or_none()
    db.expire_all()
    revalidate_auth_context(auth, db)
    require_project_role(project_id, ProjectRole.ADMIN, auth, db)
    if head.revision != expected_revision:
        raise HTTPException(409, {"code": "POLICY_CONFIGURATION_STALE", "message": "Policy settings changed; reload before saving"})
    if rollback_revision is not None:
        if rollback_revision == 0:
            base = defaults
        else:
            prior = db.execute(select(ProjectPolicyRevision).where(ProjectPolicyRevision.project_id == project_id,
                ProjectPolicyRevision.revision == rollback_revision)).scalar_one_or_none()
            if prior is None:
                raise HTTPException(404, "policy revision not found")
            base = validated_configuration(prior.configuration, prior.configuration_hash)
    else:
        base = validated_configuration(head.configuration, head.configuration_hash)
    try:
        configuration = apply_overrides(base, policies)
    except ValueError as exc:
        raise HTTPException(422, {"code": "POLICY_CONFIGURATION_INVALID", "message": str(exc)}) from None
    revision = head.revision + 1
    digest = configuration_hash(configuration)
    now = datetime.now(tz=UTC)
    db.add(ProjectPolicyRevision(project_id=project_id, revision=revision, configuration=configuration,
        configuration_hash=digest, actor_user_id=auth.user_id, note=note, rollback_revision=rollback_revision))
    head.revision, head.configuration_hash, head.configuration, head.updated_at = revision, digest, configuration, now
    write_audit_event(db, action="POLICY_CONFIGURATION_ROLLED_BACK" if rollback_revision is not None else "POLICY_CONFIGURATION_UPDATED",
        object_type="policy_configuration", object_id=str(project_id), project_id=project_id, actor_user_id=auth.user_id,
        metadata={"revision": revision, "configuration_hash": digest, "rollback_revision": rollback_revision})
    db.flush()
    return configuration_payload(configuration, revision, now)


def preview_configuration(db: Session, *, project_id: uuid.UUID, auth: AuthContext, kind: str,
                          subject_id: uuid.UUID, policies: list[dict], limit: int) -> dict[str, Any]:
    if auth.user_id is None or auth.token_id is not None:
        raise HTTPException(403, "user login required")
    if kind not in {"run", "comparison"} or not 1 <= limit <= 200:
        raise HTTPException(422, "invalid preview bounds")
    db.expire_all()
    revalidate_auth_context(auth, db)
    require_project_role(project_id, ProjectRole.ADMIN, auth, db)
    base, revision, _ = current_configuration(db, project_id)
    try:
        configuration = apply_overrides(base, policies)
    except ValueError as exc:
        raise HTTPException(422, {"code": "POLICY_CONFIGURATION_INVALID", "message": str(exc)}) from None
    counts = {key: {"matched": 0, "suppressed": 0, "unknown": 0, "samples": []} for key in POLICY_IDS}
    # Per-cell projection happens in PostgreSQL before JSON decoding. Row and
    # byte bounds cover both admitted results and the one-row truncation probe.
    if kind == "run":
        subject = db.execute(select(ScanRun.id, ScanRun.status).where(ScanRun.id == subject_id,
            ScanRun.project_id == project_id)).first()
        if subject is None:
            raise HTTPException(404, "retained run not found")
        if str(subject.status.value) != "COMPLETE":
            raise HTTPException(409, "preview requires a complete retained run")
        rows = db.execute(text("""
            SELECT id, COALESCE(provider,split_part(resource_type::text,'_',1)), exposure::text,
                CASE WHEN octet_length(COALESCE(exposure_evidence,'{}'::jsonb)::text)<=8192 THEN exposure_evidence END,
                CASE WHEN octet_length(COALESCE(access_capabilities,'{}'::jsonb)::text)<=8192 THEN access_capabilities END,
                octet_length(COALESCE(exposure_evidence,'{}'::jsonb)::text)>8192
                    OR octet_length(COALESCE(access_capabilities,'{}'::jsonb)::text)>8192 AS oversized
            FROM resources WHERE run_id=:subject ORDER BY id LIMIT :limit
        """), {"subject": subject_id, "limit": limit + 1}).all()
    else:
        subject = db.execute(select(RunComparison.id, RunComparison.state).where(RunComparison.id == subject_id,
            RunComparison.project_id == project_id)).first()
        if subject is None:
            raise HTTPException(404, "retained comparison not found")
        if subject.state != "complete":
            raise HTTPException(409, "preview requires a complete retained comparison")
        rows = db.execute(text("""
            SELECT id, change_type,
                CASE WHEN octet_length(COALESCE(change_categories,'[]'::jsonb)::text)<=8192 THEN change_categories END,
                structural_state, access_state,
                octet_length(COALESCE(change_categories,'[]'::jsonb)::text)>8192 AS oversized
            FROM comparison_resource_changes WHERE comparison_id=:subject ORDER BY id LIMIT :limit
        """), {"subject": subject_id, "limit": limit + 1}).all()
    oversized = 0
    for row in rows[:limit]:
        if row[-1]:
            oversized += 1
            applicable = POLICY_IDS[:3] if kind == "run" else POLICY_IDS[3:]
            for key in applicable:
                counts[key]["unknown"] += 1
            continue
        candidate = run_candidate(row[1], row[2], row[3], row[4]) if kind == "run" else None
        policy_id = candidate["policy_id"] if candidate else (
            comparison_candidate(row[1], row[2], row[3], row[4]) if kind == "comparison" else None)
        if policy_id is None:
            continue
        summary = candidate["summary"] if candidate else {}
        admitted = policy_allows(configuration, policy_id, summary)
        result = counts[policy_id]
        result["matched" if admitted else "suppressed"] += 1
        if len(result["samples"]) < 5:
            result["samples"].append({"evidence_id": row[0], "result": "matched" if admitted else "suppressed"})
    # Recheck after a potentially expensive read, before exposing evidence-derived counts.
    db.expire_all()
    revalidate_auth_context(auth, db)
    require_project_role(project_id, ProjectRole.ADMIN, auth, db)
    return {"schema_version": 1, "configuration_hash": configuration_hash(configuration), "base_revision": revision,
            "subject": {"kind": kind, "id": str(subject_id)}, "policies": [{"id": key, **counts[key]} for key in POLICY_IDS],
            "coverage": {"scope": "retained_snapshot_only", "examined": min(len(rows), limit),
                         "truncated": len(rows) > limit, "omitted_at_least": int(len(rows) > limit),
                         "oversized_rows": oversized, "complete": False,
                         "limitations": ["Preview examines retained evidence only; it performs no collection or finding writes.",
                             "Missing, pruned, uncollected or incompatible evidence remains unknown; zero matches do not prove absence.",
                             "Counts apply only to the examined rows and are not project-wide totals."]}}
