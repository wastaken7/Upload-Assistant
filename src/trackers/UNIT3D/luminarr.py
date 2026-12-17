# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from typing import Any

from src.console import logger
from src.meta import Meta
from src.trackers.common import Common
from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.ulcx import x26x_single_pass_rate_control

# The encoder that each codec must come from, as MediaInfo names it. Covers SVT-AV1 forks and FFmpeg's "Lavc… libx265".
PERMITTED_ENCODERS = {"AVC": r"\b(?:lib)?x264\b", "HEVC": r"\b(?:lib)?x265\b", "AV1": r"\b(?:svt-av1|libsvtav1)\b"}


def uses_permitted_encoder(codec: str, mediainfo: dict[str, Any]) -> bool:
    """Whether MediaInfo names the encoder the rules require for the codec. Hardware encoders share the codec, not the name."""
    pattern = PERMITTED_ENCODERS.get(codec)
    media = mediainfo.get("media")
    tracks = media.get("track") if isinstance(media, dict) else None
    if pattern is None or not isinstance(tracks, list):
        return False
    video = next((track for track in tracks if isinstance(track, dict) and track.get("@type") == "Video"), {})
    return any(re.search(pattern, str(video.get(key) or ""), re.IGNORECASE) for key in ("Encoded_Library_Name", "Encoded_Library"))


class Luminarr(UNIT3D):
    """
    Luminarr is a Private Torrent Tracker for MOVIES / TV
    """

    tracker = "LUMINARR"
    display_name = "Luminarr"
    allows_bloated_audio = True
    base_url = "https://luminarr.me"
    # https://luminarr.me/wikis/2
    banned_groups: tuple[str, ...] = (
        "126811",
        "24xHD",
        "41RGB",
        "4K4U",
        "AOC",
        "AROMA",
        "aXXo",
        "AZAZE",
        "BARC0DE",
        "BAUCKLEY",
        "BdC",
        "beAst",
        "BRiNK",
        "BTM",
        "C1NEM4",
        "C4K",
        "CDDHD",
        "CHAOS",
        "CHD",
        "CHX",
        "CiNE",
        "CLEANUP",
        "COLLECTiVE",
        "CREATiVE24",
        "CrEwSaDe",
        "CTFOH",
        "d3g",
        "DDR",
        "DepraveD",
        "DNL",
        "DRX",
        "E",
        "EPiC",
        "EuReKA",
        "EVO",
        "FaNGDiNG0",
        "Feranki1980",
        "FGT",
        "flower",
        "FMD",
        "FRDS",
        "FS",
        "FZHD",
        "GalaxyRG",
        "GHD",
        "GHOSTS",
        "GPTHD",
        "HDHUB4U",
        "HDS",
        "HDT",
        "HDTime",
        "HDWinG",
        "HiQVE",
        "iNTENSO",
        "iPlanet",
        "iVy",
        "jennaortega",
        "JFF",
        "KC",
        "KiNGDOM",
        "KIRA",
        "L0SERNIGHT",
        "LAMA",
        "Leffe",
        "Liber8",
        "LiGaS",
        "LUCY",
        "MarkII",
        "MeGusta",
        "Mesc",
        "mHD",
        "mSD",
        "MTeam",
        "MySiLU",
        "NhaNc3",
        "nHD",
        "nikt0",
        "nSD",
        "OFT",
        "Pahe",
        "PATOMiEL",
        "PRODJi",
        "PSA",
        "PTNK",
        "RARBG",
        "RBB",
        "RDN",
        "RiffTrax",
        "RU4HD",
        "SANTi",
        "SasukeducK",
        "Scene",
        "SHD",
        "ShieldBearer",
        "STUTTERSHIT",
        "SUNSCREEN",
        "SyncUP",
        "TBS",
        "TEKNO3D",
        "TG",
        "Tigole",
        "TIKO",
        "VIDEOHOLE",
        "VISIONPLUSHDR",
        "WAF",
        "WiKi",
        "worldmkv",
        "x0r",
        "XLF",
        "YIFY",
        "YTS",
        "Zero00",
        "Zeus",
    )
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("TV", "MOVIE")
    tracker_urls = ("https://luminarr.me",)

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config, tracker_name="LUMINARR")
        self.config = config
        self.common = Common(config)

    async def get_additional_data(self, meta: Meta) -> dict[str, Any]:
        return {
            "mod_queue_opt_in": await self.get_flag(meta, "modq"),
        }

    async def get_additional_checks(self, meta: Meta) -> bool:
        keywords = [k.lower() for k in (meta.keywords or [])]
        genres = [g.lower() for g in (meta.genres if isinstance(meta.genres, list) else [])]

        passed = True
        if meta.is_disc not in ["BDMV", "DVD"] and not await self.common.check_language_requirements(
            meta, self.tracker, languages_to_check=["english"], check_audio=True, check_subtitle=True, original_language=True
        ):
            return False

        if meta.is_disc not in ["BDMV", "DVD"] and meta.resolution not in ["8640p", "4320p", "2160p", "1440p", "1080p", "1080i", "720p"]:
            logger.info(f"{self.tracker}: [bold red]only allows SD releases when the content does not have a higher resolution release.[/bold red]")
            passed = False

        if not meta.is_disc and meta.container != "mkv":
            logger.info(f"{self.tracker}: [bold red]only allows MKV containers for non-disc uploads.[/bold red]")
            return False

        if not meta.valid_mi_settings:
            logger.info(f"{self.tracker}: [bold red]No encoding settings in mediainfo, skipping {self.tracker} upload.[/bold red]")
            return False
        # 6.6.1. WEBRips are encodes, and the encode rules apply to them.
        if meta.type in ("ENCODE", "WEBRIP"):
            v_codec = (meta.video_codec or "").upper()
            # 6.5.4. Must be encoded using x264, x265, or SVT-AV1.
            if not uses_permitted_encoder(v_codec, meta.mediainfo):
                logger.info(f"{self.tracker}: [bold red]6.5.4. Must be encoded using x264, x265, or SVT-AV1.[/bold red]")
                return False

            is_animation = meta.anime or "animation" in keywords or "animation" in genres
            # A UHD source does not matter here: the rules follow the resolution of the encode.
            is_live_action_1080 = not is_animation and meta.resolution in ("1080p", "1080i")
            if v_codec != "AVC":
                # 6.5.4.1. For resolutions below 1080p, x264 must be used.
                if meta.resolution in ["720p", "480p", "480i", "576p"]:
                    logger.info(f"{self.tracker}: [bold red]6.5.4.1. For resolutions below 1080p, x264 must be used.[/bold red]")
                    return False
                # 6.5.4.2. For 1080p SDR live action content, x264 must be used.
                if is_live_action_1080 and not meta.hdr:
                    logger.info(f"{self.tracker}: [bold red]6.5.4.2. For 1080p SDR live action content, x264 must be used.[/bold red]")
                    return False

            # 6.5.4.3. For 1080p HDR (incl., e.g., DV) live action content, x265 must be used.
            if v_codec != "HEVC" and is_live_action_1080 and meta.hdr:
                logger.info(f"{self.tracker}: [bold red]6.5.4.3. For 1080p HDR (incl., e.g., DV) live action content, x265 must be used.[/bold red]")
                return False

            # 6.5.6. Must use VBR: either CRF (rc=crf) or multi-pass ABR (rc=abr with stats-read=2 or rc=2pass). Single-pass ABR and CBR are not permitted.
            rate_control = x26x_single_pass_rate_control(meta.mediainfo)
            if rate_control:
                logger.info(
                    f"{self.tracker}: [bold red]6.5.6. Must use VBR: either CRF (rc=crf) or multi-pass ABR (rc=abr with stats-read=2 or rc=2pass). Single-pass ABR and CBR are not permitted. ({rate_control} detected).[/bold red]"
                )
                return False
        return await self.common.check_adult_media_allowed(meta, self.tracker) and passed
