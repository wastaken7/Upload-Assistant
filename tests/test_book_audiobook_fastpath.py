# ruff: noqa: S101

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.book_prep import get_audiobook_audio_stats, get_audiobook_bitrate, get_audiobook_duration
from src.mediainfo import MediaInfo, MediaInfoResult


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
