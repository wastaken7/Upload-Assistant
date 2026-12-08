# ruff: noqa: S101
from pathlib import Path

from bin.binary_cache import remove_stale_version_markers


def _touch(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_text("x", encoding="utf-8")


def test_removes_only_old_version_markers(tmp_path: Path) -> None:
    _touch(tmp_path, "tool.exe", "LICENSE", "README.md", "v1.0.0", "v1.1.0", "v1.2.0", "26.01", "notes-v1.0")
    (tmp_path / "v0.9.0").mkdir()

    remove_stale_version_markers(tmp_path, "v1.2.0")

    assert sorted(p.name for p in tmp_path.iterdir()) == ["LICENSE", "README.md", "notes-v1.0", "tool.exe", "v0.9.0", "v1.2.0"]


def test_prefix_limits_matches(tmp_path: Path) -> None:
    _touch(tmp_path, "pesto.exe", "pesto-v0.11.0", "pesto-v0.12.0", "v1.0.0", "version_9.0")
    (tmp_path / "dvd").mkdir()

    remove_stale_version_markers(tmp_path, "pesto-v0.12.0", prefix="pesto-")

    assert sorted(p.name for p in tmp_path.iterdir()) == ["dvd", "pesto-v0.12.0", "pesto.exe", "v1.0.0", "version_9.0"]


def test_missing_folder_is_ignored(tmp_path: Path) -> None:
    remove_stale_version_markers(tmp_path / "missing", "v1.0.0")
