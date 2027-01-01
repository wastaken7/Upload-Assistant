# ruff: noqa: S101
import json
import logging
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

import web_ui.config_store as webui_config_store
import web_ui.security as webui_security
from src import notifications
from src.meta import Meta
from src.notifications import Notification

DISCORD_URL = "https://discord.com/api/webhooks/123/discord-secret-part"
TELEGRAM_TOKEN = "123456:telegram-secret-token"  # noqa: S105
NTFY_TOKEN = "tk_ntfy-secret-token"  # noqa: S105
NTFY_TOPIC = "secret-topic-name"
PUSHOVER_USER = "pushover-user-secret"
PUSHOVER_TOKEN = "pushover-app-secret"  # noqa: S105
SECRETS = (DISCORD_URL, "discord-secret-part", TELEGRAM_TOKEN, NTFY_TOKEN, NTFY_TOPIC, PUSHOVER_USER, PUSHOVER_TOKEN)


def _config(**overrides: Any) -> dict[str, Any]:
    default: dict[str, Any] = {
        "notifications_enabled": True,
        "notification_events": list(notifications.ALL_EVENTS),
        "notification_timeout": 5,
        "notify_discord_webhook_url": "",
        "notify_telegram_bot_token": "",
        "notify_telegram_chat_id": "",
        "notify_ntfy_server": "https://ntfy.sh",
        "notify_ntfy_topic": "",
        "notify_ntfy_token": "",
        "notify_pushover_user_key": "",
        "notify_pushover_app_token": "",
    }
    default.update(overrides)
    return {"DEFAULT": default}


def _all_services(**overrides: Any) -> dict[str, Any]:
    return _config(
        notify_discord_webhook_url=DISCORD_URL,
        notify_telegram_bot_token=TELEGRAM_TOKEN,
        notify_telegram_chat_id="-100123",
        notify_ntfy_topic=NTFY_TOPIC,
        notify_ntfy_token=NTFY_TOKEN,
        notify_pushover_user_key=PUSHOVER_USER,
        notify_pushover_app_token=PUSHOVER_TOKEN,
        **overrides,
    )


@pytest.fixture
def requests_seen(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(notifications, "_make_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    return seen


def _note() -> Notification:
    return Notification(
        notifications.EVENT_UPLOAD_SUCCESS, "Uploaded to AITHER", ("Example.Release.2024.1080p", "AITHER: https://aither.cc/torrents/1"), "https://aither.cc/torrents/1"
    )


def test_discord_request_shape(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_discord_webhook_url=DISCORD_URL), _note())

    assert len(requests_seen) == 1
    request = requests_seen[0]
    assert request.method == "POST"
    assert str(request.url) == DISCORD_URL
    body = json.loads(request.content)
    embed = body["embeds"][0]
    assert embed["title"] == "Uploaded to AITHER"
    assert "Example.Release.2024.1080p" in embed["description"]
    assert embed["url"] == "https://aither.cc/torrents/1"
    assert body["allowed_mentions"] == {"parse": []}


def test_telegram_request_shape(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_telegram_bot_token=TELEGRAM_TOKEN, notify_telegram_chat_id="-100123"), _note())

    request = requests_seen[0]
    assert str(request.url) == f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    body = json.loads(request.content)
    assert body["chat_id"] == "-100123"
    assert body["text"].startswith("Uploaded to AITHER\nExample.Release.2024.1080p")
    assert "parse_mode" not in body


def test_ntfy_request_shape(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_ntfy_server="https://ntfy.example.org/", notify_ntfy_topic=NTFY_TOPIC, notify_ntfy_token=NTFY_TOKEN), _note())

    request = requests_seen[0]
    assert str(request.url) == "https://ntfy.example.org/"
    assert request.headers["Authorization"] == f"Bearer {NTFY_TOKEN}"
    body = json.loads(request.content)
    assert body["topic"] == NTFY_TOPIC
    assert body["title"] == "Uploaded to AITHER"
    assert body["click"] == "https://aither.cc/torrents/1"
    assert body["tags"] == ["white_check_mark"]


def test_ntfy_without_token_sends_no_authorization(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_ntfy_topic=NTFY_TOPIC), Notification(notifications.EVENT_UPLOAD_FAILED, "Upload failed", ("Ünïcode.Release",)))

    request = requests_seen[0]
    assert str(request.url) == "https://ntfy.sh/"
    assert "Authorization" not in request.headers
    assert json.loads(request.content)["message"] == "Ünïcode.Release"


def test_pushover_request_shape(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_pushover_user_key=PUSHOVER_USER, notify_pushover_app_token=PUSHOVER_TOKEN), _note())

    request = requests_seen[0]
    assert str(request.url) == "https://api.pushover.net/1/messages.json"
    form = parse_qs(request.content.decode())
    assert form["token"] == [PUSHOVER_TOKEN]
    assert form["user"] == [PUSHOVER_USER]
    assert form["title"] == ["Uploaded to AITHER"]
    assert form["url"] == ["https://aither.cc/torrents/1"]


def test_every_configured_service_is_called(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_all_services(), _note())

    hosts = sorted(request.url.host for request in requests_seen)
    assert hosts == ["api.pushover.net", "api.telegram.org", "discord.com", "ntfy.sh"]


def test_incomplete_or_invalid_services_are_skipped(caplog: pytest.LogCaptureFixture) -> None:
    config = _config(
        notify_discord_webhook_url="http://insecure.example/webhook",
        notify_telegram_bot_token=TELEGRAM_TOKEN,
        notify_pushover_app_token=PUSHOVER_TOKEN,
    )

    assert notifications.configured_services(config) == []
    for secret in SECRETS:
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({"notifications_enabled": False}, frozenset()),
        ({"notification_events": ["upload_failed", "nope"]}, frozenset({"upload_failed"})),
        ({"notification_events": "upload_success, dupes_found"}, frozenset({"upload_success", "dupes_found"})),
        ({"notification_events": []}, frozenset()),
    ],
)
def test_enabled_events(settings: dict[str, Any], expected: frozenset[str]) -> None:
    assert notifications.enabled_events(_config(**settings)) == expected


def test_missing_settings_mean_disabled() -> None:
    assert notifications.enabled_events({}) == frozenset()
    assert notifications.enabled_events({"DEFAULT": {}}) == frozenset()


def _meta(**overrides: Any) -> Meta:
    statuses = {
        "AITHER": {"upload": True, "upload_success": True, "torrent_link": "https://aither.cc/torrents/42", "torrent_id": "42"},
        "BLU": {"upload": True, "upload_success": False, "status_message": "[red]API error: 500[/red]"},
        "LST": {"upload": False, "dupe": True, "dupe_count": 2},
        "ULCX": {"upload": False, "banned": True},
        "OE": {"upload": False, "skipped": True},
        "MANUAL": {"upload": True, "upload_success": True},
    }
    values: dict[str, Any] = {"name": "Example.Release.2024.1080p", "tracker_status": statuses, "we_are_uploading": True, "debug": False}
    values.update(overrides)
    return Meta(**values)


def test_item_notifications_group_events() -> None:
    notes = {note.event: note for note in notifications.item_notifications(_meta())}

    assert set(notes) == {"upload_success", "upload_failed", "dupes_found"}
    success = notes["upload_success"]
    assert success.title == "Uploaded to AITHER"
    assert success.lines == ("Example.Release.2024.1080p", "AITHER: https://aither.cc/torrents/42")
    assert success.url == "https://aither.cc/torrents/42"
    assert notes["upload_failed"].lines == ("Example.Release.2024.1080p", "BLU: API error: 500")
    assert notes["dupes_found"].lines == ("Example.Release.2024.1080p", "LST: 2 possible duplicates")


@pytest.mark.parametrize("choices", [[], ["[red]", "my [box]"]])
def test_preflight_notification_preserves_literal_clients(choices):
    message = "Upload held before posting. Already on [red], routed to my [box] (MOVIE)."
    status = {"upload_success": False, "status_message": message, "retry_clients": choices}
    (note,) = notifications.item_notifications(_meta(tracker_status={"TEST": status}))
    assert note.lines[1] == f"TEST: {message}"


def test_debug_run_sends_no_success() -> None:
    events = {note.event for note in notifications.item_notifications(_meta(debug=True))}

    assert "upload_success" not in events
    assert "upload_failed" in events


def test_approved_upload_without_result_is_failed_only_after_upload_started() -> None:
    statuses = {"AITHER": {"upload": True, "error_reason": "timeout"}}

    started = notifications.item_notifications(_meta(tracker_status=statuses))
    assert [(note.event, note.lines[-1]) for note in started] == [("upload_failed", "AITHER: timeout")]
    assert notifications.item_notifications(_meta(tracker_status=statuses, we_are_uploading=False)) == []


def test_multiple_successes_share_one_notification_without_click_url() -> None:
    statuses = {
        "AITHER": {"upload": True, "upload_success": True, "torrent_link": "https://aither.cc/torrents/1"},
        "BLU": {"upload": True, "upload_success": True},
    }

    (note,) = notifications.item_notifications(_meta(tracker_status=statuses))
    assert note.title == "Uploaded to AITHER, BLU"
    assert note.lines[1:] == ("AITHER: https://aither.cc/torrents/1", "BLU")
    assert note.url == ""


def test_notify_item_finished_filters_events(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[Notification] = []
    monkeypatch.setattr(notifications._dispatcher, "submit", lambda _config, note: queued.append(note))

    notifications.notify_item_finished(_meta(), _config(notify_ntfy_topic=NTFY_TOPIC, notification_events=["dupes_found"]))
    assert [note.event for note in queued] == ["dupes_found"]

    queued.clear()
    notifications.notify_item_finished(_meta(), _config(notify_ntfy_topic=NTFY_TOPIC, notifications_enabled=False))
    notifications.notify_item_finished(_meta(), _config())  # enabled but no service configured
    assert queued == []


def test_waiting_for_input_respects_event_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[Notification] = []
    monkeypatch.setattr(notifications._dispatcher, "submit", lambda _config, note: queued.append(note))
    meta = Meta(name="Example.Release")

    notifications.notify_waiting_for_input(meta, _config(notify_ntfy_topic=NTFY_TOPIC, notification_events=["upload_success"]))
    assert queued == []

    notifications.notify_waiting_for_input(meta, _config(notify_ntfy_topic=NTFY_TOPIC))
    assert [note.event for note in queued] == ["waiting_for_input"]
    assert "Example.Release" in queued[0].lines


def test_one_failing_service_does_not_stop_the_others(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="UploadAssistant")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "api.telegram.org":
            raise httpx.ConnectError(f"could not connect to {request.url}", request=request)
        if request.url.host == "discord.com":
            raise httpx.ReadTimeout("timed out", request=request)
        if request.url.host == "ntfy.sh":
            return httpx.Response(500, text=f"bad topic {NTFY_TOPIC}")
        return httpx.Response(200)

    monkeypatch.setattr(notifications, "_make_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))

    notifications.deliver(_all_services(), _note())

    assert sorted(seen) == ["api.pushover.net", "api.telegram.org", "discord.com", "ntfy.sh"]
    assert "Telegram notification failed: ConnectError" in caplog.text
    assert "Discord notification timed out" in caplog.text
    assert "ntfy notification failed: HTTP 500" in caplog.text
    for secret in SECRETS:
        assert secret not in caplog.text


def test_unexpected_errors_are_contained(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    def broken_client(_timeout: float) -> httpx.Client:
        raise RuntimeError(f"boom {TELEGRAM_TOKEN}")

    monkeypatch.setattr(notifications, "_make_client", broken_client)
    notifications.deliver(_all_services(), _note())

    class BrokenMeta:
        def get(self, _key: str, _default: Any = None) -> Any:
            raise RuntimeError("broken meta")

    notifications.notify_item_finished(BrokenMeta(), _all_services())  # type: ignore[arg-type]
    notifications.notify_waiting_for_input(BrokenMeta(), _all_services())  # type: ignore[arg-type]
    notifications.send({"DEFAULT": None}, _note())  # type: ignore[dict-item]

    assert TELEGRAM_TOKEN not in caplog.text


def test_background_delivery_does_not_block_and_flushes(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    delivered: list[str] = []

    def slow_deliver(_config: Any, note: Notification) -> None:
        release.wait(5)
        delivered.append(note.title)

    monkeypatch.setattr(notifications, "deliver", slow_deliver)
    config = _config(notify_ntfy_topic=NTFY_TOPIC)

    notifications.send(config, _note())  # returns immediately although delivery is blocked
    assert delivered == []
    assert notifications.flush(timeout=0.05) is False

    release.set()
    assert notifications.flush(timeout=5) is True
    assert delivered == ["Uploaded to AITHER"]


def test_end_to_end_queue_uses_http(requests_seen: list[httpx.Request]) -> None:
    notifications.notify_item_finished(_meta(), _config(notify_ntfy_topic=NTFY_TOPIC))

    assert notifications.flush(timeout=5) is True
    titles = sorted(json.loads(request.content)["title"] for request in requests_seen)
    assert titles == ["Duplicates found on 1 tracker", "Upload failed on 1 tracker", "Uploaded to AITHER"]


@pytest.mark.parametrize(
    "key",
    [
        "notify_discord_webhook_url",
        "notify_telegram_bot_token",
        "notify_ntfy_topic",
        "notify_ntfy_token",
        "notify_pushover_user_key",
        "notify_pushover_app_token",
    ],
)
def test_secret_settings_are_redacted_in_webui(key: str) -> None:
    # The config API response and the config audit log use separate key lists.
    assert webui_config_store._is_sensitive_config_path(["DEFAULT", key])
    assert webui_security._is_sensitive_key(key)


def test_ntfy_topic_is_redacted_in_webui_javascript() -> None:
    source = (Path(__file__).resolve().parents[1] / "web_ui" / "static" / "js" / "config_app.js").read_text(encoding="utf-8")
    pattern_line = next(line for line in source.splitlines() if line.strip().startswith("/(api|"))
    assert "ntfy_topic" in pattern_line


@pytest.mark.parametrize("server", ["http://ntfy.example.org", "http://192.168.1.10:8080"])
def test_ntfy_token_is_not_sent_over_cleartext_http(server: str, requests_seen: list[httpx.Request], caplog: pytest.LogCaptureFixture) -> None:
    notifications._warned.clear()
    with caplog.at_level(logging.WARNING):
        notifications.deliver(_config(notify_ntfy_server=server, notify_ntfy_topic=NTFY_TOPIC, notify_ntfy_token=NTFY_TOKEN), _note())

    assert requests_seen == []
    assert "https" in caplog.text
    assert NTFY_TOKEN not in caplog.text
    assert NTFY_TOPIC not in caplog.text


@pytest.mark.parametrize("server", ["http://localhost:8080", "http://127.0.0.1", "http://[::1]:2586", "http://ntfy.localhost"])
def test_ntfy_token_allowed_over_http_to_loopback(server: str, requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_ntfy_server=server, notify_ntfy_topic=NTFY_TOPIC, notify_ntfy_token=NTFY_TOKEN), _note())

    assert len(requests_seen) == 1
    assert requests_seen[0].headers["Authorization"] == f"Bearer {NTFY_TOKEN}"


def test_ntfy_without_token_may_use_http(requests_seen: list[httpx.Request]) -> None:
    notifications.deliver(_config(notify_ntfy_server="http://ntfy.example.org", notify_ntfy_topic=NTFY_TOPIC), _note())

    assert len(requests_seen) == 1
    assert "Authorization" not in requests_seen[0].headers


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_logged_as_failure_and_not_followed(status: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, headers={"Location": "https://login.proxy.example/auth?next=/"})

    monkeypatch.setattr(notifications, "_make_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout))
    with caplog.at_level(logging.DEBUG):
        notifications.deliver(_config(notify_ntfy_topic=NTFY_TOPIC, notify_ntfy_token=NTFY_TOKEN), _note())

    assert len(seen) == 1
    assert "notification sent" not in caplog.text
    assert f"ntfy notification failed: HTTP {status}" in caplog.text
    assert "login.proxy.example" in caplog.text
    assert NTFY_TOKEN not in caplog.text


def test_other_non_2xx_status_is_failure(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(notifications, "_make_client", lambda timeout: httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(304)), timeout=timeout))
    with caplog.at_level(logging.DEBUG):
        notifications.deliver(_config(notify_pushover_user_key=PUSHOVER_USER, notify_pushover_app_token=PUSHOVER_TOKEN), _note())

    assert "notification sent" not in caplog.text
    assert "Pushover notification failed: HTTP 304" in caplog.text


def test_example_config_ships_disabled() -> None:
    from data.example_config import config

    assert config["DEFAULT"]["notifications_enabled"] is False
    assert set(config["DEFAULT"]["notification_events"]) == set(notifications.ALL_EVENTS)
    assert notifications.enabled_events(config) == frozenset()


def test_queued_note_keeps_the_settings_it_was_sent_with(monkeypatch: pytest.MonkeyPatch) -> None:
    submitted: list[Any] = []
    monkeypatch.setattr(notifications._dispatcher, "submit", lambda config, _note: submitted.append(config))
    config = _config(notify_ntfy_topic=NTFY_TOPIC)

    notifications.send(config, _note())
    # A later run reloads the config in place before the queued note is delivered
    config.clear()
    config.update(_config(notify_ntfy_topic="other-topic"))

    (queued,) = submitted
    assert queued["DEFAULT"]["notify_ntfy_topic"] == NTFY_TOPIC
    assert queued is not config


def test_failed_usenet_preparation_is_reported_as_failure() -> None:
    statuses = {"NZBINDEX": {"upload": False, "upload_success": False, "status_message": "data error: Usenet upload failed, NZB missing"}}

    notes = notifications.item_notifications(_meta(tracker_status=statuses))
    assert [(note.event, note.lines[-1]) for note in notes] == [("upload_failed", "NZBINDEX: data error: Usenet upload failed, NZB missing")]


def test_usenet_pipeline_exception_is_reported_as_failure() -> None:
    from src.usenetcreate import mark_usenet_post_failed

    statuses: dict[str, dict[str, Any]] = {
        "NZBINDEX": {"upload": True},
        "DUPED": {"upload": False, "dupe": True, "status_message": "Possible dupe on this tracker"},
    }
    # What upload.py records when NZB preparation raises
    mark_usenet_post_failed(statuses, ["NZBINDEX"], "data error: Usenet upload failed: boom")

    notes = notifications.item_notifications(_meta(tracker_status=statuses))
    failed = [note for note in notes if note.event == "upload_failed"]
    assert len(failed) == 1
    assert failed[0].lines[-1] == "NZBINDEX: data error: Usenet upload failed: boom"
