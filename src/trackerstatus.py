# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
import asyncio
import copy
import inspect
import sys
import time
from collections.abc import Mapping
from typing import Any, cast

import cli_ui

from src import webui_events
from src.cleanup import cleanup_manager
from src.console import logger, prompt_in_thread
from src.dupe_checking import DupeChecker
from src.exceptions import TrackerRuleError
from src.imdb import imdb_manager
from src.manual_input import is_interactive
from src.meta import Meta
from src.metadata_searching import get_douban_id
from src.slot_rules.registry import evaluate_slots
from src.stats import record_event_async
from src.trackers.AVISTAZ.routing import AvistaZNetworkRouter
from src.trackers.GAZELLE.passthepopcorn import PassThePopcorn
from src.trackersetup import TrackerSetup, tracker_class_map
from src.uphelper import UploadHelper


def merge_tracker_status(processed: dict[str, dict[str, Any]], existing: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Preserve routing metadata while keeping fresh processing results authoritative."""
    merged = {tracker: dict(status) for tracker, status in existing.items()}
    for tracker, status in processed.items():
        merged.setdefault(tracker, {}).update(status)
    return merged


async def _call_tracker_checks(tracker: Any, meta: Meta) -> bool:
    """Call ``get_additional_checks`` (sync or async); trackers without it pass. May raise TrackerRuleError."""
    check = getattr(tracker, "get_additional_checks", None)
    if check is None:
        return True
    return bool(await check(meta) if inspect.iscoroutinefunction(check) else check(meta))


def _log_rule_skip(tracker_name: str, failure: TrackerRuleError) -> None:
    logger.info(f"{tracker_name}: [yellow]skipped — {failure.reason}[/yellow]")


async def run_tracker_checks(tracker: Any, meta: Meta) -> bool:
    """Run a tracker's own upload rules (``get_additional_checks``); trackers without them pass.

    The checks only report: they log why a release breaks a rule and return False,
    or raise TrackerRuleError when the rule is certainly broken.
    Whether to upload anyway is decided by the caller.
    """
    try:
        return await _call_tracker_checks(tracker, meta)
    except TrackerRuleError as failure:
        _log_rule_skip(str(getattr(tracker, "tracker", type(tracker).__name__)), failure)
        return False


class TrackerStatusManager:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.trackers_config = cast(Mapping[str, Mapping[str, Any]], config.get("TRACKERS", {}))

    async def _run_additional_checks(self, tracker_name: str, tracker: Any, meta: Meta, helper: Any) -> bool:
        """Run tracker checks and let an attended user override a failed check.

        Tracker checks deliberately remain responsible for validating tracker rules
        and explaining failures.  The upload decision belongs here so every
        tracker gets the same attended/unattended behaviour.
        """
        try:
            with webui_events.capture_tracker_checks(tracker_name, logger) as messages:
                result = await _call_tracker_checks(tracker, meta)
        except TrackerRuleError as failure:
            # Certain failures are not worth a question: skip like an unattended run would.
            _log_rule_skip(tracker_name, failure)
            meta.tracker_status.setdefault(tracker_name, {})["status_message"] = failure.reason
            return False
        if result:
            return True

        if is_interactive(meta) and not sys.stdin.closed:
            try:
                with webui_events.prompt_context(
                    tracker=tracker_name,
                    check_messages=messages or ["The tracker did not report a specific reason for this failed check."],
                ):
                    if await helper.prompt_yes_no(
                        f"{tracker_name}: one or more upload checks failed. Do you want to proceed with the upload anyway?",
                        default=False,
                    ):
                        return True
            except EOFError:
                pass

        status = meta.tracker_status.setdefault(tracker_name, {})
        status["status_message"] = "\n".join(messages) or status.get("status_message") or "Upload checks failed"
        return False

    async def _proceed_after_search_error(self, tracker_name: str, error: Exception, meta: Meta, helper: Any) -> bool:
        """Let an attended user continue when a tracker's duplicate search fails."""
        message = f"Error searching for duplicates on {tracker_name}: {error}"
        logger.info(f"[bold red]{message}[/bold red]")
        # AnimeZ needs a successful catalog search to check episode coverage and release ownership.
        if tracker_name == "ANIMEZ" or meta.get("unattended", False):
            return False
        try:
            with webui_events.prompt_context(kind="tracker_checks", tracker=tracker_name, check_messages=[message]):
                return await helper.prompt_yes_no(f"Duplicate check failed on {tracker_name}. Do you want to proceed with the upload anyway?", default=False)
        except EOFError:
            logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
            await cleanup_manager.cleanup()
            cleanup_manager.reset_terminal()
            sys.exit(1)

    async def process_all_trackers(self, meta: Meta) -> int:
        """Check selected trackers and retain their decisions and explanations in shared metadata."""
        tracker_status: dict[str, dict[str, Any]] = {}
        successful_trackers = 0
        tracker_setup: Any = TrackerSetup(config=self.config)
        tracker_setup.filter_unsupported_trackers(meta)
        await AvistaZNetworkRouter(self.config, tracker_class_map).apply(meta)
        helper: Any = UploadHelper(self.config)
        dupe_checker = DupeChecker(self.config)
        meta_lock = asyncio.Lock()
        status_map = meta.tracker_status
        for tracker in meta.trackers:
            if tracker not in status_map:
                status_map[tracker] = {}

        # Prompt for IMDB ID once if any tracker needs it and it's missing in attended mode
        if not meta.get("unattended", False) and not meta.get("no_imdb", False) and meta.get("imdb_id", 0) == 0:
            needs_imdb = "PASSTHEPOPCORN" in meta.trackers
            if needs_imdb:
                while True:
                    try:
                        with webui_events.field_prompt(
                            "IMDb ID",
                            {"Release": meta.get("name") or meta.get("title"), "Required by": "PASSTHEPOPCORN", "IMDb ID": ""},
                            focus="IMDb ID",
                            hint="Enter an IMDb ID as tt1234567. Leaving it blank skips trackers that require it.",
                            actions=[("", "Skip trackers that need it")],
                            placeholder="tt1234567",
                        ):
                            imdb_id = await prompt_in_thread(
                                cli_ui.ask_string, "Unable to find IMDB id, please enter e.g.(tt1234567) or press Enter to skip uploading to trackers requiring it:"
                            )
                    except EOFError:
                        logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
                        await cleanup_manager.cleanup()
                        cleanup_manager.reset_terminal()
                        sys.exit(1)

                    if imdb_id is None or imdb_id.strip() == "":
                        meta["imdb_id"] = 0
                        break

                    imdb_id = imdb_id.strip().lower()
                    if imdb_id.startswith("tt") and imdb_id[2:].isdigit():
                        meta["imdb_id"] = int(imdb_id[2:])
                        meta["imdb"] = imdb_id[2:].zfill(7)
                        meta["imdb_tt"] = imdb_id
                        meta["imdb_info"] = await imdb_manager.get_imdb_info_api(
                            meta["imdb_id"],
                            manual_language=meta.get("manual_language"),
                        )
                        break
                    cli_ui.error("Invalid IMDB ID format. Expected format: tt1234567")

        if any(
            tracker in meta.trackers
            for tracker in [
                "1PTBA",
                "LAJIDUI",
                "LEMONHD",
                "LONGPT",
                "MTEAM",
                "PTCAFE",
                "PTERCLUB",
                "PTFANS",
                "PTGTK",
                "PTZONE",
                "QINGWA",
                "RAILGUNPT",
                "XINGYUNGEPT",
                "ZMPT",
            ]
        ):
            meta.douban_id = await get_douban_id(meta)

        async def process_single_tracker(tracker_name: str, shared_meta: Meta) -> tuple[str, dict[str, Any], str | None, Any]:
            """Check one isolated metadata copy and return its authoritative tracker result."""
            local_meta = copy.deepcopy(shared_meta)  # Ensure each task gets its own copy of meta
            # A trump plan only survives the duplicate review that makes it.
            async with meta_lock:
                meta.trump_plans.pop(tracker_name, None)
            local_meta.trump_plans.pop(tracker_name, None)
            local_tracker_status: dict[str, Any] = {"banned": False, "skipped": False, "dupe": False, "upload": False, "other": False}
            if tracker_name == "ANIMEZ":
                local_tracker_status["dupe_override"] = False
            display_name = None
            tracker_class = None

            if status_map[tracker_name].get("credentials_failed"):
                local_tracker_status.update(skipped=True, skip_reason="credentials")
                return tracker_name, local_tracker_status, None, None

            if local_meta["name"].endswith("DUPE?"):
                local_meta["name"] = local_meta["name"].replace(" DUPE?", "")

            if tracker_name in ("MANUAL", "USENET"):
                local_tracker_status["upload"] = True
                return tracker_name, local_tracker_status, None, None

            if tracker_name in tracker_class_map:
                tracker_class = tracker_class_map[tracker_name](config=self.config)
                if tracker_name == "PASSTHEPOPCORN" and local_meta.get("imdb_id", 0) == 0:
                    local_tracker_status["skipped"] = True
                    local_tracker_status["skip_reason"] = "missing_fields"

                if not local_tracker_status["skipped"]:
                    result = await tracker_setup.check_banned_group(tracker_class.tracker, tracker_class.banned_groups, local_meta)
                    local_tracker_status["banned"] = bool(result)

                if local_meta["tracker_status"][tracker_name].get("skip_upload"):
                    local_tracker_status["skipped"] = True
                elif "skipped" not in local_meta and not local_tracker_status["skipped"]:
                    local_tracker_status["skipped"] = False

                # Check for missing required BOOK fields in unattended mode
                if local_meta.get("category") == "BOOK" and local_meta.get("unattended", False):
                    from src.book_prep import is_valid_book_language

                    book_required_fields = ["title", "author", "year", "book_language"]
                    book_missing: list[str] = []
                    for f in book_required_fields:
                        val = local_meta.get(f)
                        if not val or str(val).strip().lower() in ("", "none", "null"):
                            book_missing.append(f)
                        elif f == "book_language":
                            iso = local_meta.get("book_language_iso", "")
                            if not is_valid_book_language(str(val), str(iso)):
                                book_missing.append(f)
                    if book_missing:
                        logger.info(f"[yellow]{tracker_name}: Skipping upload because required BOOK fields are missing: {', '.join(book_missing)}[/yellow]")
                        local_tracker_status["skipped"] = True
                        local_tracker_status["skip_reason"] = "missing_fields"

                # Check for missing required GAME fields in unattended mode
                elif local_meta.get("category") == "GAME" and local_meta.get("unattended", False):
                    game_required_fields = ["title", "year", "platform"]
                    game_missing: list[str] = []
                    for f in game_required_fields:
                        val = local_meta.get(f)
                        if not val or str(val).strip().lower() in ("", "none", "null") or (f == "platform" and "," in str(val)):
                            game_missing.append(f)
                    if game_missing:
                        logger.info(f"[yellow]{tracker_name}: Skipping upload because required GAME fields are missing: {', '.join(game_missing)}[/yellow]")
                        local_tracker_status["skipped"] = True
                        local_tracker_status["skip_reason"] = "missing_fields"

                if not local_tracker_status["banned"] and not local_tracker_status["skipped"]:
                    claimed = await tracker_setup.get_torrent_claims(local_meta, tracker_name)
                    local_tracker_status["skipped"] = bool(claimed)
                    if claimed:
                        local_tracker_status["status_message"] = local_meta.tracker_status[tracker_name].get("status_message") or "Claimed release found on this tracker"

                    if tracker_name not in {"PASSTHEPOPCORN"} and not local_tracker_status["skipped"]:
                        should_continue = await self._run_additional_checks(tracker_name, tracker_class, local_meta, helper)
                        if not should_continue:
                            local_tracker_status["skipped"] = True
                            local_tracker_status["status_message"] = local_meta.tracker_status[tracker_name].get("status_message") or "Upload checks failed"
                            local_meta.skipping = tracker_name

                        if not local_tracker_status["skipped"]:
                            search_started = time.monotonic()
                            try:
                                dupes: list[Any] = cast(list[Any], await tracker_class.search_existing(local_meta))
                                if tracker_name == "ANIMEZ":
                                    local_tracker_status["checked_catalog"] = local_meta.tracker_status[tracker_name].get("checked_catalog")
                                    local_tracker_status["pack_coverage"] = local_meta.tracker_status[tracker_name].get("pack_coverage")
                                await record_event_async(
                                    "api", service=tracker_name, operation="search", outcome="success", duration_ms=(time.monotonic() - search_started) * 1000
                                )
                                # set trackers here so that they are not double checked later with cross seeding
                                async with meta_lock:
                                    meta.setdefault("dupe_checked_trackers", []).append(tracker_name)
                                if local_meta["tracker_status"][tracker_name].get("other", False):
                                    local_tracker_status["other"] = True
                            except Exception as e:
                                await record_event_async(
                                    "api", service=tracker_name, operation="search", outcome="error", duration_ms=(time.monotonic() - search_started) * 1000
                                )
                                dupes = []
                                if await self._proceed_after_search_error(tracker_name, e, local_meta, helper):
                                    # set trackers here so that they are not double checked later with cross seeding
                                    async with meta_lock:
                                        meta.setdefault("dupe_checked_trackers", []).append(tracker_name)
                                else:
                                    local_tracker_status["skipped"] = True
                                    local_tracker_status["skip_reason"] = "search_error"
                                    if tracker_name == "ANIMEZ":
                                        local_tracker_status["status_message"] = "Duplicate search failed. Retry after checking the AnimeZ catalog."
                                    local_meta.skipping = tracker_name
                        else:
                            dupes = []
                    elif tracker_name == "PASSTHEPOPCORN":
                        ptp: Any = PassThePopcorn(config=self.config)
                        should_continue = await self._run_additional_checks(tracker_name, ptp, local_meta, helper)
                        if not should_continue:
                            local_tracker_status["skipped"] = True
                            local_tracker_status["status_message"] = local_meta.tracker_status[tracker_name].get("status_message") or "Upload checks failed"
                            local_meta.skipping = tracker_name

                        if not local_tracker_status["skipped"]:
                            search_started = time.monotonic()
                            try:
                                group_id = await ptp.get_group_by_imdb(local_meta["imdb"])
                                async with meta_lock:
                                    meta.ptp_groupid = group_id
                                dupes = cast(list[Any], await ptp.search_existing(group_id or "", cast(dict[str, Any], local_meta)))
                                await record_event_async(
                                    "api", service=tracker_name, operation="search", outcome="success", duration_ms=(time.monotonic() - search_started) * 1000
                                )
                            except Exception as e:
                                await record_event_async(
                                    "api", service=tracker_name, operation="search", outcome="error", duration_ms=(time.monotonic() - search_started) * 1000
                                )
                                dupes = []
                                if not await self._proceed_after_search_error(tracker_name, e, local_meta, helper):
                                    local_tracker_status["skipped"] = True
                                    local_tracker_status["skip_reason"] = "search_error"
                                    local_meta.skipping = tracker_name
                        else:
                            dupes = []
                    else:
                        dupes = []

                    async with meta_lock:
                        if "initial_dupes" not in meta:
                            meta.initial_dupes = {}
                        meta.initial_dupes[tracker_name] = copy.deepcopy(dupes)
                        title_releases = local_meta.get(f"{tracker_name}_title_releases")
                        if isinstance(title_releases, list):
                            meta.initial_title_releases[tracker_name] = copy.deepcopy(title_releases)

                    if ("skipping" not in local_meta or local_meta["skipping"] is None) and not local_tracker_status["skipped"]:
                        # Slot rules need the unfiltered results; the basic filter drops releases they compare against.
                        slot_decision = await evaluate_slots(dupes, local_meta, tracker_name, self.config)
                        dupes = cast(list[Any], await dupe_checker.filter_dupes(dupes, local_meta, tracker_name))

                        # Run dupe check first so it can modify local_meta (e.g., set cross-seed values)
                        is_dupe, local_meta = await helper.dupe_check(dupes, local_meta, tracker_name, slot_decision)
                        if is_dupe:
                            local_tracker_status["dupe"] = True
                            local_tracker_status["dupe_count"] = len(dupes)
                        elif tracker_name == "ANIMEZ" and dupes:
                            # The user accepted a possible match. It is still a match in the summary.
                            local_tracker_status["dupe_override"] = True

                        cross_seed_key = f"{tracker_name}_cross_seed"
                        cross_seed_value = local_meta.get(cross_seed_key) if cross_seed_key in local_meta else None
                        trump_plan = local_meta.trump_plans.get(tracker_name)

                        # Only shared-state writes go under the lock
                        async with meta_lock:
                            if cross_seed_key in local_meta and cross_seed_value:
                                meta[cross_seed_key] = cross_seed_value
                            if trump_plan and not is_dupe:
                                meta.trump_plans[tracker_name] = trump_plan

                    elif "skipping" in local_meta:
                        local_tracker_status["skipped"] = True

                # Determine name change for display during interactive prompt
                if not local_tracker_status["banned"] and not local_tracker_status["skipped"] and not local_tracker_status["dupe"]:
                    try:
                        tracker_rename = await tracker_class.get_name(local_meta)
                    except Exception:
                        tracker_rename = None

                    if tracker_rename is not None:
                        if isinstance(tracker_rename, dict) and "name" in tracker_rename:
                            display_name = cast(str, tracker_rename["name"])
                        elif isinstance(tracker_rename, str):
                            display_name = tracker_rename

            if tracker_name == "ANIMEZ" and not meta.animez_review and local_meta.animez_review:
                meta.animez_review = local_meta.animez_review
                meta.manual_answers.update({key: value for key, value in local_meta.manual_answers.items() if key.startswith("animez.")})
            return tracker_name, local_tracker_status, display_name, tracker_class

        searching_trackers: list[str] = [name for name in meta.trackers if name in tracker_class_map]
        if searching_trackers:
            logger.info("[yellow]Searching for existing torrents on selected trackers...")

        async def check_tracker(tracker_name: str) -> tuple[str, dict[str, Any], str | None, Any]:
            """Finish discovery even when a tracker exits before duplicate review."""
            try:
                return await process_single_tracker(tracker_name, meta)
            finally:
                webui_events.dupe_review_ready(tracker_name, finished=True)

        with webui_events.dupe_review_scope(meta.trackers):
            results = await asyncio.gather(*(check_tracker(tracker_name) for tracker_name in meta.trackers))

        # Collect passed trackers and skip reasons
        passed_trackers: list[tuple[str, str | None, Any]] = []
        dupe_trackers: list[str] = []
        skipped_trackers: list[str] = []
        clear_trackers: list[str] = []
        override_messages: list[str] = []

        for tracker_name, status, display_name, tracker_class in results:
            tracker_status[tracker_name] = status
            if status["banned"]:
                pass
            elif status["skipped"]:
                skipped_trackers.append(tracker_name)
            elif status["dupe"]:
                dupe_trackers.append(tracker_name)
            else:
                passed_trackers.append((tracker_name, display_name, tracker_class))
                if status.get("dupe_override"):
                    override_messages.append(f"{tracker_name}: {webui_events.DUPE_OVERRIDE_MESSAGE}")
                elif meta.unattended or tracker_name not in ("MANUAL", "USENET"):
                    clear_trackers.append(tracker_name)

        if skipped_trackers:
            logger.info(f"[red]Skipped due to specific tracker conditions: [bold yellow]{', '.join(skipped_trackers)}[/bold yellow].", extra={"ua_gui": False})
        if dupe_trackers:
            logger.info(f"[red]Found potential dupes on: [bold yellow]{', '.join(dupe_trackers)}[/bold yellow].\n", extra={"ua_gui": False})
        for message in override_messages:
            logger.info(f"[yellow]{message}[/yellow]", extra={"ua_gui": False})

        # Now handle the confirmation/upload decisions
        if meta.unattended:
            for tracker_name, _display_name, _tracker_class in passed_trackers:
                tracker_status[tracker_name]["upload"] = True
                successful_trackers += 1
            if clear_trackers:
                logger.info(f"[bold]{', '.join(clear_trackers)}[/bold]: [bold green]no potential dupes found.[/bold green]")
        else:
            # Attended mode
            prompt_trackers = [tracker_name for tracker_name, _display_name, _tracker_class in passed_trackers if tracker_name not in ("MANUAL", "USENET")]

            if not meta.get("debug", False) and prompt_trackers:
                if clear_trackers:
                    logger.info(f"[bold]{', '.join(clear_trackers)}:[/bold] [green]no potential dupes found.[/green]")
                prompt_msg = "Upload?" if len(prompt_trackers) == 1 else "Upload to all?"

                try:
                    with webui_events.prompt_context(
                        kind="dupe_clear",
                        clear_trackers=",".join(clear_trackers),
                        check_messages=override_messages or None,
                        dupe_trackers=",".join(dupe_trackers),
                        skipped_trackers=",".join(skipped_trackers),
                        client_skipped_trackers=meta.client_skipped_trackers,
                    ):
                        upload_all = await helper.prompt_yes_no(prompt_msg, default=False)
                except EOFError:
                    logger.info("\n[red]Exiting on user request (Ctrl+C)[/red]")
                    await cleanup_manager.cleanup()
                    cleanup_manager.reset_terminal()
                    sys.exit(1)

                if upload_all:
                    logger.info("[yellow]Processing approved uploads in the background...[/yellow]")

                for tracker_name, _display_name, _tracker_class in passed_trackers:
                    if tracker_name in ("MANUAL", "USENET"):
                        tracker_status[tracker_name]["upload"] = True
                        successful_trackers += 1
                    else:
                        if upload_all:
                            tracker_status[tracker_name]["upload"] = True
                            successful_trackers += 1
                        else:
                            tracker_status[tracker_name]["upload"] = False
            else:
                # No prompt required (either empty passed_trackers/prompt_trackers, or in debug mode)
                for tracker_name, _display_name, _tracker_class in passed_trackers:
                    tracker_status[tracker_name]["upload"] = True
                    successful_trackers += 1

        if meta.debug:
            logger.debug("\n[bold]Tracker Processing Summary:[/bold]")
            for t_name, status in tracker_status.items():
                banned_status = "Yes" if status["banned"] else "No"
                skipped_status = "Yes" if status["skipped"] else "No"
                dupe_status = "Yes" if status["dupe"] else "Overridden" if status.get("dupe_override") else "No"
                upload_status = "Yes" if status["upload"] else "No"
                logger.debug(f"Tracker: {t_name} | Banned: {banned_status} | Skipped: {skipped_status} | Dupe: {dupe_status} | [yellow]Upload:[/yellow] {upload_status}")
            logger.debug(f"\n[bold]Trackers Passed all Checks:[/bold] {successful_trackers}")
            logger.debug("", extra={"markup": False})
            logger.debug("[bold red]DEBUG MODE does not upload to sites")

        meta.tracker_status = merge_tracker_status(tracker_status, status_map)
        webui_events.publish_tracker_statuses(meta.tracker_status)
        return successful_trackers


async def process_all_trackers(meta: Meta, config: dict[str, Any]) -> int:
    return await TrackerStatusManager(config=config).process_all_trackers(meta)
