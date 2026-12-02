# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import json
import traceback
from pathlib import Path
from typing import Any, cast

from src.args import Args
from src.console import logger
from src.meta import Meta

UserArgsEntry = dict[str, Any]


class ApplyOverrides:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    async def get_source_override(self, meta: Meta, other_id: bool = False) -> Meta:
        try:
            user_args_path = Path(meta.base_dir) / "data" / "templates" / "user-args.json"
            user_args_text = await asyncio.to_thread(user_args_path.read_text, encoding="utf-8")
            logger.info("[green]Found user-args.json")
            user_args = cast(dict[str, Any], json.loads(user_args_text))

            current_tmdb_id = meta.tmdb_id
            current_imdb_id = meta.imdb_id
            current_tvdb_id = meta.tvdb_id

            # Convert to int for comparison if it's a string
            if isinstance(current_tmdb_id, str) and current_tmdb_id.isdigit():
                current_tmdb_id = int(current_tmdb_id)

            if isinstance(current_imdb_id, str) and current_imdb_id.isdigit():
                current_imdb_id = int(current_imdb_id)

            if isinstance(current_tvdb_id, str) and current_tvdb_id.isdigit():
                current_tvdb_id = int(current_tvdb_id)

            if not other_id:
                for entry in cast(list[UserArgsEntry], user_args.get("entries", [])):
                    entry_tmdb_id = entry.get("tmdb_id")
                    args = cast(list[str], entry.get("args", []))

                    if not entry_tmdb_id:
                        continue

                    # Parse the entry's TMDB ID from the user-args.json file
                    entry_category, entry_normalized_id = await self.parse_tmdb_id(entry_tmdb_id)
                    if entry_category and entry_category != meta.category:
                        logger.debug(f"Skipping user entry because override category {entry_category} does not match UA category {meta.category}:")
                        continue

                    # Check if IDs match
                    if entry_normalized_id == current_tmdb_id:
                        logger.info(f"[green]Found matching override for TMDb ID: {entry_normalized_id}")
                        logger.info(f"[yellow]Applying arguments: {' '.join(args)}")

                        meta = await self.apply_args_to_meta(meta, args)
                        break

            else:
                for entry in cast(list[UserArgsEntry], user_args.get("other_ids", [])):
                    # Check for TVDB ID match
                    if "tvdb_id" in entry and str(entry["tvdb_id"]) == str(current_tvdb_id) and current_tvdb_id != 0:
                        args = cast(list[str], entry.get("args", []))
                        logger.info(f"[green]Found matching override for TVDb ID: {current_tvdb_id}")
                        logger.info(f"[yellow]Applying arguments: {' '.join(args)}")
                        meta = await self.apply_args_to_meta(meta, args)
                        break

                    # Check for IMDB ID match (without tt prefix)
                    if "imdb_id" in entry:
                        entry_imdb = entry["imdb_id"]
                        if str(entry_imdb).startswith("tt"):
                            entry_imdb = entry_imdb[2:]

                        if str(entry_imdb) == str(current_imdb_id) and current_imdb_id != 0:
                            args = cast(list[str], entry.get("args", []))
                            logger.info(f"[green]Found matching override for IMDb ID: {current_imdb_id}")
                            logger.info(f"[yellow]Applying arguments: {' '.join(args)}")
                            meta = await self.apply_args_to_meta(meta, args)
                            break

        except (FileNotFoundError, json.JSONDecodeError) as e:
            logger.error(f"[red]Error loading user-args.json: {e}")

        return meta

    async def parse_tmdb_id(self, tmdb_id: Any | None, category: str | None = None) -> tuple[str | None, int]:
        if tmdb_id is None:
            return category, 0

        tmdb_id = str(tmdb_id).strip().lower()
        if not tmdb_id:
            return category, 0

        if "/" in tmdb_id:
            parts = tmdb_id.split("/")
            if len(parts) >= 2:
                prefix = parts[0]
                id_part = parts[1]

                if prefix == "tv":
                    category = "TV"
                elif prefix == "movie":
                    category = "MOVIE"

                try:
                    normalized_id = int(id_part)
                    return category, normalized_id
                except ValueError:
                    return category, 0

        try:
            normalized_id = int(tmdb_id)
            return category, normalized_id
        except ValueError:
            return category, 0

    @staticmethod
    def _parse_input(meta: Meta) -> Meta:
        """Copy *meta* for a synthetic parse, restoring values the parser re-parses to their CLI form."""
        parse_meta = meta.copy()
        # Args.parse re-parses meta.manual_frames from a comma-separated string
        if isinstance(parse_meta.manual_frames, list):
            parse_meta.manual_frames = ",".join(str(frame) for frame in parse_meta.manual_frames)
        return parse_meta

    async def apply_args_to_meta(self, meta: Meta, args: list[str]) -> Meta:
        try:
            # Parse once without the overrides and once with them. A flag's meta key often
            # differs from its name (--category -> manual_category, --season -> manual_season),
            # so the keys to apply are the ones whose parsed value the overrides changed.
            arg_processor = Args(self.config)
            baseline_meta, parser, _ = arg_processor.parse(["upload.py"], self._parse_input(meta))
            updated_meta, _, _ = arg_processor.parse(["upload.py", *args], self._parse_input(meta))
            modified_keys: list[str] = []

            # Find the rule's flags by the option strings the parser knows, so a single-dash
            # alias (-tmdb) counts the same as its double-dash form (--tmdb), "-flag=value" and
            # "--flag=value" work too, and values such as negative numbers are never flags.
            option_actions = parser._option_string_actions  # argparse has no public flag lookup
            given_dests: list[str] = []
            arg_values: dict[str, str] = {}

            i = 0
            while i < len(args):
                arg = args[i]
                option, has_inline_value, inline_value = arg.partition("=")
                if arg in option_actions:
                    action = option_actions[arg]
                    has_inline_value = False
                elif has_inline_value and option in option_actions:
                    action = option_actions[option]
                else:
                    i += 1
                    continue

                given_dests.append(action.dest)
                if has_inline_value:
                    arg_values[action.dest] = inline_value
                # Store the value if the option takes one
                elif action.nargs != 0 and i + 1 < len(args) and args[i + 1].partition("=")[0] not in option_actions:
                    arg_values[action.dest] = args[i + 1]
                    i += 1
                i += 1

            logger.debug(f"[Debug] Tracking changes for options: {', '.join(given_dests)}")

            # Flags the rule gives explicitly win even when their value matches the default
            # (e.g. --screens 6 with six configured screens after launching with --screens 2).
            dest_to_meta_key = {"season": "manual_season", "episode": "manual_episode"}
            explicit_keys = {dest_to_meta_key.get(dest, dest) for dest in given_dests}

            # Handle ID arguments specifically, keyed by the option's dest
            id_mappings = {
                "tmdb_manual": ["tmdb_id", "tmdb", "tmdb_manual"],
                "tvmaze_manual": ["tvmaze_id", "tvmaze", "tvmaze_manual"],
                "imdb_manual": ["imdb_id", "imdb", "imdb_manual"],
                "tvdb_manual": ["tvdb_id", "tvdb", "tvdb_manual"],
            }
            id_keys = {related_key for dest in given_dests if dest in id_mappings for related_key in id_mappings[dest]}

            for key in updated_meta.keys():  # noqa: SIM118 - Meta does not iterate over its keys
                # Skip path to preserve original; ID fields are handled below
                if key == "path" or key in id_keys:
                    continue
                new_value = updated_meta.get(key)
                if (key in explicit_keys or new_value != baseline_meta.get(key)) and new_value != meta.get(key):
                    old_value = meta.get(key)
                    meta[key] = new_value
                    modified_keys.append(key)
                    logger.debug(f"[Debug] Override: {key} changed from {old_value} to {new_value}")

            # --category is only read into meta.category early in prep, so apply it here
            # the same way (sports is a tracker classification; metadata keeps TV/MOVIE).
            # An explicit --category re-syncs even when manual_category already held its value.
            category_given = "manual_category" in modified_keys or "manual_category" in explicit_keys
            manual_category = str(meta.manual_category or "").strip().upper() if category_given else ""
            if manual_category and manual_category != "SPORTS" and meta.category != manual_category:
                old_value = meta.category
                meta.category = manual_category
                modified_keys.append("category")
                logger.debug(f"[Debug] Override: category changed from {old_value} to {manual_category}")

            for key in dict.fromkeys(given_dests):
                # Special handling for ID fields
                if key in id_mappings and key in arg_values:
                    value: Any = arg_values[key]
                    # Convert to int if possible
                    try:
                        if key == "tmdb_manual":
                            # Use the ID the args parser extracted (handles movie/ and tv/ prefixes)
                            value = updated_meta.tmdb_manual
                        elif isinstance(value, str) and value.isdigit():
                            value = int(value)
                        elif isinstance(value, str) and key == "imdb_manual" and value.startswith("tt"):
                            value = int(value[2:])  # Remove 'tt' prefix and convert to int
                    except ValueError:
                        pass

                    # Update all related keys
                    for related_key in id_mappings[key]:
                        old_value = meta.get(related_key)
                        meta[related_key] = value
                        modified_keys.append(related_key)
                        logger.debug(f"[Debug] Override: {related_key} changed from {old_value} to {value}")
            if meta.debug and modified_keys:
                logger.info(f"[Debug] Applied overrides for: {', '.join(modified_keys)}")

        except Exception as e:
            logger.error(f"[red]Error processing arguments: {e}")
            logger.debug(traceback.format_exc())

        return meta
