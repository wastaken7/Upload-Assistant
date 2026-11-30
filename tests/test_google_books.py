# ruff: noqa: S101
import asyncio
from typing import Any

import httpx
import pytest

from src import google_books
from src.google_books import GoogleBooksManager

VOLUMES: dict[str, Any] = {"totalItems": 1, "items": [{"id": "fakeVolume1", "volumeInfo": {"title": "A Fictional Book"}}]}


class FakeCache:
    def __init__(self, entry: Any) -> None:
        self.entry = entry
        self.saved: list[Any] = []

    async def get(self, *_key: str) -> Any:
        return self.entry

    async def set(self, *args: Any, **_kwargs: Any) -> None:
        self.saved.append(args[-1])


def _lookup(monkeypatch: pytest.MonkeyPatch, cached: Any) -> tuple[dict[str, Any] | None, FakeCache, list[httpx.Request]]:
    cache = FakeCache(cached)
    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=VOLUMES)

    monkeypatch.setattr(google_books, "cache_for", lambda _base_dir: cache)
    monkeypatch.setattr(google_books.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    result = asyncio.run(GoogleBooksManager().search_by_isbn("9780000000002"))
    return result, cache, requests


def test_the_edition_id_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    result, cache, _requests = _lookup(monkeypatch, {"title": "A Fictional Book", "google_books_id": "fakeVolume1"})
    assert result is not None and result["google_books_id"] == "fakeVolume1"
    assert cache.saved == []


def test_a_result_cached_without_the_edition_id_is_looked_up_again(monkeypatch: pytest.MonkeyPatch) -> None:
    result, cache, requests = _lookup(monkeypatch, {"title": "A Fictional Book"})
    assert len(requests) == 1
    assert result is not None and result["google_books_id"] == "fakeVolume1"
    assert cache.saved[0]["google_books_id"] == "fakeVolume1"
