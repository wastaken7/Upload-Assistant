# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import json
from typing import Any, TypeIs, cast

import cli_ui
import httpx

from src import webui_events
from src.console import logger
from src.meta import Meta
from src.metadata_cache import cache_for, is_cache_miss


def _is_obj_dict(val: object) -> TypeIs[dict[str, object]]:
    return isinstance(val, dict)


def _is_obj_list(val: object) -> TypeIs[list[object]]:
    return isinstance(val, list)


class TvmazeManager:
    async def search_tvmaze(
        self,
        filename: str,
        year: str,
        imdb_id: int | str | None,
        tvdb_id: int | str | None,
        manual_date: str | None = None,
        tvmaze_manual: int | str | None = None,
        return_full_tuple: bool = False,
        base_dir: str = "",
        config: dict[str, Any] | None = None,
    ) -> int | tuple[int, int, int]:
        """Searches TVMaze for a show using TVDB ID, IMDb ID, or a title query.

        - If `return_full_tuple=True`, returns `(tvmaze_id, imdb_id, tvdb_id)`.
        - Otherwise, only returns `tvmaze_id`.
        """
        logger.debug(f"[cyan]Searching TVMaze for TVDB {tvdb_id} or IMDB {imdb_id} or {filename} ({year}) and returning {return_full_tuple}.[/cyan]")
        # Convert TVDB ID to integer
        if isinstance(tvdb_id, (int, str)) and tvdb_id not in ("", "0"):
            try:
                tvdb_id = int(tvdb_id)
            except ValueError, TypeError:
                logger.error(f"[red]Error: tvdb_id is not a valid integer. Received: {tvdb_id}[/red]")
                tvdb_id = 0
        else:
            tvdb_id = 0

        # Handle IMDb ID - ensure it's an integer without tt prefix
        try:
            if isinstance(imdb_id, str) and imdb_id.startswith("tt"):
                imdb_id = int(imdb_id[2:])
            elif isinstance(imdb_id, (int, str)) and imdb_id not in ("", "0"):
                imdb_id = int(imdb_id)
            else:
                imdb_id = 0
        except ValueError, TypeError:
            logger.error(f"[red]Error: imdb_id is not a valid integer. Received: {imdb_id}[/red]")
            imdb_id = 0

        # If manual selection has been provided, return it directly
        if tvmaze_manual:
            try:
                tvmaze_id = int(tvmaze_manual)
                return (tvmaze_id, imdb_id, tvdb_id) if return_full_tuple else tvmaze_id
            except ValueError, TypeError:
                logger.error(f"[red]Error: tvmaze_manual is not a valid integer. Received: {tvmaze_manual}[/red]")
                tvmaze_id = 0
                return (tvmaze_id, imdb_id, tvdb_id) if return_full_tuple else tvmaze_id

        tvmaze_id = 0
        results: list[dict[str, Any]] = []

        async def fetch_tvmaze_data(url: str, params: dict[str, Any]) -> list[dict[str, Any]]:
            """Helper function to fetch data from TVMaze API."""
            response = await self._make_tvmaze_request(url, params, base_dir, config)
            if response:
                return [response] if isinstance(response, dict) else response
            return []

        if tvdb_id:
            results.extend(await fetch_tvmaze_data("https://api.tvmaze.com/lookup/shows", {"thetvdb": tvdb_id}))

        if not results and imdb_id:
            results.extend(await fetch_tvmaze_data("https://api.tvmaze.com/lookup/shows", {"imdb": f"tt{imdb_id:07d}"}))

        if not results:
            search_resp = await fetch_tvmaze_data("https://api.tvmaze.com/search/shows", {"q": filename})
            results.extend([each["show"] for each in search_resp if "show" in each])

        if not results:
            first_two_words = " ".join(filename.split()[:2])
            if first_two_words and first_two_words != filename:
                search_resp = await fetch_tvmaze_data("https://api.tvmaze.com/search/shows", {"q": first_two_words})
                results.extend([each["show"] for each in search_resp if "show" in each])

        # Deduplicate results by TVMaze ID
        seen: set[int] = set()
        unique_results: list[dict[str, Any]] = []
        for show in results:
            show_id = int(show["id"])
            if show_id not in seen:
                seen.add(show_id)
                unique_results.append(show)

        if not unique_results:
            logger.debug("[yellow]No TVMaze results found.[/yellow]")
            return (tvmaze_id, imdb_id, tvdb_id) if return_full_tuple else tvmaze_id

        # Manual selection process
        if manual_date is not None:
            logger.info("[bold]Search results:[/bold]")
            for idx, show in enumerate(unique_results):
                logger.info(f"[bold red]{idx + 1}[/bold red]. [green]{show.get('name', 'Unknown')} (TVmaze ID:[/green] [bold red]{show['id']}[/bold red])")
                logger.info(f"[yellow]   Premiered: {show.get('premiered', 'Unknown')}[/yellow]")
                logger.info(f"   Externals: {json.dumps(show.get('externals', {}), indent=2)}")

            while True:
                try:
                    labels = [f"{show.get('name', 'Unknown')} ({str(show.get('premiered') or '')[:4] or '?'})" for show in unique_results]
                    details = [
                        {
                            "meta": f"TVmaze {show['id']} · premiered {show.get('premiered', 'Unknown')}",
                            "link": f"https://www.tvmaze.com/shows/{show['id']}",
                            "link_label": "TVmaze",
                        }
                        for show in unique_results
                    ]
                    with webui_events.numbered_options(labels, actions=[("0", "Skip")], details=details):
                        choice_raw = cli_ui.ask_string(f"Enter the number of the correct show (1-{len(unique_results)}) or 0 to skip: ")
                    choice = int((choice_raw or "").strip())
                    if choice == 0:
                        logger.info("Skipping selection.")
                        break
                    if 1 <= choice <= len(unique_results):
                        selected_show = unique_results[choice - 1]
                        tvmaze_id = int(selected_show["id"])
                        # set the tvdb id since it's sure to be correct
                        # won't get returned outside manual date since full tuple is not returned
                        if "externals" in selected_show and "thetvdb" in selected_show["externals"]:
                            new_tvdb_id = selected_show["externals"]["thetvdb"]
                            if new_tvdb_id:
                                tvdb_id = int(new_tvdb_id)
                                logger.info(f"[green]Updated TVDb ID to: {tvdb_id}[/green]")
                        logger.info(f"Selected show: {selected_show.get('name')} (TVmaze ID: {tvmaze_id})")
                        break
                    logger.info(f"Invalid choice. Please choose a number between 1 and {len(unique_results)}, or 0 to skip.")
                except ValueError:
                    logger.info("Invalid input. Please enter a number.")
        else:
            selected_show = unique_results[0]
            tvmaze_id = int(selected_show["id"])
            logger.debug(f"[cyan]Automatically selected show: {selected_show.get('name')} (TVmaze ID: {tvmaze_id})[/cyan]")

        if return_full_tuple:
            logger.debug(
                f"[cyan]Returning TVmaze ID: {tvmaze_id} (type: {type(tvmaze_id).__name__}), IMDb ID: {imdb_id} (type: {type(imdb_id).__name__}), TVDB ID: {tvdb_id} (type: {type(tvdb_id).__name__})[/cyan]"
            )
        else:
            logger.debug(f"[cyan]Returning TVmaze ID: {tvmaze_id} (type: {type(tvmaze_id).__name__})[/cyan]")
        return (tvmaze_id, imdb_id, tvdb_id) if return_full_tuple else tvmaze_id

    async def _make_tvmaze_request(
        self,
        url: str,
        params: dict[str, Any],
        base_dir: str = "",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Fetch a TVmaze endpoint (cached); None on 404/HTTP errors, {} on network errors."""
        data, _not_found = await self._fetch_tvmaze(url, params, base_dir, config)
        return data

    async def _fetch_tvmaze(
        self,
        url: str,
        params: dict[str, Any],
        base_dir: str = "",
        config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | list[dict[str, Any]] | None, bool]:
        """Fetch a TVmaze endpoint and report whether it was an explicit 404 Not Found.

        Returns ``(data, not_found)``. ``not_found`` is True only when TVmaze answered 404
        (live or via the negative cache), never for transient HTTP or network failures.
        """
        cache_key = json.dumps({"url": url, "params": params}, sort_keys=True, default=str)
        cache = cache_for(base_dir, config)
        cached = await cache.get("tvmaze", "response", cache_key)
        if not is_cache_miss(cached) and (cached is None or isinstance(cached, (dict, list))):
            # Only 404 responses are cached as None, so a cached None means Not Found.
            return cast(dict[str, Any] | list[dict[str, Any]] | None, cached), cached is None
        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                resp = await client.get(url, params=params, timeout=10)
                if resp.status_code == 200:
                    data: object = resp.json()
                    if _is_obj_dict(data):
                        await cache.set("tvmaze", "response", cache_key, data)
                        return cast(dict[str, Any], data), False
                    if _is_obj_list(data):
                        result = [cast(dict[str, Any], item) for item in data if isinstance(item, dict)]
                        await cache.set("tvmaze", "response", cache_key, result, negative=not bool(result))
                        return result, False
                    return None, False
                if resp.status_code == 404:
                    await cache.set("tvmaze", "response", cache_key, None, negative=True)
                    return None, True
                logger.info(f"[ERROR] TVmaze API error: {resp.status_code}", extra={"markup": False})
                return None, False
        except httpx.HTTPStatusError as e:
            logger.info(f"[ERROR] TVmaze API error: {e.response.status_code}", extra={"markup": False})
        except httpx.RequestError as e:
            logger.info(f"[ERROR] Network error while accessing TVmaze: {e}", extra={"markup": False})
        return cast(dict[str, Any], {}), False

    async def _resolve_show_data(
        self,
        episode_data: dict[str, Any],
        base_dir: str = "",
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        embedded = episode_data.get("_embedded")
        if isinstance(embedded, dict):
            embedded_show = embedded.get("show")
            if isinstance(embedded_show, dict):
                return cast(dict[str, Any], embedded_show)

        links = episode_data.get("_links")
        if isinstance(links, dict):
            show_link = links.get("show")
            if isinstance(show_link, dict) and "href" in show_link:
                show_url = str(show_link["href"])
                show_name = show_link.get("name", "")
                show_resp = await self._make_tvmaze_request(show_url, {}, base_dir, config)
                if isinstance(show_resp, dict) and show_resp:
                    return show_resp
                return {"name": show_name}
        return {}

    @staticmethod
    def _format_episode_data(
        episode_data: dict[str, Any],
        show_data: dict[str, Any],
        default_season: int = 0,
        default_episode: int = 0,
    ) -> dict[str, Any]:
        summary = episode_data.get("summary") or ""
        if summary:
            summary = str(summary).replace("<p>", "").replace("</p>", "").strip()

        series_summary = show_data.get("summary") or ""
        if series_summary:
            series_summary = str(series_summary).replace("<p>", "").replace("</p>", "").strip()

        links_show = episode_data.get("_links", {}).get("show", {}) if isinstance(episode_data.get("_links"), dict) else {}
        ep_image = episode_data.get("image") if isinstance(episode_data.get("image"), dict) else None
        show_image = show_data.get("image") if isinstance(show_data.get("image"), dict) else None

        return {
            "episode_name": episode_data.get("name", ""),
            "overview": summary,
            "season_number": episode_data.get("season", default_season),
            "episode_number": episode_data.get("number", default_episode),
            "air_date": episode_data.get("airdate", ""),
            "runtime": episode_data.get("runtime", 0),
            "series_name": show_data.get("name", links_show.get("name", "") if isinstance(links_show, dict) else ""),
            "series_overview": series_summary,
            "image": ep_image.get("original", None) if ep_image else None,
            "image_medium": ep_image.get("medium", None) if ep_image else None,
            "series_image": show_image.get("original", None) if show_image else None,
            "series_image_medium": show_image.get("medium", None) if show_image else None,
        }

    async def get_tvmaze_episode_data(
        self,
        tvmaze_id: int,
        season: int,
        episode: int,
        meta: Meta | None = None,
    ) -> dict[str, Any] | None:
        url = f"https://api.tvmaze.com/shows/{tvmaze_id}/episodebynumber"
        params: dict[str, Any] = {"season": season, "number": episode, "embed": "show"}
        base_dir = meta.base_dir if meta is not None else ""

        try:
            data, not_found = await self._fetch_tvmaze(url, params, base_dir=base_dir)

            if isinstance(data, dict) and data:
                show_data = await self._resolve_show_data(data, base_dir=base_dir)
                return self._format_episode_data(data, show_data, default_season=season, default_episode=episode)

            # Only fall back to the date lookup on an explicit 404. Transient failures
            # (5xx, 429, network errors) could otherwise pick the wrong episode when
            # several episodes share an airdate.
            if not_found and meta is not None:
                logger.info("[yellow]Episode not found using season/episode, trying date-based lookup...[/yellow]")

                # Try to get airdate from meta data
                airdate = None

                # First priority: manual_date
                if meta.manual_date:
                    manual_date = meta.manual_date
                    if isinstance(manual_date, str):
                        airdate = manual_date
                    logger.debug(f"[cyan]Using manual_date: {airdate}[/cyan]")

                # Second priority: find airdate from tvdb_episode_data using tvdb_episode_id
                elif meta.tvdb_episode_id and meta.tvdb_episode_data:
                    tvdb_episode_id = meta.tvdb_episode_id
                    tvdb_data = meta.tvdb_episode_data

                    episodes: list[dict[str, Any]] = []
                    if isinstance(tvdb_data, dict):
                        tvdb_data_dict = tvdb_data
                        tvdb_episodes_raw = tvdb_data_dict.get("episodes", [])
                        if isinstance(tvdb_episodes_raw, list):
                            episodes = list(cast(list[dict[str, Any]], tvdb_episodes_raw))
                    elif isinstance(tvdb_data, list):
                        episodes = list(cast(list[dict[str, Any]], tvdb_data))

                    for ep in episodes:
                        if ep.get("id") == tvdb_episode_id:
                            ep_airdate = ep.get("aired")
                            if isinstance(ep_airdate, str):
                                airdate = ep_airdate
                                logger.debug(f"[cyan]Found airdate from TVDB episode data: {airdate}[/cyan]")
                                break

                    if not airdate and meta.debug:
                        logger.info(f"[yellow]Could not find airdate for TVDB episode ID {tvdb_episode_id}[/yellow]")

                # Try date-based lookup if we have an airdate
                if isinstance(airdate, str) and airdate:
                    logger.debug(f"[cyan]Attempting TVMaze lookup by date: {airdate}[/cyan]")
                    return await self.get_tvmaze_episode_data_by_date(tvmaze_id, airdate, base_dir=base_dir)
                logger.debug("[yellow]No airdate available for fallback lookup[/yellow]")
                return None

            logger.info(f"[yellow]No episode data found for S{season:02d}E{episode:02d}[/yellow]")
            return None

        except Exception as e:
            logger.info(f"[red]TVMaze Error fetching TVMaze episode data: {e}[/red]")
            return None

    async def get_tvmaze_episode_data_by_date(self, tvmaze_id: int, airdate: str, base_dir: str = "") -> dict[str, Any] | None:
        url = f"https://api.tvmaze.com/shows/{tvmaze_id}/episodesbydate"
        params: dict[str, Any] = {"date": airdate, "embed": "show"}

        try:
            data = await self._make_tvmaze_request(url, params, base_dir=base_dir)

            if isinstance(data, list) and len(data) > 0:
                # Take the first episode from the date (in case multiple episodes aired on same date)
                episode_data = data[0]
                show_data = await self._resolve_show_data(episode_data, base_dir=base_dir)
                return self._format_episode_data(episode_data, show_data)

            logger.info(f"[yellow]No episode data found for date {airdate}[/yellow]")
            return None

        except Exception as e:
            logger.info(f"[red]TVMaze Error fetching TVMaze episode data by date: {e}[/red]")
            return None


tvmaze_manager = TvmazeManager()
