"""Native Qui API. Only stable instance IDs escape discovery, never connection details."""

import asyncio
import re
from typing import Any
from urllib.parse import urlsplit

import httpx


class RouteHold(Exception):  # noqa: N818
    """A safe, user-visible reason to leave an injection pending."""


def native_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
        or "\\" in url
        or "/proxy/" in parsed.path
    ):
        raise RouteHold("Enter the Qui server URL without credentials, query parameters or a proxy key.")
    return url.rstrip("/")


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


class Qui:
    def __init__(self, settings: dict[str, Any]):
        url = native_url(settings.get("url", ""))
        key = settings.get("api_key", "").strip()
        if not key:
            raise RouteHold("Enter a native Qui API key.")
        try:
            self.http = httpx.AsyncClient(base_url=url + "/api/", headers={"X-API-Key": key}, timeout=12, follow_redirects=False)
        except httpx.InvalidURL, ValueError:
            raise RouteHold("Check the Qui server address and native API key.") from None

    async def request(self, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self.http.request("POST" if kwargs else "GET", path, **kwargs)
        except httpx.HTTPError, ValueError:
            raise RouteHold("Could not reach Qui. Check the server address and certificate.") from None
        if response.status_code in (401, 403):
            raise RouteHold("Qui denied access. Check Instances read, Torrents write and the instance limit.")
        if not response.is_success:
            raise RouteHold(f"Qui returned HTTP {response.status_code}. Check connectivity and /api/docs.")
        return response

    async def discover(self, *, check_access: bool = False) -> tuple[str, dict[str, dict[str, Any]]]:
        schema, version, instances = await asyncio.gather(*(self.request(path) for path in ("openapi.json", "version", "instances")))
        try:
            check_schema(schema.json())
            running = version.json()["version"]
            found: dict[str, dict[str, Any]] = {}
            for item in instances.json():
                number = item["id"]
                name = f"qui:{number}"
                if type(number) is not int or number < 1 or name in found:
                    raise RouteHold("Invalid or duplicate Qui instance ID.")
                found[name] = {"name": str(item["name"]), "online": item.get("isActive", True) is True and item.get("connected") is True}
            if running:
                if check_access:
                    # Check the global Torrents scope once with a read-only operation.
                    # A successful list alone cannot prove write access.
                    for name, item in found.items():
                        if item["online"]:
                            await self.request(torrent_endpoint(name) + "?limit=1")
                            break
                return str(running), found
        except KeyError, TypeError, ValueError, AttributeError:
            pass
        raise RouteHold("Unexpected Qui discovery response. Check the server version and /api/docs.")

    async def torrents(self, root: str, infohash: str = "") -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        page = 0
        while True:
            data = (await self.request(f"{root}?page={page}&limit=2000&search={infohash}")).json()
            batch = data["torrents"]
            if batch is None and data.get("total") == 0:
                batch = []
            if not isinstance(batch, list) or data.get("exprError") or data.get("partialResults"):
                raise RouteHold("Invalid Qui inventory.")
            rows.extend(batch)
            if not data.get("hasMore", len(rows) < data["total"]):
                if len(rows) != data["total"] or len({row["hash"] for row in rows}) != len(rows):
                    raise RouteHold("Qui inventory changed during discovery. Retry.")
                return rows
            if not batch or len(rows) >= data["total"]:
                raise RouteHold("Incomplete Qui inventory.")
            page += 1


def torrent_endpoint(name: str) -> str:
    if not re.fullmatch(r"qui:[1-9]\d*", name):
        raise RouteHold("Invalid Qui instance.")
    return f"instances/{name[4:]}/torrents"
