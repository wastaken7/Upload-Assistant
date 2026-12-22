# ruff: noqa: S101
import asyncio

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.asiancinema import AsianCinema


def _tracker() -> AsianCinema:
    return AsianCinema({"DEFAULT": {}, "TRACKERS": {"ASIANCINEMA": {}}})


@pytest.mark.parametrize("category, expected", [("MOVIE", "1"), ("TV", "2"), ("MUSIC", "3")])
def test_category_ids(category: str, expected: str) -> None:
    tracker = _tracker()
    assert category in tracker.supported_categories
    assert asyncio.run(tracker.get_category_id(Meta(category=category))) == {"category_id": expected}


@pytest.mark.parametrize(
    "meta, expected",
    [
        (Meta(type="DISC"), "1"),
        (Meta(type="REMUX"), "7"),
        (Meta(type="WEBDL"), "9"),
        (Meta(type="HDTV", source="SDTV"), "13"),
        (Meta(type="HDTV"), "17"),
        (Meta(type="HDTV", source="UHDTV"), "19"),
        (Meta(category="MUSIC", format="FLAC"), "15"),
        (Meta(type="ENCODE"), "0"),
    ],
)
def test_type_ids(meta: Meta, expected: str) -> None:
    assert asyncio.run(_tracker().get_type_id(meta)) == {"type_id": expected}


def test_mapping_modes_and_existing_resolutions() -> None:
    tracker = _tracker()
    assert asyncio.run(tracker.get_category_id(Meta(), reverse=True))["3"] == "MUSIC"
    assert asyncio.run(tracker.get_type_id(Meta(), mapping_only=True))["UHDTV"] == "19"
    assert asyncio.run(tracker.get_type_id(Meta(), type="SDTV")) == {"type_id": "13"}
    assert asyncio.run(tracker.get_resolution_id(Meta(resolution="1080p"))) == {"resolution_id": "2"}


def _bdmv_meta(**overrides: object) -> Meta:
    discs = [
        {"type": "BDMV", "name": "DISC_1", "summary": "Disc Title: Fictional Story Disc 1\nPlaylist: 00800.MPLS"},
        {"type": "BDMV", "name": "DISC_2", "summary": "Disc Title: Fictional Story Disc 2\nPlaylist: 00801.MPLS"},
        {"type": "BDMV", "name": "DISC_3", "summary": "Disc Title: Fictional Story Disc 3\nPlaylist: 00802.MPLS"},
    ]
    values: dict[str, object] = {"is_disc": "BDMV", "bdinfo": {"label": "DISC_1"}, "discs": discs}
    values.update(overrides)
    return Meta(**values)


def test_bdinfo_field_holds_every_disc_summary() -> None:
    bdinfo = asyncio.run(_tracker().get_bdinfo(_bdmv_meta()))["bdinfo"]
    assert bdinfo == "\n\n".join(f"Disc Title: Fictional Story Disc {n}\nPlaylist: 0080{n - 1}.MPLS" for n in (1, 2, 3))


def test_single_disc_bdinfo_reads_the_summary_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.trackers.UNIT3D import UNIT3D

    async def base_bdinfo(_self: UNIT3D, _meta: Meta) -> dict[str, str]:
        return {"bdinfo": "from file"}

    monkeypatch.setattr(UNIT3D, "get_bdinfo", base_bdinfo)
    meta = _bdmv_meta()
    meta.discs = meta.discs[:1]
    assert asyncio.run(_tracker().get_bdinfo(meta)) == {"bdinfo": "from file"}


@pytest.mark.parametrize("disc_count, disc_bdinfo", [(3, False), (1, True)])
def test_description_leaves_later_disc_bdinfo_to_the_bdinfo_field(monkeypatch: pytest.MonkeyPatch, disc_count: int, disc_bdinfo: bool) -> None:
    from src.get_desc import DescriptionBuilder

    calls: list[dict[str, object]] = []

    async def generator(_self: DescriptionBuilder, _meta: Meta, **kwargs: object) -> str:
        calls.append(kwargs)
        return "description"

    monkeypatch.setattr(DescriptionBuilder, "general_description_generator", generator)
    meta = _bdmv_meta()
    meta.discs = meta.discs[:disc_count]
    assert asyncio.run(_tracker().get_description(meta)) == {"description": "description"}
    assert calls == [{"disc_bdinfo": disc_bdinfo, "mediainfo": False, "nfo": False}]


def _movie(**overrides: object) -> Meta:
    fields: dict[str, object] = {
        "category": "MOVIE",
        "type": "WEBDL",
        "source": "Web",
        "title": "Paper Lantern",
        "original_title": "紙の灯籠",
        "year": 2019,
        "resolution": "1080p",
        "audio": "AAC 2.0",
        "video_codec": "AVC",
        "video_encode": " H.264",
        "tag": "-TESTGROUP",
        "original_language": "ja",
        "audio_languages": ["Japanese"],
        "subtitle_languages": ["English", "Japanese"],
        "language_checked": True,
    }
    fields.update(overrides)
    return Meta(**fields)


def _show(**overrides: object) -> Meta:
    fields: dict[str, object] = {"category": "TV", "title": "Harbor Street", "original_title": "港通り", "search_year": "2019", "season": "S01"}
    fields.update(overrides)
    return _movie(**fields)


def _disc(**overrides: object) -> Meta:
    fields: dict[str, object] = {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "region": "JPN", "audio": "DTS-HD MA 5.1", "tag": ""}
    fields.update(overrides)
    return _movie(**fields)


def _dvd(**overrides: object) -> Meta:
    fields: dict[str, object] = {"is_disc": "DVD", "source": "NTSC", "dvd_size": "DVD9", "resolution": "480p", "region": "HKG", "video_codec": "MPEG-2", "audio": "DD 5.1"}
    fields.update(overrides)
    return _disc(**fields)


def _name(meta: Meta) -> str:
    return asyncio.run(_tracker().get_name(meta))["name"]


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (_movie(), "Paper Lantern / 紙の灯籠 2019 1080p WEB-DL AAC2.0 H.264-TESTGROUP"),
        (
            _show(service="NF", resolution="2160p", audio="DD+ 5.1 Atmos", hdr="DV HDR", video_codec="HEVC", video_encode=" H.265"),
            "Harbor Street / 港通り S01 2160p NF WEB-DL DD+5.1 DoVi HDR HEVC-TESTGROUP",
        ),
        (_show(episode="E04", type="HDTV", source="HDTV", audio="DD 5.1", resolution="1080i"), "Harbor Street / 港通り S01E04 1080i HDTV DD5.1 H.264-TESTGROUP"),
        (_movie(type="HDTV", source="HDTV", video_codec="MPEG-2", video_encode=" "), "Paper Lantern / 紙の灯籠 2019 1080p HDTV AAC2.0 MPEG-2-TESTGROUP"),
        (
            _movie(type="REMUX", source="BluRay", uhd="UHD", resolution="2160p", hdr="DV", video_codec="HEVC", audio="DTS-HD MA 5.1"),
            "Paper Lantern / 紙の灯籠 2019 2160p Remux HEVC DoVi DTS-HD MA 5.1-TESTGROUP",
        ),
        (
            _movie(type="REMUX", source="NTSC DVD", resolution="480p", video_codec="MPEG-2", audio="DD 2.0"),
            "Paper Lantern / 紙の灯籠 2019 480p Remux MPEG-2 DD 2.0-TESTGROUP",
        ),
        (
            _disc(region="KOR", uhd="UHD", resolution="2160p", hdr="DV HDR", video_codec="HEVC", audio="TrueHD 7.1 Atmos"),
            "Paper Lantern / 紙の灯籠 2019 2160p KOR UHD Blu-ray HEVC TrueHD 7.1",
        ),
        (_disc(three_d="3D", audio="DTS:X 7.1"), "Paper Lantern / 紙の灯籠 2019 1080p JPN 3D Blu-ray AVC DTS-HD MA 7.1"),
        (_dvd(), "Paper Lantern / 紙の灯籠 2019 480p HKG DVD NTSC DD 5.1"),
        (_dvd(audio="2.0"), "Paper Lantern / 紙の灯籠 2019 480p HKG DVD NTSC MPEG 2.0"),
    ],
)
def test_names_follow_the_titling_convention(meta: Meta, expected: str) -> None:
    assert _name(meta) == expected


@pytest.mark.parametrize("label", ["Dual-Audio", "MULTI"])
def test_names_carry_no_multiple_audio_label(label: str) -> None:
    meta = _show(service="CR", audio=f"{label} DD+ 2.0", audio_languages=["Japanese", "English"])
    assert _name(meta) == "Harbor Street / 港通り S01 1080p CR WEB-DL DD+2.0 H.264-TESTGROUP"


@pytest.mark.parametrize("repack", ["REPACK2", "PROPER"])
def test_names_keep_the_edition_and_repack_but_not_hybrid(repack: str) -> None:
    meta = _movie(repack=repack, webdv=True, edition="Extended")
    assert _name(meta) == f"Paper Lantern / 紙の灯籠 2019 Extended {repack} 1080p WEB-DL AAC2.0 H.264-TESTGROUP"


def test_season_pack_part_follows_the_season() -> None:
    assert _name(_show(part="Part 2")) == "Harbor Street / 港通り S01 Part 2 1080p WEB-DL AAC2.0 H.264-TESTGROUP"


def test_movie_titles_come_from_imdb() -> None:
    meta = _movie(imdb_info={"title": "The Paper Lantern", "aka": "Kami no Toro", "year": 2018})
    assert _name(meta).startswith("The Paper Lantern / 紙の灯籠 2018 1080p ")


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"original_title": "Paper Lantern"}, "Paper Lantern 2019 "),
        ({"original_title": ""}, "Paper Lantern 2019 "),
        ({"no_aka": True}, "Paper Lantern 2019 "),
        ({"original_title": "فانوس کاغذی"}, "Paper Lantern / فانوس کاغذی\u200e 2019 "),
    ],
)
def test_original_title(overrides: dict[str, object], expected: str) -> None:
    assert _name(_movie(**overrides)).startswith(expected)


@pytest.mark.parametrize(
    ("overrides", "tag"),
    [
        ({}, ""),
        ({"subtitle_languages": []}, " [No subs]"),
        ({"subtitle_languages": None}, " [No subs]"),
        ({"subtitle_languages": ["Japanese"]}, " [Jpn subs only]"),
        ({"subtitle_languages": "Chinese"}, " [Chn subs only]"),
        ({"subtitle_languages": ["Korean"]}, " [Kor subs only]"),
        ({"subtitle_languages": ["Japanese", "Korean"]}, " [No Eng subs]"),
        ({"subtitle_languages": [], "audio_languages": ["English"]}, ""),
        ({"subtitle_languages": [], "audio_languages": ["Japanese", "English"]}, " [No subs]"),
        ({"subtitle_languages": [], "audio_languages": ["English"], "audio": "Dubbed AAC 2.0"}, " [Eng dub only]"),
        ({"subtitle_languages": ["English"], "hardcoded_subs": True}, " [Eng Hardsubs]"),
        ({"subtitle_languages": ["Chinese"], "hardcoded_subs": True}, " [Chn Hardsubs only]"),
    ],
)
def test_language_tag(overrides: dict[str, object], tag: str) -> None:
    assert _name(_movie(**overrides)) == f"Paper Lantern / 紙の灯籠 2019 1080p WEB-DL AAC2.0 H.264-TESTGROUP{tag}"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Test Artist - Test Album 2018 WEB FLAC 24-bit 48 kHz", "Test Artist - Test Album 2018 WEB FLAC 24bit/48kHz"),
        ("Test Artist - Test Album 1996 CD FLAC 16-bit 44.1 kHz", "Test Artist - Test Album 1996 CD FLAC"),
        ("Test Artist - Test Album 1984 Vinyl FLAC", "Test Artist - Test Album 1984 Vinyl FLAC"),
        ("Test Artist - Test Album 2018 WEB FLAC 24-bit 48 kHz-TESTGROUP", "Test Artist - Test Album 2018 WEB FLAC 24bit/48kHz-TESTGROUP"),
        ("Test Artist - Test Album 1996 CD FLAC 16-bit 44.1 kHz-TESTGROUP", "Test Artist - Test Album 1996 CD FLAC-TESTGROUP"),
    ],
)
def test_music_names(name: str, expected: str) -> None:
    assert _name(Meta(category="MUSIC", name=name)) == expected


def test_manual_name_is_used_as_given() -> None:
    assert _name(_show(manual_name=" Harbor Street S01 Dual-Audio ")) == "Harbor Street S01 Dual-Audio"
