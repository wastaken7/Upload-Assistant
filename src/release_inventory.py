"""Single-pass directory inventory shared by release preparation.

Preparation inspects the same release tree several times: disc detection,
audiobook/book/game/XXX category detection, video discovery and external
subtitle discovery each walked it on their own. On network or FUSE mounts every
directory listing and ``stat`` is a round trip, so those repeated walks
dominated the local part of prep.

:class:`InventoryCache` lets prep scan a tree once with :func:`os.scandir` and
replay it to every consumer. The replay reproduces :func:`os.walk` exactly
(top-down order, ``scandir`` entry order, directory symlinks listed but not
followed, unreadable directories skipped or reported through ``onerror``, and
in-place pruning of ``dirnames``). Outside an active cache every helper falls
back to the original filesystem calls, so code that runs outside prep behaves
as before.
"""

import contextlib
import copy
import os
from collections.abc import Callable, Collection, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

StrPath = str | os.PathLike[str]
WalkTuple = tuple[str, list[str], list[str]]
OnError = Callable[[OSError], object] | None

__all__ = ["InventoryCache", "ReleaseInventory", "cached_regular_files", "has_regular_file", "walk"]


@dataclass(slots=True)
class _DirNode:
    """One directory listing, as ``os.walk`` would see it."""

    dirs: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    # Names in ``files`` that are regular files (symlinks followed), matching Path.is_file().
    regular: set[str] = field(default_factory=set)
    # Subdirectories os.walk descends into: every entry of ``dirs`` that is not a symlink or junction.
    children: dict[str, _DirNode] = field(default_factory=dict)
    error: OSError | None = None


def _scan_dir(path: str) -> tuple[_DirNode, list[tuple[str, _DirNode]]]:
    """List ``path`` once; return its node and the subdirectories still to scan."""
    node = _DirNode()
    pending: list[tuple[str, _DirNode]] = []
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    node.dirs.append(entry.name)
                    try:
                        is_link = entry.is_symlink() or bool(getattr(entry, "is_junction", lambda: False)())
                    except OSError:
                        is_link = False
                    if not is_link:
                        child = _DirNode()
                        node.children[entry.name] = child
                        pending.append((entry.path, child))
                    continue
                node.files.append(entry.name)
                try:
                    if entry.is_file():
                        node.regular.add(entry.name)
                except OSError:
                    pass
    except OSError as error:
        # Like os.walk, a directory that cannot be listed (or fails mid-listing)
        # contributes nothing; the error is kept for callers that report it.
        return _DirNode(error=error), []
    return node, pending


def _error_at(error: OSError, path: str) -> OSError:
    """Return ``error`` naming ``path``, as a live walk from that path would."""
    if error.filename == path:
        return error
    clone = copy.copy(error)
    clone.filename = path
    return clone


class ReleaseInventory:
    """An in-memory snapshot of a directory tree, built with one scandir per directory."""

    __slots__ = ("_root",)

    def __init__(self, root: _DirNode) -> None:
        self._root = root

    @classmethod
    def scan(cls, top: StrPath) -> ReleaseInventory:
        root_path = os.fspath(top)
        root, pending = _scan_dir(root_path)
        # Iterative, so deep trees never hit the recursion limit.
        while pending:
            path, target = pending.pop()
            scanned, more = _scan_dir(path)
            target.dirs, target.files, target.regular = scanned.dirs, scanned.files, scanned.regular
            target.children, target.error = scanned.children, scanned.error
            pending.extend(more)
        return cls(root)

    def walk(self, top: StrPath, onerror: OnError = None, *, regular_only: bool = False) -> Iterator[WalkTuple]:
        """Replay ``os.walk(top, onerror=onerror)``.

        Callers may prune the yielded ``dirnames`` in place, exactly as with
        ``os.walk``. With ``regular_only`` the file list holds only regular
        files (symlinks followed), i.e. the names for which ``Path.is_file()``
        is true.
        """
        stack: list[tuple[str, _DirNode]] = [(os.fspath(top), self._root)]
        join = os.path.join
        while stack:
            path, node = stack.pop()
            if node.error is not None:
                if onerror is not None:
                    onerror(_error_at(node.error, path))
                continue
            dirs = list(node.dirs)
            files = [name for name in node.files if name in node.regular] if regular_only else list(node.files)
            yield path, dirs, files
            for name in reversed(dirs):
                child = node.children.get(name)
                if child is not None:
                    stack.append((join(path, name), child))

    def regular_files(self, top: StrPath) -> list[str]:
        """Names of regular files directly in ``top``, in listing order.

        Raises the listing error for an unreadable ``top``, as ``Path.iterdir()`` does.
        """
        if self._root.error is not None:
            raise _error_at(self._root.error, os.fspath(top))
        return [name for name in self._root.files if name in self._root.regular]


_active_cache: ContextVar[dict[str, ReleaseInventory] | None] = ContextVar("release_inventory_cache", default=None)


def _cache_key(top: StrPath) -> str:
    return os.path.normcase(os.path.realpath(os.fspath(top)))


class InventoryCache:
    """Per-prep-run inventory store, active only inside :meth:`activate` blocks.

    The cache is a plain object so one prep run can activate it around several
    stages (disc/category detection, then media discovery) and still scan each
    tree once, while code outside those blocks never sees stale listings.
    """

    __slots__ = ("_inventories",)

    def __init__(self) -> None:
        self._inventories: dict[str, ReleaseInventory] = {}

    @contextlib.contextmanager
    def activate(self) -> Iterator[InventoryCache]:
        token = _active_cache.set(self._inventories)
        try:
            yield self
        finally:
            _active_cache.reset(token)


def _active_inventory(top: StrPath) -> ReleaseInventory | None:
    cache = _active_cache.get()
    if cache is None:
        return None
    key = _cache_key(top)
    inventory = cache.get(key)
    if inventory is None:
        inventory = ReleaseInventory.scan(top)
        cache[key] = inventory
    return inventory


def walk(top: StrPath, onerror: OnError = None, *, regular_only: bool = False) -> Iterator[WalkTuple]:
    """``os.walk(top, onerror=onerror)`` served from the active inventory when there is one."""
    inventory = _active_inventory(top)
    if inventory is not None:
        return inventory.walk(top, onerror, regular_only=regular_only)
    if not regular_only:
        return os.walk(top, onerror=onerror)
    return _walk_regular(top, onerror)


def _walk_regular(top: StrPath, onerror: OnError) -> Iterator[WalkTuple]:
    for dirpath, dirnames, filenames in os.walk(top, onerror=onerror):
        yield dirpath, dirnames, [name for name in filenames if (Path(dirpath) / name).is_file()]


def has_regular_file(top: StrPath, suffixes: Collection[str]) -> bool:
    """Whether any regular file under ``top`` has one of ``suffixes`` (lower-case, with dot).

    Same answer as ``any(p.is_file() and p.suffix.lower() in suffixes for p in Path(top).rglob("*"))``.
    """
    inventory = _active_inventory(top)
    if inventory is not None:
        return any(Path(name).suffix.lower() in suffixes for _dirpath, _dirnames, filenames in inventory.walk(top, regular_only=True) for name in filenames)
    # Without an inventory, only stat the files whose suffix already matches.
    return any(Path(name).suffix.lower() in suffixes and (Path(dirpath) / name).is_file() for dirpath, _dirnames, filenames in os.walk(top) for name in filenames)


def cached_regular_files(top: StrPath) -> list[str] | None:
    """Regular files directly inside ``top`` from the active inventory, or None without one.

    Matches ``[p.name for p in Path(top).iterdir() if p.is_file()]``.
    """
    inventory = _active_inventory(top)
    return inventory.regular_files(top) if inventory is not None else None
