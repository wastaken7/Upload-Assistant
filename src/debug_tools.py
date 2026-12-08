"""Developer tools behind the WebUI Debug section, off unless ``webui_debug_tools`` is True."""

from collections.abc import Mapping
from typing import Any, cast

MAX_NAME_LENGTH = 500

# guessit fields worth showing next to UA's own reading of a name.
_GUESSIT_FIELDS = (
    "type",
    "title",
    "alternative_title",
    "year",
    "season",
    "episode",
    "episode_title",
    "date",
    "screen_size",
    "source",
    "other",
    "edition",
    "video_codec",
    "color_depth",
    "audio_codec",
    "audio_channels",
    "streaming_service",
    "release_group",
    "container",
)


def debug_tools_enabled(config: Mapping[str, Any] | None) -> bool:
    """Return whether the WebUI Debug section is on (``DEFAULT.webui_debug_tools`` is True)."""
    default = config.get("DEFAULT") if isinstance(config, Mapping) else None
    if not isinstance(default, Mapping):
        return False
    return cast(Mapping[str, Any], default).get("webui_debug_tools") is True


def _plain(value: Any) -> Any:
    """Convert guessit values (Language, Size, lists of them) to JSON-friendly values."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple, set)):
        return [_plain(item) for item in cast(list[Any], list(value))]
    return str(value)


def _category_from_name(name: str) -> str:
    """UA's category rules that need only the name; a folder's XXX check reads its files, so it is left out."""
    from src.prep_helpers import is_music_release_name, is_xxx_video_name, tv_or_movie_from_name

    if is_music_release_name(name):
        return "MUSIC"
    if is_xxx_video_name(name):
        return "XXX"
    return tv_or_movie_from_name(name, name)


async def check_release_name(name: str) -> dict[str, Any]:
    """Show how UA reads a release name, without touching any files or services.

    Returns UA's own title/year/group reading plus guessit's fields, which UA uses
    for season, episode, source and similar details.
    """
    from src.get_name import NameManager
    from src.meta import Meta
    from src.tags import get_tag, guessit_fn

    name = name.strip()[:MAX_NAME_LENGTH]
    if not name:
        raise ValueError("Enter a release name")

    guess = guessit_fn(name, {"excludes": ["country", "language"]})
    guessit = {field: _plain(guess[field]) for field in _GUESSIT_FIELDS if guess.get(field) not in (None, "", [])}
    category = _category_from_name(name)

    meta = Meta(uuid=name, path=name, category=category)
    title, alternative_title, year = await NameManager({}).extract_title_and_year(meta, name)
    # The name is untrusted text: never let it reach the filesystem (a UNC path
    # would make Windows start SMB authentication to the named host).
    group = await get_tag(name, meta, check_filesystem=False)

    return {
        "name": name,
        "ua": {
            "category": category,
            "title": (title or "").strip() or None,
            "alternative_title": (alternative_title or "").strip() or None,
            "year": year,
            "release_group": group.lstrip("-") if group else None,
        },
        "guessit": guessit,
    }
