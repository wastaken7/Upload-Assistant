"""Where the WebUI stores its account and secrets on Unix without XDG_CONFIG_HOME."""

import web_ui.auth as auth_mod


def _dirs(tmp_path):
    repo_dir = tmp_path / "repo" / "data"
    repo_dir.mkdir(parents=True)
    return repo_dir, tmp_path / "home" / ".config" / "upload-assistant"


def test_writable_repo_data_dir_is_used(tmp_path):
    repo_dir, home_cfg = _dirs(tmp_path)
    assert auth_mod._unix_fallback_dir(repo_dir, home_cfg) == repo_dir


def test_read_only_repo_data_dir_falls_back_to_user_config(tmp_path, monkeypatch):
    repo_dir, home_cfg = _dirs(tmp_path)
    monkeypatch.setattr(auth_mod.os, "access", lambda *_args: False)
    assert auth_mod._unix_fallback_dir(repo_dir, home_cfg) == home_cfg
    assert home_cfg.is_dir()


def test_existing_account_in_read_only_repo_data_dir_is_kept(tmp_path, monkeypatch):
    repo_dir, home_cfg = _dirs(tmp_path)
    (repo_dir / "webui_auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth_mod.os, "access", lambda *_args: False)
    assert auth_mod._unix_fallback_dir(repo_dir, home_cfg) == repo_dir
