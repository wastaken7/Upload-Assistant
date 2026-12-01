# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""BJ-Share (4. Regras de Arquivos / Lançamentos).

BJ-Share has no fixed slots. Rule 4.2.1.2 removes a release when an equivalent one, or one of the
same quality, is already on the site, so releases compete with those of the same resolution, type,
audio version (Dual Áudio, Dublado, Legendado) and edition. On top of that:

- 4.1.14: INTERNAL releases are dupes only of each other.
- 4.1.10.2: up to 1080p SDR, H.265 is accepted only when no H.264 is on the site or at the source.
- 4.2.1.9: 10-bit, HDR and Dolby Vision only at the highest resolution on the site.
- 4.2.1.14: WEBRip, BRRip, DVDRip, HDTV and similar only as rarities, and nothing below 1080p
  when a 1080p or higher WEB-DL or Blu-ray exists.

The dub/subtitle rules (4.1.17) are checked by the BJ-Share search itself.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from src.slot_rules.base import SlotKey, SlotRules, UnknownTraitError, is_repack_of
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.profile import DISC, DVDRIP, ENCODE, H264, H265, HDTV, REMUX, SD, WEBDL, WEBRIP, ReleaseProfile

PORTUGUESE = "pt"
DUAL, DUBBED, SUBBED = "Dual Áudio", "Dublado", "Legendado"
NATIONAL = "Nacional"
ALLOWED_KINDS = frozenset({WEBDL, ENCODE, REMUX})
RARE_KINDS = frozenset({WEBRIP, HDTV, DVDRIP})
RESOLUTION_RANK = {SD: 0, "720p": 1, "1080p": 2, "1440p": 3, "2160p": 4, "4320p": 5}
# Set by the BJ-Share search: whether this upload is sent as INTERNAL (configured internal group).
INTERNAL_UPLOAD_KEY = "BJSHARE_internal_upload"
EQUIVALENT_RULE = "4.2.1.2: a release is removed when an equivalent one, or one of the same quality, is already on the site."


def is_rarity(profile: ReleaseProfile) -> bool:
    if profile.kind == DISC:
        # DVD Full Discs are rarities (4.2.1.14); Blu-ray Full Discs are not.
        return profile.resolution == SD
    return profile.kind in RARE_KINDS or str(profile.entry.get("type") or "").casefold() == "brrip" or bool(re.search(r"\bbr-?rip\b", profile.name, re.IGNORECASE))


class BjShareSlotRules(SlotRules):
    TRACKER = "BJSHARE"

    def __init__(self, meta: Any = None) -> None:
        super().__init__(meta)
        self.site: list[ReleaseProfile] = []

    def evaluate(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        # The base class drops Full Discs before ``decide``; the tracker-wide rules still need them.
        self.site = list(existing)
        return super().evaluate(upload, existing)

    def internal_upload(self) -> bool:
        return bool(getattr(self.meta, INTERNAL_UPLOAD_KEY, False)) if self.meta is not None else False

    def ten_bit(self, upload: ReleaseProfile) -> bool:
        """10-bit video of any codec (``hi10p`` only covers AVC)."""
        if upload.hi10p:
            return True
        mediainfo: Mapping[str, Any] = cast(Mapping[str, Any], getattr(self.meta, "mediainfo", None) or {}) if self.meta is not None else {}
        media: Mapping[str, Any] = cast(Mapping[str, Any], mediainfo.get("media") or {})
        tracks: list[Mapping[str, Any]] = [cast(Mapping[str, Any], track) for track in cast(list[Any], media.get("track") or []) if isinstance(track, dict)]
        return any(track.get("@type") == "Video" and str(track.get("BitDepth", "")) == "10" for track in tracks)

    def national(self) -> bool:
        original_language = str(getattr(self.meta, "original_language", "") or "") if self.meta is not None else ""
        return original_language.lower().startswith(PORTUGUESE)

    def audio_version(self, profile: ReleaseProfile) -> str | None:
        """Dual Áudio, Dublado or Legendado: the site lists each under its own header."""
        if self.national():
            return NATIONAL
        label = profile.entry.get("bjs_audio")
        if label in (DUAL, DUBBED, SUBBED, NATIONAL):
            return str(label)
        if not profile.audio_languages:
            return None
        if PORTUGUESE in profile.audio_languages:
            return DUAL if len(profile.audio_languages) > 1 else DUBBED
        return SUBBED

    def same_version(self, upload_audio: str, profile: ReleaseProfile) -> bool:
        """Unknown audio counts as the same version, so it is never silently ignored.

        The site lists a title it considers Brazilian under "Torrents Nacionais", whatever its audio.
        """
        audio = self.audio_version(profile)
        return audio is None or audio in (upload_audio, NATIONAL)

    def decide(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        res = self.require(upload.resolution, "resolution")
        kind = self.require(upload.kind, "release type")
        upload_audio = self.require(self.audio_version(upload), "audio version (Dual Áudio, Dublado or Legendado)")
        rank = RESOLUTION_RANK.get(res)
        site = self.site or list(existing)

        if rank is not None and (upload.hdr or self.ten_bit(upload)):
            higher = [profile for profile in site if RESOLUTION_RANK.get(profile.resolution or "", -1) > rank]
            if higher:
                return self.decision(
                    Verdict.BLOCK,
                    "A higher resolution of this title is already on the site.",
                    higher,
                    why="4.2.1.9: 10-bit, HDR and Dolby Vision releases are accepted only at the highest resolution on the site.",
                )

        allowed = [profile for profile in site if profile.kind in {*ALLOWED_KINDS, DISC} and not is_rarity(profile) and self.same_version(upload_audio, profile)]
        if is_rarity(upload) and allowed:
            return self.decision(
                Verdict.BLOCK,
                "A WEB-DL or Blu-ray release of this version is already on the site.",
                allowed,
                why="4.2.1.14: WEBRip, BRRip, DVDRip, HDTV and similar are accepted only as rarities, when no WEB-DL or Blu-ray exists.",
            )

        if rank is not None and rank < RESOLUTION_RANK["1080p"]:
            full_hd = [profile for profile in allowed if RESOLUTION_RANK.get(profile.resolution or "", -1) >= RESOLUTION_RANK["1080p"]]
            if full_hd:
                return self.decision(
                    Verdict.BLOCK,
                    "A 1080p or higher WEB-DL or Blu-ray of this version is already on the site.",
                    full_hd,
                    why="4.2.1.14: below 1080p is not accepted when a 1080p or higher WEB-DL or Blu-ray exists.",
                )

        if kind in (WEBDL, ENCODE) and upload.codec == H265 and upload.is_sdr and rank is not None and rank <= RESOLUTION_RANK["1080p"]:
            h264 = [profile for profile in existing if profile.resolution == res and profile.codec == H264 and self.same_version(upload_audio, profile)]
            if h264:
                return self.decision(
                    Verdict.BLOCK,
                    "An H.264 release of this resolution is already on the site.",
                    h264,
                    why="4.1.10.2: up to 1080p SDR, H.265 is accepted only when no H.264 version exists.",
                )
            h265_note = ["4.1.10.2: up to 1080p SDR, H.265 is accepted only when the source has no H.264 version."]
        else:
            h265_note = []

        def key(profile: ReleaseProfile) -> SlotKey:
            audio = self.audio_version(profile)
            if audio is None:
                raise UnknownTraitError("Could not determine the audio version.")
            if audio == NATIONAL:
                audio = upload_audio
            return (
                self.require(profile.resolution, "resolution"),
                self.require(profile.kind, "release type"),
                audio,
                tuple(sorted(profile.edition)),
                "3D" if profile.is_3d else "",
            )

        label = f"{res} · {kind} · {upload_audio}"
        # 4.1.14: INTERNAL releases are dupes only of each other.
        if self.internal_upload():
            return self.by_slot(upload, [profile for profile in existing if profile.internal], key, f"{label} · INTERNAL", trump=self.equivalent, notes=h265_note)

        decision = self.by_slot(upload, [profile for profile in existing if not profile.internal], key, label, trump=self.equivalent, notes=h265_note)
        if decision.verdict is not Verdict.ALLOW:
            return decision

        upload_key = key(upload)
        internal = [profile for profile in existing if profile.internal and self._key_or_none(key, profile) == upload_key]
        if internal:
            return self.decision(
                Verdict.REVIEW,
                "An INTERNAL release with the same resolution, type and audio is on the site.",
                internal,
                h265_note,
                slot=label,
                why="4.1.14: INTERNAL releases are dupes only of other INTERNAL releases, so staff decide whether yours is equivalent.",
            )
        return decision

    @staticmethod
    def _key_or_none(key: Callable[[ReleaseProfile], SlotKey], profile: ReleaseProfile) -> SlotKey | None:
        try:
            return key(profile)
        except UnknownTraitError:
            return None

    @staticmethod
    def equivalent(upload: ReleaseProfile, existing: ReleaseProfile) -> tuple[Verdict, str]:
        """Whether the upload differs enough from a release of the same resolution, type and audio."""
        if is_repack_of(upload, existing):
            return Verdict.ALLOW, "A REPACK/PROPER replaces the original release from the same group."
        if upload.codec and existing.codec and upload.codec != existing.codec:
            return Verdict.REVIEW, "It uses another video codec; staff decide whether the quality differs enough."
        if upload.hdr is None or existing.hdr is None or upload.hdr != existing.hdr or upload.hybrid != existing.hybrid:
            return Verdict.REVIEW, "Its dynamic range differs or could not be compared; staff decide whether the quality differs enough."
        if upload.kind == WEBDL:
            if not upload.provider or not existing.provider:
                return Verdict.REVIEW, "The streaming service of a release could not be compared."
            if upload.provider != existing.provider:
                return Verdict.REVIEW, "It comes from another streaming service; staff decide whether it is equivalent."
            return Verdict.BLOCK, EQUIVALENT_RULE
        if upload.kind == ENCODE and (not upload.group or upload.group != existing.group):
            return Verdict.REVIEW, "It is a different encode; it needs a considerable quality difference to stay (4.2.1.2)."
        return Verdict.BLOCK, EQUIVALENT_RULE
