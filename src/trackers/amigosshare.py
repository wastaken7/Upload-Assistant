# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import platform
import re
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from io import BytesIO
from pathlib import Path
from typing import Any, TypeIs, cast
from urllib.parse import urlparse

import aiofiles
import httpx
import langcodes
from langcodes import tag_parser
from PIL import Image

from src import language_names, payload_preview
from src.artwork import download_public_image, is_valid_cover_image
from src.cogs.redaction import Redaction
from src.console import logger
from src.description_review import get_base_description
from src.genre_map import ENG_TO_PTBR_GENRE_MAP
from src.get_desc import DescriptionBuilder
from src.languages import languages_manager
from src.manual_input import Question, ask, choices_from, has_answer
from src.manual_questions import game_platform
from src.mediainfo import MediaInfo
from src.meta import Meta
from src.screenshot_manifest import files as manifest_files
from src.trackers.common import Common

type FormData = dict[str, str | list[str]]
type FilePart = tuple[str, bytes, str]


def _is_str_dict(val: object) -> TypeIs[dict[str, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


# Category IDs of the site. Movies and series are named by the site from the .torrent and MediaInfo;
# anime has no category of its own: it is a series (or movie) with the Anime genre.
VIDEO_CATEGORY_IDS = {"MOVIE": 4, "TV": 3}
SEARCH_CATEGORY_IDS = {"MOVIE": 4, "TV": 3, "BOOK": 5, "GAME": 7, "XXX": 2}
BOOK_CATEGORY_IDS = {"audiobook": 56, "comic": 20, "manga": 57, "magazine": 62, "book": 58}
ADULT_STUDIOS_ID = 42
GAME_PLATFORM_IDS = {
    "PC": 34,
    "MAC": 36,
    "ANDROID": 49,
    "MOBILE": 49,
    "PS1": 81,
    "PS2": 82,
    "PS3": 39,
    "PS4": 33,
    "PS5": 64,
    "PSP": 50,
    "XBOX": 83,
    "X360": 41,
    "NES": 72,
    "SNES": 73,
    "N64": 74,
    "GAMECUBE": 75,
    "WII": 45,
    "SWITCH": 32,
    "SWITCH2": 65,
    "GBA": 77,
    "NDS": 46,
    "DS": 46,
    "DREAMCAST": 80,
    "EMULATOR": 87,
}
# Console games are titled "Name [Year]"; PC games "Name [Release]" (rule 6.4).
COMPUTER_PLATFORMS = frozenset({"PC", "MAC"})

# Option names of the site's characteristics, sent by name as `attributes[type][]`. A name the site does
# not have is refused (422), so only names from these lists are sent. The types are the API's search
# names, not the web form's: `languages` and `source`, where the form says `language` and `resolution`.
VIDEO_GENRES = (
    "Animação",
    "Anime",
    "Aventura",
    "Ação",
    "Biografia",
    "Comédia",
    "Crime",
    "Curta-Metragem",
    "Documentário",
    "Drama",
    "Esporte",
    "Família",
    "Fantasia",
    "Faroeste",
    "Ficção Científica",
    "Filme de TV",
    "Game Show",
    "Guerra",
    "História",
    "Infantil",
    "Mistério",
    "Musical",
    "Música",
    "Novela",
    "Programa de TV",
    "Reality Show",
    "Romance",
    "Suspense",
    "Talk Show",
    "Terror",
    "Thriller",
    "Tokusatsu",
)
LANGUAGES = (
    "Alemão",
    "Búlgaro",
    "Chinês",
    "Coreano",
    "Dinamarquês",
    "Espanhol",
    "Finlandês",
    "Francês",
    "Hindi",
    "Holandês",
    "Indonésio",
    "Inglês",
    "Italiano",
    "Japonês",
    "Norueguês",
    "Outros",
    "Polonês",
    "Português (Brasil)",
    "Português (Portugal)",
    "Russo",
    "Sueco",
    "Tailandês",
    "Turco",
)
# IGDB genres (lowercase) to the site's game genres.
GAME_GENRES = {
    "shooter": "Tiro",
    "role-playing (rpg)": "RPG",
    "role-playing": "RPG",
    "rpg": "RPG",
    "puzzle": "Quebra-cabeça",
    "racing": "Corrida",
    "sport": "Esportes",
    "sports": "Esportes",
    "simulator": "Simulação",
    "simulation": "Simulação",
    "strategy": "Estratégia",
    "real time strategy (rts)": "Estratégia em tempo real",
    "turn-based strategy (tbs)": "Estratégia por turnos",
    "tactical": "Tático",
    "platform": "Plataforma",
    "music": "Música",
    "point-and-click": "Point-and-click",
    "visual novel": "Visual novel",
    "arcade": "Arcade",
    "adventure": "Aventura",
    "fighting": "Luta",
    "indie": "Indie",
    "moba": "MOBA",
    "pinball": "Pinball",
    "quiz/trivia": "Quiz",
    "hack and slash/beat 'em up": "Hack and slash/Beat 'em up",
    "card & board game": "Cartas e tabuleiro",
}
GAME_TYPES = ("Jogo", "Jogo com DLC", "DLC", "Atualização", "Emulador", "Mod ou Port")
GAME_SUBCATEGORY_TYPES = {"full_game": "Jogo", "full_game_dlc": "Jogo com DLC", "dlc": "DLC", "update": "Atualização"}
GAME_CONTAINERS = {
    ".iso": "ISO",
    ".exe": "Instalador (EXE)",
    ".dmg": "DMG",
    ".app": "APP",
    ".apk": "APK",
    ".xapk": "XAPK/APKS",
    ".apks": "XAPK/APKS",
    ".pkg": "PKG",
    ".nsp": "NSP",
    ".nsz": "NSZ",
    ".xci": "XCI",
    ".xcz": "XCZ",
    ".nds": "NDS",
    ".cso": "CSO",
    ".pbp": "PBP",
    ".wbfs": "WBFS",
    ".rvz": "RVZ",
    ".chd": "CHD",
    ".cue": "BIN/CUE",
    ".gdi": "CDI/GDI",
    ".cdi": "CDI/GDI",
}
BOOK_CONTAINERS = {
    ".azw3": "AZW3",
    ".doc": "DOC/DOCX",
    ".docx": "DOC/DOCX",
    ".epub": "EPUB",
    ".kfx": "KFX",
    ".mobi": "MOBI",
    ".pdf": "PDF",
    ".cbr": "CBR",
    ".cbz": "CBZ",
    ".jpg": "JPG",
    ".m4b": "M4B",
    ".mp3": "MP3",
}
ORIENTATIONS = ("Hétero", "Gay", "Lésbico", "Trans")
ADULT_CONTAINERS = ("AVI", "ISO", "MKV", "MOV", "MP4", "TS", "WMV")
ADULT_QUALITIES = ("WEB-DL", "WEBRip", "Encode", "REMUX", "Full Disc", "HDTV", "DVDrip", "BRRip", "HDrip", "SDTV", "DVD")
ADULT_VIDEO_CODECS = ("H264", "H265", "AV1", "VC-1", "MPEG-1", "MPEG-2", "MPEG-4", "Windows Media Video")
ADULT_AUDIO_CODECS = ("AAC", "AC3", "E-AC-3", "DTS", "FLAC", "OPUS", "PCM", "MPEG Layer-3 (MP3)", "Vorbis", "Windows Media Audio", "Outros")
VIDEO_RESOLUTIONS = ("2160p", "1080p", "720p", "480p")

# Fewest and most screenshots the upload form takes per category.
SCREENSHOT_LIMITS = {"MOVIE": (2, 6), "TV": (2, 6), "GAME": (2, 6), "BOOK": (0, 6), "XXX": (2, 6)}
MAX_IMAGE_BYTES = 50 * 1024 * 1024
# The site's `MediaInfoReport::MAX_BYTES`: a longer `mediainfo` text cannot be read.
MAX_MEDIAINFO_BYTES = 512 * 1024

PENDING_NOTE = " It waits for moderation before it is published."

VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".m4v", ".mov", ".mpg", ".mpeg", ".vob", ".wmv", ".flv", ".asf", ".rmvb", ".rm", ".divx"})
SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass"})
ARCHIVE_EXTENSIONS = frozenset({".rar", ".zip", ".7z", ".tar", ".gz"})
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
REMOTE_IMAGE_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


def normalize_option(value: str) -> str:
    """Compare option names the way the upload form does: without accents or case."""
    decomposed = unicodedata.normalize("NFD", str(value))
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold().strip()


def find_options(options: Iterable[str], names: Iterable[str]) -> list[str]:
    """The site's spelling of each name in ``names`` that ``options`` has, in that order."""
    known = {normalize_option(option): option for option in options}
    found: list[str] = []
    for name in names:
        option = known.get(normalize_option(name))
        if option is not None and option not in found:
            found.append(option)
    return found


def language_code(value: str) -> str:
    """The two-letter code of a language name or code, or '' when unknown."""
    value = str(value or "").strip()
    if not value:
        return ""
    try:
        is_code = re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]+)*", value)
        language = str((langcodes.Language.get(value) if is_code else language_names.find(value)).language or "")
    except tag_parser.LanguageTagError, LookupError, ValueError:
        return ""
    return "no" if language in ("nb", "nn") else language


def site_language(value: str) -> str:
    """A language as the site names it ("Português (Brasil)", "Inglês"), or "Outros"."""
    code = language_code(value)
    if not code:
        return ""
    if code == "pt":
        is_portugal = re.search(r"[-_ (](?:pt|portugal)\)?$", str(value).strip(), re.IGNORECASE)
        return "Português (Portugal)" if is_portugal else "Português (Brasil)"
    name = language_names.language_name(langcodes.Language.get(code), "pt")
    return (find_options(LANGUAGES, [name]) or ["Outros"])[0]


def format_description(description: str, base_url: str) -> str:
    """Adapt BBCode to what the site renders, dropping images hosted elsewhere (they are refused)."""
    host = urlparse(base_url).netloc

    def is_site_image(url: str) -> bool:
        parsed = urlparse(url.strip())
        return parsed.netloc == host or (not parsed.netloc and parsed.path.startswith("/storage/"))

    def keep_image(match: re.Match[str]) -> str:
        return f"[img]{match.group(2).strip()}[/img]" if is_site_image(match.group(2)) else ""

    sizes = {"1": 22, "2": 20, "3": 18, "4": 16, "5": 14, "6": 12}
    description = re.sub(r"\[img(=[^\]]*)?\](.*?)\[/img\]", keep_image, description, flags=re.IGNORECASE | re.DOTALL)
    description = re.sub(r"\[url=[^\]]*\]\s*\[/url\]", "", description, flags=re.IGNORECASE)
    description = re.sub(r"\[h([1-6])\](.*?)\[/h\1\]", lambda m: f"[size={sizes[m.group(1)]}][b]{m.group(2)}[/b][/size]", description, flags=re.IGNORECASE | re.DOTALL)
    # The site only accepts sizes from 8 to 36.
    description = re.sub(r"\[size=(\d+)\]", lambda m: f"[size={min(max(int(m.group(1)), 8), 36)}]", description, flags=re.IGNORECASE)
    description = re.sub(r"\[align=center\](.*?)\[/align\]", r"[center]\1[/center]", description, flags=re.IGNORECASE | re.DOTALL)
    description = re.sub(r"\[pre\](.*?)\[/pre\]", r"[code]\1[/code]", description, flags=re.IGNORECASE | re.DOTALL)
    description = re.sub(r"\[/td\]", " ", description, flags=re.IGNORECASE)
    description = re.sub(r"\[/?(?:align(?:=[^\]]*)?|font(?:=[^\]]*)?|table|tr|td|th|user|note|alert|left|right)\]", "", description, flags=re.IGNORECASE)
    return re.sub(r"\n{3,}", "\n\n", description).strip()


def retry_after_seconds(value: str | None, default: float = 5.0, maximum: float = 60.0) -> float:
    """Seconds to wait from a Retry-After header, which holds either seconds or an HTTP date."""
    value = str(value or "").strip()
    if not value:
        return default
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except TypeError, ValueError:
            return default
    return min(max(seconds, 0.0), maximum)


def error_text(body: Any, fallback: str) -> str:
    """API errors as one line: field errors ({"errors": {field: [..]}}), then the problem's detail or title."""
    if not isinstance(body, dict):
        return fallback
    problem = cast(dict[str, Any], body)
    errors = problem.get("errors")
    if isinstance(errors, dict) and errors:
        parts: list[str] = []
        for field_name, messages in cast(dict[str, Any], errors).items():
            text = " ".join(str(message) for message in cast(list[Any], messages)) if isinstance(messages, list) else str(messages)
            parts.append(f"{field_name}: {text}")
        return "; ".join(parts)
    return str(problem.get("detail") or problem.get("message") or problem.get("title") or fallback)


def response_json(response: httpx.Response) -> Any:
    """The JSON body, or None when it is empty or not JSON (the API answers unknown fields with an empty 200)."""
    if not response.content.strip():
        return None
    try:
        return response.json()
    except ValueError:
        return None


class AmigosShare:
    """
    Amigos Share Club (ASC) is a Brazilian private tracker for movies, TV, anime, books, games and adult content.
    It has an integrations API (`/api/v1`, OpenAPI at `/api/v1/openapi.yaml`) authenticated with a key from
    Configurações > Integrações, sent as `Authorization: Bearer`. Rules: https://amigos-share.club/regras
    """

    auth_type = "other_api"
    tracker = "AMIGOSSHARE"
    display_name = "Amigos Share Club"
    # The `info.source` the site writes into every uploaded .torrent: with it the local copy has the site's info hash,
    # so the fallback seed (when the site's .torrent cannot be downloaded) joins the torrent's swarm.
    source_flag = "amigos-share.club"
    banned_groups: tuple[str, ...] = ()
    base_url = "https://amigos-share.club"
    api_url = f"{base_url}/api/v1"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("MOVIE", "TV", "BOOK", "GAME", "XXX")
    tracker_urls = ("amigos-share.club",)
    allows_bloated_audio = True

    # Rule 5.5 (all torrents), 5.12 (books) and 5.16 (adult videos).
    minimum_size = 20 * 1024 * 1024
    minimum_book_size = 1024 * 1024
    minimum_adult_size = 100 * 1024 * 1024
    upload_timeout = 180.0
    # The seed reaches the site a few seconds after the client adds it; each release call counts as a search.
    release_timeout = 120.0
    release_poll = 10.0
    # Each results page counts as one search (30 a minute), so a broad title stops here.
    search_pages = 2

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.tracker_config: dict[str, Any] = cast(dict[str, Any], config.get("TRACKERS", {}).get(self.tracker, {}))
        self.api_key = str(self.tracker_config.get("api_key") or "").strip()
        self.common = Common(config)
        self.user_agent = f"Upload-Assistant ({platform.system()} {platform.release()})"
        self.session = httpx.AsyncClient(headers={"User-Agent": self.user_agent}, timeout=60.0)

    def api_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}

    # Category and fields

    async def get_category_id(self, meta: Meta) -> int:
        if meta.category in VIDEO_CATEGORY_IDS:
            return VIDEO_CATEGORY_IDS[meta.category]
        if meta.category == "BOOK":
            kind = next((kind for kind in ("audiobook", "comic", "manga", "magazine") if getattr(meta, kind, False)), "book")
            return BOOK_CATEGORY_IDS[kind]
        if meta.category == "GAME":
            platform_code = await game_platform(meta, tracker=self.tracker, supported=GAME_PLATFORM_IDS, default="PC")
            return GAME_PLATFORM_IDS.get(platform_code, GAME_PLATFORM_IDS["PC"])
        return ADULT_STUDIOS_ID

    async def get_name(self, meta: Meta) -> str:
        """The post title is the work's name (rule 6), not the release name, which stays in the files."""
        if meta.manual_name is not None:
            return meta.manual_name.strip()
        if meta.category == "BOOK":
            return " - ".join(part for part in (meta.author.strip(), meta.title.strip()) if part)
        if meta.category == "GAME":
            if (meta.platform or "PC").upper() in COMPUTER_PLATFORMS:
                release = (meta.tag or "").lstrip("-").strip()
                return f"{meta.title} [{release}]" if release else meta.title
            return f"{meta.title} [{meta.year}]" if meta.year else meta.title
        if meta.category == "XXX":
            return " - ".join(part for part in (str(meta.publisher or "").strip(), meta.title.strip()) if part)
        return meta.title.strip()

    def tmdb_code(self, meta: Meta) -> str:
        """`movie/<id>` or `tv/<id>`: TMDB numbers movies and series apart, and the site refuses a bare id (422)."""
        return f"{'movie' if meta.category == 'MOVIE' else 'tv'}/{meta.tmdb_id}"

    def file_paths(self, meta: Meta) -> list[Path]:
        return [Path(str(path)) for path in meta.filelist or []]

    def is_single_adult_video(self, meta: Meta) -> bool:
        """One adult video: the site reads its quality and codecs from the MediaInfo and refuses it without one."""
        return meta.category == "XXX" and sum(path.suffix.casefold() in VIDEO_EXTENSIONS for path in self.file_paths(meta)) == 1

    def get_audio_channels(self, meta: Meta) -> str:
        """Portuguese audio decides the audio type (rule 16.12); without it, Portuguese subtitles mean "Legendado"."""
        # Names and codes ("Portuguese", "por", "pt-BR") all reduce to one language code.
        audio = {language_code(str(language)) or str(language).casefold() for language in meta.audio_languages or []}
        if "pt" in audio:
            if language_code(meta.original_language or "") == "pt":
                return "Nacional"
            others = audio - {"pt"}
            if len(others) > 1:
                return "Multi-Audio"
            return "Dual-Audio" if others else "Dublado"
        return "Legendado" if self.has_portuguese_subtitles(meta) else "Original"

    def has_portuguese_subtitles(self, meta: Meta) -> bool:
        subtitles = meta.subtitle_languages if isinstance(meta.subtitle_languages, list) else [meta.subtitle_languages or ""]
        return any(language_code(str(language)) == "pt" for language in subtitles)

    def video_genres(self, meta: Meta) -> list[str]:
        names: list[str] = ["Anime"] if meta.anime else []
        for genre in meta.genres or []:
            names.extend(ENG_TO_PTBR_GENRE_MAP.get(part) or part for part in re.split(r"\s*&\s*", str(genre).strip().casefold()))
        return find_options(VIDEO_GENRES, names)

    def game_genres(self, meta: Meta) -> list[str]:
        names = [GAME_GENRES.get(str(genre).strip().casefold(), str(genre)) for genre in meta.genres or []]
        return find_options(GAME_GENRES.values(), names)

    def content_languages(self, meta: Meta) -> list[str]:
        """Languages of a book, from its metadata."""
        names = [site_language(str(language)) for language in (meta.book_language_iso, meta.book_language) if language]
        return list(dict.fromkeys(name for name in names if name))[:1]

    def adult_quality(self, meta: Meta) -> list[str]:
        if meta.is_disc:
            return ["Full Disc"]
        qualities = {"WEBDL": "WEB-DL", "WEBRIP": "WEBRip", "ENCODE": "Encode", "REMUX": "REMUX", "HDTV": "HDTV", "DVDRIP": "DVDrip"}
        quality = qualities.get(str(meta.type or "").upper())
        return [quality] if quality else []

    def video_codec(self, meta: Meta) -> list[str]:
        codec = f"{meta.video_codec} {meta.video_encode}".upper()
        if any(term in codec for term in ("HEVC", "265")):
            return ["H265"]
        if any(term in codec for term in ("AVC", "264")):
            return ["H264"]
        return [name for term, name in (("AV1", "AV1"), ("VC-1", "VC-1"), ("MPEG-2", "MPEG-2"), ("MPEG-4", "MPEG-4"), ("XVID", "MPEG-4")) if term in codec][:1]

    def audio_codec(self, meta: Meta) -> list[str]:
        audio = str(meta.audio or "").upper()
        codecs = (
            ("TRUEHD", "Outros"),
            ("DTS", "DTS"),
            ("DD+", "E-AC-3"),
            ("DD", "AC3"),
            ("AAC", "AAC"),
            ("FLAC", "FLAC"),
            ("PCM", "PCM"),
            ("OPUS", "OPUS"),
            ("MP3", "MPEG Layer-3 (MP3)"),
        )
        return [name for term, name in codecs if term in audio][:1]

    def video_resolution(self, meta: Meta) -> str:
        """The site's resolution buckets: 4K, 1080p, 720p and SD."""
        match = re.match(r"(\d+)", str(meta.resolution or ""))
        height = int(match.group(1)) if match else 0
        if height >= 2160 or str(meta.resolution or "").upper() in ("4K", "4320P"):
            return "2160p"
        return "1080p" if height >= 1080 else "720p" if height >= 720 else "480p" if height else ""

    def extension_options(self, meta: Meta, mapping: dict[str, str]) -> list[str]:
        paths = self.file_paths(meta) or [Path(str(meta.path or ""))]
        return list(dict.fromkeys(mapping[path.suffix.casefold()] for path in paths if path.suffix.casefold() in mapping))

    async def choose(self, meta: Meta, key: str, label: str, options: Sequence[str], found: list[str], *, multiple: bool = False, default: str | None = None) -> list[str]:
        """An answer given for ``key``, else the options derived from the release, else asked for; [] when there is none."""
        found = find_options(options, found)
        found = found if multiple else found[:1]
        if found and not has_answer(meta, key):
            return found
        # A given answer wins over the derived options, which stay the default if it is not valid.
        fallback: Any = (found if multiple else found[0]) if found else default
        answer = await ask(
            meta,
            Question(
                key=key,
                kind="multi_choice" if multiple else "choice",
                prompt=f"{self.tracker}: Select {label}",
                title=f"{self.display_name}: {label}",
                choices=choices_from(list(options)),
                default=fallback,
                hint="The release metadata did not fill in this required field.",
                summary={"Tracker": self.tracker, "Release": meta.name or meta.title},
                tracker=self.tracker,
                unattended="default" if fallback else "skip_tracker",
            ),
        )
        if not answer:
            return found
        return find_options(options, answer if isinstance(answer, list) else [str(answer)])

    # Shared upload pieces

    async def get_mediainfo_text(self, meta: Meta) -> str:
        if meta.is_disc == "BDMV":
            return await self.common.get_bdmv_mediainfo(meta)
        mediainfo_path = Path(meta.base_dir) / "tmp" / meta.uuid / "MEDIAINFO_CLEANPATH.txt"
        if not mediainfo_path.is_file():
            return ""
        async with aiofiles.open(mediainfo_path, encoding="utf-8") as mediainfo_file:
            report = await mediainfo_file.read()
        videos = [path for path in self.file_paths(meta) if path.suffix.casefold() in VIDEO_EXTENSIONS]
        if meta.category not in VIDEO_CATEGORY_IDS or len(videos) < 2:
            return report
        # A pack takes the folder's MediaInfo (rule 15.2.23): one report per video, which the site splits on `General`.
        reports = await asyncio.gather(*(asyncio.to_thread(MediaInfo.parse, str(video), output="STRING", full=False) for video in videos))
        folder = "\n\n".join(str(text).replace(str(video), video.name) for text, video in zip(reports, videos, strict=True))
        if len(folder.encode()) > MAX_MEDIAINFO_BYTES:
            # The site's season checks then skip the pack, but the field takes no more.
            logger.warning(f"[yellow]{self.tracker}: The pack's MediaInfo passes 512 KB; sending the first video's report only.[/yellow]")
            return report
        return folder

    async def get_bdinfo_summary(self, meta: Meta) -> str:
        summary_path = Path(meta.base_dir) / "tmp" / meta.uuid / "BD_SUMMARY_00.txt"
        if meta.is_disc != "BDMV" or not summary_path.is_file():
            return ""
        async with aiofiles.open(summary_path, encoding="utf-8") as summary_file:
            return (await summary_file.read()).strip()

    async def get_screenshots(self, meta: Meta, limit: int) -> list[FilePart]:
        """Local screenshots, or the release's remote images (game screenshots) when none were taken."""
        images: list[FilePart] = []
        for path in manifest_files(meta.base_dir, meta.uuid, "main"):
            if len(images) >= limit:
                return images
            content_type = IMAGE_TYPES.get(path.suffix.casefold())
            if content_type and 0 < path.stat().st_size <= MAX_IMAGE_BYTES:
                async with aiofiles.open(path, "rb") as image_file:
                    images.append((path.name, await image_file.read(), content_type))
        if images:
            return images

        for index, image in enumerate(meta.image_list or []):
            if len(images) >= limit:
                break
            # Checks every redirect target and stops reading at the artwork size limit.
            content = await download_public_image(str(image.get("raw_url") or image.get("img_url") or ""))
            if not content:
                continue
            with Image.open(BytesIO(content)) as decoded:
                extension = REMOTE_IMAGE_FORMATS.get(str(decoded.format))
            if extension:
                images.append((f"screenshot_{index + 1}{extension}", content, IMAGE_TYPES[extension]))
        return images

    async def get_cover_file(self, meta: Meta) -> FilePart | None:
        path = Path(meta.artwork_path) if meta.artwork_path else None
        if path is None or path.suffix.casefold() not in IMAGE_TYPES or not await asyncio.to_thread(is_valid_cover_image, path):
            return None
        async with aiofiles.open(path, "rb") as cover_file:
            return (path.name, await cover_file.read(), IMAGE_TYPES[path.suffix.casefold()])

    def signature(self, meta: Meta) -> str:
        return f"[center][url=https://github.com/wastaken7/Upload-Assistant][size=13]{meta.ua_signature}[/size][/url][/center]"

    async def build_description(self, meta: Meta) -> str:
        """Videos need no description of their own (rule 6.7); other categories need one in Portuguese (6.8)."""
        builder = DescriptionBuilder(self.tracker, self.config, "pt-BR")
        parts: list[str] = []
        if meta.category == "BOOK":
            parts.append(builder._build_book_desc_section(meta, table=False))
        elif meta.category == "GAME":
            parts.append(builder._build_game_desc_section(meta, table=False))

        user_description = get_base_description(meta).strip() or (await builder.get_user_description(meta)).strip()
        if user_description:
            parts.append(user_description)
        if bdinfo := await self.get_bdinfo_summary(meta):
            parts.append(f"[spoiler=BDInfo][code]{bdinfo}[/code][/spoiler]")
        parts.append(self.signature(meta))
        return format_description("\n\n".join(part for part in parts if part.strip()), self.base_url)

    # Upload form

    async def category_fields(self, meta: Meta) -> FormData | None:
        """Fields of the category; None when a required one has no answer."""
        data: FormData = {}
        if meta.category in VIDEO_CATEGORY_IDS:
            # The site reads the release name, quality, codecs, languages and subtitles from the .torrent and MediaInfo.
            if meta.imdb_id:
                data["imdb_id"] = str(meta.imdb_tt)
            elif meta.tmdb_id:
                data["tmdb_code"] = self.tmdb_code(meta)
            if genres := self.video_genres(meta):
                data["attributes[genre][]"] = genres
            return data

        if meta.category == "BOOK":
            if meta.google_books_id:
                data["book_id"] = meta.google_books_id
            else:
                # Without a Google Books edition (or AniList entry, for manga) the site takes the book as having none.
                data["no_source"] = "1"
            containers = BOOK_CONTAINERS
            attributes = {
                "container": await self.choose(
                    meta, "amigosshare.container", "Formato", list(dict.fromkeys(containers.values())), self.extension_options(meta, containers), multiple=True
                ),
                "languages": await self.choose(meta, "amigosshare.language", "Idioma", LANGUAGES, self.content_languages(meta)),
            }
        elif meta.category == "GAME":
            if meta.igdb_id:
                data["igdb_id"] = str(meta.igdb_id)
            else:
                data["no_igdb"] = "1"
            attributes = {
                "container": await self.choose(
                    meta, "amigosshare.container", "Formato", list(dict.fromkeys(GAME_CONTAINERS.values())), self.extension_options(meta, GAME_CONTAINERS)
                ),
                "game_type": await self.choose(
                    meta, "amigosshare.game_type", "Tipo", GAME_TYPES, [GAME_SUBCATEGORY_TYPES.get(str(meta.game_subcategory or ""), "")], default="Jogo"
                ),
                "genre": await self.choose(meta, "amigosshare.genre", "Gêneros", list(GAME_GENRES.values()), self.game_genres(meta), multiple=True),
            }
        else:
            kind = str(meta.xxx_match.get("kind") or "") if meta.tpdb_id else ""
            if kind in ("scenes", "movies"):
                data["scene_source"] = "tpdb" if kind == "scenes" else "tpdb_movie"
                data["scene_id"] = meta.tpdb_id
            else:
                data["no_source"] = "1"
            resolution = self.video_resolution(meta) or (await self.choose(meta, "amigosshare.video_resolution", "Resolução", VIDEO_RESOLUTIONS, []) or [""])[0]
            if not resolution:
                return None
            data["video_resolution"] = resolution
            attributes = {
                "orientation": await self.choose(meta, "amigosshare.orientation", "Orientação", ORIENTATIONS, []),
                "container": await self.choose(
                    meta, "amigosshare.container", "Extensão", ADULT_CONTAINERS, self.extension_options(meta, {f".{name.casefold()}": name for name in ADULT_CONTAINERS})
                ),
                "source": await self.choose(meta, "amigosshare.resolution", "Qualidade", ADULT_QUALITIES, self.adult_quality(meta)),
                "video_codec": await self.choose(meta, "amigosshare.video_codec", "Codec de vídeo", ADULT_VIDEO_CODECS, self.video_codec(meta)),
                "audio_codec": await self.choose(meta, "amigosshare.audio_codec", "Codec de áudio", ADULT_AUDIO_CODECS, self.audio_codec(meta)),
            }
            if meta.publisher:
                # Studios are matched by the site; a name it does not have is refused with a 422 that names it.
                attributes["adult_studio"] = [str(meta.publisher).strip()]
            if meta.anime:
                attributes["genre"] = ["Hentai"]

        for kind, names in attributes.items():
            if not names:
                return None
            data[f"attributes[{kind}][]"] = names
        return data

    async def get_data(self, meta: Meta) -> FormData | None:
        """The upload fields; None (with the reason in the tracker status) when they cannot be completed."""
        tracker_status = meta.tracker_status.setdefault(self.tracker, {})
        data: FormData = {"category_id": str(await self.get_category_id(meta))}
        video = meta.category in VIDEO_CATEGORY_IDS
        # Movies and series are titled by the site from IMDb/TMDB, unless a title is given.
        if not video or meta.manual_name is not None:
            data["name"] = await self.get_name(meta)
        if meta.year:
            data["year"] = str(meta.year)
        data["anonymous"] = "1" if meta.anon or self.tracker_config.get("anon", False) else "0"
        if meta.personalrelease:
            data["personal_release"] = "1"
        data["description"] = await self.build_description(meta)

        if video or self.is_single_adult_video(meta):
            mediainfo = await self.get_mediainfo_text(meta)
            if not mediainfo:
                tracker_status["status_message"] = "data error - MediaInfo is required."
                return None
            data["mediainfo"] = mediainfo

        fields = await self.category_fields(meta)
        if fields is None:
            tracker_status["status_message"] = "data error - A required characteristic was not chosen."
            return None
        data.update(fields)
        return data

    def platform_supported(self, meta: Meta) -> bool:
        return (meta.platform or "").upper().strip() in GAME_PLATFORM_IDS

    async def preview_name(self, meta: Meta) -> str | payload_preview.Later:
        if meta.manual_name is None and meta.category in VIDEO_CATEGORY_IDS:
            return payload_preview.Later(payload_preview.FROM_TRACKER_NOTE)
        if meta.manual_name is None and meta.category == "GAME" and not self.platform_supported(meta):
            # PC titles carry the release group, console titles the year: the platform answer decides.
            return payload_preview.Later("Built after the game platform is chosen at upload time")
        return await self.get_name(meta)

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The upload fields as they are known before the category questions and MediaInfo."""
        video = meta.category in VIDEO_CATEGORY_IDS
        anonymous = bool(meta.anon) or bool(self.tracker_config.get("anon", False))
        category_id = await payload_preview.unless_asked(self.get_category_id(meta))
        data: dict[str, Any] = {
            "category_id": category_id if isinstance(category_id, payload_preview.Later) else str(category_id),
            "name": await self.preview_name(meta),
            "year": str(meta.year or ""),
            "anonymous": "1" if anonymous else "0",
        }
        if video:
            data["imdb_id" if meta.imdb_id else "tmdb_code"] = str(meta.imdb_tt) if meta.imdb_id else self.tmdb_code(meta) if meta.tmdb_id else ""
        specs = {
            "category_id": payload_preview.readonly("Category"),
            "name": payload_preview.text("Title"),
            "year": payload_preview.text("Year", numeric=True),
            "anonymous": payload_preview.flag("Anonymous"),
            "imdb_id": payload_preview.readonly("IMDb"),
            "tmdb_code": payload_preview.readonly("TMDB"),
        }
        deferred = {
            "attributes[...]": "Read by the site from the MediaInfo, or chosen from the release metadata at upload time",
            **({"mediainfo": "MediaInfo of the release; the site names the torrent from it and the .torrent"} if video else {}),
            "description": payload_preview.DESCRIPTION_NOTE,
            "screenshots[]": payload_preview.SCREENSHOTS_NOTE,
        }
        return payload_preview.describe(self.tracker, data, specs, deferred=deferred, name_key="name")

    # Checks and duplicates

    def rules(self, meta: Meta) -> list[str]:
        warnings: list[str] = []
        files = self.file_paths(meta)
        if meta.source_size and meta.source_size < self.minimum_size:
            warnings.append("Torrents smaller than 20 MB are only approved when the staff finds them relevant (rule 5.5).")
        if meta.category in ("MOVIE", "TV") and not meta.is_disc:
            extra = sorted({path.suffix.casefold() or path.name for path in files if path.suffix.casefold() not in VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS})
            if extra:
                warnings.append(f"Video torrents may only hold the video and .srt/.ass subtitles; found: {', '.join(extra)} (rule 15.2.16).")
            if str(meta.type or "").upper() in ("ENCODE", "WEBRIP") and "AV1" in f"{meta.video_codec} {meta.video_encode}".upper():
                warnings.append("AV1 encodes are not accepted (rule 15.2.4).")
            if str(meta.type or "").upper() == "REMUX" and self.get_audio_channels(meta) not in ("Dual-Audio", "Multi-Audio", "Nacional"):
                warnings.append("REMUX is only accepted with the official Brazilian Portuguese dub (DUAL or MULTi), unless it never had one (rule 15.2.6).")
        if meta.category != "GAME" and (archives := sorted({path.suffix.casefold() for path in files if path.suffix.casefold() in ARCHIVE_EXTENSIONS})):
            warnings.append(f"Archived files are only allowed in games; found: {', '.join(archives)} (rule 15.1.6).")
        return warnings

    async def get_additional_checks(self, meta: Meta) -> bool:
        if meta.category in ("MOVIE", "TV") and not meta.imdb_id and not meta.tmdb_id:
            logger.info(f"{self.tracker}: [bold red]Every movie and series must be linked to IMDb or TMDB (rule 6.3).[/bold red]")
            return False
        if meta.category == "GAME" and meta.platform and not self.platform_supported(meta):
            # Asking for another platform would file the release in the wrong category.
            logger.info(f"{self.tracker}: [bold red]The site has no category for the {meta.platform} platform.[/bold red]")
            return False
        if meta.category == "BOOK" and meta.source_size <= self.minimum_book_size:
            logger.info(f"{self.tracker}: [bold red]Books, manuals and e-books must be larger than 1 MB (rule 5.12).[/bold red]")
            return False
        if meta.category == "XXX" and meta.source_size < self.minimum_adult_size:
            logger.info(f"{self.tracker}: [bold red]Adult videos must be at least 100 MB (rule 5.16).[/bold red]")
            return False
        passed = True
        if self.tracker_config.get("check_for_rules", True) and (warnings := self.rules(meta)):
            logger.info(f"{self.tracker}: [red]Rule check returned the following warning(s):[/red]\n\n" + "\n\n".join(warnings))
            passed = False
        if meta.category in ("MOVIE", "TV"):
            if not meta.language_checked:
                await languages_manager.process_desc_language(meta, tracker=self.tracker)
            # Foreign content needs Brazilian Portuguese audio or subtitles (rule 15.2.11).
            if not await self.common.check_portuguese_video_requirements(meta, self.tracker):
                passed = False
        return passed

    def search_params(self, meta: Meta) -> dict[str, str]:
        params = {"categories[]": str(SEARCH_CATEGORY_IDS[meta.category]), "per_page": "100"}
        if meta.category in VIDEO_CATEGORY_IDS and (meta.imdb_id or meta.tmdb_id):
            if meta.imdb_id:
                params["imdb"] = str(meta.imdb_tt)
            else:
                params["tmdb"] = str(meta.tmdb_id)
        else:
            params["q"] = str(meta.title or meta.name or "")[:200]
        return params

    async def api_get(self, meta: Meta, path: str, params: dict[str, str]) -> dict[str, Any] | None:
        """A GET on the API; None (logged) on errors, an invalid key or the empty body of an unknown parameter."""
        try:
            response = await self.session.get(f"{self.api_url}{path}", params=params, headers=self.api_headers())
        except httpx.HTTPError as e:
            logger.info(f"{self.tracker}: Unable to reach the API: {e!r}", extra={"markup": False})
            return None
        body = response_json(response)
        if response.status_code == 200 and _is_str_dict(body):
            return body
        if response.status_code == 401:
            logger.info(f"{self.tracker}: The API key was refused; generate one in Configurações > Integrações.", extra={"markup": False})
            meta.skipping = self.tracker
        elif response.status_code == 200:
            logger.info(f"{self.tracker}: The API did not recognise the search.", extra={"markup": False})
        else:
            logger.info(f"{self.tracker}: API error (HTTP {response.status_code}): {error_text(body, 'no details')}", extra={"markup": False})
        return None

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        if not self.api_key:
            meta.skipping = self.tracker
            return []
        duplicates: list[dict[str, Any]] = []
        params = self.search_params(meta)
        for page_number in range(self.search_pages):
            body = await self.api_get(meta, "/torrents", params)
            if body is None:
                if page_number == 0:
                    meta.skipping = self.tracker
                break
            items: object = body.get("data")
            for item in items if _is_obj_list(items) else []:
                if not _is_str_dict(item):
                    continue
                # `title` is the release name the site builds for movies and series; other categories keep the post title.
                name = item.get("title") if item.get("type") in ("filmes", "series") else None
                duplicates.append(
                    {
                        "name": str(name or item.get("name") or ""),
                        "size": item.get("size"),
                        "link": str(item.get("details_url") or f"{self.torrent_url}{item.get('id')}"),
                        "id": item.get("id"),
                        "file_count": item.get("num_files"),
                    }
                )
            page_meta: object = body.get("meta")
            cursor = page_meta.get("next_cursor") if _is_str_dict(page_meta) else None
            if not cursor:
                break
            params = {**params, "cursor": str(cursor)}
            await asyncio.sleep(1)
        return duplicates

    # Upload

    async def slot_reason(self, meta: Meta, data: FormData) -> bool:
        """Why the upload goes into a slot the site says is taken (rule 15.3), put in ``data``; False when there is none.

        The site takes ``dub`` (another Brazilian dub) or ``other`` (explained in the notes) and refuses the upload without one.
        """
        reason = await ask(
            meta,
            Question(
                key="amigosshare.slot_reason",
                kind="choice",
                prompt=f"{self.tracker}: The site says this slot (rule 15.3) is taken. Upload anyway?",
                title=f"{self.display_name}: slot taken",
                choices=choices_from({"dub": "Yes, another Brazilian dub", "other": "Yes, another reason (goes into the notes)", "no": "No"}),
                hint="The site keeps one version per slot; a taken or superseded slot needs a reason for the staff.",
                summary={"Tracker": self.tracker, "Release": meta.name or meta.title},
                tracker=self.tracker,
                remember=False,
            ),
        )
        if reason == "dub":
            data["slot_reason"] = "dub"
            return True
        if reason != "other":
            return False
        note = await ask(
            meta,
            Question(
                key="amigosshare.slot_note",
                kind="text",
                prompt=f"{self.tracker}: Why, for the staff?",
                title=f"{self.display_name}: slot taken",
                tracker=self.tracker,
                remember=False,
            ),
        )
        if not str(note or "").strip():
            return False
        data["slot_reason"] = "other"
        data["description"] = f"{data.get('description') or ''}\n\n[b]Motivo do envio na vaga ocupada:[/b] {str(note).strip()}".strip()
        return True

    async def send(self, meta: Meta, data: FormData, files: list[tuple[str, FilePart]]) -> dict[str, Any] | None:
        """Post the upload; the API's answer, or None with the reason in the tracker status."""
        tracker_status = meta.tracker_status[self.tracker]
        try:
            response = await self.session.post(f"{self.api_url}/torrents", data=data, files=files, headers=self.api_headers(), timeout=self.upload_timeout)
        except httpx.TimeoutException:
            tracker_status["status_message"] = "data error - The upload timed out; check your pending torrents on the site before retrying."
            return None
        body = response_json(response)
        # 200 with the same body as 201 means the site already had this upload (an earlier answer was lost).
        if response.status_code in (200, 201) and _is_str_dict(body) and body.get("id"):
            return body
        errors = body.get("errors") if response.status_code == 422 and _is_str_dict(body) else None
        slot_taken = _is_str_dict(errors) and set(errors) == {"slot_reason"}
        if slot_taken and "slot_reason" not in data and await self.slot_reason(meta, data):
            return await self.send(meta, data, files)
        if slot_taken:
            message = f"{error_text(body, '')} The site's slot check (rule 15.3) says the slot is taken; answer amigosshare.slot_reason to upload anyway."
        elif response.status_code == 200:
            message = "The API did not recognise one of the fields, so nothing was saved."
        elif response.status_code == 401:
            message = "The API key was refused; generate one in Configurações > Integrações."
        elif response.status_code == 429:
            message = f"Upload limit reached; try again in {int(retry_after_seconds(response.headers.get('Retry-After'), maximum=3600))} s."
        else:
            message = error_text(body, f"Unexpected response (HTTP {response.status_code}).")
        tracker_status["status_message"] = f"data error - {message}"
        return None

    async def upload(self, meta: Meta) -> bool:
        tracker_status = meta.tracker_status.setdefault(self.tracker, {})
        if not self.api_key:
            tracker_status["status_message"] = "data error - An API key is required (Configurações > Integrações)."
            return False
        data = await self.get_data(meta)
        if data is None or getattr(meta, "skipping", None) == self.tracker:
            return False
        data = cast(FormData, payload_preview.apply_payload_edits(meta, self.tracker, data))

        minimum, maximum = SCREENSHOT_LIMITS.get(meta.category, (0, 6))
        images = await self.get_screenshots(meta, maximum)
        if len(images) < minimum:
            tracker_status["status_message"] = f"data error - At least {minimum} screenshot(s) are required; found {len(images)}."
            return False
        cover = await self.get_cover_file(meta)
        if cover is None and meta.artwork_url.startswith("https://"):
            data["cover_url"] = meta.artwork_url

        if meta.debug:
            logger.info(f"{self.tracker}: Request Data:")
            logger.info(Redaction.redact_private_info({**data, "mediainfo": "...[DEBUG MODE]" if data.get("mediainfo") else ""}), extra={"markup": False})
            logger.info(f"{self.tracker}: {len(images)} screenshot(s) and {'a cover file' if cover else 'no cover file'} would be uploaded.")
            tracker_status["status_message"] = "Debug mode enabled, not uploading."
            await self.common.create_torrent_for_upload(meta, f"{self.tracker}_DEBUG", f"{self.tracker}_DEBUG", announce_url="https://fake.tracker")
            return True

        await self.common.create_torrent_for_upload(meta, self.tracker, self.source_flag)
        torrent_path = Path(meta.base_dir) / "tmp" / meta.uuid / f"[{self.tracker}].torrent"
        async with aiofiles.open(torrent_path, "rb") as torrent_file:
            torrent_bytes = await torrent_file.read()
        files: list[tuple[str, FilePart]] = [("torrent", (f"{meta.uuid}.torrent", torrent_bytes, "application/x-bittorrent"))]
        files.extend(("screenshots[]", image) for image in images)
        if cover:
            files.append(("cover", cover))

        result = await self.send(meta, data, files)
        if result is None:
            return False
        torrent_id = str(result["id"])
        tracker_status["torrent_id"] = torrent_id
        torrent_url = str(result.get("url") or f"{self.torrent_url}{torrent_id}")
        warnings: object = result.get("warnings")
        for warning in warnings if _is_obj_list(warnings) else []:
            logger.info(f"{self.tracker}: {warning}", extra={"markup": False})
        pending = PENDING_NOTE if result.get("status") == "pending" else ""
        if result.get("sent_to_staff"):
            pending = " The release name was blocked and sent to the staff to decide."
        tracker_status["release_pending"] = pending == PENDING_NOTE

        # The site's .torrent carries the passkey; the signed link takes no authentication header.
        download_url = str(result.get("download_url") or "")
        if not download_url or not await self.common.download_tracker_torrent(meta, self.tracker, headers={"User-Agent": self.user_agent}, downurl=download_url):
            if not self.tracker_config.get("announce_url"):
                # Without the passkey the local copy announces to a placeholder and would never seed.
                tracker_status["skip_client_injection"] = True
                tracker_status["status_message"] = f"Uploaded to {torrent_url}, but the site's .torrent could not be downloaded; download it from that page to seed.{pending}"
                return True
            tracker_status["status_message"] = f"Uploaded to {torrent_url}, but the site's .torrent could not be downloaded; seeding the local private torrent.{pending}"
            return True
        tracker_status["status_message"] = f"{self.tracker} torrent uploaded successfully: {torrent_url}{pending}"
        return True

    async def after_client_add(self, meta: Meta) -> bool:
        """Release our pending upload once the site sees the seed, as the page's Liberar button does.

        Only roles that release their own torrents can (Uploader and up); for the others the site answers 403 with the
        reason, and the torrent waits for moderation. A 422 means nobody seeds it yet, so it asks again until the timeout.
        """
        status = meta.tracker_status.get(self.tracker, {})
        torrent_id = status.get("torrent_id")
        if not status.get("release_pending"):
            return True
        if not torrent_id:
            return False
        url = f"{self.api_url}/torrents/{torrent_id}/release"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.release_timeout
        while True:
            delay = self.release_poll
            try:
                response = await self.session.post(url, headers=self.api_headers())
            except httpx.HTTPError:
                pass
            else:
                body = response_json(response)
                if response.status_code == 200 and _is_str_dict(body) and body.get("status") == "published":
                    status["status_message"] = str(status.get("status_message", "")).replace(PENDING_NOTE, " Released once the site saw the seed.")
                    status["release_pending"] = False
                    return True
                if response.status_code not in (422, 429):
                    logger.info(f"{self.tracker}: Not released ({error_text(body, f'HTTP {response.status_code}')}); it waits for moderation.", extra={"markup": False})
                    return False
                if response.status_code == 429:
                    delay = retry_after_seconds(response.headers.get("Retry-After"), default=self.release_poll)
            if loop.time() + delay > deadline:
                logger.info(
                    f"{self.tracker}: The site saw no seeder within {int(self.release_timeout)} s; release it at {self.torrent_url}{torrent_id}", extra={"markup": False}
                )
                return False
            await asyncio.sleep(delay)
