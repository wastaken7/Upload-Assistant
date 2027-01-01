# ruff: noqa: S101
"""Regression tests for DarkPeers upload rules."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from torf import Torrent

from src.exceptions import TrackerRuleError
from src.meta import Meta
from src.prep import Prep
from src.trackers.UNIT3D.darkpeers import DarkPeers
from src.trackersetup import TrackerSetup
from src.trackerstatus import TrackerStatusManager, run_tracker_checks


def _config(**tracker_config):
    return {"DEFAULT": {"tmdb_api": "test-key"}, "TRACKERS": {"DARKPEERS": tracker_config}}


def _name(meta: Meta) -> str:
    return asyncio.run(DarkPeers(_config()).get_name(meta))["name"]


def test_darkpeers_music_name_uses_required_folder_style():
    meta = Meta(
        category="MUSIC",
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

    assert _name(meta) == "Example Artist - Sample Album (2012) - WEB FLAC 16-44.1"


@pytest.mark.parametrize("hide_header", [None, True, False])
def test_darkpeers_only_includes_audio_spectrograms_for_music(hide_header):
    config = {
        "DEFAULT": {"tmdb_api": "test-key"},
        "TRACKERS": {
            "DARKPEERS": {
                "add_audio_spectrogram": True,
                "audio_spectrogram_header": "[h2]Audio Spectrogram[/h2]",
            }
        },
    }
    if hide_header is not None:
        config["TRACKERS"]["DARKPEERS"]["hide_screenshot_header_if_only_section"] = hide_header
    adapter = DarkPeers(config)
    spectrogram = {"web_url": "https://example.com/page", "raw_url": "https://example.com/spectrogram.png"}

    for category in ("MOVIE", "TV", "BOOK", "GAME"):
        meta = Meta(category=category, audio_spectrogram=True, spectrograms_images=[spectrogram])
        description = asyncio.run(adapter.get_description(meta))["description"]
        assert "Audio Spectrogram" not in description
        assert "spectrogram.png" not in description

    music = Meta(category="MUSIC", audio_spectrogram=True, spectrograms_images=[spectrogram])
    music_description = asyncio.run(adapter.get_description(music))["description"]
    assert ("[h2]Audio Spectrogram[/h2]" in music_description) is (hide_header is False)
    assert "spectrogram.png" in music_description


def test_darkpeers_ebook_name_includes_book_elements():
    meta = Meta(
        category="BOOK",
        author="Example Author",
        title="Fictional Book",
        edition="Revised Edition",
        year=2008,
        type="EPUB",
        isbn="978-0123456472",
        source="RETAIL",
        ocr=True,
    )

    assert _name(meta) == "Example Author - Fictional Book 2008 Revised Edition EPUB 9780123456472 Retail OCR"


def test_darkpeers_audiobook_name_includes_format_bitrate_isbn_and_tag():
    meta = Meta(
        category="BOOK",
        audiobook=True,
        author="Sample Author",
        title="Invented Audiobook",
        year=2011,
        type="MP3",
        audiobook_bitrate=64,
        isbn="978-0-123-45647-2",
        tag="GROUP",
    )

    assert _name(meta) == "Sample Author - Invented Audiobook 2011 MP3 64 9780123456472-GROUP"


def test_darkpeers_book_name_never_uses_publisher_as_author():
    meta = Meta(category="BOOK", publisher="Publisher Name", title="Book Title", year=2026, type="EPUB", isbn="978-0-123456-47-2")

    assert _name(meta) == "Book Title 2026 EPUB 9780123456472"


def test_darkpeers_book_name_preserves_alphanumeric_asin():
    meta = Meta(category="BOOK", author="Author", title="Book Title", year=2026, type="EPUB", asin="B01N5AX3TQ")

    assert _name(meta) == "Author - Book Title 2026 EPUB B01N5AX3TQ"


def _video(**fields):
    defaults = {
        "category": "MOVIE",
        "type": "WEBDL",
        "resolution": "1080p",
        "name": "Film.2026.1080p.WEB-DL-Original",
        "tag": "-Original",
        "language_checked": True,
        "audio_languages": ["English"],
        "screens": 4,
    }
    return Meta(**(defaults | fields))


def _checks(meta: Meta) -> bool:
    return asyncio.run(run_tracker_checks(DarkPeers(_config()), meta))


@pytest.mark.parametrize(
    ("category", "name"),
    [
        ("MOVIE", "Film.2026.1080p.WEB-DL.Dual-Audio-Original"),
        ("TV", "Show.2024.S01E01.1080p.WEB-DL-Original"),
        ("BOOK", "Example.Book.Retail.EPUB-Original"),
        ("MUSIC", "Artist-Album-WEB-2026-Original"),
    ],
)
def test_darkpeers_preserves_original_release_name(category, name):
    meta = Meta(category=category, scene_name=name, name="Generated title", manual_name="Different-Tag")
    assert _name(meta) == name


def test_darkpeers_single_video_uses_source_filename_inside_a_folder():
    path = "C:/media/Unsorted/Film.2026.1080p.WEB-DL-Original.mkv"
    meta = _video(path=str(Path(path).parent), isdir=True, filelist=[path])
    assert _name(meta) == Path(path).stem


@pytest.mark.parametrize(
    ("tag", "release_type"),
    [("EVO", "WEBDL"), ("HDT", "REMUX"), ("BlackTV", "WEBDL"), ("RTBYTES", "WEBDL"), ("SHOWTiME", "WEBDL"), ("TWA", "WEBDL"), ("TWASERiES", "WEBDL")],
)
def test_darkpeers_rejects_missing_bans_and_previous_exceptions(tag, release_type):
    adapter = DarkPeers(_config())
    assert tag in adapter.banned_groups
    assert not _checks(_video(scene_name=f"Film.2026.1080p.WEB-DL-{tag}", type=release_type, tag=f"-{tag}"))


@pytest.mark.asyncio
async def test_darkpeers_does_not_allow_attended_overrides(monkeypatch, tmp_path):
    config = _config()
    adapter = DarkPeers(config)
    helper = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    meta = _video(hardcoded_subs=True, unattended=False)
    assert not await TrackerStatusManager(config)._run_additional_checks("DARKPEERS", adapter, meta, helper)
    helper.prompt_yes_no.assert_not_called()

    cache = tmp_path / "banned.json"
    cache.write_text('{"raw_data":[{"name":"Original","reason":"Example ban"}]}', encoding="utf-8")
    setup = TrackerSetup(config)
    monkeypatch.setattr(setup, "get_banned_groups", AsyncMock(return_value=cache))

    def unexpected_prompt(*_args, **_kwargs):
        pytest.fail("DarkPeers banned groups must not offer an override")

    monkeypatch.setattr("src.trackersetup.cli_ui.ask_yes_no", unexpected_prompt)
    assert await setup.check_banned_group("DARKPEERS", adapter.banned_groups, meta)


@pytest.mark.parametrize(
    "fields",
    [
        {"pre_release": True},
        {"scene_name": "Film.2026.1080p.WEB-DL-EVO", "tag": "-Other"},
        {"scene_name": "Film.2026.1080p.WEB-DL-Original", "tag": "-Other"},
        {"manual_name": "Film.2026.1080p.WEB-DL-Other"},
        {"hardcoded_subs": True},
        {"resolution": "1440p"},
        {"filelist": ["Film.mkv", "Film.srt"]},
        {"filelist": ["Film.part01.rar"]},
        {"filelist": ["Film.s00"]},
        {"category": "BOOK", "type": "EPUB", "filelist": ["Book.zip.001"]},
    ],
)
def test_darkpeers_blocks_invalid_uploads(fields):
    assert not _checks(_video(**fields))


@pytest.mark.parametrize(
    ("audio", "subtitles", "original", "allowed"),
    [
        (["English"], [], "", True),
        (["nb"], [], "ja", True),
        (["Japanese"], ["Swedish"], "ja", True),
        (["Arabic"], ["English", "German"], "ar", True),
        (["Spanish"], ["English"], "ja", False),
        (["Japanese"], [], "ja", False),
    ],
)
def test_darkpeers_video_language_rule(audio, subtitles, original, allowed):
    assert _checks(_video(audio_languages=audio, subtitle_languages=subtitles, original_language=original)) is allowed


@pytest.mark.parametrize(
    ("files", "tv_pack", "expected_episodes", "allowed"),
    [
        (["Show.S01E01.mkv"], False, [], True),
        (["Show.S01E01E02.mkv"], False, [], False),
        (["Show.S01E01-E02.mkv"], False, [], False),
        (["Show.S01E01-02.mkv"], False, [], False),
        (["Show.S01E01.mkv", "Show.S01E02.mkv"], False, [], False),
        (["Show.S01E01.mkv", "Show.S02E01.mkv"], True, [1, 2], False),
        (["Show.S01E01.mkv", "Show.S01E02.mkv"], True, [1, 2, 3], False),
        (["Show.S01E01.mkv", "Show.S01E03.mkv"], True, [1, 2, 3], False),
        (["Show.S01E01.mkv", "Show.S01E02.mkv"], True, [], False),
        (["Show.S01E01.mkv", "Show.S01E02.mkv"], True, [1, 2], True),
    ],
)
def test_darkpeers_allows_one_episode_or_a_complete_season(files, tv_pack, expected_episodes, allowed):
    meta = _video(
        category="TV",
        name="Show.S01",
        season_int=1,
        tv_pack=tv_pack,
        filelist=files,
        path="C:/media/Complete Series/Show.S01",
        tmdb_season_data={"season_number": 1, "episodes": [{"episode_number": episode} for episode in expected_episodes]},
    )
    assert _checks(meta) is allowed


def test_darkpeers_book_language_is_unrestricted_but_author_is_required_unattended():
    fields = {"category": "BOOK", "unattended": True, "name": "Livro", "publisher": "Editora", "type": "EPUB", "isbn": "978-0-123456-47-2", "book_language": "Portuguese"}
    assert _checks(Meta(author="Autor", **fields))
    assert not _checks(Meta(**fields))


@pytest.mark.parametrize(
    ("category", "name", "files", "scene", "allowed"),
    [
        ("GAME", "Game-Original", ["release.r00", "release.rar"], True, True),
        ("GAME", "Game-Original", ["release.rar", "release.r00", "release.s00", "release.s01"], True, True),
        ("GAME", "Game-Original", ["release.rar", "setup.exe"], True, False),
        ("GAME", "Game-Original", ["release.rar"], False, False),
        ("GAME", "Game.REPACK-Original", ["release.rar"], True, False),
        ("GAME", "Game-Original", ["release.iso"], True, False),
        ("GAME", "Game-Voices38", ["release.iso", "release.nfo"], False, True),
        ("GAME", "Game-Voices38", ["release.iso", "release.zip"], False, False),
        ("GAME", "Game.REPACK-Voices38", ["release.iso"], False, False),
        ("SOFTWARE", "App-Original", ["release.rar"], True, True),
        ("SOFTWARE", "App-Voices38", ["release.iso"], False, False),
    ],
)
def test_darkpeers_archive_rules_for_games_and_software(category, name, files, scene, allowed):
    meta = Meta(
        category=category,
        name=name,
        platform="pc",
        scene=scene,
        scene_nfo_file=Path("release.nfo") if scene else None,
        filelist=files,
        description="Installation instructions: mount and install.",
    )
    assert _checks(meta) is allowed


@pytest.mark.asyncio
async def test_darkpeers_software_routes_through_game_preparation_only_to_supported_trackers():
    config = _config(api_key="test")
    config["TRACKERS"]["FILEIPLAY"] = {"api_key": "test"}
    meta = Meta(manual_category="software", platform="mac", trackers=["DARKPEERS", "FILEIPLAY"])
    meta.category = await Prep.get_cat(SimpleNamespace(), "", meta)
    assert meta.category == "GAME"
    TrackerSetup(config).filter_unsupported_trackers(meta)
    assert meta.trackers == ["DARKPEERS"]
    adapter = DarkPeers(config)
    assert await adapter.get_category_id(meta) == {"category_id": "5"}
    assert await adapter.get_type_id(meta) == {"type_id": "11"}


def _torrent(tmp_path, paths):
    root = tmp_path / "release"
    for name in paths:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test data")
    torrent = Torrent(root, trackers=["https://example.org/announce"], private=True)
    assert torrent.generate()
    torrent_path = tmp_path / "base.torrent"
    torrent.write(torrent_path)
    return torrent_path


def _images(count):
    return [{"raw_url": f"https://example.org/image/{index}.png", "web_url": f"https://example.org/view/{index}"} for index in range(count)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "accepted"), [(0, False), (2, False), (3, True), (6, True), (8, True)])
async def test_darkpeers_checks_actual_screenshots_and_fixed_width(tmp_path, count, accepted):
    adapter = DarkPeers(_config(thumbnail_size=500, tag_overrides={"Original": {"thumbnail_size": 250}}))
    meta = _video(screens=8, image_list=_images(count))
    fields = await adapter.get_payload_preview(meta)
    assert fields.tracker == "DARKPEERS"
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    assert data["description"].count("[img=350]") == min(count, 6)
    assert "[img=500]" not in data["description"]
    torrent = _torrent(tmp_path, ["Film.mkv"]).read_bytes()
    assert (adapter.validate_upload_payload(meta, data, torrent) is None) is accepted


@pytest.mark.asyncio
async def test_darkpeers_blocks_invalid_final_payload_before_post(monkeypatch, tmp_path):
    adapter = DarkPeers(_config(modq=False, allow_ext_subtitles=True))
    meta = _video(screens=3, image_list=_images(3))
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    assert data["mod_queue_opt_in"] == "1"
    torrent = _torrent(tmp_path, ["Film.mkv", "Film.srt"])
    monkeypatch.setattr(adapter, "get_upload_payload", AsyncMock(return_value=(data, [])))
    resolve = AsyncMock(return_value=torrent)
    monkeypatch.setattr(adapter.common, "get_base_torrent_path", resolve)
    post = AsyncMock(side_effect=AssertionError("Upload must stop before POST"))
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient.post", post)
    assert not await adapter.upload(meta)
    post.assert_not_called()
    assert resolve.await_args.args[2] == {}
    assert "only contain video files" in meta.tracker_status["DARKPEERS"]["status_message"]


@pytest.mark.asyncio
async def test_darkpeers_final_title_modq_and_screenshot_edits_are_checked(tmp_path):
    adapter = DarkPeers(_config())
    meta = _video(screens=3, image_list=_images(3))
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    torrent = _torrent(tmp_path, ["Film.mkv"]).read_bytes()

    assert adapter.validate_upload_payload(meta, data, torrent) is None
    cover = "[url=https://example.org/poster][img=500]https://example.org/poster.png[/img][/url]"
    assert adapter.validate_upload_payload(meta, data | {"description": cover + "\n\n" + data["description"]}, torrent) is None
    for edit in (
        {"name": "Film-Other"},
        {"mod_queue_opt_in": "0"},
        {"category_id": "5"},
        {"type_id": "9"},
        {"description": data["description"].replace("[img=350]", "[img=500]")},
        {"description": data["description"] + "[url=https://example.org/extra][img=350]https://example.org/extra.png[/img][/url]"},
    ):
        assert adapter.validate_upload_payload(meta, data | edit, torrent)


@pytest.mark.asyncio
async def test_darkpeers_valid_upload_posts_original_name_and_nfo_separately(monkeypatch, tmp_path):
    adapter = DarkPeers(_config())
    meta = _video(base_dir=str(tmp_path), uuid="job", debug=False, image_list=_images(4), tracker_status={"DARKPEERS": {"upload": True}})
    torrent = _torrent(tmp_path, ["Film.mkv"])
    upload_dir = tmp_path / "tmp" / meta.uuid
    upload_dir.mkdir(parents=True)
    (upload_dir / "MEDIAINFO_CLEANPATH.txt").write_text("MediaInfo report", encoding="utf-8")
    (upload_dir / "film.nfo").write_bytes(b"Original NFO")
    monkeypatch.setattr(adapter.common, "get_base_torrent_path", AsyncMock(return_value=torrent))
    download = AsyncMock()
    monkeypatch.setattr(adapter.common, "download_tracker_torrent", download)
    response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"success": True, "data": "https://example.org/123.fixture"})
    post = AsyncMock(return_value=response)
    monkeypatch.setattr("src.trackers.UNIT3D.httpx.AsyncClient.post", post)
    monkeypatch.setattr(adapter, "observe_api_key_expiry", lambda *_args: None)

    assert await adapter.upload(meta)
    assert post.await_count == 1
    request = post.await_args.kwargs
    assert request["data"]["name"] == meta.name
    assert request["data"]["mod_queue_opt_in"] == "1"
    assert request["data"]["description"].count("[img=350]") == 4
    assert dict(request["files"])["nfo"][1] == b"Original NFO"
    download.assert_awaited_once()


@pytest.mark.parametrize("resolution", ["540p", "8640p"])
def test_darkpeers_uploads_non_standard_resolutions_as_other(resolution: str):
    meta = Meta(category="TV", resolution=resolution)
    adapter = DarkPeers({"DEFAULT": {"tmdb_api": "test-key"}, "TRACKERS": {"DARKPEERS": {}}})

    assert asyncio.run(adapter.validate_video_resolution(meta)) is True
    assert asyncio.run(adapter.get_resolution_id(meta)) == {"resolution_id": "10"}


@pytest.mark.parametrize("resolution", ["1440p", "OTHER", ""])
def test_darkpeers_rejects_mislabelled_and_unknown_resolutions(resolution: str):
    meta = Meta(category="TV", resolution=resolution)
    adapter = DarkPeers({"DEFAULT": {"tmdb_api": "test-key"}, "TRACKERS": {"DARKPEERS": {}}})

    with pytest.raises(TrackerRuleError, match="does not support"):
        asyncio.run(adapter.validate_video_resolution(meta))


def test_darkpeers_360p_returns_false_for_attended_confirmation():
    meta = Meta(category="TV", resolution="360p")
    adapter = DarkPeers({"DEFAULT": {"tmdb_api": "test-key"}, "TRACKERS": {"DARKPEERS": {}}})

    assert asyncio.run(adapter.validate_video_resolution(meta)) is False


@pytest.mark.parametrize("disc", ["BDMV", "DVD"])
def test_tv_disc_uses_season_labels_without_episode_files(disc):
    meta = _video(category="TV", type="DISC", is_disc=disc, name="Show.S01.COMPLETE.BLURAY-Original", season_int=1, tv_pack=True, filelist=[])
    meta.discs = [{"name": "Show.S01.Disc1"}, {"name": "Show.S01.Disc2"}]
    assert _checks(meta)
    meta.discs.append({"name": "Show.S02.Disc1"})
    assert not _checks(meta)
    meta.path = "Show"
    meta.discs = [{"name": "Disc 1", "path": f"Show/Season {n}/Disc 1/BDMV"} for n in (1, 2)]
    assert not _checks(meta)
    meta.discs = []
    meta.name = "Show.S01-S03.COMPLETE.BLURAY-Original"
    assert not _checks(meta)
    meta.name = "Show.COMPLETE.BLURAY-Original"
    assert not _checks(meta)


@pytest.mark.parametrize(
    ("filename", "tag"),
    [
        ("Show - S01E01 - 1999.mkv", ""),
        ("Show.S01E01.-.24.Hours.1080p-Original.mkv", "-Original"),
        ("S1m0ne.S02E01.1080p-Original.mkv", "-Original"),
        ("Show.S02E01.1080p-S1N.mkv", "-S1N"),
        ("Show.S02E01.AWS.S3.1080p-Original.mkv", "-Original"),
    ],
)
def test_tv_episode_titles_and_groups_are_not_ranges(filename, tag):
    assert _checks(_video(category="TV", name=Path(filename).stem, filelist=[filename], path=filename, tag=tag))


def test_tv_season_folder_uses_consistent_episode_tags():
    meta = _video(
        category="TV",
        path="Show - Season 1",
        name="Show.S01",
        tag="-NTb",
        tv_pack=True,
        season_int=1,
        filelist=["Show.S01E01.1080p-NTb.mkv", "Show.S01E02.1080p-NTb.mkv"],
        tmdb_season_data={"season_number": 1, "episodes": [{"episode_number": 1}, {"episode_number": 2}]},
    )
    assert _checks(meta)
    meta.tag = "-Override"
    assert not _checks(meta)


@pytest.mark.parametrize("category", ["GAME", "SOFTWARE"])
@pytest.mark.parametrize("location", ["listed", "source", "tmp", "loaded"])
def test_scene_local_nfo_without_download(tmp_path, category, location):
    source = tmp_path / "Release-Original"
    source.mkdir()
    meta = Meta(
        category=category,
        platform="pc",
        scene=True,
        nfo=True,
        scene_nfo_file=None,
        filelist=["release.rar"],
        description="Installation instructions: mount and install.",
        path=str(source),
        base_dir=str(tmp_path),
        uuid="test",
    )
    assert not _checks(meta)
    if location == "listed":
        meta.filelist.append("release.NFO")
    elif location == "loaded":
        meta.description_nfo_content = "Install the release."
    else:
        directory = source if location == "source" else tmp_path / "tmp" / "test"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "release.NFO").write_text("Install the release.")
    assert _checks(meta)
    meta.scene = False
    assert not _checks(meta)


@pytest.mark.asyncio
async def test_darkpeers_gallery_precedes_both_signatures(tmp_path):
    adapter = DarkPeers(_config(custom_signature="Custom footer"))
    meta = _video(screens=3, image_list=_images(3), ua_signature="UA footer")
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    description = data["description"]
    assert description.rindex("[img=350]") < description.index("Custom footer") < description.index("UA footer")
    assert adapter.validate_upload_payload(meta, data, _torrent(tmp_path, ["Film.mkv"]).read_bytes()) is None


@pytest.mark.asyncio
async def test_darkpeers_multi_disc_bdmv_preserves_later_bdinfo_and_gallery(tmp_path):
    upload_dir = tmp_path / "tmp" / "multidisc"
    upload_dir.mkdir(parents=True)
    summary_0 = "Disc Title: Example Film Disc 1\nPlaylist: 00800.MPLS"
    summary_1 = "Disc Title: Example Film Disc 2\nPlaylist: 00801.MPLS"
    (upload_dir / "BD_SUMMARY_00.txt").write_text(summary_0, encoding="utf-8")
    (upload_dir / "BD_SUMMARY_01.txt").write_text(summary_1, encoding="utf-8")

    config = {"DEFAULT": {"tmdb_api": "test-key", "multiScreens": 2}, "TRACKERS": {"DARKPEERS": {}}}
    adapter = DarkPeers(config)
    meta = _video(
        base_dir=str(tmp_path),
        uuid="multidisc",
        type="DISC",
        is_disc="BDMV",
        bdinfo={"label": "DISC_1"},
        discs=[
            {"type": "BDMV", "name": "Film.Disc1", "summary": summary_0},
            {"type": "BDMV", "name": "Film.Disc2", "summary": summary_1},
        ],
        screens=3,
        image_list=_images(3),
        new_images_disc_1=[{"raw_url": "https://example.org/disc2.png", "web_url": "https://example.org/view/disc2"}],
        filelist=[],
    )
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_bdinfo(meta))
    data.update(await adapter.get_description(meta))

    assert data["bdinfo"] == summary_0
    assert summary_0 not in data["description"]
    assert "[spoiler=Film.Disc2][code]" in data["description"]
    assert summary_1 in data["description"]
    assert "disc2.png" not in data["description"]
    assert data["description"].count("[img=350]") == 3

    torrent = _torrent(tmp_path, ["Disc1/BDMV/index.bdmv", "Disc2/BDMV/index.bdmv"]).read_bytes()
    assert adapter.validate_upload_payload(meta, data, torrent) is None

    # Also preserves BD_SUMMARY_01.txt from disk when disc summary is not preloaded in meta.discs.
    meta_from_disk = _video(
        base_dir=str(tmp_path),
        uuid="multidisc",
        type="DISC",
        is_disc="BDMV",
        bdinfo={"label": "DISC_1"},
        discs=[{"type": "BDMV", "name": "Film.Disc1"}, {"type": "BDMV", "name": "Film.Disc2"}],
        screens=3,
        image_list=_images(3),
        filelist=[],
    )
    disk_desc = (await adapter.get_description(meta_from_disk))["description"]
    assert summary_1 in disk_desc
    assert "[spoiler=Film.Disc2][code]" in disk_desc


@pytest.mark.asyncio
async def test_darkpeers_allows_non_gallery_350px_logo_cover_and_signature(tmp_path):
    adapter = DarkPeers(
        _config(
            add_logo=True,
            logo_size=350,
            custom_signature="[center][img=350]https://example.org/sig.png[/img][/center]",
        )
    )
    meta = _video(screens=3, image_list=_images(3), logo="https://example.org/logo.png")
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    torrent = _torrent(tmp_path, ["Film.mkv"]).read_bytes()

    assert "[img=350]https://example.org/logo.png[/img]" in data["description"]
    assert "[img=350]https://example.org/sig.png[/img]" in data["description"]
    assert data["description"].count("[img=350]") == 5
    assert adapter.validate_upload_payload(meta, data, torrent) is None

    cover = "[url=https://example.org/poster][img=350]https://example.org/poster.png[/img][/url]"
    assert adapter.validate_upload_payload(meta, data | {"description": cover + "\n\n" + data["description"]}, torrent) is None

    # Gallery tampering must still be rejected even with non-gallery [img=350] tags present.
    gallery_extra = data["description"].replace(
        "https://example.org/image/2.png[/img][/url][/center]",
        "https://example.org/image/2.png[/img][/url]\n[url=https://example.org/extra][img=350]https://example.org/extra.png[/img][/url][/center]",
    )
    gallery_wrong_width = data["description"].replace("https://example.org/image/1.png", "X").replace("[img=350]X", "[img=500]https://example.org/image/1.png")
    gallery_missing = data["description"].replace("\n[url=https://example.org/view/2][img=350]https://example.org/image/2.png[/img][/url]", "")
    for bad_desc in (gallery_extra, gallery_wrong_width, gallery_missing):
        assert adapter.validate_upload_payload(meta, data | {"description": bad_desc}, torrent)


@pytest.mark.asyncio
async def test_darkpeers_allows_attended_override_for_confirmation_checks_only(monkeypatch):
    monkeypatch.setattr("src.trackerstatus.sys.stdin", SimpleNamespace(closed=False, isatty=lambda: False))
    config = _config()
    adapter = DarkPeers(config)
    manager = TrackerStatusManager(config)

    # Uncertain confirmation check (_missing_required): overridable in attended mode, blocked unattended.
    book_missing_author = Meta(
        category="BOOK",
        name="Example.Book.EPUB",
        publisher="Publisher",
        type="EPUB",
        isbn="978-0-123456-47-2",
        unattended=False,
    )
    assert await adapter.get_additional_checks(book_missing_author) is False
    helper = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    assert await manager._run_additional_checks("DARKPEERS", adapter, book_missing_author, helper)
    helper.prompt_yes_no.assert_awaited_once()

    helper_decline = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=False))
    assert not await manager._run_additional_checks("DARKPEERS", adapter, book_missing_author, helper_decline)
    helper_decline.prompt_yes_no.assert_awaited_once()

    helper_unattended = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    book_missing_author.unattended = True
    assert not await manager._run_additional_checks("DARKPEERS", adapter, book_missing_author, helper_unattended)
    helper_unattended.prompt_yes_no.assert_not_called()

    # 360p video (_confirm): overridable in attended mode, blocked unattended.
    video_360p = _video(resolution="360p", unattended=False)
    assert await adapter.get_additional_checks(video_360p) is False
    helper_360p = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    assert await manager._run_additional_checks("DARKPEERS", adapter, video_360p, helper_360p)
    helper_360p.prompt_yes_no.assert_awaited_once()

    # RAR'd game missing installation instructions: overridable in attended mode.
    game_missing_instructions = Meta(
        category="GAME",
        name="Game-Original",
        platform="pc",
        scene=True,
        scene_nfo_file=Path("release.nfo"),
        filelist=["release.rar", "release.r00", "release.s00"],
        description="Game overview only.",
        unattended=False,
    )
    assert await adapter.get_additional_checks(game_missing_instructions) is False
    helper_game = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    assert await manager._run_additional_checks("DARKPEERS", adapter, game_missing_instructions, helper_game)
    helper_game.prompt_yes_no.assert_awaited_once()

    # Hard checks raise TrackerRuleError and skip without prompting in attended mode.
    bad_book = Meta(category="BOOK", name="Bad.Book", type="EXE", unattended=False)
    with pytest.raises(TrackerRuleError, match="does not support EXE book format"):
        await adapter.get_additional_checks(bad_book)
    helper_hard = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    assert not await manager._run_additional_checks("DARKPEERS", adapter, bad_book, helper_hard)
    assert "does not support EXE book format" in bad_book.tracker_status["DARKPEERS"]["status_message"]
    helper_hard.prompt_yes_no.assert_not_called()

    hard_video = _video(hardcoded_subs=True, unattended=False)
    with pytest.raises(TrackerRuleError, match="hardcoded subtitles"):
        await adapter.get_additional_checks(hard_video)
    assert not await manager._run_additional_checks("DARKPEERS", adapter, hard_video, helper_hard)
    assert "hardcoded subtitles" in hard_video.tracker_status["DARKPEERS"]["status_message"]
    helper_hard.prompt_yes_no.assert_not_called()

    bad_music = Meta(
        category="MUSIC",
        format="FLAC",
        name="Artist - Album (2024) - WEB FLAC 16-44.1",
        music_release={
            "fields": {
                "artist": {"value": "Artist"},
                "album": {"value": "Album"},
                "release_year": {"value": "2024"},
                "media": {"value": "WEB"},
            },
            "tracks": [
                {
                    "path": "/music/bad_track.flac",
                    "relative_path": "bad_track.flac",
                    "format": "FLAC",
                    "codec": "FLAC",
                    "bit_depth": 16,
                    "sample_rate": 44100,
                    "track_number": 1,
                    "title": "Song",
                    "artist": "Artist",
                    "album": "Album",
                }
            ],
        },
        unattended=False,
    )
    with pytest.raises(TrackerRuleError, match="music filename must include a track number and title"):
        await adapter.get_additional_checks(bad_music)
    assert not await manager._run_additional_checks("DARKPEERS", adapter, bad_music, helper_hard)
    assert "music filename must include a track number and title" in bad_music.tracker_status["DARKPEERS"]["status_message"]
    helper_hard.prompt_yes_no.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["MOVIE", "TV"])
async def test_darkpeers_rejects_video_iso_consistently_in_preflight_and_payload(monkeypatch, tmp_path, category):
    monkeypatch.setattr("src.trackerstatus.sys.stdin", SimpleNamespace(closed=False, isatty=lambda: False))
    config = _config()
    adapter = DarkPeers(config)
    manager = TrackerStatusManager(config)
    meta = _video(
        category=category,
        type="DISC",
        is_disc="ISO",
        name="Show.S01.COMPLETE.BLURAY-Original" if category == "TV" else "Film.2026.COMPLETE.BLURAY-Original",
        season_int=1 if category == "TV" else 0,
        tv_pack=category == "TV",
        filelist=[],
        screens=3,
        image_list=_images(3),
        unattended=False,
    )

    with pytest.raises(TrackerRuleError, match="raw ISO"):
        await adapter.get_additional_checks(meta)

    helper = SimpleNamespace(prompt_yes_no=AsyncMock(return_value=True))
    assert not await manager._run_additional_checks("DARKPEERS", adapter, meta, helper)
    helper.prompt_yes_no.assert_not_called()
    assert "raw ISO" in meta.tracker_status["DARKPEERS"]["status_message"]

    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    torrent = _torrent(tmp_path, ["Film.iso"]).read_bytes()
    payload_error = adapter.validate_upload_payload(meta, data, torrent)
    assert payload_error is not None
    assert "extracted BDMV, DVD, or HD-DVD" in payload_error
    assert "subtitles and NFOs" not in payload_error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("disc_type", "disc_file"),
    [
        ("BDMV", "BDMV/index.bdmv"),
        ("DVD", "VIDEO_TS/VTS_01_1.VOB"),
        ("HDDVD", "HVDVD_TS/FEATURE_1.EVO"),
    ],
)
async def test_darkpeers_accepts_extracted_video_disc_structures(tmp_path, disc_type, disc_file):
    adapter = DarkPeers(_config())
    meta = _video(type="DISC", is_disc=disc_type, filelist=[], screens=3, image_list=_images(3))
    assert await adapter.get_additional_checks(meta) is True
    data = await adapter.get_data(meta, preview=True)
    data.update(await adapter.get_description(meta))
    torrent = _torrent(tmp_path, [disc_file]).read_bytes()
    assert adapter.validate_upload_payload(meta, data, torrent) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("screens", [0, 1, 2])
async def test_darkpeers_rejects_fewer_than_three_screens_in_preflight(screens):
    adapter = DarkPeers(_config())
    for category in ("MOVIE", "TV"):
        meta = _video(
            category=category,
            name="Show.S01E01.1080p.WEB-DL-Original" if category == "TV" else "Film.2026.1080p.WEB-DL-Original",
            filelist=["Show.S01E01.mkv"] if category == "TV" else ["Film.mkv"],
            screens=screens,
        )
        with pytest.raises(TrackerRuleError, match="at least 3 screenshots"):
            await adapter.get_additional_checks(meta)


@pytest.mark.asyncio
async def test_darkpeers_allows_three_or_more_screens_and_ignores_screens_for_non_video():
    adapter = DarkPeers(_config())
    assert await adapter.get_additional_checks(_video(screens=3)) is True
    assert await adapter.get_additional_checks(_video(screens=8)) is True

    book = Meta(
        category="BOOK",
        name="Example.Book.EPUB",
        author="Author",
        publisher="Publisher",
        type="EPUB",
        isbn="978-0-123456-47-2",
        screens=0,
    )
    assert await adapter.get_additional_checks(book) is True
