# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""LST movie and TV slots (Upload Rules, Slots & Trumping)."""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from src.slot_rules.base import REPACK_REASON, SlotKey, SlotRules, UnknownTraitError, is_repack_of, slot_label
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.profile import (
    AV1,
    DISC,
    DV,
    DVDRIP,
    ENCODE,
    H264,
    H265,
    HDR10,
    HDR10P,
    REMUX,
    RES_OTHER,
    SD,
    WEBDL,
    WEBRIP,
    XVID,
    ReleaseProfile,
    editions_from_text,
    hdr_from_name,
    resolution_from_name,
)


def _replaceable(profile: ReleaseProfile) -> bool:
    # The user must still demonstrate that the identified issue was fixed or
    # that the replacement for a dead release is at least equivalent.
    return str(profile.entry.get("trumpable")).lower() in {"1", "true"} or str(profile.entry.get("seeders")) == "0"


def _other_region(profile: ReleaseProfile, region: str) -> bool:
    other = str(profile.entry.get("region") or "").upper()
    return len(other) == 3 and other.isalpha() and region != other


def _range(profile: ReleaseProfile) -> str:
    hdr = SlotRules.require(profile.hdr, "dynamic range")
    if HDR10P in hdr:
        return HDR10P
    if HDR10 in hdr:
        return HDR10  # DV/HDR replaces HDR in the same slot.
    return profile.hdr_label


def _webrip_key(profile: ReleaseProfile) -> SlotKey | None:
    """Original WEBRip coexistence mapping, independent of the stricter WEB-DL slots."""
    res = SlotRules.require(profile.resolution, "resolution")
    provider = SlotRules.require(profile.provider, "streaming provider")
    codec = SlotRules.require(profile.codec, "video codec")
    if res in (SD, "720p"):
        return (res, "WEB-DL", provider, codec, profile.edition) if res == SD or codec == H264 else None
    hdr = SlotRules.require(profile.hdr, "dynamic range")
    if HDR10P in hdr or (hdr and codec != H265):
        return None
    return (res, "WEB-DL", provider, codec if not hdr else "DV" if hdr == {DV} else "HDR", profile.edition)


class LstSlotRules(SlotRules):
    TRACKER = "LST"

    @staticmethod
    def normalize(profile: ReleaseProfile, providers: Mapping[str, str]) -> ReleaseProfile:
        """LST can put the provider, edition, HDR and 3D outside the title."""
        entry = profile.entry
        provider = (profile.provider or "").strip()
        hdr = hdr_from_name(str(entry.get("hdr_dv") or ""))
        # Older 1440p uploads may be classified under the shared 1080p ID.
        resolution = profile.resolution
        if entry and resolution in {"1080p", RES_OTHER} and resolution_from_name(profile.name) == "1440p":
            resolution = "1440p"
        kind = profile.kind
        if resolution == SD and kind == ENCODE and "dvdrip" in profile.name.casefold():
            kind = DVDRIP
        return replace(
            profile,
            kind=kind,
            resolution=resolution,
            provider=providers.get(provider.casefold(), provider.upper()) or None,
            hdr=hdr or profile.hdr,
            edition=profile.edition | editions_from_text(str(entry.get("edition") or "")),
            internal=str(entry.get("internal", profile.internal)).strip().lower() in {"1", "true"},
            is_3d=profile.is_3d or str(entry.get("is_3d")).lower() in {"1", "true"},
        )

    @staticmethod
    def key(profile: ReleaseProfile) -> SlotKey:
        res = SlotRules.require(profile.resolution, "resolution")
        kind = SlotRules.require(profile.kind, "release type")
        version = (profile.edition, "3D" if profile.is_3d else "")
        if kind == WEBDL:
            provider = SlotRules.require(profile.provider, "streaming provider")
            if res == SD:
                return (res, "WEB-DL", provider, *version)
            return (res, "WEB-DL", provider, SlotRules.require(profile.codec, "video codec"), _range(profile), *version)
        if kind == REMUX:
            if res == "2160p" and profile.hybrid and (profile.hdr or set()) & {DV, HDR10P}:
                return (res, "Remux", "Hybrid", *version)
            return (res, "Remux", _range(profile), *version)
        if kind in {ENCODE, DVDRIP}:
            return (res, "encode", SlotRules.require(profile.codec, "video codec"), _range(profile), *version)
        return (res, kind, *version)

    def evaluate(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
        if upload.codec == XVID and upload.kind != DISC:
            if existing:
                return self.decision(Verdict.BLOCK, "XviD/DivX is only allowed when no other version exists in any format.", existing)
            return self.decision(Verdict.ALLOW, "No competing release was found for the XviD/DivX preservation exception.")

        if upload.kind == WEBRIP:
            decision = super().evaluate(upload, existing)
            return replace(decision, advisory_only=True) if decision else None

        if upload.kind in {ENCODE, DVDRIP}:
            if upload.resolution in {SD, "720p"} and upload.codec != H264:
                return self.decision(Verdict.BLOCK, "Only x264 encodes are allowed at 720p and below.")
            if upload.codec == AV1 and not getattr(self.meta, "anime", False):
                return self.decision(Verdict.BLOCK, "AV1 encodes are reserved for anime.")
        if upload.kind == WEBDL and upload.resolution == "1440p" and upload.codec == AV1:
            return self.decision(Verdict.BLOCK, "1440p WEB-DLs have H.264 and H.265 slots only.")

        # A whole-title search may include another cut or 3D version with
        # matching size and file count. Those alone do not identify a dupe.
        same_version = [old for old in existing if old.is_3d == upload.is_3d and old.edition == upload.edition]
        if upload.kind == DISC and self.meta is not None:
            region = str(self.meta.region_overrides.get("LST", self.meta.region) or "").upper()
            if len(region) == 3 and region.isalpha():
                # Compare only explicit country codes. A numeric region ID
                # or missing region must not silently open a separate slot.
                same_version = [old for old in same_version if not _other_region(old, region)]
        exact = [old for old in same_version if old.exact]
        if exact:
            if all(not old.internal and _replaceable(old) for old in exact):
                return self.decision(Verdict.REVIEW, "Confirm the exact match qualifies for replacement and document the reason.", exact)
            return self.decision(Verdict.BLOCK, "This exact release is already on the site.", exact)

        if upload.kind == DISC:
            discs = [old for old in same_version if old.kind == DISC and old.resolution in {upload.resolution, None}]
            if discs:
                return self.decision(
                    Verdict.REVIEW,
                    "Check for different disc content, region or a qualifying reissue.",
                    discs,
                    why="A custom disc cannot be added if the same unmodified disc is present. Only the same internal group can replace its disc.",
                )
            return self.decision(Verdict.ALLOW, "No matching full disc was found.")

        # Compare within a version and tier, but retain other providers for the lossless cap.
        related = [old for old in same_version if old.resolution in {upload.resolution, None}]
        candidates = [old for old in related if old.kind in {None, upload.kind}]
        decision = super().evaluate(upload, candidates)
        if decision and decision.verdict is Verdict.BLOCK:
            return decision
        if upload.kind == WEBDL and decision and decision.verdict is Verdict.ALLOW:
            rips = [old for old in related if old.kind == WEBRIP]
            if rips:
                try:
                    key = _webrip_key(upload)
                    rips = [old for old in rips if key and _webrip_key(old) == key]
                except UnknownTraitError:
                    pass  # Missing provider or codec requires manual comparison.
                if rips:
                    return replace(self.decision(Verdict.REVIEW, "A WEBRip that was proven better than the WEB-DL keeps its slot.", rips), advisory_only=True)

        if upload.kind == REMUX and upload.resolution == "2160p" and DV in (upload.hdr or ()):
            opposite = [old for old in related if old.kind == REMUX and upload.hybrid != old.hybrid and DV in (old.hdr or ())]
            if opposite:
                return self.decision(
                    Verdict.REVIEW,
                    "Check whether the Dolby Vision layer came from WEB or disc.",
                    opposite,
                    why="Native disc DV/HDR replaces WEB-sourced hybrid DV/HDR unless the hybrid is proven superior. Internal protection still applies.",
                )

        if upload.resolution == SD:
            hd = [old for old in same_version if old.resolution not in {SD, None, RES_OTHER}]
            if hd:
                return self.decision(Verdict.REVIEW, "An HD version exists. Confirm that no equivalent HD retail source is available.", hd)
        if upload.resolution == SD and upload.kind in {REMUX, DVDRIP}:
            other = DVDRIP if upload.kind == REMUX else REMUX
            conflicts = [old for old in related if old.kind == other]
            if conflicts:
                return self.decision(Verdict.REVIEW, "A DVD remux replaces a DVDRip unless the DVDRip has demonstrably better video. Check internal protection.", conflicts)

        if decision and decision.verdict is Verdict.ALLOW and not decision.trump:
            # Ask for documentation only if the cut itself opens this slot.
            # Open Matte and 3D have separate slots without this requirement.
            for old in existing:
                if old.kind != upload.kind or old.is_3d != upload.is_3d or old.edition == upload.edition or "open_matte" in old.edition ^ upload.edition:
                    continue
                try:
                    if self.key(replace(old, edition=upload.edition)) == self.key(upload):
                        return self.decision(Verdict.REVIEW, "Confirm that the content differences between these cuts are documented.", [old])
                except UnknownTraitError:
                    continue
        return decision

    def decide(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision:
        res = self.require(upload.resolution, "resolution")
        codec = upload.codec
        if upload.kind == WEBRIP:
            web_key = _webrip_key(upload)
            if web_key is None:
                return self.decision(Verdict.REVIEW, "LST's slot list has no place for this kind of release.", why="Open a support ticket if an additional slot is justified.")
            same_webdl = [old for old in existing if old.kind == WEBDL and old.resolution == res and old.provider == upload.provider]
            if same_webdl:
                return self.decision(
                    Verdict.REVIEW,
                    "A WEB-DL from the same provider is already on the site.",
                    same_webdl,
                    why="A WEBRip only gets a slot beside the WEB-DL when comparisons show a clear visual improvement.",
                )
            # by_slot normally keeps only blockers. For advisory WEBRip slots,
            # retain reportable competitors without widening the slot match.
            targets: list[ReleaseProfile] = []

            def web_trump(new: ReleaseProfile, old: ReleaseProfile) -> tuple[Verdict, str]:
                verdict, reason = self._trump(new, old)
                if verdict is Verdict.REVIEW and not old.internal and _replaceable(old):
                    targets.append(old)
                return verdict, reason

            rips = [old for old in existing if old.kind == WEBRIP]
            decision = self.by_slot(upload, rips, _webrip_key, slot_label(web_key), trump=web_trump)
            if decision.verdict is Verdict.BLOCK and targets:
                return replace(decision, conflicts=[*decision.conflicts, *(dict(target.entry) for target in targets)])
            return decision
        if upload.kind == WEBDL:
            listed = res == SD or (res == "720p" and codec == H264) or (res in {"1080p", "1440p", "2160p"} and codec in {H264, H265, AV1} and (upload.is_sdr or codec == H265))
        elif upload.kind in {ENCODE, DVDRIP}:
            listed = res in {SD, "720p", "1080p", "2160p"} and (codec in {H265, AV1} or (codec == H264 and upload.is_sdr and res != "2160p"))
        elif upload.kind == REMUX:
            listed = res in {SD, "1080p", "2160p"}
        else:
            listed = False
        if not listed:
            return self.decision(Verdict.REVIEW, "LST does not list a slot for this release. Confirm staff approval for an additional slot.")

        key = self.key(upload)
        # An internal may sit beside an equivalent non-internal, including a
        # back catalogue release. ALLOW from by_slot's trump callback would
        # instead advertise the non-internal as a replacement target.
        if upload.internal:
            existing = [old for old in existing if old.internal or self.hdr_trump(upload, old)[0] is Verdict.ALLOW]
        decision = self.by_slot(upload, existing, self.key, slot_label(key), trump=self._trump)
        if decision.verdict is Verdict.BLOCK and upload.kind == WEBDL and res == "2160p":
            return self._lossless_slot(upload, existing, decision)
        return decision

    def _lossless_slot(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile], blocked: SlotDecision) -> SlotDecision:
        """Only a duplicate provider slot consumes the single cross-provider exception."""
        groups: dict[SlotKey, list[ReleaseProfile]] = {}
        for old in existing:
            if old.internal:
                continue
            try:
                groups.setdefault(self.key(old), []).append(old)
            except UnknownTraitError:
                continue
        competitors = groups.get(self.key(upload), [])
        if not competitors or not (upload.audio_lossless or any(old.audio_lossless for old in competitors)):
            return blocked
        holders = [old for group in groups.values() if len(group) > 1 for old in group if old.audio_lossless]
        if holders and not upload.audio_lossless:
            return blocked
        if holders:
            return self.decision(
                Verdict.REVIEW,
                "The one additional 2160p lossless WEB-DL slot appears occupied.",
                holders,
                why="A better, more complete lossless release must qualify to replace the holder. Different providers do not create more extra slots.",
            )
        return self.decision(Verdict.REVIEW, "Confirm the lossless WEB-DL merits the one additional slot across all providers.", competitors)

    @staticmethod
    def _trump(new: ReleaseProfile, old: ReleaseProfile) -> tuple[Verdict, str]:
        if old.internal:
            if new.internal and new.group and new.group == old.group and is_repack_of(new, old):
                return Verdict.ALLOW, REPACK_REASON
            return (
                Verdict.REVIEW,
                "Only the same internal group may replace its release with a newer one. A directly superior non-internal may coexist.",
            )
        if is_repack_of(new, old):
            return Verdict.ALLOW, REPACK_REASON
        if _replaceable(old):
            return Verdict.REVIEW, "Confirm this corrects the Trumpable issue or is at least equivalent to the dead release."
        if new.kind != WEBRIP and new.resolution in {"1080p", "1440p", "2160p"}:
            verdict, reason = SlotRules.hdr_trump(new, old)
            if verdict is Verdict.ALLOW:
                return verdict, reason
            if new.hdr != old.hdr and DV in (old.hdr or ()):
                return Verdict.BLOCK, "The more complete DV/HDR package already holds this slot."
        if new.kind in {ENCODE, DVDRIP}:
            return Verdict.REVIEW, "Encodes must be meaningfully different in quality, size or source master."
        if new.kind == REMUX:
            return Verdict.REVIEW, "Confirm a different master or document a superior source, added assets or a defect."
        return Verdict.BLOCK, ""
