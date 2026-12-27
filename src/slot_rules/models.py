# Upload Assistant © 2026 Audionut & wastaken7 — Licensed under UAPL v1.0
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any


class Verdict(Enum):
    ALLOW = "allow"
    BLOCK = "block"
    REVIEW = "review"


@dataclass
class SlotDecision:
    """Recommendation produced by a tracker's slot rules for one upload."""

    verdict: Verdict
    # One plain sentence saying what was found.
    reason: str
    tracker: str
    rules_date: date
    # Readable name of the slot the upload goes in, when the tracker uses slots.
    slot: str = ""
    # The tracker rule behind the verdict, in plain words.
    why: str = ""
    # Existing torrents that hold (or compete for) the upload's slot.
    conflicts: list[dict[str, Any]] = field(default_factory=lambda: list[dict[str, Any]]())
    notes: list[str] = field(default_factory=lambda: list[str]())
    # The tracker's rules page, when known.
    rules_url: str = ""
    # The upload replaces the releases in ``conflicts`` (a trump), rather than sitting beside them.
    trump: bool = False
    # Keep an existing recommendation informational even for trackers with strict slot checks.
    advisory_only: bool = False
