# ruff: noqa: S101
from unittest.mock import AsyncMock

import httpx
import pytest

from src.meta import Meta
from src.tvmaze import cached_tvmaze_episode_id, tvmaze_manager

pytestmark = pytest.mark.asyncio


def _response(data: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data, request=httpx.Request("GET", "https://example.invalid/"))


@pytest.mark.parametrize("by_date", [False, True])
@pytest.mark.parametrize(("raw_id", "expected"), [(987, 987), ("987", 987), (None, None), (0, None), (-1, None), (True, None), ("invalid", None), (1.5, None)])
async def test_episode_id_comes_from_the_episode_not_the_show(monkeypatch: pytest.MonkeyPatch, by_date: bool, raw_id: object, expected: int | None) -> None:
    show_url = "https://api.tvmaze.com/shows/42"
    episode = {"id": raw_id, "name": "Fictional episode", "season": 2, "number": 3, "_links": {"show": {"href": show_url}}}
    get = AsyncMock(side_effect=[_response([episode] if by_date else episode), _response({"id": 42, "name": "Fictional show", "summary": None})])
    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    if by_date:
        result = await tvmaze_manager.get_tvmaze_episode_data_by_date(42, "2025-03-01")
        get.assert_any_await(f"{show_url}/episodesbydate", params={"date": "2025-03-01"}, timeout=10.0)
    else:
        result = await tvmaze_manager.get_tvmaze_episode_data(42, 2, 3)
        get.assert_any_await(f"{show_url}/episodebynumber", params={"season": 2, "number": 3}, timeout=10.0)

    assert result is not None
    assert result["episode_id"] == expected
    assert result["show_id"] == 42
    assert result["episode_name"] == "Fictional episode"
    assert result["series_name"] == "Fictional show"


@pytest.mark.parametrize("manual_date", ["2025-03-01", None])
async def test_number_not_found_preserves_episode_id_from_date_lookup(monkeypatch: pytest.MonkeyPatch, manual_date: str | None) -> None:
    meta = Meta(episode_int=3, manual_date=manual_date, tvdb_episode_id=77, tvdb_episode_data={"episodes": [{"id": 77, "aired": "2025-03-02"}]})
    get = AsyncMock(side_effect=[_response({}, 404), _response([{"id": 987, "number": None}])])
    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    result = await tvmaze_manager.get_tvmaze_episode_data(42, 0, 3, meta)

    assert result is not None and result["episode_id"] == 987
    meta.tvmaze_episode_data = result
    assert cached_tvmaze_episode_id(meta, 42) == 987
    get.assert_awaited_with("https://api.tvmaze.com/shows/42/episodesbydate", params={"date": manual_date or "2025-03-02"}, timeout=10.0)


async def test_shared_airdate_does_not_guess_an_episode_id(monkeypatch: pytest.MonkeyPatch) -> None:
    episodes = [{"id": 987, "name": "First"}, {"id": 988, "name": "Second"}]
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=_response(episodes)))

    result = await tvmaze_manager.get_tvmaze_episode_data_by_date(42, "2025-03-01")

    assert result is not None and result["episode_name"] == "First"
    assert result["episode_id"] is None
