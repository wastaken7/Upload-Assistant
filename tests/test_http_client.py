# ruff: noqa: S101

import asyncio
import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from src import http_client, trackermeta, uploadscreens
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

    async def exercise() -> tuple[bytes, int, int] | None:
        try:
            return await trackermeta._fetch_verified_image("https://iili.io/screen.png")  # noqa: SLF001
        finally:
            await http_client.close_shared_async_clients()

    result = asyncio.run(exercise())
    assert result is not None
    assert result[1:] == (64, 64)
    assert verify_values == [True]
