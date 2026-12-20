"""Durable project notifications; credentials are encrypted outside these models."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class NotificationDestination(Base):
    __tablename__ = "notification_destinations"
    __table_args__ = (
        sa.UniqueConstraint("id", "project_id", name="uq_notification_destination_project"),
        sa.CheckConstraint("kind IN ('webhook', 'email')", name="ck_notification_destination_kind"),
        sa.CheckConstraint("revision >= 1", name="ck_notification_destination_revision"),
        sa.CheckConstraint("octet_length(target_ciphertext) <= 4096 AND (secret_ciphertext IS NULL OR octet_length(secret_ciphertext) <= 1024)", name="ck_notification_destination_ciphertext_size"),
        sa.Index("ix_notification_destinations_project", "project_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(sa.String(120))
    kind: Mapped[str] = mapped_column(sa.String(16))
    target_ciphertext: Mapped[str] = mapped_column(sa.Text)
    secret_ciphertext: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    target_hint: Mapped[str] = mapped_column(sa.String(320))
    enabled: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.true())
    revision: Mapped[int] = mapped_column(sa.Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class NotificationEvent(Base):
    __tablename__ = "notification_events"
    __table_args__ = (
        sa.UniqueConstraint("project_id", "event_key", name="uq_notification_event_key"),
        sa.UniqueConstraint("id", "project_id", name="uq_notification_event_project"),
        sa.CheckConstraint("octet_length(payload::text) <= 8192", name="ck_notification_event_payload_size"),
        sa.Index("ix_notification_events_pending", "expanded_at", "occurred_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"))
    event_key: Mapped[str] = mapped_column(sa.String(255))
    kind: Mapped[str] = mapped_column(sa.String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    expanded_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["event_id", "project_id"], ["notification_events.id", "notification_events.project_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["destination_id", "project_id"],
            ["notification_destinations.id", "notification_destinations.project_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("event_id", "destination_id", name="uq_notification_delivery"),
        sa.CheckConstraint(
            "state IN ('pending','leased','retry','delivered','dead','cancelled')",
            name="ck_notification_delivery_state",
        ),
        sa.CheckConstraint(
            "attempts BETWEEN 0 AND 24 AND redrives BETWEEN 0 AND 2", name="ck_notification_delivery_budget"
        ),
        sa.Index("ix_notification_deliveries_due", "state", "next_attempt_at", "id"),
        sa.Index("ix_notification_deliveries_project", "project_id", sa.desc("created_at"), "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid)
    event_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid)
    destination_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid)
    destination_revision: Mapped[int] = mapped_column(sa.Integer)
    state: Mapped[str] = mapped_column(sa.String(16), server_default="pending")
    attempts: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    redrives: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    revision: Mapped[int] = mapped_column(sa.Integer, server_default="1")
    lease_token: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    last_error_code: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class NotificationRuntime(Base):
    __tablename__ = "notification_runtime"

    name: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    source_cursor: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    finding_cursor: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    heartbeat_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class NotificationRateBucket(Base):
    __tablename__ = "notification_rate_buckets"
    __table_args__ = (sa.CheckConstraint("used BETWEEN 0 AND 60", name="ck_notification_rate_budget"),)

    bucket_key: Mapped[str] = mapped_column(sa.String(80), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), primary_key=True)
    used: Mapped[int] = mapped_column(sa.SmallInteger, server_default="0")
