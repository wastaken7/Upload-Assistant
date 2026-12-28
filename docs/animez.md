# AnimeZ

Upload Assistant (UA) supports anime movies and TV releases on AnimeZ. Each upload must match one AnimeZ catalog entry and its MyAnimeList (MAL) ID. Disc folders are unsupported.

> [!IMPORTANT]
> AnimeZ uploads use the site's member forms. The automated tests simulate those forms. Treat publishing as experimental and review your first upload interactively. UA creates a draft, attaches screenshots, publishes the release and downloads the site's final torrent.

## Set up your account

1. Sign in to AnimeZ and [export the site's cookies in Netscape format](example-config.md#how-to-export-cookies). Save them as `data/cookies/ANIMEZ.txt` under your [UA data directory](../README.md#configuration-file-location). Create the `cookies` folder beside `config.py` if needed.
2. In `config.py`, find `ANIMEZ` under `TRACKERS` and set `announce_url` to your personal HTTPS announce URL from AnimeZ. Keep the URL, cookie file and downloaded torrents private.
3. Select **AnimeZ** in the WebUI or use `--trackers ANIMEZ` on the command line. UA sends local screenshots directly to AnimeZ. You can skip image host setup when AnimeZ is the only destination.

## Check a release

For a dry run, replace the fictional path and MAL ID with your own.

```sh
ua "/path/to/Clockwork.Lighthouse.S02" --trackers ANIMEZ --mal 123 --debug
```

Debug mode skips the AnimeZ catalog lookup and shows a provisional title. Use `--site-check` to search for duplicates without uploading. Omit both flags when ready to submit. UA can usually find the MAL ID during preparation. Use `--mal` to supply or correct the ID for the specific season.

Before confirming, check the [upload rules](https://animez.to/rules/upload-rules), the selected catalog entry, any overlapping releases and who has upload rights for the group and resolution. Review the full MediaInfo report for personal paths and check that all files in a pack have consistent specifications.

UA checks the torrent listing for the selected AnimeZ entry, including additional pages. A matching complete release from the same group at the same resolution and rip type blocks the upload. If UA cannot verify the listing or finds new conflicts before drafting, it stops for a fresh check. The title screen shows release-specific warnings. The full checklist stays in the review details.

### Title and episodes

UA looks up the **exact AniDB main title** for the selected season. A year in that title stays in place. For example, if AniDB lists `Clockwork Lighthouse (2026)`, a complete release keeps that title and a batch starts with `Clockwork Lighthouse (2026) - 01-12`. UA adds release tags afterwards. A provisional title cannot be submitted.

Movies default to **Complete**. A finished TV pack qualifies as **Complete** when it covers episode 1 through the catalog's final episode. UA infers coverage from the filenames or base torrent. Check that the season and consecutive episode numbers agree across the folder and files.

If prompted, answer interactively or supply the corresponding option. The IDs and titles below are examples.

| Option | When to use it |
| --- | --- |
| `--answer animez.entry=42` | Select AnimeZ catalog ID 42. This is separate from the MAL ID and the position in the results list. |
| `--answer "animez.title=Clockwork Lighthouse (2026)"` | Supply the exact AniDB main title when lookup fails. |
| `--answer animez.episodes=14-26` | Specify an inclusive batch range. A count such as `13` means episodes 01 through 13. |
| `--answer animez.specials=yes` | Confirm that all specials belong to the same AniDB entry. Half episodes count separately from regular episodes. |
| `--answer animez.extras=yes` | Include eligible remux extras in an episodic release. |

### Screenshots and release details

- Provide six to nine distinct local PNG or JPEG screenshots at the video's original dimensions, each under 20 MB. UA tries to capture missing images from the video. Imported image URLs do not count.
- Review the audio and subtitle languages detected from MediaInfo. If UA cannot match a subtitle language to the editor, it stops before publication. Exclude external subtitles.
- Use **BDRip** for a Blu-ray encode and **BluRay Remux** for a remux. Write release notes in plain English and credit the release group. UA attaches screenshots separately.

## Recover an interrupted upload

UA creates `animez-workflow.json` in the job directory before requesting a draft. **Keep the job and marker. Check your AnimeZ drafts and published torrents before trying again.** A failed request may have succeeded on the site even if UA received no ID.

| State in the marker | What to check |
| --- | --- |
| `draft_attempted` or `draft_uncertain` | Look for an existing draft on AnimeZ. |
| `draft_created` | Open the saved draft and check its fields and screenshots. |
| `publish_uncertain` | Check whether the release is already live. |
| `published_pending_download` | The release is live. Download the final torrent from the same account and verify it. |
| `finalized_verified` | Check your client or watch folder and confirm that the release is seeding. |

UA passes the verified AnimeZ download to the client. **Never seed the UA base torrent.** AnimeZ adds entropy to the torrent, which changes its info hash.

## Optional local checks

These commands read local files only. Run them from an environment with UA installed. Replace `tmp/example` with a prepared job directory and use the actual base torrent path reported by `prepare`.

```sh
python -m src.trackers.animez prepare tmp/example --anime-id 42 --mal-id 123 --title "Clockwork Lighthouse (2026)" --year 2026 --format TV --episodes 01-12
python -m src.trackers.animez verify tmp/example/BASE.torrent downloaded.torrent
```

The preview uses the catalog details you supply. Add `--complete` for a pack covering the entire entry. The verifier compares torrent metadata, including file paths, lengths and pieces, allowing the site's source and entropy changes. If available, pass the site's v1 info hash with `--expected-hash`. Have your client recheck the media files before seeding.
