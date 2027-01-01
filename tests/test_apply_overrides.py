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
async def test_recovery_cannot_be_enabled_by_an_upload_override():
    meta = _meta()
    with pytest.raises(SystemExit) as error:
        await ApplyOverrides(CONFIG).apply_args_to_meta(meta, ["--retry-injection=TEST"])
    assert error.value.code == 2
    assert meta.retry_injection is None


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


@pytest.mark.asyncio
async def test_manual_frames_already_parsed_can_be_overridden():
    meta = _meta()
    meta.manual_frames = [10, 20]

    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(meta, ["--manual_frames", "30,40"])

    assert meta.manual_frames == [30, 40]


@pytest.mark.asyncio
async def test_parsed_manual_frames_survive_unrelated_override():
    meta = _meta()
    meta.manual_frames = [10, 20]

    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(meta, ["--no-aka"])

    assert meta.manual_frames == [10, 20]
    assert meta.no_aka is True


@pytest.mark.asyncio
async def test_explicit_override_equal_to_config_default_is_applied():
    config = {"DEFAULT": {"screens": 6}}
    meta, _, _ = Args(config).parse(["upload.py", "--screens", "2"], Meta())
    assert meta.screens == 2

    meta = await ApplyOverrides(config).apply_args_to_meta(meta, ["--screens", "6"])

    assert meta.screens == 6


@pytest.mark.asyncio
async def test_tmdb_override_with_category_prefix_stores_parsed_id():
    meta = await ApplyOverrides(CONFIG).apply_args_to_meta(_meta(), ["--tmdb=tv/1396"])

    assert (meta.tmdb, meta.tmdb_id, meta.tmdb_manual) == (1396, 1396, 1396)
    assert meta.tmdb_manual_category == "TV"
    assert meta.category == "TV"


@pytest.mark.asyncio
async def test_single_dash_id_flags_match_their_double_dash_form():
    single = _meta()
    single.tmdb_id = single.tmdb = 603
    double = _meta()
    double.tmdb_id = double.tmdb = 603

    single = await ApplyOverrides(CONFIG).apply_args_to_meta(single, ["-tmdb", "1396", "-imdb=tt0133093"])
    double = await ApplyOverrides(CONFIG).apply_args_to_meta(double, ["--tmdb", "1396", "--imdb=tt0133093"])

    assert (single.tmdb, single.tmdb_id, single.tmdb_manual) == (1396, 1396, 1396)
    assert (single.imdb, single.imdb_id, single.imdb_manual) == (133093, 133093, 133093)
    assert (double.tmdb, double.tmdb_id, double.tmdb_manual) == (1396, 1396, 1396)
    assert (double.imdb, double.imdb_id, double.imdb_manual) == (133093, 133093, 133093)


@pytest.mark.asyncio
async def test_explicit_category_resyncs_after_tmdb_prefix_changed_it():
    overrides = ApplyOverrides(CONFIG)
    meta = await overrides.apply_args_to_meta(_meta(), ["--category", "tv"])
    assert meta.category == "TV"
    meta = await overrides.apply_args_to_meta(meta, ["--tmdb", "movie/603"])
    assert meta.category == "MOVIE"

    meta = await overrides.apply_args_to_meta(meta, ["--category", "tv"])

    assert meta.category == "TV"
