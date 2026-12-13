# Automatic torrent routing

Routing is optional and off by default. It selects where Upload Assistant adds a completed upload or cross-seed. Tracker uploads and the existing source metadata and base torrent search settings stay independent.

## Connect Qui

1. In Qui, create a **native API key** with **Instances read** and **Torrents write**. Limit it to the qBittorrent instances UA should see. Torrents write is a broad permission. Keep the key private and use HTTPS.
2. Open **Torrent Clients → Automatic torrent routing** in the WebUI. Enter the server URL, including any base path, without `/api` or a proxy key. Enter the native key and select **Refresh instances**.
3. Check one or more media types per card. Open **Instance defaults** to set labels and paths. Each selected type has overrides and optional filters. Empty overrides inherit the instance settings.
4. Use **Preview a route** to simulate the rules. Turn on **Enable routing** and select **Save routing**. This button saves the routing panel independently of the named client editor.

Discovery uses `GET /api/instances` and keeps assignments by ID across renames. New instances start unassigned. Refresh shows offline instances and saved IDs that disappeared or are no longer authorized. Uncheck the media on retired cards. Switching servers in the editor starts with unassigned native cards because IDs are local to each server. Changing the address requires entering the key again.

The installed server must expose its version and the Swagger schema behind `/api/docs` at `/api/openapi.json`. UA checks list, export, files, add options, recheck and resume support. Discovery tests torrent read access when an instance is online. Write permission is enforced on export or add. A denied operation holds injection.

To use a direct qBittorrent connection or a legacy Qui proxy, configure it as a named client first. Assign its card instead of assigning the same instance through both connections. A named-only setup can leave the Qui URL and key empty.

## How a route is chosen

- `--no-seed` and `--client none` skip injection. An explicit client or comma-separated list takes precedence, for example `--client qui:7` or `--client movies,archive`. Manual qBittorrent selections still require a safe payload and respect tracker exclusions.
- Movies, TV, sports, fan restorations, books and audiobooks, games, music and adult video use UA's categories and sports detection. An assigned anime rule takes precedence over a film or TV classification when the anime flag is set.
- Optional filters match a tracker, local path prefix, or a verified source torrent's tag and category. The highest matching integer priority wins. The default is zero. Ties, missing matches, unavailable configured clients, conflicting owners and tracker `client_to_skip` exclusions hold injection. Use stable names such as `qui:7` for exclusions.
- A hold is reported in the upload log. It does not undo a tracker upload. Automatic mode never redirects to the default client or the injection list. Review the reported reason before choosing a destination. Avoid resubmitting an already successful tracker upload.
- Each prepared release keeps a policy fingerprint and subsequent decisions in `tmp/<release>/torrent-routing.json`. A retry rechecks the policy, payload, target and hash. A stale automatic decision requires explicit selection. Existing complete hashes are left alone. UA can finish a pending verification it started.

## Storage and cross-seeds

Leave both path fields empty when UA and the client see the same absolute paths. Otherwise, enter one absolute path per line in matching order. For example, map `/mnt/films` to `/data/films` only when they refer to the same storage. The longest matching root wins. Mapping never moves files. A remote mount cannot be proven by the preview.

UA checks the local torrent manifest and compares complete client files at mapped paths. It can seed a pack in place even when the root directory has a different name. Optional hardlinks or symlinks need an existing link directory visible through the mapping. Hardlinks require the same filesystem. No copy fallback runs. An incompatible layout, missing file or conflicting link holds the add.

Routed adds disable automatic torrent management and start stopped with checking enabled. UA waits for a complete client state and the expected save path and file layout before starting a normal seed. A check that takes longer than the polling window leaves the torrent stopped for review. Check the client before retrying.

Cross-seeds inherit normal tags and category unless overridden. Disable them by instance or media type if desired. An external torrent needs matching piece hashes from a verified source or a local piece check. Cross-seeds remain stopped. UA does not invoke Qui's cross-seed automation.

## Configuration example

This optional section goes inside the existing `config` dictionary. Replace the example server and IDs with your own and enter the key through the WebUI. The key is stored in the existing private configuration file.

```python
"TORRENT_ROUTING": {
    "enabled": True,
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
            "types": {"TV": {"qbit_cat": "Shows"}, "ANIME": {"qbit_cat": "Anime"}},
        },
        "music_box": {
            "types": {"MUSIC": {"cross_seed": False, "priority": 10, "path": "/audio"}},
        },
    },
},
```

`music_box` refers to an existing named qBittorrent client. Further filter keys are `tracker`, `source_tag` and `source_category`. A link policy uses `linking` (`none`, `hardlink` or `symlink`) and `linked_folder`. The legacy `match_existing_content = "require"` setting on a named client continues to require an existing copy.

For an upgrade, leave automatic routing disabled to keep the existing client selection, proxy fallback, and cross-seed flow for new jobs. The same instance should have one routing identity.

See [Qui API keys](https://getqui.com/docs/api/overview/) and [permission scopes](https://getqui.com/docs/api/permissions/).
