# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""
MyAnonamouse has no upload API, and rule 1.7 forbids automating any site
function that its API documentation does not list, explicitly including AI
assistants and browser agents. This tracker therefore never sends the upload
form. Its only requests go to "Torrent Search (JSON)", which that documentation
lists: at most five searches, one at a time with a pause, to find duplicates.
It creates the .torrent with the user's personal announce URL and writes the
site's "JSON fast fillout" object, filled in from the release metadata. The Web
UI shows every value before the upload and can change it; only values that
could not be detected are asked. The user pastes the JSON into the upload page,
reviews the form (and can still change anything there) and submits it themselves.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from torf import Torrent

from src import payload_preview
from src.console import console, logger
from src.manual_input import Choice, Question, ask
from src.mediainfo import run_mediainfo
from src.meta import Meta
from src.myanonamouse import mam_session_cookie, search_torrents
from src.trackers import myanonamouse_rules as rules
from src.trackers.common import Common

SKIP = object()
# Each flag is its own checkbox in the Web UI preview.
FLAG_PREFIX = "flag_"

LABELS: dict[str, str] = {
    "mediaType": "Media type",
    "main_cat": "Main type",
    "categories": "Categories",
    "title": "Title",
    "subtitle": "Subtitle",
    "authors": "Authors",
    "narrators": "Narrators",
    "series": "Series",
    "series_number": "Series number",
    "language": "Language",
    "isbn": "ISBN/ASIN",
    "tags": "Tags",
    "description": "Description",
    "thumbnail": "Poster URL",
}
HINTS: dict[str, str] = {
    "title": "Only the full title in the book's language; English titles use MLA title case. No author, series number, format or bitrate.",
    "series": "Official series only, in the book's language, MLA case, without the word 'series' or a book number. Periodicals use the publication title.",
    "series_number": "Leave empty for an unnumbered series; never invent numbering.",
    "isbn": "Must be the identifier of this exact edition.",
    "tags": "Mandatory. Do not repeat fields such as author, narrator or file type. Note any quality improvement of a duplicate format (rule 8.3).",
    "description": "Mandatory: a summary of the content, such as the publisher description.",
    "thumbnail": "Must end in .jpg or similar and be hosted on a major book site; image hosts usually fail.",
    "people": 'One person per entry, "First name Last name", separated by semicolons. No "Various"/"Unknown", honorifics or credentials.',
}


LANGUAGE_HINT = (
    "Primary language of the upload. MyAnonamouse splits Portuguese, Spanish and Chinese into variants. "
    "To skip this question, run with --book-language pt-BR (or es-ES, es-419, yue), "
    '--answer myanonamouse.language="Brazilian Portuguese", or set preferred_languages in the MYANONAMOUSE config.'
)


def _int(value: Any) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        return 0


# The Web UI cannot empty a field that had a value, so this clears an optional one.
CLEAR = "-"


def _cleared(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text == CLEAR else text


@dataclass(frozen=True)
class SearchResult:
    candidates: list[rules.Candidate]
    complete: bool
    total: int


# Search results per release, so the upload step shows them without searching again.
_SEARCH_RESULTS: dict[str, SearchResult] = {}


def _is_clear_duplicate(candidate: rules.Candidate, audiobook: bool) -> bool:
    reasons = set(candidate.reasons)
    return "same title" in reasons and "same author" in reasons and candidate.main_cat == (13 if audiobook else 14)


class MyAnonamouse:
    """MyAnonamouse: books, audiobooks, comics and periodicals; manual upload only."""

    tracker = "MYANONAMOUSE"
    display_name = "MyAnonamouse"
    auth_type = "other_api"
    source_flag = "MyAnonamouse"
    base_url = "https://www.myanonamouse.net"
    upload_url = rules.UPLOAD_PAGE
    forum_link = rules.RULES_PAGE
    banned_groups = ("",)
    supported_categories = ("BOOK",)

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.tracker_config: dict[str, Any] = config.get("TRACKERS", {}).get(self.tracker, {}) or {}
        self.common = Common(config)

    # ------------------------------------------------------------------ helpers

    def _tmp_dir(self, meta: Meta) -> Path:
        return Path(meta.base_dir) / "tmp" / meta.uuid

    def _announce_url(self) -> str:
        return str(self.tracker_config.get("announce_url") or "").strip()

    def _question(self, key: str, kind: Any, prompt: str, **kwargs: Any) -> Question:
        # Answers are never remembered between runs: every value is confirmed again.
        return Question(key=f"myanonamouse.{key}", kind=kind, prompt=prompt, tracker=self.tracker, remember=False, **kwargs)

    def _log(self, message: str) -> None:
        logger.info(f"{self.tracker}: {message}")

    async def _ask(self, meta: Meta, question: Question) -> Any:
        """Ask a question; an empty answer to a mandatory question stops the preparation."""
        answer = await ask(meta, question)
        if answer is None:
            self._log(f"[yellow]No answer for {question.title or question.key}; stopping.[/yellow]")
            return SKIP
        return answer

    # ------------------------------------------------------------- tracker API

    async def get_name(self, meta: Meta) -> dict[str, str]:
        return {"name": (meta.book_title or meta.title or meta.name or "").strip()}

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The fast fillout as detected: every value can be changed here, and empty ones are asked at upload."""
        form = self._detect(meta)
        none = "none"
        missing = ("", "Not detected (asked at upload)")
        specs = {
            "mediaType": payload_preview.choice(LABELS["mediaType"], rules.MEDIA_TYPES, role=none),
            "main_cat": payload_preview.choice(LABELS["main_cat"], [missing, *rules.MAIN_TYPES.items()], role=none),
            "categories": payload_preview.text("Categories (names or ids, comma-separated)", role=none),
            "title": payload_preview.text(LABELS["title"], role=none),
            "subtitle": payload_preview.text(f"{LABELS['subtitle']} ({CLEAR} for none)", role=none),
            "authors": payload_preview.text("Authors (semicolon-separated)", max_length=500, role=none),
            "narrators": payload_preview.text(f"Narrators (semicolon-separated, {CLEAR} for none)", max_length=500, role=none),
            "series": payload_preview.text(f"{LABELS['series']} ({CLEAR} for none)", role=none),
            "series_number": payload_preview.text(f"{LABELS['series_number']} ({CLEAR} for none)", max_length=40, role=none),
            "language": payload_preview.choice(LABELS["language"], [missing, *sorted(rules.LANGUAGES.items(), key=lambda item: item[1])], role=none),
            "isbn": payload_preview.text(f"{LABELS['isbn']} ({CLEAR} for none)", max_length=40, role=none),
            "tags": payload_preview.text(LABELS["tags"], max_length=500, role=none),
            "description": payload_preview.text(LABELS["description"], max_length=4000, role=none),
            "thumbnail": payload_preview.text(f"{LABELS['thumbnail']} ({CLEAR} for none)", max_length=500, role=none),
            **{f"{FLAG_PREFIX}{key}": payload_preview.flag(f"Flag: {label}", role=none) for key, label in rules.FLAGS.items()},
        }
        if form["mediaType"] != 1:
            for key in ("narrators", f"{FLAG_PREFIX}abridged"):
                form.pop(key)
        preview = payload_preview.describe(
            self.tracker,
            form,
            specs,
            deferred={"mediaInfo": "Made from one audio file at upload time"} if form["mediaType"] == 1 else None,
            name=str(form["title"]),
        )
        notes = {key: "; ".join(messages) for key, messages in self._warnings(form, list(meta.filelist)).items()}
        if form["mediaType"] == 1:
            notes["categories"] = "; ".join(filter(None, (notes.get("categories"), "full cast or dramatised audiobooks need Dramatization/Full Cast")))
        for item in preview.fields:
            if item.key == "description" and item.kind == "readonly" and "description" not in notes:
                notes["description"] = "Kept as it is; change or format it in the saved JSON or the upload form"
            if item.key in notes and not item.note:
                item.note = notes[item.key]
        return preview

    async def search_existing(self, meta: Meta, _disctype: str | None = None) -> list[dict[str, Any]]:
        """Search for copies of this book; every result is also shown again before the fast fillout is made."""
        result = await self._search(meta)
        if result is None:
            return []
        return [
            {
                "name": f"{c.title} by {', '.join(c.authors)}" if c.authors else c.title,
                "size": c.size,
                "link": c.link,
                "id": c.id,
                "type": "audiobook" if c.main_cat == 13 else (c.filetypes[0] if c.filetypes else ""),
                "flags": ["VIP"] if c.vip else [],
            }
            for c in rules.likely_duplicates(result.candidates)
        ]

    def _search_inputs(self, meta: Meta) -> tuple[str, list[str], str, str, str]:
        """Title, authors, series, a file name and ISBN to search with, from the release metadata."""
        title = (meta.book_title or meta.title or "").strip()
        authors = [a["name"] for a in meta.audible_authors if a.get("name")] or ([meta.author] if meta.author else [])
        stems = [Path(path).stem for path in sorted(meta.filelist, key=lambda p: len(Path(p).stem), reverse=True)]
        # A file name only helps when it says something ("01" or "Chapter 3" does not).
        stem = next((s for s in stems if len(rules.search_text(s).split()) >= 3), "")
        return title, authors, (meta.book_series or "").strip(), stem, (meta.isbn or "").strip()

    async def _search(self, meta: Meta) -> SearchResult | None:
        """Run the duplicate searches once per release; None when they cannot run."""
        key = f"{meta.base_dir}|{meta.uuid}"
        if key in _SEARCH_RESULTS:
            return _SEARCH_RESULTS[key]
        api_key = mam_session_cookie(self.config)
        if not api_key:
            self._log("[yellow]DEFAULT > mam_api_key is not set, so duplicates are not searched. Search the site yourself before uploading.[/yellow]")
            return None
        title, authors, series, stem, isbn = self._search_inputs(meta)
        queries = rules.build_queries(title=title, authors=authors, series=series, file_stem=stem)
        if not queries:
            self._log("[yellow]No title or author to search for; search the site yourself.[/yellow]")
            return None

        found: dict[int, rules.Candidate] = {}
        complete = True
        for index, query in enumerate(queries):
            if index:
                # One request at a time, with a pause, as the site asks of automation.
                await asyncio.sleep(rules.SEARCH_PAUSE_SECONDS)
            try:
                items = await search_torrents(query.payload(), api_key)
            except Exception as e:
                self._log(f"[red]Search by {query.why} failed: {e}. The remaining searches were skipped.[/red]")
                complete = False
                break
            for item in items:
                parsed = rules.parse_candidate(item)
                if parsed is not None and parsed.id not in found:
                    found[parsed.id] = rules.score_candidate(parsed, title=title, authors=authors, isbn=isbn, audiobook=meta.audiobook)
            logger.debug(f"{self.tracker}: search {index + 1}/{len(queries)} by {query.why}: {len(items)} result(s)")
            if any(_is_clear_duplicate(c, meta.audiobook) for c in found.values()):
                # The same book by the same author is already there: more searches add nothing.
                break

        result = SearchResult(list(found.values()), complete, len(found))
        _SEARCH_RESULTS[key] = result
        return result

    def _show_candidates(self, meta: Meta, result: SearchResult) -> None:
        likely = rules.likely_duplicates(result.candidates)
        if not likely:
            self._log(f"[green]No likely duplicate among {result.total} search result(s).[/green]")
            return
        lines: list[str] = []
        for c in likely[:15]:
            details = " | ".join(
                part
                for part in (
                    ", ".join(c.authors),
                    c.category,
                    " ".join(c.filetypes),
                    c.language,
                    "VIP" if c.vip else "not VIP",
                    f"added {c.added}" if c.added else "",
                    ", ".join(c.reasons),
                )
                if part
            )
            lines.append(f"  {c.link}  {c.title}\n      {details}")
        more = f"\n  ...and {len(likely) - 15} more" if len(likely) > 15 else ""
        self._log(f"[yellow]Possible duplicates ({len(likely)} of {result.total} results):[/yellow]\n" + "\n".join(lines) + more)
        main_cat = 13 if meta.audiobook else 14
        if earliest := rules.earliest_in_main_cat(likely, main_cat):
            self._log(
                f"[yellow]Earliest {earliest.main_cat_name} copy: {earliest.link} ({'VIP' if earliest.vip else 'not VIP'}). "
                "If this is the same title, your upload's VIP status must match it (rule 6.1).[/yellow]"
            )

    async def get_additional_checks(self, meta: Meta) -> bool:
        if not rules.ANNOUNCE_PATTERN.match(self._announce_url()):
            self._log("[bold red]Set TRACKERS > MYANONAMOUSE > announce_url to the personal announce URL shown on the upload page (Info for creating torrent).[/bold red]")
            return False
        if meta.source_size and meta.source_size >= rules.MAX_TORRENT_BYTES:
            self._log("[bold red]Torrents of 20 GiB or more are blocked from upload (rule 6.1).[/bold red]")
            return False
        return True

    # ---------------------------------------------------------------- torrent

    async def _make_torrent(self, meta: Meta) -> tuple[Path, list[str]] | None:
        """Create [MYANONAMOUSE].torrent and check it against rule 6.1; returns its path and file list."""
        await self.common.create_torrent_for_upload(meta, self.tracker, self.source_flag, announce_url=self._announce_url())
        path = self._tmp_dir(meta) / f"[{self.tracker}].torrent"
        torrent = await asyncio.to_thread(Torrent.read, str(path))
        errors = torrent_errors(torrent.metainfo, self._announce_url(), int(torrent.size))
        if errors:
            self._log("[bold red]The .torrent does not meet rule 6.1:[/bold red]\n  - " + "\n  - ".join(errors))
            return None
        files = [str(Path(*file.parts)) for file in torrent.files]
        return path, files

    # -------------------------------------------------------------- detection

    @staticmethod
    def _genres(meta: Meta) -> list[str]:
        items: list[str] = []
        for source in (meta.genres, meta.keywords):
            values = [source] if isinstance(source, str) else list(source or [])
            items.extend(str(value).strip() for value in values if str(value).strip())
        return list(dict.fromkeys(items))

    @classmethod
    def _category_genres(cls, meta: Meta) -> list[str]:
        """The genres plus every name in Audible's category paths, for finding categories."""
        names = [str(name).strip() for path in meta.audible_categories for name in path if str(name).strip()]
        return list(dict.fromkeys([*cls._genres(meta), *names]))

    @classmethod
    def _detect_main_type(cls, meta: Meta) -> int | None:
        """Audible's own categories decide first; the genres and keywords when they do not."""
        return rules.audible_main_type(meta.audible_categories) or rules.detect_main_type(cls._genres(meta))

    @staticmethod
    def _detected_authors(meta: Meta) -> list[str]:
        names = [a["name"].strip() for a in meta.audible_authors if a.get("name", "").strip()]
        return list(dict.fromkeys(names)) or rules.split_people(meta.author or "")

    def _detect(self, meta: Meta) -> dict[str, Any]:
        """The upload form as the release metadata fills it in; empty values are asked at upload time.

        Values are flat strings and ids, the same shape the Web UI preview shows
        and edits, so its changes apply here unchanged.
        """
        genres = self._genres(meta)
        media_type = rules.default_media_type(audiobook=meta.audiobook, comic=meta.comic, manga=meta.manga, periodical=bool(meta.magazine or meta.newspaper))
        main_type = self._detect_main_type(meta)
        categories = rules.detect_categories(self._category_genres(meta), main_type, media_type) if main_type else []
        title, subtitle = rules.split_subtitle(meta.book_title or meta.title or "")
        periodical = media_type == 7
        isbn = (meta.isbn or "").strip() or (f"ASIN:{meta.asin.strip()}" if meta.asin else "")
        abridged = media_type == 1 and (meta.edition or "").strip().casefold() == "abridged"
        return {
            "mediaType": media_type,
            "main_cat": main_type or "",
            "categories": rules.category_names(categories),
            "title": title,
            "subtitle": subtitle,
            "authors": "" if periodical else "; ".join(self._detected_authors(meta)),
            "narrators": "; ".join(rules.split_people(meta.narrator or "")) if media_type == 1 else "",
            "series": (meta.book_series or "").strip(),
            "series_number": str(meta.book_series_index or "").strip(),
            "language": self._detect_language(meta) or "",
            "isbn": isbn,
            "tags": rules.default_tags(genres, categories),
            "description": (meta.overview or "").strip(),
            "thumbnail": meta.artwork_url if meta.artwork_url.startswith("https://") else "",
            **{f"{FLAG_PREFIX}{key}": "1" if key == "abridged" and abridged else "0" for key in rules.FLAGS},
        }

    def _preferred_languages(self) -> list[int]:
        """The variants set in the config (preferred_languages), as language ids."""
        raw: object = self.tracker_config.get("preferred_languages") or []
        values: list[object] = [raw] if isinstance(raw, (str, int)) else list(cast(list[object], raw)) if isinstance(raw, list) else []
        found = [rules.language_id(value) for value in values if isinstance(value, (str, int))]
        return [lid for lid in found if lid is not None]

    def _detect_language(self, meta: Meta) -> int | None:
        store = urlsplit(meta.audible_url).hostname or ""
        return rules.detect_language(meta.book_language, meta.book_language_iso, store=store, preferred=self._preferred_languages())

    def _form(self, meta: Meta) -> dict[str, Any]:
        """The detected form with the changes made in the Web UI."""
        return payload_preview.apply_payload_edits(meta, self.tracker, self._detect(meta))

    @staticmethod
    def _warnings(form: dict[str, Any], files: list[str]) -> dict[str, list[str]]:
        """Rule warnings per field of a flat form: values to check, not reasons to stop."""
        warnings: dict[str, list[str]] = {}

        def add(key: str, messages: list[str]) -> None:
            if messages:
                warnings.setdefault(key, []).extend(messages)

        media_type = _int(form.get("mediaType"))
        main_type = _int(form.get("main_cat"))
        if media_type in rules.MEDIA_TYPES and files:
            add("mediaType", rules.format_errors(media_type, files))
        if not main_type:
            add("main_cat", ["not detected from the genres"])
        categories_text = str(form.get("categories") or "")
        if not categories_text:
            add("categories", ["not detected from the genres"])
        elif main_type in rules.MAIN_TYPES and media_type in rules.MEDIA_TYPES:
            parsed = rules.parse_categories(categories_text, main_type, media_type)
            add("categories", [parsed] if isinstance(parsed, str) else rules.category_errors(parsed, main_type, media_type))
        title = str(form.get("title") or "")
        add("title", rules.title_errors(title))
        if forbidden := rules.forbidden_title(title):
            add("title", [f"'{forbidden}' content is forbidden (rule 10.3)"])
        authors = rules.split_people(str(form.get("authors") or ""))
        narrators = rules.split_people(str(form.get("narrators") or ""))
        for key, people in (("authors", authors), ("narrators", narrators)):
            add(key, [f"{person}: {error}" for person in people for error in rules.person_errors(person)])
        if not authors and media_type != 7:
            add("authors", ["mandatory"])
        if forbidden := rules.forbidden_author([*authors, *narrators]):
            add("authors", [f"uploads of {forbidden} are forbidden (rule 10.2)"])
        add("authors", [f"{author}: {reason} (rule 10.2)" for author, reason in rules.restricted_authors(authors).items()])
        series = str(form.get("series") or "")
        if series:
            add("series", rules.series_errors(series))
        elif media_type == 7:
            add("series", ["periodicals use the publication title as the series name"])
        if not form.get("language"):
            add("language", ["not detected: pick the variant here, or use --book-language pt-BR / es-ES / es-419 or preferred_languages in the config"])
        for key in ("tags", "description"):
            if not str(form.get(key) or "").strip():
                add(key, ["mandatory"])
        thumbnail = str(form.get("thumbnail") or "")
        if thumbnail and not thumbnail.startswith("https://"):
            add("thumbnail", ["must be an https link to the image"])
        return warnings

    # ---------------------------------------------------------------- answers

    @staticmethod
    def _needs(meta: Meta, key: str, missing: bool) -> bool:
        """Ask a question when its value is missing, or when --answer gave one for it."""
        return missing or f"myanonamouse.{key}" in meta.answers

    async def _resolve(self, meta: Meta, form: dict[str, Any]) -> dict[str, Any] | None:
        """Ask only for the values that were neither detected nor set in the Web UI; None stops."""
        media_type = _int(form.get("mediaType"))
        if self._needs(meta, "media_type", media_type not in rules.MEDIA_TYPES):
            answer = await self._ask(
                meta,
                self._question(
                    "media_type",
                    "choice",
                    "Media type of this upload:",
                    title="Media type",
                    choices=tuple(Choice(str(mid), name) for mid, name in rules.MEDIA_TYPES.items()),
                    hint="Uploads of different media types must be separate torrents (rule 6.1).",
                ),
            )
            if answer is SKIP:
                return None
            media_type = int(answer)
        form["mediaType"] = media_type

        main_type = _int(form.get("main_cat"))
        if self._needs(meta, "main_type", main_type not in rules.MAIN_TYPES):
            answer = await self._ask(
                meta,
                self._question(
                    "main_type",
                    "choice",
                    "Fiction or Nonfiction?",
                    title="Main type",
                    choices=tuple(Choice(str(tid), name) for tid, name in rules.MAIN_TYPES.items()),
                    summary={"Title": form.get("title") or "", "Genres": ", ".join(self._category_genres(meta)) or "none found"},
                ),
            )
            if answer is SKIP:
                return None
            main_type = int(answer)
        form["main_cat"] = main_type

        categories = rules.parse_categories(str(form.get("categories") or ""), main_type, media_type)
        if categories == []:
            # The main type was asked, or changed in the Web UI: detect again for it.
            categories = rules.detect_categories(self._category_genres(meta), main_type, media_type)
        invalid = isinstance(categories, str) or not categories or bool(rules.category_errors(categories, main_type, media_type))
        if self._needs(meta, "categories", invalid):
            asked = await self._ask_categories(meta, main_type, media_type, categories if isinstance(categories, str) else "")
            if asked is None:
                return None
            categories = asked
        form["categories"] = categories
        if not str(form.get("tags") or "").strip():
            form["tags"] = rules.default_tags(self._genres(meta), cast(list[int], categories))

        for key, title, prompt, mandatory in (
            ("title", "Title", "Title (Torrent Titles Guide):", True),
            ("subtitle", "Subtitle", "Subtitle (empty for none):", False),
            ("series", "Series", "Series name (empty for none):", media_type == 7),
            ("series_number", "Series number", "Number(s) in the series (empty if unnumbered):", False),
            ("isbn", "ISBN/ASIN", "ISBN, or ASIN:<id> (empty for none):", False),
            ("tags", "Tags", "Tags:", True),
            ("description", "Description", "Description (you can format it further in the upload form):", True),
            ("thumbnail", "Poster URL", "Poster URL (empty to upload the image yourself):", False),
        ):
            value = _cleared(form.get(key))
            if self._needs(meta, key, mandatory and not value):
                answer = await self._ask(meta, self._question(key, "text", prompt, title=title, default=value or None, empty_ok=not mandatory, hint=HINTS.get(key, "")))
                if answer is SKIP:
                    return None
                value = str(answer).strip()
                if mandatory and not value:
                    return None
            form[key] = value

        for key, title, mandatory in (("authors", "Authors", media_type != 7), ("narrators", "Narrators", False)):
            people = rules.split_people(_cleared(form.get(key))) if key == "authors" or media_type == 1 else []
            if (key == "authors" or media_type == 1) and self._needs(meta, key, mandatory and not people):
                answer = await self._ask(
                    meta,
                    self._question(key, "list", f"{title} (semicolon-separated):", title=title, default=people or None, empty_ok=not mandatory, hint=HINTS["people"]),
                )
                if answer is SKIP:
                    return None
                people = [str(person) for person in answer]
                if mandatory and not people:
                    return None
            form[key] = people

        language = _int(form.get("language"))
        if self._needs(meta, "language", language not in rules.LANGUAGES):
            answer = await self._ask(
                meta,
                self._question(
                    "language",
                    "choice",
                    "Language of the upload:",
                    title="Language",
                    choices=self._language_choices(meta),
                    summary={"Release language": meta.book_language or "unknown"},
                    hint=LANGUAGE_HINT,
                ),
            )
            if answer is SKIP:
                return None
            language = int(answer)
        form["language"] = language

        flags = [key for key in rules.FLAGS if str(form.get(f"{FLAG_PREFIX}{key}")) == "1" and (key != "abridged" or media_type == 1)]
        if "myanonamouse.flags" in meta.answers:
            by_key = {key.casefold(): key for key in rules.FLAGS}

            def validate(values: list[str]) -> str | None:
                unknown = [value for value in values if value.casefold() not in by_key and value.casefold() != "none"]
                return f"Unknown flag(s): {', '.join(unknown)}. Use {', '.join(rules.FLAGS)} or none" if unknown else None

            answer = await self._ask(meta, self._question("flags", "list", "Flags (comma-separated, or none):", title="Flags", empty_ok=True, validate=validate))
            if answer is SKIP:
                return None
            flags = [by_key[value.casefold()] for value in answer if value.casefold() in by_key]
        form["flags"] = flags
        return form

    @staticmethod
    def _language_choices(meta: Meta) -> tuple[Choice, ...]:
        """Only the variants of an ambiguous release language; every language otherwise."""
        ids = rules.language_variants(meta.book_language) or tuple(sorted(rules.LANGUAGES, key=lambda lid: rules.LANGUAGES[lid]))
        return tuple(Choice(str(lid), rules.LANGUAGES[lid]) for lid in ids)

    async def _ask_categories(self, meta: Meta, main_type: int, media_type: int, problem: str) -> list[int] | None:
        available = rules.categories_for(main_type, media_type)
        if problem:
            self._log(f"[yellow]Categories: {problem}.[/yellow]")
        self._log(f"Categories for {rules.MAIN_TYPES[main_type]} {rules.MEDIA_TYPES[media_type]}:\n" + "\n".join(f"  {c.id:>3}  {c.name}" for c in available))

        def validate(values: list[str]) -> str | None:
            parsed = rules.parse_categories(values, main_type, media_type)
            if isinstance(parsed, str):
                return parsed
            errors = rules.category_errors(parsed, main_type, media_type)
            return "; ".join(errors) if errors else None

        answer = await self._ask(
            meta,
            self._question(
                "categories",
                "list",
                "Category ids or names (comma-separated):",
                title="Categories",
                hint="If the series is already on the site, match its categories.",
                summary={"Genres": ", ".join(self._category_genres(meta)) or "none found"},
                validate=validate,
            ),
        )
        if answer is SKIP:
            return None
        parsed = rules.parse_categories(answer, main_type, media_type)
        return parsed if isinstance(parsed, list) else None

    async def _check_content(self, meta: Meta, form: dict[str, Any], files: list[str]) -> bool:
        """Stop on what the rules forbid; everything else is only a warning."""
        if errors := rules.format_errors(form["mediaType"], files):
            self._log("[bold red]These files are not allowed (rules 6.5 and 8.2):[/bold red]\n  - " + "\n  - ".join(errors))
            return False
        if forbidden := rules.forbidden_title(form["title"]):
            self._log(f"[bold red]'{forbidden}' content is forbidden (rule 10.3).[/bold red]")
            return False
        if forbidden := rules.forbidden_author([*form["authors"], *form["narrators"]]):
            self._log(f"[bold red]Uploads of {forbidden} are forbidden (rule 10.2).[/bold red]")
            return False
        for author, reason in rules.restricted_authors(form["authors"]).items():
            self._log(f"[yellow]{author}: {reason} (rule 10.2).[/yellow]")
            answer = await self._ask(
                meta,
                self._question("restricted_author", "confirm", f"Is this upload outside that restriction for {author}?", title="Forbidden content", default=False),
            )
            if answer is not True:
                return False
        return True

    async def _media_info(self, meta: Meta, media_type: int) -> str | None:
        """MediaInfo JSON of one audio file, unedited.

        MediaInfo runs from the file's folder on its bare name, so the report
        names only the file: the folders above it (which can hold the user's
        name) never reach the saved JSON or the site.
        """
        if media_type != 1:
            return ""
        primary = rules.MEDIA_TYPE_FORMATS[1].primary
        audio = sorted(path for path in meta.filelist if rules.file_extension(path) in primary)
        if not audio:
            self._log("[bold red]No audio file was found for the MediaInfo JSON.[/bold red]")
            return None
        file = Path(audio[0]).resolve()
        report = (await asyncio.to_thread(run_mediainfo, file.name, output="JSON", full=False, cwd=file.parent)).strip()
        if leaked_folder(report, file.parent):
            self._log("[bold red]The MediaInfo JSON still names the folder of the audio file, so it was not used.[/bold red]")
            return None
        return report

    # ----------------------------------------------------------------- upload

    async def upload(self, meta: Meta) -> bool:
        status = meta.tracker_status.setdefault(self.tracker, {})
        # The local .torrent is only seeded when add_to_client is set.
        status["skip_client_injection"] = True
        if not await self.get_additional_checks(meta):
            status["status_message"] = "Not prepared: see the messages above"
            return False

        made = await self._make_torrent(meta)
        if made is None:
            status["status_message"] = "Not prepared: the .torrent breaks rule 6.1"
            return False
        torrent_path, files = made

        data = await self._collect(meta, files)
        if data is None:
            status["status_message"] = "Not prepared: stopped before the fast fillout was complete"
            return False

        fillout_path = self._tmp_dir(meta) / f"[{self.tracker}]fast_fillout.json"
        fillout_text = json.dumps(data, ensure_ascii=False)
        await asyncio.to_thread(fillout_path.write_text, fillout_text, "utf-8")
        # The Web UI only serves files from the app's tmp folder, so its download links keep the tmp copies.
        status["download_files"] = [str(fillout_path), str(torrent_path)]
        if copied := await asyncio.to_thread(self._copy_to_output_dir, meta, torrent_path, fillout_path):
            torrent_path, fillout_path = copied
        review = {key: value for key, value in data.items() if key != "mediaInfo"}
        self._log("Fast fillout:\n" + json.dumps(review, ensure_ascii=False, indent=2))
        self._print_instructions(meta, torrent_path, fillout_path)

        if not meta.debug and self.tracker_config.get("add_to_client"):
            status["skip_client_injection"] = False

        self._print_fillout(fillout_text)
        status["status_message"] = f"Nothing was sent. Fast fillout and .torrent saved for a manual upload: {fillout_path}"
        return True

    async def _collect(self, meta: Meta, files: list[str]) -> dict[str, object] | None:
        result = await self._search(meta)
        if result is not None:
            self._show_candidates(meta, result)
        if result is None or not result.complete:
            self._log("[yellow]The duplicate search did not run in full: search the site (Search All) before submitting (rule 8.3).[/yellow]")

        form = await self._resolve(meta, self._form(meta))
        if form is None:
            return None
        if not await self._check_content(meta, form, files):
            return None
        media_info = await self._media_info(meta, form["mediaType"])
        if media_info is None:
            return None

        # What is left are values to check in the form, not reasons to stop.
        flat: dict[str, Any] = {
            **form,
            "categories": rules.category_names(form["categories"]),
            "authors": "; ".join(form["authors"]),
            "narrators": "; ".join(form["narrators"]),
        }
        warnings = {key: messages for key, messages in self._warnings(flat, files).items() if key in ("categories", "title", "authors", "narrators", "series", "thumbnail")}
        if warnings := {key: messages for key, messages in warnings.items() if messages}:
            details = "\n".join(f"  - {LABELS.get(key, key)}: {'; '.join(messages)}" for key, messages in warnings.items())
            self._log(f"[yellow]Check these values in the upload form before submitting:[/yellow]\n{details}")

        series = [{"name": form["series"], "number": form["series_number"]} if form["series_number"] else {"name": form["series"]}] if form["series"] else []
        return rules.fast_fillout(
            title=form["title"],
            subtitle=form["subtitle"],
            authors=form["authors"],
            narrators=form["narrators"],
            series=series,
            main_type=form["main_cat"],
            media_type=form["mediaType"],
            categories=form["categories"],
            language=form["language"],
            isbn=form["isbn"],
            tags=form["tags"],
            description=form["description"],
            flags=form["flags"],
            thumbnail=form["thumbnail"],
            media_info=media_info,
        )

    def _copy_to_output_dir(self, meta: Meta, torrent_path: Path, fillout_path: Path) -> tuple[Path, Path] | None:
        """Copy the .torrent and fast fillout to output_dir, named after the release; None when unset or failed.

        The tmp copies stay: the client adds the .torrent from there, and
        --delete-tmp or --cleanup may remove them later.
        """
        configured = str(self.tracker_config.get("output_dir") or "").strip()
        if not configured or not meta.path:
            return None
        output_dir = Path(configured).expanduser()
        content = Path(meta.path)
        try:
            # Never write into the release itself.
            if content.is_dir() and output_dir.resolve().is_relative_to(content.resolve()):
                self._log(f"[yellow]output_dir is inside the release folder, so nothing was copied there. The files stay in {torrent_path.parent}[/yellow]")
                return None
            output_dir.mkdir(parents=True, exist_ok=True)
            base = output_name(content.name if content.is_dir() else content.stem) or meta.uuid
            torrent_copy = output_dir / f"{base} [MAM].torrent"
            fillout_copy = output_dir / f"{base} [MAM].json"
            shutil.copyfile(torrent_path, torrent_copy)
            shutil.copyfile(fillout_path, fillout_copy)
        except OSError as e:
            self._log(f"[yellow]Could not copy the files to output_dir '{output_dir}' ({e}). They stay in {torrent_path.parent}[/yellow]")
            return None
        return torrent_copy, fillout_copy

    def _print_instructions(self, meta: Meta, torrent_path: Path, fillout_path: Path) -> None:
        cover = f"\n  - Poster file: {meta.artwork_path}" if meta.artwork_path else ""
        self._log(
            "[green]Ready for a manual upload. Nothing was sent to MyAnonamouse.[/green]\n"
            f"  - .torrent: {torrent_path}\n"
            f"  - Fast fillout: {fillout_path}{cover}\n"
            f"Open {rules.UPLOAD_PAGE}, add the .torrent, paste the fast fillout, then:\n"
            "  - check every field against the rules and the Torrent Titles Guide;\n"
            "  - choose the VIP status (it must match the earliest copy of the same title, rule 6.1);\n"
            "  - add the poster if no URL was given;\n"
            "  - submit, then start or restart the torrent in your client and check it shows Actively Seeding.\n"
            f"Check the forbidden authors list before each upload: {rules.RULES_PAGE}"
        )

    def _print_fillout(self, fillout_text: str) -> None:
        """Print the saved fast fillout as one plain line, so it can be copied as is."""
        self._log("Fast fillout JSON (copy the whole line below into the upload page):")
        # No markup, highlighting or wrapping: any of them would change the text that gets copied.
        console.print(fillout_text, markup=False, highlight=False, soft_wrap=True, emoji=False)
        self._log("End of the fast fillout JSON.")


_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def output_name(name: str, limit: int = 150) -> str:
    """A file name that is valid on Windows and Linux, from a release name."""
    cleaned = " ".join(_UNSAFE_NAME.sub(" ", name).split())[:limit]
    return cleaned.rstrip(" .")


def leaked_folder(report: str, folder: Path) -> bool:
    """Whether a MediaInfo report names ``folder``, in any of the ways JSON may spell its path."""
    text = str(folder)
    spellings = {text, text.replace("\\", "/"), json.dumps(text)[1:-1]}
    return any(spelling in report for spelling in spellings if len(spelling) > 3)


def torrent_errors(metainfo: Any, announce_url: str, size: int) -> list[str]:
    """Why a .torrent breaks rule 6.1 or the upload page's notes (private, v1, MAM tracker only, under 20 GiB)."""
    errors: list[str] = []
    info = metainfo.get("info", {})
    if not info.get("private"):
        errors.append("the torrent is not private")
    if metainfo.get("announce") != announce_url:
        errors.append("the announce URL is not your MyAnonamouse announce URL")
    if metainfo.get("announce-list") or metainfo.get("url-list") or metainfo.get("httpseeds") or metainfo.get("nodes"):
        errors.append("the torrent lists other trackers, web seeds or DHT nodes")
    if "meta version" in info or "file tree" in info or "piece layers" in metainfo:
        errors.append("the torrent is v2 or hybrid; MyAnonamouse needs v1")
    if size >= rules.MAX_TORRENT_BYTES:
        errors.append("the torrent is 20 GiB or larger")
    return errors
