# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""RetroToon World. Protocol references: github.com/RetroToom/arr and github.com/RetroToom/uploadBot."""

import asyncio
import re
from pathlib import Path, PureWindowsPath
from typing import Any, ClassVar, cast
from urllib.parse import parse_qs, urlsplit

import aiofiles
import httpx
from torf import Torrent

from src import payload_preview
from src.console import logger
from src.description_review import get_base_description
from src.media_extensions import VIDEO_EXTENSIONS
from src.meta import Meta
from src.screenshot_manifest import files as manifest_files
from src.trackers.common import Common


class RetroToon:
    tracker = "RETROTOON"
    display_name = "RetroToon World"
    auth_type = "other_api"
    supported_categories = ("MOVIE", "TV")
    banned_groups: tuple[str, ...] = ()
    base_url = "https://www.retrotoon.world"
    tracker_urls = ("retrotoon.world",)
    source_flag = "RetroToon World"
    search_url = f"{base_url}/api/torrents/filter.php"
    upload_url = f"{base_url}/api/upload.php"
    torrent_url = f"{base_url}/details.php?id="
    _website = re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|net|org|xyz|info|biz)\b", re.I)
    _prohibited_file = re.compile(r"\.(?:rar|r\d{2,3}|zip|z\d{2}|7z|tar|gz|bz2|xz|exe|bat|cmd|scr|lnk|msi|com|ps1|vbs|dmg|pkg)(?:\.\d+)?$", re.I)
    # Only animation categories. The indexer also lists unrelated media.
    categories: ClassVar[dict[str, str]] = {
        "1": "Retro Cartoons",
        "2": "Modern Cartoons",
        "3": "Animated Feature",
        "4": "Anime",
        "5": "OVA",
        "6": "Shorts",
        "7": "Indie",
        "9": "CGI",
        "10": "Clay",
        "15": "Ads",
    }

    def __init__(self, config: dict[str, Any]) -> None:
        self.common = Common(config)
        self.settings: dict[str, Any] = config.get("TRACKERS", {}).get(self.tracker, {})
        self.api_key = str(self.settings.get("api_key") or "").strip()
        self.passkey = str(self.settings.get("passkey") or "").strip()

    def _category(self, meta: Meta) -> str:
        if meta.anime:
            return "4"
        if meta.category == "MOVIE":
            return "3"
        tv = str(self.settings.get("tv_category") or "").strip()
        return tv if tv in ("1", "2") else ""

    @staticmethod
    def _is_animation(meta: Meta) -> bool:
        genres = {part.strip().casefold() for genre in [meta.genre, *(meta.genres or [])] if genre for part in genre.split(",")}
        return meta.anime or bool({"animation", "anime"} & genres) or "16" in str(meta.genre_ids).replace(" ", "").split(",")

    async def get_additional_checks(self, meta: Meta) -> bool:
        if not self.passkey:
            logger.warning("RETROTOON: configure the torrent/RSS passkey for duplicate searches.")
            return False
        if meta.site_check:
            return True
        if not await self.common.check_adult_media_allowed(meta, self.tracker) or meta.tmdb_adult_media:
            return False
        if not self._is_animation(meta):
            logger.warning("RETROTOON: only animation is accepted. Check the release genres.")
            return False
        if meta.unattended and not self._category(meta):
            logger.warning("RETROTOON: set tv_category to 1 (Retro Cartoons) or 2 (Modern Cartoons).")
            return False
        return True

    async def get_name(self, meta: Meta) -> str:
        name = (meta.manual_name or meta.name or meta.title).strip()
        if self._repack(meta, name) and "[REPACK]" not in name.upper():
            name = f"[REPACK] {name}"
        return name

    @staticmethod
    def _repack(meta: Meta, name: str) -> bool:
        return bool(re.search(r"\bREPACK\d*\b", f"{meta.repack} {name}", re.I))

    @classmethod
    def _package_error(cls, torrent: Torrent) -> str:
        # A selected base can contain files that were never in the video list.
        for file in torrent.files:
            path = str(file)
            if cls._prohibited_file.search(path):
                return "RetroToon does not allow archives, executables or installers."
            if cls._website.search(path):
                return "RetroToon does not allow website names in torrent paths."
        return ""

    async def _form(self, meta: Meta) -> dict[str, Any]:
        data: dict[str, Any] = {"name": await self.get_name(meta), "type": self._category(meta)}
        if meta.anon or self.settings.get("anon"):
            data["ano"] = "1"
        if tmdb := meta.tmdb_id or meta.tmdb:
            data["tmdb_id"] = str(tmdb)
        imdb = str(meta.imdb_tt or meta.imdb or meta.imdb_id or "").removeprefix("tt")
        if imdb.isdecimal() and int(imdb):
            data["imdb_id"] = f"tt{imdb.zfill(7)}"
        return data

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        fields = {
            "name": payload_preview.text("Name"),
            "type": payload_preview.choice("Category", self.categories),
            "tmdb_id": payload_preview.text("TMDB ID", numeric=True),
            "imdb_id": payload_preview.text("IMDb ID"),
            "ano": payload_preview.flag("Anonymous", off=None),
        }
        return payload_preview.describe(self.tracker, await self._form(meta), fields, deferred={"descr": payload_preview.DESCRIPTION_NOTE})

    async def edit_desc(self, meta: Meta) -> str:
        parts = [meta.manual_overview or (meta.episode_overview if not meta.tv_pack else "") or meta.overview, get_base_description(meta)]
        if not any(text and text.strip() for text in parts):
            return ""
        if quality := " ".join(value for value in (meta.resolution, meta.source) if value):
            parts.append(f"Video: {quality}")
        if meta.audio_languages:
            parts.append("Audio: " + ", ".join(meta.audio_languages))
        if subs := meta.subtitle_languages:
            parts.append("Subtitles: " + (subs if isinstance(subs, str) else ", ".join(subs)))
        if meta.tv_pack:
            episodes = [PureWindowsPath(file).name for file in meta.filelist if Path(file).suffix.lower() in VIDEO_EXTENSIONS]
            if episodes:
                parts.append("Episodes:\n" + "\n".join(episodes))
            if meta.season_pack_missing_episodes:
                label = "Missing episodes" if meta.season_pack_incomplete else "Possible missing episodes"
                parts.append(f"{label}: {', '.join(meta.season_pack_missing_episodes)}")
        description = "\n\n".join(dict.fromkeys(text.strip() for text in parts if text and text.strip()))
        path = Path(meta.base_dir) / "tmp" / meta.uuid / f"[{self.tracker}]DESCRIPTION.txt"
        async with aiofiles.open(path, "w", encoding="utf-8") as output:
            await output.write(description)
        return description

    async def _search(self, title: str, *, season: int = 0, episode: int = 0) -> list[dict[str, Any]]:
        if not self.passkey or not title.strip():
            raise RuntimeError("RetroToon search requires a torrent/RSS passkey and title.")
        params = {"api_token": self.passkey, "name": title.replace(".", " ").strip(), "perPage": "100"}
        if season > 0:
            params["seasonNumber"] = str(season)
            if episode > 0:
                params["episodeNumber"] = str(episode)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(self.search_url, params=params)
                response.raise_for_status()
                body: Any = response.json()
        except (httpx.HTTPError, ValueError) as error:
            # The query string contains the user's passkey.
            raise RuntimeError(f"RetroToon search failed ({type(error).__name__}).") from None
        if not isinstance(body, dict):
            raise RuntimeError("Unexpected RetroToon search response.")
        page = cast(dict[str, Any], body)
        rows = page.get("data")
        if not isinstance(rows, list) or page.get("error") or page.get("errors"):
            raise RuntimeError("RetroToon returned an invalid search result.")
        pagination = cast(dict[str, Any], page["meta"]) if isinstance(page.get("meta"), dict) else {}
        total = str(pagination.get("total", page.get("total", "")))
        if total.isdecimal() and int(total) > len(rows):
            raise RuntimeError("RetroToon search was truncated. Review the release manually.")
        results: list[dict[str, Any]] = []
        for row in cast(list[dict[str, Any]], rows):
            attrs = cast(dict[str, Any], row.get("attributes")) if isinstance(row, dict) else None
            if not isinstance(attrs, dict) or not str(attrs.get("name") or "").strip():
                raise RuntimeError("RetroToon returned an incomplete release.")
            details = urlsplit(str(attrs.get("details_link") or ""))
            torrent_id = str(row.get("id") or attrs.get("id") or parse_qs(details.query).get("id", [""])[0])
            results.append({**attrs, "id": torrent_id if torrent_id.isdecimal() else ""})
        return results

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        # Download links carry the passkey. Keep them out of metadata, logs and saved history.
        rows = await self._search(
            meta.title or meta.original_title or "",
            season=meta.season_int if meta.category == "TV" else 0,
            episode=meta.episode_int if not meta.tv_pack else 0,
        )
        return [
            {
                "name": item["name"],
                "id": item["id"],
                "size": int(item.get("size") or 0),
                "files": [],
                "file_count": int(item.get("num_file") or 0),
                "link": f"{self.torrent_url}{item['id']}" if item["id"] else "",
            }
            for item in rows
        ]

    async def _published_copy(self, path: Path, name: str, torrent_id: str, submitted: bytes) -> bool:
        # The site rewrites the announce. Only seed a published copy matching this submission.
        await asyncio.sleep(2)
        rows = await self._search(name)
        item = next((row for row in rows if row["id"] == torrent_id), None)
        if not item or not item.get("download_link"):
            return False
        url = httpx.URL(str(item["download_link"]))
        if url.scheme != "https" or url.host not in ("retrotoon.world", "www.retrotoon.world"):
            return False
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(url)
            response.raise_for_status()
        published = Torrent.read_stream(response.content)
        if published.infohash != Torrent.read_stream(submitted).infohash or not published.private:
            return False
        if item.get("info_hash") and str(item["info_hash"]).lower() != published.infohash.lower():
            return False
        announce = published.metainfo.get("announce")
        if not announce or announce.rstrip("/") == f"{self.base_url}/announce":
            return False
        async with aiofiles.open(path, "wb") as output:
            await output.write(response.content)
        return True

    async def upload(self, meta: Meta) -> bool:
        status = meta.tracker_status.setdefault(self.tracker, {})
        data = payload_preview.apply_payload_edits(meta, self.tracker, await self._form(meta))
        if meta.site_check or meta.category not in self.supported_categories or not self._is_animation(meta):
            status["status_message"] = "RetroToon accepts animated movies and TV only."
            return False
        if meta.adult_media or meta.tmdb_adult_media:
            status["status_message"] = "RetroToon does not allow explicit content."
            return False
        if meta.tv_pack and meta.season_pack_incomplete and not meta.season_pack_missing_episodes:
            status["status_message"] = "Run the season check again to identify missing episodes before uploading."
            return False
        if str(data.get("type")) not in self.categories:
            status["status_message"] = "Choose a RetroToon category or configure tv_category (1 for Retro, 2 for Modern)."
            return False
        if not meta.debug and not (self.api_key and self.passkey):
            status["status_message"] = "Configure both the upload API key and the search passkey."
            return False
        data["descr"] = await self.edit_desc(meta)
        name = str(data.get("name") or "").strip()
        if not name or not data["descr"] or self._website.search(f"{name} {data['descr']}"):
            status["status_message"] = "RetroToon requires a title and description without website URLs."
            return False
        if self._repack(meta, name) and ("[REPACK]" not in name.upper() or not get_base_description(meta).strip()):
            status["status_message"] = "Mark the title [REPACK] and explain the correction in the release description."
            return False
        directory = Path(meta.base_dir) / "tmp" / meta.uuid
        report = directory / ("BD_SUMMARY_00.txt" if meta.is_disc == "BDMV" else "MEDIAINFO_CLEANPATH.txt")
        if report.is_file():
            async with aiofiles.open(report, encoding="utf-8") as source:
                data["mediainfo"] = await source.read()
        if meta.debug:
            status["status_message"] = "Debug mode enabled, not uploading."
            return True

        await self.common.create_torrent_for_upload(meta, self.tracker, self.source_flag, announce_url=f"{self.base_url}/announce")
        path = directory / f"[{self.tracker}].torrent"
        async with aiofiles.open(path, "rb") as source:
            submitted = await source.read()
        if reason := self._package_error(Torrent.read_stream(submitted)):
            status["status_message"] = reason
            return False
        files: list[tuple[str, tuple[str, bytes, str]]] = [("file", (f"{data['name']}.torrent", submitted, "application/x-bittorrent"))]
        for index, image in enumerate(manifest_files(meta.base_dir, meta.uuid, "main"), 1):
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(image.suffix.lower())
            if mime:
                async with aiofiles.open(image, "rb") as source:
                    files.append(("screenshots[]", (f"screenshot_{index}{image.suffix}", await source.read(), mime)))
        if len(files) == 1:
            urls = [img["raw_url"] for img in meta.image_list if img.get("raw_url")]
            if urls:
                data["screenshots"] = "\n".join(urls)

        # Never retry a POST after an ambiguous response.
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                response = await client.post(self.upload_url, headers={"X-API-Key": self.api_key}, data=data, files=files)
        except httpx.RequestError:
            status["status_message"] = "Upload outcome unknown. Check RetroToon before retrying."
            return False
        if response.status_code == 409:
            status["status_message"] = "RetroToon reported a duplicate torrent."
            status["dupe"] = True
            return False
        if response.status_code != 200:
            status["status_message"] = f"RetroToon returned HTTP {response.status_code}. Check the site before retrying."
            return False
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        result = cast(dict[str, Any], body) if isinstance(body, dict) else {}
        torrent_id = str(result.get("id") or "")
        if not torrent_id.isdecimal() or not int(torrent_id) or result.get("error") or result.get("errors") or result.get("success") is False:
            status["status_message"] = "No confirmed RetroToon upload ID. Check the site before retrying."
            return False

        # An accepted upload remains a success even if the index has not caught up yet.
        status["torrent_id"] = torrent_id
        details = f"{self.torrent_url}{torrent_id}"
        status["skip_client_injection"] = True
        try:
            if await self._published_copy(path, data["name"], torrent_id, submitted):
                status["skip_client_injection"] = False
        except Exception as error:
            logger.warning(f"RETROTOON: published torrent unavailable ({type(error).__name__}).")
        status["status_message"] = f"Uploaded to {details}"
        if status["skip_client_injection"]:
            status["status_message"] += ". Download the published torrent from that page to seed."
        return True
