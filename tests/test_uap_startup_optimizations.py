"""Tests for UAP startup lazy imports, parallel image-host checks, and binary setup."""

# ruff: noqa: S101

import asyncio
import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock, Mock

import pytest

import upload
from src import webui_events
from src.meta import Meta
from src.temp_paths import screenshots_dir

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_dupe_checking_defers_hawkeuno_import_and_supports_lazy_attr():
    code = (
        "import sys, src.dupe_checking as dc; "
        "assert 'src.trackers.UNIT3D.hawkeuno' not in sys.modules; "
        "cls = dc.HawkeUno; "
        "assert cls.__name__ == 'HawkeUno'; "
        "assert 'src.trackers.UNIT3D.hawkeuno' in sys.modules"
    )
    res = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_upload_lazy_getattr_and_monkeypatch_compatibility(monkeypatch):
    # Accessing a lazy symbol via getattr resolves and caches it cleanly.
    prep_cls = upload.Prep
    assert prep_cls.__name__ == "Prep"

    sentinel = object()
    monkeypatch.setattr(upload, "ComparisonManager", sentinel)
    assert upload.ComparisonManager is sentinel
    assert upload._lazy("ComparisonManager") is sentinel


@pytest.mark.asyncio
async def test_process_meta_screens_reuses_tracker_instances_and_checks_image_hosts_in_parallel(tmp_path, monkeypatch):
    import aiofiles

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="parallel-host-check",
        path=str(tmp_path / "Example.Movie.2024.1080p.WEB-DL.H.264-GROUP.mkv"),
        title="Example Movie",
        category="MOVIE",
        trackers=["BEYONDHD", "DIGITALCORE"],
        screens=2,
        cutoff=2,
        debug=False,
        unattended=True,
        nohash=True,
        image_list=[],
    )
    screenshots_dir(tmp_path, meta.uuid).mkdir(parents=True, exist_ok=True)
    (screenshots_dir(tmp_path, meta.uuid) / "screen1.png").write_bytes(b"png")

    instantiations: dict[str, int] = {"BEYONDHD": 0, "DIGITALCORE": 0}

    def make_tracker_cls(name: str):
        class _FakeTracker:
            approved_image_hosts: ClassVar[list[str]] = ["ptscreens"]

            def __init__(self, config):
                instantiations[name] += 1
                self.tracker = name
                self.config = config

        return _FakeTracker

    def fake_upload_screens(*_args, **_kwargs):
        meta.image_list = [
            {"img_url": "https://ptscreens.com/1.png", "raw_url": "https://ptscreens.com/1.png", "web_url": "https://ptscreens.com/1"},
            {"img_url": "https://ptscreens.com/2.png", "raw_url": "https://ptscreens.com/2.png", "web_url": "https://ptscreens.com/2"},
        ]

    in_flight = 0
    max_in_flight = 0
    seen_trackers: list[str] = []

    async def fake_check_image_hosts(_meta, tracker_instance):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        seen_trackers.append(tracker_instance.tracker)
        await asyncio.sleep(0.05)
        in_flight -= 1

    monkeypatch.setattr(upload, "aiofiles", aiofiles, raising=False)
    monkeypatch.setattr(upload, "config", {"DEFAULT": {"img_host_1": "ptscreens", "min_successful_image_uploads": 1}, "TRACKERS": {"BEYONDHD": {}, "DIGITALCORE": {}}})
    monkeypatch.setattr(upload, "tracker_class_map", {"BEYONDHD": make_tracker_cls("BEYONDHD"), "DIGITALCORE": make_tracker_cls("DIGITALCORE")})
    monkeypatch.setattr(upload, "check_tracker_image_hosts", fake_check_image_hosts)
    monkeypatch.setattr(upload, "takescreens_manager", SimpleNamespace(screenshots=AsyncMock()))
    monkeypatch.setattr(upload, "uploadscreens_manager", SimpleNamespace(upload_screens=AsyncMock(side_effect=fake_upload_screens)))
    monkeypatch.setattr(upload, "write_meta_file", AsyncMock())
    monkeypatch.setattr(upload.cleanup_manager, "reset_terminal", Mock())

    ok = await upload._process_meta_screens(meta, meta.path, "Example.Movie.mkv", "", None, str(tmp_path))
    assert ok is True
    assert set(seen_trackers) == {"BEYONDHD", "DIGITALCORE"}
    # Each tracker should be instantiated only once (reused from smart host selection).
    assert instantiations == {"BEYONDHD": 1, "DIGITALCORE": 1}
    # Both tracker image host checks must overlap concurrently via asyncio.gather.
    assert max_in_flight == 2


@pytest.mark.asyncio
async def test_do_the_thing_skips_mkbrr_when_disabled_and_skips_redundant_reload(tmp_path, monkeypatch):
    from bin.get_mediainfo import MediaInfoBinaryManager
    from src import stats
    from src.queuemanage import QueueManager

    media_file = tmp_path / "Sample.2024.1080p.WEB-DL.mkv"
    media_file.touch()

    fake_config = {"DEFAULT": {"sanitize_meta": True, "mkbrr": False}, "TRACKERS": {}}
    reload_mock = Mock()
    mkbrr_mock = AsyncMock(return_value="/fake/mkbrr")

    monkeypatch.setattr(sys, "argv", ["upload.py", str(media_file)])
    # do_the_thing registers module-global Web UI listeners; isolate them so later tests start clean.
    monkeypatch.setattr(webui_events, "_listeners", [])
    monkeypatch.setattr(webui_events, "_detail_listeners", [])
    monkeypatch.setattr(importlib, "reload", reload_mock)
    monkeypatch.setattr(upload, "config", fake_config)
    monkeypatch.setattr(upload, "_initial_config", fake_config)
    monkeypatch.setattr(upload, "_config_loaded_once", False)
    monkeypatch.setattr(upload, "_is_webui_mode", False)
    monkeypatch.setattr(upload, "load_heavy_globals", Mock())
    monkeypatch.setattr(upload, "update_notification", AsyncMock(return_value=None))
    monkeypatch.setattr("src.prowlarr.configured_prowlarr", lambda _config: None)
    monkeypatch.setattr("src.configvalidator.validate_config", lambda *_args: (True, [], []))
    monkeypatch.setattr(upload, "configured_binary", lambda *_args: True)
    monkeypatch.setattr(MediaInfoBinaryManager, "ensure_mediainfo_binary", AsyncMock())
    monkeypatch.setattr(upload, "get_mkbrr_path", mkbrr_mock)
    monkeypatch.setattr(upload, "parser", SimpleNamespace(parse=lambda _args, m: (setattr(m, "path", str(media_file)) or m, None, None)))
    monkeypatch.setattr(QueueManager, "handle_queue", AsyncMock(return_value=([], None)))
    monkeypatch.setattr(upload, "cleanup_manager", SimpleNamespace(cleanup=AsyncMock(), reset_terminal=Mock()))
    monkeypatch.setattr(upload, "cancel_and_drain_early_artifact_tasks", AsyncMock())
    for name in ("configure_stats", "set_stats_context"):
        monkeypatch.setattr(stats, name, Mock())
    for name in ("record_event_async", "record_release_profile_async"):
        monkeypatch.setattr(stats, name, AsyncMock())

    await upload.do_the_thing(str(tmp_path))

    # Fresh CLI run should skip redundant importlib.reload and skip get_mkbrr_path when mkbrr is disabled.
    reload_mock.assert_not_called()
    mkbrr_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_mkbrr_lazily_provisioned_when_enabled_after_startup(tmp_path, monkeypatch):
    from bin.get_mkbrr import MkbrrBinaryManager
    from src import torrentcreate
    from src.torrentcreate import TorrentCreator

    media_file = tmp_path / "Sample.2024.1080p.WEB-DL.mkv"
    media_file.write_bytes(b"fake-media-bytes")

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="lazy-mkbrr",
        path=str(media_file),
        filelist=[str(media_file)],
        category="MOVIE",
        mkbrr=False,
    )
    # Startup skipped mkbrr setup, so no binary exists yet; later editargs/user-args enables mkbrr.
    meta.mkbrr = True

    provisioned_binary = tmp_path / "bin" / "mkbrr" / "mkbrr"
    ensure_calls: list[str] = []
    popen_cmds: list[list[str]] = []

    async def fake_ensure_mkbrr(base_dir):
        ensure_calls.append(str(base_dir))
        provisioned_binary.parent.mkdir(parents=True, exist_ok=True)
        provisioned_binary.write_bytes(b"fake-mkbrr")
        return str(provisioned_binary)

    class _FakePopen:
        def __init__(self, cmd, **_kwargs):
            popen_cmds.append(list(cmd))
            out_idx = cmd.index("-o") + 1
            out_path = Path(cmd[out_idx])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"d8:announce0:4:infod6:lengthi16e4:name10:sample.mkv12:piece lengthi16384e6:pieces20:01234567890123456789ee")
            self.stdout = iter([])

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(torrentcreate, "configured_binary", lambda _name: None)
    monkeypatch.setattr(MkbrrBinaryManager, "find_existing_binary", staticmethod(lambda _dir, _version=None: None))
    monkeypatch.setattr(MkbrrBinaryManager, "ensure_mkbrr_binary", staticmethod(fake_ensure_mkbrr))
    monkeypatch.setattr(torrentcreate.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(torrentcreate, "record_event_async", AsyncMock())

    # Sync lookup would raise FileNotFoundError because startup skipped provisioning.
    with pytest.raises(FileNotFoundError):
        TorrentCreator.get_mkbrr_path(meta)

    # create_torrent lazily provisions mkbrr on demand instead of failing with FileNotFoundError.
    created = await TorrentCreator.create_torrent(meta, media_file, "TRACKER")
    assert Path(str(created)).is_file()
    assert meta.mkbrr is True
    assert ensure_calls == [str(tmp_path)]
    assert popen_cmds and popen_cmds[0][0] == str(provisioned_binary)
