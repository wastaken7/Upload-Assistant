# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""MyAnonamouse upload rules and form values, kept offline.

MyAnonamouse has no upload API, and its rules forbid automating anything that
is not listed in its API documentation. Upload Assistant therefore never sends
the upload form: it writes the site's documented "JSON fast fillout" object
for the user to paste into the upload page and submit by hand.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

UPLOAD_PAGE = "https://www.myanonamouse.net/tor/upload.php"
RULES_PAGE = "https://www.myanonamouse.net/rules.php"
TITLES_GUIDE = "https://www.myanonamouse.net/guides/?gid=40540"
MAX_TORRENT_BYTES = 20 * 1024**3
ANNOUNCE_PATTERN = re.compile(r"^https://t\.myanonamouse\.net/tracker\.php/[A-Za-z0-9_-]+/announce$")

MAIN_TYPES: dict[int, str] = {1: "Fiction", 2: "Nonfiction"}

# Only the media types whose allowed formats were read are offered. Musicology,
# Radio and Periodical Audiobook have rules this module does not check.
MEDIA_TYPES: dict[int, str] = {1: "Audiobook", 2: "Ebook", 5: "Manga", 6: "Comic Book / Graphic Novel", 7: "Periodical Ebook"}


@dataclass(frozen=True)
class Formats:
    primary: frozenset[str]
    secondary: frozenset[str]
    ancillary: frozenset[str]

    @property
    def allowed(self) -> frozenset[str]:
        return self.primary | self.secondary | self.ancillary


def _formats(primary: str, secondary: str, ancillary: str) -> Formats:
    return Formats(frozenset(primary.split()), frozenset(secondary.split()), frozenset(ancillary.split()))


MEDIA_TYPE_FORMATS: dict[int, Formats] = {
    1: _formats("m4b mp3 m4a", "pdf", "nfo jpg jpeg cue gif png"),
    2: _formats("pdf epub djvu", "mp3 pgn ppt pptx", "ai jpg jpeg blend ncx odt docx xls xlsx psd css htm html gif png"),
    5: _formats("cbz cbr pdf epub", "", "jpg jpeg gif png"),
    6: _formats("cbz cbr pdf", "", "jpg jpeg gif png"),
    7: _formats("cbz cbr pdf epub", "pgn", "jpg jpeg ncx gif png"),
}


@dataclass(frozen=True)
class Category:
    id: int
    name: str
    main_types: frozenset[int]
    media_types: frozenset[int]
    required: frozenset[int] = frozenset()
    excluded: frozenset[int] = frozenset()


def _cat(cid: int, name: str, main: Iterable[int], media: Iterable[int], required: Iterable[int] = (), excluded: Iterable[int] = ()) -> Category:
    return Category(cid, name, frozenset(main), frozenset(media), frozenset(required), frozenset(excluded))


_ALL = (1, 2, 4, 5, 6, 7, 8)
_LITERARY_FICTION_EXCLUDES = (1, 2, 3, 5, 9, 10, 13, 17, 19, 20, 28, 29, 34, 38, 40, 41, 42, 43, 45, 49, 51, 53, 54, 56, 58, 59, 60, 62)

CATEGORIES: dict[int, Category] = {
    c.id: c
    for c in (
        _cat(48, "Accompanying music", (2,), (3,)),
        _cat(1, "Action/Adventure", (1, 2), _ALL),
        _cat(2, "Art/Photography", (1, 2), _ALL),
        _cat(3, "Biographical", (1, 2), _ALL),
        _cat(4, "Business/Money", (2,), _ALL),
        _cat(5, "Comedy", (1, 2), (1, 2, 4, 5, 6), excluded=(20,)),
        _cat(6, "Complete Editions - Music", (2,), (3,)),
        _cat(7, "Computer/Internet", (2,), _ALL),
        _cat(59, "Contemporary Fiction", (1,), (1, 2, 4, 5, 6)),
        _cat(8, "Crafts", (2,), (1, 2, 4, 6, 7, 8), excluded=(22,)),
        _cat(9, "Crime", (1, 2), _ALL),
        _cat(10, "Dramatization/Full Cast", (1, 2), (1, 4)),
        _cat(11, "Education/Textbook", (2,), (1, 2, 5, 6)),
        _cat(26, "Erotica/Sexual Content", (1, 2), _ALL, excluded=(23,)),
        _cat(12, "Factual News/Current Events", (2,), _ALL),
        _cat(13, "Fantasy", (1,), _ALL),
        _cat(14, "Food/Wine", (2,), _ALL),
        _cat(15, "Guitar/Bass Tabs", (2,), (3,)),
        _cat(16, "Health/Fitness/Diet", (2,), (1, 2, 4, 6, 7, 8)),
        _cat(17, "Historical", (1, 2), _ALL),
        _cat(18, "Home/Garden", (2,), (1, 2, 4, 7, 8)),
        _cat(19, "Horror", (1,), _ALL),
        _cat(20, "Humor", (1, 2), (1, 2, 5, 6, 7, 8), excluded=(5,)),
        _cat(21, "Individual Sheet", (2,), (3,)),
        _cat(22, "Instructional", (2,), (1, 2, 3, 4, 5, 6, 7, 8)),
        _cat(23, "Juvenile", (1, 2), _ALL, excluded=(26, 55)),
        _cat(24, "Language", (2,), (1, 2, 5, 6, 7, 8)),
        _cat(25, "LGBTQIA+", (1, 2), _ALL),
        _cat(28, "Literary Classics", (1, 2), (1, 2, 4, 5, 6)),
        _cat(57, "Literary Fiction", (1,), (1, 2, 4, 5, 6), excluded=_LITERARY_FICTION_EXCLUDES),
        _cat(29, "LitRPG", (1,), (1, 2, 5, 6, 7, 8), excluded=(43,)),
        _cat(30, "Math", (2,), (1, 2, 4, 7, 8)),
        _cat(31, "Medicine/Psychology", (2,), (1, 2, 4, 7, 8)),
        _cat(63, "Military/War", (1, 2), _ALL),
        _cat(32, "Music", (2,), _ALL),
        _cat(33, "Music Book", (2,), (3,)),
        _cat(34, "Mystery", (1,), _ALL),
        _cat(35, "Nature", (1, 2), _ALL),
        _cat(61, "Occult / Metaphysical Practices", (2,), (1, 2, 7, 8)),
        _cat(36, "Paranormal", (1, 2), _ALL),
        _cat(37, "Philosophy", (1, 2), (1, 2, 5, 6, 7, 8)),
        _cat(60, "Plays/Drama", (1, 2), (1, 2, 4, 5, 6)),
        _cat(38, "Poetry", (1, 2), _ALL),
        _cat(39, "Politics/Sociology", (1, 2), _ALL),
        _cat(58, "Progression Fantasy", (1,), (1, 2, 5, 6), required=(13,)),
        _cat(40, "Reference", (1, 2), (1, 2, 7, 8)),
        _cat(41, "Religion/Spirituality", (1, 2), _ALL),
        _cat(42, "Romance", (1, 2), _ALL),
        _cat(43, "RPG", (1,), (2, 7, 8), excluded=(29,)),
        _cat(44, "Science", (2,), _ALL),
        _cat(45, "Science Fiction", (1,), _ALL),
        _cat(46, "Self-Help", (2,), (1, 2, 4, 6, 7, 8)),
        _cat(47, "Sheet Collection", (2,), (3,)),
        _cat(62, "Slice of Life", (1,), (1, 2, 5, 6)),
        _cat(49, "Sports/Hobbies", (1, 2), _ALL),
        _cat(56, "Superheroes", (1,), _ALL),
        _cat(50, "Technology", (2,), _ALL),
        _cat(51, "Thriller/Suspense", (1,), (1, 2, 4, 5, 6)),
        _cat(52, "Travel", (1, 2), _ALL),
        _cat(53, "Urban Fantasy", (1,), _ALL, required=(13,)),
        _cat(54, "Western", (1,), (1, 2, 4, 5, 6)),
        _cat(55, "Young Adult", (1, 2), _ALL, excluded=(23,)),
    )
}

LANGUAGES: dict[int, str] = {
    1: "English",
    2: "Chinese",
    3: "Gujarati",
    4: "Spanish",
    5: "Kannada",
    6: "Burmese",
    7: "Thai",
    8: "Hindi",
    9: "Marathi",
    10: "Telugu",
    11: "Tamil",
    12: "Javanese",
    13: "Vietnamese",
    14: "Punjabi",
    15: "Urdu",
    16: "Russian",
    17: "Afrikaans",
    18: "Bulgarian",
    19: "Catalan",
    20: "Czech",
    21: "Danish",
    22: "Dutch",
    23: "Finnish",
    24: "Scottish Gaelic",
    25: "Ukrainian",
    26: "Greek",
    27: "Hebrew",
    28: "Hungarian",
    29: "Tagalog",
    30: "Romanian",
    31: "Serbian",
    32: "Arabic",
    33: "Malay",
    34: "Portuguese",
    35: "Bengali",
    36: "French",
    37: "German",
    38: "Japanese",
    39: "Farsi",
    40: "Swedish",
    41: "Korean",
    42: "Turkish",
    43: "Italian",
    44: "Cantonese",
    45: "Polish",
    46: "Latin",
    47: "Other",
    48: "Norwegian",
    49: "Croatian",
    50: "Lithuanian",
    51: "Bosnian",
    52: "Brazilian Portuguese",
    53: "Indonesian",
    54: "Slovenian",
    55: "Castilian Spanish",
    56: "Irish",
    57: "Manx",
    58: "Malayalam",
    59: "Greek, Ancient",
    60: "Sanskrit",
    61: "Estonian",
    62: "Latvian",
    63: "Icelandic",
    64: "Albanian",
    65: "Welsh",
}

# Names that MyAnonamouse splits into variants the release metadata cannot tell
# apart (European or Brazilian Portuguese, Latin American or Castilian Spanish,
# Mandarin or Cantonese): the user always picks one of these.
AMBIGUOUS_LANGUAGES = frozenset({"Portuguese", "Spanish", "Chinese"})

FLAGS: dict[str, str] = {
    "cLang": "Crude Language",
    "vio": "Violence",
    "sSex": "Some Explicit Sexual Content",
    "eSex": "Explicit Sexual Content",
    "abridged": "Abridged",
    "lgbt": "LGBTQ+ themed content",
}

# Rule 10.2: these are refused outright.
FORBIDDEN_AUTHORS = (
    "J.R.R. Tolkien",
    "Anne Perry",
    "Simon Scarrow",
    "Sara Gruen",
    "Joan Elliott",
    "Alan Dart",
    "Chris Mead",
    "Noah K Sturdevant",
    "Benedict Brown",
    "Erika T Wurth",
    "Randolph Lalonde",
    "Andrea Sfiligoi",
    "Ana-Maria Babanica",
)
# Rule 10.2 entries that only cover part of an author's work; the user must say
# the upload is not covered.
RESTRICTED_AUTHORS = {
    "J. D. Salinger": "unpublished works of J. D. Salinger are forbidden",
    "Paul Moore": "works by Paul Moore & Gavin Jones are forbidden",
    "Gavin Jones": "works by Paul Moore & Gavin Jones are forbidden",
}
# Rule 10.3.
FORBIDDEN_TITLES = ("Four Against Darkness",)

_PLACEHOLDER_NAMES = frozenset({"various", "various authors", "unknown", "unknown author", "anonymous", "n/a", "none"})
_HONORIFICS = re.compile(r"(?:^|\s)(?:prof\.?|professor|dr\.|ph\.?\s?d\.?|m\.d\.|sir|dame|rev\.|reverend)(?=\s|$|,)", re.IGNORECASE)
_SUFFIX_COMMA = re.compile(r",\s*(?:jr|sr|ii|iii|iv|v)\.?$", re.IGNORECASE)
# "JK Rowling" or "J.K. Rowling": two initials not separated by a space.
_JOINED_INITIALS = re.compile(r"^(?:[A-Z]\.?[A-Z]\.?)(?=\s)")
_SERIES_WORD = re.compile(r"\bseries\b", re.IGNORECASE)
_SERIES_NUMBER = re.compile(r"(?:#\s*\d+|\b(?:book|vol(?:ume)?\.?|part|no\.?)\s*\d+|,\s*\d+)\s*$", re.IGNORECASE)
_TITLE_EXTRAS = re.compile(
    r"\b(?:epub|mobi|azw3|pdf|djvu|m4b|m4a|mp3|flac|cbz|cbr|\d+\s?kbps|unabridged|abridged|retail|requested|request)\b",
    re.IGNORECASE,
)


def name_key(name: str) -> str:
    """Compare names by their letters only, so "J. R. R. Tolkien" matches "J.R.R. Tolkien"."""
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def person_errors(name: str) -> list[str]:
    """Why a single author or narrator entry breaks rule 6.2."""
    value = name.strip()
    errors: list[str] = []
    if not value:
        return ["the name is empty"]
    if value.casefold() in _PLACEHOLDER_NAMES:
        errors.append('entries such as "Various", "Unknown" or "Anonymous" are not allowed')
    letters = [c for c in value if c.isalpha()]
    if letters and (value == value.upper() or value == value.lower()) and any(c.isupper() != c.islower() for c in letters):
        errors.append("the name must not be all upper- or lower-case")
    if _SUFFIX_COMMA.search(value):
        errors.append('no comma before a suffix such as "Jr"')
    elif "," in value:
        errors.append('use "First name Last name" with one person per entry (no commas)')
    if _HONORIFICS.search(value):
        errors.append('honorifics and credentials such as "Professor" or "Ph.D." are not allowed')
    if _JOINED_INITIALS.match(value):
        errors.append('separate two initials with a space ("X X", not "XX")')
    return errors


def series_errors(name: str) -> list[str]:
    value = name.strip()
    errors: list[str] = []
    if _SERIES_WORD.search(value):
        errors.append('the series name must not include the word "series"')
    if _SERIES_NUMBER.search(value):
        errors.append("the series name must not include a book number (use the number field)")
    return errors


def title_errors(title: str) -> list[str]:
    value = title.strip()
    errors: list[str] = []
    if not value:
        return ["the title is mandatory"]
    if match := _TITLE_EXTRAS.search(value):
        errors.append(f'"{match.group(0)}" belongs in Tags, a flag or another field, not in the title')
    return errors


def forbidden_author(names: Iterable[str]) -> str | None:
    keys = {name_key(name) for name in names}
    for author in FORBIDDEN_AUTHORS:
        if name_key(author) in keys:
            return author
    return None


def restricted_authors(names: Iterable[str]) -> dict[str, str]:
    keys = {name_key(name) for name in names}
    return {author: reason for author, reason in RESTRICTED_AUTHORS.items() if name_key(author) in keys}


def forbidden_title(title: str) -> str | None:
    key = name_key(title)
    return next((item for item in FORBIDDEN_TITLES if name_key(item) in key), None)


def file_extension(path: str) -> str:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[1].lower() if "." in name.strip(".") else ""


def format_errors(media_type: int, files: Iterable[str]) -> list[str]:
    """Files that MyAnonamouse does not allow in this media type (rules 6.5 and 8.2)."""
    formats = MEDIA_TYPE_FORMATS[media_type]
    paths = list(files)
    errors: list[str] = []
    bad = sorted({file_extension(path) or "(no extension)" for path in paths if file_extension(path) not in formats.allowed})
    if bad:
        errors.append(f"{MEDIA_TYPES[media_type]} torrents may not contain: {', '.join(bad)}")
    if not any(file_extension(path) in formats.primary for path in paths):
        errors.append(f"{MEDIA_TYPES[media_type]} torrents need at least one {', '.join(sorted(formats.primary))} file")
    return errors


def categories_for(main_type: int, media_type: int) -> list[Category]:
    return sorted(
        (c for c in CATEGORIES.values() if main_type in c.main_types and media_type in c.media_types),
        key=lambda c: c.name.casefold(),
    )


def category_errors(selected: Iterable[int], main_type: int, media_type: int) -> list[str]:
    chosen = list(dict.fromkeys(selected))
    if not chosen:
        return ["choose at least one category"]
    allowed = {c.id for c in categories_for(main_type, media_type)}
    errors = [f"{cid} is not a {MAIN_TYPES[main_type]} {MEDIA_TYPES[media_type]} category" for cid in chosen if cid not in allowed]
    if errors:
        return errors
    picked = set(chosen)
    for cid in chosen:
        category = CATEGORIES[cid]
        errors.extend(f'"{category.name}" also needs "{CATEGORIES[missing].name}"' for missing in sorted(category.required - picked))
        # A pair that excludes each other both ways is reported once.
        errors.extend(
            f'"{category.name}" cannot be combined with "{CATEGORIES[clash].name}"'
            for clash in sorted(category.excluded & picked)
            if clash > cid or cid not in CATEGORIES[clash].excluded
        )
    return errors


def default_media_type(*, audiobook: bool, comic: bool, manga: bool, periodical: bool) -> int:
    if audiobook:
        return 1
    if manga:
        return 5
    if comic:
        return 6
    if periodical:
        return 7
    return 2


def default_language(book_language: str) -> int | None:
    """The MyAnonamouse language with exactly this name, unless the site splits it into variants."""
    value = book_language.strip().casefold()
    if not value:
        return None
    matches = [lid for lid, name in LANGUAGES.items() if name.casefold() == value]
    if len(matches) != 1 or LANGUAGES[matches[0]] in AMBIGUOUS_LANGUAGES:
        return None
    return matches[0]


def fast_fillout(
    *,
    title: str,
    authors: list[str],
    main_type: int,
    media_type: int,
    categories: list[int],
    language: int,
    tags: str,
    description: str,
    flags: list[str],
    narrators: list[str] | None = None,
    series: list[dict[str, str]] | None = None,
    subtitle: str = "",
    isbn: str = "",
    thumbnail: str = "",
    media_info: str = "",
) -> dict[str, object]:
    """The JSON fast fillout object, leaving out fields that have no value.

    Field names follow https://www.myanonamouse.net/api/object.php/1/JSON+fast+fillout.
    """
    data: dict[str, object] = {
        "title": title,
        "subtitle": subtitle,
        "authors": authors,
        "narrators": narrators or [],
        "series": series or [],
        "main_cat": main_type,
        "mediaType": media_type,
        "categories": categories,
        "language": language,
        "isbn": isbn,
        "tags": tags,
        "description": description,
        "flags": flags,
        "thumbnail": thumbnail,
        "mediaInfo": media_info,
    }
    return {key: value for key, value in data.items() if value not in ("", [], None)}
