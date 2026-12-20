"""Revisioned project settings and immutable evaluation snapshots."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PolicyConfigurationRuntime(Base):
    __tablename__ = "policy_configuration_runtime"
    __table_args__ = (sa.CheckConstraint("singleton", name="ck_policy_runtime_singleton"),)

    singleton: Mapped[bool] = mapped_column(sa.Boolean, primary_key=True, default=True)
    cutover_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class ProjectPolicyConfiguration(Base):
    __tablename__ = "project_policy_configurations"
    __table_args__ = (
        sa.CheckConstraint("revision >= 0", name="ck_policy_head_revision"),
        sa.CheckConstraint("octet_length(configuration::text) <= 16384", name="ck_policy_head_size"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(sa.Integer)
    configuration_hash: Mapped[str] = mapped_column(sa.String(64))
    configuration: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class ProjectPolicyRevision(Base):
    __tablename__ = "project_policy_revisions"
    __table_args__ = (
        sa.CheckConstraint("revision >= 1", name="ck_policy_revision_positive"),
        sa.CheckConstraint("octet_length(configuration::text) <= 16384", name="ck_policy_revision_size"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(sa.Integer, primary_key=True)
    configuration_hash: Mapped[str] = mapped_column(sa.String(64))
    configuration: Mapped[dict] = mapped_column(JSONB)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(sa.String(1000), server_default="")
    rollback_revision: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class PolicyEvaluationSnapshot(Base):
    __tablename__ = "policy_evaluation_snapshots"
    __table_args__ = (
        sa.UniqueConstraint("run_id", name="uq_policy_snapshot_run"),
        sa.UniqueConstraint("comparison_id", name="uq_policy_snapshot_comparison"),
        sa.CheckConstraint("(run_id IS NULL) <> (comparison_id IS NULL)", name="ck_policy_snapshot_subject"),
        sa.CheckConstraint("configuration_revision >= 0", name="ck_policy_snapshot_revision"),
        sa.CheckConstraint("octet_length(configuration::text) <= 16384", name="ck_policy_snapshot_size"),
        sa.Index("ix_policy_snapshots_project", "project_id", "created_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("scan_runs.id", ondelete="CASCADE"), nullable=True)
    comparison_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, sa.ForeignKey("run_comparisons.id", ondelete="CASCADE"), nullable=True)
    configuration_revision: Mapped[int] = mapped_column(sa.Integer)
    configuration_hash: Mapped[str] = mapped_column(sa.String(64))
    catalogue_version: Mapped[int] = mapped_column(sa.Integer)
    catalogue_hash: Mapped[str] = mapped_column(sa.String(64))
    configuration: Mapped[dict] = mapped_column(JSONB)
    legacy_default: Mapped[bool] = mapped_column(sa.Boolean)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())
