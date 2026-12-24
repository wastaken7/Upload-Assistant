# ruff: noqa: S101
"""Startup and Meta fast-path checks: deferred args imports and Meta copying."""

import argparse
import copy
import os
import subprocess
import sys
from dataclasses import MISSING, fields
from pathlib import Path

import pytest

import src.args as args_module
from src import audible, bluray_com
from src.app_paths import STATE_DIR
from src.meta import Meta

REPO_ROOT = Path(__file__).resolve().parents[1]

AUDIBLE_URL = "https://www.audible.com/pd/Example-Audiobook/B0ABCDEF12?ref=x"
BLURAY_URL = "http://blu-ray.com/movies/Example-Series-Blu-ray/123456"


def _run_isolated(code: str) -> str:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    return result.stdout.strip()


def test_importing_args_does_not_import_heavy_url_modules() -> None:
    out = _run_isolated("import sys, src.args; print('src.audible' in sys.modules, 'src.bluray_com' in sys.modules)")
    assert out == "False False"


def test_normalizers_import_lazily_and_match_originals_in_fresh_process() -> None:
    code = (
        "import sys, src.args as a\n"
        f"print(a.normalize_audible_url({AUDIBLE_URL!r}))\n"
        f"print(a.normalize_bluray_url({BLURAY_URL!r}))\n"
        "print('src.audible' in sys.modules, 'src.bluray_com' in sys.modules)\n"
    )
    lines = _run_isolated(code).splitlines()
    assert lines == [
        audible.normalize_audible_url(AUDIBLE_URL),
        bluray_com.normalize_bluray_url(BLURAY_URL),
        "True True",
    ]


@pytest.mark.parametrize(
    ("wrapper", "original", "good", "bad"),
    [
        (args_module.normalize_audible_url, audible.normalize_audible_url, AUDIBLE_URL, "http://www.audible.com/pd/B0ABCDEF12"),
        (args_module.normalize_bluray_url, bluray_com.normalize_bluray_url, BLURAY_URL, "https://example.com/movies/x/1/"),
    ],
)
def test_wrappers_behave_like_originals(wrapper, original, good, bad) -> None:
    assert wrapper(good) == original(good)
    with pytest.raises(ValueError) as wrapped_err:
        wrapper(bad)
    with pytest.raises(ValueError) as original_err:
        original(bad)
    assert str(wrapped_err.value) == str(original_err.value)
    # argparse names the type callable in its error message.
    assert wrapper.__name__ == original.__name__


def test_argparse_error_still_names_normalizer(capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser(prog="upload.py")
    parser.add_argument("--audible-url", type=args_module.normalize_audible_url)
    assert parser.parse_args(["--audible-url", AUDIBLE_URL]).audible_url == audible.normalize_audible_url(AUDIBLE_URL)
    with pytest.raises(SystemExit):
        parser.parse_args(["--audible-url", "not-a-url"])
    assert "invalid normalize_audible_url value" in capsys.readouterr().err


def _expected_default(f):
    if f.default is not MISSING:
        return f.default
    if f.default_factory is not MISSING:
        return f.default_factory()
    return None


def test_meta_defaults_match_field_declarations() -> None:
    meta = Meta()
    for f in fields(Meta):
        expected = _expected_default(f)
        if f.name == "base_dir":
            expected = str(STATE_DIR)
        assert getattr(meta, f.name) == expected, f.name
        if f.default_factory is not MISSING and f.name != "base_dir":
            assert type(getattr(meta, f.name)) is type(expected), f.name


def test_meta_mutable_defaults_are_isolated() -> None:
    first, second = Meta(), Meta()
    for f in fields(Meta):
        value = getattr(first, f.name)
        if isinstance(value, (list, dict)):
            assert value is not getattr(second, f.name), f.name
    first.audio_languages.append("en")
    first.bdinfo["x"] = 1
    assert second.audio_languages == []
    assert second.bdinfo == {}


def test_meta_deepcopy_preserves_fields_and_isolates_mutables() -> None:
    meta = Meta(
        {"name": "Example", "audio_languages": ["en"], "bdinfo": {"files": [{"file": "a"}]}, "aither_trumpable": None},
        tracker_ids={"BLU": 5},
    )
    meta.audible_authors.append({"name": "Author"})
    clone = copy.deepcopy(meta)

    assert type(clone) is Meta
    for f in fields(Meta):
        original = getattr(meta, f.name)
        if original is None:
            # None fields come back as their defaults, matching Meta(meta.to_dict()).
            assert getattr(clone, f.name) == getattr(Meta(meta.to_dict()), f.name), f.name
        else:
            assert getattr(clone, f.name) == original, f.name
    assert clone.aither_trumpable == []
    assert clone.tracker_ids == {"BLUTOPIA": "5"}
    assert clone.get_tracker_id("BLU") == "5"
    assert clone.to_dict() == Meta(copy.deepcopy(meta.to_dict())).to_dict()

    clone.audio_languages.append("fr")
    clone.bdinfo["files"][0]["file"] = "b"
    clone.audible_authors[0]["name"] = "Other"
    assert meta.audio_languages == ["en"]
    assert meta.bdinfo == {"files": [{"file": "a"}]}
    assert meta.audible_authors == [{"name": "Author"}]
    assert meta.copy().to_dict() == clone.to_dict() | {
        "audio_languages": ["en"],
        "bdinfo": {"files": [{"file": "a"}]},
        "audible_authors": [{"name": "Author"}],
    }


def test_meta_deepcopy_shares_memo_for_repeated_objects() -> None:
    shared = ["x"]
    meta = Meta(audio_languages=shared, xxx_performers=shared)
    clone = copy.deepcopy(meta)
    assert clone.audio_languages is clone.xxx_performers
    assert clone.audio_languages is not shared


def test_meta_deepcopy_restores_empty_base_dir() -> None:
    meta = Meta()
    meta.base_dir = ""
    assert copy.deepcopy(meta).base_dir == str(STATE_DIR)
