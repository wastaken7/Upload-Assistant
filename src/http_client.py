# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Event-loop-aware pooled httpx.AsyncClient helpers for stateless HTTP endpoints.

Strictly for stateless endpoints (Bearer/API-key APIs, public image hosts, public
image downloads). NEVER use for cookie-authenticated trackers so session cookies
cannot leak across requests or trackers.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.cookiejar
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, TypedDict
from weakref import WeakKeyDictionary

import httpx

logger = logging.getLogger(__name__)

_ORIG_ASYNC_CLIENT = httpx.AsyncClient

DEFAULT_LIMITS = httpx.Limits(
    max_keepalive_connections=40,
    max_connections=100,
    keepalive_expiry=30.0,
)

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class _TimeoutKwargs(TypedDict, total=False):
    timeout: float | httpx.Timeout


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

_LOOP_CLIENTS_LOCK = threading.Lock()
_LOOP_CLIENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[_ClientKey, httpx.AsyncClient]] = WeakKeyDictionary()


def is_mocked_async_client() -> bool:
    """Return True when ``httpx.AsyncClient`` has been monkeypatched to a non-httpx fake/factory."""
    current: object = httpx.AsyncClient
    return not (isinstance(current, type) and issubclass(current, _ORIG_ASYNC_CLIENT))


def request_timeout_kwargs(timeout: float | httpx.Timeout | None) -> _TimeoutKwargs:
    """Return per-request ``timeout`` kwargs for real pooled clients, or ``{}`` when mocked.

    Mocked ``httpx.AsyncClient`` factories in unit tests receive ``timeout`` at client
    construction time via :func:`stateless_async_client`, and their fake request methods
    often do not accept a per-request ``timeout`` keyword argument.
    """
    if timeout is None or is_mocked_async_client():
        return {}
    return {"timeout": timeout}


def _discard_closed_loop_client(client: httpx.AsyncClient) -> None:
    """Close underlying sockets held by a pooled client whose owning loop is already closed."""
    if client.is_closed:
        return
    transports: list[Any] = []
    default_transport = getattr(client, "_transport", None)
    if default_transport is not None:
        transports.append(default_transport)
    mounts = getattr(client, "_mounts", None)
    if isinstance(mounts, dict):
        transports.extend(mounts.values())
    for http_transport in transports:
        pool = getattr(http_transport, "_pool", None)
        connections = getattr(pool, "_connections", None)
        if not connections:
            continue
        for conn in list(connections):
            inner = getattr(conn, "_connection", None) or conn
            network_stream = getattr(inner, "_network_stream", None)
            stream = getattr(network_stream, "_stream", None)
            while stream is not None and not hasattr(stream, "_transport"):
                next_stream = getattr(stream, "transport_stream", None)
                if next_stream is None or next_stream is stream:
                    break
                stream = next_stream
            io_transport = getattr(stream, "_transport", None)
            if io_transport is None:
                continue
            raw_transport = getattr(getattr(io_transport, "_ssl_protocol", None), "_transport", None) or io_transport
            sock = getattr(raw_transport, "_sock", None)
            if sock is None:
                extra = io_transport.get_extra_info("socket") if hasattr(io_transport, "get_extra_info") else None
                sock = getattr(extra, "_sock", extra)
            if sock is not None and hasattr(sock, "close"):
                with contextlib.suppress(Exception):
                    sock.close()
            for target_transport in (io_transport, raw_transport):
                with contextlib.suppress(Exception):
                    target_transport._sock = None
                with contextlib.suppress(Exception):
                    target_transport._closing = True
        with contextlib.suppress(Exception):
            connections.clear()


def _prune_closed_loops() -> None:
    """Discard cached clients bound to event loops that have already closed."""
    stale_clients: list[httpx.AsyncClient] = []
    with _LOOP_CLIENTS_LOCK:
        closed_loops = [loop for loop in list(_LOOP_CLIENTS.keys()) if loop.is_closed()]
        for closed_loop in closed_loops:
            clients_map = _LOOP_CLIENTS.pop(closed_loop, None)
            if clients_map:
                stale_clients.extend(clients_map.values())
    for client in stale_clients:
        with contextlib.suppress(Exception):
            _discard_closed_loop_client(client)


def get_shared_async_client(
    *,
    follow_redirects: bool = False,
    trust_env: bool = True,
    verify: bool = True,
) -> httpx.AsyncClient:
    """Return a pooled stateless ``httpx.AsyncClient`` bound to the running event loop.

    Clients are keyed by the running event loop and ``(client_cls, follow_redirects,
    trust_env, verify)``, recreated if closed, and pruned whenever a previous loop closes,
    so multiple ``asyncio.run()`` calls never hit ``Event loop is closed`` errors or leak
    sockets/loops. Pass per-request ``timeout=`` on calls instead of fragmenting pools.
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

    _prune_closed_loops()
    loop = asyncio.get_running_loop()
    client_cls = httpx.AsyncClient
    key: _ClientKey = (client_cls, follow_redirects, trust_env, verify)
    with _LOOP_CLIENTS_LOCK:
        loop_cache = _LOOP_CLIENTS.get(loop)
        client = loop_cache.get(key) if loop_cache is not None else None
        if client is not None and not client.is_closed:
            return client

    client = client_cls(
        limits=DEFAULT_LIMITS,
        timeout=DEFAULT_TIMEOUT,
        cookies=_no_storage_cookie_jar(),
        follow_redirects=follow_redirects,
        trust_env=trust_env,
        verify=verify,
    )
    with _LOOP_CLIENTS_LOCK:
        loop_cache = _LOOP_CLIENTS.setdefault(loop, {})
        existing = loop_cache.get(key)
        if existing is not None and not existing.is_closed:
            return existing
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
    """Yield a pooled stateless ``AsyncClient``, or a scoped client when mocked in tests.

    ``timeout`` is forwarded to monkeypatched fake ``httpx.AsyncClient`` constructors so
    test doubles keep working; for real pooled clients, pass per-request timeouts via
    :func:`request_timeout_kwargs` so requests with different timeouts share one pool.
    """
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
    _prune_closed_loops()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _LOOP_CLIENTS_LOCK:
        clients_map = _LOOP_CLIENTS.pop(loop, None)
        clients = list(clients_map.values()) if clients_map else []
    if not clients:
        return
    errors: list[Exception] = []
    for client in clients:
        try:
            if not client.is_closed:
                await client.aclose()
        except Exception as exc:
            errors.append(exc)
    if errors:
        logger.warning(
            "Failed to close %d shared async HTTP client(s): %s",
            len(errors),
            "; ".join(f"{type(err).__name__}: {err}" for err in errors),
        )
