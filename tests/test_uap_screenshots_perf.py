"""Performance and regression tests for non-DVD screenshot optimizations (UAP)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from src import takescreens
from src.meta import Meta


def _write_minimal_mediainfo(base_dir: Path, folder_id: str, duration: float = 300.0) -> None:
    release_dir = base_dir / "tmp" / folder_id
    release_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "media": {
            "track": [
                {"@type": "General", "Duration": str(duration)},
                {
                    "@type": "Video",
                    "Width": "1920",
                    "Height": "1080",
                    "Duration": str(duration),
                    "FrameRate": "24.000",
                    "PixelAspectRatio": "1.000",
                },
            ]
        }
    }
    (release_dir / "MediaInfo.json").write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.asyncio
async def test_retry_loop_runs_deterministic_offsets_once_then_random_fallbacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failing size validation must not re-run the same 5 deterministic offsets 5 times (25 calls)."""
    video = tmp_path / "Sample.1080p.mkv"
    video.write_bytes(b"video")
    folder_id = "retry-bug-fix"
    _write_minimal_mediainfo(tmp_path, folder_id, duration=500.0)

    takescreens._apply_config({"DEFAULT": {"screens": 1, "process_limit": 1, "tone_map": False}})
    meta = Meta(base_dir=str(tmp_path), uuid=folder_id, screens=1, imghost="imgbox")

    async def fake_valid_ss_time(*_args: Any, **_kwargs: Any) -> list[str]:
        return ["200.0"]

    captured_times: list[float] = []

    async def fake_capture_screenshot(args: tuple[Any, ...]) -> tuple[int, str]:
        index, _path, ss_time, image_path = args[0], args[1], float(args[2]), str(args[3])
        captured_times.append(ss_time)
        # Always write a too-small file (<= 75_000 bytes) to force all retries
        Path(image_path).parent.mkdir(parents=True, exist_ok=True)
        Path(image_path).write_bytes(b"x" * 1000)
        return index, image_path

    random_values = iter([11.0, 22.0, 33.0, 44.0, 55.0])
    monkeypatch.setattr(takescreens, "valid_ss_time", fake_valid_ss_time)
    monkeypatch.setattr(takescreens, "capture_screenshot", fake_capture_screenshot)
    monkeypatch.setattr(takescreens.random, "uniform", lambda _a, _b: next(random_values))

    await takescreens.screenshots(str(video), "Sample.1080p", folder_id, str(tmp_path), meta)

    # 1 initial capture (200.0) + 5 deterministic offsets (once!) + 4 random fallbacks = 10 total (9 retries, not 25)
    assert captured_times[0] == pytest.approx(200.0)
    retry_times = captured_times[1:]
    assert len(retry_times) == 9
    assert retry_times[:5] == pytest.approx([205.0, 210.0, 190.0, 300.0, 100.0])
    assert retry_times[5:] == pytest.approx([11.0, 22.0, 33.0, 44.0])


@pytest.mark.asyncio
async def test_retry_loop_deduplicates_clamped_zero_offsets_and_succeeds_on_random_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Duplicate clamped 0.0 offsets are skipped and random fallback timestamps can succeed."""
    video = tmp_path / "ShortStart.1080p.mkv"
    video.write_bytes(b"video")
    folder_id = "retry-random-win"
    _write_minimal_mediainfo(tmp_path, folder_id, duration=300.0)

    takescreens._apply_config({"DEFAULT": {"screens": 1, "process_limit": 1, "tone_map": False}})
    meta = Meta(base_dir=str(tmp_path), uuid=folder_id, screens=1, imghost="imgbox")

    async def fake_valid_ss_time(*_args: Any, **_kwargs: Any) -> list[str]:
        return ["3.0"]

    captured_times: list[float] = []

    async def fake_capture_screenshot(args: tuple[Any, ...]) -> tuple[int, str]:
        index, _path, ss_time, image_path = args[0], args[1], float(args[2]), str(args[3])
        captured_times.append(ss_time)
        Path(image_path).parent.mkdir(parents=True, exist_ok=True)
        # Succeed only on the random fallback timestamp (123.0)
        size = 100_000 if ss_time == pytest.approx(123.0) else 1000
        Path(image_path).write_bytes(b"x" * size)
        return index, image_path

    monkeypatch.setattr(takescreens, "valid_ss_time", fake_valid_ss_time)
    monkeypatch.setattr(takescreens, "capture_screenshot", fake_capture_screenshot)
    monkeypatch.setattr(takescreens.random, "uniform", lambda _a, _b: 123.0)

    await takescreens.screenshots(str(video), "ShortStart.1080p", folder_id, str(tmp_path), meta, cleanup_after_capture=False)

    # Initial 3.0, then offsets +5 (8.0), +10 (13.0), -10 (0.0), +100 (103.0), -100 (0.0 skipped!), then random 123.0 succeeds
    assert captured_times == pytest.approx([3.0, 8.0, 13.0, 0.0, 103.0, 123.0])
    screenshots = list((tmp_path / "tmp" / folder_id / "screenshots").glob("*.png"))
    assert len(screenshots) == 1
    assert screenshots[0].stat().st_size == 100_000


@pytest.mark.asyncio
async def test_retry_loop_skips_clamped_zero_when_original_time_is_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When original_time is 0.0, negative offsets clamped to 0.0 must not retry 0.0."""
    video = tmp_path / "ZeroStart.1080p.mkv"
    video.write_bytes(b"video")
    folder_id = "retry-zero-origin"
    _write_minimal_mediainfo(tmp_path, folder_id, duration=300.0)

    takescreens._apply_config({"DEFAULT": {"screens": 1, "process_limit": 1, "tone_map": False}})
    meta = Meta(base_dir=str(tmp_path), uuid=folder_id, screens=1, imghost="imgbox")

    async def fake_valid_ss_time(*_args: Any, **_kwargs: Any) -> list[str]:
        return ["0.0"]

    captured_times: list[float] = []

    async def fake_capture_screenshot(args: tuple[Any, ...]) -> tuple[int, str]:
        index, _path, ss_time, image_path = args[0], args[1], float(args[2]), str(args[3])
        captured_times.append(ss_time)
        Path(image_path).parent.mkdir(parents=True, exist_ok=True)
        size = 100_000 if ss_time == pytest.approx(123.0) else 1000
        Path(image_path).write_bytes(b"x" * size)
        return index, image_path

    monkeypatch.setattr(takescreens, "valid_ss_time", fake_valid_ss_time)
    monkeypatch.setattr(takescreens, "capture_screenshot", fake_capture_screenshot)
    monkeypatch.setattr(takescreens.random, "uniform", lambda _a, _b: 123.0)

    await takescreens.screenshots(str(video), "ZeroStart.1080p", folder_id, str(tmp_path), meta, cleanup_after_capture=False)

    # Initial 0.0, then +5 (5.0), +10 (10.0), -10 (0.0 skipped!), +100 (100.0), -100 (0.0 skipped!), then random 123.0
    assert captured_times == pytest.approx([0.0, 5.0, 10.0, 100.0, 123.0])


@pytest.mark.asyncio
async def test_check_libplacebo_compatibility_uses_null_muxer_and_caches_per_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Compatibility probe must use -f null - (no *_test.png) and cache by (ffmpeg_path, algorithm, desat, video_identity)."""
    takescreens.clear_libplacebo_compatibility_cache()
    takescreens._apply_config({"DEFAULT": {"algorithm": "mobius", "desat": 10.0}})

    commands: list[tuple[list[str], str]] = []

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        cmd = takescreens.compile_ffmpeg_command(command)
        commands.append((cmd, takescreens.get_ffmpeg_output_path(command, cmd)))
        # First call (libplacebo) succeeds
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)
    meta = Meta(base_dir=str(tmp_path), uuid="lp-cache", is_disc=False)
    image_path = str(tmp_path / "frame.png")
    video_a = tmp_path / "video.mkv"
    video_b = tmp_path / "other.mkv"
    video_a.write_bytes(b"hdr-a")
    video_b.write_bytes(b"hdr-b")

    # Repeated calls on the same video hit the cache even at a different seek timestamp
    first = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_a), "5.0", image_path, "quiet", meta)
    second = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_a), "12.0", image_path, "quiet", meta)

    assert first == (True, True)
    assert second == (True, True)
    assert len(commands) == 1
    cmd0, out0 = commands[0]
    assert "-f" in cmd0
    assert cmd0[cmd0.index("-f") + 1] == "null"
    assert out0 == "-"
    assert not (tmp_path / "frame_test.png").exists()

    # A different video file is probed independently
    other = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_b), "12.0", image_path, "quiet", meta)
    assert other == (True, True)
    assert len(commands) == 2

    # Replacing the file on disk invalidates the cached identity
    video_a.write_bytes(b"hdr-a-replaced-content")
    replaced = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_a), "5.0", image_path, "quiet", meta)
    assert replaced == (True, True)
    assert len(commands) == 3

    # Changing algorithm invalidates the cache key and triggers a new probe
    takescreens._apply_config({"DEFAULT": {"algorithm": "hable", "desat": 10.0}})
    third = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_a), "5.0", image_path, "quiet", meta)
    assert third == (True, True)
    assert len(commands) == 4

    # Clearing the cache forces a fresh probe for the same key
    takescreens.clear_libplacebo_compatibility_cache()
    fourth = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(video_a), "5.0", image_path, "quiet", meta)
    assert fourth == (True, True)
    assert len(commands) == 5


@pytest.mark.asyncio
async def test_check_libplacebo_compatibility_zscale_fallback_and_disc_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When libplacebo fails and zscale succeeds, caches (False, True) and maps 0:v:0 with -an/-sn; disc skips probing."""
    takescreens.clear_libplacebo_compatibility_cache()
    takescreens._apply_config({"DEFAULT": {"algorithm": "mobius", "desat": 5.0}})

    commands: list[tuple[list[str], str]] = []

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        cmd = takescreens.compile_ffmpeg_command(command)
        commands.append((cmd, takescreens.get_ffmpeg_output_path(command, cmd)))
        if any("libplacebo=" in arg for arg in cmd):
            return 1, b"", b"no vulkan"
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)

    disc_meta = Meta(base_dir=str(tmp_path), uuid="lp-disc", is_disc=True)
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, "disc.m2ts", "5.0", str(tmp_path / "d.png"), "quiet", disc_meta) == (
        False,
        False,
    )
    assert commands == []

    file_meta = Meta(base_dir=str(tmp_path), uuid="lp-zscale", is_disc=False)
    res1 = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, "hdr.mkv", "5.0", str(tmp_path / "h.png"), "quiet", file_meta)
    res2 = await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, "hdr.mkv", "5.0", str(tmp_path / "h.png"), "quiet", file_meta)
    assert res1 == (False, True)
    assert res2 == (False, True)
    # 2 commands on cold call (libplacebo fail + zscale pass), 0 on warm call
    assert len(commands) == 2
    zscale_cmd = commands[-1][0]
    null_output_idx = zscale_cmd.index("-")
    assert "-an" in zscale_cmd[:null_output_idx]
    assert "-sn" in zscale_cmd[:null_output_idx]
    assert "-map" in zscale_cmd[:null_output_idx]
    assert zscale_cmd[zscale_cmd.index("-map") + 1] == "0:v:0"
    assert all("-f" in cmd and cmd[cmd.index("-f") + 1] == "null" and out == "-" for cmd, out in commands)


@pytest.mark.asyncio
async def test_check_libplacebo_compatibility_isolates_zscale_and_libplacebo_across_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cached (False, True) zscale result on one video must not mask zscale failure or disable libplacebo on another video."""
    takescreens.clear_libplacebo_compatibility_cache()
    takescreens._apply_config({"DEFAULT": {"algorithm": "mobius", "desat": 10.0}})

    hdr10 = tmp_path / "hdr10.mkv"
    dv_p5 = tmp_path / "dv_profile5.mkv"
    lp_ok = tmp_path / "libplacebo_ok.mkv"
    for p in (hdr10, dv_p5, lp_ok):
        p.write_bytes(b"video")

    commands: list[list[str]] = []

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        cmd = takescreens.compile_ffmpeg_command(command)
        commands.append(cmd)
        is_lp = any("libplacebo=" in arg for arg in cmd)
        if any("hdr10.mkv" in arg for arg in cmd):
            return (1, b"", b"libplacebo fail") if is_lp else (0, b"", b"")
        if any("dv_profile5.mkv" in arg for arg in cmd):
            return (1, b"", b"no path between colorspaces")
        if any("libplacebo_ok.mkv" in arg for arg in cmd):
            return (0, b"", b"")
        return (1, b"", b"unexpected")

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)
    meta = Meta(base_dir=str(tmp_path), uuid="lp-cross-input", is_disc=False)
    img = str(tmp_path / "out.png")

    # Standard HDR10 caches (False, True)
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(hdr10), "5.0", img, "quiet", meta) == (False, True)
    assert len(commands) == 2

    # DV Profile 5 / untagged HDR still probes and falls back to (False, False)
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(dv_p5), "5.0", img, "quiet", meta) == (False, False)
    assert len(commands) == 4

    # Another video where libplacebo works is not stuck on hdr10's (False, True)
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(lp_ok), "5.0", img, "quiet", meta) == (True, True)
    assert len(commands) == 5

    # Re-checking hdr10 still hits its own per-video cache
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, str(hdr10), "25.0", img, "quiet", meta) == (False, True)
    assert len(commands) == 5


@pytest.mark.asyncio
async def test_check_libplacebo_compatibility_bad_input_does_not_poison_later_videos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed seek on one video must not disable tonemapping for other seeks or later videos."""
    takescreens.clear_libplacebo_compatibility_cache()
    takescreens._apply_config({"DEFAULT": {"algorithm": "mobius", "desat": 10.0}})

    commands: list[list[str]] = []

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        cmd = takescreens.compile_ffmpeg_command(command)
        commands.append(cmd)
        if any("bad.mkv" in arg for arg in cmd) and "5.0" in cmd:
            return 1, b"", b"Invalid data found when processing input"
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)
    meta = Meta(base_dir=str(tmp_path), uuid="lp-poison", is_disc=False)
    bad = str(tmp_path / "bad.mkv")
    good = str(tmp_path / "good.mkv")

    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, bad, "5.0", str(tmp_path / "b.png"), "quiet", meta) == (False, False)
    assert len(commands) == 2

    # A different seek in the same video can still succeed.
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, bad, "9.0", str(tmp_path / "b.png"), "quiet", meta) == (True, True)
    assert len(commands) == 3

    # The confirmed capability is reused for the same video.
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, bad, "5.0", str(tmp_path / "b.png"), "quiet", meta) == (True, True)
    assert len(commands) == 3

    # A different video probes independently and caches its own result.
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, good, "5.0", str(tmp_path / "g.png"), "quiet", meta) == (True, True)
    assert len(commands) == 4
    assert await takescreens.check_libplacebo_compatibility(1.0, 1.0, 1920, 1080, good, "15.0", str(tmp_path / "g.png"), "quiet", meta) == (True, True)
    assert len(commands) == 4


@pytest.mark.asyncio
async def test_get_frame_info_concurrency_is_bounded_by_task_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """frame_overlay frame info probes must share the task_limit concurrency cap."""
    video = tmp_path / "Overlay.1080p.mkv"
    video.write_bytes(b"video")
    folder_id = "bounded-frame-info"
    _write_minimal_mediainfo(tmp_path, folder_id, duration=300.0)

    takescreens._apply_config(
        {
            "DEFAULT": {
                "screens": 6,
                "process_limit": 2,
                "tone_map": False,
                "overlay_frame_number": True,
                "overlay_frame_type": True,
            }
        }
    )
    meta = Meta(base_dir=str(tmp_path), uuid=folder_id, screens=6, imghost="imgbox", frame_overlay=True)

    active = 0
    peak_active = 0

    async def fake_get_frame_info(_path: str, ss_time: str, _meta: Meta) -> dict[str, Any]:
        nonlocal active, peak_active
        active += 1
        peak_active = max(peak_active, active)
        await asyncio.sleep(0.02)
        active -= 1
        return {"frame_type": "I", "frame_number": int(float(ss_time) * 24)}

    async def fake_valid_ss_time(*_args: Any, **_kwargs: Any) -> list[str]:
        return ["10.0", "20.0", "30.0", "40.0", "50.0", "60.0"]

    async def fake_capture_screenshot(args: tuple[Any, ...]) -> tuple[int, str]:
        index, image_path = args[0], str(args[3])
        Path(image_path).parent.mkdir(parents=True, exist_ok=True)
        Path(image_path).write_bytes(b"x" * 100_000)
        return index, image_path

    monkeypatch.setattr(takescreens, "get_frame_info", fake_get_frame_info)
    monkeypatch.setattr(takescreens, "valid_ss_time", fake_valid_ss_time)
    monkeypatch.setattr(takescreens, "capture_screenshot", fake_capture_screenshot)

    await takescreens.screenshots(str(video), "Overlay.1080p", folder_id, str(tmp_path), meta)

    assert peak_active <= 2
    assert peak_active == 2
    assert set(meta.frame_info_map.keys()) == {"10.0", "20.0", "30.0", "40.0", "50.0", "60.0"}
    assert meta.frame_info_map["30.0"]["frame_number"] == 720


@pytest.mark.asyncio
async def test_xxx_contact_sheet_renders_tiles_concurrently_in_order_with_fast_tile_png(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """XXX contact sheet tiles render with bounded concurrency, compression_level=0 for static tiles, and preserved order."""
    video = tmp_path / "Scene.mp4"
    video.write_bytes(b"video")
    takescreens._apply_config({"DEFAULT": {"ffmpeg_compression": "6", "process_limit": 4}})

    active_tiles = 0
    peak_tiles = 0
    tile_commands: list[list[str]] = []
    stack_commands: list[list[str]] = []

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        nonlocal active_tiles, peak_tiles
        cmd = takescreens.compile_ffmpeg_command(command)
        output = Path(takescreens.get_ffmpeg_output_path(command, cmd))
        is_tile = output.name.startswith("tile-")
        if is_tile:
            tile_commands.append(cmd)
            active_tiles += 1
            peak_tiles = max(peak_tiles, active_tiles)
            # Stagger completion in reverse order to verify final stack preserves tile-000..tile-007 order
            tile_idx = int(output.stem.split("-")[1])
            await asyncio.sleep(0.005 * (8 - tile_idx))
            active_tiles -= 1
        else:
            stack_commands.append(cmd)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"pngdata")
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)

    output_path = tmp_path / "sheet.png"
    ok = await takescreens._render_xxx_contact_sheet_grid(
        video,
        output_path,
        tmp_path,
        duration=120.0,
        rows=2,
        columns=4,
        animation_seconds=None,
        fontfile=None,
        title="Scene",
        include_title=False,
        loglevel="quiet",
    )

    expected_cap = max(1, min(4, os.cpu_count() or 2))
    assert ok is True
    assert len(tile_commands) == 8
    assert len(stack_commands) == 1
    assert peak_tiles <= expected_cap
    if expected_cap > 1:
        assert peak_tiles > 1

    # Intermediate static tiles use lossless compression_level 0
    for cmd in tile_commands:
        assert "-compression_level" in cmd
        assert cmd[cmd.index("-compression_level") + 1] == "0"

    # Final stack preserves exact tile order tile-000.png .. tile-007.png and uses configured compression_level
    stack_cmd = stack_commands[0]
    input_names = [Path(stack_cmd[i + 1]).name for i, arg in enumerate(stack_cmd) if arg == "-i"]
    assert input_names == [f"tile-{i:03d}.png" for i in range(8)]
    assert stack_cmd[stack_cmd.index("-compression_level") + 1] == "6"


@pytest.mark.asyncio
async def test_xxx_contact_sheet_tiles_respect_process_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With process_limit=1, contact sheet tiles must run one FFmpeg decoder at a time."""
    video = tmp_path / "Scene.mp4"
    video.write_bytes(b"video")
    takescreens._apply_config({"DEFAULT": {"process_limit": 1}})
    monkeypatch.setattr(takescreens.os, "cpu_count", lambda: 16)

    active = 0
    peak = 0
    tile_count = 0

    async def fake_run_ffmpeg(command: Any) -> tuple[int, bytes, bytes]:
        nonlocal active, peak, tile_count
        cmd = takescreens.compile_ffmpeg_command(command)
        output = Path(takescreens.get_ffmpeg_output_path(command, cmd))
        active += 1
        peak = max(peak, active)
        if output.name.startswith("tile-"):
            tile_count += 1
        await asyncio.sleep(0.005)
        active -= 1
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"pngdata")
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)

    ok = await takescreens._render_xxx_contact_sheet_grid(
        video,
        tmp_path / "sheet.png",
        tmp_path,
        duration=120.0,
        rows=2,
        columns=4,
        animation_seconds=None,
        fontfile=None,
        title="Scene",
        include_title=False,
        loglevel="quiet",
    )

    assert ok is True
    assert tile_count == 8
    assert peak == 1


@pytest.mark.asyncio
async def test_xxx_contact_sheet_grid_drains_tile_tasks_on_base_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-Exception BaseException during tile rendering must cancel and drain remaining tile tasks cleanly."""

    class _SimulatedInterrupt(BaseException):
        pass

    video = tmp_path / "Scene.mp4"
    video.write_bytes(b"video")
    takescreens._apply_config({"DEFAULT": {"process_limit": 4}})

    cancelled_tiles = 0
    started = 0
    both_running = asyncio.Event()

    async def fake_run_ffmpeg(_command: Any) -> tuple[int, bytes, bytes]:
        nonlocal cancelled_tiles, started
        started += 1
        tile_idx = started
        if started >= 2:
            both_running.set()
        await both_running.wait()
        if tile_idx == 1:
            raise _SimulatedInterrupt
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled_tiles += 1
            raise
        return 0, b"", b""

    monkeypatch.setattr(takescreens, "run_ffmpeg", fake_run_ffmpeg)

    with pytest.raises(_SimulatedInterrupt):
        await takescreens._render_xxx_contact_sheet_grid(
            video,
            tmp_path / "sheet.png",
            tmp_path,
            duration=120.0,
            rows=1,
            columns=2,
            animation_seconds=None,
            fontfile=None,
            title="Scene",
            include_title=False,
            loglevel="quiet",
        )

    assert cancelled_tiles == 1
