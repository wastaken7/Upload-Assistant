import asyncio
import hashlib
from pathlib import Path

import pytest

from bin import get_dynamic_hdr_tools
from bin.binary_dependencies import DEPENDENCY_VERSIONS
from bin.download_integrity import SHA256_BY_ASSET
from src.dynamic_hdr_plot import _clean_rpu_summary, _formats, _generate_plot, _source_files, dynamic_hdr_plot_enabled
from src.get_desc import DescriptionBuilder
from src.meta import Meta


def test_formats_selects_each_dynamic_metadata_type() -> None:
    assert _formats(Meta(hdr="DV HDR10+")) == ["dovi", "hdr10plus"]  # noqa: S101
    assert _formats(Meta(hdr="HDR10+")) == ["hdr10plus"]  # noqa: S101
    assert _formats(Meta(hdr="HDR")) == []  # noqa: S101


def test_source_files_limits_to_supported_existing_video_files(tmp_path: Path) -> None:
    first = tmp_path / "first.mkv"
    second = tmp_path / "second.mp4"
    ignored = tmp_path / "notes.txt"
    first.touch()
    second.touch()
    ignored.touch()

    meta = Meta(filelist=[str(first), str(ignored), str(second)])

    assert _source_files(meta, 1) == [first]  # noqa: S101
    assert _source_files(meta, 2) == [first, second]  # noqa: S101


def test_description_section_uses_dynamic_hdr_plot_images() -> None:
    meta = Meta(
        dynamic_hdr_plot=True,
        dynamic_hdr_plot_images=[{"web_url": "https://host/view", "raw_url": "https://host/plot.png"}],
    )
    builder = DescriptionBuilder("TEST", {"DEFAULT": {"dynamic_hdr_plot_header": "[b]HDR plots[/b]"}, "TRACKERS": {"TEST": {}}})

    section = asyncio.run(builder.get_dynamic_hdr_plot_section(meta))

    assert "[b]HDR plots[/b]" in section  # noqa: S101
    assert "https://host/plot.png" in section  # noqa: S101


def test_existing_versioned_binary_does_not_download(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    binary_dir = tmp_path / "bin" / "dovi_tool" / "windows" / "amd64"
    binary_dir.mkdir(parents=True)
    binary = binary_dir / "dovi_tool.exe"
    binary.touch()
    version = DEPENDENCY_VERSIONS["dovi_tool"]
    (binary_dir / version).write_text(f"dovi_tool {version}\n", encoding="utf-8")

    monkeypatch.setattr(get_dynamic_hdr_tools.shutil, "which", lambda _: None)
    monkeypatch.setattr(get_dynamic_hdr_tools.platform, "system", lambda: "Windows")
    monkeypatch.setattr(get_dynamic_hdr_tools.platform, "machine", lambda: "AMD64")

    class NoDownloadClient:
        def __init__(self, *_args, **_kwargs) -> None:
            raise AssertionError("The downloader must not be initialized when the versioned binary exists")

    monkeypatch.setattr(get_dynamic_hdr_tools.httpx, "AsyncClient", NoDownloadClient)

    result = asyncio.run(get_dynamic_hdr_tools.get_tool(str(tmp_path), "dovi"))

    assert result == str(binary)  # noqa: S101


def test_downloaded_asset_checksum_is_verified(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    asset = "test-asset"
    content = b"known-good"
    monkeypatch.setitem(SHA256_BY_ASSET, asset, hashlib.sha256(content).hexdigest())

    get_dynamic_hdr_tools._verify_checksum(asset, content)
    with pytest.raises(RuntimeError, match="SHA-256 checksum mismatch"):
        get_dynamic_hdr_tools._verify_checksum(asset, b"tampered")


def test_mp4_is_remuxed_to_annex_b_hevc(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "release.mp4"
    source.touch()
    commands: list[list[str]] = []

    def fake_run(command: list[str]) -> None:
        commands.append(command)
        if command[-1].endswith(".png"):
            Path(command[-1]).touch()

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)

    asyncio.run(_generate_plot("dovi_tool", "dovi", source, tmp_path))

    assert commands[0][-3:-1] == ["-f", "hevc"]  # noqa: S101
    assert Path(commands[0][-1]).name.startswith("release_")  # noqa: S101
    assert commands[1][2] == commands[0][-1]  # noqa: S101


def test_plot_artifacts_are_unique_for_same_named_sources(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    first = tmp_path / "first" / "release.mkv"
    second = tmp_path / "second" / "release.mkv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.touch()
    second.touch()

    def fake_run(command: list[str]) -> None:
        if command[-1].endswith(".png"):
            Path(command[-1]).touch()

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)

    first_plot, _ = asyncio.run(_generate_plot("dovi_tool", "dovi", first, tmp_path))
    second_plot, _ = asyncio.run(_generate_plot("dovi_tool", "dovi", second, tmp_path))

    assert first_plot != second_plot  # noqa: S101


def test_tracker_override_enables_dynamic_hdr_plot() -> None:
    meta = Meta(trackers=["TEST"])
    config = {"DEFAULT": {"add_dynamic_hdr_plot": False}, "TRACKERS": {"TEST": {"add_dynamic_hdr_plot": True}}}

    assert dynamic_hdr_plot_enabled(meta, config)  # noqa: S101


def test_dual_hdr_extracts_hevc_once_runs_concurrently_and_cleans_temp_artifacts(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import threading

    from src.dynamic_hdr_plot import process_dynamic_hdr_plots

    source = tmp_path / "release.mp4"
    source.write_bytes(b"mp4")
    commands: list[list[str]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=2.0)

    def fake_run(command: list[str]) -> str:
        with lock:
            commands.append(command)
        if command[1] == "info":
            return "Parsing RPU file...\nSummary:\n  Frames: 100\n  Profile: 8\n"
        out = Path(command[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        if "-f" in command and "hevc" in command:
            out.write_bytes(b"hevc-stream")
        elif out.suffix in {".bin", ".json"}:
            # Both dovi and hdr10plus extract steps must reach this barrier concurrently.
            barrier.wait()
            out.write_bytes(b"metadata")
        elif out.suffix == ".png":
            out.write_bytes(b"png")
        return ""

    async def fake_get_tool(_base_dir: str, kind: str) -> str:
        return f"fake_{kind}_tool"

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)
    monkeypatch.setattr("src.dynamic_hdr_plot.get_tool", fake_get_tool)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="dual-hdr-test",
        hdr="DV HDR10+",
        filelist=[str(source)],
        skip_imghost_upload=True,
    )
    config = {"DEFAULT": {"dynamic_hdr_plot_max_files": 1}}

    generated = asyncio.run(process_dynamic_hdr_plots(meta, config))

    ffmpeg_extracts = [cmd for cmd in commands if "-f" in cmd and "hevc" in cmd]
    assert len(ffmpeg_extracts) == 1  # noqa: S101
    assert len(generated) == 2  # noqa: S101
    assert "dynamic_hdr_dovi_" in Path(generated[0]).name  # noqa: S101
    assert "dynamic_hdr_hdr10plus_" in Path(generated[1]).name  # noqa: S101
    assert meta.dovi_rpu_summaries == [{"file": "release.mp4", "summary": "Frames: 100\nProfile: 8"}]  # noqa: S101

    metadata_dir = tmp_path / "tmp" / "dual-hdr-test" / "dynamic_hdr_plots" / ".metadata"
    assert list(metadata_dir.glob("*")) == []  # noqa: S101


def test_dynamic_hdr_cleans_temp_artifacts_on_error(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.dynamic_hdr_plot import process_dynamic_hdr_plots

    source = tmp_path / "broken.m2ts"
    source.write_bytes(b"m2ts")

    def fake_run(command: list[str]) -> None:
        out = Path(command[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        if "-f" in command and "hevc" in command:
            out.write_bytes(b"hevc-stream")
        elif out.suffix == ".bin":
            out.write_bytes(b"partial-rpu")
            raise RuntimeError("dovi_tool failed")

    async def fake_get_tool(_base_dir: str, kind: str) -> str:
        return f"fake_{kind}_tool"

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)
    monkeypatch.setattr("src.dynamic_hdr_plot.get_tool", fake_get_tool)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="error-hdr-test",
        hdr="DV",
        filelist=[str(source)],
        skip_imghost_upload=True,
    )
    config = {"DEFAULT": {"dynamic_hdr_plot_max_files": 1}}

    generated = asyncio.run(process_dynamic_hdr_plots(meta, config))

    assert generated == []  # noqa: S101
    metadata_dir = tmp_path / "tmp" / "error-hdr-test" / "dynamic_hdr_plots" / ".metadata"
    assert list(metadata_dir.glob("*")) == []  # noqa: S101


@pytest.mark.parametrize("failure_mode", ["none", "exception"])
def test_dynamic_hdr_skips_hevc_extract_when_no_tools_resolve(tmp_path: Path, monkeypatch, failure_mode: str) -> None:  # type: ignore[no-untyped-def]
    from src.dynamic_hdr_plot import process_dynamic_hdr_plots

    source = tmp_path / "large_remux.m2ts"
    source.write_bytes(b"m2ts")
    extract_called = False

    async def fake_extract_hevc(*_args, **_kwargs) -> Path:
        nonlocal extract_called
        extract_called = True
        raise AssertionError("_extract_hevc must not be called when no tools are available")

    async def fake_get_tool(_base_dir: str, kind: str) -> str | None:
        if failure_mode == "exception":
            raise RuntimeError(f"{kind} download failed")
        return None

    monkeypatch.setattr("src.dynamic_hdr_plot._extract_hevc", fake_extract_hevc)
    monkeypatch.setattr("src.dynamic_hdr_plot.get_tool", fake_get_tool)
    monkeypatch.setattr("src.dynamic_hdr_plot.configured_binary", lambda *_args, **_kwargs: None)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid=f"missing-tools-{failure_mode}",
        hdr="DV HDR10+",
        filelist=[str(source)],
        skip_imghost_upload=True,
    )
    config = {"DEFAULT": {"dynamic_hdr_plot_max_files": 1}}

    generated = asyncio.run(process_dynamic_hdr_plots(meta, config))

    assert generated == []  # noqa: S101
    assert not extract_called  # noqa: S101


def test_dynamic_hdr_only_runs_resolved_tools_on_partial_resolution(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from src.dynamic_hdr_plot import process_dynamic_hdr_plots

    source = tmp_path / "partial.mp4"
    source.write_bytes(b"mp4")
    commands: list[list[str]] = []

    def fake_run(command: list[str]) -> None:
        commands.append(command)
        out = Path(command[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"data")

    async def fake_get_tool(_base_dir: str, kind: str) -> str:
        if kind == "hdr10plus":
            raise RuntimeError("hdr10plus_tool unavailable")
        return "fake_dovi_tool"

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)
    monkeypatch.setattr("src.dynamic_hdr_plot.get_tool", fake_get_tool)
    monkeypatch.setattr("src.dynamic_hdr_plot.configured_binary", lambda *_args, **_kwargs: None)

    meta = Meta(
        base_dir=str(tmp_path),
        uuid="partial-tools-test",
        hdr="DV HDR10+",
        filelist=[str(source)],
        skip_imghost_upload=True,
    )
    config = {"DEFAULT": {"dynamic_hdr_plot_max_files": 1}}

    generated = asyncio.run(process_dynamic_hdr_plots(meta, config))

    assert len(generated) == 1  # noqa: S101
    assert "dynamic_hdr_dovi_" in Path(generated[0]).name  # noqa: S101
    assert sum(1 for cmd in commands if "-f" in cmd and "hevc" in cmd) == 1  # noqa: S101
    assert all("hdr10plus" not in cmd[0] for cmd in commands)  # noqa: S101


def test_clean_rpu_summary_keeps_summary_lines_and_guards_code_block() -> None:
    output = "Parsing RPU file...\r\nSummary:\r\n  Frames: 10\r\n  L2 trims: 100 nits [/code]\r\n"

    assert _clean_rpu_summary(output) == "Frames: 10\nL2 trims: 100 nits \N{FULLWIDTH LEFT SQUARE BRACKET}/code]"  # noqa: S101
    assert _clean_rpu_summary(None) == ""  # noqa: S101


def test_rpu_summary_failure_keeps_the_plot(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    source = tmp_path / "release.mkv"
    source.touch()

    def fake_run(command: list[str]) -> str:
        if command[1] == "info":
            raise RuntimeError("info failed")
        if command[-1].endswith(".png"):
            Path(command[-1]).touch()
        return ""

    monkeypatch.setattr("src.dynamic_hdr_plot._run", fake_run)

    plot, summary = asyncio.run(_generate_plot("dovi_tool", "dovi", source, tmp_path))

    assert plot.is_file()  # noqa: S101
    assert summary == ""  # noqa: S101


def test_description_section_adds_rpu_summary_without_plot_images() -> None:
    meta = Meta(dynamic_hdr_plot=True, dovi_rpu_summaries=[{"file": "release.mkv", "summary": "Frames: 10\nProfile: 8"}])
    builder = DescriptionBuilder("TEST", {"DEFAULT": {}, "TRACKERS": {"TEST": {}}})

    section = asyncio.run(builder.get_dynamic_hdr_plot_section(meta))

    assert "[spoiler=RPU Summary][code]Frames: 10\nProfile: 8[/code][/spoiler]" in section  # noqa: S101


def test_description_section_names_files_when_several_rpu_summaries() -> None:
    meta = Meta(
        dynamic_hdr_plot=True,
        dovi_rpu_summaries=[{"file": "e01.mkv", "summary": "Frames: 1"}, {"file": "e02.mkv", "summary": "Frames: 2"}],
    )
    builder = DescriptionBuilder("TEST", {"DEFAULT": {}, "TRACKERS": {"TEST": {}}})

    section = asyncio.run(builder.get_dynamic_hdr_plot_section(meta))

    assert "[spoiler=RPU Summary - e01.mkv]" in section  # noqa: S101
    assert "[spoiler=RPU Summary - e02.mkv]" in section  # noqa: S101


def test_imported_rpu_summary_is_replaced_not_duplicated() -> None:
    meta = Meta(dynamic_hdr_plot=True, dovi_rpu_summaries=[{"file": "release.mkv", "summary": "Frames: 10"}])
    builder = DescriptionBuilder("TEST", {"DEFAULT": {}, "TRACKERS": {"TEST": {}}})
    imported = "Source notes\n[spoiler=RPU Summary][code]  Frames: 9[/code][/spoiler]\nMore notes"

    cleaned = builder._clean_imported_description(imported, meta, [], replacing_tonemapped_header=False, replacing_rpu_summary=True)
    kept = builder._clean_imported_description(imported, meta, [], replacing_tonemapped_header=False)

    assert "RPU Summary" not in cleaned  # noqa: S101
    assert "Source notes" in cleaned and "More notes" in cleaned  # noqa: S101
    assert "RPU Summary" in kept  # noqa: S101
