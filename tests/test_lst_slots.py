# ruff: noqa: S101
"""LST movie and TV eligibility, slot competition and replacement protections."""

from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from src.meta import Meta
from src.slot_rules.models import SlotDecision, Verdict
from src.slot_rules.registry import evaluate_slots
from src.uphelper import UploadHelper

pytestmark = pytest.mark.asyncio

TITLE = "Fictional Movie 2020"
WEB = f"{TITLE} 1080p AMZN WEB-DL DD 5.1 H.264"


def movie(**overrides: Any) -> Meta:
    fields: dict[str, Any] = {
        "category": "MOVIE",
        "name": f"{WEB}-NEW",
        "type": "WEBDL",
        "resolution": "1080p",
        "video_encode": "H.264",
        "service": "AMZN",
        "tag": "-NEW",
    }
    return Meta(**(fields | overrides))


def release(name: str = WEB, **fields: Any) -> dict[str, Any]:
    return {"name": f"{name}-OLD", "id": 1, **fields}


async def check(meta: Meta, *entries: dict[str, Any], internal: bool = False) -> SlotDecision:
    config = {"DEFAULT": {"slot_rules": False}, "TRACKERS": {"LST": {"internal": internal, "internal_groups": ["NEW"]}}}
    decision = await evaluate_slots(entries, meta, "LST", config)
    assert decision is not None
    assert decision.rules_date == date(2026, 12, 22)
    return decision


@pytest.mark.parametrize(
    ("kind", "resolution", "codec", "anime", "verdict"),
    [
        ("ENCODE", "576p", "x265", False, Verdict.BLOCK),
        ("ENCODE", "720p", "x264", False, Verdict.ALLOW),
        ("ENCODE", "720p", "AV1", True, Verdict.BLOCK),
        ("ENCODE", "1080p", "AV1", False, Verdict.BLOCK),
        ("ENCODE", "1080p", "AV1", True, Verdict.ALLOW),
        ("ENCODE", "2160p", "AV1", True, Verdict.ALLOW),
        ("WEBDL", "1080p", "AV1", False, Verdict.ALLOW),
        ("WEBDL", "1440p", "H.265", False, Verdict.ALLOW),
        ("WEBDL", "1440p", "AV1", True, Verdict.BLOCK),
        ("WEBDL", "2160p", "AV1", False, Verdict.ALLOW),
    ],
)
async def test_resolution_slots(kind: str, resolution: str, codec: str, anime: bool, verdict: Verdict) -> None:
    result = await check(movie(type=kind, resolution=resolution, video_encode=codec, anime=anime))
    assert result.verdict is verdict


async def test_sd_one_slot_per_provider_and_no_equivalent_hd() -> None:
    meta = movie(resolution="480p", video_encode="H.265")
    assert (await check(meta, release(WEB.replace("1080p", "576p")))).verdict is Verdict.BLOCK
    assert (await check(meta, release(WEB.replace("1080p AMZN", "576p NF")))).verdict is Verdict.ALLOW
    assert (await check(meta, release(f"{TITLE} 1080p BluRay REMUX AVC"))).verdict is Verdict.REVIEW


async def test_legacy_exception_requires_only_version_across_all_formats() -> None:
    meta = movie(type="DVDRIP", video_encode="DivX", resolution="480p")
    assert (await check(meta)).verdict is Verdict.ALLOW
    assert (await check(meta, release("DVD", type="Full Disc"))).verdict is Verdict.BLOCK
    meta.video_encode = ""
    meta.mediainfo = {"media": {"track": [{"@type": "Video", "Format": "MPEG-4 Visual", "CodecID": "DX50"}]}}
    assert (await check(meta)).verdict is Verdict.ALLOW
    assert (await check(meta, release())).verdict is Verdict.BLOCK


async def test_disc_competes_only_with_similar_discs() -> None:
    meta = movie(type="DISC", is_disc="DVD", resolution="480p", region="USA")
    assert (await check(meta, release())).verdict is Verdict.ALLOW
    assert (await check(meta, release("DVD5", type="Full Disc", res="576p"))).verdict is Verdict.REVIEW
    assert (await check(meta, release("DVD5", type="Full Disc", res="576p", region="FRA"))).verdict is Verdict.ALLOW


async def test_equal_size_and_count_do_not_close_other_versions() -> None:
    old = release(size=1024, file_count=1)
    meta = movie(filelist=["example.mkv"], source_size=1024, edition="Director's Cut")
    cut = await check(meta, old)
    assert cut.verdict is Verdict.REVIEW and "documented" in cut.reason
    meta.edition = "Open Matte"
    assert (await check(meta, old)).verdict is Verdict.ALLOW
    meta.edition = ""
    meta.three_d = "3D"
    assert (await check(meta, old)).verdict is Verdict.ALLOW


async def test_unknown_broadcast_slot_needs_review() -> None:
    assert (await check(movie(type="UHDTV", resolution="2160p"))).verdict is Verdict.REVIEW


async def test_video_evaluation_errors_cannot_bypass_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_meta: Meta) -> None:
        raise ValueError("invalid profile")

    monkeypatch.setattr("src.slot_rules.registry.profile_from_meta", fail)
    assert (await check(movie())).verdict is Verdict.BLOCK


async def test_3d_has_its_own_slot_including_repacks() -> None:
    meta = movie(type="REMUX", three_d="3D", video_encode="AVC")
    assert (await check(meta, release(f"{TITLE} 1080p BluRay REMUX AVC"))).verdict is Verdict.ALLOW
    assert (await check(meta, release(f"{TITLE} 1080p BluRay REMUX AVC", is_3d=True))).verdict is Verdict.REVIEW
    repack = release(name=f"{TITLE} REPACK 1080p BluRay REMUX AVC")
    meta.tag = "-OLD"
    assert (await check(meta, repack)).verdict is Verdict.ALLOW


@pytest.mark.parametrize(("kind", "source"), [("WEBDL", "AMZN WEB-DL"), ("ENCODE", "BluRay"), ("REMUX", "BluRay REMUX")])
async def test_dv_hdr_replaces_hdr_in_same_slot(kind: str, source: str) -> None:
    tier = "2160p" if kind == "REMUX" else "1080p"
    meta = movie(type=kind, resolution=tier, video_encode="H.265", hdr="DV HDR")
    old = release(f"{TITLE} {tier} {source} HDR H.265")
    result = await check(meta, old)
    assert result.verdict is Verdict.ALLOW and result.trump and result.conflicts == [old]
    meta.hdr = "HDR"
    assert (await check(meta, release(f"{TITLE} {tier} {source} DV HDR H.265"))).verdict is Verdict.BLOCK


async def test_web_slots_use_provider_and_hdr_fields_even_when_not_in_name() -> None:
    meta = movie(resolution="1440p", video_encode="H.265", hdr="DV HDR")
    old = release(f"{TITLE} 1440p WEB-DL H.265", provider="Amazon Prime Video", res="1080p", hdr_dv="DV P8 HDR", size=0)
    assert (await check(meta, old)).verdict is Verdict.BLOCK
    assert (await check(meta, dict(old, hdr_dv="HDR10+"))).verdict is Verdict.ALLOW
    assert (await check(meta, dict(old, hdr_dv="DV P5"))).verdict is Verdict.ALLOW
    assert (await check(meta, dict(old, provider="Netflix"))).verdict is Verdict.ALLOW


async def test_hybrid_competes_with_hybrid_and_requires_review_against_native() -> None:
    meta = movie(type="REMUX", resolution="2160p", video_encode="HEVC", hdr="DV HDR", webdv=True)
    native = release(f"{TITLE} 2160p REMUX DV HDR HEVC")
    result = await check(meta, native)
    assert result.verdict is Verdict.REVIEW and not result.trump
    meta.hdr = "DV HDR10+"
    result = await check(meta, release(f"{TITLE} 2160p Hybrid REMUX DV HDR HEVC"))
    assert result.verdict is Verdict.ALLOW and result.trump


async def test_single_lossless_exception_across_providers() -> None:
    meta = movie(resolution="2160p", video_encode="H.265", audio="TrueHD")
    amazon = release(f"{TITLE} 2160p AMZN WEB-DL DD+ H.265")
    netflix = release(f"{TITLE} 2160p NF WEB-DL DD+ H.265", id=2)
    lossless = release(f"{TITLE} 2160p NF WEB-DL TrueHD H.265", id=3)
    # A sole lossless release may use NF's normal slot.
    assert (await check(meta, lossless)).verdict is Verdict.ALLOW
    assert (await check(meta, amazon, lossless)).conflicts == [amazon]
    occupied = await check(meta, amazon, netflix, lossless)
    assert occupied.verdict is Verdict.REVIEW and occupied.conflicts == [lossless] and not occupied.trump


async def test_internal_protection_outranks_repack_and_trumpable() -> None:
    meta = movie(repack="REPACK")
    old = release(internal=1, trumpable=True)
    for authorized in (False, True):
        result = await check(meta, old, internal=authorized)
        assert result.verdict is Verdict.REVIEW and not result.trump
    same_group = dict(release(internal=1, trumpable=True), name=f"{WEB}-NEW")
    meta.name = f"{WEB} REPACK-NEW"
    result = await check(meta, same_group)
    assert result.verdict is Verdict.REVIEW and not result.trump
    result = await check(meta, same_group, internal=True)
    assert result.verdict is Verdict.ALLOW and result.trump


async def test_internal_status_permits_coexistence_without_creating_a_report() -> None:
    result = await check(movie(), release(), internal=True)
    assert result.verdict is Verdict.ALLOW and not result.trump and not result.conflicts


async def test_contingent_replacements_and_exact_protection() -> None:
    assert (await check(movie(), release(trumpable=True))).verdict is Verdict.REVIEW
    assert (await check(movie(), release(seeders=0))).verdict is Verdict.REVIEW
    exact = dict(release(), name=f"{WEB}-NEW")
    assert (await check(movie(), exact)).verdict is Verdict.BLOCK
    assert (await check(movie(), dict(exact, trumpable=True))).verdict is Verdict.REVIEW
    assert (await check(movie(), dict(exact, internal=True, trumpable=True))).verdict is Verdict.BLOCK


@pytest.mark.parametrize("slot_rules", [True, False])
async def test_season_pack_cannot_downgrade_mandatory_episode_review(slot_rules: bool) -> None:
    config = {"DEFAULT": {"slot_rules": slot_rules}, "TRACKERS": {"LST": {}}}
    name = "Fictional Show S01E02 1080p AMZN WEB-DL H.264-NEW"
    meta = movie(category="TV", name=name, season="S01", episode="E02", dupe=True, unattended=True)
    episode = {"name": name, "id": 1, "trumpable": True}
    pack = {"name": name.replace("S01E02", "S01"), "id": 2}
    expected = await evaluate_slots([episode], meta, "LST", config)
    assert expected is not None and expected.verdict is Verdict.REVIEW and not expected.advisory_only
    decision = await evaluate_slots([episode, pack], meta, "LST", config)
    assert decision == replace(expected, conflicts=[episode, pack])
    blocked, _ = await UploadHelper(config).dupe_check([], meta, "LST", decision)
    assert blocked

    pack_only = await evaluate_slots([pack], meta, "LST", config)
    if slot_rules:
        assert pack_only is not None and pack_only.advisory_only
    else:
        assert pack_only is None
