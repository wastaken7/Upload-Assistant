# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import json
import platform
import re
from pathlib import Path
from typing import Any, cast

import aiofiles
import httpx
from rich.markup import escape

from src import payload_preview
from src.cogs.redaction import Redaction
from src.console import logger
from src.get_desc import DescriptionBuilder
from src.languages import languages_manager
from src.manual_input import Question, ask, choices_from
from src.mediainfo import strip_report_by_line
from src.meta import Meta
from src.torrent_policy import ANTHELION_POLICY
from src.trackers.common import Common

Config = dict[str, Any]


class Anthelion:
    """
    Anthelion (ANT) is a Private Torrent Tracker for MOVIES

    API spec: https://anthelion.me/wiki.php?action=article&name=api
    Synced with wiki version r22, last edited 2026-10-25.
    """

    auth_type = "other_api"
    tracker = "ANTHELION"
    display_name = "Anthelion"
    source_flag = "ANT"
    allowed_bloated_audio_languages = ("en",)
    reject_english_original_bloat = True
    banned_groups = (
        "3LTON",
        "4yEo",
        "ADE",
        "AFG",
        "AniHLS",
        "AnimeRG",
        "AniURL",
        "AROMA",
        "aXXo",
        "Brrip",
        "CHD",
        "CM8",
        "CrEwSaDe",
        "d3g",
        "DDR",
        "DeadFish",
        "DNL",
        "ELiTE",
        "eSc",
        "EVO",
        "FaNGDiNG0",
        "FGT",
        "FRDS",
        "FUM",
        "HAiKU",
        "HD2DVD",
        "HDS",
        "HDTime",
        "Hi10",
        "ION10",
        "iPlanet",
        "JIVE",
        "KiNGDOM",
        "Leffe",
        "LiGaS",
        "LOAD",
        "MeGusta",
        "mHD",
        "MkvCage",
        "mSD",
        "NhaNc3",
        "nHD",
        "NOIVTC",
        "nSD",
        "Oj",
        "Ozlem",
        "PiRaTeS",
        "PRoDJi",
        "RAPiDCOWS",
        "RARBG",
        "RDN",
        "REsuRRecTioN",
        "RetroPeeps",
        "RMTeam",
        "SANTi",
        "SicFoI",
        "SM737",
        "SPASM",
        "SPDVD",
        "STUTTERSHIT",
        "TBS",
        "Telly",
        "TM",
        "UPiNSMOKE",
        "URANiME",
        "WAF",
        "xRed",
        "XS",
        "YIFY",
        "YTS",
        "Zeus",
        "ZKBL",
        "ZmN",
        "ZMNT",
    )
    base_url = "https://anthelion.me"
    api_url = f"{base_url}/api.php"
    supported_categories = ("MOVIE",)
    torrent_policy = ANTHELION_POLICY
    tracker_urls = ("tracker.anthelion.me",)

    def __init__(self, config: Config):
        self.config = config
        self.common = Common(config)
        self.tracker_config = self.config["TRACKERS"].get(self.tracker, {})
        self.api_key: str = str(self.tracker_config.get("api_key", "")).strip()

    async def get_flags(self, meta: Meta) -> list[str]:
        flags: list[str] = []
        edition = meta.edition.replace("'", "")
        flags.extend([each for each in ["Directors", "Extended", "Uncut", "Unrated", "IMAX"] if each in edition])
        if "remaster" in edition.lower():
            flags.append("Remastered")
        # EnglishDub replaced DualAudio on the site. Dual-Audio is also emitted for an English
        # original with a foreign dub, so require a non-English original and English audio.
        original_language = (meta.original_language or "").lower()
        if (
            "Dual-Audio" in meta.audio
            and original_language
            and not original_language.startswith("en")
            and await languages_manager.has_english_language(meta.audio_languages or [])
        ):
            flags.append("EnglishDub")
        if "Atmos" in meta.audio:
            flags.append("Atmos")
        if meta.has_commentary or meta.manual_commentary:
            flags.append("Commentary")
        if meta.three_d == "3D":
            flags.append("3D")
        if "HDR" in meta.hdr:
            flags.append("HDR10")
        if "DV" in meta.hdr:
            flags.append("DV")
        if "Criterion" in (meta.distributor or meta.edition):
            flags.append("Criterion")
        if meta.type and "REMUX" in meta.type:
            flags.append("Remux")
        return flags

    async def get_release_group(self, meta: Meta) -> str:
        group = str(meta.tag or "")[1:]  # Remove leading hyphen
        if not group or group != group.lower():
            return group
        # A lowercase file name lost the group's casing; another name of the release may still have it
        names = [meta.scene_name, meta.uuid, Path(str(meta.path or "")).name, *(Path(name).name for name in meta.filelist or [])]
        # Only the end of a name holds the group, so a title word such as "Lantern-Sparks" is never used
        pattern = re.compile(rf"-({re.escape(group)})(?:\.(?:mkv|mp4|m2ts|ts|avi|m4v))?$", re.IGNORECASE)
        for name in names:
            match = pattern.search(str(name or ""))
            if match and match.group(1) != group:
                return match.group(1)
        # Most groups are named in capitals
        return group.upper()

    def is_banned_group(self, group: str) -> bool:
        """Banned groups match whatever the casing, since a group's casing may have been restored."""
        return group.casefold() in {banned.casefold() for banned in self.banned_groups}

    @staticmethod
    def get_disc_country(meta: Meta) -> str:
        """The Blu-ray full disk's country as a release-name code, or "" when it names none."""
        if meta.is_disc != "BDMV":
            return ""
        region = str(meta.region or "").strip().upper()
        if region in ("ENG", "SCO", "WAL", "NIR"):
            return "GBR"
        # EUR and CEE are regions, not countries, so the site can't read them as one
        if region in ("EUR", "CEE"):
            return ""
        return region

    async def get_tags(self, meta: Meta) -> list[str] | str:
        meta.ant_user_tags = False
        no_tags = False
        tags: list[str] = []
        allowed_tags = {
            "action",
            "adventure",
            "animation",
            "comedy",
            "crime",
            "documentary",
            "drama",
            "family",
            "fantasy",
            "history",
            "horror",
            "music",
            "mystery",
            "romance",
            "sci.fi",
            "thriller",
            "war",
            "western",
        }

        def normalize_genres(genres: str | list[str]) -> list[str]:
            values = [genres] if isinstance(genres, str) else genres
            normalized: list[str] = []
            for genre in values:
                tag = genre.replace(" ", ".").lower()
                if tag == "science.fiction":
                    tag = "sci.fi"
                if tag in allowed_tags:
                    normalized.append(tag)
            return normalized

        if meta.genres:
            genres = meta.genres
            tags.extend(normalize_genres(genres))
        else:
            no_tags = True
        if no_tags and meta.imdb_info:
            imdb_genres = meta.imdb_info.get("genres", [])
            tags.extend(normalize_genres(imdb_genres))

            if tags:
                logger.info(f"{self.tracker}: [green]Using IMDb genres for tagging: {', '.join(tags)}")

        if not tags:
            logger.info(f"{self.tracker}: [yellow]No genres found for tagging. Tag required.")
            logger.info(
                f"{self.tracker}: [yellow]api will accept this upload, but no tag will be added.\nYou must manually add at least one tag from the approved list when uploaded."
            )
            user_tag = await ask(
                meta,
                Question(
                    key="anthelion.tag",
                    kind="text",
                    prompt=f"{self.tracker}: Please enter at least one tag (genre) to use for the upload, or leave empty to upload without a tag",
                    title="Tag",
                    hint="No genres were found. Enter at least one tag (genre) from the approved list. Leaving it blank uploads without a tag.",
                    placeholder="e.g. drama",
                    summary={"Tracker": self.tracker, "Release": meta.name or meta.title, "Tag": ""},
                    focus="Tag",
                    tracker=self.tracker,
                    empty_ok=True,
                ),
            )
            if user_tag is None:
                return ""
            if user_tag:
                tags.append(user_tag.replace(" ", ".").lower())
                meta.ant_user_tags = True

        return tags

    async def get_type(self, meta: Meta) -> int:
        # The API only accepts 0 (Feature Film) and 1 (Short Film)
        ant_type = None
        imdb_info = meta.imdb_info
        if imdb_info.get("type") is not None:
            imdb_type = imdb_info.get("type", "movie").lower()
            if imdb_type in ("movie", "tv movie", "tvmovie"):
                ant_type = 0 if int(imdb_info.get("runtime", "60")) >= 45 or int(imdb_info.get("runtime", "60")) == 0 else 1
            if imdb_type == "short":
                ant_type = 1
        else:
            keywords = [k.lower() for k in meta.keywords]
            tmdb_type = (meta.tmdb_type if meta.tmdb_type is not None else "movie").lower()
            if tmdb_type == "movie":
                ant_type = 0 if (meta.runtime if meta.runtime is not None else 60) >= 45 or (meta.runtime if meta.runtime is not None else 60) == 0 else 1
            if "short" in keywords or "short film" in keywords:
                ant_type = 1

        if ant_type is None:
            choice = await ask(
                meta,
                Question(
                    key="anthelion.type",
                    kind="choice",
                    prompt="Select the proper type for ANTHELION",
                    title="Release type",
                    choices=choices_from(["Feature Film", "Short Film"]),
                    default="Feature Film",
                    summary={"Tracker": self.tracker, "Release": meta.name or meta.title},
                    tracker=self.tracker,
                    unattended="default",
                ),
            )
            ant_type = {"Feature Film": 0, "Short Film": 1}.get(str(choice), 0)

        return ant_type

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The upload form as it is known before screenshots, for the Web UI to show and edit."""
        data: dict[str, Any] = {"type": await self.get_type(meta), "action": "upload", "tmdbid": meta.tmdb, "flags[]": await self.get_flags(meta)}
        if meta.is_disc == "BDMV":
            data["audioformat"] = await self.get_audio(meta)
        disc_country = self.get_disc_country(meta)
        if disc_country:
            data["disc_country"] = disc_country
        if meta.scene:
            data["scene"] = 1
        release_group = await self.get_release_group(meta)
        if release_group and not self.is_banned_group(release_group):
            data["releasegroup"] = release_group
        if meta.anon or self.tracker_config.get("anon", False):
            data["anonymous"] = 1
        specs = {
            "type": payload_preview.choice("Type", [(0, "Feature Film"), (1, "Short Film")], role="none"),
            "action": payload_preview.readonly("Action"),
            "tmdbid": payload_preview.number("TMDB ID"),
            "flags[]": payload_preview.readonly("Flags"),
            "audioformat": payload_preview.text("Audio format"),
            "disc_country": payload_preview.text("Disc country"),
            "scene": payload_preview.flag("Scene", on=1, off=None),
            "releasegroup": payload_preview.text("Release group"),
            "anonymous": payload_preview.flag("Anonymous", on=1, off=None),
        }
        deferred = {
            "tags": "Chosen in a question after this one when needed",
            "release_desc": payload_preview.DESCRIPTION_NOTE,
            "bdinfo" if meta.is_disc == "BDMV" else "mediainfo": "Read from the MediaInfo/BDInfo report at upload time",
            "screenshots": "Uploaded after this question",
        }
        return payload_preview.describe(self.tracker, data, specs, deferred=deferred)

    async def upload(self, meta: Meta) -> bool:
        await self.common.create_torrent_for_upload(meta, self.tracker, self.source_flag)
        flags = await self.get_flags(meta)

        torrent_file_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/[{self.tracker}].torrent"
        async with aiofiles.open(torrent_file_path, "rb") as f:
            torrent_bytes = await f.read()
        files = {"file_input": ("torrent.torrent", torrent_bytes, "application/x-bittorrent")}
        data: dict[str, Any] = {
            "type": await self.get_type(meta),
            "api_key": str(self.tracker_config.get("api_key", "")).strip(),
            "action": "upload",
            "tmdbid": meta.tmdb,
            "flags[]": flags,
            "release_desc": await self.edit_desc(meta),
        }

        if meta.is_disc == "BDMV":
            async with aiofiles.open(f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/BD_SUMMARY_00.txt", encoding="utf-8") as f:
                bdinfo_output = await f.read()
            data.update({"bdinfo": bdinfo_output})
            # audioformat is only needed when there is no MediaInfo; a value that differs from MediaInfo refuses the upload
            data.update({"audioformat": await self.get_audio(meta)})
            disc_country = self.get_disc_country(meta)
            if disc_country:
                data.update({"disc_country": disc_country})
        else:
            mi_path = f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/MEDIAINFO_CLEANPATH.txt"
            async with aiofiles.open(mi_path, encoding="utf-8") as f:
                mediainfo_output = strip_report_by_line(await f.read())
            data.update({"mediainfo": mediainfo_output})
        if meta.scene:
            data["scene"] = 1

        tags = await self.get_tags(meta)
        if getattr(meta, "skipping", None) == self.tracker:
            return False
        if tags != "":
            data.update({"tags": ",".join(tags)})

        release_group = await self.get_release_group(meta)
        # Without releasegroup the site reads it from the MediaInfo file name or the torrent
        if release_group and not self.is_banned_group(release_group):
            data.update({"releasegroup": release_group})

        if meta.anon or self.tracker_config.get("anon", False):
            data.update({"anonymous": 1})

        if meta.adult_media:
            logger.info(f"{self.tracker}: [bold red]Adult content detected[/bold red]")
            safe_screens = await ask(
                meta,
                Question(
                    key="anthelion.safe_screens",
                    kind="confirm",
                    prompt="Are the screenshots safe?",
                    title="Adult content screenshots",
                    default=False,
                    hint="Adult content was detected. Confirm whether the screenshots are safe to include.",
                    summary={"Tracker": self.tracker, "Release": meta.name or meta.title},
                    tracker=self.tracker,
                    unattended="default",
                ),
            )
            if safe_screens:
                data.update({"screenshots": "\n".join([x["raw_url"] for x in meta.image_list][:4])})
                if not meta.ant_user_tags:
                    data.update({"flagchangereason": f"Adult with screens uploaded with {meta.ua_name}"})
                else:
                    data.update({"flagchangereason": f"Adult with screens uploaded with {meta.ua_name}. User to add tags manually."})
            else:
                data.update({"screenshots": ""})  # No screenshots for adult content
        else:
            data.update({"screenshots": "\n".join([x["raw_url"] for x in meta.image_list][:4])})
            if meta.ant_user_tags:
                data.update({"flagchangereason": "User prompted to add tags manually"})
        data = payload_preview.apply_payload_edits(meta, self.tracker, data)

        headers = {
            "User-Agent": f"{meta.ua_name} {(meta.current_version if meta.current_version is not None else 'github.com/wastaken7/Upload-Assistant')} ({platform.system()} {platform.release()})"
        }

        if not meta.debug:
            response_data: dict[str, Any] = {}
            try:
                default_retries = self.config.get("DEFAULT", {}).get("max_retries", 5)
                max_retries = max(1, int(self.tracker_config.get("max_retries", default_retries)))
            except ValueError, TypeError:
                max_retries = 5
            retry_delay = 5
            timeout = 40.0

            for attempt in range(max_retries):
                try:
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        response = await client.post(url=self.api_url, files=files, data=data, headers=headers)
                        if response.status_code in [200, 201]:
                            try:
                                response_data = response.json()
                            except json.JSONDecodeError:
                                if attempt < max_retries - 1:
                                    logger.info(
                                        f"{self.tracker}: [yellow]JSON decode error (HTTP {response.status_code}), retrying in {retry_delay}s... (attempt {attempt + 1}/{max_retries})[/yellow]"
                                    )
                                    await asyncio.sleep(retry_delay)
                                    continue
                                meta.tracker_status[self.tracker]["status_message"] = "data error: ANTHELION json decode error, the API is probably down"
                                return False

                            is_success = bool(response_data["success"]) if "success" in response_data else str(response_data.get("status", "")).lower() == "success"
                            if not is_success:
                                meta.tracker_status[self.tracker]["status_message"] = f"data error: {response_data}"
                                return False
                            meta.tracker_status[self.tracker]["status_message"] = response_data
                            return True

                        # 4xx (except 408 and 429) means the upload was refused; resending would not change that.
                        # 409 is a filled slot that Guru+ can trump with the returned trump_key, which needs user confirmation on the site.
                        if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                            meta.tracker_status[self.tracker]["status_message"] = f"data error: HTTP {response.status_code} - {response.text}"
                            return False

                        if attempt < max_retries - 1:
                            logger.info(
                                f"{self.tracker}: [yellow]HTTP {response.status_code} error, retrying in {retry_delay} seconds... (attempt {attempt + 1}/{max_retries})[/yellow]"
                            )
                            await asyncio.sleep(retry_delay)
                            continue

                        response_data = {"error": f"ANTHELION returned status code: {response.status_code}", "response_content": response.text}
                        meta.tracker_status[self.tracker]["status_message"] = f"data error - {response_data}"
                        return False

                except httpx.TimeoutException:
                    meta.tracker_status[self.tracker]["status_message"] = "data error: ANTHELION request timed out; it may have uploaded, check the tracker before retrying."
                    return False
                except httpx.RequestError as e:
                    meta.tracker_status[self.tracker]["status_message"] = f"data error: ANTHELION request failed and may have uploaded; check the tracker before retrying: {e}"
                    return False
                except Exception as e:
                    import traceback

                    error_type = type(e).__name__
                    error_msg = str(e) if str(e) else "No error message"
                    traceback_str = traceback.format_exc()
                    logger.info(f"{self.tracker}: [bold red]upload exception ({error_type}): {escape(error_msg)}[/bold red]")
                    logger.info(f"{self.tracker}: [red]Traceback:\n{escape(traceback_str)}[/red]")
                    meta.tracker_status[self.tracker]["status_message"] = "data error: double check if it uploaded"
                    return False

            return False
        if "mediainfo" in data:
            debug_mediainfo_path = Path(meta.base_dir) / "tmp" / str(meta.uuid) / f"{self.tracker}_MEDIAINFO.txt"
            async with aiofiles.open(debug_mediainfo_path, "w", newline="", encoding="utf-8") as f:
                await f.write(str(data["mediainfo"]))
            logger.info(f"{self.tracker}: [green]Final MediaInfo payload written to {debug_mediainfo_path}[/green]")
        logger.info(f"{self.tracker}: Request Data:")
        logger.info(Redaction.redact_private_info(data), extra={"markup": False})
        meta.tracker_status[self.tracker]["status_message"] = "Debug mode enabled, not uploading."
        await self.common.create_torrent_for_upload(meta, f"{self.tracker}" + "_DEBUG", f"{self.tracker}" + "_DEBUG", announce_url="https://fake.tracker")
        return True

    async def get_audio(self, meta: Meta) -> str:
        """
        Possible values:
        DD+, DD, DTS-HD MA, DTS, TrueHD, FLAC, PCM, OPUS, AAC, MP3, MP2
        """
        audio = meta.audio
        if not audio:
            return "NoAudio"

        audio_map = {
            "DD+": "EAC3",
            "DD": "AC3",
            "DTS-HD MA": "DTSMA",
            "DTS": "DTS",
            "TRUEHD": "TrueHD",
            "FLAC": "FLAC",
            "PCM": "PCM",
            "OPUS": "Opus",
            "AAC": "AAC",
            "MP3": "MP3",
            "MP2": "MP2",
        }
        for key, value in audio_map.items():
            if key in audio.upper():
                return value
        logger.info(
            f"{self.tracker}: Unexpected audio format: {audio}. The format must be one of the following: DD+, DD, DTS-HD MA, DTS, TRUEHD, FLAC, PCM, OPUS, AAC, MP3, MP2"
        )
        logger.info(f"{self.tracker}: Audio will be set to 'Other'. [bold red]Correct manually if necessary.[/bold red]")
        return "Other"

    async def edit_desc(self, meta: Meta) -> str:
        builder = DescriptionBuilder(self.tracker, self.config)
        user_desc = await builder.get_user_description(meta)
        has_user_desc = bool(user_desc.strip())

        return await builder.general_description_generator(
            meta,
            bluray=False,
            book=False,
            custom_header=has_user_desc,
            custom_signature=False,
            description=False,
            game=False,
            logo=has_user_desc,
            mediainfo=False,
            nfo=False,
            screenshots=False,
            tv_info=False,
            ua_signature=False,
            user_description=has_user_desc,
        )

    async def get_additional_checks(self, meta: Meta) -> bool:
        if meta.valid_mi is False:
            logger.info(f"{self.tracker}: [bold red]No unique ID in mediainfo, skipping {self.tracker} upload.")
            return False

        return True

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        dupes: list[dict[str, Any]] = []

        # limit defaults to 20 and is capped at 100
        params = {"action": "search", "t": "movie", "o": "json", "limit": "100"}
        if meta.tmdb:
            params["tmdbid"] = str(meta.tmdb)
        elif meta.imdb_id:
            params["imdbid"] = f"tt{int(meta.imdb_id):07d}"

        headers = {
            "X-API-Key": self.api_key,
            "User-Agent": f"{meta.ua_name} {(meta.current_version if meta.current_version is not None else 'github.com/wastaken7/Upload-Assistant')} ({platform.system()} {platform.release()})",
        }

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url=self.api_url, params=params, headers=headers)
            response.raise_for_status()
            data = response.json()
            target_resolution = str(meta.resolution or "").lower()
            raw_items = data.get("item", [])

            if not isinstance(raw_items, list):
                logger.warning(f"{self.tracker}: Unexpected search response: 'item' is not a list.")
                return dupes

            items = cast(list[Any], raw_items)
            for each in items:
                if not isinstance(each, dict):
                    logger.warning(f"{self.tracker}: Skipping malformed search result.")
                    continue
                search_result = cast(dict[str, Any], each)

                resolution = str(search_result.get("resolution") or "")
                if target_resolution and resolution.lower() != target_resolution:
                    logger.debug(
                        f"{self.tracker}: [yellow]Skipping {escape(str(search_result.get('fileName') or ''))} - resolution mismatch: {resolution} vs {target_resolution}"
                    )
                    continue

                largest_file: Any = None
                raw_files = search_result.get("files", [])
                files = cast(list[Any], raw_files) if isinstance(raw_files, list) else []
                valid_files: list[dict[str, Any]] = [cast(dict[str, Any], file) for file in files if isinstance(file, dict)]
                if valid_files:
                    largest = max(valid_files, key=lambda file: int(file.get("size") or 0))
                    largest_file = largest.get("name", "")

                result: dict[str, Any] = {
                    "name": largest_file or search_result.get("fileName", ""),
                    "files": [cast(dict[str, Any], file).get("name", "") for file in files if isinstance(file, dict)],
                    "size": int(search_result.get("size", 0)),
                    "link": search_result.get("guid", ""),
                    "flags": search_result.get("flags", []),
                    "file_count": search_result.get("fileCount", 0),
                    "download": search_result.get("link", "").replace("&amp;", "&"),
                }
                dupes.append(result)

                logger.debug(f"{self.tracker}: [green]Found potential dupe: {escape(result['name'])} ({result['size']} bytes)")

        return dupes

    async def get_data_from_files(self, meta: Meta) -> list[dict[str, Any]]:
        imdb_tmdb_list: list[dict[str, Any]] = []
        if meta.is_disc:
            return imdb_tmdb_list

        filelist: list[str] = meta.filelist
        if not filelist:
            logger.debug(f"{self.tracker}: [yellow]No files in filelist, skipping file-based search.")
            return imdb_tmdb_list

        filename: str = Path(filelist[0]).name

        api_key = self.tracker_config.get("api_key")
        if not api_key or not isinstance(api_key, str) or not api_key.strip():
            logger.debug(f"{self.tracker}: [yellow]API key not configured, skipping file-based search.")
            return imdb_tmdb_list

        headers = {"X-API-Key": api_key.strip(), "User-Agent": f"Upload Assistant/2.4 ({platform.system()} {platform.release()})"}

        params: dict[str, Any] = {"action": "search", "t": "movie", "filename": filename, "o": "json"}

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(url=self.api_url, params=params, headers=headers)
                if response.status_code == 200:
                    try:
                        data = response.json()
                        items = data.get("item", [])

                        matched_item = None
                        if len(items) == 1:
                            matched_item = items[0]
                        elif len(items) > 1:
                            # Try to match filename from the files in each result
                            for item in items:
                                files = item.get("files", [])
                                for file in files:
                                    file_name = file.get("name", "")

                                    # Try exact match first (with extension)
                                    if filename.lower() == file_name.lower():
                                        matched_item = item
                                        break

                                    # Try base filename match (without extension)
                                    base_filename = Path(filename).stem
                                    base_file_name = Path(file_name).stem
                                    if base_filename.lower() == base_file_name.lower():
                                        matched_item = item
                                        break
                                if matched_item:
                                    break

                            if not matched_item:
                                logger.debug(f"{self.tracker}: [yellow]Could not match filename, returning empty list")
                                imdb_tmdb_list = []

                        if matched_item:
                            imdb_id = matched_item.get("imdb")
                            tmdb_id = matched_item.get("tmdb")
                            if imdb_id and imdb_id.startswith("tt"):
                                imdb_num = int(imdb_id[2:])
                                imdb_tmdb_list.append({"imdb_id": imdb_num})
                            if tmdb_id and str(tmdb_id).isdigit() and int(tmdb_id) != 0:
                                imdb_tmdb_list.append({"tmdb_id": int(tmdb_id)})
                    except json.JSONDecodeError:
                        logger.info(f"{self.tracker}: [bold yellow]Error parsing JSON response from {self.tracker}")
                        imdb_tmdb_list = []
                else:
                    logger.info(f"{self.tracker}: [bold red]Failed to search torrents. HTTP Status: {response.status_code}")
                    imdb_tmdb_list = []
        except httpx.TimeoutException:
            logger.info(f"{self.tracker}: [bold red]Request timed out after 5 seconds")
            imdb_tmdb_list = []
        except httpx.RequestError as e:
            logger.info(f"{self.tracker}: [bold red]Unable to search for existing torrents: {escape(str(e))}")
            imdb_tmdb_list = []
        except Exception as e:
            logger.error(f"{self.tracker}: [bold red]Unexpected error: {escape(str(e))}")
            imdb_tmdb_list = []

        return imdb_tmdb_list

    async def get_name(self, meta: Meta) -> str:
        return meta.title
