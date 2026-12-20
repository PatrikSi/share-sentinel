import asyncio
import csv
import io
import json
import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from enum import Enum

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import String, and_, case, cast, delete, func, not_, or_, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app.config import get_settings
from app.csv_utils import spreadsheet_safe_csv_value
from app.db import SessionLocal, escape_like, get_db
from app.deps import (
    AuthContext,
    get_auth_context,
    lock_project_mutation_actor,
    request_meta,
    require_project_role,
    require_session_user,
    require_token_scopes,
    revalidate_auth_context,
    serialize_actor_mutation,
)
from app.enums import ProjectRole, RunStatus
from app.locking import advisory_xact_lock
from app.models import ApiToken, Endpoint, Item, Project, Resource, SavedInvestigation, ScanRun, User
from app.pagination import KeysetColumn, apply_keyset_pagination, paginate_rows, parse_int_cursor_value
from app.rate_limit import RateLimiter
from app.redis_client import create_redis_client
from app.safe_logging import log_safe_exception
from app.schemas import (
    MAX_SAVED_INVESTIGATION_DEFINITION_BYTES,
    SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
    SavedInvestigationIn,
    SavedInvestigationOut,
    SavedInvestigationUpdateIn,
    saved_investigation_definition_encoded_bytes,
    validate_saved_investigation_definition,
)
from app.services.access_evidence import build_access_evidence_summary
from app.services.admission import AdmissionBackendUnavailable, LeaseAdmission
from app.services.audit import write_audit_event
from app.services.inventory_query import InventoryQueryClause, parse_inventory_query
from app.services.inventory_search import legacy_item_search_predicate, paginated_item_search
from app.share_types import share_type_from_resource_type
from app.token_scopes import SCOPE_READ_INVENTORY

router = APIRouter(prefix="/projects/{project_id}/inventory", tags=["inventory"])
INVENTORY_ITEM_CURSOR = (KeysetColumn("id", Item.id, direction="desc", parser=parse_int_cursor_value),)
INVENTORY_RESOURCE_CURSOR = (KeysetColumn("id", Resource.id, direction="desc", parser=parse_int_cursor_value),)
INVENTORY_ENDPOINT_CURSOR = (KeysetColumn("id", Endpoint.id, direction="desc", parser=parse_int_cursor_value),)
MAX_INVENTORY_RUN_IDS = 100
MAX_FILTER_CHARS = 512
MAX_PATH_FILTER_CHARS = 4096
MAX_QUERY_DSL_CHARS = 4096
MAX_RUN_IDS_FILTER_CHARS = 4096
INVENTORY_EXPORT_BATCH_SIZE = 100
INVENTORY_EXPORT_CHUNK_BYTES = 256 * 1024
INVENTORY_AGGREGATE_SCHEMA_VERSION = 1
INVENTORY_AGGREGATE_EXTENSION_LIMIT = 2_048
INVENTORY_AGGREGATE_MAX_JSON_BYTES = 2 * 1024 * 1024
INVENTORY_AGGREGATE_MAX_COUNT = 9_223_372_036_854_775_807
INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS = 25
INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS = 100_000
INVENTORY_AGGREGATE_SCOPE_MAX_RUNS = 1_000
INVENTORY_AGGREGATE_SCOPE_MAX_BYTES = 32 * 1024 * 1024
SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES = 16 * 1024
logger = logging.getLogger("share_sentinel.inventory")
rate_limiter = RateLimiter()

INVENTORY_EXPORT_COLUMNS: dict[str, tuple[str, ...]] = {
    "items": (
        "id",
        "run_id",
        "run_name",
        "endpoint_key",
        "hostname",
        "ip",
        "endpoint_metadata",
        "resource_name",
        "provider",
        "share_type",
        "resource_type",
        "access_level",
        "access_capabilities",
        "access_evidence_summary",
        "path",
        "name",
        "item_type",
        "is_dir",
        "size_bytes",
        "allocation_size_bytes",
        "mtime",
        "created_at",
        "accessed_at",
        "changed_at",
        "file_attributes",
        "web_url",
        "mime_type",
        "provider_item_id",
        "provider_parent_id",
        "deleted",
        "exposure",
        "metadata",
        "exposure_evidence",
    ),
    "resources": (
        "id",
        "run_id",
        "run_name",
        "endpoint_key",
        "hostname",
        "endpoint_metadata",
        "name",
        "remark",
        "provider",
        "share_type",
        "resource_type",
        "access_level",
        "access_capabilities",
        "access_evidence_summary",
        "provider_resource_id",
        "web_url",
        "exposure",
        "metadata",
        "exposure_evidence",
        "item_count",
    ),
    "endpoints": (
        "id",
        "run_id",
        "run_name",
        "endpoint_key",
        "ip",
        "hostname",
        "domain",
        "smb_signing",
        "provider",
        "metadata",
        "resource_count",
        "item_count",
    ),
}


class _InventoryExportAdmission(LeaseAdmission):
    pass


_settings = get_settings()
inventory_export_admission = _InventoryExportAdmission(
    _settings.api_inventory_export_max_concurrent,
    redis_client=create_redis_client(),
    namespace="admission:inventory-export:leases",
    lease_seconds=_settings.api_inventory_export_lease_seconds,
)


def _saved_investigation_out(model: SavedInvestigation) -> SavedInvestigationOut:
    return SavedInvestigationOut(
        id=model.id,
        project_id=model.project_id,
        created_by_user_id=model.created_by_user_id,
        name=model.name,
        description=model.description,
        target_tab=model.target_tab,
        query_text=model.query_text,
        definition=model.definition_json or {},
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def _saved_investigation_definition_admission(row: object) -> dict:
    definition = getattr(row, "definition", None)
    definition_schema_version = getattr(row, "definition_schema_version", None)
    definition_encoded_bytes = getattr(row, "definition_size_bytes", None)
    legacy_safe_candidate = getattr(row, "legacy_safe_candidate", False) is True
    trusted = (
        definition_schema_version == SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION
        and isinstance(definition_encoded_bytes, int)
        and 0 <= definition_encoded_bytes <= MAX_SAVED_INVESTIGATION_DEFINITION_BYTES
    )
    definition_available = definition is not None
    unavailable_reason = None
    trust_state = "trusted" if trusted else "legacy_safe" if legacy_safe_candidate else "quarantined"
    actual_encoded_bytes = None
    if definition_available:
        try:
            definition = validate_saved_investigation_definition(definition)
            actual_encoded_bytes = saved_investigation_definition_encoded_bytes(definition)
            if trusted and actual_encoded_bytes != definition_encoded_bytes:
                raise ValueError("trusted definition size metadata does not match")
            if not trusted and not legacy_safe_candidate:
                raise ValueError("definition was not admitted by a trusted or safe legacy path")
        except (TypeError, ValueError, RecursionError):
            definition = None
            definition_available = False
            unavailable_reason = (
                "trusted_definition_invalid" if trusted else "legacy_definition_invalid"
            )
            trust_state = "quarantined"
            actual_encoded_bytes = None
    else:
        trust_state = "quarantined"
        if definition_schema_version is None or definition_encoded_bytes is None:
            unavailable_reason = "legacy_definition_quarantined"
        elif definition_schema_version != SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION:
            unavailable_reason = "definition_schema_unsupported"
        elif not isinstance(definition_encoded_bytes, int) or not (
            0 <= definition_encoded_bytes <= MAX_SAVED_INVESTIGATION_DEFINITION_BYTES
        ):
            unavailable_reason = "legacy_definition_too_large"
        else:
            unavailable_reason = "trusted_definition_invalid"
    return {
        "definition": definition,
        "definition_available": definition_available,
        "definition_unavailable_reason": unavailable_reason,
        "definition_trust_state": trust_state,
        "definition_encoded_bytes": actual_encoded_bytes,
    }


def _saved_investigation_list_out(row: object) -> dict:
    definition_admission = _saved_investigation_definition_admission(row)
    return {
        "id": getattr(row, "id"),
        "project_id": getattr(row, "project_id"),
        "created_by_user_id": getattr(row, "created_by_user_id"),
        "name": getattr(row, "name"),
        "description": getattr(row, "description"),
        "target_tab": getattr(row, "target_tab"),
        "query_text": getattr(row, "query_text"),
        **{
            key: value
            for key, value in definition_admission.items()
            if key != "definition_encoded_bytes"
        },
        "created_at": getattr(row, "created_at"),
        "updated_at": getattr(row, "updated_at"),
    }


def _saved_investigation_definition_expressions():
    trusted = and_(
        SavedInvestigation.definition_schema_version
        == SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
        SavedInvestigation.definition_size_bytes >= 0,
        SavedInvestigation.definition_size_bytes
        <= MAX_SAVED_INVESTIGATION_DEFINITION_BYTES,
    )
    legacy_safe = and_(
        SavedInvestigation.definition_schema_version.is_(None),
        SavedInvestigation.definition_size_bytes.is_(None),
        func.pg_column_compression(SavedInvestigation.definition_json).is_(None),
        func.pg_column_size(SavedInvestigation.definition_json)
        <= SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES,
    )
    admitted_definition = case(
        (or_(trusted, legacy_safe), SavedInvestigation.definition_json),
        else_=None,
    ).label("definition")
    return trusted, legacy_safe, admitted_definition


def _parse_run_ids(raw: str | None) -> list[uuid.UUID]:
    if not raw:
        return []

    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if len(parts) > MAX_INVENTORY_RUN_IDS:
        raise HTTPException(
            status_code=400,
            detail=f"too many run_ids; maximum is {MAX_INVENTORY_RUN_IDS}",
        )

    values: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for token in parts:
        try:
            parsed = uuid.UUID(token)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid run_id: {token}") from exc
        if parsed not in seen:
            seen.add(parsed)
            values.append(parsed)
    return values


def _base_project_filters(project_id: uuid.UUID):
    return (
        ScanRun.project_id == project_id,
        ScanRun.status.in_([RunStatus.COMPLETE, RunStatus.INGESTING]),
    )


def _validated_inventory_aggregate(summary: object) -> dict | None:
    if not isinstance(summary, dict):
        return None
    aggregate = summary.get("_inventory_aggregate")
    if not isinstance(aggregate, dict):
        return None
    expected_fields = {
        "schema_version",
        "state",
        "semantics",
        "generated_at",
        "items",
        "files",
        "directories",
        "file_types",
        "extensions",
        "extensions_materialized",
        "extensions_truncated",
        "extension_limit",
    }
    if set(aggregate) != expected_fields:
        return None
    try:
        encoded_size = len(json.dumps(aggregate, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return None
    if encoded_size > INVENTORY_AGGREGATE_MAX_JSON_BYTES:
        return None
    if aggregate.get("schema_version") != INVENTORY_AGGREGATE_SCHEMA_VERSION:
        return None
    if aggregate.get("state") != "complete" or aggregate.get("semantics") != "active_normalized_items_v1":
        return None
    generated_at = aggregate.get("generated_at")
    if not isinstance(generated_at, str) or not generated_at or len(generated_at) > 64:
        return None

    counts: dict[str, int] = {}
    for field in ("items", "files", "directories", "file_types", "extensions_materialized"):
        value = aggregate.get(field)
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            or value > INVENTORY_AGGREGATE_MAX_COUNT
        ):
            return None
        counts[field] = value
    if counts["items"] != counts["files"] + counts["directories"]:
        return None
    if counts["file_types"] > counts["files"]:
        return None

    truncated = aggregate.get("extensions_truncated")
    if not isinstance(truncated, bool):
        return None
    extension_limit = aggregate.get("extension_limit")
    if (
        isinstance(extension_limit, bool)
        or not isinstance(extension_limit, int)
        or extension_limit < 1
        or extension_limit > INVENTORY_AGGREGATE_EXTENSION_LIMIT
    ):
        return None
    raw_extensions = aggregate.get("extensions")
    if not isinstance(raw_extensions, list) or len(raw_extensions) > extension_limit:
        return None

    extensions: list[dict[str, int | str]] = []
    seen: set[str] = set()
    for raw in raw_extensions:
        if not isinstance(raw, dict):
            return None
        ext = raw.get("ext")
        count = raw.get("count")
        if not isinstance(ext, str) or not ext or len(ext) > 255 or ext in seen:
            return None
        if (
            isinstance(count, bool)
            or not isinstance(count, int)
            or count <= 0
            or count > INVENTORY_AGGREGATE_MAX_COUNT
        ):
            return None
        seen.add(ext)
        extensions.append({"ext": ext, "count": count})
    if counts["extensions_materialized"] != len(extensions):
        return None
    if counts["file_types"] < len(extensions):
        return None
    if sum(int(extension["count"]) for extension in extensions) > counts["files"]:
        return None
    if not truncated and counts["file_types"] != len(extensions):
        return None
    return {
        **counts,
        "extensions": extensions,
        "extensions_truncated": truncated,
    }


def _inventory_scope_admission(
    db: Session,
    project_id: uuid.UUID,
    run_id_list: list[uuid.UUID],
) -> dict:
    stmt = select(
        func.count(ScanRun.id).label("run_count"),
        func.count(ScanRun.id).filter(ScanRun.status == RunStatus.INGESTING).label("ingesting_count"),
        func.coalesce(func.sum(func.pg_column_size(ScanRun.summary)), 0).label("summary_bytes"),
    ).where(*_base_project_filters(project_id))
    if run_id_list:
        stmt = stmt.where(ScanRun.id.in_(run_id_list))
    row = db.execute(stmt).one()
    run_count = int(row.run_count or 0)
    summary_bytes = int(row.summary_bytes or 0)
    reasons: list[str] = []
    if run_count > INVENTORY_AGGREGATE_SCOPE_MAX_RUNS:
        reasons.append("aggregate_scope_run_limit_exceeded")
    if summary_bytes > INVENTORY_AGGREGATE_SCOPE_MAX_BYTES:
        reasons.append("aggregate_scope_byte_limit_exceeded")
    return {
        "admitted": not reasons,
        "run_count": run_count,
        "ingesting_count": int(row.ingesting_count or 0),
        "summary_bytes": summary_bytes,
        "max_runs": INVENTORY_AGGREGATE_SCOPE_MAX_RUNS,
        "max_bytes": INVENTORY_AGGREGATE_SCOPE_MAX_BYTES,
        "reasons": reasons,
    }


def _inventory_aggregate_scope(run_rows: list[object], *, admission: dict | None = None) -> dict:
    aggregates: list[dict] = []
    fallback_run_ids: list[uuid.UUID] = []
    missing_complete = 0
    ingesting = 0
    estimated_fallback_items = 0
    estimate_known = True

    for row in run_rows:
        run_id, raw_status, summary = row[0], row[1], row[2]
        status_value = raw_status.value if isinstance(raw_status, RunStatus) else str(raw_status)
        aggregate = _validated_inventory_aggregate(summary)
        if status_value == RunStatus.COMPLETE.value and aggregate is not None:
            aggregates.append(aggregate)
            continue

        fallback_run_ids.append(run_id)
        if status_value == RunStatus.INGESTING.value:
            ingesting += 1
        else:
            missing_complete += 1
        estimate = summary.get("items") if isinstance(summary, dict) else None
        if isinstance(estimate, bool) or not isinstance(estimate, int) or estimate < 0:
            estimate_known = False
        else:
            estimated_fallback_items += estimate

    fallback_allowed = (
        estimate_known
        and len(fallback_run_ids) <= INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS
        and estimated_fallback_items <= INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS
    )
    reasons: list[str] = []
    if ingesting:
        reasons.append("runs_ingesting")
    if missing_complete:
        reasons.append("legacy_or_invalid_aggregate")
    if fallback_run_ids and not fallback_allowed:
        reasons.append("bounded_fallback_exceeded")
    truncated_extensions = sum(1 for aggregate in aggregates if aggregate["extensions_truncated"])
    if truncated_extensions:
        reasons.append("extension_materialization_truncated")
    return {
        "aggregates": aggregates,
        "fallback_run_ids": fallback_run_ids,
        "fallback_allowed": fallback_allowed,
        "missing_complete": missing_complete,
        "ingesting": ingesting,
        "estimated_fallback_items": estimated_fallback_items if estimate_known else None,
        "truncated_extensions": truncated_extensions,
        "reasons": reasons,
        "admission": admission
        or {
            "admitted": True,
            "run_count": len(run_rows),
            "ingesting_count": ingesting,
            "summary_bytes": None,
            "max_runs": INVENTORY_AGGREGATE_SCOPE_MAX_RUNS,
            "max_bytes": INVENTORY_AGGREGATE_SCOPE_MAX_BYTES,
            "reasons": [],
        },
    }


def _unavailable_inventory_aggregate_scope(admission: dict) -> dict:
    return {
        "aggregates": [],
        "fallback_run_ids": [],
        "fallback_allowed": False,
        "missing_complete": 0,
        "ingesting": admission["ingesting_count"],
        "estimated_fallback_items": None,
        "truncated_extensions": 0,
        "reasons": list(admission["reasons"]),
        "admission": admission,
    }


def _inventory_coverage(scope: dict, *, counts_available: bool, extensions_complete: bool) -> dict:
    if not counts_available:
        state = "unavailable"
    elif scope["ingesting"]:
        state = "partial"
    elif scope["missing_complete"]:
        state = "degraded"
    else:
        state = "complete"
    admission = scope["admission"]
    recovery_hint = None
    if not admission["admitted"]:
        recovery_hint = (
            "Select at most the supported number of runs, narrow the run scope, "
            "or apply the documented run-retention policy."
        )
    return {
        "state": state,
        "aggregate_schema_version": INVENTORY_AGGREGATE_SCHEMA_VERSION,
        "aggregate_runs": len(scope["aggregates"]),
        "fallback_runs": len(scope["fallback_run_ids"]) if scope["fallback_allowed"] else 0,
        "missing_aggregate_runs": scope["missing_complete"],
        "ingesting_runs": scope["ingesting"],
        "counts_available": counts_available,
        "extensions_complete": extensions_complete,
        "extension_truncated_runs": scope["truncated_extensions"],
        "estimated_fallback_items": scope["estimated_fallback_items"],
        "fallback_max_runs": INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS,
        "fallback_max_items": INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS,
        "reason_codes": scope["reasons"],
        "scope_admitted": admission["admitted"],
        "scope_runs": admission["run_count"],
        "uninspected_runs": 0 if admission["admitted"] else admission["run_count"],
        "scope_summary_bytes": admission["summary_bytes"],
        "scope_max_runs": admission["max_runs"],
        "scope_max_summary_bytes": admission["max_bytes"],
        "recovery_hint": recovery_hint,
    }


def _extension_counts_from_aggregates(aggregates: list[dict]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for aggregate in aggregates:
        for row in aggregate["extensions"]:
            counts[str(row["ext"])] += int(row["count"])
    return counts


def _fallback_cardinality_within_bound(db: Session, run_ids: list[uuid.UUID]) -> bool:
    if not run_ids:
        return True
    bounded_ids = (
        select(Item.id)
        .where(Item.run_id.in_(run_ids), Item.deleted.is_(False))
        .limit(INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS + 1)
        .subquery()
    )
    observed = int(db.execute(select(func.count()).select_from(bounded_ids)).scalar_one() or 0)
    return observed <= INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS


def _bounded_fallback_items(run_ids: list[uuid.UUID], *, name: str):
    return (
        select(Item.name.label("name"), Item.is_dir.label("is_dir"))
        .where(Item.run_id.in_(run_ids), Item.deleted.is_(False))
        .limit(INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS + 1)
        .cte(name)
    )


def _disable_unsafe_fallback(scope: dict) -> None:
    scope["fallback_allowed"] = False
    if "bounded_fallback_exceeded" not in scope["reasons"]:
        scope["reasons"].append("bounded_fallback_exceeded")


def _provider_from_resource_type_expression():
    resource_type = func.lower(cast(Resource.resource_type, String))
    return case(
        (resource_type == "smb_share", "smb"),
        (resource_type == "nfs_share", "nfs"),
        (resource_type == "sharepoint_library", "sharepoint"),
        else_=None,
    )


def _resource_provider_expression(*, include_endpoint: bool = True):
    candidates = [Resource.provider]
    if include_endpoint:
        candidates.append(Endpoint.provider)
    candidates.append(_provider_from_resource_type_expression())
    return func.coalesce(*candidates)


def _item_provider_expression():
    return func.coalesce(
        Item.provider,
        Resource.provider,
        Endpoint.provider,
        _provider_from_resource_type_expression(),
    )


def _resource_provider_equals_expression(value: str, *, include_endpoint: bool = True):
    inferred = _provider_from_resource_type_expression()
    branches = [Resource.provider == value]
    if include_endpoint:
        branches.extend(
            (
                and_(Resource.provider.is_(None), Endpoint.provider == value),
                and_(
                    Resource.provider.is_(None),
                    Endpoint.provider.is_(None),
                    inferred == value,
                ),
            )
        )
    else:
        branches.append(and_(Resource.provider.is_(None), inferred == value))
    return or_(*branches)


def _item_provider_equals_expression(value: str):
    inferred = _provider_from_resource_type_expression()
    return or_(
        Item.provider == value,
        and_(Item.provider.is_(None), Resource.provider == value),
        and_(
            Item.provider.is_(None),
            Resource.provider.is_(None),
            Endpoint.provider == value,
        ),
        and_(
            Item.provider.is_(None),
            Resource.provider.is_(None),
            Endpoint.provider.is_(None),
            inferred == value,
        ),
    )


def _audit_read(
    db: Session,
    request: Request,
    auth: AuthContext,
    project_id: uuid.UUID,
    action: str,
    metadata: dict,
) -> None:
    write_audit_event(
        db,
        action=action,
        object_type="project_inventory",
        object_id=str(project_id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=project_id,
        metadata={**request_meta(request), **metadata},
    )


ACCESS_LEVEL_ALIASES = {
    "unknown": "unknown",
    "no_access": "no_access",
    "none": "no_access",
    "denied": "no_access",
    "list_only": "list_only",
    "list": "list_only",
    "browse": "list_only",
    "readable": "readable",
    "read": "readable",
    "read_only": "readable",
    "read_write": "readable",
    "read-write": "readable",
}


def _escape_like(value: str) -> str:
    return escape_like(value)


def _normalize_access_query_value(value: str) -> str:
    token = value.strip().lower().replace(" ", "_")
    return ACCESS_LEVEL_ALIASES.get(token, token)


def _normalize_ext_query_value(value: str) -> str:
    token = value.strip().lower()
    if token and not token.startswith("."):
        token = f".{token}"
    return token


def _string_match_expression(column, operator: str, value: str):
    normalized_column = func.coalesce(cast(column, String), "")
    if operator == "equals":
        return func.lower(normalized_column) == value.lower()

    escaped = _escape_like(value)
    if operator == "startswith":
        return normalized_column.ilike(f"{escaped}%", escape="\\")
    return normalized_column.ilike(f"%{escaped}%", escape="\\")


def _multi_column_string_match(columns: tuple, operator: str, value: str):
    expressions = [_string_match_expression(column, operator, value) for column in columns]
    return or_(*expressions)


def _ext_match_expression(column, operator: str, value: str):
    normalized = _normalize_ext_query_value(value)
    return _string_match_expression(column, operator, normalized)


def _access_match_expression(column, operator: str, value: str):
    normalized = _normalize_access_query_value(value)
    return _string_match_expression(column, operator, normalized)


def _item_type_match_expression(operator: str, value: str):
    normalized_value = value.strip().lower().replace(" ", "_")
    normalized_value = {
        "dir": "directory",
        "folder": "directory",
        "directories": "directory",
        "folders": "directory",
        "files": "file",
    }.get(normalized_value, normalized_value)
    item_type = case((Item.is_dir.is_(True), "directory"), else_="file")
    return _string_match_expression(item_type, operator, normalized_value)


def _file_archive_status_match_expression(operator: str, value: str):
    normalized_value = value.strip().lower().replace("-", "_").replace(" ", "_")
    normalized_value = {
        "archived": "fully_archived",
        "active": "not_archived",
        "notarchived": "not_archived",
    }.get(normalized_value, normalized_value)
    return _string_match_expression(
        Item.provider_metadata["file_archive_status"].astext,
        operator,
        normalized_value,
    )


def _apply_inventory_query_groups(stmt, groups: list[list[InventoryQueryClause]], clause_builder):
    if not groups:
        return stmt

    group_expressions = []
    for group in groups:
        clause_expressions = [clause_builder(clause) for clause in group]
        if not clause_expressions:
            continue
        group_expressions.append(and_(*clause_expressions) if len(clause_expressions) > 1 else clause_expressions[0])

    if not group_expressions:
        return stmt
    if len(group_expressions) == 1:
        return stmt.where(group_expressions[0])
    return stmt.where(or_(*group_expressions))


def _item_inventory_clause_expression(clause: InventoryQueryClause):
    ext_expr = func.lower(func.substring(Item.name, r"\.[^.]+$"))
    if clause.field == "search":
        expression = _multi_column_string_match(
            (
                Item.name,
                Item.path,
                Item.provider_item_id,
                Item.provider_parent_id,
                Item.web_url,
                Resource.name,
                Resource.provider_resource_id,
                Resource.web_url,
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.ip,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
            ),
            clause.operator,
            clause.value,
        )
    elif clause.field == "endpoint":
        expression = _multi_column_string_match(
            (
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.ip,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
                Endpoint.provider_metadata["web_url"].astext,
            ),
            clause.operator,
            clause.value,
        )
    elif clause.field == "share":
        expression = _string_match_expression(Resource.name, clause.operator, clause.value)
    elif clause.field == "path":
        expression = _string_match_expression(Item.path, clause.operator, clause.value)
    elif clause.field == "ext":
        expression = _ext_match_expression(ext_expr, clause.operator, clause.value)
    elif clause.field == "access":
        expression = _access_match_expression(Resource.access_level, clause.operator, clause.value)
    elif clause.field == "provider":
        expression = (
            _item_provider_equals_expression(clause.value.strip().lower())
            if clause.operator == "equals"
            else _string_match_expression(
                _item_provider_expression(),
                clause.operator,
                clause.value,
            )
        )
    elif clause.field == "resource_type":
        expression = _string_match_expression(Resource.resource_type, clause.operator, clause.value)
    elif clause.field == "item_type":
        expression = _item_type_match_expression(clause.operator, clause.value)
    elif clause.field == "file_archive_status":
        expression = _file_archive_status_match_expression(clause.operator, clause.value)
    elif clause.field == "exposure":
        expression = _string_match_expression(Item.exposure, clause.operator, clause.value)
    else:
        expression = _string_match_expression(
            ScanRun.collection_context["source"].astext,
            clause.operator,
            clause.value,
        )
    return not_(expression) if clause.negated else expression


def _resource_inventory_clause_expression(clause: InventoryQueryClause):
    ext_expr = func.lower(func.substring(Item.name, r"\.[^.]+$"))
    if clause.field == "search":
        expression = _multi_column_string_match(
            (
                Resource.name,
                Resource.remark,
                Resource.provider_resource_id,
                Resource.web_url,
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
            ),
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "endpoint":
        expression = _multi_column_string_match(
            (
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
                Endpoint.provider_metadata["web_url"].astext,
            ),
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "share":
        expression = _string_match_expression(Resource.name, clause.operator, clause.value)
        return not_(expression) if clause.negated else expression

    if clause.field == "access":
        expression = _access_match_expression(Resource.access_level, clause.operator, clause.value)
        return not_(expression) if clause.negated else expression

    if clause.field == "provider":
        expression = (
            _resource_provider_equals_expression(clause.value.strip().lower())
            if clause.operator == "equals"
            else _string_match_expression(
                _resource_provider_expression(),
                clause.operator,
                clause.value,
            )
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "resource_type":
        expression = _string_match_expression(Resource.resource_type, clause.operator, clause.value)
        return not_(expression) if clause.negated else expression

    if clause.field == "exposure":
        expression = _string_match_expression(Resource.exposure, clause.operator, clause.value)
        return not_(expression) if clause.negated else expression

    if clause.field == "source":
        expression = _string_match_expression(
            ScanRun.collection_context["source"].astext,
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    item_subquery = (
        select(1)
        .select_from(Item)
        .where(
            Item.run_id == Resource.run_id,
            Item.resource_id == Resource.id,
            Item.deleted.is_(False),
        )
        .correlate(Resource)
    )
    if clause.field == "path":
        item_subquery = item_subquery.where(_string_match_expression(Item.path, clause.operator, clause.value))
    elif clause.field == "item_type":
        item_subquery = item_subquery.where(_item_type_match_expression(clause.operator, clause.value))
    elif clause.field == "file_archive_status":
        item_subquery = item_subquery.where(_file_archive_status_match_expression(clause.operator, clause.value))
    else:
        item_subquery = item_subquery.where(_ext_match_expression(ext_expr, clause.operator, clause.value))

    expression = item_subquery.exists()
    return not_(expression) if clause.negated else expression


def _endpoint_inventory_clause_expression(clause: InventoryQueryClause):
    ext_expr = func.lower(func.substring(Item.name, r"\.[^.]+$"))
    if clause.field == "search":
        expression = _multi_column_string_match(
            (
                Endpoint.endpoint_key,
                Endpoint.ip,
                Endpoint.hostname,
                Endpoint.domain,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
                Endpoint.provider_metadata["web_url"].astext,
            ),
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "endpoint":
        expression = _multi_column_string_match(
            (
                Endpoint.endpoint_key,
                Endpoint.ip,
                Endpoint.hostname,
                Endpoint.provider_metadata["display_name"].astext,
                Endpoint.provider_metadata["site_name"].astext,
                Endpoint.provider_metadata["web_url"].astext,
            ),
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "share":
        expression = (
            select(1)
            .select_from(Resource)
            .where(
                Resource.run_id == Endpoint.run_id,
                Resource.endpoint_id == Endpoint.id,
                _string_match_expression(Resource.name, clause.operator, clause.value),
            )
            .correlate(Endpoint)
            .exists()
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "access":
        expression = (
            select(1)
            .select_from(Resource)
            .where(
                Resource.run_id == Endpoint.run_id,
                Resource.endpoint_id == Endpoint.id,
                _access_match_expression(Resource.access_level, clause.operator, clause.value),
            )
            .correlate(Endpoint)
            .exists()
        )
        return not_(expression) if clause.negated else expression

    if clause.field == "provider":
        child_match = (
            select(1)
            .select_from(Resource)
            .where(
                Resource.run_id == Endpoint.run_id,
                Resource.endpoint_id == Endpoint.id,
                (
                    _resource_provider_equals_expression(
                        clause.value.strip().lower(),
                        include_endpoint=False,
                    )
                    if clause.operator == "equals"
                    else _string_match_expression(
                        _resource_provider_expression(include_endpoint=False),
                        clause.operator,
                        clause.value,
                    )
                ),
            )
            .correlate(Endpoint)
            .exists()
        )
        direct_match = (
            Endpoint.provider == clause.value.strip().lower()
            if clause.operator == "equals"
            else _string_match_expression(Endpoint.provider, clause.operator, clause.value)
        )
        expression = or_(direct_match, child_match)
        return not_(expression) if clause.negated else expression

    if clause.field == "source":
        expression = _string_match_expression(
            ScanRun.collection_context["source"].astext,
            clause.operator,
            clause.value,
        )
        return not_(expression) if clause.negated else expression

    if clause.field in {"resource_type", "exposure"}:
        column = Resource.resource_type if clause.field == "resource_type" else Resource.exposure
        expression = (
            select(1)
            .select_from(Resource)
            .where(
                Resource.run_id == Endpoint.run_id,
                Resource.endpoint_id == Endpoint.id,
                _string_match_expression(column, clause.operator, clause.value),
            )
            .correlate(Endpoint)
            .exists()
        )
        return not_(expression) if clause.negated else expression

    item_subquery = (
        select(1)
        .select_from(Resource)
        .join(Item, (Item.resource_id == Resource.id) & (Item.run_id == Resource.run_id))
        .where(Resource.run_id == Endpoint.run_id, Resource.endpoint_id == Endpoint.id)
        .where(Item.deleted.is_(False))
        .correlate(Endpoint)
    )
    if clause.field == "path":
        item_subquery = item_subquery.where(_string_match_expression(Item.path, clause.operator, clause.value))
    elif clause.field == "item_type":
        item_subquery = item_subquery.where(_item_type_match_expression(clause.operator, clause.value))
    elif clause.field == "file_archive_status":
        item_subquery = item_subquery.where(_file_archive_status_match_expression(clause.operator, clause.value))
    else:
        item_subquery = item_subquery.where(_ext_match_expression(ext_expr, clause.operator, clause.value))

    expression = item_subquery.exists()
    return not_(expression) if clause.negated else expression


def _inventory_export_statement(
    project_id: uuid.UUID,
    tab: str,
    run_ids: list[uuid.UUID],
    query_groups: list[list[InventoryQueryClause]],
    *,
    include_deleted: bool,
):
    if tab == "items":
        stmt = (
            select(
                Item.id,
                Item.run_id,
                ScanRun.name.label("run_name"),
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.ip,
                Endpoint.provider_metadata.label("endpoint_metadata"),
                Resource.name.label("resource_name"),
                Resource.access_level,
                Resource.access_capabilities,
                Item.permission_summary.label("access_evidence_summary"),
                Resource.resource_type,
                Item.path,
                Item.name,
                Item.is_dir,
                Item.size_bytes,
                Item.allocation_size_bytes,
                Item.mtime,
                Item.created_at,
                Item.accessed_at,
                Item.changed_at,
                Item.file_attributes,
                _item_provider_expression().label("provider"),
                Item.provider_item_id,
                Item.provider_parent_id,
                Item.web_url,
                Item.mime_type,
                Item.deleted,
                Item.provider_metadata,
                Item.exposure,
                Item.exposure_evidence,
            )
            .select_from(Item)
            .join(Resource, (Resource.id == Item.resource_id) & (Resource.run_id == Item.run_id))
            .join(Endpoint, (Endpoint.id == Resource.endpoint_id) & (Endpoint.run_id == Resource.run_id))
            .join(ScanRun, ScanRun.id == Item.run_id)
            .where(*_base_project_filters(project_id))
        )
        if run_ids:
            stmt = stmt.where(Item.run_id.in_(run_ids))
        if not include_deleted:
            stmt = stmt.where(Item.deleted.is_(False))
        stmt = _apply_inventory_query_groups(stmt, query_groups, _item_inventory_clause_expression)
        return stmt.order_by(Item.id.desc())

    if tab == "resources":
        item_count = (
            select(func.count(Item.id))
            .where(
                Item.run_id == Resource.run_id,
                Item.resource_id == Resource.id,
                Item.deleted.is_(False),
            )
            .correlate(Resource)
            .scalar_subquery()
        )
        stmt = (
            select(
                Resource.id,
                Resource.run_id,
                ScanRun.name.label("run_name"),
                Endpoint.endpoint_key,
                Endpoint.hostname,
                Endpoint.provider_metadata.label("endpoint_metadata"),
                Resource.name,
                Resource.remark,
                Resource.access_level,
                Resource.access_capabilities,
                Resource.permission_summary.label("access_evidence_summary"),
                Resource.resource_type,
                _resource_provider_expression().label("provider"),
                Resource.provider_resource_id,
                Resource.web_url,
                Resource.provider_metadata,
                Resource.exposure,
                Resource.exposure_evidence,
                item_count.label("item_count"),
            )
            .select_from(Resource)
            .join(Endpoint, (Endpoint.id == Resource.endpoint_id) & (Endpoint.run_id == Resource.run_id))
            .join(ScanRun, ScanRun.id == Resource.run_id)
            .where(*_base_project_filters(project_id))
        )
        if run_ids:
            stmt = stmt.where(Resource.run_id.in_(run_ids))
        stmt = _apply_inventory_query_groups(stmt, query_groups, _resource_inventory_clause_expression)
        return stmt.order_by(Resource.id.desc())

    resource_count = (
        select(func.count(Resource.id))
        .where(Resource.run_id == Endpoint.run_id, Resource.endpoint_id == Endpoint.id)
        .correlate(Endpoint)
        .scalar_subquery()
    )
    item_count = (
        select(func.count(Item.id))
        .select_from(Resource)
        .join(Item, (Item.resource_id == Resource.id) & (Item.run_id == Resource.run_id))
        .where(
            Resource.run_id == Endpoint.run_id,
            Resource.endpoint_id == Endpoint.id,
            Item.deleted.is_(False),
        )
        .correlate(Endpoint)
        .scalar_subquery()
    )
    child_provider = _resource_provider_expression(include_endpoint=False)
    inferred_provider = (
        select(
            case(
                (func.count(func.distinct(child_provider)) == 1, func.min(child_provider)),
                else_=None,
            )
        )
        .where(Resource.run_id == Endpoint.run_id, Resource.endpoint_id == Endpoint.id)
        .correlate(Endpoint)
        .scalar_subquery()
    )
    stmt = (
        select(
            Endpoint.id,
            Endpoint.run_id,
            ScanRun.name.label("run_name"),
            Endpoint.endpoint_key,
            Endpoint.ip,
            Endpoint.hostname,
            Endpoint.domain,
            Endpoint.smb_signing,
            func.coalesce(Endpoint.provider, inferred_provider).label("provider"),
            Endpoint.provider_metadata,
            resource_count.label("resource_count"),
            item_count.label("item_count"),
        )
        .select_from(Endpoint)
        .join(ScanRun, ScanRun.id == Endpoint.run_id)
        .where(*_base_project_filters(project_id))
    )
    if run_ids:
        stmt = stmt.where(Endpoint.run_id.in_(run_ids))
    stmt = _apply_inventory_query_groups(stmt, query_groups, _endpoint_inventory_clause_expression)
    return stmt.order_by(Endpoint.id.desc())


def _enum_value(value):
    return value.value if isinstance(value, Enum) else value


def _inventory_export_record(tab: str, row) -> dict[str, object]:
    if tab == "items":
        resource_type = _enum_value(row.resource_type)
        return {
            "id": row.id,
            "run_id": row.run_id,
            "run_name": row.run_name,
            "endpoint_key": row.endpoint_key,
            "hostname": row.hostname,
            "ip": row.ip,
            "endpoint_metadata": getattr(row, "endpoint_metadata", None) or {},
            "resource_name": row.resource_name,
            "provider": getattr(row, "provider", None) or share_type_from_resource_type(resource_type),
            "share_type": share_type_from_resource_type(resource_type),
            "resource_type": resource_type,
            "access_level": _enum_value(row.access_level),
            "access_capabilities": row.access_capabilities or {},
            "access_evidence_summary": build_access_evidence_summary(
                getattr(row, "access_evidence_summary", None),
                row.access_level,
                row.access_capabilities,
                getattr(row, "exposure", None),
            ),
            "path": row.path,
            "name": row.name,
            "item_type": "directory" if row.is_dir else "file",
            "is_dir": bool(row.is_dir),
            "size_bytes": row.size_bytes,
            "allocation_size_bytes": row.allocation_size_bytes,
            "mtime": row.mtime,
            "created_at": row.created_at,
            "accessed_at": row.accessed_at,
            "changed_at": row.changed_at,
            "file_attributes": row.file_attributes or [],
            "web_url": getattr(row, "web_url", None),
            "mime_type": getattr(row, "mime_type", None),
            "provider_item_id": getattr(row, "provider_item_id", None),
            "provider_parent_id": getattr(row, "provider_parent_id", None),
            "deleted": bool(getattr(row, "deleted", False)),
            "exposure": getattr(row, "exposure", None),
            "metadata": getattr(row, "provider_metadata", None) or {},
            "exposure_evidence": getattr(row, "exposure_evidence", None) or {},
        }

    if tab == "resources":
        resource_type = _enum_value(row.resource_type)
        return {
            "id": row.id,
            "run_id": row.run_id,
            "run_name": row.run_name,
            "endpoint_key": row.endpoint_key,
            "hostname": row.hostname,
            "endpoint_metadata": getattr(row, "endpoint_metadata", None) or {},
            "name": row.name,
            "remark": row.remark,
            "provider": getattr(row, "provider", None) or share_type_from_resource_type(resource_type),
            "share_type": share_type_from_resource_type(resource_type),
            "resource_type": resource_type,
            "access_level": _enum_value(row.access_level),
            "access_capabilities": row.access_capabilities or {},
            "access_evidence_summary": build_access_evidence_summary(
                getattr(row, "access_evidence_summary", None),
                row.access_level,
                row.access_capabilities,
                getattr(row, "exposure", None),
            ),
            "provider_resource_id": getattr(row, "provider_resource_id", None),
            "web_url": getattr(row, "web_url", None),
            "exposure": getattr(row, "exposure", None),
            "metadata": getattr(row, "provider_metadata", None) or {},
            "exposure_evidence": getattr(row, "exposure_evidence", None) or {},
            "item_count": int(row.item_count or 0),
        }

    return {
        "id": row.id,
        "run_id": row.run_id,
        "run_name": row.run_name,
        "endpoint_key": row.endpoint_key,
        "ip": row.ip,
        "hostname": row.hostname,
        "domain": row.domain,
        "smb_signing": row.smb_signing,
        "provider": getattr(row, "provider", None),
        "metadata": getattr(row, "provider_metadata", None) or {},
        "resource_count": int(row.resource_count or 0),
        "item_count": int(row.item_count or 0),
    }


def _csv_record_bytes(values: tuple | list) -> bytes:
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\r\n").writerow(values)
    return output.getvalue().encode("utf-8")


def _inventory_csv_chunks(
    tab: str,
    rows: list,
    *,
    include_header: bool = False,
    max_chunk_bytes: int = INVENTORY_EXPORT_CHUNK_BYTES,
) -> Iterator[bytes]:
    if max_chunk_bytes <= 0:
        raise ValueError("max_chunk_bytes must be greater than zero")

    columns = INVENTORY_EXPORT_COLUMNS[tab]
    records: Iterator[bytes]

    def encoded_records() -> Iterator[bytes]:
        if include_header:
            yield _csv_record_bytes(columns)
        for row in rows:
            record = _inventory_export_record(tab, row)
            yield _csv_record_bytes([spreadsheet_safe_csv_value(record.get(column)) for column in columns])

    records = encoded_records()
    buffer = bytearray()
    for encoded_record in records:
        offset = 0
        while offset < len(encoded_record):
            capacity = max_chunk_bytes - len(buffer)
            take = min(capacity, len(encoded_record) - offset)
            buffer.extend(encoded_record[offset : offset + take])
            offset += take
            if len(buffer) == max_chunk_bytes:
                yield bytes(buffer)
                buffer.clear()
    if buffer:
        yield bytes(buffer)


def _inventory_export_id_column(tab: str):
    if tab == "items":
        return Item.id
    if tab == "resources":
        return Resource.id
    return Endpoint.id


def _inventory_export_batch(
    db: Session,
    project_id: uuid.UUID,
    tab: str,
    run_ids: list[uuid.UUID],
    query_groups: list[list[InventoryQueryClause]],
    *,
    include_deleted: bool,
    high_watermark: int | None,
    after_id: int | None,
    batch_size: int | None = None,
) -> list:
    effective_batch_size = batch_size or INVENTORY_EXPORT_BATCH_SIZE
    stmt = _inventory_export_statement(
        project_id,
        tab,
        run_ids,
        query_groups,
        include_deleted=include_deleted,
    )
    id_column = _inventory_export_id_column(tab)
    if high_watermark is not None:
        stmt = stmt.where(id_column <= high_watermark)
    if after_id is not None:
        stmt = stmt.where(id_column < after_id)
    return db.execute(stmt.limit(effective_batch_size)).all()


def _rollback_and_close_export_session(db: Session, *, context: str) -> None:
    try:
        db.rollback()
    except Exception as exc:
        log_safe_exception(logger, "inventory_export_session_rollback_failed", exc)
    finally:
        try:
            db.close()
        except Exception as exc:
            log_safe_exception(logger, "inventory_export_session_close_failed", exc)


def _load_inventory_export_batch_in_new_session(
    project_id: uuid.UUID,
    tab: str,
    run_ids: list[uuid.UUID],
    query_groups: list[list[InventoryQueryClause]],
    *,
    include_deleted: bool,
    high_watermark: int,
    after_id: int,
    auth: AuthContext,
) -> list:
    batch_db = SessionLocal()
    try:
        current_auth = revalidate_auth_context(auth, batch_db)
        require_token_scopes(SCOPE_READ_INVENTORY)(current_auth)
        require_project_role(project_id, ProjectRole.VIEWER, current_auth, batch_db)
        return _inventory_export_batch(
            batch_db,
            project_id,
            tab,
            run_ids,
            query_groups,
            include_deleted=include_deleted,
            high_watermark=high_watermark,
            after_id=after_id,
        )
    finally:
        _rollback_and_close_export_session(batch_db, context="batch")


def _record_inventory_export_terminal_audit(
    *,
    action: str,
    project_id: uuid.UUID,
    auth: AuthContext,
    audit_attribution: dict | None = None,
    request_metadata: dict,
    metadata: dict,
) -> None:
    audit_db = SessionLocal()
    try:
        durable_attribution = audit_attribution or {
            "actor_user_ref": auth.user_id,
            "actor_token_ref": auth.token_id,
            "project_ref": project_id,
        }
        write_audit_event(
            audit_db,
            action=action,
            object_type="project_inventory",
            object_id=str(project_id),
            **durable_attribution,
            metadata={**request_metadata, **metadata},
        )
        audit_db.commit()
    except Exception as audit_error:
        try:
            audit_db.rollback()
        except Exception as rollback_error:
            log_safe_exception(logger, "inventory_export_audit_rollback_failed", rollback_error)
        log_safe_exception(logger, "inventory_export_terminal_audit_failed", audit_error)
    finally:
        try:
            audit_db.close()
        except Exception as exc:
            log_safe_exception(logger, "inventory_export_audit_close_failed", exc)


def _check_inventory_export_rate_limit(request: Request, auth: AuthContext) -> None:
    settings = get_settings()
    actor_key = str(auth.token_id or auth.user_id or "anonymous")
    rate_limiter.check(
        request,
        "inventory_export",
        limit=settings.api_inventory_export_rate_limit,
        window_seconds=settings.api_inventory_export_rate_window_seconds,
        actor_key=f"inventory-export:{actor_key}",
    )


def _record_first_batch_failure_audit_best_effort(
    db: Session,
    request: Request,
    auth: AuthContext,
    project_id: uuid.UUID,
    *,
    metadata: dict,
) -> None:
    try:
        db.rollback()
    except Exception as exc:
        log_safe_exception(logger, "inventory_export_first_batch_rollback_failed", exc)
    try:
        _audit_read(
            db,
            request,
            auth,
            project_id,
            action="PROJECT_INVENTORY_CSV_EXPORT_FAILED",
            metadata=metadata,
        )
        db.commit()
    except Exception as audit_error:
        try:
            db.rollback()
        except Exception as rollback_error:
            log_safe_exception(logger, "inventory_export_first_batch_audit_rollback_failed", rollback_error)
        log_safe_exception(logger, "inventory_export_first_batch_audit_failed", audit_error)


def _inventory_csv_stream(
    *,
    project_id: uuid.UUID,
    tab: str,
    run_ids: list[uuid.UUID],
    query_groups: list[list[InventoryQueryClause]],
    include_deleted: bool,
    high_watermark: int,
    first_batch: list,
    export_id: str,
    auth: AuthContext,
    audit_attribution: dict | None = None,
    request_metadata: dict,
    scope_metadata: dict,
    lease_lost_event: threading.Event | None = None,
) -> Iterator[bytes]:
    started = time.monotonic()
    row_count = 0
    batch_count = 0
    outcome = "cancelled"
    failure_type: str | None = None
    batch = first_batch

    def ensure_lease() -> None:
        if lease_lost_event is not None and lease_lost_event.is_set():
            raise _InventoryExportLeaseLost(
                "The distributed inventory export lease was lost; terminate this export."
            )

    def checked_chunks(chunks: Iterator[bytes]) -> Iterator[bytes]:
        for chunk in chunks:
            ensure_lease()
            yield chunk
            # A generator resumes here after the response has sent the prior
            # chunk. Checking again makes renewal loss observable even when
            # that was the final CSV chunk.
            ensure_lease()

    try:
        ensure_lease()
        if batch:
            row_count += len(batch)
            batch_count += 1
        yield from checked_chunks(_inventory_csv_chunks(tab, batch, include_header=True))

        while len(batch) == INVENTORY_EXPORT_BATCH_SIZE:
            ensure_lease()
            last_id = int(batch[-1].id)
            batch = _load_inventory_export_batch_in_new_session(
                project_id,
                tab,
                run_ids,
                query_groups,
                include_deleted=include_deleted,
                high_watermark=high_watermark,
                after_id=last_id,
                auth=auth,
            )
            ensure_lease()
            if not batch:
                break
            row_count += len(batch)
            batch_count += 1
            yield from checked_chunks(_inventory_csv_chunks(tab, batch))
        ensure_lease()
        outcome = "completed"
    except (GeneratorExit, asyncio.CancelledError):
        outcome = "cancelled"
        raise
    except BaseException as exc:
        outcome = "failed"
        failure_type = type(exc).__name__
        raise
    finally:
        terminal_metadata = {
            **scope_metadata,
            "export_id": export_id,
            "result_count": row_count,
            "batch_count": batch_count,
            "duration_ms": max(0, int((time.monotonic() - started) * 1_000)),
        }
        if failure_type:
            terminal_metadata["failure_type"] = failure_type
        if failure_type == _InventoryExportLeaseLost.__name__:
            terminal_metadata["failure_code"] = "INVENTORY_EXPORT_LEASE_LOST"
        _record_inventory_export_terminal_audit(
            action=f"PROJECT_INVENTORY_CSV_EXPORT_{outcome.upper()}",
            project_id=project_id,
            auth=auth,
            audit_attribution=audit_attribution,
            request_metadata=request_metadata,
            metadata=terminal_metadata,
        )


def _next_inventory_csv_chunk(stream: Iterator[bytes]) -> tuple[bool, bytes | None]:
    try:
        return True, next(stream)
    except StopIteration:
        return False, None


class _InventoryExportLeaseLost(RuntimeError):
    """The export can no longer prove ownership of its distributed capacity slot."""


async def _close_inventory_csv_stream(stream: Iterator[bytes]) -> None:
    close = getattr(stream, "close", None)
    if not callable(close):
        return
    close_task = asyncio.create_task(run_in_threadpool(close))
    pending_cancellation: asyncio.CancelledError | None = None
    while not close_task.done():
        try:
            await asyncio.shield(close_task)
        except asyncio.CancelledError as exc:
            pending_cancellation = pending_cancellation or exc
            continue
        except Exception as exc:
            log_safe_exception(logger, "inventory_export_stream_close_failed", exc)
            break
    if close_task.done() and not close_task.cancelled():
        try:
            close_task.result()
        except Exception as exc:
            log_safe_exception(logger, "inventory_export_stream_close_failed", exc)
    if pending_cancellation is not None:
        raise pending_cancellation


class _InventoryCSVStreamingResponse(StreamingResponse):
    def __init__(
        self,
        stream: Iterator[bytes],
        *,
        initial_chunk: bytes,
        release_slot,
        media_type: str,
        headers: dict[str, str],
        renew_slot=None,
        renew_interval_seconds: int = 60,
        lease_lost_event: threading.Event | None = None,
        export_id: str | None = None,
    ) -> None:
        self._sync_stream = stream
        self._initial_chunk = initial_chunk
        self._release_slot = release_slot
        self._renew_slot = renew_slot
        self._renew_interval_seconds = max(1, renew_interval_seconds)
        self._lease_lost_event = lease_lost_event or threading.Event()
        self._export_id = export_id
        self._cleanup_task: asyncio.Task | None = None
        super().__init__(self._stream_chunks(), media_type=media_type, headers=headers)

    async def _cleanup_once(self) -> None:
        try:
            await _close_inventory_csv_stream(self._sync_stream)
        finally:
            try:
                self._release_slot()
            except Exception as exc:
                log_safe_exception(logger, "inventory_export_admission_release_failed", exc)

    async def _finish(self) -> None:
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_once())

        pending_cancellation: asyncio.CancelledError | None = None
        while not self._cleanup_task.done():
            try:
                await asyncio.shield(self._cleanup_task)
            except asyncio.CancelledError as exc:
                pending_cancellation = pending_cancellation or exc
                continue
            except Exception as exc:
                log_safe_exception(logger, "inventory_export_cleanup_failed", exc)
                break
        if self._cleanup_task.done() and not self._cleanup_task.cancelled():
            try:
                self._cleanup_task.result()
            except Exception as exc:
                log_safe_exception(logger, "inventory_export_cleanup_failed", exc)
        if pending_cancellation is not None:
            raise pending_cancellation

    async def _stream_chunks(self):
        try:
            await self._terminate_if_lease_lost()
            yield self._initial_chunk
            while True:
                has_chunk, chunk = await run_in_threadpool(
                    _next_inventory_csv_chunk,
                    self._sync_stream,
                )
                if not has_chunk:
                    break
                await self._terminate_if_lease_lost()
                if chunk:
                    yield chunk
        finally:
            await self._finish()

    async def _terminate_if_lease_lost(self) -> None:
        if not self._lease_lost_event.is_set():
            return
        # Advance the shared, lease-aware generator so it records a FAILED
        # terminal audit instead of looking like an ordinary client cancel.
        # This is only called between generator advances, never concurrently.
        await run_in_threadpool(_next_inventory_csv_chunk, self._sync_stream)
        raise _InventoryExportLeaseLost(
            "The distributed inventory export lease was lost; the CSV response is incomplete."
        )

    async def _renew_lease_once(self) -> bool:
        try:
            renewed = await run_in_threadpool(self._renew_slot)
        except Exception as exc:
            self._lease_lost_event.set()
            log_safe_exception(logger, "inventory_export_admission_renewal_failed", exc)
            return False
        if not renewed:
            self._lease_lost_event.set()
            logger.error(
                "inventory_export_admission_lease_lost export_id=%s; terminating_stream=true",
                self._export_id,
            )
            return False
        return True

    async def _renew_lease(self) -> None:
        while self._cleanup_task is None:
            await asyncio.sleep(self._renew_interval_seconds)
            if self._cleanup_task is not None:
                return
            if not await self._renew_lease_once():
                return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        renewal_task = asyncio.create_task(self._renew_lease()) if self._renew_slot is not None else None
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Starlette can observe a disconnect before it ever starts iterating
            # the body (or while sending response.start). The response owns the
            # cleanup as well as the iterator so that case cannot leak a slot.
            try:
                await self._finish()
            finally:
                if renewal_task is not None:
                    renewal_task.cancel()
                    await asyncio.gather(renewal_task, return_exceptions=True)


@router.get("/investigations", response_model=dict)
def list_saved_investigations(
    project_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    settings = get_settings()
    _trusted_definition, legacy_safe_definition, admitted_definition = (
        _saved_investigation_definition_expressions()
    )
    investigations = db.execute(
        select(
            SavedInvestigation.id,
            SavedInvestigation.project_id,
            SavedInvestigation.created_by_user_id,
            SavedInvestigation.name,
            SavedInvestigation.description,
            SavedInvestigation.target_tab,
            SavedInvestigation.query_text,
            admitted_definition,
            legacy_safe_definition.label("legacy_safe_candidate"),
            SavedInvestigation.definition_schema_version,
            SavedInvestigation.definition_size_bytes,
            SavedInvestigation.created_at,
            SavedInvestigation.updated_at,
        )
        .where(SavedInvestigation.project_id == project_id)
        .order_by(
            SavedInvestigation.updated_at.desc(),
            SavedInvestigation.created_at.desc(),
            SavedInvestigation.id.desc(),
        )
        .limit(settings.api_saved_investigations_max_per_project + 1)
    ).all()
    truncated = len(investigations) > settings.api_saved_investigations_max_per_project
    investigations = investigations[: settings.api_saved_investigations_max_per_project]
    response_items = [_saved_investigation_list_out(row) for row in investigations]
    unavailable_definitions = sum(
        1 for item in response_items if not item["definition_available"]
    )

    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVESTIGATIONS_LISTED",
        metadata={
            "result_count": len(investigations),
            "truncated": truncated,
            "unavailable_definitions": unavailable_definitions,
        },
    )
    db.commit()
    return {
        "items": response_items,
        "truncated": truncated,
        "max_items": settings.api_saved_investigations_max_per_project,
        "unavailable_definitions": unavailable_definitions,
    }


@router.post("/investigations", response_model=SavedInvestigationOut, dependencies=[Depends(serialize_actor_mutation)])
def create_saved_investigation(
    project_id: uuid.UUID,
    payload: SavedInvestigationIn,
    request: Request,
    db: Session = Depends(get_db),
    _user: User = Depends(require_session_user),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    _ = _user
    require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
    settings = get_settings()
    advisory_xact_lock(db, "share-sentinel", f"saved-investigations:{project_id}")
    existing_count = int(
        db.execute(
            select(func.count(SavedInvestigation.id)).where(SavedInvestigation.project_id == project_id)
        ).scalar_one()
        or 0
    )
    if existing_count >= settings.api_saved_investigations_max_per_project:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "SAVED_INVESTIGATION_LIMIT_REACHED",
                "message": (
                    "This project has reached its saved-investigation limit. "
                    "Delete an existing saved investigation before creating another."
                ),
                "limit": settings.api_saved_investigations_max_per_project,
            },
        )
    investigation = SavedInvestigation(
        project_id=project_id,
        created_by_user_id=auth.user_id,
        name=payload.name,
        description=payload.description,
        target_tab=payload.target_tab,
        query_text=payload.query_text,
        definition_json=payload.definition,
        definition_schema_version=SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
        definition_size_bytes=saved_investigation_definition_encoded_bytes(payload.definition),
    )
    db.add(investigation)
    db.flush()

    auth = lock_project_mutation_actor(auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY)
    write_audit_event(
        db,
        action="PROJECT_INVESTIGATION_CREATED",
        object_type="project_inventory",
        object_id=str(investigation.id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=project_id,
        metadata={**request_meta(request), "name": investigation.name, "target_tab": investigation.target_tab},
    )
    db.commit()
    db.refresh(investigation)
    return _saved_investigation_out(investigation)


@router.patch("/investigations/{investigation_id}", response_model=SavedInvestigationOut, dependencies=[Depends(serialize_actor_mutation)])
def update_saved_investigation(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    payload: SavedInvestigationUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    _user: User = Depends(require_session_user),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    _ = _user
    require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
    _trusted_definition, legacy_safe_definition, admitted_definition = (
        _saved_investigation_definition_expressions()
    )
    investigation_metadata = db.execute(
        select(
            SavedInvestigation.id,
            SavedInvestigation.definition_schema_version,
            SavedInvestigation.definition_size_bytes,
            admitted_definition,
            legacy_safe_definition.label("legacy_safe_candidate"),
            SavedInvestigation.updated_at,
        )
        .where(
            SavedInvestigation.id == investigation_id,
            SavedInvestigation.project_id == project_id,
        )
        .with_for_update()
    ).one_or_none()
    if investigation_metadata is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    if investigation_metadata.updated_at != payload.expected_updated_at:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "SAVED_INVESTIGATION_STALE",
                "message": (
                    "This saved view changed after it was loaded. Reload the shared-view list, "
                    "review the current definition, and retry your preserved draft."
                ),
                "current_updated_at": investigation_metadata.updated_at.isoformat(),
            },
        )

    definition_replacement = payload.definition is not None
    existing_definition_admission = _saved_investigation_definition_admission(
        investigation_metadata
    )
    if not existing_definition_admission["definition_available"] and not definition_replacement:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "SAVED_INVESTIGATION_DEFINITION_REPLACEMENT_REQUIRED",
                "message": (
                    "This legacy saved view has no trusted bounded definition. "
                    "Replace its definition in the same update or delete the view."
                ),
            },
        )

    update_values: dict[str, object] = {}
    if payload.name is not None:
        update_values["name"] = payload.name
    if "description" in payload.model_fields_set:
        update_values["description"] = payload.description
    if payload.target_tab is not None:
        update_values["target_tab"] = payload.target_tab
    if payload.query_text is not None:
        update_values["query_text"] = payload.query_text
    if definition_replacement:
        update_values["definition_json"] = payload.definition
        update_values["definition_schema_version"] = (
            SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION
        )
        update_values["definition_size_bytes"] = (
            saved_investigation_definition_encoded_bytes(payload.definition)
        )
    elif existing_definition_admission["definition_trust_state"] == "legacy_safe":
        update_values["definition_schema_version"] = (
            SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION
        )
        update_values["definition_size_bytes"] = existing_definition_admission[
            "definition_encoded_bytes"
        ]

    response_columns = (
        SavedInvestigation.id,
        SavedInvestigation.project_id,
        SavedInvestigation.created_by_user_id,
        SavedInvestigation.name,
        SavedInvestigation.description,
        SavedInvestigation.target_tab,
        SavedInvestigation.query_text,
        SavedInvestigation.definition_json.label("definition"),
        SavedInvestigation.definition_schema_version,
        SavedInvestigation.definition_size_bytes,
        SavedInvestigation.created_at,
        SavedInvestigation.updated_at,
    )
    if update_values:
        investigation = db.execute(
            update(SavedInvestigation)
            .where(
                SavedInvestigation.id == investigation_id,
                SavedInvestigation.project_id == project_id,
            )
            .values(**update_values)
            .returning(*response_columns)
        ).one()
    else:
        investigation = db.execute(
            select(*response_columns).where(
                SavedInvestigation.id == investigation_id,
                SavedInvestigation.project_id == project_id,
            )
        ).one()
    response_payload = _saved_investigation_list_out(investigation)
    auth = lock_project_mutation_actor(auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY)
    write_audit_event(
        db,
        action="PROJECT_INVESTIGATION_UPDATED",
        object_type="project_inventory",
        object_id=str(investigation_id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=project_id,
        metadata={
            **request_meta(request),
            "name": investigation.name,
            "target_tab": investigation.target_tab,
            "definition_replaced": definition_replacement,
        },
    )
    db.commit()
    return response_payload


@router.delete("/investigations/{investigation_id}", dependencies=[Depends(serialize_actor_mutation)])
def delete_saved_investigation(
    project_id: uuid.UUID,
    investigation_id: uuid.UUID,
    request: Request,
    expected_updated_at: datetime = Query(...),
    db: Session = Depends(get_db),
    _user: User = Depends(require_session_user),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    _ = _user
    require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
    if expected_updated_at.tzinfo is None or expected_updated_at.utcoffset() is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="expected_updated_at must include a timezone",
        )
    investigation_metadata = db.execute(
        select(SavedInvestigation.id, SavedInvestigation.updated_at)
        .where(
            SavedInvestigation.id == investigation_id,
            SavedInvestigation.project_id == project_id,
        )
        .with_for_update()
    ).one_or_none()
    if investigation_metadata is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    if investigation_metadata.updated_at != expected_updated_at:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "SAVED_INVESTIGATION_STALE",
                "message": (
                    "This saved view changed after it was loaded. Reload the shared-view list "
                    "before deleting it."
                ),
                "current_updated_at": investigation_metadata.updated_at.isoformat(),
            },
        )
    deleted_id = db.execute(
        delete(SavedInvestigation)
        .where(
            SavedInvestigation.id == investigation_id,
            SavedInvestigation.project_id == project_id,
        )
        .returning(SavedInvestigation.id)
    ).scalar_one_or_none()
    if deleted_id is None:
        raise HTTPException(status_code=404, detail="investigation not found")

    auth = lock_project_mutation_actor(auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY)
    write_audit_event(
        db,
        action="PROJECT_INVESTIGATION_DELETED",
        object_type="project_inventory",
        object_id=str(investigation_id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=project_id,
        metadata=request_meta(request),
    )
    db.commit()
    return {"ok": True}


@router.get("/stats")
def inventory_stats(
    project_id: uuid.UUID,
    request: Request,
    run_ids: str | None = Query(
        default=None, max_length=MAX_RUN_IDS_FILTER_CHARS, description="comma-separated run UUIDs"
    ),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)

    scope_runs_stmt = select(ScanRun.id).where(*_base_project_filters(project_id))
    if run_id_list:
        scope_runs_stmt = scope_runs_stmt.where(ScanRun.id.in_(run_id_list))

    scope_admission = _inventory_scope_admission(db, project_id, run_id_list)
    if scope_admission["admitted"]:
        scope_rows_stmt = select(ScanRun.id, ScanRun.status, ScanRun.summary).where(
            *_base_project_filters(project_id)
        )
        if run_id_list:
            scope_rows_stmt = scope_rows_stmt.where(ScanRun.id.in_(run_id_list))
        scope_rows = db.execute(scope_rows_stmt).all()
        aggregate_scope = _inventory_aggregate_scope(scope_rows, admission=scope_admission)
    else:
        aggregate_scope = _unavailable_inventory_aggregate_scope(scope_admission)

    scope_runs = scope_runs_stmt.cte("scope_runs")
    scope_run_ids = select(scope_runs.c.id)

    run_totals = db.execute(
        select(
            func.count(ScanRun.id).label("runs_total"),
            func.count(ScanRun.id).filter(ScanRun.status == RunStatus.COMPLETE).label("runs_complete"),
            func.count(ScanRun.id).filter(ScanRun.status == RunStatus.INGESTING).label("runs_ingesting"),
            func.max(ScanRun.created_at).label("latest_run_at"),
        ).where(ScanRun.project_id == project_id)
    ).one()
    runs_total = int(run_totals.runs_total or 0)
    runs_complete = int(run_totals.runs_complete or 0)
    runs_ingesting = int(run_totals.runs_ingesting or 0)
    latest_run_at = run_totals.latest_run_at

    entity_totals = db.execute(
        select(
            select(func.count()).select_from(scope_runs).scalar_subquery().label("scope_runs"),
            select(func.count(Endpoint.id))
            .where(Endpoint.run_id.in_(scope_run_ids))
            .scalar_subquery()
            .label("endpoints"),
            select(func.count(Resource.id))
            .where(Resource.run_id.in_(scope_run_ids))
            .scalar_subquery()
            .label("resources"),
            select(func.count(func.distinct(func.coalesce(Endpoint.hostname, Endpoint.ip, Endpoint.endpoint_key))))
            .where(Endpoint.run_id.in_(scope_run_ids))
            .scalar_subquery()
            .label("unique_hosts"),
        )
    ).one()
    project_run_count_in_scope = int(entity_totals.scope_runs or 0)
    endpoint_count = int(entity_totals.endpoints or 0)
    resource_count = int(entity_totals.resources or 0)
    unique_hosts = int(entity_totals.unique_hosts or 0)

    aggregate_items = sum(int(aggregate["items"]) for aggregate in aggregate_scope["aggregates"])
    aggregate_files = sum(int(aggregate["files"]) for aggregate in aggregate_scope["aggregates"])
    aggregate_directories = sum(int(aggregate["directories"]) for aggregate in aggregate_scope["aggregates"])
    fallback_run_ids = aggregate_scope["fallback_run_ids"]
    if (
        fallback_run_ids
        and aggregate_scope["fallback_allowed"]
        and not _fallback_cardinality_within_bound(db, fallback_run_ids)
    ):
        _disable_unsafe_fallback(aggregate_scope)
    counts_available = scope_admission["admitted"] and (
        not fallback_run_ids or aggregate_scope["fallback_allowed"]
    )
    fallback_items = fallback_files = fallback_directories = 0
    if fallback_run_ids and aggregate_scope["fallback_allowed"]:
        bounded_fallback = _bounded_fallback_items(
            fallback_run_ids,
            name="bounded_stats_fallback_items",
        )
        fallback_totals = db.execute(
            select(
                func.count(),
                func.count().filter(bounded_fallback.c.is_dir.is_(False)),
                func.count().filter(bounded_fallback.c.is_dir.is_(True)),
            ).select_from(bounded_fallback)
        ).one()
        observed_fallback_items = int(fallback_totals[0] or 0)
        if observed_fallback_items > INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS:
            _disable_unsafe_fallback(aggregate_scope)
            counts_available = False
        else:
            fallback_items = observed_fallback_items
            fallback_files = int(fallback_totals[1] or 0)
            fallback_directories = int(fallback_totals[2] or 0)

    items_total = aggregate_items + fallback_items if counts_available else None
    files_total = aggregate_files + fallback_files if counts_available else None
    directories_total = aggregate_directories + fallback_directories if counts_available else None

    extensions_complete = (
        counts_available
        and aggregate_scope["truncated_extensions"] == 0
        and aggregate_scope["ingesting"] == 0
    )
    file_types_count: int | None = None
    if extensions_complete:
        extension_counts = _extension_counts_from_aggregates(aggregate_scope["aggregates"])
        if fallback_run_ids:
            bounded_extensions = _bounded_fallback_items(
                fallback_run_ids,
                name="bounded_stats_fallback_extensions",
            )
            ext_expr = func.lower(func.substring(bounded_extensions.c.name, r"\.[^.]+$"))
            fallback_extensions = db.execute(
                select(ext_expr)
                .select_from(bounded_extensions)
                .where(
                    bounded_extensions.c.is_dir.is_(False),
                    ext_expr.is_not(None),
                )
                .group_by(ext_expr)
                .order_by(ext_expr)
                .limit(INVENTORY_AGGREGATE_EXTENSION_LIMIT + 1)
            ).all()
            if len(fallback_extensions) > INVENTORY_AGGREGATE_EXTENSION_LIMIT:
                extensions_complete = False
                if "fallback_extension_cardinality_exceeded" not in aggregate_scope["reasons"]:
                    aggregate_scope["reasons"].append("fallback_extension_cardinality_exceeded")
            else:
                extension_counts.update(str(row[0]) for row in fallback_extensions if row[0])
        if extensions_complete:
            file_types_count = len(extension_counts)

    coverage = _inventory_coverage(
        aggregate_scope,
        counts_available=counts_available,
        extensions_complete=extensions_complete,
    )
    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVENTORY_STATS_VIEWED",
        metadata={
            "run_ids": run_ids,
            "scope_runs": project_run_count_in_scope,
            "aggregate_coverage_state": coverage["state"],
            "fallback_runs": coverage["fallback_runs"],
            "reason_codes": coverage["reason_codes"],
        },
    )
    db.commit()

    return {
        "runs_total": runs_total,
        "runs_complete": runs_complete,
        "runs_ingesting": runs_ingesting,
        "scope_runs": project_run_count_in_scope,
        "endpoints": endpoint_count,
        "shares": resource_count,
        "items": items_total,
        "files": files_total,
        "directories": directories_total,
        "file_types": file_types_count,
        "unique_hosts": unique_hosts,
        "latest_run_at": latest_run_at.isoformat() if latest_run_at else None,
        "confirmed_items": aggregate_items if scope_admission["admitted"] else None,
        "confirmed_files": aggregate_files if scope_admission["admitted"] else None,
        "confirmed_directories": aggregate_directories if scope_admission["admitted"] else None,
        "coverage": coverage,
    }


@router.get("/extensions")
def inventory_extensions(
    project_id: uuid.UUID,
    request: Request,
    run_ids: str | None = Query(
        default=None, max_length=MAX_RUN_IDS_FILTER_CHARS, description="comma-separated run UUIDs"
    ),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)

    scope_admission = _inventory_scope_admission(db, project_id, run_id_list)
    if scope_admission["admitted"]:
        scope_rows_stmt = select(ScanRun.id, ScanRun.status, ScanRun.summary).where(
            *_base_project_filters(project_id)
        )
        if run_id_list:
            scope_rows_stmt = scope_rows_stmt.where(ScanRun.id.in_(run_id_list))
        scope_rows = db.execute(scope_rows_stmt).all()
        aggregate_scope = _inventory_aggregate_scope(scope_rows, admission=scope_admission)
    else:
        aggregate_scope = _unavailable_inventory_aggregate_scope(scope_admission)
    extension_counts = _extension_counts_from_aggregates(aggregate_scope["aggregates"])
    fallback_run_ids = aggregate_scope["fallback_run_ids"]
    if (
        fallback_run_ids
        and aggregate_scope["fallback_allowed"]
        and not _fallback_cardinality_within_bound(db, fallback_run_ids)
    ):
        _disable_unsafe_fallback(aggregate_scope)
    fallback_available = scope_admission["admitted"] and (
        not fallback_run_ids or aggregate_scope["fallback_allowed"]
    )
    fallback_extensions_truncated = False
    if fallback_run_ids and aggregate_scope["fallback_allowed"]:
        bounded_extensions = _bounded_fallback_items(
            fallback_run_ids,
            name="bounded_extension_fallback_items",
        )
        ext_expr = func.lower(func.substring(bounded_extensions.c.name, r"\.[^.]+$"))
        rows = db.execute(
            select(ext_expr.label("ext"), func.count().label("count"))
            .select_from(bounded_extensions)
            .where(
                bounded_extensions.c.is_dir.is_(False),
                ext_expr.is_not(None),
            )
            .group_by(ext_expr)
            .order_by(func.count().desc(), ext_expr)
            .limit(INVENTORY_AGGREGATE_EXTENSION_LIMIT + 1)
        ).all()
        fallback_extensions_truncated = len(rows) > INVENTORY_AGGREGATE_EXTENSION_LIMIT
        rows = rows[:INVENTORY_AGGREGATE_EXTENSION_LIMIT]
        extension_counts.update({str(row.ext): int(row.count) for row in rows if row.ext})
        if fallback_extensions_truncated:
            aggregate_scope["reasons"].append("fallback_extension_cardinality_exceeded")

    items = [
        {"ext": ext, "count": count}
        for ext, count in sorted(extension_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]
    ]
    extensions_complete = (
        fallback_available
        and aggregate_scope["truncated_extensions"] == 0
        and aggregate_scope["ingesting"] == 0
        and not fallback_extensions_truncated
    )
    coverage = _inventory_coverage(
        aggregate_scope,
        counts_available=fallback_available,
        extensions_complete=extensions_complete,
    )

    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVENTORY_EXTENSIONS_LISTED",
        metadata={
            "run_ids": run_ids,
            "limit": limit,
            "result_count": len(items),
            "aggregate_coverage_state": coverage["state"],
            "counts_are_lower_bounds": not extensions_complete or bool(aggregate_scope["ingesting"]),
            "reason_codes": coverage["reason_codes"],
        },
    )
    db.commit()
    return {
        "items": items,
        "counts_are_lower_bounds": not extensions_complete or bool(aggregate_scope["ingesting"]),
        "coverage": coverage,
    }


@router.get("/export.csv")
def export_inventory_csv(
    project_id: uuid.UUID,
    request: Request,
    tab: str = Query(default="items", pattern="^(items|resources|endpoints)$"),
    query_dsl: str | None = Query(default=None, max_length=MAX_QUERY_DSL_CHARS),
    run_ids: str | None = Query(
        default=None,
        max_length=MAX_RUN_IDS_FILTER_CHARS,
        description="comma-separated run UUIDs",
    ),
    include_deleted: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)
    query_groups = parse_inventory_query(query_dsl)
    effective_include_deleted = include_deleted if tab == "items" else False
    _check_inventory_export_rate_limit(request, auth)
    export_id = str(uuid.uuid4())
    try:
        export_lease = inventory_export_admission.acquire(export_id)
    except AdmissionBackendUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory export admission backend is unavailable; retry shortly",
            headers={"Retry-After": "5"},
        ) from exc
    if export_lease is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory export capacity is temporarily exhausted; retry shortly",
            headers={"Retry-After": "5"},
        )

    actor_user = db.get(User, auth.user_id) if auth.user_id is not None else None
    actor_token = db.get(ApiToken, auth.token_id) if auth.token_id is not None else None
    project = db.get(Project, project_id)
    audit_attribution = {
        "actor_user_ref": auth.user_id,
        "actor_email_snapshot": getattr(actor_user, "email", None),
        "actor_token_ref": auth.token_id,
        "actor_token_name_snapshot": getattr(actor_token, "name", None),
        "project_ref": project_id,
        "project_name_snapshot": getattr(project, "name", None),
    }
    scope_metadata = {
        "tab": tab,
        "query_dsl": query_dsl,
        "run_ids": [str(run_id) for run_id in run_id_list],
        "all_eligible_runs": not run_id_list,
        "include_deleted": effective_include_deleted,
        "batch_size": INVENTORY_EXPORT_BATCH_SIZE,
        "max_chunk_bytes": INVENTORY_EXPORT_CHUNK_BYTES,
        "consistency": "high_watermark_bounded_live_non_snapshot",
    }
    slot_handed_to_stream = False
    sync_stream: Iterator[bytes] | None = None
    try:
        try:
            # The first descending page is also a bounded preflight and captures the
            # highest matching id. Later inserts receive higher ids and are excluded;
            # updates/deletes to existing ids remain intentionally live/non-snapshot.
            first_batch = _inventory_export_batch(
                db,
                project_id,
                tab,
                run_id_list,
                query_groups,
                include_deleted=effective_include_deleted,
                high_watermark=None,
                after_id=None,
            )
            db.rollback()
            high_watermark = int(first_batch[0].id) if first_batch else 0
            scope_metadata["high_watermark"] = high_watermark
            _audit_read(
                db,
                request,
                auth,
                project_id,
                action="PROJECT_INVENTORY_CSV_EXPORT_STARTED",
                metadata={**scope_metadata, "export_id": export_id, "result_count": 0},
            )
            db.commit()
        except Exception as exc:
            _record_first_batch_failure_audit_best_effort(
                db,
                request,
                auth,
                project_id,
                metadata={
                    **scope_metadata,
                    "export_id": export_id,
                    "result_count": 0,
                    "batch_count": 0,
                    "failure_type": type(exc).__name__,
                },
            )
            raise

        lease_lost_event = threading.Event()
        sync_stream = _inventory_csv_stream(
            project_id=project_id,
            tab=tab,
            run_ids=run_id_list,
            query_groups=query_groups,
            include_deleted=effective_include_deleted,
            high_watermark=high_watermark,
            first_batch=first_batch,
            export_id=export_id,
            auth=auth,
            audit_attribution=audit_attribution,
            request_metadata=request_meta(request),
            scope_metadata=scope_metadata,
            lease_lost_event=lease_lost_event,
        )
        has_initial_chunk, initial_chunk = _next_inventory_csv_chunk(sync_stream)
        if not has_initial_chunk or initial_chunk is None:
            raise RuntimeError("inventory CSV stream did not produce a header")
        filename = f"share-sentinel-inventory-{tab}-{project_id}.csv"
        response = _InventoryCSVStreamingResponse(
            sync_stream,
            initial_chunk=initial_chunk,
            release_slot=export_lease.release,
            renew_slot=export_lease.renew,
            renew_interval_seconds=max(10, export_lease.lease_seconds // 3),
            lease_lost_event=lease_lost_event,
            export_id=export_id,
            media_type="text/csv",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
                "X-Share-Sentinel-Export-Consistency": "high-watermark-bounded-live-non-snapshot",
                "X-Share-Sentinel-Export-High-Watermark": str(high_watermark),
            },
        )
        slot_handed_to_stream = True
        return response
    finally:
        if not slot_handed_to_stream:
            try:
                if sync_stream is not None:
                    sync_stream.close()
            except Exception as exc:
                log_safe_exception(logger, "inventory_export_pre_stream_close_failed", exc)
            finally:
                export_lease.release()


@router.get("/items")
def inventory_items(
    project_id: uuid.UUID,
    request: Request,
    q: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    query_dsl: str | None = Query(default=None, max_length=MAX_QUERY_DSL_CHARS),
    ext: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    endpoint: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    share: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    path_prefix: str | None = Query(default=None, max_length=MAX_PATH_FILTER_CHARS),
    provider: str | None = Query(default=None, max_length=32),
    resource_type: str | None = Query(default=None, max_length=64),
    exposure: str | None = Query(default=None, max_length=32),
    source: str | None = Query(default=None, max_length=64),
    run_ids: str | None = Query(
        default=None, max_length=MAX_RUN_IDS_FILTER_CHARS, description="comma-separated run UUIDs"
    ),
    is_dir: bool | None = Query(default=None),
    include_deleted: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)
    query_groups = parse_inventory_query(query_dsl)

    stmt = (
        select(
            Item.id,
            Item.run_id,
            ScanRun.name.label("run_name"),
            Endpoint.endpoint_key,
            Endpoint.hostname,
            Endpoint.ip,
            Endpoint.provider_metadata.label("endpoint_metadata"),
            Resource.name.label("resource_name"),
            Resource.access_level,
            Resource.access_capabilities,
            Resource.permission_summary.label("access_evidence_summary"),
            Resource.resource_type,
            Item.path,
            Item.name,
            Item.is_dir,
            Item.size_bytes,
            Item.allocation_size_bytes,
            Item.mtime,
            Item.created_at,
            Item.accessed_at,
            Item.changed_at,
            Item.file_attributes,
            _item_provider_expression().label("provider"),
            Item.provider_item_id,
            Item.provider_parent_id,
            Item.web_url,
            Item.mime_type,
            Item.deleted,
            Item.provider_metadata,
            Item.exposure,
            Item.exposure_evidence,
        )
        .select_from(Item)
        .join(Resource, (Resource.id == Item.resource_id) & (Resource.run_id == Item.run_id))
        .join(Endpoint, (Endpoint.id == Resource.endpoint_id) & (Endpoint.run_id == Resource.run_id))
        .join(ScanRun, ScanRun.id == Item.run_id)
        .where(*_base_project_filters(project_id))
    )

    if run_id_list:
        stmt = stmt.where(Item.run_id.in_(run_id_list))
    if not include_deleted:
        stmt = stmt.where(Item.deleted.is_(False))
    if is_dir is not None:
        stmt = stmt.where(Item.is_dir.is_(is_dir))
    if path_prefix:
        escaped = _escape_like(path_prefix.strip())
        stmt = stmt.where(Item.path.ilike(f"{escaped}%", escape="\\"))
    if share:
        escaped = _escape_like(share.strip())
        stmt = stmt.where(Resource.name.ilike(f"%{escaped}%", escape="\\"))
    if endpoint:
        escaped = _escape_like(endpoint.strip())
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                Endpoint.endpoint_key.ilike(pattern, escape="\\"),
                Endpoint.hostname.ilike(pattern, escape="\\"),
                Endpoint.ip.ilike(pattern, escape="\\"),
            )
        )
    if provider:
        stmt = stmt.where(_item_provider_equals_expression(provider.strip().lower()))
    if resource_type:
        stmt = stmt.where(func.lower(cast(Resource.resource_type, String)) == resource_type.strip().lower())
    if exposure:
        stmt = stmt.where(Item.exposure == exposure.strip().upper())
    if source:
        stmt = stmt.where(func.lower(ScanRun.collection_context["source"].astext) == source.strip().lower())
    if ext:
        normalized = ext.strip().lower()
        if normalized and not normalized.startswith("."):
            normalized = f".{normalized}"
        ext_expr = func.lower(func.substring(Item.name, r"\.[^.]+$"))
        stmt = stmt.where(ext_expr == normalized)
    if query_groups:
        stmt = _apply_inventory_query_groups(stmt, query_groups, _item_inventory_clause_expression)

    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        if get_settings().api_inventory_search_branches:
            stmt = paginated_item_search(stmt, pattern=pattern, cursor=cursor, limit=limit, columns=INVENTORY_ITEM_CURSOR)
        else:
            stmt = apply_keyset_pagination(stmt.where(legacy_item_search_predicate(pattern)), INVENTORY_ITEM_CURSOR, cursor, limit)
    else:
        stmt = apply_keyset_pagination(stmt, INVENTORY_ITEM_CURSOR, cursor, limit)
    rows, next_cursor = paginate_rows(db.execute(stmt).all(), INVENTORY_ITEM_CURSOR, limit)
    items = [
        {
            "id": row.id,
            "run_id": str(row.run_id),
            "run_name": row.run_name,
            "endpoint_key": row.endpoint_key,
            "hostname": row.hostname,
            "ip": row.ip,
            "endpoint_metadata": getattr(row, "endpoint_metadata", None) or {},
            "resource_name": row.resource_name,
            "access_level": row.access_level.value if hasattr(row.access_level, "value") else row.access_level,
            "access_capabilities": row.access_capabilities or {},
            "access_evidence_summary": build_access_evidence_summary(
                getattr(row, "access_evidence_summary", None),
                row.access_level,
                row.access_capabilities,
                getattr(row, "exposure", None),
            ),
            "share_type": share_type_from_resource_type(row.resource_type),
            "resource_type": row.resource_type.value if hasattr(row.resource_type, "value") else row.resource_type,
            "path": row.path,
            "name": row.name,
            "is_dir": bool(row.is_dir),
            "size_bytes": row.size_bytes,
            "allocation_size_bytes": row.allocation_size_bytes,
            "mtime": row.mtime.isoformat() if row.mtime else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "accessed_at": row.accessed_at.isoformat() if row.accessed_at else None,
            "changed_at": row.changed_at.isoformat() if row.changed_at else None,
            "file_attributes": row.file_attributes or [],
            "provider": getattr(row, "provider", None) or share_type_from_resource_type(row.resource_type),
            "provider_item_id": getattr(row, "provider_item_id", None),
            "provider_parent_id": getattr(row, "provider_parent_id", None),
            "web_url": getattr(row, "web_url", None),
            "mime_type": getattr(row, "mime_type", None),
            "deleted": bool(getattr(row, "deleted", False)),
            "metadata": getattr(row, "provider_metadata", None) or {},
            "exposure": getattr(row, "exposure", None),
            "exposure_evidence": getattr(row, "exposure_evidence", None) or {},
        }
        for row in rows
    ]

    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVENTORY_ITEMS_LISTED",
        metadata={
            "q": q,
            "query_dsl": query_dsl,
            "ext": ext,
            "endpoint": endpoint,
            "share": share,
            "path_prefix": path_prefix,
            "provider": provider,
            "resource_type": resource_type,
            "exposure": exposure,
            "source": source,
            "include_deleted": include_deleted,
            "run_ids": run_ids,
            "limit": limit,
        },
    )
    db.commit()
    return {"items": items, "next_cursor": next_cursor}


@router.get("/resources")
def inventory_resources(
    project_id: uuid.UUID,
    request: Request,
    q: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    query_dsl: str | None = Query(default=None, max_length=MAX_QUERY_DSL_CHARS),
    endpoint: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    access_level: str | None = Query(default=None),
    provider: str | None = Query(default=None, max_length=32),
    resource_type: str | None = Query(default=None, max_length=64),
    exposure: str | None = Query(default=None, max_length=32),
    source: str | None = Query(default=None, max_length=64),
    run_ids: str | None = Query(
        default=None, max_length=MAX_RUN_IDS_FILTER_CHARS, description="comma-separated run UUIDs"
    ),
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)
    query_groups = parse_inventory_query(query_dsl)

    item_count_subquery = (
        select(func.count(Item.id))
        .where(
            Item.run_id == Resource.run_id,
            Item.resource_id == Resource.id,
            Item.deleted.is_(False),
        )
        .correlate(Resource)
        .scalar_subquery()
    )
    stmt = (
        select(
            Resource.id,
            Resource.run_id,
            ScanRun.name.label("run_name"),
            Endpoint.endpoint_key,
            Endpoint.hostname,
            Endpoint.provider_metadata.label("endpoint_metadata"),
            Resource.name,
            Resource.remark,
            Resource.access_level,
            Resource.access_capabilities,
            Resource.permission_summary.label("access_evidence_summary"),
            Resource.resource_type,
            _resource_provider_expression().label("provider"),
            Resource.provider_resource_id,
            Resource.web_url,
            Resource.provider_metadata,
            Resource.exposure,
            Resource.exposure_evidence,
            item_count_subquery.label("item_count"),
        )
        .select_from(Resource)
        .join(Endpoint, (Endpoint.id == Resource.endpoint_id) & (Endpoint.run_id == Resource.run_id))
        .join(ScanRun, ScanRun.id == Resource.run_id)
        .where(*_base_project_filters(project_id))
    )

    if run_id_list:
        stmt = stmt.where(Resource.run_id.in_(run_id_list))
    if access_level:
        normalized_access_level = access_level.strip().lower()
        if normalized_access_level not in {"unknown", "no_access", "list_only", "readable"}:
            raise HTTPException(status_code=400, detail="invalid access_level")
        stmt = stmt.where(Resource.access_level == normalized_access_level)
    if endpoint:
        escaped = _escape_like(endpoint.strip())
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(Endpoint.endpoint_key.ilike(pattern, escape="\\"), Endpoint.hostname.ilike(pattern, escape="\\"))
        )
    if provider:
        stmt = stmt.where(_resource_provider_equals_expression(provider.strip().lower()))
    if resource_type:
        stmt = stmt.where(func.lower(cast(Resource.resource_type, String)) == resource_type.strip().lower())
    if exposure:
        stmt = stmt.where(Resource.exposure == exposure.strip().upper())
    if source:
        stmt = stmt.where(func.lower(ScanRun.collection_context["source"].astext) == source.strip().lower())
    if q:
        escaped = _escape_like(q.strip())
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                Resource.name.ilike(pattern, escape="\\"),
                Resource.remark.ilike(pattern, escape="\\"),
                Resource.provider_resource_id.ilike(pattern, escape="\\"),
                Resource.web_url.ilike(pattern, escape="\\"),
                Endpoint.endpoint_key.ilike(pattern, escape="\\"),
                Endpoint.provider_metadata["display_name"].astext.ilike(
                    pattern,
                    escape="\\",
                ),
                Endpoint.provider_metadata["site_name"].astext.ilike(
                    pattern,
                    escape="\\",
                ),
            )
        )
    if query_groups:
        stmt = _apply_inventory_query_groups(stmt, query_groups, _resource_inventory_clause_expression)

    stmt = apply_keyset_pagination(stmt, INVENTORY_RESOURCE_CURSOR, cursor, limit)
    rows, next_cursor = paginate_rows(db.execute(stmt).all(), INVENTORY_RESOURCE_CURSOR, limit)
    items = [
        {
            "id": row.id,
            "run_id": str(row.run_id),
            "run_name": row.run_name,
            "endpoint_key": row.endpoint_key,
            "hostname": row.hostname,
            "endpoint_metadata": getattr(row, "endpoint_metadata", None) or {},
            "name": row.name,
            "remark": row.remark,
            "access_level": row.access_level.value if hasattr(row.access_level, "value") else row.access_level,
            "access_capabilities": row.access_capabilities or {},
            "access_evidence_summary": build_access_evidence_summary(
                getattr(row, "access_evidence_summary", None),
                row.access_level,
                row.access_capabilities,
                getattr(row, "exposure", None),
            ),
            "share_type": share_type_from_resource_type(row.resource_type),
            "resource_type": row.resource_type.value if hasattr(row.resource_type, "value") else row.resource_type,
            "provider": getattr(row, "provider", None) or share_type_from_resource_type(row.resource_type),
            "provider_resource_id": getattr(row, "provider_resource_id", None),
            "web_url": getattr(row, "web_url", None),
            "metadata": getattr(row, "provider_metadata", None) or {},
            "exposure": getattr(row, "exposure", None),
            "exposure_evidence": getattr(row, "exposure_evidence", None) or {},
            "item_count": int(row.item_count or 0),
        }
        for row in rows
    ]

    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVENTORY_RESOURCES_LISTED",
        metadata={
            "q": q,
            "query_dsl": query_dsl,
            "endpoint": endpoint,
            "access_level": access_level,
            "provider": provider,
            "resource_type": resource_type,
            "exposure": exposure,
            "source": source,
            "run_ids": run_ids,
            "limit": limit,
        },
    )
    db.commit()
    return {"items": items, "next_cursor": next_cursor}


@router.get("/endpoints")
def inventory_endpoints(
    project_id: uuid.UUID,
    request: Request,
    q: str | None = Query(default=None, max_length=MAX_FILTER_CHARS),
    query_dsl: str | None = Query(default=None, max_length=MAX_QUERY_DSL_CHARS),
    provider: str | None = Query(default=None, max_length=32),
    source: str | None = Query(default=None, max_length=64),
    run_ids: str | None = Query(
        default=None, max_length=MAX_RUN_IDS_FILTER_CHARS, description="comma-separated run UUIDs"
    ),
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    run_id_list = _parse_run_ids(run_ids)
    query_groups = parse_inventory_query(query_dsl)

    resource_count_subquery = (
        select(func.count(Resource.id))
        .where(Resource.run_id == Endpoint.run_id, Resource.endpoint_id == Endpoint.id)
        .correlate(Endpoint)
        .scalar_subquery()
    )
    item_count_subquery = (
        select(func.count(Item.id))
        .select_from(Resource)
        .join(Item, (Item.resource_id == Resource.id) & (Item.run_id == Resource.run_id))
        .where(
            Resource.run_id == Endpoint.run_id,
            Resource.endpoint_id == Endpoint.id,
            Item.deleted.is_(False),
        )
        .correlate(Endpoint)
        .scalar_subquery()
    )
    child_provider = _resource_provider_expression(include_endpoint=False)
    inferred_provider_subquery = (
        select(
            case(
                (func.count(func.distinct(child_provider)) == 1, func.min(child_provider)),
                else_=None,
            )
        )
        .where(
            Resource.run_id == Endpoint.run_id,
            Resource.endpoint_id == Endpoint.id,
        )
        .correlate(Endpoint)
        .scalar_subquery()
    )
    stmt = (
        select(
            Endpoint.id,
            Endpoint.run_id,
            ScanRun.name.label("run_name"),
            Endpoint.endpoint_key,
            Endpoint.ip,
            Endpoint.hostname,
            Endpoint.domain,
            Endpoint.smb_signing,
            func.coalesce(Endpoint.provider, inferred_provider_subquery).label("provider"),
            Endpoint.provider_metadata,
            resource_count_subquery.label("resource_count"),
            item_count_subquery.label("item_count"),
        )
        .select_from(Endpoint)
        .join(ScanRun, ScanRun.id == Endpoint.run_id)
        .where(*_base_project_filters(project_id))
    )

    if run_id_list:
        stmt = stmt.where(Endpoint.run_id.in_(run_id_list))
    if provider:
        normalized_provider = provider.strip().lower()
        child_provider_match = (
            select(1)
            .select_from(Resource)
            .where(
                Resource.run_id == Endpoint.run_id,
                Resource.endpoint_id == Endpoint.id,
                _resource_provider_equals_expression(
                    normalized_provider,
                    include_endpoint=False,
                ),
            )
            .correlate(Endpoint)
            .exists()
        )
        stmt = stmt.where(
            or_(
                Endpoint.provider == normalized_provider,
                child_provider_match,
            )
        )
    if source:
        stmt = stmt.where(func.lower(ScanRun.collection_context["source"].astext) == source.strip().lower())
    if q:
        escaped = _escape_like(q.strip())
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                Endpoint.endpoint_key.ilike(pattern, escape="\\"),
                Endpoint.ip.ilike(pattern, escape="\\"),
                Endpoint.hostname.ilike(pattern, escape="\\"),
                Endpoint.domain.ilike(pattern, escape="\\"),
                Endpoint.provider_metadata["display_name"].astext.ilike(
                    pattern,
                    escape="\\",
                ),
                Endpoint.provider_metadata["site_name"].astext.ilike(
                    pattern,
                    escape="\\",
                ),
                Endpoint.provider_metadata["web_url"].astext.ilike(
                    pattern,
                    escape="\\",
                ),
            )
        )
    if query_groups:
        stmt = _apply_inventory_query_groups(stmt, query_groups, _endpoint_inventory_clause_expression)

    stmt = apply_keyset_pagination(stmt, INVENTORY_ENDPOINT_CURSOR, cursor, limit)
    rows, next_cursor = paginate_rows(db.execute(stmt).all(), INVENTORY_ENDPOINT_CURSOR, limit)
    items = [
        {
            "id": row.id,
            "run_id": str(row.run_id),
            "run_name": row.run_name,
            "endpoint_key": row.endpoint_key,
            "ip": row.ip,
            "hostname": row.hostname,
            "domain": row.domain,
            "smb_signing": row.smb_signing,
            "provider": getattr(row, "provider", None),
            "metadata": getattr(row, "provider_metadata", None) or {},
            "resource_count": int(row.resource_count or 0),
            "item_count": int(row.item_count or 0),
        }
        for row in rows
    ]

    _audit_read(
        db,
        request,
        auth,
        project_id,
        action="PROJECT_INVENTORY_ENDPOINTS_LISTED",
        metadata={
            "q": q,
            "query_dsl": query_dsl,
            "provider": provider,
            "source": source,
            "run_ids": run_ids,
            "limit": limit,
        },
    )
    db.commit()
    return {"items": items, "next_cursor": next_cursor}
