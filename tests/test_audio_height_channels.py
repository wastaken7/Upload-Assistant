import asyncio

import pytest

from src.audio import AudioManager, determine_channel_count
from src.meta import Meta

LAYOUT_714 = "C L R LFE Ls Rs Lb Rb Tfl Tfr Tbl Tbr"
LAYOUT_512 = "L R C LFE Ls Rs Tfl Tfr"


@pytest.mark.parametrize(
    ("channels", "layout", "additional", "audio_format", "expected"),
    [
        ("12", LAYOUT_714, "XLL X", "DTS", "7.1"),
        ("12", LAYOUT_714, "", "MLP FBA 16-ch", "7.1"),
        ("8", LAYOUT_512, "JOC", "E-AC-3", "5.1"),
        ("10", "L R C Ls Rs Lb Rb Tfl Tfr", "XLL X", "DTS", "7.0"),
    ],
)
def test_immersive_channel_count_leaves_out_height_channels(channels: str, layout: str, additional: str, audio_format: str, expected: str) -> None:
    assert determine_channel_count(channels, layout, additional, audio_format) == expected  # noqa: S101


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        (
            {"Format": "DTS", "Format_Commercial_IfAny": "DTS-HD Master Audio", "Format_AdditionalFeatures": "XLL X", "Channels": "12", "ChannelLayout": LAYOUT_714},
            "DTS:X 7.1",
        ),
        (
            {
                "Format": "MLP FBA",
                "Format_Commercial_IfAny": "Dolby TrueHD with Dolby Atmos",
                "Format_AdditionalFeatures": "16-ch",
                "Channels": "12",
                "ChannelLayout": LAYOUT_714,
            },
            "TrueHD 7.1 Atmos",
        ),
        (
            {
                "Format": "E-AC-3",
                "Format_Commercial_IfAny": "Dolby Digital Plus with Dolby Atmos",
                "Format_AdditionalFeatures": "JOC",
                "Channels": "8",
                "ChannelLayout": LAYOUT_512,
            },
            "DD+ 5.1 Atmos",
        ),
    ],
)
def test_audio_name_has_no_height_channels(track: dict[str, str], expected: str) -> None:
    mediainfo = {"media": {"track": [{"@type": "Audio", "Language": "en", **track}]}}
    meta = Meta(mediainfo=mediainfo, original_language="en")

    audio, channels, _ = asyncio.run(AudioManager({}).get_audio_v2(mediainfo, meta, None))

    assert audio.split() == expected.split()  # noqa: S101
    assert channels == expected.split()[1]  # noqa: S101
