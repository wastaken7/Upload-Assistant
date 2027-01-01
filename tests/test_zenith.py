# ruff: noqa: S101
"""Regression tests for Zenith-specific names."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from torf import Torrent

from src.meta import Meta
from src.torrent_manifest import TorrentManifest
from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.zenith import Zenith

CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"ZENITH": {}}}
CBR_320: dict[str, Any] = {"bitrate": 320000, "bitrate_mode": "CBR", "sample_rate": 44100}
V0: dict[str, Any] = {"bitrate": 245000, "bitrate_mode": "VBR", "sample_rate": 44100, "encoder_settings": "-V 0"}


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


def _audiobook(**overrides: Any) -> Meta:
    return _book(**({"type": "M4B", "audiobook": True, "narrator": "Nora Reader", "audiobook_bitrate": 64} | overrides))


def _music(*tracks: dict[str, Any], **fields: Any) -> Meta:
    """A CD album. Pass a field as (value, source) to say where it came from."""
    values: dict[str, Any] = {"artist": "Example Band", "album": "Invented Album", "release_year": "2010", "media": "CD", "format": "MP3", "release_type": "Album"}
    serialized = {name: dict(zip(("value", "source"), value if isinstance(value, tuple) else (value, "file_tag"), strict=True)) for name, value in (values | fields).items()}
    return Meta(category="MUSIC", music_release={"fields": serialized, "tracks": list(tracks) or [CBR_320]})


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


@pytest.mark.parametrize(
    "meta,quality",
    [
        (_music(CBR_320), "CD MP3 320 CBR"),
        (_music(V0, V0), "CD MP3 V0"),
        (_music(V0 | {"encoder_settings": "-V 2", "bitrate": 190000}), "CD MP3 V2"),
        (_music(V0, V0 | {"bitrate": 255000, "encoder_settings": ""}), "CD MP3 250 VBR"),
        (_music(V0, V0 | {"encoder_settings": "-V 2"}), "CD MP3 245 VBR"),
        (_music(V0 | {"encoder_settings": "--preset extreme"}), "CD MP3 245 VBR"),
        (_music(CBR_320 | {"bitrate": 192000, "bitrate_mode": "ABR"}), "CD MP3 192 VBR"),
        (_music(CBR_320, V0 | {"bitrate": 240000, "encoder_settings": ""}), "CD MP3 280 VBR"),
        (_music({"bit_depth": 16, "sample_rate": 44100, "bitrate": 1411000}, format="WAV"), "CD WAV"),
        (_music({"bitrate": 256000, "bit_depth": 16, "sample_rate": 44100}, format="AAC", media="WEB"), "WEB AAC 256"),
        (_music({"bit_depth": 24, "sample_rate": 96000, "bitrate": 2800000}, format="FLAC", media="BD"), "Blu-ray FLAC 24bit-96kHz"),
        (_music({"bit_depth": 16, "sample_rate": 44100}, format="FLAC", media="DVD"), "DVD FLAC 16bit-44.1kHz"),
    ],
)
def test_zenith_music_quality(meta: Meta, quality: str) -> None:
    assert _name(meta) == f"Example Band - Invented Album (2010) - [{quality}]"


def test_zenith_music_bitrate_mode_falls_back_to_mediainfo() -> None:
    meta = _music({"bitrate": 640000, "sample_rate": 48000}, format="AC3", media="BD")
    meta.mediainfo = _mediainfo({"BitRate_Mode": "CBR"})
    assert _name(meta) == "Example Band - Invented Album (2010) - [Blu-ray AC3 640 CBR]"

    # The tags win over MediaInfo.
    tagged = _music(V0 | {"encoder_settings": ""})
    tagged.mediainfo = meta.mediainfo
    assert _name(tagged) == "Example Band - Invented Album (2010) - [CD MP3 245 VBR]"

    # A missing value is exported as an empty dict.
    meta.mediainfo = _mediainfo({"BitRate_Mode": {}})
    assert _name(meta) == "Example Band - Invented Album (2010) - [Blu-ray AC3 640]"


@pytest.mark.parametrize(
    "artist,album_artist,expected",
    [
        ("Example Band", "", "Example Band"),
        ("Example Band & Sample Singer", "", "Example Band & Sample Singer"),
        ("Example, Wind & Sample", "", "Example, Wind & Sample"),
        ("Example Band & Sample Singer & Third Act", "", "Various Artists"),
        ("VA", "", "Various Artists"),
        ("Example Band & Sample Singer", "Various Artists", "Various Artists"),
        (("Example Band", "user"), "Various Artists", "Example Band"),
        ("Example Band feat. Sample Singer", "", "Example Band"),
        ("Example Band (ft. Sample Singer)", "", "Example Band"),
        ("Example Band featuring Sample Singer & Third Act & Fourth Act", "", "Example Band"),
        ("Example Feat", "", "Example Feat"),
    ],
)
def test_zenith_music_artist(artist: str | tuple[str, str], album_artist: str, expected: str) -> None:
    meta = _music(CBR_320 | {"album_artist": album_artist}, artist=artist)
    assert _name(meta) == f"{expected} - Invented Album (2010) - [CD MP3 320 CBR]"


@pytest.mark.parametrize(
    "track_artists,expected",
    [
        (("Example Band", "Example Band feat. Sample Singer", "Example Band feat. Third Act"), "Example Band"),
        (("Example Band & Sample Singer", "Example Band & Sample Singer feat. Third Act"), "Example Band & Sample Singer"),
        (("Example Band", "Example Band feat. Third Act", "Example Band & Sample Singer"), "Example Band & Sample Singer"),
        (("Example Band feat. Guest", "Sample Singer", "Third Act"), "Various Artists"),
    ],
)
def test_zenith_music_artist_without_an_album_artist(track_artists: tuple[str, ...], expected: str) -> None:
    meta = _music(*(CBR_320 | {"artist": artist} for artist in track_artists), artist=(" & ".join(track_artists), "inferred"))
    assert _name(meta) == f"{expected} - Invented Album (2010) - [CD MP3 320 CBR]"


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"edition": ("Deluxe Edition", "external")}, "Invented Album (Deluxe Edition) (2010) - [CD MP3 320 CBR]"),
        ({"edition": ("Deluxe Edition", "user"), "unknown_release": (True, "user")}, "Invented Album (Deluxe Edition) (2010) - [CD MP3 320 CBR]"),
        ({"edition": ("Deluxe Edition", "user")}, "Invented Album (Deluxe Edition) (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Album (Deluxe Edition)", "edition": ("Deluxe Edition", "user")}, "Invented Album (Deluxe Edition) (2010) - [CD MP3 320 CBR]"),
        ({"edition": ("Deluxe Edition FLAC", "directory")}, "Invented Album (2010) - [CD MP3 320 CBR]"),
        ({"edition_year": "2021"}, "Invented Album (2021) - [CD MP3 320 CBR]"),
        ({"album": "Invented Song (feat. Sample Singer)"}, "Invented Song (feat. Sample Singer) (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Album (CD1)"}, "Invented Album (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Album [Disc 2]"}, "Invented Album (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Disc 1"}, "Invented Disc 1 (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Album (CD Version)"}, "Invented Album (CD Version) (2010) - [CD MP3 320 CBR]"),
        ({"release_type": ("EP", "user")}, "Invented Album (2010) - [CD MP3 320 CBR EP]"),
        ({"release_type": ("EP", "external")}, "Invented Album (2010) - [CD MP3 320 CBR EP]"),
        ({"release_type": ("EP", "inferred")}, "Invented Album (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented EP", "release_type": ("EP", "user")}, "Invented EP (2010) - [CD MP3 320 CBR]"),
        ({"album": "Invented Step", "release_type": ("EP", "user")}, "Invented Step (2010) - [CD MP3 320 CBR EP]"),
    ],
)
def test_zenith_music_edition_year_and_release_type(fields: dict[str, Any], expected: str) -> None:
    assert _name(_music(**fields)) == f"Example Band - {expected}"


def test_zenith_music_must_be_in_a_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    track = tmp_path / "01 - Invented Song.mp3"
    track.touch()
    meta = _music()

    meta.path = str(track)
    passed, messages = _checks(meta, monkeypatch)
    assert not passed
    assert "must be inside a folder" in messages

    meta.path = str(tmp_path)
    assert _checks(meta, monkeypatch) == (True, "")

    # Only music needs a folder.
    assert _checks(_video(path=str(track)), monkeypatch) == (True, "")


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


@pytest.mark.parametrize("codec,type_id", [("FLAC", "7"), ("MP3", "8"), ("AAC", "20"), ("AC3", "21"), ("DTS", "16"), ("WAV", "16"), ("OPUS", "16"), ("FLAC, MP3", "16")])
def test_zenith_music_type_id_comes_from_the_analyzed_codec(codec: str, type_id: str) -> None:
    for media in ("CD", "DVD"):
        assert asyncio.run(Zenith(CONFIG).get_type_id(_music(format=codec, media=media))) == {"type_id": type_id}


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
    assert _name(_video(**disc, distributor="CRITERION")) == "Synthetic Feature 1999 1080p GER Blu-ray AVC DTS-HD MA 5.1-GRP"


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


@pytest.mark.parametrize(
    ("title", "filename", "retail"),
    [
        ("Invented Novel", "Ada Example - Invented Novel (2020) [Retail]", True),
        ("Invented Novel", "Ada.Example.Invented.Novel.2020.RETAiL.ePub.eBook-GRP", True),
        ("Invented Novel", "Ada Example - Invented Novel 2020 ENG EPUB Retail", True),
        ("Invented Novel", "Ada_Example_Invented_Novel_(2020)_(retail)", True),
        ("None of It Happened", "Ada Example - None of It Happened (2023) [ENG EPUB 9780000000000 Retail]", True),
        ("Invented Novel", "Ada Example - Invented Novel (2020) [ENG 978-0-00-000000-0 Retail]", True),
        ("Invented Novel", "Ada Example - Invented Novel (2020) [ENG 000000000X Retail]", True),
        ("Retail Dragons", "Ada Example - Retail Dragons (2020) [Retail]", True),
        ("Retail Dragons", "Ada Example - Retail Dragons (2020) [ENG EPUB 9780000000000 Retail]", True),
        ("Shopping", "Ada Example - Shopping - A 2020 Retail Story", False),
        ("Retail Dragons", "Ada Example - Retail Dragons (2020)", False),
        ("The Dragons of Retail", "Ada Example - The Dragons of Retail", False),
        ("Shopping", "Ada Example - Shopping - A Retail Story", False),
        ("Invented Novel", "Ada Example - Invented Novel (2020)", False),
    ],
)
def test_zenith_ebook_retail_needs_a_release_tag(title: str, filename: str, retail: bool) -> None:
    expected = f"Ada Example - {title} 2020 ENG EPUB{' Retail' if retail else ''}"

    assert _name(_book(title=title, basename_no_ext=filename, source="WEB")) == expected


def test_zenith_ebook_retail_tag_counts_when_the_title_or_series_is_not_in_the_filename() -> None:
    assert _name(_book(book_series="Retail Saga", basename_no_ext="Ada Example - Invented Novel (2020) [Retail]")).endswith(" EPUB Retail")
    assert _name(_book(title="Retail Dragons", basename_no_ext="9780000000000 [Retail]")).endswith(" EPUB Retail")
    assert _name(_book(book_series="Retail Saga", basename_no_ext="Ada Example - Invented Novel (2020)")).endswith(" EPUB")


@pytest.mark.parametrize(
    ("overrides", "source"),
    [
        ({"basename_no_ext": "Invented Novel [CD]"}, "CD"),
        ({"basename_no_ext": "Invented Novel (vinyl)"}, "VINYL"),
        ({"basename_no_ext": "Invented Novel {CASSETTE}"}, "Cassette"),
        ({"filelist": ["/books/Invented Novel/Invented Novel [CD].m4b"]}, "CD"),
        ({"basename_no_ext": "The Vinyl Inspector"}, "WEB"),
        ({"basename_no_ext": "Invented Novel CD1"}, "WEB"),
        ({"basename_no_ext": "Invented Novel [CD1]"}, "WEB"),
        ({"basename_no_ext": "Invented Novel (Disc 1)"}, "WEB"),
        ({}, "WEB"),
    ],
)
def test_zenith_audiobook_source(overrides: dict[str, Any], source: str) -> None:
    assert _name(_audiobook(source="WEB", **overrides)) == f"Ada Example - Invented Novel (2020) ENG {{Nora Reader}} [{source}] M4B AAC 64kbps"


def test_zenith_audiobook_source_from_zeniths_own_file_name() -> None:
    meta = _audiobook(
        type="MP3",
        author="Ada Example",
        title="The Paper Lantern",
        year=2004,
        narrator="Nora Reader",
        basename_no_ext="Ada Example - The Paper Lantern (2004) EN {Nora Reader} [CD] MP3 64kbps",
    )

    assert _name(meta) == "Ada Example - The Paper Lantern (2004) ENG {Nora Reader} [CD] MP3 64kbps"


@pytest.mark.parametrize(
    ("track", "codec"),
    [
        ({"Format": "USAC"}, "USAC"),
        ({"Format": "AAC", "Format_AdditionalFeatures": "xHE-AAC"}, "USAC"),
        ({"Format": "AAC", "CodecID": "mp4a-40-42"}, "USAC"),
        ({"Format": "E-AC-3", "Format_AdditionalFeatures": "JOC", "Format_Commercial_IfAny": "Dolby Digital Plus with Dolby Atmos"}, "DDP"),
        ({"Format": "AAC", "Format_AdditionalFeatures": "LC", "CodecID": "mp4a-40-2"}, "AAC"),
    ],
)
def test_zenith_m4b_codec(track: dict[str, Any], codec: str) -> None:
    assert f" M4B {codec} 64kbps" in _name(_audiobook(mediainfo=_mediainfo(track)))


@pytest.mark.parametrize(
    ("edition", "expected"),
    [("Unabridged", ""), ("unabridged", ""), ("Abridged", "Abridged "), ("Unabridged, Anniversary Edition", "Anniversary Edition ")],
)
def test_zenith_audiobook_edition_leaves_out_unabridged(edition: str, expected: str) -> None:
    assert f"ENG {expected}{{Nora Reader}}" in _name(_audiobook(edition=edition))


def test_zenith_ebook_description_has_language_and_series() -> None:
    def description(meta: Meta) -> str:
        return asyncio.run(Zenith(CONFIG).get_description(meta))["description"]

    language = "[tr][td][b]Language[/b][/td][td]English[/td][/tr]"
    in_series = description(_book(book_series="Example Saga", book_series_index="3"))
    assert language in in_series
    assert "[tr][td][b]Series[/b][/td][td]Example Saga, Book 3[/td][/tr]" in in_series

    standalone = description(_book())
    assert language in standalone
    assert "Series" not in standalone
    assert language not in description(_audiobook())


def _upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *files: str, in_folder: bool = True, keep_folder: bool = False) -> tuple[bool, list[tuple[str, ...]], Meta]:
    """Fake an upload and return the files in the torrent Zenith would get."""
    folder = tmp_path / "Ada Example - Invented Novel (2020)"
    folder.mkdir()
    for name in (*files, "cover.jpg"):
        (folder / name).write_bytes(bytes(range(256)) * 400)
    books = [str(folder / name) for name in files]
    meta = _audiobook(base_dir=str(tmp_path / "ua"), uuid="release", path=str(folder) if in_folder else books[0], isdir=in_folder, filelist=books)
    # UA drops the folder around a single file by default.
    torrent = Torrent(path=folder if len(books) > 1 or keep_folder else books[0], private=True, piece_size=16384)
    torrent.generate()
    staging = tmp_path / "BASE.torrent"
    torrent.write(staging)
    manifest = TorrentManifest(meta.base_dir, meta.uuid)
    manifest.register(staging, "base", "generated", make_default=True)
    monkeypatch.setattr(UNIT3D, "upload", AsyncMock(return_value=True))

    result = asyncio.run(Zenith(CONFIG).upload(meta))

    selected = manifest.selected_path("ZENITH") or manifest.default_path("base")
    assert selected is not None
    return result, sorted(Path(str(file)).parts for file in Torrent.read(selected).files), meta


def test_zenith_wraps_a_single_m4b_in_its_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, files, _ = _upload(tmp_path, monkeypatch, "Invented Novel.m4b")
    assert result is True
    assert files == [("Ada Example - Invented Novel (2020)", "Invented Novel.m4b")]


@pytest.mark.parametrize(
    "names,options,expected",
    [
        (("Invented Novel.m4b",), {"in_folder": False}, [("Invented Novel.m4b",)]),
        (("Invented Novel.mp3",), {}, [("Invented Novel.mp3",)]),
        (("Invented Novel.m4b",), {"keep_folder": True}, [("Ada Example - Invented Novel (2020)", name) for name in ("Invented Novel.m4b", "cover.jpg")]),
        (("01.mp3", "02.mp3"), {}, [("Ada Example - Invented Novel (2020)", name) for name in ("01.mp3", "02.mp3", "cover.jpg")]),
    ],
)
def test_zenith_leaves_other_audiobook_torrents_alone(
    names: tuple[str, ...], options: dict[str, bool], expected: list[tuple[str, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, files, _ = _upload(tmp_path, monkeypatch, *names, **options)
    assert result is True
    assert files == expected


@pytest.mark.parametrize("failure", [None, OSError("unreadable torrent")])
def test_zenith_stops_when_the_m4b_cannot_be_wrapped(failure: Exception | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def wrap(*_args: Any) -> None:
        if failure:
            raise failure

    monkeypatch.setattr("src.trackers.UNIT3D.zenith.select_folder_variant", wrap)
    result, _, meta = _upload(tmp_path, monkeypatch, "Invented Novel.m4b")
    assert result is False
    assert "top-level folder" in meta.tracker_status["ZENITH"]["status_message"]
