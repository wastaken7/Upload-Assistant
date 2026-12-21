# ruff: noqa: S101

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from web_ui import config_store, security
from web_ui import context as webui_context
from web_ui.routes.config import config_options
from web_ui.server import app


def test_repeated_metadata_reads_share_parse_but_isolate_request_edits(tmp_path: Path) -> None:
    example = tmp_path / "example.py"
    example.write_text('config = {\n    # --- GENERAL ---\n    # Original help\n    "enabled": True,\n}\n', encoding="utf-8")
    with patch.object(config_store.ast, "parse", wraps=config_store.ast.parse) as parse:
        comments, headings = config_store._extract_example_metadata(example)
        comments["enabled"].append("private request help")
        comments["custom"] = ["request-specific field"]
        headings.clear()
        assert config_store._extract_example_metadata(example) == ({"enabled": ["Original help"]}, {"enabled": "GENERAL"})
        assert parse.call_count == 1


def test_metadata_refreshes_after_equal_size_edit_with_original_timestamp(tmp_path: Path) -> None:
    example = tmp_path / "example.py"
    source = 'config = {\n    # First\n    "field": True,\n}\n'
    example.write_text(source, encoding="utf-8")
    original = example.stat()
    assert config_store._extract_example_metadata(example)[0]["field"] == ["First"]
    example.write_text(source.replace("First", "Other"), encoding="utf-8")
    os.utime(example, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert config_store._extract_example_metadata(example)[0]["field"] == ["Other"]


def test_metadata_requires_readable_current_source(tmp_path: Path) -> None:
    example = tmp_path / "example.py"
    example.write_text("config = {'visible': True}", encoding="utf-8")
    assert "visible" in config_store._extract_example_metadata(example)[0]
    with patch.object(Path, "read_text", side_effect=PermissionError), pytest.raises(PermissionError):
        config_store._extract_example_metadata(example)
    example.write_text("config = {", encoding="utf-8")
    with pytest.raises(SyntaxError):
        config_store._extract_example_metadata(example)
    example.unlink()
    assert config_store._extract_example_metadata(example) == ({}, {})


def test_config_options_rechecks_access_and_redaction_with_warm_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "example_config.py").write_text("config = {'DEFAULT': {'tmdb_api': ''}}", encoding="utf-8")
    (data_dir / "config.py").write_text("config = {'DEFAULT': {'tmdb_api': 'test-only-value'}}", encoding="utf-8")
    monkeypatch.setattr(webui_context, "CODE_DIR", tmp_path)
    monkeypatch.setattr(webui_context, "STATE_DIR", tmp_path)
    guards = ["_is_authenticated", "_verify_same_origin", "_verify_csrf_header"]
    for guard in guards:
        monkeypatch.setattr(security, guard, lambda: True)
    with app.test_request_context("/api/config_options"):
        for _ in range(2):
            response = app.make_response(config_options())
            assert response.status_code == 200
            assert config_store.REDACTED_PLACEHOLDER in response.get_data(as_text=True)
            assert "test-only-value" not in response.get_data(as_text=True)
        for guard, expected_status in zip(guards, [401, 403, 403], strict=True):
            with monkeypatch.context() as denied:
                denied.setattr(security, guard, lambda: False)
                assert app.make_response(config_options()).status_code == expected_status
