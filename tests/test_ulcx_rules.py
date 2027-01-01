# ruff: noqa: S101
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from torf import Torrent

from src.exceptions import TrackerRuleError
from src.meta import Meta
from src.prep_helpers import check_pre_release
from src.trackers.UNIT3D.ulcx import ULCX, _description_note, has_staff_approval


def make_ulcx_meta(**kwargs) -> Meta:
    default_kwargs = {
        "category": "MOVIE",
        "title": "Test Movie",
        "tmdb_id": 12345,
        "tmdb": 12345,
        "type": "WEBDL",
        "resolution": "1080p",
        "video_height": 1080,
        "video_codec": "H.264",
        "container": "mkv",
        "source": "WEB",
        "is_disc": "",
        "language": "en",
        "original_language": "en",
        "language_checked": True,
        "audio_languages": ["English"],
        "unattended": True,
        "valid_mi_settings": True,
        "image_list": ["http://img1.png", "http://img2.png", "http://img3.png"],
        "keywords": [],
        "genres": [],
        "filelist": ["Test.Movie.1080p.WEB-DL.H.264.mkv"],
        "mediainfo": {"media": {"track": [{"@type": "Audio", "Format": "AAC", "Channels": "2", "Language": "en"}]}},
    }
    default_kwargs.update(kwargs)
    meta = Meta()
    for key, value in default_kwargs.items():
        setattr(meta, key, value)
    if "pre_release" not in kwargs:
        meta.pre_release = check_pre_release(meta)
    return meta


def make_ulcx() -> ULCX:
    config = {
        "TRACKERS": {
            "ULCX": {
                "api_key": "fake_key",
                "announce_url": "https://upload.cx/announce/123",
            }
        }
    }
    return ULCX(config)


@pytest.mark.asyncio
async def test_ulcx_valid_upload():
    tracker = make_ulcx()
    meta = make_ulcx_meta()
    assert await tracker.get_additional_checks(meta) is True


@pytest.mark.asyncio
async def test_ulcx_forbidden_content():
    tracker = make_ulcx()

    # Adult content
    meta_adult = make_ulcx_meta(adult_media=True)
    with pytest.raises(TrackerRuleError, match=r"2\.7"):
        await tracker.get_additional_checks(meta_adult)

    # CAM / DCP / Pre-release
    meta_cam = make_ulcx_meta(type="CAM")
    with pytest.raises(TrackerRuleError, match="pre-release"):
        await tracker.get_additional_checks(meta_cam)

    meta_dcp = make_ulcx_meta(type="DCP")
    with pytest.raises(TrackerRuleError, match="pre-release"):
        await tracker.get_additional_checks(meta_dcp)

    meta_screener = make_ulcx_meta(type="SCREENER")
    with pytest.raises(TrackerRuleError, match="pre-release"):
        await tracker.get_additional_checks(meta_screener)


@pytest.mark.asyncio
async def test_ulcx_file_and_folder_structure():
    tracker = make_ulcx()

    # Non-mkv container for WEBDL
    meta_mp4 = make_ulcx_meta(container="mp4")
    with pytest.raises(TrackerRuleError, match=r"\.mkv"):
        await tracker.get_additional_checks(meta_mp4)

    # HDTV allowed container (.ts or .mkv)
    meta_hdtv_ts = make_ulcx_meta(type="HDTV", container="ts")
    assert await tracker.get_additional_checks(meta_hdtv_ts) is True

    # DVD disc missing VIDEO_TS
    meta_dvd = make_ulcx_meta(is_disc="DVD", filelist=["other_folder/file.vob"])
    with pytest.raises(TrackerRuleError, match="VIDEO_TS"):
        await tracker.get_additional_checks(meta_dvd)


@pytest.mark.asyncio
async def test_ulcx_dvdrip_rejection():
    tracker = make_ulcx()
    meta_dvdrip = make_ulcx_meta(type="DVDRip")
    with pytest.raises(TrackerRuleError, match="DVDRIP"):
        await tracker.get_additional_checks(meta_dvdrip)


@pytest.mark.asyncio
async def test_ulcx_encode_rules():
    tracker = make_ulcx()

    # SD encode (height < 720 or width < 1280) rejected
    meta_sd = make_ulcx_meta(type="ENCODE", resolution="480p", video_height=480)
    with pytest.raises(TrackerRuleError, match="Standard-definition"):
        await tracker.get_additional_checks(meta_sd)

    meta_sd_width = make_ulcx_meta(type="ENCODE", resolution="720p", video_height=720, video_width=960)
    with pytest.raises(TrackerRuleError, match="Standard-definition"):
        await tracker.get_additional_checks(meta_sd_width)

    meta_720p_valid = make_ulcx_meta(type="ENCODE", resolution="720p", video_height=720, video_width=1280)
    assert await tracker.get_additional_checks(meta_720p_valid) is True

    # Live-action HEVC encode from 1080p source rejected
    meta_hevc_hd = make_ulcx_meta(type="ENCODE", video_codec="HEVC", resolution="1080p", video_height=1080, anime=False)
    with pytest.raises(TrackerRuleError, match="x265"):
        await tracker.get_additional_checks(meta_hevc_hd)

    # Live-action HEVC encode from 2160p source allowed
    meta_hevc_uhd = make_ulcx_meta(type="ENCODE", video_codec="HEVC", resolution="2160p", video_height=2160, uhd="UHD", anime=False)
    assert await tracker.get_additional_checks(meta_hevc_uhd) is True

    # Live-action AV1 encode rejected
    meta_av1_live = make_ulcx_meta(type="ENCODE", video_codec="AV1", anime=False)
    with pytest.raises(TrackerRuleError, match="AV1"):
        await tracker.get_additional_checks(meta_av1_live)

    # Animated AV1 encode allowed
    meta_av1_anime = make_ulcx_meta(type="ENCODE", video_codec="AV1", anime=True)
    assert await tracker.get_additional_checks(meta_av1_anime) is True


@pytest.mark.asyncio
async def test_ulcx_audio_subtitle_mediainfo_rules():
    tracker = make_ulcx()

    # Non-disc LPCM audio rejected
    meta_lpcm = make_ulcx_meta(
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "LPCM", "Channels": "2"},
                ]
            }
        }
    )
    with pytest.raises(TrackerRuleError, match="LPCM"):
        await tracker.get_additional_checks(meta_lpcm)

    # Non-disc FLAC > 2ch rejected
    meta_flac_51 = make_ulcx_meta(
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "FLAC", "Channels": "6"},
                ]
            }
        }
    )
    with pytest.raises(TrackerRuleError, match="FLAC"):
        await tracker.get_additional_checks(meta_flac_51)

    # Remux lossless stereo (DTS-HD MA 2.0) must be FLAC 2.0
    meta_remux_dts_stereo = make_ulcx_meta(
        type="REMUX",
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "DTS", "Format_Profile": "MA / Core", "Channels": "2"},
                ]
            }
        },
    )
    with pytest.raises(TrackerRuleError, match=r"FLAC 2\.0"):
        await tracker.get_additional_checks(meta_remux_dts_stereo)

    # TrueHD without AC3 compatibility track rejected
    meta_truehd_no_ac3 = make_ulcx_meta(
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "TrueHD", "Channels": "6"},
                ]
            }
        }
    )
    with pytest.raises(TrackerRuleError, match="AC3 compatibility"):
        await tracker.get_additional_checks(meta_truehd_no_ac3)

    # Default subtitles on English content rejected
    meta_default_sub_english = make_ulcx_meta(
        personalrelease=True,
        language="en",
        original_language="en",
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "AAC", "Channels": "2"},
                    {"@type": "Text", "Language": "english", "Default": "Yes"},
                ]
            }
        },
    )
    with pytest.raises(TrackerRuleError, match=r"6\.10 and 6\.12"):
        await tracker.get_additional_checks(meta_default_sub_english)

    # The forced flag does not exempt a track from the personal-release default rule.
    meta_default_forced_sub_english = make_ulcx_meta(
        personalrelease=True,
        language="en",
        original_language="en",
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "AAC", "Channels": "2"},
                    {"@type": "Text", "Language": "english", "Default": "Yes", "Forced": "Yes"},
                ]
            }
        },
    )
    with pytest.raises(TrackerRuleError, match=r"6\.10 and 6\.12"):
        await tracker.get_additional_checks(meta_default_forced_sub_english)

    meta_default_forced_sub_english.mediainfo["media"]["track"][1]["Default"] = "No"
    assert await tracker.get_additional_checks(meta_default_forced_sub_english) is True

    # Default subtitles on non-personal English releases are permitted by the SHOULD rule
    meta_default_sub_non_personal = make_ulcx_meta(
        language="en",
        original_language="en",
        mediainfo={
            "media": {
                "track": [
                    {"@type": "Audio", "Format": "AAC", "Channels": "2"},
                    {"@type": "Text", "Language": "english", "Default": "Yes"},
                ]
            }
        },
    )
    assert await tracker.get_additional_checks(meta_default_sub_non_personal) is True


TRUEHD_ATMOS = {
    "@type": "Audio",
    "Format": "MLP FBA",
    "Format_Commercial_IfAny": "Dolby TrueHD with Dolby Atmos",
    "Format_AdditionalFeatures": "16-ch",
    "Channels": "8",
    "Channels_Original": "Object Based",
}
DTS_HD_MA = {"@type": "Audio", "Format": "DTS", "Format_Commercial_IfAny": "DTS-HD Master Audio", "Format_AdditionalFeatures": "XLL", "Channels": "6"}
DTS_X = {
    "@type": "Audio",
    "Format": "DTS",
    "Format_Commercial_IfAny": "DTS-HD Master Audio",
    "Format_AdditionalFeatures": "XLL X",
    "Channels": "8",
    "Channels_Original": "Object Based",
}
DTS_HD_HRA = {"@type": "Audio", "Format": "DTS", "Format_Commercial_IfAny": "DTS-HD High Resolution Audio", "Format_AdditionalFeatures": "XBR", "Channels": "6"}
AC3_CORE = {"@type": "Audio", "Format": "AC-3", "Channels": "6"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tracks", [[TRUEHD_ATMOS, AC3_CORE], [DTS_HD_MA], [DTS_X]], ids=["truehd-atmos", "dts-hd-ma", "dts-x"])
async def test_ulcx_rejects_lossless_multichannel_on_1080p_encode(tracks):
    meta = make_ulcx_meta(type="ENCODE", mediainfo={"media": {"track": tracks}})
    with pytest.raises(TrackerRuleError, match="Lossless multi-channel audio"):
        await make_ulcx().get_additional_checks(meta)


@pytest.mark.asyncio
async def test_ulcx_allows_lossy_dts_on_1080p_and_lossless_on_2160p_encode():
    tracker = make_ulcx()
    meta_hra = make_ulcx_meta(type="ENCODE", mediainfo={"media": {"track": [DTS_HD_HRA]}})
    assert await tracker.get_additional_checks(meta_hra) is True

    meta_uhd = make_ulcx_meta(type="ENCODE", resolution="2160p", video_height=2160, video_width=3840, mediainfo={"media": {"track": [TRUEHD_ATMOS, AC3_CORE]}})
    assert await tracker.get_additional_checks(meta_uhd) is True


@pytest.mark.asyncio
async def test_ulcx_concert_films_may_keep_lossless_multichannel_on_1080p_encode():
    meta = make_ulcx_meta(type="ENCODE", keywords=["concert film"], mediainfo={"media": {"track": [DTS_HD_MA]}})
    assert await make_ulcx().get_additional_checks(meta) is True


DDP_512 = {"@type": "Audio", "Format": "E-AC-3", "Channels": "8", "ChannelLayout": "L R C LFE Ls Rs Tfl Tfr"}
DDP_ATMOS = {"@type": "Audio", "Format": "E-AC-3", "Format_AdditionalFeatures": "JOC", "Channels": "6", "ChannelLayout": "L R C LFE Ls Rs"}


@pytest.mark.asyncio
async def test_ulcx_rejects_ddp_512_only_on_encodes():
    tracker = make_ulcx()
    with pytest.raises(TrackerRuleError, match=r"DD\+ 5\.1\.2"):
        await tracker.get_additional_checks(make_ulcx_meta(type="ENCODE", mediainfo={"media": {"track": [DDP_512]}}))
    original_only: dict[str, object] = {**DDP_512, "ChannelLayout": {}, "ChannelLayout_Original": DDP_512["ChannelLayout"]}
    with pytest.raises(TrackerRuleError, match=r"DD\+ 5\.1\.2"):
        await tracker.get_additional_checks(make_ulcx_meta(type="ENCODE", mediainfo={"media": {"track": [original_only]}}))
    assert await tracker.get_additional_checks(make_ulcx_meta(type="ENCODE", mediainfo={"media": {"track": [DDP_ATMOS]}})) is True
    assert await tracker.get_additional_checks(make_ulcx_meta(type="WEBDL", mediainfo={"media": {"track": [DDP_512]}})) is True


@pytest.mark.asyncio
async def test_ulcx_truehd_from_mediainfo_needs_ac3_track():
    meta = make_ulcx_meta(type="ENCODE", resolution="2160p", video_height=2160, video_width=3840, mediainfo={"media": {"track": [TRUEHD_ATMOS]}})
    with pytest.raises(TrackerRuleError, match="AC3 compatibility"):
        await make_ulcx().get_additional_checks(meta)


# Encoder settings as written by FFmpeg's libx264 / libx265; only the rate-control block varies.
X264_HEAD = (
    "cabac=1 / ref=4 / deblock=1:-3:-3 / analyse=0x3:0x133 / me=umh / subme=10 / psy=1 / psy_rd=1.00:0.00 / mixed_ref=1 / me_range=24"
    " / chroma_me=1 / trellis=2 / 8x8dct=1 / cqm=0 / deadzone=21,11 / fast_pskip=0 / chroma_qp_offset=-2 / threads=24 / lookahead_threads=4"
    " / sliced_threads=0 / nr=0 / decimate=0 / interlaced=0 / bluray_compat=0 / constrained_intra=0 / bframes=8 / b_pyramid=2 / b_adapt=2"
    " / b_bias=0 / direct=3 / weightb=1 / open_gop=0 / weightp=2 / keyint=250 / keyint_min=23 / scenecut=40 / intra_refresh=0 / rc_lookahead=40"
)
X264_TAIL = " / qcomp=0.60 / qpmin=0 / qpmax=69 / qpstep=4 / ip_ratio=1.40 / aq=3:0.80"
X264_RC = {
    "crf": " / rc=crf / mbtree=1 / crf=18.0",
    "2pass": " / rc=2pass / mbtree=1 / bitrate=20000 / ratetol=1.0",
    "abr": " / rc=abr / mbtree=1 / bitrate=20000 / ratetol=1.0",
    "cbr": " / rc=cbr / mbtree=1 / bitrate=20000 / ratetol=1.0 / vbv_maxrate=20000 / vbv_bufsize=40000 / nal_hrd=none / filler=0",
}
X265_HEAD = (
    "cpuid=1111039 / frame-threads=4 / numa-pools=24 / wpp / no-pmode / no-pme / no-psnr / no-ssim / log-level=2 / input-csp=1"
    " / input-res=3840x2160 / interlace=0 / total-frames=0 / level-idc=0 / high-tier=1 / uhd-bd=0 / ref=4 / no-allow-non-conformance"
    " / no-repeat-headers / annexb / no-aud / no-eob / no-eos / no-hrd / info / hash=0 / temporal-layers=0 / no-open-gop / min-keyint=23"
    " / keyint=250 / gop-lookahead=0 / bframes=4 / b-adapt=2 / b-pyramid / bframe-bias=0 / rc-lookahead=40 / lookahead-slices=0 / scenecut=40"
)
X265_TAIL = (
    " / ipratio=1.40 / pbratio=1.30 / aq-mode=3 / aq-strength=0.80 / cutree / zone-count=0 / no-strict-cbr / qg-size=32 / no-rc-grain"
    " / qpmax=69 / qpmin=0 / no-const-vbv / sar=1 / overscan=0 / videoformat=5 / range=0 / colorprim=9 / transfer=16 / colormatrix=9"
)
X265_RC = {
    "crf": " / rc=crf / crf=18.0 / qcomp=0.60 / qpstep=4 / stats-write=0 / stats-read=0",
    "2pass": " / rc=abr / bitrate=20000 / qcomp=0.60 / qpstep=4 / stats-write=0 / stats-read=2",
    "abr": " / rc=abr / bitrate=20000 / qcomp=0.60 / qpstep=4 / stats-write=0 / stats-read=0",
    "cbr": " / rc=cbr / bitrate=20000 / qcomp=0.60 / qpstep=4 / stats-write=0 / stats-read=0 / vbv-maxrate=20000 / vbv-bufsize=40000 / vbv-init=0.9",
}
X26X = {
    "x264": ("H.264", "AVC", "x264 - core 164 r3108 31e19f9", X264_HEAD, X264_RC, X264_TAIL),
    "x265": ("HEVC", "HEVC", "x265 - 3.6+1-aa7f602f7:[Linux][GCC 13.2.0][64 bit] 10bit", X265_HEAD, X265_RC, X265_TAIL),
}


def x26x_settings(encoder: str, rc: str) -> str:
    _codec, _fmt, _library, head, modes, tail = X26X[encoder]
    return head + modes[rc] + tail


def make_ulcx_uhd_encode_meta(encoder: str, settings: str | None, library: str | None = None, **kwargs) -> Meta:
    codec, fmt, default_library, *_ = X26X[encoder]
    video = {"@type": "Video", "Format": fmt, "Encoded_Library": default_library if library is None else library, "Encoded_Library_Name": encoder}
    if library is not None:
        video["Encoded_Library_Name"] = {}
    video["Encoded_Library_Settings"] = {} if settings is None else settings
    defaults = {
        "type": "ENCODE",
        "resolution": "2160p",
        "video_height": 2160,
        "video_width": 3840,
        "uhd": "UHD",
        "video_codec": codec,
        "filelist": [f"Test.Movie.2160p.UHD.BluRay.{encoder}-GRP.mkv"],
        "mediainfo": {"media": {"track": [{"@type": "General"}, video, {"@type": "Audio", "Format": "AAC", "Channels": "2", "Language": "en"}]}},
    }
    defaults.update(kwargs)
    return make_ulcx_meta(**defaults)


@pytest.mark.asyncio
@pytest.mark.parametrize("encoder", ["x264", "x265"])
@pytest.mark.parametrize(("rc", "allowed"), [("crf", True), ("2pass", True), ("abr", False), ("cbr", False)], ids=["crf", "multi-pass", "single-pass-abr", "cbr"])
async def test_ulcx_encode_rate_control(encoder: str, rc: str, allowed: bool):
    meta = make_ulcx_uhd_encode_meta(encoder, x26x_settings(encoder, rc))
    if allowed:
        assert await make_ulcx().get_additional_checks(meta) is True
    else:
        with pytest.raises(TrackerRuleError, match="rate control"):
            await make_ulcx().get_additional_checks(meta)


@pytest.mark.asyncio
@pytest.mark.parametrize("encoder", ["x264", "x265"])
async def test_ulcx_encode_rate_control_ignores_stripped_settings(encoder: str):
    meta = make_ulcx_uhd_encode_meta(encoder, None, description="Encode settings: CRF 18")
    assert await make_ulcx().get_additional_checks(meta) is True


@pytest.mark.asyncio
async def test_ulcx_encode_rate_control_x265_abr_without_stats_read_is_not_a_violation():
    settings = x26x_settings("x265", "abr").replace(" / stats-write=0 / stats-read=0", "")
    assert await make_ulcx().get_additional_checks(make_ulcx_uhd_encode_meta("x265", settings)) is True


@pytest.mark.asyncio
async def test_ulcx_encode_rate_control_ignores_other_encoders():
    # Settings that would fail for x264 are ignored when the encoder is not identified as x264/x265.
    meta = make_ulcx_uhd_encode_meta("x264", x26x_settings("x264", "abr"), library="NVIDIA NVENC")
    assert await make_ulcx().get_additional_checks(meta) is True


@pytest.mark.asyncio
async def test_ulcx_encode_rate_control_identifies_encoder_from_library_alone():
    meta = make_ulcx_uhd_encode_meta("x265", x26x_settings("x265", "cbr"), library="x265 - 3.6+1-aa7f602f7:[Linux][GCC 13.2.0][64 bit] 10bit")
    with pytest.raises(TrackerRuleError, match="CBR detected"):
        await make_ulcx().get_additional_checks(meta)


@pytest.mark.asyncio
@pytest.mark.parametrize(("release_type", "allowed"), [("REMUX", True), ("WEBDL", True), ("WEBRIP", False)])
async def test_ulcx_rate_control_rule_applies_to_reencoded_releases(release_type: str, allowed: bool):
    meta = make_ulcx_uhd_encode_meta("x264", x26x_settings("x264", "abr"), type=release_type)
    if allowed:
        assert await make_ulcx().get_additional_checks(meta) is True
    else:
        with pytest.raises(TrackerRuleError, match="single-pass ABR"):
            await make_ulcx().get_additional_checks(meta)


class _PromptHelper:
    def __init__(self) -> None:
        self.prompted = False

    async def prompt_yes_no(self, _message: str, default: bool = False) -> bool:
        del default
        self.prompted = True
        return True


@pytest.mark.asyncio
async def test_ulcx_single_pass_encode_cannot_be_overridden_when_attended(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    from src import trackerstatus

    monkeypatch.setattr(trackerstatus.sys, "stdin", SimpleNamespace(closed=False))
    helper = _PromptHelper()
    tracker = make_ulcx()
    assert not hasattr(tracker, "strict_upload_checks")
    meta = make_ulcx_uhd_encode_meta("x264", x26x_settings("x264", "abr"), unattended=False)

    assert await trackerstatus.TrackerStatusManager({})._run_additional_checks("ULCX", tracker, meta, helper) is False
    assert helper.prompted is False
    assert "single-pass ABR detected" in meta.tracker_status["ULCX"]["status_message"]


@pytest.mark.asyncio
async def test_ulcx_soft_language_check_still_prompts_when_attended(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    from src import trackerstatus

    monkeypatch.setattr(trackerstatus.sys, "stdin", SimpleNamespace(closed=False))
    helper = _PromptHelper()
    tracker = make_ulcx()
    monkeypatch.setattr(tracker.common, "check_language_requirements", AsyncMock(return_value=False))
    meta = make_ulcx_meta(
        language="ja",
        original_language="ja",
        unattended=False,
        mediainfo={"media": {"track": [{"@type": "Audio", "Format": "AAC", "Channels": "2", "Language": "ja"}]}},
    )

    assert await trackerstatus.TrackerStatusManager({})._run_additional_checks("ULCX", tracker, meta, helper) is True
    assert helper.prompted is True


@pytest.mark.asyncio
async def test_ulcx_single_pass_encode_is_skipped_when_unattended(caplog: pytest.LogCaptureFixture):
    from src import trackerstatus

    helper = _PromptHelper()
    meta = make_ulcx_uhd_encode_meta("x265", x26x_settings("x265", "abr"))

    with caplog.at_level("INFO", logger="UploadAssistant"):
        assert await trackerstatus.TrackerStatusManager({})._run_additional_checks("ULCX", make_ulcx(), meta, helper) is False
    assert helper.prompted is False
    assert "single-pass ABR detected" in meta.tracker_status["ULCX"]["status_message"]
    assert "single-pass ABR detected" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("api_list", [None, "empty", [{"name": "NuBz", "reason": "API encode ban"}, {"name": "LocalBan", "reason": "Site-specific ban"}]])
async def test_ulcx_group_scope_with_live_list_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, api_list):
    from src.trackersetup import TrackerSetup

    tracker = make_ulcx()
    setup = TrackerSetup(tracker.config)
    cache = tmp_path / "banned.json"
    if isinstance(api_list, list):
        await setup.write_banned_groups_to_file(cache, api_list)
    monkeypatch.setattr(setup, "get_banned_groups", AsyncMock(return_value=cache if isinstance(api_list, list) else api_list))

    # Built-in encode-only bans remain enforced even when the API list omits them, while REMUX is allowed.
    for group in ("EDGE2020", "NuBz", "Ralphy"):
        with caplog.at_level("INFO", logger="UploadAssistant"):
            assert await setup.check_banned_group("ULCX", tracker.banned_groups, make_ulcx_meta(tag=f"-{group}", type="ENCODE")) is True
        assert await setup.check_banned_group("ULCX", tracker.banned_groups, make_ulcx_meta(tag=f"-{group}", type="REMUX")) is False
    if isinstance(api_list, list):
        assert "API encode ban" in caplog.text
    # Built-in full bans remain enforced alongside API-only additions.
    assert await setup.check_banned_group("ULCX", tracker.banned_groups, make_ulcx_meta(tag="-QxR")) is True
    assert await setup.check_banned_group("ULCX", tracker.banned_groups, make_ulcx_meta(tag="-LocalBan")) is isinstance(api_list, list)


@pytest.mark.asyncio
async def test_ulcx_airing_episode_cutoff_and_staff_exception():
    season = {"season_number": 2, "episodes": [{"episode_number": 6, "episode_type": "finale", "air_date": "2024-11-12"}]}
    meta = make_ulcx_meta(category="TV", season_int=2, season="S02", episode="E01", tmdb_season_data=season)
    tracker = make_ulcx()
    with pytest.raises(TrackerRuleError, match=r"4\.5\.2"):
        await tracker.get_additional_checks(meta)
    meta.description = "ULCX staff approval (4.5.4): Confirmed in ticket 123 for this episode."
    assert await tracker.get_additional_checks(meta) is True
    meta.description = ""
    season["episodes"].append({"episode_number": 7, "episode_type": "standard", "air_date": None})
    assert await tracker.get_additional_checks(meta) is True


def make_torrent(tmp_path: Path, filenames: list[str], *, wrapped: bool = False) -> Torrent:
    root = tmp_path / "payload"
    for filename in filenames:
        file = root / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"payload")
    torrent = Torrent(path=root if wrapped else root / filenames[0])
    torrent.generate()
    return torrent


def screenshots() -> str:
    return "\n".join(f"[url=https://img.example/{i}][img=350]https://img.example/{i}.png[/img][/url]" for i in range(3))


def test_ulcx_final_torrent_rules(tmp_path: Path):
    tracker = make_ulcx()
    data = {"description": screenshots(), "tmdb": "12345"}
    meta = make_ulcx_meta(filelist=["Movie.mkv"])
    torrent = make_torrent(tmp_path / "bare", ["Movie.mkv"])
    assert tracker.validate_upload_payload(meta, data, torrent.dump()) is None
    wrapped = make_torrent(tmp_path / "wrapped", ["Movie.mkv"], wrapped=True)
    assert "single-file" in tracker.validate_upload_payload(meta, data, wrapped.dump())
    archive = make_torrent(tmp_path / "archive", ["Movie.mkv", "Movie.rar"], wrapped=True)
    assert "archive" in tracker.validate_upload_payload(meta, data, archive.dump())
    renamed = make_torrent(tmp_path / "renamed", ["Movie-Edited.mkv"])
    assert "filenames differ" in tracker.validate_upload_payload(meta, data, renamed.dump())


def test_ulcx_av1_comparison_and_personal_encode_log(tmp_path: Path):
    tracker = make_ulcx()
    meta = make_ulcx_meta(type="ENCODE", anime=True, video_codec="AV1", personalrelease=True, filelist=["Movie.mkv"])
    torrent = make_torrent(tmp_path, ["Movie.mkv"])
    data = {"tmdb": "12345", "description": f"{screenshots()}\nSources: Retail disc\nEncode settings: CRF 20"}
    assert "video comparison" in tracker.validate_upload_payload(meta, data, torrent.dump())
    data["description"] += "\n[comparison=Source,Encode]https://img.example/source.png, https://img.example/encode.png[/comparison]"
    assert "encode log" in tracker.validate_upload_payload(meta, data, torrent.dump())
    data["description"] += "\n[spoiler=Encode Log][code]SVT-AV1 CRF 20[/code][/spoiler]"
    assert tracker.validate_upload_payload(meta, data, torrent.dump()) is None


def test_ulcx_multi_disc_requires_retail_set_and_rejects_unrelated_files(tmp_path: Path):
    tracker = make_ulcx()
    meta = make_ulcx_meta(category="TV", tv_pack=True, is_disc="DVD")
    data = {"tmdb": "12345", "description": screenshots()}
    discs = [f"Disc {disc}/VIDEO_TS/{filename}" for disc in (1, 2) for filename in ("VIDEO_TS.IFO", "VTS_01_1.VOB")]
    torrent = make_torrent(tmp_path / "retail", discs, wrapped=True)
    assert "retail set" in tracker.validate_upload_payload(meta, data, torrent.dump())
    data["description"] += "\nRetail set: Original retailer's two-disc set"
    assert tracker.validate_upload_payload(meta, data, torrent.dump()) is None
    with_extras = make_torrent(tmp_path / "extras", [*discs, "proof.png"], wrapped=True)
    assert "outside the VIDEO_TS" in tracker.validate_upload_payload(meta, data, with_extras.dump())


@pytest.mark.asyncio
async def test_ulcx_rejects_final_description_before_http_post(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tracker = make_ulcx()
    meta = make_ulcx_meta(filelist=["Movie.mkv"])
    torrent_path = tmp_path / "release.torrent"
    make_torrent(tmp_path, ["Movie.mkv"]).write(torrent_path)
    monkeypatch.setattr(tracker.common, "get_base_torrent_path", AsyncMock(return_value=torrent_path))
    monkeypatch.setattr(tracker, "get_upload_payload", AsyncMock(return_value=({"description": "No screenshots", "tmdb": "12345"}, [])))
    post = AsyncMock(side_effect=AssertionError("ULCX must validate before POST"))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient.post", post)

    assert await tracker.upload(meta) is False
    post.assert_not_called()
    assert "three distinct" in meta.tracker_status["ULCX"]["status_message"]


@pytest.mark.asyncio
async def test_ulcx_season_pack_blocks_other_type_and_resolution_even_with_dupe_override():
    from src.slot_rules.models import Verdict
    from src.slot_rules.registry import evaluate_slots
    from src.uphelper import UploadHelper

    meta = make_ulcx_meta(category="TV", season="S01", episode="E02", dupe=True)
    meta["ULCX_title_releases"] = [{"id": "1", "name": "Test Show S01 2160p NF WEB-DL H.265-GRP", "type": "WEB-DL", "res": "2160p"}]
    config = {"DEFAULT": {"slot_rules": False}, "TRACKERS": {"ULCX": {}}}
    decision = await evaluate_slots([], meta, "ULCX", config)
    assert decision is not None and decision.verdict is Verdict.BLOCK
    is_dupe, _ = await UploadHelper(config).dupe_check([], meta, "ULCX", decision)
    assert is_dupe


@pytest.mark.asyncio
@pytest.mark.parametrize(("release_type", "resolution"), [("REMUX", "2160p"), ("WEBDL", "1080p")])
async def test_ulcx_open_slot_ignores_unrelated_incomplete_results_unattended(release_type, resolution):
    from src.slot_rules.models import Verdict
    from src.slot_rules.registry import evaluate_slots
    from src.uphelper import UploadHelper

    config = {"DEFAULT": {"slot_rules": False}, "TRACKERS": {"ULCX": {}}}
    meta = make_ulcx_meta(type=release_type, resolution=resolution, service="NF", name=f"Film.{resolution}.{release_type}-New")
    meta["ULCX_title_releases"] = [
        {"name": "Film.720p.BluRay.x264-Old"},
        {"name": f"Film.{resolution}.BluRay.x264-Old"},
        {"name": "Film.720p.WEB-DL.H.264-Old"},
    ]
    assert ULCX(config)._wants_torrent_details(meta)
    decision = await evaluate_slots([], meta, "ULCX", config)
    assert decision is not None and decision.verdict is Verdict.ALLOW and not decision.conflicts
    is_dupe, _ = await UploadHelper(config).dupe_check([], meta, "ULCX", decision)
    assert not is_dupe


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ["Film.480p.HDTV.x264-GRP", "Film.480p.HDTV.REPACK.x264-GRP", "Film.DVD5-GRP"])
async def test_ulcx_sdtv_blocks_duplicates_repacks_and_discs(existing):
    from src.slot_rules.models import Verdict
    from src.slot_rules.registry import evaluate_slots

    meta = make_ulcx_meta(name="Film.480p.HDTV.x264-GRP", tag="-GRP", type="HDTV", resolution="480p", sd=True)
    entry = {"name": existing, "type": "Full Disc" if "DVD" in existing else "HDTV"}
    decision = await evaluate_slots([entry], meta, "ULCX", {"DEFAULT": {"slot_rules": False}})
    assert decision is not None and decision.verdict is Verdict.BLOCK
    if "DVD" in existing:
        assert "SDTV" in decision.reason
    elif "REPACK" in existing:
        assert "REPACK" in decision.reason
    else:
        assert "exact release" in decision.reason


@pytest.mark.asyncio
async def test_ulcx_hddvd_structure(tmp_path):
    tracker = make_ulcx()
    files = ["HVDVD_TS/FEATURE_1.EVO"]
    meta = make_ulcx_meta(type="DISC", is_disc="HDDVD", filelist=files)
    assert await tracker.get_additional_checks(meta)
    assert tracker.validate_torrent(meta, make_torrent(tmp_path, files, wrapped=True), "") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("resolution", "height"), [("2160p", 1600), ("", 2160)])
async def test_ulcx_uhd_live_action_webrip(resolution, height):
    meta = make_ulcx_meta(type="WEBRIP", video_codec="HEVC", uhd="", resolution=resolution, video_height=height)
    assert await make_ulcx().get_additional_checks(meta)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["description_file_content", "description_link_content", "description_inline", "description_override"])
async def test_ulcx_notes_alongside_scene_nfo(field):
    notes = "ULCX staff approval (2.7): Ticket 42\nSources: 2160p UHD Blu-ray\nEncode settings: CRF 20"
    meta = make_ulcx_meta(type="ENCODE", video_codec="HEVC", adult_media=True, valid_mi_settings=False, description="[code]Scene NFO[/code]", **{field: notes})
    assert await make_ulcx().get_additional_checks(meta)


@pytest.mark.parametrize(
    ("track_type", "field"), [("General", "Encoded_Application"), ("General", "Encoded_Library"), ("Video", "Encoded_Library"), ("Video", "Encoded_Library_Name")]
)
def test_ulcx_handbrake_uses_encoder_metadata_only(track_type, field):
    tracker = make_ulcx()
    meta = make_ulcx_meta(type="ENCODE", personalrelease=True)
    description = (
        f"{screenshots()}\nSources: Retail disc\nEncode log: CRF 20\nRelease notes: HandBrake was not used.\n"
        "[comparison=Source,Encode]https://img.example/source.png, https://img.example/encode.png[/comparison]"
    )
    assert tracker.validate_description(meta, {}, description) is None
    meta.mediainfo["media"]["track"].append({"@type": track_type, field: "HandBrake 1.9"})
    assert "HandBrake" in tracker.validate_description(meta, {}, description)


def test_ulcx_edited_description_controls_encode_source_approval():
    tracker = make_ulcx()
    meta = make_ulcx_meta(type="ENCODE")
    description = (
        f"{screenshots()}\nSources: Film.1080p.BluRay.x264-GRP\nEncode settings: CRF 20\n"
        "[comparison=Source,Encode]https://img.example/source.png, https://img.example/encode.png[/comparison]"
    )
    approval = "\nULCX staff approval (4.3.1.3): Ticket 42"
    assert tracker.validate_description(meta, {}, description + approval) is None
    meta.description_file_content = approval
    assert "4.3.1.3" in tracker.validate_description(meta, {}, description)


def test_ulcx_hybrid_grade_check_allows_disc_hybrids_and_blocks_web_hybrids():
    tracker = make_ulcx()
    base_desc = screenshots()

    # Normal preparation sets meta.webdv=True for ALL hybrids, including Blu-ray+Blu-ray disc hybrids.
    # Disc-only hybrids (even with DV/HDR10+, webdv=True, or "Web" in the title) must NOT require a grade check.
    disc_hybrid = make_ulcx_meta(
        type="REMUX",
        source="BluRay",
        edition="Hybrid",
        hdr="DV HDR10+",
        name="Madame.Web.2024.2160p.UHD.BluRay.Hybrid.REMUX.DV.HDR10+.HEVC-GRP",
        webdv=True,
    )
    assert tracker.needs_hybrid_grade_check(disc_hybrid) is False
    assert tracker.validate_description(disc_hybrid, {}, f"{base_desc}\nSources: US UHD Blu-ray + UK UHD Blu-ray") is None

    # meta.webdv=True combined with WEB provenance (source, service, edition, or Sources note) requires a grade check.
    webdv_hybrid = make_ulcx_meta(
        type="REMUX",
        source="WEB",
        hdr="DV",
        name="Film.2024.2160p.UHD.BluRay.REMUX.DV.HEVC-GRP",
        webdv=True,
    )
    assert tracker.needs_hybrid_grade_check(webdv_hybrid) is True
    assert "grade check" in tracker.validate_description(
        webdv_hybrid,
        {},
        f"{base_desc}\n[comparison=Source,Remux]https://img.example/a.png, https://img.example/b.png[/comparison]",
    )
    assert (
        tracker.validate_description(
            webdv_hybrid,
            {},
            f"{base_desc}\n[comparison=Source,Remux]https://img.example/a.png, https://img.example/b.png[/comparison]\nGrade check: Verified matching grade",
        )
        is None
    )

    # Explicit WEB hybrid evidence (edition, source/service, or Sources note) also triggers the grade check.
    web_edition_hybrid = make_ulcx_meta(
        type="REMUX",
        source="BluRay",
        edition="WEB HDR10+ Hybrid",
        hdr="HDR10+",
        name="Film.2024.2160p.UHD.BluRay.Hybrid.REMUX.HDR10+.HEVC-GRP",
        webdv=True,
    )
    assert tracker.needs_hybrid_grade_check(web_edition_hybrid) is True
    assert "grade check" in tracker.validate_description(web_edition_hybrid, {}, base_desc)

    service_hybrid = make_ulcx_meta(
        type="REMUX",
        source="BluRay",
        service="MA",
        edition="Hybrid",
        hdr="DV",
        name="Film.2024.2160p.UHD.BluRay.Hybrid.REMUX.DV.HEVC-GRP",
        webdv=True,
    )
    assert tracker.needs_hybrid_grade_check(service_hybrid) is True
    assert "grade check" in tracker.validate_description(service_hybrid, {}, base_desc)

    web_sources_desc = f"{base_desc}\nSources: US UHD Blu-ray + MA WEB-DL"
    assert tracker.needs_hybrid_grade_check(disc_hybrid, description=web_sources_desc) is True
    assert "grade check" in tracker.validate_description(disc_hybrid, {}, web_sources_desc)
    assert tracker.validate_description(disc_hybrid, {}, f"{web_sources_desc}\nGrade check: Verified matching grade") is None


@pytest.mark.asyncio
async def test_ulcx_tmdb_id_fallback_is_consistent_across_preflight_and_payload(tmp_path: Path):
    tracker = make_ulcx()
    meta = make_ulcx_meta(tmdb=None, tmdb_id=54321, filelist=["Movie.mkv"])
    torrent = make_torrent(tmp_path, ["Movie.mkv"])

    assert await tracker.get_additional_checks(meta) is True
    tmdb_field = await tracker.get_tmdb(meta)
    assert tmdb_field == {"tmdb": "54321"}

    urls = await tracker.get_search_urls(meta, [("name", "")])
    assert ("tmdbId", "54321") in urls[0][1]

    data = {**tmdb_field, "description": screenshots()}
    assert tracker.validate_upload_payload(meta, data, torrent.dump()) is None

    missing_tmdb = make_ulcx_meta(tmdb=None, tmdb_id=None, filelist=["Movie.mkv"])
    with pytest.raises(TrackerRuleError, match=r"2\.11"):
        await tracker.get_additional_checks(missing_tmdb)
    assert await tracker.get_tmdb(missing_tmdb) == {"tmdb": "0"}
    assert "2.11" in tracker.validate_upload_payload(missing_tmdb, {"tmdb": "0", "description": screenshots()}, torrent.dump())


def test_ulcx_non_3d_iso_returns_explicit_rejection(tmp_path: Path):
    tracker = make_ulcx()
    torrent = make_torrent(tmp_path, ["Movie.iso"])

    non_3d = make_ulcx_meta(type="DISC", is_disc="ISO", three_d="")
    reason = tracker.validate_torrent(non_3d, torrent, "")
    assert reason is not None
    assert "non-3D ISO" in reason
    assert "Unexpected file outside" not in reason

    three_d = make_ulcx_meta(type="DISC", is_disc="ISO", three_d="3D")
    assert tracker.validate_torrent(three_d, torrent, "") is None


def test_ulcx_description_note_does_not_cross_blank_lines():
    tracker = make_ulcx()
    blank_sources = f"{screenshots()}\nSources:\nEncode log: CRF 20\n[comparison=A,B]https://img.example/a.png, https://img.example/b.png[/comparison]"
    assert _description_note(blank_sources, "sources?") == ""
    personal_encode = make_ulcx_meta(type="ENCODE", personalrelease=True)
    assert "List all sources" in tracker.validate_description(personal_encode, {}, blank_sources)

    blank_approval = "ULCX staff approval (4.5.4):   \nSources: Retail disc"
    assert has_staff_approval(make_ulcx_meta(), "4.5.4", description=blank_approval) is False
    assert _description_note("Sources:  Retail Blu-ray  \nEncode log: CRF 20", "sources?") == "Retail Blu-ray"
    assert _description_note("[spoiler=Encode Log]\nCRF 20\n[/spoiler]", "encode log") == "CRF 20"


@pytest.mark.asyncio
async def test_ulcx_refetches_stale_tmdb_season_data_on_season_or_tmdb_change(monkeypatch: pytest.MonkeyPatch):
    tracker = make_ulcx()
    s02_finished = {"season_number": 2, "episodes": [{"episode_number": 8, "episode_type": "finale", "air_date": "2024-11-12"}]}
    fetch = AsyncMock(return_value=s02_finished)
    monkeypatch.setattr("src.tmdb.get_season_details", fetch)

    # Stale S01 season cache after user switches to an S02 episode must trigger a re-fetch and enforce 4.5.2.
    stale_season = {"tmdb_id": 12345, "season_number": 1, "episodes": [{"episode_number": 10, "episode_type": "standard", "air_date": None}]}
    meta = make_ulcx_meta(category="TV", tmdb=12345, season_int=2, season="S02", episode="E01", tmdb_season_data=stale_season)
    with pytest.raises(TrackerRuleError, match=r"4\.5\.2"):
        await tracker.get_additional_checks(meta)
    fetch.assert_awaited_once_with(12345, 2)

    # Stale season cache from a different TMDB show with the same season number must also trigger a re-fetch.
    fetch.reset_mock()
    stale_show = {"tmdb_id": 99999, "season_number": 2, "episodes": [{"episode_number": 8, "episode_type": "standard", "air_date": None}]}
    meta_other_show = make_ulcx_meta(category="TV", tmdb=12345, season_int=2, season="S02", episode="E01", tmdb_season_data=stale_show)
    with pytest.raises(TrackerRuleError, match=r"4\.5\.2"):
        await tracker.get_additional_checks(meta_other_show)
    fetch.assert_awaited_once_with(12345, 2)

    # Matching cached season data is reused without re-fetching.
    fetch.reset_mock()
    fresh_open = {"tmdb_id": 12345, "season_number": 2, "episodes": [{"episode_number": 8, "episode_type": "standard", "air_date": None}]}
    meta_fresh = make_ulcx_meta(category="TV", tmdb=12345, season_int=2, season="S02", episode="E01", tmdb_season_data=fresh_open)
    assert await tracker.get_additional_checks(meta_fresh) is True
    fetch.assert_not_awaited()


def test_ulcx_validate_upload_payload_rejects_edited_classification(tmp_path: Path):
    tracker = make_ulcx()
    meta = make_ulcx_meta(category="MOVIE", type="WEBDL", resolution="1080p", filelist=["Movie.mkv"])
    torrent = make_torrent(tmp_path, ["Movie.mkv"])
    valid_data = {"tmdb": "12345", "description": screenshots(), "category_id": "1", "type_id": "4", "resolution_id": "3"}
    assert tracker.validate_upload_payload(meta, valid_data, torrent.dump()) is None

    assert "Type" in tracker.validate_upload_payload(meta, {**valid_data, "type_id": "3"}, torrent.dump())
    assert "Category" in tracker.validate_upload_payload(meta, {**valid_data, "category_id": "2"}, torrent.dump())
    assert "Resolution" in tracker.validate_upload_payload(meta, {**valid_data, "resolution_id": "2"}, torrent.dump())


def test_ulcx_detects_underscore_delimited_multi_season_pack(tmp_path: Path):
    tracker = make_ulcx()
    multi_files = ["Show_S01E01.mkv", "Show_S02E01.mkv"]
    meta_multi = make_ulcx_meta(category="TV", tv_pack=True, filelist=multi_files)
    torrent_multi = make_torrent(tmp_path / "multi", multi_files, wrapped=True)
    reason = tracker.validate_torrent(meta_multi, torrent_multi, screenshots())
    assert reason is not None
    assert "3.1.4" in reason

    single_files = ["Show_S01E01.mkv", "Show_S01E02.mkv"]
    meta_single = make_ulcx_meta(category="TV", tv_pack=True, filelist=single_files)
    torrent_single = make_torrent(tmp_path / "single", single_files, wrapped=True)
    assert tracker.validate_torrent(meta_single, torrent_single, screenshots()) is None


@pytest.mark.parametrize("kind", ["audio", "subtitle"])
def test_ulcx_personal_payload_rechecks_default_tracks(kind: str):
    meta = make_ulcx_meta(personalrelease=False, **{f"has_multiple_default_{kind}_tracks": True})
    tracker = make_ulcx()
    description = f"Sources: NF\n{screenshots()}"
    assert tracker.validate_description(meta, {"personal_release": "0"}, description) is None
    assert tracker.validate_description(meta, {"personal_release": "1"}, description) == f"Multiple default {kind} tracks detected."


@pytest.mark.asyncio
async def test_ulcx_validate_description_rechecks_required_staff_approvals(monkeypatch: pytest.MonkeyPatch):
    from src import trackerstatus

    tracker = make_ulcx()
    base = screenshots()

    # 2.7: inline approval passes preflight, but submitted description must retain it.
    meta_adult = make_ulcx_meta(adult_media=True, description_inline="ULCX staff approval (2.7): Ticket 10")
    assert await tracker.get_additional_checks(meta_adult) is True
    assert "2.7" in tracker.validate_description(meta_adult, {}, base)
    assert tracker.validate_description(meta_adult, {}, f"{base}\nULCX staff approval (2.7): Ticket 10") is None

    # 4.5.4 (post-finale cutoff): inline approval passes preflight, but submitted description must retain it.
    season = {"season_number": 2, "episodes": [{"episode_number": 6, "episode_type": "finale", "air_date": "2024-11-12"}]}
    meta_ep = make_ulcx_meta(
        category="TV",
        season_int=2,
        season="S02",
        episode="E01",
        tmdb_season_data=season,
        description_inline="ULCX staff approval (4.5.4): Ticket 11",
    )
    assert await tracker.get_additional_checks(meta_ep) is True
    assert "4.5.4" in tracker.validate_description(meta_ep, {}, base)
    assert tracker.validate_description(meta_ep, {}, f"{base}\nULCX staff approval (4.5.4): Ticket 11") is None

    # 4.5.4 (season-pack exception): slot evaluation waives the pack, and submitted description must retain approval.
    meta_pack_exc = make_ulcx_meta(
        category="TV",
        season="S01",
        episode="E02",
        service="NF",
        name="Test.Show.S01E02.1080p.NF.WEB-DL.H.264-GRP",
        description_inline="ULCX staff approval (4.5.4): Ticket 12",
    )

    async def search_existing(_tracker: ULCX, local_meta: Meta) -> list[dict[str, str]]:
        assert local_meta is not meta_pack_exc
        local_meta["ULCX_title_releases"] = [{"id": "1", "name": "Test Show S01 2160p NF WEB-DL H.265-GRP", "type": "WEB-DL", "res": "2160p"}]
        return []

    meta_pack_exc.trackers = ["ULCX"]
    meta_pack_exc.tmdb_season_data = {"season_number": 1, "episodes": []}
    monkeypatch.setattr(trackerstatus.TrackerSetup, "check_banned_group", AsyncMock(return_value=False))
    monkeypatch.setattr(trackerstatus.TrackerSetup, "get_torrent_claims", AsyncMock(return_value=False))
    monkeypatch.setattr(ULCX, "get_additional_checks", AsyncMock(return_value=True))
    monkeypatch.setattr(ULCX, "search_existing", search_existing)
    config = {"DEFAULT": {"slot_rules": False}, "TRACKERS": {"ULCX": {"api_key": "fake_key"}}}
    assert await trackerstatus.process_all_trackers(meta_pack_exc, config) == 1
    upload_meta = meta_pack_exc.copy()
    assert "4.5.4" in (tracker.validate_description(upload_meta, {}, base) or "")
    assert tracker.validate_description(upload_meta, {}, f"{base}\nULCX staff approval (4.5.4): Ticket 12") is None

    # 6.9 (anime multi-channel FLAC): inline approval passes preflight, but submitted description must retain it.
    meta_flac = make_ulcx_meta(
        type="ENCODE",
        resolution="2160p",
        video_height=2160,
        anime=True,
        description_inline="ULCX staff approval (6.9): Ticket 13",
        mediainfo={"media": {"track": [{"@type": "Audio", "Format": "FLAC", "Channels": "6", "Language": "en"}]}},
    )
    assert await tracker.get_additional_checks(meta_flac) is True
    encode_desc = f"{base}\nEncode settings: CRF 20"
    assert "6.9" in tracker.validate_description(meta_flac, {}, encode_desc)
    assert tracker.validate_description(meta_flac, {}, f"{encode_desc}\nULCX staff approval (6.9): Ticket 13") is None


@pytest.mark.parametrize(
    ("source_note", "requires_approval"),
    [
        ("Retail Blu-ray", False),
        ("2160p UHD Blu-ray", False),
        ("US UHD Blu-ray + UK Blu-ray", False),
        ("Criterion Blu-ray", False),
        ("Film.2024.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-GRP", False),
        ("Film.2024.1080p.AMZN.WEB-DL.DDP5.1.H.264-GRP", False),
        ("Film.1080p.BluRay.x264-GRP", True),
        ("Film.1080p.NF.WEBRip.DDP5.1.H.264-GRP", True),
        ("1080p BDRip", True),
        ("Re-encode of previous GRP release", True),
    ],
)
def test_ulcx_encode_source_note_allows_disc_sources_and_blocks_encode_sources(source_note: str, requires_approval: bool):
    tracker = make_ulcx()
    meta = make_ulcx_meta(type="ENCODE")
    description = f"{screenshots()}\nSources: {source_note}\nEncode settings: CRF 20"
    result = tracker.validate_description(meta, {}, description)
    if requires_approval:
        assert result is not None and "4.3.1.3" in result
    else:
        assert result is None


@pytest.mark.asyncio
async def test_ulcx_recheck_dupes_after_wait_enforces_review_before_basic_filter():
    from types import SimpleNamespace

    from src.trackerhandle import recheck_dupes_after_wait

    # New same-provider, same-res WEB-DL with a different codec triggers ULCX REVIEW with conflicts.
    # Its size differs by 50%, so DupeChecker.filter_dupes (tolerance 20%) would remove it if checked first.
    new_release = {
        "name": "Fictional.Film.2024.1080p.AMZN.WEB-DL.DDP5.1.H.265-GRPB",
        "size": 1 * 1024**3,
        "type": "WEB-DL",
        "res": "1080p",
    }
    meta = make_ulcx_meta(
        name="Fictional.Film.2024.1080p.AMZN.WEB-DL.DDP5.1.H.264-GRPA",
        type="WEBDL",
        resolution="1080p",
        video_encode="H.264",
        service="AMZN",
        tag="-GRPA",
        source_size=2 * 1024**3,
        initial_dupes={"ULCX": []},
        initial_title_releases={"ULCX": []},
    )

    async def search_existing(current_meta: Meta):
        current_meta["ULCX_title_releases"] = [new_release]
        return [new_release]

    config = {"DEFAULT": {"dupe_size_difference_tolerance": 20, "slot_rules": False}, "TRACKERS": {"ULCX": {}}}
    tracker_stub = SimpleNamespace(search_existing=search_existing)
    assert await recheck_dupes_after_wait(meta, config, "ULCX", tracker_stub, "qBittorrent") is False

    # Existing ALLOW behavior (e.g. different streaming provider) still proceeds.
    other_provider = {**new_release, "name": "Fictional.Film.2024.1080p.NF.WEB-DL.DDP5.1.H.265-GRPB"}

    async def search_other_provider(current_meta: Meta):
        current_meta["ULCX_title_releases"] = [other_provider]
        return [other_provider]

    assert await recheck_dupes_after_wait(meta, config, "ULCX", SimpleNamespace(search_existing=search_other_provider), "qBittorrent") is True


@pytest.mark.asyncio
async def test_ulcx_allows_scripted_sport_genre_and_rejects_sporting_events():
    tracker = make_ulcx()

    # Scripted movies/TV tagged with IMDb genre "Sport" (e.g. Rocky, Moneyball) must be allowed.
    for genres in (["Drama", "Sport"], "Biography, Drama, Sport", ["Sports"]):
        meta_movie = make_ulcx_meta(genres=genres)
        assert await tracker.get_additional_checks(meta_movie) is True

    # Actual sporting events and forbidden categories remain rejected.
    with pytest.raises(TrackerRuleError, match="section 2"):
        await tracker.get_additional_checks(make_ulcx_meta(is_sports=True))
    with pytest.raises(TrackerRuleError, match="section 2"):
        await tracker.get_additional_checks(make_ulcx_meta(manual_category="sports"))
    with pytest.raises(TrackerRuleError, match="section 2"):
        await tracker.get_additional_checks(make_ulcx_meta(genres=["Sporting Event"]))
    with pytest.raises(TrackerRuleError, match="section 2"):
        await tracker.get_additional_checks(make_ulcx_meta(genres=["Music Video"]))


@pytest.mark.asyncio
async def test_ulcx_av1_encode_missing_encoding_settings_fails_in_preflight():
    tracker = make_ulcx()
    av1_mediainfo = {
        "media": {
            "track": [
                {"@type": "General"},
                {"@type": "Video", "Format": "AV1", "Encoded_Library_Settings": {}},
                {"@type": "Audio", "Format": "AAC", "Channels": "2", "Language": "en"},
            ]
        }
    }
    # prep_helpers leaves valid_mi_settings=True for AV1 encodes, so preflight must inspect MediaInfo directly.
    meta = make_ulcx_meta(type="ENCODE", video_codec="AV1", anime=True, valid_mi_settings=True, mediainfo=av1_mediainfo)
    with pytest.raises(TrackerRuleError, match=r"4\.3\.1\.4"):
        await tracker.get_additional_checks(meta)

    meta_with_note = make_ulcx_meta(
        type="ENCODE",
        video_codec="AV1",
        anime=True,
        valid_mi_settings=True,
        mediainfo=av1_mediainfo,
        description="Encode settings: SVT-AV1 CRF 20",
    )
    assert await tracker.get_additional_checks(meta_with_note) is True

    av1_mediainfo_with_settings = {
        "media": {
            "track": [
                {"@type": "General"},
                {"@type": "Video", "Format": "AV1", "Encoded_Library_Settings": "crf=20 / preset=4"},
                {"@type": "Audio", "Format": "AAC", "Channels": "2", "Language": "en"},
            ]
        }
    }
    meta_with_mi_settings = make_ulcx_meta(type="ENCODE", video_codec="AV1", anime=True, valid_mi_settings=True, mediainfo=av1_mediainfo_with_settings)
    assert await tracker.get_additional_checks(meta_with_mi_settings) is True
