"""Generate dynamic HDR metadata plots (and the Dolby Vision RPU summary) with the official quietvoid tools.

The tools are downloaded lazily, like mkbrr, so a normal upload never needs an
extra dependency.  Dolby Vision and HDR10+ are deliberately kept as separate
plots: their dynamic metadata has different semantics.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import textwrap
from pathlib import Path
from typing import Any

from bin.get_dynamic_hdr_tools import TOOLS, get_tool
from src.binaries import configured_binary
from src.console import logger
from src.meta import Meta
from src.stats import record_event_async
from src.temp_paths import dynamic_hdr_plots_dir, release_temp_dir
from src.webui_progress import complete_progress, publish_progress

CACHE_VERSION = 2
VIDEO_EXTENSIONS = {".m2ts", ".mkv", ".mp4", ".ts", ".hevc", ".h265"}
NEEDS_HEVC_EXTRACT = {".m2ts", ".mp4", ".ts"}


def _positive_config_int(config: dict[str, Any], key: str, default: int) -> int:
    try:
        return max(1, int(config["DEFAULT"].get(key, default)))
    except KeyError, TypeError, ValueError:
        return default


def _source_files(meta: Meta, max_files: int) -> list[Path]:
    if meta.bdinfo:
        files = meta.bdinfo.get("files", [])
        disc_path = meta.bdinfo.get("path", "")
        if files and disc_path and (stream := files[0].get("file")):
            candidate = Path(disc_path) / "STREAM" / stream
            if candidate.is_file():
                return [candidate]
    sources = [Path(file) for file in meta.filelist if Path(file).suffix.lower() in VIDEO_EXTENSIONS and Path(file).is_file()]
    return list(dict.fromkeys(sources))[:max_files]


def _formats(meta: Meta) -> list[str]:
    hdr = str(meta.hdr or "").upper()
    formats: list[str] = []
    if "DV" in hdr or "DOLBY VISION" in hdr:
        formats.append("dovi")
    if "HDR10+" in hdr:
        formats.append("hdr10plus")
    return formats


def _fingerprint(sources: list[Path], formats: list[str]) -> str:
    digest = hashlib.sha256()
    for source in sources:
        info = source.stat()
        digest.update(f"{source.resolve()}:{info.st_size}:{info.st_mtime_ns}".encode())
    digest.update(",".join(formats).encode())
    return digest.hexdigest()


def _run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)  # noqa: S603
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(detail or f"{' '.join(command[:2])} failed with exit code {result.returncode}")
    return result.stdout


def _clean_rpu_summary(output: str | None) -> str:
    """Keep only the indented lines dovi_tool prints below its ``Summary:`` heading."""
    lines = str(output or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for index, line in enumerate(lines):
        if line.strip().casefold() == "summary:":
            lines = lines[index + 1 :]
            break
    else:
        lines = [line for line in lines if not line.strip().casefold().startswith("parsing rpu")]
    summary = textwrap.dedent("\n".join(line.rstrip() for line in lines)).strip()
    # The summary goes inside [code]; never let it close that block early.
    return re.sub(r"\[(/\s*(?:code|pre|spoiler))", "\N{FULLWIDTH LEFT SQUARE BRACKET}\\1", summary, flags=re.IGNORECASE)


async def _rpu_summary(binary: str, rpu: Path, source: Path) -> str:
    """Return dovi_tool's RPU summary, or an empty string: a summary never blocks the plot."""
    try:
        return _clean_rpu_summary(await asyncio.to_thread(_run, [binary, "info", "--summary", "-i", str(rpu)]))
    except Exception as error:
        logger.warning(f"[yellow]Dolby Vision RPU summary failed for {source.name}: {error!s}[/yellow]")
        return ""


def _artifact_name(source: Path) -> str:
    artifact_id = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:12]
    return f"{source.stem}_{artifact_id}"


def _unlink_quietly(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.debug(f"Could not remove temporary HDR artifact {path}: {error!s}")


async def _extract_hevc(source: Path, work_dir: Path, ffmpeg_binary: str) -> Path:
    work_dir.mkdir(exist_ok=True)
    hevc_path = work_dir / f"{_artifact_name(source)}.hevc"
    await asyncio.to_thread(
        _run,
        [ffmpeg_binary, "-y", "-i", str(source), "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", str(hevc_path)],
    )
    return hevc_path


async def _resolve_tool(base_dir: str, kind: str, config: dict[str, Any]) -> tuple[str, str | None, Exception | None]:
    try:
        binary = configured_binary(f"{TOOLS[kind]['command']}_path", config) or await get_tool(base_dir, kind)
        if not binary:
            return kind, None, RuntimeError(f"{TOOLS[kind]['command']} binary is unavailable")
        return kind, binary, None
    except Exception as error:
        return kind, None, error


async def _generate_plot(
    binary: str,
    kind: str,
    source: Path,
    output_dir: Path,
    ffmpeg_binary: str = "ffmpeg",
    *,
    extracted_hevc: Path | None = None,
) -> tuple[Path, str]:
    """Create one plot; for Dolby Vision also return the RPU summary ("" otherwise)."""
    stem = source.stem
    artifact_name = _artifact_name(source)
    output = output_dir / f"dynamic_hdr_{kind}_{artifact_name}.png"
    work_dir = output_dir / ".metadata"
    work_dir.mkdir(exist_ok=True)
    input_source = source
    owns_hevc = False
    rpu: Path | None = None
    metadata: Path | None = None
    summary = ""
    try:
        if extracted_hevc is not None:
            input_source = extracted_hevc
        elif source.suffix.lower() in NEEDS_HEVC_EXTRACT:
            # The third-party tools accept MKV or elementary HEVC streams. Convert
            # transport streams and MP4 containers with a stream copy, never a re-encode.
            input_source = work_dir / f"{artifact_name}.hevc"
            owns_hevc = True
            await asyncio.to_thread(
                _run,
                [ffmpeg_binary, "-y", "-i", str(source), "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", str(input_source)],
            )
        if kind == "dovi":
            rpu = work_dir / f"{artifact_name}.rpu.bin"
            await asyncio.to_thread(_run, [binary, "extract-rpu", str(input_source), "-o", str(rpu)])
            await asyncio.to_thread(_run, [binary, "plot", str(rpu), "-t", f"Dolby Vision L1 Plot - {stem}", "-o", str(output)])
            summary = await _rpu_summary(binary, rpu, source)
        else:
            metadata = work_dir / f"{artifact_name}.hdr10plus.json"
            await asyncio.to_thread(_run, [binary, "extract", str(input_source), "-o", str(metadata)])
            await asyncio.to_thread(_run, [binary, "plot", str(metadata), "-t", f"HDR10+ Plot - {stem}", "-o", str(output)])
    finally:
        _unlink_quietly(rpu)
        _unlink_quietly(metadata)
        if owns_hevc:
            _unlink_quietly(input_source)
    if not output.is_file():
        raise RuntimeError(f"{TOOLS[kind]['command']} did not create {output.name}")
    return output, summary


def dynamic_hdr_plot_enabled(meta: Meta, config: dict[str, Any]) -> bool:
    """Return whether plots are enabled globally, explicitly, or by an active tracker."""
    if meta.dynamic_hdr_plot or config["DEFAULT"].get("add_dynamic_hdr_plot", False):
        return True

    selected_trackers = meta.trackers
    if isinstance(selected_trackers, str):
        selected_trackers = [selected_trackers]

    tracker_configs = config.get("TRACKERS", {})
    return any(
        isinstance(tracker, str) and isinstance(tracker_configs.get(tracker.upper()), dict) and tracker_configs[tracker.upper()].get("add_dynamic_hdr_plot", False)
        for tracker in selected_trackers
    )


async def process_dynamic_hdr_plots(meta: Meta, config: dict[str, Any], uploadscreens_manager: Any = None) -> list[str]:
    """Generate, cache and upload plots for detected dynamic HDR formats."""
    if meta.dynamic_hdr_plot_images:
        return []
    formats = _formats(meta)
    if not formats:
        logger.debug("[cyan]Dynamic HDR plot skipped: no Dolby Vision or HDR10+ metadata detected.[/cyan]")
        return []
    sources = _source_files(meta, _positive_config_int(config, "dynamic_hdr_plot_max_files", 1))
    if not sources:
        logger.warning("[yellow]Dynamic HDR plot skipped: no supported video source found.[/yellow]")
        return []

    output_dir = dynamic_hdr_plots_dir(meta.base_dir, meta.uuid)
    cache_path = release_temp_dir(meta.base_dir, meta.uuid) / "dynamic_hdr_plot_images.json"
    fingerprint = _fingerprint(sources, formats)
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        if cache.get("cache_version") == CACHE_VERSION and cache.get("fingerprint") == fingerprint and isinstance(cache.get("dynamic_hdr_plot_images"), list):
            meta.dynamic_hdr_plot_images = cache["dynamic_hdr_plot_images"]
            summaries = cache.get("dovi_rpu_summaries")
            meta.dovi_rpu_summaries = [item for item in summaries if isinstance(item, dict)] if isinstance(summaries, list) else []
            return []
    except OSError, ValueError, TypeError:
        pass

    jobs = [(kind, source) for source in sources for kind in formats]
    logger.info("[yellow]Generating dynamic HDR plots reads each selected video file in full; this may take a while for large releases.[/yellow]")
    progress_id = f"dynamic-hdr-plot-{meta.uuid}"
    publish_progress(progress_id, "Generating dynamic HDR plots", current=0, total=len(jobs), detail="Preparing metadata tools", group="dynamic_hdr", unit="plots")
    ffmpeg_binary = configured_binary("ffmpeg_path", config) or "ffmpeg"
    work_dir = output_dir / ".metadata"
    generated: list[str] = []
    rpu_summaries: list[dict[str, str]] = []
    generated_by_kind = dict.fromkeys(formats, 0)
    completed_jobs = 0

    resolved_tools: list[tuple[str, str]] = []
    for kind, binary, error in await asyncio.gather(*(_resolve_tool(meta.base_dir, kind, config) for kind in formats)):
        if binary is not None:
            resolved_tools.append((kind, binary))
            continue
        error_detail = str(error) if error is not None else f"{TOOLS[kind]['command']} binary is unavailable"
        for source in sources:
            completed_jobs += 1
            detail = f"{kind} plot failed for {source.name}: {error_detail}"
            logger.warning(f"[yellow]{detail}[/yellow]")
            publish_progress(
                progress_id,
                "Generating dynamic HDR plots",
                current=completed_jobs,
                total=len(jobs),
                detail=detail,
                group="dynamic_hdr",
                unit="plots",
            )

    if resolved_tools:
        for source in sources:
            extracted_hevc: Path | None = None
            planned_hevc = work_dir / f"{_artifact_name(source)}.hevc" if source.suffix.lower() in NEEDS_HEVC_EXTRACT else None
            try:
                if planned_hevc is not None:
                    try:
                        extracted_hevc = await _extract_hevc(source, work_dir, ffmpeg_binary)
                    except Exception as error:
                        for kind, _ in resolved_tools:
                            completed_jobs += 1
                            detail = f"{kind} plot failed for {source.name}: {error!s}"
                            logger.warning(f"[yellow]{detail}[/yellow]")
                            publish_progress(
                                progress_id,
                                "Generating dynamic HDR plots",
                                current=completed_jobs,
                                total=len(jobs),
                                detail=detail,
                                group="dynamic_hdr",
                                unit="plots",
                            )
                        continue

                async def _run_kind_job(
                    kind: str,
                    binary: str,
                    current_source: Path = source,
                    shared_hevc: Path | None = extracted_hevc,
                ) -> tuple[str, Path | None, str]:
                    nonlocal completed_jobs
                    summary = ""
                    try:
                        plot, summary = await _generate_plot(binary, kind, current_source, output_dir, ffmpeg_binary, extracted_hevc=shared_hevc)
                        detail = f"Generated {kind} plot for {current_source.name}"
                        result_plot: Path | None = plot
                    except Exception as error:
                        detail = f"{kind} plot failed for {current_source.name}: {error!s}"
                        logger.warning(f"[yellow]{detail}[/yellow]")
                        result_plot = None
                    completed_jobs += 1
                    publish_progress(
                        progress_id,
                        "Generating dynamic HDR plots",
                        current=completed_jobs,
                        total=len(jobs),
                        detail=detail,
                        group="dynamic_hdr",
                        unit="plots",
                    )
                    return kind, result_plot, summary

                results = await asyncio.gather(*(_run_kind_job(kind, binary) for kind, binary in resolved_tools))
                for kind, plot, summary in results:
                    if summary:
                        rpu_summaries.append({"file": source.name, "summary": summary})
                    if plot is not None:
                        generated.append(str(plot))
                        generated_by_kind[kind] += 1
            finally:
                _unlink_quietly(planned_hevc)

    # The summary is plain text: it reaches the description even without an image host.
    meta.dovi_rpu_summaries = rpu_summaries

    for kind, count in generated_by_kind.items():
        await record_event_async("artifact", service="screenshot", operation="created", category=f"{kind}_plot", count=count)

    if generated and uploadscreens_manager and not meta.skip_imghost_upload:
        try:
            images, _ = await uploadscreens_manager.upload_screens(meta, len(generated), 1, 0, len(generated), generated, {})
            if images:
                meta.dynamic_hdr_plot_images = images
                cache_path.write_text(
                    json.dumps(
                        {"cache_version": CACHE_VERSION, "fingerprint": fingerprint, "dynamic_hdr_plot_images": images, "dovi_rpu_summaries": rpu_summaries},
                        indent=4,
                    ),
                    encoding="utf-8",
                )
        except Exception as error:
            logger.error(f"[red]Error uploading dynamic HDR plots: {error!s}[/red]")
    complete_progress(
        progress_id,
        "Dynamic HDR plots generated",
        current=len(generated),
        total=len(jobs),
        detail=f"Generated {len(generated)} of {len(jobs)} plot(s)",
        group="dynamic_hdr",
        unit="plots",
    )
    return generated
