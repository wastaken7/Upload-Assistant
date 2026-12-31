# ruff: noqa: S101
"""Filename evidence in the regular duplicate filter and its tracker exceptions."""

import pytest

from src.dupe_checking import DupeChecker
from src.meta import Meta


def _pack(files: list[str]) -> Meta:
    return Meta(name="Fictional S01 1080p WEB-DL", category="TV", tv_pack=True, season="S01", type="WEBDL", resolution="1080p", filelist=files)


@pytest.mark.asyncio
async def test_nonmatching_pack_scans_each_remote_filename_once() -> None:
    calls = 0

    class CountedName(str):
        def __str__(self) -> str:
            return self

        def lower(self) -> str:
            nonlocal calls
            calls += 1
            return super().lower()

    meta = _pack([f"/media/E{i:03}.mkv" for i in range(100)])
    files = [CountedName(f"Other.E{i:03}.mkv") for i in range(100)]
    result = await DupeChecker({}).filter_dupes([{"name": "Fictional S01 720p WEB-DL", "files": files}], meta, "AITHER")

    assert not result and not meta.filename_match
    assert calls <= len(files)


@pytest.mark.asyncio
async def test_pack_counts_paths_even_when_basenames_repeat() -> None:
    meta = _pack(["/media/a/bonus.mkv", "/media/b/bonus.mkv"])
    entry = {"id": 17, "name": "Fictional S01 720p WEB-DL", "link": "https://example.invalid/17", "files": ["other.mkv, BONUS.MKV"], "file_count": 2}

    (match,) = await DupeChecker({}).filter_dupes([entry], meta, "AITHER")

    assert match["files"] == entry["files"]
    assert meta.filename_match == f"{entry['name']} = {entry['link']}"
    assert meta.file_count_match == 2
    assert meta["AITHER_matched_id"] == 17
    assert meta["AITHER_matched_reason"] == "file_count"


@pytest.mark.asyncio
async def test_partial_match_keeps_evidence_but_still_checks_resolution() -> None:
    meta = _pack(["/media/E01.mkv", "/media/E02.mkv"])
    entry = {"id": 42, "name": "Fictional S01 720p WEB-DL", "files": ["e02.mkv"]}

    assert not await DupeChecker({}).filter_dupes([entry], meta, "AITHER")
    assert meta.filename_match and not meta.file_count_match
    assert meta["AITHER_matched_id"] == 42
    assert meta["AITHER_matched_reason"] == "id"


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["ALPHARATIO", "RETROFLIX", "AITHER"])
async def test_substring_matching_is_tracker_specific(tracker: str) -> None:
    meta = _pack(["/media/Show.E01.mkv"])
    entry = {"name": "Fictional S01 720p WEB-DL", "files": ["e01.mkv"]}
    result = await DupeChecker({}).filter_dupes([entry], meta, tracker)

    assert bool(result) == bool(meta.filename_match) == (tracker != "AITHER")


@pytest.mark.asyncio
async def test_book_match_keeps_title_reason_and_filename_evidence() -> None:
    meta = Meta(name="Fictional", category="BOOK", type="EPUB", filelist=["/library/Fictional.epub"])
    entry = {"name": "Fictional", "type": "EPUB", "files": ["FICTIONAL.EPUB"]}

    assert await DupeChecker({}).filter_dupes([entry], meta, "CAPYBARABR")
    assert meta.filename_match and meta.file_count_match == 1
    assert meta["CAPYBARABR_matched_reason"] == "title"
