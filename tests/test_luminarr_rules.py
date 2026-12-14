# ruff: noqa: S101
"""Luminarr encode rules and banned groups. Titles are fictional."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from src.meta import Meta
from src.trackers.UNIT3D.luminarr import Luminarr
from src.trackersetup import TrackerSetup

CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"LUMINARR": {"api_key": "x"}}}


def encode(codec: str, resolution: str, library: str, *, settings: str = "rc=crf", **extra: Any) -> Meta:
    meta = Meta()
    track = {"@type": "Video", "Format": codec, "Encoded_Library_Name": library, "Encoded_Library_Settings": settings}
    values: dict[str, Any] = {
        "type": "ENCODE",
        "is_disc": "",
        "container": "mkv",
        "valid_mi_settings": True,
        "video_codec": codec,
        "resolution": resolution,
        "mediainfo": {"media": {"track": [{"@type": "General"}, track]}},
        **extra,
    }
    for key, value in values.items():
        setattr(meta, key, value)
    return meta


@pytest.mark.parametrize(
    ("meta", "allowed"),
    [
        (encode("AVC", "1080p", "x264"), True),
        (encode("HEVC", "1080p", "x265"), False),
        (encode("HEVC", "1080p", "x265", uhd="UHD"), False),
        (encode("HEVC", "1080p", "x265", genres=["Animation"]), True),
        (encode("HEVC", "1080p", "x265", hdr="HDR", uhd="UHD"), True),
        (encode("AVC", "1080p", "x264", hdr="HDR"), False),
        (encode("AVC", "1080p", "x264", hdr="HDR", uhd="UHD"), False),
        (encode("HEVC", "720p", "x265", genres=["Animation"]), False),
        (encode("HEVC", "1440p", "x265"), True),
        (encode("HEVC", "2160p", "x265", uhd="UHD"), True),
        (encode("AV1", "2160p", "SVT-AV1 v2.0"), True),
        (encode("AV1", "2160p", "SVT-AV1-PSY v2.3.0"), True),
        (encode("AV1", "2160p", "Lavc61.19.100 libsvtav1"), True),
        (encode("AV1", "2160p", "libaom"), False),
        (encode("HEVC", "2160p", "Lavc61.19.100 libx265"), True),
        (encode("HEVC", "2160p", "Lavc61.19.100 hevc_nvenc"), False),
        (encode("HEVC", "2160p", "", type="WEBRIP"), False),
        (encode("AVC", "1080p", "Lavc61.19.100 h264_nvenc"), False),
        (encode("AVC", "1080p", "x264", settings="rc=abr"), False),
        (encode("HEVC", "1080p", "x265", type="WEBRIP"), False),
        (encode("AVC", "1080p", "x264", type="WEBRIP"), True),
        (encode("HEVC", "1080p", "", type="WEBDL"), True),
        (encode("MPEG-2", "1080p", "", type="REMUX"), True),
    ],
)
def test_encode_rules(meta: Meta, allowed: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = Luminarr(CONFIG)

    async def passes(*_args: Any, **_kwargs: Any) -> bool:
        return True

    monkeypatch.setattr(tracker.common, "check_language_requirements", passes)
    monkeypatch.setattr(tracker.common, "check_adult_media_allowed", passes)
    assert asyncio.run(tracker.get_additional_checks(meta)) is allowed


@pytest.mark.parametrize("synced", [True, False])
@pytest.mark.parametrize(
    ("group", "banned"),
    [("PTNK", True), ("RARBG", True), ("aXXo", True), ("VIDEOHOLE", True), ("YTS", True), ("evo", True), ("FICTIONAL", False)],
)
def test_banned_groups(group: str, banned: bool, synced: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = TrackerSetup(CONFIG)

    async def sync(file_path: str | Path) -> None:
        if synced:
            Path(file_path).parent.mkdir(parents=True)
            Path(file_path).write_text(json.dumps({"banned_groups": "RARBG", "raw_data": [{"name": "RARBG"}]}), encoding="utf-8")

    monkeypatch.setattr(setup, "sync_trash_groups", sync)
    meta = Meta()
    meta.base_dir = str(tmp_path)
    meta.tag = f"-{group}"
    meta.unattended = True
    meta.unattended_confirm = False
    assert asyncio.run(setup.check_banned_group("LUMINARR", list(Luminarr.banned_groups), meta)) is banned
