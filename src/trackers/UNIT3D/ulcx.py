# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from dataclasses import replace
from typing import Any, TypeIs

import aiofiles

from src.audio import parse_atmos_layout
from src.console import logger
from src.get_desc import DescriptionBuilder
from src.get_name import build_name_components
from src.meta import Meta
from src.trackers.naming import BLU_NAME_RULES, add_incomplete_pack_marker, build_video_name, with_imdb_title
from src.trackers.UNIT3D import UNIT3D
from src.trump_reports import SEASON_PACK, TrumpPlan, TrumpSupport

Config = dict[str, Any]
ULCX_NAME_RULES = replace(BLU_NAME_RULES, hybrid_on_webdl=False)


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


def _mi_text(track: dict[str, Any], key: str) -> str:
    """A MediaInfo field as text; exported MediaInfo stores missing fields as ``{}``."""
    value = track.get(key)
    return value.strip() if isinstance(value, str) else ""


def _primary_video_track(mediainfo: object) -> dict[str, Any] | None:
    if not _is_str_dict(mediainfo):
        return None
    media = mediainfo.get("media")
    tracks = media.get("track") if _is_str_dict(media) else None
    if not _is_obj_list(tracks):
        return None
    return next((t for t in tracks if _is_str_dict(t) and t.get("@type") == "Video"), None)


def _x26x_encoder(video: dict[str, Any]) -> str | None:
    """Return ``x264``/``x265`` when the track names that encoder, else None."""
    for key in ("Encoded_Library_Name", "Encoded_Library", "Writing_library"):
        match = re.match(r"(x26[45])\b", _mi_text(video, key).lower())
        if match:
            return match.group(1)
    return None


def _parse_encoder_settings(settings: str) -> dict[str, str] | None:
    """Split ``key=value / key=value`` settings into a dict.

    Returns None when a key is repeated with different values, so ambiguous settings never fail a rule.
    """
    parsed: dict[str, str] = {}
    for part in settings.split(" / "):
        key, sep, value = part.partition("=")
        key, value = key.strip().lower(), value.strip().lower()
        if not sep or not key:
            continue
        if key in parsed and parsed[key] != value:
            return None
        parsed[key] = value
    return parsed


def x26x_single_pass_rate_control(mediainfo: object) -> str | None:
    """Name the rate-control mode when an x264/x265 encode is confirmed single-pass ABR or CBR.

    Returns None for CRF, multi-pass, other encoders, and missing, stripped or ambiguous settings.
    """
    video = _primary_video_track(mediainfo)
    if video is None:
        return None
    encoder = _x26x_encoder(video)
    if encoder is None:
        return None
    settings = _parse_encoder_settings(_mi_text(video, "Encoded_Library_Settings"))
    if not settings:
        return None
    rc = settings.get("rc", "")
    if rc not in ("abr", "cbr"):
        # crf, 2pass/3pass (x264 multi-pass), cqp or unknown values are not a confirmed violation.
        return None
    # x265 reports the final pass of a multi-pass encode as rc=abr with stats-read > 0, so read it first.
    # x264 reports multi-pass as rc=2pass and does not write stats-read.
    stats_read = settings.get("stats-read")
    if stats_read is not None:
        if not stats_read.isdigit() or int(stats_read) > 0:
            return None
    elif encoder == "x265":
        return None
    return "single-pass ABR" if rc == "abr" else "CBR"


class ULCX(UNIT3D):
    """
    upload.cx (ULCX) is a Private Torrent Tracker for MOVIES / TV
    """

    tracker = "ULCX"
    display_name = "ULCX"
    reject_english_original_bloat = True
    base_url = "https://upload.cx"
    # Fallback when the blocked groups API cannot be reached.
    banned_groups = (
        "4K4U",
        "Alcaide_Kira",
        "AROMA",
        "BiTOR",
        "d3g",
        "EDGE2020",
        "EMBER",
        "FGT",
        "Flights",
        "FnP",
        "FRDS",
        "Grym",
        "HDT",
        "Hi10",
        "iAHD",
        "INFINITY",
        "ION10",
        "iVy",
        "Judas",
        "LAMA",
        "MeGusta",
        "NAHOM",
        "Niblets",
        "nikt0",
        "NuBz",
        "OFT",
        "PHOCiS",
        "PiRaTeS",
        "QxR",
        "R&H",
        "Ralphy",
        "RARBG",
        "seedpool",
        "SeeNoEvil",
        "Sicario",
        "SM737",
        "SPDVD",
        "SPx",
        "SWTYBLZ",
        "TAoE",
        "TGx",
        "Tigole",
        "TSP",
        "TSPxL",
        "VXT",
        "Vyndros",
        "Will1869",
        "x0r",
        "YIFY",
    )
    banned_url = f"{base_url}/api/blocked-groups"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    # ULCX cannot list existing reports; a trump_quality report needs a reason, so the user can add one.
    trump_support = TrumpSupport(note=True)
    supported_categories = ("TV", "MOVIE")
    tracker_urls = ("upload.cx",)

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="ULCX")
        self.config = config

    def trump_report_request(self, plan: TrumpPlan, trumping_id: Any, message: str) -> tuple[str, dict[str, Any]]:
        """POST /api/torrents/:id/reports (wiki 48: Reports & Blocked Groups API)."""
        reported_id = str(plan.reported_id).strip()
        if not reported_id.isdigit():
            raise ValueError(f"invalid reported torrent ID {plan.reported_id!r}")
        category = "season_pack_trump" if plan.reason == SEASON_PACK else "trump_quality"
        payload = {"category": category, "link": f"{self.torrent_url}{trumping_id}", "message": message}
        return f"{self.id_url}{int(reported_id)}/reports", payload

    async def get_additional_checks(self, meta: Meta) -> bool:
        keywords = [k.lower() for k in (meta.keywords or [])]
        genres = [g.lower() for g in (meta.genres if isinstance(meta.genres, list) else [])]

        if meta.adult_media or meta.tmdb_adult_media:
            logger.info(f"{self.tracker}: [bold red]Adult / pornographic content is forbidden.[/bold red]")
            return False

        if meta.pre_release:
            logger.info(f"{self.tracker}: [bold red]Camera recordings and pre-release content are forbidden.[/bold red]")
            return False

        # Section 3.1.6 & 4.1.2.1: Disc Structure Checks
        if meta.is_disc == "BDMV" and meta.discs_missing_certificate:
            logger.info(f"{self.tracker}: [bold red]Disc source(s) missing BD certificate, skipping upload.[/bold red]")
            return False

        if meta.is_disc == "DVD" and meta.filelist:
            has_video_ts = any("VIDEO_TS" in str(f).upper() for f in meta.filelist)
            if not has_video_ts:
                logger.info(f"{self.tracker}: [bold red]DVD full-disc must contain a VIDEO_TS folder.[/bold red]")
                return False

        # Section 3.1.7: Container Format Check (.mkv except HDTV .ts)
        if not meta.is_disc and meta.container:
            container = meta.container.lower()
            if meta.type == "HDTV":
                if container not in ("mkv", "ts"):
                    logger.info(f"{self.tracker}: [bold red]HDTV uploads must be .mkv or .ts.[/bold red]")
                    return False
            elif container != "mkv":
                logger.info(f"{self.tracker}: [bold red]All non-disc files must be .mkv (found '.{container}').[/bold red]")
                return False

        # Existing checks & custom group checks
        if meta.type == "ENCODE" and meta.tag and meta.tag[1:].lower() in ("edge2020", "nubz", "ralphy"):
            logger.info(f"{self.tracker}: [bold red]Encodes from {meta.tag} are not allowed.[/bold red]")
            return False

        if meta.type and "dvd" in meta.type.lower() and "rip" in meta.type.lower():
            logger.info(f"{self.tracker}: [bold red]DVDRIPs are not allowed.[/bold red]")
            return False

        # Section 4.3.1.1: Encodes min resolution 720p
        if meta.type == "ENCODE":
            height = meta.video_height or 0
            width = meta.video_width or 0
            if (height and height < 720) or (width and width < 1280):
                logger.info(f"{self.tracker}: [bold red]Encodes resolution must be at least 1280x720. Standard definition encodes are forbidden.[/bold red]")
                return False

        # Section 4.3.1.6 & 4.3.1.7: Codec Restrictions for Encodes
        if meta.type == "ENCODE":
            is_animation = meta.anime or "animation" in keywords or "animation" in genres
            v_codec = (meta.video_codec or "").upper()
            if v_codec == "HEVC":
                if not is_animation and not meta.uhd and meta.resolution != "2160p" and (meta.video_height or 0) < 2160:
                    logger.info(f"{self.tracker}: [bold red]x265 (HEVC) for live-action encodes is permitted ONLY if source is UHD (2160p).[/bold red]")
                    return False
            elif v_codec == "AV1" and not is_animation:
                logger.info(f"{self.tracker}: [bold red]AV1 codec is permitted ONLY for animated content. Live-action AV1 encodes are forbidden.[/bold red]")
                return False

            # Encodes must use CRF or multi-pass rate control.
            rate_control = x26x_single_pass_rate_control(meta.mediainfo)
            if rate_control:
                logger.info(f"{self.tracker}: [bold red]x264/x265 encodes must use CRF or multi-pass rate control ({rate_control} detected).[/bold red]")
                return False

        # Section 4.2.1, 4.3.1.5, 6.3, 6.6, 6.8, 6.9, 6.12: Audio & Subtitle Mediainfo Checks
        if _is_str_dict(meta.mediainfo):
            media = meta.mediainfo.get("media")
            tracks_raw = media.get("track") if _is_str_dict(media) else None
            if _is_obj_list(tracks_raw):
                audio_tracks: list[dict[str, Any]] = [t for t in tracks_raw if _is_str_dict(t) and t.get("@type") == "Audio"]
                sub_tracks: list[dict[str, Any]] = [t for t in tracks_raw if _is_str_dict(t) and t.get("@type") in ("Text", "Subtitle")]

                # Section 6.8: No LPCM on non-disc
                if not meta.is_disc:
                    for a in audio_tracks:
                        fmt = str(a.get("Format", "")).upper()
                        if fmt in ("PCM", "LPCM"):
                            logger.info(f"{self.tracker}: [bold red]LPCM audio tracks are not allowed on non-disc uploads.[/bold red]")
                            return False

                # Helper to get channel count (Channels_Original is "Object Based" on Atmos/DTS:X)
                def get_channels(t: dict[str, Any]) -> int:
                    for key in ("Channels_Original", "Channels", "Channel(s)"):
                        match = re.search(r"\d+", str(t.get(key) or ""))
                        if match:
                            return int(match.group(0))
                    return 0

                # Helper to normalize the audio codec. MediaInfo reports TrueHD as "MLP FBA"
                # and DTS-HD MA / DTS:X as "DTS" with the XLL extension.
                def get_audio_codec(t: dict[str, Any]) -> str:
                    fmt = str(t.get("Format") or "").upper()
                    commercial = str(t.get("Format_Commercial_IfAny") or "").upper()
                    if fmt.startswith("MLP") or fmt == "TRUEHD" or "TRUEHD" in commercial:
                        return "TRUEHD"
                    if fmt.startswith("DTS"):
                        profile = str(t.get("Format_Profile") or "").upper()
                        features = str(t.get("Format_AdditionalFeatures") or "").upper()
                        if "XLL" in features or "MA" in profile.split(" / ") or "MASTER AUDIO" in commercial:
                            return "DTS-HD MA"
                    return fmt

                # Helper to determine if audio format is lossless
                def is_lossless_audio(t: dict[str, Any]) -> bool:
                    return get_audio_codec(t) in ("PCM", "LPCM", "TRUEHD", "FLAC", "DTS-HD MA")

                # Section 6.9: FLAC mono/stereo only on non-disc
                if not meta.is_disc:
                    for a in audio_tracks:
                        fmt = str(a.get("Format", "")).upper()
                        if fmt == "FLAC" and get_channels(a) > 2:
                            logger.info(f"{self.tracker}: [bold red]FLAC audio is allowed ONLY for Mono or Stereo (1 or 2 channels) content.[/bold red]")
                            return False

                # Section 4.2.1: Remux Audio Rules
                if meta.type == "REMUX":
                    for a in audio_tracks:
                        fmt = get_audio_codec(a)
                        ch = get_channels(a)
                        is_lossless = is_lossless_audio(a)

                        # 4.2.1.1: Lossless stereo must be FLAC 2.0
                        if is_lossless and ch == 2 and fmt != "FLAC":
                            logger.info(f"{self.tracker}: [bold red]Remux lossless stereo track ({fmt}) must be converted to FLAC 2.0.[/bold red]")
                            return False

                        # 4.2.1.2: Lossless mono must be FLAC 1.0 or DTS-HD MA 1.0
                        if is_lossless and ch == 1 and fmt in ("PCM", "LPCM", "TRUEHD"):
                            logger.info(f"{self.tracker}: [bold red]Remux lossless mono track ({fmt}) must be converted to FLAC 1.0 or DTS-HD MA 1.0.[/bold red]")
                            return False

                        # 4.2.1.3: Multi-channel lossless (>2ch) must be DTS-HD MA or TrueHD + core
                        if is_lossless and ch > 2 and fmt in ("FLAC", "PCM", "LPCM"):
                            logger.info(f"{self.tracker}: [bold red]Remux multi-channel lossless track cannot be {fmt} (must be DTS-HD MA or TrueHD).[/bold red]")
                            return False

                # Section 4.3.1.8: Encodes must not use the DD+ 5.1.2 channel layout
                if meta.type == "ENCODE":
                    for a in audio_tracks:
                        layout = _mi_text(a, "ChannelLayout") or _mi_text(a, "ChannelLayout_Original")
                        if get_audio_codec(a) == "E-AC-3" and parse_atmos_layout(layout) == (5, 1, 2):
                            logger.info(f"{self.tracker}: [bold red]Encodes must not use the DD+ 5.1.2 channel layout.[/bold red]")
                            return False

                # Section 4.3.1.5: No multi-channel lossless audio on <= 1080p encodes; concert films are exempt
                is_concert = any("concert" in k for k in keywords)
                if meta.type == "ENCODE" and not is_concert:
                    res = (meta.resolution or "").lower()
                    height = meta.video_height or 0
                    if res in ("720p", "1080p", "1080i") or (height > 0 and height <= 1080):
                        for a in audio_tracks:
                            if is_lossless_audio(a) and get_channels(a) > 2:
                                logger.info(
                                    f"{self.tracker}: [bold red]Lossless multi-channel audio ({get_audio_codec(a)}) is not permitted on 1080p or lower encodes.[/bold red]"
                                )
                                return False

                # Section 6.3: TrueHD compatibility track check
                if not meta.is_disc:
                    has_truehd = any(get_audio_codec(a) == "TRUEHD" for a in audio_tracks)
                    if has_truehd:
                        has_ac3 = any(str(a.get("Format", "")).upper() in ("AC-3", "AC3") for a in audio_tracks)
                        if not has_ac3:
                            logger.info(f"{self.tracker}: [bold red]TrueHD audio tracks must include an AC3 compatibility track.[/bold red]")
                            return False

                # Section 6.12: Default subtitles on English content.
                # This SHOULD become a MUST for personal releases.
                if meta.personalrelease and not meta.is_disc:
                    orig_lang = (meta.original_language or meta.language or "").lower()
                    if orig_lang in ("en", "eng", "english"):
                        for s in sub_tracks:
                            is_default = str(s.get("Default", "")).lower() == "yes"
                            # Forced subs (section 6.6) cover foreign-language parts and are meant to show by default.
                            is_forced = str(s.get("Forced", "")).lower() == "yes"
                            if is_default and not is_forced:
                                logger.info(f"{self.tracker}: [bold red]Subtitles should not be marked default on English content.[/bold red]")
                                return False

        if not meta.is_disc and not await self.common.check_language_requirements(meta, self.tracker, languages_to_check=["english"], check_audio=True, check_subtitle=True):
            return False

        if not meta.valid_mi_settings:
            logger.info(f"{self.tracker}: [bold red]No encoding settings in mediainfo, skipping upload.[/bold red]")
            return False

        if meta.personalrelease:
            if meta.has_multiple_default_audio_tracks:
                logger.info(f"{self.tracker}: [bold red]Multiple default audio tracks detected, skipping upload.[/bold red]")
                return False

            if meta.has_multiple_default_subtitle_tracks:
                logger.info(f"{self.tracker}: [bold red]Multiple default subtitle tracks detected, skipping upload.[/bold red]")
                return False

        # Section 3.4.1: Hybrid Remux note
        if meta.type == "REMUX" and ("hybrid" in (meta.edition or "").lower() or "hybrid" in (meta.name or "").lower() or meta.webdv):
            logger.info(f"{self.tracker}: [yellow]WEB DV/HDR10+ Hybrid Remuxes require a grade check as per rule 3.4.1.[/yellow]")

        return True

    # upload.cx returns HTTP 500 with featured and sticky enabled. Omit both from uploads and previews.
    async def get_featured(self, meta: Meta) -> dict[str, str]:
        _ = meta
        return {}

    async def get_sticky(self, meta: Meta) -> dict[str, str]:
        _ = meta
        return {}

    async def upload(self, meta: Meta) -> bool:
        # UNIT3D applies saved edits after get_data, so stale edits could restore the omitted flags.
        if edits := (meta.payload_edits or {}).get(self.tracker):
            meta.payload_edits[self.tracker] = {key: value for key, value in edits.items() if key not in ("featured", "sticky")}
        return await super().upload(meta)

    async def get_additional_data(self, meta: Meta) -> dict[str, Any]:
        return {
            "mod_queue_opt_in": await self.get_flag(meta, "modq"),
        }

    async def get_description(self, meta: Meta) -> dict[str, str]:
        desc = await DescriptionBuilder(self.tracker, self.config).general_description_generator(
            meta,
            mediainfo=False,
            nfo=False,
        )

        if meta.adult_media:
            pattern = r"(\[center\](?:(?!\[/center\]).)*\[/center\])"

            def wrap_in_spoiler(match: re.Match[str]) -> str:
                center_block = match.group(1)
                if "[img" not in center_block.lower():
                    return center_block
                return f"[center][spoiler=Screenshots]{center_block}[/spoiler][/center]"

            desc = re.sub(pattern, wrap_in_spoiler, desc, flags=re.DOTALL)
            async with aiofiles.open(f"{meta.base_dir}{'/' + 'tmp' + '/'}{meta.uuid}/[{self.tracker}]DESCRIPTION.txt", "w", encoding="utf-8") as f:
                await f.write(desc)

        return {"description": desc}

    async def get_name(self, meta: Meta) -> dict[str, str]:
        # ULCX omits the AKA for anime and Hybrid for WEB-DLs.
        components = with_imdb_title(meta, build_name_components(meta))
        if meta.anime:
            components = replace(components, alt_title="")
        ulcx_name = await build_video_name(meta, ULCX_NAME_RULES, self.tracker, components) or meta.name
        return {"name": add_incomplete_pack_marker(ulcx_name, meta, self.tracker)}
