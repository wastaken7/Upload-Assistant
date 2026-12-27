"""Exercise direct loopback access with real session, CSRF and reauth checks."""

# ruff: noqa: S101
import json
from unittest.mock import Mock

import pytest

from web_ui import auth, config_store, context, extensions, paths, security, server, session_state
from web_ui.routes import sessions

pytestmark = pytest.mark.real_settings_reauth
LOCAL = "UA_WEBUI_AUTH_DISABLED_LOCAL"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(context, "cfg_dir", tmp_path)
    monkeypatch.setattr(context, "STATE_DIR", tmp_path)
    monkeypatch.setattr(auth, "get_config_dir", lambda: tmp_path)
    monkeypatch.setitem(server.app.config, LOCAL, True)
    extensions.limiter.reset()
    yield server.app.test_client()
    extensions.limiter.reset()


def test_loopback_still_needs_login_by_default():
    client = server.app.test_client()
    assert not server.app.config[LOCAL]
    assert client.get("/").location == "/login"
    assert client.get("/api/csrf_token").status_code == 401


@pytest.mark.parametrize(("peer", "host"), [("127.0.0.1", "127.0.0.1:5000"), ("::1", "[::1]:5000"), ("::ffff:127.0.0.1", "localhost")])
def test_direct_local_browser_can_save_without_an_account(client, tmp_path, peer, host):
    client.environ_base["REMOTE_ADDR"] = peer
    base = f"http://{host}"
    config = tmp_path / "data/config.py"
    config.parent.mkdir()
    config.write_text('config = {"DEFAULT": {"screens": 2}}', encoding="utf-8")

    assert client.get("/login", base_url=base).location == "/"
    assert client.post("/login/recovery", base_url=base).location == "/"
    first = client.get("/config", base_url=base)
    assert first.status_code == 200
    assert b"window.UA_LOCAL_ACCESS = true" in first.data
    response = client.get("/api/csrf_token", base_url=base)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    token = response.json["csrf_token"]
    assert token and token.encode() in first.data
    for page in ("/", "/config", "/stats", "/history"):
        response = client.get(page, headers={"Referer": base + "/"}, base_url=base)
        assert response.status_code == 200 and token.encode() in response.data

    headers = {"X-CSRF-Token": token, "Origin": base}
    assert client.get("/api/config_options", headers=headers, base_url=base).status_code == 200
    result = client.post("/api/config_update", base_url=base, headers=headers, json={"updates": [{"path": ["DEFAULT", "screens"], "value": 6}]})
    assert result.status_code == 200 and result.json["success"]
    assert config_store._parse_config_source(config.read_text(encoding="utf-8"))["DEFAULT"]["screens"] == "6"
    assert security._load_user_record() is None
    assert json.loads((config.parent / "config_audit.log").read_text(encoding="utf-8"))["user"] == peer


def test_local_browser_requires_csrf_and_same_origin(client):
    token = client.get("/api/csrf_token").json["csrf_token"]
    assert client.get("/api/csrf_token", headers={"Origin": "https://external.invalid"}).status_code == 403
    assert client.get("/config", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.get("/config", headers={"Referer": "https://external.invalid/"}).status_code == 403
    for headers in ({"Origin": "http://localhost"}, {"X-CSRF-Token": token}, {"X-CSRF-Token": token, "Origin": "https://external.invalid"}):
        assert client.get("/api/config_options", headers=headers).status_code == 403
        assert client.post("/api/config_update", json={}, headers=headers).status_code == 403
        assert client.post("/api/execute", json={}, headers=headers).status_code == 403


def test_local_upload_reaches_launch_only_with_safe_args(client, tmp_path, monkeypatch):
    media = tmp_path / "movie.mkv"
    media.touch()
    monkeypatch.setattr(paths, "_get_browse_roots", lambda: [str(tmp_path)])
    launch = Mock()
    monkeypatch.setattr(sessions, "_launch_session", launch)
    monkeypatch.setattr(sessions, "_stream_session_events", lambda *_args: iter(["ready"]))
    headers = {"X-CSRF-Token": client.get("/api/csrf_token").json["csrf_token"], "Sec-Fetch-Site": "same-origin"}
    payload = {"path": str(media), "session_id": "local-access-test"}
    try:
        refused = client.post("/api/execute", json={**payload, "args": "--webui-reset-auth"}, headers=headers)
        assert b"Invalid execution arguments" in refused.data
        launch.assert_not_called()
        accepted = client.post("/api/execute", json=payload, headers=headers)
        assert accepted.data == b"ready"
        launch.assert_called_once()
    finally:
        with session_state.active_processes_lock:
            session_state.active_processes.pop(payload["session_id"], None)


@pytest.mark.parametrize("peer", ["192.0.2.1", "192.168.1.3", "::ffff:192.0.2.1", "2001:db8::1", "invalid", ""])
def test_local_cookie_never_grants_a_remote_login(client, peer):
    token = client.get("/api/csrf_token").json["csrf_token"]
    client.environ_base["REMOTE_ADDR"] = peer
    assert client.get("/").location == "/login"
    assert client.get("/api/sessions").status_code == 401
    assert client.post("/api/config_update", headers={"X-CSRF-Token": token, "Origin": "http://localhost"}, json={}).status_code == 401


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP", "X-Forwarded-Proto", "Via"])
@pytest.mark.parametrize("value", ["127.0.0.1", "192.0.2.1", ""])
def test_forwarding_header_precludes_local_access(client, header, value):
    assert client.get("/", headers={header: value}).location == "/login"
    assert client.get("/api/csrf_token", headers={header: value}).status_code == 401


@pytest.mark.parametrize(("peer", "forwarded"), [("127.0.0.1", "192.0.2.1"), ("192.0.2.1", "127.0.0.1"), ("127.0.0.1", "::1")])
def test_proxy_fix_cannot_grant_local_access(client, peer, forwarded, monkeypatch):
    monkeypatch.setitem(server.app.config, "UA_WEBUI_TRUSTED_PROXY_COUNT", 1)
    monkeypatch.setattr(server.app, "wsgi_app", server._apply_proxy_fix(server.app.wsgi_app, 1))
    client.environ_base["REMOTE_ADDR"] = peer
    assert client.get("/api/sessions", headers={"X-Forwarded-For": forwarded}).status_code == 401


def test_local_access_rejects_nonlocal_host_and_respects_ip_controls(client):
    assert client.get("/api/csrf_token", headers={"Host": "example.invalid"}).status_code == 401
    assert client.get("/api/sessions", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert security._set_ip_control([], ["127.0.0.1"])
    assert client.get("/").status_code == 403
    assert client.get("/api/csrf_token").status_code == 403
    assert security._set_ip_control(["192.0.2.1"], [])
    assert client.get("/api/sessions").status_code == 403


def test_local_access_cannot_administer_existing_account_or_elevate_a_remote_session(client, tmp_path):
    auth.create_user("tester", "Fictional-Passphrase-2026!")
    auth.set_twofa_state("EXAMPLE", ["unused"])
    original = (tmp_path / "webui_auth.json").read_bytes()
    token = client.get("/api/csrf_token").json["csrf_token"]
    headers = {"X-CSRF-Token": token, "Origin": "http://localhost"}
    for path in ("2fa/setup", "2fa/enable", "2fa/disable", "tokens", "ip_control", "settings_reauth", "access_log/level"):
        response = client.post(f"/api/{path}", json={}, headers=headers)
        assert response.status_code == 403 and security.SETTINGS_REAUTH_HEADER not in response.headers
    assert (tmp_path / "webui_auth.json").read_bytes() == original
    client.environ_base["REMOTE_ADDR"] = "192.0.2.1"
    assert client.get("/api/csrf_token").status_code == 401
    assert b'name="totp_code"' in client.get("/login").data


def test_existing_account_still_works_remotely_and_local_access_does_not_confirm_password(client):
    auth.create_user("tester", "Fictional-Passphrase-2026!")
    client.set_cookie("ua_remember", security._create_remember_token("tester"))
    client.environ_base["REMOTE_ADDR"] = "192.0.2.1"
    data = client.get("/api/csrf_token").json
    headers = {"X-CSRF-Token": data["csrf_token"], "Origin": "http://localhost"}
    local = client.post("/api/config_test_prowlarr", headers=headers, json={}, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
    assert local.status_code == 400  # Invalid update reached payload validation.
    remote = client.post("/api/config_test_prowlarr", headers=headers, json={})
    assert remote.status_code == 403 and remote.headers[security.SETTINGS_REAUTH_HEADER] == "1"
