"""add trusted saved-investigation definition metadata

Revision ID: 0021_saved_view_definition_trust
Revises: 0020_run_retention_indexes
Create Date: 2026-09-01

The nullable columns are intentionally not backfilled. Pre-existing JSONB may
be arbitrarily large after decompression. The API revalidates only the
uncompressed legacy subset below its conservative binary cap and promotes a
safe value on update; compressed, large, or invalid values remain quarantined.
"""

import sqlalchemy as sa
from alembic import op

revision = "0021_saved_view_definition_trust"
down_revision = "0020_run_retention_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "saved_investigations",
        sa.Column("definition_schema_version", sa.SmallInteger(), nullable=True),
    )
    op.add_column(
        "saved_investigations",
        sa.Column("definition_size_bytes", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("saved_investigations", "definition_size_bytes")
    op.drop_column("saved_investigations", "definition_schema_version")
