# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
import unicodedata
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, ClassVar, NoReturn, TypeIs

import langcodes
from langcodes.tag_parser import LanguageTagError
from torf import TorfError, Torrent

from src import language_names, payload_preview
from src.console import logger
from src.exceptions import TrackerRuleError
from src.get_desc import DescriptionBuilder
from src.getseasonep import SeasonEpisodeManager
from src.languages import languages_manager
from src.media_extensions import VIDEO_EXTENSIONS
from src.meta import Meta
from src.music.models import MusicRelease
from src.music.validation import MusicValidator, ValidationLevel
from src.tags import get_tag
from src.tracker_images import get_tracker_image_collection
from src.trackers.UNIT3D import UNIT3D, FilePart


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


_VIDEO_CATEGORIES = {"MOVIE", "TV"}
_VIDEO_DISC_FOLDERS: dict[str, set[str]] = {"BDMV": {"BDMV", "CERTIFICATE"}, "DVD": {"VIDEO_TS"}, "HDDVD": {"HVDVD_TS"}}
_SOFTWARE_CATEGORIES = {"GAME", "SOFTWARE"}
_CATEGORY_IDS = {"MOVIE": "1", "TV": "2", "BOOK": "8", "GAME": "4", "SOFTWARE": "5", "MUSIC": "3"}
_TYPE_IDS = {
    "DISC": "1",
    "REMUX": "2",
    "WEBDL": "4",
    "WEBRIP": "5",
    "HDTV": "6",
    "ENCODE": "3",
    "DVDRIP": "3",
    "AUDIOBOOK": "15",
    "COMIC": "17",
    "EBOOK": "18",
    "PC": "9",
    "LINUX": "14",
    "MAC": "11",
    "CONSOLE": "10",
    "FLAC": "8",
    "MP3": "7",
}
_SCREENSHOT_COUNT = range(3, 7)
_SCREENSHOT_WIDTH = 350
_ARCHIVE_EXTENSIONS = {".rar", ".zip", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".tbz", ".tbz2", ".txz"}
_ARCHIVE_VOLUME = re.compile(r"\.(?:[r-z]\d{2,3}|(?:rar|zip|7z)\.\d+)$", re.IGNORECASE)
_RAR_VOLUME = re.compile(r"\.(?:rar|[r-z]\d{2,3})$", re.IGNORECASE)
_REPACK = re.compile(r"(?:^|[ ._\-])repack\d*(?=$|[ ._\-])", re.IGNORECASE)
_SEASON = re.compile(r"(?<![a-z0-9])(?<!\baws[ ._-])(?:s|season[ ._-]*)(\d{1,2})(?=e\d|[^a-z0-9]|$)", re.IGNORECASE)
_EPISODE_RANGE = re.compile(r"(?<![a-z0-9])(?:s\d{1,2})?e\d{1,4}(?:e\d|[._ ]*-[._ ]*e\d|(?:-|[._ ]*to[._ ]*)e?\d{1,4}(?![a-z0-9]))", re.IGNORECASE)
_SCREENSHOT_URL = re.compile(r"https?://[^\s\[\]]+", re.IGNORECASE)


class DarkPeers(UNIT3D):
    """
    Darkpeers is a Private Torrent Tracker for MOVIES / TV / GENERAL
    """

    tracker = "DARKPEERS"
    display_name = "DarkPeers"
    allows_bloated_audio = True
    reject_episode_if_season_pack_exists = True
    base_url = "https://darkpeers.org"
    allows_external_subtitles = False
    banned_groups = (
        "ARCADE",
        "aXXo",
        "BANDOLEROS",
        "BlackTV",
        "BONE",
        "BRrip",
        "CM8",
        "CrEwSaDe",
        "CTFOH",
        "dAV1nci",
        "DNL",
        "eranger2",
        "EVO",
        "FaNGDiNG0",
        "FGT",
        "FiSTER",
        "flower",
        "GalaxyTV",
        "Goki",
        "H4XO",
        "HD2DVD",
        "HDT",
        "HDTime",
        "HorribleSubs",
        "iHYTECH",
        "ION10",
        "iPlanet",
        "KiNGDOM",
        "LAMA",
        "MeGusta",
        "mHD",
        "mSD",
        "NaNi",
        "NhaNc3",
        "nHD",
        "nikt0",
        "nSD",
        "OFT",
        "PiTBULL",
        "PRODJi",
        "PSA",
        "RARBG",
        "Rifftrax",
        "ROCKETRACCOON",
        "RTBYTES",
        "SANTi",
        "SARTRE",
        "SasukeducK",
        "SEEDSTER",
        "ShAaNiG",
        "SHOWTiME",
        "Sicario",
        "STUTTERSHIT",
        "Subsplease",
        "SyncUp",
        "TAoE",
        "TGALAXY",
        "TGx",
        "TORRENTGALAXY",
        "ToVaR",
        "Trix",
        "TSP",
        "TSPxL",
        "TWA",
        "TWASERiES",
        "ViSION",
        "VXT",
        "WAF",
        "WKS",
        "XDMovies",
        "X0r",
        "YIFY",
        "YTS",
    )
    banned_url = f"{base_url}/api/banned-groups"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("TV", "MOVIE", "BOOK", "GAME", "SOFTWARE", "MUSIC")
    tracker_urls = ("https://darkpeers.org",)

    def __init__(self, config: dict[str, Any]):
        super().__init__(config, tracker_name="DARKPEERS")

    @staticmethod
    def _category(meta: Meta) -> str:
        category = (meta.category or "").upper()
        return "SOFTWARE" if category == "GAME" and (meta.manual_category or "").upper() == "SOFTWARE" else category

    async def get_description(self, meta: Meta) -> dict[str, str]:
        video = meta.category in _VIDEO_CATEGORIES
        builder = DescriptionBuilder(self.tracker, self.config)
        gallery = ""
        if video and (screenshots := self._screenshots(meta, builder)):
            header = await builder.screenshot_header(meta)
            gallery = "\n\n".join(part for part in (header, self._gallery(screenshots)) if part)
        description = await builder.general_description_generator(
            meta,
            audio_spectrogram=meta.category == "MUSIC",
            mediainfo=False,
            nfo=False,
            game=self._category(meta) != "SOFTWARE",
            screenshot_section=gallery if video else None,
            menu_screenshots=not video,
        )
        return {"description": description}

    async def get_additional_files(self, meta: Meta) -> dict[str, FilePart]:
        if self._category(meta) == "SOFTWARE":
            meta = meta.copy()
            meta.category = "SOFTWARE"
        return await super().get_additional_files(meta)

    def _screenshots(self, meta: Meta, builder: DescriptionBuilder) -> list[str]:
        urls: dict[str, str] = {}
        for image in get_tracker_image_collection(meta, self.tracker, "screenshots"):
            raw_url = str(image.get("raw_url") or "")
            if not _SCREENSHOT_URL.fullmatch(raw_url):
                continue
            web_url = str(image.get("web_url") or "")
            urls.setdefault(raw_url, web_url if _SCREENSHOT_URL.fullmatch(web_url) else raw_url)
        count = max(0, min(meta.screens, _SCREENSHOT_COUNT.stop - 1))
        return [builder.format_screenshot(web, raw, thumb_size=_SCREENSHOT_WIDTH, meta=meta).strip() for raw, web in list(urls.items())[:count]]

    @staticmethod
    def _gallery(screenshots: Sequence[str]) -> str:
        return "[center]" + "\n".join(screenshots) + "[/center]"

    async def get_additional_checks(self, meta: Meta) -> bool:
        category = self._category(meta)
        if meta.pre_release:
            self._reject("does not allow prerelease content.")
        original_name = self._original_name(meta)
        if not original_name:
            self._reject("requires the original release name.")
        if meta.manual_name is not None and meta.manual_name.strip() != original_name:
            self._reject("requires the original release name. Remove the custom name or use the original.")

        original_tag = await get_tag(original_name, meta, season_pack_check=True, check_filesystem=False)
        if category == "TV" and meta.tv_pack and re.fullmatch(r"-(?:season[ ._-]*|s)\d{1,2}", original_tag or "", re.IGNORECASE):
            original_tag = ""
        tags = {tag.strip().lstrip("-").casefold() for tag in (original_tag, meta.tag or "") if tag}
        banned = {group.casefold() for group in self.banned_groups}
        if blocked := tags & banned:
            self._reject(f"does not allow the release group {', '.join(sorted(blocked))}.")
        if len(tags) > 1:
            self._reject("requires the original release group. Remove the release-group override.")
        if category not in _CATEGORY_IDS or self._type_id(meta) == "0":
            self._reject("requires a supported category and release type.")

        files = [Path(file) for file in meta.filelist]
        if category not in _SOFTWARE_CATEGORIES and any(self._is_archive(path) for path in files):
            self._reject("does not allow archives outside Games or Software.")

        if category in _VIDEO_CATEGORIES:
            if (meta.screens or 0) < _SCREENSHOT_COUNT.start:
                self._reject(f"requires at least {_SCREENSHOT_COUNT.start} screenshots for Movies and TV uploads.")
            if not await self.validate_video_languages(meta):
                return False
            if meta.hardcoded_subs:
                self._reject("does not allow Movies or TV releases with hardcoded subtitles.")
            disc_type = str(meta.is_disc or "").strip().upper()
            if disc_type:
                if disc_type not in _VIDEO_DISC_FOLDERS:
                    self._reject("does not allow raw ISO or unsupported disc images for Movies or TV; use an extracted BDMV, DVD, or HD-DVD folder.")
            elif any(path.suffix.casefold() not in VIDEO_EXTENSIONS for path in files):
                self._reject("requires video files only. Submit subtitles and NFOs separately.")
            if meta.keep_folder and not disc_type and (category == "MOVIE" or not meta.tv_pack):
                self._reject("does not allow an individual video file in an unnecessary folder.")
            if category == "TV" and not await self.validate_tv_scope(meta):
                return False
            return await self.validate_video_resolution(meta)
        if category == "BOOK":
            return await self.validate_book(meta)
        if category == "MUSIC":
            return self.validate_music(meta)
        if category in _SOFTWARE_CATEGORIES:
            if reason := self._software_file_error(meta, files):
                self._reject(reason)
            if category == "GAME" and any(_RAR_VOLUME.search(path.name) for path in files):
                instructions = " ".join(
                    str(value or "") for value in (meta.description, meta.description_file_content, meta.description_link_content, meta.description_nfo_content)
                )
                if not re.search(r"\b(?:install(?:ation)?|setup|usage|instructions?)\b", instructions, re.IGNORECASE):
                    return self._missing_required("installation and usage instructions")
        return True

    _NORDIC_LANGUAGES: ClassVar[set[str]] = {
        "danish",
        "finnish",
        "icelandic",
        "norwegian bokmal",
        "norwegian nynorsk",
        "norwegian",
        "swedish",
    }
    _LANGUAGE_ALIASES: ClassVar[dict[str, str]] = {
        "da": "danish",
        "dan": "danish",
        "de": "german",
        "deu": "german",
        "en": "english",
        "eng": "english",
        "es": "spanish",
        "fi": "finnish",
        "fin": "finnish",
        "fr": "french",
        "fra": "french",
        "fre": "french",
        "ger": "german",
        "ice": "icelandic",
        "is": "icelandic",
        "isl": "icelandic",
        "ja": "japanese",
        "jpn": "japanese",
        "no": "norwegian",
        "nor": "norwegian",
        "por": "portuguese",
        "pt": "portuguese",
        "spa": "spanish",
        "sv": "swedish",
        "swe": "swedish",
    }
    _BOOK_FORMATS: ClassVar[set[str]] = {
        "AZW",
        "AZW3",
        "CBR",
        "CBZ",
        "CHM",
        "DJVU",
        "DOC",
        "DOCX",
        "EPUB",
        "FB2",
        "HTM",
        "HTML",
        "KFX",
        "LIT",
        "MOBI",
        "PDB",
        "PDF",
        "RTF",
        "TXT",
    }
    _AUDIOBOOK_FORMATS: ClassVar[set[str]] = {
        "AAC",
        "ALAC",
        "FLAC",
        "M4B",
        "MP3",
        "OPUS",
        "PCM",
        "VORBIS",
    }

    @classmethod
    def _normalise_language(cls, value: Any) -> str:
        language = re.sub(r"\s+", " ", str(value or "").strip().casefold())
        language = re.sub(r"\s*\([^)]*\)", "", language).strip()
        if language in cls._LANGUAGE_ALIASES:
            return cls._LANGUAGE_ALIASES[language]
        # TMDB stores original_language as an ISO code (e.g. "ar"), while MediaInfo yields names.
        if re.fullmatch(r"[a-z]{2,3}", language):
            try:
                name = language_names.language_name(langcodes.Language.get(language), "en")
            except LanguageTagError:
                name = ""
            if name and not name.startswith("Unknown"):
                language = name.casefold()
        return unicodedata.normalize("NFKD", language).encode("ascii", "ignore").decode()

    @classmethod
    def _languages(cls, value: list[str] | str | None) -> set[str]:
        values = [value] if isinstance(value, str) else (value or [])
        return {norm for item in values if (norm := cls._normalise_language(item))}

    @classmethod
    def _accepted_languages(cls) -> set[str]:
        return {"english", *cls._NORDIC_LANGUAGES}

    async def validate_video_languages(self, meta: Meta) -> bool:
        """Apply DP's audio/original-audio-and-subtitles rule, not the generic OR helper."""
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        audio = self._languages(meta.audio_languages)
        subtitles = self._languages(meta.subtitle_languages)
        original = self._normalise_language(meta.original_language)
        accepted = self._accepted_languages()
        valid = bool(audio & accepted) or (bool(original) and original in audio and bool(subtitles & accepted))
        if not valid:
            self._reject("requires English/Nordic audio, or original audio with English/Nordic subtitles.")
        return True

    async def validate_video_resolution(self, meta: Meta) -> bool:
        resolution = str(meta.resolution or "")
        allowed = {"480i", "480p", "576i", "576p", "720p", "1080i", "1080p", "2160p", "4320p"}
        if resolution in allowed:
            return True
        if resolution == "360p":
            return self._confirm("only permits 360p when no official higher-resolution release exists.")
        # Odd resolutions like 540p go up as Other. 1440p maps to 1080p, so it's still rejected.
        if resolution and resolution.upper() != "OTHER" and (await self.get_resolution_id(meta))["resolution_id"] == "10":
            return True
        return self._reject(f"does not support {resolution or 'an unknown'} video resolution.")

    @staticmethod
    def _is_archive(path: Path) -> bool:
        return path.suffix.casefold() in _ARCHIVE_EXTENSIONS or bool(_ARCHIVE_VOLUME.search(path.name))

    async def validate_tv_scope(self, meta: Meta) -> bool:
        source = Path(meta.path or "")
        release_names = [self._original_name(meta), str(meta.name or ""), source.name]
        if meta.is_disc:
            for disc in meta.discs:
                release_names.append(str(disc.get("name") or ""))
                # A set can contain Season 1/Disc 1/BDMV and Season 2/Disc 1/BDMV.
                folder = Path(disc.get("path") or "").parent
                if meta.path and folder.is_relative_to(source):
                    release_names.extend(folder.relative_to(source).parts)
        if any(
            re.search(r"\b(?:complete[ ._-]*series|all[ ._-]*seasons?|seasons?[ ._-]*\d+[ ._-]*(?:-|to)[ ._-]*\d+|s\d{1,2}[ ._-]*-[ ._-]*s?\d{1,2})\b", name, re.IGNORECASE)
            for name in release_names
        ):
            self._reject("only accepts one season or episode per TV upload.")
        files = [Path(file).name for file in meta.filelist]
        seasons = {int(season) for name in (*release_names, *files) for season in _SEASON.findall(name)}
        if len(seasons) > 1:
            self._reject("does not allow TV releases spanning multiple seasons.")
        if meta.is_disc:
            # Disc preparation leaves filelist empty. Verify the release and disc labels instead.
            if meta.season_pack_incomplete or not seasons or (meta.season_int and meta.season_int not in seasons):
                self._reject("could not verify a single season for this TV disc release.")
            return True
        if not meta.tv_pack:
            if len(files) > 1 or any(_EPISODE_RANGE.search(name) for name in (*release_names, *files)):
                self._reject("requires one episode or a complete season.")
            return True
        if meta.season_pack_incomplete:
            self._reject("does not allow incomplete seasons.")

        detail = await SeasonEpisodeManager(self.config).check_season_pack_detail(meta)
        found = set(detail["found_episodes"])
        if not detail["consistent_tags"]:
            self._reject("requires the original release group throughout the season.")
        episode_groups = {group.casefold() for group in detail["tags_found"]}
        if episode_groups & {group.casefold() for group in self.banned_groups}:
            self._reject("does not allow season packs with episodes from banned groups.")
        if meta.tag and episode_groups and meta.tag.lstrip("-").casefold() not in episode_groups:
            self._reject("requires the original episode release group.")
        if len({season for season, _ in found}) != 1 or detail["missing_episodes"]:
            self._reject("could not match the TV files to one complete season.")
        if detail.get("tvdb_episode_counts") and not detail.get("tvdb_unverified_seasons"):
            if detail.get("unexpected_episodes"):
                self._reject("the TV files do not match the episode list for one complete season.")
            return True

        season_data = meta.tmdb_season_data or {}
        raw_episodes: object = season_data.get("episodes")
        episodes = raw_episodes if _is_obj_list(raw_episodes) else []
        expected = {episode.get("episode_number") for episode in episodes if _is_str_dict(episode)}
        if season_data.get("season_number") == meta.season_int and expected == {episode for _, episode in found}:
            return True
        return self._reject("could not verify that the TV upload contains every episode of one season.")

    async def validate_book(self, meta: Meta) -> bool:
        format_name = self._book_format(meta)
        allowed = self._AUDIOBOOK_FORMATS if meta.audiobook else self._BOOK_FORMATS
        if format_name not in allowed:
            self._reject(f"does not support {format_name or 'an unspecified'} book format.")
        author = str(meta.author or meta.book_author or "").strip()
        if not author:
            return self._missing_required("author")
        identifier = self._book_identifier(meta)
        is_collection = len(meta.filelist or []) > 1 or "collection" in str(meta.name or "").casefold()
        if not identifier and not is_collection:
            return self._missing_required("a valid ISBN/ASIN")
        publisher = str(meta.publisher or meta.book_publisher or "").strip()
        if not publisher:
            return self._missing_required("publisher")
        if meta.audiobook and not str(meta.narrator or "").strip():
            return self._missing_required("audiobook narrator")
        if not meta.audiobook and format_name == "PDF" and not bool(meta.get("page_count", None) or meta.get("book_page_count", None)):
            return self._missing_required("PDF page count")
        return True

    @staticmethod
    def _book_format(meta: Meta) -> str:
        """Resolve container aliases from MediaInfo when the codec is available."""
        format_name = str(meta.type or meta.format or "").upper().strip()
        if not meta.audiobook or format_name not in {"M4A", "OGG", "WAV"}:
            return format_name
        media = meta.mediainfo.get("media") if _is_str_dict(meta.mediainfo) else None
        raw_tracks = media.get("track") if _is_str_dict(media) else None
        tracks = raw_tracks if _is_obj_list(raw_tracks) else []
        audio_parts = [
            str(track.get("Format") or track.get("format") or track.get("CodecID") or track.get("codec") or "")
            for track in tracks
            if _is_str_dict(track) and str(track.get("@type") or track.get("type") or "").casefold() == "audio"
        ]
        audio_text = " ".join(audio_parts).casefold()
        if format_name == "M4A":
            return "ALAC" if "alac" in audio_text else "AAC" if "aac" in audio_text else format_name
        if format_name == "OGG":
            return "OPUS" if "opus" in audio_text else "VORBIS" if "vorbis" in audio_text else format_name
        return "PCM" if "pcm" in audio_text else format_name

    @staticmethod
    def _book_identifier(meta: Meta) -> str:
        isbn = str(meta.isbn or meta.book_isbn or "").strip()
        if isbn:
            cleaned = re.sub(r"[^0-9Xx]", "", isbn)
            return cleaned[:-1] + cleaned[-1:].upper() if cleaned else ""
        asin = str(meta.asin or meta.book_asin or "").strip()
        return re.sub(r"[^0-9A-Za-z]", "", asin).upper()

    def validate_music(self, meta: Meta) -> bool:
        release_data = meta.music_release if isinstance(meta.music_release, dict) else {}
        release = MusicRelease.from_dict(release_data) if release_data else MusicRelease(root=str(meta.path or ""))
        errors = [issue.message for issue in MusicValidator().validate(release) if issue.level == ValidationLevel.ERROR]
        if errors:
            self._reject(" ".join(errors))
        audio_suffixes = {".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".alac"}
        paths = [track.relative_path for track in release.tracks] or [str(item) for item in meta.filelist or [] if Path(str(item)).suffix.lower() in audio_suffixes]
        for path in paths:
            relative = str(path).replace("\\", "/")
            filename = Path(relative).name
            if len(relative) > 180 or filename.startswith(" ") or any(part.startswith(" ") for part in relative.split("/")):
                self._reject(f"invalid music path: {relative}.")
            if re.search(r"\b\w+\.\w+\.\d{1,2}\.\w+", filename) or not re.match(r"(?:\d{1,2}|\d{1,2}-\d{1,2})\s+-\s+.+", filename):
                self._reject(f"music filename must include a track number and title: {filename}.")
        return True

    @staticmethod
    def _has_release_nfo(meta: Meta, files: Sequence[Path]) -> bool:
        if meta.scene_nfo_file or meta.description_nfo_content.strip() or any(path.suffix.casefold() == ".nfo" for path in files):
            return True
        directories: list[Path] = []
        if meta.path:
            source = Path(meta.path)
            directories.append(source.parent if source.is_file() else source)
        if meta.uuid:
            directories.append(Path(meta.base_dir) / "tmp" / meta.uuid)
        return any(path.is_file() for directory in directories for path in directory.glob("*.nfo", case_sensitive=False))

    def _software_file_error(self, meta: Meta, files: Sequence[Path]) -> str | None:
        original = self._original_name(meta)
        if meta.repack or _REPACK.search(original):
            return "does not allow game or software repacks."
        if iso_count := sum(path.suffix.casefold() == ".iso" for path in files):
            if (
                iso_count == 1
                and self._category(meta) == "GAME"
                and original.casefold().endswith("-voices38")
                and all(path.suffix.casefold() in {".iso", ".nfo", ".sfv", ".diz"} for path in files)
            ):
                return None
            return "only allows a raw ISO for an original Voices38 game release."
        if not (
            any(_RAR_VOLUME.search(path.name) for path in files)
            and all(_RAR_VOLUME.search(path.name) or path.suffix.casefold() in {".nfo", ".sfv", ".diz"} for path in files)
            and meta.scene
            and self._has_release_nfo(meta, files)
        ):
            return "requires an original RAR'd scene release with its NFO for Games and Software."
        return None

    def _missing_required(self, field: str) -> bool:
        return self._confirm(f"is missing required {field}; confirm it is present in the final description.")

    def _confirm(self, message: str) -> bool:
        """Fail a check that requires human confirmation in attended mode."""
        logger.info(f"{self.tracker}: [bold yellow]{message}[/bold yellow]")
        return False

    def _reject(self, message: str) -> NoReturn:
        """Fail a hard tracker rule that cannot be overridden in attended mode."""
        raise TrackerRuleError(message)

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        _ = meta
        return {"mod_queue_opt_in": "1"}

    async def get_payload_specs(self, meta: Meta) -> dict[str, payload_preview.Spec]:
        specs = await super().get_payload_specs(meta)
        specs["name"] = payload_preview.readonly("Original release name")
        specs["mod_queue_opt_in"] = payload_preview.readonly("Moderation queue")
        return specs

    async def process_response_data(self, response_data: dict[str, Any]) -> str:
        if response_data.get("success") is True:
            logger.info(
                f"{self.tracker}: Seed for at least 168 hours total or until the torrent reaches 10 seeders or snatches. "
                "Please continue seeding if you are the only remaining seeder."
            )
        return await super().process_response_data(response_data)

    @classmethod
    def _original_name(cls, meta: Meta) -> str:
        if meta.scene_name:
            return meta.scene_name.strip()
        if meta.path:
            source = Path(meta.path)
            if meta.category in _VIDEO_CATEGORIES and not (meta.tv_pack or meta.is_disc) and len(meta.filelist) == 1:
                return Path(meta.filelist[0]).stem
            if not meta.isdir and (source.suffix.casefold() in VIDEO_EXTENSIONS | {".iso", ".rar"} or source.is_file()):
                return source.stem
            return source.name
        name = str(meta.basename_no_ext or meta.name or "").strip()
        # Metadata-only previews and both validation stages must agree on the same title.
        if not name and meta.category == "MUSIC" and (meta.music_release or meta.artist):
            return cls._music_name(meta)
        if not name and meta.category == "BOOK" and meta.title:
            return cls._book_name(meta)
        return name

    async def get_name(self, meta: Meta) -> dict[str, str]:
        return {"name": self._original_name(meta)}

    def validate_upload_payload(self, meta: Meta, data: dict[str, str], torrent_bytes: bytes) -> str | None:
        category = self._category(meta)
        if meta.pre_release:
            return "Prerelease content is prohibited."
        if data.get("name") != self._original_name(meta) or not data.get("name"):
            return "The submitted title must match the original release name."
        if data.get("mod_queue_opt_in") != "1":
            return "DarkPeers uploads must enter the moderation queue."
        if category not in _CATEGORY_IDS or data.get("category_id") != _CATEGORY_IDS[category]:
            return "The submitted category does not match the prepared release."
        expected_type = self._type_id(meta)
        if expected_type == "0" or data.get("type_id") != expected_type:
            return "The submitted category or release type does not match a supported DarkPeers classification."

        try:
            files = [Path(str(file)) for file in Torrent.read_stream(torrent_bytes).files]
        except TorfError, ValueError:
            return "Could not validate the torrent's file list."
        if not files:
            return "The torrent does not contain any files."
        if category in _SOFTWARE_CATEGORIES:
            return self._software_file_error(meta, files)
        if any(self._is_archive(path) for path in files):
            return "Archives are only allowed for Games and Software."
        if category in _VIDEO_CATEGORIES:
            return self._video_payload_error(meta, data, files)
        return None

    def _video_payload_error(self, meta: Meta, data: dict[str, str], files: Sequence[Path]) -> str | None:
        if meta.hardcoded_subs:
            return "Movies and TV releases with hardcoded subtitles are prohibited."
        disc_type = str(meta.is_disc or "").strip().upper()
        if disc_type:
            allowed = _VIDEO_DISC_FOLDERS.get(disc_type)
            if allowed is None:
                return "Movies and TV disc uploads must use an extracted BDMV, DVD, or HD-DVD structure rather than a raw disc image."
            if any(not allowed.intersection(part.upper() for part in file.parts[:-1]) for file in files):
                return "The torrent includes files outside the original video disc structure."
        elif any(file.suffix.casefold() not in VIDEO_EXTENSIONS for file in files):
            return "Movies and TV torrents may only contain video files. Submit subtitles and NFOs separately."
        elif meta.category == "TV":
            prepared = sorted(Path(file).name for file in meta.filelist)
            if sorted(file.name for file in files) != prepared:
                return "The torrent's TV files differ from the release checked for episode or season coverage."

        builder = DescriptionBuilder(self.tracker, self.config)
        screenshots = self._screenshots(meta, builder)
        description = data.get("description", "")
        gallery = self._gallery(screenshots)
        gallery_matches = re.findall(rf"(?:^|\r?\n)[ \t]*{re.escape(gallery)}[ \t]*(?=\r?\n|$)", description)
        if (
            len(screenshots) not in _SCREENSHOT_COUNT
            or len(gallery_matches) != 1
            or gallery.casefold().count(f"[img={_SCREENSHOT_WIDTH}]") != len(screenshots)
            or len(re.findall(r"\[img\b", gallery, re.IGNORECASE)) != len(screenshots)
            or any(description.count(screenshot) != 1 for screenshot in screenshots)
        ):
            return "Movies and TV uploads require 3-6 distinct screenshots at 350 px."
        return None

    @classmethod
    def _release_field(cls, release: dict[str, Any], name: str, default: object = "") -> object:
        """Read a value from the serialized music release model."""
        fields = release.get("fields")
        if not _is_str_dict(fields):
            return default
        value = fields.get(name)
        if not _is_str_dict(value):
            return default
        val = value.get("value")
        return default if val is None else val

    @classmethod
    def _music_name(cls, meta: Meta) -> str:
        """Format music as ``Artist - Album (Year) - Format`` for DarkPeers."""
        release = meta.music_release if _is_str_dict(meta.music_release) else {}
        artist = str(cls._release_field(release, "artist", meta.artist or "")).strip()
        album = str(cls._release_field(release, "album", meta.title or "")).strip()
        year = str(cls._release_field(release, "release_year", cls._release_field(release, "year", meta.year or ""))).strip()
        media = str(cls._release_field(release, "media", meta.source or "")).strip()
        raw_tracks = release.get("tracks")
        tracks = raw_tracks if _is_obj_list(raw_tracks) else []
        first_track = tracks[0] if tracks and _is_str_dict(tracks[0]) else {}
        codec = str(first_track.get("codec") or first_track.get("format") or meta.format or meta.type or "").upper().strip()

        format_parts = [media, codec]
        if codec in {"FLAC", "ALAC", "PCM"}:
            depth: object = first_track.get("bit_depth") or cls._release_field(release, "nfo_bit_depth")
            rate: object = first_track.get("sample_rate") or cls._release_field(release, "nfo_sample_rate")
            if depth is not None and rate is not None:
                with suppress(TypeError, ValueError):
                    format_parts.append(f"{int(float(str(depth)))}-{int(float(str(rate))) / 1000:g}")
        elif codec in {"MP3", "AAC", "OPUS", "VORBIS"}:
            bitrate: object = first_track.get("bitrate") or meta.audio_bitrate
            if bitrate is not None:
                with suppress(TypeError, ValueError):
                    b = int(float(str(bitrate)))
                    bitrate_kbps = b // 1000 if b >= 1000 else b
                    format_parts.append(str(bitrate_kbps))
            bitrate_mode = str(first_track.get("bitrate_mode") or "").upper().strip()
            if bitrate_mode:
                format_parts.append(bitrate_mode)

        format_name = " ".join(part for part in format_parts if part)
        title = " - ".join(part for part in (artist, album) if part)
        if year:
            title = f"{title} ({year})" if title else f"({year})"
        return f"{title} - {format_name}" if format_name else title

    @staticmethod
    def _book_name(meta: Meta) -> str:
        """Format eBooks and audiobooks according to DarkPeers' book rules."""
        # Publisher is a description field, never a substitute for the author.
        author = str(meta.author or meta.book_author or "").strip()
        title = str(meta.title or "").strip()
        year = str(meta.year or "").strip()
        edition = str(meta.manual_edition or meta.edition or "").strip()
        format_name = DarkPeers._book_format(meta)
        identifier = DarkPeers._book_identifier(meta)

        parts = [part for part in (author, "-" if author and title else "", title, year) if part]
        if not meta.audiobook and edition and not re.search(r"\b(?:1st|first)\b", edition, re.IGNORECASE):
            parts.append(edition)
        if format_name:
            parts.append(format_name)

        if meta.audiobook:
            if format_name in {"MP3", "AAC", "OPUS", "VORBIS"} and meta.audiobook_bitrate:
                parts.append(str(meta.audiobook_bitrate))
            if identifier:
                parts.append(identifier)
            base_name = " ".join(parts)
            tag = str(meta.tag or "").strip()
            if tag:
                return f"{base_name}{tag if tag.startswith('-') else f'-{tag}'}"
            return base_name

        if identifier:
            parts.append(identifier)
        source = str(meta.manual_source or meta.source or "").upper().strip()
        if source == "RETAIL":
            parts.append("Retail")
        if source == "SCAN":
            parts.append("Scan")
        if meta.ocr:
            parts.append("OCR")
        return " ".join(parts)

    async def get_category_id(self, meta: Meta, category: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        if mapping_only:
            return _CATEGORY_IDS.copy()
        if reverse:
            return {value: key for key, value in _CATEGORY_IDS.items()}
        return {"category_id": _CATEGORY_IDS.get(category or self._category(meta), "0")}

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        if mapping_only:
            return _TYPE_IDS.copy()
        if reverse:
            return {value: key for key, value in _TYPE_IDS.items()}
        return {"type_id": self._type_id(meta, type)}

    def _type_id(self, meta: Meta, requested_type: str = "") -> str:
        meta_type = "" if not meta.type else meta.type.upper()

        # Book
        if meta.category == "BOOK":
            if requested_type:
                t_upper = requested_type.upper()
                if t_upper in ("CBR", "CBZ"):
                    t_upper = "COMIC"
                elif t_upper in (
                    "EPUB",
                    "PDF",
                    "MOBI",
                    "AZW",
                    "AZW3",
                    "KFX",
                    "FB2",
                    "HTML",
                    "HTM",
                    "CHM",
                    "DJVU",
                    "DOC",
                    "DOCX",
                    "LIT",
                    "PDB",
                    "TXT",
                    "RTF",
                ):
                    t_upper = "EBOOK"
                elif t_upper in ("MP3", "M4B", "FLAC", "AAC", "M4A", "OGG", "WAV", "OPUS", "ALAC", "VORBIS", "PCM"):
                    t_upper = "AUDIOBOOK"
                return _TYPE_IDS.get(t_upper, "0")
            if meta.audiobook:
                meta_type = "AUDIOBOOK"
            elif meta.comic or meta_type in ("CBR", "CBZ"):
                meta_type = "COMIC"
            else:
                meta_type = "EBOOK"

        if self._category(meta) in _SOFTWARE_CATEGORIES:
            meta_type = "CONSOLE" if meta.console_game else (meta.platform or "").upper()

        if meta.category == "MUSIC":
            meta_type = meta.format.upper()

        return _TYPE_IDS.get(meta_type, "0")
