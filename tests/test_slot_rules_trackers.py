# ruff: noqa: S101
"""Slot rule tables per tracker. Titles and groups are fictional."""

import re
from dataclasses import replace
from typing import Any

import pytest

from src.meta import Meta
from src.slot_rules.base import SlotRules
from src.slot_rules.models import Verdict
from src.slot_rules.profile import ReleaseProfile, _traits_from_mediainfo_json, profile_from_entry
from src.slot_rules.trackers.aither import AitherSlotRules
from src.slot_rules.trackers.anthelion import AnthelionSlotRules
from src.slot_rules.trackers.avistaz import AvistaZSlotRules, CinemaZSlotRules, PrivateHDSlotRules
from src.slot_rules.trackers.bjshare import BjShareSlotRules
from src.slot_rules.trackers.brazilian import CapybaraBRSlotRules, SamaritanoSlotRules
from src.slot_rules.trackers.cathoderaytube import CathodeRayTubeSlotRules
from src.slot_rules.trackers.greatposterwall import EMPTY_SLOTS_KEY, GreatPosterWallSlotRules
from src.slot_rules.trackers.hdtorrents import HDTorrentsSlotRules
from src.slot_rules.trackers.lst import LstSlotRules
from src.slot_rules.trackers.luminarr import LuminarrSlotRules
from src.slot_rules.trackers.simple import DreadVaultSlotRules, MTeamSlotRules, SeedpoolSlotRules, TorrentLeechSlotRules
from src.slot_rules.trackers.ulcx import UlcxSlotRules
from src.slot_rules.trackers.vultu import VultuSlotRules, site_release_type
from src.slot_rules.trackers.webproviders import HomieHelpDeskSlotRules, SkipTheCommercialsSlotRules

GB = 1024**3
T = "Fictional.Film.2021"


def mediainfo(*, bitrate: str = "8 000 kb/s", audio: tuple[str, ...] = ("English",), subtitles: tuple[str, ...] = ()) -> str:
    sections = ["General\nComplete name : film.mkv", f"Video\nFormat : AVC\nBit rate : {bitrate}\nColor primaries : BT.709"]
    sections += [f"Audio #{index}\nFormat : E-AC-3\nChannel(s) : 6 channels\nLanguage : {language}" for index, language in enumerate(audio, 1)]
    sections += [f"Text #{index}\nLanguage : {language}" for index, language in enumerate(subtitles, 1)]
    return "\n\n".join(sections)


def prof(name: str, size_gb: float | None = None, **extra: Any) -> ReleaseProfile:
    provider = re.search(r"\b(AMZN|NF|ATVP|DSNP|HMAX)\b", name)
    entry: dict[str, Any] = {"name": name, **extra}
    if size_gb is not None:
        entry["size"] = int(size_gb * GB)
    return profile_from_entry(entry, provider=provider.group(1) if provider else None)


def verdict(rules: SlotRules, upload: ReleaseProfile, *existing: ReleaseProfile) -> Verdict | None:
    decision = rules.evaluate(upload, list(existing))
    return decision.verdict if decision else None


ALLOW, BLOCK, REVIEW = Verdict.ALLOW, Verdict.BLOCK, Verdict.REVIEW


class TestGeneric:
    def test_full_disc_uses_basic_check(self) -> None:
        assert verdict(AitherSlotRules(), prof(f"{T}.1080p.BluRay.AVC.DTS-HD.MA.5.1-NOGRPA", type="Full Disc")) is None

    def test_exact_release_blocks(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(TorrentLeechSlotRules(), upload, replace(upload, exact=True)) is BLOCK

    def test_newer_repack_blocks_original(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(DreadVaultSlotRules(), upload, prof(f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")) is BLOCK


class TestAither:
    rules = AitherSlotRules()

    def test_free_slot(self) -> None:
        assert verdict(self.rules, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")) is ALLOW

    def test_held_web_slot(self) -> None:
        assert verdict(self.rules, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA"), prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK

    def test_dv_hdr_trumps_hdr(self) -> None:
        upload = prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.DV.HDR.H.265-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.HDR.H.265-NOGRPB")) is ALLOW

    def test_dv_only_has_its_own_slot(self) -> None:
        upload = prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.HDR.H.265-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.DV.H.265-NOGRPB")) is ALLOW

    def test_x264_quality_and_retention_slots(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA", 10)
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 15)) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 11)) is BLOCK
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 15), prof(f"{T}.1080p.BluRay.DD.x264-NOGRPC", 5)) is BLOCK

    def test_webrip_needs_review(self) -> None:
        assert verdict(self.rules, prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPA")) is REVIEW

    def test_2160p_encode_slots_split_by_source_not_hdr10plus(self) -> None:
        retail_hdr10p = prof(f"{T}.2160p.BluRay.DTS-HD.MA.5.1.HDR10+.x265-NOGRPA")
        assert verdict(self.rules, retail_hdr10p, prof(f"{T}.2160p.BluRay.DTS-HD.MA.5.1.DV.HDR.x265-NOGRPB")) is BLOCK
        hybrid = prof(f"{T}.2160p.BluRay.Hybrid.DTS-HD.MA.5.1.DV.HDR10+.x265-NOGRPA")
        assert verdict(self.rules, hybrid, prof(f"{T}.2160p.BluRay.DTS-HD.MA.5.1.DV.HDR.x265-NOGRPB")) is ALLOW

    def test_unknown_hdr_of_existing_is_review(self) -> None:
        upload = prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.HDR.H.265-NOGRPA")
        unknown = replace(prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.H.265-NOGRPB"), hdr=None)
        assert verdict(self.rules, upload, unknown) is REVIEW


class TestAnthelion:
    rules = AnthelionSlotRules()

    def test_encode_closes_web_slot_of_same_range(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is BLOCK

    def test_sdr_encode_does_not_close_hdr_web(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.HDR.H.265-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is ALLOW

    def test_2160p_dynamic_range_slots(self) -> None:
        upload = prof(f"{T}.2160p.BluRay.DV.x265-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.2160p.BluRay.HDR.x265-NOGRPB")) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.2160p.BluRay.DV.x265-NOGRPB")) is BLOCK

    def test_av1_and_editions_have_own_slots(self) -> None:
        existing = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")
        assert verdict(self.rules, prof(f"{T}.1080p.BluRay.Opus.AV1-NOGRPA"), existing) is ALLOW
        assert verdict(self.rules, prof(f"{T}.Directors.Cut.1080p.BluRay.DD5.1.x264-NOGRPA"), existing) is ALLOW

    def test_edition_flags_from_tracker(self) -> None:
        upload = prof(f"{T}.Extended.1080p.BluRay.DD5.1.x264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB", flags=["Extended"])) is BLOCK


class TestLst:
    rules = LstSlotRules()

    def test_web_dl_per_provider(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK

    def test_held_encode_needs_review(self) -> None:
        assert verdict(self.rules, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB")) is REVIEW

    def test_720p_x265_is_not_listed(self) -> None:
        assert verdict(self.rules, prof(f"{T}.720p.BluRay.DD5.1.x265-NOGRPA")) is REVIEW

    def test_internal_holder_needs_review(self) -> None:
        # Only a directly superior release may be uploaded beside an internal; the user has to judge that.
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", internal=1)) is REVIEW


class TestUlcx:
    rules = UlcxSlotRules()

    def test_size_tiers(self) -> None:
        upload = replace(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), video_bitrate_kbps=8_000)
        transparent = prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", media_info=mediainfo(bitrate="25.0 Mb/s"))
        compact = prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", media_info=mediainfo(bitrate="9 000 kb/s"))
        assert verdict(self.rules, upload, transparent) is ALLOW
        assert verdict(self.rules, upload, compact) is BLOCK

    def test_missing_bitrate_needs_review(self) -> None:
        assert verdict(self.rules, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")) is REVIEW

    def test_bitrate_shown_as_ceiling_is_compact(self) -> None:
        # MediaInfo shows 12 040 kb/s as "12.0 Mb/s", which is still the Compact tier.
        transparent = prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", media_info=mediainfo(bitrate="20.0 Mb/s"))
        for kbps in (12_040, 12_000):
            upload = replace(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), video_bitrate_kbps=kbps)
            assert verdict(self.rules, upload, transparent) is ALLOW
        upload = replace(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), video_bitrate_kbps=12_050)
        assert verdict(self.rules, upload, transparent) is BLOCK
        upload_2160p = replace(prof(f"{T}.2160p.BluRay.DD5.1.x265-NOGRPA"), video_bitrate_kbps=18_049, hdr=frozenset())
        transparent_2160p = prof(f"{T}.2160p.BluRay.DTS.x265-NOGRPB", media_info=mediainfo(bitrate="30.0 Mb/s"))
        assert verdict(self.rules, upload_2160p, transparent_2160p) is ALLOW

    def test_overall_bitrate_is_not_video_bitrate(self) -> None:
        mediainfo_json = {"media": {"track": [{"@type": "General", "OverallBitRate": "15000000"}, {"@type": "Video", "Format": "AVC"}]}}
        assert _traits_from_mediainfo_json(mediainfo_json).video_bitrate_kbps is None

    def test_sd_encode_not_allowed(self) -> None:
        assert verdict(self.rules, prof(f"{T}.480p.DVDRip.x264-NOGRPA", type="Encode")) is BLOCK

    def test_dv_hdr10_and_hdr10_plus_coexist(self) -> None:
        upload = prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.DV.HDR.H.265-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.HDR10+.H.265-NOGRPB")) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.DV.HDR10+.H.265-NOGRPB")) is BLOCK


class TestLuminarr:
    rules = LuminarrSlotRules()

    def test_encodes_coexist_with_20_percent_size_difference(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA", 10)
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 12.5)) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 11)) is BLOCK

    def test_hdr_types(self) -> None:
        sdr = prof(f"{T}.2160p.BluRay.DD5.1.x265-NOGRPB", 20)
        hdr10 = prof(f"{T}.2160p.BluRay.HDR.DD5.1.x265-NOGRPB", 20)
        assert verdict(self.rules, prof(f"{T}.2160p.BluRay.HDR.DD5.1.x265-NOGRPA", 20), sdr) is ALLOW
        assert verdict(self.rules, prof(f"{T}.2160p.BluRay.HDR10+.DD5.1.x265-NOGRPA", 20), hdr10) is ALLOW

    def test_web_dl_trumps_webrip(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        assert verdict(self.rules, upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is ALLOW


class TestSimpleTrackers:
    def test_mteam_groups(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA", 10)
        assert verdict(MTeamSlotRules(), upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPA", 12)) is BLOCK
        assert verdict(MTeamSlotRules(), upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 12)) is ALLOW
        assert verdict(MTeamSlotRules(), upload, prof(f"{T}.1080p.BluRay.DTS.x265-NOGRPA", 12)) is ALLOW
        assert verdict(MTeamSlotRules(), upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB", 10)) is BLOCK

    def test_torrentleech_and_dreadvault(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        existing = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")
        assert verdict(TorrentLeechSlotRules(), upload, existing) is ALLOW
        assert verdict(DreadVaultSlotRules(), upload, existing) is ALLOW

    def test_seedpool_low_resolution(self) -> None:
        assert verdict(SeedpoolSlotRules(), prof(f"{T}.720p.BluRay.DD5.1.x264-NOGRPA")) is REVIEW
        assert verdict(SeedpoolSlotRules(), prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")) is ALLOW


class TestAvistaZNetwork:
    def test_cinemaz_source_priority(self) -> None:
        bluray = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        webrip = prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")
        assert verdict(CinemaZSlotRules(), webrip, bluray) is BLOCK
        assert verdict(CinemaZSlotRules(), bluray, webrip) is ALLOW

    def test_avistaz_x264_and_x265_coexist(self) -> None:
        meta = Meta(category="MOVIE")
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x265-NOGRPA")
        assert verdict(AvistaZSlotRules(meta), upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is ALLOW
        assert verdict(AvistaZSlotRules(meta), upload, prof(f"{T}.1080p.BluRay.DTS.x265-NOGRPB")) is BLOCK
        assert verdict(AvistaZSlotRules(Meta(category="TV")), upload) is REVIEW

    def test_avistaz_two_web_dls_from_different_services(self) -> None:
        rules = AvistaZSlotRules(Meta(category="MOVIE"))
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        netflix = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")
        assert verdict(rules, upload, netflix) is ALLOW
        assert verdict(rules, upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        assert verdict(rules, upload, netflix, prof(f"{T}.1080p.ATVP.WEB-DL.DDP5.1.H.264-NOGRPC")) is BLOCK
        assert verdict(rules, upload, prof(f"{T}.1080p.WEB-DL.DDP5.1.H.264-NOGRPB")) is REVIEW
        # A Blu-ray encode still replaces WEB-DLs.
        assert verdict(rules, upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is BLOCK
        # The limit is two WEB-DLs per resolution, whatever their codec.
        hevc = prof(f"{T}.1080p.ATVP.WEB-DL.DDP5.1.H.265-NOGRPC")
        assert verdict(rules, hevc, netflix, prof(f"{T}.1080p.DSNP.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK

    def test_avistaz_source_priority_crosses_codecs(self) -> None:
        rules = AvistaZSlotRules(Meta(category="MOVIE"))
        webrip = prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x265-NOGRPA")
        assert verdict(rules, webrip, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is BLOCK
        assert verdict(rules, webrip, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        bluray = prof(f"{T}.1080p.BluRay.DD5.1.x265-NOGRPA")
        assert verdict(rules, bluray, prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")) is ALLOW
        # A better source whose codec is unknown may be in the XviD/DivX slot.
        assert verdict(rules, webrip, replace(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB"), codec=None)) is REVIEW

    def test_avistaz_lists_replaced_releases_from_other_slots(self) -> None:
        rules = AvistaZSlotRules(Meta(category="MOVIE"))
        webrip = prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")
        decision = rules.evaluate(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA"), [webrip])
        assert decision is not None
        assert decision.verdict is ALLOW
        assert [entry["name"] for entry in decision.conflicts] == [webrip.name]
        assert "Report it as a trump" in decision.reason

    def test_avistaz_xvid_web_dls_follow_source_priority(self) -> None:
        rules = AvistaZSlotRules(Meta(category="MOVIE"))
        xvid_web = prof(f"{T}.576p.AMZN.WEB-DL.AAC2.0.XviD-NOGRPA")
        assert verdict(rules, xvid_web, prof(f"{T}.576p.BluRay.DD2.0.x264-NOGRPB")) is BLOCK
        decision = rules.evaluate(prof(f"{T}.576p.BluRay.DD2.0.x264-NOGRPA"), [prof(f"{T}.576p.AMZN.WEB-DL.AAC2.0.XviD-NOGRPB")])
        assert decision is not None
        assert decision.verdict is ALLOW
        assert len(decision.conflicts) == 1
        # A WEB-DL's codec doesn't decide its slot, so an unknown one is still compared.
        assert verdict(rules, prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPA"), replace(prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB"), codec=None)) is BLOCK

    def test_privatehd(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(PrivateHDSlotRules(), upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is ALLOW
        assert verdict(PrivateHDSlotRules(), upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        encode = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        assert verdict(PrivateHDSlotRules(), encode, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB")) is REVIEW
        assert verdict(PrivateHDSlotRules(), encode, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB"), prof(f"{T}.1080p.BluRay.DD.x264-NOGRPC")) is BLOCK


class TestHDTorrents:
    rules = HDTorrentsSlotRules()

    def test_1080p_x264_two_sources(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        assert verdict(self.rules, upload) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB")) is REVIEW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB"), prof(f"{T}.1080p.BluRay.DD.x264-NOGRPC")) is BLOCK

    def test_web_providers_and_webrip(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(self.rules, upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is ALLOW
        assert verdict(self.rules, upload, prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")) is ALLOW


class TestWebProviderTrackers:
    def test_homiehelpdesk(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(HomieHelpDeskSlotRules(), upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is ALLOW
        assert verdict(HomieHelpDeskSlotRules(), upload, prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        encode = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        assert verdict(HomieHelpDeskSlotRules(), encode, prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB")) is REVIEW

    def test_skipthecommercials_internal(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        internal = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-STC")
        external = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")
        assert verdict(SkipTheCommercialsSlotRules(), upload, internal) is ALLOW
        assert verdict(SkipTheCommercialsSlotRules(), upload, internal, external) is BLOCK


class TestCathodeRayTube:
    rules = CathodeRayTubeSlotRules()

    def test_encodes(self) -> None:
        existing = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")
        assert verdict(self.rules, prof(f"{T}.1080p.BluRay.DD5.1.x265-NOGRPA"), existing) is ALLOW
        assert verdict(self.rules, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), existing) is REVIEW
        assert verdict(self.rules, prof(f"{T}.720p.BluRay.DD5.1.x264-NOGRPA")) is REVIEW

    def test_remux_basic_and_full_featured(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA")
        first = prof(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPB")
        second = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPC")
        assert verdict(self.rules, upload, first) is REVIEW
        assert verdict(self.rules, upload, first, second) is BLOCK


class TestBrazilian:
    def test_capybara_1080p_web_dl(self) -> None:
        rules = CapybaraBRSlotRules(Meta(category="MOVIE"))
        upload = replace(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", 6), audio_languages=frozenset({"en", "pt"}), subtitle_languages=frozenset({"pt"}))
        dual = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", 6, media_info=mediainfo(audio=("English", "Portuguese (BR)"), subtitles=("Portuguese (BR)",)))
        original = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", 6, media_info=mediainfo(audio=("English",)))
        assert verdict(rules, upload, original) is ALLOW
        assert verdict(rules, upload, dual) is BLOCK
        assert verdict(rules, upload, replace(dual, size=int(9 * GB))) is ALLOW
        assert verdict(rules, replace(upload, audio_languages=frozenset({"en"})), replace(dual, size=int(9 * GB))) is BLOCK
        assert verdict(rules, upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", 6)) is REVIEW

    def test_capybara_4k_and_uncovered_types(self) -> None:
        rules = CapybaraBRSlotRules(Meta(category="MOVIE"))
        upload = prof(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.DV.HDR.H.265-NOGRPA")
        assert verdict(rules, upload, prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.HDR.H.265-NOGRPB")) is ALLOW
        assert verdict(rules, upload, prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.H.265-NOGRPB")) is ALLOW
        assert verdict(rules, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")) is None

    def test_samaritano(self) -> None:
        rules = SamaritanoSlotRules()
        upload = replace(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA"), audio_languages=frozenset({"en", "pt"}), audio_codec="DD+", audio_channels="5.1")
        same = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", media_info=mediainfo(audio=("English", "Portuguese (BR)")))
        original = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", media_info=mediainfo(audio=("English",)))
        assert verdict(rules, upload, same) is BLOCK
        assert verdict(rules, upload, original) is ALLOW
        assert verdict(rules, replace(upload, audio_languages=frozenset({"en"})), same) is BLOCK
        assert verdict(rules, upload, prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is REVIEW
        assert verdict(rules, upload, prof(f"{T}.2160p.NF.WEB-DL.DDP5.1.H.265-NOGRPB")) is ALLOW


def test_greatposterwall_always_reviews_with_empty_slots() -> None:
    meta = Meta(category="MOVIE")
    meta[EMPTY_SLOTS_KEY] = {"1080p": ["English quality slot", "Retention slot"]}
    decision = GreatPosterWallSlotRules(meta).evaluate(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), [])
    assert decision is not None
    assert decision.verdict is REVIEW
    assert "Retention slot" in decision.notes[0]


class TestCapybaraCompleteDual:
    dual_web = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", 6, media_info=mediainfo(audio=("English", "Portuguese (BR)"), subtitles=("Portuguese (BR)",)))
    subbed_remux = replace(prof(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA", 28), audio_languages=frozenset({"en"}), subtitle_languages=frozenset({"en", "pt"}))

    def test_trumps_subtitle_only_release_of_any_type(self) -> None:
        assert verdict(CapybaraBRSlotRules(Meta(category="MOVIE")), self.subbed_remux, self.dual_web) is BLOCK

    def test_other_resolution_needs_review(self) -> None:
        upload = replace(self.subbed_remux, resolution="2160p")
        assert verdict(CapybaraBRSlotRules(Meta(category="MOVIE")), upload, self.dual_web) is REVIEW

    def test_dual_upload_and_portuguese_originals_are_not_affected(self) -> None:
        dual_remux = replace(self.subbed_remux, audio_languages=frozenset({"en", "pt"}))
        assert verdict(CapybaraBRSlotRules(Meta(category="MOVIE")), dual_remux, self.dual_web) is None
        portuguese = replace(self.subbed_remux, audio_languages=frozenset({"pt"}))
        assert verdict(CapybaraBRSlotRules(Meta(category="MOVIE", original_language="pt")), portuguese, self.dual_web) is None


class TestReviewFixes:
    def test_capybara_trump_does_not_need_a_free_place(self) -> None:
        rules = CapybaraBRSlotRules(Meta(category="MOVIE"))
        upload = replace(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", 6), audio_languages=frozenset({"en", "pt"}), subtitle_languages=frozenset({"pt"}))
        first = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", 6, media_info=mediainfo(audio=("English",)))
        second = prof(f"{T}.1080p.HMAX.WEB-DL.DDP5.1.H.264-NOGRPC", 10, media_info=mediainfo(audio=("English",)))
        assert verdict(rules, upload, first, second) is ALLOW

    def test_repack_replaces_a_holder_when_places_are_full(self) -> None:
        crt_upload = prof(f"{T}.REPACK.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA")
        crt_holders = (prof(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA"), prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB"))
        assert verdict(CathodeRayTubeSlotRules(), crt_upload, *crt_holders) is ALLOW
        hdt_upload = prof(f"{T}.REPACK.1080p.BluRay.DD5.1.x264-NOGRPA")
        hdt_holders = (prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB"))
        assert verdict(HDTorrentsSlotRules(), hdt_upload, *hdt_holders) is ALLOW

    def test_ant_repack_into_filled_slot_still_needs_a_token(self) -> None:
        decision = AnthelionSlotRules().evaluate(prof(f"{T}.REPACK.2160p.BluRay.DV.x265-NOGRPA"), [prof(f"{T}.2160p.BluRay.DV.x265-NOGRPA")])
        assert decision is not None
        assert decision.verdict is BLOCK
        assert "slot override token" in decision.why

    def test_newer_repack_without_codec_in_name_needs_review(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(TorrentLeechSlotRules(), upload, prof(f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1-NOGRPA")) is REVIEW

    def test_unconfirmed_repack_does_not_replace_a_holder(self) -> None:
        upload = prof(f"{T}.REPACK.1080p.BluRay.DD5.1-NOGRPA")
        holders = (prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), prof(f"{T}.1080p.BluRay.DTS.x264-NOGRPB"))
        assert verdict(HDTorrentsSlotRules(), replace(upload, codec=None), *holders) is not ALLOW

    def test_skipthecommercials_ignores_non_web_releases_for_web_uploads(self) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        assert verdict(SkipTheCommercialsSlotRules(), upload, prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is ALLOW

    def test_group_without_release_group_is_none(self) -> None:
        assert prof(f"{T}.1080p.WEB-DL.H.264").group is None
        assert prof(f"{T}.1080p.WEB-DL.H.264-NOGRPA [TGx]").group == "nogrpa"


class TestVultu:
    rules = VultuSlotRules()

    @staticmethod
    def site(name: str, source: str | None = None) -> ReleaseProfile:
        """A release as the module reads it from the duplicates endpoint."""
        return prof(name, type=site_release_type(name, source))

    @pytest.mark.parametrize(
        ("upload", "existing", "source"),
        [
            (f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEBRip.x264-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.BluRay.x264-NOGRPA", f"{T}.1080p.BDRip.x264-NOGRPB", "BDRip"),
            (f"{T}.2160p.WEB-DL.DV.HDR.H.265-NOGRPA", f"{T}.2160p.WEB-DL.HDR.H.265-NOGRPB", "WEB-DL"),
            (f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", "WEB-DL"),
            (f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", "WEB-DL"),
            # Same codec family: H.265 and AV1 share the place, and so do x264, H.264 and AVC.
            (f"{T}.1080p.WEB-DL.AV1-NOGRPA", f"{T}.1080p.WEB-DL.H.265-NOGRPB", "WEB-DL"),
            # No place of its own: a 720p encode is only x264, and a WEBRip only goes beside a WEB-DL.
            (f"{T}.720p.BluRay.x265-NOGRPA", f"{T}.720p.BluRay.x264-NOGRPB", "BluRay"),
            (f"{T}.1080p.WEBRip.x265-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            # Without a family, a release competes in both places.
            (f"{T}.1080p.WEB-DL.H.265-NOGRPA", f"{T}.1080p.WEBRip.x264-NOGRPB", "WEBRip"),
            # A word outside the site's catalogue, the group, the title or a 3D in it open no slot.
            (f"{T}.Ultimate.Cut.1080p.WEB-DL.H.264-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEB-DL.H.264-IMAX", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEB-DL.H.264-3D", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            ("Uncut.Film.2021.1080p.WEB-DL.H.264-NOGRPA", "Film.2021.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            ("Film.3D.2021.1080p.WEB-DL.H.264-NOGRPA", "Film.2021.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            # HDR10P is how some groups write HDR10+.
            (f"{T}.2160p.WEB-DL.DV.HDR10+.H.265-NOGRPA", f"{T}.2160p.WEB-DL.DV.HDR10P.H.265-NOGRPB", "WEB-DL"),
            # What cannot be read is compared by hand.
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", f"{T}.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", f"{T}.1080p.H.264-NOGRPB", None),
            (f"{T}.1080p.H.264-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
        ],
    )
    def test_the_same_slot_goes_to_the_moderation(self, upload: str, existing: str, source: str | None) -> None:
        assert verdict(self.rules, prof(upload), self.site(existing, source)) is REVIEW

    @pytest.mark.parametrize(
        ("upload", "existing", "source"),
        [
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", f"{T}.720p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", f"{T}.1080p.BluRay.x264-NOGRPB", "BluRay"),
            (f"{T}.1080p.BluRay.x264-NOGRPA", f"{T}.1080p.BluRay.REMUX.AVC.TrueHD.5.1-NOGRPB", "Remux"),
            (f"{T}.1080p.WEB-DL.H.265-NOGRPA", f"{T}.1080p.WEB-DL.HDR.H.265-NOGRPB", "WEB-DL"),
            (f"{T}.2160p.WEB-DL.DV.H.265-NOGRPA", f"{T}.2160p.WEB-DL.HDR.H.265-NOGRPB", "WEB-DL"),
            (f"{T}.Directors.Cut.1080p.WEB-DL.H.264-NOGRPA", f"{T}.Extended.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.3D.1080p.BluRay.x264-NOGRPA", f"{T}.1080p.BluRay.x264-NOGRPB", "BluRay"),
            (f"{T}.Extended.1080p.WEB-DL.2019.H.264-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            ("Uncut.Film.2021.1080p.WEB-DL.H.264-NOGRPA", "Uncut.Film.2021.Extended.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.BW.1080p.WEB-DL.H.264-NOGRPA", f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", f"{T}.Colorized.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            (f"{T}.Extras.1080p.WEB-DL.H.264-NOGRPA", f"{T}.Bonus.Disc.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL"),
            # A full disc holds no slot of an encode.
            (f"{T}.1080p.BluRay.x264-NOGRPA", f"{T}.1080p.Blu-ray.AVC.DTS-HD.MA.5.1-NOGRPB", "BluRay"),
            # The other codec family has its own place, in a WEB-DL and in an encode at 1080p or more.
            (f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.265-NOGRPB", "WEB-DL"),
            (f"{T}.1080p.BluRay.AV1-NOGRPA", f"{T}.1080p.BDRip.x264-NOGRPB", "BDRip"),
            (f"{T}.2160p.BluRay.HDR.x265-NOGRPA", f"{T}.2160p.BluRay.HDR.x264-NOGRPB", "BluRay"),
            (f"{T}.1080i.BluRay.x264-NOGRPA", f"{T}.1080p.BluRay.x265-NOGRPB", "BluRay"),
        ],
    )
    def test_another_slot_is_free(self, upload: str, existing: str, source: str) -> None:
        assert verdict(self.rules, prof(upload), self.site(existing, source)) is ALLOW

    @pytest.mark.parametrize(
        ("values", "exact", "expected"),
        [
            ({}, False, REVIEW),
            ({}, True, BLOCK),
            # Nobody is there to answer, and the core uploads on a REVIEW when the basic check found nothing.
            ({"unattended": True}, False, BLOCK),
            ({"unattended": True, "unattended_confirm": True}, False, REVIEW),
        ],
    )
    def test_a_newer_repack_on_the_site_only_blocks_when_nobody_can_answer(self, values: dict[str, Any], exact: bool, expected: Verdict) -> None:
        upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        repack = replace(self.site(f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", "WEB-DL"), exact=exact)
        assert verdict(VultuSlotRules(Meta(**values)), upload, repack) is expected

    def test_only_the_own_codec_family_is_compared(self) -> None:
        h264 = self.site(f"{T}.1080p.WEB-DL.H.264-NOGRPB", "WEB-DL")
        h265 = self.site(f"{T}.1080p.WEB-DL.H.265-NOGRPC", "WEB-DL")
        own = self.rules.evaluate(prof(f"{T}.1080p.WEB-DL.H.265-NOGRPA"), [h264, h265])
        both = self.rules.evaluate(prof(f"{T}.1080p.WEBRip.x264-NOGRPA"), [h264, h265])
        assert own is not None
        assert both is not None
        assert [conflict["name"] for conflict in own.conflicts] == [h265.name]
        assert {conflict["name"] for conflict in both.conflicts} == {h264.name, h265.name}

    @pytest.mark.parametrize(
        ("upload", "slot"),
        [(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.265-NOGRPA", "1080p · WEB · SDR · H.265/AV1"), (f"{T}.Extended.2160p.WEBRip.DV.HDR.x265-NOGRPA", "2160p · WEB · HDR · Extended")],
    )
    def test_the_decision_names_the_slot(self, upload: str, slot: str) -> None:
        decision = self.rules.evaluate(prof(upload), [])
        assert decision is not None
        assert decision.verdict is ALLOW
        assert decision.slot == slot

    @pytest.mark.parametrize(
        ("name", "source", "expected"),
        [
            (f"{T}.1080p.BluRay.x264-NOGRPA", "BluRay", "Encode"),
            (f"{T}.1080p.BluRay.DTS-NOGRPA", "BluRay", "Encode"),
            (f"{T}.1080p.Blu-ray.AVC.DTS-HD.MA.5.1-NOGRPA", "BluRay", "Full Disc"),
            (f"{T}.1080p.BD50.AVC-NOGRPA", "BluRay", "Full Disc"),
            (f"{T}.COMPLETE.BLURAY-NOGRPA", "BluRay", "Full Disc"),
            (f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA", "Remux", "Remux"),
            (f"{T}.PAL.DVD9-NOGRPA", None, "Full Disc"),
            (f"{T}.NTSC.3xDVD9-NOGRPA", None, "Full Disc"),
            (f"{T}.1080p.BDRip.x264-NOGRPA", "BDRip", "BDRip"),
            (f"{T}.1080p.WEB-DL.H.264-NOGRPA", "WEB-DL", "WEB-DL"),
            (f"{T}.1080p.x264-NOGRPA", None, None),
        ],
    )
    def test_site_release_type(self, name: str, source: str | None, expected: str | None) -> None:
        assert site_release_type(name, source) == expected


class TestRepackIdentity:
    def test_repack_of_another_edition_does_not_block(self) -> None:
        upload = prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA")
        assert verdict(TorrentLeechSlotRules(), upload, prof(f"{T}.Directors.Cut.REPACK.1080p.BluRay.DD5.1.x264-NOGRPA")) is ALLOW

    def test_repack_of_another_kind_does_not_replace_a_holder(self) -> None:
        upload = prof(f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
        holders = (prof(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPA"), prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB"))
        assert verdict(CathodeRayTubeSlotRules(), upload, *holders) is BLOCK


def test_repack_from_another_provider_is_a_different_release() -> None:
    upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
    assert verdict(TorrentLeechSlotRules(), upload, prof(f"{T}.REPACK.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPA")) is ALLOW
    assert verdict(TorrentLeechSlotRules(), upload, prof(f"{T}.REPACK.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")) is BLOCK
    assert verdict(TorrentLeechSlotRules(), upload, prof(f"{T}.REPACK.1080p.WEB-DL.DDP5.1.H.264-NOGRPA")) is REVIEW


def test_every_tracker_links_its_rules_page() -> None:
    from src.slot_rules.pages import RULES_PAGES
    from src.slot_rules.registry import MUSIC_SLOT_RULES, SLOT_RULES

    trackers = (set(SLOT_RULES) | set(MUSIC_SLOT_RULES)) - {"TORRENTLEECH"}
    assert trackers == set(RULES_PAGES)
    assert all(page.url.startswith("https://") for page in RULES_PAGES.values())
    decision = AitherSlotRules().evaluate(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA"), [])
    assert decision is not None
    assert decision.rules_url == RULES_PAGES["AITHER"].url
    assert decision.rules_date == RULES_PAGES["AITHER"].updated


def test_trump_needs_room_beside_coexisting_releases() -> None:
    from collections.abc import Sequence

    from src.slot_rules.models import SlotDecision
    from src.slot_rules.profile import WEBDL

    class Rules(SlotRules):
        TRACKER = "FAKE"

        def decide(self, upload: ReleaseProfile, existing: Sequence[ReleaseProfile]) -> SlotDecision | None:
            return self.by_slot(
                upload,
                existing,
                lambda profile: (profile.resolution,),
                "1080p",
                trump=lambda _new, _old: (Verdict.ALLOW, "Better."),
                coexists=lambda _new, old: old.kind == WEBDL,
                capacity=2,
            )

    upload = prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA")
    webrip = prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPB")
    netflix = prof(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")
    assert verdict(Rules(), upload, netflix, webrip) is ALLOW
    assert verdict(Rules(), upload, netflix, prof(f"{T}.1080p.DSNP.WEB-DL.DDP5.1.H.264-NOGRPC"), webrip) is BLOCK


class TestBjShare:
    rules = BjShareSlotRules(Meta(category="MOVIE", original_language="en"))
    upload = replace(prof(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPA", 6), audio_languages=frozenset({"en", "pt"}))

    @staticmethod
    def site(name: str, audio: str = "Dual Áudio", **extra: Any) -> ReleaseProfile:
        return prof(name, 6, bjs_audio=audio, **extra)

    def test_same_stream_is_a_dupe_and_other_versions_are_not(self) -> None:
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is REVIEW
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", "Legendado")) is ALLOW
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRPB")) is ALLOW

    def test_site_resolution_is_used_when_the_name_has_none(self) -> None:
        assert verdict(self.rules, self.upload, self.site(f"{T}.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", res="1080p")) is BLOCK

    def test_internal_release_is_a_dupe_of_a_regular_upload(self) -> None:
        internal = self.site(f"{T}.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", res="1080p", internal=True)
        assert verdict(self.rules, self.upload, internal) is BLOCK

    def test_hdr_only_at_highest_resolution(self) -> None:
        upload = replace(self.upload, codec="H265", hdr=frozenset({"HDR10"}))
        assert verdict(self.rules, upload, self.site(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.H.265-NOGRPB")) is BLOCK

    def test_h265_sdr_blocked_by_h264(self) -> None:
        upload = replace(self.upload, codec="H265")
        assert verdict(self.rules, upload, self.site(f"{T}.1080p.NF.WEB-DL.DDP5.1.H.264-NOGRPB")) is BLOCK

    def test_rarities_and_minimum_resolution(self) -> None:
        webrip = replace(prof(f"{T}.1080p.AMZN.WEBRip.DDP5.1.x264-NOGRPA"), audio_languages=frozenset({"en", "pt"}))
        bluray = self.site(f"{T}.2160p.BluRay.REMUX.HEVC.DTS-HD.MA.5.1-NOGRPB")
        assert verdict(self.rules, webrip, bluray) is BLOCK
        assert verdict(self.rules, webrip) is ALLOW
        hd = replace(self.upload, resolution="720p")
        assert verdict(self.rules, hd, self.site(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB")) is BLOCK
        assert verdict(self.rules, hd, self.site(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPB", "Legendado")) is ALLOW

    def test_different_encodes_need_review(self) -> None:
        upload = replace(prof(f"{T}.1080p.BluRay.DD5.1.x264-NOGRPA"), audio_languages=frozenset({"en", "pt"}))
        assert verdict(self.rules, upload, self.site(f"{T}.1080p.BluRay.DTS.x264-NOGRPB")) is REVIEW
        assert verdict(self.rules, upload, self.site(f"{T}.1080p.BluRay.DTS.x264-NOGRPA")) is BLOCK

    def test_national_titles_ignore_audio_versions(self) -> None:
        rules = BjShareSlotRules(Meta(category="MOVIE", original_language="pt"))
        upload = replace(self.upload, audio_languages=frozenset({"pt"}))
        assert verdict(rules, upload, self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", "Dublado")) is BLOCK

    def test_national_header_matches_any_audio_version(self) -> None:
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", "Nacional")) is BLOCK

    def test_3d_and_2d_do_not_compete(self) -> None:
        assert verdict(self.rules, self.upload, self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB", flags=["3D"])) is ALLOW

    def test_full_discs_count_for_tracker_wide_rules(self) -> None:
        uhd_disc = self.site(f"{T}.2160p.USA.UHD.Blu-ray.HEVC.TrueHD7.1-NOGRPB", type="Full Disc")
        assert verdict(self.rules, replace(self.upload, codec="H265", hdr=frozenset({"HDR10"})), uhd_disc) is BLOCK
        assert verdict(self.rules, replace(self.upload, resolution="720p"), uhd_disc) is BLOCK
        dvd = self.site(f"{T}.NTSC.DVD9.DD5.1-NOGRPB", type="Full Disc", res="480p")
        webrip = replace(prof(f"{T}.480p.AMZN.WEBRip.DDP5.1.x264-NOGRPA"), audio_languages=frozenset({"en", "pt"}))
        assert verdict(self.rules, webrip, dvd) is ALLOW

    def test_ten_bit_hevc_only_at_highest_resolution(self) -> None:
        meta = Meta(category="MOVIE", original_language="en")
        meta.mediainfo = {"media": {"track": [{"@type": "Video", "Format": "HEVC", "BitDepth": "10"}]}}
        upload = replace(self.upload, codec="H265")
        assert verdict(BjShareSlotRules(meta), upload, self.site(f"{T}.2160p.AMZN.WEB-DL.DDP5.1.H.265-NOGRPB")) is BLOCK

    def test_internal_upload_competes_only_with_internal_releases(self) -> None:
        meta = Meta(category="MOVIE", original_language="en")
        meta["BJSHARE_internal_upload"] = True
        rules = BjShareSlotRules(meta)
        external = self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPB")
        internal = self.site(f"{T}.1080p.AMZN.WEB-DL.DDP5.1.H.264-NOGRPC", internal=True)
        assert verdict(rules, self.upload, external) is ALLOW
        assert verdict(rules, self.upload, internal) is BLOCK
