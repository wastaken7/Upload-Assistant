# Custom Upload Hooks

Use a **pre-upload hook** to check a release and stop it before upload. Use a **post-upload hook** to act on the final tracker results. Both are optional and disabled by default.

Only enable scripts you trust. They run with Upload Assistant's permissions and environment. In-process hooks also receive a copy of the full configuration, including credentials. Keep secrets out of logs and refusal messages.

For simple upload alerts on Discord, Telegram, ntfy or Pushover, see [Notifications](notifications.md).

---

## Table of Contents

1. [How It Works](#how-it-works)
2. [Hooks Directory Location](#hooks-directory-location)
3. [Pre-Upload Hooks](#pre-upload-hooks)
4. [Post-Upload Hooks](#post-upload-hooks)
   - [Subprocess Hooks (`post_upload_hooks`)](#1-subprocess-hooks-post_upload_hooks)
   - [In-Process Hooks (`post_upload_inprocess_hooks`)](#2-in-process-hooks-post_upload_inprocess_hooks)

---

## How It Works

For each phase, Upload Assistant runs the configured subprocess scripts in list order, followed by the in-process callbacks in list order. It relays subprocess output from both `stdout` and `stderr` with the prefix `[hook: <script_name>]`.

```mermaid
flowchart LR
    A[Confirm metadata] --> B{Pre-upload checks}
    B -->|Refused or failed| C[Skip this item]
    B -->|Passed or disabled| D[Tracker checks and upload flow]
    D --> E[Post-upload hooks]
```

---

## Hooks Directory Location

Put Python scripts in `STATE_DIR/custom_hooks/`. You can set `UA_DATA_DIR` to override the default state directory for your platform.

| Environment                    | Directory Path                                                                                     |
| :----------------------------- | :------------------------------------------------------------------------------------------------- |
| **Docker**                     | `/state/custom_hooks/`                                                                             |
| **Linux / macOS (Bare metal)** | `~/.local/share/Upload-Assistant/custom_hooks/` or `$XDG_DATA_HOME/Upload-Assistant/custom_hooks/` |
| **Windows (Bare metal)**       | `%LOCALAPPDATA%\Upload-Assistant\custom_hooks\`                                                    |

### Docker: where to put the file on the host

`/state` is a path **inside** the container. On the host it is the folder you mounted at `/state` (your appdata folder), the one that already holds `data/`, `tmp/` and `config/`. Put `custom_hooks/` directly in that folder; do **not** create a `state` folder inside it.

For example, with `-v /mnt/user/appdata/upload-assistant:/state`:

| Correct                                                      | Wrong (the container sees `/state/state/custom_hooks/`)            |
| :----------------------------------------------------------- | :----------------------------------------------------------------- |
| `/mnt/user/appdata/upload-assistant/custom_hooks/my_hook.py` | `/mnt/user/appdata/upload-assistant/state/custom_hooks/my_hook.py` |

Create the folder if it does not exist yet.

### Checking that a hook runs

List each script's filename under the appropriate setting in `DEFAULT`. Look for `[hook: <script_name>] Starting.` or `Starting in-process.` in the log.

Hooks inherit Upload Assistant's environment. On Docker, pass any variable a hook needs (an API key, for example) to the container with `-e NAME=value` or the Compose `environment:` list; an `export` typed in a console inside the container does not reach it.

---

## Pre-Upload Hooks

Checks run once per item after metadata preparation and confirmation, including edits. They run before tracker login and duplicate checks, torrent creation, Usenet archiving, screenshot uploads and tracker uploads. Metadata lookups and local screenshot capture can happen during prep. The checks are skipped in `--debug` (including upload preview) and `--site-check` modes.

The first refusal stops the remaining hooks and skips this release. The terminal and WebUI show the reason. The queue continues to the next item and leaves the refused item eligible for retry. Post-upload hooks do not run for refused items.

### Example with external language and credits checks

Have your speech recognition or OCR tool save a report beside each movie or TV release. For `Film.mkv`, use `Film.mkv.checks.json`. For a directory named `Season.01`, use `Season.01.checks.json` beside the directory. This sample report passes both checks for an English-language collection.

```json
{ "spoken_language": "en", "credits_verified": true }
```

Save the following as `custom_hooks/check_release.py`. Change `"en"` to your required language.

```python
import json
import sys
from pathlib import Path

meta = json.load(sys.stdin)["meta"]
if meta["category"] in {"MOVIE", "TV"}:
    report = Path(str(meta["path"]) + ".checks.json")
    if not report.is_file():
        sys.exit(f"Missing check report for {meta['name']}")
    checks = json.loads(report.read_text(encoding="utf-8"))
    if checks.get("spoken_language") != "en":
        sys.exit("Expected English audio")
    if checks.get("credits_verified") is not True:
        sys.exit("Credits have not been verified")
```

Enable the script in the `DEFAULT` section of `config.py` or under **Upload Workflow → Pre-Upload** in the WebUI.

```python
"pre_upload_hooks": ["check_release.py"],
"pre_upload_inprocess_hooks": [],
"pre_upload_hook_timeout": 60,
```

### Subprocess decisions

Each script receives UTF-8 JSON on standard input with `schema_version` set to `1`, `event` set to `"upload.before"`, and the release metadata in `meta`. Use `meta["path"]` or `meta["filelist"]` to run a tool directly.

- Exit **0** to allow the upload, regardless of printed output.
- Exit **nonzero** to refuse. Print a reason on the final nonempty line of stderr or stdout. A JSON object with a `message` or `reason` string takes precedence over plain text. Otherwise stderr takes precedence over stdout. With no output, the notice includes the exit code.
- Set `pre_upload_hook_timeout` to a positive number of seconds per script. Increase it for longer checks. Invalid values fall back to 60 seconds. A timeout triggers process-tree termination and skips the item.

An invalid hook list, an invalid or missing script, or a launch failure also skips the item. Only `.py` files resolving inside the hooks directory can run.

### In-process decisions

List the script in `pre_upload_inprocess_hooks` and define a synchronous or asynchronous `before_upload(meta, config)` function. Each callback receives its own `meta.copy()` and deep copy of the configuration. Return `None` or `True` to allow, `False` to refuse, or a nonempty string to explain a refusal.

```python
def before_upload(meta, config):
    if meta.category in {"MOVIE", "TV"} and not meta.audio:
        return "No audio information found"
```

You can also return a pair such as `(False, "Missing credits")` or a dictionary such as `{"allow": False, "reason": "Missing credits"}`. A true flag allows the release. Missing callbacks, exceptions and invalid results skip the item. In-process hooks have no timeout. Use a subprocess for long-running tools.

---

## Post-Upload Hooks

These hooks receive final metadata after the upload flow and request search. Subprocesses receive the event `upload.finished`. Hook failures do not change the upload result.

Configure post-upload hooks under `DEFAULT` in `config.py`.

```python
    # ---------------------------------------------------------
    # POST-UPLOAD HOOKS CONFIGURATION
    # ---------------------------------------------------------
    # List of script filenames located in STATE_DIR/custom_hooks/
    # executed as subprocesses receiving JSON over stdin.
    "post_upload_hooks": [
        "discord_notify.py",
        "archive_meta.py",
    ],

    # List of script filenames located in STATE_DIR/custom_hooks/
    # loaded directly into Upload Assistant's python process.
    "post_upload_inprocess_hooks": [
        "internal_logger.py",
    ],

    # Maximum runtime in seconds for each subprocess hook (default: 30).
    # If a script exceeds this duration, it will be terminated.
    "post_upload_hook_timeout": 30,
```

### 1. Subprocess Hooks (`post_upload_hooks`)

- **Best for:** External notifications (Discord, Telegram, Pushover, Webhooks), calling external CLI utilities, backing up files, updating databases.
- **Protocol:** Upload Assistant invokes `python <script_name>.py` and writes the payload as UTF-8 JSON directly to `sys.stdin`.
- **Requirements:** Any valid `.py` file inside `custom_hooks/`.

```python
import json
import sys

# Read payload from standard input
payload = json.load(sys.stdin)
meta = payload.get("meta", {})

print(f"Hook executed for: {meta.get('name')}")
```

### 2. In-Process Hooks (`post_upload_inprocess_hooks`)

- **Best for:** Advanced scripting requiring direct Python object access without JSON serialization overhead.
- **Protocol:** Upload Assistant imports the module and calls `on_upload_finished(meta, config)`.
- **Function signature:** Must define `def on_upload_finished(meta, config):` or `async def on_upload_finished(meta, config):`.
- **Isolation:** Receives an isolated copy `meta.copy()` and a deep copy of `config`.

```python
from src.console import logger


async def on_upload_finished(meta, config):
    logger.info(f"In-process hook completed for {meta.name}")
```

---

## Ready-to-Use Examples

Place these scripts inside `STATE_DIR/custom_hooks/` (for example, `/state/custom_hooks/` on Docker).

### Example 1: Discord Webhook Notification (Subprocess)

Save as `custom_hooks/discord_notify.py`:

```python
#!/usr/bin/env python3
"""Send upload summary notification to a Discord channel via Webhook."""

import json
import sys
import urllib.request

DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/YOUR/WEBHOOK/URL"


def send_discord_notification(payload: dict) -> None:
    meta = payload.get("meta", {})
    release_name = meta.get("name", "Unknown Release")
    category = meta.get("category", "N/A")
    resolution = meta.get("resolution", "N/A")
    media_type = meta.get("type", "N/A")
    tracker_status = meta.get("tracker_status", {})

    # Build list of successful trackers
    successful_trackers = [tracker for tracker, status in tracker_status.items() if isinstance(status, dict) and status.get("upload_success")]
    failed_trackers = [tracker for tracker, status in tracker_status.items() if isinstance(status, dict) and not status.get("upload_success")]

    embed = {
        "title": "🚀 Upload Finished",
        "description": f"**Release:** `{release_name}`",
        "color": 0x2ECC71 if successful_trackers else 0xE74C3C,
        "fields": [
            {"name": "Category", "value": str(category), "inline": True},
            {"name": "Type", "value": f"{resolution} {media_type}".strip(), "inline": True},
            {
                "name": "Trackers (Success)",
                "value": ", ".join(successful_trackers) if successful_trackers else "None",
                "inline": False,
            },
        ],
        "footer": {"text": "Upload Assistant Hook"},
    }

    if failed_trackers:
        embed["fields"].append(
            {
                "name": "Trackers (Failed / Skipped)",
                "value": ", ".join(failed_trackers),
                "inline": False,
            }
        )

    data = json.dumps({"embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(
        DISCORD_WEBHOOK_URL,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "Upload-Assistant-Hook/1.0"},
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            print(f"Discord notification sent (HTTP {response.status})")
    except Exception as exc:
        print(f"Failed to send Discord webhook: {exc}", file=sys.stderr)


if __name__ == "__main__":
    if DISCORD_WEBHOOK_URL.startswith("https://discord.com/api/webhooks/YOUR"):
        print("Discord Webhook URL not configured. Skipping.", file=sys.stderr)
        sys.exit(0)

    try:
        raw_payload = json.load(sys.stdin)
        send_discord_notification(raw_payload)
    except Exception as err:
        print(f"Error parsing hook input: {err}", file=sys.stderr)
        sys.exit(1)
```

---

### Example 2: Telegram Bot Notification (Subprocess)

Save as `custom_hooks/telegram_notify.py`:

```python
#!/usr/bin/env python3
"""Send upload completion notification via Telegram Bot."""

import json
import sys
import urllib.parse
import urllib.request

TELEGRAM_BOT_TOKEN = "YOUR_BOT_TOKEN"
TELEGRAM_CHAT_ID = "YOUR_CHAT_ID"


def send_telegram_message(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Upload-Assistant-Hook/1.0"})

    with urllib.request.urlopen(req, timeout=10) as response:
        print(f"Telegram notification sent (HTTP {response.status})")


if __name__ == "__main__":
    if "YOUR_BOT_TOKEN" in TELEGRAM_BOT_TOKEN:
        print("Telegram credentials not configured. Skipping.", file=sys.stderr)
        sys.exit(0)

    try:
        payload = json.load(sys.stdin)
        meta = payload.get("meta", {})
        name = meta.get("name", "Unknown")
        trackers = list(meta.get("tracker_status", {}).keys())

        msg = f"✅ <b>Upload Assistant Finished</b>\n\n📦 <b>Release:</b> <code>{name}</code>\n🎯 <b>Trackers:</b> {', '.join(trackers) if trackers else 'None'}"
        send_telegram_message(msg)
    except Exception as err:
        print(f"Failed to execute Telegram hook: {err}", file=sys.stderr)
        sys.exit(1)
```

---

### Example 3: Export & Archive Metadata as JSON (Subprocess)

Save as `custom_hooks/archive_meta.py`:

```python
#!/usr/bin/env python3
"""Save a JSON backup of final upload metadata into an archive folder."""

import json
from pathlib import Path
import sys

ARCHIVE_DIR = Path.home() / "upload_assistant_archive"


def main() -> None:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.load(sys.stdin)
    meta = payload.get("meta", {})

    release_name = meta.get("name") or meta.get("uuid") or "unnamed_release"
    # Sanitize filename
    safe_name = "".join(c for c in release_name if c.isalnum() or c in "._- ").strip()
    out_file = ARCHIVE_DIR / f"{safe_name}.json"

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    print(f"Archived metadata saved to: {out_file}")


if __name__ == "__main__":
    main()
```

---

### Example 4: CSV Upload Logger (Subprocess)

Save as `custom_hooks/csv_logger.py`:

```python
#!/usr/bin/env python3
"""Append uploaded release summary into a local CSV file."""

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

CSV_LOG_PATH = Path.home() / "uploads_history.csv"


def main() -> None:
    payload = json.load(sys.stdin)
    meta = payload.get("meta", {})

    file_exists = CSV_LOG_PATH.is_file()

    with open(CSV_LOG_PATH, "a", newline="", encoding="utf-8") as csvfile:
        writer = csv.writer(csvfile)
        if not file_exists:
            writer.writerow(["Timestamp_UTC", "Release_Name", "Category", "Resolution", "Type", "Trackers"])

        trackers = list(meta.get("tracker_status", {}).keys())
        writer.writerow(
            [
                datetime.now(timezone.utc).isoformat(),
                meta.get("name", ""),
                meta.get("category", ""),
                meta.get("resolution", ""),
                meta.get("type", ""),
                "; ".join(trackers),
            ]
        )

    print(f"Appended upload record to {CSV_LOG_PATH}")


if __name__ == "__main__":
    main()
```

---

### Example 5: Async In-Process Hook with Project Logger

Save as `custom_hooks/internal_stats.py`:

```python
"""In-process hook example using Upload Assistant's internal logging."""

from typing import Any
from src.console import logger
from src.meta import Meta


async def on_upload_finished(meta: Meta, config: dict[str, Any]) -> None:
    """Async entrypoint called directly in Upload Assistant process."""
    logger.info(f"==> Custom in-process hook processing: {meta.name}")

    total_trackers = len(meta.tracker_status)
    successful = sum(1 for status in meta.tracker_status.values() if isinstance(status, dict) and status.get("success"))

    logger.info(f"==> Upload stats: {successful}/{total_trackers} tracker(s) succeeded.")
```

---
