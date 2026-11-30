"""Regression tests for LST-specific upload payloads."""

import asyncio

from src.meta import Meta
from src.trackers.UNIT3D.lst import LST


def test_lst_music_payload_includes_discogs_release_and_master_ids():
    meta = Meta(
        category="MUSIC",
        music_release={"external_ids": {"discogs_release": "https://www.discogs.com/release/12345-example", "discogs_master": "master/67890"}},
    )

    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(meta))

    assert data["release_exists_on_discogs"] == "1"
    assert data["discogs"] == "12345"
    assert data["discogs_master_id"] == "67890"
    assert data["extra_discogs_ids"] == ""
    assert data["extra_discogs_master_ids"] == ""


def test_lst_music_payload_omits_discogs_existence_flag_for_invalid_ids():
    meta = Meta(category="MUSIC", music_release={"external_ids": {"discogs_release": "not-an-id"}})

    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(meta))

    assert "release_exists_on_discogs" not in data


def test_lst_music_name_uses_technical_fields_for_lossless_releases():
    meta = Meta(
        category="MUSIC",
        tag="-FiVE0",
        music_release={
            "fields": {
                "artist": {"value": "Example Artist"},
                "album": {"value": "Sample Album"},
                "release_year": {"value": "2012"},
                "media": {"value": "WEB"},
            },
            "tracks": [{"codec": "FLAC", "bit_depth": 16, "sample_rate": 44100}],
        },
    )

    name = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_name(meta))["name"]

    assert name == "Example Artist - Sample Album 2012 WEB FLAC 16-bit 44.1 kHz-FiVE0"


def test_lst_music_name_ignores_invalid_sample_rate():
    meta = Meta(
        category="MUSIC",
        music_release={
            "fields": {
                "artist": {"value": "Artist"},
                "album": {"value": "Album"},
                "release_year": {"value": "2000"},
                "media": {"value": "CD"},
                "nfo_sample_rate": {"value": "unknown"},
            },
            "tracks": [{"codec": "FLAC", "bit_depth": 16}],
        },
    )

    name = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_name(meta))["name"]

    assert name == "Artist - Album 2000 CD FLAC 16-bit"


def test_lst_audiobook_name_omits_lossy_technical_fields():
    meta = Meta(category="BOOK", audiobook=True, author="Sample Author", title="Invented Audiobook", year=2011, source="WEB", type="M4B", tag="zeno")

    name = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_name(meta))["name"]

    assert name == "Sample Author - Invented Audiobook 2011 WEB M4B-zeno"


def test_lst_ebook_name_includes_edition_type_and_isbn():
    meta = Meta(
        category="BOOK",
        author="Example Author",
        title="Fictional Book",
        edition="Revised Edition",
        year=2008,
        type="PDF",
        ocr=True,
        isbn="978-0123456472",
        tag="-GROUP",
    )

    name = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_name(meta))["name"]

    assert name == "Example Author - Fictional Book Revised Edition 2008 PDF OCR 9780123456472-GROUP"


def _video_meta(**kwargs):
    defaults = {
        "category": "TV",
        "type": "WEBDL",
        "resolution": "1080p",
        "title": "As a Fictional Hero I Rise",
        "season": "S01",
        "episode": "E02",
        "audio": "AAC 2.0",
        "video_codec": "AVC",
        "video_encode": "H.264",
        "tag": "-Group",
    }
    defaults.update(kwargs)
    return Meta(**defaults)


def _dv_mediainfo(profile: str):
    return {"media": {"track": [{"@type": "General"}, {"@type": "Video", "HDR_Format_Profile": profile}]}}


def test_lst_payload_sends_service_as_provider_instead_of_letting_lst_guess_from_title():
    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(_video_meta(service="CR")))

    assert data["provider"] == "CR"
    assert data["dual_audio"] == "0"
    assert "hdr_dv" not in data


def test_lst_payload_omits_provider_without_detected_service():
    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(_video_meta(service="")))

    assert "provider" not in data


def test_lst_payload_marks_dual_audio_from_lst_name():
    meta = _video_meta(audio="Dual-Audio AAC 2.0", audio_languages=["Japanese", "English"], original_language="ja")

    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(meta))

    assert data["dual_audio"] == "1"


def test_lst_payload_skips_lst_only_fields_for_music():
    data = asyncio.run(LST({"DEFAULT": {}, "TRACKERS": {"LST": {}}}).get_additional_data(Meta(category="MUSIC", service="CR")))

    assert not {"provider", "hdr_dv", "dual_audio"} & data.keys()


def test_lst_hdr_dv_mapping():
    from src.trackers.UNIT3D.lst import lst_hdr_dv

    assert lst_hdr_dv(_video_meta(hdr="HDR")) == "HDR10"
    assert lst_hdr_dv(_video_meta(hdr="HDR10+")) == "HDR10+"
    assert lst_hdr_dv(_video_meta(hdr="HLG")) == "HLG"
    assert lst_hdr_dv(_video_meta(hdr="PQ10")) == "PQ10"
    assert lst_hdr_dv(_video_meta(hdr="WCG")) == ""
    assert lst_hdr_dv(_video_meta(hdr="DV HDR", mediainfo=_dv_mediainfo("dvhe.08.06 / SMPTE ST 2086"))) == "DV P8 HDR"
    assert lst_hdr_dv(_video_meta(hdr="DV HDR10+", mediainfo=_dv_mediainfo("dvhe.07.06 / SMPTE ST 2094"))) == "DV P7 HDR10+"
    assert lst_hdr_dv(_video_meta(hdr="DV", mediainfo=_dv_mediainfo("dvhe.05.06"))) == "DV P5"
    assert lst_hdr_dv(_video_meta(hdr="DV HDR10+", mediainfo=_dv_mediainfo("dav1.10.06"))) == "DV P10 HDR10+"
    # Unknown profile, or DV without an HDR10 base layer, is left for LST to decide.
    assert lst_hdr_dv(_video_meta(hdr="DV HDR")) == ""
    assert lst_hdr_dv(_video_meta(hdr="DV", mediainfo=_dv_mediainfo("dvhe.08.06"))) == ""
