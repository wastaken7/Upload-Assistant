"""Retry the trackers that failed in a finished Web UI upload.

A retry runs ``upload.py`` again for one queue item with ``--trackers``
limited to the failed trackers. The release keeps its ``tmp/<name>`` folder,
so the new run reuses the screenshots, hosted image links and reviewed
description prepared by the first one.
"""

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from web_ui import paths as paths_mod

# Options replaced by the retry's own tracker list, with the value they take.
_TRACKER_OPTIONS = frozenset({"-tk", "--trackers", "-rtk", "--trackers-remove", "-tpc", "--trackers-pass"})
# Options that would discard the prepared data or wait for a scheduled time.
_DROPPED_OPTIONS_WITH_VALUE = frozenset({"--upload-at"})
_DROPPED_FLAGS = frozenset({"-dtmp", "--delete-tmp", "-dm", "--delete-meta", "-cleanup", "--cleanup"})
# Options that turn the path into a list of releases; a retry cannot map them to one item.
_MULTI_ITEM_OPTIONS = frozenset({"--queue", "-su", "--site-upload", "--unit3d", "-sc", "--site-check"})
# Replaced by the Anonymous choice confirmed in the Web UI.
_ANON_FLAGS = frozenset({"-a", "--anon"})
# Options whose value must not reach logs or the session's event stream.
_SECRET_OPTIONS = frozenset({"--archive-password"})


def _option_name(arg: str) -> str:
    return arg.split("=", 1)[0] if arg.startswith("-") else ""


def is_retryable_args(args: Sequence[str]) -> bool:
    """Return whether a run with these arguments uploads exactly the listed paths."""
    return not any(_option_name(arg) in _MULTI_ITEM_OPTIONS for arg in args)


def strip_retry_args(args: Sequence[str], *, drop_anon: bool = False) -> list[str]:
    """Drop tracker selection and options that would discard prepared data."""
    kept: list[str] = []
    skip_value = False
    for arg in args:
        if skip_value:
            skip_value = False
            continue
        name = _option_name(arg)
        if name in _TRACKER_OPTIONS or name in _DROPPED_OPTIONS_WITH_VALUE:
            # "--trackers BLU" takes the next argument; "--trackers=BLU" does not.
            skip_value = "=" not in arg
            continue
        if name in _DROPPED_FLAGS or (drop_anon and name in _ANON_FLAGS):
            continue
        kept.append(arg)
    return kept


def execution_items(validated_path: str) -> list[tuple[str, list[str]]]:
    """Return (path, item arguments) for each item of an execution, in queue order."""
    if not paths_mod._is_generated_queue(validated_path):
        return [(validated_path, [])]
    items: list[tuple[str, list[str]]] = []
    for line in Path(validated_path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            path, *item_args = shlex.split(line)
            items.append((path, item_args))
    return items


def retry_arguments(run_args: Sequence[str], item_args: Sequence[str], trackers: Sequence[str], *, anon: bool | None = None) -> list[str]:
    """Build the retry's arguments: the run's, then the item's (which override them), then the trackers.

    ``anon`` is the Anonymous choice confirmed in the Web UI; it replaces the
    original flag. The retried trackers already passed their checks once, so
    one passing tracker is enough to upload.
    """
    drop_anon = anon is not None
    args = [*strip_retry_args(run_args, drop_anon=drop_anon), *strip_retry_args(item_args, drop_anon=drop_anon)]
    if anon:
        args.append("--anon")
    return [*args, "--trackers", ",".join(trackers), "--trackers-pass", "1"]


def record_gui_event(process_state: dict[str, object], event: Mapping[str, object]) -> None:
    """Remember what a retry needs from a GUI event: each item's name and options, and each tracker's latest result."""
    kind = event.get("kind")
    if kind == "item":
        index, total, name = event.get("index"), event.get("total"), event.get("name")
        if not isinstance(index, int) or not isinstance(name, str):
            return
        items = cast(dict[int, dict[str, object]], process_state.setdefault("retry_item_info", {}))
        info = items.setdefault(index, {})
        info["name"] = name
        info["total"] = total if isinstance(total, int) else 0
        run_options = event.get("run_options")
        if isinstance(run_options, Mapping):
            anon = cast(Mapping[str, object], run_options).get("anon")
            if isinstance(anon, bool):
                info["anon"] = anon
        return
    if kind != "tracker":
        return
    tracker, status, item = event.get("tracker"), event.get("status"), event.get("item", 1)
    if not isinstance(tracker, str) or not isinstance(status, str) or not isinstance(item, int):
        return
    results = cast(dict[tuple[int, str], tuple[str, bool]], process_state.setdefault("tracker_results", {}))
    key = (item, tracker.upper())
    previous_status, previous_accepted = results.get(key, ("", False))
    if status == "pending" and previous_status not in ("", "pending") and not event.get("workflow_state"):
        # A retry reports its trackers as pending again; keep the last terminal
        # result so an interrupted retry leaves the tracker retryable.
        return
    # A torrent ID or link on a failed result means the site accepted the upload
    # before a later step (e.g. downloading its .torrent) failed; a final
    # snapshot of the same failure may not carry them again.
    # AnimeZ only emits workflow states from the first write onwards. Keep
    # that evidence across pending events, final snapshots and replay.
    uncertain = tracker.upper() == "ANIMEZ" and bool(event.get("workflow_state"))
    accepted = bool(uncertain or event.get("torrent_id") or event.get("link")) or previous_accepted
    results[key] = (status, accepted)


def failed_trackers(process_state: Mapping[str, object], item: int) -> set[str]:
    """Return the trackers whose upload failed for this item (not skipped, dupes, banned or accepted by the site)."""
    results = cast(Mapping[tuple[int, str], tuple[str, bool]], process_state.get("tracker_results") or {})
    return {tracker for (result_item, tracker), (status, accepted) in results.items() if result_item == item and status == "failed" and not accepted}


def resolve_item(process_state: Mapping[str, object], item: int) -> tuple[str, list[str], int, bool | None] | None:
    """Return (path, item arguments, reported total, confirmed anonymous) of a reported item, or None.

    The uploader numbers the items it processes, which differs from the queue
    order when a resumed queue skips finished items, so the item is matched by
    the release name it reported. None when no single retryable release matches.
    """
    from src import webui_events

    info = cast(Mapping[int, Mapping[str, object]], process_state.get("retry_item_info") or {}).get(item)
    if not info:
        return None
    name = info.get("name")
    items = cast(list[tuple[str, list[str]]], process_state.get("retry_items") or [])
    matches = [(path, args) for path, args in items if webui_events.item_name(path) == name]
    if len(matches) != 1:
        return None
    path, item_args = matches[0]
    if not is_retryable_args(item_args):
        return None
    total, anon = info.get("total"), info.get("anon")
    return path, list(item_args), total if isinstance(total, int) and total >= item else item, anon if isinstance(anon, bool) else None


def redact_command(command: Sequence[str]) -> str:
    """Render a command for logs and the event stream without secret option values."""
    from src.cogs.redaction import Redaction
    from src.usenetcreate import _redact_command

    return str(Redaction.redact_value(_redact_command(list(command), _SECRET_OPTIONS)))


def supported_tracker_names() -> set[str]:
    """Return the tracker codes Upload Assistant can upload to."""
    from src.trackersetup import tracker_class_map

    return {str(name).upper() for name in tracker_class_map}
