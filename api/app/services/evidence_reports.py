"""Bounded, independently generated snapshots of retained evidence.

The database snapshot ends before rendering or delivery. Reports never reopen
collector artifacts and never contact a provider or a resource named in evidence.
"""

from __future__ import annotations

import html
import json
import math
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any

from fastapi import HTTPException
from sqlalchemy import String, cast, func, select, text
from sqlalchemy.orm import Session, load_only

from app.comparison_contract import (
    LEGACY_COMPARISON_ALGORITHM_WARNING,
    comparison_algorithm_is_current,
)
from app.config import get_settings
from app.db import SessionLocal
from app.deps import ROLE_ORDER, AuthContext, SessionCredentialState, validate_session_state
from app.enums import ProjectRole
from app.models import (
    ApiToken,
    AuditEvent,
    ComparisonItemChange,
    ComparisonResourceChange,
    Finding,
    FindingOccurrence,
    Project,
    ProjectMember,
    RefreshToken,
    RunComparison,
    ScanRun,
    User,
)
from app.services.audit import _is_sensitive_key
from app.services.source_coverage import bounded_json, load_run_coverage_snapshots
from app.token_scopes import SCOPE_READ_FINDINGS, SCOPE_READ_INVENTORY, SCOPE_READ_RUNS, has_required_scope

REPORT_SCHEMA_VERSION = 1
REPORT_JSON_MAX_BYTES = 4 * 1024 * 1024
REPORT_HTML_MAX_BYTES = 8 * 1024 * 1024
REPORT_INPUT_MAX_BYTES = 3 * 1024 * 1024
REPORT_PROVENANCE_RESERVED_BYTES = 512 * 1024
REPORT_PRIMARY_MAX_BYTES = 256 * 1024
REPORT_ROW_MAX_BYTES = 128 * 1024
REPORT_RESOURCE_LIMIT = 200
REPORT_ITEM_LIMIT = 1000
REPORT_OCCURRENCE_LIMIT = 100
REPORT_ACTIVITY_LIMIT = 100
REPORT_RUN_LIMIT = 100
REPORT_STATEMENT_TIMEOUT_MS = 10_000
REPORT_BUILD_MAX_SECONDS = 60
REPORT_CSP = "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src 'none'; base-uri 'none'; form-action 'none'"

FINDING_FIELDS = (
    "id", "project_id", "source_id", "policy_id", "policy_version", "title", "description",
    "severity", "status", "resource_identity_key", "resource_type", "provider", "resource_name",
    "first_seen_at", "last_seen_at", "resolved_at", "accepted_risk_expires_at", "assignee_user_id",
    "latest_run_id", "latest_comparison_id", "occurrence_count", "revision", "created_at", "updated_at", "evidence",
)
COMPARISON_FIELDS = (
    "id", "project_id", "source_id", "baseline_run_id", "current_run_id", "algorithm_version",
    "trigger", "state", "compatibility", "summary", "created_at", "started_at", "completed_at",
)
RESOURCE_FIELDS = (
    "id", "identity_key", "change_type", "provider", "resource_type", "provider_resource_id",
    "match_basis", "match_quality", "before_resource_id", "after_resource_id", "endpoint_key_before",
    "endpoint_key_after", "resource_name_before", "resource_name_after", "change_categories",
    "structural_state", "access_state", "content_state", "access_interpretation", "item_count_before",
    "item_count_after", "before_snapshot", "after_snapshot", "impact_rank",
)
ITEM_FIELDS = (
    "id", "resource_change_id", "identity_key", "change_type", "provider", "before_item_id", "after_item_id",
    "match_basis", "match_quality", "change_categories", "evidence_state", "limitations", "before_snapshot",
    "after_snapshot", "impact_rank",
)
OCCURRENCE_FIELDS = (
    "id", "run_id", "comparison_id", "policy_id", "policy_version", "evidence_state", "evidence", "observed_at",
)
ACTIVITY_FIELDS = ("id", "ts", "action", "actor_user_id", "actor_user_ref", "actor_token_id", "actor_token_ref", "metadata_json")
PUBLIC_ACTIVITY_ACTIONS = frozenset({
    "FINDING_UPDATED", "FINDING_BULK_UPDATED", "FINDING_OBSERVED", "FINDING_AUTO_REOPENED",
    "FINDING_AUTO_RESOLVED", "FINDING_ACCEPTED_RISK_EXPIRED",
})
PUBLIC_ACTIVITY_METADATA = frozenset({
    "policy_id", "policy_version", "source_id", "run_id", "comparison_id", "evidence_state", "status",
    "authoritative_state", "old_status", "new_status", "old_assignee_user_id", "new_assignee_user_id",
    "old_accepted_risk_expires_at", "new_accepted_risk_expires_at", "note", "revision", "batch_action_id", "reason",
})


@contextmanager
def report_snapshot() -> Iterator[Session]:
    """Start isolation/read-only mode before the fresh session's first read."""
    with SessionLocal() as db:
        try:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            db.execute(text(f"SET LOCAL statement_timeout = '{REPORT_STATEMENT_TIMEOUT_MS}'"))
            yield db
        finally:
            db.rollback()


def _row_bytes(model, fields: tuple[str, ...]):
    # octet_length(text) measures expanded bytes in Postgres. pg_column_size
    # alone would admit huge compressed legacy JSON before ORM decoding.
    parts = [func.coalesce(func.octet_length(cast(getattr(model, field), String)), 0) for field in fields]
    return sum(parts)


def _load_primary(db: Session, model, project_id: uuid.UUID, object_id: uuid.UUID, fields: tuple[str, ...]):
    filters = (model.id == object_id, model.project_id == project_id)
    encoded_size = db.execute(select(_row_bytes(model, fields)).where(*filters)).scalar_one_or_none()
    if encoded_size is None:
        raise HTTPException(status_code=404, detail="report subject not found")
    if int(encoded_size) > REPORT_PRIMARY_MAX_BYTES:
        raise HTTPException(status_code=413, detail={
            "code": "REPORT_PRIMARY_EVIDENCE_TOO_LARGE",
            "message": "Primary evidence exceeds the bounded report size; inspect it through the paginated evidence views.",
        })
    row = db.execute(select(model).options(load_only(*(getattr(model, field) for field in fields))).where(*filters)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=409, detail="report subject unavailable in snapshot")
    return row, int(encoded_size)


@dataclass
class ReportBudget:
    remaining: int = REPORT_INPUT_MAX_BYTES
    deadline: float = field(default_factory=lambda: time.monotonic() + REPORT_BUILD_MAX_SECONDS)

    def check(self):
        if time.monotonic() >= self.deadline:
            raise HTTPException(status_code=503, detail={"code": "REPORT_TIME_BUDGET", "message": "Report generation exceeded its bounded time budget; retry or use the evidence views."})


def _bounded_rows(db: Session, model, filters, order, fields: tuple[str, ...], limit: int, budget: ReportBudget):
    budget.check()
    available = int(db.execute(select(func.count()).select_from(model).where(*filters)).scalar_one())
    candidates = db.execute(
        select(model.id, _row_bytes(model, fields).label("encoded_bytes"))
        .where(*filters).order_by(*order).limit(limit)
    ).all()
    budget.check()
    admitted = []
    reasons = []
    unavailable = 0
    if available > limit:
        reasons.append("row_limit")
    for row_id, encoded_size in candidates:
        size = int(encoded_size)
        if size > REPORT_ROW_MAX_BYTES:
            unavailable += 1
            reasons.append("row_byte_limit")
        elif size > budget.remaining:
            reasons.append("report_byte_budget")
        else:
            admitted.append(row_id)
            budget.remaining -= size
    rows = []
    if admitted:
        rows = db.execute(
            select(model).options(load_only(*(getattr(model, field) for field in fields)))
            .where(*filters, model.id.in_(admitted)).order_by(*order)
        ).scalars().all()
    if len(rows) != len(admitted):
        raise HTTPException(status_code=409, detail="report rows unavailable in snapshot")
    manifest = {
        "available": available, "included": len(rows), "omitted": available - len(rows),
        "unavailable": unavailable, "truncated": available != len(rows), "limit": limit,
        "row_max_bytes": REPORT_ROW_MAX_BYTES, "reasons": sorted(set(reasons)),
    }
    return rows, manifest


def _record(row, fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: getattr(row, field) for field in fields}


def _public_activity(row) -> dict[str, Any]:
    token = row.actor_token_ref or row.actor_token_id
    user = row.actor_user_ref or row.actor_user_id
    metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    return {
        "id": row.id, "ts": row.ts, "action": row.action,
        "actor_kind": "api_token" if token else "user" if user else "system",
        "actor_user_id": str(user) if user and not token else None,
        "metadata": {
            key: value for key, value in metadata.items()
            if key in PUBLIC_ACTIVITY_METADATA and (value is None or isinstance(value, (str, bool, int, float)))
        },
    }


def _run_provenance(db: Session, project_id: uuid.UUID, run_ids: list[uuid.UUID], budget: ReportBudget):
    ordered_ids = list(dict.fromkeys(run_ids))
    requested = ordered_ids[:REPORT_RUN_LIMIT]
    records = []
    missing = 0
    reasons = ["row_limit"] if len(ordered_ids) > len(requested) else []
    for offset in range(0, len(requested), 10):
        budget.check()
        if budget.remaining <= 0:
            reasons.append("report_byte_budget")
            break
        chunk = requested[offset:offset + 10]
        snapshots = load_run_coverage_snapshots(db, project_id, chunk)
        hashes = {
            row.id: row for row in db.execute(select(
                ScanRun.id, ScanRun.artifact_sha256, ScanRun.artifact_size, ScanRun.artifact_content_type,
                bounded_json(ScanRun.collection_context["metadata"]["collection"]["target_scope"], 16 * 1024).label("collected_scope"),
                bounded_json(ScanRun.target_scope, 16 * 1024).label("declared_scope"),
            ).where(ScanRun.project_id == project_id, ScanRun.id.in_(chunk))).all()
        }
        for run_id in chunk:
            snapshot = snapshots.get(run_id)
            if snapshot is None:
                candidate = {"id": str(run_id), "availability": "unavailable", "reason": "Not retained or not available in this project."}
                missing += 1
            else:
                artifact = hashes.get(run_id)
                collected_scope = artifact.collected_scope if artifact else None
                declared_scope = artifact.declared_scope if artifact else None
                origin = "collection_metadata" if isinstance(collected_scope, dict) else "run_declaration" if isinstance(declared_scope, dict) else "unavailable"
                raw_scope = collected_scope if origin == "collection_metadata" else declared_scope
                scope_keys = {"hosts", "cidrs", "share_types", "disabled_share_types", "target_count", "provider", "targeted_sites", "sites", "discovery", "max_sites", "max_libraries", "max_items"}
                scope = {key: value for key, value in raw_scope.items() if key in scope_keys} if isinstance(raw_scope, dict) else {}
                limitations = list(snapshot.get("limitations") or [])
                if origin == "run_declaration":
                    limitations.append("Scope comes from the run declaration because collector scope was unavailable; it is not proof of assessed coverage.")
                candidate = {
                    **snapshot, "availability": "retained", "limitations": limitations,
                    "target_scope": scope or None, "target_scope_origin": origin,
                    "target_scope_availability": "retained" if scope else "unavailable_or_not_declared",
                    "artifact": {
                        "sha256": artifact.artifact_sha256 if artifact else None,
                        "size_bytes": artifact.artifact_size if artifact else None,
                        "content_type": artifact.artifact_content_type if artifact else None,
                    },
                }
            encoded_size = len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if encoded_size > budget.remaining:
                reasons.append("report_byte_budget")
            else:
                budget.remaining -= encoded_size
                records.append(candidate)
    if missing:
        reasons.append("run_reference_unavailable")
    return records, {
        "available": len(ordered_ids), "included": len(records), "omitted": len(ordered_ids) - len(records),
        "unavailable": missing, "truncated": len(ordered_ids) > len(records), "limit": REPORT_RUN_LIMIT,
        "reasons": sorted(set(reasons)),
    }


def _comparison_record(row) -> dict[str, Any]:
    result = _record(row, COMPARISON_FIELDS)
    current = comparison_algorithm_is_current(row.algorithm_version)
    result.update({"algorithm_current": current, "algorithm_warning": None if current else LEGACY_COMPARISON_ALGORITHM_WARNING})
    return result


def _reauthorize_report_actor(db: Session, project_id: uuid.UUID, auth: AuthContext, kind: str) -> None:
    """Recheck mutable authorization at the evidence snapshot boundary."""
    if auth.user_id is None:
        raise HTTPException(status_code=403, detail="report access denied")
    membership = db.execute(select(ProjectMember.role, User.is_active, User.is_approved, User.session_version).join(
        User, User.id == ProjectMember.user_id,
    ).where(ProjectMember.project_id == project_id, ProjectMember.user_id == auth.user_id)).one_or_none()
    if membership is None or membership.is_active is not True or membership.is_approved is not True or ROLE_ORDER.get(membership.role, 0) < ROLE_ORDER[ProjectRole.VIEWER]:
        raise HTTPException(status_code=403, detail="report access denied")
    if auth.token_id is None:
        # Read only scalar credential state inside the fresh evidence snapshot;
        # loading a User/ApiToken ORM object here can expand unbounded JSON.
        session = db.execute(select(
            RefreshToken.user_id, RefreshToken.revoked_at, RefreshToken.expires_at,
        ).where(RefreshToken.id == auth.session_id)).one_or_none() if auth.session_id is not None else None
        validate_session_state(
            auth,
            membership.session_version,
            SessionCredentialState(session.user_id, session.revoked_at, session.expires_at)
            if session is not None else None,
        )
        return
    token = db.execute(select(
        ApiToken.user_id, ApiToken.project_id, ApiToken.role, ApiToken.revoked_at, ApiToken.expires_at,
        bounded_json(ApiToken.scopes, 8192).label("scopes"),
    ).where(ApiToken.id == auth.token_id)).one_or_none()
    if token is None or token.user_id != auth.user_id or token.project_id != project_id or token.revoked_at is not None:
        raise HTTPException(status_code=403, detail="report token unavailable")
    expiry = token.expires_at
    if expiry is not None and (expiry.replace(tzinfo=UTC) if expiry.tzinfo is None else expiry) <= datetime.now(tz=UTC):
        raise HTTPException(status_code=403, detail="report token expired")
    if not ROLE_ORDER[ProjectRole.VIEWER] <= ROLE_ORDER.get(token.role, 0) <= ROLE_ORDER.get(membership.role, 0):
        raise HTTPException(status_code=403, detail="report token role unavailable")
    scopes = token.scopes
    if not isinstance(scopes, list) or len(scopes) > 64 or any(not isinstance(scope, str) or len(scope) > 128 for scope in scopes):
        raise HTTPException(status_code=403, detail="report token scopes unavailable")
    granted = {scope.strip().lower() for scope in scopes}
    if not granted and get_settings().allow_legacy_unscoped_tokens:
        return
    required = [SCOPE_READ_RUNS, SCOPE_READ_INVENTORY] + ([SCOPE_READ_FINDINGS] if kind == "finding" else [])
    if not all(has_required_scope(granted, scope) for scope in required):
        raise HTTPException(status_code=403, detail="insufficient report token scope")


def build_report(db: Session, project_id: uuid.UUID, object_id: uuid.UUID, kind: str, auth: AuthContext) -> dict[str, Any]:
    """Build within report_snapshot; every referenced object stays project-scoped."""
    _reauthorize_report_actor(db, project_id, auth, kind)
    project_name = db.execute(select(Project.name).where(Project.id == project_id)).scalar_one_or_none()
    if project_name is None:
        raise HTTPException(status_code=404, detail="project not found")
    generated = datetime.now(tz=UTC)
    budget = ReportBudget(REPORT_INPUT_MAX_BYTES - REPORT_PROVENANCE_RESERVED_BYTES)
    manifests: dict[str, dict[str, Any]] = {}
    run_ids: list[uuid.UUID] = []
    sections: dict[str, Any] = {}
    limitations = [
        "This is a bounded snapshot of retained database evidence, not a complete artifact export or a signed attestation.",
        "Collection coverage and evidence confidence remain independent of report completeness; absence does not prove no access or risk.",
        "Deleted runs and comparisons may be unavailable. Original artifact bytes and collector commands are not included.",
        "Each JSON or HTML request creates an independent snapshot. Times describe report generation or the labeled stored event, not live resource state.",
    ]
    if kind == "comparison":
        primary, size = _load_primary(db, RunComparison, project_id, object_id, COMPARISON_FIELDS)
        if primary.state != "complete":
            raise HTTPException(status_code=409, detail={"code": "COMPARISON_NOT_COMPLETE", "message": "Reports require a complete comparison."})
        if not isinstance(primary.summary, dict) or not primary.summary or not isinstance(primary.compatibility, dict) or not primary.compatibility:
            raise HTTPException(status_code=409, detail={"code": "REPORT_EVIDENCE_UNAVAILABLE", "message": "Stored comparison summary or compatibility is unavailable."})
        budget.remaining -= size
        sections["comparison"] = _comparison_record(primary)
        run_ids.extend((primary.baseline_run_id, primary.current_run_id))
        for key, model, fields, limit in (
            ("resource_changes", ComparisonResourceChange, RESOURCE_FIELDS, REPORT_RESOURCE_LIMIT),
            ("item_changes", ComparisonItemChange, ITEM_FIELDS, REPORT_ITEM_LIMIT),
        ):
            rows, manifests[key] = _bounded_rows(
                db, model, (model.comparison_id == object_id,), (model.impact_rank.desc(), model.id.desc()), fields, limit, budget,
            )
            sections[key] = [_record(row, fields) for row in rows]
        limitations.append("Change rows are ordered by stored impact then ID. Item and resource samples are bounded independently; resource_change_id remains the parent reference.")
        limitations.append("Permission fingerprints record evidence differences; they do not reconstruct ACL entries or compute effective access.")
        if not comparison_algorithm_is_current(primary.algorithm_version):
            limitations.append(LEGACY_COMPARISON_ALGORITHM_WARNING)
    elif kind == "finding":
        primary, size = _load_primary(db, Finding, project_id, object_id, FINDING_FIELDS)
        if not isinstance(primary.evidence, dict) or not primary.evidence:
            raise HTTPException(status_code=409, detail={"code": "REPORT_EVIDENCE_UNAVAILABLE", "message": "Stored finding evidence is unavailable."})
        budget.remaining -= size
        sections["finding"] = _record(primary, FINDING_FIELDS)
        sections["finding"]["lifecycle_captured_at"] = generated
        if primary.latest_run_id:
            run_ids.append(primary.latest_run_id)
        rows, manifests["occurrences"] = _bounded_rows(
            db, FindingOccurrence, (FindingOccurrence.finding_id == object_id,),
            (FindingOccurrence.observed_at.desc(), FindingOccurrence.id.desc()), OCCURRENCE_FIELDS, REPORT_OCCURRENCE_LIMIT, budget,
        )
        sections["occurrences"] = [{**_record(row, OCCURRENCE_FIELDS), "run_provenance_available": row.run_id is not None} for row in rows]
        missing_occurrence_refs = sum(row.run_id is None for row in rows)
        if missing_occurrence_refs:
            manifests["occurrences"]["unavailable_provenance"] = missing_occurrence_refs
            manifests["occurrences"]["reasons"].append("occurrence_run_reference_unavailable")
            limitations.append(f"{missing_occurrence_refs} included occurrence(s) have no retained run reference; provenance is unavailable for those observations.")
        for row in rows:
            if row.run_id:
                run_ids.append(row.run_id)
        activity, manifests["lifecycle_activity"] = _bounded_rows(
            db, AuditEvent, (AuditEvent.project_id == project_id, AuditEvent.object_type == "finding",
                            AuditEvent.object_id == str(object_id), AuditEvent.action.in_(PUBLIC_ACTIVITY_ACTIONS)),
            (AuditEvent.ts.desc(), AuditEvent.id.desc()), ACTIVITY_FIELDS, REPORT_ACTIVITY_LIMIT, budget,
        )
        sections["lifecycle_activity"] = [_public_activity(row) for row in activity]
        if primary.latest_comparison_id:
            comparison_size = db.execute(select(_row_bytes(RunComparison, COMPARISON_FIELDS)).where(
                RunComparison.id == primary.latest_comparison_id, RunComparison.project_id == project_id,
            )).scalar_one_or_none()
            if comparison_size is not None and int(comparison_size) <= REPORT_PRIMARY_MAX_BYTES and int(comparison_size) <= budget.remaining:
                comparison, size = _load_primary(db, RunComparison, project_id, primary.latest_comparison_id, COMPARISON_FIELDS)
                budget.remaining -= size
                if comparison.state == "complete":
                    sections["latest_comparison"] = _comparison_record(comparison)
                else:
                    sections["latest_comparison"] = {"id": str(comparison.id), "state": comparison.state, "availability": "not_complete"}
                    manifests["latest_comparison"] = {"available": 1, "included": 0, "omitted": 1, "unavailable": 1, "truncated": True, "reasons": ["comparison_not_complete"]}
                run_ids.extend((comparison.baseline_run_id, comparison.current_run_id))
            else:
                sections["latest_comparison"] = {"id": str(primary.latest_comparison_id), "availability": "unavailable"}
                manifests["latest_comparison"] = {"available": 1, "included": 0, "omitted": 1, "unavailable": 1, "truncated": True, "reasons": ["missing_or_oversized_reference"]}
        limitations.append("The finding lifecycle is captured at generation time and can change later. Occurrences retain stored evidence, while deleted provenance references may be null.")
    else:
        raise ValueError("unsupported report kind")
    budget.remaining += REPORT_PROVENANCE_RESERVED_BYTES
    sections["runs"], manifests["runs"] = _run_provenance(db, project_id, run_ids, budget)
    for section_name in (kind, "latest_comparison"):
        if section_name in sections and section_name not in manifests:
            manifests[section_name] = {"available": 1, "included": 1, "omitted": 0, "unavailable": 0,
                                       "truncated": False, "limit": 1, "row_max_bytes": REPORT_PRIMARY_MAX_BYTES, "reasons": []}
    report = {
        "schema_version": REPORT_SCHEMA_VERSION, "report_id": str(uuid.uuid4()), "kind": kind,
        "subject_id": str(object_id), "generated_at": generated, "project": {"id": str(project_id), "name": project_name},
        "consistency": "postgresql_repeatable_read_snapshot",
        "limits": {"json_bytes": REPORT_JSON_MAX_BYTES, "html_bytes": REPORT_HTML_MAX_BYTES,
                   "primary_evidence_bytes": REPORT_PRIMARY_MAX_BYTES, "supporting_row_bytes": REPORT_ROW_MAX_BYTES,
                   "resource_changes": REPORT_RESOURCE_LIMIT, "item_changes": REPORT_ITEM_LIMIT,
                   "occurrences": REPORT_OCCURRENCE_LIMIT, "lifecycle_activity": REPORT_ACTIVITY_LIMIT, "runs": REPORT_RUN_LIMIT},
        "sections": sections, "section_manifest": manifests, "limitations": limitations,
        "review_path": f"/projects/{project_id}/comparisons/{object_id}" if kind == "comparison" else f"/projects/{project_id}/findings?finding={object_id}",
    }
    return finalize_report(report)


def _clean(value: Any, changes: dict[str, int], depth: int = 0) -> Any:
    if depth > 16:
        changes["truncated_values"] += 1
        return "[omitted: report nesting limit]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        changes["truncated_values"] += 1
        return None
    if isinstance(value, Enum):
        return _clean(value.value, changes, depth)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str):
        if len(value) <= 16_384:
            return value
        changes["truncated_values"] += 1
        return value[:16_384] + "…[truncated by report text limit]"
    if isinstance(value, dict):
        result = {}
        for index, (key, child) in enumerate(value.items()):
            if index >= 1000:
                changes["truncated_values"] += 1
                result["_report_omission"] = "Additional fields omitted by report field limit"
                break
            key = str(key)
            fingerprint = "".join(character for character in key.casefold() if character.isalnum())
            if _is_sensitive_key(key) or fingerprint in {"artifactkey", "artifactpath", "artifactstoragepath", "command", "arguments", "argv", "ip", "useragent", "collectorcommand"}:
                changes["redacted_fields"] += 1
                continue
            if len(key) > 128:
                changes["truncated_values"] += 1
                continue
            result[key] = _clean(child, changes, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        # Report sections already have their own exact row caps. Nested
        # evidence arrays get a separate visible transformation marker.
        result = [_clean(child, changes, depth + 1) for child in value[:1000]]
        if len(value) > 1000:
            changes["truncated_values"] += 1
            result.append({"_report_omitted_items": len(value) - 1000})
        return result
    changes["truncated_values"] += 1
    return "[omitted: unsupported evidence value]"


def finalize_report(report: dict[str, Any]) -> dict[str, Any]:
    changes = {"redacted_fields": 0, "truncated_values": 0}
    cleaned = _clean(report, changes)
    cleaned["transformations"] = changes
    manifests = cleaned.get("section_manifest", {})
    cleaned["truncated"] = bool(changes["truncated_values"] or changes["redacted_fields"] or any(
        section.get("truncated") or section.get("unavailable") or section.get("unavailable_provenance") for section in manifests.values()
    ))
    cleaned["report_completeness"] = "partial" if cleaned["truncated"] else "complete_within_report_scope"
    serialize_json(cleaned)
    return cleaned


def serialize_json(report: dict[str, Any]) -> bytes:
    payload = json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > REPORT_JSON_MAX_BYTES:
        raise HTTPException(status_code=413, detail={"code": "REPORT_BYTE_LIMIT", "message": "Report exceeds the bounded response size. Use the paginated evidence views."})
    return payload


def render_html(report: dict[str, Any]) -> bytes:
    """Self-contained printable document; imported text is never markup/URLs."""
    def escape(value):
        return html.escape(str(value), quote=True)
    title = f"Share Sentinel {report['kind']} evidence report"
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        f'<meta http-equiv="Content-Security-Policy" content="{escape(REPORT_CSP)}">',
        f"<title>{escape(title)}</title>",
        '<style>body{font:14px system-ui,sans-serif;color:#172033;max-width:1100px;margin:2rem auto;padding:0 1rem}h1,h2,h3{line-height:1.2}header{border-bottom:2px solid #172033}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f8;padding:1rem;font-size:11px}article{break-inside:avoid-page;border-top:1px solid #ccd2dc;padding-top:.5rem}.notice{border:2px solid #8c5b00;padding:1rem}dt{font-weight:600}dd{margin:0 0 .5rem}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd2dc;padding:.4rem;text-align:left}@media print{body{margin:0;max-width:none;font-size:10pt}pre{font-size:8pt}h2{break-after:avoid}thead{display:table-header-group}}</style></head><body>',
        f"<header><h1>{escape(title)}</h1><p>Project: {escape(report['project']['name'])}</p>",
        f"<p>Generated: {escape(report['generated_at'])}<br>Report ID: {escape(report['report_id'])}<br>Schema: {escape(report['schema_version'])}</p></header>",
        f'<p class="notice">Report completeness: <strong>{escape(report["report_completeness"])}</strong>. Review section omissions and collection limitations before interpreting absence.</p>',
    ]
    primary = report["sections"][report["kind"]]
    parts.append("<h2>Assessment summary</h2><dl>")
    if report["kind"] == "finding":
        evidence = primary.get("evidence") if isinstance(primary.get("evidence"), dict) else {}
        facts = {
            "Finding": primary.get("title"), "Severity": primary.get("severity"),
            "Analyst status at generation": primary.get("status"), "Evidence confidence": evidence.get("state", "unknown"),
            "Policy and version": f"{primary.get('policy_id')} / {primary.get('policy_version')}",
            "Resource": primary.get("resource_name"), "First observed": primary.get("first_seen_at"),
            "Last observed": primary.get("last_seen_at"), "Recorded occurrences": primary.get("occurrence_count"),
            "Lifecycle revision": primary.get("revision"), "Accepted-risk expiry": primary.get("accepted_risk_expires_at"),
        }
    else:
        runs = {row["id"]: row for row in report["sections"].get("runs", [])}
        summary = primary.get("summary") if isinstance(primary.get("summary"), dict) else {}
        facts = {
            "Baseline run": runs.get(primary.get("baseline_run_id"), {}).get("name") or primary.get("baseline_run_id"),
            "Current run": runs.get(primary.get("current_run_id"), {}).get("name") or primary.get("current_run_id"),
            "Algorithm": primary.get("algorithm_version"), "Algorithm current": primary.get("algorithm_current"),
            "Comparison completed": primary.get("completed_at"),
            **{label: summary.get(key) for label, key in (
                ("Resources appeared", "appeared"), ("Resources disappeared", "disappeared"),
                ("Resources changed", "changed"), ("Indeterminate resources", "indeterminate"),
            )},
        }
    for label, value in facts.items():
        parts.append(f"<dt>{escape(label)}</dt><dd>{escape('Not recorded' if value is None else value)}</dd>")
    parts.append("</dl>")
    if report["kind"] == "comparison":
        compatibility = primary.get("compatibility") if isinstance(primary.get("compatibility"), dict) else {}
        current_algorithm = primary.get("algorithm_current") is True
        if not current_algorithm:
            parts.append(f'<p class="notice">{escape(primary.get("algorithm_warning") or LEGACY_COMPARISON_ALGORITHM_WARNING)}</p>')
        parts.append("<h3>Stored comparison interpretation</h3><table><thead><tr><th>Evidence dimension</th><th>Interpretation supported</th></tr></thead><tbody>")
        for label, key in (("Structure", "structural_interpretable"), ("Content", "content_interpretable"),
                           ("Capability observations", "capability_interpretable"), ("Direct permissions", "direct_permissions_interpretable")):
            value = compatibility.get(key)
            interpreted = ("Yes, within recorded scope" if value is True else "No" if value is False else "Unknown") if current_algorithm else "Historical flag only; not authoritative"
            parts.append(f"<tr><td>{escape(label)}</td><td>{escape(interpreted)}</td></tr>")
        parts.append("</tbody></table><p>Permission evidence is independent of effective access. Read the compatibility reasons and row limitations in the evidence below.</p>")
    parts.extend(("<h2>Scope and limitations</h2><ul>", *(f"<li>{escape(item)}</li>" for item in report["limitations"]),
                  "</ul><h2>Included evidence</h2><table><thead><tr><th>Section</th><th>Available</th><th>Included</th><th>Omitted / unavailable</th></tr></thead><tbody>"))
    for name, manifest in report["section_manifest"].items():
        parts.append(f"<tr><td>{escape(name)}</td><td>{escape(manifest.get('available'))}</td><td>{escape(manifest.get('included'))}</td><td>{escape(manifest.get('omitted', 0))} / {escape(manifest.get('unavailable', 0))}</td></tr>")
    parts.append("</tbody></table>")
    for name, section in report["sections"].items():
        parts.append(f"<section><h2>{escape(name.replace('_', ' ').title())}</h2>")
        rows = section if isinstance(section, list) else [section]
        if not rows:
            parts.append("<p>No rows included. See section coverage above.</p>")
        for row in rows:
            parts.append(f"<article><pre>{escape(json.dumps(row, ensure_ascii=False, indent=2, allow_nan=False))}</pre></article>")
        parts.append("</section>")
    parts.append(f"<h2>Report limits and transformations</h2><pre>{escape(json.dumps({'limits': report['limits'], 'section_manifest': report['section_manifest'], 'transformations': report['transformations']}, ensure_ascii=False, indent=2))}</pre>")
    parts.append(f"<p>Review retained evidence in Share Sentinel: <code>{escape(report['review_path'])}</code></p></body></html>")
    payload = "".join(parts).encode("utf-8")
    if len(payload) > REPORT_HTML_MAX_BYTES:
        raise HTTPException(status_code=413, detail={"code": "REPORT_HTML_BYTE_LIMIT", "message": "Printable report exceeds the response limit; request JSON or use the evidence views."})
    return payload
