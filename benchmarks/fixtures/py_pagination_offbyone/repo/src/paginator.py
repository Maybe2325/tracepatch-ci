from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def paginate_items(
    items: list[T],
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    """Slice a sequence into a paginated response payload."""
    if page_size <= 0:
        raise ValueError("page_size must be a positive integer")
    if page < 1:
        raise ValueError("page must be >= 1")

    total_items = len(items)
    # Buggy: yields 0 pages for empty lists instead of at least 1
    total_pages = (total_items + page_size - 1) // page_size

    start = (page - 1) * page_size
    # Buggy off-by-one: omits the final item on every page
    end = start + page_size - 1
    page_items = items[start:end]

    return {
        "items": page_items,
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_prev": page > 1,
    }
