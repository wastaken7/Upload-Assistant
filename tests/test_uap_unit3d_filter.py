import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from torf import Torrent

from src.get_tracker_data import TrackerDataManager
from src.meta import Meta
from src.trackers.common import Common, reset_unit3d_info_hash_cache
from src.trackers.UNIT3D import UNIT3D, ParamsList

BASE_URL = "https://unit3d.example"
DETAIL_URL = f"{BASE_URL}/api/torrents/"
SEARCH_URL = f"{DETAIL_URL}filter"
SOURCE_HASH = "a1b2c3d4e5" * 4
TITLE = "Fictional Observatory"
CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"AITHER": {"api_key": "test-key"}, "BLU": {"api_key": "blu-key"}}}


def mock_http(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]) -> None:
    client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return client(transport=transport, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


@pytest.fixture(autouse=True)
def _reset_info_hash_cache() -> Iterator[None]:
    reset_unit3d_info_hash_cache()
    yield
    reset_unit3d_info_hash_cache()


@pytest.mark.parametrize("probe", ["match", "empty", "ignored", "hidden", "invalid JSON", 400, 404, 405, 422, 429, 500])
def test_known_hash_metadata_lookup(monkeypatch: pytest.MonkeyPatch, probe: str | int) -> None:
    calls: list[httpx.Request] = []
    fallback = {"tmdb_id": 100, "name": TITLE}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        params = request.url.params
        if "file_name" in params:
            return httpx.Response(200, json={"data": [{"attributes": fallback}]})
        if isinstance(probe, int):
            return httpx.Response(probe)
        if probe == "invalid JSON":
            return httpx.Response(200, text="unsupported filter")
        if probe == "empty":
            return httpx.Response(200, json={"data": []})
        attributes = {"tmdb_id": 200, "name": TITLE}
        if probe != "hidden":
            attributes["info_hash"] = SOURCE_HASH.upper() if probe == "match" else "f" * 40
        return httpx.Response(200, json={"data": [{"attributes": attributes}]})

    mock_http(monkeypatch, handler)
    common = Common(CONFIG)
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", prompt)
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH.upper()
    result = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))

    assert calls[0].url.params == httpx.QueryParams({"api_token": "test-key", "info_hash": SOURCE_HASH, "perPage": 1})  # noqa: S101
    if probe == "match":
        assert len(calls) == 1 and result[0] == 200 and result[6] == SOURCE_HASH.upper()  # noqa: S101
        prompt.assert_awaited_once()
    else:
        assert len(calls) == 2 and result[0] == 100  # noqa: S101
        assert calls[1].url.params == httpx.QueryParams({"api_token": "test-key", "file_name": f"{TITLE}.mkv"})  # noqa: S101
        prompt.assert_awaited_once()


@pytest.mark.parametrize("probe", ["ignored", "hidden", 400, 404, 405, 422, 501])
def test_unsupported_info_hash_cached_per_tracker(monkeypatch: pytest.MonkeyPatch, probe: str | int) -> None:
    calls: list[httpx.Request] = []
    fallback = {"tmdb_id": 100, "name": TITLE}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "file_name" in request.url.params:
            return httpx.Response(200, json={"data": [{"attributes": fallback}]})
        if isinstance(probe, int):
            return httpx.Response(probe)
        attributes: dict[str, Any] = {"tmdb_id": 200, "name": TITLE}
        if probe == "ignored":
            attributes["info_hash"] = "f" * 40
        return httpx.Response(200, json={"data": [{"attributes": attributes}]})

    mock_http(monkeypatch, handler)
    common = Common(CONFIG)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH

    first = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 2 and first[0] == 100  # noqa: S101
    assert "info_hash" in calls[0].url.params and "file_name" in calls[1].url.params  # noqa: S101

    calls.clear()
    second = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 1 and second[0] == 100  # noqa: S101
    assert calls[0].url.params == httpx.QueryParams({"api_token": "test-key", "file_name": f"{TITLE}.mkv"})  # noqa: S101

    calls.clear()
    other_tracker = asyncio.run(common.unit3d_torrent_info("BLU", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 2 and other_tracker[0] == 100  # noqa: S101
    assert "info_hash" in calls[0].url.params and "file_name" in calls[1].url.params  # noqa: S101

    reset_unit3d_info_hash_cache()
    calls.clear()
    third = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 2 and third[0] == 100  # noqa: S101
    assert "info_hash" in calls[0].url.params and "file_name" in calls[1].url.params  # noqa: S101


@pytest.mark.parametrize("probe", ["empty", "invalid JSON", 429, 500])
def test_transient_info_hash_probe_not_cached(monkeypatch: pytest.MonkeyPatch, probe: str | int) -> None:
    calls: list[httpx.Request] = []
    fallback = {"tmdb_id": 100, "name": TITLE}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "file_name" in request.url.params:
            return httpx.Response(200, json={"data": [{"attributes": fallback}]})
        if isinstance(probe, int):
            return httpx.Response(probe)
        if probe == "invalid JSON":
            return httpx.Response(200, text="temporary gateway error")
        return httpx.Response(200, json={"data": []})

    mock_http(monkeypatch, handler)
    common = Common(CONFIG)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH

    first = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 2 and first[0] == 100  # noqa: S101

    calls.clear()
    second = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 2 and second[0] == 100  # noqa: S101
    assert "info_hash" in calls[0].url.params and "file_name" in calls[1].url.params  # noqa: S101


@pytest.mark.parametrize("status_code", [401, 403])
@pytest.mark.parametrize("body", [{"message": "Unauthenticated."}, None])
def test_info_hash_probe_auth_error_aborts_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
    body: dict[str, str] | None,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if body is None:
            return httpx.Response(status_code)
        return httpx.Response(status_code, json=body)

    mock_http(monkeypatch, handler)
    observe = Mock()
    monkeypatch.setattr("src.trackers.common.observe_tracker_response", observe)
    common = Common(CONFIG)
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", prompt)
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH

    result = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))

    assert len(calls) == 1 and result[0] is None  # noqa: S101
    assert "info_hash" in calls[0].url.params  # noqa: S101
    prompt.assert_not_awaited()
    observe.assert_not_called()

    calls.clear()
    retry = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 1 and retry[0] is None  # noqa: S101
    assert "info_hash" in calls[0].url.params  # noqa: S101


def test_exact_hash_preserves_top_level_payload_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    top_level_meta = {"api_key": {"expires_at": "2027-01-01T00:00:00+00:00"}, "links": {"self": SEARCH_URL}}
    matched_row = {"id": "2", "attributes": {"tmdb_id": 200, "name": TITLE, "info_hash": SOURCE_HASH}}
    other_row = {"id": "1", "attributes": {"tmdb_id": 100, "name": TITLE, "info_hash": "f" * 40}}

    def handler(request: httpx.Request) -> httpx.Response:
        assert "info_hash" in request.url.params  # noqa: S101
        return httpx.Response(200, json={**top_level_meta, "data": [other_row, matched_row]})

    mock_http(monkeypatch, handler)
    observe = Mock()
    monkeypatch.setattr("src.trackers.common.observe_tracker_response", observe)
    common = Common(CONFIG)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH

    result = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))

    assert result[0] == 200  # noqa: S101
    observe.assert_called_once()
    observed_payload = observe.call_args.args[4]
    assert observed_payload == {**top_level_meta, "data": [matched_row]}  # noqa: S101


@pytest.mark.parametrize(
    ("meta_extra", "tracker", "expect_probe"),
    [
        ({"source_tracker": "AITHER"}, "AITHER", True),
        ({"source_tracker": "AITHER"}, "BLU", False),
        ({"source_tracker": "BLU"}, "BLUTOPIA", True),
        ({"torrent_comments": [{"hash": SOURCE_HASH, "comment": "https://aither.cc/torrents/42"}]}, "AITHER", True),
        ({"torrent_comments": [{"hash": SOURCE_HASH, "comment": "https://aither.cc/torrents/42"}]}, "BLU", False),
        ({"torrent_comments": [{"hash": SOURCE_HASH, "trackers": "https://aither.cc/announce/secret"}]}, "AITHER", True),
        ({"torrent_comments": [{"hash": SOURCE_HASH, "trackers": "https://aither.cc/announce/secret"}]}, "BLU", False),
        ({"torrent_comments": [{"hash": SOURCE_HASH, "comment": "https://www.imdb.com/title/tt1234567/"}]}, "BLU", True),
        ({"torrent_comments": [{"hash": "f" * 40, "comment": "https://aither.cc/torrents/42"}]}, "BLU", True),
    ],
)
def test_torrenthash_probe_respects_source_tracker(
    monkeypatch: pytest.MonkeyPatch,
    meta_extra: dict[str, Any],
    tracker: str,
    expect_probe: bool,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "info_hash" in request.url.params:
            return httpx.Response(200, json={"data": [{"attributes": {"tmdb_id": 200, "name": TITLE, "info_hash": SOURCE_HASH}}]})
        return httpx.Response(200, json={"data": [{"attributes": {"tmdb_id": 100, "name": TITLE}}]})

    mock_http(monkeypatch, handler)
    config = {
        "DEFAULT": {},
        "TRACKERS": {
            "AITHER": {"api_key": "test-key"},
            "BLU": {"api_key": "blu-key"},
            "BLUTOPIA": {"api_key": "blu-key"},
        },
    }
    common = Common(config)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta()
    meta["torrenthash"] = SOURCE_HASH
    for key, value in meta_extra.items():
        meta[key] = value

    result = asyncio.run(common.unit3d_torrent_info(tracker, DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))

    assert len(calls) == 1  # noqa: S101
    if expect_probe:
        assert "info_hash" in calls[0].url.params and result[0] == 200  # noqa: S101
    else:
        assert "file_name" in calls[0].url.params and "info_hash" not in calls[0].url.params and result[0] == 100  # noqa: S101


def test_torrenthash_probe_checks_reuse_torrent_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / f"{TITLE}.mkv"
    media.write_bytes(b"sample-video-bytes")
    torrent = Torrent(path=media, trackers=["https://aither.cc/announce/passkey"], private=True, source="Aither")
    torrent.generate()
    torrent_path = tmp_path / f"{torrent.infohash}.torrent"
    torrent.write(torrent_path)

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "info_hash" in request.url.params:
            return httpx.Response(200, json={"data": [{"attributes": {"tmdb_id": 200, "name": TITLE, "info_hash": torrent.infohash}}]})
        return httpx.Response(200, json={"data": [{"attributes": {"tmdb_id": 100, "name": TITLE}}]})

    mock_http(monkeypatch, handler)
    common = Common(CONFIG)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta(reuse_torrent_path=str(torrent_path))
    meta["torrenthash"] = torrent.infohash

    blu_result = asyncio.run(common.unit3d_torrent_info("BLU", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 1 and "file_name" in calls[0].url.params and blu_result[0] == 100  # noqa: S101

    calls.clear()
    aither_result = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, file_name=f"{TITLE}.mkv"))
    assert len(calls) == 1 and "info_hash" in calls[0].url.params and aither_result[0] == 200  # noqa: S101


def test_get_tracker_data_skips_foreign_torrenthash_probes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[tuple[str, httpx.QueryParams]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.host or "", request.url.params))
        if request.url.host == "blutopia.cc" and "info_hash" in request.url.params:
            return httpx.Response(200, json={"data": [{"attributes": {"tmdb_id": 300, "name": TITLE, "info_hash": SOURCE_HASH}}]})
        return httpx.Response(200, json={"data": []})

    mock_http(monkeypatch, handler)
    config: dict[str, Any] = {
        "DEFAULT": {"tracker_comment_only": False},
        "TRACKERS": {
            "AITHER": {"api_key": "aither-key", "useAPI": True},
            "BLUTOPIA": {"api_key": "blu-key", "useAPI": True},
        },
    }
    monkeypatch.setattr(Common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    manager = TrackerDataManager(config)
    meta = Meta(base_dir=str(tmp_path), category="MOVIE", unattended=True, tracker_description_mode="ids")
    meta["torrenthash"] = SOURCE_HASH
    meta.torrent_comments = [{"hash": SOURCE_HASH, "trackers": "https://blutopia.cc/announce/passkey"}]

    updated = asyncio.run(manager.get_tracker_data("", meta, search_term=f"{TITLE}.mkv", search_file_folder="file", cat="MOVIE"))

    assert updated.tmdb_id == 300 and updated.matched_tracker == "BLUTOPIA"  # noqa: S101
    aither_calls = [params for host, params in calls if host == "aither.cc"]
    blu_calls = [params for host, params in calls if host == "blutopia.cc"]
    assert len(aither_calls) == 1 and "file_name" in aither_calls[0] and "info_hash" not in aither_calls[0]  # noqa: S101
    assert len(blu_calls) == 1 and blu_calls[0].get("info_hash") == SOURCE_HASH  # noqa: S101


@pytest.mark.parametrize(("supplied_hash", "torrent_id"), [(None, None), ("bad hash", None), (SOURCE_HASH, 9)])
def test_legacy_metadata_search(monkeypatch: pytest.MonkeyPatch, supplied_hash: str | None, torrent_id: int | None) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        attributes = {"tmdb_id": 100, "name": TITLE}
        payload = {"attributes": attributes} if torrent_id else {"data": [{"attributes": attributes}]}
        return httpx.Response(200, json=payload)

    mock_http(monkeypatch, handler)
    common = Common(CONFIG)
    monkeypatch.setattr(common, "prompt_user_for_id_selection", AsyncMock(return_value=True))
    meta = Meta(ext_torrenthash=SOURCE_HASH)
    meta["torrenthash"] = supplied_hash
    result = asyncio.run(common.unit3d_torrent_info("AITHER", DETAIL_URL, SEARCH_URL, meta, id=torrent_id, file_name=None if torrent_id else f"{TITLE}.mkv"))

    assert len(calls) == 1 and result[0] == 100  # noqa: S101
    assert "info_hash" not in calls[0].url.params  # noqa: S101
    assert calls[0].url.path.endswith("/9" if torrent_id else "/filter")  # noqa: S101


class FilterTracker(UNIT3D):
    base_url = BASE_URL
    search_url = SEARCH_URL


class UnfilteredTypeTracker(FilterTracker):
    async def get_search_urls(self, meta: Meta, request_params: ParamsList) -> list[tuple[str, ParamsList, bool]]:
        return await super().get_search_urls(meta, [(key, value) for key, value in request_params if key != "types[]"])


@pytest.mark.parametrize("is_disc", [False, True])
@pytest.mark.parametrize("whole_title", [False, True])
def test_details_for_eligible_rows_only(monkeypatch: pytest.MonkeyPatch, is_disc: bool, whole_title: bool) -> None:
    tracker = FilterTracker(CONFIG, "AITHER")
    tracker.search_whole_title = whole_title
    tracker.pending_url = f"{DETAIL_URL}pending"
    monkeypatch.setattr(tracker, "_wants_torrent_details", Mock(return_value=True))
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    type_id = 1 if is_disc else 4
    label = "Full Disc" if is_disc else "WEB-DL"
    scan_key = "bd_info" if is_disc else "media_info"
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pending"):
            return httpx.Response(200, json={"data": [{"id": "pending", "name": TITLE, "tmdb_id": 100, "type": label}]})
        if request.url.path.endswith("/filter"):
            assert request.url.params.get_list("resolutions[]") == ([] if whole_title else ["3", "4"])  # noqa: S101
            entries = [
                {"resolution_id": 3, scan_key: "included"},
                {"resolution_id": 3, scan_key: ""},
                {"resolution_id": 4},
                {"resolution_id": 2},
            ]
            return httpx.Response(
                200,
                json={"data": [{"id": str(i), "attributes": {"name": TITLE, "type": label, "type_id": type_id, **entry}} for i, entry in enumerate(entries)]},
            )
        torrent_id = request.url.path.rsplit("/", 1)[1]
        fetched.append(torrent_id)
        return httpx.Response(200, json={"attributes": {scan_key: f"detail {torrent_id}"}})

    mock_http(monkeypatch, handler)
    meta = Meta(category="MOVIE", tmdb=100, is_disc="BDMV" if is_disc else "", type="DISC" if is_disc else "WEBDL", resolution="1080p")
    dupes = asyncio.run(tracker.search_existing(meta))

    assert fetched == (["1", "2", "3"] if whole_title else ["1", "2"])  # noqa: S101
    assert sleep.await_count == len(fetched) - 1  # noqa: S101
    assert all(call.args == (0.5,) for call in sleep.await_args_list)  # noqa: S101
    assert dupes[0][scan_key] == "included"  # noqa: S101
    assert dupes[1][scan_key] == "detail 1"  # noqa: S101
    if whole_title:
        assert [dupe["id"] for dupe in dupes] == ["0", "1", "2", "pending"]  # noqa: S101
        assert meta["AITHER_title_releases"][3][scan_key] == "detail 3"  # noqa: S101


@pytest.mark.parametrize("tracker_class", [FilterTracker, UnfilteredTypeTracker])
def test_detail_filter_respects_type_override(monkeypatch: pytest.MonkeyPatch, tracker_class: type[FilterTracker]) -> None:
    tracker = tracker_class(CONFIG, "AITHER")
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/filter"):
            assert request.url.params.get_list("types[]") == (["4"] if tracker_class is FilterTracker else [])  # noqa: S101
            return httpx.Response(200, json={"data": [{"id": "9", "attributes": {"name": TITLE, "type": "WEB-DL", "type_id": 10}}]})
        fetched.append(request.url.path)
        return httpx.Response(200, json={"attributes": {"media_info": "details"}})

    mock_http(monkeypatch, handler)
    asyncio.run(tracker.search_existing(Meta(category="MOVIE", tmdb=100, type="WEBDL", resolution="1080p")))

    assert fetched == (["/api/torrents/9"] if tracker_class is UnfilteredTypeTracker else [])  # noqa: S101
