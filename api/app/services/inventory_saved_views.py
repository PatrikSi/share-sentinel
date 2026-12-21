"""Bounded shared-view storage, revisions and authorization publication.

The router owns transport dependencies; this service owns storage admission,
project cardinality, optimistic revisions and the audit/commit boundary.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException, Request, status
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import Settings
from app.deps import AuthContext
from app.enums import ProjectRole
from app.models import SavedInvestigation
from app.schemas import (
    MAX_SAVED_INVESTIGATION_DEFINITION_BYTES,
    SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
    SavedInvestigationIn,
    SavedInvestigationOut,
    SavedInvestigationUpdateIn,
    saved_investigation_definition_encoded_bytes,
    validate_saved_investigation_definition,
)
from app.token_scopes import SCOPE_READ_INVENTORY

SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES = 16 * 1024


@dataclass(frozen=True)
class SavedViewRuntime:
    get_settings: Callable[[], Settings]
    require_project_role: Callable[..., ProjectRole]
    lock_project_mutation_actor: Callable[..., AuthContext]
    advisory_xact_lock: Callable[..., None]
    write_audit_event: Callable[..., None]
    request_meta: Callable[[Request], dict]
    audit_read: Callable[..., None]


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
            unavailable_reason = "trusted_definition_invalid" if trusted else "legacy_definition_invalid"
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
        **{key: value for key, value in definition_admission.items() if key != "definition_encoded_bytes"},
        "created_at": getattr(row, "created_at"),
        "updated_at": getattr(row, "updated_at"),
    }


def _saved_investigation_definition_expressions():
    trusted = and_(
        SavedInvestigation.definition_schema_version == SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION,
        SavedInvestigation.definition_size_bytes >= 0,
        SavedInvestigation.definition_size_bytes <= MAX_SAVED_INVESTIGATION_DEFINITION_BYTES,
    )
    legacy_safe = and_(
        SavedInvestigation.definition_schema_version.is_(None),
        SavedInvestigation.definition_size_bytes.is_(None),
        func.pg_column_compression(SavedInvestigation.definition_json).is_(None),
        func.pg_column_size(SavedInvestigation.definition_json) <= SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES,
    )
    admitted_definition = case(
        (or_(trusted, legacy_safe), SavedInvestigation.definition_json),
        else_=None,
    ).label("definition")
    return trusted, legacy_safe, admitted_definition


class SavedInvestigationService:
    def __init__(self, runtime: SavedViewRuntime):
        self.runtime = runtime

    def list(self, project_id: uuid.UUID, request: Request, db: Session, auth: AuthContext):
        self.runtime.require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        settings = self.runtime.get_settings()
        _trusted_definition, legacy_safe_definition, admitted_definition = _saved_investigation_definition_expressions()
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
                SavedInvestigation.updated_at.desc(), SavedInvestigation.created_at.desc(), SavedInvestigation.id.desc()
            )
            .limit(settings.api_saved_investigations_max_per_project + 1)
        ).all()
        truncated = len(investigations) > settings.api_saved_investigations_max_per_project
        investigations = investigations[: settings.api_saved_investigations_max_per_project]
        response_items = [_saved_investigation_list_out(row) for row in investigations]
        unavailable_definitions = sum((1 for item in response_items if not item["definition_available"]))
        self.runtime.audit_read(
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

    def create(
        self, project_id: uuid.UUID, payload: SavedInvestigationIn, request: Request, db: Session, auth: AuthContext
    ):
        self.runtime.require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
        settings = self.runtime.get_settings()
        self.runtime.advisory_xact_lock(db, "share-sentinel", f"saved-investigations:{project_id}")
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
                    "message": "This project has reached its saved-investigation limit. Delete an existing saved investigation before creating another.",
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
        auth = self.runtime.lock_project_mutation_actor(
            auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY
        )
        self.runtime.write_audit_event(
            db,
            action="PROJECT_INVESTIGATION_CREATED",
            object_type="project_inventory",
            object_id=str(investigation.id),
            actor_user_id=auth.user_id,
            actor_token_id=auth.token_id,
            project_id=project_id,
            metadata={
                **self.runtime.request_meta(request),
                "name": investigation.name,
                "target_tab": investigation.target_tab,
            },
        )
        db.commit()
        db.refresh(investigation)
        return _saved_investigation_out(investigation)

    def update(
        self,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        payload: SavedInvestigationUpdateIn,
        request: Request,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
        _trusted_definition, legacy_safe_definition, admitted_definition = _saved_investigation_definition_expressions()
        investigation_metadata = db.execute(
            select(
                SavedInvestigation.id,
                SavedInvestigation.definition_schema_version,
                SavedInvestigation.definition_size_bytes,
                admitted_definition,
                legacy_safe_definition.label("legacy_safe_candidate"),
                SavedInvestigation.updated_at,
            )
            .where(SavedInvestigation.id == investigation_id, SavedInvestigation.project_id == project_id)
            .with_for_update()
        ).one_or_none()
        if investigation_metadata is None:
            raise HTTPException(status_code=404, detail="investigation not found")
        if investigation_metadata.updated_at != payload.expected_updated_at:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SAVED_INVESTIGATION_STALE",
                    "message": "This saved view changed after it was loaded. Reload the shared-view list, review the current definition, and retry your preserved draft.",
                    "current_updated_at": investigation_metadata.updated_at.isoformat(),
                },
            )
        definition_replacement = payload.definition is not None
        existing_definition_admission = _saved_investigation_definition_admission(investigation_metadata)
        if not existing_definition_admission["definition_available"] and (not definition_replacement):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SAVED_INVESTIGATION_DEFINITION_REPLACEMENT_REQUIRED",
                    "message": "This legacy saved view has no trusted bounded definition. Replace its definition in the same update or delete the view.",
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
            update_values["definition_schema_version"] = SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION
            update_values["definition_size_bytes"] = saved_investigation_definition_encoded_bytes(payload.definition)
        elif existing_definition_admission["definition_trust_state"] == "legacy_safe":
            update_values["definition_schema_version"] = SAVED_INVESTIGATION_DEFINITION_SCHEMA_VERSION
            update_values["definition_size_bytes"] = existing_definition_admission["definition_encoded_bytes"]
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
                .where(SavedInvestigation.id == investigation_id, SavedInvestigation.project_id == project_id)
                .values(**update_values)
                .returning(*response_columns)
            ).one()
        else:
            investigation = db.execute(
                select(*response_columns).where(
                    SavedInvestigation.id == investigation_id, SavedInvestigation.project_id == project_id
                )
            ).one()
        response_payload = _saved_investigation_list_out(investigation)
        auth = self.runtime.lock_project_mutation_actor(
            auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY
        )
        self.runtime.write_audit_event(
            db,
            action="PROJECT_INVESTIGATION_UPDATED",
            object_type="project_inventory",
            object_id=str(investigation_id),
            actor_user_id=auth.user_id,
            actor_token_id=auth.token_id,
            project_id=project_id,
            metadata={
                **self.runtime.request_meta(request),
                "name": investigation.name,
                "target_tab": investigation.target_tab,
                "definition_replaced": definition_replacement,
            },
        )
        db.commit()
        return response_payload

    def delete(
        self,
        project_id: uuid.UUID,
        investigation_id: uuid.UUID,
        request: Request,
        expected_updated_at: datetime,
        db: Session,
        auth: AuthContext,
    ):
        self.runtime.require_project_role(project_id, ProjectRole.OPERATOR, auth, db)
        if expected_updated_at.tzinfo is None or expected_updated_at.utcoffset() is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="expected_updated_at must include a timezone"
            )
        investigation_metadata = db.execute(
            select(SavedInvestigation.id, SavedInvestigation.updated_at)
            .where(SavedInvestigation.id == investigation_id, SavedInvestigation.project_id == project_id)
            .with_for_update()
        ).one_or_none()
        if investigation_metadata is None:
            raise HTTPException(status_code=404, detail="investigation not found")
        if investigation_metadata.updated_at != expected_updated_at:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "SAVED_INVESTIGATION_STALE",
                    "message": "This saved view changed after it was loaded. Reload the shared-view list before deleting it.",
                    "current_updated_at": investigation_metadata.updated_at.isoformat(),
                },
            )
        deleted_id = db.execute(
            delete(SavedInvestigation)
            .where(SavedInvestigation.id == investigation_id, SavedInvestigation.project_id == project_id)
            .returning(SavedInvestigation.id)
        ).scalar_one_or_none()
        if deleted_id is None:
            raise HTTPException(status_code=404, detail="investigation not found")
        auth = self.runtime.lock_project_mutation_actor(
            auth, db, project_id, ProjectRole.OPERATOR, SCOPE_READ_INVENTORY
        )
        self.runtime.write_audit_event(
            db,
            action="PROJECT_INVESTIGATION_DELETED",
            object_type="project_inventory",
            object_id=str(investigation_id),
            actor_user_id=auth.user_id,
            actor_token_id=auth.token_id,
            project_id=project_id,
            metadata=self.runtime.request_meta(request),
        )
        db.commit()
        return {"ok": True}
