# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from pathlib import Path
from typing import Any

import langcodes

from src import language_names
from src.console import logger
from src.get_desc import DescriptionBuilder
from src.get_name import build_name_components
from src.getseasonep import SeasonEpisodeManager
from src.languages import languages_manager
from src.meta import Meta
from src.trackers.naming import TmdbTvNaming, get_language_label
from src.trackers.UNIT3D import UNIT3D

Config = dict[str, Any]

AUDIO_CODECS = {"DD": "AC3", "DD+": "EAC3", "LPCM": "PCM"}
VIDEO_CODECS = {"AVC": "H.264", "HEVC": "H.265"}
SOURCES = {"WEBDL": "WEB-DL", "WEBRIP": "WEBRip", "HDTV": "HDTV", "DVDRIP": "DVDRip"}


class AnimeCove(TmdbTvNaming, UNIT3D):
    """
    AnimeCove is a Private Torrent Tracker for ANIME MOVIES / TV, and a sister site of MidnightScene
    """

    tracker = "ANIMECOVE"
    display_name = "AnimeCove"
    base_url = "https://animecove.moe"
    # The naming rules endpoint lists the banned groups.
    banned_url = f"{base_url}/api/rules/naming"
    banned_groups_response_key = "banned_groups"
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    requests_url = f"{base_url}/api/requests/filter"
    supported_categories = ("TV", "MOVIE")
    tracker_urls = ("animecove.moe",)

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="ANIMECOVE")

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        return {"mod_queue_opt_in": await self.get_flag(meta, "modq")}

    async def get_type_id(
        self,
        meta: Meta,
        type: str = "",
        reverse: bool = False,
        mapping_only: bool = False,
    ) -> dict[str, str]:
        type_id = {
            "DISC": "1",
            "REMUX": "2",
            "DVDRIP": "3",
            "ENCODE": "3",
            "WEBDL": "4",
            "WEBRIP": "5",
            "HDTV": "6",
            "OTHER": "99",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}
        return {"type_id": type_id.get((type or meta.type or "").upper(), "99")}

    async def get_additional_checks(self, meta: Meta) -> bool:
        """Report every broken upload rule at once, so they can be reviewed together."""
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)

        problems: list[str] = []
        if not meta.anime:
            problems.append("Only anime is allowed. If this is anime, set its MyAnimeList ID with --mal.")
        if unrelated := self._unrelated_audio(meta):
            problems.append(f"Only original-language and English audio is allowed, found: {', '.join(unrelated)}.")
        if len(self._seasons(meta)) > 1:
            problems.append("Packs with multiple seasons are not allowed.")
        if await self._is_incomplete_pack(meta):
            problems.append("Incomplete season packs are not allowed.")
        if not 3 <= int(meta.screens or 0) <= 10:
            problems.append(f"Between 3 and 10 screenshots are required (configured: {meta.screens}).")
        container = (meta.container or "").lower()
        if not meta.is_disc and container and container not in ("mkv", "avi", "mp4"):
            problems.append(f"Only MKV, AVI and MP4 files are accepted (found: {container}).")
        for problem in problems:
            logger.info(f"{self.tracker}: [bold red]{problem}[/bold red]")

        if not meta.is_disc and container == "mp4":
            logger.info(f"{self.tracker}: [yellow]MP4 releases are accepted, but can be trumped by an MKV.[/yellow]")
        if meta.hardcoded_subs:
            logger.info(f"{self.tracker}: [yellow]Hardcoded subtitles are accepted, but can be trumped by selectable subtitles.[/yellow]")

        # The shared check only matches whole entries, and "English / Japanese" is a single one.
        has_english = any(self._is_language(language, "English") for language in self._hardcoded_languages(meta)) or await self.common.check_language_requirements(
            meta, self.tracker, languages_to_check=["english"], check_audio=True, check_subtitle=True
        )
        return has_english and not problems

    async def upload(self, meta: Meta) -> bool:
        # The upload rules run before the screenshots are hosted, and some of those uploads can fail.
        # Fewer configured screenshots only get here when the user chose to proceed anyway.
        required = min(3, int(meta.screens or 0))
        hosted = len(meta.image_list or [])
        if hosted < required:
            meta.tracker_status.setdefault(self.tracker, {})["status_message"] = f"data error - At least {required} screenshots are required; found {hosted}."
            return False
        return await super().upload(meta)

    def _is_language(self, language: str, other: str) -> bool:
        """Compare languages given as names or codes, such as "Japanese" and "ja"."""
        aliases = self.common._build_language_alias_lookup()
        return bool(self.common._expand_language_candidates(language, aliases) & self.common._expand_language_candidates(other, aliases))

    def _unrelated_audio(self, meta: Meta) -> list[str]:
        original = meta.original_language
        if not original:
            return []
        return [
            language
            for language in meta.audio_languages or []
            if language.casefold() != "zxx" and not self._is_language(language, original) and not self._is_language(language, "English")
        ]

    async def _is_incomplete_pack(self, meta: Meta) -> bool:
        if not meta.tv_pack or meta.season_pack_incomplete:
            return bool(meta.tv_pack)
        if not meta.unattended or meta.unattended_confirm:
            return False  # The user was asked, and did not call the pack incomplete.
        # Unattended runs never set the marker, so look for missing episodes; specials need not be complete.
        detail = await SeasonEpisodeManager(self.config).check_season_pack_detail(meta)
        return any(season for season, _ in detail["missing_episodes"])

    @staticmethod
    def _seasons(meta: Meta) -> set[int]:
        """Seasons named by the release; specials (S00) may accompany a season."""
        if meta.category != "TV":
            return set()
        found: list[str] = []
        for file in meta.filelist or []:
            found += re.findall(r"\bS(\d{1,2})E\d", Path(str(file)).name, re.IGNORECASE)
        # "S01 - 05" is a common way to number an episode, so a range needs a second S or "Seasons".
        for pattern in (r"\bS(\d{1,2})\s*[-+~]\s*S(\d{1,2})\b", r"\bSeasons[ ._]*(\d{1,2})[ ._]*[-+&~][ ._]*(\d{1,2})\b"):
            for pair in re.findall(pattern, Path(str(meta.path or "")).name, re.IGNORECASE):
                found += pair
        return {int(season) for season in found} - {0}

    async def get_name(self, meta: Meta) -> dict[str, str]:
        """Title AKA Original SXXEYY|(Year) Hybrid Resolution Source Audio Codec Channels Extension Video HC-GROUP, for every release type."""
        if meta.manual_name is not None:
            return await super().get_name(meta)

        parts = build_name_components(meta)
        title = await self._tmdb_en_title(meta) if meta.category == "TV" else parts.title
        # The TMDB title can already be the original one.
        aka = "" if parts.alt_title.removeprefix("AKA ").strip().casefold() == title.casefold() else parts.alt_title
        episode = ""
        if meta.category == "TV":
            episode = f"{parts.season}{self._episode_range(parts.episode)}"
        year = f"({parts.year})" if parts.year and not episode else ""

        edition = parts.edition
        if censorship := re.search(r"\b(?:un)?censored\b", f"{edition} {meta.uuid}", re.IGNORECASE):
            edition = " ".join([re.sub(r"\b(?:un)?censored\b", "", edition, flags=re.IGNORECASE), censorship.group().upper()])

        fields = [
            title,
            aka,
            year,
            episode,
            parts.part if episode else "",
            parts.three_d,
            edition,
            parts.repack,
            parts.hybrid,
            parts.resolution,
            self._source(parts.type, parts.source),
            await self._audio(meta, parts.audio),
            self._video(meta, parts.hdr),
            self._hardcoded_tag(meta),
        ]
        return {"name": " ".join(" ".join(fields).split()) + parts.tag}

    @staticmethod
    def _episode_range(episode: str) -> str:
        """E01E02E03 becomes E01-E03; gaps stay listed, as a range must be complete."""
        numbers = [int(number) for number in re.findall(r"E(\d+)", episode)]
        if len(numbers) > 1 and numbers == list(range(numbers[0], numbers[-1] + 1)):
            return f"E{numbers[0]:02d}-E{numbers[-1]:02d}"
        return episode

    @staticmethod
    def _source(release_type: str, source: str) -> str:
        if release_type in SOURCES:
            return SOURCES[release_type]
        if source in ("NTSC", "PAL", "DVD", "NTSC DVD", "PAL DVD"):
            return "DVDRip" if release_type == "ENCODE" else "DVD"
        return "BDRemux" if release_type == "REMUX" and source == "BluRay" else source

    async def _audio(self, meta: Meta, audio: str) -> str:
        # Detects the languages when needed, and only returns a label without English audio.
        label = await get_language_label(meta, self.tracker)
        languages = meta.audio_languages or []
        if languages and not label:
            if any(not self._is_language(language, "English") for language in languages):
                label = "Dual-Audio"
            else:
                label = "ENGLISH" if self._is_language(meta.original_language or "", "English") else "Dubbed"

        audio = re.sub(r"^(?:Dual-Audio|MULTI|Dubbed)\s+", "", audio)
        # Audio extensions follow the channels; DTS:X is an extension of DTS-HD MA.
        audio = re.sub(r"^DTS:X\b(.*)", r"DTS-HD MA\1 DTS:X", audio)
        audio = re.sub(r"\bEX (\S+)", r"\1 EX", audio)
        codec, _, rest = audio.partition(" ")
        return f"{label} {AUDIO_CODECS.get(codec, codec)} {rest}"

    @staticmethod
    def _video(meta: Meta, hdr: str) -> str:
        codec = meta.video_codec or ""
        encode = (meta.video_encode or "").strip()
        # x264 and x265 are preferred over H.264 and H.265 when the encoder is known.
        if encoder := re.search(r"\bx26[45]\b", encode):
            codec = encoder.group()
        elif codec == "MPEG-4 Visual":
            codec = encode or codec
        # HDR already implies the bit depth.
        bit_depth = f"{meta.bit_depth}bit" if not hdr and str(meta.bit_depth) in ("10", "12") else ""
        return f"{re.sub(r'\bDV\b', 'Dolby Vision', hdr)} {bit_depth} {VIDEO_CODECS.get(codec, codec)}"

    @staticmethod
    def _hardcoded_languages(meta: Meta) -> list[str]:
        languages: list[str] | str = meta.hardcoded_subs_language or (meta.subtitle_languages if meta.write_hc_languages else "") or ""
        text = languages if isinstance(languages, str) else ",".join(languages)
        return [language.strip() for language in re.split(r"[,/&]", text) if language.strip()]

    def _hardcoded_tag(self, meta: Meta) -> str:
        if not meta.hardcoded_subs:
            return ""
        codes: list[str] = []
        for language in self._hardcoded_languages(meta):
            try:
                tag = langcodes.Language.get(language) if len(language) <= 3 else language_names.find(language)
                codes.append(tag.to_alpha3().upper())
            except LookupError, ValueError:
                logger.debug(f"{self.tracker}: unknown hardcoded subtitle language {language!r}")
        return "-".join(["HC", *codes])

    async def get_description(self, meta: Meta) -> dict[str, str]:
        if not meta.language_checked:
            await languages_manager.process_desc_language(meta, tracker=self.tracker)
        description = await DescriptionBuilder(self.tracker, self.config).general_description_generator(meta, languages=False, mediainfo=False, nfo=False)
        return {"description": "\n\n".join(part for part in (self._language_section(meta), description) if part)}

    def _language_section(self, meta: Meta) -> str:
        """The audio configuration and subtitle types that every description must state."""
        original = meta.original_language or ""
        audio: list[str] = []
        for language in meta.audio_languages or []:
            if original and self._is_language(language, original):
                audio.append(f"{language} (original)")
            else:
                audio.append(f"{language} (dub)" if original and self._is_language(language, "English") else language)

        lines = [f"[b]Audio:[/b] {', '.join(audio)}"] if audio else []
        if subtitles := self._subtitles(meta):
            lines.append(f"[b]Subtitles:[/b] {', '.join(subtitles)}")
        if meta.hardcoded_subs:
            lines.append(f"[b]Hardcoded subtitles:[/b] {', '.join(self._hardcoded_languages(meta)) or 'Yes'}")
        return "\n".join(lines)

    @staticmethod
    def _subtitles(meta: Meta) -> list[str]:
        """Selectable subtitles with their type, from MediaInfo; BDInfo only knows the languages."""
        if meta.is_disc == "BDMV":
            languages = meta.subtitle_languages or []
            return [languages] if isinstance(languages, str) else list(languages)

        subtitles: list[str] = []
        for track in (meta.mediainfo or {}).get("media", {}).get("track", []):
            if track.get("@type") != "Text":
                continue
            title = str(track.get("Title") or "")
            # "Full Subtitles + Signs & Songs" is a full track.
            if re.search(r"\b(?:full|dialogue?)\b", title, re.IGNORECASE):
                kind = "Full"
            elif re.search(r"\b(?:signs?|songs?)\b", title, re.IGNORECASE):
                kind = "Signs & Songs"
            elif str(track.get("Forced") or "").lower() == "yes" or re.search(r"\bforced\b", title, re.IGNORECASE):
                kind = "Forced"
            else:
                kind = "Full"
            code = str(track.get("Language") or "")
            language = language_names.display_name(langcodes.Language.get(code)) if langcodes.tag_is_valid(code) else code or "Unknown"
            subtitles.append(f"{language} ({kind})")
        return list(dict.fromkeys(subtitles))
