import logging
import threading
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi import HTTPException as HTTPException
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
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
from app.enums import ProjectRole as ProjectRole
from app.locking import advisory_xact_lock
from app.models import User
from app.rate_limit import RateLimiter
from app.redis_client import create_redis_client
from app.schemas import (
    SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION as SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
)
from app.schemas import (
    SavedInvestigationIn,
    SavedInvestigationOut,
    SavedInvestigationUpdateIn,
)
from app.schemas import (
    saved_investigation_definition_encoded_bytes as saved_investigation_definition_encoded_bytes,
)
from app.services.admission import LeaseAdmission
from app.services.audit import write_audit_event
from app.services.inventory_export import (
    INVENTORY_EXPORT_BATCH_SIZE as INVENTORY_EXPORT_BATCH_SIZE,
)
from app.services.inventory_export import (
    INVENTORY_EXPORT_CHUNK_BYTES as INVENTORY_EXPORT_CHUNK_BYTES,
)
from app.services.inventory_export import (
    INVENTORY_EXPORT_COLUMNS as INVENTORY_EXPORT_COLUMNS,
)
from app.services.inventory_export import InventoryExportRuntime, InventoryExportService
from app.services.inventory_export import (
    _close_inventory_csv_stream as _close_inventory_csv_stream,
)
from app.services.inventory_export import (
    _csv_record_bytes as _csv_record_bytes,
)
from app.services.inventory_export import (
    _enum_value as _enum_value,
)
from app.services.inventory_export import (
    _inventory_csv_chunks as _inventory_csv_chunks,
)
from app.services.inventory_export import (
    _inventory_export_id_column as _inventory_export_id_column,
)
from app.services.inventory_export import (
    _inventory_export_record as _inventory_export_record,
)
from app.services.inventory_export import (
    _InventoryCSVStreamingResponse as _InventoryCSVStreamingResponse,
)
from app.services.inventory_export import (
    _InventoryExportLeaseLost as _InventoryExportLeaseLost,
)
from app.services.inventory_export import (
    _next_inventory_csv_chunk as _next_inventory_csv_chunk,
)
from app.services.inventory_export import (
    _rollback_and_close_export_session as _rollback_and_close_export_session,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_EXTENSION_LIMIT as INVENTORY_AGGREGATE_EXTENSION_LIMIT,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS as INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS as INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_MAX_COUNT as INVENTORY_AGGREGATE_MAX_COUNT,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_MAX_JSON_BYTES as INVENTORY_AGGREGATE_MAX_JSON_BYTES,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_SCHEMA_VERSION as INVENTORY_AGGREGATE_SCHEMA_VERSION,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_SCOPE_MAX_BYTES as INVENTORY_AGGREGATE_SCOPE_MAX_BYTES,
)
from app.services.inventory_listing import (
    INVENTORY_AGGREGATE_SCOPE_MAX_RUNS as INVENTORY_AGGREGATE_SCOPE_MAX_RUNS,
)
from app.services.inventory_listing import InventoryAggregateLimits, InventoryListingRuntime, InventoryListingService
from app.services.inventory_queries import (
    ACCESS_LEVEL_ALIASES as ACCESS_LEVEL_ALIASES,
)
from app.services.inventory_queries import (
    INVENTORY_ENDPOINT_CURSOR as INVENTORY_ENDPOINT_CURSOR,
)
from app.services.inventory_queries import (
    INVENTORY_ITEM_CURSOR as INVENTORY_ITEM_CURSOR,
)
from app.services.inventory_queries import (
    INVENTORY_RESOURCE_CURSOR as INVENTORY_RESOURCE_CURSOR,
)
from app.services.inventory_queries import (
    MAX_INVENTORY_RUN_IDS as MAX_INVENTORY_RUN_IDS,
)
from app.services.inventory_queries import (
    _access_match_expression as _access_match_expression,
)
from app.services.inventory_queries import (
    _apply_inventory_query_groups as _apply_inventory_query_groups,
)
from app.services.inventory_queries import (
    _base_project_filters as _base_project_filters,
)
from app.services.inventory_queries import (
    _endpoint_inventory_clause_expression as _endpoint_inventory_clause_expression,
)
from app.services.inventory_queries import (
    _escape_like as _escape_like,
)
from app.services.inventory_queries import (
    _ext_match_expression as _ext_match_expression,
)
from app.services.inventory_queries import (
    _file_archive_status_match_expression as _file_archive_status_match_expression,
)
from app.services.inventory_queries import (
    _inventory_export_statement as _inventory_export_statement,
)
from app.services.inventory_queries import (
    _item_inventory_clause_expression as _item_inventory_clause_expression,
)
from app.services.inventory_queries import (
    _item_provider_equals_expression as _item_provider_equals_expression,
)
from app.services.inventory_queries import (
    _item_provider_expression as _item_provider_expression,
)
from app.services.inventory_queries import (
    _item_type_match_expression as _item_type_match_expression,
)
from app.services.inventory_queries import (
    _multi_column_string_match as _multi_column_string_match,
)
from app.services.inventory_queries import (
    _normalize_access_query_value as _normalize_access_query_value,
)
from app.services.inventory_queries import (
    _normalize_ext_query_value as _normalize_ext_query_value,
)
from app.services.inventory_queries import (
    _parse_run_ids as _parse_run_ids,
)
from app.services.inventory_queries import (
    _provider_from_resource_type_expression as _provider_from_resource_type_expression,
)
from app.services.inventory_queries import (
    _resource_inventory_clause_expression as _resource_inventory_clause_expression,
)
from app.services.inventory_queries import (
    _resource_provider_equals_expression as _resource_provider_equals_expression,
)
from app.services.inventory_queries import (
    _resource_provider_expression as _resource_provider_expression,
)
from app.services.inventory_queries import (
    _string_match_expression as _string_match_expression,
)
from app.services.inventory_query import InventoryQueryClause
from app.services.inventory_saved_views import (
    SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES as SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES,
)
from app.services.inventory_saved_views import (
    SavedInvestigationService,
    SavedViewRuntime,
)
from app.services.inventory_saved_views import (
    _saved_investigation_definition_admission as _saved_investigation_definition_admission,
)
from app.services.inventory_saved_views import (
    _saved_investigation_definition_expressions as _saved_investigation_definition_expressions,
)
from app.services.inventory_saved_views import (
    _saved_investigation_list_out as _saved_investigation_list_out,
)
from app.services.inventory_saved_views import (
    _saved_investigation_out as _saved_investigation_out,
)
from app.token_scopes import SCOPE_READ_INVENTORY

router = APIRouter(prefix="/projects/{project_id}/inventory", tags=["inventory"])
MAX_FILTER_CHARS = 512
MAX_PATH_FILTER_CHARS = 4096
MAX_QUERY_DSL_CHARS = 4096
MAX_RUN_IDS_FILTER_CHARS = 4096
logger = logging.getLogger("share_sentinel.inventory")
rate_limiter = RateLimiter()


class _InventoryExportAdmission(LeaseAdmission):
    pass


_settings = get_settings()
inventory_export_admission = _InventoryExportAdmission(
    _settings.api_inventory_export_max_concurrent,
    redis_client=create_redis_client(),
    namespace="admission:inventory-export:leases",
    lease_seconds=_settings.api_inventory_export_lease_seconds,
)


def _listing_service() -> InventoryListingService:
    return InventoryListingService(
        InventoryListingRuntime(
            get_settings=get_settings,
            require_project_role=require_project_role,
            audit_read=_audit_read,
            limits=InventoryAggregateLimits(
                schema_version=INVENTORY_AGGREGATE_SCHEMA_VERSION,
                extension_limit=INVENTORY_AGGREGATE_EXTENSION_LIMIT,
                max_json_bytes=INVENTORY_AGGREGATE_MAX_JSON_BYTES,
                max_count=INVENTORY_AGGREGATE_MAX_COUNT,
                fallback_max_runs=INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS,
                fallback_max_items=INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS,
                scope_max_runs=INVENTORY_AGGREGATE_SCOPE_MAX_RUNS,
                scope_max_bytes=INVENTORY_AGGREGATE_SCOPE_MAX_BYTES,
            ),
        )
    )


def _validated_inventory_aggregate(summary: object) -> dict | None:
    return _listing_service()._validated_inventory_aggregate(summary=summary)


def _inventory_scope_admission(
    db: Session,
    project_id: uuid.UUID,
    run_id_list: list[uuid.UUID],
) -> dict:
    return _listing_service()._inventory_scope_admission(db=db, project_id=project_id, run_id_list=run_id_list)


def _inventory_aggregate_scope(run_rows: list[object], *, admission: dict | None = None) -> dict:
    return _listing_service()._inventory_aggregate_scope(run_rows=run_rows, admission=admission)


def _unavailable_inventory_aggregate_scope(admission: dict) -> dict:
    return _listing_service()._unavailable_inventory_aggregate_scope(admission=admission)


def _inventory_coverage(scope: dict, *, counts_available: bool, extensions_complete: bool) -> dict:
    return _listing_service()._inventory_coverage(
        scope=scope, counts_available=counts_available, extensions_complete=extensions_complete
    )


def _extension_counts_from_aggregates(aggregates: list[dict]) -> Counter[str]:
    return _listing_service()._extension_counts_from_aggregates(aggregates=aggregates)


def _fallback_cardinality_within_bound(db: Session, run_ids: list[uuid.UUID]) -> bool:
    return _listing_service()._fallback_cardinality_within_bound(db=db, run_ids=run_ids)


def _bounded_fallback_items(run_ids: list[uuid.UUID], *, name: str):
    return _listing_service()._bounded_fallback_items(run_ids=run_ids, name=name)


def _disable_unsafe_fallback(scope: dict) -> None:
    return _listing_service()._disable_unsafe_fallback(scope=scope)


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


def _export_service() -> InventoryExportService:
    return InventoryExportService(
        InventoryExportRuntime(
            session_factory=SessionLocal,
            get_settings=get_settings,
            require_project_role=require_project_role,
            revalidate_auth_context=revalidate_auth_context,
            write_audit_event=write_audit_event,
            request_meta=request_meta,
            audit_read=_audit_read,
            rate_limiter=rate_limiter,
            admission=inventory_export_admission,
            batch_size=INVENTORY_EXPORT_BATCH_SIZE,
            chunk_bytes=INVENTORY_EXPORT_CHUNK_BYTES,
            export_batch=_inventory_export_batch,
            load_batch=_load_inventory_export_batch_in_new_session,
            terminal_audit=_record_inventory_export_terminal_audit,
            check_rate_limit=_check_inventory_export_rate_limit,
            stream=_inventory_csv_stream,
            response_factory=_InventoryCSVStreamingResponse,
        )
    )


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
    return _export_service().batch(
        db=db,
        project_id=project_id,
        tab=tab,
        run_ids=run_ids,
        query_groups=query_groups,
        include_deleted=include_deleted,
        high_watermark=high_watermark,
        after_id=after_id,
        batch_size=batch_size,
    )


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
    return _export_service().load_batch(
        project_id=project_id,
        tab=tab,
        run_ids=run_ids,
        query_groups=query_groups,
        include_deleted=include_deleted,
        high_watermark=high_watermark,
        after_id=after_id,
        auth=auth,
    )


def _record_inventory_export_terminal_audit(
    *,
    action: str,
    project_id: uuid.UUID,
    auth: AuthContext,
    audit_attribution: dict | None = None,
    request_metadata: dict,
    metadata: dict,
) -> None:
    return _export_service().record_terminal(
        action=action,
        project_id=project_id,
        auth=auth,
        audit_attribution=audit_attribution,
        request_metadata=request_metadata,
        metadata=metadata,
    )


def _check_inventory_export_rate_limit(request: Request, auth: AuthContext) -> None:
    return _export_service().check_rate_limit(request=request, auth=auth)


def _record_first_batch_failure_audit_best_effort(
    db: Session,
    request: Request,
    auth: AuthContext,
    project_id: uuid.UUID,
    *,
    metadata: dict,
) -> None:
    return _export_service().record_first_failure(
        db=db, request=request, auth=auth, project_id=project_id, metadata=metadata
    )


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
    return _export_service().stream(
        project_id=project_id,
        tab=tab,
        run_ids=run_ids,
        query_groups=query_groups,
        include_deleted=include_deleted,
        high_watermark=high_watermark,
        first_batch=first_batch,
        export_id=export_id,
        auth=auth,
        audit_attribution=audit_attribution,
        request_metadata=request_metadata,
        scope_metadata=scope_metadata,
        lease_lost_event=lease_lost_event,
    )


def _saved_view_service() -> SavedInvestigationService:
    return SavedInvestigationService(
        SavedViewRuntime(
            get_settings=get_settings,
            require_project_role=require_project_role,
            lock_project_mutation_actor=lock_project_mutation_actor,
            advisory_xact_lock=advisory_xact_lock,
            write_audit_event=write_audit_event,
            request_meta=request_meta,
            audit_read=_audit_read,
        )
    )


@router.get("/investigations", response_model=dict)
def list_saved_investigations(
    project_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_INVENTORY)),
    auth: AuthContext = Depends(get_auth_context),
):
    return _saved_view_service().list(project_id=project_id, request=request, db=db, auth=auth)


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
    return _saved_view_service().create(project_id=project_id, payload=payload, request=request, db=db, auth=auth)


@router.patch(
    "/investigations/{investigation_id}",
    response_model=SavedInvestigationOut,
    dependencies=[Depends(serialize_actor_mutation)],
)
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
    return _saved_view_service().update(
        project_id=project_id, investigation_id=investigation_id, payload=payload, request=request, db=db, auth=auth
    )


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
    return _saved_view_service().delete(
        project_id=project_id,
        investigation_id=investigation_id,
        request=request,
        expected_updated_at=expected_updated_at,
        db=db,
        auth=auth,
    )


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
    return _listing_service().stats(project_id=project_id, request=request, run_ids=run_ids, db=db, auth=auth)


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
    return _listing_service().extensions(
        project_id=project_id, request=request, run_ids=run_ids, limit=limit, db=db, auth=auth
    )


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
    return _export_service().response(
        project_id=project_id,
        request=request,
        tab=tab,
        query_dsl=query_dsl,
        run_ids=run_ids,
        include_deleted=include_deleted,
        db=db,
        auth=auth,
    )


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
    return _listing_service().items(
        project_id=project_id,
        request=request,
        q=q,
        query_dsl=query_dsl,
        ext=ext,
        endpoint=endpoint,
        share=share,
        path_prefix=path_prefix,
        provider=provider,
        resource_type=resource_type,
        exposure=exposure,
        source=source,
        run_ids=run_ids,
        is_dir=is_dir,
        include_deleted=include_deleted,
        limit=limit,
        cursor=cursor,
        db=db,
        auth=auth,
    )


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
    return _listing_service().resources(
        project_id=project_id,
        request=request,
        q=q,
        query_dsl=query_dsl,
        endpoint=endpoint,
        access_level=access_level,
        provider=provider,
        resource_type=resource_type,
        exposure=exposure,
        source=source,
        run_ids=run_ids,
        limit=limit,
        cursor=cursor,
        db=db,
        auth=auth,
    )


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
    return _listing_service().endpoints(
        project_id=project_id,
        request=request,
        q=q,
        query_dsl=query_dsl,
        provider=provider,
        source=source,
        run_ids=run_ids,
        limit=limit,
        cursor=cursor,
        db=db,
        auth=auth,
    )
