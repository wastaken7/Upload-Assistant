import asyncio
from types import SimpleNamespace

import pytest

from src import prep_helpers
from src.mediainfo_name_check import name_mismatches

SDR = {"@type": "Video", "Format": "AVC", "Width": "1920", "Height": "1080"}
DV = {"@type": "Video", "Format": "HEVC", "Width": "3840", "Height": "1608", "HDR_Format": "Dolby Vision / SMPTE ST 2086", "HDR_Format_Compatibility": "HDR10"}


def audio(language: str, **fields: str) -> dict[str, str]:
    return {"@type": "Audio", "Format": "E-AC-3", "Channels": "6", "Language": language, **fields}


DUAL = [audio("pt-BR"), audio("en")]


@pytest.mark.parametrize(
    "name, tracks",
    [
        ("Fictional.Film.2026.1080p.WEB-DL.DDP5.1.H.264.DUAL-Example.mkv", [SDR, *DUAL]),
        ("Fictional.Film.2026.2160p.WEB-DL.DDP5.1.DV.HDR.H.265.DUAL-Example.mkv", [DV, *DUAL]),
        ("Fictional Show S01 1080p BluRay DD+ 5.1 x264-Example", [SDR, audio("ja")]),
        # Cropped and 4:3 frames keep their resolution class.
        ("Fictional.Film.1960.1080p.BluRay.x264-Example.mkv", [{**SDR, "Width": "1440"}, audio("en")]),
        ("Fictional.Film.2026.1080p.BluRay.x264-Example.mkv", [{**SDR, "Height": "800"}, audio("en")]),
        # Words of the title are not claims.
        ("Dual.2022.1080p.WEB-DL.DDP5.1.H.264-Example.mkv", [SDR, audio("en")]),
        ("Fictional.DV.Story.S02E03.1080p.WEB-DL.DDP5.1.H.264-Example.mkv", [SDR, audio("en")]),
        ("Fictional.Show.S01E01.Dual.1080p.WEB-DL.DDP5.1.H.264-Example.mkv", [SDR, audio("en")]),
        ("Fictional.Show.2026.S01E01.HDR.1080p.WEB-DL.DDP5.1.H.264-Example.mkv", [SDR, audio("en")]),
        # Nor is the release group.
        ("Fictional.Film.2026.1080p.WEB-DL.DDP5.1.H.264-DUAL.mkv", [SDR, audio("en")]),
        ("Fictional.Film.2026.1080p.WEB-DL.DDP5.1.H.264-DUAL", [SDR, audio("en")]),
        # A track without a channel count can be the one the name states.
        ("Fictional.Film.2026.1080p.WEB-DL.DDP.AAC2.0.x264-Example.mkv", [SDR, audio("en"), {"@type": "Audio", "Format": "AAC", "Channels": {}, "Language": "en"}]),
        # A compatibility track can be the one the name states.
        (
            "Fictional.Film.2026.1080p.BluRay.TrueHD7.1.DD5.1.x264-Example.mkv",
            [SDR, audio("en", Format="MLP FBA", Channels="8"), audio("en", Format="AC-3", Title="Compatibility Track")],
        ),
        ("Fictional.Film.2026.1080p.WEB-DL.DDP.H.264-Example.mkv", [SDR, audio("en")]),
        ("Fictional.Film.2026.1080p.WEB-DL.DDP.AAC2.0.x264-Example.mkv", [SDR, audio("en"), audio("en", Format="AAC", Channels="2")]),
        # A track without a measured format disproves nothing.
        ("Fictional.Film.2026.1080p.WEB-DL.Opus.x264-Example.mkv", [SDR, {**audio("en"), "Format": {}}]),
        # Regional variants are different audio tracks, and a missing language proves nothing.
        ("Fictional.Film.2026.1080p.WEB-DL.DUAL-Example.mkv", [SDR, audio("pt-BR"), audio("pt-PT")]),
        ("Fictional.Film.2026.1080p.WEB-DL.DUAL-Example.mkv", [SDR, audio("pt"), audio("")]),
        # HDR known only by its transfer function.
        (
            "Fictional.Film.2026.2160p.WEB-DL.HDR.H.265-Example.mkv",
            [{"@type": "Video", "Format": "HEVC", "Width": "3840", "Height": "2160", "transfer_characteristics": "PQ"}, audio("en")],
        ),
        ("Fictional.Film.mkv", [SDR]),
        ("Fictional.Film.2026.1080p.WEB-DL.DDP5.1.H.264.DUAL-Example.mkv", []),
    ],
)
def test_names_that_match_are_silent(name, tracks) -> None:
    assert name_mismatches(name, tracks) == []  # noqa: S101


@pytest.mark.parametrize(
    "name, tracks, expected",
    [
        ("DUAL-Example.mkv", [SDR, audio("pt"), audio("pt")], "name says DUAL, audio is only in: pt"),
        ("DUAL-Example.mkv", [SDR, audio("pt"), audio("en", Title="Director's Commentary")], "name says DUAL, audio is only in: pt"),
        ("MULTi-Example.mkv", [SDR, audio("en")], "name says MULTi, audio is only in: en"),
        ("H.265-Example.mkv", [SDR, audio("en")], "name says H.265, video is AVC"),
        ("DV-Example.mkv", [SDR, audio("en")], "name says DV, video has no Dolby Vision"),
        ("HDR10+-Example.mkv", [SDR, audio("en")], "name says HDR10+, video is SDR"),
        ("DDP2.0-Example.mkv", [SDR, audio("en")], "name says DDP2.0, audio is E-AC-3 6ch"),
        ("DDP.AAC2.0-Example.mkv", [SDR, audio("en")], "name says AAC2.0, audio is E-AC-3 6ch"),
        ("Opus-Example.mkv", [SDR, audio("en")], "name says Opus, audio is E-AC-3 6ch"),
        ("DUAL-Example.mkv", [SDR, audio("pt"), audio("en", Title="Compatibility Track")], "name says DUAL, audio is only in: pt"),
        ("DDP5.1.Atmos-Example.mkv", [SDR, audio("en")], "name says Atmos, no audio track has it"),
    ],
)
def test_disproved_claims_are_reported(name, tracks, expected) -> None:
    assert name_mismatches(f"Fictional.Film.2026.1080p.WEB-DL.{name}", tracks) == [expected]  # noqa: S101


def test_resolution_claim_is_compared_with_the_frame() -> None:
    assert name_mismatches("Fictional.Film.2026.2160p.WEB-DL-Example.mkv", [SDR, audio("en")]) == ["name says 2160p, video is 1920x1080"]  # noqa: S101


def validate(monkeypatch, *, enabled=True, unattended=True, answer=False, category="MOVIE") -> list[str]:
    asked: list[str] = []

    async def no_conformance_error(_meta) -> bool:
        return False

    async def ask(_function, question, **_kwargs) -> bool:
        asked.append(question)
        return answer

    monkeypatch.setattr(prep_helpers, "get_conformance_error", no_conformance_error)
    monkeypatch.setattr(prep_helpers, "prompt_in_thread", ask)
    monkeypatch.setattr(prep_helpers, "validate_mediainfo", lambda _meta: True)
    meta = SimpleNamespace(
        path="/media/Fictional.Film.2026.2160p.WEB-DL-Example.mkv",
        mediainfo={"media": {"track": [SDR, audio("en")]}},
        is_disc="",
        category=category,
        has_languages=None,
        unattended=unattended,
        unattended_confirm=False,
    )
    asyncio.run(prep_helpers.validate_media(SimpleNamespace(config={"DEFAULT": {"check_name_against_mediainfo": enabled}}), meta))
    return asked


def test_unattended_upload_only_warns(monkeypatch) -> None:
    assert validate(monkeypatch) == []  # noqa: S101


def test_attended_upload_asks(monkeypatch) -> None:
    assert len(validate(monkeypatch, unattended=False, answer=True)) == 1  # noqa: S101
    with pytest.raises(Exception, match="does not match MediaInfo"):
        validate(monkeypatch, unattended=False, answer=False)


@pytest.mark.parametrize("category, questions", [("", 1), ("tv", 1), ("MUSIC", 0)])
def test_category_may_not_be_known_yet(monkeypatch, category, questions) -> None:
    assert len(validate(monkeypatch, unattended=False, answer=True, category=category)) == questions  # noqa: S101


def test_check_can_be_turned_off(monkeypatch) -> None:
    assert validate(monkeypatch, enabled=False, unattended=False) == []  # noqa: S101
