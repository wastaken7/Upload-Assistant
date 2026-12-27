"""Write the release metadata without exposing a partial JSON file."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

from src.cogs.redaction import PathAwareEncoder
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


def _write_temp_snapshot(content: str, directory: Path) -> Path:
    fd, temp_name = tempfile.mkstemp(prefix=".meta-", suffix=".json", dir=directory)
    temp_file = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as snapshot:
            snapshot.write(content)
    except Exception:
        temp_file.unlink(missing_ok=True)
        raise
    return temp_file


async def write_meta_file(meta: Meta) -> None:
    async with release_metadata_lock(meta):
        meta_file = Path(meta.base_dir) / "tmp" / meta.uuid / "meta.json"
        content = json.dumps(meta.to_dict(), indent=4, cls=PathAwareEncoder)
        temp_file = await asyncio.to_thread(_write_temp_snapshot, content, meta_file.parent)
        try:
            await _replace_with_retry(temp_file, meta_file)
        finally:
            temp_file.unlink(missing_ok=True)
