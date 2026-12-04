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


def test_existing_account_in_home_config_is_kept_when_repo_data_dir_becomes_writable(tmp_path):
    repo_dir, home_cfg = _dirs(tmp_path)
    home_cfg.mkdir(parents=True)
    (home_cfg / "webui_auth.json").write_text("{}", encoding="utf-8")
    # data/ is writable now, but the account was created while it was read-only.
    assert auth_mod._unix_fallback_dir(repo_dir, home_cfg) == home_cfg


def test_account_in_repo_data_dir_wins_over_one_in_home_config(tmp_path):
    repo_dir, home_cfg = _dirs(tmp_path)
    home_cfg.mkdir(parents=True)
    (home_cfg / "session_secret").write_text("x", encoding="utf-8")
    (repo_dir / "webui_auth.json").write_text("{}", encoding="utf-8")
    assert auth_mod._unix_fallback_dir(repo_dir, home_cfg) == repo_dir


def test_unresolvable_home_does_not_block_a_usable_repo_data_dir(tmp_path, monkeypatch):
    repo_dir, _ = _dirs(tmp_path)

    def no_home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(auth_mod.Path, "home", staticmethod(no_home))
    assert auth_mod._home_config_dir() is None
    assert auth_mod._unix_fallback_dir(repo_dir, auth_mod._home_config_dir()) == repo_dir
