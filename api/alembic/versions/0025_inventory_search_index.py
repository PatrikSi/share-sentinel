"""Build a selective provider-text search index without blocking ordinary writes."""

import re

from alembic import op
from sqlalchemy import text

revision = "0025_inventory_search_index"
down_revision = "0024_maintenance_jobs"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_items_provider_text_trgm"
EXPRESSION = "coalesce(provider_item_id,'') || ' ' || coalesce(provider_parent_id,'') || ' ' || coalesce(web_url,'')"
PREDICATE = "provider_item_id IS NOT NULL OR provider_parent_id IS NOT NULL OR web_url IS NOT NULL"
CREATE_SQL = (
    f"CREATE INDEX CONCURRENTLY {INDEX_NAME} ON items USING gin (({EXPRESSION}) gin_trgm_ops) WHERE {PREDICATE}"
)


def normalized(value: str) -> str:
    # PostgreSQL adds harmless casts/parentheses, but whitespace and case inside
    # quoted literals are part of the indexed expression, never formatting.
    parts = re.split(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")", value)
    return "".join(
        part
        if index % 2
        else re.sub(r"[\s()]", "", re.sub(r"::(?:character varying|text)\b", "", part, flags=re.IGNORECASE)).lower()
        for index, part in enumerate(parts)
    )


def index_state(connection):
    return connection.execute(
        text("""SELECT i.indisvalid, am.amname,
        pg_get_expr(i.indexprs,i.indrelid) AS expression, pg_get_expr(i.indpred,i.indrelid) AS predicate,
        i.indrelid='items'::regclass AS correct_table,
        (SELECT opcname FROM pg_opclass WHERE oid=i.indclass[0]) AS operator_class,
        i.indnkeyatts AS key_columns, i.indnatts AS total_columns
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
        JOIN pg_am am ON am.oid=c.relam WHERE c.relname=:name AND pg_table_is_visible(c.oid)"""),
        {"name": INDEX_NAME},
    ).one_or_none()


def upgrade() -> None:
    with op.get_context().autocommit_block():
        state = index_state(op.get_bind())
        if state is not None:
            if not (
                state.correct_table
                and state.amname == "gin"
                and state.operator_class == "gin_trgm_ops"
                and state.key_columns == state.total_columns == 1
                and normalized(state.expression or "") == normalized(EXPRESSION)
                and normalized(state.predicate or "") == normalized(PREDICATE)
            ):
                raise RuntimeError("Existing provider-text search index has an unexpected definition")
            if state.indisvalid:
                return
            # An interrupted concurrent build must be replaced, not silently accepted.
            op.execute(f"DROP INDEX CONCURRENTLY {INDEX_NAME}")
        op.execute(CREATE_SQL)
        state = index_state(op.get_bind())
        if state is None or not state.indisvalid:
            raise RuntimeError("Provider-text search index did not become valid")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
