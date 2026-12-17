# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
from dataclasses import replace
from typing import Any

from src.console import logger
from src.get_name import build_name_components
from src.languages import languages_manager
from src.meta import Meta
from src.trackers.common import Common
from src.trackers.naming import TmdbTvNaming, VideoNameRules, build_video_name
from src.trackers.UNIT3D import UNIT3D

# The fields of the site's upload form.
_UPLOAD_FIELDS = frozenset(
    {
        "name",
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
        "description",
        "mediainfo",
        "bdinfo",
        "keywords",
        "anonymous",
        "personal_release",
    }
)

# Full language name before the resolution for live-action releases without English audio, discs included;
# DVD sources keep their resolution and codec.
NAME_RULES = VideoNameRules(language_slot="before_resolution", disc_language=True, dvd_resolution=True, dvd_video_codec=True)
ANIME_NAME_RULES = replace(NAME_RULES, language_slot="")

# Audio tracks that name no language.
_NO_LANGUAGE = frozenset({"und", "undetermined", "zxx", "no linguistic content"})


class Nightbloom(TmdbTvNaming, UNIT3D):
    """Nightbloom (NIG) is a custom tracker with a UNIT3D-compatible API."""

    tracker = "NIGHTBLOOM"
    display_name = "Nightbloom"
    base_url = "https://nightbloom.cx"
    # EVO (WEB-DL only) and HiDt (DV only) are checked in get_additional_checks.
    banned_groups = (
        "0neshot",
        "3LT0N",
        "4K4U",
        "4yEo",
        "$andra",
        "[Oj]",
        "ADDICTION",
        "Alcaide_Kira",
        "AFG",
        "AkihitoSubs",
        "AniHLS",
        "Anime Time",
        "AnimeKaizoku",
        "ANimeRG",
        "AniURL",
        "AOC",
        "AR",
        "AROMA",
        "ASW",
        "aXXo",
        "BakedFish",
        "BANDOLEROS",
        "BigEasy",
        "BiTOR",
        "BlackTV",
        "BRrip",
        "BONE",
        "bonkai",
        "C4K",
        "CBB",
        "CherryBomB",
        "CINEMAXIS",
        "Cleo",
        "CM8",
        "CREATiVE24",
        "CrEwSaDe",
        "core",
        "CTFOH",
        "d3g",
        "D3US",
        "B3LLUM",
        "dAV1nci",
        "DB",
        "DDR",
        "DE3PM",
        "DeadFish",
        "DeeJayAhmed",
        "DNL",
        "DUMMESCHWEDEN",
        "DVL",
        "Edge",
        "ELiTE",
        "EMBER",
        "eSc",
        "EZTV",
        "FaNGDiNG0",
        "FGT",
        "fenix",
        "FUM",
        "FRDS",
        "FROZEN",
        "GalaxyRG",
        "GalaxyRG265",
        "GalaxyTV",
        "GERMini",
        "GRANiTEN",
        "Grym",
        "GrymLegacy",
        "HAiKU",
        "Hakata Ramen",
        "HD2DVD",
        "HDTime",
        "Hi10",
        "HiQVE",
        "iHYTECH",
        "INFINITY",
        "ION10",
        "iPlanet",
        "iPUNISHER",
        "Ironclad",
        "iVy",
        "JacobSwaggedUp",
        "JIVE",
        "Judas",
        "Kanjouteki",
        "KiNGDOM",
        "KONTRAST",
        "LAMA",
        "Leffe",
        "LiGaS",
        "LOAD",
        "Lootera",
        "LycanHD",
        "M@ni",
        "MeGusta",
        "MemDiggers",
        "MezRips",
        "mHD",
        "MiniFreeza",
        "MiniTheatre",
        "Mr.Deadpool",
        "mRS",
        "mSD",
        "NaNi",
        "NemDiggers",
        "neoHEVC",
        "NeXus",
        "NhaNc3",
        "nHD",
        "nikt0",
        "nSD",
        "NOIVTC",
        "NoobSubs",
        "NorTekst",
        "NORViNE",
        "OFT",
        "pahe.in",
        "PANDEMONiUM",
        "PiTBULL",
        "PlaySD",
        "playXD",
        "PRODJi",
        "ProRes",
        "project-gxs",
        "PSA",
        "QaS",
        "Ranger",
        "RAPiDCOWS",
        "RARBG",
        "Raze",
        "RCDiVX",
        "RDN",
        "Reaktor",
        "REsuRRecTioN",
        "Rifftrax",
        "RMTeam",
        "ROBOTS",
        "ROCKETRACCOON",
        "rubix",
        "SANTi",
        "SasukeducK",
        "ShAaNiG",
        "SHOWTiME",
        "SHUTTERSHIT",
        "Sicario",
        "SM737",
        "SOOSi",
        "SpaceFish",
        "SPASM",
        "SSA",
        "SUXWIC",
        "TBS",
        "Telly",
        "Tenrai-Sensei",
        "TERMiNAL",
        "TGx",
        "TGALAXY",
        "TM",
        "topaz",
        "TORRENTGALAXY",
        "ToVaR",
        "TOXVIO",
        "Trix",
        "TSP",
        "TSPxL",
        "TWA",
        "UnKn0wn",
        "URANiME",
        "UTOPIA",
        "UTR",
        "VipapkSudios",
        "ViSiON",
        "VXT",
        "WAF",
        "Wardevil",
        "Will1869",
        "WKS",
        "XM7X7",
        "x0r",
        "xRed",
        "XS",
        "YAWNTiC",
        "YAWNiX",
        "YakuboEncodes",
        "YIFY",
        "YOLAND",
        "youshikibi",
        "YTS",
        "YuiSubs",
        "ZKBL",
        "ZmN",
        "ZMNT",
    )
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("MOVIE", "TV")
    tracker_urls = ("nightbloom.cx",)

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config, tracker_name=self.tracker)
        self.config = config
        self.common = Common(config)

    async def get_category_id(self, meta: Meta, category: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        category_id = {
            "MOVIE": "1",
            "TV": "2",
            "ANIME": "6",
        }
        if mapping_only:
            return category_id
        if reverse:
            return {v: k for k, v in category_id.items()}
        resolved = category or meta.category or ""
        if meta.anime and resolved == "TV":
            resolved = "ANIME"
        return {"category_id": category_id.get(resolved, "0")}

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}

        components = build_name_components(meta)
        if meta.category == "TV":
            title = await self._tmdb_en_title(meta)
            aka = "" if meta.no_aka else self._localized_aka(meta, title)
            components = replace(components, title=title, alt_title=aka)
        components = replace(components, audio=await self._audio(meta, components.audio))
        if components.source == "Blu-ray":
            components = replace(components, source="BluRay")
        if not components.tag.strip("- "):
            components = replace(components, tag="-NoGrp")

        rules = ANIME_NAME_RULES if meta.anime else NAME_RULES
        name = await build_video_name(meta, rules, self.tracker, components)
        return {"name": name} if name else await super().get_name(meta)

    async def _audio_languages(self, meta: Meta) -> list[str]:
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        return [str(language) for language in meta.audio_languages or []]

    async def _audio(self, meta: Meta, audio: str) -> str:
        """Dual-Audio is English plus one other language, three or more languages are MULTi."""
        label, _, codec = audio.partition(" ")
        if not codec:
            return audio
        if label == "MULTI":
            return f"MULTi {codec}"
        if label == "Dubbed":
            return codec
        if label == "Dual-Audio":
            languages = await self._audio_languages(meta)
            if languages and not await languages_manager.has_english_language(languages):
                return codec
        elif meta.is_disc and not meta.no_dual:
            # Full-disc audio comes without a label.
            languages = list({language.strip().casefold() for language in await self._audio_languages(meta)} - _NO_LANGUAGE)
            if len(languages) >= 3:
                return f"MULTi {audio}"
            if len(languages) == 2 and await languages_manager.has_english_language(languages):
                return f"Dual-Audio {audio}"
        return audio

    async def get_additional_checks(self, meta: Meta) -> bool:
        group = str(meta.tag or "").lstrip("-").strip().casefold()
        if group == "evo" and meta.type != "WEBDL":
            logger.info(f"{self.tracker}: [bold red]only allows EVO releases when they are WEB-DLs. Skipping upload.")
            return False
        if group == "hidt" and "DV" in str(meta.hdr or "").split():
            logger.info(f"{self.tracker}: [bold red]does not allow HiDt releases with Dolby Vision. Skipping upload.")
            return False

        if meta.category in ("MOVIE", "TV"):
            audio_languages = await self._audio_languages(meta)
            subtitles = meta.subtitle_languages or []
            subtitle_languages = [subtitles] if isinstance(subtitles, str) else [str(language) for language in subtitles]
            if audio_languages and not (await languages_manager.has_english_language(audio_languages) or await languages_manager.has_english_language(subtitle_languages)):
                logger.info(f"{self.tracker}: [bold red]requires English audio or English subtitles. Skipping upload.")
                return False

        return True

    async def get_data(self, meta: Meta, preview: bool = False) -> dict[str, str]:
        data = await super().get_data(meta, preview=preview)
        return {key: value for key, value in data.items() if key in _UPLOAD_FIELDS}
