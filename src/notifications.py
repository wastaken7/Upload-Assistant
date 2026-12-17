"""Send short upload alerts to Discord, Telegram, ntfy and Pushover.

Notifications are queued and delivered by one background thread, so a slow or
unreachable service never delays an upload. The per-item asyncio cleanup
cancels pending tasks, which is why a thread is used instead of a task.
Every error is caught and logged without the configured URLs or credentials.
"""

import copy
import ipaddress
import queue
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from src.console import logger
from src.meta import Meta
from src.webui_events import plain_text, tracker_status_from_meta

EVENT_UPLOAD_SUCCESS = "upload_success"
EVENT_UPLOAD_FAILED = "upload_failed"
EVENT_DUPES_FOUND = "dupes_found"
EVENT_WAITING_FOR_INPUT = "waiting_for_input"
ALL_EVENTS = (EVENT_UPLOAD_SUCCESS, EVENT_UPLOAD_FAILED, EVENT_DUPES_FOUND, EVENT_WAITING_FOR_INPUT)

DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 30.0
DEFAULT_NTFY_SERVER = "https://ntfy.sh"
APP_NAME = "Upload Assistant"
MAX_ERROR_LENGTH = 200
MAX_MESSAGE_LENGTH = 1800

# Discord embed colours.
_EVENT_COLOURS = {
    EVENT_UPLOAD_SUCCESS: 0x2ECC71,
    EVENT_UPLOAD_FAILED: 0xE74C3C,
    EVENT_DUPES_FOUND: 0xF1C40F,
    EVENT_WAITING_FOR_INPUT: 0x3498DB,
}
_NTFY_TAGS = {
    EVENT_UPLOAD_SUCCESS: "white_check_mark",
    EVENT_UPLOAD_FAILED: "x",
    EVENT_DUPES_FOUND: "warning",
    EVENT_WAITING_FOR_INPUT: "hourglass",
}


@dataclass(frozen=True)
class Notification:
    """One message for every configured service."""

    event: str
    title: str
    lines: tuple[str, ...] = ()
    url: str = ""

    @property
    def message(self) -> str:
        text = "\n".join(line for line in self.lines if line)
        return text if len(text) <= MAX_MESSAGE_LENGTH else f"{text[: MAX_MESSAGE_LENGTH - 1]}…"


@dataclass
class _Service:
    name: str
    send: Callable[[httpx.Client, Notification], httpx.Response]
    secrets: tuple[str, ...] = field(default_factory=tuple)


_warned: set[str] = set()


def _warn_once(message: str) -> None:
    """Log a configuration problem once per run instead of once per notification."""
    if message not in _warned:
        _warned.add(message)
        logger.warning(message)


def _settings(config: Mapping[str, Any]) -> Mapping[str, Any]:
    default = config.get("DEFAULT", {})
    return cast(Mapping[str, Any], default) if isinstance(default, Mapping) else {}


def _text_setting(settings: Mapping[str, Any], key: str) -> str:
    value = settings.get(key, "")
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _enabled(settings: Mapping[str, Any]) -> bool:
    value = settings.get("notifications_enabled", False)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return value is True


def enabled_events(config: Mapping[str, Any]) -> frozenset[str]:
    """Return the events the user wants; an empty set when notifications are off."""
    settings = _settings(config)
    if not _enabled(settings):
        return frozenset()
    configured = settings.get("notification_events", ALL_EVENTS)
    if isinstance(configured, str):
        configured = configured.replace(";", ",").split(",")
    if not isinstance(configured, Sequence):
        _warn_once("notification_events must be a list of event names; using all events.")
        return frozenset(ALL_EVENTS)
    events = {str(item).strip().lower() for item in cast(Sequence[object], configured) if str(item).strip()}
    unknown = events.difference(ALL_EVENTS)
    if unknown:
        _warn_once(f"Ignoring unknown notification events: {', '.join(sorted(unknown))}")
    return frozenset(events.intersection(ALL_EVENTS))


def _timeout(settings: Mapping[str, Any]) -> float:
    value = settings.get("notification_timeout", DEFAULT_TIMEOUT_SECONDS)
    try:
        timeout = float(value)
    except TypeError, ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    if timeout <= 0:
        return DEFAULT_TIMEOUT_SECONDS
    return min(timeout, MAX_TIMEOUT_SECONDS)


def _discord(webhook_url: str) -> Callable[[httpx.Client, Notification], httpx.Response]:
    def send(client: httpx.Client, note: Notification) -> httpx.Response:
        embed: dict[str, Any] = {"title": note.title[:256], "description": note.message[:4000], "color": _EVENT_COLOURS.get(note.event, 0x95A5A6)}
        if note.url:
            embed["url"] = note.url
        return client.post(webhook_url, json={"username": APP_NAME, "embeds": [embed], "allowed_mentions": {"parse": []}})

    return send


def _telegram(bot_token: str, chat_id: str) -> Callable[[httpx.Client, Notification], httpx.Response]:
    def send(client: httpx.Client, note: Notification) -> httpx.Response:
        text = "\n".join(part for part in (note.title, note.message) if part)
        # Plain text: release names contain characters that Markdown/HTML modes would need escaped.
        return client.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": True},
        )

    return send


def _ntfy(server: str, topic: str, token: str) -> Callable[[httpx.Client, Notification], httpx.Response]:
    def send(client: httpx.Client, note: Notification) -> httpx.Response:
        # JSON publishing keeps non-ASCII release names out of HTTP headers.
        payload: dict[str, Any] = {"topic": topic, "title": note.title, "message": note.message or note.title}
        tag = _NTFY_TAGS.get(note.event)
        if tag:
            payload["tags"] = [tag]
        if note.url:
            payload["click"] = note.url
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return client.post(server.rstrip("/") + "/", json=payload, headers=headers)

    return send


def _pushover(user_key: str, app_token: str) -> Callable[[httpx.Client, Notification], httpx.Response]:
    def send(client: httpx.Client, note: Notification) -> httpx.Response:
        data = {"token": app_token, "user": user_key, "title": note.title[:250], "message": (note.message or note.title)[:1024]}
        if note.url:
            data["url"] = note.url[:512]
        return client.post("https://api.pushover.net/1/messages.json", data=data)

    return send


def _is_loopback_url(url: str) -> bool:
    """Return True when ``url`` points at this machine, where cleartext HTTP is acceptable."""
    try:
        host = (httpx.URL(url).host or "").lower().rstrip(".")
    except Exception:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _location_host(response: httpx.Response) -> str:
    location = response.headers.get("Location", "")
    try:
        host = httpx.URL(location).host if location else ""
    except Exception:
        host = ""
    return host or "unknown host"


def configured_services(config: Mapping[str, Any]) -> list[_Service]:
    """Return every service whose required settings are filled in."""
    settings = _settings(config)
    services: list[_Service] = []

    discord_url = _text_setting(settings, "notify_discord_webhook_url")
    if discord_url:
        if discord_url.lower().startswith("https://"):
            services.append(_Service("Discord", _discord(discord_url), (discord_url,)))
        else:
            _warn_once("notify_discord_webhook_url must start with https://; Discord notifications are disabled.")

    telegram_token = _text_setting(settings, "notify_telegram_bot_token")
    telegram_chat = _text_setting(settings, "notify_telegram_chat_id")
    if telegram_token and telegram_chat:
        services.append(_Service("Telegram", _telegram(telegram_token, telegram_chat), (telegram_token,)))
    elif telegram_token or telegram_chat:
        _warn_once("Telegram notifications need both notify_telegram_bot_token and notify_telegram_chat_id.")

    ntfy_topic = _text_setting(settings, "notify_ntfy_topic")
    if ntfy_topic:
        ntfy_server = _text_setting(settings, "notify_ntfy_server") or DEFAULT_NTFY_SERVER
        ntfy_token = _text_setting(settings, "notify_ntfy_token")
        if not ntfy_server.lower().startswith(("https://", "http://")):
            _warn_once("notify_ntfy_server must start with http:// or https://; ntfy notifications are disabled.")
        elif ntfy_token and not ntfy_server.lower().startswith("https://") and not _is_loopback_url(ntfy_server):
            _warn_once("notify_ntfy_token is only sent to an https:// ntfy server (or localhost); ntfy notifications are disabled.")
        else:
            secrets = tuple(value for value in (ntfy_topic, ntfy_token) if value)
            services.append(_Service("ntfy", _ntfy(ntfy_server, ntfy_topic, ntfy_token), secrets))

    pushover_user = _text_setting(settings, "notify_pushover_user_key")
    pushover_token = _text_setting(settings, "notify_pushover_app_token")
    if pushover_user and pushover_token:
        services.append(_Service("Pushover", _pushover(pushover_user, pushover_token), (pushover_user, pushover_token)))
    elif pushover_user or pushover_token:
        _warn_once("Pushover notifications need both notify_pushover_user_key and notify_pushover_app_token.")

    return services


def _scrub(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


def _make_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False)


def deliver(config: Mapping[str, Any], note: Notification) -> None:
    """Send ``note`` to every configured service now; never raises."""
    try:
        services = configured_services(config)
        if not services:
            return
        timeout = _timeout(_settings(config))
        with _make_client(timeout) as client:
            for service in services:
                try:
                    response = service.send(client, note)
                    if response.is_redirect:
                        # Never follow: the redirect target would receive the token or webhook secret.
                        logger.warning(f"{service.name} notification failed: HTTP {response.status_code} redirect to {_location_host(response)} (not followed)")
                    elif not response.is_success:
                        logger.warning(f"{service.name} notification failed: HTTP {response.status_code}")
                    else:
                        logger.debug(f"{service.name} notification sent: {note.title}")
                except httpx.TimeoutException:
                    logger.warning(f"{service.name} notification timed out after {timeout:g} seconds.")
                except Exception as exc:
                    # httpx errors can include the request URL, which holds the token or webhook secret.
                    logger.warning(f"{service.name} notification failed: {_scrub(f'{type(exc).__name__}: {exc}', service.secrets)}")
    except Exception as exc:
        logger.warning(f"Notifications failed: {type(exc).__name__}")


class _Dispatcher:
    """Deliver notifications in order on one daemon thread."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[Mapping[str, Any], Notification]] = queue.Queue()
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._pending = 0
        self._thread: threading.Thread | None = None

    def submit(self, config: Mapping[str, Any], note: Notification) -> None:
        with self._lock:
            self._pending += 1
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="ua-notifications", daemon=True)
                self._thread.start()
        self._queue.put((config, note))

    def _run(self) -> None:
        while True:
            config, note = self._queue.get()
            try:
                deliver(config, note)
            finally:
                with self._lock:
                    self._pending -= 1
                    self._idle.notify_all()

    def flush(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for queued notifications; True when all were sent."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True


_dispatcher = _Dispatcher()


def _snapshot(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """The settings a note is sent with, so a config reloaded before delivery can't redirect it."""
    return {"DEFAULT": copy.deepcopy(dict(_settings(config)))}


def send(config: Mapping[str, Any], note: Notification) -> None:
    """Queue ``note`` for background delivery when its event is enabled; never raises."""
    try:
        if note.event not in enabled_events(config):
            return
        if not configured_services(config):
            return
        _dispatcher.submit(_snapshot(config), note)
    except Exception as exc:
        logger.warning(f"Could not queue notification: {type(exc).__name__}")


def flush(config: Mapping[str, Any] | None = None, timeout: float | None = None) -> bool:
    """Give queued notifications a bounded chance to finish before the process exits."""
    try:
        if timeout is None:
            timeout = _timeout(_settings(config or {})) + 1
        return _dispatcher.flush(timeout)
    except Exception:
        return False


def _release_name(meta: Meta | Mapping[str, Any]) -> str:
    for key in ("name", "title", "path"):
        text = plain_text(meta.get(key), 300, markup=False)
        if text:
            return text
    return "Unknown release"


def _http_url(value: Any, public_ids: Iterable[object] = ()) -> str:
    link = plain_text(value, 2000, markup=False, public_ids=public_ids)
    return link if link.lower().startswith(("http://", "https://")) else ""


def item_notifications(meta: Meta | Mapping[str, Any]) -> list[Notification]:
    """Build the notifications for one finished item from ``meta['tracker_status']``.

    Trackers are grouped per event so a multi-tracker upload sends one message per
    event instead of one per tracker. ``--debug`` runs do not report successes.
    """
    raw_statuses = meta.get("tracker_status") or {}
    if not isinstance(raw_statuses, Mapping):
        return []
    statuses = cast(Mapping[str, Any], raw_statuses)
    release = _release_name(meta)
    debug = bool(meta.get("debug"))
    upload_started = bool(meta.get("we_are_uploading"))

    succeeded: list[tuple[str, str]] = []
    failed: list[str] = []
    dupes: list[str] = []
    for tracker, raw_status in statuses.items():
        name = str(tracker).strip()
        if not isinstance(raw_status, Mapping) or name.upper() in {"MANUAL", "USENET"}:
            continue
        status = cast(Mapping[str, Any], raw_status)
        resolved = tracker_status_from_meta(status, final=True, upload_started=upload_started)
        if resolved == "success":
            if debug:
                continue
            torrent_id = status.get("torrent_id")
            url = _http_url(status.get("torrent_link"), public_ids=(torrent_id,) if torrent_id else ())
            succeeded.append((name, url))
        elif resolved == "failed":
            reason = status.get("status_message") or status.get("error_reason") or "Upload did not complete"
            failed.append(f"{name}: {plain_text(reason, MAX_ERROR_LENGTH, markup=status.get('retry_clients') is None)}")
        elif resolved == "dupe":
            count = status.get("dupe_count")
            if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                dupes.append(f"{name}: {count} possible duplicate{'s' if count != 1 else ''}")
            else:
                dupes.append(f"{name}: possible duplicate")

    notes: list[Notification] = []
    if succeeded:
        trackers = ", ".join(name for name, _ in succeeded)
        lines = [release, *(f"{name}: {url}" if url else name for name, url in succeeded)]
        single_url = succeeded[0][1] if len(succeeded) == 1 else ""
        notes.append(Notification(EVENT_UPLOAD_SUCCESS, f"Uploaded to {trackers}", tuple(lines), single_url))
    if failed:
        notes.append(Notification(EVENT_UPLOAD_FAILED, f"Upload failed on {len(failed)} tracker{'s' if len(failed) != 1 else ''}", (release, *failed)))
    if dupes:
        notes.append(Notification(EVENT_DUPES_FOUND, f"Duplicates found on {len(dupes)} tracker{'s' if len(dupes) != 1 else ''}", (release, *dupes)))
    return notes


def notify_item_finished(meta: Meta | Mapping[str, Any], config: Mapping[str, Any]) -> None:
    """Queue success, failure and duplicate notifications for a finished item; never raises."""
    try:
        if not enabled_events(config):
            return
        for note in item_notifications(meta):
            send(config, note)
    except Exception as exc:
        logger.warning(f"Could not prepare notifications: {type(exc).__name__}")


def notify_waiting_for_input(meta: Meta | Mapping[str, Any], config: Mapping[str, Any]) -> None:
    """Queue a "waiting for input" notification; never raises."""
    try:
        if EVENT_WAITING_FOR_INPUT not in enabled_events(config):
            return
        send(config, Notification(EVENT_WAITING_FOR_INPUT, "Waiting for confirmation", (_release_name(meta), "Upload Assistant is waiting for your answer.")))
    except Exception as exc:
        logger.warning(f"Could not prepare notification: {type(exc).__name__}")
