"""Run-owned immutable identity evidence, never application access grants."""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class IdentitySnapshot(Base):
    __tablename__ = "identity_snapshots"
    __table_args__ = (
        sa.UniqueConstraint("run_id", "snapshot_key", name="uq_identity_snapshot_run_key"),
        sa.CheckConstraint("provider IN ('entra_id','windows_sid')", name="ck_identity_snapshot_provider"),
        sa.CheckConstraint("state IN ('collecting','complete','partial','failed')", name="ck_identity_snapshot_state"),
        sa.CheckConstraint(
            "node_count BETWEEN 0 AND 5000 AND edge_count BETWEEN 0 AND 10000 AND consumer_errors>=0",
            name="ck_identity_snapshot_counts",
        ),
        sa.CheckConstraint(
            "octet_length(header::text)<=65536 AND octet_length(limitations::text)<=16384",
            name="ck_identity_snapshot_json_size",
        ),
        sa.CheckConstraint(
            "as_of>=started_at AND as_of<=started_at+interval '24 hours' AND expires_at>as_of AND expires_at<=as_of+interval '7 days' AND (completed_at IS NULL OR (completed_at>=as_of AND completed_at<=started_at+interval '24 hours'))",
            name="ck_identity_snapshot_times",
        ),
        sa.Index("ix_identity_snapshots_run_id", "run_id", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, sa.ForeignKey("scan_runs.id", ondelete="CASCADE"))
    snapshot_key: Mapped[uuid.UUID] = mapped_column(sa.Uuid)
    contract: Mapped[str] = mapped_column(sa.String(40))
    provider: Mapped[str] = mapped_column(sa.String(32))
    header: Mapped[dict] = mapped_column(JSONB)
    header_sha256: Mapped[str] = mapped_column(sa.String(64))
    state: Mapped[str] = mapped_column(sa.String(20), server_default="collecting")
    declared_retrieval: Mapped[str] = mapped_column(sa.String(20), server_default="not_assessed")
    consumed_retrieval: Mapped[str] = mapped_column(sa.String(20), server_default="not_assessed")
    declared_semantic_completeness: Mapped[str] = mapped_column(sa.String(24), server_default="unknown")
    semantic_completeness: Mapped[str] = mapped_column(sa.String(24), server_default="unknown")
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    as_of: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    node_count: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    edge_count: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    consumer_errors: Mapped[int] = mapped_column(sa.Integer, server_default="0")
    temporal_valid: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
    end_record: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    digest: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    limitations: Mapped[list] = mapped_column(JSONB, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now())


class IdentitySnapshotNode(Base):
    __tablename__ = "identity_snapshot_nodes"
    __table_args__ = (
        sa.CheckConstraint(
            "identity_key ~ '^[0-9a-f]{64}$' AND octet_length(payload::text)<=16384", name="ck_identity_node_payload"
        ),
        sa.CheckConstraint("kind IN ('user','group','device','application','unknown')", name="ck_identity_node_kind"),
        sa.Index("ix_identity_nodes_native", "snapshot_id", "namespace", "native_id", "identity_key"),
    )

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("identity_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    identity_key: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    namespace: Mapped[str] = mapped_column(sa.String(80))
    authority: Mapped[str] = mapped_column(sa.String(256))
    native_id: Mapped[str] = mapped_column(sa.String(512))
    kind: Mapped[str] = mapped_column(sa.String(40))
    display_name: Mapped[str | None] = mapped_column(sa.String(256), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB)


class IdentityMembershipEdge(Base):
    __tablename__ = "identity_membership_edges"
    __table_args__ = (
        sa.UniqueConstraint("snapshot_id", "parent_key", "member_key", "semantics", name="uq_identity_membership_edge"),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "parent_key"],
            ["identity_snapshot_nodes.snapshot_id", "identity_snapshot_nodes.identity_key"],
            ondelete="CASCADE",
            name="fk_identity_edge_parent",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id", "member_key"],
            ["identity_snapshot_nodes.snapshot_id", "identity_snapshot_nodes.identity_key"],
            ondelete="CASCADE",
            name="fk_identity_edge_member",
        ),
        sa.CheckConstraint(
            "edge_key ~ '^[0-9a-f]{64}$' AND octet_length(payload::text)<=16384", name="ck_identity_edge_payload"
        ),
        sa.CheckConstraint("semantics IN ('direct_membership','token_observed')", name="ck_identity_edge_semantics"),
        sa.Index("ix_identity_edges_member", "snapshot_id", "member_key", "parent_key"),
    )

    snapshot_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True)
    edge_key: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    parent_key: Mapped[str] = mapped_column(sa.String(64))
    member_key: Mapped[str] = mapped_column(sa.String(64))
    semantics: Mapped[str] = mapped_column(sa.String(32))
    payload: Mapped[dict] = mapped_column(JSONB)
