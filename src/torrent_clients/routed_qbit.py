"""One stopped-add and verification protocol across all three qBittorrent transports."""

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
import requests
from torf import Torrent

from src.torrent_clients.qbittorrent import QbitAccess, QbitAdd, QbittorrentClientMixin, add_failed
from src.torrent_clients.qui import AmbiguousAdd, Qui, RouteHold, torrent_endpoint


@dataclass
class Target:
    name: str
    clients: QbittorrentClientMixin
    native: Qui | None = None
    access: QbitAccess | None = None
    _sources: dict[str, list[dict[str, Any]]] = field(default_factory=dict[str, list[dict[str, Any]]])

    async def source_files(self, infohash: str) -> list[dict[str, Any]]:
        # Share reads within one ownership/placement decision only.
        if infohash not in self._sources:
            self._sources[infohash] = await self.files(infohash)
        return self._sources[infohash]

    @property
    def root(self) -> str:
        return torrent_endpoint(self.name)

    async def inventory(self, infohash: str = "", *, owner_path: str = "") -> list[dict[str, Any]]:
        # A new inventory starts a new ownership decision, including after
        # waiting for another tracker to finish its check.
        self._sources.clear()
        if self.native:
            rows = await self.native.torrents(self.root, infohash, owner_path=owner_path)
        elif self.access:
            rows = await self.clients._qbit_read(
                self.access,
                "/api/v2/torrents/info",
                {"hashes": infohash} if infohash else {},
                lambda qbt: qbt.torrents_info(torrent_hashes=infohash) if infohash else qbt.torrents_info(),
                "list torrents",
            )
        else:
            raise RouteHold("Destination unavailable.")
        if not isinstance(rows, list):
            raise RouteHold("Could not verify client inventory.")
        return [row for row in cast(list[dict[str, Any]], rows) if not infohash or row["hash"].lower() == infohash.lower()]

    async def has_active_checks(self) -> bool:
        if self.native:
            rows = await self.native.probe(self.root, 'string(State) == "checkingDL" || string(State) == "checkingUP" || string(State) == "checkingResumeData"', limit=1)
        elif self.access:
            rows = await self.clients._qbit_read(
                self.access,
                "/api/v2/torrents/info",
                {"filter": "checking", "limit": "1"},
                lambda qbt: qbt.torrents_info(status_filter="checking", limit=1),
                "check recheck queue",
            )
        else:
            raise RouteHold("Destination unavailable.")
        if not isinstance(rows, list) or (rows and (not isinstance(rows[0], dict) or rows[0].get("state") not in {"checkingDL", "checkingUP", "checkingResumeData"})):
            raise RouteHold("Could not verify the client recheck queue.")
        return bool(rows)

    async def files(self, infohash: str) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[\da-fA-F]{40}|[\da-fA-F]{64}", infohash):
            raise RouteHold("Invalid torrent hash in inventory.")
        if self.native:
            files = await self.native.files(self.root, infohash)
        elif self.access:
            files = await self.clients._qbit_read(
                self.access, "/api/v2/torrents/files", {"hash": infohash}, lambda qbt: qbt.torrents_files(torrent_hash=infohash), "verify torrent files"
            )
        else:
            raise RouteHold("Destination unavailable.")
        if not isinstance(files, list) or not files:
            raise RouteHold("Client could not confirm torrent files.")
        return cast(list[dict[str, Any]], files)

    async def add(self, torrent: Torrent, save: str, layout: str, category: str | None, tags: str | None, *, verified: bool = False) -> None:
        submission = QbitAdd(await asyncio.to_thread(torrent.dump), save, layout, category, tags, True, verified)
        data = submission.form()
        data["useDownloadPath"] = "false"
        if self.native:
            await self.native.add(self.root, data, {"torrent": submission.file})
            return
        data.update(stopped="true", seedMode=data["skip_checking"])
        files = {"torrents": submission.file}
        # The journal owns retries. Even qbittorrentapi.torrents_add can replay a
        # timed-out POST internally, so use its authenticated session directly.
        try:
            if self.access and self.access.session:
                response = await self.access.session.post(
                    self.access.proxy_url + "/api/v2/torrents/add", data=data, files=files, timeout=httpx.Timeout(75, connect=12), follow_redirects=False
                )
            elif self.access and self.access.qbt_client:
                qbt = self.access.qbt_client
                url = qbt._url.build("torrents", "add")
                verify = bool(self.access.client.get("VERIFY_WEBUI_CERTIFICATE", True))
                response = await asyncio.to_thread(qbt._session.post, url, data=data, files=files, timeout=(12, 75), allow_redirects=False, verify=verify)
            else:
                raise RouteHold("Destination unavailable.")
        except TimeoutError, httpx.HTTPError, requests.RequestException:
            raise AmbiguousAdd("Lost the client add response. Verify the torrent by hash.") from None
        if response.status_code == 408 or response.status_code >= 500:
            raise AmbiguousAdd("Client did not confirm the stopped add. Verify the torrent by hash.")
        if response.status_code != 200 or add_failed(response.text):
            raise RouteHold("qBittorrent did not accept the stopped torrent.")

    async def action(self, infohash: str, *, recheck: bool = False, super_seed: bool = False) -> None:
        if self.native:
            if super_seed:
                raise RouteHold("Native Qui does not support super-seeding.")
            await self.native.action(self.root, infohash, "recheck" if recheck else "resume")
        elif self.access:
            try:
                await self.clients._qbit_action(self.access, infohash, "setSuperSeeding" if super_seed else "recheck" if recheck else "start")
            except Exception:
                raise RouteHold("qBittorrent action failed. Check the client and retry.") from None
        else:
            raise RouteHold("Destination unavailable.")
