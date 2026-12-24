# ruff: noqa: S101
"""Tests for the pymupdf -> pymupdf-lite migration in scripts/install-seedbox.sh.

The real ``python``/``pip`` are replaced by a bash function that keeps the
simulated environment state in marker files, so nothing is installed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-seedbox.sh"
# Windows' system bash.exe launches WSL and cannot use native temp paths.
_GIT = shutil.which("git")
_GIT_BASH = Path(_GIT).parent.parent / "bin" / "bash.exe" if _GIT and os.name == "nt" else None
BASH = str(_GIT_BASH) if _GIT_BASH and _GIT_BASH.is_file() else shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not available")

# Marker files in the state dir:
#   full       -> the old pymupdf distribution is installed
#   module_ok  -> pymupdf.open is available
#   namespace_only -> leftover files allow a bare import after uninstall
#   fail_install -> the next pip install fails (simulated interruption)
FAKE_PYTHON = r"""
python() {
    printf '%s\n' "$*" >> "$STATE/calls"
    case "$*" in
        "-m pip show pymupdf") [ -f "$STATE/full" ] ;;
        "-c import pymupdf") [ -f "$STATE/module_ok" ] || [ -f "$STATE/namespace_only" ] ;;
        "-c from pymupdf import open") [ -f "$STATE/module_ok" ] ;;
        "-m pip uninstall -y pymupdf") rm -f "$STATE/full" "$STATE/module_ok" ;;
        "-m pip install --force-reinstall --no-deps "*)
            if [ -f "$STATE/fail_install" ]; then
                rm -f "$STATE/fail_install"
                return 1
            fi
            touch "$STATE/module_ok"
            ;;
        *) printf 'unexpected python call: %s\n' "$*" >&2; return 99 ;;
    esac
}
log() { printf '==> %s\n' "$1"; }
"""


def _function_source(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
    assert match, f"{name} not found in {SCRIPT}"
    return match.group(0)


def _run_migration(state: Path, workdir: Path) -> subprocess.CompletedProcess[str]:
    (state / "calls").write_text("", encoding="utf-8")
    script = "set -euo pipefail\n" + FAKE_PYTHON + _function_source("replace_full_pymupdf") + "replace_full_pymupdf\n"
    search_path = os.environ.get("PATH", os.defpath)
    if _GIT_BASH and str(_GIT_BASH) == BASH:
        search_path = os.pathsep.join([str(_GIT_BASH.parent.parent / "usr" / "bin"), search_path])
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT") if key in os.environ}
    env.update({"STATE": state.as_posix(), "PATH": search_path})
    return subprocess.run(  # noqa: S603
        [BASH, "-c", script],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(state: Path) -> list[str]:
    return (state / "calls").read_text(encoding="utf-8").splitlines()


@pytest.fixture
def env(tmp_path: Path) -> tuple[Path, Path]:
    state = tmp_path / "state"
    state.mkdir()
    workdir = tmp_path / "ua"
    workdir.mkdir()
    (workdir / "requirements.txt").write_text("pyimgbox==1.0.7\npymupdf-lite==2.2\npyotp==2.10.0\n", encoding="utf-8")
    return state, workdir


INSTALL = "-m pip install --force-reinstall --no-deps pymupdf-lite==2.2"
UNINSTALL = "-m pip uninstall -y pymupdf"


def test_replaces_old_pymupdf(env: tuple[Path, Path]) -> None:
    state, workdir = env
    (state / "full").touch()
    (state / "module_ok").touch()

    result = _run_migration(state, workdir)

    assert result.returncode == 0, result.stderr
    assert UNINSTALL in _calls(state)
    assert _calls(state)[-1] == INSTALL
    assert (state / "module_ok").exists()


def test_healthy_lite_install_is_left_alone(env: tuple[Path, Path]) -> None:
    state, workdir = env
    (state / "module_ok").touch()

    result = _run_migration(state, workdir)

    assert result.returncode == 0, result.stderr
    assert UNINSTALL not in _calls(state)
    assert INSTALL not in _calls(state)


def test_rerun_after_interrupted_migration_reinstalls_lite(env: tuple[Path, Path]) -> None:
    state, workdir = env
    (state / "full").touch()
    (state / "module_ok").touch()
    (state / "fail_install").touch()
    (state / "namespace_only").touch()

    first = _run_migration(state, workdir)

    # The uninstall ran, the reinstall failed: old metadata is gone and the
    # remaining namespace imports but no longer provides pymupdf.open.
    assert first.returncode != 0
    assert UNINSTALL in _calls(state)
    assert not (state / "full").exists()
    assert not (state / "module_ok").exists()

    second = _run_migration(state, workdir)

    assert second.returncode == 0, second.stderr
    assert UNINSTALL not in _calls(state)
    assert _calls(state)[-1] == INSTALL
    assert (state / "module_ok").exists()


def test_skips_when_requirements_do_not_pin_lite(env: tuple[Path, Path]) -> None:
    state, workdir = env
    (workdir / "requirements.txt").write_text("pymupdf==1.28.2\n", encoding="utf-8")
    (state / "full").touch()

    result = _run_migration(state, workdir)

    assert result.returncode == 0, result.stderr
    assert _calls(state) == []
