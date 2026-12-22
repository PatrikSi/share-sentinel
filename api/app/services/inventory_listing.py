"""Inventory listings and aggregate coverage under explicit per-call limits.

This owner retains bounded legacy fallback, count/coverage truth and the C5
search branch. The router supplies authorization, settings and audit adapters.
"""

import json
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import String, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.deps import AuthContext
from app.enums import ProjectRole, RunStatus
from app.models import Endpoint, Item, Resource, ScanRun
from app.pagination import apply_keyset_pagination, paginate_rows
from app.services.access_evidence import build_access_evidence_summary
from app.services.inventory_queries import (
    INVENTORY_ENDPOINT_CURSOR,
    INVENTORY_ITEM_CURSOR,
    INVENTORY_RESOURCE_CURSOR,
    _apply_inventory_query_groups,
    _base_project_filters,
    _endpoint_inventory_clause_expression,
    _escape_like,
    _item_inventory_clause_expression,
    _item_provider_equals_expression,
    _item_provider_expression,
    _parse_run_ids,
    _resource_inventory_clause_expression,
    _resource_provider_equals_expression,
    _resource_provider_expression,
)
from app.services.inventory_query import parse_inventory_query
from app.services.inventory_search import legacy_item_search_predicate, paginated_item_search
from app.share_types import share_type_from_resource_type

INVENTORY_AGGREGATE_SCHEMA_VERSION = 1
INVENTORY_AGGREGATE_EXTENSION_LIMIT = 2_048
INVENTORY_AGGREGATE_MAX_JSON_BYTES = 2 * 1024 * 1024
INVENTORY_AGGREGATE_MAX_COUNT = 9_223_372_036_854_775_807
INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS = 25
INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS = 100_000
INVENTORY_AGGREGATE_SCOPE_MAX_RUNS = 1_000
INVENTORY_AGGREGATE_SCOPE_MAX_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class InventoryAggregateLimits:
    schema_version: int = INVENTORY_AGGREGATE_SCHEMA_VERSION
    extension_limit: int = INVENTORY_AGGREGATE_EXTENSION_LIMIT
    max_json_bytes: int = INVENTORY_AGGREGATE_MAX_JSON_BYTES
    max_count: int = INVENTORY_AGGREGATE_MAX_COUNT
    fallback_max_runs: int = INVENTORY_AGGREGATE_FALLBACK_MAX_RUNS
    fallback_max_items: int = INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS
    scope_max_runs: int = INVENTORY_AGGREGATE_SCOPE_MAX_RUNS
    scope_max_bytes: int = INVENTORY_AGGREGATE_SCOPE_MAX_BYTES


@dataclass(frozen=True)
class InventoryListingRuntime:
    get_settings: Callable[[], Settings]
    require_project_role: Callable[..., ProjectRole]
    audit_read: Callable[..., None]
    limits: InventoryAggregateLimits


class InventoryListingService:
    def __init__(self, runtime: InventoryListingRuntime):
        self.runtime = runtime

    def _validated_inventory_aggregate(self, summary: object) -> dict | None:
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
        if encoded_size > self.runtime.limits.max_json_bytes:
            return None
        if aggregate.get("schema_version") != self.runtime.limits.schema_version:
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
                or (value > self.runtime.limits.max_count)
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
            or (extension_limit > self.runtime.limits.extension_limit)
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
            if not isinstance(ext, str) or not ext or len(ext) > 255 or (ext in seen):
                return None
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or count <= 0
                or (count > self.runtime.limits.max_count)
            ):
                return None
            seen.add(ext)
            extensions.append({"ext": ext, "count": count})
        if counts["extensions_materialized"] != len(extensions):
            return None
        if counts["file_types"] < len(extensions):
            return None
        if sum((int(extension["count"]) for extension in extensions)) > counts["files"]:
            return None
        if not truncated and counts["file_types"] != len(extensions):
            return None
        return {**counts, "extensions": extensions, "extensions_truncated": truncated}

    def _inventory_scope_admission(self, db: Session, project_id: uuid.UUID, run_id_list: list[uuid.UUID]) -> dict:
        stmt = select(
            func.count(ScanRun.id).label("run_count"),
            func.count(ScanRun.id).filter(ScanRun.status == RunStatus.INGESTING).label("ingesting_count"),
            # TOAST compression size does not bound the JSON decoded by the
            # API. Account for the serialized value before loading summaries.
            func.coalesce(func.sum(func.octet_length(cast(ScanRun.summary, String))), 0).label("summary_bytes"),
        ).where(*_base_project_filters(project_id))
        if run_id_list:
            stmt = stmt.where(ScanRun.id.in_(run_id_list))
        row = db.execute(stmt).one()
        run_count = int(row.run_count or 0)
        summary_bytes = int(row.summary_bytes or 0)
        reasons: list[str] = []
        if run_count > self.runtime.limits.scope_max_runs:
            reasons.append("aggregate_scope_run_limit_exceeded")
        if summary_bytes > self.runtime.limits.scope_max_bytes:
            reasons.append("aggregate_scope_byte_limit_exceeded")
        return {
            "admitted": not reasons,
            "run_count": run_count,
            "ingesting_count": int(row.ingesting_count or 0),
            "summary_bytes": summary_bytes,
            "max_runs": self.runtime.limits.scope_max_runs,
            "max_bytes": self.runtime.limits.scope_max_bytes,
            "reasons": reasons,
        }

    def _inventory_scope_rows(self, db: Session, project_id: uuid.UUID, run_id_list: list[uuid.UUID]) -> list:
        # Admission still accounts for the complete serialized summary. Once
        # admitted, transfer/decode only the two members used by aggregation;
        # diagnostics and other run metadata do not participate in these reads.
        stmt = select(
            ScanRun.id,
            ScanRun.status,
            ScanRun.summary["_inventory_aggregate"].label("inventory_aggregate"),
            ScanRun.summary["items"].label("estimated_items"),
        ).where(*_base_project_filters(project_id))
        if run_id_list:
            stmt = stmt.where(ScanRun.id.in_(run_id_list))
        return [
            (row[0], row[1], {"_inventory_aggregate": row[2], "items": row[3]})
            for row in db.execute(stmt).all()
        ]

    def _inventory_aggregate_scope(self, run_rows: list[object], *, admission: dict | None = None) -> dict:
        aggregates: list[dict] = []
        fallback_run_ids: list[uuid.UUID] = []
        missing_complete = 0
        ingesting = 0
        estimated_fallback_items = 0
        estimate_known = True
        for row in run_rows:
            run_id, raw_status, summary = (row[0], row[1], row[2])
            status_value = raw_status.value if isinstance(raw_status, RunStatus) else str(raw_status)
            aggregate = self._validated_inventory_aggregate(summary)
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
            and len(fallback_run_ids) <= self.runtime.limits.fallback_max_runs
            and (estimated_fallback_items <= self.runtime.limits.fallback_max_items)
        )
        reasons: list[str] = []
        if ingesting:
            reasons.append("runs_ingesting")
        if missing_complete:
            reasons.append("legacy_or_invalid_aggregate")
        if fallback_run_ids and (not fallback_allowed):
            reasons.append("bounded_fallback_exceeded")
        truncated_extensions = sum((1 for aggregate in aggregates if aggregate["extensions_truncated"]))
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
                "max_runs": self.runtime.limits.scope_max_runs,
                "max_bytes": self.runtime.limits.scope_max_bytes,
                "reasons": [],
            },
        }

    def _unavailable_inventory_aggregate_scope(self, admission: dict) -> dict:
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

    def _inventory_coverage(self, scope: dict, *, counts_available: bool, extensions_complete: bool) -> dict:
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
            recovery_hint = "Select at most the supported number of runs, narrow the run scope, or apply the documented run-retention policy."
        return {
            "state": state,
            "aggregate_schema_version": self.runtime.limits.schema_version,
            "aggregate_runs": len(scope["aggregates"]),
            "fallback_runs": len(scope["fallback_run_ids"]) if scope["fallback_allowed"] else 0,
            "missing_aggregate_runs": scope["missing_complete"],
            "ingesting_runs": scope["ingesting"],
            "counts_available": counts_available,
            "extensions_complete": extensions_complete,
            "extension_truncated_runs": scope["truncated_extensions"],
            "estimated_fallback_items": scope["estimated_fallback_items"],
            "fallback_max_runs": self.runtime.limits.fallback_max_runs,
            "fallback_max_items": self.runtime.limits.fallback_max_items,
            "reason_codes": scope["reasons"],
            "scope_admitted": admission["admitted"],
            "scope_runs": admission["run_count"],
            "uninspected_runs": 0 if admission["admitted"] else admission["run_count"],
            "scope_summary_bytes": admission["summary_bytes"],
            "scope_max_runs": admission["max_runs"],
            "scope_max_summary_bytes": admission["max_bytes"],
            "recovery_hint": recovery_hint,
        }

    def _extension_counts_from_aggregates(self, aggregates: list[dict]) -> Counter[str]:
        counts: Counter[str] = Counter()
        for aggregate in aggregates:
            for row in aggregate["extensions"]:
                counts[str(row["ext"])] += int(row["count"])
        return counts

    def _fallback_cardinality_within_bound(self, db: Session, run_ids: list[uuid.UUID]) -> bool:
        if not run_ids:
            return True
        bounded_ids = (
            select(Item.id)
            .where(Item.run_id.in_(run_ids), Item.deleted.is_(False))
            .limit(self.runtime.limits.fallback_max_items + 1)
            .subquery()
        )
        observed = int(db.execute(select(func.count()).select_from(bounded_ids)).scalar_one() or 0)
        return observed <= self.runtime.limits.fallback_max_items

    def _bounded_fallback_items(self, run_ids: list[uuid.UUID], *, name: str):
        return (
            select(Item.name.label("name"), Item.is_dir.label("is_dir"))
            .where(Item.run_id.in_(run_ids), Item.deleted.is_(False))
            .limit(self.runtime.limits.fallback_max_items + 1)
            .cte(name)
        )

    def _disable_unsafe_fallback(self, scope: dict) -> None:
        scope["fallback_allowed"] = False
        if "bounded_fallback_exceeded" not in scope["reasons"]:
            scope["reasons"].append("bounded_fallback_exceeded")

    def stats(self, project_id: uuid.UUID, request: Request, run_ids: str | None, db: Session, auth: AuthContext):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        run_id_list = _parse_run_ids(run_ids)
        scope_runs_stmt = select(ScanRun.id).where(*_base_project_filters(project_id))
        if run_id_list:
            scope_runs_stmt = scope_runs_stmt.where(ScanRun.id.in_(run_id_list))
        scope_admission = self._inventory_scope_admission(db, project_id, run_id_list)
        if scope_admission["admitted"]:
            scope_rows = self._inventory_scope_rows(db, project_id, run_id_list)
            aggregate_scope = self._inventory_aggregate_scope(scope_rows, admission=scope_admission)
        else:
            aggregate_scope = self._unavailable_inventory_aggregate_scope(scope_admission)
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
        aggregate_items = sum((int(aggregate["items"]) for aggregate in aggregate_scope["aggregates"]))
        aggregate_files = sum((int(aggregate["files"]) for aggregate in aggregate_scope["aggregates"]))
        aggregate_directories = sum((int(aggregate["directories"]) for aggregate in aggregate_scope["aggregates"]))
        fallback_run_ids = aggregate_scope["fallback_run_ids"]
        if (
            fallback_run_ids
            and aggregate_scope["fallback_allowed"]
            and (not self._fallback_cardinality_within_bound(db, fallback_run_ids))
        ):
            self._disable_unsafe_fallback(aggregate_scope)
        counts_available = scope_admission["admitted"] and (not fallback_run_ids or aggregate_scope["fallback_allowed"])
        fallback_items = fallback_files = fallback_directories = 0
        if fallback_run_ids and aggregate_scope["fallback_allowed"]:
            bounded_fallback = self._bounded_fallback_items(fallback_run_ids, name="bounded_stats_fallback_items")
            fallback_totals = db.execute(
                select(
                    func.count(),
                    func.count().filter(bounded_fallback.c.is_dir.is_(False)),
                    func.count().filter(bounded_fallback.c.is_dir.is_(True)),
                ).select_from(bounded_fallback)
            ).one()
            observed_fallback_items = int(fallback_totals[0] or 0)
            if observed_fallback_items > self.runtime.limits.fallback_max_items:
                self._disable_unsafe_fallback(aggregate_scope)
                counts_available = False
            else:
                fallback_items = observed_fallback_items
                fallback_files = int(fallback_totals[1] or 0)
                fallback_directories = int(fallback_totals[2] or 0)
        items_total = aggregate_items + fallback_items if counts_available else None
        files_total = aggregate_files + fallback_files if counts_available else None
        directories_total = aggregate_directories + fallback_directories if counts_available else None
        extensions_complete = (
            counts_available and aggregate_scope["truncated_extensions"] == 0 and (aggregate_scope["ingesting"] == 0)
        )
        file_types_count: int | None = None
        if extensions_complete:
            extension_counts = self._extension_counts_from_aggregates(aggregate_scope["aggregates"])
            if fallback_run_ids:
                bounded_extensions = self._bounded_fallback_items(
                    fallback_run_ids, name="bounded_stats_fallback_extensions"
                )
                ext_expr = func.lower(func.substring(bounded_extensions.c.name, "\\.[^.]+$"))
                fallback_extensions = db.execute(
                    select(ext_expr)
                    .select_from(bounded_extensions)
                    .where(bounded_extensions.c.is_dir.is_(False), ext_expr.is_not(None))
                    .group_by(ext_expr)
                    .order_by(ext_expr)
                    .limit(self.runtime.limits.extension_limit + 1)
                ).all()
                if len(fallback_extensions) > self.runtime.limits.extension_limit:
                    extensions_complete = False
                    if "fallback_extension_cardinality_exceeded" not in aggregate_scope["reasons"]:
                        aggregate_scope["reasons"].append("fallback_extension_cardinality_exceeded")
                else:
                    extension_counts.update((str(row[0]) for row in fallback_extensions if row[0]))
            if extensions_complete:
                file_types_count = len(extension_counts)
        coverage = self._inventory_coverage(
            aggregate_scope, counts_available=counts_available, extensions_complete=extensions_complete
        )
        self.runtime.audit_read(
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

    def extensions(
        self, project_id: uuid.UUID, request: Request, run_ids: str | None, limit: int, db: Session, auth: AuthContext
    ):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        run_id_list = _parse_run_ids(run_ids)
        scope_admission = self._inventory_scope_admission(db, project_id, run_id_list)
        if scope_admission["admitted"]:
            scope_rows = self._inventory_scope_rows(db, project_id, run_id_list)
            aggregate_scope = self._inventory_aggregate_scope(scope_rows, admission=scope_admission)
        else:
            aggregate_scope = self._unavailable_inventory_aggregate_scope(scope_admission)
        extension_counts = self._extension_counts_from_aggregates(aggregate_scope["aggregates"])
        fallback_run_ids = aggregate_scope["fallback_run_ids"]
        if (
            fallback_run_ids
            and aggregate_scope["fallback_allowed"]
            and (not self._fallback_cardinality_within_bound(db, fallback_run_ids))
        ):
            self._disable_unsafe_fallback(aggregate_scope)
        fallback_available = scope_admission["admitted"] and (
            not fallback_run_ids or aggregate_scope["fallback_allowed"]
        )
        fallback_extensions_truncated = False
        if fallback_run_ids and aggregate_scope["fallback_allowed"]:
            bounded_extensions = self._bounded_fallback_items(fallback_run_ids, name="bounded_extension_fallback_items")
            ext_expr = func.lower(func.substring(bounded_extensions.c.name, "\\.[^.]+$"))
            rows = db.execute(
                select(ext_expr.label("ext"), func.count().label("count"))
                .select_from(bounded_extensions)
                .where(bounded_extensions.c.is_dir.is_(False), ext_expr.is_not(None))
                .group_by(ext_expr)
                .order_by(func.count().desc(), ext_expr)
                .limit(self.runtime.limits.extension_limit + 1)
            ).all()
            fallback_extensions_truncated = len(rows) > self.runtime.limits.extension_limit
            rows = rows[: self.runtime.limits.extension_limit]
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
            and (aggregate_scope["ingesting"] == 0)
            and (not fallback_extensions_truncated)
        )
        coverage = self._inventory_coverage(
            aggregate_scope, counts_available=fallback_available, extensions_complete=extensions_complete
        )
        self.runtime.audit_read(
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

    def items(
        self,
        project_id: uuid.UUID,
        request: Request,
        q: str | None,
        query_dsl: str | None,
        ext: str | None,
        endpoint: str | None,
        share: str | None,
        path_prefix: str | None,
        provider: str | None,
        resource_type: str | None,
        exposure: str | None,
        source: str | None,
        run_ids: str | None,
        is_dir: bool | None,
        include_deleted: bool,
        limit: int,
        cursor: str | None,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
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
            if normalized and (not normalized.startswith(".")):
                normalized = f".{normalized}"
            ext_expr = func.lower(func.substring(Item.name, "\\.[^.]+$"))
            stmt = stmt.where(ext_expr == normalized)
        if query_groups:
            stmt = _apply_inventory_query_groups(stmt, query_groups, _item_inventory_clause_expression)
        if q and q.strip():
            pattern = f"%{_escape_like(q.strip())}%"
            if self.runtime.get_settings().api_inventory_search_branches:
                stmt = paginated_item_search(
                    stmt, pattern=pattern, cursor=cursor, limit=limit, columns=INVENTORY_ITEM_CURSOR
                )
            else:
                stmt = apply_keyset_pagination(
                    stmt.where(legacy_item_search_predicate(pattern)), INVENTORY_ITEM_CURSOR, cursor, limit
                )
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
        self.runtime.audit_read(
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

    def resources(
        self,
        project_id: uuid.UUID,
        request: Request,
        q: str | None,
        query_dsl: str | None,
        endpoint: str | None,
        access_level: str | None,
        provider: str | None,
        resource_type: str | None,
        exposure: str | None,
        source: str | None,
        run_ids: str | None,
        limit: int,
        cursor: str | None,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        run_id_list = _parse_run_ids(run_ids)
        query_groups = parse_inventory_query(query_dsl)
        item_count_subquery = (
            select(func.count(Item.id))
            .where(Item.run_id == Resource.run_id, Item.resource_id == Resource.id, Item.deleted.is_(False))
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
                    Endpoint.provider_metadata["display_name"].astext.ilike(pattern, escape="\\"),
                    Endpoint.provider_metadata["site_name"].astext.ilike(pattern, escape="\\"),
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
        self.runtime.audit_read(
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

    def endpoints(
        self,
        project_id: uuid.UUID,
        request: Request,
        q: str | None,
        query_dsl: str | None,
        provider: str | None,
        source: str | None,
        run_ids: str | None,
        limit: int,
        cursor: str | None,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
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
            .where(Resource.run_id == Endpoint.run_id, Resource.endpoint_id == Endpoint.id, Item.deleted.is_(False))
            .correlate(Endpoint)
            .scalar_subquery()
        )
        child_provider = _resource_provider_expression(include_endpoint=False)
        inferred_provider_subquery = (
            select(case((func.count(func.distinct(child_provider)) == 1, func.min(child_provider)), else_=None))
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
                    _resource_provider_equals_expression(normalized_provider, include_endpoint=False),
                )
                .correlate(Endpoint)
                .exists()
            )
            stmt = stmt.where(or_(Endpoint.provider == normalized_provider, child_provider_match))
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
                    Endpoint.provider_metadata["display_name"].astext.ilike(pattern, escape="\\"),
                    Endpoint.provider_metadata["site_name"].astext.ilike(pattern, escape="\\"),
                    Endpoint.provider_metadata["web_url"].astext.ilike(pattern, escape="\\"),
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
        self.runtime.audit_read(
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
