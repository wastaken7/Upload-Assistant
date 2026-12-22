"""File browser routes."""

import os
import stat
import sys
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from enum import Enum
from pathlib import Path
from typing import NamedTuple

from web_ui import paths as paths_mod
from web_ui import security as security_mod
from web_ui.context import console
from web_ui.extensions import _rate_limit_key_func, limiter
from web_ui.flask_compat import Blueprint, jsonify, request
from web_ui.paths import _BROWSE_SEARCH_SEP_RE, SUPPORTED_DESC_EXTS, BrowseItem, _resolve_browse_path
from web_ui.security import _token_is_valid

bp = Blueprint("browse", __name__)

# Search reuses each root's directory listings briefly so refining a query
# (typing more characters) does not re-enumerate a large or networked library.
# Nested changes become visible within the TTL; root changes invalidate at once.
_SEARCH_INDEX_TTL_SECONDS = 30.0
# Entries (folders + files) cached across all roots; listings past this are
# scanned per search without being stored, so memory stays bounded.
_SEARCH_INDEX_MAX_ENTRIES = 100_000
_SEARCH_INDEX_MAX_ROOTS = 16
# Upcoming folders are listed concurrently while results are still filling.
_SEARCH_PREFETCH_WORKERS = 4
_SEARCH_PREFETCH_DEPTH = 8
# Briefly drain already-running prefetches when closing an iterator so fast
# local scans settle without letting a slow/stalled share block HTTP responses.
_SEARCH_PREFETCH_DRAIN_TIMEOUT_SECONDS = 0.05


class _DirRecord(NamedTuple):
    """One directory as os.walk(topdown=True, followlinks=False) would yield it."""

    path: str
    # Visible child folders (including folder links) and whether to descend.
    dirs: tuple[tuple[str, bool], ...]
    # Every non-folder name; hidden files are filtered only when they match.
    files: tuple[str, ...]


def _is_link_entry(entry: os.DirEntry[str]) -> bool:
    """Return True for symlinks and Windows junctions, which search never enters."""
    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except OSError:
        # Unverifiable entries are still listed, but never descended.
        return True


def _scan_search_dir(path: str) -> _DirRecord | None:
    """List one directory, classifying children from DirEntry metadata."""
    dirs: list[tuple[str, bool]] = []
    files: list[str] = []
    try:
        # codeql[py/path-injection] - path is a validated root or a walked child of one.
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    # Like os.walk, folder links are reported as folders.
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                if not is_dir:
                    files.append(entry.name)
                    continue
                # Prune system/hidden folders before they can be entered.
                if paths_mod._is_hidden_browse_entry(entry):
                    continue
                dirs.append((entry.name, not _is_link_entry(entry)))
    except OSError:
        # os.walk skips unreadable directories (and ones failing mid-listing).
        return None
    return _DirRecord(path, tuple(dirs), tuple(files))


_search_executor: ThreadPoolExecutor | None = None
_search_executor_lock = threading.Lock()


def _get_search_executor() -> ThreadPoolExecutor:
    global _search_executor
    with _search_executor_lock:
        if _search_executor is None:
            _search_executor = ThreadPoolExecutor(max_workers=_SEARCH_PREFETCH_WORKERS, thread_name_prefix="ua-browse-search")
        return _search_executor


class _PrefetchState(Enum):
    NOT_PREFETCHED = "not_prefetched"
    FAILED = "failed"


_PrefetchResult = _DirRecord | _PrefetchState | None
_PendingValue = Future[_PrefetchResult] | _DirRecord | _PrefetchState | None
_Pending = dict[str, _PendingValue]


class _SearchIndex:
    """Directory records for one resolved root, in os.walk top-down order.

    The index fills lazily: a search replays stored records, then continues
    the walk from the saved frontier, so a search stopped by its budget still
    leaves reusable work behind for the next, more specific query.
    """

    def __init__(self, root: str, root_mtime_ns: int, created: float) -> None:
        self.root = root
        self.root_mtime_ns = root_mtime_ns
        self.created = created
        self.records: list[_DirRecord] = []
        self.stack: list[str] = [root]
        self.entries = 0
        self.complete = False
        # Frozen indexes keep their records but store nothing further.
        self.frozen = False
        self.dropped = False
        # Protects fast in-memory reads/updates of records, stack, and flags.
        self.lock = threading.Lock()
        # Serializes frontier directory scans without blocking cached readers.
        self.scan_lock = threading.Lock()

    def iter_records(self, may_prefetch: Callable[[], bool], pending: _Pending | None = None) -> Generator[_DirRecord]:
        """Yield every directory record of the root, scanning only on demand."""
        position = 0
        # Each iterator owns its speculative work. Closing a completed search
        # never waits on another request doing filesystem I/O under the lock.
        if pending is None:
            pending = {}
        orphaned: list[Future[_PrefetchResult]] = []
        stack: list[str] = []
        try:
            while True:
                record: _DirRecord | None = None
                overflow = False
                with self.lock:
                    if position < len(self.records):
                        record = self.records[position]
                        position += 1
                    elif self.complete:
                        return
                    elif self.frozen:
                        stack = list(self.stack)
                        overflow = True
                if record is not None:
                    if record.path in pending:
                        _cancel_pending_value(pending.pop(record.path), orphaned)
                    yield record
                    continue
                if overflow:
                    break

                # Advance the shared frontier under scan_lock while keeping
                # self.lock free across blocking I/O so cached readers proceed.
                with self.scan_lock:
                    path: str | None = None
                    prefetch_paths: list[str] = []
                    with self.lock:
                        if position < len(self.records):
                            record = self.records[position]
                            position += 1
                        elif self.complete:
                            return
                        elif self.frozen:
                            stack = list(self.stack)
                            overflow = True
                        else:
                            path = self.stack[-1]
                            if may_prefetch() and _SEARCH_PREFETCH_DEPTH > 0:
                                prefetch_paths = self.stack[-_SEARCH_PREFETCH_DEPTH - 1 : -1]
                    if path is not None:
                        record = self._advance(path, prefetch_paths, pending, orphaned)
                        if record is not None:
                            position += 1
                if record is not None:
                    if record.path in pending:
                        _cancel_pending_value(pending.pop(record.path), orphaned)
                    yield record
                    continue
                if overflow:
                    break
            # Past the memory cap: continue privately from the stored frontier.
            while stack:
                record = _take_next_record(self.root, stack, pending, may_prefetch, orphaned)
                if record is not None:
                    yield record
        finally:
            _discard_pending(pending, orphaned=orphaned, drain=True)

    def _advance(
        self,
        path: str,
        prefetch_paths: list[str],
        pending: _Pending,
        orphaned: list[Future[_PrefetchResult]],
    ) -> _DirRecord | None:
        """Scan the next frontier directory into the index (scan_lock held, self.lock free)."""
        if not _frontier_dir_is_safe(path, self.root):
            # Replaced by a link, hidden, or moved since it was queued: never
            # enter it, and rebuild the now-stale index on the next search.
            _cancel_pending_value(pending.pop(path, None), orphaned)
            with self.lock:
                self.stack.pop()
                if not self.stack:
                    self.complete = True
            _drop_search_index(self)
            return None
        if prefetch_paths:
            _prefetch(prefetch_paths, pending, self.root)
        record = _resolve_pending(pending.pop(path, _PrefetchState.NOT_PREFETCHED), path)
        if record is None:
            # Errors are not cached: the next search starts from a fresh index.
            with self.lock:
                self.stack.pop()
                if not self.stack:
                    self.complete = True
            _drop_search_index(self)
            return None
        size = len(record.dirs) + len(record.files)
        if not _reserve_index_entries(self, size):
            # Leave the frontier untouched for later replays, but hand this
            # listing to this request's private continuation, not the cache.
            with self.lock:
                self.frozen = True
            pending[path] = record
            return None
        with self.lock:
            self.stack.pop()
            _push_children(self.stack, record)
            self.records.append(record)
            if not self.stack:
                self.complete = True
        return record


def _is_link_path(path: Path, info: os.stat_result | None = None) -> bool:
    """Return True for symlinks and Windows junctions without rejecting non-link reparse points."""
    try:
        if info is not None:
            if stat.S_ISLNK(info.st_mode):
                return True
        elif path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        stat_info = info if info is not None else path.lstat()
        attributes = getattr(stat_info, "st_file_attributes", 0)
        return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    except OSError:
        return True


def _frontier_dir_is_safe(path: str, root: str) -> bool:
    """Re-check a queued folder right before it is listed.

    Frontier paths can outlive the listing that queued them, so a folder that
    was since replaced by a symlink/junction, hidden, or moved must not be
    entered. Only the parent's mtime changes in that case, not the root's.
    """
    if path == root:
        return True
    norm_root = os.path.normcase(root)
    try:
        if os.path.commonpath([os.path.normcase(path), norm_root]) != norm_root:
            return False
        folder = Path(path)
        for parent in folder.parents:
            if parent == Path(root):
                break
            if paths_mod._is_hidden_browse_entry(parent) or _is_link_path(parent):
                return False
        info = folder.lstat()
        if _is_link_path(folder, info):
            return False
        if not stat.S_ISDIR(info.st_mode):
            return False
        if paths_mod._is_hidden_browse_entry(folder):
            return False
        # An ancestor may have become a link since this path was queued.
        real = os.path.normcase(os.path.realpath(path))
        return os.path.commonpath([real, norm_root]) == norm_root
    except OSError, ValueError:
        return False


def _is_dir_blocked(dirpath: Path, blocked_dirs: dict[Path, bool]) -> bool:
    """Check whether dirpath or any ancestor up to the seeded root is hidden or a link, memoized."""
    cached = blocked_dirs.get(dirpath)
    if cached is not None:
        return cached
    chain: list[Path] = []
    current = dirpath
    while current not in blocked_dirs:
        chain.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    blocked = blocked_dirs.get(current, False)
    if not blocked:
        for ancestor in reversed(chain):
            if paths_mod._is_hidden_browse_entry(ancestor) or _is_link_path(ancestor):
                blocked = True
                blocked_dirs[ancestor] = True
                break
            blocked_dirs[ancestor] = False
    for path_entry in chain:
        blocked_dirs.setdefault(path_entry, blocked)
    return blocked


def _cancel_pending_value(value: _PendingValue, orphaned: list[Future[_PrefetchResult]]) -> None:
    if isinstance(value, Future) and not value.cancel():
        orphaned.append(value)


def _discard_pending(pending: _Pending, *, orphaned: list[Future[_PrefetchResult]] | None = None, drain: bool = False) -> None:
    running: list[Future[_PrefetchResult]] = []
    if orphaned:
        running.extend(orphaned)
        orphaned.clear()
    running.extend(value for value in list(pending.values()) if isinstance(value, Future) and not value.cancel())
    pending.clear()
    if drain and running and _SEARCH_PREFETCH_DRAIN_TIMEOUT_SECONDS > 0:
        wait(running, timeout=_SEARCH_PREFETCH_DRAIN_TIMEOUT_SECONDS)


def _push_children(stack: list[str], record: _DirRecord) -> None:
    # Reversed so the first child is walked next, exactly like os.walk.
    for name, descend in reversed(record.dirs):
        if descend:
            stack.append(os.path.join(record.path, name))  # noqa: PTH118 - same joins as os.walk, no Path per folder


def _scan_frontier_dir(path: str, root: str) -> _PrefetchResult:
    """Prefetch worker: re-check a queued folder before listing it.

    Prefetches run ahead of the foreground safety check, so a sibling that
    was replaced by a link or hidden must be refused here too, never listed.
    Returns None when refused before scanning (foreground may retry if visible
    again), or _PrefetchState.FAILED when scandir itself failed so the
    foreground does not rescan an unreadable directory.
    """
    if not _frontier_dir_is_safe(path, root):
        return None
    record = _scan_search_dir(path)
    if record is None:
        return _PrefetchState.FAILED
    return record


def _prefetch(stack: list[str], pending: _Pending, root: str) -> None:
    """List the next few frontier folders concurrently (bounded)."""
    if _SEARCH_PREFETCH_DEPTH <= 0:
        return
    limit = min(_SEARCH_PREFETCH_DEPTH * 2, max(0, paths_mod._BROWSE_SEARCH_FOLDER_SCAN_DIRS - 1))
    if len(pending) >= limit:
        return
    executor = _get_search_executor()
    for path in reversed(stack[-_SEARCH_PREFETCH_DEPTH:]):
        if len(pending) >= limit:
            break
        if path not in pending:
            pending[path] = executor.submit(_scan_frontier_dir, path, root)


def _resolve_pending(value: _PendingValue, path: str) -> _DirRecord | None:
    if value is _PrefetchState.NOT_PREFETCHED or value is None:
        return _scan_search_dir(path)
    if value is _PrefetchState.FAILED:
        return None
    if isinstance(value, Future):
        # A queued (or cache-cleared) prefetch is listed here instead of waiting.
        if value.cancel() or value.cancelled():
            return _scan_search_dir(path)
        try:
            result = value.result()
        except TimeoutError, OSError:
            return None
        if isinstance(result, _DirRecord):
            return result
        if result is None:
            # A worker may have declined a folder that is now visible again.
            return _scan_search_dir(path)
        return None
    if isinstance(value, _DirRecord):
        return value
    return None


def _take_next_record(
    root: str,
    stack: list[str],
    pending: _Pending,
    may_prefetch: Callable[[], bool],
    orphaned: list[Future[_PrefetchResult]] | None = None,
) -> _DirRecord | None:
    path = stack.pop()
    if not _frontier_dir_is_safe(path, root):
        value = pending.pop(path, None)
        if orphaned is not None:
            _cancel_pending_value(value, orphaned)
        else:
            _discard_pending({path: value})
        return None
    if may_prefetch() and _SEARCH_PREFETCH_DEPTH > 0:
        _prefetch(stack, pending, root)
    record = _resolve_pending(pending.pop(path, _PrefetchState.NOT_PREFETCHED), path)
    if record is not None:
        _push_children(stack, record)
    return record


_search_indexes: OrderedDict[str, _SearchIndex] = OrderedDict()
_search_indexes_lock = threading.Lock()
_search_index_entries = 0


def _forget_index_locked(index: _SearchIndex) -> None:
    global _search_index_entries
    if index.dropped:
        return
    index.dropped = True
    index.frozen = True
    _search_index_entries -= index.entries
    if _search_indexes.get(index.root) is index:
        del _search_indexes[index.root]


def _drop_search_index(index: _SearchIndex) -> None:
    with _search_indexes_lock:
        _forget_index_locked(index)


def _reserve_index_entries(index: _SearchIndex, count: int) -> bool:
    global _search_index_entries
    with _search_indexes_lock:
        if index.dropped:
            # Only in-flight searches still use it; it is never stored again.
            return False
        if _search_index_entries + count > _SEARCH_INDEX_MAX_ENTRIES:
            return False
        _search_index_entries += count
        index.entries += count
        return True


def _get_search_index(root: str, root_mtime_ns: int) -> _SearchIndex:
    """Return the live index for a resolved root, replacing stale ones."""
    now = time.monotonic()
    with _search_indexes_lock:
        for existing in list(_search_indexes.values()):
            if now - existing.created > _SEARCH_INDEX_TTL_SECONDS:
                _forget_index_locked(existing)
        index = _search_indexes.get(root)
        if index is not None and index.root_mtime_ns != root_mtime_ns:
            _forget_index_locked(index)
            index = None
        if index is not None:
            _search_indexes.move_to_end(root)
            return index
        while len(_search_indexes) >= _SEARCH_INDEX_MAX_ROOTS:
            _forget_index_locked(next(iter(_search_indexes.values())))
        index = _SearchIndex(root, root_mtime_ns, now)
        _search_indexes[root] = index
        return index


def clear_browse_search_cache() -> None:
    """Forget every cached search listing (used by tests and on demand)."""
    with _search_indexes_lock:
        for index in list(_search_indexes.values()):
            _forget_index_locked(index)


@bp.route("/api/browse_roots")
@limiter.exempt
def browse_roots():
    """Return configured browse roots"""
    roots = paths_mod._get_browse_roots()
    if not roots:
        return jsonify({"error": "Browsing is not configured", "success": False}), 400

    # First pass: collect all display names to detect duplicates
    name_to_roots: dict[str, list[str]] = {}
    for root in roots:
        display_name = Path(root.rstrip(os.sep)).name or root
        if display_name not in name_to_roots:
            name_to_roots[display_name] = []
        name_to_roots[display_name].append(root)

    # Second pass: build items with subtitles when needed
    items: list[BrowseItem] = []
    for root in roots:
        display_name = Path(root.rstrip(os.sep)).name or root
        try:
            stat_res = Path(root).stat()
            mtime = stat_res.st_mtime
            size = 0
        except Exception:
            mtime = 0.0
            size = 0
        item: BrowseItem = {
            "name": display_name,
            "path": root,
            "type": "folder",
            "children": [],
            "mtime": mtime,
            "size": size,
        }

        # Add subtitle if multiple roots share the same folder name
        if len(name_to_roots.get(display_name, [])) > 1:
            # Show parent path or drive letter
            parent = str(Path(root.rstrip(os.sep)).parent)
            if parent:
                # On Windows, show drive letter + parent; on Unix, show parent path
                item["subtitle"] = parent
            else:
                # Fallback to full path if no parent (e.g., drive root)
                item["subtitle"] = root

        items.append(item)

    # If caller used a bearer token, require it to be valid.
    bearer = security_mod._get_bearer_from_header()
    if bearer and not _token_is_valid(bearer):
        return jsonify({"success": False, "error": "Forbidden (invalid token)"}), 403

    return jsonify({"items": items, "success": True})


@bp.route("/api/browse")
@limiter.limit("600 per minute", key_func=_rate_limit_key_func, override_defaults=True)
def browse_path():
    """Browse filesystem paths"""
    requested: str = str(request.args.get("path", ""))
    file_filter: str = str(request.args.get("filter", "video"))  # 'video' or 'desc'
    try:
        path = _resolve_browse_path(requested)
    except ValueError as e:
        # Log details server-side, but avoid leaking paths/internal details to clients.
        console.print(f"Path resolution error for requested {requested!r}: {e}", markup=False)
        return jsonify({"error": "Invalid path specified", "success": False}), 400

    # Explicitly assert the resolved path is within allowed browse roots.
    try:
        paths_mod._assert_safe_resolved_path(path)
    except ValueError:
        console.print(f"Path failed safety check: {requested!r}", markup=False)
        return jsonify({"error": "Invalid path specified", "success": False}), 400

    # Defensive sanity checks before using `path` in filesystem operations.
    safe_path = str(Path(path).resolve())
    if "\x00" in safe_path:
        console.print("Path contains invalid characters", markup=False)
        return jsonify({"error": "Invalid path specified", "success": False}), 400
    # codeql[py/path-injection]
    if not Path(safe_path).is_dir():
        console.print("Requested path is not a directory", markup=False)
        return jsonify({"error": "Invalid path specified", "success": False}), 400

    console.print("Browsing path allowed", markup=False)

    try:
        items: list[BrowseItem] = []
        try:
            # `safe_path` was computed above; perform an explicit realpath
            # containment check using stdlib functions so static analyzers
            # can reason about the safety of the listing operation.
            real_safe = os.path.realpath(safe_path)
            allowed = False
            for root in paths_mod._get_browse_roots():
                root_real = os.path.realpath(str(Path(root).resolve()))
                try:
                    if os.path.commonpath([real_safe, root_real]) == root_real:
                        allowed = True
                        break
                except ValueError:
                    # Different drives on Windows - not allowed
                    continue
            if not allowed:
                console.print(f"Path failed containment check before listing: {safe_path!r}", markup=False)
                return jsonify({"error": "Invalid path specified", "success": False}), 400

            # codeql[py/path-injection]
            with os.scandir(safe_path) as entries:
                directory_entries = sorted(entries, key=lambda entry: entry.name)
            for entry in directory_entries:
                item = entry.name
                full_path = Path(safe_path) / item
                if paths_mod._is_hidden_browse_entry(entry):
                    continue
                try:
                    # Ordinary entries returned by scandir are direct children of
                    # the validated parent. Resolve links and all Windows reparse
                    # points (including junctions) before exposing their targets.
                    # Use one no-follow snapshot for both classification and
                    # displayed metadata. DirEntry's cached type can predate a
                    # replacement, so it must not trigger a later following stat.
                    stat_res = entry.stat(follow_symlinks=False)
                    attributes = getattr(stat_res, "st_file_attributes", 0)
                    is_link = stat.S_ISLNK(stat_res.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    is_dir = stat.S_ISDIR(stat_res.st_mode)
                    if is_link:
                        # Directory symlinks remain expandable, but size/mtime
                        # below always describe the link itself, never its target.
                        is_dir = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) if sys.platform == "win32" else entry.is_dir()
                        try:
                            paths_mod._assert_safe_resolved_path(full_path)
                        except ValueError:
                            continue

                    # Keep description browsing limited to known text-ish files.
                    # Default browsing should expose any file inside allowed roots
                    # so books, games, ISOs, and other upload types are visible.
                    if not is_dir and file_filter == "desc":
                        ext = Path(item.lower()).suffix
                        if ext not in SUPPORTED_DESC_EXTS:
                            continue

                    mtime = stat_res.st_mtime
                    size = stat_res.st_size if not is_dir else 0

                    items.append(
                        {
                            "name": item,
                            "path": str(full_path),
                            "type": "folder" if is_dir else "file",
                            "children": [] if is_dir else None,
                            "mtime": mtime,
                            "size": size,
                        }
                    )
                except PermissionError, OSError:
                    continue

            console.print(f"Found {len(items)} items in {path}", markup=False)

        except PermissionError:
            console.print(f"Error: Permission denied: {path}", markup=False)
            return jsonify({"error": "Permission denied", "success": False}), 403

        # If caller used a bearer token, require it to be valid. Valid bearer
        # tokens are allowed without CSRF since they are intended for programmatic
        # access. Otherwise require an authenticated web session + CSRF + same-origin.
        bearer = security_mod._get_bearer_from_header()
        if bearer:
            if not _token_is_valid(bearer):
                return jsonify({"success": False, "error": "Forbidden (invalid token)"}), 403
        else:
            # Require session-based callers to be authenticated and provide CSRF + Origin
            if not security_mod._is_authenticated():
                return jsonify({"success": False, "error": "Authentication required (web session)"}), 401
            if not security_mod._verify_csrf_header() or not security_mod._verify_same_origin():
                return jsonify({"success": False, "error": "CSRF/Origin validation failed"}), 403

        return jsonify({"items": items, "success": True, "path": path, "count": len(items)})

    except Exception as e:
        console.print(f"Error browsing {path}: {e}", markup=False)
        console.print(traceback.format_exc(), markup=False)
        return jsonify({"error": "Error browsing path", "success": False}), 500


@bp.route("/api/browse_search")
@limiter.limit("60 per minute", key_func=_rate_limit_key_func, override_defaults=True)
def browse_search():
    """Search filesystem for files/folders matching a query string"""
    query = (request.args.get("q") or "").strip()
    file_filter: str = request.args.get("filter", "video")
    try:
        max_results = min(int(request.args.get("max_results", "100")), 500)
        if max_results < 1:
            max_results = 100
    except ValueError, TypeError:
        max_results = 100

    if not query:
        return jsonify({"success": True, "items": [], "query": ""})

    bearer = security_mod._get_bearer_from_header()
    if bearer:
        if not _token_is_valid(bearer):
            return jsonify({"success": False, "error": "Forbidden (invalid token)"}), 403
    else:
        if not security_mod._is_authenticated():
            return jsonify({"success": False, "error": "Authentication required (web session)"}), 401
        if not security_mod._verify_csrf_header() or not security_mod._verify_same_origin():
            return jsonify({"success": False, "error": "CSRF/Origin validation failed"}), 403

    roots = paths_mod._get_browse_roots()
    if not roots:
        return jsonify({"success": False, "error": "Browsing is not configured"}), 400

    # A supplied scope must never silently fall back to all configured roots.
    if "path" in request.args:
        if len(request.args.getlist("path")) != 1 or not request.args["path"].strip():
            return jsonify({"success": False, "error": "Select a folder to search"}), 400
        try:
            # The tree only hands out absolute paths; never join a relative
            # scope onto a default root.
            if not Path(request.args["path"]).is_absolute():
                raise ValueError("Search scope must be absolute")
            # Keep the selected path inside the configured roots before
            # resolving links. Its target may live in a different allowed root.
            lexical_scope = Path(os.path.abspath(request.args["path"]))  # noqa: PTH100
            if not any(lexical_scope.is_relative_to(root) for root in roots):
                raise ValueError("Scope is outside browse roots")
            # Validate the target with the shared resolver, without changing
            # the stricter lexical-root policy used by other browse/upload APIs.
            scope = Path(_resolve_browse_path(str(lexical_scope.resolve())))
            roots = [str(scope)]
            # Surface an unavailable/unreadable explicit selection instead of
            # returning a misleading empty successful search.
            with os.scandir(scope):
                pass
        except ValueError, OSError:
            return jsonify({"success": False, "error": "Search folder is unavailable or not allowed"}), 400

    # Split on common separators
    query_tokens = [t for t in _BROWSE_SEARCH_SEP_RE.split(query.lower()) if t]
    if not query_tokens:
        return jsonify({"success": True, "items": [], "query": query})

    def name_matches(name: str) -> bool:
        """Check if query tokens appear as whole-word ordered subsequence in the name."""
        lower = name.lower()
        # Every whole-word token is also a substring; most names fail this
        # cheap test, so skip splitting them.
        if not all(t in lower for t in query_tokens):
            return False
        name_tokens = [t for t in _BROWSE_SEARCH_SEP_RE.split(lower) if t]
        pos = 0
        for qt in query_tokens:
            found = False
            while pos < len(name_tokens):
                if name_tokens[pos] == qt:
                    pos += 1
                    found = True
                    break
                pos += 1
            if not found:
                return False
        return True

    items: list[BrowseItem] = []
    files: list[BrowseItem] = []
    seen: set[str] = set()
    # Directories walked after the result list filled up; folders found
    # there may still displace files, but only within a bounded budget.
    dirs_after_full = 0
    budget_spent = False

    try:

        def results_open() -> bool:
            return len(items) + len(files) < max_results

        for root in roots:
            root_abs = str(Path(root).resolve())
            try:
                root_stat = Path(root_abs).stat()
            except OSError, ValueError:
                continue
            if not stat.S_ISDIR(root_stat.st_mode):
                continue
            # Records are keyed by the resolved root and reused only while its
            # own listing is unchanged; matches below are always re-validated.
            index = _get_search_index(root_abs, root_stat.st_mtime_ns)
            blocked_dirs: dict[Path, bool] = {Path(root_abs): False}
            records: Generator[_DirRecord] | None = None
            try:
                records = index.iter_records(results_open)
                for record in records:
                    dirpath = record.path
                    dir_path = Path(dirpath)
                    if len(items) + len(files) >= max_results:
                        dirs_after_full += 1

                    # Hidden/system folders were pruned while listing; symlinks
                    # and Windows junctions are never descended, so every walked
                    # folder lives under the root. Linked folders still match
                    # below, as the tree lists them.
                    dir_blocked = False
                    for was_dir, names in ((True, (name for name, _ in record.dirs)), (False, record.files)):
                        for name in names:
                            if not was_dir and len(files) >= max_results:
                                break
                            if not name_matches(name):
                                continue
                            if not was_dir and file_filter == "desc" and Path(name).suffix.lower() not in SUPPORTED_DESC_EXTS:
                                continue
                            if _is_dir_blocked(dir_path, blocked_dirs):
                                _drop_search_index(index)
                                dir_blocked = True
                                break
                            full_path = dir_path / name
                            if str(full_path) in seen or paths_mod._is_hidden_browse_entry(full_path):
                                continue
                            try:
                                paths_mod._assert_safe_resolved_path(full_path)
                                info = full_path.stat()
                            except OSError, ValueError:
                                continue
                            # A nested change may leave the root's mtime intact.
                            # Use the live type and rebuild stale traversal data.
                            is_dir = stat.S_ISDIR(info.st_mode)
                            if is_dir != was_dir:
                                _drop_search_index(index)
                            if not is_dir and (len(files) >= max_results or (file_filter == "desc" and full_path.suffix.lower() not in SUPPORTED_DESC_EXTS)):
                                continue
                            seen.add(str(full_path))
                            target = items if is_dir else files
                            target.append(
                                {
                                    "name": name,
                                    "path": str(full_path),
                                    "type": "folder" if is_dir else "file",
                                    "children": [] if is_dir else None,
                                    "mtime": info.st_mtime,
                                    "size": 0 if is_dir else info.st_size,
                                }
                            )
                            if len(items) >= max_results:
                                break
                        if dir_blocked or len(items) >= max_results:
                            break
                    if len(items) >= max_results:
                        break
                    # Records are listed before they are yielded; stop once the
                    # post-full directory budget is spent rather than requesting
                    # another directory.
                    if len(items) + len(files) >= max_results and dirs_after_full >= paths_mod._BROWSE_SEARCH_FOLDER_SCAN_DIRS:
                        budget_spent = True
                        break
            except PermissionError:
                continue
            except Exception as e:
                console.print(f"Error searching in {root}: {e}", markup=False)
                continue
            finally:
                # Release this request's unused prefetches now.
                if records is not None:
                    records.close()

            if len(items) >= max_results or budget_spent:
                break

        items.extend(files[: max_results - len(items)])
        # Sort the selected folders/files alphabetically within each group.
        items.sort(key=lambda x: (0 if x.get("type") == "folder" else 1, (x.get("name") or "").lower()))

        return jsonify({"success": True, "items": items, "query": query, "count": len(items), "truncated": len(items) >= max_results})

    except Exception as e:
        console.print(f"Error in browse_search: {e}", markup=False)
        console.print(traceback.format_exc(), markup=False)
        return jsonify({"error": "Error searching files", "success": False}), 500
