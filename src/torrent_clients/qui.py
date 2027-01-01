"""Native Qui API. Only stable instance IDs escape discovery, never connection details."""

import asyncio
import hashlib
import ipaddress
import json
import re
import ssl
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from time import monotonic
from typing import Any, TypeGuard, cast
from urllib.parse import unquote, urlencode, urlsplit
from weakref import ref

import httpx

from src.torrent_clients.qbit_protocol import AddOutcome, QbitHashes, add_outcome


class RouteHold(Exception):  # noqa: N818
    """A safe, user-visible reason to leave an injection pending."""


class AmbiguousAdd(RouteHold):
    """The server may have added the torrent. Reconcile by hash before retrying."""


class _Unavailable(RouteHold):
    """A cold instance did not respond to its read-only health probe."""


def native_url(url: str) -> str:
    try:
        address = url.strip()
        parsed = urlsplit(address)
        path = unquote(parsed.path)
        if (
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and parsed.port != 0
            and not parsed.netloc.endswith(":")
            and parsed.username is None
            and "%" not in parsed.netloc
            and "proxy" not in path.lower().split("/")
            and not re.search(r"[\x00-\x1f\x7f]", url)
            and not re.search(r"[\\?#\s]", address)
            and not re.search(r"[\\\x00-\x1f\x7f]|%[a-fA-F0-9]{2}", path)
        ):
            if parsed.scheme == "http" and parsed.hostname != "localhost":
                try:
                    loopback = ipaddress.ip_address(parsed.hostname).is_loopback
                except ValueError:
                    loopback = False
                if not loopback:
                    raise RouteHold("Use HTTPS for non-loopback Qui servers.")
            return address.rstrip("/")
    except AttributeError, TypeError, ValueError:
        pass
    raise RouteHold("Enter the Qui server URL without credentials, query parameters or a proxy key.")


def _objects(value: Any) -> TypeGuard[list[dict[str, Any]]]:
    return isinstance(value, list) and all(isinstance(item, dict) for item in cast(list[Any], value))


def _json(response: httpx.Response) -> dict[str, Any] | list[dict[str, Any]]:
    try:
        data = response.json()
        if isinstance(data, dict) or _objects(data):
            return cast(dict[str, Any] | list[dict[str, Any]], data)
    except ValueError, RecursionError:
        pass
    raise RouteHold("Invalid JSON from Qui. Check the server URL and /api/docs.")


def check_schema(spec: dict[str, Any]) -> None:
    """Check the installed Swagger contract, including fields that prevent relocation."""
    root = "/api/instances/{instanceID}/torrents"
    try:
        paths = spec["paths"]
        item = paths[root]
        fields = item["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]["properties"]
        actions = paths[root + "/bulk-action"]["post"]["requestBody"]["content"]["application/json"]["schema"]["properties"]["action"]["enum"]
        if (
            "get" in item
            and all("get" in paths[root + "/{hash}/" + name] for name in ("files", "export"))
            and {"torrent", "category", "tags", "savepath", "autoTMM", "paused", "skip_checking", "contentLayout", "useDownloadPath"} <= fields.keys()
            and {"resume", "recheck"} <= set(actions)
        ):
            return
    except AttributeError, KeyError, TypeError:
        pass
    raise RouteHold("This Qui API lacks required torrent operations or add options. Check /api/docs and upgrade Qui.")


type Discovery = tuple[str, dict[str, dict[str, Any]]]


@dataclass
class _DiscoveryCache:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    expires: float = 0
    result: Discovery | None = None


@lru_cache(maxsize=16)
def _cache(_loop: ref[asyncio.AbstractEventLoop], _identity: tuple[str, bytes, str]) -> _DiscoveryCache:
    # Locks are event-loop local. Never retain the API key, schema or torrent inventory.
    return _DiscoveryCache()


class Qui:
    def __init__(self, settings: dict[str, Any]):
        url = native_url(settings.get("url", ""))
        key = settings.get("api_key")
        if not isinstance(key, str) or not key.strip() or not key.isascii() or not key.isprintable():
            raise RouteHold("Enter a native Qui API key.")
        key = key.strip()
        ca = settings.get("ca_file", "")
        if not isinstance(ca, str):
            raise RouteHold("Enter a valid Qui CA file path.")
        self._identity = (url, hashlib.sha256(key.encode()).digest(), ca)
        try:
            verify: ssl.SSLContext | bool = True
            if ca:
                verify = ssl.create_default_context()
                verify.load_verify_locations(cafile=ca)
            self.http = httpx.AsyncClient(base_url=url + "/api/", headers={"X-API-Key": key}, timeout=12, follow_redirects=False, verify=verify)
        except httpx.InvalidURL, ValueError, OSError:
            raise RouteHold("Check the Qui server address, native API key and CA file.") from None

    async def request(self, path: str, *, method: str | None = None, **kwargs: Any) -> httpx.Response:
        adding = "files" in kwargs
        if adding:
            # Qui allows up to 60 seconds to process an upload. Never replay the POST.
            kwargs["timeout"] = httpx.Timeout(75, connect=12)
        try:
            response = await self.http.request(method or ("POST" if kwargs else "GET"), path, **kwargs)
        except httpx.HTTPError, ValueError:
            if adding:
                raise AmbiguousAdd("Lost the Qui add response. Verify the torrent by hash.") from None
            raise _Unavailable("Could not reach Qui. Check the server address and certificate.") from None
        if response.status_code in (401, 403, 404):
            _cache(ref(asyncio.get_running_loop()), self._identity).result = None
        if response.status_code in (401, 403):
            raise RouteHold("Qui denied access. Check Instances read, Torrents write and the instance limit.")
        if response.is_server_error or response.status_code == 408:
            if adding:
                raise AmbiguousAdd("Qui did not confirm the stopped add. Verify the torrent by hash.")
            raise _Unavailable(f"Qui returned HTTP {response.status_code}. Check the instance connection.")
        if not response.is_success:
            raise RouteHold(f"Qui returned HTTP {response.status_code}. Check connectivity and /api/docs.")
        return response

    async def discover(self, *, check_access: bool = False, cached: bool = False, required: set[str] | None = None) -> Discovery:
        entry = _cache(ref(asyncio.get_running_loop()), self._identity)
        async with entry.lock:
            if cached and not check_access and entry.result is not None and entry.expires > monotonic():
                return deepcopy(entry.result)
            entry.result = None
            result, healthy = await self._discover(check_access, required)
            # Disabled cards are stable. Retry a failed connection on the next attempt.
            if result[1] and healthy:
                entry.result = deepcopy(result)
                entry.expires = monotonic() + 30
            return result

    async def _discover(self, check_access: bool, required: set[str] | None) -> tuple[Discovery, bool]:
        schema, version, instances = await asyncio.gather(*(self.request(path) for path in ("openapi.json", "version", "instances")))
        spec = await asyncio.to_thread(_json, schema)
        if not isinstance(spec, dict):
            raise RouteHold("Invalid Qui API schema.")
        check_schema(spec)
        details, items = _json(version), _json(instances)
        running = details.get("version") if isinstance(details, dict) else None
        if not isinstance(running, str) or not running or not isinstance(items, list):
            raise RouteHold("Unexpected Qui discovery response. Check the server version and /api/docs.")
        found: dict[str, dict[str, Any]] = {}
        healthy = True
        for item in items:
            if not isinstance(item.get("name"), str):
                raise RouteHold("Invalid Qui instance.")
            number = item.get("id")
            name = f"qui:{number}"
            if type(number) is not int or number < 1 or name in found:
                raise RouteHold("Invalid or duplicate Qui instance ID.")
            active = item.get("isActive", True) is True and item.get("connectionStatus") != "disabled" and not item.get("hasDecryptionError")
            online = active and item.get("connected") is True
            # /instances is cache-only. A newly started Qui can report an active
            # client disconnected until the first live read initializes it.
            cold = active and not online and item.get("isActive") is True and not item.get("connectionStatus")
            if (cold and (required is None or name in required)) or (online and check_access):
                try:
                    probe = await self.request(torrent_endpoint(name) + "?limit=1")
                    self._page(_json(probe))
                    online = True
                    check_access = False
                except _Unavailable:
                    online = False
            if active and not online:
                healthy = False
            found[name] = {"name": item["name"], "online": online}
        return (running, found), healthy

    @staticmethod
    def _page(data: dict[str, Any] | list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int, bool | None]:
        if not isinstance(data, dict) or data.get("exprError") or data.get("partialResults") or "torrents" not in data:
            raise RouteHold("Invalid Qui inventory.")
        total, batch, more = data.get("total"), data["torrents"], data.get("hasMore")
        if batch is None and total == 0:
            batch = []
        if (
            type(total) is not int
            or total < 0
            or (more is not None and not isinstance(more, bool))
            or not _objects(batch)
            or any(not isinstance(row.get("hash"), str) or not row["hash"] for row in batch)
        ):
            raise RouteHold("Invalid Qui inventory.")
        return batch, total, more

    async def probe(self, root: str, expr: str, *, limit: int) -> list[dict[str, Any]]:
        """One filtered page only. Never retry an unsupported expression unfiltered."""
        filters = urlencode({"filters": json.dumps({"expr": expr})})
        data = _json(await self.request(f"{root}?page=0&limit={limit}&sort=added_on&order=desc&{filters}"))
        return self._page(data)[0]

    async def torrents(self, root: str, infohash: str = "", *, owner_path: str = "", probe_size: int | None = None) -> list[dict[str, Any]]:
        query = "limit=2000&sort=added_on&order=asc"
        if infohash:
            query += "&" + urlencode({"filters": json.dumps({"hashes": [infohash.lower()]})})
        elif owner_path.startswith("/") and not owner_path.startswith("//") and len(owner_path.encode()) <= 512:
            # Return a superset of owners(). Keep empty or noncanonical paths for
            # local normalization, including torrents without a content path.
            anchor = json.dumps(owner_path.rstrip("/") + "/", ensure_ascii=False)
            expr = (
                f"{anchor} startsWith ContentPath"
                + r' || ContentPath == "" || ContentPath contains "\\" || ContentPath contains "//" || ContentPath contains "/./" || ContentPath endsWith "/."'
            )
            if probe_size is not None:
                expr = f"!AutoManaged && Progress == 1 && AmountLeft == 0 && TotalSize == {probe_size} && ({expr})"
                return await self.probe(root, expr, limit=32)
            query += "&" + urlencode({"filters": json.dumps({"expr": expr})})
        elif probe_size is not None:
            return []
        # New additions normally sort last. Restart once if the pages drift.
        for _ in range(2):
            rows: list[dict[str, Any]] = []
            expected = None
            page = 0
            while True:
                data = _json(await self.request(f"{root}?page={page}&{query}"))
                if owner_path and isinstance(data, dict) and data.get("exprError") and not data.get("partialResults"):
                    return await self.torrents(root)
                batch, total, more = self._page(data)
                if expected is not None and total != expected:
                    break
                expected = total
                rows.extend(batch)
                if len(rows) == total and not more:
                    if len({row["hash"].lower() for row in rows}) == total:
                        return rows
                    break
                if more is False or not batch or len(rows) >= total:
                    break
                page += 1
        raise RouteHold("Qui inventory changed during discovery. Retry.")

    async def files(self, root: str, infohash: str) -> list[dict[str, Any]]:
        files = _json(await self.request(f"{root}/{infohash}/files?refresh=true"))
        if not isinstance(files, list) or not files:
            raise RouteHold("Qui could not confirm torrent files.")
        return files

    async def export(self, root: str, infohash: str) -> bytes:
        return (await self.request(f"{root}/{infohash}/export")).content

    async def add(self, root: str, data: dict[str, str], files: dict[str, Any], *, hashes: QbitHashes | None = None) -> None:
        result = await self.request(root, data=data, files=files)
        try:
            body = _json(result)
        except RouteHold:
            raise AmbiguousAdd("Invalid Qui add response. Verify the torrent by hash.") from None
        if (
            result.status_code != 201
            or not isinstance(body, dict)
            or type(body.get("added")) is not int
            or body["added"] != 1
            or add_outcome(body, hashes) is not AddOutcome.ACCEPTED
        ):
            raise AmbiguousAdd("Qui did not confirm the stopped add. Verify the torrent by hash.")

    async def delete_tag(self, root: str, tag: str) -> None:
        result = await self.request(root.removesuffix("/torrents") + "/tags", method="DELETE", json={"tags": [tag]})
        body = _json(result)
        if not isinstance(body, dict) or body.get("message") != "Tags deleted successfully":
            raise RouteHold("Qui did not confirm temporary tag cleanup.")

    async def action(self, root: str, infohash: str, action: str) -> None:
        result = await self.request(root + "/bulk-action", json={"hashes": [infohash], "action": action})
        body = _json(result)
        # Qui 1.37 acknowledges bulk actions with a message, not a boolean.
        if not isinstance(body, dict) or body.get("error") or body.get("success", body.get("message") == "Bulk action completed successfully") is not True:
            raise RouteHold("Qui did not confirm the torrent action.")


def torrent_endpoint(name: str) -> str:
    if not re.fullmatch(r"qui:[1-9]\d*", name):
        raise RouteHold("Invalid Qui instance.")
    return f"instances/{name[4:]}/torrents"
