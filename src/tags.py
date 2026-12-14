# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import json
import os
import re
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, cast

from src.console import logger
from src.media_extensions import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS
from src.meta import Meta

anitopy_module = import_module("anitopy")
guessit_module = import_module("guessit")
GuessitFn = Callable[[str, dict[str, Any] | None], dict[str, Any]]
_TECHNICAL_HYPHEN_PREFIXES = {"blu", "dts", "web"}
_TECHNICAL_HYPHEN_PAIRS = frozenset(
    {
        ("dual", "audio"),
        ("multi", "audio"),
        ("tri", "audio"),
        ("multi", "sub"),
        ("multi", "subs"),
        ("eng", "sub"),
        ("eng", "subs"),
        ("soft", "sub"),
        ("soft", "subs"),
        ("hard", "sub"),
        ("hard", "subs"),
        ("bd", "remux"),
        ("bd", "rip"),
        ("bd", "box"),
        ("dvd", "remux"),
        ("dvd", "rip"),
        ("dvd", "box"),
        ("hd", "dvd"),
        ("h", "264"),
        ("h", "265"),
        ("x", "264"),
        ("x", "265"),
        ("ac", "3"),
        ("dd", "ex"),
        ("8", "bit"),
        ("10", "bit"),
        ("12", "bit"),
        ("hdr", "10"),
        ("at", "x"),
        ("pt", "br"),
    }
)

# A release group never contains a year, a resolution, or a season/episode marker.
# When the text after a hyphen does, the hyphen belongs to the title or episode
# separator (e.g. "X-Men.2000.1080p..." or "Show - S01E01 [1080p]").
_RELEASE_DETAIL_TOKEN = re.compile(
    r"(?:^|[ .])(?:(?:19|20)\d{2}|\d{3,4}[pi]|S\d{1,3}(?:E\d{1,4})?|E\d{1,4})(?=$|[ .])",
    re.IGNORECASE,
)

# Trailing bracket/parenthesis forms the generic group regex also accepts.
_GROUP_SUFFIX = r"(?:\[.+\])?\)?(?:\s\[.+\])?$"

# Release groups whose names the generic regex cannot read. Each pattern is
# anchored to the end of the name and maps to the canonical group name, or to
# None to keep the text captured by the pattern's first group.
_NONSTANDARD_GROUPS: tuple[tuple[re.Pattern[str], str | None], ...] = (
    # ZR- ends with a hyphen that is part of the group name.
    (re.compile(r"-ZR-" + _GROUP_SUFFIX, re.IGNORECASE), "ZR-"),
    # D-Z0N3 has a hyphen inside the name; some releases drop the "D-".
    (re.compile(r"-(?:D-)?Z0N3" + _GROUP_SUFFIX), "D-Z0N3"),
    # HONE names the encoder before the group in HUNO-style names: "(... - Encoder HONE)".
    (re.compile(r"-\s*([A-Za-z0-9]+\s+HONE)" + _GROUP_SUFFIX), None),
)
_EPISODE_VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".ts", ".m2ts", *VIDEO_EXTENSIONS})
_KNOWN_EXTENSIONS = frozenset(
    {
        ".mkv",
        ".mp4",
        ".ts",
        ".avi",
        ".divx",
        ".m2ts",
        ".pdf",
        ".epub",
        ".mobi",
        ".cbz",
        ".cbr",
        ".mp3",
        ".m4b",
        ".flac",
        ".aac",
        ".m4a",
        ".ogg",
        ".wav",
        ".zip",
        ".rar",
        ".tar",
        ".7z",
        *VIDEO_EXTENSIONS,
        *AUDIO_EXTENSIONS,
    }
)
_CRC32_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
_TECHNICAL_TOKEN_RE = re.compile(
    r"^(?:"
    r"\d+(?:[-~]\d+)?"
    r"|\d{1,4}v\d+"
    r"|v\d+(?:\.\d+)?"
    r"|\d{3,4}[pi]"
    r"|\d{3,4}x\d{3,4}"
    r"|s\d{1,3}(?:e\d{1,4})+(?:[-~](?:s\d{1,3})?e?\d{1,4})?"
    r"|s\d{1,3}(?:[-~]s?\d{1,3})?"
    r"|e\d{1,4}(?:e\d{1,4})*(?:[-~]e?\d{1,4})?"
    r"|(?:8|10|12|16|24|32)-?bit"
    r"|\d{2,3}(?:\.\d+)?fps"
    r"|\d+(?:\.\d+)?k?hz"
    r"|\d\.\d(?:ch)?"
    r"|\dch"
    r"|(?:aac|ac-?3|e-?ac-?3|ddp?|dd\+|dts(?:-?hd)?|flac|opus|mp3|pcm|lpcm|truehd|thd)(?:\d\.\d)?"
    r"|(?:tmdb|tmdbid|tvdb|tvdbid|imdb|imdbid|anidb|anidbid|mal|malid|anilist|tvmaze)(?:[-=:]?(?:tt)?\d+)?"
    r"|tt\d{6,9}"
    r"|[0-9a-f]{8}"
    r")$",
    re.IGNORECASE,
)
_BRACKET_TECHNICAL_TOKENS = frozenset(
    {
        # Resolutions, quality, sources, containers
        "4k",
        "8k",
        "uhd",
        "fhd",
        "hd",
        "sd",
        "hq",
        "lq",
        "mq",
        "raw",
        "raws",
        "remux",
        "bdremux",
        "dvdremux",
        "bdrip",
        "brrip",
        "dvdrip",
        "webrip",
        "webdl",
        "web-dl",
        "web-rip",
        "hdtv",
        "sdtv",
        "uhdtv",
        "tvrip",
        "hdrip",
        "bdmv",
        "bdiso",
        "bd",
        "bluray",
        "blu-ray",
        "blu",
        "ray",
        "dvd",
        "dvd5",
        "dvd9",
        "dvdr",
        "hddvd",
        "hd-dvd",
        "iso",
        "cam",
        "ts",
        "tc",
        "scr",
        "dvdscr",
        "vhs",
        "vhsrip",
        "ld",
        "ldrip",
        "web",
        "tv",
        "at-x",
        "bdbox",
        "bd-box",
        "dvdbox",
        "dvd-box",
        "jpbd",
        "usbd",
        "ukbd",
        "debd",
        "frbd",
        "krbd",
        "itbd",
        "dl",
        "rip",
        "mkv",
        "mp4",
        "avi",
        "m2ts",
        # Video codecs, profiles, HDR, frame rate, 3D
        "x264",
        "x265",
        "h264",
        "h265",
        "h.264",
        "h.265",
        "h-264",
        "h-265",
        "avc",
        "hevc",
        "av1",
        "vp8",
        "vp9",
        "xvid",
        "divx",
        "mpeg",
        "mpeg2",
        "mpeg-2",
        "mpeg4",
        "vc1",
        "vc-1",
        "bit",
        "8bit",
        "10bit",
        "12bit",
        "hi10",
        "hi10p",
        "hi444",
        "hi444p",
        "hi444pp",
        "ma10",
        "ma10p",
        "main10",
        "main10p",
        "hdr",
        "hdr10",
        "hdr10+",
        "hdr10plus",
        "dv",
        "dovi",
        "dolby",
        "vision",
        "sdr",
        "hlg",
        "fps",
        "hfr",
        "3d",
        "sbs",
        "hsbs",
        "ou",
        "hou",
        "4:3",
        "16:9",
        # Audio codecs, channels, tracks
        "flac",
        "aac",
        "ac3",
        "ac-3",
        "eac3",
        "e-ac3",
        "e-ac-3",
        "dd",
        "dd+",
        "ddp",
        "dts",
        "dts-hd",
        "dts-ma",
        "dts-x",
        "dtsx",
        "dtshd",
        "dts-es",
        "ma",
        "hra",
        "hdma",
        "truehd",
        "thd",
        "atmos",
        "opus",
        "vorbis",
        "ogg",
        "mp3",
        "mp2",
        "pcm",
        "lpcm",
        "alac",
        "wav",
        "wma",
        "mono",
        "stereo",
        "audio",
        "dual",
        "dualaudio",
        "multi",
        "multiaudio",
        "tri",
        "triaudio",
        "dub",
        "dubbed",
        "engdub",
        "jpndub",
        "japdub",
        "undub",
        "undubbed",
        "commentary",
        "ch",
        "channel",
        "channels",
        "track",
        "tracks",
        # Subtitles and languages
        "sub",
        "subs",
        "subbed",
        "subtitled",
        "subtitle",
        "subtitles",
        "lang",
        "langs",
        "language",
        "languages",
        "dualsub",
        "dualsubs",
        "engsub",
        "engsubs",
        "softsub",
        "softsubs",
        "hardsub",
        "hardsubs",
        "multisub",
        "multisubs",
        "multiple",
        "nosub",
        "nosubs",
        "unsubbed",
        "no",
        "ass",
        "srt",
        "pgs",
        "vobsub",
        "cc",
        "sdh",
        "hc",
        "vostfr",
        "vo",
        "eng",
        "en",
        "english",
        "jpn",
        "jp",
        "jap",
        "ja",
        "japanese",
        "kor",
        "kr",
        "korean",
        "chi",
        "cn",
        "zh",
        "chs",
        "cht",
        "chinese",
        "fre",
        "fr",
        "fra",
        "french",
        "ger",
        "de",
        "deu",
        "german",
        "spa",
        "es",
        "spanish",
        "latino",
        "lat",
        "ita",
        "it",
        "italian",
        "por",
        "pt",
        "pt-br",
        "portuguese",
        "rus",
        "ru",
        "russian",
        "pol",
        "pl",
        "polish",
        "dut",
        "nl",
        "nld",
        "dutch",
        "swe",
        "sv",
        "swedish",
        "nor",
        "nb",
        "norwegian",
        "dan",
        "da",
        "danish",
        "fin",
        "fi",
        "finnish",
        "ara",
        "ar",
        "arabic",
        "hin",
        "hi",
        "hindi",
        "tha",
        "th",
        "thai",
        "vie",
        "vi",
        "vietnamese",
        "ind",
        "id",
        "indonesian",
        "tur",
        "tr",
        "turkish",
        "heb",
        "he",
        "hebrew",
        "gre",
        "el",
        "greek",
        "cze",
        "cs",
        "czech",
        "hun",
        "hu",
        "hungarian",
        "rom",
        "ro",
        "romanian",
        "ukr",
        "uk",
        "ukrainian",
        # Release types, extras, editions
        "batch",
        "complete",
        "series",
        "pack",
        "collection",
        "ova",
        "ovas",
        "ona",
        "onas",
        "oad",
        "oads",
        "special",
        "specials",
        "sp",
        "extra",
        "extras",
        "bonus",
        "ncop",
        "nced",
        "op",
        "ed",
        "pv",
        "cm",
        "ost",
        "cd",
        "cds",
        "scans",
        "scan",
        "menu",
        "menus",
        "movie",
        "movies",
        "film",
        "season",
        "seasons",
        "ep",
        "eps",
        "episode",
        "episodes",
        "part",
        "vol",
        "volume",
        "disc",
        "disk",
        "box",
        "uncensored",
        "censored",
        "uncut",
        "unrated",
        "extended",
        "imax",
        "enhanced",
        "criterion",
        "anniversary",
        "collector",
        "collectors",
        "collector's",
        "limited",
        "deluxe",
        "ultimate",
        "definitive",
        "open",
        "matte",
        "openmatte",
        "simulcast",
        "broadcast",
        "workprint",
        "alternate",
        "alternative",
        "director's",
        "directors",
        "director",
        "cut",
        "edition",
        "theatrical",
        "remastered",
        "remaster",
        "restored",
        "repack",
        "proper",
        "real",
        "hybrid",
        "internal",
        "untouched",
        "retail",
        "final",
        "fixed",
        "fix",
        "rev",
        "revised",
        "sync",
        "resync",
        "mux",
        "remuxed",
        "encode",
        "reencode",
        "mini",
        "micro",
        "lite",
        "full",
        "ongoing",
        "airing",
        "incomplete",
        "end",
        # Streaming services
        "cr",
        "crunchyroll",
        "funi",
        "funimation",
        "hidi",
        "hidive",
        "nf",
        "netflix",
        "amzn",
        "amazon",
        "dsnp",
        "disney",
        "disney+",
        "atvp",
        "hulu",
        "baha",
        "bilibili",
        "b-global",
        "adn",
        "wakanim",
        "abema",
        "iq",
        "wetv",
        "viki",
        "youtube",
        "yt",
        "itunes",
        "vudu",
        "max",
        "hmax",
        "pmtp",
        "pcok",
        "sho",
        "stz",
        "aod",
        # Regions
        "usa",
        "us",
        "eu",
        "au",
        "ca",
        "br",
        "tw",
        "hk",
        "r1",
        "r2",
        "r3",
        "r4",
        "r5",
        "r6",
        "region",
        "ntsc",
        "pal",
    }
)
_LEADING_BRACKET_RE = re.compile(r"^[\s._-]*\[([^\[\]]+)\]")
_TRAILING_BRACKET_RE = re.compile(r"\[([^\[\]]+)\][\s._-]*$")
_TRAILING_PAREN_RE = re.compile(r"\(([^()]+)\)[\s._-]*$")
_YEAR_THEN_TECH_RE = re.compile(
    r"^(?:\((?:18|19|20)\d{2}\)|\[(?:18|19|20)\d{2}\]|(?:18|19|20)\d{2})"
    r"(?:$|[\s._\-\[\(]+"
    r"(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|4k|uhd|bluray|blu-ray|bdrip|bdremux|bdmv|remux|web-?dl|webrip|hdtv|dvd|hdr|x264|x265|h\.?264|h\.?265|hevc|avc)\b)",
    re.IGNORECASE,
)
_NO_GROUP_PLACEHOLDERS = frozenset({"hd.ma.5.1", "untouched", "dual", "multi"})
_ENDS_WITH_EPISODE_MARKER_RE = re.compile(
    r"(?:S\d{1,3}(?:E\d{1,4})+(?:[-~](?:S\d{1,3})?E?\d{1,4})?|\b(?:E|EP|EPISODE)[ ._-]?\d{1,4}|(?:^|[\s._-])-\s*\d{1,4}(?:v\d+)?)$",
    re.IGNORECASE,
)
_ENDS_WITH_RELEASE_DETAIL_RE = re.compile(
    r"(?:^|[\s._\-\[\(])"
    r"(?:\d{3,4}[pi]|\d{3,4}x\d{3,4}|4k|uhd|blu-?ray|bdrip|bdremux|remux|web-?dl|webrip|hdtv|dvdrip|dvd|bdmv|hdrip"
    r"|x264|x265|h\.?264|h\.?265|hevc|avc|av1|(?:8|10|12|16|24|32)-?bit|hdr10\+?|hdr|dovi|dv|sdr|hlg"
    r"|(?:flac|aac|ac-?3|e-?ac-?3|ddp?|dd\+|dts(?:-?hd)?|truehd|thd|opus|lpcm|pcm)(?:\d\.\d(?:ch)?|\dch)?"
    r"|ma|atmos|\d\.\d(?:ch)?|dual-?audio|multi-?audio|english|japanese|dual|multi)"
    r"[\]\)]*$",
    re.IGNORECASE,
)
_ANY_RELEASE_DETAIL_RE = re.compile(
    r"(?:^|[\s._\-\[\(])"
    r"(?:(?:18|19|20)\d{2}|\d{3,4}[pi]|\d{3,4}x\d{3,4}|S\d{1,2}E\d{1,4}|4k|uhd|blu-?ray|bdrip|bdremux|remux|web-?dl|webrip|hdtv|dvdrip|dvd|bdmv|hdrip"
    r"|x264|x265|h\.?264|h\.?265|hevc|avc|av1|(?:flac|aac|ac-?3|e-?ac-?3|ddp?|dd\+|dts(?:-?hd)?|truehd|thd|opus|lpcm|pcm)(?:\d\.\d(?:ch)?|\dch)?)"
    r"(?=$|[\s._\-\]\),])",
    re.IGNORECASE,
)
_EXPLICIT_EPISODE_RE = re.compile(r"S\d{1,2}E\d{1,4}|\b(?:EP|EPISODE)[ ._-]?\d{1,4}\b|\bE\d{1,4}\b", re.IGNORECASE)
_EXTRA_EPISODE_RE = re.compile(
    r"\b(?:NCOP|NCED|CREDITLESS)\b"
    r"|^(?:\[[^\[\]]+\][\s._-]*)*(?:MENU|TRAILER|PREVIEW|SAMPLE|PV|CM|OP|ED)\b"
    r"|\b(?:MENU|TRAILER|PREVIEW|SAMPLE|PV|CM|OP|ED)\s*#?\d+\b",
    re.IGNORECASE,
)
_DELIMITED_ANIME_EPISODE_RE = re.compile(
    r"(?:\s-\s|\s_|_)(?!18\d{2}\b|19\d{2}\b|20\d{2}\b)\d{1,4}(?:v\d+)?(?=$|[\s._\-\(\[])",
    re.IGNORECASE,
)
_BARE_ANIME_EPISODE_RE = re.compile(
    r"\b(?!18\d{2}\b|19\d{2}\b|20\d{2}\b)\d{1,4}(?:v\d+)?(?=$|\s*[\(\[]|\s+-\s+)",
    re.IGNORECASE,
)
_NON_ANIME_GROUP_RE = re.compile(r"(?<=-)((?!\s*(?:WEB-DL|Blu-ray|H-264|H-265))(?:\W|\b)(?!(?:\d{3,4}[ip]))(?!\d+\b)(?:\W|\b)([\w .]+?))(?:\[.+\])?(?:\))?(?:\s\[.+\])?$")


def _norm_alnum(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _strip_name(raw: str, *, check_filesystem: bool = True) -> str:
    """Return the release basename without its media extension, preserving dotted/bracketed names."""
    if check_filesystem and Path(raw).is_dir():
        basename = Path(os.path.normpath(raw)).name
    else:
        basename_no_path = Path(raw).name
        name, ext = Path(basename_no_path).stem, Path(basename_no_path).suffix
        # A typed name (check_filesystem=False) or a name whose trailing dot segment
        # contains hyphens, brackets, parentheses, or spaces has no file extension;
        # keep it whole and let the known-extension check below strip a real one.
        not_real_ext = not ext or not check_filesystem or any(ch in ext for ch in "-[]() ")
        basename = basename_no_path if not_real_ext else name

    name, ext = Path(basename).stem, Path(basename).suffix
    if ext.lower() in _KNOWN_EXTENSIONS:
        basename = name
    return basename


def _is_no_group_placeholder(candidate: str) -> bool:
    return candidate.strip().casefold() in _NO_GROUP_PLACEHOLDERS


def _is_technical_token(token: str) -> bool:
    cleaned = token.replace("\u2019", "'").replace("\u2018", "'").strip("()'\"~").casefold()
    if not cleaned:
        return True
    if cleaned in _BRACKET_TECHNICAL_TOKENS or _TECHNICAL_TOKEN_RE.fullmatch(cleaned):
        return True
    if "-" in cleaned:
        parts = [part for part in cleaned.split("-") if part]
        if parts and all(_is_technical_token(part) for part in parts):
            return True
    if "." in cleaned:
        parts = [part for part in cleaned.split(".") if part]
        if parts and all(_is_technical_token(part) for part in parts):
            return True
    return False


def _is_valid_bracket_group(candidate: str) -> bool:
    """Return True when the text inside ``[...]`` looks like an uploader/group name rather than metadata."""
    cleaned = candidate.strip()
    if len(cleaned) < 2 or not any(ch.isalnum() for ch in cleaned):
        return False
    lowered = cleaned.casefold()
    if lowered.startswith(("www.", "http://", "https://")):
        return False
    if _CRC32_RE.fullmatch(cleaned):
        return False

    tokens = [tok for tok in re.split(r"[\s_+/|,=:]+", cleaned) if any(ch.isalnum() for ch in tok)]
    if not tokens:
        return False
    return not all(_is_technical_token(tok) for tok in tokens)


def _supports_bracket_groups(meta: Meta) -> bool:
    return bool(meta.anime or meta.category in ("", "TV", "MOVIE"))


def _extract_leading_bracket_group(name: str, meta: Meta) -> str | None:
    """Read a leading ``[Group]`` tag (skipping leading technical brackets like ``[1080p]``)."""
    rest = name
    title_raw = (meta.title or "").lstrip().casefold()
    title_norm = _norm_alnum(meta.title or "")
    while True:
        match = _LEADING_BRACKET_RE.match(rest)
        if not match:
            return None
        candidate = match.group(1).strip()
        after = rest[match.end() :].lstrip(" ._-\t")
        if _is_valid_bracket_group(candidate) and after:
            cand_norm = _norm_alnum(candidate)
            after_norm = _norm_alnum(after)
            after_starts_with_title = bool(title_norm and after_norm.startswith(title_norm))
            is_title_in_brackets = bool(
                (title_raw and title_raw.startswith(f"[{candidate.casefold()}]")) or (title_norm and cand_norm == title_norm and not after_starts_with_title)
            )
            if not is_title_in_brackets and (after_starts_with_title or not _YEAR_THEN_TECH_RE.match(after)):
                return candidate
        rest = rest[match.end() :]


def _extract_trailing_bracket_group(name: str, meta: Meta) -> str | None:
    """Read a trailing ``[Group]`` tag (scanning right-to-left across trailing metadata/CRC brackets and parens)."""
    rest = name
    title_norm = (meta.title or "").rstrip().casefold()
    candidates: list[str] = []
    while True:
        match = _TRAILING_BRACKET_RE.search(rest)
        if match:
            candidates.append(match.group(1).strip())
            rest = rest[: match.start()]
            continue
        paren_match = _TRAILING_PAREN_RE.search(rest)
        if paren_match and not _is_valid_bracket_group(paren_match.group(1).strip()):
            rest = rest[: paren_match.start()]
            continue
        break

    if not candidates or not rest.strip(" ._-\t"):
        return None

    for candidate in candidates:
        if not _is_valid_bracket_group(candidate):
            continue
        if title_norm and title_norm.endswith(f"[{candidate.casefold()}]"):
            continue
        return candidate
    return None


def _extract_anitopy_group(name: str, meta: Meta) -> str | None:
    """Validated anitopy fallback for anime releases using alternate delimiters like ``(Group)`` or ``【Group】``."""
    try:
        parsed = cast(dict[str, Any], anitopy_module.parse(name) or {})
    except Exception:
        return None
    candidate = parsed.get("release_group")
    if not isinstance(candidate, str):
        return None
    cleaned = candidate.strip()
    if not cleaned or not _is_valid_bracket_group(cleaned):
        return None
    anime_title = str(parsed.get("anime_title") or "").strip()
    if not anime_title or re.fullmatch(r"(?:18|19|20)\d{2}", anime_title):
        return None
    title_norm = _norm_alnum(meta.title or "")
    if title_norm and _norm_alnum(cleaned) == title_norm:
        return None
    # Square-bracket groups were already handled (or intentionally rejected, e.g. "[REC]").
    if f"[{cleaned.casefold()}]" in name.casefold():
        return None
    return cleaned


def _is_episode_file(path: str) -> bool:
    path_obj = Path(path)
    if path_obj.suffix.lower() not in _EPISODE_VIDEO_EXTENSIONS:
        return False
    stem = path_obj.stem
    if _EXPLICIT_EPISODE_RE.search(stem):
        return True
    delimited_match = _DELIMITED_ANIME_EPISODE_RE.search(stem)
    if delimited_match and not _EXTRA_EPISODE_RE.search(stem[: delimited_match.start()]):
        return True
    if _EXTRA_EPISODE_RE.search(stem):
        return False
    return bool(_BARE_ANIME_EPISODE_RE.search(stem))


def _extract_group_from_name(basename_stripped: str, meta: Meta, *, require_release_details_for_hyphen: bool = False) -> str | None:
    """Extract the release group from a single stripped release name."""
    if not basename_stripped:
        return None

    allow_brackets = _supports_bracket_groups(meta)
    if allow_brackets:
        leading_group = _extract_leading_bracket_group(basename_stripped, meta)
        if leading_group:
            logger.debug(f"Leading bracket group match: {leading_group}")
            return leading_group

    release_group: str | None = None
    if meta.is_disc != "BDMV":
        # Groups the generic regex cannot read are matched explicitly, so
        # technical suffixes and arbitrary trailing punctuation never become groups.
        release_group = match_nonstandard_group(basename_stripped)
        if release_group:
            logger.debug(f"Non-standard group match: {release_group}")
            return release_group

        non_anime_match = _NON_ANIME_GROUP_RE.search(basename_stripped)
        if non_anime_match:
            release_group = non_anime_match.group(1).strip()
            hyphen_idx = non_anime_match.start() - 1
            technical_prefix_match = re.search(r"([A-Za-z0-9]+)$", basename_stripped[:hyphen_idx])
            first_word_match = re.match(r"[A-Za-z0-9]+", release_group)
            prefix_lower = technical_prefix_match.group(1).casefold() if technical_prefix_match else ""
            first_word_lower = first_word_match.group(0).casefold() if first_word_match else ""
            is_technical_hyphen = bool(prefix_lower in _TECHNICAL_HYPHEN_PREFIXES or (prefix_lower, first_word_lower) in _TECHNICAL_HYPHEN_PAIRS)
            if is_technical_hyphen or _RELEASE_DETAIL_TOKEN.search(release_group) or _is_no_group_placeholder(release_group):
                release_group = None

            if release_group and require_release_details_for_hyphen and not _ANY_RELEASE_DETAIL_RE.search(basename_stripped[:hyphen_idx]):
                release_group = None

            # A space-separated hyphen immediately after an episode marker (e.g.
            # "Show S01E01 - Pilot" or "Show [1080p] S01E02 - The Beginning [Judas]")
            # or non-technical title text followed by release-detail or group brackets
            # (e.g. "Show - Episode Title [1080p] [Group]") separates a title/episode
            # name rather than introducing a release group. Likewise, an intra-word
            # hyphen in a bare title (e.g. "Spider-Man [Judas]") must not outrank a
            # validated trailing bracket group or split a known hyphenated title.
            if release_group and allow_brackets:
                prefix_before_hyphen = basename_stripped[:hyphen_idx].rstrip()
                trailing_suffix = basename_stripped[non_anime_match.end(1) :]
                trailing_brackets = [m.group(1).strip() for m in re.finditer(r"\[([^\[\]]+)\]", trailing_suffix)]
                has_valid_trailing_group = any(_is_valid_bracket_group(b) for b in trailing_brackets)
                has_non_crc_bracket = any(not _CRC32_RE.fullmatch(b) and b.casefold() != "extra" for b in trailing_brackets)
                if hyphen_idx > 0 and basename_stripped[hyphen_idx - 1].isspace():
                    immediately_after_episode = bool(_ENDS_WITH_EPISODE_MARKER_RE.search(prefix_before_hyphen))
                    immediately_after_tech = bool(_ENDS_WITH_RELEASE_DETAIL_RE.search(prefix_before_hyphen))
                    if immediately_after_episode or (not immediately_after_tech and (has_valid_trailing_group or has_non_crc_bracket)):
                        release_group = None
                else:
                    if has_valid_trailing_group and not _ANY_RELEASE_DETAIL_RE.search(prefix_before_hyphen):
                        release_group = None
                    elif meta.title:
                        title_norm = _norm_alnum(meta.title)
                        prefix_match = re.search(r"(\w+)$", basename_stripped[:hyphen_idx])
                        word_match = re.match(r"\w+", release_group)
                        if prefix_match and word_match:
                            merged = _norm_alnum(prefix_match.group(1) + word_match.group(0))
                            if merged and merged in title_norm:
                                release_group = None

            # Prevent misinterpreting "Author - Title" space-hyphen-space separators as release groups
            if release_group and meta.category in ("BOOK", "GAME"):
                if hyphen_idx > 0 and basename_stripped[hyphen_idx - 1].isspace():
                    release_group = None
                else:
                    tag_norm = "".join(c for c in release_group.lower() if c.isalnum())
                    title_norm = "".join(c for c in (meta.title or "").lower() if c.isalnum())
                    author_norm = "".join(c for c in (meta.author or "").lower() if c.isalnum())
                    if tag_norm and (
                        tag_norm in (title_norm, author_norm)
                        or (len(tag_norm) >= 4 and (tag_norm in title_norm or tag_norm in author_norm))
                        or (len(title_norm) >= 4 and title_norm in tag_norm)
                        or (len(author_norm) >= 4 and author_norm in tag_norm)
                    ):
                        release_group = None
                    else:
                        # Rejoin an intra-word hyphen (e.g. "Spider-Man" -> "spiderman") so short
                        # trailing fragments of hyphenated title/author words aren't taken as groups
                        prefix_match = re.search(r"(\w+)$", basename_stripped[:hyphen_idx])
                        word_match = re.match(r"\w+", release_group)
                        if prefix_match and word_match:
                            merged = (prefix_match.group(1) + word_match.group(0)).lower()
                            merged = "".join(c for c in merged if c.isalnum())
                            if merged and (merged in title_norm or merged in author_norm):
                                release_group = None

            if release_group:
                logger.debug(f"Non-anime regex match: {release_group}")
                return release_group

    if allow_brackets:
        trailing_group = _extract_trailing_bracket_group(basename_stripped, meta)
        if trailing_group:
            logger.debug(f"Trailing bracket group match: {trailing_group}")
            return trailing_group

    if meta.anime:
        anitopy_group = _extract_anitopy_group(basename_stripped, meta)
        if anitopy_group:
            logger.debug(f"Anitopy fallback group match: {anitopy_group}")
            return anitopy_group

    return None


def match_nonstandard_group(name: str) -> str | None:
    """Return the canonical group for a name (without extension) that ends with a non-standard group."""
    for pattern, group in _NONSTANDARD_GROUPS:
        match = pattern.search(name)
        if match:
            return group or match.group(1)
    return None


def guessit_fn(value: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    return cast(dict[str, Any], guessit_module.guessit(value, options))


async def get_tag(video: str, meta: Meta, season_pack_check: bool = False, check_filesystem: bool = True) -> str:
    """Read the release group from ``video``.

    ``check_filesystem=False`` treats ``video`` purely as text (no directory check),
    for callers that pass untrusted names rather than real paths.
    """
    # Using regex from cross-seed (https://github.com/cross-seed/cross-seed/tree/master?tab=Apache-2.0-1-ov-file)
    is_dir = bool(check_filesystem and Path(video).is_dir())
    use_uuid_primary = not is_dir and not season_pack_check and bool(meta.uuid) and (meta.tv_pack or meta.keep_folder or meta.category in ("BOOK", "GAME"))
    is_video_folder_category = meta.category not in ("BOOK", "GAME") and _supports_bracket_groups(meta)
    uuid_looks_like_folder = bool(meta.uuid) and (meta.isdir or Path(meta.uuid).suffix.lower() not in _KNOWN_EXTENSIONS)
    primary_is_folder = is_video_folder_category and (is_dir or (use_uuid_primary and (meta.tv_pack or meta.keep_folder) and uuid_looks_like_folder))

    primary_name = _strip_name(meta.uuid, check_filesystem=False) if use_uuid_primary else _strip_name(video, check_filesystem=check_filesystem)

    release_group = _extract_group_from_name(primary_name, meta, require_release_details_for_hyphen=primary_is_folder)

    # When a single-file release sits inside a named release folder (or keep_folder
    # is set without tv_pack), fall back to the other name if the primary has no group.
    # For folder names, require release details before accepting a plain hyphen suffix
    # so ordinary folder labels like "Alien - Romulus" or "Show - Season 01" are not
    # treated as release groups.
    if not release_group and not season_pack_check and not meta.tv_pack:
        if use_uuid_primary:
            fallback_name = _strip_name(video, check_filesystem=check_filesystem)
            fallback_is_folder = False
        elif meta.uuid:
            fallback_name = _strip_name(meta.uuid, check_filesystem=False)
            fallback_is_folder = is_video_folder_category and uuid_looks_like_folder
        else:
            fallback_name = ""
            fallback_is_folder = False
        if fallback_name and fallback_name != primary_name:
            release_group = _extract_group_from_name(fallback_name, meta, require_release_details_for_hyphen=fallback_is_folder)

    # A generic season folder may omit the group present in every episode.
    # Infer the group only when all supplied episode filenames agree on it;
    # confirmed extras such as NCOP/NCED/menus are ignored, while any supported
    # video that cannot be classified as an extra declines inference rather than
    # risking a false consensus on a mixed pack. Per-file season pack checks
    # must only see a file's own tag, so inference is skipped there.
    if not release_group and meta.tv_pack and meta.filelist and not season_pack_check:
        video_paths = [p for p in meta.filelist if Path(p).suffix.lower() in _EPISODE_VIDEO_EXTENSIONS]
        episode_paths = [p for p in video_paths if _is_episode_file(p)]
        unclassified_videos = [p for p in video_paths if p not in episode_paths and not _EXTRA_EPISODE_RE.search(Path(p).stem)]
        if episode_paths and not unclassified_videos:
            episode_groups = {_extract_group_from_name(_strip_name(p, check_filesystem=False), meta) for p in episode_paths}
            if len(episode_groups) == 1:
                release_group = episode_groups.pop()

    # If regex patterns didn't work, fall back to guessit
    if not release_group and meta.is_disc:
        try:
            parsed = guessit_fn(video)
            guessed_group = cast(str | None, parsed.get("release_group"))
            if guessed_group and _is_valid_bracket_group(guessed_group):
                release_group = guessed_group.strip()
            logger.debug(f"Guessit match: {release_group}")

        except Exception as e:
            logger.info(f"Error while parsing group tag: {e}")
            release_group = None

    # BDMV validation
    if meta.is_disc == "BDMV" and release_group and f"{release_group}" not in video and (not meta.uuid or f"{release_group}" not in meta.uuid):
        release_group = None

    # Format the tag
    tag = f"-{release_group}" if release_group else ""

    # Clean up any tags that are just a hyphen
    if tag == "-":
        tag = ""

    # Remove generic "no group" tags and audio-language markers (e.g. "-DUAL")
    if tag and _is_no_group_placeholder(tag[1:]):
        tag = ""

    return tag


async def tag_override(meta: Meta) -> Meta:
    try:
        tags_text = await asyncio.to_thread(Path(f"{meta.base_dir}/data/tags.json").read_text, encoding="utf-8")
        tags = json.loads(tags_text)

        for tag in tags:
            value = tags.get(tag)
            if value.get("in_name", "") == tag and tag in meta.path:
                meta.tag = f"-{tag}"
            if meta.tag and meta.tag[1:] == tag:
                for key in value:
                    if key == "type":
                        if meta[key] == "ENCODE":
                            meta[key] = value.get(key)
                        else:
                            pass
                    elif key == "personalrelease":
                        meta[key] = _is_true(value.get(key, "False"))
                    elif key == "template":
                        meta.description_template = value.get(key)
                    else:
                        meta[key] = value.get(key)
    except Exception as e:
        logger.info(f"Error while loading tags.json: {e}")
        return meta
    return meta


def _is_true(value: Any) -> bool:
    return str(value).strip().lower() == "true"
