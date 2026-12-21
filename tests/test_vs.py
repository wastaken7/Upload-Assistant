import contextlib
import importlib.util
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace


def _load_vs_module(monkeypatch, fake_oxipng):
    monkeypatch.setitem(sys.modules, "vapoursynth", SimpleNamespace(core=SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "awsmfunc", SimpleNamespace(DynamicTonemap=None, ScreenGen=None, zresize=None))
    monkeypatch.setitem(sys.modules, "oxipng", fake_oxipng)
    spec = importlib.util.spec_from_file_location("test_vs_module", Path(__file__).parents[1] / "src/vs.py")
    assert spec is not None and spec.loader is not None  # noqa: S101
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_optimize_images_runs_oxipng_in_parallel(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    images = [tmp_path / f"0{i}a.png" for i in range(1, 5)]
    for image in images:
        image.write_bytes(b"png")

    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    barrier = threading.Barrier(2, timeout=2.0)
    calls: list[tuple[Path, int]] = []
    lock = threading.Lock()
    waiters = 0
    barrier_passed = False

    def fake_optimize(path: Path, level: int = 3) -> None:
        nonlocal barrier_passed, waiters
        with lock:
            should_wait = waiters < 2
            if should_wait:
                waiters += 1
        if should_wait:
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait()
                with lock:
                    barrier_passed = True
        with lock:
            calls.append((Path(path), level))

    module = _load_vs_module(monkeypatch, SimpleNamespace(optimize=fake_optimize))

    module.optimize_images(images, {"optimize_images": True})

    assert len(calls) == 4  # noqa: S101
    assert {p for p, _ in calls} == set(images)  # noqa: S101
    assert all(level == 3 for _, level in calls)  # noqa: S101
    assert barrier_passed  # noqa: S101


def test_optimize_images_single_path_and_error_isolation(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    good = tmp_path / "01a.png"
    bad = tmp_path / "02a.png"
    missing = tmp_path / "03a.png"
    good.write_bytes(b"png")
    bad.write_bytes(b"png")

    optimized: list[Path] = []
    lock = threading.Lock()

    def fake_optimize(path: Path, level: int = 3) -> None:
        _ = level
        if Path(path) == bad:
            raise RuntimeError("corrupt png")
        with lock:
            optimized.append(Path(path))

    module = _load_vs_module(monkeypatch, SimpleNamespace(optimize=fake_optimize))

    # Single path backward compatibility
    module.optimize_images(good, {"optimize_images": True})
    assert optimized == [good]  # noqa: S101

    # Batch skips missing files and isolates per-image errors
    optimized.clear()
    module.optimize_images([good, bad, missing], {"optimize_images": True})
    assert optimized == [good]  # noqa: S101

    # Disabled config does nothing
    optimized.clear()
    module.optimize_images([good], {"optimize_images": False})
    assert optimized == []  # noqa: S101


def test_optimize_images_deduplicates_paths(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    first = tmp_path / "01a.png"
    second = tmp_path / "02a.png"
    first.write_bytes(b"png")
    second.write_bytes(b"png")

    calls: list[Path] = []
    lock = threading.Lock()

    def fake_optimize(path: Path, level: int = 3) -> None:
        _ = level
        with lock:
            calls.append(Path(path))

    module = _load_vs_module(monkeypatch, SimpleNamespace(optimize=fake_optimize))

    module.optimize_images(
        [first, str(first), tmp_path / "." / "01a.png", second, first, str(second)],
        {"optimize_images": True},
    )

    assert len(calls) == 2  # noqa: S101
    assert {p.resolve() for p in calls} == {first.resolve(), second.resolve()}  # noqa: S101

    # All-duplicate input resolves to a single unique optimize call
    calls.clear()
    module.optimize_images([first, str(first), tmp_path / "." / "01a.png"], {"optimize_images": True})
    assert len(calls) == 1  # noqa: S101
    assert calls[0].resolve() == first.resolve()  # noqa: S101
