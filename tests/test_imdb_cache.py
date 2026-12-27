# ruff: noqa: S101

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from src.imdb import imdb_manager
from src.meta import Meta
from src.metadata_cache import cache_for, is_cache_miss
from src.prep_helpers import search_metadata


class _Response:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _Client:
    def __init__(self, data):
        self.data = data
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, *args, **kwargs):
        self.requests.append((args, kwargs))
        return _Response(self.data)


def test_imdb_graphql_errors_are_not_negative_cached(monkeypatch, tmp_path):
    async def run():
        monkeypatch.setattr("src.imdb.httpx.AsyncClient", lambda: _Client({"errors": [{"message": "temporarily unavailable"}]}))
        config = {"DEFAULT": {"metadata_cache_dir": "cache"}}

        assert await imdb_manager.get_imdb_info_api(1, base_dir=tmp_path, config=config) == {}
        assert is_cache_miss(await cache_for(tmp_path, config).get("imdb", "title", "tt0000001|None"))

    asyncio.run(run())


def test_imdb_graphql_requests_include_imdb_referer(monkeypatch, tmp_path):
    async def run():
        client = _Client({"data": {"title": {}}})
        monkeypatch.setattr("src.imdb.httpx.AsyncClient", lambda: client)

        await imdb_manager.get_imdb_info_api(1, base_dir=tmp_path, config={"DEFAULT": {"metadata_cache_dir": "cache"}})

        assert client.requests[0][1]["headers"]["Referer"] == "https://www.imdb.com/"

    asyncio.run(run())


def test_search_imdb_never_double_sleeps_and_reuses_client(monkeypatch):
    async def run():
        clients_created = 0
        requests_made = 0
        sleep_calls: list[float] = []

        class _CountingClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def post(self, *_args, **_kwargs):
                nonlocal requests_made
                requests_made += 1
                return _Response({"data": {"advancedTitleSearch": {"edges": []}}})

        def _make_client():
            nonlocal clients_created
            clients_created += 1
            return _CountingClient()

        async def _fake_sleep(delay):
            sleep_calls.append(delay)

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _make_client)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _fake_sleep)

        result = await imdb_manager.search_imdb(
            "Starlight Horizon",
            2024,
            category="MOVIE",
            untouched_filename="Starlight.Horizon.2024.1080p.WEB-DL.mkv",
            attempted=1,
            unattended=True,
        )

        assert result == 0
        assert clients_created == 1
        assert requests_made == 3
        assert len(sleep_calls) == requests_made
        assert all(delay < 0.5 for delay in sleep_calls)

    asyncio.run(run())


def test_search_imdb_uses_metadata_cache_when_enabled(monkeypatch, tmp_path):
    async def run():
        clients_created = 0
        candidate = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        payload = {"data": {"advancedTitleSearch": {"edges": [{"node": {"title": candidate}}]}}}

        def _make_client():
            nonlocal clients_created
            clients_created += 1
            return _Client(payload)

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _make_client)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        first = await imdb_manager.search_imdb("Starlight Horizon", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)
        second = await imdb_manager.search_imdb("Starlight Horizon", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)

        assert first == 1234567
        assert second == 1234567
        assert clients_created == 1

    asyncio.run(run())


def test_search_imdb_does_not_negative_cache_graphql_errors(monkeypatch, tmp_path):
    async def run():
        clients_created = 0

        def _make_client():
            nonlocal clients_created
            clients_created += 1
            return _Client({"errors": [{"message": "rate limited"}]})

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _make_client)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        first = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)
        second = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)

        assert first == 0
        assert second == 0
        assert clients_created == 2

    asyncio.run(run())


def test_prep_helpers_passes_cache_args_to_search_imdb(monkeypatch, tmp_path):
    async def run():
        calls: list[dict] = []
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        async def fake_get_type(*_args, **_kwargs):
            return "WEBDL"

        async def fake_get_video_duration(*_args, **_kwargs):
            return 100

        async def fake_get_tmdb_imdb_from_mediainfo(*_args, **_kwargs):
            return ("MOVIE", 0, 0, 0)

        async def fake_get_tmdb_id(*_args, **_kwargs):
            return (42, "MOVIE")

        async def fake_set_tmdb_metadata(meta, *_args, **_kwargs):
            meta.title = "Starlight Horizon"

        async def fake_search_imdb(*_args, **kwargs):
            calls.append(dict(kwargs))
            return 0 if kwargs.get("quickie") else 1234567

        async def fake_get_imdb_info_api(*_args, **_kwargs):
            return {"title": "Starlight Horizon", "year": 2024, "type": "movie"}

        monkeypatch.setattr("src.prep_helpers.video_manager.get_type", fake_get_type)
        monkeypatch.setattr("src.prep_helpers.video_manager.get_video_duration", fake_get_video_duration)
        monkeypatch.setattr("src.prep_helpers.imdb_manager.search_imdb", fake_search_imdb)
        monkeypatch.setattr("src.prep_helpers.imdb_manager.get_imdb_info_api", fake_get_imdb_info_api)

        prep_instance = SimpleNamespace(
            config=config,
            tmdb_manager=SimpleNamespace(
                get_tmdb_imdb_from_mediainfo=fake_get_tmdb_imdb_from_mediainfo,
                get_tmdb_id=fake_get_tmdb_id,
                set_tmdb_metadata=fake_set_tmdb_metadata,
            ),
        )
        meta = Meta(
            category="MOVIE",
            base_dir=str(tmp_path),
            year=2024,
            skip_trackers=True,
            unattended=True,
        )

        await search_metadata(
            prep_instance,
            meta,
            "Starlight Horizon",
            "Starlight.Horizon.2024.1080p.WEB-DL.mkv",
            str(tmp_path / "Starlight.Horizon.2024.1080p.WEB-DL.mkv"),
            "Starlight Horizon",
            "Starlight Horizon",
            False,
            False,
            True,
            SimpleNamespace(),
            {},
            {},
        )

        assert len(calls) == 2
        assert [call["quickie"] for call in calls] == [True, False]
        assert all(call["base_dir"] == str(tmp_path) for call in calls)
        assert all(call["config"] is config for call in calls)

    asyncio.run(run())


def test_search_imdb_retries_same_constraints_after_transient_request_failure(monkeypatch):
    async def run():
        queries_sent: list[str] = []
        candidate = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        success_payload = {"data": {"advancedTitleSearch": {"edges": [{"node": {"title": candidate}}]}}}

        class _FlakyClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def post(self, *_args, **kwargs):
                queries_sent.append(kwargs["json"]["query"])
                call_num = len(queries_sent)
                if call_num == 1:
                    return _Response({"data": {"advancedTitleSearch": {"edges": []}}})
                if call_num == 2:
                    raise httpx.ConnectError("transient network error")
                return _Response(success_payload)

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _FlakyClient)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)

        result = await imdb_manager.search_imdb(
            "Original Title",
            2024,
            category="MOVIE",
            secondary_title="Starlight Horizon",
            unattended=True,
        )

        assert result == 1234567
        assert len(queries_sent) == 3
        assert queries_sent[1] == queries_sent[2]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("payload", "should_cache"),
    [
        ({}, False),
        ({"data": {"advancedTitleSearch": None}}, False),
        (
            {
                "errors": [{"message": "partial failure"}],
                "data": {
                    "advancedTitleSearch": {
                        "edges": [
                            {
                                "node": {
                                    "title": {
                                        "id": "tt1234567",
                                        "titleText": {"text": "SingleWord"},
                                        "releaseYear": {"year": 2024},
                                        "titleType": {"text": "Movie"},
                                    }
                                }
                            }
                        ]
                    }
                },
            },
            False,
        ),
        ({"data": {"advancedTitleSearch": {"edges": [{"node": {"title": None}}]}}}, False),
        ({"data": {"advancedTitleSearch": {"edges": []}}}, True),
    ],
)
def test_search_imdb_validates_payload_structure_before_negative_caching(monkeypatch, tmp_path, payload, should_cache):
    async def run():
        clients_created = 0

        def _make_client():
            nonlocal clients_created
            clients_created += 1
            return _Client(payload)

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _make_client)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        first = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)
        second = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)

        assert first == 0
        assert second == 0

        cache = cache_for(tmp_path, config)
        cached_narrow = await cache.get(
            "imdb",
            "search",
            'titleTextConstraint: {searchTerm: "SingleWord"}, releaseDateConstraint: {releaseDateRange: {start: "2023-01-01", end: "2025-12-31"}}',
        )
        cached_wide = await cache.get("imdb", "search", 'titleTextConstraint: {searchTerm: "SingleWord"}')

        if should_cache:
            assert clients_created == 1
            assert cached_narrow == []
            assert cached_wide == []
        else:
            assert clients_created == 2
            assert is_cache_miss(cached_narrow)
            assert is_cache_miss(cached_wide)

    asyncio.run(run())


def test_search_imdb_graphql_errors_with_edges_allows_retry_and_skips_cache(monkeypatch, tmp_path):
    async def run():
        queries_sent: list[str] = []
        candidate = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        error_with_edges = {
            "errors": [{"message": "partial backend error"}],
            "data": {"advancedTitleSearch": {"edges": [{"node": {"title": candidate}}]}},
        }
        success_payload = {"data": {"advancedTitleSearch": {"edges": [{"node": {"title": candidate}}]}}}

        class _SequencedClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def post(self, *_args, **kwargs):
                queries_sent.append(kwargs["json"]["query"])
                call_num = len(queries_sent)
                if call_num == 1:
                    return _Response({"data": {"advancedTitleSearch": {"edges": []}}})
                if call_num == 2:
                    return _Response(error_with_edges)
                return _Response(success_payload)

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _SequencedClient)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        result = await imdb_manager.search_imdb(
            "Original Title",
            2024,
            category="MOVIE",
            secondary_title="Starlight Horizon",
            unattended=True,
            base_dir=str(tmp_path),
            config=config,
        )

        assert result == 1234567
        assert len(queries_sent) == 3
        assert queries_sent[1] == queries_sent[2]

    asyncio.run(run())


def test_search_imdb_malformed_edge_does_not_crash_or_cache_and_allows_fallback(monkeypatch, tmp_path):
    async def run():
        queries_sent: list[str] = []
        candidate = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }

        class _MalformedThenValidClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def post(self, *_args, **kwargs):
                queries_sent.append(kwargs["json"]["query"])
                if len(queries_sent) == 1:
                    return _Response({"data": {"advancedTitleSearch": {"edges": [{"node": {"title": None}}]}}})
                return _Response({"data": {"advancedTitleSearch": {"edges": [{"node": {"title": candidate}}]}}})

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _MalformedThenValidClient)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        result = await imdb_manager.search_imdb(
            "Starlight Horizon",
            2024,
            category="MOVIE",
            unattended=True,
            base_dir=str(tmp_path),
            config=config,
        )

        assert result == 1234567
        assert len(queries_sent) == 2

        cache = cache_for(tmp_path, config)
        cached_narrow = await cache.get(
            "imdb",
            "search",
            'titleTextConstraint: {searchTerm: "Starlight Horizon"}, releaseDateConstraint: {releaseDateRange: {start: "2023-01-01", end: "2025-12-31"}}',
        )
        assert is_cache_miss(cached_narrow)

    asyncio.run(run())


@pytest.mark.parametrize(
    "malformed_title",
    [
        {
            "id": "ttunknown",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": "2024"},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": True},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "runtime": {"seconds": "120"},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "originalTitleText": {"text": 42},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"id": 99, "text": "Movie"},
        },
        {
            "id": "tt" + "1" * 4301,
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 10**309},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "runtime": {"seconds": 10**309},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
            "plot": {"plotText": {"plainText": 123}},
        },
    ],
)
def test_search_imdb_rejects_malformed_edge_fields_in_live_and_cached_responses(monkeypatch, tmp_path, malformed_title):
    async def run():
        valid_candidate = {
            "id": "tt7654321",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        malformed_edges = [
            {"node": {"title": malformed_title}},
            {"node": {"title": valid_candidate}},
        ]
        narrow_key = 'titleTextConstraint: {searchTerm: "Starlight Horizon"}, releaseDateConstraint: {releaseDateRange: {start: "2023-01-01", end: "2025-12-31"}}'
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}
        cache = cache_for(tmp_path, config)

        # Pre-seed a corrupt cached entry to ensure cached reads also reject it instead of crashing ranking/selection.
        await cache.set("imdb", "search", narrow_key, malformed_edges)

        queries_sent: list[str] = []

        class _MalformedThenValidClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def post(self, *_args, **kwargs):
                queries_sent.append(kwargs["json"]["query"])
                if len(queries_sent) == 1:
                    return _Response({"data": {"advancedTitleSearch": {"edges": malformed_edges}}})
                return _Response({"data": {"advancedTitleSearch": {"edges": [{"node": {"title": valid_candidate}}]}}})

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _MalformedThenValidClient)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)

        result = await imdb_manager.search_imdb(
            "Starlight Horizon",
            2024,
            category="MOVIE",
            unattended=True,
            base_dir=str(tmp_path),
            config=config,
        )

        assert result == 7654321
        assert len(queries_sent) == 1

        # Live malformed response must not overwrite cache with a fresh valid entry; verify narrow query still fails validation.
        cached_narrow = await cache.get("imdb", "search", narrow_key)
        assert cached_narrow == malformed_edges

    asyncio.run(run())


@pytest.mark.parametrize(
    "malformed_title",
    [
        {
            "id": "ttunknown",
            "titleText": {"text": "SingleWord"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "SingleWord"},
            "releaseYear": {"year": "2024"},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt" + "1" * 4301,
            "titleText": {"text": "SingleWord"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        },
        {
            "id": "tt1234567",
            "titleText": {"text": "SingleWord"},
            "releaseYear": {"year": 2024},
            "runtime": {"seconds": 10**309},
            "titleType": {"text": "Movie"},
        },
    ],
)
def test_search_imdb_never_caches_or_crashes_on_invalid_id_or_year(monkeypatch, tmp_path, malformed_title):
    async def run():
        clients_created = 0
        payload = {"data": {"advancedTitleSearch": {"edges": [{"node": {"title": malformed_title}}]}}}

        def _make_client():
            nonlocal clients_created
            clients_created += 1
            return _Client(payload)

        async def _no_sleep(_delay):
            return None

        monkeypatch.setattr("src.imdb.httpx.AsyncClient", _make_client)
        monkeypatch.setattr("src.imdb.asyncio.sleep", _no_sleep)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        first = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)
        second = await imdb_manager.search_imdb("SingleWord", 2024, category="MOVIE", unattended=True, base_dir=str(tmp_path), config=config)

        assert first == 0
        assert second == 0
        assert clients_created == 2

        cache = cache_for(tmp_path, config)
        cached_narrow = await cache.get(
            "imdb",
            "search",
            'titleTextConstraint: {searchTerm: "SingleWord"}, releaseDateConstraint: {releaseDateRange: {start: "2023-01-01", end: "2025-12-31"}}',
        )
        cached_wide = await cache.get("imdb", "search", 'titleTextConstraint: {searchTerm: "SingleWord"}')
        assert is_cache_miss(cached_narrow)
        assert is_cache_miss(cached_wide)

    asyncio.run(run())


def test_search_imdb_keeps_valid_top_hit_when_lower_edge_is_malformed_without_caching(monkeypatch, tmp_path):
    async def run():
        valid_top_hit = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        malformed_lower_edge = {"node": {"title": {"id": "ttbad", "releaseYear": {"year": "nope"}}}}
        payload = {
            "data": {
                "advancedTitleSearch": {
                    "edges": [
                        {"node": {"title": valid_top_hit}},
                        malformed_lower_edge,
                    ]
                }
            }
        }
        client = _Client(payload)
        monkeypatch.setattr("src.imdb.httpx.AsyncClient", lambda: client)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        result = await imdb_manager.search_imdb(
            "Starlight Horizon",
            2024,
            category="MOVIE",
            unattended=True,
            base_dir=str(tmp_path),
            config=config,
        )

        assert result == 1234567
        assert len(client.requests) == 1

        cache = cache_for(tmp_path, config)
        cached_narrow = await cache.get(
            "imdb",
            "search",
            'titleTextConstraint: {searchTerm: "Starlight Horizon"}, releaseDateConstraint: {releaseDateRange: {start: "2023-01-01", end: "2025-12-31"}}',
        )
        assert is_cache_miss(cached_narrow)

    asyncio.run(run())


def test_search_imdb_handles_null_title_text_without_crashing_ranking(monkeypatch, tmp_path):
    async def run():
        valid_top_hit = {
            "id": "tt1234567",
            "titleText": {"text": "Starlight Horizon"},
            "releaseYear": {"year": 2024},
            "titleType": {"text": "Movie"},
        }
        null_title_edge = {
            "node": {
                "title": {
                    "id": "tt9999999",
                    "titleText": {"text": None},
                    "releaseYear": {"year": 2024},
                    "titleType": {"text": "Movie"},
                }
            }
        }
        payload = {
            "data": {
                "advancedTitleSearch": {
                    "edges": [
                        {"node": {"title": valid_top_hit}},
                        null_title_edge,
                    ]
                }
            }
        }
        client = _Client(payload)
        monkeypatch.setattr("src.imdb.httpx.AsyncClient", lambda: client)
        config = {"DEFAULT": {"metadata_cache_enabled": True, "metadata_cache_dir": "cache"}}

        result = await imdb_manager.search_imdb(
            "Starlight Horizon",
            2024,
            category="MOVIE",
            unattended=True,
            base_dir=str(tmp_path),
            config=config,
        )

        assert result == 1234567
        assert len(client.requests) == 1

    asyncio.run(run())
