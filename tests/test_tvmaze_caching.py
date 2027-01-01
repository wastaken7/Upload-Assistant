# ruff: noqa: S101
"""Tests for TVMaze episode lookup caching and embedded show handling."""

from __future__ import annotations

import httpx
import pytest

import src.tvmaze as tvmaze_module
from src.meta import Meta
from src.tvmaze import TvmazeManager

pytestmark = pytest.mark.asyncio


async def test_tvmaze_episode_uses_embedded_show_and_caches(monkeypatch, tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "name": "Orbital Dawn",
                "summary": "<p>The station wakes up.</p>",
                "season": 1,
                "number": 2,
                "airdate": "2025-04-02",
                "runtime": 45,
                "image": {"original": "https://example.invalid/ep.jpg", "medium": "https://example.invalid/ep_m.jpg"},
                "_links": {"show": {"href": "https://api.tvmaze.com/shows/555", "name": "Orbit Chronicles"}},
                "_embedded": {
                    "show": {
                        "name": "Orbit Chronicles",
                        "summary": "<p>A fictional sci-fi series.</p>",
                        "image": {"original": "https://example.invalid/show.jpg", "medium": "https://example.invalid/show_m.jpg"},
                    }
                },
            },
        )

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tvmaze_module.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))

    meta = Meta(base_dir=str(tmp_path))
    manager = TvmazeManager()
    first = await manager.get_tvmaze_episode_data(555, 1, 2, meta=meta)
    second = await manager.get_tvmaze_episode_data(555, 1, 2, meta=meta)

    assert len(calls) == 1
    assert "embed=show" in calls[0]
    assert first is not None
    assert first["episode_name"] == "Orbital Dawn"
    assert first["overview"] == "The station wakes up."
    assert first["series_name"] == "Orbit Chronicles"
    assert first["series_overview"] == "A fictional sci-fi series."
    assert first["series_image"] == "https://example.invalid/show.jpg"
    assert second == first


async def test_tvmaze_episode_falls_back_to_show_href_and_caches_both(monkeypatch, tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "episodebynumber" in url:
            return httpx.Response(
                200,
                json={
                    "name": "Signal Lost",
                    "summary": "<p>Comms go dark.</p>",
                    "season": 1,
                    "number": 3,
                    "airdate": "2025-04-09",
                    "runtime": 44,
                    "_links": {"show": {"href": "https://api.tvmaze.com/shows/556", "name": "Signal Horizon"}},
                },
            )
        if url == "https://api.tvmaze.com/shows/556":
            return httpx.Response(200, json={"name": "Signal Horizon", "summary": "<p>Deep space drama.</p>"})
        return httpx.Response(404)

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tvmaze_module.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))

    meta = Meta(base_dir=str(tmp_path))
    manager = TvmazeManager()
    first = await manager.get_tvmaze_episode_data(556, 1, 3, meta=meta)
    second = await manager.get_tvmaze_episode_data(556, 1, 3, meta=meta)

    assert len(calls) == 2
    assert first is not None
    assert first["series_name"] == "Signal Horizon"
    assert first["series_overview"] == "Deep space drama."
    assert second == first


async def test_tvmaze_404_falls_back_to_date_lookup_and_caches(monkeypatch, tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "episodebynumber" in url:
            return httpx.Response(404)
        if "episodesbydate" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "Daily Dispatch",
                        "summary": "<p>A daily broadcast.</p>",
                        "season": 2,
                        "number": 10,
                        "airdate": "2025-05-01",
                        "runtime": 30,
                        "_embedded": {"show": {"name": "Starlight News", "summary": "<p>Nightly updates.</p>"}},
                    }
                ],
            )
        return httpx.Response(404)

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tvmaze_module.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))

    meta = Meta(base_dir=str(tmp_path), manual_date="2025-05-01")
    manager = TvmazeManager()
    first = await manager.get_tvmaze_episode_data(557, 2, 99, meta=meta)
    second = await manager.get_tvmaze_episode_data(557, 2, 99, meta=meta)

    assert len(calls) == 2
    assert first is not None
    assert first["episode_name"] == "Daily Dispatch"
    assert first["series_name"] == "Starlight News"
    assert second == first


@pytest.mark.parametrize(
    ("status", "expect_fallback"),
    [(500, False), (429, False), (404, True)],
)
async def test_tvmaze_date_fallback_only_on_404(monkeypatch, tmp_path, status, expect_fallback):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "episodebynumber" in url:
            return httpx.Response(status)
        if "episodesbydate" in url:
            # Two episodes share the airdate; picking the first would be wrong for S01E02.
            return httpx.Response(
                200,
                json=[
                    {"name": "Pilot", "season": 1, "number": 1, "airdate": "2025-06-01"},
                    {"name": "Second", "season": 1, "number": 2, "airdate": "2025-06-01"},
                ],
            )
        return httpx.Response(404)

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tvmaze_module.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))

    meta = Meta(base_dir=str(tmp_path), manual_date="2025-06-01")
    manager = TvmazeManager()
    result = await manager.get_tvmaze_episode_data(558, 1, 2, meta=meta)

    date_calls = [c for c in calls if "episodesbydate" in c]
    if expect_fallback:
        assert len(date_calls) == 1
        assert result is not None
        assert result["episode_name"] == "Pilot"
    else:
        assert date_calls == []
        assert result is None
        # Transient failures must not be negatively cached: a retry hits the network again.
        await manager.get_tvmaze_episode_data(558, 1, 2, meta=meta)
        assert sum("episodebynumber" in c for c in calls) == 2
