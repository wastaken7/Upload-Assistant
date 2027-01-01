"""Regression tests for release-group extraction."""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import prep_helpers
from src.get_name import NameManager
from src.getseasonep import SeasonEpisodeManager
from src.meta import Meta
from src.tags import get_tag


@pytest.mark.parametrize("season_pack_check", [False, True])
@pytest.mark.asyncio
async def test_zr_terminal_hyphen_preserved(season_pack_check):
    filename = "Example Show S01E01 2005 1080p Bluray REMUX AVC DTS-HD MA 2.0 Dual Audio -ZR-.mkv"
    meta = Meta(category="TV", anime=True, uuid=filename)
    assert await get_tag(filename, meta, season_pack_check=season_pack_check) == "-ZR-"


@pytest.mark.asyncio
async def test_zr_season_file_fallback():
    filename = "Example Show S01E01 2005 1080p Bluray REMUX AVC DTS-HD MA 2.0 Dual Audio -ZR-.mkv"
    meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Example Show S01 USBD Remux")
    assert await get_tag(filename, meta, season_pack_check=True) == "-ZR-"


@pytest.mark.asyncio
async def test_zr_generic_season_folder():
    files = [f"Example Show S01E{n:02} 1080p BluRay -ZR-.mkv" for n in (1, 2)]
    meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Example Show S01 USBD Remux", filelist=files)
    assert await get_tag(files[0], meta) == "-ZR-"
    meta.filelist = [files[0], "Example Show S01E02 1080p BluRay -Other.mkv"]
    assert await get_tag(files[0], meta) == ""
    assert await get_tag(meta.filelist[1], meta, season_pack_check=True) == "-Other"


@pytest.mark.asyncio
async def test_zr_generic_season_folder_ignores_extras():
    files = [f"Another Show S01E{n:02} 2011 1080p Bluray REMUX AVC AAC 2.0 Dual Audio -ZR-.mkv" for n in (1, 2)]
    meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Another Show S01 Remux", filelist=[*files, "NCED #02.mkv", "NCOP #02.mkv"])
    assert await get_tag(files[0], meta) == "-ZR-"
    assert await get_tag("NCED #02.mkv", meta, season_pack_check=True) == ""


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("Example Film 2010 1080p BluRay DD 5.1 x264-D-Z0N3.mkv", "-D-Z0N3"),
        ("Example.Film.2010.1080p.BluRay.DD.5.1.x264-D-Z0N3.mkv", "-D-Z0N3"),
        ("Example Film 2010 1080p BluRay DD 5.1 x264-Z0N3.mkv", "-D-Z0N3"),
        ("Example Film 2010 1080p BluRay DD 5.1 x264-D-Z0N3 [extra].mkv", "-D-Z0N3"),
        ("Example Film (2026) (1080p BluRay x265 SDR DDP 5.1 English - Encoder HONE).mkv", "-Encoder HONE"),
        ("Example Film (2026) (2160p WEB-DL H265 DV HDR DDP Atmos 5.1 English - HONE).mkv", "-HONE"),
        ("Example.Film.2026.1080p.WEB-DL.DDP5.1.H.264-HONE.mkv", "-HONE"),
    ],
)
@pytest.mark.asyncio
async def test_nonstandard_release_groups(filename, expected):
    assert await get_tag(filename, Meta(category="MOVIE", uuid=filename)) == expected


@pytest.mark.asyncio
async def test_hone_encoder_season_folder():
    folder = "Example Show (2013) S01 (1080p BluRay x265 SDR OPUS 5.1 DUAL - Encoder HONE)"
    meta = Meta(category="TV", tv_pack=True, uuid=folder)
    assert await get_tag(folder, meta) == "-Encoder HONE"


@pytest.mark.asyncio
async def test_generic_season_folder_infers_nonstandard_group():
    files = [f"Example Show (2013) S01E{n:02} (1080p BluRay x265 SDR OPUS 5.1 DUAL - Encoder HONE).mkv" for n in (1, 2)]
    meta = Meta(category="TV", tv_pack=True, uuid="Example Show S01", filelist=files)
    assert await get_tag(files[0], meta) == "-Encoder HONE"
    meta.filelist = [files[0], "Example Show S01E02 1080p BluRay -ZR-.mkv"]
    assert await get_tag(files[0], meta) == ""


@pytest.mark.parametrize(
    "filename",
    [
        "Movie.2005.1080p.WEB-DL.mkv",
        "Movie.2005.1080p.Blu-ray.mkv",
    ],
)
@pytest.mark.asyncio
async def test_technical_hyphens_are_not_release_group_separators(filename):
    tag = await get_tag(filename, Meta(category="MOVIE", uuid=filename))

    assert tag == ""


@pytest.mark.parametrize(
    "filename",
    [
        "Example.Movie.2017.2160p.HDR.WEB.h265-DUAL.mkv",
        "Example.Movie.2017.1080p.WEB.h264-MULTI.mkv",
    ],
)
@pytest.mark.asyncio
async def test_audio_language_markers_are_not_release_groups(filename):
    tag = await get_tag(filename, Meta(category="MOVIE", uuid=filename))

    assert tag == ""


@pytest.mark.asyncio
async def test_dts_hd_audio_is_not_treated_as_a_release_group():
    filename = "Example Movie 2005 1080p BluRay REMUX AVC DTS-HD MA 5.1.mkv"
    tag = await get_tag(filename, Meta(category="MOVIE", uuid=filename))

    assert tag == ""

    name_meta = Meta(
        category="MOVIE",
        type="REMUX",
        source="BluRay",
        title="Example Movie",
        year=2005,
        resolution="1080p",
        uhd="",
        video_codec="AVC",
        audio="DTS-HD MA 5.1",
        tag=tag,
    )
    _name_notag, name, _clean_name, _potential_missing = await NameManager({}).get_name(name_meta)

    assert name == "Example Movie 2005 1080p BluRay REMUX AVC DTS-HD MA 5.1"


@pytest.mark.asyncio
async def test_release_group_after_dts_hd_audio_is_preserved():
    filename = "Movie.2005.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-GROUP.mkv"

    tag = await get_tag(filename, Meta(category="MOVIE", uuid=filename))

    assert tag == "-GROUP"


@pytest.mark.asyncio
async def test_long_release_group_is_preserved_without_scene_detection():
    filename = "The.Movie.2011.1080p.WEB-DL.DD2.0.H.264-10GaugeSlugBlaster.mkv"

    tag = await get_tag(filename, Meta(category="MOVIE", uuid=filename))

    assert tag == "-10GaugeSlugBlaster"


@pytest.mark.parametrize(
    "filename",
    [
        "Ex-Ample.2000.1080p.BluRay.DTS.x264.mkv",
        "Star-Drift.The.Long.Way.2021.2160p.UHD.BluRay.REMUX.HDR.HEVC.Atmos.mkv",
        "Star-Drift The Long Way 2021 1080p WEB H264.mkv",
    ],
)
@pytest.mark.asyncio
async def test_hyphenated_title_without_group_has_no_tag(filename):
    assert await get_tag(filename, Meta(category="MOVIE", uuid=filename)) == ""


@pytest.mark.asyncio
async def test_hyphenated_title_keeps_real_group():
    filename = "Star-Drift.The.Long.Way.2021.2160p.UHD.BluRay.REMUX.HDR.HEVC.Atmos-FiCTiONAL.mkv"
    assert await get_tag(filename, Meta(category="MOVIE", uuid=filename)) == "-FiCTiONAL"


@pytest.mark.parametrize("anime", [True, False])
@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("[SubsPlease] Example Anime - 01 (1080p) [12345678].mkv", "-SubsPlease"),
        ("[Judas] Example Anime - S01E01 [1080p][HEVC x265 10bit][Dual-Audio].mkv", "-Judas"),
        ("[Erai-raws] Example Anime - 01 [1080p][Multiple Subtitle].mkv", "-Erai-raws"),
        ("[Beatrice-Raws] Example Anime (BDRip 1920x1080 x264 FLAC).mkv", "-Beatrice-Raws"),
        ("[VCB-Studio] Example Anime [Ma10p_1080p].mkv", "-VCB-Studio"),
        ("[Group] Example Anime - Special [1080p].mkv", "-Group"),
        ("[Group.Sub] Example Anime - 01.mkv", "-Group.Sub"),
        ("[Group A & Group B] Example Anime - 01 (1080p).mkv", "-Group A & Group B"),
        ("[ SubsPlease ] Example Anime - 01.mkv", "-SubsPlease"),
        ("[1080p] [SubsPlease] Example Anime - 01.mkv", "-SubsPlease"),
        ("[Batch] [EMBER] Example Anime S01", "-EMBER"),
        ("[1080p] Example.Movie.2020.BluRay.x264-REALGROUP.mkv", "-REALGROUP"),
        ("[www.example.com] Example.Movie.2020.1080p.BluRay.x264-GROUP.mkv", "-GROUP"),
        ("[REC].2007.1080p.BluRay.x264-GROUP.mkv", "-GROUP"),
        ("[REC] (2007) 1080p BluRay x264-GROUP.mkv", "-GROUP"),
        ("[REC] [2007] [1080p BluRay] x264-GROUP.mkv", "-GROUP"),
        ("[REC] (2007).mkv", ""),
        ("[REC] 2007 1080p BluRay REMUX AVC DTS-HD MA 5.1.mkv", ""),
    ],
)
@pytest.mark.asyncio
async def test_leading_bracket_release_groups(filename, expected, anime):
    meta = Meta(category="TV", anime=anime, uuid=filename)
    assert await get_tag(filename, meta, check_filesystem=False) == expected


@pytest.mark.parametrize("anime", [True, False])
@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("Example Movie (2024) 1080p BluRay x265 10bit Dual-Audio [Judas].mkv", "-Judas"),
        ("Example Show (2023) S01 (1080p BluRay x265 10bit) [EMBER]", "-EMBER"),
        ("Example Show 2024 1080p WEB-DL AAC 2.0 H.264 [Group].mkv", "-Group"),
        ("Example Show - 01 [1080p][HEVC][Dual-Audio][Group][A1B2C3D4].mkv", "-Group"),
        ("Example Show - Episode Title [1080p] [Group].mkv", "-Group"),
        ("Show [1080p] S01E02 - The Beginning [Judas].mkv", "-Judas"),
        ("Show - 01 [1080p][Judas][Multi Subs 23 Languages].mkv", "-Judas"),
        ("Show - 01 [Judas] (1080p).mkv", "-Judas"),
        ("Show - 01 [Judas] (A1B2C3D4).mkv", "-Judas"),
        ("Spider-Man [Judas].mkv", "-Judas"),
        ("Example Show - S01E01 [1080p] [EMBER].mkv", "-EMBER"),
        ("Example Show (2024) [BD 1080p FLAC] [Beatrice-Raws].mkv", "-Beatrice-Raws"),
        ("Example Movie (2019) [1080p] [BluRay] [5.1] [YTS.MX]", "-YTS.MX"),
        ("Example Show 2024 1080p BluRay x264-GROUP [A1B2C3D4].mkv", "-GROUP"),
        ("Example Movie 2020 1080p BluRay x264 - GROUP [A1B2C3D4].mkv", "-GROUP"),
        ("Film.2024.1080p.BluRay.x264 - GROUP [HDR10].mkv", "-GROUP"),
        ("Film.2024.1080p.WEB-DL.DDP5.1 - GROUP [HDR10].mkv", "-GROUP"),
        ("Film.2024.1080p.WEB-DL.AAC2.0 - GROUP [HDR10].mkv", "-GROUP"),
    ],
)
@pytest.mark.asyncio
async def test_trailing_bracket_release_groups(filename, expected, anime):
    meta = Meta(category="TV", anime=anime, uuid=filename)
    assert await get_tag(filename, meta, check_filesystem=False) == expected


@pytest.mark.parametrize(
    "filename",
    [
        "Example Show (2020) [1080p] [BluRay] [10bit] [FLAC] [A1B2C3D4].mkv",
        "Example Show (2024) [1080p] [HDR10].mkv",
        "Example Show (2024) [1080p] [DV].mkv",
        "Example Show (2024) [1080p] [AV1].mkv",
        "Example Show (2024) [1080p] [DDP5.1].mkv",
        "Example Show (2024) [1080p] [WEB-DL].mkv",
        "Example Show (2024) [1080p] [BD-Remux].mkv",
        "Example Show (2024) [1080p] [BDMV].mkv",
        "Example Show (2024) [1080p] [CR].mkv",
        "Example Show (2024) [1080p] [NF].mkv",
        "Example Show (2024) [1080p] [AMZN].mkv",
        "Example Show (2024) [1080p] [Multi-Subs].mkv",
        "Example Show (2024) [1080p] [Eng Sub].mkv",
        "Example Show (2024) [1080p] [Batch].mkv",
        "Example Show (2024) [1080p] [v2].mkv",
        "Example Show (2024) [1080p] [END].mkv",
        "Example Show (2024) [1080p] [DualAudio].mkv",
        "Example Show (2024) [1080p] [IMAX Enhanced].mkv",
        "Example Show (2024) [1080p] [tmdb-123456].mkv",
        "Example Show (2024) [1080p] [S01E01E02].mkv",
        "Film (2024) [1080p] [DTS-HD MA 5.1 24bit].mkv",
        "Show [1080p] S01E02 - The Beginning [A1B2C3D4].mkv",
        "Example Show - S01E01 [1080p].mkv",
        "Example Show - Episode Title [1080p] [A1B2C3D4].mkv",
    ],
)
@pytest.mark.asyncio
async def test_technical_brackets_are_not_release_groups(filename):
    assert await get_tag(filename, Meta(category="TV", anime=True, uuid=filename), check_filesystem=False) == ""


@pytest.mark.parametrize("anime", [True, False])
@pytest.mark.asyncio
async def test_bracket_group_from_season_pack_folder(anime):
    folder = "[Judas] Example Anime (Season 1) [1080p][HEVC x265 10bit]"
    episode = f"/downloads/{folder}/Example Anime - S01E01.mkv"
    meta = Meta(category="TV", anime=anime, tv_pack=True, uuid=folder, filelist=[episode])

    assert await get_tag(episode, meta, check_filesystem=False) == "-Judas"
    assert await get_tag(episode, meta, season_pack_check=True, check_filesystem=False) == ""


@pytest.mark.parametrize("anime", [True, False])
@pytest.mark.asyncio
async def test_bracket_group_inferred_from_generic_season_folder(anime):
    files = [
        "[SubsPlease] Example Anime - 01 (1080p) [A1B2C3D4].mkv",
        "[SubsPlease] Example Anime - 02 (1080p) [B2C3D4E5].mkv",
    ]
    meta = Meta(category="TV", anime=anime, tv_pack=True, uuid="Example Anime S01", filelist=[*files, "NCOP 01.mkv"])
    assert await get_tag(files[0], meta, check_filesystem=False) == "-SubsPlease"

    meta.filelist = [files[0], "[Erai-raws] Example Anime - 02 (1080p) [C3D4E5F6].mkv"]
    assert await get_tag(files[0], meta, check_filesystem=False) == ""


@pytest.mark.asyncio
async def test_bracket_group_falls_back_to_single_movie_folder():
    folder = "[Judas] Example Anime Movie (2024) [1080p][HEVC]"
    movie_file = f"/downloads/{folder}/Example Anime Movie (2024).mkv"
    meta = Meta(category="MOVIE", anime=True, uuid=folder)

    assert await get_tag(movie_file, meta, check_filesystem=False) == "-Judas"

    # An ordinary hyphenated movie folder name without release details must not become a group.
    plain_folder = "Alien - Romulus"
    plain_movie = "X:/downloads/Alien - Romulus/Alien Romulus (2024).mkv"
    plain_meta = Meta(category="MOVIE", title="Alien: Romulus", uuid=plain_folder)
    assert await get_tag(plain_movie, plain_meta, check_filesystem=False) == ""

    # A conventional release folder with release details still provides its hyphen group.
    release_folder = "Alien.Romulus.2024.1080p.BluRay.x264-GROUP"
    release_movie = f"X:/downloads/{release_folder}/Alien Romulus (2024).mkv"
    release_meta = Meta(category="MOVIE", title="Alien: Romulus", uuid=release_folder)
    assert await get_tag(release_movie, release_meta, check_filesystem=False) == "-GROUP"


@pytest.mark.asyncio
async def test_bracket_group_on_bdmv_disc():
    leading = "[Moozzi2] Example Anime Vol.1 [BDMV]"
    trailing = "Example Anime Vol.1 [BDMV] [Moozzi2]"
    no_group = "Example Anime Vol.1 [BDMV]"

    assert await get_tag(leading, Meta(category="TV", anime=True, is_disc="BDMV", uuid=leading), check_filesystem=False) == "-Moozzi2"
    assert await get_tag(trailing, Meta(category="TV", anime=True, is_disc="BDMV", uuid=trailing), check_filesystem=False) == "-Moozzi2"
    assert await get_tag(no_group, Meta(category="TV", anime=True, is_disc="BDMV", uuid=no_group), check_filesystem=False) == ""


@pytest.mark.asyncio
async def test_bracket_group_appended_to_generated_title():
    filename = "[Judas] Example Anime - S01E01 [1080p][HEVC x265 10bit][Dual-Audio].mkv"
    tag = await get_tag(filename, Meta(category="TV", anime=False, uuid=filename), check_filesystem=False)

    assert tag == "-Judas"

    name_meta = Meta(
        category="TV",
        type="ENCODE",
        source="BluRay",
        title="Example Anime",
        season="S01",
        episode="E01",
        resolution="1080p",
        video_encode="x265",
        audio="Dual-Audio FLAC 2.0",
        tag=tag,
    )
    _name_notag, name, _clean_name, _potential_missing = await NameManager({}).get_name(name_meta)

    assert name == "Example Anime S01E01 1080p BluRay Dual-Audio FLAC 2.0 x265-Judas"


@pytest.mark.parametrize(
    ("category", "filename"),
    [
        ("BOOK", "Sample Author - Example Book [Series Name].epub"),
        ("GAME", "Example Game [GOG].iso"),
        ("XXX", "[Studio] Example.Clip.XXX.MP4"),
    ],
)
@pytest.mark.asyncio
async def test_non_video_categories_do_not_read_brackets_as_groups(category, filename):
    assert await get_tag(filename, Meta(category=category, uuid=filename), check_filesystem=False) == ""


@pytest.mark.asyncio
async def test_anime_season_episode_parsing_does_not_poison_meta_tag_with_technical_brackets():
    folder = "[Judas] Example Anime (Season 1) [1080p][HEVC x265 10bit]"
    files = [
        f"/downloads/{folder}/Example Anime - S01E01 [HDR10].mkv",
        f"/downloads/{folder}/Example Anime - S01E02 [HDR10].mkv",
    ]
    meta = Meta(category="TV", anime=True, mal_id=12345, uuid=folder, filelist=files)
    manager = SeasonEpisodeManager({"DEFAULT": {"tmdb_api": "test-key"}})

    await manager.get_season_episode(files[0], meta)

    assert meta.tag is None
    assert meta.tv_pack is True
    assert await get_tag(files[0], meta, check_filesystem=False) == "-Judas"


@pytest.mark.asyncio
async def test_leading_bracket_uses_known_title_to_distinguish_titles_and_groups():
    rec = "[REC] (2007) 1080p BluRay x264-GROUP.mkv"
    assert await get_tag(rec, Meta(category="MOVIE", title="REC", uuid=rec), check_filesystem=False) == "-GROUP"
    assert await get_tag(rec, Meta(category="MOVIE", title="[REC]", uuid=rec), check_filesystem=False) == "-GROUP"

    orwell = "[Judas] 1984 1080p BluRay x265.mkv"
    assert await get_tag(orwell, Meta(category="MOVIE", title="1984", uuid=orwell), check_filesystem=False) == "-Judas"
    orwell_short = "[Judas] 1984.mkv"
    assert await get_tag(orwell_short, Meta(category="MOVIE", title="1984", uuid=orwell_short), check_filesystem=False) == "-Judas"

    spiderman_with_group = "Spider-Man [Judas].mkv"
    assert await get_tag(spiderman_with_group, Meta(category="MOVIE", title="Spider-Man", uuid=spiderman_with_group), check_filesystem=False) == "-Judas"
    spiderman_bare = "Spider-Man.mkv"
    assert await get_tag(spiderman_bare, Meta(category="MOVIE", title="Spider-Man", uuid=spiderman_bare), check_filesystem=False) == ""


@pytest.mark.asyncio
async def test_pack_inference_does_not_skip_episodes_with_extra_words_or_alternate_formats():
    disagreeing_with_trailer_title = [
        "[Judas] Example Show - S01E01.mkv",
        "[EMBER] Example Show - S01E02 - Trailer Park.mkv",
    ]
    meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Example Show S01", filelist=disagreeing_with_trailer_title)
    assert await get_tag(disagreeing_with_trailer_title[0], meta, check_filesystem=False) == ""

    disagreeing_anime_title = [
        "[Judas] Example Show - 01 (1080p).mkv",
        "[EMBER] Example Show - 02 - Trailer Park (1080p).mkv",
    ]
    meta.filelist = disagreeing_anime_title
    assert await get_tag(disagreeing_anime_title[0], meta, check_filesystem=False) == ""

    plain_numbered_webm = ["[Judas] Anime 01.webm", "[Judas] Anime 02.webm"]
    meta.filelist = plain_numbered_webm
    assert await get_tag(plain_numbered_webm[0], meta, check_filesystem=False) == "-Judas"

    meta.filelist = ["[Judas] Anime 01.webm", "[EMBER] Anime 02.webm"]
    assert await get_tag(plain_numbered_webm[0], meta, check_filesystem=False) == ""

    four_digit_mixed = [
        "[Judas] One Piece - 999 [1080p].mkv",
        "[EMBER] One Piece - 1000 [1080p].mkv",
    ]
    meta.filelist = four_digit_mixed
    assert await get_tag(four_digit_mixed[0], meta, check_filesystem=False) == ""

    four_digit_unanimous = [
        "[Judas] One Piece - 999 [1080p].mkv",
        "[Judas] One Piece - 1000 [1080p].mkv",
    ]
    meta.filelist = four_digit_unanimous
    assert await get_tag(four_digit_unanimous[0], meta, check_filesystem=False) == "-Judas"

    bare_number_before_title_mixed = [
        "[Judas] Frieren 01.mkv",
        "[EMBER] Frieren 02 - The Beginning [1080p].mkv",
    ]
    meta.filelist = bare_number_before_title_mixed
    assert await get_tag(bare_number_before_title_mixed[0], meta, check_filesystem=False) == ""

    bare_number_before_title_unanimous = [
        "[Judas] Frieren 01.mkv",
        "[Judas] Frieren 02 - The Beginning [1080p].mkv",
    ]
    meta.filelist = bare_number_before_title_unanimous
    assert await get_tag(bare_number_before_title_unanimous[0], meta, check_filesystem=False) == "-Judas"

    unclassified_non_extra = [
        "[Judas] Frieren 01.mkv",
        "[EMBER] Frieren Unnumbered Special.mkv",
    ]
    meta.filelist = unclassified_non_extra
    assert await get_tag(unclassified_non_extra[0], meta, check_filesystem=False) == ""


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("(Judas) Example Anime - 01 [1080p][HEVC].mkv", "-Judas"),
        ("【Judas】 Example Anime - 01 [1080p][HEVC].mkv", "-Judas"),
        ("【推しの子】 - 01 [1080p].mkv", ""),
    ],
)
@pytest.mark.asyncio
async def test_anime_anitopy_fallback_recovers_alternate_delimiters_safely(filename, expected):
    meta = Meta(category="TV", anime=True, uuid=filename)
    assert await get_tag(filename, meta, check_filesystem=False) == expected


@pytest.mark.asyncio
async def test_subsplease_inference_preserves_explicit_service_and_manual_episode_title(monkeypatch):
    video = "[SubsPlease] Example Anime S01E01 (1080p).mkv"
    mediainfo = {
        "media": {
            "track": [
                {"@type": "General", "OverallBitRate": "9200000"},
                {"@type": "Video", "BitRate": "9000000"},
            ]
        }
    }

    monkeypatch.setattr(
        prep_helpers,
        "video_manager",
        SimpleNamespace(
            get_container=AsyncMock(return_value="mkv"),
            is_3d=AsyncMock(return_value=""),
            get_uhd=AsyncMock(return_value=""),
            get_hdr=AsyncMock(return_value=""),
            get_video_encode=AsyncMock(return_value=("H.264", "AVC", False, "8")),
        ),
    )
    monkeypatch.setattr(prep_helpers, "get_source", AsyncMock(return_value=("WEB", "WEBDL")))
    monkeypatch.setattr(prep_helpers, "tag_override", AsyncMock(side_effect=lambda m: m))

    prep = SimpleNamespace(
        config={"DEFAULT": {}},
        audio_manager=SimpleNamespace(get_audio_v2=AsyncMock(return_value=("AAC 2.0", "2.0", False))),
        metadata_searching_manager=SimpleNamespace(get_tv_data=AsyncMock(side_effect=lambda m: m)),
        season_episode_manager=SimpleNamespace(
            get_season_episode=AsyncMock(side_effect=lambda _v, m: m),
            check_season_pack_completeness=AsyncMock(),
        ),
        stream_optimized=AsyncMock(return_value=False),
        check_adult_media=lambda _m: False,
        parse_scene_nfo=AsyncMock(),
    )

    meta = Meta(
        category="TV",
        anime=True,
        path=video,
        uuid=video,
        resolution="1080p",
        service="HIDI",
        service_longname="Netflix",
        manual_episode_title="Manual Title",
        episode_title="Manual Title",
        tvdb_id=12345,
        tvmaze_id=12345,
        no_edition=True,
        unattended=True,
        mediainfo=mediainfo,
    )

    await prep_helpers.finalize_metadata(prep, meta, video, {}, mediainfo, video, video, video)

    assert meta.tag == "-SubsPlease"
    assert meta.service == "HIDI"
    assert meta.service_longname.casefold() == "hidive"
    assert meta.episode_title == "Manual Title"
    assert meta.manual_episode_title == "Manual Title"

    # When service is unset and no manual episode title was given, SubsPlease inference still applies.
    inferred_meta = Meta(
        category="TV",
        anime=True,
        path=video,
        uuid=video,
        resolution="1080p",
        service="",
        episode_title="Auto Title",
        tvdb_id=12345,
        tvmaze_id=12345,
        no_edition=True,
        unattended=True,
        mediainfo=mediainfo,
    )
    await prep_helpers.finalize_metadata(prep, inferred_meta, video, {}, mediainfo, video, video, video)

    assert inferred_meta.tag == "-SubsPlease"
    assert inferred_meta.service == "CR"
    assert inferred_meta.episode_title == ""


@pytest.mark.asyncio
async def test_subsplease_filename_service_and_safe_bitrate_thresholds(monkeypatch):
    monkeypatch.setattr(
        prep_helpers,
        "video_manager",
        SimpleNamespace(
            get_container=AsyncMock(return_value="mkv"),
            is_3d=AsyncMock(return_value=""),
            get_uhd=AsyncMock(return_value=""),
            get_hdr=AsyncMock(return_value=""),
            get_video_encode=AsyncMock(return_value=("H.264", "AVC", False, "8")),
        ),
    )
    monkeypatch.setattr(prep_helpers, "get_source", AsyncMock(return_value=("WEB", "WEBDL")))
    monkeypatch.setattr(prep_helpers, "tag_override", AsyncMock(side_effect=lambda m: m))

    prep = SimpleNamespace(
        config={"DEFAULT": {}},
        audio_manager=SimpleNamespace(get_audio_v2=AsyncMock(return_value=("AAC 2.0", "2.0", False))),
        metadata_searching_manager=SimpleNamespace(get_tv_data=AsyncMock(side_effect=lambda m: m)),
        season_episode_manager=SimpleNamespace(
            get_season_episode=AsyncMock(side_effect=lambda _v, m: m),
            check_season_pack_completeness=AsyncMock(),
        ),
        stream_optimized=AsyncMock(return_value=False),
        check_adult_media=lambda _m: False,
        parse_scene_nfo=AsyncMock(),
    )

    # 1. Explicit service in the filename (via real get_service) must beat 9 Mbps CR bitrate fallback.
    hidi_video = "[SubsPlease] Example Anime S01E01 1080p HIDI WEB-DL.mkv"
    high_bitrate_mi = {"media": {"track": [{"@type": "General", "OverallBitRate": 9200000}, {"@type": "Video", "BitRate": 9000000}]}}
    filename_service_meta = Meta(
        category="TV",
        anime=True,
        path=hidi_video,
        uuid=hidi_video,
        filename="Example Anime",
        resolution="1080p",
        tvdb_id=12345,
        tvmaze_id=12345,
        no_edition=True,
        unattended=True,
        mediainfo=high_bitrate_mi,
    )
    await prep_helpers.finalize_metadata(prep, filename_service_meta, hidi_video, {}, high_bitrate_mi, "Example Anime", hidi_video, hidi_video)
    assert filename_service_meta.tag == "-SubsPlease"
    assert filename_service_meta.service == "HIDI"

    # 2. Numeric int BitRate works without crashing and resolves CR for 1080p when no filename service exists.
    plain_video = "[SubsPlease] Example Anime S01E01 (1080p).mkv"
    int_bitrate_meta = Meta(
        category="TV",
        anime=True,
        path=plain_video,
        uuid=plain_video,
        filename="Example Anime",
        resolution="1080p",
        tvdb_id=12345,
        tvmaze_id=12345,
        no_edition=True,
        unattended=True,
        mediainfo=high_bitrate_mi,
    )
    await prep_helpers.finalize_metadata(prep, int_bitrate_meta, plain_video, {}, high_bitrate_mi, "Example Anime", plain_video, plain_video)
    assert int_bitrate_meta.service == "CR"

    # 3. Null and malformed BitRate values (Unicode superscripts, oversized digit strings) do not crash.
    prev_int_max_str_digits = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        for bad_bitrate in (None, "²", "9" * 5000):
            bad_mi = {"media": {"track": [{"@type": "General", "OverallBitRate": bad_bitrate}, {"@type": "Video", "BitRate": bad_bitrate}]}}
            bad_bitrate_meta = Meta(
                category="TV",
                anime=True,
                path=plain_video,
                uuid=plain_video,
                filename="Example Anime",
                resolution="1080p",
                tvdb_id=12345,
                tvmaze_id=12345,
                no_edition=True,
                unattended=True,
                mediainfo=bad_mi,
            )
            await prep_helpers.finalize_metadata(prep, bad_bitrate_meta, plain_video, {}, bad_mi, "Example Anime", plain_video, plain_video)
            assert bad_bitrate_meta.service == ""
    finally:
        sys.set_int_max_str_digits(prev_int_max_str_digits)

    # 4. 480p at 4.5 Mbps must not trigger 720p/1080p CR/HIDI thresholds.
    sd_video = "[SubsPlease] Example Anime S01E01 (480p).mkv"
    sd_mi = {"media": {"track": [{"@type": "General", "OverallBitRate": "4600000"}, {"@type": "Video", "BitRate": "4500000"}]}}
    sd_meta = Meta(
        category="TV",
        anime=True,
        path=sd_video,
        uuid=sd_video,
        filename="Example Anime",
        resolution="480p",
        tvdb_id=12345,
        tvmaze_id=12345,
        no_edition=True,
        unattended=True,
        mediainfo=sd_mi,
    )
    await prep_helpers.finalize_metadata(prep, sd_meta, sd_video, {}, sd_mi, "Example Anime", sd_video, sd_video)
    assert sd_meta.service == ""


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("Film (2024) [Judas] (Director\u2019s Cut).mkv", "-Judas"),
        ("Film (2024) [Judas] (Director\u2018s Cut).mkv", "-Judas"),
        ("Film (2024) [Judas] [Collector\u2019s Edition].mkv", "-Judas"),
        ("Film (2024) [Director\u2019s Cut].mkv", ""),
        ("[Judas\u2019s] Example Anime - 01 (1080p).mkv", "-Judas\u2019s"),
    ],
)
@pytest.mark.asyncio
async def test_typographic_apostrophes_in_edition_metadata(filename, expected):
    meta = Meta(category="MOVIE", uuid=filename)
    assert await get_tag(filename, meta, check_filesystem=False) == expected


@pytest.mark.asyncio
async def test_numbered_episode_with_extra_keyword_in_title_vs_standalone_extras():
    mixed_pack = [
        "[Judas] Show - 01 (1080p).mkv",
        "[EMBER] Show - 02 - Creditless Hero (1080p).mkv",
    ]
    meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Show S01", filelist=mixed_pack)
    assert await get_tag(mixed_pack[0], meta, check_filesystem=False) == ""

    unanimous_pack = [
        "[EMBER] Show - 01 (1080p).mkv",
        "[EMBER] Show - 02 - Creditless Hero (1080p).mkv",
    ]
    meta.filelist = unanimous_pack
    assert await get_tag(unanimous_pack[0], meta, check_filesystem=False) == "-EMBER"

    pack_with_standalone_extras = [
        "[Judas] Show - 01 (1080p).mkv",
        "[Judas] Show - 02 (1080p).mkv",
        "NCOP 01.mkv",
        "[EMBER] Show - NCOP - 01 (1080p).mkv",
        "[EMBER] Show - Creditless OP 01 (1080p).mkv",
        "[EMBER] Mob Psycho 100 - NCOP 01 (1080p).mkv",
    ]
    meta.filelist = pack_with_standalone_extras
    assert await get_tag(pack_with_standalone_extras[0], meta, check_filesystem=False) == "-Judas"


@pytest.mark.asyncio
async def test_episode_title_after_episode_marker_without_brackets():
    files = ["Show S01E01 - Pilot.mkv", "Show S01E02 - Pilot.mkv"]
    pack_meta = Meta(category="TV", tv_pack=True, uuid="Show S01", filelist=files)
    assert await get_tag(files[0], pack_meta, check_filesystem=False) == ""

    for single in ("Show S01E01 - Pilot.mkv", "Show - 01 - Pilot.mkv", "Show S01E01E02 - Pilot.mkv"):
        assert await get_tag(single, Meta(category="TV", uuid=single), check_filesystem=False) == ""

    assert await get_tag("Show S01E01 - Pilot [Judas].mkv", Meta(category="TV", uuid="Show S01E01 - Pilot [Judas].mkv"), check_filesystem=False) == "-Judas"
    assert await get_tag("[Judas] Show S01E01 - Pilot.mkv", Meta(category="TV", uuid="[Judas] Show S01E01 - Pilot.mkv"), check_filesystem=False) == "-Judas"
    assert (
        await get_tag(
            "Show.S01E01.1080p.WEB-DL.x264 - GROUP [HDR10].mkv",
            Meta(category="TV", uuid="Show.S01E01.1080p.WEB-DL.x264 - GROUP [HDR10].mkv"),
            check_filesystem=False,
        )
        == "-GROUP"
    )
    assert await get_tag("Show.S01E01-GROUP.mkv", Meta(category="TV", uuid="Show.S01E01-GROUP.mkv"), check_filesystem=False) == "-GROUP"


@pytest.mark.asyncio
async def test_no_group_placeholders_do_not_block_next_candidate():
    for filename, expected in (
        ("Show.S01E01.1080p-DUAL [Judas].mkv", "-Judas"),
        ("Show.S01E01.1080p-MULTI [Judas].mkv", "-Judas"),
        ("Show.S01E01.1080p-Untouched [Judas].mkv", "-Judas"),
        ("Show.S01E01.1080p-DUAL.mkv", ""),
    ):
        assert await get_tag(filename, Meta(category="TV", uuid=filename), check_filesystem=False) == expected

    episodes = ["[Judas] Show - 01 (1080p).mkv", "[Judas] Show - 02 (1080p).mkv"]
    pack_meta = Meta(category="TV", anime=True, tv_pack=True, uuid="Show S01 1080p-DUAL", filelist=episodes)
    assert await get_tag(episodes[0], pack_meta, check_filesystem=False) == "-Judas"

    groupless_episodes = ["Show - 01 (1080p).mkv", "Show - 02 (1080p).mkv"]
    pack_meta.filelist = groupless_episodes
    assert await get_tag(groupless_episodes[0], pack_meta, check_filesystem=False) == ""

    keep_folder_movie = "X:/downloads/Movie 2024 1080p-DUAL/Movie.2024.1080p.BluRay.x264-GROUP.mkv"
    keep_folder_meta = Meta(category="MOVIE", keep_folder=True, uuid="Movie 2024 1080p-DUAL")
    assert await get_tag(keep_folder_movie, keep_folder_meta, check_filesystem=False) == "-GROUP"


@pytest.mark.asyncio
async def test_plain_hyphen_folder_guard_applies_to_primary_video_folders(tmp_path):
    plain_movie = "X:/downloads/Alien - Romulus/Alien Romulus (2024).mkv"
    plain_meta = Meta(category="MOVIE", title="Alien: Romulus", keep_folder=True, uuid="Alien - Romulus")
    assert await get_tag(plain_movie, plain_meta, check_filesystem=False) == ""

    grouped_movie = "X:/downloads/Alien - Romulus/Alien.Romulus.2024.1080p.BluRay.x264-GROUP.mkv"
    assert await get_tag(grouped_movie, plain_meta, check_filesystem=False) == "-GROUP"

    episodes = ["[Judas] Show - 01 (1080p).mkv", "[Judas] Show - 02 (1080p).mkv"]
    for keep_folder in (True, False):
        season_meta = Meta(category="TV", anime=True, tv_pack=True, keep_folder=keep_folder, uuid="Show - Season 01", filelist=episodes)
        assert await get_tag(episodes[0], season_meta, check_filesystem=False) == "-Judas"

    groupless_season_meta = Meta(category="TV", tv_pack=True, keep_folder=True, uuid="Show - Season 01", filelist=["Show - 01.mkv", "Show - 02.mkv"])
    assert await get_tag("Show - 01.mkv", groupless_season_meta, check_filesystem=False) == ""

    for folder in ("[Judas] Alien - Romulus", "Alien - Romulus [Judas]"):
        bracket_meta = Meta(category="MOVIE", title="Alien: Romulus", keep_folder=True, uuid=folder)
        assert await get_tag(f"X:/downloads/{folder}/Alien Romulus (2024).mkv", bracket_meta, check_filesystem=False) == "-Judas"

    release_folder = "Alien.Romulus.2024.1080p.BluRay.x264-GROUP"
    release_meta = Meta(category="MOVIE", title="Alien: Romulus", keep_folder=True, uuid=release_folder)
    assert await get_tag(f"X:/downloads/{release_folder}/Alien Romulus (2024).mkv", release_meta, check_filesystem=False) == "-GROUP"

    real_dir = tmp_path / "Alien - Romulus"
    real_dir.mkdir()
    assert await get_tag(str(real_dir), Meta(category="MOVIE", title="Alien: Romulus", keep_folder=True, uuid=real_dir.name)) == ""
