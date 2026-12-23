# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Opt-in helpers for the native UNIT3D ``/api/torrents/check-slot`` endpoint.

A tracker opts in by declaring a non-empty ``slot_url`` class attribute; nothing
here assumes the endpoint exists on a tracker that does not.
"""

import asyncio
from collections.abc import Awaitable
from typing import Any, cast

import httpx

from src.console import logger

# HTTP statuses that mean "this site has no such endpoint": stop asking for the session.
_UNSUPPORTED_STATUSES = frozenset({404, 405, 501})
_unsupported_slot_urls: set[str] = set()


def reset_unsupported_slot_urls() -> None:
    """Clear the session cache of slot endpoints known to be unsupported."""
    _unsupported_slot_urls.clear()


def supports_native_slot(tracker: object) -> bool:
    """True when the tracker declares ``slot_url`` and it has not answered 404/405/501 this session."""
    slot_url = getattr(tracker, "slot_url", "")
    return bool(slot_url) and slot_url not in _unsupported_slot_urls


def parse_slot_answer(payload: object) -> tuple[bool, str] | None:
    """Pull ``(available, message)`` from a check-slot body, flat or wrapped in ``data``."""
    if not isinstance(payload, dict):
        return None
    answer = cast(dict[str, Any], payload)
    if isinstance(answer.get("data"), dict) and "available" not in answer:
        answer = cast(dict[str, Any], answer["data"])
    available = answer.get("available")
    if not isinstance(available, bool):
        return None
    return available, str(answer.get("message") or "").strip()


async def fetch_native_slot(tracker_name: str, slot_url: str, api_key: str, params: dict[str, Any]) -> tuple[bool, str] | None:
    """Ask the site's slot endpoint; None when it gives no usable answer (basic dupe check applies)."""
    if not slot_url or slot_url in _unsupported_slot_urls:
        return None
    headers = {"authorization": f"Bearer {api_key}", "accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            response = await client.get(slot_url, params=params, headers=headers)
        payload: object = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as e:
        logger.info(f"{tracker_name}: [yellow]Slot check failed ({e}); using the basic dupe check.[/yellow]")
        return None
    if response.status_code in _UNSUPPORTED_STATUSES:
        _unsupported_slot_urls.add(slot_url)
    parsed = parse_slot_answer(payload)
    if parsed is None:
        reason = f"unavailable (HTTP {response.status_code})" if not isinstance(payload, dict) else "gave no answer"
        logger.info(f"{tracker_name}: [yellow]Slot check {reason}; using the basic dupe check.[/yellow]")
    return parsed


async def gather_with_slot[T](search: Awaitable[T], slot: Awaitable[Any]) -> tuple[T, Any]:
    """Run the dupe search and the slot check together; a slot failure never fails the search."""
    results = await asyncio.gather(search, slot, return_exceptions=True)
    search_result, slot_result = results
    if isinstance(search_result, BaseException) and not isinstance(search_result, Exception):
        raise search_result
    if isinstance(slot_result, BaseException) and not isinstance(slot_result, Exception):
        raise slot_result
    if isinstance(search_result, BaseException):
        raise search_result
    if isinstance(slot_result, BaseException):
        logger.info(f"Slot check raised {type(slot_result).__name__}; using the basic dupe check.")
        slot_result = None
    return cast(T, search_result), slot_result
