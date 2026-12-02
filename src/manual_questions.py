# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Every question key that ``--answer KEY=VALUE`` accepts, and shared questions.

Keys are ``<domain>.<name>`` for facts about the release that several
trackers can use (``game.subcategory``, ``xxx.tags``) and ``<tracker>.<name>``
for a single tracker's field. A test checks that every ``Question.key`` in the
code is listed here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from src.manual_input import Question, ask, choices_from
from src.meta import Meta


@dataclass(frozen=True)
class KeyInfo:
    description: str
    values: tuple[str, ...] = ()
    # Whether ``values`` may be combined (comma-separated); otherwise one value is expected.
    multiple: bool = False


GAME_SUBCATEGORIES = {"full_game": "Full Game", "full_game_dlc": "Full Game + DLC", "dlc": "DLC", "update": "Update"}

QUESTION_KEYS: dict[str, KeyInfo] = {
    # Shared release facts
    "credits.cast": KeyInfo("Main cast, comma-separated"),
    "credits.creator": KeyInfo("Creator of a TV show"),
    "credits.director": KeyInfo("Director"),
    "douban.url": KeyInfo("Douban link used by PT-Gen"),
    "game.platform": KeyInfo("Game platform code, e.g. PC, PS4, SWITCH"),
    "game.subcategory": KeyInfo("Game subcategory", tuple(GAME_SUBCATEGORIES)),
    "genres.ptbr": KeyInfo("Genres in Portuguese, comma-separated (Brazilian trackers)"),
    "music.genres": KeyInfo("Album genres, comma-separated"),
    "release.audio_languages": KeyInfo("Languages of audio tracks without a language tag, comma-separated"),
    "release.hardcoded_sub_language": KeyInfo("Language of the hardcoded subtitles"),
    "release.subtitle_languages": KeyInfo("Languages of subtitle tracks without a language tag, comma-separated"),
    "xxx.match": KeyInfo("ThePornDB or BLVCKOUT result for an adult release (tpdb:scenes/ID, tpdb:movies/ID, blvckout:ID or none)"),
    "xxx.tags": KeyInfo("Adult content tags in English, comma-separated"),
    # Tracker fields
    "alpharatio.cover": KeyInfo("Cover image link (.jpg, .png or .gif)"),
    "amigosshare.audio_channels": KeyInfo("No longer used: the site reads the audio type from the MediaInfo"),
    "amigosshare.audio_codec": KeyInfo("Audio codec option name of an adult video, e.g. E-AC-3"),
    "amigosshare.container": KeyInfo("Format option name, e.g. EPUB, ISO, MP4"),
    "amigosshare.game_type": KeyInfo("Game type", ("Jogo", "Jogo com DLC", "DLC", "Atualização", "Emulador", "Mod ou Port")),
    "amigosshare.dub_language": KeyInfo("No longer used: books take amigosshare.language"),
    "amigosshare.genre": KeyInfo("Game genre option names, comma-separated"),
    "amigosshare.language": KeyInfo("Book language option name, e.g. Português (Brasil)"),
    "amigosshare.orientation": KeyInfo("Orientation of an adult video", ("Hétero", "Gay", "Lésbico", "Trans")),
    "amigosshare.resolution": KeyInfo("Quality option name of an adult video, e.g. WEB-DL"),
    "amigosshare.slot_note": KeyInfo("Why a release goes into a taken slot, for the staff (goes into the notes)"),
    "amigosshare.slot_reason": KeyInfo("Why a release goes into a slot the site says is taken (rule 15.3)", ("dub", "other", "no")),
    "amigosshare.video_codec": KeyInfo("Video codec option name of an adult video, e.g. H265"),
    "amigosshare.video_resolution": KeyInfo("Resolution of an adult video", ("2160p", "1080p", "720p", "480p")),
    "anthelion.safe_screens": KeyInfo("Whether the screenshots of adult content are safe (yes/no)"),
    "anthelion.tag": KeyInfo("Tag (genre) from the approved list"),
    "anthelion.type": KeyInfo("Release type", ("Feature Film", "Short Film")),
    "avistaz.audio_languages": KeyInfo("Languages of the audio tracks, comma-separated"),
    "bjshare.synopsis": KeyInfo("Synopsis in Portuguese"),
    "bjshare.title": KeyInfo("Upload title of an adult release"),
    "bjshare.year": KeyInfo("Year of an adult release"),
    "blutopia.derived_layer": KeyInfo("Whether the Dolby Vision layer is derived from another source (yes/no)"),
    "exoticaz.category": KeyInfo("Category of a multi-video upload", ("Video Clips", "Video Pack", "Siterip Pack", "Pornstar Pack")),
    "exoticaz.flags_detected": KeyInfo("Whether the flags detected from the keywords are correct (yes/no)"),
    "exoticaz.flags": KeyInfo("Flags that apply, comma-separated", ("asian", "softcore", "censored", "transexual", "gay"), multiple=True),
    "greatposterwall.director_chinese_name": KeyInfo("Director's name in Chinese"),
    "greatposterwall.director_imdb": KeyInfo("Director's IMDb person ID, e.g. nm0000138"),
    "greatposterwall.director_name": KeyInfo("Director's name in English"),
    "greatposterwall.genres": KeyInfo("Genres in the tracker's format, comma-separated"),
    "myanonamouse.abridgement": KeyInfo("Whether the audiobook is abridged", ("unabridged", "abridged")),
    "myanonamouse.add_to_client": KeyInfo("Whether to add the prepared .torrent to the client (yes/no)"),
    "myanonamouse.authors": KeyInfo("Authors, one per entry, semicolon-separated"),
    "myanonamouse.categories": KeyInfo("Category ids or names, comma-separated"),
    "myanonamouse.description": KeyInfo("Description when the metadata overview is not used"),
    "myanonamouse.flags": KeyInfo("Content flags (cLang, vio, sSex, eSex, lgbt), comma-separated, or none"),
    "myanonamouse.isbn": KeyInfo("ISBN, or ASIN:<id>, of this edition"),
    "myanonamouse.language": KeyInfo("Language name or id"),
    "myanonamouse.main_type": KeyInfo("Main type id: 1 Fiction, 2 Nonfiction", ("1", "2")),
    "myanonamouse.media_type": KeyInfo("Media type id: 1 Audiobook, 2 Ebook, 5 Manga, 6 Comic, 7 Periodical Ebook", ("1", "2", "5", "6", "7")),
    "myanonamouse.narrators": KeyInfo("Narrators, one per entry, semicolon-separated"),
    "myanonamouse.restricted_author": KeyInfo("Whether the upload is outside a partial author restriction of rule 10.2 (yes/no)"),
    "myanonamouse.save": KeyInfo("Whether to save the reviewed fast fillout (yes/no)"),
    "myanonamouse.searched": KeyInfo("Whether the site was searched for duplicates and requests (yes/no)"),
    "myanonamouse.series": KeyInfo("Official series name, or empty"),
    "myanonamouse.series_number": KeyInfo("Number(s) in the series, or empty"),
    "myanonamouse.subtitle": KeyInfo("Subtitle, or empty"),
    "myanonamouse.tags": KeyInfo("Tags and labels"),
    "myanonamouse.thumbnail": KeyInfo("Poster URL, or empty to upload the image by hand"),
    "myanonamouse.title": KeyInfo("Title following the Torrent Titles Guide"),
    "myanonamouse.use_overview": KeyInfo("Whether to use the metadata overview as the description (yes/no)"),
    "passthepopcorn.cover": KeyInfo("Cover image link for a new group (.jpg, .jpeg, .png or .webp)"),
    "passthepopcorn.hc_sub_language": KeyInfo("Language code of non-English hardcoded subtitles"),
    "passthepopcorn.mark_trumpable": KeyInfo("Whether to mark the release trumpable (yes/no)"),
    "passthepopcorn.staff_approval": KeyInfo("Link to the staff approval for a TV upload (Miniseries, Anthology Series, ...)"),
    "passthepopcorn.tags": KeyInfo("Tags for a new group, comma-separated"),
    "passthepopcorn.trailer": KeyInfo("YouTube trailer link for a new group"),
    "passthepopcorn.trumpable": KeyInfo(
        "Trumpable reasons, comma-separated", ("hc_full", "hc_forced", "no_english_subs", "softsubs_mislabeled", "hc_non_english"), multiple=True
    ),
    "passthepopcorn.type": KeyInfo("Release type", ("Feature Film", "Short Film", "Miniseries", "Stand-up Comedy", "Concert", "Movie Collection")),
    "shareisland.distributor": KeyInfo("Disc distributor"),
    "shareisland.region": KeyInfo("Disc region code, e.g. USA"),
    "simurg.audiobook_type": KeyInfo("Audiobook type", ("Unabridged", "Abridged", "Dramatized")),
    "simurg.comic_type": KeyInfo("Comic type", ("Comic", "Graphic Novel", "Manga", "Manhwa", "Manhua", "Webtoon")),
    "simurg.destination": KeyInfo("Publication for the Release: new, a Publication ID, or release:<ID> to add a format to that Release"),
    "simurg.source": KeyInfo("Source label: Retail, Scan, OCR, Convert or Other (audiobooks: Retail, Scene, WEB, Scan or Other)"),
    "torrenteros.spanish_variant": KeyInfo("Spanish variant of the Spanish track", ("Castellano", "Latino", "Castellano Latino")),
}


def answer_help() -> str:
    lines = ["Keys accepted by --answer KEY=VALUE:"]
    for key, info in sorted(QUESTION_KEYS.items()):
        values = f" [{', '.join(info.values)}]" if info.values else ""
        lines.append(f"  {key}: {info.description}{values}")
    return "\n".join(lines)


def parse_answer_arg(value: str) -> tuple[str, str]:
    """Split ``KEY=VALUE`` and check the key, so a typo fails before the upload starts."""
    key, separator, answer = value.partition("=")
    key = key.strip().lower()
    if not separator:
        raise ValueError(f"--answer expects KEY=VALUE, got: {value}")
    info = QUESTION_KEYS.get(key)
    if info is None:
        raise ValueError(f"--answer: unknown key '{key}'. Use --answer help to list the keys.")
    answer = answer.strip()
    if info.values and not _known_values(answer, info.values, multiple=info.multiple):
        raise ValueError(f"--answer {key}: '{answer}' is not {'among' if info.multiple else 'one of'}: {', '.join(info.values)}")
    return key, answer


def _known_values(answer: str, values: Iterable[str], *, multiple: bool) -> bool:
    allowed = {value.casefold() for value in values}
    parts = [part.strip().casefold() for part in answer.replace(";", ",").split(",") if part.strip()] if multiple else [answer.strip().casefold()] if answer.strip() else []
    return all(part in allowed for part in parts)


def _store_subcategory(meta: Meta, value: str) -> None:
    meta.game_subcategory = value


def _store_platform(meta: Meta, value: str) -> None:
    meta.platform = value


async def game_subcategory(meta: Meta, *, tracker: str) -> str:
    """Return the game subcategory, asking when it is unknown (default: Full Game)."""
    if meta.game_subcategory in GAME_SUBCATEGORIES:
        return meta.game_subcategory
    answer = await ask(
        meta,
        Question(
            key="game.subcategory",
            kind="choice",
            prompt=f"{tracker}: Select the game subcategory",
            title="Game subcategory",
            choices=choices_from(GAME_SUBCATEGORIES),
            default="full_game",
            hint="Not found in the game's metadata. Use --game-subcategory or --answer game.subcategory=... to skip this question.",
            summary={"Tracker": tracker, "Release": meta.name or meta.title, "Platform": meta.platform},
            tracker=tracker,
            unattended="default",
            store=_store_subcategory,
        ),
    )
    return answer or "full_game"


async def game_platform(meta: Meta, *, tracker: str, supported: Iterable[str], default: str) -> str:
    """Return ``meta.platform`` when ``supported`` knows it, otherwise ask for one of them."""
    platforms = list(dict.fromkeys(supported))
    current = (meta.platform or "").upper().strip()
    if current in platforms:
        return current
    answer = await ask(
        meta,
        Question(
            key="game.platform",
            kind="choice",
            prompt=f"{tracker}: Select the game platform",
            title="Game platform",
            choices=choices_from(platforms),
            default=default,
            hint=f"The platform '{meta.platform or 'unknown'}' is not supported by {tracker}. Use --platform or --answer game.platform=... to skip this question.",
            summary={"Tracker": tracker, "Release": meta.name or meta.title, "Platform": meta.platform},
            tracker=tracker,
            unattended="default",
            store=_store_platform,
        ),
    )
    return answer or default
