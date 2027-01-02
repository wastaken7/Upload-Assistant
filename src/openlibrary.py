# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import re
from typing import Any, TypeIs

import httpx

from src.console import logger
from src.metadata_cache import MetadataCache, cache_for, is_cache_miss

openlibrary_color_str = "[#e1d8c1]OpenLibrary[/#e1d8c1]"


def _is_str_dict(val: object) -> TypeIs[dict[str, Any]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[Any]]:
    return isinstance(val, list)


class OpenLibraryManager:
    async def get_first_publish_year(
        self, work_id: str, client: httpx.AsyncClient, cache: MetadataCache
    ) -> str:
        """Fetch earliest known publication year across editions of a Work."""
        clean_work_id = work_id.strip().split("/")[-1]
        if not clean_work_id:
            return ""

        cached_data = await cache.get("openlibrary", "work_first_year", clean_work_id)
        if not is_cache_miss(cached_data) and _is_str_dict(cached_data):
            return str(cached_data.get("first_publish_year", ""))

        limit = 100
        offset = 0
        max_pages = 10
        years: list[int] = []
        try:
            for _ in range(max_pages):
                url = (
                    f"https://openlibrary.org/works/{clean_work_id}/editions.json"
                    f"?limit={limit}&offset={offset}"
                )
                resp = await client.get(url, timeout=10.0)
                if resp.status_code != 200:
                    break
                payload = resp.json()
                if not _is_str_dict(payload):
                    break
                entries = payload.get("entries", [])
                if not _is_obj_list(entries) or not entries:
                    break

                for entry in entries:
                    if not _is_str_dict(entry):
                        continue
                    pub_date = entry.get("publish_date")
                    if not pub_date:
                        continue
                    match = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", str(pub_date))
                    if match:
                        year = int(match.group(0))
                        if year <= 2027:
                            years.append(year)

                size = payload.get("size")
                offset += len(entries)
                if isinstance(size, int) and offset >= size:
                    break
                if len(entries) < limit:
                    break
        except Exception as e:
            logger.debug(
                f"[yellow]Warning: Error fetching first publish year for {clean_work_id}: {e}[/yellow]"
            )

        first_year = str(min(years)) if years else ""
        if first_year:
            await cache.set("openlibrary", "work_first_year", clean_work_id, {"first_publish_year": first_year})
        else:
            await cache.set("openlibrary", "work_first_year", clean_work_id, {}, negative=True)
        return first_year

    async def get_author_name(self, author_key: str, client: httpx.AsyncClient, cache: MetadataCache) -> str:
        """Fetch an author name from a key such as /authors/OL26320A."""
        author_id = author_key.split("/")[-1]
        cached_data = await cache.get("openlibrary", "author", author_id)
        if not is_cache_miss(cached_data) and _is_str_dict(cached_data):
            return str(cached_data.get("name", ""))

        url = f"https://openlibrary.org/authors/{author_id}.json"
        try:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 200:
                data = resp.json()
                name = data.get("name") or data.get("personal_name") or ""
                if name:
                    await cache.set("openlibrary", "author", author_id, {"name": name})
                else:
                    await cache.set("openlibrary", "author", author_id, {}, negative=True)
                return name
            if resp.status_code == 404:
                await cache.set("openlibrary", "author", author_id, {}, negative=True)
        except Exception as e:
            logger.debug(f"[yellow]Warning: Error fetching author name for {author_id}: {e}[/yellow]")
        return ""

    async def search_by_work_id(self, work_id: str, base_dir: str = "") -> dict[str, Any] | None:
        """Search OpenLibrary by Work ID (e.g. OL45883W)."""
        work_id = work_id.strip()
        if not work_id:
            return None

        cache = cache_for(base_dir)
        cached_data = await cache.get("openlibrary", "work", work_id)
        if not is_cache_miss(cached_data) and _is_str_dict(cached_data):
            if cached_data.get("not_found"):
                logger.info(f"{openlibrary_color_str}: Work match not found (cached): {work_id}")
                return None
            logger.info(f"{openlibrary_color_str}: Work match found (cached): {work_id}")
            return cached_data

        url = f"https://openlibrary.org/works/{work_id}.json"
        logger.debug(f"[cyan]{openlibrary_color_str}: Searching API for Work ID: {work_id}[/cyan]")

        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                resp = await client.get(url, timeout=10.0)
                if resp.status_code == 200:
                    data = resp.json()
                    metadata: dict[str, Any] = {}

                    title = data.get("title")
                    if title:
                        subtitle = data.get("subtitle")
                        metadata["title"] = f"{title}: {subtitle}" if subtitle else title

                        description = data.get("description")
                        if description:
                            value = str(description.get("value", "")) if _is_str_dict(description) else str(description)
                            metadata["overview"] = re.sub(r"<[^>]+>", "", value).strip()

                        covers = data.get("covers")
                        if covers and _is_obj_list(covers) and isinstance(covers[0], int) and covers[0] > 0:
                            metadata["artwork_url"] = f"https://covers.openlibrary.org/b/id/{covers[0]}-L.jpg"

                        author_names: list[str] = []
                        for author_entry in data.get("authors", []):
                            author_obj = author_entry.get("author")
                            if author_obj and "key" in author_obj:
                                author_name = await self.get_author_name(author_obj["key"], client, cache)
                                if author_name:
                                    author_names.append(author_name)
                        if author_names:
                            metadata["author"] = ", ".join(author_names)

                        subjects = data.get("subjects")
                        if subjects and _is_obj_list(subjects):
                            subject_list = [str(subject) for subject in subjects[:10] if subject]
                            metadata["keywords"] = list(subject_list)
                            metadata["genres"] = list(subject_list)
                        
                        candidates: list[int] = []
                        first_pub_date = data.get("first_publish_date")
                        if first_pub_date:
                            match = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", str(first_pub_date))
                            if match:
                                yr = int(match.group(0))
                                if yr <= 2027:
                                    candidates.append(yr)

                        first_year = await self.get_first_publish_year(work_id, client, cache)
                        if first_year:
                            match = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", str(first_year))
                            if match:
                                yr = int(match.group(0))
                                if yr <= 2027:
                                    candidates.append(yr)

                        if candidates:
                            metadata["original_publish_year"] = str(min(candidates))

                        metadata["openlibrary"] = work_id
                        await cache.set("openlibrary", "work", work_id, metadata)
                        return metadata

                    logger.info(f"{openlibrary_color_str}: No metadata found for Work ID: {work_id}")
                    await cache.set("openlibrary", "work", work_id, {"not_found": True}, negative=True)
                else:
                    logger.info(f"{openlibrary_color_str}: API returned error status code {resp.status_code} for Work ID: {work_id}")
                    if resp.status_code == 404:
                        await cache.set("openlibrary", "work", work_id, {"not_found": True}, negative=True)
        except Exception as e:
            logger.info(f"{openlibrary_color_str}: Network or query error for Work ID {work_id}: {e}")

        return None

    async def search_by_isbn(self, isbn: str, base_dir: str = "") -> dict[str, Any] | None:
        """Search OpenLibrary by ISBN."""
        clean_isbn = re.sub(r"[-\s]", "", isbn)
        if not clean_isbn:
            return None
    

        cache = cache_for(base_dir)
        cached_data = await cache.get("openlibrary", "isbn", clean_isbn)
        if not is_cache_miss(cached_data) and _is_str_dict(cached_data):
            if cached_data.get("not_found"):
                logger.info(f"{openlibrary_color_str}: ISBN match not found (cached): {clean_isbn}")
                return None
            logger.info(f"{openlibrary_color_str}: ISBN match found (cached): {clean_isbn}")
            return cached_data

        bibkey = f"ISBN:{clean_isbn}"
        url = f"https://openlibrary.org/api/books?bibkeys={bibkey}&jscmd=details&format=json"
        logger.debug(f"[cyan]{openlibrary_color_str}: Searching API for ISBN: {clean_isbn}[/cyan]")

        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                resp = await client.get(url, timeout=10.0)
                if resp.status_code == 200:
                    res_data = resp.json()
                    book_data = res_data.get(bibkey)
                    if book_data:
                        details = book_data.get("details", {})
                        works = details.get("works", [])
                        work_key: str = works[0].get("key", "") if works and _is_obj_list(works) else ""
                        
                        if work_key:
                            work_id = work_key.split("/")[-1]
                            metadata = await self.search_by_work_id(work_id, base_dir)
                            if metadata:
                                publishers = details.get("publishers")
                                if publishers and _is_obj_list(publishers) and not metadata.get("publisher"):
                                    metadata["publisher"] = ", ".join(publishers)

                                edition_date = str(details.get("publish_date") or "").strip()
                                if edition_date:
                                    metadata["edition_release_date"] = edition_date

                                if not metadata.get("original_publish_year"):
                                    first_year = await self.get_first_publish_year(work_id, client, cache)
                                    if first_year:
                                        metadata["original_publish_year"] = first_year 
                                self._add_year(metadata, edition_date)

                                metadata["isbn"] = clean_isbn
                                await cache.set("openlibrary", "isbn", clean_isbn, metadata)
                                return metadata

                        metadata = self._metadata_from_book_details(book_data, details, clean_isbn)
                        if metadata:
                            await cache.set("openlibrary", "isbn", clean_isbn, metadata)
                            return metadata
                        await cache.set("openlibrary", "isbn", clean_isbn, {"not_found": True}, negative=True)
                        return None

                    logger.info(f"{openlibrary_color_str}: No items found for ISBN: {clean_isbn}")
                    await cache.set("openlibrary", "isbn", clean_isbn, {"not_found": True}, negative=True)
                else:
                    logger.info(f"{openlibrary_color_str}: API returned error status code {resp.status_code} for ISBN: {clean_isbn}")
                    if resp.status_code == 404:
                        await cache.set("openlibrary", "isbn", clean_isbn, {"not_found": True}, negative=True)
        except Exception as e:
            logger.info(f"{openlibrary_color_str}: Network or query error for ISBN {clean_isbn}: {e}")

        return None

    @staticmethod
    def _add_year(metadata: dict[str, Any], publish_date: Any) -> None:
        if publish_date and not metadata.get("year"):
            year_match = re.search(r"\b\d{4}\b", str(publish_date))
            if year_match:
                year = year_match.group(0)
                metadata["year"] = year
                metadata["search_year"] = int(year)

    def _metadata_from_book_details(self, book_data: dict[str, Any], details: dict[str, Any], isbn: str) -> dict[str, Any]:
        title = details.get("title")
        if not title:
            return {}

        subtitle = details.get("subtitle")
        metadata: dict[str, Any] = {"title": f"{title}: {subtitle}" if subtitle else title, "isbn": isbn}
        author_names: list[str] = [author.get("name") for author in details.get("authors", []) if author.get("name")]
        if author_names:
            metadata["author"] = ", ".join(author_names)
        publishers = details.get("publishers")
        if publishers and _is_obj_list(publishers):
            metadata["publisher"] = ", ".join(publishers)
        self._add_year(metadata, details.get("publish_date"))
        thumbnail_url = book_data.get("thumbnail_url")
        if thumbnail_url:
            metadata["artwork_url"] = thumbnail_url.replace("-S.jpg", "-L.jpg")
        return metadata


openlibrary_manager = OpenLibraryManager()
