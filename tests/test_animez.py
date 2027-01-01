# ruff: noqa: S101
import gzip
import hashlib
import json
import logging
import sys
import tarfile
import threading
from dataclasses import replace
from http.cookiejar import CookieJar
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs

import bencodepy
import httpx
import pytest
from PIL import Image
from rich.markup import render
from rich.text import Text

from src import screenshot_manifest, takescreens, trackerstatus, webui_events
from src.anidb_titles import ANIDB_TITLES_URL, ARM_IDS_URL, clear_anidb_title_cache, parse_anidb_main_titles, resolve_anidb_identity, resolve_anidb_main_title
from src.cogs.redaction import Redaction, redact_announces
from src.console import current_release_log_path, logger
from src.cookie_auth import CookieValidator
from src.description_review import load_review, save_review
from src.dupe_checking import DupeChecker
from src.exceptions import TrackerRuleError
from src.manualpackage import _stage_share, _write_archive
from src.meta import Meta
from src.tmdb import tmdb_other_meta
from src.torrent_clients import qbittorrent
from src.torrent_manifest import TorrentManifest
from src.trackerhandle import recheck_dupes_after_wait
from src.trackers.animez import classify_video, main, prepare, verify
from src.trackers.AVISTAZ.animez import AnimeZ, AnimeZFormValues, AnimeZSelection, AnimeZTracker, AnimeZUploadError
from src.trackersetup import http_trackers, tracker_class_map
from src.uphelper import UploadHelper
from web_ui import tracker_retry
from web_ui.config_store import _redact_config_value

INFO = {b"name": b"Example.mkv", b"length": 12, b"private": 1, b"piece length": 16384, b"pieces": b"x" * 20, b"source": b"UA"}
FINAL = {**INFO, b"source": b"ANIMEZ", b"entropy": 73}
RECORD: dict[str, Any] = {"anime_id": 42, "mal_id": 123, "title": "Example", "year": 2026, "format_name": "TV"}


def write(path: Path, info: dict[bytes, Any], **extra: Any) -> Path:
    path.write_bytes(bencodepy.encode({b"announce": b"https://tracker.animez.to/announce/sample", b"info": info, **{k.encode(): v for k, v in extra.items()}}))
    return path


def test_verify_original_bytes(tmp_path: Path):
    base = write(tmp_path / "base", INFO)
    published = write(tmp_path / "final", FINAL)
    before = published.read_bytes()
    expected = hashlib.sha1(bencodepy.encode(FINAL), usedforsecurity=False).hexdigest()
    assert verify(base, published, source="ANIMEZ", expected_hash=expected.upper()) == expected
    assert published.read_bytes() == before
    with pytest.raises(ValueError, match="source"):
        verify(base, base)
    with pytest.raises(ValueError, match="source"):
        verify(base, published, source="wrong")
    with pytest.raises(ValueError, match="hash"):
        verify(base, published, expected_hash="a" * 40)


@pytest.mark.parametrize(
    ("key", "value"),
    [(b"private", 0), (b"name", b"Other.mkv"), (b"length", 13), (b"pieces", b"y" * 20), (b"piece length", 32768), (b"source", b""), (b"meta version", 2), (b"unverified", 1)],
)
def test_torrent_mismatch(tmp_path: Path, key: bytes, value: Any):
    with pytest.raises(ValueError):
        verify(write(tmp_path / "base", INFO), write(tmp_path / "final", {**FINAL, key: value}))


@pytest.mark.parametrize(
    "extra",
    [
        {"announce": b"https://animez.to.invalid/private"},
        {"announce": b"https://animez.to@other.invalid/private"},
        {"announce-list": [[b"https://other.invalid/private"]]},
        {"url-list": b"https://other.invalid/private"},
    ],
)
def test_unexpected_trackers(tmp_path: Path, extra: dict[str, Any]):
    with pytest.raises(ValueError, match="announce") as error:
        verify(write(tmp_path / "base", INFO), write(tmp_path / "final", FINAL, **extra))
    assert "private" not in str(error.value)


def test_multifile(tmp_path: Path):
    info: dict[bytes, Any] = dict(FINAL)
    del info[b"length"]
    files = [{b"path": [name], b"length": 6} for name in (b"A.mkv", b"B.mkv")]
    info[b"files"] = files
    base = write(tmp_path / "base", info)
    assert verify(base, base)
    files.reverse()
    with pytest.raises(ValueError, match="payload"):
        verify(base, write(tmp_path / "final", info))
    for name in (b"notes.nfo", b"..", b".pad", b"A.mkv", b"a/b.mkv"):
        files[0][b"path"] = [name]
        with pytest.raises(ValueError):
            verify(base, write(tmp_path / "final", info))


@pytest.mark.parametrize("raw", [b"denied", b"<html>login</html>", b"d4:infodee", b"d1:ai1e1:ai2ee"])
def test_invalid_download(tmp_path: Path, raw: bytes):
    published = tmp_path / "final"
    published.write_bytes(raw)
    with pytest.raises(ValueError, match="private v1"):
        verify(write(tmp_path / "base", INFO), published)


@pytest.fixture
def job(tmp_path: Path) -> Path:
    job = tmp_path / "tmp" / "sample"
    screens = job / "screenshots"
    screens.mkdir(parents=True)
    write(job / "BASE.torrent", INFO)
    (job / "meta.json").write_text(
        json.dumps(
            {
                "mal_id": 123,
                "category": "TV",
                "episode": "E00",
                "season": 2,
                "resolution": "1080p",
                "video_width": 32,
                "video_height": 16,
                "tag": "-Group",
                "audio_languages": ["Japanese"],
                "subtitle_languages": None,
            }
        )
    )
    (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nAudio #1\n")
    paths = []
    for i in range(6):
        path = screens / f"{i}.png"
        Image.new("RGB", (32, 16), (i, 0, 0)).save(path)
        paths.append(path)
    screenshot_manifest.register(tmp_path, job.name, paths, "main")
    return job


def update(job: Path, **changes: Any):
    path = job / "meta.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


def pack(job: Path, start: int, end: int, *additional: str) -> None:
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info[b"name"] = b"Example"
    names = [f"{number:02d}.mkv" for number in range(start, end + 1)]
    info[b"files"] = [{b"path": [name.encode()], b"length": 6} for name in (*names, *additional)]
    write(job / "BASE.torrent", info)


def test_preview(job: Path):
    preview = prepare(job, **RECORD)
    assert preview["name"] == "Example - 00 (2026) [Group]"
    assert len(preview["screenshots"]) == 6
    assert preview["subtitles"] is None
    update(job, episode="E100")
    assert " - 100 " in prepare(job, **RECORD)["name"]
    update(job, episode="", tv_pack=True)
    pack(job, 1, 12)
    assert prepare(job, episodes="01-12", **RECORD)["name"] == "Example (Season 02) - 01-12 (2026) [Group]"
    write(job / "BASE.torrent", INFO)
    update(job, category="MOVIE", tv_pack=False)
    assert prepare(job, **{**RECORD, "format_name": "MOVIE"})["name"] == "Example (2026) [Group]"


def test_manifest_preview(job: Path, monkeypatch: pytest.MonkeyPatch):
    manifest = TorrentManifest(job.parent.parent, job.name)
    entry = manifest.register(job / "BASE.torrent", "base", "test", make_default=True)
    before = manifest.path.read_bytes()
    assert prepare(job, **RECORD)["base"] == entry.file
    monkeypatch.setattr(TorrentManifest, "_is_oversized", staticmethod(lambda _: True))
    with pytest.raises(ValueError, match="manifest"):
        prepare(job, **RECORD)
    assert manifest.path.read_bytes() == before


@pytest.mark.parametrize("changes", [{"mal_id": 999}, {"episode": "E01-E03"}, {"tv_pack": True}, {"resolution": "1080i"}, {"audio_languages": []}, {"video_width": 31}])
def test_inconsistent_job(job: Path, changes: dict[str, Any]):
    update(job, **changes)
    with pytest.raises(ValueError):
        prepare(job, **RECORD)


def test_missing_assets(job: Path):
    report = job / "MEDIAINFO_CLEANPATH.txt"
    report.write_text("General")
    with pytest.raises(ValueError, match="MediaInfo"):
        prepare(job, **RECORD)
    report.write_text("General\nVideo\nAudio\n")
    a, b, *_ = screenshot_manifest.files(job.parent.parent, job.name, "main")
    b.write_bytes(a.read_bytes())
    with pytest.raises(ValueError, match="distinct"):
        prepare(job, **RECORD)


def test_cli_preview(job: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    update(job, episode="E01-E06", tv_pack=True)
    pack(job, 1, 6)
    argv = ["animez", "prepare", str(job), "--anime-id", "42", "--mal-id", "123", "--title", "Example (2026) [Group]", "--year", "2026", "--format", "ONA"]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["name"] == "Example (2026) - 01-06 [Group]"
    assert result["base"] == "BASE.torrent"
    monkeypatch.setattr(sys, "argv", [*argv, "--episodes", "01-08"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "conflicts" in capsys.readouterr().err


def test_cli_verify(job: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    published = write(job / "final.torrent", FINAL)
    argv = ["animez", "verify", str(job / "BASE.torrent"), str(published), "--source", "ANIMEZ"]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    assert "Matching payload" in capsys.readouterr().out
    write(published, FINAL, announce=b"https://example.invalid/sensitive-value")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "sensitive-value" not in capsys.readouterr().err


def test_collection_labels_and_title(job: Path):
    assert prepare(job, **RECORD)["collection"] == "Single"
    with pytest.raises(ValueError, match="Finished TV"):
        prepare(job, airing="finished", **RECORD)
    update(job, episode="E1248-E1286", tv_pack=True, season=33, tag="--VQ-")
    pack(job, 1248, 1286, "SP01.mkv")
    batch = prepare(job, specials=True, **RECORD)
    assert batch["name"] == "Example (Season 33) - 1248-1286 + Special (2026) [-VQ-]"
    assert batch["collection"] == "Batch"
    with pytest.raises(ValueError, match="ongoing"):
        prepare(job, complete=True, airing="ongoing", **RECORD)
    with pytest.raises(ValueError, match="remux"):
        prepare(job, extras=True, **RECORD)
    update(job, episode="E01-E12", type="REMUX")
    pack(job, 1, 12, "NCOP.mkv")
    complete = prepare(job, complete=True, extras=True, **RECORD)
    assert complete["name"] == "Example + Extras (2026) [-VQ-]"
    assert complete["collection"] == "Complete"
    assert complete["episodes"] == "01-12"


@pytest.mark.parametrize(
    ("audio", "subs", "tag"),
    [
        (["ja", "eng"], [], "Dual Audio"),
        (["Japanese, French", "English"], [], "Multi Audio"),
        (["English"], [], "English Dubbed"),
        (["Japanese"], ["French"], "RAW"),
        (["Japanese"], ["English"], ""),
        (["Japanese"], [], "RAW"),
    ],
)
def test_anime_language_tags(job: Path, audio: list[str], subs: list[str], tag: str):
    update(job, original_language="ja", audio_languages=audio, subtitle_languages=subs)
    result = prepare(job, **RECORD)
    assert result["name"] == "Example - 00 (2026) [Group]" + (f" [{tag}]" if tag else "")


def test_media_tags_and_compatibility(job: Path):
    report = job / "MEDIAINFO_CLEANPATH.txt"
    report.write_text("General\nVideo\nFormat : HEVC\nBit depth : 10 bits\nHDR format : HDR10+\nAudio #1\nFormat : MLP FBA\n")
    preview = prepare(job, **RECORD)
    assert preview["name"].endswith("[HDR10+] [HEVC] [10-bit]")
    assert any("AC-3" in check for check in preview["manual_checks"])
    report.write_text(report.read_text() + "Audio #2\nFormat : AC-3\n")
    assert not any("AC-3" in check for check in prepare(job, **RECORD)["manual_checks"])


@pytest.mark.parametrize(
    ("field", "error"), [("Format : AV1", "video codec"), ("Bit depth : 12 bits", "10-bit"), ("Format : VP9", "video codec"), ("Audio #2\nFormat : Vorbis", "audio codec")]
)
def test_invalid_media(job: Path, field: str, error: str):
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(f"General\nVideo\n{field}\nAudio\nFormat : AAC\n")
    with pytest.raises(ValueError, match=error):
        prepare(job, **RECORD)


def test_bitrate_exception(job: Path):
    (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nFormat : AVC\nAudio\nFormat : AAC LC\nBit rate : 96 kb/s\n")
    update(job, type="WEBRIP")
    with pytest.raises(ValueError, match="128"):
        prepare(job, **RECORD)
    update(job, type="WEBDL")
    assert prepare(job, **RECORD)["ua_type"] == "WEBDL"


def test_animez_labeled_opus_bluray_encode(job: Path, native_job: Meta, native_tracker: AnimeZTracker):
    native_job.type, native_job.source = "ENCODE", "BluRay"
    native_job.original_language, native_job.audio_languages = "ja", ["Japanese", "English"]
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nVideo\nFormat : HEVC\nBit depth : 10 bits\n"
        "Audio #1\nID : 2\nFormat : Opus\nBit rate : 127 kb/s\nTitle : Japanese 128 kbps\nLanguage : Japanese\n"
        "Audio #2\nID : 3\nFormat : Opus\nBit rate : 128 kb/s\nTitle : English 128 kbps\nLanguage : English\n"
    )
    native_job.mediainfo = {
        "media": {
            "track": [
                {"@type": "Audio", "ID": "2", "Format": "Opus", "BitRate": "127456", "Title": "Japanese 128 kbps"},
                {"@type": "Audio", "ID": "3", "Format": "Opus", "BitRate": "127950", "Title": "English 128 kbps"},
            ]
        }
    }
    assert native_tracker.get_additional_checks(native_job)
    review = prepare(job, **RECORD, meta=native_job)
    assert "[Dual Audio]" in review["name"]
    assert not any("128" in check for check in review["unresolved"])

    # The same displayed 127 can round up from below the lower bound.
    native_job.mediainfo["media"]["track"][0]["BitRate"] = "126999"
    with pytest.raises(ValueError, match=r"Audio #1.*126\.999 kb/s"):
        prepare(job, **RECORD, meta=native_job, previous=review)
    with pytest.raises(TrackerRuleError, match=r"Audio #1.*126\.999 kb/s"):
        native_tracker.get_additional_checks(native_job)


def test_animez_rounded_rate_needs_matching_track(job: Path, native_job: Meta, native_tracker: AnimeZTracker):
    native_job.type, native_job.source = "ENCODE", "BluRay"
    (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nFormat : HEVC\nAudio\nID : 2\nFormat : Opus\nBit rate : 128 kb/s\nTitle : Japanese\n")
    audio = {"@type": "Audio", "ID": "3", "Format": "Opus", "BitRate": "127950", "Title": "Japanese"}
    native_job.mediainfo = {"media": {"track": [audio]}}
    assert native_tracker.get_additional_checks(native_job)
    audio["ID"] = "2"
    with pytest.raises(TrackerRuleError, match=r"127\.95 kb/s.*no 128 kb/s label"):
        native_tracker.get_additional_checks(native_job)


@pytest.mark.parametrize(
    "rate,title,allowed",
    [
        ("128 kb/s", "", True),
        ("127 kb/s", "Opus 128 kbps", True),
        ("127.456 kb/s", "Opus [128 KB/S]", True),
        ("127.9 kb/s", "Opus 128kbit/s", True),
        ("0.127 Mb/s", "128k", True),
        ("127 456 b/s", "128 kbps", True),
        ("127 kb/s", "", False),
        ("127 kb/s", "Episode 128", False),
        ("127 kb/s", "1128 kbps", False),
        ("127 kb/s", "128 kHz", False),
        ("127 kb/s", "127.128 kbps", False),
        ("127 kb/s", "128.1 kbps", False),
        ("127 kb/s", "96 kbps", False),
        ("126.999 kb/s", "Opus 128 kbps", False),
        ("96 kb/s", "Opus 128 kbps", False),
    ],
)
def test_animez_audio_floor_is_per_track(job: Path, native_job: Meta, native_tracker: AnimeZTracker, rate: str, title: str, allowed: bool):
    native_job.type, native_job.source = "ENCODE", "BluRay"
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nVideo\nFormat : HEVC\nBit depth : 10 bits\n"
        "Audio #1\nFormat : Opus\nBit rate : 128 kb/s\nTitle : 128 kbps\nLanguage : English\n"
        "Audio #2\nFormat : AAC\nBit rate : 96 kb/s\nTitle : Commentary\n"
        f"Audio #3\nFormat : Opus\nBit rate : {rate}\nTitle : {title}\nLanguage : Japanese\n"
    )
    if allowed:
        assert native_tracker.get_additional_checks(native_job)
    else:
        with pytest.raises(TrackerRuleError, match=r"Audio #3.*Japanese.*Opus.*128 kb/s") as error:
            native_tracker.get_additional_checks(native_job)
        assert rate in str(error.value)


@pytest.mark.parametrize(
    "bps,title,allowed", [(128000, "", True), ("127456", "128 kbps", True), (127000, "128 kbps", True), ("127456", "", False), (126999, "128 kbps", False)]
)
def test_animez_audio_floor_in_json_preview(job: Path, native_job: Meta, native_tracker: AnimeZTracker, bps: str | int, title: str, allowed: bool):
    native_job.type, native_job.source = "ENCODE", "BluRay"
    (job / "MEDIAINFO_CLEANPATH.txt").unlink()
    native_job.mediainfo = {
        "media": {
            "track": [
                {"@type": "General"},
                {"@type": "Video", "Format": "HEVC", "BitDepth": "10"},
                {"@type": "Audio", "Format": "Opus", "BitRate": bps, "Title": title},
            ]
        }
    }
    if allowed:
        assert native_tracker.get_additional_checks(native_job)
    else:
        with pytest.raises(TrackerRuleError, match=r"Audio #1.*128 kb/s"):
            native_tracker.get_additional_checks(native_job)


@pytest.mark.parametrize("extension", ["iso", "m2ts", "webm", "ts", "m4v", "zip", "ass"])
def test_container_rules(job: Path, extension: str):
    write(job / "BASE.torrent", {**INFO, b"name": f"Example.{extension}".encode()})
    with pytest.raises(ValueError, match="private v1"):
        prepare(job, **RECORD)


EDITOR_FIELDS = """<select name="format"><option value="TV">TV</option></select>
          <select name="resolution"><option value="1080p">1080p</option></select>
          <select name="rip_type"><option value="WEB-DL">WEB-DL</option></select>
          <select name="collection_type"><option value="single">Single</option><option value="batch">Batch</option><option value="complete">Complete</option></select>
          <select name="languages[]"><option value="80">Japanese</option><option value="45">English</option><option value="50">French</option></select>"""
SUBTITLE_FIELDS = '<select name="subtitles[]"><option value="45">English</option><option value="50">French</option></select>'


@pytest.fixture
def animez_transport():
    requests: list[httpx.Request] = []
    replies: dict[str, httpx.Response | httpx.RequestError] = {}
    download = bencodepy.encode({b"announce": b"https://tracker.animez.to/announce/sample", b"info": FINAL})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "animez.to"
        requests.append(request)
        path = request.url.path
        if path in replies:
            response = replies[path]
            if isinstance(response, httpx.RequestError):
                raise response
            return response
        if path == "/upload":
            return httpx.Response(
                200,
                text=f"""<form action="/torrents"><input name="_token" value="fictional"><input name="torrent" type="file">
                {EDITOR_FIELDS}
                </form>""",
            )
        if path == "/torrents":
            return httpx.Response(302, headers={"Location": "/torrents/73/edit"})
        if path == "/torrents/73/edit":
            return httpx.Response(
                200,
                text=f'<form method="post" action="/torrents/73"><input name="_method" value="PATCH"><input name="_token" value="editor-token">{EDITOR_FIELDS}{SUBTITLE_FIELDS}</form>',
            )
        if path == "/torrents/73/screenshots":
            return httpx.Response(201, json={"success": True, "image": {"id": len(requests)}})
        if path == "/torrents/73":
            return httpx.Response(303, headers={"Location": "/torrents/73-example"})
        if path == "/torrents/73/download":
            return httpx.Response(200, content=download)
        pytest.fail(f"Unexpected request: {request.method} {path}")

    return httpx.MockTransport(handler), requests, replies, download


UPLOAD_SELECTION: AnimeZSelection = {"anime_id": 42, "mal_id": 123, "title": "Example", "year": 2026, "format_name": "TV"}
UPLOAD_FIELDS = AnimeZFormValues("1080p", "WEB-DL", "single", (80,), (45, 50))
TEST_ANNOUNCE = "https://tracker.animez.to/announce/sample"


@pytest.mark.asyncio
@pytest.mark.parametrize("json_receipt", [False, True])
async def test_animez_upload(job: Path, animez_transport: Any, json_receipt: bool):
    transport, requests, replies, downloaded = animez_transport
    update(job, original_language="ja", audio_languages=["Japanese", "English"], subtitle_languages=["English", "French"])
    if json_receipt:
        replies["/torrents/73"] = httpx.Response(200, json={"success": True, "torrent_url": "https://animez.to/torrents/73"})
        replies["/upload"] = httpx.Response(
            200, text='<meta name="csrf-token" content="fictional"><form action="/torrents"><input name="torrent" type="file"><input name="image_ids[]"></form>'
        )
    base = job / "BASE.torrent"
    original = base.read_bytes()
    (job / "[ANIMEZ].torrent").write_bytes(b"previously saved")
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as session:
        session.cookies.set("animez_test_session", "mock-member", domain="animez.to")
        fields = replace(UPLOAD_FIELDS, languages=(80, 45), description="[b]Notes[/b][br][url=https://example.org]Credits[/url] [Group]")
        result = await AnimeZ(session).upload(job, UPLOAD_SELECTION, fields, announce=TEST_ANNOUNCE)
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/upload"),
        ("POST", "/torrents"),
        ("GET", "/torrents/73/edit"),
        *[("POST", "/torrents/73/screenshots")] * 6,
        ("POST", "/torrents/73"),
        ("GET", "/torrents/73/download"),
    ]
    draft = requests[1].content
    assert b'name="anime_id"\r\n\r\n42' in draft
    assert b'name="torrent"; filename="upload.torrent"' in draft
    candidate = draft.split(b"Content-Type: application/x-bittorrent\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0]
    assert bencodepy.decode(candidate) == {
        b"announce": TEST_ANNOUNCE.encode(),
        b"info": {key: value for key, value in INFO.items() if key != b"source"},
    }
    assert all(request.headers["X-CSRF-Token"] == "editor-token" and b'name="screenshot"' in request.content for request in requests[3:9])
    publish = parse_qs(requests[-2].content.decode())
    assert publish["languages[]"] == ["80", "45"]
    assert publish["subtitles[]"] == ["45", "50"]
    assert publish["_method"] == ["PATCH"]
    assert publish["is_draft"] == ["0"]
    assert publish["collection_type"] == ["single"]
    assert publish["description"] == ["Notes<br>Credits [Group]"]
    assert "file_ids[]" not in publish and "image_ids[]" not in publish
    assert requests[-1].headers["Cookie"] == "animez_test_session=mock-member"
    assert result.torrent_id == 73
    assert result.torrent == job / "[ANIMEZ].torrent"
    assert result.torrent.read_bytes() == downloaded
    assert result.info_hash == hashlib.sha1(bencodepy.encode(FINAL), usedforsecurity=False).hexdigest()
    assert base.read_bytes() == original
    assert not list(job.glob(".animez-*.torrent"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "response", "draft_id", "calls", "message"),
    [
        ("/upload", httpx.Response(200, text='<meta name="csrf-token" content="login-token">'), None, 1, "upload form"),
        ("/upload", httpx.Response(302, headers={"Location": "/login"}), None, 1, "upload form"),
        ("/torrents", httpx.ReadTimeout("sensitive request"), None, 2, "draft status is unknown"),
        ("/torrents", httpx.Response(302, headers={"Location": "https://elsewhere.invalid/torrents/73/edit"}), None, 2, "confirm a draft"),
        ("/torrents/73/screenshots", httpx.Response(422, json={"success": False}), 73, 4, "attachment"),
        ("/torrents/73/screenshots", httpx.Response(200, json={"success": True, "image": {"id": 12}}), 73, 5, "distinct"),
        ("/torrents/73", httpx.ReadTimeout("sensitive request"), 73, 10, "publish status is unknown"),
        ("/torrents/73", httpx.Response(302, headers={"Location": "/torrents/73/edit"}), 73, 10, "confirm publication"),
        ("/torrents/73", httpx.Response(200, json={"success": True, "url": "/torrents/74"}), 73, 10, "confirm publication"),
        ("/torrents/73", httpx.Response(200, json={"success": False, "url": "/torrents/73"}), 73, 10, "confirm publication"),
        ("/torrents/73/download", httpx.Response(302, headers={"Location": "https://elsewhere.invalid/73.torrent"}), 73, 11, "did not return"),
        ("/torrents/73/download", httpx.Response(200, content=b"<html>login</html>"), 73, 11, "saved and verified"),
    ],
)
async def test_animez_stops_on_unverified_response(
    job: Path, animez_transport: Any, path: str, response: httpx.Response | httpx.RequestError, draft_id: int | None, calls: int, message: str
):
    transport, requests, replies, _ = animez_transport
    replies[path] = response
    output = job / "[ANIMEZ].torrent"
    output.write_bytes(b"previously saved")
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as session:
        with pytest.raises(AnimeZUploadError, match=message) as caught:
            await AnimeZ(session).upload(job, UPLOAD_SELECTION, UPLOAD_FIELDS, announce=TEST_ANNOUNCE)
    assert caught.value.torrent_id == draft_id
    assert "sensitive" not in str(caught.value)
    assert len(requests) == calls
    assert requests[-1].url.path == path
    assert output.read_bytes() == b"previously saved"
    assert not list(job.glob(".animez-*.torrent"))


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["mismatched payload", "oversized", "missing entropy"])
async def test_animez_rejects_unusable_download(job: Path, animez_transport: Any, monkeypatch: pytest.MonkeyPatch, problem: str):
    transport, _, replies, _ = animez_transport
    if problem == "oversized":
        monkeypatch.setattr("src.trackers.AVISTAZ.animez.MAX_TORRENT", 128)
        content = b"x" * 129
        message = "exceeds"
    else:
        info = dict(FINAL)
        if problem == "missing entropy":
            del info[b"entropy"]
        else:
            info[b"pieces"] = b"z" * 20
        content = bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": info})
        message = "saved and verified"
    replies["/torrents/73/download"] = httpx.Response(200, content=content)
    async with httpx.AsyncClient(transport=transport) as session:
        with pytest.raises(AnimeZUploadError, match=message) as caught:
            await AnimeZ(session).upload(job, UPLOAD_SELECTION, UPLOAD_FIELDS, announce=TEST_ANNOUNCE)
    assert caught.value.torrent_id == 73
    assert not (job / "[ANIMEZ].torrent").exists()
    assert not list(job.glob(".animez-*.torrent"))


@pytest.mark.asyncio
@pytest.mark.parametrize("announce", ["https://tracker.animez.to/announce", "https://tracker.animez.to.invalid/announce/sample"])
async def test_animez_checks_announce_before_network(job: Path, animez_transport: Any, announce: str):
    transport, requests, _, _ = animez_transport
    async with httpx.AsyncClient(transport=transport) as session:
        with pytest.raises(ValueError, match="personal HTTPS AnimeZ announce"):
            await AnimeZ(session).upload(job, UPLOAD_SELECTION, UPLOAD_FIELDS, announce=announce)
    assert not requests


@pytest.fixture
def native_job(job: Path, monkeypatch: pytest.MonkeyPatch) -> Meta:
    state = job.parent.parent
    meta = Meta(json.loads((job / "meta.json").read_text()))
    meta.base_dir = str(state)
    meta.uuid = job.name
    meta.path = state / "Example.mkv"
    meta.title = "Example"
    meta.name = "Example E00"
    meta.type = "WEBDL"
    meta.subtitle_languages = ["English"]
    monkeypatch.setattr("src.manual_input.cli_ui.ask_yes_no", lambda *_args, **_kwargs: True)
    (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nFormat : AVC\nBit depth : 8 bits\nAudio\nFormat : AAC\n")
    (job / "meta.json").unlink()
    return meta


@pytest.fixture
def native_catalog() -> dict[str, Any]:
    return {
        "animes": [{"id": 42, "external_ids": {"mal": 123}, "title_romaji": "Example", "title_anidb": "Example", "year": 2026, "format": "TV", "status": "releasing"}],
        "torrents": [{"id": 99, "anime": {"id": 51}, "title": "Other Show"}, {"id": 100, "anime": {"id": 42}, "name": "Example - 3", "file_size": 512}],
    }


@pytest.fixture
def native_tracker(animez_transport: Any, monkeypatch: pytest.MonkeyPatch) -> AnimeZTracker:
    transport, _, _, _ = animez_transport
    assert "ANIMEZ" in http_trackers
    factory = tracker_class_map["ANIMEZ"]
    assert factory is AnimeZTracker
    tracker = factory(config={"TRACKERS": {"ANIMEZ": {"announce_url": TEST_ANNOUNCE}}})

    async def load_cookies(_: Meta, name: str) -> CookieJar:
        assert name == "ANIMEZ"
        cookies = httpx.Cookies()
        cookies.set("fictional_member", "fixture", domain="animez.to")
        return cookies.jar

    async def no_anidb_lookup(_meta: Meta, record: Any) -> tuple[int, str]:
        return record.anidb_id, ""

    monkeypatch.setattr(tracker.cookie_validator, "load_session_cookies", load_cookies)
    monkeypatch.setattr(tracker, "_session", lambda cookies: httpx.AsyncClient(cookies=cookies, transport=transport))
    monkeypatch.setattr(tracker, "_lookup_anidb_main_title", no_anidb_lookup)
    return tracker


@pytest.mark.asyncio
@pytest.mark.parametrize("publish_rejected", [False, True])
async def test_native_animez_dispatcher(
    job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any, publish_rejected: bool
):
    _, requests, replies, downloaded = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/upload"] = httpx.Response(
        200,
        text="""
        <form action="/torrents">
          <input name="_token" value="fictional"><input name="torrent" type="file">
          <select name="format"><option value="TV">TV</option></select>
          <select name="resolution"><option value="1080p">1080p</option></select>
          <select name="collection_type"><option value="10">Single</option></select>
          <select name="rip_type"><option value="20">WEB-DL</option></select>
          <select name="languages[]"><option value="101">Japanese</option></select>
        </form>""",
    )
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text="""
        <form method="post" action="/torrents/73">
          <input name="_token" value="editor-token">
          <select name="format"><option value="TV">TV</option></select>
          <select name="resolution"><option value="1080p">1080p</option></select>
          <select name="collection_type"><option value="10">Single</option></select>
          <select name="languages[]"><option value="101">Japanese</option></select>
          <select name="rip_type"><option value="21">WEB-DL</option></select>
          <select name="subtitle_languages[]"><option value="46">English</option></select>
        </form>""",
    )
    assert await native_tracker.validate_credentials(native_job)
    assert native_tracker.get_additional_checks(native_job)
    matches = await native_tracker.search_existing(native_job)
    assert len(matches) == 1
    assert matches[0] == {
        "id": 100,
        "name": "Example - 3",
        "size": 512,
        "link": "https://animez.to/torrents/100",
        "anime_id": 42,
        "episode_start": 3,
        "episode_end": 3,
        "res": None,
        "collection": None,
        "group": None,
    }
    assert requests[-1].url.params.get("type") == "anime"
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Example - 00 (2026) [Group]"
    rip = preview.find("rip_type")
    assert rip is not None and rip.value == "WEB-DL"
    if publish_rejected:
        replies["/torrents/73"] = httpx.Response(422, json={"errors": {"rip_type": ["private"], "private-field": ["private"]}})
    assert await native_tracker.upload(native_job) is not publish_rejected
    status = native_job.tracker_status["ANIMEZ"]
    assert status["torrent_id"] == 73
    output = job / "[ANIMEZ].torrent"
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    values = parse_qs(publish.content.decode())
    assert values["name"] == [preview.name]
    assert values["rip_type"] == ["21"]
    assert values["collection_type"] == ["10"]
    assert values["languages[]"] == ["101"]
    assert values["subtitle_languages[]"] == ["46"]
    assert values["_token"] == ["editor-token"]
    assert values["episode_start"] == ["0"]
    if publish_rejected:
        assert "HTTP 422, fields: rip_type" in status["status_message"]
        assert "private" not in status["status_message"]
        assert not output.exists()
    else:
        assert output.read_bytes() == downloaded
        assert requests[-1].url.path == "/torrents/73/download"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("release", "source", "expected"),
    [
        ("ENCODE", "BluRay", "BDRip"),
        ("ENCODE", "Ultra HD Blu-ray", "BDRip"),
        ("ENCODE", "BD", "BDRip"),
        ("ENCODE", "DVD", "DVDRip"),
        ("REMUX", "BluRay", "BluRay Remux"),
        ("REMUX", "NTSC DVD", "DVD Remux"),
        ("WEBRIP", "Web", "WEBRip"),
    ],
)
async def test_animez_rip_type_preview(native_job: Meta, native_tracker: AnimeZTracker, release: str, source: str, expected: str):
    native_job.debug = True
    native_job.type, native_job.source = release, source
    preview = await native_tracker.get_payload_preview(native_job)
    rip = preview.find("rip_type")
    assert rip and rip.value == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_id", [None, "7", "8"])
async def test_animez_bluray_encode(native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any, saved_id: str | None):
    _, requests, replies, _ = animez_transport
    native_job.type, native_job.source = "ENCODE", "BluRay"
    native_job.name = "Example 1080p BluRay x265-Group"
    if saved_id:
        native_job.manual_answers["animez.rip_type"] = saved_id
    replies["/search"] = httpx.Response(200, json=native_catalog)
    options = '<option value="7">BluRay</option><option value="8">BDRip</option>'
    fields = EDITOR_FIELDS.replace('<option value="WEB-DL">WEB-DL</option>', options)
    replies["/upload"] = httpx.Response(200, text=f'<form action="/torrents"><input name="_token" value="token"><input type="file" name="torrent">{fields}</form>')
    # Option 8 means BDRip on the first form but BluRay in the editor.
    editor = fields.replace('value="8"', 'value="19"').replace('value="7"', 'value="8"')
    replies["/torrents/73/edit"] = httpx.Response(200, text=f'<form method="post" action="/torrents/73"><input name="_token" value="edit">{editor}{SUBTITLE_FIELDS}</form>')
    if saved_id:
        assert not await native_tracker.upload(native_job)
        assert "BDRip" in native_job.tracker_status["ANIMEZ"]["status_message"]
        assert [request.url.path for request in requests if request.method == "POST"] == ([] if saved_id == "7" else ["/torrents"])
    else:
        assert await native_tracker.upload(native_job)
        assert parse_qs(requests[-2].content.decode())["rip_type"] == ["19"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("release", "disc"), [("DISC", ""), ("ENCODE", "BDMV")])
async def test_animez_does_not_upload_disc_structures(native_job: Meta, native_tracker: AnimeZTracker, animez_transport: Any, release: str, disc: str):
    native_job.type, native_job.is_disc, native_job.source = release, disc, "BluRay"
    assert not await native_tracker.upload(native_job)
    assert not animez_transport[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["inline", "override", "saved", "cleared"])
async def test_animez_plain_description(job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any, origin: str):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    notes = (
        "[center][B][color=#abcdef]Notes [1080p][/color][/B][/center]\r\n"
        "[list][*]Japanese audio[*][i]English[/i] subtitles[/list]"
        "[url=https://example.org/full][img=250]https://example.org/thumb[/img][/url]"
    )
    native_job.description_inline = notes if origin == "inline" else "Earlier notes"
    if origin == "override":
        native_job.description_override = notes
    if origin in {"saved", "cleared"}:
        save_review(job, notes if origin == "saved" else "")
    assert await native_tracker.upload(native_job)
    publish = parse_qs(requests[-2].content.decode())
    expected = "Release group: Group" if origin == "cleared" else "Notes [1080p]<br><br>- Japanese audio<br>- English subtitles<br><br>Release group: Group"
    assert publish["description"] == [expected]
    assert publish["name"] == ["Example - 00 (2026) [Group]"]
    assert native_job.description_inline == (notes if origin == "inline" else "Earlier notes")
    if origin in {"saved", "cleared"}:
        assert load_review(job)["content"] == (notes if origin == "saved" else "")


@pytest.mark.asyncio
async def test_animez_description_line_breaks(native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.description_inline = "Source\r\nVideo\rAudio\nSubs<br>Notes<BR />Credits<br/>\n\nThanks"
    assert await native_tracker.upload(native_job)
    publish = parse_qs(requests[-2].content.decode())
    assert publish["description"] == ["Source<br>Video<br>Audio<br>Subs<br>Notes<br>Credits<br><br>Thanks<br><br>Release group: Group"]


@pytest.mark.asyncio
async def test_native_animez_debug_and_missing_mal(native_job: Meta, native_tracker: AnimeZTracker, animez_transport: Any):
    _, requests, _, _ = animez_transport
    native_job.debug = True
    assert await native_tracker.validate_credentials(native_job)
    assert await native_tracker.search_existing(native_job) == []
    assert await native_tracker.upload(native_job)
    assert native_job.tracker_status["ANIMEZ"]["skip_client_injection"]
    assert not requests
    native_job.mal_id = 0
    with pytest.raises(TrackerRuleError, match="MyAnimeList ID"):
        native_tracker.get_additional_checks(native_job)
    assert not await native_tracker.upload(native_job)


@pytest.mark.asyncio
async def test_native_animez_rejects_wrong_catalog_id(native_job: Meta, native_tracker: AnimeZTracker, animez_transport: Any):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json={"animes": [{"id": 42, "external_ids": {"mal": 999}, "title": "Example", "year": 2026, "format": "TV"}]})
    assert not await native_tracker.upload(native_job)
    assert "matched MAL 123" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert [(request.method, request.url.path) for request in requests] == [("GET", "/search")]


@pytest.mark.asyncio
async def test_native_animez_asks_for_ambiguous_catalog_match(native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any):
    _, requests, replies, _ = animez_transport
    native_catalog["animes"].append({**native_catalog["animes"][0], "id": 43, "title": "Alternate entry"})
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.answers["animez.entry"] = "43"
    assert await native_tracker.upload(native_job)
    draft = next(req for req in requests if req.url.path == "/torrents")
    assert b'name="anime_id"\r\n\r\n43' in draft.content


@pytest.mark.parametrize(
    ("title", "year", "metadata", "options", "expected"),
    [
        ("Kumo no Ki: Tanpopo Umi Zenpen", 2026, {"episode": "E09", "tag": "-MistQuills"}, {}, "Kumo no Ki: Tanpopo Umi Zenpen - 09 (2026) [MistQuills]"),
        (
            "Daybreak: Hoshi no Niwa Archive Rangers (2026)",
            2026,
            {"episode": "E01", "tag": "-MistQuills"},
            {},
            "Daybreak: Hoshi no Niwa Archive Rangers (2026) - 01 [MistQuills]",
        ),
        (
            "Tokeidai Minto",
            1996,
            {"episode": "E1248-E1286", "tv_pack": True, "season": 33, "tag": "-MistQuills"},
            {},
            "Tokeidai Minto (Season 33) - 1248-1286 (1996) [MistQuills]",
        ),
        (
            "Sunaba no Komichi (2026)",
            2026,
            {"episode": "E01-E05", "tv_pack": True, "season": 2, "tag": "--VQ-", "audio_languages": ["Japanese", "English"]},
            {},
            "Sunaba no Komichi (2026) - 01-05 [-VQ-] [Dual Audio]",
        ),
        (
            "Pencil Miko-chan",
            1992,
            {"episode": "E01-E57", "tv_pack": True, "season": 1, "tag": "-LumaLuma", "bit_depth": 10},
            {"specials": True},
            "Pencil Miko-chan - 01-57 + Special (1992) [LumaLuma] [10-bit]",
        ),
        (
            "Marble Orbit",
            1998,
            {"episode": "E01-E26", "tv_pack": True, "season": 1, "tag": "--VQ-", "type": "REMUX", "audio_languages": ["Japanese", "English"]},
            {"complete": True, "extras": True},
            "Marble Orbit + Extras (1998) [-VQ-] [Dual Audio]",
        ),
    ],
)
def test_member_guide_titles(job: Path, title: str, year: int, metadata: dict[str, Any], options: dict[str, Any], expected: str):
    update(job, original_language="ja", subtitle_languages=["English"], **metadata)
    if metadata.get("tv_pack"):
        start, end = metadata["episode"].replace("E", "").split("-")
        additional = ["SP01.mkv"] if options.get("specials") else ["NCOP.mkv"] if options.get("extras") else []
        pack(job, int(start), int(end), *additional)
    assert prepare(job, **{**RECORD, "title": title, "year": year, **options})["name"] == expected


@pytest.mark.asyncio
async def test_animez_confirms_exact_main_title_when_catalog_only_has_romaji(
    job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any
):
    _, requests, replies, _ = animez_transport
    del native_catalog["animes"][0]["title_anidb"]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.unattended = True
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "[Provisional] Example - 00 (2026) [Group]"
    provisional = preview.find("provisional_name")
    assert provisional is not None and provisional.value == "Example - 00 (2026) [Group]"
    deferred_name = preview.find("name")
    assert deferred_name is not None and deferred_name.kind == "deferred" and "AniDB" in deferred_name.note
    assert not await native_tracker.upload(native_job)
    assert all(request.method == "GET" for request in requests)
    native_job.unattended = False
    native_job.answers["animez.title"] = "Verified Main Title (2026)"
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Verified Main Title (2026) - 00 [Group]"
    assert preview.find("provisional_name") is None
    confirmed_name = preview.find("name")
    assert confirmed_name is not None and confirmed_name.kind == "readonly" and confirmed_name.value == preview.name
    assert await native_tracker.upload(native_job)
    draft = next(req for req in requests if req.url.path == "/torrents")
    assert f'name="name"\r\n\r\n{preview.name}'.encode() in draft.content
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    assert parse_qs(publish.content.decode())["name"] == [preview.name]
    assert {path.name for path in job.glob("*.json")} == {"screenshot_manifest.json", "animez-workflow.json"}


@pytest.mark.asyncio
async def test_animez_webui_confirmation_asks_anidb_title_and_matches_submission(
    job: Path,
    native_job: Meta,
    native_tracker: AnimeZTracker,
    native_catalog: dict[str, Any],
    animez_transport: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _, requests, replies, _ = animez_transport
    del native_catalog["animes"][0]["title_anidb"]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.trackers = ["ANIMEZ"]
    native_job.path = str(native_job.path)
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "animez-preview-test")
    monkeypatch.setattr(webui_events, "_current_item", None)

    asked: list[tuple[str, Any]] = []

    def fake_ask_string(prompt: str, default: Any = None) -> str:
        prompt_id = webui_events.prompt_open("text", prompt, default=default)
        try:
            asked.append((prompt, default))
            return "Verified Main Title (2026)"
        finally:
            webui_events.prompt_close(prompt_id)

    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", fake_ask_string)
    monkeypatch.setattr("src.uphelper.cli_ui.read_input", lambda: "yes")

    helper = UploadHelper({"DEFAULT": {"sfx_on_prompt": False}, "TRACKERS": {"ANIMEZ": {"announce_url": TEST_ANNOUNCE}}})
    helper.tracker_class_map = {"ANIMEZ": lambda **_kwargs: native_tracker}

    assert await helper.get_confirmation(native_job) is True
    assert asked == [("Confirm the exact AniDB main title for AnimeZ", "Example")]

    prefix = webui_events.event_prefix("animez-preview-test")
    events = [json.loads(line[len(prefix) :]) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
    open_events = [event for event in events if event["kind"] == "prompt" and event["action"] == "open"]
    field_event = next(event for event in open_events if event["context"].get("title") == "AnimeZ AniDB main title")
    assert field_event["default"] == "Example"
    assert field_event["context"]["summary"]["Provisional title"] == "Example - 00 (2026) [Group]"
    confirm_ctx = next(event["context"] for event in open_events if event["context"].get("kind") == "confirm")
    expected = "Verified Main Title (2026) - 00 [Group]"
    assert confirm_ctx["release_names"] == {"ANIMEZ": expected}
    assert confirm_ctx["payloads"][0]["tracker"] == "ANIMEZ"
    assert confirm_ctx["payloads"][0]["name"] == expected
    assert "payload_notice" not in confirm_ctx
    assert all(request.method == "GET" for request in requests)

    assert await native_tracker.upload(native_job)
    assert len(asked) == 1
    draft = next(req for req in requests if req.url.path == "/torrents")
    assert f'name="name"\r\n\r\n{expected}'.encode() in draft.content
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    assert parse_qs(publish.content.decode())["name"] == [expected]
    assert {path.name for path in job.glob("*.json")} == {"screenshot_manifest.json", "animez-workflow.json"}


@pytest.mark.asyncio
async def test_animez_webui_confirmation_shows_provisional_title_when_prompt_declined(
    native_job: Meta,
    native_tracker: AnimeZTracker,
    native_catalog: dict[str, Any],
    animez_transport: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _, requests, replies, _ = animez_transport
    del native_catalog["animes"][0]["title_anidb"]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.trackers = ["ANIMEZ"]
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "animez-declined-test")
    monkeypatch.setattr(webui_events, "_current_item", None)

    def decline(_prompt: str, **_kwargs: Any) -> str:
        raise EOFError

    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", decline)
    monkeypatch.setattr("src.uphelper.cli_ui.read_input", lambda: "no")

    helper = UploadHelper({"DEFAULT": {"sfx_on_prompt": False}, "TRACKERS": {"ANIMEZ": {"announce_url": TEST_ANNOUNCE}}})
    helper.tracker_class_map = {"ANIMEZ": lambda **_kwargs: native_tracker}

    assert await helper.get_confirmation(native_job) is False
    prefix = webui_events.event_prefix("animez-declined-test")
    events = [json.loads(line[len(prefix) :]) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
    confirm_ctx = next(event["context"] for event in events if event["kind"] == "prompt" and event["action"] == "open" and event["context"].get("kind") == "confirm")
    assert confirm_ctx["release_names"] == {"ANIMEZ": "[Provisional] Example - 00 (2026) [Group]"}
    assert confirm_ctx["payloads"][0]["name"] == "[Provisional] Example - 00 (2026) [Group]"
    assert "payload_notice" not in confirm_ctx
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_animez_provisional_preview_fallbacks(job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any):
    _, requests, replies, _ = animez_transport
    native_job.year = 2026
    native_job.bit_depth = None  # type: ignore[assignment]

    # Debug mode: visible provisional title with no network requests.
    native_job.debug = True
    debug_preview = await native_tracker.get_payload_preview(native_job)
    assert debug_preview.name == "[Provisional] Example - 00 (2026) [Group]"
    assert not requests
    native_job.debug = False

    # Missing MAL ID: visible provisional title with no network requests.
    native_job.mal_id = 0
    no_mal_preview = await native_tracker.get_payload_preview(native_job)
    assert no_mal_preview.name == "[Provisional] Example - 00 (2026) [Group]"
    assert not requests
    native_job.mal_id = 123

    # Catalog lookup failure: visible provisional title and reason in deferred note.
    replies["/search"] = httpx.Response(200, json={"animes": []})
    miss_preview = await native_tracker.get_payload_preview(native_job)
    assert miss_preview.name == "[Provisional] Example - 00 (2026) [Group]"
    miss_name = miss_preview.find("name")
    assert miss_name is not None and miss_name.kind == "deferred" and "MAL 123" in miss_name.note

    # Ambiguous catalog match while unattended: visible provisional title.
    native_job.unattended = True
    ambiguous = {"animes": [native_catalog["animes"][0], {**native_catalog["animes"][0], "id": 43, "title_anidb": "Alternate"}], "torrents": []}
    replies["/search"] = httpx.Response(200, json=ambiguous)
    ambiguous_preview = await native_tracker.get_payload_preview(native_job)
    assert ambiguous_preview.name == "[Provisional] Example - 00 (2026) [Group]"

    # Rule rejection (finished TV single): keep the normal title in the naming section and record the block reason.
    finished = {"animes": [{**native_catalog["animes"][0], "status": "finished"}], "torrents": []}
    replies["/search"] = httpx.Response(200, json=finished)
    finished_preview = await native_tracker.get_payload_preview(native_job)
    assert finished_preview.name == "Example - 00 (2026) [Group]"
    assert finished_preview.find("provisional_name") is None
    blocked_reason = finished_preview.find("blocked_reason")
    assert blocked_reason is not None and "Finished TV" in str(blocked_reason.value)
    finished_name = finished_preview.find("name")
    assert finished_name is not None and finished_name.kind == "deferred" and "Finished TV" in finished_name.note

    # Episode mismatch (too many or too few episodes vs finished catalog entry): keep normal clean title, surface warning.
    native_job.tv_pack = True
    native_job.episode = "01-25"
    pack(job, 1, 25)
    cour_split = {"animes": [{**native_catalog["animes"][0], "status": "finished", "episodes": 12}], "torrents": []}
    replies["/search"] = httpx.Response(200, json=cour_split)
    cour_name = await native_tracker.get_name(native_job)
    assert cour_name == "Example (Season 02) - 01-25 (2026) [Group]"
    cour_preview = await native_tracker.get_payload_preview(native_job)
    assert cour_preview.name == cour_name
    assert cour_preview.find("provisional_name") is None
    assert any("01-25" in item and "12 episodes" in item and "do not line up" in item for item in native_job.animez_review["warnings"])

    native_job.episode = "01-10"
    pack(job, 1, 10)
    native_job.animez_review = {}
    short_name = await native_tracker.get_name(native_job)
    assert short_name == "Example (Season 02) - 01-10 (2026) [Group]"
    assert any("01-10" in item and "fewer episodes" in item and "do not line up" in item for item in native_job.animez_review["warnings"])

    native_job.tv_pack = False
    native_job.episode = "00"
    native_job.animez_review = {}
    write(job / "BASE.torrent", {b"name": b"Example.mkv", b"piece length": 16384, b"pieces": b"0" * 20, b"length": 1})

    # Missing MediaInfo file during preview: falls back to meta.mediainfo without hiding the title.
    (job / "MEDIAINFO_CLEANPATH.txt").unlink()
    native_job.mediainfo = {
        "media": {
            "track": [
                {"@type": "General", "Format": "Matroska"},
                {"@type": "Video", "Format": "HEVC", "BitDepth": "10"},
                {"@type": "Audio", "Format": "AAC"},
            ]
        }
    }
    replies["/search"] = httpx.Response(200, json=native_catalog)
    no_mi_preview = await native_tracker.get_payload_preview(native_job)
    assert no_mi_preview.name == "Example - 00 (2026) [Group] [HEVC] [10-bit]"
    assert {path.name for path in job.glob("*.json")} == {"screenshot_manifest.json"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "folder, filename",
    [
        ("Example", "0{}.mkv"),
        ("Example 2nd Season", "0{}.mkv"),
        ("Example 2ndSeason", "0{}.mkv"),
        ("Example S02v2 [1080p]", "0{}.mkv"),
        ("Example \uff33\uff10\uff12 \u3010BD 1080p\u3011", "0{}.mkv"),
        ("Example S02 [BD] [1080p] [Group]", "0{}.mkv"),
        ("Example", "Example 2nd Season - 0{}.mkv"),
        ("Example", "Example 2ndSeason - 0{}.mkv"),
        ("Example", "Example 2nd Season - 0{}v2.mkv"),
        ("Example", "Example 2nd Season E0{}.mkv"),
    ],
)
async def test_animez_complete_pack_title_and_form_agree(
    job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any, folder: str, filename: str
):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack = True
    native_job.episode = "E01-E02"
    native_job.season = "S02"
    native_job.unattended = True
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info[b"name"] = folder.encode()
    info[b"files"] = [{b"path": [filename.format(episode).encode()], b"length": 6} for episode in (1, 2)]
    write(job / "BASE.torrent", info)
    replies["/torrents/73/download"] = httpx.Response(
        200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": {**info, b"source": b"ANIMEZ", b"entropy": 17}})
    )
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Example (2026) [Group]"
    assert not native_job.animez_review["unresolved"]
    assert await native_tracker.upload(native_job)
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    values = parse_qs(publish.content.decode())
    assert values["name"] == [preview.name]
    assert values["collection_type"] == ["complete"]


@pytest.mark.asyncio
async def test_animez_pack_uses_episode_screenshots_when_main_has_fewer_than_six(
    job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any
):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack = True
    native_job.episode = "E01-E02"
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info[b"name"] = b"Example"
    info[b"files"] = [{b"path": [b"01.mkv"], b"length": 6}, {b"path": [b"02.mkv"], b"length": 6}]
    write(job / "BASE.torrent", info)
    replies["/torrents/73/download"] = httpx.Response(
        200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": {**info, b"source": b"ANIMEZ", b"entropy": 17}})
    )

    # Reduce main group to 4 distinct PNGs and add FILE_1, FILE_2, and an unrelated group.
    state = job.parent.parent
    screenshot_manifest.clear_group(state, job.name, "main")
    screens = job / "screenshots"

    def add_group(group: str, colors: list[tuple[int, int, int]]) -> list[Path]:
        paths = []
        for idx, color in enumerate(colors):
            path = screens / f"{group}-{idx}.png"
            Image.new("RGB", (32, 16), color).save(path)
            paths.append(path)
        return screenshot_manifest.register(state, job.name, paths, group)

    main_files = add_group("main", [(i, 1, 0) for i in range(4)])
    file1 = add_group("FILE_1", [(10, 2, 0), (11, 2, 0)])
    file2 = add_group("FILE_2", [(20, 3, 0), (21, 3, 0)])
    ignored = add_group("comparison", [(30, 4, 0), (31, 4, 0)])

    assert await native_tracker.upload(native_job)
    uploaded_names = [req.content.split(b'filename="', 1)[1].split(b'"', 1)[0].decode() for req in requests if req.url.path == "/torrents/73/screenshots"]
    assert len(uploaded_names) == 6
    assert uploaded_names[:4] == [path.name for path in main_files]
    assert uploaded_names[4:] == [file1[0].name, file2[0].name]
    assert all(path.name not in uploaded_names for path in ignored)


@pytest.mark.asyncio
async def test_animez_non_pack_tops_up_screenshots_and_validates_before_field_prompts(
    job: Path,
    native_job: Meta,
    native_tracker: AnimeZTracker,
    native_catalog: dict[str, Any],
    animez_transport: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.subtitle_languages = ["English", "Arabic", "German"]
    state = job.parent.parent
    screenshot_manifest.clear_group(state, job.name, "main")
    screens = job / "screenshots"
    initial = []
    for i in range(4):
        path = screens / f"short-{i}.png"
        Image.new("RGB", (32, 16), (i, 5, 0)).save(path)
        initial.append(path)
    screenshot_manifest.register(state, job.name, initial, "main")

    # Without a video file to capture from, upload fails before loading /upload or prompting for subtitles.
    def fail_ask(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("should not prompt for fields when local screenshots are insufficient")

    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", fail_ask)
    assert not await native_tracker.upload(native_job)
    assert "six distinct" in native_job.tracker_status["ANIMEZ"]["status_message"].lower()
    assert [(req.method, req.url.path) for req in requests] == [("GET", "/search")]

    # With a local video file and edit-form subtitle options, AnimeZ tops up 2 screenshots and resolves all subtitles without prompting.
    video_file = state / "Example.mkv"
    video_file.write_bytes(b"video")
    native_job.video = str(video_file)
    captured_counts: list[int] = []

    async def fake_capture(path: str, filename: str, folder_id: str, base_dir: str, meta: Meta, count: int, force: bool, frames: str, cleanup: bool, group: str) -> None:
        assert Path(path) == video_file
        assert (filename, folder_id, base_dir) == (video_file.name, job.name, str(state))
        assert meta is not native_job and meta.trackers == ["ANIMEZ"] and not meta.retake
        assert (force, frames, cleanup, group) == (True, "", False, "main")
        captured_counts.append(count)
        extra = []
        for i in range(count):
            path = screens / f"topup-{i}.png"
            Image.new("RGB", (32, 16), (100 + i, 5, 0)).save(path)
            extra.append(path)
        screenshot_manifest.register(state, job.name, extra, "main")

    monkeypatch.setattr("src.takescreens.screenshots", fake_capture)
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text=f"""
        <form method="post" action="/torrents/73">
          <input name="_token" value="editor-token">
          {EDITOR_FIELDS}
          <select name="subtitles[]">
            <option value="5">Arabic</option>
            <option value="45">English</option>
            <option value="52">German</option>
          </select>
        </form>""",
    )
    assert await native_tracker.upload(native_job)
    assert captured_counts == [2]
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    assert parse_qs(publish.content.decode())["subtitles[]"] == ["45", "5", "52"]


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [True, False])
@pytest.mark.parametrize("series", ["Flute of Dew", "Tsuyu no Fue"])
async def test_animez_uses_season_identity_from_prep_through_publication(job, native_job, native_tracker, animez_transport, monkeypatch, finished, series):
    # The series is the first search hit. ARM knows the season's AniList to AniDB link but lacks its MAL link.
    _, requests, replies, _ = animez_transport
    media = [
        {"id": 900001, "idMal": 80001, "title": {"english": "Flute of Dew", "romaji": "Tsuyu no Fue: Flute of Dew"}, "seasonYear": 2020, "episodes": 13},
        {"id": 900002, "idMal": 80002, "title": {"english": "Flute of Dew Season 2", "romaji": "Tsuyu no Fue: Flute of Dew 2nd Season"}, "seasonYear": 2024, "episodes": 26},
    ]
    lookups = []

    def external(request):
        if request.url.host == "graphql.anilist.co":
            return httpx.Response(200, json={"data": {"Page": {"media": media}}})
        if request.url.path == "/api/v2/themoviedb":
            return httpx.Response(200, json=[{"themoviedb-season": 2, "myanimelist": None}])
        if request.url.path.endswith("/tv/60001"):
            show = {"name": series, "first_air_date": "2020-02-03", "overview": "", "genres": [{"id": 16, "name": "Animation"}], "original_language": "ja"}
            return httpx.Response(200, json=show)
        if request.url.host == "api.themoviedb.org":
            return httpx.Response(200, json={})
        if str(request.url).startswith(ARM_IDS_URL):
            source = request.url.params["source"]
            lookups.append((source, request.url.params["id"]))
            return httpx.Response(200, json={"anidb": None} if source == "myanimelist" else {"anidb": 70002, "myanimelist": None})
        if str(request.url) == ANIDB_TITLES_URL:
            return httpx.Response(200, content=gzip.compress(b'<animetitles><anime aid="70002"><title type="main">Tsuyu no Fue (2024)</title></anime></animetitles>'))
        pytest.fail(f"Unexpected request to {request.url.host}")

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(**{"transport": httpx.MockTransport(external), **kwargs}))
    monkeypatch.delattr(native_tracker, "_lookup_anidb_main_title")
    native_job.update(await tmdb_other_meta(60001, path="Flute of Dew S02", category="TV", base_dir=native_job.base_dir))
    assert (native_job.mal_id, native_job.year) == (80002, 2020)
    native_job.tv_pack, native_job.season, native_job.episode = True, "S02", ""
    native_job.unattended = True
    native_job.tag = ""
    pack(job, 1, 26)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    replies["/torrents/73/download"] = httpx.Response(
        200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": {**info, b"source": b"ANIMEZ", b"entropy": 17}})
    )
    entries = [
        {"id": 41, "mal_id": 80001, "title_anidb": "Tsuyu no Fue", "year": 2020, "format": "TV", "status": "finished", "episodes": 13},
        {"id": 42, "mal_id": 80002, "title_romaji": "Tsuyu no Fue: Niji no Tobira", "format": "TV", "episodes": 26, "status": "finished" if finished else ""},
    ]
    if not finished:
        entries[1]["year"] = 2020
    replies["/search"] = httpx.Response(200, json={"animes": entries, "torrents": [{"id": 9, "anime_id": 41, "name": "Tsuyu no Fue (2020)"}]})
    expected = "Tsuyu no Fue (2024)" if finished else "Tsuyu no Fue (2024) - 01-26"
    assert await native_tracker.get_name(native_job) == expected
    assert (await native_tracker.get_payload_preview(native_job)).name == expected
    selection = native_job.animez_review["selection"]
    assert (selection["anime_id"], selection["mal_id"], selection["anidb_id"], selection["year"]) == (42, 80002, 70002, 2024)
    assert await native_tracker.search_existing(native_job) == []
    assert await native_tracker.upload(native_job)
    assert lookups == [("myanimelist", "80002"), ("anilist", "900002")]
    draft = next(request for request in requests if request.url.path == "/torrents")
    assert b'name="anime_id"\r\n\r\n42' in draft.content
    assert f'name="name"\r\n\r\n{expected}'.encode() in draft.content
    publish = parse_qs(next(request for request in requests if request.url.path == "/torrents/73").content.decode())
    assert (publish["name"], publish["episode_start"], publish["episode_end"]) == ([expected], ["1"], ["26"])


@pytest.mark.asyncio
async def test_animez_auto_resolves_anidb_main_title_without_prompting(
    job: Path,
    native_job: Meta,
    native_tracker: AnimeZTracker,
    native_catalog: dict[str, Any],
    animez_transport: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    clear_anidb_title_cache()
    _, requests, replies, _ = animez_transport
    del native_catalog["animes"][0]["title_anidb"]
    native_catalog["animes"][0]["title_romaji"] = "Wrong Catalog Alias"
    replies["/search"] = httpx.Response(200, json=native_catalog)

    xml_body = gzip.compress(
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <animetitles>
          <anime aid="70003">
            <title type="official" xml:lang="en">English Alias</title>
            <title type="main" xml:lang="x-jat">Exact AniDB Main Title (2026)</title>
          </anime>
        </animetitles>"""
    )
    external_calls: list[str] = []

    def external_handler(request: httpx.Request) -> httpx.Response:
        external_calls.append(str(request.url))
        if str(request.url).startswith(ARM_IDS_URL):
            assert request.url.params.get("source") == "myanimelist"
            assert request.url.params.get("id") == "123"
            return httpx.Response(200, json={"anidb": 70003})
        if str(request.url) == ANIDB_TITLES_URL:
            assert "Upload-Assistant" in request.headers.get("User-Agent", "")
            return httpx.Response(200, content=xml_body)
        pytest.fail(f"Unexpected external request: {request.url}")

    external_transport = httpx.MockTransport(external_handler)

    async def lookup(meta: Meta, record: Any) -> tuple[int, str]:
        async with httpx.AsyncClient(transport=external_transport) as client:
            return await resolve_anidb_identity(
                mal_id=meta.mal_id,
                anidb_id=record.anidb_id,
                base_dir=meta.base_dir or "",
                config=native_tracker.config,
                client=client,
            )

    def fail_prompt(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("AniDB main title should resolve automatically without prompting")

    monkeypatch.setattr(native_tracker, "_lookup_anidb_main_title", lookup)
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", fail_prompt)

    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Exact AniDB Main Title (2026) - 00 [Group]"
    assert native_job.animez_review["selection"]["anidb_id"] == 70003
    assert preview.find("provisional_name") is None
    assert await native_tracker.upload(native_job)

    # Cached across preview + upload (only 1 ARM call + 1 AniDB dump fetch total).
    assert len(external_calls) == 2
    draft = next(req for req in requests if req.url.path == "/torrents")
    assert f'name="name"\r\n\r\n{preview.name}'.encode() in draft.content
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    assert parse_qs(publish.content.decode())["name"] == [preview.name]
    assert {path.name for path in job.glob("*.json")} == {"screenshot_manifest.json", "animez-workflow.json"}

    # Re-reading after clearing memory cache uses the on-disk 24h+ cache without re-fetching AniDB.
    clear_anidb_title_cache()
    native_catalog["animes"][0]["external_ids"]["anidb"] = 70003
    replies["/search"] = httpx.Response(200, json=native_catalog)
    preview_again = await native_tracker.get_payload_preview(native_job)
    assert preview_again.name == "Exact AniDB Main Title (2026) - 00 [Group]"
    assert len(external_calls) == 2


@pytest.mark.asyncio
async def test_anidb_resolver_rejects_ambiguous_arm_and_unsafe_xml(tmp_path: Path):
    clear_anidb_title_cache()
    with pytest.raises(ValueError, match="DTD"):
        parse_anidb_main_titles(b'<!DOCTYPE animetitles [<!ENTITY x "y">]><animetitles/>')

    def ambiguous_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(ARM_IDS_URL):
            return httpx.Response(200, json=[{"anidb": 100}, {"anidb": 200}])
        pytest.fail(f"Should not fetch AniDB titles on ambiguous ARM mapping: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(ambiguous_handler)) as client:
        assert await resolve_anidb_main_title(mal_id=999999, base_dir=tmp_path, client=client) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", " 1080p"])
async def test_animez_real_dupe_checks_and_recheck(native_job, native_tracker, native_catalog, animez_transport, monkeypatch, suffix):
    native_job.trackers = ["ANIMEZ"]
    native_job.season, native_job.episode = "S01", "E03"
    native_job.name = "Example S01E03 1080p WEB-DL H.264-Group"
    native_job.unattended = True
    native_job.dupe = True  # A force flag does not establish ownership.
    native_catalog["torrents"] = [{"id": 101, "anime_id": 42, "name": f"Example - 03 (2026) [Group]{suffix}"}]
    _, _, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    monkeypatch.setitem(trackerstatus.tracker_class_map, "ANIMEZ", Mock(return_value=native_tracker, supported_categories=("TV", "MOVIE")))
    config = {"DEFAULT": {}, **native_tracker.config}
    assert await trackerstatus.TrackerStatusManager(config).process_all_trackers(native_job) == 0
    assert native_job.tracker_status["ANIMEZ"]["dupe"]
    known = native_job.initial_dupes["ANIMEZ"]
    assert known[0]["episode_start"] == 3 and known[0]["group"] == "Group"
    assert await DupeChecker(config).filter_dupes(known, native_job, "ANIMEZ")
    assert await recheck_dupes_after_wait(native_job, config, "ANIMEZ", native_tracker, "scheduled")
    native_catalog["torrents"][0]["id"] = 102
    replies["/search"] = httpx.Response(200, json=native_catalog)
    assert not await recheck_dupes_after_wait(native_job, config, "ANIMEZ", native_tracker, "scheduled")
    native_catalog["torrents"][0].update(id=103, name="Example", episode_start=1, episode_end=12, collection_type="Batch", resolution="1080p")
    replies["/search"] = httpx.Response(200, json=native_catalog)
    assert not await recheck_dupes_after_wait(native_job, config, "ANIMEZ", native_tracker, "bandwidth")


def _listing_row(torrent_id, *, group="Group", resolution="1080p", rip="BDRip", anime_id=42):
    return f"""<tr><td><a href="/anime/{anime_id}"></a>
        <a class="torrent-link" href="https://animez.to/torrents/{torrent_id}">Example (2026) [{group}] [Dual Audio] [HEVC] [10-bit]</a>
        <span class="badge">{resolution}</span><span class="badge">{rip}</span><span class="badge">Complete</span>
        </td><td><a href="/torrents/{torrent_id}/download">Download</a></td><td>12.34 GB</td></tr>"""


@pytest.mark.asyncio
@pytest.mark.parametrize("rip, exact", [("BDRip", True), ("BluRay", False), ("", False), ("WEB-DL", False)])
async def test_saved_rip_id_requires_known_matching_listing(job, native_job, native_tracker, native_catalog, animez_transport, rip, exact):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode, native_job.season = True, "", "S02"
    native_job.manual_answers["animez.rip_type"] = "8"
    pack(job, 1, 13)
    native_catalog["animes"][0].update(status="finished", episode_count=13, torrents_count=1)
    native_catalog["torrents"] = []
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/torrents"] = httpx.Response(200, text=f"<table>{_listing_row(7, rip=rip)}</table>")
    replies["/upload"] = httpx.Response(
        200,
        text='<form action="/torrents"><input name="_token" value="token"><input type="file" name="torrent">'
        '<select name="rip_type"><option value="8">BDRip</option></select></form>',
    )
    entries = await native_tracker.search_existing(native_job)
    assert entries[0]["complete_match"] is exact


def test_reviewed_listing_normalizes_display_and_defaults():
    from src.trackers.AVISTAZ.animez import _same_conflict

    listing = {"id": 7, "anime_id": 42, "size": "12.34 GB", "group": "Group", "episode_start": 1, "episode_end": 3, "res": "1080p"}
    reviewed = dict(listing, id="7", size=13249974108, coverage_uncertain=False)
    assert _same_conflict(listing, reviewed)
    for change in ({"id": 8}, {"group": "Other"}, {"episode_end": 4}, {"size": "12.35 GB"}, {"res": "720p"}, {"coverage_uncertain": True}):
        assert not _same_conflict({**listing, **change}, reviewed)


@pytest.mark.asyncio
@pytest.mark.parametrize("attended", [True, False])
async def test_complete_pack_outside_quick_search_is_blocked(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, attended):
    _, requests, replies, _ = animez_transport
    native_job.trackers = ["ANIMEZ"]
    native_job.tv_pack, native_job.episode, native_job.season = True, "", "S02"
    native_job.type, native_job.source = "ENCODE", "BluRay"
    native_job.unattended, native_job.dupe = not attended, True
    pack(job, 1, 13)
    native_catalog["animes"][0].update(status="finished", episode_count=13, torrents_count=11)
    native_catalog["torrents"] = [{"id": i, "anime": {"id": 42}, "name": f"Example (2026) [Studio{i}]", "resolution": "1080p", "file_size": 1234} for i in range(1, 11)]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    rows = "".join(_listing_row(i, group=f"Studio{i}") for i in range(1, 11)) + _listing_row(11)
    replies["/torrents"] = httpx.Response(200, text=f"<table>{rows}</table>")
    monkeypatch.setitem(trackerstatus.tracker_class_map, "ANIMEZ", Mock(return_value=native_tracker, supported_categories=("TV",)))
    monkeypatch.setattr(UploadHelper, "prompt_yes_no", AsyncMock(side_effect=AssertionError("An exact match cannot be overridden")))
    config = {"DEFAULT": {}, **native_tracker.config}
    assert await trackerstatus.TrackerStatusManager(config).process_all_trackers(native_job) == 0
    assert native_job.tracker_status["ANIMEZ"]["dupe"]
    initial = native_job.initial_dupes["ANIMEZ"]
    assert len(initial) == 11 and initial[0]["size"] == 1234
    assert initial[-1]["size"] == "12.34 GB"
    conflicts = await DupeChecker(config).filter_dupes(initial, native_job, "ANIMEZ")
    assert [entry["id"] for entry in conflicts if not entry["needs_review"]] == [11]
    assert not await native_tracker.upload(native_job)
    assert "matching complete release" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert not native_job.tracker_status["ANIMEZ"].get("torrent_id")
    assert all(r.method == "GET" for r in requests)
    assert [r.url.params["anime_id"] for r in requests if r.url.path == "/torrents"] == ["42", "42"]


@pytest.mark.asyncio
async def test_animez_follows_catalog_pages_and_rejects_incomplete_results():
    pages = []

    def handler(request):
        assert request.method == "GET" and request.url.path == "/torrents" and request.url.params["anime_id"] == "42"
        pages.append(request.url.params["page"])
        if pages[-1] == "1":
            return httpx.Response(200, text=f'<table>{_listing_row(1)}</table><a rel="next" href="?anime_id=42&page=2">Next</a>')
        return httpx.Response(200, text=f"<table>{_listing_row(1)}{_listing_row(2)}</table>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        client = AnimeZ(session)
        assert [row["id"] for row in await client.torrent_listing(42, 2)] == [1, 2]
        assert pages == ["1", "2"]
        with pytest.raises(AnimeZUploadError, match="Found 2 of 3"):
            await client.torrent_listing(42, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("html", ["<form>login</form>", _listing_row(1, anime_id=99), _listing_row(1).replace("animez.to/", "animez.to.invalid/")])
async def test_unverifiable_listing_stops_before_draft(native_job, native_tracker, native_catalog, animez_transport, html):
    _, requests, replies, _ = animez_transport
    native_catalog["animes"][0]["torrents_count"] = 1
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/torrents"] = httpx.Response(200, text=f"<table>{html}</table>")
    assert not await native_tracker.upload(native_job)
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_unattended_disjoint_inferred_pack(job, native_job, native_tracker, native_catalog, animez_transport):
    native_job.tv_pack, native_job.episode, native_job.unattended = True, "", True
    pack(job, 14, 26)
    native_catalog["torrents"] = [{"id": 7, "anime_id": 42, "name": "Example - 01-13", "episode_start": 1, "episode_end": 13, "collection_type": "Batch"}]
    animez_transport[2]["/search"] = httpx.Response(200, json=native_catalog)
    rows = await native_tracker.search_existing(native_job)
    assert rows and not await DupeChecker({"DEFAULT": {}}).filter_dupes(rows, native_job, "ANIMEZ")


@pytest.mark.asyncio
async def test_confirmed_unattended_duplicate_recheck(native_job, native_tracker, native_catalog, animez_transport):
    native_job.unattended = native_job.unattended_confirm = True
    native_job.episode = "E03"
    animez_transport[2]["/search"] = httpx.Response(200, json=native_catalog)
    native_job.initial_dupes["ANIMEZ"] = await native_tracker.search_existing(native_job)
    async with native_tracker._session(httpx.Cookies().jar) as session:
        assert (await native_tracker._selection(AnimeZ(session), native_job))["anime_id"] == 42


@pytest.mark.asyncio
async def test_animez_new_conflict_after_interactive_review_blocks_draft(native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_job.episode = "E03"
    native_catalog["animes"][0]["torrents_count"] = 0
    native_catalog["torrents"] = []
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.initial_dupes["ANIMEZ"] = await native_tracker.search_existing(native_job)
    native_catalog["animes"][0]["torrents_count"] = 1
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/torrents"] = httpx.Response(200, text=f"<table>{_listing_row(7, group='Another')}</table>")
    assert not await native_tracker.upload(native_job)
    assert "duplicate coverage changed" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("difference", ["group", "resolution", "source", "partial", "contradiction"])
async def test_different_or_uncertain_pack_needs_review(job, native_job, native_tracker, native_catalog, animez_transport, difference):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode, native_job.season = True, "", "S02"
    native_job.type, native_job.source = "ENCODE", "BluRay"
    pack(job, 1, 6 if difference == "partial" else 13)
    native_catalog["animes"][0].update(status="finished", episode_count=13, torrents_count=1)
    native_catalog["torrents"] = [{"id": 7, "anime_id": 42, "name": "Example (2026) [Group]", "resolution": "720p"}] if difference == "contradiction" else []
    replies["/search"] = httpx.Response(200, json=native_catalog)
    row = _listing_row(
        7,
        group="Another" if difference == "group" else "Group",
        resolution="720p" if difference == "resolution" else "1080p",
        rip="WEB-DL" if difference == "source" else "BDRip",
    )
    replies["/torrents"] = httpx.Response(200, text=f"<table>{row}</table>")
    results = await native_tracker.search_existing(native_job)
    (entry,) = await DupeChecker({"DEFAULT": {}}).filter_dupes(results, native_job, "ANIMEZ")
    assert entry["needs_review"]
    if difference == "contradiction":
        assert entry["res"] is None


@pytest.mark.asyncio
async def test_merge_animez_searches_by_id(native_job, native_tracker, native_catalog, monkeypatch):
    native_catalog["animes"][0]["title_romaji"] = "Preferred"
    other = {"id": 100, "anime_id": 42, "name": "Example - 03", "resolution": {"name": "1080p"}, "release_group": {"name": "Group"}}
    search = AsyncMock(side_effect=[native_catalog, {"animes": [], "torrents": [other, {**other, "id": 101, "collection_type": "Single"}]}])
    monkeypatch.setattr(AnimeZ, "search", search)
    results = await native_tracker.search_existing(native_job)
    assert [row["id"] for row in results] == [100, 101]
    assert (results[0]["size"], results[0]["res"], results[0]["group"]) == (512, "1080p", "Group")
    assert results[1]["collection"] == "Single"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, tag, group, release_name",
    [
        ("Example - 02-03 [1920 \u00d7 1080p] [Group]", "Group", "Group", None),
        ("Example - 02-03 [Group] [1920 \u00d7 1080p]", "Group", "Group", None),
        ("Example - 02-03 [1920 \u00d7 1080p] [Unknown Team] [Group]", "Group", None, None),
        ("Example - 02-03 [1920 \u00d7 1080p] [Dual Audio]", "Group", None, None),
        ("[Team-2] Example - 02-03 [Other] [1920 \u00d7 1080p]", "Team-2", None, None),
        ("[Team-2] Example - 02-03 [1920 \u00d7 1080p]", "Team-2", "Team-2", None),
        ("Example - 02-03 [Other] [1920 \u00d7 1080p]", "Team-2", None, "[Team-2] Example - 02-03 [Other] [1920 \u00d7 1080p]"),
    ],
)
async def test_prior_ona_group_ownership_stops_unattended_single(native_job, native_tracker, native_catalog, animez_transport, name, tag, group, release_name):
    _, requests, replies, _ = animez_transport
    native_job.season, native_job.episode, native_job.unattended = "S01", "E04", True
    native_job.tag = f"-{tag}"
    native_job.name = f"Example S01E04 1080p WEB-DL-{tag}"
    native_catalog["animes"][0].update(format="ONA")
    native_catalog["torrents"] = [{"id": 101, "anime_id": 42, "name": name, "release_name": release_name, "collection_type": "Batch"}]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    (entry,) = await native_tracker.search_existing(native_job)
    assert (entry["group"], entry["res"]) == (group, "1080p")
    assert not entry.get("coverage_uncertain")
    assert not await native_tracker.upload(native_job)
    assert "duplicate coverage" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.parametrize(
    "metadata",
    [
        "1920 \u00d7 1080p",
        "1080i",
        "BD 1080p FLAC 2ch",
        "BD 1080p 10 bit",
        "HEVC",
        "HDR10+",
        "RAW",
        "Dual Audio",
        "Multi Audio",
        "English Dubbed",
        "Multi-Sub",
        "Eng Sub",
        "English Subtitles",
        "Multi-Subs",
        "Softsub",
        "UHD",
        "Sub",
        "Dub",
        "v2",
        "Uncensored",
        "Repack",
        "Proper",
        "BD",
        "REMUX",
        "2023",
        "2023-24",
        "A1B2C3D4",
        "12345678",
        "S01",
        "S01E04",
        "Season 01",
        "2nd Season",
        "04",
        "0004",
        "\u7b2c04\u8a71",
        "Ep02",
        "02-03",
        "Episodes_02-03",
        "Complete",
        "Batch",
        "BD | HEVC + Dual Audio",
        "---",
    ],
)
def test_only_distinct_release_tags_identify_the_group(metadata):
    from src.slot_rules.trackers.animez import evidence

    assert evidence({"name": f"Example [{metadata}]"})["group"] is None
    for tags in (f"[{metadata}] [Reel4Z]", f"[Reel4Z] [{metadata}]"):
        assert evidence({"name": f"Example {tags}"})["group"] == "Reel4Z"


@pytest.mark.parametrize("group", ["Team-2", "Reel4Z", "Group2", "Team-42", "Team-2-Raws"])
def test_digits_in_release_group_names_do_not_imply_coverage(group):
    from src.slot_rules.trackers.animez import evidence

    name = f"[{group}] Example - 02-03 [1920 \u00d7 1080p]"
    entry = evidence({"name": name})
    assert entry["group"] == group
    assert (entry["episode_start"], entry["episode_end"]) == (2, 3)
    assert not entry.get("coverage_uncertain")
    assert evidence({"name": f"{name} [Other]"})["group"] is None
    assert evidence({"name": f"[Other] {name}"})["group"] is None
    padded = evidence({"name": f"[ {group} ] Example - 02-03"})
    assert padded["group"] == group and not padded.get("coverage_uncertain")


def test_explicit_group_wins_and_ambiguous_tags_are_not_guessed():
    from src.animez_labels import release_group
    from src.slot_rules.trackers.animez import evidence

    name = "Example [Group] [Other]"
    assert release_group(name) is None
    assert release_group("Example [Group] [group] [1080p]") == "Group"
    assert evidence({"name": name})["group"] is None
    assert evidence({"name": "Example [Group] [group]"})["group"] == "Group"
    assert evidence({"name": name, "release_group": {"name": "Explicit"}})["group"] == "Explicit"
    assert evidence({"name": name, "group": "Explicit"})["group"] == "Explicit"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "left, right, expected",
    [
        ("[Other]", "[Team-2]", None),
        ("[Other]", "[Team-2] [Other]", None),
        ("[Team-2]", "[TEAM-2] [1080p]", "team-2"),
        ("[1920 \u00d7 1080p]", "[Team-2]", "team-2"),
    ],
)
def test_group_inference_considers_both_release_labels(reverse, left, right, expected):
    from src.slot_rules.trackers.animez import evidence

    first, second = (right, left) if reverse else (left, right)
    row = {"name": f"Example - 02-03 {first}", "release_name": f"Example - 02-03 {second}"}
    entry = evidence(row)
    assert (entry["group"].casefold() if entry["group"] else None) == expected
    assert bool(entry.get("group_uncertain")) == (expected is None)
    assert evidence(dict(entry)) == entry
    for key in ("group", "release_group"):
        explicit = evidence({**row, key: {"name": "Explicit"}})
        assert explicit["group"] == "Explicit" and not explicit.get("group_uncertain")


def test_new_release_label_can_contradict_previous_inference():
    from src.slot_rules.trackers.animez import evidence

    entry = evidence({"name": "Example - 02-03 [Other]"})
    updated = evidence({**entry, "release_name": "[Team-2] Example - 02-03"})
    assert updated["group"] is None and updated["group_uncertain"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "left, right, expected",
    [
        ({"name": "[Team-2] Example - 02-03"}, {"name": "Example - 02-03 [Other]"}, None),
        ({"release_name": "[Team-2] Example - 02-03 [Other]"}, {"name": "Example - 02-03 [Other]"}, None),
        ({"release_group": {"name": "Team-2"}}, {"group": "Other"}, None),
        ({"release_group": {"name": "Other"}}, {"name": "[Team-2] Example - 02-03"}, "Other"),
        ({"release_group": "Other"}, {"group": {"label": "Other"}}, "Other"),
    ],
)
async def test_search_order_cannot_change_group_ownership(native_job, native_tracker, native_catalog, monkeypatch, reverse, left, right, expected):
    from src.slot_rules.trackers.animez import conflicts, evidence

    native_job.season, native_job.episode, native_job.tag = "S01", "E04", "-Team-2"
    native_catalog["animes"][0].update(format="ONA", title_romaji="Preferred")
    base = {"id": 100, "anime_id": 42, "name": "Example - 02-03", "resolution": "1080p", "collection_type": "Batch"}
    first, second = (right, left) if reverse else (left, right)
    native_catalog["torrents"] = [{**base, **first}]
    # The repeated first row must not restore ownership after a conflict.
    preferred = {"torrents": [{**base, **second}, {**base, **first}]}
    monkeypatch.setattr(AnimeZ, "search", AsyncMock(side_effect=[native_catalog, preferred]))
    (entry,) = await native_tracker.search_existing(native_job)
    for row in (entry, evidence(dict(entry))):
        assert row["group"] == expected
        assert bool(row.get("group_uncertain")) == (expected is None)
        assert not row.get("coverage_uncertain")
        if expected is None:
            assert conflicts([row], native_job)[0]["needs_review"]
        else:
            assert not conflicts([row], native_job)


@pytest.mark.asyncio
@pytest.mark.parametrize("wider_first", [True, False])
async def test_matching_torrent_ids_keep_widest_coverage(native_job, native_tracker, native_catalog, monkeypatch, wider_first):
    from src.slot_rules.trackers.animez import evidence

    native_catalog["animes"][0]["title_romaji"] = "Preferred"
    narrow = {"id": 100, "anime_id": 42, "name": "Example - 02-03", "episode_start": 2, "episode_end": 3}
    wider = {**narrow, "name": "Example - Ep01-04 [Group]"}
    first, second = (wider, narrow) if wider_first else (narrow, wider)
    native_catalog["torrents"] = [first]
    monkeypatch.setattr(AnimeZ, "search", AsyncMock(side_effect=[native_catalog, {"animes": [], "torrents": [second]}]))
    (entry,) = await native_tracker.search_existing(native_job)
    for row in (entry, evidence(dict(entry))):
        assert (row["episode_start"], row["episode_end"]) == (1, 4)
        assert row["coverage_uncertain"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"id": 17}, {"external_ids": {"mal": 123, "anidb": 92}}, {"title_anidb": "Renamed"}, {"episode_count": 24}])
async def test_exact_catalog_selection_and_changed_single_record(native_job, native_tracker, native_catalog, animez_transport, change):
    _, requests, replies, _ = animez_transport
    selected = {**native_catalog["animes"][0], "id": 2}
    native_catalog["animes"] = [selected, {**selected, "id": 90}]
    native_job.answers["animez.entry"] = "2"
    replies["/search"] = httpx.Response(200, json=native_catalog)
    preview = await native_tracker.get_payload_preview(native_job)
    assert str(preview.find("anime_id").value) == "2"
    native_catalog["animes"] = [{**selected, **change}]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    assert not await native_tracker.upload(native_job.copy())
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_exact_catalog_id_in_draft_and_title_scope(native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    selected = {**native_catalog["animes"][0], "id": 2}
    native_catalog["animes"] = [selected, {**selected, "id": 90}]
    native_job.answers["animez.entry"] = "2"
    native_job.manual_answers.update({"animez.title": "Old title", "animez.title.123.90.0": "Other record"})
    replies["/search"] = httpx.Response(200, json=native_catalog)
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name.startswith("Example - ")
    assert await native_tracker.upload(native_job.copy())
    assert b'name="anime_id"\r\n\r\n2' in next(r for r in requests if r.url.path == "/torrents").content


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["id", "coverage", "title"])
async def test_preview_cannot_silently_switch_single_record(native_job, native_tracker, native_catalog, animez_transport, changed):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    await native_tracker.get_payload_preview(native_job)
    if changed == "id":
        native_catalog["animes"][0]["id"] = 17
        replies["/search"] = httpx.Response(200, json=native_catalog)
    elif changed == "coverage":
        native_job.episode = "E04"
    else:
        native_job.answers["animez.title"] = "Changed"
    assert not await native_tracker.upload(native_job)
    assert "confirm" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False])
async def test_capture_counts_only_valid_distinct_pixels(job, native_job, native_tracker, monkeypatch, missing):
    state = job.parent.parent
    directory = job / "screenshots"
    native_job.image_list = [{"img_url": "https://invalid.test/image"}] * 12
    native_job.tv_pack = True
    native_job.episode = "E01-E02"
    pack(job, 1, 2)
    video = state / "video.mkv"
    video.write_bytes(b"video")
    native_job.video = str(video)
    if missing:
        directory.rename(job / "unused")
    else:
        paths = screenshot_manifest.files(state, job.name, "main")
        paths[1].write_bytes(paths[0].read_bytes())
        paths[2].write_bytes(b"invalid")
        image = directory / "episode.png"
        Image.new("RGB", (32, 16), (42, 2, 3)).save(image)
        screenshot_manifest.register(state, job.name, [image], "FILE_1")
    capture = AsyncMock()
    monkeypatch.setattr("src.takescreens.screenshots", capture)
    with pytest.raises(ValueError, match="six distinct"):
        await native_tracker._review(job, native_job, {**UPLOAD_SELECTION, "episodes": "01-02"})
    assert directory.is_dir()
    assert capture.await_args.args[5] == (6 if missing else 1)


@pytest.mark.asyncio
async def test_animez_refuses_misrepresented_complete_pack(job, native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    pack(job, 1, 2)
    native_job.tv_pack, native_job.episode = True, "E01-E12"
    native_catalog["animes"][0].update(status="finished", episode_count=12)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    preview = await native_tracker.get_payload_preview(native_job)
    assert "2 regular videos" in preview.find("name").note
    assert not await native_tracker.upload(native_job)
    assert all(request.method == "GET" for request in requests)
    native_job.episode = "E02-E03"
    assert not await native_tracker.upload(native_job)
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_manual_checks_visible_and_block_unattended(job, native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_job.unattended = True
    native_job.tv_pack, native_job.episode = True, "E01-E02"
    native_job.answers["animez.specials"] = "yes"
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    pack(job, 1, 2, "SP01.mp4")
    (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nFormat : AVC\nBit depth : 8 bits\nAudio\nFormat : TrueHD\n")
    preview = await native_tracker.get_payload_preview(native_job)
    checks = str(preview.find("manual_checks").value)
    assert all(word in checks for word in ("AC-3", "the special shares", "mixed containers"))
    assert not await native_tracker.upload(native_job)
    assert all(request.method == "GET" for request in requests)


@pytest.mark.parametrize("value", [None, [], ["English"]])
def test_animez_subtitle_copy(native_job, value):
    native_job.subtitle_languages = value
    assert native_job.copy().subtitle_languages == value


@pytest.mark.asyncio
async def test_editor_aliases_overrides_and_attachment_ids(native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_job.audio_languages = ["English"]
    native_job.answers.update({"animez.resolution": "7", "animez.languages": "8"})
    native_job.manual_answers["animez.subtitles"] = ["12", "13"]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/upload"] = httpx.Response(
        200,
        text="""<form action="/torrents"><input type="file" name="torrent"><input name="_token" value="token">
        <select name="format"><option value="t">TV</option></select><select name="languages[]"></select></form>""",
    )
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text="""<form method="post" action="/torrents/73"><input name="_token" value="edit">
      <select name="format"><option value="t">TV</option></select>
      <select name="resolution"><option value="6">1080p</option><option value="7">720p</option></select>
      <select name="rip_type"><option value="4">WEB-DL</option></select>
      <select name="collection_type"><option value="3">Single</option></select>
      <select name="audio_language_ids[]"><option value="8">English</option><option value="9">Japanese</option></select>
      <select name="subtitle_language_ids[]"></select><input name="screenshot_ids[]"></form>""",
    )
    assert await native_tracker.upload(native_job)
    fields = parse_qs(requests[-2].content.decode())
    assert fields["resolution"] == ["7"] and fields["audio_language_ids[]"] == ["8"]
    assert fields["subtitle_language_ids[]"] == ["12", "13"]
    assert fields["screenshot_ids[]"] == native_job.tracker_status["ANIMEZ"]["screenshot_ids"]
    assert len(set(fields["screenshot_ids[]"])) == 6
    assert "languages[]" not in fields


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["enm", "English"])
async def test_animez_honorific_subtitles_use_one_english_id(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, language):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.subtitle_languages = ["English", language, "Japanese"]
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nVideo\nFormat : AVC\nBit depth : 8 bits\nAudio\nFormat : AAC\n"
        f"Text #1\nLanguage : English\nText #2\nLanguage : {language}\nTitle : English (Honorifics)\nText #3\nLanguage : Japanese\n"
    )
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text=f'<form method="post" action="/torrents/73"><input name="_token" value="test">{EDITOR_FIELDS}'
        '<select name="subtitles[]"><option value="147">English</option><option value="9">Japanese</option></select></form>',
    )
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", Mock(side_effect=AssertionError("Do not ask for subtitle IDs")))
    assert await native_tracker.upload(native_job)
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    assert parse_qs(publish.content.decode())["subtitles[]"] == ["147", "9"]


@pytest.mark.asyncio
async def test_animez_subtitle_variants_from_media_use_editor_options(native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.subtitle_languages = ["English", "Spanish", "Portuguese", "Chinese"]
    native_job.mediainfo = {"media": {"track": [{"@type": "Text", "Language": tag} for tag in ("en-US", "en-US", "es-419", "es-ES", "pt-BR", "zh-Hans", "zh-Hant")]}}
    replies["/upload"] = httpx.Response(
        200,
        text=f'<form action="/torrents"><input name="_token" value="test"><input name="torrent" type="file">{EDITOR_FIELDS}'
        '<select name="subtitles[]"><option value="47">Spanish</option></select></form>',
    )
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text=f'<form method="post" action="/torrents/73"><input name="_token" value="test">{EDITOR_FIELDS}'
        '<input type="hidden" name="subtitles[]"><select name="subtitle_language_ids[]"><option value="12" label="English"></option><option value="15">Spanish</option>'
        '<option value="17">Portuguese</option><option value="20">Brazilian Portuguese</option>'
        '<option value="25">Chinese (Simplified)</option><option value="26">Chinese (Traditional)</option></select></form>',
    )
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", Mock(side_effect=AssertionError("Do not ask for subtitle IDs")))
    preview = await native_tracker.get_payload_preview(native_job)
    assert "Brazil" in str(preview.find("subtitles").value)
    assert await native_tracker.upload(native_job)
    publish = next(req for req in requests if req.url.path == "/torrents/73")
    sent = parse_qs(publish.content.decode())
    assert sent["subtitle_language_ids[]"] == ["12", "15", "20", "25", "26"]
    assert "subtitles[]" not in sent


@pytest.mark.asyncio
async def test_animez_detect_subtitles_without_prepared_list(job, native_job, monkeypatch):
    from src.trackers.AVISTAZ.animez import AnimeZUploadForm, _language_ids

    native_job.subtitle_languages = None
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nVideo\nFormat : AVC\nBit depth : 8 bits\nAudio\nFormat : AAC\n"
        "Text #1\nLanguage : enm\nTitle : English [Honorifics]\nText #2\nLanguage : Portuguese (BR)\nText #3\nLanguage : Spanish (Latin America)\n"
    )
    form = AnimeZUploadForm("token", {"subtitles": {"12": "English", "14": "Portuguese", "16": "Brazilian Portuguese", "18": "Spanish"}})
    monkeypatch.setattr("src.trackers.AVISTAZ.animez.ask", AsyncMock(side_effect=AssertionError("Do not ask for IDs")))
    assert await _language_ids(native_job, form, subtitle=True) == ((12, 16, 18), False)
    review = prepare(job, **RECORD, meta=native_job)
    assert "[RAW]" not in review["name"]
    assert not review["unresolved"]
    form.options["subtitles"]["55"] = "English"
    with pytest.raises(AnimeZUploadError, match="English"):
        await _language_ids(native_job, form, subtitle=True)


@pytest.mark.asyncio
async def test_animez_subtitle_overrides_and_unknowns_never_prompt(native_job, monkeypatch):
    from src.trackers.AVISTAZ.animez import AnimeZUploadForm, _language_ids

    form = AnimeZUploadForm("token", {"subtitles": {"12": "English", "21": "French"}})
    monkeypatch.setattr("src.trackers.AVISTAZ.animez.ask", AsyncMock(side_effect=AssertionError("Do not ask for IDs")))
    native_job.subtitle_languages = []
    assert await _language_ids(native_job, form, subtitle=True) == ((), False)
    native_job.subtitle_languages = None
    with pytest.raises(AnimeZUploadError, match="did not identify"):
        await _language_ids(native_job, form, subtitle=True)
    native_job.hardcoded_subs, native_job.hardcoded_subs_language = True, "en"
    assert await _language_ids(native_job, form, subtitle=True) == ((12,), False)
    native_job.answers["animez.subtitles"] = "21,12,21"
    assert await _language_ids(native_job, form, subtitle=True) == ((21, 12), False)
    native_job.answers["animez.subtitles"] = "999"
    with pytest.raises(AnimeZUploadError, match="valid subtitle languages"):
        await _language_ids(native_job, form, subtitle=True)


def test_changed_dimensions_require_new_screenshots(job, native_job):
    previous = prepare(job, **RECORD, meta=native_job)
    native_job.video_width, native_job.video_height = 64, 32
    with pytest.raises(ValueError, match="six distinct full-size screenshots"):
        prepare(job, **RECORD, meta=native_job, previous=previous)


def test_announce_userinfo_stops_at_query_and_fragment():
    assert redact_announces("https://tracker.example?key=account@marker/announce") == "https://tracker.example?key=[REDACTED]"
    assert redact_announces("https://tracker.example#tag@marker/announce") == "https://tracker.example#tag@marker/announce"
    assert redact_announces("https://account@tracker.example/announce") == "https://tracker.example/[REDACTED]"


def test_special_title_keeps_supplemental_folder(job):
    update(job, title="Special A", season="S01", episode="", tv_pack=True)
    info = {key: value for key, value in INFO.items() if key != b"length"}
    paths = [[b"Special.A.S01E01.mkv"], [b"Special.A.S01E02.mkv"], [b"Specials", b"Special.A.03.mkv"]]
    info[b"files"] = [{b"path": path, b"length": 6} for path in paths]
    write(job / "BASE.torrent", info)
    with pytest.raises(ValueError, match="declared specials"):
        prepare(job, episodes="01-02", **RECORD)


@pytest.mark.parametrize("value", ["___", "opaque___", "opaque*~", "opaque')", "opaque."])
def test_query_redacts_unwrapped_suffix(value):
    assert redact_announces(f"?token={value}") == "?token=[REDACTED]"
    assert redact_announces(f"(/details?token={value})") == "(/details?token=[REDACTED])"
    assert redact_announces(f"**/details?token={value}**") == "**/details?token=[REDACTED]**"


@pytest.mark.parametrize("delimiter", list('[]"<>`|'))
def test_query_redacts_embedded_delimiters(delimiter):
    url = "https://tracker.example/details?token="
    assert redact_announces(f"{url}ab{delimiter}cd&visible=1") == f"{url}[REDACTED]&visible=1"


@pytest.mark.parametrize("wrapper", ["('{}')", "({})", "<{}>", "`{}`", "|{}|active|", '<a href="{}">Tracker</a>', "[red]{}[/red]"])
def test_query_preserves_wrappers(wrapper):
    url = "https://tracker.example/details?token="
    assert redact_announces(wrapper.format(url + "abc")) == wrapper.format(url + "[REDACTED]")


@pytest.mark.parametrize("scheme", ["ws", "wss"])
def test_websocket_announce_redaction(scheme):
    origin = f"{scheme}://tracker.example"
    assert redact_announces(f"{origin}/syntheticPrivateMarker/announce") == f"{origin}/[REDACTED]"


def test_query_preserves_adjacent_json_fields():
    message = r'{"url":"https://tracker.example/details?token=ab\"cd","name":"keep","other":"/details?key=xyz"}'
    assert redact_announces(message) == '{"url":"https://tracker.example/details?token=[REDACTED]","name":"keep","other":"/details?key=[REDACTED]"}'


def test_query_many_parameters_and_multiple_spans():
    query = "&".join(["token=x"] * 2000)
    expected = "&".join(["token=[REDACTED]"] * 2000)
    assert redact_announces(f"('/details?{query}') ?key=x)") == f"('/details?{expected}') ?key=[REDACTED]"


def test_encoded_announce_and_apostrophes():
    origin = "https://tracker.example"
    for endpoint in ("announce%2ephp", "%61nnounce.%70hp", "announce"):
        assert redact_announces(f"{origin}/marker/{endpoint}") == origin + "/[REDACTED]"
    assert redact_announces("https://" + "user:it's@tracker.example/marker/announce") == origin + "/[REDACTED]"
    for value in ("'marker", "private'marker"):
        assert redact_announces(f"'{origin}/details?token={value}'") == f"'{origin}/details?token=[REDACTED]'"


@pytest.mark.parametrize("title,label,kind", [("Special A", "Special.A.S01E01", "TV"), ("Example", "Example.S00E01", "SPECIAL"), ("Example", "Example.SP01", "OVA")])
def test_primary_episode_markers(job, title, label, kind):
    update(job, season="S01", episode="E01", title=title)
    write(job / "BASE.torrent", {**INFO, b"name": f"{label}.mkv".encode()})
    review = prepare(job, **{**RECORD, "title": title, "format_name": kind})
    assert review["files"]["episodes"] == [f"{label}.mkv"]


@pytest.mark.parametrize("label", ["S01E01-E02", "S01E01E02"])
def test_single_episode_rejects_compound_label(job, label):
    update(job, season="S01", episode="E01")
    write(job / "BASE.torrent", {**INFO, b"name": f"Example.{label}.mkv".encode()})
    with pytest.raises(ValueError, match="multi-episode"):
        prepare(job, **RECORD)


@pytest.mark.parametrize("suffix", ["-1080p", ".1080p", "-10bit", "-10-bit"])
def test_single_episode_media_suffix(job, suffix):
    update(job, season="S01", episode="E01")
    name = f"Example.S01E01{suffix}.mkv"
    write(job / "BASE.torrent", {**INFO, b"name": name.encode()})
    assert prepare(job, **RECORD)["files"]["episodes"] == [name]


@pytest.mark.parametrize("label", ["S02E03", "Season.02.E03"])
def test_single_episode_rejects_conflicting_season(job, label):
    update(job, season="S01", episode="E03")
    write(job / "BASE.torrent", {**INFO, b"name": f"Example.{label}.mkv".encode()})
    with pytest.raises(ValueError, match="claimed season"):
        prepare(job, **RECORD)


def test_title_change_rechecks_classification(job, native_job):
    write(job / "BASE.torrent", {**INFO, b"name": b"Special.A.S01E01.mkv"})
    native_job.title, native_job.season, native_job.episode = "Special A", "S01", "E01"
    previous = prepare(job, **RECORD, meta=native_job)
    native_job.title = "Canonical Alias"
    with pytest.raises(ValueError, match="declared specials"):
        prepare(job, **RECORD, meta=native_job, previous=previous)


def test_animez_subtitle_change_invalidates_review(job, native_job):
    native_job.subtitle_languages = []
    track = {"@type": "Text", "Language": "fr-FR"}
    native_job.mediainfo = {"media": {"track": [track]}}
    previous = prepare(job, **RECORD, meta=native_job)
    assert "[RAW]" in previous["name"]
    track["Language"] = "en-US"
    updated = prepare(job, **RECORD, meta=native_job, previous=previous)
    assert "[RAW]" not in updated["name"]
    assert updated["subtitles"] == ["English (United States)"]


@pytest.mark.asyncio
async def test_animez_language_variants_and_deferred_audio(native_job):
    from src.trackers.AVISTAZ.animez import AnimeZUploadForm, _language_ids, _select_wire

    native_job.unattended = True
    native_job.audio_languages = ["Portuguese"]
    form = AnimeZUploadForm("token", {"audio_language_ids": {"7": "Portuguese (Brazil)", "8": "Portuguese (Portugal)"}})
    with pytest.raises(AnimeZUploadError, match="confirmed"):
        await _language_ids(native_job, form, subtitle=False)
    native_job.answers["animez.languages"] = "50"
    with pytest.raises(AnimeZUploadError, match="valid"):
        await _language_ids(native_job, form, subtitle=False)
    native_job.answers["animez.languages"] = "7"
    assert await _language_ids(native_job, form, subtitle=False) == ((7,), False)
    native_job.answers.clear()
    native_job.manual_answers.clear()
    assert await _language_ids(native_job, AnimeZUploadForm("token", {}), subtitle=False, defer_if_missing_options=True) == ((), True)
    with pytest.raises(AnimeZUploadError, match="resolution"):
        await _select_wire(native_job, "animez.resolution", "resolution", "1080p", {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "editor",
    [
        "<form action='/login'></form>",
        "<form action='/torrents/74'><input name='_token' value='test'></form>",
        "<form action='/torrents/73'><select name='resolution'></select></form>",
        "<form action='/torrents/73'><input name='_token' value='test'></form>",
    ],
)
async def test_reject_unauthenticated_or_changed_editor(native_job, native_tracker, native_catalog, animez_transport, editor):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/torrents/73/edit"] = httpx.Response(200, text=editor)
    assert not await native_tracker.upload(native_job)
    assert requests[-1].url.path.endswith("/edit")
    assert native_job.tracker_status["ANIMEZ"]["workflow_state"] == "draft_created"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("/upload", None),
        ("/torrents", "draft_uncertain"),
        ("/torrents/73/screenshots", "draft_created"),
        ("/torrents/73", "publish_uncertain"),
        ("/torrents/73/download", "published_pending_download"),
        ("", "finalized_verified"),
    ],
)
async def test_animez_workflow_and_webui_retry(job, native_job, native_tracker, native_catalog, animez_transport, route, expected):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    if route:
        replies[route] = httpx.ReadTimeout("fixture")
    assert await native_tracker.upload(native_job) is (not route)
    status = native_job.tracker_status["ANIMEZ"]
    assert status.get("workflow_state") == expected
    marker = job / "animez-workflow.json"
    if expected:
        assert json.loads(marker.read_text())["workflow_state"] == expected
    else:
        assert not marker.exists()
    process = {}
    tracker_retry.record_gui_event(process, {"kind": "tracker", "tracker": "ANIMEZ", "status": "failed", **status})
    tracker_retry.record_gui_event(process, {"kind": "tracker", "tracker": "ANIMEZ", "status": "failed"})
    assert tracker_retry.failed_trackers(process, 1) == ({"ANIMEZ"} if expected is None else set())
    if expected == "draft_uncertain":
        assert not await native_tracker.upload(native_job)
        assert sum(request.url.path == "/torrents" for request in requests) == 1
        assert not status.get("torrent_id")


@pytest.mark.parametrize(("key", "value"), [(b"entropy", None), (b"entropy", b""), (b"entropy", b" "), (b"entropy", 0), (b"entropy", []), (b"source", b"bogus")])
def test_offline_verify_requires_valid_site_metadata(tmp_path, key, value):
    final = dict(FINAL)
    if value is None:
        final.pop(key)
    else:
        final[key] = value
    with pytest.raises(ValueError):
        verify(write(tmp_path / "base", INFO), write(tmp_path / "final", final))


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://animez.to/", "https://tracker.animez.to/announce", "https://animez.to/other/announce"])
async def test_download_requires_personal_matching_announce(job, animez_transport, url):
    transport, _, replies, _ = animez_transport
    replies["/torrents/73/download"] = httpx.Response(200, content=write(job / "download", FINAL, announce=url.encode()).read_bytes())
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(AnimeZUploadError, match="saved and verified"):
            await AnimeZ(client).upload(job, UPLOAD_SELECTION, UPLOAD_FIELDS, announce=TEST_ANNOUNCE)


@pytest.mark.asyncio
async def test_credentials_failure_survives_tracker_status(native_job, native_tracker, monkeypatch):
    import upload

    config = {"DEFAULT": {}, **native_tracker.config}
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setitem(trackerstatus.tracker_class_map, "ANIMEZ", Mock(return_value=native_tracker, supported_categories=("TV", "MOVIE")))
    monkeypatch.setattr(native_tracker, "validate_credentials", AsyncMock(return_value=False))
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(native_tracker, "search_existing", search)
    native_job.trackers = ["ANIMEZ"]
    native_job.unattended = True
    await upload.validate_tracker_logins(native_job, native_job.trackers)
    assert not await trackerstatus.TrackerStatusManager(config).process_all_trackers(native_job)
    assert native_job.tracker_status["ANIMEZ"]["skip_reason"] == "credentials"
    search.assert_not_awaited()


@pytest.mark.asyncio
async def test_credential_canaries_never_reach_logs_or_archives(tmp_path, monkeypatch, caplog):
    import data.config as settings

    canary = "CANARY_dotted.perso-nal"
    job_dir = tmp_path / "release"
    job_dir.mkdir()
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\nbad-line-" + canary + "\n")
    log = job_dir / "upload_1.log"
    monkeypatch.setattr(settings, "config", {"DEFAULT": {"write_log": True}})
    monkeypatch.setattr("src.cookie_auth.find_cookie_file", lambda *_args: str(cookies))
    monkeypatch.setattr(qbittorrent, "_cached_tracker_url_patterns", {"animez": ["animez.to"]})
    caplog.set_level(logging.DEBUG, logger=logger.name)
    token = current_release_log_path.set(str(log))
    try:
        assert await CookieValidator({}).load_session_cookies(Meta(), "ANIMEZ") is None
        for path in [f"announce/{canary}/extra?test={canary}", f"{canary}/announce", f"prefix/{canary}/announce.php?key={canary}"]:
            url = "https://tracker.animez.to/" + path
            await qbittorrent.match_tracker_url([url], Meta())
            assert canary not in Redaction.redact_private_info({"url": url})["url"]
            logger.info("Tracker %s", url)
    finally:
        current_release_log_path.reset(token)
    for output in (caplog.text, log.read_text(encoding="utf-8")):
        assert canary not in output and "Netscape" in output and "tracker.animez.to" in output
    log.write_text(canary)
    (job_dir / "release.txt").write_text("public")
    archive = tmp_path / "manual.tar"
    _write_archive(str(archive), job_dir, set())
    with tarfile.open(archive) as handle:
        assert not any(name.endswith(".log") for name in handle.getnames())
    _stage_share(tmp_path / "share", job_dir, set(), str(archive))
    assert not (tmp_path / "share" / log.name).exists()
    for key in ("cookie", "rsskey", "cookies", "rss_key"):
        assert _redact_config_value(["TRACKERS", "ANIMEZ", key], canary, "") == "<REDACTED>"


@pytest.mark.asyncio
async def test_review_reuses_unchanged_hashes_and_rechecks_changed_images(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    from src.trackers import animez

    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    thread = threading.get_ident()
    validator = animez._validate_screen
    hashes = []

    def validate(path, *args):
        assert threading.get_ident() != thread
        hashes.append(path)
        return validator(path, *args)

    monkeypatch.setattr(animez, "_validate_screen", validate)
    await native_tracker.get_payload_preview(native_job)
    assert len(hashes) == 6
    selected = await native_tracker._review(job, native_job.copy(), native_job.animez_review["selection"])
    assert selected["name"] == native_job.animez_review["name"]
    assert len(hashes) == 6
    hashes[1].write_bytes(hashes[0].read_bytes())
    assert not await native_tracker.upload(native_job.copy())
    assert len(hashes) > 6 and all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_eligibility_decline_stops_before_draft(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode = True, "E01-E02"
    native_job.answers["animez.specials"] = "yes"
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    pack(job, 1, 2, "SP01.mp4")
    confirm = Mock(return_value=False)
    monkeypatch.setattr("src.manual_input.cli_ui.ask_yes_no", confirm)
    assert not await native_tracker.upload(native_job)
    assert "mixed containers" in confirm.call_args.args[0]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "episode_count, expected_title",
    [(None, "Example - 00 (2026) [group]"), (2, "Example (2026) [group]"), (3, "Example (Season 02) - 01-02 (2026) [group]")],
)
async def test_cli_literal_tags_and_review_warnings(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, capsys, episode_count, expected_title):
    _, _, replies, _ = animez_transport
    if episode_count:
        pack(job, 1, 2)
        native_job.tv_pack, native_job.episode = True, "E01-E02"
        native_catalog["animes"][0].update(status="finished", episode_count=episode_count)
    if episode_count == 3:
        (job / "MEDIAINFO_CLEANPATH.txt").write_text("General\nVideo\nFormat : AVC\nBit depth : 8 bits\nAudio\nFormat : TrueHD\n")
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.tag = "-group"
    native_job.name = "Example [group]"
    native_job.trackers = ["ANIMEZ"]
    native_job.path = str(native_job.path)
    helper = UploadHelper({"DEFAULT": {}, **native_tracker.config})
    helper.tracker_class_map = {"ANIMEZ": lambda **_kwargs: native_tracker}
    monkeypatch.setattr(helper, "prompt_yes_no", AsyncMock(return_value=True))
    assert await helper.get_confirmation(native_job)
    output = " ".join(Text.from_ansi(capsys.readouterr().out).plain.split())
    assert f"ANIMEZ: {expected_title}" in output
    assert "Verify the AniDB main title" not in output
    assert "Review credits" not in output
    assert "Verify all episodes" not in output
    assert "exclusivity" not in output
    if episode_count == 3:
        assert "fewer episodes" in output
        assert "AC-3 compatibility" in output


@pytest.mark.asyncio
async def test_unrecoverable_preview_is_not_retried(native_job, monkeypatch):
    broken = SimpleNamespace(get_payload_preview=AsyncMock(side_effect=ValueError("bad catalog")), get_name=AsyncMock(return_value="Name"))
    native_job.trackers = ["ANIMEZ"]
    helper = UploadHelper({"DEFAULT": {}, "TRACKERS": {"ANIMEZ": {}}})
    helper.tracker_class_map = {"ANIMEZ": lambda **_kwargs: broken}
    monkeypatch.setattr(webui_events, "enabled", lambda: True)
    monkeypatch.setattr(helper, "_ask_confirmation", AsyncMock(return_value=(False, {})))
    monkeypatch.setattr(helper, "prompt_yes_no", AsyncMock(return_value=False))
    assert not await helper.get_confirmation(native_job)
    broken.get_payload_preview.assert_awaited_once()


@pytest.mark.asyncio
async def test_dispatcher_keeps_verified_publication_on_client_failure(native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    from src import trackerhandle

    _, _, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.trackers = ["ANIMEZ"]
    native_job.tracker_status = {"ANIMEZ": {"upload": True}}
    client = SimpleNamespace(add_to_client=AsyncMock(side_effect=OSError("offline")))
    hosting = AsyncMock()
    monkeypatch.setattr(trackerhandle, "check_tracker_image_hosts", hosting)
    monkeypatch.setattr(trackerhandle, "provision_tracker_torrents", AsyncMock())
    await trackerhandle.process_trackers(native_job, {"DEFAULT": {}, **native_tracker.config}, client, [], {"ANIMEZ": lambda **_kwargs: native_tracker}, ["ANIMEZ"], [])
    hosting.assert_not_awaited()
    client.add_to_client.assert_awaited_once()
    status = native_job.tracker_status["ANIMEZ"]
    assert status["upload_success"] and status["workflow_state"] == "finalized_verified"
    assert status["client_status"] == "error" and status["seeding_status"] == "unconfirmed"


@pytest.mark.asyncio
async def test_manual_packaging_supports_tracker_without_edit_desc(native_job, native_tracker, monkeypatch, caplog):
    from src import trackerhandle

    native_job.trackers = ["ANIMEZ"]
    native_job.manual = native_job.unattended = True
    package = AsyncMock(return_value=False)
    monkeypatch.setattr(trackerhandle.ManualPackageManager, "package", package)
    monkeypatch.setattr(trackerhandle, "provision_tracker_torrents", AsyncMock())
    await trackerhandle.process_trackers(native_job, {"DEFAULT": {}, **native_tracker.config}, None, [], {"ANIMEZ": AnimeZTracker}, ["ANIMEZ"], [])
    package.assert_awaited_once()
    assert "Error preparing manual upload files" not in caplog.text


def test_workflow_event_prevents_retry_even_after_interruption():
    state = {}
    for status in ("failed", "pending", "failed"):
        marker = {"workflow_state": "draft_attempted"} if status == "pending" else {}
        tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "ANIMEZ", "status": status, **marker})
    assert tracker_retry.failed_trackers(state, 1) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("targets", [["ANIMEZ"], ["ANIMEZ", "PEERGARDEN"]])
async def test_local_attachment_captures_ignore_host_and_imported_images(monkeypatch, tmp_path, force, targets):
    job = tmp_path / "tmp" / "animez"
    job.mkdir(parents=True)
    (job / "MediaInfo.json").write_text(json.dumps({"media": {"track": [{}, {"Duration": 600, "Width": 32, "Height": 16}]}}), encoding="utf-8")
    meta = Meta(category="TV", base_dir=str(tmp_path), uuid=job.name, trackers=targets, screens=1, image_list=[{"img_url": "https://example.invalid/1"}])

    async def capture(args):
        index, _, _, output, *_ = args
        Image.new("RGB", (32, 16), "blue").save(output)
        return index, output

    monkeypatch.setattr(takescreens, "cutoff", 1)
    monkeypatch.setattr(takescreens, "get_image_host", AsyncMock(side_effect=AssertionError("Unexpected external image host")))
    monkeypatch.setattr(takescreens, "determine_tonemapping", AsyncMock(return_value=False))
    monkeypatch.setattr(takescreens, "capture_screenshot", capture)
    paths = await takescreens.screenshots("source.mkv", "Example", job.name, str(tmp_path), meta, force_screenshots=force, cleanup_after_capture=False)
    assert len(paths) == 1
    assert [Path(paths[0])] == takescreens.manifest_files(tmp_path, job.name, "main")


@pytest.mark.parametrize(("start", "end", "count"), [(2, 3, 2), (1, 2, 12)])
def test_complete_cannot_cover_only_part_of_the_entry(job, start, end, count):
    update(job, episode=f"E{start:02d}-E{end:02d}", tv_pack=True)
    pack(job, start, end)
    with pytest.raises(ValueError, match="entire catalog"):
        prepare(job, complete=True, episode_count=count, **RECORD)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["yes", "no", "unattended", "confirmed", "declined"])
@pytest.mark.parametrize("additional, label", [([], "Special"), (["Amber.Kite.SP01.mkv"], "Specials")])
async def test_animez_half_episode_pack(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, decision, additional, label):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack, native_job.season, native_job.episode = True, "S01", ""
    native_catalog["animes"][0].update(status="finished", episode_count=13, title_anidb="Amber Kite")
    native_catalog["torrents"] = []
    replies["/search"] = httpx.Response(200, json=native_catalog)
    (job / "BASE.torrent").unlink()
    special = "Amber.Kite.S01E10.5.Moonrise.1080p.BluRay.DDP5.1.x265-release.mkv"
    native_job.filelist = [
        "Amber.Kite.S01E01.A.Silver.Cloud.Wolke.1080p.BluRay.DDP5.1.x265-release.mkv",
        *(f"Amber.Kite.S01E{n:02d}.Episode.Title.1080p.BluRay.DDP5.1.x265-release.mkv" for n in range(2, 13)),
        "Amber.Kite.S01E13.New.Day.Morgenrot.1080p.BluRay.DDP5.1.x265-release.mkv",
        special,
        *additional,
    ]
    native_job.unattended = decision in {"unattended", "confirmed"}
    if decision == "confirmed":
        native_job.answers["animez.specials"] = "yes"
        native_job.manual_answers["animez.episodes"] = "13"
    if decision == "declined":
        native_job.answers["animez.specials"] = "no"
    ask_range = Mock(side_effect=AssertionError("The range is known from the 13 regular files"))
    ask_special = Mock(return_value=decision == "yes")
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", ask_range)
    monkeypatch.setattr("src.manual_input.cli_ui.ask_yes_no", ask_special)
    name = await native_tracker.get_name(native_job)
    assert name == f"Amber Kite + {label} (2026) [Group]"
    assert native_job.animez_review["episodes"] == "01-13"
    assert native_job.animez_review["collection"] == "Complete"
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info.update({b"name": b"Amber.Kite.S01", b"files": [{b"path": [file.encode()], b"length": 6} for file in native_job.filelist]})
    write(job / "BASE.torrent", info)
    replies["/torrents/73/download"] = httpx.Response(
        200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": {**info, b"source": b"ANIMEZ", b"entropy": 17}})
    )
    reviewed = await native_tracker._review(job, native_job, native_job.animez_review["selection"])
    assert reviewed["files"]["specials"] == [special, *additional]
    assert reviewed["name"] == name
    assert len(reviewed["files"]["episodes"]) == 13
    approved = decision in {"yes", "confirmed"}
    assert await native_tracker.upload(native_job) is approved
    ask_range.assert_not_called()
    if native_job.unattended or decision == "declined":
        ask_special.assert_not_called()
    else:
        ask_special.assert_called_once()
        assert f"Include {1 + len(additional)} {label.lower()} (10.5)" in ask_special.call_args.args[0]
    if approved:
        publish = parse_qs(requests[-2].content.decode())
        assert publish["name"] == [name]
        assert (publish["episode_start"], publish["episode_end"], publish["collection_type"]) == (["1"], ["13"], ["complete"])
    else:
        assert all(request.method == "GET" for request in requests)
        assert "10.5" in native_job.tracker_status["ANIMEZ"]["status_message"]


@pytest.mark.parametrize("label", ["S01E10.5", "E10.5", "Episode 10.5", "10.5", "Example - 10.5v2", "Example [E10.5]"])
def test_animez_half_episode_is_not_a_duplicate_of_episode_ten(label):
    assert classify_video(f"{label}.mkv")[0] == "specials"
    assert classify_video("Amber.Kite.S01E10.Title.1080p.BluRay.DDP5.1.x265-release.mkv") == ("episodes", 1, 10)


def test_animez_half_episode_does_not_replace_missing_regular_episode(job):
    update(job, season="S01", tv_pack=True, episode="")
    pack(job, 1, 12, "Example.S01E10.5.mkv")
    with pytest.raises(ValueError, match="12 regular videos"):
        prepare(job, episodes="01-13", specials=True, **RECORD)


def test_animez_manual_pack_keeps_half_episode_separate(job):
    update(job, season="S01", tv_pack=True, episode="")
    pack(job, 1, 13, "Example.S01E10.5.mkv")
    with pytest.raises(ValueError, match="same AniDB entry"):
        prepare(job, episodes="13", **RECORD)
    review = prepare(job, episodes="13", specials=True, **RECORD)
    assert review["episodes"] == "01-13"
    assert review["files"]["specials"] == ["Example.S01E10.5.mkv"]


@pytest.mark.asyncio
async def test_animez_invalid_pack_answers_are_correctable_at_the_prompt(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode = True, ""
    replies["/search"] = httpx.Response(200, json=native_catalog)
    (job / "BASE.torrent").unlink()
    prompt = Mock(side_effect=["0", "1", "E13", "13-01", "14-26"])
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", prompt)
    await native_tracker.get_name(native_job)
    assert native_job.manual_answers["animez.episodes"] == "14-26"
    assert native_job.animez_review["episodes"] == "14-26"


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["prompt", "saved", "cli"])
async def test_animez_pack_count_survives_confirmation(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, source):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode = True, ""
    native_catalog["animes"][0].update(status="finished", episode_count=13)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    # Confirmation normally runs before hashing. There is no torrent to inspect yet.
    (job / "BASE.torrent").unlink()
    if source == "saved":
        native_job.manual_answers["animez.episodes"] = "13"
    if source == "cli":
        native_job.answers["animez.episodes"] = "13"
    prompt = Mock(return_value="13")
    monkeypatch.setattr("src.manual_input.cli_ui.ask_string", prompt)
    assert await native_tracker.get_name(native_job) == "Example (2026) [Group]"
    assert native_job.animez_review["selection"]["episodes"] == "01-13"
    if source == "prompt":
        assert native_job.manual_answers["animez.episodes"] == "01-13"
    assert (await native_tracker.get_payload_preview(native_job)).name == "Example (2026) [Group]"
    pack(job, 1, 13)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    replies["/torrents/73/download"] = httpx.Response(
        200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": {**info, b"source": b"ANIMEZ", b"entropy": 17}})
    )
    assert await native_tracker.upload(native_job)
    assert prompt.call_count == (1 if source == "prompt" else 0)
    publish = parse_qs(requests[-2].content.decode())
    assert (publish["episode_start"], publish["episode_end"], publish["collection_type"]) == (["1"], ["13"], ["complete"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pattern",
    [
        "Example [S02E{n:02d}] [1080p]",
        "[Team] Example Ep{n:02d} [BD 1080p]",
        "Example Episode {n:02d}",
        "Example {n:02d} (1080p)",
        "Example [{n:02d}] [1080p]",
        "{n:02d} - Title",
        "Example 2x{n:02d}",
        "Example - {n:02d}v2 [1080p]",
    ],
)
async def test_animez_pack_infers_before_hashing_and_checks_the_same_labels_at_upload(job, native_job, native_tracker, native_catalog, animez_transport, pattern):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode, native_job.unattended = True, "", True
    native_catalog["animes"][0].update(status="finished", episode_count=13)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    (job / "BASE.torrent").unlink()
    native_job.filelist = [pattern.format(n=n) + ".mkv" for n in range(13, 0, -1)]
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Example (2026) [Group]"
    assert native_job.animez_review["episodes"] == "01-13"
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info.update({b"name": b"Example", b"files": [{b"path": [name.encode()], b"length": 6} for name in native_job.filelist]})
    write(job / "BASE.torrent", info)
    review = await native_tracker._review(job, native_job, native_job.animez_review["selection"])
    assert not review["unresolved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", "13"])
async def test_animez_pack_detects_later_batch_from_base_torrent(job, native_job, native_tracker, native_catalog, animez_transport, answer):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode, native_job.unattended = True, "", True
    native_job.manual_answers["animez.episodes"] = answer
    native_catalog["animes"][0].update(status="finished", episode_count=26)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    pack(job, 14, 26)
    await native_tracker.get_payload_preview(native_job)
    assert native_job.animez_review["episodes"] == "14-26"
    assert native_job.animez_review["collection"] == "Batch"


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [[], ["First", "Second"], ["E01", "E03"], ["E01", "E01v2"], ["S01E01", "S02E02"], ["E01", "E02-E03"]])
async def test_animez_pack_never_infers_from_catalog_count_alone(job, native_job, native_tracker, native_catalog, animez_transport, files):
    _, _, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode, native_job.unattended = True, "", True
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    (job / "BASE.torrent").unlink()
    native_job.filelist = [f"Example {name}.mkv" for name in files]
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name.startswith("[Provisional]")
    assert not native_job.animez_review


@pytest.mark.asyncio
@pytest.mark.parametrize("specials, suffix", [([], ""), (["Specials/01.mkv"], " + Special"), (["Specials/01.mkv", "Example.S00E02.mkv"], " + Specials")])
async def test_animez_provisional_special_labels(job, native_job, native_tracker, specials, suffix):
    (job / "BASE.torrent").unlink()
    native_job.debug, native_job.tv_pack, native_job.episode, native_job.season = True, True, "", "S01"
    native_job.year = ""
    native_job.path = job / "Specials" / "Example"
    native_job.filelist = [str(native_job.path / name) for name in ["01.mkv", "02.mkv", "Specials/notes.txt", *specials]]
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == f"[Provisional] Example - 01-02{suffix} [Group]"


@pytest.mark.asyncio
async def test_animez_torrent_special_count_overrides_stale_filelist(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch):
    _, requests, replies, _ = animez_transport
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.tv_pack, native_job.episode = True, ""
    native_job.filelist = ["01.mkv", "02.mkv", "SP01.mkv"]
    pack(job, 1, 2, "SP01.mkv", "SP02.mkv")
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Example + Specials (2026) [Group]"
    confirm = Mock(return_value=False)
    monkeypatch.setattr("src.manual_input.cli_ui.ask_yes_no", confirm)
    assert not await native_tracker.upload(native_job)
    assert "Include 2 specials on this same AniDB entry?" in confirm.call_args.args[0]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_animez_changed_special_count_requires_fresh_confirmation(job, native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.tv_pack, native_job.episode = True, ""
    native_job.answers["animez.specials"] = "yes"
    (job / "BASE.torrent").unlink()
    native_job.filelist = ["01.mkv", "02.mkv", "SP01.mkv"]
    assert await native_tracker.get_name(native_job) == "Example + Special (2026) [Group]"
    pack(job, 1, 2, "SP01.mkv", "SP02.mkv")
    assert not await native_tracker.upload(native_job)
    assert "release name changed" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_inferred_pack_range_excludes_specials_and_extras(job, native_job, native_tracker, native_catalog, animez_transport):
    _, _, replies, _ = animez_transport
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    replies["/search"] = httpx.Response(200, json=native_catalog)
    native_job.tv_pack, native_job.episode, native_job.type = True, "", "REMUX"
    native_job.answers.update({"animez.specials": "yes", "animez.extras": "yes"})
    native_job.filelist = ["Example S01E01.mkv", "Example S01E02.mkv", "SP01.mkv", "NCOP.mkv"]
    pack(job, 1, 2, "SP01.mkv", "NCOP.mkv")
    await native_tracker.get_payload_preview(native_job)
    assert native_job.animez_review["episodes"] == "01-02"
    assert native_job.animez_review["collection"] == "Complete"
    assert native_job.animez_review["files"]["specials"] == ["SP01.mkv"]
    assert native_job.animez_review["files"]["extras"] == ["NCOP.mkv"]
    assert " + Special + Extras (2026)" in native_job.animez_review["name"]


@pytest.mark.parametrize("suffix", ["Special", "Specials", "Special + Extras"])
def test_animez_special_suffix_does_not_extend_episode_range(suffix):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example - 01-13 + {suffix} (2026) [Group]")) == [(1, 13, False)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bounds, expected",
    [
        ({"episode_start": 3, "episode_end": None}, 4),
        ({"episode_start": 3, "episode_end": 3}, 4),
        ({"episode_start": 1, "episode_end": 2}, 4),
        ({"episode_start": None, "episode_end": 4}, 4),
        ({"episode_start": 3, "episode_end": None, "name": "Example", "release_name": "Example S01E03-E04"}, 4),
        ({"episode_start": 3, "name": "Example - 03 ~ 04"}, 4),
        ({"episode_start": 3, "name": "Example - 03 \u2014 04"}, 4),
        ({"episode_start": 3, "name": "Example - 03 - 04v2"}, 4),
        ({"episode_start": 3, "name": "Example - 03 through 04"}, 4),
        ({"episode_start": 3, "name": "Example - 03 [Group] + 04"}, 3),
        ({"episode_start": 3, "name": "Example - 03 + [Ep04]"}, 4),
        ({"episode_start": 3, "name": "Example - 03 (2026) [Group] [HDR10+] & 04"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - Ep02-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - Ep02-03 [Group] + [Ep04]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example", "release_name": "Example - Episodes #02-Episode.04v2 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - 02-03", "title": "Example - Eps. 02-03 [8-bit] [HDR10+] + [Episode #04]"}, 4),
        ({"name": "Example Season 1-2 [Group]"}, None),
        ({"name": "Example Seasons - 1-2 [Group]"}, None),
        ({"name": "Example (2023-2024) [Group]"}, None),
        ({"name": "Example (2023 - 24) [Group]"}, None),
        ({"name": "Example [2023 \u2013 24] [Group]"}, None),
        ({"name": "Example (S01) \u2013 02 [Group]"}, None),
        ({"name": "87 (2021-2022) [Group]"}, None),
        ({"name": "87 (2021-2022) [Group]", "title": "87"}, None),
        ({"name": "", "title": "87"}, None),
        ({"name": "Example 02 \u2013 06 [Group]"}, (2, 6)),
        ({"name": "Example S01 02 \u2013 06 [Group]"}, (2, 6)),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - Episodes: 02 to 04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - Episodes: All [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example Episodes (All) [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example Episodes [Complete] [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example Episodes\uff1aAll [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - Episode - Special [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example S01 - 02 to 04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example S01 \u2013 02-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "collection_type": "Batch", "name": "Example S01\u2013 02-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "collection_type": "Batch", "name": "Example S01 -02-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "collection_type": "Batch", "name": "Example S01\u201302-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example Season 1 \u2014 02-04 [Group]"}, 4),
        ({"episode_start": 2, "episode_end": 3, "name": "Example S01 \u2013 02 [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example S01 - 04 [Group]"}, 3),
        ({"episode_start": 2, "episode_end": 2, "collection_type": "Single", "title": "Example S01 - 04", "name": "[Group] Example S01 - 04 (2021) [1080p]"}, 2),
        ({"episode_start": 2, "episode_end": 3, "name": "Example", "release_name": "Example Episodes: [02 to 04]"}, 3),
        ({"episode_start": 2, "episode_end": 3, "name": "Example - 02-03 (BD 1080p) + ?"}, 3),
        *[
            ({"episode_start": 2, "episode_end": 3, "collection_type": "Batch", "name": f"Example {label} [Group]"}, end)
            for label, end in (
                ("[2023] - 04", 4),
                ("2024 - 04", 4),
                ("2024 - 04v2", 4),
                ("2024 - 04END", 4),
                ("2024 - 04\u8a71", 4),
                ("\uff33\uff10\uff11\uff25\uff10\uff12\uff5e\uff25\uff10\uff14", 4),
                ("[2023] - 02 + 04", 3),
                ("02-04END", 4),
                ("02-04\u8a71", 4),
                ("1x02-04", 4),
                ("02 through 04", 4),
                ("02-04Unknown", 3),
                ("02-03 [0004]", 3),
                ("02-03 (0004)", 3),
                ("\u7b2c02\u8a71\uff5e\u7b2c04\u8a71", 4),
                ("02\u8a71-04\u8a71", 4),
                ("[02] - [04]", 4),
                ("2nd Season 02-04", 4),
                ("2nd Season 02-04Unknown", 3),
                ("Episode Not Yet Available", 3),
                ("Ep To Be Confirmed", 3),
                ("[Episodes_All]", 3),
                ("Episodes Not Available", 3),
            )
        ],
        ({"episode_start": 3, "episode_end": 3, "name": "Example - 03-04"}, 4),
    ],
)
async def test_overlapping_batch_never_publishes_unattended(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, bounds, expected):
    _, requests, replies, _ = animez_transport
    native_job.trackers = ["ANIMEZ"]
    native_job.season, native_job.episode, native_job.tv_pack = "S01", "E04-E05", True
    native_job.name = "Example S01E04-E05 1080p WEB-DL-Group"
    native_job.unattended = native_job.dupe = True
    pack(job, 4, 5)
    native_catalog["animes"][0].update(status="finished", episode_count=10)
    native_catalog["torrents"] = [{"id": 101, "anime_id": 42, "name": "Example - 03-04", "release_group": "Group", "resolution": "1080p", **bounds}]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    monkeypatch.setitem(trackerstatus.tracker_class_map, "ANIMEZ", Mock(return_value=native_tracker, supported_categories=("TV", "MOVIE")))
    config = {"DEFAULT": {}, **native_tracker.config}
    assert await trackerstatus.TrackerStatusManager(config).process_all_trackers(native_job) == 0
    assert native_job.tracker_status["ANIMEZ"]["dupe"]
    initial = native_job.initial_dupes["ANIMEZ"]
    if isinstance(expected, tuple):
        assert (initial[0]["episode_start"], initial[0]["episode_end"]) == expected
        assert not initial[0].get("coverage_uncertain")
    elif expected is None:
        assert initial[0]["episode_start"] is initial[0]["episode_end"] is None
    else:
        assert initial[0]["coverage_uncertain"]
        assert initial[0]["episode_end"] == expected
    matches = await DupeChecker(config).filter_dupes(initial, native_job, "ANIMEZ")
    assert matches and matches[0]["needs_review"] == (not isinstance(expected, tuple))
    native_job.initial_dupes["ANIMEZ"] = []
    assert not await recheck_dupes_after_wait(native_job, config, "ANIMEZ", native_tracker, "scheduled")
    assert not await native_tracker.upload(native_job)
    assert "duplicate coverage" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "suffix",
    [
        "[Group] 1080p",
        "[Group] [8-bit]",
        "[Group] 1080p WEB-DL AAC2.0 H.264",
        "[Group] [1920x1080]",
        "[Group] [1920\u00d71080]",
        "[Group] [1920 x 1080]",
        "[1920 \u00d7 1080p] [Group]",
        "[1920x1080i] [Group]",
        "1080p WEB-DL AAC2.0 H.264-Group",
        "H.264-Group [A1B2C3D4]",
        "H.264-Group [1080p] [Dual Audio]",
        "x265-MistQuills",
        "[HDR10+]",
        "(2026) [Group] [1080p] [Dual Audio] [HDR10] [DV] [HLG]",
    ],
)
async def test_unattended_batch_can_publish_when_earlier_range_is_disjoint(job, native_job, native_tracker, native_catalog, animez_transport, monkeypatch, suffix):
    _, requests, replies, _ = animez_transport
    native_job.trackers = ["ANIMEZ"]
    native_job.season, native_job.episode = "S01", "E04-E05"
    native_job.name = "Example S01E04-E05 1080p WEB-DL-Group"
    native_job.tv_pack = native_job.unattended = True
    pack(job, 4, 5)
    native_catalog["animes"][0].update(status="finished", episode_count=10)
    native_catalog["torrents"] = [{"id": 101, "anime_id": 42, "name": f"Example - 02-03 {suffix}", "episode_start": 2, "episode_end": 3}]
    replies["/search"] = httpx.Response(200, json=native_catalog)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    info.update({b"source": b"ANIMEZ", b"entropy": 17})
    replies["/torrents/73/download"] = httpx.Response(200, content=bencodepy.encode({b"announce": TEST_ANNOUNCE.encode(), b"info": info}))
    monkeypatch.setitem(trackerstatus.tracker_class_map, "ANIMEZ", Mock(return_value=native_tracker, supported_categories=("TV", "MOVIE")))
    config = {"DEFAULT": {}, **native_tracker.config}
    assert await trackerstatus.TrackerStatusManager(config).process_all_trackers(native_job) == 1
    assert not native_job.tracker_status["ANIMEZ"]["dupe"]
    native_job.initial_dupes["ANIMEZ"] = []
    assert await recheck_dupes_after_wait(native_job, config, "ANIMEZ", native_tracker, "scheduled")
    await native_tracker.get_payload_preview(native_job)
    assert await native_tracker.upload(native_job)
    assert native_job.tracker_status["ANIMEZ"]["workflow_state"] == "finalized_verified"
    published = [parse_qs(request.content.decode()) for request in requests if request.url.path == "/torrents/73"]
    assert len(published) == 1 and published[0]["collection_type"] == ["batch"]


def test_batch_without_cached_coverage(job, native_job):
    from src.dupe_checking import DupeEntry
    from src.slot_rules.trackers.animez import conflicts

    native_job.tv_pack, native_job.episode = True, ""
    rows: list[DupeEntry] = [{"name": "Example - 01-13", "episode_start": 1, "episode_end": 13}]
    pack(job, 14, 26)
    assert not conflicts(rows, native_job)
    pack(job, 14, 24, "26.mkv")
    assert conflicts(rows, native_job)[0].get("needs_review")


def test_batch_disjoint_requires_reliable_bounds(native_job):
    from src.slot_rules.trackers.animez import conflicts

    native_job.episode, native_job.tv_pack = "E04-E05", True
    partial = {"name": "Example", "episode_start": 3}
    assert conflicts([partial], native_job)[0]["needs_review"]
    assert conflicts([{**partial, "episode_end": 2}], native_job)[0]["needs_review"]
    assert conflicts([{**partial, "name": "Example - 01-02"}], native_job)[0]["needs_review"]
    assert not conflicts([{**partial, "collection_type": "Single"}], native_job)
    assert not conflicts([{**partial, "name": "Example - 03"}], native_job)
    assert not conflicts([{**partial, "name": "Example - 03v2 [10-bit] [Group] 1080p"}], native_job)


@pytest.mark.parametrize("separator", ["~", "\uff5e", "\u2013", "\u2014", "-", " to "])
def test_versioned_batch_bounds_are_parsed_without_metadata(separator):
    from src.slot_rules.trackers.animez import evidence

    row = evidence({"name": f"Example S01E03v2{separator}E04v3 (2026) [Group] 1080p"})
    assert (row["episode_start"], row["episode_end"]) == (3, 4)
    assert not row.get("coverage_uncertain")


@pytest.mark.parametrize("prefix", ["E", "Ep", "Eps", "Episode", "Episodes"])
@pytest.mark.parametrize("separator", ["", ".", " ", "#", ". #", ":", ": ", ".: #", "_"])
def test_episode_prefixes_apply_to_both_range_endpoints(prefix, separator):
    from src.slot_rules.trackers.animez import evidence

    label = f"{prefix}{separator}"
    name = f"Example - {label}02v2-{label}04v3 [Group]"
    parsed = evidence({"name": name})
    assert (parsed["episode_start"], parsed["episode_end"]) == (2, 4)
    assert not parsed.get("coverage_uncertain")
    conflicting = evidence({"name": "Example", "title": name, "episode_start": 2, "episode_end": 3})
    assert conflicting["coverage_uncertain"] and conflicting["episode_end"] == 4
    assert evidence(dict(conflicting)) == conflicting


@pytest.mark.parametrize("name", ["02-03", "Example 02-03", "87 - 02-03", "7-gatsu no Wisp - 02-03 [Reel4Z]", "Example - 02-03 [Group2] [8-bit]"])
def test_bare_episode_ranges_exclude_numbers_in_names(name):
    from src.slot_rules.trackers.animez import evidence

    row = evidence({"name": name})
    assert (row["episode_start"], row["episode_end"]) == (2, 3)
    assert not row.get("coverage_uncertain")


@pytest.mark.parametrize(
    "metadata",
    [
        "Season 1-2",
        "Seasons 1-2",
        "Season - 1-2",
        "Season - 1",
        "Seasons - 1-2",
        "Seasons \u2014 1\u20132",
        "Season (1-2)",
        "Seasons: [1-2]",
        "1-2 Seasons",
        "Season 1 to 2",
        "Season.01-02",
        "Season 1",
        "S01",
        "S01-S02",
        "S1-2",
        "2nd Season",
        "2nd-Season",
        "(2023)",
        "[2023]",
        "[ 2023 ]",
        "2023 through 2024",
        "(2023-2024)",
        "(2023-24)",
        "(2023 - 24)",
        "(2023\u201324)",
        "(2023\u20132024)",
        "[2023 \u2013 24]",
        "[2023-2024]",
        "[2023 to 24]",
        "2023\u201324",
        "2023-23",
        "2023 - 2024",
        "2023-2024",
        "- 2023",
    ],
)
def test_seasons_and_years_cannot_establish_episode_bounds(metadata):
    from src.animez_labels import episode_ranges

    name = f"Example {metadata} [Group]"
    assert not list(episode_ranges(name))
    assert list(episode_ranges(f"{name} - 02-03")) == [(2, 3, False)]
    assert list(episode_ranges(f"{name} S01E02-E03")) == [(2, 3, False)]


@pytest.mark.parametrize("title", ["87 (2021-2022) [Group]", "87 [Group]", "[1080p] 87", "87 (2021 - 22)", "63 Kites (2017)"])
def test_numeric_titles_are_not_isolated_episode_numbers(title):
    from src.animez_labels import episode_ranges

    assert not list(episode_ranges(title))
    assert list(episode_ranges(f"{title} - 02-03")) == [(2, 3, False)]


@pytest.mark.parametrize("episodes", ["02-03", "E02-E03", "Ep02-03", "Episodes: 02 to 03", "Episodes\uff1a02v2 \u2013 Ep03v2"])
def test_numeric_series_title_preserves_following_episode_range(episodes):
    from src.slot_rules.trackers.animez import evidence

    row = evidence({"title": "87", "name": f"87 (2021-2022) - {episodes} [Group]"})
    assert (row["episode_start"], row["episode_end"]) == (2, 3)
    assert not row.get("coverage_uncertain")


@pytest.mark.parametrize("year", ["[2023]", "[ 2023 ]", "(2023)", "( 2023 )", "[2023-24]", "(2023-2024)"])
def test_closed_year_does_not_consume_following_episode(year):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example {year} - 04 [Group]")) == [(4, 4, False)]
    assert list(episode_ranges(f"Example {year} - 02 + 04 [Group]")) == [(2, 2, True)]


@pytest.mark.parametrize("operand", ["04", "04v2", "04END", "04FINAL", "04\u8a71", "04\u96c6", "25v2", "25END", "25\u8a71", "25\u96c6"])
@pytest.mark.parametrize("pattern", ["2024 - {}", "2024-{}", "[2024 - {}]", "(2024-{})"])
def test_year_must_not_consume_an_episode(operand, pattern):
    from src.slot_rules.trackers.animez import evidence

    name = f"Example {pattern.format(operand)} [Group]"
    entry = evidence({"name": name, "episode_start": 2, "episode_end": 3})
    assert entry["coverage_uncertain"]
    assert evidence(dict(entry)) == entry


@pytest.mark.parametrize("expression", ["2023 \u2013 24", "2024 - 25", "2024 - 1999", "(2024-2023)", "[2024-23]", "2024 - 04 - 02-03"])
def test_only_unambiguous_forward_year_ranges_are_metadata(expression):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example {expression} [Group]"))


@pytest.mark.parametrize("field", ["name", "release_name"])
@pytest.mark.parametrize("title", ["87", "Series 87"])
@pytest.mark.parametrize("prefix", ["", "[Group] ", "(BD 1080p) ", "[Team-2](2021) [1080p] ", "\u3010Group\u3011 "])
def test_confirmed_numeric_title_preserves_single_across_dupe_checks(field, title, prefix, native_job):
    from src.slot_rules.trackers.animez import conflicts, evidence

    native_job.episode, native_job.tv_pack = "E04-E05", True
    name = f"{prefix}{title} - 02 (2021) [1080p]"
    row = {"title": title, field: name, "episode_start": 2, "episode_end": 2, "collection_type": "Single"}
    entry = evidence(row)
    assert entry["name"] == name
    assert (entry["episode_start"], entry["episode_end"]) == (2, 2)
    assert not entry.get("coverage_uncertain")
    assert evidence(dict(entry)) == entry
    assert not conflicts([row, entry], native_job)
    assert evidence({**row, field: f"{prefix}{title} - 04 (2021) [Group]"})["coverage_uncertain"]


@pytest.mark.parametrize("title, name", [("", "87 - 02"), ("8", "87 - 02"), ("87", "870 - 02"), ("87", "Example 06-02"), ("87", "87 - 06-02"), ("87", "87-02")])
@pytest.mark.parametrize("prefix", ["", "[Group] ", "(BD 1080p) [Group] "])
def test_numeric_title_cannot_hide_reversed_coverage(title, name, prefix):
    from src.slot_rules.trackers.animez import evidence

    assert evidence({"title": title, "name": prefix + name})["coverage_uncertain"]


@pytest.mark.parametrize("title", ["Episode 04", "Example - 04", "Example E04", "Example [04] 87", "Example 06-02", "Example Ep Pending 87"])
def test_numeric_title_prefix_cannot_hide_its_own_episode_evidence(title):
    from src.slot_rules.trackers.animez import evidence

    entry = evidence({"title": title, "name": f"[Group] {title} - 02", "episode_start": 2, "episode_end": 2})
    assert entry["coverage_uncertain"]
    assert evidence(dict(entry)).get("coverage_uncertain")


@pytest.mark.parametrize("field", ["name", "release_name"])
@pytest.mark.parametrize(
    "title",
    [
        "Example S01 - 04",
        "Example S01-04",
        "Example Season 1 - 04",
        "Example \uff33\uff10\uff11 \uff0d \uff10\uff14",
        "Example 2024 - 04",
        "Example - 04",
        "Example #04",
        "Example + 04",
        "Example & 04",
        "Example / 04",
        "Example \uff1a 04",
        "Example\u300104",
    ],
)
def test_release_title_cannot_be_masked_as_a_numeric_series_title(native_job, field, title):
    from src.animez_labels import mask_series_title
    from src.slot_rules.trackers.animez import conflicts, evidence

    native_job.episode, native_job.tv_pack = "E04-E05", True
    label = f"[Group] {title} (2021) [1080p]"
    assert mask_series_title(label, title) is None
    row = {"title": title, field: label, "episode_start": 2, "episode_end": 2, "collection_type": "Single"}
    entry = evidence(row)
    assert entry["coverage_uncertain"]
    assert conflicts([entry], native_job)[0]["needs_review"]


@pytest.mark.parametrize("prefix", ["[04]", "(0004)", "[Ep04]", "[06-02]", "[02-04Unknown]"])
def test_confirmed_title_does_not_erase_leading_coverage(prefix):
    from src.slot_rules.trackers.animez import evidence

    row = evidence({"title": "87", "name": f"{prefix} 87 - 02 [Group]", "episode_start": 2, "episode_end": 2})
    assert row["coverage_uncertain"]


@pytest.mark.parametrize(
    "expression",
    [
        "\u7b2c02\u8a71\uff5e\u7b2c04\u8a71",
        "02\u8a71-04\u8a71",
        "02\u96c6\u301c04\u96c6",
        "\u7b2c02\u96c6\uff0d\u7b2c04\u96c6",
        "[02] - [04]",
        "[02]~[04]",
        "\u301002\u3011\uff5e\u301004\u3011",
        "1st Season 02-04",
        "2nd Season 02-04",
        "3rd Season 02-04",
        "10th-Season 02-04",
    ],
)
def test_decorated_ranges_override_catalog_bounds(expression, native_job):
    from src.animez_labels import episode_ranges
    from src.slot_rules.trackers.animez import conflicts, evidence

    name = f"Example {expression} [Group]"
    assert list(episode_ranges(name)) == [(2, 4, False)]
    entry = evidence({"name": name, "episode_start": 2, "episode_end": 3})
    assert entry["coverage_uncertain"] and entry["episode_end"] == 4
    native_job.episode, native_job.tv_pack = "E04-E05", True
    assert conflicts([entry], native_job)[0]["needs_review"]


@pytest.mark.parametrize(
    "fragment",
    [
        "[0004]",
        "(0004)",
        "[0004] - [05]",
        "[02] - [0004]",
        "[1899]",
        "(2100)",
        "[04]",
        "[04Unknown]",
        "[Ep04Unknown]",
        "[E-04]",
        "[Group-04Unknown]",
        "02\u7d42-04\u7d42",
        "\u7b2c02\u8a71\uff5e\u7b2c04\u672a",
        "2nd Season 02-04Unknown",
        "X04Unknown",
        "04Unknown",
        "\u203b04",
        "04",
        "1234567",
    ],
)
@pytest.mark.parametrize("pattern", ["Example {} [Group]", "Example {} E02-E03 [Group]", "Example - 02-03 {} [Group]"])
def test_unconsumed_digits_require_review(fragment, pattern, native_job):
    from src.animez_labels import episode_ranges
    from src.slot_rules.trackers.animez import conflicts, evidence

    name = pattern.format(fragment)
    assert None in list(episode_ranges(name))
    entry = evidence({"name": name, "episode_start": 2, "episode_end": 3})
    assert entry["coverage_uncertain"]
    native_job.episode, native_job.tv_pack = "E04-E05", True
    assert conflicts([entry], native_job)[0]["needs_review"]


def test_stray_numeric_operand_without_an_episode_requires_review():
    from src.animez_labels import episode_ranges

    assert list(episode_ranges("Example + 04 [Group]")) == [None]


@pytest.mark.parametrize("prefix", ["", "1x", "01X", "S01E", "Episodes_"])
@pytest.mark.parametrize("separator", ["-", " thru ", " through ", " THROUGH ", "\u2013"])
@pytest.mark.parametrize("suffix", ["END", "fin", "FINAL", "\u8a71", "\u96c6", "v2END"])
def test_suffixed_ranges_are_parsed_in_full(prefix, separator, suffix):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example {prefix}02{separator}04{suffix} [Group]")) == [(2, 4, False)]


@pytest.mark.parametrize("episode", ["01x02", "1X02", "123x02v2", "01x02\u8a71", "Episode_02", "Ep_02", "Episodes_02", "\u7b2c02\u8a71", "02\u8a71", "02\u96c6"])
def test_explicit_episode_syntax_can_identify_a_single(episode):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example {episode} [Group]")) == [(2, 2, False)]


@pytest.mark.parametrize("prefix", ["", "S01 - ", "1x", "[2023] - ", "Episode ", "02-03 [Group] + ", "01-"])
@pytest.mark.parametrize("suffix", ["Unexpected", "\u7d42", "ENDmore", "v2Unknown", "Extra9", "ch"])
def test_unparsed_numeric_ranges_require_review(prefix, suffix):
    from src.animez_labels import episode_ranges
    from src.slot_rules.trackers.animez import evidence

    name = f"Example {prefix}02-04{suffix} [Group]"
    assert None in list(episode_ranges(name))
    assert evidence({"name": name, "episode_start": 2, "episode_end": 3})["coverage_uncertain"]


@pytest.mark.parametrize("number", ["02", " 02v2 ", "02V3"])
def test_original_isolated_episode_number_is_usable(number):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(number)) == [(2, 2, False)]


@pytest.mark.parametrize("field", ["title", "name", "release_name"])
def test_catalog_numbers_cannot_become_episode_evidence_on_normalization(field, native_job):
    from src.slot_rules.trackers.animez import conflicts, evidence

    native_job.episode, native_job.tv_pack = "E04-E05", True
    row = evidence({field: "87"})
    assert row["episode_start"] is row["episode_end"] is None
    assert evidence(dict(row)) == row
    assert conflicts([row], native_job)[0]["needs_review"]
    known = evidence({field: "87", "episode_start": 2, "episode_end": 3})
    assert not conflicts([known], native_job)
    for label in ("Episode 04", "02-04", "02 \u2013 04"):
        assert evidence({field: label})["episode_end"] == 4


@pytest.mark.parametrize("prefix", ["", "Example ", "Example S01 ", "Example (Season 1) "])
@pytest.mark.parametrize("separator", [" - ", " \u2013 ", " to ", "to", "- ", " -", " ~ "])
def test_numeric_range_owns_both_operands(prefix, separator):
    from src.animez_labels import episode_ranges

    for first in ("02", "02v2", "Episode 02v2"):
        assert list(episode_ranges(f"{prefix}{first}{separator}06 [Group]")) == [(2, 6, False)]


@pytest.mark.parametrize("season", ["S01", "(S01)", "[S01]", "(Season 1)", "[Season01]"])
@pytest.mark.parametrize("separator", ["\u2013 ", " -", "\u2013", " - ", " ~ "])
def test_season_prefix_cannot_consume_range_start(season, separator):
    from src.animez_labels import episode_ranges

    label = f"Example {season}{separator}02"
    assert list(episode_ranges(f"{label} [Group]")) == [None]
    for suffix in ("-04", " to 04", "~04", " \u2013 Ep04v2"):
        assert list(episode_ranges(f"{label}{suffix} [Group]")) == [(2, 4, False)]


@pytest.mark.parametrize("dash", ["-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212", "~", "\uff5e", "\u301c"])
@pytest.mark.parametrize("season", ["S01", "Season 1"])
def test_spaced_season_delimiter_preserves_range_but_not_ambiguous_single(season, dash):
    from src.animez_labels import episode_ranges

    label = f"Example {season} {dash} 02"
    assert list(episode_ranges(f"{label}-04 [Group]")) == [(2, 4, False)]
    assert list(episode_ranges(f"{label} [Group]")) == [None]
    assert list(episode_ranges(f"{label} {dash} 02-03 [Group]")) == [(2, 3, False)]


@pytest.mark.parametrize(
    "name",
    [
        "S01 - 02 to 03",
        "Season 1 - 02 - 03v2",
        "Seasons 1 - 2 - 02-03",
        "S01 - 02 ~ 03",
        "2nd Season \u2013 02-03",
        "Season - 1 - 02-03",
        "S01to02-03",
        "S01through02-03",
        "S01thru02-03",
        "(S01) to02-03",
        "Season 1to 02-03",
    ],
)
def test_spaced_season_delimiters_preserve_episode_ranges(name):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"Example {name} [Group]")) == [(2, 3, False)]


@pytest.mark.parametrize(
    "expression",
    [
        "Episodes: [02 to 04]",
        "Ep: (04)",
        "Episode: 04a",
        "Eps = 04",
        "E: ?04",
        "Season 1 - 2",
        "Seasons - 1 - 2",
        "S01 - 02",
        "Episodes: All",
        "Episodes: Complete",
        "Ep: TBA",
        "Ep. #?",
        "Eps#Pending",
        "Episodes:",
        "Episode - Special",
        "Episodes - [Complete]",
        "Episodes \u2014 Unknown",
        "Episodes All",
        "Eps Complete",
        "Episodes (All)",
        "Episodes [Complete]",
        "Episodes\uff1aAll",
        "Episode\uff1a(Special)",
        "Ep. [TBA]",
        "Eps ([Unknown])",
        "Episodes [???]",
        "[Episodes]",
        "Episode: 2.0",
        "Episode: 1920x1080",
        "Episodes Unreleased",
        "Episodes_All",
        "[Episodes_All]",
        "Ep_All",
        "Episode_TBA",
        "Episode Not Available",
        "Episode Not  Available",
        "Episode Not Yet Available",
        "Ep To Be Confirmed",
        "Ep Awaiting Further Details",
        "Episode Awaiting Further Details",
        "Episode Pending More Information",
        "Episode Unavailable Until Tomorrow",
        "Episode Missing From Catalog",
        "Episode Coming This Fall",
        "Episode Ongoing Release",
        "Episode\uff1aNot Yet Broadcast",
        "Episode_Of_Dawn",
        "Ep of Dawn",
        "Episode of Unknown Status",
        "[Episode of Dawn]",
        "Episodes Not Available",
        "Ep Coming Soon",
        "Episode To Be Announced",
        "Episode Full Series",
        "Ep All Episodes",
        "All Episodes",
        "Episodes Awaiting More Information",
        "Eps Status Not Provided",
        "[Episode Awaiting More Information]",
        "(Ep Awaiting More Information)",
        "[Episodes Not Yet Broadcast]",
        "(Episodes_Unknown_Status)",
        "[Episodes (Complete)]",
        "02-03 [Ep: TBD]",
        "[Episode - Special]",
    ],
)
def test_unresolved_episode_expression_overrides_narrow_catalog_bounds(native_job, expression):
    from src.slot_rules.trackers.animez import conflicts, evidence

    native_job.episode, native_job.tv_pack = "E04-E05", True
    row = evidence({"name": "Example", "title": f"Example {expression} [Group]", "episode_start": 2, "episode_end": 3})
    assert row["coverage_uncertain"]
    assert conflicts([row], native_job)[0]["needs_review"]


@pytest.mark.parametrize(
    "title",
    ["The Episode of Dawn", "Episode of Dawn", "Last Episode of Dawn", "Episodes in Time", "Interepisode: All", "Steps: Complete", "Deep: TBA", "Episodeology", "E: Special"],
)
def test_episode_words_in_titles_do_not_override_confirmed_bounds(title):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"{title} [Group]")) == []


@pytest.mark.parametrize("title", ["The Episode of Dawn", "Last Episode of Dawn", "Episode of Dawn", "Episodes in Time"])
def test_episode_words_in_titles_preserve_following_coverage(title):
    from src.animez_labels import episode_ranges

    assert list(episode_ranges(f"{title} - 02-03 [Group]")) == [(2, 3, False)]


@pytest.mark.parametrize(
    "metadata",
    [
        "480p 576p 720p 1080p 2160p 4K",
        "[1920x1080] [1280x720] [3840X2160]",
        "[1920\u00d71080] [1280 x 720] [3840 \u00d7 2160]",
        "[1920 \u00d7 1080p] [1280X720P] [1920x1080i]",
        "(2023-2024)",
        "1080p WEB-DL AAC2.0 H.264-Group",
        "H.264-Group [A1B2C3D4]",
        "x265-Reel4Z [1080p] [Dual Audio] [A1B2C3D4]",
        "H.264-Group 1080p AAC2.0 (BD) [A1B2C3D4]",
        "x265-MistQuills",
        "(BD 1080p)",
        "(BD 1080p FLAC 2ch)",
        "(BD 1080p 10 bit)",
        "(BD 1080i)",
        "[480i 1080i 8 bit 10 bit 12 bit 2ch 6ch 5.1ch FLAC2ch AAC5.1ch]",
        "[(1080p)]",
        "8-bit 10-bit 12-bit 8bit 10bit Hi10P Hi444PP",
        "H.264 H.265 H264 H265 x264 x265 AVC HEVC AV1 VC-1 MPEG-2 VP9",
        "AAC2.0 AAC 2.0 FLAC2.0 FLAC 2.0 FLAC5.1 DDP5.1 DD+5.1 DD5.1 AC3 EAC3",
        "Opus 2.0 DTS-HD MA 5.1 TrueHD 7.1 2.0 5.1 7.1",
        "HDR HDR10 HDR10+ DV DoVi HLG",
        "WEB-DL WEBRip BluRay Blu-Ray BDRip BDMV DVD DVDRip HDTV REMUX",
        "[A1B2C3D4] [12345678] (2026) [Dual Audio] [English Dubbed] [RAW] [Multi-Sub]",
        "[8-bit] [Hi444PP] [AV1] [DTS-HD MA 5.1] [AAC2.0] [HDR10+] [Blu-Ray]",
    ],
)
def test_metadata_does_not_hide_episode_continuations(metadata):
    from src.slot_rules.trackers.animez import evidence

    name = f"Example - 02-03 [Group] {metadata}"
    row = {"episode_start": 2, "episode_end": 3}
    assert not evidence({**row, "name": name}).get("coverage_uncertain")
    for extra in (" + 04", " + [Ep04]", " [Episodes.04-05]", " [04]", " [Group-E04]", " + ?"):
        assert evidence({**row, "name": name + extra})["coverage_uncertain"], extra


@pytest.mark.parametrize(
    "suffix",
    [
        " / 04",
        " & 04",
        "+04",
        " 04",
        " ~ ?",
        "v2 plus 04",
        " [~ 04]",
        "x04",
        "-04-06",
        " [Group] [Ep04]",
        " [1080p] + ?",
        " (2026) [RAW] / 04",
        " (1080p) + ?",
        " H.264-04",
        " x265-E04",
        " H.264-Group-E04",
        " H.264-Group-E04 [A1B2C3D4]",
        " H.264-Group [Ep04] [1080p]",
        " H.264 - 04v2",
    ],
)
def test_unparsed_episode_continuation_requires_review(native_job, suffix):
    from src.slot_rules.trackers.animez import conflicts

    native_job.episode, native_job.tv_pack = "E05-E06", True
    row = {"name": f"Example - 03{suffix}", "episode_start": 3, "episode_end": 3}
    assert conflicts([row], native_job)[0]["needs_review"]


@pytest.mark.parametrize("wrapper", ["\u3010\u3011", "\uff3b\uff3d", "\u300c\u300d", "\u300e\u300f", "\u3014\u3015", "\u3008\u3009", "\u300a\u300b", "\uff08\uff09"])
@pytest.mark.parametrize("delimiter", ["+", "\uff0b", "\uff06", "\uff0c", "\uff0d", "\uff5e", "\uff1a", "\u3001"])
def test_unicode_season_wrappers_and_delimiters(wrapper, delimiter):
    from src.animez_labels import season_labels

    tags = f"{wrapper[0]}BD 1080p{wrapper[1]}"
    assert list(season_labels(f"Example S01 {tags} {delimiter} 02", filename=False)) == [1, None]
    assert list(season_labels(f"Example 2nd Season {tags} - 01.mkv", filename=True)) == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize("season", ["S01", 1])
@pytest.mark.parametrize(
    "folder, filename",
    [
        ("Example", "Example.S02E0{}.mkv"),
        ("Example 2nd Season", "0{}.mkv"),
        ("Example", "Example 3rd Season - 0{}.mkv"),
        ("Example 2ndSeason", "0{}.mkv"),
        ("Example S1-S2 [Group]", "0{}.mkv"),
        ("Example Season 1 + 2 [1080p]", "0{}.mkv"),
        ("Example S01 & 02 [Group]", "0{}.mkv"),
        ("Example S01-02v2 [Group]", "0{}.mkv"),
        ("Example Season 1, 2 [1080p]", "0{}.mkv"),
        ("Example S01 [Group] + 02", "0{}.mkv"),
        ("Example S01 (1080p) + 02", "0{}.mkv"),
        ("Example S01 (BD 1080p) + 02", "0{}.mkv"),
        ("Example S01 \u3010BD 1080p\u3011 + 02", "0{}.mkv"),
        ("Example S01 \u3010BD 1080p\u3011\u300102", "0{}.mkv"),
        ("Example S01 \u3010BD 1080p\u3011\uff0b\uff33\uff10\uff12", "0{}.mkv"),
        ("Example \uff33\uff10\uff12 \u3010BD 1080p\u3011", "0{}.mkv"),
        ("Example S01 \uff08BD 1080p\uff09 + 02", "0{}.mkv"),
        ("Example S01 \u300e\uff08BD 1080p\uff09\u300f \uff0b \u301002\u3011", "0{}.mkv"),
        ("Example S01 (BD 1080p FLAC 2ch) + 02", "0{}.mkv"),
        ("Example S01 (BD 1080p 10 bit) + 02", "0{}.mkv"),
        ("Example S01 (BD 1080i) + 02", "0{}.mkv"),
        ("Example S01 (Future Format 987) [Unlisted 456] + [02]", "0{}.mkv"),
        ("Example S01 [(Future Format 987 [456])] & 02", "0{}.mkv"),
        ("Example S01 (Future Format [S02] 987)", "0{}.mkv"),
        ("Example S01 (Future Format 987) [+ 02]", "0{}.mkv"),
        ("Example S01 (Future Format 987) through 02", "0{}.mkv"),
        ("Example S01 (BD-1080p) + 02", "0{}.mkv"),
        ("Example S01 (BD, 1080p) + 02", "0{}.mkv"),
        ("Example S01 (BD\u20131080p) + 02", "0{}.mkv"),
        ("Example S01 (BD_1080p) + 02", "0{}.mkv"),
        ("Example S01 (BD 1080p Dual Audio) + 02", "0{}.mkv"),
        ("Example S01 [(BD_1080p) (Dual Audio)] + 02", "0{}.mkv"),
        ("Example S01 [BD 1920 \u00d7 1080p Dual Audio] + 02", "0{}.mkv"),
        ("Example (S01) + 02", "0{}.mkv"),
        ("Example (S01) [(BD, 1080p)] + 02", "0{}.mkv"),
        ("Example S01 ( [1080p] ) + 02", "0{}.mkv"),
        ("Example S01 [(BD 1080p)] + 02", "0{}.mkv"),
        ("Example S01 ((1080p)) + 02", "0{}.mkv"),
        ("Example S01 [BD] [1080p] to 02v3", "0{}.mkv"),
        ("Example S01, S02v2", "0{}.mkv"),
        ("Example S01, 02", "0{}.mkv"),
        ("Example S01v2 ~ 02v3", "0{}.mkv"),
        ("Example S02v2", "0{}.mkv"),
        ("Example [S01] [Group2] + [02]", "0{}.mkv"),
        ("Example S01to02", "0{}.mkv"),
    ],
)
async def test_wrong_season_complete_rejected_before_draft(job, native_job, native_tracker, native_catalog, animez_transport, season, folder, filename):
    _, requests, replies, _ = animez_transport
    native_job.unattended = True
    native_job.season, native_job.episode, native_job.tv_pack = season, "E01-E02", True
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    native_catalog["torrents"] = []
    replies["/search"] = httpx.Response(200, json=native_catalog)
    info = {key: value for key, value in INFO.items() if key != b"length"}
    info.update({b"name": folder.encode(), b"files": [{b"path": [filename.format(episode).encode()], b"length": 6} for episode in (1, 2)]})
    write(job / "BASE.torrent", info)
    preview = await native_tracker.get_payload_preview(native_job)
    assert "claimed season" in preview.find("name").note or any("claimed season" in check for check in native_job.animez_review["unresolved"])
    assert not await native_tracker.upload(native_job)
    assert "claimed season" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("source, override", [([], ["45"]), (["English"], [])])
async def test_subtitle_override_cannot_change_reviewed_raw_status(native_job, native_tracker, native_catalog, animez_transport, source, override):
    _, requests, replies, _ = animez_transport
    native_job.subtitle_languages = source
    native_job.manual_answers["animez.subtitles"] = override
    replies["/search"] = httpx.Response(200, json=native_catalog)
    preview = await native_tracker.get_payload_preview(native_job)
    assert ("[RAW]" in preview.name) == (not source)
    assert not await native_tracker.upload(native_job)
    assert "RAW" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert not any(req.url.path in {"/torrents/73/screenshots", "/torrents/73"} for req in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "audio, override, tag, valid",
    [
        (["English"], ["80"], "English Dubbed", False),
        (["Japanese", "English"], ["80"], "Dual Audio", False),
        (["Japanese", "English", "French"], ["80", "45"], "Multi Audio", False),
        (["Japanese"], ["45"], "", False),
        (["Japanese", "English"], ["45", "50"], "Dual Audio", False),
        (["English"], ["45"], "English Dubbed", True),
        (["Japanese", "English"], ["80", "45"], "Dual Audio", True),
        (["Japanese", "English", "French"], ["80", "45", "50"], "Multi Audio", True),
        (["Japanese"], ["80"], "", True),
    ],
)
@pytest.mark.parametrize("deferred", [False, True])
async def test_audio_override_respects_reviewed_tags_with_english_subs(native_job, native_tracker, native_catalog, animez_transport, audio, override, tag, valid, deferred):
    _, requests, replies, _ = animez_transport
    native_job.audio_languages, native_job.original_language = audio, "ja"
    native_job.manual_answers.update({"animez.languages": override, "animez.subtitles": ["45"]})
    replies["/search"] = httpx.Response(200, json=native_catalog)
    fields = EDITOR_FIELDS + SUBTITLE_FIELDS
    initial = EDITOR_FIELDS.split('<select name="languages')[0] if deferred else fields
    replies["/upload"] = httpx.Response(
        200,
        text=f'<form action="/torrents"><input name="_token" value="test"><input type="file" name="torrent">{initial}</form>',
    )
    replies["/torrents/73/edit"] = httpx.Response(200, text=f'<form method="post" action="/torrents/73"><input name="_token" value="edit">{fields}</form>')
    preview = await native_tracker.get_payload_preview(native_job)
    assert preview.name == "Example - 00 (2026) [Group]" + (f" [{tag}]" if tag else "")
    assert await native_tracker.upload(native_job) is valid
    if valid:
        publish = parse_qs(next(req.content.decode() for req in requests if req.url.path == "/torrents/73"))
        assert publish["name"] == [preview.name]
        assert publish["languages[]"] == override
        assert publish["subtitles[]"] == ["45"]
    else:
        assert "audio" in native_job.tracker_status["ANIMEZ"]["status_message"].lower()
        assert [req.url.path for req in requests if req.method == "POST"] == (["/torrents"] if deferred else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("audio, override, tags", [(["Japanese"], ["80"], "[RAW]"), (["Japanese", "French"], ["80", "50"], "[Multi Audio] [RAW]")])
async def test_matching_raw_language_selections_publish(native_job, native_tracker, native_catalog, animez_transport, audio, override, tags):
    _, requests, replies, _ = animez_transport
    native_job.original_language = "ja"
    native_job.audio_languages, native_job.subtitle_languages = audio, []
    native_job.manual_answers.update({"animez.languages": override, "animez.subtitles": []})
    replies["/search"] = httpx.Response(200, json=native_catalog)
    assert await native_tracker.upload(native_job)
    publish = parse_qs(next(req.content.decode() for req in requests if req.url.path == "/torrents/73"))
    assert publish["name"] == [f"Example - 00 (2026) [Group] {tags}"]
    assert publish["languages[]"] == override
    assert "subtitles[]" not in publish


@pytest.mark.asyncio
async def test_tv_pack_rejects_movie_override(job, native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_job.tv_pack, native_job.episode = True, "E01-E02"
    pack(job, 1, 2)
    native_catalog["animes"][0].update(status="finished", episode_count=2)
    native_job.answers["animez.format"] = "2"
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/upload"] = httpx.Response(
        200,
        text="""<form action="/torrents"><input type="file" name="torrent"><input name="_token" value="token">
        <select name="format"><option value="1">TV</option><option value="2">Movie</option></select></form>""",
    )
    assert not await native_tracker.upload(native_job)
    assert "format conflicts" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code, matching, wrong",
    [
        ("pt-PT", "Portuguese (Portugal)", "Portuguese (Brazil)"),
        ("pt-BR", "Portuguese (Brazil)", "Portuguese (Portugal)"),
        ("zh-Hans", "Chinese (Simplified)", "Chinese (Traditional)"),
        ("zh-Hant", "Chinese (Traditional)", "Chinese (Simplified)"),
        ("es-419", "Spanish (Latin America)", "Spanish (Spain)"),
        ("es-ES", "Spanish (Spain)", "Spanish (Latin America)"),
        ("fr-CA", "French (Canada)", "French (France)"),
        ("fr-FR", "French (France)", "French (Canada)"),
    ],
)
@pytest.mark.parametrize("subtitle", [False, True])
async def test_animez_regional_languages_require_exact_match(native_job, code, matching, wrong, subtitle):
    from src.trackers.AVISTAZ.animez import AnimeZUploadForm, _language_ids

    native_job.unattended = True
    native_job.audio_languages = native_job.subtitle_languages = [code]
    options = {"1": wrong}
    form = AnimeZUploadForm("token", {"subtitles" if subtitle else "languages": options})
    with pytest.raises(AnimeZUploadError, match="confirmed"):
        await _language_ids(native_job, form, subtitle=subtitle)
    options["2"] = matching
    assert await _language_ids(native_job, form, subtitle=subtitle) == ((2,), False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, override, controls",
    [
        ("post", "DELETE", ""),
        ("post", "DELETE", EDITOR_FIELDS),
        ("post", "POST", EDITOR_FIELDS),
        ("get", "PATCH", EDITOR_FIELDS),
        ("", "PATCH", EDITOR_FIELDS),
        ("post", "PATCH", '<select name="subtitles[]"></select>'),
        ("post", "PATCH", EDITOR_FIELDS.replace('name="resolution"', 'name="unrelated"')),
    ],
)
async def test_reject_non_editor_even_with_token_and_draft_flag(native_job, native_tracker, native_catalog, animez_transport, method, override, controls):
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/torrents/73/edit"] = httpx.Response(
        200,
        text=f"""<form method="{method}" action="/torrents/73"><input name="_token" value="token">
        <input name="_method" value="{override}"><input name="is_draft" value="1">{controls}<select name="subtitles[]"></select></form>""",
    )
    assert not await native_tracker.upload(native_job)
    assert requests[-1].url.path == "/torrents/73/edit"
    assert "authenticated editor" in native_job.tracker_status["ANIMEZ"]["status_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["BOOK", "GAME"])
async def test_pathed_torrent_comments_and_filebrowser_exclude_private_data(tmp_path, monkeypatch, category):
    from src.clients import Clients
    from src.manualpackage import ManualPackageManager
    from src.meta_file import write_meta_file

    meta = Meta(base_dir=str(tmp_path), uuid="Example", name="Example", title="Example", path="Example", category=category)
    release = tmp_path / "tmp" / meta.uuid
    release.mkdir(parents=True)
    canary = "fictional-private-marker"
    url = f"https://tracker.example/{canary}/announce"
    torrent = SimpleNamespace(
        name=meta.uuid, tracker=url, comment=f"Details https://example/torrents/123 ({url})", hash="hash", save_path="Downloads", size=42, category=category, num_complete=5
    )
    monkeypatch.setattr(qbittorrent, "_cached_tracker_url_patterns", {"example": ["tracker.example"]})
    matches = await Clients({})._process_torrent_matches([torrent], {}, [], qbittorrent.QbitAccess({}, proxy_url="https://proxy.example"), meta)
    assert matches == meta.torrent_comments and matches[0]["trackers"] == "tracker.example"
    assert canary not in json.dumps(meta.torrent_comments)
    assert "https://example/torrents/123" in matches[0]["comment"]
    meta.torrent_comments.append({"trackers": url})  # An earlier unsanitized job
    await write_meta_file(meta)
    assert canary not in (release / "meta.json").read_text()
    for name in ("meta.json", "meta.json.bak", ".meta-partial.json", "upload_1.log", "upload.log.1", "nested/Meta.JSON"):
        path = release / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(url)
    (release / "public.txt").write_text("public")
    share = tmp_path / "tmp" / "manual_packages" / meta.uuid
    share.mkdir(parents=True)
    (share / "meta.json").write_text(url)
    manager = ManualPackageManager({"DEFAULT": {}, "TRACKERS": {"MANUAL": {"filebrowser": "https://files.example"}}})
    assert await manager.package(meta) == "https://files.example/tmp/manual_packages/Example"
    assert (share / "public.txt").read_text() == "public"
    for archive in (release / "Example.tar", share / "Example.tar"):
        with tarfile.open(archive) as handle:
            assert {item.name for item in handle if item.isfile()} == {"./public.txt", "./GENERIC_INFO.txt"}
        assert canary.encode() not in archive.read_bytes()
    assert {path.name for path in share.rglob("*") if path.is_file()} == {"public.txt", "GENERIC_INFO.txt", "Example.tar"}
    assert canary in (release / "meta.json").read_text()


@pytest.mark.parametrize("wrapper", ["()", "[]", "{}", "<>", "''", '""', " ,", " ."])
@pytest.mark.parametrize("path", ["announce/{secret}", "{secret}/announce", "{secret}/announce.php", "announce?key={secret}"])
def test_punctuation_cannot_expose_announce_paths(wrapper, path, caplog):
    canary = "synthetic-private-marker"
    url = f"https://tracker.example/{path.format(secret=canary)}"
    message = f"{wrapper[0]}{url}{wrapper[1]}"
    logger.info("Tracker %s", message)
    assert canary not in caplog.text
    assert canary not in Redaction.redact_value(message)
    assert "tracker.example" in caplog.text


@pytest.mark.parametrize("closing", ["[/red]", "[/bold yellow]", "`", "|", "*", "**", "_", "__", "~~", ")"])
@pytest.mark.parametrize("path", ["announce/{secret}", "{secret}/announce", "{secret}/announce.php"])
def test_announce_redaction_preserves_formatting(closing, path, caplog):
    canary = "synthetic_private*opaque~marker"
    opening = "(" if closing == ")" else closing.replace("[/", "[")
    message = f"{opening}https://tracker.example/{path.format(secret=canary)}{closing} next"
    expected = f"{opening}https://tracker.example/[REDACTED]{closing} next"
    logger.info("Tracker %s", message)
    assert caplog.records[-1].getMessage() == f"Tracker {expected}"
    assert redact_announces(message) == expected
    assert Redaction.redact_value(message) == expected
    assert render(caplog.records[-1].getMessage()).plain == render(f"Tracker {expected}").plain


@pytest.mark.parametrize("path", ["synthetic_marker/announce", "announce/synthetic_marker", "synthetic_marker/announce.php", "announce?passkey=synthetic_marker"])
def test_announce_redaction_preserves_adjacent_rich_tags(path, caplog):
    message = f"[red]https://tracker.example/{path}[bold]![/bold][/red]"
    expected = "[red]https://tracker.example/[REDACTED][bold]![/bold][/red]"
    logger.info("%s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == caplog.records[-1].getMessage() == expected
    rendered = render(caplog.records[-1].getMessage())
    assert rendered.plain == "https://tracker.example/[REDACTED]!"
    assert any(span.style == "bold" and rendered.plain[span.start : span.end] == "!" for span in rendered.spans)


@pytest.mark.parametrize(
    "url, safe",
    [
        ("/announce?passkey=synthetic_marker", "/announce?passkey=[REDACTED]"),
        ("http://tracker.example/announce/synthetic_marker", "http://tracker.example/[REDACTED]"),
        ("udp://[::1]:80/synthetic_marker/announce", "udp://[::1]:80/[REDACTED]"),
    ],
)
def test_announce_redaction_handles_url_forms(url, safe, caplog):
    message = f"[red]{url}[bold]![/bold][/red]"
    logger.info("%s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == caplog.records[-1].getMessage() == f"[red]{safe}[bold]![/bold][/red]"
    assert render(caplog.records[-1].getMessage()).plain == f"{safe}!"


@pytest.mark.parametrize("endpoint", ["announce", "announce.php"])
@pytest.mark.parametrize(
    "suffix, trailing",
    [
        ("#section", ""),
        ("#synthetic_marker!", "!"),
        ("...", "..."),
        ("!!", "!!"),
        ("...: next", "...: next"),
        ("\u2026", "\u2026"),
        ("\u3002", "\u3002"),
        ("\uff01 next", "\uff01 next"),
        ("#section\u2026", "\u2026"),
        ("/synthetic_marker\uff1f", "\uff1f"),
    ],
)
def test_announce_fragments_and_sentence_punctuation(endpoint, suffix, trailing, caplog):
    message = f"https://tracker.example/synthetic_marker/{endpoint}{suffix}"
    expected = f"https://tracker.example/[REDACTED]{trailing}"
    logger.info("%s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == caplog.records[-1].getMessage() == expected
    assert render(expected).plain == expected


@pytest.mark.parametrize(
    "target, safe",
    [
        ("https://tracker.example/synthetic_marker/announce#section", "https://tracker.example/REDACTED"),
        ("https://tracker.example/synthetic_marker/announce...", "https://tracker.example/REDACTED..."),
        ("https://tracker.example/synthetic_marker/announce\u2026", "https://tracker.example/REDACTED\u2026"),
        ("https://tracker.example/announce/synthetic_marker", "https://tracker.example/REDACTED"),
        ("https://tracker.example/announce?passkey=synthetic_marker", "https://tracker.example/REDACTED"),
        ("https://tracker.example/details?id=1&token=synthetic_marker", "https://tracker.example/details?id=1&token=REDACTED"),
        ("/announce?passkey=synthetic_marker", "/announce?passkey=REDACTED"),
        ("/synthetic_marker/announce", "/REDACTED"),
        ("/announce/synthetic_marker", "/REDACTED"),
        ("https://docs.example/src/announce.py:17", "https://docs.example/src/announce.py:17"),
        ("src/announce_url.py:17", "src/announce_url.py:17"),
    ],
)
@pytest.mark.parametrize("style, close", [("link=", "/link"), ("link ", "/"), ("bold link ", "/"), ("bold red link=", "/"), ("red underline link ", "/")])
def test_rich_link_redaction_preserves_link_target_and_visible_text(target, safe, style, close, caplog):
    message = f"[{style}{target}]Tracker[{close}]"
    expected = f"[{style}{safe}]Tracker[{close}]"
    logger.info("%s", message)
    for result in (redact_announces(message), Redaction.redact_value(message), caplog.records[-1].getMessage()):
        assert result == expected
        assert redact_announces(result) == result
        rendered = render(result)
        assert rendered.plain == "Tracker"
        assert any("link " in span.style for span in rendered.spans)
        assert rendered.spans == render(expected).spans
        if style == "link=":
            assert any(span.style == f"link {safe}" for span in rendered.spans)


def test_rich_link_redaction_is_scoped_to_each_link_target(caplog):
    url = "https://tracker.example/announce/synthetic_marker"
    message = f"[red][link={url}]{url}[/link] [link=/details?key=synthetic_marker]More[/link][bold]![/bold][/red]"
    expected = "[red][link=https://tracker.example/REDACTED]https://tracker.example/[REDACTED][/link] [link=/details?key=REDACTED]More[/link][bold]![/bold][/red]"
    logger.info("%s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == caplog.records[-1].getMessage() == expected
    assert render(expected).plain == "https://tracker.example/[REDACTED] More!"


@pytest.mark.parametrize("path", ["announce/synthetic_marker", "synthetic_marker/announce", "synthetic_marker/announce.php", "prefix/synthetic_marker/announce.php?x=1"])
@pytest.mark.parametrize("wrapper", ["{}", "GET {} HTTP/1.1", "'{}'", '"{}"', "({})", "path={}", "|{}|", "*{}*", "`{}`", ",{},", ";{};", "[red]{}[bold]![/bold][/red]"])
def test_standalone_announce_paths_are_redacted(path, wrapper, caplog):
    message = wrapper.format(f"/{path}")
    expected = wrapper.format("/[REDACTED]")
    logger.info("%s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == caplog.records[-1].getMessage() == expected
    assert render(caplog.records[-1].getMessage()).plain == render(expected).plain


@pytest.mark.parametrize("prefix", ["src/", "/src/", "https://docs.example/", "https://docs.example/src/"])
@pytest.mark.parametrize("suffix", ["_url.py:17", ".py:17", ".js", ".ts", ".md", ".txt", ".json", ".html", ".php.js", ".php_url", "_url", "ment", "[0]"])
def test_announce_redaction_preserves_source_paths(prefix, suffix, caplog):
    message = f"{prefix}announce{suffix}"
    logger.info("Tracker %s", message)
    assert redact_announces(message) == Redaction.redact_value(message) == message
    assert caplog.records[-1].getMessage() == render(caplog.records[-1].getMessage()).plain == f"Tracker {message}"


def test_announce_redaction_keeps_adjacent_table_cells(caplog):
    message = "|https://tracker.example/announce/private_marker|active|"
    expected = "|https://tracker.example/[REDACTED]|active|"
    logger.info("Tracker %s", message)
    assert caplog.records[-1].getMessage() == f"Tracker {expected}"
    assert redact_announces(message) == expected


@pytest.mark.asyncio
async def test_bad_cookie_after_automatic_login_is_private(tmp_path, monkeypatch, caplog, recwarn, capsys):
    from scripts import update_exoticaz_tags

    canary = "synthetic-cookie-marker"
    cookies = tmp_path / "cookies.txt"
    monkeypatch.setattr("src.cookie_auth.find_cookie_file", lambda *_args: str(cookies))

    async def login(*_args):
        cookies.write_text("# Netscape HTTP Cookie File\nbad-line-" + canary + "\n")
        return True

    validator = CookieValidator({})
    monkeypatch.setattr(validator, "ar_login", login)
    assert await validator.load_session_cookies(Meta(), "ALPHARATIO") is None
    assert "Netscape" in caplog.text and canary not in caplog.text
    monkeypatch.setattr(sys, "argv", ["update_exoticaz_tags.py", "--cookies", str(cookies)])
    assert update_exoticaz_tags.main() == 1
    assert canary not in capsys.readouterr().err
    assert all(canary not in str(warning.message) for warning in recwarn)


@pytest.mark.asyncio
async def test_explicit_subtitle_conflict_on_upload_form_stops_before_draft(native_job, native_tracker, native_catalog, animez_transport):
    _, requests, replies, _ = animez_transport
    native_job.subtitle_languages = []
    native_job.answers["animez.subtitles"] = "45"
    replies["/search"] = httpx.Response(200, json=native_catalog)
    replies["/upload"] = httpx.Response(
        200,
        text=f"""<form action="/torrents"><input name="_token" value="test"><input type="file" name="torrent">
        {EDITOR_FIELDS}<select name="subtitles[]"><option value="45">English</option></select></form>""",
    )
    assert not await native_tracker.upload(native_job)
    assert "RAW" in native_job.tracker_status["ANIMEZ"]["status_message"]
    assert all(request.method == "GET" for request in requests)


@pytest.mark.asyncio
async def test_movie_cannot_be_published_as_tv(job, animez_transport):
    transport, requests, _, _ = animez_transport
    update(job, category="MOVIE", episode="", season="")
    async with httpx.AsyncClient(transport=transport) as session:
        with pytest.raises(AnimeZUploadError, match="format conflicts"):
            await AnimeZ(session).upload(
                job, {**UPLOAD_SELECTION, "format_name": "MOVIE"}, replace(UPLOAD_FIELDS, format_value="TV", collection_type="complete"), announce=TEST_ANNOUNCE
            )
    assert all(request.method == "GET" for request in requests)


@pytest.mark.parametrize("folder", ["Example.Season.02", "Example 2nd Season", "Example 3rd Season", "Example 4th Season", "Example S2", "Example S02", "Example Season 2"])
def test_complete_pack_rejects_conflicting_season_folder(job, folder):
    update(job, season="S01", tv_pack=True, episode="E01-E02")
    pack(job, 1, 2)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    info[b"name"] = folder.encode()
    write(job / "BASE.torrent", info)
    with pytest.raises(ValueError, match="claimed season"):
        prepare(job, **RECORD, complete=True, episode_count=2)


def test_mixed_folder_and_file_seasons_are_rejected(job):
    update(job, season="S01", tv_pack=True, episode="E01-E02")
    pack(job, 1, 2)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    info[b"name"] = b"Example 1st Season"
    for item in info[b"files"]:
        item[b"path"].insert(0, b"2nd Season")
    write(job / "BASE.torrent", info)
    with pytest.raises(ValueError, match="claimed season"):
        prepare(job, **RECORD, complete=True, episode_count=2)


def test_inner_folder_does_not_get_filename_episode_exception(job):
    update(job, season="S01", tv_pack=True, episode="E01-E02")
    pack(job, 1, 2)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    for item in info[b"files"]:
        item[b"path"].insert(0, b"1st Season [Group] - 02v3")
    write(job / "BASE.torrent", info)
    review = prepare(job, **RECORD, complete=True, episode_count=2, airing="finished")
    assert any("claimed season" in check for check in review["unresolved"])


@pytest.mark.parametrize("folder", ["Example Final Season", "Example Season 1-2", "Example Season 1 - 2", "Example Season - 01", "Example Season 1 - 2 [Group]"])
def test_ambiguous_season_folder_requires_review(job, folder):
    update(job, season="S01", tv_pack=True, episode="E01-E02")
    pack(job, 1, 2)
    info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
    info[b"name"] = folder.encode()
    write(job / "BASE.torrent", info)
    review = prepare(job, **RECORD, complete=True, episode_count=2, airing="finished")
    assert any("season" in check for check in review["unresolved"])


@pytest.mark.asyncio
async def test_concurrent_manifest_write_does_not_abort_animez_upload(
    job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any
):
    """Unrelated screenshot manifest writes from concurrent trackers must not fail AnimeZ upload."""
    _, _, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    original_upload_form = AnimeZ.upload_form

    async def concurrent_tracker_upload_form(self: AnimeZ):
        # Simulate another concurrent tracker registering extra screenshots while ANIMEZ fetches the form.
        extra = job / "screenshots" / "extra_pack_frame.png"
        Image.new("RGB", (1920, 1080), (99, 88, 77)).save(extra)
        screenshot_manifest.register(job.parent.parent, job.name, [extra], "episode_01")
        return await original_upload_form(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(AnimeZ, "upload_form", concurrent_tracker_upload_form)
        assert await native_tracker.upload(native_job) is True
    assert native_job.tracker_status["ANIMEZ"]["workflow_state"] == "finalized_verified"


@pytest.mark.asyncio
async def test_modified_torrent_still_blocks_animez_upload(job: Path, native_job: Meta, native_tracker: AnimeZTracker, native_catalog: dict[str, Any], animez_transport: Any):
    """A genuine change to the reviewed base torrent must still abort upload before draft creation."""
    _, requests, replies, _ = animez_transport
    replies["/search"] = httpx.Response(200, json=native_catalog)
    original_upload_form = AnimeZ.upload_form

    async def mutate_torrent_during_form(self: AnimeZ):
        info = bencodepy.decode((job / "BASE.torrent").read_bytes())[b"info"]
        info[b"name"] = b"Different.Episode.02.mkv"
        write(job / "BASE.torrent", info)
        return await original_upload_form(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(AnimeZ, "upload_form", mutate_torrent_during_form)
        assert await native_tracker.upload(native_job) is False
    assert "release files changed" in native_job.tracker_status["ANIMEZ"]["status_message"].lower()
    assert not any(req.method == "POST" for req in requests)


def test_commentary_audio_excluded_from_bitrate_and_dual_audio(job: Path, native_job: Meta, native_tracker: AnimeZTracker):
    """Low-bitrate commentary audio must not fail the 128 kb/s rule or count toward [Dual Audio]."""
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nComplete name : Example.mkv\n\n"
        "Video\nFormat : HEVC\nBit depth : 10 bits\n\n"
        "Audio #1\nFormat : FLAC\nBit rate : 640 kb/s\nLanguage : Japanese\n\n"
        "Audio #2\nFormat : AAC\nBit rate : 96.0 kb/s\nLanguage : English\nTitle : Staff Commentary\n\n"
        "Text\nLanguage : English\n",
        encoding="utf-8",
    )
    native_job.type = "ENCODE"
    native_job.audio_languages = ["Japanese", "English"]
    native_job.subtitle_languages = ["English"]
    native_job.original_language = "ja"

    assert native_tracker.get_additional_checks(native_job) is True
    review = prepare(job, **RECORD, meta=native_job, preview=True)
    assert "[Dual Audio]" not in review["name"]
    assert "[RAW]" not in review["name"]


def test_low_bitrate_main_audio_skips_animez_in_additional_checks(job: Path, native_job: Meta, native_tracker: AnimeZTracker):
    """Non-commentary audio below 128 kb/s on non-WEB-DL must skip AnimeZ cleanly via TrackerRuleError."""
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nComplete name : Example.mkv\n\n"
        "Video\nFormat : HEVC\nBit depth : 10 bits\n\n"
        "Audio\nFormat : AAC\nBit rate : 96.0 kb/s\nLanguage : Japanese\n\n"
        "Text\nLanguage : English\n",
        encoding="utf-8",
    )
    native_job.type = "ENCODE"
    with pytest.raises(TrackerRuleError, match="128 kb/s"):
        native_tracker.get_additional_checks(native_job)


@pytest.mark.asyncio
async def test_radio_and_dynamic_collection_type_do_not_prompt(job: Path, native_job: Meta, native_tracker: AnimeZTracker):
    """Radio-button or JS-populated collection_type controls must resolve automatically without prompting."""
    from bs4 import BeautifulSoup

    from src.trackers.AVISTAZ.animez import _parse_form

    html = (
        '<form action="/torrents/73" method="post">'
        '<input type="hidden" name="_token" value="tok">'
        '<input type="hidden" name="_method" value="PATCH">'
        '<select name="format"><option value="TV">TV</option></select>'
        '<select name="resolution"><option value="1080p">1080p</option></select>'
        '<select name="rip_type"><option value="WEB-DL">WEB-DL</option></select>'
        '<label><input type="radio" name="collection_type" value="single"> Single</label>'
        '<label><input type="radio" name="collection_type" value="batch"> Batch</label>'
        '<label><input type="radio" name="collection_type" value="complete"> Complete</label>'
        '<select name="languages[]"><option value="1">Japanese</option></select>'
        '<select name="subtitles[]"><option value="2">English</option></select>'
        "</form>"
    )
    form = _parse_form(BeautifulSoup(html, "html.parser").find("form"), "tok")
    assert form.options["collection_type"] == {"single": "Single", "batch": "Batch", "complete": "Complete"}

    # Even if collection_type is an empty JS-populated input/select on the editor, known wire values resolve automatically.
    js_html = (
        '<form action="/torrents/73" method="post">'
        '<input type="hidden" name="_token" value="tok">'
        '<input type="hidden" name="_method" value="PATCH">'
        '<select name="format"><option value="TV">TV</option></select>'
        '<select name="resolution"><option value="1080p">1080p</option></select>'
        '<select name="rip_type"><option value="WEB-DL">WEB-DL</option></select>'
        '<input type="hidden" name="collection_type" value="">'
        '<select name="languages[]"><option value="1">Japanese</option></select>'
        '<select name="subtitles[]"><option value="2">English</option></select>'
        "</form>"
    )
    js_form = _parse_form(BeautifulSoup(js_html, "html.parser").find("form"), "tok")
    review = prepare(job, **RECORD, meta=native_job, preview=True)
    native_job.unattended = True
    fields = await native_tracker._fields(native_job, review, js_form)
    assert fields.collection_type == "single"


def test_dual_audio_encode_does_not_prompt_for_remux_track_limits(job: Path, native_job: Meta):
    """Standard dual-audio encodes and multi-track remuxes need no routine eligibility prompt."""
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(
        "General\nComplete name : Example.mkv\n\n"
        "Video\nFormat : HEVC\nBit depth : 10 bits\n\n"
        "Audio #1\nFormat : FLAC\nBit rate : 640 kb/s\nLanguage : Japanese\n\n"
        "Audio #2\nFormat : FLAC\nBit rate : 640 kb/s\nLanguage : English\n\n"
        "Audio #3\nFormat : FLAC\nBit rate : 640 kb/s\nLanguage : French\n\n"
        "Text\nLanguage : English\n",
        encoding="utf-8",
    )
    native_job.type = "REMUX"
    native_job.audio_languages = ["Japanese", "English", "French"]
    native_job.subtitle_languages = ["English"]
    native_job.original_language = "ja"

    review = prepare(job, **RECORD, meta=native_job, preview=True)
    assert "[Multi Audio]" in review["name"]
    assert review["unresolved"] == []
