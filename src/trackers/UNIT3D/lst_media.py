# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""LST wiki 26, non-disc MediaInfo requirements for movies and TV."""

import re
from dataclasses import dataclass, field
from typing import Any, cast

from src.meta import Meta
from src.slot_rules.profile import AV1, H264, H265, SD, codec_from_text, language_code, normalize_resolution, parse_mediainfo_text

type Track = dict[str, Any]


@dataclass
class MediaFindings:
    errors: list[str] = field(default_factory=list[str])
    reviews: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])
    required_notes: set[str] = field(default_factory=set[str])
    generated_notes: list[str] = field(default_factory=list[str])

    def should(self, meta: Meta, reason: str) -> None:
        # SHOULD becomes mandatory for a personal release.
        (self.errors if meta.personalrelease else self.warnings).append(reason)


def _value(track: Track, *keys: str) -> str:
    # UA's export uses {} as a placeholder for missing MediaInfo fields.
    for key in keys:
        value = track.get(key)
        if isinstance(value, str | int | float) and str(value).strip():
            return str(value).strip()
    return ""


def _number(text: str) -> int | None:
    match = re.match(r"\d{1,3}\b", text)
    return int(match[0]) if match else None


def _flag(track: Track, key: str) -> bool | None:
    value = _value(track, key).lower()
    if value in {"yes", "1", "true"}:
        return True
    return False if value in {"no", "0", "false"} else None


def media_tracks(meta: Meta) -> list[Track]:
    media = (meta.mediainfo or {}).get("media")
    raw = cast(Track, media).get("track") if isinstance(media, dict) else None
    return [cast(Track, item) for item in cast(list[object], raw) if isinstance(item, dict)] if isinstance(raw, list) else []


def is_legacy_video(meta: Meta) -> bool:
    """Identify XviD/DivX without trusting a tag that contradicts the video format."""
    video = next((t for t in media_tracks(meta) if t.get("@type") == "Video"), {})
    fmt = _value(video, "Format").lower()
    if fmt not in {"", "mpeg-4 visual", "mpeg-4 part 2", "xvid", "divx"}:
        return False
    fields = [_value(video, key) for key in ("CodecID", "CodecID_Hint", "Encoded_Library_Name", "Encoded_Library")]
    return bool(re.search(r"\b(?:xvid|divx|div[3456]|dx50)\b", " ".join([fmt, *fields, meta.video_encode or "", meta.video_codec or ""]), re.I))


def _rate_control(settings: str) -> tuple[set[str], set[str]]:
    # Match entire options, including conflicting duplicates. In particular, a
    # first pass or merely writing a stats file is not an x265 second pass.
    options = re.findall(r"(?<![\w-])(rc|stats-read)\s*=\s*([\w.-]+)", settings.lower())
    return {value for key, value in options if key == "rc"}, {value for key, value in options if key == "stats-read"}


def _check_video(meta: Meta, video: Track, result: MediaFindings) -> None:
    if meta.type not in {"ENCODE", "DVDRIP", "WEBRIP"} or is_legacy_video(meta):
        return
    fmt = _value(video, "Format")
    library = _value(video, "Encoded_Library_Name", "Encoded_Library", "Writing_library")
    settings = _value(video, "Encoded_Library_Settings")
    if not settings or meta.valid_mi_settings is False:
        result.errors.append("Encodes and WEBRips require encoding settings in MediaInfo.")
    if meta.type == "WEBRIP":
        return  # The encode rate-control, codec and audio tiers do not apply to WEBRips.

    codec = codec_from_text(fmt or f"{meta.video_encode} {meta.video_codec}")
    if codec not in {H264, H265, AV1} or (codec == AV1 and not meta.anime):
        result.errors.append("Encodes must use x264, x265 or AV1 (anime only).")
        return
    res = normalize_resolution(meta.resolution)
    if codec != H264 and (meta.sd or res in {SD, "720p"}):
        result.errors.append("720p and lower encodes require x264.")
    if not settings:
        return

    modes, reads = _rate_control(settings)
    if codec == AV1:
        # AV1 encoders do not share x26x's option syntax or numeric rc values.
        if modes & {"cbr", "cqp", "qp"} or re.search(r"\b(?:CBR|constant bitrate)\b", settings, re.I):
            result.errors.append("AV1 encodes require CRF or two-pass ABR.")
        elif modes not in ({"crf"}, {"2pass"}) and not re.search(r"\bcrf\s*[:= ]\s*\d+", settings, re.I):
            result.reviews.append("Verify CRF or two-pass ABR in the AV1 encoder settings.")
        return

    encoder = "x264" if codec == H264 else "x265"
    if library and not re.search(rf"\b(?:lib)?{encoder}\b", library, re.I):
        result.errors.append(f"The MediaInfo encoding library must be {encoder}.")
    two_pass = modes == {"2pass"} if codec == H264 else modes == {"abr"} and reads == {"2"}
    if modes != {"crf"} and not two_pass:
        expected = "rc=2pass" if codec == H264 else "rc=abr with stats-read=2"
        result.errors.append(f"{encoder} requires CRF or two-pass ABR (rc=crf or {expected}).")


def submitted_video_errors(meta: Meta, info: str) -> list[str]:
    """Check the report actually submitted, which can differ from the JSON used in preparation."""
    if meta.type not in {"ENCODE", "DVDRIP", "WEBRIP"} or is_legacy_video(meta):
        return []
    sections = parse_mediainfo_text(info)
    fields = next((values for name, values in sections if name == "video"), {})
    if len(sections) == 1 and not sections[0][0]:
        fields = sections[0][1]
    settings = fields.get("encoding settings", "")
    if not settings:
        return ["The submitted MediaInfo must include video encoding settings."]

    prepared = next((t for t in media_tracks(meta) if t.get("@type") == "Video"), {})
    fmt = _value(prepared, "Format") or meta.video_codec or meta.video_encode
    reported = fields.get("format") or fmt
    if codec_from_text(fmt) and codec_from_text(fmt) != codec_from_text(reported):
        return ["The video codec in the submitted MediaInfo differs from the prepared release."]
    result = MediaFindings()
    _check_video(meta, {"Format": reported, "Encoded_Library": fields.get("writing library"), "Encoded_Library_Settings": settings}, result)
    previous = _value(prepared, "Encoded_Library_Settings")
    if previous and (_rate_control(previous) != _rate_control(settings) or (result.reviews and previous != settings)):
        result.errors.append("The rate control in the submitted MediaInfo differs from the prepared release.")
    return result.errors


def _audio_codec(track: Track) -> str:
    fmt = _value(track, "Format", "CodecID").upper().removeprefix("A_")
    details = " ".join([fmt, *(_value(track, k).upper() for k in ("Format_Profile", "Format_AdditionalFeatures", "Format_Commercial_IfAny"))])
    if "TRUEHD" in details or fmt.startswith("MLP FBA"):
        return "TrueHD"
    if fmt.startswith("DTS"):
        if re.search(r"\b(?:XLL|MA|MASTER AUDIO|DTS:X)\b", details):
            return "DTS-HD MA"
        if re.search(r"\b(?:XBR|HRA|HIGH RESOLUTION|HR)\b", details):
            return "DTS-HD HRA"
    if fmt in {"DD+", "DDP", "EAC3", "E-AC-3", "DOLBY DIGITAL PLUS"}:
        return "E-AC-3"
    if fmt in {"DD", "AC3", "AC-3", "DOLBY DIGITAL"}:
        return "AC-3"
    if fmt in {"LPCM", "LINEAR PCM"} or fmt.startswith("PCM"):
        return "LPCM"
    return fmt


def _commentary_or_score(track: Track) -> bool:
    service = _value(track, "ServiceKind")
    return bool(re.search(r"\b(?:commentar(?:y|ies)|isolated (?:score|music))\b", _value(track, "Title"), re.I) or re.search(r"\b(?:C|commentary)\b", service, re.I))


def _channel_count(track: Track) -> int | None:
    channel_text = _value(track, "Channels_Original", "Channels", "Channel(s)")
    layout = re.match(r"^(\d)\.(\d)\b", channel_text)
    return int(layout[1]) + int(layout[2]) if layout else _number(channel_text)


def _supplement(track: Track) -> bool:
    return _commentary_or_score(track) or bool(re.search(r"\b(?:interview|novelty)\b", _value(track, "Title"), re.I))


def _compatibility_tracks(audio: list[Track], result: MediaFindings) -> set[int]:
    """Pair each TrueHD track with a distinct, compatible DD track of its language."""
    codes = [_audio_codec(track) for track in audio]
    languages = [language_code(_value(track, "Language")) for track in audio]
    available = [i for i, codec in enumerate(codes) if codec in {"AC-3", "E-AC-3"} and not _supplement(audio[i])]
    paired: set[int] = set()
    for i, track in enumerate(audio):
        if codes[i] != "TrueHD":
            continue
        if any(re.search(r"(?<![E\w-])AC-?3\b", _value(track, key), re.I) for key in ("Format", "Format_AdditionalFeatures", "MuxingMode")):
            continue
        candidates = [j for j in available if languages[j] == languages[i] or not languages[j] or not languages[i]]
        if not candidates:
            result.errors.append(f"TrueHD audio track {i + 1} requires its DD core or a matching retail DD/DD+ substitute with comparisons.")
            continue
        j = min(candidates, key=lambda n: (languages[n] != languages[i], codes[n] != "AC-3", abs(n - i)))
        available.remove(j)
        paired.add(j)
        if codes[j] == "E-AC-3" or re.search(r"\b(?:web|substitute|replacement)\b", _value(audio[j], "Title"), re.I):
            result.required_notes.add("compatibility")
        if not languages[j] or not languages[i]:
            result.reviews.append(f"Verify the DD compatibility track matches TrueHD audio track {i + 1}.")
    return paired


def _check_audio_tier(meta: Meta, audio: list[Track], result: MediaFindings) -> None:
    hd = meta.type in {"ENCODE", "DVDRIP"} and normalize_resolution(meta.resolution) in {"720p", "1080p"}
    if meta.non_disc_has_pcm_audio_tracks or any(_audio_codec(track) == "LPCM" for track in audio):
        result.errors.append("Convert LPCM to a permitted codec for this resolution and channel layout.")
    for index, track in enumerate(audio, 1):
        codec = _audio_codec(track)
        label = f"Audio track {index} ({codec})"
        channels = _channel_count(track)
        if codec == "FLAC":
            layout = _value(track, "ChannelLayout_Original", "ChannelLayout")
            channel_text = _value(track, "Channels_Original", "Channels", "Channel(s)")
            five_one = channels == 6 and not channel_text.startswith("6.0") and (not layout or "LFE" in layout.upper() or layout == "5.1")
            if not channels:
                result.reviews.append(f"Verify the channel count of {label}.")
            elif channels > 2 and not (meta.anime and five_one):
                result.errors.append(f"{label} must be mono or stereo, except for anime 5.1 main audio.")
            if hd:
                bits = _number(_value(track, "BitDepth"))
                if bits is None:
                    result.reviews.append(f"Verify that {label} is 16-bit and any higher-depth source was dithered.")
                elif bits != 16:
                    result.errors.append(f"{label} must be 16-bit on 720p and 1080p encodes.")
                elif (_number(_value(track, "BitDepth_Original")) or 0) > 16:
                    result.reviews.append(f"Verify that {label} was dithered when reducing to 16-bit.")
                if _commentary_or_score(track):
                    result.errors.append(f"{label} must use lossy audio for commentary or isolated scores on HD encodes.")
        elif hd and (codec in {"DTS-HD MA", "DTS-HD HRA", "TrueHD", "ALAC", "APE", "WAVPACK", "MLP"} or _value(track, "Compression_Mode").lower() == "lossless"):
            result.errors.append(f"{label} requires a lossy codec or permitted 16-bit FLAC on 720p and 1080p encodes.")
        elif codec in {"DTS-HD MA", "TrueHD"} and channels == 2:
            result.should(meta, f"Convert stereo {label} to FLAC 2.0.")
        if re.search(r"\b(?:algorithmic downmix|audio description|descriptive audio)\b", _value(track, "Title"), re.I):
            result.errors.append(f"{label} is an audio description or algorithmic downmix, which is not an allowed mix.")


def _language(track: Track) -> str | None:
    return language_code(_value(track, "Language"))


def _language_set(tracks: list[Track], fallback: list[str] | str | None) -> set[str]:
    languages = {code for track in tracks if (code := _language(track))}
    if not tracks or any(not _language(track) for track in tracks):
        values = [fallback] if isinstance(fallback, str) else fallback or []
        languages.update(code for value in values if (code := language_code(value)))
    return languages


def _describe_tracks(meta: Meta, audio: list[Track], subtitles: list[Track], result: MediaFindings) -> None:
    if any(not _language(track) for track in audio):
        result.required_notes.add("audio")
        result.should(meta, "Tag each audio track with its language.")
    elif any(not _value(track, "Title") for track in audio):
        result.required_notes.add("audio")
        result.should(meta, "Give each audio track a descriptive title.")
        # Only use normalized fields in generated BBCode, never arbitrary track titles.
        labels: list[str] = []
        for i, track in enumerate(audio, 1):
            codec = re.sub(r"[^a-zA-Z0-9 +.-]", "", _audio_codec(track))
            channels = _channel_count(track)
            labels.append(f"#{i} {_language(track)} {codec}" + (f" ({channels} ch)" if channels else ""))
        result.generated_notes.append("Audio: " + ", ".join(labels))
    if any(not _language(track) for track in subtitles):
        result.required_notes.add("subtitles")
        result.should(meta, "Tag each subtitle track with its language.")


def _check_languages(meta: Meta, audio: list[Track], subtitles: list[Track], result: MediaFindings) -> None:
    matches = _compatibility_tracks(audio, result)
    main = [track for i, track in enumerate(audio) if i not in matches and not _supplement(track)]
    original = language_code(meta.original_language or meta.language)
    # An English commentary, isolated score or TrueHD compatibility track is not a dub.
    spoken = _language_set(main, meta.audio_languages if len(main) == len(audio) else None)
    if audio and not main:
        result.errors.append("A primary audio track is required.")
    if original and spoken - {original, "en"}:
        result.reviews.append("Verify that additional audio is a distinct mix or allowed extra, not another language dub.")
    if len(main) > 1 and len(main) > len(spoken):
        result.reviews.append("Verify that the additional main audio tracks are unique mixes, not redundant tracks or downmixes.")
    if original and main and (_language(main[0]) not in {None, original} or _flag(main[0], "Default") is False or main[0] is not audio[0]):
        result.should(meta, "Put the original-language audio first and set it as default.")
    if not meta.anime:
        defaults = [_flag(track, "Default") for track in audio]
        if meta.has_multiple_default_audio_tracks or defaults.count(True) > 1 or (defaults and all(value is False for value in defaults)):
            result.errors.append("Exactly one primary audio track must be set as default.")
        elif any(_flag(track, "Default") and (i in matches or _supplement(track)) for i, track in enumerate(audio)):
            result.errors.append("The default audio track must be primary audio.")

    need_english = original != "en" and "en" not in spoken
    regular = [t for t in subtitles if not _flag(t, "Forced") and not _commentary_or_score(t)]
    # Summary languages can include a separate subtitle file. They may clarify a
    # track missing its tag, but must not invent an embedded track.
    available = _language_set(regular, meta.subtitle_languages if len(regular) == len(subtitles) and (regular or not meta.mediainfo) else None)
    if need_english and "en" not in available:
        if meta.hardcoded_subs and language_code(meta.hardcoded_subs_language) == "en":
            result.reviews.append("Confirm the English hardsubs cover the full dialogue and meet the subtitle exception.")
        elif original or spoken:
            result.errors.append("A non-English title without an English dub requires English subtitles.")
        else:
            result.reviews.append("Verify the original language and the presence of English audio or subtitles.")
    english = [track for track in regular if _language(track) == "en"]
    if need_english and english and all(_flag(track, "Default") is False for track in english):
        result.should(meta, "Make an English subtitle track the default when there is no English dub.")
    if meta.has_multiple_default_subtitle_tracks or sum(_flag(t, "Default") is True for t in subtitles) > 1:
        result.should(meta, "Only one subtitle track should be set as default.")
    for track in subtitles:
        forced = _flag(track, "Forced")
        if forced and original and _language(track) not in {None, original, "en"}:
            result.should(meta, "Forced subtitles should only be in the original language or English.")
        if forced is False and re.search(r"\bforced\b", _value(track, "Title"), re.I):
            result.should(meta, "Mark forced subtitles as Forced.")
        if _flag(track, "Default") and (not need_english or track not in english):
            result.should(meta, "Set other subtitles, including forced subtitles, to Default No.")


def media_findings(meta: Meta) -> MediaFindings:
    """Evaluate uploaded track metadata without network access or changing the shared release."""
    result = MediaFindings()
    if meta.category not in {"MOVIE", "TV"} or meta.is_disc or meta.type == "DISC":
        return result
    tracks = media_tracks(meta)
    videos = [track for track in tracks if track.get("@type") == "Video"]
    audio = [track for track in tracks if track.get("@type") == "Audio"]
    subtitles = [track for track in tracks if track.get("@type") == "Text"]
    if meta.mediainfo and (not videos or not audio):
        result.errors.append("MediaInfo must include both video and audio tracks.")
    _check_video(meta, videos[0] if videos else {}, result)
    _check_audio_tier(meta, audio, result)
    _check_languages(meta, audio, subtitles, result)
    _describe_tracks(meta, audio, subtitles, result)
    if any("BitRate" in track and not _value(track, "BitRate", "BitRate_Nominal", "NominalBitRate") for track in [*videos, *audio, *subtitles]):
        result.should(meta, "Report video, audio and subtitle bitrates in MediaInfo.")
    return result
