# ruff: noqa: S101
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import httpx
import pytest
from torf import Torrent

from data.example_config import config as example_config
from src import screenshot_manifest
from src.args import tracker_cli_aliases
from src.meta import Meta
from src.torrent_manifest import TorrentManifest
from src.trackers.retrotoon import RetroToon
from src.trackersetup import STATIC_AUTH_TYPES, TrackerSetup, tracker_class_map
from src.trackerstatus import TrackerStatusManager

CONFIG = {"DEFAULT": {}, "TRACKERS": {"RETROTOON": {"api_key": "test-upload", "passkey": "test-search", "tv_category": "1"}}}
DETAILS = "https://www.retrotoon.world/details.php?id=35"
DOWNLOAD = "https://www.retrotoon.world/download.php?id=35&passkey=fictional"
ANNOUNCE = "https://www.retrotoon.world/announce/fictional"


def test_registration():
    assert tracker_class_map["RETROTOON"] is RetroToon
    assert STATIC_AUTH_TYPES["RETROTOON"] == RetroToon.auth_type
    assert tracker_cli_aliases(example_config)["RTW"] == "RETROTOON"
    assert {"api_key", "passkey", "tv_category", "anon"} <= example_config["TRACKERS"]["RETROTOON"].keys()


@pytest.mark.parametrize("category", ["MOVIE", "TV", "BOOK", "GAME", "MUSIC", "XXX"])
def test_categories(category):
    meta = Meta(category=category, trackers=["RETROTOON"])
    assert TrackerSetup(CONFIG).trackers_enabled(meta) == (["RETROTOON"] if category in ("MOVIE", "TV") else [])


@pytest.fixture
def release(tmp_path):
    directory = tmp_path / "tmp" / "fixture"
    directory.mkdir(parents=True)
    (directory / "MEDIAINFO_CLEANPATH.txt").write_text("Video info", encoding="utf-8")
    video = tmp_path / "Fictional.mkv"
    video.write_bytes(b"sample" * 4096)
    torrent = Torrent(path=video, trackers=["https://example.invalid/announce"], private=True)
    torrent.generate()
    torrent.write(tmp_path / "base.torrent")
    TorrentManifest(tmp_path, "fixture").register(tmp_path / "base.torrent", "base", "generated", make_default=True)
    return Meta(
        base_dir=str(tmp_path),
        uuid="fixture",
        trackers=["RETROTOON"],
        category="MOVIE",
        title="Fictional Film",
        name="Fictional Film (2024) 1080p WEB-DL",
        year=2024,
        genres=["Animation"],
        overview="Sample synopsis",
        tmdb_id=123,
        imdb_id=456,
        anon=True,
        audio_languages=["French"],
        subtitle_languages=["English"],
    )


@pytest.fixture
def transport(monkeypatch):
    client = httpx.AsyncClient

    def configure(handler):
        requests = []

        def record(request):
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(record), **kwargs))
        return requests

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr("src.trackers.retrotoon.asyncio.sleep", no_delay)
    return configure


def search_result(**extra):
    attrs = {"name": "Fictional Film", "details_link": DETAILS, "download_link": DOWNLOAD, "size": "42000", "num_file": 3, **extra}
    return httpx.Response(200, json={"data": [{"attributes": attrs}]})


@pytest.mark.asyncio
@pytest.mark.parametrize(("category", "anime", "expected"), [("MOVIE", False, "3"), ("TV", False, "1"), ("TV", True, "4")])
async def test_preview_and_animation_checks(transport, release, category, anime, expected):
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    tracker = RetroToon(CONFIG)
    release.category = category
    release.anime = anime
    assert await tracker.get_additional_checks(release)
    preview = await tracker.get_payload_preview(release)
    assert preview.name == release.name
    assert preview.find("type").value == expected
    tmdb_field = preview.find("tmdb_id")
    assert tmdb_field.value == f"{category.lower()}/123" and not tmdb_field.numeric
    assert not requests
    assert "test-upload" not in repr(preview) and "test-search" not in repr(preview)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["live-action", "missing-passkey", "missing-key", "site-check", "empty-category", "no-summary", "website", "invalid-category"])
async def test_invalid_release_never_posts(transport, release, case):
    tracker = RetroToon(CONFIG)
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    if case == "live-action":
        release.genres = ["Drama"]
        assert not await tracker.get_additional_checks(release)
    elif case == "missing-passkey":
        tracker.passkey = ""
        assert not await tracker.get_additional_checks(release)
    elif case == "missing-key":
        tracker.api_key = ""
    elif case == "site-check":
        release.site_check = True
    elif case == "empty-category":
        tracker = RetroToon({"TRACKERS": {"RETROTOON": {"api_key": "a", "passkey": "b"}}})
        release.category, release.unattended = "TV", True
        assert not await tracker.get_additional_checks(release)
    elif case == "no-summary":
        release.overview = ""
    elif case == "website":
        release.description = "https://example.invalid/"
    else:
        release.payload_edits = {"RETROTOON": {"type": "12"}}
    assert not await tracker.upload(release)
    assert not requests


@pytest.mark.asyncio
async def test_season_description_lists_only_episodes_without_local_paths(release):
    release.category, release.tv_pack, release.season_pack_incomplete = "TV", True, True
    release.season_pack_missing_episodes = ["S01E02"]
    release.episode_overview = "One episode only"
    release.filelist = [r"C:\Library\Fictional.S01E01.mkv", "/library/Fictional.S01E03.mp4", "subtitles.srt"]
    text = await RetroToon(CONFIG).edit_desc(release)
    assert "Sample synopsis" in text and "One episode only" not in text
    assert "Fictional.S01E01.mkv\nFictional.S01E03.mp4" in text
    assert "Missing episodes: S01E02" in text
    assert "library" not in text.lower() and "subtitles.srt" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["adult_media", "tmdb_adult_media"])
async def test_flagged_content_cannot_be_uploaded_after_a_prompt_override(transport, release, flag):
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    setattr(release, flag, True)
    tracker = RetroToon(CONFIG)
    assert not await tracker.get_additional_checks(release)
    assert not await tracker.upload(release)
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["bonus.rar", "bonus.ZIP", "part.7z.001", "install.exe", "bonus.bat", "run.scr", "start.lnk", "watch.example.com.mkv"])
async def test_checks_the_selected_torrent_including_unlisted_sidecars(transport, release, tmp_path, filename):
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    folder = tmp_path / "Fictional"
    folder.mkdir()
    video = folder / "Fictional.mkv"
    video.write_bytes(b"video" * 100)
    (folder / filename).write_bytes(b"fixture")
    release.filelist = [str(video)]
    torrent = Torrent(path=folder, private=True)
    torrent.generate()
    torrent.write(tmp_path / "pack.torrent")
    manifest = TorrentManifest(tmp_path, release.uuid)
    entry = manifest.register(tmp_path / "pack.torrent", "base", "generated", make_default=True)
    assert manifest.select("RETROTOON", "base", preferred=[manifest.entry_path(entry)]) == entry
    assert not await RetroToon(CONFIG).upload(release)
    message = release.tracker_status["RETROTOON"]["status_message"]
    assert "torrent paths" in message or "archives" in message
    assert not requests


@pytest.mark.asyncio
async def test_repack_needs_marker_and_correction_note(transport, release):
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    release.repack = "REPACK2"
    tracker = RetroToon(CONFIG)
    assert (await tracker.get_name(release)).startswith("[REPACK] ")
    assert not await tracker.upload(release)
    release.description = "Corrected the audio sync."
    release.payload_edits = {"RETROTOON": {"name": "Fictional Film (2024)"}}
    assert not await tracker.upload(release)
    release.payload_edits = {}
    release.debug = True
    assert await tracker.upload(release)
    assert not requests


@pytest.mark.asyncio
async def test_debug_never_posts(transport, release):
    requests = transport(lambda _: pytest.fail("Unexpected request"))
    release.debug = True
    assert await RetroToon(CONFIG).upload(release)
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize(("category", "pack"), [("MOVIE", False), ("TV", False), ("TV", True)])
async def test_search(transport, release, category, pack):
    requests = transport(lambda _: search_result())
    release.category, release.tv_pack = category, pack
    release.season_int, release.episode_int = 1, 3
    release.title = "Fictional.Film"
    results = await RetroToon(CONFIG).search_existing(release)
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.copy_with(query=None) == "https://www.retrotoon.world/api/torrents/filter.php"
    assert "X-API-Key" not in requests[0].headers
    params = {"name": "Fictional Film", "api_token": "test-search", "perPage": "100"}
    if category == "TV":
        params["seasonNumber"] = "1"
    assert dict(requests[0].url.params) == params
    assert results == [{"name": "Fictional Film", "size": 42000, "files": [], "file_count": 3, "id": "35", "link": DETAILS}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, text="test-search"),
        httpx.Response(200, text="<html>test-search</html>"),
        httpx.Response(200, json={"error": "test-search"}),
        httpx.Response(200, json={"data": [], "meta": {"total": 1}}),
        httpx.Response(200, json={"data": [{}]}),
        httpx.Response(200, json=[]),
    ],
)
async def test_failed_check_is_never_a_clean_result(transport, release, response):
    transport(lambda _: response)
    with pytest.raises(RuntimeError) as error:
        await RetroToon(CONFIG).search_existing(release)
    assert "test-search" not in str(error.value)


@pytest.mark.asyncio
async def test_site_check_integration(transport, release):
    requests = transport(lambda _: httpx.Response(200, json={"data": []}))
    release.site_check = release.unattended = True
    assert await TrackerStatusManager(CONFIG).process_all_trackers(release) == 1
    assert [r.method for r in requests] == ["GET"]


def multipart(request):
    message = BytesParser(policy=default).parsebytes(b"Content-Type: " + request.headers["Content-Type"].encode() + b"\r\n\r\n" + request.content)
    parts = {}
    for part in message.iter_parts():
        parts.setdefault(part.get_param("name", header="content-disposition"), []).append(part.get_payload(decode=True))
    return parts


@pytest.mark.asyncio
async def test_upload_and_verify_published_torrent(transport, release, tmp_path):
    directory = screenshot_manifest.screenshots_dir(tmp_path, release.uuid)
    directory.mkdir(parents=True, exist_ok=True)
    images = [directory / "a.png", directory / "b.png"]
    for image in images:
        image.write_bytes(image.name.encode())
    screenshot_manifest.register(tmp_path, release.uuid, images, "main")
    release.payload_edits = {"RETROTOON": {"name": "Edited title", "type": "6"}}
    published = None

    def handler(request):
        nonlocal published
        if request.method == "POST":
            assert request.url == "https://www.retrotoon.world/api/upload.php"
            assert request.headers["X-API-Key"] == "test-upload"
            assert b"test-search" not in request.content
            parts = multipart(request)
            assert parts["name"] == [b"Edited title"]
            assert parts["type"] == [b"6"]
            assert parts["ano"] == [b"1"]
            assert parts["tmdb_id"] == [b"movie/123"] and parts["imdb_id"] == [b"tt0000456"]
            assert parts["mediainfo"] == [b"Video info"]
            assert parts["screenshots[]"] == [b"a.png", b"b.png"]
            assert b"Sample synopsis" in parts["descr"][0] and b"French" in parts["descr"][0]
            published = Torrent.read_stream(parts["file"][0])
            assert published.private and published.source == "RetroToon World"
            published.trackers = [ANNOUNCE]
            return httpx.Response(200, json={"id": 35, "url": DETAILS})
        assert "X-API-Key" not in request.headers
        if request.url.path == "/api/torrents/filter.php":
            return search_result(info_hash=published.infohash)
        assert request.url == DOWNLOAD
        return httpx.Response(200, content=published.dump())

    requests = transport(handler)
    assert await RetroToon(CONFIG).upload(release)
    assert [req.method for req in requests] == ["POST", "GET", "GET"]
    status = release.tracker_status["RETROTOON"]
    assert status["torrent_id"] == "35" and not status["skip_client_injection"]
    assert "fictional" not in str(status)
    assert Torrent.read(tmp_path / "tmp" / release.uuid / "[RETROTOON].torrent").metainfo["announce"] == ANNOUNCE


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["not-indexed", "foreign-url", "wrong-id", "bad-download", "other-torrent", "placeholder", "server-error"])
async def test_accepted_but_unverified_upload_keeps_receipt_without_seeding(transport, release, case):
    release.image_list = [{"raw_url": "https://images.invalid/1.png"}]

    def handler(request):
        if request.method == "POST":
            assert multipart(request)["screenshots"] == [b"https://images.invalid/1.png"]
            return httpx.Response(200, json={"id": 35})
        if request.url.path == "/api/torrents/filter.php":
            if case == "not-indexed":
                return httpx.Response(200, json={"data": []})
            if case == "foreign-url":
                return search_result(download_link="https://example.invalid/download")
            if case == "wrong-id":
                return search_result(details_link=DETAILS + "4")
            if case == "server-error":
                return httpx.Response(503)
            return search_result()
        if case == "bad-download":
            return httpx.Response(200, content=b"invalid")
        path = Path(release.base_dir) / "tmp" / release.uuid / "[RETROTOON].torrent"
        published = Torrent.read(path)
        if case == "other-torrent":
            published.source = "Other"
            published.trackers = [ANNOUNCE]
        return httpx.Response(200, content=published.dump())

    requests = transport(handler)
    assert await RetroToon(CONFIG).upload(release)
    assert len(requests) == (3 if case in ("bad-download", "other-torrent", "placeholder") else 2)
    status = release.tracker_status["RETROTOON"]
    assert status["torrent_id"] == "35" and status["skip_client_injection"]
    assert "Download" in status["status_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [0, 200, 401, 409, 500])
async def test_upload_needs_confirmation_and_never_retries(transport, release, code):
    def handler(_request):
        if code == 0:
            raise httpx.ReadTimeout("test-upload")
        return httpx.Response(code, json={"error": "test-upload"})

    requests = transport(handler)
    assert not await RetroToon(CONFIG).upload(release)
    assert len(requests) == 1
    status = release.tracker_status["RETROTOON"]
    assert not status.get("torrent_id") and "test-upload" not in str(status)
    assert bool(status.get("dupe")) == (code == 409)
