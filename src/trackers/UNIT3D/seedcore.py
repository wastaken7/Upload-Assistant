# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import re
from pathlib import Path
from typing import Any, cast

import httpx

from src.console import logger
from src.languages import languages_manager
from src.meta import Meta
from src.slot_rules.trackers.seedcore import SLOT_DECISION_KEY, site_decision
from src.torrent_folder import select_folder_variant
from src.tracker_images import get_tracker_image_collection
from src.trackers.common import Common
from src.trackers.UNIT3D import UNIT3D, ParamsList

TYPE_IDS = {
    "MOVIE_SD": "10",
    "MOVIE_SD_RO": "11",
    "MOVIE_HD": "12",
    "MOVIE_HD_RO": "13",
    "MOVIE_DVD": "14",
    "MOVIE_DVD_RO": "15",
    "MOVIE_BLURAY": "16",
    "MOVIE_BLURAY_RO": "17",
    "MOVIE_RO": "18",
    "MOVIE_4K_RO": "19",
    "MOVIE_4K": "20",
    "SERIES_PACK": "21",
    "SERIES_PACK_RO": "22",
    "SERIES_EP_SD": "23",
    "SERIES_EP_SD_RO": "24",
    "SERIES_EP_HD": "25",
    "SERIES_EP_HD_RO": "26",
    "SERIES_TV_RO": "27",
    "CARTOON": "34",
    "ANIME": "35",
    "DOCU": "42",
    "DOCU_RO": "43",
}

# The fields of the site's upload form.
_UPLOAD_FIELDS = frozenset(
    {
        "name",
        "description",
        "mediainfo",
        "bdinfo",
        "category_id",
        "type_id",
        "resolution_id",
        "tmdb",
        "imdb",
        "tvdb",
        "mal",
        "igdb",
        "season_number",
        "episode_number",
        "distributor_id",
        "region_id",
        "keywords",
        "anonymous",
        "personal_release",
        "mod_queue_opt_in",
    }
)

SCREENSHOTS = 6
SCREENSHOTS_PER_ROW = 3
SCREENSHOT_WIDTH = 700
_UHD = frozenset({"2160p", "4320p"})
_SD = frozenset({"360p", "480i", "480p", "540p", "576i", "576p"})
_ROMANIAN = frozenset({"romanian", "ro", "ron", "rum", "moldavian", "moldovan"})
_REJECTED_SOURCES = frozenset({"CAM", "HDCAM", "CAMRIP", "TS", "HDTS", "TELESYNC", "TC", "HDTC", "TELECINE", "SCR", "SCREENER", "DVDSCR", "BDSCR", "WEBSCREENER"})
_ARCHIVE = re.compile(r"\.(?:rar|r\d{2}|zip|7z|tar|gz|bz2|xz)$", re.IGNORECASE)
_DOCUMENTARY = re.compile(r"\bdocu(?:mentary)?\b", re.IGNORECASE)
_YOUTUBE_ID = re.compile(r"(?:v=|youtu\.be/|embed/|shorts/)([A-Za-z0-9_-]{11})")
_JOINED_CHANNELS = re.compile(r"\b(DDP|DD|AAC|FLAC|OPUS|AC3|EAC3) (\d\.\d)\b", re.IGNORECASE)


def _dotted(name: str) -> str:
    """Dots instead of spaces, with the group joined by a dash."""
    text = re.sub(r"\s+-\s*(\S+)$", r"-\1", name.strip())
    return ".".join(part for part in text.split() if part != "-")


def _scene_style(name: str) -> str:
    """A scene-style name from a name built with spaces."""
    text = name.replace("DD+", "DDP").replace("&", " and ")
    text = _JOINED_CHANNELS.sub(r"\1\2", text)
    text = re.sub(r"[\[\](){}]", " ", text)
    text = re.sub("['\u2019\",:;!?]", "", text)
    return re.sub(r"\.{2,}", ".", _dotted(text)).strip(".")


def _language_set(values: object) -> set[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return set()
    return {str(value).strip().lower() for value in cast(list[object], values)}


def _genres(meta: Meta) -> str:
    genres: object = meta.genres
    if isinstance(genres, list):
        return ", ".join(str(genre) for genre in cast(list[object], genres)).lower()
    return str(genres or "").lower()


class SeedCore(UNIT3D):
    """SeedCore (SC) is a Romanian UNIT3D tracker."""

    tracker = "SEEDCORE"
    display_name = "SeedCore"
    base_url = "https://seedcore.net"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    slot_url = f"{base_url}/api/torrents/check-slot"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("MOVIE", "TV")
    tracker_urls = ("seedcore.net",)
    banned_groups: tuple[str, ...] = (
        "0neshot", "1337x", "1XBET", "24xHD", "300MB", "300MB Movies", "41RGB", "AceAres", "AFG", "AhmadDev", "Anime.Chap", "Anime.Land",
        "Anime.Time", "AnimeDynastyEN", "AnimeKuro", "AnimeRG", "Animesubs", "AnimeTR", "Anitsu", "AniVoid", "AnoZu", "AppleTor", "ArataEnc",
        "AROMA", "AZAZE", "BakedFish", "BARC0DE", "BAUCKLEY", "beAst", "BEN.THE.MEN", "BlackLuster", "Bolly4u", "BONE", "bonkai77", "BRiNK",
        "C1NEM4", "CameEsp", "Cat66", "CDDHD", "CHD", "Cinemaluxe", "CLEANUP", "Cleo", "CMRG", "COLLECTiVE", "Commie", "CREATiVE24", "CrEwSaDe",
        "CTFOH", "DaddySubs", "DARKFLiX", "DBArabic", "DeadFish", "DepraveD", "DKB", "DsunS", "EliteMovieRG", "EMBER", "Emmid", "Erai-raws",
        "ETRG", "ETTV", "EuReKA", "EVO", "ExREN", "ExtraTorrentRG", "EZTV", "FaNGDiNG0", "Feranki1980", "FGT", "Filmyzilla", "FunArts",
        "GalaxyRG", "GalaxyTV", "Ganool", "GERMini", "GHOSTS", "GPTHD", "Hakata.Ramen", "Hall_of_C", "Hatsuyuki", "HAV1T", "HDHUB4U", "HDTime",
        "HDWinG", "HENiL", "HiQVE", "Hitoku", "HollowRoxas", "HorribleSubs", "IceBane", "ICEBLUE", "iNTENSO", "ION10", "iPlanet", "iPUNISHER",
        "JacobSwaggedUp", "jennaortega", "jennaortegaUHD", "Judas", "Kallango", "Kanjouteki", "KatmovieHD", "KEKMASTERS", "KiNGDOM", "Kirion",
        "Kuttymovies", "L0SERNIGHT", "Liber8", "LiGaS", "LoliHouse", "Luvmichelle", "MagicStar", "mal.lu.zen", "MarkII", "MeGusta", "Metaljerk",
        "MiniFreeza", "MiniHD", "MiniMTBB", "MinisCuba", "MiniTheatre", "MkvCage", "MkvCinemas", "Modders.Bay", "Moozzi2", "MovieRulz", "mSD",
        "MTeam", "MySiLU", "NemDiggers", "neoHEVC", "NhaNc3", "nikt0", "nItRo", "Nokou", "NoobSubs", "Nyanpasu", "Ohys-Raws", "OldCastle", "Pahe",
        "Pahe.in", "PATOMiEL", "phazer11", "Plex.Friendly", "PnPSubs", "Polarwindz", "PRODJi", "PSA", "PSArips", "PuyaSubs", "QxR", "Rando235",
        "RARBG", "RARBG.COM", "RARTV", "RBG", "READ.NOTE", "ReinForce", "RiffTrax", "RightShiftBy2", "Rip.Time", "RMTeam", "RMTeamX", "RU4HD",
        "RZeroX", "Samir755", "SanKyuu", "SANTi", "SasukeducK", "sekkusu&ok", "ShAaNiG", "ShieldBearer", "shincaps", "Silence", "SkymoviesHD",
        "Sokudo", "SpaceFish", "SPHD", "SPWEB", "StrayGods", "STUTTERSHIT", "SubsPlease", "Suki.Desu", "SWTYBLZ", "SyncUP", "Taengoo", "Tamilmv",
        "TamilRockers", "TARTAR", "TeamTurquoize", "TeeWee", "TEKNO3D", "Tenrai.Sensei", "TERMiNAL", "TGx", "Tigole", "ToonsHub", "TorrentGalaxy",
        "Tsundere-Raws", "UNBIASED", "UTR", "Valenciano", "Vegamovies", "VIDEOHOLE", "VipapkStudios", "VISIONPLUSHDR", "VISIONPLUSHDR1000", "VXT",
        "Vyndros", "Wardevil", "WiKi", "Will1869", "worldmkv", "WtF.Anime", "Yabai_Desu_NeRandomRemux", "YakuboEncodes", "YIFY", "youshikibi",
        "YTS", "YuiSubs", "Zero00",
    )  # fmt: skip

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config, tracker_name=self.tracker)
        self.common = Common(config)

    async def romanian_tracks(self, meta: Meta) -> tuple[bool, bool]:
        """Whether the release has Romanian audio and Romanian subtitles."""
        if meta.category in ("MOVIE", "TV") and not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        audio = _language_set(meta.audio_languages)
        subtitles = _language_set(meta.subtitle_languages)
        return bool(audio & _ROMANIAN), bool(subtitles & _ROMANIAN)

    @staticmethod
    def romanian_production(meta: Meta) -> bool:
        countries = {str(country).upper() for country in meta.origin_country or []}
        countries.update(str(country.get("iso_3166_1", "")).upper() for country in meta.production_countries or [] if isinstance(country, dict))
        return "RO" in countries

    async def type_key(self, meta: Meta) -> str:
        audio, subtitles = await self.romanian_tracks(meta)
        ro = "_RO" if audio or subtitles else ""
        movie = meta.category != "TV"
        if movie and meta.is_disc:
            return f"{'MOVIE_DVD' if meta.is_disc == 'DVD' else 'MOVIE_BLURAY'}{ro}"
        if self.romanian_production(meta):
            return "MOVIE_RO" if movie else "SERIES_TV_RO"
        if meta.anime:
            return "ANIME"
        genres = _genres(meta)
        if "animation" in genres:
            return "CARTOON"
        if "documentary" in genres or _DOCUMENTARY.search(meta.basename_no_ext or meta.name or ""):
            return f"DOCU{ro}"
        sd = bool(meta.sd) or meta.resolution in _SD
        if movie:
            if meta.resolution in _UHD:
                return f"MOVIE_4K{ro}"
            return f"{'MOVIE_SD' if sd else 'MOVIE_HD'}{ro}"
        if meta.tv_pack:
            return f"SERIES_PACK{ro}"
        return f"{'SERIES_EP_SD' if sd else 'SERIES_EP_HD'}{ro}"

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        if mapping_only:
            return dict(TYPE_IDS)
        if reverse:
            return {value: key for key, value in TYPE_IDS.items()}
        key = type if type in TYPE_IDS else await self.type_key(meta)
        return {"type_id": TYPE_IDS[key]}

    def release_name(self, meta: Meta) -> str:
        """The release's own name with dots, or Upload Assistant's name as a fallback."""
        original = (meta.scene_name or meta.basename_no_ext or "").strip()
        if not meta.scene_name and meta.isdir and not meta.tv_pack and meta.episode and len(meta.filelist) == 1:
            original = Path(meta.filelist[0]).stem.strip()
        tag = (meta.tag or "").strip()
        if original and tag and original.casefold().endswith(tag.casefold()):
            return _dotted(original)
        return _scene_style(meta.name or original)

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}
        name = self.release_name(meta)
        audio, _subtitles = await self.romanian_tracks(meta)
        if audio and not self.romanian_production(meta) and (meta.original_language or "") != "ro" and "rodubbed" not in name.casefold():
            tag = (meta.tag or "").strip()
            name = f"{name[: -len(tag)]}.RoDubbed{name[-len(tag) :]}" if tag and name.casefold().endswith(tag.casefold()) else f"{name}.RoDubbed"
        return {"name": name}

    def screenshots(self, meta: Meta) -> list[dict[str, Any]]:
        images = get_tracker_image_collection(meta, self.tracker, "screenshots")
        return [cast(dict[str, Any], image) for image in images if image.get("raw_url")][:SCREENSHOTS]

    async def get_description(self, meta: Meta) -> dict[str, str]:
        """The site's standard layout, or the usual description when standard_description is off."""
        if not self.tracker_config.get("standard_description", True):
            return await super().get_description(meta)
        title = (await self.get_name(meta))["name"].upper()
        parts = [f"[center][size=6][b]{title}[/b][/size][/center]"]
        trailer = _YOUTUBE_ID.search(meta.youtube or "")
        if trailer:
            parts.append(f"[center][youtube]{trailer.group(1)}[/youtube][/center]")
        images = self.screenshots(meta)
        if images:
            tags = [f"[url={image['raw_url']}][img={SCREENSHOT_WIDTH}]{image['raw_url']}[/img][/url]" for image in images]
            rows = [" ".join(tags[index : index + SCREENSHOTS_PER_ROW]) for index in range(0, len(tags), SCREENSHOTS_PER_ROW)]
            parts.append("[center]\n" + "\n".join(rows) + "\n[/center]")
        return {"description": "\n\n".join(parts)}

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        return {"mod_queue_opt_in": await self.get_flag(meta, "modq")}

    async def get_data(self, meta: Meta, preview: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {key: value for key, value in (await super().get_data(meta, preview=preview)).items() if key in _UPLOAD_FIELDS}
        if not preview:
            screens = [str(image["raw_url"]) for image in self.screenshots(meta)]
            if screens:
                data["screenshots[]"] = screens
        return data

    async def upload(self, meta: Meta) -> bool:
        """SeedCore requires a top-level folder, even around a single file."""
        uploaded = len(self.screenshots(meta))
        if uploaded < SCREENSHOTS:
            meta.tracker_status.setdefault(self.tracker, {})["status_message"] = f"data error: SeedCore needs {SCREENSHOTS} screenshots, only {uploaded} were uploaded"
            return False
        current = await self.common.get_base_torrent_path(meta, self.tracker, self.tracker_config)
        if current is not None:
            try:
                wrapped = await asyncio.to_thread(select_folder_variant, meta, self.tracker, current)
            except Exception as e:
                wrapped = None
                logger.info(f"{self.tracker}: [yellow]Could not wrap the torrent in a folder: {e}[/yellow]")
            if wrapped is None:
                meta.tracker_status.setdefault(self.tracker, {})["status_message"] = "data error: no torrent with a top-level folder could be prepared"
                return False
            if wrapped != current:
                logger.info(f"{self.tracker}: [cyan]Uploading the single file inside a top-level folder.[/cyan]")
        return await super().upload(meta)

    async def get_additional_checks(self, meta: Meta) -> bool:
        passed = True
        release = self.release_name(meta)
        tokens = {token for token in re.split(r"[.\s_\-\[\]()]+", release.upper()) if token}
        if tokens & _REJECTED_SOURCES:
            logger.info(f"{self.tracker}: [bold red]CAM, TS, telesync, telecine and screener sources are rejected.[/bold red]")
            passed = False
        if any(token.startswith("UPSCAL") for token in tokens):
            logger.info(f"{self.tracker}: [bold red]Upscaled releases are rejected; upload the native resolution.[/bold red]")
            passed = False
        if any(_ARCHIVE.search(path) for path in meta.filelist):
            logger.info(f"{self.tracker}: [bold red]Movies and TV must not contain archives (rar, zip, 7z).[/bold red]")
            passed = False
        if not (meta.tag or "").strip():
            logger.info(f"{self.tracker}: [bold red]No release group found; SeedCore rejects a release without one.[/bold red]")
            passed = False
        if int(meta.screens or 0) < SCREENSHOTS:
            logger.info(f"{self.tracker}: [bold red]SeedCore holds back uploads with fewer than {SCREENSHOTS} screenshots (configured {meta.screens}).[/bold red]")
            passed = False
        return passed

    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        # RO types share a slot with their non-RO pair.
        return await super().get_search_urls(meta, [(key, value) for key, value in request_params if key != "types[]"])

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        meta.pop(SLOT_DECISION_KEY, None)
        dupes = await super().search_existing(meta)
        if meta.category in ("MOVIE", "TV") and not meta.is_disc:
            decision = await self.check_slot(meta)
            if decision is not None:
                meta[SLOT_DECISION_KEY] = decision
        return dupes

    async def check_slot(self, meta: Meta) -> Any:
        """The site's slot answer, or None when it gives none."""
        params = {
            "name": (await self.get_name(meta))["name"],
            "category_id": (await self.get_category_id(meta))["category_id"],
            "type_id": (await self.get_type_id(meta))["type_id"],
            "resolution_id": (await self.get_resolution_id(meta))["resolution_id"],
            "tmdb": (await self.get_tmdb(meta))["tmdb"],
            **(await self.get_season_number(meta)),
            **(await self.get_episode_number(meta)),
        }
        headers = {"authorization": f"Bearer {self.api_key}", "accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(self.slot_url, params=params, headers=headers)
            payload: object = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as e:
            logger.info(f"{self.tracker}: [yellow]Slot check failed ({e}); using the basic dupe check.[/yellow]")
            return None
        if not isinstance(payload, dict):
            logger.info(f"{self.tracker}: [yellow]Slot check unavailable (HTTP {response.status_code}); using the basic dupe check.[/yellow]")
            return None
        answer = cast(dict[str, Any], payload)
        if isinstance(answer.get("data"), dict) and "available" not in answer:
            answer = cast(dict[str, Any], answer["data"])
        available = answer.get("available")
        if not isinstance(available, bool):
            logger.info(f"{self.tracker}: [yellow]Slot check gave no answer; using the basic dupe check.[/yellow]")
            return None
        return site_decision(available, str(answer.get("message") or "").strip())
