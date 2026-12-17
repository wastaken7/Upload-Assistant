# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from dataclasses import replace
from typing import Any

from src.console import logger
from src.get_name import build_name_components
from src.languages import languages_manager
from src.meta import Meta
from src.trackers.common import Common
from src.trackers.naming import BLU_NAME_RULES, add_incomplete_pack_marker, build_video_name, with_imdb_title
from src.trackers.UNIT3D import UNIT3D

Config = dict[str, Any]
# Any second audio language counts as a dub.
YUSCENE_NAME_RULES = replace(BLU_NAME_RULES, english_dub_only=False, disc_distributor=True)
NO_LANGUAGE = frozenset({"und", "undetermined", "zxx", "no linguistic content"})


class YUSCENE(UNIT3D):
    """
    YUSCENE is a Private Tracker for MOVIES / TV
    """

    tracker = "YUSCENE"
    display_name = "YUSCENE"
    allows_bloated_audio = True
    base_url = "https://yu-scene.net"
    banned_groups = (
        "ADDICTION",
        "B3LLUM",
        "BANDOLEROS",
        "BigEasy",
        "CINEMAXIS",
        "d3g",
        "D3US",
        "DUMMESCHWEDEN",
        "FGT",
        "GRANiTEN",
        "KiNGDOM",
        "Lama",
        "MeGusta",
        "MezRips",
        "mHD",
        "mRS",
        "msd",
        "NeXus",
        "NhaNc3",
        "nHD",
        "NorTekst",
        "NORViNE",
        "PANDEMONiUM",
        "PiTBULL",
        "Radarr",
        "RAPiDCOWS",
        "RARBG",
        "RCDiVX",
        "RDN",
        "ROCKETRACCOON",
        "SANTi",
        "SHOWTiME",
        "SOOSi",
        "SUXWIC",
        "TOXVIO",
        "TWA",
        "VXT",
        "Will1869",
        "x0r",
        "XS",
        "YIFY",
        "YOLAND",
        "YTS",
        "ZKBL",
        "ZmN",
        "ZMNT",
    )
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("TV", "MOVIE", "BOOK", "GAME", "MUSIC")
    tracker_urls = ("https://yu-scene.net",)

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="YUSCENE")
        self.config = config
        self.common = Common(config)

    async def get_additional_checks(self, meta: Meta) -> bool:
        passed = True
        genres = f"{', '.join(meta.keywords)} {meta.combined_genres}"
        adult_keywords = ["xxx", "erotic", "porn", "adult", "orgy", "hentai", "adult animation", "softcore"]
        if any(re.search(rf"(^|,\s*){re.escape(keyword)}(\s*,|$)", genres, re.IGNORECASE) for keyword in adult_keywords):
            logger.info(f"{self.tracker}: [bold red]Porn/xxx is not allowed at {self.tracker}.[/bold red]")
            passed = False

        return passed

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None or meta.category not in ("MOVIE", "TV"):
            return await super().get_name(meta)

        # Title and AKA come from IMDb, the year from TMDB.
        components = build_name_components(meta)
        components = replace(with_imdb_title(meta, components), year=components.year, audio=await self._audio(meta, components.audio))
        name = await build_video_name(meta, YUSCENE_NAME_RULES, self.tracker, components)
        return {"name": add_incomplete_pack_marker(name, meta, self.tracker)} if name else await super().get_name(meta)

    async def _audio(self, meta: Meta, audio: str) -> str:
        """Dual-Audio for two audio languages, Multi-Audio for more, nothing on discs."""
        label, _, codec = audio.partition(" ")
        if label not in ("Dual-Audio", "MULTI", "Dubbed") or not codec:
            label, codec = "", audio
        if meta.is_disc or meta.no_dual:
            return codec
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        languages = {str(language).strip().casefold() for language in meta.audio_languages or []} - NO_LANGUAGE
        if len(languages) >= 3:
            dub = "Multi-Audio"
        elif len(languages) == 2:
            dub = "Dual-Audio"
        else:
            dub = {"Dual-Audio": "Dual-Audio", "MULTI": "Multi-Audio"}.get(label, "")
        return f"{dub} {codec}".strip()

    async def get_category_id(
        self,
        meta: Meta,
        category: str | None = None,
        reverse: bool = False,
        mapping_only: bool = False,
    ) -> dict[str, str]:
        cat_map = {
            "MOVIE": "1",
            "TV": "2",
            "GAME": "7",
            "MUSIC": "8",
            "APPS": "9",
            "MUSIC_VIDEO": "10",
            "SPORT": "11",
            "EBOOK": "12",
            "AUDIOBOOK": "13",
        }
        if mapping_only:
            return cat_map
        if reverse:
            return {v: k for k, v in cat_map.items()}

        resolved_category = category if category is not None and category != "" else meta.category
        if resolved_category == "BOOK":
            resolved_category = "AUDIOBOOK" if meta.audiobook else "EBOOK"

        category_id = cat_map.get(resolved_category, "0")
        return {"category_id": category_id}

    async def get_type_id(
        self,
        meta: Meta,
        type: str | None = None,
        reverse: bool = False,
        mapping_only: bool = False,
    ) -> dict[str, str]:
        type_id = {
            "DISC": "17",
            "REMUX": "2",
            "WEBDL": "4",
            "WEBRIP": "5",
            "HDTV": "6",
            "DVDRIP": "37",
            "ENCODE": "3",
            "MP3": "9",
            "FLAC": "16",
            "M4B": "23",
            "PDF": "21",
            "RAR": "22",
            "EPUB": "24",
            "MOBI": "25",
            "FB2": "26",
            "CBR": "27",
            "CBZ": "27",
            "AZW3": "28",
            "LIT": "29",
            "RTF": "30",
            "M4A": "31",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}

        resolved_type = type if type is not None and type != "" else meta.type
        if isinstance(resolved_type, str):
            resolved_type = resolved_type.upper().strip().lstrip(".")

        if meta.category == "MUSIC" and not str(type or "").strip():
            resolved_type = meta.format.upper()

        val = type_id.get(resolved_type or "", "0")
        if meta.category == "BOOK" and val == "0":
            val = "21"  # Default to PDF for unknown book types

        return {"type_id": val}
