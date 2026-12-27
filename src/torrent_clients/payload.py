"""Resolve the on-disk payload once. A mapping translates a path, never moves data."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from torf import TorfError, Torrent

from src.media_extensions import VIDEO_EXTENSIONS
from src.meta import Meta
from src.torrent_clients.existing_content import join_client_path, match_content_layout, select_candidates, torrent_file_entries
from src.torrent_clients.path_utils import clean, coerce_str_list, single_file_content_path, tracker_directory
from src.torrent_clients.qbit_protocol import qbit_hashes
from src.torrent_clients.qbittorrent import _PROBLEM_ADD_STATES, _TRANSIENT_ADD_STATES, _CandidateEntry, link_files, pick_candidate
from src.torrent_clients.qui import RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import OutsideMapping, Source, mapped


def library_path(path: str) -> Path:
    # Keep the lexical library root even when it is a junction or symlink.
    return Path(os.path.normpath(Path(path).absolute()))


def safe_relative(name: str) -> bool:
    return (
        bool(name)
        and not PureWindowsPath(name).anchor
        and "\\" not in name
        and "\x00" not in name
        and all(
            part not in ("", ".", "..") and not PureWindowsPath(part).drive and (os.name != "nt" or (":" not in part and part.rstrip(" .") == part)) for part in name.split("/")
        )
    )


@dataclass
class Payload:
    root: Path
    files: list[tuple[Path, str, int]]
    multi: bool

    @classmethod
    def inspect(cls, meta: Meta, torrent: Torrent, *, cross: bool = False) -> Payload:
        multi = torrent.mode == "multifile"
        source = library_path(str(meta.path))
        if not source.exists():
            raise RouteHold("Payload is missing.")
        entries = torrent_file_entries(torrent)
        if not entries:
            raise RouteHold("Torrent has no files.")
        directory = source.is_dir()
        root = source if directory else source.parent
        boundary = root.resolve()
        selected = {library_path(f) for f in coerce_str_list(meta.filelist)}
        files: list[tuple[Path, str, int]] = []
        candidates: list[_CandidateEntry] | None = None
        used: set[Path] = set()
        for name, size in entries:
            if not safe_relative(name):
                raise RouteHold("Unsafe torrent file path.")
            local = root.joinpath(*PurePosixPath(name).parts[1:]) if multi else library_path(single_file_content_path(str(source), torrent.name, True, meta.filelist))
            if not local.is_relative_to(root) or (not directory and local != source):
                raise RouteHold("Unsafe source path.")
            # Only follow user-selected library links, never an arbitrary target
            # reached through a path supplied by a tracker.
            if cross and directory and (not local.is_file() or local.stat().st_size != size):
                if candidates is None:
                    candidates = [{"name": p.name.lower(), "path": str(p), "used": False, "size": p.stat().st_size} for p in root.rglob("*") if p.is_file() and p not in used]
                available = [entry for entry in candidates if Path(entry["path"]) not in used]
                match, _ = pick_candidate(available, local.name, size, strict=True)
                if match:
                    local = Path(match)
            if local in used or not local.is_file() or local.stat().st_size != size:
                raise RouteHold("Missing or mismatched payload file. Check the source path and layout.")
            # UA's own multifile manifest includes subtitles and disc metadata
            # missing from the video-only selection. Tracker paths remain untrusted.
            if (cross or not multi or local.suffix.casefold() in VIDEO_EXTENSIONS) and not local.resolve().is_relative_to(boundary) and local not in selected:
                raise RouteHold("External library links must be in the selected file list.")
            used.add(local)
            files.append((local, name, size))
        return cls(root, files, multi)

    def placement(self, client: dict[str, Any], link_dir: Path | None = None) -> tuple[str, str]:
        """Find one client layout that honors the most specific mapping of every file."""
        first, name, _ = self.files[0]
        if not self.multi:
            if link_dir is None and first.name != name:
                raise RouteHold("A renamed file requires an explicit link policy.")
            root = link_dir or first.parent
        else:
            root = link_dir / name.split("/", 1)[0] if link_dir else self.root
        remote = mapped(root, client)
        for src, relative, _ in self.files:
            suffix = relative.split("/", 1)[1] if self.multi else relative
            local = link_dir / relative if link_dir else src
            if local.relative_to(root).as_posix() != suffix:
                raise RouteHold("Renamed files require an explicit link policy.")
            if clean(mapped(local, client)) != clean(join_client_path(remote, suffix)):
                raise RouteHold("Storage mappings do not place all files under one client save path.")
        if not self.multi:
            return remote, "Original"
        if root.name == name.split("/", 1)[0] and client.get("content_layout") != "NoSubfolder":
            try:
                parent = mapped(root.parent, client)
                if clean(join_client_path(parent, root.name)) == clean(remote):
                    return parent, "Original"
            except OutsideMapping:
                pass
        return remote, "NoSubfolder"

    def paths(self, client: dict[str, Any]) -> dict[str, int]:
        return {clean(mapped(local, client)): size for local, _, size in self.files}

    def verify_cross(self, torrent: Torrent) -> None:
        """An external tracker can supply a different release of the same size."""
        try:
            if self.multi:
                # Preserve piece order and hashes. Only translate the physical names.
                torrent = torrent.copy()
                for entry, (local, _, _) in zip(torrent.metainfo["info"].get("files", []), self.files, strict=True):
                    entry["path"] = list(local.relative_to(self.root).parts)
            if torrent.verify(self.root if self.multi else self.files[0][0], threads=2):
                return
        except TorfError:
            pass
        raise RouteHold("Cross-seed pieces do not match the local payload.")

    def link_directory(self, client: dict[str, Any], tracker: str, folder: str) -> Path:
        hard = client["linking"] == "hardlink"
        roots = coerce_str_list(client.get("linked_folder"))
        base = next((Path(p) for p in roots if Path(p).is_dir() and (not hard or Path(p).stat().st_dev == self.files[0][0].stat().st_dev)), None)
        if not base:
            raise RouteHold("No suitable link directory. Copy fallback is disabled.")
        try:
            return tracker_directory(base, folder or "", tracker)
        except ValueError:
            raise RouteHold("Invalid tracker link directory.") from None

    async def links(self, dest: Path, hard: bool, *, validate_only: bool = False) -> None:
        plan = [(src, dest / name) for src, name, _ in self.files]
        if not await link_files(plan, dest.parent, hard, validate_only=validate_only):
            raise RouteHold("Could not link the verified payload. Check for conflicting links.")


def complete(row: dict[str, Any]) -> bool:
    return (
        row.get("state") in {"stoppedUP", "pausedUP", "uploading", "stalledUP", "queuedUP", "forcedUP"}
        and float(row.get("progress", 0)) == 1
        and row.get("amount_left", 0) == 0
    )


def actual_paths(row: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, int]:
    return {clean(f"{row['save_path']}/{file['name']}"): file["size"] for file in files if file.get("progress") == 1}


async def owners(target: Target, rows: list[dict[str, Any]], payload: Payload, client: dict[str, Any]) -> list[Source]:
    """Only complete files at the exact mapped paths count, including subsets of packs."""
    expected = payload.paths(client)
    anchor = next(iter(expected))
    sources: list[Source] = []
    for row in rows:
        if not complete(row):
            continue
        content = clean(row.get("content_path") or row["save_path"])
        if not (anchor == content or anchor.startswith(content.rstrip("/") + "/")):
            continue
        files = await target.source_files(row["hash"])
        if not expected.items() <= actual_paths(row, files).items():
            continue
        tags: list[str] | str = row.get("tags") or []
        if isinstance(tags, str):
            tags = tags.split(",")
        sources.append(Source(target.name, frozenset(tag.strip() for tag in tags), row.get("category", ""), row["hash"], anchor))
    return sources


def equivalent(raw: bytes, infohash: str, torrent: Torrent) -> bool:
    try:
        original = Torrent.read_stream(raw)
    except TorfError, ValueError:
        # v2-only or too large for torf. The local piece check remains mandatory.
        return False
    if infohash.lower() not in qbit_hashes(original).values:
        raise RouteHold("Qui exported a different source torrent.")
    if original.piece_size != torrent.piece_size or torrent_file_entries(original) != torrent_file_entries(torrent):
        return False
    if original.hashes != torrent.hashes:
        raise RouteHold("The source and upload have conflicting piece hashes.")
    return True


def manual_placement(row: dict[str, Any], save: str) -> bool:
    path = row.get("save_path")
    return row.get("auto_tmm") is False and isinstance(path, str) and bool(path) and clean(path) == clean(save)


def matches_manifest(torrent: Torrent, layout: str, files: list[dict[str, Any]]) -> bool:
    expected = torrent_file_entries(torrent)
    return (
        len(files) == len(expected)
        and all(f.get("progress") == 1 and type(f.get("size")) is int and isinstance(f.get("name"), str) for f in files)
        and match_content_layout(expected, torrent.mode == "multifile", files) == ("", layout)
    )


async def existing_placement(target: Target, rows: list[dict[str, Any]], torrent: Torrent) -> tuple[str, str] | None:
    expected = torrent_file_entries(torrent)
    for row in select_candidates(rows, torrent.size, str(torrent.name)):
        if not complete(dict(row)):
            continue
        files = await target.source_files(row["hash"])
        match = match_content_layout(expected, torrent.mode == "multifile", files)
        if match:
            prefix, layout = match
            if prefix and not safe_relative(prefix):
                raise RouteHold("Invalid existing content path.")
            return join_client_path(row["save_path"], prefix), layout
    return None


async def verify_add(
    target: Target,
    torrent: Torrent,
    save: str,
    layout: str,
    cross: bool,
    *,
    existing: bool,
    verified: bool = False,
    start_cross_seeds: bool = False,
    check_add: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> bool:
    """Return whether the verified torrent is running or a resume was accepted."""
    hashes = qbit_hashes(torrent)
    next_probe = None
    # Allow slow disks on large remuxes, but bound missing/failed submissions.
    loop = asyncio.get_running_loop()
    now = loop.time()
    window = min(6 * 3600, 120 + torrent.size // (8 * 1024 * 1024))
    deadline = now + window
    poll_until = missing_until = now + 60
    pending = "Verification is still pending. Check the stopped torrent in the client."
    delay = 1
    saw_checking = False

    async def bounded[T](request: Awaitable[T], until: float | None = None) -> T:
        nonlocal now
        limit = deadline if until is None else until
        try:
            async with asyncio.timeout_at(limit):
                result = await request
        except TimeoutError:
            raise RouteHold(pending) from None
        now = max(now, loop.time())
        if now >= limit:
            raise RouteHold(pending)
        return result

    async def queue_idle() -> bool:
        try:
            return not await target.has_active_checks()
        except RouteHold, OSError:
            # An unavailable queue probe cannot establish that the disk is idle.
            return False

    while now < poll_until:
        rows = await bounded(target.inventory(hashes), poll_until)
        if rows:
            row = rows[0]
            if check_add:
                await bounded(check_add(row))
            state = row["state"]
            if state in _PROBLEM_ADD_STATES or not manual_placement(row, save):
                raise RouteHold("Client reported a different save path, automatic management or missing data.")
            if state in _TRANSIENT_ADD_STATES or state == "unknown":
                if state in {"checkingUP", "checkingDL"} and not saw_checking:
                    saw_checking = True
                    deadline = now + window
            elif complete(row):
                files = await bounded(target.files(hashes.id, expected_pieces=torrent.pieces))
                if not matches_manifest(torrent, layout, files):
                    raise RouteHold("Actual client layout differs from the verified payload.")
                latest = await bounded(target.inventory(hashes))
                if not latest or not manual_placement(latest[0], save) or not complete(latest[0]):
                    raise RouteHold("Client placement or completion changed during verification.")
                if check_add:
                    await bounded(check_add(latest[0]))
                stopped = {"stoppedUP", "pausedUP"}
                if (not cross or start_cross_seeds) and not existing and state in stopped and latest[0]["state"] in stopped:
                    # The observed state tells us the API generation. Don't
                    # probe start and then replay by hash through resume.
                    await bounded(target.action(hashes.id, "resume" if latest[0]["state"] == "pausedUP" else "start"))
                    return True
                return latest[0]["state"] in {"uploading", "stalledUP", "forcedUP"}
            elif existing:
                raise RouteHold("This hash already exists but is not verified complete. Check it in the client.")
            elif state in {"stoppedDL", "pausedDL"}:
                if saw_checking and row.get("progress", 0) < 1:
                    raise RouteHold("Client verification failed. Check the stopped torrent and payload.")
                if next_probe is None:
                    if not verified and not saw_checking:
                        await bounded(target.action(hashes.id, "recheck"))
                        deadline = now + 15 * 60
                    # Allow Qui to catch up. A skipped check has no queue to wait for.
                    next_probe = now + 45
                elif now >= next_probe:
                    if verified or await bounded(queue_idle()):
                        break
                    # Keep waiting behind other HDD checks without polling the
                    # whole queue on every exact-hash refresh.
                    next_probe = now + 60
            else:
                raise RouteHold("Unexpected client state for an incomplete torrent. Check the torrent in the client.")
        poll_until = deadline if rows else missing_until
        if now >= poll_until:
            break
        pause = min(delay, poll_until - now)
        await asyncio.sleep(pause)
        now = max(now + pause, loop.time())
        delay = min(delay + 1, 10)
    raise RouteHold(pending)
