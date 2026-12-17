# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import os
import re
import shutil
import time
import urllib.parse
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, TypeIs, cast

import defusedxml.xmlrpc
import httpx
import qbittorrentapi
from torf import Torrent

from src.console import logger
from src.meta import Meta
from src.stats import record_event_async
from src.torrent_clients import DelugeClientMixin, QbittorrentClientMixin, RtorrentClientMixin, TransmissionClientMixin
from src.torrent_clients.path_utils import coerce_str_list, is_path_under, single_file_content_path
from src.torrent_clients.qbittorrent import QbitAccess, qui_request
from src.torrent_manifest import TorrentManifest
from src.torrent_policy import HDBITS_POLICY, PIECE_SIZE_MAX, PIECE_SIZE_MIN, TorrentStats, generic_reuse_allowed
from src.torrentcreate import DISC_EXCLUDE_GLOBS, SUBTITLE_EXTENSIONS, TorrentCreator


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


# Secure XML-RPC client using defusedxml to prevent XML attacks
defusedxml.xmlrpc.monkey_patch()


class Clients(QbittorrentClientMixin, RtorrentClientMixin, DelugeClientMixin, TransmissionClientMixin):
    def __init__(self, config: dict[str, Any]) -> None:
        """Initialize torrent-client operations with the application config."""
        self.config = config
        self._tracker_comment_hosts: dict[str, tuple[str, ...]] | None = None

    @staticmethod
    def _client_infohash(candidate: str | Path, torrent: Torrent) -> str:
        """Keep the client's hash when its exported torrent is named by infohash."""
        candidate_stem = Path(candidate).stem.strip().lower()
        if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", candidate_stem):
            return candidate_stem
        return str(torrent.infohash)

    @staticmethod
    def _matches_tracker_host(host: str, tracker_hosts: dict[str, tuple[str, ...]]) -> str | None:
        for tracker_name, domains in tracker_hosts.items():
            if any(host == domain or host.endswith(f".{domain}") for domain in domains):
                return tracker_name
        return None

    def _get_tracker_comment_hosts(self) -> dict[str, tuple[str, ...]]:
        if self._tracker_comment_hosts is None:
            from src.trackersetup import get_tracker_comment_hosts

            self._tracker_comment_hosts = get_tracker_comment_hosts(self.config)
        return self._tracker_comment_hosts

    def _extract_tracker_ids_from_comment(self, comment: str) -> dict[str, str]:
        """Extract known tracker IDs from a torrent comment URL set."""
        if not comment:
            return {}

        def _last_path_id(path: str) -> str | None:
            """Extract a numeric tracker ID from the end of a URL path."""
            match = re.search(r"/(\d+)$", path)
            return match.group(1) if match else None

        def _query_id(query: str, key: str) -> str | None:
            """Extract the first value for key from a URL query string."""
            values = urllib.parse.parse_qs(query).get(key)
            return values[0] if values else None

        tracker_ids: dict[str, str] = {}
        urls: list[str] = re.findall(r"https?://[^\s\"'<>]+", comment)
        tracker_hosts = self._get_tracker_comment_hosts()
        for url in urls:
            parsed = urllib.parse.urlparse(url)
            host = (parsed.hostname or "").lower()
            path = parsed.path

            matched_tracker = self._matches_tracker_host(host, tracker_hosts)

            if not matched_tracker:
                continue

            # Canonical-class-name → established metadata key mapping
            _tracker_key_aliases: dict[str, str] = {
                "PASSTHEPOPCORN": "ptp",
                "HDBITS": "hdb",
                "BEYONDHD": "bhd",
                "BLUTOPIA": "blu",
                "ONLYENCODES": "oe",
                "BROADCASTHENET": "broadcasthenet",
            }
            tracker_key = _tracker_key_aliases.get(matched_tracker, matched_tracker.lower())

            if matched_tracker == "PASSTHEPOPCORN":
                ptp_id = _query_id(parsed.query, "torrentid")
                if ptp_id:
                    tracker_ids[tracker_key] = ptp_id
            elif matched_tracker == "HDBITS":
                hdb_id = _query_id(parsed.query, "id")
                if hdb_id:
                    tracker_ids[tracker_key] = hdb_id
            elif matched_tracker in {"BROADCASTHENET", "HAPPYFAPPY", "KUFIRC"}:
                query_id = _query_id(parsed.query, "id")
                if query_id:
                    tracker_ids[tracker_key] = query_id
            elif matched_tracker in {"BeyondHD", "BEYONDHD"}:
                match = re.search(r"/details/(\d+)", path)
                if match:
                    tracker_ids[tracker_key] = match.group(1)
            elif matched_tracker in {"ORPHEUS", "BJSHARE", "SIMURG"}:
                torrent_id = _query_id(parsed.query, "torrentid")
                if torrent_id:
                    tracker_ids[tracker_key] = torrent_id
            else:
                # UNIT3D style: last path ID
                tracker_id = _last_path_id(path)
                if tracker_id:
                    tracker_ids[tracker_key] = tracker_id

        return tracker_ids

    async def add_to_client(self, meta: Meta, tracker: str, cross: bool = False) -> None:
        """Add the prepared torrent to each configured client."""
        if meta.path is None:
            logger.info("[bold red]meta.path is None, cannot add to client")
            return
        if cross:
            torrent_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/[{tracker}_cross].torrent"
        elif meta.debug:
            torrent_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/[{tracker}_DEBUG].torrent"
        else:
            torrent_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/[{tracker}].torrent"
        if meta.no_seed is True:
            logger.info("[bold red]--no-seed was passed, so the torrent will not be added to the client")
            logger.info("[bold yellow]Add torrent manually to the client")
            return
        if Path(torrent_path).exists():
            torrent = Torrent.read(torrent_path)
        else:
            logger.info(f"[bold red]Torrent file {torrent_path} does not exist, cannot add to client")
            return

        inject_clients: list[str] = []
        requested_clients = meta.requested_clients()
        if requested_clients:
            inject_clients = requested_clients
            logger.debug(f"[cyan]DEBUG: Using client from meta: {inject_clients}[/cyan]")
        elif meta.client == "none":
            logger.debug("[cyan]DEBUG: meta client is 'none', skipping adding to client[/cyan]")
            return
        else:
            try:
                inject_clients_config = self.config["DEFAULT"].get("injecting_client_list")
                if isinstance(inject_clients_config, str) and inject_clients_config.strip():
                    inject_clients = [inject_clients_config]
                    logger.debug(f"[cyan]DEBUG: Converted injecting_client_list string to list: {inject_clients}[/cyan]")
                elif isinstance(inject_clients_config, list):
                    # Filter out empty strings and whitespace-only strings
                    inject_clients_list = cast(list[Any], inject_clients_config)
                    inject_clients = [str(c).strip() for c in inject_clients_list if str(c).strip()]
                    logger.debug(f"[cyan]DEBUG: Using injecting_client_list from config: {inject_clients}[/cyan]")
                else:
                    inject_clients = []
            except Exception as e:
                logger.debug(f"[cyan]DEBUG: Error reading injecting_client_list from config: {e}[/cyan]")

            if not inject_clients:
                default_client = self.config["DEFAULT"].get("default_torrent_client")
                if isinstance(default_client, str) and default_client != "none":
                    logger.debug(f"[cyan]DEBUG: Falling back to default_torrent_client: {default_client}[/cyan]")
                    inject_clients = [default_client]

        if not inject_clients:
            logger.debug("[cyan]DEBUG: No clients configured for injecting[/cyan]")
            return

        logger.debug(f"[cyan]DEBUG: Clients to inject into: {inject_clients}[/cyan]")

        clients_config = self.config.get("TORRENT_CLIENTS", {})
        added_to_a_client = False
        for client_name in inject_clients:
            client_to_skip = self.config["TRACKERS"][tracker].get("client_to_skip", [])
            if client_name in client_to_skip:
                logger.debug(f"[cyan]DEBUG: Skipping client '{client_name}' for tracker '{tracker}' as it's in client_to_skip list[/cyan]")
                continue
            if client_name == "none" or not client_name:
                continue

            if client_name not in clients_config:
                logger.info(f"[bold red]Torrent client '{client_name}' not found in config.")
                continue

            client = clients_config[client_name]
            torrent_client = client["torrent_client"]
            await self.inject_delay(meta, tracker, client_name)

            # Must pass client_name to remote_path_map
            local_path, remote_path = await self.remote_path_map(meta, client_name)

            logger.debug(f"[bold green]Adding to {client_name} ({torrent_client})")

            operation_started = time.monotonic()
            try:
                # qBittorrent reports failures by returning False and skips by returning None; the other clients raise.
                added = True
                if torrent_client.lower() == "rtorrent":
                    await asyncio.to_thread(self.rtorrent, meta.path, torrent_path, torrent, meta, local_path, remote_path, client, tracker)
                elif torrent_client == "qbit":
                    qbit_result = await self.qbittorrent(
                        meta.path, torrent, local_path, remote_path, client, meta.is_disc, meta.filelist, meta, tracker, cross, client_name=client_name
                    )
                    if qbit_result is None:
                        # match_existing_content "require" found no copy of the files in this client.
                        continue
                    added = qbit_result
                elif torrent_client.lower() in ("deluge", "transmission"):
                    # These clients seed from the parent of the content path, which is wrong
                    # when a one-video folder was turned into a single-file torrent.
                    content_path = single_file_content_path(meta.path, torrent.name, torrent.mode == "singlefile", meta.filelist)
                    if torrent_client.lower() == "deluge":
                        await asyncio.to_thread(self.deluge, content_path, torrent_path, torrent, local_path, remote_path, client, meta.filelist)
                    else:
                        await asyncio.to_thread(self.transmission, content_path, torrent, local_path, remote_path, client, meta)
                elif torrent_client.lower() == "watch":
                    shutil.copy(torrent_path, client["watch_folder"])
                await record_event_async(
                    "api",
                    service=client_name,
                    operation="torrent_client_add",
                    outcome="success" if added else "error",
                    duration_ms=(time.monotonic() - operation_started) * 1000,
                )
                added_to_a_client = added_to_a_client or added
            except Exception as e:
                await record_event_async("api", service=client_name, operation="torrent_client_add", outcome="error", duration_ms=(time.monotonic() - operation_started) * 1000)
                logger.info(f"[bold red]Failed to add torrent to {client_name}: {e}")
        if cross and added_to_a_client:
            # One cross-seed per tracker, however many clients received it.
            await record_event_async("post_upload", service="cross_seed", operation="injected", outcome="success", destination=str(tracker).replace(" ", "").upper())
        return

    async def inject_delay(self, meta: Meta, tracker: str, client_name: str) -> None:
        """
        Applies an optional delay before injecting a torrent into the client.

        The delay can be configured either per tracker or globally in the default settings.
        When both are defined, the tracker-specific value takes precedence over the client setting.

        This mechanism exists to handle cases where a tracker requires a short amount
        of time to register the uploaded torrent hash. Injecting the torrent too early
        may cause connectivity issues, such as failing to discover peers even though
        they are already available.

        By waiting before injection, this function helps ensure proper tracker
        synchronization and more reliable peer discovery.
        """
        trackers = self.config.get("TRACKERS")
        tracker_cfg = trackers.get(tracker) if _is_str_dict(trackers) else None
        # None retains the setting while inheriting DEFAULT; 0 still disables it.
        has_tracker_delay = _is_str_dict(tracker_cfg) and tracker_cfg.get("inject_delay") is not None
        default_cfg = self.config.get("DEFAULT")
        inject_delay = (
            tracker_cfg.get("inject_delay") if has_tracker_delay and _is_str_dict(tracker_cfg) else (default_cfg.get("inject_delay", 0) if _is_str_dict(default_cfg) else 0)
        )
        if inject_delay is None or (isinstance(inject_delay, str) and not inject_delay.strip()):
            return

        try:
            inject_delay = int(inject_delay)
        except ValueError, TypeError:
            if has_tracker_delay:
                logger.info(f"{tracker}: [bold red]CONFIG ERROR: 'inject_delay' must be an integer")
            else:
                logger.info("[bold red]CONFIG ERROR: 'inject_delay' must be an integer")
            inject_delay = 0

        if inject_delay < 0:
            logger.info("[bold red]CONFIG ERROR: 'inject_delay' must be >= 0")
            inject_delay = 0
        if inject_delay > 0:
            if meta.debug or inject_delay > 5:
                if has_tracker_delay:
                    logger.info(f"{tracker}: [cyan]Waiting {inject_delay} seconds before adding to client '{client_name}'[/cyan]")
                else:
                    logger.info(f"[cyan]Waiting {inject_delay} seconds before adding to client '{client_name}'[/cyan]")
            await asyncio.sleep(inject_delay)

    async def find_existing_torrents(self, meta: Meta) -> list[str]:
        """Collect and register reusable variants from every configured search client."""
        if meta.get("skip_auto_torrent", False):
            return []
        requested = meta.requested_clients()
        if requested:
            client_names = requested
        else:
            default_cfg = self.config.get("DEFAULT")
            configured: object = default_cfg.get("searching_client_list", []) if _is_str_dict(default_cfg) else []
            client_names: list[str] = [str(name) for name in configured if str(name) and str(name) != "none"] if _is_obj_list(configured) else []
            default = str(default_cfg.get("default_torrent_client", "none")) if _is_str_dict(default_cfg) else "none"
            if not client_names and default != "none":
                client_names = [default]

        manifest = TorrentManifest(meta.base_dir, meta.uuid)
        paths: list[str] = []
        original_client = meta.client
        sessions = AsyncExitStack()
        try:
            prefetched, prefetch_durations = await self._prefetch_client_searches(meta, client_names, sessions)
            for client_name in client_names:
                if client_name not in self.config.get("TORRENT_CLIENTS", {}):
                    logger.info(f"[yellow]Client '{client_name}' not found in TORRENT_CLIENTS config, skipping...")
                    continue
                meta.client = client_name
                operation_started = time.monotonic() - prefetch_durations.pop(client_name, 0.0)
                outcome = "error"
                try:
                    if client_name in prefetched:
                        result = await self._search_single_client_for_torrent(meta, client_name, False, False, None, True, prefetched=prefetched.pop(client_name))
                    else:
                        result = await self._search_single_client_for_torrent(meta, client_name, False, False, None, True)
                    outcome = "success"
                finally:
                    await record_event_async(
                        "api", service=client_name, operation="torrent_client_search", outcome=outcome, duration_ms=(time.monotonic() - operation_started) * 1000
                    )
                candidates = result if isinstance(result, list) else [result] if isinstance(result, str) else []
                for candidate in candidates:
                    if meta.subtitle_files and not self._torrent_includes_all_local_subtitles(candidate, meta) and not self._torrent_has_no_subtitles(candidate):
                        continue
                    torrent = Torrent.read(candidate)
                    has_subs = any(Path(str(file)).suffix.casefold() in SUBTITLE_EXTENSIONS for file in torrent.files)
                    entry = manifest.register(
                        candidate,
                        "base_subs" if has_subs else "base",
                        f"client:{client_name}",
                        client_infohash=self._client_infohash(candidate, torrent),
                    )
                    managed = str(manifest.entry_path(entry))
                    if managed not in paths:
                        paths.append(managed)
                    meta.reuse_torrent_client = client_name
                    candidate_path = Path(candidate)
                    client_staging = Path(meta.base_dir) / "tmp" / meta.uuid / "torrents" / ".client"
                    if client_staging.resolve() in candidate_path.resolve().parents:
                        candidate_path.unlink(missing_ok=True)
        finally:
            meta.client = original_client
            await sessions.aclose()
        return paths

    async def _prefetch_client_searches(
        self, meta: Meta, client_names: list[str], sessions: AsyncExitStack
    ) -> tuple[dict[str, tuple[QbitAccess, list[Any] | None] | BaseException], dict[str, float]]:
        # Known hashes take the export path first. Leave its lookup and fallback order intact.
        if meta.get("torrenthash") or meta.get("ext_torrenthash"):
            return {}, {}
        configured = self.config.get("TORRENT_CLIENTS", {})
        searchable = {
            name: client for name in client_names if (client := configured.get(name)) and client.get("torrent_client", "").lower() == "qbit" and client.get("enable_search")
        }
        if len(searchable) < 2:
            return {}, {}

        search_term = meta.uuid.replace("[", ".").replace("]", ".")
        debug = meta.debug
        direct_locks: dict[int, asyncio.Lock] = {}
        durations: dict[str, float] = {}

        async def prefetch(name: str, client: dict[str, Any]) -> tuple[QbitAccess, list[Any] | None]:
            started = time.monotonic()
            try:
                access = QbitAccess(client)
                proxy_url = client.get("qui_proxy_url")
                if proxy_url:
                    ssl_context = self.create_ssl_context_for_client(client)
                    access.session = await sessions.enter_async_context(httpx.AsyncClient(timeout=10.0, verify=ssl_context))
                    access.proxy_url = proxy_url.rstrip("/")
                else:
                    access.qbt_client = await self.init_qbittorrent_client(client)
                    if access.qbt_client is None:
                        return access, None
                torrents = await self._fetch_qbit_reuse_torrents(access, search_term, debug, direct_locks)
                return access, torrents
            finally:
                durations[name] = time.monotonic() - started

        # Consume results later in priority order before updating metadata or staging files.
        results = await asyncio.gather(*(prefetch(name, client) for name, client in searchable.items()), return_exceptions=True)
        return dict(zip(searchable, results, strict=True)), durations

    async def find_existing_torrent(self, meta: Meta) -> str | None:
        """Return the preferred registered variant for compatibility with callers."""
        paths = await self.find_existing_torrents(meta)
        if not paths:
            return None
        manifest = TorrentManifest(meta.base_dir, meta.uuid)
        entries = [entry for path in paths if (entry := manifest.entry_for_path(path)) is not None]
        if meta.subtitle_files and any(entry.layout == "base_subs" for entry in entries):
            entries = [entry for entry in entries if entry.layout == "base_subs"]
        if self.config["DEFAULT"].get("prefer_max_16_torrent", False):
            entries.sort(key=lambda entry: entry.piece_size)
        else:
            # Prefer the variant closest to the piece size a new torrent would
            # get for this content. The sort is stable, so equally close
            # variants keep the order in which the clients returned them.
            entries.sort(key=lambda entry: self._piece_size_distance(entry.piece_size, entry.content_size, meta))
        chosen = entries[0]
        if chosen.origin.startswith("client:"):
            meta.reuse_torrent_client = chosen.origin.removeprefix("client:")
        meta.reuse_torrent_infohash = chosen.client_infohash
        return str(manifest.entry_path(chosen))

    @staticmethod
    def _piece_size_distance(piece_size: int, content_size: int, meta: Meta) -> int:
        """Return how many doublings separate a piece size from the recommended one."""
        recommended = TorrentCreator.calculate_piece_size(content_size, PIECE_SIZE_MIN, PIECE_SIZE_MAX, meta, piece_size=meta.max_piece_size)
        return abs(max(1, piece_size).bit_length() - max(1, recommended).bit_length())

    async def _find_existing_torrent(self, meta: Meta) -> str | None:
        """Find a reusable torrent matching the prepared metadata."""
        if meta.get("skip_auto_torrent", False):
            return None

        # Determine piece size preferences
        piece_limit = bool(self.config["DEFAULT"].get("prefer_max_16_torrent", False))
        prefer_small_pieces = piece_limit
        best_match: dict[str, Any] | None = None  # Track the best match for fallback if prefer_small_pieces is enabled
        video_only_fallback: tuple[str, str] | None = None

        default_torrent_client = cast(str, self.config["DEFAULT"]["default_torrent_client"])

        clients_to_search: list[str]
        requested_clients = meta.requested_clients()
        if requested_clients:
            clients_to_search = requested_clients
            logger.debug(f"[cyan]DEBUG: Using client from meta: {clients_to_search}[/cyan]")
        else:
            searching_list = self.config["DEFAULT"].get("searching_client_list", [])
            searching_list_values = cast(list[Any], searching_list) if isinstance(searching_list, list) else []

            if searching_list_values:
                clients_to_search = [str(c) for c in searching_list_values if str(c) and str(c) != "none"]
                logger.debug(f"[cyan]DEBUG: Using searching_client_list from config: {clients_to_search}[/cyan]")
            else:
                clients_to_search = []

            if not clients_to_search:
                if default_torrent_client and default_torrent_client != "none":
                    clients_to_search = [default_torrent_client]
                    logger.debug(f"[cyan]DEBUG: Falling back to default_torrent_client: {default_torrent_client}[/cyan]")
                else:
                    logger.info("[yellow]No clients configured for searching...[/yellow]")
                    return None

        for client_name in clients_to_search:
            if client_name not in self.config["TORRENT_CLIENTS"]:
                logger.info(f"[yellow]Client '{client_name}' not found in TORRENT_CLIENTS config, skipping...")
                continue

            result = await self._search_single_client_for_torrent(meta, client_name, prefer_small_pieces, piece_limit, best_match)

            if result:
                candidate_path = result.get("torrent_path") if isinstance(result, dict) else result
                if meta.subtitle_files and isinstance(candidate_path, str) and not self._torrent_includes_all_local_subtitles(candidate_path, meta):
                    # Only a subtitle-free torrent can safely provide BASE.torrent.
                    # A partially subtitle-bearing torrent would produce an invalid
                    # BASE_SUBS.torrent and omit selected local subtitles.
                    if self._torrent_has_no_subtitles(candidate_path) and (
                        video_only_fallback is None or not prefer_small_pieces or self._is_preferred_piece_size_candidate(candidate_path, video_only_fallback[0], piece_limit)
                    ):
                        video_only_fallback = (candidate_path, client_name)
                    continue
                if _is_str_dict(result):
                    # Got a valid torrent but not ideal piece size
                    best_match = {**result, "client_name": client_name}
                    # If prefer_small_pieces is False, we don't care about piece size optimization
                    # so stop searching after finding the first valid torrent
                    if not prefer_small_pieces:
                        logger.info(f"[green]Found valid torrent in client '{client_name}', stopping search[/green]")
                        torrent_path = best_match.get("torrent_path")
                        meta.reuse_torrent_client = client_name
                        return torrent_path if isinstance(torrent_path, str) else None
                else:
                    # Got a path - this means we found a torrent with ideal piece size
                    logger.debug(f"[green]Found valid torrent with preferred piece size in client '{client_name}', stopping search[/green]")
                    meta.reuse_torrent_client = client_name
                    return result if isinstance(result, str) else None

        if prefer_small_pieces and best_match:
            logger.info(f"[yellow]Using best match torrent with hash: [bold yellow]{best_match['torrenthash']}[/bold yellow]")
            torrent_path = best_match.get("torrent_path")
            meta.reuse_torrent_client = cast(str | None, best_match.get("client_name"))
            return torrent_path if isinstance(torrent_path, str) else None

        if video_only_fallback:
            logger.info("[yellow]No matching torrent with all local subtitles found; using the video-only fallback.[/yellow]")
            meta.reuse_torrent_client = video_only_fallback[1]
            return video_only_fallback[0]

        logger.info("[bold yellow]No Valid .torrent found")
        return None

    async def _search_single_client_for_torrent(
        self,
        meta: Meta,
        client_name: str,
        prefer_small_pieces: bool,
        piece_limit: bool,
        best_match: dict[str, Any] | None,
        collect_all: bool = False,
        *,
        prefetched: tuple[QbitAccess, list[Any] | None] | BaseException | None = None,
    ) -> list[str] | dict[str, Any] | str | None:
        """Search a single client for an existing torrent by hash or via API search (qbit only)."""

        async with AsyncExitStack() as sessions:
            return await self._search_client_torrents(meta, client_name, prefer_small_pieces, piece_limit, best_match, collect_all, sessions, prefetched)

    async def _search_client_torrents(
        self,
        meta: Meta,
        client_name: str,
        prefer_small_pieces: bool,
        piece_limit: bool,
        best_match: dict[str, Any] | None,
        collect_all: bool,
        sessions: AsyncExitStack,
        prefetched: tuple[QbitAccess, list[Any] | None] | BaseException | None,
    ) -> list[str] | dict[str, Any] | str | None:
        client = self.config["TORRENT_CLIENTS"][client_name]
        torrent_client = client.get("torrent_client", "").lower()
        torrent_storage_dir = client.get("torrent_storage_dir")
        qbt_client: qbittorrentapi.Client | None = None
        proxy_url: str | None = None
        candidates: list[str] = []
        # Shared by the .torrent exports so a qui failure switches them all to the WebUI credentials.
        if isinstance(prefetched, tuple):
            qui_access = prefetched[0]
            qbt_client = qui_access.qbt_client
        else:
            qui_access = QbitAccess(client, str(client.get("qui_proxy_url") or "").rstrip("/"))

        # Exact-hash exports use httpx defaults, distinct from the configured search session.
        export_session: httpx.AsyncClient | None = None

        # Iterate through pre-specified hashes
        for hash_key in ["torrenthash", "ext_torrenthash"]:
            hash_value = meta.get(hash_key)
            if hash_value:
                hash_value_str = str(hash_value)
                # If no torrent_storage_dir defined, use saved torrent from qbit
                extracted_torrent_dir = Path(meta.base_dir) / "tmp" / meta.uuid / "torrents" / ".client"

                if torrent_storage_dir:
                    torrent_path = Path(torrent_storage_dir) / f"{hash_value_str}.torrent"
                else:
                    if torrent_client != "qbit":
                        return None

                    try:
                        torrent_file_content = None
                        if qui_access.proxy_url:
                            if export_session is None:
                                export_session = await sessions.enter_async_context(httpx.AsyncClient())
                            try:
                                result = await qui_request(export_session.post(f"{qui_access.proxy_url}/api/v2/torrents/export", data={"hash": hash_value_str}))
                            except Exception as e:
                                logger.error(f"[red]Error exporting torrent via proxy: {e}")
                                continue
                            if isinstance(result, str):
                                if not await self._fall_back_from_qui(qui_access, f"export torrent {hash_value_str}", result):
                                    continue
                            elif result.status_code == 200:
                                torrent_file_content = result.content
                            else:
                                logger.error(f"[red]Failed to export torrent via proxy: {result.status_code}")
                                continue
                        if not qui_access.proxy_url:
                            qbt_client = qbt_client or qui_access.qbt_client or await self.init_qbittorrent_client(client)
                            if qbt_client is None:
                                continue

                            qbt_client_local = qbt_client

                            try:
                                torrent_file_content = await self.retry_qbt_operation(
                                    lambda qbt_client_local=qbt_client_local, hash_value_str=hash_value_str: asyncio.to_thread(
                                        qbt_client_local.torrents_export, torrent_hash=hash_value_str
                                    ),
                                    f"Export torrent {hash_value_str}",
                                )
                            except TimeoutError, qbittorrentapi.APIError:
                                continue
                        if not torrent_file_content:
                            logger.info(f"[bold red]qBittorrent returned an empty response for hash {hash_value_str}")
                            continue  # Skip to the next hash

                        # Save the .torrent file
                        Path(extracted_torrent_dir).mkdir(parents=True, exist_ok=True)
                        torrent_path = Path(extracted_torrent_dir) / f"{hash_value_str}.torrent"

                        await asyncio.to_thread(Path(torrent_path).write_bytes, torrent_file_content)

                        logger.info(f"[green]Successfully saved .torrent file: {torrent_path}")

                    except qbittorrentapi.APIError as e:
                        logger.info(f"[bold red]Failed to fetch .torrent from qBittorrent for hash {hash_value_str}: {e}")
                        continue

                # Validate the .torrent file
                valid, resolved_path = await self.is_valid_torrent(meta, torrent_path, hash_value_str, torrent_client, client)

                if valid:
                    if not collect_all:
                        return resolved_path
                    if resolved_path not in candidates:
                        candidates.append(resolved_path)

        # Search the client if no pre-specified hash matches
        if torrent_client == "qbit" and client.get("enable_search"):
            found: list[str] | str | None = None
            qbt_session: httpx.AsyncClient | None = None
            try:
                if isinstance(prefetched, BaseException):
                    raise prefetched
                if prefetched is not None:
                    access, torrents = prefetched
                    qbt_client = access.qbt_client
                    proxy_url = access.proxy_url or None
                    qbt_session = access.session
                    if qbt_client is not None or proxy_url is not None:
                        found = await self.search_qbit_for_torrent(meta, client, qbt_client, qbt_session, proxy_url, collect_all=collect_all, prefetched=torrents)
                else:
                    proxy_url = client.get("qui_proxy_url")
                    if proxy_url:
                        ssl_context = self.create_ssl_context_for_client(client)
                        qbt_session = await sessions.enter_async_context(httpx.AsyncClient(timeout=10.0, verify=ssl_context))
                    else:
                        qbt_client = qbt_client or await self.init_qbittorrent_client(client)
                    found = await self.search_qbit_for_torrent(meta, client, qbt_client, qbt_session, proxy_url, collect_all=collect_all)
            except KeyboardInterrupt:
                logger.info("[bold red]Search cancelled by user")
            except TimeoutError:
                raise
            except Exception as e:
                logger.info(f"[bold red]Error searching qBittorrent: {e}")
            found_hashes = found if isinstance(found, list) else [found] if isinstance(found, str) else []
            for found_hash in found_hashes:
                extracted_torrent_dir = Path(meta.base_dir) / "tmp" / meta.uuid / "torrents" / ".client"

                if torrent_storage_dir:
                    found_torrent_path = Path(torrent_storage_dir) / f"{found_hash}.torrent"
                else:
                    found_torrent_path = Path(extracted_torrent_dir) / f"{found_hash}.torrent"

                    if not Path(found_torrent_path).exists():
                        logger.info(f"[yellow]Exporting .torrent file from qBittorrent for hash: {found_hash}[/yellow]")

                        torrent_file_content: bytes | None = None

                        try:
                            if qui_access.proxy_url:
                                if export_session is None:
                                    export_session = await sessions.enter_async_context(httpx.AsyncClient())
                                try:
                                    result = await qui_request(export_session.post(f"{qui_access.proxy_url}/api/v2/torrents/export", data={"hash": found_hash}))
                                    if isinstance(result, str):
                                        if not await self._fall_back_from_qui(qui_access, f"export torrent {found_hash}", result):
                                            found_hash = None
                                    elif result.status_code == 200:
                                        torrent_file_content = result.content
                                    else:
                                        logger.error(f"[red]Failed to export torrent via proxy: {result.status_code}")
                                        found_hash = None
                                except Exception as e:
                                    logger.error(f"[red]Error exporting torrent via proxy: {e}")
                                    found_hash = None
                            if found_hash and not qui_access.proxy_url:
                                # Reuse or create qbt_client if needed
                                if qbt_client is None:
                                    qbt_client = qui_access.qbt_client or await self.init_qbittorrent_client(client)
                                    if qbt_client is None:
                                        logger.info("[bold red]Failed to connect to qBittorrent for export.")
                                        found_hash = None

                                if found_hash and qbt_client is not None:  # Only proceed if we still have a hash
                                    active_qbt = qbt_client
                                    try:
                                        torrent_file_content = await self.retry_qbt_operation(
                                            lambda qbt_client=active_qbt, found_hash=found_hash: asyncio.to_thread(
                                                qbt_client.torrents_export,
                                                torrent_hash=found_hash,  # pyright: ignore[reportUnknownMemberType]
                                            ),
                                            f"Export torrent {found_hash}",
                                        )
                                    except (TimeoutError, qbittorrentapi.APIError) as e:
                                        logger.error(f"[red]Error exporting torrent: {e}")

                            if found_hash:  # Only proceed if export succeeded
                                if not torrent_file_content:
                                    found_hash = None
                                else:
                                    Path(extracted_torrent_dir).mkdir(parents=True, exist_ok=True)
                                    await asyncio.to_thread(Path(found_torrent_path).write_bytes, torrent_file_content)
                                    logger.info(f"[green]Successfully saved .torrent file: {found_torrent_path}")
                        except Exception as e:
                            logger.error(f"[bold red]Unexpected error fetching .torrent from qBittorrent: {e}")
                            logger.info("[cyan]DEBUG: Skipping found_hash due to unexpected error[/cyan]")
                            found_hash = None
                    else:
                        logger.debug(f"[cyan]DEBUG: .torrent file already exists at {found_torrent_path}[/cyan]")

                # Only validate if we still have a hash (export succeeded or file already existed)
                resolved_path = ""
                if found_hash:
                    valid, resolved_path = await self.is_valid_torrent(meta, found_torrent_path, found_hash, torrent_client, client)
                else:
                    valid = False
                    logger.info("[cyan]DEBUG: Skipping validation because found_hash is None[/cyan]")

                if valid:
                    if collect_all:
                        if resolved_path not in candidates:
                            candidates.append(resolved_path)
                        continue
                    torrent = Torrent.read(resolved_path)
                    piece_size = torrent.piece_size
                    piece_in_mib = piece_size / 1024 / 1024

                    if not prefer_small_pieces:
                        logger.debug(f"[green]Found a valid torrent from client search with piece size {piece_in_mib} MiB: [bold yellow]{found_hash}")
                        return resolved_path

                    # Track best match for small pieces
                    if piece_size < 16777216 and piece_limit:  # 16 MiB
                        logger.info(f"[green]Found a valid torrent with piece size under 16 MiB from client search: [bold yellow]{found_hash}")
                        return resolved_path

                    if best_match is None or piece_size < best_match["piece_size"]:
                        best_match = {"torrenthash": found_hash, "torrent_path": resolved_path, "piece_size": piece_size}
                        logger.info(f"[yellow]Storing valid torrent from client search as best match: [bold yellow]{found_hash}")

        if collect_all:
            return candidates
        return best_match

    async def is_valid_torrent(self, meta: Meta, torrent_path: str | Path, torrenthash: str, torrent_client: str, client: dict[str, Any]) -> tuple[bool, str]:
        """Validate a candidate torrent against files, layout, and piece limits."""
        _ = client
        torrent_path = str(torrent_path)
        valid = False
        filelist = cast(list[str], meta.filelist)
        meta_path = meta.path
        if meta_path is None:
            return False, torrent_path

        # Normalize the torrent hash based on the client
        if torrent_client in ("qbit", "deluge"):
            torrenthash = torrenthash.lower().strip()
            torrent_path = torrent_path.replace(torrenthash.upper(), torrenthash)
        elif torrent_client == "rtorrent":
            torrenthash = torrenthash.upper().strip()
            torrent_path = torrent_path.replace(torrenthash.upper(), torrenthash)

        if meta.debug:
            logger.debug(f"Torrent path after normalization: {torrent_path}")

        # Check if torrent file exists
        if not Path(torrent_path).exists():
            logger.info(f"[bold yellow]{torrent_path} was not found")
            return False, torrent_path
        try:
            torrent = Torrent.read(torrent_path)
        except Exception as e:
            logger.info(f"[bold red]Error reading torrent file: {e}")
            return False, torrent_path

        # Matches TorrentCreator.create_torrent: outside MOVIE/TV, a folder release is created from the
        # whole folder (artwork, logs, cues, NFOs), always keeping its root. Music keeps even one-track folders.
        is_whole_folder = bool(meta.isdir and not meta.is_disc and meta.category not in ("MOVIE", "TV") and (meta.category == "MUSIC" or len(filelist) > 1 or meta.keep_folder))
        keep_root = bool(meta.is_disc or is_whole_folder or (meta.keep_folder and meta.isdir))
        root = Path(meta_path) if meta.isdir or meta.is_disc else Path(meta_path).parent
        torrent_name = torrent.metainfo["info"]["name"]
        if meta.is_disc or is_whole_folder:
            exclude_globs = DISC_EXCLUDE_GLOBS if meta.is_disc else ()
            try:
                folder_files = await asyncio.to_thread(lambda: [str(path) for path in Torrent(path=root, exclude_globs=exclude_globs).filepaths])
            except Exception as e:
                # A missing, empty or unreadable folder cannot match the candidate torrent.
                logger.info(f"[bold red]Error reading release folder {root}: {e}")
                return False, torrent_path
            candidates = [folder_files, [file for file in folder_files if Path(file).suffix.casefold() not in SUBTITLE_EXTENSIONS]] if meta.is_disc else [folder_files]
        else:
            candidates = [filelist]
            if meta.subtitle_files:
                candidates.append(filelist + meta.subtitle_files)

        for cand in candidates:
            if not cand or len(torrent.files) != len(cand):
                continue
            if len(cand) == 1 and not keep_root:
                valid = str(torrent.files[0]) == Path(cand[0]).name
            elif "files" in torrent.metainfo["info"]:
                try:
                    torrent_layout = sorted(Path(file).relative_to(torrent_name).as_posix() for file in torrent.files)
                    candidate_layout = sorted(Path(file).relative_to(root).as_posix() for file in cand)
                except ValueError:
                    continue
                valid = torrent_layout == candidate_layout and (not keep_root or root.name == torrent_name)
            if valid:
                break

        # Additional checks if the torrent is valid so far
        if valid:
            try:
                piece_size = torrent.piece_size
                piece_in_mib = piece_size / 1024 / 1024
                torrent_file_size = Path(torrent_path).stat().st_size
                torrent_file_size_kib = round(torrent_file_size / 1024, 2)
                logger.debug(f"Checking piece size, count and size: pieces={torrent.pieces}, piece_size={piece_in_mib} MiB, .torrent size={torrent_file_size_kib} KiB")

                # Centralized piece-count, piece-size and metainfo-size validation.
                stats = TorrentStats(piece_size, torrent.pieces, torrent.size, torrent_file_size)
                if "HDBITS" in meta.trackers:
                    valid = HDBITS_POLICY.accepts(stats)
                    if not valid:
                        logger.debug("[bold red]Torrent does not meet HDBits piece limits or file requirements")
                    trackers = meta.trackers.split(",") if isinstance(meta.trackers, str) else meta.trackers
                    if not valid or all(tracker == "HDBITS" for tracker in trackers):
                        return valid, torrent_path
                if not generic_reuse_allowed(stats, meta):
                    logger.debug("[bold red]Torrent does not meet the generic reuse policy")
                    valid = False
                else:
                    logger.debug(f"[bold green]REUSING .torrent with infohash: [bold yellow]{torrenthash}")
            except Exception as e:
                logger.info(f"[bold red]Error checking reuse torrent: {e}")
                valid = False

            if meta.debug:
                logger.debug(f"Final validity after piece checks: valid={valid}")
        else:
            if meta.debug:
                logger.debug("[bold yellow]Unwanted Files/Folders Identified")

        return valid, torrent_path

    @staticmethod
    def _torrent_includes_all_local_subtitles(torrent_path: str, meta: Meta) -> bool:
        """Whether a validated torrent includes every subtitle selected locally."""
        if not meta.subtitle_files:
            return True
        try:
            torrent = Torrent.read(torrent_path)
        except Exception:
            return False

        torrent_names = {Path(str(path)).name.casefold() for path in torrent.files}
        subtitle_names = {Path(str(path)).name.casefold() for path in meta.subtitle_files}
        return subtitle_names.issubset(torrent_names)

    @staticmethod
    def _torrent_has_no_subtitles(torrent_path: str) -> bool:
        """Whether a torrent contains no external subtitle files."""
        try:
            torrent = Torrent.read(torrent_path)
        except Exception:
            return False
        return not any(Path(str(path)).suffix.casefold() in SUBTITLE_EXTENSIONS for path in torrent.files)

    @staticmethod
    def _is_preferred_piece_size_candidate(candidate_path: str, current_path: str, piece_limit: bool) -> bool:
        """Whether a candidate outranks the current fallback by configured piece preference."""
        try:
            candidate_piece_size = Torrent.read(candidate_path).piece_size
            current_piece_size = Torrent.read(current_path).piece_size
        except Exception:
            return False

        if piece_limit:
            limit = 16 * 1024 * 1024
            candidate_within_limit = candidate_piece_size <= limit
            current_within_limit = current_piece_size <= limit
            return candidate_within_limit and (not current_within_limit or candidate_piece_size < current_piece_size)
        return False

    async def remote_path_map(self, meta: Meta, torrent_client_name: str | dict[str, Any] | None = None) -> tuple[str, str]:
        """Return the local and remote roots matching the torrent metadata path."""
        if isinstance(torrent_client_name, dict):
            client_config: dict[str, Any] = torrent_client_name
        elif isinstance(torrent_client_name, str) and torrent_client_name:
            try:
                client_config = cast(dict[str, Any], self.config["TORRENT_CLIENTS"][torrent_client_name])
            except KeyError as exc:
                raise KeyError(f"Torrent client '{torrent_client_name}' not found in TORRENT_CLIENTS") from exc
        else:
            raise ValueError("torrent_client_name must be a client name or client config dict")

        local_paths = coerce_str_list(client_config.get("local_path", ["/LocalPath"]))
        remote_paths = coerce_str_list(client_config.get("remote_path", ["/RemotePath"]))
        if not local_paths:
            local_paths = ["/LocalPath"]
        if not remote_paths:
            remote_paths = ["/RemotePath"]

        list_local_path = local_paths[0]
        list_remote_path = remote_paths[0]
        meta_path = str(meta.path)

        for i, local_path_value in enumerate(local_paths):
            if is_path_under(meta_path, local_path_value):
                list_local_path = local_path_value
                list_remote_path = remote_paths[i] if i < len(remote_paths) else remote_paths[0]
                break

        local_path = os.path.normpath(list_local_path)
        remote_path = os.path.normpath(list_remote_path)
        if local_path.endswith(os.sep):
            remote_path = remote_path + os.sep

        return local_path, remote_path

    async def get_ptp_from_hash(self, meta: Meta, pathed: bool = False, client_name: str | None = None) -> Meta:
        """Fetch PTP metadata through the configured torrent client when available."""
        default_config = self.config.get("DEFAULT")
        clients_config = self.config.get("TORRENT_CLIENTS")
        default_torrent_client = client_name or (str(default_config.get("default_torrent_client", "")) if _is_str_dict(default_config) else "")
        if not default_torrent_client:
            logger.debug("[yellow]Skipping torrent metadata lookup: no default torrent client configured.[/yellow]")
            return meta

        client = clients_config.get(default_torrent_client) if _is_str_dict(clients_config) else None
        if not _is_str_dict(client):
            logger.debug(f"[yellow]Skipping torrent metadata lookup: client '{default_torrent_client}' is not configured.[/yellow]")
            return meta

        torrent_client = client.get("torrent_client")
        if torrent_client == "rtorrent":
            await self.get_ptp_from_hash_rtorrent(meta, pathed, client)
            return meta
        if torrent_client == "qbit":
            return await self.get_ptp_from_hash_qbit(meta, client, pathed)
        return meta
