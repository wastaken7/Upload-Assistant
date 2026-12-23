"""Regression tests for AnimeCove upload fields, naming guide and upload rules."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.animecove import AnimeCove
from src.trackersetup import api_trackers, tracker_class_map


@pytest.fixture
def tracker(monkeypatch: pytest.MonkeyPatch) -> AnimeCove:
    monkeypatch.setattr("src.trackers.naming.get_tmdb_localized_data", AsyncMock(return_value={}))
    return AnimeCove({"DEFAULT": {"tmdb_api": "test-key"}, "TRACKERS": {"ANIMECOVE": {"api_key": "test-key", "modq": True}}})


def _meta(**overrides: Any) -> Meta:
    values: dict[str, Any] = {
        "category": "TV",
        "type": "WEBDL",
        "source": "WEB",
        "service": "NF",
        "title": "Example Show: Second Journey",
        "year": 2023,
        "season": "S01",
        "episode": "",
        "resolution": "1080p",
        "audio": "AAC 2.0",
        "video_codec": "AVC",
        "video_encode": "H.264",
        "bit_depth": "8",
        "tag": "-GROUP",
        "anime": True,
        "original_language": "ja",
        "audio_languages": ["Japanese"],
        "subtitle_languages": ["English"],
        "language_checked": True,
        "screens": 4,
        "container": "mkv",
        "tmdb": 1,
    }
    return Meta(**(values | overrides))


def test_animecove_is_registered(tracker: AnimeCove):
    assert tracker_class_map["ANIMECOVE"] is AnimeCove
    assert "ANIMECOVE" in api_trackers
    assert tracker.api_key == "test-key"


@pytest.mark.parametrize(
    ("category", "release_type", "resolution", "expected"),
    [
        ("MOVIE", "DISC", "2160p", ("1", "1", "2")),
        ("MOVIE", "REMUX", "1080p", ("1", "2", "3")),
        ("TV", "ENCODE", "1080i", ("2", "3", "4")),
        ("TV", "DVDRIP", "480p", ("2", "3", "8")),
        ("TV", "WEBDL", "720p", ("2", "4", "5")),
        ("TV", "WEBRIP", "576p", ("2", "5", "6")),
        ("TV", "HDTV", "480i", ("2", "6", "9")),
        ("TV", "UNKNOWN", "540p", ("2", "99", "10")),
    ],
)
def test_animecove_upload_ids(tracker: AnimeCove, category: str, release_type: str, resolution: str, expected: tuple[str, str, str]):
    data = asyncio.run(tracker.get_data(_meta(category=category, type=release_type, resolution=resolution), preview=True))

    assert (data["category_id"], data["type_id"], data["resolution_id"]) == expected
    assert data["tmdb"] == "1"
    assert data["mod_queue_opt_in"] == "1"


BLURAY = {"source": "BluRay", "video_codec": "AVC", "service": ""}
SHOW = "Example Show: Second Journey"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, f"{SHOW} S01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"aka": "AKA Reidai: Tabi"}, f"{SHOW} AKA Reidai: Tabi S01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"aka": "AKA Reidai", "no_aka": True}, f"{SHOW} S01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"aka": "AKA Example Show: Second Journey"}, f"{SHOW} S01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"episode": "E01"}, f"{SHOW} S01E01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"episode": "E01E02E03"}, f"{SHOW} S01E01-E03 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"episode": "E01E05"}, f"{SHOW} S01E01E05 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"season": "S00", "episode": "E01"}, f"{SHOW} S00E01 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        ({"audio_languages": ["English"], "audio": "Dubbed DD+ 5.1", "video_codec": "HEVC"}, f"{SHOW} S01 1080p WEB-DL Dubbed EAC3 5.1 H.265-GROUP"),
        ({"audio_languages": ["Japanese", "English"], "audio": "Dual-Audio DD 2.0"}, f"{SHOW} S01 1080p WEB-DL Dual-Audio AC3 2.0 H.264-GROUP"),
        ({"original_language": "zh", "audio_languages": ["Chinese"]}, f"{SHOW} S01 1080p WEB-DL CHINESE AAC 2.0 H.264-GROUP"),
        ({"hardcoded_subs": True, "hardcoded_subs_language": "English"}, f"{SHOW} S01 1080p WEB-DL JAPANESE AAC 2.0 H.264 HC-ENG-GROUP"),
        ({"hardcoded_subs": True}, f"{SHOW} S01 1080p WEB-DL JAPANESE AAC 2.0 H.264 HC-GROUP"),
        ({"repack": "REPACK", "uuid": "Example.Show.S01.UNCENSORED.1080p"}, f"{SHOW} S01 UNCENSORED REPACK 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        (
            BLURAY | {"category": "MOVIE", "type": "ENCODE", "title": "Example Film", "aka": "AKA Reidai", "year": 2016, "audio": "FLAC 5.1", "video_encode": "x264"},
            "Example Film AKA Reidai (2016) 1080p BluRay JAPANESE FLAC 5.1 x264-GROUP",
        ),
        (BLURAY | {"type": "REMUX", "audio": "LPCM 2.0"}, f"{SHOW} S01 1080p BDRemux JAPANESE PCM 2.0 H.264-GROUP"),
        (
            BLURAY | {"type": "ENCODE", "audio": "FLAC 2.0", "video_codec": "HEVC", "video_encode": "x265", "bit_depth": "10"},
            f"{SHOW} S01 1080p BluRay JAPANESE FLAC 2.0 10bit x265-GROUP",
        ),
        (
            {"resolution": "2160p", "video_codec": "HEVC", "bit_depth": "10", "hdr": "DV HDR10+"},
            f"{SHOW} S01 2160p WEB-DL JAPANESE AAC 2.0 Dolby Vision HDR10+ H.265-GROUP",
        ),
        ({"type": "ENCODE", "source": "NTSC", "resolution": "480p"}, f"{SHOW} S01 480p DVDRip JAPANESE AAC 2.0 H.264-GROUP"),
        ({"type": "HDTV", "resolution": "1080i", "video_encode": "Hi10P x264"}, f"{SHOW} S01 1080i HDTV JAPANESE AAC 2.0 x264-GROUP"),
        ({"webdv": True, "repack": "REPACK"}, f"{SHOW} S01 REPACK Hybrid 1080p WEB-DL JAPANESE AAC 2.0 H.264-GROUP"),
        (BLURAY | {"type": "REMUX", "audio": "TrueHD 7.1 Atmos"}, f"{SHOW} S01 1080p BDRemux JAPANESE TrueHD 7.1 Atmos H.264-GROUP"),
        (BLURAY | {"type": "REMUX", "audio": "DTS:X 7.1"}, f"{SHOW} S01 1080p BDRemux JAPANESE DTS-HD MA 7.1 DTS:X H.264-GROUP"),
        (BLURAY | {"type": "REMUX", "audio": "DD EX 5.1"}, f"{SHOW} S01 1080p BDRemux JAPANESE AC3 5.1 EX H.264-GROUP"),
        ({"manual_name": "Chosen Name"}, "Chosen Name"),
    ],
)
def test_animecove_naming_guide(tracker: AnimeCove, overrides: dict[str, Any], expected: str):
    assert asyncio.run(tracker.get_name(_meta(**overrides))) == {"name": expected}


@pytest.mark.parametrize(
    ("overrides", "allowed"),
    [
        ({}, True),
        ({"audio_languages": ["English"], "subtitle_languages": []}, True),
        ({"audio_languages": ["Japanese", "English"]}, True),
        ({"container": "mp4"}, True),
        ({"hardcoded_subs": True}, True),
        ({"path": "/data/Example Show S01 - 05 [GROUP].mkv"}, True),
        ({"filelist": ["Example.Show.S00E01.mkv", "Example.Show.S01E01.mkv"]}, True),
        ({"anime": False}, False),
        ({"subtitle_languages": ["French"]}, False),
        ({"audio_languages": ["Japanese", "English", "French"]}, False),
        ({"filelist": ["Example.Show.S01E01.mkv", "Example.Show.S02E01.mkv"]}, False),
        ({"path": "/data/Example.Show.S01-S03.1080p-GROUP"}, False),
        ({"tv_pack": True, "season_pack_incomplete": True}, False),
        ({"tv_pack": True, "unattended": True, "filelist": ["Example.Show.S01E01.mkv", "Example.Show.S01E03.mkv"]}, False),
        ({"tv_pack": True, "unattended": True, "filelist": ["Example.Show.S01E01.mkv", "Example.Show.S01E02.mkv"]}, True),
        ({"tv_pack": True, "unattended": True, "filelist": ["Example.Show.S00E03.mkv", "Example.Show.S01E01.mkv"]}, True),
        # An attended user was asked, and said that this pack is complete.
        ({"tv_pack": True, "filelist": ["Example.Show.S01E01.mkv", "Example.Show.S01E03.mkv"]}, True),
        ({"hardcoded_subs": True, "hardcoded_subs_language": "English", "subtitle_languages": ["English"]}, True),
        ({"hardcoded_subs": True, "hardcoded_subs_language": "English / Japanese", "subtitle_languages": ["English / Japanese"]}, True),
        ({"hardcoded_subs": True, "hardcoded_subs_language": "Japanese, en", "subtitle_languages": ["Japanese, en"]}, True),
        ({"hardcoded_subs": True, "hardcoded_subs_language": "French / Japanese", "subtitle_languages": ["French / Japanese"]}, False),
        ({"screens": 2}, False),
        ({"screens": 11}, False),
        ({"container": "ts"}, False),
    ],
)
def test_animecove_upload_rules(tracker: AnimeCove, overrides: dict[str, Any], allowed: bool):
    assert asyncio.run(tracker.get_additional_checks(_meta(**overrides))) is allowed


@pytest.mark.parametrize(
    ("screens", "hosted", "uploaded"),
    [(4, 2, False), (4, 0, False), (4, 3, True), (4, 4, True), (2, 2, True)],
)
def test_animecove_requires_hosted_screenshots(tracker: AnimeCove, monkeypatch: pytest.MonkeyPatch, screens: int, hosted: int, uploaded: bool):
    base_upload = AsyncMock(return_value=True)
    monkeypatch.setattr("src.trackers.UNIT3D.UNIT3D.upload", base_upload)
    meta = _meta(screens=screens, image_list=[{"raw_url": f"https://img.example/{index}.png"} for index in range(hosted)])

    assert asyncio.run(tracker.upload(meta)) is uploaded
    assert base_upload.await_count == int(uploaded)
    if not uploaded:
        assert f"found {hosted}" in meta.tracker_status["ANIMECOVE"]["status_message"]


def test_animecove_description_states_audio_and_subtitle_types(tracker: AnimeCove, monkeypatch: pytest.MonkeyPatch):
    generator = AsyncMock(return_value="[center]screenshots[/center]")
    monkeypatch.setattr("src.trackers.UNIT3D.animecove.DescriptionBuilder.general_description_generator", generator)
    tracks = [
        {"@type": "Video"},
        {"@type": "Text", "Language": "en", "Title": "Full Subtitles + Signs & Songs", "Forced": "No"},
        {"@type": "Text", "Language": "en", "Title": "Signs & Songs", "Forced": "Yes"},
        {"@type": "Text", "Language": "fr", "Forced": "Yes"},
        {"@type": "Text", "Language": "pt-BR"},
    ]
    meta = _meta(audio_languages=["Japanese", "English"], mediainfo={"media": {"track": tracks}}, hardcoded_subs=True, hardcoded_subs_language="English")

    assert asyncio.run(tracker.get_description(meta))["description"] == (
        "[b]Audio:[/b] Japanese (original), English (dub)\n"
        "[b]Subtitles:[/b] English (Full), English (Signs & Songs), French (Forced), Portuguese (Brazil) (Full)\n"
        "[b]Hardcoded subtitles:[/b] English\n\n"
        "[center]screenshots[/center]"
    )
