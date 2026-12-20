"""Project policy controls; writes require a current administrator session."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bounded_body import BoundedJSONRoute
from app.db import get_db
from app.deps import AuthContext, get_auth_context, require_project_role, require_session_user, require_token_scopes
from app.enums import ProjectRole
from app.policy_contract import apply_overrides, default_configuration
from app.policy_models import ProjectPolicyRevision
from app.services.policy_configuration import (
    configuration_payload,
    current_configuration,
    preview_configuration,
    publish_configuration,
    validated_configuration,
)
from app.token_scopes import SCOPE_READ_FINDINGS

router = APIRouter(prefix="/projects/{project_id}/policy-configuration", tags=["policy configuration"],
                   route_class=BoundedJSONRoute)


class PolicyOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(max_length=120)
    enabled: StrictBool | None = None
    severity: Literal["critical", "high", "medium", "low", "info"] | None = None
    thresholds: dict[str, StrictInt] | None = Field(default=None, max_length=1)


class PolicyChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policies: list[PolicyOverride] = Field(default_factory=list, max_length=7)

    def overrides(self) -> list[dict]:
        return [policy.model_dump(exclude_unset=True) for policy in self.policies]

    @model_validator(mode="after")
    def supported_settings(self):
        apply_overrides(default_configuration(), self.overrides())
        return self


class PolicyUpdate(PolicyChanges):
    expected_revision: int = Field(ge=0, le=2147483646, strict=True)
    note: str = Field(default="", max_length=1000)


class PolicyRollback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, le=2147483646, strict=True)
    target_revision: int = Field(ge=0, le=2147483646, strict=True)
    note: str = Field(default="", max_length=1000)


class PreviewSubject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["run", "comparison"]
    id: uuid.UUID


class PolicyPreview(PolicyChanges):
    subject: PreviewSubject
    limit: int = Field(default=200, ge=1, le=200, strict=True)


@router.get("")
def get_configuration(project_id: uuid.UUID, db: Session = Depends(get_db),
                      auth: AuthContext = Depends(require_token_scopes(SCOPE_READ_FINDINGS))):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    return configuration_payload(*current_configuration(db, project_id))


@router.put("", dependencies=[Depends(require_session_user)])
def update_configuration(project_id: uuid.UUID, payload: PolicyUpdate, db: Session = Depends(get_db),
                         auth: AuthContext = Depends(get_auth_context)):
    result = publish_configuration(db, project_id=project_id, auth=auth, expected_revision=payload.expected_revision,
        policies=payload.overrides(), note=payload.note)
    db.commit()
    return result


@router.get("/history")
def configuration_history(project_id: uuid.UUID, limit: int = Query(default=50, ge=1, le=100),
                          cursor: int | None = Query(default=None, ge=1), db: Session = Depends(get_db),
                          auth: AuthContext = Depends(require_token_scopes(SCOPE_READ_FINDINGS))):
    require_project_role(project_id, ProjectRole.VIEWER, auth, db)
    stmt = select(ProjectPolicyRevision).where(ProjectPolicyRevision.project_id == project_id)
    if cursor is not None:
        stmt = stmt.where(ProjectPolicyRevision.revision < cursor)
    rows = db.execute(stmt.order_by(ProjectPolicyRevision.revision.desc()).limit(limit + 1)).scalars().all()
    items = [{**configuration_payload(validated_configuration(row.configuration, row.configuration_hash), row.revision, row.created_at), "note": row.note,
              "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
              "rollback_revision": row.rollback_revision} for row in rows[:limit]]
    return {"items": items, "next_cursor": str(rows[limit - 1].revision) if len(rows) > limit else None}


@router.post("/rollback", dependencies=[Depends(require_session_user)])
def rollback_configuration(project_id: uuid.UUID, payload: PolicyRollback, db: Session = Depends(get_db),
                           auth: AuthContext = Depends(get_auth_context)):
    result = publish_configuration(db, project_id=project_id, auth=auth, expected_revision=payload.expected_revision,
        policies=[], note=payload.note, rollback_revision=payload.target_revision)
    db.commit()
    return result


@router.post("/preview", dependencies=[Depends(require_session_user)])
def preview(project_id: uuid.UUID, payload: PolicyPreview, db: Session = Depends(get_db),
            auth: AuthContext = Depends(get_auth_context)):
    return preview_configuration(db, project_id=project_id, auth=auth, kind=payload.subject.kind,
        subject_id=payload.subject.id, policies=payload.overrides(), limit=payload.limit)
