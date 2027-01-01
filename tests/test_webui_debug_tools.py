# ruff: noqa: S101, S105
"""The WebUI Debug section stays hidden unless enabled, and its name check reads names correctly."""

import json
import os
import pathlib

import pytest

import web_ui.auth as auth_mod
import web_ui.context as webui_context
import web_ui.extensions as webui_extensions
import web_ui.routes.debug as routes_debug
import web_ui.security as webui_security
import web_ui.server as server
from src.debug_tools import check_release_name, debug_tools_enabled

HEADERS = {"X-CSRF-Token": "debug-tools-test", "Sec-Fetch-Site": "same-origin"}
PASSWORD = "Fictional-Passphrase-2026!"


@pytest.fixture
def browser(tmp_path, monkeypatch):
    """Provide an authenticated browser with an isolated account file."""
    auth_root = tmp_path / "auth"
    auth_root.mkdir()
    monkeypatch.setattr(webui_context, "cfg_dir", auth_root)
    monkeypatch.setattr(auth_mod, "get_config_dir", lambda: auth_root)
    webui_extensions.limiter.reset()
    auth_mod.create_user("fictional-user", PASSWORD)
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["enc"] = auth_mod.encrypt_text(
            webui_security._derive_aes_key(),
            json.dumps({"authenticated": True, "account": webui_security._account_fingerprint(), "csrf_token": HEADERS["X-CSRF-Token"]}),
        )
    yield client
    webui_extensions.limiter.reset()


def _set_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(routes_debug, "debug_tools_on", lambda: enabled)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, False),
        ({}, False),
        ({"DEFAULT": {}}, False),
        ({"DEFAULT": {"webui_debug_tools": "yes"}}, False),
        ({"DEFAULT": {"webui_debug_tools": False}}, False),
        ({"DEFAULT": {"webui_debug_tools": True}}, True),
    ],
)
def test_debug_tools_are_off_unless_explicitly_enabled(config, expected):
    assert debug_tools_enabled(config) is expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\n', True),
        ('import os\nconfig = {"DEFAULT": {"webui_debug_tools": True}}\nX = os.sep\n', True),
        ('config = {"DEFAULT": {"webui_debug_tools": False}}\n', False),
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\nconfig["DEFAULT"]["webui_debug_tools"] = False\n', False),
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\nconfig = {"DEFAULT": {}}\n', False),
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\nconfig["DEFAULT"].update(webui_debug_tools=False)\n', False),
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\nglobals()["config"] = {}\n', False),
        ('config = {"DEFAULT": {"webui_debug_tools": True}}\nfrom other import *\n', False),
        (
            'import sys\nconfig = {"DEFAULT": {"webui_debug_tools": True}}\nsys.modules[__name__].config["DEFAULT"]["webui_" + "debug_tools"] = False\n',
            False,
        ),
        ('import sys\nconfig = {"DEFAULT": {"webui_debug_tools": True}}\ngetattr(sys.modules[__name__], "config").clear()\n', False),
    ],
)
def test_debug_gate_fails_closed_when_config_py_may_override_the_literal(tmp_path, monkeypatch, source, expected):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "config.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(webui_context, "STATE_DIR", tmp_path)

    assert routes_debug.debug_tools_on() is expected


def test_debug_page_is_hidden_when_disabled(browser, monkeypatch):
    _set_enabled(monkeypatch, False)

    assert browser.get("/debug").status_code == 404
    response = browser.post("/api/debug/name_check", json={"name": "Movie.2020.1080p"}, headers=HEADERS)
    assert response.status_code == 404
    assert b"UA_DEBUG_TOOLS = false" in browser.get("/history").data


def test_debug_page_is_served_when_enabled(browser, monkeypatch):
    _set_enabled(monkeypatch, True)

    page = browser.get("/debug")
    assert page.status_code == 200
    assert b"debug_app.js" in page.data
    assert b"UA_DEBUG_TOOLS = true" in browser.get("/history").data


def test_debug_page_requires_login(monkeypatch):
    _set_enabled(monkeypatch, True)
    response = server.app.test_client().get("/debug")
    assert response.status_code == 302


def test_name_check_requires_csrf(browser, monkeypatch):
    _set_enabled(monkeypatch, True)
    response = browser.post("/api/debug/name_check", json={"name": "Movie.2020.1080p"})
    assert response.status_code == 403


def test_name_check_api(browser, monkeypatch):
    _set_enabled(monkeypatch, True)

    response = browser.post(
        "/api/debug/name_check",
        json={"name": "Example.Show.S02E03.1080p.WEB-DL.DDP5.1.H.264-GROUP"},
        headers=HEADERS,
    )

    payload = response.get_json()
    assert response.status_code == 200, payload
    assert payload["ua"]["category"] == "TV"
    assert payload["ua"]["release_group"] == "GROUP"
    assert payload["guessit"]["season"] == 2
    assert payload["guessit"]["episode"] == 3
    assert payload["guessit"]["screen_size"] == "1080p"


def test_name_check_rejects_an_empty_name(browser, monkeypatch):
    _set_enabled(monkeypatch, True)
    response = browser.post("/api/debug/name_check", json={"name": "   "}, headers=HEADERS)
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_check_release_name_reads_a_movie():
    result = await check_release_name("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv")

    assert result["ua"] == {
        "category": "MOVIE",
        "title": "The Matrix",
        "alternative_title": None,
        "year": "1999",
        "release_group": "GROUP",
    }
    assert result["guessit"]["source"] == "Blu-ray"
    json.dumps(result)  # the API returns it as JSON


@pytest.mark.asyncio
async def test_check_release_name_never_touches_the_filesystem(monkeypatch):
    """A UNC path typed as a name must never reach the filesystem (it could start SMB authentication)."""
    calls: list[str] = []

    def _recorder(name):
        def _record(*args, **_kwargs):
            calls.append(f"{name}{args}")
            return False

        return _record

    for name in ("is_dir", "is_file", "exists", "stat"):
        monkeypatch.setattr(pathlib.Path, name, _recorder(f"Path.{name}"))
    for name in ("isdir", "isfile", "exists"):
        monkeypatch.setattr(os.path, name, _recorder(f"os.path.{name}"))

    result = await check_release_name(r"\\attacker\share\Movie.2020.1080p.WEB-DL-GROUP")
    monkeypatch.undo()

    assert calls == []
    assert result["ua"]["release_group"] == "GROUP"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Movie.2020.1080p.WEB-DL.x264-YTS.MX", "YTS.MX"),
        ("Movie.2020.1080p.WEB-DL.x264-YTS.MX.mp4", "YTS.MX"),
        ("Movie.2020.1080p.WEB-DL.x264-YTS.MX.mkv", "YTS.MX"),
        ("Movie.2020.1080p.WEB-DL-GROUP.Name", "GROUP.Name"),
        ("Movie.2020.1080p.WEB-DL-GROUP", "GROUP"),
        ("Movie.2020.1080p.WEB-DL-GROUP.mkv", "GROUP"),
    ],
)
async def test_check_release_name_keeps_dotted_group_names(name, expected):
    """A typed name has no extension unless it ends in a known one, so a dotted group stays whole."""
    result = await check_release_name(name)

    assert result["ua"]["release_group"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Movie.2020.1080p.WEB-DL-GROUP.webm", "GROUP"),
        ("Movie.2020.1080p.WEB-DL-GROUP.mov", "GROUP"),
        ("Movie.2020.1080p.WEB-DL-GROUP.m4v", "GROUP"),
        ("Artist-Album-2020-GROUP.opus", "GROUP"),
    ],
)
async def test_check_release_name_strips_every_media_extension(name, expected):
    result = await check_release_name(name)

    assert result["ua"]["release_group"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("[SubsPlease] Example Anime - 01 (1080p) [12345678].mkv", "SubsPlease"),
        ("[Judas] Example Anime - S01E01 [1080p][HEVC x265 10bit][Dual-Audio].mkv", "Judas"),
        ("Example Show (2023) S01 (1080p BluRay x265 10bit) [EMBER]", "EMBER"),
        ("Example Movie (2024) 1080p BluRay x265 10bit Dual-Audio [Judas].mkv", "Judas"),
        ("[REC] (2007) 1080p BluRay x264-GROUP.mkv", "GROUP"),
        ("[REC] [2007] [1080p BluRay] x264-GROUP.mkv", "GROUP"),
        ("[REC] (2007).mkv", None),
        ("Film.2024.1080p.BluRay.x264 - GROUP [HDR10].mkv", "GROUP"),
        ("Film.2024.1080p.WEB-DL.DDP5.1 - GROUP [HDR10].mkv", "GROUP"),
        ("Show [1080p] S01E02 - The Beginning [Judas].mkv", "Judas"),
        ("Show - 01 [1080p][Judas][Multi Subs 23 Languages].mkv", "Judas"),
        ("Show - 01 [Judas] (1080p).mkv", "Judas"),
        ("Spider-Man [Judas].mkv", "Judas"),
        ("Film (2024) [1080p] [DTS-HD MA 5.1 24bit].mkv", None),
    ],
)
async def test_check_release_name_reads_bracketed_anime_groups(name, expected):
    result = await check_release_name(name)

    assert result["ua"]["release_group"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Artist.Album.2020-GROUP.flac", "MUSIC"),
        ("Show.S01E02.1080p.WEB-DL-GROUP.mkv", "TV"),
        ("Show.S01.1080p.WEB-DL-GROUP", "TV"),
        ("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", "MOVIE"),
    ],
)
async def test_check_release_name_uses_ua_category_rules(name, expected):
    result = await check_release_name(name)

    assert result["ua"]["category"] == expected
