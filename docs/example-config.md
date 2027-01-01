# Upload Assistant `example_config.py` options

This document explains the configuration options found in `data/example_config.py`.

Upload Assistant loads configuration from its user-owned state directory: `%LOCALAPPDATA%\\Upload-Assistant\\data\\config.py` on Windows, `$XDG_DATA_HOME/Upload-Assistant/data/config.py` (normally `~/.local/share/Upload-Assistant/data/config.py`) on Linux, or `$UA_DATA_DIR/data/config.py` when overridden.

On the first run after upgrading, a legacy `data/config.py` in the checkout is **moved** to this location, so only one active configuration remains.

## How to use

- The Web UI creates the user config from `data/example_config.py` on first start and continues to the configuration page.
- The first CLI upload command creates the same file and stops. Edit the generated user-owned `config.py`, then run the command again.
- Help commands such as `ua --help` do not create configuration files.
- On later starts, missing general settings are added from `data/example_config.py`. Existing values and custom keys are never replaced or removed. `TRACKERS`, `TORRENT_CLIENTS`, `DEFAULT.metadata_cache_services`, and `DEFAULT.tag_overrides` are left untouched, including omitted sections and options. These contain user-selected entries and optional overrides; copying examples into them could change inherited behavior. Add new tracker/client options manually when needed. The legacy `embed_dupe_links` setting and omitted `USENET.pesto_obfuscation_mode` also retain their existing fallback behavior. When settings are added, the previous file is retained beside it as a timestamped `config.py.backup-*` file.
- Automatic updates require the `config` assignment to contain literal Python values. Configurations containing expressions continue to load normally, but are left unchanged with a warning because they cannot be migrated without executing user code.

If an earlier automatic update restored options you deliberately removed, restore the last good `config.py.backup-*` after installing the fix, preserving any later edits you want to keep. The updater does not remove existing entries automatically because it cannot distinguish restored examples from settings you chose yourself.

`DEFAULT.stats_enabled` controls collection of privacy-preserving daily aggregates for the Web UI Stats workspace. It defaults to `False`; setting it to `True` enables collection and display. Disabling it again hides existing statistics without deleting them.

`DEFAULT.history_enabled` controls the local upload history shown on the Web UI History page. It defaults to `True`. Each processed release is recorded when it finishes, with its name, path, external IDs, every tracker's result and link, and request matches; debug runs are not recorded. Setting it to `False` stops recording without deleting stored entries. `DEFAULT.history_retention_days` deletes entries older than that many days whenever a new one is recorded; `0` (the default) keeps them forever.

## Config file shape

The config is a Python dict named `config` with these top-level sections:

- `DEFAULT`: global behavior, metadata, screenshots, tool settings.
- `IMAGES`: static icon URLs used in some descriptions.
- `TRACKERS`: which trackers to upload to + per-tracker credentials/options.
- `TORRENT_CLIENTS`: qBittorrent/ruTorrent/etc client configuration.
- `USENET`: NNTP upload, archiving, parity, and verification settings.

Notes:

- Many numeric values are stored as strings (e.g. `"4"`, `"14000"`). Keep the same type unless you know a specific option is numeric.
- Tracker lists are usually a comma-separated string using tracker identifiers (e.g. `"BEYONDHD, AITHER"`).
- Each `TRACKERS.<NAME>.cli_alias` is a customizable, case-insensitive shorthand used only by `-tk` and `--trackers`. For example, `"CAPYBARABR": {"cli_alias": "cbr", ...}` lets you use `--trackers CBR`. Default tracker lists and other CLI options continue to use their existing names.

## How Upload Assistant uses this config (implementation context)

Upload Assistant is structured around a runtime `meta` dict.

At a high level:

1. The user-owned `data/config.py` is imported and read across the codebase.
2. `src/prep.py` builds and normalizes `meta` from the input path + CLI args + `config` defaults.
3. Tracker metadata is fetched via `src/get_tracker_data.py` / `src/trackermeta.py` and individual tracker modules under `src/trackers/`.
4. Screenshots are captured/optimized via `src/takescreens.py`.
5. Descriptions are assembled via `src/get_desc.py` (plus tracker-specific formatting overrides).
6. Torrents are created via `src/torrentcreate.py` and optionally injected into your client via `src/clients.py`.

Important gotchas:

- Some options are read at module import time (notably in `src/takescreens.py`). If you edit the user `config.py` while Upload Assistant is running, you may need to restart the process for changes to take effect.
- Many `DEFAULT` values are copied into `meta` during preparation, and later code reads `meta` rather than reading `config` again.
- Several settings can be overridden by CLI flags (or by `user-args.json` overrides when enabled).

---

## `DEFAULT` section

### Update notifications

- `update_notification` (bool): Print a notice when an update is available.
- `verbose_notification` (bool): Print the changelog when an update is available.
- `update_notification_cache_hours` (number, default `4`): Reuse a successful update check for this many hours. Set `0` to check every run.

### Metadata APIs

- `tmdb_api` (str, required): TMDb API key. Get it from https://www.themoviedb.org/settings/api
- `ggn_api_key` (str): Optional read-only GazelleGames API key used to enrich game metadata. It can alternatively be supplied through the `GGN_API_KEY` environment variable.
- `btn_api` (str): BTN API key (used to fetch BTN details).

### Image host selection (priority list)

Order matters: `img_host_1` is primary, later hosts are fallbacks.

- `img_host_1`..`img_host_5` (str): Image host names. Valid examples include `catbox`, `freeimage`, `imgbb`, `imgbox`, `pixhost`, `lensdump`, `ptscreens`, `onlyimage`, `dalexni`, `zipline`, `midnightscene`, `passtheimage`, `seedpool_cdn`, `utppm`, `lostimg`.
- `smart_image_host_selection` (bool, default `true`): Before uploads begin, prefer the first configured host accepted by every selected tracker that declares an image-host policy. Set it to `false` to retain the former per-tracker selection behavior. If there is no common host, normal per-tracker fallback and rehosting behavior is retained.
- `image_upload_concurrency` (int): Maximum number of image uploads running at once. Set to `0` to use the image host default.
- `image_upload_delay` (float): Minimum delay in seconds between starting image uploads.

### Image host credentials

- `catbox_userhash` (str): Optional Catbox userhash. Leave blank for anonymous uploads.

- `imgbb_api` (str): API key for imgbb.
- `freeimage_api` (str): API key from your own freeimage.host account. Uploads are public and the host does not guarantee they stay online.
- `lostimg_api` (str): API key for lostimg.
- `lensdump_api` (str): API key for lensdump.
- `ptscreens_api` (str): API key for ptscreens.
- `onlyimage_api` (str): API key for onlyimage.
- `dalexni_api` (str): API key for dalexni.
- `passtheima_ge_api` (str): API key for passtheimage.
- `zipline_url` (str): Zipline upload endpoint, for example `https://zipline.example.com/api/upload`.
- `zipline_api_key` (str): Zipline API key.
- `midnightscene_api_key` (str): MidnightScene Zipline API token. Retrieve it from the account menu's **Copy token** button or **Settings > User**; never share it.
- `seedpool_cdn_api` (str): Seedpool CDN API key.

### Description extras

Detailed documentation on how description layout settings work and affect description building can be found in [description-builder.md](https://github.com/wastaken7/Upload-Assistant/blob/development/docs/description-builder.md).

- `add_logo` (bool): Add a TMDb logo image at the top of the description.
- `logo_size` (str): Logo size (example default: `"300"`).
- `logo_language` (str): ISO 639-1 language code for logo selection (fallback to English).
- `audible_domain` (str): Optional Audible marketplace domain used to link and look up audiobook ASINs, for example `audible.com.br`. The per-upload `--audible-url` argument overrides it. Without either, Audible is not queried.
- `episode_overview` (bool): Add episode overview text to description.

Implementation notes:

- These are primarily consumed by the description builders (for many trackers via `src/get_desc.py`, and for some trackers via tracker-specific modules in `src/trackers/`).
- `logo_language` influences which TMDb logo is requested; if not available, English is used.
- `add_logo` is a [per-tracker overridable setting](#tracker-overridable-settings).
- `episode_overview` is a [per-tracker overridable setting](#tracker-overridable-settings).

### Screenshots

- `screens` (str): Number of screenshots to capture.
- `cutoff_screens` (str): If at least this many screenshots already exist (e.g. pulled from a description), skip capturing/uploading more.
- `thumbnail_size` (str): Thumbnail width for hosts that support `[img=WIDTH]` (default `"350"`).
- `screens_per_row` (str): Screenshots per row in description (only for some trackers).
- `frame_overlay` (bool, default `False`): Master switch for screenshot labels. Individual selections are kept when explicitly configured.
- `overlay_frame_number`, `overlay_frame_type`, `overlay_timestamp`, `overlay_tonemapped` (bool, default `False`): Choose each label independently. The Tonemapped label appears only when tone mapping occurred.
- `overlay_text_size` (str or int, default `"18"`): Overlay text size from `1` to `100`, scaled with resolution. VapourSynth rounds to whole font-scale steps.
- `overlay_position` (str, default `"left"`): Place labels at the top-left (`"left"`) or top-right (`"right"`).
- `overlay_layout` (str, default `"stacked"`): Use separate lines (`"stacked"`) or a compact row separated by bullets (`"single_line"`).
- `scale_screenshots_for_par` (bool): When `False` (the default), preserve MediaInfo's coded dimensions. Set to `True` only to apply pixel-aspect-ratio correction for non-square-pixel sources; this can change a PNG from `1920x1040` to `1924x1040`.
- `scale_dvd_screenshots_for_par` (bool): Apply PAR scaling to DVD screenshots and automatically captured DVD menus. Defaults to `True` for display-corrected dimensions; set to `False` to preserve coded dimensions. This setting is independent of `scale_screenshots_for_par`.
- `dvd_screenshot_timeout` (int): Maximum seconds per DVD screenshot attempt or single-pass VOB batch (default `1800`). Increase it for slow storage or long titles. Long-running attempts report their status every 30 seconds; timed-out FFmpeg processes are terminated and incomplete images are removed. Without a matching seekable DVD title, screenshots share one sequential decoding pass instead of repeatedly decoding from the beginning for each image.

See the [frame and screenshot overlay guide](screenshot-overlays.md) for help configuring **Frame Number, Frame Type, Timestamp and Tonemapped labels**. It includes images of stacked and single-line overlays, a copyable config example and guidance for existing configs.

Implementation notes:

- Screenshot capture/reuse logic is in `src/takescreens.py`. In particular, `cutoff_screens` is used to decide whether existing images in `meta['image_list']` are “enough” to skip taking new screenshots.
- `thumbnail_size` and `screens_per_row` affect how screenshot BBCode is rendered in descriptions (see `src/get_desc.py`).
- Active frame-number or frame-type labels trigger extra probing work to collect frame information (slower). Active overlays can affect which tonemapping pipeline is used.

### HDR tonemapping

- `tone_map` (bool): Tonemap HDR/DV+HDR screenshots.
- `use_libplacebo` (bool): Use libplacebo-based tonemapping when available.
- `ffmpeg_is_good` (bool): Skip compatibility check (assume your ffmpeg supports libplacebo).
- `ffmpeg_warmup` (bool): Skip “warming up” libplacebo.
- `ffmpeg_compression` (str): ffmpeg screenshot compression level (`0`–`9`).
- `algorithm` (str): Tonemap algorithm (e.g. `mobius`).
- `desat` (str): Tonemap desaturation value.
- `tonemapped_header` (str): BBCode header inserted above screenshots when tonemapping occurred.

Implementation notes:

- Tonemapping decisions happen in `src/takescreens.py` based on `meta['hdr']` and `tone_map`.
- `algorithm`/`desat` are used for the non-libplacebo tonemap filter path.
- `tonemapped_header` is inserted by `src/get_desc.py` (and is a [per-tracker overridable setting](#tracker-overridable-settings)).

### Performance / multiprocessing

- `process_limit` (str): Max number of screenshot optimization processes.
- `threads` (str): Thread limit per process during image optimization.
- `ffmpeg_limit` (bool): Limit CPU usage when running ffmpeg.
- `add_dynamic_hdr_plot` (bool): Generate and add Dolby Vision/HDR10+ metadata plots when dynamic metadata is detected, plus the Dolby Vision RPU summary in a spoiler. The required tools download automatically on first use. Extraction reads each selected video file in full and can take a while for large releases.
- `dynamic_hdr_plot_header` (str): BBCode header used above dynamic HDR plots.
- `dynamic_hdr_plot_max_files` (int): Maximum video files to plot for a multi-file release (default: `1`).

Implementation notes:

- These are most visible during screenshot capture/optimization (`src/takescreens.py`). Lower them on shared/limited systems.

### Packs (season packs / multi-disc)

- `multiScreens` (str): Screenshots per disc/episode when uploading packs to supported sites.
- `pack_mediainfo` (bool): With `multiScreens` set to 0, still list each later episode/file with its MediaInfo (screenshots only for the first). Can be set per tracker.
- `pack_thumb_size` (str): Thumbnail width for pack screenshots.
- `charLimit` (str): UNIT3D season-pack description character limit cutoff.
- `fileLimit` (str): Files to include before grouping additional files into spoiler blocks.
- `processLimit` (str): Absolute limit on processed files in packs.

Implementation notes:

- Pack description assembly and character limits are enforced in `src/get_desc.py`.
- `charLimit` exists because some UNIT3D sites have strict description length limits.

### Description formatting hooks

These can be [overridden per-tracker](#tracker-overridable-settings) by adding the same key inside that tracker’s config block.

- `custom_description_header` (str): BBCode header added at top of description section.
- `screenshot_header` (str): BBCode header added above screenshots.
- `hide_screenshot_header_if_only_section` (bool): Hide the generated image-section header when it is the only one rendered (default `True`). Applies to screenshots, disc menus, audio spectrograms and dynamic HDR plots. Logos, text and signatures do not count; tone-mapping notices are preserved. Set to `False` to always keep these headers.
- `disc_menu_header` (str): BBCode header added above disc menu screenshots (discs only).
- `audio_spectrogram_header` (str): BBCode header added above audio spectrograms.
- `dynamic_hdr_plot_header` (str): BBCode header added above dynamic HDR metadata plots.
- `image_tag_whitelist` (list[str]): Tracker-specific screenshot attributes required by this tracker. Every listed tag must be present; this setting is read from the tracker block and is not inherited from `DEFAULT`.
- `image_tag_blacklist` (list[str]): Tracker-specific screenshot attributes rejected by this tracker. Any listed tag excludes the image; this setting is read from the tracker block and is not inherited from `DEFAULT`.
- `tonemapped_header` (str): BBCode header added for tone-mapped releases.
- `custom_signature` (str): BBCode signature appended at bottom of description.
- `tag_overrides` (dict): Per-release-group overrides for description presentation settings. The
  group key is matched against `meta.tag` case-insensitively and may be written
  with or without its leading hyphen. A tracker-level `tag_overrides` entry has
  precedence over a `DEFAULT` entry; unspecified fields use their normal
  tracker/default value. `None` inherits the next source; `False` and `0`
  are explicit overrides. Priority per field: tracker group, DEFAULT group,
  ordinary tracker setting, ordinary DEFAULT setting.

  In addition to the text fields above, supported options are:
  `thumbnail_size`, `screens_per_row`, `pack_thumb_size`, `multiScreens`,
  `logo_size`, `bluray_image_size`, `episode_overview`, `add_logo`,
  `full_mediainfo`, `add_bluray_link`, `use_bluray_images`,
  `add_audio_spectrogram`, `add_dynamic_hdr_plot`, and
  `hide_screenshot_header_if_only_section`. Numbers may be integers or
  numeric strings. Image sizes (`thumbnail_size`, `pack_thumb_size`,
  `logo_size`, `bluray_image_size`) must be at least 1; `screens_per_row`
  and `multiScreens` also accept 0. Clearing an image-size override in the
  editor restores a positive inherited value, or 1 if none is available.
  Booleans may be Python booleans or boolean strings.

  These overrides control description rendering. Images and episode data
  must already be available from preparation; enabling a rendering option
  does not generate or fetch missing assets. Explicit command-line flags
  and tracker-specific formats/limits retain their existing behavior.
  For example, TorrentLeech still uses two screenshots per row and its
  fixed thumbnail width. Tracker limits (`charLimit`, `fileLimit`,
  `processLimit`) are not release-group overrides.

  Default overrides apply to every tracker that supports the description field:

  ```python
  config = {
      "DEFAULT": {
          "tag_overrides": {
              "MyAwesomeGroupTag": {
                  "custom_signature": "[center]Group signature[/center]",
                  "screenshot_header": "[h2]Group screenshots[/h2]",
                  "thumbnail_size": "400",
                  "screens_per_row": "3",
                  "episode_overview": False,
              },
          },
      },
  }
  ```

  Tracker overrides apply only to that tracker and take precedence over the
  `DEFAULT` entry for the same group and field:

  ```python
  config = {
      "TRACKERS": {
          "AITHER": {
              "tag_overrides": {
                  "MyAwesomeGroupTag": {
                      "custom_signature": "[center]AITHER group signature[/center]",
                      "disc_menu_header": "[h2]AITHER group menus[/h2]",
                  },
              },
          },
      },
  }
  ```

### Torrent client integration

- `default_torrent_client` (str): Name of the client config to use (matches a key under `TORRENT_CLIENTS`, e.g. `"qbittorrent"`).
- `skip_auto_torrent` (bool): Skip automated torrent searching in your qBitTorrent client.
- `skip_auto_torrent_personalrelease` (bool): Also skip automated torrent searching when the upload is a personal release.

Implementation notes:

- Client injection/search behavior is centralized in `src/clients.py`.
- `skip_auto_torrent` affects whether Upload Assistant tries to find matching torrents in your client for reuse/dupe checking.

### UX / safety toggles

- `sfx_on_prompt` (bool, default `True`): Play a bell before release confirmation. CLI runs use the terminal bell; WebUI runs play the sound in the browser after clicking Execute. Allow site audio and keep the tab unmuted. Fully unattended runs skip the sound along with confirmation.
- `webui_keep_uploads_on_disconnect` (bool, default `True`): Keep a WebUI upload running after its browser tab closes, reloads, or loses the connection. Reopen the WebUI to see its tab again. Set to `False` to kill an upload as soon as its tab disconnects.
- `webui_unattended_prompt_timeout` (number, default `60`): Minutes a WebUI upload may wait at an unanswered prompt while no browser is connected before it is killed. Set `0` to wait indefinitely.
- `embed_links` (bool): Set true to embed terminal links using terminal hyperlinks (OSC 8). Set false to display the full raw URLs. `embed_dupe_links` remains supported temporarily as a deprecated alias.
- `tracker_pass_checks` (str): Minimum number of trackers that must pass checks to continue upload.
- `use_largest_playlist` (bool): Always use the largest Blu-ray playlist without prompting.
- `tracker_description_mode` (str, required): Import policy for other tracker releases: `ids`, `images`, `text`, or `text_and_images`.
- `tracker_search_concurrency` (int): Maximum number of tracker IDs queried concurrently; default `4`.
- `tracker_comment_only` (bool, default `True`): Only query tracker metadata when a torrent ID was obtained from a client comment or supplied with `--tracker-id`; disables filename-based tracker searches. Set `False` to re-enable filename-based tracker searches.

Implementation notes:

- `tracker_pass_checks` is used to determine how many trackers must pass early validation before continuing (see `upload.py`).
- `tracker_description_mode` is the only configuration that controls imported tracker description text and screenshots. `--onlyID` temporarily forces `ids` for that execution.
- `tracker_comment_only` does not disable explicit IDs supplied through `--tracker-id`.
- See [Importing IDs and Descriptions from Other Trackers](tracker-metadata-import.md) for the full workflow, supported source trackers and troubleshooting.

### Sonarr / Radarr integration

- `use_sonarr` (bool): Enable Sonarr searching.
- `sonarr_url` (str): Sonarr base URL.
- `sonarr_api_key` (str): Sonarr API key.
- `sonarr_url_1` … `sonarr_url_3` / `sonarr_api_key_1` … `sonarr_api_key_3` (str): Up to three optional additional Sonarr instances.

- `use_radarr` (bool): Enable Radarr searching.
- `radarr_url` (str): Radarr base URL.
- `radarr_api_key` (str): Radarr API key.
- `radarr_url_1` … `radarr_url_3` / `radarr_api_key_1` … `radarr_api_key_3` (str): Up to three optional additional Radarr instances.

### Prowlarr Credential Fallback

- `prowlarr_url` (str): Optional Prowlarr base URL. Set this together with `prowlarr_api_key` to retrieve supported tracker credentials at the start of each run.
- `prowlarr_api_key` (str): Optional Prowlarr API key. Credentials retrieved from Prowlarr remain in memory and only fill missing local values.

The integration supports API-key and raw-cookie fields exposed by enabled Cardigann indexers. Prowlarr masks some native-indexer secrets as `********`; UA ignores those values. Local API keys and cookie files take precedence.

UA queries configured instances in order, starting with the unsuffixed primary instance and then continuing through suffixes `_1`, `_2`, and `_3`. Optional instances are omitted by default and can be added from the WebUI when needed.

### Torrent creation

- `mkbrr` (bool): Use mkbrr for torrent creation.
- `mkbrr_threads` (str): Worker thread count for hashing ("0" = auto).

Implementation notes:

- `mkbrr`/`mkbrr_threads` are copied into `meta` during prep (`src/prep.py`) and applied during torrent creation (`src/torrentcreate.py`).
- If mkbrr fails, Upload Assistant falls back to the internal `torf` torrent builder.

### User overrides

- `user_overrides` (bool): Use argument overrides from `data/templates/user-args.json`.

Implementation notes:

- When enabled, overrides are loaded and applied in `src/apply_overrides.py`.
- Overrides are matched primarily by TMDb ID (and optionally by “other IDs” like IMDb/TVDb), then translated into the same internal `meta` flags used by CLI args.
- Read the notes at the top of the example overrides.

### Metadata enrichment / matching

- `ping_unit3d` (bool): Try to infer region/distributor IDs from existing torrents and Unit3D sites.
- `get_bluray_info` (bool): Fetch disc metadata from bluray.com (requires IMDb ID).
- `add_bluray_link` (bool): Add bluray.com link to description (requires `get_bluray_info`).
- `use_bluray_images` (bool): Add bluray.com cover/back/slip images to description (requires `get_bluray_info`).
- `bluray_image_size` (str): Width for bluray.com cover images.
- `bluray_score` (float): Minimum score to consider bluray.com release a match.
- `bluray_single_score` (float): Relaxed score threshold if only one bluray.com release exists.

Implementation notes:

- `ping_unit3d` is used for BDMV discs in `src/prep.py` and calls `ping_unit3d` in `src/get_tracker_data.py` to try and fill in missing region/distributor details.
- bluray.com integration is orchestrated from `src/prep.py` and implemented in `src/bluray_com.py`; `bluray_score` thresholds decide whether an auto-match is accepted.

### Custom hooks

See [Custom Upload Hooks](custom-hooks.md) for examples and the refusal protocol. All four hook lists default to empty. Only enable scripts you trust.

- `pre_upload_hooks` (list[str]) runs Python scripts in `STATE_DIR/custom_hooks` after metadata confirmation. Each receives JSON on standard input. A nonzero exit, error or timeout skips the release and the queue continues.
- `pre_upload_inprocess_hooks` (list[str]) runs sync or async `before_upload(meta, config)` callbacks after the subprocess checks. Return `None` or `True` to allow, or a refusal reason to skip. These hooks have no timeout.
- `pre_upload_hook_timeout` (number) sets a positive time limit in seconds per subprocess check. The default is 60 seconds.

- `post_upload_hooks` (list[str]) runs scripts from the same folder after each item's upload flow. Each receives final metadata as JSON on standard input and its output appears in the terminal.
- `post_upload_inprocess_hooks` (list[str]) runs `on_upload_finished(meta, config)` with deep copies of the metadata and configuration. These hooks can use the project logger directly.
- `post_upload_hook_timeout` (number) sets a time limit in seconds per subprocess post-upload hook. The default is 30 seconds. A failed hook does not change the upload result.

### Logging / output

- `notifications_enabled` (bool, default `False`): Send alerts to the configured notification services. See [Notifications](notifications.md).
- `notification_events` (list[str]): Events to send: `upload_success` (not sent in `--debug` runs), `upload_failed`, `dupes_found` and `waiting_for_input` (WebUI and `--unattended --unattended-confirm` runs only).
- `notification_timeout` (number, default `10`): Maximum seconds for each alert request, up to 30. Alerts are sent in the background and never affect the upload.
- `notify_discord_webhook_url` (str): Discord webhook URL.
- `notify_telegram_bot_token` / `notify_telegram_chat_id` (str): Telegram bot token and the chat to send to.
- `notify_ntfy_server` / `notify_ntfy_topic` / `notify_ntfy_token` (str): ntfy server (default `https://ntfy.sh`), topic, and optional access token.
- `notify_pushover_user_key` / `notify_pushover_app_token` (str): Pushover user key and application API token.
- `show_upload_duration` (bool): Print how long each tracker upload took.
- `print_tracker_messages` (bool): Print tracker API messages returned during upload.
- `print_tracker_links` (bool): Print direct torrent links after upload.
- `inject_delay` (int): Delay (in seconds) before injecting the torrent to allow the tracker to register the hash and avoid 'unregistered torrent' errors.

Implementation notes:

- `inject_delay` is a [per-tracker overridable setting](#tracker-overridable-settings).

### Requests / predb / cross-seeding

- `search_requests` (bool): Search for matching requests on supported trackers.
- `check_predb` (bool): Also search predb for scene releases.
- `prefer_max_16_torrent` (bool): Prefer torrents with piece size <= 16 MiB when searching existing torrents.
- `cross_seeding` (bool): Enable cross-seed suitable torrents found during dupe checking.
- `cross_seed_check_everything` (bool): Cross-seed check all configured trackers even if not selected.

Implementation notes:

- Request searching is implemented per-tracker (for example, several tracker modules check `search_requests` before running request queries).
- `check_predb` is used by the scene-name logic (`src/is_scene.py`) as a fallback when SRRDB does not find a match.
- `prefer_max_16_torrent` affects how existing torrents are chosen from your client (`src/clients.py`).

---

## `IMAGES` section

Static icon images used in some description layouts (notably ALPHARATIO DB link icons):

- `imdb_75`, `tmdb_75`, `tvdb_75`, `tvmaze_75`, `mal_75`

---

## `TRACKERS` section

### `default_trackers`

A comma-separated list of tracker identifiers to upload to by default.

Example:

```python
"default_trackers": "BEYONDHD, AITHER"
```

### Per-tracker blocks

In the WebUI's **Tracker-Specific DEFAULT Overrides**, untick a field and save to
inherit its current `DEFAULT` value. The tracker setting stays in `config.py` as
`None` (for example, `"add_logo": None`), so automatic configuration updates keep
that choice. Later changes to `DEFAULT` also apply to inherited fields. Tick the
field to save a tracker-specific value instead. `False`, `0`, and an empty text
override are explicit values, not the `None` inheritance marker. Matching
release-group text overrides still take precedence.

Each tracker identifier (e.g. `"AITHER"`, `"BLUTOPIA"`) contains a dict of settings.

Common keys you will see:

- `link_dir_name` (str): Custom folder name used when linking content (instead of the tracker identifier).
- `use_for_search` (bool): Enable tracker API usage for automatic ID searching/description parsing (some trackers only). (Legacy name: `useAPI`)
- `api_key` (str): Tracker API key (UNIT3D-style trackers commonly use this).
- `announce_url` (str): Tracker announce URL (often contains `<PASSKEY>` placeholders).
- `anon` (bool): Upload anonymously when supported.
- `modq` (bool): Send uploads to moderator queue when supported.
- `draft` / `draft_default` (bool/str): Save to drafts when supported.

Implementation notes:

- If the exmaple-config does not contain the option for a tracker, then the tracker does not support that specific config option.

Some trackers authenticate via cookies instead of an API key.
If comments in `example_config.py` mention cookies, they are typically expected as a Netscape cookie file.

### How to Export Cookies

If the tracker configuration in `example_config.py` mentions cookies, they must be exported in Netscape format and placed in:

- `data/cookies/<TRACKER>.txt` (e.g., `data/cookies/MAKINGOFF.txt` or `data/cookies/AVISTAZ.txt`)

#### Step-by-Step Guide:

1. **Install a Cookie Export Extension:**
   - **Firefox:** Use [Export Cookies](https://addons.mozilla.org/en-US/firefox/addon/export-cookies-txt/).
   - **Chrome / Chromium-based browsers:** Use an extension like [Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/cclelndahbckbenkjhflpdbgdldlbecc) or similar.
2. **Log in to the Tracker:**
   - Open your browser, navigate to the tracker's website, and log in to your account.
3. **Export the Cookies:**
   - Click the extension icon.
   - Choose to export cookies for the active tab/domain in **Netscape** format.
4. **Save the File:**
   - Save or move the exported text file into the `data/cookies/` folder inside your Upload-Assistant directory.
   - By default, name the file after the tracker (e.g., `MAKINGOFF.txt` or `AVISTAZ.txt`).

> [!NOTE]
>
> - **BJ-Share:** Two-factor authentication (2FA) must be enabled in your profile settings; otherwise, your session cookies will expire fairly quickly.
> - **HDTorrents:** Keep in mind that changing the site domain requires exporting the cookies again from the new domain.

### `MANUAL`

- `filebrowser` (str): If set, use your own Filebrowser link instead of uploading a file to uguu.se for manual uploads.

---

## `TORRENT_CLIENTS` section

This section defines one or more torrent clients. The name of each client block is referenced elsewhere (for example by `DEFAULT.default_torrent_client`).

- "qbittorrent" is an example of a torrent client name.
- IMPORTANT: do not change the torrent_client attribute, for example `"torrent_client": "rtorrent",` or `"torrent_client": "qbit",`

Security note: these settings can allow the app (and the Web UI) to interact with your torrent client. Do not expose your client’s Web UI to the public internet.

### qBittorrent (`torrent_client: "qbit"`)

Typical keys:

- `qui_proxy_url` (str): Optional. [qui reverse proxy](https://getqui.com/docs/features/reverse-proxy) URL for qBittorrent. Create a **Client Proxy API Key** in qui (**Settings → Client Proxy Keys**): name the client (e.g. "Upload Assistant"), choose the qBittorrent instance, then copy the generated proxy URL. Use the **full** URL, e.g. `http://localhost:7476/proxy/<client-api-key>`. The instance is fixed by the key you create.
- `enable_search` (bool): Search client for existing torrents to reuse hashes. NOTE: independant of auto_torrent_searching
- `qbit_url` / `qbit_port` (str): Web UI host/port.
- `qbit_user` / `qbit_pass` (str): Credentials.
- `qbit_api_key` (str): Optional. API Key to authenticate using stateless API Key authentication (qBittorrent v5.2.0+). When set, `qbit_user` and `qbit_pass` are ignored.
- `super_seed_trackers` (list[str]): Trackers to enable super-seeding on.
- `use_tracker_as_tag` (bool): Tag torrents with the tracker identifier.
- `qbit_tag` / `qbit_cat` (str): Tag/category for uploaded torrents.
- `qbit_cross_tag` / `qbit_cross_cat` (str): Tag/category applied when UA adds a cross-seed torrent. When empty, the normal qBittorrent tag/category rules apply.
- `content_layout` (str): qBittorrent content layout for every torrent added through this client. Use `"Original"`, `"Subfolder"`, or `"NoSubfolder"` (default `"Original"`).
- `linking` (str): `"symlink"`, `"hardlink"`, or empty to disable.
- `allow_fallback` (bool): Fallback to original path injection if linking fails, including when no `linked_folder` matches the content's drive.
- `linked_folder` (list[str]): Destination folder(s) for linked content. This is the top level directory that will contain the linked content.
- `local_path` / `remote_path` (list[str]): Local/remote path mapping (docker/seedbox), matched case-insensitively. Local path is how UA sees the content, remote path is how the client sees the content.
- `match_existing_content` (str): For a client that seeds its own copy of your files, such as a seedbox. Before adding, UA looks in this client for a complete torrent holding the same files (names and sizes) and seeds the new torrent from that torrent's folder, without path mapping or linking. `"prefer"` uses that copy when found and otherwise the path mapping; `"require"` adds the torrent to this client only when such a copy is found. Empty (default) always uses the path mapping. See [Seeding From a Second Client (Seedbox)](seeding-from-a-second-client.md).
- `link_dir_name` (str): Optional single directory name for linked content. Path separators, parent traversal, absolute paths, and Windows drive/device names are rejected.
- `torrent_storage_dir` (str, optional): Only needed if API searching doesn’t work. Falls back to search the client storage directory for existing torrents.

For bandwidth-control connection requirements and workflow settings, see [Upload Order and qBittorrent Bandwidth Control](upload-order-and-bandwidth-control.md).

### ruTorrent / rTorrent

- `rtorrent_url` (str): ruTorrent HTTPRPC endpoint URL (often includes credentials).
- `torrent_storage_dir` (str): Session folder path.
- `rtorrent_label` (str): Optional label.
- `linking`, `allow_fallback`, `linked_folder`, `local_path`, `remote_path`: similar meaning as qBittorrent.

### Deluge

- `deluge_url`, `deluge_port`, `deluge_user`, `deluge_pass`
- `torrent_storage_dir`
- `local_path` / `remote_path`

### Transmission

- `transmission_protocol` (str): `http` or `https`
- `transmission_username` / `transmission_password`
- `transmission_host` / `transmission_port`
- `transmission_path` (str): RPC path (default example: `/transmission/rpc`)
- `torrent_storage_dir`, `transmission_label`
- `local_path` / `remote_path`

### Watch folder

- `watch_folder` (str): Path to a watch folder where `.torrent` files should be dropped.

---

### Tracker overridable settings

Tracker overridable settings are settings inside each tracker config dictionary that override the values in DEFAULT. Edit them through the WebUI's **Tracker-Specific DEFAULT Overrides** or directly in `config.py`. Set a tracker setting to `None` to inherit DEFAULT while keeping the setting in the file.

Example:

```python
config = {
    "DEFAULT": {
        "custom_signature": "This is my signature for ALL trackers",
    },
    "TRACKERS": {
        "AITHER": {
            "custom_signature": "This is my signature ONLY for AITHER",
        },
    },
}
```
