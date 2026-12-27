"""Coordinate the work that concurrent tracker uploads share for one release."""

import asyncio
import weakref

from src.meta import Meta


class _ReleaseLock(asyncio.Lock):
    # locked() can be false during handover to an already queued waiter.
    generation = 0

    def release(self) -> None:
        super().release()
        self.generation += 1


# Locks belong to one event loop, and Web UI runs each start a new one.
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, weakref.WeakValueDictionary[tuple[str, str, str], _ReleaseLock]] = weakref.WeakKeyDictionary()


def _release_lock(meta: Meta, purpose: str) -> _ReleaseLock:
    loop_locks = _locks.setdefault(asyncio.get_running_loop(), weakref.WeakValueDictionary())
    return loop_locks.setdefault((purpose, str(meta.base_dir), str(meta.uuid)), _ReleaseLock())


def release_routing_lock(meta: Meta, proof: bytes = b"") -> _ReleaseLock:
    """Keep link creation release-wide and coordinate checks per payload proof."""
    return _release_lock(meta, "routing" + proof.hex())


def release_metadata_lock(meta: Meta) -> asyncio.Lock:
    """Keep an older snapshot from replacing a more recent tracker acknowledgment."""
    return _release_lock(meta, "metadata")


def release_language_lock(meta: Meta) -> asyncio.Lock:
    """Return the lock that lets one tracker at a time detect or ask for a release's languages.

    The first tracker records the result on ``meta``; the others wait, then
    reuse it instead of prompting again.
    """
    return _release_lock(meta, "languages")


def release_image_lock(meta: Meta) -> asyncio.Lock:
    """Return the lock that lets one tracker at a time capture or host a release's images.

    Trackers upload concurrently, but capturing and hosting images uses state
    they all share: ``meta.imghost``, ``meta.frame_overlay`` and
    ``meta.force_tonemap`` are switched while it runs, and the screenshot
    manifest, ``pack_image_links.json`` and ``meta.json`` are rewritten. The
    first tracker to need pack images or a rehost does that work here; the
    others wait and then reuse what it recorded.

    The lock is not reentrant: never take it while already holding it.
    """
    return _release_lock(meta, "images")
