# ruff: noqa: S101
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.meta import Meta
from src.tmdb import _expected_anime_season, _get_arm_mal_id, get_romaji, tmdb_other_meta


def mapping(mal=123, season=2, **extra):
    return {"myanimelist": mal, "themoviedb-season": season, "thetvdb": 456, "imdb": "tt0000789", **extra}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ([mapping(), mapping(234, 1)], 123),
        ([mapping(), mapping(234)], 0),
        ([mapping(), mapping()], 0),
        ([mapping(season=0)], 0),
        ([mapping(season=None)], 0),
        ([mapping(season="2")], 0),
        ([mapping(mal=None)], 0),
        ([mapping(mal=True)], 0),
        ([mapping(mal=-1)], 0),
        ([mapping(thetvdb=999)], 0),
        ([mapping(imdb="tt9999999")], 0),
        ([mapping(imdb=None)], 0),
        ([None], 0),
        (None, 0),
        ([], 0),
        ({"error": "unavailable"}, 0),
    ],
)
def test_arm_selects_only_unambiguous_matching_tv_ids(tmp_path, payload, expected):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345, tvdb_id=456, imdb_id=789)
    response = httpx.Response(200, content=json.dumps(payload), request=httpx.Request("GET", "https://arm.haglund.dev"))
    with patch("src.tmdb.httpx.AsyncClient.get", new=AsyncMock(return_value=response)):
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == expected


@pytest.mark.parametrize(("category", "tmdb_id", "season"), [("MOVIE", 345, 2), ("TV", 0, 2), ("TV", 345, None)])
def test_arm_skips_unsupported_or_unknown_context(tmp_path, category, tmdb_id, season):
    meta = Meta(base_dir=str(tmp_path), category=category, tmdb_id=tmdb_id)
    with patch("src.tmdb.httpx.AsyncClient.get", new=AsyncMock()) as get:
        assert asyncio.run(_get_arm_mal_id(meta, season)) == 0
    get.assert_not_called()


@pytest.mark.parametrize("payload", [[mapping()], [], None])
def test_arm_caches_success_and_missing_mappings(tmp_path, payload):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345)
    response = httpx.Response(200, content=json.dumps(payload), request=httpx.Request("GET", "https://arm.haglund.dev"))
    with patch("src.tmdb.httpx.AsyncClient.get", new=AsyncMock(return_value=response)) as get:
        first = asyncio.run(_get_arm_mal_id(meta, 2))
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == first
    assert get.await_count == 1


def test_arm_network_failure_does_not_cache_a_missing_mapping(tmp_path):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345)
    with patch("src.tmdb.httpx.AsyncClient.get", new=AsyncMock(side_effect=httpx.ReadTimeout("timeout"))) as get:
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == 0
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == 0
    assert get.await_count == 2


@pytest.mark.parametrize("status", [429, 500])
def test_arm_http_errors_are_not_cached(tmp_path, status):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345)
    response = httpx.Response(status, json=[mapping()], request=httpx.Request("GET", "https://arm.haglund.dev"))
    with patch("src.tmdb.httpx.AsyncClient.get", new=AsyncMock(return_value=response)) as get:
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == 0
        assert asyncio.run(_get_arm_mal_id(meta, 2)) == 0
    assert get.await_count == 2


def anime_response(mal=123, title="Astral Journey"):
    return httpx.Response(
        200,
        json={
            "data": {
                "Page": {
                    "media": [
                        {
                            "id": 101,
                            "idMal": mal,
                            "title": {"romaji": title, "english": title},
                            "episodes": 12,
                            "seasonYear": 2025,
                        }
                    ]
                }
            }
        },
    )


def test_arm_enriches_using_exact_mal_query(tmp_path):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345, filename="Astral.Journey.S02E01.mkv")
    with (
        patch("src.tmdb._get_arm_mal_id", new=AsyncMock(return_value=123)) as arm,
        patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=anime_response())) as post,
    ):
        result = asyncio.run(get_romaji("Astral Journey", 0, meta))
    assert result[:5] == ("Astral Journey", 123, "Astral Journey", "2025", 12)
    assert meta.anilist_media == {"id": 101, "mal_id": 123, "season": 2, "year": 2025}
    arm.assert_awaited_once_with(meta, 2)
    assert post.call_args.kwargs["json"]["variables"] == {"search": 123}


def test_manual_mal_bypasses_arm(tmp_path):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345)
    with (
        patch("src.tmdb._get_arm_mal_id", new=AsyncMock()) as arm,
        patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=anime_response(mal=234))) as post,
    ):
        result = asyncio.run(get_romaji("Astral Journey", 234, meta))
    assert result[1] == 234
    arm.assert_not_called()
    assert post.call_args.kwargs["json"]["variables"] == {"search": 234}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("sequel", ["Flute of Dew Season 2", "Flute of Dew 2nd Season"])
def test_anilist_season_match_beats_exact_series_title(tmp_path, reverse, sequel):
    media = [
        {"id": 900001, "idMal": 80001, "title": {"english": "Flute of Dew"}, "seasonYear": 2020, "episodes": 13},
        {"id": 900002, "idMal": 80002, "title": {"english": sequel}, "seasonYear": 2024, "episodes": 26},
    ]
    if reverse:
        media.reverse()
    response = httpx.Response(200, json={"data": {"Page": {"media": media}}})
    meta = Meta(base_dir=str(tmp_path), category="TV", filename="Flute of Dew S02")
    with patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=response)) as post:
        assert asyncio.run(get_romaji("Flute of Dew", 0, meta))[1:5] == (80002, sequel, "2024", 26)
        assert meta.anilist_media == {"id": 900002, "mal_id": 80002, "season": 2, "year": 2024}
        meta.filename = "Flute of Dew S01"
        assert asyncio.run(get_romaji("Flute of Dew", 0, meta))[1:5] == (80001, "Flute of Dew", "2020", 13)
        assert not meta.anilist_media
    assert post.await_count == 1


@pytest.mark.parametrize("alternative", ["Cobalt Raft Z Season 2", "Cobalt Raft 2nd Season OVA", "Cobalt Rift Season 2", "Cobalt Raft Season 3"])
def test_season_number_does_not_promote_another_series(tmp_path, alternative):
    media = [
        {"id": 101, "idMal": 1, "title": {"english": alternative}},
        {"id": 102, "idMal": 2, "title": {"english": "Cobalt Raft"}},
    ]
    response = httpx.Response(200, json={"data": {"Page": {"media": media}}})
    meta = Meta(base_dir=str(tmp_path), category="TV", season_int=2)
    with patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=response)):
        assert asyncio.run(get_romaji("Cobalt Raft", 0, meta))[1] == 2
        assert not meta.anilist_media


def test_explicit_mal_does_not_prove_season(tmp_path):
    response = anime_response(mal=1, title="Example Season 1")
    meta = Meta(base_dir=str(tmp_path), category="TV", season="S02")
    with patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=response)):
        assert asyncio.run(get_romaji("Example", 1, meta))[1] == 1
        assert not meta.anilist_media


def test_long_ova_title_does_not_override_exact_series(tmp_path):
    title = "The Remarkable Adventures of the Clockwork Alchemist"
    media = [{"id": 101, "idMal": 1, "title": {"english": f"{title} 2nd Season OVA"}}, {"id": 102, "idMal": 2, "title": {"english": title}}]
    response = httpx.Response(200, json={"data": {"Page": {"media": media}}})
    meta = Meta(base_dir=str(tmp_path), category="TV", season_int=2)
    with patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=response)):
        assert asyncio.run(get_romaji(title, 0, meta))[1] == 2
        assert not meta.anilist_media


def test_tied_season_entries_do_not_default_to_the_series(tmp_path):
    media = [
        {"id": 101, "idMal": 1, "title": {"english": "Example"}},
        {"id": 102, "idMal": 2, "title": {"english": "Example Season 2"}},
        {"id": 103, "idMal": 3, "title": {"english": "Example 2nd Season"}},
    ]
    response = httpx.Response(200, json={"data": {"Page": {"media": media}}})
    meta = Meta(base_dir=str(tmp_path), category="TV", season_int=2)
    with patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=response)):
        assert asyncio.run(get_romaji("Example", 0, meta))[1] == 0
        assert not meta.anilist_media


@pytest.mark.parametrize("arm_mal", [0, 123])
def test_missing_arm_or_anilist_mapping_falls_back_to_title(tmp_path, arm_mal):
    meta = Meta(base_dir=str(tmp_path), category="TV", tmdb_id=345, filename="Astral.Journey.S02E01.mkv")
    empty = httpx.Response(200, json={"data": {"Page": {"media": []}}})
    responses = [empty, anime_response(mal=234)] if arm_mal else [anime_response(mal=234)]
    with (
        patch("src.tmdb._get_arm_mal_id", new=AsyncMock(return_value=arm_mal)),
        patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(side_effect=responses)) as post,
    ):
        result = asyncio.run(get_romaji("Astral Journey", 0, meta))
    assert result[1] == 234
    assert post.call_args.kwargs["json"]["variables"] == {"search": "Astral Journey"}


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"manual_season": "S03", "filename": "Astral.Journey.S02E01.mkv"}, 3),
        ({"manual_season": 0}, 0),
        ({"manual_season": "1-3", "filename": "Astral.Journey.S02E01.mkv"}, None),
        ({"filename": "Astral.Journey.S02E01.mkv"}, 2),
        ({"filename": "Astral.Journey.14.mkv"}, None),
        ({"season": "S04"}, 4),
        ({"season_int": 2}, 2),
        ({}, None),
    ],
)
def test_season_requires_explicit_evidence(values, expected):
    assert _expected_anime_season(Meta(**values)) == expected


@pytest.mark.parametrize("manual_mal", [None, 234])
def test_tmdb_metadata_uses_manual_season_and_preserves_manual_mal(tmp_path, manual_mal):
    urls = []

    async def get(_client, url, **_kwargs):
        urls.append(url)
        if "arm.haglund.dev" in url:
            payload = [mapping()]
        elif url.endswith("/external_ids"):
            payload = {"imdb_id": "tt0000789", "tvdb_id": 456}
        elif url.endswith("/tv/345"):
            payload = {
                "name": "Astral Journey",
                "first_air_date": "2025-01-01",
                "overview": "A fictional voyage.",
                "genres": [{"id": 16, "name": "Animation"}],
                "original_language": "ja",
            }
        else:
            payload = {}
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

    with (
        patch("src.tmdb.httpx.AsyncClient.get", new=get),
        patch("src.tmdb.httpx.AsyncClient.post", new=AsyncMock(return_value=anime_response(mal=manual_mal or 123))) as post,
    ):
        result = asyncio.run(
            tmdb_other_meta(
                345,
                path="Astral.Journey.S01E01.mkv",
                category="TV",
                manual_season=2,
                mal_manual=manual_mal,
                base_dir=str(tmp_path),
            )
        )
    assert result["mal_id"] == (manual_mal or 123)
    assert post.call_args.kwargs["json"]["variables"] == {"search": manual_mal or 123}
    assert any("arm.haglund.dev" in url for url in urls) is (manual_mal is None)
