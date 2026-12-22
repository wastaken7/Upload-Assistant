# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import re
import sys
from collections.abc import Callable, Mapping
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, TypeIs, cast

import anitopy
import cli_ui
import guessit
import httpx

from src import webui_events
from src.console import console, logger, prompt_in_thread
from src.exceptions import *  # noqa: F403
from src.meta import Meta
from src.tags import get_tag
from src.tmdb import TmdbManager
from src.tvdb import TvdbData

guessit_module: Any = cast(Any, guessit)
GuessitFn = Callable[[str, dict[str, Any] | None], dict[str, Any]]


def _is_obj_list(value: object) -> TypeIs[list[Any]]:
    return isinstance(value, list)


def guessit_fn(value: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    return cast(dict[str, Any], guessit_module.guessit(value, options))


def _guessit_data(value: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    return guessit_fn(value, options)


def _anitopy_parse(value: str) -> dict[str, Any]:
    anitopy_any = cast(Any, anitopy)
    return cast(dict[str, Any], anitopy_any.parse(value) or {})


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except TypeError, ValueError:
        return default


class SeasonEpisodeManager:
    def __init__(self, config: dict[str, Any]) -> None:
        self.tmdb_manager = TmdbManager(config)
        self.tvdb_handler = TvdbData(config)

    async def _parse_standard_season_episode(self, video: str, meta: Meta, filelist: list[str]) -> tuple[int, int, str, str]:
        is_daily = False
        season_int = 1
        episode_int = 0
        season = "S01"
        episode = ""

        try:
            daily_match = re.search(r"\d{4}[-\.]\d{2}[-\.]\d{2}", video)
            if (meta.manual_date or daily_match) and not meta.manual_season:
                if meta.manual_date is None and daily_match is not None:
                    meta.manual_date = daily_match.group().replace(".", "-")
                is_daily = True
                guess_data = _guessit_data(video)
                guess_date_raw = meta.manual_date or guess_data.get("date")
                guess_date = str(guess_date_raw) if guess_date_raw else ""
                tmdb_id_value = _safe_int(meta.tmdb_id, 0)
                season_int, episode_int = await self.tmdb_manager.daily_to_tmdb_season_episode(tmdb_id_value, guess_date)

                season = f"S{str(season_int).zfill(2)}"
                episode = f"E{str(episode_int).zfill(2)}"
                meta.daily_episode_title = meta.manual_date or ""
            else:
                try:
                    guess_year = str(_guessit_data(video).get("year") or "")
                except Exception:
                    guess_year = ""
                try:
                    guess_data = _guessit_data(video)
                    season_value = guess_data.get("season")
                    season_guess = str(season_value) if season_value is not None else ""
                    if season_guess == guess_year:
                        if f"s{season_guess}" in video.lower():
                            season_int = int(season_guess)
                            season = "S" + str(season_int).zfill(2)
                        else:
                            season_int = 1
                            season = "S01"
                    else:
                        season_int = int(season_guess or 1)
                        season = "S" + str(season_int).zfill(2)
                except Exception:
                    logger.info("[bold yellow]There was an error guessing the season number. Guessing S01. Use [bold green]--season #[/bold green] to correct if needed")
                    season_int = 1
                    season = "S01"
        except Exception:
            console.print_exception()
            season_int = 1
            season = "S01"

        try:
            if not is_daily:
                if len(filelist) == 1:
                    guess_data = _guessit_data(video)
                    episodes = guess_data.get("episode")
                    if _is_obj_list(episodes):
                        episode = "".join(f"E{str(item).zfill(2)}" for item in episodes)
                        episode_int = _safe_int(episodes[0], 0) if episodes else 0
                    else:
                        episode_int = _safe_int(episodes, 0)
                        episode = "E" + str(episode_int).zfill(2) if episodes is not None else ""
                else:
                    episode = ""
                    episode_int = 0
                    meta.tv_pack = True
        except Exception:
            episode = ""
            episode_int = 0
            meta.tv_pack = True

        return season_int, episode_int, season, episode

    async def get_season_episode(self, video: str, meta: Meta) -> Meta:
        if meta.category == "TV":
            filelist = cast(list[str], meta.filelist)
            meta.tv_pack = False
            season_int = 1
            episode_int = 0
            season = "S01"
            episode = ""
            romaji = ""
            eng_title = ""
            anilist_episodes = 0
            if not meta.anime:
                season_int, episode_int, season, episode = await self._parse_standard_season_episode(video, meta, filelist)

            else:
                # If Anime
                # if the mal id is set, then we've already run get_romaji in tmdb.py
                if meta.mal_id == 0 and meta.category == "TV":
                    parsed = _anitopy_parse(Path(video).name)
                    romaji, mal_id, eng_title, season_year, anilist_episodes, meta.demographic = await self.tmdb_manager.get_romaji(
                        str(parsed.get("anime_title", "")),
                        _safe_int(meta.mal_id, 0),
                        meta,
                    )
                    mal_id_value = _safe_int(mal_id, 0)
                    if mal_id_value:
                        meta.mal_id = mal_id_value
                    anilist_episodes = _safe_int(anilist_episodes, 0)
                    if meta.tmdb_id == 0:
                        year = str(parsed.get("anime_year") or season_year)
                        guess_title = _guessit_data(str(parsed.get("anime_title", "")), {"excludes": ["country", "language"]}).get("title", "")
                        tmdb_id_value, category_value = await self.tmdb_manager.get_tmdb_id(str(guess_title), year, meta.category, meta.filename)
                        meta.tmdb_id = tmdb_id_value
                        meta.category = category_value
                    # meta = await tmdb_other_meta(meta)
                if meta.mal_id != 0 and meta.category == "TV":
                    parsed = _anitopy_parse(Path(video).name)
                    tag = str(parsed.get("release_group", ""))
                    if tag != "" and meta.tag is None:
                        meta.tag = f"-{tag}"
                    if len(filelist) == 1:
                        try:
                            guess_data = _guessit_data(video)
                            episodes = parsed.get("episode_number", guess_data.get("episode", "1"))
                            if not _is_obj_list(episodes) and not str(episodes).isnumeric():
                                episodes = guess_data.get("episode")
                            if _is_obj_list(episodes):
                                episodes_list = episodes
                                episode_int = _safe_int(episodes_list[0], 1) if episodes_list else 1
                                episode = "".join([f"E{str(_safe_int(item, 0)).zfill(2)}" for item in episodes_list])
                            else:
                                episode_int = _safe_int(episodes, 1)
                                episode = f"E{str(episode_int).zfill(2)}"
                        except Exception:
                            episode_int = 1
                            episode = "E01"

                            if meta.uuid:
                                # Look for episode patterns in uuid
                                episode_patterns = [
                                    r"[Ee](\d+)[Ee](\d+)",
                                    r"[Ee](\d+)",
                                    r"[Ee]pisode[\s_]*(\d+)",
                                    r"[\s_\-](\d+)[\s_\-]",
                                    r"[\s_\-](\d+)$",
                                    r"^(\d+)[\s_\-]",
                                ]

                                for pattern in episode_patterns:
                                    match = re.search(pattern, meta.uuid, re.IGNORECASE)
                                    if match:
                                        try:
                                            episode_int = int(match.group(1))
                                            episode = f"E{str(episode_int).zfill(2)}"
                                            break
                                        except ValueError, IndexError:
                                            continue

                            if episode_int == 1:  # Still using fallback
                                logger.info(
                                    "[bold yellow]There was an error guessing the episode number. Guessing E01. Use [bold green]--episode #[/bold green] to correct if needed"
                                )

                            if not meta.unattended:
                                await asyncio.sleep(1.5)
                    else:
                        episode = ""
                        episode_int = 0  # Ensure it's an integer
                        meta.tv_pack = True

                    try:
                        if meta.season_int:
                            season_int = _safe_int(meta.season_int, 1)
                        else:
                            guess_data = _guessit_data(video)
                            season_value = parsed.get("anime_season", guess_data.get("season", "1"))
                            season_int = _safe_int(season_value, 1)
                        season = f"S{season_int:02d}"
                    except Exception:
                        try:
                            if episode_int >= anilist_episodes:
                                params = {
                                    "id": str(meta.tvdb_id),
                                    "origin": "tvdb",
                                    "absolute": str(episode_int),
                                }
                                url = "https://thexem.info/map/single"
                                async with httpx.AsyncClient(timeout=30.0) as client:
                                    response = (await client.post(url, params=params)).json()
                                if response["result"] == "failure":
                                    raise XEMNotFoundError  # noqa: F405
                                logger.debug(f"[cyan]TheXEM Absolute -> Standard[/cyan]\n{response}")
                                season_int = int(response["data"]["scene"]["season"])  # Convert to integer
                                season = f"S{str(season_int).zfill(2)}"
                                if len(filelist) == 1:
                                    episode_int = int(response["data"]["scene"]["episode"])  # Convert to integer
                                    episode = f"E{str(episode_int).zfill(2)}"
                            else:
                                season_int = 1  # Default to 1 if error occurs
                                season = "S01"
                                names_url = f"https://thexem.info/map/names?origin=tvdb&id={meta.tvdb_id!s}"
                                async with httpx.AsyncClient(timeout=30.0) as client:
                                    names_response = (await client.get(names_url)).json()
                                logger.debug(f"[cyan]Matching Season Number from TheXEM\n{names_response}")
                                difference: float = 0.0
                                if names_response["result"] == "success":
                                    for season_num, values in names_response["data"].items():
                                        for lang, names in values.items():
                                            if lang == "jp":
                                                for name in names:
                                                    romaji_check = re.sub(r"[^0-9a-zA-Z\[\\]]+", "", romaji.lower().replace(" ", ""))
                                                    name_check = re.sub(r"[^0-9a-zA-Z\[\\]]+", "", name.lower().replace(" ", ""))
                                                    diff = SequenceMatcher(None, romaji_check, name_check).ratio()
                                                    if romaji_check in name_check and diff >= difference:
                                                        season_int = int(season_num) if season_num != "all" else 1  # Convert to integer
                                                        season = f"S{str(season_int).zfill(2)}"
                                                        difference = diff
                                            if lang == "us":
                                                for name in names:
                                                    eng_check = re.sub(r"[^0-9a-zA-Z\[\\]]+", "", eng_title.lower().replace(" ", ""))
                                                    name_check = re.sub(r"[^0-9a-zA-Z\[\\]]+", "", name.lower().replace(" ", ""))
                                                    diff = SequenceMatcher(None, eng_check, name_check).ratio()
                                                    if eng_check in name_check and diff >= difference:
                                                        season_int = int(season_num) if season_num != "all" else 1  # Convert to integer
                                                        season = f"S{str(season_int).zfill(2)}"
                                                        difference = diff
                                else:
                                    raise XEMNotFoundError  # noqa: F405
                        except Exception:
                            if meta.debug:
                                console.print_exception()
                            try:
                                season = _guessit_data(video).get("season", "1")
                                season_int = int(season)  # Convert to integer
                            except Exception:
                                season_int = 1  # Default to 1 if error occurs
                                season = "S01"
                            logger.info(f"[bold yellow]{meta.title} does not exist on thexem, guessing {season}")
                            logger.info(f"[bold yellow]If [green]{season}[/green] is incorrect, use --season to correct")
                            if not meta.unattended:
                                await asyncio.sleep(3)
                else:
                    logger.info("[yellow]No matching AniList entry found; using standard season and episode parsing[/yellow]")
                    if not romaji and not eng_title:
                        meta.demographic = ""
                    season_int, episode_int, season, episode = await self._parse_standard_season_episode(video, meta, filelist)

            if meta.manual_season is None:
                meta.season = season
            else:
                manual_season_str = str(meta.manual_season).lower().replace("s", "")
                meta.daily_episode_title = ""  # Clear daily episode title if manual season is set
                season_int = _safe_int(manual_season_str, 1)
                meta.season = f"S{manual_season_str.zfill(2)}"
            if meta.manual_episode is None:
                meta.episode = episode
            else:
                manual_episode_str = str(meta.manual_episode).lower().replace("e", "")
                episode_int = _safe_int(manual_episode_str, 0)
                meta.episode = f"E{manual_episode_str.zfill(2)}"
                meta.tv_pack = False

            # if " COMPLETE " in Path(video).name.replace('.', ' '):
            #     meta.season = "COMPLETE"
            meta.season_int = season_int
            meta.episode_int = episode_int

            # Manual episode title
            if "manual_episode_title" in meta and meta.manual_episode_title:
                meta.episode_title = meta.manual_episode_title

            # Guess the part of the episode (if available)
            meta.part = ""
            if meta.tv_pack == 1:
                part = _guessit_data(str(Path(video).parent)).get("part")
                meta.part = f"Part {part}" if part else ""  # pyrefly: ignore [bad-assignment]

        return meta

    async def check_season_pack_completeness(self, meta: Meta) -> None:
        meta.season_pack_incomplete = False
        meta.season_pack_missing_episodes = []
        completeness = cast(Mapping[str, Any], await self.check_season_pack_detail(meta))
        for season in completeness.get("tvdb_unverified_seasons", []):
            logger.warning(
                f"[yellow]Could not verify S{season:02d} against TVDB (missing ID, unavailable service, or no usable episode list). Only local numbering was checked."
            )
        for season, counts in completeness.get("tvdb_episode_counts", {}).items():
            found_count, expected_count = counts
            logger.info(f"[cyan]S{season:02d}: pack contains {found_count} unique episodes; TVDB lists {expected_count} (default order).")

        if not completeness["complete"]:
            unattended = meta.unattended and not meta.unattended_confirm
            missing_list = [f"S{s:02d}E{e:02d}" for s, e in completeness["missing_episodes"]]
            if missing_list:
                logger.warning("[red]Warning: Season pack may be incomplete or use different episode numbering!")
                logger.info(f"[yellow]Missing episodes: {', '.join(missing_list)}")
            else:
                logger.warning("[yellow]Warning: Season pack contains extra episodes not listed by TVDB. It may contain special episodes or use different numbering.")
            unexpected_list = [f"S{s:02d}E{e:02d}" for s, e in completeness.get("unexpected_episodes", [])]
            if unexpected_list:
                logger.info(f"[yellow]Episodes not listed by TVDB: {', '.join(unexpected_list)}")

            filelist = meta.filelist
            batch_size = 15
            logger.info(f"[cyan]Filelist ({len(filelist)} files):")
            for i, file in enumerate(filelist[:batch_size]):
                logger.info(f"[cyan]  {i + 1:2d}. {Path(file).name}")
            files_shown = min(batch_size, len(filelist))
            page_start = 0
            if unattended:
                if missing_list:
                    meta.season_pack_missing_episodes = missing_list
                    logger.info("[yellow]Unattended mode: continuing without confirmation; no INCOMPLETE marker was added.")
                else:
                    logger.info("[yellow]Unattended mode: continuing despite unexpected episode numbers (no confirmation).")
            else:
                pack_summary: dict[str, Any] = {
                    "Release": meta.name or meta.title,
                    "Missing episodes": ", ".join(missing_list) if missing_list else None,
                    "Extra episodes": ", ".join(unexpected_list) if unexpected_list else None,
                }
                while files_shown < len(filelist):
                    remaining_files = len(filelist) - files_shown
                    with webui_events.field_prompt(
                        "Season pack check",
                        {
                            **pack_summary,
                            "Files shown": f"{files_shown} of {len(filelist)}",
                            "File list": "\n".join(f"{i}. {Path(f).name}" for i, f in enumerate(filelist[page_start:files_shown], start=page_start + 1)),
                        },
                        actions=[("n", f"Show next {batch_size}"), ("a", "Show all"), ("c", "Continue"), ("q", "Quit")],
                    ):
                        response = await prompt_in_thread(
                            cli_ui.ask_string,
                            f"{remaining_files} more files: show (n)ext {batch_size}, (a)ll, (c)ontinue to confirmation, or (q)uit? (n/a/c/Q): ",
                        )
                    response = (response or "").strip().lower()
                    if response in ("n", "a"):
                        end = min(files_shown + batch_size, len(filelist)) if response == "n" else len(filelist)
                        for i, file in enumerate(filelist[files_shown:end], start=files_shown + 1):
                            logger.info(f"[cyan]  {i:2d}. {Path(file).name}")
                        page_start, files_shown = files_shown, end
                    elif response == "c":
                        break
                    else:
                        logger.info("[red]Aborting torrent creation")
                        sys.exit(1)

                question = (
                    "Is this pack really incomplete? (y = mark INCOMPLETE on supported trackers and continue, n = complete and continue, q = quit) (y/n/Q): "
                    if missing_list
                    else "Continue with these extra episodes (possible specials or different numbering)? (y/N): "
                )
                buttons = [("y", "Incomplete: mark it"), ("n", "Complete: continue"), ("q", "Quit")] if missing_list else [("y", "Continue"), ("n", "Stop")]
                with webui_events.field_prompt(
                    "Season pack check",
                    {
                        **pack_summary,
                        "Files shown": f"{files_shown} of {len(filelist)}",
                        "File list": "\n".join(f"{i}. {Path(f).name}" for i, f in enumerate(filelist[page_start:files_shown], start=page_start + 1)),
                    },
                    hint="Season pack may be incomplete or use different episode numbering." if missing_list else "Season pack contains extra episodes not listed by TVDB.",
                    actions=buttons,
                ):
                    response = await prompt_in_thread(cli_ui.ask_string, question)
                response = (response or "").strip().lower()
                if response in ("y", "yes"):
                    meta.season_pack_incomplete = bool(missing_list)
                    meta.season_pack_missing_episodes = missing_list
                elif not missing_list or response not in ("n", "no"):
                    logger.info("[red]Aborting torrent creation")
                    sys.exit(1)
        else:
            logger.debug("[green]No season pack episode mismatches detected in the available data")

        if not completeness["consistent_tags"]:
            logger.warning("[yellow]Warning: Multiple group tags detected in season pack!")
            for tag, files in completeness["tags_found"].items():
                logger.info(f"[cyan]Tag: {tag} found in files:")
                for file in files:
                    logger.info(f"[cyan]  - {file}")

    async def check_season_pack_detail(self, meta: Meta) -> dict[str, Any]:
        if not meta.tv_pack:
            return {"complete": True, "missing_episodes": [], "found_episodes": [], "consistent_tags": True, "tags_found": {}}

        files = cast(list[str], meta.filelist)
        if not files:
            return {"complete": True, "missing_episodes": [], "found_episodes": [], "consistent_tags": True, "tags_found": {}}

        found_episodes: list[tuple[int, int]] = []
        season_numbers: set[int] = set()
        tags_found: dict[str, list[str]] = {}  # tag -> list of files with that tag

        # Pattern for standard TV shows: S01E01, S01E01E02
        episode_pattern = r"[Ss](\d{1,2})[Ee](\d{1,3})(?:[Ee](\d{1,3}))?"

        # Pattern for episode-only: E01, E01E02 (without season)
        episode_only_pattern = r"\b[Ee](\d{1,3})(?:[Ee](\d{1,3}))?\b"

        # Pattern for anime: " - 43 (1080p)" or "43 (1080p)" or similar
        anime_pattern = r"(?:\s-\s)?(\d{1,4})(?:v\d+)?\s*\((?:\d+[pi])\)"

        # Normalize season_int once so all (season, episode) tuples are (int, int)
        raw_season_int = meta.season_int
        try:
            default_season_num = int(raw_season_int)
        except TypeError, ValueError:
            default_season_num = 1

        for file_path in files:
            filename = Path(file_path).name

            # Extract group tag from each file
            file_tag = await get_tag(file_path, meta, season_pack_check=True)
            if file_tag:
                tag_clean = file_tag.lstrip("-")
                if tag_clean not in tags_found:
                    tags_found[tag_clean] = []
                tags_found[tag_clean].append(filename)

            matches = re.findall(episode_pattern, filename)
            episode_only_matches: list[tuple[str, str]] = []

            for match in matches:
                season_str = match[0]
                episode1_str = match[1]
                episode2_str = match[2] if match[2] else None

                season_num = int(season_str)
                episode1_num = int(episode1_str)
                found_episodes.append((season_num, episode1_num))
                season_numbers.add(season_num)

                if episode2_str:
                    episode2_num = int(episode2_str)
                    found_episodes.append((season_num, episode2_num))

            if not matches:
                episode_only_matches = re.findall(episode_only_pattern, filename)
                for match in episode_only_matches:
                    episode1_num = int(match[0])
                    episode2_optional = int(match[1]) if match[1] else None

                    season_num = default_season_num
                    found_episodes.append((season_num, episode1_num))
                    season_numbers.add(season_num)

                    if episode2_optional is not None:
                        found_episodes.append((season_num, episode2_optional))

            if not matches and not episode_only_matches:
                anime_matches = re.findall(anime_pattern, filename)
                for match in anime_matches:
                    episode_num = int(match)
                    season_num = default_season_num
                    found_episodes.append((season_num, episode_num))
                    season_numbers.add(season_num)

        if not found_episodes:
            logger.info("[red]No episodes found in the season pack files.")
            # return true to not annoy the user with bad regex
            return {"complete": True, "missing_episodes": [], "found_episodes": [], "consistent_tags": True, "tags_found": tags_found}

        # Remove duplicates and sort
        found_episodes = sorted(set(found_episodes))

        missing_episodes: set[tuple[int, int]] = set()
        unexpected_episodes: set[tuple[int, int]] = set()
        tvdb_episode_counts: dict[int, tuple[int, int]] = {}
        tvdb_unverified_seasons: list[int] = []
        tvdb_id = _safe_int(meta.tvdb_id)

        # Check each season for completeness
        for season in sorted(season_numbers):
            season_episodes = {ep for s, ep in found_episodes if s == season}
            if not season_episodes:
                continue

            max_ep = max(1, max(season_episodes))

            # A season must include E01 as well as every number up to its last file.
            missing_episodes.update((season, ep_num) for ep_num in range(1, max_ep + 1) if ep_num not in season_episodes)
            expected = await self.tvdb_handler.get_season_episode_numbers(tvdb_id, season) if tvdb_id > 0 else None
            if expected:
                expected_numbers = set(expected)
                tvdb_episode_counts[season] = (len(season_episodes), len(expected_numbers))
                missing_episodes.update((season, ep_num) for ep_num in expected_numbers - season_episodes)
                unexpected_episodes.update((season, ep_num) for ep_num in season_episodes - expected_numbers)
            else:
                tvdb_unverified_seasons.append(season)

        is_complete = not missing_episodes and not unexpected_episodes

        # Check if all files have the same group tag
        consistent_tags = len(tags_found) <= 1

        result: dict[str, Any] = {
            "complete": is_complete,
            "missing_episodes": sorted(missing_episodes),
            "unexpected_episodes": sorted(unexpected_episodes),
            "tvdb_episode_counts": tvdb_episode_counts,
            "tvdb_unverified_seasons": tvdb_unverified_seasons,
            "found_episodes": found_episodes,
            "seasons": list(season_numbers),
            "consistent_tags": consistent_tags,
            "tags_found": tags_found,
        }

        logger.debug("[cyan]Season pack completeness check:")
        logger.debug(f"[cyan]Found episodes: {found_episodes}")
        if missing_episodes:
            logger.debug(f"[red]Missing episodes: {missing_episodes}")
        else:
            logger.debug("[green]No missing episodes detected in the available data")
        if tags_found:
            logger.debug(f"[cyan]Group tags found: {list(tags_found.keys())}")
            if not consistent_tags:
                logger.debug("[yellow]Warning: Multiple group tags detected in season pack")

        return result
