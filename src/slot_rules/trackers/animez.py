"""AnimeZ uses catalog entries and absolute episode ranges instead of scene names."""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from src.animez_labels import episode_ranges, mask_series_title, release_groups
from src.dupe_checking import DupeEntry, DupeInput
from src.meta import Meta
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.pages import TRANSCRIBED


class AnimeZEntry(DupeEntry, total=False):
    # Subsequent duplicate checks parse the original display name again.
    title: str
    group_uncertain: bool
    group_inferred: bool
    resolution_uncertain: bool
    complete_match: bool


def _number(value: object) -> int | None:
    return int(str(value)) if re.fullmatch(r"\d{1,9}", str(value)) else None


def _label(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("label")
    return str(value or "").strip()


def _ownership(row: dict[str, Any], name: str) -> AnimeZEntry:
    # Normalized results can be checked again without the second release
    # label. Never infer a winner from the surviving display name alone.
    group = _label(row.get("release_group")) or _label(row.get("group"))
    uncertain = bool(row.get("group_uncertain"))
    inferred = bool(row.get("group_inferred"))
    if not uncertain and (not group or inferred):
        for label in dict.fromkeys((name, _label(row.get("release_name")))):
            for candidate in release_groups(label):
                if group and group.casefold() != candidate.casefold():
                    return {"group": None, "group_uncertain": True, "group_inferred": True}
                group = group or candidate
                inferred = True
    result: AnimeZEntry = {"group": None if uncertain else group or None}
    if uncertain:
        result["group_uncertain"] = True
    if inferred:
        result["group_inferred"] = True
    return result


def evidence(row: dict[str, Any]) -> AnimeZEntry:
    name = str(row.get("name") or row.get("release_name") or row.get("title") or "")
    resolution = re.search(r"\b(2160|1080|720|576|480)p?\b", _label(row.get("resolution") or row.get("res")), re.I) or re.search(r"\b(2160|1080|720|576|480)p\b", name, re.I)
    collection = _label(row.get("collection_type") or row.get("collection"))
    start = _number(row.get("episode_start"))
    end = _number(row.get("episode_end"))
    # Catalog bounds are often only partially populated. Keep conflicting
    # evidence across normalization, even when the resulting range looks valid.
    uncertain = bool(row.get("coverage_uncertain"))
    for key, bound in (("episode_start", start), ("episode_end", end)):
        if bound is None and row.get(key) not in (None, ""):
            uncertain = True
    # The series title can also be the display name on a later pass through
    # evidence(). No catalog text field proves coverage with just a number.
    title = _label(row.get("title"))
    masked_title = False
    for field in ("name", "release_name", "title"):
        if field == "title" and masked_title:
            continue
        label = row.get(field)
        if not isinstance(label, str):
            continue
        if title and title[-1].isdigit() and (masked := mask_series_title(label, title)):
            masked_title |= label == name
            label = masked
        for coverage in episode_ranges(label, allow_isolated_number=False):
            if coverage is None:
                uncertain = True
                continue
            first, last, continuation = coverage
            uncertain |= continuation
            if first != last and (start is None) != (end is None):
                uncertain = True
            uncertain |= first > last or start not in (None, first) or end not in (None, last)
            start = min(first, start) if start is not None else first
            end = max(last, end) if end is not None else last
    if collection.lower() == "single":
        if end is None:
            end = start
        uncertain |= start != end
    if collection.lower() == "batch" and start == end:
        uncertain = True
    result: AnimeZEntry = {
        "name": name,
        "anime_id": _number(row.get("anime_id")),
        "res": f"{resolution[1]}p" if resolution else None,
        "collection": collection or None,
        "episode_start": start,
        "episode_end": end,
    }
    if row.get("resolution_uncertain"):
        result.update(res=None, resolution_uncertain=True)
    result.update(_ownership(row, name))
    if uncertain:
        result["coverage_uncertain"] = True
    if masked_title:
        result["title"] = title
    return result


def merge_evidence(prior: AnimeZEntry, entry: AnimeZEntry) -> AnimeZEntry:
    """Keep the first display name and all conflicting evidence for one torrent ID."""
    uncertain = (
        entry.get("coverage_uncertain")
        or prior.get("coverage_uncertain")
        or any(entry.get(field) is not None and prior.get(field) not in (None, entry.get(field)) for field in ("episode_start", "episode_end", "collection"))
    )
    starts = [start for item in (prior, entry) if (start := item.get("episode_start")) is not None]
    ends = [end for item in (prior, entry) if (end := item.get("episode_end")) is not None]
    merged = cast(AnimeZEntry, {**entry, **{k: v for k, v in prior.items() if v is not None and v != ""}})
    merged.update(episode_start=min(starts, default=None), episode_end=max(ends, default=None), coverage_uncertain=bool(uncertain))

    resolutions = {item["res"] for item in (prior, entry) if item.get("res")}
    if len(resolutions) > 1 or prior.get("resolution_uncertain") or entry.get("resolution_uncertain"):
        merged.update(res=None, resolution_uncertain=True)

    # Compare like sources. A consistent API group outranks any tags,
    # including conflicting ones, but conflicting API groups stay unknown.
    sources = [item for item in (prior, entry) if item.get("group") or item.get("group_uncertain")]
    explicit = [item for item in sources if not item.get("group_inferred")]
    if explicit:
        merged.pop("group_inferred", None)
    owners = explicit or sources
    groups = [group for item in owners if (group := item.get("group"))]
    if len({group.casefold() for group in groups}) > 1 or any(item.get("group_uncertain") for item in owners):
        merged.update(group=None, group_uncertain=True)
    elif groups:
        merged.pop("group_uncertain", None)
        merged["group"] = min(groups)
    return merged


def conflicts(dupes: Sequence[DupeInput], meta: Meta) -> list[DupeEntry]:
    selection = meta.animez_review.get("selection", {})
    selected = _number(selection.get("anime_id") or meta.answers.get("animez.entry") or meta.manual_answers.get("animez.entry"))
    inferred = meta.tracker_status.get("ANIMEZ", {}).get("pack_coverage") if meta.tv_pack else None
    coverage = selection.get("episodes") or inferred or meta.answers.get("animez.episodes") or meta.manual_answers.get("animez.episodes") or meta.episode
    if not coverage and meta.tv_pack and meta.category != "MOVIE":
        from src.trackers.animez import pack_coverage, pack_filenames

        job = Path(meta.base_dir) / "tmp" / meta.uuid if meta.uuid else None
        coverage = pack_coverage(meta, pack_filenames(meta, job))
    match = re.fullmatch(r"E?(\d+)(?:-E?(\d+))?", coverage or "", re.I)
    start = int(match[1]) if match else meta.episode_int or None
    end = int(match[2]) if match and match[2] else start if not meta.tv_pack else None
    results: list[DupeEntry] = []
    for item in dupes:
        row = {"name": item} if isinstance(item, str) else dict(item)
        entry = cast(DupeEntry, {**row, **evidence(row)})
        if selected and entry.get("anime_id") and selected != entry["anime_id"]:
            continue
        first, last = entry.get("episode_start"), entry.get("episode_end")
        known = start is not None and end is not None and start <= end and first is not None and last is not None and first <= last
        # Complete collections often omit both bounds. They cannot be
        # discarded as disjoint, even if a number in the title looks like one.
        complete = (entry.get("collection") or "").casefold() == "complete"
        if entry.get("coverage_uncertain") or complete:
            known = False
        same_group = bool(entry.get("group")) and (entry.get("group") or "").casefold() == (meta.tag or "").removeprefix("-").strip("[]").casefold()
        same_resolution = entry.get("res") == meta.resolution
        if meta.category != "MOVIE" and known and first is not None and last is not None and start is not None and end is not None and (last < start or first > end):
            # A prior episode can establish ongoing group/resolution exclusivity.
            if last < start and not meta.tv_pack and (same_group or not entry.get("group") or not meta.tag) and (same_resolution or not entry.get("res")):
                entry["needs_review"] = True
            else:
                continue
        else:
            matched = bool(row.get("complete_match")) and not entry.get("coverage_uncertain") if complete else (meta.category == "MOVIE" or known)
            entry["needs_review"] = not (entry.get("anime_id") and same_resolution and same_group and matched)
        results.append(entry)
    return results


def matching_complete(entries: Sequence[DupeEntry | str]) -> DupeEntry | None:
    return next((item for item in entries if isinstance(item, dict) and (item.get("collection") or "").casefold() == "complete" and item.get("needs_review") is False), None)


def decision(dupes: Sequence[DupeInput], meta: Meta) -> SlotDecision | None:
    matches = conflicts(dupes, meta)
    if not matches:
        return None
    block = any(not entry.get("needs_review") for entry in matches)
    return SlotDecision(
        Verdict.BLOCK if block else Verdict.REVIEW,
        "Matching AnimeZ coverage, group and resolution." if block else "Check AnimeZ episode coverage and group/resolution ownership.",
        "ANIMEZ",
        TRANSCRIBED,
        conflicts=[dict(entry) for entry in matches],
        rules_url="https://animez.to/rules/upload-rules",
    )
