"""Transactional fan-out, clock evaluation, leasing and bounded at-least-once delivery."""

from __future__ import annotations

import random
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import CollectionSource, Finding
from app.notification_models import (
    NotificationDelivery,
    NotificationDestination,
    NotificationEvent,
    NotificationRateBucket,
    NotificationRuntime,
)
from app.services.notification_transport import DeliveryError, decrypt, send_email, send_webhook

LEASE_SECONDS = 60
ATTEMPTS_PER_CYCLE = 8
MAX_EVENT_AGE = timedelta(days=7)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def enqueue(db: Session, *, project_id: uuid.UUID, event_key: str, kind: str, payload: dict, now: datetime) -> None:
    db.execute(
        insert(NotificationEvent)
        .values(
            id=uuid.uuid4(), project_id=project_id, event_key=event_key, kind=kind, payload=payload, occurred_at=now
        )
        .on_conflict_do_nothing(index_elements=["project_id", "event_key"])
    )


def evaluate_clock(db: Session, now: datetime, *, batch_size: int = 200) -> int:
    """Scan bounded pages even when no new scans/findings arrive. Durable cursors wrap."""
    batch_size = max(1, min(500, batch_size))
    db.execute(insert(NotificationRuntime).values(name="clock", heartbeat_at=now).on_conflict_do_nothing())
    state = db.execute(
        select(NotificationRuntime).where(NotificationRuntime.name == "clock").with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if state is None:
        return 0
    source_query = (
        select(
            CollectionSource.id,
            CollectionSource.project_id,
            CollectionSource.enabled,
            CollectionSource.expected_interval_seconds,
            CollectionSource.last_success_at,
            CollectionSource.created_at,
        )
        .order_by(CollectionSource.id)
        .limit(batch_size)
    )
    if state.source_cursor is not None:
        source_query = source_query.where(CollectionSource.id > state.source_cursor)
    sources = db.execute(source_query).all()
    for source in sources:
        if not source.enabled or source.expected_interval_seconds is None:
            continue
        reference = utc(source.last_success_at or source.created_at)
        deadline = reference + timedelta(seconds=max(900, source.expected_interval_seconds * 2))
        if now > deadline:
            enqueue(
                db,
                project_id=source.project_id,
                event_key=f"source:{source.id}:overdue:{deadline.isoformat()}",
                kind="source_overdue",
                payload={
                    "source_id": str(source.id),
                    "deadline": deadline.isoformat(),
                    "never_collected": source.last_success_at is None,
                },
                now=now,
            )
    state.source_cursor = sources[-1].id if len(sources) == batch_size else None
    finding_query = (
        select(Finding.id, Finding.project_id, Finding.accepted_risk_expires_at)
        .where(Finding.status == "accepted_risk", Finding.accepted_risk_expires_at.is_not(None))
        .order_by(Finding.id)
        .limit(batch_size)
    )
    if state.finding_cursor is not None:
        finding_query = finding_query.where(Finding.id > state.finding_cursor)
    findings = db.execute(finding_query).all()
    for finding in findings:
        deadline = utc(finding.accepted_risk_expires_at)
        if deadline > now + timedelta(hours=24):
            continue
        kind = "accepted_risk_expired" if deadline <= now else "accepted_risk_expiring"
        enqueue(
            db,
            project_id=finding.project_id,
            event_key=f"risk:{finding.id}:{kind}:{deadline.isoformat()}",
            kind=kind,
            payload={"finding_id": str(finding.id), "deadline": deadline.isoformat()},
            now=now,
        )
    state.finding_cursor = findings[-1].id if len(findings) == batch_size else None
    state.heartbeat_at = now
    return len(sources) + len(findings)


def expand_events(db: Session, now: datetime, *, batch_size: int = 100) -> int:
    events = (
        db.execute(
            select(NotificationEvent)
            .where(NotificationEvent.expanded_at.is_(None))
            .order_by(NotificationEvent.occurred_at, NotificationEvent.id)
            .limit(max(1, min(100, batch_size)))
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    for event in events:
        if now - utc(event.occurred_at) <= MAX_EVENT_AGE:
            destinations = (
                db.execute(
                    select(NotificationDestination)
                    .where(
                        NotificationDestination.project_id == event.project_id,
                        NotificationDestination.enabled.is_(True),
                        NotificationDestination.updated_at <= event.occurred_at,
                    )
                    .order_by(NotificationDestination.id)
                    .limit(20)
                )
                .scalars()
                .all()
            )
            for destination in destinations:
                db.execute(
                    insert(NotificationDelivery)
                    .values(
                        id=uuid.uuid4(),
                        project_id=event.project_id,
                        event_id=event.id,
                        destination_id=destination.id,
                        destination_revision=destination.revision,
                        created_at=now,
                        next_attempt_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=["event_id", "destination_id"])
                )
        event.expanded_at = now
    return len(events)


def claim_delivery(db: Session, now: datetime) -> tuple[uuid.UUID, uuid.UUID] | None:
    # One row at a time bounds in-flight work to the number of dispatcher processes.
    delivery = db.execute(
        select(NotificationDelivery)
        .where(
            or_(
                and_(NotificationDelivery.state.in_(["pending", "retry"]), NotificationDelivery.next_attempt_at <= now),
                and_(NotificationDelivery.state == "leased", NotificationDelivery.lease_until <= now),
            ),
            NotificationDelivery.attempts < (NotificationDelivery.redrives + 1) * ATTEMPTS_PER_CYCLE,
        )
        .order_by(NotificationDelivery.next_attempt_at, NotificationDelivery.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if delivery is None:
        return None
    window = now.replace(second=0, microsecond=0)
    buckets = []
    for key, limit in ((f"project:{delivery.project_id}", 60), (f"destination:{delivery.destination_id}", 10)):
        db.execute(
            insert(NotificationRateBucket).values(bucket_key=key, window_start=window, used=0).on_conflict_do_nothing()
        )
        bucket = db.execute(
            select(NotificationRateBucket)
            .where(NotificationRateBucket.bucket_key == key, NotificationRateBucket.window_start == window)
            .with_for_update()
        ).scalar_one()
        buckets.append((bucket, limit))
    if any(bucket.used >= limit for bucket, limit in buckets):
        delivery.state, delivery.lease_token, delivery.lease_until = "retry", None, None
        delivery.next_attempt_at = window + timedelta(minutes=1)
        delivery.revision += 1
        return None
    for bucket, _ in buckets:
        bucket.used += 1
    lease = uuid.uuid4()
    delivery.state, delivery.lease_token = "leased", lease
    delivery.lease_until = now + timedelta(seconds=LEASE_SECONDS)
    delivery.attempts += 1
    delivery.revision += 1
    return delivery.id, lease


def reap_exhausted_leases(db: Session, now: datetime) -> int:
    ids = (
        db.execute(
            select(NotificationDelivery.id)
            .where(
                NotificationDelivery.state == "leased",
                NotificationDelivery.lease_until <= now,
                NotificationDelivery.attempts >= (NotificationDelivery.redrives + 1) * ATTEMPTS_PER_CYCLE,
            )
            .order_by(NotificationDelivery.id)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    if ids:
        db.execute(
            update(NotificationDelivery)
            .where(NotificationDelivery.id.in_(ids))
            .values(
                state="dead",
                last_error_code="DELIVERY_OUTCOME_UNCONFIRMED",
                finished_at=now,
                lease_token=None,
                lease_until=None,
                revision=NotificationDelivery.revision + 1,
            )
        )
    return len(ids)


def delivery_payload(
    db: Session, delivery_id: uuid.UUID, lease: uuid.UUID, now: datetime, settings: Settings
) -> tuple[dict, str, str, str | None]:
    row = db.execute(
        select(NotificationDelivery, NotificationEvent, NotificationDestination)
        .join(
            NotificationEvent,
            and_(
                NotificationEvent.id == NotificationDelivery.event_id,
                NotificationEvent.project_id == NotificationDelivery.project_id,
            ),
        )
        .join(
            NotificationDestination,
            and_(
                NotificationDestination.id == NotificationDelivery.destination_id,
                NotificationDestination.project_id == NotificationDelivery.project_id,
            ),
        )
        .where(
            NotificationDelivery.id == delivery_id,
            NotificationDelivery.state == "leased",
            NotificationDelivery.lease_token == lease,
            NotificationDelivery.lease_until > now,
        )
    ).one_or_none()
    if row is None:
        raise DeliveryError("DELIVERY_LEASE_LOST")
    delivery, event, destination = row
    if not destination.enabled or destination.revision != delivery.destination_revision:
        raise DeliveryError("DESTINATION_CHANGED")
    if now - utc(event.occurred_at) > MAX_EVENT_AGE:
        raise DeliveryError("EVENT_EXPIRED")
    envelope = {
        "schema_version": 1,
        "delivery_id": str(delivery.id),
        "event_id": str(event.id),
        "project_id": str(event.project_id),
        "kind": event.kind,
        "occurred_at": utc(event.occurred_at).isoformat(),
        "data": event.payload,
        "path": f"/projects/{event.project_id}/findings",
    }
    return (
        envelope,
        destination.kind,
        decrypt(destination.target_ciphertext, settings),
        (decrypt(destination.secret_ciphertext, settings) if destination.secret_ciphertext else None),
    )


def finish_delivery(
    db: Session, delivery_id: uuid.UUID, lease: uuid.UUID, now: datetime, error: DeliveryError | None
) -> bool:
    delivery = db.execute(
        select(NotificationDelivery)
        .where(
            NotificationDelivery.id == delivery_id,
            NotificationDelivery.state == "leased",
            NotificationDelivery.lease_token == lease,
            NotificationDelivery.lease_until > now,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if delivery is None:
        return False
    delivery.lease_token, delivery.lease_until = None, None
    delivery.last_error_code = error.code if error else None
    delivery.revision += 1
    if error is None:
        delivery.state, delivery.finished_at = "delivered", now
    elif error.code in {"DESTINATION_CHANGED", "EVENT_EXPIRED"}:
        delivery.state, delivery.finished_at = "cancelled", now
    elif error.retryable and delivery.attempts < (delivery.redrives + 1) * ATTEMPTS_PER_CYCLE:
        delivery.state = "retry"
        delay = min(3600, 15 * 2 ** ((delivery.attempts - 1) % ATTEMPTS_PER_CYCLE))
        delivery.next_attempt_at = now + timedelta(
            seconds=max(error.retry_after or 0, random.uniform(delay / 2, delay))
        )
    else:
        delivery.state, delivery.finished_at = "dead", now
    return True


def dispatch_one(session_factory, settings: Settings) -> bool:
    now = datetime.now(tz=UTC)
    with session_factory.begin() as db:
        claim = claim_delivery(db, now)
    if claim is None:
        return False
    delivery_id, lease = claim
    error = None
    try:
        with session_factory() as db:
            envelope, kind, target, secret = delivery_payload(db, delivery_id, lease, datetime.now(tz=UTC), settings)
        if kind == "email":
            send_email(target, envelope, settings)
        elif kind == "webhook" and secret:
            send_webhook(target, secret, envelope, settings)
        else:
            raise DeliveryError("DESTINATION_INVALID")
    except DeliveryError as exc:
        error = exc
    except Exception:
        # A library failure cannot disclose credentials/URLs through exception text.
        error = DeliveryError("DELIVERY_INTERNAL_ERROR", retryable=True)
    with session_factory.begin() as db:
        finish_delivery(db, delivery_id, lease, datetime.now(tz=UTC), error)
    return True


def prune_history(db: Session, now: datetime, history_days: int) -> int:
    ids = (
        db.execute(
            select(NotificationEvent.id)
            .where(NotificationEvent.occurred_at < now - timedelta(days=history_days))
            .order_by(NotificationEvent.occurred_at, NotificationEvent.id)
            .limit(200)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    if ids:
        db.execute(delete(NotificationEvent).where(NotificationEvent.id.in_(ids)))
    bucket_keys = db.execute(
        select(NotificationRateBucket.bucket_key, NotificationRateBucket.window_start)
        .where(NotificationRateBucket.window_start < now - timedelta(days=1))
        .limit(200)
    ).all()
    for key, start in bucket_keys:
        db.execute(
            delete(NotificationRateBucket).where(
                NotificationRateBucket.bucket_key == key, NotificationRateBucket.window_start == start
            )
        )
    return len(ids)
