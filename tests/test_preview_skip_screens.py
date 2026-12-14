# ruff: noqa: S101
"""The upload preview skips screenshot capture without zeroing the screenshot count.

The preview used to pass ``--screens 0``, so tracker rules that require a minimum
number of screenshots (OnlyEncodes needs three) rejected a release they accept in
a real upload. ``--skip-screens`` skips capture and keeps the configured count.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import aiofiles
import pytest

import src.takescreens as takescreens
import upload
from src.args import Args
from src.meta import Meta
from src.takescreens import TakeScreensManager
from src.trackers.UNIT3D.onlyencodes import OnlyEncodes

PREVIEW_ARGS = ["--debug", "--skip-screens", "--skip-imagehost-upload", "--no-seed", "--nohash"]


def _parse(tmp_path: Path, argv: list[str], screens: int = 6) -> Meta:
    release = tmp_path / "Example.Movie.2020.1080p.BluRay.x264-GROUP.mkv"
    release.write_bytes(b"")
    meta, _, _ = Args({"DEFAULT": {"screens": screens}}).parse([str(release), *argv], Meta())
    return meta


def test_skip_screens_keeps_the_configured_count(tmp_path: Path) -> None:
    meta = _parse(tmp_path, PREVIEW_ARGS)

    assert meta.skip_screens is True
    assert meta.screens == 6


def test_skip_screens_keeps_an_explicit_count(tmp_path: Path) -> None:
    meta = _parse(tmp_path, ["--screens", "4", *PREVIEW_ARGS])

    assert meta.skip_screens is True
    assert meta.screens == 4


def test_skip_screens_defaults_off(tmp_path: Path) -> None:
    assert _parse(tmp_path, []).skip_screens is False


def _onlyencodes(monkeypatch: pytest.MonkeyPatch) -> OnlyEncodes:
    tracker = OnlyEncodes({"DEFAULT": {}, "TRACKERS": {"ONLYENCODES": {}}})
    monkeypatch.setattr(tracker.common, "check_adult_media_allowed", AsyncMock(return_value=True))
    monkeypatch.setattr(tracker.common, "check_language_requirements", AsyncMock(return_value=True))
    return tracker


def test_onlyencodes_minimum_screenshot_rule_passes_in_preview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _parse(tmp_path, PREVIEW_ARGS)
    meta.is_disc = ""

    assert asyncio.run(_onlyencodes(monkeypatch).get_additional_checks(meta)) is True


def test_onlyencodes_still_rejects_a_zero_screenshot_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _parse(tmp_path, ["--screens", "0"])
    meta.is_disc = ""

    assert asyncio.run(_onlyencodes(monkeypatch).get_additional_checks(meta)) is False


def _forbid_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    async def capture(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("screenshot capture must be skipped")

    for name in ("screenshots", "disc_screenshots", "dvd_screenshots", "xxx_contact_sheets", "generate_ebook_screenshots"):
        monkeypatch.setattr(takescreens, name, capture)


def test_capture_entry_points_skip_without_touching_the_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_capture(monkeypatch)
    manager = TakeScreensManager({"DEFAULT": {}})
    meta = Meta(base_dir=str(tmp_path), uuid="release", screens=6, skip_screens=True)

    async def run() -> None:
        assert await manager.screenshots("video.mkv", "video", "release", str(tmp_path), meta) == []
        assert await manager.disc_screenshots(meta, "disc", {}, "release", str(tmp_path), False, [], False) == []
        assert await manager.dvd_screenshots(meta, 0) is None
        assert await manager.xxx_contact_sheets(["video.mkv"], "release", str(tmp_path), meta) == []
        assert await manager.ebook_page_screenshots("book.epub", "book", "release", str(tmp_path), meta) == []

    asyncio.run(run())
    assert meta.screens == 6


def test_capture_runs_when_not_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def capture(*_args: Any, **_kwargs: Any) -> list[str]:
        calls.append(1)
        return ["shot.png"]

    monkeypatch.setattr(takescreens, "screenshots", capture)
    meta = Meta(base_dir=str(tmp_path), uuid="release", screens=6)

    result = asyncio.run(TakeScreensManager({"DEFAULT": {}}).screenshots("video.mkv", "video", "release", str(tmp_path), meta))

    assert result == ["shot.png"]
    assert calls == [1]


def _setup_process_screens(monkeypatch: pytest.MonkeyPatch, hosting: AsyncMock) -> None:
    config: dict[str, Any] = {"DEFAULT": {"img_host_1": "ptscreens", "min_successful_image_uploads": 3}, "TRACKERS": {"AITHER": {}}}
    monkeypatch.setattr(upload, "aiofiles", aiofiles, raising=False)
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "takescreens_manager", TakeScreensManager(config), raising=False)
    monkeypatch.setattr(upload, "uploadscreens_manager", SimpleNamespace(upload_screens=hosting), raising=False)
    monkeypatch.setattr(upload, "write_meta_file", AsyncMock())
    monkeypatch.setattr(upload, "_publish_webui_preview_target", Mock())
    monkeypatch.setattr(upload.cleanup_manager, "reset_terminal", Mock())


def test_standalone_skip_screens_skips_image_hosting_and_cutoff_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_capture(monkeypatch)
    hosting = AsyncMock()
    _setup_process_screens(monkeypatch, hosting)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="release",
        path=str(tmp_path / "Example.Movie.2020.1080p.BluRay.x264-GROUP.mkv"),
        category="MOVIE",
        trackers=["AITHER"],
        screens=6,
        cutoff=6,
        skip_screens=True,
        skip_imghost_upload=False,
        image_list=[],
    )

    result = asyncio.run(upload._process_meta_screens(meta, str(meta.path), "Example.Movie", "", None, str(tmp_path)))

    assert result is True
    hosting.assert_not_awaited()
    assert meta.image_list == []
    assert meta.screens == 6


def test_standalone_skip_screens_preserves_existing_images_below_cutoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _forbid_capture(monkeypatch)
    hosting = AsyncMock()
    _setup_process_screens(monkeypatch, hosting)
    (tmp_path / "tmp" / "release").mkdir(parents=True)
    reused = [{"img_url": "https://images.example/1.png", "raw_url": "https://images.example/1.png", "web_url": "https://images.example/1"}]

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="release",
        path=str(tmp_path / "Example.Movie.2020.1080p.BluRay.x264-GROUP.mkv"),
        category="MOVIE",
        trackers=["AITHER"],
        screens=6,
        cutoff=6,
        skip_screens=True,
        skip_imghost_upload=False,
        image_list=list(reused),
    )

    result = asyncio.run(upload._process_meta_screens(meta, str(meta.path), "Example.Movie", "", None, str(tmp_path)))

    assert result is True
    hosting.assert_not_awaited()
    assert meta.image_list == reused
    assert meta.screens == 6


def test_normal_run_still_enforces_cutoff_and_min_uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(takescreens, "screenshots", AsyncMock(return_value=[]))
    hosting = AsyncMock(return_value=([], 0))
    _setup_process_screens(monkeypatch, hosting)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="release",
        path=str(tmp_path / "Example.Movie.2020.1080p.BluRay.x264-GROUP.mkv"),
        category="MOVIE",
        trackers=["AITHER"],
        screens=6,
        cutoff=6,
        skip_screens=False,
        skip_imghost_upload=False,
        image_list=[],
    )

    with pytest.raises(Exception, match=r"Minimum of 3 successful image uploads required, but only 0 were uploaded\."):
        asyncio.run(upload._process_meta_screens(meta, str(meta.path), "Example.Movie", "", None, str(tmp_path)))

    hosting.assert_awaited_once()
