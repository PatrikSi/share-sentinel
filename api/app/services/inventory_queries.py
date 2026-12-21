"""Project/run selection, provider inference and bounded inventory SQL.

The grammar parser stays in inventory_query; this module owns its SQL meaning
for listing and CSV selection. It has no authorization or database side effects.
"""

import uuid

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, func, not_, or_, select

from app.db import escape_like
from app.enums import RunStatus
from app.models import Endpoint, Item, Resource, ScanRun
from app.pagination import KeysetColumn, parse_int_cursor_value
from app.services.inventory_query import InventoryQueryClause

INVENTORY_ITEM_CURSOR = (KeysetColumn("id", Item.id, direction="desc", parser=parse_int_cursor_value),)

INVENTORY_RESOURCE_CURSOR = (KeysetColumn("id", Resource.id, direction="desc", parser=parse_int_cursor_value),)

INVENTORY_ENDPOINT_CURSOR = (KeysetColumn("id", Endpoint.id, direction="desc", parser=parse_int_cursor_value),)

MAX_INVENTORY_RUN_IDS = 100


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
