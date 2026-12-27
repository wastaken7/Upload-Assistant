import asyncio
import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.get_desc import DescriptionBuilder
from src.meta import Meta
from src.prep_helpers import process_trackers_and_torrent
from src.trackers import retroflix as rtf_module
from src.trackers.retroflix import RetroFlix, bearer_authorization
from src.trackersetup import TrackerSetup
from src.trackerstatus import TrackerStatusManager, run_tracker_checks
from src.uphelper import UploadHelper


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "initial,selection,expected",
    [
        ([], "", ["RETROFLIX", "AITHER"]),
        ([], " --trackers MANUAL", ["MANUAL"]),
        ([], " --trackers-remove RETROFLIX", ["AITHER"]),
        (["MANUAL"], " --trackers-remove MANUAL", []),
    ],
)
async def test_correcting_recent_release_rechecks_requested_trackers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixed_today: None, initial: list[str], selection: str, expected: list[str]
) -> None:
    import upload

    config = _config(api_key="tok")
    config["TRACKERS"]["default_trackers"] = "RETROFLIX,AITHER"
    config["TRACKERS"]["AITHER"] = config["TRACKERS"]["RETROFLIX"].copy()
    meta = _meta(tmp_path, trackers=initial, year=2025, imghost="ptscreens", item_args=[str(tmp_path)], path=str(tmp_path))
    meta.tracker_status["RETROFLIX"] = {"note": "keep"}
    config["DEFAULT"]["screens"] = 1
    previews: list[list[str]] = []

    async def gather(**_kwargs: Any) -> Meta:
        client = AsyncMock()
        client.find_existing_torrent.return_value = None
        await process_trackers_and_torrent(SimpleNamespace(config=config), meta, client, [], [], "", "")
        if meta.edit:
            meta.year = 1985
        return meta

    async def decline(current: Meta) -> bool:
        previews.append(list(current.trackers))
        return False

    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "Prep", lambda **_kwargs: SimpleNamespace(gather_prep=gather))
    monkeypatch.setattr(upload, "name_manager", SimpleNamespace(get_name=AsyncMock(return_value=("Example", "Example", "Example", []))), raising=False)
    monkeypatch.setattr(upload, "gen_desc", AsyncMock(return_value=meta))
    monkeypatch.setattr(upload, "write_meta_file", AsyncMock())
    monkeypatch.setattr(upload, "_publish_webui_preview_target", Mock())
    monkeypatch.setattr(upload.UploadHelper, "get_confirmation", AsyncMock(side_effect=decline))
    monkeypatch.setattr(upload, "CLI_UI", SimpleNamespace(ask_string=Mock(side_effect=[f"--year 1985{selection}", "skip"])))

    assert not await upload.process_meta(meta, str(tmp_path))
    assert previews == [initial or ["AITHER"], expected]
    assert meta.requested_trackers == expected
    assert meta.tracker_status["RETROFLIX"] == {"note": "keep"}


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


@pytest.fixture
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> Clock:
            return cls(2026, 6, 15, tzinfo=tz)

    monkeypatch.setattr(rtf_module, "datetime", SimpleNamespace(datetime=Clock, date=datetime.date, UTC=datetime.UTC))


@pytest.mark.parametrize(
    "fields",
    [
        {"release_date": "2016-06-16"},
        {"year": "2025"},
        {"year": 2025, "release_date": "unknown"},
        {"category": "TV", "tvdb_episode_data": {"episodes": [{"aired": "2025-02-01"}, {"aired": "1985-01-01"}]}},
        {"category": "TV", "last_air_date": "2024-02-01"},
        {"category": "TV", "imdb_info": {"end_year": "2024"}},
        {"category": "TV", "tvdb_episode_year": "2025"},
    ],
)
def test_recent_release_is_filtered_before_tracker_work(tmp_path: Path, fixed_today: None, fields: dict[str, Any]) -> None:
    config = _config(api_key="tok")
    config["TRACKERS"]["AITHER"] = {"api_key": "tok", "announce_url": "https://tracker.example/announce"}
    meta = _meta(tmp_path, trackers=["RETROFLIX", "AITHER"], **fields)

    TrackerSetup(config).filter_unsupported_trackers(meta)

    assert meta.trackers == ["AITHER"]
    status = meta.tracker_status["RETROFLIX"]
    assert status["skipped"] is True
    assert status["upload"] is False
    assert "10 years" in status["status_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unattended,confirm", [(False, False), (True, False), (True, True)])
async def test_recent_release_is_never_offered_an_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixed_today: None, unattended: bool, confirm: bool) -> None:
    config = _config(api_key="tok")
    meta = _meta(tmp_path, year=2025, release_date="2025-01-01", unattended=unattended, unattended_confirm=confirm)
    helper = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    monkeypatch.setattr("src.trackerstatus.sys.stdin", SimpleNamespace(closed=False))
    tracker = RetroFlix(config)

    assert not await TrackerStatusManager(config)._run_additional_checks("RETROFLIX", tracker, meta, helper)
    helper.prompt_yes_no.assert_not_awaited()
    assert not await run_tracker_checks(tracker, meta)
    assert "10 years" in meta.tracker_status["RETROFLIX"]["status_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"release_date": "2016-06-15"},
        {"title": "2025", "year": 2025, "release_date": "2009-04-15"},
        {"year": 2016},
        {"category": "TV", "tvdb_episode_data": {"episodes": [{"aired": "2016-06-15"}]}},
        {"year": None},
    ],
)
async def test_eligible_or_undated_releases_keep_retroflix(tmp_path: Path, fixed_today: None, fields: dict[str, Any]) -> None:
    config = _config(api_key="tok")
    meta = _meta(tmp_path, trackers=["RETROFLIX"], **fields)

    TrackerSetup(config).filter_unsupported_trackers(meta)

    assert meta.trackers == ["RETROFLIX"]
    assert await run_tracker_checks(RetroFlix(config), meta)


@pytest.mark.asyncio
async def test_recent_release_skips_retroflix_but_processes_other_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixed_today: None) -> None:
    config = _config(api_key="tok")
    meta = _meta(tmp_path, trackers=["RETROFLIX", "MANUAL"], year=2025)
    search = AsyncMock(return_value=[])
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(RetroFlix, "search_existing", search)
    monkeypatch.setattr(UploadHelper, "prompt_yes_no", prompt)

    info = Mock()
    monkeypatch.setattr(rtf_module.logger, "info", info)
    assert await TrackerStatusManager(config).process_all_trackers(meta) == 1
    assert not any("RETROFLIX" in str(call) for call in info.call_args_list)
    assert meta.tracker_status["RETROFLIX"]["skipped"] is True
    assert meta.tracker_status["MANUAL"]["upload"] is True
    search.assert_not_awaited()
    prompt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("year,expected_searches", [(2025, 0), (1985, 1)])
async def test_cross_seed_check_respects_release_age(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixed_today: None, year: int, expected_searches: int) -> None:
    import upload

    config = _config(api_key="tok")
    config["DEFAULT"]["cross_seed_check_everything"] = True
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "client", SimpleNamespace(), raising=False)
    validate = AsyncMock()
    monkeypatch.setattr(upload, "validate_tracker_logins", validate)
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(RetroFlix, "search_existing", search)

    await upload.process_cross_seeds(_meta(tmp_path, year=year))

    assert validate.await_count == expected_searches
    assert search.await_count == expected_searches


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


def test_retroflix_uses_only_fixed_width_tmdb_logos(tmp_path: Path) -> None:
    tracker = RetroFlix(_config(add_logo=True, logo_size="600"))
    for meta in (_rendered_meta(tmp_path), _rendered_meta(tmp_path, tmdb_logo="/fictional-logo.svg", logo="")):
        descr = asyncio.run(tracker.get_data(meta))["descr"]
        assert "[center][img]https://image.tmdb.org/t/p/w300/fictional-logo.png[/img][/center]" in descr
        assert "[img=" not in descr.lower()
    external = _rendered_meta(tmp_path, logo="https://img.example/large.png")
    assert external.logo not in asyncio.run(tracker.get_data(external))["descr"]
    disabled = RetroFlix(_config(add_logo=False))
    assert "/w300/" not in asyncio.run(disabled.get_data(_rendered_meta(tmp_path)))["descr"]
