"""Shared screenshot hosting respects trackers' direct image uploads."""

# ruff: noqa: S101

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiofiles
import pytest

import upload
from src.meta import Meta
from src.temp_paths import screenshots_dir


@pytest.mark.asyncio
@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize(
    "trackers, tracker_config, hosting_mode",
    [
        (["ANIMEZ"], {}, "native"),
        (["ANIMEZ", "AITHER"], {}, "shared"),
        (["HDBITS"], {}, "native"),
        (["HDBITS"], {"HDBITS": {"img_rehost": True}}, "native"),
        (["HDBITS"], {"HDBITS": {"img_rehost": False}}, "shared"),
        (["HDBITS", "AITHER"], {}, "shared"),
        (["PTERCLUB"], {}, "shared"),
        (["PTERCLUB"], {"PTERCLUB": {"img_rehost": True}}, "native"),
        (["PTERCLUB"], {"PTERCLUB": {"img_rehost": False}}, "shared"),
        (["HDBITS", "PTERCLUB"], {"PTERCLUB": {"img_rehost": True}}, "native"),
        (["HDBITS", "PTERCLUB"], {}, "shared"),
        (["HDBITS", "PTERCLUB"], {"HDBITS": {"img_rehost": False}, "PTERCLUB": {"img_rehost": True}}, "shared"),
        (["PTERCLUB", "AITHER"], {"PTERCLUB": {"img_rehost": True}}, "shared"),
        (["TORRENTLEECH"], {"TORRENTLEECH": {"img_rehost": True, "api_upload": False}}, "shared"),
        (["TORRENTLEECH"], {"TORRENTLEECH": {"img_rehost": True, "api_upload": True}}, "shared"),
        (["HDBITS", "TORRENTLEECH"], {"TORRENTLEECH": {"img_rehost": True}}, "shared"),
        (["AITHER"], {}, "shared"),
        (["PEERGARDEN"], {}, "native"),
        (["PEERGARDEN", "AITHER"], {}, "shared"),
        (["PEERGARDEN"], {}, "review"),
    ],
)
async def test_shared_screenshot_hosting(tmp_path, monkeypatch, debug, trackers, tracker_config, hosting_mode):
    meta = Meta(
        base_dir=str(tmp_path),
        uuid="example-release",
        path=str(tmp_path / "Example.Show.S02.1080p.WEB-DL.H.264-GROUP"),
        title="Example Show",
        category="TV",
        tv_pack=1,
        trackers=trackers,
        screens=12,
        cutoff=12,
        debug=debug,
        unattended=True,
        nohash=True,
        we_checked_them_all=True,
    )
    screenshot = screenshots_dir(tmp_path, meta.uuid) / "screen.png"
    edited_paths = [screenshot.with_name("replacement.png"), screenshot.with_name("addition.png")]
    if hosting_mode == "review":
        for path in edited_paths:
            path.write_bytes(b"png")
        (screenshot.parent.parent / "screenshot_review.json").write_text(
            json.dumps({"remote_replacements": {"remote-0": edited_paths[0].name}, "remote_additions": [{"id": "remote-add-1", "file": edited_paths[1].name}]}),
            encoding="utf-8",
        )
        meta.screens = 1
        meta.image_list = [{"raw_url": "https://images.example/original.png", "web_url": "https://images.example/original"}]

    def take_screenshots(*_args, **_kwargs):
        screenshot.write_bytes(b"png")

    def host_screenshots(*_args, **_kwargs):
        if hosting_mode == "review":
            return [{"raw_url": f"https://images.example/{path.name}", "web_url": f"https://images.example/{path.stem}"} for path in edited_paths], len(edited_paths)
        meta.image_list = [
            {"img_url": "https://images.example/screen.png", "raw_url": "https://images.example/screen.png", "web_url": "https://images.example/screen"}
        ] * meta.screens
        return None

    screenshots = AsyncMock(side_effect=take_screenshots)
    hosting = AsyncMock(side_effect=host_screenshots)
    monkeypatch.setattr(upload, "aiofiles", aiofiles, raising=False)
    defaults = {} if trackers == ["ANIMEZ"] else {"img_host_1": "ptscreens"}
    monkeypatch.setattr(upload, "config", {"DEFAULT": defaults, "TRACKERS": {"HDBITS": {}, "PTERCLUB": {}, **tracker_config}})
    monkeypatch.setattr(upload, "Prep", lambda **_kwargs: SimpleNamespace(gather_prep=AsyncMock(return_value=meta)))
    monkeypatch.setattr(upload.TrackerSetup, "filter_unsupported_trackers", lambda _self, _meta: None)
    monkeypatch.setattr(upload, "name_manager", SimpleNamespace(get_name=AsyncMock(return_value=("Example", "Example", "Example", []))), raising=False)
    monkeypatch.setattr(upload, "gen_desc", AsyncMock(return_value=meta))
    monkeypatch.setattr(upload.UploadHelper, "get_confirmation", AsyncMock(return_value=True))
    monkeypatch.setattr(upload, "validate_tracker_logins", AsyncMock())
    monkeypatch.setattr(upload.TrackerStatusManager, "process_all_trackers", AsyncMock(return_value=len(trackers)))
    monkeypatch.setattr(upload, "write_meta_file", AsyncMock())
    monkeypatch.setattr(upload, "_publish_webui_preview_target", Mock())
    monkeypatch.setattr(upload, "get_early_artifact_tasks", lambda _uuid: (asyncio.sleep(0), asyncio.sleep(0)))
    monkeypatch.setattr(upload, "takescreens_manager", SimpleNamespace(screenshots=screenshots), raising=False)
    monkeypatch.setattr(upload, "uploadscreens_manager", SimpleNamespace(upload_screens=hosting), raising=False)
    monkeypatch.setattr(upload.cleanup_manager, "reset_terminal", Mock())

    assert await upload.process_meta(meta, str(tmp_path)) is True
    screenshots.assert_awaited_once()
    assert screenshots.await_args.kwargs["cleanup_after_capture"] is False
    assert screenshot.read_bytes() == b"png"
    if hosting_mode == "review":
        hosting.assert_awaited_once()
        assert hosting.await_args.args[5] == [str(path) for path in edited_paths]
        assert [image["source_file"] for image in meta.image_list] == [path.name for path in edited_paths]
        assert meta.screens == len(edited_paths)
    elif hosting_mode == "shared":
        hosting.assert_awaited_once()
    else:
        hosting.assert_not_awaited()
        assert meta.image_list == []
    assert meta.skip_imghost_upload is False


@pytest.mark.parametrize(
    "active, default, valid",
    [
        (None, "ANIMEZ", True),
        (["animez"], "AITHER", True),
        (["ANIMEZ", "AITHER"], "ANIMEZ", False),
        (None, ["ANIMEZ", "AITHER"], False),
        (["AITHER"], "ANIMEZ", False),
        (["ANIMEZ", "HDBITS"], "AITHER", True),
        (["ANIMEZ", "PTERCLUB"], "AITHER", False),
    ],
)
@pytest.mark.parametrize("override", [None, "imgbb"])
def test_startup_validates_external_keys_for_effective_trackers(active, default, valid, override):
    from src.configvalidator import validate_config

    config = {"DEFAULT": {"tmdb_api": "mock", "img_host_1": "imgbb", "imgbb_api": ""}, "TRACKERS": {"default_trackers": default}}
    success, errors, _ = validate_config(config, active, override)
    assert success is valid, errors
    assert any("imgbb_api" in error for error in errors) is not valid


@pytest.mark.parametrize("target", ["PTERCLUB", "HDBITS"])
@pytest.mark.parametrize("rehost", [True, False])
def test_native_host_configuration_is_respected_at_startup(target, rehost):
    from src.configvalidator import validate_config

    config = {"DEFAULT": {"tmdb_api": "mock", "img_host_1": "imgbb"}, "TRACKERS": {target: {"img_rehost": rehost}}}
    valid, _, _ = validate_config(config, ["ANIMEZ", target])
    assert valid is rehost


@pytest.mark.asyncio
@pytest.mark.parametrize("defaults", ["ANIMEZ,AITHER", ["ANIMEZ", "AITHER"], "ANIMEZ,AITHER,AITHER", (" animez ", "AITHER", "aither", "")])
@pytest.mark.parametrize(
    "args, expected",
    [
        (["--trackers-remove", "AITHER"], ["ANIMEZ"]),
        ([], ["ANIMEZ", "AITHER"]),
        (["--trackers", "ANIMEZ,AITHER,aither", "--trackers-remove", "aither"], ["ANIMEZ"]),
        (["--trackers-remove", "ANIMEZ"], ["AITHER"]),
        (["--trackers", "AITHER,ANIMEZ,aither"], ["AITHER", "ANIMEZ"]),
    ],
)
async def test_startup_and_preparation_resolve_the_same_trackers(defaults, args, expected):
    from src.args import Args
    from src.configvalidator import validate_config
    from src.prep import _selected_tracker_names
    from src.prep_helpers import _should_add_bluray_link, process_trackers_and_torrent

    config = {"DEFAULT": {"tmdb_api": "mock", "screens": 6, "img_host_1": "imgbb", "imgbb_api": ""}, "TRACKERS": {"default_trackers": defaults}}
    config["TRACKERS"]["AITHER"] = {"add_bluray_link": True}
    meta, _, _ = Args(config).parse(["Example.mkv", *args])
    success, errors, _ = validate_config(config, meta.trackers or None, trackers_remove=meta.trackers_remove)
    valid = "AITHER" not in expected
    assert success is valid, errors
    assert any("imgbb_api" in error for error in errors) is not valid
    client = SimpleNamespace(find_existing_torrent=AsyncMock(return_value=None))
    await process_trackers_and_torrent(SimpleNamespace(config=config), meta, client, [], [], "", "")
    assert meta.trackers == meta.requested_trackers == expected
    assert _selected_tracker_names(meta, config) == set(expected)
    assert _should_add_bluray_link(meta, config) is not valid


@pytest.mark.parametrize("defaults", [["ANIMEZ", "AITHER"], "ANIMEZ,AITHER,AITHER"])
def test_early_prep_respects_tracker_removals(defaults):
    from src.prep import _selected_tracker_names
    from src.prep_helpers import _should_add_bluray_link

    config = {"TRACKERS": {"default_trackers": defaults, "AITHER": {"add_bluray_link": True}}}
    meta = Meta(trackers_remove="aItHeR")
    assert _selected_tracker_names(meta, config) == {"ANIMEZ"}
    assert not _should_add_bluray_link(meta, config)


@pytest.mark.asyncio
async def test_removing_all_explicit_trackers_does_not_restore_defaults():
    from src.prep_helpers import process_trackers_and_torrent

    config = {"TRACKERS": {"default_trackers": ["AITHER"]}}
    meta = Meta(trackers=["ANIMEZ"], trackers_remove="ANIMEZ", edit=True)
    for _ in range(2):
        await process_trackers_and_torrent(SimpleNamespace(config=config), meta, Mock(), [], [], "", "")
        assert meta.trackers == meta.requested_trackers == []


@pytest.mark.asyncio
async def test_upload_removes_every_occurrence_before_tracker_checks(tmp_path, monkeypatch):
    meta = Meta(base_dir=str(tmp_path), uuid="example", trackers=["ANIMEZ", "AITHER", "aither"], trackers_remove="AiThEr")
    monkeypatch.setattr(upload, "config", {"DEFAULT": {}, "TRACKERS": {}})
    monkeypatch.setattr(upload, "Prep", lambda **_kwargs: SimpleNamespace(gather_prep=AsyncMock(return_value=meta)))
    monkeypatch.setattr(upload.TrackerSetup, "filter_unsupported_trackers", Mock(side_effect=RuntimeError("stop at tracker checks")))
    with pytest.raises(RuntimeError, match="stop at tracker checks"):
        await upload.process_meta(meta, str(tmp_path))
    assert meta.trackers == ["ANIMEZ"]
