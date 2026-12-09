# Notifications

Upload Assistant can send short alerts to Discord, Telegram, ntfy and Pushover when an upload succeeds, fails, is blocked by duplicates, or is waiting for you. No script is needed. For anything more custom, use [custom hooks](custom-hooks.md).

Alerts never affect an upload: they are sent in the background with a short timeout, and any error is logged as a warning and ignored.

---

## Table of Contents

1. [Quick Start](#quick-start)
2. [Events](#events)
3. [Services](#services)
4. [Configuration Reference](#configuration-reference)
5. [Troubleshooting](#troubleshooting)

---

## Quick Start

1. Fill in the settings for at least one service (see [Services](#services)).
2. Set `"notifications_enabled": True`.
3. Optionally remove events you do not want from `notification_events`.

```python
    "DEFAULT": {
        # ...
        "notifications_enabled": True,
        "notification_events": ["upload_success", "upload_failed", "dupes_found", "waiting_for_input"],
        "notify_ntfy_server": "https://ntfy.sh",
        "notify_ntfy_topic": "my-hard-to-guess-topic",
    },
```

In the WebUI settings, the same options are grouped under **NOTIFICATIONS** in the default settings. Webhook URLs, tokens and keys are hidden there once saved.

You can enable several services at once; each alert goes to all of them.

---

## Events

| Event               | Sent when                                                                                       | Contents                                                     |
| :------------------ | :---------------------------------------------------------------------------------------------- | :----------------------------------------------------------- |
| `upload_success`    | One or more trackers accepted the upload.                                                       | Release name, each tracker, and its torrent link when known. |
| `upload_failed`     | One or more tracker uploads failed.                                                             | Release name, each tracker, and a short reason.              |
| `dupes_found`       | One or more trackers were skipped because possible duplicates were found.                       | Release name, each tracker, and the number of duplicates.    |
| `waiting_for_input` | A WebUI run, or a `--unattended --unattended-confirm` run, is waiting for release confirmation. | Release name.                                                |

Details:

- Upload, failure and duplicate alerts are sent once per release, after all of its tracker uploads have finished. Several trackers with the same result share one alert.
- `upload_success` is never sent for `--debug` runs, because nothing is uploaded.
- `dupes_found` is sent only when a tracker was not uploaded to because of duplicates. If you choose to upload anyway, you get the upload result instead.
- `waiting_for_input` is not sent for normal terminal runs, where you are already watching, or for fully unattended runs, which never wait.
- A release that stops before its upload stage (for example, you declined it or preparation failed) does not send upload alerts.

---

## Services

### Discord

1. Open **Server Settings > Integrations > Webhooks** and create a webhook for the channel you want.
2. Copy its URL into `notify_discord_webhook_url`.

Alerts are posted as an embed whose colour matches the event. The URL must start with `https://`.

### Telegram

1. Message [@BotFather](https://t.me/BotFather), create a bot, and copy its token into `notify_telegram_bot_token`.
2. Send your bot a message (or add it to a group or channel), then set `notify_telegram_chat_id` to that chat's ID. Group and channel IDs are negative numbers.

Messages are sent as plain text.

### ntfy

1. Set `notify_ntfy_server` to your server, or keep `https://ntfy.sh`.
2. Set `notify_ntfy_topic` to the topic you subscribe to in the ntfy app.
3. For protected topics or a self-hosted server with access control, set `notify_ntfy_token` to an access token. The token is only sent to an `https://` server (or `localhost`); with a plain `http://` server elsewhere, ntfy alerts are skipped and a warning is logged.

Anyone who knows a topic name on the public server can read it, so choose one that is hard to guess. Tapping an upload alert for a single tracker opens its torrent page.

### Pushover

1. Copy the **user key** from your Pushover dashboard into `notify_pushover_user_key`.
2. Create an application in Pushover and copy its **API token** into `notify_pushover_app_token`.

---

## Configuration Reference

All settings are in the `DEFAULT` section of `config.py`.

| Setting                      | Default             | Description                                                                            |
| :--------------------------- | :------------------ | :------------------------------------------------------------------------------------- |
| `notifications_enabled`      | `False`             | Turns notifications on.                                                                |
| `notification_events`        | all four events     | Events to send: `upload_success`, `upload_failed`, `dupes_found`, `waiting_for_input`. |
| `notification_timeout`       | `10`                | Seconds allowed for each request. Invalid or zero values use 10; the maximum is 30.    |
| `notify_discord_webhook_url` | `""`                | Discord webhook URL.                                                                   |
| `notify_telegram_bot_token`  | `""`                | Telegram bot token.                                                                    |
| `notify_telegram_chat_id`    | `""`                | Telegram chat ID.                                                                      |
| `notify_ntfy_server`         | `"https://ntfy.sh"` | ntfy server URL.                                                                       |
| `notify_ntfy_topic`          | `""`                | ntfy topic.                                                                            |
| `notify_ntfy_token`          | `""`                | Optional ntfy access token.                                                            |
| `notify_pushover_user_key`   | `""`                | Pushover user key.                                                                     |
| `notify_pushover_app_token`  | `""`                | Pushover application API token.                                                        |

A service is used only when all of its required settings are filled in. A service with only part of its settings logs a warning and is skipped.

---

## Troubleshooting

- **Nothing arrives:** check that `notifications_enabled` is `True`, the event is listed in `notification_events`, and the service settings are complete. Run with `--debug` to see a line for each alert sent (`upload_success` is not sent in debug runs, but `waiting_for_input` is).
- **`HTTP 401` or `HTTP 403`:** the token, key or webhook URL is wrong or has been revoked.
- **`HTTP 400` from Telegram:** the chat ID is wrong, or you have not messaged the bot yet.
- **Timed out:** the service did not answer within `notification_timeout` seconds. The upload is unaffected.

Warnings name the service and the HTTP status or error type only; webhook URLs, tokens, keys and topics are never written to the log.
