# ruff: noqa: S101
import pytest

from src.meta import Meta
from src.trackers.UNIT3D.itatorrents import ItaTorrents


@pytest.mark.parametrize(
    ("subtitles", "expected"),
    [
        ([], ""),
        (None, ""),
        (["Italian"], "ITA SUBS"),
        ("Italian", "ITA SUBS"),
        (["Italian", "English"], "ENG ITA SUBS"),
        (["Italian", "English", "Italian"], "ENG ITA SUBS"),
        (["Italian", "English", "French", "German"], "MULTI SUBS"),
    ],
)
def test_subtitle_token_follows_title_structure(subtitles: object, expected: str) -> None:
    assert ItaTorrents.get_subs(Meta(subtitle_languages=subtitles)) == expected
