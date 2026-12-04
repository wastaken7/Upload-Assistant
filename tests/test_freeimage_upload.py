import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from src import uploadscreens
from src.configvalidator import IMAGE_HOST_API_KEYS, VALID_IMAGE_HOSTS


def _mock_client(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    real_client = httpx.AsyncClient
    monkeypatch.setattr(uploadscreens.httpx, "AsyncClient", lambda *args, **kwargs: real_client(*args, transport=httpx.MockTransport(handler), **kwargs))


def _image(tmp_path: Path) -> str:
    image = tmp_path / "screen.png"
    image.write_bytes(b"png")
    return str(image)


def test_freeimage_upload_forces_https(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body: dict[str, Any] = {
            "status_code": 200,
            "success": {"message": "image uploaded", "code": 200},
            "image": {
                "url": "http://iili.io/AbCdEf.png",
                "url_viewer": "http://freeimage.host/i/AbCdEf",
                "medium": {"url": "http://iili.io/AbCdEf.md.png"},
            },
            "status_txt": "OK",
        }
        return httpx.Response(200, json=body, request=request)

    _mock_client(monkeypatch, handler)
    result = asyncio.run(uploadscreens.upload_freeimage(_image(tmp_path), {"DEFAULT": {"freeimage_api": "own-key"}}, 30))

    assert result["status"] == "success"
    assert result["raw_url"] == "https://iili.io/AbCdEf.png"
    assert result["img_url"] == "https://iili.io/AbCdEf.md.png"
    assert result["web_url"] == "https://freeimage.host/i/AbCdEf"
    request = captured[0]
    assert str(request.url) == "https://freeimage.host/api/1/upload"
    body = request.content
    assert b'name="key"\r\n\r\nown-key' in body
    assert b'name="source"; filename="screen.png"' in body


def test_freeimage_upload_needs_own_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected without a key")

    _mock_client(monkeypatch, handler)
    result = asyncio.run(uploadscreens.upload_freeimage(_image(tmp_path), {"DEFAULT": {"freeimage_api": "  "}}, 30))
    assert result == {"status": "failed", "reason": "Missing freeimage.host API key"}


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, {"status_code": 400, "error": {"message": "Invalid API v1 key.", "code": 100}}),
        (200, {"status_code": 200, "image": {"url": "https://example.com/elsewhere.png"}}),
        (200, {"status_code": 200, "image": {"url": "javascript:alert(1)"}}),
    ],
)
def test_freeimage_upload_rejects_errors_and_foreign_urls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int, body: dict[str, Any]) -> None:
    _mock_client(monkeypatch, lambda request: httpx.Response(status, json=body, request=request))
    result = asyncio.run(uploadscreens.upload_freeimage(_image(tmp_path), {"DEFAULT": {"freeimage_api": "own-key"}}, 30))
    assert result["status"] == "failed"


def test_freeimage_is_opt_in_host() -> None:
    assert "freeimage" in VALID_IMAGE_HOSTS
    assert IMAGE_HOST_API_KEYS["freeimage"] == "freeimage_api"
