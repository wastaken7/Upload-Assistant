import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from src.radarr import RadarrManager

FIRST_URL = "http://radarr.example.test"
SECOND_URL = "http://radarr-two.example.test"

RELEASE = "Example.Movie.1999.2160p.UHD.BluRay.x265-GROUP"
DOTTED_CODEC_RELEASE = "Sample.Film.2006.2160p.WEB-DL.DTS-HD.MA.5.1.H.265-TEAM"


def _manager(*, second: bool = False) -> RadarrManager:
    default: dict[str, Any] = {"radarr_api_key": "first-key", "radarr_url": FIRST_URL}
    if second:
        default.update({"radarr_api_key_1": "second-key", "radarr_url_1": SECOND_URL})
    return RadarrManager({"DEFAULT": default})


def _movie(**overrides: Any) -> dict[str, Any]:
    movie: dict[str, Any] = {
        "title": "Example Movie",
        "tmdbId": 4242,
        "imdbId": "tt0123456",
        "year": 1999,
        "genres": ["Drama", "Thriller"],
    }
    movie.update(overrides)
    return movie


def _install(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    return requests


def _paths(requests: list[httpx.Request]) -> list[tuple[str, str]]:
    return [(request.url.host, request.url.path) for request in requests]


def test_parse_finds_movie(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/parse"  # noqa: S101
        return httpx.Response(200, json={"movie": _movie(), "parsedMovieInfo": {"releaseGroup": "GROUP"}})

    requests = _install(monkeypatch, handler)

    result = asyncio.run(_manager().get_radarr_data(filename=RELEASE))

    assert result == {  # noqa: S101
        "imdb_id": 123456,
        "tmdb_id": 4242,
        "year": 1999,
        "genres": ["Drama", "Thriller"],
        "release_group": "GROUP",
    }
    assert requests[0].url.params["title"] == RELEASE  # noqa: S101
    assert requests[0].headers["X-Api-Key"] == "first-key"  # noqa: S101


def test_parse_prefers_uploaded_release_group_over_library_file(monkeypatch: pytest.MonkeyPatch) -> None:
    # Radarr's library copy came from another group than the release being uploaded.
    movie = _movie(movieFile={"releaseGroup": "LIBRARYGROUP"})
    _install(monkeypatch, lambda _request: httpx.Response(200, json={"movie": movie, "parsedMovieInfo": {"releaseGroup": "GROUP"}}))

    result = asyncio.run(_manager().get_radarr_data(filename=RELEASE))

    assert result is not None  # noqa: S101
    assert result["release_group"] == "GROUP"  # noqa: S101


@pytest.mark.parametrize("parsed_info", [{}, {"releaseGroup": ""}, {"releaseGroup": None}, None])
def test_parse_falls_back_to_library_file_group_when_parse_has_none(monkeypatch: pytest.MonkeyPatch, parsed_info: Any) -> None:
    movie = _movie(movieFile={"releaseGroup": "LIBRARYGROUP"})
    _install(monkeypatch, lambda _request: httpx.Response(200, json={"movie": movie, "parsedMovieInfo": parsed_info}))

    result = asyncio.run(_manager().get_radarr_data(filename="Example.Movie.1999.2160p.UHD.BluRay.x265"))

    assert result is not None  # noqa: S101
    assert result["release_group"] == "LIBRARYGROUP"  # noqa: S101


def test_parse_without_movie_returns_none_after_trying_every_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _install(monkeypatch, lambda _request: httpx.Response(200, json={"movie": None, "parsedMovieInfo": {"releaseGroup": "GROUP"}}))

    result = asyncio.run(_manager(second=True).get_radarr_data(filename=RELEASE))

    assert result is None  # noqa: S101
    assert _paths(requests) == [  # noqa: S101
        ("radarr.example.test", "/api/v3/parse"),
        ("radarr-two.example.test", "/api/v3/parse"),
    ]


def test_second_instance_hit_after_first_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "radarr.example.test":
            return httpx.Response(200, json={"movie": None, "parsedMovieInfo": {}})
        return httpx.Response(200, json={"movie": _movie(tmdbId=777), "parsedMovieInfo": {"releaseGroup": "GROUP"}})

    requests = _install(monkeypatch, handler)

    result = asyncio.run(_manager(second=True).get_radarr_data(filename=RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 777  # noqa: S101
    assert requests[1].headers["X-Api-Key"] == "second-key"  # noqa: S101


def _lookup_item(original_file_path: str | None = None, relative_path: str | None = None, **overrides: Any) -> dict[str, Any]:
    movie_file: dict[str, Any] = {"releaseGroup": "GROUP"}
    if original_file_path is not None:
        movie_file["originalFilePath"] = original_file_path
    if relative_path is not None:
        movie_file["relativePath"] = relative_path
    return _movie(movieFile=movie_file, **overrides)


def _fallback_handler(items: list[dict[str, Any]], parse_failure: str = "500") -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/parse":
            if parse_failure == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(500, text="server error")
        assert request.url.path == "/api/v3/movie/lookup"  # noqa: S101
        return httpx.Response(200, json=items)

    return handler


@pytest.mark.parametrize("parse_failure", ["500", "timeout"])
def test_parse_failure_falls_back_to_lookup_ignoring_case_and_extension(monkeypatch: pytest.MonkeyPatch, parse_failure: str) -> None:
    items = [
        _lookup_item("other.movie.2001.1080p.bluray.x264-else.mkv", tmdbId=1),
        _lookup_item(f"{RELEASE.lower()}.mkv", tmdbId=4242),
    ]
    requests = _install(monkeypatch, _fallback_handler(items, parse_failure))

    result = asyncio.run(_manager().get_radarr_data(filename=RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 4242  # noqa: S101
    assert result["release_group"] == "GROUP"  # noqa: S101
    assert _paths(requests) == [  # noqa: S101
        ("radarr.example.test", "/api/v3/parse"),
        ("radarr.example.test", "/api/v3/movie/lookup"),
    ]
    assert requests[1].url.params["term"] == RELEASE  # noqa: S101


def test_fallback_matches_original_file_path_inside_a_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [_lookup_item(f"{RELEASE}/{RELEASE}.mkv")]
    _install(monkeypatch, _fallback_handler(items))

    result = asyncio.run(_manager().get_radarr_data(filename=RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 4242  # noqa: S101


def test_fallback_matches_relative_path(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [_lookup_item(relative_path=f"{RELEASE}.m2ts")]
    _install(monkeypatch, _fallback_handler(items))

    result = asyncio.run(_manager().get_radarr_data(filename=RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 4242  # noqa: S101


def test_fallback_keeps_dotted_codec_name_intact(monkeypatch: pytest.MonkeyPatch) -> None:
    # Stripping a generic last ".xxx" would turn "...H.265-TEAM" into "...H" and match this wrong file.
    truncated = DOTTED_CODEC_RELEASE.rsplit(".", 1)[0]
    items = [
        _lookup_item(f"{truncated}.mkv", tmdbId=1),
        _lookup_item(f"{DOTTED_CODEC_RELEASE}.mkv", tmdbId=2),
    ]
    _install(monkeypatch, _fallback_handler(items))

    result = asyncio.run(_manager().get_radarr_data(filename=DOTTED_CODEC_RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 2  # noqa: S101


def test_fallback_without_extension_on_either_side(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [_lookup_item(DOTTED_CODEC_RELEASE.upper(), tmdbId=2)]
    _install(monkeypatch, _fallback_handler(items))

    result = asyncio.run(_manager().get_radarr_data(filename=DOTTED_CODEC_RELEASE))

    assert result is not None  # noqa: S101
    assert result["tmdb_id"] == 2  # noqa: S101


def test_fallback_without_matching_name_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [_lookup_item("Unrelated.Movie.2010.1080p.BluRay.x264-OTHER.mkv")]
    _install(monkeypatch, _fallback_handler(items))

    assert asyncio.run(_manager().get_radarr_data(filename=RELEASE)) is None  # noqa: S101


def test_name_with_reserved_characters_is_encoded(monkeypatch: pytest.MonkeyPatch) -> None:
    name = "Tom & Jerry #1 2021 1080p WEB-DL-GROUP"
    requests = _install(monkeypatch, _fallback_handler([]))

    asyncio.run(_manager().get_radarr_data(filename=name))

    assert [request.url.params.get("title") or request.url.params.get("term") for request in requests] == [name, name]  # noqa: S101
    for request in requests:
        assert request.url.fragment == ""  # noqa: S101
        assert "%26" in request.url.query.decode() and "%23" in request.url.query.decode()  # noqa: S101


def test_tmdb_id_path_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [_lookup_item("whatever.mkv", tmdbId=4242), _lookup_item("other.mkv", tmdbId=1)]
    requests = _install(monkeypatch, lambda _request: httpx.Response(200, json=items))

    result = asyncio.run(_manager().get_radarr_data(tmdb_id=4242))

    assert result == {  # noqa: S101
        "imdb_id": 123456,
        "tmdb_id": 4242,
        "year": 1999,
        "genres": ["Drama", "Thriller"],
        "release_group": "GROUP",
    }
    assert len(requests) == 1  # noqa: S101
    assert requests[0].url.path == "/api/v3/movie"  # noqa: S101
    assert dict(requests[0].url.params) == {"tmdbId": "4242", "excludeLocalCovers": "true"}  # noqa: S101
