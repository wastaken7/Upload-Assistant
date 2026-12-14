# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
import importlib.metadata
import json
import logging
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CACHE_VERSION = 2


def _cache_path() -> Path:
    from src.app_paths import STATE_DIR

    return STATE_DIR / ".deps_check_cache.json"


def _sys_path_stamp() -> tuple[list[str], dict[str, int]]:
    """Return normalized sys.path entries and mtime_ns for all existing directories on sys.path."""
    normalized_paths: list[str] = []
    dir_mtimes: dict[str, int] = {}
    for entry in sys.path:
        entry_path = Path(entry)
        try:
            resolved_path = entry_path.resolve()
        except OSError, RuntimeError:
            normalized_paths.append(os.path.normpath(entry) if entry else "")
            continue

        normalized = str(resolved_path)
        normalized_paths.append(normalized)
        if normalized in dir_mtimes:
            continue
        try:
            st = resolved_path.stat()
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            dir_mtimes[normalized] = st.st_mtime_ns
    return normalized_paths, dir_mtimes


def _build_stamp(requirements_file: Path) -> dict[str, Any] | None:
    try:
        req_stat = requirements_file.stat()
    except OSError:
        return None
    sys_path, sys_path_mtimes = _sys_path_stamp()
    return {
        "version": _CACHE_VERSION,
        "requirements_path": str(requirements_file),
        "requirements_mtime_ns": req_stat.st_mtime_ns,
        "requirements_size": req_stat.st_size,
        "sys_executable": sys.executable,
        "sys_version": sys.version,
        "sys_platform": sys.platform,
        "sys_path": sys_path,
        "sys_path_mtimes": sys_path_mtimes,
    }


def _read_cached_mismatches(stamp: dict[str, Any]) -> list[str] | None:
    """Return cached mismatched_versions if the stamp matches, else None."""
    cache_file = _cache_path()
    try:
        raw = cache_file.read_text(encoding="utf-8")
        cached = json.loads(raw)
    except Exception:
        return None
    if not isinstance(cached, dict) or cached.get("stamp") != stamp:
        return None
    mismatches = cached.get("mismatched_versions")
    if isinstance(mismatches, list) and all(isinstance(item, str) for item in mismatches):
        return mismatches
    return None


def _write_cache_stamp(stamp: dict[str, Any], mismatched_versions: list[str]) -> None:
    cache_file = _cache_path()
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"stamp": stamp, "mismatched_versions": mismatched_versions}),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.debug(f"Failed to write dependency check cache: {exc}")


def _print_dependency_warning(missing_packages: list[str], mismatched_versions: list[str]) -> None:
    print("\n\033[1;33mPYTHON DEPENDENCY WARNING\033[0m")
    print("Differences detected compared to your requirements.txt file:\n")

    if missing_packages:
        print("\033[1;31mMissing Packages:\033[0m")
        for pkg in missing_packages:
            print(pkg)
        print()

    if mismatched_versions:
        print("\033[1;33mMismatched/Outdated Versions:\033[0m")
        for pkg in mismatched_versions:
            print(pkg)
        print()

    print("\033[1;32m To fix and update all modules, run this command in your terminal:\033[0m")
    print("   \033[1;36mpip install -r requirements.txt\033[0m")
    print()


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _installed_versions() -> dict[str, str]:
    """Map normalized distribution names to versions with a single scan of sys.path.

    Calling importlib.metadata.version() per requirement rescans every path entry each time.
    The first match on sys.path wins, matching importlib.metadata.version().
    """
    versions: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        # Skip unrelated distributions with unreadable metadata instead of aborting the whole check.
        try:
            metadata = dist.metadata
            name = metadata["Name"]
            version = metadata["Version"]
        except Exception as exc:
            logger.debug(f"Failed to read distribution metadata: {exc}", exc_info=True)
            continue
        if name and version:
            versions.setdefault(_normalize_name(name), version)
    return versions


def check_dependencies() -> None:
    """
    Checks if the Python version is correct and if the dependencies listed in requirements.txt are installed.
    If the Python version is unsupported or packages are missing, it outputs a clear warning and exits.
    If versions mismatch, it prints a warning but allows execution to continue.
    """
    # Verify Python version
    required_version = (3, 14)
    if sys.version_info < required_version:
        print("\n\033[1;31mUNSUPPORTED PYTHON VERSION\033[0m")
        print(f"Error: Upload Assistant requires Python {required_version[0]}.{required_version[1]} or higher.")
        print(f"Your current version: {sys.version.split()[0]} ({sys.executable})")
        print("Please upgrade your Python interpreter or activate the correct virtual environment.\n")
        sys.exit(1)

    # Find requirements.txt in the project root relative to this file
    requirements_file = Path(__file__).resolve().parent.parent / "requirements.txt"
    if not requirements_file.exists():
        return

    stamp = _build_stamp(requirements_file)
    if stamp is not None:
        cached_mismatches = _read_cached_mismatches(stamp)
        if cached_mismatches is not None:
            if cached_mismatches:
                _print_dependency_warning([], cached_mismatches)
            return

    missing_packages: list[str] = []
    mismatched_versions: list[str] = []

    # Try importing packaging to use robust specifier matching
    try:
        from packaging.requirements import Requirement

        requirement_cls = Requirement
    except ImportError:
        requirement_cls = None
        # If packaging is missing, we list it as missing since it's in requirements.txt
        missing_packages.append("  - packaging: not installed (required by Upload Assistant)")

    try:
        installed_versions = _installed_versions()
        with Path(requirements_file).open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                # Ignore empty lines, comments or pip flags
                if not line or line.startswith("#") or line.startswith("-"):
                    continue

                # Simple check if packaging is not available
                if requirement_cls is None:
                    parts = line.split("==")
                    req_name = parts[0].strip()
                    req_version = parts[1].strip() if len(parts) > 1 else None

                    # Normalization
                    norm_name = req_name.lower().replace("_", "-").replace(".", "-")
                    if norm_name == "packaging":
                        continue  # Already handled

                    installed_version = installed_versions.get(_normalize_name(req_name))
                    if installed_version is None:
                        missing_packages.append(f"  - {req_name}: not installed (required: {line})")
                    elif req_version and installed_version != req_version:
                        mismatched_versions.append(f"  - {req_name}: installed {installed_version}, required {req_version}")
                    continue

                # If packaging is available, use it for parsing
                try:
                    req = requirement_cls(line)
                    if req.marker is not None and not req.marker.evaluate():
                        continue
                    installed_version = installed_versions.get(_normalize_name(req.name))
                    if installed_version is None:
                        missing_packages.append(f"  - {req.name}: not installed (required: {line})")
                    elif not req.specifier.contains(installed_version, prereleases=True):
                        mismatched_versions.append(f"  - {req.name}: installed {installed_version}, required {req.specifier}")
                except Exception as exc:
                    # Ignore lines with parsing errors (e.g. custom URLs, local paths)
                    logger.debug(f"Failed to parse requirement line '{line}': {exc}", exc_info=True)
                    continue
    except Exception as e:
        # Prevent check failure from crashing the entire app if requirements.txt cannot be read
        print(f"\033[1;33mError checking requirements: {e}\033[0m")
        return

    if missing_packages or mismatched_versions:
        _print_dependency_warning(missing_packages, mismatched_versions)

        # If there are missing packages, we MUST exit because execution will fail anyway
        if missing_packages:
            print("\n\033[1;31mError: Execution halted due to missing packages.\033[0m\n")
            sys.exit(1)

    if stamp is not None:
        _write_cache_stamp(stamp, mismatched_versions)
