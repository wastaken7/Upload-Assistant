# ruff: noqa: S101
# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
"""UNIT3D ``/api/requests/filter`` matching: bounty surfacing, session caching, concurrency.

All HTTP goes through ``httpx.MockTransport``; nothing touches the network.
"""

import asyncio
import json
import logging
import ssl
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from src.meta import Meta
from src.trackers.UNIT3D import requests_api
from src.trackersetup import TrackerSetup

Handler = Callable[[httpx.Request], Any]

TRACKERS = ("ALPHA", "BRAVO", "CHARLIE")
CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {name: {"api_key": f" key-{name.lower()} "} for name in (*TRACKERS, "HAWKEUNO")}}


def _url(tracker: str) -> str:
    return f"https://{tracker.lower()}.example.invalid/api/requests/filter"


def _row(request_id: int, name: str, bounty: Any, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": request_id,
        "name": name,
        "description": "Fictional request",
        "category_id": 1,
        "type_id": 3,
        "resolution_id": 3,
        "bounty": bounty,
        "status": 0,
        "claimed": None,
        "season_number": None,
        "episode_number": None,
    }
    row.update(extra)
    return row


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    requests_api.reset_unsupported_cache()
    monkeypatch.setattr(requests_api, "observe_tracker_response", lambda *_args, **_kwargs: None)
    yield
    requests_api.reset_unsupported_cache()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], list[httpx.Request]]:
    """Route the helper's client through a mock transport and record every request."""

    def install(handler: Handler) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        async def wrapped(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            result = handler(request)
            if asyncio.iscoroutine(result):
                result = await result
            return result

        monkeypatch.setattr(requests_api, "_new_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(wrapped)))
        return seen

    return install


@pytest.fixture
def log_lines() -> Iterator[list[str]]:
    lines: list[str] = []

    class _Collector(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = _Collector(level=logging.DEBUG)
    logger = logging.getLogger("UploadAssistant")
    logger.addHandler(handler)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)


# --- formatting & ordering -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bounty", "votes", "expected"),
    [
        (5000, None, "5,000"),
        ("12500.00", 3, "12,500 (3 votes)"),
        (1250.5, 1, "1,250.5 (1 vote)"),
        ("1,000", 0, "1,000"),
        (None, None, "none"),
        ("", 2, "none (2 votes)"),
        ("lots", None, "lots"),
        (5000, "4", "5,000 (4 votes)"),
        (5000, "1", "5,000 (1 vote)"),
        (5000, " 12 ", "5,000 (12 votes)"),
        (5000, "0", "5,000"),
        (5000, "-3", "5,000"),
        (5000, "3.5", "5,000"),
        (5000, "1_0", "5,000"),
        (5000, "many", "5,000"),
        (5000, "", "5,000"),
        (5000, True, "5,000"),
        (5000, False, "5,000"),
        ("nan", None, "nan"),
        ("inf", None, "inf"),
        (float("nan"), None, "nan"),
        (float("inf"), None, "inf"),
        (float("-inf"), None, "-inf"),
    ],
)
def test_format_bounty(bounty: Any, votes: Any, expected: str) -> None:
    assert requests_api.format_bounty(bounty, votes) == expected


@pytest.mark.parametrize("raw", [float("nan"), float("inf"), float("-inf"), "nan", "NaN", "inf", "-inf", "Infinity", " -Infinity "])
def test_bounty_value_treats_non_finite_as_zero(raw: Any) -> None:
    assert requests_api.bounty_value(raw) == 0.0


def test_sort_by_bounty_is_descending_and_stable() -> None:
    rows = [{"id": 1, "bounty": "100"}, {"id": 2, "bounty": None}, {"id": 3, "bounty": 9000}, {"id": 4, "bounty": "100.00"}, {"id": 5, "bounty": "junk"}]
    assert [r["id"] for r in requests_api.sort_by_bounty(rows)] == [3, 1, 4, 2, 5]


def test_sort_by_bounty_handles_non_finite_values_deterministically() -> None:
    rows = [
        {"id": 1, "bounty": "100"},
        {"id": 2, "bounty": float("nan")},
        {"id": 3, "bounty": 9000},
        {"id": 4, "bounty": "nan"},
        {"id": 5, "bounty": float("inf")},
        {"id": 6, "bounty": "-inf"},
        {"id": 7, "bounty": 500},
    ]
    assert [r["id"] for r in requests_api.sort_by_bounty(rows)] == [3, 7, 1, 2, 4, 5, 6]


def test_request_web_url() -> None:
    assert requests_api.request_web_url(_url("ALPHA"), 42) == "https://alpha.example.invalid/requests/42"


def test_parse_request_items_shapes() -> None:
    assert requests_api.parse_request_items("ALPHA", ["not", "a", "dict"]) is None
    assert requests_api.parse_request_items("ALPHA", {"data": "nope"}) is None
    parsed = requests_api.parse_request_items("ALPHA", {"results": [_row(7, "The Quiet Lantern", 10, votes=4), "skip-me"]})
    assert parsed is not None and len(parsed) == 1
    assert parsed[0] == {
        "id": 7,
        "name": "The Quiet Lantern",
        "description": "Fictional request",
        "category": 1,
        "type": 3,
        "resolution": 3,
        "bounty": 10,
        "votes": 4,
        "status": 0,
        "claimed": None,
        "season": None,
        "episode": None,
    }


def test_fetch_returns_requests_sorted_by_bounty(calls: Callable[[Handler], list[httpx.Request]]) -> None:
    payload = {"data": [_row(1, "Paper Moons", "250.00"), _row(2, "Paper Moons", "5000.00", votes=7), _row(3, "Paper Moons", 1000)]}
    seen = calls(lambda _req: httpx.Response(200, json=payload))

    result = asyncio.run(requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=4242), "alpha", _url("ALPHA")))

    assert [r["id"] for r in result] == [2, 3, 1]
    assert result[0]["votes"] == 7
    assert len(seen) == 1
    assert seen[0].url.params["tmdb"] == "4242"
    assert seen[0].headers["Authorization"] == "Bearer key-alpha"


def test_fetch_hawkeuno_uses_tmdbid_and_jsonapi_attributes(calls: Callable[[Handler], list[httpx.Request]]) -> None:
    payload = {"data": [{"id": "99", "attributes": _row(0, "Harbor of Glass", 300)}]}
    seen = calls(lambda _req: httpx.Response(200, json=payload))

    result = asyncio.run(requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=17), "HAWKEUNO", _url("HAWKEUNO")))

    assert seen[0].url.params["tmdbId"] == "17"
    assert result[0]["id"] == "99" and result[0]["name"] == "Harbor of Glass"


def test_fetch_without_tmdb_makes_no_request(calls: Callable[[Handler], list[httpx.Request]]) -> None:
    seen = calls(lambda _req: httpx.Response(200, json={"data": []}))
    assert asyncio.run(requests_api.fetch_unit3d_requests(CONFIG, Meta(), "ALPHA", _url("ALPHA"))) == []
    assert seen == []


# --- unsupported-endpoint caching & error handling ---------------------------------------------


@pytest.mark.parametrize("status", [404, 405, 501])
def test_unsupported_status_is_cached_for_the_session(calls: Callable[[Handler], list[httpx.Request]], log_lines: list[str], status: int) -> None:
    seen = calls(lambda _req: httpx.Response(status))

    async def run() -> list[list[dict[str, Any]]]:
        return [await requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "ALPHA", _url("ALPHA")) for _ in range(3)]

    assert asyncio.run(run()) == [[], [], []]
    assert len(seen) == 1
    assert requests_api.is_unsupported("alpha", _url("ALPHA"))
    assert sum("does not support request search" in line for line in log_lines) == 1


def test_unsupported_cache_is_per_tracker(calls: Callable[[Handler], list[httpx.Request]]) -> None:
    seen = calls(lambda req: httpx.Response(404) if req.url.host.startswith("alpha") else httpx.Response(200, json={"data": [_row(1, "Ember Road", 10)]}))

    async def run() -> None:
        await requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "ALPHA", _url("ALPHA"))
        assert await requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "BRAVO", _url("BRAVO"))
        assert await requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "BRAVO", _url("BRAVO"))

    asyncio.run(run())
    assert [req.url.host for req in seen] == ["alpha.example.invalid", "bravo.example.invalid", "bravo.example.invalid"]


def test_transient_errors_are_not_cached(calls: Callable[[Handler], list[httpx.Request]]) -> None:
    seen = calls(lambda _req: httpx.Response(500))

    async def run() -> None:
        for _ in range(2):
            assert await requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "ALPHA", _url("ALPHA")) == []

    asyncio.run(run())
    assert len(seen) == 2
    assert not requests_api.is_unsupported("ALPHA", _url("ALPHA"))


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=req)), id="timeout"),
        pytest.param(lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused", request=req)), id="connect-error"),
        pytest.param(lambda _req: httpx.Response(200, content=b"<html>maintenance</html>"), id="non-json"),
        pytest.param(lambda _req: httpx.Response(200, json=["unexpected"]), id="non-dict-json"),
    ],
)
def test_errors_degrade_to_empty_list(calls: Callable[[Handler], list[httpx.Request]], handler: Handler) -> None:
    calls(handler)
    assert asyncio.run(requests_api.fetch_unit3d_requests(CONFIG, Meta(tmdb=5), "ALPHA", _url("ALPHA"))) == []
    assert not requests_api.is_unsupported("ALPHA", _url("ALPHA"))


# --- end-to-end through TrackerSetup.tracker_request ------------------------------------------


class _FakeUnit3D:
    def __init__(self, tracker: str) -> None:
        self.requests_url = _url(tracker)

    async def get_type_id(self, _meta: Meta, mapping_only: bool = False) -> dict[str, Any]:
        return {"ENCODE": 3} if mapping_only else {"type_id": 3}

    async def get_resolution_id(self, _meta: Meta, mapping_only: bool = False) -> dict[str, Any]:
        _ = mapping_only
        return {"1080p": 3}

    async def get_category_id(self, _meta: Meta, mapping_only: bool = False) -> dict[str, Any]:
        _ = mapping_only
        return {"MOVIE": 1}


def _setup(monkeypatch: pytest.MonkeyPatch) -> TrackerSetup:
    setup = TrackerSetup(CONFIG)
    monkeypatch.setattr(setup, "_create_tracker_instance", lambda name: _FakeUnit3D(name))
    return setup


def _movie_meta(tmp_path: Path) -> Meta:
    return Meta(tmdb=31337, category="MOVIE", type="ENCODE", resolution="1080p", uuid="Fictional.Film.2031.1080p", path="/media/fictional", base_dir=str(tmp_path))


def test_tracker_request_checks_trackers_concurrently(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls: Callable[[Handler], list[httpx.Request]], log_lines: list[str]
) -> None:
    in_flight = 0
    max_in_flight = 0

    async def run() -> list[httpx.Request]:
        nonlocal in_flight, max_in_flight
        overlap_reached = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                if in_flight >= 2:
                    overlap_reached.set()
                else:
                    await asyncio.wait_for(overlap_reached.wait(), timeout=2.0)
                bounty = {"alpha": 750, "bravo": "15000.00", "charlie": 40}[request.url.host.split(".")[0]]
                return httpx.Response(200, json={"data": [_row(11, "Fictional Film", bounty, votes=2)]})
            finally:
                in_flight -= 1

        seen = calls(handler)
        setup = _setup(monkeypatch)
        await setup.tracker_request(_movie_meta(tmp_path), list(TRACKERS))
        return seen

    seen = asyncio.run(run())

    assert len(seen) == 3
    assert max_in_flight >= 2, f"expected concurrent tracker lookups, saw max_in_flight={max_in_flight}"
    assert in_flight == 0
    exact = [line for line in log_lines if "Found exact request match" in line]
    assert len(exact) == 3
    assert any("BRAVO" in line and "15,000 (2 votes)" in line for line in exact)
    saved = json.loads((tmp_path / "tmp" / "BRAVO_request_results.json").read_text(encoding="utf-8"))
    assert saved[0]["url"] == "https://bravo.example.invalid/requests/11"
    assert saved[0]["bounty"] == "15000.00"


def test_tracker_request_records_highest_bounty_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls: Callable[[Handler], list[httpx.Request]], log_lines: list[str]
) -> None:
    payload = {"data": [_row(1, "Fictional Film", 100), _row(2, "Fictional Film", "9000.00", votes=5), _row(3, "Fictional Film", 2500)]}
    calls(lambda _req: httpx.Response(200, json=payload))

    asyncio.run(_setup(monkeypatch).tracker_request(_movie_meta(tmp_path), "ALPHA"))

    exact = [line for line in log_lines if "Found exact request match" in line]
    assert ["9,000 (5 votes)" in exact[0], "2,500" in exact[1], "100" in exact[2]] == [True, True, True]
    saved = json.loads((tmp_path / "tmp" / "ALPHA_request_results.json").read_text(encoding="utf-8"))
    assert [entry["url"] for entry in saved] == ["https://alpha.example.invalid/requests/2"]


@pytest.mark.parametrize(
    ("rows", "expected_id"),
    [
        pytest.param([_row(1, "Fictional Film 2160p", 9000, resolution_id=1), _row(2, "Fictional Film 1080p", 100)], 2, id="exact-beats-higher-bounty-partial"),
        pytest.param(
            [_row(1, "Fictional Film 2160p", 9000, resolution_id=1), _row(2, "Fictional Film 1080p", 100), _row(3, "Fictional Film 1080p", "400.00")],
            3,
            id="highest-bounty-exact-wins",
        ),
        pytest.param(
            [_row(1, "Fictional Film 2160p", 300, resolution_id=1), _row(2, "Fictional Film 2160p", 9000, resolution_id=1)], 2, id="highest-bounty-partial-without-exact"
        ),
    ],
)
def test_tracker_request_prefers_exact_over_higher_bounty_partial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls: Callable[[Handler], list[httpx.Request]], rows: list[dict[str, Any]], expected_id: int
) -> None:
    calls(lambda _req: httpx.Response(200, json={"data": rows}))

    asyncio.run(_setup(monkeypatch).tracker_request(_movie_meta(tmp_path), "ALPHA"))

    saved = json.loads((tmp_path / "tmp" / "ALPHA_request_results.json").read_text(encoding="utf-8"))
    assert [entry["url"] for entry in saved] == [f"https://alpha.example.invalid/requests/{expected_id}"]


def test_tracker_request_skips_unsupported_tracker_on_later_items(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls: Callable[[Handler], list[httpx.Request]]) -> None:
    seen = calls(lambda req: httpx.Response(405) if req.url.host.startswith("charlie") else httpx.Response(200, json={"data": []}))
    setup = _setup(monkeypatch)

    async def queue() -> None:
        for _ in range(4):
            await setup.tracker_request(_movie_meta(tmp_path), list(TRACKERS))

    asyncio.run(queue())
    hosts = [req.url.host.split(".")[0] for req in seen]
    assert hosts.count("charlie") == 1
    assert hosts.count("alpha") == hosts.count("bravo") == 4


def test_malformed_hawke_attributes_do_not_discard_valid_requests() -> None:
    rows = [{"id": "1", "attributes": None}, {"id": "2", "attributes": {"name": "Valid"}}]
    parsed = requests_api.parse_request_items("HAWKEUNO", {"data": rows})
    assert parsed is not None
    assert [row["name"] for row in parsed] == ["Valid"]


@pytest.mark.parametrize(
    "bad_config",
    [
        pytest.param({}, id="missing-trackers"),
        pytest.param({"TRACKERS": {}}, id="missing-tracker"),
        pytest.param({"TRACKERS": {"ALPHA": {}}}, id="missing-api-key"),
        pytest.param({"TRACKERS": {"ALPHA": {"api_key": None}}}, id="none-api-key"),
        pytest.param({"TRACKERS": {"ALPHA": {"api_key": "   "}}}, id="blank-api-key"),
    ],
)
def test_missing_or_invalid_api_key_returns_empty_without_raising(calls: Callable[[Handler], list[httpx.Request]], bad_config: dict[str, Any]) -> None:
    seen = calls(lambda _req: httpx.Response(200, json={"data": [_row(1, "Never Sent", 10)]}))
    assert asyncio.run(requests_api.fetch_unit3d_requests(bad_config, Meta(tmdb=5), "ALPHA", _url("ALPHA"))) == []
    assert seen == []


def test_fetch_parses_json_once_and_passes_payload_to_observer(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"data": [_row(1, "Single Parse", 500)], "api_key": {"expires_at": "2027-01-01T00:00:00+00:00"}}
    json_calls = 0

    class _CountingResponse(httpx.Response):
        def json(self, **kwargs: Any) -> Any:
            nonlocal json_calls
            json_calls += 1
            return super().json(**kwargs)

    class _SingleClient:
        async def __aenter__(self) -> _SingleClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            pass

        async def get(self, *, url: str, headers: dict[str, str], params: Any = None) -> httpx.Response:
            _ = (headers, params)
            return _CountingResponse(200, json=payload, request=httpx.Request("GET", url))

    observe = Mock()
    monkeypatch.setattr(requests_api, "observe_tracker_response", observe)
    monkeypatch.setattr(requests_api, "_new_client", _SingleClient)
    meta = Meta(tmdb=42)

    result = asyncio.run(requests_api.fetch_unit3d_requests(CONFIG, meta, "ALPHA", _url("ALPHA")))

    assert [r["id"] for r in result] == [1]
    assert json_calls == 1
    observe.assert_called_once()
    assert observe.call_args.kwargs == {"payload": payload}


def test_shared_ssl_context_and_new_client_reuse_context() -> None:
    ctx1 = requests_api.shared_ssl_context()
    ctx2 = requests_api.shared_ssl_context()
    assert isinstance(ctx1, ssl.SSLContext)
    assert ctx1 is ctx2

    async def check_client() -> None:
        async with requests_api._new_client() as client:
            assert isinstance(client, httpx.AsyncClient)
            assert client.timeout == httpx.Timeout(10.0)

    asyncio.run(check_client())
