"""Continue a journaled normal upload after tracker submission has succeeded."""

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from torf import TorfError, Torrent

from src.meta import Meta
from src.meta_file import write_meta_file
from src.temp_paths import release_temp_dir
from src.torrent_clients.injection import inject
from src.torrent_clients.qbittorrent import QbittorrentClientMixin
from src.torrent_clients.qui import RouteHold


def _load_release(base_dir: str, path: Path, tracker: str, validated_target: Path | None = None, lexical_path: Path | str | None = None) -> tuple[Meta, Torrent]:
    try:
        target = path.resolve(strict=True)
        if validated_target is not None and target != validated_target:
            raise RouteHold("The selected release path changed after validation.")
        if not target.name:
            raise RouteHold("Select the original release path.")
        # Record lookup uses the lexical basename first: queue processing and
        # WebUI validation may have resolved `path` to the link target, whose
        # basename differs from the alias the saved record was stored under.
        # Try the lexical spelling, then the supplied spelling, then the
        # resolved target; the first existing record wins and the identity
        # checks below still gate it (never fall through to another record).
        candidate_names: list[str] = []
        for raw_name in (
            Path(lexical_path).name if lexical_path else "",
            path.name,
            target.name,
        ):
            if raw_name not in ("", "..") and raw_name not in candidate_names:
                candidate_names.append(raw_name)
        folder = release_temp_dir(base_dir, candidate_names[0])
        for candidate in candidate_names[1:]:
            try:
                (folder / "meta.json").lstat()
            except FileNotFoundError:
                folder = release_temp_dir(base_dir, candidate)
            else:
                break
        saved: dict[str, Any] = json.loads((folder / "meta.json").read_bytes())
        original = Path(saved["path"])
        if saved.get("uuid") != original.name or Path(original.name) != Path(folder.name) or original.resolve(strict=True) != target:
            raise RouteHold("The saved release does not match the selected path.")
        status = saved.get("tracker_status", {}).get(tracker, {})
        if saved.get("debug") or status.get("upload_success") is not True or status.get("skip_client_injection"):
            raise RouteHold("No successful upload eligible for client recovery on that tracker.")
        # Restore only the original routing inputs, never queue or upload options.
        meta = Meta(
            base_dir=base_dir,
            # Routing fingerprints include the exact saved path, even a leading "./".
            path=saved["path"],
            uuid=original.name,
            category=saved["category"],
            anime=saved.get("anime", False),
            is_sports=saved.get("is_sports", False),
            filelist=saved.get("filelist", []),
            qbit_cat=saved.get("qbit_cat"),
            qbit_tag=saved.get("qbit_tag"),
            tracker_status={tracker: status},
        )
        return meta, Torrent.read(folder / f"[{tracker}].torrent")
    except OSError, TorfError, KeyError, AttributeError, TypeError, ValueError, OverflowError:
        raise RouteHold("Cannot load the saved release metadata and tracker torrent. Check the original tmp directory.") from None


async def retry_injection(
    args: Meta, clients: QbittorrentClientMixin, trackers: Mapping[str, Any], *, validated_target: Path | None = None, lexical_path: Path | str | None = None
) -> None:
    tracker = Meta.canonical_tracker_name((args.retry_injection or "").strip())
    tracker_class = trackers.get(tracker)
    if not tracker_class or getattr(tracker_class, "is_usenet", False):
        raise RouteHold("Specify one torrent tracker for --retry-injection.")
    if not clients.config.get("TORRENT_ROUTING", {}).get("enabled"):
        raise RouteHold("Enable routing to recover a pending client add.")
    requested = args.requested_clients() or []
    if not args.path or args.debug or args.no_seed or args.client_disabled() or len(requested) > 1:
        raise RouteHold("Recovery requires one release and at most one enabled client, without debug or --no-seed.")
    meta, torrent = await asyncio.to_thread(_load_release, args.base_dir, Path(args.path), tracker, validated_target, lexical_path)

    async def release(verified: Meta) -> bool | None:
        result = await tracker_class(config=clients.config).after_client_add(verified)
        if result is not False:
            await write_meta_file(verified, recovered_tracker=tracker)
        return result

    pending_release = meta.tracker_status[tracker].get("release_pending")
    if pending_release and not hasattr(tracker_class, "after_client_add"):
        raise RouteHold("The tracker cannot confirm the pending release. Check it manually.")
    await inject(
        clients,
        meta,
        tracker,
        False,
        torrent,
        requested[0] if requested else None,
        pending_only=True,
        after_client_add=release if pending_release else None,
    )
