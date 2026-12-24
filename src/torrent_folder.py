# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Torrents with a top-level folder around a single file."""

import os
from pathlib import Path

from torf import Torrent

from src.meta import Meta
from src.torrent_manifest import TorrentManifest


def folder_name(meta: Meta, file_name: str) -> str:
    """The release folder when the file sits directly in it, otherwise the file's name without its extension."""
    release = Path(str(meta.path or ""))
    files = [Path(file) for file in meta.filelist or ()]
    if meta.isdir and release.name and len(files) == 1 and files[0].parent == release and files[0].name == file_name:
        return release.name
    return Path(file_name).stem


def select_folder_variant(meta: Meta, tracker: str, current: Path) -> Path | None:
    """Select ``current`` for ``tracker`` with a top-level folder; a single-file torrent is wrapped without rehashing."""
    torrent = Torrent.read(current)
    if torrent.mode == "multifile":
        return current
    info = torrent.metainfo["info"]
    file_name = str(info["name"])
    info["files"] = [{"length": info.pop("length"), "path": [file_name]}]
    info["name"] = folder_name(meta, file_name)
    manifest = TorrentManifest(meta.base_dir, meta.uuid)
    staging = manifest.root / f"BASE_FOLDER_{tracker.upper()}.torrent"
    torrent.write(staging, overwrite=True)
    try:
        entry = manifest.register(staging, "base_folder", "generated")
    finally:
        staging.unlink(missing_ok=True)
    selected = manifest.select(tracker, "base_folder", preferred=[manifest.entry_path(entry)])
    return manifest.entry_path(selected) if selected is not None else None


def wrapped_release_file(torrent: Torrent, filelist: list[str]) -> Path | None:
    """The one local file that a folder-wrapped single-file torrent holds, or None for any other torrent."""
    if torrent.mode != "multifile" or len(filelist) != 1:
        return None
    files = list(torrent.files)
    local = Path(filelist[0])
    if len(files) != 1 or Path(str(files[0])).parts[1:] != (local.name,) or not local.is_file():
        return None
    return local


def _existing_target(target: Path, file: Path) -> Path:
    if target.exists() and target.samefile(file):
        return target
    raise FileExistsError(f"{target} already exists and is a different file")


def link_into_folder(file: Path, folder: str) -> Path:
    """Hard link ``file`` into ``folder`` beside it, or symlink it when a hard link fails."""
    target = file.parent / folder / file.name
    if target.exists():
        return _existing_target(target, file)
    target.parent.mkdir(exist_ok=True)
    try:
        os.link(file, target)
    except FileExistsError:
        return _existing_target(target, file)
    except OSError:
        try:
            target.symlink_to(os.path.relpath(file.resolve(), target.parent.resolve()))
        except FileExistsError:
            return _existing_target(target, file)
    return target
