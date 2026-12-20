"""Operator-only maintenance policy, approvals and durable execution history."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MaintenanceSchedule(Base):
    __tablename__ = "maintenance_schedules"
    __table_args__ = (
        sa.CheckConstraint("octet_length(policy::text) <= 65536", name="ck_maintenance_schedule_policy_size"),
        sa.CheckConstraint("interval_seconds BETWEEN 900 AND 31536000", name="ck_maintenance_schedule_interval"),
        sa.CheckConstraint(
            "revision >= 1 AND policy_sha256 ~ '^[0-9a-f]{64}$'", name="ck_maintenance_schedule_identity"
        ),
        sa.Index("ix_maintenance_schedules_due", "enabled", "next_due_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True)
    label: Mapped[str] = mapped_column(sa.String(120))
    operation: Mapped[str] = mapped_column(sa.String(32))
    policy: Mapped[dict] = mapped_column(JSONB)
    policy_sha256: Mapped[str] = mapped_column(sa.String(64))
    revision: Mapped[int] = mapped_column(sa.Integer, server_default="1")
    enabled: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    interval_seconds: Mapped[int] = mapped_column(sa.Integer)
    next_due_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class MaintenancePlan(Base):
    __tablename__ = "maintenance_plans"
    __table_args__ = (
        sa.CheckConstraint("state IN ('planned','approved','applied','expired')", name="ck_maintenance_plan_state"),
        sa.CheckConstraint("octet_length(details::text) <= 1048576", name="ck_maintenance_plan_size"),
        sa.CheckConstraint("plan_sha256 ~ '^[0-9a-f]{64}$'", name="ck_maintenance_plan_identity"),
        sa.Index("ix_maintenance_plans_created", sa.desc("created_at"), "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    operation: Mapped[str] = mapped_column(sa.String(32))
    project_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    plan_sha256: Mapped[str] = mapped_column(sa.String(64))
    policy: Mapped[dict] = mapped_column(JSONB)
    details: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(sa.String(16), server_default="planned")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)


class MaintenanceRun(Base):
    __tablename__ = "maintenance_runs"
    __table_args__ = (
        sa.CheckConstraint(
            "state IN ('running','succeeded','failed','interrupted','abandoned')", name="ck_maintenance_run_state"
        ),
        sa.CheckConstraint("octet_length(result::text) <= 1048576", name="ck_maintenance_run_result_size"),
        sa.CheckConstraint("octet_length(policy_snapshot::text) <= 65536", name="ck_maintenance_run_policy_size"),
        sa.Index("ix_maintenance_runs_lease", "state", "lease_until", "id"),
        sa.Index("ix_maintenance_runs_created", sa.desc("created_at"), "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("maintenance_schedules.id", ondelete="SET NULL"), nullable=True
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("maintenance_plans.id", ondelete="SET NULL"), nullable=True
    )
    operation: Mapped[str] = mapped_column(sa.String(32))
    policy_sha256: Mapped[str] = mapped_column(sa.String(64))
    schedule_revision: Mapped[int] = mapped_column(sa.Integer, server_default="1")
    policy_snapshot: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(sa.String(16), server_default="running")
    owner_token: Mapped[uuid.UUID] = mapped_column(sa.Uuid)
    lease_until: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    heartbeat_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    result: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
