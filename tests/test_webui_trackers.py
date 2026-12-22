import time
from pathlib import Path

import pytest

import web_ui.config_store as webui_config_store
import web_ui.context as webui_context
import web_ui.flask_compat as webui_flask_compat
import web_ui.routes.trackers as trackers_routes
import web_ui.security as webui_security
import web_ui.server as server
import web_ui.tracker_info as webui_tracker_info
from src.trackers.retroflix import RetroFlix


@pytest.mark.parametrize("alias", ["ATH", "FOX", ""])
def test_catalog_exposes_current_cli_aliases_and_builtin_names(tmp_path, monkeypatch, alias):
    config = {"DEFAULT": {}, "TRACKERS": {"default_trackers": "BLU", "AITHER": {"cli_alias": alias}}}
    monkeypatch.setattr(webui_context, "STATE_DIR", tmp_path)
    monkeypatch.setattr(webui_config_store, "_load_config_from_file", lambda path: config if path.name == "config.py" else {})
    for guard in ("_is_authenticated", "_verify_csrf_header", "_verify_same_origin"):
        monkeypatch.setattr(webui_security, guard, lambda: True)
    with server.app.test_request_context("/api/trackers"):
        payload = trackers_routes.get_trackers().get_json()
    assert payload["success"] is True
    assert payload["alias_error"] == ""
    assert payload["default_trackers"] == ["BLUTOPIA"]
    assert payload["tracker_aliases"]["BLU"] == "BLUTOPIA"
    assert payload["tracker_aliases"].get("ATH") == ("AITHER" if alias == "ATH" else None)
    if alias:
        assert payload["tracker_aliases"][alias] == "AITHER"


def test_invalid_manual_alias_does_not_hide_tracker_catalog(tmp_path, monkeypatch):
    config = {"TRACKERS": {"AITHER": {"cli_alias": "BHD"}}}
    monkeypatch.setattr(webui_context, "STATE_DIR", tmp_path)
    monkeypatch.setattr(webui_config_store, "_load_config_from_file", lambda path: config if path.name == "config.py" else {})
    for guard in ("_is_authenticated", "_verify_csrf_header", "_verify_same_origin"):
        monkeypatch.setattr(webui_security, guard, lambda: True)
    with server.app.test_request_context("/api/trackers"):
        payload = trackers_routes.get_trackers().get_json()
    assert payload["success"] is True
    assert payload["trackers"]
    assert "already selects BEYONDHD" in payload["alias_error"]
    assert payload["tracker_aliases"]["BHD"] == "BEYONDHD"


def test_catalog_links_bundled_tracker_icons(tmp_path, monkeypatch):
    monkeypatch.setattr(webui_context, "STATE_DIR", tmp_path)
    monkeypatch.setattr(webui_config_store, "_load_config_from_file", lambda _path: {"TRACKERS": {}})
    for guard in ("_is_authenticated", "_verify_csrf_header", "_verify_same_origin"):
        monkeypatch.setattr(webui_security, guard, lambda: True)
    with server.app.test_request_context("/api/trackers"):
        payload = trackers_routes.get_trackers().get_json()
    favicons = {tracker["name"]: tracker["favicon"] for tracker in payload["trackers"]}
    assert favicons["AITHER"] == "/static/img/trackers/aither.png"
    static_dir = Path(server.app.static_folder)
    for url in filter(None, favicons.values()):
        assert (static_dir / url.removeprefix("/static/")).is_file()


def test_tracker_codebase_uses_registered_frameworks_only() -> None:
    for tracker_name, expected in (
        ("BLUTOPIA", "UNIT3D"),
        ("ORPHEUS", "Gazelle"),
        ("1PTBA", "NexusPHP"),
        ("AVISTAZ", "AvistaZ"),
        ("KUFIRC", "Luminance"),
        ("NZBGEEK", None),
        ("BROADCASTHENET", None),
        ("UNKNOWN", None),
    ):
        assert webui_tracker_info._tracker_codebase(tracker_name) == expected


def test_tracker_destination_type_uses_existing_usenet_marker() -> None:
    class TorrentTracker:
        pass

    class UsenetIndexer:
        is_usenet = True

    assert webui_tracker_info._tracker_destination_type(TorrentTracker) == "torrent"
    assert webui_tracker_info._tracker_destination_type(UsenetIndexer) == "usenet"


def test_tracker_supported_categories_are_normalized_and_deduplicated() -> None:
    class Tracker:
        supported_categories = ("TV", "movie", " TV ", "BOOK")

    assert webui_tracker_info._tracker_supported_categories(Tracker) == ["TV", "MOVIE", "BOOK"]


def test_configured_trackers_require_complete_setup_independently_of_defaults() -> None:
    trackers_section = {
        "default_trackers": "AITHER",
        "AITHER": {"api_key": ""},
        "BLUTOPIA": {"api_key": "configured-key"},
        "FLOOD": {
            "api_key": "partially-configured-key",
            "announce_url": "https://flood.st/announce/Custom_Announce_URL",
        },
    }
    example_trackers = {
        "AITHER": {"api_key": ""},
        "BLUTOPIA": {"api_key": ""},
        "FLOOD": {
            "api_key": "",
            "announce_url": "https://flood.st/announce/Custom_Announce_URL",
        },
    }
    supported_trackers = {"AITHER": object(), "BLUTOPIA": object(), "FLOOD": object()}

    configured = webui_tracker_info._configured_tracker_names(
        trackers_section,
        example_trackers,
        supported_trackers,
    )

    assert configured == {"BLUTOPIA"}


def test_tracker_setup_requires_torznab_key_when_the_tracker_has_one() -> None:
    example_trackers = {"FILEIPLAY": {"api_key": "", "torznab_api_key": "", "anon": True}}
    supported_trackers = {"FILEIPLAY": object()}

    partial = webui_tracker_info._configured_tracker_names({"FILEIPLAY": {"api_key": "token", "torznab_api_key": ""}}, example_trackers, supported_trackers)
    complete = webui_tracker_info._configured_tracker_names({"FILEIPLAY": {"api_key": "token", "torznab_api_key": "key"}}, example_trackers, supported_trackers)

    assert partial == set()
    assert complete == {"FILEIPLAY"}


class _OptionalLoginTracker:
    optional_setup_keys = frozenset({"username", "password"})


def test_tracker_optional_setup_keys_do_not_block_valid_api_credentials() -> None:
    configured = webui_tracker_info._configured_tracker_names(
        {
            "FAKETRACKER": {
                "api_key": "configured-key",
                "announce_url": "https://tracker.example/announce",
                "username": "",
                "password": "",
            }
        },
        {
            "FAKETRACKER": {
                "api_key": "",
                "announce_url": "",
                "username": "",
                "password": "",
            }
        },
        {"FAKETRACKER": _OptionalLoginTracker},
    )

    assert configured == {"FAKETRACKER"}


def test_retroflix_setup_requires_an_api_key() -> None:
    configured = webui_tracker_info._configured_tracker_names(
        {"RETROFLIX": {"api_key": "", "announce_url": "https://tracker.example/announce", "username": "user", "password": "pw"}},
        {"RETROFLIX": {"api_key": "", "announce_url": ""}},
        {"RETROFLIX": RetroFlix},
    )

    assert configured == set()


def test_tracker_setup_still_requires_non_optional_account_credentials() -> None:
    configured = webui_tracker_info._configured_tracker_names(
        {
            "PASSTHEPOPCORN": {
                "ApiUser": "api-user",
                "api_key": "configured-key",
                "announce_url": "https://please.passthepopcorn.me/passkey/announce",
                "username": "",
                "password": "",
            }
        },
        {
            "PASSTHEPOPCORN": {
                "ApiUser": "ptp api user",
                "api_key": "",
                "announce_url": "",
                "username": "",
                "password": "",
            }
        },
        {"PASSTHEPOPCORN": object()},
    )

    assert configured == set()


def test_cookie_trackers_require_cookie_and_template_fields() -> None:
    class CookieTracker:
        auth_type = "cookies"

    supported_trackers = {
        "CATHODERAYTUBE": CookieTracker,
        "MAKINGOFF": CookieTracker,
    }
    trackers_section = {
        "CATHODERAYTUBE": {"announce_url": ""},
        "MAKINGOFF": {},
    }
    example_trackers = {
        "CATHODERAYTUBE": {"announce_url": ""},
        "MAKINGOFF": {},
    }

    configured = webui_tracker_info._configured_tracker_names(
        trackers_section,
        example_trackers,
        supported_trackers,
        {"CATHODERAYTUBE", "MAKINGOFF"},
    )

    assert configured == {"MAKINGOFF"}

    trackers_section["CATHODERAYTUBE"]["announce_url"] = "https://tracker.example/announce"
    configured = webui_tracker_info._configured_tracker_names(
        trackers_section,
        example_trackers,
        supported_trackers,
        {"CATHODERAYTUBE", "MAKINGOFF"},
    )

    assert configured == {"CATHODERAYTUBE", "MAKINGOFF"}


def test_configured_trackers_support_cookie_and_legacy_btn_setup() -> None:
    class CookieTracker:
        auth_type = "cookies"

    supported_trackers = {
        "BROADCASTHENET": CookieTracker,
        "MAKINGOFF": CookieTracker,
        "UNSUPPORTED": object(),
    }

    configured = webui_tracker_info._configured_tracker_names(
        {
            "BROADCASTHENET": {
                "announce_url": "https://tracker.example/announce",
                "api_key": "",
            },
            "MAKINGOFF": {},
        },
        {
            "BROADCASTHENET": {"announce_url": "", "api_key": ""},
            "MAKINGOFF": {},
        },
        supported_trackers,
        {"BROADCASTHENET", "MAKINGOFF", "NOT_SUPPORTED"},
        {"DEFAULT": {"btn_api": "legacy-key"}},
    )

    assert configured == {"BROADCASTHENET", "MAKINGOFF"}


def test_whitespace_only_legacy_btn_key_is_not_configured() -> None:
    configured = webui_tracker_info._configured_tracker_names(
        {},
        {},
        {"BROADCASTHENET": object()},
        user_config={"DEFAULT": {"btn_api": "  \t  "}},
    )

    assert configured == set()


def test_cookie_discovery_continues_after_one_lookup_failure(tmp_path: Path) -> None:
    valid_cookie = tmp_path / "MAKINGOFF.txt"
    valid_cookie.write_text("cookie data", encoding="utf-8")
    lookups: list[str] = []

    def find_cookie_file(_base_dir: str, tracker_name: str, _config: dict[str, object] | None) -> str:
        lookups.append(tracker_name)
        if tracker_name == "BROKEN":
            raise AttributeError("invalid cookie_file value")
        if tracker_name == "MAKINGOFF":
            return str(valid_cookie)
        return str(tmp_path / "missing.txt")

    configured = webui_tracker_info._configured_cookie_tracker_names(
        {"BROKEN": object(), "MAKINGOFF": object(), "LATER": object()},
        {},
        tmp_path,
        find_cookie_file,
    )

    assert lookups == ["BROKEN", "MAKINGOFF", "LATER"]
    assert configured == {"MAKINGOFF"}


def test_tracker_status_http_classification_is_advisory() -> None:
    assert webui_tracker_info._tracker_status_from_http_code(200)[0] == "available"
    assert webui_tracker_info._tracker_status_from_http_code(403)[0] == "available"
    assert webui_tracker_info._tracker_status_from_http_code(429)[0] == "issue"
    assert webui_tracker_info._tracker_status_from_http_code(503)[0] == "issue"


def test_tracker_status_probe_identifies_timeouts(monkeypatch) -> None:
    class FakeTimeoutError(Exception):
        pass

    class FakeHttpx:
        TimeoutException = FakeTimeoutError

        @staticmethod
        def Client(**_kwargs):
            raise FakeTimeoutError

    monkeypatch.setattr(webui_flask_compat, "_dynamic_import", lambda _name: FakeHttpx)

    result = webui_tracker_info._probe_tracker_url("AITHER", "https://aither.cc")

    assert result["state"] == "unavailable"
    assert result["reason"] == "timeout"
    assert "timed out" in result["message"]


def test_tracker_status_cache_marks_expired_results_stale(monkeypatch) -> None:
    monkeypatch.setattr(time, "time", lambda: 2_000.0)
    with webui_tracker_info._tracker_status_cache_lock:
        webui_tracker_info._tracker_status_cache.clear()
        webui_tracker_info._tracker_status_cache["AITHER"] = {
            "name": "AITHER",
            "state": "available",
            "message": "The tracker website responded.",
            "checked_at": "2026-08-31T12:00:00+00:00",
            "_checked_epoch": 2_000.0 - webui_tracker_info._TRACKER_STATUS_CACHE_SECONDS - 1,
        }

    payload = webui_tracker_info._tracker_status_cache_payload(["AITHER", "BLUTOPIA"])

    assert payload["AITHER"]["stale"] is True
    assert "_checked_epoch" not in payload["AITHER"]
    assert payload["BLUTOPIA"]["state"] == "not_checked"

    with webui_tracker_info._tracker_status_cache_lock:
        webui_tracker_info._tracker_status_cache.clear()


def test_refresh_tracker_status_rejects_unknown_tracker(monkeypatch) -> None:
    monkeypatch.setattr(webui_security, "_is_authenticated", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_same_origin", lambda: True)
    monkeypatch.setattr(
        webui_tracker_info,
        "_supported_tracker_status_targets",
        lambda: {"AITHER": "https://aither.cc"},
    )

    response = server.app.test_client().post(
        "/api/tracker_status",
        json={"trackers": ["NOT-A-TRACKER"]},
    )

    assert response.status_code == 400
    assert response.get_json()["success"] is False


def test_shared_cookie_scan_matches_individual_lookups_and_reads_each_file_once(tmp_path: Path, monkeypatch) -> None:
    from src.cookie_auth import CookieDirectoryScan, find_cookie_file

    cookies_dir = tmp_path / "data" / "cookies"
    cookies_dir.mkdir(parents=True)
    (cookies_dir / "EXACTTRK.txt").write_text("cookie data", encoding="utf-8")
    (cookies_dir / "my_partialtrk_cookies.txt").write_text("cookie data", encoding="utf-8")
    (cookies_dir / "session.txt").write_text("# Netscape\n.contenttrk\tTRUE\t/\n", encoding="utf-8")
    (cookies_dir / "notes.json").write_text("{}", encoding="utf-8")
    (cookies_dir / "nested").mkdir()
    trackers = ["EXACTTRK", "PARTIALTRK", "CONTENTTRK", "MISSINGTRK", "OTHERTRK"]

    expected = {tracker: find_cookie_file(str(tmp_path), tracker) for tracker in trackers}

    opened: list[str] = []
    original_open = Path.open

    def counting_open(self: Path, *args, **kwargs):
        opened.append(self.name)
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)
    scan = CookieDirectoryScan(tmp_path)
    shared = {tracker: find_cookie_file(str(tmp_path), tracker, scan=scan) for tracker in trackers}

    assert shared == expected
    assert Path(shared["EXACTTRK"]).name == "EXACTTRK.txt"
    assert Path(shared["PARTIALTRK"]).name == "my_partialtrk_cookies.txt"
    assert Path(shared["CONTENTTRK"]).name == "session.txt"
    assert Path(shared["MISSINGTRK"]).name == "MISSINGTRK.txt"
    # Two trackers fall through to the content search; each file is still read once.
    assert sorted(opened) == ["EXACTTRK.txt", "my_partialtrk_cookies.txt", "notes.json", "session.txt"]


def test_prowlarr_report_is_reused_for_the_same_connection_only(monkeypatch) -> None:
    import src.prowlarr as prowlarr

    calls: list[tuple[str, str]] = []

    def fake_fetch(base_url: str, api_key: str, _supported: set[str]) -> object:
        calls.append((base_url, api_key))
        return object()

    monkeypatch.setattr(prowlarr, "fetch_prowlarr_credentials", fake_fetch)
    with webui_tracker_info._prowlarr_report_cache_lock:
        webui_tracker_info._prowlarr_report_cache.clear()

    first = webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key-a", {"AITHER"})
    assert webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key-a", {"AITHER"}) is first
    assert len(calls) == 1

    assert webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key-b", {"AITHER"}) is not first
    assert len(calls) == 2

    monkeypatch.setattr(webui_tracker_info, "_PROWLARR_REPORT_CACHE_SECONDS", 0)
    webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key-b", {"AITHER"})
    assert len(calls) == 3

    with webui_tracker_info._prowlarr_report_cache_lock:
        webui_tracker_info._prowlarr_report_cache.clear()


def test_prowlarr_fetch_started_before_invalidation_is_not_cached(monkeypatch) -> None:
    import src.prowlarr as prowlarr

    calls: list[str] = []

    def fetch_then_invalidate(base_url: str, _api_key: str, _supported: set[str]) -> object:
        calls.append(base_url)
        if len(calls) == 1:
            # A manual Prowlarr test completes while this request is in flight.
            webui_tracker_info._invalidate_prowlarr_report_cache()
        return object()

    monkeypatch.setattr(prowlarr, "fetch_prowlarr_credentials", fetch_then_invalidate)
    webui_tracker_info._invalidate_prowlarr_report_cache()

    stale = webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key", {"AITHER"})
    fresh = webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key", {"AITHER"})

    assert fresh is not stale
    assert len(calls) == 2
    assert webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key", {"AITHER"}) is fresh

    webui_tracker_info._invalidate_prowlarr_report_cache()


def test_prowlarr_failures_are_not_cached(monkeypatch) -> None:
    import src.prowlarr as prowlarr

    calls: list[str] = []

    def failing_fetch(base_url: str, _api_key: str, _supported: set[str]) -> object:
        calls.append(base_url)
        raise prowlarr.ProwlarrError("unreachable")

    monkeypatch.setattr(prowlarr, "fetch_prowlarr_credentials", failing_fetch)
    with webui_tracker_info._prowlarr_report_cache_lock:
        webui_tracker_info._prowlarr_report_cache.clear()

    for _ in range(2):
        with pytest.raises(prowlarr.ProwlarrError):
            webui_tracker_info._cached_prowlarr_credentials("http://prowlarr.test", "key", {"AITHER"})
    assert len(calls) == 2
