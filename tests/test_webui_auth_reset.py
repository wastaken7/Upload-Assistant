"""CLI recovery, credential revocation and WebUI subprocess isolation."""

# ruff: noqa: S101
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.args import Args, cli_argument_catalog
from src.webui_paths import ROOTS_ENV, validate_argument_paths
from web_ui import auth, context, extensions, security, server

RESET = "--webui-reset-auth"


def test_reset_is_exclusive_to_the_cli(tmp_path):
    parser = Args({"DEFAULT": {"screens": 1}})
    assert parser.parse([RESET])[0].webui_reset_auth
    combined = parser.parse([str(tmp_path), "--webui", RESET])[0]
    assert combined.webui_reset_auth and combined.webui == "127.0.0.1:5000"
    assert RESET not in {item["label"] for item in cli_argument_catalog()}
    with pytest.raises(SystemExit):
        parser.parse(["--webui", "--webui-reset"])
    with pytest.raises(ValueError, match="only available in CLI"):
        validate_argument_paths([RESET], [str(tmp_path)])


def test_reset_cli_works_without_upload_config_and_rejects_subprocesses(tmp_path):
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path), APPDATA=str(tmp_path), UA_DATA_DIR=str(tmp_path))
    env.pop("UA_WEBUI_ACTIVE", None)
    env.pop(ROOTS_ENV, None)
    directory = tmp_path / "upload-assistant"
    directory.mkdir()
    account = directory / "webui_auth.json"
    account.write_text("unreadable old account", encoding="utf-8")

    def run(**overrides):
        return subprocess.run(  # noqa: S603 - current interpreter, fixed CLI and isolated paths
            [sys.executable, "upload.py", RESET], cwd=Path(__file__).resolve().parents[1], env={**env, **overrides}, timeout=30, capture_output=True, text=True, check=False
        )

    blocked = run(**{ROOTS_ENV: "[]"})
    assert blocked.returncode != 0 and account.exists()
    result = run()
    assert result.returncode == 0, result.stderr
    assert "Removed WebUI account" in result.stdout and str(account) in result.stdout
    assert not account.exists() and not (tmp_path / "data/config.py").exists()
    repeated = run()
    assert repeated.returncode == 0 and "No WebUI account file" in repeated.stdout


def test_reset_clears_credentials_sessions_and_lockouts_before_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "cfg_dir", tmp_path)
    monkeypatch.setattr(context, "STATE_DIR", tmp_path)
    monkeypatch.setattr(auth, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(security, "_first_run_setup_code_value", None)
    extensions.limiter.reset()
    (tmp_path / "data").mkdir()
    secret = tmp_path / "session_secret"
    secret.write_text("preserve", encoding="utf-8")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "cache-entry").touch()
    credentials = {"username": "tester", "password": "Fictional-Passphrase-2026!"}
    auth.create_user(**credentials)
    old_browser = server.app.test_client()
    assert old_browser.post("/login", data=credentials).status_code == 302
    assert old_browser.get("/api/csrf_token").status_code == 200
    remember = security._create_remember_token("tester")
    assert security._verify_remember_token(remember) == "tester"
    with server.app.test_request_context("/api/tokens"):
        bearer = security._create_api_token("tester")
    auth.set_twofa_state("EXAMPLE", ["unused"])
    for _ in range(5):
        security._handle_failed_auth("127.0.0.1")
    assert old_browser.get("/login").status_code == 403

    auth.reset_webui_auth()
    assert security._load_user_record() is None
    assert auth.get_totp_secret() is None and auth.get_recovery_hashes() == []
    assert security._get_ip_failures() == {} and security._get_ip_blacklist() == []
    assert security._verify_api_token(bearer) is None
    assert not list(sessions.iterdir())
    assert secret.read_text(encoding="utf-8") == "preserve"
    fresh = server.app.test_client()
    assert b'name="setup_code"' in fresh.get("/login").data
    assert fresh.post("/login", data={**credentials, "setup_code": security._first_run_setup_code()}).status_code == 302
    assert fresh.get("/api/csrf_token").status_code == 200
    assert old_browser.get("/api/csrf_token").status_code == 401
    assert security._verify_remember_token(remember) is None


def test_reset_cannot_reactivate_another_unix_account(tmp_path, monkeypatch):
    repo = tmp_path / "repo/data"
    home = tmp_path / "home/.config/upload-assistant"
    for directory in (repo, home):
        directory.mkdir(parents=True)
        (directory / "webui_auth.json").write_text('{"password_hash":"old"}', encoding="utf-8")
    monkeypatch.setattr(auth, "get_config_dir", lambda: auth._unix_fallback_dir(repo, home))
    auth.reset_webui_auth()
    assert auth.get_config_dir() == repo
    assert auth.load_user() is None
    assert (home / "webui_auth.json").exists()


def test_reset_refuses_linked_session_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name == "sessions")
    account = tmp_path / "webui_auth.json"
    account.touch()
    with pytest.raises(OSError, match="linked session directory"):
        auth.reset_webui_auth()
    assert account.exists()
