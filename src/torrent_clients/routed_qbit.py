"""One stopped-add and verification protocol across all three qBittorrent transports."""

import asyncio
import re
from dataclasses import dataclass
from typing import Any, cast

from torf import Torrent

from src.torrent_clients.qbittorrent import QbitAccess, QbittorrentClientMixin
from src.torrent_clients.qui import Qui, RouteHold, torrent_endpoint


@dataclass
class Target:
    name: str
    clients: QbittorrentClientMixin
    native: Qui | None = None
    access: QbitAccess | None = None

    @property
    def root(self) -> str:
        return torrent_endpoint(self.name)

    async def inventory(self, infohash: str = "") -> list[dict[str, Any]]:
        if self.native:
            rows = await self.native.torrents(self.root, infohash)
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
        return [row for row in cast(list[dict[str, Any]], rows) if not infohash or row["hash"].lower() == infohash]

    async def files(self, infohash: str) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[\da-fA-F]{40}|[\da-fA-F]{64}", infohash):
            raise RouteHold("Invalid torrent hash in inventory.")
        if self.native:
            files = (await self.native.request(f"{self.root}/{infohash}/files")).json()
        elif self.access:
            files = await self.clients._qbit_read(
                self.access, "/api/v2/torrents/files", {"hash": infohash}, lambda qbt: qbt.torrents_files(torrent_hash=infohash), "verify torrent files"
            )
        else:
            raise RouteHold("Destination unavailable.")
        if not isinstance(files, list) or not files:
            raise RouteHold("Client could not confirm torrent files.")
        return cast(list[dict[str, Any]], files)

    async def add(self, torrent: Torrent, save: str, layout: str, category: str | None, tags: str | None) -> None:
        data = {"savepath": save, "contentLayout": layout, "autoTMM": "false", "useDownloadPath": "false", "paused": "true", "skip_checking": "false"}
        if category:
            data["category"] = category
        if tags:
            data["tags"] = tags
        file = ("upload.torrent", torrent.dump(), "application/x-bittorrent")
        if self.native:
            result = await self.native.request(self.root, data=data, files={"torrent": file})
            if result.status_code != 201 or result.json().get("added") != 1:
                raise RouteHold("Qui did not confirm the stopped add.")
        elif self.access and self.access.session:
            data.update(stopped="true", seedMode="false")
            await self.clients._add_torrent_via_proxy(self.access.session, self.access.proxy_url, torrent.infohash, data, {"torrents": file})
        elif self.access and self.access.qbt_client:
            await self.clients._add_torrent_direct(
                self.access.qbt_client,
                torrent.infohash,
                {
                    "torrent_files": file[1],
                    "save_path": save,
                    "content_layout": layout,
                    "category": category,
                    "tags": tags,
                    "use_auto_torrent_management": False,
                    "useDownloadPath": "false",
                    "is_stopped": True,
                    "is_paused": True,
                    "paused": True,
                    "is_skip_checking": False,
                    "seedMode": "false",
                },
            )
        else:
            raise RouteHold("Destination unavailable.")

    async def action(self, infohash: str, *, recheck: bool) -> None:
        if self.native:
            await self.native.request(self.root + "/bulk-action", json={"hashes": [infohash], "action": "recheck" if recheck else "resume"})
        elif self.access and self.access.session:
            root = self.access.proxy_url + "/api/v2/torrents/"
            data = {"hashes": infohash}
            result = await self.access.session.post(root + ("recheck" if recheck else "start"), data=data)
            if result.status_code == 404 and not recheck:
                result = await self.access.session.post(root + "resume", data=data)
            result.raise_for_status()
        elif self.access and self.access.qbt_client:
            qbt = self.access.qbt_client
            await asyncio.to_thread(qbt.torrents_recheck if recheck else qbt.torrents_resume, torrent_hashes=infohash)
        else:
            raise RouteHold("Destination unavailable.")
