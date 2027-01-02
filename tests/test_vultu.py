# ruff: noqa: S101
import ast
import asyncio
import copy
import re
import runpy
import struct
from pathlib import Path
from typing import Any, cast

import httpx
import mutagen.flac
import mutagen.id3
import pytest
from rich.text import Text

from src import screenshot_manifest
from src.description_review import discard_review, load_review, save_review, seed_review
from src.description_review import draft as description_draft
from src.dupe_checking import DupeChecker, filter_dupes
from src.get_desc import DescriptionBuilder, gen_desc
from src.get_name import NameManager
from src.get_tracker_data import TrackerDataManager
from src.languages import languages_manager
from src.meta import Meta
from src.music.analyzer import MusicReleaseAnalyzer
from src.music.sources import MusicBrainzEnricher
from src.rehostimages import RehostImagesManager, _image_host, check_tracker_image_hosts, has_restricted_image_hosts
from src.slot_rules.models import Verdict
from src.slot_rules.registry import evaluate_slots
from src.tags import get_tag
from src.temp_paths import screenshots_dir
from src.trackers import vultu as vultu_module
from src.trackers.vultu import Vultu
from src.trackersetup import STATIC_AUTH_TYPES, TrackerSetup, tracker_class_map
from src.uphelper import UploadHelper
from upload import _music_cover_allowed_hosts

CONFIG = {"DEFAULT": {}, "TRACKERS": {"VULTU": {"api_key": "test-token", "anon": False}}}


def _mock_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    """Route every client the tracker creates through a mock transport."""
    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def recording_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(recording_handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(vultu_module.httpx, "AsyncClient", factory)
    return requests


def _record_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the waits between attempts, keeping what was asked for."""
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(vultu_module.asyncio, "sleep", fake_sleep)
    return delays


def _upload_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: Any, meta: Meta | None = None) -> tuple[Vultu, Meta, list[httpx.Request]]:
    """An upload with the torrent creation and the download out of the way; a game unless another meta is given."""
    (tmp_path / "tmp" / "abc").mkdir(parents=True, exist_ok=True)
    meta = meta or Meta(category="GAME", base_dir=str(tmp_path), uuid="abc", name="Fictional Game", igdb_id=3)

    async def fake_create(*_args: Any, **_kwargs: Any) -> None:
        (tmp_path / "tmp" / "abc" / "[VULTU].torrent").write_bytes(b"de")

    async def fake_download(*_args: Any, **_kwargs: Any) -> str:
        return "downloaded"

    requests = _mock_client(monkeypatch, handler)
    tracker = Vultu(CONFIG)
    monkeypatch.setattr(tracker.common, "create_torrent_for_upload", fake_create)
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", fake_download)
    return tracker, meta, requests


def _rate_limited(retry_after: str | None) -> httpx.Response:
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return httpx.Response(429, headers=headers, json={"status": 429, "detail": "Muitos pedidos em pouco tempo.", "code": "api.rate_limited"})


def _uploaded() -> httpx.Response:
    return httpx.Response(200, json={"id": 412, "url": "https://vultu.org/torrents/412", "downloadUrl": "https://vultu.org/api/v1/torrents/412/download", "pending": False})


def _form_field(request: httpx.Request, name: str) -> str | None:
    """A text field of the multipart POST, decoded as the site decodes it."""
    match = re.search(rb'name="' + name.encode() + rb'"\r\n\r\n(.*?)\r\n--', request.content, re.DOTALL)
    return match[1].decode("utf-8") if match else None


def _preview_fields(meta: Meta) -> dict[str, Any]:
    return {field.key: field for field in asyncio.run(Vultu(CONFIG).get_payload_preview(meta)).fields}


def test_registration_and_config() -> None:
    example_config = runpy.run_path(str(Path(__file__).resolve().parents[1] / "data" / "example_config.py"))["config"]
    assert tracker_class_map["VULTU"] is Vultu
    assert STATIC_AUTH_TYPES["VULTU"] == "other_api"
    assert example_config["TRACKERS"]["VULTU"]["cli_alias"] == "VLT"
    assert "announce_url" not in example_config["TRACKERS"]["VULTU"]


@pytest.mark.parametrize(("category", "kept"), [("MOVIE", True), ("TV", True), ("GAME", True), ("MUSIC", True), ("BOOK", False)])
def test_supported_categories(category: str, kept: bool) -> None:
    meta = Meta(category=category, trackers=["VULTU"])
    TrackerSetup(CONFIG).filter_unsupported_trackers(meta)
    assert (meta.trackers == ["VULTU"]) is kept


@pytest.mark.parametrize(("tag", "banned"), [("-fakegroup", True), ("-OtHeR", False)])
def test_the_core_checks_the_group_against_the_site_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tag: str, banned: bool) -> None:
    listed = {"groups": [{"name": "FaKeGrOuP", "reason": "Motivo de exemplo."}]}
    requests = _mock_client(monkeypatch, lambda _request: httpx.Response(200, json=listed))
    meta = Meta(base_dir=str(tmp_path), tag=tag, unattended=True)

    assert asyncio.run(TrackerSetup(CONFIG).check_banned_group("VULTU", [], meta)) is banned
    assert requests[0].url.path == "/api/v1/banned-groups"
    assert requests[0].headers["Authorization"] == "Bearer test-token"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"category": "MOVIE", "tmdb": 101}, "tmdb:movie:101"),
        ({"category": "TV", "tmdb_id": 202}, "tmdb:tv:202"),
        ({"category": "GAME", "igdb_id": 303}, "igdb:303"),
        ({"category": "GAME"}, ""),
        ({"category": "MOVIE"}, ""),
    ],
)
def test_work_from_ids(values: dict[str, Any], expected: str) -> None:
    assert asyncio.run(Vultu(CONFIG).get_work(Meta(**values))) == expected


def test_work_translates_imdb_through_works_search(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/works"
        assert request.url.params["imdb"] == "tt0000001"
        assert request.url.params["kind"] == "tv"
        assert request.headers["Authorization"] == "Bearer test-token"
        return httpx.Response(200, json={"results": [{"work": "tmdb:movie:9", "kind": "movie"}, {"work": "tmdb:tv:42", "kind": "tv"}]})

    _mock_client(monkeypatch, handler)
    assert asyncio.run(Vultu(CONFIG).get_work(Meta(category="TV", imdb_tt="tt0000001"))) == "tmdb:tv:42"


def test_search_existing_paginates_and_maps_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = {
        "id": None,
        "name": "Fictional.Show.S02.1080p.WEB-DL.DDP5.1.H.264-NOGRP",
        "size": 1000,
        "files": [{"path": "Fictional.Show.S02E01.mkv", "size": 500}, {"path": "Fictional.Show.S02E02.mkv", "size": 500}],
        "url": None,
        "pending": True,
    }
    published = {"id": 5, "name": "Fictional.Show.S02.2160p.BluRay.x265-OTHER", "size": 2000, "files": [], "url": "https://vultu.org/torrents/5", "source": "BluRay"}
    pages = {None: {"releases": [pending], "next": 77}, "77": {"releases": [published], "next": None}}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/duplicates"
        assert request.url.params["work"] == "tmdb:tv:12"
        assert request.url.params["season"] == "2"
        return httpx.Response(200, json=pages[request.url.params.get("before")])

    requests = _mock_client(monkeypatch, handler)
    dupes = asyncio.run(Vultu(CONFIG).search_existing(Meta(category="TV", tmdb=12, season="S02")))

    assert len(requests) == 2
    assert dupes[0]["files"] == ["Fictional.Show.S02E01.mkv", "Fictional.Show.S02E02.mkv"]
    assert dupes[0]["link"] is None
    assert dupes[1] == {"name": published["name"], "size": 2000, "files": [], "file_count": 0, "link": "https://vultu.org/torrents/5", "id": 5, "type": "Encode"}


def test_search_existing_omits_season_for_multi_season_packs(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"releases": [], "next": None}))

    assert asyncio.run(Vultu(CONFIG).search_existing(Meta(category="TV", tmdb=12, season="S01-S03"))) == []
    assert "season" not in requests[0].url.params


EXACT_NAME = "Fictional Show S01 1080p WEB-DL H.264-NOGRP"
EXACT_LINK = "https://vultu.org/torrents/9"


@pytest.mark.parametrize(
    ("local", "published", "name", "matched", "count"),
    [
        # A pack inside its folder, with or without extras, has the files of the local one.
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 5}, EXACT_NAME, True, 2),
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/Pack/E01.mkv": 5, "Pack/Pack/E02.mkv": 5}, EXACT_NAME, True, 2),
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 5, "Pack/Fictional.nfo": 5}, EXACT_NAME, True, 2),
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 5, "Pack/Sample/sample.mkv": 1}, EXACT_NAME, True, 2),
        # The core lists only the main folder, so what sits below it changes nothing.
        ({"E01.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/Extras/making.mkv": 9, "Pack/Sample/grp-s.mkv": 1}, EXACT_NAME, True, 1),
        # One more episode, or one of another size, is a dupe to look at and no exact match.
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 5, "Pack/E03.mkv": 5}, EXACT_NAME, True, None),
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 700}, EXACT_NAME, True, None),
        ({"E01.mkv": 5}, {"E01.mkv": 5}, EXACT_NAME, True, 1),
        ({"E01.mkv": 5}, {"Pack/e01.MKV": 5}, EXACT_NAME, True, 1),
        # Files of the same name in two folders are told apart by their sizes.
        ({"CD1/01.flac": 5, "CD2/01.flac": 13}, {"Album/CD1/01.flac": 5, "Album/CD2/01.flac": 13}, EXACT_NAME, True, 2),
        ({"E01.mkv": 5, "E02.mkv": 5}, {"Pack/Other.E01.mkv": 5, "Pack/Other.E02.mkv": 5}, EXACT_NAME, False, None),
        ({"E01.mkv": 5, "Other.mkv": 5}, {"Pack/E01.mkv": 5, "Pack/E02.mkv": 5}, EXACT_NAME, True, None),
        # Another encode with the same names is not even a dupe: the core does not look at sizes.
        ({"01.mkv": 5, "02.mkv": 5}, {"Pack/01.mkv": 700, "Pack/02.mkv": 700}, EXACT_NAME.replace("NOGRP", "OTHER"), False, None),
    ],
)
def test_exact_match_compares_file_names_and_sizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local: dict[str, int], published: dict[str, int], name: str, matched: bool, count: int | None
) -> None:
    for path, size in local.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"x" * size)
    meta = Meta(
        category="TV", tmdb=12, season="S01", tv_pack=1, name=EXACT_NAME, uuid=EXACT_NAME, tag="-NOGRP", resolution="1080p", filelist=[str(tmp_path / path) for path in local]
    )
    release = {"id": 9, "name": name, "size": 1000, "files": [{"path": path, "size": size} for path, size in published.items()], "url": EXACT_LINK}
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"releases": [release], "next": None}))

    dupes = asyncio.run(filter_dupes(asyncio.run(Vultu(CONFIG).search_existing(meta)), meta, "VULTU", CONFIG))

    assert (meta.filename_match == f"{EXACT_NAME} = {EXACT_LINK}") is matched
    assert (meta.file_count_match or None) == count
    if name != EXACT_NAME:
        assert dupes == []


@pytest.mark.parametrize(("video", "count"), [(True, 1), (False, 0)])
def test_another_folder_only_counts_outside_video(video: bool, count: int) -> None:
    """An album lists the tracks of every disc, so one more CD is another release."""
    release = {"files": [{"path": "Album/CD1/01.flac", "size": 5}, {"path": "Album/CD2/01.flac", "size": 13}]}

    assert Vultu._comparable_files(release, {"01.flac": {5}}, video=video) == (["01.flac"], count)


def test_disc_keeps_every_file_of_the_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disc has no local list, and the core uses the count to set single files apart."""
    files = [{"path": "Disc/BDMV/index.bdmv", "size": 1}, {"path": "Disc/BDMV/STREAM/00000.m2ts", "size": 2}]
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"releases": [{"id": 9, "name": "Disc", "size": 3, "files": files, "url": EXACT_LINK}], "next": None}))

    dupes = asyncio.run(Vultu(CONFIG).search_existing(Meta(category="MOVIE", tmdb=1, is_disc="BDMV")))

    assert (dupes[0]["files"], dupes[0]["file_count"]) == (["index.bdmv", "00000.m2ts"], 2)


def _search() -> Any:
    return Vultu(CONFIG).search_existing(Meta(category="MOVIE", tmdb=1))


def _work_lookup() -> Any:
    return Vultu(CONFIG).get_work(Meta(category="MOVIE", imdb_tt="tt0000001"))


@pytest.mark.parametrize(
    ("call", "status", "body", "match"),
    [
        (_search, 401, b'{"status": 401, "detail": "Token inv\\u00e1lido.", "code": "api.invalid_token"}', r"api\.invalid_token"),
        # A 200 that is not an object may be a challenge page in front of the site.
        (_search, 200, b'["unexpected"]', r"duplicate search failed: HTTP 200: .+"),
        (_search, 200, b"<html>Challenge</html>", r"duplicate search failed: HTTP 200: .+"),
        (_work_lookup, 200, b'["unexpected"]', r"work lookup failed: HTTP 200: .+"),
        (_search, 502, b"<html>Bad Gateway</html>", r"HTTP 502: <html>Bad Gateway</html>"),
        (_search, 502, b'["refused"]', r"HTTP 502: .+"),
        (_search, 502, b"null", r"HTTP 502: .+"),
    ],
)
def test_a_search_reports_what_the_site_answered(monkeypatch: pytest.MonkeyPatch, call: Any, status: int, body: bytes, match: str) -> None:
    _mock_client(monkeypatch, lambda _request: httpx.Response(status, content=body))

    with pytest.raises(RuntimeError, match=match):
        asyncio.run(call())


@pytest.mark.parametrize(
    ("call", "answer", "expected"),
    [
        (_search, {"releases": [], "next": None}, []),
        (_work_lookup, {"results": [{"work": "tmdb:movie:9", "kind": "movie"}]}, "tmdb:movie:9"),
    ],
)
def test_a_search_waits_for_retry_after(monkeypatch: pytest.MonkeyPatch, call: Any, answer: dict[str, Any], expected: Any) -> None:
    requests = _mock_client(monkeypatch, lambda _request: _rate_limited("5") if len(requests) == 1 else httpx.Response(200, json=answer))
    delays = _record_sleeps(monkeypatch)

    assert asyncio.run(call()) == expected
    assert delays == [6]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"category": "MOVIE", "tmdb": 1, "screens": 3}, True),
        ({"category": "MOVIE", "tmdb": 1, "screens": 2}, False),
        ({"category": "TV", "screens": 4}, False),
        ({"category": "GAME", "screens": 0}, False),
        ({"category": "GAME", "igdb_id": 7, "screens": 0}, True),
    ],
)
def test_additional_checks(values: dict[str, Any], expected: bool) -> None:
    fields = {"name": "Fictional Film 2001 1080p WEB-DL-NOGRP", "language_checked": True, "audio_languages": ["Portuguese"]}
    assert asyncio.run(Vultu(CONFIG).get_additional_checks(Meta(**{**fields, **values}))) is expected


def _portuguese_tracks(*tracks: tuple[str, str, str]) -> dict[str, Any]:
    listed = [{"@type": kind, "Language": language, "Title": title} for kind, language, title in tracks]
    return {"audio_languages": ["Portuguese"], "mediainfo": {"media": {"track": listed}}}


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"audio_languages": ["English", "Portuguese"]}, True),
        ({"subtitle_languages": ["English", "Portuguese"]}, True),
        ({"subtitle_languages": ["English", "Spanish"]}, False),
        # Portuguese from Portugal does not count, and one without a region is Brazilian.
        (_portuguese_tracks(("Audio", "pt-PT", "")), False),
        (_portuguese_tracks(("Text", "pt", "Portuguese (Portugal)")), False),
        (_portuguese_tracks(("Text", "pt", "")), True),
        (_portuguese_tracks(("Audio", "pt-PT", ""), ("Text", "pt-BR", "")), True),
        # A track without a language says it in the title.
        (_portuguese_tracks(("Audio", "pt-PT", ""), ("Audio", "", "Portuguese (Brazil)")), True),
        (_portuguese_tracks(("Audio", "", "Portuguese (Portugal)")), False),
    ],
)
def test_a_video_needs_portuguese_audio_or_subtitles(values: dict[str, Any], expected: bool) -> None:
    assert _portuguese_check(CONFIG, **values) is expected


def _portuguese_check(config: dict[str, Any], **values: Any) -> bool:
    fields = {"category": "MOVIE", "tmdb": 1, "screens": 3, "name": "Fictional Film 2001 1080p WEB-DL-NOGRP", "language_checked": True, "audio_languages": ["English"]}
    return asyncio.run(Vultu(config).get_additional_checks(Meta(**{**fields, **values})))


@pytest.mark.parametrize(
    ("file", "allowed", "expected"),
    [
        ("Fictional.Film.pt-BR.srt", True, True),
        # Without the option the torrent goes without the subtitle, and the site reads only .srt.
        ("Fictional.Film.pt-BR.srt", False, False),
        ("Fictional.Film.pt-BR.ass", True, False),
        ("Fictional.Film.pt-PT.srt", True, False),
    ],
)
def test_a_loose_subtitle_counts_when_it_goes_in_the_torrent(file: str, allowed: bool, expected: bool) -> None:
    config = {"DEFAULT": {}, "TRACKERS": {"VULTU": {**CONFIG["TRACKERS"]["VULTU"], "allow_ext_subtitles": allowed}}}
    assert _portuguese_check(config, subtitle_files=[f"/data/{file}"]) is expected


@pytest.mark.parametrize(
    ("name", "path", "expected"),
    [
        ("Fictional Show S01 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show.S01.1080p.WEB-DL.H.264-NOGRP", True),
        ("Fictional Show S01E05 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show.S01E05.mkv", True),
        ("Fictional Show S01-S05 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show.S01.1080p.WEB-DL.H.264-NOGRP", False),
        ("Fictional Show S01~03 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show", False),
        ("Fictional Show Complete Series 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show", False),
        ("Fictional Show Temporada 1 a 3 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show", False),
        # The .torrent's name counts too: the site reads both.
        ("Fictional Show S01 1080p WEB-DL H.264-NOGRP", "/media/Fictional.Show.S01-S03.1080p.WEB-DL.H.264-NOGRP", False),
    ],
)
def test_a_pack_of_several_seasons_is_refused(name: str, path: str, expected: bool) -> None:
    meta = Meta(category="TV", tmdb=1, screens=3, name=name, manual_name=name, path=path, language_checked=True, audio_languages=["Portuguese"])
    assert asyncio.run(Vultu(CONFIG).get_additional_checks(meta)) is expected


def _generic_meta(**values: Any) -> Meta:
    """A release with the name the core generates for it, which is what the policy starts from."""
    fields = {
        "category": "MOVIE",
        "type": "WEBDL",
        "title": "Fictional Film",
        "year": 2020,
        "original_language": "en",
        "resolution": "1080p",
        "source": "Web",
        "audio": "AAC 2.0",
        "video_encode": "H.264",
        "video_codec": "AVC",
        "tag": "-GRP",
    }
    meta = Meta(**{**fields, **values})
    meta.name_notag, meta.name, meta.clean_name, meta.potential_missing = asyncio.run(NameManager(CONFIG).get_name(meta))
    return meta


def _vultu_name(**values: Any) -> str:
    return asyncio.run(Vultu(CONFIG).get_name(_generic_meta(**values)))


WEB_TAIL = "1080p WEB-DL AAC2.0 H.264"
TWO_LANGUAGES = ["Portuguese", "English"]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # Words inside a title are not audio markers, and the title loses its punctuation and accents as on the site; & reads and.
        ({"title": "MULTIVERSE"}, f"MULTIVERSE 2020 {WEB_TAIL}-GRP"),
        ({"title": "Fiction-Man: Far Story"}, f"Fiction-Man Far Story 2020 {WEB_TAIL}-GRP"),
        ({"title": "Cause & Effect: Fictional Unit"}, f"Cause and Effect Fictional Unit 2020 {WEB_TAIL}-GRP"),
        ({"title": "Mr. Fiction's S.W.A.T. (Return)!?"}, f"Mr Fictions SWAT Return 2020 {WEB_TAIL}-GRP"),
        ({"title": "Amélie's Café - Part 2"}, f"Amelies Cafe Part 2 2020 {WEB_TAIL}-GRP"),
        ({"title": "Invented Tsu\u0304ki: Straße Ægir Łódź"}, f"Invented Tsuki Strasse AEgir Lodz 2020 {WEB_TAIL}-GRP"),
        # The dot of a number is not punctuation, and an exponent is the number of a sequel.
        ({"title": "Fictional 3.5"}, f"Fictional 3.5 2020 {WEB_TAIL}-GRP"),
        ({"title": "Fictional³"}, f"Fictional 3 2020 {WEB_TAIL}-GRP"),
        # Another script stays as it came, marks included.
        ({"title": "がんばれ!"}, f"がんばれ! 2020 {WEB_TAIL}-GRP"),
        # Only the year slot goes, never the same digits in the title.
        ({"category": "TV", "title": "The 2012 Show", "year": 2012, "search_year": "2012", "season": "S01"}, f"The 2012 Show S01 {WEB_TAIL}-GRP"),
        (
            {"category": "TV", "title": "Fictional Show", "year": 2025, "search_year": "2025", "season": "S02", "service": "NF"},
            "Fictional Show S02 1080p NF WEB-DL AAC2.0 H.264-GRP",
        ),
        # Without a group the name ends in -NoGroup, which autobrr and cross-seed read as the group.
        ({"tag": ""}, f"Fictional Film 2020 {WEB_TAIL}-NoGroup"),
        ({"tag": "", "no_tag": True}, f"Fictional Film 2020 {WEB_TAIL}-NoGroup"),
        # A Brazilian work goes by its own title, as the site names it, and never by the AKA.
        (
            {"title": "City of God", "original_title": "Cidade de Deus", "aka": "AKA Cidade de Deus", "original_language": "pt", "origin_country": ["BR"], "year": 2002},
            f"Cidade de Deus 2002 {WEB_TAIL}-GRP",
        ),
        ({"title": "City of God", "original_title": "Cidade de Deus", "original_language": "pt-BR", "year": 2002}, f"Cidade de Deus 2002 {WEB_TAIL}-GRP"),
        ({"original_title": "Filme: Fictício!", "original_language": "pt", "origin_country": ["BR"]}, f"Filme Ficticio 2020 {WEB_TAIL}-GRP"),
        # Not a work from Portugal, nor one Brazil made with other countries, nor a Brazilian one in another language.
        ({"original_title": "Filme Fictício", "original_language": "pt", "origin_country": ["PT"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"original_title": "Filme Fictício", "original_language": "pt", "origin_country": ["BR", "CA"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"original_title": "Película Ficticia", "original_language": "es", "origin_country": ["BR"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        # DUAL is the original language with Brazilian Portuguese, and no other pair.
        ({"audio": "DD+ 5.1 Atmos", "audio_languages": ["Portuguese", "English"]}, "Fictional Film 2020 1080p WEB-DL DDP5.1 Atmos H.264 DUAL-GRP"),
        ({"audio": "Dual-Audio DD+ 5.1", "audio_languages": ["Japanese", "Portuguese"], "original_language": "ja"}, "Fictional Film 2020 1080p WEB-DL DDP5.1 H.264 DUAL-GRP"),
        ({"audio_languages": ["por", "eng"]}, f"Fictional Film 2020 {WEB_TAIL} DUAL-GRP"),
        # An anime with English and Brazilian Portuguese, without the Japanese, is no DUAL; the upload goes on.
        (
            {"audio": "Dual-Audio DD+ 5.1", "audio_languages": ["English", "Portuguese"], "original_language": "ja", "anime": True},
            "Fictional Film 2020 1080p WEB-DL DDP5.1 H.264-GRP",
        ),
        ({"audio": "Dual-Audio DD+ 5.1", "audio_languages": ["English", "Japanese"], "original_language": "ja"}, "Fictional Film 2020 1080p WEB-DL DDP5.1 H.264-GRP"),
        # A Brazilian work has no other original language for its Portuguese to join.
        ({"audio_languages": ["Portuguese", "English"], "original_language": "pt", "origin_country": ["BR"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        # A language family counts as one language: TMDB's cn is Chinese, and Norwegian has two codes.
        ({"audio_languages": ["Chinese", "Portuguese"], "original_language": "cn"}, f"Fictional Film 2020 {WEB_TAIL} DUAL-GRP"),
        ({"audio_languages": ["Norwegian", "Portuguese"], "original_language": "nb"}, f"Fictional Film 2020 {WEB_TAIL} DUAL-GRP"),
        # Without the original language there is no telling, and the name goes without DUAL; -ol fills it in.
        ({"audio_languages": ["Portuguese", "English"], "original_language": None}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"audio_languages": ["Portuguese", "English"], "original_language": "xx"}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        # MULTI is three languages or more, Portuguese or not, and needs no original language.
        ({"audio": "MULTI DD 5.1", "audio_languages": ["Portuguese", "English", "Japanese"]}, "Fictional Film 2020 1080p WEB-DL DD5.1 H.264 MULTI-GRP"),
        ({"audio": "MULTI DD 5.1", "audio_languages": ["English", "Japanese", "French"], "original_language": None}, "Fictional Film 2020 1080p WEB-DL DD5.1 H.264 MULTI-GRP"),
        # What only looks like another language is not one.
        ({"audio_languages": ["Portuguese", "portuguese", " Portuguese "]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"audio_languages": ["Portuguese", "und", "Undetermined", "Unknown", "ZXX", "Multiple Languages"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"audio_languages": ["Portuguese", "No", "Multiple", "No Linguistic Content"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        # The list decides. Without it only MULTI stands in: a Dual-Audio does not say which two languages it holds.
        ({"audio": "Dual-Audio AAC 2.0", "audio_languages": ["English"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        ({"audio": "MULTI AAC 2.0", "audio_languages": None}, f"Fictional Film 2020 {WEB_TAIL} MULTI-GRP"),
        ({"no_dual": True, "audio_languages": ["Portuguese", "English"]}, f"Fictional Film 2020 {WEB_TAIL}-GRP"),
        # Codec glued only to a numeric layout; the site has no Dubbed.
        ({"audio": "DD EX 5.1"}, "Fictional Film 2020 1080p WEB-DL DD EX 5.1 H.264-GRP"),
        ({"audio": "TrueHD 7.1 Atmos"}, "Fictional Film 2020 1080p WEB-DL TrueHD 7.1 Atmos H.264-GRP"),
        ({"audio": "Opus 2.0"}, "Fictional Film 2020 1080p WEB-DL Opus2.0 H.264-GRP"),
        ({"audio": "Dubbed DD+ 5.1", "audio_languages": ["English"], "original_language": "ja"}, "Fictional Film 2020 1080p WEB-DL DDP5.1 H.264-GRP"),
        # UHD leaves only where 2160p already says it, right before BluRay.
        (
            {"type": "REMUX", "source": "BluRay", "resolution": "2160p", "uhd": "UHD", "hdr": "HDR", "audio": "TrueHD 7.1"},
            "Fictional Film 2020 2160p BluRay REMUX HDR AVC TrueHD 7.1-GRP",
        ),
        ({"type": "ENCODE", "source": "BluRay", "resolution": "1080p", "uhd": "UHD", "video_encode": "x265"}, "Fictional Film 2020 1080p UHD BluRay AAC2.0 x265-GRP"),
        ({"resolution": "2160p", "uhd": "UHD"}, "Fictional Film 2020 2160p UHD WEB-DL AAC2.0 H.264-GRP"),
        # What the generic name carries around the fields above stays; the edition comes before Hybrid and REPACK.
        ({"type": "REMUX", "source": "BluRay", "three_d": "3D", "audio": "TrueHD 7.1"}, "Fictional Film 2020 3D 1080p BluRay REMUX AVC TrueHD 7.1-GRP"),
        ({"edition": "Director's Cut", "repack": "REPACK"}, f"Fictional Film 2020 Directors Cut REPACK {WEB_TAIL}-GRP"),
        ({"edition": "Extended", "webdv": True, "repack": "PROPER"}, f"Fictional Film 2020 Extended Hybrid PROPER {WEB_TAIL}-GRP"),
        # A full disc reads its languages from BDInfo or the DVD, under the same rule, and loses the generic label.
        (
            {
                "type": "DISC",
                "is_disc": "BDMV",
                "source": "Blu-ray",
                "resolution": "2160p",
                "uhd": "UHD",
                "region": "USA",
                "aka": "AKA Outro",
                "audio": "DD+ 5.1",
                "video_codec": "HEVC",
                "audio_languages": ["Portuguese", "English"],
            },
            "Fictional Film 2020 2160p USA UHD Blu-ray HEVC DDP5.1 DUAL-GRP",
        ),
        (
            {"type": "DISC", "is_disc": "BDMV", "source": "Blu-ray", "audio": "Dual-Audio DD+ 5.1", "audio_languages": ["Spanish", "English"], "tag": ""},
            "Fictional Film 2020 1080p Blu-ray AVC DDP5.1-NoGroup",
        ),
        # The video system before the region on a DVD, as the site writes it.
        (
            {"type": "DISC", "is_disc": "DVD", "source": "PAL", "region": "BRA", "dvd_size": "DVD5", "audio": "DD 2.0", "audio_languages": ["English", "Portuguese"]},
            "Fictional Film 2020 PAL BRA DVD5 DD2.0 DUAL-GRP",
        ),
    ],
)
def test_name_policy(values: dict[str, Any], expected: str) -> None:
    assert _vultu_name(**values) == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("Portuguese (BR)", "English", "H.264 DUAL-GRP"),
        ("English", "Portuguese", "H.264 DUAL-GRP"),
        ("Portuguese (BR)", "Portuguese (PT)", "H.264-GRP"),
        ("English", "No linguistic content", "H.264-GRP"),
        ("Portuguese", "Multiple languages", "H.264-GRP"),
    ],
)
def test_name_policy_counts_the_languages_the_core_reads_from_mediainfo(tmp_path: Path, first: str, second: str, expected: str) -> None:
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    report = f"General\nComplete name : a.mkv\n\nAudio #1\nID : 2\nLanguage : {first}\n\nAudio #2\nID : 3\nLanguage : {second}\n"
    (tmp_path / "tmp" / "abc" / "MEDIAINFO.txt").write_text(report, encoding="utf-8")
    meta = _generic_meta(base_dir=str(tmp_path), uuid="abc")

    asyncio.run(languages_manager.process_desc_language(meta, tracker="VULTU"))

    assert asyncio.run(Vultu(CONFIG).get_name(meta)) == f"Fictional Film 2020 1080p WEB-DL AAC2.0 {expected}"


@pytest.mark.parametrize(
    ("languages", "expected"),
    [(["pt-PT", "en"], "H.264-GRP"), (["pt-PT", "pt-BR", "en"], "H.264 DUAL-GRP"), (["pt", "en"], "H.264 DUAL-GRP")],
)
def test_european_portuguese_makes_no_dual(languages: list[str], expected: str) -> None:
    tracks = [{"@type": "General"}, *({"@type": "Audio", "Language": language} for language in languages)]

    assert _vultu_name(audio_languages=TWO_LANGUAGES, mediainfo={"media": {"track": tracks}}) == f"Fictional Film 2020 1080p WEB-DL AAC2.0 {expected}"


@pytest.mark.parametrize(
    ("values", "warned"),
    [
        ({"audio_languages": ["Portuguese", "English"], "original_language": None}, True),
        # Without Portuguese in the pair there is nothing -ol could change.
        ({"audio_languages": ["Japanese", "English"], "original_language": None}, False),
        ({"audio_languages": ["Portuguese", "English"]}, False),
    ],
)
def test_an_unknown_original_language_says_how_to_give_it(caplog: pytest.LogCaptureFixture, values: dict[str, Any], warned: bool) -> None:
    _vultu_name(**values)

    assert ("pass its code with -ol" in caplog.text) is warned


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"path": "/data/Film.x265-FaKe_OrIgIn.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264-FaKe_OrIgIn DUAL-FaKeGrOuP"),
        ({"path": "/data/Film.x265-OrIgIn.dual-FaKeGrOuP/", "tag": "-FaKeGrOuP"}, "H.264-OrIgIn DUAL-FaKeGrOuP"),
        ({"uuid": "Film.x265-OrIgIn.MULTI-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP", "audio_languages": ["Portuguese", "English", "Japanese"]}, "H.264-OrIgIn MULTI-FaKeGrOuP"),
        # The name read as a whole tag, or the same group twice, is one group; a tag set by hand is still a second one.
        ({"path": "/data/Film.x265-OrIgIn.DUAL.mkv", "tag": "-OrIgIn.DUAL"}, "H.264 DUAL-OrIgIn.DUAL"),
        ({"path": "/data/Film.x265-origin.DUAL-OrIgIn.mkv", "tag": "-OrIgIn"}, "H.264 DUAL-OrIgIn"),
        ({"path": "/data/Film.x265-OrIgIn.DUAL.mkv", "tag": "-FaKeGrOuP"}, "H.264-OrIgIn DUAL-FaKeGrOuP"),
        # Nothing to recover without the marker in the name, or in the name being built.
        ({"path": "/data/Film.x265-OrIgIn-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264 DUAL-FaKeGrOuP"),
        ({"path": "/data/Film.x265-OrIgIn.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP", "audio_languages": ["English"]}, "H.264-FaKeGrOuP"),
        ({"path": "/data/Film.x265-OrIgIn.DUAL-FaKeGrOuP.mkv", "tag": ""}, "H.264 DUAL-NoGroup"),
        # Any group after the codec or the audio, as long as the marker closes the name.
        ({"path": "/data/Film.AAC2.0-OrIgIn.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264-OrIgIn DUAL-FaKeGrOuP"),
        # The hyphen of a tag opens no group, and a marker mid-name closes nothing.
        ({"path": "/data/Film.2020.1080p.WEB-DL.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264 DUAL-FaKeGrOuP"),
        ({"path": "/data/Film.2020.BluRay.DTS-HD.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264 DUAL-FaKeGrOuP"),
        ({"path": "/data/Film.2020.1080p.WEB-DL.DUAL.AAC2.0.H.264-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264 DUAL-FaKeGrOuP"),
        ({"path": "/data/Film-Man.DUAL.2020.1080p.x265-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP"}, "H.264 DUAL-FaKeGrOuP"),
        # A folder above the release is not part of its name.
        ({"path": "/data/old-OrIgIn.DUAL-FaKeGrOuP/Film.mkv", "uuid": "Film.mkv"}, "H.264 DUAL-GRP"),
    ],
)
def test_name_policy_keeps_the_group_a_release_came_from(values: dict[str, Any], expected: str) -> None:
    assert _vultu_name(**{"audio_languages": TWO_LANGUAGES, **values}) == f"Fictional Film 2020 1080p WEB-DL AAC2.0 {expected}"


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("DDP5.1.Atmos.H.264", "DDP5.1 Atmos"),
        ("TrueHD.Atmos.7.1.H.264", "TrueHD 7.1 Atmos"),
        ("H.264.DTS-HD.MA.5.1", "DTS-HD MA 5.1"),
        ("E-AC-3.5.1.H.264", "DDP5.1"),
        # Without a readable audio in the name, the detected one stays.
        ("H.264", "AAC2.0"),
    ],
)
def test_a_dubbed_re_release_keeps_the_audio_of_the_original_name(written: str, expected: str) -> None:
    """The dub may be the first track, which the core reads (AAC 2.0 here), but the original name stays whole."""
    path = f"/data/Fictional.Film.2020.1080p.WEB-DL.{written}-OrIgIn.DUAL-FaKeGrOuP.mkv"

    assert _vultu_name(path=path, tag="-FaKeGrOuP", audio_languages=TWO_LANGUAGES) == f"Fictional Film 2020 1080p WEB-DL {expected} H.264-OrIgIn DUAL-FaKeGrOuP"
    assert _vultu_name(path=path.replace("-OrIgIn.DUAL", ""), tag="-FaKeGrOuP", audio_languages=TWO_LANGUAGES) == f"Fictional Film 2020 {WEB_TAIL} DUAL-FaKeGrOuP"


@pytest.mark.parametrize(
    ("tracks", "values", "expected"),
    [
        # The core drops the track without a language, and the file says what it holds.
        ([{"Language": "pt-BR"}, {}], {}, "H.264-OrIgIn DUAL-FaKeGrOuP"),
        ([{"Language": "pt-BR"}, {"Language": "und"}], {}, "H.264-OrIgIn DUAL-FaKeGrOuP"),
        # With every track identified, what they say goes over the file; a commentary is no language.
        ([{"Language": "pt-BR"}], {}, "H.264-FaKeGrOuP"),
        ([{"Language": "pt-BR"}, {"Title": "Commentary by the director"}], {}, "H.264-FaKeGrOuP"),
        ([{"Language": "pt-BR"}, {"Title": "Portuguese"}], {}, "H.264-FaKeGrOuP"),
        ([{"Language": "pt-BR"}, {}], {"no_dual": True}, "H.264-FaKeGrOuP"),
        ([{"Language": "pt-BR"}, {}], {"path": "/data/Film.x265-FaKeGrOuP.mkv"}, "H.264-FaKeGrOuP"),
    ],
)
def test_the_file_says_the_languages_of_a_re_release_with_an_unnamed_track(tracks: list[dict[str, str]], values: dict[str, Any], expected: str) -> None:
    mediainfo = {"media": {"track": [{"@type": "Audio", **track} for track in tracks]}}
    fields = {"path": "/data/Film.x265-OrIgIn.DUAL-FaKeGrOuP.mkv", "tag": "-FaKeGrOuP", "audio_languages": ["Portuguese"], "mediainfo": mediainfo}

    assert _vultu_name(**{**fields, **values}) == f"Fictional Film 2020 1080p WEB-DL AAC2.0 {expected}"


def test_name_policy_keeps_the_origin_group_with_the_tag_the_core_detects() -> None:
    path = "Fictional.Film.2020.1080p.WEB-DL.AAC2.0.H.264-FaKe_OrIgIn.DUAL-FaKeGrOuP.mkv"
    tag = asyncio.run(get_tag(path, Meta(category="MOVIE", uuid=path, path=path)))

    assert _vultu_name(path=path, uuid=path, tag=tag, audio_languages=TWO_LANGUAGES) == f"Fictional Film 2020 {WEB_TAIL}-FaKe_OrIgIn DUAL-FaKeGrOuP"


def test_name_policy_keeps_no_origin_group_on_a_full_disc() -> None:
    name = _vultu_name(type="DISC", is_disc="BDMV", source="Blu-ray", path="/data/Film-OrIgIn.DUAL-FaKeGrOuP", tag="-FaKeGrOuP", audio_languages=TWO_LANGUAGES)

    assert name == "Fictional Film 2020 1080p Blu-ray AVC AAC2.0 DUAL-FaKeGrOuP"


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (
            lambda: _generic_meta(manual_name=" Fictional Film AKA Outro 2020 UHD BluRay DD+ 5.1 Dual-Audio ", audio_languages=TWO_LANGUAGES),
            "Fictional Film AKA Outro 2020 UHD BluRay DD+ 5.1 Dual-Audio",
        ),
        # A type the policy does not build keeps the generic name.
        (lambda: Meta(category="MOVIE", type="OTHER", title="Fictional Film", name="Fictional Film AKA Outro-GRP ", tag="-GRP"), "Fictional Film AKA Outro-GRP"),
    ],
)
def test_name_policy_leaves_alone_a_name_it_does_not_build(meta: Any, expected: str) -> None:
    assert asyncio.run(Vultu(CONFIG).get_name(meta())) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # TVDB tells two series of the same name apart by a year or a country, and the name says it as the site does.
        ({"tvdb_episode_data": {"series_name": "Fictional Show (2023)"}}, "Fictional Show 2023 S01"),
        ({"tvdb_series_name": "Fictional Show (US)"}, "Fictional Show US S01"),
        # --no-year takes the year out, and a country is no year.
        ({"tvdb_series_name": "Fictional Show (2023)", "no_year": True}, "Fictional Show S01"),
        ({"tvdb_series_name": "Fictional Show (US)", "no_year": True}, "Fictional Show US S01"),
        # The core already put the country into the title of a series not in English.
        ({"title": "Fictional Show US", "tvdb_series_name": "Fictional Show (US)"}, "Fictional Show US S01"),
        # Without that at the end of the TVDB name, a series has no year: TMDB is never asked.
        ({}, "Fictional Show S01"),
        ({"tvdb_episode_data": {"series_name": "Fictional Show (Reboot)"}}, "Fictional Show S01"),
    ],
)
def test_a_series_named_like_another_says_which_it_is(values: dict[str, Any], expected: str) -> None:
    name = _vultu_name(**{"category": "TV", "title": "Fictional Show", "year": 2021, "search_year": "2021", "season": "S01", **values})

    assert name == f"{expected} {WEB_TAIL}-GRP"


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # A DVDRip says its resolution from the video system, progressive, not from the height of a cropped encode.
        ({"type": "ENCODE", "source": "NTSC", "resolution": "480i", "video_encode": "x264"}, "480p DVDRip AAC2.0 x264"),
        ({"type": "ENCODE", "source": "PAL", "resolution": "576i", "video_encode": "x264"}, "576p DVDRip AAC2.0 x264"),
        ({"type": "ENCODE", "source": "PAL", "resolution": "480p", "video_encode": "x264"}, "576p DVDRip AAC2.0 x264"),
        ({"type": "DVDRIP", "source": "", "resolution": "480i", "video_encode": "x264"}, "480p DVDRip AAC2.0 x264"),
        # TV is UHDTV at 2160p and SDTV in standard definition, whatever the file called it.
        ({"type": "HDTV", "source": "HDTV", "resolution": "720p", "video_encode": "x264"}, "720p HDTV AAC2.0 x264"),
        ({"type": "HDTV", "source": "HDTV", "resolution": "2160p", "video_encode": "x265"}, "2160p UHDTV AAC2.0 x265"),
        ({"type": "HDTV", "source": "HDTV", "resolution": "576i", "video_encode": "x264"}, "576p SDTV AAC2.0 x264"),
        ({"type": "ENCODE", "source": "TV", "resolution": "480p", "video_encode": "x264"}, "480p SDTV AAC2.0 x264"),
        # A DVD remux keeps the core's name, which the site's naming page does not cover.
        ({"type": "REMUX", "source": "NTSC DVD", "resolution": "480i", "video_codec": "MPEG-2"}, "NTSC DVD REMUX AAC2.0"),
    ],
)
def test_name_policy_names_dvd_and_tv_sources(values: dict[str, Any], expected: str) -> None:
    assert _vultu_name(**values) == f"Fictional Film 2020 {expected}-GRP"


def _pack_files(*groups: str) -> list[str]:
    return [f"/data/Fictional.Show.S01/Fictional.Show.S01E{index:02d}.1080p.WEB-DL.H.264{group}.mkv" for index, group in enumerate(groups, 1)]


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # Episodes of a season pack from different groups end the name in -MiXED.
        ({"filelist": _pack_files("-AAA", "-BBB"), "tag": "-AAA"}, "H.264-MiXED"),
        ({"anime": True, "filelist": ["/data/Fictional Show/[AAA] Fictional Show - 01.mkv", "/data/Fictional Show/[BBB] Fictional Show - 02.mkv"]}, "H.264-MiXED"),
        # One group in another case, or a file without a group, is still the pack's group.
        ({"filelist": _pack_files("-AAA", "-aaa"), "tag": "-AAA"}, "H.264-AAA"),
        ({"filelist": _pack_files("-AAA", ""), "tag": "-AAA"}, "H.264-AAA"),
        # Only a season pack: an episode or a film never reads its files' groups.
        ({"tv_pack": False, "filelist": _pack_files("-AAA", "-BBB"), "tag": "-AAA"}, "H.264-AAA"),
        ({"category": "MOVIE", "filelist": _pack_files("-AAA", "-BBB"), "tag": "-AAA"}, "H.264-AAA"),
    ],
)
def test_a_season_pack_from_several_groups_ends_in_mixed(values: dict[str, Any], expected: str) -> None:
    fields = {"category": "TV", "title": "Fictional Show", "season": "S01", "tv_pack": True, "uuid": "Fictional.Show.S01", "path": "/data/Fictional.Show.S01", "tag": "-GRP"}

    assert _vultu_name(**{**fields, **values}).endswith(f"1080p WEB-DL AAC2.0 {expected}")


def _game_meta(**values: Any) -> Meta:
    return Meta(
        **{
            "category": "GAME",
            "title": "Fictional Quest II",
            "year": 2025,
            "tag": "-FaKeGrOuP",
            "uuid": "Fictional.Quest.II-FaKeGrOuP",
            "path": "/games/Fictional.Quest.II-FaKeGrOuP",
            **values,
        }
    )


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "Fictional Quest II-FaKeGrOuP"),
        ({"tag": ""}, "Fictional Quest II"),
        ({"tag": None, "game_version": "1.2"}, "Fictional Quest II v1.2"),
        ({"game_version": "v1.2.3", "tag": "-FaKeRePaCk"}, "Fictional Quest II v1.2.3-FaKeRePaCk"),
        ({"game_subcategory": "dlc"}, "Fictional Quest II DLC-FaKeGrOuP"),
        ({"game_subcategory": "FULL_GAME_DLC"}, "Fictional Quest II Incl DLC-FaKeGrOuP"),
        ({"game_subcategory": "update", "game_version": "1.1"}, "Fictional Quest II Update v1.1-FaKeGrOuP"),
        ({"edition": "Deluxe Edition", "game_subcategory": "full_game_dlc"}, "Fictional Quest II Deluxe Edition Incl DLC-FaKeGrOuP"),
        ({"platform": "PS5", "game_subcategory": "update", "game_version": "1.1"}, "Fictional Quest II Update v1.1 PS5-FaKeGrOuP"),
        ({"repack": "REPACK"}, "Fictional Quest II REPACK-FaKeGrOuP"),
        # The count stays when the source declares it, and only a lone Portuguese leaves.
        (
            {"languages": ["English", "Portuguese", "Japanese"], "uuid": "Fictional.Quest.II.MULTI3-FaKeGrOuP", "path": "/games/Fictional.Quest.II.MULTI3-FaKeGrOuP"},
            "Fictional Quest II MULTI3-FaKeGrOuP",
        ),
        ({"languages": ["English", "Portuguese", "Japanese"]}, "Fictional Quest II-FaKeGrOuP"),
        ({"languages": {"Portuguese (Brazil)": ["Audio"]}}, "Fictional Quest II-FaKeGrOuP"),
        ({"languages": ["Portuguese"], "manual_multi": True}, "Fictional Quest II MULTI-FaKeGrOuP"),
        ({"languages": ["German"]}, "Fictional Quest II GERMAN-FaKeGrOuP"),
    ],
)
def test_game_names(values: dict[str, Any], expected: str) -> None:
    assert asyncio.run(Vultu(CONFIG).get_name(_game_meta(**values))) == expected


def test_game_name_leaves_meta_untouched() -> None:
    meta = _game_meta(game_subcategory="dlc", languages=["Portuguese"], manual_year=2024, edition="Deluxe Edition")

    asyncio.run(Vultu(CONFIG).get_name(meta))

    assert (meta.year, meta.manual_year, meta.manual_edition, meta.languages) == (2025, 2024, None, ["Portuguese"])


def test_a_manual_game_name_stays() -> None:
    assert asyncio.run(Vultu(CONFIG).get_name(_game_meta(manual_name="Fictional Quest II 2025 - FaKeGrOuP [INGLÊS]"))) == "Fictional Quest II 2025 - FaKeGrOuP [INGLÊS]"


@pytest.mark.parametrize(
    ("published", "kept"),
    [
        # The names written here and those already on the site are the same game to the core's filter.
        ("Fictional Quest II v1.2.3-FaKeRePaCk", True),
        ("Fictional Quest II Incl DLC-FaKeGrOuP", True),
        ("Fictional Quest II MULTI3-FaKeRePaCk", True),
        ("Fictional Quest II 2025 - FaKeGrOuP [INGLÊS]", True),
        ("Fictional Quest II v1.2 2025 - [MULTI] [+DLC]", True),
        ("Unrelated Game v1.2-FaKeGrOuP", False),
    ],
)
def test_game_dupe_filter_still_reads_the_title(published: str, kept: bool) -> None:
    meta = _game_meta(name="Fictional Quest II-FaKeGrOuP", filelist=[], source_size=1000)
    candidate = {"name": published, "size": 2000, "files": [], "file_count": 0, "id": 1}

    assert bool(asyncio.run(DupeChecker({"DEFAULT": {}}).filter_dupes([candidate], meta, "VULTU"))) is kept


@pytest.mark.parametrize(
    ("title", "platform", "published", "label", "kept"),
    [
        # None publishes the name the module writes for the upload itself.
        ("Fictional Quest II", "PS5", None, "PS5", True),
        ("Fictional Quest II", "SWITCH", "Fictional.Quest.II.NSW-OTHER", "SWITCH", True),
        ("Fictional Quest II", "PS5", "Fictional Quest II SWITCH-FaKeGrOuP", "SWITCH", False),
        ("Fictional Quest II", "PS5", "Fictional Quest II-FaKeGrOuP", "PC", False),
        ("Fictional Quest II", "PC", "Fictional Quest II PS5-FaKeGrOuP", "PS5", False),
        # A platform word in the title would hide the PC release.
        ("Switch Fictional Ultra", "PC", "Switch.Fictional.Ultra-FaKeGrOuP", "PC", True),
        ("Switch Fictional Ultra", "PC", "Switch Fictional Ultra NSW-FaKeGrOuP", "SWITCH", False),
        ("Fictional Quest II", "PS5", "Fictional Quest II PS5/Deluxe-FaKeGrOuP", "PS5", True),
    ],
)
def test_game_dupe_filter_reads_the_platform_in_the_name(monkeypatch: pytest.MonkeyPatch, title: str, platform: str, published: str | None, label: str, kept: bool) -> None:
    """The site keeps no platform, and the core's filter reads it in the type: a console release is not PC."""
    meta = _game_meta(title=title, platform=platform, filelist=[], source_size=1000, igdb_id=7)
    meta.name = asyncio.run(Vultu(CONFIG).get_name(meta))
    name = published or meta.name

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["work"] == "igdb:7"
        return httpx.Response(200, json={"releases": [{"id": 1, "name": name, "size": 2000, "files": [], "url": "https://vultu.org/torrents/1"}], "next": None})

    _mock_client(monkeypatch, handler)
    found = asyncio.run(Vultu(CONFIG).search_existing(meta))

    assert [dupe["type"] for dupe in found] == [label]
    assert [dupe["name"] for dupe in asyncio.run(filter_dupes(found, meta, "VULTU", CONFIG))] == ([name] if kept else [])


def test_upload_data_limits_screenshots_and_flags_anime(tmp_path: Path) -> None:
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    (tmp_path / "tmp" / "abc" / "MEDIAINFO_CLEANPATH.txt").write_text("General\nFormat : Matroska\n", encoding="utf-8")
    images = [{"raw_url": f"https://img.example/{index}.png"} for index in range(8)] + [{"raw_url": "http://img.example/insecure.png"}]
    meta = Meta(category="MOVIE", base_dir=str(tmp_path), uuid="abc", name="Fictional Film 2001", anime=True, anon=True, image_list=images)

    data = asyncio.run(Vultu(CONFIG).get_data(meta, "tmdb:movie:1"))

    assert data["screenshots"] == [f"https://img.example/{index}.png" for index in range(6)]
    assert data["anime"] == "true"
    assert data["anonymous"] == "true"
    assert data["mediainfo"].startswith("General")
    assert asyncio.run(Vultu(CONFIG).get_data(Meta(category="GAME", base_dir=str(tmp_path), uuid="abc", anime=True), "igdb:1"))["anime"] == "false"


@pytest.mark.parametrize(
    ("values", "field", "expected"),
    [
        # Tonemapped means nothing without screenshots to show it.
        ({"tonemapped": True, "screens": 3}, "tonemapped", "true"),
        ({"tonemapped": False, "screens": 3}, "tonemapped", "false"),
        ({"tonemapped": True, "screens": 0}, "tonemapped", "false"),
        ({"personalrelease": True}, "personal_release", "true"),
        ({"personalrelease": False}, "personal_release", "false"),
    ],
)
def test_upload_data_flags(values: dict[str, Any], field: str, expected: str) -> None:
    values = dict(values)
    images = [{"raw_url": f"https://img.example/{index}.png"} for index in range(values.pop("screens", 0))]
    meta = Meta(category="MOVIE", base_dir="/nowhere", uuid="abc", name="Fictional Film 2001", image_list=images, **values)

    assert asyncio.run(Vultu(CONFIG).get_data(meta, "tmdb:movie:1"))[field] == expected


def _bd_meta(tmp_path: Path, *discs: dict[str, Any]) -> Meta:
    return Meta(category="MOVIE", base_dir=str(tmp_path), uuid="abc", is_disc="BDMV", discs=list(discs))


def test_bdmv_sends_the_bdinfo_of_every_disc_and_playlist_in_order(tmp_path: Path) -> None:
    meta = _bd_meta(
        tmp_path,
        {"summary_10": "Playlist 11", "summary_2": "Playlist 3", "summary_1": "Playlist 2", "summary": "Disc 1", "playlists": [{} for _ in range(11)]},
        {"summary": "Disc 2", "summary_1": "Disc 2 playlist 2", "playlists": [{}, {}]},
    )

    assert asyncio.run(Vultu(CONFIG).get_mediainfo(meta)) == "Disc 1\n\nPlaylist 2\n\nPlaylist 3\n\nPlaylist 11\n\nDisc 2\n\nDisc 2 playlist 2"


def test_bdmv_leaves_out_the_summaries_of_a_previous_selection(tmp_path: Path) -> None:
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    (tmp_path / "tmp" / "abc" / "BD_SUMMARY_00_1.txt").write_text("Playlist of a previous run", encoding="utf-8")
    meta = _bd_meta(tmp_path, {"summary": "Disc 1", "summary_1": "Playlist no longer selected", "playlists": [{}]})

    assert asyncio.run(Vultu(CONFIG).get_mediainfo(meta)) == "Disc 1"


@pytest.mark.parametrize(
    ("discs", "expected"),
    [
        # What does not fit in the 80,000 characters stays out, and what does still goes.
        (({"summary": "A" * 60_000, "summary_1": "B" * 30_000, "playlists": [{}, {}]}, {"summary": "C" * 19_998}, {"summary": "D"}), "A" * 60_000 + "\n\n" + "C" * 19_998),
        # The first summary always goes.
        (({"summary": "A" * 90_000}, {"summary": "B"}), "A" * 90_000),
    ],
)
def test_bdmv_keeps_the_summaries_that_fit(tmp_path: Path, discs: tuple[dict[str, Any], ...], expected: str) -> None:
    assert asyncio.run(Vultu(CONFIG).get_mediainfo(_bd_meta(tmp_path, *discs))) == expected


def test_bdmv_without_summary_uses_mediainfo_within_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = Vultu(CONFIG)
    limits: list[int] = []

    async def fake_mediainfo(_meta: Meta, char_limit: int = 0) -> str:
        limits.append(char_limit)
        return "General\n"

    monkeypatch.setattr(tracker.common, "get_bdmv_mediainfo", fake_mediainfo)

    assert asyncio.run(tracker.get_mediainfo(_bd_meta(tmp_path, {"playlists": [{}]}))) == "General\n"
    assert limits == [80_000]


def test_nfo_comes_from_inside_the_release_folder(tmp_path: Path) -> None:
    release = tmp_path / "library" / "Fictional.Film.2001"
    release.mkdir(parents=True)
    (release / "Fictional.Film.2001.nfo").write_bytes(b"this release")
    (tmp_path / "library" / "Another.Film.1999.nfo").write_bytes(b"the one beside it")
    meta = Meta(base_dir=str(tmp_path), uuid="abc", path=str(release), isdir=True, keep_nfo=True)

    assert asyncio.run(Vultu(CONFIG).get_nfo(meta)) == ("Fictional.Film.2001.nfo", b"this release", "text/plain")


@pytest.mark.parametrize(
    ("nfo_names", "expected"),
    [
        (("Another.Film.1999.nfo", "Fictional.Film.2001.nfo"), "Fictional.Film.2001.nfo"),
        (("grp-fictional.nfo",), "grp-fictional.nfo"),
        # Beside a single file, the NFOs of other releases are not its own.
        (("Another.Film.1999.nfo", "Third.Film.2003.nfo"), None),
    ],
)
def test_nfo_of_a_single_file_comes_from_beside_it(tmp_path: Path, nfo_names: tuple[str, ...], expected: str | None) -> None:
    video = tmp_path / "Fictional.Film.2001.mkv"
    video.write_bytes(b"video")
    for nfo_name in nfo_names:
        (tmp_path / nfo_name).write_bytes(nfo_name.encode())
    meta = Meta(base_dir=str(tmp_path), uuid="abc", path=str(video), keep_folder=True, keep_nfo=True)

    nfo = asyncio.run(Vultu(CONFIG).get_nfo(meta))

    assert (nfo[0] if nfo else None) == expected


def test_preview_of_a_movie_defers_tonemapped() -> None:
    fields = _preview_fields(Meta(category="MOVIE", tmdb=1, name="Fictional Film 2001", tonemapped=True))

    assert fields["tonemapped"].kind == "deferred"


def test_preview_of_a_game_has_no_mediainfo_and_an_editable_personal_release() -> None:
    fields = _preview_fields(Meta(category="GAME", igdb_id=3, name="Fictional Game", personalrelease=True))

    assert "mediainfo" not in fields
    assert "tonemapped" not in fields
    assert fields["personal_release"].kind != "deferred"
    assert fields["personal_release"].value == "true"


def test_upload_posts_form_and_downloads_registered_torrent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    (tmp_path / "tmp" / "abc" / "MEDIAINFO_CLEANPATH.txt").write_text("General\n", encoding="utf-8")
    meta = Meta(
        category="MOVIE",
        base_dir=str(tmp_path),
        uuid="abc",
        name="Fictional Film 2001 1080p WEB-DL-FAKEGRP",
        tag="-FAKEGRP",
        tmdb=1,
        image_list=[{"raw_url": f"https://img.example/{index}.png"} for index in range(3)],
    )
    torrent_path = tmp_path / "tmp" / "abc" / "[VULTU].torrent"

    async def fake_create(_meta: Meta, tracker: str, _source_flag: str, **_kwargs: Any) -> None:
        assert tracker == "VULTU"
        torrent_path.write_bytes(b"d4:infod4:name4:testee")

    downloads: list[str] = []

    async def fake_download(_meta: Meta, tracker: str, headers: dict[str, str] | None = None, downurl: str = "", **_kwargs: Any) -> str:
        assert tracker == "VULTU"
        assert headers is not None
        assert headers["Authorization"] == "Bearer test-token"
        downloads.append(downurl)
        return str(torrent_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/torrents"
        body = request.content
        assert b'name="work"\r\n\r\ntmdb:movie:1' in body
        assert body.count(b'name="screenshots"') == 3
        assert b'name="torrent"; filename="Fictional Film 2001 1080p WEB-DL-FAKEGRP.torrent"' in body
        return httpx.Response(201, json={"id": 412, "url": "https://vultu.org/torrents/412", "downloadUrl": "https://vultu.org/api/v1/torrents/412/download", "pending": True})

    _mock_client(monkeypatch, handler)
    tracker = Vultu(CONFIG)
    monkeypatch.setattr(tracker.common, "create_torrent_for_upload", fake_create)
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", fake_download)

    assert asyncio.run(tracker.upload(meta)) is True
    assert meta.tracker_status["VULTU"]["torrent_id"] == "412"
    assert meta.tracker_status["VULTU"]["status_message"] == "Uploaded; pending moderation."
    assert downloads == ["https://vultu.org/api/v1/torrents/412/download"]


def test_upload_says_the_screenshots_are_on_their_way(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The site publishes first and fetches the screenshots after, so the page shows them later."""
    response = {
        "id": 412,
        "url": "https://vultu.org/torrents/412",
        "downloadUrl": "https://vultu.org/api/v1/torrents/412/download",
        "pending": False,
        "screenshotsProcessing": 3,
    }
    tracker, meta, _requests = _upload_ready(tmp_path, monkeypatch, lambda _request: httpx.Response(201, json=response))

    assert asyncio.run(tracker.upload(meta)) is True
    assert meta.tracker_status["VULTU"]["status_message"] == "Uploaded. Vultu is still fetching 3 screenshot(s); they show up on the page as they arrive."


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        # A refusal is final: asking again would get the same answer.
        (409, b'{"status": 409, "detail": "J\\u00e1 publicado.", "code": "torrent.duplicate_info_hash"}', "torrent.duplicate_info_hash"),
        (422, b'{"status": 422, "detail": "Faltam screenshots.", "code": "torrent.screenshots_required"}', "torrent.screenshots_required"),
        (422, b'{"status": 422, "detail": "Host fora da lista.", "code": "torrent.screenshot_host_not_allowed"}', "torrent.screenshot_host_not_allowed"),
        (502, b'["refused"]', 'data error: HTTP 502: ["refused"]'),
        # The torrent may be published by now, so the user has to hear about it.
        (200, b'["unexpected"]', 'data error: Unexpected response, check the site manually: ["unexpected"]'),
        (200, b"<html>Challenge</html>", "data error: Unexpected response, check the site manually: <html>Challenge</html>"),
    ],
)
def test_upload_reports_a_refusal_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, body: bytes, message: str) -> None:
    tracker, meta, requests = _upload_ready(tmp_path, monkeypatch, lambda _request: httpx.Response(status, content=body))
    delays = _record_sleeps(monkeypatch)

    assert asyncio.run(tracker.upload(meta)) is False
    assert (delays, len(requests)) == ([], 1)
    assert message in meta.tracker_status["VULTU"]["status_message"]


@pytest.mark.parametrize(
    "limited",
    [lambda: _rate_limited("30"), lambda: httpx.Response(429, headers={"Retry-After": "30"}, content=b'["slow down"]')],
    ids=["problem", "not-a-problem"],
)
def test_upload_waits_for_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limited: Any) -> None:
    tracker, meta, requests = _upload_ready(tmp_path, monkeypatch, lambda _request: limited() if len(requests) == 1 else _uploaded())
    delays = _record_sleeps(monkeypatch)

    assert asyncio.run(tracker.upload(meta)) is True
    assert (delays, len(requests)) == ([31], 2)


@pytest.mark.parametrize("retry_after", ["3600", None, "soon"])
def test_upload_does_not_wait_for_an_unusable_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retry_after: str | None) -> None:
    tracker, meta, requests = _upload_ready(tmp_path, monkeypatch, lambda _request: _rate_limited(retry_after))
    delays = _record_sleeps(monkeypatch)

    assert asyncio.run(tracker.upload(meta)) is False
    assert (delays, len(requests)) == ([], 1)
    assert "api.rate_limited" in meta.tracker_status["VULTU"]["status_message"]


def test_upload_without_work_fails_before_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_client(monkeypatch, lambda _request: httpx.Response(500))
    meta = Meta(category="MOVIE", name="Fictional Film")

    assert asyncio.run(Vultu(CONFIG).upload(meta)) is False
    assert requests == []
    assert "work required by Vultu" in meta.tracker_status["VULTU"]["status_message"]


@pytest.mark.parametrize(
    ("url", "taken"),
    [
        ("https://img2.ptscreens.com/a.png", True),
        ("https://i.ibb.co/x/a.png", True),
        ("https://img100.pixhost.to/images/1/a.png", True),
        ("https://files.catbox.moe/a.png", True),
        ("https://litter.catbox.moe/a.png", False),
        ("https://evil-imgbox.com/a.png", False),
        ("https://img.example/a.png", False),
    ],
)
def test_the_image_host_policy_follows_the_site_list(url: str, taken: bool) -> None:
    assert (_image_host(url, Vultu.image_host_policy.url_host_mapping) in Vultu.image_host_policy.approved_image_hosts) is taken


def test_the_core_applies_the_image_host_policy_from_the_start() -> None:
    """Before the first upload the core picks a host every listed tracker takes; one left out uploads twice."""
    tree = ast.parse((Path(__file__).parent.parent / "upload.py").read_text(encoding="utf-8"))
    listed = next(
        {element.value for element in node.value.elts if isinstance(element, ast.Constant)}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "trackers_with_image_host_requirements" for target in node.targets)
        and isinstance(node.value, ast.Set)
    )
    assert "VULTU" in listed
    assert has_restricted_image_hosts(["VULTU"], tracker_class_map)
    assert isinstance(Vultu(CONFIG).rehost_images_manager, RehostImagesManager)


def test_the_image_hosts_limit_the_screenshots_and_not_the_shared_music_cover() -> None:
    """The core reads the hosts from the instance for the screenshots, and from the class for the cover, which Vultu does not take."""
    assert Vultu(CONFIG).approved_image_hosts == Vultu.image_host_policy.approved_image_hosts
    assert _music_cover_allowed_hosts(["VULTU"]) is None
    assert _music_cover_allowed_hosts(["DIGITALCORE", "VULTU"]) == _music_cover_allowed_hosts(["DIGITALCORE"])


def _policy_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meta: Meta) -> tuple[Vultu, list[str]]:
    """Run the core's host check for Vultu, recording each capture or host upload it asks for."""
    config = {"DEFAULT": {"img_host_1": "imgbb", "screens": "6"}, "TRACKERS": CONFIG["TRACKERS"]}
    tracker = Vultu(config)
    calls: list[str] = []

    async def fake_capture(*_args: Any, **_kwargs: Any) -> None:
        calls.append("capture")
        capture = screenshots_dir(tmp_path, meta.uuid) / "capture.png"
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_bytes(b"png")
        screenshot_manifest.register(tmp_path, meta.uuid, [capture], "main")

    async def fake_upload(*_args: Any, **_kwargs: Any) -> tuple[list[dict[str, str]], int]:
        calls.append("upload")
        return [{"img_url": "https://i.ibb.co/t/n.png", "raw_url": "https://i.ibb.co/n.png", "web_url": "https://ibb.co/n"}], 1

    manager = tracker.rehost_images_manager
    monkeypatch.setattr(manager.takescreens_manager, "screenshots", fake_capture)
    monkeypatch.setattr(manager.uploadscreens_manager, "upload_screens", fake_upload)
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True, exist_ok=True)
    asyncio.run(check_tracker_image_hosts(meta, tracker))
    return tracker, calls


def test_the_igdb_screenshots_of_a_game_go_as_they_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The site takes images.igdb.com, and a game has no video to capture screenshots from."""
    images = [
        {
            "img_url": f"https://images.igdb.com/t_med/sc{index}.jpg",
            "raw_url": f"https://images.igdb.com/t_1080p/sc{index}.jpg",
            "web_url": f"https://images.igdb.com/t_1080p/sc{index}.jpg",
        }
        for index in range(4)
    ]
    meta = Meta(category="GAME", base_dir=str(tmp_path), uuid="game", name="Fictional Game", igdb_id=3, image_list=copy.deepcopy(images))

    tracker, calls = _policy_run(tmp_path, monkeypatch, meta)

    assert calls == []
    assert tracker._screenshot_urls(meta) == [image["raw_url"] for image in images]


def test_screenshots_the_site_refuses_are_hosted_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    images = [{"img_url": "https://img.example/t.png", "raw_url": "https://img.example/a.png", "web_url": "https://img.example/a"}]
    meta = Meta(category="MOVIE", base_dir=str(tmp_path), uuid="movie", name="Fictional Movie", image_list=images, filelist=[str(tmp_path / "movie.mkv")], screens=1)

    tracker, calls = _policy_run(tmp_path, monkeypatch, meta)

    assert "upload" in calls
    assert tracker._screenshot_urls(meta) == ["https://i.ibb.co/n.png"]


GROUP_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
RELEASE_ID = "11111111-2222-3333-4444-555555555555"
OTHER_ID = "99999999-8888-7777-6666-555555555555"
TAGGED = {"musicbrainz_releasegroupid": [GROUP_ID], "musicbrainz_albumid": [RELEASE_ID]}
GROUP_WORK = f"musicbrainz:release-group:{GROUP_ID}"


def _track(**values: Any) -> dict[str, Any]:
    fields = {"path": "01.flac", "relative_path": "01.flac", "format": "FLAC", "codec": "FLAC", "bit_depth": 16, "sample_rate": 44100}
    return {**fields, **values}


def _mp3_track(**values: Any) -> dict[str, Any]:
    fields = {"format": "MP3", "codec": "MP3", "bit_depth": None, "bitrate": 320000, "bitrate_mode": "CBR"}
    return _track(**{**fields, **values})


def _music_meta(tracks: list[dict[str, Any]] | None = None, external_ids: dict[str, str] | None = None, **values: Any) -> Meta:
    fields = {"artist": {"value": "Fictional Band"}, "album": {"value": "Invented Album"}, "year": {"value": "2013"}, "media": {"value": "WEB"}}
    release = {"root": "", "fields": fields, "tracks": [_track()] if tracks is None else tracks, "external_ids": external_ids or {}}
    return Meta(**{"category": "MUSIC", "artist": "Fictional Band", "title": "Invented Album", "music_enrichment": False, "music_release": release, **values})


def _music_work(tracks: list[dict[str, Any]] | None = None, external_ids: dict[str, str] | None = None, **values: Any) -> str:
    return asyncio.run(Vultu(CONFIG).get_work(_music_meta(tracks, external_ids, **values)))


@pytest.mark.parametrize(
    ("external_ids", "tags", "expected"),
    [
        ({"musicbrainz_release_group": GROUP_ID, "musicbrainz_release": RELEASE_ID}, {}, GROUP_WORK),
        ({"musicbrainz_release": RELEASE_ID}, {}, f"musicbrainz:release:{RELEASE_ID}"),
        ({"discogs_master": "28700", "discogs_release": "1234"}, {}, "discogs:master:28700"),
        ({"discogs_release": "1234"}, {}, "discogs:release:1234"),
        ({"discogs_release": "master/28700"}, {}, "discogs:master:28700"),
        ({"discogs_release": "https://www.discogs.com/release/1234-Some-Album"}, {}, "discogs:release:1234"),
        ({}, TAGGED, GROUP_WORK),
        ({}, {"musicbrainz_albumid": [GROUP_ID.upper()]}, f"musicbrainz:release:{GROUP_ID}"),
        ({}, {"musicbrainz_albumid": ["not-an-identifier", RELEASE_ID]}, f"musicbrainz:release:{RELEASE_ID}"),
        # The tags name this very release: a Discogs match or a MusicBrainz lookup by title only infers it.
        ({"discogs_release": "1234"}, TAGGED, GROUP_WORK),
        ({"musicbrainz_release_group": OTHER_ID}, {"musicbrainz_albumid": [RELEASE_ID]}, f"musicbrainz:release:{RELEASE_ID}"),
        ({"musicbrainz_release": "not-an-identifier"}, {}, ""),
        ({"discogs_release": "not-a-reference"}, {}, ""),
        ({"discogs_master": "0", "discogs_release": "1234"}, {}, "discogs:release:1234"),
        ({}, {}, ""),
    ],
)
def test_music_work(external_ids: dict[str, str], tags: dict[str, list[str]], expected: str) -> None:
    assert _music_work([_track(tags=tags)], external_ids) == expected


@pytest.mark.parametrize(
    ("tracks", "external_ids", "values", "expected"),
    [
        # The tracks have to agree, but one without the tag does not count.
        ([_track(tags={"musicbrainz_albumid": [RELEASE_ID]}), _track(tags={"musicbrainz_albumid": [OTHER_ID]})], {}, {}, ""),
        ([_track(tags=TAGGED), _track()], {}, {}, GROUP_WORK),
        # A Discogs reference typed by the user beats the tags; an invalid one falls back to them.
        ([_track(tags=TAGGED)], {"discogs_release": "1234"}, {"music_discogs_id": "1234"}, "discogs:release:1234"),
        ([_track(tags=TAGGED)], {"discogs_release": "1234"}, {"music_discogs_release_id": "1234"}, "discogs:release:1234"),
        ([_track(tags=TAGGED)], {}, {"music_discogs_id": "not-a-reference"}, GROUP_WORK),
    ],
)
def test_music_work_across_tracks_and_typed_references(tracks: list[dict[str, Any]], external_ids: dict[str, str], values: dict[str, Any], expected: str) -> None:
    assert _music_work(tracks, external_ids, **values) == expected


@pytest.mark.parametrize("enrichment", [None, True, False])
def test_music_work_leaves_the_musicbrainz_lookup_to_the_core(monkeypatch: pytest.MonkeyPatch, enrichment: bool | None) -> None:
    """The core asks when the user enabled it; the answer reaches the module in the release's external ids."""

    async def fail(*_args: Any) -> None:
        raise AssertionError("MusicBrainz must not be asked")

    monkeypatch.setattr(MusicBrainzEnricher, "enrich", fail)

    assert _music_work(music_enrichment=enrichment) == ""
    assert _music_work(None, {"musicbrainz_release_group": GROUP_ID}, music_enrichment=enrichment) == GROUP_WORK


def _picard_flac(path: Path) -> None:
    """A FLAC without audio, tagged the way MusicBrainz Picard writes it."""
    stream_info = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + (44100 << 44 | 1 << 41 | 15 << 36).to_bytes(8, "big") + b"\0" * 16
    path.write_bytes(b"fLaC\x80\x00\x00\x22" + stream_info)
    audio = mutagen.flac.FLAC(path)
    audio["ARTIST"], audio["ALBUM"], audio["TITLE"] = "Fictional Band", "Invented Album", "Opening"
    audio["MUSICBRAINZ_ALBUMID"], audio["MUSICBRAINZ_RELEASEGROUPID"] = RELEASE_ID, GROUP_ID
    audio.save()


def _picard_mp3(path: Path) -> None:
    """Silent CBR frames, tagged the way MusicBrainz Picard writes them."""
    path.write_bytes((b"\xff\xfb\x90\x00" + b"\0" * 413) * 40)
    tags = mutagen.id3.ID3()
    tags.add(mutagen.id3.TPE1(encoding=3, text="Fictional Band"))
    tags.add(mutagen.id3.TALB(encoding=3, text="Invented Album"))
    tags.add(mutagen.id3.TXXX(encoding=3, desc="MusicBrainz Album Id", text=RELEASE_ID))
    tags.add(mutagen.id3.TXXX(encoding=3, desc="MusicBrainz Release Group Id", text=GROUP_ID))
    tags.save(path)


@pytest.mark.parametrize(("file_name", "write"), [("01 Opening.flac", _picard_flac), ("01 Opening.mp3", _picard_mp3)])
def test_music_work_reads_the_tags_picard_writes(tmp_path: Path, file_name: str, write: Any) -> None:
    write(tmp_path / file_name)
    release = MusicReleaseAnalyzer().analyze(str(tmp_path))
    meta = Meta(category="MUSIC", music_release=release.to_dict(), music_enrichment=False)

    assert asyncio.run(Vultu(CONFIG).get_work(meta)) == GROUP_WORK


@pytest.mark.parametrize("category", ["MUSIC", "MOVIE"])
def test_the_images_rehosted_for_the_tracker_are_sent(category: str) -> None:
    original, rehosted = [{"raw_url": "https://i.ibb.co/original.png"}], [{"raw_url": "https://i.ibb.co/rehosted.png"}]
    if category == "MUSIC":
        meta = _music_meta(spectrograms_images=original, tracker_image_collections={"VULTU": {"spectrograms_images": rehosted}})
    else:
        meta = Meta(category="MOVIE", image_list=original, tracker_image_collections={"VULTU": {"screenshots": rehosted}})

    assert Vultu(CONFIG)._screenshot_urls(meta) == ["https://i.ibb.co/rehosted.png"]


@pytest.mark.parametrize(("tracks", "accepted"), [(None, False), ([_track(tags=TAGGED)], True)])
def test_additional_checks_want_an_album_for_music_and_no_screenshots(caplog: pytest.LogCaptureFixture, tracks: list[dict[str, Any]] | None, accepted: bool) -> None:
    assert asyncio.run(Vultu(CONFIG).get_additional_checks(_music_meta(tracks, screens=0))) is accepted
    assert ("--music-discogs-release-id" in caplog.text) is not accepted


FLAC_NAME = "Fictional Band - Invented Album 2013 WEB FLAC 16-bit 44.1 kHz"
MP3_NAME = "Fictional Band - Invented Album 2013 WEB MP3"


@pytest.mark.parametrize(
    ("tracks", "values", "expected"),
    [
        ([_track()], {}, f"{FLAC_NAME}-GRP"),
        ([_track(bit_depth=24, sample_rate=96000)], {}, "Fictional Band - Invented Album 2013 WEB FLAC 24-bit 96 kHz-GRP"),
        # A lossless bitrate never reads as an encoding, even one that looks like a lossy rate.
        ([_track(bitrate=320000)], {}, f"{FLAC_NAME}-GRP"),
        ([_mp3_track()], {}, f"{MP3_NAME} 320-GRP"),
        ([_mp3_track(bitrate=224000)], {}, f"{MP3_NAME} 224-GRP"),
        ([_mp3_track(bitrate=245000, bitrate_mode="VBR", encoder_settings="-V 0")], {}, f"{MP3_NAME} V0-GRP"),
        ([_mp3_track(bitrate=190000, bitrate_mode="VBR", encoder_settings="--preset standard")], {}, f"{MP3_NAME} APS-GRP"),
        # Without the LAME header a V0 is only known to be variable: an average is not a preset.
        ([_mp3_track(bitrate=241000, bitrate_mode="VBR")], {}, f"{MP3_NAME} VBR-GRP"),
        ([_mp3_track(format="AAC", codec="AAC", bitrate=255938, bitrate_mode=None)], {}, "Fictional Band - Invented Album 2013 WEB AAC 256-GRP"),
        ([_mp3_track(format="AAC", codec="AAC", bitrate=146000, bitrate_mode=None)], {}, "Fictional Band - Invented Album 2013 WEB AAC-GRP"),
        # Tracks that do not share a bitrate or a preset say only what they do share.
        ([_mp3_track(), _mp3_track(bitrate=192000)], {}, f"{MP3_NAME}-GRP"),
        ([_mp3_track(bitrate_mode="VBR", encoder_settings="-V 0"), _mp3_track(bitrate_mode="VBR", encoder_settings="-V 2")], {}, f"{MP3_NAME} VBR-GRP"),
        # The group only comes from -g, and --no-tag takes it away.
        ([_mp3_track()], {"tag": ""}, f"{MP3_NAME} 320"),
        ([_track()], {"no_tag": True}, FLAC_NAME),
        ([_track()], {"manual_name": "Anything At All"}, "Anything At All"),
    ],
)
def test_music_name(tracks: list[dict[str, Any]], values: dict[str, Any], expected: str) -> None:
    assert asyncio.run(Vultu(CONFIG).get_name(_music_meta(tracks, **{"tag": "-GRP", **values}))) == expected


@pytest.mark.parametrize("folder", [f"{FLAC_NAME}-GRP", "Fictional Band - Invented Album 2013 WEB FLAC-Remaster"])
def test_the_group_is_never_read_from_the_folder(tmp_path: Path, folder: str) -> None:
    (tmp_path / folder).mkdir()

    assert asyncio.run(Vultu(CONFIG).get_name(_music_meta(path=str(tmp_path / folder)))) == FLAC_NAME


def _duplicates(monkeypatch: pytest.MonkeyPatch, meta: Meta, by_work: list[dict[str, Any]], by_name: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[httpx.Request]]:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"releases": by_work if "work" in request.url.params else by_name, "next": None})

    requests = _mock_client(monkeypatch, handler)
    return asyncio.run(Vultu(CONFIG).search_existing(meta)), requests


def _published(name: str, identifier: int | None = 1, size: int = 1000) -> dict[str, Any]:
    return {"id": identifier, "name": name, "size": size, "files": [], "url": f"https://vultu.org/torrents/{identifier}" if identifier else None}


def test_music_duplicates_ask_by_album_and_by_name_and_join_the_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    both = _published(f"{FLAC_NAME}-GRP", 1)
    only_by_name = _published(f"{FLAC_NAME}-OTHER", 2)
    pending = _published(f"{FLAC_NAME}-QUEUE", None)

    dupes, requests = _duplicates(monkeypatch, _music_meta([_track(tags=TAGGED)]), [both, pending], [both, only_by_name, pending])

    assert [dict(request.url.params) for request in requests] == [{"work": GROUP_WORK}, {"name": "Fictional Band Invented Album"}]
    assert [dupe["name"] for dupe in dupes] == [f"{FLAC_NAME}-GRP", f"{FLAC_NAME}-QUEUE", f"{FLAC_NAME}-OTHER"]


@pytest.mark.parametrize(
    ("meta", "asked"),
    [(lambda: _music_meta(), [{"name": "Fictional Band Invented Album"}]), (lambda: _music_meta([_track(tags=TAGGED)], artist="", title=""), [{"work": GROUP_WORK}])],
    ids=["without-an-album", "without-a-name"],
)
def test_music_duplicates_ask_only_what_is_known(monkeypatch: pytest.MonkeyPatch, meta: Any, asked: list[dict[str, str]]) -> None:
    _, requests = _duplicates(monkeypatch, meta(), [], [])

    assert [dict(request.url.params) for request in requests] == asked


def _refusing_the_name(by_work: list[dict[str, Any]]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if "name" in request.url.params:
            return httpx.Response(400, json={"detail": "O 'name' n\u00e3o tem letra nem n\u00famero para buscar.", "code": "api.bad_request"})
        return httpx.Response(200, json={"releases": by_work, "next": None})

    return handler


def test_a_refused_name_does_not_undo_the_search_by_album(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_client(monkeypatch, _refusing_the_name([_published(f"{FLAC_NAME}-OTHER")]))

    dupes = asyncio.run(Vultu(CONFIG).search_existing(_music_meta([_track(tags=TAGGED)], artist="\u00b2", title="___")))

    assert [dupe["name"] for dupe in dupes] == [f"{FLAC_NAME}-OTHER"]


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        (f"{FLAC_NAME}-OTHER", True),
        ("Fictional.Band.Invented.Album.2013.WEB.FLAC.16-bit.44.1kHz-OTHER", True),
        ("Fictional_Band-Invented_Album-16BIT-WEB-FLAC-2013-OTHER", True),
        ("Fictional_Band-Invented_Album-24BIT-WEB-FLAC-2013-OTHER", False),
        ("Fictional Band - Invented Album 2013 WEB FLAC 16-bit 44,1 kHz-OTHER", True),
        # A group or an album named after a format says nothing about the audio.
        (f"{FLAC_NAME}-MP3", True),
        (f"{FLAC_NAME}-Some-Team-MP3", True),
        ("Opus - Live Is Life 1986 (Remaster)-OTHER", True),
        ("Fictional Band - Magnum Opus-OTHER", True),
        # A hyphen in the group does not hide what the name does state.
        ("Fictional Band - Invented Album 2013 WEB FLAC 24-bit 44.1 kHz-Some-Team", False),
        # Whatever the name does not state cannot tell two releases apart.
        ("Fictional Band - Invented Album 2013 FLAC-OTHER", True),
        ("Fictional Band - Invented Album 2013 WEB FLAC 16-bit 48 kHz-OTHER", False),
        (f"{MP3_NAME} 320-OTHER", False),
        ("Fictional.Band.Invented.Album.WEB.MP3.2013-OTHER", False),
        ("Fictional Band - Invented Album 2013 CD FLAC 16-bit 44.1 kHz-OTHER", False),
    ],
)
def test_music_duplicates_leave_out_another_format_or_encoding(monkeypatch: pytest.MonkeyPatch, name: str, kept: bool) -> None:
    dupes, _ = _duplicates(monkeypatch, _music_meta([_track(tags=TAGGED)]), [_published(name)], [])

    assert bool(dupes) is kept


@pytest.mark.parametrize(
    ("track", "name", "kept"),
    [
        (_mp3_track(), f"{MP3_NAME} 320-OTHER", True),
        (_mp3_track(), f"{MP3_NAME} V0-OTHER", False),
        (_mp3_track(), f"{MP3_NAME} 192-OTHER", False),
        (_mp3_track(bitrate_mode="VBR", encoder_settings="-V 0"), f"{MP3_NAME} V2-OTHER", False),
        # A plain VBR means the preset is unknown, on either side.
        (_mp3_track(bitrate_mode="VBR"), f"{MP3_NAME} V0-OTHER", True),
        (_mp3_track(bitrate_mode="VBR", encoder_settings="-V 0"), f"{MP3_NAME} VBR-OTHER", True),
        # A title ending in a number or a version states no bitrate.
        (_mp3_track(), "Fictional_Band-Route_128-WEB-MP3-2013-OTHER", True),
        (_mp3_track(), "Fictional_Band-Album_V2-WEB-MP3-2013-OTHER", True),
    ],
)
def test_music_duplicates_compare_the_lossy_encoding(monkeypatch: pytest.MonkeyPatch, track: dict[str, Any], name: str, kept: bool) -> None:
    dupes, _ = _duplicates(monkeypatch, _music_meta([track]), [], [_published(name)])

    assert bool(dupes) is kept


@pytest.mark.parametrize(
    ("files", "path", "size", "kept"),
    [
        # What the core measures is the tracks alone: the torrent also takes the cover and the scans.
        ({"01 Opening.mp3": 1000, "cover.jpg": 200, "Scans/back.jpg": 34}, "", 1234, True),
        ({"01 Opening.mp3": 1234}, "01 Opening.mp3", 1234, True),
        # An unknown size is not an equal one.
        ({}, None, 0, False),
    ],
)
def test_music_duplicates_keep_equal_bytes_under_another_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, int], path: str | None, size: int, kept: bool
) -> None:
    for name, length in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"\0" * length)
    release = _published(f"{MP3_NAME} V0-OTHER", size=size)
    meta = _music_meta([_mp3_track()], path=None if path is None else str(tmp_path / path), source_size=1000)

    dupes, _ = _duplicates(monkeypatch, meta, [], [release])

    assert bool(dupes) is kept


def test_music_duplicates_read_a_manual_name(monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _music_meta([_track()], manual_name=f"{MP3_NAME} 320-MINE")
    dupes, _ = _duplicates(monkeypatch, meta, [], [_published(f"{MP3_NAME} V0-OTHER"), _published(f"{FLAC_NAME}-OTHER", 2)])

    assert dupes == []


def test_the_dupe_filter_keeps_only_the_same_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    published = [_published(f"{MP3_NAME} 320-OTHER", 1), _published(f"{FLAC_NAME}-OTHER", 2)]
    meta = _music_meta([_track(tags=TAGGED)], uuid="Fictional Band - Invented Album", filelist=["01.flac"])

    dupes, _ = _duplicates(monkeypatch, meta, published, [])
    filtered = asyncio.run(DupeChecker(CONFIG).filter_dupes(dupes, meta, "VULTU"))

    assert [dupe["name"] for dupe in filtered] == [f"{FLAC_NAME}-OTHER"]


def test_music_search_keeps_retries_exact_files_type_and_join_together(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three branches meet in one loop: retry and file comparison, two searches joined, and the type the slots read."""
    local = tmp_path / "01 Faixa.flac"
    local.write_bytes(b"x" * 10)
    published = {
        "id": 9,
        "name": f"{FLAC_NAME}-GRP",
        "size": 5000,
        "url": "https://vultu.org/torrents/9",
        "source": "WEB-DL",
        "files": [{"path": "Album/01 Faixa.flac", "size": 10}, {"path": "Album/capa.jpg", "size": 3}, {"path": "Album/02 Faixa.flac", "size": 20}],
    }
    pending = {**published, "id": None, "url": None}
    answers = [
        lambda: _rate_limited("30"),
        lambda: httpx.Response(200, json={"releases": [published], "next": None}),
        lambda: httpx.Response(200, json={"releases": [published, pending], "next": None}),
    ]
    requests = _mock_client(monkeypatch, lambda _request: answers.pop(0)())
    delays = _record_sleeps(monkeypatch)

    dupes = asyncio.run(Vultu(CONFIG).search_existing(_music_meta([_track(tags=TAGGED)], filelist=[str(local)])))

    assert delays == [31]
    assert [dict(request.url.params) for request in requests] == [{"work": GROUP_WORK}, {"work": GROUP_WORK}, {"name": "Fictional Band Invented Album"}]
    assert [dupe["id"] for dupe in dupes] == [9, None]
    assert (dupes[0]["files"], dupes[0]["file_count"], dupes[0]["type"]) == (["01 Faixa.flac"], 0, "WEB-DL")


def test_music_sends_the_spectrograms_and_no_mediainfo(tmp_path: Path) -> None:
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    (tmp_path / "tmp" / "abc" / "MEDIAINFO_CLEANPATH.txt").write_text("General\nFormat : FLAC\n", encoding="utf-8")
    # The site refuses the whole upload for one image on a host outside its list.
    refused = [{"raw_url": "https://img.example/0.png"}, {"raw_url": "https://notibb.co/0.png"}]
    spectrograms = refused + [{"raw_url": f"https://i.ibb.co/{index}.png"} for index in range(12)]
    meta = _music_meta(base_dir=str(tmp_path), uuid="abc", spectrograms_images=spectrograms, image_list=[{"raw_url": "https://img.example/cover.png"}])

    data = asyncio.run(Vultu(CONFIG).get_data(meta, GROUP_WORK))

    assert data["screenshots"] == [f"https://i.ibb.co/{index}.png" for index in range(6)]
    assert "mediainfo" not in data
    assert data["anime"] == "false"
    assert "screenshots" not in asyncio.run(Vultu(CONFIG).get_data(_music_meta(), GROUP_WORK))


def test_music_preview_shows_the_album_and_defers_no_mediainfo() -> None:
    fields = _preview_fields(_music_meta([_track(tags=TAGGED)]))

    assert fields["work"].value == GROUP_WORK
    assert "mediainfo" not in fields
    assert "tonemapped" not in fields
    assert "screenshots" in fields
    assert fields["notes"].kind == "deferred"


def test_music_upload_posts_the_album_and_the_notes_of_the_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = _music_meta(
        [_track(tags=TAGGED)],
        base_dir=str(tmp_path),
        uuid="abc",
        tag="-GRP",
        spectrograms_images=[{"raw_url": "https://i.ibb.co/1.png"}],
        description_inline="Notas de música, com acentuação",
    )
    tracker, meta, requests = _upload_ready(tmp_path, monkeypatch, lambda _request: _uploaded(), meta)

    assert asyncio.run(tracker.upload(meta)) is True

    assert _form_field(requests[0], "work") == GROUP_WORK
    assert _form_field(requests[0], "name") == f"{FLAC_NAME}-GRP"
    assert b"https://i.ibb.co/1.png" in requests[0].content
    assert b'name="mediainfo"' not in requests[0].content
    assert (_form_field(requests[0], "notes"), _form_field(requests[0], "notes_format")) == ("Notas de música, com acentuação", "bbcode")


def _site_release(name: str, source: str | None = "WEB-DL", **values: Any) -> dict[str, Any]:
    return {"id": 9, "name": name, "size": 5000, "files": [], "url": "https://vultu.org/torrents/9", "source": source, **values}


def _encode_meta(**values: Any) -> Meta:
    defaults: dict[str, Any] = {
        "category": "MOVIE",
        "tmdb": 603,
        "name": "Fictional Film 2021 1080p BluRay DD 5.1 x264-GRP",
        "type": "ENCODE",
        "resolution": "1080p",
        "video_encode": "x264",
        "tag": "-GRP",
        "source_size": 4000,
    }
    return Meta(**{**defaults, **values})


def _episode_meta(**values: Any) -> Meta:
    defaults: dict[str, Any] = {
        "category": "TV",
        "tmdb": 12,
        "name": "Fictional Show S01E02 1080p WEB-DL DD+ 5.1 H.264-GRP",
        "type": "WEBDL",
        "resolution": "1080p",
        "video_encode": "H.264",
        "tag": "-GRP",
        "season": "S01",
        "episode": "E02",
        "source_size": 4000,
    }
    return Meta(**{**defaults, **values})


PACK = {"name": "Fictional Show S01 1080p WEB-DL DD+ 5.1 H.264-GRP", "episode": "", "tv_pack": 1}


@pytest.mark.parametrize(
    ("meta", "release", "expected"),
    [
        # The site says BluRay for an encode and for a full disc: the module tells them apart.
        (lambda: _encode_meta(), _site_release("Fictional.Film.2021.1080p.BluRay.x264-OTHER", "BluRay"), Verdict.REVIEW),
        (lambda: _encode_meta(), _site_release("Fictional Film 2021 1080p Blu-ray AVC DTS-HD MA 5.1-OTHER", "BluRay"), Verdict.ALLOW),
        (lambda: _encode_meta(), _site_release("Fictional.Film.2021.1080p.BluRay.x264-OTHER", "BluRay", id=None, url=None, pending=True), Verdict.REVIEW),
        # The core leaves 3D out of the name, so it comes from the upload.
        (lambda: _encode_meta(three_d="3D"), _site_release("Fictional.Film.2021.3D.1080p.BluRay.x264-OTHER", "BluRay"), Verdict.REVIEW),
        (lambda: _encode_meta(three_d="3D"), _site_release("Fictional.Film.2021.1080p.BluRay.x264-OTHER", "BluRay"), Verdict.ALLOW),
        # The core calls these an encode, and the site files them as DVDRip and HDTV.
        (lambda: _encode_meta(source="NTSC", resolution="480p"), _site_release("Fictional.Film.2021.480p.DVDRip.x264-OTHER", "DVDRip"), Verdict.REVIEW),
        (lambda: _encode_meta(source="HDTV", resolution="720p"), _site_release("Fictional.Film.2021.720p.HDTV.x264-OTHER", "HDTV"), Verdict.REVIEW),
        # A season pack competes with another pack, not with the episodes; an episode only with itself.
        (lambda: _episode_meta(**PACK), _site_release("Fictional.Show.S01E02.1080p.WEB-DL.H.264-OTHER"), Verdict.ALLOW),
        (lambda: _episode_meta(**PACK), _site_release("Fictional.Show.S01.1080p.WEB-DL.H.264-OTHER"), Verdict.REVIEW),
        (lambda: _episode_meta(), _site_release("Fictional.Show.S01E02.1080p.WEB-DL.H.264-OTHER"), Verdict.REVIEW),
        (lambda: _episode_meta(), _site_release("Fictional.Show.S01E03.1080p.WEB-DL.H.264-OTHER"), Verdict.ALLOW),
    ],
)
def test_the_slot_rules_read_what_the_search_returns(monkeypatch: pytest.MonkeyPatch, meta: Any, release: dict[str, Any], expected: Verdict) -> None:
    upload = meta()
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"releases": [release], "next": None}))
    dupes = asyncio.run(Vultu(CONFIG).search_existing(upload))

    decision = asyncio.run(evaluate_slots(cast(list[Any], dupes), upload, "VULTU", CONFIG))

    assert decision is not None
    assert decision.verdict is expected
    assert decision.rules_url == "https://vultu.org/help/upload"
    if expected is Verdict.REVIEW:
        assert [conflict["name"] for conflict in decision.conflicts] == [release["name"]]


@pytest.mark.parametrize(
    ("values", "release", "answer", "expected"),
    [
        # A season pack on the site asks before the episode is skipped.
        ({}, "Fictional.Show.S01.1080p.WEB-DL.DDP5.1.H.265-OTHER", True, (False, 1)),
        ({}, "Fictional.Show.S01.1080p.WEB-DL.DDP5.1.H.265-OTHER", False, (True, 1)),
        # The core reads these as season packs too: an episode in anime form, and a pack of another type.
        ({}, "Fictional.Show.S01.-.05.1080p.WEB-DL.H.264-OTHER", True, (False, 1)),
        ({}, "Fictional.Show.S01EP05.1080p.WEB-DL.H.264-OTHER", True, (False, 1)),
        ({"type": "WEBRIP", "video_encode": "x264"}, "Fictional.Show.S01.1080p.HDTV.x264-OTHER", True, (False, 1)),
        # Unattended, the core keeps its basic check.
        ({"unattended": True}, "Fictional.Show.S01.1080p.WEB-DL.DDP5.1.H.265-OTHER", True, (True, 0)),
    ],
)
def test_a_season_pack_on_the_site_never_skips_an_episode_in_silence(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, Any], release: str, answer: bool, expected: tuple[bool, int]
) -> None:
    """Run the core's real filter and prompt: whether the upload is skipped, and how many questions it took."""
    meta = _episode_meta(uuid="x", path="x", **values)
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"releases": [_site_release(release)], "next": None}))
    prompts: list[str] = []

    def ask(question: str, **_kwargs: Any) -> bool:
        prompts.append(question)
        return answer

    monkeypatch.setattr("src.uphelper.cli_ui.ask_yes_no", ask)
    tracker = Vultu(CONFIG)

    async def review() -> bool:
        dupes = await tracker.search_existing(meta)
        decision = await evaluate_slots(cast(list[Any], dupes), meta, "VULTU", CONFIG)
        filtered = await DupeChecker(CONFIG).filter_dupes(dupes, meta, "VULTU")
        helper = UploadHelper(CONFIG)
        helper.tracker_class_map = {"VULTU": lambda **_kwargs: tracker}
        return (await helper.dupe_check(cast(list[Any], filtered), meta, "VULTU", decision))[0]

    assert (asyncio.run(review()), len(prompts)) == expected


REQUESTS = {
    "requests": [
        {"id": 57, "title": "Pedido de exemplo em 2160p", "bounty": 4500, "status": "open", "url": "https://vultu.org/pedidos/57"},
        {"id": 58, "title": "Outro [/pedido]", "bounty": 100, "status": "open", "url": "https://vultu.org/pedidos/58"},
    ],
    "next": None,
}


def _logged(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []
    monkeypatch.setattr(vultu_module.logger, "info", lambda message, **_kwargs: messages.append(str(message)))
    return messages


def test_requests_asks_for_the_open_requests_of_the_work(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = _mock_client(monkeypatch, lambda _request: httpx.Response(200, json=REQUESTS))
    messages = _logged(monkeypatch)

    results = asyncio.run(Vultu(CONFIG).get_requests(_encode_meta()))

    assert requests[0].url.path == "/api/v1/requests"
    assert dict(requests[0].url.params) == {"work": "tmdb:movie:603"}
    assert requests[0].headers["Authorization"] == "Bearer test-token"
    assert results[0] == {"Name": "Pedido de exemplo em 2160p", "Reward": "4500", "Link": "https://vultu.org/pedidos/57"}
    # A title with markup in it does not break the message.
    plain = Text.from_markup(messages[0]).plain
    assert "Outro [/pedido]" in plain
    assert "4500 de ouro" in plain


@pytest.mark.parametrize(("season", "kept"), [("S01", [57, 59]), ("S02", [58, 59]), ("", [57, 58, 59])])
def test_requests_of_another_season_are_left_out(monkeypatch: pytest.MonkeyPatch, season: str, kept: list[int]) -> None:
    listed = {
        "requests": [
            {"id": 57, "title": "Temporada 1", "bounty": 10, "season": 1, "url": "https://vultu.org/pedidos/57"},
            {"id": 58, "title": "Temporada 2", "bounty": 10, "season": 2, "url": "https://vultu.org/pedidos/58"},
            {"id": 59, "title": "Sem temporada", "bounty": 10, "season": None, "url": "https://vultu.org/pedidos/59"},
        ],
        "next": None,
    }
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json=listed))

    results = asyncio.run(Vultu(CONFIG).get_requests(_episode_meta(season=season)))

    assert [result["Link"] for result in results] == [f"https://vultu.org/pedidos/{number}" for number in kept]


@pytest.mark.parametrize(("meta", "asked"), [(lambda: _encode_meta(), 1), (lambda: Meta(category="GAME"), 0)], ids=["no-match", "no-work"])
def test_requests_without_a_match_say_nothing(monkeypatch: pytest.MonkeyPatch, meta: Any, asked: int) -> None:
    requests = _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"requests": [], "next": None}))
    messages = _logged(monkeypatch)

    assert asyncio.run(Vultu(CONFIG).get_requests(meta())) == []
    assert (len(requests), messages) == (asked, [])


def test_requests_keep_no_control_character_from_a_title(monkeypatch: pytest.MonkeyPatch) -> None:
    title = "Pedido\x1b]52;c;aGk=\x1b\\\x07\nNome: falso\x9b31m"
    _mock_client(monkeypatch, lambda _request: httpx.Response(200, json={"requests": [{"title": title, "bounty": 1, "url": "https://vultu.org/pedidos/1"}]}))
    messages = _logged(monkeypatch)

    results = asyncio.run(Vultu(CONFIG).get_requests(_encode_meta()))

    for text in (results[0]["Name"], messages[0].partition("Nome:[/bold green]")[2].partition("\n")[0]):
        assert not any(ord(character) < 32 or 127 <= ord(character) < 160 for character in text)


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("down", request=request)


@pytest.mark.parametrize(
    ("handler", "values"),
    [
        (lambda _request: httpx.Response(401, json={"detail": "Token inv\u00e1lido.", "code": "api.unauthorized"}), {}),
        (lambda _request: httpx.Response(200, text="<html>not json</html>"), {}),
        (_unreachable, {}),
        (lambda _request: httpx.Response(200, json={"requests": ["x"]}), {}),
        # The IMDb translation raises on its own, before the requests are asked for.
        (lambda _request: httpx.Response(500, json={"detail": "Fora do ar."}), {"tmdb": None, "imdb_tt": "tt0000002"}),
    ],
    ids=["refused", "not-json", "unreachable", "item-not-object", "work-lookup"],
)
def test_requests_failure_does_not_stop_the_upload_flow(monkeypatch: pytest.MonkeyPatch, handler: Any, values: dict[str, Any]) -> None:
    _mock_client(monkeypatch, handler)

    assert asyncio.run(Vultu(CONFIG).get_requests(_encode_meta(**values))) == []


def test_requests_refusal_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_client(monkeypatch, lambda _request: httpx.Response(401, json={"detail": "Token inv\u00e1lido.", "code": "api.unauthorized"}))
    messages = _logged(monkeypatch)

    asyncio.run(Vultu(CONFIG).get_requests(_encode_meta()))

    assert "Token inv\u00e1lido." in messages[0]


def _notes_meta(tmp_path: Path, **values: Any) -> Meta:
    (tmp_path / "tmp" / "abc").mkdir(parents=True, exist_ok=True)
    return Meta(category="MOVIE", base_dir=str(tmp_path), uuid="abc", name="Fictional Film 2001", **values)


def _notes_of(meta: Meta) -> str:
    """The notes after the real description step, as upload.py runs it before the upload."""

    async def build() -> str:
        await gen_desc(meta, cast(Any, None), cast(Any, None))
        return await Vultu(CONFIG).get_notes(meta)

    return asyncio.run(build())


IMPORTED = "[b]Imported from another tracker[/b]"
BOTH = "Inline\n\nFrom the file"


@pytest.mark.parametrize(
    ("values", "draft", "expected"),
    [
        # The notes are what the user wrote, in any of the three forms; the file loses its line ending.
        ({"file": "[b]Encode[/b] notes\r\n"}, None, "[b]Encode[/b] notes"),
        ({"description_inline": "[s]Inline[/s] notes"}, None, "[s]Inline[/s] notes"),
        ({"description_inline": "Inline", "file": "From the file"}, None, BOTH),
        # The imported description only goes when the user saw it, and never over the user's own notes.
        ({"description": IMPORTED}, None, IMPORTED),
        ({"description": IMPORTED, "unattended": True}, None, ""),
        ({"description_inline": "Mine", "unattended": True}, None, "Mine"),
        ({"description": IMPORTED, "description_inline": "Mine"}, None, "Mine"),
        # The draft is the base description of every tracker, seeded by an import or saved in the panel.
        ({"description_inline": "Inline", "file": "From the file"}, (seed_review, "The draft"), "The draft"),
        ({"description_inline": "Inline", "file": "From the file"}, (save_review, "The draft"), "The draft"),
        ({}, (save_review, "The draft"), "The draft"),
        ({"description": IMPORTED}, (seed_review, IMPORTED), IMPORTED),
        # Only "" clears them: an import seeds any text it gets, so blank text is not a decision of the user.
        ({"description_inline": "Inline", "file": "From the file"}, (save_review, ""), ""),
        ({"description_inline": "Inline", "file": "From the file"}, (seed_review, " \r\n"), BOTH),
        ({"description_inline": "Inline", "file": "From the file"}, (save_review, None), BOTH),
        # A template is the user's own text, and goes before the others as in the core.
        ({"template": "Mine", "unattended": True}, None, "Mine"),
        ({"template": "Mine", "description_inline": "Inline", "description": IMPORTED}, None, "Mine"),
        # The NFO goes in its own field, so it leaves the draft, and a draft of only the NFO decides nothing.
        ({"description_nfo_content": "Scene art"}, (save_review, "[code]Scene art[/code]\nEncode notes"), "Encode notes"),
        ({"description_nfo_content": "Scene art", "description_inline": "Inline"}, (save_review, "Scene art\n"), "Inline"),
    ],
)
def test_the_notes_follow_the_description_the_user_gave(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, values: dict[str, Any], draft: tuple[Any, str | None] | None, expected: str
) -> None:
    values = dict(values)
    if "file" in values:
        description = tmp_path / "notes.txt"
        description.write_text(values.pop("file"), encoding="utf-8")
        values["description_file"] = str(description)
    if "template" in values:
        (tmp_path / "data" / "templates").mkdir(parents=True)
        (tmp_path / "data" / "templates" / "mine.txt").write_text(values.pop("template"), encoding="utf-8")
        values["description_template"] = "mine"
    meta = _notes_meta(tmp_path, **values)
    if draft:
        write, text = draft
        write(tmp_path / "tmp" / "abc", "The draft" if text is None else text)
        if text is None:
            discard_review(tmp_path / "tmp" / "abc")

    assert _notes_of(meta) == expected
    assert ("The description draft was emptied" in caplog.text) is (draft == (save_review, ""))
    if values.get("unattended") and values.get("description"):
        assert "imported description is not sent" in caplog.text


@pytest.mark.parametrize("flag", ["nfo", "auto_nfo", "bhd_nfo"])
def test_nfo_stays_out_of_the_notes(tmp_path: Path, flag: str) -> None:
    # --nfo reads the release folder; the scene and FraMeSToR forms read the copy in tmp/.
    folder = tmp_path / "release" if flag == "nfo" else tmp_path / "tmp" / "abc"
    folder.mkdir(parents=True, exist_ok=True)
    # Most NFOs begin or end in blank lines, which the core keeps inside the tags.
    (folder / "release.nfo").write_text("\n  Scene art\n\n", encoding="utf-8")
    meta = _notes_meta(tmp_path, path=str(tmp_path / "release"), **{"nfo": True, flag: True})

    assert _notes_of(meta) == ""
    assert meta.description_nfo_content.strip() == "Scene art"


def test_a_draft_saved_during_the_upload_is_sent(tmp_path: Path) -> None:
    meta = _notes_meta(tmp_path, description_inline="Inline")
    assert _notes_of(meta) == "Inline"

    # The panel saves while the upload runs, after the description was generated.
    save_review(tmp_path / "tmp" / "abc", "The draft")

    assert asyncio.run(Vultu(CONFIG).get_notes(meta)) == "The draft"


def test_a_draft_kept_only_in_the_meta_keeps_the_notes(tmp_path: Path) -> None:
    meta = _notes_meta(
        tmp_path, description_inline="Inline", description_file_content="From the file", description_link_content="From the link", description_override="The draft"
    )

    assert asyncio.run(Vultu(CONFIG).get_notes(meta)) == BOTH


@pytest.mark.parametrize(("answer", "expected"), [("", "Imported from another tracker"), ("d", "")], ids=["kept", "discarded"])
def test_the_review_of_an_imported_description_decides_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, expected: str) -> None:
    """tmp/ is reused: the next run, attended or not, sends what the user kept when it was shown."""
    monkeypatch.setenv("UA_WEBUI_ACTIVE", "1")
    monkeypatch.setattr("src.get_tracker_data.cli_ui.ask_string", lambda _prompt: answer)
    candidate = Meta({"description": "Imported from another tracker", "description_provenance": {"source": "AITHER"}})
    first_run = _notes_meta(tmp_path, unattended=False)
    manager = TrackerDataManager(CONFIG)
    asyncio.run(manager._review_explicit_tracker_description(first_run, "AITHER", candidate))
    asyncio.run(manager._apply_explicit_tracker_candidate(first_run, "AITHER", candidate))

    assert _notes_of(first_run) == expected
    if expected:
        assert load_review(tmp_path / "tmp" / "abc")["content"] == expected
        assert _notes_of(_notes_meta(tmp_path, description_inline="Inline", unattended=True)) == expected


def test_notes_carry_no_signature(tmp_path: Path) -> None:
    config = {"DEFAULT": {"custom_signature": "Signature", "custom_description_header": "Header"}, "TRACKERS": CONFIG["TRACKERS"]}
    meta = _notes_meta(tmp_path, description_inline="Mine", ua_signature="Created by Upload Assistant")

    assert asyncio.run(Vultu(config).get_notes(meta)) == "Mine"


NOTES = "[b]Notas de codificação[/b]\nÁudio em português, sem compressão"


def _notes_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: Any = None, **values: Any) -> tuple[Vultu, Meta, list[httpx.Request]]:
    """An upload that went through the real description step, as upload.py runs it."""
    tracker, meta, requests = _upload_ready(tmp_path, monkeypatch, handler or (lambda _request: _uploaded()))
    for key, value in values.items():
        setattr(meta, key, value)
    asyncio.run(gen_desc(meta, cast(Any, None), cast(Any, None)))
    return tracker, meta, requests


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"description_inline": NOTES}, (NOTES, "bbcode")),
        ({"description": NOTES}, (NOTES, "bbcode")),
        ({}, (None, None)),
        ({"description": NOTES, "unattended": True}, (None, None)),
    ],
    ids=["notes", "attended-import", "nothing", "unattended-import"],
)
def test_upload_posts_the_notes_for_the_site_to_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, values: dict[str, Any], expected: tuple[str | None, str | None]
) -> None:
    tracker, meta, requests = _notes_upload(tmp_path, monkeypatch, **values)

    assert asyncio.run(tracker.upload(meta)) is True

    assert (_form_field(requests[0], "notes"), _form_field(requests[0], "notes_format")) == expected


def test_a_repeated_upload_sends_the_notes_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [lambda: _rate_limited("30"), _uploaded]
    tracker, meta, requests = _notes_upload(tmp_path, monkeypatch, lambda _request: answers.pop(0)(), description_inline=NOTES)
    _record_sleeps(monkeypatch)

    assert asyncio.run(tracker.upload(meta)) is True

    assert [_form_field(request, "notes") for request in requests] == [NOTES, NOTES]


@pytest.mark.parametrize(
    ("draft", "note"),
    [
        (None, "Read from your description at upload time"),
        ((seed_review, "The draft"), "Read from the description draft at upload time"),
        ((save_review, "The draft"), "Read from the description draft at upload time"),
        ((seed_review, " \r\n"), "Read from your description at upload time"),
        ((save_review, ""), "Not sent: the description draft was emptied"),
        ((save_review, None), "Read from your description at upload time"),
    ],
)
def test_preview_defers_the_notes_without_reading_them(tmp_path: Path, draft: tuple[Any, str | None] | None, note: str) -> None:
    meta = _notes_meta(tmp_path, tmdb=1, description_inline="[b]Mine[/b]")
    if draft:
        write, text = draft
        write(tmp_path / "tmp" / "abc", "The draft" if text is None else text)
        if text is None:
            discard_review(tmp_path / "tmp" / "abc")

    fields = _preview_fields(meta)

    assert (fields["notes"].kind, fields["notes"].value, fields["notes"].note) == ("deferred", None, note)
    assert "notes_format" not in fields


def test_music_notes_leave_the_generated_track_list_out(tmp_path: Path) -> None:
    """The description generator writes one for other trackers; the notes never call it."""
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    meta = _music_meta([_track(tags=TAGGED, title="Generated Track Title")], base_dir=str(tmp_path), uuid="abc")
    assert "Generated Track Title" in asyncio.run(DescriptionBuilder("VULTU", CONFIG).general_description_generator(meta))

    asyncio.run(gen_desc(meta, cast(Any, None), cast(Any, None)))

    assert "notes" not in asyncio.run(Vultu(CONFIG).get_data(meta, GROUP_WORK))


def test_the_description_panel_opens_with_the_base_description(tmp_path: Path) -> None:
    """Saving the panel unchanged keeps what it opened with: the base description, not the generated sections."""
    (tmp_path / "tmp" / "abc").mkdir(parents=True)
    meta = _music_meta([_track(tags=TAGGED, title="Generated Track Title")], base_dir=str(tmp_path), uuid="abc", description_inline="Mine")
    asyncio.run(gen_desc(meta, cast(Any, None), cast(Any, None)))

    opened, _version = description_draft(meta.to_dict(), tmp_path / "tmp" / "abc")
    save_review(tmp_path / "tmp" / "abc", opened)

    assert asyncio.run(Vultu(CONFIG).get_data(meta, GROUP_WORK))["notes"] == "Mine"
