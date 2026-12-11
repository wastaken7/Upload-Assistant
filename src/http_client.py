# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Event-loop-aware pooled httpx.AsyncClient helpers for stateless HTTP endpoints.

Strictly for stateless endpoints (Bearer/API-key APIs, public image hosts, public
image downloads). NEVER use for cookie-authenticated trackers so session cookies
cannot leak across requests or trackers.
"""

from __future__ import annotations

import asyncio
import http.cookiejar
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from weakref import WeakKeyDictionary

import httpx

_ORIG_ASYNC_CLIENT = httpx.AsyncClient

DEFAULT_LIMITS = httpx.Limits(
    max_keepalive_connections=40,
    max_connections=100,
    keepalive_expiry=30.0,
)


class _NoStorageCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    """Cookie policy that never stores or returns cookies, keeping shared clients stateless."""

    def set_ok(self, cookie: http.cookiejar.Cookie, request: Any) -> bool:  # noqa: ARG002
        return False

    def return_ok(self, cookie: http.cookiejar.Cookie, request: Any) -> bool:  # noqa: ARG002
        return False


def _no_storage_cookie_jar() -> http.cookiejar.CookieJar:
    """Return a cookie jar that rejects every cookie.

    Passed to ``httpx.AsyncClient(cookies=...)`` as a raw ``CookieJar`` so httpx
    adopts it as-is; wrapping it in ``httpx.Cookies`` would copy it into a fresh
    jar with the default (storing) policy.
    """
    return http.cookiejar.CookieJar(policy=_NoStorageCookiePolicy())


type _ClientKey = tuple[type[httpx.AsyncClient], bool, bool, bool]

_LOOP_CLIENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[_ClientKey, httpx.AsyncClient]] = WeakKeyDictionary()


def is_mocked_async_client() -> bool:
    """Return True when ``httpx.AsyncClient`` has been monkeypatched to a non-httpx fake/factory."""
    current: object = httpx.AsyncClient
    return not (isinstance(current, type) and issubclass(current, _ORIG_ASYNC_CLIENT))


def get_shared_async_client(
    *,
    follow_redirects: bool = False,
    trust_env: bool = True,
    verify: bool = True,
) -> httpx.AsyncClient:
    """Return a pooled stateless ``httpx.AsyncClient`` bound to the running event loop.

    Clients are keyed by the running event loop (via ``WeakKeyDictionary``) and
    ``(client_cls, follow_redirects, trust_env, verify)``, and recreated if closed,
    so multiple ``asyncio.run()`` calls never hit ``Event loop is closed`` errors.
    """
    if is_mocked_async_client():
        kwargs: dict[str, Any] = {}
        if follow_redirects:
            kwargs["follow_redirects"] = follow_redirects
        if not trust_env:
            kwargs["trust_env"] = trust_env
        if not verify:
            kwargs["verify"] = verify
        return httpx.AsyncClient(**kwargs)

    loop = asyncio.get_running_loop()
    client_cls = httpx.AsyncClient
    key: _ClientKey = (client_cls, follow_redirects, trust_env, verify)
    loop_cache = _LOOP_CLIENTS.setdefault(loop, {})
    client = loop_cache.get(key)
    if client is None or client.is_closed:
        client = client_cls(
            limits=DEFAULT_LIMITS,
            cookies=_no_storage_cookie_jar(),
            follow_redirects=follow_redirects,
            trust_env=trust_env,
            verify=verify,
        )
        loop_cache[key] = client
    return client


@asynccontextmanager
async def stateless_async_client(
    *,
    follow_redirects: bool = False,
    timeout: float | httpx.Timeout | None = None,  # noqa: ASYNC109
    trust_env: bool = True,
    verify: bool = True,
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield a pooled stateless ``AsyncClient``, or a scoped client when mocked in tests."""
    if is_mocked_async_client():
        kwargs: dict[str, Any] = {}
        if follow_redirects:
            kwargs["follow_redirects"] = follow_redirects
        if timeout is not None:
            kwargs["timeout"] = timeout
        if not trust_env:
            kwargs["trust_env"] = trust_env
        if not verify:
            kwargs["verify"] = verify
        async with httpx.AsyncClient(**kwargs) as client:
            yield client
        return

    yield get_shared_async_client(
        follow_redirects=follow_redirects,
        trust_env=trust_env,
        verify=verify,
    )


async def close_shared_async_clients() -> None:
    """Close and discard all pooled stateless ``AsyncClient`` instances for the running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    clients = _LOOP_CLIENTS.pop(loop, None)
    if not clients:
        return
    for client in clients.values():
        if not client.is_closed:
            await client.aclose()
