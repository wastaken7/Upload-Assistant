# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""MyAnonamouse upload rules and form values, kept offline.

MyAnonamouse has no upload API, and its rules forbid automating anything that
is not listed in its API documentation. Upload Assistant therefore never sends
the upload form: it writes the site's documented "JSON fast fillout" object
for the user to paste into the upload page and submit by hand.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import cast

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


# ------------------------------------------------------------------ detection
# What the release metadata can fill in. Every detected value is shown in the
# Web UI preview (and in the saved JSON) for the user to change; values that
# cannot be detected are asked at upload time.

# Language names from the release metadata that are not MyAnonamouse names.
LANGUAGE_ALIASES: dict[str, int] = {
    "portuguese (brazil)": 52,
    "brazilian portuguese": 52,
    "portuguese (portugal)": 34,
    "european portuguese": 34,
    "spanish (spain)": 55,
    "castilian": 55,
    "cantonese": 44,
    "chinese (cantonese)": 44,
    "yue chinese": 44,
    "modern greek": 26,
    "greek (modern)": 26,
    "ancient greek": 59,
    "persian": 39,
    "filipino": 29,
    "gaelic": 24,
    "norwegian bokmål": 48,
    "norwegian nynorsk": 48,
}

# Genre and keyword words that point to a category, most specific first: a
# matched phrase is removed before shorter ones are tried, so "science fiction"
# is not also read as "science". Portuguese words are the keywords made from
# Audible Brazil's genre tags (src/genre_map.py).
_GENRE_PATTERNS: tuple[tuple[str, int], ...] = (
    (r"urban fantasy", 53),
    (r"progression fantasy|cultivation", 58),
    (r"science[ -]fiction|sci[ -]?fi|space opera|dystopian|cyberpunk|ficção científica|distopia", 45),
    (r"literary fiction|ficção literária", 57),
    (r"contemporary fiction|contemporary|contemporâneo|contemporânea", 59),
    (r"slice of life", 62),
    (r"young adult|teen(?:s|agers?)?|jovens adultos|adolescentes", 55),
    (r"self[ -]help|personal development|personal growth|autoajuda|desenvolvimento pessoal", 46),
    (r"true crime|crimes reais|crimes?", 9),
    (r"current events|journalism|atualidades|jornalismo", 12),
    (r"full[ -]cast|dramati[sz]ations?|audio performances?|radio dramas?", 10),
    (r"literary classics|classics?|clássicos?", 28),
    (r"litrpg|gamelit", 29),
    (r"rpg|role[ -]playing games?", 43),
    (r"superheroe?s?", 56),
    (r"lgbt\w*|gay|lesbian|queer", 25),
    (r"erotica|erotic|erótica|erótico|erotismo", 26),
    (r"juvenile|children'?s?|kids|infantis|infantil", 23),
    (r"biograph(?:y|ies|ical)|autobiograph(?:y|ies)|memoirs?|biografias?|autobiografias?|memórias", 3),
    (r"business|money|finance|economics|investing|entrepreneurship|negócios|carreiras|dinheiro|finanças|economia|investimentos|empreendedorismo", 4),
    (r"computers?|internet|programming|software|ciência da computação|computadores|programação", 7),
    (r"crafts?|artesanatos?", 8),
    (r"education|textbooks?|educação|didáticos?", 11),
    (r"cooking|cookbooks?|food|wine|culinária|gastronomia|comida|vinhos?", 14),
    (r"health|fitness|diet|nutrition|saúde|bem-estar|dietas?|nutrição", 16),
    (r"histor(?:y|ical)|história|histórica|histórico", 17),
    (r"gardening|home & garden|home and garden|jardinagem|jardim", 18),
    (r"horror|terror", 19),
    (r"humou?r", 20),
    (r"comedy|comédia", 5),
    (r"language learning|linguistics|languages?|aprendizagem de línguas|idiomas|linguística", 24),
    (r"mathematics|math|matemática", 30),
    (r"medicine|medical|psychology|medicina|psicologia", 31),
    (r"military|war|militar|guerras?", 63),
    (r"music|música", 32),
    (r"myster(?:y|ies)|detective|mistérios?|detetives?", 34),
    (r"nature|animals|environment|natureza|animais|meio ambiente", 35),
    (r"occult|metaphysical|esoteric|ocultismo|esoterismo|metafísica", 61),
    (r"paranormal|supernatural|sobrenatural", 36),
    (r"philosophy|filosofia", 37),
    (r"plays|drama|teatro|dramaturgia", 60),
    (r"poetry|poesia|poemas", 38),
    (r"politics|political|sociology|política|sociologia|ciências sociais", 39),
    (r"reference", 40),
    (r"religions?|religious|spirituality|christian\w*|religião|religiões|espiritualidade|cristianismo|budismo|islã|judaísmo|espiritismo", 41),
    (r"romance|romantic", 42),
    (r"science|ciências?", 44),
    (r"sports?|hobbies|esportes?|passatempos", 49),
    (r"technology|tecnologia|engenharia", 50),
    (r"thrillers?|suspenses?", 51),
    (r"travel|viagens?|turismo", 52),
    (r"westerns?|faroeste", 54),
    (r"fantasy|fantasia", 13),
    (r"action|adventure|ação|aventuras?", 1),
    (r"art|photography|artes?|fotografia", 2),
)
_GENRE_REGEX = tuple((re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE), cid) for pattern, cid in _GENRE_PATTERNS)
_NONFICTION = re.compile(r"\bnon[ -]?fiction\b|\bnão[ -]?ficção\b", re.IGNORECASE)
_FICTION = re.compile(r"\bfiction\b|\bficção\b", re.IGNORECASE)
# Categories that only exist for one main type say which one the book is.
# Biographies are listed under both, but are nearly always nonfiction.
_NONFICTION_HINTS = frozenset({3})
# Audible Brazil keywords whose MAM category takes both main types, but which
# the store only files on one side: its novels are "Romance" or "Contos", and
# its "História" and "Religião" hold no fiction ("Ficção Histórica" does).
_PT_MAIN_TYPE_WORDS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(?:romance|contos|antologias|contos de fadas)\b", re.IGNORECASE), 1),
    (
        re.compile(
            r"\b(?:história|religião|espiritualidade|cristianismo|política|ciências sociais|relacionamentos|crimes reais|ensaios)\b",
            re.IGNORECASE,
        ),
        2,
    ),
)

# Audible store genres, by name in English and Portuguese, that say whether a
# book is fiction. A category path is read from its most specific known name
# up, so "Literature & Fiction > Literary History & Criticism" is nonfiction
# and "Children's Audiobooks > Biographies" is too. Names are compared without
# case or accents. Store ids are not used: they differ per marketplace.
_AUDIBLE_FICTION = (
    "Literature & Fiction",
    "Science Fiction & Fantasy",
    "Mystery, Thriller & Suspense",
    "Romance",
    "Erotica",
    "Science Fiction",
    "Fantasy",
    "Mystery",
    "Mysteries & Detective Stories",
    "Thriller & Suspense",
    "Action & Adventure",
    "Fairy Tales, Folk Tales & Myths",
    "Horror",
    "Genre Fiction",
    "Historical Fiction",
    "Literary Fiction",
    "Anthologies & Short Stories",
    "Classics",
    "Literatura e Ficção",
    "Ficção Científica e Fantasia",
    "Mistério, Intriga e Suspense",
    "Erótica",
    "Ficção Científica",
    "Fantasia",
    "Mistério",
    "Thriller e Suspenses",
    "Ação e Aventura",
    "Contos de Fadas, Contos Folclóricos e Mitos",
    "Terror",
    "Gênero Ficção",
    "Ficção Histórica",
    "Ficção Literária",
    "Antologias e Contos",
    "Clássicos",
)
_AUDIBLE_NONFICTION = (
    "Biographies & Memoirs",
    "Biographies",
    "History",
    "Business & Careers",
    "Health & Wellness",
    "Politics & Social Sciences",
    "Science & Engineering",
    "Science & Technology",
    "Religion & Spirituality",
    "Relationships, Parenting & Personal Development",
    "Money & Finance",
    "Computers & Technology",
    "Education & Learning",
    "Home & Garden",
    "Sports & Outdoors",
    "Travel & Tourism",
    "Arts & Entertainment",
    "Literary History & Criticism",
    "Essays",
    "True Crime",
    "Biografias e Memórias",
    "Biografias",
    "História",
    "Negócios e Carreiras",
    "Saúde e Bem-Estar",
    "Política e Ciências Sociais",
    "Ciências e Engenharia",
    "Ciência e Tecnologia",
    "Religião e Espiritualidade",
    "Relacionamentos, Criação de Filhos e Desenvolvimento Pessoal",
    "Dinheiro e Finanças",
    "Computadores e Tecnologia",
    "Educação e Aprendizagem",
    "Casa e Jardim",
    "Esportes e Atividades ao Ar Livre",
    "Viagens e Turismo",
    "Viagem e Turismo",
    "Artes e Entretenimento",
    "História e Crítica Literária",
    "Ensaios",
    "Crimes Reais",
)
MAX_DETECTED_CATEGORIES = 4
_NAME_SUFFIX = re.compile(r"^(?:jr|sr|ii|iii|iv|v)\.?$", re.IGNORECASE)


def genre_categories(genres: Iterable[str]) -> list[int]:
    """Category ids named by the release's genres and keywords, in the order found."""
    found: list[int] = []
    for genre in genres:
        text = str(genre)
        for regex, cid in _GENRE_REGEX:
            if regex.search(text):
                text = regex.sub(" ", text)
                if cid not in found:
                    found.append(cid)
    return found


def _plain(text: str) -> str:
    """Lowercase text without accents, for comparing store genre names."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)).casefold().strip()


_AUDIBLE_MAIN_TYPES: dict[str, int] = {**{_plain(name): 1 for name in _AUDIBLE_FICTION}, **{_plain(name): 2 for name in _AUDIBLE_NONFICTION}}


def audible_main_type(categories: Iterable[Iterable[str]]) -> int | None:
    """Fiction (1) or Nonfiction (2) from Audible's category paths; None when they do not say or tie.

    Each path votes with its most specific known name; the side with more votes wins.
    """
    fiction = nonfiction = 0
    for path in categories:
        for name in reversed(list(path)):
            vote = _AUDIBLE_MAIN_TYPES.get(_plain(str(name)))
            if vote:
                fiction += vote == 1
                nonfiction += vote == 2
                break
    if fiction == nonfiction:
        return None
    return 1 if fiction > nonfiction else 2


def detect_main_type(genres: Iterable[str]) -> int | None:
    """Fiction (1) or Nonfiction (2) from the genres; None when they do not say or disagree."""
    items = [str(genre) for genre in genres]
    fiction = nonfiction = 0
    for item in items:
        if _NONFICTION.search(item):
            nonfiction += 1
        elif _FICTION.search(item):
            fiction += 1
        for regex, main_type in _PT_MAIN_TYPE_WORDS:
            if regex.search(item):
                fiction += main_type == 1
                nonfiction += main_type == 2
    for cid in genre_categories(items):
        main_types = CATEGORIES[cid].main_types
        if main_types == frozenset({1}):
            fiction += 1
        elif main_types == frozenset({2}) or cid in _NONFICTION_HINTS:
            nonfiction += 1
    if fiction == nonfiction:
        return None
    return 1 if fiction > nonfiction else 2


def detect_categories(genres: Iterable[str], main_type: int, media_type: int) -> list[int]:
    """Up to MAX_DETECTED_CATEGORIES categories that are valid together for this main and media type."""
    allowed = {c.id for c in categories_for(main_type, media_type)}
    chosen: list[int] = []
    for cid in genre_categories(genres):
        if cid not in allowed or len(chosen) >= MAX_DETECTED_CATEGORIES:
            continue
        candidate = [*chosen, *sorted(CATEGORIES[cid].required - set(chosen)), cid]
        if all(r in allowed for r in CATEGORIES[cid].required) and not category_errors(candidate, main_type, media_type):
            chosen = candidate
    return chosen


# Languages that MyAnonamouse splits into variants, by the base name the release metadata gives.
LANGUAGE_VARIANTS: dict[str, tuple[int, ...]] = {"portuguese": (34, 52), "spanish": (4, 55), "chinese": (2, 44)}
# "Base (Region)" names: the variant for a region, and for any other region (None when unknown).
_REGION_VARIANTS: dict[str, tuple[dict[str, int], int | None]] = {
    "portuguese": ({"brazil": 52}, 34),
    "spanish": ({"spain": 55}, 4),
    "chinese": ({"cantonese": 44, "hong kong": 44}, None),
}
# The Audible store a book came from tells the variant apart.
AUDIBLE_STORE_VARIANTS: dict[str, int] = {"audible.com.br": 52, "audible.es": 55}
_REGION_NAME = re.compile(r"^(?P<base>[^()]+?)\s*\((?P<region>[^()]+)\)$")


def _base_language(value: str) -> str:
    match = _REGION_NAME.match(value.strip())
    return (match.group("base") if match else value).strip().casefold()


def language_variants(book_language: str) -> tuple[int, ...]:
    """The MyAnonamouse variants of an ambiguous language, or () when it is not one."""
    return LANGUAGE_VARIANTS.get(_base_language(book_language), ())


def language_id(value: str | int) -> int | None:
    """A MyAnonamouse language from its id or exact name."""
    text = str(value).strip()
    if text.isdigit():
        return int(text) if int(text) in LANGUAGES else None
    return next((lid for lid, name in LANGUAGES.items() if name.casefold() == text.casefold()), None)


def detect_language(book_language: str, iso: str = "", *, store: str = "", preferred: Iterable[int] = ()) -> int | None:
    """The MyAnonamouse language for the release's language, unless it is ambiguous.

    ``store`` is the Audible store host the book came from, and ``preferred``
    the variants the user set in the config; both only pick between the
    variants of the release's own language.
    """
    value = book_language.strip().casefold()
    if value in LANGUAGE_ALIASES:
        return LANGUAGE_ALIASES[value]
    region = iso.strip().replace("_", "-").casefold()
    if region in ("pt-br",):
        return 52
    if region in ("pt-pt",):
        return 34
    if region in ("es-es",):
        return 55
    if match := _REGION_NAME.match(value):
        regions, other = _REGION_VARIANTS.get(match.group("base").strip(), ({}, None))
        if (found := regions.get(match.group("region").strip(), other)) is not None:
            return found
    if (found := default_language(book_language)) is not None:
        return found
    variants = language_variants(book_language)
    host = store.strip().casefold().removeprefix("www.")
    if AUDIBLE_STORE_VARIANTS.get(host) in variants:
        return AUDIBLE_STORE_VARIANTS[host]
    return next((lid for lid in preferred if lid in variants), None)


def split_subtitle(title: str) -> tuple[str, str]:
    """ "Title: Subtitle" as the separate title and subtitle the form asks for."""
    head, sep, tail = title.partition(": ")
    if sep and head.strip() and tail.strip():
        return head.strip(), tail.strip()
    return title.strip(), ""


def split_people(value: str) -> list[str]:
    """People from a comma or semicolon separated list; a "Jr" suffix stays with its name."""
    people: list[str] = []
    for part in re.split(r"[;,]", value):
        name = part.strip()
        if not name:
            continue
        if people and _NAME_SUFFIX.match(name):
            people[-1] = f"{people[-1]} {name}"
        elif name.casefold() not in (person.casefold() for person in people):
            people.append(name)
    return people


def parse_categories(value: str | Iterable[str], main_type: int, media_type: int) -> list[int] | str:
    """Category ids from ids or names; an error message for anything else."""
    parts = [part.strip() for part in value.split(",")] if isinstance(value, str) else [str(part).strip() for part in value]
    by_name = {c.name.casefold(): c.id for c in categories_for(main_type, media_type)}
    ids: list[int] = []
    for part in filter(None, parts):
        if part.isdigit():
            cid = int(part)
        elif part.casefold() in by_name:
            cid = by_name[part.casefold()]
        else:
            return f"'{part}' is not a {MAIN_TYPES.get(main_type, '')} {MEDIA_TYPES.get(media_type, '')} category id or name"
        if cid not in ids:
            ids.append(cid)
    return ids


def category_names(ids: Iterable[int]) -> str:
    return ", ".join(CATEGORIES[cid].name if cid in CATEGORIES else str(cid) for cid in ids)


def default_tags(genres: Iterable[str], categories: Iterable[int], limit: int = 250) -> str:
    """Tags from the release's genres and keywords, or the category names when it has none."""
    tags: list[str] = []
    for genre in genres:
        for part in re.split(r"[;,/|]", str(genre)):
            tag = " ".join(part.split())
            if tag and tag.casefold() not in (t.casefold() for t in tags) and tag.casefold() not in ("fiction", "nonfiction", "non-fiction", "general"):
                tags.append(tag[:1].upper() + tag[1:])
    if not tags:
        tags = [CATEGORIES[cid].name for cid in categories if cid in CATEGORIES]
    text = ""
    for tag in tags:
        joined = f"{text}, {tag}" if text else tag
        if len(joined) > limit:
            break
        text = joined
    return text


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


# ---------------------------------------------------------------- duplicate search
# The "Torrent Search (JSON)" endpoint is on the site's list of what may be automated.
# Its main categories differ from the upload form's media types.
SEARCH_MAIN_CATS: dict[int, str] = {13: "AudioBooks", 14: "E-Books", 15: "Musicology", 16: "Radio"}
MAX_SEARCHES = 5
SEARCH_PAUSE_SECONDS = 3.0
# Characters the site's text search may treat as operators, and "_", which file names use for spaces.
_SEARCH_OPERATORS = re.compile(r"""[-|!@()~"/^$=:;,.?*&+\[\]{}<>#'_]""")


@dataclass(frozen=True)
class SearchQuery:
    text: str
    fields: tuple[str, ...]
    why: str

    def payload(self, perpage: int = 100) -> dict[str, object]:
        return {
            "tor": {
                "text": self.text,
                "srchIn": list(self.fields),
                "searchType": "all",
                "searchIn": "torrents",
                "cat": ["0"],
                "sortType": "default",
                "startNumber": "0",
            },
            "perpage": perpage,
            "isbn": "",
        }


@dataclass(frozen=True)
class Candidate:
    id: int
    title: str
    authors: tuple[str, ...]
    narrators: tuple[str, ...]
    series: tuple[str, ...]
    main_cat: int
    category: str
    filetypes: tuple[str, ...]
    language: str
    vip: bool
    added: str
    size: int
    isbn: str
    score: int = 0
    reasons: tuple[str, ...] = ()

    @property
    def link(self) -> str:
        return f"https://www.myanonamouse.net/t/{self.id}"

    @property
    def main_cat_name(self) -> str:
        return SEARCH_MAIN_CATS.get(self.main_cat, str(self.main_cat))


def search_text(value: str) -> str:
    """Text without the search's operator characters, so a title searches as plain words."""
    return " ".join(_SEARCH_OPERATORS.sub(" ", value).split())


def main_title(title: str) -> str:
    """The title before a subtitle separator (":" or " - ")."""
    return re.split(r":|\s-\s", title, maxsplit=1)[0].strip() or title.strip()


def build_queries(*, title: str, authors: list[str], series: str = "", file_stem: str = "") -> list[SearchQuery]:
    """Up to MAX_SEARCHES different searches, most specific first."""
    short = search_text(main_title(title))
    full = search_text(title)
    author = search_text(authors[0]) if authors else ""
    queries: list[SearchQuery] = []
    if short and author:
        queries.append(SearchQuery(f"{short} {author}", ("title", "author"), "title and author"))
    if short:
        queries.append(SearchQuery(short, ("title",), "title"))
    if full and full.casefold() != short.casefold():
        queries.append(SearchQuery(full, ("title",), "full title with subtitle"))
    if series and author:
        queries.append(SearchQuery(f"{search_text(series)} {author}", ("series", "author"), "series and author"))
    if stem := search_text(file_stem):
        queries.append(SearchQuery(stem, ("filenames",), "file name"))
    if author:
        queries.append(SearchQuery(author, ("author",), "other titles by the author"))
    unique: list[SearchQuery] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for query in queries:
        key = (query.text.casefold(), query.fields)
        if key not in seen:
            seen.add(key)
            unique.append(query)
    return unique[:MAX_SEARCHES]


def _json_names(value: object) -> tuple[str, ...]:
    """Names from the site's id:name JSON strings; series values are [name, number]."""
    data: object = value
    if isinstance(value, str):
        try:
            data = json.loads(value) if value.strip() else {}
        except ValueError:
            return ()
    if not isinstance(data, dict):
        return ()
    names: list[str] = []
    for item in cast(dict[object, object], data).values():
        if isinstance(item, list) and item:
            parts = cast(list[object], item)
            name = str(parts[0])
            number = str(parts[1]) if len(parts) > 1 and parts[1] else ""
            names.append(f"{name} #{number}" if number else name)
        elif item:
            names.append(str(item))
    return tuple(html.unescape(name).strip() for name in names)


def _int(value: object) -> int:
    try:
        return int(str(value or 0))
    except ValueError:
        return 0


def parse_candidate(item: dict[str, object]) -> Candidate | None:
    tid = _int(item.get("id"))
    if not tid:
        return None
    filetypes = str(item.get("filetypes") or item.get("filetype") or "")
    return Candidate(
        id=tid,
        title=html.unescape(str(item.get("title") or item.get("name") or "")).strip(),
        authors=_json_names(item.get("author_info")),
        narrators=_json_names(item.get("narrator_info")),
        series=_json_names(item.get("series_info")),
        main_cat=_int(item.get("main_cat")),
        category=html.unescape(str(item.get("catname") or "")),
        filetypes=tuple(sorted({part.lower() for part in filetypes.split() if part})),
        language=str(item.get("lang_code") or ""),
        vip=str(item.get("vip") or "0").strip().lower() not in ("0", "false", ""),
        added=str(item.get("added") or ""),
        size=_int(item.get("size")),
        isbn=re.sub(r"[^0-9X]", "", str(item.get("isbn") or "").upper()),
    )


def _words(value: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").casefold()
    return re.findall(r"[a-z0-9]+", folded)


def title_similarity(a: str, b: str) -> float:
    """0..1 similarity of two main titles, ignoring case, accents and punctuation."""
    left = " ".join(_words(main_title(a)))
    right = " ".join(_words(main_title(b)))
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    ratio = SequenceMatcher(None, left, right).ratio()
    # A title of 3+ words found whole inside the other ("Dune" in "Dune Messiah" is not enough).
    shorter, longer = sorted((left, right), key=len)
    if len(shorter.split()) >= 3 and f" {shorter} " in f" {longer} ":
        ratio = max(ratio, 0.9)
    return ratio


def score_candidate(candidate: Candidate, *, title: str, authors: list[str], isbn: str = "", audiobook: bool) -> Candidate:
    """How likely a search result is the same book: title, author, ISBN and main category."""
    reasons: list[str] = []
    score = 0
    similarity = title_similarity(title, candidate.title)
    if similarity >= 0.95:
        score += 50
        reasons.append("same title")
    elif similarity >= 0.8:
        score += 30
        reasons.append("similar title")
    wanted = {name_key(a) for a in authors if a.strip()}
    if wanted & {name_key(a) for a in candidate.authors}:
        score += 30
        reasons.append("same author")
    clean_isbn = re.sub(r"[^0-9X]", "", isbn.upper())
    if clean_isbn and clean_isbn == candidate.isbn:
        score += 50
        reasons.append("same ISBN")
    if candidate.main_cat == (13 if audiobook else 14):
        score += 10
        reasons.append(f"same main category ({candidate.main_cat_name})")
    return replace(candidate, score=score, reasons=tuple(reasons))


def likely_duplicates(candidates: Iterable[Candidate], threshold: int = 40) -> list[Candidate]:
    """Results with a same or similar title (or ISBN) plus another signal, best first."""
    kept = [c for c in candidates if c.score >= threshold and any("title" in r or "ISBN" in r for r in c.reasons)]
    return sorted(kept, key=lambda c: (-c.score, c.added))


def earliest_in_main_cat(candidates: Iterable[Candidate], main_cat: int) -> Candidate | None:
    """The oldest copy in the same main category: a new upload must match its VIP status (rule 6.1)."""
    same = [c for c in candidates if c.main_cat == main_cat and c.added]
    return min(same, key=lambda c: c.added) if same else None
