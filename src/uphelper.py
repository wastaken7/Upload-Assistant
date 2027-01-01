# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import contextlib
import json
import re
import sys
from collections.abc import Callable, Mapping
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, TypeIs, cast

import aiofiles
import cli_ui
from rich.markup import escape

from src import confirm_options, notifications, payload_preview, trump_reports, upload_history, webui_events
from src.audible import resolve_audible_url
from src.bdinfo_comparator import compare_bdinfo, has_bdinfo_content
from src.cleanup import cleanup_manager
from src.cogs.redaction import Redaction
from src.config_helpers import format_terminal_link
from src.console import PromptBlockedError, logger, prompt_in_thread, prompts_blocked
from src.manual_input import prompt_session
from src.meta import Meta
from src.prompt_sound import play_prompt_sound
from src.slot_rules.models import SlotDecision, Verdict
from src.trackersetup import tracker_class_map
from src.trump_reports import ReviewOutcome, TrumpCandidate

DupeEntry = dict[str, Any]


def _is_str_dict(val: object) -> TypeIs[dict[str, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


def _missing_with_hint(missing_warning: str, hint: str) -> str:
    return f"{missing_warning} [yellow][italic]{hint}[/italic][/yellow]"


def _optional_hint(hint: str) -> str:
    return f"[dim]Not set. {hint}[/dim]"


def _music_confirmation_lines(meta: Meta, missing_warning: str) -> list[tuple[str, str] | str]:
    """Build a concise, tracker-neutral MUSIC review for the confirmation UI.

    Music analysis intentionally remains in ``meta.music_release`` so tracker
    adapters can use the full provenance-rich model.  The confirmation prompt
    should expose the important parts of that analysis without printing local
    paths, complete tags, or an unbounded list of warnings.
    """
    release = meta.music_release if _is_str_dict(meta.music_release) else {}
    raw_fields = release.get("fields")
    fields: dict[str, object] = raw_fields if _is_str_dict(raw_fields) else {}
    raw_tracks = release.get("tracks")
    tracks: list[object] = raw_tracks if _is_obj_list(raw_tracks) else []
    raw_aux = release.get("auxiliary")
    auxiliary: dict[str, object] = raw_aux if _is_str_dict(raw_aux) else {}
    raw_warn = release.get("warnings")
    warnings: list[object] = raw_warn if _is_obj_list(raw_warn) else []
    raw_conflicts = release.get("conflicts")
    conflicts: dict[str, object] = raw_conflicts if _is_str_dict(raw_conflicts) else {}

    def value(name: str, fallback: object = "") -> object:
        entry = fields.get(name) if _is_str_dict(fields) else None
        if _is_str_dict(entry) and entry.get("value") not in (None, "", [], {}):
            return entry["value"]
        return fallback

    def source(name: str) -> str:
        entry = fields.get(name) if _is_str_dict(fields) else None
        source_name = entry.get("source", "") if _is_str_dict(entry) else ""
        return {
            "file_tag": "tags",
            "auxiliary": "auxiliary files",
            "directory": "folder name",
            "external": "external metadata",
            "user": "user input",
            "tracker": "tracker",
            "inferred": "inferred",
        }.get(str(source_name), "")

    def display(name: str, fallback: object = "") -> str:
        item = value(name, fallback)
        if item is None:
            item = ""
        if _is_obj_list(item):
            item = " & ".join(str(part) for part in item)
        text = str(item).strip()
        provenance = source(name)
        return escape(text) + (f" [dim]({provenance})[/dim]" if text and provenance else "")

    def technical_values(key: str, formatter: Callable[[object], str]) -> str:
        unique_vals: set[str] = set()
        for track in tracks:
            if _is_str_dict(track):
                val = track.get(key)
                if val not in (None, ""):
                    unique_vals.add(str(val))
        values = sorted(unique_vals)
        if not values:
            return ""
        rendered = [formatter(item) for item in values]
        return ", ".join(rendered) if len(rendered) <= 2 else f"{len(rendered)} variants"

    artist = display("artists", value("artist", meta.artist))
    album = display("album", meta.title)
    year = display("year", meta.year)
    media = display("media", meta.source)
    release_type = display("release_type")
    format_name = display("format", meta.format)
    formats = technical_values("format", str)
    codecs = technical_values("codec", str)
    bit_depth = technical_values("bit_depth", lambda item: f"{item}-bit")
    sample_rate = technical_values("sample_rate", lambda item: f"{int(str(item)) / 1000:g} kHz")
    channels = technical_values("channels", lambda item: {1: "Mono", 2: "Stereo"}.get(int(str(item)), f"{item} channels"))
    bitrate = technical_values("bitrate", lambda item: f"{round(int(str(item)) / 1000)} kbps")
    # Container and codec are commonly both "FLAC"; repeating them adds no
    # review value, while different values (for example M4A / AAC) stay clear.
    if formats.casefold() == codecs.casefold():
        codecs = ""
    technical = " / ".join(part for part in (formats or format_name, codecs, bit_depth, sample_rate, channels, bitrate) if part)

    disc_count = value("disc_count", 1)
    track_count = value("track_count", len(tracks))
    edition = display("edition")
    edition_year = display("edition_year")
    release_year = display("release_year")
    retail_date = display("retail_date")
    release_label = display("release_label")
    release_catalogue = display("release_catalogue_number")
    genres = display("genres")

    lines: list[tuple[str, str] | str] = [
        ("Artist", artist or _missing_with_hint(missing_warning, "Use --music-artist.")),
        ("Album", album or _missing_with_hint(missing_warning, "Use --music-album.")),
        ("Original Year", year or _missing_with_hint(missing_warning, "Use --year.")),
        ("Release Type", release_type or _missing_with_hint(missing_warning, "Use --music-release-type.")),
        ("Media", media or _missing_with_hint(missing_warning, "Use --music-media.")),
        ("Tracks / Discs", f"{track_count or _missing_with_hint(missing_warning, 'Check the music file list.')} / {disc_count or 1}"),
        ("Audio", technical or format_name or _missing_with_hint(missing_warning, "Check the audio file metadata.")),
    ]
    lines.append(("Genre", genres or _optional_hint("Use --genres.")))
    if any((release_year, retail_date, release_label, release_catalogue)):
        release_details = " / ".join(part for part in (release_year, retail_date, release_label, release_catalogue) if part)
        lines.append(("This Release", release_details))
    if edition:
        edition_details = " / ".join(part for part in (edition, edition_year) if part)
        lines.append(("Edition", edition_details))

    if re.match(r"^https?://[^/]+", str(meta.artwork_url or "").strip(), flags=re.IGNORECASE):
        artwork = "public URL supplied"
    elif Path(str(meta.artwork_path or "")).is_file():
        artwork = "local/embedded artwork available"
        if meta.debug:
            artwork += "; host upload skipped in debug"
    else:
        artwork = "not found (optional for Orpheus)"
    lines.append(("Artwork", artwork))

    sidecars: list[str] = []
    for label, key in (("log", "logs"), ("cue", "cues"), ("NFO", "nfos"), ("playlist", "playlists"), ("SFV", "sfvs"), ("artwork", "artwork"), ("scan", "scans")):
        aux_val = auxiliary.get(key) if _is_str_dict(auxiliary) else None
        count = len(aux_val) if isinstance(aux_val, list) else 0
        if count:
            sidecars.append(f"{count} {label}{'' if count == 1 else 's'}")
    if sidecars:
        lines.append(("Auxiliary", ", ".join(sidecars)))

    if conflicts:
        names = ", ".join(str(name).replace("_", " ") for name in sorted(conflicts.keys())[:5])
        extra = f" (+{len(conflicts) - 5})" if len(conflicts) > 5 else ""
        lines.append(("Metadata conflicts", f"[yellow]{escape(names)}{extra}[/yellow]"))
    if warnings:
        preview = "; ".join(str(item_obj) for item_obj in warnings[:3])
        extra = f" (+{len(warnings) - 3} more)" if len(warnings) > 3 else ""
        lines.append(("Music validation", f"[yellow]{escape(preview)}{extra}[/yellow]"))
    return lines


def parse_size_to_bytes(size_str: Any) -> int | None:
    if size_str is None:
        return None
    if isinstance(size_str, (int, float)):
        return int(size_str)

    # It must be a string. Clean it up.
    s = str(size_str).strip()
    if not s:
        return None

    # Try converting directly to int in case it's pure bytes (like UNIT3D)
    if s.isdigit():
        return int(s)

    try:
        # Normalize commas/dots
        if "," in s:
            if "." in s:
                # e.g., 1,024.50 MB -> comma is thousands separator
                s = s.replace(",", "")
            else:
                # No dot, only comma. E.g., 1,024 MB or 1,544 TiB or 389,61 MiB
                match_comma = re.search(r",(\d+)\s*[a-zA-Z]*$", s)
                if match_comma:
                    digits_after = match_comma.group(1)
                    if len(digits_after) == 3:
                        # Ambiguous: could be thousands (1,024 MB) or decimal (1,544 TiB)
                        match_unit = re.search(r"([a-zA-Z]+)$", s)
                        unit = match_unit.group(1).lower() if match_unit else ""
                        # A large unit like TiB/TB indicates a decimal fraction (e.g., 1.544 TiB)
                        # For B, KB, MB, GB, etc., the comma is a thousands separator (e.g., 1,024 MB)
                        s = s.replace(",", ".") if unit in ("tb", "tib", "pb", "pib") else s.replace(",", "")
                    else:
                        # 1, 2, or 4+ digits after comma -> decimal separator
                        s = s.replace(",", ".")

        match = re.match(r"^([\d.]+)\s*([a-zA-Z]+)$", s)
        if not match:
            return int(float(s))

        value_str, unit = match.groups()
        value = float(value_str)
        unit = unit.lower()

        units_map = {
            "b": 1,
            "kb": 1024,
            "kib": 1024,
            "mb": 1024**2,
            "mib": 1024**2,
            "gb": 1024**3,
            "gib": 1024**3,
            "tb": 1024**4,
            "tib": 1024**4,
        }

        if unit in units_map:
            return int(value * units_map[unit])
        return int(value)
    except Exception:
        return None


def _describe_size(size: Any, upload_size: int | None) -> str:
    """Size of a release on the site, compared with the upload ("9.4 GB · 65% smaller than yours")."""
    size_bytes = parse_size_to_bytes(size)
    if not size_bytes:
        return ""
    gib = size_bytes / 1024**3
    text = f"{gib:.1f} GB" if gib >= 1 else f"{size_bytes / 1024**2:.0f} MB"
    if not upload_size:
        return text
    percent = round((size_bytes - upload_size) / upload_size * 100)
    if abs(percent) < 2:
        return f"{text} · about the same size as yours"
    return f"{text} · {abs(percent)}% {'smaller' if percent < 0 else 'larger'} than yours"


def hsl_to_rgb(h: float, s: float, lx: float) -> tuple[int, int, int]:
    # h in [0, 360], s in [0, 1], l in [0, 1]
    c = (1.0 - abs(2.0 * lx - 1.0)) * s
    x = c * (1.0 - abs((h / 60.0) % 2.0 - 1.0))
    m = lx - c / 2.0
    if 0 <= h < 60:
        r, g, b = c, x, 0.0
    elif 60 <= h < 120:
        r, g, b = x, c, 0.0
    elif 120 <= h < 180:
        r, g, b = 0.0, c, x
    elif 180 <= h < 240:
        r, g, b = 0.0, x, c
    elif 240 <= h < 300:
        r, g, b = x, 0.0, c
    else:
        r, g, b = c, 0.0, x
    return int((r + m) * 255), int((g + m) * 255), int((b + m) * 255)


def get_color_for_diff(p: float) -> str:
    # Interpolate Hue from 120 (green) to 0 (red) for p in [0.0, 0.5]
    # saturation = 0.9, lightness = 0.6
    x = max(0.0, min(1.0, 1.0 - p / 0.5))
    h = 120.0 * (1.0 - x)
    r, g, b = hsl_to_rgb(h, 0.9, 0.6)
    return f"{r:02x}{g:02x}{b:02x}"


class UploadHelper:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.default_config = cast(Mapping[str, Any], config.get("DEFAULT", {}))
        if not isinstance(self.default_config, dict):
            raise ValueError("'DEFAULT' config section must be a dict")
        self.tracker_class_map = cast(Mapping[str, Any], tracker_class_map)

    async def prompt_yes_no(self, question: str, *, default: bool = False) -> bool:
        """Ask one interactive question at a time without blocking the event loop."""
        async with prompt_session():
            return await prompt_in_thread(cli_ui.ask_yes_no, question, default=default)

    @staticmethod
    async def _payload_preview(tracker_class: Any, tracker_name: str, meta: Meta, *, blocked: set[str] | None = None) -> payload_preview.TrackerPreview | None:
        """Build a tracker's upload form preview; a failure only hides it from the prompt."""
        build = getattr(tracker_class, "get_payload_preview", None)
        if build is None:
            return None
        # Some form getters read the tracker's status entry, which the tracker checks create later.
        # What they write there while previewing is undone; the upload writes it again.
        status = meta.tracker_status.setdefault(tracker_name, {})
        saved_status = dict(status) if status else None
        try:
            # A tracker that would ask a question here keeps asking it later, as before.
            with prompts_blocked():
                preview = await build(meta)
        except (Exception, PromptBlockedError) as e:
            if isinstance(e, PromptBlockedError) and blocked is not None:
                blocked.add(tracker_name)
            logger.debug(f"{tracker_name}: upload data preview unavailable: {e!r}")
            return None
        finally:
            if saved_status is None:
                meta.tracker_status.pop(tracker_name, None)
            else:
                status.clear()
                status.update(saved_status)
                meta.tracker_status[tracker_name] = status
        if not isinstance(preview, payload_preview.TrackerPreview):
            return None
        preview.tracker = tracker_name
        return preview

    async def _ask_confirmation(self, question: str) -> tuple[bool, dict[str, Any]]:
        """Ask a yes/no question whose GUI answer may carry run option values."""

        def ask() -> tuple[bool, dict[str, Any]]:
            prompt_id = webui_events.prompt_open("yes_no", question, default=False)
            try:
                while True:
                    cli_ui.info(cli_ui.green, "::", cli_ui.reset, question, cli_ui.reset, "(y/N)")
                    confirmed, values = confirm_options.parse_answer(cli_ui.read_input(), default=False)
                    if confirmed is not None:
                        return confirmed, values
                    cli_ui.warning("Please answer by 'y' (yes) or 'n' (no) ")
            finally:
                webui_events.prompt_close(prompt_id)

        async with prompt_session():
            return await prompt_in_thread(ask)

    async def dupe_check(self, dupes: list[DupeEntry | str], meta: Meta, tracker_name: str, slot_decision: SlotDecision | None = None) -> tuple[bool, Meta]:
        """Show duplicate results and their confirmation as one atomic console interaction."""
        if tracker_name == "ANIMEZ" and dupes:
            from src.slot_rules.trackers.animez import matching_complete

            if duplicate := matching_complete(dupes):
                logger.info(f"ANIMEZ: matching complete release already exists. Skipping upload. {duplicate.get('link') or ''}", extra={"markup": False})
                webui_events.dupes(tracker_name, [duplicate], source_size=meta.source_size, note="Matching complete release already exists. Upload skipped.")
                return True, meta
            if (meta.unattended and not meta.unattended_confirm) or meta.ask_dupe:
                logger.info("ANIMEZ: matching releases require duplicate and ownership review.")
                return True, meta
            # A generic force flag cannot attest episode coverage or ownership.
            meta.dupe = False
        prepared_tracker: Any = None
        if webui_events.enabled():
            # Register queued reviews before waiting for another tracker's prompt.
            # Resolve automatic season-pack skips without counting them as reviews.
            season_pack_skip = False
            if dupes and meta.dupe is False and meta.season_pack_exists:
                tracker_factory = cast(Callable[..., Any], self.tracker_class_map[tracker_name])
                prepared_tracker = tracker_factory(config=self.config)
                season_pack_skip = bool(getattr(prepared_tracker, "reject_episode_if_season_pack_exists", False))
            interactive = (not meta.unattended or meta.unattended_confirm) and not meta.ask_dupe
            needs_review = bool(dupes) and not season_pack_skip and (meta.dupe is False or (meta.filename_match and meta.file_count_match))
            if not dupes and slot_decision is not None:
                needs_review = meta.dupe is False and (slot_decision.verdict is Verdict.BLOCK or (slot_decision.verdict is Verdict.REVIEW and bool(slot_decision.conflicts)))
                if not needs_review and meta.dupe is False and trump_reports.slot_trumps(slot_decision):
                    # Slot rules found a release the upload replaces: the trump question is a review.
                    if prepared_tracker is None:
                        prepared_tracker = cast(Callable[..., Any], self.tracker_class_map[tracker_name])(config=self.config)
                    needs_review = trump_reports.support(prepared_tracker) is not None and bool(trump_reports.find_candidates(meta, tracker_name, [], slot_decision))
            webui_events.dupe_review_ready(tracker_name, needs_review=bool(interactive and needs_review))
        async with prompt_session():
            with webui_events.prompt_context(kind="dupes", tracker=tracker_name):
                return await self._dupe_check(dupes, meta, tracker_name, slot_decision, tracker_class=prepared_tracker)

    def _show_slot_decision(self, decision: SlotDecision, meta: Meta) -> None:
        """Print a tracker's slot recommendation as a small, readable box."""
        import textwrap
        from datetime import datetime

        from src.console import console

        # Box-drawing characters need a UTF-8 console; older Windows consoles get ASCII.
        unicode_ok = "utf" in (console.encoding or "").lower()
        top, side, bottom, more, dot = ("╭─", "│", "╰─", "…", "·") if unicode_ok else ("+-", "|", "+-", "...", "-")
        icon = ({Verdict.ALLOW: "✓", Verdict.BLOCK: "✗", Verdict.REVIEW: "!"} if unicode_ok else {Verdict.ALLOW: "OK", Verdict.BLOCK: "X", Verdict.REVIEW: "!"})[
            decision.verdict
        ]
        color, title = {
            Verdict.ALLOW: ("green", "Upload looks fine"),
            Verdict.BLOCK: ("red", "Upload not recommended"),
            Verdict.REVIEW: ("yellow", "Check before uploading"),
        }[decision.verdict]
        bar = f"[{color}]{side}[/{color}]"
        # Wrap text ourselves so every line keeps the side bar.
        width = max(40, min(console.width, 120) - 6)

        def plain(text: str) -> str:
            return text if unicode_ok else text.replace("·", dot).replace("…", more)

        # The GUI gets the decision as one structured event instead of these box lines.
        webui_events.slot(
            decision.tracker,
            decision.verdict.value,
            title,
            decision.reason,
            slot_name=decision.slot,
            why=decision.why,
            conflicts=decision.conflicts,
            notes=decision.notes,
            rules_date=decision.rules_date,
            rules_url=decision.rules_url,
            source_size=meta.source_size,
        )
        gui_off: dict[str, object] = {"highlighter": None, "ua_gui": False}

        def line(markup: str = "") -> None:
            logger.info(f"{bar} {markup}" if markup else bar, extra=gui_off)

        def paragraph(text: str, *, indent: str = "", style: str = "") -> None:
            for chunk in textwrap.wrap(plain(text), width=width - len(indent)) or [""]:
                body = escape(chunk)
                line(f"{indent}[{style}]{body}[/{style}]" if style else f"{indent}{body}")

        logger.info("")
        logger.info(f"[{color}]{top}[/{color}] [bold]{decision.tracker}[/bold] [dim]{dot} slot check[/dim]", extra=gui_off)
        line(f"[bold {color}]{icon} {title}[/bold {color}]")
        paragraph(decision.reason)
        if decision.slot:
            line()
            paragraph(f"Slot: {decision.slot}")
        if decision.why:
            line()
            line("[dim]Why[/dim]")
            paragraph(decision.why, indent="  ")
        if decision.conflicts:
            line()
            line("[dim]Already on the site[/dim]")
            shown = decision.conflicts[:5]
            for entry in shown:
                name = plain(str(entry.get("name", "")))
                link = entry.get("link")
                label = format_terminal_link(name, link, self.default_config) if isinstance(link, str) and link else escape(name)
                line(f"  [cyan]{label}[/cyan]")
                size_text = _describe_size(entry.get("size"), meta.source_size)
                if size_text:
                    paragraph(size_text, indent="  ", style="dim")
            if len(decision.conflicts) > len(shown):
                paragraph(f"…and {len(decision.conflicts) - len(shown)} more", indent="  ", style="dim")
        for note in decision.notes:
            line()
            paragraph(f"Note: {note}")
        age_days = (datetime.now().astimezone().date() - decision.rules_date).days
        age = "today" if age_days <= 0 else f"{age_days} day{'s' if age_days != 1 else ''} ago"
        line()
        paragraph(f"Rules as of {decision.rules_date.isoformat()} ({age}). This is only a recommendation; tracker rules change over time.", style="dim")
        if decision.rules_url:
            rules_link = format_terminal_link(f"{decision.tracker} rules", decision.rules_url, self.default_config)
            line(f"[dim]Rules page:[/dim] [cyan]{rules_link}[/cyan]")
        logger.info(f"[{color}]{bottom}[/{color}]", extra=gui_off)
        logger.info("")

    def _show_slot_fallback(self, meta: Meta, tracker_name: str) -> None:
        """Explain that the basic dupe check is used when slot rules don't apply."""
        from src.slot_rules.registry import has_slot_rules, slot_rules_apply

        if not slot_rules_apply(meta, self.config):
            return
        if has_slot_rules(tracker_name):
            logger.info(f"[dim]{tracker_name}: slot rules don't cover this release; using the basic dupe check.[/dim]")
        else:
            logger.info(f"[dim]{tracker_name}: slot rules are not implemented for this tracker; using the basic dupe check.[/dim]")

    async def _dupe_check(
        self,
        dupes: list[DupeEntry | str],
        meta: Meta,
        tracker_name: str,
        slot_decision: SlotDecision | None = None,
        *,
        tracker_class: Any = None,
    ) -> tuple[bool, Meta]:
        """Review one tracker, reusing an instance prepared for its season-pack policy."""

        def _format_dupe(entry: DupeEntry | str) -> str:
            if isinstance(entry, dict):
                name = str(entry.get("name", ""))
                link = entry.get("link")

                size_diff_str = ""
                if self.default_config.get("show_dupe_size_diff", True):
                    upload_size = meta.source_size
                    dupe_size_raw = entry.get("size")
                    dupe_size = parse_size_to_bytes(dupe_size_raw)
                    if upload_size and dupe_size:
                        diff_bytes = dupe_size - upload_size
                        diff_mb = round(diff_bytes / (1024 * 1024))
                        diff_pct = round((diff_bytes / upload_size) * 100)

                        p = abs(diff_pct) / 100.0
                        color_hex = get_color_for_diff(p)
                        size_diff_str = f" - [#{color_hex}][{diff_mb:+d} MB / {diff_pct:+d}%][/]"

                if isinstance(link, str) and link:
                    return f"{format_terminal_link(name, link, self.default_config)}{size_diff_str}"
                return f"{name}{size_diff_str}"
            return entry

        def _format_dupes_list(entries: list[Any]) -> str:
            seen: set[str] = set()
            formatted: list[str] = []
            for entry in entries:
                if _is_str_dict(entry):
                    link = entry.get("link")
                    if isinstance(link, str) and link:
                        if link in seen:
                            continue
                        seen.add(link)
                formatted.append(_format_dupe(entry))
            return "\n".join(formatted)

        dupes_list: list[DupeEntry | str] = dupes
        upload: bool = False
        # A trump plan only comes from this review.
        meta.trump_plans.pop(tracker_name, None)
        slot_verdict = slot_decision.verdict if slot_decision is not None else None
        interactive = (not meta.unattended or (meta.unattended and meta.unattended_confirm)) and not meta.ask_dupe

        def get_tracker() -> Any:
            nonlocal tracker_class
            if tracker_class is None:
                tracker_class_factory = cast(Callable[..., Any], self.tracker_class_map[tracker_name])
                tracker_class = tracker_class_factory(config=self.config)
            return tracker_class

        def trump_candidates(entries: list[DupeEntry | str]) -> list[TrumpCandidate]:
            """Releases the user may report as trumped; only asked in interactive runs."""
            if not interactive or trump_reports.support(get_tracker()) is None:
                return []
            candidates = trump_reports.find_candidates(meta, tracker_name, entries, slot_decision)
            # When dupes are allowed anyway, only an exact match still needs the trump question.
            return candidates if meta.dupe is False else [candidate for candidate in candidates if candidate.reason == trump_reports.EXACT_MATCH]

        if not dupes_list:
            needs_answer = slot_verdict is Verdict.BLOCK or (slot_verdict is Verdict.REVIEW and bool(slot_decision and slot_decision.conflicts))
            if slot_decision is not None and needs_answer:
                # The basic check found nothing, but the slot rules see a conflict.
                self._show_slot_decision(slot_decision, meta)
                if meta.dupe is not False:
                    return False, meta
                if not interactive:
                    if slot_verdict is Verdict.REVIEW:
                        # Unattended review keeps the basic result, which found no dupes.
                        return False, meta
                    logger.info(f"[bold red]{tracker_name}: skipping upload, slot rules recommend against it.[/bold red]", extra={"ua_gui": False})
                    return True, meta
                try:
                    upload = await self.prompt_yes_no(f"Upload to {tracker_name} anyway?", default=False)
                    meta.we_asked = True
                except EOFError:
                    logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
                    await cleanup_manager.cleanup()
                    cleanup_manager.reset_terminal()
                    sys.exit(1)
                return (not upload), meta
            if slot_decision is not None and slot_decision.conflicts:
                self._show_slot_decision(slot_decision, meta)
            # Slot rules may find a release the upload replaces even when the basic check finds no dupes.
            slot_candidates = trump_candidates([]) if trump_reports.slot_trumps(slot_decision) else []
            if slot_candidates and await self._review_trump(meta, tracker_name, get_tracker(), slot_candidates, _format_dupe) is ReviewOutcome.SKIP_UPLOAD:
                return True, meta
            logger.debug(f"[green]No dupes found at[/green] [yellow]{tracker_name}[/yellow]")
            return False, meta
        tracker_class = get_tracker()
        try:
            tracker_rename = await tracker_class.get_name(meta)
        except Exception:
            tracker_rename = None
        display_name: str | None = None
        if tracker_rename is not None:
            if isinstance(tracker_rename, dict) and "name" in tracker_rename:
                tracker_rename_dict = cast(dict[str, Any], tracker_rename)
                display_name = str(tracker_rename_dict.get("name", ""))
            elif isinstance(tracker_rename, str):
                display_name = tracker_rename

        if meta.dupe is False and meta.season_pack_exists and bool(getattr(tracker_class, "reject_episode_if_season_pack_exists", False)):
            pack_name = meta.season_pack_name or "matching season pack"
            logger.info(f"[bold red]{tracker_name}: {pack_name} already contains this episode. Skipping individual episode upload.[/bold red]", extra={"ua_gui": False})
            webui_events.notice("attention", f"{pack_name} already contains this episode, so the episode is not uploaded.", tracker=tracker_name)
            return True, meta

        # Show naming change before dupe prompts so user knows what the final name will be
        pass

        if slot_decision is not None:
            self._show_slot_decision(slot_decision, meta)
        else:
            self._show_slot_fallback(meta, tracker_name)

        if interactive:
            dupe_text = _format_dupes_list(dupes_list)
            candidates = trump_candidates(dupes_list)
            trump_outcome = ReviewOutcome.DECLINED
            if candidates:
                trump_outcome = await self._review_trump(meta, tracker_name, tracker_class, candidates, _format_dupe)
                if trump_outcome is ReviewOutcome.DECLINED and meta.tv_pack:
                    # Episodes inside the season pack are only listed for trumping; they never match the pack itself.
                    episodes = [cast(DupeEntry, episode) for episode in cast(list[Any], meta.get(f"{tracker_name}_matched_episode_ids") or []) if isinstance(episode, dict)]
                    matched_ids: set[Any] = {episode.get("id") for episode in episodes if episode.get("id")}
                    dupes_list = [d for d in dupes_list if not (isinstance(d, dict) and d.get("id") in matched_ids)]
                    meta[f"{tracker_name}_matched_episode_ids"] = []

            if trump_outcome is not ReviewOutcome.DECLINED:
                upload = trump_outcome is ReviewOutcome.PLANNED
                meta.we_asked = True
            else:
                if meta.filename_match and meta.file_count_match:
                    logger.info(f"[bold red]Exact match found! - {meta.filename_match}[/bold red]", extra={"ua_gui": False})
                    exact_dupes = [entry for entry in dupes_list if isinstance(entry, dict) and f"{entry.get('name')} = {entry.get('link', None)}" == meta.filename_match]
                    webui_events.dupes(tracker_name, exact_dupes or dupes_list, source_size=meta.source_size, note="Exact match: this release is already on the site.")
                    if any(candidate.reason == trump_reports.EXACT_MATCH for candidate in candidates):
                        # On a tracker that takes trump reports, an exact match is only uploaded as a trump.
                        logger.info(f"[bold red]{tracker_name}: not uploading the exact match without a trump report.[/bold red]")
                        upload = False
                    else:
                        try:
                            upload = await self.prompt_yes_no(f"Upload to {tracker_name} anyway?", default=False)
                            meta.we_asked = True
                        except EOFError:
                            logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
                            await cleanup_manager.cleanup()
                            cleanup_manager.reset_terminal()
                            sys.exit(1)
                elif dupes_list:
                    # Rebuild dupe_text in case dupes was filtered after trump decline
                    dupe_text = _format_dupes_list(dupes_list)
                    if meta.season_pack_exists:
                        # Display only the matched season pack info from dupe_checking
                        season_pack_name = meta.season_pack_name
                        season_pack_link = meta.season_pack_link
                        season_pack_text = format_terminal_link(season_pack_name, season_pack_link, self.default_config) if season_pack_link else season_pack_name
                        logger.info(f"[yellow]Note: A season pack exists on {tracker_name}[/yellow]")
                        logger.info("[yellow]Ensure your upload is not part of that season pack, or is otherwise allowed.[/yellow]")
                        logger.info("")
                        logger.info(f"[bold cyan]{season_pack_text}[/bold cyan]")
                        webui_events.dupes(
                            tracker_name,
                            [{"name": season_pack_name, "link": season_pack_link}],
                            note="A season pack exists. Make sure this upload is not part of it, or is otherwise allowed.",
                        )
                    else:
                        logger.info(f"[bold blue]{tracker_name}[/bold blue]: Check if these are actually dupes:")
                        logger.info("")
                        logger.info(f"[bold cyan]{dupe_text}[/bold cyan]", extra={"highlighter": None})
                        webui_events.dupes(tracker_name, dupes_list, source_size=meta.source_size)
                    if meta.dupe is False:
                        try:
                            if meta.is_disc == "BDMV":
                                await self.ask_bdinfo_comparison(meta, dupes_list, tracker_name)
                            upload = await self.prompt_yes_no(f"Upload to {tracker_name} anyway?", default=slot_verdict is Verdict.ALLOW)
                            meta.we_asked = True
                        except EOFError:
                            logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
                            await cleanup_manager.cleanup()
                            cleanup_manager.reset_terminal()
                            sys.exit(1)
                    else:
                        upload = True
                else:
                    # dupes list was emptied after filtering (e.g., season pack declined trump, no other dupes)
                    upload = True

        elif meta.dupe is not False:
            upload = True
        elif slot_verdict is Verdict.ALLOW:
            # Unattended: a tracker with slot rules decides; REVIEW keeps the basic result.
            logger.info(f"[green]{tracker_name}: uploading, slot rules allow this release.[/green]")
            upload = True
        else:
            if slot_verdict is Verdict.BLOCK:
                logger.info(f"[bold red]{tracker_name}: skipping upload, slot rules recommend against it.[/bold red]", extra={"ua_gui": False})
            upload = False

        display_name = display_name if display_name is not None else meta.name
        display_name = display_name

        if tracker_name in ["BEYONDHD"]:
            logger.debug("[yellow]BEYONDHD cross seeding check[/yellow]")
            tracker_download_link = meta.get(f"{tracker_name}_matched_download")
            # Ensure display_name is a string before using 'in' operator
            if display_name:
                edition = meta.edition
                region = meta.region
                if edition and edition in display_name:
                    display_name = display_name.replace(f"{edition} ", "")
                if region and region in display_name:
                    display_name = display_name.replace(f"{region} ", "")
            for d in dupes_list:
                if isinstance(d, dict):
                    entry_name = str(d.get("name", "")).lower()
                    similarity = SequenceMatcher(None, entry_name, display_name.lower().strip()).ratio()
                    if similarity > 0.9 and meta.size_match and tracker_download_link:
                        meta[f"{tracker_name}_cross_seed"] = tracker_download_link
                        logger.debug(f"[bold red]Cross-seed link saved for {tracker_name}: {Redaction.redact_private_info(tracker_download_link)}.[/bold red]")
                        break

        elif meta.filename_match and meta.file_count_match:
            logger.debug(f"[yellow]{tracker_name} filename and file count cross seeding check[/yellow]")
            tracker_download_link = meta.get(f"{tracker_name}_matched_download")
            for d in dupes_list:
                if isinstance(d, dict) and tracker_download_link:
                    meta[f"{tracker_name}_cross_seed"] = tracker_download_link
                    logger.debug(f"[bold red]Cross-seed link saved for {tracker_name}: {Redaction.redact_private_info(tracker_download_link)}.[/bold red]")
                    break

        elif meta.size_match:
            logger.debug(f"[yellow]{tracker_name} size cross seeding check[/yellow]")
            tracker_download_link = meta.get(f"{tracker_name}_matched_download")
            for d in dupes_list:
                if isinstance(d, dict):
                    entry_name = str(d.get("name", "")).lower()
                    similarity = SequenceMatcher(None, entry_name, display_name.lower().strip()).ratio()
                    logger.debug(f"[debug] Comparing sizes with similarity {similarity:.4f}")
                    if similarity > 0.9 and tracker_download_link:
                        meta[f"{tracker_name}_cross_seed"] = tracker_download_link
                        logger.debug(f"[bold red]Cross-seed link saved for {tracker_name}: {Redaction.redact_private_info(tracker_download_link)}.[/bold red]")
                        break

        if upload is False:
            return True, meta
        for each in dupes_list:
            each_name = str(each.get("name")) if isinstance(each, dict) else each
            if each_name == meta.name:
                meta.name = f"{meta.name} DUPE?"

        return False, meta

    @staticmethod
    async def _review_trump(
        meta: Meta,
        tracker_name: str,
        tracker_class: Any,
        candidates: list[TrumpCandidate],
        describe: Callable[[DupeEntry], str],
    ) -> ReviewOutcome:
        """Ask the trump report questions; Ctrl+C exits like the other review questions."""
        try:
            return await trump_reports.review(meta, tracker_name, tracker_class, candidates, lambda entry: describe(dict(entry)))
        except EOFError:
            logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
            await cleanup_manager.cleanup()
            cleanup_manager.reset_terminal()
            sys.exit(1)

    async def ask_bdinfo_comparison(self, meta: Meta, dupes: list[DupeEntry | str], tracker_name: str) -> None:
        """
        Check if any duplicate has BDInfo content and ask the user
        if they want to perform a comparison.
        """
        possible = any(isinstance(entry, dict) and has_bdinfo_content(entry) for entry in dupes)

        if not possible:
            return

        question = f"Found BDInfo content in potential duplicates on {tracker_name}. Perform a comparison?"
        if await self.prompt_yes_no(question, default=True):
            warnings: list[str] = []
            results: list[str] = []

            for entry in dupes:
                if not isinstance(entry, dict):
                    continue

                warning_message, results_message = compare_bdinfo(meta, entry, tracker_name)

                if warning_message:
                    warnings.append(warning_message)
                if results_message:
                    results.append(results_message)

            if warnings:
                logger.info("")
                logger.info("\n\n".join(warnings))
                for warning_message in warnings:
                    webui_events.notice("attention", warning_message, tracker=tracker_name)

            if results:
                logger.info("")
                logger.info("\n".join(results))
                logger.info("")
                for results_message in results:
                    webui_events.notice("attention", results_message, tracker=tracker_name)

    async def get_confirmation(self, meta: Meta) -> bool:
        """Publish resolved release flags and review metadata before continuing."""
        # Changes from an earlier answer would no longer match this release's previews.
        meta.payload_edits = {}
        webui_events.update_item(personal_release=meta.personalrelease is True, run_options=dict(meta), artwork=dict(meta))
        confirm: bool = False
        lines: list[str | tuple[str, str]] = []
        missing_warning = "[bold red]⚠️ Missing[/bold red]"
        if meta.debug is True:
            lines.append("[bold red]DEBUG: True - Will not actually upload![/bold red]")
            lines.append(f"Prep material saved to {meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}")
        lines.append("")
        title_hint = {
            "BOOK": "Use --book-title.",
            "MUSIC": "Use --music-album.",
            "GAME": "Use --game-title.",
            "TV": "Check --tmdb or --imdb.",
            "MOVIE": "Check --tmdb or --imdb.",
        }.get(meta.category, "Check the release filename.")
        title = meta.title or _missing_with_hint(missing_warning, title_hint)
        year = meta.year or _missing_with_hint(missing_warning, "Use --year.")
        lines.append(("Title", f"{title} ({year})"))
        lines.append(("Category", meta.category or _missing_with_hint(missing_warning, "Use --category.")))
        edition = meta.edition
        keywords = ", ".join(meta.keywords) if meta.keywords else ""

        # BOOK
        if meta.category == "BOOK":
            author = meta.author or _missing_with_hint(missing_warning, "Use --author.")
            service = meta.service_longname or meta.service or _optional_hint("Use --service if applicable.")
            book_translator = meta.book_translator or ""
            publisher = meta.publisher or _optional_hint("Use --publisher if applicable.")
            book_language = meta.book_language or _missing_with_hint(missing_warning, "Use --book-language.")
            isbn = meta.isbn or _optional_hint("Use --isbn if applicable.")
            asin = meta.asin or _optional_hint("Use --asin if applicable.")
            narrator = meta.narrator or _missing_with_hint(missing_warning, "Use --book-narrator.")
            audiobook_duration_formatted = meta.audiobook_duration_formatted or _missing_with_hint(missing_warning, "Check the audiobook file metadata.")
            poster = "Found" if bool(meta.artwork_url or meta.artwork_path) else _missing_with_hint(missing_warning, "Use --poster.")
            comic = meta.comic
            manga = meta.manga
            magazine = meta.magazine
            newspaper = meta.newspaper

            def format_value(value: bool) -> str:
                return "[green]True[/green]" if value else "[purple]False[/purple]"

            lines.append(("Author", author))
            if book_translator:
                lines.append(("Translator", book_translator))
            lines.append(("Publisher", publisher))
            lines.append(("Language", book_language))
            lines.append(("Service", service))
            lines.append(("ISBN", isbn))
            lines.append(("ASIN", asin))
            if meta.asin:
                try:
                    audible_url_display = resolve_audible_url(
                        asin,
                        explicit_url=meta.audible_url,
                        domain=str(self.default_config.get("audible_domain", "") or ""),
                    ) or _optional_hint("Marketplace missing. Use --audible-url or set DEFAULT.audible_domain")
                except ValueError:
                    audible_url_display = "[yellow][italic]Invalid Audible URL or domain. Use --audible-url or set DEFAULT.audible_domain.[/italic][/yellow]"
                lines.append(("Audible URL", audible_url_display))
            lines.append(("Comic", format_value(comic)))
            lines.append(("Manga", format_value(manga)))
            lines.append(("Magazine", format_value(magazine)))
            lines.append(("Newspaper", format_value(newspaper)))
            if meta.audiobook:
                lines.append(("Narrator", narrator))
                lines.append(("Duration", audiobook_duration_formatted))
            lines.append(("Cover", poster))

        elif meta.category == "GAME":
            notes = "Inline description provided" if meta.description_inline else ""
            if not notes:
                notes = meta.description_link or meta.description_file or ""
                # don't leak links or file paths
                if notes:
                    notes = notes[:16] if notes.startswith("http") else f"./{Path(notes).name}"
            if meta.platform == "PC":
                notes = notes if notes else "[yellow][italic]Installation instructions missing. Use --description, -df, or -pb to add them.[/italic][/yellow]"

            game_subcategory_str = {"full_game": "Full Game", "full_game_dlc": "Full Game + DLC", "dlc": "DLC", "update": "Update"}.get(meta.game_subcategory, "Unknown")
            game_subcategory = (
                f"[italic]{meta.game_subcategory}[/italic] ({game_subcategory_str})"
                if meta.game_subcategory
                else _missing_with_hint(missing_warning, "Use --game-subcategory.")
            )
            version = meta.game_version or _missing_with_hint(missing_warning, "Use --game-version.")
            developer = meta.developer or _missing_with_hint(missing_warning, "Use --developer.")
            publisher = meta.publisher or _missing_with_hint(missing_warning, "Use --publisher.")
            platform = meta.platform or _missing_with_hint(missing_warning, "Use --platform.")
            poster = "Found" if bool(meta.artwork_url or meta.artwork_path) else _missing_with_hint(missing_warning, "Use --poster.")
            igdb_id = meta.igdb_id or "0"
            steam_url = meta.steam_url
            lines.append(("Subcategory", game_subcategory))
            lines.append(("Version", version))
            if notes:
                lines.append(("Notes", notes))
            lines.append(("Developer", developer))
            lines.append(("Publisher", publisher))
            lines.append(("Platform", platform))
            lines.append(("Cover", poster))
            if int(igdb_id) > 0:
                lines.append(("IGDB", str(igdb_id)))
            if steam_url:
                lines.append(("Steam", steam_url))
            if meta.languages:
                if isinstance(meta.languages, dict):
                    lang_items: list[str] = []
                    for lang, supports in meta.languages.items():
                        lang_items.append(f"{lang} ({'/'.join(supports)})")
                    lang_summary = ", ".join(lang_items)
                elif isinstance(meta.languages, list):
                    lang_summary = ", ".join(meta.languages)
                else:
                    lang_summary = str(meta.languages)
                lines.append(("Languages", lang_summary))
            else:
                lines.append(("Languages", _missing_with_hint(missing_warning, "Check game metadata or use --igdb.")))

        elif meta.category == "XXX":
            source = ""
            if meta.tpdb_id:
                source = f"ThePornDB {meta.tpdb_id}"
            elif meta.blvckout_id:
                source = f"BLVCKOUT {meta.blvckout_id}"
            lines.append(("Studio", meta.publisher or _optional_hint("Use --publisher.")))
            lines.append(("Release date", meta.release_date or _optional_hint("Use --tpdb to match a scene.")))
            lines.append(("Performers", ", ".join(meta.cast) if meta.cast else _optional_hint("Use --cast or --tpdb.")))
            lines.append(("Tags", keywords or _optional_hint("Use --keywords or --tpdb.")))
            has_cover = bool(meta.artwork_url or meta.artwork_path or meta.artwork_download_url)
            lines.append(("Cover", "Found" if has_cover else _optional_hint("A frame from the video will be used. Use --poster.")))
            lines.append(("Banner", "Found" if meta.artwork_banner_path or meta.artwork_banner_url else _optional_hint("Use --banner if applicable.")))
            lines.append(("Metadata", f"{source} {meta.xxx_source_url}".strip() if source else _optional_hint("Use --tpdb or --blvckout to match the release.")))

        if meta.category == "MUSIC":
            lines.extend(_music_confirmation_lines(meta, missing_warning))
        else:
            overview_hint = {
                "BOOK": "Use --overview.",
                "GAME": "Use --overview.",
            }.get(meta.category, "Add text with --description or --descfile.")
            if meta.overview:
                overview_line = f"{meta.overview[:60]}...."
            elif meta.category == "XXX":
                # The synopsis comes from ThePornDB or --overview; trackers that need text check it themselves.
                overview_line = _optional_hint("Use --overview or --tpdb.")
            else:
                overview_line = _missing_with_hint(missing_warning, overview_hint)
            lines.append(("Overview", overview_line))
            if meta.category == "TV" and not meta.tv_pack and meta.auto_episode_title:
                lines.append(("Episode Title", (meta.auto_episode_title)))
            if meta.category == "TV" and not meta.tv_pack and meta.overview_meta:
                lines.append(("Episode overview:", meta.overview_meta[:60] + "...."))
            genres = ", ".join(meta.genres)
            if not genres:
                genres = _optional_hint("Use --genres.")
            lines.append(("Genre", genres))
            if meta.category == "BOOK":
                lines.append(("Keywords", keywords or _optional_hint("Use --keywords if applicable.")))
            if meta.demographic != "":
                lines.append(("Demographic", meta.demographic))

            if meta.tmdb_id or 0 != 0:
                lines.append(("TMDB", f"https://www.themoviedb.org/{(meta.category or '').lower()}/{meta.tmdb_id}"))
            if meta.imdb_tt:
                lines.append(("IMDB", f"https://www.imdb.com/title/{meta.imdb_tt}"))
            if meta.tvdb_id or 0 != 0:
                lines.append(("TVDB", f"https://www.thetvdb.com/?id={meta.tvdb_id}&tab=series"))
            if meta.tvmaze_id or 0 != 0:
                lines.append(("TVMaze", f"https://www.tvmaze.com/shows/{meta.tvmaze_id}"))
            if meta.mal_id or 0 != 0:
                lines.append(("MAL", f"https://myanimelist.net/anime/{meta.mal_id}"))

            resolution = meta.resolution
            source = meta.source
            type_ = meta.type or ""
            tag = meta.tag or ""
            if tag and tag.startswith("-"):
                tag = tag[1:]
            region = meta.region or _missing_with_hint(missing_warning, "Use --region.")
            distributor = meta.distributor or _missing_with_hint(missing_warning, "Use --distributor.")
            edition = meta.edition

            lines.append(("Edition", edition or _optional_hint("Use --edition if applicable.")))
            is_video = meta.category in ("TV", "MOVIE", "XXX")
            lines.append(("Resolution", resolution or (_missing_with_hint(missing_warning, "Use --resolution.") if is_video else "")))
            # XXX files rarely name a source and nothing built for XXX uses it.
            source_hint = _optional_hint("Use --source if applicable.") if meta.category == "XXX" else _missing_with_hint(missing_warning, "Use --source.")
            lines.append(("Source", str(source) if source else (source_hint if is_video else "")))
            lines.append(("Type", type_ or (_missing_with_hint(missing_warning, "Use --type.") if is_video else "")))
            lines.append(("Group Tag", tag or ("" if meta.no_tag else _optional_hint("Use --tag if applicable."))))

            if meta.is_disc:
                lines.append(("Region", region))
                lines.append(("Distributor", distributor))

            if meta.freeleech != 0:
                lines.append(("Freeleech", str(meta.freeleech)))
        lines.append("")

        if meta.personalrelease is True:
            lines.append("[bold green]Personal Release![/bold green]")

        # Format and align labels and values
        max_label_len = 0
        for item in lines:
            if isinstance(item, tuple):
                label, _ = item
                if len(label) > max_label_len:
                    max_label_len = len(label)

        formatted_lines: list[str] = []
        for item in lines:
            if isinstance(item, tuple):
                label, value = item
                padding = f"[white]{'.' * (max_label_len - len(label))}[/white]"
                formatted_lines.append(f"[bold cyan]{label}[/bold cyan]{padding} {value}")
            else:
                formatted_lines.append(item)

        logger.info("\n".join(formatted_lines), extra={"highlighter": None, "ua_gui": False})
        # The GUI already shows the metadata in its preview; it only needs what is missing.
        missing_notices: list[dict[str, str]] = []
        for item in lines:
            if not isinstance(item, tuple) or missing_warning not in item[1]:
                continue
            if item[0] == "Title":
                # One line shows title and year; name only the part that is missing.
                if not meta.title:
                    missing_notices.append({"level": "attention", "text": f"Title is missing. {title_hint}"})
                if not meta.year:
                    missing_notices.append({"level": "attention", "text": "Year is missing. Use --year."})
                continue
            hint = webui_events.plain_text(item[1]).replace("⚠️ Missing", "", 1).strip()
            missing_notices.append({"level": "attention", "text": f"{item[0]} is missing. {hint}".strip()})
        webui_events.notice_group("confirm", missing_notices)

        if meta.unattended and not meta.unattended_confirm:
            if meta.debug is True:
                logger.info("[bold yellow]Unattended mode is enabled, skipping confirmation.[/bold yellow]")
            return True
        if bool(self.default_config.get("sfx_on_prompt", True)):
            play_prompt_sound()
        # Only runs nobody is watching in a terminal: the WebUI, or --unattended with --unattended-confirm.
        if webui_events.enabled() or meta.unattended:
            notifications.notify_waiting_for_input(meta, self.config)

        if meta.is_disc:
            meta.keep_folder = False

        if meta.keep_folder and meta.isdir:
            with webui_events.field_prompt(
                "Folder upload",
                {"Release": meta.name or meta.title, "Path": meta.path},
                hint="You specified --keep-folder. Uploading single files in folders might not be allowed.",
            ):
                kf_confirm = await self.prompt_yes_no(
                    "You specified --keep-folder. Uploading in folders might not be allowed. Proceed?",
                    default=False,
                )
            if not kf_confirm:
                logger.info("[bold red]Aborting...[/bold red]")
                exit()
        tracker_release_names: dict[str, str] = {}
        modq_enabled_in_config_trackers: list[str] = []
        payload_previews: dict[str, payload_preview.TrackerPreview] = {}
        unavailable_previews: list[str] = []
        blocked: set[str] = set()
        for tracker_name in meta.trackers:
            if tracker_name in ("MANUAL", "USENET"):
                continue
            with contextlib.suppress(Exception):
                tracker_class_factory = cast(Callable[..., Any], self.tracker_class_map.get(tracker_name))
                if not tracker_class_factory:
                    continue
                tracker_class = tracker_class_factory(config=self.config)
                # The GUI shows each tracker's upload form; it includes the name, so
                # get_name (which may ask a question) is not run a second time.
                preview = await self._payload_preview(tracker_class, tracker_name, meta, blocked=blocked) if webui_events.enabled() else None
                if preview is not None:
                    payload_previews[tracker_name] = preview
                elif webui_events.enabled() and hasattr(tracker_class, "get_payload_preview"):
                    unavailable_previews.append(tracker_name)
                try:
                    tracker_rename = preview.name if preview is not None and preview.name else await tracker_class.get_name(meta)
                    if isinstance(tracker_rename, dict) and len(tracker_rename) == 1:
                        tracker_rename = str(next(iter(tracker_rename.values())))
                except Exception as e:
                    logger.error(f"Error: {e}")
                    tracker_rename = None

                if preview is None and tracker_name in blocked and tracker_rename:
                    refreshed = await self._payload_preview(tracker_class, tracker_name, meta)
                    if refreshed is not None:
                        preview = refreshed
                        payload_previews[tracker_name] = refreshed
                        unavailable_previews.remove(tracker_name)
                        if refreshed.name:
                            tracker_rename = refreshed.name

                display_name = None
                if tracker_rename is not None:
                    if isinstance(tracker_rename, dict) and "name" in tracker_rename:
                        tracker_rename_dict = cast(dict[str, Any], tracker_rename)
                        display_name = str(tracker_rename_dict.get("name", ""))
                    elif isinstance(tracker_rename, str):
                        display_name = tracker_rename

                if display_name:
                    tracker_release_names[tracker_name] = display_name

                # Get modq trackers
                if self.config["TRACKERS"][tracker_name].get("modq") is True:
                    modq_enabled_in_config_trackers.append(tracker_name)

        if meta.modq:
            logger.info("[green]Will be sent to the moderation queue, if available.[/green]\n")
        elif modq_enabled_in_config_trackers:
            logger.info(f"[green]Will be sent to the moderation queue:[/green] {', '.join(modq_enabled_in_config_trackers)}\n")

        if tracker_release_names:
            logger.info(f"[bold]Base Name:[/bold] {escape(meta.name)}\n", extra={"highlighter": None})
            max_t_len = max(len(t) for t in tracker_release_names)
            for t_name, d_name in sorted(tracker_release_names.items()):
                prefix = f"{t_name}:".ljust(max_t_len + 1)
                logger.info(f"{prefix} {d_name}", extra={"highlighter": None, "markup": False})
                if t_name == "ANIMEZ":
                    # Keep the full checklist in the review details. Only flag issues specific to this release here.
                    review = meta.animez_review
                    for check in review.get("unresolved", []) + review.get("warnings", []):
                        logger.info(f"  {check}", extra={"markup": False})
            logger.info("")
        else:
            logger.info(f"[bold]Base Name:[/bold] {escape(meta.name)}\n", extra={"highlighter": None})

        run_options = confirm_options.available(meta, self.config) if webui_events.enabled() else []
        payloads, payload_choices, payload_notice = payload_preview.gui_payloads(payload_previews.values())
        context: dict[str, Any] = {"payloads": payloads, "payload_choices": payload_choices} if payloads else {}
        if unavailable_previews:
            # Say which trackers are missing instead of leaving them out silently.
            missing = f"No upload data to show for {', '.join(unavailable_previews)}; it is built at upload time."
            payload_notice = f"{payload_notice} {missing}".strip()
        if payload_notice:
            context["payload_notice"] = payload_notice
        with webui_events.prompt_context(kind="confirm", base_name=meta.name, release_names=tracker_release_names, debug=bool(meta.debug), run_options=run_options, **context):
            confirm, option_values = await self._ask_confirmation("Is this correct?") if run_options or payloads else (await self.prompt_yes_no("Is this correct?"), {})
        logger.info("")

        payload_edits = option_values.pop("payload_edits", None)
        if confirm and option_values:
            changed = confirm_options.apply(meta, run_options, option_values)
            if changed:
                logger.info(f"[green]Options changed in the Web UI:[/green] {escape(', '.join(changed))}")
                webui_events.update_item(personal_release=meta.personalrelease is True, run_options=dict(meta))
        if confirm and payload_edits:
            # Applied at upload time, after the options above, so they win for that tracker.
            for change in payload_preview.accept_edits(meta, payload_previews, payload_edits):
                logger.info(f"[green]Upload data changed in the Web UI:[/green] {escape(change)}", extra={"highlighter": None})

        if confirm:
            meta.ids_confirmed = True
            meta.confirmed_ids = upload_history.external_ids(meta)
            if (
                meta.original_imdb == meta.imdb_id
                and meta.original_tmdb == meta.tmdb_id
                and meta.original_mal == meta.mal_id
                and meta.original_tvmaze == meta.tvmaze_id
                and meta.original_tvdb == meta.tvdb_id
                and meta.original_category == meta.category
            ):
                logger.info("[bold yellow]Database ID's are correct![/bold yellow]")
                return True
            nfo_dir = Path(f"{meta.base_dir}/data")
            Path(nfo_dir).mkdir(parents=True, exist_ok=True)
            json_file_path = Path(nfo_dir) / "db_check.json"

            def imdb_url(imdb_id: Any) -> str | None:
                return f"https://www.imdb.com/title/tt{str(imdb_id).zfill(7)}" if imdb_id and str(imdb_id).isdigit() else None

            def tmdb_url(tmdb_id: Any, category: Any) -> str | None:
                return f"https://www.themoviedb.org/{str(category).lower()}/{tmdb_id}" if tmdb_id and category else None

            def tvdb_url(tvdb_id: Any) -> str | None:
                return f"https://www.thetvdb.com/?id={tvdb_id}&tab=series" if tvdb_id else None

            def tvmaze_url(tvmaze_id: Any) -> str | None:
                return f"https://www.tvmaze.com/shows/{tvmaze_id}" if tvmaze_id else None

            def mal_url(mal_id: Any) -> str | None:
                return f"https://myanimelist.net/anime/{mal_id}" if mal_id else None

            db_check_entry: dict[str, Any] = {
                "path": meta.path,
                "original": {
                    "imdb_id": (meta.original_imdb if meta.original_imdb is not None else "N/A"),
                    "imdb_url": imdb_url(meta.original_imdb),
                    "tmdb_id": (meta.original_tmdb if meta.original_tmdb is not None else "N/A"),
                    "tmdb_url": tmdb_url(meta.original_tmdb, meta.original_category),
                    "tvdb_id": (meta.original_tvdb if meta.original_tvdb is not None else "N/A"),
                    "tvdb_url": tvdb_url(meta.original_tvdb),
                    "tvmaze_id": (meta.original_tvmaze if meta.original_tvmaze is not None else "N/A"),
                    "tvmaze_url": tvmaze_url(meta.original_tvmaze),
                    "mal_id": (meta.original_mal if meta.original_mal is not None else "N/A"),
                    "mal_url": mal_url(meta.original_mal),
                    "category": (meta.original_category if meta.original_category is not None else "N/A"),
                },
                "changed": {
                    "imdb_id": (meta.imdb_id if meta.imdb_id is not None else "N/A"),
                    "imdb_url": imdb_url(meta.imdb_id),
                    "tmdb_id": (meta.tmdb_id if meta.tmdb_id is not None else "N/A"),
                    "tmdb_url": tmdb_url(meta.tmdb_id, meta.category),
                    "tvdb_id": (meta.tvdb_id if meta.tvdb_id is not None else "N/A"),
                    "tvdb_url": tvdb_url(meta.tvdb_id),
                    "tvmaze_id": (meta.tvmaze_id if meta.tvmaze_id is not None else "N/A"),
                    "tvmaze_url": tvmaze_url(meta.tvmaze_id),
                    "mal_id": (meta.mal_id if meta.mal_id is not None else "N/A"),
                    "mal_url": mal_url(meta.mal_id),
                    "category": (meta.category if meta.category is not None else "N/A"),
                },
                "tracker": (meta.matched_tracker if meta.matched_tracker is not None else "N/A"),
            }

            # Append to JSON file (as a list of entries)
            db_data_list: list[dict[str, Any]] = []
            if Path(json_file_path).exists():
                async with aiofiles.open(json_file_path, encoding="utf-8") as f:
                    try:
                        file_contents = await f.read()
                        if file_contents:
                            parsed_data = json.loads(file_contents)
                            if isinstance(parsed_data, list):
                                db_data_list = cast(list[dict[str, Any]], parsed_data)
                    except Exception:
                        db_data_list = []
            db_data_list.append(db_check_entry)

            async with aiofiles.open(json_file_path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(db_data_list, indent=2, ensure_ascii=False))
            return True

        return confirm
