# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Custom Meta class to support attribute access on metadata."""

from collections.abc import Iterable, Mapping
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any, cast

from src.app_paths import STATE_DIR

_TRACKER_ID_ALIASES = {
    "ANT": "ANTHELION",
    "BHD": "BEYONDHD",
    "BLU": "BLUTOPIA",
    "BTN": "BROADCASTHENET",
    "DVL": "DREADVAULT",
    "NIG": "NIGHTBLOOM",
    "THN": "TORRENTHAVEN",
    "BROADCASTHENET": "BROADCASTHENET",
    "HDB": "HDBITS",
    "HUNO": "HAWKEUNO",
    "OE": "ONLYENCODES",
    "PTP": "PASSTHEPOPCORN",
    "RHD": "ROCKETHD",
    "SC": "SEEDCORE",
    "FLD": "FLOOD",
}

_FIELD_SPECS: dict[type, tuple[tuple[str, Any, Any], ...]] = {}


def _field_specs(cls: type) -> tuple[tuple[str, Any, Any], ...]:
    """Return cached (name, default, factory) triples for a dataclass's fields.

    ``factory`` is None when the field has no default_factory; ``default`` is
    None when the field has neither a default nor a factory.
    """
    specs = _FIELD_SPECS.get(cls)
    if specs is None:
        specs = tuple(
            (
                f.name,
                f.default if f.default is not MISSING else None,
                f.default_factory if f.default_factory is not MISSING else None,
            )
            for f in fields(cls)
        )
        _FIELD_SPECS[cls] = specs
    return specs


@dataclass(init=False)
class Meta:
    """
    Custom metadata class that behaves as a dataclass but with support
    for backward compatibility and helper dictionary methods.
    """

    adult_media: bool = False
    aither_trumpable: list[dict[str, Any]] | None = field(default_factory=list)
    aka: str = ""
    anilist_media: dict[str, int] = field(default_factory=dict[str, int])
    anime: bool = False
    animez_review: dict[str, Any] = field(default_factory=dict)
    anon: bool = False
    # Pre-answers from --answer KEY=VALUE (see src/manual_input.py).
    answers: dict[str, str] = field(default_factory=dict)
    ant_user_tags: bool | None = None
    archive_password: str | None = None
    args_line_queue: bool | None = None
    artist: str = ""
    artwork_banner_path: str | None = None
    artwork_path: str = ""
    artwork_url: str = ""
    # Provider artwork to download but not publish (signed links that expire), and a banner link.
    artwork_download_url: str = ""
    artwork_banner_url: str = ""
    explicit_banner: str = ""
    explicit_poster: str = ""
    # XXX metadata from ThePornDB/BLVCKOUT (src/xxx_lookup.py): the IDs given
    # with --tpdb/--blvckout, the IDs found, the chosen record, its page, its
    # performers, and whether the upload name is built from it.
    tpdb_manual: str | None = None
    blvckout_manual: str | None = None
    tpdb_id: str = ""
    blvckout_id: str = ""
    xxx_match: dict[str, Any] = field(default_factory=dict)
    xxx_source_url: str = ""
    xxx_performers: list[str] = field(default_factory=list)
    xxx_rename: bool = False
    # Fields a match changed, as {field: [earlier value, applied value]}, so a new lookup can undo them.
    xxx_applied: dict[str, list[Any]] = field(default_factory=dict)
    asian: bool = False
    asin: str = ""
    ask_dupe: bool = False
    audio_bitrate: int | None = None
    audio_languages: list[str] | None = field(default_factory=list)
    audio_spectrogram_tracks: str | None = None
    audio_spectrogram: bool | None = None
    dynamic_hdr_plot: bool | None = None
    audio: str = ""
    audible_url: str = ""
    audible_authors: list[dict[str, str]] = field(default_factory=list)
    audible_rating_average: float | None = None
    audible_rating_count: int | None = None
    audiobook_bitrate: int | None = None
    audiobook_duration_formatted: str | None = None
    audiobook_duration: float | None = None
    audiobook: bool = False
    author: str = ""
    auto_episode_title: str | None = None
    auto_nfo: bool = False
    available_platforms: list[str] = field(default_factory=list)
    backdrop: str = ""
    base_dir: str = field(default_factory=lambda: str(STATE_DIR))
    base_reuse_torrent_path: str | None = None
    base_torrent_created: bool | None = None
    base_torrent_piece_mb: int = 0
    basename_no_ext: str = ""
    bdinfo: dict[str, Any] = field(default_factory=dict)
    bhd_nfo: bool | None = None
    bit_depth: str = ""
    bloated: bool = False
    bluray_audio_skip: bool = False
    bluray_auto_distributor: str | None = None
    bluray_auto_region: str | None = None
    bluray_cover_urls: dict[str, Any] = field(default_factory=dict)
    bluray_score: int = 100
    bluray_single_score: int = 100
    bluray_url: str = ""
    book_asin: str | None = None
    book_author: str | None = None
    book_isbn: str | None = None
    book_language_iso: str = ""
    book_language: str = ""
    book_narrator: str | None = None
    book_overview: str | None = None
    book_publisher: str | None = None
    book_series_index: str = ""
    book_series: str = ""
    book_title: str | None = None
    book_translator: str | None = None
    cast: list[str] = field(default_factory=list)
    category_id: str | None = None
    category: str = ""
    channels: str = ""
    clean_name: str = ""
    cleanup: bool = False
    client: str | None = None
    client_skipped_trackers: list[str] = field(default_factory=list)
    combined_genres: list[str] | str = field(default_factory=list)
    comic: bool = False
    content_duration_category: str = ""
    content_duration_seconds: float | None = None
    comparison_groups: dict[str, dict[str, Any]] | list[dict[str, Any]] = field(default_factory=dict)
    comparison_index: int | None = None
    comparison: str | None = None
    console_game: bool = False
    container: str = ""
    country: int | None = None
    current_version: str = ""
    cutoff: int = 1
    daily_episode_title: str = ""
    debug: bool = False
    delete_meta: bool = False
    delete_tmp: bool = False
    demographic: str = ""
    description_file_content: str = ""
    description_file: str = ""
    description_inline: str = ""
    description_link_content: str = ""
    description_link: str = ""
    description_nfo_content: str = ""
    description_template_content: str | None = None
    description_template: str | None = None
    description: str = ""
    developer: str | None = None
    directors: list[str] | None = None
    discs_missing_certificate: list[str] = field(default_factory=list)
    discs: list[dict[str, Any]] = field(default_factory=list)
    disctype: str = ""
    distributor_link: str = ""
    distributor: str = ""
    diy_disc: bool = False
    douban_id: int = 0
    douban_manual: int | str | None = None
    douban_rating: float | str | None = None
    douban_votes: int | str | None = None
    doubleup: bool = False
    double_upload_until: int = 0
    downloaded_bluray_cover_paths: dict[str, str] = field(default_factory=dict)
    draft: bool | None = None
    dual_audio: bool = False
    dupe_again: bool = False
    dupe_checked_trackers: list[str] = field(default_factory=list)
    dupe_size_difference_tolerance: float | None = None
    dupe: bool = False
    dvd_size: str = ""
    edit: bool = False
    edition: str = ""
    eng_subs: int | None = None
    entropy: int | str | None = None
    episode_airdate: str | None = None
    episode_int: int = 0
    episode_name: str = ""
    episode_overview: str = ""
    episode_title: str = ""
    episode_tmdb_data: dict[str, Any] = field(default_factory=dict)
    episode: str = ""
    episodes: list[dict[str, Any]] | None = None
    epubmeta_output: str | None = None
    exclusive: bool = False
    ext_torrenthash: str | None = None
    extra_openlibrary_ids: int | None = None
    extras: bool | None = None
    featured: bool = False
    ffdebug: bool = False
    file_count_match: int | bool = False
    filelist: list[str] = field(default_factory=list)
    filename_match: str | bool = False
    filename: str = ""
    first_air_date: str | None = None
    flux: bool = False
    folder_id: int | None = None
    force_recheck: bool = False
    foreign: bool = False
    format: str = ""
    found_preferred_piece_size: str | None = None
    found_tracker_match: bool | None = None
    frame_info_map: dict[str, Any] = field(default_factory=dict)
    frame_overlay: bool = False
    force_tonemap: bool = False
    frame_rate: float | None = None
    framestor: bool | None = None
    freeleech: int = 0
    freeleech_until: int = 0
    game_region: str = ""
    game_age_ratings: dict[str, str] = field(default_factory=dict)
    game_aliases: list[str] = field(default_factory=list)
    game_composers: list[str] = field(default_factory=list)
    game_designers: list[str] = field(default_factory=list)
    game_engines: list[str] = field(default_factory=list)
    game_features: list[str] = field(default_factory=list)
    game_franchises: list[str] = field(default_factory=list)
    game_modes: list[str] = field(default_factory=list)
    game_multiplayer_modes: dict[str, list[str]] = field(default_factory=dict)
    game_official_url: str = ""
    game_parent_title: str = ""
    game_player_perspectives: list[str] = field(default_factory=list)
    game_ratings: dict[str, dict[str, Any]] = field(default_factory=dict)
    game_release_dates: list[dict[str, str]] = field(default_factory=list)
    game_release_edition: str = ""
    game_release_edition_year: int | None = None
    game_release_notes: str = ""
    game_release_scene: bool | None = None
    game_release_title: str = ""
    game_release_type: str = ""
    game_subcategory: str = ""
    game_system: str = ""
    game_status: str = ""
    game_title: str | None = None
    game_developer: str | None = None
    game_themes: list[str] = field(default_factory=list)
    game_time_to_beat: dict[str, int] = field(default_factory=dict)
    game_type: str = ""
    game_version: str = ""
    genre_ids: int | None = None
    genre: str = ""
    genres: list[str] = field(default_factory=list)
    # Google Books volume ID of the edition found by ISBN.
    google_books_id: str = ""
    manual_genres: str | None = None
    manual_overview: str | None = None
    hardcoded_subs: bool = False
    hardcoded_subs_language: str | None = None
    has_commentary: bool = False
    has_encode_settings: bool = False
    has_languages: str = ""
    has_multiple_default_audio_tracks: bool = False
    has_multiple_default_subtitle_tracks: bool = False
    has_subs: bool | int = False
    hash_used: str | None = None
    hdb_description: str | None = None
    hdb_name: str | None = None
    HDDVD_PLAYLIST: dict[str, Any] | None = None
    hdr: str = ""
    HDR: str = ""
    hfr: bool | None = None
    hosted_artwork: list[dict[str, Any]] | None = None
    igdb_first_release_date: str = ""
    igdb_id: int = 0
    igdb_manual: str | None = None
    # Set when a person answered yes to "Is this correct?", with the IDs shown then,
    # so only those are remembered (not IDs found later, e.g. by tracker checks).
    ids_confirmed: bool = False
    confirmed_ids: dict[str, str] = field(default_factory=dict)
    igdb_rating_count: int | str = ""
    igdb_rating: float | str = ""
    igdb_url: str | None = None
    image_list: list[dict[str, Any]] = field(default_factory=list)
    image_sizes: dict[str, Any] = field(default_factory=dict)
    imdb_id: int | None = None
    tmdb_imdb_id: int = 0
    imdb_info: dict[str, Any] = field(default_factory=dict)
    imdb_manual: str | int | None = None
    imdb_mismatch: bool = False
    imdb_rating: str = ""
    imdb_tt: str = ""
    imdb: str | None = ""
    imghost: str = ""
    imghost_from_cli: bool = False
    infohash: str = ""
    initial_dupes: dict[str, Any] = field(default_factory=dict)
    # Whole-title search results from the first duplicate check, compared with slot rules after a wait.
    initial_title_releases: dict[str, Any] = field(default_factory=dict)
    is_disc: str = ""
    is_sports: bool = False
    pre_release: bool = False
    isbn: str = ""
    isdir: bool = False
    item_args: list[str] | None = None
    keep_folder: bool = False
    keep_images: bool = False
    keep_nfo: bool = False
    keywords: list[str] = field(default_factory=list)
    language_checked: bool = False
    language: str = ""
    languages: dict[str, list[str]] | list[str] = field(default_factory=list)
    last_air_date: str | None = None
    libplacebo_warmed: bool | None = None
    libplacebo: bool = False
    limit_queue: int = 0
    linking_failed: bool = False
    localized_overviews: dict[str, Any] = field(default_factory=dict)
    logo: str = ""
    magazine: bool = False
    mal_id: int = 0
    mal_manual: str | int | None = None
    mal: int | None = None
    manga: bool = False
    # Answers given to src/manual_input.py questions; remembered per release by src/upload_history.py.
    manual_answers: dict[str, Any] = field(default_factory=dict)
    manual_category: str | None = None
    manual_commentary: bool = False
    manual_data: str | None = None
    manual_date: str | None = None
    manual_cast: list[str] = field(default_factory=list)
    manual_dvds: str | None = None
    manual_edition: str | list[str] | None = None
    manual_episode_title: str = ""
    manual_episode: str | int | None = None
    manual_frames: str | list[int] | list[str] | None = None
    manual_language: str | dict[str, Any] | None = None
    manual_multi: bool = False
    manual_name: str | None = None
    manual_platform: str | None = None
    manual_season: str | int | None = None
    manual_source: str | None = None
    manual_type: str | None = None
    manual_year: int = 0
    # Series/movie year reported by Sonarr/Radarr; a search hint only, unlike --year (manual_year).
    arr_year: int = 0
    manual: bool = False
    matched_episode_ids: int | None = None
    matched_tracker: str = ""
    max_piece_size: int | None = None
    mediainfo: dict[str, Any] = field(default_factory=dict)
    menu_images: list[dict[str, Any]] = field(default_factory=list)
    mismatched_imdb_id: int = 0
    mkbrr_threads: str | int | None = None
    mkbrr: bool = False
    mode: str = ""
    modq: bool = False
    mteam_description: str = ""
    music_album: str = ""
    music_artist: str = ""
    music_catalogue_number: str = ""
    music_discogs_enabled: bool = True
    music_discogs_id: str = ""
    music_discogs_master_id: str = ""
    music_discogs_release_id: str = ""
    music_edition_year: int = 0
    music_enrichment: bool | None = None
    music_genres: str = ""
    music_label: str = ""
    music_media: str = ""
    music_release_type: str = ""
    music_release_year: int = 0
    music_release: dict[str, Any] = field(default_factory=dict)
    music_unknown_release: bool = False
    music_artist_roles: str = ""
    music_request_id: str = ""
    music_group_id: str = ""
    music_watermark: str = ""
    music_lineage: str = ""
    music_showcase: bool = False
    music_check_log: bool = False
    name_notag: str = ""
    name: str = ""
    narrator: str = ""
    networks: str | list[dict[str, Any]] = ""
    newspaper: bool = False
    nexusphp_description: str = ""
    nfo: bool = False
    no_aka: bool = False
    no_dual: bool = False
    no_dub: bool = False
    no_edition: bool = False
    no_ids: bool = False
    no_imdb: bool = False
    automatic_imdb_rejected: bool = False
    no_override: bool = False
    no_saved_ids: bool = False
    no_season: bool = False
    no_seed: bool = False
    no_subs: bool = False
    no_tag: bool = False
    no_tracker_match: bool = False
    no_year: bool = False
    nohash: bool = False
    non_disc_has_pcm_audio_tracks: bool = False
    not_anime: bool = False
    nzb_path: str = ""
    usenet_nzb_paths: list[str] = field(default_factory=list)
    usenet_pack_nzb_path: str | None = None
    usenet_is_pack: bool = False
    usenet_is_episode_submission: bool = False
    usenet_media_source: str | None = None
    usenet_archive_name: str | None = None
    usenet_prepared_files: list[str] = field(default_factory=list)
    ocr: bool | None = None
    only_id: bool | None = None
    openlibrary_book_id: int | None = None
    openlibrary_id: int | None = None
    openlibrary: str | None = None
    opera: bool = False
    origin_country_code: list[str] | None = None
    origin_country: list[str] = field(default_factory=list)
    original_category: str = ""
    original_imdb: int = 0
    original_language: str | None = None
    original_mal: int = 0
    original_title: str = ""
    original_tmdb: int = 0
    original_tvdb: int = 0
    original_tvmaze: int = 0
    overview_meta: str = ""
    overview: str = ""
    part: str = ""
    path_to_menu_screenshots: str = ""
    path: str | None = None
    personalrelease: bool = False
    piece_size_constraints_enabled: str | bool = False
    platform: str = ""
    potential_missing: list[str] = field(default_factory=list)
    prefer_small_pieces: bool = False
    print_tracker_links: bool = True
    print_tracker_messages: bool = False
    production_companies: list[dict[str, Any]] = field(default_factory=list)
    production_countries: list[dict[str, Any]] = field(default_factory=list)
    ptgen: dict[str, Any] = field(default_factory=dict)
    ptp_groupid: str | None = None
    publisher: str = ""
    qbit_bandwidth_control: bool = False
    qbit_bandwidth_control_after_usenet: bool = False
    qbit_bandwidth_threshold: int = 0
    qbit_bandwidth_time: int = 0
    qbit_cat: str | None = None
    qbit_tag: str | None = None
    queue: str = ""
    quickie_search: bool = False
    randomized: int = 0
    regex_secondary_title: str = ""
    # Content fingerprint and the IDs remembered for it by an earlier run (src/upload_history.py).
    release_fingerprint: str = ""
    # Whether that memory was read in this run, and each field the saved IDs filled
    # as field -> [value before, value set], so a confirmation edit can undo them.
    release_memory_loaded: bool = False
    saved_id_fields: dict[str, list[Any]] = field(default_factory=dict)
    regex_title: str = ""
    regex_year: str = ""
    region: str = ""
    region_overrides: dict[str, str] = field(default_factory=dict)
    # Upload form fields changed per tracker in the Web UI; None leaves a field out.
    payload_edits: dict[str, dict[str, Any]] = field(default_factory=dict)
    refundable: bool = False
    rehash: bool = False
    rehosted_artwork_url: str | None = None
    release_date: str = ""
    release_dates: dict[str, Any] | None = None
    release_url: str = ""
    release_subheader: str = ""
    release_subheader_url: str = ""
    remove_trackers: list[str] | bool = False
    repack: str = ""
    requested_trackers: list[str] | None = None
    requirements_minimum: str = ""
    requirements_recommended: str = ""
    resolution: str = ""
    retake_call_count: int | None = None
    retake: bool = False
    retrieved_aka: str | None = None
    retry_count: int = 0
    reuse_torrent_client: str | None = None
    reuse_torrent_infohash: str | None = None
    reuse_torrent_path: str | None = None
    rtorrent_label: str | None = None
    runtime: int = 60
    saved_description: bool | None = None
    description_candidates: list[dict[str, Any]] = field(default_factory=list)
    description_override: str = ""
    description_fingerprint: str = ""
    description_provenance: dict[str, Any] = field(default_factory=dict)
    tracker_description_raw: dict[str, str] = field(default_factory=dict)
    tracker_ids: dict[str, str] = field(default_factory=dict)
    tracker_description_mode: str = ""
    tracker_search_term: str = ""
    persist_description: bool = True
    scene_name: str = ""
    scene_nfo_file: Path | None = None
    scene: bool = False
    screens: int = 0
    screenshots_in_description: bool | None = None
    sd: int | bool = False
    sdh_subs: int | None = None
    search_requests: bool = False
    search_year: int | str = ""
    season_air_first_date: str | None = None
    season_int: int = 0
    season_name: str = ""
    season_pack_exists: bool = False
    season_pack_id: int | str | None = None
    season_pack_incomplete: bool = False
    season_pack_missing_episodes: list[str] = field(default_factory=list[str])
    season_pack_link: str | None = None
    season_pack_name: str = ""
    saved_ids: dict[str, str] = field(default_factory=dict)
    season: int | str | None = 0
    secondary_title: str | None = None
    service_longname: str = ""
    service: str | None = None
    sfx_subtitles: bool = False
    silent: bool = False
    site_check: bool = False
    site_upload_queue: bool | None = None
    site_upload: str | None = None
    size_match: str | bool = False
    skip_auto_torrent: bool = False
    skip_gen_desc: bool = False
    skip_imghost_upload: bool = False
    # Skip screenshot capture (upload preview) without changing meta.screens,
    # which tracker rules still read as the configured count.
    skip_screens: bool = False
    skip_tracker_descriptions: bool = False
    skip_trackers: bool = False
    skip_uploading: int | bool = False
    skipit: bool = False
    # The user chose to skip this release at the confirmation prompt.
    skipped_by_user: bool = False
    # Site check mode cannot handle this release yet (for example, a BDMV disc).
    skipped_unsupported: bool = False
    skipping: str | None = None
    sorted_filelist: bool = False
    source_size: int = 0
    source: str | None = None
    spd_channel: str = ""
    spectrograms_images: list[dict[str, Any]] = field(default_factory=list)
    dynamic_hdr_plot_images: list[dict[str, Any]] = field(default_factory=list)
    dovi_rpu_summaries: list[dict[str, str]] = field(default_factory=list)
    steam_manual: str | None = None
    steam_url: str | None = None
    sticky: bool = False
    stream: bool = False
    studios: list[str] | str | None = None
    subs_reuse_torrent_path: str | None = None
    subtitle_files: list[str] = field(default_factory=list)
    subtitle_languages: list[str] | str | None = field(default_factory=list)
    tag: str | None = None
    three_d: str = ""
    title: str = ""
    tmdb_adult_media: bool = False
    tmdb_cast: list[str] = field(default_factory=list)
    tmdb_directors: list[str] = field(default_factory=list)
    tmdb_episode_data: dict[str, Any] | None = None
    tmdb_id: int | None = None
    tmdb_localized_data: dict[str, Any] = field(default_factory=dict)
    tmdb_logo: str = ""
    tmdb_manual: int | str | None = None
    # MOVIE or TV when --tmdb carried a movie/ or tv/ prefix.
    tmdb_manual_category: str = ""
    tmdb_poster_path: str = ""
    tmdb_season_data: dict[str, Any] | None = None
    tmdb_type: str = ""
    tmdb: int | None = None
    tonemapped: bool = False
    torrent_comments: list[dict[str, Any]] = field(default_factory=list)
    tracker_image_collections: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)
    tracker_status: dict[str, Any] = field(default_factory=dict)
    trackers_pass: int | None = None
    trackers_remove: str | bool = False
    trackers: list[str] | str = field(default_factory=list)
    transmission_label: str | None = None
    # Trump reports to send after uploading, per tracker (``src.trump_reports.TrumpPlan`` as a dict).
    trump_plans: dict[str, dict[str, Any]] = field(default_factory=dict)
    tv_movie: bool = False
    tv_pack: bool = False
    tvdb_episode_data: dict[str, Any] = field(default_factory=dict)
    tvdb_episode_id: int | None = None
    tvdb_episode_int: int | None = None
    tvdb_episode_name: str | None = None
    tvdb_episode_year: str = ""
    tvdb_episode: int | None = None
    tvdb_id: int | None = None
    tvdb_imdb_id: str | None = None
    tvdb_manual: str | int | None = None
    tvdb_overview: str | None = None
    tvdb_search_results: list[dict[str, Any]] | None = None
    tvdb_season_int: int | None = None
    tvdb_season_name: str = ""
    tvdb_season: int | str | None = None
    tvdb_series_name: str | None = None
    tvdb_series_year: int | None = None
    tvdb: int | None = None
    tvmaze_episode_data: dict[str, Any] = field(default_factory=dict)
    tvmaze_id: int | str | None = None
    tvmaze_manual: int = 0
    tvmaze: int | str | None = None
    type: str | None = None
    ua_name: str = ""
    ua_signature: str = ""
    uhd: str | bool = False
    unattended_audio_skip: bool = False
    unattended_confirm: bool = False
    unattended_subtitle_skip: bool = False
    unattended: bool = False
    unit3d: bool | None = None
    untouched: bool = False
    # Timezone-aware ISO datetime from --upload-at; the upload waits for it after preparation.
    upload_at: str = ""
    # Minimum seconds between uploads in one run from --upload-interval; None uses DEFAULT.upload_interval.
    upload_interval: int | None = None
    upload_order: str | None = None
    upload_timer: bool = True
    # Set after a scheduled wait so each tracker repeats its duplicate check.
    upload_waited: bool = False
    uploader_comments: str = ""
    use_bluray_images: bool = False
    usenet_archive_password_is_random: bool | None = None
    usenet_episodes_only: list[str] = field(default_factory=list)
    usenet_subject: str | None = None
    usenet: bool = False
    uuid: str = ""
    valid_mi_settings: bool | None = None
    valid_mi: bool | None = None
    vapoursynth: bool = False
    video_bitrate: int | None = None
    video_codec: str = ""
    video_duration: int | None = 0
    video_encode: str = ""
    video_height: int | None = None
    video_width: int | None = None
    video: str = ""
    we_are_uploading: bool = False
    we_asked_tvmaze: bool = False
    we_asked: bool = False
    we_checked_them_all: bool = False
    we_checked_tmdb: bool = False
    we_checked_tvdb: bool = False
    we_need_tag: bool = False
    we_rechecked_torrent: bool = False
    webdv: bool = False
    webui: str | None = None
    write_audio_languages: bool | None = None
    write_hc_languages: bool | None = None
    write_subtitle_languages: bool | None = None
    year: int | None = None
    youtube: str | None = ""

    def __init__(self, _data: dict[str, Any] | None = None, **kwargs: Any) -> None:
        # Initialize default values
        for name, default, factory in _field_specs(type(self)):
            setattr(self, name, factory() if factory is not None else default)

        # Override with data or kwargs
        if _data:
            for k, v in _data.items():
                setattr(self, k, v)
        for k, v in kwargs.items():
            setattr(self, k, v)
        if not self.base_dir:
            self.base_dir = str(STATE_DIR)
        self.set_tracker_ids(self.tracker_ids)

    def copy(self) -> Meta:
        """Ensure copy returns a Meta instance with deep copied attributes."""
        import copy

        return copy.deepcopy(self)

    def __copy__(self) -> Meta:
        return Meta(self.to_dict())

    def __deepcopy__(self, memo: Any) -> Meta:
        from copy import deepcopy

        # Same result as Meta({name: deepcopy(value) for non-None fields}) without
        # first building (and then discarding) every default value. None-valued
        # fields fall back to their defaults, as that round trip did.
        new = Meta.__new__(Meta)
        memo[id(self)] = new
        for name, default, factory in _field_specs(Meta):
            value = getattr(self, name)
            # Unknown subtitles are distinct from a confirmed absence of subtitles.
            if value is not None or name == "subtitle_languages":
                value = deepcopy(value, memo)
            elif factory is not None:
                value = factory()
            else:
                value = default
            setattr(new, name, value)
        if not new.base_dir:
            new.base_dir = str(STATE_DIR)
        new.set_tracker_ids(new.tracker_ids)
        return new

    def requested_clients(self) -> list[str] | None:
        """Return the clients named by --client, or None when it was not given.

        The value may name several clients separated by commas. "none" (which
        disables client use) and an unset value both return None.
        """
        if not isinstance(self.client, str) or self.client == "none":
            return None
        names: list[str] = []
        for part in self.client.split(","):
            name = part.strip().strip("\"'")
            if name and name != "none" and name not in names:
                names.append(name)
        return names or None

    def populate_cast(self, limit: int = 5) -> None:
        """Build the canonical cast list from manual, IMDb, and TMDb sources."""
        # --cast replaces an XXX release's detected performers rather than joining them.
        xxx_performers = [] if self.manual_cast and self.category == "XXX" else self.xxx_performers
        imdb_stars: str | list[str] = (self.imdb_info.get("stars") or []) if isinstance(self.imdb_info, dict) else []
        source_lists: list[str | list[str]] = [self.manual_cast, imdb_stars, self.tmdb_cast, xxx_performers]
        names: list[str] = []
        seen: set[str] = set()

        for source in source_lists:
            values = source.split(",") if isinstance(source, str) else source if isinstance(source, list) else []
            for value in values:
                if not isinstance(value, str):
                    continue
                name = " ".join(value.split())
                key = name.casefold()
                if not name or key in seen:
                    continue
                seen.add(key)
                names.append(name)
                if len(names) >= limit:
                    self.cast = names
                    return

        self.cast = names

    def to_dict(self) -> dict[str, Any]:
        """Convert to a dictionary representing defined fields."""
        res: dict[str, Any] = {}
        for f in fields(self):
            val = getattr(self, f.name)
            # Local validation stamps are valid only within this process.
            if f.name != "animez_review" and (val is not None or f.name == "subtitle_languages"):
                res[f.name] = val
        return res

    def items(self) -> Any:
        """Return dict-like items view."""
        return self.to_dict().items()

    def keys(self) -> Any:
        """Return dict-like keys view."""
        return self.to_dict().keys()

    def values(self) -> Any:
        """Return dict-like values view."""
        return self.to_dict().values()

    def update(self, other: dict[str, Any] | Meta) -> None:
        """Update attributes from a dictionary or another Meta instance."""
        if isinstance(other, Meta):
            for f in fields(other):
                val = getattr(other, f.name)
                setattr(self, f.name, val)
        else:
            for k, v in other.items():
                setattr(self, k, v)

    @staticmethod
    def tracker_name_aliases() -> dict[str, str]:
        """Expose the built-in tracker names accepted by runtime selection."""
        return dict(_TRACKER_ID_ALIASES)

    @staticmethod
    def canonical_tracker_name(tracker_name: str) -> str:
        """Return the canonical tracker name for an accepted alias."""
        normalized_name = tracker_name.upper()
        return _TRACKER_ID_ALIASES.get(normalized_name, normalized_name)

    @classmethod
    def resolve_trackers(cls, selected: object, trackers_remove: str | bool = False, *, defaults: object = ()) -> list[str]:
        """Resolve a selection in order. Only None requests the configured defaults."""
        values = defaults if selected is None else selected
        if isinstance(values, str):
            values = values.split(",")
        if not isinstance(values, Iterable):
            return []
        removed: set[str] = {cls.canonical_tracker_name(name.strip()) for name in trackers_remove.split(",")} if isinstance(trackers_remove, str) else set()
        names = (cls.canonical_tracker_name(value.strip()) for value in cast(Iterable[object], values) if isinstance(value, str) and value.strip())
        return list(dict.fromkeys(name for name in names if name not in removed))

    def trackers_for_prep(self, config: Mapping[str, Any]) -> list[str]:
        """An empty list after exclusions must not bring defaults back on a later pass."""
        selected = self.trackers if self.trackers or self.requested_trackers is not None else None
        return self.resolve_trackers(selected, self.trackers_remove, defaults=config.get("TRACKERS", {}).get("default_trackers"))

    def get_tracker_id(self, tracker_name: str) -> str | None:
        """Return the known torrent ID for a tracker."""
        key = self.canonical_tracker_name(tracker_name)
        value = self.tracker_ids.get(key)
        return str(value) if value is not None else None

    def set_tracker_ids(self, tracker_ids: Mapping[str, str | int]) -> None:
        """Persist tracker torrent IDs under their canonical tracker names."""
        normalized: dict[str, str] = {}
        for tracker_name, torrent_id in (self.tracker_ids or {}).items():
            normalized[self.canonical_tracker_name(str(tracker_name))] = str(torrent_id)
        for tracker_name, torrent_id in (tracker_ids or {}).items():
            key = self.canonical_tracker_name(str(tracker_name))
            value = str(torrent_id)
            normalized[key] = value
        self.tracker_ids = normalized

    def clear_tracker_id(self, tracker_name: str) -> None:
        """Forget a tracker torrent ID."""
        key = self.canonical_tracker_name(tracker_name)
        self.tracker_ids.pop(key, None)

    def get(self, key: str, default: Any = None) -> Any:
        """Get attribute value by name, returning default if not set or None."""
        try:
            val = getattr(self, key)
            return val if val is not None else default
        except AttributeError:
            return default

    def setdefault(self, key: str, default: Any = None) -> Any:
        """Get or set attribute default."""
        if self.get(key) is None:
            setattr(self, key, default)
        return getattr(self, key)

    def pop(self, key: str, default: Any = None) -> Any:
        """Remove an attribute and return its value (setting to default)."""
        val = self.get(key, default)
        # Reset to default
        for f in fields(self):
            if f.name == key:
                if f.default is not MISSING:
                    setattr(self, key, f.default)
                elif f.default_factory is not MISSING:
                    setattr(self, key, f.default_factory())
                else:
                    setattr(self, key, None)
                break
        else:
            setattr(self, key, None)
        return val

    def __contains__(self, key: str) -> bool:
        """Check if an attribute is set and is not None."""
        return hasattr(self, key) and getattr(self, key) is not None

    def __getitem__(self, key: str) -> Any:
        """Bracket read access for backwards compatibility during migration."""
        try:
            return getattr(self, key)
        except AttributeError:
            raise KeyError(key) from None

    def __setitem__(self, key: str, value: Any) -> None:
        """Bracket write access for backwards compatibility during migration."""
        setattr(self, key, value)

    def __delitem__(self, key: str) -> None:
        """Bracket delete access for backwards compatibility during migration."""
        self.pop(key)
