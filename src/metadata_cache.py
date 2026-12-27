"""Persistent, provider-scoped cache for external metadata responses."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, TypeIs

from src.stats import record_event_async

_VERSION = 1
# Disk operations for a logical cache key share a worker-thread lock across event loops.
# Fixed stripes bound the lock count even for long-lived processes.
_DISK_LOCKS = tuple(threading.Lock() for _ in range(64))


class _InFlightFetch:
    __slots__ = ("task", "waiters")

    def __init__(self, task: asyncio.Task[Any]) -> None:
        self.task = task
        self.waiters = 0


_INFLIGHT: dict[tuple[asyncio.AbstractEventLoop, tuple[str, str, str, str]], _InFlightFetch] = {}
_INFLIGHT_LOCK = threading.Lock()
_MISSING = object()
_RUN_DISABLED = False
_L1_MAX_ENTRIES = 512
# (st_dev, st_ino, st_ctime_ns, st_mtime_ns, st_size)
_FileStatStamp = tuple[int, int, int, int, int]
# (expires_at, stat_stamp, value)
_L1Entry = tuple[float, _FileStatStamp, Any]
_L1_CACHE: OrderedDict[tuple[str, str, str, str], _L1Entry] = OrderedDict()
_L1_LOCK = threading.Lock()


def _stat_stamp(st: os.stat_result) -> _FileStatStamp:
    return (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)


def _is_str_dict(value: object) -> TypeIs[dict[str, Any]]:
    return isinstance(value, dict)


def _clone_value(value: Any) -> Any:
    """Return a defensive copy of JSON-compatible cached values so callers cannot mutate L1."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {k: _clone_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_value(item) for item in value]
    return copy.deepcopy(value)


def _l1_put(l1_key: tuple[str, str, str, str], entry: _L1Entry) -> None:
    with _L1_LOCK:
        _L1_CACHE[l1_key] = entry
        _L1_CACHE.move_to_end(l1_key)
        while len(_L1_CACHE) > _L1_MAX_ENTRIES:
            _L1_CACHE.popitem(last=False)


def _l1_delete(l1_key: tuple[str, str, str, str]) -> None:
    with _L1_LOCK:
        _L1_CACHE.pop(l1_key, None)


def clear_memory_cache() -> None:
    """Clear all process-local L1 metadata cache entries."""
    with _L1_LOCK:
        _L1_CACHE.clear()


def _read_disk_entry(path: Path) -> tuple[str, _FileStatStamp] | None:
    try:
        st = path.stat()
        return path.read_text(encoding="utf-8"), _stat_stamp(st)
    except OSError:
        return None


def _disk_lock_for(l1_key: tuple[str, str, str, str]) -> threading.Lock:
    return _DISK_LOCKS[hash(l1_key) % len(_DISK_LOCKS)]


def _write_disk_entry(path: Path, serialized: str) -> _FileStatStamp:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}")
    try:
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(path)
    except OSError:
        with suppress(OSError):
            temporary.unlink()
        raise
    st = path.stat()
    return _stat_stamp(st)


def _unlink_disk_entry(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _clear_disk_root(root: Path) -> None:
    if not root.exists():
        return
    for cache_file in root.rglob("*.json"):
        with suppress(OSError):
            cache_file.unlink()


def _default_config() -> dict[str, Any]:
    try:
        config_module = importlib.import_module("data.config")
        config = getattr(config_module, "config", None)
        return config if _is_str_dict(config) else {}
    except ImportError, ModuleNotFoundError:
        return {}


def _project_root() -> Path:
    """Locate the configured Upload-Assistant checkout independently of cwd."""
    try:
        config_module = importlib.import_module("data.config")
        config_file = getattr(config_module, "__file__", None)
        if config_file:
            return Path(config_file).resolve().parent.parent
    except ImportError, ModuleNotFoundError:
        pass
    return Path.cwd()


class MetadataCache:
    """JSON cache whose entries are safe to share between upload runs.

    Cache files intentionally contain no credentials.  A key is hashed so title
    searches do not become filesystem paths and every entry carries its own TTL.
    """

    def __init__(self, base_dir: str | Path, config: dict[str, Any] | None = None) -> None:
        config = config or _default_config()
        default_obj: object = config.get("DEFAULT", config) if _is_str_dict(config) else None
        default = default_obj if _is_str_dict(default_obj) else {}
        self.enabled = bool(default.get("metadata_cache_enabled", True))
        configured_dir = str(default.get("metadata_cache_dir", "data/cache/metadata")).strip()
        root = Path(base_dir) if base_dir else _project_root()
        cache_dir = Path(configured_dir or "data/cache/metadata")
        self.root = cache_dir if cache_dir.is_absolute() else root / cache_dir
        self._resolved_root = str(self.root.resolve())
        try:
            self.default_ttl = max(0, int(default.get("metadata_cache_default_ttl_hours", 168))) * 3600
        except TypeError, ValueError:
            self.default_ttl = 168 * 3600
        try:
            self.negative_ttl = max(0, int(default.get("metadata_cache_negative_ttl_minutes", 60))) * 60
        except TypeError, ValueError:
            self.negative_ttl = 60 * 60
        services = default.get("metadata_cache_services", {})
        self.services: dict[str, Any] = services if _is_str_dict(services) else {}

    def _service_settings(self, provider: str) -> dict[str, Any]:
        value = self.services.get(provider, {})
        return value if _is_str_dict(value) else {}

    def is_enabled(self, provider: str) -> bool:
        return not _RUN_DISABLED and self.enabled and bool(self._service_settings(provider).get("enabled", True))

    def ttl(self, provider: str, resource: str, negative: bool = False) -> int:
        if negative:
            return self.negative_ttl
        settings = self._service_settings(provider)
        provider_default_hours = 24 if provider == "audible" else self.default_ttl // 3600
        resource_ttl = settings.get(f"{resource}_ttl_hours", settings.get("ttl_hours", provider_default_hours))
        try:
            return max(0, int(resource_ttl)) * 3600
        except TypeError, ValueError:
            return self.default_ttl

    @staticmethod
    def _sanitize(name: str) -> str:
        return "".join(char for char in name.lower() if char.isalnum() or char in "_-")

    def _l1_key(self, provider: str, resource: str, key: str) -> tuple[str, str, str, str]:
        return (self._resolved_root, self._sanitize(provider), self._sanitize(resource), key)

    def _path(self, provider: str, resource: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        safe_provider = self._sanitize(provider)
        safe_resource = self._sanitize(resource)
        return self.root / safe_provider / safe_resource / f"{digest}.json"

    async def get(self, provider: str, resource: str, key: str) -> Any:
        if not self.is_enabled(provider):
            await record_event_async("cache", service=provider, operation=resource, outcome="bypass")
            return _MISSING
        l1_key = self._l1_key(provider, resource, key)
        path = self._path(provider, resource, key)

        with _L1_LOCK:
            cached = _L1_CACHE.get(l1_key)
        if cached is not None:
            expires_at, cached_stamp, cached_value = cached
            try:
                st = path.stat()
            except OSError:
                _l1_delete(l1_key)
                await record_event_async("cache", service=provider, operation=resource, outcome="miss")
                return _MISSING
            if _stat_stamp(st) == cached_stamp:
                if expires_at >= time.time():
                    with _L1_LOCK:
                        if l1_key in _L1_CACHE:
                            _L1_CACHE.move_to_end(l1_key)
                    await record_event_async("cache", service=provider, operation=resource, outcome="hit")
                    return _clone_value(cached_value)
                _l1_delete(l1_key)
                await record_event_async("cache", service=provider, operation=resource, outcome="miss")
                return _MISSING
            _l1_delete(l1_key)

        outcome = "miss"
        value = _MISSING
        disk_entry = await asyncio.to_thread(_read_disk_entry, path)
        if disk_entry is not None:
            raw, stamp = disk_entry
            try:
                entry = json.loads(raw)
                expires_at = float(entry.get("expires_at", 0)) if _is_str_dict(entry) else 0.0
                if _is_str_dict(entry) and entry.get("version") == _VERSION and expires_at >= time.time():
                    parsed_value = entry.get("value", _MISSING)
                    if parsed_value is not _MISSING:
                        outcome = "hit"
                        _l1_put(l1_key, (expires_at, stamp, parsed_value))
                        value = _clone_value(parsed_value)
            except ValueError, TypeError:
                pass
        await record_event_async("cache", service=provider, operation=resource, outcome=outcome)
        return value

    async def set(self, provider: str, resource: str, key: str, value: Any, *, negative: bool = False) -> None:
        if not self.is_enabled(provider):
            return
        ttl = self.ttl(provider, resource, negative)
        if ttl <= 0:
            return
        l1_key = self._l1_key(provider, resource, key)
        path = self._path(provider, resource, key)
        now = time.time()
        expires_at = now + ttl
        entry: dict[str, Any] = {"version": _VERSION, "fetched_at": now, "expires_at": expires_at, "value": value}
        try:
            serialized = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        except TypeError, ValueError:
            return
        snapshot = _clone_value(value)

        def write() -> None:
            with _disk_lock_for(l1_key):
                stamp = _write_disk_entry(path, serialized)
                _l1_put(l1_key, (expires_at, stamp, snapshot))

        try:
            await asyncio.to_thread(write)
            await record_event_async(
                "cache",
                service=provider,
                operation=resource,
                outcome="write",
                bytes_count=len(serialized.encode("utf-8")),
            )
        except OSError:
            return

    async def delete(self, provider: str, resource: str, key: str) -> bool:
        """Remove one cache entry from both the process-local L1 cache and disk."""
        l1_key = self._l1_key(provider, resource, key)
        path = self._path(provider, resource, key)

        def remove() -> bool:
            with _disk_lock_for(l1_key):
                _l1_delete(l1_key)
                return _unlink_disk_entry(path)

        return await asyncio.to_thread(remove)

    async def clear(self) -> None:
        """Clear all L1 entries and cached JSON files belonging to this cache root."""
        with _L1_LOCK:
            keys_to_remove = [k for k in _L1_CACHE if k[0] == self._resolved_root]
            for k in keys_to_remove:
                _L1_CACHE.pop(k, None)
        await asyncio.to_thread(_clear_disk_root, self.root)

    async def get_or_fetch(
        self,
        provider: str,
        resource: str,
        key: str,
        fetcher: Callable[[], Awaitable[Any]],
        *,
        cache_negative: bool = False,
    ) -> Any:
        """Return a cached value or deduplicate concurrent fetches for the same key."""
        if not self.is_enabled(provider):
            return await fetcher()
        cached = await self.get(provider, resource, key)
        if not is_cache_miss(cached):
            return cached

        l1_key = self._l1_key(provider, resource, key)
        loop = asyncio.get_running_loop()
        flight_key = (loop, l1_key)
        done_result: Any = _MISSING
        active_entry: _InFlightFetch | None = None
        with _INFLIGHT_LOCK:
            entry = _INFLIGHT.get(flight_key)
            if entry is not None and entry.task.done():
                if not entry.task.cancelled() and entry.task.exception() is None:
                    done_result = entry.task.result()
                else:
                    entry = None

            if done_result is _MISSING:
                if entry is None:

                    async def _run_fetch() -> Any:
                        result = await fetcher()
                        if result is not None or cache_negative:
                            await self.set(provider, resource, key, result, negative=result is None)
                        return result

                    task = loop.create_task(_run_fetch())
                    entry = _InFlightFetch(task)
                    _INFLIGHT[flight_key] = entry

                    def _cleanup(
                        done_task: asyncio.Task[Any],
                        key_to_pop: tuple[asyncio.AbstractEventLoop, tuple[str, str, str, str]] = flight_key,
                        expected: _InFlightFetch = entry,
                    ) -> None:
                        with _INFLIGHT_LOCK:
                            if _INFLIGHT.get(key_to_pop) is expected:
                                _INFLIGHT.pop(key_to_pop, None)
                        if not done_task.cancelled():
                            # Retrieve any exception so asyncio never warns when all waiters were cancelled.
                            done_task.exception()

                    task.add_done_callback(_cleanup)

                entry.waiters += 1
                active_entry = entry

        if active_entry is None:
            return _clone_value(done_result)

        try:
            result = await asyncio.shield(active_entry.task)
            return _clone_value(result)
        finally:
            should_cancel = False
            with _INFLIGHT_LOCK:
                active_entry.waiters -= 1
                if active_entry.waiters == 0 and not active_entry.task.done():
                    if _INFLIGHT.get(flight_key) is active_entry:
                        _INFLIGHT.pop(flight_key, None)
                    should_cancel = True
            if should_cancel:
                active_entry.task.cancel()


def cache_for(base_dir: str | Path, config: dict[str, Any] | None = None) -> MetadataCache:
    return MetadataCache(base_dir, config)


def is_cache_miss(value: Any) -> bool:
    return value is _MISSING


def set_run_disabled(disabled: bool) -> None:
    """Apply the CLI cache override to all metadata providers in this process."""
    global _RUN_DISABLED
    _RUN_DISABLED = disabled


def tracker_metadata_cache_for(base_dir: str | Path, config: dict[str, Any]) -> MetadataCache:
    """Create the separately configured cache for explicit tracker torrent IDs."""
    default_obj: object = config.get("DEFAULT") if _is_str_dict(config) else None
    default = default_obj if _is_str_dict(default_obj) else {}
    cache_config: dict[str, Any] = {
        "DEFAULT": {
            "stats_enabled": default.get("stats_enabled", False),
            "metadata_cache_enabled": default.get("tracker_metadata_cache_enabled", True),
            "metadata_cache_dir": default.get("tracker_metadata_cache_dir", "data/cache/tracker_metadata"),
            "metadata_cache_default_ttl_hours": default.get("tracker_metadata_cache_ttl_hours", 24),
            "metadata_cache_negative_ttl_minutes": default.get("tracker_metadata_cache_negative_ttl_minutes", 15),
        }
    }
    return MetadataCache(base_dir, cache_config)
