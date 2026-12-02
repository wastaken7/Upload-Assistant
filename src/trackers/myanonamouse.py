# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""
MyAnonamouse has no upload API, and rule 1.7 forbids automating any site
function that its API documentation does not list, explicitly including AI
assistants and browser agents. This tracker therefore makes no requests to the
site at all. It creates the .torrent with the user's personal announce URL,
asks the user every question whose answer needs judgment, and writes the
site's "JSON fast fillout" object. The user pastes it into the upload page,
reviews the form and submits it themselves.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from torf import Torrent

from src import payload_preview
from src.console import logger
from src.manual_input import Choice, Question, ask, confirm_override, is_interactive
from src.mediainfo import run_mediainfo
from src.meta import Meta
from src.trackers import myanonamouse_rules as rules
from src.trackers.common import Common

SKIP = object()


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

    async def _confirm_heuristic(self, meta: Meta, what: str, value: str, errors: list[str]) -> bool:
        """Show rule warnings from a format check and let the user keep the value only on purpose."""
        if not errors:
            return True
        self._log(f"[yellow]{what} '{value}' may break the upload rules:[/yellow]\n  - " + "\n  - ".join(errors))
        return await confirm_override(meta, f"{self.tracker}: Keep '{value}' anyway (No asks again)?", default=False)

    # ------------------------------------------------------------- tracker API

    async def get_name(self, meta: Meta) -> dict[str, str]:
        return {"name": (meta.book_title or meta.title or meta.name or "").strip()}

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """Nothing is sent to the site; every form value is asked at upload time."""
        later = payload_preview.ASKED_NOTE
        data: dict[str, Any] = {
            "title": payload_preview.Later(later),
            "authors": payload_preview.Later(later),
            "mediaType": payload_preview.Later(later),
            "categories": payload_preview.Later(later),
            "language": payload_preview.Later(later),
            "tags": payload_preview.Later(later),
        }
        return payload_preview.describe(self.tracker, data, name=(await self.get_name(meta))["name"])

    async def search_existing(self, _meta: Meta, _disctype: str | None = None) -> list[str]:
        """No search is made: the user checks the site for duplicates and requests by hand."""
        self._log(
            "[yellow]Duplicates are not searched automatically. Search the site (Search All, title and author) before uploading; you will be asked to confirm you did.[/yellow]"
        )
        return []

    async def get_additional_checks(self, meta: Meta) -> bool:
        if not is_interactive(meta):
            self._log("[bold red]MyAnonamouse needs answers from you and cannot run unattended.[/bold red]")
            return False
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

    # -------------------------------------------------------------- questions

    async def _media_type(self, meta: Meta, files: list[str]) -> int | None:
        detected = rules.default_media_type(audiobook=meta.audiobook, comic=meta.comic, manga=meta.manga, periodical=bool(meta.magazine or meta.newspaper))
        answer = await self._ask(
            meta,
            self._question(
                "media_type",
                "choice",
                "Media type of this upload:",
                title="Media type",
                choices=tuple(Choice(str(mid), name) for mid, name in rules.MEDIA_TYPES.items()),
                summary={"Detected": rules.MEDIA_TYPES[detected]},
                hint="Uploads of different media types must be separate torrents (rule 6.1).",
            ),
        )
        if answer is SKIP:
            return None
        media_type = int(answer)
        if errors := rules.format_errors(media_type, files):
            self._log("[bold red]These files are not allowed (rules 6.5 and 8.2):[/bold red]\n  - " + "\n  - ".join(errors))
            return None
        return media_type

    async def _main_type(self, meta: Meta) -> int | None:
        answer = await self._ask(
            meta,
            self._question(
                "main_type",
                "choice",
                "Fiction or Nonfiction?",
                title="Main type",
                choices=tuple(Choice(str(tid), name) for tid, name in rules.MAIN_TYPES.items()),
            ),
        )
        return None if answer is SKIP else int(answer)

    async def _categories(self, meta: Meta, main_type: int, media_type: int) -> list[int] | None:
        available = rules.categories_for(main_type, media_type)
        self._log(f"Categories for {rules.MAIN_TYPES[main_type]} {rules.MEDIA_TYPES[media_type]}:\n" + "\n".join(f"  {c.id:>3}  {c.name}" for c in available))
        if media_type == 1:
            self._log("[yellow]Full cast or dramatised audiobooks must include Dramatization/Full Cast.[/yellow]")

        def parse(values: list[str]) -> list[int] | str:
            ids: list[int] = []
            by_name = {c.name.casefold(): c.id for c in available}
            for value in values:
                if value.isdigit():
                    ids.append(int(value))
                elif value.casefold() in by_name:
                    ids.append(by_name[value.casefold()])
                else:
                    return f"'{value}' is not a category id or name from the list"
            return ids

        def validate(values: list[str]) -> str | None:
            parsed = parse(values)
            if isinstance(parsed, str):
                return parsed
            errors = rules.category_errors(parsed, main_type, media_type)
            return "; ".join(errors) if errors else None

        answer = await self._ask(
            meta,
            self._question(
                "categories",
                "list",
                "Category ids (comma-separated):",
                title="Categories",
                hint="If the series is already on the site, match its categories.",
                validate=validate,
            ),
        )
        if answer is SKIP:
            return None
        parsed = parse(answer)
        return parsed if isinstance(parsed, list) else None

    async def _text(self, meta: Meta, key: str, title: str, prompt: str, *, default: str = "", empty_ok: bool = False, hint: str = "") -> str | None:
        answer = await self._ask(
            meta,
            self._question(key, "text", prompt, title=title, default=default or None, empty_ok=empty_ok, hint=hint),
        )
        return None if answer is SKIP else str(answer).strip()

    async def _title(self, meta: Meta) -> str | None:
        default = (meta.book_title or meta.title or "").strip()
        while True:
            title = await self._text(
                meta,
                "title",
                "Title",
                "Title (Torrent Titles Guide):",
                default=default,
                hint="Only the full title in the book's language; English titles use MLA title case. No author, series number, format or bitrate.",
            )
            if title is None:
                return None
            if forbidden := rules.forbidden_title(title):
                self._log(f"[bold red]'{forbidden}' content is forbidden (rule 10.3).[/bold red]")
                return None
            if await self._confirm_heuristic(meta, "Title", title, rules.title_errors(title)):
                return title
            default = title

    async def _people(self, meta: Meta, key: str, title: str, defaults: list[str], *, mandatory: bool) -> list[str] | None:
        hint = 'One person per entry, "First name Last name", separated by semicolons. No "Various"/"Unknown", honorifics or credentials.'
        while True:
            answer = await self._ask(
                meta,
                self._question(key, "list", f"{title} (semicolon-separated):", title=title, default=defaults or None, empty_ok=not mandatory, hint=hint),
            )
            if answer is SKIP:
                return None
            people: list[str] = [str(person) for person in answer]
            if mandatory and not people:
                continue
            problems = {person: errors for person in people if (errors := rules.person_errors(person))}
            if not problems:
                return people
            details = "\n".join(f"  - {person}: {'; '.join(errors)}" for person, errors in problems.items())
            self._log(f"[yellow]{title} may break rule 6.2:[/yellow]\n{details}")
            if await confirm_override(meta, f"{self.tracker}: Keep these {title.lower()} anyway (No asks again)?", default=False):
                return people
            defaults = people

    async def _check_authors(self, meta: Meta, authors: list[str], narrators: list[str]) -> bool:
        if forbidden := rules.forbidden_author([*authors, *narrators]):
            self._log(f"[bold red]Uploads of {forbidden} are forbidden (rule 10.2).[/bold red]")
            return False
        for author, reason in rules.restricted_authors(authors).items():
            self._log(f"[yellow]{author}: {reason} (rule 10.2).[/yellow]")
            answer = await self._ask(
                meta,
                self._question("restricted_author", "confirm", f"Is this upload outside that restriction for {author}?", title="Forbidden content", default=False),
            )
            if answer is not True:
                return False
        return True

    async def _series(self, meta: Meta) -> list[dict[str, str]] | None:
        default = (meta.book_series or "").strip()
        while True:
            name = await self._text(
                meta,
                "series",
                "Series",
                "Series name (empty for none):",
                default=default,
                empty_ok=True,
                hint="Official series only, in the book's language, MLA case, without the word 'series' or a book number. Periodicals use the publication title.",
            )
            if name is None:
                return None
            if not name:
                return []
            if await self._confirm_heuristic(meta, "Series", name, rules.series_errors(name)):
                break
            default = name
        number = await self._text(
            meta,
            "series_number",
            "Series number",
            "Number(s) in the series (empty if the series is unnumbered):",
            default=str(meta.book_series_index or "").strip(),
            empty_ok=True,
            hint="Leave empty for an unnumbered series; never invent numbering.",
        )
        if number is None:
            return None
        return [{"name": name, "number": number}] if number else [{"name": name}]

    async def _language(self, meta: Meta) -> int | None:
        default_id = rules.default_language(meta.book_language)
        by_name = {name.casefold(): lid for lid, name in rules.LANGUAGES.items()}

        def resolve(value: str) -> int | None:
            text = value.strip()
            if text.isdigit() and int(text) in rules.LANGUAGES:
                return int(text)
            return by_name.get(text.casefold())

        hint = "Primary language of the upload. "
        if meta.book_language and default_id is None:
            hint += f"The release says '{meta.book_language}'; MyAnonamouse splits it into variants, so pick the exact one."
        answer = await self._text(
            meta,
            "language",
            "Language",
            "Language (name or id):",
            default=rules.LANGUAGES[default_id] if default_id else "",
            hint=hint + " Options: " + ", ".join(sorted(rules.LANGUAGES.values())),
        )
        if answer is None:
            return None
        language = resolve(answer)
        if language is None:
            self._log(f"[bold red]'{answer}' is not a MyAnonamouse language.[/bold red]")
        return language

    async def _flags(self, meta: Meta, media_type: int) -> list[str] | None:
        flags: list[str] = []
        if media_type == 1:
            answer = await self._ask(
                meta,
                self._question(
                    "abridgement",
                    "choice",
                    "Is this audiobook abridged?",
                    title="Abridgement",
                    choices=(Choice("unabridged", "Unabridged (complete reading)"), Choice("abridged", "Abridged (shortened)")),
                ),
            )
            if answer is SKIP:
                return None
            if answer == "abridged":
                flags.append("abridged")
        content_flags = {key: label for key, label in rules.FLAGS.items() if key != "abridged"}
        by_key = {key.casefold(): key for key in content_flags}

        def validate(values: list[str]) -> str | None:
            if [value.casefold() for value in values] == ["none"]:
                return None
            unknown = [value for value in values if value.casefold() not in by_key]
            return f"Unknown flag(s): {', '.join(unknown)}. Use {', '.join(content_flags)} or none" if unknown else None

        answer = await self._ask(
            meta,
            self._question(
                "flags",
                "list",
                "Content flags (comma-separated, or none):",
                title="Flags",
                hint="; ".join(f"{key} = {label}" for key, label in content_flags.items()) + ". Type none when no flag applies.",
                validate=validate,
            ),
        )
        if answer is SKIP:
            return None
        flags.extend(by_key[value.casefold()] for value in answer if value.casefold() in by_key)
        return flags

    async def _description(self, meta: Meta) -> str | None:
        overview = (meta.overview or "").strip()
        if overview:
            self._log(f"Description found in the metadata:\n{overview}")
            use = await self._ask(
                meta,
                self._question("use_overview", "confirm", "Use this description?", title="Description", default=False),
            )
            if use is SKIP:
                return None
            if use is True:
                return overview
        return await self._text(
            meta,
            "description",
            "Description",
            "Description (you can format it further in the upload form):",
            hint="Mandatory: a summary of the content, such as the publisher description.",
        )

    async def _media_info(self, meta: Meta, media_type: int) -> str | None:
        """MediaInfo JSON of one audio file, unedited (the site strips the path itself)."""
        if media_type != 1:
            return ""
        primary = rules.MEDIA_TYPE_FORMATS[1].primary
        audio = sorted(path for path in meta.filelist if rules.file_extension(path) in primary)
        if not audio:
            self._log("[bold red]No audio file was found for the MediaInfo JSON.[/bold red]")
            return None
        return (await asyncio.to_thread(run_mediainfo, audio[0], output="JSON", full=False)).strip()

    # ----------------------------------------------------------------- upload

    async def upload(self, meta: Meta) -> bool:
        status = meta.tracker_status.setdefault(self.tracker, {})
        # The local .torrent is only seeded if the user asks for it below.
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

        review = {key: value for key, value in data.items() if key != "mediaInfo"}
        self._log("Fast fillout to save:\n" + json.dumps(review, ensure_ascii=False, indent=2))
        save = await self._ask(meta, self._question("save", "confirm", "Save this fast fillout?", title="Save", default=True))
        if save is not True:
            status["status_message"] = "Not prepared: the fast fillout was not confirmed"
            return False

        fillout_path = self._tmp_dir(meta) / f"[{self.tracker}]fast_fillout.json"
        await asyncio.to_thread(fillout_path.write_text, json.dumps(data, ensure_ascii=False), "utf-8")
        self._print_instructions(meta, torrent_path, fillout_path)

        if not meta.debug:
            seed = await self._ask(
                meta,
                self._question(
                    "add_to_client",
                    "confirm",
                    "Add the .torrent to your client now? (MyAnonamouse lets you seed the torrent made with your announce URL)",
                    title="Seed",
                    default=False,
                ),
            )
            if seed is True:
                status["skip_client_injection"] = False

        status["status_message"] = f"Nothing was sent. Fast fillout and .torrent saved for a manual upload: {fillout_path}"
        return True

    async def _collect(self, meta: Meta, files: list[str]) -> dict[str, object] | None:
        searched = await self._ask(
            meta,
            self._question(
                "searched",
                "confirm",
                "Did you search the site (Search All) and check that this upload is allowed and not a forbidden duplicate (rule 8.3)?",
                title="Duplicate check",
                default=False,
            ),
        )
        if searched is not True:
            self._log("[yellow]Search the site for duplicates and open requests first.[/yellow]")
            return None

        media_type = await self._media_type(meta, files)
        if media_type is None:
            return None
        main_type = await self._main_type(meta)
        if main_type is None:
            return None
        categories = await self._categories(meta, main_type, media_type)
        if categories is None:
            return None
        title = await self._title(meta)
        if title is None:
            return None
        subtitle = await self._text(meta, "subtitle", "Subtitle", "Subtitle (empty for none):", empty_ok=True)
        if subtitle is None:
            return None

        periodical = media_type == 7
        default_authors = [a["name"] for a in meta.audible_authors if a.get("name")] or ([meta.author] if meta.author else [])
        authors = await self._people(meta, "authors", "Authors", [] if periodical else default_authors, mandatory=not periodical)
        if authors is None:
            return None
        narrators: list[str] = []
        if media_type == 1:
            default_narrators = [n.strip() for n in (meta.narrator or "").split(",") if n.strip()]
            found = await self._people(meta, "narrators", "Narrators", default_narrators, mandatory=False)
            if found is None:
                return None
            narrators = found
        if not await self._check_authors(meta, authors, narrators):
            return None

        series = await self._series(meta)
        if series is None:
            return None
        if periodical and not series:
            self._log("[bold red]Periodicals must use the publication title as the series name (rule 6.2).[/bold red]")
            return None
        language = await self._language(meta)
        if language is None:
            return None
        default_isbn = (meta.isbn or "").strip() or (f"ASIN:{meta.asin.strip()}" if meta.asin else "")
        isbn = await self._text(
            meta,
            "isbn",
            "ISBN/ASIN",
            "ISBN, or ASIN:<id> (empty for none):",
            default=default_isbn,
            empty_ok=True,
            hint="Must be the identifier of this exact edition.",
        )
        if isbn is None:
            return None
        tags = await self._text(
            meta,
            "tags",
            "Tags",
            "Tags:",
            hint="Mandatory. Do not repeat fields such as author, narrator or file type. Note any quality improvement of a duplicate format (rule 8.3).",
        )
        if not tags:
            return None
        description = await self._description(meta)
        if not description:
            return None
        flags = await self._flags(meta, media_type)
        if flags is None:
            return None
        thumbnail = await self._text(
            meta,
            "thumbnail",
            "Poster URL",
            "Poster URL (empty to upload the image yourself):",
            default=meta.artwork_url if meta.artwork_url.startswith("https://") else "",
            empty_ok=True,
            hint=f"Must end in .jpg or similar and be hosted on a major book site; image hosts usually fail. Local cover: {meta.artwork_path or 'none'}",
        )
        if thumbnail is None:
            return None
        media_info = await self._media_info(meta, media_type)
        if media_info is None:
            return None

        return rules.fast_fillout(
            title=title,
            subtitle=subtitle,
            authors=authors,
            narrators=narrators,
            series=series,
            main_type=main_type,
            media_type=media_type,
            categories=categories,
            language=language,
            isbn=isbn,
            tags=tags,
            description=description,
            flags=flags,
            thumbnail=thumbnail,
            media_info=media_info,
        )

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
