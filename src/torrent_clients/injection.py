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
from src.torrent_clients.existing_content import existing_content_mode
from src.torrent_clients.path_utils import clean
from src.torrent_clients.payload import Payload, complete, equivalent, existing_placement, manual_placement, matches_manifest, owners, verify_add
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


def update_snapshot(meta: Meta, policy: str | None, change: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Short cross-process transaction. Never wait on the network under this lock."""
    path = snapshot(meta)
    with config_write_lock(path):
        exists = path.exists()
        state: dict[str, Any] = json.loads(path.read_bytes()) if exists else {"routes": {}}
        if policy and state.get("policy", policy) != policy:
            raise RouteHold("Saved routing policy is stale. Review and explicitly select a client.")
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
    settings = config.get("TORRENT_ROUTING")
    if not isinstance(settings, dict) or not settings.get("enabled") or meta.client_disabled() or meta.no_seed:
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
_verified: dict[bytes, tuple[float, bytes, str]] = {}


def remember_proof(proof: tuple[bytes, bytes], source: str) -> None:
    key, stats = proof
    if key not in _verified and len(_verified) >= 64:
        _verified.pop(next(iter(_verified)))
    _verified[key] = (time.monotonic(), stats, source)


def file_fingerprint(payload: Payload) -> bytes:
    stats = hashlib.sha256()
    for local, _, _ in payload.files:
        st = local.stat()
        stats.update(str((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode())
    return stats.digest()


def proof_key(meta: Meta, target: Target, payload: Payload, torrent: Torrent, save: str, layout: str) -> tuple[bytes, bytes]:
    digest = hashlib.sha256(torrent.metainfo["info"]["pieces"])
    digest.update(str((snapshot(meta), target.name, endpoint_id(target.clients.config, target.name), save, layout, torrent.piece_size)).encode())
    for local, name, size in payload.files:
        digest.update(str((local, name, size)).encode())
    return digest.digest(), file_fingerprint(payload)


async def verified_source(target: Target, torrent: Torrent, save: str, layout: str, proof: tuple[bytes, bytes], anchor: str, rows: list[dict[str, Any]]) -> str:
    key, stats = proof
    last, previous, source = _verified.get(key, (0, b"", ""))
    if source and previous != stats:
        # An unchanged export cannot prove that the backing files haven't changed.
        return ""
    cached = bool(source) and time.monotonic() - last < 600
    if cached:
        rows = await target.inventory(source)
    elif not target.native:
        return ""
    elif not rows:
        try:
            rows = await target.native.torrents(target.root, owner_path=anchor, probe_size=torrent.size)
        except RouteHold:
            return ""
    for row in rows:
        h = row["hash"]
        if h.lower() == torrent.infohash:
            raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
        if row.get("total_size", torrent.size) != torrent.size or not manual_placement(row, save) or not complete(row):
            continue
        try:
            files = await target.source_files(h)
            if not matches_manifest(torrent, layout, files):
                continue
            if cached or (target.native and await asyncio.to_thread(equivalent, await target.native.export(target.root, h), h, torrent)):
                return h
        except RouteHold:
            # Missing or conflicting export/file evidence never authorizes a skip.
            continue
    return ""


async def inspect_targets(
    targets: dict[str, Target], config: dict[str, Any], payload: Payload, torrent: Torrent, media: str, requested: str | None, preferred: str | None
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
            # With one policy winner, its own torrents cannot conflict on a
            # single mapping. The exact-hash proof is revalidated before reuse.
            # Never cache a negative result for another instance.
            full = (need_sources and target.name != preferred) or len(mappings) > 1
            probe = next(iter(mappings)) if preferred and target.name != preferred and len(mappings) == 1 else ""
            rows = inventory[target.name] = await target.inventory("" if full else torrent.infohash, owner_path=probe)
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
        state = await asyncio.to_thread(update_snapshot, meta, policy)
        targets = await connections(stack, clients, candidates(config, meta, payload, requested))
        category = "SPORTS" if meta.is_sports else meta.category
        media = media_type(config, category, meta.anime)
        if requested and media not in settings["instances"].get(requested, {}).get("types", {}):
            media = category.upper()
        preferred = None
        if len(targets) > 1 and not any(
            rule.get("source_tag") or rule.get("source_category") or existing_content_mode(options(config, name, kind))
            for name in targets
            for kind, rule in settings["instances"][name]["types"].items()
        ):
            preferred, media = route(config, category, meta.anime, str(meta.path), tracker, cross, [])

        async def inspect_route() -> tuple[str, str, list[dict[str, Any]], list[Source]]:
            inventory, sources = await inspect_targets(targets, config, payload, torrent, media, requested, preferred)
            if requested:
                selected, kind = requested, media
                check_destination(config, selected, kind, tracker, cross)
            else:
                selected, kind = route(config, category, meta.anime, str(meta.path), tracker, cross, sources)
            if sources:
                anchor = clean(mapped(payload.files[0][0], options(config, selected, kind)))
                if any(source.anchor != anchor for source in sources):
                    raise RouteHold("A different storage mapping owns this payload. Review the client paths.")
            return selected, kind, inventory[selected], sources

        name, media, rows, sources = await inspect_route()
        if resolved:
            resolved(name)
        target = targets[name]
        client = options(config, name, media)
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
        decision = {"client": name, "endpoint": endpoint_id(config, name), "media": media, "path": save, "layout": layout, "hash": torrent.infohash}
        # An explicit retry of the very same automatic submission must reconcile
        # its journal entry, not create a second one under the manual client key.
        if requested and not (state["routes"].get(key) == decision and key in state.get("intents", {})):
            key += f"/{name}"
        previous = state["routes"].get(key)
        if previous and previous != decision:
            raise RouteHold("Saved destination or payload changed. Select a client explicitly.")
        pending = state.get("intents", {}).get(key)
        if pending and previous != decision:
            raise RouteHold("Cannot verify the saved add destination.")

        def finish(data: dict[str, Any], *, rejected: bool = False) -> None:
            data["intents"].pop(key, None)
            if rejected and previous is None:
                data["routes"].pop(key)

        proof = None
        verified = False
        if existing is None:
            if pending:
                if time.time() - pending["at"] < 120:
                    raise RouteHold("A previous add remains unconfirmed. Check the client before retrying.")
                if pending.get("accepted") and (not requested or await target.inventory(torrent.infohash)):
                    raise RouteHold("Accepted add is missing. Confirm removal and explicitly retry with the same client.")
            if not dest and not placement:
                proof = await asyncio.to_thread(proof_key, meta, target, payload, torrent, save, layout)
                # Hold the gate through a cold verification, including failures and
                # cancellation. Once proven, sibling adds can proceed concurrently.
                gate = await stack.enter_async_context(AsyncExitStack())
                lock = release_routing_lock(meta, b"".join(proof))
                generation = lock.generation
                await gate.enter_async_context(lock)
                if generation != lock.generation:
                    selected, kind, rows, sources = await inspect_route()
                    if (selected, kind) != (name, media):
                        raise RouteHold("Destination changed during verification.")
                    if any(row["hash"].lower() == torrent.infohash for row in rows):
                        raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
                anchor = clean(mapped(payload.files[0][0], client))
                owners_here = {source.infohash for source in sources if source.client == name}
                source_hash = await verified_source(target, torrent, save, layout, proof, anchor, [r for r in rows if r["hash"] in owners_here])
                if source_hash:
                    verified = True
                    remember_proof(proof, source_hash)
                    await gate.aclose()
            if cross and not verified:
                same = False
                if sources and target.native and dest:
                    h = sources[0].infohash
                    same = await asyncio.to_thread(equivalent, await target.native.export(target.root, h), h, torrent)
                if not same:
                    await asyncio.to_thread(payload.verify_cross, torrent)
                if await target.inventory(torrent.infohash):
                    raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
            if proof and proof[1] != await asyncio.to_thread(file_fingerprint, payload):
                raise RouteHold("Payload changed during verification.")
            await asyncio.to_thread(check_policy, config, meta, tracker, requested)

            def begin(data: dict[str, Any]) -> None:
                # One journal per release. Reserve its automatic destination in
                # the same transaction as the intent, even across tracker hashes.
                if not requested and any(k.count("/") == 1 and v["client"] != name for k, v in data["routes"].items()):
                    raise RouteHold("This release is reserved for a different automatic destination.")
                if data["routes"].setdefault(key, decision) != decision:
                    raise RouteHold("Saved destination changed during this job.")
                data.setdefault("intents", {})[key] = {"at": int(time.time())}

            state = await asyncio.to_thread(update_snapshot, meta, policy, begin)
            label, tags = qbit_labels(client, meta, tracker, cross)
            try:
                if dest:
                    async with release_routing_lock(meta):
                        await payload.links(dest, client["linking"] == "hardlink")
                await target.add(torrent, save, layout, label, tags, verified=verified)
            except AmbiguousAdd, httpx.HTTPError, TimeoutError:
                found = await target.inventory(torrent.infohash)
                if not found:
                    raise RouteHold("Add unconfirmed. Retry after checking the client.") from None
                existing = found[0]
                pending = state["intents"][key]
            except RouteHold:
                await asyncio.to_thread(update_snapshot, meta, policy, lambda data: finish(data, rejected=True))
                raise
            else:
                await asyncio.to_thread(update_snapshot, meta, policy, lambda data: data["intents"][key].update(accepted=True))
        # Neither an exact hash nor a recent added_on proves who submitted it.
        if existing is not None and pending is not None and pending.get("accepted") is not True:
            raise RouteHold("Cannot attribute the unconfirmed add to UA. Verify and start it manually if appropriate.")
        ours = existing is None or (pending is not None and pending.get("accepted") is True)
        # Bind the acknowledgement to the first client observation. Never use
        # UA's clock or adopt an unobserved torrent on a later attempt.
        added_on = pending.get("added_on") if existing is not None and pending else None

        async def check_add(row: dict[str, Any]) -> None:
            nonlocal added_on
            observed = row.get("added_on")
            if type(observed) is not int or observed <= 0:
                raise RouteHold("Cannot verify the client addition time.")
            if existing is None and added_on is None:
                added_on = observed
                await asyncio.to_thread(update_snapshot, meta, policy, lambda data: data["intents"][key].update(added_on=observed))
            elif type(added_on) is not int or added_on != observed:
                raise RouteHold("Cannot confirm the original addition. Check the torrent in the client.")

        if ours and existing is not None:
            await check_add(existing)
        await verify_add(
            target,
            torrent,
            save,
            layout,
            cross,
            existing=not ours,
            verified=verified,
            start_cross_seeds=client.get("start_cross_seeds", False),
            check_add=check_add if ours else None,
        )
        if ours:
            if not cross and tracker in (client.get("super_seed_trackers") or []):
                await target.action(torrent.infohash, super_seed=True)
            await asyncio.to_thread(update_snapshot, meta, policy, finish)
        if proof and not verified and proof[1] == await asyncio.to_thread(file_fingerprint, payload):
            remember_proof(proof, torrent.infohash)
        logger.info(f"[green]{tracker}: {media} payload verified on {name}.")
        return ours
