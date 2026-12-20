"""Bound candidate search pages independently by indexed item/resource/source text.

A single OR over all three joined entities forces PostgreSQL to visit a large
item set before it can apply the page limit. Each branch has the complete
authorized/filter/cursor scope, then contributes at most one page of IDs.
The first N unique IDs of a union are contained in the first N IDs of each
branch. This preserves paging even when a row matches several branches.
"""

from sqlalchemy import or_, select, union_all

from app.inventory_text import has_provider_text, provider_text_expression
from app.models import Endpoint, Item, Resource
from app.pagination import KeysetColumn, build_keyset_filter, parse_keyset_cursor


def item_search_groups(pattern: str, *, indexed_provider: bool = True) -> tuple:
    provider = or_(
        Item.provider_item_id.ilike(pattern, escape="\\"),
        Item.provider_parent_id.ilike(pattern, escape="\\"),
        Item.web_url.ilike(pattern, escape="\\"),
    )
    if indexed_provider:
        provider = has_provider_text(Item) & provider_text_expression(Item).ilike(pattern, escape="\\") & provider
    return (
        or_(Item.name.ilike(pattern, escape="\\"), Item.path.ilike(pattern, escape="\\")),
        provider,
        or_(
            Resource.name.ilike(pattern, escape="\\"),
            Resource.provider_resource_id.ilike(pattern, escape="\\"),
            Resource.web_url.ilike(pattern, escape="\\"),
        ),
        or_(
            Endpoint.endpoint_key.ilike(pattern, escape="\\"),
            Endpoint.hostname.ilike(pattern, escape="\\"),
            Endpoint.ip.ilike(pattern, escape="\\"),
            Endpoint.provider_metadata["display_name"].astext.ilike(pattern, escape="\\"),
            Endpoint.provider_metadata["site_name"].astext.ilike(pattern, escape="\\"),
        ),
    )


def legacy_item_search_predicate(pattern: str):
    return or_(*item_search_groups(pattern, indexed_provider=False))


def paginated_item_search(stmt, *, pattern: str, cursor: str | None, limit: int, columns: tuple[KeysetColumn, ...]):
    """The caller supplies all ordinary filters BEFORE asking for a search page."""
    if len(columns) != 1 or columns[0].key != "id" or columns[0].direction != "desc":
        raise ValueError("Item search requires the existing descending-ID cursor contract")
    values = parse_keyset_cursor(cursor, columns)
    if values is not None:
        stmt = stmt.where(build_keyset_filter(columns, values))
    selected_ids = stmt.with_only_columns(Item.id, maintain_column_froms=True).correlate(None)
    pages = []
    for index, predicate in enumerate(item_search_groups(pattern)):
        branch = (
            selected_ids.where(predicate).order_by(Item.id.desc()).limit(limit + 1).subquery(f"item_search_{index}")
        )
        pages.append(select(branch.c.id))
    candidates = union_all(*pages).subquery("item_search_candidates")
    # IN deduplicates IDs without materializing an unbounded global match set.
    return stmt.where(Item.id.in_(select(candidates.c.id))).order_by(Item.id.desc()).limit(limit + 1)
