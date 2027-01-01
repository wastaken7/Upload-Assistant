import asyncio
import re
import unicodedata
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from src.book_prep import extract_first_author as _primary_name
from src.console import logger
from src.get_desc import DescriptionBuilder
from src.get_name import NameComponents, build_name_components
from src.meta import Meta
from src.music.models import MetadataSource
from src.torrent_folder import select_folder_variant
from src.trackers.common import Common
from src.trackers.naming import BLU_EDITION_TERMS, VideoNameRules, build_video_name
from src.trackers.UNIT3D import UNIT3D, ParamsList
from src.trackers.UNIT3D.luminarr import uses_permitted_encoder
from src.trackers.UNIT3D.ulcx import x26x_single_pass_rate_control

Config = dict[str, Any]

ZENITH_NAME_RULES = VideoNameRules(
    english_dub_only=True,
    edition_terms=BLU_EDITION_TERMS,
    label_by_language_count=True,
)
# Zenith doesn't put a language label on discs.
ZENITH_DISC_NAME_RULES = replace(ZENITH_NAME_RULES, label_by_language_count=False)

AUDIOBOOK_SOURCES = {"cd": "CD", "vinyl": "VINYL", "cassette": "Cassette"}
AUDIOBOOK_SOURCE_TAG = re.compile(r"[\[({](cd|vinyl|cassette)[\])}]", re.IGNORECASE)
RETAIL_WORD = re.compile(r"\bretail\b", re.IGNORECASE)
# "Retail" on its own in brackets or after the ISBN is always a tag.
RETAIL_TAG = re.compile(r"[\[({]retail[\])}]|\b(?:97[89]-?)?(?:\d-?){9}[\dX][ .-]+retail\b", re.IGNORECASE)
# Next to the format or at the end (a group may follow) it is usually a tag, but a title can end with it too.
RETAIL_TAG_OR_TITLE = re.compile(
    r"\bretail[ .-]+(?:epub|mobi|azw3|pdf|djvu|ebook)\b|\b(?:epub|mobi|azw3|pdf|djvu)[ .-]+retail\b|\bretail(?:-\w+)?$",
    re.IGNORECASE,
)
MUSIC_FEATURING = re.compile(r"\s+[(\[]?(?:feat(?:uring)?\.?|ft\.)\s.*", re.IGNORECASE)
MUSIC_VARIOUS_ARTISTS = frozenset({"various artists", "various", "va", "v.a."})
MUSIC_LAME_PRESET = re.compile(r"-V\s*([02])\b")
MUSIC_DISC_NUMBER = re.compile(r"\s*[\[(](?:cd|dis[ck])\s*\d+[\])]$", re.IGNORECASE)
MUSIC_EP = re.compile(r"\be\.?p\b", re.IGNORECASE)


def _iso_639_2_code(iso3: str) -> str:
    """Uppercase 3-letter language code (e.g. 'ENG') from a normalized ISO 639-2 code, or ''."""
    code = (iso3 or "").strip().upper()
    return code if len(code) == 3 else ""


def _is_misc(meta: Meta) -> bool:
    """True for comic/manga/magazine/newspaper (Zenith Misc, not ebook/audiobook)."""
    return meta.comic or meta.manga or meta.magazine or meta.newspaper


def _book_format(meta: Meta) -> str:
    """Uppercased format token, e.g. 'EPUB', 'M4B'."""
    return (meta.type or meta.container or "").strip().upper().lstrip(".")


def _release_names(meta: Meta) -> list[str]:
    """Names of the release and its files, without extensions."""
    return [meta.basename_no_ext, *(Path(file).stem for file in meta.filelist)]


def _is_retail(meta: Meta) -> bool:
    """Whether a name is tagged Retail, and the word isn't just part of the title."""
    in_title = len(RETAIL_WORD.findall(f"{meta.title} {meta.book_series}"))
    names = [name.replace("_", " ") for name in _release_names(meta)]
    return any(RETAIL_TAG.search(name) or (RETAIL_TAG_OR_TITLE.search(name) and len(RETAIL_WORD.findall(name)) > in_title) for name in names)


def _audiobook_source(meta: Meta) -> str:
    """Read the source from a tag like [CD] in the names, or use WEB if there is none."""
    tag = AUDIOBOOK_SOURCE_TAG.search(" ".join(_release_names(meta)))
    return AUDIOBOOK_SOURCES[tag.group(1).lower()] if tag else "WEB"


def _audio_tracks(meta: Meta) -> list[dict[str, Any]]:
    media = (meta.mediainfo or {}).get("media") or {}
    return [track for track in media.get("track") or [] if track.get("@type") == "Audio"]


def _m4b_codec(meta: Meta) -> str:
    """Read the codec of an M4B from MediaInfo: USAC, DDP or, for anything else, AAC."""
    fields = ("Format", "Format_Profile", "Format_Commercial_IfAny", "Format_AdditionalFeatures", "CodecID")
    for track in _audio_tracks(meta):
        if any(re.search(r"USAC|xHE-AAC|mp4a-40-42", str(track.get(field) or ""), re.IGNORECASE) for field in fields):
            return "USAC"
        if str(track.get("Format") or "").upper().startswith("E-AC-3"):
            return "DDP"
    return "AAC"


def _audio_codec(track: dict[str, Any]) -> str:
    """Name the audio codec the way ULCX does, so TrueHD and DTS-HD MA (or DTS:X) can be recognised."""
    audio_format = str(track.get("Format") or "").upper()
    commercial = str(track.get("Format_Commercial_IfAny") or "").upper()
    if audio_format.startswith("MLP") or audio_format == "TRUEHD" or "TRUEHD" in commercial:
        return "TRUEHD"
    if audio_format.startswith("DTS"):
        profile = str(track.get("Format_Profile") or "").upper()
        features = str(track.get("Format_AdditionalFeatures") or "").upper()
        if "XLL" in features or "MA" in profile.split(" / ") or "MASTER AUDIO" in commercial:
            return "DTS-HD MA"
    return audio_format


def _channel_count(track: dict[str, Any]) -> int:
    # Atmos and DTS:X tracks can say "Object Based" here instead of a number.
    for key in ("Channels_Original", "Channels"):
        match = re.search(r"\d+", str(track.get(key) or ""))
        if match:
            return int(match.group(0))
    return 0


def _name_components(meta: Meta) -> NameComponents:
    """Adjust the shared name parts to match Zenith's naming guide."""
    components = build_name_components(meta)
    # Shorten three or more episodes in a row: E01E02E03 -> E01-03.
    episodes = re.findall(r"E(\d+)", components.episode)
    numbers = [int(episode) for episode in episodes]
    if len(numbers) >= 3 and numbers == list(range(numbers[0], numbers[0] + len(numbers))):
        components = replace(components, episode=f"E{episodes[0]}-{episodes[-1]}")
    if components.type in ("WEBDL", "WEBRIP"):
        components = replace(components, uhd="")
    # Only specials keep a typed title. Daily episodes store their date here, so leave those alone.
    is_special = components.season == "S00" or components.episode == "E00"
    if not meta.manual_date and not is_special:
        components = replace(components, episode_title="")
    return components


class ZenithDescriptionBuilder(DescriptionBuilder):
    """Adds the language and series to ebook descriptions."""

    def _build_book_desc_section(self, meta: Meta, table: bool = True, underline: bool = False, bullet: str = "") -> str:
        section = super()._build_book_desc_section(meta, table, underline, bullet)
        if meta.audiobook or _is_misc(meta):
            return section
        series = meta.book_series.strip()
        if series and meta.book_series_index:
            series = f"{series}, Book {meta.book_series_index}"
        rows = "".join(f"[tr][td][b]{label}[/b][/td][td]{value}[/td][/tr]\n" for label, value in (("Language", meta.book_language), ("Series", series)) if value)
        return section.replace("[/table]", f"{rows}[/table]", 1)


class Zenith(UNIT3D):
    """
    Zenith is an Private Torrent Tracker for MOVIES / TV / GENERAL
    """

    tracker = "ZENITH"
    display_name = "Zenith"
    allows_bloated_audio = True
    base_url = "https://znth.cx"
    banned_groups: tuple[str, ...] = ()
    id_url = f"{base_url}/api/torrents/"
    upload_url = f"{base_url}/api/torrents/upload"
    requests_url = f"{base_url}/api/requests/filter"
    search_url = f"{base_url}/api/torrents/filter"
    torrent_url = f"{base_url}/torrents/"
    banned_url = f"{base_url}/api/bannedReleaseGroups"
    supported_categories = ("TV", "MOVIE", "BOOK", "GAME", "MUSIC")
    tracker_urls = ("https://znth.cx",)

    _banned_authors_raw = (
        "J.R.R. Tolkien",
        "Anne Perry",
        "Simon Scarrow",
        "Sara Gruen",
        "Joan Elliott",
        "Alan Dart",
        "Chris Mead",
        "Paul Moore & Gavin Jones",
        "Noah K Sturdevant",
        "Benedict Brown",
        "Erika T Wurth",
        "Randolph Lalonde",
        "Andrea Sfiligoi",
        "Ana-Maria Babanica",
    )

    def __init__(self, config: Config) -> None:
        super().__init__(config, tracker_name="ZENITH")
        self.config = config
        self.common = Common(config)

        self.banned_author_sets: list[set[str]] = []
        for author in self._banned_authors_raw:
            parts = re.split(r"\s*(?:\&|\band\b)\s*", author, flags=re.IGNORECASE)
            for part in parts:
                norm = self._normalize_author(part)
                if norm:
                    self.banned_author_sets.append(norm)
                # Handle middle initials (e.g. Erika T Wurth)
                words = part.split()
                if len(words) > 2:
                    for idx, w in enumerate(words[1:-1], start=1):
                        if len(w.strip(".")) == 1:
                            without_initial = " ".join(words[:idx] + words[idx + 1 :])
                            norm_without = self._normalize_author(without_initial)
                            if norm_without:
                                self.banned_author_sets.append(norm_without)

    @staticmethod
    def _normalize_author(name: str) -> set[str]:
        if not name:
            return set()
        nfkd_form = unicodedata.normalize("NFKD", name)
        cleaned = "".join(c for c in nfkd_form if not unicodedata.combining(c))
        cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
        cleaned = cleaned.lower()
        words = cleaned.split()
        conjunctions = {"and", "e", "y", "with", "und", "et"}
        words = [w for w in words if w not in conjunctions]
        merged_words: list[str] = []
        initials_buffer: list[str] = []
        for w in words:
            if len(w) == 1 and w.isalpha():
                initials_buffer.append(w)
            else:
                if initials_buffer:
                    merged_words.append("".join(initials_buffer))
                    initials_buffer = []
                merged_words.append(w)
        if initials_buffer:
            merged_words.append("".join(initials_buffer))
        return set(merged_words)

    @staticmethod
    def _split_authors(author_str: str) -> list[str]:
        if not author_str:
            return []
        major_pattern = r"\s*(?:;|&|/|\+|\band\b|\be\b|\by\b|\bwith\b|\s+-\s+)\s*"
        candidates = re.split(major_pattern, author_str, flags=re.IGNORECASE)

        final_authors: list[str] = []
        for cand in candidates:
            cand = cand.strip()
            if not cand:
                continue
            if "," in cand:
                comma_parts = [p.strip() for p in cand.split(",")]
                if len(comma_parts) == 2:
                    _p1, p2 = comma_parts
                    p2_words = p2.split()
                    is_initials = all(len(w.strip(".")) <= 3 for w in p2_words)
                    if len(p2_words) == 1 or is_initials:
                        final_authors.append(cand)
                    else:
                        final_authors.extend(comma_parts)
                else:
                    final_authors.extend(comma_parts)
            else:
                final_authors.append(cand)
        return final_authors

    def _is_banned_author(self, meta_author: str) -> bool:
        if not meta_author:
            return False
        parts = self._split_authors(meta_author)
        for part in parts:
            part_norm = self._normalize_author(part)
            if not part_norm:
                continue
            for banned in self.banned_author_sets:
                if banned.issubset(part_norm):
                    return True
        return False

    async def _check_video(self, meta: Meta) -> bool:
        """Check the movie and TV rules, log every problem, and return False if any of them blocks the upload."""
        container = (meta.container or "").lower()
        video_codec = (meta.video_codec or "").upper()
        is_encode = meta.type == "ENCODE"
        audio_tracks = _audio_tracks(meta)
        codecs = [_audio_codec(track) for track in audio_tracks]
        failures: list[str] = []

        if not meta.is_disc and container:
            allowed = ["mkv", "mp4", "avi"]
            if meta.type == "HDTV":
                allowed.append("ts")
            if container not in allowed:
                failures.append(f"For this release, {self.tracker} requires one of the following containers: {', '.join(allowed).upper()}")
            elif container in ("mp4", "avi"):
                logger.info(f"{self.tracker}: [yellow]{container.upper()} is only allowed when no equivalent MKV exists.[/yellow]")

        if meta.type == "REMUX" and codecs and codecs[0] == "TRUEHD" and not {"AC-3", "E-AC-3"}.intersection(codecs):
            failures.append("TrueHD audio tracks must include an AC-3 or E-AC-3 compatibility track.")

        if is_encode:
            keywords = [keyword.lower() for keyword in meta.keywords or []]
            genres = [genre.lower() for genre in meta.genres or []]
            is_exempt = meta.anime or "animation" in genres or "animation" in keywords or any("concert" in keyword for keyword in keywords)
            # A wide 2160p encode can be 1080 pixels high or less after cropping.
            is_above_hd = meta.resolution in ("1440p", "2160p", "4320p", "8640p")
            is_hd_or_lower = not is_above_hd and (meta.resolution in ("720p", "1080p", "1080i") or 0 < (meta.video_height or 0) <= 1080)
            lossless = [
                codec for codec, track in zip(codecs, audio_tracks, strict=True) if codec in ("PCM", "LPCM", "TRUEHD", "FLAC", "DTS-HD MA") and _channel_count(track) > 2
            ]
            if is_hd_or_lower and lossless and not is_exempt:
                failures.append(f"Lossless multi-channel audio ({lossless[0]}) is not permitted on live-action 1080p or lower encodes.")
            if container == "mkv" and video_codec in ("AVC", "HEVC") and not uses_permitted_encoder(video_codec, meta.mediainfo):
                failures.append("Must be encoded using x264 or x265.")

        if not meta.valid_mi_settings:
            failures.append(f"No encoding settings in mediainfo, skipping {self.tracker} upload.")

        if meta.type in ("ENCODE", "DVDRIP"):
            rate_control = x26x_single_pass_rate_control(meta.mediainfo)
            if rate_control:
                failures.append(f"x264/x265 encodes must use CRF or multi-pass rate control ({rate_control} detected).")

        if meta.valid_mi is False and container == "mkv" and not meta.scene:
            logger.info(f"{self.tracker}: [yellow]No unique ID in mediainfo.[/yellow]")

        original_language = (meta.original_language or "").lower().split("-")[0]
        if not meta.is_disc and original_language not in ("", "en", "eng", "english", "zxx", "xx"):
            # This is only a warning, so ignore the result. The shared check logs what's missing.
            await self.common.check_language_requirements(meta, self.tracker, languages_to_check=["english"], check_audio=True, check_subtitle=True)

        for failure in failures:
            logger.info(f"{self.tracker}: [bold red]{failure}[/bold red]")
        return not failures

    async def get_additional_checks(self, meta: Meta) -> bool:
        if meta.category in ("MOVIE", "TV") and not await self._check_video(meta):
            return False

        if meta.category == "MUSIC" and meta.path and Path(meta.path).is_file():
            logger.info(f"{self.tracker}: [bold red]Music uploads must be inside a folder; select the release folder, not a single file.[/bold red]")
            return False

        if meta.category == "BOOK" and not _is_misc(meta):
            if not meta.isbn and not meta.asin:
                logger.info(f"{self.tracker}: [bold red]ISBN or ASIN is required for ebooks and audiobooks. Skipping upload...[/bold red]")
                return False
            book_format = _book_format(meta)
            if meta.audiobook:
                if not meta.narrator:
                    logger.info(f"{self.tracker}: [bold red]Narrator is required for audiobooks. Skipping upload...[/bold red]")
                    return False
                if book_format not in ("MP3", "FLAC", "M4B"):
                    logger.info(f"{self.tracker}: [bold red]Audiobooks must be MP3, FLAC, or M4B. Skipping upload...[/bold red]")
                    return False
            elif book_format not in ("EPUB", "PDF", "MOBI", "AZW3", "DJVU"):
                logger.info(f"{self.tracker}: [bold red]Ebooks must be EPUB, PDF, MOBI, AZW3, or DJVU. Skipping upload...[/bold red]")
                return False

            if meta.author and self._is_banned_author(meta.author):
                logger.info(f"{self.tracker}: [bold red]Author '{meta.author}' is banned on {self.tracker}. Skipping upload...[/bold red]")
                return False

        return await self.common.check_adult_media_allowed(meta, self.tracker)

    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        urls = await super().get_search_urls(meta, request_params)
        if meta.category == "BOOK":
            if meta.isbn:
                urls.append((self.search_url, [("bookId", meta.isbn), ("perPage", "100")], False))
            if meta.asin:
                urls.append((self.search_url, [("bookId", meta.asin), ("perPage", "100")], False))
        return urls

    async def get_name(self, meta: Meta) -> dict[str, str]:
        if meta.manual_name is not None:
            return {"name": meta.manual_name.strip()}

        category = meta.category
        audiobook = meta.audiobook

        if category == "MUSIC":
            return {"name": self._music_name(meta)}

        if category == "BOOK":
            if _is_misc(meta):
                return {"name": meta.name}

            author = _primary_name(meta.author or "")
            title = (meta.title or meta.name or "").strip()
            year = str(meta.year) if meta.year is not None else ""
            format_val = _book_format(meta)
            # get_tag returns "" for books, so this is only a user-supplied --tag ("-Group")
            tag = (meta.tag or "").strip()

            if audiobook:
                # AudioBook: Author - Title (Year) LANG [Edition] {Narrator} [Source] [Container] Codec Bitrate
                language = _iso_639_2_code(meta.book_language_iso)
                edition = re.sub(r"\bunabridged\b", "", str(meta.manual_edition or meta.edition or ""), flags=re.IGNORECASE).strip(" ,-")
                narrator = _primary_name(meta.narrator or "")
                source = _audiobook_source(meta)

                audio_map = {
                    "FLAC": ("", "FLAC"),
                    "MP3": ("", "MP3"),
                    "M4B": ("M4B", _m4b_codec(meta)),
                }
                container, codec = audio_map.get(format_val, ("", format_val))

                bitrate_val = f"{meta.audiobook_bitrate}kbps" if meta.audiobook_bitrate else ""

                parts: list[str] = []
                if author:
                    parts.append(author)
                if title:
                    if parts:
                        parts.append("-")
                    parts.append(title)
                if year:
                    parts.append(f"({year})")
                if language:
                    parts.append(language)
                if edition:
                    parts.append(edition)
                if narrator:
                    parts.append(f"{{{narrator}}}")
                if source:
                    parts.append(f"[{source}]")
                if container:
                    parts.append(container)
                if codec:
                    parts.append(codec)
                if bitrate_val:
                    parts.append(bitrate_val)

                base_name = " ".join(parts)
                base_name = " ".join(base_name.split())
                znth_name = f"{base_name}{tag}"

            else:
                # eBook: Author - [Series #N -] Title [Year] LANG [Edition] Format [Retail]
                language = _iso_639_2_code(meta.book_language_iso)
                series = (meta.book_series or "").strip()
                series_index = (meta.book_series_index or "").strip()
                series_part = ""
                if series:
                    series_part = f"{series} #{series_index}" if series_index else series
                edition = str(meta.manual_edition or meta.edition or "").strip()
                if edition:
                    edition_lower = edition.lower()
                    if "1st" in edition_lower or "first" in edition_lower:
                        edition = ""
                    elif not any(t in ("edition", "ed") for t in edition_lower.replace(".", " ").split()):
                        edition = f"{edition} Edition"

                parts = []
                if author:
                    parts.append(author)
                if series_part:
                    if parts:
                        parts.append("-")
                    parts.append(series_part)
                if title:
                    if parts:
                        parts.append("-")
                    parts.append(title)
                if year:
                    parts.append(year)
                if language:
                    parts.append(language)
                if edition:
                    parts.append(edition)
                if format_val:
                    parts.append(format_val)
                if _is_retail(meta):
                    parts.append("Retail")

                base_name = " ".join(parts)
                base_name = " ".join(base_name.split())
                znth_name = f"{base_name}{tag}"

            return {"name": znth_name}

        if category in ("TV", "MOVIE"):
            rules = ZENITH_DISC_NAME_RULES if meta.is_disc else ZENITH_NAME_RULES
            return {"name": await build_video_name(meta, rules, self.tracker, _name_components(meta)) or meta.name}

        return {"name": meta.name}

    @staticmethod
    def _music_field(release: dict[str, Any], name: str, default: Any = "") -> Any:
        """Read a serialized MusicRelease field, ignoring its provenance metadata."""
        fields_raw = release.get("fields")
        fields = cast(dict[str, Any], fields_raw) if isinstance(fields_raw, dict) else {}
        field_raw = fields.get(name)
        field = cast(dict[str, Any], field_raw) if isinstance(field_raw, dict) else {}
        return field.get("value", default) if isinstance(field, dict) else default

    @staticmethod
    def _music_field_source(release: dict[str, Any], name: str) -> str:
        """Where a music field came from, e.g. the uploader or the folder name."""
        field = (release.get("fields") or {}).get(name) or {}
        return str(field.get("source") or MetadataSource.INFERRED)

    @staticmethod
    def _music_source(value: Any) -> str:
        """Use the source spelling prescribed by Zenith's music naming guide."""
        source = str(value or "").strip()
        aliases = {"cd": "CD", "web": "WEB", "vinyl": "Vinyl", "sacd": "SACD", "dvd": "DVD", "bd": "Blu-ray", "soundboard": "Soundboard", "dat": "DAT", "cassette": "Cassette"}
        return aliases.get(source.casefold(), source)

    @staticmethod
    def _music_sample_rate(value: Any) -> str:
        try:
            return f"{float(value) / 1000:g}kHz"
        except TypeError, ValueError:
            return ""

    @classmethod
    def _music_artist(cls, release: dict[str, Any], artist: str, tracks: list[dict[str, Any]]) -> str:
        """Drop featured artists, and use Various Artists for compilations or three or more artists."""
        if cls._music_field_source(release, "artist") == MetadataSource.INFERRED:
            # This is every track artist joined together, so drop the guests from each track.
            names = dict.fromkeys(name.strip() for track in tracks for name in MUSIC_FEATURING.sub("", str(track.get("artist") or "")).split(" & "))
            artist = " & ".join(name for name in names if name) or artist
        artist = MUSIC_FEATURING.sub("", artist).strip()
        credits = {artist.casefold()}
        # A Various Artists tag only survives on the tracks. Ignore it if the uploader typed an artist.
        if cls._music_field_source(release, "artist") != MetadataSource.USER:
            credits.update(str(track.get("album_artist") or "").strip().casefold() for track in tracks)
        return "Various Artists" if credits & MUSIC_VARIOUS_ARTISTS or artist.count(" & ") >= 2 else artist

    @staticmethod
    def _music_bitrate(meta: Meta, tracks: list[dict[str, Any]]) -> str:
        """V0 or V2 if every track uses it, otherwise the average bitrate with CBR or VBR."""
        presets = [MUSIC_LAME_PRESET.match(str(track.get("encoder_settings") or "")) for track in tracks]
        levels = {preset.group(1) if preset else "" for preset in presets}
        if levels in ({"0"}, {"2"}):
            return f"V{levels.pop()}"
        bitrates = [int(track["bitrate"]) for track in tracks if track.get("bitrate")]
        if not bitrates:
            return ""
        # The tags don't give a mode for some codecs, like AC3.
        modes = {track.get("bitrate_mode") for track in tracks} - {None, ""} or {str(track.get("BitRate_Mode") or "") for track in _audio_tracks(meta)[:1]}
        mode = "VBR" if modes & {"VBR", "ABR"} else "CBR" if "CBR" in modes else ""
        return f"{round(sum(bitrates) / len(bitrates) / 1000)} {mode}".strip()

    @classmethod
    def _music_name(cls, meta: Meta) -> str:
        """``Artist - Album (Edition) (Year) - [Source Codec Quality Release]``"""
        release = cast(dict[str, Any], meta.music_release) if isinstance(meta.music_release, dict) else {}
        tracks_raw = release.get("tracks")
        tracks = [cast(dict[str, Any], track) for track in cast(list[Any], tracks_raw) if isinstance(track, dict)] if isinstance(tracks_raw, list) else []
        first_track: dict[str, Any] = tracks[0] if tracks else {}
        artist_value = cls._music_field(release, "artist", meta.artist)
        artist = str(artist_value).strip() if isinstance(artist_value, str) else ""
        if not artist:
            artists = cls._music_field(release, "artists", [])
            artist_list = cast(list[Any], artists) if isinstance(artists, list) else []
            artist = " & ".join(str(item).strip() for item in artist_list if str(item).strip()) if artist_list else str(artists or "").strip()
        artist = cls._music_artist(release, artist, tracks)
        # Zenith doesn't want disc numbers.
        album = MUSIC_DISC_NUMBER.sub("", str(cls._music_field(release, "album", meta.title or meta.name) or "").strip())
        # Folder names are too messy to trust for the edition.
        is_guessed = cls._music_field_source(release, "edition") in (MetadataSource.DIRECTORY, MetadataSource.INFERRED)
        edition = "" if is_guessed else str(cls._music_field(release, "edition") or "").strip()
        year = cls._music_field(release, "edition_year") or cls._music_field(release, "release_year", cls._music_field(release, "year", meta.year))
        source = cls._music_source(cls._music_field(release, "media", meta.source))
        codec = str(cls._music_field(release, "format", first_track.get("codec") or first_track.get("format") or meta.format or meta.type) or "").upper().strip()

        format_parts: list[str] = [part for part in (source, codec) if part]
        if codec == "FLAC":
            bit_depth = first_track.get("bit_depth") or cls._music_field(release, "nfo_bit_depth")
            sample_rate = first_track.get("sample_rate") or cls._music_field(release, "nfo_sample_rate")
            quality = [f"{bit_depth}bit" if bit_depth else "", cls._music_sample_rate(sample_rate) if sample_rate else ""]
            format_parts.append("-".join(part for part in quality if part))
        elif codec not in {"ALAC", "WAV", "AIFF"}:
            format_parts.append(cls._music_bitrate(meta, tracks))
        release_type = str(cls._music_field(release, "release_type", "")).casefold()
        if release_type == "single":
            format_parts.append("Single")
        # Skip EP when it's only a guess from the track count.
        elif release_type == "ep" and cls._music_field_source(release, "release_type") != MetadataSource.INFERRED and not MUSIC_EP.search(album):
            format_parts.append("EP")

        title_parts = [artist, "-", album]
        if edition and edition.casefold() not in album.casefold():
            title_parts.append(f"({edition})")
        if year:
            title_parts.append(f"({year})")
        if format_parts:
            title_parts.extend(["-", f"[{' '.join(part for part in format_parts if part)}]"])
        name = " ".join(part for part in title_parts if part)
        name = " ".join(name.split())
        return f"{name}{str(meta.tag or '').strip()}"

    async def get_description(self, meta: Meta) -> dict[str, str]:
        builder = ZenithDescriptionBuilder(self.tracker, self.config)
        # Zenith staff asked for no per-episode/per-disc screenshots in packs.
        # Keep the override local so other trackers retain the user's setting.
        builder.tracker_config = {**builder.tracker_config, "multiScreens": 0}
        return {"description": await builder.general_description_generator(meta, mediainfo=False, nfo=False)}

    async def get_category_id(self, meta: Meta, category: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        category_id = {
            "MOVIE": "1",
            "TV": "2",
            "AUDIOBOOK": "7",
            "BOOK": "6",
            "MISC": "9",
            "GAME": "3",
            "MUSIC": "5",
            "SOFTWARE": "8",
        }
        if mapping_only:
            return category_id
        if reverse:
            return {v: k for k, v in category_id.items()}
        if category:
            return {"category_id": category_id.get(category, "0")}
        meta_category = meta.category
        if meta.audiobook:
            meta_category = "AUDIOBOOK"
        elif _is_misc(meta):
            meta_category = "MISC"
        resolved_id = category_id.get(meta_category, "0")
        return {"category_id": resolved_id}

    async def get_type_id(self, meta: Meta, type: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        type_id = {
            "DISC": "1",
            "REMUX": "2",
            "WEBDL": "4",
            "WEBRIP": "5",
            "HDTV": "6",
            "ENCODE": "3",
            "DVDRIP": "11",
            "FLAC": "7",
            "MP3": "8",
            "AAC": "20",
            "AC3": "21",
            "EPUB": "9",
            "M4B": "10",
            "PDF": "19",
            "EDUCATIONAL": "15",
            "LIVE SPORTS": "14",
            "CONSOLE": "18",
            "PC": "17",
            "OTHER": "16",
        }
        if mapping_only:
            return type_id
        if reverse:
            return {v: k for k, v in type_id.items()}
        if type:
            resolved_type = type.upper().strip()
            return {"type_id": type_id.get(resolved_type, "0")}
        category = meta.category
        meta_type = meta.type
        if isinstance(meta_type, str):
            meta_type = meta_type.upper().strip().lstrip(".")

        if category == "GAME":
            resolved_id = "18" if meta.console_game else "17" if any(platform in meta.platform.lower() for platform in ("windows", "pc")) else "16"
        elif category == "BOOK":
            resolved_id = type_id.get(_book_format(meta) or "", "16")
        elif category == "MUSIC":
            fmt = meta.format
            if not fmt and isinstance(meta.music_release, dict):
                fmt = self._music_field(meta.music_release, "format")
            resolved_id = type_id.get(str(fmt or "").upper(), type_id["OTHER"])
        else:
            resolved_id = type_id.get(meta_type or "", "0")

        return {"type_id": resolved_id}

    async def get_resolution_id(self, meta: Meta, resolution: str = "", reverse: bool = False, mapping_only: bool = False) -> dict[str, str]:
        resolution_id = {
            "4320p": "1",
            "2160p": "2",
            "1440p": "11",
            "1080p": "3",
            "1080i": "4",
            "720p": "5",
            "576p": "6",
            "576i": "7",
            "540p": "12",
            "480p": "8",
            "480i": "9",
        }
        if mapping_only:
            return resolution_id
        if reverse:
            return {v: k for k, v in resolution_id.items()}
        if resolution:
            return {"resolution_id": resolution_id.get(resolution, "10")}
        return {"resolution_id": resolution_id.get(meta.resolution, "10")}

    async def get_additional_data(self, meta: Meta) -> dict[str, str]:
        data: dict[str, str] = {"mod_queue_opt_in": await self.get_flag(meta, "modq")}
        if meta.category == "MUSIC":
            release = cast(dict[str, Any], meta.music_release) if isinstance(meta.music_release, dict) else {}
            external_ids_raw = release.get("external_ids")
            external_ids = cast(dict[str, Any], external_ids_raw) if isinstance(external_ids_raw, dict) else {}

            musicbrainz_release = str(external_ids.get("musicbrainz_release") or "").strip()
            musicbrainz_group = str(external_ids.get("musicbrainz_release_group") or "").strip()
            valid_musicbrainz = re.compile(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$", re.IGNORECASE)
            if valid_musicbrainz.fullmatch(musicbrainz_release) or valid_musicbrainz.fullmatch(musicbrainz_group):
                data["exists_on_musicbrainz"] = "1"
                if valid_musicbrainz.fullmatch(musicbrainz_release):
                    data["musicbrainz_release_id"] = musicbrainz_release
                if valid_musicbrainz.fullmatch(musicbrainz_group):
                    data["musicbrainz_release_group_id"] = musicbrainz_group

            if meta.music_discogs_enabled:
                discogs_release = str(external_ids.get("discogs_release") or meta.music_discogs_release_id or meta.music_discogs_id or "").strip()
                discogs_master = str(external_ids.get("discogs_master") or meta.music_discogs_master_id or "").strip()
                if discogs_release.isdecimal() or discogs_master.isdecimal():
                    data["exists_on_discogs"] = "1"
                    if discogs_release.isdecimal():
                        data["discogs_release_id"] = discogs_release
                    if discogs_master.isdecimal():
                        data["discogs_master_id"] = discogs_master
        if meta.category == "BOOK" and not _is_misc(meta):
            if meta.isbn:
                data["isbn"] = meta.isbn
            if meta.asin:
                data["asin"] = meta.asin
        return data

    async def upload(self, meta: Meta) -> bool:
        """Zenith wants a single M4B inside its folder."""
        if meta.audiobook and meta.isdir and len(meta.filelist) == 1 and Path(meta.filelist[0]).suffix.lower() == ".m4b":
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
        return await super().upload(meta)

    async def get_additional_files(self, meta: Meta) -> dict[str, tuple[str, bytes, str]]:
        files = await super().get_additional_files(meta)
        # Zenith only accepts the original audiobook cover when it is at most 5 MiB.
        if meta.audiobook and meta.artwork_path:
            cover_file = await self.get_image_file(meta.artwork_path, max_size=5 * 1024 * 1024)
            if cover_file:
                files["torrent-cover"] = cover_file
        return files
