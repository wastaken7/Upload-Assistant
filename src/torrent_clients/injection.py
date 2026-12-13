"""Resolve, pin and check an opt-in route before submitting any torrent."""

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from torf import Torrent

from src.config_sync import ConfigSyncError, _parse_config, config_write_lock
from src.console import logger
from src.meta import Meta
from src.release_locks import release_routing_lock
from src.torrent_clients.existing_content import existing_content_mode, match_content_layout, torrent_file_entries
from src.torrent_clients.path_utils import clean
from src.torrent_clients.payload import Payload, complete, equivalent, existing_placement, owners, verify_add
from src.torrent_clients.qbittorrent import QbittorrentClientMixin, qbit_labels
from src.torrent_clients.qui import AmbiguousAdd, Qui, RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import OPTIONS, OutsideMapping, Source, check_destination, mapped, media_type, options, route, validate_settings

_loaded: dict[Path, bytes | None] = {}


def fingerprint(path: Path) -> bytes | None:
    return hashlib.sha256(path.read_bytes()).digest() if path.is_file() else None


def remember_config(path: Path) -> None:
    # The CLI imports Python once. Do not re-execute configuration on a retry.
    _loaded[path] = fingerprint(path)


def endpoint_id(config: dict[str, Any], name: str) -> str:
    # Proxy keys select an instance, unlike rotatable native API credentials.
    if name.startswith("qui:"):
        address = config.get("TORRENT_ROUTING", {}).get("url", "").strip().rstrip("/")
    else:
        client = config.get("TORRENT_CLIENTS", {}).get(name, {})
        address = str(client.get("qui_proxy_url") or "").strip().rstrip("/") or str((client.get("qbit_url"), client.get("qbit_port")))
    return hashlib.sha256(address.encode()).hexdigest()


def policy_id(config: dict[str, Any], meta: Meta) -> str:
    settings = config.get("TORRENT_ROUTING", {})
    category = "SPORTS" if meta.is_sports else meta.category.upper()
    kinds = {category, "ANIME"} if meta.anime else {category}
    policy: list[Any] = [str(meta.path), category, meta.anime, settings.get("enabled")]
    for name, card in sorted(settings.get("instances", {}).items()):
        for kind in sorted(kinds.intersection(card["types"])):
            client = options(config, name, kind)
            address = endpoint_id(config, name)
            policy.append([name, kind, address, {k: client[k] for k in OPTIONS if k in client}, card["types"][kind]])
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def snapshot(meta: Meta) -> Path:
    return Path(meta.base_dir) / "tmp" / meta.uuid / "torrent-routing.json"


def update_snapshot(meta: Meta, policy: str | None, change: Callable[[dict[str, Any]], None] | None = None, *, original: dict[str, Any] | None = None) -> dict[str, Any]:
    """Short cross-process transaction. Never wait on the network under this lock."""
    path = snapshot(meta)
    with config_write_lock(path):
        exists = path.exists()
        state: dict[str, Any] = json.loads(path.read_bytes()) if exists else {"routes": {}}
        if policy and state.get("policy", policy) != policy:
            # Upgrade reviewed snapshots only on an exact match with the original policy.
            settings = (original or {}).get("TORRENT_ROUTING", {})
            clients = (original or {}).get("TORRENT_CLIENTS", {})
            legacy: list[Any] = [str(meta.path), meta.category, meta.anime, meta.is_sports, settings, {n: clients.get(n) for n in settings.get("instances", {})}]
            if not original or state["policy"] != hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest():
                raise RouteHold("Saved routing policy is stale. Review and explicitly select a client.")
            for saved in state["routes"].values():
                saved.setdefault("endpoint", endpoint_id(original, saved["client"]))
            state.pop("policy")
        if not change and exists and "policy" in state:
            return state
        if policy:
            state["policy"] = policy
        if change:
            change(state)
        draft = path.with_suffix(f".{uuid4().hex}.tmp")
        draft.write_text(json.dumps(state, indent=2), encoding="utf-8")
        draft.replace(path)
        return state


def prepare_routing(config: dict[str, Any], meta: Meta) -> None:
    if not config.get("TORRENT_ROUTING", {}).get("enabled") or meta.client_disabled() or meta.no_seed:
        return
    path = Path(meta.base_dir) / "data" / "config.py"
    if path not in _loaded:
        remember_config(path)
    if not meta.requested_clients() and not snapshot(meta).exists():
        update_snapshot(meta, policy_id(config, meta))


def check_policy(config: dict[str, Any], meta: Meta, tracker: str, requested: str | None = None) -> None:
    path = Path(meta.base_dir) / "data" / "config.py"
    if path not in _loaded:
        remember_config(path)
    if fingerprint(path) == _loaded[path]:
        return
    try:
        current = _parse_config(path.read_text(encoding="utf-8"), str(path)).value

        def exclusions(cfg: dict[str, Any]) -> Any:
            return cfg.get("TRACKERS", {}).get(tracker, {}).get("client_to_skip")

        if requested and endpoint_id(config, requested) != endpoint_id(current, requested):
            raise RouteHold("The requested client changed during this job.")
        if policy_id(config, meta) == policy_id(current, meta) and exclusions(config) == exclusions(current):
            return
    except OSError, ConfigSyncError, ValueError, TypeError, KeyError, AttributeError:
        pass
    raise RouteHold("Routing settings changed during this job. Review before retrying.")


def candidates(config: dict[str, Any], meta: Meta, payload: Payload, requested: str | None) -> list[str]:
    if requested:
        return [requested]
    kinds = {"SPORTS" if meta.is_sports else meta.category.upper()}
    if meta.anime:
        kinds.add("ANIME")
    names: list[str] = []
    for name, card in config["TORRENT_ROUTING"]["instances"].items():
        # A different media type can still own these files. Exclude it only
        # when every one of its configured mappings is on disjoint storage.
        if kinds.intersection(card["types"]):
            names.append(name)
            continue
        for kind in card["types"]:
            try:
                mapped(payload.files[0][0], options(config, name, kind))
            except OutsideMapping:
                continue
            names.append(name)
            break
    return names


async def connections(stack: AsyncExitStack, clients: QbittorrentClientMixin, names: list[str]) -> dict[str, Target]:
    config = clients.config
    settings = config["TORRENT_ROUTING"]
    targets: dict[str, Target] = {}
    if any(name.startswith("qui:") for name in names):
        qui = await asyncio.to_thread(Qui, settings)
        stack.push_async_callback(qui.http.aclose)
        _, discovered = await qui.discover(cached=True, required=set(names))
        for name, item in discovered.items():
            if item["online"] and name in names:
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


# A short-lived hint only. It can never authorize a skip without re-reading
# the complete source hash and file layout at this exact destination.
_verified: dict[bytes, tuple[float, str]] = {}


def proof_key(meta: Meta, target: Target, payload: Payload, torrent: Torrent, save: str, layout: str) -> bytes:
    digest = hashlib.sha256(torrent.metainfo["info"]["pieces"])
    digest.update(str((snapshot(meta), target.name, endpoint_id(target.clients.config, target.name), save, layout, torrent.piece_size)).encode())
    for local, name, size in payload.files:
        st = local.stat()
        digest.update(str((local, name, size, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode())
    return digest.digest()


async def inspect_targets(
    targets: dict[str, Target], config: dict[str, Any], payload: Payload, torrent: Torrent, media: str, requested: str | None
) -> tuple[dict[str, list[dict[str, Any]]], list[Source]]:
    inventory: dict[str, list[dict[str, Any]]] = {}
    sources: list[Source] = []
    limit = asyncio.Semaphore(4)

    async def inspect(target: Target) -> None:
        async with limit:
            card = config["TORRENT_ROUTING"]["instances"].get(target.name, {})
            mappings: dict[str, dict[str, Any]] = {}
            need_sources = len(targets) > 1
            for kind in [media] if requested else dict.fromkeys([media, *card.get("types", {})]):
                client = options(config, target.name, kind)
                if existing_content_mode(client) or client.get("source_tag") or client.get("source_category"):
                    need_sources = True
                try:
                    anchor = mapped(payload.files[0][0], client)
                except OutsideMapping:
                    continue
                mappings.setdefault(anchor, client)
            # One possible owner, one mapping and no source-dependent rule:
            # a fresh duplicate lookup answers everything needed for this add.
            full = need_sources or len(mappings) > 1
            rows = inventory[target.name] = await target.inventory("" if full else torrent.infohash)
            if full:
                for client in mappings.values():
                    sources.extend(await owners(target, rows, payload, client))

    results = await asyncio.gather(*(inspect(t) for t in targets.values()), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return inventory, sources


async def inject(
    clients: QbittorrentClientMixin, meta: Meta, tracker: str, cross: bool, torrent: Torrent, requested: str | None, *, resolved: Callable[[str], None] | None = None
) -> bool:
    config = clients.config
    settings = config["TORRENT_ROUTING"]
    validate_settings(settings)
    policy = None if requested else policy_id(config, meta)
    await asyncio.to_thread(check_policy, config, meta, tracker, requested)
    payload = await asyncio.to_thread(Payload.inspect, meta, torrent, cross=cross)
    async with AsyncExitStack() as stack:
        # Same release/hash cannot be submitted concurrently, even by another
        # process. Other trackers can keep working while qBit verifies the bytes.
        try:
            stack.enter_context(config_write_lock(snapshot(meta).with_name(torrent.infohash), timeout=0))
        except ConfigSyncError:
            raise RouteHold("This torrent is already being verified. Retry later.") from None
        state = await asyncio.to_thread(update_snapshot, meta, policy, original=config)
        targets = await connections(stack, clients, candidates(config, meta, payload, requested))
        category = "SPORTS" if meta.is_sports else meta.category
        media = media_type(config, category, meta.anime)
        if requested and media not in settings["instances"].get(requested, {}).get("types", {}):
            media = category.upper()
        inventory, sources = await inspect_targets(targets, config, payload, torrent, media, requested)
        if requested:
            name = requested
            check_destination(config, name, media, tracker, cross)
        else:
            name, media = route(config, category, meta.anime, str(meta.path), tracker, cross, sources)
        if resolved:
            resolved(name)
        target = targets[name]
        client = options(config, name, media)
        if sources and any(source.anchor != clean(mapped(payload.files[0][0], client)) for source in sources):
            raise RouteHold("A different storage mapping owns this payload. Review the client paths.")
        rows = inventory[name]
        existing = next((r for r in rows if r["hash"].lower() == torrent.infohash), None)
        mode = existing_content_mode(client)
        placement = await existing_placement(target, rows, torrent) if mode else None
        dest = None
        if placement:
            save, layout = placement
        elif mode == "require":
            raise RouteHold("Client requires a complete existing copy.")
        elif client.get("linking") in ("hardlink", "symlink"):
            folder = config.get("TRACKERS", {}).get(tracker, {}).get("link_dir_name")
            dest = await asyncio.to_thread(payload.link_directory, client, tracker, folder or "")
            layout = "NoSubfolder" if payload.multi and client.get("content_layout") == "NoSubfolder" else "Original"
            save = mapped(dest / str(torrent.name) if layout == "NoSubfolder" else dest, client)
        else:
            save, layout = payload.placement(client)
        key = f"{tracker}/{'cross' if cross else 'normal'}"
        if requested:
            key += f"/{name}"
        decision = {"client": name, "endpoint": endpoint_id(config, name), "media": media, "path": save, "layout": layout, "hash": torrent.infohash}
        previous = state["routes"].get(key)
        if previous and previous != decision:
            raise RouteHold("Saved destination or payload changed. Select a client explicitly.")
        pending = state.get("intents", {}).get(key)
        # The reviewed branch recorded pending only after an acknowledged add.
        if previous and key in state.get("pending", []):
            pending = {"accepted": True}

        def finish(data: dict[str, Any]) -> None:
            data.get("intents", {}).pop(key, None)
            if key in data.get("pending", []):
                data["pending"].remove(key)

        proof = await asyncio.to_thread(proof_key, meta, target, payload, torrent, save, layout)
        verified = False
        if existing is None:
            if pending and (pending.get("accepted") or time.time() - pending["at"] < 120):
                raise RouteHold("A previous add remains unconfirmed. Check the client before retrying.")
            last, source_hash = _verified.get(proof, (0, ""))
            if source_hash and time.monotonic() - last < 60 and not dest and not placement:
                source_rows = await target.inventory(source_hash)
                if source_rows and complete(source_rows[0]):
                    source_files = await target.files(source_hash)
                    verified = (
                        not source_rows[0].get("auto_tmm")
                        and clean(source_rows[0]["save_path"]) == clean(save)
                        and match_content_layout(torrent_file_entries(torrent), payload.multi, source_files) == ("", layout)
                        and len(source_files) == len(payload.files)
                    )
            if cross and not verified:
                same = False
                if sources and target.native and not placement:
                    h = sources[0].infohash
                    same = await asyncio.to_thread(equivalent, await target.native.export(target.root, h), h, torrent)
                if not same:
                    await asyncio.to_thread(payload.verify_cross, torrent)
                if await target.inventory(torrent.infohash):
                    raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
            if dest:
                async with release_routing_lock(meta):
                    await payload.links(dest, client["linking"] == "hardlink")
            await asyncio.to_thread(check_policy, config, meta, tracker, requested)

            def begin(data: dict[str, Any]) -> None:
                if data["routes"].setdefault(key, decision) != decision:
                    raise RouteHold("Saved destination changed during this job.")
                data.setdefault("intents", {})[key] = {"at": int(time.time())}

            state = await asyncio.to_thread(update_snapshot, meta, policy, begin)
            label, tags = qbit_labels(client, meta, tracker, cross)
            try:
                await target.add(torrent, save, layout, label, tags, verified=verified)
            except AmbiguousAdd, httpx.HTTPError, TimeoutError:
                found = await target.inventory(torrent.infohash)
                if not found:
                    raise RouteHold("Add unconfirmed. Retry after checking the client.") from None
                existing = found[0]
                pending = state["intents"][key]
            except RouteHold:
                await asyncio.to_thread(update_snapshot, meta, policy, finish)
                raise
            else:
                await asyncio.to_thread(update_snapshot, meta, policy, lambda data: data["intents"][key].update(accepted=True))
        if (
            existing
            and pending
            and "at" in pending
            and ("added_on" in existing or not pending.get("accepted"))
            and not pending["at"] <= existing.get("added_on", 0) <= pending["at"] + 120
        ):
            raise RouteHold("Could not attribute this stopped torrent to the interrupted add.")
        ours = existing is None or bool(pending)
        await verify_add(target, torrent, save, layout, cross, existing=not ours)
        if ours:
            if not cross and tracker in (client.get("super_seed_trackers") or []):
                await target.action(torrent.infohash, super_seed=True)
            await asyncio.to_thread(update_snapshot, meta, policy, finish)
        if not dest and not placement and ours and not verified:
            if len(_verified) >= 64:
                _verified.pop(next(iter(_verified)))
            _verified[proof] = (time.monotonic(), torrent.infohash)
        logger.info(f"[green]{tracker}: {media} payload verified on {name}.")
        return ours
