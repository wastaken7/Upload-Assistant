"""Write the release metadata without exposing a partial JSON file."""

import asyncio
import json
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path

from src.cogs.redaction import PathAwareEncoder
from src.config_sync import ConfigSyncError, config_write_lock
from src.meta import Meta
from src.release_locks import release_metadata_lock

# Windows refuses to replace a file while another process (e.g. the Web UI
# preview poller) has it open for reading. Those reads are brief, so retry.
_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_DELAY = 0.1


async def _replace_with_retry(source: Path, destination: Path) -> None:
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            await asyncio.sleep(_REPLACE_RETRY_DELAY * attempt)


@asynccontextmanager
async def _metadata_transaction(path: Path) -> AsyncIterator[None]:
    # Never block the event loop while another writer is replacing its snapshot.
    with ExitStack() as stack:
        async with asyncio.timeout(10):
            while True:
                try:
                    stack.enter_context(config_write_lock(path, timeout=0))
                    break
                except ConfigSyncError:
                    await asyncio.sleep(0.05)
        yield


def _merge_acknowledgments(content: str, path: Path) -> str:
    try:
        previous = json.loads(path.read_bytes())
    except FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError:
        return content
    saved = json.loads(content)
    if not isinstance(previous, dict) or previous.get("path") != saved.get("path") or previous.get("uuid") != saved.get("uuid"):
        return content
    statuses = saved["tracker_status"]
    for name, old in previous.get("tracker_status", {}).items():
        if not old.get("upload_success"):
            continue
        current = statuses.get(name, {})
        # Missing results can be stale; an explicit failure must still block recovery.
        if "upload_success" not in current:
            statuses[name] = old
        elif old.get("torrent_id") and old["torrent_id"] == current.get("torrent_id") and old.get("release_pending") is False:
            # A completed release is terminal for this tracker torrent, not a new upload.
            current["release_pending"] = False
            if "status_message" in old:
                current["status_message"] = old["status_message"]
    return json.dumps(saved, indent=4)


def _write_temp_snapshot(content: str, directory: Path, full: bool, sanitized: bool) -> Path:
    if full:
        content = _merge_acknowledgments(content, directory / "meta.json")
    if sanitized:
        # Merging a recovered acknowledgment may reintroduce a private message.
        export = json.loads(content)
        for status in export["tracker_status"].values():
            status.pop("status_message", None)
        export.pop("archive_password", None)
        # Trump plans belong to one duplicate review and must not be reused.
        export.pop("trump_plans", None)
        content = json.dumps(export, indent=4)
    fd, temp_name = tempfile.mkstemp(prefix=".meta-", suffix=".json", dir=directory)
    temp_file = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as snapshot:
            snapshot.write(content)
    except Exception:
        temp_file.unlink(missing_ok=True)
        raise
    return temp_file


async def write_meta_file(meta: Meta, *, recovered_tracker: str | None = None, sanitized: bool = False) -> None:
    meta_file = Path(meta.base_dir) / "tmp" / meta.uuid / "meta.json"
    async with release_metadata_lock(meta), _metadata_transaction(meta_file):
        if recovered_tracker is None:
            saved = meta.to_dict()
        else:
            # Recovery loads only routing inputs. Merge into the latest full snapshot.
            saved = json.loads(await asyncio.to_thread(meta_file.read_bytes))
            current = saved["tracker_status"][recovered_tracker]
            updated = meta.tracker_status[recovered_tracker]
            if saved["path"] != meta.path or saved["uuid"] != meta.uuid or current.get("torrent_id") != updated.get("torrent_id"):
                raise ValueError("Saved release changed during recovery.")
            for field in ("release_pending", "status_message"):
                if field in updated:
                    current[field] = updated[field]
        content = json.dumps(saved, indent=4, cls=PathAwareEncoder)
        temp_file = await asyncio.to_thread(_write_temp_snapshot, content, meta_file.parent, recovered_tracker is None, sanitized)
        try:
            await _replace_with_retry(temp_file, meta_file)
        finally:
            temp_file.unlink(missing_ok=True)
