# ruff: noqa: S101

import asyncio

import pytest

from src.get_desc import DescriptionBuilder
from src.meta import Meta


def _languages_only(tracker: str, language: str) -> str:
    async def run() -> str:
        builder = DescriptionBuilder(tracker, {"DEFAULT": {}, "TRACKERS": {tracker: {}}}, language=language)
        meta = Meta({"language_checked": True, "subtitle_languages": ["Portuguese"], "write_hc_languages": True})
        disabled = dict.fromkeys(
            (
                "audio_spectrogram",
                "bluray",
                "book",
                "custom_header",
                "custom_signature",
                "description",
                "disc_bdinfo",
                "game",
                "logo",
                "mediainfo",
                "menu_screenshots",
                "nfo",
                "screenshots",
                "tonemapped_header",
                "tv_info",
                "ua_signature",
                "user_description",
                "music",
                "xxx",
                "dynamic_hdr_plot",
                "main_screenshots",
            ),
            False,
        )
        return await builder.general_description_generator(meta, **disabled)

    return asyncio.run(run())


def test_hardcoded_subtitle_line_uses_note_on_unit3d() -> None:
    description = _languages_only("CAPYBARABR", "pt-BR")

    assert "[note]Legenda Queimada (HC): Portuguese[/note]" in description


@pytest.mark.parametrize("tracker", ["BJSHARE", "HDBITS"])
def test_hardcoded_subtitle_line_keeps_note_out_of_other_frameworks(tracker: str) -> None:
    description = _languages_only(tracker, "en")

    assert "Hardcoded Subtitle Language: Portuguese" in description
    assert "[note]" not in description
