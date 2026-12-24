# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
from collections.abc import Mapping
from typing import Any, cast

import httpx

from src.console import logger

MovieInfo = dict[str, Any]

# Only these are stripped when comparing names; a generic last ".xxx" is part of names like "...H.265-GROUP".
VIDEO_EXTENSIONS = (".mkv", ".mp4", ".m2ts", ".ts", ".avi", ".m4v", ".wmv")


def normalize_release_name(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    for extension in VIDEO_EXTENSIONS:
        if base.endswith(extension):
            return base[: -len(extension)]
    return base


class RadarrManager:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.default_config = cast(dict[str, Any], config.get("DEFAULT", {}))

    async def get_radarr_data(self, tmdb_id: int | None = None, filename: str | None = None) -> MovieInfo | None:
        if not any(key.startswith("radarr_api_key") for key in self.default_config):
            logger.info("[red]No Radarr API keys are configured.[/red]")
            return None

        # Try each Radarr instance until we get valid data
        instance_index = 0
        max_instances = 4  # Limit instances to prevent infinite loops
        had_failure = False

        while instance_index < max_instances:
            # Determine the suffix for this instance
            suffix = "" if instance_index == 0 else f"_{instance_index}"
            api_key_name = f"radarr_api_key{suffix}"
            url_name = f"radarr_url{suffix}"

            # Check if this instance exists in config
            api_key_value = self.default_config.get(api_key_name)
            if not isinstance(api_key_value, str) or not api_key_value.strip():
                # This slot isn't configured; try the next suffix (supports configs starting at _1)
                instance_index += 1
                continue

            # Get instance-specific configuration
            base_url_value = self.default_config.get(url_name)
            if not isinstance(base_url_value, str) or not base_url_value.strip():
                instance_index += 1
                continue

            if not tmdb_id and not filename:
                instance_index += 1
                continue

            api_key = api_key_value.strip()
            base_url = base_url_value.strip().rstrip("/")
            instance = instance_index if instance_index > 0 else "default"

            logger.debug(f"[blue]Trying Radarr instance {instance}[/blue]")

            headers = {"X-Api-Key": api_key, "Content-Type": "application/json"}

            logger.debug(f"[green]TMDB ID {tmdb_id}[/green]")

            try:
                async with httpx.AsyncClient() as client:
                    use_parse = False
                    if tmdb_id:
                        response = await client.get(f"{base_url}/api/v3/movie?tmdbId={tmdb_id}&excludeLocalCovers=true", headers=headers, timeout=10.0)
                    else:
                        parse_response = await self._get_parse(client, base_url, headers, cast(str, filename), instance)
                        if parse_response is not None and parse_response.status_code == 200:
                            response = parse_response
                            use_parse = True
                        else:
                            response = await client.get(f"{base_url}/api/v3/movie/lookup", params={"term": filename}, headers=headers, timeout=10.0)

                    logger.debug(f"[blue]Radarr URL:[/blue] {response.request.url}")

                    if response.status_code == 200:
                        data = response.json()

                        logger.debug(f"[blue]Radarr Response Status:[/blue] {response.status_code}")
                        logger.debug(f"[blue]Radarr Response Data:[/blue] {data}")

                        # Check if we got valid data by trying to extract movie info
                        movie_data = self.extract_parse_data(data) if use_parse else await self.extract_movie_data(data, filename)

                        if movie_data and (movie_data.get("imdb_id") or movie_data.get("tmdb_id")):
                            logger.info(f"[green]Found valid movie data from Radarr instance {instance}[/green]")
                            return movie_data
                        logger.debug(f"Movie not in Radarr instance {instance}")
                    else:
                        had_failure = True
                        logger.info(f"[yellow]Failed to fetch from Radarr instance {instance}: {response.status_code} - {response.text}[/yellow]")

            except httpx.TimeoutException:
                had_failure = True
                logger.info(f"[red]Timeout when fetching from Radarr instance {instance}[/red]")
            except httpx.RequestError as e:
                had_failure = True
                logger.error(f"[red]Error fetching from Radarr instance {instance}: {e}[/red]")
            except Exception as e:
                had_failure = True
                logger.error(f"[red]Unexpected error with Radarr instance {instance}: {e}[/red]")

            # Move to the next instance
            instance_index += 1

        # If we got here, no instances provided valid data
        if had_failure:
            logger.info("[yellow]No Radarr instance returned valid movie data.[/yellow]")
        else:
            logger.debug("Movie not in Radarr.")
        return None

    async def _get_parse(self, client: httpx.AsyncClient, base_url: str, headers: dict[str, str], filename: str, instance: int | str) -> httpx.Response | None:
        """Ask Radarr to parse the release name. Returns None when the request itself fails, so the caller can fall back."""
        try:
            response = await client.get(f"{base_url}/api/v3/parse", params={"title": filename}, headers=headers, timeout=10.0)
        except httpx.RequestError as e:
            logger.debug(f"Radarr instance {instance} /parse failed ({type(e).__name__}); falling back to movie lookup")
            return None
        if response.status_code != 200:
            logger.debug(f"Radarr instance {instance} /parse returned {response.status_code}; falling back to movie lookup")
        return response

    @staticmethod
    def _movie_info(movie: Mapping[str, Any], release_group: Any) -> MovieInfo:
        return {
            "imdb_id": int(str(movie.get("imdbId", "tt0")).replace("tt", "")) if movie.get("imdbId") else None,
            "tmdb_id": movie.get("tmdbId", None),
            "year": movie.get("year", None),
            "genres": movie.get("genres", []),
            "release_group": release_group if release_group else None,
        }

    def extract_parse_data(self, parse_data: Any) -> MovieInfo | None:
        if not isinstance(parse_data, Mapping):
            return None
        data = cast(Mapping[str, Any], parse_data)
        movie = data.get("movie")
        if not isinstance(movie, Mapping):
            return None
        movie = cast(Mapping[str, Any], movie)

        movie_file = movie.get("movieFile")
        parsed_info = data.get("parsedMovieInfo")
        # The parsed name is the release being uploaded; the library file may come from another group
        release_group = cast(Mapping[str, Any], parsed_info).get("releaseGroup") if isinstance(parsed_info, Mapping) else None
        if not release_group and isinstance(movie_file, Mapping):
            release_group = cast(Mapping[str, Any], movie_file).get("releaseGroup")

        return self._movie_info(movie, release_group)

    async def extract_movie_data(self, radarr_data: Any, filename: str | None = None) -> MovieInfo | None:
        if not radarr_data or not isinstance(radarr_data, list):
            return {"imdb_id": None, "tmdb_id": None, "year": None, "genres": [], "release_group": None}
        items = cast(list[Mapping[str, Any]], radarr_data)
        if len(items) == 0:
            return {"imdb_id": None, "tmdb_id": None, "year": None, "genres": [], "release_group": None}

        if filename:
            wanted = normalize_release_name(filename)
            movie: Mapping[str, Any] | None = None
            for item in items:
                movie_file = cast(Mapping[str, Any], item.get("movieFile") or {})
                paths = (movie_file.get("originalFilePath"), movie_file.get("relativePath"))
                if any(isinstance(path, str) and normalize_release_name(path) == wanted for path in paths):
                    movie = item
                    break
            else:
                return None
        else:
            movie = items[0]

        release_group = None
        movie_file = cast(Mapping[str, Any], movie.get("movieFile") or {})
        if movie_file.get("releaseGroup"):
            release_group = movie_file["releaseGroup"]

        return self._movie_info(movie, release_group)
