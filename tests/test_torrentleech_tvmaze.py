# ruff: noqa: S101
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from src import metadata_searching
from src.meta import Meta
from src.trackers.torrentleech import TorrentLeech
from src.tvmaze import tvmaze_manager

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def tracker(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TorrentLeech]:
    tracker = TorrentLeech({"DEFAULT": {}, "TRACKERS": {"TORRENTLEECH": {"api_upload": True}}})
    monkeypatch.setattr(tracker, "generate_description", AsyncMock(return_value="Description"))
    async with tracker.session:
        yield tracker


@pytest.fixture(autouse=True)
def lookups(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, AsyncMock]:
    by_number = AsyncMock(return_value=None)
    by_date = AsyncMock(return_value=None)
    monkeypatch.setattr(tvmaze_manager, "get_tvmaze_episode_data", by_number)
    monkeypatch.setattr(tvmaze_manager, "get_tvmaze_episode_data_by_date", by_date)
    return by_number, by_date


def _episode(**changes: Any) -> Meta:
    return Meta(category="TV", original_language="en", tvmaze_id="42", season_int=2, episode_int=3, **changes)


def _assert_pair(data: dict[str, Any], expected_id: int, expected_type: int) -> None:
    # True == 1, but multipart form encoding would send "true".
    assert type(data["tvmazetype"]) is int and data["tvmazetype"] == expected_type
    assert type(data["tvmazeid"]) is int and data["tvmazeid"] == expected_id


@pytest.mark.parametrize(("pack", "expected_id", "expected_type"), [(True, 42, 1), (False, 987, 2)])
async def test_api_and_preview_use_the_matching_tvmaze_id(
    tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], pack: bool, expected_id: int, expected_type: int
) -> None:
    meta = _episode(tv_pack=pack, tvmaze_episode_data={"episode_id": "987"})
    data = await tracker.get_api_upload_data(meta)
    _assert_pair(data, expected_id, expected_type)
    request = tracker.session.build_request("POST", tracker.api_upload_url, data=data, files={"torrent": b"example"})
    body = await request.aread()
    assert f'name="tvmazetype"\r\n\r\n{expected_type}\r\n'.encode() in body
    assert f'name="tvmazeid"\r\n\r\n{expected_id}\r\n'.encode() in body

    fields = {field.key: field for field in (await tracker.get_payload_preview(meta)).fields}
    assert fields["tvmazeid"].numeric and fields["tvmazeid"].value == expected_id
    assert fields["tvmazetype"].kind == "choice"
    assert fields["tvmazetype"].choices == ((1, "Series"), (2, "Episode"))
    assert fields["tvmazetype"].value == expected_type
    for lookup in lookups:
        lookup.assert_not_awaited()


async def test_preview_defers_missing_id_and_upload_looks_it_up_once(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock]) -> None:
    by_number, by_date = lookups
    by_number.return_value = {"episode_id": 987}
    meta = _episode(tvmaze_manual=42, we_checked_tvdb=True, tvmaze_episode_data={"episode_name": "Older metadata"})
    await metadata_searching.get_tv_data(meta, MagicMock(), MagicMock())

    fields = {field.key: field for field in (await tracker.get_payload_preview(meta)).fields}
    assert fields["tvmazeid"].kind == fields["tvmazetype"].kind == "deferred"
    by_number.assert_not_awaited()
    assert not meta.we_asked_tvmaze

    _assert_pair(await tracker.get_api_upload_data(meta), 987, 2)
    assert meta.tvmaze_episode_data["episode_id"] == 987 and meta.we_asked_tvmaze
    _assert_pair(await tracker.get_api_upload_data(meta), 987, 2)
    by_number.assert_awaited_once_with(42, 2, 3, meta)
    by_date.assert_not_awaited()


@pytest.mark.parametrize("stale", [{"show_id": 41}, {"season_number": 1}, {"episode_number": 2}])
async def test_correction_does_not_reuse_a_stale_episode(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], stale: dict[str, int]) -> None:
    by_number, _ = lookups
    by_number.return_value = {"episode_id": 987}
    meta = _episode(tvmaze_episode_data={**stale, "episode_id": 986})
    _assert_pair(await tracker.get_api_upload_data(meta), 987, 2)
    by_number.assert_awaited_once_with(42, 2, 3, meta)


async def test_special_can_use_season_zero(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock]) -> None:
    by_number, _ = lookups
    by_number.return_value = {"episode_id": 987}
    meta = Meta(category="TV", tvmaze_id=42, season_int=0, episode_int=3)
    _assert_pair(await tracker.get_api_upload_data(meta), 987, 2)
    by_number.assert_awaited_once_with(42, 0, 3, meta)


@pytest.mark.parametrize("dates", [{"manual_date": "2025-03-01"}, {"episode_airdate": "2025-03-01"}, {"tmdb_episode_data": {"air_date": "2025-03-01"}}])
async def test_date_only_episode_uses_date_lookup(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], dates: dict[str, Any]) -> None:
    by_number, by_date = lookups
    by_date.return_value = {"episode_id": 987}
    meta = Meta(category="TV", tvmaze_id=42, **dates)
    _assert_pair(await tracker.get_api_upload_data(meta), 987, 2)
    by_number.assert_not_awaited()
    by_date.assert_awaited_once_with(42, "2025-03-01")


@pytest.mark.parametrize("pack", [True, False])
@pytest.mark.parametrize("show_id", [0, "0", None, "", "bad", -1, True, 1.5])
async def test_invalid_show_id_omits_both_fields(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], pack: bool, show_id: Any) -> None:
    meta = Meta(category="TV", tvmaze_id=show_id, tv_pack=pack, season_int=1, episode_int=3)
    data = await tracker.get_api_upload_data(meta)
    assert "tvmazeid" not in data and "tvmazetype" not in data
    for lookup in lookups:
        lookup.assert_not_awaited()


@pytest.mark.parametrize("result", [None, {}, {"episode_id": 0}, {"episode_id": True}, {"episode_id": "bad"}])
async def test_missing_episode_does_not_substitute_show_id_or_retry(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], result: Any) -> None:
    by_number, _ = lookups
    by_number.return_value = result
    meta = _episode()
    for _attempt in range(2):
        data = await tracker.get_api_upload_data(meta)
        assert "tvmazeid" not in data and "tvmazetype" not in data
    by_number.assert_awaited_once()


@pytest.mark.parametrize("all_ids", [False, True])
async def test_failed_lookup_during_prep_is_not_repeated_at_upload(
    tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock], monkeypatch: pytest.MonkeyPatch, all_ids: bool
) -> None:
    meta = _episode(imdb_id=1234, tmdb_id=23, tvdb_id=34, manual_date="2025-03-01")
    tmdb = MagicMock(config={}, tmdb_other_meta=AsyncMock(return_value={"title": "Fictional show"}), get_episode_details=AsyncMock(return_value={}))
    tvdb = MagicMock(get_tvdb_episodes=AsyncMock(return_value=([], None)))
    monkeypatch.setattr(metadata_searching.imdb_manager, "get_imdb_info_api", AsyncMock(return_value={}))
    if all_ids:
        await metadata_searching.all_ids(meta, tvdb, tmdb)
    else:
        await metadata_searching.get_tv_data(meta, tvdb, tmdb)
    assert meta.we_asked_tvmaze
    data = await tracker.get_api_upload_data(meta)
    assert "tvmazeid" not in data and "tvmazetype" not in data
    lookups[0].assert_awaited_once_with(42, 2, 3, meta)
    lookups[1].assert_not_awaited()


async def test_missing_episode_coordinates_skip_lookup(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock]) -> None:
    data = await tracker.get_api_upload_data(Meta(category="TV", tvmaze_id=42))
    assert "tvmazeid" not in data and "tvmazetype" not in data
    for lookup in lookups:
        lookup.assert_not_awaited()


async def test_cookie_form_keeps_the_show_url(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock]) -> None:
    tracker.api_upload = False
    meta = _episode(tvmaze_episode_data={"episode_id": 987})
    data = await tracker.get_cookie_upload_data(meta)
    assert data["tvMazeURL"] == "https://www.tvmaze.com/shows/42"
    assert "tvmazeid" not in data and "tvmazetype" not in data
    for lookup in lookups:
        lookup.assert_not_awaited()


async def test_movie_and_anime_keep_their_existing_ids(tracker: TorrentLeech, lookups: tuple[AsyncMock, AsyncMock]) -> None:
    movie = await tracker.get_api_upload_data(Meta(category="MOVIE", tvmaze_id=42, imdb_tt="tt1234567"))
    anime = await tracker.get_api_upload_data(_episode(anime=True, mal_id=123))
    assert movie["imdb"] == "tt1234567"
    assert anime["animeid"] == "https://anilist.co/anime/123"
    for data in (movie, anime):
        assert "tvmazeid" not in data and "tvmazetype" not in data
    for lookup in lookups:
        lookup.assert_not_awaited()
