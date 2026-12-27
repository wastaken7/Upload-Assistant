# ruff: noqa: S101

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import aiofiles
import pytest

from src import exportmi, prep_helpers
from src.get_tracker_data import TrackerDataManager
from src.is_scene import SceneFileMismatchError
from src.meta import Meta
from src.video import VideoManager


@pytest.mark.asyncio
async def test_process_media_files_overlaps_is_scene_and_export_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_file = tmp_path / "Fictional.Orbit.2025.1080p.WEB-DL-GRP.mkv"
    video_file.write_bytes(b"fake video bytes")

    events: list[str] = []
    scene_started = asyncio.Event()
    mi_started = asyncio.Event()

    async def fake_is_scene(videopath: str, _meta: Meta, imdb_id: int | None) -> tuple[str, bool, int | None]:
        events.append("scene_start")
        scene_started.set()
        await asyncio.wait_for(mi_started.wait(), timeout=2.0)
        events.append("scene_end")
        return videopath, False, imdb_id

    async def fake_export_info(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("mi_start")
        mi_started.set()
        await asyncio.wait_for(scene_started.wait(), timeout=2.0)
        events.append("mi_end")
        return {
            "media": {
                "@ref": str(video_file),
                "track": [
                    {"@type": "General", "Format": "Matroska"},
                    {"@type": "Video", "Width": "1920", "Height": "1080", "FrameRate": "24.000", "ScanType": "Progressive"},
                ],
            }
        }

    async def fake_extract_title_and_year(_meta: Meta, _video: str) -> tuple[str, str, int]:
        return "Fictional Orbit", "", 2025

    prep = SimpleNamespace(
        scene_manager=SimpleNamespace(is_scene=fake_is_scene),
        name_manager=SimpleNamespace(extract_title_and_year=fake_extract_title_and_year),
    )

    monkeypatch.setattr(prep_helpers, "export_info", fake_export_info)

    meta = Meta(base_dir=str(tmp_path), path=str(video_file), uuid="overlap-test", category="MOVIE", isdir=False, is_disc="")
    filename, _untouched, videopath, _search_term, _sff, mi, _video = await prep_helpers.process_media_files(prep, meta, str(video_file), {})

    assert filename == "Fictional Orbit"
    assert videopath == str(video_file.resolve())
    assert mi is not None
    assert meta.mediainfo == mi
    assert meta.resolution == "1080p"
    # Both tasks started before either finished, proving concurrent overlap.
    assert set(events[:2]) == {"scene_start", "mi_start"}


@pytest.mark.asyncio
async def test_process_media_files_cancels_export_info_on_scene_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_file = tmp_path / "Fictional.Abort.2025.1080p.WEB-DL-GRP.mkv"
    video_file.write_bytes(b"fake video bytes")

    cancelled = False

    async def fake_is_scene(*_args: Any) -> tuple[str, bool, int | None]:
        await asyncio.sleep(0.02)
        raise SceneFileMismatchError("mismatch")

    async def fake_export_info(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal cancelled
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            cancelled = True
            raise
        return {}

    prep = SimpleNamespace(
        scene_manager=SimpleNamespace(is_scene=fake_is_scene),
        name_manager=SimpleNamespace(extract_title_and_year=AsyncMock(return_value=("", "", None))),
    )
    monkeypatch.setattr(prep_helpers, "export_info", fake_export_info)

    meta = Meta(base_dir=str(tmp_path), path=str(video_file), uuid="cancel-test", category="MOVIE", isdir=False, is_disc="")
    with pytest.raises(SceneFileMismatchError):
        await prep_helpers.process_media_files(prep, meta, str(video_file), {})

    assert cancelled is True


@pytest.mark.asyncio
async def test_search_metadata_skips_duplicate_set_tmdb_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    set_tmdb_calls: list[int] = []

    async def fake_set_tmdb_metadata(meta: Meta, _filename: str) -> None:
        set_tmdb_calls.append(int(meta.tmdb_id or 0))
        meta.title = "Fictional Horizon"
        meta.year = 2025
        meta.genres = ["Sci-Fi"]
        meta.overview = "Overview"

    prep = SimpleNamespace(
        config={"DEFAULT": {"ping_unit3d": False, "user_overrides": False}},
        tmdb_manager=SimpleNamespace(
            get_tmdb_imdb_from_mediainfo=AsyncMock(return_value=("MOVIE", 424242, 7654321, 0)),
            set_tmdb_metadata=fake_set_tmdb_metadata,
            get_tmdb_from_imdb=AsyncMock(return_value=("MOVIE", 424242, "en", False)),
        ),
        metadata_searching_manager=SimpleNamespace(
            imdb_tmdb=AsyncMock(side_effect=lambda m, _f: m),
        ),
        tracker_data_manager=SimpleNamespace(get_tracker_data=AsyncMock()),
    )

    monkeypatch.setattr(prep_helpers.video_manager, "get_type", AsyncMock(return_value="WEBDL"))
    monkeypatch.setattr(prep_helpers.video_manager, "get_video_duration", AsyncMock(return_value=110))
    monkeypatch.setattr(
        prep_helpers.imdb_manager, "get_imdb_info_api", AsyncMock(return_value={"imdbID": "7654321", "title": "Fictional Horizon", "year": 2025, "type": "movie"})
    )

    meta = Meta(
        base_dir=str(tmp_path),
        path=str(tmp_path / "Fictional.Horizon.2025.mkv"),
        uuid="dedupe-tmdb",
        category="MOVIE",
        tmdb_id=424242,
        imdb_id=7654321,
        skip_trackers=True,
        unattended=True,
    )

    await prep_helpers.search_metadata(
        prep,
        meta,
        "Fictional Horizon",
        "Fictional.Horizon.2025.mkv",
        str(tmp_path / "Fictional.Horizon.2025.mkv"),
        "Fictional.Horizon.2025.mkv",
        "file",
        False,
        False,
        True,
        SimpleNamespace(),
        {},
        {},
    )

    assert set_tmdb_calls == [424242]


def test_calculate_source_size_non_disc_and_disc_scandir(tmp_path: Path) -> None:
    f1 = tmp_path / "ep1.mkv"
    f2 = tmp_path / "ep2.mkv"
    f1.write_bytes(b"a" * 120)
    f2.write_bytes(b"b" * 340)

    meta_video = Meta(is_disc="", filelist=[str(f1), str(f2), str(tmp_path / "missing.mkv")])
    prep_helpers.calculate_source_size(None, meta_video, str(f1))
    assert meta_video.source_size == 460

    disc_dir = tmp_path / "Fictional.Disc.2025"
    (disc_dir / "BDMV" / "STREAM").mkdir(parents=True)
    (disc_dir / "BDMV" / "index.bdmv").write_bytes(b"x" * 50)
    (disc_dir / "BDMV" / "STREAM" / "00001.m2ts").write_bytes(b"y" * 1000)

    meta_disc = Meta(is_disc="BDMV", path=str(disc_dir))
    prep_helpers.calculate_source_size(None, meta_disc, "")
    assert meta_disc.source_size == 1050


@pytest.mark.asyncio
async def test_ping_unit3d_hoists_tracker_hosts_and_avoids_repeated_instantiation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    instantiation_counts: dict[str, int] = {"CLASS_ATTR": 0, "INST_ATTR": 0}

    class ClassAttrTracker:
        base_url = "https://classattr.example"
        torrent_url = "https://classattr.example/torrents/"

        def __init__(self, _config: dict[str, Any]) -> None:
            instantiation_counts["CLASS_ATTR"] += 1

    class InstAttrTracker:
        torrent_url = "https://instattr.example/torrents/"

        def __init__(self, _config: dict[str, Any]) -> None:
            instantiation_counts["INST_ATTR"] += 1
            self.base_url = "https://instattr.example"

    monkeypatch.setattr("src.trackersetup.api_trackers", {"CLASS_ATTR", "INST_ATTR"})
    monkeypatch.setattr(
        "src.get_tracker_data.tracker_class_map",
        {"CLASS_ATTR": ClassAttrTracker, "INST_ATTR": InstAttrTracker},
    )

    config: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {}}
    manager = TrackerDataManager(config)

    # Provide 5 non-matching comments so the old O(T^2 * C) code would instantiate each tracker 10+ times.
    meta = Meta(
        base_dir=str(tmp_path),
        uuid="ping-hoist",
        torrent_comments=[{"comment": f"https://other.example/torrents/{i}"} for i in range(5)],
    )

    await manager.ping_unit3d(meta)

    assert instantiation_counts["CLASS_ATTR"] == 0
    assert instantiation_counts["INST_ATTR"] == 1


@pytest.mark.asyncio
async def test_ping_unit3d_respects_config_base_url_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class OverrideTracker:
        base_url = "https://default.example"
        torrent_url = "https://custom.example/torrents/"

        def __init__(self, config: dict[str, Any]) -> None:
            self.config = config

    called_with: list[tuple[str, str, str]] = []

    class FakeCommon:
        def __init__(self, _config: dict[str, Any]) -> None:
            pass

        async def unit3d_region_distributor(self, meta: Meta, tracker_name: str, torrent_url: str, tracker_id: str) -> None:
            called_with.append((tracker_name, torrent_url, tracker_id))
            meta.region = "USA"
            meta.distributor = "Criterion"

    monkeypatch.setattr("src.trackersetup.api_trackers", {"CUSTOM"})
    monkeypatch.setattr("src.get_tracker_data.tracker_class_map", {"CUSTOM": OverrideTracker})
    monkeypatch.setattr("src.trackers.common.Common", FakeCommon)

    config: dict[str, Any] = {
        "DEFAULT": {"tracker_metadata_cache_enabled": False},
        "TRACKERS": {"CUSTOM": {"base_url": "https://custom.example"}},
    }
    manager = TrackerDataManager(config)
    meta = Meta(
        base_dir=str(tmp_path),
        uuid="ping-override",
        torrent_comments=[{"comment": "https://custom.example/torrents/98765"}],
    )

    await manager.ping_unit3d(meta)

    assert called_with == [("CUSTOM", "https://custom.example/torrents/", "98765")]
    assert meta.region == "USA"
    assert meta.distributor == "Criterion"


@pytest.mark.asyncio
async def test_export_info_returns_in_memory_dict_without_rereading_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder_id = "mi-no-reread"
    (tmp_path / "tmp" / folder_id).mkdir(parents=True)
    video_path = str(tmp_path / "Fictional.Movie.2025.mkv")

    payload = {
        "creatingLibrary": {"name": "MediaInfoLib", "version": "24.0"},
        "media": {
            "@ref": video_path,
            "track": [
                {"@type": "General", "Format": "Matroska", "UniqueID": "12345"},
                {"@type": "Video", "Width": "1920", "Height": "1080", "FrameRate": "24.000", "ScanType": "Progressive"},
            ],
        },
    }

    def fake_parse(_video: str, output: str = "STRING", **_kwargs: Any) -> str:
        return json.dumps(payload) if output == "JSON" else f"Complete name : {video_path}\n"

    monkeypatch.setattr(exportmi.MediaInfo, "parse", fake_parse)

    real_aiofiles_open = aiofiles.open
    opened_modes: list[tuple[str, str]] = []

    def tracking_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened_modes.append((str(file), mode))
        return real_aiofiles_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(exportmi.aiofiles, "open", tracking_open)

    mi = await exportmi.export_info(video_path, False, folder_id, str(tmp_path))

    assert mi["media"]["track"][1]["Width"] == "1920"
    assert (tmp_path / "tmp" / folder_id / "MediaInfo.json").is_file()
    # MediaInfo.json must only be opened for writing, never re-read from disk.
    read_mi_calls = [item for item in opened_modes if item[0].endswith("MediaInfo.json") and "r" in item[1]]
    assert read_mi_calls == []


@pytest.mark.asyncio
async def test_get_resolution_reuses_in_memory_mediainfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("MediaInfo.json should not be read when meta.mediainfo is already populated")

    monkeypatch.setattr("src.video.aiofiles.open", fail_open)

    meta = Meta(
        is_disc="",
        mediainfo={
            "media": {
                "track": [
                    {"@type": "General"},
                    {"@type": "Video", "Width": "3840", "Height": "2160", "FrameRate": "60.000", "ScanType": "Progressive"},
                ]
            }
        },
    )

    resolution, hfr = await VideoManager().get_resolution({}, "in-memory-res", str(tmp_path), meta)
    assert resolution == "2160p"
    assert hfr is True
