# ruff: noqa: S101
import asyncio

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.yuscene import YUSCENE


def _meta(**overrides: object) -> Meta:
    fields: dict[str, object] = {
        "category": "MOVIE",
        "type": "WEBDL",
        "title": "Tmdb Feature",
        "year": 2024,
        "resolution": "1080p",
        "service": "AMZN",
        "source": "WEB",
        "audio": "DD+ 5.1",
        "video_codec": "AVC",
        "video_encode": "H.264",
        "tag": "-TESTGROUP",
        "audio_languages": ["English"],
        "original_language": "en",
        "language_checked": True,
        "name": "Tmdb Feature 2024 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP",
        "imdb_info": {"title": "Imdb Feature", "aka": "", "year": 2024},
    }
    fields.update(overrides)
    return Meta(**fields)


def _show(**overrides: object) -> Meta:
    fields: dict[str, object] = {
        "category": "TV",
        "title": "Tmdb Show",
        "year": 2019,
        "search_year": "2019",
        "season": "S01",
        "episode": "E02",
        "imdb_info": {"title": "Imdb Show", "aka": "Imdb Original", "year": 2019},
    }
    fields.update(overrides)
    return _meta(**fields)


def _name(meta: Meta) -> str:
    return asyncio.run(YUSCENE({"DEFAULT": {}, "TRACKERS": {"YUSCENE": {}}}).get_name(meta))["name"]


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (_meta(), "Imdb Feature 2024 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP"),
        (
            _meta(aka="AKA Tmdb Original", imdb_info={"title": "Imdb Feature", "aka": "Imdb Original", "year": 2023}),
            "Imdb Feature AKA Imdb Original 2024 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP",
        ),
        (_meta(aka="AKA Tmdb Original", imdb_info={}), "Tmdb Feature AKA Tmdb Original 2024 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP"),
    ],
)
def test_yuscene_uses_imdb_title_with_tmdb_year(meta: Meta, expected: str) -> None:
    assert _name(meta) == expected


@pytest.mark.parametrize(
    ("series_name", "expected"),
    [
        ("Tmdb Show (2019)", "Imdb Show AKA Imdb Original 2019 S01E02 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP"),
        ("Tmdb Show", "Imdb Show AKA Imdb Original S01E02 1080p AMZN WEB-DL DD+ 5.1 H.264-TESTGROUP"),
    ],
)
def test_yuscene_tv_year_follows_tvdb_title(series_name: str, expected: str) -> None:
    assert _name(_show(tvdb_episode_data={"series_name": series_name})) == expected


def test_yuscene_keeps_cut_and_drops_edition() -> None:
    meta = _meta(type="ENCODE", source="BluRay", video_encode="x264", edition="Extended 4K Remaster")

    assert _name(meta) == "Imdb Feature 2024 Extended 1080p BluRay DD+ 5.1 x264-TESTGROUP"


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (
            _meta(type="REMUX", source="NTSC DVD", resolution="480i", video_codec="MPEG-2", audio="DD 5.1"),
            "Imdb Feature 2024 NTSC DVD REMUX DD 5.1-TESTGROUP",
        ),
        (
            _meta(type="DVDRIP", source="NTSC", resolution="480p", audio="DD 5.1", video_encode="x264"),
            "Imdb Feature 2024 DVDRip DD 5.1 x264-TESTGROUP",
        ),
    ],
)
def test_yuscene_omits_resolution_and_codec_for_dvd_sources(meta: Meta, expected: str) -> None:
    assert _name(meta) == expected


@pytest.mark.parametrize(
    ("overrides", "audio"),
    [
        ({"audio_languages": ["Japanese", "French"], "original_language": "ko"}, "Dual-Audio DD+ 5.1"),
        ({"audio": "Dual-Audio DD+ 5.1", "audio_languages": ["Japanese", "English"], "original_language": "ja"}, "Dual-Audio DD+ 5.1"),
        ({"audio": "MULTI DD+ 5.1", "audio_languages": ["Japanese", "English", "French"], "original_language": "ja"}, "Multi-Audio DD+ 5.1"),
        ({"audio": "Dubbed DD+ 5.1", "original_language": "ja"}, "DD+ 5.1"),
        ({"audio_languages": ["Japanese", "French"], "no_dual": True}, "DD+ 5.1"),
        # --dual-audio with a single known language.
        ({"audio": "Dual-Audio DD+ 5.1"}, "Dual-Audio DD+ 5.1"),
    ],
)
def test_yuscene_dub_label_counts_audio_languages(overrides: dict[str, object], audio: str) -> None:
    assert _name(_meta(**overrides)) == f"Imdb Feature 2024 1080p AMZN WEB-DL {audio} H.264-TESTGROUP"


def test_yuscene_discs_carry_no_dub_label() -> None:
    meta = _meta(type="DISC", is_disc="BDMV", source="Blu-ray", region="USA", audio="DTS-HD MA 5.1", audio_languages=["English", "French"])

    assert _name(meta) == "Imdb Feature 2024 1080p USA Blu-ray AVC DTS-HD MA 5.1-TESTGROUP"


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        (
            {"is_disc": "BDMV", "source": "Blu-ray", "distributor": "CRITERION", "edition": "Criterion"},
            "Imdb Feature 2024 1080p Criterion USA Blu-ray AVC DTS-HD MA 5.1-TESTGROUP",
        ),
        (
            {"is_disc": "DVD", "source": "NTSC", "dvd_size": "DVD9", "resolution": "480i", "distributor": "THE CRITERION COLLECTION"},
            "Imdb Feature 2024 Criterion USA NTSC DVD9 DTS-HD MA 5.1-TESTGROUP",
        ),
        (
            {"is_disc": "BDMV", "source": "Blu-ray", "distributor": "Imaginary Label"},
            "Imdb Feature 2024 1080p Imaginary Label USA Blu-ray AVC DTS-HD MA 5.1-TESTGROUP",
        ),
    ],
)
def test_yuscene_discs_name_the_distributor(overrides: dict[str, object], expected: str) -> None:
    assert _name(_meta(type="DISC", region="USA", audio="DTS-HD MA 5.1", **overrides)) == expected


def test_yuscene_remux_leaves_the_distributor_out() -> None:
    meta = _meta(type="REMUX", source="BluRay", audio="DTS-HD MA 5.1", distributor="CRITERION")

    assert _name(meta) == "Imdb Feature 2024 1080p BluRay REMUX AVC DTS-HD MA 5.1-TESTGROUP"


@pytest.mark.parametrize("meta", [_meta(category="GAME"), _meta(type="")])
def test_yuscene_keeps_generic_name_outside_the_guide(meta: Meta) -> None:
    assert _name(meta) == meta.name


def test_yuscene_keeps_manual_name() -> None:
    assert _name(_meta(manual_name="Tmdb Feature 2024 Custom-GRP")) == "Tmdb Feature 2024 Custom-GRP"
