"""Compatibility layer backed by the official MediaInfo CLI."""

import json
import ntpath
import platform
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from bin.get_mediainfo import MediaInfoBinaryManager
from src.app_paths import STATE_DIR
from src.binaries import configured_binary

_REPORT_BY_LINE = re.compile(r"(?<![^\r\n])[ \t]*ReportBy[ \t]*:[^\r\n]*(?:\r\n?|\n)?", re.IGNORECASE)
_FOLDER_NAME_LINE = re.compile(r"(?<![^\r\n])[ \t]*Folder name[ \t]*:[^\r\n]*(?:\r\n?|\n)?", re.IGNORECASE)
_COMPLETE_NAME_PATH = re.compile(r"(?<![^\r\n])([ \t]*Complete name(?:_Last)?[ \t]*:[ \t]*+)[^\r\n]*[\\/]", re.IGNORECASE)


def strip_mediainfo_paths(report: str) -> str:
    """Remove folder fields and keep only filenames, regardless of the host's path separator."""
    return _COMPLETE_NAME_PATH.sub(r"\1", _FOLDER_NAME_LINE.sub("", report))


def strip_report_by_line(report: str) -> str:
    """Remove MediaInfo's optional ReportBy version line from a text report."""
    return _REPORT_BY_LINE.sub("", report)


def _binary() -> str:
    if configured := configured_binary("mediainfo_path"):
        return configured
    binary = MediaInfoBinaryManager.find_existing_binary(STATE_DIR)
    if binary is None:
        raise RuntimeError("MediaInfo CLI is not installed; run Upload Assistant so it can download bin/MI first")
    return binary


def _input_path(path: str | Path) -> str:
    """Return a Windows extended-length path when MediaInfo needs one."""
    value = str(path)
    if platform.system() != "Windows" or value.startswith("\\\\?\\") or not ntpath.isabs(value):
        return value
    normalized = ntpath.normpath(value)
    if len(normalized) < 260:
        return value
    if normalized.startswith("\\\\"):
        return f"\\\\?\\UNC\\{normalized[2:]}"
    return f"\\\\?\\{normalized}"


def run_mediainfo(path: str | Path, *, output: str | None = None, full: bool = True, inform: str | None = None) -> str:
    command = [_binary()]
    if output != "JSON":
        command.append("--inform_version=1")
    if full:
        command.append("--Full")
    if inform:
        command.append(f"--Inform={inform}")
    elif output and output != "STRING":
        command.append(f"--Output={output}")
    command.append(_input_path(path))
    try:
        result = subprocess.run(  # noqa: S603
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=900,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("MediaInfo timed out after 15 minutes") from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"MediaInfo failed with exit code {result.returncode}\n"
            f"Command: {command!r}\n"
            f"stdout:\n{result.stdout.strip() or '(empty)'}\n"
            f"stderr:\n{result.stderr.strip() or '(empty)'}"
        )
    return result.stdout


_SNAKE_CASE_RE = re.compile(r"(?<!^)(?=[A-Z])")


@lru_cache(maxsize=512)
def _snake_case(name: str) -> str:
    return _SNAKE_CASE_RE.sub("_", name).replace("@", "").strip("_").lower()


class MediaInfoTrack:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        self._snake_attr_lookup: dict[str, Any] | None = None
        self._snake_data_cache: dict[str, Any] | None = None

    def _ensure_snake_caches(self) -> tuple[dict[str, Any], dict[str, Any]]:
        attr_lookup = self._snake_attr_lookup
        data_cache = self._snake_data_cache
        if attr_lookup is None or data_cache is None:
            attr_lookup = {}
            data_cache = {}
            for key, value in self._data.items():
                snake_key = _snake_case(key)
                attr_lookup.setdefault(snake_key, value)
                data_cache[snake_key] = value
            self._snake_attr_lookup = attr_lookup
            self._snake_data_cache = data_cache
        return attr_lookup, data_cache

    @property
    def track_type(self) -> str | None:
        value = self._data.get("@type")
        return str(value) if value is not None else None

    def to_data(self) -> dict[str, Any]:
        _, data_cache = self._ensure_snake_caches()
        return data_cache.copy()

    def __getattr__(self, name: str) -> Any:
        attr_lookup, _ = self._ensure_snake_caches()
        if name not in attr_lookup:
            return None
        value = attr_lookup[name]
        if name == "duration" and value is not None:
            try:
                return float(value) * 1000
            except TypeError, ValueError:
                return value
        return value


class MediaInfoResult:
    def __init__(self, report: dict[str, Any]) -> None:
        tracks = report.get("media", {}).get("track", [])
        self.tracks = [MediaInfoTrack(track) for track in tracks if isinstance(track, dict)]


class MediaInfo:
    """Subset of the previous Python binding API used by Upload Assistant."""

    @staticmethod
    def parse(
        filename: str | Path,
        *,
        output: str | None = None,
        full: bool = True,
        mediainfo_options: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> MediaInfoResult | str:
        inform = (mediainfo_options or {}).get("inform")
        if output is not None or inform:
            return run_mediainfo(filename, output=output, full=full, inform=inform)
        return MediaInfoResult(json.loads(run_mediainfo(filename, output="JSON", full=full)))
