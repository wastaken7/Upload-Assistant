# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import json
import math
import platform
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, ClassVar, cast

import aiofiles
import httpx

from src import payload_preview, unit3d_catalogs
from src.api_key_expiry import record_api_key_expiry, warn_api_key_expiry
from src.artwork import is_valid_image_bytes
from src.cogs.redaction import Redaction
from src.console import logger
from src.get_desc import DescriptionBuilder
from src.meta import Meta
from src.rehostimages import ImageHostPolicy
from src.slot_rules.profile import DISC, kind_from_type_label
from src.trackers.common import Common
from src.trackers.naming import add_incomplete_pack_marker

type QueryValue = str | int | float | bool | None
type ParamsList = list[tuple[str, QueryValue]]
type FilePart = tuple[str, bytes, str]
type MultipartFiles = list[tuple[str, FilePart]]

# Upper bound on per-torrent detail requests made by one duplicate search.
MAX_TORRENT_DETAIL_REQUESTS = 10


class UNIT3D:
    auth_type = "unit3d_api"
    api_key_expiry_supported = True
    supported_categories: tuple[str, ...] = ("TV", "MOVIE")
    tracker: str = ""
    banned_groups: tuple[str, ...] = ()
    # Options of ID fields whose getters ignore mapping_only, for the Web UI preview.
    payload_choices: ClassVar[dict[str, tuple[tuple[str, str], ...]]] = {}
    base_url: str = ""
    pending_url: str = ""
    search_url: str = ""
    upload_url: str = ""
    # Search every release of the title for MOVIE/TV. The basic dupe check still
    # gets only the upload's type and resolution; slot rules get the whole title
    # through ``meta["<TRACKER>_title_releases"]``.
    search_whole_title: bool = False
    # UNIT3D stores descriptions in a MySQL TEXT column, which holds 65,535 bytes.
    # None for sites that widened the column.
    max_description_bytes: int | None = 65535

    def __init__(self, config: dict[str, Any], tracker_name: str):
        self.config = config
        self.tracker = tracker_name
        self.common = Common(config)
        self.tracker_config: dict[str, Any] = self.config["TRACKERS"].get(self.tracker, {})

        # Normalize announce_url: must be a non-empty string after stripping
        raw_announce = self.tracker_config.get("announce_url")
        self.announce_url = raw_announce.strip() if isinstance(raw_announce, str) else ""

        # Normalize api_key: must be a non-empty string after stripping
        raw_api_key = self.tracker_config.get("api_key")
        self.api_key = raw_api_key.strip() if isinstance(raw_api_key, str) else ""

    async def get_additional_checks(self, meta: Meta) -> bool:
        _meta = meta
        return True

    def observe_api_key_expiry(self, meta: Meta, response: httpx.Response, payload: object) -> None:
        status = record_api_key_expiry(self.tracker, self.api_key, self.base_url, response, meta.base_dir, payload=payload)
        if status is not None and self.tracker in (meta.trackers or []):
            warn_api_key_expiry(self.tracker, self.api_key, self.base_url, meta.base_dir, status=status)

    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        _ = meta
        urls: list[tuple[str, ParamsList, bool]] = [(self.search_url, request_params, False)]
        if getattr(self, "pending_url", None):
            urls.append((self.pending_url, request_params, True))
        return urls

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        dupes: list[dict[str, Any]] = []
        params_list: ParamsList | None = None
        category = meta.category
        # Slot rules must only see a title list produced by this search.
        meta.pop(f"{self.tracker}_title_releases", None)

        # Ensure tracker_status keys exist before any potential writes
        meta.setdefault("tracker_status", {})
        meta.tracker_status.setdefault(self.tracker, {})
        headers = {
            "authorization": f"Bearer {self.api_key}",
            "accept": "application/json",
        }

        local_resolution_ids: set[str] | None = None
        local_type_id: str | None = None
        if category in ("MOVIE", "TV"):
            params_dict: dict[str, str] = {
                "name": "",
                "perPage": "100",
            }
            if meta.tmdb is not None:
                params_dict["tmdbId"] = str(meta.tmdb)
            else:
                # TMDB identifies the work across tracker subcategories (for
                # example, TV and Anime). Keep the category only as a fallback
                # for manually constructed metadata without a TMDB ID.
                params_dict["categories[]"] = (await self.get_category_id(meta))["category_id"]

            if self.tracker not in ["OLDTOONSWORLD"]:
                resolutions = await self.get_resolution_id(meta)
                resolution_id = resolutions["resolution_id"]
                if self.search_whole_title:
                    local_resolution_ids = {"3", "4"} if resolution_id in ["3", "4"] else {resolution_id}
                elif resolution_id in ["3", "4"]:
                    # Convert params to list of tuples to support duplicate keys
                    params_list = list(params_dict.items())
                    params_list.append(("resolutions[]", "3"))
                    params_list.append(("resolutions[]", "4"))
                else:
                    params_dict["resolutions[]"] = resolution_id

            if self.tracker not in ["SEEDPOOL", "SKIPTHECOMMERCIALS"]:
                type_id = (await self.get_type_id(meta))["type_id"]
                if self.search_whole_title:
                    local_type_id = type_id
                elif params_list is not None:
                    params_list.append(("types[]", type_id))
                else:
                    params_dict["types[]"] = type_id

            if meta.category == "TV":
                season_value = f" {meta.season}"
                if params_list is not None:
                    # Update the 'name' parameter in the list
                    params_list = [(k, (v + season_value if k == "name" and isinstance(v, str) else v)) for k, v in params_list]
                else:
                    params_dict["name"] = params_dict["name"] + season_value

        else:
            params_dict = {
                "name": meta.title or meta.name,
                "categories[]": (await self.get_category_id(meta))["category_id"],
                "perPage": "100",
            }

        request_params: ParamsList
        request_params = params_list if params_list is not None else list(params_dict.items())

        wants_details = self._wants_torrent_details(meta)
        missing_key = "bd_info" if meta.is_disc else "media_info"
        urls_to_check = await self.get_search_urls(meta, request_params)

        missing_details: list[dict[str, Any]] = []
        disc_type_ids: list[set[str]] = []
        title_releases: list[dict[str, Any]] = []
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            for url, params, check_pending in urls_to_check:
                logger.debug(f"{self.tracker}: Searching URL: {url} with params: {params} (pending={check_pending})")
                response = await client.get(url=url, headers=headers, params=params)
                response.raise_for_status()

                if response.status_code == 200:
                    data = response.json()
                    self.observe_api_key_expiry(meta, response, data)
                    # Read the actual query to honor subclass overrides that remove or change filters.
                    detail_resolutions = {str(value) for key, value in params if key == "resolutions[]"}
                    detail_types = {str(value) for key, value in params if key == "types[]"}
                    detail_type = detail_types.pop() if len(detail_types) == 1 else None
                    for each in data.get("data", []):
                        if check_pending:
                            entry_tmdb = str(each.get("tmdb_id") or "")
                            meta_tmdb = str(meta.tmdb) if meta.tmdb is not None else ""
                            if entry_tmdb != meta_tmdb:
                                continue
                        torrent_id = each.get("id", None)
                        attributes = each if check_pending else each.get("attributes", {})
                        name = attributes.get("name", "")
                        size = attributes.get("size", 0)
                        result: dict[str, Any]
                        if not meta.is_disc:
                            result = {
                                "name": name,
                                "size": size,
                                "files": [file["name"] for file in attributes.get("files", []) if isinstance(file, dict) and "name" in file],
                                "file_count": (len(attributes.get("files", [])) if isinstance(attributes.get("files"), list) else 0),
                                "trumpable": attributes.get("trumpable", False),
                                "link": f"{self.base_url}/torrents/pending" if check_pending else attributes.get("details_link", None),
                                "download": attributes.get("download_link", None),
                                "id": torrent_id,
                                "type": attributes.get("type", None),
                                "res": attributes.get("resolution", None),
                                "internal": attributes.get("internal", False),
                                # Used by slot rules (audio languages, HDR format, bitrate).
                                "media_info": attributes.get("media_info", None),
                            }
                        else:
                            result = {
                                "name": name,
                                "size": size,
                                "files": [],
                                "file_count": (len(attributes.get("files", [])) if isinstance(attributes.get("files"), list) else 0),
                                "trumpable": attributes.get("trumpable", False),
                                "link": f"{self.base_url}/torrents/pending" if check_pending else attributes.get("details_link", None),
                                "download": attributes.get("download_link", None),
                                "id": torrent_id,
                                "type": attributes.get("type", None),
                                "res": attributes.get("resolution", None),
                                "internal": attributes.get("internal", False),
                                "bd_info": attributes.get("bd_info", ""),
                                "description": attributes.get("description", ""),
                            }
                        title_releases.append(result)
                        if self._matches_local_filter(attributes, local_resolution_ids, local_type_id):
                            dupes.append(result)
                        if not wants_details or check_pending or not torrent_id or attributes.get(missing_key):
                            continue
                        if not self._matches_local_filter(attributes, detail_resolutions or None, detail_type):
                            continue
                        type_label = attributes.get("type")
                        if type_label:
                            entry_is_disc = kind_from_type_label(type_label) == DISC
                        else:
                            if not disc_type_ids:
                                disc_type_ids.append(await self._disc_type_ids(meta))
                            entry_type_id = attributes.get("type_id")
                            entry_is_disc = entry_type_id is not None and str(entry_type_id) in disc_type_ids[0]
                        if entry_is_disc == bool(meta.is_disc):
                            missing_details.append(result)
                else:
                    logger.info(f"{self.tracker}: [bold red]Failed to search torrents. HTTP Status: {response.status_code}")

            if missing_details:
                # Some trackers ignore the resolution filter; spend the capped requests on the upload's resolution first.
                missing_details.sort(key=lambda entry: entry.get("res") != meta.resolution)
                await self._fill_torrent_details(client, headers, missing_details)

        if self.search_whole_title and category in ("MOVIE", "TV"):
            meta[f"{self.tracker}_title_releases"] = title_releases
        return dupes

    async def _disc_type_ids(self, meta: Meta) -> set[str]:
        """The tracker's Full Disc type ids; empty when its type mapping can't say."""
        ids: set[str] = set()
        try:
            mapping = await self.get_type_id(meta, mapping_only=True)
            disc_id = mapping.get("DISC") if isinstance(mapping, dict) else None
            if disc_id:
                ids.add(str(disc_id))
        except Exception:
            logger.debug(f"{self.tracker}: type mapping unavailable for disc detection")
        if meta.is_disc:
            # Some trackers only map the upload's own type; for a disc upload that is the disc type.
            try:
                upload_type = (await self.get_type_id(meta)).get("type_id")
                if upload_type and upload_type != "0":
                    ids.add(str(upload_type))
            except Exception:
                logger.debug(f"{self.tracker}: could not resolve the upload's type id for disc detection")
        return ids

    @staticmethod
    def _matches_local_filter(attributes: dict[str, Any], resolution_ids: set[str] | None, type_id: str | None) -> bool:
        """Apply the type/resolution filter the API would have applied; unknown ids are kept."""
        entry_resolution = attributes.get("resolution_id")
        if resolution_ids is not None and entry_resolution is not None and str(entry_resolution) not in resolution_ids:
            return False
        entry_type = attributes.get("type_id")
        return type_id is None or entry_type is None or str(entry_type) == type_id

    def _wants_torrent_details(self, meta: Meta) -> bool:
        """Discs need BDInfo for the comparator; other releases need MediaInfo only for slot rules."""
        if meta.category not in ("MOVIE", "TV"):
            return False
        if meta.is_disc:
            return True
        from src.slot_rules.registry import has_slot_rules, slot_rules_apply

        return has_slot_rules(self.tracker) and slot_rules_apply(meta, self.config)

    # Pacing of per-torrent detail requests (seconds unless noted).
    DETAIL_REQUEST_SPACING = 0.5  # when the tracker sends no rate-limit headers, or few requests remain
    DETAIL_RATE_LIMIT_HEADROOM = 5  # X-RateLimit-Remaining at or above this skips the spacing
    DETAIL_MAX_BACKOFF = 10.0  # longest Retry-After / X-RateLimit-Reset wait honoured inline
    DETAIL_FALLBACK_BACKOFF = 2.0  # when rate limited without a usable wait header

    @staticmethod
    def _header_seconds(value: str | None) -> float | None:
        """Seconds from now encoded by a Retry-After or X-RateLimit-Reset value (delta, epoch or HTTP date)."""
        if not value or not value.strip():
            return None
        try:
            number = float(value.strip())
        except ValueError:
            try:
                when = parsedate_to_datetime(value.strip())
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                return max(0.0, when.timestamp() - time.time())
            except TypeError, ValueError, IndexError, OSError, OverflowError:
                return None
        if not math.isfinite(number) or number < 0:
            return None
        if number > 1_000_000_000_000:  # Some trackers send X-RateLimit-Reset in milliseconds
            number /= 1000.0
        if number > 1_000_000_000:  # Laravel sends X-RateLimit-Reset as a Unix timestamp
            return max(0.0, number - time.time())
        return number

    @classmethod
    def _requested_wait(cls, response: Any) -> float | None:
        """Uncapped wait the tracker asked for via Retry-After, then X-RateLimit-Reset."""
        response_headers = getattr(response, "headers", None) or {}
        for name in ("Retry-After", "X-RateLimit-Reset"):
            seconds = cls._header_seconds(response_headers.get(name))
            if seconds is not None:
                return seconds
        return None

    @staticmethod
    def _rate_limit_remaining(response: Any) -> int | None:
        """Remaining requests advertised by X-RateLimit-Remaining, or None when absent or unreadable."""
        response_headers = getattr(response, "headers", None) or {}
        raw = response_headers.get("X-RateLimit-Remaining")
        if raw is None:
            return None
        try:
            return int(str(raw).strip())
        except ValueError:
            return None

    @classmethod
    def _detail_request_delay(cls, response: Any) -> float:
        """Spacing before the next detail request, adapted to the tracker's rate-limit headers."""
        response_headers = getattr(response, "headers", None) or {}
        backoff = cls._requested_wait(response)
        if getattr(response, "status_code", None) == 429 or response_headers.get("Retry-After") is not None:
            if backoff is None or backoff <= 0:
                return cls.DETAIL_FALLBACK_BACKOFF
            return min(backoff, cls.DETAIL_MAX_BACKOFF)
        remaining = cls._rate_limit_remaining(response)
        if remaining is None:
            return cls.DETAIL_REQUEST_SPACING  # header absent or unreadable: keep the conservative spacing
        if remaining >= cls.DETAIL_RATE_LIMIT_HEADROOM:
            return 0.0
        if remaining <= 0:
            if backoff is None:
                return cls.DETAIL_FALLBACK_BACKOFF
            return max(cls.DETAIL_REQUEST_SPACING, min(backoff, cls.DETAIL_MAX_BACKOFF))
        return cls.DETAIL_REQUEST_SPACING

    async def _retry_rate_limited_detail(self, client: httpx.AsyncClient, url: str, headers: dict[str, str], error: Exception) -> tuple[Any, Any] | Exception | None:
        """Retry a 429'd detail request once when the tracker asks for a short wait.

        Returns (response, data) on success, the retry's own error when the retry fails, or None when no retry was made.
        """
        if not isinstance(error, httpx.HTTPStatusError) or error.response.status_code != 429:
            return None
        wait = self._requested_wait(error.response)
        wait = self.DETAIL_FALLBACK_BACKOFF if wait is None or wait <= 0 else wait
        if wait > self.DETAIL_MAX_BACKOFF:
            return None
        logger.debug(f"{self.tracker}: rate limited, retrying torrent detail in {wait:.1f}s")
        await asyncio.sleep(wait)
        try:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response, response.json()
        except (httpx.HTTPError, ValueError) as e:
            logger.debug(f"{self.tracker}: retry of {url} failed: {e}")
            return e

    async def _fill_torrent_details(self, client: httpx.AsyncClient, headers: dict[str, str], entries: list[dict[str, Any]]) -> None:
        """Fetch MediaInfo/BDInfo per torrent when the search results leave them out."""
        detail_base = self.search_url.rsplit("/filter", 1)[0]
        if not self.search_url.endswith("/filter") or not detail_base:
            return
        if len(entries) > MAX_TORRENT_DETAIL_REQUESTS:
            logger.debug(f"{self.tracker}: fetching details for the first {MAX_TORRENT_DETAIL_REQUESTS} of {len(entries)} results")
        detail_entries = entries[:MAX_TORRENT_DETAIL_REQUESTS]
        delay = self.DETAIL_REQUEST_SPACING
        for index, entry in enumerate(detail_entries):
            if index and delay > 0:
                # Sequential; spacing adapts to X-RateLimit-Remaining / Retry-After when the tracker sends them.
                await asyncio.sleep(delay)
            try:
                response = await client.get(f"{detail_base}/{entry['id']}", headers=headers)
                response.raise_for_status()
                data = response.json()
            except (httpx.HTTPError, ValueError) as e:
                retried = await self._retry_rate_limited_detail(client, f"{detail_base}/{entry['id']}", headers, e)
                if not isinstance(retried, tuple):
                    # A failed retry carries the freshest rate-limit headers; base the stop/backoff decision on it.
                    error = e if retried is None else retried
                    logger.debug(f"{self.tracker}: could not fetch details for torrent {entry['id']}: {error}")
                    failed = error.response if isinstance(error, httpx.HTTPStatusError) else None
                    if failed is not None:
                        failed_headers = getattr(failed, "headers", None) or {}
                        requested_wait = self._requested_wait(failed) or 0.0
                        remaining = self._rate_limit_remaining(failed)
                        if failed.status_code == 429:
                            if requested_wait > self.DETAIL_MAX_BACKOFF:
                                logger.debug(f"{self.tracker}: rate limited for longer than {self.DETAIL_MAX_BACKOFF:.0f}s, skipping remaining detail requests")
                                break
                            if retried is not None:
                                logger.debug(f"{self.tracker}: still rate limited after retry, skipping remaining detail requests")
                                break
                        elif failed_headers.get("Retry-After") is not None and requested_wait > self.DETAIL_MAX_BACKOFF:
                            logger.debug(
                                f"{self.tracker}: HTTP {failed.status_code} asked to retry after longer than {self.DETAIL_MAX_BACKOFF:.0f}s, skipping remaining detail requests"
                            )
                            break
                        elif remaining is not None and remaining <= 0 and requested_wait > self.DETAIL_MAX_BACKOFF:
                            logger.debug(f"{self.tracker}: rate limit exhausted for longer than {self.DETAIL_MAX_BACKOFF:.0f}s, skipping remaining detail requests")
                            break
                    delay = self.DETAIL_REQUEST_SPACING if failed is None else self._detail_request_delay(failed)
                    continue
                response, data = retried
            if isinstance(data, dict):
                payload = cast(dict[str, Any], data)
                nested = cast(dict[str, Any], payload.get("data") or {})
                attributes = cast(dict[str, Any], payload.get("attributes") or nested.get("attributes") or {})
                for key in ("media_info", "bd_info", "description"):
                    if key in entry and key in attributes:
                        entry[key] = attributes.get(key)
            if index + 1 < len(detail_entries):
                remaining = self._rate_limit_remaining(response)
                if remaining is not None and remaining <= 0 and (self._requested_wait(response) or 0.0) > self.DETAIL_MAX_BACKOFF:
                    logger.debug(f"{self.tracker}: rate limit exhausted for longer than {self.DETAIL_MAX_BACKOFF:.0f}s, skipping remaining detail requests")
                    break
            delay = self._detail_request_delay(response)

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}

        return {"name": add_incomplete_pack_marker(meta.name, meta, self.tracker)}

    async def get_description(self, meta: Meta) -> Any:
        # Pack screenshots are hosted while the description is built: follow the tracker's host policy.
        policy = getattr(self, "image_host_policy", None)
        return {
            "description": await DescriptionBuilder(self.tracker, self.config).general_description_generator(
                meta,
                mediainfo=False,
                nfo=False,
                approved_image_hosts=policy.approved_image_hosts if isinstance(policy, ImageHostPolicy) else None,
                image_host_mapping=policy.url_host_mapping if isinstance(policy, ImageHostPolicy) else None,
            )
        }

    def fit_description(self, meta: Meta, description: str) -> str:
        """Drop the MediaInfo of later discs, last disc first, until the description fits the column."""
        limit = self.max_description_bytes
        if not limit or len(description.encode("utf-8")) <= limit:
            return description

        builder = DescriptionBuilder(self.tracker, self.config)

        def formatted_blocks(disc: dict[str, Any]) -> list[str]:
            # Whole spoiler blocks keep the BBCode balanced; match them as the tracker formatting left them.
            return [builder.tracker_specific_formats(self.tracker, block) for block in DescriptionBuilder.disc_mediainfo_blocks(disc)]

        # Later discs follow the first disc's MediaInfo, so identical MediaInfo never matches the first disc.
        later_start = 0
        for block in formatted_blocks(meta.discs[0]) if meta.discs else []:
            index = description.find(block)
            if index != -1:
                later_start = max(later_start, index + len(block))

        dropped = 0
        for disc in reversed(meta.discs[1:]):
            found = False
            for block in formatted_blocks(disc):
                index = description.rfind(block, later_start)
                if index == -1:
                    continue
                # A BDMV spoiler title is the disc's only label above its screenshots, so keep the name.
                replacement = str(disc.get("name", "BDINFO")) if disc["type"] == "BDMV" else ""
                head = description[:index].rstrip(" ")
                tail = description[index + len(block) :].lstrip(" ")
                if not replacement:
                    # Collapse only the blank lines around the cut; the rest of the description keeps its formatting.
                    newlines = len(head) - len(head.rstrip("\n")) + len(tail) - len(tail.lstrip("\n"))
                    head, tail = head.rstrip("\n") + "\n" * min(newlines, 2), tail.lstrip("\n")
                description = head + replacement + tail
                found = True
            if found:
                dropped += 1
                if len(description.encode("utf-8")) <= limit:
                    break

        size = len(description.encode("utf-8"))
        if dropped:
            logger.info(f"{self.tracker}: [yellow]Description exceeded {limit} bytes; removed the MediaInfo of {dropped} later disc(s).[/yellow]")
        if size > limit:
            logger.warning(f"{self.tracker}: [yellow]Description is {size} bytes, above the {limit}-byte limit; the upload may be rejected.[/yellow]")
        return description

    async def get_mediainfo(self, meta: Meta) -> dict[str, str]:
        if meta.bdinfo or (meta.category in ["GAME", "BOOK"] and not meta.audiobook):
            mediainfo = ""
        else:
            async with aiofiles.open(f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/MEDIAINFO_CLEANPATH.txt", encoding="utf-8") as f:
                mediainfo = await f.read()
        return {"mediainfo": mediainfo}

    async def get_bdinfo(self, meta: Meta) -> dict[str, str]:
        if meta.bdinfo:
            async with aiofiles.open(f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/BD_SUMMARY_00.txt", encoding="utf-8") as f:
                bdinfo = await f.read()
        else:
            bdinfo = ""
        return {"bdinfo": bdinfo}

    async def get_category_id(self, meta: Meta, category: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        category_id = {
            "MOVIE": "1",
            "TV": "2",
        }
        if mapping_only:
            return category_id
        if reverse:
            return {v: k for k, v in category_id.items()}
        if category:
            return {"category_id": category_id.get(category, "0")}
        meta_category = meta.category
        resolved_id = category_id.get(meta_category, "0")
        return {"category_id": resolved_id}

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        type_id = {
            "DISC": "1",
            "REMUX": "2",
            "WEBDL": "4",
            "WEBRIP": "5",
            "HDTV": "6",
            "ENCODE": "3",
            "DVDRIP": "3",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}
        if type:
            return {"type_id": type_id.get(type, "0")}
        meta_type = meta.type
        resolved_id = type_id.get(meta_type or "", "0")
        return {"type_id": resolved_id}

    async def get_resolution_id(self, meta: Meta, resolution: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        resolution_id = {
            "8640p": "10",
            "4320p": "1",
            "2160p": "2",
            "1440p": "3",
            "1080p": "3",
            "1080i": "4",
            "720p": "5",
            "576p": "6",
            "576i": "7",
            "480p": "8",
            "480i": "9",
        }
        if mapping_only:
            return resolution_id
        if reverse:
            return {v: k for k, v in resolution_id.items()}
        if resolution:
            return {"resolution_id": resolution_id.get(resolution, "10")}
        meta_resolution = meta.resolution
        resolved_id = resolution_id.get(meta_resolution, "10")
        return {"resolution_id": resolved_id}

    async def get_anonymous(self, meta: Meta) -> dict[str, str]:
        anonymous = "0" if meta.anon == 0 and not self.tracker_config.get("anon", False) else "1"
        return {"anonymous": anonymous}

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        # Used to add additional data if needed
        """
        data = {
            'mod_queue_opt_in': await self.get_flag(meta, 'modq'),
            'draft': await self.get_flag(meta, 'draft'),
        }
        """
        _meta = meta
        data: dict[str, str] = {}

        return data

    async def get_flag(self, meta: Meta, flag_name: str) -> str:
        config_flag = self.tracker_config.get(flag_name)
        if meta.get(flag_name, False):
            return "1"
        if config_flag is not None:
            return "1" if config_flag else "0"
        return "0"

    async def get_distributor_id(self, meta: Meta) -> dict[str, str]:
        distributor_id = await self.common.unit3d_distributor_ids(meta.distributor, tracker=self.tracker)
        if distributor_id:
            return {"distributor_id": distributor_id}

        return {}

    async def get_region_id(self, meta: Meta) -> dict[str, str]:
        region = meta.region_overrides.get(self.tracker, meta.region)
        region_id = await self.common.unit3d_region_ids(region, tracker=self.tracker)
        if region_id:
            return {"region_id": region_id}

        return {}

    async def get_region_name(self, region_id: int | str | None) -> str:
        return await self.common.unit3d_region_ids(reverse=True, region_id=region_id, tracker=self.tracker)

    async def get_tmdb(self, meta: Meta) -> dict[str, str]:
        return {"tmdb": str(meta.tmdb) if meta.tmdb is not None else "0"}

    async def get_imdb(self, meta: Meta) -> dict[str, str]:
        imdb = meta.imdb_id if meta.category in ("TV", "MOVIE") else 0
        return {"imdb": str(imdb or 0)}

    async def get_tvdb(self, meta: Meta) -> dict[str, str]:
        tvdb = meta.tvdb_id if meta.category == "TV" else 0
        return {"tvdb": f"{tvdb}"}

    async def get_mal(self, meta: Meta) -> dict[str, str]:
        return {"mal": f"{meta.mal_id}"}

    async def get_igdb(self, meta: Meta) -> dict[str, str]:
        igdb = meta.igdb_id if meta.category == "GAME" else 0
        return {"igdb": f"{igdb}"}

    async def get_stream(self, meta: Meta) -> dict[str, str]:
        return {"stream": f"{meta.stream}"}

    async def get_sd(self, meta: Meta) -> dict[str, str]:
        return {"sd": f"{meta.sd}"}

    def get_keyword_terms(self, meta: Meta) -> list[str]:
        """Return non-empty, case-insensitively unique keyword terms.

        Music releases have no TMDB keywords, so their album genres are sent first.
        """
        source = [*meta.genres, *meta.keywords] if meta.category == "MUSIC" else meta.keywords
        terms: list[str] = []
        seen: set[str] = set()
        for kw in source:
            kw_str = str(kw).strip()
            if kw_str and kw_str.casefold() not in seen:
                seen.add(kw_str.casefold())
                terms.append(kw_str)
        return terms

    async def get_keywords(self, meta: Meta, max_terms: int | None = None) -> dict[str, str]:
        """
        Enforces a 255-character limit on the keywords payload without cutting off individual words.
        This complies with the UNIT3D database schema (VARCHAR(255)) and API validation rules
        ('keywords' => 'nullable|string|max:255'). Trackers with a term cap pass max_terms.
        """
        keywords_list: list[str] = []
        current_len = 0
        for kw_str in self.get_keyword_terms(meta)[:max_terms]:
            needed = len(kw_str) + (2 if keywords_list else 0)
            if current_len + needed > 255:
                if not keywords_list and len(kw_str) > 255:
                    keywords_list.append(kw_str[:255])
                break
            keywords_list.append(kw_str)
            current_len += needed

        return {"keywords": ", ".join(keywords_list)}

    async def get_personal_release(self, meta: Meta) -> dict[str, str]:
        personal_release = "1" if meta.personalrelease else "0"
        return {"personal_release": personal_release}

    async def get_internal(self, meta: Meta) -> Any:
        internal = "0"
        if self.tracker_config.get("internal", False) is True and meta.tag and (meta.tag[1:] in self.tracker_config.get("internal_groups", [])):
            internal = "1"

        return {"internal": internal}

    async def get_season_number(self, meta: Meta) -> dict[str, str]:
        data = {}
        if meta.category == "TV":
            data = {"season_number": f"{(meta.season_int if meta.season_int is not None else '0')}"}

        return data

    async def get_episode_number(self, meta: Meta) -> dict[str, str]:
        data = {}
        if meta.category == "TV":
            data = {"episode_number": f"{(meta.episode_int if meta.episode_int is not None else '0')}"}

        return data

    async def get_featured(self, meta: Meta) -> dict[str, str]:
        featured = await self.get_flag(meta, "featured")
        return {"featured": featured}

    async def get_free(self, meta: Meta) -> dict[str, str]:
        free = "0"
        if meta.freeleech != 0:
            free = f"{(meta.freeleech if meta.freeleech is not None else '0')}"

        return {"free": free}

    async def get_doubleup(self, meta: Meta) -> dict[str, str]:
        doubleup = await self.get_flag(meta, "doubleup")
        if doubleup == "0":
            doubleup = await self.get_flag(meta, "double_upload")
        if doubleup == "0":
            doubleup = await self.get_flag(meta, "double_up")
        return {"doubleup": doubleup}

    async def get_sticky(self, meta: Meta) -> dict[str, str]:
        sticky = await self.get_flag(meta, "sticky")
        return {"sticky": sticky}

    async def get_data(self, meta: Meta, preview: bool = False) -> dict[str, str]:
        """Build the upload form; a ``preview`` leaves out the description, MediaInfo and BDInfo."""
        return await self._build_data(meta, preview)

    async def _build_data(
        self,
        meta: Meta,
        preview: bool,
        *,
        description_builder: Callable[[Meta], Awaitable[dict[str, str]]] | None = None,
    ) -> dict[str, str]:
        describe = description_builder or self.get_description
        results = await asyncio.gather(
            self.get_name(meta),
            *(() if preview else (describe(meta), self.get_mediainfo(meta), self.get_bdinfo(meta))),
            self.get_category_id(meta),
            self.get_type_id(meta),
            self.get_resolution_id(meta),
            self.get_tmdb(meta),
            self.get_imdb(meta),
            self.get_tvdb(meta),
            self.get_mal(meta),
            self.get_igdb(meta),
            self.get_anonymous(meta),
            self.get_stream(meta),
            self.get_sd(meta),
            self.get_keywords(meta),
            self.get_personal_release(meta),
            self.get_internal(meta),
            self.get_season_number(meta),
            self.get_episode_number(meta),
            self.get_featured(meta),
            self.get_free(meta),
            self.get_doubleup(meta),
            self.get_sticky(meta),
            self.get_additional_data(meta),
            self.get_region_id(meta),
            self.get_distributor_id(meta),
        )

        merged: dict[str, str] = {}
        for r in results:
            merged.update(r)

        if isinstance(merged.get("description"), str):
            merged["description"] = self.fit_description(meta, merged["description"])

        # Handle exclusive flag centrally for all UNIT3D trackers
        # Priority: meta.exclusive > tracker config > default (not set)
        exclusive_flag = None
        if meta.exclusive or self.tracker_config.get("exclusive", False):
            exclusive_flag = "1"
        if exclusive_flag:
            merged["exclusive"] = exclusive_flag

        return merged

    async def get_payload_specs(self, meta: Meta) -> dict[str, payload_preview.Spec]:
        """Labels and edit controls for this tracker's upload form fields."""
        flags = {
            "anonymous": "Anonymous",
            "personal_release": "Personal release",
            "internal": "Internal",
            "stream": "Stream optimized",
            "sd": "SD",
            "featured": "Featured",
            "doubleup": "Double upload",
            "sticky": "Sticky",
            "exclusive": "Exclusive",
            "mod_queue_opt_in": "Moderation queue",
            "draft_queue_opt_in": "Draft",
            "draft": "Draft",
        }
        specs: dict[str, payload_preview.Spec] = {key: payload_preview.flag(label) for key, label in flags.items()}
        specs.update(
            {
                "name": payload_preview.text("Name"),
                "keywords": payload_preview.text("Keywords"),
                "tmdb": payload_preview.number("TMDB ID"),
                "imdb": payload_preview.number("IMDb ID"),
                "tvdb": payload_preview.number("TVDB ID"),
                "mal": payload_preview.number("MAL ID"),
                "igdb": payload_preview.number("IGDB ID"),
                "season_number": payload_preview.number("Season"),
                "episode_number": payload_preview.number("Episode"),
                "free": payload_preview.choice("Freeleech", [(str(percent), f"{percent}%") for percent in (0, 25, 50, 75, 100)]),
                "description": payload_preview.readonly("Description"),
                "mediainfo": payload_preview.readonly("MediaInfo"),
                "bdinfo": payload_preview.readonly("BDInfo"),
            }
        )
        for key, label, getter in (
            ("category_id", "Category", self.get_category_id),
            ("type_id", "Type", self.get_type_id),
            ("resolution_id", "Resolution", self.get_resolution_id),
        ):
            spec = await payload_preview.mapping_choice(label, getter, meta, key)
            if spec is None and key in self.payload_choices:
                spec = payload_preview.choice(label, self.payload_choices[key])
            if spec is not None:
                specs[key] = spec
        specs["region_id"] = payload_preview.choice("Region", unit3d_catalogs.region_choices(self.tracker))
        specs["distributor_id"] = payload_preview.choice("Distributor", unit3d_catalogs.distributor_choices(self.tracker))
        return specs

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The upload form as it is known before screenshots, for the Web UI to show and edit."""
        data = await self.get_data(meta, preview=True)
        deferred = {"description": payload_preview.DESCRIPTION_NOTE}
        if meta.bdinfo:
            deferred["bdinfo"] = "Read from the BDInfo report at upload time"
        elif not (meta.category in ["GAME", "BOOK"] and not meta.audiobook):
            deferred["mediainfo"] = "Read from the MediaInfo report at upload time"
        return payload_preview.describe(self.tracker, data, await self.get_payload_specs(meta), deferred=deferred)

    async def get_image_file(self, image_path: str | Path, max_size: int | None = None) -> FilePart | None:
        """Read an image unchanged and return it with a content type verified from its signature."""
        path = Path(image_path)
        try:
            if not path.is_file() or (max_size is not None and path.stat().st_size > max_size):
                return None

            async with aiofiles.open(path, "rb") as f:
                image_bytes = await f.read()
        except OSError as e:
            logger.info(f"{self.tracker}: [yellow]Failed to read image {path}: {e}[/yellow]")
            return None

        if not is_valid_image_bytes(image_bytes):
            logger.info(f"{self.tracker}: [yellow]Invalid or unsupported image: {path}[/yellow]")
            return None

        image_type: tuple[str, str] | None = None
        if image_bytes.startswith(b"\xff\xd8\xff"):
            image_type = (".jpg", "image/jpeg")
        elif image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            image_type = (".png", "image/png")
        elif image_bytes.startswith((b"GIF87a", b"GIF89a")):
            image_type = (".gif", "image/gif")
        elif image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP":
            image_type = (".webp", "image/webp")

        if image_type is None:
            logger.info(f"{self.tracker}: [yellow]Unsupported image format: {path}[/yellow]")
            return None

        extension, media_type = image_type
        return (f"{path.stem}{extension}", image_bytes, media_type)

    async def get_additional_files(self, meta: Meta) -> dict[str, FilePart]:
        files: dict[str, FilePart] = {}
        base_dir = meta.base_dir
        uuid = meta.uuid
        specified_dir = Path(base_dir) / "tmp" / uuid
        nfo_files = [str(p) for p in specified_dir.glob("*.nfo")]
        if not nfo_files and meta.keep_nfo and (meta.keep_folder or meta.isdir):
            search_dir = Path(str(meta.path)).parent
            nfo_files = [str(p) for p in search_dir.glob("*.nfo")]

        if nfo_files:
            async with aiofiles.open(nfo_files[0], "rb") as f:
                nfo_bytes = await f.read()
            files["nfo"] = ("nfo_file.nfo", nfo_bytes, "text/plain")

        if meta.category not in ("MOVIE", "TV", "GAME"):
            cover_path = meta.artwork_path
            if cover_path:
                cover_file = await self.get_image_file(cover_path)
                if cover_file:
                    files["torrent-cover"] = cover_file

            banner_path = meta.artwork_banner_path
            if banner_path:
                banner_file = await self.get_image_file(banner_path)
                if banner_file:
                    files["torrent-banner"] = banner_file

        return files

    async def get_upload_payload(self, meta: Meta) -> tuple[dict[str, str], MultipartFiles]:
        """Build form fields and file parts, allowing trackers to repeat multipart names."""
        return await self.get_data(meta), list((await self.get_additional_files(meta)).items())

    async def upload(self, meta: Meta) -> bool:
        fields, attachments = await self.get_upload_payload(meta)
        data = payload_preview.apply_payload_edits(meta, self.tracker, fields)
        torrent_file_path = await self.common.get_base_torrent_path(meta, self.tracker, self.tracker_config)
        if torrent_file_path is None:
            raise FileNotFoundError("No selected base torrent is available")
        async with aiofiles.open(torrent_file_path, "rb") as f:
            torrent_bytes = await f.read()
        files = [("torrent", ("torrent.torrent", torrent_bytes, "application/x-bittorrent")), *attachments]
        headers = {
            "User-Agent": f"{meta.ua_name} {meta.current_version} ({platform.system()} {platform.release()})",
            "authorization": f"Bearer {self.api_key}",
            "accept": "application/json",
        }

        if meta.debug is False:
            response_data = {}
            try:
                default_retries = self.config.get("DEFAULT", {}).get("max_retries", 2)
                max_retries = max(1, int(self.tracker_config.get("max_retries", default_retries)))
            except ValueError, TypeError:
                max_retries = 2
            retry_delay = 5
            timeout = 40.0
            download_url: str | None = None
            post_succeeded = False

            for attempt in range(max_retries):
                try:
                    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                        response = await client.post(url=self.upload_url, files=files, data=data, headers=headers)
                        response.raise_for_status()

                        response_data = response.json()
                        self.observe_api_key_expiry(meta, response, response_data)

                        # Verify API success before proceeding
                        if not response_data.get("success"):
                            error_msg = response_data.get("message", "Unknown error")
                            meta.tracker_status[self.tracker]["status_message"] = f"API error: {error_msg}"
                            logger.info(f"{self.tracker}: [yellow]Upload to {self.tracker} failed: {error_msg}[/yellow]")
                            return False

                        meta.tracker_status[self.tracker]["status_message"] = await self.process_response_data(response_data)
                        torrent_id = await self.get_torrent_id(response_data)
                        meta.tracker_status[self.tracker]["torrent_id"] = torrent_id
                        download_url = response_data.get("data")
                        post_succeeded = True
                        break  # POST definitively succeeded

                except httpx.HTTPStatusError as e:
                    if e.response.status_code in [403, 302]:
                        # Don't retry auth/permission errors
                        if e.response.status_code == 403:
                            meta.tracker_status[self.tracker]["status_message"] = (
                                f"data error: Forbidden (403). This may indicate that you do not have upload permission. {e.response.text}"
                            )
                        else:
                            meta.tracker_status[self.tracker]["status_message"] = (
                                f"data error: Redirect (302). This may indicate a problem with authentication. {e.response.text}"
                            )
                        return False  # Auth/permission error
                    if e.response.status_code in [401, 404, 422]:
                        meta.tracker_status[self.tracker]["status_message"] = f"data error: HTTP {e.response.status_code} - {e.response.text}"
                    else:
                        # Retry other HTTP errors
                        if attempt < max_retries - 1:
                            logger.info(
                                f"{self.tracker}: [yellow]HTTP {e.response.status_code} error, retrying in {retry_delay} seconds... (attempt {attempt + 1}/{max_retries})[/yellow]"
                            )
                            await asyncio.sleep(retry_delay)
                            continue
                        # Final attempt failed
                        if e.response.status_code == 520:
                            meta.tracker_status[self.tracker]["status_message"] = "data error: Error (520). This is probably a cloudflare issue on the tracker side."
                        else:
                            meta.tracker_status[self.tracker]["status_message"] = f"data error: HTTP {e.response.status_code} - {e.response.text}"
                        return False  # HTTP error after all retries
                except httpx.TimeoutException:
                    if attempt < max_retries - 1:
                        timeout = timeout * 1.5  # Increase timeout by 50% for next retry
                        logger.info(
                            f"{self.tracker}: [yellow]Request timed out, retrying in {retry_delay} seconds with {timeout}s timeout... (attempt {attempt + 1}/{max_retries})[/yellow]"
                        )
                        await asyncio.sleep(retry_delay)
                        continue
                    meta.tracker_status[self.tracker]["status_message"] = "data error: Request timed out after multiple attempts"
                    return False  # Timeout after all retries
                except httpx.RequestError as e:
                    if attempt < max_retries - 1:
                        logger.info(f"{self.tracker}: [yellow]Request error, retrying in {retry_delay} seconds... (attempt {attempt + 1}/{max_retries})[/yellow]")
                        await asyncio.sleep(retry_delay)
                        continue
                    meta.tracker_status[self.tracker]["status_message"] = f"data error: Unable to upload. Error: {e}.\nResponse: {response_data}"
                    return False  # Request error after all retries
                except json.JSONDecodeError as e:
                    meta.tracker_status[self.tracker]["status_message"] = f"data error: Invalid JSON response from {self.tracker}. Error: {e}"
                    return False  # JSON parsing error

            if post_succeeded:
                # Download is outside the retry loop — a POST timeout/error cannot cause re-submission
                await self.common.download_tracker_torrent(meta, self.tracker, headers=headers, downurl=download_url or "")
                return True
        else:
            logger.info(f"{self.tracker}: Request Data:")
            logger.info(Redaction.redact_private_info(data), extra={"markup": False})
            meta.tracker_status[self.tracker]["status_message"] = f"Debug mode enabled, not uploading: {self.tracker}."
            await self.common.create_torrent_for_upload(
                meta,
                f"{self.tracker}" + "_DEBUG",
                f"{self.tracker}" + "_DEBUG",
                announce_url="https://fake.tracker",
            )
            return True  # Debug mode - simulated success

        return False

    async def get_torrent_id(self, response_data: dict[str, Any]) -> str:
        """Matches /12345.abcde and returns 12345"""
        torrent_id = ""
        try:
            match = re.search(r"/(\d+)\.", response_data["data"])
            if match:
                torrent_id = match.group(1)
        except IndexError, KeyError:
            logger.info(f"{self.tracker}: Could not parse torrent_id from response data.")
        return torrent_id

    async def process_response_data(self, response_data: dict[str, Any]) -> str:
        """Returns the success message from the response data as a string."""
        if response_data.get("success") is True:
            return str(response_data.get("message", "Upload successful"))

        # For non-success responses, format as string
        error_msg = response_data.get("message", "")
        if error_msg:
            return f"API response: {error_msg}"
        return f"API response: {response_data}"
