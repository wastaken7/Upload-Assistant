"""Tests for parallel off-event-loop MediaInfo parsing in DVD/HD-DVD disc prep."""

# ruff: noqa: S101

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import disc_menus, discparse
from src.meta import Meta


@pytest.mark.asyncio
async def test_get_dvdinfo_probes_vob_sets_and_final_mi_concurrently_preserving_main_set_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disc_dir = tmp_path / "VIDEO_TS"
    disc_dir.mkdir()
    # Create 6 VTS sets; VTS_02 has 3600s, VTS_03 has 3700s (< 10% longer than VTS_02 so VTS_02 must win!).
    durations = {
        "VTS_01_0.IFO": "120.0",
        "VTS_02_0.IFO": "3600.0",
        "VTS_03_0.IFO": "3700.0",
        "VTS_04_0.IFO": "180.0",
        "VTS_05_0.IFO": "90.0",
        "VTS_06_0.IFO": "60.0",
    }
    for idx in range(1, 7):
        (disc_dir / f"VTS_{idx:02d}_1.VOB").write_bytes(b"vob")
        (disc_dir / f"VTS_{idx:02d}_0.IFO").write_bytes(b"ifo")

    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    main_thread_id = threading.get_ident()
    worker_threads: set[int] = set()

    def fake_parse(path: str, output: str = "STRING", full: bool = False) -> str:
        nonlocal in_flight, max_in_flight
        _ = full
        worker_threads.add(threading.get_ident())
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            time.sleep(0.05)
            name = Path(path).name
            if output == "JSON":
                return json.dumps({"media": {"track": [{"@type": "General"}, {"@type": "Video", "Duration": durations[name]}]}})
            return f"MediaInfo for {path}"
        finally:
            with lock:
                in_flight -= 1

    monkeypatch.setattr(discparse.MediaInfo, "parse", fake_parse)

    # Confirm the event loop stays responsive while MediaInfo.parse runs in worker threads.
    heartbeat_ticks = 0

    async def heartbeat() -> None:
        nonlocal heartbeat_ticks
        for _ in range(3):
            await asyncio.sleep(0.02)
            heartbeat_ticks += 1

    parser = discparse.DiscParse(config={"DEFAULT": {}})
    discs = [{"path": str(disc_dir)}]
    results, _ = await asyncio.gather(parser.get_dvdinfo(discs), heartbeat())

    assert results[0]["main_set"] == ["02_1.VOB"]
    assert results[0]["vob"].endswith("VTS_02_1.VOB")
    assert results[0]["ifo"].endswith("VTS_02_0.IFO")
    assert results[0]["vob_mi"] == "MediaInfo for VTS_02_1.VOB"
    assert results[0]["ifo_mi"] == "MediaInfo for VTS_02_0.IFO"
    assert 2 <= max_in_flight <= 4
    assert main_thread_id not in worker_threads
    assert heartbeat_ticks == 3


@pytest.mark.asyncio
async def test_get_hddvd_info_offloads_mediainfo_parse_off_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disc_dir = tmp_path / "HVDVD_TS"
    disc_dir.mkdir()
    (disc_dir / "FEATURE_1.EVO").write_bytes(b"a" * 1024)
    (disc_dir / "FEATURE_2.EVO").write_bytes(b"b" * 2048)

    main_thread_id = threading.get_ident()
    seen_threads: list[int] = []

    def fake_parse(path: str, output: str = "STRING", full: bool = False) -> str:
        _ = (output, full)
        seen_threads.append(threading.get_ident())
        return f"EVO MI: {Path(path).name}"

    monkeypatch.setattr(discparse.MediaInfo, "parse", fake_parse)

    parser = discparse.DiscParse(config={"DEFAULT": {}})
    discs = [{"path": str(disc_dir)}]
    results = await parser.get_hddvd_info(discs, meta=Meta(unattended=True))

    assert results[0]["evo_mi"] == "EVO MI: FEATURE_2.EVO"
    assert seen_threads
    assert main_thread_id not in seen_threads


@pytest.mark.asyncio
async def test_auto_capture_dvd_menus_probes_menu_vobs_concurrently_in_deterministic_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disc_dir = tmp_path / "VIDEO_TS"
    disc_dir.mkdir()
    for name in ("VIDEO_TS.VOB", "VTS_01_0.VOB", "VTS_02_0.VOB", "VTS_03_0.VOB"):
        (disc_dir / name).write_bytes(b"0" * 60000)

    lock = threading.Lock()
    in_flight = 0
    max_in_flight = 0
    seen_order: list[str] = []

    def fake_parse(_path: Path) -> SimpleNamespace:
        nonlocal in_flight, max_in_flight
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            time.sleep(0.04)
            # Return no video track so we test the probing phase cleanly without invoking ffmpeg.
            return SimpleNamespace(tracks=[SimpleNamespace(track_type="General")])
        finally:
            with lock:
                in_flight -= 1

    orig_debug = disc_menus.logger.debug

    def record_debug(msg: str, *args: object, **kwargs: object) -> None:
        if "Skipping " in msg and "does not have a video track" in msg:
            seen_order.append(msg)
        orig_debug(msg, *args, **kwargs)

    monkeypatch.setattr(disc_menus.MediaInfo, "parse", fake_parse)
    monkeypatch.setattr(disc_menus.logger, "debug", record_debug)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="dvd-menu-test",
        is_disc="DVD",
        discs=[{"type": "DVD", "path": str(disc_dir)}],
    )
    await disc_menus.DiscMenus(meta, {"DEFAULT": {"auto_dvd_menus": True, "max_menu_screens": 4}}).auto_capture_dvd_menus(meta)

    assert 2 <= max_in_flight <= 4
    assert len(seen_order) == 4
    assert [m.split("Skipping ")[1].split(" ")[0] for m in seen_order] == [
        "VIDEO_TS.VOB",
        "VTS_01_0.VOB",
        "VTS_02_0.VOB",
        "VTS_03_0.VOB",
    ]
