"""Exercise trusted release checks with local scripts and no live services."""

# ruff: noqa: S101

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest

import upload
from src import configvalidator, early_tasks, pre_upload_hooks
from src.meta import Meta
from src.pre_upload_hooks import run_pre_upload_hooks


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    directory = tmp_path / "custom_hooks"
    directory.mkdir()
    monkeypatch.setattr(pre_upload_hooks, "HOOKS_DIR", directory)
    monkeypatch.setattr(configvalidator, "HOOKS_DIR", directory)
    return directory


@pytest.mark.asyncio
async def test_disabled_hooks_do_nothing(tmp_path, monkeypatch):
    directory = tmp_path / "absent"
    monkeypatch.setattr(pre_upload_hooks, "HOOKS_DIR", directory)
    assert (await run_pre_upload_hooks(Meta(), {})).allowed
    assert not directory.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["debug", "site_check"])
async def test_no_upload_modes_skip_checks(mode):
    result = await run_pre_upload_hooks(Meta({mode: True}), {"DEFAULT": {"pre_upload_hooks": ["missing.py"]}})
    assert result.allowed


@pytest.mark.asyncio
async def test_subprocess_receives_versioned_snapshot_and_exit_zero_allows(hooks, caplog):
    (hooks / "check.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "Path('payload.json').write_bytes(sys.stdin.buffer.read())\n"
        "print('checking audio', file=sys.stderr)\n"
        "print('{\"allow\": false}')\n",
        encoding="utf-8",
    )
    meta = Meta(name="Example.Release", filelist=["example.mkv"], mediainfo={"audio": "English"})
    result = await run_pre_upload_hooks(meta, {"DEFAULT": {"pre_upload_hooks": ["check.py"]}})
    assert result.allowed
    payload = json.loads((hooks / "payload.json").read_bytes())
    assert payload["schema_version"] == 1
    assert payload["event"] == "upload.before"
    assert payload["meta"]["name"] == meta.name
    assert payload["meta"]["mediainfo"] == meta.mediainfo
    assert "config" not in payload
    assert "[hook: check] checking audio" in caplog.text
    assert '[hook: check] {"allow": false}' in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("print('unknown language', file=sys.stderr)", "unknown language"),
        ("print('missing credits')", "missing credits"),
        ("""print('{"allow": false, "message": "wrong audio"}')""", "wrong audio"),
        ("""print('{"reason": "missing credits"}', file=sys.stderr)""", "missing credits"),
        ("", "exit code 7"),
    ],
)
async def test_nonzero_exit_refuses_with_reason(hooks, output, reason):
    (hooks / "check.py").write_text(f"import sys\n{output}\nsys.exit(7)\n", encoding="utf-8")
    result = await run_pre_upload_hooks(Meta(), {"DEFAULT": {"pre_upload_hooks": ["check.py"]}})
    assert not result.allowed
    assert result.hook == "check.py"
    assert reason in result.reason


@pytest.mark.asyncio
async def test_timeout_covers_blocked_stdin_and_terminates_children(hooks):
    (hooks / "slow.py").write_text(
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path('child.pid').write_text(str(child.pid))\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    config = {"DEFAULT": {"pre_upload_hooks": ["slow.py"], "pre_upload_hook_timeout": 0.75}}
    async with asyncio.timeout(6):
        result = await run_pre_upload_hooks(Meta(description="x" * 1_000_000), config)
    assert not result.allowed
    assert "Timed out after 0.75 seconds" in result.reason
    pid = int((hooks / "child.pid").read_text(encoding="utf-8"))
    for _ in range(40):
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        await asyncio.sleep(0.05)
    pytest.fail("The timed-out hook left its child running")


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [0, -1, "bad", "inf", "NaN"])
async def test_invalid_timeout_uses_default(hooks, monkeypatch, value):
    (hooks / "check.py").touch()
    run = AsyncMock(return_value=(0, "", ""))
    monkeypatch.setattr(pre_upload_hooks, "run_subprocess_hook", run)
    result = await run_pre_upload_hooks(Meta(), {"DEFAULT": {"pre_upload_hooks": ["check.py"], "pre_upload_hook_timeout": value}})
    assert result.allowed
    assert run.await_args.args[-1] == 60


@pytest.mark.asyncio
async def test_launch_failure_refuses(hooks, monkeypatch):
    (hooks / "check.py").touch()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("launch failed")))
    result = await run_pre_upload_hooks(Meta(), {"DEFAULT": {"pre_upload_hooks": ["check.py"]}})
    assert not result.allowed
    assert "launch failed" in result.reason


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["pre_upload_hooks", "pre_upload_inprocess_hooks"])
@pytest.mark.parametrize("names", ["not-a-list.py", None, [123], [" "], ["../outside.py"], ["check.txt"], ["missing.py"]])
async def test_misconfigured_checks_refuse_without_executing(hooks, setting, names):
    code = "from pathlib import Path\nPath(__file__).with_name('ran').touch()\ndef before_upload(meta, config): return True\n"
    (hooks.parent / "outside.py").write_text(code, encoding="utf-8")
    (hooks / "check.txt").write_text(code, encoding="utf-8")
    result = await run_pre_upload_hooks(Meta(), {"DEFAULT": {setting: names}})
    assert not result.allowed
    assert result.reason
    assert not (hooks.parent / "ran").exists()
    assert not (hooks / "ran").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("def before_upload(meta, config): pass", ""),
        ("async def before_upload(meta, config): return True", ""),
        ("def before_upload(meta, config): return (True, 'checked')", ""),
        ("def before_upload(meta, config): return {'allow': True}", ""),
        ("def before_upload(meta, config): return False", "Refused"),
        ("async def before_upload(meta, config): return 'wrong language'", "wrong language"),
        ("def before_upload(meta, config): return (False, 'no credits')", "no credits"),
        ("def before_upload(meta, config): return {'allow': False, 'message': 'wrong title'}", "wrong title"),
        ("def before_upload(meta, config): return {'allow': False, 'reason': 'wrong year'}", "wrong year"),
        ("def before_upload(meta, config): return {'typo': False}", "Invalid return"),
        ("def before_upload(meta, config): raise ValueError('no audio')", "no audio"),
        ("async def before_upload(meta, config): raise SystemExit(1)", "SystemExit"),
        ("def on_upload_finished(meta, config): pass", "Missing callable before_upload"),
    ],
)
async def test_inprocess_protocol(hooks, code, reason):
    (hooks / "review.py").write_text(code, encoding="utf-8")
    result = await run_pre_upload_hooks(Meta(), {"DEFAULT": {"pre_upload_inprocess_hooks": ["review.py"]}})
    assert result.allowed is (not reason)
    if reason:
        assert reason in result.reason
        assert result.hook == "review.py"


@pytest.mark.asyncio
async def test_inprocess_hooks_get_fresh_copies(hooks):
    (hooks / "review.py").write_text(
        "def before_upload(meta, config):\n"
        "    if meta.mediainfo['audio'] != 'en' or config['DEFAULT']['custom'] != [1]: return False\n"
        "    meta.mediainfo['audio'] = 'changed'\n"
        "    config['DEFAULT']['custom'].append(2)\n",
        encoding="utf-8",
    )
    meta = Meta(mediainfo={"audio": "en"})
    config = {"DEFAULT": {"pre_upload_inprocess_hooks": ["review.py", "review.py"], "custom": [1]}}
    assert (await run_pre_upload_hooks(meta, config)).allowed
    assert meta.mediainfo == {"audio": "en"}
    assert config["DEFAULT"]["custom"] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse_first", [True, False])
async def test_subprocesses_run_first_and_refusal_stops_later_checks(hooks, refuse_first):
    marker = hooks / "order.txt"
    (hooks / "first.py").write_text(f"from pathlib import Path\nPath('order.txt').write_text('first')\nraise SystemExit({int(refuse_first)})", encoding="utf-8")
    (hooks / "second.py").write_text(
        "from pathlib import Path\ndef before_upload(meta, config):\n"
        "    marker = Path(__file__).with_name('order.txt')\n"
        "    marker.write_text(marker.read_text() + ' second')\n"
        "    return False\n",
        encoding="utf-8",
    )
    config = {"DEFAULT": {"pre_upload_hooks": ["first.py"], "pre_upload_inprocess_hooks": ["second.py", "second.py"]}}
    result = await run_pre_upload_hooks(Meta(), config)
    assert not result.allowed
    assert result.hook == ("first.py" if refuse_first else "second.py")
    assert marker.read_text(encoding="utf-8") == ("first" if refuse_first else "first second")


def test_validator_recognizes_pre_upload_scripts(hooks):
    for name in ("first.py", "second.py", "inactive.py"):
        (hooks / name).touch()
    defaults = {"tmdb_api": "test-key", "pre_upload_hooks": ["first.py"], "pre_upload_inprocess_hooks": ["second.py"], "pre_upload_hook_timeout": 1.5}
    _, _, warnings = configvalidator.validate_config({"DEFAULT": defaults, "TRACKERS": {}})
    assert [w.message.split(": ")[-1] for w in warnings if "Hook scripts" in w.message] == ["inactive.py"]
    assert not any(w.key.startswith("pre_upload") for w in warnings)


@pytest.mark.real_settings_reauth
@pytest.mark.parametrize("setting", ["pre_upload_hooks", "pre_upload_inprocess_hooks"])
def test_webui_exposes_checks_and_requires_recent_password(monkeypatch, setting):
    from web_ui import config_store, security, server
    from web_ui.routes import config

    _, sections = config_store._extract_example_metadata(Path(__file__).parents[1] / "data" / "example_config.py")
    assert sections[f"DEFAULT/{setting}"] == sections["DEFAULT/pre_upload_hook_timeout"] == "PRE-UPLOAD"
    for name in ("_is_authenticated", "_verify_csrf_header", "_verify_same_origin"):
        monkeypatch.setattr(security, name, lambda: True)
    payload = {"updates": [{"path": ["DEFAULT", setting], "value": ["check.py"]}]}
    with server.app.test_request_context("/api/config_update", method="POST", json=payload):
        response = config.config_update()
    assert response.status_code == 403
    assert response.get_json()["reauth_required"] is True


@pytest.mark.asyncio
async def test_refused_item_skips_tracker_work_and_queue_continues(hooks, tmp_path, monkeypatch):
    from bin.get_mediainfo import MediaInfoBinaryManager

    (hooks / "language.py").write_text(
        "def before_upload(meta, config):\n    if meta.mediainfo['audio'] != 'en': return 'unexpected audio'\n",
        encoding="utf-8",
    )
    first, second = (str(tmp_path / name) for name in ("first.mkv", "second.mkv"))
    for path in (first, second):
        Path(path).touch()
    defaults = {"tmdb_api": "test-key", "img_host_1": "imgbox", "pre_upload_inprocess_hooks": ["language.py"], "sanitize_meta": False, "history_enabled": False}
    config = {"DEFAULT": defaults, "TRACKERS": {}}
    monkeypatch.setattr(upload, "config", config)
    monkeypatch.setattr(upload, "_initial_config", config)
    monkeypatch.setattr(upload, "_config_loaded_once", False)
    monkeypatch.setattr(upload, "_is_webui_mode", False)
    monkeypatch.setattr(sys, "argv", ["upload.py", first])
    monkeypatch.setattr(upload, "load_heavy_globals", Mock())
    monkeypatch.setattr(upload, "update_notification", AsyncMock(return_value=None))
    monkeypatch.setattr(upload, "configured_binary", lambda *_args: True)
    monkeypatch.setattr(MediaInfoBinaryManager, "ensure_mediainfo_binary", AsyncMock())
    monkeypatch.setattr(upload, "cleanup_manager", SimpleNamespace(cleanup=AsyncMock(), reset_terminal=Mock()))
    monkeypatch.setattr(upload, "write_meta_file", AsyncMock())
    monkeypatch.setattr(upload, "_publish_webui_preview_target", Mock())
    monkeypatch.setattr(upload, "save_processed_file", AsyncMock())
    monkeypatch.setattr(upload.upload_history, "record_item_async", AsyncMock())
    monkeypatch.setattr(upload.webui_events, "notice", Mock())
    monkeypatch.setattr(upload.webui_events, "fail_active_stage", Mock())
    monkeypatch.setattr(upload.QueueManager, "handle_queue", AsyncMock(return_value=([first, second], "queue.log")))

    def parse(_args, meta):
        meta.path = first
        meta.queue = "test"
        meta.nohash = True
        return meta, None, None

    async def gather(meta, mode):
        assert mode == "cli"
        meta.uuid = Path(meta.path).name
        meta.trackers = ["AITHER"]
        meta.mediainfo = {"audio": "en" if meta.path == second else "fr"}
        await early_tasks.restart_early_artifact_tasks(meta, upload.client, config)
        return meta

    monkeypatch.setattr(upload, "parser", SimpleNamespace(parse=parse))
    monkeypatch.setattr(upload, "Prep", lambda **_kwargs: SimpleNamespace(gather_prep=gather))
    monkeypatch.setattr(upload, "name_manager", SimpleNamespace(get_name=AsyncMock(return_value=("Example", "Example", "Example", []))))
    monkeypatch.setattr(upload.TrackerSetup, "filter_unsupported_trackers", Mock())
    monkeypatch.setattr(upload.UploadHelper, "get_confirmation", AsyncMock(return_value=True))
    monkeypatch.setattr(early_tasks, "create_base_torrents_early", AsyncMock())
    monkeypatch.setattr(early_tasks, "prepare_usenet_archive_early", AsyncMock())
    monkeypatch.setattr(upload, "validate_tracker_logins", AsyncMock())
    monkeypatch.setattr(upload.TrackerStatusManager, "process_all_trackers", AsyncMock(return_value=1))
    monkeypatch.setattr(upload, "_process_meta_screens", AsyncMock(return_value=True))
    monkeypatch.setattr(upload, "_execute_upload_flows", AsyncMock())
    monkeypatch.setattr(upload.trump_reports, "submit_reports", AsyncMock(return_value={}))
    monkeypatch.setattr(upload.notifications, "notify_item_finished", Mock())
    monkeypatch.setattr(upload, "run_post_upload_hooks", AsyncMock())

    await upload.do_the_thing(str(tmp_path))

    assert "unexpected audio" in upload.webui_events.notice.call_args.args[1]
    upload.webui_events.fail_active_stage.assert_not_called()
    history = upload.upload_history.record_item_async.await_args_list
    assert history[0].kwargs == {"outcome": "skipped", "reason": "pre_upload_hook"}
    assert history[0].args[0].path == first
    assert history[0].args[0].skipped_by_hook
    assert len(history) == 2
    upload.save_processed_file.assert_awaited_once_with("queue.log", second)
    for operation in (
        early_tasks.create_base_torrents_early,
        early_tasks.prepare_usenet_archive_early,
        upload.validate_tracker_logins,
        upload.TrackerStatusManager.process_all_trackers,
        upload._execute_upload_flows,
        upload.run_post_upload_hooks,
    ):
        operation.assert_awaited_once()
        assert operation.await_args.args[0].path == second
    upload._process_meta_screens.assert_awaited_once()
    assert upload._process_meta_screens.await_args.kwargs["meta"].path == second
