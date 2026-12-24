# ruff: noqa: S101

import asyncio
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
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


def test_concurrent_fetches_never_await_a_foreign_loop(tmp_path):
    cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache"}})

    async def other_fetch():
        return {"loop": "other"}

    async def first_fetch():
        other = await asyncio.to_thread(asyncio.run, cache.get_or_fetch("tmdb", "movie", "same", other_fetch))
        assert other == {"loop": "other"}
        return {"loop": "first"}

    assert asyncio.run(cache.get_or_fetch("tmdb", "movie", "same", first_fetch)) == {"loop": "first"}


def test_metadata_cache_leader_cancellation_does_not_poison_waiters(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        started = asyncio.Event()
        waiter_joined = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        flight_key = (asyncio.get_running_loop(), cache._l1_key("tmdb", "movie", "cancel-shared"))
        real_shield = asyncio.shield

        def tracking_shield(arg):
            shielded = real_shield(arg)
            inflight = metadata_cache_module._INFLIGHT.get(flight_key)
            if inflight is not None and inflight.waiters >= 2:
                waiter_joined.set()
            return shielded

        monkeypatch.setattr(asyncio, "shield", tracking_shield)

        async def fetcher():
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return {"fetched": calls, "items": [1]}

        leader = asyncio.create_task(cache.get_or_fetch("tmdb", "movie", "cancel-shared", fetcher))
        await started.wait()

        waiter = asyncio.create_task(cache.get_or_fetch("tmdb", "movie", "cancel-shared", fetcher))
        await asyncio.wait_for(waiter_joined.wait(), timeout=1.0)

        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader

        release.set()
        assert await waiter == {"fetched": 1, "items": [1]}
        assert calls == 1
        assert flight_key not in metadata_cache_module._INFLIGHT

        # Cancelling the sole caller cancels the underlying fetch and allows a clean retry.
        sole_started = asyncio.Event()
        sole_cancelled = asyncio.Event()
        sole_calls = 0

        async def sole_fetcher():
            nonlocal sole_calls
            sole_calls += 1
            sole_started.set()
            if sole_calls == 1:
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    sole_cancelled.set()
                    raise
            return {"fetched": sole_calls}

        sole = asyncio.create_task(cache.get_or_fetch("tmdb", "movie", "cancel-sole", sole_fetcher))
        await sole_started.wait()
        sole.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sole
        await asyncio.wait_for(sole_cancelled.wait(), timeout=1.0)
        assert await cache.get_or_fetch("tmdb", "movie", "cancel-sole", sole_fetcher) == {"fetched": 2}

    asyncio.run(run())


def test_metadata_cache_disk_lock_and_temp_files_for_relative_and_resolved_paths(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        monkeypatch.chdir(tmp_path)
        relative_cache = cache_for(Path(), {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        resolved_cache = cache_for(tmp_path.resolve(), {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})

        rel_key = relative_cache._l1_key("tmdb", "movie", "same-key")
        res_key = resolved_cache._l1_key("tmdb", "movie", "same-key")
        assert relative_cache._path("tmdb", "movie", "same-key") != resolved_cache._path("tmdb", "movie", "same-key")
        assert rel_key == res_key
        assert metadata_cache_module._disk_lock_for(rel_key) is metadata_cache_module._disk_lock_for(res_key)

        await asyncio.gather(*((relative_cache if i % 2 == 0 else resolved_cache).set("tmdb", "movie", "same-key", {"v": i}) for i in range(12)))
        cached = await resolved_cache.get("tmdb", "movie", "same-key")
        assert isinstance(cached, dict) and isinstance(cached.get("v"), int)
        cache_dir = tmp_path / "cache" / "tmdb" / "movie"
        assert list(cache_dir.glob("*.tmp.*")) == []

    asyncio.run(run())


def test_metadata_cache_set_snapshots_value_before_worker_thread_mutation(tmp_path, monkeypatch):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        loop = asyncio.get_running_loop()
        write_started = asyncio.Event()
        allow_finish = threading.Event()
        real_write = metadata_cache_module._write_disk_entry

        def gated_write(path, serialized):
            loop.call_soon_threadsafe(write_started.set)
            assert allow_finish.wait(timeout=2.0)
            return real_write(path, serialized)

        monkeypatch.setattr(metadata_cache_module, "_write_disk_entry", gated_write)

        payload = {"title": "Original", "tags": ["a"]}
        set_task = asyncio.create_task(cache.set("tmdb", "movie", "snap", payload))
        await asyncio.wait_for(write_started.wait(), timeout=2.0)

        payload["title"] = "MutatedDuringWrite"
        payload["tags"].append("mutated")
        allow_finish.set()
        await set_task

        assert await cache.get("tmdb", "movie", "snap") == {"title": "Original", "tags": ["a"]}

    asyncio.run(run())


def test_metadata_cache_l1_invalidates_on_same_mtime_same_size_atomic_replace(tmp_path):
    async def run():
        clear_memory_cache()
        cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
        await cache.set("tmdb", "movie", "atomic", {"v": "aaaa"})
        assert await cache.get("tmdb", "movie", "atomic") == {"v": "aaaa"}

        cache_file = next((tmp_path / "cache" / "tmdb" / "movie").glob("*.json"))
        orig_stat = cache_file.stat()
        orig_text = cache_file.read_text(encoding="utf-8")
        new_text = orig_text.replace('"aaaa"', '"bbbb"')
        assert len(new_text.encode("utf-8")) == orig_stat.st_size

        replacement = cache_file.with_suffix(".replace.tmp")
        replacement.write_text(new_text, encoding="utf-8")
        os.utime(replacement, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
        replacement.replace(cache_file)

        new_stat = cache_file.stat()
        assert new_stat.st_mtime_ns == orig_stat.st_mtime_ns
        assert new_stat.st_size == orig_stat.st_size
        assert (new_stat.st_ino, new_stat.st_ctime_ns) != (orig_stat.st_ino, orig_stat.st_ctime_ns)

        assert await cache.get("tmdb", "movie", "atomic") == {"v": "bbbb"}

    asyncio.run(run())


def test_metadata_cache_inflight_thread_safe_across_concurrent_loops(tmp_path):
    clear_memory_cache()
    cache = cache_for(tmp_path, {"DEFAULT": {"metadata_cache_dir": "cache", "metadata_cache_default_ttl_hours": 1}})
    worker_count = 6
    barrier = threading.Barrier(worker_count)

    async def fetch_value(worker_id: int, step: int) -> dict[str, int]:
        await asyncio.sleep(0)
        return {"worker": worker_id, "step": step}

    def worker(worker_id: int) -> list[dict[str, int]]:
        barrier.wait()
        outputs: list[dict[str, int]] = []
        for step in range(8):

            async def run_one(cur_step: int = step) -> dict[str, int]:
                key = f"k-{worker_id}-{cur_step}"
                results = await asyncio.gather(
                    cache.get_or_fetch("tmdb", "movie", key, lambda: fetch_value(worker_id, cur_step)),
                    cache.get_or_fetch("tmdb", "movie", key, lambda: fetch_value(worker_id, cur_step)),
                )
                assert results[0] == results[1] == {"worker": worker_id, "step": cur_step}
                return results[0]

            outputs.append(asyncio.run(run_one()))
        return outputs

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = [pool.submit(worker, wid) for wid in range(worker_count)]
        all_outputs = [future.result() for future in futures]

    assert all(len(items) == 8 for items in all_outputs)
    assert len(metadata_cache_module._INFLIGHT) == 0
