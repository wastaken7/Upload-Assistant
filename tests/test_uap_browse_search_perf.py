# ruff: noqa: S101
"""Browse search speedups keep the walk's results, budget and safety checks."""

import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import web_ui.extensions as webui_extensions
import web_ui.paths as webui_paths
import web_ui.routes.browse as browse_routes
import web_ui.security as webui_security
import web_ui.server as server


@pytest.fixture(autouse=True)
def fresh_cache():
    browse_routes.clear_browse_search_cache()
    yield
    browse_routes.clear_browse_search_cache()


@pytest.fixture
def media(tmp_path):
    root = tmp_path / "media"
    root.mkdir()
    return root


@pytest.fixture
def browser(media, monkeypatch):
    monkeypatch.setattr(webui_paths, "_get_browse_roots", lambda: [str(media)])
    monkeypatch.setattr(webui_security, "_is_authenticated", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_same_origin", lambda: True)
    monkeypatch.setattr(webui_extensions.limiter, "enabled", False)
    return server.app.test_client()


@pytest.fixture
def scans(monkeypatch):
    """Record every directory enumeration, from any thread."""
    visited: list[Path] = []
    lock = threading.Lock()
    original = os.scandir

    def record(path):
        # POSIX shutil.rmtree uses scandir with an open directory descriptor.
        if not isinstance(path, int):
            with lock:
                visited.append(Path(path))
        return original(path)

    monkeypatch.setattr(os, "scandir", record)
    return visited


def search(browser, q, **params):
    response = browser.get("/api/browse_search", query_string={"q": q, **params})
    assert response.status_code == 200, response.json
    return response.json


def names(result):
    return [item["name"] for item in result["items"]]


def reference_matches(query, name):
    """The pre-optimisation matcher: whole-word ordered subsequence."""
    split = webui_paths._BROWSE_SEARCH_SEP_RE.split
    query_tokens = [t for t in split(query.lower()) if t]
    name_tokens = [t for t in split(name.lower()) if t]
    position = 0
    for token in query_tokens:
        while position < len(name_tokens) and name_tokens[position] != token:
            position += 1
        if position == len(name_tokens):
            return False
        position += 1
    return True


def build_library(root, shows=6, seasons=3, episodes=8):
    for show in range(shows):
        for season in range(1, seasons + 1):
            folder = root / f"Fictional Show {show:02d}" / f"Season {season:02d}"
            folder.mkdir(parents=True)
            for episode in range(1, episodes + 1):
                (folder / f"Fictional.Show.{show:02d}.S{season:02d}E{episode:02d}.1080p.WEB-DL.mkv").touch()
                (folder / f"Fictional.Show.{show:02d}.S{season:02d}E{episode:02d}.nfo").touch()


NAMES = [
    "Movie.2020.1080p.mkv",
    "movie-2020_remux.mkv",
    "2020 Movie.mkv",
    "Moviestar 2020.mkv",
    "The Movie (2020).mkv",
    "movie..2020...mkv",
    "MOVIE_2020.txt",
    "unrelated.mkv",
    "movie 20201.mkv",
]


@pytest.mark.parametrize("query", ["movie 2020", "Movie", "2020", "movie.2020.mkv", "star", "(2020)"])
def test_prefilter_keeps_whole_word_ordered_matching(browser, media, query):
    for name in NAMES:
        (media / name).touch()
    expected = sorted((n for n in NAMES if reference_matches(query, n)), key=str.lower)
    assert names(search(browser, query, max_results=500)) == expected


def test_folders_sort_before_files_and_desc_filter(browser, media):
    (media / "b movie").mkdir()
    (media / "A Movie").mkdir()
    (media / "b movie" / "a movie.mkv").touch()
    (media / "b movie" / "c movie.nfo").touch()
    (media / "movie.txt").touch()
    assert names(search(browser, "movie")) == ["A Movie", "b movie", "a movie.mkv", "c movie.nfo", "movie.txt"]
    assert names(search(browser, "movie", filter="desc")) == ["A Movie", "b movie", "c movie.nfo", "movie.txt"]


def test_hidden_entries_are_excluded_and_not_entered(browser, media, scans):
    for name in [".hidden", "$RECYCLE.BIN", "System Volume Information"]:
        (media / name).mkdir()
        (media / name / "movie inside.mkv").touch()
    (media / ".movie.mkv").touch()
    (media / "movie.mkv").touch()
    assert names(search(browser, "movie")) == ["movie.mkv"]
    assert scans == [media]
    # Cached listings keep the same exclusions.
    assert names(search(browser, "movie")) == ["movie.mkv"]


def test_scope_confines_results(browser, media):
    (media / "A" / "movie").mkdir(parents=True)
    (media / "B" / "movie").mkdir(parents=True)
    # Warm the whole-root index first; the scope must not reuse it.
    assert len(search(browser, "movie")["items"]) == 2
    result = search(browser, "movie", path=str(media / "A"))
    assert [item["path"] for item in result["items"]] == [str(media / "A" / "movie")]


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows junction creation")
def test_junctions_are_listed_but_not_descended(browser, media, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "movie secret.mkv").touch()
    (media / "Movie").mkdir()
    (media / "Movie" / "movie.mkv").touch()
    escaping = media / "movie escape"
    internal = media / "movie alias"
    for link, target in [(escaping, outside), (internal, media / "Movie")]:
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)  # noqa: S603,S607
    try:
        for _ in range(2):  # cold, then cached
            paths = [item["path"] for item in search(browser, "movie")["items"]]
            assert str(internal) in paths
            assert not any(Path(p).is_relative_to(escaping) for p in paths)
            assert str(internal / "movie.mkv") not in paths
    finally:
        escaping.rmdir()
        internal.rmdir()


def test_symlinks_are_not_descended(browser, media, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "movie secret.mkv").touch()
    link = media / "movie link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires OS permission")
    for _ in range(2):
        paths = [item["path"] for item in search(browser, "movie")["items"]]
        assert not any(Path(p).is_relative_to(link) for p in paths)


def test_refined_query_reuses_listings_without_rescanning(browser, media, scans):
    build_library(media)
    cold = search(browser, "fictional show", max_results=500)
    assert scans
    scans.clear()
    refined = search(browser, "fictional show 03 s02e04", max_results=500)
    assert scans == []
    assert names(refined) == ["Fictional.Show.03.S02E04.1080p.WEB-DL.mkv", "Fictional.Show.03.S02E04.nfo"]
    assert search(browser, "fictional show", max_results=500) == cold
    assert scans == []


def test_cached_results_equal_uncached_results(browser, media):
    build_library(media)
    queries = ["fictional", "show 02", "s01e03", "season 02", "1080p web dl", "nomatch"]
    for limit in [5, 50, 500]:
        cached = [search(browser, q, max_results=limit) for q in queries]
        uncached = []
        for q in queries:
            browse_routes.clear_browse_search_cache()
            uncached.append(search(browser, q, max_results=limit))
        assert cached == uncached


def test_budget_stopped_search_resumes_with_identical_results(browser, media, monkeypatch, scans):
    build_library(media, shows=8, seasons=2, episodes=4)
    monkeypatch.setattr(webui_paths, "_BROWSE_SEARCH_FOLDER_SCAN_DIRS", 2)
    broad = search(browser, "fictional", max_results=5)
    assert broad["truncated"] is True
    partial = len(scans)
    scans.clear()
    assert search(browser, "fictional", max_results=5) == broad
    assert scans == []
    # A narrower query must walk further; it continues from the saved frontier.
    narrow = search(browser, "show 07 s02e04", max_results=5)
    browse_routes.clear_browse_search_cache()
    assert search(browser, "show 07 s02e04", max_results=5) == narrow
    assert names(narrow) == ["Fictional.Show.07.S02E04.1080p.WEB-DL.mkv", "Fictional.Show.07.S02E04.nfo"]
    assert partial < 1 + 8 + 16


def test_root_change_invalidates_cache(browser, media, scans):
    (media / "movie one.mkv").touch()
    assert names(search(browser, "movie")) == ["movie one.mkv"]
    (media / "movie two.mkv").touch()
    os.utime(media, ns=(0, media.stat().st_mtime_ns + 1_000_000_000))
    scans.clear()
    assert names(search(browser, "movie")) == ["movie one.mkv", "movie two.mkv"]
    assert scans == [media]


def test_ttl_expiry_and_clear_invalidate_cache(browser, media, scans, monkeypatch):
    nested = media / "Folder"
    nested.mkdir()
    (nested / "movie one.mkv").touch()
    clock = [1000.0]
    monkeypatch.setattr(browse_routes.time, "monotonic", lambda: clock[0])
    assert names(search(browser, "movie")) == ["movie one.mkv"]
    # A nested addition does not touch the root's mtime: served from cache...
    (nested / "movie two.mkv").touch()
    scans.clear()
    assert names(search(browser, "movie")) == ["movie one.mkv"]
    assert scans == []
    # ...until the TTL lapses.
    clock[0] += browse_routes._SEARCH_INDEX_TTL_SECONDS + 1
    assert names(search(browser, "movie")) == ["movie one.mkv", "movie two.mkv"]
    assert scans
    (nested / "movie three.mkv").touch()
    browse_routes.clear_browse_search_cache()
    assert names(search(browser, "movie")) == ["movie one.mkv", "movie three.mkv", "movie two.mkv"]


def test_cached_matches_that_vanished_are_dropped(browser, media):
    folder = media / "Folder"
    (folder / "movie dir").mkdir(parents=True)
    (folder / "movie.mkv").touch()
    assert names(search(browser, "movie")) == ["movie dir", "movie.mkv"]
    (folder / "movie.mkv").unlink()
    shutil.rmtree(folder / "movie dir")
    assert names(search(browser, "movie")) == []


def test_cached_matches_are_still_validated(browser, media, monkeypatch):
    (media / "movie allowed.mkv").touch()
    (media / "movie blocked.mkv").touch()
    assert len(search(browser, "movie")["items"]) == 2
    original = webui_paths._assert_safe_resolved_path

    def validate(path):
        if Path(path).name == "movie blocked.mkv":
            raise ValueError("Path outside allowed roots")
        return original(path)

    monkeypatch.setattr(webui_paths, "_assert_safe_resolved_path", validate)
    assert names(search(browser, "movie")) == ["movie allowed.mkv"]


def test_unreadable_folder_is_skipped_and_not_cached(browser, media, monkeypatch):
    (media / "Locked").mkdir()
    (media / "Locked" / "movie.mkv").touch()
    (media / "movie top.mkv").touch()
    record = os.scandir
    failures = [media / "Locked"]

    def flaky(path):
        if failures and Path(path) == failures[0]:
            failures.pop()
            raise PermissionError("Test denial")
        return record(path)

    monkeypatch.setattr(os, "scandir", flaky)
    assert names(search(browser, "movie")) == ["movie top.mkv"]
    assert names(search(browser, "movie")) == ["movie top.mkv", "movie.mkv"]


def test_index_memory_is_bounded(browser, media, monkeypatch, scans):
    build_library(media)
    queries = ["fictional", "s02e05", "show 04 season 03"]
    expected = [search(browser, q, max_results=500) for q in queries]
    browse_routes.clear_browse_search_cache()
    assert browse_routes._search_index_entries == 0
    monkeypatch.setattr(browse_routes, "_SEARCH_INDEX_MAX_ENTRIES", 60)
    for _ in range(2):
        assert [search(browser, q, max_results=500) for q in queries] == expected
        assert 0 < browse_routes._search_index_entries <= 60
    index = browse_routes._search_indexes[str(media.resolve())]
    assert index.frozen and not index.complete
    # Listings past the cap are rescanned rather than stored.
    scans.clear()
    search(browser, "fictional", max_results=500)
    assert scans


def test_cached_roots_are_bounded(browser, media, monkeypatch):
    monkeypatch.setattr(browse_routes, "_SEARCH_INDEX_MAX_ROOTS", 2)
    folders = [media / f"Folder {i}" for i in range(4)]
    for folder in folders:
        folder.mkdir()
        (folder / "movie.mkv").touch()
    for folder in folders:
        assert names(search(browser, "movie", path=str(folder))) == ["movie.mkv"]
    assert list(browse_routes._search_indexes) == [str(f.resolve()) for f in folders[-2:]]


def test_prefetch_does_not_change_results(browser, media, monkeypatch):
    build_library(media, shows=10, seasons=4, episodes=3)
    queries = ["fictional", "season 03", "s04e02", "nfo"]
    for limit in [3, 40, 500]:
        monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 8)
        browse_routes.clear_browse_search_cache()
        parallel = [search(browser, q, max_results=limit) for q in queries]
        monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 0)
        sequential = []
        for q in queries:
            browse_routes.clear_browse_search_cache()
            sequential.append(search(browser, q, max_results=limit))
        assert parallel == sequential


def test_multiple_roots_keep_root_order_and_budget(browser, media, tmp_path, monkeypatch):
    second = tmp_path / "second"
    second.mkdir()
    for index in range(30):
        (media / f"movie {index}.mkv").touch()
    for index in range(10):
        (second / f"movie {index}").mkdir()
    monkeypatch.setattr(webui_paths, "_get_browse_roots", lambda: [str(media), str(second)])
    for _ in range(2):
        result = search(browser, "movie", max_results=20)
        assert len(result["items"]) == 20
        assert sum(item["type"] == "folder" for item in result["items"]) == 10
        assert result["truncated"] is True


def _queue_nested_frontier(media):
    """Leave media/Lib/Sub queued (and prefetched) in the index, unvisited."""
    (media / "Lib" / "Sub").mkdir(parents=True)
    (media / "Lib" / "Sub" / "movie inside.mkv").touch()
    root = str(media.resolve())
    index = browse_routes._get_search_index(root, Path(root).stat().st_mtime_ns)
    pending = {}
    records = index.iter_records(lambda: True, pending)
    for record in records:
        if Path(record.path).name == "Lib":
            break
    sub = str(media.resolve() / "Lib" / "Sub")
    assert sub in index.stack
    # Stopping early never keeps prefetched listings in the shared cache.
    records.close()
    assert pending == {}
    return index, root


def _replace_and_search(browser, media, outside, scans, make_link):
    index, root = _queue_nested_frontier(media)
    root_mtime = Path(root).stat().st_mtime_ns
    shutil.rmtree(media / "Lib" / "Sub")
    try:
        make_link(media / "Lib" / "Sub", outside)
    except OSError, subprocess.CalledProcessError:
        pytest.skip("Cannot create a link here")
    # Only the parent's mtime changed, so the partial index is still reused.
    assert Path(root).stat().st_mtime_ns == root_mtime
    assert browse_routes._search_indexes.get(root) is index
    scans.clear()
    try:
        for _ in range(2):  # stale frontier, then a rebuilt index
            paths = [item["path"] for item in search(browser, "movie")["items"]]
            assert media / "Lib" / "Sub" not in scans
            assert not any(Path(p).is_relative_to(media / "Lib" / "Sub") for p in paths), paths
    finally:
        link = media / "Lib" / "Sub"
        if link.is_symlink() or link.is_junction():
            link.unlink() if link.is_symlink() else link.rmdir()


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path / "other root"
    folder.mkdir()
    (folder / "movie secret.mkv").touch()
    return folder


def test_queued_folder_replaced_by_symlink_is_not_entered(browser, media, outside, monkeypatch, scans):
    # The link target is even another configured root.
    monkeypatch.setattr(webui_paths, "_get_browse_roots", lambda: [str(media), str(outside)])
    _replace_and_search(browser, media, outside, scans, lambda link, target: link.symlink_to(target, target_is_directory=True))


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows junction creation")
def test_queued_folder_replaced_by_junction_is_not_entered(browser, media, outside, monkeypatch, scans):
    monkeypatch.setattr(webui_paths, "_get_browse_roots", lambda: [str(media), str(outside)])

    def junction(link, target):
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)  # noqa: S603,S607

    _replace_and_search(browser, media, outside, scans, junction)


def test_queued_folder_that_became_hidden_is_not_entered(browser, media, monkeypatch, scans):
    index, root = _queue_nested_frontier(media)
    sub = Path(root) / "Lib" / "Sub"
    original = webui_paths._is_hidden_browse_entry
    monkeypatch.setattr(webui_paths, "_is_hidden_browse_entry", lambda entry: Path(entry) == sub or original(entry))
    assert browse_routes._search_indexes.get(root) is index
    assert names(search(browser, "movie")) == []
    assert sub not in scans


def _hide(path, monkeypatch):
    original = webui_paths._is_hidden_browse_entry
    monkeypatch.setattr(webui_paths, "_is_hidden_browse_entry", lambda entry: Path(entry) == path or original(entry))


def _symlink(path, target):
    path.symlink_to(target, target_is_directory=True)


def _junction(path, target):
    if sys.platform != "win32":
        pytest.skip("Real Windows junction creation")
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(path), str(target)], check=True, capture_output=True)  # noqa: S603,S607


@pytest.mark.parametrize("replace", ["hidden", "symlink", "junction"])
def test_prefetch_never_lists_unsafe_queued_sibling(media, outside, monkeypatch, replace):
    """A queued sibling turned unsafe is never scanned, even by a prefetch."""
    root = media.resolve()
    safe, unsafe = root / "A", root / "B"
    safe.mkdir()
    unsafe.mkdir()
    if replace == "hidden":
        _hide(unsafe, monkeypatch)
    else:
        unsafe.rmdir()
        try:
            (_symlink if replace == "symlink" else _junction)(unsafe, outside)
        except OSError, subprocess.CalledProcessError:
            pytest.skip("Cannot create a link here")

    scanned_dirs = []
    real_scan = browse_routes._scan_search_dir
    monkeypatch.setattr(browse_routes, "_scan_search_dir", lambda path: scanned_dirs.append(path) or real_scan(path))
    listed = []
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda path: listed.append(str(path)) or real_scandir(path))
    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 4)
    try:
        # Processing safe A prefetches its queued sibling B.
        stack, pending = [str(unsafe), str(safe)], {}
        browse_routes._prefetch(stack, pending, str(root))
        assert set(pending) == {str(unsafe), str(safe)}
        results = {path: future.result() for path, future in pending.items()}
        assert results[str(unsafe)] is None
        assert results[str(safe)] is not None
        assert str(unsafe) not in scanned_dirs
        assert all(Path(path) != unsafe and not Path(path).is_relative_to(outside) for path in listed), listed
        # The foreground loop still refuses B.
        assert browse_routes._take_next_record(str(root), [str(unsafe)], pending, lambda: False) is None
        assert str(unsafe) not in scanned_dirs
    finally:
        if unsafe.is_symlink():
            unsafe.unlink()
        elif unsafe.is_junction():
            unsafe.rmdir()


def test_overflow_listings_stay_request_local(browser, media, monkeypatch):
    for number in range(100):
        (media / f"movie {number:03d}.mkv").touch()
    expected = search(browser, "movie", max_results=500)
    assert len(expected["items"]) == 100
    browse_routes.clear_browse_search_cache()
    monkeypatch.setattr(browse_routes, "_SEARCH_INDEX_MAX_ENTRIES", 2)
    for _ in range(2):
        assert search(browser, "movie", max_results=500) == expected
        assert browse_routes._search_index_entries == 0
        index = browse_routes._search_indexes[str(media.resolve())]
        assert index.frozen
        assert index.records == []
        assert not hasattr(index, "pending")


def test_hidden_ancestor_stops_listing(media, monkeypatch, scans):
    root = media.resolve()
    child = root / "Lib" / "Season" / "Extras"
    child.mkdir(parents=True)
    _hide(child.parent, monkeypatch)
    assert browse_routes._scan_frontier_dir(str(child), str(root)) is None
    assert child not in scans


def test_retry_visible_folder_after_prefetch_refusal(media):
    pending = browse_routes.Future()
    pending.set_result(None)
    assert browse_routes._resolve_pending(pending, str(media)) is not None


def test_replay_updates_changed_types(browser, media):
    folder = media / "Lib"
    folder.mkdir()
    entry = folder / "movie"
    entry.mkdir()
    assert search(browser, "movie")["items"][0]["type"] == "folder"
    entry.rmdir()
    entry.touch()
    assert search(browser, "movie")["items"][0]["type"] == "file"
    assert search(browser, "movie")["items"][0]["type"] == "file"
    entry.unlink()
    entry.mkdir()
    assert search(browser, "movie")["items"][0]["type"] == "folder"


@pytest.mark.parametrize("budget", [0, 1, 2, 5, 8])
def test_prefetch_matches_sequential_when_hitting_folder_scan_budget(browser, media, monkeypatch, budget):
    """Prefetching siblings while results are open must not shrink the post-full folder scan budget."""
    for show in range(8):
        show_dir = media / f"Show {show:02d}"
        show_dir.mkdir()
        for idx in range(6):
            (show_dir / f"movie {show:02d} {idx:02d}.mkv").touch()
        for sub in range(6):
            sub_dir = show_dir / f"Sub {sub:02d}"
            sub_dir.mkdir()
            if sub in {3, 4}:
                (sub_dir / f"movie late {show:02d} {sub:02d}").mkdir()

    monkeypatch.setattr(webui_paths, "_BROWSE_SEARCH_FOLDER_SCAN_DIRS", budget)

    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 8)
    browse_routes.clear_browse_search_cache()
    parallel = search(browser, "movie", max_results=5)

    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 0)
    browse_routes.clear_browse_search_cache()
    sequential = search(browser, "movie", max_results=5)

    assert parallel == sequential
    if budget >= 5:
        assert any(item["type"] == "folder" for item in parallel["items"])


def test_prefetch_futures_are_cancelled_or_drained_on_exit(media, monkeypatch):
    """Closing iter_records cancels queued prefetches and drains any running ones."""
    for idx in range(6):
        (media / f"Dir {idx:02d}").mkdir()
    submitted: list[browse_routes.Future] = []
    real_prefetch = browse_routes._prefetch

    def track_prefetch(stack, pending, root):
        real_prefetch(stack, pending, root)
        submitted.extend(value for value in pending.values() if isinstance(value, browse_routes.Future))

    monkeypatch.setattr(browse_routes, "_prefetch", track_prefetch)
    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 4)
    root = str(media.resolve())
    index = browse_routes._get_search_index(root, Path(root).stat().st_mtime_ns)
    pending: dict = {}
    records = index.iter_records(lambda: True, pending)
    # Consume root and its first child so sibling prefetches are submitted.
    next(records)
    next(records)
    assert submitted
    records.close()
    assert pending == {}
    assert all(future.done() for future in submitted)


def test_cached_replay_does_not_block_behind_inflight_scan(browser, media, monkeypatch):
    """Readers replaying cached records must not stall behind an in-flight frontier scan."""
    (media / "alpha 0").mkdir()
    (media / "alpha 1").mkdir()
    (media / "Beta").mkdir()
    (media / "Beta" / "beta.mkv").touch()

    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 0)
    scan_entered = threading.Event()
    release_scan = threading.Event()
    real_scan = browse_routes._scan_search_dir

    def blocking_scan(path):
        if Path(path).name == "Beta":
            scan_entered.set()
            assert release_scan.wait(timeout=5), "Timed out waiting for cached replay test to release scan"
        return real_scan(path)

    monkeypatch.setattr(browse_routes, "_scan_search_dir", blocking_scan)

    slow_result: list[dict] = []
    slow_errors: list[BaseException] = []

    def run_slow():
        try:
            slow_result.append(search(server.app.test_client(), "beta"))
        except BaseException as exc:  # pragma: no cover - surfaced below
            slow_errors.append(exc)

    slow_thread = threading.Thread(target=run_slow)
    slow_thread.start()
    try:
        assert scan_entered.wait(timeout=5), "Slow search never reached Beta scan"

        # Replay cached root record (containing alpha 0 and alpha 1) while Beta is paused.
        fast_result: list[dict] = []
        fast_errors: list[BaseException] = []

        def run_fast():
            try:
                fast_result.append(search(browser, "alpha", max_results=2))
            except BaseException as exc:  # pragma: no cover - surfaced below
                fast_errors.append(exc)

        fast_thread = threading.Thread(target=run_fast)
        fast_thread.start()
        fast_thread.join(timeout=2.0)
        assert not fast_thread.is_alive(), "Cached replay blocked behind in-flight frontier scan"
        assert not fast_errors
        assert names(fast_result[0]) == ["alpha 0", "alpha 1"]
    finally:
        release_scan.set()
        slow_thread.join(timeout=5.0)

    assert not slow_errors
    assert names(slow_result[0]) == ["Beta", "beta.mkv"]


def test_cached_replay_hides_entries_under_newly_hidden_ancestor(browser, media, monkeypatch, scans):
    """Hiding a previously indexed ancestor hides its descendants on cached replay (memoized)."""
    season = media / "Lib" / "Season 1"
    season.mkdir(parents=True)
    for idx in range(3):
        (season / f"movie {idx:02d}.mkv").touch()
    (season / "movie folder").mkdir()
    (media / "Visible").mkdir()
    (media / "Visible" / "movie ok.mkv").touch()

    assert names(search(browser, "movie")) == ["movie folder", "movie 00.mkv", "movie 01.mkv", "movie 02.mkv", "movie ok.mkv"]

    lib = media.resolve() / "Lib"
    lib_checks = 0
    original = webui_paths._is_hidden_browse_entry

    def hide_lib(entry):
        nonlocal lib_checks
        if Path(entry) == lib:
            lib_checks += 1
            return True
        return original(entry)

    monkeypatch.setattr(webui_paths, "_is_hidden_browse_entry", hide_lib)
    scans.clear()
    replayed = search(browser, "movie")
    assert names(replayed) == ["movie ok.mkv"]
    assert scans == []
    # Checked once for Lib despite four matching entries under Lib/Season 1.
    assert lib_checks == 1
    # Stale index was dropped; subsequent search stays consistent.
    assert names(search(browser, "movie")) == ["movie ok.mkv"]


def test_prefetch_failed_dir_is_not_rescanned_synchronously(browser, media, monkeypatch):
    """A prefetched directory that failed with OSError must not be scanned a second time."""
    locked = media / "Locked"
    locked.mkdir()
    for idx in range(5):
        (media / f"Dir {idx}").mkdir()
    (media / "movie.mkv").touch()

    locked_calls = 0
    call_lock = threading.Lock()
    real_scandir = os.scandir

    def failing_scandir(path):
        nonlocal locked_calls
        if not isinstance(path, int) and Path(path) == locked:
            with call_lock:
                locked_calls += 1
            raise PermissionError("Test denial")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_scandir)

    # Direct prefetch-to-resolve contract: failed prefetch returns sentinel and is not rescanned.
    outcome = browse_routes._scan_frontier_dir(str(locked), str(media.resolve()))
    assert outcome is browse_routes._PrefetchState.FAILED
    assert locked_calls == 1
    future = browse_routes.Future()
    future.set_result(outcome)
    assert browse_routes._resolve_pending(future, str(locked)) is None
    assert locked_calls == 1

    # End-to-end search with prefetch enabled also scans Locked only once.
    locked_calls = 0
    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 8)
    assert names(search(browser, "movie")) == ["movie.mkv"]
    assert locked_calls == 1


def test_prefetch_timeout_is_not_rescanned_synchronously(media, monkeypatch):
    """A timed-out prefetch future must not trigger a synchronous fallback scan."""
    timed_out = browse_routes.Future()
    timed_out.set_exception(TimeoutError("Timed out"))
    monkeypatch.setattr(browse_routes, "_scan_search_dir", lambda _path: pytest.fail("Should not rescan after timeout"))
    assert browse_routes._resolve_pending(timed_out, str(media)) is None


def test_non_link_reparse_point_dir_is_accepted_and_preserves_index(browser, media, monkeypatch, scans):
    """Windows non-link reparse-point folders (e.g. cloud/dedup/WinFsp) must be searched and cached."""
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    monkeypatch.setattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", reparse_flag, raising=False)

    cloud_dir = media.resolve() / "CloudDir"
    cloud_dir.mkdir()
    (cloud_dir / "movie cloud.mkv").touch()

    real_lstat = Path.lstat

    def fake_lstat(self):
        info = real_lstat(self)
        if self == cloud_dir:
            attrs = getattr(info, "st_file_attributes", 0) | reparse_flag
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=attrs)
        return info

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
    monkeypatch.setattr(Path, "is_junction", lambda _self: False, raising=False)

    root = str(media.resolve())
    assert browse_routes._frontier_dir_is_safe(str(cloud_dir), root) is True

    # End-to-end search enters CloudDir and keeps the index cached instead of dropping it.
    assert names(search(browser, "movie")) == ["movie cloud.mkv"]
    index = browse_routes._search_indexes.get(root)
    assert index is not None and not index.dropped

    scans.clear()
    assert names(search(browser, "movie")) == ["movie cloud.mkv"]
    assert scans == []
    assert browse_routes._search_indexes.get(root) is index

    # Only fall back to FILE_ATTRIBUTE_REPARSE_POINT when is_junction is unavailable.
    class _NoJunctionPath:
        is_junction = None

        def is_symlink(self) -> bool:
            return False

        def lstat(self):
            return fake_lstat(cloud_dir)

    assert browse_routes._is_link_path(_NoJunctionPath()) is True  # type: ignore[arg-type]


@pytest.mark.parametrize("replace", ["symlink", "junction"])
def test_cached_replay_rejects_ancestor_replaced_by_link_to_other_root(browser, media, tmp_path, monkeypatch, scans, replace):
    """Replacing an indexed intermediate folder with a link to another browse root drops cached descendants."""
    other_root = tmp_path / "other_root"
    (other_root / "Season").mkdir(parents=True)
    (other_root / "Season" / "movie one.mkv").touch()
    (other_root / "Season" / "movie two.mkv").touch()

    lib = media / "Parent" / "Lib"
    season = lib / "Season"
    season.mkdir(parents=True)
    (season / "movie one.mkv").touch()
    (season / "movie two.mkv").touch()
    (media / "Visible").mkdir()
    (media / "Visible" / "movie ok.mkv").touch()

    monkeypatch.setattr(webui_paths, "_get_browse_roots", lambda: [str(media), str(other_root)])

    # Warm the scoped cache for media.
    assert names(search(browser, "movie", path=str(media))) == ["movie ok.mkv", "movie one.mkv", "movie two.mkv"]
    root = str(media.resolve())
    index = browse_routes._search_indexes.get(root)
    assert index is not None
    root_mtime = Path(root).stat().st_mtime_ns

    # Replace media/Parent/Lib with a symlink or junction targeting another allowed root.
    shutil.rmtree(lib)
    try:
        (_symlink if replace == "symlink" else _junction)(lib, other_root)
    except OSError, subprocess.CalledProcessError:
        pytest.skip("Cannot create a link here")

    try:
        # Root mtime is unchanged, so the scoped search hits the cached index first.
        assert Path(root).stat().st_mtime_ns == root_mtime
        assert browse_routes._search_indexes.get(root) is index

        scans.clear()
        replayed = search(browser, "movie", path=str(media))
        assert names(replayed) == ["movie ok.mkv"]
        # Only the explicit-scope readability check runs; no cached folders are rescanned.
        assert scans == [Path(root)]
        assert index.dropped
        assert browse_routes._search_indexes.get(root) is None

        # Subsequent search rebuilds cleanly without descending into the link.
        scans.clear()
        rebuilt = search(browser, "movie", path=str(media))
        assert names(rebuilt) == ["movie ok.mkv"]
        assert lib.resolve() not in scans
        assert lib not in scans
    finally:
        if lib.is_symlink():
            lib.unlink()
        elif lib.is_junction():
            lib.rmdir()


def test_desc_filter_skips_non_desc_files_without_stat_or_realpath(browser, media, monkeypatch):
    """filter=desc must skip non-description files before realpath/stat validation."""
    (media / "movie dir").mkdir()
    mkv = media / "movie.mkv"
    nfo = media / "movie.nfo"
    txt = media / "movie.txt"
    mkv.touch()
    nfo.touch()
    txt.touch()

    asserted_paths: list[Path] = []
    statted_paths: list[Path] = []
    real_assert = webui_paths._assert_safe_resolved_path
    real_stat = Path.stat

    def track_assert(path):
        asserted_paths.append(Path(path))
        return real_assert(path)

    def track_stat(self, *args, **kwargs):
        statted_paths.append(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(webui_paths, "_assert_safe_resolved_path", track_assert)
    monkeypatch.setattr(Path, "stat", track_stat)

    assert names(search(browser, "movie", filter="desc")) == ["movie dir", "movie.nfo", "movie.txt"]
    assert mkv.resolve() not in {p.resolve() for p in asserted_paths}
    assert mkv.resolve() not in {p.resolve() for p in statted_paths}


def test_iter_records_close_does_not_block_indefinitely_on_stalled_prefetch(media, monkeypatch):
    """Closing iter_records must not stall indefinitely on an already-running slow prefetch."""
    for idx in range(6):
        (media / f"Dir {idx:02d}").mkdir()

    entered = threading.Event()
    release = threading.Event()
    submitted: list[browse_routes.Future] = []
    real_scan_frontier = browse_routes._scan_frontier_dir
    real_prefetch = browse_routes._prefetch

    def stalling_scan_frontier(path, root):
        if Path(path).name == "Dir 01":
            entered.set()
            release.wait(timeout=10.0)
        return real_scan_frontier(path, root)

    def track_prefetch(stack, pending, root):
        real_prefetch(stack, pending, root)
        submitted.extend(value for value in pending.values() if isinstance(value, browse_routes.Future))

    monkeypatch.setattr(browse_routes, "_scan_frontier_dir", stalling_scan_frontier)
    monkeypatch.setattr(browse_routes, "_prefetch", track_prefetch)
    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DEPTH", 4)
    monkeypatch.setattr(browse_routes, "_SEARCH_PREFETCH_DRAIN_TIMEOUT_SECONDS", 0.05)

    root = str(media.resolve())
    index = browse_routes._get_search_index(root, Path(root).stat().st_mtime_ns)
    pending: dict = {}
    records = index.iter_records(lambda: True, pending)
    try:
        next(records)
        next(records)
        assert entered.wait(timeout=2.0), "Prefetch worker never reached stalled directory"

        start = time.monotonic()
        records.close()
        elapsed = time.monotonic() - start

        assert pending == {}
        assert elapsed < 1.0, f"iter_records.close() stalled for {elapsed:.2f}s"
    finally:
        release.set()
        for future in submitted:
            if not future.cancelled():
                future.result(timeout=5.0)
