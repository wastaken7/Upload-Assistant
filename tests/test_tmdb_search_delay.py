# ruff: noqa: S101
"""The first TMDb title variant does not count as a retry."""

from unittest.mock import AsyncMock, call

import httpx
import pytest

from src import tmdb


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("attempted", "match_year", "expected_queries", "delays"),
    [
        (0, "2025", [("Example 2", "2025")], []),
        (1, "2025", [("Example 2", "2025")], [call(1)]),
        (0, "2026", [("Example 2", "2025"), ("Example II", "2025"), ("Example II", "2026")], [call(1)]),
    ],
)
async def test_roman_title_preserves_query_order_and_retry_delays(monkeypatch, attempted, match_year, expected_queries, delays):
    queries = []

    def respond(request):
        params = request.url.params
        queries.append((params["query"], params["year"]))
        results = [{"id": 661, "release_date": f"{match_year}-04-01"}] if params["year"] == match_year else []
        return httpx.Response(200, json={"results": results})

    sleep = AsyncMock()
    client = httpx.AsyncClient
    monkeypatch.setattr(tmdb.asyncio, "sleep", sleep)
    monkeypatch.setattr(tmdb.httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(respond)))

    result = await tmdb.get_tmdb_id("Example II", 2025, "MOVIE", attempted=attempted, unattended=True)

    assert result == (661, "MOVIE")
    assert queries == expected_queries
    assert sleep.await_args_list == delays
