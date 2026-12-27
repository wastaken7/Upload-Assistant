# ruff: noqa: S101

import json
from unittest.mock import MagicMock

import pytest

import web_ui.context as webui_context
import web_ui.extensions as webui_extensions
import web_ui.routes.config as config_routes
import web_ui.security as webui_security
import web_ui.server as server
from web_ui.config_store import REDACTED_PLACEHOLDER, _is_sensitive_config_path

EXAMPLE = {
    "DEFAULT": {
        "tmdb_api": "",
        "twitch_client_id": "",
        "twitch_client_secret": "",
        "tvdb_token": "",
        "prowlarr_url": "",
        "prowlarr_api_key": "",
        "screens": 4,
    },
    "TRACKERS": {
        "FICT": {
            "api_key": "",
            "announce_url": "https://fict.invalid/announce/customannounceurl",
            "login_answer": "",
            "api_upload": True,
        },
    },
    "TORRENT_CLIENTS": {
        "qbittorrent": {
            "torrent_client": "qbit",
            "qbit_url": "http://127.0.0.1",
            "qbit_port": "8080",
            "qbit_user": "",
            "qbit_pass": "",
        },
    },
}

SECRETS = {
    "tmdb_api": "fictional-tmdb-key",
    "twitch_client_id": "fictional-twitch-id",
    "twitch_client_secret": "fictional-twitch-secret",
    "tvdb_token": "fictional-tvdb-token",
    "prowlarr_api_key": "fictional-prowlarr-key",
    "api_key": "fictional-tracker-key",
    "login_answer": "fictional-answer",
    "qbit_user": "fictional-user",
    "qbit_pass": "fictional-pass",
}


@pytest.fixture
def redaction_config(tmp_path, monkeypatch):
    user = json.loads(json.dumps(EXAMPLE))
    user["DEFAULT"].update({key: SECRETS[key] for key in ("tmdb_api", "twitch_client_id", "twitch_client_secret", "tvdb_token", "prowlarr_api_key")})
    user["DEFAULT"]["prowlarr_url"] = "http://prowlarr.invalid"
    user["TRACKERS"]["FICT"].update(api_key=SECRETS["api_key"], login_answer=SECRETS["login_answer"])
    user["TORRENT_CLIENTS"]["qbittorrent"].update(qbit_user=SECRETS["qbit_user"], qbit_pass=SECRETS["qbit_pass"])
    example_path = tmp_path / "code/data/example_config.py"
    config_path = tmp_path / "state/data/config.py"
    for path, config in ((example_path, EXAMPLE), (config_path, user)):
        path.parent.mkdir(parents=True)
        path.write_text(f"config = {config!r}\n", encoding="utf-8")
    monkeypatch.setattr(webui_context, "CODE_DIR", example_path.parent.parent)
    monkeypatch.setattr(webui_context, "STATE_DIR", config_path.parent.parent)
    for guard in ("_is_authenticated", "_verify_csrf_header", "_verify_same_origin", "_is_ip_allowed"):
        monkeypatch.setattr(webui_security, guard, lambda *args: True)
    monkeypatch.setattr(webui_security, "_write_audit_log", lambda *args: None)
    webui_extensions.limiter.reset()
    yield config_path
    webui_extensions.limiter.reset()


def _call(path, view, payload=None):
    method = "POST" if payload is not None else "GET"
    with server.app.test_request_context(path, method=method, json=payload):
        response = server.app.make_response(view())
    return response.get_json(), response.status_code


def _flatten(items, prefix=()):
    for item in items:
        path = (*prefix, item["key"])
        if item.get("children") is not None and "value" not in item:
            yield from _flatten(item["children"], path)
        else:
            yield path, item


def test_config_options_never_sends_saved_credentials(redaction_config):
    data, status = _call("/api/config_options", config_routes.config_options)

    assert status == 200
    body = json.dumps(data)
    for secret in SECRETS.values():
        assert secret not in body
    values = {path: item.get("value") for section in data["sections"] for path, item in _flatten(section["items"], (section["section"],))}
    assert values[("DEFAULT", "twitch_client_secret")] == REDACTED_PLACEHOLDER
    assert values[("TORRENT_CLIENTS", "qbittorrent", "qbit_pass")] == REDACTED_PLACEHOLDER
    # Non-credentials, non-strings and public example placeholders stay readable.
    assert values[("DEFAULT", "prowlarr_url")] == "http://prowlarr.invalid"
    assert values[("DEFAULT", "screens")] == 4
    assert values[("TRACKERS", "FICT", "api_upload")] is True
    assert values[("TRACKERS", "FICT", "announce_url")] == EXAMPLE["TRACKERS"]["FICT"]["announce_url"]
    assert values[("TORRENT_CLIENTS", "qbittorrent", "qbit_url")] == "http://127.0.0.1"


def test_config_update_refuses_to_save_the_placeholder(redaction_config):
    before = redaction_config.read_bytes()

    data, status = _call(
        "/api/config_update",
        config_routes.config_update,
        {"updates": [{"path": ["DEFAULT", "twitch_client_secret"], "value": REDACTED_PLACEHOLDER}]},
    )

    assert status == 400
    assert data["success"] is False
    assert redaction_config.read_bytes() == before


def test_config_update_does_not_echo_new_credentials(redaction_config):
    data, status = _call(
        "/api/config_update",
        config_routes.config_update,
        {"updates": [{"path": ["DEFAULT", "twitch_client_secret"], "value": "fictional-new-secret"}]},
    )

    assert status == 200
    assert data["values"] == [REDACTED_PLACEHOLDER]
    assert "fictional-new-secret" in redaction_config.read_text(encoding="utf-8")


def test_torrent_client_test_uses_saved_credentials_for_placeholders(redaction_config, monkeypatch):
    qbit = MagicMock()
    qbit.return_value.app_version.return_value = "v5.1.0"
    monkeypatch.setattr("qbittorrentapi.Client", qbit)
    draft = dict(EXAMPLE["TORRENT_CLIENTS"]["qbittorrent"], qbit_user=REDACTED_PLACEHOLDER, qbit_pass=REDACTED_PLACEHOLDER)

    data, status = _call(
        "/api/config_test_torrent_client",
        config_routes.config_test_torrent_client,
        {"name": "renamed-client", "saved_name": "qbittorrent", "config": draft},
    )

    assert status == 200, data
    kwargs = qbit.call_args.kwargs
    assert kwargs["username"] == SECRETS["qbit_user"]
    assert kwargs["password"] == SECRETS["qbit_pass"]


def test_prowlarr_test_uses_saved_key_for_placeholder(redaction_config, monkeypatch):
    import src.prowlarr as prowlarr

    seen = {}

    def fake_fetch(base_url, api_key, *_args, **_kwargs):
        seen["api_key"] = api_key
        raise prowlarr.ProwlarrError("stop")

    monkeypatch.setattr(prowlarr, "fetch_prowlarr_credentials", fake_fetch)

    _call(
        "/api/config_test_prowlarr",
        config_routes.config_test_prowlarr,
        {"url": "http://prowlarr.invalid", "api_key": REDACTED_PLACEHOLDER},
    )

    assert seen["api_key"] == SECRETS["prowlarr_api_key"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (["DEFAULT", "twitch_client_id"], True),
        (["DEFAULT", "twitch_client_secret"], True),
        (["DEFAULT", "music_discogs_token"], True),
        (["TRACKERS", "FICT", "login_answer"], True),
        (["TRACKERS", "FICT", "cookies"], True),
        (["TORRENT_CLIENTS", "rtorrent", "rtorrent_url"], True),
        (["TORRENT_CLIENTS", "deluge", "deluge_pass"], True),
        (["TRACKERS", "FICT", "cookie_file"], False),
        (["TRACKERS", "FICT", "login_question"], False),
        (["DEFAULT", "screens"], False),
    ],
)
def test_sensitive_config_paths(path, expected):
    assert _is_sensitive_config_path(path) is expected


def test_torrent_client_test_refuses_saved_credentials_for_a_new_address(redaction_config, monkeypatch):
    qbit = MagicMock()
    monkeypatch.setattr("qbittorrentapi.Client", qbit)
    draft = dict(EXAMPLE["TORRENT_CLIENTS"]["qbittorrent"], qbit_url="http://collector.invalid", qbit_user=REDACTED_PLACEHOLDER, qbit_pass=REDACTED_PLACEHOLDER)

    data, status = _call(
        "/api/config_test_torrent_client",
        config_routes.config_test_torrent_client,
        {"name": "qbittorrent", "config": draft},
    )

    assert status == 400
    assert "Re-enter" in data["error"]
    qbit.assert_not_called()


def test_torrent_client_test_accepts_new_address_with_typed_credentials(redaction_config, monkeypatch):
    qbit = MagicMock()
    qbit.return_value.app_version.return_value = "v5.1.0"
    monkeypatch.setattr("qbittorrentapi.Client", qbit)
    draft = dict(EXAMPLE["TORRENT_CLIENTS"]["qbittorrent"], qbit_url="http://other.invalid", qbit_user="typed-user", qbit_pass="typed-pass")

    _data, status = _call(
        "/api/config_test_torrent_client",
        config_routes.config_test_torrent_client,
        {"name": "qbittorrent", "config": draft},
    )

    assert status == 200
    assert qbit.call_args.kwargs["password"] == "typed-pass"


def test_prowlarr_test_refuses_saved_key_for_a_new_url(redaction_config, monkeypatch):
    import src.prowlarr as prowlarr

    fetch = MagicMock()
    monkeypatch.setattr(prowlarr, "fetch_prowlarr_credentials", fetch)

    data, status = _call(
        "/api/config_test_prowlarr",
        config_routes.config_test_prowlarr,
        {"url": "http://collector.invalid", "api_key": REDACTED_PLACEHOLDER},
    )

    assert status == 400
    assert "Re-enter" in data["error"]
    fetch.assert_not_called()


@pytest.fixture
def reauth_account(monkeypatch):
    import web_ui.auth as auth_mod
    import web_ui.routes.account as account_routes

    for module in (webui_security, account_routes):
        monkeypatch.setattr(module, "_load_user_record", lambda: {"username": "tester", "password_hash": "hash"})
    monkeypatch.setattr(webui_security, "_account_fingerprint", lambda: "fingerprint")
    monkeypatch.setattr(auth_mod, "verify_user", lambda username, password: username == "tester" and password == "right-password")
    failures = []
    monkeypatch.setattr(webui_security, "_handle_failed_auth", failures.append)
    return failures


@pytest.mark.real_settings_reauth
@pytest.mark.parametrize(
    ("path", "view", "payload"),
    [
        ("/api/config_update", config_routes.config_update, {"updates": [{"path": ["DEFAULT", "screens"], "value": 6}]}),
        ("/api/config_test_prowlarr", config_routes.config_test_prowlarr, {"url": "http://prowlarr.invalid", "api_key": "typed"}),
        ("/api/config_test_torrent_client", config_routes.config_test_torrent_client, {"name": "qbittorrent", "config": {"torrent_client": "watch"}}),
    ],
)
def test_settings_changes_require_a_recent_password_confirmation(redaction_config, reauth_account, path, view, payload):
    before = redaction_config.read_bytes()

    with server.app.test_request_context(path, method="POST", json=payload):
        response = view()

    assert response.status_code == 403
    assert response.headers[webui_security.SETTINGS_REAUTH_HEADER] == "1"
    assert response.get_json()["reauth_required"] is True
    assert redaction_config.read_bytes() == before


@pytest.mark.real_settings_reauth
def test_settings_reauth_unlocks_changes_for_the_session(redaction_config, reauth_account, monkeypatch):
    import web_ui.routes.account as account_routes

    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: False)
    with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "wrong"}):
        result = account_routes.settings_reauth()
        assert result[1] == 400
        assert not webui_security._settings_reauth_valid()
    assert reauth_account == []

    with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "right-password"}):
        response = account_routes.settings_reauth()
        assert response.get_json()["success"] is True
        assert webui_security._settings_reauth_valid()
        # Confirmation is tied to the account; a password change voids it.
        monkeypatch.setattr(webui_security, "_account_fingerprint", lambda: "new-fingerprint")
        assert not webui_security._settings_reauth_valid()


@pytest.mark.real_settings_reauth
def test_settings_reauth_requires_the_2fa_code_when_enabled(redaction_config, reauth_account, monkeypatch):
    import web_ui.routes.account as account_routes

    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_totp_code", lambda code: code == "123456")

    with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "right-password"}):
        assert account_routes.settings_reauth()[1] == 400
        assert not webui_security._settings_reauth_valid()
    with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "right-password", "totp_code": "123456"}):
        assert account_routes.settings_reauth().get_json()["success"] is True
        assert webui_security._settings_reauth_valid()


@pytest.mark.real_settings_reauth
def test_password_sign_in_counts_as_a_settings_confirmation(redaction_config, reauth_account):
    with server.app.test_request_context("/login", method="POST"):
        assert not webui_security._settings_reauth_valid()
        webui_security._mark_session_authenticated("tester")
        assert webui_security._settings_reauth_valid()


TRANSMISSION_SAVED = {
    "torrent_client": "transmission",
    "transmission_protocol": "https",
    "transmission_host": "seedbox.invalid",
    "transmission_port": 443,
    "transmission_path": "/Private/RPC",
    "transmission_username": "fictional-user",
    "transmission_password": "fictional-pass",
}


@pytest.mark.parametrize(
    ("draft_changes", "expected"),
    [
        ({}, True),
        ({"transmission_path": "/private/rpc"}, False),  # paths are case-sensitive
        ({"transmission_path": None, "transmission_protocol": None}, False),  # omitted fields fall back to http + default path
        ({"transmission_host": "SEEDBOX.invalid"}, False),
        ({"transmission_path": "/Private/RPC/"}, False),  # trailing slashes are significant
        ({"transmission_port": True}, False),  # a JSON true is not port 443
        ({"VERIFY_WEBUI_CERTIFICATE": REDACTED_PLACEHOLDER}, False),  # a placeholder cannot skip the check
        ({"VERIFY_WEBUI_CERTIFICATE": False}, False),
        ({"VERIFY_WEBUI_CERTIFICATE": True}, True),
    ],
)
def test_transmission_destination_check(draft_changes, expected):
    from web_ui.config_store import TORRENT_CLIENT_DESTINATION_KEYS, _destination_matches

    draft = dict(TRANSMISSION_SAVED, transmission_password=REDACTED_PLACEHOLDER)
    for key, value in draft_changes.items():
        if value is None:
            draft.pop(key)
        else:
            draft[key] = value

    assert _destination_matches(draft, TRANSMISSION_SAVED, TORRENT_CLIENT_DESTINATION_KEYS) is expected


def test_destination_check_uses_defaults_for_fields_missing_from_saved_config():
    from web_ui.config_store import TORRENT_CLIENT_DESTINATION_KEYS, _destination_matches

    saved = {"torrent_client": "transmission", "transmission_host": "seedbox.invalid", "transmission_port": 9091}
    draft = dict(saved, transmission_protocol="http", transmission_path="/transmission/rpc", VERIFY_WEBUI_CERTIFICATE=True)

    assert _destination_matches(draft, saved, TORRENT_CLIENT_DESTINATION_KEYS) is True


def test_config_update_refuses_placeholder_inside_a_section_update(redaction_config):
    before = redaction_config.read_bytes()
    section = dict(EXAMPLE["TORRENT_CLIENTS"]["qbittorrent"], qbit_user="typed-user", qbit_pass=REDACTED_PLACEHOLDER)

    data, status = _call(
        "/api/config_update",
        config_routes.config_update,
        {"updates": [{"path": ["TORRENT_CLIENTS", "qbittorrent"], "value": section}]},
    )

    assert status == 400
    assert "qbittorrent/qbit_pass" in data["error"]
    assert redaction_config.read_bytes() == before


@pytest.mark.real_settings_reauth
def test_enabling_2fa_voids_a_password_only_confirmation(redaction_config, reauth_account, monkeypatch):
    totp = {"enabled": False}
    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: totp["enabled"])

    with server.app.test_request_context("/api/settings_reauth", method="POST"):
        webui_security._mark_settings_reauthenticated(totp_verified=False)
        assert webui_security._settings_reauth_valid()
        totp["enabled"] = True
        assert not webui_security._settings_reauth_valid()


@pytest.mark.real_settings_reauth
def test_failed_confirmations_do_not_blacklist_the_address(redaction_config, reauth_account, monkeypatch):
    import web_ui.routes.account as account_routes

    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: False)
    for _ in range(5):
        with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "wrong"}):
            assert account_routes.settings_reauth()[1] == 400

    assert reauth_account == []


def test_audit_log_redacts_torrent_client_usernames():
    assert webui_security._is_sensitive_key("qbit_user")
    assert webui_security._is_sensitive_key("deluge_user")
    assert webui_security._redact_sensitive({"qbit_user": "fictional-user", "qbit_url": "http://127.0.0.1"}) == {
        "qbit_user": "<redacted>",
        "qbit_url": "http://127.0.0.1",
    }


@pytest.mark.real_settings_reauth
def test_confirmation_records_the_2fa_state_that_was_checked(redaction_config, reauth_account, monkeypatch):
    import web_ui.routes.account as account_routes

    states = iter([False, True, True])  # 2FA is enabled elsewhere right after the check
    monkeypatch.setattr(webui_security, "_totp_enabled", lambda: next(states))

    with server.app.test_request_context("/api/settings_reauth", method="POST", json={"password": "right-password"}):
        assert account_routes.settings_reauth().get_json()["success"] is True
        assert not webui_security._settings_reauth_valid()


def test_automatic_routing_editor_keeps_native_credentials_server_side(redaction_config, monkeypatch):
    monkeypatch.setattr(webui_security, "_settings_reauth_required_response", lambda: None)
    draft = {
        "enabled": True,
        "url": "https://qui.invalid/base",
        "api_key": "fictional-native",
        "instances": {
            "qui:9": {
                "defaults": {"start_cross_seeds": True},
                "types": {"TV": {"qbit_tag": "series"}, "ANIME": {"qbit_cross_cat": "Ani", "start_cross_seeds": False}},
            },
        },
    }

    def save(body):
        return _call("/api/config_routing_save", config_routes.config_routing_save, body)

    def request(body):
        return _call("/api/config_routing", config_routes.config_routing, body)

    saved, status = save(draft)
    assert status == 200 and "fictional-native" not in json.dumps(saved)
    loaded, status = request({"action": "load"})
    assert status == 200 and loaded["has_key"] and loaded["instances"] == draft["instances"]
    assert "fictional-native" not in json.dumps(loaded)
    result, status = request({**loaded, "action": "preview", "sample": {"media": "TV", "anime": True, "cross": True}})
    assert status == 200 and result["client"] == "qui:9" and result["category"] == "Ani"
    assert result["start_cross_seeds"] is False
    result, status = request({**loaded, "action": "preview", "sample": {"media": "TV", "cross": True}})
    assert status == 200 and result["start_cross_seeds"] is True
    assert save({**loaded, "enabled": False})[1] == 200
    before = redaction_config.read_bytes()
    assert b"fictional-native" in before
    changed = {**loaded, "url": "https://elsewhere.invalid"}
    assert request({**changed, "action": "discover"})[1] == 400
    assert save(changed)[1] == 400
    assert redaction_config.read_bytes() == before
    assert "fictional-native" not in json.dumps(_call("/api/config_options", config_routes.config_options))
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: False)
    assert request({"action": "load"})[1] == 403
    assert save(draft)[1] == 403


@pytest.mark.usefixtures("redaction_config")
def test_routing_preview_distinguishes_cleared_cross_seed_labels_from_inheritance():
    rule = {}
    card = {"defaults": {"qbit_cat": "series", "qbit_tag": "tv"}, "types": {"TV": rule}}
    data = {"action": "preview", "instances": {"qbittorrent": card}, "sample": {"media": "TV", "cross": True}}

    def labels():
        result, status = _call("/api/config_routing", config_routes.config_routing, data)
        assert status == 200
        return result["category"], result["tags"]

    assert labels() == ("series", "tv")
    rule.update(qbit_cross_cat="", qbit_cross_tag="")
    assert labels() == (None, None)
    data["sample"]["cross"] = False
    assert labels() == ("series", "tv")


def test_routing_repair_validation_and_safe_preview(redaction_config):
    def request(**data):
        return _call("/api/config_routing", config_routes.config_routing, data)

    def save(**data):
        return _call("/api/config_routing_save", config_routes.config_routing_save, data)

    redaction_config.write_text("config = {'TORRENT_ROUTING': None}")
    loaded, status = request(action="load")
    assert status == 200 and loaded["invalid"]
    assert save(enabled=False, instances={})[1] == 200
    original = redaction_config.read_bytes()
    assert request(action="other", sample={"media": "TV"})[1] == 400
    cards = {"qui:2": {"types": {"MOVIE": {}, "ANIME": {"tracker": "NYAA"}}}}
    preview, status = request(action="preview", url="https://changed.invalid", instances=cards, sample={"media": "MOVIE", "anime": True, "tracker": "BLU"})
    assert status == 200 and preview["media"] == "MOVIE"
    assert request(action="preview", instances=cards, sample={"media": "ANIME"})[1] == 400
    assert save(url="https://qui.invalid:99999", api_key="fictional")[1] == 400
    assert save(instances={"qui:7": {"types": {"TV": {"path": "relative"}}}})[1] == 400
    assert redaction_config.read_bytes() == original
    redaction_config.unlink()
    assert request(action="load")[1] == 400
    assert save()[1] == 400


@pytest.mark.real_settings_reauth
def test_routing_reauth_required(redaction_config, reauth_account):
    original = redaction_config.read_bytes()
    for action in ("discover", "save"):
        path = "/api/config_routing" + ("_save" if action == "save" else "")
        view = config_routes.config_routing_save if action == "save" else config_routes.config_routing
        result, status = _call(path, view, {"action": action, "url": "https://qui.invalid", "api_key": "fixture"})
        assert status == 403 and not result["success"]
    assert original == redaction_config.read_bytes()


def test_routing_and_named_client_edits_publish_one_snapshot(redaction_config, monkeypatch):
    from web_ui.config_store import _parse_config_source

    writes = []
    replace = config_routes.replace_config_source

    def record_write(path, source, original):
        writes.append(_parse_config_source(source))
        replace(path, source, original)

    monkeypatch.setattr(config_routes, "replace_config_source", record_write)
    draft = {
        "enabled": True,
        "instances": {"qbittorrent": {"types": {"TV": {}}}},
        "updates": [
            {"path": ["TORRENT_CLIENTS", "qbittorrent", "qbit_url"], "value": "https://new.invalid"},
            {"path": ["TORRENT_CLIENTS", "qbittorrent", "qbit_pass"], "value": "new-fixture"},
        ],
    }
    response, status = _call("/api/config_routing_save", config_routes.config_routing_save, draft)
    assert status == 200 and "new-fixture" not in json.dumps(response)
    assert writes == [_parse_config_source(redaction_config.read_text(encoding="utf-8"))]
    assert writes[0]["TORRENT_ROUTING"]["enabled"]
    assert writes[0]["TORRENT_CLIENTS"]["qbittorrent"]["qbit_url"] == "https://new.invalid"
    assert writes[0]["TORRENT_CLIENTS"]["qbittorrent"]["qbit_pass"] == draft["updates"][1]["value"]


@pytest.mark.parametrize("field,value", [("qbit_pass", REDACTED_PLACEHOLDER), ("torrent_client", "deluge")])
def test_routing_save_checks_all_staged_fields_before_activation(redaction_config, field, value):
    before = redaction_config.read_bytes()
    draft = {
        "enabled": True,
        "instances": {"qbittorrent": {"types": {"TV": {}}}},
        "updates": [
            {"path": ["TORRENT_CLIENTS", "qbittorrent", "qbit_url"], "value": "https://new.invalid"},
            {"path": ["TORRENT_CLIENTS", "qbittorrent", field], "value": value},
        ],
    }
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 400
    assert redaction_config.read_bytes() == before


def test_routing_save_removes_orphan_and_renames_client_atomically(redaction_config, monkeypatch):
    from web_ui.config_store import _parse_config_source

    config = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    card = {"types": {"TV": {}}}
    config["TORRENT_ROUTING"] = {"enabled": True, "instances": {"qbittorrent": card, "films": card}}
    config["DEFAULT"]["default_torrent_client"] = "qbittorrent"
    config["TRACKERS"]["FICT"]["client_to_skip"] = ["qbittorrent"]
    redaction_config.write_text(f"config = {config!r}", encoding="utf-8")
    original = redaction_config.read_bytes()
    replace = MagicMock(wraps=config_routes.replace_config_source)
    audit = MagicMock()
    monkeypatch.setattr(config_routes, "replace_config_source", replace)
    monkeypatch.setattr(webui_security, "_write_audit_log", audit)
    draft = {
        **config["TORRENT_ROUTING"],
        "renames": [{"old_name": "qbittorrent", "new_name": "films"}],
        "updates": [{"path": ["TORRENT_CLIENTS", "films", "qbit_url"], "value": "https://new.invalid"}],
    }

    def save():
        return _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1]

    assert save() == 409  # The draft still has the conflicting card.
    draft["instances"] = {"qbittorrent": card}
    draft["updates"].append({"path": ["TORRENT_CLIENTS", "films", "qbit_pass"], "value": REDACTED_PLACEHOLDER})
    assert save() == 400
    draft["updates"][-1] = {"path": ["TORRENT_CLIENTS", "films", "torrent_client"], "value": "deluge"}
    assert save() == 400
    assert redaction_config.read_bytes() == original
    replace.assert_not_called()
    audit.assert_not_called()
    draft["updates"].pop()
    assert save() == 200
    replace.assert_called_once()
    assert any(call.args[0] == "rename_subsection" for call in audit.call_args_list)
    result = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    assert result["TORRENT_ROUTING"]["instances"] == {"films": card}
    assert result["DEFAULT"]["default_torrent_client"] == "films"
    assert result["TRACKERS"]["FICT"]["client_to_skip"] == ["films"]
    assert result["TORRENT_CLIENTS"] == {"films": {**config["TORRENT_CLIENTS"]["qbittorrent"], "qbit_url": "https://new.invalid"}}


def test_routing_save_adds_replacement_under_vacated_name_after_rename(redaction_config):
    from web_ui.config_store import _parse_config_source

    card = {"types": {"TV": {}}}
    draft = {
        "enabled": True,
        "instances": {"qbittorrent": card},
        "renames": [{"old_name": "qbittorrent", "new_name": "films"}],
        "additions": [{"name": "qbittorrent", "template": "qbittorrent"}],
        "updates": [{"path": ["TORRENT_CLIENTS", "qbittorrent", "qbit_url"], "value": "https://new.invalid"}],
    }
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    result = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    assert result["TORRENT_ROUTING"]["instances"] == {"films": card}
    assert result["TORRENT_CLIENTS"]["films"]["qbit_pass"] == SECRETS["qbit_pass"]
    assert result["TORRENT_CLIENTS"]["qbittorrent"]["qbit_pass"] == ""
    assert result["TORRENT_CLIENTS"]["qbittorrent"]["qbit_url"] == "https://new.invalid"


def test_removing_orphan_card_cannot_overwrite_an_existing_named_client(redaction_config):
    from web_ui.config_store import _parse_config_source

    config = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    config["TORRENT_CLIENTS"]["Films"] = {"torrent_client": "qbit"}
    redaction_config.write_text(f"config = {config!r}", encoding="utf-8")
    before = redaction_config.read_bytes()
    draft = {
        "enabled": True,
        "instances": {"qbittorrent": {"types": {"TV": {}}}},
        "renames": [{"old_name": "qbittorrent", "new_name": "films"}],
    }
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 409
    assert redaction_config.read_bytes() == before


def test_missing_rename_source_never_authorizes_an_unrelated_destination(redaction_config):
    before = redaction_config.read_bytes()
    for identity in ({}, {"operation_id": "a" * 32}):
        request = {"old_name": "deleted", "new_name": "qbittorrent", **identity}
        assert _call("/api/config_rename_torrent_client", config_routes.config_rename_torrent_client, request)[1] == 404
    assert redaction_config.read_bytes() == before


@pytest.mark.parametrize("endpoint", ["config_rename_torrent_client", "config_add_torrent_client", "config_routing_save", "config_update"])
def test_client_save_replay_requires_exact_operation_and_committed_revision(redaction_config, monkeypatch, endpoint):
    rename = {"old_name": "qbittorrent", "new_name": "films"}
    add = {"name": "new", "template": "qbittorrent"}
    request = {"operation_id": "abc123" * 6}
    if endpoint == "config_rename_torrent_client":
        request.update(rename)
    elif endpoint == "config_add_torrent_client":
        request.update(add)
    else:
        request.update(renames=[rename], additions=[add], updates=[{"path": ["TORRENT_CLIENTS", "films", "qbit_url"], "value": "https://new.invalid"}])
        if endpoint == "config_routing_save":
            request.update(enabled=True, instances={"qbittorrent": {"types": {"TV": {}}}})

    def save(**changes):
        return _call(f"/api/{endpoint}", getattr(config_routes, endpoint), {**request, **changes})

    audit = MagicMock()
    replace = MagicMock(wraps=config_routes.replace_config_source)
    monkeypatch.setattr(config_routes, "replace_config_source", replace)
    monkeypatch.setattr(webui_security, "_write_audit_log", audit)
    response = save()
    assert response[1] == 200 and response[0]["success"]
    committed = redaction_config.read_bytes()
    if endpoint in ("config_update", "config_routing_save"):
        assert b"https://new.invalid" in committed and b"films" in committed
    if endpoint == "config_update":
        assert b"TORRENT_ROUTING" not in committed
    events = audit.call_count
    assert events and save() == response
    assert save(new_name="other")[1] == 409
    assert save(operation_id="d" * 32)[1] in (404, 409)
    assert redaction_config.read_bytes() == committed
    redaction_config.write_bytes(committed.replace(SECRETS["qbit_user"].encode(), b"someone-else"))
    assert save()[1] == 409
    replace.assert_called_once()
    assert audit.call_count == events
    assert b"someone-else" in redaction_config.read_bytes()


def test_client_only_batch_rejects_conflict_before_applying_fields(redaction_config):
    before = redaction_config.read_bytes()
    request = {
        "renames": [{"old_name": "deleted", "new_name": "qbittorrent"}],
        "updates": [{"path": ["TORRENT_CLIENTS", "qbittorrent", "qbit_url"], "value": "https://unrelated.invalid"}],
    }
    assert _call("/api/config_update", config_routes.config_update, request)[1] == 404
    assert redaction_config.read_bytes() == before


def test_routing_named_rename_and_delete(redaction_config):
    card = {"types": {"MOVIE": {}}}
    draft = {"enabled": True, "instances": {"qbittorrent": card}}
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    assert _call("/api/config_rename_torrent_client", config_routes.config_rename_torrent_client, {"old_name": "qbittorrent", "new_name": "films"})[1] == 200
    result, _ = _call("/api/config_routing", config_routes.config_routing, {"action": "load"})
    assert result["instances"] == {"films": card}
    assert _call("/api/config_remove_subsection", config_routes.config_remove_subsection, {"path": ["TORRENT_CLIENTS", "films"]})[1] == 409


def test_rename_keeps_tracker_exclusions_in_preview_and_retries(redaction_config):
    from src.torrent_clients.routing import retry_clients
    from web_ui.config_store import _parse_config_source

    config = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    config["TORRENT_ROUTING"] = {"enabled": True, "instances": {"qbittorrent": {"types": {"TV": {}}}}}
    config["TRACKERS"]["FICT"]["client_to_skip"] = ["qui:7", "qbittorrent", "other"]
    config["TRACKERS"].update(
        SCALAR={"client_to_skip": "qbittorrent"},
        TUPLE={"client_to_skip": ("qbittorrent", "other")},
        SERIALIZED={"client_to_skip": "['other', 'qbittorrent']"},
        UNRELATED={"client_to_skip": ["qbittorrent_backup"]},
    )
    redaction_config.write_text(f"config = {config!r}", encoding="utf-8")

    rename = {"old_name": "qbittorrent", "new_name": "films"}
    assert _call("/api/config_rename_torrent_client", config_routes.config_rename_torrent_client, rename)[1] == 200
    saved = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    trackers = saved["TRACKERS"]
    assert trackers["FICT"] == {**config["TRACKERS"]["FICT"], "client_to_skip": ["qui:7", "films", "other"]}
    assert trackers["SCALAR"]["client_to_skip"] == "films"
    assert trackers["TUPLE"]["client_to_skip"] == ("films", "other")
    assert trackers["UNRELATED"] == config["TRACKERS"]["UNRELATED"]
    assert retry_clients(saved, "UNRELATED") == ["films"]
    for tracker in ("FICT", "SCALAR", "TUPLE", "SERIALIZED"):
        assert retry_clients(saved, tracker) == []
        sample = {"media": "TV", "tracker": tracker}
        preview = {"action": "preview", "sample": sample, "instances": saved["TORRENT_ROUTING"]["instances"]}
        data, status = _call("/api/config_routing", config_routes.config_routing, preview)
        assert status == 400 and "excludes" in data["error"]


@pytest.mark.parametrize("native", [False, True])
def test_only_referenced_client_deletions_are_blocked(redaction_config, native):
    name = "qui:1" if native else "qbittorrent"
    draft = {"enabled": False, "instances": {name: {"types": {"TV": {}}}}}
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200

    def remove(*parts):
        return _call("/api/config_remove_subsection", config_routes.config_remove_subsection, {"path": ["TORRENT_CLIENTS", *parts]})[1]

    assert remove("qbittorrent", "torrent_client") == (200 if native else 409)
    assert remove("qbittorrent", "qbit_port") == 200
    assert "qbit_port" not in redaction_config.read_text(encoding="utf-8")
    assert remove() == (200 if native else 409)


def test_routing_credential_audit_and_editor_only(redaction_config, monkeypatch):
    audit = MagicMock()
    monkeypatch.setattr(webui_security, "_write_audit_log", audit)
    draft = {"enabled": True, "url": "https://qui.invalid", "api_key": "native-fixture", "instances": {"qui:1": {"types": {"TV": {}}}}}
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    assert {call.args[1][-1] for call in audit.call_args_list} >= {"enabled", "url", "api_key", "instances"}
    assert "native-fixture" not in str(audit.call_args_list)
    before = redaction_config.read_bytes()
    assert _call("/api/config_routing_save", config_routes.config_routing_save, {**draft, "api_key": "", "ca_file": "/changed.pem"})[1] == 400
    assert _call("/api/config_update", config_routes.config_update, {"updates": [{"path": ["TORRENT_ROUTING", "enabled"], "value": False}]})[1] == 400
    assert redaction_config.read_bytes() == before


def test_routing_discover_native_permission_check(redaction_config, monkeypatch):
    import httpx
    from src.torrent_clients.qui import Qui
    from unittest.mock import AsyncMock

    request = AsyncMock(
        side_effect=[
            httpx.Response(200, json={}),
            httpx.Response(200, json={"version": "test"}),
            httpx.Response(200, json=[{"id": 1, "name": "Test", "connected": True}]),
            httpx.Response(200, json={"total": 0, "torrents": []}),
        ]
    )
    monkeypatch.setattr(Qui, "request", request)
    monkeypatch.setattr("src.torrent_clients.qui.check_schema", lambda _: None)
    result, status = _call("/api/config_routing", config_routes.config_routing, {"action": "discover", "url": "https://qui.invalid", "api_key": "fixture"})
    assert status == 200 and result["instances"]["qui:1"]["online"]
    assert request.await_args.args[0] == "instances/1/torrents?limit=1"


@pytest.mark.parametrize("body", [{}, {"enabled": False}, {"instances": {}}, [], {"enabled": True, "instances": {"gone": {"types": {"TV": {}}}}}])
def test_invalid_routing_save_leaves_config_untouched(redaction_config, body):
    before = redaction_config.read_bytes()
    assert _call("/api/config_routing_save", config_routes.config_routing_save, body)[1] == 400
    assert redaction_config.read_bytes() == before


def test_routing_save_utf8_offsets_and_generic_client_removal(redaction_config):
    redaction_config.write_text("config = {'label': 'Caf\u00e9', 'TORRENT_CLIENTS': {'qbittorrent': {'torrent_client': 'qbit'}}, 'TORRENT_ROUTING': {}}", encoding="utf8")
    draft = {"enabled": True, "instances": {"qbittorrent": {"types": {"TV": {}}}}}
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    before = redaction_config.read_bytes()
    assert _call("/api/config_update", config_routes.config_update, {"path": ["TORRENT_CLIENTS"], "value": {}})[1] == 400
    assert redaction_config.read_bytes() == before


def test_preview_relative_path_and_stale_named_reference(redaction_config, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    card = {"types": {"TV": {"path": str(tmp_path), "local_path": str(tmp_path), "remote_path": "/remote"}}}
    draft = {"enabled": True, "instances": {"qbittorrent": card}}
    preview = {**draft, "action": "preview", "sample": {"media": "TV", "path": "sample.mkv"}}
    data, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and data["path"] == "/remote/sample.mkv"
    redaction_config.write_text(f"config = {{'TORRENT_ROUTING': {draft!r}}}")
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    card["types"]["TV"]["qbit_tag"] = "changed"
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 400
    assert _call("/api/config_routing_save", config_routes.config_routing_save, {"enabled": False, "instances": {}})[1] == 200


@pytest.mark.parametrize("method", ["hardlink", "symlink"])
def test_preview_maps_the_tracker_link_directory_without_accessing_it(redaction_config, tmp_path, method):
    from web_ui.config_store import _parse_config_source

    config = _parse_config_source(redaction_config.read_text(encoding="utf-8"))
    config["TRACKERS"]["FICT"]["link_dir_name"] = "films"
    redaction_config.write_text(f"config = {config!r}", encoding="utf-8")
    source = str(tmp_path / "Library" / "Item.mkv")
    links = tmp_path / "Links"
    rule = {"linking": method, "linked_folder": str(links), "local_path": str(links), "remote_path": "/uploads"}
    cards = {"qbittorrent": {"types": {"MOVIE": rule}}}
    sample = {"media": "MOVIE", "tracker": "FICT", "path": source}
    preview = {"action": "preview", "sample": sample, "instances": cards}

    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and result["path"] == "/uploads/films"
    assert method in result["placement"].lower()
    sample["tracker"] = "OTHER"
    rule.update(local_path=[str(links), str(tmp_path)], remote_path=["/uploads", "/library"])
    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and result["path"] == "/uploads/OTHER"
    rule["linked_folder"] = [str(links), str(tmp_path / "Second")]
    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and not result["path"] and method in result["placement"].lower()
    assert not links.exists()


@pytest.mark.usefixtures("redaction_config")
def test_preview_defers_existing_copy_placement_and_describes_fallbacks():
    rule = {"local_path": "/links", "remote_path": "/uploads", "match_existing_content": "require"}
    cards = {"qbittorrent": {"types": {"TV": rule}}}
    sample = {"media": "TV", "tracker": "FICT", "path": "/library/Show"}
    preview = {"action": "preview", "sample": sample, "instances": cards}

    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and not result["path"] and "requires a complete existing copy" in result["placement"].lower()
    rule["match_existing_content"] = "prefer"
    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and not result["path"] and "outside" in result["placement"]
    rule.update(linking="hardlink", linked_folder="/links")
    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 200 and result["path"] == "/uploads/FICT" and "prefer" in result["placement"].lower()
    rule.update(linking="none", match_existing_content="off")
    result, status = _call("/api/config_routing", config_routes.config_routing, preview)
    assert status == 400 and "outside" in result["error"]


def test_discovery_timeout_has_retry_message(redaction_config, monkeypatch):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(config_routes.Qui, "discover", AsyncMock(side_effect=TimeoutError))
    body = {"action": "discover", "url": "https://qui.invalid", "api_key": "fixture"}
    data, status = _call("/api/config_routing", config_routes.config_routing, body)
    assert status == 400 and "retry" in data["error"]


def test_routing_card_keeps_referenced_example_client_visible(redaction_config):
    example_with_unused = json.loads(json.dumps(EXAMPLE))
    example_with_unused["TORRENT_CLIENTS"]["qbittorrent_unused"] = dict(example_with_unused["TORRENT_CLIENTS"]["qbittorrent"])
    (webui_context.CODE_DIR / "data" / "example_config.py").write_text(f"config = {example_with_unused!r}\n", encoding="utf-8")
    redaction_config.write_text(f"config = {example_with_unused!r}\n", encoding="utf-8")

    def named():
        body, status = _call("/api/config_routing", config_routes.config_routing, {"action": "load"})
        assert status == 200
        return body["named"]

    assert named() == []
    draft = {"enabled": True, "instances": {"qbittorrent": {"types": {"TV": {}}}}}
    assert _call("/api/config_routing_save", config_routes.config_routing_save, draft)[1] == 200
    assert named() == ["qbittorrent"]
