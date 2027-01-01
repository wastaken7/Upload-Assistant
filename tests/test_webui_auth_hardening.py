"""Authentication hardening for WebUIs exposed to the internet or shared hosts."""

import json
import os
import stat

import pytest

import web_ui.auth as auth_mod
import web_ui.context as webui_context
import web_ui.extensions as webui_extensions
import web_ui.security as webui_security
import web_ui.server as server
from src.usenetcreate import _redact_command, _redact_pesto_command

PASSWORD = "Fictional-Passphrase-2026!"


@pytest.fixture
def auth_root(tmp_path, monkeypatch):
    """Isolate the account file, IP controls and rate limits for each test."""
    root = tmp_path / "auth"
    root.mkdir()
    monkeypatch.setattr(webui_context, "cfg_dir", root)
    monkeypatch.setattr(auth_mod, "get_config_dir", lambda: root)
    monkeypatch.setattr(webui_security, "_first_run_setup_code_value", None)
    webui_extensions.limiter.reset()
    yield root
    webui_extensions.limiter.reset()


def _session_client(account: str | None):
    client = server.app.test_client()
    with client.session_transaction() as session:
        session["enc"] = auth_mod.encrypt_text(
            webui_security._derive_aes_key(),
            json.dumps({"authenticated": True, "account": account, "csrf_token": "hardening-test"}),
        )
    return client


def test_first_account_requires_console_setup_code(auth_root):
    client = server.app.test_client()
    form = {"username": "fictional-user", "password": PASSWORD}

    rejected = client.post("/login", data={**form, "setup_code": "WRONG-CODE-0000"})
    assert rejected.status_code == 200
    assert b"Setup code did not match" in rejected.data
    assert webui_security._load_user_record() is None

    code = webui_security._first_run_setup_code().lower().replace("-", " ")
    accepted = client.post("/login", data={**form, "setup_code": code})
    assert accepted.status_code == 302
    assert webui_security._load_user_record() is not None
    assert webui_security._first_run_setup_code_value is None


@pytest.mark.parametrize("session_dir", [None, ""])
def test_login_does_not_read_working_directory_without_session_dir(auth_root, monkeypatch, session_dir):
    username = "fictional-user"
    auth_mod.create_user(username, PASSWORD)
    monkeypatch.chdir(auth_root.parent)
    if session_dir is None:
        monkeypatch.delitem(server.app.config, "SESSION_FILE_DIR", raising=False)
    else:
        monkeypatch.setitem(server.app.config, "SESSION_FILE_DIR", session_dir)

    unrelated_file = auth_root.parent / "unrelated.txt"
    unrelated_file.write_text("Unrelated file contents", encoding="utf-8")
    reads = []
    read_text = type(unrelated_file).read_text

    def track_read(path, *args, **kwargs):
        if path.resolve() == unrelated_file:
            reads.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(type(unrelated_file), "read_text", track_read)
    response = server.app.test_client().post("/login", data={"username": username, "password": PASSWORD})

    assert response.status_code == 302
    assert response.location == "/"
    assert not reads


def test_sessions_and_remember_cookies_end_when_account_is_recreated(auth_root):
    auth_mod.create_user("fictional-user", PASSWORD)
    fingerprint = webui_security._account_fingerprint()
    with server.app.test_request_context("/"):
        remember = webui_security._create_remember_token("fictional-user")
        assert webui_security._verify_remember_token(remember) == "fictional-user"

    assert _session_client(fingerprint).get("/api/csrf_token").status_code == 200
    assert _session_client(None).get("/api/csrf_token").status_code == 401

    # Documented password reset: delete the account file and create a new one.
    (auth_root / "webui_auth.json").unlink()
    auth_mod.create_user("fictional-user", "Another-Fictional-Passphrase-2026!")

    assert _session_client(fingerprint).get("/api/csrf_token").status_code == 401
    with server.app.test_request_context("/"):
        assert webui_security._verify_remember_token(remember) is None


def test_basic_auth_cannot_bypass_two_factor(auth_root, monkeypatch):
    auth_mod.create_user("fictional-user", PASSWORD)
    client = server.app.test_client()
    assert client.get("/api/sessions", auth=("fictional-user", PASSWORD)).status_code == 200

    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: True)
    assert client.get("/api/sessions", auth=("fictional-user", PASSWORD)).status_code == 401


def test_stored_api_tokens_must_not_be_guessable(auth_root, monkeypatch):
    auth_mod.create_user("fictional-user", PASSWORD)
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: True)
    client = _session_client(webui_security._account_fingerprint())
    response = client.post("/api/tokens", json={"action": "store", "token": "short"})
    assert response.status_code == 400
    assert webui_security._list_api_tokens() == {}


def test_api_responses_are_not_cached_or_sniffed(auth_root):
    response = server.app.test_client().get("/api/health")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_wildcard_cors_origin_is_rejected(monkeypatch):
    monkeypatch.setenv("UA_WEBUI_CORS_ORIGINS", "https://ua.example.invalid, *")
    with pytest.raises(ValueError, match="explicit origins"):
        server._parse_cors_origins()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_private_files_are_created_owner_only(tmp_path):
    target = tmp_path / "session_key"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)
    auth_mod.write_private_text(target, "new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == "new"


def test_command_redaction_hides_attached_and_separate_passwords():
    rendered = _redact_command(["7z", "a", "-pFictionalSecret", "-mhe=on", "out.7z"])
    assert "FictionalSecret" not in rendered
    assert "-p********" in rendered

    rendered = _redact_command(["nyuu", "-u", "fictional-user", "-p", "fictional-pass", "-S"])
    assert "fictional-user" not in rendered
    assert "fictional-pass" not in rendered

    rendered = _redact_pesto_command(["pesto", "--password=fictional-pass", "--proxy", "socks5://fictional"])
    assert "fictional-pass" not in rendered
    assert "socks5://fictional" not in rendered


def test_ip_control_reports_policies_that_were_not_saved(auth_root, monkeypatch):
    auth_mod.create_user("fictional-user", PASSWORD)
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_same_origin", lambda: True)

    def fail_write(_path, _text):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(auth_mod, "write_private_text", fail_write)
    client = _session_client(webui_security._account_fingerprint())
    response = client.post("/api/ip_control", json={"whitelist": ["192.0.2.10"], "blacklist": []})
    assert response.status_code == 500
    assert response.get_json()["success"] is False


def test_short_legacy_api_tokens_are_rejected(auth_root):
    auth_mod.create_user("fictional-user", PASSWORD)
    with server.app.test_request_context("/"):
        webui_security._persist_token_store({webui_security._hash_api_token("short"): {"token_id": "legacy", "user": "fictional-user"}})
    assert webui_security._verify_api_token("short") is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_tracker_credential_files_are_owner_only(tmp_path):
    from src.cookie_auth import restrict_to_owner, write_owner_only_text

    auth_key = tmp_path / "TRACKER_auth.txt"
    auth_key.write_text("old", encoding="utf-8")
    auth_key.chmod(0o644)
    write_owner_only_text(auth_key, "fictional-auth-key")
    assert stat.S_IMODE(auth_key.stat().st_mode) == 0o600

    cookies = tmp_path / "TRACKER.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    cookies.chmod(0o644)
    restrict_to_owner(cookies)
    assert stat.S_IMODE(cookies.stat().st_mode) == 0o600


def test_private_files_are_not_rewritten_when_permissions_cannot_be_tightened(tmp_path, monkeypatch):
    target = tmp_path / "webui_auth.json"
    target.write_text("old", encoding="utf-8")

    def deny_chmod(_path, _mode):
        raise PermissionError("owned by another user")

    monkeypatch.setattr(type(target), "chmod", deny_chmod)
    with pytest.raises(PermissionError):
        auth_mod.write_private_text(target, "new secret")
    assert target.read_text(encoding="utf-8") == "old"


def test_failed_password_keeps_two_factor_field(auth_root, monkeypatch):
    auth_mod.create_user("fictional-user", PASSWORD)
    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: True)
    response = server.app.test_client().post("/login", data={"username": "fictional-user", "password": "wrong-password"})
    assert response.status_code == 200
    assert b"Credentials did not match" in response.data
    assert b'name="totp_code"' in response.data


def test_requests_without_credentials_do_not_blacklist_the_ip(auth_root):
    auth_mod.create_user("fictional-user", PASSWORD)
    client = server.app.test_client()

    # A logged-out tab keeps polling the API with no credentials.
    for _ in range(10):
        response = client.get("/api/sessions", headers={"Accept": "application/json"})
        assert response.status_code == 401

    assert webui_security._get_ip_blacklist() == []
    assert client.get("/login").status_code == 200


def test_rejected_api_credentials_still_blacklist_the_ip(auth_root):
    auth_mod.create_user("fictional-user", PASSWORD)
    client = server.app.test_client()

    for _ in range(5):
        client.get("/api/sessions", headers={"Authorization": "Bearer not-a-real-token-value-0000000000"})

    assert webui_security._get_ip_blacklist() != []
