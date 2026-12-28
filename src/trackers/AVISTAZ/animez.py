"""AnimeZ web adapter for the ExoticaZ-style draft workflow."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from http.cookiejar import CookieJar
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

import httpx
import langcodes
from bs4 import BeautifulSoup, Tag

from src import language_names, payload_preview, webui_events
from src.anidb_titles import resolve_anidb_identity
from src.console import PromptBlockedError, check_prompt_allowed, logger
from src.cookie_auth import CookieValidator
from src.description_review import load_review
from src.dupe_checking import DupeEntry
from src.exceptions import TrackerRuleError
from src.manual_input import Question, ask, choices_from, is_interactive, parse_answer, split_list
from src.meta import Meta
from src.slot_rules.profile import language_code
from src.slot_rules.trackers.animez import AnimeZEntry, conflicts, evidence, matching_complete, merge_evidence
from src.trackers.animez import (
    FORMATS,
    MAX_TORRENT,
    RESOLUTIONS,
    VIDEO_EXTENSIONS,
    AnimeZReleaseReview,
    MissingScreenshotsError,
    count_specials,
    detected_subtitles,
    half_episode,
    language_tags,
    main_audio_languages,
    make_candidate,
    media_tags,
    pack_coverage,
    pack_filenames,
    prepare,
    review_title,
    special_label,
    verify_candidate,
)
from src.trackers.animez import AnimeZSelection as AnimeZSelection

ORIGIN = "https://animez.to"
PROVISIONAL_PREFIX = "[Provisional] "
AUDIO_NAMES = ("languages", "audio_languages", "audio_language_ids")
SUBTITLE_NAMES = ("subtitles", "subtitle_languages", "subtitle_language_ids")
IMAGE_NAMES = ("screenshot_ids", "screenshots", "image_ids")
VIDEO_RIPS = {"WEBDL": "WEB-DL", "WEBRIP": "WEBRip", "HDTV": "HDTV", "SDTV": "SDTV", "DVDRIP": "DVDRip", "BDRIP": "BDRip"}


LISTING_RIPS = {*VIDEO_RIPS.values(), "BRRip", "BluRay Remux", "DVD Remux"}


@dataclass(frozen=True)
class AnimeZFormValues:
    # These are values from the AnimeZ form, which can differ from the preview labels.
    resolution: str
    rip_type: str
    collection_type: str
    languages: tuple[int, ...]
    subtitles: tuple[int, ...]
    description: str = ""
    anonymous: bool = False
    episode_start: int | None = None
    episode_end: int | None = None
    format_value: str | None = None
    languages_key: str = "languages[]"
    subtitles_key: str = "subtitles[]"
    subtitles_deferred: bool = False


@dataclass(frozen=True)
class AnimeZUploadForm:
    token: str = field(repr=False)
    options: dict[str, dict[str, str]]
    controls: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AnimeZRecord:
    id: int
    title: str
    year: int
    format_name: str
    airing: str | None
    main_title: str
    episode_count: int
    anidb_id: int = 0


@dataclass(frozen=True)
class AnimeZUpload:
    torrent_id: int
    torrent: Path
    info_hash: str
    screenshot_ids: tuple[str, ...] = ()


class AnimeZUploadError(RuntimeError):
    def __init__(self, message: str, torrent_id: int | None = None) -> None:
        self.torrent_id = torrent_id
        super().__init__(f"{message} (AnimeZ torrent {torrent_id})" if torrent_id is not None else message)


def _site_path(location: str) -> str:
    try:
        url = urlsplit(urljoin(ORIGIN, location))
    except ValueError:
        return ""
    return url.path if url.scheme == "https" and url.netloc == "animez.to" else ""


def _listing_page(html: str, anime_id: int) -> tuple[list[dict[str, Any]], bool]:
    """Use only member-visible release details, never the download links."""
    page = BeautifulSoup(html, "html.parser")
    rows: list[dict[str, Any]] = []
    for link in page.select("tr a.torrent-link"):
        row = link.find_parent("tr")
        match = re.fullmatch(r"/torrents/([1-9]\d*)", _site_path(str(link.get("href", ""))))
        if not row or not match:
            raise AnimeZUploadError("Invalid AnimeZ torrent link in the catalog listing")
        catalogs = {_site_path(str(a["href"])) for a in row.select("a[href*='/anime/']")}
        if catalogs != {f"/anime/{anime_id}"}:
            raise AnimeZUploadError("AnimeZ returned a torrent outside the selected catalog entry")
        badges = [badge.get_text(strip=True) for badge in row.select(".badge")]
        size = next((text for cell in row.select("td") if re.fullmatch(r"[\d.,]+\s*[KMGT]?i?B", text := cell.get_text(strip=True), re.I)), None)
        rows.append(
            {
                "id": int(match[1]),
                "anime_id": anime_id,
                "name": link.get_text(" ", strip=True),
                "resolution": next((label for label in badges if label in RESOLUTIONS), None),
                "collection_type": next((label for label in badges if label.casefold() in {"single", "batch", "complete"}), None),
                "rip_type": next((label for label in badges if label in LISTING_RIPS), None),
                "size": size,
            }
        )
    return rows, page.select_one("a[rel~=next], .pagination .active + li a[href]") is not None


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return cast(dict[str, Any], data) if isinstance(data, dict) else {}


def _failure_detail(response: httpx.Response) -> str:
    errors = _json_object(response).get("errors") if response.status_code == 422 else None
    form_fields = {"anime_id", "format", "name", "media_info", "torrent", "screenshot", "resolution", "rip_type", "collection_type", *AUDIO_NAMES, *SUBTITLE_NAMES}
    rejected = sorted(form_fields.intersection(cast(dict[str, object], errors))) if isinstance(errors, dict) else []
    fields = f", fields: {', '.join(rejected)}" if rejected else ""
    return f"HTTP {response.status_code}{fields}"


def _parse_form(form: Tag, token: str) -> AnimeZUploadForm:
    controls: dict[str, str] = {}
    options: dict[str, dict[str, str]] = {}
    labels_by_for: dict[str, str] = {}
    for label in form.select("label[for]"):
        target = label.get("for")
        text = label.get_text(" ", strip=True)
        if isinstance(target, str) and target.strip() and text:
            labels_by_for[target.strip()] = text
    for control in form.select("select[name]:not([disabled]), input[name]:not([disabled])"):
        name = str(control["name"])
        key = name.removesuffix("[]")
        controls[key] = name
        if control.name == "select":
            parsed_options: dict[str, str] = {}
            for option in control.select("option:not([disabled])"):
                raw_value = option.get("value")
                text = option.get_text(strip=True)
                value = raw_value.strip() if isinstance(raw_value, str) else text
                if value:
                    parsed_options[value] = str(option.get("label") or "").strip() or text or value
            options[key] = parsed_options
        elif str(control.get("type", "")).strip().lower() == "radio":
            raw_value = control.get("value")
            if isinstance(raw_value, str) and raw_value.strip():
                value = raw_value.strip()
                control_id = control.get("id")
                label_text = labels_by_for.get(control_id.strip(), "") if isinstance(control_id, str) else ""
                if not label_text and (parent_label := control.find_parent("label")) is not None:
                    label_text = parent_label.get_text(" ", strip=True)
                options.setdefault(key, {})[value] = label_text or value
    return AnimeZUploadForm(token, options, controls)


def _control(form: AnimeZUploadForm, names: tuple[str, ...]) -> str:
    for name in names:
        if form.options.get(name):
            return name
    return next((name for name in names if name in form.controls or name in form.options), names[0])


def _validate_form_values(review: AnimeZReleaseReview, fields: AnimeZFormValues, form: AnimeZUploadForm, *, torrent_id: int | None = None) -> None:
    """Check effective values before each write, including explicitly provided IDs."""
    format_value = fields.format_value or review["format"]
    format_label = form.options.get("format", {}).get(format_value, format_value)
    selected_format = _normalized(format_label)
    selected_format = {"tvseries": "tv", "tvshow": "tv", "film": "movie"}.get(selected_format, selected_format)
    if selected_format != _normalized(review["format"]):
        raise AnimeZUploadError("The AnimeZ format conflicts with the reviewed catalog entry", torrent_id)
    # The adapter accepts video files only. A saved option ID can still point to the original-disc choice.
    rip = form.options.get("rip_type", {}).get(fields.rip_type, fields.rip_type)
    if _normalized(rip) == "bluray":
        raise AnimeZUploadError("AnimeZ reserves BluRay for original discs with BDMV and CERTIFICATE directories. Choose BDRip for Blu-ray encodes.", torrent_id)
    collection = form.options.get("collection_type", {}).get(fields.collection_type, fields.collection_type)
    if collection and (torrent_id is not None or form.options.get("collection_type")) and _normalized(collection) != _normalized(review["collection"]):
        raise AnimeZUploadError("The AnimeZ collection field conflicts with the reviewed coverage", torrent_id)

    audio_options = form.options.get(_control(form, AUDIO_NAMES), {})
    sub_options = form.options.get(_control(form, SUBTITLE_NAMES), {})
    audio = {language_code(audio_options.get(str(value))) for value in fields.languages}
    subs = {language_code(sub_options.get(str(value))) for value in fields.subtitles}
    reviewed = {tag for tag in ("English Dubbed", "Dual Audio", "Multi Audio", "RAW") if f"[{tag}]" in review["name"]}
    if "RAW" in reviewed and ("en" in audio or "en" in subs):
        raise AnimeZUploadError("English audio or subtitles conflict with the reviewed RAW tag. Review the release again", torrent_id)

    # The initial form may defer either selector to the editor. Check known
    # audio immediately, even when subtitle options are still unavailable.
    if torrent_id is None and not audio_options:
        return
    checks: list[str] = []
    try:
        effective = set(language_tags(audio, subs, language_code(review.get("original_language")), checks))
    except ValueError as error:
        raise AnimeZUploadError(str(error), torrent_id) from None
    if not audio or None in audio or (effective - {"RAW"}) != (reviewed - {"RAW"}):
        raise AnimeZUploadError("The selected audio conflicts with the reviewed language tags. Review the release again", torrent_id)
    if (torrent_id is not None or (sub_options and not fields.subtitles_deferred)) and (checks or effective != reviewed):
        raise AnimeZUploadError("The selected audio or subtitles conflict with the reviewed RAW or audio tags. Review the release again", torrent_id)


def _workflow(job: Path, meta: Meta, state: str, torrent_id: int | None = None) -> None:
    """Reserve the job before the first POST. A crash must leave a non-retryable state."""
    path = job / "animez-workflow.json"
    status = meta.tracker_status.setdefault("ANIMEZ", {})
    if state == "draft_attempted":
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump({"workflow_state": state}, stream)
        except FileExistsError:
            status.setdefault("workflow_state", "draft_uncertain")
            with suppress(OSError, ValueError, KeyError, TypeError):
                previous = json.loads(path.read_text(encoding="utf-8"))
                status["workflow_state"] = previous["workflow_state"]
                if previous.get("torrent_id"):
                    status["torrent_id"] = previous["torrent_id"]
            raise AnimeZUploadError("AnimeZ has a previous write for this job. Reconcile it before retrying") from None
    status["workflow_state"] = state
    if torrent_id is not None:
        status["torrent_id"] = torrent_id
    if state != "draft_attempted":
        with NamedTemporaryFile("w", dir=job, encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"workflow_state": state, "torrent_id": torrent_id}, stream)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    webui_events.tracker_result("ANIMEZ", "pending", workflow_state=state, torrent_id=torrent_id)


_REVIEW_LOCK_FIELDS = ("selection", "name", "format", "collection", "episodes", "files", "unresolved", "base", "media_info", "screenshots", "files_stamp")


def _review_drift(previous: AnimeZReleaseReview, current: AnimeZReleaseReview) -> list[str]:
    return [field for field in _REVIEW_LOCK_FIELDS if previous.get(field) != current.get(field)]


class AnimeZ:
    """Run an explicitly reviewed job with an injected session and no client handoff."""

    def __init__(self, session: httpx.AsyncClient) -> None:
        self.session = session

    async def upload_form(self) -> AnimeZUploadForm:
        try:
            response = await self.session.get(f"{ORIGIN}/upload", follow_redirects=False)
        except httpx.RequestError:
            raise AnimeZUploadError("Could not load the AnimeZ upload form") from None
        if response.status_code != 200:
            raise AnimeZUploadError(f"AnimeZ did not return an upload form for this session ({_failure_detail(response)})")
        page = BeautifulSoup(response.text, "html.parser")
        for form in page.find_all("form", action=True):
            action = form.get("action")
            if not isinstance(action, str) or _site_path(action) != "/torrents" or form.select_one('input[type="file"][name="torrent"]') is None:
                continue
            hidden = form.select_one('input[name="_token"]')
            meta = page.select_one('meta[name="csrf-token"]')
            token = (hidden.get("value") if hidden else None) or (meta.get("content") if meta else None)
            if isinstance(token, str) and token.strip():
                return _parse_form(form, token.strip())
        raise AnimeZUploadError("AnimeZ did not return the expected upload form and CSRF token")

    async def _edit_form(self, torrent_id: int) -> AnimeZUploadForm:
        target = f"/torrents/{torrent_id}"
        try:
            response = await self.session.get(f"{ORIGIN}{target}/edit", follow_redirects=False)
        except httpx.RequestError:
            raise AnimeZUploadError("AnimeZ created a draft but its edit form could not be loaded", torrent_id) from None
        if not response.is_success:
            raise AnimeZUploadError(f"AnimeZ created a draft but did not return its edit form ({_failure_detail(response)})", torrent_id)
        page = BeautifulSoup(response.text, "html.parser")
        for form in page.find_all("form", action=True):
            action = form.get("action")
            if not isinstance(action, str) or _site_path(action).rstrip("/") != target:
                continue
            # Delete and edit forms share an action and CSRF token. Only the
            # draft editor itself can establish the supported PATCH controls.
            if str(form.get("method", "")).strip().lower() != "post" or form.select_one('input[type="password"]'):
                continue
            methods = form.select('[name="_method"]')
            if any(str(method.get("value", "")).strip().upper() != "PATCH" for method in methods):
                continue
            hidden = form.select_one('input[name="_token"]:not([disabled])')
            token = hidden.get("value") if hidden else None
            if not isinstance(token, str) or not token.strip():
                continue
            parsed = _parse_form(form, token.strip())
            required = {"format", "resolution", "rip_type", "collection_type"}
            if required.issubset(parsed.controls) and parsed.controls.keys() & set(AUDIO_NAMES) and parsed.controls.keys() & set(SUBTITLE_NAMES):
                return parsed
        raise AnimeZUploadError("AnimeZ did not return an authenticated editor for this draft", torrent_id)

    async def search(self, title: str) -> dict[str, Any]:
        try:
            response = await self.session.get(
                f"{ORIGIN}/search",
                params={"q": title, "type": "anime"},
                headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
                follow_redirects=False,
            )
        except httpx.RequestError:
            raise AnimeZUploadError("Could not reach AnimeZ catalog search") from None
        payload = _json_object(response)
        if not response.is_success or not isinstance(payload.get("animes"), list):
            raise AnimeZUploadError(f"AnimeZ did not return catalog search results ({_failure_detail(response)})")
        return payload

    async def torrent_listing(self, anime_id: int, expected: int) -> list[dict[str, Any]]:
        """The autocomplete endpoint returns at most ten torrents across all titles."""
        results: dict[int, dict[str, Any]] = {}
        for page in range(1, 101):
            try:
                response = await self.session.get(f"{ORIGIN}/torrents", params={"anime_id": anime_id, "page": page}, follow_redirects=False)
            except httpx.RequestError:
                raise AnimeZUploadError("Could not reach the AnimeZ torrent listing") from None
            if not response.is_success:
                raise AnimeZUploadError(f"AnimeZ torrent listing failed ({_failure_detail(response)})")
            rows, more = _listing_page(response.text, anime_id)
            before = len(results)
            results.update((row["id"], row) for row in rows)
            if len(results) == expected and not more:
                return list(results.values())
            if not more or len(results) == before or len(results) >= expected:
                break
        raise AnimeZUploadError(f"Incomplete AnimeZ duplicate check for entry {anime_id}. Found {len(results)} of {expected} torrents. Check the listing and retry.")

    async def _create_draft(self, data: dict[str, str], torrent: bytes) -> int:
        try:
            response = await self.session.post(
                f"{ORIGIN}/torrents",
                data=data,
                files={"torrent": ("upload.torrent", torrent, "application/x-bittorrent")},
                headers={"Referer": f"{ORIGIN}/upload"},
                follow_redirects=False,
            )
        except httpx.RequestError:
            raise AnimeZUploadError("AnimeZ draft status is unknown. Check drafts before retrying") from None
        match = re.fullmatch(r"/torrents/([1-9][0-9]*)/edit/?", _site_path(response.headers.get("location", "")))
        if response.status_code not in {302, 303} or match is None:
            raise AnimeZUploadError(f"AnimeZ did not confirm a draft ({_failure_detail(response)}). Check drafts before retrying")
        return int(match[1])

    async def _attach_screenshots(self, torrent_id: int, token: str, screenshots: list[tuple[str, bytes, str]]) -> tuple[str, ...]:
        url = f"{ORIGIN}/torrents/{torrent_id}"
        headers = {
            "Accept": "application/json",
            "Origin": ORIGIN,
            "Referer": f"{url}/edit",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRF-Token": token,
        }
        attached: list[str] = []
        for screenshot in screenshots:
            try:
                response = await self.session.post(f"{url}/screenshots", files={"screenshot": screenshot}, headers=headers, follow_redirects=False)
            except httpx.RequestError:
                raise AnimeZUploadError("AnimeZ screenshot status is unknown. Check the draft before retrying", torrent_id) from None
            payload = _json_object(response)
            image = payload.get("image")
            image_id = cast(dict[str, object], image).get("id") if isinstance(image, dict) else None
            if (
                not response.is_success
                or payload.get("success") is not True
                or not isinstance(image_id, (str, int))
                or isinstance(image_id, bool)
                or not str(image_id).strip()
                or str(image_id).strip() in attached
            ):
                raise AnimeZUploadError(f"AnimeZ did not confirm a distinct screenshot attachment ({_failure_detail(response)})", torrent_id)
            attached.append(str(image_id).strip())
        return tuple(attached)

    async def _publish(self, torrent_id: int, data: dict[str, str | list[str]]) -> None:
        url = f"{ORIGIN}/torrents/{torrent_id}"
        try:
            response = await self.session.post(url, data=data, headers={"Referer": f"{url}/edit"}, follow_redirects=False)
        except httpx.RequestError:
            raise AnimeZUploadError("AnimeZ publish status is unknown. Check the torrent before retrying", torrent_id) from None
        target = response.headers.get("location", "") if response.status_code in {302, 303} else ""
        if response.is_success:
            payload = _json_object(response)
            location = payload.get("url") or payload.get("torrent_url")
            if payload.get("success") is True and isinstance(location, str):
                target = location
        if not re.fullmatch(rf"/torrents/{torrent_id}(?:-[^/]+)?/?", _site_path(target)):
            raise AnimeZUploadError(f"AnimeZ did not confirm publication ({_failure_detail(response)})", torrent_id)

    async def _download(self, torrent_id: int, candidate: bytes, output: Path) -> AnimeZUpload:
        path: Path | None = None
        try:
            url = f"{ORIGIN}/torrents/{torrent_id}/download"
            async with self.session.stream("GET", url, follow_redirects=False) as response:
                if response.status_code != 200:
                    raise AnimeZUploadError(f"AnimeZ published the release but did not return the finalized torrent (HTTP {response.status_code})", torrent_id)
                with NamedTemporaryFile(dir=output.parent, prefix=".animez-", suffix=".torrent", delete=False) as file:
                    path = Path(file.name)
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        if file.tell() + len(chunk) > MAX_TORRENT:
                            raise AnimeZUploadError("AnimeZ published the release but the downloaded torrent exceeds 16 MiB", torrent_id)
                        file.write(chunk)

            info_hash = await asyncio.to_thread(verify_candidate, candidate, path)
            path.replace(output)
            return AnimeZUpload(torrent_id, output, info_hash)
        except httpx.RequestError, OSError, ValueError:
            raise AnimeZUploadError("AnimeZ published the release but its finalized torrent could not be saved and verified", torrent_id) from None
        finally:
            if path is not None:
                with suppress(OSError):
                    path.unlink(missing_ok=True)

    async def upload(
        self,
        job: Path,
        selection: AnimeZSelection,
        fields: AnimeZFormValues,
        *,
        announce: str,
        meta: Meta | None = None,
        form: AnimeZUploadForm | None = None,
        resolve_fields: Callable[[AnimeZUploadForm], Awaitable[AnimeZFormValues]] | None = None,
        review: AnimeZReleaseReview | None = None,
    ) -> AnimeZUpload:
        """Submit a reviewed job once and save its verified site torrent."""
        if resolve_fields is None and not all(value.strip() for value in (fields.resolution, fields.rip_type, fields.collection_type)):
            raise ValueError("Supply the AnimeZ form values for resolution, rip type and collection")
        if (not fields.languages and resolve_fields is None) or any(type(value) is not int or value < 1 for value in (*fields.languages, *fields.subtitles)):
            raise ValueError("Supply the AnimeZ form IDs for audio and subtitle languages")

        job = job.resolve(strict=True)
        # Reuse the validated review, rechecking the actual reviewed fields and files after any prompts.
        current = await asyncio.to_thread(prepare, job, **selection, meta=meta, previous=review)
        if review is not None and current is not review:
            diffs = _review_drift(review, current)
            if diffs:
                logger.debug("ANIMEZ: review changed before upload on %s", ", ".join(diffs))
                raise AnimeZUploadError("AnimeZ release files changed. Review and confirm the release again")
        review = current
        base = job / review["base"]
        output = job / "[ANIMEZ].torrent"
        if base.resolve() == output.resolve():
            raise ValueError("Select a base torrent distinct from the finalized AnimeZ torrent")
        torrent = await asyncio.to_thread(make_candidate, base, announce)
        screenshots: list[tuple[str, bytes, str]] = []
        for name in review["screenshots"]:
            path = job / "screenshots" / name
            content_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            screenshots.append((name, await asyncio.to_thread(path.read_bytes), content_type))
        media_info = (job / review["media_info"]).read_text(encoding="utf-8-sig")

        form = form or await self.upload_form()
        _validate_form_values(review, fields, form)
        token = form.token
        draft: dict[str, str] = {
            "_token": token,
            "anime_id": str(selection["anime_id"]),
            "name": review["name"],
            "format": fields.format_value or selection["format_name"],
            "media_info": media_info,
        }
        workflow_meta = meta if meta is not None else Meta()

        def mark(state: str, torrent_id: int | None = None) -> None:
            _workflow(job, workflow_meta, state, torrent_id)

        mark("draft_attempted")
        try:
            torrent_id = await self._create_draft(draft, torrent)
        except AnimeZUploadError:
            mark("draft_uncertain")
            raise
        mark("draft_created", torrent_id)
        editor = await self._edit_form(torrent_id)
        token = editor.token
        if resolve_fields is not None:
            try:
                fields = await resolve_fields(editor)
            except AnimeZUploadError as error:
                raise AnimeZUploadError(str(error), torrent_id) from None
        if not fields.languages or not all((fields.resolution, fields.rip_type, fields.collection_type)):
            raise AnimeZUploadError("AnimeZ editor is missing required publication fields", torrent_id)
        _validate_form_values(review, fields, editor, torrent_id=torrent_id)
        attached = await self._attach_screenshots(torrent_id, token, screenshots)

        publish: dict[str, str | list[str]] = {
            **draft,
            "_token": token,
            "_method": "PATCH",
            "is_draft": "0",
            "format": fields.format_value or selection["format_name"],
            "resolution": fields.resolution,
            "rip_type": fields.rip_type,
            "collection_type": fields.collection_type,
            fields.languages_key: [str(value) for value in fields.languages],
            fields.subtitles_key: [str(value) for value in fields.subtitles],
            "description": _plain_description(fields.description).replace("\n", "<br>"),
            "is_anonymous": "1" if fields.anonymous else "0",
        }
        if fields.episode_start is not None:
            publish["episode_start"] = str(fields.episode_start)
        if fields.episode_end is not None:
            publish["episode_end"] = str(fields.episode_end)
        # Most drafts retain images server-side. Echo IDs only under an advertised editor control.
        image_key = editor.controls.get(_control(editor, IMAGE_NAMES))
        if image_key:
            publish[image_key] = list(attached)
        mark("publish_uncertain", torrent_id)
        await self._publish(torrent_id, publish)
        mark("published_pending_download", torrent_id)
        result = await self._download(torrent_id, torrent, output)
        mark("finalized_verified", torrent_id)
        return AnimeZUpload(result.torrent_id, result.torrent, result.info_hash, attached)


def _number(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value) else 0


def _season_media(meta: Meta) -> dict[str, int]:
    """Use AniList details only while the selected MAL entry and season still match."""
    media = meta.anilist_media
    season = _number(str(meta.season or meta.season_int or "").upper().removeprefix("S"))
    if meta.category != "TV" or not season or media.get("season") != season or media.get("mal_id") != meta.mal_id:
        return {}
    return media


def _record(item: dict[str, Any], meta: Meta) -> AnimeZRecord | None:
    ids = item.get("external_ids")
    external = cast(dict[str, Any], ids) if isinstance(ids, dict) else {}
    mal_id = _number(external.get("mal") or external.get("mal_id") or external.get("myanimelist") or item.get("mal_id") or item.get("myanimelist_id"))
    anime_id = _number(item.get("id"))
    main_title = str(item.get("title_anidb") or item.get("anidb_title") or item.get("anidb_main_title") or "").strip()
    title = str(item.get("title_romaji") or item.get("title") or main_title).strip()
    year = _number(item.get("year") or item.get("release_year") or item.get("season_year")) or _number(meta.year)
    if meta.category == "TV":
        # Some catalog entries omit the year or repeat the series premiere.
        if not year or year == _number(meta.year):
            year = _season_media(meta).get("year") or year
        year = _number(item.get("season_year")) or year
    raw_format = str(item.get("format") or "").strip().upper().replace("-", "_").replace(" ", "_")
    format_name = {"TV_SERIES": "TV", "TV_SHOW": "TV", "FILM": "MOVIE"}.get(raw_format, raw_format)
    if mal_id != meta.mal_id or anime_id <= 0 or not title or not 1000 <= year <= 9999 or format_name not in FORMATS:
        return None
    status = str(item.get("status") or "").strip().casefold()
    airing = {"airing": "ongoing", "releasing": "ongoing", "ongoing": "ongoing", "finished": "finished", "completed": "finished"}.get(status)
    episode_count = _number(item.get("episode_count") or item.get("episodes"))
    anidb_id = _number(external.get("anidb") or external.get("anidb_id") or item.get("anidb_id"))
    return AnimeZRecord(anime_id, title, year, format_name, airing, main_title, episode_count, anidb_id)


def _normalized(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold())


def _same_size(left: object, right: object) -> bool:
    if left == right:
        return True
    # Autocomplete returns bytes; the listing rounds binary units for display.
    for raw, display in ((left, right), (right, left)):
        match = re.fullmatch(r"([0-9]+)(?:\.([0-9]+))?\s*([KMGT]?)I?B", str(display).upper().replace(",", ""))
        if match and (size := _number(raw)) > 0:
            precision = len(match[2] or "")
            unit = 1024 ** " KMGT".index(match[3] or " ")
            return round(size / unit, precision) == float(match[1] + "." + (match[2] or "0"))
    return False


def _same_conflict(current: DupeEntry, previous: DupeEntry) -> bool:
    def evidence_key(row: dict[str, Any]) -> tuple[Any, ...]:
        return (
            _number(row.get("id")),
            _number(row.get("anime_id")),
            row.get("episode_start"),
            row.get("episode_end"),
            *(str(row.get(key) or "").strip().casefold() for key in ("collection", "group", "res", "type")),
            *(bool(row.get(key)) for key in ("coverage_uncertain", "group_uncertain", "resolution_uncertain", "complete_match", "needs_review")),
        )

    return bool(_number(current.get("id"))) and evidence_key(dict(current)) == evidence_key(dict(previous)) and _same_size(current.get("size"), previous.get("size"))


def _rip_type(meta: Meta) -> str:
    if meta.is_disc:
        return ""
    release = _normalized(meta.type or "").upper()
    source = _normalized(meta.source or "")
    if release in VIDEO_RIPS:
        return VIDEO_RIPS[release]
    if release == "REMUX":
        return "BluRay Remux" if "bluray" in source else "DVD Remux" if "dvd" in source else ""
    if release == "ENCODE":
        if "bluray" in source or source in {"bd", "bdmv", "bdrip", "br"}:
            return "BDRip"
        if "dvd" in source:
            return "DVDRip"
        name = _normalized(meta.name)
        if "brrip" in name:
            return "BRRip"
        if "bdrip" in name:
            return "BDRip"
    return ""


def _plain_description(text: str) -> str:
    """Render release notes for AnimeZ without stripping literal labels such as [Group] or [HEVC]."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Normalize existing breaks before trimming whitespace and collapsing blank lines.
    text = re.sub(r"<br[ \t]*/?>", "\n", text, flags=re.I)
    # AnimeZ receives screenshots separately. Drop the embeds, including their image URLs.
    text = re.sub(r"\[(img|image|comparison)(?:[= \t][^\]\n]*)?\].*?\[/\1\]", "\n", text, flags=re.I | re.S)
    text = re.sub(r"\[/(?:td|th)\]", "  ", text, flags=re.I)
    text = re.sub(
        r"\[/?(?:b|i|u|s|strike|sup|sub|color|size|font|url|email|img|image|td|th|c|user|small|big|strong|em)(?:[= \t][^\]\n]*)?\]",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"\[/?(?:br|hr|h[1-6]|center|left|right|align|indent|quote|code|pre|mediainfo|note|spoiler|hide|collapse|expand|box|list|ul|ol|table|tr|youtube|video|comparison)"
        r"(?:[= \t][^\]\n]*)?/?\]",
        "\n",
        text,
        flags=re.I,
    )
    text = re.sub(r"\[/li\]", "\n", text, flags=re.I)
    text = re.sub(r"\n?\[(?:\*|li)\][ \t]*", "\n- ", text, flags=re.I)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


async def _pack_files(meta: Meta) -> list[str]:
    if not meta.tv_pack:
        return []
    job = Path(meta.base_dir) / "tmp" / meta.uuid if meta.uuid else None
    return await asyncio.to_thread(pack_filenames, meta, job)


def _answer(meta: Meta, key: str) -> Any:
    return meta.answers.get(key, meta.manual_answers.get(key))


def _resolved_coverage(meta: Meta, format_name: str, files: list[str]) -> str:
    if format_name == "MOVIE":
        return ""
    answered = _answer(meta, "animez.episodes")
    if meta.tv_pack:
        return pack_coverage(meta, files, answered.strip() if isinstance(answered, str) else "")
    if isinstance(answered, str) and answered.strip():
        return answered.strip()
    if re.fullmatch(r"E?\d+", meta.episode, re.I):
        return meta.episode
    return str(meta.episode_int) if meta.episode_int > 0 else ""


def _title_key(meta: Meta, record: AnimeZRecord) -> str:
    return f"animez.title.{meta.mal_id}.{record.id}.{record.anidb_id}"


def _main_title(meta: Meta, record: AnimeZRecord) -> str:
    title = meta.answers.get("animez.title") or meta.manual_answers.get(_title_key(meta, record))
    return title.strip() if isinstance(title, str) and title.strip() else record.main_title


def _flag(meta: Meta, key: str) -> bool:
    answer = _answer(meta, key)
    if isinstance(answer, str):
        answer, _ = parse_answer(Question(key, "confirm", ""), answer)
    return answer is True


def _report_path(meta: Meta) -> Path | None:
    if not meta.base_dir or not meta.uuid:
        return None
    return Path(meta.base_dir) / "tmp" / meta.uuid / "MEDIAINFO_CLEANPATH.txt"


@dataclass(frozen=True)
class _PreviewResolution:
    name: str
    confirmed: bool
    note: str = ""
    record: AnimeZRecord | None = None
    collection: str = ""
    needs_prompt: bool = False
    blocked: bool = False


def _preview_display_name(resolution: _PreviewResolution) -> str | None:
    if resolution.confirmed or resolution.blocked:
        return resolution.name or None
    return f"{PROVISIONAL_PREFIX}{resolution.name}" if resolution.name else None


def _best_effort_title(
    meta: Meta,
    *,
    title: str,
    year: int,
    format_name: str,
    coverage: str = "",
    complete: bool = False,
    special_count: int = 0,
    extras: bool = False,
) -> str:
    base = title.strip()
    if not base:
        return ""
    group = (meta.tag or "").removeprefix("-").strip().strip("[]")
    name = base.removesuffix(f" [{group}]") if group else base
    has_year = bool(re.search(r"\([12]\d{3}\)", name))
    is_complete = complete or format_name == "MOVIE"
    if meta.tv_pack and not is_complete and meta.season and not has_year and not re.search(r"\bSeason\s+\d+\b", name, re.I):
        season_match = re.fullmatch(r"S?(\d+)", str(meta.season).strip(), re.I)
        if season_match and int(season_match[1]) != 1:
            name += f" (Season {int(season_match[1]):02d})"
    if not is_complete and coverage:
        match = re.fullmatch(r"E?(\d+)(?:-E?(\d+))?", coverage, re.I)
        if match:
            formatted = f"{int(match[1]):02d}-{int(match[2]):02d}" if match[2] else f"{int(match[1]):02d}"
            name += f" - {formatted}"
        else:
            name += f" - {coverage}"
    if special_count and meta.tv_pack:
        name += f" + {special_label(special_count)}"
    if extras and meta.type == "REMUX" and format_name != "MOVIE":
        name += " + Extras"
    if not has_year and 1000 <= year <= 9999:
        name += f" ({year})"
    tags: list[str] = []
    with suppress(OSError, ValueError):
        tags = media_tags(meta, _report_path(meta), [], require_report=False)
    if group:
        name += f" [{group}]"
    name += "".join(f" [{tag}]" for tag in tags)
    return name


def _format_preview_title(
    meta: Meta,
    *,
    title: str,
    year: int,
    format_name: str,
    episodes: str | None = None,
    airing: str | None = None,
    complete: bool = False,
    special_count: int = 0,
    extras: bool = False,
) -> tuple[str, str, str]:
    has_year = bool(re.search(r"\([12]\d{3}\)", title))
    if not has_year and not 1000 <= year <= 9999:
        fallback = _best_effort_title(
            meta,
            title=title,
            year=year,
            format_name=format_name,
            coverage=episodes or "",
            complete=complete,
            special_count=special_count,
            extras=extras,
        )
        return fallback, "", "Release year is missing"
    try:
        reviewed = review_title(
            meta,
            _report_path(meta),
            title=title,
            year=year,
            format_name=format_name,
            episodes=episodes,
            airing=airing,
            complete=complete,
            special_count=special_count,
            extras=extras,
            require_report=False,
        )
        return reviewed.name, reviewed.collection, ""
    except (OSError, ValueError) as error:
        fallback = _best_effort_title(
            meta,
            title=title,
            year=year,
            format_name=format_name,
            coverage=episodes or "",
            complete=complete,
            special_count=special_count,
            extras=extras,
        )
        return fallback, "", str(error)


def _local_title(meta: Meta, files: list[str]) -> str:
    answered = meta.answers.get("animez.title")
    base = answered.strip() if isinstance(answered, str) and answered.strip() else (meta.title or meta.original_title or meta.name or "").strip()
    if not base:
        return ""
    year = _season_media(meta).get("year") or _number(meta.year)
    format_name = "MOVIE" if meta.category == "MOVIE" else "TV"
    coverage = _resolved_coverage(meta, format_name, files)
    extras = _flag(meta, "animez.extras")
    formatted, _, _ = _format_preview_title(
        meta,
        title=base,
        year=year,
        format_name=format_name,
        episodes=coverage or None,
        complete=format_name == "MOVIE",
        special_count=count_specials(files, meta, base),
        extras=extras,
    )
    return formatted


def _selection_for(meta: Meta, record: AnimeZRecord, title: str, coverage: str, files: list[str]) -> AnimeZSelection:
    complete = record.format_name == "MOVIE"
    if record.airing == "finished" and record.episode_count:
        whole_pack = re.fullmatch(r"E?0*1-E?0*([1-9]\d*)", coverage, re.I)
        complete |= bool(meta.tv_pack and whole_pack and int(whole_pack[1]) == record.episode_count)
        complete |= record.episode_count == 1 and not meta.tv_pack and (not coverage or bool(re.fullmatch(r"E?0*1", coverage, re.I)))
    return {
        "anime_id": record.id,
        "anidb_id": record.anidb_id,
        "episode_count": record.episode_count,
        "mal_id": meta.mal_id,
        "title": title,
        "year": record.year,
        "format_name": record.format_name,
        "episodes": coverage or None,
        "airing": record.airing,
        "complete": complete,
        "specials": _flag(meta, "animez.specials") or count_specials(files, meta, title) > 0,
        "extras": _flag(meta, "animez.extras"),
    }


async def _select_wire(meta: Meta, key: str, label: str, suggested: str, options: dict[str, str]) -> str:
    explicit = _answer(meta, key)
    if explicit is not None:
        value = str(explicit).strip()
        if not value or (options and value not in options):
            raise AnimeZUploadError(f"AnimeZ needs a valid {label} from the current form")
        return value
    if suggested and options:
        candidates = [value for value, title in options.items() if _normalized(suggested) in {_normalized(value), _normalized(title)}]
        if len(candidates) == 1:
            return candidates[0]
    answer = await ask(
        meta,
        Question(
            key,
            "choice" if options else "text",
            f"Choose the AnimeZ {label}" if options else f"Enter the AnimeZ form value for {label}",
            choices=choices_from(options),
            default=suggested if not options and suggested else None,
            hint=f"Expected value: {suggested}" if not options and suggested else "",
            tracker="ANIMEZ",
        ),
    )
    if not isinstance(answer, str) or not answer.strip():
        raise AnimeZUploadError(f"AnimeZ needs a {label} before upload")
    return answer.strip()


def _language_key(value: str) -> str | None:
    """Compare full BCP 47 tags to localized form labels without dropping qualifiers."""
    text = value.strip()
    try:
        if re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*", text):
            language = langcodes.Language.get(text)
        elif "(" in text:
            # language_names.find falls back to the base language for unknown qualifiers.
            return _normalized(text)
        else:
            language = language_names.find(text)
        if language.language not in {None, "und", "unknown", "zxx", "mul"}:
            return _normalized(language_names.display_name(language))
    except LookupError, ValueError:
        pass
    return None


async def _language_ids(
    meta: Meta,
    form: AnimeZUploadForm,
    *,
    subtitle: bool,
    defer_if_missing_options: bool = False,
) -> tuple[tuple[int, ...], bool]:
    key = "animez.subtitles" if subtitle else "animez.languages"
    label = "subtitle languages" if subtitle else "audio languages"
    name = _control(form, SUBTITLE_NAMES if subtitle else AUDIO_NAMES)
    options = {value: title for value, title in form.options.get(name, {}).items() if _number(value) > 0}
    codes: dict[str, list[int]] = {}
    for value, title in options.items():
        if code := _language_key(title):
            codes.setdefault(code, []).append(int(value))
    if subtitle:
        source = detected_subtitles(meta, _report_path(meta))
        languages = source or []
    else:
        source = main_audio_languages(meta, _report_path(meta))
        strings = [source] if isinstance(source, str) else source or []
        languages = [word.strip() for item in strings for word in item.split(",") if word.strip()]
    answer = _answer(meta, key)
    if answer is None:
        if subtitle and source is None:
            raise AnimeZUploadError("AnimeZ needs confirmed subtitle languages. MediaInfo did not identify the subtitle tracks.")
        if subtitle and not languages:
            return (), False
        matches: list[list[int]] = []
        for value in languages:
            ids = codes.get(_language_key(value) or "", [])
            if subtitle and not ids and (base := language_code(value)):
                # A generic option covers variants the editor does not list separately.
                # Never substitute a different territory or script.
                ids = codes.get(_language_key(base) or "", [])
            matches.append(ids)
        if matches and all(len(ids) == 1 for ids in matches):
            return tuple(dict.fromkeys(ids[0] for ids in matches)), False
        if defer_if_missing_options and (subtitle or not options):
            return (), True
        if subtitle:
            unresolved = ", ".join(value for value, ids in zip(languages, matches, strict=True) if len(ids) != 1)
            raise AnimeZUploadError(f"AnimeZ needs confirmed subtitle languages. No unique editor match for {unresolved}.")
    if subtitle:
        # Explicit IDs remain supported, but never ask the uploader to look them up.
        if isinstance(answer, str):
            answer = split_list(answer)
    else:
        answer = await ask(
            meta,
            Question(
                key,
                "list",
                "Enter the AnimeZ IDs for audio languages, comma separated",
                hint="Detected: " + ", ".join(languages) + ". Known IDs: " + ", ".join(f"{title}={value}" for value, title in options.items())[:240],
                tracker="ANIMEZ",
            ),
        )
    if not isinstance(answer, list):
        raise AnimeZUploadError(f"AnimeZ needs confirmed {label} before upload")
    values = cast(list[str], answer)
    if (not values and not subtitle) or any(_number(value) <= 0 or (options and value not in options) for value in values):
        raise AnimeZUploadError(f"AnimeZ needs valid {label} before upload")
    return tuple(dict.fromkeys(_number(value) for value in values)), False


def _video_source(meta: Meta) -> Path | None:
    candidates: list[Any] = [meta.video, meta.path, *(meta.filelist or [])]
    for item in candidates:
        if not item:
            continue
        path = Path(str(item))
        if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
            return path
    return None


class AnimeZTracker:
    """Expose the member web flow through UA's normal tracker dispatcher."""

    tracker = "ANIMEZ"
    display_name = "AnimeZ"
    auth_type = "cookies"
    base_url = ORIGIN
    torrent_url = f"{ORIGIN}/torrents/"
    tracker_urls = ("animez.to", "tracker.animez.to")
    source_flag = "ANIMEZ"
    supported_categories = ("TV", "MOVIE")
    supports_screenshots = True
    local_screenshot_attachments = True
    banned_groups: tuple[str, ...] = ()

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.settings: dict[str, Any] = config.get("TRACKERS", {}).get(self.tracker, {})
        self.cookie_validator = CookieValidator(config)
        self._preview_prompted = False
        self._prompt_result: _PreviewResolution | None = None
        self._prompt_meta: Meta | None = None

    def _session(self, cookies: CookieJar) -> httpx.AsyncClient:
        return httpx.AsyncClient(cookies=cookies, timeout=60)

    async def _member_cookies(self, meta: Meta) -> CookieJar:
        cookies = await self.cookie_validator.load_session_cookies(meta, self.tracker)
        if not cookies:
            raise AnimeZUploadError("Add a valid AnimeZ cookie export under data/cookies/ANIMEZ.txt")
        return cookies

    def get_additional_checks(self, meta: Meta) -> bool:
        if meta.category not in self.supported_categories or meta.is_disc or meta.type == "DISC" or meta.resolution not in RESOLUTIONS:
            raise TrackerRuleError("AnimeZ upload support requires a video release with a supported progressive resolution")
        if meta.mal_id <= 0:
            raise TrackerRuleError("AnimeZ needs a matching MyAnimeList ID; select it during prep or use --mal")
        try:
            media_tags(meta, _report_path(meta), [], require_report=False)
        except ValueError as error:
            raise TrackerRuleError(str(error)) from None
        return True

    async def _catalog(self, client: AnimeZ, meta: Meta) -> tuple[list[AnimeZRecord], dict[str, Any]]:
        answered = meta.answers.get("animez.title")
        candidates = (meta.title, meta.original_title, answered if isinstance(answered, str) else "")
        queries = dict.fromkeys(title.strip() for title in candidates if title and title.strip())
        for query in queries:
            payload = await client.search(query)
            entries = {record.id: record for item in cast(list[Any], payload["animes"]) if isinstance(item, dict) and (record := _record(cast(dict[str, Any], item), meta))}
            if entries:
                return list(entries.values()), payload
        raise AnimeZUploadError(f"No supported AnimeZ catalog entry matched MAL {meta.mal_id}")

    async def search_existing(self, meta: Meta) -> list[DupeEntry]:
        if meta.debug:
            return []
        async with self._session(await self._member_cookies(meta)) as session:
            client = AnimeZ(session)
            records, payload = await self._catalog(client, meta)
            known = _number(_answer(meta, "animez.entry") or meta.animez_review.get("anime_id"))
            if known:
                records = [record for record in records if record.id == known]
                if not records:
                    raise AnimeZUploadError("AnimeZ catalog entry changed. Review the release again")
            checked = [asdict(record) for record in records]
            if meta.animez_review and meta.animez_review.get("catalog") not in checked:
                raise AnimeZUploadError("AnimeZ catalog changed. Review and confirm the release again")
            status = meta.tracker_status.setdefault(self.tracker, {})
            if status.get("checked_catalog") and any(record not in status["checked_catalog"] for record in checked):
                raise AnimeZUploadError("AnimeZ catalog changed since the duplicate check")
            status["checked_catalog"] = checked
            status["pack_coverage"] = ""
            if meta.tv_pack and len(records) == 1 and not meta.animez_review:
                status["pack_coverage"] = _resolved_coverage(meta, records[0].format_name, await _pack_files(meta))
            return await self._existing(client, meta, records, payload)

    async def _existing(self, client: AnimeZ, meta: Meta, records: list[AnimeZRecord], payload: dict[str, Any], selection: AnimeZSelection | None = None) -> list[DupeEntry]:
        rows = payload.get("torrents")
        if not isinstance(rows, list):
            raise AnimeZUploadError("AnimeZ search did not return a torrent list")
        rows = list(rows)
        # Counts change independently of catalog identity. Check them on every
        # search, including the final check before the draft is submitted.
        counts = {_number(item.get("id")): item.get("torrents_count") for item in payload["animes"] if isinstance(item, dict)}
        fallback_titles: dict[str, None] = {}
        for record in records:
            count = counts.get(record.id)
            if count is None:
                # Older search responses lack a count. Never trust a saturated page.
                if len(payload["torrents"]) >= 10:
                    raise AnimeZUploadError("Incomplete AnimeZ search. The catalog did not report the number of torrents")
                if _normalized(record.title) != _normalized(meta.title):
                    fallback_titles[record.title] = None
                continue
            if not re.fullmatch(r"[0-9]{1,9}", str(count)):
                raise AnimeZUploadError("Invalid AnimeZ catalog torrent count")
            if int(count):
                rows.extend(await client.torrent_listing(record.id, int(count)))
        for title in fallback_titles:
            preferred = (await client.search(title)).get("torrents")
            if not isinstance(preferred, list):
                raise AnimeZUploadError("AnimeZ preferred title search did not return a torrent list")
            if len(preferred) >= 10:
                raise AnimeZUploadError("Incomplete AnimeZ preferred title search. Check the catalog before uploading")
            rows.extend(preferred)
        matches = {record.id for record in records}
        results: dict[int, AnimeZEntry] = {}
        for index, item in enumerate(rows):
            if not isinstance(item, dict):
                raise AnimeZUploadError("AnimeZ search returned an invalid torrent entry")
            row = cast(dict[str, Any], item)
            anime = row.get("anime")
            anime_id = _number(row.get("anime_id") or (cast(dict[str, Any], anime).get("id") if isinstance(anime, dict) else None))
            if anime_id and anime_id not in matches:
                continue
            name = row.get("name") or row.get("release_name") or row.get("title")
            if not isinstance(name, str) or not name.strip():
                raise AnimeZUploadError("AnimeZ search returned a torrent without a name")
            torrent_id = _number(row.get("id"))
            key = torrent_id or -index - 1
            entry = evidence({**row, "anime_id": anime_id or None})
            size = _number(row.get("file_size") or row.get("size")) or row.get("size")
            entry.update(id=torrent_id or None, size=size, link=f"{self.torrent_url}{torrent_id}" if torrent_id else None)
            if row.get("rip_type"):
                entry["type"] = row["rip_type"]
            results[key] = merge_evidence(results[key], entry) if key in results else entry
        # A Complete badge has no episode range in the release name. Compare
        # the incoming pack using the same coverage calculation as the preview.
        complete = [entry for entry in results.values() if (entry.get("collection") or "").casefold() == "complete"]
        if complete and len(records) == 1:
            record = records[0]
            if selection is None:
                files = await _pack_files(meta)
                coverage = _resolved_coverage(meta, record.format_name, files)
                selection = _selection_for(meta, record, record.title, coverage, files)
            rip = _rip_type(meta)
            if (saved := _answer(meta, "animez.rip_type")) is not None:
                value = str(saved).strip()
                options = (await client.upload_form()).options.get("rip_type", {})
                rip = options.get(value, "" if options else value)
            for entry in complete:
                entry["complete_match"] = bool(selection.get("complete") and entry.get("anime_id") == record.id and rip in LISTING_RIPS and entry.get("type") == rip)
        return list(results.values())

    async def _lookup_anidb_main_title(self, meta: Meta, record: AnimeZRecord) -> tuple[int, str]:
        return await resolve_anidb_identity(
            mal_id=meta.mal_id,
            anidb_id=record.anidb_id,
            anilist_id=_season_media(meta).get("id", 0),
            base_dir=meta.base_dir or "",
            config=self.config,
        )

    @staticmethod
    def _exact_entry(meta: Meta, records: list[AnimeZRecord]) -> AnimeZRecord | None:
        raw = _answer(meta, "animez.entry")
        if raw is None:
            return records[0] if len(records) == 1 else None
        return next((item for item in records if item.id == _number(raw)), None)

    async def _ask_entry(self, meta: Meta, records: list[AnimeZRecord]) -> AnimeZRecord | None:
        choices = {str(item.id): f"{item.title} ({item.year}, {item.format_name}) #{item.id}" for item in records}
        answer = await ask(
            meta,
            Question(
                "animez.entry",
                "choice",
                "Which AnimeZ catalog entry matches this release?",
                title="AnimeZ catalog entry",
                choices=choices_from(choices),
                tracker=self.tracker,
            ),
        )
        return next((item for item in records if str(item.id) == answer), None)

    async def _ask_title(self, meta: Meta, record: AnimeZRecord, provisional_title: str = "") -> str:
        summary: dict[str, str] = {"Catalog": f"{record.title} ({record.year}, {record.format_name})"}
        if provisional_title:
            summary["Provisional title"] = provisional_title
        value = await ask(
            meta,
            Question(
                _title_key(meta, record),
                "text",
                "Confirm the exact AniDB main title for AnimeZ",
                title="AnimeZ AniDB main title",
                default=record.title,
                hint="Keep any parenthesized year that belongs to the AniDB main title.",
                summary=summary,
                tracker=self.tracker,
            ),
        )
        return value.strip() if isinstance(value, str) and value.strip() else ""

    async def _ask_episodes(self, meta: Meta, record: AnimeZRecord, files: list[str]) -> str:
        kind = "episode range (e.g. 14-26) or count starting at episode 1 (13 means 01-13)" if meta.tv_pack else "episode number"

        def validate(value: str) -> str | None:
            if meta.tv_pack and not pack_coverage(meta, files, value.strip()):
                return "Enter an increasing range like 01-13 or a matching episode count of at least 2."
            return None

        value = await ask(
            meta,
            Question(
                "animez.episodes",
                "text",
                f"Enter the AnimeZ {kind}",
                title="AnimeZ episode coverage",
                summary={"Catalog": f"{record.title} ({record.year}, {record.format_name})"},
                tracker=self.tracker,
                validate=validate,
            ),
        )
        if not isinstance(value, str) or not value.strip():
            return ""
        coverage = pack_coverage(meta, files, value.strip()) if meta.tv_pack else value.strip()
        meta.manual_answers["animez.episodes"] = coverage
        return coverage

    def _provisional_for_record(self, meta: Meta, record: AnimeZRecord, title: str, coverage: str, files: list[str]) -> tuple[str, str]:
        selection = _selection_for(meta, record, title, coverage, files)
        formatted, _, error = _format_preview_title(
            meta,
            title=title,
            year=record.year,
            format_name=record.format_name,
            episodes=selection.get("episodes"),
            airing=record.airing,
            complete=selection.get("complete", False),
            special_count=count_specials(files, meta, title),
            extras=selection.get("extras", False),
        )
        return formatted, error

    async def _resolve_preview(self, meta: Meta, *, allow_prompt: bool) -> _PreviewResolution:
        files = await _pack_files(meta)
        if meta.debug:
            return _PreviewResolution(
                name=_local_title(meta, files),
                confirmed=False,
                note="Debug mode skips AnimeZ catalog lookup; the exact AniDB title is resolved on a real upload.",
            )
        if meta.mal_id <= 0:
            return _PreviewResolution(
                name=_local_title(meta, files),
                confirmed=False,
                note="Set the MyAnimeList ID (--mal) to match the AnimeZ catalog and confirm the AniDB main title.",
            )
        try:
            async with self._session(await self._member_cookies(meta)) as session:
                records, _ = await self._catalog(AnimeZ(session), meta)
        except AnimeZUploadError as error:
            logger.debug(f"ANIMEZ: preview catalog lookup fell back to provisional title: {error}", extra={"markup": False})
            return _PreviewResolution(
                name=_local_title(meta, files),
                confirmed=False,
                note=f"{error}. Confirm the AnimeZ catalog match and AniDB main title before upload.",
            )

        identity = await self._resolve_identity(meta, records, files, allow_prompt=allow_prompt)
        if isinstance(identity, _PreviewResolution):
            return identity
        record, selection = identity
        try:
            review = await asyncio.to_thread(
                prepare, Path(meta.base_dir) / "tmp" / meta.uuid, **selection, meta=meta, preview=True, previous=cast(AnimeZReleaseReview, meta.animez_review)
            )
        except (OSError, ValueError) as error:
            logger.info(f"[bold red]ANIMEZ: {error}[/bold red]")
            formatted, _ = self._provisional_for_record(meta, record, selection["title"], selection.get("episodes") or "", files)
            return _PreviewResolution(name=formatted, confirmed=False, blocked=True, note=str(error), record=record)
        review["catalog"] = asdict(record)
        meta.animez_review = dict(review)
        return _PreviewResolution(name=review["name"], confirmed=True, record=record, collection=review["collection"])

    async def _resolve_identity(
        self, meta: Meta, records: list[AnimeZRecord], files: list[str], *, allow_prompt: bool
    ) -> tuple[AnimeZRecord, AnimeZSelection] | _PreviewResolution:
        record = self._exact_entry(meta, records)
        if record is None:
            if allow_prompt and is_interactive(meta):
                check_prompt_allowed()
                self._preview_prompted = True
                record = await self._ask_entry(meta, records)
            if record is None:
                sample = records[0]
                provisional, _ = self._provisional_for_record(
                    meta, sample, _main_title(meta, sample) or sample.title, _resolved_coverage(meta, sample.format_name, files), files
                )
                return _PreviewResolution(
                    name=provisional,
                    confirmed=False,
                    note="Select the exact matching AnimeZ catalog entry before upload.",
                    record=sample,
                    needs_prompt=is_interactive(meta) and not allow_prompt,
                )

        catalog_record = record
        coverage = _resolved_coverage(meta, record.format_name, files)
        title = _main_title(meta, record)
        if not title:
            aid, resolved_title = await self._lookup_anidb_main_title(meta, record)
            record = replace(record, anidb_id=aid)
            title = _main_title(meta, record) or resolved_title
        if not title:
            provisional, _ = self._provisional_for_record(meta, record, record.title, coverage, files)
            if allow_prompt and is_interactive(meta):
                check_prompt_allowed()
                self._preview_prompted = True
                title = await self._ask_title(meta, record, provisional)
            if not title:
                return _PreviewResolution(
                    name=provisional,
                    confirmed=False,
                    note="Provisional title uses the catalog name. Confirm the exact AniDB main title before upload (or pass --answer animez.title=...).",
                    record=record,
                    needs_prompt=is_interactive(meta) and not allow_prompt,
                )

        selection = _selection_for(meta, record, title, coverage, files)
        if record.format_name != "MOVIE" and not coverage and not selection.get("complete"):
            if allow_prompt and is_interactive(meta):
                check_prompt_allowed()
                self._preview_prompted = True
                answered = await self._ask_episodes(meta, record, files)
                if answered:
                    coverage = answered
                    selection = _selection_for(meta, record, title, coverage, files)
            if not coverage and not selection.get("complete"):
                provisional, _ = self._provisional_for_record(meta, record, title, coverage, files)
                return _PreviewResolution(
                    name=provisional,
                    confirmed=False,
                    note="Episode coverage could not be inferred automatically; confirm it before upload (or pass --answer animez.episodes=...).",
                    record=record,
                    needs_prompt=is_interactive(meta) and not allow_prompt,
                )

        return catalog_record, selection

    async def get_name(self, meta: Meta) -> str | None:
        if meta.animez_review and meta.tracker_status.get(self.tracker, {}).get("checked_catalog") and not meta.debug:
            return str(meta.animez_review["name"])
        try:
            resolution = await self._resolve_preview(meta, allow_prompt=is_interactive(meta))
        except PromptBlockedError:
            resolution = await self._resolve_preview(meta, allow_prompt=False)
        if self._preview_prompted:
            self._prompt_result = resolution
            self._prompt_meta = meta
        return _preview_display_name(resolution)

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        resolution = self._prompt_result if self._prompt_meta is meta and self._prompt_result else await self._resolve_preview(meta, allow_prompt=False)
        self._prompt_result = None
        self._prompt_meta = None
        self._preview_prompted = False
        if resolution.needs_prompt:
            check_prompt_allowed()
        data: dict[str, Any] = {}
        deferred: dict[str, str] = {}
        preview_name = _preview_display_name(resolution)
        if resolution.confirmed:
            data["name"] = resolution.name
            data["manual_checks"] = meta.animez_review["manual_checks"]
        elif resolution.blocked:
            if resolution.name:
                data["candidate_name"] = resolution.name
            data["blocked_reason"] = resolution.note or "Upload blocked by AnimeZ rules"
            deferred["name"] = resolution.note or "Upload blocked by AnimeZ rules"
        else:
            if resolution.name:
                data["provisional_name"] = resolution.name
            deferred["name"] = resolution.note or "The AnimeZ title is prepared after the AniDB main title and episode coverage are resolved."
        if resolution.record is not None:
            data["anime_id"] = resolution.record.id
            data["format"] = resolution.record.format_name
        else:
            deferred["anime_id"] = "Matched to the AnimeZ catalog by MyAnimeList ID before upload."
        if resolution.collection:
            data["collection"] = resolution.collection
        data.update(
            {
                "resolution": _answer(meta, "animez.resolution") or meta.resolution,
                "rip_type": _answer(meta, "animez.rip_type") or _rip_type(meta),
                "audio": _answer(meta, "animez.languages") or main_audio_languages(meta, _report_path(meta)),
                "subtitles": _answer(meta, "animez.subtitles") if _answer(meta, "animez.subtitles") is not None else detected_subtitles(meta, _report_path(meta)),
            }
        )
        return payload_preview.describe(
            self.tracker,
            data,
            name=preview_name,
            deferred=deferred,
        )

    async def validate_credentials(self, meta: Meta) -> bool:
        if meta.debug:
            return True
        try:
            async with self._session(await self._member_cookies(meta)) as session:
                await AnimeZ(session).upload_form()
        except AnimeZUploadError as error:
            logger.info(f"ANIMEZ: {error}", extra={"markup": False})
            meta.tracker_status.setdefault(self.tracker, {})["status_message"] = str(error)
            return False
        return True

    async def _selection(self, client: AnimeZ, meta: Meta) -> AnimeZSelection:
        records, payload = await self._catalog(client, meta)
        previous = meta.animez_review
        files = await _pack_files(meta)
        checked = meta.tracker_status.get(self.tracker, {}).get("checked_catalog")
        if checked:
            records = [record for record in records if asdict(record) in checked]
            if not records:
                raise AnimeZUploadError("AnimeZ catalog changed since the duplicate check. Review and confirm again")
        if previous:
            record = next((item for item in records if asdict(item) == previous.get("catalog")), None)
            known = _answer(meta, "animez.entry")
            if record is None or (known is not None and _number(known) != record.id):
                raise AnimeZUploadError("AnimeZ catalog changed. Review and confirm the release again")
            coverage = _resolved_coverage(meta, record.format_name, files)
            # The catalog can omit AniDB. Preserve the ARM identity bound at confirmation.
            if not record.anidb_id:
                record = replace(record, anidb_id=previous["selection"]["anidb_id"])
            title = _main_title(meta, record) or previous["selection"]["title"]
            selection = _selection_for(meta, record, title, coverage, files)
            if selection != previous["selection"]:
                raise AnimeZUploadError("AnimeZ selection changed. Review and confirm the release again")
        else:
            identity = await self._resolve_identity(meta, records, files, allow_prompt=True)
            if isinstance(identity, _PreviewResolution):
                raise AnimeZUploadError(identity.note)
            record, selection = identity
        # Recheck before creating a draft. An earlier confirmation only
        # applies to the same conflicts that were actually shown.
        current = await self._existing(client, meta, [record], payload, selection)
        matches = conflicts(current, meta)
        if duplicate := matching_complete(matches):
            raise AnimeZUploadError(f"AnimeZ duplicate coverage. A matching complete release already exists. {duplicate.get('link') or ''}")
        if matches and not is_interactive(meta):
            raise AnimeZUploadError("AnimeZ duplicate coverage requires review before upload")
        if matches and checked:
            initial = conflicts(meta.initial_dupes.get(self.tracker, []), meta)
            if any(not any(_same_conflict(entry, prior) for prior in initial) for entry in matches):
                raise AnimeZUploadError("AnimeZ duplicate coverage changed. Review the new matches before uploading")
        return selection

    async def _capture_screenshots(self, video: Path, meta: Meta, count: int) -> None:
        from src.takescreens import TakeScreensManager

        # A top-up must preserve the registered groups even on a mixed job or --retake.
        capture_meta = meta.copy()
        capture_meta.trackers = [self.tracker]
        capture_meta.retake = False
        await TakeScreensManager(self.config).screenshots(
            path=str(video),
            filename=video.name,
            folder_id=meta.uuid,
            base_dir=meta.base_dir,
            meta=capture_meta,
            num_screens=count,
            force_screenshots=True,
            cleanup_after_capture=False,
            capture_group="main",
        )

    async def _review(self, job: Path, meta: Meta, selection: AnimeZSelection) -> AnimeZReleaseReview:
        try:
            return await asyncio.to_thread(prepare, job, **selection, meta=meta, previous=cast(AnimeZReleaseReview, meta.animez_review))
        except MissingScreenshotsError as error:
            if meta.is_disc or (video := _video_source(meta)) is None:
                raise
            logger.info(f"ANIMEZ: Capturing {error.missing} additional full-size screenshot(s).")
            (job / "screenshots").mkdir(parents=True, exist_ok=True)
            await self._capture_screenshots(video, meta, error.missing)
        return await asyncio.to_thread(prepare, job, **selection, meta=meta)

    async def _fields(
        self,
        meta: Meta,
        review: AnimeZReleaseReview,
        form: AnimeZUploadForm,
        *,
        defer_missing_options: bool = False,
    ) -> AnimeZFormValues:
        collection = review["collection"].lower()

        async def field_value(key: str, label: str, suggested: str, control: str) -> str:
            options = form.options.get(control, {})
            if defer_missing_options and not options and _answer(meta, key) is None:
                return ""
            return await _select_wire(meta, key, label, suggested, options)

        resolution = await field_value("animez.resolution", "resolution", meta.resolution, "resolution")
        rip = await field_value("animez.rip_type", "rip type", _rip_type(meta), "rip_type")
        collection_options = form.options.get("collection_type", {})
        if not collection_options and _answer(meta, "animez.collection") is None and collection in {"single", "batch", "complete"}:
            collection_value = "" if defer_missing_options else collection
        else:
            collection_value = await field_value("animez.collection", "collection type", collection, "collection_type")
        format_value = await _select_wire(meta, "animez.format", "format", review["format"], form.options.get("format", {}))
        saved = load_review(Path(meta.base_dir) / "tmp" / meta.uuid).get("content")
        notes = saved if isinstance(saved, str) else meta.description_override or meta.description_inline
        group = (meta.tag or "").removeprefix("-").strip()
        description = "\n\n".join(text for text in (notes, f"Release group: {group}" if group else "") if text)
        coverage = re.fullmatch(r"E?(\d+)(?:-E?(\d+))?", review["episodes"] or "", re.I)
        languages, _ = await _language_ids(meta, form, subtitle=False, defer_if_missing_options=defer_missing_options)
        subtitles, subtitles_deferred = await _language_ids(meta, form, subtitle=True, defer_if_missing_options=defer_missing_options)
        return AnimeZFormValues(
            resolution=resolution,
            rip_type=rip,
            collection_type=collection_value,
            languages=languages,
            subtitles=subtitles,
            subtitles_deferred=subtitles_deferred,
            description=description,
            anonymous=bool(meta.anon or self.settings.get("anon", False)),
            episode_start=int(coverage[1]) if coverage else None,
            episode_end=int(coverage[2]) if coverage and coverage[2] else None,
            format_value=format_value,
            languages_key=form.controls.get(_control(form, AUDIO_NAMES), "languages[]"),
            subtitles_key=form.controls.get(_control(form, SUBTITLE_NAMES), "subtitles[]"),
        )

    async def upload(self, meta: Meta) -> bool:
        status = meta.tracker_status.setdefault(self.tracker, {})
        try:
            self.get_additional_checks(meta)
            if meta.debug:
                status.update(
                    status_message="Debug mode. AnimeZ will resolve the catalog entry and member form on a real upload.",
                    skip_client_injection=True,
                )
                return True
            announce = self.settings.get("announce_url")
            if not isinstance(announce, str) or not announce:
                raise AnimeZUploadError("Set the personal AnimeZ announce URL in the tracker configuration")
            job = Path(meta.base_dir) / "tmp" / meta.uuid
            async with self._session(await self._member_cookies(meta)) as session:
                client = AnimeZ(session)
                selection = await self._selection(client, meta)
                review = await self._review(job, meta, selection)
                if meta.animez_review and review["name"] != meta.animez_review["name"]:
                    raise AnimeZUploadError("AnimeZ release name changed. Review and confirm the release again")
                if selection.get("specials") and not _flag(meta, "animez.specials"):
                    specials = review["files"]["specials"]
                    labels = ", ".join(filter(None, map(half_episode, specials)))
                    description = f"{len(specials)} {special_label(len(specials)).lower()}"
                    if labels:
                        description += f" ({labels})"
                    question = Question(
                        "animez.specials",
                        "confirm",
                        f"Include {description} on this same AniDB entry? Choose no for a separate OVA or ONA.",
                        tracker=self.tracker,
                        default=False,
                        remember=False,
                    )
                    if _answer(meta, question.key) is not None or not is_interactive(meta) or not await ask(meta, question):
                        raise AnimeZUploadError(f"AnimeZ needs confirmation for {description}. Include only specials sharing the same AniDB entry.")
                for warning in review.get("warnings", []):
                    logger.info(f"[bold red]ANIMEZ: Warning — {warning}[/bold red]")
                if review["unresolved"]:
                    for warning in review["unresolved"]:
                        logger.info(f"[bold red]ANIMEZ: Warning — {warning}[/bold red]")
                    checks = " ".join(review["unresolved"])
                    if not is_interactive(meta) or not await ask(
                        meta,
                        Question(
                            "animez.eligibility",
                            "confirm",
                            f"AnimeZ eligibility checks: {checks} Have you verified these requirements?",
                            tracker=self.tracker,
                            remember=False,
                            default=False,
                        ),
                    ):
                        raise AnimeZUploadError(f"AnimeZ requires eligibility review. {checks}")
                form = await client.upload_form()
                fields = await self._fields(meta, review, form, defer_missing_options=True)

                async def resolve_editor_fields(editor: AnimeZUploadForm) -> AnimeZFormValues:
                    return await self._fields(meta, review, editor)

                result = await client.upload(
                    job,
                    selection,
                    fields,
                    announce=announce,
                    meta=meta,
                    form=form,
                    resolve_fields=resolve_editor_fields,
                    review=review,
                )
        except AnimeZUploadError as error:
            if error.torrent_id is not None:
                status["torrent_id"] = error.torrent_id
            status["status_message"] = str(error)
            return False
        except TrackerRuleError as error:
            status["status_message"] = error.reason
            return False
        except ValueError as error:
            status["status_message"] = str(error)
            return False
        except OSError, TypeError:
            status["status_message"] = "Check the AnimeZ release details and the job's torrent, screenshots, and MediaInfo"
            return False

        status.update(
            torrent_id=result.torrent_id,
            status_message=f"AnimeZ published and verified {self.torrent_url}{result.torrent_id}. Seeding unconfirmed.",
            client_status="not_attempted",
            screenshot_ids=list(result.screenshot_ids),
            seeding_status="unconfirmed",
        )
        return True
