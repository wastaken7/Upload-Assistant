import asyncio
import contextlib

# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any, cast

from src import upload_history
from src.artwork import prepare_artwork
from src.bluray_com import reset_release_subheader_cache
from src.content_duration import populate_content_duration
from src.meta import Meta
from src.meta_file import write_meta_file
from src.metadata_cache import set_run_disabled
from src.release_inventory import InventoryCache
from src.screenshot_manifest import files as manifest_files
from src.stats import stats_collection_enabled
from src.temp_paths import release_temp_dir

console: Any = None

_FRAME_OVERLAY_FORBIDDEN_TRACKERS = frozenset({"AVISTAZ", "CINEMAZ", "PRIVATEHD"})

# Meta fields prepare_artwork() reads or writes. finalize_metadata() never
# assigns any of them; only a user-args.json override (--poster, --banner,
# --category) can, which is why override runs keep the sequential order.
_SHARED_ARTWORK_INPUT_FIELDS = ("path", "uuid", "base_dir")
_POSTER_ARTWORK_INPUT_FIELDS = ("explicit_poster", "artwork_url", "artwork_download_url", "artwork_path", "category")
_BANNER_ARTWORK_INPUT_FIELDS = ("explicit_banner", "artwork_banner_url", "artwork_banner_path")
_ARTWORK_INPUT_FIELDS = _SHARED_ARTWORK_INPUT_FIELDS + _POSTER_ARTWORK_INPUT_FIELDS + _BANNER_ARTWORK_INPUT_FIELDS


def _artwork_fields(meta: Meta, names: tuple[str, ...]) -> tuple[Any, ...]:
    return tuple(getattr(meta, name, None) for name in names)


def _discard_stale_artwork_file(stale_path: str | None, *, keep_paths: set[str], expected_dir: Path) -> None:
    if not stale_path or stale_path in keep_paths:
        return
    candidate = Path(stale_path)
    if candidate.parent == expected_dir:
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


try:
    import re
    import time

    import aiofiles

    import src.prep_helpers as prep_helpers
    from src.apply_overrides import ApplyOverrides
    from src.audio import AudioManager
    from src.book_prep import gather_book_prep as _gather_book_prep_fn
    from src.book_prep import resolve_book_filelist as _resolve_book_filelist_fn
    from src.console import logger
    from src.early_tasks import restart_early_artifact_tasks
    from src.get_disc import DiscInfoManager
    from src.get_name import NameManager
    from src.get_tracker_data import TrackerDataManager
    from src.getseasonep import SeasonEpisodeManager
    from src.is_scene import SceneManager
    from src.languages import languages_manager
    from src.metadata_searching import MetadataSearchingManager
    from src.music.prep import enrich_music_from_discogs as _enrich_music_from_discogs_fn
    from src.music.prep import enrich_music_from_orpheus as _enrich_music_from_orpheus_fn
    from src.music.prep import gather_music_prep as _gather_music_prep_fn
    from src.nfo import parse_nfo_streaming_service
    from src.prep_game import gather_game_prep as _gather_game_prep_fn
    from src.prep_game import resolve_game_filelist as _resolve_game_filelist_fn
    from src.radarr import RadarrManager
    from src.region import get_service
    from src.rehostimages import RehostImagesManager
    from src.sonarr import SonarrManager
    from src.takescreens import TakeScreensManager
    from src.tmdb import TmdbManager
    from src.tvdb import TvdbData

except ModuleNotFoundError:
    print("Missing Module Found. Please reinstall required dependencies from requirements.txt.")
    raise SystemExit(1) from None
except KeyboardInterrupt:
    exit()


async def populate_hdr_for_early_capture(meta: Meta, mi: dict[str, Any] | None, bdinfo: dict[str, Any] | None) -> None:
    """Populate HDR before category detection starts asynchronous screenshot capture."""
    if meta.hdr or not (mi or bdinfo):
        return
    meta.hdr = await prep_helpers.video_manager.get_hdr(mi or {}, bdinfo)


def _selected_tracker_names(meta: Meta, config: dict[str, Any]) -> set[str]:
    """Trackers chosen for this run, or the configured default trackers."""
    selected = meta.trackers or config.get("TRACKERS", {}).get("default_trackers", "")
    if isinstance(selected, str):
        return {tracker.strip().upper() for tracker in selected.split(",") if tracker.strip()}
    return {str(tracker).strip().upper() for tracker in selected if str(tracker).strip()}


def _frame_overlay_requires_late_capture(meta: Meta, config: dict[str, Any]) -> bool:
    """Defer overlays until tracker upload eligibility is known."""
    if not meta.frame_overlay:
        return False
    return bool(_selected_tracker_names(meta, config) & _FRAME_OVERLAY_FORBIDDEN_TRACKERS)


def _pack_screens_count(meta: Meta, config: dict[str, Any]) -> int:
    """Screenshots per additional disc or playlist, as the descriptions will request them.

    Each tracker's description reads ``multiScreens`` with its own and tag overrides,
    so capture the largest count any selected tracker needs.
    """
    from src.get_desc import DescriptionBuilder

    counts: list[int] = []
    trackers_config: object = config.get("TRACKERS")
    if isinstance(trackers_config, dict):
        configured = cast(dict[str, Any], trackers_config)
        counts = [
            DescriptionBuilder(tracker, config)._get_int_config("multiScreens", 2, meta)
            for tracker in sorted(_selected_tracker_names(meta, config))
            if isinstance(configured.get(tracker), dict)
        ]
    if not counts:
        try:
            counts.append(int(config.get("DEFAULT", {}).get("multiScreens", 2)))
        except ValueError, TypeError:
            counts.append(2)
    return max(0, *counts)


async def capture_extra_disc_screenshots(meta: Meta, config: dict[str, Any], takescreens_manager: Any) -> None:
    """Capture what each additional disc or BDMV playlist still lacks before the review.

    Safe to call again: groups that already hold enough screenshots are skipped,
    so the upload stage can retry after an early capture was skipped or failed.
    """
    target = _pack_screens_count(meta, config)
    discs = list(meta.discs or [])
    if target <= 0 or not discs:
        return
    captures: list[tuple[str, Callable[[], Awaitable[Any]]]] = []
    if meta.is_disc == "BDMV" and len(discs) == 1:
        playlist_keys = [key for key in discs[0] if key.startswith("bdinfo")]
        for index, key in enumerate(playlist_keys[1:], start=1):
            playlist_bdinfo = discs[0].get(key)
            if isinstance(playlist_bdinfo, dict):
                group = f"PLAYLIST_{index}"
                captures.append((group, partial(_capture_extra_bdmv_group, meta, takescreens_manager, group, cast(dict[str, Any], playlist_bdinfo), target)))
    else:
        for index, disc in enumerate(discs[1:], start=1):
            group = f"FILE_{index}"
            if disc.get("type") == "BDMV" and isinstance(disc.get("bdinfo"), dict):
                captures.append((group, partial(_capture_extra_bdmv_group, meta, takescreens_manager, group, disc["bdinfo"], target)))
            elif disc.get("type") == "DVD":
                # dvd_screenshots counts the group's registered screenshots itself.
                captures.append((group, partial(takescreens_manager.dvd_screenshots, meta, index, _reviewed_group_target(meta, group, target), True, False)))
    for group, capture in captures:
        if _reviewed_group_target(meta, group, target) <= 0:
            continue
        # One unreadable disc must not stop the others or the upload; the
        # description skips a group without screenshots and says so.
        try:
            await capture()
        except Exception as error:
            logger.warning(f"[yellow]Could not capture screenshots for {group}: {error}[/yellow]")


def _reviewed_group_target(meta: Meta, group: str, target: int) -> int:
    """The count the review left for a group; frames deleted there are not refilled."""
    from src.screenshot_review import group_target_count
    from src.temp_paths import release_temp_dir

    return group_target_count(release_temp_dir(meta.base_dir, meta.uuid), group, target)


async def _capture_extra_bdmv_group(meta: Meta, takescreens_manager: Any, group: str, bdinfo: dict[str, Any], target: int) -> None:
    """Capture only the screenshots an additional BDMV disc or playlist still lacks.

    A forced disc capture ignores what the group already holds, so capturing the
    full count on every run added copies of the same frames.
    """
    existing = len(manifest_files(meta.base_dir, meta.uuid, group))
    missing = _reviewed_group_target(meta, group, target) - existing
    if missing <= 0:
        logger.debug(f"[cyan]Reusing {existing} screenshots for {group}.[/cyan]")
        return
    # Every sampling grid starts at the same frame. Offsetting the retake counter
    # by what the group holds moves the new grid off the frames already captured.
    meta.retake_call_count = max(meta.retake_call_count or 0, existing)
    await takescreens_manager.disc_screenshots(
        meta,
        group,
        bdinfo,
        meta.uuid,
        meta.base_dir,
        meta.vapoursynth,
        [],
        meta.ffdebug,
        missing,
        True,
        False,
        group,
    )


class Prep:
    """
    Prepare for upload:
        Mediainfo/BDInfo
        Screenshots
        Database Identifiers (TMDB/IMDB/MAL/etc)
        Create Name
    """

    def __init__(
        self,
        screens: int,
        img_host: str,
        config: dict[str, Any],
        publish_preview: Callable[[str, str | None], None] | None = None,
    ) -> None:
        self.screens = screens
        self.config = config
        self.img_host = img_host.lower()
        self.publish_preview = publish_preview
        self.tvdb_handler = TvdbData(config)
        self.overrides = ApplyOverrides(config)
        self.audio_manager = AudioManager(config)
        self.disc_info_manager = DiscInfoManager(config)
        self.name_manager = NameManager(config)
        self.tracker_data_manager = TrackerDataManager(config)
        self.scene_manager = SceneManager(config)
        self.metadata_searching_manager = MetadataSearchingManager(config)
        self.tmdb_manager = TmdbManager(config)
        self.season_episode_manager = SeasonEpisodeManager(config)
        self.radarr_manager = RadarrManager(config)
        self.sonarr_manager = SonarrManager(config)
        self.rehost_images_manager = RehostImagesManager(config)
        self.takescreens_manager = TakeScreensManager(config)

    @staticmethod
    def _resolve_book_filelist(
        meta: Meta,
        videoloc: str,
    ) -> tuple[str, list[str], str, str]:
        """Delegate to :func:`src.book_prep.resolve_book_filelist`."""
        return _resolve_book_filelist_fn(meta, videoloc)

    async def _gather_book_prep(
        self,
        meta: Meta,
        videopath: str,
        base_dir: str,
    ) -> None:
        """Delegate to :func:`src.book_prep.gather_book_prep`."""
        await _gather_book_prep_fn(meta, videopath, base_dir, self.config)

    @staticmethod
    def _resolve_game_filelist(
        meta: Meta,
        videoloc: str,
    ) -> tuple[str, list[str], str, str]:
        """Delegate to :func:`src.prep_game.resolve_game_filelist`."""
        return _resolve_game_filelist_fn(meta, videoloc)

    async def _gather_game_prep(
        self,
        meta: Meta,
        videopath: str,
        base_dir: str,
    ) -> None:
        """Delegate to :func:`src.prep_game.gather_game_prep`."""
        await _gather_game_prep_fn(meta, videopath, base_dir, self.config)

    async def _gather_music_prep(self, meta: Meta) -> None:
        """Run the non-destructive MUSIC pipeline instead of video preparation."""
        await _gather_music_prep_fn(meta, self.config)

    async def _publish_initial_webui_snapshot(self, meta: Meta) -> None:
        """Make the current release available to WebUI controls during preparation."""
        if not meta.uuid:
            return
        meta_file = Path(meta.base_dir) / "tmp" / meta.uuid / "meta.json"
        meta_file.parent.mkdir(parents=True, exist_ok=True)
        if meta_file.exists():
            return
        await write_meta_file(meta)
        if self.publish_preview is not None:
            self.publish_preview(str(meta.path or ""), meta.uuid)

    def _artwork_can_overlap_finalize(self, meta: Meta) -> bool:
        """Whether prepare_artwork() may run while finalize_metadata() is still working.

        Artwork only needs fields settled by search_metadata(). The exception is
        a user-args.json override, which finalize_metadata() applies and which
        may pass --poster/--banner/--category, so those runs stay sequential.
        """
        user_overrides = self.config["DEFAULT"].get("user_overrides", False)
        return not (user_overrides and not meta.no_override)

    async def _finalize_metadata_and_artwork(
        self, meta: Meta, videopath: str, bdinfo: dict[str, Any], mi: dict[str, Any] | None, filename: str, untouched_filename: str, video: str
    ) -> None:
        """Finalize metadata and prepare artwork, downloading artwork during the metadata lookups."""
        if not self._artwork_can_overlap_finalize(meta):
            await prep_helpers.finalize_metadata(self, meta, videopath, bdinfo, mi, filename, untouched_filename, video)
            await prepare_artwork(meta)
            return

        shared_inputs = _artwork_fields(meta, _SHARED_ARTWORK_INPUT_FIELDS)
        poster_inputs = _artwork_fields(meta, _POSTER_ARTWORK_INPUT_FIELDS)
        banner_inputs = _artwork_fields(meta, _BANNER_ARTWORK_INPUT_FIELDS)
        initial_artwork_path = meta.artwork_path
        initial_artwork_banner_path = meta.artwork_banner_path
        # Run the speculative artwork pass on a snapshot so prepare_artwork()
        # and finalize_metadata() never race on meta.artwork_path /
        # meta.artwork_banner_path / meta.artwork_url, and stale first-pass
        # output paths never mask changed download URLs on retry.
        artwork_meta = Meta({name: getattr(meta, name, None) for name in _ARTWORK_INPUT_FIELDS})
        artwork_task = asyncio.create_task(prepare_artwork(artwork_meta))
        try:
            await prep_helpers.finalize_metadata(self, meta, videopath, bdinfo, mi, filename, untouched_filename, video)
        except BaseException:
            artwork_task.cancel()
            with contextlib.suppress(BaseException):
                await artwork_task
            raise
        await artwork_task

        shared_changed = _artwork_fields(meta, _SHARED_ARTWORK_INPUT_FIELDS) != shared_inputs
        poster_changed = shared_changed or _artwork_fields(meta, _POSTER_ARTWORK_INPUT_FIELDS) != poster_inputs
        banner_changed = shared_changed or _artwork_fields(meta, _BANNER_ARTWORK_INPUT_FIELDS) != banner_inputs

        if not poster_changed:
            meta.artwork_path = artwork_meta.artwork_path
            meta.artwork_url = artwork_meta.artwork_url
        if not banner_changed:
            meta.artwork_banner_path = artwork_meta.artwork_banner_path

        if poster_changed or banner_changed:
            # Not expected (see _ARTWORK_INPUT_FIELDS), but never keep artwork
            # prepared from inputs that changed underneath it. Only unchanged
            # poster/banner outputs were applied above, so changed kinds keep
            # their pre-overlap or finalize_metadata()-assigned paths rather
            # than reusing a stale first-pass file.
            expected_dir = release_temp_dir(artwork_meta.base_dir, artwork_meta.uuid) / "artwork"
            if poster_changed:
                keep_poster = {str(p) for p in (initial_artwork_path, meta.artwork_path, meta.explicit_poster) if p}
                _discard_stale_artwork_file(artwork_meta.artwork_path, keep_paths=keep_poster, expected_dir=expected_dir)
            if banner_changed:
                keep_banner = {str(p) for p in (initial_artwork_banner_path, meta.artwork_banner_path, meta.explicit_banner) if p}
                _discard_stale_artwork_file(artwork_meta.artwork_banner_path, keep_paths=keep_banner, expected_dir=expected_dir)
            logger.debug("[yellow]Artwork inputs changed during metadata finalization; preparing artwork again.[/yellow]")
            await prepare_artwork(meta)

    async def gather_prep(self, meta: Meta, mode: str) -> Meta:
        """Collect everything known about the release before the upload: category, media info, IDs and artwork."""
        reset_release_subheader_cache()
        meta_start_time = time.time()
        set_run_disabled(bool(getattr(meta, "no_metadata_cache", False)))

        # 1. Init metadata settings
        use_sonarr, use_radarr, client, skip_tracker_descriptions, hash_ids, tracker_ids = prep_helpers.init_meta(self, meta, mode)
        await upload_history.load_release_memory(meta)
        await self._publish_initial_webui_snapshot(meta)

        # 2. Disc and Category Detection. Disc, category, video and subtitle
        # discovery share one scandir pass over the release instead of each
        # walking it again (costly on network mounts).
        release_inventory = InventoryCache()
        with release_inventory.activate():
            videoloc, bdinfo = await prep_helpers.detect_disc_and_category(self, meta)
        upload_history.apply_saved_ids(meta)

        # Music has its own release-oriented metadata pipeline.  It must not flow
        # through video/media-info, TMDB, screenshots or episode handling. It
        # still needs the shared tracker/client stage: qBittorrent path matching
        # supplies an existing infohash, which the later base-torrent reuse
        # stage exports and validates without rehashing the music release.
        if meta.category == "MUSIC":
            await self._gather_music_prep(meta)
            prep_helpers.calculate_source_size(self, meta, str(meta.path or ""))
            await prep_helpers.process_trackers_and_torrent(self, meta, client, hash_ids, tracker_ids, "", "")
            # Hash or reuse the base torrent while external lookups and the
            # music metadata prompts run, as the video path does.
            await restart_early_artifact_tasks(meta, client, self.config)
            await _enrich_music_from_orpheus_fn(meta, self.config)
            await _enrich_music_from_discogs_fn(meta, self.config)
            await prepare_artwork(meta)
            if stats_collection_enabled(self.config):
                await populate_content_duration(meta, self.config)
            logger.debug(f"Music metadata processed in {time.time() - meta_start_time:.2f} seconds")
            return meta

        # 3. File information and basic media processing
        with release_inventory.activate():
            filename, untouched_filename, videopath, search_term, search_file_folder, mi, video = await prep_helpers.process_media_files(self, meta, videoloc, bdinfo)

        if meta.category == "XXX" and meta.screens > 0:
            _rows, _columns, max_videos = (
                self.takescreens_manager.xxx_contact_sheet_settings() if hasattr(self.takescreens_manager, "xxx_contact_sheet_settings") else (12, 5, 6)
            )
            meta.screens = min(len(meta.filelist or []), max_videos)

        # HDR is normally finalized after the metadata searches, but ffmpeg
        # needs it while the early capture is running (for optional tonemapping).
        # Category detection occurs later, so it must not gate this early probe.
        await populate_hdr_for_early_capture(meta, mi, bdinfo)

        # Screenshot capture is CPU/IO-heavy and independent from the metadata
        # requests below. Start it with a snapshot so ffmpeg can run while the
        # tracker/ID searches continue without racing on the live Meta object.
        # When description images are enabled, however, tracker metadata may
        # satisfy cutoff_screens. Do not generate local frames that would then
        # be discarded solely because that lookup has not completed yet.
        early_screenshots_task: asyncio.Task[Meta | None] | None = None
        if not meta.keep_images:
            early_screenshots_task = asyncio.create_task(self._capture_early_screenshots(meta.copy(), filename, videopath, bdinfo))
        else:
            logger.debug("[cyan]Deferring screenshot capture until description images have been checked.[/cyan]")

        # 4. Calculate source size
        prep_helpers.calculate_source_size(self, meta, videopath)

        # 5. Conformance and validation
        await prep_helpers.validate_media(self, meta)

        # 6. Tracker and Existing Torrent Info
        await prep_helpers.process_trackers_and_torrent(self, meta, client, hash_ids, tracker_ids, search_term, search_file_folder)

        # These tasks only create local artifacts. Posting and tracker upload
        # decisions remain in the upload stage after duplicate checks.
        await restart_early_artifact_tasks(meta, client, self.config)

        # 7. Sonarr, Radarr and Metadata Searches
        await prep_helpers.search_metadata(
            self, meta, filename, untouched_filename, videopath, search_term, search_file_folder, use_sonarr, use_radarr, skip_tracker_descriptions, client, bdinfo, mi
        )

        # 8. Set Final Metadata and tags; artwork downloads during the lookups
        await self._finalize_metadata_and_artwork(meta, videopath, bdinfo, mi, filename, untouched_filename, video)

        if meta.category == "XXX":
            await self.takescreens_manager.xxx_fallback_cover(meta.filelist or [], meta.uuid, meta.base_dir, meta)

        await languages_manager.process_desc_language(meta)

        if meta.manual_overview:
            meta.overview = meta.manual_overview.strip()
            if meta.category == "GAME":
                meta.localized_overviews = {}
        if meta.manual_genres:
            meta.genres = [genre.strip() for genre in meta.manual_genres.split(",") if genre.strip()]

        # Ensure the background capture is complete before the upload stage
        # starts consuming the generated files. Any error is logged by the
        # helper; the existing upload-stage capture remains the fallback.
        if early_screenshots_task is not None:
            if not early_screenshots_task.done():
                logger.info("[yellow]Waiting for screenshots to finish...[/yellow]")
            early_meta = await early_screenshots_task
            if early_meta is not None:
                if early_meta.tonemapped:
                    meta.tonemapped = True
                if early_meta.libplacebo:
                    meta.libplacebo = True
                if getattr(early_meta, "frame_info_map", None):
                    meta.frame_info_map = early_meta.frame_info_map
        if meta.category == "XXX" and not meta.skip_screens:
            meta.screens = len(manifest_files(meta.base_dir, meta.uuid, "main"))

        if meta.category == "BOOK":
            await self.rehost_images_manager.takescreens_manager.prepare_book_cover(videopath, meta.uuid, meta.base_dir, meta)
            await prepare_artwork(meta)
            await write_meta_file(meta)

        if stats_collection_enabled(self.config):
            await populate_content_duration(meta, self.config)

        logger.debug(f"Metadata processed in {time.time() - meta_start_time:.2f} seconds")

        return meta

    async def _capture_early_screenshots(self, meta: Meta, filename: str, videopath: str, bdinfo: dict[str, Any]) -> Meta | None:
        """Generate local screenshots while metadata and tracker IDs are fetched."""
        if meta.keep_images:
            return None
        if meta.category in ("MUSIC", "GAME") or meta.audiobook or meta.screens <= 0 or meta.skip_screens:
            return None
        if _frame_overlay_requires_late_capture(meta, self.config):
            logger.debug("[cyan]Deferring frame-overlay screenshots until tracker upload eligibility is known.[/cyan]")
            return None

        try:
            if meta.category == "BOOK":
                # Pages only: the cover and banner depend on metadata searched meanwhile.
                if videopath:
                    await self.takescreens_manager.ebook_page_screenshots(videopath, filename, meta.uuid, meta.base_dir, meta)
            elif meta.is_disc == "BDMV":
                await self.takescreens_manager.disc_screenshots(
                    meta,
                    meta.filename or filename,
                    bdinfo,
                    meta.uuid,
                    meta.base_dir,
                    meta.vapoursynth,
                    meta.image_list,
                    meta.ffdebug,
                    0,
                    cleanup_after_capture=False,
                    capture_group="main",
                )
                # Capture every additional playlist/disc before the WebUI
                # review. Description generation must only render hosted
                # images, never create new local media artifacts.
                await capture_extra_disc_screenshots(meta, self.config, self.takescreens_manager)
            elif meta.is_disc == "DVD":
                await self.takescreens_manager.dvd_screenshots(
                    meta,
                    disc_num=0,
                    num_screens=0,
                    retry_cap=False,
                    cleanup_after_capture=False,
                )
                await capture_extra_disc_screenshots(meta, self.config, self.takescreens_manager)
            elif meta.category == "XXX":
                await self.takescreens_manager.xxx_contact_sheets(meta.filelist or [], meta.uuid, meta.base_dir, meta)
            elif videopath:
                await self.takescreens_manager.screenshots(
                    videopath,
                    filename,
                    meta.uuid,
                    meta.base_dir,
                    meta,
                    manual_frames=meta.manual_frames or "",
                    cleanup_after_capture=False,
                    capture_group="main",
                )
            logger.debug("[cyan]Early screenshot generation completed.[/cyan]")
            return meta
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning(f"[yellow]Early screenshot generation failed; upload stage will retry: {error}[/yellow]")
            return None

    def check_adult_media(self, meta: Meta) -> bool:
        if meta.category == "XXX":
            return True
        adult_keywords = ["xxx", "erotic", "porn", "adult", "orgy"]
        if meta.tmdb_adult_media:
            return True
        keywords_str = ", ".join(meta.keywords)
        combined_genres_str = ", ".join(meta.combined_genres) if isinstance(meta.combined_genres, list) else str(meta.combined_genres)
        searchable = ", ".join(part for part in (keywords_str, combined_genres_str) if part)
        return any(re.search(rf"(^|,\s*){re.escape(keyword)}(\s*,|$)", searchable, re.IGNORECASE) for keyword in adult_keywords)

    async def get_cat(self, _video: str, meta: Meta) -> str | None:
        if meta.manual_category and meta.manual_category.strip().upper() != "SPORTS":
            manual_category = meta.manual_category.strip().upper()
            return "GAME" if manual_category == "SOFTWARE" else manual_category

        candidate = Path(meta.path or "")
        if prep_helpers.is_music_release_name(str(candidate)):
            return "MUSIC"

        if not meta.is_disc and await asyncio.to_thread(prep_helpers.is_xxx_video_release, candidate):
            logger.debug("[cyan]Matched XXX platform marker in release name[/cyan]")
            return "XXX"

        path = meta.path or ""
        uuid = meta.uuid
        logger.debug(f"[cyan]Checking category for path: {path} and uuid: {uuid}[/cyan]")
        return prep_helpers.tv_or_movie_from_name(path, uuid)

    async def stream_optimized(self, stream_opt: bool) -> int:
        return 1 if stream_opt is True else 0

    async def parse_scene_nfo(self, meta: Meta) -> None:
        try:
            nfo_file = meta.scene_nfo_file

            if not nfo_file:
                logger.debug("[yellow]No NFO file found for scene release[/yellow]")
                return

            logger.debug(f"[cyan]Parsing NFO file: {nfo_file}[/cyan]")

            async with aiofiles.open(nfo_file, encoding="utf-8", errors="ignore") as f:
                nfo_content = await f.read()

            services = cast(dict[str, str], await get_service(get_services_only=True))
            service = parse_nfo_streaming_service(nfo_content, services)
            if service:
                nfo_source, meta.service, meta.service_longname = service
                logger.debug(f"[cyan]Found source in NFO: {nfo_source}[/cyan]")
                logger.debug(f"[green]Matched service: {meta.service} ({meta.service_longname})[/green]")

        except Exception as e:
            logger.debug(f"[red]Error parsing NFO file: {e}[/red]")
