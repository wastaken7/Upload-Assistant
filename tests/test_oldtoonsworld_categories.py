# ruff: noqa: S101
import asyncio

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.oldtoonsworld import OldToonsWorld

CONFIG = {"DEFAULT": {}, "TRACKERS": {"OLDTOONSWORLD": {}}}


@pytest.mark.parametrize(
    ("category", "language", "expected"),
    [
        ("MOVIE", "ja", "7"),
        ("TV", "ja", "8"),
        ("MOVIE", "zh", "7"),
        ("TV", "ko", "8"),
        ("MOVIE", "en", "1"),
        ("TV", "fr", "2"),
        ("MOVIE", None, "1"),
    ],
)
def test_asian_animation_uses_anime_categories(category: str, language: str | None, expected: str) -> None:
    meta = Meta(category=category, original_language=language)
    assert asyncio.run(OldToonsWorld(CONFIG).get_category_id(meta))["category_id"] == expected


def test_reverse_mapping_knows_anime_categories() -> None:
    reverse = asyncio.run(OldToonsWorld(CONFIG).get_category_id(Meta(), reverse=True))
    assert reverse == {"1": "MOVIE", "2": "TV", "7": "MOVIE", "8": "TV"}
