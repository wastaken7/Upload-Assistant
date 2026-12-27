# LST movie and TV uploads

These checks follow [LST’s movie and TV rules](https://lst.gg/wiki/26) as supplied on December 27, 2026, including the December 22 changes. They apply to Movies and TV, including internal uploads.

## When an upload stops

A known violation, an unavailable banned-group list for a tagged release, or a failed duplicate search stops the LST upload. Skipping duplicates and disabling `DEFAULT.slot_rules` cannot bypass mandatory checks. If eligibility depends on a fact the app cannot verify, it asks for confirmation in an interactive run. Unattended runs skip required reviews. Other trackers continue independently.

Correct the release metadata and rerun the checks to change its category, type, resolution, provider, edition, internal status or personal-release status. These fields are locked in the LST upload preview. Clear old saved form edits if they conflict with the checked metadata.

**1440p** needs a site-confirmed resolution ID. The bundled LST catalog currently lists ID 3 as 1080p. Until it lists 1440p, set `TRACKERS.LST.resolution_id_1440p` only if LST has confirmed a distinct ID. Otherwise the upload stops. The listed 1440p WEB-DL slots use H.264 or H.265.

## Preparing the release

- Use MKV for non-disc video. The accepted exceptions are raw TV transport streams, Profile 5 or 3D Profile 20 Dolby Vision WEB-DL MP4 files, and sole-source XviD or DivX AVI files. The Profile 20 case follows the general container exception. The app requests moderation and adds a note to the description for qualifying non-MKV files.
- Remove loose subtitles, samples, archives and other extras from the torrent. The app verifies the selected torrent against the prepared files before posting.
- Supply MediaInfo with encoding settings for encodes and WEBRips. x264 must show `rc=crf` or `rc=2pass`. x265 must show `rc=crf` or both `rc=abr` and `stats-read=2`. Encodes at 720p and below require x264. AV1 encodes are limited to anime.
- For SD, verify there is no equivalent HD retail release. For XviD or DivX, verify that no other version exists in any format.
- For 720p and 1080p encodes, use lossy audio or 16-bit FLAC mono or stereo. The multichannel FLAC exception is 16-bit 5.1 main audio for anime. Commentary and isolated scores must be lossy at these resolutions. Check the actual dithering history when reducing bit depth.
- Every TrueHD track needs a matching DD core or a qualifying retail substitute. Provide the comparison for a substitute under `Compatibility comparison:`.
- Include English subtitles for non-English content without an English dub. The app checks embedded tracks and cannot verify separate subtitles uploaded to LST. An English commentary or forced-only subtitles do not cover full dialogue.

## Description and disc reports

Put notes in the release description, for example with [the description file option](cli-args.md). Use a label followed by the content on the same line, or a titled BBCode spoiler.

| When | What to include |
| --- | --- |
| WEBRip | Identify the service in each filename or include a `Source:` note. The app adds the note when it knows the service and the filenames omit it. |
| Unlabelled tracks | Use `Audio:` or `Subtitles:` to identify the tracks. The app can describe untitled audio when it has the language and technical details. |
| Personal encode | Include `Source:`, the actual `Encode log:` and a source comparison using a slow.pics collection or a BBCode comparison block. |
| Personal remux | Include `Source:`, a source comparison and the eac3to log in a closed spoiler. Identify disc sources by distributor, region, format and year. |
| Blu-ray or HD DVD | The main feature’s quick summary goes in BDInfo. For HD DVD, supply hddvdinfo output in `tmp/<release job>/BD_SUMMARY_00.txt` before checking. The report must include video and audio lines. EVO MediaInfo cannot replace it. |
| DVD | The main IFO report goes in MediaInfo and the main VOB report goes in a description spoiler. |

**Personal releases** must also meet LST’s SHOULD rules. Verify the accuracy of all notes and comparisons, retail provenance, cropping, sync, alternate cuts and disc completeness yourself. Keep bonus discs with the retail set and separate physical discs containing different resolutions of the same feature.

## Replacements

The app checks provider, codec, resolution, dynamic range, 3D, edition and disc information where applicable. The additional 2160p lossless WEB-DL slot is shared across providers. A hybrid versus native disc Dolby Vision remux needs an assessment of the layer source and relative quality.

A Trumpable tag or zero seeders cannot remove internal protection. Only a qualifying newer release from the same internal group in the same slot can replace an internal. The app rechecks saved report targets against the latest search evidence.

Continue to check season eligibility for singles, coverage of episodes by packs, screenshot requirements, hybrid HDR plots and WEBRip coexistence comparisons manually. This update leaves those checks unchanged.
