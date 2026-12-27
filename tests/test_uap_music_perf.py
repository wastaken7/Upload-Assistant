# ruff: noqa: S101
"""Performance-oriented tests for music prep (offline, fictional fixtures)."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.music import analyzer as analyzer_module
from src.music import prep as prep_module
from src.music.analyzer import MusicReleaseAnalyzer
from src.music.models import AudioTrack


def _make_album(root: Path, discs: int = 2, per_disc: int = 6) -> Path:
    album = root / "Nova Quartet - Glass Harbor (2021) [FLAC]"
    for disc in range(1, discs + 1):
        folder = album / f"CD{disc}"
        folder.mkdir(parents=True)
        for number in range(1, per_disc + 1):
            (folder / f"{number:02d} - Track {disc}{number}.flac").write_bytes(b"fLaC")
    (album / "cover.jpg").write_bytes(b"\xff\xd8")
    (album / "rip.log").write_text("EAC", encoding="utf-8")
    (album / "notes.xyz").write_text("x", encoding="utf-8")
    return album


def _fake_track(path: Path, root: Path) -> AudioTrack:
    return AudioTrack(path=str(path), relative_path=str(path.relative_to(root)), format="FLAC", codec="FLAC")


def test_parallel_read_preserves_sorted_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    album = _make_album(tmp_path)
    delays = iter(range(100))

    def fake_read(_self: MusicReleaseAnalyzer, path: Path, root: Path) -> AudioTrack:
        # Earlier files finish *later* to prove ordering is not completion order.
        time.sleep(0.02 if "CD1" in str(path) else 0.0)
        next(delays)
        return _fake_track(path, root)

    monkeypatch.setattr(MusicReleaseAnalyzer, "_read_track", fake_read)
    release = MusicReleaseAnalyzer().analyze(album)
    rel = [t.relative_path for t in release.tracks]
    assert len(rel) == 12
    assert rel == sorted(rel, key=str.casefold)
    assert release.auxiliary.logs == ["rip.log"]
    assert release.auxiliary.artwork == ["cover.jpg"]
    assert release.auxiliary.other == ["notes.xyz"]


def test_parallel_matches_sequential(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    album = _make_album(tmp_path)
    monkeypatch.setattr(MusicReleaseAnalyzer, "_read_track", lambda _self, p, r: _fake_track(p, r))
    parallel = MusicReleaseAnalyzer().analyze(album)
    monkeypatch.setattr(analyzer_module, "PARALLEL_READ_THRESHOLD", 10_000)
    sequential = MusicReleaseAnalyzer().analyze(album)
    assert [t.relative_path for t in parallel.tracks] == [t.relative_path for t in sequential.tracks]


def test_concurrency_is_bounded_and_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    album = _make_album(tmp_path, discs=3, per_disc=10)
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def fake_read(_self: MusicReleaseAnalyzer, path: Path, root: Path) -> AudioTrack:
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.01)
        with lock:
            state["now"] -= 1
        return _fake_track(path, root)

    monkeypatch.setattr(MusicReleaseAnalyzer, "_read_track", fake_read)
    MusicReleaseAnalyzer().analyze(album)
    assert 1 < state["peak"] <= analyzer_module.MAX_TRACK_READ_WORKERS


def test_none_tracks_are_skipped_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    album = _make_album(tmp_path, discs=1, per_disc=5)

    def fake_read(_self: MusicReleaseAnalyzer, path: Path, root: Path) -> AudioTrack | None:
        return None if path.name.startswith("03") else _fake_track(path, root)

    monkeypatch.setattr(MusicReleaseAnalyzer, "_read_track", fake_read)
    release = MusicReleaseAnalyzer().analyze(album)
    assert [Path(t.relative_path).name[:2] for t in release.tracks] == ["01", "02", "04", "05"]


def test_missing_path_warns(tmp_path: Path) -> None:
    release = MusicReleaseAnalyzer().analyze(tmp_path / "nope")
    assert release.tracks == []
    assert release.warnings


def test_track_sizes_handles_missing(tmp_path: Path) -> None:
    present = tmp_path / "a.flac"
    present.write_bytes(b"12345")
    assert prep_module._track_sizes([str(present), str(tmp_path / "gone.flac")]) == [5, 0]


def test_gather_music_prep_runs_cover_and_mediainfo_concurrently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big, small = tmp_path / "big.flac", tmp_path / "small.flac"
    big.write_bytes(b"x" * 100)
    small.write_bytes(b"x" * 10)

    class _Release:
        def __init__(self) -> None:
            self.tracks = [_fake_track(small, tmp_path), _fake_track(big, tmp_path)]
            self.warnings: list[str] = []

    monkeypatch.setattr(prep_module.MusicReleaseAnalyzer, "analyze", lambda _self, _path: _Release())
    monkeypatch.setattr(prep_module, "_apply_music_cli_overrides", lambda _meta, _release: None)
    monkeypatch.setattr(prep_module, "_sync_release_to_meta", lambda _meta, _release: None)

    async def noop(_meta: Any, _release: Any) -> None:
        return None

    monkeypatch.setattr(prep_module, "_write_music_release_snapshot", noop)
    monkeypatch.setattr(prep_module.MusicValidator, "validate", lambda _self, _release: [])

    events: list[str] = []

    async def fake_cover(_meta: Any, _release: Any) -> str:
        events.append("cover-start")
        await asyncio.sleep(0.05)
        events.append("cover-end")
        return ""

    exported: list[str] = []

    async def fake_export(path: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        events.append("mi-start")
        exported.append(path)
        await asyncio.sleep(0.01)
        events.append("mi-end")
        return {"media": {}}

    monkeypatch.setattr(prep_module, "prepare_music_cover", fake_cover)
    import src.exportmi as exportmi

    monkeypatch.setattr(exportmi, "export_info", fake_export)

    class _Meta:
        path = str(tmp_path)
        music_enrichment = False
        edit = False
        isdir = True
        uuid = "u"
        base_dir = str(tmp_path)
        mediainfo: Any = None

    meta = _Meta()
    asyncio.run(prep_module.gather_music_prep(meta, {"DEFAULT": {}}))  # type: ignore[arg-type]
    assert exported == [str(big)]
    assert meta.mediainfo == {"media": {}}
    assert events.index("mi-end") < events.index("cover-end")  # overlapped, not serial


def test_gather_music_prep_cancellation_cancels_cover_and_preserves_cancelled_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    track = tmp_path / "track.flac"
    track.write_bytes(b"x" * 10)

    class _Release:
        def __init__(self) -> None:
            self.tracks = [_fake_track(track, tmp_path)]
            self.warnings: list[str] = []

    monkeypatch.setattr(prep_module.MusicReleaseAnalyzer, "analyze", lambda _self, _path: _Release())
    monkeypatch.setattr(prep_module, "_apply_music_cli_overrides", lambda _meta, _release: None)
    monkeypatch.setattr(prep_module, "_sync_release_to_meta", lambda _meta, _release: None)

    async def noop(_meta: Any, _release: Any) -> None:
        return None

    monkeypatch.setattr(prep_module, "_write_music_release_snapshot", noop)
    monkeypatch.setattr(prep_module.MusicValidator, "validate", lambda _self, _release: [])

    state = {"cover_cancelled": False}

    async def run() -> None:
        cover_started = asyncio.Event()
        export_started = asyncio.Event()
        never = asyncio.Event()

        async def fake_cover(_meta: Any, _release: Any) -> str:
            cover_started.set()
            try:
                await never.wait()
            except asyncio.CancelledError:
                state["cover_cancelled"] = True
                raise RuntimeError("cover cleanup error") from None
            return ""

        async def fake_export(_path: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            await cover_started.wait()
            export_started.set()
            await never.wait()
            return {"media": {}}

        monkeypatch.setattr(prep_module, "prepare_music_cover", fake_cover)
        import src.exportmi as exportmi

        monkeypatch.setattr(exportmi, "export_info", fake_export)

        class _Meta:
            path = str(tmp_path)
            music_enrichment = False
            edit = False
            isdir = True
            uuid = "u"
            base_dir = str(tmp_path)
            mediainfo: Any = None

        task = asyncio.create_task(prep_module.gather_music_prep(_Meta(), {"DEFAULT": {}}))  # type: ignore[arg-type]
        await asyncio.wait_for(export_started.wait(), timeout=1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)

    asyncio.run(run())
    assert state["cover_cancelled"] is True
