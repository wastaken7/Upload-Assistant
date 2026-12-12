# ruff: noqa: S101
import asyncio
import runpy
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from src.meta import Meta
from src.trackers import amigosshare as asc_module
from src.trackers.amigosshare import AmigosShare, find_options, format_description, site_language
from src.trackersetup import STATIC_AUTH_TYPES, TrackerSetup, tracker_class_map

CONFIG: dict[str, Any] = {
    "DEFAULT": {},
    "TRACKERS": {"AMIGOSSHARE": {"api_key": "asc_fictional", "announce_url": "https://tracker.example/announce/passkey", "anon": False}},
}


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 36)).save(buffer, format="PNG")
    return buffer.getvalue()


def _movie_meta(tmp_path: Path, **values: Any) -> Meta:
    defaults: dict[str, Any] = {
        "category": "MOVIE",
        "base_dir": str(tmp_path),
        "uuid": "release",
        "name": "Fictional Film 2001 1080p WEB-DL DD+ 5.1 H.265-FAKEGRP",
        "title": "Fictional Film",
        "year": 2001,
        "imdb_id": 1234567,
        "imdb_tt": "tt1234567",
        "type": "WEBDL",
        "audio": "DD+ 5.1",
        "video_codec": "HEVC",
        "genres": ["Drama", "Science Fiction", "Western"],
        "audio_languages": ["English", "Portuguese"],
        "subtitle_languages": ["Portuguese"],
        "original_language": "en",
        "filelist": [str(tmp_path / "Fictional.Film.2001.mkv")],
        "ua_name": "Upload Assistant",
        "current_version": "v1.0",
    }
    defaults.update(values)
    return Meta(**defaults)


def _tracker(handler: Any) -> tuple[AmigosShare, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    tracker = AmigosShare(CONFIG)
    tracker.session = httpx.AsyncClient(transport=httpx.MockTransport(recording))
    return tracker, requests


def _multipart(request: httpx.Request) -> list[tuple[str, str]]:
    """(name, value) of each multipart part; file parts give their filename as the value."""
    parts: list[tuple[str, str]] = []
    for part in request.content.split(b"--" + request.headers["Content-Type"].split("boundary=")[1].encode()):
        head, _, value = part.partition(b"\r\n\r\n")
        if b'name="' not in head:
            continue
        name = head.split(b'name="')[1].split(b'"')[0].decode()
        if b"filename=" in head:
            parts.append((name, "file:" + head.split(b'filename="')[1].split(b'"')[0].decode()))
        else:
            parts.append((name, value.removesuffix(b"\r\n").decode()))
    return parts


def test_registration_and_config() -> None:
    example_config = runpy.run_path(str(Path(__file__).resolve().parents[1] / "data" / "example_config.py"))["config"]
    assert tracker_class_map["AMIGOSSHARE"] is AmigosShare
    assert STATIC_AUTH_TYPES["AMIGOSSHARE"] == "other_api"
    assert example_config["TRACKERS"]["AMIGOSSHARE"]["cli_alias"] == "ASC"
    assert "api_key" in example_config["TRACKERS"]["AMIGOSSHARE"]


@pytest.mark.parametrize(("category", "kept"), [("MOVIE", True), ("TV", True), ("BOOK", True), ("GAME", True), ("XXX", True), ("MUSIC", False)])
def test_supported_categories(category: str, kept: bool) -> None:
    meta = Meta(category=category, trackers=["AMIGOSSHARE"])
    TrackerSetup(CONFIG).filter_unsupported_trackers(meta)
    assert (meta.trackers == ["AMIGOSSHARE"]) is kept


def test_options_match_without_accents_or_case() -> None:
    assert find_options(["Ficção Científica", "Ação"], ["acao", "FICCAO CIENTIFICA", "unknown"]) == ["Ação", "Ficção Científica"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("pt", "Português (Brasil)"), ("pt-BR", "Português (Brasil)"), ("pt-PT", "Português (Portugal)"), ("English", "Inglês"), ("jpn", "Japonês"), ("ka", "Outros"), ("", "")],
)
def test_languages_use_the_site_names(value: str, expected: str) -> None:
    assert site_language(value) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"category": "BOOK", "author": "Jane Writer", "title": "A Fictional Book"}, "Jane Writer - A Fictional Book"),
        ({"category": "GAME", "title": "Fictional Quest", "platform": "PC", "tag": "-FAKEREL"}, "Fictional Quest [FAKEREL]"),
        ({"category": "GAME", "title": "Fictional Quest", "platform": "PS4", "year": 2019}, "Fictional Quest [2019]"),
        ({"category": "XXX", "title": "Fictional Scene", "publisher": "FakeStudio"}, "FakeStudio - Fictional Scene"),
    ],
)
def test_other_names_follow_rule_6_4(values: dict[str, Any], expected: str) -> None:
    assert asyncio.run(AmigosShare(CONFIG).get_name(Meta(**values))) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"audio_languages": ["English", "Portuguese"]}, "Dual-Audio"),
        ({"audio_languages": ["English", "Spanish", "Portuguese"]}, "Multi-Audio"),
        ({"audio_languages": ["Portuguese"]}, "Dublado"),
        ({"audio_languages": ["Portuguese"], "original_language": "pt"}, "Nacional"),
        ({"audio_languages": ["English"], "subtitle_languages": ["Portuguese"]}, "Legendado"),
        ({"audio_languages": ["English"], "subtitle_languages": []}, "Original"),
        ({"audio_languages": ["por", "eng"]}, "Dual-Audio"),
    ],
)
def test_audio_type(tmp_path: Path, values: dict[str, Any], expected: str) -> None:
    assert AmigosShare(CONFIG).get_audio_channels(_movie_meta(tmp_path, **values)) == expected


def test_description_keeps_only_site_images_and_supported_tags() -> None:
    description = (
        "[h1]Title[/h1]\n[align=center]Centered[/align]\n[url=https://img.example][img=350]https://img.example/a.png[/img][/url]\n"
        "[img]https://amigos-share.club/storage/torrent-images/a.webp[/img]\n[font=Courier New]text[/font]\n\n\n\n[pre]code[/pre]"
    )
    assert format_description(description, "https://amigos-share.club") == (
        "[size=22][b]Title[/b][/size]\n[center]Centered[/center]\n\n[img]https://amigos-share.club/storage/torrent-images/a.webp[/img]\ntext\n\n[code]code[/code]"
    )


def test_description_sizes_stay_within_site_limits() -> None:
    description = "[size=2]small[/size] [size=14]body[/size] [SIZE=50]huge[/SIZE]"
    assert format_description(description, "https://amigos-share.club") == "[size=8]small[/size] [size=14]body[/size] [size=36]huge[/SIZE]"


def test_search_uses_the_api_with_the_key_and_reads_the_release_names(tmp_path: Path) -> None:
    items: list[dict[str, Any]] = [
        {"id": 7, "name": "Fictional Film", "title": "Fictional.Film.2001.2160p.WEB-DL.DDP5.1.H.265-FAKEGRP", "type": "filmes", "size": 1000, "num_files": 1},
        {"id": 8, "name": "Fictional Film", "title": "", "type": "filmes", "size": 2000, "num_files": 2, "details_url": "https://amigos-share.club/torrents/8"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/torrents"
        assert request.headers["Authorization"] == "Bearer asc_fictional"
        assert request.url.params["imdb"] == "tt1234567"
        assert request.url.params.get_list("categories[]") == ["4"]
        assert "q" not in request.url.params
        return httpx.Response(200, json={"data": items, "meta": {"has_more": False, "next_cursor": None}})

    tracker, requests = _tracker(handler)
    dupes = asyncio.run(tracker.search_existing(_movie_meta(tmp_path)))
    assert len(requests) == 1
    assert dupes == [
        {"name": "Fictional.Film.2001.2160p.WEB-DL.DDP5.1.H.265-FAKEGRP", "size": 1000, "link": "https://amigos-share.club/torrents/7", "id": 7, "file_count": 1},
        {"name": "Fictional Film", "size": 2000, "link": "https://amigos-share.club/torrents/8", "id": 8, "file_count": 2},
    ]


def test_search_follows_the_cursor_for_a_limited_number_of_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asc_module.asyncio, "sleep", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        item: dict[str, Any] = {"id": len(request.url.params.get("cursor", "")), "name": "Fictional Quest", "type": "jogos", "size": 1}
        return httpx.Response(200, json={"data": [item], "meta": {"next_cursor": "next" + request.url.params.get("cursor", "")}})

    tracker, requests = _tracker(handler)
    dupes = asyncio.run(tracker.search_existing(Meta(category="GAME", title="Fictional Quest")))
    assert len(requests) == tracker.search_pages
    assert requests[0].url.params["q"] == "Fictional Quest"
    assert requests[1].url.params["cursor"] == "next"
    assert [dupe["name"] for dupe in dupes] == ["Fictional Quest"] * tracker.search_pages


@pytest.mark.parametrize("response", [httpx.Response(401, json={"title": "Chave inválida", "status": 401}), httpx.Response(200)])
def test_a_refused_key_or_unknown_search_skips_the_tracker(tmp_path: Path, response: httpx.Response) -> None:
    tracker, _requests = _tracker(lambda _request: response)
    meta = _movie_meta(tmp_path)
    assert asyncio.run(tracker.search_existing(meta)) == []
    assert meta.skipping == "AMIGOSSHARE"


def test_remote_screenshots_use_the_checked_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads: list[str] = []

    async def fake_download(url: str) -> bytes | None:
        downloads.append(url)
        return _png() if url.endswith("good.png") else None

    monkeypatch.setattr(asc_module, "manifest_files", lambda *_args: [])
    monkeypatch.setattr(asc_module, "download_public_image", fake_download)
    meta = Meta(category="GAME", image_list=[{"raw_url": "https://img.example/bad.png"}, {"raw_url": "https://img.example/good.png"}])
    images = asyncio.run(AmigosShare(CONFIG).get_screenshots(meta, 6))
    assert downloads == ["https://img.example/bad.png", "https://img.example/good.png"]
    assert [(name, content_type) for name, _content, content_type in images] == [("screenshot_2.png", "image/png")]


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 5.0), ("12", 12.0), ("600", 60.0), ("-3", 0.0), ("not a date", 5.0), ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0)],
)
def test_retry_after_accepts_seconds_and_http_dates(value: str | None, expected: float) -> None:
    assert asc_module.retry_after_seconds(value) == expected


def _prepare_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tracker: AmigosShare, meta: Meta | None = None) -> Meta:
    meta = meta or _movie_meta(tmp_path)
    release_dir = tmp_path / "tmp" / meta.uuid
    release_dir.mkdir(parents=True, exist_ok=True)
    (release_dir / "MEDIAINFO_CLEANPATH.txt").write_text("General\nComplete name : Fictional.Film.2001.mkv", encoding="utf-8")
    screenshots: list[Path] = []
    for index in range(3):
        screenshot = tmp_path / f"shot{index}.png"
        screenshot.write_bytes(_png())
        screenshots.append(screenshot)
    monkeypatch.setattr(asc_module, "manifest_files", lambda *_args: screenshots)

    async def fake_create(meta: Meta, tracker_name: str, *_args: Any, **_kwargs: Any) -> None:
        (Path(meta.base_dir) / "tmp" / meta.uuid / f"[{tracker_name}].torrent").write_bytes(b"d4:infod4:name4:testee")

    async def fake_download(*_args: Any, **kwargs: Any) -> str:
        # The signed link is used as given, without the API key.
        assert kwargs["downurl"] == "https://amigos-share.club/api/v1/torrents/123/download/9?signature=fake"
        assert "Authorization" not in kwargs["headers"]
        return "downloaded"

    monkeypatch.setattr(tracker.common, "create_torrent_for_upload", fake_create)
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", fake_download)
    return meta


UPLOADED: dict[str, Any] = {
    "id": 123,
    "status": "pending",
    "name": "Fictional Film",
    "url": "https://amigos-share.club/torrents/123",
    "download_url": "https://amigos-share.club/api/v1/torrents/123/download/9?signature=fake",
    "warnings": ["A fictional warning."],
}


def test_movie_upload_sends_the_mediainfo_imdb_and_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker, requests = _tracker(lambda _request: httpx.Response(201, json=UPLOADED))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)

    assert asyncio.run(tracker.upload(meta)) is True
    status = meta.tracker_status["AMIGOSSHARE"]
    assert status["torrent_id"] == "123"
    assert "https://amigos-share.club/torrents/123" in status["status_message"]
    assert "moderation" in status["status_message"]
    assert status["release_pending"] is True

    [form] = requests
    assert (form.method, form.url.path) == ("POST", "/api/v1/torrents")
    assert form.headers["Authorization"] == "Bearer asc_fictional"
    parts = _multipart(form)
    fields = dict(parts)
    assert fields["category_id"] == "4"
    assert fields["imdb_id"] == "tt1234567"
    assert fields["year"] == "2001"
    assert fields["anonymous"] == "0"
    assert fields["mediainfo"] == "General\nComplete name : Fictional.Film.2001.mkv"
    assert "Compartilhado com Upload Assistant v1.0 (fork)" in fields["description"]
    # The site titles movies and series itself.
    assert "name" not in fields
    assert [value for name, value in parts if name == "attributes[genre][]"] == ["Drama", "Ficção Científica", "Faroeste"]
    assert [name for name, _value in parts].count("screenshots[]") == 3
    assert fields["torrent"] == "file:release.torrent"


@pytest.mark.parametrize(("category", "expected"), [("TV", "tv/4242"), ("MOVIE", "movie/4242")])
def test_works_without_imdb_send_the_tmdb_code_of_their_kind(tmp_path: Path, category: str, expected: str) -> None:
    meta = _movie_meta(tmp_path, category=category, imdb_id=0, imdb_tt="", tmdb_id=4242, anime=True, genres=[])
    fields = asyncio.run(AmigosShare(CONFIG).category_fields(meta))
    assert fields == {"tmdb_code": expected, "attributes[genre][]": ["Anime"]}


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (422, {"title": "Inválido", "errors": {"torrent": ["Este torrent já foi enviado."]}}, "data error - torrent: Este torrent já foi enviado."),
        (403, {"title": "Proibido", "detail": "A conta não cumpre os requisitos."}, "data error - A conta não cumpre os requisitos."),
        (200, None, "data error - The API did not recognise one of the fields, so nothing was saved."),
        (401, {"title": "Chave inválida"}, "data error - The API key was refused; generate one in Configurações > Integrações."),
    ],
)
def test_refused_uploads_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, body: Any, expected: str) -> None:
    tracker, _requests = _tracker(lambda _request: httpx.Response(status, json=body) if body is not None else httpx.Response(status))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)

    assert asyncio.run(tracker.upload(meta)) is False
    assert meta.tracker_status["AMIGOSSHARE"]["status_message"] == expected


def test_a_repeated_upload_answer_counts_as_uploaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker, _requests = _tracker(lambda _request: httpx.Response(200, json={**UPLOADED, "status": "published"}))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)
    assert asyncio.run(tracker.upload(meta)) is True
    assert meta.tracker_status["AMIGOSSHARE"]["status_message"] == "AMIGOSSHARE torrent uploaded successfully: https://amigos-share.club/torrents/123"


def test_without_the_site_torrent_or_an_announce_url_nothing_is_seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker, _requests = _tracker(lambda _request: httpx.Response(201, json=UPLOADED))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", AsyncMock(return_value=None))
    tracker.tracker_config = {"api_key": "asc_fictional"}

    assert asyncio.run(tracker.upload(meta)) is True
    status = meta.tracker_status["AMIGOSSHARE"]
    assert status["skip_client_injection"] is True
    assert "download it from that page" in status["status_message"]


SLOT_TAKEN = {"title": "Inválido", "errors": {"slot_reason": ["Diga por que enviar mesmo assim."]}}


@pytest.mark.parametrize(("answers", "reason"), [(["dub"], "dub"), (["other", "Áudio da Globo"], "other")])
def test_a_taken_slot_is_sent_again_with_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: list[str], reason: str) -> None:
    responses = [httpx.Response(422, json=SLOT_TAKEN), httpx.Response(201, json=UPLOADED)]
    tracker, requests = _tracker(lambda _request: responses.pop(0))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)
    monkeypatch.setattr(asc_module, "ask", AsyncMock(side_effect=answers))

    assert asyncio.run(tracker.upload(meta)) is True
    first, second = (dict(_multipart(request)) for request in requests)
    assert "slot_reason" not in first
    assert second["slot_reason"] == reason
    assert ("Áudio da Globo" in second["description"]) is (reason == "other")


def test_a_taken_slot_without_a_reason_is_not_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker, requests = _tracker(lambda _request: httpx.Response(422, json=SLOT_TAKEN))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)
    monkeypatch.setattr(asc_module, "ask", AsyncMock(return_value=None))

    assert asyncio.run(tracker.upload(meta)) is False
    assert len(requests) == 1
    assert "rule 15.3" in meta.tracker_status["AMIGOSSHARE"]["status_message"]


class _FakeMediaInfo:
    report = "General\nComplete name : {path}"

    @classmethod
    def parse(cls, path: str, **_kwargs: Any) -> str:
        return cls.report.format(path=path)


def test_a_season_pack_sends_the_folders_mediainfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asc_module, "MediaInfo", _FakeMediaInfo)
    files = [str(tmp_path / "Show.S01E01.mkv"), str(tmp_path / "Show.S01E02.mkv"), str(tmp_path / "Show.S01E02.srt")]
    meta = _movie_meta(tmp_path, category="TV", filelist=files)
    release_dir = tmp_path / "tmp" / meta.uuid
    release_dir.mkdir(parents=True)
    (release_dir / "MEDIAINFO_CLEANPATH.txt").write_text("General\nComplete name : Show.S01E01.mkv", encoding="utf-8")

    text = asyncio.run(AmigosShare(CONFIG).get_mediainfo_text(meta))
    assert text == "General\nComplete name : Show.S01E01.mkv\n\nGeneral\nComplete name : Show.S01E02.mkv"

    # Past the site's 512 KB the first report goes alone.
    monkeypatch.setattr(_FakeMediaInfo, "report", "x" * (300 * 1024))
    assert asyncio.run(AmigosShare(CONFIG).get_mediainfo_text(meta)) == "General\nComplete name : Show.S01E01.mkv"


def _released(responses: list[httpx.Response], **status: Any) -> tuple[Meta, list[httpx.Request]]:
    tracker, requests = _tracker(lambda _request: responses.pop(0))
    tracker.release_poll = 0.0
    meta = Meta(tracker_status={"AMIGOSSHARE": {"torrent_id": "123", "release_pending": True, "status_message": f"Uploaded.{asc_module.PENDING_NOTE}", **status}})
    asyncio.run(tracker.after_client_add(meta))
    return meta, requests


def test_a_pending_upload_is_released_once_the_site_sees_the_seed() -> None:
    meta, requests = _released([httpx.Response(422, json={"title": "Ninguém semeia"}), httpx.Response(200, json={"id": 123, "status": "published"})])

    assert [(request.method, request.url.path) for request in requests] == [("POST", "/api/v1/torrents/123/release")] * 2
    assert requests[0].headers["Authorization"] == "Bearer asc_fictional"
    assert meta.tracker_status["AMIGOSSHARE"]["status_message"] == "Uploaded. Released once the site saw the seed."


def test_a_role_that_cannot_release_leaves_the_upload_pending() -> None:
    meta, requests = _released([httpx.Response(403, json={"detail": "Seu cargo não libera os próprios torrents."})])

    assert len(requests) == 1
    assert meta.tracker_status["AMIGOSSHARE"]["status_message"] == f"Uploaded.{asc_module.PENDING_NOTE}"


def test_an_upload_that_is_not_pending_is_not_released() -> None:
    _meta, requests = _released([], release_pending=False)
    assert requests == []


def test_a_single_adult_video_sends_its_mediainfo(tmp_path: Path) -> None:
    meta = Meta(
        category="XXX",
        base_dir=str(tmp_path),
        uuid="release",
        resolution="1080p",
        type="WEBDL",
        video_codec="AVC",
        audio="AAC 2.0",
        filelist=[str(tmp_path / "Fictional.Scene.mp4")],
        manual_answers={"amigosshare.orientation": "Hétero"},
    )
    release_dir = tmp_path / "tmp" / "release"
    release_dir.mkdir(parents=True)
    (release_dir / "MEDIAINFO_CLEANPATH.txt").write_text("General\nComplete name : Fictional.Scene.mp4", encoding="utf-8")

    data = asyncio.run(AmigosShare(CONFIG).get_data(meta))
    assert data is not None
    assert data["mediainfo"] == "General\nComplete name : Fictional.Scene.mp4"
    # A pack takes the folder's MediaInfo export instead, which is not sent.
    assert not AmigosShare(CONFIG).is_single_adult_video(Meta(category="XXX", filelist=["a.mp4", "b.mp4"]))


def test_debug_mode_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker, requests = _tracker(lambda _request: httpx.Response(500))
    meta = _prepare_upload(tmp_path, monkeypatch, tracker)
    meta.debug = True

    assert asyncio.run(tracker.upload(meta)) is True
    assert requests == []


def test_upload_without_api_key_stops_before_any_request(tmp_path: Path) -> None:
    tracker = AmigosShare({"DEFAULT": {}, "TRACKERS": {"AMIGOSSHARE": {"announce_url": "x"}}})
    meta = _movie_meta(tmp_path)
    assert asyncio.run(tracker.upload(meta)) is False
    assert "API key" in meta.tracker_status["AMIGOSSHARE"]["status_message"]


def test_book_fields(tmp_path: Path) -> None:
    meta = Meta(category="BOOK", book_language_iso="por", filelist=[str(tmp_path / "A.Fictional.Book.epub")], google_books_id="fakeVolume1")
    fields = asyncio.run(AmigosShare(CONFIG).category_fields(meta))
    assert fields == {"book_id": "fakeVolume1", "attributes[container][]": ["EPUB"], "attributes[language][]": ["Português (Brasil)"]}
    assert asyncio.run(AmigosShare(CONFIG).get_category_id(Meta(category="BOOK", audiobook=True))) == 56


def test_game_fields(tmp_path: Path) -> None:
    meta = Meta(
        category="GAME", platform="SWITCH", igdb_id=99, genres=["Role-playing (RPG)", "Adventure"], game_subcategory="dlc", filelist=[str(tmp_path / "Fictional.Quest.nsp")]
    )
    tracker = AmigosShare(CONFIG)
    assert asyncio.run(tracker.get_category_id(meta)) == 32
    fields = asyncio.run(tracker.category_fields(meta))
    assert fields == {
        "igdb_id": "99",
        "attributes[container][]": ["NSP"],
        "attributes[game_type][]": ["DLC"],
        "attributes[genre][]": ["RPG", "Aventura"],
    }


def test_adult_fields_use_the_porndb_scene(tmp_path: Path) -> None:
    meta = Meta(
        category="XXX",
        tpdb_id="fake-scene",
        xxx_match={"kind": "scenes"},
        publisher="FakeStudio",
        resolution="1080p",
        type="WEBDL",
        video_codec="AVC",
        audio="AAC 2.0",
        filelist=[str(tmp_path / "Fictional.Scene.mp4")],
        manual_answers={"amigosshare.orientation": "Hétero"},
    )
    fields = asyncio.run(AmigosShare(CONFIG).category_fields(meta))
    assert fields == {
        "scene_source": "tpdb",
        "scene_id": "fake-scene",
        "video_resolution": "1080p",
        "attributes[orientation][]": ["Hétero"],
        "attributes[container][]": ["MP4"],
        "attributes[resolution][]": ["WEB-DL"],
        "attributes[video_codec][]": ["H264"],
        "attributes[audio_codec][]": ["AAC"],
        "attributes[adult_studio][]": ["FakeStudio"],
    }


def test_unattended_missing_required_field_skips_the_tracker(tmp_path: Path) -> None:
    meta = Meta(category="XXX", unattended=True, resolution="1080p", filelist=[str(tmp_path / "Fictional.Scene.mp4")])
    assert asyncio.run(AmigosShare(CONFIG).category_fields(meta)) is None
    assert meta.skipping == "AMIGOSSHARE"


def test_rules_flag_extra_files_and_undubbed_remux(tmp_path: Path) -> None:
    meta = _movie_meta(
        tmp_path,
        type="REMUX",
        audio_languages=["English"],
        filelist=[str(tmp_path / "Fictional.Film.2001.mkv"), str(tmp_path / "Fictional.Film.2001.nfo")],
        source_size=30 * 1024 * 1024,
    )
    warnings = AmigosShare(CONFIG).rules(meta)
    assert any("15.2.16" in warning and ".nfo" in warning for warning in warnings)
    assert any("15.2.6" in warning for warning in warnings)


def test_payload_preview_lists_the_api_fields(tmp_path: Path) -> None:
    video = str(asyncio.run(AmigosShare(CONFIG).get_payload_preview(_movie_meta(tmp_path))))
    book = str(asyncio.run(AmigosShare(CONFIG).get_payload_preview(Meta(category="BOOK", author="Jane Writer", title="A Fictional Book"))))
    assert "imdb_id" in video and "mediainfo" in video
    assert "Jane Writer - A Fictional Book" in book and "mediainfo" not in book


def test_a_given_answer_wins_over_the_derived_option(tmp_path: Path) -> None:
    meta = Meta(
        category="GAME", platform="PC", game_subcategory="full_game", answers={"amigosshare.game_type": "Mod ou Port"}, genres=["Indie"], filelist=[str(tmp_path / "setup.exe")]
    )
    fields = asyncio.run(AmigosShare(CONFIG).category_fields(meta))
    assert fields is not None
    assert fields["attributes[game_type][]"] == ["Mod ou Port"]


def test_an_unsupported_platform_is_refused_not_filed_as_pc(tmp_path: Path) -> None:
    tracker = AmigosShare(CONFIG)
    meta = Meta(category="GAME", unattended=True, platform="XONE", title="Fictional Quest", year=2020, tag="-FAKEREL", source_size=10**9, filelist=[str(tmp_path / "game.iso")])
    assert asyncio.run(tracker.get_additional_checks(meta)) is False
    # Until the platform is chosen, the title (release group or year) is left for upload time.
    assert isinstance(asyncio.run(tracker.preview_name(meta)), asc_module.payload_preview.Later)


@pytest.mark.parametrize(("suffix", "language", "book_id"), [("m4b", "por", "volume1"), ("mp3", "", "")])
def test_audiobook_omits_unsupported_language(tmp_path: Path, suffix: str, language: str, book_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = AmigosShare(CONFIG)
    meta = Meta(category="BOOK", audiobook=True, title="Fictional Book", book_language_iso=language, google_books_id=book_id, filelist=[str(tmp_path / f"Book.{suffix}")])
    monkeypatch.setattr(tracker, "build_description", AsyncMock(return_value="Fictional description"))
    monkeypatch.setattr(tracker, "content_languages", lambda _: pytest.fail("Audiobooks must not request a language"))

    data = asyncio.run(tracker.get_data(meta))

    assert data is not None
    assert data["category_id"] == "56"
    assert data["attributes[container][]"] == [suffix.upper()]
    assert "attributes[language][]" not in data
    if book_id:
        assert data["book_id"] == book_id
    else:
        assert data["no_source"] == "1"
