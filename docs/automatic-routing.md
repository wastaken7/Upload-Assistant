# Automatic torrent routing

Routing is optional and off by default. It selects where Upload Assistant adds a completed upload or cross-seed. Tracker uploads and the existing source metadata and base torrent search settings stay independent.

## Connect Qui

1. In Qui, create a **native API key** with **Instances read** and **Torrents write**. Limit it to the qBittorrent instances UA should see. Torrents write is a broad permission. Keep the key private. HTTPS is required except on localhost and loopback IP addresses.
2. Open **Torrent Clients → Automatic torrent routing** in the WebUI. Enter the server URL, including any base path, without `/api` or a proxy key. Enter the native key and select **Refresh instances**.
3. Check one or more media types per card. Open **Instance defaults** to set labels and paths. Each selected type has overrides and optional filters. Use **Inherit** to use the instance settings or **Clear** to omit a label.
4. Use **Preview a route** to simulate the rules. Turn on **Enable routing** and select **Save Config**. Drafts survive tab changes. Review any overlap warnings before saving.

Discovery uses `GET /api/instances` and keeps assignments by ID across renames. New instances start unassigned. Refresh shows offline instances and saved IDs that disappeared or are no longer authorized. Use **Remove card** for retired assignments. Switching servers in the editor starts with unassigned native cards because IDs are local to each server. Changing the address or CA file requires entering the key again. For a private CA, supply the absolute PEM path on the UA host under **Advanced connection settings**. Certificate verification stays enabled.

The installed server must expose its version and the Swagger schema behind `/api/docs` at `/api/openapi.json`. UA checks list, export, files, add options, recheck and resume support. Discovery tests torrent read access when an instance is online. Write permission is enforced on export or add. A denied operation holds injection.

To use a direct qBittorrent connection or a legacy Qui proxy, configure it as a named client first. Assign its card instead of assigning the same instance through both connections. A named-only setup can leave the Qui URL and key empty. If you enable qBittorrent bandwidth control, it still uses the named default qBittorrent client.

## How a route is chosen

- `--no-seed` and `--client none` skip injection. An explicit client or comma-separated list takes precedence, for example `--client qui:7` or `--client movies,archive`. Manual qBittorrent selections still require a safe payload and respect tracker exclusions.
- WebUI uploads and client recovery can select a native Qui instance only if it has a saved routing card. Discovery alone does not grant access. An operator running the CLI directly can still select an accessible native ID without a card.
- Movies, TV, sports, fan restorations, books and audiobooks, games, music and adult video use UA's categories and sports detection. When the anime flag is set, Anime overrides **both Movies and TV** when its filters match. For Radarr handling all movies and Sonarr handling all series, leave Anime unchecked on every card. Anime movies then follow Movies, and anime series follow TV. To handle anime series separately, restrict the Anime rule to their series folder. Preview a movie and a TV episode with Anime checked to confirm both routes.
- Optional filters match a tracker, local path prefix, or a verified source torrent's tag and category. The highest matching integer priority wins. The default is zero. Ties, missing matches, unavailable configured clients, conflicting owners and tracker `client_to_skip` exclusions hold injection. Use stable names such as `qui:7` for exclusions.
- Before posting, automatic routing checks the prepared torrent, ownership and placement. A conflict reports the existing owner, selected client and media type. Affected trackers are marked failed **before posting**. Other eligible trackers can continue. If the same release would be split across clients, UA holds the conflicting uploads.
- In Results, review the hold, choose a verified client next to **Retry**. Leave **Automatic** selected to recheck the same rules. A change to saved routing policy requires an explicit client for that prepared release. If you disable routing after preparation, automatic retries stay on hold. Choose a named client or restore the original routing settings to use Qui. **Retry all failed** offers only clients shared by all failed trackers. From the CLI, retry only the affected trackers with `--trackers TRACKER --client qui:7`. An explicit client bypasses automatic selection. UA checks the selected qBittorrent destination before posting and verifies the payload and placement again at injection.
- UA checks ownership again at injection because conditions can change after preflight. If injection is held after the tracker accepts the upload, UA reports the hold in the log and WebUI and keeps the tracker marked successful. Avoid resubmitting an already successful tracker upload.
- For failed trackers, the session retry API accepts a `client` override with one or more comma-separated configured names or Qui IDs. Omitting the field keeps the original selection. Sending `"client": ""` selects **Automatic** and clears any earlier override. This requires routing to be enabled. Switching modes keeps pending submissions for the same client so that a retry cannot submit the same add twice while it is unconfirmed.
- Each prepared release keeps a policy fingerprint and subsequent decisions in `tmp/<release>/torrent-routing.json`. The policy includes storage mappings and endpoints of other clients that could own the payload. A retry rechecks the policy, payload, target and hash. A stale automatic decision requires explicit selection. Existing complete hashes are left alone.
- After preflight passes, UA reserves the automatic destination before posting. Concurrent runs of the same prepared release share this reservation, even if a tracker later rejects an upload. A conflicting automatic route holds. After deliberately removing an acknowledged torrent, confirm the hash is absent, wait at least two minutes from submission and retry injection with the same explicit client. UA checks the hash again before replacing the missing add. Avoid repeating a successful tracker upload.

## Resume a pending client add

If a tracker accepted a normal upload and the client add is still pending, run `ua "/media/Film.mkv" --retry-injection TRACKER` with the original release path and the tracker short name. If you selected a client explicitly, add `--client NAME` for that same destination. Run once per pending client. This command skips upload preparation and tracker submission. A tracker with a post-add release hook can still check that the seed is running.

You can also put `"/media/Film.mkv" --retry-injection TRACKER` on its own line in a text queue. Use the original path and run from the same directory if the path was relative. If recovery fails or the tracker argument is missing, UA leaves that line pending, continues the queue and exits with a nonzero status. Both `--debug` and `DEFAULT.debug` block recovery. Confirmation edits and `user-args.json` overrides cannot switch an upload into recovery.

UA saves tracker acceptance before handing a routed upload to the client. If a torrent is queued, wait for it to start seeding before retrying. For a pending AmigosShare release, UA keeps the recovery record until the site confirms publication. If the release check was interrupted, recovery checks the original seed again without re-adding or restarting it. If the site requires moderation, follow the instructions on the tracker.

Keep the release's `meta.json`, tracker torrent and routing journal together in the original temporary directory. Recovery requires the saved successful upload and a pending add with the same endpoint, hash and placement. For a deliberately removed add, wait at least two minutes and supply the original client explicitly. If the client response was lost and the torrent appeared, verify it manually.

UA attaches a unique temporary `ua-pending-…` tag to each routed torrent it may start. It checks the tag and qBittorrent's addition time before starting the torrent, then removes the temporary tag. Leave the tag in place while recovery is pending. A missing tag, changed addition time or unconfirmed submission requires manual review. If cleanup fails after verification, remove the temporary tag in the client.

## Storage and cross-seeds

Leave both path fields empty when UA and the client see the same absolute paths. Otherwise, enter one absolute path per line in matching order. For example, map `/mnt/films` to `/data/films` only when they refer to the same storage. The longest matching root wins. If a release folder has its own mapping, UA can use that folder directly with `NoSubfolder`. If the mapped files cannot share one client layout, UA holds the upload. Mapping never moves files. The preview shows the planned link directory or explains when placement depends on an existing copy. It cannot verify remote mounts.

With shared storage, UA checks the selected client by hash when rules identify a single destination. It checks competing instances for owners on each add. Qui can narrow this lookup by content path. Source-dependent rules, ambiguous mappings and unsupported filters still use fresh inventories.

UA checks the local torrent manifest and compares complete client files at mapped paths. It can seed a pack in place even when the root directory has a different name. Optional hardlinks or symlinks need an existing link directory visible through the mapping. Hardlinks require the same filesystem. UA accepts linked subtitles and other non-video files in its own multifile manifests. External cross-seed links still require explicit source selection. No copy fallback runs. Preflight checks for conflicting links without creating files. UA checks again before linking at injection.

Routed adds disable automatic torrent management and start stopped. UA requests a full check unless it just confirmed an identical payload at this destination. Reuse requires identical pieces, names, sizes and file metadata, plus fresh confirmation of the complete source and its layout. UA can reuse a proof for 10 minutes after its last successful validation. UA waits for a complete client state and the expected save path and file layout before starting a normal seed. A check that takes longer than the polling window leaves the torrent stopped for review. Check the client before retrying.

The Qui proxy can return cached file progress while qBittorrent reports the torrent complete. In that case UA checks the torrent's piece states through the proxy. It requires every piece, the expected names and sizes, and a second check of the destination before starting the torrent. If the proxy cannot confirm the pieces, the torrent stays on hold.

If a library manager imports completed downloads by category, choose a separate category for uploads to avoid importing the same files again. Check the cross-seed category too.

Cross-seeds inherit normal tags and category unless overridden. In a routing card, **Clear** saves an empty string and omits that label on cross-seeds. **Inherit** removes the override. Blank cross-seed fields in the underlying named client still inherit normal labels.

Disable cross-seeding by instance or media type if desired. Renamed cross-seeds need explicit linking. UA matches names and sizes, holds ambiguous renames and checks the pieces before creating links. An external torrent needs matching piece hashes from a verified source or a local piece check. UA does not invoke Qui's cross-seed automation.

### Start verified cross-seeds

Cross-seeds stay stopped by default. To start them automatically, open **Instance defaults**, set **Start verified cross-seeds** to **Yes** and save the configuration. Each media type can **Inherit** that setting or override it with **Yes** or **No**. Preview a cross-seed to see which setting applies. Disabling cross-seeding still blocks the add.

UA always adds the torrent stopped. It checks the submission tag, addition time, completion, manual management, exact save path, file layout and sizes before sending a start request. A failed start keeps the pending entry so a retry can verify and resume the same torrent without adding it again. Existing torrents without a matching pending entry are left alone. This setting does not change normal uploads or clients used with routing disabled.

Enable automatic starts only when UA has exclusive control of the affected torrents. qBittorrent and Qui identify the torrent by hash in the start request. If another user or automation replaces the torrent between the final check and the start, the replacement could start. UA sends the request once and requires fresh verification before a retry. Leave this option off on shared clients where replacements can happen.

## Configuration example

This optional section goes inside the existing `config` dictionary. Replace the example server and IDs with your own and enter the key through the WebUI. The key is stored in the existing private configuration file.

```python
"TORRENT_ROUTING": {
    "enabled": False,
    "url": "https://qui.example.com",
    "api_key": "",
    "instances": {
        "qui:7": {
            "defaults": {
                "local_path": ["/mnt/films", "/mnt/archive"],
                "remote_path": ["/data/films", "/data/archive"],
                "qbit_tag": "uploaded",
                "qbit_cross_tag": "cross-seed",
            },
            "types": {"MOVIE": {"qbit_cat": "Movies", "qbit_cross_cat": "Movie seeds"}},
        },
        "qui:12": {
            "defaults": {"start_cross_seeds": True},
            "types": {
                "TV": {"qbit_cat": "Shows"},
                "ANIME": {"qbit_cat": "Anime", "start_cross_seeds": False},
            },
        },
        "music_box": {
            "types": {"MUSIC": {"cross_seed": False, "priority": 10, "path": "/audio"}},
        },
    },
},
```

`music_box` refers to an existing named qBittorrent client. Further filter keys are `tracker`, `source_tag` and `source_category`. A link policy uses `linking` (`none`, `hardlink` or `symlink`) and `linked_folder`. Explicit linking applies even when the client seeds the source. Set `match_existing_content` to `prefer` or `require` for in-place reuse, including remote copies with a different save path. The latter holds when no match is found. Named direct and proxy clients support `super_seed_trackers`. Native Qui has no equivalent action in the checked API. Use one named connection for that instance if you need super-seeding.

For an upgrade, leave automatic routing disabled to keep the existing client selection, proxy fallback, and cross-seed flow for new jobs. The same instance should have one routing identity.

See [Qui API keys](https://getqui.com/docs/api/overview/) and [permission scopes](https://getqui.com/docs/api/permissions/).
