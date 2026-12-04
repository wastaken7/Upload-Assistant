import asyncio

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.seedcore import SeedCore
from src.trackersetup import api_trackers, tracker_class_map


@pytest.fixture
def seedcore() -> SeedCore:
    return SeedCore({"DEFAULT": {}, "TRACKERS": {"SEEDCORE": {"api_key": "test-key"}}})


@pytest.mark.parametrize(
    ("metadata", "category_id", "type_id", "resolution_id"),
    [
        (Meta(category="MOVIE", type="WEBDL", resolution="1080p"), "1", "12", "3"),
        (Meta(category="MOVIE", type="REMUX", resolution="1080p", subtitle_languages=["ro-RO"]), "1", "13", "3"),
        (Meta(category="MOVIE", type="ENCODE", resolution="720p", audio_languages="English, Romanian"), "1", "13", "5"),
        (Meta(category="MOVIE", type="WEBDL", resolution="2160p"), "1", "20", "2"),
        (Meta(category="MOVIE", type="WEBDL", resolution="2160p", subtitle_languages=["Romanian (Forced)"]), "1", "19", "2"),
        (Meta(category="MOVIE", type="WEBDL", resolution="2160p", origin_country=["RO"], audio_languages=["Romanian"]), "1", "18", "2"),
        (Meta(category="MOVIE", type="DVDRIP", resolution="480p", sd=True), "1", "10", "8"),
        (Meta(category="MOVIE", type="DVDRIP", resolution="576p", sd=True, subtitle_languages=["rum"]), "1", "11", "6"),
        (Meta(category="MOVIE", type="DISC", resolution="2160p", is_disc="BDMV"), "1", "16", "2"),
        (Meta(category="MOVIE", type="DISC", resolution="1080p", is_disc="BDMV", bdinfo={"subtitles": ["Romanian"]}), "1", "17", "3"),
        (Meta(category="MOVIE", type="DISC", resolution="1080p", is_disc="BDMV", bdinfo={"audio": [{"language": "Romanian", "is_commentary": True}]}), "1", "16", "3"),
        (Meta(category="MOVIE", type="DVD", resolution="576i", is_disc="DVD", sd=True), "1", "14", "7"),
        (Meta(category="TV", type="WEBDL", resolution="1080p", tv_pack=True), "2", "21", "3"),
        (Meta(category="TV", type="WEBDL", resolution="1080p", tv_pack=True, subtitle_languages=["ron"]), "2", "22", "3"),
        (Meta(category="TV", type="HDTV", resolution="720p"), "2", "25", "5"),
        (Meta(category="TV", type="HDTV", resolution="720p", hardcoded_subs_language="română"), "2", "26", "5"),
        (Meta(category="TV", type="WEBRIP", resolution="480p", sd=True), "2", "23", "8"),
        (Meta(category="TV", type="WEBRIP", resolution="480p", sd=True, mediainfo={"media": {"track": [{"@type": "Text", "Language": "ro"}]}}), "2", "24", "8"),
        (Meta(category="TV", type="WEBDL", resolution="1080p", tv_pack=True, origin_country=["RO"]), "2", "27", "3"),
    ],
)
def test_seedcore_classification(seedcore: SeedCore, metadata: Meta, category_id: str, type_id: str, resolution_id: str) -> None:
    data = asyncio.run(seedcore.get_data(metadata, preview=True))

    assert (data["category_id"], data["type_id"], data["resolution_id"]) == (category_id, type_id, resolution_id)


@pytest.mark.parametrize(
    ("metadata", "name"),
    [
        (Meta(name="Fictional Film 2024 1080p WEB-DL DD+ 5.1 H.264-GRP", tag="-GRP"), "Fictional.Film.2024.1080p.WEB-DL.DD+5.1.H.264-GRP"),
        (
            Meta(name="Fictional Film 2024 1080p WEB-DL DD+ 5.1 H.264-GRP", tag="-GRP", audio_languages=["English", "Romanian"]),
            "Fictional.Film.2024.1080p.WEB-DL.DD+5.1.H.264.RoDubbed-GRP",
        ),
        (
            Meta(name="Fictional Film 2024 1080p BluRay DTS-HD MA 5.1 x264-GRP", tag="-GRP", audio_languages=["Romanian"], origin_country=["RO"]),
            "Fictional.Film.2024.1080p.BluRay.DTS-HD.MA.5.1.x264-GRP",
        ),
        (Meta(name="Fictional Film 2024 1080p WEB-DL AAC 2.0 H.264", audio_languages=["Romanian"]), "Fictional.Film.2024.1080p.WEB-DL.AAC2.0.H.264.RoDubbed"),
        (Meta(name="ignored", manual_name=" Custom.Name-GRP "), "Custom.Name-GRP"),
    ],
)
def test_seedcore_name(seedcore: SeedCore, metadata: Meta, name: str) -> None:
    assert asyncio.run(seedcore.get_name(metadata)) == {"name": name}


def test_seedcore_search_ignores_type_filter(seedcore: SeedCore) -> None:
    urls = asyncio.run(seedcore.get_search_urls(Meta(), [("tmdbId", "1"), ("resolutions[]", "3"), ("types[]", "12")]))

    assert urls == [("https://seedcore.net/api/torrents/filter", [("tmdbId", "1"), ("resolutions[]", "3")], False)]


def test_seedcore_type_mapping_and_registration(seedcore: SeedCore) -> None:
    mapping = asyncio.run(seedcore.get_type_id(Meta(), mapping_only=True))
    reverse = asyncio.run(seedcore.get_type_id(Meta(), reverse=True))

    assert mapping["HD-RO"] == "13"
    assert reverse["27"] == "TV FROM ROMANIA"
    assert asyncio.run(seedcore.get_type_id(Meta(category="MUSIC"))) == {"type_id": "0"}
    assert "SEEDCORE" in api_trackers
    assert tracker_class_map["SEEDCORE"] is SeedCore
    assert "YTS" in seedcore.banned_groups
