# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import copy
import platform
import re
import unicodedata
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import urlsplit

import aiofiles
import httpx
import langcodes
from langcodes import tag_parser
from rich.markup import escape

from src import language_names, payload_preview
from src.cogs.redaction import Redaction
from src.console import logger
from src.description_review import load_review
from src.get_name import NameComponents, NameManager, build_name_components
from src.languages import languages_manager
from src.meta import Meta
from src.music.models import AudioTrack, MusicRelease
from src.music.sources import DiscogsEnricher
from src.music.validation import lame_preset
from src.prep_game import detect_platform_from_files
from src.rehostimages import ImageHostPolicy, RehostImagesManager
from src.slot_rules.profile import DVDRIP, HDTV
from src.slot_rules.trackers.vultu import site_kind, site_release_type
from src.tags import get_tag
from src.tracker_images import get_tracker_image_collection
from src.trackers.common import Common
from src.trackers.naming import VideoNameRules, build_video_name

Config = dict[str, Any]

# Vultu.get_name writes the year of a series itself, from the TVDB name alone: TMDB is never asked about it.
NAME_RULES = VideoNameRules(three_d_slot="cut", aka=False, tv_year_from_tvdb=False)

# Only a numeric layout is glued: DD EX 5.1 and AAC Unknown stay apart.
SPACED_AUDIO_CHANNELS = re.compile(r"\b(DD\+|DD|AAC|FLAC|Opus|LPCM) (\d+\.\d)\b")

# Labels the audio language list keeps, casefolded, for tracks without a language. The core
# keeps only the first word of what MediaInfo says, so "No linguistic content" arrives as "No".
NOT_A_LANGUAGE = frozenset({"und", "undetermined", "unknown", "zxx", "no", "no linguistic content", "multiple", "multiple languages"})

# What the core writes before the audio codec about its languages. Vultu says it in its own words,
# before the group, and only MULTI stands in when the audio languages are unknown.
GENERIC_AUDIO_LABELS = frozenset({"Dual-Audio", "MULTI", "Dubbed"})

PORTUGUESE = "pt"

# How a track title or the name of a loose subtitle says its Portuguese is from Portugal.
EUROPEAN_PORTUGUESE = re.compile(r"\bpt[-_ .]?pt\b|\b(?:portugal|european|iberian|dobrado|dobragem)\b", re.IGNORECASE)

# TMDB writes Cantonese as cn, and MediaInfo names the Chinese languages apart; Norwegian has two written forms.
LANGUAGE_FAMILIES = {"cn": "zh", "cmn": "zh", "yue": "zh", "nb": "no", "nn": "no"}

# What TMDB says of a work without a language, and what says nothing at all.
NO_ORIGINAL_LANGUAGE = frozenset({"", "xx", "zxx", "und"})

LANGUAGE_CODE = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]+)*")

# TVDB tells a series from another of the same name by a year or a country: Drops of God (2023), The Office (US).
SERIES_DISAMBIGUATION = re.compile(r"\((19\d{2}|20\d{2}|[A-Z]{2})\)\s*$")

SD_RESOLUTIONS = frozenset({"480p", "576p", "540p"})

# A DVD's resolution is its video system's, which the core reports as the source of a DVDRip.
DVD_SYSTEM_RESOLUTIONS = {"NTSC": "480p", "PAL": "576p"}

# What a title loses without leaving a space, as on the site: Schindlers, Mr Robot, SWAT.
TITLE_JOINERS = frozenset({"'", "`", ".", chr(0x2019), chr(0x2018), chr(0x02BC)})

# The dot of a number stays (Jackass 3.5), and an exponent is the number of a sequel (Alien³ is Alien 3).
NUMBER_DOT = re.compile(r"(?<=[0-9])\.(?=[0-9])")
SUPERSCRIPTS = {ord(character): f" {digit}" for digit, character in enumerate("⁰¹²³⁴⁵⁶⁷⁸⁹")}

# The Latin letters Unicode does not decompose into a plain one and its accent, as the site writes them.
UNDECOMPOSED_LETTERS = {
    "ß": "ss",
    "æ": "ae",
    "Æ": "AE",
    "œ": "oe",
    "Œ": "OE",
    "ø": "o",
    "Ø": "O",
    "đ": "d",
    "Đ": "D",
    "ð": "d",
    "Ð": "D",
    "ł": "l",
    "Ł": "L",
    "þ": "th",
    "Þ": "Th",
    chr(0x0131): "i",
    "ħ": "h",
    "Ħ": "H",
}

# A dubbed re-release names the group it came from before its marker: x265-OrIgIn.DUAL-FaKeGrOuP.
# The marker closes the name, and the hyphen of WEB-DL, DTS-HD, HD-DVD, Blu-ray or AC-3 opens no group.
ORIGIN_GROUP = re.compile(r"(?<!\bWEB)(?<!\bDTS)(?<!\bHD)(?<!\bBlu)(?<!\bAC)-([^.-]+)\.(DUAL|MULTI)(?=-[^-]*$|(?:\.\w{2,4})?$)", re.IGNORECASE)

# The audio written in a release name: DDP5.1.Atmos, DTS-HD.MA.5.1, TrueHD.7.1, AAC2.0.
NAME_AUDIO = re.compile(
    r"(?<![A-Za-z0-9])(?P<codec>TrueHD|DTS-HD[ .]?MA|DTS-HD[ .]?HRA|DTS-X|DTS-ES|DTS|DDP|DD\+|DD|E-?AC-?3|AC-?3|AAC|FLAC|Opus|LPCM)"
    r"(?P<early>[ .]?Atmos)?[ .]?(?P<channels>\d\.\d)(?P<late>[ .]Atmos)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Those codecs as the core writes them, by their letters and digits.
NAME_AUDIO_CODECS = {
    "truehd": "TrueHD",
    "dtshdma": "DTS-HD MA",
    "dtshdhra": "DTS-HD HRA",
    "dtsx": "DTS:X",
    "dtses": "DTS-ES",
    "dts": "DTS",
    "ddp": "DD+",
    "dd+": "DD+",
    "eac3": "DD+",
    "dd": "DD",
    "ac3": "DD",
    "aac": "AAC",
    "flac": "FLAC",
    "opus": "Opus",
    "lpcm": "LPCM",
}

# A pack of several seasons, as the site reads it (ReleaseTags.PackPatterns): it takes one season per torrent.
SEASON_PACKS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bS\d{1,2}(?:[-\u2013~]S?\d{1,2}| ?[-\u2013~] ?S\d{1,2})\b",
        r"\bseason[ .]?\d{1,2}[-\u2013~]\d{1,2}\b",
        r"\bseasons[ .]?\d{1,2} ?[-\u2013~] ?\d{1,2}\b",
        r"\btemporada[ .]?\d{1,2}(?:[-\u2013~]|[ .]a[ .])\d{1,2}\b",
        r"\btemporadas[ .]?\d{1,2}(?: ?[-\u2013~] ?|[ .]a[ .])\d{1,2}\b",
        r"\bcomplete[ .-]series\b",
    )
)

# What separates the words of a game name. A slash too, because the core keeps only what follows the last one.
GAME_NAME_SEPARATORS = re.compile(r"[\s._\-/\\]+")

GAME_SUBCATEGORY_LABELS = {"dlc": "DLC", "full_game_dlc": "Incl DLC", "update": "Update"}

# A tag can hold anything, and the site refuses a work that is not a MusicBrainz identifier.
MBID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)

# MPEG layer III rates, for a mode the file does not state: an average of 146 is no label.
COMMON_BITRATES = frozenset({64, 80, 96, 112, 128, 160, 192, 224, 256, 320})

# A member writes the title of a request, and the terminal would obey what is in it.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")

_YEAR = r"(?:19|20)\d{2}"
_MUSIC_FORMAT = r"FLAC|ALAC|MP3|AAC|OPUS|VORBIS|WAV"
_MUSIC_MEDIA = r"WEB|HDCD|SACD|CD|VINYL|DVD|BD|CASSETTE|DAT|SOUNDBOARD"
_MUSIC_QUALITY = r"\d{2}-?bit|\d+(?:[.,]\d+)?[ .]?kHz"
# Without capture groups, so findall returns whole tokens. The quality comes first: 96 is also a rate.
_MUSIC_ENCODING = rf"{_MUSIC_QUALITY}|(?:{'|'.join(map(str, sorted(COMMON_BITRATES)))})(?:kbps)?|V[0-2]|APS|APX|VBR"

MUSIC_ENCODING = re.compile(_MUSIC_ENCODING, re.IGNORECASE)

# The technical end of a name, in the site's pattern and in scene names. Anchored there, so a word
# earlier in the name says nothing, and whatever follows the last hyphen is the group.
MUSIC_TAIL = re.compile(
    rf"(?:^|[ ._-])(?P<before>(?:(?:{_MUSIC_QUALITY})[ ._-]+)*)(?:(?P<media>{_MUSIC_MEDIA})[ ._-]+)?(?P<format>{_MUSIC_FORMAT})"
    rf"(?P<after>(?:[ ._-]+(?:{_MUSIC_ENCODING}))*)(?:[ ._-]+{_YEAR})?(?:-\S+)?$",
    re.IGNORECASE,
)


class Vultu:
    """
    Vultu is a Brazilian Private Torrent Tracker for MOVIES / TV / ANIME / GAMES / MUSIC
    """

    base_url = "https://vultu.org"
    api_url = f"{base_url}/api/v1"

    auth_type = "other_api"
    tracker = "VULTU"
    display_name = "vultu"
    source_flag = "vultu"
    banned_groups: tuple[str, ...] = ()
    banned_url = f"{api_url}/banned-groups"
    banned_groups_response_key = "groups"
    upload_url = f"{api_url}/torrents"
    torrent_url = f"{base_url}/torrents/"
    requests_url = f"{api_url}/requests"
    tracker_urls = ("vultu.org",)
    supported_categories = ("MOVIE", "TV", "GAME", "MUSIC")
    allows_bloated_audio = True
    # The image hosts Vultu accepts screenshots from, by domain or subdomain. The staff keeps the
    # list on the site, and a refused upload names the hosts it takes now.
    # igdb is no host to upload to: a game's screenshots come from it, and have no video to be captured again.
    image_host_policy = ImageHostPolicy(
        {
            "ptscreens.com": "ptscreens",
            "ibb.co": "imgbb",
            "pixhost.to": "pixhost",
            "pixhost.cc": "pixhost",
            "pixho.st": "pixhost",
            "lostimg.cc": "lostimg",
            "imgbox.com": "imgbox",
            "onlyimage.org": "onlyimage",
            "passtheima.ge": "passtheimage",
            "lensdump.com": "lensdump",
            "l3n.co": "lensdump",
            # Not catbox.moe: litter.catbox.moe deletes its files within three days.
            "files.catbox.moe": "catbox",
            "images.igdb.com": "igdb",
        },
        ("ptscreens", "imgbb", "pixhost", "lostimg", "imgbox", "onlyimage", "passtheimage", "lensdump", "catbox", "igdb"),
    )

    min_screenshots = 3
    max_screenshots = 6
    max_name_length = 255
    max_nfo_size = 64 * 1024
    max_mediainfo_length = 80_000
    max_duplicate_pages = 5
    max_retries = 2
    # The upload window is an hour long: a wait that size is better left to the user.
    max_retry_after = 300

    def __init__(self, config: Config) -> None:
        self.config: Config = config
        self.common = Common(config)
        self.rehost_images_manager = RehostImagesManager(config)
        # Only on the instance, where the core reads it for the screenshots: on the class it would also
        # limit the music cover shared with the other trackers, which Vultu does not take.
        self.approved_image_hosts = self.image_host_policy.approved_image_hosts
        self.tracker_config: dict[str, Any] = cast(dict[str, Any], config.get("TRACKERS", {}).get(self.tracker, {}))
        self.api_key = str(self.tracker_config.get("api_key", "")).strip()

    def _headers(self, meta: Meta, accept: str = "application/json") -> dict[str, str]:
        return {
            "User-Agent": f"{meta.ua_name} {meta.current_version} ({platform.system()} {platform.release()})",
            "Authorization": f"Bearer {self.api_key}",
            "Accept": accept,
        }

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any] | None:
        """The JSON body, or None for anything else: a proxy's page, or JSON that is no object."""
        try:
            body = response.json()
        except ValueError:
            return None
        return cast(dict[str, Any], body) if isinstance(body, dict) else None

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        """Format Vultu's RFC 9457 problem responses for the user."""
        problem = Vultu._json_object(response)
        if problem is None:
            return f"HTTP {response.status_code}: {response.text[:500]}"
        detail = str(problem.get("detail") or problem.get("title") or response.reason_phrase)
        code = str(problem.get("code") or "")
        message = f"HTTP {response.status_code}: {detail}{f' ({code})' if code else ''}"
        if response.status_code == 429 and (retry_after := response.headers.get("Retry-After")):
            message += f" Retry after {retry_after}s."
        return message

    def _retry_delay(self, response: httpx.Response) -> float | None:
        """Seconds to wait before repeating a refused request, or None if it is final."""
        if response.status_code == 429:
            try:
                seconds = float(response.headers.get("Retry-After", ""))
            except ValueError:
                return None
            # The site rounds the wait down to whole seconds.
            return seconds + 1 if 0 <= seconds <= self.max_retry_after else None
        return None

    async def _send(self, client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send a request, repeating it while Vultu asks to wait; repeating an upload is safe."""
        for retry in range(1, self.max_retries + 1):
            response = await client.request(method, url, **kwargs)
            delay = self._retry_delay(response)
            if delay is None:
                return response
            logger.warning(f"{self.tracker}: [yellow]{escape(self._error_message(response))} Trying again in {delay:.0f}s ({retry}/{self.max_retries}).[/yellow]")
            await asyncio.sleep(delay)
        return await client.request(method, url, **kwargs)

    @staticmethod
    def _tmdb_kind(meta: Meta) -> str:
        return "tv" if str(meta.category).upper() == "TV" else "movie"

    async def get_work(self, meta: Meta) -> str:
        """Return Vultu's work identifier (tmdb:movie:ID, tmdb:tv:ID, igdb:ID, or an album in MusicBrainz or Discogs)."""
        category = str(meta.category).upper()
        if category == "GAME":
            return f"igdb:{meta.igdb_id}" if meta.igdb_id else ""
        if category == "MUSIC":
            # MusicBrainz is asked by the core, when the user enabled it, and what it found is in the release.
            return self._known_album(meta, self._music_release(meta))

        tmdb_id = meta.tmdb or meta.tmdb_id
        if tmdb_id:
            return f"tmdb:{self._tmdb_kind(meta)}:{tmdb_id}"

        # Vultu does not accept IMDb as a work, but translates it through the works search.
        if not meta.imdb_tt:
            return ""
        kind = self._tmdb_kind(meta)
        async with httpx.AsyncClient(headers=self._headers(meta), timeout=30.0) as client:
            response = await self._send(client, "GET", f"{self.api_url}/works", params={"imdb": meta.imdb_tt, "kind": kind})
        data = self._json_object(response)
        if response.status_code != 200 or data is None:
            raise RuntimeError(f"{self.tracker}: work lookup failed: {self._error_message(response)}")
        results = cast(list[dict[str, Any]], data.get("results") or [])
        return next((str(result["work"]) for result in results if result.get("kind") == kind and result.get("work")), "")

    @staticmethod
    def _music_release(meta: Meta) -> MusicRelease:
        return MusicRelease.from_dict(meta.music_release if isinstance(meta.music_release, dict) else {})

    @classmethod
    def _known_album(cls, meta: Meta, release: MusicRelease) -> str:
        """A release group brings the cover and the title at once, and a Discogs link only resolves if MusicBrainz has it.

        So MusicBrainz goes first, unless the user typed a Discogs reference. The tags go before
        external_ids: they name this very release, and a lookup by title only infers it.
        """
        ids = release.external_ids
        candidates = (
            ("release-group", cls._tagged_mbid(release, "musicbrainz_releasegroupid")),
            ("release", cls._tagged_mbid(release, "musicbrainz_albumid")),
            ("release-group", cls._valid_mbid(ids.get("musicbrainz_release_group"))),
            ("release", cls._valid_mbid(ids.get("musicbrainz_release"))),
        )
        musicbrainz = next((f"musicbrainz:{kind}:{mbid}" for kind, mbid in candidates if mbid), "")
        discogs = cls._discogs_work(release)
        typed_discogs = meta.music_discogs_id or meta.music_discogs_release_id or meta.music_discogs_master_id
        return (discogs or musicbrainz) if typed_discogs else (musicbrainz or discogs)

    @staticmethod
    def _valid_mbid(value: str | None) -> str:
        return value.strip().lower() if value and MBID.fullmatch(value.strip()) else ""

    @classmethod
    def _tagged_mbid(cls, release: MusicRelease, tag: str) -> str:
        """The identifier the tracks agree on: a folder mixing albums has no single work."""
        values = {cls._valid_mbid(value) for track in release.tracks for value in track.tags.get(tag, [])} - {""}
        return values.pop() if len(values) == 1 else ""

    @staticmethod
    def _discogs_work(release: MusicRelease) -> str:
        """The master is the album; the stored value may also read master/28700 or be a whole URL."""
        for key, default_kind in (("discogs_master", "master"), ("discogs_release", "release")):
            reference = DiscogsEnricher.parse_reference(release.external_ids.get(key), default_kind)
            # Discogs answers 0 for a release without a master, and the site refuses it.
            if reference and int(reference[1]):
                return f"discogs:{reference[0]}:{reference[1]}"
        return ""

    @staticmethod
    def _season_number(meta: Meta) -> int | None:
        """Return the single season of a TV release, or None for multi-season packs."""
        if str(meta.category).upper() != "TV":
            return None
        match = re.fullmatch(r"S(\d+)", str(meta.season or "").strip(), re.IGNORECASE)
        return int(match.group(1)) if match else None

    async def get_name(self, meta: Meta) -> str:
        """Build the release name from its components; title and group stay as they came, for cross-seed."""
        if meta.manual_name is not None:
            return meta.manual_name.strip()
        category = str(meta.category).upper()
        if category == "GAME":
            return self._game_name(meta)
        if category == "MUSIC":
            return self._music_name(meta)
        return self._without_accents(await self._video_name(meta))

    async def _video_name(self, meta: Meta) -> str:
        """The name the site's naming page describes, with the audio languages and the group at the end.

        Without AKA or the UHD that 2160p already says; -NoGroup without a group, and -MiXED on a
        season pack whose episodes come from different groups.
        """
        parts = build_name_components(meta)
        audio_label, _, codec = parts.audio.partition(" ")
        audio = codec if audio_label in GENERIC_AUDIO_LABELS and codec else parts.audio
        language_label = self._language_label(meta, audio_label)

        # A full disc is never someone else's release with a dub added.
        origin_group, origin_audio, origin_label = self._origin_release(meta) if parts.tag and not meta.is_disc else ("", "", "")
        if not language_label and origin_label and not meta.no_dual and self._has_unnamed_audio(meta):
            language_label = origin_label
        if not language_label:
            origin_group = origin_audio = ""
        # The site keeps the original name whole: the dub may have become the first track, which is what the core reads.
        audio = origin_audio or audio

        name_meta, parts, rules = self._site_parts(meta, parts)
        name = await build_video_name(name_meta, rules, self.tracker, replace(parts, audio=self._glue_audio_channels(audio), tag=""))
        if not name:
            return meta.name.strip()
        if await self._is_mixed_pack(meta):
            return " ".join(part for part in (name, language_label) if part) + "-MiXED"
        return " ".join(part for part in (f"{name}{origin_group}", language_label) if part) + (parts.tag or "-NoGroup")

    def _site_parts(self, meta: Meta, parts: NameComponents) -> tuple[Meta, NameComponents, VideoNameRules]:
        """Adjust what the core would write where the site's naming page says otherwise."""
        title = self._name_title(self._national_title(meta) or parts.title)
        year = self._series_disambiguation(meta, title) if str(meta.category).upper() == "TV" else parts.year
        # Only "BluRay" loses it: a 1080p encode keeps the word that says it came from the 4K disc.
        uhd = "" if parts.resolution == "2160p" and parts.source == "BluRay" else parts.uhd
        # The site writes standard definition progressive, as it reads it.
        resolution = re.sub(r"^(480|576)i$", r"\1p", parts.resolution)
        name_type, source, rules, name_meta = site_kind(parts.type, parts.source), parts.source, NAME_RULES, meta
        if name_type == HDTV:
            # The site names a TV source by its resolution.
            source = "UHDTV" if resolution == "2160p" else "SDTV" if resolution in SD_RESOLUTIONS else "HDTV"
        elif name_type == DVDRIP:
            # The core leaves the resolution out of a DVDRip.
            resolution = DVD_SYSTEM_RESOLUTIONS.get(source, resolution)
            rules = replace(rules, dvd_resolution=True)
        elif meta.is_disc == "DVD" and meta.region:
            # The core writes the region before the video system, and the site after it: NTSC BRA DVD9.
            name_meta = copy.copy(meta)
            name_meta.region = ""
            source = f"{source} {meta.region}"
        site_parts = replace(parts, type=name_type, title=title, year=year, edition=self._name_title(parts.edition), uhd=uhd, resolution=resolution, source=source)
        return name_meta, site_parts, rules

    @staticmethod
    def _national_title(meta: Meta) -> str:
        """The title of a Brazilian work in its own language (Cidade de Deus), which the site names it by; "" otherwise.

        Brazilian as the site reads it: Portuguese original, and Brazil as the only country of origin.
        """
        language = str(meta.original_language or "").strip().casefold().replace("_", "-")
        countries = {str(country).strip().upper() for country in meta.origin_country or []}
        brazilian = language == "pt-br" or (language == PORTUGUESE and countries == {"BR"})
        return str(meta.original_title or "").strip() if brazilian else ""

    @staticmethod
    def _name_title(title: str) -> str:
        """A title as the site writes it in a name (ReleaseName.NameTitle): without accents or punctuation, and with & as and.

        The hyphen of a word stays (Spider-Man). A title in another script, or with an invisible
        character, stays as it came, as the site leaves it.
        """
        if not title.strip() or any(unicodedata.category(character) in ("Cc", "Cf") for character in title):
            return title
        if any((character.isalpha() or character.isdecimal()) and not Vultu._is_latin(character) for character in title):
            return title
        title = Vultu._without_accents(title).translate(SUPERSCRIPTS)
        number_dots = {match.start() for match in NUMBER_DOT.finditer(title)}
        text = "".join(
            character
            if character.isalpha() or character.isdecimal() or character == "-" or position in number_dots
            else " and "
            if character == "&"
            else ""
            if character in TITLE_JOINERS
            else " "
            for position, character in enumerate(title)
        )
        words = [word.strip("-") for word in text.split()]
        return " ".join(word for word in words if word) or title

    @staticmethod
    def _without_accents(text: str) -> str:
        """The Latin letters without their accents, as the site names a release (Amelie, Naruto Shippuden).

        Another script stays as it came: Japanese has marks that a decomposition would take apart.
        """
        plain: list[str] = []
        for character in text:
            # macOS writes the letter and its accent apart.
            if 0x0300 <= ord(character) <= 0x036F and plain and Vultu._is_latin(plain[-1][-1]):
                continue
            base = unicodedata.normalize("NFD", character)[0]
            plain.append(base if Vultu._is_latin(character) and base.isascii() else UNDECOMPOSED_LETTERS.get(character, character))
        return "".join(plain)

    @staticmethod
    def _is_latin(character: str) -> bool:
        """Basic Latin and its accents (Amélie, Pokémon, Vietnamese); everything else is another script."""
        return ord(character) <= 0x024F or 0x1E00 <= ord(character) <= 0x1EFF

    @staticmethod
    def _series_disambiguation(meta: Meta, title: str) -> str:
        """The year or the country TVDB adds to a series named like another, unless the title already ends with it."""
        episode_data = meta.tvdb_episode_data if isinstance(meta.tvdb_episode_data, dict) else {}
        for name in (episode_data.get("series_name"), episode_data.get("series_title"), meta.tvdb_series_name):
            match = SERIES_DISAMBIGUATION.search(name) if isinstance(name, str) else None
            if match and not (meta.no_year and match[1].isdigit()):
                return "" if title.casefold().split()[-1:] == [match[1].casefold()] else match[1]
        return ""

    @staticmethod
    async def _is_mixed_pack(meta: Meta) -> bool:
        """Whether the episodes of a season pack come from more than one group.

        Each file is read as the core reads it for its own warning, and a file without a group says nothing.
        """
        if str(meta.category).upper() != "TV" or not meta.tv_pack or meta.is_disc:
            return False
        groups: set[str] = set()
        for file in meta.filelist or []:
            tag = await get_tag(str(file), meta, season_pack_check=True)
            if tag:
                groups.add(tag.lstrip("-").casefold())
        return len(groups) > 1

    @staticmethod
    def _origin_release(meta: Meta) -> tuple[str, str, str]:
        """The group a re-release came from, written as -OrIgIn in x265-OrIgIn DUAL-FaKeGrOuP, and the audio and the DUAL or MULTI its name says.

        Only the release's own name is read: a folder above it says nothing about the release.
        """
        # The core reads -OrIgIn.DUAL at the end of a name as the whole tag, which is no second group.
        group = (meta.tag or "").lstrip("-").partition(".")[0]
        for source in (meta.path, meta.uuid):
            match = ORIGIN_GROUP.search(Path(str(source)).name) if source else None
            if match:
                if match[1].casefold() == group.casefold():
                    break
                return f"-{match[1]}", Vultu._audio_in_name(match.string[: match.start()]), match[2].upper()
        return "", "", ""

    @staticmethod
    def _has_unnamed_audio(meta: Meta) -> bool:
        """Whether an audio track says no language: the core leaves it out of the list, so two languages may read as one."""
        mediainfo = meta.mediainfo if isinstance(meta.mediainfo, dict) else {}
        for track in cast(list[dict[str, Any]], mediainfo.get("media", {}).get("track", [])):
            title = str(track.get("Title") or "")
            if track.get("@type") != "Audio" or "commentary" in title.casefold():
                continue
            language = str(track.get("Language") or "").strip().casefold()
            if (not language or language in NOT_A_LANGUAGE) and not languages_manager.extract_language_from_title(title):
                return True
        return False

    @staticmethod
    def _audio_in_name(name: str) -> str:
        """The audio a release name says, as the core writes it; "" when it says none."""
        matches = list(NAME_AUDIO.finditer(name))
        if not matches:
            return ""
        match = matches[-1]
        codec = NAME_AUDIO_CODECS[re.sub(r"[ .-]", "", match["codec"]).casefold()]
        return f"{codec} {match['channels']}{' Atmos' if match['early'] or match['late'] else ''}"

    @staticmethod
    def _glue_audio_channels(audio: str) -> str:
        """Write the codec as scene names do: DD+ 5.1 becomes DDP5.1 and AAC 2.0 becomes AAC2.0."""
        return SPACED_AUDIO_CHANNELS.sub(lambda match: f"{'DDP' if match[1] == 'DD+' else match[1]}{match[2]}", audio)

    @classmethod
    def _language_label(cls, meta: Meta, audio_label: str) -> str:
        """MULTI for three audio languages or more; DUAL only for the work's original language with Brazilian Portuguese.

        Any other pair goes without a label, and the upload goes on.
        """
        if meta.no_dual:
            return ""
        if not meta.audio_languages:
            # Without the list, a Dual-Audio does not say which two languages it holds.
            return "MULTI" if audio_label == "MULTI" else ""
        languages = {cls._language_code(language) for language in meta.audio_languages if str(language).strip().casefold() not in NOT_A_LANGUAGE}
        if len(languages) >= 3:
            return "MULTI"
        if len(languages) != 2 or PORTUGUESE not in languages:
            return ""
        original = "" if str(meta.original_language or "").strip().casefold() in NO_ORIGINAL_LANGUAGE else cls._language_code(str(meta.original_language))
        if not original:
            logger.warning(
                f"{cls.tracker}: [yellow]The original language of the work is unknown, so DUAL is left out of the name. "
                "If the audio is the original language and Brazilian Portuguese, pass its code with -ol.[/yellow]"
            )
            return ""
        if languages != {original, PORTUGUESE}:
            return ""
        # The core reads only the language name, so Portuguese counts as Brazilian unless MediaInfo says European.
        return "" if languages_manager.has_explicit_european_portuguese_audio(meta) else "DUAL"

    @staticmethod
    def _language_code(value: str) -> str:
        """The language a name or a code stands for, one code per family; an unknown name stands for itself."""
        text = str(value or "").strip()
        try:
            language = str((langcodes.Language.get(text.replace("_", "-")) if LANGUAGE_CODE.fullmatch(text) else language_names.find(text)).language or "")
        except tag_parser.LanguageTagError, LookupError, ValueError:
            language = ""
        language = language.casefold() or text.casefold()
        return LANGUAGE_FAMILIES.get(language, language)

    def _game_name(self, meta: Meta) -> str:
        """The generic game name in scene form: without the year or PORTUGUESE, saying what the release is."""
        game = copy.copy(meta)
        game.year = None
        game.manual_year = 0
        edition = str(meta.manual_edition or meta.edition or "").strip()
        subcategory = GAME_SUBCATEGORY_LABELS.get(str(meta.game_subcategory or "").lower(), "")
        game.manual_edition = " ".join(part for part in (edition, subcategory) if part)
        languages = [str(language) for language in meta.languages or [] if language]
        if len(languages) == 1 and "PORTUGUESE" in languages[0].upper():
            game.languages = []
        return " ".join(f"{NameManager(self.config).extract_game_name(game)}{meta.tag or ''}".split())

    def _music_name(self, meta: Meta) -> str:
        """Artist - Album Year Media Format Encoding-GROUP; the site keeps a name that already has the " - "."""
        name = NameManager(self.config).extract_music_name(meta)
        encoding = self._lossy_encoding(self._music_release(meta).tracks)
        # The group is only what -g says: in a folder name, -GRP and -Remaster have the same shape.
        return " ".join(part for part in (name, encoding) if part) + ("" if meta.no_tag else meta.tag or "")

    @staticmethod
    def _lossy_encoding(tracks: list[AudioTrack]) -> str:
        """The LAME preset, or the bitrate every track shares; VBR without a preset says only that."""
        if not tracks or tracks[0].format == "FLAC":
            return ""
        presets = {lame_preset(track.encoder_settings) for track in tracks}
        if len(presets) == 1 and None not in presets:
            return str(presets.pop()).removesuffix(" (VBR)")
        if any(track.bitrate_mode == "VBR" for track in tracks):
            return "VBR"
        bitrates = {round((track.bitrate or 0) / 1000) for track in tracks}
        bitrate = bitrates.pop() if len(bitrates) == 1 else 0
        return str(bitrate) if bitrate in COMMON_BITRATES else ""

    def _screenshot_urls(self, meta: Meta) -> list[str]:
        urls: list[str] = []
        # On music this field carries the spectrograms, and only they. Either collection may have been
        # rehosted for this tracker alone, so the release-wide list is only the fallback.
        music = str(meta.category).upper() == "MUSIC"
        images = get_tracker_image_collection(meta, self.tracker, "spectrograms_images" if music else "screenshots")
        refused: set[str] = set()
        for image in images:
            raw_url = image.get("raw_url") if isinstance(image, dict) else None
            if not isinstance(raw_url, str) or not raw_url.startswith("https://") or raw_url in urls:
                continue
            # The core checks no host on music, and one the site does not take refuses the whole upload.
            host = urlsplit(raw_url).hostname or ""
            if music and not any(host == domain or host.endswith(f".{domain}") for domain in self.image_host_policy.url_host_mapping):
                refused.add(host)
                continue
            urls.append(raw_url)
        if refused:
            logger.warning(f"{self.tracker}: [yellow]Leaving out the spectrograms on {', '.join(sorted(refused))}: Vultu does not accept this image host.[/yellow]")
        return urls[: self.max_screenshots]

    def _bd_summaries(self, meta: Meta) -> str:
        """Join the summary of every disc and selected playlist: the first always, the others if they fit.

        The site reads only the first one, and keeps the rest of the text as it came. They
        come from ``meta.discs`` because the files of a previous selection stay in tmp.
        """
        report = ""
        for disc in cast(list[dict[str, Any]], meta.discs):
            playlists = cast(list[Any], disc.get("playlists") or [])
            for key in ("summary", *(f"summary_{index}" for index in range(1, len(playlists)))):
                summary = str(disc.get(key) or "")
                if not summary:
                    continue
                if not report:
                    report = summary
                elif len(joined := f"{report}\n\n{summary}") <= self.max_mediainfo_length:
                    report = joined
        return report

    async def get_mediainfo(self, meta: Meta) -> str:
        if str(meta.category).upper() in ("GAME", "MUSIC"):
            return ""
        tmp_dir = Path(meta.base_dir) / "tmp" / meta.uuid
        if meta.is_disc == "BDMV":
            # Vultu accepts BDInfo in the same field as MediaInfo.
            return self._bd_summaries(meta) or await self.common.get_bdmv_mediainfo(meta, char_limit=self.max_mediainfo_length)
        mi_path = tmp_dir / "MEDIAINFO_CLEANPATH.txt"
        if not mi_path.is_file():
            return ""
        async with aiofiles.open(mi_path, encoding="utf-8") as mi_file:
            return await mi_file.read()

    @staticmethod
    def _saved_draft(meta: Meta) -> str | None:
        """The WebUI draft on disk: ``None`` when there is none or it was discarded."""
        draft = load_review(Path(meta.base_dir) / "tmp" / meta.uuid).get("content")
        return draft if isinstance(draft, str) else None

    @staticmethod
    def _without_nfo(meta: Meta, text: str) -> str:
        """The text without the NFO, which has a field of its own; gen_desc writes it in one of these forms."""
        nfo = meta.description_nfo_content.strip()
        if not nfo:
            return text.strip()
        # The core leaves the blank lines around the NFO inside the tags.
        block = rf"\[code\]\s*{re.escape(nfo)}\s*\[/code\]"
        text = re.sub(rf"\[center\]\[spoiler=(?:Scene|FraMeSToR) NFO:\]{block}\[/spoiler\]\[/center\]|{block}", "", text).strip()
        return "" if text == nfo else text

    async def get_notes(self, meta: Meta) -> str:
        """The release notes: the base description the user left, without what the site draws elsewhere.

        In the order the core reads it: the WebUI draft, the description template, then --description,
        --descfile and --desclink, then a description imported from another tracker, which only an attended run
        sends, since only there was the user shown it. The NFO and the sections the description
        generator adds (languages, synopsis, track list, signatures, images) stay out: the site
        has fields for them, or drops them from the notes.
        """
        draft = self._saved_draft(meta)
        if draft == "":
            logger.warning(f"{self.tracker}: [yellow]The description draft was emptied, so no release notes are sent.[/yellow]")
            return ""
        # Only "" is a decision: a draft of blank text says nothing, and the description below decides.
        if draft and (notes := self._without_nfo(meta, draft)):
            return notes
        if meta.description_template_content:
            return meta.description_template_content
        # Not get_user_description, which returns nothing while a draft is applied. gen_desc fills these
        # with or without a draft, unless --nfo finds no .nfo: then it returns before reading them.
        user_description = meta.description_file_content or meta.description_link_content
        if notes := "\n\n".join(part for part in (meta.description_inline.strip(), user_description) if part):
            return notes
        # Without a draft or arguments, what gen_desc left is the imported description or the NFO.
        imported = self._without_nfo(meta, meta.description or "")
        if imported and meta.unattended:
            logger.info(f"{self.tracker}: The imported description is not sent as release notes in an unattended run.")
            return ""
        return imported

    def _nfo_beside(self, video: Path) -> list[Path]:
        """The NFO of a single file, whose folder may hold other releases."""
        nfo_files = sorted(video.parent.glob("*.nfo"))
        if (same_name := video.with_suffix(".nfo")) in nfo_files:
            return [same_name]
        if len(nfo_files) > 1:
            logger.warning(f"{self.tracker}: [yellow]No NFO named after the file among {len(nfo_files)} in its folder; none will be sent.[/yellow]")
            return []
        return nfo_files

    async def get_nfo(self, meta: Meta) -> tuple[str, bytes, str] | None:
        nfo_files = sorted((Path(meta.base_dir) / "tmp" / meta.uuid).glob("*.nfo"))
        if not nfo_files and meta.keep_nfo and (meta.keep_folder or meta.isdir) and meta.path:
            release_path = Path(str(meta.path))
            nfo_files = sorted(release_path.glob("*.nfo")) if release_path.is_dir() else self._nfo_beside(release_path)
        if not nfo_files:
            return None
        if nfo_files[0].stat().st_size > self.max_nfo_size:
            logger.warning(f"{self.tracker}: [yellow]NFO is larger than 64 KB and will not be sent.[/yellow]")
            return None
        async with aiofiles.open(nfo_files[0], "rb") as nfo_file:
            return (nfo_files[0].name, await nfo_file.read(), "text/plain")

    async def get_additional_checks(self, meta: Meta) -> bool:
        """Enforce Vultu's upload rules that can be checked before uploading."""
        category = str(meta.category).upper()

        if category == "GAME" and not meta.igdb_id:
            logger.warning(f"{self.tracker}: [red]Games must be linked to an IGDB entry.[/red]")
            return False

        if category == "MUSIC" and not await self.get_work(meta):
            logger.warning(
                f"{self.tracker}: [red]Music must be linked to a MusicBrainz or Discogs album. "
                "Tag the files with MusicBrainz Picard, pass --music-discogs-release-id or --music-discogs-master-id, "
                "or look it up with --music-enrich.[/red]"
            )
            return False

        if category in ("MOVIE", "TV"):
            if not (meta.tmdb or meta.tmdb_id or meta.imdb_tt):
                logger.warning(f"{self.tracker}: [red]Movies and TV must be linked to a TMDB (or IMDb) entry.[/red]")
                return False
            if int(meta.screens or 0) < self.min_screenshots:
                logger.warning(f"{self.tracker}: [red]Movies, TV and anime require at least {self.min_screenshots} screenshots (configured {meta.screens}).[/red]")
                return False
            # The site reads the name it gets and the .torrent's, which is the release's own folder or file.
            names = (await self.get_name(meta), Path(str(meta.path)).name if meta.path else "")
            if any(pattern.search(name) for name in names for pattern in SEASON_PACKS):
                logger.warning(f"{self.tracker}: [red]Vultu takes one season per torrent: upload each season of the pack on its own.[/red]")
                return False
            # The site refuses a video without Brazilian Portuguese, dubbed or subtitled.
            if not await self._has_brazilian_portuguese(meta):
                return False

        if len(await self.get_name(meta)) > self.max_name_length:
            logger.warning(f"{self.tracker}: [red]Release name is longer than {self.max_name_length} characters.[/red]")
            return False

        return True

    async def _has_brazilian_portuguese(self, meta: Meta) -> bool:
        """Whether an audio or subtitle track, or a loose .srt that goes in the torrent, is in Brazilian Portuguese."""
        # The site reads no other loose format, and a subtitle from Portugal does not count.
        loose = copy.copy(meta)
        loose.subtitle_files = [file for file in meta.subtitle_files or [] if str(file).lower().endswith(".srt") and not EUROPEAN_PORTUGUESE.search(Path(str(file)).stem)]
        if await self.common.has_portuguese_external_subtitle(loose):
            if self.tracker_config.get("allow_ext_subtitles"):
                return True
            logger.warning(f"{self.tracker}: [yellow]The external subtitles stay out of the torrent: set allow_ext_subtitles to True to include them.[/yellow]")
        if self._only_european_portuguese(meta):
            logger.warning(f"{self.tracker}: [red]The only Portuguese is from Portugal, and Vultu requires Brazilian Portuguese audio or subtitles.[/red]")
            return False
        return await self.common.check_language_requirements(meta, self.tracker, languages_to_check=["portuguese", "português"], check_audio=True, check_subtitle=True)

    @staticmethod
    def _only_european_portuguese(meta: Meta) -> bool:
        """Whether every Portuguese track says it is from Portugal; one without a region counts as Brazilian, as on the site."""
        mediainfo = meta.mediainfo if isinstance(meta.mediainfo, dict) else {}
        european: list[bool] = []
        for track in cast(list[dict[str, Any]], mediainfo.get("media", {}).get("track", [])):
            language = str(track.get("Language") or "").casefold().replace("_", "-")
            title = str(track.get("Title") or "")
            # Without a language the title says it, as the core and the site read it.
            portuguese = language.partition("-")[0] in ("pt", "por") if language else languages_manager.extract_language_from_title(title) == "Portuguese"
            if track.get("@type") in ("Audio", "Text") and portuguese:
                european.append(language == "pt-pt" or ("-" not in language and bool(EUROPEAN_PORTUGUESE.search(title))))
        return bool(european) and all(european)

    @staticmethod
    def _local_sizes(meta: Meta) -> dict[str, set[int]]:
        """The sizes of each file name: CD1/01.flac and CD2/01.flac share one."""
        sizes: dict[str, set[int]] = {}
        for path in (Path(str(file)) for file in meta.filelist or []):
            if path.is_file():
                sizes.setdefault(path.name.lower(), set()).add(path.stat().st_size)
        return sizes

    @staticmethod
    def _comparable_files(release: dict[str, Any], local_sizes: dict[str, set[int]], *, video: bool) -> tuple[list[str], int]:
        """The names the core will compare with the local files, without the torrent's folders, and their count.

        One equal name and an equal count make an exact match for the core, which does not
        look at sizes, and the count only covers local videos. So a file only goes through
        if it is the local one, by name and size, and the count is 0, which matches nothing, when
        the release has another file of the local kinds: a pack with one more episode is not the
        same. On a video the core lists only the main folder, so Extras and Sample do not count.
        A disc has no local list to compare with.
        """
        files = [file for file in cast(list[dict[str, Any]], release.get("files") or []) if file.get("path")]
        paths = [(PurePosixPath(str(file["path"])), file.get("size")) for file in files]
        if not local_sizes:
            return [path.name for path, _ in paths], len(paths)
        same = [path for path, size in paths if size in local_sizes.get(path.name.lower(), ())]
        matched, folders = set(same), {path.parent for path in same}
        kinds = {PurePosixPath(name).suffix for name in local_sizes}
        # The core leaves the samples out of the local list.
        others = any(path not in matched and path.suffix.lower() in kinds and "sample" not in path.name.lower() and (not video or path.parent in folders) for path, _ in paths)
        return [path.name for path in same], 0 if others else len(same)

    async def _duplicate_queries(self, meta: Meta) -> list[dict[str, Any]]:
        work = await self.get_work(meta)
        if str(meta.category).upper() == "MUSIC":
            # Vultu swaps a release or Discogs work for its album after publishing, so a work alone
            # stops finding what was sent with those; the name finds it, and a pending one too.
            album = f"{meta.artist} {meta.title}".strip()
            return ([{"work": work}] if work else []) + ([{"name": album}] if album else [])
        params: dict[str, Any] = {"work": work} if work else {"name": meta.title}
        if work and (season := self._season_number(meta)) is not None:
            params["season"] = season
        return [params]

    async def search_existing(self, meta: Meta) -> list[dict[str, Any]]:
        """Search Vultu's duplicates endpoint, including releases pending moderation."""
        # Two searches can find the same release. A pending one has no id, so name and size go with it.
        dupes: dict[tuple[str, Any, Any], dict[str, Any]] = {}
        local_sizes = self._local_sizes(meta)
        game = str(meta.category).upper() == "GAME"
        async with httpx.AsyncClient(headers=self._headers(meta), timeout=30.0) as client:
            for params in await self._duplicate_queries(meta):
                for _ in range(self.max_duplicate_pages):
                    response = await self._send(client, "GET", f"{self.api_url}/duplicates", params=params)
                    # The site refuses a name without a searchable term, and on music it is only a second search.
                    if response.status_code == 400 and "name" in params and str(meta.category).upper() == "MUSIC":
                        break
                    data = self._json_object(response)
                    if response.status_code != 200 or data is None:
                        raise RuntimeError(f"{self.tracker}: duplicate search failed: {self._error_message(response)}")
                    for release in cast(list[dict[str, Any]], data.get("releases") or []):
                        name = release.get("name")
                        if not name:
                            continue
                        files, file_count = self._comparable_files(release, local_sizes, video=str(meta.category).upper() in ("MOVIE", "TV"))
                        dupes.setdefault(
                            (str(name), release.get("size"), release.get("id")),
                            {
                                "name": str(name),
                                "size": release.get("size"),
                                "files": files,
                                "file_count": file_count,
                                "link": release.get("url"),
                                "id": release.get("id"),
                                "type": await self._game_platform(meta, str(name)) if game else site_release_type(str(name), release.get("source")),
                            },
                        )
                    next_page = data.get("next")
                    if next_page is None:
                        break
                    params["before"] = next_page

        if str(meta.category).upper() == "MUSIC":
            return await self._same_music_release(meta, list(dupes.values()))
        return list(dupes.values())

    @staticmethod
    async def _game_platform(meta: Meta, name: str) -> str:
        """The platform a game's name states, which the core's filter reads in the type.

        The site keeps no platform, and its names leave PC implicit, as the scene does. Reading the name as the
        core reads the folder of the upload puts the same labels on both sides of the comparison.
        """
        words = GAME_NAME_SEPARATORS.split(name)
        title = GAME_NAME_SEPARATORS.split(str(meta.title or "").casefold().strip())
        # A platform word in the title is not the platform: Switch Galaxy Ultra is a PC game.
        if [word.casefold() for word in words[: len(title)]] == title:
            words = words[len(title) :]
        return await detect_platform_from_files([], " ".join(words)) or "PC"

    @staticmethod
    def _torrent_size(meta: Meta) -> int:
        """A music torrent takes the whole folder, while meta.source_size only adds up the tracks."""
        if not meta.path:
            return 0
        path = Path(str(meta.path))
        return sum(file.stat().st_size for file in (path.rglob("*") if path.is_dir() else [path]) if file.is_file())

    @staticmethod
    def _music_traits(name: str) -> dict[str, str]:
        """What the technical end of a name states; a bare VBR states nothing, because the preset is unknown."""
        tail = MUSIC_TAIL.search(name)
        # A format alone may just be how the title ends: Magnum Opus 2013-GRP.
        if not tail or not (tail["media"] or tail["before"] or tail["after"]):
            return {}
        traits = {trait: tail[trait].casefold() for trait in ("format", "media") if tail[trait]}
        for label in MUSIC_ENCODING.findall(f"{tail['before']} {tail['after']}".casefold()):
            if label.endswith("bit"):
                traits["bit_depth"] = label[:2]
            elif label.endswith("khz"):
                traits["sample_rate"] = f"{float(label.removesuffix('khz').strip(' .').replace(',', '.')):g}"
            elif label != "vbr":
                traits["bitrate"] = label.removesuffix("kbps")
        return traits

    async def _same_music_release(self, meta: Meta, dupes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop what is another release of the album: Vultu has no slot for music, and FLAC does not replace MP3.

        Only what both names state can differ, and equal bytes stay whatever the name says.
        """
        size = self._torrent_size(meta)
        ours = self._music_traits(await self.get_name(meta))

        def same(dupe: dict[str, Any]) -> bool:
            theirs = self._music_traits(str(dupe["name"]))
            return (bool(size) and dupe["size"] == size) or all(theirs[trait] == value for trait, value in ours.items() if trait in theirs)

        return [dupe for dupe in dupes if same(dupe)]

    async def get_requests(self, meta: Meta) -> list[dict[str, str]]:
        """List the open requests for this work.

        The core calls this outside any try, after the upload: whatever goes wrong here only gets logged.
        """
        try:
            work = await self.get_work(meta)
            if not work:
                return []
            async with httpx.AsyncClient(headers=self._headers(meta), timeout=30.0) as client:
                response = await client.get(self.requests_url, params={"work": work})
            if response.status_code != 200:
                raise RuntimeError(self._error_message(response))
            season = self._season_number(meta)
            results = [
                {"Name": CONTROL_CHARACTERS.sub(" ", str(item.get("title", ""))), "Reward": str(item.get("bounty", "")), "Link": str(item.get("url", ""))}
                for item in cast(list[dict[str, Any]], cast(dict[str, Any], response.json()).get("requests") or [])
                # A request asks for one season, and an upload of another cannot fill it.
                if season is None or item.get("season") is None or item.get("season") == season
            ]
        except Exception as e:
            logger.info(f"{self.tracker}: Unable to search requests: {e}", extra={"markup": False})
            return []
        if results:
            message = f"\n{self.tracker}: [bold yellow]Seu upload pode atender o(s) seguinte(s) pedido(s), confira:[/bold yellow]\n\n"
            for result in results:
                # [/x] in a title would break the markup.
                message += f"[bold green]Nome:[/bold green] {escape(result['Name'])}\n[bold green]Recompensa:[/bold green] {result['Reward']} de ouro\n[bold green]Link:[/bold green] {result['Link']}\n\n"
            logger.info(message)
        return results

    async def get_data(self, meta: Meta, work: str, preview: bool = False) -> dict[str, Any]:
        """Build the upload form; a ``preview`` leaves out what is only known after the screenshots."""
        anon = bool(meta.anon) or bool(self.tracker_config.get("anon", False))
        data: dict[str, Any] = {
            "work": work,
            "name": await self.get_name(meta),
            "anime": "true" if meta.anime and work.startswith("tmdb:") else "false",
            "anonymous": "true" if anon else "false",
            # The UNIT3D field name: the core's --personalrelease, set by hand or by personal_release_groups.
            "personal_release": "true" if meta.personalrelease else "false",
        }
        if preview:
            return data
        screenshots = self._screenshot_urls(meta)
        data["tonemapped"] = "true" if meta.tonemapped and screenshots else "false"
        if screenshots:
            data["screenshots"] = screenshots
        if mediainfo := await self.get_mediainfo(meta):
            data["mediainfo"] = mediainfo
        if notes := await self.get_notes(meta):
            data["notes"] = notes
            # The text may be BBCode or Markdown, and the site reads both in this mode.
            data["notes_format"] = "bbcode"
        return data

    def _notes_preview_note(self, meta: Meta) -> str:
        draft = self._saved_draft(meta)
        if draft == "":
            return "Not sent: the description draft was emptied"
        if draft and draft.strip():
            return "Read from the description draft at upload time"
        return "Read from your description at upload time"

    async def get_payload_preview(self, meta: Meta) -> payload_preview.TrackerPreview:
        """The upload form as it is known before screenshots, for the Web UI to show and edit."""
        category = str(meta.category).upper()
        deferred = {"screenshots": "Uploaded after this question"}
        if category in ("MOVIE", "TV"):
            deferred["tonemapped"] = "Known once the screenshots are taken"
            deferred["mediainfo"] = "Read from the MediaInfo report at upload time"
        deferred["notes"] = self._notes_preview_note(meta)
        # Without a TMDB or IGDB ID the work is looked up on Vultu, which only happens at upload time.
        if category in ("GAME", "MUSIC") or meta.tmdb or meta.tmdb_id:
            work = await self.get_work(meta)
        else:
            work = ""
            deferred = {"work": payload_preview.FROM_TRACKER_NOTE, **deferred}
        specs = {
            "work": payload_preview.text("Work"),
            "name": payload_preview.text("Name"),
            "anime": payload_preview.flag("Anime", on="true", off="false"),
            "anonymous": payload_preview.flag("Anonymous", on="true", off="false"),
            "personal_release": payload_preview.flag("Personal release", on="true", off="false"),
        }
        data = await self.get_data(meta, work, preview=True)
        return payload_preview.describe(self.tracker, data, specs, deferred=deferred)

    async def upload(self, meta: Meta) -> bool:
        tracker_status = meta.tracker_status.setdefault(self.tracker, {})

        work = await self.get_work(meta)
        if not work:
            tracker_status["status_message"] = "data error: Could not determine the TMDB, IGDB, MusicBrainz or Discogs work required by Vultu."
            return False

        data = payload_preview.apply_payload_edits(meta, self.tracker, await self.get_data(meta, work))
        screenshot_count = len(data.get("screenshots", []))
        if str(meta.category).upper() in ("MOVIE", "TV") and screenshot_count < self.min_screenshots:
            tracker_status["status_message"] = f"data error: Vultu requires at least {self.min_screenshots} https screenshot URLs, found {screenshot_count}."
            return False

        if meta.debug:
            logger.info(f"{self.tracker}: Request Data:")
            logger.info(Redaction.redact_private_info({**data, "mediainfo": "...[DEBUG MODE]" if data.get("mediainfo") else ""}), extra={"markup": False})
            tracker_status["status_message"] = "Debug mode enabled, not uploading."
            await self.common.create_torrent_for_upload(meta, f"{self.tracker}_DEBUG", f"{self.tracker}_DEBUG", announce_url="https://fake.tracker")
            return True

        # The announce is replaced by the passkey one when the registered torrent is downloaded below.
        await self.common.create_torrent_for_upload(meta, self.tracker, self.source_flag, announce_url=f"{self.base_url}/announce")
        torrent_path = Path(meta.base_dir) / "tmp" / meta.uuid / f"[{self.tracker}].torrent"
        async with aiofiles.open(torrent_path, "rb") as torrent_file:
            files: dict[str, tuple[str, bytes, str]] = {"torrent": (f"{data['name']}.torrent", await torrent_file.read(), "application/x-bittorrent")}
        if nfo := await self.get_nfo(meta):
            files["nfo"] = nfo

        try:
            async with httpx.AsyncClient(headers=self._headers(meta), timeout=120.0) as client:
                response = await self._send(client, "POST", self.upload_url, data=data, files=files)
        except httpx.TimeoutException:
            tracker_status["status_message"] = "data error: Request timed out; check the site before retrying (a repeated upload is safe)."
            return False
        except httpx.RequestError as e:
            tracker_status["status_message"] = f"data error: Unable to upload: {e!r}"
            return False

        if response.status_code not in (200, 201):
            tracker_status["status_message"] = f"data error: {self._error_message(response)}"
            return False

        result = self._json_object(response)
        if result is None:
            tracker_status["status_message"] = f"data error: Unexpected response, check the site manually: {response.text[:500]}"
            return False

        torrent_id = str(result.get("id") or "")
        if not torrent_id:
            tracker_status["status_message"] = f"data error: No torrent id in response, check the site manually: {result}"
            return False
        tracker_status["torrent_id"] = torrent_id
        details_url = str(result.get("url") or f"{self.torrent_url}{torrent_id}")
        pending = bool(result.get("pending"))
        tracker_status["status_message"] = "Uploaded; pending moderation." if pending else "Uploaded."
        # The site publishes before it fetches the screenshots, and shows each one as it arrives.
        processing = result.get("screenshotsProcessing")
        if isinstance(processing, int) and not isinstance(processing, bool) and processing > 0:
            tracker_status["status_message"] += f" Vultu is still fetching {processing} screenshot(s); they show up on the page as they arrive."

        download_url = str(result.get("downloadUrl") or f"{self.api_url}/torrents/{torrent_id}/download")
        if not await self.common.download_tracker_torrent(meta, self.tracker, headers=self._headers(meta, accept="*/*"), downurl=download_url):
            tracker_status["status_message"] = f"data error: Uploaded, but the registered .torrent could not be downloaded. Download it from {details_url}"
            return False
        return True
