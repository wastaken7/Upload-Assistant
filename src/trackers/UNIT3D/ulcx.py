# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, TypeIs
from urllib.parse import urlsplit

import aiofiles
from torf import TorfError, Torrent

from src.audio import parse_atmos_layout
from src.console import logger
from src.exceptions import TrackerRuleError
from src.get_desc import DescriptionBuilder
from src.get_name import build_name_components
from src.meta import Meta
from src.slot_rules.profile import AV1, SD, codec_from_text, language_code, normalize_resolution
from src.trackers.naming import BLU_NAME_RULES, add_incomplete_pack_marker, build_video_name, with_imdb_title
from src.trackers.UNIT3D import UNIT3D, ParamsList
from src.trump_reports import SEASON_PACK, TrumpPlan, TrumpSupport

Config = dict[str, Any]
ULCX_NAME_RULES = replace(BLU_NAME_RULES, hybrid_on_webdl=False)
ENCODE_TYPES = {"ENCODE", "WEBRIP"}
SCREENSHOT = re.compile(r"\[url=https?://[^\s\]]+\]\s*\[img=\d+\](https?://[^\s\[]+)\[/img\]\s*\[/url\]", re.IGNORECASE)
COMPARISON = re.compile(r"\[comparison=[^\]]+\](.*?)\[/comparison\]", re.IGNORECASE | re.DOTALL)
DISALLOWED_PAYLOAD_EXTENSIONS = {".rar", ".zip", ".7z", ".tar", ".gz", ".nfo", ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
DISC_FOLDERS = {"BDMV": "BDMV", "DVD": "VIDEO_TS", "HDDVD": "HVDVD_TS"}


def _season_data_matches(meta: Meta, tmdb_id: str = "") -> bool:
    season = meta.tmdb_season_data
    if not _is_str_dict(season) or season.get("season_number") != meta.season_int:
        return False
    expected_tmdb = tmdb_id or ULCX._tmdb_id(meta)
    if expected_tmdb:
        for key in ("tmdb_id", "show_id"):
            stored = season.get(key)
            if stored not in (None, "") and str(stored).strip() != expected_tmdb:
                return False
    return True


def season_finale_date(meta: Meta) -> date | None:
    """Use an explicitly identified finale, since an airing season may have a partial schedule."""
    if not _season_data_matches(meta):
        return None
    season = meta.tmdb_season_data or {}
    raw_episodes: object = season.get("episodes")
    if not _is_obj_list(raw_episodes) or not raw_episodes:
        return None
    episodes = [episode for episode in raw_episodes if _is_str_dict(episode) and isinstance(episode.get("episode_number"), int)]
    if len(episodes) != len(raw_episodes):
        return None
    finale = max(episodes, key=lambda episode: episode["episode_number"])
    if finale.get("episode_type") not in {"finale", "series_finale", "season_finale"}:
        return None
    try:
        return date.fromisoformat(finale.get("air_date") or "")
    except TypeError, ValueError:
        return None


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


def _mi_text(track: dict[str, Any], key: str) -> str:
    """A MediaInfo field as text; exported MediaInfo stores missing fields as ``{}``."""
    value = track.get(key)
    return value.strip() if isinstance(value, str) else ""


def _first_track(mediainfo: object, track_type: str) -> dict[str, Any] | None:
    if not _is_str_dict(mediainfo):
        return None
    media = mediainfo.get("media")
    tracks = media.get("track") if _is_str_dict(media) else None
    if not _is_obj_list(tracks):
        return None
    return next((t for t in tracks if _is_str_dict(t) and t.get("@type") == track_type), None)


def _audio_tracks(meta: Meta) -> list[dict[str, Any]]:
    media = (meta.mediainfo or {}).get("media")
    tracks = media.get("track") if _is_str_dict(media) else None
    return [track for track in tracks if _is_str_dict(track) and track.get("@type") == "Audio"] if _is_obj_list(tracks) else []


def _media_channels(track: dict[str, Any]) -> int:
    for key in ("Channels_Original", "Channels", "Channel(s)"):
        match = re.match(r"\d+", str(track.get(key) or ""))
        if match:
            return int(match.group())
    return 0


def _audio_codec(track: dict[str, Any]) -> str:
    fmt = _mi_text(track, "Format").upper()
    commercial = _mi_text(track, "Format_Commercial_IfAny").upper()
    if fmt.startswith(("MLP", "TRUEHD")) or "TRUEHD" in commercial:
        return "TRUEHD"
    if fmt.startswith("DTS"):
        profile = _mi_text(track, "Format_Profile").upper()
        features = _mi_text(track, "Format_AdditionalFeatures").upper()
        if "XLL" in features.split() or "MA" in profile.split(" / ") or "MASTER AUDIO" in commercial:
            return "DTS-HD MA"
    return fmt


LOSSLESS_CODECS = {"PCM", "LPCM", "TRUEHD", "FLAC", "DTS-HD MA", "ALAC", "WAVPACK", "APE"}


def _description_note(description: str, label: str) -> str:
    text = re.sub(r"\[/?(?:b|i|u|code|list|center|\*)\]", "", description, flags=re.IGNORECASE)
    match = re.search(rf"^[ \t]*(?:{label})[ \t]*:[ \t]*([^\r\n]*\S)", text, re.IGNORECASE | re.MULTILINE)
    if not match:
        match = re.search(rf"\[(?:spoiler|hide)=(?:{label})\s*:?\]\s*([^\[]\S.*?)\[/(?:spoiler|hide)\]", text, re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def _is_encode_source_note(source: str) -> bool:
    """Return True when a free-form Sources note explicitly names an encode or re-encoded rip."""
    if not source:
        return False
    return bool(
        re.search(
            r"\b(?:bd[ .\-]?rip|br[ .\-]?rip|web[ .\-]?rip|dvd[ .\-]?rip|x\.?26[45]|xvid|divx|re-?encodes?|encodes?)\b",
            source,
            re.IGNORECASE,
        )
    )


def _description_notes(meta: Meta, label: str) -> list[str]:
    fields = (meta.description, meta.description_override, meta.description_inline, meta.description_file_content, meta.description_link_content)
    return [note for field in fields if field and (note := _description_note(field, label))]


def has_description_note(meta: Meta, label: str) -> bool:
    return bool(_description_notes(meta, label))


def has_staff_approval(meta: Meta, rule: str, *, description: str | None = None) -> bool:
    """After editing, only the submitted description can establish approval."""
    label = rf"ULCX staff approval\s*\({re.escape(rule)}\)"
    return has_description_note(meta, label) if description is None else bool(_description_note(description, label))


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
    video = _first_track(mediainfo, "Video")
    if video is None:
        return None
    encoder = _x26x_encoder(video)
    if encoder is None:
        return None
    settings = _parse_encoder_settings(_mi_text(video, "Encoded_Library_Settings"))
    if not settings:
        return None
    rc = settings.get("rc", "")
    if rc in {"cqp", "qp"}:
        return "constant QP"
    if rc not in ("abr", "cbr"):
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
    search_whole_title = True
    allows_external_subtitles = False
    reject_english_original_bloat = True
    _CATEGORY_IDS: ClassVar[dict[str, str]] = {"MOVIE": "1", "TV": "2"}
    _TYPE_IDS: ClassVar[dict[str, str]] = {"DISC": "1", "REMUX": "2", "ENCODE": "3", "DVDRIP": "3", "WEBDL": "4", "WEBRIP": "5", "HDTV": "6"}
    _RESOLUTION_IDS: ClassVar[dict[str, str]] = {
        "8640p": "10",
        "4320p": "1",
        "2160p": "2",
        "1440p": "3",
        "1080p": "3",
        "1080i": "4",
        "720p": "5",
        "576p": "6",
        "576i": "7",
        "480p": "8",
        "480i": "9",
    }
    base_url = "https://upload.cx"
    # Published list, supplemented by the blocked groups API.
    banned_groups = (
        "4K4U",
        "Alcaide_Kira",
        "AROMA",
        "BiTOR",
        "d3g",
        "EDGE2020 (Encodes)",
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
        "NuBz (Encodes)",
        "OFT",
        "PHOCiS",
        "PiRaTeS",
        "QxR",
        "R&H",
        "Ralphy (Encodes)",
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

    def _wants_torrent_details(self, meta: Meta) -> bool:
        # ULCX evaluates slots even when the global slot_rules setting is off.
        from src.slot_rules.registry import SLOT_CATEGORIES

        return meta.category in SLOT_CATEGORIES

    @staticmethod
    def _tmdb_id(meta: Meta) -> str:
        raw = meta.tmdb if meta.tmdb not in (None, "", 0, "0") else meta.tmdb_id
        text = str(raw).strip() if raw is not None else ""
        return text if re.fullmatch(r"[1-9][0-9]*", text) else ""

    async def get_tmdb(self, meta: Meta) -> dict[str, str]:
        return {"tmdb": self._tmdb_id(meta) or "0"}

    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        if not any(key == "tmdbId" for key, _ in request_params) and (tmdb_id := self._tmdb_id(meta)):
            request_params = [*request_params, ("tmdbId", tmdb_id)]
        if not any(key == "categories[]" for key, _ in request_params):
            category = (await self.get_category_id(meta))["category_id"]
            request_params = [*request_params, ("categories[]", category)]
        return await super().get_search_urls(meta, request_params)

    async def get_additional_checks(self, meta: Meta) -> bool:
        keywords = [str(k).lower() for k in (meta.keywords or [])]
        genres = [str(g).lower().strip() for g in (meta.genres if isinstance(meta.genres, list) else (meta.genres or "").split(","))]
        is_encode = meta.type in ENCODE_TYPES

        tmdb_id = self._tmdb_id(meta)
        if not tmdb_id:
            raise TrackerRuleError("A TMDB page is required (2.11).")

        forbidden_genres = {"sporting event", "music video", "youtube video", "social media content"}
        forbidden_manual = forbidden_genres | {"sport", "sports", "software"}
        if (
            meta.is_sports
            or meta.category not in self.supported_categories
            or (meta.manual_category or "").lower().strip() in forbidden_manual
            or forbidden_genres.intersection(genres)
        ):
            raise TrackerRuleError("This content category is forbidden (section 2).")

        if (meta.adult_media or meta.tmdb_adult_media) and not has_staff_approval(meta, "2.7"):
            raise TrackerRuleError("Explicit content requires evidence of ULCX staff approval under the artistic-merit rule (2.7).")

        # A qualifying digital-source remux or WEB-DL is covered by 4.2 and 4.4.1.1.
        if meta.pre_release and not ((meta.source or "").upper() == "DCP" and meta.type in {"REMUX", "WEBDL"}):
            raise TrackerRuleError("Camera recordings and pre-release content are forbidden.")

        if meta.category == "TV" and meta.episode and not meta.tv_pack:
            if (meta.season_int or 0) > 0 and not _season_data_matches(meta, tmdb_id):
                from src.tmdb import get_season_details

                season_data = await get_season_details(int(tmdb_id), meta.season_int)
                if _is_str_dict(season_data) and season_data:
                    season_data = {**season_data, "tmdb_id": int(tmdb_id)}
                meta.tmdb_season_data = season_data
            finale = season_finale_date(meta)
            if finale is not None and datetime.now(UTC).date() >= finale + timedelta(days=3) and not has_staff_approval(meta, "4.5.4"):
                raise TrackerRuleError("Single episodes close three days after the season finale (4.5.2).")

        if meta.hardcoded_subs and (meta.hardcoded_subs_language or "").lower().strip() not in {"en", "eng", "english"}:
            raise TrackerRuleError("Hardcoded subtitles must be identified as English (7.5).")

        # Section 3.1.6 & 4.1.2.1: Disc Structure Checks
        if meta.is_disc == "BDMV" and meta.discs_missing_certificate:
            raise TrackerRuleError("Disc source(s) missing BD certificate.")

        if meta.is_disc in {"DVD", "HDDVD"} and meta.filelist:
            required = DISC_FOLDERS[meta.is_disc]
            if not any(required in re.split(r"[/\\]", str(f).upper())[:-1] for f in meta.filelist):
                raise TrackerRuleError(f"This full disc must contain a {required} folder.")

        # Section 3.1.7: Container Format Check (.mkv except HDTV .ts)
        if not meta.is_disc and meta.container:
            container = meta.container.lower()
            if meta.type == "HDTV":
                if container not in ("mkv", "ts"):
                    raise TrackerRuleError("HDTV uploads must be .mkv or .ts.")
            elif container != "mkv":
                raise TrackerRuleError(f"All non-disc files must be .mkv (found '.{container}').")

        if meta.type and "dvd" in meta.type.lower() and "rip" in meta.type.lower():
            raise TrackerRuleError("DVDRIPs are not allowed.")

        # Section 4.3.1.1: Encodes min resolution 720p
        if is_encode:
            height = meta.video_height or 0
            width = meta.video_width or 0
            if normalize_resolution(meta.resolution) == SD or (0 < height < 720 and width < 1280) or (height == 720 and 0 < width < 1280):
                raise TrackerRuleError("Standard-definition encodes are forbidden (4.3.1.1).")

        # Section 4.3.1.6 & 4.3.1.7: Codec Restrictions for Encodes
        if is_encode:
            stop_motion = any(re.search(r"\bstop[ -]motion\b", word) for word in keywords)
            is_animation = meta.anime or "animation" in keywords or "animation" in genres or stop_motion
            v_codec = (meta.video_codec or "").upper()
            if v_codec in {"HEVC", "H.265", "X265"}:
                source = " ".join(_description_notes(meta, "sources?"))
                uhd = meta.uhd or meta.resolution == "2160p" or (meta.video_height or 0) >= 2160
                if not is_animation and not uhd and not re.search(r"\b(?:UHD|2160p|4K)\b", source, re.IGNORECASE):
                    raise TrackerRuleError("x265 (HEVC) for live-action encodes is permitted ONLY if source is UHD (2160p).")
            elif v_codec == "AV1" and (not is_animation or stop_motion):
                raise TrackerRuleError("AV1 codec is permitted ONLY for animated content. Live-action AV1 encodes are forbidden.")

            # Encodes must use CRF or multi-pass rate control.
            rate_control = x26x_single_pass_rate_control(meta.mediainfo)
            if rate_control:
                raise TrackerRuleError(f"x264/x265 encodes must use CRF or multi-pass rate control ({rate_control} detected).")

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
                            raise TrackerRuleError("LPCM audio tracks are not allowed on non-disc uploads.")

                # Section 6.9: FLAC mono/stereo only on non-disc
                if not meta.is_disc:
                    for a in audio_tracks:
                        fmt = str(a.get("Format", "")).upper()
                        if fmt == "FLAC" and _media_channels(a) > 2:
                            if meta.anime and has_staff_approval(meta, "6.9"):
                                continue
                            raise TrackerRuleError("FLAC audio is allowed ONLY for Mono or Stereo (1 or 2 channels) content.")

                # Section 4.2.1: Remux Audio Rules
                if meta.type == "REMUX":
                    for a in audio_tracks:
                        fmt = _audio_codec(a)
                        ch = _media_channels(a)
                        is_lossless = fmt in LOSSLESS_CODECS

                        # 4.2.1.1: Lossless stereo must be FLAC 2.0
                        if is_lossless and ch == 2 and fmt != "FLAC":
                            raise TrackerRuleError(f"Remux lossless stereo track ({fmt}) must be converted to FLAC 2.0.")

                        # 4.2.1.2: Lossless mono must be FLAC 1.0 or DTS-HD MA 1.0
                        if is_lossless and ch == 1 and fmt not in {"FLAC", "DTS-HD MA"}:
                            raise TrackerRuleError(f"Remux lossless mono track ({fmt}) must be converted to FLAC 1.0 or DTS-HD MA 1.0.")

                        # 4.2.1.3: Multi-channel lossless (>2ch) must be DTS-HD MA or TrueHD + core
                        if is_lossless and ch > 2 and fmt not in {"DTS-HD MA", "TRUEHD"}:
                            raise TrackerRuleError(f"Remux multi-channel lossless track cannot be {fmt} (must be DTS-HD MA or TrueHD).")

                # Section 4.3.1.8: Encodes must not use the DD+ 5.1.2 channel layout
                if is_encode:
                    for a in audio_tracks:
                        layouts = (_mi_text(a, "ChannelLayout"), _mi_text(a, "ChannelLayout_Original"))
                        if _audio_codec(a) == "E-AC-3" and any(layout == "5.1.2" or parse_atmos_layout(layout) == (5, 1, 2) for layout in layouts):
                            raise TrackerRuleError("Encodes must not use the DD+ 5.1.2 channel layout.")

                # Section 4.3.1.5: No multi-channel lossless audio on <= 1080p encodes; concert films are exempt
                is_concert = any("concert" in k for k in keywords)
                if is_encode and not is_concert:
                    res = normalize_resolution(meta.resolution)
                    height = meta.video_height or 0
                    if res in {"720p", "1080p", SD} or (res in {None, "OTHER"} and 0 < height <= 1080):
                        for a in audio_tracks:
                            if _audio_codec(a) in LOSSLESS_CODECS and _media_channels(a) > 2:
                                raise TrackerRuleError(f"Lossless multi-channel audio ({_audio_codec(a)}) is not permitted on 1080p or lower encodes.")

                # Section 6.3: TrueHD compatibility track check
                if not meta.is_disc:
                    truehd_tracks = [a for a in audio_tracks if _audio_codec(a) == "TRUEHD"]
                    ac3_tracks = [a for a in audio_tracks if _audio_codec(a) in {"AC-3", "AC3"}]
                    for track in truehd_tracks:
                        language = language_code(_mi_text(track, "Language"))
                        embedded = any(re.search(r"\bAC-?3\b", _mi_text(track, field), re.IGNORECASE) for field in ("Format", "Format_AdditionalFeatures", "MuxingMode"))
                        if not embedded and not any(not language or language_code(_mi_text(a, "Language")) in {None, language} for a in ac3_tracks):
                            raise TrackerRuleError("TrueHD audio tracks must include an AC3 compatibility track.")
                    if not truehd_tracks and any("compatibility" in _mi_text(a, "Title").lower() for a in ac3_tracks):
                        raise TrackerRuleError("AC3 compatibility tracks are only permitted for TrueHD (6.3).")

                if not meta.is_disc and not self.check_track_languages(meta, audio_tracks, sub_tracks):
                    return False

        if (
            not meta.is_disc
            and not meta.hardcoded_subs
            and language_code(meta.original_language or meta.language) != "en"
            and not await self.common.check_language_requirements(meta, self.tracker, languages_to_check=["english"], check_audio=True, check_subtitle=True)
        ):
            return False

        video = _first_track(meta.mediainfo, "Video")
        has_mi_settings = bool(_mi_text(video, "Encoded_Library_Settings")) if video is not None else bool(meta.valid_mi_settings)
        if is_encode and not has_mi_settings and not has_description_note(meta, "encode settings|encoding settings|encode log|encoding log"):
            raise TrackerRuleError("No encoding settings in mediainfo or description (4.3.1.4).")

        if meta.personalrelease:
            if meta.has_multiple_default_audio_tracks:
                raise TrackerRuleError("Multiple default audio tracks detected.")

            if meta.has_multiple_default_subtitle_tracks:
                raise TrackerRuleError("Multiple default subtitle tracks detected.")

        # Section 3.4.1: Hybrid Remux note
        if self.needs_hybrid_grade_check(meta):
            logger.info(f"{self.tracker}: [yellow]WEB DV/HDR10+ Hybrid Remuxes require a grade check as per rule 3.4.1.[/yellow]")

        return True

    def check_track_languages(self, meta: Meta, audio: list[dict[str, Any]], subtitles: list[dict[str, Any]]) -> bool:
        original = language_code(meta.original_language or meta.language)
        allowed: set[str | None] = {"en", original, None}
        audio_languages = {language_code(_mi_text(track, "Language")) for track in audio}
        if original and audio_languages - allowed:
            raise TrackerRuleError("Audio must be in the original language or English (6.1).")
        forced_languages: set[str | None] = {original, None}
        if "en" in audio_languages:
            forced_languages.add("en")
        if original and any(_mi_text(track, "Forced").lower() == "yes" and language_code(_mi_text(track, "Language")) not in forced_languages for track in subtitles):
            raise TrackerRuleError("Forced subtitles must match the original language or an included English dub (6.6).")
        if not original:
            return True

        english_subtitles = [track for track in subtitles if language_code(_mi_text(track, "Language")) == "en"]
        # Rule 6.6 permits forced languages. Rule 6.12 still applies to their default flag.
        wrong_default = any(_mi_text(track, "Default").lower() == "yes" and (original == "en" or track not in english_subtitles) for track in subtitles)
        missing_default = original != "en" and english_subtitles and not any(_mi_text(track, "Default").lower() == "yes" for track in english_subtitles)
        missing_original = original != "en" and None not in audio_languages and "en" in audio_languages and original not in audio_languages
        if wrong_default or missing_default or missing_original:
            if meta.personalrelease:
                raise TrackerRuleError("Audio and default subtitles must follow the original-language rules for personal releases (6.10 and 6.12).")
            logger.info(f"{self.tracker}: Audio and default subtitles should follow the original-language rules (6.10 and 6.12).")
        return True

    async def get_additional_data(self, meta: Meta) -> dict[str, Any]:
        return {
            "mod_queue_opt_in": await self.get_flag(meta, "modq"),
        }

    def validate_upload_payload(self, meta: Meta, data: dict[str, str], torrent_bytes: bytes) -> str | None:
        tmdb_id = self._tmdb_id(meta)
        if not re.fullmatch(r"[1-9][0-9]*", data.get("tmdb", "")):
            return "A TMDB page is required (2.11)."
        if not tmdb_id or data["tmdb"] != tmdb_id:
            return "The submitted TMDB ID must match the release used for the slot check."
        if "internal" in (meta.payload_edits or {}).get(self.tracker, {}) and str(data.get("internal", "0")) != str(int(self.is_internal_release(meta))):
            return "Internal status must match the release used for the slot check."
        expected_classification = (
            ("category_id", self._CATEGORY_IDS.get(meta.category, "0"), "Category"),
            ("type_id", self._TYPE_IDS.get(meta.type or "", "0"), "Type"),
            ("resolution_id", self._RESOLUTION_IDS.get(meta.resolution, "10"), "Resolution"),
        )
        for field, expected, label in expected_classification:
            if field in data and str(data[field]) != expected:
                return f"{label} must match the release used for preflight and slot checks."
        try:
            torrent = Torrent.read_stream(torrent_bytes)
        except TorfError:
            return "The selected torrent could not be validated."

        description = data.get("description", "")
        return self.validate_torrent(meta, torrent, description) or self.validate_description(meta, data, description)

    def validate_torrent(self, meta: Meta, torrent: Torrent, description: str) -> str | None:
        paths = [Path(str(file)) for file in torrent.files]
        if any(path.suffix.lower() in DISALLOWED_PAYLOAD_EXTENSIONS or re.search(r"\.r\d{2}$", path.name, re.IGNORECASE) for path in paths):
            return "The torrent contains an archive, external subtitle or NFO. Attach the NFO in its dedicated field (3.1.1)."

        if meta.is_disc:
            if meta.three_d and meta.is_disc in {"BDMV", "ISO"}:
                if not paths or any(path.suffix.lower() != ".iso" for path in paths):
                    return "3D Blu-ray full discs must use ISO files (4.1.2.1)."
                disc_count = len(paths)
            elif meta.is_disc == "ISO":
                return "ISO files are only allowed for 3D Blu-ray full discs; non-3D ISOs are disallowed (4.1.2.1)."
            else:
                folder = DISC_FOLDERS.get(meta.is_disc)
                required_extensions = {"BDMV": {".m2ts", ".mpls", ".clpi"}, "DVD": {".vob", ".ifo"}, "HDDVD": {".evo"}}.get(meta.is_disc, set())
                disc_roots: dict[tuple[str, ...], set[str]] = {}
                for path in paths:
                    parts = tuple(part.upper() for part in path.parts[:-1])
                    if folder in parts:
                        disc_roots.setdefault(parts[: parts.index(folder)], set()).add(path.suffix.lower())
                    elif not set(parts) & {"CERTIFICATE", "ADV_OBJ", "ANY!", "FAB!"} and path.name.lower() != "disc.inf":
                        return f"Unexpected file outside the {folder or 'required disc'} structure (3.1.1)."
                if not disc_roots or any(not required_extensions <= extensions for extensions in disc_roots.values()):
                    return f"Each full disc must include its playable {folder or 'disc'} structure (4.1.2.1)."
                disc_count = len(disc_roots)
            if disc_count > 1 and not _description_note(description, "retail set|retail release"):
                return "Identify the single retail set in the description for a multi-disc upload (4.1.2.2)."
            return None

        extensions = {".mkv", ".ts"} if meta.type == "HDTV" else {".mkv"}
        if not paths or any(path.suffix.lower() not in extensions for path in paths):
            return "Only playback MKVs may be included. HDTV also permits TS files (3.1.1 and 3.1.7)."
        if (meta.category == "MOVIE" or not meta.tv_pack) and torrent.mode != "singlefile":
            return "Movies and single episodes must use a single-file torrent (3.1.2 and 3.1.3)."
        if meta.filelist and sorted(path.name for path in paths) != sorted(Path(file).name for file in meta.filelist):
            return "The torrent's media filenames differ from the prepared release (3.2.2)."
        if meta.category == "TV":
            seasons = {int(match) for path in paths for match in re.findall(r"(?<![a-z0-9])S(\d{1,3})(?=E\d|[^a-z0-9]|$)", str(path), re.IGNORECASE)}
            if len(seasons) > 1:
                return "Multi-season packs are limited to official Full Disc sets (3.1.4)."
            if not meta.tv_pack and meta.tvdb_season_int is not None and meta.tvdb_episode_int is not None:
                aired = (meta.tvdb_season_int, meta.tvdb_episode_int)
                if (meta.season_int, meta.episode_int) != aired and not _description_note(description, "episode ordering|TVDB ordering"):
                    return "Document why the release uses an alternative to TVDB aired ordering (3.1.5)."
        return None

    def validate_description(self, meta: Meta, data: dict[str, str], description: str) -> str | None:
        from src.trackersetup import get_tracker_comment_hosts

        if len(set(SCREENSHOT.findall(description))) < 3:
            return "The description must have at least three distinct linked screenshot thumbnails (7.1)."
        domains = {host for tracker, hosts in get_tracker_comment_hosts(self.config).items() if tracker != self.tracker for host in hosts} - {"upload.cx"}
        for match in re.finditer(r"https?://[^\s\[\]<>\"']+", description, re.IGNORECASE):
            try:
                host = (urlsplit(match.group()).hostname or "").rstrip(".")
            except ValueError:
                return "The description contains a malformed URL."
            if any(host == domain or host.endswith(f".{domain}") for domain in domains):
                return "The description links to another tracker (7.4)."
        if re.search(r"\[(?:youtube|video|trailer)(?:=[^\]]*)?\]|<iframe\b|^\s*(?:\[b\])?(?:synopsis|plot summary)\s*:", description, re.IGNORECASE | re.MULTILINE):
            return "Remove the embedded trailer or synopsis from the description (7.4)."
        if meta.hardcoded_subs and language_code(_description_note(description, "hardcoded subtitles")) != "en":
            return "Declare the English hardcoded subtitles in the description (7.5)."
        if (meta.adult_media or meta.tmdb_adult_media) and not has_staff_approval(meta, "2.7", description=description):
            return "Explicit content requires evidence of ULCX staff approval in the description (2.7)."
        if meta.category == "TV" and meta.episode and not meta.tv_pack:
            finale = season_finale_date(meta)
            needs_episode_approval = (finale is not None and datetime.now(UTC).date() >= finale + timedelta(days=3)) or bool(meta.get("ULCX_season_pack_exception"))
            if needs_episode_approval and not has_staff_approval(meta, "4.5.4", description=description):
                return "Single-episode exception uploads require ULCX staff approval in the description (4.5.4)."

        personal = meta.personalrelease or str(data.get("personal_release")) == "1"
        if personal and meta.has_multiple_default_audio_tracks:
            return "Multiple default audio tracks detected."
        if personal and meta.has_multiple_default_subtitle_tracks:
            return "Multiple default subtitle tracks detected."
        source = _description_note(description, "sources?")
        if personal and not source:
            return "List all sources used in the personal release description (7.3)."
        is_encode = meta.type in ENCODE_TYPES
        is_av1 = codec_from_text(meta.video_codec) == AV1
        video = _first_track(meta.mediainfo, "Video") or {}
        if is_encode and not _mi_text(video, "Encoded_Library_Settings") and not _description_note(description, "encode settings|encoding settings|encode log|encoding log"):
            return "Include the encoding settings in MediaInfo or in the description (4.3.1.4)."
        general = _first_track(meta.mediainfo, "General") or {}
        encoder_fields = (
            _mi_text(general, "Encoded_Application"),
            _mi_text(general, "Encoded_Library"),
            _mi_text(video, "Encoded_Application"),
            _mi_text(video, "Encoded_Library"),
            _mi_text(video, "Encoded_Library_Name"),
        )
        if is_encode and any("handbrake" in field.casefold() for field in encoder_fields):
            if personal:
                return "HandBrake encodes are discouraged and this is a personal release (4.3.1.12)."
            logger.info(f"{self.tracker}: HandBrake encodes are discouraged (4.3.1.12).")
        has_comparison = any(len(set(re.findall(r"https?://[^\s,\[\]]+", block))) >= 2 for block in COMPARISON.findall(description))
        if is_encode and _is_encode_source_note(source) and (not has_staff_approval(meta, "4.3.1.3", description=description) or not has_comparison):
            return "An encode sourced from another encode requires staff pre-approval and comparisons (4.3.1.3)."
        audio = _audio_tracks(meta)
        if (
            not meta.is_disc
            and any(_audio_codec(track) == "FLAC" and _media_channels(track) > 2 for track in audio)
            and not (meta.anime and has_staff_approval(meta, "6.9", description=description))
        ):
            return "Multi-channel FLAC audio requires anime eligibility and ULCX staff approval in the description (6.9)."
        if not meta.is_disc and any(not language_code(_mi_text(track, "Language")) for track in audio) and not _description_note(description, "audio languages?"):
            return "Identify any unlabelled audio languages in the description (6.2)."
        lossless_web = meta.type == "WEBDL" and any(_audio_codec(track) in LOSSLESS_CODECS and _media_channels(track) > 2 for track in audio)
        digital_remux = meta.type == "REMUX" and (meta.source or "").upper() in {"WEB", "DCP"}
        if ((is_encode and (is_av1 or personal)) or lossless_web or digital_remux) and not has_comparison:
            return "Include the required video comparison in the description (4.2, 4.3.1.9 or 4.4.1.1)."
        if personal and is_encode and not _description_note(description, "encode log|encoding log"):
            return "Include the encode log for this personal release (4.3.1.10)."
        if personal and meta.type == "REMUX" and not _description_note(description, "demux log|eac3to log"):
            return "Include the demux log for this personal remux (4.2.1.4)."
        needs_grade_check = self.needs_hybrid_grade_check(meta, description=description)
        if personal and needs_grade_check and (not has_comparison or not _description_note(description, "release notes|hybrid notes")):
            return "Include release notes and source comparisons for this personal hybrid remux (4.2.1.4)."
        if needs_grade_check and not _description_note(description, "grade check"):
            return "Document the WEB DV/HDR10+ hybrid remux grade check (3.4.1)."
        return None

    @staticmethod
    def needs_hybrid_grade_check(meta: Meta, *, description: str | None = None) -> bool:
        if meta.type != "REMUX":
            return False
        name_and_edition = f"{meta.edition or ''} {meta.name or ''}"
        details = f"{name_and_edition} {meta.hdr or ''}"
        notes = (
            [_description_note(description, "sources?|release notes|hybrid notes")]
            if description is not None
            else _description_notes(meta, "sources?|release notes|hybrid notes")
        )
        source_notes = " ".join(note for note in notes if note)
        if re.search(r"\b(?:WEBDV\b|WEB(?:[- ]?DL)?[- ]+(?:DV\b|DOLBY\s+VISION\b|HDR10\+))", f"{name_and_edition} {source_notes}", re.IGNORECASE):
            return True
        has_dynamic_hdr = bool(re.search(r"\b(?:DV\b|DOLBY\s+VISION\b|HDR10\+)", details, re.IGNORECASE))
        if not has_dynamic_hdr:
            return False
        has_hybrid = bool(meta.webdv) or bool(re.search(r"\bHYBRID\b", details, re.IGNORECASE))
        has_web_evidence = (
            (meta.source or "").upper() in {"WEB", "WEB-DL", "WEBDL"}
            or bool(meta.service)
            or bool(re.search(r"\b(?:WEB[- ]?DL|WEBDL|WEB(?:[- ]?DL)?[- ]+HYBRID|HYBRID[- ]+WEB(?:[- ]?DL)?)\b", name_and_edition, re.IGNORECASE))
            or bool(re.search(r"\bWEB(?:[- ]?DL)?\b", source_notes, re.IGNORECASE))
        )
        return has_hybrid and has_web_evidence

    async def get_description(self, meta: Meta) -> dict[str, str]:
        desc = await DescriptionBuilder(self.tracker, self.config).general_description_generator(
            meta,
            mediainfo=False,
            nfo=False,
            tv_info=False,
        )

        if meta.hardcoded_subs and language_code(meta.hardcoded_subs_language) == "en":
            desc = f"Hardcoded subtitles: English\n\n{desc}"

        if meta.adult_media or meta.tmdb_adult_media:
            pattern = r"(\[center\](?:(?!\[/center\]).)*\[/center\])"

            def wrap_in_spoiler(match: re.Match[str]) -> str:
                center_block = match.group(1)
                if "[img" not in center_block.lower():
                    return center_block
                return f"[center][spoiler=Screenshots]{center_block}[/spoiler][/center]"

            desc = re.sub(pattern, wrap_in_spoiler, desc, flags=re.DOTALL)
        if meta.hardcoded_subs or meta.adult_media or meta.tmdb_adult_media:
            async with aiofiles.open(Path(meta.base_dir) / "tmp" / meta.uuid / f"[{self.tracker}]DESCRIPTION.txt", "w", encoding="utf-8") as f:
                await f.write(desc)

        return {"description": desc}

    async def get_name(self, meta: Meta) -> dict[str, str]:
        # ULCX omits the AKA for anime and Hybrid for WEB-DLs.
        components = with_imdb_title(meta, build_name_components(meta))
        if meta.anime:
            components = replace(components, alt_title="")
        ulcx_name = await build_video_name(meta, ULCX_NAME_RULES, self.tracker, components) or meta.name
        return {"name": add_incomplete_pack_marker(ulcx_name, meta, self.tracker)}
