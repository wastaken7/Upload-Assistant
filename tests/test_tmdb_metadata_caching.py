# ruff: noqa: S101
"""Tests for TMDB append_to_response collapsing and MetadataCache integration."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

import src.tmdb as tmdb
from src.metadata_cache import cache_for

pytestmark = pytest.mark.asyncio


def _make_full_movie_payload(*, include_images: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": 999101,
        "title": "Nebula Drift",
        "original_title": "Nebula Drift",
        "release_date": "2025-05-10",
        "runtime": 112,
        "imdb_id": "tt9991010",
        "overview": "A fictional survey crew charts a drifting nebula.",
        "original_language": "en",
        "origin_country": ["US"],
        "production_companies": [],
        "production_countries": [{"iso_3166_1": "US", "name": "United States"}],
        "genres": [{"id": 878, "name": "Science Fiction"}],
        "poster_path": "/nebula_poster.jpg",
        "backdrop_path": "/nebula_backdrop.jpg",
        "external_ids": {"imdb_id": "tt9991010", "tvdb_id": None},
        "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "nebulaTrailer1"}]},
        "keywords": {"keywords": [{"id": 1, "name": "space"}, {"id": 2, "name": "nebula"}]},
        "credits": {
            "cast": [{"name": "Aria Vance", "known_for_department": "Acting"}],
            "crew": [{"name": "Jules Mercer", "job": "Director", "known_for_department": "Directing"}],
        },
    }
    if include_images:
        payload["images"] = {"logos": [{"file_path": "/nebula_logo.png", "iso_639_1": "en"}]}
    return payload


async def test_tmdb_other_meta_collapses_calls_with_append_to_response_and_caches(monkeypatch, tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_get(_client, url: str, params: dict[str, Any] | None = None, **_kwargs):
        calls.append((url, dict(params or {})))
        return httpx.Response(200, json=_make_full_movie_payload(), request=httpx.Request("GET", url))

    monkeypatch.setattr(tmdb.httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"add_logo": False, "metadata_cache_dir": str(tmp_path / "cache")})

    config = {"DEFAULT": {"metadata_cache_dir": str(tmp_path / "cache")}}
    first = await tmdb.tmdb_other_meta(999101, category="MOVIE", base_dir=str(tmp_path), config=config)

    assert len(calls) == 1
    assert calls[0][0].endswith("/movie/999101")
    assert calls[0][1]["append_to_response"] == "external_ids,videos,keywords,credits"
    assert first["title"] == "Nebula Drift"
    assert first["imdb_id"] == 9991010
    assert first["youtube"] == "https://www.youtube.com/watch?v=nebulaTrailer1"
    assert first["keywords"] == ["space", "nebula"]
    assert first["tmdb_directors"] == ["Jules Mercer"]
    assert first["tmdb_cast"] == ["Aria Vance"]

    # Second call should be served completely from warm cache with 0 HTTP requests
    second = await tmdb.tmdb_other_meta(999101, category="MOVIE", base_dir=str(tmp_path), config=config)
    assert len(calls) == 1
    assert second["title"] == "Nebula Drift"
    assert second["youtube"] == first["youtube"]
    assert second["keywords"] == first["keywords"]


async def test_tmdb_other_meta_includes_images_when_add_logo_enabled(monkeypatch, tmp_path):
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_get(_client, url: str, params: dict[str, Any] | None = None, **_kwargs):
        calls.append((url, dict(params or {})))
        return httpx.Response(200, json=_make_full_movie_payload(include_images=True), request=httpx.Request("GET", url))

    monkeypatch.setattr(tmdb.httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"add_logo": True, "logo_language": "en"})

    config = {"DEFAULT": {"metadata_cache_dir": str(tmp_path / "cache")}}
    result = await tmdb.tmdb_other_meta(999101, category="MOVIE", base_dir=str(tmp_path), config=config)

    assert len(calls) == 1
    assert calls[0][1]["append_to_response"] == "external_ids,videos,keywords,credits,images"
    assert result["logo"] == "https://image.tmdb.org/t/p/original/nebula_logo.png"
    assert result["tmdb_logo"] == "nebula_logo.png"


async def test_tmdb_other_meta_falls_back_for_legacy_cached_entry_without_embedded_keys(monkeypatch, tmp_path):
    config = {"DEFAULT": {"metadata_cache_dir": str(tmp_path / "cache")}}
    cache = cache_for(tmp_path, config)
    legacy_payload = {
        "id": 999102,
        "title": "Legacy Comet",
        "original_title": "Legacy Comet",
        "release_date": "2024-03-01",
        "runtime": 98,
        "overview": "Cached before append_to_response existed.",
        "original_language": "en",
        "genres": [{"id": 18, "name": "Drama"}],
    }
    cache_key = json.dumps({"category": "MOVIE", "id": 999102}, sort_keys=True)
    await cache.set("tmdb", "main", cache_key, legacy_payload)

    fetched_urls: list[str] = []

    async def fake_get(_client, url: str, **_kwargs):
        fetched_urls.append(url)
        if url.endswith("/external_ids"):
            data: dict[str, Any] = {"imdb_id": "tt9991020"}
        elif url.endswith("/videos"):
            data = {"results": [{"site": "YouTube", "type": "Trailer", "key": "legacyKey"}]}
        elif url.endswith("/keywords"):
            data = {"keywords": [{"id": 1, "name": "comet"}]}
        elif url.endswith("/credits"):
            data = {"cast": [{"name": "Nora Quinn", "known_for_department": "Acting"}], "crew": []}
        elif url.endswith("/images"):
            data = {"logos": [{"file_path": "/legacy_logo.png", "iso_639_1": "en"}]}
        else:
            data = {}
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(tmdb.httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"add_logo": True, "logo_language": "en"})

    result = await tmdb.tmdb_other_meta(999102, category="MOVIE", base_dir=str(tmp_path), config=config)

    assert len(fetched_urls) == 5
    assert not any(url.endswith("/movie/999102") for url in fetched_urls)
    assert result["imdb_id"] == 9991020
    assert result["youtube"] == "https://www.youtube.com/watch?v=legacyKey"
    assert result["keywords"] == ["comet"]
    assert result["tmdb_cast"] == ["Nora Quinn"]
    assert result["tmdb_logo"] == "legacy_logo.png"


async def test_get_episode_details_caches_success_and_skips_errors(monkeypatch, tmp_path):
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, json={"status_message": "server error"})
        return httpx.Response(
            200,
            json={
                "name": "First Contact",
                "overview": "The crew receives a signal.",
                "air_date": "2025-01-15",
                "still_path": "/ep1.jpg",
                "episode_number": 1,
                "season_number": 1,
                "runtime": 48,
                "crew": [{"name": "Samira Patel", "job": "Director", "department": "Directing"}],
                "guest_stars": [],
                "external_ids": {"imdb_id": "tt9992001"},
            },
        )

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"metadata_cache_dir": str(tmp_path / "cache")})

    # First call fails with 500 -> must NOT be cached
    assert await tmdb.get_episode_details(77701, 1, 1) == {}
    # Second call succeeds -> cached
    ep = await tmdb.get_episode_details(77701, 1, 1)
    assert ep["name"] == "First Contact"
    assert ep["director"] == "Samira Patel"
    assert ep["imdb_id"] == "tt9992001"
    # Third call hits cache -> no extra HTTP call
    ep_cached = await tmdb.get_episode_details(77701, 1, 1)
    assert ep_cached == ep
    assert calls == 2


async def test_get_season_details_caches_success(monkeypatch, tmp_path):
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "_id": "s1",
                "id": 5001,
                "name": "Season 1",
                "season_number": 1,
                "episodes": [{"episode_number": 1, "name": "Pilot", "season_number": 1}],
                "images": {"posters": [{"file_path": "/s1.jpg"}]},
                "credits": {"cast": [{"name": "Kai Mercer"}]},
            },
        )

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"metadata_cache_dir": str(tmp_path / "cache")})

    first = await tmdb.get_season_details(77702, 1)
    second = await tmdb.get_season_details(77702, 1)

    assert first["name"] == "Season 1"
    assert second == first
    assert calls == 1


async def test_get_tmdb_translations_caches_positive_and_negative_results(monkeypatch, tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if "/movie/77703/" in str(request.url):
            return httpx.Response(200, json={"translations": [{"iso_639_1": "en", "data": {"title": "Solaris Echo"}}]})
        return httpx.Response(200, json={"translations": []})

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"metadata_cache_dir": str(tmp_path / "cache")})

    assert await tmdb.get_tmdb_translations(77703, "MOVIE", "en") == "Solaris Echo"
    assert await tmdb.get_tmdb_translations(77703, "MOVIE", "en") == "Solaris Echo"
    assert await tmdb.get_tmdb_translations(77704, "MOVIE", "en") == ""
    assert await tmdb.get_tmdb_translations(77704, "MOVIE", "en") == ""
    assert calls == 2


async def test_get_tmdb_from_imdb_caches_find_requests_and_respects_preference(monkeypatch, tmp_path):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        qs = parse_qs(urlparse(str(request.url)).query)
        assert qs["external_source"] == ["imdb_id"]
        return httpx.Response(
            200,
            json={
                "movie_results": [{"id": 88801, "original_language": "en"}],
                "tv_results": [{"id": 88802, "original_language": "ja"}],
            },
        )

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport, **kwargs))
    monkeypatch.setattr(tmdb, "tmdb_api_key", "test-key")
    monkeypatch.setattr(tmdb, "default_config", {"metadata_cache_dir": str(tmp_path / "cache")})

    res_movie = await tmdb.get_tmdb_from_imdb("tt8880001", category_preference="MOVIE")
    res_tv = await tmdb.get_tmdb_from_imdb("tt8880001", category_preference="TV")

    assert res_movie == ("MOVIE", 88801, "en", False)
    assert res_tv == ("TV", 88802, "ja", False)
    assert calls == 1
