# ruff: noqa: S101
"""UNIT3D native slot-check helpers (mocked HTTP, fictional titles)."""

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from src.meta import Meta
from src.slot_rules.trackers.seedcore import SLOT_DECISION_KEY
from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.api_helpers import fetch_native_slot, gather_with_slot, parse_slot_answer, reset_unsupported_slot_urls, supports_native_slot
from src.trackers.UNIT3D.seedcore import SeedCore

SLOT = "https://example.invalid/api/torrents/check-slot"


class Resp:
    def __init__(self, status: int, payload: Any) -> None:
        self.status_code = status
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Client:
    def __init__(self, resp: Any, log: list[str]) -> None:
        self.resp, self.log = resp, log

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_a: Any) -> None:
        pass

    async def get(self, url: str = "", **_kw: Any) -> Resp:
        self.log.append(url)
        if isinstance(self.resp, Exception):
            raise self.resp
        if url.endswith("/check-slot"):
            return self.resp
        return Resp(200, {"data": []})


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    reset_unsupported_slot_urls()
    yield
    reset_unsupported_slot_urls()


def patch(monkeypatch: pytest.MonkeyPatch, resp: Any) -> list[str]:
    log: list[str] = []
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_k: Client(resp, log))
    return log


def test_supports_native_slot_is_opt_in() -> None:
    assert not supports_native_slot(UNIT3D)
    assert supports_native_slot(SeedCore)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"available": True}, (True, "")),
        ({"available": False, "message": " taken "}, (False, "taken")),
        ({"data": {"available": True, "message": "ok"}}, (True, "ok")),
        ({"available": "yes"}, None),
        ({"message": "?"}, None),
        ([], None),
        (None, None),
    ],
)
def test_parse_slot_answer(payload: object, expected: object) -> None:
    assert parse_slot_answer(payload) == expected


def test_fetch_returns_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, Resp(200, {"available": False, "message": "Slot of Moonlit Harbor taken"}))
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) == (False, "Slot of Moonlit Harbor taken")


def test_empty_slot_url_makes_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch(monkeypatch, Resp(200, {"available": True}))
    assert asyncio.run(fetch_native_slot("T", "", "k", {})) is None
    assert log == []


@pytest.mark.parametrize("status", [404, 405, 501])
def test_unsupported_endpoint_is_remembered(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    log = patch(monkeypatch, Resp(status, {"message": "nope"}))
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None
    assert log == [SLOT]


def test_transient_errors_are_not_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch(monkeypatch, Resp(500, {}))
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None
    assert len(log) == 2


def test_network_error_and_bad_json_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    patch(monkeypatch, httpx.ConnectError("down"))
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None
    patch(monkeypatch, Resp(200, ValueError("bad")))
    assert asyncio.run(fetch_native_slot("T", SLOT, "k", {})) is None


def test_gather_survives_slot_failure() -> None:
    async def ok() -> str:
        return "dupes"

    async def boom() -> None:
        raise RuntimeError("x")

    assert asyncio.run(gather_with_slot(ok(), boom())) == ("dupes", None)


def test_gather_propagates_search_failure() -> None:
    async def ok() -> int:
        return 1

    async def boom() -> None:
        raise RuntimeError("search")

    with pytest.raises(RuntimeError, match="search"):
        asyncio.run(gather_with_slot(boom(), ok()))


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_gather_reraises_base_exception_from_slot_future(exc_type: type[BaseException]) -> None:
    async def ok() -> str:
        return "dupes"

    async def run() -> tuple[str, Any]:
        slot: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        slot.set_exception(exc_type())
        return await gather_with_slot(ok(), slot)

    with pytest.raises(exc_type):
        asyncio.run(run())


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_gather_reraises_base_exception_from_slot_coroutine(exc_type: type[BaseException]) -> None:
    async def ok() -> str:
        return "dupes"

    async def abort() -> None:
        raise exc_type()

    with pytest.raises(exc_type):
        asyncio.run(gather_with_slot(ok(), abort()))


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_gather_prioritizes_fatal_slot_base_exception_over_search_exception(exc_type: type[BaseException]) -> None:
    async def search_boom() -> str:
        raise RuntimeError("search failed")

    async def slot_abort() -> None:
        raise exc_type()

    with pytest.raises(exc_type):
        asyncio.run(gather_with_slot(search_boom(), slot_abort()))


def _seedcore() -> SeedCore:
    return SeedCore({"DEFAULT": {}, "TRACKERS": {"SEEDCORE": {"api_key": "test-key"}}})


def _meta() -> Meta:
    return Meta(
        category="MOVIE",
        resolution="1080p",
        type="WEBDL",
        tmdb=4242,
        language_checked=True,
        audio_languages=["English"],
        subtitle_languages=[],
        basename_no_ext="Moonlit.Harbor.2031.1080p.WEB-DL.DDP5.1.H.264-GRP",
        tag="-GRP",
    )


def test_seedcore_runs_search_and_slot_concurrently(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[str] = []
    in_flight = 0
    max_in_flight = 0

    async def run() -> Meta:
        both_in_flight = asyncio.Event()

        class BarrierClient:
            async def __aenter__(self) -> BarrierClient:
                return self

            async def __aexit__(self, *_a: Any) -> None:
                pass

            async def get(self, url: str = "", **_kw: Any) -> Resp:
                nonlocal in_flight, max_in_flight
                log.append(url)
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                if in_flight == 2:
                    both_in_flight.set()
                try:
                    await asyncio.wait_for(both_in_flight.wait(), timeout=1.0)
                finally:
                    in_flight -= 1
                if url.endswith("/check-slot"):
                    return Resp(200, {"available": True})
                return Resp(200, {"data": []})

        monkeypatch.setattr(httpx, "AsyncClient", lambda **_k: BarrierClient())
        meta = _meta()
        await _seedcore().search_existing(meta)
        return meta

    meta = asyncio.run(run())
    assert max_in_flight == 2
    assert any(u.endswith("/check-slot") for u in log)
    assert meta[SLOT_DECISION_KEY] is not None


def test_seedcore_skips_slot_after_404(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch(monkeypatch, Resp(404, {}))
    asyncio.run(_seedcore().search_existing(_meta()))
    asyncio.run(_seedcore().search_existing(_meta()))
    assert sum(u.endswith("/check-slot") for u in log) == 1


def test_seedcore_disc_does_not_call_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    log = patch(monkeypatch, Resp(200, {"available": True}))
    meta = _meta()
    meta.is_disc = "BDMV"
    asyncio.run(_seedcore().search_existing(meta))
    assert not any(u.endswith("/check-slot") for u in log)
