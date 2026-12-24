# ruff: noqa: S101

import asyncio
import gc
import io
import logging
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from src import http_client, rehostimages, trackermeta, uploadscreens
from src.meta import Meta


def _make_png(width: int = 1920, height: int = 1080) -> bytes:
    img = Image.new("RGB", (width, height), color=(24, 48, 96))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_shared_client_reuses_within_loop_and_isolates_options() -> None:
    async def exercise() -> None:
        try:
            c1 = http_client.get_shared_async_client()
            c2 = http_client.get_shared_async_client()
            c_redir = http_client.get_shared_async_client(follow_redirects=True)
            c_no_env = http_client.get_shared_async_client(trust_env=False)
            c_no_verify = http_client.get_shared_async_client(verify=False)

            async with http_client.stateless_async_client(timeout=10.0) as slow, http_client.stateless_async_client(timeout=40.0) as slower:
                assert slow is c1
                assert slower is c1
            async with (
                http_client.stateless_async_client(timeout=10.0, follow_redirects=True) as redir_10,
                http_client.stateless_async_client(timeout=40.0, follow_redirects=True) as redir_40,
            ):
                assert redir_10 is c_redir
                assert redir_40 is c_redir
            assert c1.timeout == http_client.DEFAULT_TIMEOUT
            assert http_client.request_timeout_kwargs(10.0) == {"timeout": 10.0}
            assert http_client.request_timeout_kwargs(None) == {}
            assert c1 is c2
            assert c1 is not c_redir
            assert c1 is not c_no_env
            assert c1 is not c_no_verify
            assert not c1.is_closed
        finally:
            await http_client.close_shared_async_clients()

    asyncio.run(exercise())


def test_shared_client_survives_multiple_asyncio_run_calls() -> None:
    seen_ids: list[int] = []

    async def exercise() -> None:
        client = http_client.get_shared_async_client()
        assert not client.is_closed
        seen_ids.append(id(client))
        await http_client.close_shared_async_clients()
        assert client.is_closed

    asyncio.run(exercise())
    asyncio.run(exercise())
    assert len(seen_ids) == 2


def test_shared_client_recreates_when_closed() -> None:
    async def exercise() -> None:
        try:
            c1 = http_client.get_shared_async_client()
            await c1.aclose()
            assert c1.is_closed

            c2 = http_client.get_shared_async_client()
            assert c2 is not c1
            assert not c2.is_closed
        finally:
            await http_client.close_shared_async_clients()

    asyncio.run(exercise())


def test_stateless_async_client_respects_monkeypatched_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            created.append(kwargs)
            self.entered = False
            self.exited = False

        async def __aenter__(self) -> FakeClient:
            self.entered = True
            return self

        async def __aexit__(self, *_args: object) -> None:
            self.exited = True

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: FakeClient(**kwargs))

    async def exercise() -> None:
        assert http_client.is_mocked_async_client()
        assert http_client.request_timeout_kwargs(60.0) == {}
        async with http_client.stateless_async_client(follow_redirects=True, timeout=15.0) as client:
            assert isinstance(client, FakeClient)
            assert client.entered
        assert client.exited

    asyncio.run(exercise())
    assert created == [{"follow_redirects": True, "timeout": 15.0}]


def test_uploadscreens_reuses_pooled_client_across_uploads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    orig_client = httpx.AsyncClient
    clients_created = 0
    requests_seen = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests_seen
        requests_seen += 1
        body = {
            "status_code": 200,
            "success": {"message": "ok", "code": 200},
            "image": {
                "url": f"https://iili.io/img{requests_seen}.png",
                "url_viewer": f"https://freeimage.host/i/img{requests_seen}",
                "medium": {"url": f"https://iili.io/img{requests_seen}.md.png"},
            },
        }
        return httpx.Response(200, json=body, request=request)

    class CountingAsyncClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal clients_created
            clients_created += 1
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", CountingAsyncClient)

    img1 = tmp_path / "screen1.png"
    img2 = tmp_path / "screen2.png"
    img3 = tmp_path / "screen3.png"
    for p in (img1, img2, img3):
        p.write_bytes(b"fake-png-bytes")

    config = {"DEFAULT": {"freeimage_api": "test-key"}}

    async def exercise() -> list[dict[str, Any]]:
        try:
            return await asyncio.gather(
                uploadscreens.upload_freeimage(str(img1), config, 30.0),
                uploadscreens.upload_freeimage(str(img2), config, 30.0),
                uploadscreens.upload_freeimage(str(img3), config, 30.0),
            )
        finally:
            await http_client.close_shared_async_clients()

    results = asyncio.run(exercise())
    assert all(r["status"] == "success" for r in results)
    assert requests_seen == 3
    assert clients_created == 1


def test_trackermeta_check_images_downloads_each_image_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    orig_client = httpx.AsyncClient
    png_bytes = _make_png(1920, 1080)
    get_urls: list[str] = []
    clients_created = 0

    def handler(request: httpx.Request) -> httpx.Response:
        get_urls.append(str(request.url))
        return httpx.Response(
            200,
            headers={"Content-Type": "image/png"},
            content=png_bytes,
            request=request,
        )

    class CountingAsyncClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal clients_created
            clients_created += 1
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs.pop("verify", None)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", CountingAsyncClient)
    monkeypatch.setattr(trackermeta, "is_public_http_url", lambda _url: True)
    monkeypatch.setattr(trackermeta, "expected_images", 3)

    meta = Meta(base_dir=str(tmp_path), uuid="single-dl", resolution="1080p")
    imagelist = [
        {"raw_url": "https://iili.io/screen1.png", "img_url": "https://iili.io/screen1.md.png", "web_url": "https://freeimage.host/i/1"},
        {"raw_url": "https://iili.io/screen2.png", "img_url": "https://iili.io/screen2.md.png", "web_url": "https://freeimage.host/i/2"},
    ]

    async def exercise() -> list[dict[str, Any]]:
        try:
            return await trackermeta.check_images_concurrently(imagelist, meta)
        finally:
            await http_client.close_shared_async_clients()

    valid = asyncio.run(exercise())
    assert len(valid) == 2
    assert len(get_urls) == 2
    assert clients_created == 1
    assert (tmp_path / "tmp" / "single-dl" / "screen1.png").read_bytes() == png_bytes
    assert (tmp_path / "tmp" / "single-dl" / "screen2.png").read_bytes() == png_bytes
    assert meta.image_sizes["https://iili.io/screen1.png"] == len(png_bytes)
    assert meta.image_sizes["https://iili.io/screen2.png"] == len(png_bytes)


def test_shared_client_never_stores_or_sends_cookies(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_client = httpx.AsyncClient
    cookie_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cookie_headers.append(request.headers.get("Cookie"))
        return httpx.Response(
            200,
            headers={"Set-Cookie": "session=secret; Path=/"},
            content=b"ok",
            request=request,
        )

    class MockedAsyncClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockedAsyncClient)

    async def exercise() -> None:
        try:
            client = http_client.get_shared_async_client()
            await client.get("https://example.com/first")
            assert len(client.cookies) == 0
            borrower = http_client.get_shared_async_client()
            assert borrower is client
            await borrower.get("https://example.com/second")
            assert len(borrower.cookies) == 0
        finally:
            await http_client.close_shared_async_clients()

    asyncio.run(exercise())
    assert cookie_headers == [None, None]


def test_fetch_verified_image_uses_tls_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_client = httpx.AsyncClient
    png_bytes = _make_png(64, 64)
    verify_values: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "image/png"}, content=png_bytes, request=request)

    class RecordingAsyncClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            verify_values.append(kwargs.get("verify", True))
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", RecordingAsyncClient)
    monkeypatch.setattr(trackermeta, "is_public_http_url", lambda _url: True)

    async def exercise() -> tuple[bytes, int, int] | None:
        try:
            return await trackermeta._fetch_verified_image("https://iili.io/screen.png")
        finally:
            await http_client.close_shared_async_clients()

    result = asyncio.run(exercise())
    assert result is not None
    assert result[1:] == (64, 64)
    assert verify_values == [True]


def test_closed_loop_clients_are_pruned_and_sockets_closed() -> None:
    loop_ref: weakref.ReferenceType[asyncio.AbstractEventLoop] | None = None
    leaked_sock: Any = None

    async def run_without_cleanup() -> None:
        nonlocal loop_ref, leaked_sock

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await reader.read(1024)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
                await writer.drain()
                await asyncio.sleep(0.05)
            finally:
                writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            loop = asyncio.get_running_loop()
            loop_ref = weakref.ref(loop)
            client = http_client.get_shared_async_client()
            response = await client.get(f"http://127.0.0.1:{port}/", **http_client.request_timeout_kwargs(5.0))
            assert response.status_code == 200
            pool = client._transport._pool  # type: ignore[union-attr]
            assert len(pool._connections) == 1
            conn = pool._connections[0]
            stream = conn._connection._network_stream._stream  # type: ignore[union-attr]
            leaked_sock = stream._transport._sock
            assert leaked_sock is not None
            assert leaked_sock.fileno() != -1
        finally:
            server.close()

    async def trigger_prune() -> None:
        try:
            client = http_client.get_shared_async_client()
            assert not client.is_closed
        finally:
            await http_client.close_shared_async_clients()

    asyncio.run(run_without_cleanup())
    gc.collect()
    assert loop_ref is not None
    assert leaked_sock is not None

    asyncio.run(trigger_prune())
    gc.collect()

    assert leaked_sock.fileno() == -1
    assert loop_ref() is None
    assert len(http_client._LOOP_CLIENTS) == 0


def test_close_shared_async_clients_closes_remaining_when_one_raises(caplog: pytest.LogCaptureFixture) -> None:
    async def exercise() -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
        failing = http_client.get_shared_async_client(follow_redirects=False)
        healthy = http_client.get_shared_async_client(follow_redirects=True)
        orig_aclose = failing.aclose

        async def broken_aclose() -> None:
            await orig_aclose()
            raise RuntimeError("aclose failed")

        failing.aclose = broken_aclose  # type: ignore[method-assign]
        await http_client.close_shared_async_clients()
        return failing, healthy

    with caplog.at_level(logging.WARNING, logger="src.http_client"):
        failing, healthy = asyncio.run(exercise())

    assert failing.is_closed
    assert healthy.is_closed
    assert len(http_client._LOOP_CLIENTS) == 0
    assert any("Failed to close 1 shared async HTTP client(s)" in record.message for record in caplog.records)


def test_rehostimages_download_respects_mocked_async_client_without_timeout_arg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    png_bytes = _make_png(64, 64)
    created_kwargs: list[dict[str, Any]] = []
    requested_urls: list[str] = []

    class FakeResponse:
        is_redirect = False
        content = png_bytes

        def raise_for_status(self) -> None:
            pass

    class MinimalFakeClient:
        def __init__(self, **kwargs: Any) -> None:
            created_kwargs.append(kwargs)

        async def __aenter__(self) -> MinimalFakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            pass

        async def get(self, url: str) -> FakeResponse:
            requested_urls.append(url)
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: MinimalFakeClient(**kwargs))
    monkeypatch.setattr(rehostimages, "is_public_http_url", lambda _url: True)

    meta = Meta(base_dir=str(tmp_path), uuid="rehost-mock")
    result = asyncio.run(rehostimages._download_image_for_rehost(meta, "screenshots", "https://example.test/screen.png"))

    assert result is not None
    assert result.read_bytes() == png_bytes
    assert requested_urls == ["https://example.test/screen.png"]
    assert created_kwargs == [{"follow_redirects": False, "trust_env": False, "timeout": 60.0}]


def test_rehostimages_download_preserves_redirect_cookies_without_leaking_between_downloads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    orig_client = httpx.AsyncClient
    png_bytes = _make_png(64, 64)
    seen_cookies: dict[str, list[str | None]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen_cookies.setdefault(path, []).append(request.headers.get("Cookie"))
        if path == "/redirect.png":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://images.example.test/final.png",
                    "Set-Cookie": "rehost_token=hop-secret; Path=/",
                },
                request=request,
            )
        if path == "/final.png":
            if request.headers.get("Cookie") != "rehost_token=hop-secret":
                return httpx.Response(403, content=b"missing cookie", request=request)
            return httpx.Response(200, headers={"Content-Type": "image/png"}, content=png_bytes, request=request)
        if path == "/other.png":
            return httpx.Response(200, headers={"Content-Type": "image/png"}, content=png_bytes, request=request)
        if path == "/private-redirect.png":
            return httpx.Response(
                302,
                headers={"Location": "http://127.0.0.1/secret.png"},
                request=request,
            )
        return httpx.Response(404, request=request)

    class MockTransportClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockTransportClient)
    monkeypatch.setattr(
        rehostimages,
        "is_public_http_url",
        lambda url: not url.startswith("http://127.0.0.1"),
    )

    meta = Meta(base_dir=str(tmp_path), uuid="rehost-cookies")

    async def exercise() -> tuple[Path | None, Path | None, Path | None]:
        first = await rehostimages._download_image_for_rehost(meta, "screenshots", "https://images.example.test/redirect.png")
        second = await rehostimages._download_image_for_rehost(meta, "screenshots", "https://images.example.test/other.png")
        blocked = await rehostimages._download_image_for_rehost(meta, "screenshots", "https://images.example.test/private-redirect.png")
        return first, second, blocked

    first_path, second_path, blocked_path = asyncio.run(exercise())

    assert first_path is not None
    assert first_path.read_bytes() == png_bytes
    assert second_path is not None
    assert second_path.read_bytes() == png_bytes
    assert blocked_path is None
    assert seen_cookies["/redirect.png"] == [None]
    assert seen_cookies["/final.png"] == ["rehost_token=hop-secret"]
    assert seen_cookies["/other.png"] == [None]
    assert "/secret.png" not in seen_cookies


def test_trackermeta_check_images_saves_query_string_urls_safely(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    orig_client = httpx.AsyncClient
    png_bytes_a = _make_png(1920, 1080)
    png_bytes_b = _make_png(1920, 1080) + b"\x00"

    def handler(request: httpx.Request) -> httpx.Response:
        content = png_bytes_b if "v=2" in str(request.url) else png_bytes_a
        return httpx.Response(200, headers={"Content-Type": "image/png"}, content=content, request=request)

    class MockTransportClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            kwargs.pop("verify", None)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", MockTransportClient)
    monkeypatch.setattr(trackermeta, "is_public_http_url", lambda _url: True)
    monkeypatch.setattr(trackermeta, "expected_images", 5)

    meta = Meta(base_dir=str(tmp_path), uuid="query-urls", resolution="1080p")
    url_a = "https://iili.io/screen.png?v=1&token=abc"
    url_b = "https://iili.io/screen.png?v=2&token=xyz"
    url_root = "https://iili.io/?id=42"
    imagelist = [
        {"raw_url": url_a, "img_url": url_a, "web_url": "https://freeimage.host/i/a"},
        {"raw_url": url_b, "img_url": url_b, "web_url": "https://freeimage.host/i/b"},
        {"raw_url": url_root, "img_url": url_root, "web_url": "https://freeimage.host/i/c"},
    ]

    async def exercise() -> list[dict[str, Any]]:
        try:
            return await trackermeta.check_images_concurrently(imagelist, meta)
        finally:
            await http_client.close_shared_async_clients()

    valid = asyncio.run(exercise())
    assert len(valid) == 3
    save_dir = tmp_path / "tmp" / "query-urls"
    saved_files = sorted(save_dir.iterdir())
    assert len(saved_files) == 3
    for saved in saved_files:
        assert "?" not in saved.name
        assert "&" not in saved.name
    assert (save_dir / trackermeta._safe_image_filename(url_a)).read_bytes() == png_bytes_a
    assert (save_dir / trackermeta._safe_image_filename(url_b)).read_bytes() == png_bytes_b
    assert (save_dir / trackermeta._safe_image_filename(url_root)).read_bytes() == png_bytes_a
    assert meta.image_sizes[url_a] == len(png_bytes_a)
    assert meta.image_sizes[url_b] == len(png_bytes_b)
    assert meta.image_sizes[url_root] == len(png_bytes_a)


def test_safe_image_filename_hashes_truncated_and_sanitized_names() -> None:
    assert trackermeta._safe_image_filename("https://iili.io/screen1.png") == "screen1.png"

    long_a = f"https://iili.io/{'a' * 120}_01.png"
    long_b = f"https://iili.io/{'a' * 120}_02.png"
    name_a = trackermeta._safe_image_filename(long_a)
    name_b = trackermeta._safe_image_filename(long_b)
    assert name_a != name_b
    assert name_a.endswith(".png")
    assert name_b.endswith(".png")

    sanitized_a = trackermeta._safe_image_filename("https://iili.io/shot:1.png")
    sanitized_b = trackermeta._safe_image_filename("https://iili.io/shot*1.png")
    assert sanitized_a != sanitized_b
    assert ":" not in sanitized_a
    assert "*" not in sanitized_b


def test_fetch_verified_image_rejects_non_public_urls_before_http_request(monkeypatch: pytest.MonkeyPatch) -> None:
    requests_made: list[str] = []

    class FailingAsyncClient:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            requests_made.append("client-created")
            raise AssertionError("HTTP client must not be created for non-public image URLs")

    monkeypatch.setattr(httpx, "AsyncClient", FailingAsyncClient)

    async def exercise() -> tuple[tuple[bytes, int, int] | None, tuple[bytes, int, int] | None]:
        loopback = await trackermeta._fetch_verified_image("http://127.0.0.1/secret.png")
        private = await trackermeta._fetch_verified_image("http://10.0.0.1/internal.png")
        return loopback, private

    loopback_res, private_res = asyncio.run(exercise())
    assert loopback_res is None
    assert private_res is None
    assert requests_made == []


def test_fetch_verified_image_times_out_during_dns_check_without_http_request(monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    release = threading.Event()
    requests_made: list[str] = []

    def slow_is_public(_url: str) -> bool:
        started.set()
        release.wait(timeout=5.0)
        return True

    class FailingAsyncClient:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            requests_made.append("client-created")
            raise AssertionError("HTTP client must not be created when URL resolution times out")

    monkeypatch.setattr(trackermeta, "is_public_http_url", slow_is_public)
    monkeypatch.setattr(httpx, "AsyncClient", FailingAsyncClient)

    async def exercise() -> tuple[bytes, int, int] | None:
        try:
            return await trackermeta._fetch_verified_image(
                "https://iili.io/slow-dns.png",
                timeout=httpx.Timeout(0.05, connect=0.05),
            )
        finally:
            release.set()

    result = asyncio.run(exercise())
    assert started.is_set()
    assert result is None
    assert requests_made == []


def test_pooled_requests_share_client_with_distinct_per_request_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_client = httpx.AsyncClient
    clients_created = 0
    seen_read_timeouts: list[float | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeout_ext = request.extensions.get("timeout", {})
        seen_read_timeouts.append(timeout_ext.get("read"))
        return httpx.Response(200, content=b"ok", request=request)

    class CountingAsyncClient(orig_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            nonlocal clients_created
            clients_created += 1
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", CountingAsyncClient)

    async def exercise() -> None:
        try:
            async with http_client.stateless_async_client(timeout=10.0, follow_redirects=True) as c1:
                await c1.get("https://tracker.test/api/search", **http_client.request_timeout_kwargs(10.0))
            async with http_client.stateless_async_client(timeout=40.0, follow_redirects=True) as c2:
                assert c2 is c1
                await c2.post("https://tracker.test/api/upload", **http_client.request_timeout_kwargs(40.0))
        finally:
            await http_client.close_shared_async_clients()

    asyncio.run(exercise())
    assert clients_created == 1
    assert seen_read_timeouts == [10.0, 40.0]


def test_loop_clients_thread_safe_across_concurrent_loops() -> None:
    worker_count = 8
    iterations = 12
    barrier = threading.Barrier(worker_count)

    async def run_loop(follow_redirects: bool, close_explicitly: bool) -> None:
        c1 = http_client.get_shared_async_client(follow_redirects=follow_redirects)
        c2 = http_client.get_shared_async_client(follow_redirects=follow_redirects)
        assert c1 is c2
        assert not c1.is_closed
        if close_explicitly:
            await http_client.close_shared_async_clients()
            assert c1.is_closed

    def worker(worker_id: int) -> int:
        barrier.wait()
        created_count = 0
        for step in range(iterations):
            asyncio.run(run_loop(follow_redirects=bool(step % 2), close_explicitly=(worker_id + step) % 2 == 0))
            created_count += 1
        return created_count

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(worker, worker_id) for worker_id in range(worker_count)]
        results = [future.result() for future in futures]

    assert results == [iterations] * worker_count

    async def final_prune() -> None:
        http_client._prune_closed_loops()
        await http_client.close_shared_async_clients()

    asyncio.run(final_prune())
    gc.collect()
    assert len(http_client._LOOP_CLIENTS) == 0
