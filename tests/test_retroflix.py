import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.get_desc import DescriptionBuilder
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


def test_valid_token_does_not_log_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(200, json={}))

    assert asyncio.run(RetroFlix(_config(api_key="tok", username="user", password="pw")).api_test(_meta(tmp_path))) is True
    assert [request.url.path for request in requests] == ["/api/test"]


def test_rejected_token_is_renewed_in_memory_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/test":
            return httpx.Response(401, json={"error": True, "message": "Unauthorized"})
        return httpx.Response(201, json={"token": "fresh"})

    requests = _mock_http(monkeypatch, handler)
    config = _config(api_key="old", username="user", password="pw")

    assert asyncio.run(RetroFlix(config).api_test(_meta(tmp_path))) is True
    assert [request.url.path for request in requests] == ["/api/test", "/api/login"]
    assert json.loads(requests[1].content) == {"username": "user", "password": "pw"}
    assert config["TRACKERS"]["RETROFLIX"]["api_key"] == "fresh"
    assert list(tmp_path.iterdir()) == []


def test_missing_token_logs_in_directly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(201, json={"token": "fresh"}))

    assert asyncio.run(RetroFlix(_config(username="user", password="pw")).api_test(_meta(tmp_path))) is True
    assert [request.url.path for request in requests] == ["/api/login"]


@pytest.mark.parametrize("status", [400, 401, 429])
def test_failed_login_skips_the_tracker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    _mock_http(monkeypatch, lambda _request: httpx.Response(status, json={"message": "nope"}))
    config = _config(username="user", password="pw")

    assert asyncio.run(RetroFlix(config).api_test(_meta(tmp_path))) is False
    assert config["TRACKERS"]["RETROFLIX"]["api_key"] == ""


def test_no_token_and_no_credentials_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_http(monkeypatch, lambda _request: httpx.Response(500))

    assert asyncio.run(RetroFlix(_config()).api_test(_meta(tmp_path))) is False
    assert requests == []


def test_network_error_does_not_log_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    requests = _mock_http(monkeypatch, handler)

    assert asyncio.run(RetroFlix(_config(api_key="tok", username="user", password="pw")).api_test(_meta(tmp_path))) is False
    assert [request.url.path for request in requests] == ["/api/test"]


LOGO = "https://image.tmdb.org/t/p/original/fictional-logo.png"
POSTER = "https://image.tmdb.org/t/p/original/fictional-poster.jpg"
SCREENSHOT = {"web_url": "https://img.example/page/1", "raw_url": "https://img.example/raw/1.png", "img_url": "https://img.example/thumb/1.png"}


def _rendered_meta(tmp_path: Path, **values: Any) -> Meta:
    (tmp_path / "tmp" / "release").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tmp" / "release" / "MEDIAINFO.txt").write_text("Width : 1 920 pixels", encoding="utf-8")
    defaults: dict[str, Any] = {
        "description": "[b]Uploader note[/b]",
        "logo": LOGO,
        "artwork_url": POSTER,
        "image_list": [SCREENSHOT],
        "screens": 1,
        "filelist": ["Fictional.Film.mkv"],
        "language_checked": True,
        "ua_signature": "Created by Upload Assistant",
    }
    defaults.update(values)
    return _meta(tmp_path, **defaults)


def test_upload_form_renders_a_description_retroflix_can_show(tmp_path: Path) -> None:
    meta = _rendered_meta(tmp_path)

    data = asyncio.run(RetroFlix(_config(add_logo=True, logo_size="")).get_data(meta))

    descr = data["descr"]
    assert "[b]Uploader note[/b]" in descr
    assert "topicid=3619" not in descr
    assert "retroflix.club" not in descr
    assert "[img=" not in descr.lower()
    assert LOGO not in descr
    assert "Created by Upload Assistant" not in descr
    assert SCREENSHOT["raw_url"] not in descr
    assert data["poster"] == POSTER
    assert data["screenshots"] == [SCREENSHOT["raw_url"]]
    assert data["mediaInfo"] == "Width : 1,920 pixels"


def test_upload_form_keeps_a_custom_signature_and_drops_image_sizes(tmp_path: Path) -> None:
    plot = {"web_url": "https://img.example/page/plot", "raw_url": "https://img.example/raw/plot.png"}
    meta = _rendered_meta(tmp_path, dynamic_hdr_plot=True, dynamic_hdr_plot_images=[plot])
    config = _config(add_logo=True, custom_signature="[i]Thanks for seeding[/i]")

    descr = asyncio.run(RetroFlix(config).get_data(meta))["descr"]

    assert "[i]Thanks for seeding[/i]" in descr
    assert f"[url={plot['web_url']}][img]{plot['raw_url']}[/img][/url]" in descr
    assert "[img=" not in descr.lower()


def test_other_trackers_still_get_a_sized_logo(tmp_path: Path) -> None:
    meta = _rendered_meta(tmp_path)
    config = {"DEFAULT": {"add_logo": True}, "TRACKERS": {"AITHER": {}}}

    descr = asyncio.run(DescriptionBuilder("AITHER", config).general_description_generator(meta, screenshots=False, mediainfo=False, nfo=False))

    assert f"[center][img=300]{LOGO}[/img][/center]" in descr


def test_preview_defers_the_description(tmp_path: Path) -> None:
    preview = asyncio.run(RetroFlix(_config()).get_payload_preview(_meta(tmp_path)))

    descr = next(field for field in preview.fields if field.key == "descr")
    assert descr.kind == "deferred"
