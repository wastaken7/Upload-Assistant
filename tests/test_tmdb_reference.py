# ruff: noqa: S101
"""TMDB IDs and links, including the title slug the site adds to its URLs."""

import pytest

from src.apply_overrides import ApplyOverrides
from src.args import Args, parse_tmdb_reference


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("603", (None, 603)),
        ("movie/603", ("MOVIE", 603)),
        ("tv/1396", ("TV", 1396)),
        ("https://www.themoviedb.org/movie/603", ("MOVIE", 603)),
        ("https://www.themoviedb.org/movie/603-the-matrix", ("MOVIE", 603)),
        ("https://www.themoviedb.org/tv/1396-breaking-bad", ("TV", 1396)),
        ("https://www.themoviedb.org/tv/1396-breaking-bad/season/1", ("TV", 1396)),
        ("https://www.themoviedb.org/movie/603-the-matrix?language=en-US", ("MOVIE", 603)),
        ("tv/1396-breaking-bad", ("TV", 1396)),
        ("not-an-id", (None, 0)),
        ("", (None, 0)),
        ("tv", (None, 0)),
    ],
)
def test_parse_tmdb_reference(value, expected):
    assert parse_tmdb_reference(value) == expected


def test_cli_parse_tmdb_id_keeps_given_category_when_value_has_none():
    args = Args({"DEFAULT": {"screens": 1}})
    assert args.parse_tmdb_id("https://www.themoviedb.org/movie/603-the-matrix", None) == ("MOVIE", 603)
    assert args.parse_tmdb_id("603", "TV") == ("TV", 603)
    assert args.parse_tmdb_id("603", None) == ("", 603)


@pytest.mark.asyncio
async def test_override_parse_tmdb_id_reads_slugged_ids():
    overrides = ApplyOverrides({"DEFAULT": {}})
    assert await overrides.parse_tmdb_id("tv/1396-breaking-bad") == ("TV", 1396)
    assert await overrides.parse_tmdb_id(None, "MOVIE") == ("MOVIE", 0)
    assert await overrides.parse_tmdb_id(603) == (None, 603)
