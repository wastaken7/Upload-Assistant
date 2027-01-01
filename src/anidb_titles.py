"""Resolve exact AniDB main titles via ARM ID mapping and AniDB's daily title dump."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import time
import zlib
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast
from xml.etree.ElementTree import ParseError

import httpx
from defusedxml import ElementTree

from src.console import logger
from src.metadata_cache import cache_for, is_cache_miss
from src.resource_coordinator import exclusive_file_lock

ARM_IDS_URL = "https://arm.haglund.dev/api/v2/ids"
ANIDB_TITLES_URL = "https://anidb.net/api/anime-titles.xml.gz"
ANIDB_USER_AGENT = "Upload-Assistant/1.0 (+https://github.com/wastaken7/Upload-Assistant)"
ANIDB_MIN_TTL_SECONDS = 24 * 3600
_DOWNLOAD_DEADLINE = 45
_MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024
ANIDB_FAILURE_COOLDOWN_SECONDS = 3600
_MAX_TITLES_XML_BYTES = 32 * 1024 * 1024


def clear_anidb_title_cache() -> None:
    """Drop the last parsed index. The persisted refresh interval still applies."""
    _parse_disk_titles.cache_clear()


def _positive_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    if isinstance(value, str) and value.isdigit():
        parsed = int(value)
        return parsed if parsed > 0 else 0
    return 0


def _extract_anidb_id(payload: object) -> int:
    if isinstance(payload, dict):
        return _positive_int(cast(dict[str, Any], payload).get("anidb"))
    if isinstance(payload, list):
        found = {aid for item in cast(list[object], payload) if isinstance(item, dict) and (aid := _positive_int(cast(dict[str, Any], item).get("anidb"))) > 0}
        return next(iter(found)) if len(found) == 1 else 0
    return 0


def parse_anidb_main_titles(raw: bytes) -> dict[str, str]:
    """Parse AniDB's anime-titles.xml(.gz) dump into {aid: main_title}."""
    if not raw:
        raise ValueError("Empty AniDB title dump")
    if raw[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            xml_bytes = stream.read(_MAX_TITLES_XML_BYTES + 1)
    else:
        xml_bytes = raw
    if len(xml_bytes) > _MAX_TITLES_XML_BYTES:
        raise ValueError("AniDB title dump exceeds maximum supported size")
    titles: dict[str, str] = {}
    current_aid = ""
    current_main = ""
    events = ElementTree.iterparse(io.BytesIO(xml_bytes), events=("start", "end"), forbid_dtd=True, forbid_entities=True, forbid_external=True)
    _, root = next(events)
    for event, elem in events:
        tag = elem.tag.rsplit("}", 1)[-1]
        if event == "start" and tag == "anime":
            aid = _positive_int(elem.attrib.get("aid"))
            current_aid = str(aid) if aid > 0 else ""
            current_main = ""
        elif event == "end" and tag == "title":
            if current_aid and not current_main and elem.attrib.get("type") == "main":
                text = (elem.text or "").strip()
                if text:
                    current_main = text
            elem.clear()
        elif event == "end" and tag == "anime":
            if current_aid and current_main:
                titles[current_aid] = current_main
            current_aid = ""
            current_main = ""
            elem.clear()
            root.clear()
    return titles


def _read_disk_titles(path: Path) -> tuple[float, dict[str, str]] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return _parse_disk_titles(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


@lru_cache(maxsize=1)
def _parse_disk_titles(path: Path, _mtime: int, _size: int, _inode: int) -> tuple[float, dict[str, str]] | None:
    # Always stat first so normal cache clearing and another process's refresh invalidate this index.
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(data, dict):
        return None
    obj = cast(dict[str, Any], data)
    expires_at = obj.get("expires_at")
    titles = obj.get("titles")
    if not isinstance(expires_at, (int, float)) or not isinstance(titles, dict):
        return None
    parsed = {str(k): str(v) for k, v in cast(dict[Any, Any], titles).items() if isinstance(k, str) and isinstance(v, str) and v}
    return float(expires_at), parsed


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


async def _download_titles(client: httpx.AsyncClient) -> bytes:
    headers = {"User-Agent": ANIDB_USER_AGENT, "Accept-Encoding": "identity"}
    data = bytearray()
    async with client.stream("GET", ANIDB_TITLES_URL, headers=headers, follow_redirects=False) as response:
        response.raise_for_status()
        if int(response.headers.get("Content-Length", 0)) > _MAX_DOWNLOAD_BYTES:
            raise ValueError("Oversized AniDB response")
        # Raw chunks avoid HTTP-level decompression ahead of our gzip limit.
        if response.is_stream_consumed:  # Pre-buffered transport (e.g. MockTransport).
            if len(response.content) > _MAX_DOWNLOAD_BYTES:
                raise ValueError("Oversized AniDB response")
            return response.content
        async for chunk in response.aiter_raw(chunk_size=64 * 1024):
            if len(data) + len(chunk) > _MAX_DOWNLOAD_BYTES:
                raise ValueError("Oversized AniDB response")
            data.extend(chunk)
    return bytes(data)


def _retry_after(path: Path) -> float:
    try:
        return float(json.loads(path.read_text(encoding="utf-8"))["retry_after"])
    except FileNotFoundError:
        return 0.0


async def _load_anidb_titles(
    base_dir: str | Path,
    config: dict[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, str]:
    cache = cache_for(base_dir, config)
    ttl = cache.ttl("anidb", "anime_titles")
    # Never request a daily dump if we cannot coordinate its reuse across sessions.
    if not cache.is_enabled("anidb") or not ttl:
        return {}
    path = cache.root / "anidb" / "anime_titles_main.json"
    # Rate-limit state is independent of cached content and survives --clear-cache.
    attempts = path.with_suffix(".state")
    disk = await asyncio.to_thread(_read_disk_titles, path)
    if disk and disk[1] and disk[0] > time.time():
        return disk[1]
    stale = disk[1] if disk else {}
    try:
        async with exclusive_file_lock(path.with_suffix(".lock"), wait_seconds=_DOWNLOAD_DEADLINE + 5):
            disk = await asyncio.to_thread(_read_disk_titles, path)
            now = time.time()
            stale = disk[1] if disk else {}
            if (stale and disk and disk[0] > now) or await asyncio.to_thread(_retry_after, attempts) > now:
                return stale
            # Reserve before I/O so a killed process cannot trigger a download storm.
            await asyncio.to_thread(_atomic_json, attempts, {"attempt": now, "retry_after": now + ANIDB_MIN_TTL_SECONDS})
            try:
                async with asyncio.timeout(_DOWNLOAD_DEADLINE):
                    if client is None:
                        async with httpx.AsyncClient(timeout=30) as owned:
                            raw = await _download_titles(owned)
                    else:
                        raw = await _download_titles(client)
                titles = await asyncio.to_thread(parse_anidb_main_titles, raw)
                if not titles:
                    raise ValueError("No main titles")
            except (httpx.HTTPError, OSError, EOFError, zlib.error, ParseError, LookupError, ValueError) as exc:
                logger.debug("ANIMEZ: AniDB title dump unavailable (%s)", type(exc).__name__)
                await asyncio.to_thread(_atomic_json, attempts, {"attempt": now, "retry_after": time.time() + ANIDB_FAILURE_COOLDOWN_SECONDS})
                return stale
            with suppress(OSError):
                await asyncio.to_thread(_atomic_json, path, {"version": 1, "fetched_at": now, "expires_at": now + ttl, "titles": titles})
            return titles
    except OSError, ValueError, TypeError, KeyError:
        # Read-only cache, malformed coordination data, or another slow downloader.
        return stale


async def anidb_id_for_mal(
    mal_id: int,
    base_dir: str | Path,
    config: dict[str, Any] | None = None,
    *,
    anilist_id: int = 0,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Look up an unambiguous AniDB ID for a MyAnimeList ID via ARM."""
    if mal_id <= 0:
        return 0
    cache = cache_for(base_dir, config)
    key = f"{mal_id}:anilist:{anilist_id}" if anilist_id else str(mal_id)
    cached = await cache.get("arm", "mal_to_anidb", key)
    if not is_cache_miss(cached):
        return _positive_int(cached)

    async def lookup(session: httpx.AsyncClient) -> int:
        response = await session.get(ARM_IDS_URL, params={"source": "myanimelist", "id": mal_id, "include": "anidb"})
        response.raise_for_status()
        payload = response.json()
        # A season can have a null MAL mapping in ARM even when AniList
        # supplies both IDs. Never use this fallback to break an ambiguous tie.
        if anilist_id > 0 and payload == {"anidb": None}:
            response = await session.get(ARM_IDS_URL, params={"source": "anilist", "id": anilist_id, "include": "anidb,myanimelist"})
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or cast(dict[str, Any], payload).get("myanimelist") not in (None, mal_id):
                return 0
        return _extract_anidb_id(payload)

    try:
        if client is not None:
            anidb_id = await lookup(client)
        else:
            async with httpx.AsyncClient(timeout=10.0) as owned:
                anidb_id = await lookup(owned)
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug(f"ANIMEZ: ARM MAL->AniDB lookup unavailable for MAL {mal_id}: {exc}", extra={"markup": False})
        return 0

    await cache.set("arm", "mal_to_anidb", key, anidb_id, negative=anidb_id <= 0)
    return anidb_id


async def anidb_main_title(
    anidb_id: int,
    base_dir: str | Path,
    config: dict[str, Any] | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Return the exact AniDB main title for an AniDB ID, or '' if unavailable."""
    if anidb_id <= 0:
        return ""
    titles = await _load_anidb_titles(base_dir, config, client=client)
    return titles.get(str(anidb_id), "")


async def resolve_anidb_identity(
    *,
    mal_id: int,
    anidb_id: int = 0,
    anilist_id: int = 0,
    base_dir: str | Path = "",
    config: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> tuple[int, str]:
    """Keep the mapped AniDB ID with the title it identifies."""
    aid = anidb_id if anidb_id > 0 else await anidb_id_for_mal(mal_id, base_dir, config, anilist_id=anilist_id, client=client)
    return aid, await anidb_main_title(aid, base_dir, config, client=client)


async def resolve_anidb_main_title(
    *,
    mal_id: int,
    anidb_id: int = 0,
    base_dir: str | Path = "",
    config: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Resolve the exact AniDB main title from an AniDB ID or MyAnimeList ID."""
    _, title = await resolve_anidb_identity(mal_id=mal_id, anidb_id=anidb_id, base_dir=base_dir, config=config, client=client)
    return title
