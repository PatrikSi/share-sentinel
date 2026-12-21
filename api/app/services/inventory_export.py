"""Inventory CSV selection, bounded batches and response-owned lease cleanup.

This owner preserves the live high-watermark contract, per-batch current
identity checks, terminal audit, cancellation-safe close and lease loss fencing.
The router supplies explicit storage/auth/audit/admission callbacks.
"""

import asyncio
import csv
import io
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum

from fastapi import HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app.config import Settings
from app.csv_utils import spreadsheet_safe_csv_value
from app.deps import AuthContext, require_token_scopes
from app.enums import ProjectRole
from app.models import ApiToken, Endpoint, Item, Project, Resource, User
from app.rate_limit import RateLimiter
from app.safe_logging import log_safe_exception
from app.services.access_evidence import build_access_evidence_summary
from app.services.admission import AdmissionBackendUnavailable, LeaseAdmission
from app.services.inventory_queries import _inventory_export_statement, _parse_run_ids
from app.services.inventory_query import InventoryQueryClause, parse_inventory_query
from app.share_types import share_type_from_resource_type
from app.token_scopes import SCOPE_READ_INVENTORY

logger = logging.getLogger("share_sentinel.inventory")

INVENTORY_EXPORT_BATCH_SIZE = 100
INVENTORY_EXPORT_CHUNK_BYTES = 256 * 1024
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


@dataclass(frozen=True)
class InventoryExportRuntime:
    session_factory: Callable[[], Session]
    get_settings: Callable[[], Settings]
    require_project_role: Callable[..., ProjectRole]
    revalidate_auth_context: Callable[[AuthContext, Session], AuthContext]
    write_audit_event: Callable[..., None]
    request_meta: Callable[[Request], dict]
    audit_read: Callable[..., None]
    rate_limiter: RateLimiter
    admission: LeaseAdmission
    batch_size: int
    chunk_bytes: int
    export_batch: Callable[..., list]
    load_batch: Callable[..., list]
    terminal_audit: Callable[..., None]
    check_rate_limit: Callable[[Request, AuthContext], None]
    stream: Callable[..., Iterator[bytes]]
    response_factory: Callable[..., StreamingResponse]


class InventoryExportService:
    def __init__(self, runtime: InventoryExportRuntime):
        self.runtime = runtime

    def batch(
        self,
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
        effective_batch_size = batch_size or self.runtime.batch_size
        stmt = _inventory_export_statement(project_id, tab, run_ids, query_groups, include_deleted=include_deleted)
        id_column = _inventory_export_id_column(tab)
        if high_watermark is not None:
            stmt = stmt.where(id_column <= high_watermark)
        if after_id is not None:
            stmt = stmt.where(id_column < after_id)
        return db.execute(stmt.limit(effective_batch_size)).all()

    def load_batch(
        self,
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
        batch_db = self.runtime.session_factory()
        try:
            current_auth = self.runtime.revalidate_auth_context(auth, batch_db)
            require_token_scopes(SCOPE_READ_INVENTORY)(current_auth)
            self.runtime.require_project_role(project_id, ProjectRole.VIEWER, current_auth, batch_db)
            return self.runtime.export_batch(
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

    def record_terminal(
        self,
        *,
        action: str,
        project_id: uuid.UUID,
        auth: AuthContext,
        audit_attribution: dict | None = None,
        request_metadata: dict,
        metadata: dict,
    ) -> None:
        audit_db = self.runtime.session_factory()
        try:
            durable_attribution = audit_attribution or {
                "actor_user_ref": auth.user_id,
                "actor_token_ref": auth.token_id,
                "project_ref": project_id,
            }
            self.runtime.write_audit_event(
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

    def check_rate_limit(self, request: Request, auth: AuthContext) -> None:
        settings = self.runtime.get_settings()
        actor_key = str(auth.token_id or auth.user_id or "anonymous")
        self.runtime.rate_limiter.check(
            request,
            "inventory_export",
            limit=settings.api_inventory_export_rate_limit,
            window_seconds=settings.api_inventory_export_rate_window_seconds,
            actor_key=f"inventory-export:{actor_key}",
        )

    def record_first_failure(
        self, db: Session, request: Request, auth: AuthContext, project_id: uuid.UUID, *, metadata: dict
    ) -> None:
        try:
            db.rollback()
        except Exception as exc:
            log_safe_exception(logger, "inventory_export_first_batch_rollback_failed", exc)
        try:
            self.runtime.audit_read(
                db, request, auth, project_id, action="PROJECT_INVENTORY_CSV_EXPORT_FAILED", metadata=metadata
            )
            db.commit()
        except Exception as audit_error:
            try:
                db.rollback()
            except Exception as rollback_error:
                log_safe_exception(logger, "inventory_export_first_batch_audit_rollback_failed", rollback_error)
            log_safe_exception(logger, "inventory_export_first_batch_audit_failed", audit_error)

    def stream(
        self,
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
                ensure_lease()

        try:
            ensure_lease()
            if batch:
                row_count += len(batch)
                batch_count += 1
            yield from checked_chunks(
                _inventory_csv_chunks(tab, batch, include_header=True, max_chunk_bytes=self.runtime.chunk_bytes)
            )
            while len(batch) == self.runtime.batch_size:
                ensure_lease()
                last_id = int(batch[-1].id)
                batch = self.runtime.load_batch(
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
                yield from checked_chunks(_inventory_csv_chunks(tab, batch, max_chunk_bytes=self.runtime.chunk_bytes))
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
                "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
            }
            if failure_type:
                terminal_metadata["failure_type"] = failure_type
            if failure_type == _InventoryExportLeaseLost.__name__:
                terminal_metadata["failure_code"] = "INVENTORY_EXPORT_LEASE_LOST"
            self.runtime.terminal_audit(
                action=f"PROJECT_INVENTORY_CSV_EXPORT_{outcome.upper()}",
                project_id=project_id,
                auth=auth,
                audit_attribution=audit_attribution,
                request_metadata=request_metadata,
                metadata=terminal_metadata,
            )

    def response(
        self,
        project_id: uuid.UUID,
        request: Request,
        tab: str,
        query_dsl: str | None,
        run_ids: str | None,
        include_deleted: bool,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        run_id_list = _parse_run_ids(run_ids)
        query_groups = parse_inventory_query(query_dsl)
        effective_include_deleted = include_deleted if tab == "items" else False
        self.runtime.check_rate_limit(request, auth)
        export_id = str(uuid.uuid4())
        try:
            export_lease = self.runtime.admission.acquire(export_id)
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
        slot_handed_to_stream = False
        sync_stream: Iterator[bytes] | None = None
        try:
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
                "batch_size": self.runtime.batch_size,
                "max_chunk_bytes": self.runtime.chunk_bytes,
                "consistency": "high_watermark_bounded_live_non_snapshot",
            }
            try:
                first_batch = self.runtime.export_batch(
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
                self.runtime.audit_read(
                    db,
                    request,
                    auth,
                    project_id,
                    action="PROJECT_INVENTORY_CSV_EXPORT_STARTED",
                    metadata={**scope_metadata, "export_id": export_id, "result_count": 0},
                )
                db.commit()
            except Exception as exc:
                self.record_first_failure(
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
            sync_stream = self.runtime.stream(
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
                request_metadata=self.runtime.request_meta(request),
                scope_metadata=scope_metadata,
                lease_lost_event=lease_lost_event,
            )
            has_initial_chunk, initial_chunk = _next_inventory_csv_chunk(sync_stream)
            if not has_initial_chunk or initial_chunk is None:
                raise RuntimeError("inventory CSV stream did not produce a header")
            filename = f"share-sentinel-inventory-{tab}-{project_id}.csv"
            response = self.runtime.response_factory(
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
