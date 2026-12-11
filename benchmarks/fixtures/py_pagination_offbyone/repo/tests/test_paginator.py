from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from paginator import paginate_items


def test_paginate_preserves_final_item_per_page() -> None:
    dataset = [1, 2, 3, 4, 5]
    page1 = paginate_items(dataset, page=1, page_size=2)
    assert page1["items"] == [1, 2]
    assert page1["total_pages"] == 3
    assert page1["has_next"] is True
    assert page1["has_prev"] is False

    page3 = paginate_items(dataset, page=3, page_size=2)
    assert page3["items"] == [5]
    assert page3["has_next"] is False
    assert page3["has_prev"] is True


def test_paginate_exact_multiple_includes_very_last_item() -> None:
    dataset = ["a", "b", "c", "d"]
    page2 = paginate_items(dataset, page=2, page_size=2)
    assert page2["items"] == ["c", "d"]
    assert page2["total_items"] == 4
    assert page2["total_pages"] == 2


def test_paginate_empty_items_returns_single_page() -> None:
    result = paginate_items([], page=1, page_size=10)
    assert result == {
        "items": [],
        "page": 1,
        "page_size": 10,
        "total_items": 0,
        "total_pages": 1,
        "has_next": False,
        "has_prev": False,
    }


def test_paginate_rejects_invalid_bounds() -> None:
    with pytest.raises(ValueError):
        paginate_items([1, 2], page=0, page_size=2)
    with pytest.raises(ValueError):
        paginate_items([1, 2], page=1, page_size=0)
