# ruff: noqa: S101, S105
"""Recovery-code login must not spend the single-use code on a failed attempt."""

import pytest

import web_ui.auth as auth_mod
import web_ui.context as webui_context
import web_ui.extensions as webui_extensions
import web_ui.security as webui_security
import web_ui.server as server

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


@pytest.mark.usefixtures("auth_root")
def test_recovery_code_survives_a_mistyped_password(monkeypatch):
    auth_mod.create_user("fictional-user", PASSWORD)
    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: True)
    code = "FICTION234"
    webui_security._persist_recovery_hashes([webui_security._hash_code(code)])
    client = server.app.test_client()

    rejected = client.post("/login/recovery", data={"username": "fictional-user", "password": "wrong-password", "recovery_code": code})
    assert rejected.status_code == 200
    assert webui_security._load_recovery_hashes() == [webui_security._hash_code(code)]

    accepted = client.post("/login/recovery", data={"username": "fictional-user", "password": PASSWORD, "recovery_code": code})
    assert accepted.status_code == 302
    assert webui_security._load_recovery_hashes() == []
