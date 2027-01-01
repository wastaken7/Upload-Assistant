# ruff: noqa: S101
"""Integration of the LST rule checks with tracker review, payloads and submission."""

from datetime import date
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from torf import Torrent

from src.exportmi import export_info
from src.meta import Meta
from src.slot_rules.models import SlotDecision, Verdict
from src.trackerhandle import recheck_dupes_after_wait
from src.trackers.UNIT3D.lst import LST
from src.trackersetup import TrackerSetup
from src.trackerstatus import TrackerStatusManager, run_tracker_checks
from src.uphelper import UploadHelper

CONFIG = {"DEFAULT": {}, "TRACKERS": {"LST": {}}}
INFO = "General\nFormat : Matroska\nVideo\nFormat : AVC\nEncoding settings : rc=crf\nAudio\nFormat : AC-3\nLanguage : English"


def movie(**kwargs):
    video = {"@type": "Video", "Format": "AVC", "Encoded_Library_Settings": "rc=crf"}
    audio = {"@type": "Audio", "Format": "AC-3", "Channels": "6", "Default": "Yes", "Language": "en", "Title": "English"}
    values = {
        "category": "MOVIE",
        "title": "Example",
        "year": "2022",
        "resolution": "1080p",
        "name": "Example 2022 1080p BluRay x264-Group",
        "type": "ENCODE",
        "source": "BluRay",
        "video_codec": "AVC",
        "video_encode": "x264",
        "audio": "DD 5.1",
        "mediainfo": {"media": {"track": [video, audio]}},
        "original_language": "en",
        "audio_languages": ["English"],
        "language_checked": True,
        "filelist": ["Example.mkv"],
        "tag": "-Group",
        "tmdb": 42,
        "tracker_status": {"LST": {}},
        "uuid": "Example",
    }
    return Meta(**(values | kwargs))


def torrent_bytes(tmp_path, *names):
    root = tmp_path / "torrent"
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")
    torrent = Torrent(path=root)
    torrent.generate()
    return torrent.dump()


def dv_movie(profile, **overrides):
    meta = movie(type="WEBDL", source="WEB", service="AMZN", hdr="DV", filelist=["Example.AMZN.mp4"], video_codec="HEVC", video_encode="H.265", **overrides)
    meta.mediainfo["media"]["track"][0] = {"@type": "Video", "Format": "HEVC", "HDR_Format_Profile": f"dvhe.{profile:02}.06"}
    return meta


@pytest.mark.asyncio
async def test_real_export_preserves_evidence_for_hd_audio(tmp_path, monkeypatch):
    import json

    meta = movie()
    meta.mediainfo["media"]["track"][1].update(Format="FLAC", Channels="2", BitDepth="24", BitDepth_Original="24", MuxingMode="example")
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True)
    monkeypatch.setattr("src.exportmi.MediaInfo.parse", lambda _video, output, **_: INFO if output == "STRING" else json.dumps(meta.mediainfo))
    meta.mediainfo = await export_info("Example.mkv", False, meta.uuid, str(tmp_path))
    track = meta.mediainfo["media"]["track"][1]
    assert (track["BitDepth"], track["BitDepth_Original"], track["MuxingMode"]) == ("24", "24", "example")
    assert not await run_tracker_checks(LST(CONFIG), meta)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta",
    [
        movie(container="mp4", filelist=["Example.mp4"]),
        movie(pre_release=True),
        movie(source="CAM"),
        movie(filelist=["Example.mkv", "extra.mp4"]),
        dv_movie(8),
        dv_movie(20),
        movie(resolution="720p", video_codec="HEVC", video_encode="x265", mediainfo={}),
    ],
)
async def test_hard_failures_cannot_be_overridden(meta):
    helper = AsyncMock()
    assert not await TrackerStatusManager(CONFIG)._run_additional_checks("LST", LST(CONFIG), meta, helper)
    helper.prompt_yes_no.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta",
    [
        movie(type="HDTV", filelist=["TV.ts"]),
        movie(type="SDTV", filelist=["TV.ts"]),
        movie(type="UHDTV", filelist=["TV.ts"]),
        dv_movie(5),
        dv_movie(20, three_d="3D"),
    ],
)
async def test_non_mkv_requires_moderation_and_note(meta, tmp_path):
    tracker = LST(CONFIG)
    meta.base_dir = str(tmp_path)
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True)
    assert await tracker.get_additional_checks(meta)
    data = await tracker.get_additional_data(meta) | await tracker.get_description(meta) | {"mediainfo": INFO}
    assert data["mod_queue_opt_in"] == "1"
    assert "Container exception:" in data["description"]
    torrent = torrent_bytes(tmp_path, *meta.filelist)
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    assert tracker.validate_upload_payload(meta, data | {"mod_queue_opt_in": "0"}, torrent)
    assert tracker.validate_upload_payload(meta, data | {"description": ""}, torrent)
    preview = await tracker.get_payload_preview(meta)
    assert not preview.find("mod_queue_opt_in").editable
    assert not preview.find("type_id").editable


@pytest.mark.asyncio
async def test_legacy_needs_review_and_no_unattended_bypass(tmp_path):
    tracker = LST(CONFIG)
    manager = TrackerStatusManager(CONFIG)
    helper = AsyncMock()
    helper.prompt_yes_no.return_value = True
    meta = movie(filelist=["Example.avi"], video_encode="XviD", video_codec="MPEG-4 Visual", unattended=True)
    meta.mediainfo["media"]["track"][0] = {"@type": "Video", "Format": "MPEG-4 Visual", "CodecID": "XVID"}
    assert not await manager._run_additional_checks("LST", tracker, meta, helper)
    helper.prompt_yes_no.assert_not_awaited()
    meta.unattended = False
    assert await manager._run_additional_checks("LST", tracker, meta, helper)
    helper.prompt_yes_no.assert_awaited_once()
    assert tracker.needs_whole_title(meta)
    assert (await tracker.get_additional_data(meta))["mod_queue_opt_in"] == "1"
    meta.base_dir = str(tmp_path)
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True)
    data = await tracker.get_description(meta) | {"mod_queue_opt_in": "1", "mediainfo": INFO}
    assert tracker.validate_upload_payload(meta, data, torrent_bytes(tmp_path, *meta.filelist)) is None


@pytest.mark.parametrize("extra", ["bonus.srt", "r.nfo", "Foo.rar", "file.r00", "sample.mkv", "samples/foo.mkv", "Other.mkv", "poster.jpg"])
def test_final_torrent_cannot_add_extraneous_files(tmp_path, extra):
    tracker = LST(CONFIG)
    assert not tracker.allows_external_subtitles
    assert tracker.validate_upload_payload(movie(), {"mediainfo": INFO}, torrent_bytes(tmp_path, "Example.mkv", extra))


@pytest.mark.asyncio
async def test_webrip_needs_settings_and_source(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(type="WEBRIP", source="WEB", base_dir=str(tmp_path))
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True)
    torrent = torrent_bytes(tmp_path, "Example.mkv")
    data = {"mediainfo": INFO}
    assert "source" in tracker.validate_upload_payload(meta, data, torrent)
    assert tracker.validate_upload_payload(meta, data | {"description": "Source: Amazon"}, torrent) is None
    meta.service = "AMZN"
    data.update(await tracker.get_description(meta))
    assert "Source: AMZN" in data["description"]
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    meta.mediainfo["media"]["track"][0].pop("Encoded_Library_Settings")
    assert not await run_tracker_checks(tracker, meta)


@pytest.mark.asyncio
async def test_regular_release_and_automatic_audio_note(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(base_dir=str(tmp_path))
    (tmp_path / "tmp" / meta.uuid).mkdir(parents=True)
    meta.mediainfo["media"]["track"][1].pop("Title")
    data = await tracker.get_description(meta) | {"mediainfo": INFO}
    assert "Audio: " in data["description"]
    torrent = torrent_bytes(tmp_path, "Example.mkv")
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    assert tracker.validate_upload_payload(meta, data | {"description": ""}, torrent)


def test_personal_requirements_and_final_mediainfo(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(personalrelease=True)
    torrent = torrent_bytes(tmp_path, "Example.mkv")
    data = {"mediainfo": INFO, "description": "Source: Studio Blu-ray\nEncode log: x264, CRF 17\nhttps://slow.pics/c/example"}
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    for part in data["description"].splitlines():
        assert tracker.validate_upload_payload(meta, data | {"description": data["description"].replace(part, "")}, torrent)
    for invalid in ("", INFO.replace("rc=crf", "rc=cbr")):
        assert tracker.validate_upload_payload(meta, data | {"mediainfo": invalid}, torrent)


@pytest.mark.asyncio
@pytest.mark.parametrize("tagged", [True, False])
async def test_banned_list_failures_and_known_bans_never_offer_override(tmp_path, monkeypatch, tagged):
    cache = tmp_path / "list.json"
    cache.write_text('{"raw_data":[{"name":"Group","reason":"example"}]}')
    setup = TrackerSetup(CONFIG)
    monkeypatch.setattr(setup, "get_banned_groups", AsyncMock(return_value=cache if tagged else None))
    confirm = Mock(return_value=True)
    monkeypatch.setattr("src.trackersetup.cli_ui.ask_yes_no", confirm)
    meta = movie()
    assert await setup.check_banned_group("LST", [], meta)
    assert meta.tracker_status["LST"]["status_message"]
    confirm.assert_not_called()
    if tagged:
        assert not await setup.check_banned_group("LST", [], movie(tag="-Other"))
        cache.write_text("{")
        assert await setup.check_banned_group("LST", [], movie(tag="-Other"))


@pytest.mark.asyncio
async def test_1440p_needs_confirmed_resolution_mapping():
    meta = movie(type="WEBDL", resolution="1440p")
    assert not await run_tracker_checks(LST(CONFIG), meta)
    assert not await run_tracker_checks(LST({"DEFAULT": {}, "TRACKERS": {"LST": {"resolution_id_1440p": "3"}}}), meta)
    tracker = LST({"DEFAULT": {}, "TRACKERS": {"LST": {"resolution_id_1440p": "999"}}})
    assert await tracker.get_additional_checks(meta)
    assert await tracker.get_resolution_id(meta) == {"resolution_id": "999"}
    assert await tracker.get_resolution_id(meta, "1080p") == {"resolution_id": "3"}


@pytest.mark.asyncio
async def test_hddvd_submits_quick_summary_and_omits_evo_mediainfo(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(type="DISC", is_disc="HDDVD", filelist=[], base_dir=str(tmp_path))
    assert not await run_tracker_checks(tracker, meta)
    report = tmp_path / "tmp" / meta.uuid / "BD_SUMMARY_00.txt"
    report.parent.mkdir(parents=True)
    summary = "QUICK SUMMARY:\nVideo: AVC\nAudio: AC-3"
    report.write_text(summary)
    assert await tracker.get_additional_checks(meta)
    data = await tracker.get_bdinfo(meta) | await tracker.get_mediainfo(meta)
    assert data == {"bdinfo": summary, "mediainfo": ""}
    torrent = torrent_bytes(tmp_path, "HVDVD_TS/MAIN.EVO")
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    assert tracker.validate_upload_payload(meta, {"mediainfo": "EVO"}, torrent)
    assert tracker.validate_upload_payload(meta, {"bdinfo": "Video:\nAudio:"}, torrent)
    assert (await tracker.get_payload_preview(meta)).find("bdinfo") is not None


def test_dvd_and_bluray_use_their_own_fields_and_require_disc_files(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(type="DISC", is_disc="DVD", filelist=[])
    dvd = torrent_bytes(tmp_path / "dvd", "VIDEO_TS/VTS_01_0.IFO", "VIDEO_TS/VTS_01_1.VOB")
    data = {"mediainfo": "Complete name : VTS_01_0.IFO", "description": "[spoiler=VTS_01_1.VOB][code]General\nFormat : MPEG-PS[/code][/spoiler]"}
    assert tracker.validate_upload_payload(meta, data, dvd) is None
    assert tracker.validate_upload_payload(meta, data | {"description": ""}, dvd)
    assert tracker.validate_upload_payload(meta, data | {"mediainfo": "VOB"}, dvd)
    meta.is_disc = "BDMV"
    bd = torrent_bytes(tmp_path / "bd", "BDMV/STREAM/00001.m2ts", "BDMV/PLAYLIST/00001.mpls", "BDMV/CLIPINF/00001.clpi")
    summary = {"bdinfo": "Video: MPEG-4 AVC\nAudio: English / DD"}
    assert tracker.validate_upload_payload(meta, summary, bd) is None
    assert tracker.validate_upload_payload(meta, summary, dvd)
    assert tracker.validate_upload_payload(meta, {"mediainfo": summary["bdinfo"]}, bd)


@pytest.mark.asyncio
async def test_ordinary_upload_reaches_mock_api_with_original_mediainfo(tmp_path, monkeypatch):
    tracker = LST(CONFIG)
    meta = movie(base_dir=str(tmp_path), debug=False)
    job = tmp_path / "tmp" / meta.uuid
    job.mkdir(parents=True)
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(INFO)
    path = job / "BASE.torrent"
    path.write_bytes(torrent_bytes(tmp_path, "Example.mkv"))
    monkeypatch.setattr(tracker.common, "get_base_torrent_path", AsyncMock(return_value=path))
    monkeypatch.setattr(tracker.common, "download_tracker_torrent", AsyncMock())

    def respond(request):
        assert request.method == "POST"
        assert INFO.encode() in request.content
        assert path.read_bytes() in request.content
        return httpx.Response(200, json={"success": True, "data": "https://example.invalid/123.torrent", "message": "ok"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient", lambda **_: client)
    assert await tracker.get_additional_checks(meta)
    assert await tracker.upload(meta)
    assert meta.tracker_status["LST"]["torrent_id"] == "123"


@pytest.mark.asyncio
@pytest.mark.parametrize("unattended", [False, True])
@pytest.mark.parametrize("dupes", [[], ["Other release"]])
async def test_block_cannot_be_overridden_by_skip_dupes(monkeypatch, unattended, dupes):
    helper = UploadHelper(CONFIG)
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(helper, "prompt_yes_no", prompt)
    decision = SlotDecision(Verdict.BLOCK, "Occupied", "LST", date(2026, 12, 22))
    blocked, meta = await helper.dupe_check(dupes, movie(dupe=True, unattended=unattended), "LST", decision)
    assert blocked
    assert meta.tracker_status["LST"]["status_message"] == "Occupied"
    prompt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("dupes", [[], ["Other release"]])
async def test_slot_review_requires_explicit_approval(monkeypatch, dupes):
    helper = UploadHelper(CONFIG)
    prompt = AsyncMock(return_value=True)
    monkeypatch.setattr(helper, "prompt_yes_no", prompt)
    decision = SlotDecision(Verdict.REVIEW, "Verify eligibility", "LST", date(2026, 12, 22))
    assert (await helper.dupe_check(dupes, movie(dupe=True, unattended=True), "LST", decision))[0]
    prompt.assert_not_awaited()
    assert not (await helper.dupe_check(dupes, movie(dupe=True), "LST", decision))[0]
    prompt.assert_awaited_once()
    assert prompt.await_args.kwargs["default"] is False


@pytest.mark.asyncio
async def test_unverified_search_and_new_review_after_wait_stop_upload(monkeypatch):
    helper = AsyncMock()
    assert not await TrackerStatusManager(CONFIG)._proceed_after_search_error("LST", ValueError("invalid"), movie(), helper)
    helper.prompt_yes_no.assert_not_awaited()
    tracker = AsyncMock()
    tracker.search_existing.return_value = [{"name": "Other release", "id": 2}]
    decision = SlotDecision(Verdict.REVIEW, "Verify eligibility", "LST", date(2026, 12, 22))
    monkeypatch.setattr("src.trackerhandle.evaluate_slots", AsyncMock(return_value=decision))
    assert not await recheck_dupes_after_wait(movie(unattended=True), CONFIG, "LST", tracker, "test")


@pytest.mark.asyncio
async def test_sd_search_gets_structured_slot_evidence(monkeypatch):
    tracker = LST(CONFIG)
    meta = movie(resolution="480p", sd=1, type="WEBDL")
    fields = {"provider": "AMZN", "is_3d": 1, "region": "USA", "edition": "Extended", "hdr_dv": "HDR10", "seeders": 0}
    attributes = fields | {"name": "Example 2022 1080p AMZN WEB-DL", "type": "WEB-DL", "resolution": "1080p", "type_id": 4, "resolution_id": 3, "media_info": "Video"}

    def respond(request):
        assert not set(request.url.params).intersection({"types[]", "resolutions[]"})
        page = int(request.url.params.get("page", "1"))
        rows = [{"id": page, "attributes": attributes | {"internal": page == 2}}]
        return httpx.Response(200, json={"data": rows, "meta": {"current_page": page, "last_page": 2}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient", lambda **_: client)
    await tracker.search_existing(meta)
    first, result = meta["LST_title_releases"]
    assert not first["internal"] and result["internal"]
    assert fields.items() <= result.items()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"data": [{}]}, {"data": [], "links": {"next": "next"}}])
async def test_missing_or_truncated_results_are_not_an_empty_slot(monkeypatch, body):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=body)))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient", lambda **_: client)
    with pytest.raises(ValueError):
        await LST(CONFIG).search_existing(movie())


@pytest.mark.asyncio
@pytest.mark.parametrize(("before", "after", "proceed"), [(0, "1", False), ("0", None, False), (0, "0", True), (1, 3, True)])
async def test_wait_rechecks_lost_dead_torrent_exception_but_ignores_live_count_changes(before, after, proceed):
    old = {"name": "Example 2022 1080p AMZN WEB-DL H.264-Other", "id": 42, "size": 9000, "seeders": before}
    meta = movie(type="WEBDL", source="WEB", service="AMZN", video_encode="H.264", initial_dupes={"LST": [old]}, unattended=True)
    tracker = AsyncMock()
    tracker.search_existing.return_value = [old | {"seeders": after}]
    assert await recheck_dupes_after_wait(meta, CONFIG, "LST", tracker, "test") is proceed


@pytest.mark.asyncio
async def test_wait_rechecks_internal_flag_even_when_title_and_size_match():
    old = {"name": "Example 2022 1080p BluRay x264-Other", "size": 9000, "id": 42, "internal": False}
    meta = movie(initial_dupes={"LST": [old]}, unattended=True)
    tracker = AsyncMock()
    tracker.search_existing.return_value = [old | {"internal": True}]
    assert not await recheck_dupes_after_wait(meta, CONFIG, "LST", tracker, "test")
    assert meta["LST_title_releases"][0]["internal"] is True


def test_personal_remux_requires_nonempty_source_and_eac3to_spoiler(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(type="REMUX", personalrelease=True)
    torrent = torrent_bytes(tmp_path, "Example.mkv")
    desc = "Source: Example Studio USA Blu-ray 2022\n[spoiler=eac3to log][code]eac3to v3.36[/code][/spoiler]\nhttps://slow.pics/c/example"
    for invalid in (desc.replace("Example Studio USA Blu-ray 2022", ""), desc.replace("eac3to v3.36", ""), desc.replace("[/spoiler]", "")):
        assert tracker.validate_upload_payload(meta, {"mediainfo": INFO, "description": invalid}, torrent)
    assert tracker.validate_upload_payload(meta, {"mediainfo": INFO, "description": desc}, torrent) is None


@pytest.mark.asyncio
async def test_verified_imdb_id_cannot_be_removed_by_a_saved_edit(tmp_path):
    tracker = LST(CONFIG)
    meta = movie(adult_media=True, imdb_id="1234567")
    helper = AsyncMock()
    helper.prompt_yes_no.return_value = True
    assert await TrackerStatusManager(CONFIG)._run_additional_checks("LST", tracker, meta, helper)
    fields = await tracker.get_imdb(meta) | {"mediainfo": INFO}
    torrent = torrent_bytes(tmp_path, *meta.filelist)
    assert tracker.validate_upload_payload(meta, fields, torrent) is None
    meta.payload_edits = {"LST": {"imdb": "0"}}
    assert tracker.validate_upload_payload(meta, fields | {"imdb": "0"}, torrent)
    assert not (await tracker.get_payload_preview(meta)).find("imdb").editable


@pytest.mark.asyncio
@pytest.mark.parametrize("edits", [{"type_id": "4"}, {"mediainfo": "edited"}, {"description": ""}])
async def test_saved_edits_checked_before_post(tmp_path, monkeypatch, edits):
    tracker = LST(CONFIG)
    meta = movie(type="WEBRIP", source="WEB", payload_edits={"LST": edits})
    path = tmp_path / "base.torrent"
    path.write_bytes(torrent_bytes(tmp_path, "Example.mkv"))
    monkeypatch.setattr(tracker.common, "get_base_torrent_path", AsyncMock(return_value=path))
    fields = {"description": "Source: Amazon", "type_id": "5", "mediainfo": INFO}
    monkeypatch.setattr(tracker, "get_upload_payload", AsyncMock(return_value=(fields, [])))
    post = AsyncMock(side_effect=AssertionError("invalid release reached the API"))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert not await tracker.upload(meta)
    assert meta.tracker_status["LST"]["status_message"]
    post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("main_images", [False, True])
async def test_dvd_set_keeps_each_vob_report_without_extra_screens(tmp_path, main_images):
    tracker = LST({"DEFAULT": {}, "TRACKERS": {"LST": {"multiScreens": 0}}})
    discs = [
        {
            "type": "DVD",
            "name": f"Disc {index}",
            "vob": f"Disc {index}/VIDEO_TS/VTS_01_1.VOB",
            "ifo": f"Disc {index}/VIDEO_TS/VTS_01_0.IFO",
            "vob_mi": f"General\nFormat : MPEG-PS\nDisc {index} VOB",
            "ifo_mi": f"Complete name : Disc {index}/VIDEO_TS/VTS_01_0.IFO",
        }
        for index in (1, 2)
    ]
    images = [{"web_url": "https://example.invalid/main", "raw_url": "https://example.invalid/main.png"}]
    meta = movie(base_dir=str(tmp_path), type="DISC", is_disc="DVD", filelist=[], discs=discs, screens=1, image_list=images if main_images else [])
    meta["new_images_disc_1"] = [{"web_url": "https://example.invalid/extra", "raw_url": "https://example.invalid/extra.png"}]
    job = tmp_path / "tmp" / meta.uuid
    job.mkdir(parents=True)
    (job / "MEDIAINFO_CLEANPATH.txt").write_text(discs[0]["ifo_mi"])
    helper = AsyncMock()
    helper.prompt_yes_no.return_value = True
    assert await TrackerStatusManager(CONFIG)._run_additional_checks("LST", tracker, meta, helper)
    data = await tracker.get_data(meta)
    for disc in discs:
        assert data["description"].count(disc["vob_mi"]) == 1
    assert "example.invalid/extra" not in data["description"]
    assert ("example.invalid/main" in data["description"]) == main_images
    torrent = torrent_bytes(tmp_path, *(disc[key] for disc in discs for key in ("ifo", "vob")))
    assert tracker.validate_upload_payload(meta, data, torrent) is None
    assert tracker.validate_upload_payload(meta, data | {"description": data["description"].replace(discs[1]["vob_mi"], "")}, torrent)
