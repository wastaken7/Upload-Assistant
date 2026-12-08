# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
"""SeedCore's check-slot API decides whether the upload's slot is free."""

from datetime import date

from src.slot_rules.models import SlotDecision, Verdict

TRACKER = "SEEDCORE"
# Meta key where the SeedCore search stores its decision for ``evaluate_slots``.
SLOT_DECISION_KEY = "SEEDCORE_slot_decision"
GUIDE_DATE = date(2026, 12, 2)
WHY = "SeedCore's own slot check answered; every class (Remux, Encode, WEB-DL) has one SDR, one HDR and one Dolby Vision slot."


def site_decision(available: bool, message: str = "") -> SlotDecision:
    """Turn the check-slot answer into a slot decision."""
    if available:
        return SlotDecision(Verdict.ALLOW, message or "SeedCore says the slot for this release is free.", TRACKER, GUIDE_DATE, why=WHY)
    return SlotDecision(Verdict.BLOCK, message or "SeedCore says a release already holds this slot.", TRACKER, GUIDE_DATE, why=WHY)
