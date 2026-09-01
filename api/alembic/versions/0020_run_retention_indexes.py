"""build run-retention and run-reference indexes online

Revision ID: 0020_run_retention_indexes
Revises: 0019_external_identities
Create Date: 2026-09-01

Retention must recheck artifact pointers and live workflow references before
deletion. The same foreign-key paths are visited by PostgreSQL while applying
ON DELETE CASCADE/SET NULL, so missing indexes would turn a bounded run batch
into repeated full-table scans. All indexes are built concurrently and an
interrupted invalid build is removed before retrying.
"""

import sqlalchemy as sa
from alembic import op

revision = "0020_run_retention_indexes"
down_revision = "0019_external_identities"
branch_labels = None
depends_on = None

INDEXES = (
    (
        "ix_scan_runs_artifact_key_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_scan_runs_artifact_key_not_null "
        "ON scan_runs (artifact_key) WHERE artifact_key IS NOT NULL",
    ),
    (
        "ix_run_comparisons_baseline_run_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_run_comparisons_baseline_run_id "
        "ON run_comparisons (baseline_run_id)",
    ),
    (
        "ix_run_comparisons_current_run_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_run_comparisons_current_run_id "
        "ON run_comparisons (current_run_id)",
    ),
    (
        "ix_findings_latest_run_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_findings_latest_run_id_not_null "
        "ON findings (latest_run_id) WHERE latest_run_id IS NOT NULL",
    ),
    (
        "ix_findings_latest_comparison_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_findings_latest_comparison_id_not_null "
        "ON findings (latest_comparison_id) WHERE latest_comparison_id IS NOT NULL",
    ),
    (
        "ix_finding_occurrences_run_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_finding_occurrences_run_id_not_null "
        "ON finding_occurrences (run_id) WHERE run_id IS NOT NULL",
    ),
    (
        "ix_finding_occurrences_comparison_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_finding_occurrences_comparison_id_not_null "
        "ON finding_occurrences (comparison_id) WHERE comparison_id IS NOT NULL",
    ),
    (
        "ix_collection_sources_last_run_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_collection_sources_last_run_id_not_null "
        "ON collection_sources (last_run_id) WHERE last_run_id IS NOT NULL",
    ),
    (
        "ix_collection_sources_last_comparison_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_collection_sources_last_comparison_id_not_null "
        "ON collection_sources (last_comparison_id) WHERE last_comparison_id IS NOT NULL",
    ),
    (
        "ix_resources_endpoint_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_resources_endpoint_id "
        "ON resources (endpoint_id, id)",
    ),
    (
        "ix_items_resource_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_items_resource_id "
        "ON items (resource_id, id)",
    ),
    (
        "ix_permission_assessments_resource_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_permission_assessments_resource_id "
        "ON permission_assessments (resource_id, id)",
    ),
    (
        "ix_permission_assessments_item_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_permission_assessments_item_id_not_null "
        "ON permission_assessments (item_id, id) WHERE item_id IS NOT NULL",
    ),
    (
        "ix_permission_entries_principal_id_not_null",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_permission_entries_principal_id_not_null "
        "ON permission_entries (principal_id, id) WHERE principal_id IS NOT NULL",
    ),
    (
        "ix_comparison_changes_before_resource_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_comparison_changes_before_resource_id "
        "ON comparison_resource_changes (before_resource_id) WHERE before_resource_id IS NOT NULL",
    ),
    (
        "ix_comparison_changes_after_resource_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_comparison_changes_after_resource_id "
        "ON comparison_resource_changes (after_resource_id) WHERE after_resource_id IS NOT NULL",
    ),
    (
        "ix_comparison_item_changes_resource_change_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_comparison_item_changes_resource_change_id "
        "ON comparison_item_changes (resource_change_id, id)",
    ),
    (
        "ix_comparison_item_changes_before_item_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_comparison_item_changes_before_item_id "
        "ON comparison_item_changes (before_item_id) WHERE before_item_id IS NOT NULL",
    ),
    (
        "ix_comparison_item_changes_after_item_id",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_comparison_item_changes_after_item_id "
        "ON comparison_item_changes (after_item_id) WHERE after_item_id IS NOT NULL",
    ),
)


def _index_validity(name: str) -> bool | None:
    return (
        op.get_bind()
        .execute(
            sa.text(
                """
                SELECT index_state.indisvalid
                FROM pg_catalog.pg_index AS index_state
                JOIN pg_catalog.pg_class AS index_class
                  ON index_class.oid = index_state.indexrelid
                WHERE index_class.relname = :name
                  AND pg_catalog.pg_table_is_visible(index_class.oid)
                """
            ),
            {"name": name},
        )
        .scalar_one_or_none()
    )


def _ensure_valid_index(name: str, statement: str) -> None:
    validity = _index_validity(name)
    if validity is True:
        return
    if validity is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute(statement)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, statement in INDEXES:
            _ensure_valid_index(name, statement)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _statement in reversed(INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
