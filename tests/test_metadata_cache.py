# ruff: noqa: S101

import asyncio
import json
from pathlib import Path

import pytest

import data.config as config_module
import src.metadata_cache as metadata_cache_module
import src.stats as stats
from src.metadata_cache import cache_for, clear_memory_cache, is_cache_miss, set_run_disabled


def test_default_cache_root_is_the_configured_checkout():
    assert cache_for("").root == Path(config_module.__file__).resolve().parent.parent / "data" / "cache" / "metadata"


def test_metadata_cache_uses_provider_subdirectories_and_ttl(tmp_path):
    async def run():
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("TMDB", "localized", "movie:1:pt-BR", {"title": "Teste"})
        assert await cache.get("tmdb", "localized", "movie:1:pt-BR") == {"title": "Teste"}
        assert len(list((tmp_path / "cache" / "tmdb" / "localized").glob("*.json"))) == 1
        cache_file = next((tmp_path / "cache" / "tmdb" / "localized").glob("*.json"))
        entry = json.loads(cache_file.read_text(encoding="utf-8"))
        entry["expires_at"] = 0
        cache_file.write_text(json.dumps(entry), encoding="utf-8")
        assert is_cache_miss(await cache.get("tmdb", "localized", "movie:1:pt-BR"))

    asyncio.run(run())


def test_metadata_cache_can_be_disabled_for_one_run(tmp_path):
    async def run():
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache"}})
        set_run_disabled(True)
        try:
            await cache.set("imdb", "title", "tt1", {"title": "Ignored"})
            assert is_cache_miss(await cache.get("imdb", "title", "tt1"))
        finally:
            set_run_disabled(False)

    asyncio.run(run())


def test_metadata_cache_uses_defaults_for_invalid_ttls(tmp_path):
    cache = cache_for(
        tmp_path,
        {
            "DEFAULT": {
                "metadata_cache_default_ttl_hours": "invalid",
                "metadata_cache_negative_ttl_minutes": None,
            }
        },
    )

    assert cache.default_ttl == 168 * 3600
    assert cache.negative_ttl == 60 * 60


def test_metadata_cache_l1_hit_avoids_disk_read_and_isolates_mutations(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        original = {"title": "Original", "tags": ["a", "b"], "nested": {"count": 1}}
        await cache.set("tmdb", "movie", "m1", original)

        # Mutating caller's dict after set() must not corrupt L1.
        original["title"] = "MutatedAfterSet"
        original["tags"].append("c")

        disk_reads = 0
        real_read = metadata_cache_module._read_disk_entry

        def counting_read(path):
            nonlocal disk_reads
            disk_reads += 1
            return real_read(path)

        monkeypatch.setattr(metadata_cache_module, "_read_disk_entry", counting_read)

        first = await cache.get("tmdb", "movie", "m1")
        assert first == {"title": "Original", "tags": ["a", "b"], "nested": {"count": 1}}
        assert disk_reads == 0

        # Mutating returned dict must not corrupt L1 for subsequent reads.
        first["title"] = "MutatedAfterGet"
        first["tags"].append("d")
        first["nested"]["count"] = 999

        second = await cache.get("tmdb", "movie", "m1")
        assert second == {"title": "Original", "tags": ["a", "b"], "nested": {"count": 1}}
        assert disk_reads == 0

    asyncio.run(run())


def test_metadata_cache_writes_compact_json(tmp_path):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "compact", {"title": "Compact", "items": [1, 2, 3]})
        cache_file = next((tmp_path / "cache" / "tmdb" / "movie").glob("*.json"))
        raw = cache_file.read_text(encoding="utf-8")
        assert "\n" not in raw
        assert ": " not in raw
        assert ", " not in raw
        assert json.loads(raw)["value"] == {"title": "Compact", "items": [1, 2, 3]}

    asyncio.run(run())


def test_metadata_cache_l1_invalidation_on_set_delete_clear_and_external_delete(tmp_path):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "k1", {"v": 1})
        assert await cache.get("tmdb", "movie", "k1") == {"v": 1}

        # Overwrite via set() updates L1 immediately.
        await cache.set("tmdb", "movie", "k1", {"v": 2})
        assert await cache.get("tmdb", "movie", "k1") == {"v": 2}

        # delete() removes from L1 and disk.
        assert await cache.delete("tmdb", "movie", "k1") is True
        assert is_cache_miss(await cache.get("tmdb", "movie", "k1"))

        # External file deletion invalidates L1.
        await cache.set("tmdb", "movie", "k2", {"v": 3})
        cache_file = next((tmp_path / "cache" / "tmdb" / "movie").glob("*.json"))
        cache_file.unlink()
        assert is_cache_miss(await cache.get("tmdb", "movie", "k2"))

        # clear() removes L1 and disk files for this root only.
        other_cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "other_cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "k3", {"v": 4})
        await other_cache.set("tmdb", "movie", "k3", {"v": 5})
        await cache.clear()
        assert is_cache_miss(await cache.get("tmdb", "movie", "k3"))
        assert await other_cache.get("tmdb", "movie", "k3") == {"v": 5}

    asyncio.run(run())


def test_metadata_cache_l1_lru_eviction(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        monkeypatch.setattr(metadata_cache_module, "_L1_MAX_ENTRIES", 2)
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "k1", {"v": 1})
        await cache.set("tmdb", "movie", "k2", {"v": 2})
        # Touch k1 so k2 becomes least-recently-used.
        assert await cache.get("tmdb", "movie", "k1") == {"v": 1}
        await cache.set("tmdb", "movie", "k3", {"v": 3})

        keys = list(metadata_cache_module._L1_CACHE.keys())
        assert len(keys) == 2
        assert any(k[3] == "k1" for k in keys)
        assert any(k[3] == "k3" for k in keys)
        assert not any(k[3] == "k2" for k in keys)

        # k2 is still readable from disk and repopulates L1.
        assert await cache.get("tmdb", "movie", "k2") == {"v": 2}

    asyncio.run(run())


def test_metadata_cache_skips_thread_dispatch_when_stats_disabled(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        stats.configure_stats({"DEFAULT": {"stats_enabled": False}})
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "fast", {"ok": True})

        thread_calls = 0
        real_to_thread = asyncio.to_thread

        async def counting_to_thread(func, *args, **kwargs):
            nonlocal thread_calls
            thread_calls += 1
            return await real_to_thread(func, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", counting_to_thread)
        assert await cache.get("tmdb", "movie", "fast") == {"ok": True}
        assert thread_calls == 0

    asyncio.run(run())


def test_metadata_cache_get_or_fetch_deduplicates_concurrent_fetches(tmp_path):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        calls = 0

        async def fetcher():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return {"fetched": calls, "items": [1]}

        results = await asyncio.gather(*(cache.get_or_fetch("tmdb", "movie", "sf", fetcher) for _ in range(5)))
        assert calls == 1
        assert all(r == {"fetched": 1, "items": [1]} for r in results)
        # Returned copies must be isolated from each other.
        results[0]["items"].append(2)
        assert results[1]["items"] == [1]

        # Failed fetch propagates and does not poison subsequent calls.
        async def failing_fetcher():
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await cache.get_or_fetch("tmdb", "movie", "err", failing_fetcher)

        assert await cache.get_or_fetch("tmdb", "movie", "err", fetcher) == {"fetched": 2, "items": [1]}

    asyncio.run(run())
