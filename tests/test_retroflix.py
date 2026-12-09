import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.meta import Meta
from src.trackers import retroflix as rtf_module
from src.trackers.retroflix import RetroFlix, bearer_authorization


def _config(**values: Any) -> dict[str, Any]:
    tracker: dict[str, Any] = {"api_key": "", "username": "", "password": "", "anon": False, "announce_url": "https://tracker.example/announce"}
    tracker.update(values)
    return {"DEFAULT": {}, "TRACKERS": {"RETROFLIX": tracker}}


def _meta(tmp_path: Path, **values: Any) -> Meta:
    defaults: dict[str, Any] = {
        "category": "MOVIE",
        "base_dir": str(tmp_path),
        "uuid": "release",
        "name": "Fictional Film 1985 1080p BluRay DD 2.0 x264-FAKEGRP",
        "title": "Fictional Film",
        "year": 1985,
        "imdb_id": 1234567,
    }
    defaults.update(values)
    return Meta(**defaults)


def _mock_http(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def client(*_args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(recording), timeout=kwargs.get("timeout"))

    monkeypatch.setattr(rtf_module.httpx, "AsyncClient", client)
    return requests


@pytest.mark.parametrize(
    ("token", "expected"),
    [("abc.def", "Bearer abc.def"), ("  abc.def  ", "Bearer abc.def"), ("Bearer abc.def", "Bearer abc.def"), ("bearer abc", "bearer abc"), ("", ""), (None, "")],
)
def test_bearer_authorization(token: Any, expected: str) -> None:
    assert bearer_authorization(token) == expected


def test_search_includes_dead_torrents_and_sends_a_bearer_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    results: list[dict[str, Any]] = [{"id": 7, "name": "Fictional.Film.1985.720p.BluRay-OTHER", "size": 123, "url": "https://retroflix.club/browse/t/7/fictional"}]
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(200, json=results))

    dupes = asyncio.run(RetroFlix(_config(api_key="tok")).search_existing(_meta(tmp_path)))

    assert requests[0].url.params["includingDead"] == "included"
    assert requests[0].url.params["imdbId"] == "tt1234567"
    assert requests[0].headers["Authorization"] == "Bearer tok"
    assert dupes[0]["download"] == "https://retroflix.club/api/torrent/7/download"


def test_valid_key_passes_and_never_logs_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(200, json={"message": "ok", "scopes": []}))

    assert asyncio.run(RetroFlix(_config(api_key="tok", username="user", password="pw")).api_test(_meta(tmp_path))) is True
    assert [request.url.path for request in requests] == ["/api/test"]
    assert requests[0].headers["Authorization"] == "Bearer tok"


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_key_skips_the_tracker_without_logging_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(status, json={"message": "Unauthorized"}))
    config = _config(api_key="old", username="user", password="pw")
    meta = _meta(tmp_path)

    assert asyncio.run(RetroFlix(config).api_test(meta)) is False
    assert [request.url.path for request in requests] == ["/api/test"]
    assert config["TRACKERS"]["RETROFLIX"]["api_key"] == "old"
    message = meta.tracker_status["RETROFLIX"]["status_message"]
    assert "rejected" in message
    assert "https://retroflix.club/profile/api-keys" in message


def test_missing_key_sends_nothing_even_with_a_username_and_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(201, json={"token": "fresh"}))
    meta = _meta(tmp_path)

    assert asyncio.run(RetroFlix(_config(api_key="  ", username="user", password="pw")).api_test(meta)) is False
    assert requests == []
    assert "No API key configured" in meta.tracker_status["RETROFLIX"]["status_message"]


def test_unexpected_status_fails_without_logging_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(500))

    meta = _meta(tmp_path)

    assert asyncio.run(RetroFlix(_config(api_key="tok")).api_test(meta)) is False
    assert [request.url.path for request in requests] == ["/api/test"]
    assert "HTTP 500" in meta.tracker_status["RETROFLIX"]["status_message"]


def test_network_error_does_not_log_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    requests = _mock_http(monkeypatch, handler)

    assert asyncio.run(RetroFlix(_config(api_key="tok", username="user", password="pw")).api_test(_meta(tmp_path))) is False
    assert [request.url.path for request in requests] == ["/api/test"]


def test_the_tracker_class_has_no_login(tmp_path: Path) -> None:
    assert not hasattr(RetroFlix, "generate_new_api")
    assert not getattr(RetroFlix, "optional_setup_keys", frozenset())


def test_upload_form_sends_the_description_without_screenshots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_generator(_self: Any, _meta: Meta, **kwargs: Any) -> str:
        calls.append(kwargs)
        return "[b]Notes[/b]"

    monkeypatch.setattr(rtf_module.DescriptionBuilder, "general_description_generator", fake_generator)
    meta = _meta(tmp_path)
    (tmp_path / "tmp" / "release").mkdir(parents=True)
    (tmp_path / "tmp" / "release" / "MEDIAINFO.txt").write_text("Width : 1 920 pixels", encoding="utf-8")

    data = asyncio.run(RetroFlix(_config()).get_data(meta))

    assert data["descr"] == "[b]Notes[/b]"
    assert calls[0]["screenshots"] is False
    assert data["mediaInfo"] == "Width : 1,920 pixels"


def test_preview_defers_the_description(tmp_path: Path) -> None:
    preview = asyncio.run(RetroFlix(_config()).get_payload_preview(_meta(tmp_path)))

    descr = next(field for field in preview.fields if field.key == "descr")
    assert descr.kind == "deferred"
