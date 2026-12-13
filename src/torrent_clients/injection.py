"""Resolve, pin and check an opt-in route before submitting any torrent."""

import asyncio
import hashlib
import json
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from torf import Torrent

from src.config_sync import _parse_config
from src.console import logger
from src.meta import Meta
from src.release_locks import release_routing_lock
from src.torrent_clients.existing_content import existing_content_mode
from src.torrent_clients.payload import Payload, owners, verify_add
from src.torrent_clients.qbittorrent import QbittorrentClientMixin, qbit_labels
from src.torrent_clients.qui import Qui, RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import OutsideMapping, Source, check_destination, mapped, media_type, options, route, validate_settings


def policy_id(config: dict[str, Any], meta: Meta) -> str:
    settings = config.get("TORRENT_ROUTING", {})
    clients = config.get("TORRENT_CLIENTS", {})
    # Instance display names are intentionally absent. Never persist connection data.
    policy: list[Any] = [str(meta.path), meta.category, meta.anime, meta.is_sports, settings, {name: clients.get(name) for name in settings.get("instances", {})}]
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def snapshot(meta: Meta) -> Path:
    return Path(meta.base_dir) / "tmp" / meta.uuid / "torrent-routing.json"


def save_snapshot(meta: Meta, state: dict[str, Any]) -> None:
    path = snapshot(meta)
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(state, indent=2), encoding="utf-8")
    draft.replace(path)


def prepare_routing(config: dict[str, Any], meta: Meta) -> None:
    """Pin the prepared queue item's policy before tracker uploads or retries."""
    if not config.get("TORRENT_ROUTING", {}).get("enabled") or meta.requested_clients() or meta.client == "none" or meta.no_seed:
        return
    if not snapshot(meta).exists():
        save_snapshot(meta, {"policy": policy_id(config, meta), "routes": {}})


def check_policy(config: dict[str, Any], meta: Meta, tracker: str) -> None:
    path = Path(meta.base_dir) / "data" / "config.py"
    if path.is_file():
        current = _parse_config(path.read_text(encoding="utf-8"), str(path)).value

        def exclusions(cfg: dict[str, Any]) -> Any:
            return cfg.get("TRACKERS", {}).get(tracker, {}).get("client_to_skip")

        if policy_id(config, meta) != policy_id(current, meta) or exclusions(config) != exclusions(current):
            raise RouteHold("Routing settings changed during this job. Review before retrying.")


async def connections(stack: AsyncExitStack, clients: QbittorrentClientMixin, requested: str | None) -> dict[str, Target]:
    config = clients.config
    settings = config["TORRENT_ROUTING"]
    names = [requested] if requested else [name for name, card in settings["instances"].items() if card["types"]]
    targets: dict[str, Target] = {}
    if (not requested and settings.get("url")) or any(name.startswith("qui:") for name in names):
        qui = Qui(settings)
        stack.push_async_callback(qui.http.aclose)
        _, discovered = await qui.discover()
        for name, item in discovered.items():
            if item["online"] and (not requested or name == requested):
                targets[name] = Target(name, clients, native=qui)
    for name in names:
        if name.startswith("qui:"):
            if name not in targets:
                raise RouteHold(f"{name} is offline, removed or no longer authorized.")
            continue
        client = config.get("TORRENT_CLIENTS", {}).get(name)
        if not client or client.get("torrent_client") != "qbit":
            raise RouteHold("A configured destination is missing or is not qBittorrent.")
        access = await clients._open_qbit_access(client)
        if not access:
            raise RouteHold("Could not connect to a configured qBittorrent client.")
        if access.session:
            stack.push_async_callback(access.session.aclose)
            # A failed proxy read cannot authorize a different endpoint.
            access.fallback_tried = True
        targets[name] = Target(name, clients, access=access)
    return targets


async def inject(clients: QbittorrentClientMixin, meta: Meta, tracker: str, cross: bool, torrent: Torrent, requested: str | None) -> bool:
    config = clients.config
    settings = config["TORRENT_ROUTING"]
    validate_settings(settings)
    async with release_routing_lock(meta), AsyncExitStack() as stack:
        state = None
        if not requested:
            prepare_routing(config, meta)
            state = json.loads(snapshot(meta).read_text(encoding="utf-8"))
            if state["policy"] != policy_id(config, meta):
                raise RouteHold("Saved routing policy is stale. Review and explicitly select a client.")
        await asyncio.to_thread(check_policy, config, meta, tracker)
        payload = await asyncio.to_thread(Payload.inspect, meta, torrent)
        targets = await connections(stack, clients, requested)
        category = "SPORTS" if meta.is_sports else meta.category
        media = media_type(config, category, meta.anime)
        inventory: dict[str, list[dict[str, Any]]] = {}
        sources: list[Source] = []
        limit = asyncio.Semaphore(4)

        async def inspect(target: Target) -> None:
            async with limit:
                rows = await target.inventory()
                inventory[target.name] = rows
                # An existing source may be mapped under another media type.
                card = settings["instances"].get(target.name, {})
                checked: set[str] = set()
                for kind in dict.fromkeys([media, *card.get("types", {})]):
                    client = options(config, target.name, kind)
                    try:
                        anchor = mapped(payload.files[0][0], client)
                    except OutsideMapping:
                        continue
                    if anchor in checked:
                        continue
                    checked.add(anchor)
                    matches = await owners(target, rows, payload, client, torrent)
                    if matches and kind != media:
                        raise RouteHold("A different storage mapping owns this payload. Review the client paths.")
                    sources.extend(matches)

        results = await asyncio.gather(*(inspect(target) for target in targets.values()), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        if requested:
            name = requested
            check_destination(config, name, media, tracker, cross)
        else:
            name, media = route(config, category, meta.anime, str(meta.path), tracker, cross, sources)
        target = targets[name]
        client = options(config, name, media)
        if not sources and existing_content_mode(client) == "require":
            raise RouteHold("Client requires a complete existing copy.")
        tracker_options = config.get("TRACKERS", {}).get(tracker, {})
        existing = any(row["hash"].lower() == torrent.infohash for row in inventory[name])
        category, tags = qbit_labels(client, meta, tracker, cross)
        dest = None
        renamed = not payload.multi and payload.files[0][0].name != torrent.name
        if (not sources or renamed) and client.get("linking") in ("hardlink", "symlink"):
            dest = payload.link_directory(client, tracker, tracker_options.get("link_dir_name", ""))
            save, layout = mapped(dest, client), "Original"
        else:
            save, layout = payload.placement(client)
        if cross and not existing and not any(source.same_pieces for source in sources):
            await asyncio.to_thread(payload.verify_cross, torrent)
        await asyncio.to_thread(check_policy, config, meta, tracker)
        pending = False
        key = f"{tracker}/{'cross' if cross else 'normal'}"
        if state is not None:
            decision = {"client": name, "media": media, "path": save, "layout": layout, "hash": torrent.infohash}
            if state["routes"].setdefault(key, decision) != decision:
                raise RouteHold("Saved destination or payload changed. Select a client explicitly.")
            pending = key in state.setdefault("pending", [])
            save_snapshot(meta, state)
        if not existing:
            if dest:
                await payload.links(dest, client["linking"] == "hardlink")
            # An earlier submission may have landed during a long local cross check.
            if cross and await target.inventory(torrent.infohash):
                raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
            await target.add(torrent, save, layout, category, tags)
            if state is not None and not pending:
                state["pending"].append(key)
                save_snapshot(meta, state)
        await verify_add(target, torrent, save, layout, cross, existing=existing and not pending)
        if state is not None and key in state["pending"]:
            state["pending"].remove(key)
            save_snapshot(meta, state)
        logger.info(f"[green]{tracker}: {media} payload verified on {name}.")
        return not existing or pending
