# ruff: noqa: S101

from __future__ import annotations

from src import mediainfo
from src.mediainfo import MediaInfoTrack


def test_mediainfo_track_caches_snake_case_lookup(monkeypatch):
    calls = 0
    real_snake_case = mediainfo._snake_case

    def counting_snake_case(name: str) -> str:
        nonlocal calls
        calls += 1
        return real_snake_case(name)

    monkeypatch.setattr(mediainfo, "_snake_case", counting_snake_case)
    track = MediaInfoTrack(
        {
            "@type": "Video",
            "BitRate": "10000000",
            "OverallBitRate": "10500000",
            "Duration": "120.5",
            "Format": "AVC",
        }
    )

    assert track.bit_rate == "10000000"
    assert calls == 5

    # Subsequent lookups and to_data() reuse the cached dictionary without calling _snake_case again.
    assert track.overall_bit_rate == "10500000"
    assert track.duration == 120500.0
    assert track.format == "AVC"
    assert track.nonexistent_field is None
    data = track.to_data()
    assert data["bit_rate"] == "10000000"
    assert calls == 5

    # Mutating to_data() must not corrupt the track's cached lookup.
    data["format"] = "MUTATED"
    assert track.format == "AVC"
