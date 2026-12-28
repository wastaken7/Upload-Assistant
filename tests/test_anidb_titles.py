"""Offline dump bounds, cache policy and process coordination."""
# ruff: noqa: S101

import asyncio
import gzip
import json
import sys
import time
from pathlib import Path

import httpx
import pytest

from src import anidb_titles
from src.anidb_titles import anidb_id_for_mal, anidb_main_title, parse_anidb_main_titles
from src.metadata_cache import cache_for, set_run_disabled

XML = b'<animetitles><anime aid="3"><title type="main">Title</title></anime></animetitles>'
CONFIG = {"DEFAULT": {"metadata_cache_dir": "cache"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mal_result, anilist_result, expected",
    [
        ({"anidb": 3}, None, 3),
        ([{"anidb": 3}, {"anidb": 4}], None, 0),
        ({"anidb": None}, {"anidb": 4, "myanimelist": None}, 4),
        ({"anidb": None}, {"anidb": 4, "myanimelist": 123}, 4),
        ({"anidb": None}, {"anidb": 4, "myanimelist": 999}, 0),
        ({"anidb": None}, [{"anidb": 3}, {"anidb": 4}], 0),
    ],
)
async def test_anilist_fallback_only_for_missing_mal_mapping(tmp_path, mal_result, anilist_result, expected):
    requests = []

    def handler(request):
        source = request.url.params["source"]
        requests.append(source)
        return httpx.Response(200, json=mal_result if source == "myanimelist" else anilist_result)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for _ in range(2):
            assert await anidb_id_for_mal(123, tmp_path, anilist_id=456, client=client) == expected
    assert requests == (["myanimelist"] if anilist_result is None else ["myanimelist", "anilist"])


def test_late_dtd_and_entities_refused():
    with pytest.raises(ValueError, match="DTD"):
        parse_anidb_main_titles(b" " * 9000 + b'<!DOCTYPE animetitles [<!ENTITY name "unsafe">]>' + XML)
    with pytest.raises(ValueError, match="DTD"):
        parse_anidb_main_titles(b'<!DOCTYPE animetitles SYSTEM "https://invalid.test/external">' + XML)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        gzip.compress(XML)[:-4],
        b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"\xff" * 32,
        b"\x1f\x8b" + b"bad header",
        b"<xml>",
        b"not xml",
        b"<animetitles/>",
        b'<?xml version="1.0" encoding="nonexistent-charset"?>' + XML,
        b'<?xml version="1.0" encoding="UTF-8"?>' + XML.replace(b"Title", b"\xff"),
    ],
)
@pytest.mark.parametrize("stale", [False, True])
async def test_invalid_dump_preserves_stale_and_cools_down(tmp_path, data, stale):
    path = tmp_path / "cache/anidb/anime_titles_main.json"
    if stale:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"expires_at": 1, "titles": {"3": "Previous"}}))
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, content=data)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for _ in range(2):
            assert await anidb_main_title(3, tmp_path, CONFIG, client=client) == ("Previous" if stale else "")
        assert len(calls) == 1
        state = json.loads(path.with_suffix(".state").read_text())
        assert time.time() < state["retry_after"] <= time.time() + anidb_titles.ANIDB_FAILURE_COOLDOWN_SECONDS
        assert state["retry_after"] >= state["attempt"] + anidb_titles.ANIDB_FAILURE_COOLDOWN_SECONDS
        if stale:
            assert json.loads(path.read_text())["titles"] == {"3": "Previous"}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raw", "expanded", "deadline", "header"])
async def test_bounded_download_and_cooldown(tmp_path, monkeypatch, failure):
    calls = []

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            if failure == "deadline":
                await asyncio.sleep(0.1)
            if failure == "raw":
                yield b"x" * 65536
                pytest.fail("should stop consuming over-limit streams")
            yield gzip.compress(XML)

    def handler(request):
        calls.append(request.url)
        headers = {"Content-Length": "100000000"} if failure == "header" else {}
        return httpx.Response(200, stream=Source(), headers=headers)

    if failure == "raw":
        monkeypatch.setattr(anidb_titles, "_MAX_DOWNLOAD_BYTES", 100)
    if failure == "expanded":
        monkeypatch.setattr(anidb_titles, "_MAX_TITLES_XML_BYTES", 20)
    if failure == "deadline":
        monkeypatch.setattr(anidb_titles, "_DOWNLOAD_DEADLINE", 0.01)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for _ in range(2):
            assert not await anidb_main_title(3, tmp_path, CONFIG, client=client)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setting",
    [
        {"metadata_cache_enabled": False},
        {"metadata_cache_services": {"anidb": {"enabled": False}}},
        {"metadata_cache_services": {"anidb": {"anime_titles_ttl_hours": 0}}},
        {"metadata_cache_default_ttl_hours": 0},
    ],
)
async def test_disabled_cache_skips_daily_dump(tmp_path, setting):
    def handler(_request):
        pytest.fail("disabled cache must not fetch the dump")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert not await anidb_main_title(3, tmp_path, {"DEFAULT": setting}, client=client)
        set_run_disabled(True)
        try:
            assert not await anidb_main_title(3, tmp_path, CONFIG, client=client)
        finally:
            set_run_disabled(False)
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_normal_clear_discards_titles_but_keeps_download_interval(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, content=gzip.compress(XML))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await anidb_main_title(3, tmp_path, CONFIG, client=client) == "Title"
        await cache_for(tmp_path, CONFIG).clear()
        assert not await anidb_main_title(3, tmp_path, CONFIG, client=client)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_read_only_fallback_and_temp_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "cache/anidb/anime_titles_main.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"expires_at": 0, "titles": {"3": "Previous"}}))

    def fail_replace(*_args):
        raise PermissionError

    def handler(_request):
        pytest.fail("cannot coordinate cooldown on read-only storage")

    monkeypatch.setattr(Path, "replace", fail_replace)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await anidb_main_title(3, tmp_path, CONFIG, client=client) == "Previous"
    assert set(path.parent.iterdir()) == {path, path.with_suffix(".lock")}


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_separate_sessions_share_download_and_cooldown(tmp_path, success):
    script = """
import asyncio, httpx, sys
from pathlib import Path
from src.anidb_titles import anidb_main_title

root=Path(sys.argv[1])
async def handler(request):
    with (root / 'count.txt').open('a') as log:
        log.write('x')
    await asyncio.sleep(0.25)
    return httpx.Response(200,content=bytes.fromhex(sys.argv[2]))

async def run():
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        print(await anidb_main_title(3, root, {'DEFAULT':{'metadata_cache_dir':'cache'}}, client=client))

asyncio.run(run())
"""

    async def launch():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, str(tmp_path), (XML if success else b"bad").hex(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await process.communicate()
        assert process.returncode == 0, stderr
        assert stdout.strip() == (b"Title" if success else b"")

    await asyncio.gather(launch(), launch())
    assert (tmp_path / "count.txt").read_text() == "x"
