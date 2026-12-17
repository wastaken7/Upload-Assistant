"""Local screenshot-review operations used by the Web UI.

The review state is deliberately kept next to the execution metadata.  This
makes changes made while Upload-Assistant is waiting for confirmation survive
the later screenshot/upload stages without exposing arbitrary local files.
"""

import asyncio
import json
import os
import re
import secrets
import threading
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeIs, cast

from src.meta import Meta
from src.screenshot_manifest import capture_pages, forget_file, group_for, set_page
from src.screenshot_manifest import files as manifest_files
from src.screenshot_manifest import register as register_screenshots
from src.takescreens import (
    capture_ebook_page,
    capture_screenshot,
    determine_tonemapping,
    disc_screenshots,
    get_frame_info,
    is_xxx_contact_sheet,
    regenerate_xxx_contact_sheet,
    screenshot_par_scale_factors,
)

_review_locks: dict[str, threading.Lock] = {}
_review_locks_guard = threading.Lock()


def _is_str_dict(val: object) -> TypeIs[dict[str, object]]:
    return isinstance(val, dict)


def _is_any_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


@dataclass(frozen=True)
class ReviewedScreenshot:
    id: str
    path: Path | None
    index: int
    source: str = "local"
    remote_image: dict[str, object] | None = None
    group: str = "main"


def _lock_for(temp_dir: Path) -> threading.Lock:
    key = str(temp_dir.resolve()).casefold()
    with _review_locks_guard:
        return _review_locks.setdefault(key, threading.Lock())


def _review_file(temp_dir: Path) -> Path:
    return temp_dir / "screenshot_review.json"


def _load_review(temp_dir: Path) -> dict[str, object]:
    try:
        payload = json.loads(_review_file(temp_dir).read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return {}
    return payload if _is_str_dict(payload) else {}


def _save_review(temp_dir: Path, review: Mapping[str, object]) -> None:
    output = _review_file(temp_dir)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(dict(review), indent=2), encoding="utf-8")
    temporary.replace(output)


def _local_id(temp_dir: Path, path: Path) -> str:
    """Return a stable opaque ID for a local screenshot."""
    return f"local-{uuid.uuid5(uuid.NAMESPACE_URL, f'{temp_dir.resolve().as_uri()}/{path.name.casefold()}').hex}"


def list_screenshots(temp_dir: Path, meta_data: Mapping[str, object]) -> list[ReviewedScreenshot]:
    """List local video frames for this execution.

    Menu captures live in ``menu_screenshots`` and are intentionally not read
    here.  Disc video frames do live in ``screenshots`` and are reviewable.
    """
    excluded = excluded_screenshot_sources(temp_dir, _remote_images(meta_data))
    candidates: list[ReviewedScreenshot] = []
    for index, path in enumerate(manifest_files(temp_dir.parent.parent, temp_dir.name)):
        if path.name in excluded or path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue
        group = group_for(temp_dir.parent.parent, temp_dir.name, path)
        if group != "main" and not group.startswith(("FILE_", "PLAYLIST_")):
            continue
        candidates.append(ReviewedScreenshot(id=_local_id(temp_dir, path), path=path, index=index, group=group))
    return candidates


def list_review_items(temp_dir: Path, meta_data: Mapping[str, object]) -> list[ReviewedScreenshot]:
    """Return local frames plus remotely hosted frames retained for this run."""
    remote_images = _remote_images(meta_data)
    review = _load_review(temp_dir)
    raw_replacements = review.get("remote_replacements")
    replacements: dict[str, object] = raw_replacements if _is_str_dict(raw_replacements) else {}
    raw_additions = review.get("remote_additions")
    additions: list[object] = raw_additions if _is_any_list(raw_additions) else []
    if not remote_images:
        return list_screenshots(temp_dir, meta_data)

    discarded = _discarded_urls(review)
    items: list[ReviewedScreenshot] = []
    for index, image in enumerate(remote_images):
        # IDs stay positional on the unpruned list, so discarded images are skipped rather than removed.
        if _remote_key(image) in discarded:
            continue
        item_id = f"remote-{index}"
        local_name = replacements.get(item_id)
        local_path = temp_dir / "screenshots" / local_name if isinstance(local_name, str) else None
        if local_path is not None and not local_path.is_file():
            local_path = None
        items.append(ReviewedScreenshot(item_id, local_path, index, "replacement" if local_path else "remote", image))
    for offset, value in enumerate(additions):
        if not _is_str_dict(value):
            continue
        item_id = _string(value.get("id"))
        filename = _string(value.get("file"))
        path = temp_dir / "screenshots" / filename if filename else None
        if item_id and path is not None and path.is_file():
            items.append(ReviewedScreenshot(item_id, path, len(remote_images) + offset, "addition"))
    # Keep local disc/playlist frames visible alongside hosted images.
    if _string(meta_data.get("is_disc")):
        staged_names = {str(name) for name in replacements.values()} | {_string(value.get("file")) for value in additions if _is_str_dict(value)}
        staged_names.discard("")
        for local in list_screenshots(temp_dir, meta_data):
            if local.path is not None and local.path.name in staged_names:
                continue
            items.append(ReviewedScreenshot(local.id, local.path, len(items), "local", group=local.group))
    return items


def target_count(temp_dir: Path, fallback: int, allow_empty: bool = False) -> int:
    """Return the user-reviewed screenshot target, if one exists.

    Deleting every reviewed frame must not leave a video upload with no
    screenshots to host, so a zero target falls back to the configured count
    unless the release may legitimately have none (books).
    """
    value = _load_review(temp_dir).get("target_count")
    if not isinstance(value, (int, float, str)):
        return fallback
    try:
        count = max(0, int(value))
    except TypeError, ValueError:
        return fallback
    return count if count > 0 or allow_empty else fallback


def group_target_count(temp_dir: Path, group: str, fallback: int) -> int:
    """Return the reviewed screenshot count of an additional disc or playlist group.

    Zero is kept: deleting every frame of an extra disc means it gets none.
    """
    targets = _load_review(temp_dir).get("group_targets")
    value = targets.get(group) if _is_str_dict(targets) else None
    if not isinstance(value, (int, float, str)):
        return fallback
    try:
        return max(0, int(value))
    except TypeError, ValueError:
        return fallback


def _record_group_target(temp_dir: Path, review: dict[str, object], group: str) -> None:
    """Remember the reviewed count of a group so later captures do not refill it."""
    count = len(manifest_files(temp_dir.parent.parent, temp_dir.name, group))
    if group == "main":
        review["target_count"] = count
        return
    targets = review.get("group_targets")
    group_targets = cast(dict[str, object], targets) if _is_str_dict(targets) else {}
    group_targets[group] = count
    review["group_targets"] = group_targets


def image_version(temp_dir: Path, screenshot_id: str, fallback: int) -> int:
    """Return a monotonic cache-busting version for a reviewed image."""
    generations = _load_review(temp_dir).get("generations")
    if _is_str_dict(generations):
        try:
            val = generations.get(screenshot_id)
            if val is not None:
                return int(str(val))
        except TypeError, ValueError:
            pass
    return fallback


def delete_screenshot(temp_dir: Path, meta_data: Mapping[str, object], screenshot_id: str) -> list[ReviewedScreenshot]:
    """Delete a local frame, or discard a hosted image or pending remote addition."""
    with _lock_for(temp_dir):
        if re.fullmatch(r"remote-\d+", screenshot_id):
            _discard_remote_image(temp_dir, meta_data, screenshot_id)
            return list_review_items(temp_dir, meta_data)
        if screenshot_id.startswith("remote-add-"):
            review = _load_review(temp_dir)
            additions = review.get("remote_additions")
            if not _is_any_list(additions):
                raise FileNotFoundError("Pending screenshot addition not found")
            addition_index = next((index for index, value in enumerate(additions) if _is_str_dict(value) and _string(value.get("id")) == screenshot_id), None)
            if addition_index is None:
                raise FileNotFoundError("Pending screenshot addition not found")
            addition = additions.pop(addition_index)
            filename = _string(addition.get("file")) if _is_str_dict(addition) else ""
            addition_file = temp_dir / "screenshots" / filename
            if addition_file.is_file():
                addition_file.unlink()
            forget_file(temp_dir.parent.parent, temp_dir.name, addition_file)
            for key in ("replacement_times", "generations"):
                values = review.get(key)
                if _is_str_dict(values):
                    values.pop(screenshot_id, None)
                    if not values:
                        review.pop(key, None)
            if additions:
                review["remote_additions"] = additions
            else:
                review.pop("remote_additions", None)
            _save_review(temp_dir, review)
            return list_review_items(temp_dir, meta_data)

        items = list_screenshots(temp_dir, meta_data)
        target = _find_item(items, screenshot_id)
        if target.path is None:
            raise FileNotFoundError("Screenshot not found")
        target.path.unlink()
        forget_file(temp_dir.parent.parent, temp_dir.name, target.path)

        remaining = list_screenshots(temp_dir, meta_data)
        review = _load_review(temp_dir)
        _record_group_target(temp_dir, review, target.group)
        _save_review(temp_dir, review)
        return remaining


async def add_screenshot(temp_dir: Path, meta_data: Mapping[str, object], group: str = "main") -> ReviewedScreenshot:
    """Capture one additional FFmpeg frame without replacing the reviewed set."""
    with _lock_for(temp_dir):
        if _is_book(meta_data):
            return await _add_book_page(temp_dir, meta_data)
        if _string(meta_data.get("is_disc")):
            captured = await _capture_disc_review_frame(temp_dir, meta_data, group=group)
            remote_images = _remote_images(meta_data)
            if not remote_images:
                review = _load_review(temp_dir)
                _record_group_target(temp_dir, review, group)
                _save_review(temp_dir, review)
                return captured
            if captured.path is None:
                raise RuntimeError("Disc capture did not produce a screenshot")
            _unregister_staged_frame(temp_dir, captured.path)
            review = _load_review(temp_dir)
            raw_additions = review.get("remote_additions")
            additions: list[Any] = raw_additions if _is_any_list(raw_additions) else []
            item_id = f"remote-add-{uuid.uuid4().hex}"
            additions.append({"id": item_id, "file": captured.path.name})
            review["remote_additions"] = additions
            _save_review(temp_dir, review)
            return ReviewedScreenshot(item_id, captured.path, len(remote_images) + len(additions) - 1, "addition")
        if _remote_images(meta_data):
            review = _load_review(temp_dir)
            raw_additions = review.get("remote_additions")
            additions = raw_additions if _is_any_list(raw_additions) else []
            item_id = f"remote-add-{uuid.uuid4().hex}"
            filename = f"review-{item_id}.png"
            target = ReviewedScreenshot(item_id, temp_dir / "screenshots" / filename, len(_remote_images(meta_data)) + len(additions), "addition")
            timestamp = await _capture_fresh_frame(temp_dir, meta_data, target)
            additions.append({"id": item_id, "file": filename})
            review["remote_additions"] = additions
            _record_capture(temp_dir, item_id, len(_remote_images(meta_data)) + len(additions), timestamp, review)
            return target
        items = [item for item in list_screenshots(temp_dir, meta_data) if item.group == "main"]
        if not items:
            raise FileNotFoundError("Capture the initial screenshots before adding another one")
        index = max(item.index for item in items) + 1
        target_path = temp_dir / "screenshots" / f"review-{uuid.uuid4().hex}.png"
        target = ReviewedScreenshot(id=_local_id(temp_dir, target_path), path=target_path, index=index)
        timestamp = await _capture_fresh_frame(temp_dir, meta_data, target)
        registered = register_screenshots(temp_dir.parent.parent, temp_dir.name, [target_path], "main", timestamps={str(target_path): timestamp})
        target = ReviewedScreenshot(id=_local_id(temp_dir, registered[0]), path=registered[0], index=index)
        _record_capture(temp_dir, target.id, len(items) + 1, timestamp)
        return target


async def replace_screenshot(temp_dir: Path, meta_data: Mapping[str, object], screenshot_id: str) -> ReviewedScreenshot:
    """Capture a new frame atomically at a fresh random point in the source."""
    with _lock_for(temp_dir):
        if _is_book(meta_data):
            return await _replace_book_page(temp_dir, meta_data, screenshot_id)
        if _string(meta_data.get("is_disc")):
            if screenshot_id.startswith("remote-"):
                remote_images = _remote_images(meta_data)
                match = re.fullmatch(r"remote-(\d+)", screenshot_id)
                if match is None or int(match.group(1)) >= len(remote_images):
                    raise FileNotFoundError("Screenshot not found")
                captured = await _capture_disc_review_frame(temp_dir, meta_data, group="main")
                if captured.path is None:
                    raise RuntimeError("Disc capture did not produce a screenshot")
                _unregister_staged_frame(temp_dir, captured.path)
                review = _load_review(temp_dir)
                raw_replacements = review.get("remote_replacements")
                replacements: dict[str, Any] = raw_replacements if _is_str_dict(raw_replacements) else {}
                replacements[screenshot_id] = captured.path.name
                review["remote_replacements"] = replacements
                _save_review(temp_dir, review)
                return ReviewedScreenshot(screenshot_id, captured.path, int(match.group(1)), "replacement", remote_images[int(match.group(1))])
            target = _find_item(list_screenshots(temp_dir, meta_data), screenshot_id)
            replacement = await _capture_disc_review_frame(temp_dir, meta_data, target.path, target.group)
            return ReviewedScreenshot(target.id, replacement.path, target.index)
        if screenshot_id.startswith("remote-"):
            remote_images = _remote_images(meta_data)
            match = re.fullmatch(r"remote-(\d+)", screenshot_id)
            if match is None or int(match.group(1)) >= len(remote_images):
                raise FileNotFoundError("Screenshot not found")
            index = int(match.group(1))
            filename = f"review-{screenshot_id}.png"
            target = ReviewedScreenshot(screenshot_id, temp_dir / "screenshots" / filename, index, "replacement", remote_images[index])
            timestamp = await _capture_fresh_frame(temp_dir, meta_data, target)
            review = _load_review(temp_dir)
            raw_replacements = review.get("remote_replacements")
            replacements = raw_replacements if _is_str_dict(raw_replacements) else {}
            replacements[screenshot_id] = filename
            review["remote_replacements"] = replacements
            _record_capture(temp_dir, screenshot_id, len(remote_images), timestamp, review)
            return target
        items = list_screenshots(temp_dir, meta_data)
        target = _find_item(items, screenshot_id)
        if target.path is not None and is_xxx_contact_sheet(temp_dir.parent.parent, temp_dir.name, target.path):
            # A contact sheet is replaced by a new sheet of the same video, not by a single frame.
            sheet = await regenerate_xxx_contact_sheet(str(temp_dir.parent.parent), temp_dir.name, target.path, Meta(dict(meta_data)))
            if sheet is None:
                raise FileNotFoundError("Screenshot not found")
            sheet_id = _local_id(temp_dir, sheet)
            _record_capture(temp_dir, sheet_id, len(items), None)
            return ReviewedScreenshot(sheet_id, sheet, target.index, group=target.group)
        timestamp = await _capture_fresh_frame(temp_dir, meta_data, target)
        _record_capture(temp_dir, screenshot_id, len(items), timestamp)
        return target


def undo_remote_replacement(temp_dir: Path, screenshot_id: str) -> None:
    """Discard a pending replacement and restore the original remote image."""
    with _lock_for(temp_dir):
        if re.fullmatch(r"remote-\d+", screenshot_id) is None:
            raise ValueError("Only remote replacements can be undone")
        review = _load_review(temp_dir)
        if not _drop_remote_replacement(temp_dir, review, screenshot_id):
            raise FileNotFoundError("No pending replacement found")
        _save_review(temp_dir, review)


def _unregister_staged_frame(temp_dir: Path, path: Path) -> None:
    """Keep a staged hosted-image frame out of the main screenshots.

    The disc pipeline registers its capture, but a frame staged for a hosted
    image is uploaded only through the review; left registered, the main
    upload would also host it when discards leave the list below the cutoff.
    """
    forget_file(temp_dir.parent.parent, temp_dir.name, path)


def _drop_remote_replacement(temp_dir: Path, review: dict[str, object], screenshot_id: str) -> bool:
    """Remove a pending replacement frame from ``review``; return whether one existed."""
    raw_replacements = review.get("remote_replacements")
    if not _is_str_dict(raw_replacements):
        return False
    replacements = dict(raw_replacements)
    filename = replacements.pop(screenshot_id, None)
    if not isinstance(filename, str):
        return False
    replacement_file = temp_dir / "screenshots" / filename
    if replacement_file.is_file():
        replacement_file.unlink()
    forget_file(temp_dir.parent.parent, temp_dir.name, replacement_file)
    if replacements:
        review["remote_replacements"] = replacements
    else:
        review.pop("remote_replacements", None)
    return True


def _discard_remote_image(temp_dir: Path, meta_data: Mapping[str, object], screenshot_id: str) -> None:
    """Drop a hosted image, and any pending replacement for it, from this run."""
    remote_images = _remote_images(meta_data)
    index = int(screenshot_id.removeprefix("remote-"))
    if index >= len(remote_images):
        raise FileNotFoundError("Screenshot not found")
    review = _load_review(temp_dir)
    image = remote_images[index]
    review["discarded_remote_urls"] = sorted(_discarded_urls(review) | {_remote_key(image)})
    _snapshot_main_captures(temp_dir, review)
    _remember_excluded_sources(review, {_string(image.get("source_file"))})
    _drop_remote_replacement(temp_dir, review, screenshot_id)
    for key in ("replacement_times", "generations"):
        raw_values = review.get(key)
        if _is_str_dict(raw_values):
            values = dict(raw_values)
            values.pop(screenshot_id, None)
            if values:
                review[key] = values
            else:
                review.pop(key, None)
    _save_review(temp_dir, review)


async def _capture_fresh_frame(temp_dir: Path, meta_data: Mapping[str, object], target: ReviewedScreenshot) -> float:
    """Write a random frame through a staged file, then atomically publish it."""
    meta = Meta(dict(meta_data))
    source = _source_video(meta)
    width, height, w_sar, h_sar, duration, frame_rate = _video_properties(temp_dir)
    lower = max(1.0, duration * 0.10)
    upper = max(lower + 1.0, duration * 0.85)
    timestamp = lower + (upper - lower) * (secrets.randbelow(1_000_000) / 1_000_000)
    meta.frame_rate = frame_rate
    if meta.frame_overlay:
        meta.frame_info_map = {str(timestamp): await get_frame_info(source, timestamp, meta)}

    if target.path is None:
        raise ValueError("Target path cannot be None")
    staged = target.path.with_name(f".{target.path.stem}.capture-{secrets.token_hex(4)}.png")
    hdr_tonemap = await determine_tonemapping(w_sar, h_sar, width, height, source, str(timestamp), str(staged), "verbose" if meta.ffdebug else "quiet", meta)
    try:
        result = await capture_screenshot(
            (target.index, source, timestamp, str(staged), width, height, w_sar, h_sar, "verbose" if meta.ffdebug else "quiet", hdr_tonemap, meta)
        )
        if not result or result[1] is None or not staged.is_file():
            raise RuntimeError("FFmpeg did not produce a screenshot")
        staged.replace(target.path)
    finally:
        if staged.exists():
            staged.unlink()
    return timestamp


def _is_book(meta_data: Mapping[str, object]) -> bool:
    return _string(meta_data.get("category")).upper() == "BOOK"


def _source_book(meta: Meta) -> str:
    """Return the same primary book file the prep stage used (the largest one)."""
    candidates = [str(candidate) for candidate in list(meta.filelist or []) if Path(candidate).is_file()]
    if not candidates and meta.path and Path(meta.path).is_file():
        candidates = [str(meta.path)]
    if not candidates:
        raise FileNotFoundError("The source book is no longer available")
    return max(candidates, key=os.path.getsize)


async def _capture_book_page(temp_dir: Path, meta_data: Mapping[str, object], dest_stem: Path, force_suffix: str | None = None) -> tuple[Path, int]:
    """Write a random book page that is not already shown by another screenshot."""
    if _remote_images(meta_data):
        raise ValueError("Book pages cannot be added to hosted images")
    source = _source_book(Meta(dict(meta_data)))
    used = capture_pages(temp_dir.parent.parent, temp_dir.name, "main")
    return await asyncio.to_thread(capture_ebook_page, source, dest_stem, used, force_suffix)


async def _add_book_page(temp_dir: Path, meta_data: Mapping[str, object]) -> ReviewedScreenshot:
    items = [item for item in list_screenshots(temp_dir, meta_data) if item.group == "main"]
    if not items:
        raise FileNotFoundError("Capture the initial screenshots before adding another one")
    index = max(item.index for item in items) + 1
    captured, page = await _capture_book_page(temp_dir, meta_data, temp_dir / "screenshots" / f"review-{uuid.uuid4().hex}")
    registered = register_screenshots(temp_dir.parent.parent, temp_dir.name, [captured], "main", pages={str(captured): page})
    target = ReviewedScreenshot(id=_local_id(temp_dir, registered[0]), path=registered[0], index=index)
    _record_capture(temp_dir, target.id, len(items) + 1, float(page))
    return target


async def _replace_book_page(temp_dir: Path, meta_data: Mapping[str, object], screenshot_id: str) -> ReviewedScreenshot:
    items = list_screenshots(temp_dir, meta_data)
    target = _find_item(items, screenshot_id)
    if target.path is None:
        raise ValueError("Target path cannot be None")
    # Keep the file name (and so the screenshot ID and order) by writing the new page in the same format.
    staged_stem = target.path.with_name(f".{target.path.stem}.capture-{secrets.token_hex(4)}")
    staged, page = await _capture_book_page(temp_dir, meta_data, staged_stem, target.path.suffix.lower())
    try:
        staged.replace(target.path)
    finally:
        if staged.exists():
            staged.unlink()
    set_page(temp_dir.parent.parent, temp_dir.name, target.path, page)
    _record_capture(temp_dir, screenshot_id, len(items), float(page))
    return target


def _record_capture(temp_dir: Path, screenshot_id: str, count: int, timestamp: float | None, review: dict[str, object] | None = None) -> None:
    """Record a new capture; ``timestamp`` is None for images that are not one frame, like contact sheets."""
    review = review if review is not None else _load_review(temp_dir)
    raw_times = review.get("replacement_times")
    timestamps: dict[str, object] = dict(raw_times) if _is_str_dict(raw_times) else {}
    raw_gens = review.get("generations")
    generations: dict[str, object] = dict(raw_gens) if _is_str_dict(raw_gens) else {}
    if timestamp is None:
        timestamps.pop(screenshot_id, None)
    else:
        timestamps[screenshot_id] = round(timestamp, 3)
    raw_gen = generations.get(screenshot_id, 0)
    gen_val = int(raw_gen) if isinstance(raw_gen, (int, str, float)) else 0
    generations[screenshot_id] = gen_val + 1
    review.update({"target_count": count, "replacement_times": timestamps, "generations": generations})
    _save_review(temp_dir, review)


def _find_item(items: list[ReviewedScreenshot], screenshot_id: str) -> ReviewedScreenshot:
    for item in items:
        if item.id == screenshot_id:
            return item
    raise FileNotFoundError("Screenshot not found")


async def _capture_disc_review_frame(temp_dir: Path, meta_data: Mapping[str, object], replace_path: Path | None = None, group: str = "main") -> ReviewedScreenshot:
    """Capture one BDMV frame through the disc pipeline and publish atomically."""
    meta = Meta(dict(meta_data))
    bdinfo = _disc_bdinfo_for_group(meta, group)
    if meta.is_disc != "BDMV" or not isinstance(bdinfo, dict):
        raise ValueError("Interactive disc screenshots currently require BDMV metadata")
    token = uuid.uuid4().hex
    prefix = f"review-{token}"
    generated = await disc_screenshots(meta, prefix, bdinfo, meta.uuid, meta.base_dir, meta.vapoursynth, [], meta.ffdebug, 1, True, False, group)
    if not generated:
        raise RuntimeError("Disc capture did not produce a screenshot")
    source = generated[0]
    if replace_path is not None:
        staged = replace_path.with_name(f".{replace_path.stem}.capture-{token}.png")
        source.replace(staged)
        staged.replace(replace_path)
        forget_file(meta.base_dir, meta.uuid, source)
        return ReviewedScreenshot(_local_id(temp_dir, replace_path), replace_path, 0, group=group)
    index = max((item.index for item in list_screenshots(temp_dir, meta_data)), default=-1) + 1
    return ReviewedScreenshot(_local_id(temp_dir, source), source, index, group=group)


def _disc_bdinfo_for_group(meta: Meta, group: str) -> dict[str, Any] | None:
    if group == "main" or not group.startswith(("PLAYLIST_", "FILE_")):
        return meta.bdinfo if isinstance(meta.bdinfo, dict) else None
    if group.startswith("PLAYLIST_") and meta.discs:
        try:
            disc = meta.discs[0]
            return disc.get(f"bdinfo_{int(group.removeprefix('PLAYLIST_'))}") if isinstance(disc, dict) else None
        except ValueError:
            return None
    if group.startswith("FILE_"):
        try:
            disc = meta.discs[int(group.removeprefix("FILE_"))]
        except IndexError, ValueError:
            return None
        return disc.get("bdinfo") if isinstance(disc, dict) else None
    return None


def staged_remote_uploads(temp_dir: Path, image_list: list[dict[str, Any]]) -> list[tuple[int | None, Path]]:
    """Return replacement/addition files that must be hosted with the normal upload."""
    with _lock_for(temp_dir):
        review = _load_review(temp_dir)
        raw_replacements = review.get("remote_replacements")
        replacements = raw_replacements if _is_str_dict(raw_replacements) else {}
        raw_additions = review.get("remote_additions")
        additions = raw_additions if _is_any_list(raw_additions) else []
        pending: list[tuple[int | None, Path]] = []
        for item_id, filename in replacements.items():
            match = re.fullmatch(r"remote-(\d+)", str(item_id))
            path = temp_dir / "screenshots" / str(filename)
            if match and path.is_file() and int(match.group(1)) < len(image_list):
                pending.append((int(match.group(1)), path))
        for value in additions:
            if _is_str_dict(value):
                path = temp_dir / "screenshots" / _string(value.get("file"))
                if path.is_file():
                    pending.append((None, path))
        return pending


def discard_remote_images(temp_dir: Path, image_list: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[tuple[int | None, Path]]]:
    """Drop hosted images discarded in review and stage the remaining uploads.

    Pending replacements are keyed by their index in the reviewed list, so
    they are remapped onto the kept images here.  Discards are keyed by URL,
    which keeps this safe to repeat when a later run reloads the original list.
    """
    pending = staged_remote_uploads(temp_dir, image_list)
    with _lock_for(temp_dir):
        review = _load_review(temp_dir)
        discarded = _discarded_urls(review)
        removed = {index for index, image in enumerate(image_list) if isinstance(image, Mapping) and _remote_key(image) in discarded}
        # Older reviews only recorded URLs. Keep the local identities before the list is pruned.
        changed = _remember_excluded_sources(review, {_string(image_list[index].get("source_file")) for index in removed})
        if discarded and "main_files_at_discard" not in review:
            # Upgrade a URL-only review before any new frames are captured.
            _snapshot_main_captures(temp_dir, review)
            changed = True
        if changed:
            _save_review(temp_dir, review)
    kept = [index for index in range(len(image_list)) if index not in removed]
    positions = {index: position for position, index in enumerate(kept)}
    remapped = [(None if index is None else positions[index], path) for index, path in pending if index is None or index in positions]
    return [image_list[index] for index in kept], remapped


def apply_staged_remote_uploads(
    temp_dir: Path, image_list: list[dict[str, Any]], uploaded: list[dict[str, Any]], pending: list[tuple[int | None, Path]]
) -> list[dict[str, Any]]:
    """Replace remote entries and append additions after their local files are hosted."""
    if len(uploaded) != len(pending):
        raise RuntimeError("Not every reviewed screenshot was uploaded")
    result = list(image_list)
    superseded_sources: set[str] = set()
    for (index, path), uploaded_image in zip(pending, uploaded, strict=True):
        image = {**uploaded_image, "source_file": path.name}
        if index is None:
            result.append(image)
        else:
            original_source = _string(result[index].get("source_file"))
            if original_source and original_source != path.name:
                superseded_sources.add(original_source)
            result[index] = image
    with _lock_for(temp_dir):
        review = _load_review(temp_dir)
        _remember_excluded_sources(review, superseded_sources)
        raw_replacements = review.get("remote_replacements")
        replacements = raw_replacements if _is_str_dict(raw_replacements) else {}
        raw_additions = review.get("remote_additions")
        additions = raw_additions if _is_any_list(raw_additions) else []
        # Match by file name: pending indices may have been remapped past discarded images.
        uploaded_files = {path.name for _index, path in pending}
        replacements = {item_id: filename for item_id, filename in replacements.items() if filename not in uploaded_files}
        remaining_additions = [value for value in additions if not _is_str_dict(value) or _string(value.get("file")) not in uploaded_files]
        if replacements:
            review["remote_replacements"] = replacements
        else:
            review.pop("remote_replacements", None)
        if remaining_additions:
            review["remote_additions"] = remaining_additions
        else:
            review.pop("remote_additions", None)
        _save_review(temp_dir, review)
    return result


def _remote_images(meta_data: Mapping[str, object]) -> list[dict[str, object]]:
    value = meta_data.get("image_list")
    if not _is_any_list(value):
        return []
    res: list[dict[str, object]] = []
    for image in value:
        if _is_str_dict(image):
            url = _string(image.get("raw_url")) or _string(image.get("img_url"))
            if url:
                res.append(dict(image))
    return res


def _remote_key(image: Mapping[str, object]) -> str:
    return _string(image.get("raw_url")) or _string(image.get("img_url"))


def _discarded_urls(review: Mapping[str, object]) -> set[str]:
    return _review_strings(review.get("discarded_remote_urls"))


def _snapshot_main_captures(temp_dir: Path, review: dict[str, object]) -> None:
    review["main_files_at_discard"] = [path.name for path in manifest_files(temp_dir.parent.parent, temp_dir.name, "main")]


def gallery_screenshot_paths(temp_dir: Path, hosted_images: Iterable[Mapping[str, object]]) -> list[Path]:
    """Choose local gallery parts, or leave the reviewed hosted set in the description."""
    review = _load_review(temp_dir)
    excluded = _review_strings(review.get("discarded_source_files"))
    paths = {path.name: path for path in manifest_files(temp_dir.parent.parent, temp_dir.name, "main") if path.name not in excluded}
    discarded = _discarded_urls(review)
    sources = [_string(image.get("source_file")) for image in hosted_images if _remote_key(image) not in discarded]
    if discarded:
        # Only retained hosted images can identify which older local frames survived.
        if any(source not in paths for source in sources):
            return []
        selected = [paths[source] for source in sources]
        before = _review_strings(review.get("main_files_at_discard")) if "main_files_at_discard" in review else set(paths)
        return selected + [path for name, path in paths.items() if name not in before and name not in sources]
    if any(source and source not in paths for source in sources):
        return []  # Hosted replacements and additions can live outside the manifest.
    return list(paths.values())


def excluded_screenshot_sources(temp_dir: Path, hosted_images: Iterable[Mapping[str, object]] = ()) -> set[str]:
    """Return capture filenames superseded or discarded in screenshot review."""
    review = _load_review(temp_dir)
    discarded = _discarded_urls(review)
    return _review_strings(review.get("discarded_source_files")) | {
        name for image in hosted_images if _remote_key(image) in discarded and (name := _string(image.get("source_file")))
    }


def _remember_excluded_sources(review: dict[str, object], sources: set[str]) -> bool:
    previous = _review_strings(review.get("discarded_source_files"))
    updated = previous | (sources - {""})
    if updated == previous:
        return False
    review["discarded_source_files"] = sorted(updated)
    return True


def _review_strings(value: object) -> set[str]:
    return {item for item in value if isinstance(item, str) and item} if _is_any_list(value) else set()


def _source_video(meta: Meta) -> str:
    for candidate in list(meta.filelist or []):
        if Path(candidate).is_file():
            return str(candidate)
    if meta.path and Path(meta.path).is_file():
        return str(meta.path)
    raise FileNotFoundError("The source video is no longer available")


def _video_properties(temp_dir: Path) -> tuple[float, float, float, float, float, float]:
    try:
        media = json.loads((temp_dir / "MediaInfo.json").read_text(encoding="utf-8"))
        tracks = media["media"]["track"]
        video = next(track for track in tracks if track.get("@type") == "Video")
        general = next(track for track in tracks if track.get("@type") == "General")
    except (OSError, KeyError, StopIteration, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not read video properties for screenshot replacement") from error

    def number(value: object, fallback: float) -> float:
        try:
            return float(str(value))
        except TypeError, ValueError:
            return fallback

    duration = number(video.get("Duration"), number(general.get("Duration"), 3600.0))
    width = number(video.get("Width"), 1920.0)
    height = number(video.get("Height"), 1080.0)
    par = number(video.get("PixelAspectRatio"), 1.0)
    dar = number(video.get("DisplayAspectRatio"), 16.0 / 9.0)
    frame_rate = number(video.get("FrameRate"), 24.0)
    w_sar, h_sar = screenshot_par_scale_factors(width, height, par, dar)
    return width, height, w_sar, h_sar, duration, frame_rate


def _string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""
