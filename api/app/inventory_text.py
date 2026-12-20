"""One immutable expression shared by the provider-text index and its reader."""

from sqlalchemy import func, literal_column, or_


def provider_text_expression(item):
    empty, separator = literal_column("''"), literal_column("' '")
    return (
        func.coalesce(item.provider_item_id, empty)
        + separator
        + func.coalesce(item.provider_parent_id, empty)
        + separator
        + func.coalesce(item.web_url, empty)
    )


def has_provider_text(item):
    return or_(item.provider_item_id.is_not(None), item.provider_parent_id.is_not(None), item.web_url.is_not(None))
