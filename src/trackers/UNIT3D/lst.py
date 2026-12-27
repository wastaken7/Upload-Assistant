# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from pathlib import Path
from typing import Any, TypeIs

import aiofiles

from src import payload_preview, unit3d_catalogs
from src.console import logger
from src.exceptions import TrackerRuleError
from src.meta import Meta
from src.music.sources import DiscogsEnricher
from src.trackers.common import Common
from src.trackers.naming import BLU_NAME_RULES, add_incomplete_pack_marker, build_video_name
from src.trackers.UNIT3D import UNIT3D, lst_rules
from src.trump_reports import TrumpPlan, TrumpSupport, is_exact_trump

Config = dict[str, Any]


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


# Slot identity and eligibility must survive preview edits and saved retries.
VIDEO_FIELDS = {
    "category_id",
    "type_id",
    "resolution_id",
    "tmdb",
    "imdb",
    "season_number",
    "episode_number",
    "internal",
    "personal_release",
    "provider",
    "hdr_dv",
    "edition_id",
    "region_id",
    "mediainfo",
    "bdinfo",
}

LST_HDR_DV = (
    "HDR10",
    "HDR10+",
    "DV P5",
    "DV P7 HDR",
    "DV P8 HDR",
    "DV P10 HDR",
    "DV P7 HDR10+",
    "DV P8 HDR10+",
    "DV P10 HDR10+",
    "HLG",
    "PQ10",
)


def lst_hdr_dv(meta: Meta) -> str:
    """Map the detected HDR format to an LST value, or "" when it does not fit one exactly."""
    words = str(meta.hdr or "").split()
    hdr10 = "HDR10+" if "HDR10+" in words else "HDR" if "HDR" in words else ""
    if "DV" in words:
        profile = lst_rules.dv_profile(meta)
        if profile == 5 and not hdr10:
            return "DV P5"
        value = f"DV P{profile} {hdr10}" if profile in (7, 8, 10) and hdr10 else ""
    elif hdr10:
        value = "HDR10" if hdr10 == "HDR" else hdr10
    else:
        value = next((word for word in words if word in ("HLG", "PQ10")), "")
    return value if value in LST_HDR_DV else ""


class LST(UNIT3D):
    """
    LST is an ENGLISH Private Torrent Tracker for MOVIES / TV / GENERAL
    """

    tracker = "LST"
    display_name = "LST"
    require_complete_video_search = True
    search_whole_title = True
    slot_search_fields = ("provider", "hdr_dv", "edition", "is_3d", "seeders", "region")
    allows_external_subtitles = False
    allows_bloated_audio = True
    base_url = "https://lst.gg"
    banned_groups = ()
    banned_url = f"{base_url}/api/bannedReleaseGroups"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    trump_reports_url = f"{base_url}/api/reports/torrents"
    # LST cannot list existing reports; its reports carry a reason instead of comparisons.
    trump_support = TrumpSupport(note=True)
    supported_categories = ("TV", "MOVIE", "BOOK", "MUSIC", "XXX")
    tracker_urls = ("https://lst.gg",)

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="LST")
        self.config: Config = config
        self.common = Common(config)

    def needs_whole_title(self, meta: Meta) -> bool:
        # The sole-source preservation exception and SD availability depend on
        # other formats. Keep normal WEBRip/WEB-DL coexistence searches scoped.
        return super().needs_whole_title(meta) and (lst_rules.is_legacy_video(meta) or (lst_rules.is_sd(meta) and meta.type != "WEBRIP"))

    def _resolution_1440p(self) -> str:
        # Never silently submit 1440p as 1080p. Use a confirmed site ID if the
        # bundled catalog has not yet been refreshed.
        override = str(self.tracker_config.get("resolution_id_1440p") or "").strip()
        resolutions = dict(unit3d_catalogs.classification_choices("LST", "resolutions"))
        if override.isdecimal() and int(override) > 0 and str(int(override)) not in resolutions:
            return str(int(override))
        return next((key for key, label in resolutions.items() if "1440p" in label.lower()), "")

    async def get_resolution_id(self, meta: Meta, resolution: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        if meta.category not in ("MOVIE", "TV"):
            return await super().get_resolution_id(meta, resolution, reverse, mapping_only)
        if not (mapping_only or reverse) and (resolution or meta.resolution) != "1440p":
            return await super().get_resolution_id(meta, resolution)
        mapping = await super().get_resolution_id(meta, mapping_only=True)
        mapping.pop("1440p", None)
        if value := self._resolution_1440p():
            mapping["1440p"] = value
        if mapping_only:
            return mapping
        if reverse:
            return {v: k for k, v in mapping.items()}
        return {"resolution_id": value}

    async def get_additional_checks(self, meta: Meta) -> bool:
        meta.pop("LST_rule_reviews", None)
        meta.pop("LST_reviewed", None)
        if meta.category not in ("MOVIE", "TV"):
            return True

        result = lst_rules.assess(meta)
        if meta.resolution == "1440p" and not self._resolution_1440p():
            result.errors.append("No verified 1440p resolution ID. Set LST resolution_id_1440p to the site-confirmed value.")
        if meta.is_disc in {"HDDVD", "ISO"} and not (await self.get_bdinfo(meta))["bdinfo"]:
            tool = "hddvdinfo" if meta.is_disc == "HDDVD" else "BDInfo"
            result.errors.append(f"Supply the {tool} QUICK SUMMARY as BD_SUMMARY_00.txt in this release's job directory.")
        for warning in result.warnings:
            logger.info(f"LST: [yellow]{warning}[/yellow]")
        if result.errors:
            raise TrackerRuleError(" ".join(result.errors))
        if result.reviews:
            meta["LST_rule_reviews"] = result.reviews
            for condition in result.reviews:
                logger.info(f"LST: [yellow]Review required. {condition}[/yellow]")
            return False
        return True

    def uses_bdinfo(self, meta: Meta) -> bool:
        return super().uses_bdinfo(meta) or (meta.category in ("MOVIE", "TV") and meta.is_disc in {"HDDVD", "ISO"})

    async def get_bdinfo(self, meta: Meta) -> dict[str, str]:
        if meta.category not in ("MOVIE", "TV") or meta.is_disc not in {"HDDVD", "ISO"}:
            return await super().get_bdinfo(meta)
        path = Path(meta.base_dir) / "tmp" / meta.uuid / "BD_SUMMARY_00.txt"
        try:
            async with aiofiles.open(path, encoding="utf-8-sig") as report:
                summary = (await report.read()).strip()
        except OSError, UnicodeError:
            return {"bdinfo": ""}
        if not lst_rules.quick_summary(summary):
            return {"bdinfo": ""}
        return {"bdinfo": summary}

    async def get_description(self, meta: Meta) -> dict[str, str]:
        data = await super().get_description(meta)
        if meta.category in ("MOVIE", "TV") and not meta.is_disc:
            notes = lst_rules.assess(meta).generated_notes
            if notes:
                data["description"] = "\n".join([*notes, "", data["description"]])
        return data

    def validate_upload_payload(self, meta: Meta, data: dict[str, str], torrent_bytes: bytes) -> str | None:
        if meta.category not in ("MOVIE", "TV"):
            return None
        if meta.resolution == "1440p" and (not self._resolution_1440p() or data.get("resolution_id") != self._resolution_1440p()):
            return "A verified LST 1440p resolution ID is required."
        if VIDEO_FIELDS.intersection(meta.payload_edits.get("LST", {})):
            return "The saved LST form changes affect the release checked for upload. Clear those edits and recheck the release."
        return lst_rules.payload_error(meta, data, torrent_bytes)

    async def get_category_id(self, meta: Meta, category: str | None = None, reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        category_id = {
            "MOVIE": "1",
            "TV": "2",
            "MUSIC": "3",
            "BOOK": "9",
            "XXX": "8",
        }
        if mapping_only:
            return category_id
        if reverse:
            return {v: k for k, v in category_id.items()}

        resolved_category = category if category is not None and category != "" else meta.category
        return {"category_id": category_id.get(resolved_category, "0")}

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        type_id = {
            "DISC": "1",
            "REMUX": "2",
            "ENCODE": "3",
            "DVDRIP": "3",
            "WEBDL": "4",
            "WEBRIP": "5",
            "HDTV": "6",
            "UHDTV": "6",
            "SDTV": "16",
            "FLAC": "7",
            "ALAC": "8",
            "AC3": "9",
            "AAC": "10",
            "MP3": "11",
            "MAC": "12",
            "WINDOWS": "13",
            "LINUX": "14",
            "OTHER": "15",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}

        resolved_type = type if type is not None and type != "" else meta.type

        if meta.category == "MUSIC" and not resolved_type:
            resolved_type = meta.format.upper()

        if isinstance(resolved_type, str):
            resolved_type = resolved_type.upper().strip().lstrip(".")

        val = type_id.get(resolved_type or "", "0")
        if meta.category == "BOOK" and resolved_type not in type_id:
            val = "15"

        return {"type_id": val}

    async def get_additional_data(self, meta: Meta) -> dict[str, Any]:
        data: dict[str, Any] = {
            "mod_queue_opt_in": await self.get_flag(meta, "modq"),
            "draft_queue_opt_in": await self.get_flag(meta, "draft"),
        }

        # Only add edition_id if we have a valid edition
        edition_id = await self.get_edition(meta)
        if edition_id is not None:
            data["edition_id"] = edition_id

        if meta.category in ("MOVIE", "TV"):
            if lst_rules.exception_note(meta, lst_rules.containers(meta)):
                data["mod_queue_opt_in"] = "1"
            if meta.service:
                data["provider"] = meta.service
            hdr_dv = lst_hdr_dv(meta)
            if hdr_dv:
                data["hdr_dv"] = hdr_dv
            name = (await self.get_name(meta))["name"]
            data["dual_audio"] = "1" if "Dual-Audio" in name.split() else "0"

        if meta.category == "BOOK":
            openlibrary_id = meta.openlibrary or meta.openlibrary_id or meta.openlibrary_book_id or ""
            isbn = meta.isbn or ""

            data["book_exists_on_openlibrary"] = "1"
            data["openlibrary_book_id"] = openlibrary_id
            data["openlibrary_isbn"] = isbn
            data["extra_openlibrary_ids"] = meta.extra_openlibrary_ids or ""

        if meta.category == "MUSIC" and meta.music_discogs_enabled:
            release = meta.music_release if isinstance(meta.music_release, dict) else {}
            external_ids: dict[str, Any] = release.get("external_ids", {}) if isinstance(release.get("external_ids"), dict) else {}
            release_reference = external_ids.get("discogs_release") or meta.music_discogs_release_id or meta.music_discogs_id
            master_reference = external_ids.get("discogs_master") or meta.music_discogs_master_id
            release_id = DiscogsEnricher.parse_reference(str(release_reference or ""), "release")
            master_id = DiscogsEnricher.parse_reference(str(master_reference or ""), "master")

            data.update(
                {
                    "discogs": release_id[1] if release_id and release_id[0] == "release" else "",
                    "discogs_master_id": master_id[1] if master_id and master_id[0] == "master" else "",
                    "extra_discogs_master_ids": "",
                    "extra_discogs_ids": "",
                }
            )
            if release_id or master_id:
                data["release_exists_on_discogs"] = "1"

        return data

    async def get_payload_specs(self, meta: Meta) -> dict[str, payload_preview.Spec]:
        specs = await super().get_payload_specs(meta)
        specs["provider"] = payload_preview.text("Provider")
        specs["hdr_dv"] = payload_preview.choice("HDR/DV", LST_HDR_DV)
        specs["dual_audio"] = payload_preview.flag("Dual-Audio")
        if meta.category in ("MOVIE", "TV"):
            for key in VIDEO_FIELDS.intersection(specs):
                specs[key] = payload_preview.readonly(specs[key].label)
            if lst_rules.exception_note(meta, lst_rules.containers(meta)):
                specs["mod_queue_opt_in"] = payload_preview.readonly("Moderation queue (required)")
        return specs

    async def get_edition(self, meta: Meta) -> int | None:
        edition_mapping = {
            "Alternative Cut": 12,
            "Collector's Edition": 1,
            "Director's Cut": 2,
            "Extended Cut": 3,
            "Extended Uncut": 4,
            "Extended Unrated": 5,
            "Limited Edition": 6,
            "Special Edition": 7,
            "Theatrical Cut": 8,
            "Uncut": 9,
            "Unrated": 10,
            "X Cut": 11,
            "Other": 0,  # Default value for "Other"
        }
        edition = meta.edition
        if edition in edition_mapping:
            return edition_mapping[edition]
        return None

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.category == "MUSIC":
            return {"name": self._append_trump(self._music_name(meta), meta, self.tracker)}

        if meta.category == "BOOK":
            return {"name": self._append_trump(self._book_name(meta), meta, self.tracker)}

        lst_name = self._append_trump(await build_video_name(meta, BLU_NAME_RULES, self.tracker) or meta.name, meta, self.tracker)
        return {"name": add_incomplete_pack_marker(lst_name, meta, self.tracker)}

    def trump_report_request(self, plan: TrumpPlan, trumping_id: Any, message: str) -> tuple[str, dict[str, Any]]:
        reported_id = str(plan.reported_id).strip()
        if not reported_id.isdigit():
            raise ValueError(f"invalid reported torrent ID {plan.reported_id!r}")
        return f"{self.trump_reports_url}/{int(reported_id)}/trump", {"message": f"{message}: {self.torrent_url}{trumping_id}"}

    @staticmethod
    def _with_tag(parts: list[str], tag: str | None) -> str:
        """Join a LST title and append the release-group tag once."""
        name = " ".join(part.strip() for part in parts if str(part or "").strip())
        name = " ".join(name.split())
        normalized_tag = str(tag or "").strip().lstrip("-").strip()
        return f"{name}-{normalized_tag}" if normalized_tag else name

    @staticmethod
    def _append_trump(name: str, meta: Meta, tracker: str) -> str:
        return f"{name} - TRUMP" if is_exact_trump(meta, tracker) else name

    @staticmethod
    def _release_field(release: dict[str, Any], name: str, default: Any = "") -> Any:
        """Read a JSON-serialized MusicRelease field without its provenance."""
        fields = release.get("fields", {})
        if _is_str_dict(fields):
            value = fields.get(name, {})
            if _is_str_dict(value):
                return value.get("value", default)
        return default

    @staticmethod
    def _codec(value: Any) -> str:
        codec = str(value or "").upper().strip()
        aliases = {
            "OGG VORBIS": "VORBIS",
            "OGG": "VORBIS",
            "MPEG AUDIO": "MP3",
            "MPEG-4 AAC": "AAC",
            "M4A": "AAC",
            "M4B": "M4B",
            "MOBI": "KINDLE",
            "AZW": "KINDLE",
            "AZW3": "KINDLE",
            "CBR": "CBA",
            "CBZ": "CBA",
        }
        return aliases.get(codec, codec)

    @staticmethod
    def _source(value: Any) -> str:
        source = str(value or "").strip().casefold()
        aliases = {
            "cd": "CD",
            "hdcd": "HDCD",
            "dts-cd": "DTS-CD",
            "dts cd": "DTS-CD",
            "8-track": "8-Track",
            "8 track": "8-Track",
            "vinyl": "Vinyl",
            "web": "WEB",
            "cassette": "Cassette",
        }
        return aliases.get(source, str(value or "").strip())

    @classmethod
    def _music_name(cls, meta: Meta) -> str:
        """Format music using LST's Discogs-based naming convention."""
        release = meta.music_release if _is_str_dict(meta.music_release) else {}
        artist = cls._release_field(release, "artist", meta.artist)
        title = cls._release_field(release, "album", meta.title)
        year = cls._release_field(release, "release_year", cls._release_field(release, "year", meta.year))
        source = cls._source(cls._release_field(release, "media", meta.source))
        tracks_raw = release.get("tracks", [])
        tracks: list[dict[str, Any]] = [t for t in tracks_raw if _is_str_dict(t)] if _is_obj_list(tracks_raw) else []
        first_track: dict[str, Any] = tracks[0] if tracks else {}
        codec = cls._codec(first_track.get("codec") or first_track.get("format") or meta.format or meta.type)
        parts = [str(artist), "-", str(title), str(year), source, codec]

        # LST omits technical PCM fields for lossy codecs.
        if codec in {"FLAC", "ALAC"}:
            depth = first_track.get("bit_depth") or cls._release_field(release, "nfo_bit_depth")
            rate = first_track.get("sample_rate") or cls._release_field(release, "nfo_sample_rate")
            if depth:
                parts.append(f"{depth}-bit")
            if rate:
                match = re.search(r"\d+(?:[.,]\d+)?", str(rate))
                if match:
                    value = float(match.group().replace(",", "."))
                    parts.append(f"{value / 1000:g} kHz" if value >= 1000 else f"{value:g} kHz")
        return cls._with_tag(parts, meta.tag)

    @classmethod
    def _book_name(cls, meta: Meta) -> str:
        """Format LST audiobooks and eBooks according to their category rules."""
        author, title, year = str(meta.author or meta.publisher or ""), str(meta.title or ""), str(meta.year or "")
        if meta.audiobook:
            codec = cls._codec(meta.type)
            source = cls._source(meta.source)
            parts = [author, "-", title, year, source, codec]
            if codec in {"FLAC", "ALAC"}:
                media = meta.mediainfo.get("media") if _is_str_dict(meta.mediainfo) else None
                mi_tracks_raw = media.get("track") if _is_str_dict(media) else None
                mi_tracks: list[dict[str, Any]] = [t for t in mi_tracks_raw if _is_str_dict(t)] if _is_obj_list(mi_tracks_raw) else []
                empty_audio: dict[str, Any] = {}
                audio = next((t for t in mi_tracks if t.get("@type") == "Audio"), empty_audio)
                depth = audio.get("BitDepth") or audio.get("BitDepth_String")
                rate = audio.get("SamplingRate") or audio.get("SamplingRate_String")
                if depth:
                    match = re.search(r"\d+", str(depth))
                    if match:
                        parts.append(f"{match.group()}-bit")
                if rate:
                    match = re.search(r"\d+(?:[.,]\d+)?", str(rate))
                    if match:
                        value = float(match.group().replace(",", "."))
                        parts.append(f"{value / 1000:g} kHz" if value >= 1000 else f"{value:g} kHz")
            return cls._with_tag(parts, meta.tag)

        edition = str(meta.manual_edition or meta.edition or "")
        format_name = cls._codec(meta.type)
        scan_type = "OCR" if meta.ocr else "SCAN" if cls._source(meta.source).upper() == "SCAN" else ""
        isbn = re.sub(r"[^0-9Xx]", "", str(meta.isbn or ""))
        return cls._with_tag([author, "-", title, edition, year, format_name, scan_type, isbn], meta.tag)
