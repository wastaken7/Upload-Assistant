# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""Entry point that turns a tracker's search results into a slot recommendation."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

from src.console import logger
from src.dupe_checking import DupeChecker, DupeInput
from src.meta import Meta
from src.region import get_service
from src.slot_rules.base import SlotRules
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.profile import DISC, XVID, ReleaseProfile, group_from_name, kind_from_type_label, profile_from_entry, profile_from_meta
from src.slot_rules.trackers.aither import AitherSlotRules
from src.slot_rules.trackers.anthelion import AnthelionSlotRules
from src.slot_rules.trackers.avistaz import AvistaZSlotRules, CinemaZSlotRules, PrivateHDSlotRules
from src.slot_rules.trackers.bjshare import BjShareSlotRules
from src.slot_rules.trackers.brazilian import CapybaraBRSlotRules, SamaritanoSlotRules
from src.slot_rules.trackers.cathoderaytube import CathodeRayTubeSlotRules
from src.slot_rules.trackers.greatposterwall import GreatPosterWallSlotRules
from src.slot_rules.trackers.hdtorrents import HDTorrentsSlotRules
from src.slot_rules.trackers.lst import LstSlotRules
from src.slot_rules.trackers.luminarr import LuminarrSlotRules
from src.slot_rules.trackers.orpheus import SLOT_DECISION_KEY as ORPHEUS_SLOT_DECISION_KEY
from src.slot_rules.trackers.seedcore import SLOT_DECISION_KEY as SEEDCORE_SLOT_DECISION_KEY
from src.slot_rules.trackers.simple import DreadVaultSlotRules, MTeamSlotRules, SeedpoolSlotRules, TorrentLeechSlotRules
from src.slot_rules.trackers.ulcx import UlcxSlotRules
from src.slot_rules.trackers.webproviders import HomieHelpDeskSlotRules, SkipTheCommercialsSlotRules

SLOT_RULES: dict[str, type[SlotRules]] = {
    rules.TRACKER: rules
    for rules in (
        AitherSlotRules,
        AnthelionSlotRules,
        AvistaZSlotRules,
        BjShareSlotRules,
        CapybaraBRSlotRules,
        CathodeRayTubeSlotRules,
        CinemaZSlotRules,
        DreadVaultSlotRules,
        GreatPosterWallSlotRules,
        HDTorrentsSlotRules,
        HomieHelpDeskSlotRules,
        LstSlotRules,
        LuminarrSlotRules,
        MTeamSlotRules,
        PrivateHDSlotRules,
        SamaritanoSlotRules,
        SeedpoolSlotRules,
        SkipTheCommercialsSlotRules,
        TorrentLeechSlotRules,
        UlcxSlotRules,
    )
}

SLOT_CATEGORIES = frozenset({"MOVIE", "TV"})
# Music trackers store their decision in meta under this key while searching.
MUSIC_SLOT_RULES = {"ORPHEUS": ORPHEUS_SLOT_DECISION_KEY}
# Trackers that ask the site's own slot check during the search.
SITE_SLOT_DECISIONS = {"SEEDCORE": SEEDCORE_SLOT_DECISION_KEY}


def slot_rules_enabled(config: Mapping[str, Any]) -> bool:
    """Slot rules are on unless ``DEFAULT.slot_rules`` is explicitly false."""
    default = cast(Mapping[str, Any], config.get("DEFAULT") or {})
    return default.get("slot_rules", True) is not False


def has_slot_rules(tracker: str) -> bool:
    return tracker.upper() in SLOT_RULES


def slot_rules_apply(meta: Meta, config: Mapping[str, Any]) -> bool:
    """Whether the slot system is relevant to this upload at all (any tracker)."""
    return slot_rules_enabled(config) and meta.category in SLOT_CATEGORIES and not meta.is_disc


def _as_entry(dupe: DupeInput) -> dict[str, Any]:
    if isinstance(dupe, str):
        return {"name": dupe}
    return dict(cast(Mapping[str, Any], dupe))


async def _provider(name: str) -> str | None:
    try:
        result = await get_service(video=name, tag=group_from_name(name) or "")
    except Exception:
        return None
    service = result[0] if isinstance(result, tuple) else ""
    return service or None


async def evaluate_slots(dupes: Sequence[DupeInput], meta: Meta, tracker: str, config: Mapping[str, Any]) -> SlotDecision | None:
    """Return the tracker's slot recommendation, or ``None`` to use the basic dupe check.

    ``dupes`` must be the unfiltered search results: the basic filter drops
    releases that matter for slots (other HDR layers, codecs and so on).
    """
    tracker = tracker.upper()
    if tracker in MUSIC_SLOT_RULES:
        # The music tracker evaluates its own release group during the search.
        stored = meta.get(MUSIC_SLOT_RULES[tracker])
        return stored if meta.category == "MUSIC" and slot_rules_enabled(config) and isinstance(stored, SlotDecision) else None
    if tracker in SITE_SLOT_DECISIONS:
        stored = meta.get(SITE_SLOT_DECISIONS[tracker])
        return stored if slot_rules_apply(meta, config) and isinstance(stored, SlotDecision) else None
    rules_cls = SLOT_RULES.get(tracker)
    lst = tracker == "LST" and meta.category in SLOT_CATEGORIES
    if rules_cls is None or (not lst and not slot_rules_apply(meta, config)):
        return None
    # Trackers that search the whole title keep the full list for slot rules.
    title_releases = meta.get(f"{tracker}_title_releases")
    if isinstance(title_releases, list):
        dupes = cast(list[DupeInput], title_releases)
    try:
        upload = profile_from_meta(meta)
        if upload.kind == DISC and not lst:
            return None
        providers: dict[str, str] = {}
        if lst:
            from src.trackers.UNIT3D.lst import LST
            from src.trackers.UNIT3D.lst_media import is_legacy_video

            tracker_config = dict(config)
            tracker_config.setdefault("TRACKERS", {})
            aliases = await get_service(get_services_only=True)
            if isinstance(aliases, dict):
                providers = {name.casefold(): code for name, code in aliases.items()}
            upload = replace(
                upload,
                internal=LST(tracker_config).is_internal_release(meta),
                kind=upload.kind or kind_from_type_label(meta.type),
                codec=XVID if is_legacy_video(meta) else upload.codec,
                hybrid=upload.hybrid or meta.webdv,
            )
            upload = LstSlotRules.normalize(upload, providers)

        existing: list[ReleaseProfile] = []
        season_packs: list[ReleaseProfile] = []
        for dupe in dupes:
            entry = _as_entry(dupe)
            name = str(entry.get("name") or "")
            if not name:
                continue
            if meta.category == "TV":
                normalized = await DupeChecker.normalize_filename(name)
                matches, is_season_pack = await DupeChecker.is_season_episode_match(normalized, meta.season, meta.episode)
                if not matches:
                    continue
                if is_season_pack and meta.episode and not meta.tv_pack:
                    season_packs.append(profile_from_entry(entry))
                    continue
            if lst and entry.get("size") in (0, "0"):
                # Missing sizes from a whole-title search are not exact matches.
                entry["size"] = None
            exact = await DupeChecker.is_exact_match(entry, meta) or name.strip().lower() == (meta.name or "").strip().lower()
            provider = entry.get("provider") if lst else None
            profile = profile_from_entry(entry, provider=provider if isinstance(provider, str) and provider.strip() else await _provider(name), exact=exact)
            existing.append(LstSlotRules.normalize(profile, providers) if lst else profile)

        rules = rules_cls(meta)
        if season_packs and rules.PACK_CLOSES_EPISODES:
            return rules.decision(Verdict.BLOCK, "A season pack that contains this episode is already on the site.", season_packs)
        decision = rules.evaluate(upload, existing)
        # Show matching packs alongside a mandatory episode review without changing its reason or priority.
        if season_packs and lst and decision is not None and decision.verdict is Verdict.REVIEW and not decision.advisory_only:
            decision = replace(decision, conflicts=[*decision.conflicts, *(dict(pack.entry) for pack in season_packs)])
        elif season_packs and (decision is None or decision.verdict is not Verdict.BLOCK):
            conflicts = [*season_packs, *(profile for profile in existing if decision and profile.entry in decision.conflicts)]
            decision = rules.decision(Verdict.REVIEW, "A season pack that contains this episode is already on the site.", conflicts)
            if lst:
                decision = replace(decision, advisory_only=True)
        if lst and decision and decision.advisory_only and not slot_rules_enabled(config):
            return None
        if meta.debug:
            logger.debug(f"[slot rules] {tracker}: upload={upload}")
            logger.debug(f"[slot rules] {tracker}: decision={decision}")
        return decision
    except Exception as e:
        if lst:
            logger.warning(f"LST: slot rules could not be evaluated ({e}).")
            return LstSlotRules(meta).decision(Verdict.BLOCK, "LST slot eligibility could not be verified. Check the search results and retry.")
        # Other trackers fall back to the basic check.
        logger.warning(f"{tracker}: slot rules could not be evaluated ({e}); using the basic dupe check.", extra={"markup": False})
        return None
