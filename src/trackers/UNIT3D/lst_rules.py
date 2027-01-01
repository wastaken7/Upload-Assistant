# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""LST wiki 26 movie and TV eligibility, packaging and release evidence."""

import re
from pathlib import Path

from torf import TorfError, Torrent

from src.meta import Meta
from src.slot_rules.profile import SD, normalize_resolution
from src.trackers.UNIT3D.lst_media import MediaFindings, is_legacy_video, media_findings, media_tracks, submitted_video_errors

BROADCAST = {"UHDTV", "HDTV", "SDTV"}
DISC_FOLDERS = {"BDMV": {"BDMV"}, "DVD": {"VIDEO_TS"}, "HDDVD": {"HVDVD_TS", "HDDVD_TS"}}
SAMPLE = re.compile(r"(?i)(?:^|[. _-])sample(?:[. _-]?\d+)?$")
ARCHIVE = re.compile(r"(?i)\.(?:rar|r\d{2}|zip|7z|tar|gz|bz2|xz|001)$")


def dv_profile(meta: Meta) -> int | None:
    video = next((track for track in media_tracks(meta) if track.get("@type") == "Video"), {})
    match = re.search(r"\b(?:dvhe|dvh1|dvav|dva1|dav1|dvc1)\.(\d{2})", str(video.get("HDR_Format_Profile") or ""), re.I)
    return int(match[1]) if match else None


def containers(meta: Meta) -> set[str]:
    """Check all prepared files, not just the largest video used for MediaInfo."""
    if meta.is_disc:
        return set()
    formats = {Path(str(path)).suffix.lower().lstrip(".") for path in meta.filelist}
    if meta.container:
        formats.add(meta.container.lower().lstrip("."))
    for track in media_tracks(meta):
        if track.get("@type") == "General":
            fmt = str(track.get("Format") or "").casefold()
            detected = {"matroska": "mkv", "mpeg-4": "mp4", "avi": "avi", "mpeg-ts": "ts"}.get(fmt)
            if detected:
                formats.add(detected)
            break
    return formats


def exception_note(meta: Meta, formats: set[str]) -> str:
    if formats == {"ts"} and meta.type in BROADCAST:
        return f"Container exception: raw {meta.type} transport stream."
    if formats == {"mp4"} and meta.type == "WEBDL":
        profile = dv_profile(meta)
        if profile == 5 or (profile == 20 and meta.three_d):
            return f"Container exception: {'3D ' if profile == 20 else ''}Dolby Vision Profile {profile} WEB-DL."
    if formats == {"avi"} and is_legacy_video(meta):
        return "Container exception: XviD/DivX preservation release. No other version is known to exist."
    return ""


def _check_source(meta: Meta, result: MediaFindings) -> None:
    source = str(meta.source or "").upper()
    kind = str(meta.type or "").upper()
    service = str(meta.service or "").upper()
    tags = {source, kind}
    if tags & {"WP", "WORKPRINT"}:
        result.reviews.append("Confirm this is an officially released retail workprint.")
    elif meta.pre_release or tags & {"CAM", "HDCAM", "SCR", "SCREENER", "DDC", "TELESYNC", "TELECINE", "TS", "TC", "R5", "BOOTLEG", "DCPRIP", "THEATER"}:
        result.errors.append("Pre-retail or theatrical recordings are prohibited.")
    elif "DCP" in tags:
        result.reviews.append("Confirm this DCP is a licensed retail source. Pre-retail and theater rips are prohibited.")
    if (meta.distributor or "").strip().casefold() in {"resen", "llamentol", "impulso"}:
        result.errors.append("This distributor is listed as a known bootleg source.")
    if service in {"YT", "YOUTUBE"} or source == "YOUTUBE":
        result.reviews.append("Ordinary free YouTube uploads are prohibited. Verify YouTube Movies or another qualifying restricted source.")
    if meta.adult_media or meta.tmdb_adult_media:
        if not str(meta.imdb_id or "").isdigit() or not int(meta.imdb_id or 0):
            result.errors.append("XXX belongs in its own category. Erotica or softcore in Movies or TV requires a valid IMDb ID.")
        else:
            result.reviews.append("Verify that this is eligible erotica or softcore with a valid IMDb listing. XXX must use its own category.")
    label = f"{meta.name} {meta.uuid}"
    if re.search(r"(?i)\b(?:AI[ ._-]?(?:enhanced|upscale[d]?|generated|HDR|DV)|Topaz[ ._-]?AI)\b", label):
        result.reviews.append("Confirm all AI processing was performed by the studio or distributor on the retail source.")
    if re.search(r"(?i)\b(?:uncropped|untrimmed black bars)\b", label) and kind in {"ENCODE", "DVDRIP"}:
        result.reviews.append("Confirm no black bars were left entirely uncropped, allowing for variable aspect ratios.")


def is_sd(meta: Meta) -> bool:
    return not meta.is_disc and (bool(meta.sd) or normalize_resolution(meta.resolution) == SD)


def assess(meta: Meta) -> MediaFindings:
    result = media_findings(meta)
    _check_source(meta, result)
    if meta.type == "DISC" and not meta.is_disc:
        result.errors.append("Full discs require a recognized disc structure.")
    if meta.is_disc:
        if meta.is_disc not in DISC_FOLDERS and not (meta.is_disc == "ISO" and meta.three_d):
            result.errors.append("Full discs require BDMV, VIDEO_TS, HD DVD or a 3D Blu-ray ISO.")
        if len(meta.discs) > 1:
            result.reviews.append("Verify a single retail set. Split mixed-resolution copies of the same feature on separate discs, keeping bonus-only discs with the feature.")
        if meta.diy_disc:
            result.reviews.append("Verify no unmodified copy of this custom disc is on LST.")
        return result

    if not media_tracks(meta):
        result.errors.append("A complete MediaInfo report is required to check the video and audio tracks.")
    formats = containers(meta)
    if formats and formats != {"mkv"}:
        note = exception_note(meta, formats)
        if not note:
            result.errors.append("Use MKV except for raw TV streams, eligible Dolby Vision WEB-DLs or sole-source XviD/DivX AVI.")
        else:
            result.generated_notes.append(note)
    if is_legacy_video(meta):
        result.reviews.append("Confirm this XviD/DivX release is the only known version in any format.")
    elif is_sd(meta):
        result.reviews.append("Verify no equivalent HD retail source exists for this SD release.")
    if meta.type == "WEBRIP" and meta.service and not source_in_filenames(meta):
        result.generated_notes.append(f"Source: {meta.service}")
    if meta.type == "WEBDL" and not source_in_filenames(meta):
        result.should(meta, "Include the WEB-DL provider in the file name.")
    return result


def source_in_filenames(meta: Meta) -> bool:
    services = [value.strip() for value in (meta.service, meta.service_longname) if value and value.strip()]
    return bool(meta.filelist) and all(
        any(re.search(rf"(?<![A-Za-z0-9]){re.escape(service)}(?![A-Za-z0-9])", Path(path).name, re.I) for service in services) for path in meta.filelist
    )


def has_note(text: str, label: str) -> bool:
    """Recognize labelled text and BBCode spoilers without treating an empty heading as proof."""
    text = re.sub(r"\[/?(?:b|i|u|code|center|quote)\]", "", text, flags=re.I)
    if re.search(rf"^[ \t]*(?:{label})[ \t]*:[ \t]*(?!\[/?(?:img|spoiler|hide|comparison)\b)\S", text, re.I | re.M):
        return True
    return any(body.strip() for _, body in re.findall(rf"\[(spoiler|hide)=(?:{label})\s*:?\](.*?)\[/\1\]", text, re.I | re.S))


def has_comparison(text: str) -> bool:
    if re.search(r"https?://(?:www\.)?slow\.pics/c/[a-z0-9_-]+", text, re.I):
        return True
    blocks = re.findall(r"\[comparison(?:=[^\]]+)?\](.*?)\[/comparison\]", text, re.I | re.S)
    return any(len(set(re.findall(r"https?://[^\s,\[\]]+", block))) >= 2 for block in blocks)


def description_error(meta: Meta, description: str, result: MediaFindings) -> str | None:
    for key, label in (("audio", "Audio"), ("subtitles", "Subtitles?")):
        if key in result.required_notes and not has_note(description, label):
            return f"Identify untagged {key} tracks in the description with a {key.title()}: note."
    if "compatibility" in result.required_notes and not has_note(description, r"(?:TrueHD |DD )?(?:compatibility|audio) comparisons?"):
        return "Include a Compatibility comparison: note showing how the retail substitute is superior to the TrueHD DD core."
    if meta.type == "WEBRIP" and not source_in_filenames(meta) and not has_note(description, "sources?"):
        return "Include the WEBRip source in each file name or a Source: note in the description."
    if meta.personalrelease and meta.type in {"ENCODE", "DVDRIP", "REMUX"}:
        if not has_note(description, "sources?"):
            return "List the sources in the personal release description."
        if not has_comparison(description):
            return "Include a source comparison for the personal release."
        if meta.type == "REMUX":
            spoilers = re.findall(r"\[spoiler(?:=([^\]]*))?\](.*?)\[/spoiler\]", description, re.I | re.S)
            if not any(re.sub(r"\[/?code\]", "", body, flags=re.I).strip() and "eac3to" in (title + body).lower() for title, body in spoilers):
                return "Include the personal remux eac3to log in a spoiler."
        elif not has_note(description, r"encod(?:e|ing) logs?") and not re.search(r"(?im)^(?:x26[45]|SVT-AV1)\s+\[info\]", description):
            return "Include the personal encode log in the description."
    return None


def quick_summary(text: str) -> bool:
    # BDInfo's extracted summary does not include its "QUICK SUMMARY" heading.
    return all(re.search(rf"(?im)^[ \t]*{field}[ \t]*:[ \t]*\S", text) for field in ("Video", "Audio"))


def _disc_error(meta: Meta, paths: list[Path], data: dict[str, str]) -> str | None:
    if meta.is_disc in {"BDMV", "ISO"} and meta.three_d and paths and all(path.suffix.lower() == ".iso" for path in paths):
        count = len(paths)
    else:
        folders = DISC_FOLDERS.get(meta.is_disc, set())
        required = {"BDMV": {".m2ts", ".mpls", ".clpi"}, "DVD": {".ifo", ".vob"}, "HDDVD": {".evo"}}.get(meta.is_disc, set())
        discs: dict[tuple[str, ...], set[str]] = {}
        for path in paths:
            parts = tuple(part.upper() for part in path.parts[:-1])
            folder = next((part for part in parts if part in folders), None)
            if folder:
                discs.setdefault(parts[: parts.index(folder)], set()).add(path.suffix.lower())
            elif not set(parts).intersection({"CERTIFICATE", "ADV_OBJ", "AUDIO_TS", "ANY!", "FAB!"}) and path.name.lower() != "disc.inf":
                return "Unexpected file outside the full disc structure. Only 3D Blu-ray permits ISO."
        if not discs or any(not required <= files for files in discs.values()):
            return "Each full disc must contain a complete playable disc structure."
        count = len(discs)
    if meta.discs and count != len(meta.discs):
        return "The torrent does not contain the reviewed set of physical discs."
    if not meta.discs and count > 1:
        return "Verify the physical discs in this set before uploading."
    desc = data.get("description", "")
    if meta.is_disc == "DVD":
        if not data.get("mediainfo", "").strip() or ".ifo" not in data["mediainfo"].lower():
            return "Include the main DVD IFO in MediaInfo."
        if len(re.findall(r"\[spoiler=[^\]]+\.vob\]\s*\[code\]\s*(?!\[/)\S", desc, re.I)) < count:
            return "Each DVD needs its main VOB MediaInfo in a description spoiler."
    elif not quick_summary(data.get("bdinfo", "")) or data.get("mediainfo", "").strip():
        return "The main feature requires a BDInfo or hddvdinfo quick summary in the BDInfo field."
    return None


def payload_error(meta: Meta, data: dict[str, str], torrent_bytes: bytes) -> str | None:
    result = assess(meta)
    if result.errors:
        return result.errors[0]
    if result.reviews and result.reviews != meta.get("LST_reviewed"):
        return "LST requires verification before upload. " + " ".join(result.reviews)
    try:
        paths = [Path(str(file)) for file in Torrent.read_stream(torrent_bytes).files]
    except TorfError, ValueError:
        return "The selected torrent cannot be validated."
    if not paths or any(ARCHIVE.search(path.name) for path in paths):
        return "The torrent is empty or contains an archive."
    if meta.is_disc:
        return _disc_error(meta, paths, data)
    formats = {p.suffix.lower().lstrip(".") for p in paths}
    if formats != {"mkv"}:
        note = exception_note(meta, formats)
        if not note:
            return "Only the permitted video files can be in the torrent. Remove extras, NFOs, archives and loose subtitles."
        if str(data.get("mod_queue_opt_in")) != "1" or note not in data.get("description", ""):
            return "Non-MKV exceptions require moderation and an explanation in the upload description."
    if any(SAMPLE.search(path.stem) or any(part.lower() in {"sample", "samples"} for part in path.parts[:-1]) for path in paths):
        return "Remove sample files from the torrent."
    if meta.filelist and sorted(p.name for p in paths) != sorted(Path(str(file)).name for file in meta.filelist):
        return "The torrent files must match the release used for the LST checks."
    info = data.get("mediainfo", "").strip()
    if not info:
        return "MediaInfo is required for this release."
    if errors := submitted_video_errors(meta, info):
        return errors[0]
    return description_error(meta, data.get("description", ""), result)
