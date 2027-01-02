# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Vultu (Regras, Publicar): one slot per resolution, release type, dynamic range and edition.

The reading follows the site's ReleaseSlot. A streaming service or the audio never opens another
slot, and the codec only does in a WEB-DL and in a 1080p or 2160p encode, where H.264 has one place
and H.265 or AV1 another. The title and the group say nothing about the release: a group called
-IMAX is no edition.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from src.slot_rules.base import SlotKey, SlotRules, slot_label
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.profile import DVDRIP, ENCODE, HDTV, REMUX, WEBDL, WEBRIP, ReleaseProfile

WHY_REVIEW = (
    "Vultu keeps one release per slot, and the moderation compares them and leaves the best. "
    "A streaming service or the audio does not open another slot; the codec only does in a WEB-DL "
    "and in a 1080p or 2160p encode, one place for H.264 and one for H.265 or AV1."
)

H264_FAMILY = "H.264"
MODERN_FAMILY = "H.265/AV1"

# The sources that share a slot. WEB-DL and WEBRip do: staff need to see them side by side.
SLOT_TYPES = {REMUX: "Remux", ENCODE: "Encode", WEBDL: "WEB", WEBRIP: "WEB", HDTV: "HDTV", DVDRIP: "DVDRip"}

# Where the core calls an encode what the site files as HDTV or DVDRip.
TV_SOURCES = frozenset({"HDTV", "UHDTV", "Ultra HDTV", "SDTV", "TV"})
DVD_SYSTEMS = frozenset({"NTSC", "PAL"})

_RESOLUTION = re.compile(r"\b(?:[0-9]{3,4}[pi]|4k|uhd)\b", re.IGNORECASE)
_TITLE_END = re.compile(r"\b(?:19|20)[0-9]{2}\b|\bS[0-9]{1,2}(?=E[0-9]|\b)|\b(?:season|temporada)[ .]?[0-9]{1,2}\b", re.IGNORECASE)
_GROUP = re.compile(r"-[a-z0-9]+\s*$", re.IGNORECASE)

_DOLBY_VISION = re.compile(r"\b(?:dv|dovi|dolby[ .-]?vision)\b", re.IGNORECASE)
_HDR = re.compile(r"\b(?:hdr(?:10(?:plus|p)?)?|hlg)(?![a-z0-9])", re.IGNORECASE)

_FULL_DISC_MARK = re.compile(r"(?:\b|[0-9]x)(?:bd[-. ]?(?:25|50|66|100)|dvd[-. ]?[59])\b|\b(?:bdmv|video[_ .]ts|complete[ .-](?:uhd[ .-])?blu[-. ]?ray)\b", re.IGNORECASE)
_DISC_CODEC = re.compile(r"\b(?:avc|hevc|vc[-. ]?1|mpeg[-. ]?2)\b", re.IGNORECASE)
_ENCODER = re.compile(r"\b(?:x26[456]|h[-. ]?26[456])\b", re.IGNORECASE)

# The codecs in the order the site tries them (ReleaseTags.CodecPatterns): the first that matches decides.
_CODEC_FAMILIES = (
    (re.compile(r"\b(?:x266|h[-. ]?266|vvc)\b", re.IGNORECASE), MODERN_FAMILY),
    (re.compile(r"\b(?:x265|h[-. ]?265|hevc)\b", re.IGNORECASE), MODERN_FAMILY),
    (re.compile(r"\b(?:x264|h[-. ]?264|avc)\b", re.IGNORECASE), H264_FAMILY),
    (re.compile(r"\bav1\b", re.IGNORECASE), MODERN_FAMILY),
    (re.compile(r"\bvp9\b", re.IGNORECASE), MODERN_FAMILY),
)

_EDITIONS = tuple(
    (re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE), label)
    for pattern, label in (
        ("3d|h-?sbs|sbs|h-?ou", "3D"),
        ("extended", "Extended"),
        ("director'?s?[ .]cut", "Director's Cut"),
        ("final[ .]cut", "Final Cut"),
        ("theatrical", "Theatrical"),
        ("unrated", "Unrated"),
        ("uncut", "Uncut"),
        ("remaster(?:ed)?", "Remastered"),
        ("imax", "IMAX"),
        ("criterion", "Criterion"),
        ("open[ .]matte", "Open Matte"),
        ("special[ .]edition", "Special Edition"),
        ("anniversary", "Anniversary"),
        ("redux", "Redux"),
        ("bw|black[ .]and[ .](?:white|chrome)", "Black and White"),
        ("colori[sz]ed", "Colorized"),
        ("extras", "Extras"),
        ("bonus[ .]dis[ck]", "Bonus Disc"),
    )
)


def site_kind(kind: str | None, source: str | None) -> str | None:
    """The type the site gives a release, which is also the one its name says."""
    if kind == ENCODE and source in TV_SOURCES:
        return HDTV
    return DVDRIP if kind == ENCODE and source in DVD_SYSTEMS else kind


def technical_part(name: str) -> str:
    """The name without the title, which ends at the last year or season before the resolution, and without the group."""
    resolution = _RESOLUTION.search(name)
    limit = resolution.start() if resolution else len(name)
    start = max((match.end() for match in _TITLE_END.finditer(name) if match.start() < limit), default=0)
    group = _GROUP.search(name, start)
    return name[start : group.start() if group else len(name)]


def site_release_type(name: str, source: str | None) -> str | None:
    """Translate the source Vultu reports into a type label the slot rules read.

    BluRay on the site is mostly an encode, and the slot rules read that label as a full disc: every
    encode would leave the comparison. A full disc has no slot limit, so it has to be told apart here.
    """
    technical = technical_part(name)
    bluray_disc = source == "BluRay" and _DISC_CODEC.search(technical) and not _ENCODER.search(technical)
    if source == "DVDR" or _FULL_DISC_MARK.search(technical) or bluray_disc:
        return "Full Disc"
    return "Encode" if source == "BluRay" else source


def codec_family(profile: ReleaseProfile) -> str | None:
    """The codec family where it opens a place of its own: a WEB-DL, or an encode of 1080p or 2160p.

    None elsewhere, and when the name states no codec. A release without a family competes in
    both places, as the site's ReleaseSlot.Lanes puts it beside either family.
    """
    if not (profile.kind == WEBDL or (profile.kind == ENCODE and profile.resolution in ("1080p", "2160p"))):
        return None
    technical = technical_part(profile.name)
    return next((family for pattern, family in _CODEC_FAMILIES if pattern.search(technical)), None)


def _dynamic_range(technical: str) -> str:
    """DV with HDR sits with HDR, which it replaces; DV alone has its own slot, because it shows wrong colors without Dolby Vision."""
    if _HDR.search(technical):
        return "HDR"
    return "DV" if _DOLBY_VISION.search(technical) else "SDR"


class VultuSlotRules(SlotRules):
    TRACKER = "VULTU"

    def slot(self, profile: ReleaseProfile, *, three_d: bool = False) -> SlotKey:
        resolution = self.require(profile.resolution, "resolution")
        release_type = self.require(SLOT_TYPES.get(profile.kind or ""), "release type")
        technical = technical_part(profile.name)
        editions = [label for pattern, label in _EDITIONS if pattern.search(technical) or (three_d and label == "3D")]
        return (resolution, release_type, _dynamic_range(technical), " + ".join(editions))

    def evaluate(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        decision = super().evaluate(upload, existing)
        # Only the same release is a BLOCK: a newer REPACK already there is for the moderation to compare.
        # An unattended run has nobody to ask, and may upload on a REVIEW, so there the BLOCK stays.
        unattended = bool(self.meta and self.meta.unattended and not self.meta.unattended_confirm)
        if decision and decision.verdict is Verdict.BLOCK and not unattended and not any(profile.exact for profile in existing):
            return replace(decision, verdict=Verdict.REVIEW, why=WHY_REVIEW)
        return decision

    def decide(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        # The core's name leaves 3D out of encodes, and the name sent to Vultu has it.
        three_d = bool(self.meta and self.meta.three_d)

        def key(profile: ReleaseProfile) -> SlotKey:
            return self.slot(profile, three_d=three_d and profile is upload)

        if self.meta:
            upload = replace(upload, kind=site_kind(upload.kind, self.meta.source))

        # Each family has its own place, and a release without one competes in both.
        family = codec_family(upload)
        rivals = [profile for profile in existing if family is None or codec_family(profile) in (None, family)]
        label = " · ".join(part for part in (slot_label(key(upload)), family) if part)

        # The moderation decides which one stays, so even a REPACK only asks.
        return self.by_slot(upload, rivals, key, label, trump=lambda _upload, _existing: (Verdict.REVIEW, WHY_REVIEW))
