# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Compare what the release name claims with what MediaInfo measures.

A renamed or wrongly tagged release keeps its claims: a "DUAL" with one language, a "2160p" that is
an upscale label on a 1080p file, "DV" on an SDR video. Only claims the file disproves are reported;
the source (WEB-DL, BluRay) and the service are not in MediaInfo, and a track language is only its tag.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

VIDEO_CODECS = (
    ("HEVC", r"[HX][ .]?265|HEVC"),
    ("AVC", r"[HX][ .]?264|AVC"),
    ("AV1", r"AV1"),
    ("VP9", r"VP9"),
)
AUDIO_CODECS = {"DDP": "E-AC-3", "DD+": "E-AC-3", "EAC3": "E-AC-3", "DD": "AC-3", "AC3": "AC-3", "AAC": "AAC", "FLAC": "FLAC", "OPUS": "Opus"}
CHANNEL_COUNTS = {"1.0": 1, "2.0": 2, "5.1": 6, "7.1": 8}
UNKNOWN_LANGUAGES = frozenset({"", "und", "zxx", "mis", "mul", "xx"})


def _claim(pattern: str, text: str) -> str | None:
    match = re.search(rf"(?<![A-Z0-9])(?:{pattern})(?![A-Z0-9])", text, re.IGNORECASE)
    return match.group(0) if match else None


def _number(value: Any) -> int:
    match = re.match(r"\d+", str(value or ""))
    return int(match.group(0)) if match else 0


def _tags(name: str) -> str:
    """The technical part of the name, so words of a title ("Dual", "HDR") or a group are not claims."""
    match = re.search(r"[ ._(\[](?:(?:19|20)\d{2}|S\d{1,4}(?:E\d+)*|\d{3,4}[pi])(?=[ ._)\]-])", name, re.IGNORECASE)
    if not match:
        return ""
    # An episode title sits between the episode number and the resolution.
    episode = re.search(r"[ ._]S\d{1,4}[ ._]?E\d+.*?(?=[ ._]\d{3,4}[pi][ ._-])", name, re.IGNORECASE)
    tags = name[episode.end() if episode else match.start() :]
    return re.sub(r"-[^-. ]+(?:\.\w{2,4})?$", "", tags)


def _resolution(width: int, height: int) -> int:
    """Resolution class of a video, with room for cropped and 4:3 frames."""
    if width > 2600 or height > 1500:
        return 2160
    if width > 1300 or height > 800:
        return 1080
    if width > 1000 or height > 700:
        return 720
    return 480


def name_mismatches(name: str, tracks: Sequence[Mapping[str, Any]]) -> list[str]:
    """Claims in ``name`` that the MediaInfo ``tracks`` disprove, as messages for the uploader."""
    tags = _tags(name)
    video = next((track for track in tracks if track.get("@type") == "Video"), None)
    audio = [track for track in tracks if track.get("@type") == "Audio" and "commentary" not in str(track.get("Title") or "").lower()]
    problems: list[str] = []

    if video is not None:
        width, height = _number(video.get("Width")), _number(video.get("Height"))
        resolution = _claim(r"(?:2160|1080|720)[pi]", tags)
        if resolution and width and height and _number(resolution) != _resolution(width, height):
            problems.append(f"name says {resolution}, video is {width}x{height}")

        codec = str(video.get("Format") or "")
        for expected, pattern in VIDEO_CODECS:
            claim = _claim(pattern, tags)
            if claim and codec and codec != expected:
                problems.append(f"name says {claim}, video is {codec}")

        hdr_format = " ".join(str(video.get(key) or "") for key in ("HDR_Format", "HDR_Format_Compatibility"))
        transfer = " ".join(str(video.get(key) or "") for key in ("transfer_characteristics", "transfer_characteristics_Original"))
        if (claim := _claim(r"DV|DoVi", tags)) and "Dolby Vision" not in hdr_format:
            problems.append(f"name says {claim}, video has no Dolby Vision")
        if (claim := _claim(r"HDR(?:10)?(?:\+|P(?:lus)?)?", tags)) and not hdr_format.strip() and not re.search(r"PQ|HLG", transfer):
            problems.append(f"name says {claim}, video is SDR")

    # A compatibility track repeats a language, but the name may state its codec.
    languages = [str(track.get("Language") or "").lower() for track in audio if "compatibility" not in str(track.get("Title") or "").lower()]
    if languages and not UNKNOWN_LANGUAGES.intersection(languages):
        distinct = sorted(set(languages))
        for pattern, minimum in ((r"DUAL(?:[ .-]?AUDIO)?", 2), (r"MULTI", 2)):
            claim = _claim(pattern, tags)
            if claim and len(distinct) < minimum:
                problems.append(f"name says {claim}, audio is only in: {', '.join(distinct)}")

    found = [(str(track.get("Format") or ""), _number(track.get("Channels"))) for track in audio]
    # A track without a measured format proves nothing, nor does a missing channel count (0).
    measured = bool(found) and all(track_codec for track_codec, _ in found)
    for match in re.finditer(r"(?<![A-Z0-9])(DDP|DD\+|DD|E-?AC-?3|AC-?3|AAC|FLAC|OPUS)(?:[ .]?([1257]\.[01]))?(?![A-Z0-9])", tags, re.IGNORECASE):
        codec, channels = AUDIO_CODECS[match.group(1).upper().replace("-", "")], CHANNEL_COUNTS.get(match.group(2) or "")
        if measured and not any(codec == found_codec and (channels is None or found_channels in (0, channels)) for found_codec, found_channels in found):
            problems.append(f"name says {match.group(0)}, audio is {', '.join(dict.fromkeys(f'{found_codec} {found_channels}ch' for found_codec, found_channels in found))}")
    if (
        _claim("Atmos", tags)
        and audio
        and not any("Atmos" in str(track.get("Format_Commercial_IfAny") or "") or "JOC" in str(track.get("Format_AdditionalFeatures") or "") for track in audio)
    ):
        problems.append("name says Atmos, no audio track has it")
    return problems
