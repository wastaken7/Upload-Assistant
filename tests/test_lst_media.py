# ruff: noqa: S101
"""LST movie and television MediaInfo rules, using the same field names as exportmi."""

import pytest

from src.languages import LanguagesManager
from src.meta import Meta
from src.trackers.UNIT3D.lst_media import is_legacy_video, media_findings, submitted_video_errors


def audio(fmt="AC-3", **kw):
    return {"@type": "Audio", "Language": "en", "Title": "Theatrical", "Format": fmt, "Channels": "6", **kw}


def sub(lang="en", **kw):
    return {"@type": "Text", "Language": lang, **kw}


def release(*tracks, fmt="AVC", settings="rc=crf / crf=18", video=None, **kw):
    stream = {"@type": "Video", "Format": fmt, "Encoded_Library_Settings": settings, **(video or {})}
    media = {"track": [{"@type": "General"}, stream, *(tracks or [audio()])]}
    return Meta(**({"category": "MOVIE", "type": "ENCODE", "resolution": "1080p", "original_language": "en", "mediainfo": {"media": media}} | kw))


@pytest.mark.parametrize(
    "fmt,settings",
    [
        ("AVC", "cabac=1 / rc=crf / crf=17.5 / aq=1"),
        ("AVC", "rc=2pass / bitrate=3800"),
        ("HEVC", "rc=crf"),
        ("HEVC", "rc=abr / bitrate=3000 / stats-read=2 / stats-write=0"),
        ("HEVC", "RC = ABR / STATS-READ = 2"),
    ],
)
def test_encode_accepts_crf_and_two_pass(fmt, settings):
    result = media_findings(release(fmt=fmt, settings=settings))
    assert not result.errors and not result.reviews


@pytest.mark.parametrize(
    "fmt,settings",
    [
        ("AVC", "rc=cbr"),
        ("AVC", "rc=abr / stats-read=2"),
        ("AVC", "rc=crf / rc=abr"),
        ("AVC", "other-rc=crf"),
        ("AVC", "cabac=1"),
        ("HEVC", "rc=2pass"),
        ("HEVC", "rc=abr"),
        ("HEVC", "rc=abr / stats-read=1"),
        ("HEVC", "rc=abr / stats-read=20"),
        ("HEVC", "rc=abr / stats-write=2"),
        ("HEVC", "rc=abr / stats-read=2 / stats-read=1"),
    ],
)
def test_x26x_requires_exact_rate_control(fmt, settings):
    assert "CRF" in media_findings(release(fmt=fmt, settings=settings)).errors[0]


@pytest.mark.parametrize("release_type,fmt", [("ENCODE", "AVC"), ("ENCODE", "AV1"), ("DVDRIP", "AVC"), ("WEBRIP", "HEVC")])
@pytest.mark.parametrize("settings", [{}, "", "   ", None])
def test_settings_required_even_if_legacy_flag_was_true(release_type, fmt, settings):
    result = media_findings(release(type=release_type, fmt=fmt, settings=settings, valid_mi_settings=True, anime=True))
    assert "settings" in result.errors[0]


def test_codec_and_encoder_are_checked_separately():
    assert media_findings(release(fmt="VP9")).errors
    assert media_findings(release(fmt="AVC", video={"Encoded_Library_Name": "NVENC"})).errors
    assert not media_findings(release(fmt="HEVC", video={"Encoded_Library_Name": {}, "Encoded_Library": "x265 3.5"})).errors
    # WEBRip is distinct from an encode. The tracker asks for settings but does not prescribe the same options.
    assert not media_findings(release(type="WEBRIP", settings="rc=cbr", fmt="HEVC", resolution="720p")).errors


@pytest.mark.parametrize(
    "info",
    [
        "Video\nFormat : AVC\nEncoding settings :  \nFrame rate : 24",
        "Video\nFormat : AVC\n\nAudio\nEncoding settings : rc=crf",
        "Video #1\nFormat : AVC\n\nVideo #2\nEncoding settings : rc=crf",
        "Video\nFormat : HEVC\nEncoding settings : rc=crf",
        "Video\nFormat : AVC\nWriting library : NVENC\nEncoding settings : rc=crf",
        "Video\nFormat : AVC\nEncoding settings : rc=cbr",
        "Video\nFormat : AVC\nEncoding settings : rc=2pass",
    ],
)
def test_final_report_rechecks_the_main_video_fields(info):
    assert submitted_video_errors(release(), info)


def test_final_report_accepts_the_matching_encoder():
    report = "General\r\nFormat : Matroska\r\n\r\nVideo #1\r\nFormat : HEVC\r\nWriting library : x265 3.5\r\nEncoding settings : rc=abr / stats-read=2\r\n"
    assert not submitted_video_errors(release(fmt="HEVC", settings="rc=abr / stats-read=2"), report)
    assert not submitted_video_errors(release(), "Encoding settings : rc=crf")
    assert not submitted_video_errors(release(type="WEBDL"), "Video\nFormat : AVC")
    assert submitted_video_errors(release(type="WEBRIP"), "Video\nFormat : AVC")


@pytest.mark.parametrize("res", ["480p", "576p", "720p"])
def test_x264_only_at_or_below_720p(res):
    assert not media_findings(release(resolution=res)).errors
    for fmt in ("HEVC", "AV1"):
        assert "x264" in media_findings(release(resolution=res, fmt=fmt, anime=True)).errors[0]


def test_av1_anime_only_and_rate_control():
    assert media_findings(release(fmt="AV1", anime=False)).errors
    assert media_findings(release(fmt="AV1", anime=True, settings="rc=cbr")).errors
    assert media_findings(release(fmt="AV1", anime=True, settings="preset=5 / rc=1")).reviews
    result = media_findings(release(fmt="AV1", anime=True, settings="preset=5 / crf=25"))
    assert not result.errors and not result.reviews
    assert not media_findings(release(type="WEBDL", fmt="AV1", anime=False, settings={})).errors


@pytest.mark.parametrize("video", [{"CodecID": "XVID"}, {"Encoded_Library_Name": "DivX 6"}, {"CodecID": "DX50"}])
def test_legacy_video_only_skips_encode_checks(video):
    meta = release(fmt="MPEG-4 Visual", settings={}, video=video, type="DVDRIP", resolution="480p")
    assert is_legacy_video(meta)
    assert not media_findings(meta).errors
    meta.non_disc_has_pcm_audio_tracks = True
    assert "LPCM" in media_findings(meta).errors[0]
    assert not is_legacy_video(release(video_encode="XviD", fmt="AVC"))
    assert is_legacy_video(release(video_encode="XviD", fmt="MPEG-4 Visual"))


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
@pytest.mark.parametrize(
    "track",
    [
        audio("FLAC", BitDepth="16"),
        audio("FLAC", Channels="2", BitDepth="24"),
        audio("FLAC", Channels="1", BitDepth=20),
        audio("DTS", Format_AdditionalFeatures="XLL X"),
        audio("DTS", Format_Profile="MA / Core", Channels="1"),
        audio("DTS", Format_Commercial_IfAny="DTS-HD Master Audio", Channels="2"),
        audio("DTS", Format_AdditionalFeatures="XBR"),
        audio("DTS-HD HRA"),
        audio("ALAC"),
        audio("MLP FBA", Format_Commercial_IfAny="Dolby TrueHD with Dolby Atmos"),
    ],
)
def test_hd_audio_tier_rejected_even_with_queue_bypass(resolution, track):
    assert media_findings(release(track, resolution=resolution, modq=False)).errors


@pytest.mark.parametrize("fmt", ["DTS", "AAC", "E-AC-3", "Opus", "Vorbis", "HE-AAC", "AC-3"])
def test_hd_lossy_audio_allowed(fmt):
    assert not media_findings(release(audio(fmt))).errors


def test_flac_main_audio_tiers_and_unknown_depth():
    assert not media_findings(release(audio("FLAC", BitDepth="16", Channels="2"))).errors
    assert not media_findings(release(audio("FLAC", BitDepth="24", Channels="2"), resolution="2160p")).errors
    assert media_findings(release(audio("FLAC", BitDepth="16"), type="REMUX")).errors
    assert not media_findings(release(audio("FLAC", BitDepth="16", ChannelLayout="L R C LFE Ls Rs"), anime=True)).errors
    assert media_findings(release(audio("FLAC", BitDepth="16", ChannelLayout="L R C Cs Ls Rs"), anime=True)).errors
    assert media_findings(release(audio("FLAC", BitDepth="16", Channels="6.0"), anime=True)).errors
    assert media_findings(release(audio("FLAC", BitDepth="16", Channels="2.1"))).errors
    assert media_findings(release(audio("FLAC", BitDepth="16", Channels="8"), anime=True)).errors
    assert media_findings(release(audio("FLAC", BitDepth="24"), anime=True)).errors
    assert media_findings(release(audio("FLAC", BitDepth={}), anime=True)).reviews
    assert media_findings(release(audio("FLAC", BitDepth=16, BitDepth_Original=24), anime=True)).reviews


@pytest.mark.parametrize("extra", [{"Title": "Director commentary"}, {"Title": "Isolated Score"}, {"ServiceKind": "C"}])
def test_anime_exception_does_not_cover_lossless_commentary_or_score(extra):
    result = media_findings(release(audio(), audio("FLAC", Channels="2", BitDepth=16, **extra), anime=True))
    assert "lossy" in result.errors[0]


@pytest.mark.parametrize("fmt", ["PCM", "LPCM", "PCM / Int", "Linear PCM"])
def test_pcm_conversion_applies_to_non_discs_only(fmt):
    assert media_findings(release(audio(fmt), type="REMUX")).errors
    assert not media_findings(release(audio(fmt), type="DISC", is_disc="BDMV")).errors


def test_truehd_requires_a_distinct_same_language_compatibility_track_per_mix():
    truehd = audio("MLP FBA")
    assert media_findings(release(truehd, type="REMUX")).errors
    assert media_findings(release(truehd, audio(Language="fr"), type="REMUX")).errors
    assert media_findings(release(truehd, audio(Title="Commentary"), type="REMUX")).errors
    assert media_findings(release(truehd, truehd, audio(), type="REMUX")).errors
    result = media_findings(release(truehd, audio(Language="en-US", Title="Compatibility"), type="REMUX"))
    assert not result.errors and not result.reviews and not result.required_notes
    assert not media_findings(release(audio("TrueHD", MuxingMode="AC-3"), type="REMUX")).errors
    assert media_findings(release(audio("TrueHD", MuxingMode="E-AC-3"), type="REMUX")).errors


@pytest.mark.parametrize("substitute", [audio("E-AC-3"), audio("AC-3", Title="WEB compatibility")])
def test_retail_substitute_requires_comparison_note(substitute):
    result = media_findings(release(audio("TrueHD"), substitute, type="REMUX"))
    assert not result.errors
    assert result.required_notes == {"compatibility"}


def test_no_english_commentary_or_forced_only_subtitle_as_a_dub():
    french = audio(Language="fra")
    for extra in (audio(Title="Commentary"), sub(Forced="Yes"), sub(Title="Audio Commentary")):
        result = media_findings(release(french, extra, original_language="fr", audio_languages=["English"], subtitle_languages=["English"]))
        assert "English subtitles" in result.errors[0]
    assert not media_findings(release(french, sub("en-GB", Default="Yes"), original_language="fr")).errors
    assert not media_findings(release(french, audio(Language="eng"), original_language="fr")).errors


@pytest.mark.asyncio
async def test_untagged_subtitles_cannot_turn_hardsubs_into_embedded_english():
    meta = release(audio(Language="fr"), sub({}), original_language="fr", hardcoded_subs=True, hardcoded_subs_language="English", language_checked=True)
    await LanguagesManager().process_desc_language(meta, "LST")
    assert meta.subtitle_languages == ["English"]
    result = media_findings(meta)
    assert not result.errors
    assert any("hardsubs" in review for review in result.reviews)
    assert "subtitles" in result.required_notes

    meta.mediainfo["media"]["track"].append(sub("en-GB"))
    assert not media_findings(meta).reviews


def test_summary_language_alone_cannot_identify_an_untagged_subtitle():
    meta = release(audio(Language="fr"), sub({}), original_language="fr", subtitle_languages=["English"])
    assert any("English subtitles" in reason for reason in media_findings(meta).errors)


def test_audio_and_subtitle_tags_and_description_notes():
    result = media_findings(release(audio(Title={}), sub(Language={})))
    assert result.required_notes == {"audio", "subtitles"}
    assert result.generated_notes == ["Audio: #1 en AC-3 (6 ch)"]
    result = media_findings(release(audio(Language={}, Title={})))
    assert "audio" in result.required_notes
    assert not result.generated_notes


def test_anime_may_have_multiple_default_audio_tracks():
    meta = release(audio(Language="ja", Default="Yes"), audio(Default="Yes"), original_language="ja")
    assert media_findings(meta).errors
    meta.anime = True
    assert not media_findings(meta).errors
    assert media_findings(release(audio(Default="No"))).errors
    assert media_findings(release(audio(Default="No"), audio(Default="Yes", Title="Commentary"))).errors


@pytest.mark.parametrize(
    "meta",
    [
        release(audio(Language="ja"), sub(Default="No"), original_language="ja"),
        release(audio(), sub("es", Forced="Yes")),
        release(audio(), sub(Forced="Yes", Default="Yes")),
        release(audio(), sub(Forced="No", Title="Forced")),
        release(audio(), sub(Default="Yes")),
        release(audio(Title={})),
        release(audio(BitRate={})),
        release(audio("DTS-HD MA", Channels="2"), type="REMUX"),
    ],
)
def test_should_becomes_mandatory_for_personal_releases(meta):
    result = media_findings(meta)
    assert result.warnings and not result.errors
    meta.personalrelease = True
    assert media_findings(meta).errors == result.warnings


def test_other_categories_and_incomplete_stream_reports():
    assert not media_findings(release(audio("PCM"), category="MUSIC")).errors
    for tracks in ([audio()], [{"@type": "Video"}], [{}, None, "bad stream"], [], None):
        meta = release(type="WEBDL", mediainfo={"media": {"track": tracks}})
        assert "video and audio" in media_findings(meta).errors[0]
