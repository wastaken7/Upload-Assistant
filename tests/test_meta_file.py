# ruff: noqa: S101

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.meta import Meta
from src.meta_file import write_meta_file
from src.prep import Prep


def _meta(tmp_path):
    directory = tmp_path / "tmp" / "Fictional.Release"
    directory.mkdir(parents=True)
    return Meta(base_dir=str(tmp_path), uuid=directory.name, path="Fictional.Release"), directory / "meta.json"


def test_initial_snapshot_preserves_existing_meta(tmp_path):
    meta, meta_file = _meta(tmp_path)
    previous = '{"title": "Previous fictional release"}'
    meta_file.write_text(previous, encoding="utf-8")
    prep = Prep.__new__(Prep)
    prep.publish_preview = Mock()

    asyncio.run(prep._publish_initial_webui_snapshot(meta))

    assert meta_file.read_text(encoding="utf-8") == previous
    prep.publish_preview.assert_not_called()


def test_processed_meta_replaces_existing_file(tmp_path):
    meta, meta_file = _meta(tmp_path)
    meta_file.write_text('{"title": "Previous fictional release"}', encoding="utf-8")
    meta.title = "New fictional release"

    asyncio.run(write_meta_file(meta))

    assert json.loads(meta_file.read_text(encoding="utf-8"))["title"] == "New fictional release"
    assert list(meta_file.parent.glob(".meta-*.json")) == []


@pytest.mark.asyncio
async def test_concurrent_save_cannot_overwrite_tracker_acceptance(tmp_path, monkeypatch):
    from src import meta_file

    meta, path = _meta(tmp_path)
    first_write = asyncio.Event()
    resume = asyncio.Event()
    replace = meta_file._replace_with_retry
    serialize = Mock(wraps=meta.to_dict)
    monkeypatch.setattr(meta, "to_dict", serialize)

    async def delay_first(source, destination):
        if not first_write.is_set():
            first_write.set()
            await resume.wait()
        await replace(source, destination)

    monkeypatch.setattr(meta_file, "_replace_with_retry", delay_first)
    older = asyncio.create_task(write_meta_file(meta))
    await first_write.wait()
    meta.tracker_status["TEST"] = {"upload_success": True}
    newer = asyncio.create_task(write_meta_file(meta))
    await asyncio.sleep(0)
    serialize.assert_called_once()
    resume.set()
    await asyncio.gather(older, newer)
    assert json.loads(path.read_bytes())["tracker_status"]["TEST"]["upload_success"]


def test_failed_replace_preserves_existing_meta(tmp_path, monkeypatch):
    meta, meta_file = _meta(tmp_path)
    previous = '{"title": "Previous fictional release"}'
    meta_file.write_text(previous, encoding="utf-8")

    def fail_replace(_source, _destination):
        assert meta_file.read_text(encoding="utf-8") == previous
        raise OSError("replacement failed")

    monkeypatch.setattr("src.meta_file.Path.replace", fail_replace)

    with pytest.raises(OSError, match="replacement failed"):
        asyncio.run(write_meta_file(meta))

    assert meta_file.read_text(encoding="utf-8") == previous
    assert list(meta_file.parent.glob(".meta-*.json")) == []


def test_replace_retries_while_meta_is_locked(tmp_path, monkeypatch):
    meta, meta_file = _meta(tmp_path)
    meta_file.write_text('{"title": "Previous fictional release"}', encoding="utf-8")
    meta.title = "New fictional release"
    original_replace = Path.replace
    calls = []

    def locked_once(source, destination):
        calls.append(destination)
        if len(calls) == 1:
            raise PermissionError("file in use")
        return original_replace(source, destination)

    monkeypatch.setattr("src.meta_file.Path.replace", locked_once)
    monkeypatch.setattr("src.meta_file._REPLACE_RETRY_DELAY", 0)

    asyncio.run(write_meta_file(meta))

    assert len(calls) == 2
    assert json.loads(meta_file.read_text(encoding="utf-8"))["title"] == "New fictional release"
    assert list(meta_file.parent.glob(".meta-*.json")) == []


def test_write_meta_file_serializes_before_yielding_to_thread(tmp_path, monkeypatch):
    meta, meta_file = _meta(tmp_path)
    meta.tracker_status = {"ALPHA": {"status": "pending"}}
    original_to_thread = asyncio.to_thread
    observed_args = []

    async def recording_to_thread(func, *args, **kwargs):
        observed_args.append((func, args))
        # Mutate nested structures after write_meta_file yields to the worker thread.
        meta.tracker_status["BETA"] = {"status": "uploaded"}
        meta.tracker_status["ALPHA"]["status"] = "mutated"
        return await original_to_thread(func, *args, **kwargs)

    monkeypatch.setattr("src.meta_file.asyncio.to_thread", recording_to_thread)

    asyncio.run(write_meta_file(meta))

    assert len(observed_args) == 1
    _func, args = observed_args[0]
    assert isinstance(args[0], str)
    written = json.loads(meta_file.read_text(encoding="utf-8"))
    assert written["tracker_status"] == {"ALPHA": {"status": "pending"}}
    assert list(meta_file.parent.glob(".meta-*.json")) == []
