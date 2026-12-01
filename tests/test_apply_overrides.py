# ruff: noqa: S101
"""user-args.json overrides must reach the meta keys their flags actually set."""

import pytest

from src.apply_overrides import ApplyOverrides
from src.args import Args
from src.meta import Meta

CONFIG = {"DEFAULT": {"screens": 1}}


def _meta() -> Meta:
    meta, _, _ = Args(CONFIG).parse(["upload.py"], Meta())
    meta.path = "/data/Example.Movie.2020.1080p.WEB-DL-GRP.mkv"
    meta.category = "MOVIE"
    return meta


@pytest.mark.asyncio
async def test_flags_with_a_different_dest_are_applied():
    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(
        _meta(), ["--season", "2", "--type", "webdl", "--year", "1999", "--name", "Custom Name"]
    )

    assert meta.manual_season == "2"
    assert meta.manual_type == "WEBDL"
    assert meta.manual_year == 1999
    assert meta.manual_name == "Custom Name"


@pytest.mark.asyncio
async def test_category_override_updates_category():
    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(_meta(), ["--no-aka", "--category", "tv"])

    assert meta.category == "TV"
    assert meta.no_aka is True


@pytest.mark.asyncio
async def test_inline_value_flags_are_applied():
    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(_meta(), ["--manual_frames=100,200,300"])

    assert meta.manual_frames == [100, 200, 300]


@pytest.mark.asyncio
async def test_unrelated_meta_is_left_alone():
    meta = _meta()
    meta.screens = 8
    meta.path = "/data/original.mkv"

    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(meta, ["--no-aka"])

    assert meta.screens == 8
    assert meta.path == "/data/original.mkv"
    assert meta.category == "MOVIE"


@pytest.mark.asyncio
async def test_id_overrides_still_set_all_id_keys():
    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(_meta(), ["--tmdb", "603", "--imdb", "tt0133093"])

    assert (meta.tmdb, meta.tmdb_id, meta.tmdb_manual) == (603, 603, 603)
    assert (meta.imdb, meta.imdb_id, meta.imdb_manual) == (133093, 133093, 133093)
