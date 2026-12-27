"""One stopped-add and verification protocol across all three qBittorrent transports."""

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Literal, cast

import httpx
import requests
from torf import Torrent

from src.torrent_clients.qbit_protocol import AddOutcome, QbitHashes, add_failed, add_outcome, qbit_dump, qbit_hashes
from src.torrent_clients.qbittorrent import QbitAccess, QbitAdd, QbittorrentClientMixin, _check_action_response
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

    async def inventory(self, infohash: str | QbitHashes = "", *, owner_path: str = "") -> list[dict[str, Any]]:
        # A new inventory starts a new ownership decision, including after
        # waiting for another tracker to finish its check.
        self._sources.clear()
        hashes = qbit_hashes(infohash)
        if self.native:
            rows = await self.native.torrents(self.root, hashes.id, owner_path=owner_path)
        elif self.access:
            rows = await self.clients._qbit_read(
                self.access,
                "/api/v2/torrents/info",
                {"hashes": hashes.id} if hashes.id else {},
                lambda qbt: qbt.torrents_info(torrent_hashes=hashes.id) if hashes.id else qbt.torrents_info(),
                "list torrents",
            )
        else:
            raise RouteHold("Destination unavailable.")
        if not isinstance(rows, list):
            raise RouteHold("Could not verify client inventory.")
        inventory: list[dict[str, Any]] = []
        for row in cast(list[dict[str, Any]], rows):
            if not isinstance(row, dict):
                raise RouteHold("Could not verify client inventory.")
            if not isinstance(row.get("hash"), str) or not row["hash"]:
                if not hashes.id or not hashes.matches(row):
                    raise RouteHold("Could not verify client inventory.")
                row = dict(row, hash=hashes.id)
            if not hashes.id or hashes.matches(row):
                inventory.append(row)
        return inventory

    async def has_active_checks(self) -> bool:
        rows: list[dict[str, Any]]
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

    async def files(self, infohash: str, *, expected_pieces: int | None = None) -> list[dict[str, Any]]:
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
        if not isinstance(files, list) or not files or any(not isinstance(f, dict) for f in cast(list[object], files)):
            raise RouteHold("Client could not confirm torrent files.")
        entries = cast(list[dict[str, Any]], files)
        if self.access and self.access.session and any(f.get("progress") != 1 for f in entries):
            # Qui's proxy can cache the stopped add's initial zeroes after a
            # successful recheck. Its pieceStates route reads qBittorrent live.
            # Keep the original names and sizes for the exact layout check.
            last = -1
            for entry in entries:
                progress = entry.get("progress")
                span = entry.get("piece_range")
                if isinstance(progress, bool) or not isinstance(progress, int | float) or not 0 <= progress <= 1:
                    raise RouteHold("Invalid file progress from the proxy.")
                if not isinstance(span, list) or len(span) != 2 or type(span[0]) is not int or type(span[1]) is not int or not 0 <= span[0] <= span[1]:
                    raise RouteHold("Invalid file piece range from the proxy.")
                last = max(last, span[1])
            if expected_pieces is not None and last + 1 != expected_pieces:
                raise RouteHold("Client piece count differs from the verified payload.")
            pieces = await self.clients._qbit_read(
                self.access, "/api/v2/torrents/pieceStates", {"hash": infohash}, lambda qbt: qbt.torrents_piece_states(torrent_hash=infohash), "verify torrent pieces"
            )
            if not isinstance(pieces, list) or len(pieces) != last + 1 or any(type(p) is not int or p not in (0, 1, 2) for p in cast(list[object], pieces)):
                raise RouteHold("Proxy returned invalid piece states.")
            if expected_pieces is not None and any(p != 2 for p in cast(list[int], pieces)):
                raise RouteHold("Proxy could not confirm all torrent pieces.")
            # An existing pack can own a complete subset even when other
            # files were skipped. Require all pieces for a new submission.
            for entry in entries:
                start, end = entry["piece_range"]
                entry["progress"] = int(all(p == 2 for p in cast(list[int], pieces)[start : end + 1]))
        return entries

    async def add(self, torrent: Torrent, save: str, layout: str, category: str | None, tags: str | None, *, verified: bool = False) -> None:
        hashes = qbit_hashes(torrent)
        submission = QbitAdd(await asyncio.to_thread(qbit_dump, torrent), save, layout, category, tags, True, verified)
        data = submission.form()
        data["useDownloadPath"] = "false"
        if self.native:
            await self.native.add(self.root, data, {"torrent": submission.file}, hashes=hashes)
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
                verify = qbt._VERIFY_WEBUI_CERTIFICATE
                response = await asyncio.to_thread(qbt._session.post, url, data=data, files=files, timeout=(12, 75), allow_redirects=False, verify=verify)
            else:
                raise RouteHold("Destination unavailable.")
        except TimeoutError, httpx.HTTPError, requests.RequestException:
            raise AmbiguousAdd("Lost the client add response. Verify the torrent by hash.") from None
        if response.status_code == 408 or response.status_code >= 500:
            raise AmbiguousAdd("Client did not confirm the stopped add. Verify the torrent by hash.")
        outcome = add_outcome(response.text, hashes)
        if response.status_code != 200 or outcome is AddOutcome.REJECTED:
            raise RouteHold("qBittorrent did not accept the stopped torrent.")
        if outcome is not AddOutcome.ACCEPTED:
            raise AmbiguousAdd("Client did not confirm the stopped add. Verify the torrent by hash.")

    async def clear_submission_tag(self, tag: str) -> None:
        # This operation also removes the tag from the client's global tag list.
        # Never pass configured labels or arbitrary journal contents to deleteTags.
        if not re.fullmatch(r"ua-pending-[0-9a-f]{32}", tag):
            raise RouteHold("Unexpected submission tag.")
        if self.native:
            await self.native.delete_tag(self.root, tag)
        elif self.access and self.access.session:
            result = await self.access.session.post(self.access.proxy_url + "/api/v2/torrents/deleteTags", data={"tags": tag}, follow_redirects=False)
            if result.status_code not in (200, 204) or add_failed(result.text):
                raise RouteHold("The proxy did not confirm temporary tag cleanup.")
        elif self.access and self.access.qbt_client:
            options: dict[str, Any] = {"allow_redirects": False, "hooks": {"response": _check_action_response}}
            await asyncio.to_thread(self.access.qbt_client.torrents_delete_tags, tags=tag, requests_args=options)
        else:
            raise RouteHold("Destination unavailable.")

    async def action(self, infohash: str, action: Literal["start", "resume", "recheck", "setSuperSeeding"] = "start") -> None:
        # The mutation only takes a hash. A timeout or lost response must
        # return to journal reconciliation, never retry against a replacement.
        if self.native:
            if action == "setSuperSeeding":
                raise RouteHold("Native Qui does not support super-seeding.")
            await self.native.action(self.root, infohash, "resume" if action == "start" else action)
            return
        data = {"hashes": infohash}
        if action == "setSuperSeeding":
            data["value"] = "true"
        try:
            if self.access and self.access.session and self.access.proxy_url:
                result = await self.access.session.post(self.access.proxy_url + "/api/v2/torrents/" + action, data=data, follow_redirects=False)
            elif self.access and self.access.qbt_client:
                # As for add(), bypass qbittorrentapi's internal request replay.
                qbt = self.access.qbt_client
                url = qbt._url.build("torrents", action)
                result = await asyncio.to_thread(qbt._session.post, url, data=data, timeout=(10, 10), allow_redirects=False, verify=qbt._VERIFY_WEBUI_CERTIFICATE)
            else:
                raise RouteHold("Destination unavailable.")
        except Exception:
            raise RouteHold("qBittorrent action failed. Check the client and retry.") from None
        if result.status_code not in (200, 204) or add_failed(result.text):
            raise RouteHold("qBittorrent action failed. Check the client and retry.")
