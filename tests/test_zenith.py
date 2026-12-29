# ruff: noqa: S101
"""Regression tests for Zenith-specific names."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.zenith import Zenith

CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}


@pytest.fixture(autouse=True)
def tmdb_homonym(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Stop the TV year lookup from going online."""
    lookup = AsyncMock(return_value=False)
    monkeypatch.setattr("src.trackers.naming.tmdb_tv_title_has_homonym", lookup)
    return lookup


def _video(**overrides: Any) -> Meta:
    fields: dict[str, Any] = {
        "category": "MOVIE",
        "type": "WEBDL",
        "title": "Synthetic Feature",
        "name": "Generic Name",
        "year": 1999,
        "resolution": "1080p",
        "video_height": 1080,
        "service": "NF",
        "source": "Web",
        "audio": "DD+ 5.1",
        "video_codec": "AVC",
        "video_encode": "H.264",
        "tag": "-GRP",
        "container": "mkv",
        "audio_languages": ["English"],
        "original_language": "en",
        "language_checked": True,
        "valid_mi": True,
        "valid_mi_settings": True,
    }
    return Meta(**(fields | overrides))


def _show(**overrides: Any) -> Meta:
    fields: dict[str, Any] = {"category": "TV", "title": "Synthetic Show", "season": "S01", "episode": "E01", "tvdb_episode_data": {"series_name": "Synthetic Show"}}
    return _video(**(fields | overrides))


def _book(**overrides: Any) -> Meta:
    fields: dict[str, Any] = {
        "category": "BOOK",
        "type": "EPUB",
        "author": "Ada Example",
        "title": "Invented Novel",
        "year": 2020,
        "isbn": "9780000000000",
        "book_language": "English",
        "book_language_iso": "eng",
        "basename_no_ext": "Ada Example - Invented Novel (2020)",
    }
    return Meta(**(fields | overrides))


def _mediainfo(*audio: dict[str, Any], **video: Any) -> dict[str, Any]:
    return {"media": {"track": [{"@type": "General"}, {"@type": "Video", **video}, *({"@type": "Audio", **track} for track in audio)]}}


def _name(meta: Meta) -> str:
    return asyncio.run(Zenith(CONFIG).get_name(meta))["name"]


def _checks(meta: Meta, monkeypatch: pytest.MonkeyPatch) -> tuple[bool, str]:
    """Run the upload checks and return the result with everything they logged."""
    messages: list[str] = []
    monkeypatch.setattr("src.trackers.UNIT3D.zenith.logger.info", lambda message, *_args, **_kwargs: messages.append(str(message)))
    return asyncio.run(Zenith(CONFIG).get_additional_checks(meta)), "\n".join(messages)


def test_zenith_supports_music_and_uses_its_music_naming_guide():
    meta = Meta(
        category="MUSIC",
        tag="-FiVE0",
        music_release={
            "fields": {
                "artist": {"value": "Example Band"},
                "album": {"value": "Sample Single"},
                "release_year": {"value": "2010"},
                "media": {"value": "WEB"},
                "format": {"value": "FLAC"},
                "release_type": {"value": "Single"},
            },
            "tracks": [{"codec": "FLAC", "bit_depth": 24, "sample_rate": 44100}],
        },
    )

    tracker = Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}})

    assert "MUSIC" in tracker.supported_categories
    assert asyncio.run(tracker.get_name(meta))["name"] == "Example Band - Sample Single (2010) - [WEB FLAC 24bit-44.1kHz Single]-FiVE0"


def test_zenith_music_name_omits_calculated_lossless_bitrate():
    meta = Meta(
        category="MUSIC",
        music_release={
            "fields": {
                "artist": {"value": "Example Rapper"},
                "album": {"value": "Invented Album"},
                "release_year": {"value": "2008"},
                "media": {"value": "CD"},
                "format": {"value": "FLAC"},
            },
            "tracks": [{"codec": "FLAC", "bit_depth": 16, "sample_rate": 44100, "bitrate": 737000}],
        },
    )

    name = asyncio.run(Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}).get_name(meta))["name"]

    assert name == "Example Rapper - Invented Album (2008) - [CD FLAC 16bit-44.1kHz]"


def test_zenith_music_additional_data_sends_valid_external_ids():
    meta = Meta(
        category="MUSIC",
        music_release={
            "external_ids": {
                "musicbrainz_release": "c0d17e85-3a36-4dc8-9a88-c188a5e78b0d",
                "musicbrainz_release_group": "3bdb2b21-f6f5-3f8b-a1e0-067f8bb71940",
                "discogs_release": "1791341",
                "discogs_master": "28700",
            }
        },
    )

    data = asyncio.run(Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}).get_additional_data(meta))

    assert data == {
        "mod_queue_opt_in": "0",
        "exists_on_musicbrainz": "1",
        "musicbrainz_release_id": "c0d17e85-3a36-4dc8-9a88-c188a5e78b0d",
        "musicbrainz_release_group_id": "3bdb2b21-f6f5-3f8b-a1e0-067f8bb71940",
        "exists_on_discogs": "1",
        "discogs_release_id": "1791341",
        "discogs_master_id": "28700",
    }


def test_zenith_music_additional_data_omits_invalid_or_disabled_external_ids():
    meta = Meta(
        category="MUSIC",
        music_discogs_enabled=False,
        music_release={"external_ids": {"musicbrainz_release": "invalid", "discogs_release": "not-a-number"}},
    )

    assert asyncio.run(Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}).get_additional_data(meta)) == {"mod_queue_opt_in": "0"}


def test_zenith_additional_data_opts_into_moderation_queue():
    tracker = Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}})

    assert asyncio.run(tracker.get_additional_data(Meta(modq=True))) == {"mod_queue_opt_in": "1"}


def test_zenith_music_type_id_comes_from_the_analyzed_codec():
    meta = Meta(category="MUSIC", music_release={"fields": {"format": {"value": "FLAC"}}})

    type_data = asyncio.run(Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}).get_type_id(meta))

    assert type_data == {"type_id": "7"}


def test_zenith_reported_ids():
    tracker = Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}})
    meta = Meta()

    assert asyncio.run(tracker.get_category_id(meta, mapping_only=True))["SOFTWARE"] == "8"
    types = asyncio.run(tracker.get_type_id(meta, mapping_only=True))
    assert {name: types[name] for name in ("CONSOLE", "PC", "EDUCATIONAL", "LIVE SPORTS")} == {
        "CONSOLE": "18",
        "PC": "17",
        "EDUCATIONAL": "15",
        "LIVE SPORTS": "14",
    }
    resolutions = asyncio.run(tracker.get_resolution_id(meta, mapping_only=True))
    assert resolutions["540p"] == "12"
    assert resolutions["1440p"] == "11"


def test_zenith_game_type_uses_platform():
    tracker = Zenith({"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}})

    assert asyncio.run(tracker.get_type_id(Meta(category="GAME", console_game=True))) == {"type_id": "18"}
    assert asyncio.run(tracker.get_type_id(Meta(category="GAME", platform="Windows"))) == {"type_id": "17"}
    assert asyncio.run(tracker.get_type_id(Meta(category="GAME"))) == {"type_id": "16"}


def test_zenith_description_disables_pack_multi_screens(monkeypatch):
    captured = {}

    async def fake_generator(self, meta, **_kwargs):
        captured["multiScreens"] = self._get_int_config("multiScreens", 2, meta)
        return ""

    monkeypatch.setattr("src.get_desc.DescriptionBuilder.general_description_generator", fake_generator)
    config = {"DEFAULT": {"multiScreens": "2"}, "TRACKERS": {"ZENITH": {"multiScreens": "4"}}}

    asyncio.run(Zenith(config).get_description(Meta(category="TV")))

    assert captured["multiScreens"] == 0
    assert config["TRACKERS"]["ZENITH"]["multiScreens"] == "4"


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (_video(audio="Dual-Audio DD+ 5.1", original_language="ja", audio_languages=["Japanese", "English"]), "Synthetic Feature 1999 1080p NF WEB-DL Dual-Audio DD+ 5.1 H.264-GRP"),
        (_video(audio_languages=["English", "German"]), "Synthetic Feature 1999 1080p NF WEB-DL Dual-Audio DD+ 5.1 H.264-GRP"),
        (_video(audio="MULTI DD+ 5.1", audio_languages=["English", "German", "French"]), "Synthetic Feature 1999 1080p NF WEB-DL MULTI DD+ 5.1 H.264-GRP"),
        (_video(audio="Dubbed DD+ 5.1", original_language="ja"), "Synthetic Feature 1999 1080p NF WEB-DL Dubbed DD+ 5.1 H.264-GRP"),
        (_video(), "Synthetic Feature 1999 1080p NF WEB-DL DD+ 5.1 H.264-GRP"),
        (_video(type="DVDRIP", source="NTSC", resolution="480p", video_encode="x264"), "Synthetic Feature 1999 DVDRip DD+ 5.1 x264-GRP"),
        (_video(type="REMUX", source="BluRay", edition="Criterion", audio="DTS-HD MA 5.1"), "Synthetic Feature 1999 1080p BluRay REMUX AVC DTS-HD MA 5.1-GRP"),
        (_video(type="ENCODE", source="BluRay", edition="Remastered", video_encode="x264"), "Synthetic Feature 1999 1080p BluRay DD+ 5.1 x264-GRP"),
        (_video(type="ENCODE", source="BluRay", edition="Extended", video_encode="x264"), "Synthetic Feature 1999 Extended 1080p BluRay DD+ 5.1 x264-GRP"),
    ],
)
def test_zenith_movie_names(meta: Meta, expected: str) -> None:
    assert _name(meta) == expected


def test_zenith_disc_names_have_no_language_label() -> None:
    disc = {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "GER", "audio": "DTS-HD MA 5.1", "audio_languages": ["English", "German"]}

    assert _name(_video(**disc)) == "Synthetic Feature 1999 1080p GER Blu-ray AVC DTS-HD MA 5.1-GRP"
    assert _name(_video(**disc, distributor="CRITERION")) == "Synthetic Feature 1999 1080p Criterion GER Blu-ray AVC DTS-HD MA 5.1-GRP"


def test_zenith_uhd_is_cleared_only_for_web() -> None:
    assert "UHD" not in _name(_video(uhd="UHD", resolution="2160p"))
    assert "UHD" not in _name(_video(type="WEBRIP", uhd="UHD", resolution="2160p"))
    assert "2160p UHD BluRay" in _name(_video(type="ENCODE", source="BluRay", uhd="UHD", resolution="2160p"))


@pytest.mark.parametrize(
    ("episode", "expected"),
    [("E01E02E03", "S01E01-03"), ("E100E101E102", "S01E100-102"), ("E01E02", "S01E01E02"), ("E01E03E05", "S01E01E03E05"), ("E01", "S01E01"), ("", "S01")],
)
def test_zenith_consecutive_episodes_become_a_range(episode: str, expected: str) -> None:
    assert _name(_show(episode=episode)) == f"Synthetic Show {expected} 1080p NF WEB-DL DD+ 5.1 H.264-GRP"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"season": "S00", "episode": "E05", "manual_episode_title": "The Reunion"}, "S00E05 The Reunion 1080p"),
        ({"season": "S01", "episode": "E00", "manual_episode_title": "The Reunion"}, "S01E00 The Reunion 1080p"),
        ({"season": "S00", "episode": "E05", "episode_title": "Found Online"}, "S00E05 1080p"),
        ({"manual_episode_title": "Pilot", "episode_title": "Pilot"}, "S01E01 1080p"),
        ({"manual_date": "2021-03-04", "daily_episode_title": "2021-03-04"}, "2021-03-04 1080p"),
    ],
)
def test_zenith_episode_titles(overrides: dict[str, Any], expected: str) -> None:
    assert _name(_show(**overrides)).startswith(f"Synthetic Show {expected}")


def test_zenith_tv_year(tmdb_homonym: AsyncMock) -> None:
    assert _name(_show(year=2021, tvdb_episode_data={"series_name": "Synthetic Show (2021)"})).startswith("Synthetic Show 2021 S01E01 ")
    assert _name(_show(year=2021)).startswith("Synthetic Show S01E01 ")
    tmdb_homonym.assert_not_awaited()

    tmdb_homonym.return_value = True
    assert _name(_show(year=2021, tvdb_episode_data={})).startswith("Synthetic Show 2021 S01E01 ")


@pytest.mark.parametrize(
    ("series_name", "expected"),
    [
        ("Synthetic Show (2021)", "Synthetic Show AKA Serie Sintetica 2021 S01E01 1080p NF WEB-DL DD+ 5.1 H.264-GRP"),
        ("Synthetic Show", "Synthetic Show AKA Serie Sintetica S01E01 1080p NF WEB-DL DD+ 5.1 H.264-GRP"),
    ],
)
def test_zenith_tv_aka_comes_before_the_year(series_name: str, expected: str) -> None:
    assert _name(_show(year=2021, aka="AKA Serie Sintetica", tvdb_episode_data={"series_name": series_name})) == expected


def test_zenith_name_fallbacks() -> None:
    assert _name(_video(manual_name=" My Name ")) == "My Name"
    assert _name(_video(type="UNKNOWN")) == "Generic Name"


X264 = {"Encoded_Library_Name": "x264", "Encoded_Library_Settings": "rc=crf / crf=17.0"}
TRUEHD = {"Format": "MLP FBA", "Channels": "8"}
AC3 = {"Format": "AC-3", "Channels": "6"}
DTS_HD_MA = {"Format": "DTS", "Format_AdditionalFeatures": "XLL", "Channels": "6"}


def _encode(*audio: dict[str, Any], video: dict[str, Any] | None = None, **overrides: Any) -> Meta:
    return _video(**({"type": "ENCODE", "source": "BluRay", "mediainfo": _mediainfo(*audio, **(X264 if video is None else video))} | overrides))


CONTAINER = "requires one of the following containers: MKV, MP4, AVI"
COMPATIBILITY = "AC-3 or E-AC-3 compatibility track"
LOSSLESS = "Lossless multi-channel audio"
SETTINGS = "No encoding settings in mediainfo"
RATE_CONTROL = "must use CRF or multi-pass rate control"
ENCODER = "Must be encoded using x264 or x265"


@pytest.mark.parametrize(
    ("meta", "failure"),
    [
        (_video(container="wmv"), CONTAINER),
        (_video(container="ts"), CONTAINER),
        (_video(container="ts", type="HDTV"), ""),
        (_video(container="m2ts", type="DISC", is_disc="BDMV"), ""),
        (_video(type="REMUX", mediainfo=_mediainfo(TRUEHD)), COMPATIBILITY),
        (_video(type="REMUX", mediainfo=_mediainfo(TRUEHD, AC3)), ""),
        (_video(type="REMUX", mediainfo=_mediainfo(TRUEHD, {"Format": "E-AC-3"})), ""),
        (_video(type="REMUX", mediainfo=_mediainfo(DTS_HD_MA, TRUEHD)), ""),
        (_encode(DTS_HD_MA), LOSSLESS),
        (_encode({"Format": "FLAC", "Channels": "6"}, resolution="720p", video_height=720), LOSSLESS),
        (_encode({"Format": "MLP FBA", "Channels_Original": "Object Based", "Channels": "8"}, AC3), LOSSLESS),
        (_encode({"Format": "FLAC", "Channels": "2"}), ""),
        (_encode({"Format": "DTS", "Channels": "6"}), ""),
        (_encode(DTS_HD_MA, resolution="480p", video_height=480), LOSSLESS),
        (_encode(DTS_HD_MA, resolution="2160p", video_height=2160), ""),
        (_encode(DTS_HD_MA, resolution="2160p", video_height=1080), ""),
        (_encode(DTS_HD_MA, anime=True), ""),
        (_encode(DTS_HD_MA, genres=["Animation"]), ""),
        (_encode(DTS_HD_MA, keywords=["concert film"]), ""),
        (_video(valid_mi_settings=False), SETTINGS),
        (_encode(video={**X264, "Encoded_Library_Settings": "rc=abr / bitrate=5000"}), RATE_CONTROL),
        (_encode(video={**X264, "Encoded_Library_Settings": "rc=cbr / bitrate=5000"}, type="DVDRIP"), RATE_CONTROL),
        (_encode(video={**X264, "Encoded_Library_Settings": "rc=2pass / bitrate=5000"}), ""),
        (_encode(video={"Encoded_Library": "Lavc60.3.100 h264_nvenc"}), ENCODER),
        (_encode(video={"Encoded_Library_Name": "x265"}, video_codec="HEVC"), ""),
        (_encode(video={"Encoded_Library": "Lavc60.3.100 av1_nvenc"}, video_codec="AV1"), ""),
        (_encode(video={"Encoded_Library": "Lavc60.3.100 h264_nvenc"}, container="mp4"), ""),
    ],
)
def test_zenith_video_checks(meta: Meta, failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    passed, log = _checks(meta, monkeypatch)

    assert passed is not bool(failure)
    assert failure in log
    assert log.count("[bold red]") == bool(failure)


@pytest.mark.parametrize(
    ("overrides", "warning"),
    [
        ({"container": "mp4"}, "MP4 is only allowed when no equivalent MKV exists"),
        ({"container": "avi"}, "AVI is only allowed when no equivalent MKV exists"),
        ({"container": "ts", "type": "HDTV"}, ""),
        ({"valid_mi": False}, "No unique ID in mediainfo"),
        ({"valid_mi": False, "scene": True}, ""),
        ({}, ""),
    ],
)
def test_zenith_warnings_do_not_block(overrides: dict[str, Any], warning: str, monkeypatch: pytest.MonkeyPatch) -> None:
    passed, log = _checks(_video(**overrides), monkeypatch)

    assert passed is True
    assert (warning in log) if warning else log == ""


@pytest.mark.parametrize(
    ("overrides", "checked"),
    [
        ({"original_language": "ja"}, True),
        ({"original_language": "en"}, False),
        ({"original_language": "zxx"}, False),
        ({"original_language": ""}, False),
        ({"original_language": "ja", "type": "DISC", "is_disc": "BDMV", "container": "m2ts"}, False),
    ],
)
def test_zenith_language_check_only_warns(overrides: dict[str, Any], checked: bool) -> None:
    tracker = Zenith(CONFIG)
    tracker.common.check_language_requirements = AsyncMock(return_value=False)

    assert asyncio.run(tracker.get_additional_checks(_video(**overrides))) is True
    assert tracker.common.check_language_requirements.await_count == checked


def test_zenith_video_checks_keep_the_adult_check_and_skip_books() -> None:
    tracker = Zenith(CONFIG)
    tracker.common.check_adult_media_allowed = AsyncMock(return_value=False)

    assert asyncio.run(tracker.get_additional_checks(_video())) is False
    assert asyncio.run(Zenith(CONFIG).get_additional_checks(_book(valid_mi_settings=False))) is True
