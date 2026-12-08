"""Regression tests for PeerGarden tracker mappings."""

from __future__ import annotations

import asyncio
import json
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from src.meta import Meta
from src.screenshot_manifest import register as register_screenshots
from src.screenshot_review import apply_staged_remote_uploads, delete_screenshot, discard_remote_images
from src.trackers.UNIT3D.peergarden import PeerGarden


def test_peergarden_reverse_book_category_mapping():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    categories = asyncio.run(tracker.get_category_id(Meta(), reverse=True))

    assert categories["6"] == "BOOK"


def test_peergarden_unknown_resolution_uses_other_id():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    resolution = asyncio.run(tracker.get_resolution_id(Meta(), resolution="unknown"))

    assert resolution == {"resolution_id": "10"}


def test_peergarden_get_imdb_non_video_category():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.category = "MUSIC"
    meta.imdb_id = 1234567

    imdb_data = asyncio.run(tracker.get_imdb(meta))
    assert imdb_data == {"imdb": "0"}


def test_peergarden_get_imdb_video_category_missing():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.category = "MOVIE"
    meta.imdb_id = None

    imdb_data = asyncio.run(tracker.get_imdb(meta))
    assert imdb_data == {"imdb": "0"}


def test_peergarden_get_imdb_video_category_valid():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.category = "MOVIE"
    meta.imdb_id = 1234567

    imdb_data = asyncio.run(tracker.get_imdb(meta))
    assert imdb_data == {"imdb": "1234567"}


def test_peergarden_get_data_pops_prohibited_fields():
    from unittest.mock import patch

    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    mock_data = {
        "name": "Test",
        "imdb": "0",
        "free": "0",
        "featured": "0",
        "doubleup": "0",
        "sticky": "0",
        "other_field": "val",
    }

    with patch("src.trackers.UNIT3D.UNIT3D.get_data", new_callable=AsyncMock) as mock_get_data:
        mock_get_data.return_value = mock_data

        result = asyncio.run(tracker.get_data(Meta()))

        assert "free" not in result
        assert "featured" not in result
        assert "doubleup" not in result
        assert "sticky" not in result
        assert result["imdb"] == "0"
        assert result["other_field"] == "val"


@pytest.mark.parametrize(
    ("screenshot_count", "requested_count", "description", "hosted_images"),
    [(0, 3, "", False), (0, 3, "", True), (1, 1, " \n", True), (2, 2, "", True), (13, 13, "Example description", True), (13, 3, "", False), (2, 0, "", False)],
)
def test_peergarden_uploads_native_screenshot_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, screenshot_count: int, requested_count: int, description: str, hosted_images: bool
) -> None:
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {"api_key": "test-key"}}})
    hosted_url = "https://images.example/old.png"
    signature = "Shared with Upload-Assistant 1.2.3 (fork)"
    meta = Meta(
        base_dir=str(tmp_path),
        uuid="release",
        name="Example Movie",
        category="MOVIE",
        filelist=["movie.mkv"],
        type="WEBDL",
        description=description,
        image_list=[{"raw_url": hosted_url, "img_url": hosted_url, "web_url": hosted_url}] if hosted_images else [],
        ua_signature=signature,
        screens=requested_count,
        debug=False,
        language_checked=True,
        tracker_status={"PEERGARDEN": {}},
    )
    if screenshot_count == 2 and requested_count == 2:
        meta.is_disc = "DVD"
        meta.discs = [{"type": "DVD", "vob": "VTS_01_1.VOB", "vob_mi": "Example DVD details"}]
        meta.filelist = []
    release_dir = tmp_path / "tmp" / meta.uuid
    screenshots_dir = release_dir / "screenshots"
    screenshots_dir.mkdir(parents=True)
    (release_dir / "MEDIAINFO_CLEANPATH.txt").write_text("Example MediaInfo", encoding="utf-8")
    (release_dir / "release.nfo").write_bytes(b"Example NFO")
    torrent = release_dir / "BASE.torrent"
    torrent.write_bytes(b"Example torrent")
    broken = screenshots_dir / "broken.png"
    broken.write_bytes(b"Not an image")
    oversized = screenshots_dir / "oversized.png"
    Image.new("RGB", (2, 2)).save(oversized)
    with oversized.open("r+b") as image_file:
        image_file.truncate(10 * 1024 * 1024 + 1)
    paths = []
    for index in range(screenshot_count):
        path = screenshots_dir / f"shot{index}.png"
        Image.new("RGB", (2, 2), (index, 0, 0)).save(path)
        paths.append(path)
    registered = register_screenshots(meta.base_dir, meta.uuid, [broken, oversized, *paths], "main")
    expected = registered[2 : 2 + min(requested_count, 12)]

    def upload(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == tracker.upload_url
        form = BytesParser(policy=policy.default).parsebytes(f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + request.content)
        screenshots = []
        fields = {}
        for part in form.iter_parts():
            key = part.get_param("name", header="content-disposition")
            if key == "screenshots[]":
                screenshots.append((part.get_filename(), part.get_content_type(), part.get_payload(decode=True)))
            else:
                fields[key] = part.get_payload(decode=True)

        assert screenshots == [(path.name, "image/png", path.read_bytes()) for path in expected]
        assert fields["torrent"] == b"Example torrent"
        assert fields["nfo"] == b"Example NFO"
        uses_hosted_images = hosted_images and not expected
        assert (hosted_url.encode() in fields["description"]) is uses_hosted_images
        if description.strip():
            assert description.encode() in fields["description"]
        if meta.is_disc == "DVD":
            assert b"Example DVD details" in fields["description"]
        if description.strip() or uses_hosted_images or meta.is_disc == "DVD":
            assert signature.encode() in fields["description"]
        else:
            assert fields["description"] == b""
        return httpx.Response(200, json={"success": True, "data": f"{tracker.base_url}/torrent/download/7.example"})

    monkeypatch.setattr(tracker.common, "get_base_torrent_path", AsyncMock(return_value=torrent))
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", AsyncMock())
    monkeypatch.setattr(tracker, "observe_api_key_expiry", lambda *_: None)
    client = httpx.AsyncClient(transport=httpx.MockTransport(upload))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient", lambda **_: client)

    assert asyncio.run(tracker.upload(meta))
    assert meta.tracker_status["PEERGARDEN"]["torrent_id"] == "7"


@pytest.mark.parametrize("review", ["discard", "legacy_discard", "replace_and_add", "replace_then_discard"])
def test_peergarden_preserves_hosted_screenshot_review(tmp_path: Path, review: str) -> None:
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})
    meta = Meta(base_dir=str(tmp_path), uuid="release", category="GAME", screens=3, language_checked=True)
    release = tmp_path / "tmp" / meta.uuid
    screenshots = release / "screenshots"
    screenshots.mkdir(parents=True)
    paths = [screenshots / "one.png", screenshots / "two.png"]
    for path in paths:
        Image.new("RGB", (2, 2)).save(path)
    paths = register_screenshots(meta.base_dir, meta.uuid, paths, "main")
    meta.image_list = [
        {"raw_url": f"https://images.example/{index}.png", "web_url": f"https://images.example/{index}", "source_file": path.name}
        for index, path in enumerate(paths)
    ]
    old_url = meta.image_list[0]["raw_url"]

    if review in {"replace_and_add", "replace_then_discard"}:
        pending: list[tuple[int | None, Path]] = [(0, screenshots / "replacement.png")]
        if review == "replace_and_add":
            pending.append((None, screenshots / "addition.png"))
        for _index, path in pending:
            Image.new("RGB", (2, 2)).save(path)
        updated = [{"raw_url": f"https://images.example/{path.name}", "web_url": f"https://images.example/{path.name}"} for _index, path in pending]
        meta.image_list = apply_staged_remote_uploads(release, meta.image_list, updated, pending)
        if review == "replace_then_discard":
            delete_screenshot(release, {"image_list": meta.image_list}, "remote-0")
            meta.image_list, _ = discard_remote_images(release, meta.image_list)
    elif review == "legacy_discard":
        (release / "screenshot_review.json").write_text(json.dumps({"discarded_remote_urls": [old_url]}), encoding="utf-8")
        meta.image_list, _ = discard_remote_images(release, meta.image_list)
    else:
        delete_screenshot(release, {"image_list": meta.image_list}, "remote-0")
        meta.image_list, _ = discard_remote_images(release, meta.image_list)

    data, files = asyncio.run(tracker.get_upload_payload(meta))

    assert old_url not in data["description"]
    if review == "replace_and_add":
        assert files == []
        assert all(image["raw_url"] in data["description"] for image in meta.image_list)
    else:
        assert files == [("screenshots[]", (paths[1].name, paths[1].read_bytes(), "image/png"))]


@pytest.mark.parametrize("known_retained", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_peergarden_never_attaches_an_unmapped_discard(tmp_path: Path, known_retained: bool, legacy: bool) -> None:
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})
    meta = Meta(base_dir=str(tmp_path), uuid="release", category="GAME", screens=1, language_checked=True)
    release = tmp_path / "tmp" / meta.uuid
    directory = release / "screenshots"
    directory.mkdir(parents=True)
    discarded = directory / "a.png"
    retained = directory / "b.png"
    Image.new("RGB", (2, 2), "red").save(discarded)
    Image.new("RGB", (2, 2), "blue").save(retained)
    _, retained = register_screenshots(meta.base_dir, meta.uuid, [discarded, retained], "main")
    urls = ["https://images.example/a.png", "https://images.example/b.png"]
    meta.image_list = [{"raw_url": url, "web_url": url} for url in urls]
    if known_retained:
        meta.image_list[1]["source_file"] = retained.name
    if legacy:
        (release / "screenshot_review.json").write_text(json.dumps({"discarded_remote_urls": urls[:1]}), encoding="utf-8")
    else:
        delete_screenshot(release, {"image_list": meta.image_list}, "remote-0")
    meta.image_list, _ = discard_remote_images(release, meta.image_list)

    fields, files = asyncio.run(tracker.get_upload_payload(meta))
    assert urls[0] not in fields["description"]
    if known_retained:
        assert files == [("screenshots[]", (retained.name, retained.read_bytes(), "image/png"))]
    else:
        assert files == []
        assert urls[1] in fields["description"]

    # Removing the last hosted frame should still allow a newly captured frame.
    delete_screenshot(release, {"image_list": meta.image_list}, "remote-0")
    meta.image_list, _ = discard_remote_images(release, meta.image_list)
    assert asyncio.run(tracker.get_upload_payload(meta))[1] == []
    new = directory / "new.png"
    Image.new("RGB", (2, 2), "green").save(new)
    (new,) = register_screenshots(meta.base_dir, meta.uuid, [new], "main")
    meta.image_list, _ = discard_remote_images(release, meta.image_list)
    assert asyncio.run(tracker.get_upload_payload(meta))[1] == [("screenshots[]", (new.name, new.read_bytes(), "image/png"))]


def test_peergarden_get_keywords_truncated_to_255():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.keywords = ["action", "b" * 240, "adventure"]

    keywords_data = asyncio.run(tracker.get_keywords(meta))
    res = keywords_data["keywords"]
    assert len(res) <= 255
    assert res == f"action, {'b' * 240}"
    assert "adventure" not in res


def test_peergarden_anime_tv_uses_anime_category():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.category = "TV"
    meta.anime = True

    category_data = asyncio.run(tracker.get_category_id(meta))
    assert category_data == {"category_id": "11"}


def test_peergarden_anime_movie_uses_movie_category():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})

    meta = Meta()
    meta.category = "MOVIE"
    meta.anime = True

    category_data = asyncio.run(tracker.get_category_id(meta))
    assert category_data == {"category_id": "1"}


def test_peergarden_has_exact_match_only_attr():
    tracker = PeerGarden({"DEFAULT": {}, "TRACKERS": {"PEERGARDEN": {}}})
    assert getattr(tracker, "exact_match_only", False) is True
    assert getattr(tracker, "allows_dupes", False) is True


def test_peergarden_filter_dupes_allows_different_release_group_or_encode():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.name = "Movie.2024.1080p.WEB-DL.GroupB"
    meta.filelist = ["/path/to/Movie.2024.1080p.WEB-DL.GroupB.mkv"]
    meta.source_size = 4200000000

    candidate = {
        "name": "Movie.2024.1080p.WEB-DL.GroupA",
        "size": 4000000000,
        "files": ["Movie.2024.1080p.WEB-DL.GroupA.mkv"],
        "file_count": 1,
        "id": 101,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert result == []


def test_peergarden_filter_dupes_blocks_exact_renamed_release():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.name = "Awesome.Movie.2024.1080p"
    meta.filelist = ["/path/to/movie.2024.1080p.web-dl.x264-release.mkv"]
    meta.source_size = 4000000000

    candidate = {
        "name": "Renamed.Movie.Title.2024",
        "size": 4000000000,
        "files": ["movie.2024.1080p.web-dl.x264-release.mkv"],
        "file_count": 1,
        "id": 202,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert len(result) == 1
    assert result[0]["id"] == 202


def test_peergarden_filter_dupes_allows_same_filename_with_different_size():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.name = "Awesome.Movie.2024.1080p"
    meta.filelist = ["/path/to/movie.2024.1080p.web-dl.x264-release.mkv"]
    meta.source_size = 4000000000

    candidate = {
        "name": "Renamed.Movie.Title.2024",
        "size": 4100000000,
        "files": ["movie.2024.1080p.web-dl.x264-release.mkv"],
        "file_count": 1,
        "id": 203,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert result == []


def test_peergarden_filter_dupes_blocks_exact_disc_release():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.is_disc = "BDMV"
    meta.name = "Movie.2024.UHD.COMPLETE.BLURAY"
    meta.source_size = 45000000000

    candidate = {
        "name": "Movie.2024.UHD.COMPLETE.BLURAY",
        "size": 45000000000,
        "files": [],
        "file_count": 120,
        "id": 303,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert len(result) == 1
    assert result[0]["id"] == 303


def test_peergarden_filter_dupes_blocks_exact_renamed_disc_release():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.is_disc = "BDMV"
    meta.name = "Movie.2024.UHD.COMPLETE.BLURAY"
    meta.source_size = 45000000000

    candidate = {
        "name": "Renamed.Movie.2024.UHD.COMPLETE.BLURAY",
        "size": 45000000000,
        "files": [],
        "file_count": 120,
        "id": 305,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert len(result) == 1
    assert result[0]["id"] == 305


def test_peergarden_filter_dupes_allows_different_size_disc_release():
    from src.dupe_checking import DupeChecker

    meta = Meta()
    meta.is_disc = "BDMV"
    meta.name = "Movie.2024.UHD.COMPLETE.BLURAY"
    meta.source_size = 45000000000

    candidate = {
        "name": "Movie.2024.1080p.COMPLETE.BLURAY",
        "size": 25000000000,
        "files": [],
        "file_count": 80,
        "id": 304,
    }

    dupe_checker = DupeChecker({"DEFAULT": {}})
    result = asyncio.run(dupe_checker.filter_dupes([candidate], meta, "PEERGARDEN"))

    assert result == []
