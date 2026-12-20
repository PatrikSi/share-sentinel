"""Project-admin notification configuration and safe delivery recovery."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.bounded_body import BoundedJSONRoute
from app.config import get_settings
from app.db import get_db
from app.deps import AuthContext, get_auth_context, require_project_role, require_session_user, revalidate_auth_context
from app.enums import ProjectRole
from app.locking import lock_project_admin_guard
from app.models import Project, ProjectMember, RefreshToken, User
from app.notification_models import (
    NotificationDelivery,
    NotificationDestination,
    NotificationEvent,
    NotificationRuntime,
)
from app.rate_limit import RateLimiter
from app.services.audit import write_audit_event
from app.services.notification_queue import MAX_EVENT_AGE, utc
from app.services.notification_transport import DeliveryError, encrypt, keyring, target_hint

router = APIRouter(
    prefix="/projects/{project_id}/notifications", tags=["notifications"], dependencies=[Depends(require_session_user)],
    route_class=BoundedJSONRoute,
)
rate_limiter = RateLimiter()


class DestinationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=120)
    kind: Literal["webhook", "email"]
    target: SecretStr = Field(min_length=3, max_length=2048)

    @field_validator("label")
    @classmethod
    def safe_label(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Label must contain visible text without control characters")
        return value


class DestinationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    label: str | None = Field(default=None, min_length=1, max_length=120)
    target: SecretStr | None = Field(default=None, min_length=3, max_length=2048)
    enabled: bool | None = None
    rotate_secret: bool = False

    @field_validator("label")
    @classmethod
    def safe_label(cls, value: str | None) -> str | None:
        return DestinationIn.safe_label(value) if value is not None else None


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)


def fail(code: str, message: str, status_code: int = 400) -> None:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


def authorize(project_id: uuid.UUID, auth: AuthContext, db: Session) -> None:
    require_project_role(project_id, ProjectRole.ADMIN, auth, db)
    if auth.token_id is not None:
        fail("SESSION_REQUIRED", "Sign in to manage notifications.", 403)


def check_rate(request: Request, project_id: uuid.UUID, auth: AuthContext) -> None:
    rate_limiter.check(
        request,
        scope="notification_management",
        limit=30,
        window_seconds=60,
        actor_key=f"{project_id}:{auth.user_id}",
        fail_open=False,
    )


def lock_actor(db: Session, project_id: uuid.UUID, auth: AuthContext) -> None:
    # Match the existing project-admin guard and session-revocation row locks.
    # Refresh the identity map after waiting so a concurrent revocation wins.
    lock_project_admin_guard(db, project_id)
    db.execute(select(User.id).where(User.id == auth.user_id).with_for_update()).scalar_one_or_none()
    if auth.session_id is not None:
        db.execute(
            select(RefreshToken.id).where(RefreshToken.id == auth.session_id).with_for_update()
        ).scalar_one_or_none()
    db.execute(
        select(ProjectMember.user_id)
        .where(ProjectMember.project_id == project_id, ProjectMember.user_id == auth.user_id)
        .with_for_update()
    ).scalar_one_or_none()
    db.expire_all()
    revalidate_auth_context(auth, db)
    authorize(project_id, auth, db)


def public_destination(row: NotificationDestination) -> dict:
    return {
        "id": row.id,
        "label": row.label,
        "kind": row.kind,
        "target_hint": row.target_hint,
        "enabled": row.enabled,
        "revision": row.revision,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def protected_target(kind: str, target: str) -> tuple[str, str]:
    settings = get_settings()
    try:
        hint = target_hint(kind, target, settings)
        return encrypt(target, settings), hint
    except DeliveryError as exc:
        messages = {
            "NOTIFICATIONS_NOT_CONFIGURED": "An operator must configure notification encryption first.",
            "WEBHOOK_HOST_NOT_ALLOWED": "The webhook authority must appear in the operator's approved host list.",
            "EMAIL_DOMAIN_NOT_ALLOWED": "The recipient domain must appear in the operator's approved email domain list.",
        }
        fail(
            exc.code,
            messages.get(exc.code, "Enter a valid approved destination without credentials in the URL."),
            503 if exc.code == "NOTIFICATIONS_NOT_CONFIGURED" else 400,
        )


def audit(
    db: Session, project_id: uuid.UUID, auth: AuthContext, action: str, object_id: uuid.UUID, revision: int
) -> None:
    write_audit_event(
        db,
        action,
        "notification",
        str(object_id),
        actor_user_id=auth.user_id,
        project_id=project_id,
        metadata={"revision": revision},
    )


@router.get("/status")
def notification_status(
    project_id: uuid.UUID, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
):
    authorize(project_id, auth, db)
    settings = get_settings()
    try:
        keyring(settings)
        configured = True
    except DeliveryError:
        configured = False
    heartbeat = db.execute(
        select(NotificationRuntime.heartbeat_at).where(NotificationRuntime.name == "clock")
    ).scalar_one_or_none()
    counts = dict(
        db.execute(
            select(NotificationDelivery.state, func.count())
            .where(NotificationDelivery.project_id == project_id)
            .group_by(NotificationDelivery.state)
        ).all()
    )
    return {
        "encryption_configured": configured,
        "webhook_configured": bool(settings.notification_webhook_allowed_hosts.strip()),
        "email_configured": bool(
            settings.notification_smtp_host
            and settings.notification_smtp_from
            and settings.notification_email_allowed_domains
        ),
        "dispatcher_last_seen_at": heartbeat,
        "dispatcher_healthy": bool(heartbeat and utc(heartbeat) > datetime.now(tz=UTC) - timedelta(seconds=180)),
        "history_days": settings.notification_history_days,
        "delivery_counts": counts,
        "semantics": "at_least_once",
        "max_event_age_days": MAX_EVENT_AGE.days,
    }


@router.get("/destinations")
def list_destinations(
    project_id: uuid.UUID, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
):
    authorize(project_id, auth, db)
    rows = (
        db.execute(
            select(NotificationDestination)
            .where(NotificationDestination.project_id == project_id)
            .order_by(NotificationDestination.created_at, NotificationDestination.id)
            .limit(20)
        )
        .scalars()
        .all()
    )
    return {"items": [public_destination(row) for row in rows], "limit": 20}


@router.post("/destinations", status_code=201)
def create_destination(
    project_id: uuid.UUID,
    body: DestinationIn,
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    authorize(project_id, auth, db)
    check_rate(request, project_id, auth)
    lock_actor(db, project_id, auth)
    # Serialize the count/insert with every other destination mutation in this project.
    db.execute(select(Project.id).where(Project.id == project_id).with_for_update()).scalar_one()
    count = db.execute(
        select(func.count())
        .select_from(NotificationDestination)
        .where(NotificationDestination.project_id == project_id)
    ).scalar_one()
    if count >= 20:
        fail("DESTINATION_LIMIT", "This project already has 20 destinations. Reuse an existing destination.", 409)
    ciphertext, hint = protected_target(body.kind, body.target.get_secret_value())
    signing_secret = secrets.token_urlsafe(32) if body.kind == "webhook" else None
    now = datetime.now(tz=UTC)
    destination = NotificationDestination(
        id=uuid.uuid4(),
        project_id=project_id,
        label=body.label,
        kind=body.kind,
        target_ciphertext=ciphertext,
        target_hint=hint,
        enabled=True,
        revision=1,
        secret_ciphertext=encrypt(signing_secret, get_settings()) if signing_secret else None,
        created_at=now,
        updated_at=now,
    )
    db.add(destination)
    audit(db, project_id, auth, "NOTIFICATION_DESTINATION_CREATED", destination.id, 1)
    db.commit()
    return {**public_destination(destination), "signing_secret": signing_secret}


@router.patch("/destinations/{destination_id}")
def update_destination(
    project_id: uuid.UUID,
    destination_id: uuid.UUID,
    body: DestinationUpdate,
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    authorize(project_id, auth, db)
    check_rate(request, project_id, auth)
    lock_actor(db, project_id, auth)
    db.execute(select(Project.id).where(Project.id == project_id).with_for_update()).scalar_one()
    destination = db.execute(
        select(NotificationDestination)
        .where(NotificationDestination.id == destination_id, NotificationDestination.project_id == project_id)
        .with_for_update()
    ).scalar_one_or_none()
    if destination is None:
        fail("DESTINATION_NOT_FOUND", "Destination not found in this project.", 404)
    if destination.revision != body.expected_revision:
        fail("REVISION_CONFLICT", "This destination changed. Reload it before saving.", 409)
    if not any((body.label is not None, body.target is not None, body.enabled is not None, body.rotate_secret)):
        fail("NO_CHANGES", "Select a destination change to save.")
    if body.rotate_secret and destination.kind != "webhook":
        fail("ROTATION_NOT_APPLICABLE", "Only webhooks have a signing secret.")
    if body.label is not None:
        destination.label = body.label
    if body.target is not None:
        destination.target_ciphertext, destination.target_hint = protected_target(
            destination.kind, body.target.get_secret_value()
        )
    if body.enabled is not None:
        destination.enabled = body.enabled
    signing_secret = secrets.token_urlsafe(32) if body.rotate_secret else None
    if signing_secret:
        try:
            destination.secret_ciphertext = encrypt(signing_secret, get_settings())
        except DeliveryError:
            fail("NOTIFICATIONS_NOT_CONFIGURED", "An operator must configure notification encryption first.", 503)
    destination.revision += 1
    destination.updated_at = datetime.now(tz=UTC)
    # In-flight network sends may already have reached the recipient; this cancels queued/retry work.
    db.execute(
        update(NotificationDelivery)
        .where(
            NotificationDelivery.destination_id == destination.id,
            NotificationDelivery.project_id == project_id,
            NotificationDelivery.state.in_(["pending", "retry"]),
        )
        .values(
            state="cancelled",
            last_error_code="DESTINATION_CHANGED",
            finished_at=destination.updated_at,
            revision=NotificationDelivery.revision + 1,
        )
    )
    audit(db, project_id, auth, "NOTIFICATION_DESTINATION_UPDATED", destination.id, destination.revision)
    db.commit()
    return {**public_destination(destination), "signing_secret": signing_secret}


@router.get("/deliveries")
def list_deliveries(
    project_id: uuid.UUID,
    state: Literal["pending", "leased", "retry", "delivered", "dead", "cancelled"] | None = None,
    cursor: uuid.UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    authorize(project_id, auth, db)
    query = (
        select(NotificationDelivery, NotificationEvent.kind, NotificationDestination.label)
        .join(NotificationEvent, NotificationEvent.id == NotificationDelivery.event_id)
        .join(NotificationDestination, NotificationDestination.id == NotificationDelivery.destination_id)
        .where(NotificationDelivery.project_id == project_id)
    )
    if state is not None:
        query = query.where(NotificationDelivery.state == state)
    if cursor is not None:
        anchor = db.execute(
            select(NotificationDelivery.id, NotificationDelivery.created_at, NotificationDelivery.state).where(
                NotificationDelivery.id == cursor, NotificationDelivery.project_id == project_id
            )
        ).one_or_none()
        if anchor is None or (state is not None and anchor.state != state):
            fail(
                "INVALID_DELIVERY_CURSOR",
                "The delivery cursor expired or belongs to a different filter. Reload the list.",
            )
        query = query.where(
            or_(
                NotificationDelivery.created_at < anchor.created_at,
                and_(NotificationDelivery.created_at == anchor.created_at, NotificationDelivery.id < anchor.id),
            )
        )
    rows = db.execute(
        query.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc()).limit(limit + 1)
    ).all()
    items = [
        {
            "id": row.id,
            "event_id": row.event_id,
            "destination_id": row.destination_id,
            "destination_label": label,
            "kind": kind,
            "state": row.state,
            "attempts": row.attempts,
            "redrives": row.redrives,
            "revision": row.revision,
            "next_attempt_at": row.next_attempt_at,
            "last_error_code": row.last_error_code,
            "created_at": row.created_at,
            "finished_at": row.finished_at,
        }
        for row, kind, label in rows[:limit]
    ]
    return {"items": items, "next_cursor": str(rows[limit - 1][0].id) if len(rows) > limit else None}


@router.post("/deliveries/{delivery_id}/redrive")
def redrive_delivery(
    project_id: uuid.UUID,
    delivery_id: uuid.UUID,
    body: RevisionIn,
    request: Request,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    authorize(project_id, auth, db)
    check_rate(request, project_id, auth)
    lock_actor(db, project_id, auth)
    delivery = db.execute(
        select(NotificationDelivery)
        .where(NotificationDelivery.id == delivery_id, NotificationDelivery.project_id == project_id)
        .with_for_update()
    ).scalar_one_or_none()
    if delivery is None:
        fail("DELIVERY_NOT_FOUND", "Delivery not found in this project.", 404)
    if delivery.revision != body.expected_revision:
        fail("REVISION_CONFLICT", "The delivery changed. Reload it before retrying.", 409)
    event = db.get(NotificationEvent, delivery.event_id)
    destination = db.get(NotificationDestination, delivery.destination_id)
    now = datetime.now(tz=UTC)
    if delivery.state != "dead" or delivery.redrives >= 2:
        fail("REDRIVE_UNAVAILABLE", "Only failed deliveries with a remaining retry budget can be retried.", 409)
    if (
        not destination
        or not destination.enabled
        or destination.revision != delivery.destination_revision
        or not event
        or now - utc(event.occurred_at) > MAX_EVENT_AGE
    ):
        fail("REDRIVE_STALE", "This event or destination changed. A historical delivery cannot be redirected.", 409)
    delivery.redrives += 1
    delivery.revision += 1
    delivery.state, delivery.next_attempt_at = "retry", now
    delivery.finished_at, delivery.last_error_code = None, None
    audit(db, project_id, auth, "NOTIFICATION_DELIVERY_REDRIVEN", delivery.id, delivery.revision)
    db.commit()
    return {"id": delivery.id, "state": delivery.state, "revision": delivery.revision, "redrives": delivery.redrives}
