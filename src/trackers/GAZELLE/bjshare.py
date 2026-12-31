# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import platform
import re
import sys
import time
import unicodedata
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar, cast
from urllib.parse import urlparse

import aiofiles
import cli_ui
import httpx
import langcodes
import pycountry
from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString
from langcodes.tag_parser import LanguageTagError
from PIL import Image
from unidecode import unidecode

from src import language_names, payload_preview, webui_events
from src.bbcode import BBCODE
from src.book_extractors import normalize_book_title_separators
from src.console import logger, prompt_in_thread
from src.cookie_auth import CookieAuthUploader, CookieValidator
from src.get_desc import DescriptionBuilder
from src.languages import languages_manager
from src.manual_input import Question, ask, is_interactive, prompt_session
from src.manual_questions import game_platform, game_subcategory
from src.meta import Meta
from src.screenshot_manifest import files as manifest_files
from src.slot_rules.trackers.bjshare import INTERNAL_UPLOAD_KEY
from src.stats import record_event_async
from src.takescreens import is_xxx_contact_sheet
from src.tmdb import TmdbManager
from src.tracker_images import get_tracker_image_collection
from src.trackers.common import Common

Config = dict[str, Any]


def _validate_year(year: str) -> str | None:
    return None if year.isdigit() and len(year) == 4 else "Digite um ano com 4 dígitos, ex.: 2024."


_HREF_REDIRECTOR = "https://href.li/?"
_SPAN_STYLES = (
    (re.compile(r"font-style:\s*italic", re.IGNORECASE), "i"),
    (re.compile(r"text-decoration:\s*underline", re.IGNORECASE), "u"),
    (re.compile(r"text-decoration:\s*line-through", re.IGNORECASE), "s"),
)


def _bbcode_from_html(node: Any) -> str:
    """Convert BJ-Share's rendered description HTML back to the BBCode it came from."""
    if isinstance(node, NavigableString):
        # Gazelle renders every newline as "<br />\n", so source newlines are only layout.
        return str(node).replace("\r", "").replace("\n", "")
    if not isinstance(node, Tag):
        return ""

    name = node.name
    classes_raw = node.get("class")
    classes: list[str] = [classes_raw] if isinstance(classes_raw, str) else list(classes_raw) if classes_raw else []
    style = str(node.get("style") or "")
    if name in ("script", "style", "iframe", "input", "textarea"):
        return ""
    if name == "br":
        # A malformed "<br" on the site makes html.parser nest the rest of the block inside it.
        return "\n" + "".join(_bbcode_from_html(child) for child in node.children)
    if name == "img":
        src = str(node.get("src") or "")
        return f"[img]{src}[/img]" if src.startswith(("http://", "https://")) else ""

    href = str(node.get("href") or "") if name == "a" else ""
    if name == "a" and href.startswith("javascript"):
        # The [Mostrar]/[Esconder] toggle of a hidden block.
        return ""

    inner = "".join(_bbcode_from_html(child) for child in node.children)
    tags: list[tuple[str, str]] = []
    if name in ("strong", "b"):
        tags.append(("b", ""))
    elif name in ("em", "i"):
        tags.append(("i", ""))
    elif name == "u":
        tags.append(("u", ""))
    elif name in ("s", "strike", "del"):
        tags.append(("s", ""))
    elif name in ("pre", "code"):
        tags.append(("code", ""))
    elif name == "blockquote":
        tags.append(("spoiler" if "spoiler" in classes else "quote", ""))
    elif name in ("table", "tr", "td"):
        tags.append((name, ""))
    elif name in ("ul", "ol"):
        tags.append(("list", ""))
    elif name == "li":
        return f"[*]{inner}\n"
    elif name == "a":
        url = href.removeprefix(_HREF_REDIRECTOR)
        if url.startswith(("http://", "https://")):
            tags.append(("url", f"={url}"))
    elif name == "span":
        for size_class in classes:
            size_match = re.fullmatch(r"size(\d+)", str(size_class))
            if size_match:
                tags.append(("size", f"={size_match.group(1)}"))
        tags.extend((tag, "") for pattern, tag in _SPAN_STYLES if pattern.search(style))
        color_match = re.search(r"(?<![-\w])color:\s*([#\w]+)", style, re.IGNORECASE)
        if color_match:
            tags.append(("color", f"={color_match.group(1)}"))
    elif name in ("div", "p"):
        align_match = re.search(r"text-align:\s*(center|right)", style, re.IGNORECASE)
        if align_match:
            tags.append((align_match.group(1).lower(), ""))
        elif "center" in classes:
            tags.append(("center", ""))
        elif inner and not inner.endswith("\n"):
            inner += "\n"

    for tag, value in reversed(tags):
        inner = f"[{tag}{value}]{inner}[/{tag}]"
    return inner


class BJShare:
    """
    BJ-Share is a BRAZILIAN Private Torrent Tracker for MOVIES / TV / GENERAL
    """

    auth_type = "cookies"
    tracker = "BJSHARE"
    display_name = "BJ-Share"
    banned_groups: tuple[str, ...] = ()
    source_flag = "BJ"
    base_url = "https://bj-share.info"
    auth_token = None
    # Set while building the Web UI preview: nothing is hosted or sent to the site.
    preview_only = False
    # Options of the upload form's drop-downs, shared with the Web UI preview.
    LANGUAGES: ClassVar[frozenset[str]] = frozenset(
        {
            "Alemão",
            "Árabe",
            "Argelino",
            "Búlgaro",
            "Cantonês",
            "Chinês",
            "Coreano",
            "Croata",
            "Dinamarquês",
            "Egípcio",
            "Espanhol",
            "Estoniano",
            "Filipino",
            "Finlandês",
            "Francês",
            "Grego",
            "Hebraico",
            "Hindi",
            "Holandês",
            "Húngaro",
            "Indonésio",
            "Inglês",
            "Islandês",
            "Italiano",
            "Japonês",
            "Macedônio",
            "Malaio",
            "Marati",
            "Nigeriano",
            "Norueguês",
            "Persa",
            "Polaco",
            "Polonês",
            "Português",
            "Português (pt)",
            "Romeno",
            "Russo",
            "Sueco",
            "Tailandês",
            "Tamil",
            "Tcheco",
            "Telugo",
            "Turco",
            "Ucraniano",
            "Urdu",
            "Vietnamita",
            "Zulu",
            "Outro",
        }
    )
    VIDEO_CODECS: ClassVar[dict[str, str]] = {
        "x265": "x265",
        "h.265": "H.265",
        "x264": "x264",
        "h.264": "H.264",
        "av1": "AV1",
        "divx": "DivX",
        "h.263": "H.263",
        "kvcd": "KVCD",
        "mpeg-1": "MPEG-1",
        "mpeg-2": "MPEG-2",
        "realvideo": "RealVideo",
        "vc-1": "VC-1",
        "vp6": "VP6",
        "vp8": "VP8",
        "vp9": "VP9",
        "windows media video": "Windows Media Video",
        "xvid": "XviD",
        "hevc": "H.265",
        "avc": "H.264",
    }
    QUALITIES: ClassVar[dict[str, str]] = {
        "webdl": "WEB-DL",
        "webrip": "WEBRip",
        "web": "WEB",
        "remux": "Blu-ray",
        "encode": "Blu-ray",
        "bdrip": "BDRip",
        "brrip": "BRRip",
        "hdtv": "HDTV",
        "sdtv": "SDTV",
        "dvdrip": "DVDRip",
        "hd-dvd": "HD DVD",
        "dvdscr": "DVDScr",
        "hdrip": "HDRip",
        "hdtc": "HDTC",
        "pdtv": "PDTV",
        "tc": "TC",
        "uhdtv": "UHDTV",
        "vhsrip": "VHSRip",
        "tvrip": "TVRip",
    }
    PLATFORMS: ClassVar[dict[str, str]] = {
        "3DS": "13",
        "MOBILE": "2",
        "DS": "12",
        "NDS": "12",
        "EMULATOR": "1",
        "PC": "3",
        "MAC": "3",
        "LINUX": "3",
        "PSVITA": "15",
        "PS1": "4",
        "PS2": "5",
        "PS3": "6",
        "PS4": "7",
        "PS5": "18",
        "PSP": "14",
        "SWITCH": "16",
        # No dedicated Switch 2 option yet.
        "SWITCH2": "16",
        "WII": "8",
        "WIIU": "9",
        "XBOX": "17",
        "XONE": "17",
        "X360": "10",
        "XSX": "17",
    }
    # Detection order of the audio codecs; every value is an option of the upload form.
    AUDIO_CODECS: ClassVar[tuple[str, ...]] = (
        "DTS:X",
        "TrueHD",
        "DTS-HD",
        "LPCM",
        "PCM",
        "FLAC",
        "DTS",
        "E-AC-3",
        "AC3",
        "AAC",
        "Opus",
        "Vorbis",
        "MP3",
        "MP2",
    )
    # The rest of the form's audio codec options, offered by the Web UI preview.
    OTHER_AUDIO_CODECS: ClassVar[tuple[str, ...]] = ("AC3/AAC", "AC3/DTS", "AC3/E-AC-3", "Cook", "MP1", "RealAudio", "Windows Media Audio")
    # The form's "Data de Lançamento" uses English month abbreviations, like "14 Oct 1994".
    MONTHS: ClassVar[tuple[str, ...]] = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    AUDIOBOOK_BITRATES: ClassVar[tuple[int, ...]] = (64, 128, 192, 256, 320)

    torrent_url = f"{base_url}/torrents.php?torrentid="
    torrent_download_url = f"{base_url}/torrents.php?action=download&id="
    requests_url = f"{base_url}/requests.php?"
    supported_categories = ("TV", "MOVIE", "BOOK", "GAME", "XXX")
    tracker_urls = ("tracker.bj-share.info",)
    allows_bloated_audio = True
    secret_token: str = ""
    already_has_the_info: bool = False
    database_title: str = ""
    database_identifier: str = ""
    database_overview: str = ""
    database_creator: str = ""
    database_cast: str = ""
    tmdb_localization_requirements: ClassVar = {
        "pt-BR": {
            "main": "credits,videos,content_ratings",
            "episode": "",
        }
    }
    file_extensions: ClassVar = {
        "mkv",
        "mp4",
        "avi",
        "ts",
        "m2ts",
        "wmv",
        "mov",
        "flv",
        "webm",
        "mpg",
        "mpeg",
        "vob",
        "divx",
        "xvid",
        "mp3",
        "m4b",
        "flac",
        "aac",
        "m4a",
        "ogg",
        "wav",
        "opus",
        "wma",
        "ape",
        "cue",
        "m3u",
        "epub",
        "pdf",
        "mobi",
        "azw3",
        "kfx",
        "cbz",
        "cbr",
        "cbt",
        "fb2",
        "ibooks",
        "djvu",
        "txt",
        "html",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "ppt",
        "pptx",
        "zip",
        "rar",
        "7z",
        "tar",
        "gz",
        "bz2",
        "iso",
        "dmg",
        "pkg",
        "exe",
        "bin",
        "msi",
        "apk",
        "srt",
        "ass",
        "vtt",
        "sub",
        "idx",
    }

    def has_extension(self, name: str) -> bool:
        ext = Path(name).suffix
        return ext.lower().lstrip(".") in self.file_extensions

    def __init__(self, config: Config):
        self.config = config
        self.main_tmdb_data: dict[str, Any] = {}
        self.episode_tmdb_data: dict[str, Any] = {}
        self.tmdb_manager = TmdbManager(config)
        self.common = Common(config)
        self.cookie_validator = CookieValidator(config)
        self.cookie_auth_uploader = CookieAuthUploader(config)
        self.session = httpx.AsyncClient(headers={"User-Agent": f"Upload-Assistant ({platform.system()} {platform.release()})"}, timeout=60.0)
        self.semaphore = asyncio.Semaphore(1)

    async def get_additional_checks(self, meta: Meta) -> bool:
        if meta.category == "BOOK":
            if meta.book_language_iso != "por":
                logger.info(f"{self.tracker}: [red]Only books in Portuguese are allowed.[/red]")
                return False
            return True

        try:
            xxx_screens = max(0, int(self.config.get("DEFAULT", {}).get("xxx_single_file_screens", 0) or 0))
        except TypeError, ValueError:
            xxx_screens = 0
        if meta.category == "XXX" and len(meta.filelist) < 2 and xxx_screens < 1:
            logger.info(
                f"{self.tracker}: [red]XXX uploads require at least 2 screenshots. This upload contains a single file, and 'xxx_single_file_screens' is not configured above 0; the upload may fail.[/red]"
            )

        if meta.category == "GAME":
            pc_platforms = {"PC", "MAC", "LINUX"}
            platform = meta.platform.upper().strip()
            if platform in pc_platforms:
                builder = DescriptionBuilder(self.tracker, self.config, "pt-BR")
                has_install_notes = await builder.get_user_description(meta)
                if not has_install_notes:
                    logger.info(
                        f"{self.tracker}: [red]Installation notes are required for PC game uploads. "
                        "Please provide them using [bold]-df[/bold] (path/to/file.txt) or [bold]-pb[/bold] (link to raw text).[/red]"
                    )
                    return False

            if meta.scene and meta.container in ("rar", "zip", "7z", "tar", "gz"):
                logger.info(f"{self.tracker}: [red]Skipping upload: Scene games must be unpacked (Rule 5.4.1.1).[/red]")
                return False

            return True

        if not bool(meta.subtitle_files):
            return await self.common.check_language_requirements(meta, self.tracker, languages_to_check=["portuguese", "português"], check_audio=True, check_subtitle=True)

        return True

    async def validate_credentials(self, meta: Meta) -> bool:
        cookie_jar = await self.cookie_validator.load_session_cookies(meta, self.tracker)
        if cookie_jar:
            self.session.cookies = cookie_jar
            return True

        return False

    async def load_localized_data(self, meta: Meta) -> None:
        if meta.category in ("MOVIE", "TV"):
            ptbr_data = meta.tmdb_localized_data.get("pt-BR")
            if not ptbr_data or not ptbr_data.get("main"):
                raise RuntimeError(f"{self.tracker}: Missing TMDB localized data (pt-BR).")

            self.main_tmdb_data = ptbr_data["main"]
            self.episode_tmdb_data = ptbr_data.get("episode") or {}
            meta.episode_tmdb_data = self.episode_tmdb_data

    def get_container(self, meta: Meta) -> str:
        container: str = meta.container
        category = meta.category

        if category in ("MOVIE", "TV", "XXX"):
            if container in ["mkv", "mp4", "avi", "iso", "vob", "m2ts", "ts"]:
                return container.upper()
            return "Outro"

        if category == "BOOK":
            if meta.audiobook:
                if container in ["aac", "ac3", "dff", "dsf", "flac", "m4a", "m4b", "mp3", "ogg", "wav", "wma"]:
                    return container.upper()
                return "Outro"
            if container == "pdf":
                return "PDF"
            if container == "epub":
                return "ePub"

        return ""

    def get_type(self, meta: Meta) -> int:
        anime = 13
        audiobook = 10
        comic = 11
        ebook = 9
        game = 3
        magazine = 8
        manga = 4
        movie = 0
        newspaper = 23
        tv = 1

        category = meta.category
        if meta.anime:
            return anime

        if category == "BOOK":
            if meta.audiobook:
                return audiobook
            if meta.manga:
                return manga
            if meta.comic:
                return comic

            if meta.newspaper:
                return newspaper
            if meta.magazine:
                return magazine
            return ebook

        category_map = {"TV": tv, "MOVIE": movie, "GAME": game, "XXX": movie}

        return category_map.get(category, 0)

    @staticmethod
    def _portuguese_origin(countries: set[str]) -> str | None:
        """Read Brazil/Portugal from one source's countries: "BR", "PT", "BOTH" or None."""
        has_brazil = "BR" in countries
        has_portugal = "PT" in countries
        if has_brazil and has_portugal:
            return "BOTH"
        if has_brazil:
            return "BR"
        if has_portugal:
            return "PT"
        return None

    def get_portuguese_origin(self, meta: Meta) -> str | None:
        """Decide whether a Portuguese-language title is Brazilian ("BR") or Portuguese ("PT").

        IMDb and TMDb countries of origin decide when they agree. When they disagree, or a
        source lists both countries, an audio track tagged only pt-BR or only pt-PT breaks
        the tie; without one, IMDb wins.
        """
        imdb_names = str(dict(meta.imdb_info or {}).get("country_list") or "").split(",")
        imdb = self._portuguese_origin({{"Brazil": "BR", "Portugal": "PT"}.get(name.strip(), "") for name in imdb_names})
        tmdb_countries = cast(list[Any], self.main_tmdb_data.get("origin_country") or [])
        tmdb = self._portuguese_origin({str(code).upper() for code in tmdb_countries})

        sources = {origin for origin in (imdb, tmdb) if origin}
        if sources in ({"BR"}, {"PT"}):
            return sources.pop()

        audio = {"pt-BR": "BR", "pt-PT": "PT"}.get(languages_manager.explicit_portuguese_audio_variant(meta) or "")
        if audio:
            return audio
        return next((origin for origin in (imdb, tmdb) if origin in ("BR", "PT")), None)

    def get_languages(self, meta: Meta) -> str:
        lang_code = self.main_tmdb_data.get("original_language")

        if not lang_code:
            return "Outro"

        language_name = None

        if lang_code == "pt":
            language_name = "Português (pt)" if self.get_portuguese_origin(meta) == "PT" else "Português"
        else:
            try:
                language_name = language_names.display_name(langcodes.Language.make(lang_code), "pt").capitalize()
            except LanguageTagError:
                language_name = lang_code

        if language_name in self.LANGUAGES:
            return language_name
        return "Outro"

    async def get_game_platform(self, meta: Meta) -> str:
        """Map meta.platform to BJSHARE platform ID for the Jogos category."""
        platform_map = self.PLATFORMS

        platform = await game_platform(meta, tracker=self.tracker, supported=platform_map, default="PC")
        return platform_map.get(platform, "3")

    def get_game_language(self, meta: Meta) -> str:
        """Map game languages from IGDB/Steam to BJSHARE idioma field.

        Logic (similar to CBR.py get_name):
        - If Portuguese is present AND there are other languages → "Multilinguagem"
        - If only one language → map to BJSHARE name
        - If multiple languages without Portuguese → use the first match from BJSHARE list
        - Fallback → "Outro"
        """
        language_map: dict[str, str] = {
            "german": "Alemão",
            "spanish": "Espanhol",
            "french": "Francês",
            "english": "Inglês",
            "japanese": "Japonês",
            "portuguese": "Português",
            "russian": "Russo",
        }

        languages = meta.languages
        if not languages:
            return "Outro"

        # Get unique language names (keys of the languages dict from IGDB)
        lang_names: list[str] = list(languages.keys()) if isinstance(languages, dict) else []
        if not lang_names:
            return "Outro"

        lang_names_lower = [ln.lower() for ln in lang_names]

        has_portuguese = any("portuguese" in ln or "português" in ln for ln in lang_names_lower)

        if has_portuguese and len(lang_names) > 1:
            return "Multilinguagem"

        if len(lang_names) == 1:
            for key, bjs_value in language_map.items():
                if key in lang_names_lower[0]:
                    return bjs_value
            return "Outro"

        # Multiple languages, no Portuguese → try to find first matching BJSHARE language
        for ln in lang_names_lower:
            for key, bjs_value in language_map.items():
                if key in ln:
                    return bjs_value

        return "Outro"

    async def get_game_subcategory(self, meta: Meta) -> str:
        """Get the game subcategory for BJSHARE."""
        subcategory = await game_subcategory(meta, tracker=self.tracker)
        subcategory_values = {"full_game": "1", "full_game_dlc": "2", "dlc": "3", "update": "4"}
        return subcategory_values.get(subcategory, "1")

    def get_sistema(self, meta: Meta) -> str:
        available_platforms = meta.available_platforms
        amount_available_platforms = len(available_platforms)
        if amount_available_platforms > 0:
            if amount_available_platforms > 1:
                return "Multiplataforma"
            if amount_available_platforms == 1:
                platform = available_platforms[0].lower()
                if "pc" in platform or "windows" in platform:
                    return "Windows"
                if "mac" in platform:
                    return "Mac"
                if "linux" in platform:
                    return "Linux"
        return ""

    @staticmethod
    def _mediainfo_tracks(meta: Meta, track_type: str) -> list[dict[str, Any]]:
        mediainfo = getattr(meta, "mediainfo", None)
        media = cast(dict[str, Any], mediainfo).get("media") if isinstance(mediainfo, dict) else None
        tracks = cast(dict[str, Any], media).get("track") if isinstance(media, dict) else None
        if not isinstance(tracks, list):
            return []
        return [track for track in cast(list[dict[str, Any]], tracks) if isinstance(track, dict) and track.get("@type") == track_type]

    async def get_audio(self, meta: Meta) -> str:
        # A file whose MediaInfo lists a video track but no audio track has no sound at all.
        if not getattr(meta, "is_disc", "") and self._mediainfo_tracks(meta, "Video") and not self._mediainfo_tracks(meta, "Audio"):
            return "Sem Áudio"

        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)

        audio_languages = set(meta.audio_languages) if meta.audio_languages is not None else ""

        portuguese_languages = ["Portuguese", "Português", "pt"]

        has_pt_audio = any(lang in portuguese_languages for lang in audio_languages)

        original_lang = str(meta.original_language).lower()
        is_original_pt = original_lang in portuguese_languages

        if has_pt_audio:
            if is_original_pt:
                if languages_manager.has_explicit_european_portuguese_audio(meta):
                    return "Outro"
                return "Nacional"
            if len(audio_languages) > 1:
                return "Dual Áudio"
            return "Dublado"

        return "Legendado"

    async def get_subtitle(self, meta: Meta) -> str:
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        found_language_strings = meta.subtitle_languages or []
        if isinstance(found_language_strings, str):
            found_language_strings = [found_language_strings]
        # A typed hardcoded-subtitle language arrives as written, e.g. "portuguese" or "pt-BR".
        portuguese_names = {"portuguese", "português", "portugues", "pt", "pt-br"}
        has_portuguese = any(str(lang).strip().casefold() in portuguese_names for lang in found_language_strings)

        subtitle_type = "Nenhuma"

        if has_portuguese:
            subtitle_type = "Embutida"
            if meta.hardcoded_subs:
                subtitle_type = "Queimada no vídeo"
        elif self.has_portuguese_subtitle_file(meta):
            # The site's rules ask for the PT-BR subtitle as a file beside the video.
            subtitle_type = "Arquivos Separados"

        return subtitle_type

    @staticmethod
    def has_portuguese_subtitle_file(meta: Meta) -> bool:
        """Whether an external subtitle file is marked as Brazilian Portuguese by its name, like "Movie.pt-BR.srt"."""
        portuguese_tags = {"pt", "ptbr", "pt-br", "pob", "por", "br", "portuguese", "portugues", "brazilian"}
        video_stem = Path(meta.filelist[0]).stem.casefold() if meta.filelist else ""
        for subtitle in meta.subtitle_files:
            name = Path(subtitle).stem.casefold()
            # Only the part after the video's own name says the language, so "Movie.BR.Remux" stays out.
            if video_stem and name.startswith(video_stem):
                name = name[len(video_stem) :]
            if re.search(r"pt[-_]pt|european", name):
                continue
            tokens = set(re.split(r"[\s._\[\]()]+", unidecode(name)))
            if tokens & portuguese_tags:
                return True
        return False

    def get_resolution(self, meta: Meta) -> tuple[str, str]:
        width, height = "0", "0"

        if meta.is_disc == "BDMV":
            resolution_str = meta.resolution
            try:
                height_num = int(resolution_str.lower().replace("p", "").replace("i", ""))
                height = str(height_num)

                width_num = round((16 / 9) * height_num)
                width = str(width_num)
            except ValueError, TypeError:
                pass

        else:
            video_mi = meta.mediainfo["media"]["track"][1]
            width = video_mi["Width"]
            height = video_mi["Height"]

        return width, height

    def get_video_codec(self, meta: Meta) -> str:
        codec_map = self.VIDEO_CODECS

        video_encode = meta.video_encode.lower()
        video_codec = meta.video_codec

        search_text = f"{video_encode} {video_codec.lower()}"

        for key, value in codec_map.items():
            if key in search_text:
                return value

        return video_codec if video_codec else "Outro"

    def get_audio_codec(self, meta: Meta) -> str:
        priority_order = self.AUDIO_CODECS

        # The form has no Atmos or DTS-ES options: those are sent as E-AC-3 and DTS.
        codec_map = {
            "DTS:X": ["DTS:X", "DTS-X"],
            "TrueHD": ["TRUEHD"],
            "DTS-HD": ["DTS-HD", "DTSHD"],
            "LPCM": ["LPCM"],
            "PCM": ["PCM"],
            "FLAC": ["FLAC"],
            "DTS": ["DTS"],
            "E-AC-3": ["E-AC-3", "DD+"],
            "AC3": ["AC3", "DD"],
            "AAC": ["AAC"],
            "Opus": ["OPUS"],
            "Vorbis": ["VORBIS"],
            "MP2": ["MP2"],
            "MP3": ["MP3"],
        }

        audio_description = meta.audio

        if not audio_description or not isinstance(audio_description, str):
            return "Outro"

        audio_upper = audio_description.upper()

        for codec_name in priority_order:
            search_terms = codec_map.get(codec_name, [])

            for term in search_terms:
                if term.upper() in audio_upper:
                    return codec_name

        return "Outro"

    async def get_name(self, meta: Meta) -> str:
        """This is for the terminal display of the name only, not the actual upload name."""
        original_title, brazilian_title = self.get_titles(meta)
        if not brazilian_title:
            return original_title
        return f"{brazilian_title} [{original_title}]"

    async def get_xxx_title(self, meta: Meta) -> str:
        if meta.manual_name:
            return meta.manual_name
        if meta.publisher and meta.title:
            return f"{meta.publisher} - {meta.title}"
        title = await ask(
            meta,
            Question(
                key="bjshare.title",
                kind="text",
                prompt=f'{self.tracker}: Argumento "--name" não fornecido. Digite o título do upload',
                title="Título",
                hint='Argumento "--name" não fornecido. Digite o título do upload.',
                summary={"Tracker": self.tracker, "Release": meta.name or meta.title, "Título": ""},
                focus="Título",
                tracker=self.tracker,
            ),
        )
        return title or ""

    def get_titles(self, meta: Meta) -> tuple[str, str]:
        if meta.category == "BOOK":
            title = meta.title.strip()
            series = meta.book_series.strip()
            series_index = meta.book_series_index.strip()

            # Some older audiobook metadata uses the legacy form
            # "Book title: História N de Series".
            legacy_match = re.fullmatch(
                r"(?P<book>.+?)\s*:\s*Hist[oó]ria\s+(?P<index>\d+(?:\.\d+)?)\s+de\s+(?P<series>.+)",
                title,
                re.IGNORECASE,
            )
            if legacy_match:
                title = legacy_match.group("book").strip()
                series = legacy_match.group("series").strip()
                series_index = legacy_match.group("index")
            elif series:
                legacy_match = re.fullmatch(
                    r"Hist[oó]ria\s+(?P<index>\d+(?:\.\d+)?)\s+de\s+(?P<series>.+)",
                    title,
                    re.IGNORECASE,
                )
                if legacy_match:
                    title = series
                    series = legacy_match.group("series").strip()
                    series_index = legacy_match.group("index")

            if series:
                title = f"{series}: {title}"
            if series_index:
                normalized_index = legacy_match.group("index") if legacy_match else series_index
                # Recognize decimal legacy indices like "4.0" as integer-valued and normalize
                try:
                    float_val = float(normalized_index)
                    if float_val == int(float_val):
                        normalized_index = str(int(float_val)).zfill(2)
                    else:
                        # Non-integer decimal, preserve as-is but try zero-padding if pure integer
                        if re.fullmatch(r"\d+", normalized_index):
                            normalized_index = normalized_index.zfill(2)
                except ValueError, TypeError:
                    # Not a valid number, check if pure integer for zero-padding
                    if re.fullmatch(r"\d+", normalized_index):
                        normalized_index = normalized_index.zfill(2)
                title += f" - Vol. {normalized_index}"
            title = self.common.portuguese_title_capitalization(title)
            return normalize_book_title_separators(title), ""

        if meta.category == "GAME":
            return meta.title, ""

        if meta.category in ("TV", "MOVIE"):
            original_title = meta.imdb_info.get("title") or meta.title
            brazilian_title = ""

            if BJShare.database_title:
                original_title = BJShare.database_title
            elif meta.anime:
                # Anime groups read "English/Romaji", like "Attack on Titan/Shingeki no Kyojin".
                romaji = re.sub(r"^AKA\s+", "", meta.aka.strip(), flags=re.IGNORECASE)
                letters = [char for char in romaji if char.isalpha()]
                is_latin = bool(letters) and all("LATIN" in unicodedata.name(char, "") for char in letters)
                if is_latin and romaji.casefold() not in original_title.casefold():
                    original_title = f"{original_title}/{romaji}"

            main_tmdb_data = dict(meta.tmdb_localized_data.get("pt-BR", {}).get("main")) or {}
            tmdb_title = main_tmdb_data.get("name") or main_tmdb_data.get("title")

            original_titles_to_compare = (
                meta.title,
                meta.imdb_info.get("title"),
                main_tmdb_data.get("original_name"),
                main_tmdb_data.get("original_title"),
            )

            if tmdb_title and (tmdb_title not in original_titles_to_compare):
                brazilian_title = tmdb_title

            return original_title, brazilian_title

        return "", ""

    async def build_description(self, meta: Meta) -> str:
        if self.preview_only:
            return payload_preview.Later(payload_preview.DESCRIPTION_NOTE)
        builder = DescriptionBuilder(self.tracker, self.config, "pt-BR")
        meta.episode_tmdb_data = self.episode_tmdb_data
        signature = f"[align=right][url=https://github.com/wastaken7/Upload-Assistant][size=1]{meta.ua_signature}[/size][/url][/align]"
        sheet_links = self.get_animated_sheet_links(meta)

        description = await builder.general_description_generator(
            meta,
            menu_screenshots=False,
            nfo=False,
            screenshots=False,
            # The animated sheets go above the signature, so it is added below.
            ua_signature=not sheet_links,
            signature=signature,
        )
        if not sheet_links:
            return description
        images = "\n".join(f"[img]{link}[/img]" for link in sheet_links)
        sheets = f"[align=center]{images}[/align]"
        description = "\n".join(part for part in (description, sheets, signature) if part.strip())
        if meta.debug:
            # The generator saved the description before the sheets and signature were added.
            async with aiofiles.open(Path(meta.base_dir) / "tmp" / meta.uuid / f"[{self.tracker}]DESCRIPTION.txt", "w", encoding="utf-8") as description_file:
                await description_file.write(description)
        return description

    def get_animated_sheet_links(self, meta: Meta) -> list[str]:
        """Return the hosted links of animated XXX contact sheets.

        BJ-Share's own image host only keeps a PNG frame of an animated WebP,
        so the description links the animation from the app's image host.
        """
        if meta.category != "XXX":
            return []
        sheets = [
            path for path in manifest_files(meta.base_dir, meta.uuid, "main") if path.suffix.casefold() == ".webp" and is_xxx_contact_sheet(meta.base_dir, meta.uuid, path)
        ]
        if not sheets:
            return []

        hosted: dict[str, str] = {}
        for image in get_tracker_image_collection(meta, self.tracker, "screenshots"):
            raw_url = str(image.get("raw_url") or "")
            # Hosting records the screenshot it uploaded under one of these keys.
            source = str(image.get("source_file") or "") or Path(str(image.get("local_file_path") or "")).name
            if raw_url.startswith("http") and source:
                hosted.setdefault(source, raw_url)

        links = [hosted[path.name] for path in sheets if path.name in hosted]
        if len(links) < len(sheets):
            logger.warning(
                f"{self.tracker}: [yellow]{len(sheets) - len(links)} animated contact sheet(s) were not uploaded to an image host, "
                "so their animation is not linked in the description.[/yellow]"
            )
        return links

    def get_trailer(self, meta: Meta) -> str:
        video_results: list[dict[str, Any]] = dict(self.main_tmdb_data.get("videos", {})).get("results", [])
        youtube_code = video_results[-1].get("key", "") if video_results else ""
        return f"http://www.youtube.com/watch?v={youtube_code}" if youtube_code else meta.youtube or ""

    def get_rating(self) -> str:
        ratings: list[dict[str, Any]] = dict(self.main_tmdb_data.get("content_ratings", {})).get("results", [])

        if not ratings:
            return ""

        valid_br_ratings = {"L", "10", "12", "14", "16", "18"}

        br_rating = ""
        us_rating = ""

        for item in ratings:
            if item.get("iso_3166_1") == "BR" and item.get("rating") in valid_br_ratings:
                br_rating = item["rating"]
                br_rating = "Livre" if br_rating == "L" else f"{br_rating} anos"
                break

            # Use US rating as fallback
            if item.get("iso_3166_1") == "US" and not us_rating:
                us_rating = item.get("rating", "")

        return br_rating or us_rating or ""

    def get_database_title(self, soup: BeautifulSoup) -> str:
        """
        Extracts the original title to ensure consistency with the BJSHARE database.
        Since BJSHARE treats different titles as unique entries regardless of IMDb parity,
        this value is used to match existing records.
        """
        original_title = ""
        info_boxes = soup.find_all("div", class_="box")
        target_box = None

        for box in info_boxes:
            header_div = box.find("div", class_="head")
            if header_div and "Informações" in header_div.get_text():
                target_box = box
                break

        if target_box:
            rows = target_box.find_all("tr")
            for row in rows:
                cells = row.find_all("td")
                if len(cells) >= 2:
                    label_text = cells[0].get_text(strip=True)
                    if "Título Original:" in label_text or "Título:" in label_text:
                        original_title = cells[1].get_text(strip=True)
                        break

        return original_title

    def get_database_identifier(self, soup: BeautifulSoup) -> str:
        """Return the IMDb or TMDb identifier used by an existing BJShare group."""
        for box in soup.find_all("div", class_="box"):
            header = box.find("div", class_="head")
            if not header or "Informações" not in header.get_text():
                continue

            for row in box.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) < 2:
                    continue

                label = cells[0].get_text(" ", strip=True).lower()
                link = cells[1].find("a", href=True)
                href = str(link.get("href", "")) if link else ""

                if "imdb" in label:
                    match = re.search(r"tt\d+", href, re.IGNORECASE)
                    if match:
                        return match.group(0).lower()

                if "tmdb" in label:
                    match = re.search(r"themoviedb\.org/(movie|tv)/(\d+)", href, re.IGNORECASE)
                    if match:
                        return f"{match.group(1).lower()}/{match.group(2)}"

        return ""

    def get_database_overview(self, soup: BeautifulSoup) -> str:
        """Extract the existing overview/synopsis from a BJShare group details page."""
        desc_box = soup.find("div", class_="torrent_description")
        if not desc_box:
            return ""

        for bq in desc_box.find_all("blockquote"):
            if bq.find("iframe") or "center" in (bq.get("class") or ()):
                continue
            text = bq.get_text(strip=True)
            if text:
                return text

        body = desc_box.find("div", class_="body") or desc_box
        for tag in body.find_all(["iframe", "script", "style"]):
            tag.decompose()
        return body.get_text(strip=True)

    def get_database_credits(self, soup: BeautifulSoup, role: str) -> str:
        """Extract credits shown on an existing BJShare details page."""
        label = "Criador:" if role in ("director", "creator") else "Elenco:"
        for box in soup.find_all("div", class_="box"):
            header = box.find("div", class_="head")
            if not header or "informa" not in unidecode(header.get_text()).lower():
                continue
            for row in box.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) >= 2 and label.casefold() in unidecode(cells[0].get_text(" ", strip=True)).casefold():
                    return cells[1].get_text(" ", strip=True)
        return ""

    @staticmethod
    def get_group_external_ids(soup: BeautifulSoup) -> tuple[int, int]:
        """Return the IMDb and TMDb IDs linked in a group's "Informações" box."""
        imdb_id = tmdb_id = 0
        for box in soup.find_all("div", class_="box"):
            header = box.find("div", class_="head")
            if not header or "informa" not in unidecode(header.get_text()).lower():
                continue
            for link in box.find_all("a", href=True):
                href = str(link["href"])
                if not imdb_id and (match := re.search(r"imdb\.com/title/tt(\d+)", href, re.IGNORECASE)):
                    imdb_id = int(match.group(1))
                if not tmdb_id and (match := re.search(r"themoviedb\.org/(?:movie|tv)/(\d+)", href, re.IGNORECASE)):
                    tmdb_id = int(match.group(1))
        return imdb_id, tmdb_id

    @staticmethod
    def parse_torrent_details(cell: Tag) -> tuple[str, list[dict[str, str]], list[str]]:
        """Return the BBCode description, screenshots and file names of one torrent's details cell.

        The free-form description is the "Informações Adicionais" block of video and game uploads,
        or the full-size block of books.
        """
        file_names: list[str] = []
        file_table = cell.find("table", class_="filelist_table")
        if file_table:
            for row in file_table.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) == 2 and "colhead_dark" not in (row.get("class") or []):
                    file_names.append(cells[0].get_text(strip=True))

        screenshots: list[dict[str, str]] = []
        for link in cell.select("a.fancybox-thumbs[href]"):
            image = link.find("img")
            full_url = str(link["href"])
            thumb_url = str(image.get("src") or full_url) if image else full_url
            if full_url.startswith(("http://", "https://")):
                screenshots.append({"img_url": thumb_url, "raw_url": full_url, "web_url": full_url})

        quotes = cell.find_all("blockquote", recursive=False)
        description_node = next((quote for quote in quotes if quote.get_text(strip=True).startswith("Informações Adicionais")), None)
        description_node = description_node or next((quote for quote in quotes if "fullSize" in (quote.get("class") or [])), None)
        description = ""
        if description_node:
            # Drop the Upload-Assistant signatures of other uploads.
            for link in description_node.find_all("a", href=re.compile(r"github\.com/[^/]+/Upload-Assistant", re.IGNORECASE)):
                parent = link.parent
                link.decompose()
                if isinstance(parent, Tag) and parent is not description_node and not parent.get_text(strip=True):
                    parent.decompose()
            description = "".join(_bbcode_from_html(child) for child in description_node.children)
            description = re.sub(r"^\s*Informações Adicionais:\s*", "", description).strip()
        return description, screenshots, file_names

    async def get_torrent_metadata(
        self,
        meta: Meta,
        torrent_id: str,
        skip_tracker_descriptions: bool = False,
    ) -> tuple[int, int, int, int, str, str | None, str | None, list[dict[str, str]], str | list[str] | None]:
        """Fetch IDs, description and screenshots of a known torrent with as little traffic as possible.

        BJ-Share disables Gazelle's JSON ``torrent``/``torrentgroup`` actions, so this uses what the
        site's own pages use: the permalink redirect (an empty 302) gives the group ID, and
        ``ajax.php?action=torrent_content`` returns only that torrent's details. The group page is
        loaded only for movies and TV, because their IMDb/TMDb IDs are shown only in its sidebar.
        The result has the shape of ``Common.unit3d_torrent_info``.
        """
        empty: tuple[int, int, int, int, str, str | None, str | None, list[dict[str, str]], str | list[str] | None] = (0, 0, 0, 0, "", None, None, [], None)
        if not str(torrent_id).isdigit():
            return empty
        cookie_jar = await self.cookie_validator.load_session_cookies(meta, self.tracker)
        if not cookie_jar:
            return empty
        self.session.cookies = cookie_jar

        logger.info(f"Searching for information on [bold cyan]{self.display_name}[/bold cyan] ({self.torrent_url}{torrent_id})")
        imdb_id = tmdb_id = 0
        cell: Tag | None = None
        try:
            redirect = await self.session.get(f"{self.base_url}/torrents.php", params={"torrentid": torrent_id}, follow_redirects=False)
            location = redirect.headers.get("location", "")
            if "login.php" in location:
                logger.info(f"{self.tracker}: [bold red]Session cookies are invalid or expired.[/bold red]")
                return empty
            group_match = re.search(r"[?&]id=(\d+)", location)
            if not group_match:
                logger.info(f"{self.tracker}: [yellow]Torrent {torrent_id} was not found.[/yellow]")
                return empty
            group_id = group_match.group(1)

            if meta.category in ("MOVIE", "TV"):
                page = await self.session.get(f"{self.base_url}/torrents.php", params={"id": group_id, "torrentid": torrent_id})
                page.raise_for_status()
                soup = BeautifulSoup(page.text, "html.parser")
                imdb_id, tmdb_id = self.get_group_external_ids(soup)
                details_row = soup.find("tr", id=f"torrent_{torrent_id}")
                cell = details_row.find("td") if details_row else None
                if cell and not cell.find("blockquote", recursive=False):
                    cell = None

            if cell is None:
                fragment = await self.session.get(f"{self.base_url}/ajax.php", params={"action": "torrent_content", "torrentid": torrent_id, "groupid": group_id})
                fragment.raise_for_status()
                cell = BeautifulSoup(fragment.text, "html.parser").find("td")
        except httpx.HTTPError as error:
            logger.info(f"{self.tracker}: [yellow]Could not fetch torrent {torrent_id}: {error}[/yellow]")
            return empty

        if not isinstance(cell, Tag):
            return empty
        raw_description, screenshots, file_names = self.parse_torrent_details(cell)
        description = ""
        imagelist: list[dict[str, str]] = []
        if raw_description:
            raw_descriptions = getattr(meta, "tracker_description_raw", {}) or {}
            raw_descriptions[self.tracker] = raw_description
            meta.tracker_description_raw = raw_descriptions
            description, imagelist = BBCODE().clean_unit3d_description(raw_description, self.base_url)
            description = description.strip()
        known_images = {image["img_url"] for image in imagelist}
        imagelist = [image for image in screenshots if image["img_url"] not in known_images] + imagelist
        if skip_tracker_descriptions:
            description = ""
            if not meta.keep_images:
                imagelist = []

        file_name: str | list[str] | None = None
        if file_names:
            file_name = file_names[0] if len(file_names) == 1 else file_names[:5]
        return tmdb_id, imdb_id, 0, 0, description, None, None, imagelist, file_name

    @staticmethod
    def _release_unit(cell: Tag) -> int | str | None:
        """Read the episode number, or "pack", from a series page's release cell."""
        text = cell.get_text(" ", strip=True)
        if match := re.search(r"\bS\d+E(\d+)\b", text, re.IGNORECASE):
            return int(match.group(1))
        if re.search(r"\bTemporada\s*\d+\b|^S\d+$", text, re.IGNORECASE):
            return "pack"
        return None

    def get_existing_audio(self, details: Tag, meta: Meta, category: str) -> set[str]:
        """Collect the audio versions on the details page that cover the release being uploaded.

        Series pages list every episode of a season, each under its own audio header, and only
        the first header of an episode carries the episode cell (it spans the following rows).
        An episode is covered by the same episode or a season pack; a pack only by another pack.
        Headers without a recognisable release cell still count, as before.
        """
        audio_labels = (
            {"dual áudio": "Dual Áudio", "legendado": "Legendado", "dublado": "Dublado"}
            if category == "TV"
            else {"torrents dual áudios": "Dual Áudio", "torrents legendados": "Legendado", "torrents dublados": "Dublado"}
        )
        season = getattr(meta, "season_int", None)
        if category == "TV" and (not isinstance(season, int) or season < 0):
            return set()
        episode = getattr(meta, "episode_int", 0)
        upload_episode = episode if not getattr(meta, "tv_pack", False) and isinstance(episode, int) and episode > 0 else None

        existing_audio: set[str] = set()
        release_unit: int | str | None = None
        for table in details.select("table.torrent_table"):
            for row in table.find_all("tr"):
                cells = [cell for cell in row.find_all("td", recursive=False) if isinstance(cell, Tag)]
                header = next((cell for cell in cells if "audio_header" in (cell.get("class") or ())), None)
                if category == "TV":
                    unit_cell = next(
                        (cell for cell in cells if cell is not header and any(re.fullmatch(r"season_\d+", str(css_class)) for css_class in (cell.get("class") or ()))),
                        None,
                    )
                    if unit_cell is not None:
                        release_unit = self._release_unit(unit_cell)
                    elif any("season_header" in (cell.get("class") or ()) for cell in cells):
                        release_unit = None
                if header is None:
                    continue
                if category == "TV":
                    if not any((match := re.fullmatch(r"season_(\d+)", str(css_class))) and int(match.group(1)) == season for css_class in (header.get("class") or ())):
                        continue
                    if release_unit is not None and release_unit != "pack" and release_unit != upload_episode:
                        continue
                label = " ".join(header.get_text(" ", strip=True).split()).casefold()
                if label in audio_labels:
                    existing_audio.add(audio_labels[label])
        return existing_audio

    def is_internal_upload(self, meta: Meta) -> bool:
        """The upload is sent as INTERNAL when its group is one of the configured internal groups."""
        settings = self.config["TRACKERS"][self.tracker]
        return bool(meta.tag) and settings.get("internal", False) is True and meta.tag[1:] in settings.get("internal_groups", [])

    def uses_internal_dupe_exemption(self, meta: Meta) -> bool:
        """An INTERNAL upload competes only with INTERNAL releases, unless ``internal_dupe_exemption`` is off."""
        return self.is_internal_upload(meta) and self.config["TRACKERS"][self.tracker].get("internal_dupe_exemption", True) is not False

    @staticmethod
    def audio_label(text: str) -> str | None:
        """Map a details-page audio header ("Torrents Dual Áudios", "Legendado"...) to its version."""
        label = " ".join(text.split()).casefold()
        labels = {
            "dual áudio": "Dual Áudio",
            "torrents dual áudios": "Dual Áudio",
            "legendado": "Legendado",
            "torrents legendados": "Legendado",
            "dublado": "Dublado",
            "torrents dublados": "Dublado",
            "nacional": "Nacional",
            "torrents nacionais": "Nacional",
        }
        return labels.get(label)

    @staticmethod
    def resolution_from_label(text: str) -> str | None:
        """Resolution from a header such as "Full HD (1080p)" or a tag such as "4K" or "Full HD"."""
        if match := re.search(r"\b(2160|1080|720|576|480)[pi]\b", text, re.IGNORECASE):
            return f"{match.group(1)}p"
        label = " ".join(text.split()).casefold()
        if label == "4k" or "4k" in label.split():
            return "2160p"
        return {"full hd": "1080p", "hd": "720p", "sd": "480p"}.get(label)

    @classmethod
    def release_details(cls, row: Tag, header_resolution: str | None, audio_label: str | None) -> dict[str, str | list[str] | bool]:
        """Resolution, type, HDR, INTERNAL and audio version that a details-page row lists beside the release name.

        The row reads like "[MKV / H.264 / WEB-DL / Full HD / AMAZON / FREE] INTERNAL"; movie pages put the
        resolution in a header above the rows instead.
        """
        first_cell = row.find("td")
        text = first_cell.get_text(" ", strip=True) if isinstance(first_cell, Tag) else ""
        match = re.search(r"➟\s*\[([^\]]*)\]?(.*)", text)
        tokens = [token.strip() for token in match.group(1).split("/")] if match else []
        lowered = {token.casefold() for token in tokens}
        details: dict[str, str | list[str] | bool] = {}

        resolution = header_resolution
        for token in tokens:
            if token_resolution := cls.resolution_from_label(token):
                resolution = token_resolution
                break
        if resolution:
            details["res"] = resolution

        if "remux" in lowered:
            details["type"] = "Remux"
        elif lowered & {"bd25", "bd50", "bd66", "bd100", "dvd5", "dvd9", "m2ts", "iso", "vob"}:
            details["type"] = "Full Disc"
        elif lowered & {"web-dl", "web"}:
            details["type"] = "WEB-DL"
        elif "webrip" in lowered:
            details["type"] = "WEBRip"
        elif "brrip" in lowered:
            details["type"] = "BRRip"
        elif lowered & {"blu-ray", "bdrip"}:
            details["type"] = "Encode"
        elif "dvdrip" in lowered:
            details["type"] = "DVDRip"
        elif lowered & {"hdtv", "pdtv", "tvrip"}:
            details["type"] = "HDTV"

        flags = [flag for token, flag in (("dolby vision", "DV"), ("hdr10+", "HDR10+"), ("hdr10", "HDR10"), ("hdr", "HDR10"), ("hlg", "HLG")) if token in lowered]
        # Edition and 3D tags, as the flag names the slot profile understands.
        editions = {
            "extended edition": "extended",
            "director's cut": "directors",
            "imax": "imax",
            "remasterização 4k": "4kremaster",
            "open matte": "open_matte",
            "unrated": "unrated",
            "uncut": "uncut",
        }
        flags += [flag for token, flag in editions.items() if token in lowered]
        if any(tag == "3d" or tag.startswith("3d ") for tag in lowered):
            flags.append("3D")
        if flags:
            details["flags"] = list(dict.fromkeys(flags))
        if match and re.search(r"\bINTERNAL\b", match.group(2)):
            details["internal"] = True
        if audio_label:
            details["bjs_audio"] = audio_label
        return details

    async def confirm_audio_conflict(self, meta: Meta, upload_audio: str, existing: str) -> bool:
        """Let an attended user upload anyway when the tracker seems to have a better audio version."""
        message = f"{self.tracker}: A {existing} version of this release seems to exist, so a {upload_audio} upload may not be allowed."
        if is_interactive(meta) and not sys.stdin.closed:
            logger.info(f"[yellow]{message}[/yellow]")
            try:
                with webui_events.prompt_context(tracker=self.tracker, check_messages=[message]):
                    async with prompt_session():
                        if await prompt_in_thread(cli_ui.ask_yes_no, f"{self.tracker}: Do you want to proceed with the {upload_audio} upload anyway?", default=False):
                            return True
            except EOFError:
                pass
        logger.info(f"{self.tracker}: Skipping {upload_audio} upload because a {existing} version already exists.")
        return False

    async def _session_expired(self, meta: Meta, response: httpx.Response) -> bool:
        """Report a login page, so it is not read as a search without results."""
        if "login.php" not in str(response.url) and "login.php" not in response.text:
            return False
        await self.cookie_validator.handle_validation_failure(meta, self.tracker, response.text)
        meta.skipping = f"{self.tracker}"
        return True

    async def _skip_empty_group(self, meta: Meta, response: httpx.Response, search_url: str, title: str) -> httpx.Response | None:
        """Return the group that holds the releases when the ID search opened one without any.

        The site can have two groups with the same IMDb ID, and the ID search may open the empty one.
        The title search lists the other one; only results that link to the same IMDb ID are trusted.
        ``None`` means that the session expired and the tracker is skipped.
        """
        details = BeautifulSoup(response.text, "html.parser").find("div", class_="main_column")
        if not isinstance(details, Tag) or details.find("tr", id=re.compile(r"^torrent\d+$")):
            return response

        results = await self.session.get(search_url, params={"searchstr": title}, follow_redirects=True)
        results.raise_for_status()
        if await self._session_expired(meta, results):
            return None
        table = BeautifulSoup(results.text, "html.parser").find("table", id="torrent_table")
        if not isinstance(table, Tag):
            return response

        for row in table.find_all("tr", class_="torrent"):
            if not row.find("a", href=re.compile(rf"imdb\.com/title/{re.escape(meta.imdb_tt)}(?!\d)")):
                continue
            link = row.find("a", href=re.compile(r"torrentid=\d+"))
            group = re.search(r"[?&]id=(\d+)", str(link.get("href", ""))) if isinstance(link, Tag) else None
            if group:
                other = await self.session.get(search_url, params={"id": group.group(1)}, follow_redirects=True)
                other.raise_for_status()
                return None if await self._session_expired(meta, other) else other
        return response

    async def search_existing(self, meta: Meta) -> list[dict[str, str | list[str] | bool]]:
        dupes: list[dict[str, str | list[str] | bool]] = []
        category = meta.category
        title = meta.title
        if category == "BOOK" and meta.title:
            title = self.common.portuguese_title_capitalization(meta.title)
        search_url = f"{self.base_url}/torrents.php"
        params = {"searchstr": title}

        media_search_terms: list[str] = []
        if category in ("TV", "MOVIE"):
            imdb_id = meta.imdb_tt
            if imdb_id:
                media_search_terms.append(imdb_id)

            tmdb_id = str(meta.tmdb_id or "").strip()
            if tmdb_id:
                media_search_terms.append(f"{category.lower()}/{tmdb_id}")

        elif category == "BOOK":
            filter_cat = "11" if meta.audiobook else "10"
            params = {
                "searchstr": title,
                f"filter_cat[{filter_cat}]": "1",
                "action": "basic",
                "searchsubmit": "1",
            }

        elif category == "GAME":
            params = {
                "searchstr": title,
                "filter_cat[4]": "1",
                "plataforma": await self.get_game_platform(meta),
                "action": "basic",
                "searchsubmit": "1",
            }

        else:
            params = {
                "searchstr": title,
            }

        cookie_jar = await self.cookie_validator.load_session_cookies(meta, self.tracker)
        if cookie_jar:
            self.session.cookies = cookie_jar

        BJShare.already_has_the_info = False
        BJShare.database_title = ""
        BJShare.database_identifier = ""
        BJShare.database_overview = ""
        BJShare.database_creator = ""
        BJShare.database_cast = ""

        search_params = [params]
        if category in ("TV", "MOVIE"):
            # Search media only by identifiers; title search produces unrelated matches.
            search_params = [{"searchstr": term} for term in dict.fromkeys(media_search_terms)]
            if not search_params:
                return dupes

        response: httpx.Response | None = None
        fallback_response: httpx.Response | None = None
        for query_params in search_params:
            candidate = await self.session.get(search_url, params=query_params, follow_redirects=True)
            candidate.raise_for_status()
            if await self._session_expired(meta, candidate):
                return dupes

            auth_match = re.search(r"logout\.php\?auth=([a-f0-9]+)", candidate.text)
            if not auth_match:
                logger.info(f"{self.tracker}: [bold red]Failed to find auth token on page.[/bold red]")
                meta.skipping = f"{self.tracker}"
                return dupes
            BJShare.secret_token = auth_match.group(1)

            fallback_response = candidate
            # The site resolves IMDb and TMDB IDs to the same group, so the next ID is only a fallback.
            if BeautifulSoup(candidate.text, "html.parser").find("div", class_="main_column"):
                response = candidate
                break

        response = response or fallback_response
        if response is None:
            return dupes

        if category in ("TV", "MOVIE") and meta.imdb_tt and title:
            response = await self._skip_empty_group(meta, response, search_url, title)
            if response is None:
                return dupes

        soup = BeautifulSoup(response.text, "html.parser")

        # Check if we were redirected to a details page (it contains class "main_column")
        torrent_details_table: Tag | None = soup.find("div", class_="main_column")
        # Or if we remained on the search results page (it contains id "torrent_table")
        torrent_search_table: Tag | None = soup.find("table", id="torrent_table")

        if torrent_details_table:
            if category in ("TV", "MOVIE"):
                setattr(meta, INTERNAL_UPLOAD_KEY, self.uses_internal_dupe_exemption(meta))
                existing_audio = self.get_existing_audio(torrent_details_table, meta, category)
                if existing_audio:
                    upload_audio = await self.get_audio(meta)
                    incompatible_audio = {
                        "Legendado": ("Dual Áudio", "Dublado"),
                        "Dublado": ("Dual Áudio", "Legendado"),
                    }
                    for existing in incompatible_audio.get(upload_audio, ()):
                        if existing in existing_audio:
                            if not await self.confirm_audio_conflict(meta, upload_audio, existing):
                                meta.skipping = self.tracker
                                return dupes
                            break

            BJShare.already_has_the_info = True
            BJShare.database_title = self.get_database_title(soup)
            BJShare.database_identifier = self.get_database_identifier(soup)
            BJShare.database_overview = self.get_database_overview(soup)
            BJShare.database_creator = self.get_database_credits(soup, "creator")
            BJShare.database_cast = self.get_database_credits(soup, "cast")

            audio_label: str | None = None
            header_resolution: str | None = None
            for row in torrent_details_table.find_all("tr"):
                row_id = row.get("id")
                row_classes = row.get("class") or ()
                cells = [cell for cell in row.find_all("td", recursive=False) if isinstance(cell, Tag)]
                audio_cell = next((cell for cell in cells if "audio_header" in (cell.get("class") or ())), None)
                if audio_cell is not None:
                    audio_label = self.audio_label(audio_cell.get_text(" ", strip=True))
                    header_resolution = None
                    continue
                if "resolution_header" in row_classes:
                    header_resolution = self.resolution_from_label(row.get_text(" ", strip=True))
                    continue
                if isinstance(row_id, str) and row_id.startswith("torrent") and not row_id.startswith("torrent_"):
                    torrent_id = row_id.replace("torrent", "")
                    if not torrent_id:
                        continue

                    name = row.get("data-torrentname", "")
                    if not name:
                        continue
                    name = str(name).strip()

                    size_tag = row.find("td", class_="number_column nobr")
                    size = size_tag.get_text(strip=True) if size_tag else ""

                    link = f"{self.torrent_url}{torrent_id}"

                    row_type = "ebook"
                    if category == "BOOK":
                        if meta.audiobook:
                            row_type = "audiobook"
                        else:
                            fmt_attr = row.get("data-format")
                            if fmt_attr:
                                fmt_attr = str(fmt_attr).lower().strip()
                                if fmt_attr in ["epub", "pdf", "mobi", "azw3", "cbr", "cbz"]:
                                    row_type = fmt_attr
                            if row_type == "ebook":
                                name_lower = name.lower()
                                for fmt in ["epub", "pdf", "mobi", "azw3", "cbr", "cbz"]:
                                    if fmt in name_lower:
                                        row_type = fmt
                                        break

                    names: list[Any] = []
                    if name:
                        names.append(name)
                    if category in ("BOOK", "GAME") and BJShare.database_title:
                        names.append(BJShare.database_title.strip())

                    for n in names:
                        dupe_entry: dict[str, str | list[str] | bool] = {
                            "name": n,
                            "size": size,
                            "link": link,
                            "download": f"{self.torrent_download_url}{torrent_id}",
                            "id": torrent_id,
                        }
                        if self.has_extension(n):
                            dupe_entry["files"] = [n]
                        if category == "BOOK":
                            dupe_entry["type"] = row_type
                        if category in ("TV", "MOVIE"):
                            dupe_entry.update(self.release_details(row, header_resolution, audio_label))
                        dupes.append(dupe_entry)

        elif torrent_search_table:
            for row in torrent_search_table.find_all("tr", class_="torrent"):
                title_link_tag = row.find("a", href=re.compile(r"torrentid=\d+"))
                torrent_id = None
                if title_link_tag and isinstance(title_link_tag, Tag):
                    href = title_link_tag.get("href", "")
                    if isinstance(href, str):
                        match = re.search(r"torrentid=(\d+)", href)
                        if match:
                            torrent_id = match.group(1)

                if not torrent_id:
                    download_link_tag = row.find("a", href=re.compile(r"action=download&id=\d+"))
                    if download_link_tag and isinstance(download_link_tag, Tag):
                        href = download_link_tag.get("href", "")
                        if isinstance(href, str):
                            match = re.search(r"id=(\d+)", href)
                            if match:
                                torrent_id = match.group(1)

                if not torrent_id:
                    continue

                link = f"{self.torrent_url}{torrent_id}"

                torrent_info_div = row.find("div", class_="torrent_info")
                data_name = ""
                if torrent_info_div and isinstance(torrent_info_div, Tag):
                    data_name = torrent_info_div.get("data-torrentname", "") or torrent_info_div.get("data-name", "")

                site_name = ""
                if title_link_tag:
                    site_name = title_link_tag.get_text(strip=True)

                row_type = "ebook"
                if category == "BOOK":
                    if meta.audiobook:
                        row_type = "audiobook"
                    else:
                        fmt_attr = ""
                        if torrent_info_div and isinstance(torrent_info_div, Tag):
                            fmt_attr = torrent_info_div.get("data-format", "")
                        if fmt_attr:
                            fmt_attr = str(fmt_attr).lower().strip()
                            if fmt_attr in ["epub", "pdf", "mobi", "azw3", "cbr", "cbz"]:
                                row_type = fmt_attr
                        if row_type == "ebook":
                            name_to_check = data_name or site_name
                            name_lower = str(name_to_check).lower()
                            for fmt in ["epub", "pdf", "mobi", "azw3", "cbr", "cbz"]:
                                if fmt in name_lower:
                                    row_type = fmt
                                    break

                names = []
                if category == "BOOK":
                    if data_name:
                        names.append(str(data_name).strip())
                    if site_name:
                        names.append(site_name.strip())
                else:
                    name = data_name or site_name
                    if name:
                        names.append(str(name).strip())

                if not names:
                    continue

                size = ""
                tds = row.find_all("td")
                if len(tds) >= 5:
                    size_candidates = [
                        td.get_text(strip=True) for td in tds if re.search(r"\d+(\.\d+)?\s*(B|KiB|MiB|GiB|TiB|KB|MB|GB|TB)", td.get_text(strip=True), re.IGNORECASE)
                    ]
                    size = size_candidates[0] if size_candidates else tds[4].get_text(strip=True)

                for n in names:
                    dupe_entry = {"name": n, "size": size, "link": link, "download": f"{self.torrent_download_url}{torrent_id}", "id": torrent_id}
                    if self.has_extension(n):
                        dupe_entry["files"] = [n]
                    if category == "BOOK":
                        dupe_entry["type"] = row_type
                    dupes.append(dupe_entry)

        return dupes

    def get_edition(self, meta: Meta) -> str:
        edition_str = meta.edition.lower()
        if not edition_str:
            return ""

        edition_map = {
            "director's cut": "Director's Cut",
            "extended": "Extended Edition",
            "imax": "IMAX",
            "open matte": "Open Matte",
            "noir": "Noir Edition",
            "theatrical": "Theatrical Cut",
            "uncut": "Uncut",
            "unrated": "Unrated",
            "uncensored": "Uncensored",
        }

        for keyword, label in edition_map.items():
            if keyword in edition_str:
                return label

        return ""

    def get_bitrate(self, meta: Meta) -> str:
        if meta.type == "DISC":
            is_disc_type = meta.is_disc

            if is_disc_type == "BDMV":
                disctype = meta.disctype
                if disctype in ["BD100", "BD66", "BD50", "BD25"]:
                    return disctype

                try:
                    size_in_gb = meta.bdinfo["size"]
                except KeyError, IndexError, TypeError:
                    size_in_gb = 0

                if size_in_gb > 66:
                    return "BD100"
                if size_in_gb > 50:
                    return "BD66"
                if size_in_gb > 25:
                    return "BD50"
                return "BD25"

            if is_disc_type == "DVD":
                dvd_size = meta.dvd_size
                if dvd_size in ["DVD9", "DVD5"]:
                    return dvd_size
                return "DVD9"

        source_type = meta.type

        if not source_type or not isinstance(source_type, str):
            return "Outro"

        keyword_map = self.QUALITIES

        return keyword_map.get(source_type.lower(), "Outro")

    def get_audiobook_bitrate(self, meta: Meta) -> str:
        """
        Extracts the audiobook bitrate from metadata, finds the closest option
        from [64, 128, 192, 256, 320] within a threshold, otherwise returns 'Outro'.
        """
        avg_bitrate = meta.audiobook_bitrate
        if avg_bitrate is None:
            return "Outro"

        options = self.AUDIOBOOK_BITRATES

        # Find option with the minimum absolute difference
        closest_option = min(options, key=lambda opt: abs(opt - avg_bitrate))
        distance = abs(closest_option - avg_bitrate)

        # If distance is greater than 32 (meaning beyond midpoints), return "Outro"
        if distance > 32:
            return "Outro"

        return str(closest_option)

    async def img_host(self, image_bytes: bytes, filename: str) -> str | None:
        upload_url = f"{self.base_url}/ajax.php?action=screen_up"
        headers = {
            "Referer": f"{self.base_url}/upload.php",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json",
        }
        try:
            with Image.open(BytesIO(image_bytes)) as image:
                image_format = image.format or ""
                if image_format == "WEBP":
                    converted = BytesIO()
                    image.save(converted, format="PNG")
                    image_bytes = converted.getvalue()
                    image_format = "PNG"
            content_type, extensions, default_extension = {
                "JPEG": ("image/jpeg", {".pjp", ".jfif", ".jpe", ".pjpeg", ".jpeg", ".jpg"}, ".jpg"),
                "PNG": ("image/png", {".png"}, ".png"),
                "GIF": ("image/gif", {".gif"}, ".gif"),
            }[image_format]
        except OSError, KeyError, ValueError:
            logger.info(f"{self.tracker}: Unsupported image format for image host: {filename}", extra={"markup": False})
            return None
        if Path(filename).suffix.casefold() not in extensions:
            filename = f"{Path(filename).stem}{default_extension}"
        files = {"file": (filename, image_bytes, content_type)}

        started = time.monotonic()
        uploaded = False
        try:
            response = await self.session.post(upload_url, headers=headers, files=files, timeout=120)
            response.raise_for_status()
            data: dict[str, Any] = response.json()

            img_url = None
            if data.get("url") and str(data.get("url", "")).startswith("http"):
                img_url = str(data.get("url", "")).replace("\\/", "/")
            else:
                logger.info(f"{self.tracker}: [bold red]The image host appears to be down.[/bold red]")

            uploaded = bool(img_url)
            return img_url
        except Exception as e:
            logger.info(f"Exceção no upload de {filename}: {e}", extra={"markup": False})
            return None
        finally:
            await record_event_async(
                "api",
                service=self.tracker,
                operation="image_upload",
                outcome="success" if uploaded else "error",
                duration_ms=(time.monotonic() - started) * 1000,
                bytes_count=len(image_bytes) if uploaded else 0,
            )

    async def get_cover(self, meta: Meta):
        if self.preview_only:
            return payload_preview.Later("Hosted at upload time")
        category = meta.category

        if category in ("MOVIE", "TV"):
            cover_path = self.main_tmdb_data.get("poster_path") or meta.tmdb_poster_path
            if not cover_path:
                logger.info(f"{self.tracker}: Nenhum poster_path encontrado nos dados do TMDB.", extra={"markup": False})
                return None

            cover_tmdb_url = f"https://image.tmdb.org/t/p/w500{cover_path}"
            if BJShare.already_has_the_info:
                return cover_tmdb_url

            try:
                response = await self.session.get(cover_tmdb_url, timeout=120)
                response.raise_for_status()
                image_bytes = response.content
                filename = Path(cover_path).name

                hosted_cover = await self.img_host(image_bytes, filename)
            except Exception as e:
                logger.info(f"{self.tracker}: Falha ao processar pôster da URL {cover_tmdb_url}: {e}", extra={"markup": False})
                hosted_cover = None
            if hosted_cover:
                return hosted_cover
            logger.warning(f"{self.tracker}: [bold yellow]The tracker image host failed for the poster; using the TMDB link instead.[/bold yellow]")
            return cover_tmdb_url

        if category in ("BOOK", "GAME", "XXX"):
            cover_path = meta.artwork_path
            if not cover_path or not await self.common.path_exists(cover_path):
                logger.info("Nenhum cover_path válido encontrado.", extra={"markup": False})
                return None

            try:
                async with aiofiles.open(cover_path, "rb") as f:
                    image_bytes = await f.read()
                filename = Path(cover_path).name

                return await self.img_host(image_bytes, filename)
            except Exception as e:
                logger.info(f"{self.tracker}: Falha ao ler ou enviar capa {cover_path}: {e}", extra={"markup": False})
                return None
        return None

    async def get_screenshots(self, meta: Meta) -> list[str]:
        if self.preview_only:
            return cast(list[str], payload_preview.Later(payload_preview.SCREENSHOTS_NOTE))
        supported_suffixes = {".pjp", ".jfif", ".jpe", ".pjpeg", ".jpeg", ".jpg", ".png", ".gif", ".webp"}
        local_files = [path for path in manifest_files(meta.base_dir, meta.uuid, "main") if path.suffix.casefold() in supported_suffixes]

        disc_menu_links = [str(img.get("raw_url")) for img in meta.menu_images if img.get("raw_url")][:3]

        async def upload_local_file(path: Path):
            async with aiofiles.open(path, "rb") as f:
                image_bytes = await f.read()
            if path.suffix.lower() == ".webp":
                logger.info(f"{self.tracker}: Convertendo de WebP para PNG.", extra={"markup": False})
                with Image.open(BytesIO(image_bytes)) as image:
                    converted = BytesIO()
                    image.save(converted, format="PNG")
                    image_bytes = converted.getvalue()
                return await self.img_host(image_bytes, f"{path.stem}.png")
            return await self.img_host(image_bytes, Path(path).name)

        async def upload_remote_file(url: str):
            try:
                response = await self.session.get(url, timeout=120)
                response.raise_for_status()
                image_bytes = response.content
                filename = Path(urlparse(url).path).name or "screenshot.png"
                return await self.img_host(image_bytes, filename)
            except Exception as e:
                logger.info(f"{self.tracker}: Failed to process screenshot from URL {url}: {e}", extra={"markup": False})
                return None

        async def upload_local_file_safely(path: Path) -> tuple[Path, str | None]:
            try:
                return path, await upload_local_file(path)
            except Exception as e:
                logger.info(f"{self.tracker}: Failed to process screenshot {path.name}: {e}", extra={"markup": False})
                return path, None

        results: list[str] = []
        fallback_count = 0
        missing_count = 0

        # Upload menu images, keeping the common host's link when the tracker host fails
        for url in disc_menu_links:
            result = await upload_remote_file(url)
            if result:
                results.append(result)
            else:
                results.append(url)
                fallback_count += 1

        # Use existing files
        if local_files:
            paths: list[Path] = local_files[: 6 - len(results)]
            selected_names = {path.name for path in paths}
            hosted_by_name: dict[str, str] = {}
            hosted_pool: list[str] = []
            for img in meta.image_list:
                raw_url = img.get("raw_url")
                if not raw_url:
                    continue
                local_path = img.get("local_file_path")
                name = str(img.get("source_file") or "") or (Path(str(local_path)).name if local_path else "")
                if name in selected_names:
                    hosted_by_name.setdefault(name, str(raw_url))
                else:
                    hosted_pool.append(str(raw_url))

            failed_paths: list[Path] = []
            for coro in asyncio.as_completed([upload_local_file_safely(p) for p in paths]):
                path, result = await coro
                if result:
                    results.append(result)
                else:
                    failed_paths.append(path)

            # Fall back to the same screenshot on the common host, or to another unused one
            for path in failed_paths:
                fallback_url = hosted_by_name.get(path.name) or (hosted_pool.pop(0) if hosted_pool else None)
                if fallback_url:
                    results.append(fallback_url)
                    fallback_count += 1
                else:
                    missing_count += 1

        else:
            image_links = [str(img.get("raw_url")) for img in meta.image_list if img.get("raw_url")][: 6 - len(results)]

            hosted_results = await asyncio.gather(*(upload_remote_file(url) for url in image_links))
            for url, result in zip(image_links, hosted_results, strict=True):
                if result:
                    results.append(result)
                else:
                    results.append(url)
                    fallback_count += 1

        if fallback_count:
            logger.warning(
                f"{self.tracker}: [bold yellow]The tracker image host failed for {fallback_count} screenshot(s); "
                "using the links from the app's image host instead.[/bold yellow]"
            )
        if missing_count:
            logger.warning(
                f"{self.tracker}: [bold yellow]The tracker image host failed for {missing_count} screenshot(s) "
                "and no image host link is available to use instead.[/bold yellow]"
            )

        return results

    def get_runtime(self, meta: Meta) -> tuple[int, int]:
        """
        Extracts runtime from metadata and converts total minutes into hours and minutes.
        """
        total_minutes = meta.video_duration if meta.video_duration is not None else 60
        hours, minutes = divmod(total_minutes, 60)

        return hours, minutes

    def get_release_date(self) -> str:
        raw_date_string = self.main_tmdb_data.get("first_air_date") or self.main_tmdb_data.get("release_date")

        if not raw_date_string:
            return ""

        try:
            date_object = datetime.strptime(raw_date_string, "%Y-%m-%d").replace(tzinfo=UTC)
            # Not strftime("%b"), whose month names follow the system locale.
            return f"{date_object.day:02d} {self.MONTHS[date_object.month - 1]} {date_object.year}"

        except ValueError:
            return ""

    def find_remaster_tags(self, meta: Meta) -> set[str]:
        found_tags: set[str] = set()

        edition = self.get_edition(meta)
        if edition:
            found_tags.add(edition)

        if self.has_atmos(meta):
            found_tags.add("Dolby Atmos")

        is_10_bit = False
        if meta.is_disc == "BDMV":
            try:
                bit_depth_str = meta.discs[0]["bdinfo"]["video"][0]["bit_depth"]
                if "10" in bit_depth_str:
                    is_10_bit = True
            except KeyError, IndexError, TypeError:
                pass
        else:
            if meta.bit_depth == "10":
                is_10_bit = True

        if is_10_bit:
            found_tags.add("10-bit")

        hdr_string = meta.hdr.upper()
        if "DV" in hdr_string:
            found_tags.add("Dolby Vision")
        if "HDR10+" in hdr_string:
            found_tags.add("HDR10+")
        if "HDR" in hdr_string and "HDR10+" not in hdr_string:
            found_tags.add("HDR10")

        if meta.type == "REMUX":
            found_tags.add("Remux")
        if meta.extras:
            found_tags.add("Com extras")
        if meta.has_commentary or meta.manual_commentary:
            found_tags.add("Com comentários")

        return found_tags

    def has_atmos(self, meta: Meta) -> bool:
        """Whether the audio has Atmos, from the release name or from the MediaInfo of each audio track."""
        if "Atmos" in meta.audio:
            return True
        for track in self._mediainfo_tracks(meta, "Audio"):
            description = " ".join(str(track.get(key) or "") for key in ("Format_AdditionalFeatures", "Format_Commercial", "Format_Commercial_IfAny"))
            if re.search(r"\bJOC\b|Atmos", description, re.IGNORECASE):
                return True
        return False

    def build_remaster_title(self, meta: Meta) -> str:
        tag_priority = [
            "Dolby Atmos",
            "Remux",
            "Director's Cut",
            "Extended Edition",
            "IMAX",
            "Open Matte",
            "Noir Edition",
            "Theatrical Cut",
            "Uncut",
            "Unrated",
            "Uncensored",
            "10-bit",
            "Dolby Vision",
            "HDR10+",
            "HDR10",
            "Com extras",
            "Com comentários",
        ]
        available_tags = self.find_remaster_tags(meta)

        ordered_tags = [tag for tag in tag_priority if tag in available_tags]

        return " / ".join(ordered_tags)

    def _normalize_credit_name(self, name: str) -> str:
        normalized = re.sub(r"\s+", " ", unidecode(name).strip())
        normalized = re.sub(r"[^A-Za-z0-9 .'\-]", "", normalized)
        return re.sub(r"\s+", " ", normalized).strip()

    def _collect_credit_names(self, raw_names: list[Any], limit: int) -> list[str]:
        normalized_names: list[str] = []
        seen: set[str] = set()

        for raw_name in raw_names:
            if not isinstance(raw_name, str):
                continue

            normalized_name = self._normalize_credit_name(raw_name)
            if not normalized_name:
                continue

            dedupe_key = normalized_name.casefold()
            if dedupe_key in seen:
                continue

            seen.add(dedupe_key)
            normalized_names.append(normalized_name)

            if len(normalized_names) >= limit:
                break

        return normalized_names

    def _tmdb_credit_names(self, role: str) -> list[str]:
        """Names from the credits of the localized TMDB data, used when the other sources have none."""
        raw_credits = self.main_tmdb_data.get("credits")
        credits = cast(dict[str, Any], raw_credits) if isinstance(raw_credits, dict) else {}
        raw_people: Any
        if role == "cast":
            raw_people = credits.get("cast")
        elif role == "director":
            crew = cast(list[Any], credits.get("crew") or [])
            raw_people = [member for member in crew if isinstance(member, dict) and cast(dict[str, Any], member).get("job") == "Director"]
        else:
            raw_people = self.main_tmdb_data.get("created_by")
        people = cast(list[Any], raw_people) if isinstance(raw_people, list) else []
        return [str(cast(dict[str, Any], person).get("name") or "") for person in people if isinstance(person, dict)]

    async def get_credits(self, meta: Meta, role: str, ask_if_missing: bool = True) -> str:
        """Credits for a form field; without ``ask_if_missing``, an optional field is left empty instead of asking."""
        if role not in {"director", "creator", "cast"}:
            return "N/A"

        if BJShare.already_has_the_info:
            database_credit = BJShare.database_cast if role == "cast" else BJShare.database_creator
            if database_credit:
                return database_credit
            return "N/A" if ask_if_missing else ""

        role_map = {
            "director": ("directors", "tmdb_directors"),
            "creator": ("creators", "tmdb_creators"),
            "cast": ("stars", "tmdb_cast"),
        }

        prompt_labels = {
            "director": "Diretor",
            "creator": "Criador",
            "cast": "Elenco",
        }

        imdb_key, tmdb_key = role_map[role]

        imdb_data: dict[str, Any] = meta.imdb_info
        imdb_names = imdb_data.get(imdb_key, [])
        tmdb_names = meta.get(tmdb_key, [])
        names: list[Any] = [*(meta.cast if role == "cast" else imdb_names + tmdb_names), *self._tmdb_credit_names(role)]
        if role == "creator" and meta.category == "MOVIE":
            # A movie has no creator: the anime form's "Criador" takes its director.
            names += [*imdb_data.get("directors", []), *(meta.tmdb_directors or []), *self._tmdb_credit_names("director")]

        limit = 1 if role in ("director", "creator") else 5
        unique_names = self._collect_credit_names(names, limit)

        if unique_names:
            return ", ".join(unique_names)
        if not ask_if_missing:
            return ""

        display_name = prompt_labels.get(role, role.capitalize())
        suffix = " (apenas uma pessoa)" if role in ("director", "creator") else " (separados por vírgula)"
        entered_names = await ask(
            meta,
            Question(
                key=f"credits.{role}",
                kind="list",
                prompt=f"{self.tracker}: {display_name} não encontrado(s). Por favor, insira manualmente{suffix}",
                title=display_name,
                hint=f"{display_name} não encontrado(s). Insira manualmente{suffix}.",
                summary={"Tracker": self.tracker, "Release": meta.name or meta.title, display_name: ""},
                focus=display_name,
                tracker=self.tracker,
            ),
        )
        normalized_input = self._collect_credit_names(entered_names or [], limit)
        if normalized_input:
            return ", ".join(normalized_input)

        return "skipped"

    def get_imdb_rating(self, meta: Meta):
        imdb_info = dict(meta.imdb_info)
        rating = imdb_info.get("rating")

        if not rating:
            return "N/A"

        return str(rating)

    async def get_requests(self, meta: Meta) -> list[dict[str, str]]:
        results: list[dict[str, str]] = []
        title = meta.title
        if meta.category == "BOOK":
            title = self.common.portuguese_title_capitalization(meta.title)
        if not self.config["DEFAULT"].get("search_requests", False) and not meta.search_requests:
            return results
        try:
            cookie_jar = await self.cookie_validator.load_session_cookies(meta, self.tracker)
            if cookie_jar:
                self.session.cookies = cookie_jar
            cat = meta.category
            if cat == "TV":
                cat = 2
            if cat == "MOVIE":
                cat = 1
            if meta.anime:
                cat = 14

            query = title

            search_url = f"{self.requests_url}submit=true&search={query}&showall=on&filter_cat[{cat}]=1"

            response = await self.session.get(search_url)
            response.raise_for_status()
            response_results_text = response.text

            soup = BeautifulSoup(response_results_text, "html.parser")

            request_rows = soup.select("#torrent_table tr.torrent")

            for row in request_rows:
                all_tds = row.find_all("td")
                if not all_tds or len(all_tds) < 5:
                    continue

                info_cell = all_tds[1]

                link_element = info_cell.select_one('a[href*="requests.php?action=view"]')
                quality_element = info_cell.select_one("b")

                if not isinstance(link_element, Tag) or not isinstance(quality_element, Tag):
                    continue

                name: str = link_element.text.strip()
                quality: str = quality_element.text.strip()
                url = link_element.get("href")
                if isinstance(url, str):
                    link: str = url
                else:
                    link = ""

                reward_td = all_tds[3]
                reward_parts = [td.text.replace("\xa0", " ").strip() for td in reward_td.select("tr > td:first-child")]
                reward = " / ".join(reward_parts)

                results.append(
                    {
                        "Name": name,
                        "Quality": quality,
                        "Reward": reward,
                        "Link": link,
                    }
                )

            if results:
                message = f"\n{self.tracker}: [bold yellow]Seu upload pode atender o(s) seguinte(s) pedido(s), confira:[/bold yellow]\n\n"
                for r in results:
                    message += f"[bold green]Nome:[/bold green] {r['Name']}\n"
                    message += f"[bold green]Qualidade:[/bold green] {r['Quality']}\n"
                    message += f"[bold green]Recompensa:[/bold green] {r['Reward']}\n"
                    message += f"[bold green]Link:[/bold green] {self.base_url}/{r['Link']}\n\n"
                logger.info(message)

            return results

        except Exception as e:
            logger.info(f"{self.tracker}: [bold red]Ocorreu um erro ao buscar pedido(s) no {self.tracker}: {e}[/bold red]")
            import traceback

            logger.info(traceback.format_exc())
            return results

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The upload form as it is known before screenshots, for the Web UI to show and edit."""
        self.preview_only = True
        try:
            data = await self.get_data(meta)
        finally:
            self.preview_only = False
        return payload_preview.describe(self.tracker, data, self.get_payload_specs(), name_key="")

    def get_payload_specs(self) -> dict[str, payload_preview.Spec]:
        """The upload form's fields: drop-downs offer only the site's options."""

        containers = ("MKV", "MP4", "AVI", "ISO", "VOB", "M2TS", "TS", "AAC", "AC3", "DFF", "DSF", "FLAC", "M4A", "M4B", "MP3", "OGG", "WAV", "WMA", "PDF", "ePub", "Outro")
        qualities = ("BD100", "BD66", "BD50", "BD25", "DVD9", "DVD5", *self.QUALITIES.values(), "Outro")
        languages = sorted({*self.LANGUAGES, "Multilinguagem"})
        bitrates = [str(value) for value in self.AUDIOBOOK_BITRATES] + ["Outro"]
        categories = {"0": "Filme", "1": "Série", "3": "Jogo", "4": "Mangá", "8": "Revista", "9": "E-book", "10": "Audiobook", "11": "Quadrinho", "13": "Anime", "23": "Jornal"}
        platforms: dict[str, list[str]] = {}
        for name, value in self.PLATFORMS.items():
            platforms.setdefault(value, []).append(name)
        return {
            "submit": payload_preview.readonly("Submit"),
            "type": payload_preview.choice("Categoria", categories.items()),
            "formato": payload_preview.choice("Formato", containers),
            "year": payload_preview.number("Ano"),
            "tags": payload_preview.text("Tags", max_length=1000),
            "title": payload_preview.text("Título", role="title"),
            "titulobrasileiro": payload_preview.text("Título brasileiro"),
            "diretor": payload_preview.text("Criador / Autor", max_length=1000),
            "elenco": payload_preview.text("Elenco", max_length=1000),
            "diretorserie": payload_preview.text("Diretor", max_length=1000),
            "network": payload_preview.text("Emissora", max_length=1000),
            "pais": payload_preview.text("País", max_length=1000),
            "numtemporadas": payload_preview.number("Temporadas"),
            "datalancamento": payload_preview.text("Lançamento"),
            "idioma": payload_preview.choice("Idioma", languages),
            "audio": payload_preview.choice("Áudio", ("Nacional", "Dual Áudio", "Dublado", "Legendado", "Sem Áudio", "Outro")),
            "codecaudio": payload_preview.choice("Codec de áudio", (*self.AUDIO_CODECS, *self.OTHER_AUDIO_CODECS, "Outro")),
            "codecvideo": payload_preview.choice("Codec de vídeo", (*self.VIDEO_CODECS.values(), "Outro")),
            "qualidade": payload_preview.choice("Qualidade", qualities),
            "tipolegenda": payload_preview.choice("Legenda", ("Nenhuma", "Embutida", "Arquivos Separados", "Queimada no vídeo")),
            "tipo": payload_preview.choice("Tipo", [("episode", "Episódio"), ("season", "Temporada"), ("ova", "OVA"), ("movie", "Filme"), ("special", "Especiais")]),
            "adulto": payload_preview.choice("Adulto", [("1", "Sim"), ("2", "Não")]),
            "season": payload_preview.number("Temporada"),
            "episode": payload_preview.number("Episódio"),
            "duracaoHR": payload_preview.number("Duração (horas)"),
            "duracaoMIN": payload_preview.number("Duração (minutos)"),
            "resolucaow": payload_preview.number("Largura"),
            "resolucaoh": payload_preview.number("Altura"),
            "remaster_title": payload_preview.text("Edição"),
            "release": payload_preview.text("Release"),
            "versao": payload_preview.text("Versão"),
            "imdblink": payload_preview.text("Link do IMDb"),
            "traileryoutube": payload_preview.text("Trailer", max_length=1000),
            "plataforma": payload_preview.choice("Plataforma", [(value, " / ".join(names)) for value, names in platforms.items()]),
            "subcategoria": payload_preview.choice("Subcategoria", [("1", "Jogo completo"), ("2", "Jogo completo + DLC"), ("3", "DLC"), ("4", "Atualização")]),
            "sistema": payload_preview.choice("Sistema", ("Windows", "Mac", "Linux", "Multiplataforma")),
            "bitrateTypes": payload_preview.choice("Bitrate", bitrates),
            "bitrate": payload_preview.choice("Bitrate", bitrates),
            "anonymous": payload_preview.flag("Anônimo", on="on", off=None),
            "anonymousshowgroup": payload_preview.flag("Mostrar grupo quando anônimo", on="on", off=None),
            "internalrel": payload_preview.flag("Interno", on=1, off=None),
            "repack": payload_preview.flag("Repack", on="on", off=None),
        }

    async def get_data(self, meta: Meta) -> dict[str, Any]:
        """Build the upload form; while ``preview_only`` is set, nothing is hosted or sent to the site."""
        await self.load_localized_data(meta)  #  keep this line FIRST to ensure localized data is loaded before proceeding
        if not self.preview_only:
            cookie_jar = await self.cookie_validator.load_session_cookies(meta, self.tracker)
            if cookie_jar:
                self.session.cookies = cookie_jar
        category = meta.category
        original_title, brazilian_title = self.get_titles(meta)

        # These fields are common across all upload types
        data: dict[str, Any] = {
            "submit": "true",
            "auth": BJShare.secret_token,
            "formato": self.get_container(meta),
            "type": str(self.get_type(meta)),
            "year": self.get_year(meta),
            "tags": await payload_preview.unless_asked(self.common.get_portuguese_tags(meta, tracker=self.tracker, tmdb_data=self.main_tmdb_data)),
        }

        if category == "BOOK":
            b_lang = meta.book_language_iso
            data.update(
                {
                    "title": original_title,
                    "diretor": meta.author,
                    "idioma": "Português" if b_lang == "por" else "Espanhol" if b_lang == "spa" else "Inglês" if b_lang == "eng" else "Outro",
                    "release_desc": await self.build_description(meta),
                }
            )
            if meta.audiobook:
                audiobook_bitrate = self.get_audiobook_bitrate(meta)
                data.update(
                    {
                        "bitrateTypes": audiobook_bitrate,
                        "bitrate": audiobook_bitrate,
                        "release": meta.service_longname,
                    }
                )

        elif category == "GAME":
            localized_overviews = meta.localized_overviews
            pt_br_overview = localized_overviews.get("brazilian", "") if isinstance(localized_overviews, dict) else ""
            release_desc = pt_br_overview or meta.overview

            data.update(
                {
                    "title": original_title,
                    "plataforma": await payload_preview.unless_asked(self.get_game_platform(meta)),
                    "idioma": self.get_game_language(meta),
                    "adulto": self.get_adulto(meta),
                    "release_desc": release_desc,
                    "fichatecnica": await self.build_description(meta),
                    "traileryoutube": meta.youtube,
                    "subcategoria": await payload_preview.unless_asked(self.get_game_subcategory(meta)),
                }
            )

            if meta.platform == "PC":
                tag = meta.tag
                if tag:
                    data["release"] = tag.lstrip("-")
                game_version = meta.game_version
                if game_version:
                    data["versao"] = game_version

            sistema = self.get_sistema(meta)
            if sistema:
                data["sistema"] = sistema

            # Repack
            if meta.repack:
                data["repack"] = "on"

            # Console-specific fields
            if meta.platform.upper().strip() not in ("PC", "MAC", "LINUX", "EMULATOR"):
                game_system = meta.game_system
                game_region = meta.game_region
                destravamento = meta.container.upper() if meta.container.upper() in ("NSP", "XCI", "NSZ", "XCZ", "LT", "JTAG/RGH") else ""
                if game_system:
                    data["sistema"] = game_system
                if game_region:
                    data["regiao"] = game_region
                if destravamento:
                    data["destravamento"] = destravamento

        elif category in ("MOVIE", "TV"):
            width, height = self.get_resolution(meta)
            hours, minutes = self.get_runtime(meta)

            data.update(
                {
                    "audio": await payload_preview.unless_asked(self.get_audio(meta)),
                    "codecaudio": self.get_audio_codec(meta),
                    "codecvideo": self.get_video_codec(meta),
                    "duracaoHR": str(hours),
                    "duracaoMIN": str(minutes),
                    "duracaotipo": "selectbox",
                    "fichatecnica": await self.build_description(meta),
                    "idioma": self.get_languages(meta),
                    "imdblink": self.get_imdblink(meta),
                    "qualidade": self.get_bitrate(meta),
                    "release": meta.service_longname,
                    "remaster_title": self.build_remaster_title(meta),
                    "resolucaoh": height,
                    "resolucaow": width,
                    "sinopse": await payload_preview.unless_asked(self.get_overview(meta)),
                    "tipolegenda": await payload_preview.unless_asked(self.get_subtitle(meta)),
                    "title": original_title,
                    "titulobrasileiro": brazilian_title,
                    "traileryoutube": self.get_trailer(meta),
                }
            )

            # These fields are common in movies and TV shows, even if it's anime
            if category == "MOVIE":
                data["adulto"] = self.get_adulto(meta)
                if meta.anime:
                    # The anime form has only "Criador".
                    data["diretor"] = await payload_preview.unless_asked(self.get_credits(meta, "creator"))
                else:
                    # The movie form's "Diretor" is the optional "diretorserie"; it has no "diretor" field.
                    data["diretorserie"] = await self.get_credits(meta, "director", ask_if_missing=False)

            if category == "TV":
                data.update(
                    {
                        "diretor": await payload_preview.unless_asked(self.get_credits(meta, "creator")),
                        "tipo": "episode" if meta.tv_pack == 0 else "season",
                        "season": meta.season_int,
                        "episode": meta.episode_int,
                    }
                )

            # These fields are common in movies and TV shows, if not Anime
            if not meta.anime:
                data.update(
                    {
                        "validimdb": "yes",
                        "imdbrating": self.get_imdb_rating(meta),
                        "elenco": await payload_preview.unless_asked(self.get_credits(meta, "cast")),
                    }
                )
                if category == "MOVIE":
                    data.update(
                        {
                            "datalancamento": self.get_release_date(),
                        }
                    )

                if category == "TV":
                    # Convert country code to name
                    country_list = [country.name for code in self.main_tmdb_data.get("origin_country", []) if (country := pycountry.countries.get(alpha_2=code))]
                    series_directors = self._collect_credit_names(list(meta.tmdb_directors or meta.imdb_info.get("directors", [])), 1)
                    data.update(
                        {
                            "network": ", ".join([p.get("name", "") for p in self.main_tmdb_data.get("networks", [])]) or "",  # Optional
                            "numtemporadas": self.main_tmdb_data.get("number_of_seasons", ""),  # Optional
                            "datalancamento": self.get_release_date(),
                            "pais": ", ".join(country_list),  # Optional
                            "diretorserie": ", ".join(series_directors),  # Optional
                            "avaliacao": self.get_rating(),  # Optional
                        }
                    )

            # Anime-specific data
            if meta.anime:
                if category == "MOVIE":
                    data.update(
                        {
                            "tipo": "movie",
                        }
                    )
                if category == "TV":
                    data.update(
                        {
                            "adulto": self.get_adulto(meta),
                        }
                    )
        elif category == "XXX":
            width, height = self.get_resolution(meta)
            hours, minutes = self.get_runtime(meta)
            if meta.year is not None:
                year = str(meta.year)
            else:
                year = await payload_preview.unless_asked(
                    ask(
                        meta,
                        Question(
                            key="bjshare.year",
                            kind="text",
                            prompt=f'{self.tracker}: Argumento "--year" não fornecido. Digite o ano do upload',
                            title="Ano",
                            hint='Argumento "--year" não fornecido. Digite o ano do upload.',
                            placeholder="ex.: 2024",
                            summary={"Tracker": self.tracker, "Release": meta.name or meta.title, "Ano": ""},
                            focus="Ano",
                            tracker=self.tracker,
                            validate=_validate_year,
                        ),
                    )
                )

            data.update(
                {
                    "adulto": 1,
                    "audio": "Outro",
                    "codecaudio": self.get_audio_codec(meta),
                    "codecvideo": self.get_video_codec(meta),
                    "diretorserie": "",
                    "duracaoHR": str(hours),
                    "duracaoMIN": str(minutes),
                    "duracaotipo": "selectbox",
                    "elenco": await payload_preview.unless_asked(self.get_credits(meta, "cast")),
                    "fichatecnica": await self.build_description(meta),
                    "idioma": "Inglês",
                    "qualidade": self.get_bitrate(meta),
                    "release": "",
                    "remaster_title": "",
                    "resolucaoh": height,
                    "resolucaow": width,
                    "sinopse": "",
                    "year": year,
                    "title": await payload_preview.unless_asked(self.get_xxx_title(meta)),
                }
            )
        # Anon
        anon = not (meta.anon == 0 and not self.config["TRACKERS"][self.tracker].get("anon", False))
        if anon:
            data.update({"anonymous": "on"})
            if self.config["TRACKERS"][self.tracker].get("show_group_if_anon", False):
                data.update({"anonymousshowgroup": "on"})

        # Internal
        if self.is_internal_upload(meta):
            data.update(
                {
                    "internalrel": 1,
                }
            )

        # Repack
        if meta.repack:
            data.update({"repack": "on"})

        # Only upload images if not debugging
        if not meta.debug:
            data.update(
                {
                    "image": await self.get_cover(meta),
                }
            )
            if not meta.audiobook:
                data.update(
                    {
                        "screenshots[]": await self.get_screenshots(meta),
                    }
                )

        return data

    def get_year(self, meta: Meta) -> str:
        """
        Returns the year of the release.

        For Movies:
            - Standard year
        For TV Shows:
            - The year the episode/season aired.
        """
        year = str(meta.year) if meta.year is not None else "N/A"
        if meta.category == "MOVIE":
            return year

        imdb_info: dict[str, Any] = meta.imdb_info
        imdb_tv_year = imdb_info.get("tv_year", "")
        tvdb_episode_year = meta.tvdb_episode_year

        if tvdb_episode_year and tvdb_episode_year.isdigit():
            return tvdb_episode_year

        if imdb_tv_year and str(imdb_tv_year).isdigit():
            return str(imdb_tv_year)

        return year

    def get_adulto(self, meta: Meta) -> str:
        """
        Check for adult classification eligibility.
        """
        adult_yes = "1"
        adult_no = "2"

        if meta.category == "XXX":
            return adult_yes

        # The anime form asks whether it is an adult anime: hentai is.
        if meta.anime:
            genres = meta.combined_genres if isinstance(meta.combined_genres, list) else [meta.combined_genres]
            if any("hentai" in str(genre).casefold() for genre in [*meta.genres, *meta.keywords, *genres]):
                return adult_yes

        return adult_no

    def get_imdblink(self, meta: Meta) -> str:
        """
        Get the media identifier for the upload.
        Uses the identifier from an existing BJShare group when available, then
        falls back to IMDb and TMDb metadata.

        Accepted formats:
            IMDb: tt12345
            TMDb: movie/12345 or tv/12345
        """
        if BJShare.database_identifier:
            return BJShare.database_identifier

        if meta.imdb_tt:
            return meta.imdb_tt

        category = (meta.category).upper()
        tmdb_id = meta.tmdb_id

        if category in ["MOVIE", "TV"] and tmdb_id:
            return f"{category}/{tmdb_id}".lower()

        return ""

    async def get_overview(self, meta: Meta | None = None) -> str:
        database_overview = BJShare.database_overview
        if database_overview:
            logger.debug(f"{self.tracker}: Using database overview: {database_overview[:50]}...")
            return database_overview

        overview = self.main_tmdb_data.get("overview", "")
        if isinstance(overview, str) and overview.strip():
            return overview

        if meta is None:
            return "N/A"

        logger.info(f"{self.tracker}: [bold red]Sinopse não encontrada no TMDb. Por favor, insira manualmente.[/bold red]")
        synopsis = await ask(
            meta,
            Question(
                key="bjshare.synopsis",
                kind="text",
                prompt=f"{self.tracker}: Digite a sinopse (deixe em branco para enviar como N/A)",
                title="Sinopse",
                default="N/A",
                hint="Sinopse não encontrada no TMDb. Deixe em branco para enviar como N/A.",
                placeholder="Digite a sinopse",
                summary={"Tracker": self.tracker, "Release": meta.name or meta.title, "Sinopse": ""},
                focus="Sinopse",
                tracker=self.tracker,
            ),
        )
        return synopsis or ""

    def check_data(self, meta: Meta, data: dict[str, Any]) -> str:
        category = meta.category
        if category in ("TV", "MOVIE"):
            if not meta.debug and len(data["screenshots[]"]) < 2:
                return "The number of successful screenshots uploaded is less than 2."

            if any(value == "skipped" for value in (data.get("diretor"), data.get("elenco"), data.get("creators"))):
                return "Missing required credits information (director/cast/creator)."

            if not data.get("imdblink"):
                return "Missing IMDb or TMDb identifier."

        if category == "GAME":
            if not data.get("plataforma"):
                return "Missing game platform."
            if not meta.debug and len(data.get("screenshots[]", [])) < 2:
                return "The number of successful screenshots uploaded is less than 2."

        if category == "BOOK" and not data.get("formato"):
            return "Missing compatible ebook format."

        return ""

    async def upload(self, meta: Meta):
        if getattr(meta, "skipping", None) == self.tracker:
            return False

        data = await self.get_data(meta)
        if getattr(meta, "skipping", None) == self.tracker:
            return False

        issue = self.check_data(meta, data)
        if issue:
            meta.tracker_status[self.tracker]["status_message"] = f"data error - {issue}"
            return False
        return await self.cookie_auth_uploader.handle_upload(
            meta=meta,
            tracker=self.tracker,
            source_flag=self.source_flag,
            torrent_url=self.torrent_url,
            data=data,
            torrent_field_name="file_input",
            upload_cookies=self.session.cookies,
            upload_url=f"{self.base_url}/upload.php",
            id_pattern=r"torrentid=(\d+)",
            success_text="action=download&id=",
        )
