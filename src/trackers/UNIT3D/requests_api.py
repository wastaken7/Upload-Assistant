# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Shared helpers for UNIT3D ``/api/requests/filter`` request matching.

Every UNIT3D tracker that declares ``requests_url`` goes through
:func:`fetch_unit3d_requests`. The helper:

* reuses one process-wide SSL context, so building an ``httpx.AsyncClient`` per
  tracker no longer blocks the event loop for ~20 ms while CA certificates load
  (concurrent tracker checks used to serialise on that work);
* remembers endpoints that answered 404/405/501 for the rest of the session and
  never queries them again;
* normalises request rows (bounty, votes, claimed, ...) and orders them by
  bounty so the most valuable requests are surfaced first.
"""

from __future__ import annotations

import functools
import math
import re
import ssl
from typing import Any, TypeIs

import httpx

from src.api_key_expiry import observe_tracker_response
from src.console import logger
from src.meta import Meta

JsonDict = dict[str, Any]

# Status codes meaning "this tracker has no request API" rather than a transient failure.
UNSUPPORTED_STATUSES: frozenset[int] = frozenset({404, 405, 501})

# (TRACKER, url) -> HTTP status that marked the endpoint unsupported for this session.
_unsupported_endpoints: dict[tuple[str, str], int] = {}

_REQUEST_FILTER_SUFFIX = re.compile(r"/api/requests/filter$")


@functools.cache
def shared_ssl_context() -> ssl.SSLContext:
    """Return the SSL context ``httpx.AsyncClient()`` would build by default, built once."""
    return httpx.create_ssl_context(trust_env=True)


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context())


def is_unsupported(tracker: str, url: str) -> bool:
    return (tracker.upper(), url) in _unsupported_endpoints


def reset_unsupported_cache() -> None:
    _unsupported_endpoints.clear()


def _is_obj_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _is_str_dict(value: object) -> TypeIs[dict[str, Any]]:
    return isinstance(value, dict)


def _is_finite_number(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _parse_votes(votes: Any) -> int | None:
    if isinstance(votes, bool):
        return None
    if isinstance(votes, int):
        return votes if votes >= 0 else None
    if isinstance(votes, str):
        stripped = votes.strip()
        if stripped.isascii() and stripped.isdigit():
            return int(stripped)
    return None


def bounty_value(bounty: Any) -> float:
    """Numeric bounty for sorting; unparseable, non-finite, or missing bounties rank last."""
    if isinstance(bounty, bool):
        return 0.0
    if isinstance(bounty, int | float):
        try:
            parsed = float(bounty)
        except OverflowError:
            return 0.0
        return parsed if math.isfinite(parsed) else 0.0
    if isinstance(bounty, str):
        try:
            parsed = float(bounty.replace(",", "").strip())
        except ValueError:
            return 0.0
        return parsed if math.isfinite(parsed) else 0.0
    return 0.0


def format_bounty(bounty: Any, votes: Any = None) -> str:
    """Human-readable bounty, e.g. ``5,000`` or ``1,250.5 (3 votes)``; raw text is passed through."""
    if bounty in (None, ""):
        text = "none"
    elif isinstance(bounty, bool):
        text = str(bounty)
    elif (isinstance(bounty, int | float) and _is_finite_number(bounty)) or (isinstance(bounty, str) and _looks_numeric(bounty)):
        amount = bounty_value(bounty)
        text = f"{amount:,.0f}" if amount.is_integer() else f"{amount:,.2f}".rstrip("0").rstrip(".")
    else:
        text = str(bounty)
    vote_count = _parse_votes(votes)
    if vote_count is not None and vote_count > 0:
        text += f" ({vote_count} vote{'s' if vote_count != 1 else ''})"
    return text


def _looks_numeric(value: str) -> bool:
    try:
        parsed = float(value.replace(",", "").strip())
    except ValueError:
        return False
    return math.isfinite(parsed)


def request_web_url(api_url: str, request_id: Any) -> str:
    """Map ``https://site/api/requests/filter`` to the request's web page."""
    return _REQUEST_FILTER_SUFFIX.sub(f"/requests/{request_id}", api_url)


def parse_request_items(tracker: str, data: object) -> list[JsonDict] | None:
    """Normalise a ``/api/requests/filter`` payload; ``None`` when the shape is unexpected."""
    if not _is_str_dict(data):
        return None
    data_val = data.get("data")
    results_val = data.get("results")
    if _is_obj_list(data_val):
        rows = [item for item in data_val if _is_str_dict(item)]
    elif _is_obj_list(results_val):
        rows = [item for item in results_val if _is_str_dict(item)]
    else:
        return None

    is_hawke = tracker.upper() == "HAWKEUNO"
    requests: list[JsonDict] = []
    for each in rows:
        attributes = each.get("attributes", each) if is_hawke else each
        if not _is_str_dict(attributes):
            continue
        requests.append(
            {
                "id": each.get("id") if is_hawke else attributes.get("id"),
                "name": attributes.get("name"),
                "description": attributes.get("description"),
                "category": attributes.get("category_id"),
                "type": attributes.get("type_id"),
                "resolution": attributes.get("resolution_id"),
                "bounty": attributes.get("bounty"),
                "votes": attributes.get("votes"),
                "status": attributes.get("status"),
                "claimed": attributes.get("claimed"),
                "season": attributes.get("season_number"),
                "episode": attributes.get("episode_number"),
            }
        )
    return requests


def sort_by_bounty(requests: list[JsonDict]) -> list[JsonDict]:
    """Highest bounty first; ties keep the tracker's original order."""
    return sorted(requests, key=lambda item: bounty_value(item.get("bounty")), reverse=True)


async def fetch_unit3d_requests(config: dict[str, Any], meta: Meta, tracker: str, url: str) -> list[JsonDict]:
    """Query a UNIT3D ``/api/requests/filter`` endpoint for ``meta.tmdb``; never raises."""
    tracker = tracker.upper()
    if meta.tmdb is None:
        return []
    if is_unsupported(tracker, url):
        logger.debug(f"Skipping request search on {tracker}: endpoint previously returned HTTP {_unsupported_endpoints[(tracker, url)]}")
        return []

    logger.debug(f"[bold green]Searching for existing requests on {tracker}[/bold green]")
    try:
        trackers_cfg = config.get("TRACKERS")
        tracker_cfg = trackers_cfg.get(tracker) if isinstance(trackers_cfg, dict) else None
        raw_api_key = tracker_cfg.get("api_key") if isinstance(tracker_cfg, dict) else None
        api_key = raw_api_key.strip() if isinstance(raw_api_key, str) else ""
        if not api_key:
            logger.debug(f"Skipping request search on {tracker}: missing api_key")
            return []
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        params = {"tmdbId": meta.tmdb} if tracker == "HAWKEUNO" else {"tmdb": meta.tmdb}
        async with _new_client() as client:
            response = await client.get(url=url, headers=headers, params=params)
        if response.status_code in UNSUPPORTED_STATUSES:
            _unsupported_endpoints[(tracker, url)] = response.status_code
            logger.info(f"[yellow]{tracker} does not support request search (HTTP {response.status_code}); skipping it for this session.[/yellow]")
            return []
        if response.status_code != 200:
            logger.info(f"[bold red]Failed to search torrents on {tracker}. HTTP Status: {response.status_code}")
            return []
        data: object = response.json()
        observe_tracker_response(config, meta, tracker, response, payload=data)
        requests = parse_request_items(tracker, data)
        if requests is None:
            logger.info(f"[bold red]Unexpected response format: {type(data)}[/bold red]")
            return []
        return sort_by_bounty(requests)
    except httpx.TimeoutException:
        logger.info("[bold red]Request timed out after 10 seconds")
        return []
    except httpx.RequestError as e:
        logger.info(f"[bold red]Unable to search for existing torrents: {e}")
        return []
    except Exception as e:
        logger.error(f"[bold red]Unexpected error: {e}")
        return []
