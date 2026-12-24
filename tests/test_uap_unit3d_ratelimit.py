"""Adaptive pacing of UNIT3D per-torrent detail requests (mocked HTTP, no network)."""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.samaritano import Samaritano

Handler = Callable[[httpx.Request], httpx.Response]


def detail_payload(torrent_id: str) -> dict[str, Any]:
    return {"type": "torrent", "id": torrent_id, "attributes": {"media_info": f"Video\nFormat : AVC ({torrent_id})", "bd_info": "", "description": ""}}


def entries(count: int) -> list[dict[str, Any]]:
    return [
        {"id": str(index), "name": f"Fictional Picture 2031 1080p WEB-DL H.264-NOGRP{index}", "media_info": None, "bd_info": None, "description": None}
        for index in range(1, count + 1)
    ]


def make_tracker() -> Samaritano:
    tracker = Samaritano({"DEFAULT": {}, "TRACKERS": {"SAMARITANO": {"api_key": "test-key"}}})
    assert tracker.search_url.endswith("/filter")  # noqa: S101
    return tracker


def run_fill(monkeypatch: pytest.MonkeyPatch, handler: Handler, items: list[dict[str, Any]]) -> tuple[list[float], list[str]]:
    sleeps: list[float] = []
    calls: list[str] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path.rsplit("/", 1)[1])
        return handler(request)

    monkeypatch.setattr("src.trackers.UNIT3D.asyncio.sleep", record_sleep)
    tracker = make_tracker()

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(wrapped)) as client:
            await tracker._fill_torrent_details(client, {"Authorization": "Bearer test-key"}, items)

    asyncio.run(go())
    return sleeps, calls


def ok(headers: dict[str, str] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=detail_payload(request.url.path.rsplit("/", 1)[1]), headers=headers or {})

    return handler


def test_high_remaining_skips_spacing_across_five_fetches(monkeypatch: pytest.MonkeyPatch) -> None:
    items = entries(5)
    sleeps, calls = run_fill(monkeypatch, ok({"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "50"}), items)
    assert calls == ["1", "2", "3", "4", "5"]  # noqa: S101
    assert sleeps == []  # noqa: S101
    assert [item["media_info"] for item in items] == [f"Video\nFormat : AVC ({index})" for index in range(1, 6)]  # noqa: S101


def test_missing_remaining_header_keeps_half_second_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    items = entries(5)
    sleeps, calls = run_fill(monkeypatch, ok(), items)
    assert calls == ["1", "2", "3", "4", "5"]  # noqa: S101
    assert sleeps == [0.5, 0.5, 0.5, 0.5]  # noqa: S101
    assert items[4]["media_info"] == "Video\nFormat : AVC (5)"  # noqa: S101


def test_unreadable_remaining_header_keeps_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps, _calls = run_fill(monkeypatch, ok({"X-RateLimit-Remaining": "lots"}), entries(3))
    assert sleeps == [0.5, 0.5]  # noqa: S101


def test_low_remaining_keeps_conservative_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps, calls = run_fill(monkeypatch, ok({"X-RateLimit-Remaining": "2"}), entries(4))
    assert calls == ["1", "2", "3", "4"]  # noqa: S101
    assert sleeps == [0.5, 0.5, 0.5]  # noqa: S101


def test_threshold_is_inclusive(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps, _calls = run_fill(monkeypatch, ok({"X-RateLimit-Remaining": "5"}), entries(3))
    assert sleeps == []  # noqa: S101
    sleeps, _calls = run_fill(monkeypatch, ok({"X-RateLimit-Remaining": "4"}), entries(3))
    assert sleeps == [0.5, 0.5]  # noqa: S101


def test_exhausted_remaining_with_long_reset_skips_remaining_without_sleeping(monkeypatch: pytest.MonkeyPatch) -> None:
    reset = str(int(time.time()) + 3600)
    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, ok({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}), items)
    assert calls == ["1"]  # noqa: S101
    assert sleeps == []  # noqa: S101
    assert items[0]["media_info"] == "Video\nFormat : AVC (1)"  # noqa: S101
    assert all(item["media_info"] is None for item in items[1:])  # noqa: S101


def test_exhausted_remaining_with_short_reset_waits_and_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4"})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2"]  # noqa: S101
    assert sleeps == [4.0]  # noqa: S101
    assert items[0]["media_info"] == "Video\nFormat : AVC (1)"  # noqa: S101
    assert items[1]["media_info"] == "Video\nFormat : AVC (2)"  # noqa: S101


def test_429_with_short_retry_after_backs_off_and_retries_once(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts[torrent_id] = attempts.get(torrent_id, 0) + 1
        if torrent_id == "2" and attempts[torrent_id] == 1:
            return httpx.Response(429, headers={"Retry-After": "3", "X-RateLimit-Remaining": "0"})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "40"})

    items = entries(3)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2", "2", "3"]  # noqa: S101
    assert sleeps == [3.0]  # noqa: S101
    assert items[1]["media_info"] == "Video\nFormat : AVC (2)"  # noqa: S101
    assert items[2]["media_info"] == "Video\nFormat : AVC (3)"  # noqa: S101


def test_429_retry_after_http_date_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=4), usegmt=True)
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": when})
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(1)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "1"]  # noqa: S101
    assert len(sleeps) == 1  # noqa: S101
    assert 0.0 < sleeps[0] <= 4.0  # noqa: S101
    assert items[0]["media_info"] == "Video\nFormat : AVC (1)"  # noqa: S101


def test_repeated_429_without_retry_after_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(429)
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    # No Retry-After: fallback backoff before the single retry, then stop without hammering later entries.
    assert calls == ["1", "1"]  # noqa: S101
    assert sleeps == [UNIT3D.DETAIL_FALLBACK_BACKOFF]  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_429_with_long_retry_after_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "120"})

    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1"]  # noqa: S101
    assert sleeps == []  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_429_retry_with_long_retry_after_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if len(attempts) == 2:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(3)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    # The retry's 120s Retry-After, not the first response's 1s, decides: stop without requesting torrent 2.
    assert calls == ["1", "1"]  # noqa: S101
    assert sleeps == [1.0]  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_repeated_429_with_short_retry_after_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "5"})
        if len(attempts) == 2:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "1"]  # noqa: S101
    assert sleeps == [5.0]  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_429_retry_non_429_error_uses_retry_response_wait_before_next_request(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": "5"})
        if len(attempts) == 2:
            return httpx.Response(503, headers={"Retry-After": "2"})
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "1", "2"]  # noqa: S101
    assert sleeps == [5.0, 2.0]  # noqa: S101
    assert items[0]["media_info"] is None  # noqa: S101
    assert items[1]["media_info"] == "Video\nFormat : AVC (2)"  # noqa: S101


def test_server_error_keeps_default_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(500)
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    sleeps, calls = run_fill(monkeypatch, handler, entries(3))
    assert calls == ["1", "2", "3"]  # noqa: S101
    assert sleeps == [0.5]  # noqa: S101


def test_503_with_long_retry_after_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, headers={"Retry-After": "60"})

    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1"]  # noqa: S101
    assert sleeps == []  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_503_with_short_retry_after_waits_and_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(503, headers={"Retry-After": "2"})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2"]  # noqa: S101
    assert sleeps == [2.0]  # noqa: S101
    assert items[0]["media_info"] is None  # noqa: S101
    assert items[1]["media_info"] == "Video\nFormat : AVC (2)"  # noqa: S101


def test_non_429_error_with_exhausted_remaining_and_long_reset_stops_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    reset = str(int(time.time()) + 3600)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})

    items = entries(4)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1"]  # noqa: S101
    assert sleeps == []  # noqa: S101
    assert all(item["media_info"] is None for item in items)  # noqa: S101


def test_non_429_error_with_exhausted_remaining_and_short_reset_waits_and_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(500, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "4"})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2"]  # noqa: S101
    assert sleeps == [4.0]  # noqa: S101
    assert items[0]["media_info"] is None  # noqa: S101
    assert items[1]["media_info"] == "Video\nFormat : AVC (2)"  # noqa: S101


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), ("7", 7.0), ("-1", None), ("nan", None), ("soon", None)],
)
def test_header_seconds_parsing(value: str | None, expected: float | None) -> None:
    assert UNIT3D._header_seconds(value) == expected  # noqa: S101


def test_pre_1970_http_date_retry_after_does_not_crash_and_uses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    old_date = "Wed, 01 Jan 1969 00:00:00 GMT"
    assert UNIT3D._header_seconds(old_date) in (None, 0.0)  # noqa: S101

    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers={"Retry-After": old_date})
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(1)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "1"]  # noqa: S101
    assert sleeps == [UNIT3D.DETAIL_FALLBACK_BACKOFF]  # noqa: S101
    assert items[0]["media_info"] == "Video\nFormat : AVC (1)"  # noqa: S101


def test_clock_skew_past_reset_on_remaining_zero_clamps_to_spacing(monkeypatch: pytest.MonkeyPatch) -> None:
    past_reset = str(int(time.time()) - 5)

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": past_reset})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2"]  # noqa: S101
    assert sleeps == [UNIT3D.DETAIL_REQUEST_SPACING]  # noqa: S101


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Retry-After": format_datetime(datetime.now(UTC) - timedelta(seconds=5), usegmt=True)}, id="past-http-date"),
        pytest.param({"X-RateLimit-Reset": str(int(time.time()) - 5)}, id="past-epoch-reset"),
    ],
)
def test_clock_skew_past_wait_on_429_uses_fallback_backoff(monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        attempts.append(torrent_id)
        if len(attempts) == 1:
            return httpx.Response(429, headers=headers)
        return httpx.Response(200, json=detail_payload(torrent_id))

    items = entries(1)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "1"]  # noqa: S101
    assert sleeps == [UNIT3D.DETAIL_FALLBACK_BACKOFF]  # noqa: S101
    assert UNIT3D._detail_request_delay(httpx.Response(429, headers=headers)) == UNIT3D.DETAIL_FALLBACK_BACKOFF  # noqa: S101


def test_millisecond_epoch_reset_is_parsed_in_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_800_000_000.0
    monkeypatch.setattr("src.trackers.UNIT3D.time.time", lambda: now)

    short_ms = str(int((now + 4) * 1000))
    assert UNIT3D._header_seconds(short_ms) == pytest.approx(4.0)  # noqa: S101

    def handler(request: httpx.Request) -> httpx.Response:
        torrent_id = request.url.path.rsplit("/", 1)[1]
        if torrent_id == "1":
            return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": short_ms})
        return httpx.Response(200, json=detail_payload(torrent_id), headers={"X-RateLimit-Remaining": "50"})

    items = entries(2)
    sleeps, calls = run_fill(monkeypatch, handler, items)
    assert calls == ["1", "2"]  # noqa: S101
    assert sleeps == [pytest.approx(4.0)]  # noqa: S101
