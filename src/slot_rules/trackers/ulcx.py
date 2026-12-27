# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""ULCX slot framework (sections 4, 5 and 8)."""

from collections.abc import Sequence

from src.slot_rules.base import SlotKey, SlotRules, UnknownTraitError, hdr_rank, is_repack_of, slot_label
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.profile import DISC, DV, ENCODE, HDR10, HDR10P, HDTV, HLG, REMUX, SD, WEBDL, WEBRIP, ReleaseProfile, language_code

UNLISTED = "unlisted"
# Compact tier ceilings for average video bitrate, in kb/s.
COMPACT_MAX_KBPS = {"1080p": 12_000, "2160p": 18_000}


class UlcxSlotRules(SlotRules):
    TRACKER = "ULCX"
    PACK_CLOSES_EPISODES = True
    INCLUDE_DISCS = True  # SDTV requires the absence of a disc release.

    def colour(self, profile: ReleaseProfile) -> str:
        hdr = self.require(profile.hdr, "dynamic range")
        if not hdr:
            return "SDR"
        if hdr == {DV}:
            return "DV (Profile 5)"
        if HLG in hdr and not hdr & {HDR10, HDR10P}:
            return "HLG"
        return "HDR10"

    def tier(self, profile: ReleaseProfile) -> str:
        res = self.require(profile.resolution, "resolution")
        ceiling = COMPACT_MAX_KBPS.get(res)
        if ceiling is None:
            raise UnknownTraitError(f"ULCX does not define size tiers for {res} encodes.")
        bitrate = self.require(profile.video_bitrate_kbps, "video bitrate (it decides between the Compact and Transparent slots)")
        # MediaInfo shows bitrates >= 10 Mb/s to 0.1 Mb/s, so align exact JSON values with site text ("12.0 Mb/s" is Compact).
        shown = (bitrate + 50) // 100 * 100
        return "Compact" if shown <= ceiling else "Transparent"

    def key(self, profile: ReleaseProfile) -> SlotKey:
        res = self.require(profile.resolution, "resolution")
        kind = self.require(profile.kind, "release type")
        if kind == REMUX:
            return (res, "Remux", self.colour(profile), profile.edition)
        if kind == WEBDL:
            provider = self.require(profile.provider, "streaming provider")
            return (res, "WEB-DL", provider, self.colour(profile))
        if kind in {ENCODE, WEBRIP}:
            return (res, "encode", self.require(profile.codec, "video codec"), self.colour(profile), profile.edition, self.tier(profile))
        return (res, UNLISTED, kind)

    @staticmethod
    def hdr_branches_coexist(new: ReleaseProfile, old: ReleaseProfile) -> bool:
        """Section 8: DV HDR10 and HDR10+ coexist inside the HDR10 slot."""

        def branch(profile: ReleaseProfile) -> frozenset[str]:
            fields = profile.hdr or frozenset()
            return fields - {HDR10} if HDR10P in fields else fields

        pair = {branch(new), branch(old)}
        return pair == {frozenset({DV, HDR10}), frozenset({HDR10P})}

    def decide(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        if upload.kind in {ENCODE, WEBRIP} and upload.resolution == SD:
            return self.decision(Verdict.BLOCK, "SD encodes are not allowed on ULCX.", why="Encodes must be at least 720p; SD content can only be a full disc or remux.")
        if upload.kind == HDTV and upload.resolution == SD:
            conflicts = [profile for profile in existing if profile.resolution not in {None, SD} or profile.kind in {DISC, REMUX, WEBDL}]
            if conflicts:
                return self.decision(Verdict.BLOCK, "SDTV is only permitted when the content has no HD, disc or WEB release (4.3.1.1).", conflicts)
            return self.decision(Verdict.REVIEW, "Check that this SDTV release is the only available source (4.3.1.1).")
        if upload.kind in {ENCODE, WEBRIP} and upload.resolution == "720p":
            related = [
                old
                for old in existing
                if old.kind in {ENCODE, WEBRIP}
                and old.resolution in {None, "720p"}
                and (old.codec is None or upload.codec is None or old.codec == upload.codec)
                and old.edition == upload.edition
                and (not upload.internal or old.internal)
                and (old.hdr is None or upload.hdr is None or self.colour(old) == self.colour(upload))
            ]
            return self.decision(Verdict.REVIEW, "ULCX does not publish a bitrate cutoff for 720p encode tiers.", related)
        upload_key = self.key(upload)
        if isinstance(upload_key, tuple) and UNLISTED in upload_key:
            return self.decision(Verdict.REVIEW, "ULCX's slot rules don't cover this kind of release.")

        def trump(new: ReleaseProfile, old: ReleaseProfile) -> tuple[Verdict, str]:
            if old.internal and not new.internal:
                return Verdict.BLOCK, "It is an internal release, so its slot counts as filled."
            if is_repack_of(new, old):
                return Verdict.ALLOW, "A REPACK/PROPER replaces the original release from the same group."
            if hdr_rank(new) > hdr_rank(old):
                return Verdict.REVIEW, f"Confirm comparable quality before replacing {old.hdr_label} with {new.hdr_label} under section 8."
            if new.internal:
                return Verdict.REVIEW, "An internal may replace the existing internal only with evidence of higher quality."
            if new.kind == WEBDL and new.codec is not None and old.codec is not None and new.codec != old.codec:
                return Verdict.REVIEW, "Sections 4.4.2 and 4.4.3 differ on codec-only coexistence from the same provider. Confirm eligibility with ULCX staff."
            original = language_code(self.meta.original_language or self.meta.language) if self.meta else None
            if (
                new.audio_languages
                and old.audio_languages
                and "en" in new.audio_languages
                and len(new.audio_languages) == 2
                and len(old.audio_languages) == 1
                and old.audio_languages < new.audio_languages
            ):
                if original and new.audio_languages == {"en", original}:
                    if new.kind == WEBDL and (new.codec is None or old.codec is None):
                        return Verdict.REVIEW, "Confirm both WEB-DL codecs before a dual-audio replacement."
                    return Verdict.ALLOW, "Original-language and English dual audio replaces the single-audio release in this slot."
                if not original:
                    return Verdict.REVIEW, "Original language is unknown; confirm this dual-audio release pairs the original language with English."
            if old.entry.get("trumpable"):
                return (
                    Verdict.REVIEW,
                    "The site marks this torrent as trumpable. Confirm similar quality and the reason, including 14 days of inactivity for an unseeded remux.",
                )
            if new.kind == REMUX:
                return Verdict.REVIEW, "A remux replaces another only with a provable benefit: better video (with comparisons) or audio, commentary, chapters or subtitles."
            if self.meta:
                from src.trackers.UNIT3D.ulcx import has_description_note

                if has_description_note(self.meta, "trump reason"):
                    return Verdict.REVIEW, "Review the documented trump reason against the occupied slot."
            return Verdict.BLOCK, "This upload needs evidence of a permitted trump in the occupied slot."

        # Whole-title searches include releases whose missing traits cannot affect this slot.
        kinds = {ENCODE, WEBRIP} if upload.kind in {ENCODE, WEBRIP} else {upload.kind}
        candidates = [
            profile
            for profile in existing
            if (not upload.internal or profile.internal) and profile.resolution in {None, upload.resolution} and (profile.kind is None or profile.kind in kinds)
        ]
        return self.by_slot(
            upload,
            candidates,
            self.key,
            slot_label(upload_key),
            trump=trump,
            coexists=self.hdr_branches_coexist,
            capacity=2,
        )
