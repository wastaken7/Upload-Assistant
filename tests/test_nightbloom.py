"""Nightbloom tracker tests."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from src.meta import Meta
from src.trackers import naming
from src.trackers.UNIT3D import UNIT3D
from src.trackers.UNIT3D.nightbloom import Nightbloom
from src.trackersetup import tracker_class_map


def tracker(**options) -> Nightbloom:
    return Nightbloom({"DEFAULT": {}, "TRACKERS": {"NIGHTBLOOM": options}})


def test_registered_under_its_full_name_and_nig_alias():
    assert tracker_class_map["NIGHTBLOOM"] is Nightbloom  # noqa: S101
    assert Nightbloom.display_name == "Nightbloom"  # noqa: S101
    assert Meta().canonical_tracker_name("nig") == "NIGHTBLOOM"  # noqa: S101


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"category": "MOVIE"}, "1"),
        ({"category": "TV"}, "2"),
        ({"category": "TV", "anime": True}, "6"),
        ({"category": "MOVIE", "anime": True}, "1"),
    ],
)
def test_category_ids(fields, expected):
    assert asyncio.run(tracker().get_category_id(Meta(**fields)))["category_id"] == expected  # noqa: S101


@pytest.mark.parametrize(
    ("meta_type", "expected"),
    [("DISC", "1"), ("REMUX", "2"), ("ENCODE", "3"), ("WEBDL", "4"), ("WEBRIP", "5"), ("HDTV", "6")],
)
def test_type_ids(meta_type, expected):
    assert asyncio.run(tracker().get_type_id(Meta(type=meta_type)))["type_id"] == expected  # noqa: S101


@pytest.mark.parametrize(
    ("resolution", "expected"),
    [
        ("4320p", "1"),
        ("2160p", "2"),
        ("1080p", "3"),
        ("1080i", "4"),
        ("720p", "5"),
        ("576p", "6"),
        ("576i", "7"),
        ("480p", "8"),
        ("480i", "9"),
        ("OTHER", "10"),
    ],
)
def test_resolution_ids(resolution, expected):
    assert asyncio.run(tracker().get_resolution_id(Meta(resolution=resolution)))["resolution_id"] == expected  # noqa: S101


def test_upload_sends_only_the_fields_of_the_sites_own_form(monkeypatch):
    async def stock_data(_self, _meta, **_options):
        return {
            "name": "Example 2020 1080p BluRay x264-GRP",
            "category_id": "1",
            "type_id": "3",
            "resolution_id": "3",
            "anonymous": "0",
            "featured": "1",
            "free": "100",
            "doubleup": "1",
            "sticky": "1",
            "internal": "0",
            "stream": "0",
            "sd": "0",
            "exclusive": "1",
            "mod_queue_opt_in": "0",
        }

    monkeypatch.setattr(UNIT3D, "get_data", stock_data)

    data = asyncio.run(tracker(featured=True, free=True).get_data(Meta(category="MOVIE")))

    assert data == {  # noqa: S101
        "name": "Example 2020 1080p BluRay x264-GRP",
        "category_id": "1",
        "type_id": "3",
        "resolution_id": "3",
        "anonymous": "0",
    }


def _meta(**overrides) -> Meta:
    fields = {
        "category": "MOVIE",
        "type": "ENCODE",
        "title": "Spirited Away",
        "year": 2001,
        "resolution": "1080p",
        "source": "BluRay",
        "audio": "DTS-HD MA 5.1",
        "video_codec": "AVC",
        "video_encode": "x264",
        "tag": "-GROUP",
        "audio_languages": ["English"],
        "original_language": "en",
        "language_checked": True,
    }
    fields.update(overrides)
    return Meta(**fields)


def _name(meta: Meta) -> str:
    return asyncio.run(tracker().get_name(meta))["name"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {
                "type": "REMUX",
                "title": "Blade Runner 2049",
                "year": 2017,
                "resolution": "2160p",
                "uhd": "UHD",
                "hdr": "DV HDR",
                "video_codec": "HEVC",
                "audio": "TrueHD 7.1 Atmos",
            },
            "Blade Runner 2049 2017 2160p UHD BluRay REMUX DV HDR HEVC TrueHD 7.1 Atmos-GROUP",
        ),
        (
            {
                "type": "REMUX",
                "title": "Wrong Turn 6: Last Resort",
                "aka": "AKA Wrong Turn VI",
                "year": 2014,
                "webdv": True,
                "resolution": "2160p",
                "uhd": "UHD",
                "hdr": "HDR",
                "video_codec": "HEVC",
                "tag": "-FraMeSToR",
            },
            "Wrong Turn 6: Last Resort AKA Wrong Turn VI 2014 Hybrid 2160p UHD BluRay REMUX HDR HEVC DTS-HD MA 5.1-FraMeSToR",
        ),
        (
            {"title": "Movie", "year": 2024, "repack": "REPACK", "audio": "DD+ 5.1", "hdr": "HDR", "video_encode": "x265"},
            "Movie 2024 REPACK 1080p BluRay DD+ 5.1 HDR x265-GROUP",
        ),
        ({}, "Spirited Away 2001 1080p BluRay DTS-HD MA 5.1 x264-GROUP"),
        (
            {
                "type": "DISC",
                "is_disc": "BDMV",
                "source": "Blu-ray",
                "uhd": "UHD",
                "resolution": "2160p",
                "region": "USA",
                "hdr": "DV HDR",
                "video_codec": "HEVC",
                "audio": "TrueHD 7.1 Atmos",
            },
            "Spirited Away 2001 2160p USA UHD BluRay DV HDR HEVC TrueHD 7.1 Atmos-GROUP",
        ),
        (
            {"type": "REMUX", "source": "NTSC DVD", "resolution": "480i", "video_codec": "MPEG-2", "audio": "DD 2.0"},
            "Spirited Away 2001 480i NTSC DVD REMUX MPEG-2 DD 2.0-GROUP",
        ),
        (
            {"type": "WEBDL", "source": "WEB", "service": "AMZN", "audio": "MULTI DD+ 5.1", "video_encode": "H.264", "audio_languages": ["English", "French", "German"]},
            "Spirited Away 2001 1080p AMZN WEB-DL MULTi DD+ 5.1 H.264-GROUP",
        ),
        (
            {"title": "Shoplifters", "year": 2018, "audio_languages": ["Japanese"], "subtitle_languages": ["English"], "original_language": "ja"},
            "Shoplifters 2018 JAPANESE 1080p BluRay DTS-HD MA 5.1 x264-GROUP",
        ),
        ({"tag": ""}, "Spirited Away 2001 1080p BluRay DTS-HD MA 5.1 x264-NoGrp"),
        (
            {
                "type": "DISC",
                "is_disc": "BDMV",
                "source": "Blu-ray",
                "region": "JPN",
                "audio_languages": ["Japanese"],
                "subtitle_languages": ["English"],
                "original_language": "ja",
            },
            "Spirited Away 2001 JAPANESE 1080p JPN BluRay AVC DTS-HD MA 5.1-GROUP",
        ),
        (
            {"audio": "Dual-Audio FLAC 2.0", "audio_languages": ["Japanese", "English"], "original_language": "ja"},
            "Spirited Away 2001 1080p BluRay Dual-Audio FLAC 2.0 x264-GROUP",
        ),
        (
            {"audio": "Dual-Audio DD 5.1", "audio_languages": ["Japanese", "Korean"], "subtitle_languages": ["English"], "original_language": "ja"},
            "Spirited Away 2001 JAPANESE 1080p BluRay DD 5.1 x264-GROUP",
        ),
        ({"audio": "Dubbed DD 5.1", "original_language": "ja"}, "Spirited Away 2001 1080p BluRay DD 5.1 x264-GROUP"),
        (
            {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "JPN", "audio_languages": ["Japanese", "English"], "original_language": "ja"},
            "Spirited Away 2001 1080p JPN BluRay AVC Dual-Audio DTS-HD MA 5.1-GROUP",
        ),
        (
            {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "USA", "audio_languages": ["English", "French", "Spanish"]},
            "Spirited Away 2001 1080p USA BluRay AVC MULTi DTS-HD MA 5.1-GROUP",
        ),
        (
            {
                "type": "DISC",
                "is_disc": "BDMV",
                "source": "Blu-ray",
                "region": "JPN",
                "audio_languages": ["Japanese", "Korean"],
                "subtitle_languages": ["English"],
                "original_language": "ja",
            },
            "Spirited Away 2001 JAPANESE 1080p JPN BluRay AVC DTS-HD MA 5.1-GROUP",
        ),
        (
            {
                "type": "DISC",
                "is_disc": "BDMV",
                "source": "Blu-ray",
                "region": "JPN",
                "audio_languages": ["Japanese", "English"],
                "original_language": "ja",
                "no_dual": True,
            },
            "Spirited Away 2001 1080p JPN BluRay AVC DTS-HD MA 5.1-GROUP",
        ),
        (
            {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "USA", "audio_languages": ["English", "Undetermined"]},
            "Spirited Away 2001 1080p USA BluRay AVC DTS-HD MA 5.1-GROUP",
        ),
        (
            {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "USA", "audio_languages": ["English", "French", "Undetermined"]},
            "Spirited Away 2001 1080p USA BluRay AVC Dual-Audio DTS-HD MA 5.1-GROUP",
        ),
    ],
)
def test_movie_titles_follow_the_naming_guide(fields, expected):
    assert _name(_meta(**fields)) == expected  # noqa: S101


@pytest.fixture
def tmdb_tv(monkeypatch):
    async def tmdb_title(_self, meta):
        return meta.title

    monkeypatch.setattr(Nightbloom, "_tmdb_en_title", tmdb_title)
    homonym = AsyncMock(return_value=False)
    monkeypatch.setattr(naming, "tmdb_tv_title_has_homonym", homonym)
    return homonym


@pytest.mark.usefixtures("tmdb_tv")
def test_tv_episode_title_follows_the_naming_guide():
    meta = _meta(
        category="TV",
        type="WEBDL",
        title="The Bear",
        year=2022,
        search_year="2022",
        season="S03",
        episode="E01",
        source="WEB",
        service="DSNP",
        audio="DD+ 5.1",
        video_encode="H.264",
    )

    assert _name(meta) == "The Bear S03E01 1080p DSNP WEB-DL DD+ 5.1 H.264-GROUP"  # noqa: S101


def test_tv_title_keeps_the_year_when_another_show_has_the_name(tmdb_tv):
    tmdb_tv.return_value = True
    meta = _meta(category="TV", type="WEBDL", title="Matlock", year=2024, season="S01", source="WEB", service="AMZN", audio="DD+ 5.1", video_encode="H.264")

    assert _name(meta) == "Matlock 2024 S01 1080p AMZN WEB-DL DD+ 5.1 H.264-GROUP"  # noqa: S101


@pytest.mark.usefixtures("tmdb_tv")
def test_anime_title_has_no_language_label():
    meta = _meta(
        category="TV",
        anime=True,
        title="Angel Beats!",
        year=2010,
        season="S01",
        episode="E01",
        repack="REPACK",
        audio="FLAC 2.0",
        audio_languages=["Japanese"],
        subtitle_languages=["English"],
        original_language="ja",
        tag="-UTW",
    )

    assert _name(meta) == "Angel Beats! S01E01 REPACK 1080p BluRay FLAC 2.0 x264-UTW"  # noqa: S101


def test_manual_name_is_kept():
    assert _name(_meta(manual_name=" Custom Name-GRP ")) == "Custom Name-GRP"  # noqa: S101


def _checks(**fields) -> bool:
    return asyncio.run(tracker().get_additional_checks(_meta(**fields)))


@pytest.mark.parametrize(
    ("fields", "allowed"),
    [
        ({"tag": "-EVO", "type": "ENCODE"}, False),
        ({"tag": "-EVO", "type": "WEBDL"}, True),
        ({"tag": "-HiDt", "hdr": "DV HDR"}, False),
        ({"tag": "-HiDt", "hdr": "HDR"}, True),
        ({"audio_languages": ["Japanese"], "subtitle_languages": ["Japanese"]}, False),
        ({"audio_languages": ["Japanese"], "subtitle_languages": ["English"]}, True),
        ({"audio_languages": ["Japanese"], "subtitle_languages": "English"}, True),
        ({"audio_languages": [], "subtitle_languages": []}, True),
        ({"audio_languages": [], "subtitle_languages": ["Spanish"]}, True),
        ({"audio_languages": ["Japanese"], "subtitle_languages": []}, False),
    ],
)
def test_additional_checks(fields, allowed):
    assert _checks(**fields) is allowed  # noqa: S101


def test_banned_groups_come_from_the_wiki():
    assert {"FGT", "CBB", "CherryBomB", "TGx", "TGALAXY", "D3US", "B3LLUM"} <= set(Nightbloom.banned_groups)  # noqa: S101
    assert {"EVO", "HiDt"}.isdisjoint(Nightbloom.banned_groups)  # noqa: S101
