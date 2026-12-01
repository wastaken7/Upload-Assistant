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


def _option_name(arg: str) -> str:
    return arg.split("=", 1)[0] if arg.startswith("-") else ""


def is_retryable_args(args: Sequence[str]) -> bool:
    """Return whether a run with these arguments uploads exactly the listed paths."""
    return not any(_option_name(arg) in _MULTI_ITEM_OPTIONS for arg in args)


def strip_retry_args(args: Sequence[str]) -> list[str]:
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
        if name in _DROPPED_FLAGS:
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


def retry_arguments(run_args: Sequence[str], item_args: Sequence[str], trackers: Sequence[str]) -> list[str]:
    """Build the retry's arguments: the run's, then the item's (which override them), then the trackers."""
    return [*strip_retry_args(run_args), *strip_retry_args(item_args), "--trackers", ",".join(trackers)]


def record_tracker_result(process_state: dict[str, object], event: Mapping[str, object]) -> None:
    """Remember the latest result of each tracker per queue item from a GUI event."""
    if event.get("kind") != "tracker":
        return
    tracker, status, item = event.get("tracker"), event.get("status"), event.get("item", 1)
    if not isinstance(tracker, str) or not isinstance(status, str) or not isinstance(item, int):
        return
    results = cast(dict[tuple[int, str], str], process_state.setdefault("tracker_results", {}))
    results[(item, tracker.upper())] = status


def failed_trackers(process_state: Mapping[str, object], item: int) -> set[str]:
    """Return the trackers whose upload failed for this item (not skipped, dupes or banned)."""
    results = cast(Mapping[tuple[int, str], str], process_state.get("tracker_results") or {})
    return {tracker for (result_item, tracker), status in results.items() if result_item == item and status == "failed"}


def supported_tracker_names() -> set[str]:
    """Return the tracker codes Upload Assistant can upload to."""
    from src.trackersetup import tracker_class_map

    return {str(name).upper() for name in tracker_class_map}
