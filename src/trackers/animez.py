"""Offline AnimeZ release review. No tracker login, publish or client operations."""

import argparse
import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast
from urllib.parse import parse_qs, urlsplit

import anitopy
import bencodepy
import langcodes
from PIL import Image
from torf import Torrent

from src import language_names, screenshot_manifest
from src.animez_labels import season_labels
from src.meta import Meta
from src.slot_rules.profile import H264, H265, MPEG2, VC1, codec_from_text, language_code, parse_mediainfo_text
from src.torrent_manifest import TorrentManifest

FORMATS = ("TV", "TV_SHORT", "MOVIE", "SPECIAL", "OVA", "ONA", "MUSIC")
RESOLUTIONS = ("2160p", "1080p", "720p", "576p", "480p")
MAX_TORRENT = 16 * 1024 * 1024
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".ogg", ".ogm"}


class AnimeZSelection(TypedDict):
    anime_id: int
    mal_id: int
    title: str
    year: int
    format_name: str
    anidb_id: NotRequired[int]
    episode_count: NotRequired[int]
    episodes: NotRequired[str | None]
    complete: NotRequired[bool]
    airing: NotRequired[str | None]
    specials: NotRequired[bool]
    extras: NotRequired[bool]


class AnimeZReleaseReview(TypedDict):
    """Serializable review shared by offline preparation, confirmation and submission."""

    selection: AnimeZSelection
    anime_id: int
    mal_id: int
    name: str
    format: str
    collection: str
    episodes: str | None
    manual_checks: list[str]
    unresolved: list[str]
    warnings: NotRequired[list[str]]
    resolution: str
    ua_source: str
    ua_type: str
    audio: list[str] | str | None
    subtitles: list[str] | str | None
    original_language: NotRequired[str | None]
    media_info: str
    base: str
    files: dict[str, list[str]]
    screenshots: list[str]
    catalog: NotRequired[dict[str, Any]]
    input_stamp: NotRequired[str]
    files_stamp: NotRequired[str]


def _read_torrent(path: Path) -> dict[bytes, Any]:
    with path.open("rb") as handle:
        return _decode_torrent(handle.read(MAX_TORRENT + 1))


def _decode_torrent(raw: bytes) -> dict[bytes, Any]:
    if len(raw) > MAX_TORRENT:
        raise ValueError("Torrent exceeds the local 16 MiB limit")
    try:
        decoded: object = bencodepy.decode(raw)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
        data = cast(dict[bytes, Any], decoded)
        # Round-tripping excludes ambiguous duplicate keys and ensures the info
        # bytes used for the v1 digest below are identical to the original.
        if not isinstance(decoded, dict) or bencodepy.encode(data) != raw:  # pyright: ignore[reportUnknownMemberType]
            raise ValueError
        Torrent.read_stream(raw, validate=True)
        info = data[b"info"]
        if info.get(b"private") != 1 or b"meta version" in info or b"file tree" in info:
            raise ValueError
        if (b"files" in info) == (b"length" in info):
            raise ValueError
        root = cast(bytes, info[b"name"])
        paths: set[tuple[bytes, ...]] = set()
        for entry in info.get(b"files", [{b"path": [info[b"name"]]}]):
            parts = cast(list[bytes], entry[b"path"])
            if not parts or not isinstance(entry[b"path"], list) or b"p" in entry.get(b"attr", b"") or b"symlink path" in entry:
                raise ValueError
            if tuple(parts) in paths:
                raise ValueError
            paths.add(tuple(parts))
            for part in [root, *parts]:
                if part in (b"", b".", b"..", b".pad") or re.search(rb"[/\\:\x00]", part):
                    raise ValueError
            if Path(parts[-1].decode()).suffix.lower() not in VIDEO_EXTENSIONS:
                raise ValueError
    except Exception:
        # Decoder exceptions may include a personal announce or local paths.
        raise ValueError("Expected a canonical private v1 video torrent without padding, sidecars or unsafe paths") from None
    return data


def animez_announce(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        parts = parsed.path.strip("/").split("/")
        query = parse_qs(parsed.query)
        personal = (len(parts) == 2 and "announce" in parts and all(part and part not in {".", ".."} for part in parts) and parts[0] != parts[1]) or (
            parts == ["announce"] and any(query.get(key) for key in ("passkey", "key", "token", "torrent_pass"))
        )
        return (
            personal
            and not re.search(r"[\s\\]", url)
            and parsed.scheme == "https"
            and (host == "animez.to" or host.endswith(".animez.to"))
            and parsed.username is None
            and parsed.port in (None, 443)
            and not parsed.fragment
        )
    except ValueError:
        return False


def make_candidate(base: Path, announce: str) -> bytes:
    if not animez_announce(announce):
        raise ValueError("Expected a personal HTTPS AnimeZ announce")
    info = _read_torrent(base)[b"info"]
    info.pop(b"source", None)
    info.pop(b"entropy", None)
    try:
        return bencodepy.encode({b"announce": announce.encode("ascii"), b"info": info})  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    except UnicodeEncodeError:
        raise ValueError("Expected a personal HTTPS AnimeZ announce") from None


def verify(base: Path, published: Path, *, source: str | None = None, expected_hash: str | None = None) -> str:
    original = _read_torrent(base)
    announce = original.get(b"announce")
    expected = announce if isinstance(announce, bytes) and animez_announce(announce.decode("ascii", errors="replace")) else None
    return _verify_payload(original[b"info"], published, source=source, expected_hash=expected_hash, expected_announce=expected)


def verify_candidate(candidate: bytes, published: Path) -> str:
    """Compare with the submitted bytes and require the site's entropy field."""
    submitted = _decode_torrent(candidate)
    return _verify_payload(submitted[b"info"], published, expected_announce=submitted[b"announce"])


def _verify_payload(original: dict[bytes, Any], published: Path, *, source: str | None = None, expected_hash: str | None = None, expected_announce: bytes | None = None) -> str:
    final = _read_torrent(published)
    info = final[b"info"]
    try:
        announce = cast(bytes, final[b"announce"])
        if not animez_announce(announce.decode("ascii")) or (expected_announce is not None and announce != expected_announce):
            raise ValueError
        if final.get(b"announce-list", [[announce]]) != [[announce]] or any(key in final for key in (b"url-list", b"httpseeds", b"nodes")):
            raise ValueError
    except KeyError, AttributeError, ValueError:
        raise ValueError("Expected a single HTTPS AnimeZ announce") from None
    tag = info.get(b"source")
    if not isinstance(tag, bytes) or not tag.strip() or (tag != source.encode() if source is not None else tag.lower() not in {b"animez", b"animez.to"}):
        raise ValueError("Missing or unexpected AnimeZ source tag")
    entropy = info.get(b"entropy")
    if not ((type(entropy) is int and entropy > 0) or (isinstance(entropy, bytes) and entropy.strip())):
        raise ValueError("Missing or invalid finalized AnimeZ entropy field")
    for key in original.keys() | info.keys():
        if key not in {b"source", b"entropy"} and original.get(key) != info.get(key):
            raise ValueError("Published torrent does not match the selected payload")
    digest = hashlib.sha1(bencodepy.encode(info), usedforsecurity=False).hexdigest()  # pyright: ignore[reportUnknownMemberType]
    if expected_hash is not None and digest != expected_hash.lower():
        raise ValueError("Published info hash differs from the expected site hash")
    return digest


def _validate_screen(path: Path, directory: Path, meta: Meta) -> bytes:
    if path.is_symlink() or path.resolve().parent != directory or path.stat().st_size >= 20_000_000:
        raise ValueError("Invalid screenshot location or file size")
    with Image.open(path) as image:
        if image.format not in {"JPEG", "PNG"} or image.size != (meta.video_width, meta.video_height):
            raise ValueError("Expected a PNG or JPEG matching the video dimensions")
        return hashlib.sha256(image.convert("RGB").tobytes()).digest()


def _pack_episode_screens(job: Path) -> list[Path]:
    grouped: dict[int, list[Path]] = {}
    for path, entry in screenshot_manifest.entries(job.parent.parent, job.name):
        group = entry.get("group")
        if not isinstance(group, str):
            continue
        match = re.fullmatch(r"FILE_(\d+)", group)
        if match:
            grouped.setdefault(int(match[1]), []).append(path)
    if not grouped:
        return []
    ordered = [grouped[index] for index in sorted(grouped)]
    interleaved: list[Path] = []
    max_depth = max(len(paths) for paths in ordered)
    for slot in range(max_depth):
        interleaved.extend(paths[slot] for paths in ordered if slot < len(paths))
    return interleaved


def select_screenshots(job: Path, meta: Meta) -> list[str]:
    directory = (job / "screenshots").resolve()
    selected: list[str] = []
    seen: set[bytes] = set()
    for path in screenshot_manifest.files(job.parent.parent, job.name, "main"):
        try:
            digest = _validate_screen(path, directory, meta)
        except OSError, ValueError, Image.DecompressionBombError:
            continue
        if digest not in seen:
            selected.append(path.name)
            seen.add(digest)
        if len(selected) == 9:
            break
    if meta.tv_pack and len(selected) < 6:
        for path in _pack_episode_screens(job):
            try:
                digest = _validate_screen(path, directory, meta)
            except OSError, ValueError, Image.DecompressionBombError:
                continue
            if digest not in seen:
                selected.append(path.name)
                seen.add(digest)
            if len(selected) == 6:
                break
    return selected


_COMMENTARY_AUDIO = re.compile(
    r"\b(?:commentary|comm\.?|director'?s?\s+comm\w*|cast\s+comm\w*|staff\s+comm\w*|audio\s+description|descriptive|visual(?:ly)?\s+impair\w*)\b",
    re.I,
)
_AUDIO_128_LABEL = re.compile(r"(?<![a-z0-9])(?<!\d[.,])128(?:[.,]0+)?\s*k(?:b(?:it)?(?:/s|ps))?\b", re.I)


def _audio_kbps(value: str) -> float | None:
    """MediaInfo uses bare bits per second in JSON and scaled units in text."""
    match = re.match(r"(\d+(?:[.,]\d+)?)(?:([km]?)b(?:it)?(?:/s|ps)\b|$)", re.sub(r"\s+", "", value), re.I)
    if not match:
        return None
    number = float(match[1].replace(",", "."))
    if not match[2]:
        return number / 1000
    return number * 1000 if match[2].lower() == "m" else number


def _is_commentary_audio(track: Mapping[str, str]) -> bool:
    title = track.get("title", "")
    service = track.get("service kind", "").strip().lower()
    return service in {"c", "commentary", "vi", "visually impaired"} or bool(_COMMENTARY_AUDIO.search(title))


def _mediainfo_sections(meta: Meta, report: Path | None, *, require_report: bool = False) -> list[tuple[str, dict[str, str]]]:
    if report is not None and (require_report or report.is_file()):
        return parse_mediainfo_text(report.read_text(encoding="utf-8-sig"))
    return _mediainfo_sections_from_meta(meta)


def main_audio_languages(meta: Meta, report: Path | None = None) -> list[str] | str | None:
    """Exclude commentary/descriptive audio tracks when MediaInfo identifies them alongside main audio."""
    try:
        sections = _mediainfo_sections(meta, report, require_report=False)
    except OSError:
        return meta.audio_languages
    tracks = [fields for kind, fields in sections if kind == "audio"]
    main_tracks = [track for track in tracks if not _is_commentary_audio(track)]
    if main_tracks and len(main_tracks) < len(tracks):
        languages = [lang for track in main_tracks if (lang := track.get("language", "").strip())]
        if languages:
            return list(dict.fromkeys(languages))
    return meta.audio_languages


def _subtitle_name(value: str) -> str:
    """Keep MediaInfo's script and region when expanding language codes."""
    if (match := re.fullmatch(r"(.+?)\s*\(([A-Z]{2}|\d{3})\)", value)) and (base := language_code(match[1])):
        value = f"{base}-{match[2]}"
    if re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*", value):
        try:
            return language_names.display_name(langcodes.Language.get(value))
        except ValueError:
            pass
    return value


def detected_subtitles(meta: Meta, report: Path | None = None, *, sections: list[tuple[str, dict[str, str]]] | None = None) -> list[str] | None:
    """Recover full Text track languages before matching the editor's subtitle choices."""
    if sections is None:
        sections = _mediainfo_sections(meta, report)
    tracks = [fields for kind, fields in sections if kind == "text"]
    if not any(track.get("language") for track in tracks):
        tracks = [fields for kind, fields in _mediainfo_sections_from_meta(meta) if kind == "text"] or tracks
    source = meta.subtitle_languages
    items = [source] if isinstance(source, str) else source or []
    prepared = [word.strip() for item in items for word in re.split(r",(?![^()]*\))", item) if word.strip()]
    names: list[str] = []
    # Some releases tag a second English translation with honorifics as enm.
    english = any(language_code(value) == "en" for value in prepared) or any(language_code(track.get("language")) == "en" for track in tracks)
    for track in tracks:
        value = track.get("language", "")
        if value.casefold() == "enm":
            title = track.get("title", "")
            if not re.search(r"\bMiddle English\b", title, re.I) and (english or re.search(r"\bEnglish\b", title, re.I)):
                value = "English"
        if value:
            names.append(_subtitle_name(value))
    # Shared prep keeps just the first word, e.g. Portuguese (BR) becomes Portuguese.
    # Retain additional languages supplied during prep, without adding the shortened duplicates.
    shortened = {name.split()[0].casefold() for name in names}
    if english or any(language_code(name) == "en" for name in names):
        shortened.add("enm")
    names.extend(_subtitle_name(value) for value in prepared if value.casefold() not in shortened)
    if meta.hardcoded_subs and meta.hardcoded_subs_language:
        names.append(_subtitle_name(meta.hardcoded_subs_language))
    if not names and (source is None or tracks or meta.hardcoded_subs):
        return None
    return list(dict.fromkeys(names))


def _detected_language_tags(
    meta: Meta,
    sections: list[tuple[str, dict[str, str]]],
    checks: list[str],
    *,
    audio_override: list[str | None] | None = None,
) -> list[str]:
    def codes(values: list[str] | str | None) -> set[str | None]:
        items = [values] if isinstance(values, str) else values or []
        return {language_code(part.strip()) for item in items for part in item.split(",")}

    audio = {language_code(value) for value in audio_override} if audio_override is not None else codes(meta.audio_languages)
    subtitles = detected_subtitles(meta, sections=sections)
    subs: set[str | None] = {language_code(value) for value in subtitles} if subtitles is not None else {None}
    if meta.hardcoded_subs:
        checks.append("Confirm hardsub eligibility and show hardsubs in screenshots.")
    return language_tags(audio, subs, language_code(meta.original_language), checks)


def language_tags(audio: set[str | None], subs: set[str | None], original: str | None, checks: list[str]) -> list[str]:
    """Apply the same rules to detected tracks and effective form selections."""
    tags: list[str] = []
    if None in audio or not audio:
        checks.append("Confirm unidentified audio languages before choosing tags.")
        return tags
    if audio == {"en"}:
        tags.append("English Dubbed")
    elif len(audio) > 1:
        if not original:
            checks.append("Confirm the original audio language for Dual or Multi Audio.")
        elif original not in audio:
            raise ValueError("Multiple audio tracks require the original language")
        else:
            tags.append("Dual Audio" if audio == {original, "en"} else "Multi Audio")
    if "en" not in audio and "en" not in subs:
        if None in subs:
            checks.append("Confirm subtitle languages and RAW eligibility. Check for subtitled releases first.")
        else:
            tags.append("RAW")
    return tags


def _mediainfo_sections_from_meta(meta: Meta) -> list[tuple[str, dict[str, str]]]:
    media = meta.mediainfo.get("media") if isinstance(meta.mediainfo, dict) else None
    tracks = media.get("track") if isinstance(media, dict) else None
    if not isinstance(tracks, list):
        return []
    sections: list[tuple[str, dict[str, str]]] = []
    for item in cast(list[Any], tracks):
        if not isinstance(item, dict):
            continue
        track = cast(dict[str, Any], item)
        kind = str(track.get("@type") or "").strip().lower()
        if not kind:
            continue
        fields: dict[str, str] = {}
        for source, target in (
            ("ID", "id"),
            ("Format", "format"),
            ("Format_Version", "format version"),
            ("Format_Profile", "format profile"),
            ("BitDepth", "bit depth"),
            ("BitRate", "bit rate"),
            ("HDR_Format", "hdr format"),
            ("Language", "language"),
            ("Title", "title"),
            ("ServiceKind", "service kind"),
        ):
            value = track.get(source)
            if isinstance(value, (str, int, float)) and str(value).strip():
                fields[target] = str(value).strip()
        sections.append((kind, fields))
    return sections


def _audio_measurements(meta: Meta) -> dict[tuple[str, str], float]:
    """Match unrounded JSON rates to the same stream and title in the text report."""
    return {
        (fields["id"], fields.get("title", "")): rate
        for kind, fields in _mediainfo_sections_from_meta(meta)
        if kind == "audio" and fields.get("id") and (rate := _audio_kbps(fields.get("bit rate", ""))) is not None
    }


def media_tags(meta: Meta, report: Path | None, checks: list[str], *, require_report: bool = True) -> list[str]:
    sections = _mediainfo_sections(meta, report, require_report=require_report)
    videos = [fields for kind, fields in sections if kind == "video"]
    tracks = [fields for kind, fields in sections if kind == "audio"]
    if not videos or not tracks or not any(kind == "general" for kind, _ in sections):
        if require_report:
            raise ValueError("Expected English MediaInfo with General, Video and Audio sections")
        video = videos[0] if videos else {}
        tags = _detected_language_tags(meta, sections, checks)
        raw_codec = video.get("format") or meta.video_codec or meta.video_encode or ""
        codec = codec_from_text(raw_codec)
        depth = re.sub(r"[\s-]*bits?$", "", str(video.get("bit depth") or meta.bit_depth or "").lower())
        hdr = f"{meta.hdr or ''} {video.get('hdr format', '')}".upper()
        if "HDR10+" in hdr:
            tags.append("HDR10+")
        elif "HDR10" in hdr:
            tags.append("HDR10")
        if codec == H265:
            tags.append("HEVC")
        if depth == "10":
            tags.append("10-bit")
        return tags
    video = videos[0]
    raw_codec = video.get("format") or meta.video_codec or meta.video_encode
    if raw_codec == "MPEG Video" and "2" in video.get("format version", ""):
        raw_codec = "MPEG-2"
    codec = codec_from_text(raw_codec)
    if not raw_codec:
        checks.append("Confirm the video codec.")
    elif codec in {MPEG2, VC1}:
        if not (codec == MPEG2 and meta.type == "HDTV"):
            checks.append("Verify the original disc codec qualifies for the MPEG-2 or VC-1 exception.")
            if "bluray" not in re.sub(r"[^a-z]", "", (meta.source or "").lower()):
                raise ValueError("Expected original BluRay video or an MPEG-2 HDTV recording")
    elif codec not in {H264, H265}:
        raise ValueError("Unsupported AnimeZ video codec")
    depth = re.sub(r"[\s-]*bits?$", "", str(video.get("bit depth") or meta.bit_depth or "").lower())
    if depth in {"", "0"}:
        checks.append("Confirm 8-bit or 10-bit video.")
    elif depth not in {"8", "10"}:
        raise ValueError("AnimeZ requires 8-bit or 10-bit video")
    numbered = list(enumerate(tracks, 1))
    main_tracks = [(index, track) for index, track in numbered if not _is_commentary_audio(track)] or numbered
    commentary_excluded = len(main_tracks) < len(tracks)
    measurements = _audio_measurements(meta)
    truehd = ac3 = False
    for index, track in main_tracks:
        fmt = track.get("format", "").upper()
        if not fmt:
            checks.append("Confirm audio codecs and AC-3 compatibility for TrueHD.")
        elif fmt == "MPEG AUDIO" and "3" in track.get("format profile", ""):
            fmt = "MP3"
        elif not re.match(r"^(?:AAC|HE-AAC|MP3|AC-?3|E-?AC-?3|DTS|FLAC|L?PCM|WAV|OPUS|MLP FBA|DOLBY TRUEHD|TRUEHD)\b", fmt):
            raise ValueError("Unsupported AnimeZ audio codec")
        ac3 |= fmt in {"AC-3", "AC3"}
        truehd |= "TRUEHD" in fmt or "MLP FBA" in fmt
        rate = _audio_kbps(track.get("bit rate", ""))
        # At either boundary use the exact rate when it agrees with the rounded report.
        if rate in (127, 128):
            measured = measurements.get((track.get("id", ""), track.get("title", "")))
            if measured is not None and abs(measured - rate) <= 0.5:
                rate = measured
        if rate is not None and rate < 128 and meta.type not in {"WEBDL", "WEB-DL"}:
            # A 128 kb/s encode can average slightly less. Only this track's own label qualifies.
            if rate >= 127 and _AUDIO_128_LABEL.search(track.get("title", "")):
                continue
            details = " ".join(filter(None, (track.get("language"), track.get("format"))))
            label = f"Audio #{index} ({details})" if details else f"Audio #{index}"
            reason = "The track has no 128 kb/s label" if rate >= 127 else "This is below the tolerance for a 128 kb/s track"
            raise ValueError(f"{label} measures {rate:g} kb/s. {reason}. Only WEB-DL is exempt.")
    if truehd and not ac3:
        checks.append("Confirm embedded AC-3 compatibility or supply an AC-3 track for TrueHD.")
    audio_override = [track.get("language") for _, track in main_tracks] if commentary_excluded else None
    tags = _detected_language_tags(meta, sections, checks, audio_override=audio_override)
    hdr = f"{meta.hdr or ''} {video.get('hdr format', '')}".upper()
    if "HDR10+" in hdr:
        tags.append("HDR10+")
    elif "HDR10" in hdr:
        tags.append("HDR10")
    if codec == H265:
        tags.append("HEVC")
    if depth == "10":
        tags.append("10-bit")
    return tags


@dataclass(frozen=True)
class AnimeZTitle:
    name: str
    collection: str
    coverage: str | None
    expected_files: int
    checks: list[str]
    unresolved: list[str]


def special_label(count: int) -> str:
    return "Special" if count == 1 else "Specials"


def review_title(
    meta: Meta,
    report: Path | None,
    *,
    title: str,
    year: int,
    format_name: str,
    episodes: str | None = None,
    complete: bool = False,
    airing: str | None = None,
    special_count: int = 0,
    extras: bool = False,
    require_report: bool = True,
) -> AnimeZTitle:
    """Build the same title for the app preview and for submission."""
    reminders = [
        "Verify the AniDB main title, one catalog entry, duplicate status and upload rights.",
        "Review credits, adult flag, screenshots, full MediaInfo and seeding requirements.",
    ]
    checks: list[str] = []
    group = (meta.tag or "").removeprefix("-").strip().strip("[]")
    name = title.strip().removesuffix(f" [{group}]")
    has_year = bool(re.search(r"\([12]\d{3}\)", name))
    collection = "Complete" if complete or format_name == "MOVIE" else "Batch" if meta.tv_pack else "Single"
    if collection == "Complete" and airing == "ongoing":
        raise ValueError("An ongoing entry cannot be Complete")
    if airing == "finished" and collection == "Single" and format_name in {"TV", "TV_SHORT"}:
        raise ValueError("Finished TV requires a full season or series pack")
    coverage = None
    expected_files = 1
    if format_name == "MOVIE":
        if episodes or meta.episode or meta.tv_pack or meta.category == "TV":
            raise ValueError("Movie selection conflicts with episodic metadata")
    elif complete and not meta.tv_pack and not (episodes or meta.episode):
        reminders.append("Confirm that this single video covers the entire entry.")
    else:
        if meta.category == "MOVIE":
            raise ValueError("Episodic selection conflicts with movie metadata")
        pattern = re.compile(r"E?(\d+)(?:-E?(\d+))?", re.I)
        match = pattern.fullmatch(episodes or str(meta.episode))
        if not match or bool(match[2]) != bool(meta.tv_pack):
            raise ValueError("Enter a pack range such as 01-13 or 14-26" if meta.tv_pack else "Enter a single episode number")
        start = int(match[1])
        if episodes and meta.episode:
            recorded = pattern.fullmatch(str(meta.episode))
            if not recorded or (int(recorded[1]), int(recorded[2] or 0)) != (start, int(match[2] or 0)):
                raise ValueError("Episode selection conflicts with the release")
        if meta.tv_pack:
            end = int(match[2])
            if end <= start:
                raise ValueError("Episode range must be increasing")
            expected_files = end - start + 1
            coverage = f"{start:02d}-{end:02d}"
            if not complete and meta.season and not has_year and not re.search(r"\bSeason\s+\d+\b", name, re.I):
                season_match = re.fullmatch(r"S?(\d+)", str(meta.season).strip(), re.I)
                if season_match and int(season_match[1]) != 1:
                    name += f" (Season {int(season_match[1]):02d})"
            reminders.append("Verify all episodes in the season, cour or entire entry, or all available episodes for an ongoing catch-up.")
        else:
            coverage = f"{start:02d}"
            if complete:
                reminders.append("Confirm this episode constitutes the entire entry.")
            elif format_name in {"TV", "TV_SHORT"}:
                reminders.append("Confirm still airing, upload sequence and group/resolution exclusivity.")
        if not complete:
            name += f" - {coverage}"
    if special_count:
        reminders.append("Confirm the special shares the same AniDB ID." if special_count == 1 else "Confirm the specials share the same AniDB ID.")
        name += f" + {special_label(special_count)}"
    if extras:
        if meta.type != "REMUX" or format_name == "MOVIE":
            raise ValueError("Extras require a remux in this video-only workflow")
        reminders.append("Confirm the remux extras are eligible for this entry.")
        name += " + Extras"
    if not has_year:
        name += f" ({year})"
    tags = media_tags(meta, report, checks, require_report=require_report)
    if group:
        name += f" [{group}]"
    name += "".join(f" [{tag}]" for tag in tags)
    return AnimeZTitle(name, collection, coverage, expected_files, reminders + checks, checks)


_EPISODE_PREFIX = r"(?:S(\d{1,3})E|(?<![a-z0-9])E(?:p(?:isode)?)?[ ._#]*|\s-\s+|^)"
_HALF_EPISODE = re.compile(rf"{_EPISODE_PREFIX}(\d{{1,6}}\.5)(?:v\d+)?(?=$|[\s\[\]()_.-])", re.I)


def half_episode(filename: str) -> str | None:
    """Look only at episode positions, never arbitrary decimals like DDP5.1 in the title."""
    match = _HALF_EPISODE.search(unicodedata.normalize("NFKC", Path(filename).stem))
    return match[2] if match else None


_SPECIAL_MARKER = re.compile(r"(?:^|[\W_])(?:specials?|S00E\d+|SP\d+)(?=$|[\W_])", re.I)
_EXTRA_MARKER = re.compile(r"(?:^|[\W_])(?:extras?|bonus|NCOP\d*|NCED\d*|creditless|trailers?)(?=$|[\W_])", re.I)


def _without_series_title(filename: str, *titles: str) -> str:
    folder, separator, name = filename.rpartition("/")
    for title in titles:
        words = re.findall(r"[^\W_]+", title or "")
        if words and (_SPECIAL_MARKER.search(title) or _EXTRA_MARKER.search(title)):
            pattern = r"[\W_]+".join(map(re.escape, words))
            masked = re.sub(rf"(?<![^\W_]){pattern}(?=[\W_]|$)", "series", name, count=1, flags=re.I)
            if masked != name:
                return folder + separator + masked
    return filename


def classify_video(filename: str, *, in_pack: bool = True, format_name: str = "") -> tuple[str, int | None, int | None]:
    """Classify a relative path consistently for pack inference and torrent review."""
    if not in_pack and format_name in {"SPECIAL", "OVA"}:
        primary = re.search(r"(?:^|[\W_])(?:S00E|SP)(\d+)(?=$|[\W_])", Path(filename).stem, re.I)
        if primary and not half_episode(filename):
            return "episodes", None, int(primary[1])
    if _SPECIAL_MARKER.search(filename):
        return "specials", None, None
    if _EXTRA_MARKER.search(filename):
        return "extras", None, None
    stem = unicodedata.normalize("NFKC", Path(filename).stem)
    # Detect E10.5 before treating the dot after E10 as a filename separator.
    if half := _HALF_EPISODE.search(stem):
        return "specials", int(half[1]) if half[1] else None, None
    if compound := re.search(rf"{_EPISODE_PREFIX}\d+(?:v\d+)?(?:-E?|E)\d+(?:v\d+)?(?![ ._-]*bit\b)(?=$|[\W_])", stem, re.I):
        return "multi", int(compound[1]) if compound[1] else None, None
    match = re.search(r"(?:S(\d+)E|(?<![a-z0-9])E|\s-\s+|^(?=\d+(?:v\d+)?$))(\d{1,6})(?:v\d+)?(?=$|[\s\[\]()_.-])", stem, re.I)
    if match:
        return "episodes", int(match[1]) if match[1] else None, int(match[2])
    if not in_pack:
        return "episodes", None, None
    if prefix := re.match(r"(\d{1,3})(?:v\d+)?(?:\s+-\s+|\.\s+)(?=[^\d\s])", stem, re.I):
        return "episodes", None, int(prefix[1])
    # Use UA's anime filename parser for Ep01, Episode 01, [01], 2x01 and numbers before media tags.
    parsed = cast(dict[str, Any], cast(Any, anitopy).parse(Path(filename).name) or {})
    episode = str(parsed.get("episode_number", ""))
    season = str(parsed.get("anime_season", ""))
    return "episodes", int(season) if re.fullmatch(r"\d{1,3}", season) else None, int(episode) if re.fullmatch(r"\d{1,6}", episode) else None


def count_specials(names: Sequence[str], meta: Meta, title: str = "") -> int:
    # Special markers are recognized before regular episode number parsing.
    return sum(classify_video(_without_series_title(name, meta.title, title), in_pack=False)[0] == "specials" for name in names)


def _base_torrent(job: Path) -> Path:
    manifest = TorrentManifest(job.parent.parent, job.name)
    torrent = manifest.selected_path("ANIMEZ") or manifest.default_path(promote=False)
    if torrent is None:
        if manifest.path.exists():
            raise ValueError("No usable base torrent in release manifest")
        torrent = job / "BASE.torrent"
    return torrent


def _torrent_filenames(info: dict[bytes, Any]) -> list[str]:
    if b"files" not in info:
        return [info[b"name"].decode()]
    return ["/".join(part.decode() for part in item[b"path"]) for item in info[b"files"]]


def pack_filenames(meta: Meta, job: Path | None) -> list[str]:
    # Use the actual pack when available. Before hashing, keep subfolders such as Specials/.
    if job is not None:
        try:
            return _torrent_filenames(_read_torrent(_base_torrent(job))[b"info"])
        except OSError, ValueError:
            pass
    root = Path(meta.path) if meta.path else None
    names: list[str] = []
    for path in map(Path, meta.filelist or []):
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        if root and path.is_relative_to(root):
            path = path.relative_to(root)
        names.append(path.name if path.is_absolute() else path.as_posix())
    return names


def _pack_span(meta: Meta, names: Sequence[str]) -> tuple[int, int] | None:
    if recorded := re.fullmatch(r"E?(\d+)-E?(\d+)", meta.episode, re.I):
        return int(recorded[1]), int(recorded[2])
    numbers: set[int] = set()
    seasons: set[int] = set()
    for name in names:
        kind, season, number = classify_video(_without_series_title(name, meta.title))
        if kind == "multi":
            return None
        if kind != "episodes":
            continue
        if season is not None:
            seasons.add(season)
        if number is None or number in numbers:
            return None
        numbers.add(number)
    if len(seasons) > 1 or len(numbers) < 2 or max(numbers) - min(numbers) + 1 != len(numbers):
        return None
    return min(numbers), max(numbers)


def pack_coverage(meta: Meta, names: Sequence[str], answer: str = "") -> str:
    """A supplied count can stand for 01-N. Prefer a proven span for later batches."""
    if answer and not re.fullmatch(r"\d{1,6}", answer):
        match = re.fullmatch(r"E?(\d{1,6})-E?(\d{1,6})", answer, re.I)
        return answer if match and int(match[1]) < int(match[2]) else ""
    span = _pack_span(meta, names)
    if answer:
        count = int(answer)
        if count < 2 or (span and span[1] - span[0] + 1 != count):
            return ""
        span = span or (1, count)
    return f"{span[0]:02d}-{span[1]:02d}" if span else ""


def _classify_files(
    info: dict[bytes, Any], names: Sequence[str], review: AnimeZTitle, specials: bool, extras: bool, meta: Meta, title: str, format_name: str
) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {"episodes": [], "specials": [], "extras": []}
    numbers: list[int] = []
    seasons: set[int] = set()
    for filename in names:
        kind, season, number = classify_video(_without_series_title(filename, meta.title, title), in_pack=meta.tv_pack, format_name=format_name)
        if kind == "multi":
            if not meta.tv_pack:
                raise ValueError("A multi-episode filename conflicts with a single episode")
            kind = "episodes"
        groups[kind].append(filename)
        if number is not None:
            numbers.append(number)
        if season is not None:
            seasons.add(season)
    if not specials and any(map(half_episode, groups["specials"])):
        raise ValueError("The pack contains a half episode. Declare specials only if they share the same AniDB entry.")
    if bool(groups["specials"]) != specials or bool(groups["extras"]) != extras:
        raise ValueError("The declared specials or extras do not match the torrent files")
    if len(groups["episodes"]) != review.expected_files:
        raise ValueError(f"Episode coverage conflicts with the torrent: found {len(groups['episodes'])} regular videos for {review.expected_files} expected")
    labels: set[int | None] = set()
    if meta.tv_pack or format_name not in {"SPECIAL", "OVA"}:
        for path in groups["episodes"]:
            labels.update(season_labels(Path(path).name, filename=True))
    if meta.tv_pack:
        # Some releases use bare episode numbers inside season folders.
        folders = {info[b"name"].decode()}
        for path in groups["episodes"]:
            folders.update(path.split("/")[:-1])
        for folder in folders:
            labels.update(season_labels(folder, filename=False))
    seasons.update(value for value in labels if value is not None)
    claimed = re.fullmatch(r"S?(\d+)", str(meta.season or meta.season_int or "").strip(), re.I)
    if seasons and ((claimed and seasons != {int(claimed[1])}) or (meta.season_int and seasons != {int(meta.season_int)})):
        raise ValueError("The torrent season conflicts with the claimed season")
    if None in labels or (seasons and not claimed):
        review.unresolved.append("Confirm that the torrent matches the claimed season.")
    if review.coverage:
        start, *ends = map(int, review.coverage.split("-"))
        end = ends[0] if ends else start
        if len(seasons) > 1 or len(set(numbers)) != len(numbers) or any(n < start or n > end for n in numbers):
            raise ValueError("The torrent episode numbers conflict with the claimed coverage")
        if ends and len(numbers) != review.expected_files:
            review.unresolved.append("Confirm the episode numbers of files without unambiguous episode labels.")
    return groups


class MissingScreenshotsError(ValueError):
    def __init__(self, missing: int) -> None:
        super().__init__("Need six distinct full-size screenshots")
        self.missing = missing


def _files_stamp(job: Path, torrent: Path, report: Path, screenshots: Sequence[str], meta: Meta) -> str:
    """Stamp only the files AnimeZ will actually submit so unrelated manifest writes do not invalidate a review."""
    paths = [torrent, report, *(job / "screenshots" / name for name in screenshots)]
    stamps = []
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return ""
        stamps.append((str(path.resolve()), stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return hashlib.sha256(json.dumps([meta.video_width, meta.video_height, stamps]).encode()).hexdigest()


def _input_stamp(job: Path, meta: Meta, torrent: Path, report: Path) -> str:
    """Invalidate reusable local checks whenever relevant metadata or artifacts change."""
    attributes = (
        "title",
        "category",
        "resolution",
        "type",
        "source",
        "season",
        "season_int",
        "episode",
        "tv_pack",
        "tag",
        "video_width",
        "video_height",
        "video_codec",
        "video_encode",
        "bit_depth",
        "hdr",
        "audio_languages",
        "subtitle_languages",
        "hardcoded_subs",
        "hardcoded_subs_language",
        "original_language",
    )
    inputs = {key: getattr(meta, key) for key in attributes}
    inputs["audio_measurements"] = list(_audio_measurements(meta).items())
    inputs["subtitle_tracks"] = [fields for kind, fields in _mediainfo_sections_from_meta(meta) if kind == "text"]
    paths = [torrent, report, job / "screenshot_manifest.json", *screenshot_manifest.files(job.parent.parent, job.name)]
    stamps = []
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        stamps.append((str(path.resolve()), stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return hashlib.sha256(json.dumps([inputs, stamps], default=str).encode()).hexdigest()


def prepare(
    job: Path,
    *,
    anime_id: int,
    mal_id: int,
    title: str,
    year: int,
    format_name: str,
    episodes: str | None = None,
    complete: bool = False,
    airing: str | None = None,
    specials: bool = False,
    extras: bool = False,
    meta: Meta | None = None,
    anidb_id: int = 0,
    episode_count: int = 0,
    preview: bool = False,
    previous: AnimeZReleaseReview | None = None,
) -> AnimeZReleaseReview:
    """Review one explicitly selected AnimeZ record against a UA job."""
    job = job.resolve(strict=not preview)
    if job.parent.name != "tmp":
        raise ValueError("Select a release directory under tmp")
    if meta is None:
        metadata: object = json.loads((job / "meta.json").read_text(encoding="utf-8-sig"))
        if not isinstance(metadata, dict):
            raise ValueError("Expected a UA release metadata object")
        meta = Meta(cast(dict[str, Any], metadata))
    if anime_id <= 0 or mal_id <= 0 or str(meta.mal_id) != str(mal_id):
        raise ValueError("Confirm the AnimeZ record and its matching MAL ID")
    if not title.strip() or not 1000 <= year <= 9999 or format_name not in FORMATS or meta.resolution not in RESOLUTIONS:
        raise ValueError("Check the title, year, anime format and progressive resolution")
    if not preview and (not meta.audio_languages or not meta.video_width or not meta.video_height):
        raise ValueError("Missing audio languages or video dimensions")
    report = job / "MEDIAINFO_CLEANPATH.txt"
    torrent = _base_torrent(job)
    if specials and not meta.tv_pack:
        raise ValueError("Included specials require a series pack")
    selection: AnimeZSelection = {
        "episode_count": episode_count,
        "anime_id": anime_id,
        "mal_id": mal_id,
        "anidb_id": anidb_id,
        "title": title,
        "year": year,
        "format_name": format_name,
        "episodes": episodes,
        "complete": complete,
        "airing": airing,
        "specials": specials,
        "extras": extras,
    }
    stamp = _input_stamp(job, meta, torrent, report) if report.is_file() and torrent.is_file() else ""
    if previous and stamp and previous.get("input_stamp") == stamp and previous["selection"] == selection and (preview or len(previous["screenshots"]) >= 6):
        return previous
    info = _read_torrent(torrent)[b"info"] if not preview or torrent.is_file() else None
    names = _torrent_filenames(info) if info is not None else pack_filenames(meta, None)
    if meta.tv_pack and format_name != "MOVIE" and (not episodes or episodes.isdecimal()):
        coverage = pack_coverage(meta, names, episodes or "")
        if episodes and not coverage:
            raise ValueError("The episode count must match the pack. Enter the actual range, for example 01-13 or 14-26.")
        episodes = selection["episodes"] = coverage or None
    review = review_title(
        meta,
        report,
        title=title,
        year=year,
        format_name=format_name,
        episodes=episodes,
        complete=complete,
        airing=airing,
        special_count=count_specials(names, meta, title) if specials else 0,
        extras=extras,
        require_report=not preview or report.is_file(),
    )
    checks = review.unresolved
    warnings: list[str] = []
    if complete and format_name != "MOVIE" and ((review.coverage and int(review.coverage.split("-")[0]) != 1) or (episode_count and review.expected_files != episode_count)):
        raise ValueError("Complete requires the entire catalog episode range starting at episode 1")
    if episode_count and airing == "finished" and review.coverage:
        start_ep, *end_eps = map(int, review.coverage.split("-"))
        end_ep = end_eps[0] if end_eps else start_ep
        if end_ep > episode_count:
            warnings.append(f"Episode range {review.coverage} exceeds finished AnimeZ catalog entry ({episode_count} episodes) — episodes do not line up.")
        elif meta.tv_pack and not complete and (start_ep > 1 or end_ep < episode_count):
            warnings.append(f"Episode range {review.coverage} has fewer episodes than the finished AnimeZ catalog entry ({episode_count} episodes) — episodes do not line up.")
    reminders = list(review.checks)
    if format_name in {"SPECIAL", "MUSIC"}:
        reminders.append("Confirm that this special content is eligible under the selected catalog entry.")
    if meta.tv_pack and airing != "finished":
        reminders.append("Confirm the pack includes all available episodes and respects release ownership.")
    files: dict[str, list[str]] = {}
    if info is not None:
        files = _classify_files(info, names, review, specials, extras, meta, title, format_name)
        if len(files["episodes"]) == 1 and b"files" in info and not specials and not extras:
            reminders.append("Confirm the single-file folder carries essential information.")
        extensions = {Path(name).suffix.lower() for group in files.values() for name in group}
        if extensions & {".ogg", ".ogm"}:
            checks.append("Verify no better version exists for this OGG/OGM release.")
        if len(extensions) > 1:
            checks.append("Confirm an exception permits mixed containers.")
    screenshots = (
        list(previous["screenshots"])
        if previous
        and (preview or len(previous["screenshots"]) >= 6)
        and previous.get("files_stamp")
        and _files_stamp(job, torrent, report, previous["screenshots"], meta) == previous["files_stamp"]
        else select_screenshots(job, meta)
    )
    if not preview and len(screenshots) < 6:
        raise MissingScreenshotsError(6 - len(screenshots))
    files_stamp = _files_stamp(job, torrent, report, screenshots, meta) if report.is_file() and torrent.is_file() else ""
    return {
        "selection": selection,
        "input_stamp": stamp,
        "files_stamp": files_stamp,
        "files": files,
        "unresolved": checks,
        "warnings": warnings,
        "anime_id": anime_id,
        "mal_id": mal_id,
        "name": review.name,
        "format": format_name,
        "collection": review.collection,
        "episodes": review.coverage,
        "manual_checks": list(dict.fromkeys(reminders + checks + warnings)),
        "resolution": meta.resolution,
        "ua_source": meta.source,
        "ua_type": meta.type,
        "audio": meta.audio_languages,
        "subtitles": detected_subtitles(meta, report),
        "original_language": meta.original_language,
        "media_info": report.name,
        "base": torrent.relative_to(job).as_posix(),
        "screenshots": screenshots,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    preview = commands.add_parser("prepare", help="Preview a manually selected AnimeZ record")
    preview.add_argument("job", type=Path)
    for flag in ("anime-id", "mal-id", "year"):
        preview.add_argument("--" + flag, type=int, required=True)
    preview.add_argument("--title", required=True, help="Exact AniDB main title, including any year in it")
    preview.add_argument("--format", dest="format_name", choices=FORMATS, required=True)
    preview.add_argument("--episodes", help="Episode number, pack range (14-26) or pack count starting at episode 1 (13 for 01-13)")
    preview.add_argument("--complete", action="store_true", help="The upload covers the entire database entry")
    preview.add_argument("--airing", choices=("ongoing", "finished"))
    preview.add_argument("--specials", action="store_true", help="Includes specials under the same AniDB ID")
    preview.add_argument("--extras", action="store_true", help="Includes eligible remux extras")
    check = commands.add_parser("verify", help="Compare a downloaded AnimeZ torrent with the UA base")
    check.add_argument("base", type=Path)
    check.add_argument("published", type=Path)
    check.add_argument("--source")
    check.add_argument("--expected-hash")
    args = vars(parser.parse_args())
    try:
        if args.pop("command") == "prepare":
            print(json.dumps(prepare(**args), indent=2))
        else:
            print("Matching payload. Published v1 info hash:", verify(**args))
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
