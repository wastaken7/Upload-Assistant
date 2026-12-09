from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from src.artwork import _find_local_artwork_sources, is_valid_cover_image, prepare_artwork
from src.meta import Meta


def test_discovery_reads_only_ranked_candidates_until_each_kind_matches(tmp_path: Path) -> None:
    (tmp_path / "poster.png").touch()
    (tmp_path / "Aurora.mkv").touch()
    (tmp_path / "poster.jpg").mkdir()
    for name in ("Aurora poster.png", "cover.png", "banner.png", "Aurora banner cover.png", "screenshot.png"):
        Image.new("RGB", (16, 16), "navy").save(tmp_path / name)

    with patch("src.artwork.is_valid_cover_image", wraps=is_valid_cover_image) as validate:
        sources = _find_local_artwork_sources(str(tmp_path / "Aurora.mkv"))

    assert sources == {"poster": tmp_path / "Aurora poster.png", "banner": tmp_path / "banner.png"}
    assert [call.args[0].name for call in validate.call_args_list] == ["poster.jpg", "poster.png", "Aurora poster.png", "banner.png"]


def test_discovery_keeps_filename_tiebreak_and_banner_classification(tmp_path: Path) -> None:
    for name in ("Zephyr poster.PNG", "Aurora poster.png", "Aurora cover backdrop.png"):
        Image.new("RGB", (16, 16), "navy").save(tmp_path / name)

    assert _find_local_artwork_sources(str(tmp_path)) == {"poster": tmp_path / "Aurora poster.png", "banner": tmp_path / "Aurora cover backdrop.png"}


@pytest.mark.asyncio
async def test_invalid_local_banner_falls_back_to_mocked_provider(tmp_path: Path) -> None:
    media = tmp_path / "Aurora.mkv"
    media.touch()
    (tmp_path / "banner.png").write_bytes(b"invalid image")
    poster = tmp_path / "poster.png"
    Image.new("RGB", (16, 16), "navy").save(poster)
    buffer = BytesIO()
    Image.new("RGB", (32, 16), "teal").save(buffer, format="PNG")
    meta = Meta(base_dir=str(tmp_path), uuid="aurora", path=str(media), artwork_banner_url="https://aurora.example/banner.png")

    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=buffer.getvalue())

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    with patch("src.artwork.is_public_http_url", return_value=True), patch("src.artwork.httpx.AsyncClient", return_value=client):
        await prepare_artwork(meta)

    assert [(request.method, str(request.url)) for request in requests] == [("GET", meta.artwork_banner_url)]
    assert Path(meta.artwork_path).read_bytes() == poster.read_bytes()
    assert Path(meta.artwork_banner_path).read_bytes() == buffer.getvalue()
