# ruff: noqa: S101
import asyncio
from http.cookiejar import CookieJar

import httpx
import pytest

from src.meta import Meta
from src.trackers.torrentleech import TorrentLeech


@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, "<title>Example page :: TorrentLeech.org</title>", True),
        (200, "<title>Login :: TorrentLeech.org</title>", False),
        (301, "<title>301 Moved Permanently</title>", False),
        (302, "", False),
    ],
)
def test_login_requires_an_authenticated_page(monkeypatch, force, status, body, expected):
    tracker = TorrentLeech({"DEFAULT": {}, "TRACKERS": {"TORRENTLEECH": {"api_upload": False}}})
    requested = []

    async def load_cookies(_meta, _tracker):
        return CookieJar()

    def respond(request):
        requested.append(request.url.path)
        return httpx.Response(status, text=body)

    async def run():
        await tracker.session.aclose()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as session:
            tracker.session = session
            return await tracker.login(Meta(), force=force)

    monkeypatch.setattr(tracker.cookie_validator, "load_session_cookies", load_cookies)

    assert asyncio.run(run()) is expected
    assert requested == ["/torrents/browse/index/" if force else "/torrents/upload/"]
