# ruff: noqa: S101

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import book_prep
from src.book_prep import get_audiobook_audio_stats, get_audiobook_bitrate, get_audiobook_duration
from src.mediainfo import MediaInfo, MediaInfoResult
from src.meta import Meta


@pytest.mark.asyncio
async def test_audiobook_mutagen_fastpath_skips_mediainfo(monkeypatch, tmp_path):
    files = []
    for index in range(6):
        path = tmp_path / f"chapter_{index + 1:02d}.mp3"
        path.write_bytes(b"fake mp3")
        files.append(str(path))

    def fake_mutagen_file(path):
        assert path in files
        return SimpleNamespace(info=SimpleNamespace(length=600.0, bitrate=128000))

    def fail_mediainfo(*_args, **_kwargs):
        pytest.fail("MediaInfo.parse should not be called when mutagen succeeds")

    import mutagen

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(MediaInfo, "parse", staticmethod(fail_mediainfo))

    total_seconds, formatted, avg_bitrate = await get_audiobook_audio_stats(files)
    assert total_seconds == 3600.0
    assert formatted == "01h 00m 00s"
    assert avg_bitrate == 128

    dur_seconds, dur_formatted = await get_audiobook_duration(files)
    assert dur_seconds == 3600.0
    assert dur_formatted == "01h 00m 00s"

    br = await get_audiobook_bitrate(files)
    assert br == 128


@pytest.mark.asyncio
async def test_audiobook_falls_back_to_mediainfo_only_for_unreadable_files(monkeypatch, tmp_path):
    good = tmp_path / "chapter_01.mp3"
    fallback = tmp_path / "chapter_02.aax"
    good.write_bytes(b"fake mp3")
    fallback.write_bytes(b"fake aax")
    mediainfo_calls: list[str] = []

    def fake_mutagen_file(path):
        if path == str(good):
            return SimpleNamespace(info=SimpleNamespace(length=120.0, bitrate=64000))
        return None

    def fake_mediainfo_parse(path, **_kwargs):
        mediainfo_calls.append(str(path))
        return MediaInfoResult(
            {
                "media": {
                    "track": [
                        {"@type": "General", "Duration": "180.0", "OverallBitRate": "128000"},
                        {"@type": "Audio", "BitRate": "128000"},
                    ]
                }
            }
        )

    import mutagen

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(MediaInfo, "parse", staticmethod(fake_mediainfo_parse))

    total_seconds, formatted, avg_bitrate = await get_audiobook_audio_stats([str(good), str(fallback)])

    assert total_seconds == 300.0
    assert formatted == "05m 00s"
    assert avg_bitrate == 96
    assert mediainfo_calls == [str(fallback)]


@pytest.mark.asyncio
async def test_audiobook_aac_ignores_mutagen_duration_estimate_and_falls_back_to_mediainfo(monkeypatch, tmp_path):
    from mutagen.aac import AACInfo

    aac_file = tmp_path / "chapter_01.aac"
    aac_file.write_bytes(b"fake aac")
    misnamed_aac = tmp_path / "chapter_02.m4a"
    misnamed_aac.write_bytes(b"fake raw adts")
    mediainfo_calls: list[str] = []

    def fake_mutagen_file(path):
        if path == str(misnamed_aac):
            info = object.__new__(AACInfo)
            info.length = 777.0
            info.bitrate = 96000
            return SimpleNamespace(info=info)
        return SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=128000))

    def fake_mediainfo_with_duration(path, **_kwargs):
        mediainfo_calls.append(str(path))
        return MediaInfoResult({"media": {"track": [{"@type": "General", "Duration": "240.0"}]}})

    import mutagen

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(MediaInfo, "parse", staticmethod(fake_mediainfo_with_duration))

    dur_seconds, dur_formatted = await get_audiobook_duration([str(aac_file), str(misnamed_aac)])
    assert dur_seconds == 480.0
    assert dur_formatted == "08m 00s"
    assert sorted(mediainfo_calls) == sorted([str(aac_file), str(misnamed_aac)])

    mediainfo_calls.clear()
    total_seconds, formatted, avg_bitrate = await get_audiobook_audio_stats([str(aac_file), str(misnamed_aac)])
    assert total_seconds == 480.0
    assert formatted == "08m 00s"
    assert avg_bitrate == 112
    assert sorted(mediainfo_calls) == sorted([str(aac_file), str(misnamed_aac)])

    # When MediaInfo also has no duration for raw .aac, duration stays 0.0 instead of Mutagen's guess.
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(lambda _path, **_kwargs: MediaInfoResult({"media": {"track": [{"@type": "General"}]}})),
    )
    dur_seconds, dur_formatted = await get_audiobook_duration([str(aac_file)])
    assert dur_seconds == 0.0
    assert dur_formatted == "00m 00s"


@pytest.mark.asyncio
async def test_audiobook_aac_prep_falls_back_to_audible_runtime_when_mediainfo_has_no_duration(monkeypatch, tmp_path):
    aac_file = tmp_path / "chapter_01.aac"
    aac_file.write_bytes(b"fake aac")

    import mutagen

    monkeypatch.setattr(mutagen, "File", lambda _path: SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=128000)))
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(lambda _path, **_kwargs: MediaInfoResult({"media": {"track": [{"@type": "General"}]}})),
    )
    monkeypatch.setattr(
        book_prep,
        "fetch_audible_metadata",
        AsyncMock(return_value={"title": "Sample Audiobook", "runtime_minutes": 83}),
    )

    meta = Meta(
        audiobook=True,
        asin="B0TEST1234",
        edit=True,
        filelist=[str(aac_file)],
    )
    await book_prep.gather_book_prep(meta, str(aac_file), str(tmp_path), {"DEFAULT": {"audible_domain": "audible.com"}})

    assert meta.audiobook_duration == 83 * 60.0
    assert meta.audiobook_duration_formatted == "01h 23m 00s"
    assert meta.audiobook_bitrate == 128


@pytest.mark.asyncio
async def test_audiobook_mixed_partial_duration_prefers_audible_runtime_and_falls_back_to_partial(monkeypatch, tmp_path):
    m4b_file = tmp_path / "chapter_01.m4b"
    aac_file = tmp_path / "chapter_02.aac"
    m4b_file.write_bytes(b"fake m4b")
    aac_file.write_bytes(b"fake aac")

    import mutagen

    def fake_mutagen_file(path):
        if path == str(m4b_file):
            return SimpleNamespace(info=SimpleNamespace(length=600.0, bitrate=128000))
        return SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=128000))

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(lambda _path, **_kwargs: MediaInfoResult({"media": {"track": [{"@type": "General"}, {"@type": "Audio", "BitRate": "128000"}]}})),
    )
    monkeypatch.setattr(
        book_prep,
        "fetch_audible_metadata",
        AsyncMock(return_value={"title": "Mixed Audiobook", "runtime_minutes": 83}),
    )

    meta = Meta(
        audiobook=True,
        asin="B0TEST1234",
        edit=True,
        filelist=[str(m4b_file), str(aac_file)],
    )
    await book_prep.gather_book_prep(meta, str(m4b_file), str(tmp_path), {"DEFAULT": {"audible_domain": "audible.com"}})

    assert meta.audiobook_duration == 83 * 60.0
    assert meta.audiobook_duration_formatted == "01h 23m 00s"

    # When Audible has no runtime_minutes, keep the partial local sum (10 min).
    monkeypatch.setattr(
        book_prep,
        "fetch_audible_metadata",
        AsyncMock(return_value={"title": "Mixed Audiobook"}),
    )
    meta_no_runtime = Meta(
        audiobook=True,
        asin="B0TEST1234",
        edit=True,
        filelist=[str(m4b_file), str(aac_file)],
    )
    await book_prep.gather_book_prep(meta_no_runtime, str(m4b_file), str(tmp_path), {"DEFAULT": {"audible_domain": "audible.com"}})

    assert meta_no_runtime.audiobook_duration == 600.0
    assert meta_no_runtime.audiobook_duration_formatted == "10m 00s"


@pytest.mark.asyncio
async def test_audiobook_raw_aac_prefers_mediainfo_bitrate_with_mutagen_fallback(monkeypatch, tmp_path):
    from mutagen.aac import AACInfo

    aac_file = tmp_path / "chapter_01.aac"
    aac_file.write_bytes(b"fake aac")
    misnamed_aac = tmp_path / "chapter_02.m4a"
    misnamed_aac.write_bytes(b"fake raw adts")

    def fake_mutagen_file(path):
        if path == str(misnamed_aac):
            info = object.__new__(AACInfo)
            info.length = 777.0
            info.bitrate = 1000
            return SimpleNamespace(info=info)
        return SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=1000))

    import mutagen

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(
            lambda _path, **_kwargs: MediaInfoResult(
                {
                    "media": {
                        "track": [
                            {"@type": "General", "Duration": "240.0", "OverallBitRate": "145000"},
                            {"@type": "Audio", "BitRate": "145000"},
                        ]
                    }
                }
            )
        ),
    )

    assert await get_audiobook_bitrate([str(aac_file)]) == 145
    assert await get_audiobook_bitrate([str(misnamed_aac)]) == 145
    assert await get_audiobook_audio_stats([str(aac_file)]) == (240.0, "04m 00s", 145)
    assert await get_audiobook_audio_stats([str(misnamed_aac)]) == (240.0, "04m 00s", 145)

    # Fall back to mutagen's bitrate estimate when MediaInfo returns no bitrate.
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(lambda _path, **_kwargs: MediaInfoResult({"media": {"track": [{"@type": "General", "Duration": "240.0"}]}})),
    )

    assert await get_audiobook_bitrate([str(aac_file)]) == 1
    assert await get_audiobook_bitrate([str(misnamed_aac)]) == 1
    assert await get_audiobook_audio_stats([str(aac_file)]) == (240.0, "04m 00s", 1)
    assert await get_audiobook_audio_stats([str(misnamed_aac)]) == (240.0, "04m 00s", 1)


@pytest.mark.asyncio
async def test_audiobook_raw_aac_unreadable_mediainfo_duration_still_reads_mediainfo_bitrate(monkeypatch, tmp_path):
    aac_file = tmp_path / "chapter_01.aac"
    aac_file.write_bytes(b"fake aac")

    import mutagen

    monkeypatch.setattr(mutagen, "File", lambda _path: SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=48000)))
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(
            lambda _path, **_kwargs: MediaInfoResult(
                {
                    "media": {
                        "track": [
                            {"@type": "General", "Duration": "unreadable"},
                            {"@type": "Audio", "BitRate": "145000"},
                        ]
                    }
                }
            )
        ),
    )

    assert await get_audiobook_bitrate([str(aac_file)]) == 145
    assert await get_audiobook_audio_stats([str(aac_file)]) == (0.0, "00m 00s", 145)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_bitrate",
    ["-145000", -145000, "-145000 bps", "\u2212145000", "\u2212145000 bps", "\u2212145 kb/s", "0", 0, "nan", "inf", "-inf", 10**309],
)
async def test_audiobook_rejects_negative_and_non_finite_mediainfo_bitrates(monkeypatch, tmp_path, bad_bitrate):
    aax_file = tmp_path / "chapter_01.aax"
    aax_file.write_bytes(b"fake aax")
    aac_file = tmp_path / "chapter_02.aac"
    aac_file.write_bytes(b"fake aac")

    import mutagen

    def fake_mutagen_file(path):
        if path == str(aac_file):
            return SimpleNamespace(info=SimpleNamespace(length=999.0, bitrate=48000))
        return None

    monkeypatch.setattr(mutagen, "File", fake_mutagen_file)
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(
            lambda _path, **_kwargs: MediaInfoResult(
                {
                    "media": {
                        "track": [
                            {"@type": "General", "Duration": "240.0", "OverallBitRate": bad_bitrate},
                            {"@type": "Audio", "BitRate": bad_bitrate},
                        ]
                    }
                }
            )
        ),
    )

    # Without a mutagen bitrate, invalid MediaInfo bitrates yield None.
    assert await get_audiobook_bitrate([str(aax_file)]) is None
    assert await get_audiobook_audio_stats([str(aax_file)]) == (240.0, "04m 00s", None)

    # Raw .aac falls back cleanly to mutagen's bitrate when MediaInfo's bitrate is invalid.
    assert await get_audiobook_bitrate([str(aac_file)]) == 48
    assert await get_audiobook_audio_stats([str(aac_file)]) == (240.0, "04m 00s", 48)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_bitrate", "expected_kbps"),
    [
        ("145000", 145),
        ("+145000", 145),
        ("145000 bps", 145),
        ("145 000", 145),
        ("145 kb/s", 145),
        ("145.5 kb/s", 146),
        ("145 kbps", 145),
    ],
)
async def test_audiobook_parses_valid_mediainfo_bitrate_formats(monkeypatch, tmp_path, raw_bitrate, expected_kbps):
    aax_file = tmp_path / "chapter_01.aax"
    aax_file.write_bytes(b"fake aax")

    import mutagen

    monkeypatch.setattr(mutagen, "File", lambda _path: None)
    monkeypatch.setattr(
        MediaInfo,
        "parse",
        staticmethod(
            lambda _path, **_kwargs: MediaInfoResult(
                {
                    "media": {
                        "track": [
                            {"@type": "General", "Duration": "240.0"},
                            {"@type": "Audio", "BitRate": raw_bitrate},
                        ]
                    }
                }
            )
        ),
    )

    assert await get_audiobook_bitrate([str(aax_file)]) == expected_kbps
    assert await get_audiobook_audio_stats([str(aax_file)]) == (240.0, "04m 00s", expected_kbps)
