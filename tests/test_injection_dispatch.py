# ruff: noqa: S101
"""Client recovery must never fall through to preparation or tracker submission."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiofiles
import pytest

import upload
from src import webui_events
from src.args import Args
from src.meta import Meta
from src.torrent_clients import recovery
from src.torrent_clients.qui import RouteHold


@pytest.fixture
def cli(tmp_path, monkeypatch):
    config = {"DEFAULT": {"screens": 0, "sanitize_meta": False}, "TORRENT_ROUTING": {"enabled": True}}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "_initial_config", config)
    monkeypatch.setattr(upload, "_config_loaded_once", False)
    monkeypatch.setattr(upload, "_is_webui_mode", False)
    monkeypatch.setattr(upload, "load_heavy_globals", Mock())
    monkeypatch.setattr(upload, "aiofiles", aiofiles, raising=False)
    monkeypatch.setattr(upload, "parser", Args(config))
    monkeypatch.setattr(upload, "client", SimpleNamespace(config=config))
    monkeypatch.setattr(upload, "tracker_class_map", {"TEST": SimpleNamespace(is_usenet=False)})
    monkeypatch.setattr(upload, "update_notification", AsyncMock(return_value="test"))
    monkeypatch.setattr(upload, "cleanup_manager", SimpleNamespace(cleanup=AsyncMock(), reset_terminal=Mock()))
    monkeypatch.setattr(upload, "configured_binary", lambda *_args: True)
    monkeypatch.setattr("bin.get_mediainfo.MediaInfoBinaryManager.ensure_mediainfo_binary", AsyncMock())
    monkeypatch.setattr("src.prowlarr.configured_prowlarr", lambda _config: None)
    monkeypatch.setattr("src.configvalidator.validate_config", lambda *_args: (True, [], []))
    monkeypatch.setattr(webui_events, "_listeners", [])
    monkeypatch.setattr(webui_events, "_detail_listeners", [])
    monkeypatch.setattr(upload, "process_meta", AsyncMock(side_effect=lambda *_args: pytest.fail("entered upload preparation")))
    monkeypatch.setattr(upload, "_execute_upload_flows", AsyncMock(side_effect=lambda *_args: pytest.fail("entered tracker submission")))
    (tmp_path / "Film.mkv").touch()

    async def run(*args):
        monkeypatch.setattr(sys, "argv", ["upload.py", *args])
        await upload.do_the_thing(str(tmp_path))

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [True, False])
async def test_debug_blocks_recovery_before_loading_the_pending_upload(cli, configured, monkeypatch):
    upload.config["DEFAULT"]["debug"] = configured
    load = Mock()
    monkeypatch.setattr(recovery, "_load_release", load)
    with pytest.raises(SystemExit) as error:
        await cli("Film.mkv", "--retry-injection", "TEST", *([] if configured else ["--debug"]))
    assert error.value.code == 1
    load.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RouteHold("held"), OSError("unavailable")])
async def test_queue_recovery_bypasses_upload_and_only_records_success(cli, tmp_path, monkeypatch, error):
    sentinel = tmp_path / "tmp" / "Film.mkv" / "meta.json"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("saved", encoding="utf-8")
    line = '"./Film.mkv" --retry-injection TEST --client direct --delete-tmp'
    (tmp_path / "jobs.txt").write_text(line, encoding="utf-8")
    retry = AsyncMock(side_effect=error)
    monkeypatch.setattr(recovery, "retry_injection", retry)

    if error is None:
        await cli("jobs.txt")
    else:
        with pytest.raises(SystemExit) as caught:
            await cli("jobs.txt")
        assert caught.value.code == 1

    retry.assert_awaited_once()
    args = retry.await_args.args[0]
    assert (args.path, args.retry_injection, args.requested_clients()) == ("./Film.mkv", "TEST", ["direct"])
    assert sentinel.read_text(encoding="utf-8") == "saved"
    log = tmp_path / "tmp" / "jobs_processed_files.log"
    if error is None:
        assert json.loads(log.read_text(encoding="utf-8")) == [line]
    else:
        assert not log.exists()


@pytest.mark.asyncio
async def test_queue_recovery_retains_debug_and_continues_after_a_hold(cli, tmp_path, monkeypatch):
    (tmp_path / "jobs.txt").write_text('"./Film.mkv" --retry-injection FIRST\n"./Film.mkv" --retry-injection SECOND', encoding="utf-8")
    retry = AsyncMock(side_effect=[RouteHold("held"), RouteHold("held")])
    monkeypatch.setattr(recovery, "retry_injection", retry)
    monkeypatch.setattr(upload, "logger", Mock())
    monkeypatch.setattr(upload, "RICH_HANDLER", Mock())
    with pytest.raises(SystemExit) as error:
        await cli("jobs.txt", "--debug")
    assert error.value.code == 1
    assert [(call.args[0].retry_injection, call.args[0].debug) for call in retry.await_args_list] == [("FIRST", True), ("SECOND", True)]


@pytest.mark.asyncio
async def test_invalid_recovery_line_leaves_only_that_line_pending(cli, tmp_path, monkeypatch):
    valid = '"./Film.mkv" --retry-injection TEST'
    (tmp_path / "jobs.txt").write_text(f'"./Film.mkv" --retry-injection\n{valid}\n', encoding="utf-8")
    retry = AsyncMock()
    monkeypatch.setattr(recovery, "retry_injection", retry)
    with pytest.raises(SystemExit) as error:
        await cli("jobs.txt")
    assert error.value.code == 1
    retry.assert_awaited_once()
    assert json.loads((tmp_path / "tmp" / "jobs_processed_files.log").read_text(encoding="utf-8")) == [valid]


@pytest.mark.asyncio
async def test_confirmation_preserves_metadata_cache_bypass(monkeypatch):
    meta = Meta(item_args=["Film.mkv"], path="Film.mkv")
    monkeypatch.setattr(upload, "CLI_UI", SimpleNamespace(ask_string=Mock(return_value="--no-metadata-cache")))

    class ReachedPrepError(Exception):
        pass

    async def gather_prep(*, meta, mode):
        assert mode == "cli"
        assert meta.no_metadata_cache is True
        raise ReachedPrepError

    with pytest.raises(ReachedPrepError):
        await upload._handle_edit_confirmation_loop(meta, False, (), ["TEST"], Mock(), Args({"DEFAULT": {"screens": 1}}), SimpleNamespace(gather_prep=gather_prep))


@pytest.mark.asyncio
async def test_confirmation_cannot_switch_to_recovery_or_leak_other_edits(monkeypatch):
    meta = Meta(item_args=["Film.mkv"], path="Film.mkv", screens=3)
    prompt = Mock(side_effect=["--retry-injection=TEST --screens 8", "skip"])
    monkeypatch.setattr(upload, "CLI_UI", SimpleNamespace(ask_string=prompt))
    prep = SimpleNamespace(gather_prep=AsyncMock())
    confirmed, _ = await upload._handle_edit_confirmation_loop(meta, False, (), ["TEST"], Mock(), Args({"DEFAULT": {"screens": 1}}), prep)
    assert not confirmed
    assert meta.skipped_by_user and meta.retry_injection is None and meta.screens == 3
    prep.gather_prep.assert_not_awaited()
