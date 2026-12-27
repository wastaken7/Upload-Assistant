# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
import unicodedata
from typing import Any

from src.console import logger
from src.get_desc import DescriptionBuilder
from src.get_name import NameComponents, build_name_components
from src.languages import languages_manager
from src.meta import Meta
from src.trackers.common import Common
from src.trackers.naming import with_imdb_title
from src.trackers.UNIT3D import UNIT3D

_AUDIO_LABEL = re.compile(r"^(?:Dual-Audio|MULTI|Dubbed)\s+")
_AUDIO_EXTRAS = re.compile(r"\s+(?:EX|Atmos|Auro3D)\b")
_AUDIO_CODECS = {"DTS:X": "DTS-HD MA", "DTS-HD HRA": "DTS-HD HR"}
_MUSIC_QUALITY = re.compile(r" (\d+)-bit ([\d.]+) kHz(?=-|$)")
# Other languages use their first three letters.
_LANGUAGE_TAGS = {"Japanese": "Jpn", "Chinese": "Chn", "Mandarin": "Chn"}


class AsianCinema(UNIT3D):
    """
    AsianCinema is a Private Tracker for ASIAN MOVIES / TV / MUSIC
    """

    tracker = "ASIANCINEMA"
    display_name = "AsianCinema"
    allows_bloated_audio = True
    source_flag = "AsianCinema"
    base_url = "https://eiga.moi"
    banned_groups: tuple[str, ...] = ()
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    supported_categories = ("TV", "MOVIE", "MUSIC")
    tracker_urls = ("https://eiga.moi",)

    def __init__(self, config: dict[str, Any]):
        super().__init__(config, tracker_name="ASIANCINEMA")
        self.config = config
        self.common = Common(config)

    @staticmethod
    def _bdmv_discs(meta: Meta) -> list[dict[str, Any]]:
        """The Blu-ray discs of a multi-disc BDMV release that have a BDInfo summary."""
        if meta.is_disc != "BDMV":
            return []
        discs = [disc for disc in meta.discs if disc.get("type") == "BDMV" and str(disc.get("summary", "")).strip()]
        return discs if len(discs) > 1 else []

    async def get_bdinfo(self, meta: Meta) -> dict[str, str]:
        # AsianCinema wants the BDInfo of every disc in the BDInfo field, not in the description.
        discs = self._bdmv_discs(meta)
        if not meta.bdinfo or not discs:
            return await super().get_bdinfo(meta)
        return {"bdinfo": "\n\n".join(str(disc["summary"]).strip() for disc in discs)}

    async def get_description(self, meta: Meta) -> Any:
        return {
            "description": await DescriptionBuilder(self.tracker, self.config).general_description_generator(
                meta,
                # Later discs' BDInfo goes in the BDInfo field, so the description keeps only their names.
                disc_bdinfo=not self._bdmv_discs(meta),
                mediainfo=False,
                nfo=False,
            )
        }

    async def get_category_id(self, meta: Meta, category: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        category_id = {"MOVIE": "1", "TV": "2", "MUSIC": "3"}
        if mapping_only:
            return category_id
        if reverse:
            return {v: k for k, v in category_id.items()}
        return {"category_id": category_id.get(category or meta.category, "0")}

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        type_id = {
            "DISC": "1",
            "REMUX": "7",
            "WEBDL": "9",
            "SDTV": "13",
            "FLAC": "15",
            "HDTV": "17",
            "UHDTV": "19",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}

        resolved_type = type or meta.type or ""
        if not type and meta.category == "MUSIC":
            resolved_type = meta.format or resolved_type
        elif not type and resolved_type == "HDTV" and meta.source in ("SDTV", "UHDTV"):
            resolved_type = meta.source
        return {"type_id": type_id.get(resolved_type, "0")}

    async def get_additional_checks(self, meta: Meta) -> bool:
        asia = [
            "AE",
            "AF",
            "AM",
            "AZ",
            "BD",
            "BH",
            "BN",
            "BT",
            "CN",
            "CY",
            "GE",
            "HK",
            "ID",
            "IL",
            "IN",
            "IQ",
            "IR",
            "JO",
            "JP",
            "KG",
            "KH",
            "KP",
            "KR",
            "KW",
            "KZ",
            "LA",
            "LB",
            "LK",
            "MM",
            "MN",
            "MO",
            "MV",
            "MY",
            "NP",
            "OM",
            "PH",
            "PK",
            "PS",
            "QA",
            "SA",
            "SG",
            "SY",
            "TH",
            "TJ",
            "TL",
            "TM",
            "TR",
            "TW",
            "UZ",
            "VN",
            "YE",
        ]

        origin_country = meta.origin_country
        if origin_country and any(country not in asia for country in origin_country):
            logger.info(f"{self.tracker}: Origin country is not Asian, skipping upload...")
            return False

        return True

    async def get_resolution_id(self, meta: Meta, resolution: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        resolution_id = {
            "2160p": "1",
            "1080p": "2",
            "1080i": "2",
            "720p": "3",
            "576p": "4",
            "576i": "4",
            "480p": "5",
            "480i": "5",
        }
        if mapping_only:
            return resolution_id
        if reverse:
            return {v: k for k, v in resolution_id.items()}
        if resolution:
            return {"resolution_id": resolution_id.get(resolution, "6")}
        meta_resolution = meta.resolution
        resolved_id = resolution_id.get(meta_resolution, "6")
        return {"resolution_id": resolved_id}

    async def get_keywords(self, meta: Meta, max_terms: int | None = 10) -> dict[str, str]:
        return await super().get_keywords(meta, max_terms)

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}
        if meta.category == "MUSIC":
            return {"name": _MUSIC_QUALITY.sub(self._music_quality, meta.name)}

        parts = build_name_components(meta)
        if parts.type not in ("DISC", "REMUX", "WEBDL", "HDTV"):
            return await super().get_name(meta)

        if meta.category == "TV":
            release = f"{parts.season}{parts.episode} {parts.part}".strip() or parts.episode_title or parts.year
        else:
            parts = with_imdb_title(meta, parts)
            release = parts.year
        fields = [self._title(meta, parts.title), release, parts.edition, parts.repack, parts.resolution, *self._details(meta, parts)]
        return {"name": " ".join(" ".join(fields).split()) + parts.tag + await self._language_tag(meta)}

    @staticmethod
    def _title(meta: Meta, title: str) -> str:
        """English title / original title."""
        original_title = str(meta.original_title or "").strip()
        if meta.no_aka or not original_title or original_title.casefold() == title.casefold():
            return title
        if any(unicodedata.bidirectional(char) in ("R", "AL") for char in original_title):
            # Keeps the rest of the name left to right.
            original_title += "\u200e"
        return f"{title} / {original_title}"

    def _details(self, meta: Meta, parts: NameComponents) -> list[str]:
        """Everything between the resolution and the group tag."""
        audio = self._audio(parts.audio)
        if parts.type == "DISC":
            region = str(meta.region or "")
            if meta.is_disc == "DVD":
                return [region, "DVD", parts.source, audio]
            return [region, parts.uhd, parts.three_d, parts.source, meta.video_codec, audio]

        hdr = " ".join("DoVi" if label == "DV" else label for label in parts.hdr.split())
        if parts.type == "REMUX":
            return ["Remux", meta.video_codec, hdr, audio]

        # Streams put the audio before the video codec, with no space before the channels.
        audio = re.sub(r" (?=[\d.]+$)", "", audio)
        video_codec = "H.264" if meta.video_codec == "AVC" else meta.video_codec
        if parts.type == "WEBDL":
            return [parts.service, "WEB-DL", audio, hdr, video_codec]
        return [parts.source, audio, video_codec]

    @staticmethod
    def _audio(audio: str) -> str:
        """Audio codec and channels only."""
        audio = _AUDIO_EXTRAS.sub("", _AUDIO_LABEL.sub("", audio))
        for codec, label in _AUDIO_CODECS.items():
            audio = audio.replace(codec, label)
        return f"MPEG {audio}" if re.fullmatch(r"[\d.]+", audio) else audio

    @staticmethod
    def _music_quality(match: re.Match[str]) -> str:
        """Bit depth and sample rate, named only when they differ from CD quality."""
        bits, rate = match.groups()
        return "" if (bits, rate) == ("16", "44.1") else f" {bits}bit/{rate}kHz"

    async def _language_tag(self, meta: Meta) -> str:
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        subtitles = [meta.subtitle_languages] if isinstance(meta.subtitle_languages, str) else meta.subtitle_languages or []
        english_subtitles = await languages_manager.has_english_language(subtitles)
        # The first track is the main audio.
        english_audio = await languages_manager.has_english_language((meta.audio_languages or [])[:1])

        tags: list[str] = []
        if meta.audio.startswith("Dubbed "):
            tags.append("Eng dub only")
        if meta.hardcoded_subs:
            if subtitles:
                tags.append(f"{self._language(subtitles[0])} Hardsubs{'' if english_audio or english_subtitles else ' only'}")
        elif not english_audio and not english_subtitles:
            if not subtitles:
                tags.append("No subs")
            elif len(subtitles) == 1:
                tags.append(f"{self._language(subtitles[0])} subs only")
            else:
                tags.append("No Eng subs")
        return f" [{', '.join(tags)}]" if tags else ""

    @staticmethod
    def _language(language: str) -> str:
        language = language.strip().title()
        return _LANGUAGE_TAGS.get(language, language[:3])
