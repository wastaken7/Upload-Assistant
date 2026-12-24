# ruff: noqa: S101
import importlib.metadata
import os

import packaging.markers

from src import check_requirements


def test_check_dependencies_skips_requirement_with_nonmatching_marker(tmp_path, monkeypatch, capsys):
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (tmp_path / "requirements.txt").write_text('pywinpty==3.0.5 ; sys_platform == "win32"\n', encoding="utf-8")
    monkeypatch.setattr(check_requirements, "__file__", str(source_dir / "check_requirements.py"))
    monkeypatch.setattr(check_requirements, "_cache_path", lambda: tmp_path / "state" / ".deps_check_cache.json")

    environment = packaging.markers.default_environment()
    environment["sys_platform"] = "linux"
    monkeypatch.setattr(packaging.markers, "default_environment", lambda: environment)

    def missing_pywinpty(name):
        assert name == "pywinpty"
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(check_requirements.importlib.metadata, "version", missing_pywinpty)

    check_requirements.check_dependencies()

    assert capsys.readouterr().out == ""


def test_check_dependencies_uses_cache_and_invalidates_on_change(tmp_path, monkeypatch, capsys):
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("demo-pkg==1.0.0\n", encoding="utf-8")
    cache_file = tmp_path / "state" / ".deps_check_cache.json"

    monkeypatch.setattr(check_requirements, "__file__", str(source_dir / "check_requirements.py"))
    monkeypatch.setattr(check_requirements, "_cache_path", lambda: cache_file)
    site_mtime = 1000
    monkeypatch.setattr(
        check_requirements,
        "_sys_path_stamp",
        lambda: (["/fake/site-packages"], {"/fake/site-packages": site_mtime}),
    )

    scan_calls = 0

    def fake_installed():
        nonlocal scan_calls
        scan_calls += 1
        return {"demo-pkg": "1.0.0"}

    monkeypatch.setattr(check_requirements, "_installed_versions", fake_installed)

    # First run scans and writes cache stamp.
    check_requirements.check_dependencies()
    assert scan_calls == 1
    assert cache_file.is_file()
    assert capsys.readouterr().out == ""

    # Second run with unchanged stamp skips scanning completely.
    check_requirements.check_dependencies()
    assert scan_calls == 1
    assert capsys.readouterr().out == ""

    # Changing site-packages mtime invalidates cache and re-scans.
    site_mtime = 2000
    check_requirements.check_dependencies()
    assert scan_calls == 2

    # Changing requirements.txt invalidates cache and re-scans.
    req_file.write_text("demo-pkg==1.0.0\n# updated\n", encoding="utf-8")
    check_requirements.check_dependencies()
    assert scan_calls == 3


def test_check_dependencies_invalidates_cache_on_non_site_packages_sys_path_change(tmp_path, monkeypatch, capsys):
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("demo-pkg==1.0.0\n", encoding="utf-8")
    cache_file = tmp_path / "state" / ".deps_check_cache.json"

    custom_dir = tmp_path / "custom_pythonpath"
    custom_dir.mkdir()
    extra_dir = tmp_path / "target_libs"
    extra_dir.mkdir()
    missing_dir = tmp_path / "missing_entry"
    zip_file = tmp_path / "bundled.zip"
    zip_file.write_bytes(b"zip")

    fake_sys_path = [str(custom_dir), str(missing_dir), str(zip_file)]
    monkeypatch.setattr(check_requirements, "__file__", str(source_dir / "check_requirements.py"))
    monkeypatch.setattr(check_requirements, "_cache_path", lambda: cache_file)
    monkeypatch.setattr(check_requirements.sys, "path", fake_sys_path)

    scan_calls = 0

    def fake_installed():
        nonlocal scan_calls
        scan_calls += 1
        return {"demo-pkg": "1.0.0"}

    monkeypatch.setattr(check_requirements, "_installed_versions", fake_installed)

    stamp = check_requirements._build_stamp(req_file)
    assert stamp is not None
    assert str(custom_dir.resolve()) in stamp["sys_path"]
    assert str(custom_dir.resolve()) in stamp["sys_path_mtimes"]
    assert str(missing_dir.resolve()) in stamp["sys_path"]
    assert str(missing_dir.resolve()) not in stamp["sys_path_mtimes"]
    assert str(zip_file.resolve()) in stamp["sys_path"]
    assert str(zip_file.resolve()) not in stamp["sys_path_mtimes"]

    # First run scans and caches; second run hits cache.
    check_requirements.check_dependencies()
    assert scan_calls == 1
    check_requirements.check_dependencies()
    assert scan_calls == 1

    # Updating mtime on a non-site-packages directory invalidates cache.
    orig_ns = custom_dir.stat().st_mtime_ns
    os.utime(custom_dir, ns=(orig_ns + 1_000_000_000, orig_ns + 1_000_000_000))
    check_requirements.check_dependencies()
    assert scan_calls == 2

    # Adding a directory to sys.path invalidates cache.
    fake_sys_path.append(str(extra_dir))
    check_requirements.check_dependencies()
    assert scan_calls == 3

    # Reordering sys.path invalidates cache.
    fake_sys_path.reverse()
    check_requirements.check_dependencies()
    assert scan_calls == 4
    assert capsys.readouterr().out == ""


def test_check_dependencies_caches_version_warnings_but_never_missing(tmp_path, monkeypatch, capsys):
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    req_file = tmp_path / "requirements.txt"
    req_file.write_text("demo-pkg==2.0.0\n", encoding="utf-8")
    cache_file = tmp_path / "state" / ".deps_check_cache.json"

    monkeypatch.setattr(check_requirements, "__file__", str(source_dir / "check_requirements.py"))
    monkeypatch.setattr(check_requirements, "_cache_path", lambda: cache_file)
    monkeypatch.setattr(
        check_requirements,
        "_sys_path_stamp",
        lambda: (["/fake/site-packages"], {"/fake/site-packages": 1000}),
    )

    scan_calls = 0

    def fake_installed_mismatch():
        nonlocal scan_calls
        scan_calls += 1
        return {"demo-pkg": "1.5.0"}

    monkeypatch.setattr(check_requirements, "_installed_versions", fake_installed_mismatch)

    check_requirements.check_dependencies()
    first_out = capsys.readouterr().out
    assert "Mismatched/Outdated Versions" in first_out
    assert scan_calls == 1

    # Warm hit replays the warning without rescanning installed packages.
    check_requirements.check_dependencies()
    second_out = capsys.readouterr().out
    assert "Mismatched/Outdated Versions" in second_out
    assert scan_calls == 1

    # Missing packages must exit(1) and never leave a valid cache stamp for that state.
    cache_file.unlink()
    monkeypatch.setattr(check_requirements, "_installed_versions", lambda: {})
    try:
        check_requirements.check_dependencies()
        raise AssertionError("Expected SystemExit for missing package")
    except SystemExit as exc:
        assert exc.code == 1
    assert not cache_file.exists()
