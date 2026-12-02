# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
import html
import json
import os
import re
from typing import Any, TypeIs, cast

import httpx

from src.book_prep import is_valid_book_language, resolve_book_language
from src.console import logger
from src.metadata_cache import cache_for, is_cache_miss

mam_color = "[#eac117]MyAnonamouse[/#eac117]"

# "Torrent Search (JSON)", an endpoint the site's API documentation lists as allowed to automate.
SEARCH_URL = "https://www.myanonamouse.net/tor/js/loadSearchJSONbasic.php"
SEARCH_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Content-Type": "application/json",
}


def mam_session_cookie(config: dict[str, Any] | None) -> str:
    """The mam_id session cookie from DEFAULT.mam_api_key (or mam_id), or the MAM_API_KEY/MAM_ID environment variables."""
    raw_default: object = (config or {}).get("DEFAULT")
    default: dict[str, Any] = raw_default if _is_str_dict(raw_default) else {}
    value = str(default.get("mam_api_key", "") or "").strip() or str(default.get("mam_id", "") or "").strip()
    return value or os.environ.get("MAM_API_KEY", "").strip() or os.environ.get("MAM_ID", "").strip()


async def search_torrents(payload: dict[str, Any], api_key: str) -> list[dict[str, Any]]:
    """One request to the search endpoint; raises on an HTTP or network error so the caller can report it."""
    async with httpx.AsyncClient(follow_redirects=True, cookies={"mam_id": api_key}) as client:
        resp = await client.post(SEARCH_URL, json=payload, headers=SEARCH_HEADERS, timeout=45.0)
    # A session the site does not accept gets "Error, you are not signed in" as HTML (seen with a 403).
    if resp.status_code in (401, 403) or "not signed in" in resp.text[:200].lower():
        raise PermissionError(f"the site did not accept the mam_id session (status {resp.status_code}); a mam_id is locked to the IP or ASN it was created for")
    resp.raise_for_status()
    try:
        data: object = resp.json()
    except ValueError as e:
        raise RuntimeError("search returned a reply that is not JSON") from e
    if not _is_str_dict(data):
        raise RuntimeError("search returned an unexpected reply")
    if error := data.get("error"):
        # Assumed wording of an empty search (not yet seen live). Any other error stops the
        # searches, and the user is then asked to search the site by hand.
        if "nothing returned" in str(error).lower():
            return []
        raise RuntimeError(f"search error: {error}")
    items: object = data.get("data")
    if not isinstance(items, list):
        return []
    return [item for item in cast(list[object], items) if _is_str_dict(item)]


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


class MyAnonamouseManager:
    def _parse_torrent_info(self, item: dict[str, Any]) -> dict[str, Any]:
        logger.debug(f"{mam_color} raw item: {item}")

        metadata: dict[str, Any] = {}

        # Title & Name
        title = item.get("title") or item.get("name")
        if title:
            metadata["title"] = html.unescape(str(title)).strip()

        # Authors
        author_info = item.get("author_info")
        if author_info:
            try:
                author_dict: dict[str, Any]
                if isinstance(author_info, str):
                    author_dict = json.loads(author_info)
                elif _is_str_dict(author_info):
                    author_dict = author_info
                else:
                    author_dict = {}
                authors = [html.unescape(str(name)).strip() for name in author_dict.values()]
                if authors:
                    metadata["author"] = ", ".join(authors)
            except Exception as e:
                logger.debug(f"{mam_color}: [yellow]Warning: Could not parse MAM authors: {e}[/yellow]")

        # Narrator
        narrator_info = item.get("narrator_info")
        if narrator_info:
            try:
                narrator_dict: dict[str, Any]
                if isinstance(narrator_info, str):
                    narrator_dict = json.loads(narrator_info)
                elif _is_str_dict(narrator_info):
                    narrator_dict = narrator_info
                else:
                    narrator_dict = {}
                narrators = [html.unescape(str(name)).strip() for name in narrator_dict.values()]
                if narrators:
                    metadata["narrator"] = ", ".join(narrators)
            except Exception as e:
                logger.debug(f"[yellow]Warning: Could not parse MAM narrators: {e}[/yellow]")

        # Description -> overview
        description = item.get("description")
        if description:
            # Unescape html entities
            unescaped_desc = html.unescape(str(description)).strip()
            metadata["overview"] = unescaped_desc

        # ISBN
        isbn = item.get("isbn")
        if isbn:
            cleaned_isbn = re.sub(r"[-\s]", "", str(isbn))
            if cleaned_isbn:
                metadata["isbn"] = cleaned_isbn

        # ASIN
        asin = item.get("asin") or item.get("ASIN")
        if asin:
            cleaned_asin = str(asin).strip()
            if cleaned_asin:
                metadata["asin"] = cleaned_asin

        # Language
        lang = item.get("lang_code")
        if lang:
            try:
                full, iso3 = resolve_book_language(str(lang))
                if is_valid_book_language(full, iso3):
                    metadata["book_language"] = full
                    if iso3:
                        metadata["book_language_iso"] = iso3
            except Exception as ex:
                logger.debug(f"[yellow]Warning: Could not resolve language '{lang}': {ex}[/yellow]")

        """ Not useful for now, too polluted
        # Tags -> keywords
        tags = item.get("tags")
        if tags:
            words = str(tags).split()
            cleaned_words = [w.strip().lower() for w in words if w.strip()]
            if cleaned_words:
                metadata["keywords"] = ", ".join(cleaned_words)
        """

        # Cover
        mam_id = item.get("id")
        poster_type = item.get("poster_type")
        if mam_id and poster_type:
            ext = "jpeg"
            if "png" in str(poster_type).lower():
                ext = "png"
            elif "gif" in str(poster_type).lower():
                ext = "gif"
            metadata["artwork_url"] = f"https://cdn.myanonamouse.net/t/p/large/{mam_id}.{ext}"

        # Comic / Manga detection
        catname = str(item.get("catname") or "").lower()
        tags = str(item.get("tags") or "").lower()
        categories = str(item.get("categories") or "").lower()

        if "comic" in catname or "comic" in tags or "comic" in categories:
            metadata["comic"] = True
        if "manga" in catname or "manga" in tags or "manga" in categories:
            metadata["manga"] = True
        if "magazine" in catname or "magazine" in tags or "magazine" in categories:
            metadata["magazine"] = True
        if "newspaper" in catname or "newspaper" in tags or "newspaper" in categories:
            metadata["newspaper"] = True

        return metadata

    async def search_by_id(self, torrent_id: str, base_dir: str = "", api_key: str = "") -> dict[str, Any] | None:
        """
        Search MyAnonamouse API by torrent ID.
        Returns a dict of metadata or None if not found/error.
        """
        clean_id = torrent_id.strip()
        if not clean_id or not clean_id.isdigit():
            return None

        cache = cache_for(base_dir)
        cached_data = await cache.get("myanonamouse", "torrent", clean_id)
        if not is_cache_miss(cached_data) and _is_str_dict(cached_data):
            if cached_data.get("not_found"):
                return None
            logger.info(f"{mam_color}: ID match found (cached): {clean_id}")
            return cached_data

        if not api_key:
            logger.debug(f"{mam_color}: [yellow]API key/session cookie not configured, skipping search[/yellow]")
            return None

        url = SEARCH_URL
        payload: dict[str, object] = {"tor": {"id": int(clean_id)}, "description": "", "isbn": ""}
        headers = SEARCH_HEADERS
        cookies = {"mam_id": api_key}

        logger.debug(f"{mam_color}: Searching API for ID: {clean_id}")

        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                resp = await client.post(url, json=payload, headers=headers, cookies=cookies, timeout=15.0)
                if resp.status_code == 200:
                    data = resp.json()
                    if "data" in data and isinstance(data["data"], list) and data["data"]:
                        metadata = self._parse_torrent_info(data["data"][0])
                        if metadata:
                            logger.info(f"{mam_color}: match found: {metadata.get('title')}")

                            await cache.set("myanonamouse", "torrent", clean_id, metadata)

                            return metadata
                    else:
                        logger.info(f"{mam_color}: [yellow]No items found for ID: {clean_id}[/yellow]")
                        await cache.set("myanonamouse", "torrent", clean_id, {"not_found": True}, negative=True)
                elif resp.status_code in (401, 403):
                    logger.info(
                        f"{mam_color}: [bold red]API: Unauthorized/Forbidden (Status {resp.status_code}). Check your mam_api_key/mam_id and IP locked session cookie setting on the website.[/bold red]"
                    )
                else:
                    logger.info(f"{mam_color}: [red]API returned error status code {resp.status_code} for ID: {clean_id}[/red]")
        except Exception as e:
            logger.info(f"{mam_color}: [red]API: Network or query error for ID {clean_id}: {e}[/red]")

        return None


myanonamouse_manager = MyAnonamouseManager()
