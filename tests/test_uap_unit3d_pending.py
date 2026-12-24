"""Concurrent search + pending queue fetching in UNIT3D.search_existing (mocked HTTP only)."""

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from src.meta import Meta
from src.trackers.UNIT3D import clear_unsupported_pending_cache
from src.trackers.UNIT3D.aither import Aither
from src.trackers.UNIT3D.capybarabr import CapybaraBR

TMDB_ID = 424242


def _search_entry(torrent_id: str, name: str) -> dict[str, Any]:
    return {
        "id": torrent_id,
        "attributes": {
            "name": name,
            "size": 1,
            "type": "WEB-DL",
            "resolution": "1080p",
            "media_info": "Video\nFormat : AVC",
            "details_link": f"https://capybarabr.com/torrents/{torrent_id}",
        },
    }


def _pending_entry(torrent_id: str, name: str, tmdb_id: int = TMDB_ID) -> dict[str, Any]:
    return {"id": torrent_id, "name": name, "size": 1, "type": "WEB-DL", "resolution": "1080p", "tmdb_id": tmdb_id, "media_info": "Video"}


SEARCH_DATA = [
    _search_entry("1", "Fictional Voyage 2031 1080p WEB-DL H.264-NOGRPA"),
    _search_entry("2", "Fictional Voyage 2031 1080p WEB-DL H.264-NOGRPB"),
]
PENDING_DATA = [
    _pending_entry("9", "Fictional Voyage 2031 1080p WEB-DL H.264-NOGRPC"),
    _pending_entry("8", "Other Fiction 2030 1080p WEB-DL H.264-NOGRPD", tmdb_id=1),
]


class FakeClient:
    """Mocked httpx.AsyncClient: per-URL barrier, status, payload or exception; tracks concurrency."""

    def __init__(self, routes: dict[str, Any], barrier_count: int = 0) -> None:
        self.routes = routes
        self.barrier_count = barrier_count
        self._barrier: asyncio.Event | None = None
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        pass

    async def get(self, *, url: str, headers: dict[str, str], params: Any = None) -> httpx.Response:
        _ = (headers, params)
        self.calls.append(url)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.barrier_count > 1:
                if self._barrier is None:
                    self._barrier = asyncio.Event()
                if self.in_flight >= self.barrier_count:
                    self._barrier.set()
                else:
                    await asyncio.wait_for(self._barrier.wait(), timeout=2.0)
        finally:
            self.in_flight -= 1
        route = self.routes[url]
        if isinstance(route, BaseException):
            raise route
        status, payload = route
        return httpx.Response(status, json=payload, request=httpx.Request("GET", url))


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    clear_unsupported_pending_cache()
    yield
    clear_unsupported_pending_cache()


def _install(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> None:
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient", lambda **_kwargs: client)


def _tracker() -> CapybaraBR:
    return CapybaraBR({"TRACKERS": {"CAPYBARABR": {"api_key": "test-key"}}})


def _meta() -> Meta:
    return Meta(category="MOVIE", tmdb=TMDB_ID, resolution="1080p", type="WEBDL")


def _routes(tracker: CapybaraBR, pending: Any) -> dict[str, Any]:
    return {tracker.search_url: (200, {"data": SEARCH_DATA}), tracker.pending_url: pending}


def test_search_and_pending_fetch_concurrently_and_keep_order(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()
    client = FakeClient(_routes(tracker, (200, {"data": PENDING_DATA})), barrier_count=2)
    _install(monkeypatch, client)

    dupes = asyncio.run(tracker.search_existing(_meta()))

    assert client.max_in_flight == 2  # noqa: S101
    assert client.calls == [tracker.search_url, tracker.pending_url]  # noqa: S101
    # Search results first, then pending ones; pending entries for other TMDB ids are dropped.
    assert [d["id"] for d in dupes] == ["1", "2", "9"]  # noqa: S101
    assert dupes[0]["link"] == "https://capybarabr.com/torrents/1"  # noqa: S101
    assert dupes[2]["link"] == f"{tracker.base_url}/torrents/pending"  # noqa: S101


@pytest.mark.parametrize(
    "pending",
    [
        httpx.ConnectTimeout("timed out"),
        (500, {"message": "error"}),
        (200, {"data": None}),
        (200, {"data": [None, {"tmdb_id": TMDB_ID, "files": None}]}),
        (200, "not a queue"),
    ],
    ids=["exception", "http-500", "missing-list", "bad-rows", "bad-shape"],
)
def test_pending_failure_keeps_search_results(monkeypatch: pytest.MonkeyPatch, pending: Any) -> None:
    tracker = _tracker()
    client = FakeClient(_routes(tracker, pending))
    _install(monkeypatch, client)

    dupes = asyncio.run(tracker.search_existing(_meta()))

    assert [d["id"] for d in dupes] == ["1", "2"]  # noqa: S101
    # A transient failure is not cached: the next search tries the queue again.
    asyncio.run(tracker.search_existing(_meta()))
    assert client.calls.count(tracker.pending_url) == 2  # noqa: S101


def test_search_failure_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()
    routes = _routes(tracker, (200, {"data": PENDING_DATA}))
    routes[tracker.search_url] = (500, {"message": "error"})
    _install(monkeypatch, FakeClient(routes))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(tracker.search_existing(_meta()))


@pytest.mark.parametrize("status", [404, 405, 501])
def test_unsupported_pending_status_is_cached_for_session(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    tracker = _tracker()
    client = FakeClient(_routes(tracker, (status, {"message": "nope"})))
    _install(monkeypatch, client)

    first = asyncio.run(tracker.search_existing(_meta()))
    second = asyncio.run(tracker.search_existing(_meta()))

    assert [d["id"] for d in first] == ["1", "2"]  # noqa: S101
    assert [d["id"] for d in second] == ["1", "2"]  # noqa: S101
    assert client.calls == [tracker.search_url, tracker.pending_url, tracker.search_url]  # noqa: S101

    clear_unsupported_pending_cache()
    asyncio.run(tracker.search_existing(_meta()))
    assert client.calls[-2:] == [tracker.search_url, tracker.pending_url]  # noqa: S101


def test_unsupported_cache_is_per_tracker(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()
    client = FakeClient(_routes(tracker, (404, {})))
    _install(monkeypatch, client)
    asyncio.run(tracker.search_existing(_meta()))

    other = _tracker()
    other.tracker = "OTHERCAPY"
    asyncio.run(other.search_existing(_meta()))

    assert client.calls.count(tracker.pending_url) == 2  # noqa: S101


def test_single_url_search_skips_gather(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = Aither({"TRACKERS": {"AITHER": {"api_key": "test-key"}}})
    client = FakeClient({tracker.search_url: (200, {"data": SEARCH_DATA})})
    _install(monkeypatch, client)

    async def fail_gather(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("gather used for a single URL")

    monkeypatch.setattr("src.trackers.UNIT3D.asyncio.gather", fail_gather)

    dupes = asyncio.run(tracker.search_existing(_meta()))

    assert client.calls == [tracker.search_url]  # noqa: S101
    assert [d["id"] for d in dupes] == ["1", "2"]  # noqa: S101


def test_nullable_file_list_keeps_a_valid_pending_match(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()
    row = {**_pending_entry("9", "Fictional Voyage 2031 1080p WEB-DL"), "files": None}
    _install(monkeypatch, FakeClient(_routes(tracker, (200, {"data": [row]}))))

    dupes = asyncio.run(tracker.search_existing(_meta()))

    assert [dupe["id"] for dupe in dupes] == ["1", "2", "9"]  # noqa: S101
    assert dupes[-1]["files"] == []  # noqa: S101


def test_fatal_base_exception_on_pending_is_not_swallowed_by_search_error(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()
    routes = {
        tracker.search_url: httpx.ConnectTimeout("search failed"),
        tracker.pending_url: asyncio.CancelledError(),
    }
    _install(monkeypatch, FakeClient(routes))

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tracker.search_existing(_meta()))


def test_single_pending_url_error_is_caught_by_warning_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker()

    async def pending_only(_meta: Meta, request_params: Any) -> list[tuple[str, Any, bool]]:
        return [(tracker.pending_url, request_params, True)]

    monkeypatch.setattr(tracker, "get_search_urls", pending_only)
    _install(monkeypatch, FakeClient({tracker.pending_url: httpx.ConnectTimeout("pending timed out")}))

    assert asyncio.run(tracker.search_existing(_meta())) == []  # noqa: S101
