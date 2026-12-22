"""Tests for the lookup performance changes (mocked HTTP only, fictional titles)."""

import asyncio
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from src import bluray_com, nfo, prowlarr
from src.sonarr import SonarrManager


class _MetaStub:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)

    def __contains__(self, key: str) -> bool:
        return key in self.__dict__


def _series_payload() -> list[dict[str, Any]]:
    return [{"tvdbId": 111, "imdbId": "tt0000001", "tmdbId": 222, "title": "Fictional Show", "year": 2001, "genres": ["Drama"]}]


def _sonarr_config(instances: int = 1) -> dict[str, Any]:
    default: dict[str, Any] = {}
    for i in range(instances):
        suffix = "" if i == 0 else f"_{i}"
        default[f"sonarr_api_key{suffix}"] = f"key{i}"
        default[f"sonarr_url{suffix}"] = f"http://sonarr{i}.invalid"
    return {"DEFAULT": default}


def _patch_async_client(monkeypatch: pytest.MonkeyPatch, handler: Any, created: list[int]) -> None:
    real = httpx.AsyncClient

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created.append(1)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def test_sonarr_reuses_one_client_across_instances_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "sonarr0.invalid":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=_series_payload())

    created: list[int] = []
    _patch_async_client(monkeypatch, handler, created)
    manager = SonarrManager(_sonarr_config(2))

    first = asyncio.run(manager.get_sonarr_data(tvdb_id=111))
    assert first is not None and first["tvdb_id"] == 111 and first["title"] == "Fictional Show"
    assert len(created) == 1
    assert calls == ["sonarr0.invalid", "sonarr1.invalid"]

    second = asyncio.run(manager.get_sonarr_data(tvdb_id=111))
    assert second == first and second is not first
    assert len(calls) == 2 and len(created) == 1


def test_sonarr_does_not_cache_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom") if state["fail"] else httpx.Response(200, json=_series_payload())

    _patch_async_client(monkeypatch, handler, [])
    manager = SonarrManager(_sonarr_config())
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=5)) is None
    state["fail"] = False
    result = asyncio.run(manager.get_sonarr_data(tvdb_id=5))
    assert result is not None and result["tmdb_id"] == 222


def test_sonarr_without_keys_returns_none() -> None:
    assert asyncio.run(SonarrManager({"DEFAULT": {}}).get_sonarr_data(tvdb_id=1)) is None


def test_sonarr_cache_isolates_nested_genres_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_series_payload())

    _patch_async_client(monkeypatch, handler, [])
    manager = SonarrManager(_sonarr_config())

    first = asyncio.run(manager.get_sonarr_data(tvdb_id=111))
    assert first is not None and first["genres"] == ["Drama"]
    first["genres"].append("Mutated")
    first["title"] = "Changed"

    second = asyncio.run(manager.get_sonarr_data(tvdb_id=111))
    assert second is not None
    assert second["genres"] == ["Drama"]
    assert second["title"] == "Fictional Show"
    assert second["genres"] is not first["genres"]
    second["genres"].clear()

    third = asyncio.run(manager.get_sonarr_data(tvdb_id=111))
    assert third is not None and third["genres"] == ["Drama"]
    assert calls == 1


def test_sonarr_cache_evicts_lru_entries_past_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        tvdb_id = int(request.url.params["tvdbId"])
        requested.append(tvdb_id)
        payload = _series_payload()
        payload[0]["tvdbId"] = tvdb_id
        return httpx.Response(200, json=payload)

    _patch_async_client(monkeypatch, handler, [])
    monkeypatch.setattr(SonarrManager, "_LOOKUP_CACHE_MAXSIZE", 2)
    manager = SonarrManager(_sonarr_config())

    assert asyncio.run(manager.get_sonarr_data(tvdb_id=1)) is not None
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=2)) is not None
    assert requested == [1, 2]

    # Touch key 1 so key 2 becomes the least recently used entry.
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=1)) is not None
    assert requested == [1, 2]

    # Inserting key 3 evicts key 2 while keeping cache size within bound.
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=3)) is not None
    assert requested == [1, 2, 3]
    assert len(manager._lookup_cache) == 2
    assert list(manager._lookup_cache) == [(1, None, None), (3, None, None)]

    # Key 1 is still cached; key 2 must be fetched again and evicts key 3.
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=1)) is not None
    assert requested == [1, 2, 3]
    assert asyncio.run(manager.get_sonarr_data(tvdb_id=2)) is not None
    assert requested == [1, 2, 3, 2]
    assert len(manager._lookup_cache) == 2
    assert list(manager._lookup_cache) == [(1, None, None), (2, None, None)]


def _prowlarr_transport(delay: float = 0.0, status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if delay:
            time.sleep(delay)
        if request.url.path.endswith("/indexer"):
            return httpx.Response(status_code, json=[])
        return httpx.Response(200, json={"version": "9.9.9"})

    return httpx.MockTransport(handler)


def _patch_sync_client(monkeypatch: pytest.MonkeyPatch, transport: httpx.MockTransport) -> None:
    real = httpx.Client

    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)


def test_prowlarr_status_version_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_sync_client(monkeypatch, _prowlarr_transport())
    report = prowlarr.fetch_prowlarr_credentials("http://prowlarr.invalid", "abc", {"AAA"}, include_status=True)
    assert report.version == "9.9.9"


def test_prowlarr_without_status_has_empty_version(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_sync_client(monkeypatch, _prowlarr_transport())
    assert prowlarr.fetch_prowlarr_credentials("http://prowlarr.invalid", "abc", {"AAA"}).version == ""


def test_prowlarr_error_mapping_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_sync_client(monkeypatch, _prowlarr_transport(status_code=401))
    with pytest.raises(prowlarr.ProwlarrError, match="rejected the API key"):
        prowlarr.fetch_prowlarr_credentials("http://prowlarr.invalid", "abc", {"AAA"}, include_status=True)


def test_prowlarr_invalid_url_raises() -> None:
    with pytest.raises(prowlarr.ProwlarrError):
        prowlarr.fetch_prowlarr_credentials("ftp://nope", "abc", {"AAA"}, include_status=True)


def test_nfo_service_resolution_unchanged_and_cached() -> None:
    services = {"Fictional Plus": "FP", "FP": "FP", "Imaginary Stream": "IS"}
    nfo._service_index.cache_clear()
    text = "Source: fictionalplus.example\nSource == Imaginary Stream"
    assert nfo.parse_nfo_streaming_service(text, services) == ("fictionalplus.example", "FP", "Fictional Plus")
    assert nfo.parse_nfo_streaming_service("Source: Imaginary", services) == ("Imaginary", "IS", "Imaginary Stream")
    assert nfo.parse_nfo_streaming_service("Source: nothing", services) is None
    nfo.parse_nfo_streaming_service(text, services)
    assert nfo._service_index.cache_info().hits >= 1


def test_bluray_cover_downloads_concurrent_and_ordered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        if "bad" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=b"img")

    created: list[int] = []
    _patch_async_client(monkeypatch, slow, created)
    urls = {"front": "http://img.invalid/front.jpg", "bad": "http://img.invalid/bad.jpg", "back": "http://img.invalid/back.jpg", "slip": "http://img.invalid/slip.jpg"}
    meta = _MetaStub(bluray_cover_urls=urls, base_dir=str(tmp_path), uuid="u", release_url="http://x.invalid/r")
    func = bluray_com.download_cover_images
    start = time.perf_counter()
    ok = asyncio.run(func(meta))
    elapsed = time.perf_counter() - start
    assert ok is True
    assert list(meta.downloaded_bluray_cover_paths) == ["front", "back", "slip"]
    assert elapsed < 0.6  # sequential would be >= 0.8
