"""Resolve, pin and check an opt-in route before submitting any torrent."""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from torf import Torrent

from src.config_sync import (
    ConfigSyncError,
    _parse_config,
    config_write_lock,
    remember_config,
)
from src.config_sync import _loaded_config_fingerprints as _loaded
from src.config_sync import config_fingerprint as fingerprint
from src.console import logger
from src.meta import Meta
from src.release_locks import release_routing_lock
from src.torrent_clients.existing_content import existing_content_mode
from src.torrent_clients.path_utils import clean, coerce_str_list
from src.torrent_clients.payload import Payload, complete, equivalent, existing_placement, manual_placement, matches_manifest, owners, verify_add
from src.torrent_clients.qbit_protocol import qbit_hashes
from src.torrent_clients.qbittorrent import QbittorrentClientMixin, qbit_labels
from src.torrent_clients.qui import AmbiguousAdd, Qui, RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import OPTIONS, OutsideMapping, Source, check_destination, mapped, media_type, named_qbit, options, route, validate_settings
from src.torrent_manifest import TorrentManifest
from src.webui_paths import subprocess_roots

type ReleaseHook = Callable[[Meta], Awaitable[bool | None]]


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
        address = endpoint_id(config, name)
        for kind in sorted(kinds.intersection(card["types"])):
            client = options(config, name, kind)
            policy.append([name, kind, address, {k: client[k] for k in OPTIONS if k in client}, card["types"][kind]])
        # Other media can own this payload. Include each distinct mapping
        # and the fallback used by inspect_targets for unassigned media.
        other = set(card["types"]) - kinds
        if card["types"] and kinds - card["types"].keys():
            other.add("")
        if other and (name.startswith("qui:") or named_qbit(config, name)):
            mappings: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
            for kind in other:
                client = options(config, name, kind)
                mappings.add((tuple(coerce_str_list(client.get("local_path"))), tuple(coerce_str_list(client.get("remote_path")))))
            policy.append([name, address, sorted(mappings)])
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def snapshot(meta: Meta) -> Path:
    return Path(meta.base_dir) / "tmp" / meta.uuid / "torrent-routing.json"


def read_snapshot(path: Path, policy: str | None) -> dict[str, Any]:
    state: dict[str, Any] = json.loads(path.read_bytes()) if path.exists() else {"routes": {}}
    if policy and state.get("policy", policy) != policy:
        raise RouteHold("Saved routing policy is stale. Review and explicitly select a client.")
    return state


def check_reservation(state: dict[str, Any], name: str) -> None:
    if state.get("destination", name) != name or any(k.count("/") == 1 and v["client"] != name for k, v in state["routes"].items()):
        raise RouteHold("This release is reserved for a different automatic destination.")


def submission_tag() -> str:
    """Distinguish this stopped add from a replacement before the first inventory read."""
    return f"ua-pending-{uuid4().hex}"


def submission_key(state: dict[str, Any], base: str, decision: dict[str, str], requested: str | None) -> str:
    """Reconcile a pending add even if the retry switched selection modes."""
    name = decision["client"]
    manual = f"{base}/{name}"
    match = None
    for key in state.get("intents", {}):
        saved = state["routes"].get(key)
        if not saved:
            raise RouteHold("Cannot verify the saved add destination.")
        if saved["client"] != name:
            continue
        if key in (base, manual):
            if saved != decision or match is not None:
                raise RouteHold("A pending add changed destination or payload. Check the client before retrying.")
            match = key
        elif saved["hash"] == decision["hash"]:
            raise RouteHold("This hash has another pending add on the selected client.")
    return match or (manual if requested else base)


def update_snapshot(meta: Meta, policy: str | None, change: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Short cross-process transaction. Never wait on the network under this lock."""
    path = snapshot(meta)
    with config_write_lock(path):
        state = read_snapshot(path, policy)
        if not change and "policy" in state:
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
    settings: dict[str, Any] | None = config.get("TORRENT_ROUTING")
    if not isinstance(settings, dict) or not settings.get("enabled") or meta.client_disabled() or meta.no_seed:
        return
    path = Path(meta.base_dir) / "data" / "config.py"
    if path not in _loaded:
        remember_config(path)
    if not meta.requested_clients() and not snapshot(meta).exists():
        update_snapshot(meta, policy_id(config, meta))


def check_policy(config: dict[str, Any], meta: Meta, tracker: str, requested: str | None = None) -> None:
    # A WebUI execution token must not confer access to every instance on the
    # saved Qui key. Check before discovery and again if the settings changed.
    web_instance = requested if requested and requested.startswith("qui:") and subprocess_roots() is not None else None
    if web_instance and web_instance not in config["TORRENT_ROUTING"]["instances"]:
        raise RouteHold("Choose a Qui instance with a saved routing card for WebUI uploads.")
    path = Path(meta.base_dir) / "data" / "config.py"
    if path not in _loaded:
        remember_config(path)
    if fingerprint(path) == _loaded[path]:
        return
    try:
        current = _parse_config(path.read_text(encoding="utf-8"), str(path)).value
        if web_instance and web_instance not in current["TORRENT_ROUTING"]["instances"]:
            raise RouteHold("The selected Qui routing card was removed.")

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


async def connections(stack: AsyncExitStack, clients: QbittorrentClientMixin, names: list[str], *, cached: bool = True) -> dict[str, Target]:
    config = clients.config
    targets: dict[str, Target] = {}
    if any(name.startswith("qui:") for name in names):
        qui = await asyncio.to_thread(Qui, config["TORRENT_ROUTING"])
        stack.push_async_callback(qui.http.aclose)
        _, discovered = await qui.discover(cached=cached, required=set(names))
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
    hashes = qbit_hashes(torrent)
    for row in rows:
        h = row["hash"]
        if hashes.matches(row):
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


type Inventory = tuple[dict[str, list[dict[str, Any]]], list[Source]]
type PreflightReads = dict[tuple[str, str | None], asyncio.Task[Inventory]]


async def inspect_targets(
    targets: dict[str, Target], config: dict[str, Any], payload: Payload, torrent: Torrent, media: str, requested: str | None, preferred: str | None, *, preflight: bool = False
) -> Inventory:
    inventory: dict[str, list[dict[str, Any]]] = {}
    sources: list[Source] = []
    limit = asyncio.Semaphore(4)

    async def inspect(target: Target) -> None:
        async with limit:
            card = config["TORRENT_ROUTING"]["instances"].get(target.name, {})
            mappings: dict[str, dict[str, Any]] = {}
            need_sources = len(targets) > 1
            match_existing = False
            for kind in [media] if requested else dict.fromkeys([media, *card.get("types", {})]):
                client = options(config, target.name, kind)
                match_existing |= bool(existing_content_mode(client))
                if match_existing or client.get("source_tag") or client.get("source_category"):
                    need_sources = True
                try:
                    anchor = mapped(payload.files[0][0], client)
                except OutsideMapping:
                    continue
                mappings.setdefault(anchor, client)
            # With one policy winner, its own torrents cannot conflict on a
            # single mapping. The exact-hash proof is revalidated before reuse.
            # Injection always reads competing owners afresh, even after preflight.
            full = (need_sources and target.name != preferred) or len(mappings) > 1
            # Qui's instance status can be cached even when torrent reads are
            # denied. Probe the prepared ID on every transport before posting.
            if preflight and not mappings and not match_existing:
                full = False
            probe = next(iter(mappings)) if full and not match_existing and len(mappings) == 1 and (preferred or preflight) else ""
            rows = inventory[target.name] = await target.inventory("" if full else qbit_hashes(torrent), owner_path=probe)
            if full:
                for client in mappings.values():
                    sources.extend(await owners(target, rows, payload, client))

    results = await asyncio.gather(*(inspect(t) for t in targets.values()), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return inventory, sources


async def inspect_route(
    targets: dict[str, Target],
    config: dict[str, Any],
    meta: Meta,
    payload: Payload,
    torrent: Torrent,
    tracker: str,
    cross: bool,
    requested: str | None,
    *,
    preflight: PreflightReads | None = None,
) -> tuple[str, str, list[dict[str, Any]], list[Source]]:
    settings = config["TORRENT_ROUTING"]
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

    # Only share reads within a single pre-upload batch and manifest.
    if preflight is None:
        inventory, sources = await inspect_targets(targets, config, payload, torrent, media, requested, preferred)
    else:
        key = (media, preferred)
        if key not in preflight:
            preflight[key] = asyncio.create_task(inspect_targets(targets, config, payload, torrent, media, requested, preferred, preflight=not requested))
        inventory, sources = await preflight[key]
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


async def plan_placement(
    target: Target, client: dict[str, Any], rows: list[dict[str, Any]], payload: Payload, torrent: Torrent, tracker: str
) -> tuple[str, str, Path | None, bool]:
    mode = existing_content_mode(client)
    placement = await existing_placement(target, rows, torrent) if mode else None
    dest = None
    if placement:
        save, layout = placement
    elif mode == "require":
        raise RouteHold("Client requires a complete existing copy.")
    else:
        if client.get("linking") in ("hardlink", "symlink"):
            folder = target.clients.config.get("TRACKERS", {}).get(tracker, {}).get("link_dir_name")
            dest = await asyncio.to_thread(payload.link_directory, client, tracker, folder or "")
        save, layout = await asyncio.to_thread(payload.placement, client, dest)
    return save, layout, dest, placement is not None


def _preflight_error(error: Exception) -> str:
    # Transport exceptions and local file errors can contain credentials or paths.
    return str(error) if isinstance(error, RouteHold) else "Could not verify the automatic route. Check the client and prepared torrent."


async def preflight_uploads(clients: QbittorrentClientMixin, meta: Meta, trackers: list[str], requested: str | None = None) -> dict[str, str]:
    """Check prepared variants and pin one automatic destination before posting."""
    config = clients.config
    held: dict[str, str] = {}
    destinations: dict[str, str] = {}
    groups: dict[Path, list[str]] = {}
    try:
        settings = config.get("TORRENT_ROUTING", {})
        legacy = requested is not None and not settings.get("enabled")
        if legacy and requested:
            if requested.startswith("qui:"):
                raise RouteHold("Saved routing is disabled. Select a named client.")
        else:
            validate_settings(settings)
        manifest = TorrentManifest(meta.base_dir, meta.uuid)
        policy = None if requested else policy_id(config, meta)
        state = await asyncio.to_thread(read_snapshot, snapshot(meta), policy)
        for tracker in trackers:
            try:
                if legacy and requested:
                    check_destination(config, requested, "", tracker, False)
                await asyncio.to_thread(check_policy, config, meta, tracker, requested)
            except RouteHold as error:
                held[tracker] = str(error)
                continue
            path = await asyncio.to_thread(manifest.selected_path, tracker)
            if path is None:
                held[tracker] = "No prepared torrent is available for routing."
            else:
                groups.setdefault(path, []).append(tracker)
    except Exception as error:
        return dict.fromkeys(trackers, _preflight_error(error))

    for path, group in groups.items():
        try:
            torrent = await asyncio.to_thread(Torrent.read, path)
            payload = await asyncio.to_thread(Payload.inspect, meta, torrent)
            async with AsyncExitStack() as stack:
                targets = await connections(stack, clients, candidates(config, meta, payload, requested), cached=not requested)
                if legacy and requested:
                    # Routing was disabled after preparation. Check reachability
                    # without applying disabled placement rules to a legacy add.
                    await targets[requested].inventory(qbit_hashes(torrent))
                    continue
                reads: PreflightReads = {}
                for tracker in group:
                    try:
                        name, media, rows, _ = await inspect_route(targets, config, meta, payload, torrent, tracker, False, requested, preflight=reads)
                        if not requested:
                            check_reservation(state, name)
                        client = options(config, name, media)
                        _, _, dest, _ = await plan_placement(targets[name], client, rows, payload, torrent, tracker)
                        if dest:
                            await payload.links(dest, client["linking"] == "hardlink", validate_only=True)
                        destinations[tracker] = name
                    except Exception as error:
                        held[tracker] = _preflight_error(error)
        except Exception as error:
            for tracker in group:
                held.setdefault(tracker, _preflight_error(error))

    eligible = destinations.keys() - held.keys()
    if requested or not eligible:
        return held
    selected = {destinations[tracker] for tracker in eligible}
    if len(selected) > 1:
        held.update(dict.fromkeys(eligible, "Automatic routes select different clients for this release. Select a verified client explicitly."))
        return held
    destination = selected.pop()

    def reserve(data: dict[str, Any]) -> None:
        # Another process may have finished preflight while we queried the clients.
        check_reservation(data, destination)
        data["destination"] = destination

    try:
        await asyncio.to_thread(update_snapshot, meta, policy, reserve)
    except Exception as error:
        held.update(dict.fromkeys(eligible, _preflight_error(error)))
    return held


async def inject(
    clients: QbittorrentClientMixin,
    meta: Meta,
    tracker: str,
    cross: bool,
    torrent: Torrent,
    requested: str | None,
    *,
    resolved: Callable[[str], None] | None = None,
    pending_only: bool = False,
    after_client_add: ReleaseHook | None = None,
) -> bool:
    config = clients.config
    settings = config["TORRENT_ROUTING"]
    validate_settings(settings)
    policy = None if requested else policy_id(config, meta)
    await asyncio.to_thread(check_policy, config, meta, tracker, requested)
    payload = await asyncio.to_thread(Payload.inspect, meta, torrent, cross=cross)
    hashes = qbit_hashes(torrent)
    async with AsyncExitStack() as stack:
        # Same release/hash cannot be submitted concurrently, even by another
        # process. Other trackers can keep working while qBit verifies the bytes.
        try:
            stack.enter_context(config_write_lock(snapshot(meta).with_name(hashes.id), timeout=0))
        except ConfigSyncError:
            raise RouteHold("This torrent is already being verified. Retry later.") from None
        # A recovery command must not create a fresh route, even if another
        # process finished the original submission while we loaded the release.
        base = f"{tracker}/{'cross' if cross else 'normal'}"
        if pending_only:
            state = await asyncio.to_thread(read_snapshot, snapshot(meta), policy)
            keys = (base, f"{base}/{requested}") if requested else (base,)
            saved = (state["routes"][key] for key in keys if key in state.get("intents", {}))
            if not any(route["hash"] == hashes.id and (not requested or route["client"] == requested) for route in saved):
                raise RouteHold("No matching pending submission. Check the tracker, torrent and original --client selection.")
        else:
            state = await asyncio.to_thread(update_snapshot, meta, policy)
        targets = await connections(stack, clients, candidates(config, meta, payload, requested), cached=not requested)
        name, media, rows, sources = await inspect_route(targets, config, meta, payload, torrent, tracker, cross, requested)
        if resolved:
            resolved(name)
        target = targets[name]
        client = options(config, name, media)
        existing = next((r for r in rows if hashes.matches(r)), None)
        save, layout, dest, reuse = await plan_placement(target, client, rows, payload, torrent, tracker)
        decision = {"client": name, "endpoint": endpoint_id(config, name), "media": media, "path": save, "layout": layout, "hash": hashes.id}
        if not requested:
            check_reservation(state, name)
        key = submission_key(state, base, decision, requested)
        previous = state["routes"].get(key)
        if previous and previous != decision:
            raise RouteHold("Saved destination or payload changed. Select a client explicitly.")
        pending = state.get("intents", {}).get(key)
        if pending_only and not pending:
            raise RouteHold("The selected client does not match the pending submission.")
        # Once the client has started, an interrupted release hook may be retried
        # against that seed, but must never re-add or restart a stopped torrent.
        awaiting_release = bool(pending and pending.get("awaiting_release"))
        torrent_id = str(meta.tracker_status.get(tracker, {}).get("torrent_id") or "")
        if pending and pending.get("tracker_id", torrent_id) != torrent_id:
            raise RouteHold("The saved tracker ID does not match this submission.")
        if pending and pending.get("release_only") and not awaiting_release:
            raise RouteHold("Invalid release-only record. Check the original seed.")
        if awaiting_release and not existing:
            raise RouteHold("Cannot match the pending tracker release to the original seed.")
        start = not cross or client.get("start_cross_seeds", False)
        marker = pending.get("marker") if pending else None

        def finish(data: dict[str, Any], *, rejected: bool = False) -> None:
            data["intents"].pop(key, None)
            if rejected and previous is None:
                data["routes"].pop(key)

        def begin(data: dict[str, Any]) -> None:
            # One journal per release. Reserve its automatic destination in
            # the same transaction as the intent, even across tracker hashes.
            if not requested:
                check_reservation(data, name)
            if submission_key(data, base, decision, requested) != key or data["routes"].setdefault(key, decision) != decision:
                raise RouteHold("Saved destination changed during this job.")
            data.setdefault("intents", {})[key] = {"at": int(time.time()), "marker": marker}
            if not cross and torrent_id:
                data["intents"][key]["tracker_id"] = torrent_id

        proof = None
        gate = None
        verified = False
        if existing is None:
            if pending:
                if time.time() - pending["at"] < 120:
                    raise RouteHold("A previous add remains unconfirmed. Check the client before retrying.")
                if pending.get("accepted") and (not requested or await target.inventory(hashes)):
                    raise RouteHold("Accepted add is missing. Confirm removal and explicitly retry with the same client.")
            if not dest and not reuse:
                proof = await asyncio.to_thread(proof_key, meta, target, payload, torrent, save, layout)
                # Hold the gate through a cold verification, including failures and
                # cancellation. Once proven, sibling adds can proceed concurrently.
                gate = await stack.enter_async_context(AsyncExitStack())
                lock = release_routing_lock(meta, b"".join(proof))
                generation = lock.generation
                await gate.enter_async_context(lock)
                if generation != lock.generation:
                    selected, kind, rows, sources = await inspect_route(targets, config, meta, payload, torrent, tracker, cross, requested)
                    if (selected, kind) != (name, media):
                        raise RouteHold("Destination changed during verification.")
                    if any(hashes.matches(row) for row in rows):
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
                if await target.inventory(hashes):
                    raise RouteHold("The torrent appeared during verification. Retry to confirm its location.")
            if proof and proof[1] != await asyncio.to_thread(file_fingerprint, payload):
                raise RouteHold("Payload changed during verification.")
            await asyncio.to_thread(check_policy, config, meta, tracker, requested)
            marker = submission_tag() if start else None

            state = await asyncio.to_thread(update_snapshot, meta, policy, begin)
            label, tags = qbit_labels(client, meta, tracker, cross, routed=True)
            if marker:
                tags = f"{tags},{marker}" if tags else marker
            try:
                if dest:
                    async with release_routing_lock(meta):
                        await payload.links(dest, client["linking"] == "hardlink")
                await target.add(torrent, save, layout, label, tags, verified=verified)
            except AmbiguousAdd, httpx.HTTPError, TimeoutError:
                found = await target.inventory(hashes)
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
        release_only = bool(pending and pending.get("release_only"))
        if existing is not None and pending is not None and not release_only and pending.get("accepted") is not True:
            raise RouteHold("Cannot attribute the unconfirmed add to UA. Verify and start it manually if appropriate.")
        ours = existing is None or (pending is not None and pending.get("accepted") is True)
        # Bind the acknowledgement to the first client observation. Never use
        # UA's clock or adopt an unobserved torrent on a later attempt.
        bind_seed = not ours and bool(after_client_add or release_only)
        added_on = pending.get("added_on") if existing is not None and pending else None
        if bind_seed and existing and not pending:
            added_on = existing.get("added_on")

        async def check_add(row: dict[str, Any]) -> None:
            nonlocal added_on
            if ours and (start or marker):
                labels: str | list[str] = row.get("tags") or []
                if isinstance(labels, str):
                    labels = labels.split(",")
                if not marker or marker not in (label.strip() for label in labels):
                    raise RouteHold("Cannot confirm the original addition. The temporary submission tag is missing.")
            observed = row.get("added_on")
            if type(observed) is not int or observed <= 0:
                raise RouteHold("Cannot verify the client addition time.")
            if existing is None and added_on is None:
                added_on = observed
                await asyncio.to_thread(update_snapshot, meta, policy, lambda data: data["intents"][key].update(added_on=observed))
            elif type(added_on) is not int or added_on != observed:
                raise RouteHold("Cannot confirm the original addition. Check the torrent in the client.")

        if (ours or bind_seed) and existing is not None:
            await check_add(existing)
        seeding = await verify_add(
            target,
            torrent,
            save,
            layout,
            cross,
            existing=not ours or awaiting_release,
            verified=verified,
            start_cross_seeds=client.get("start_cross_seeds", False),
            check_add=check_add if ours or bind_seed else None,
        )
        if not seeding and (pending_only or after_client_add):
            raise RouteHold("The seed is not running. Check the client and retry when it is seeding.")
        if proof and not verified and proof[1] == await asyncio.to_thread(file_fingerprint, payload):
            remember_proof(proof, hashes.id)
        if gate:
            # Other trackers can use the verified payload while this site polls for the seed.
            await gate.aclose()
        if ours and seeding and not cross and not awaiting_release and tracker in (client.get("super_seed_trackers") or []):
            # Optional mode changes must not suppress a successful seed's release hook.
            try:
                await target.action(hashes.id, "setSuperSeeding")
            except RouteHold:
                logger.warning(f"[yellow]{tracker}: torrent started, but super-seeding could not be enabled.")
        if after_client_add:
            if not awaiting_release:
                if not torrent_id:
                    raise RouteHold("Cannot verify the tracker ID for the pending release.")

                def record_release(data: dict[str, Any]) -> None:
                    if not ours:
                        # Bind the verified seed without claiming an accepted UA add.
                        begin(data)
                        data["intents"][key].update(release_only=True, added_on=added_on)
                    data["intents"][key].update(awaiting_release=True, tracker_id=torrent_id)

                await asyncio.to_thread(update_snapshot, meta, policy, record_release)
            if await after_client_add(meta) is False:
                raise RouteHold("The tracker has not confirmed release. Check the tracker before retrying.")
        if ours or bind_seed:
            await asyncio.to_thread(update_snapshot, meta, policy, finish)
            if ours and marker:
                try:
                    await target.clear_submission_tag(marker)
                except Exception:
                    logger.warning(f"[yellow]{tracker}: could not remove the temporary UA tag. Check the client.")
        logger.info(f"[green]{tracker}: {media} payload verified on {name}.")
        # A tracker hook can use an existing running seed. Cross-seed stats
        # count only submissions we made or recovered from the journal.
        return ours if cross else seeding
