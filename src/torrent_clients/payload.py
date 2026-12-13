"""Resolve the on-disk payload once. A mapping translates a path, never moves data."""

import asyncio
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from torf import TorfError, Torrent

from src.meta import Meta
from src.torrent_clients.existing_content import UNUSABLE_STATES, match_content_layout, torrent_file_entries
from src.torrent_clients.path_utils import coerce_str_list, single_file_content_path, tracker_directory
from src.torrent_clients.qbittorrent import async_link_directory
from src.torrent_clients.qui import RouteHold
from src.torrent_clients.routed_qbit import Target
from src.torrent_clients.routing import OutsideMapping, Source, mapped


def clean(path: str) -> str:
    return str(PurePosixPath(path.replace("\\", "/")))


@dataclass
class Payload:
    root: Path
    files: list[tuple[Path, str, int]]
    multi: bool

    @classmethod
    def inspect(cls, meta: Meta, torrent: Torrent) -> Payload:
        multi = torrent.mode == "multifile"
        source = Path(str(meta.path)).absolute()
        if not source.exists():
            raise RouteHold("Payload is missing.")
        entries = torrent_file_entries(torrent)
        if not entries:
            raise RouteHold("Torrent has no files.")
        root = source if source.is_dir() else source.parent
        resolved_root = root.resolve()
        files: list[tuple[Path, str, int]] = []
        for name, size in entries:
            if PureWindowsPath(name).anchor or "\\" in name or ".." in PurePosixPath(name).parts:
                raise RouteHold("Unsafe torrent file path.")
            local = root.joinpath(*PurePosixPath(name).parts[1:]) if multi else Path(single_file_content_path(str(source), torrent.name, True, meta.filelist)).absolute()
            if (source.is_file() and local != source) or not local.resolve().is_relative_to(resolved_root) or not local.is_file() or local.stat().st_size != size:
                raise RouteHold("Missing or mismatched payload file. Check the source path and layout.")
            files.append((local, name, size))
        return cls(root, files, multi)

    def placement(self, client: dict[str, Any]) -> tuple[str, str]:
        first, name, _ = self.files[0]
        if not self.multi:
            if first.name != name:
                raise RouteHold("A renamed file requires an explicit link policy.")
            return mapped(first.parent, client), "Original"
        if self.root.name == name.split("/")[0] and client.get("content_layout") != "NoSubfolder":
            try:
                return mapped(self.root.parent, client), "Original"
            except OutsideMapping:
                pass
        return mapped(self.root, client), "NoSubfolder"

    def paths(self, client: dict[str, Any]) -> dict[str, int]:
        return {clean(mapped(local, client)): size for local, _, size in self.files}

    def verify_cross(self, torrent: Torrent) -> None:
        """An external tracker can supply a different release of the same size."""
        try:
            if torrent.verify(self.root if self.multi else self.files[0][0], threads=2):
                return
        except TorfError:
            pass
        raise RouteHold("Cross-seed pieces do not match the local payload.")

    def link_directory(self, client: dict[str, Any], tracker: str, folder: str) -> Path:
        hard = client["linking"] == "hardlink"
        roots = coerce_str_list(client.get("linked_folder"))
        base = next((Path(p) for p in roots if Path(p).is_dir() and (not hard or Path(p).stat().st_dev == self.root.stat().st_dev)), None)
        if not base:
            raise RouteHold("No suitable link directory. Copy fallback is disabled.")
        return tracker_directory(base, folder, tracker)

    async def links(self, dest: Path, hard: bool) -> None:
        base = dest.parent
        for src, name, _ in self.files:
            path = dest / name
            if not path.parent.resolve().is_relative_to(base.resolve()) or ((path.exists() or path.is_symlink()) and not path.samefile(src)):
                raise RouteHold("Existing link conflicts with the payload.")
        for src, name, _ in self.files:
            path = dest / name
            if not await async_link_directory(src, path, use_hardlink=hard) or not path.samefile(src):
                raise RouteHold("Could not link the verified payload.")


def complete(row: dict[str, Any]) -> bool:
    return (
        row.get("state") in {"stoppedUP", "pausedUP", "uploading", "stalledUP", "queuedUP", "forcedUP"}
        and float(row.get("progress", 0)) == 1
        and row.get("amount_left", 0) == 0
    )


def actual_paths(row: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, int]:
    return {clean(f"{row['save_path']}/{file['name']}"): file["size"] for file in files if file.get("progress") == 1}


async def owners(target: Target, rows: list[dict[str, Any]], payload: Payload, client: dict[str, Any], torrent: Torrent) -> list[Source]:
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
        files = await target.files(row["hash"])
        if not expected.items() <= actual_paths(row, files).items():
            continue
        same_pieces = False
        if target.native:
            # Export requires Torrents write. Check the source hashes when both
            # manifests describe the same byte stream and piece boundaries.
            result = await target.native.request(f"{target.root}/{row['hash']}/export")
            original = Torrent.read_stream(result.content)
            if original.infohash != row["hash"].lower():
                raise RouteHold("Qui exported a different source torrent.")
            if original.piece_size == torrent.piece_size and torrent_file_entries(original) == torrent_file_entries(torrent):
                if original.hashes != torrent.hashes:
                    raise RouteHold("The source and upload have conflicting piece hashes.")
                same_pieces = True
        tags: list[str] | str = row.get("tags") or []
        if isinstance(tags, str):
            tags = tags.split(",")
        sources.append(Source(target.name, frozenset(tag.strip() for tag in tags), row.get("category", ""), same_pieces))
    return sources


async def verify_add(target: Target, torrent: Torrent, save: str, layout: str, cross: bool, *, existing: bool) -> None:
    """Never start a missing, checking, relocated or incomplete torrent."""
    requested_check = False
    for _ in range(120):
        rows = await target.inventory(torrent.infohash)
        if rows:
            row = rows[0]
            state = row["state"]
            if clean(row["save_path"]) != clean(save) or row.get("auto_tmm") or state in UNUSABLE_STATES:
                raise RouteHold("Client reported a different save path, automatic management or missing data.")
            if complete(row):
                files = await target.files(torrent.infohash)
                expected = torrent_file_entries(torrent)
                multi = torrent.mode == "multifile"
                if match_content_layout(expected, multi, files) != ("", layout) or len(files) != len(expected):
                    raise RouteHold("Actual client layout differs from the verified payload.")
                if not cross and not existing and state in {"stoppedUP", "pausedUP"}:
                    await target.action(torrent.infohash, recheck=False)
                return
            if existing:
                raise RouteHold("This hash already exists but is not verified complete. Check it in the client.")
            if state in {"stoppedDL", "pausedDL"} and not requested_check:
                await target.action(torrent.infohash, recheck=True)
                requested_check = True
        await asyncio.sleep(1)
    raise RouteHold("Verification is still pending. Check the stopped torrent in the client.")
