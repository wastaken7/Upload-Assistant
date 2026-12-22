"""GreatPosterWall upload fields for embedded Chinese subtitles."""

from pathlib import Path

import pytest

from src.meta import Meta
from src.trackers.GAZELLE.greatposterwall import GreatPosterWall

pytestmark = pytest.mark.asyncio


@pytest.fixture
def tracker() -> GreatPosterWall:
    return GreatPosterWall({"DEFAULT": {"tmdb_api": "test"}, "TRACKERS": {"GREATPOSTERWALL": {}}})


@pytest.fixture
def release(tmp_path: Path) -> Meta:
    return Meta(
        base_dir=str(tmp_path),
        uuid="fictional-release",
        category="MOVIE",
        audio_languages=["English"],
        tmdb_localized_data={"zh-cn": {"main": {"title": "Fictional Film"}}},
    )


@pytest.mark.parametrize("traditional_title", ["Traditional Chinese", "Chinese (Traditional)"])
async def test_subtitle_track_titles_select_both_scripts(tracker: GreatPosterWall, release: Meta, traditional_title: str) -> None:
    release.language_checked = True
    release.subtitle_languages = ["English", "Chinese"]
    release.mediainfo = {
        "media": {
            "track": [
                {"@type": "Text", "Language": "en"},
                {"@type": "Text", "Language": "zh", "Title": "Simplified"},
                {"@type": "Text", "Language": "zh", "Title": traditional_title},
                {"@type": "Text", "Language": "zh", "Title": "Simplified"},
            ],
        },
    }

    payload = await tracker.fetch_data(release, preview=True)

    assert payload["subtitle_type"] == "1"
    assert payload["subtitles[]"] == ["english", "chinese_simplified", "chinese_traditional"]
    assert release.subtitle_languages == ["English", "Chinese"]


@pytest.mark.parametrize(
    ("languages", "value"),
    [
        ("Chinese (Traditional)", "chinese_traditional"),
        (["zh-cmn-Hans-CN"], "chinese_simplified"),
        (["Mandarin (Hans)"], "chinese_simplified"),
        (["Cantonese (Hant)"], "chinese_traditional"),
        (["zh-TW"], "zh-tw"),
        (["zh-x-Hans"], "zh-x-hans"),
    ],
)
async def test_cached_chinese_subtitle_languages(tracker: GreatPosterWall, release: Meta, languages: list[str] | str, value: str) -> None:
    release.language_checked = True
    release.subtitle_languages = languages

    assert await tracker.get_subtitle(release) == [value]


@pytest.mark.parametrize(
    ("tag", "script"),
    [
        ("zh-Hans-CN", "simplified"),
        ("zh-Hant-TW", "traditional"),
        ("cmn-Hans", "simplified"),
        ("yue-Hant", "traditional"),
    ],
)
async def test_subtitle_tag_takes_priority_over_track_title(tracker: GreatPosterWall, release: Meta, tag: str, script: str) -> None:
    opposite_title = "Traditional" if script == "simplified" else "Simplified"
    opposite_tag = "zh-Hant" if script == "simplified" else "zh-Hans"
    release.mediainfo = {
        "media": {
            "track": [
                {"@type": "Audio", "Language": opposite_tag},
                {"@type": "Text", "Language": tag, "Title": opposite_title},
            ],
        },
    }

    payload = await tracker.fetch_data(release, preview=True)

    assert payload["subtitle_type"] == "1"
    assert payload["subtitles[]"] == [f"chinese_{script}"]


async def test_manual_subtitle_answer_retains_chinese_script(tracker: GreatPosterWall, release: Meta) -> None:
    release.answers = {"release.subtitle_languages": "Chinese (Traditional), English"}
    report = Path(release.base_dir) / "tmp" / release.uuid / "MEDIAINFO.txt"
    report.parent.mkdir(parents=True)
    report.write_text("Text\nFormat : UTF-8\n", encoding="utf-8")

    payload = await tracker.fetch_data(release, preview=True)

    assert payload["subtitle_type"] == "1"
    assert payload["subtitles[]"] == ["english", "chinese_traditional"]


@pytest.mark.parametrize(
    ("is_disc", "hardcoded_subs", "expected"),
    [
        ("DVD", False, "chinese_traditional"),
        ("BDMV", False, "chinese"),
        ("", True, "chinese"),
    ],
)
async def test_only_embedded_subtitles_use_mediainfo(tracker: GreatPosterWall, release: Meta, is_disc: str, hardcoded_subs: bool, expected: str) -> None:
    release.is_disc = is_disc
    release.hardcoded_subs = hardcoded_subs
    release.language_checked = True
    release.subtitle_languages = ["Chinese"]
    release.mediainfo = {"media": {"track": [{"@type": "Text", "ID": "32", "Language": "zh-Hant"}]}}

    payload = await tracker.fetch_data(release, preview=True)

    assert payload["subtitle_type"] == ("2" if hardcoded_subs else "1")
    assert payload["subtitles[]"] == [expected]


async def test_only_chinese_tracks_can_use_subtitle_title_as_script(tracker: GreatPosterWall, release: Meta) -> None:
    release.language_checked = True
    release.subtitle_languages = ["Chinese", "English"]
    release.mediainfo = {
        "media": {
            "track": [
                {"@type": "Text", "Language": "zh"},
                {"@type": "Text", "Language": "en", "Title": "Traditional"},
            ],
        },
    }

    assert await tracker.get_subtitle(release) == ["chinese", "english"]
