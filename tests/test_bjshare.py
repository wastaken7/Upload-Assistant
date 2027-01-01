import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bs4 import BeautifulSoup
from PIL import Image

from src.meta import Meta
from src.screenshot_manifest import register
from src.trackers.GAZELLE.bjshare import BJShare


class FakeResponse:
    url = "https://bj-share.info/series.php?id=1"
    text = '<a href="logout.php?auth=abcdef"></a><div class="main_column"></div>'

    def raise_for_status(self):
        pass


class FakeSearchResponse(FakeResponse):
    text = '<a href="logout.php?auth=abcdef"></a><table id="torrent_table"></table>'


def test_get_screenshots_converts_webp_to_png(tmp_path: Path) -> None:
    screenshots = tmp_path / "tmp" / "release" / "screenshots"
    screenshots.mkdir(parents=True)
    screenshot = screenshots / "Example-0.webp"
    Image.new("RGB", (2, 2), "red").save(screenshot, format="WEBP")
    screenshot = register(tmp_path, "release", [screenshot], "main")[0]
    uploaded: list[tuple[bytes, str]] = []
    tracker = object.__new__(BJShare)

    async def fake_img_host(image_bytes: bytes, filename: str) -> str:
        uploaded.append((image_bytes, filename))
        return "https://img.example/release-0.png"

    tracker.img_host = fake_img_host
    result = asyncio.run(tracker.get_screenshots(Meta({"base_dir": str(tmp_path), "uuid": "release"})))

    assert result == ["https://img.example/release-0.png"]  # noqa: S101
    assert uploaded[0][1] == f"{screenshot.stem}.png"  # noqa: S101
    assert uploaded[0][0].startswith(b"\x89PNG\r\n\x1a\n")  # noqa: S101


def test_get_screenshots_falls_back_to_common_host_for_failed_local_upload(tmp_path: Path) -> None:
    screenshots = tmp_path / "tmp" / "release" / "screenshots"
    screenshots.mkdir(parents=True)
    paths = []
    for index in range(2):
        path = screenshots / f"Example-{index}.png"
        Image.new("RGB", (2, 2), "red").save(path, format="PNG")
        paths.append(path)
    first, second = register(tmp_path, "release", paths, "main")
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"

    async def fake_img_host(_image_bytes: bytes, filename: str) -> str | None:
        return None if filename == second.name else "https://tracker.example/first.png"

    tracker.img_host = fake_img_host
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            "image_list": [
                {"raw_url": "https://common.example/first.png", "local_file_path": str(first)},
                {"raw_url": "https://common.example/second.png", "local_file_path": str(second)},
            ],
        }
    )

    result = asyncio.run(tracker.get_screenshots(meta))

    assert sorted(result) == ["https://common.example/second.png", "https://tracker.example/first.png"]  # noqa: S101


def test_get_screenshots_falls_back_by_the_hosted_source_file_name(tmp_path: Path) -> None:
    screenshots = tmp_path / "tmp" / "release" / "screenshots"
    screenshots.mkdir(parents=True)
    path = screenshots / "Example-0.png"
    Image.new("RGB", (2, 2), "red").save(path, format="PNG")
    (registered,) = register(tmp_path, "release", [path], "main")
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"

    async def failing_img_host(_image_bytes: bytes, _filename: str) -> None:
        return None

    tracker.img_host = failing_img_host
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            # Main screenshot hosting records the file name as source_file.
            "image_list": [{"raw_url": "https://common.example/other.png"}, {"raw_url": "https://common.example/same.png", "source_file": registered.name}],
        }
    )

    assert asyncio.run(tracker.get_screenshots(meta)) == ["https://common.example/same.png"]  # noqa: S101


def _bjshare_for_description(monkeypatch, generated: list[dict]) -> BJShare:
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    tracker.config = {"DEFAULT": {}, "TRACKERS": {"BJSHARE": {}}}
    tracker.preview_only = False
    tracker.episode_tmdb_data = {}

    async def fake_generator(_self, _meta, **kwargs):
        generated.append(kwargs)
        signature = kwargs["signature"] if kwargs.get("ua_signature", True) else ""
        return "\n".join(part for part in ("Ficha técnica", signature) if part)

    monkeypatch.setattr("src.trackers.GAZELLE.bjshare.DescriptionBuilder.general_description_generator", fake_generator)
    return tracker


def _register_sheet(tmp_path: Path, name: str) -> Path:
    screenshots = tmp_path / "tmp" / "release" / "screenshots"
    screenshots.mkdir(parents=True, exist_ok=True)
    path = screenshots / name
    path.write_bytes(b"sheet")
    (registered,) = register(tmp_path, "release", [path], "main", details={str(path): {"kind": "xxx_contact_sheet"}})
    return registered


def test_description_links_animated_sheets_above_the_signature(tmp_path: Path, monkeypatch) -> None:
    generated: list[dict] = []
    tracker = _bjshare_for_description(monkeypatch, generated)
    sheet = _register_sheet(tmp_path, "sheet.webp")
    second_sheet = _register_sheet(tmp_path, "second.webp")
    frame = tmp_path / "tmp" / "release" / "screenshots" / "frame.webp"
    frame.write_bytes(b"frame")
    (frame,) = register(tmp_path, "release", [frame], "main")
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            "category": "XXX",
            "ua_name": "Upload Assistant",
            "current_version": "v1",
            "image_list": [
                {"raw_url": "https://common.example/frame.webp", "source_file": frame.name},
                {"raw_url": "https://common.example/sheet.webp", "source_file": sheet.name},
                {"raw_url": "https://common.example/second.webp", "source_file": second_sheet.name},
            ],
        }
    )

    description = asyncio.run(tracker.build_description(meta))

    lines = description.splitlines()
    assert lines[0] == "Ficha técnica"  # noqa: S101
    # One centered block holds every sheet.
    assert lines[1:3] == ["[align=center][img]https://common.example/sheet.webp[/img]", "[img]https://common.example/second.webp[/img][/align]"]  # noqa: S101
    assert lines[3].startswith("[align=right][url=https://github.com/wastaken7/Upload-Assistant]")  # noqa: S101
    assert "frame.webp" not in description  # noqa: S101
    assert generated[0]["ua_signature"] is False  # noqa: S101


def test_debug_description_file_holds_the_linked_sheets(tmp_path: Path, monkeypatch) -> None:
    tracker = _bjshare_for_description(monkeypatch, [])
    sheet = _register_sheet(tmp_path, "sheet.webp")
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            "category": "XXX",
            "debug": True,
            "ua_name": "Upload Assistant",
            "current_version": "v1",
            "image_list": [{"raw_url": "https://common.example/sheet.webp", "source_file": sheet.name}],
        }
    )

    description = asyncio.run(tracker.build_description(meta))

    saved = (tmp_path / "tmp" / "release" / "[BJSHARE]DESCRIPTION.txt").read_text(encoding="utf-8")
    assert saved == description  # noqa: S101
    assert "[img]https://common.example/sheet.webp[/img]" in saved  # noqa: S101


@pytest.mark.parametrize(("category", "sheet_name"), [("XXX", "sheet.png"), ("MOVIE", "sheet.webp")])
def test_description_is_unchanged_without_an_animated_xxx_sheet(tmp_path: Path, monkeypatch, category: str, sheet_name: str) -> None:
    generated: list[dict] = []
    tracker = _bjshare_for_description(monkeypatch, generated)
    sheet = _register_sheet(tmp_path, sheet_name)
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            "category": category,
            "ua_name": "Upload Assistant",
            "current_version": "v1",
            "image_list": [{"raw_url": f"https://common.example/{sheet_name}", "source_file": sheet.name}],
        }
    )

    description = asyncio.run(tracker.build_description(meta))

    assert "[img]" not in description  # noqa: S101
    assert generated[0]["ua_signature"] is True  # noqa: S101


def test_get_screenshots_keeps_common_host_links_when_rehosting_fails(tmp_path: Path) -> None:
    class FailingSession:
        async def get(self, _url, **_kwargs):
            raise httpx.ConnectError("offline")

    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    tracker.session = FailingSession()
    urls = ["https://common.example/menu.png", "https://common.example/first.png", "https://common.example/second.png"]
    meta = Meta(
        {
            "base_dir": str(tmp_path),
            "uuid": "release",
            "menu_images": [{"raw_url": urls[0]}],
            "image_list": [{"raw_url": urls[1]}, {"raw_url": urls[2]}],
        }
    )

    assert asyncio.run(tracker.get_screenshots(meta)) == urls  # noqa: S101


def test_get_cover_falls_back_to_tmdb_link_when_image_host_fails() -> None:
    class PosterSession:
        async def get(self, _url, **_kwargs):
            return SimpleNamespace(raise_for_status=lambda: None, content=b"poster")

    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    tracker.session = PosterSession()
    tracker.main_tmdb_data = {"poster_path": "/poster.jpg"}

    async def failing_img_host(_image_bytes: bytes, _filename: str) -> None:
        return None

    tracker.img_host = failing_img_host

    assert asyncio.run(tracker.get_cover(Meta({"category": "MOVIE"}))) == "https://image.tmdb.org/t/p/w500/poster.jpg"  # noqa: S101


class FakeSession:
    def __init__(self, response=None):
        self.calls: list[dict[str, str]] = []
        self.cookies = None
        self.response = response or FakeResponse()

    async def get(self, _url, *, params, follow_redirects):
        assert follow_redirects  # noqa: S101
        self.calls.append(params)
        return self.response


class FakeCookieValidator:
    async def load_session_cookies(self, _meta, _tracker):
        return None


def audio_search(category, upload_audio, header_html, *, season=1, tv_pack=True, episode=2, unattended=True, torrent_rows=None):
    tracker = object.__new__(BJShare)
    response = FakeResponse()
    if torrent_rows is None:
        torrent_rows = '<tr id="torrent123" data-torrentname="Fictional.Adventure.S01.1080p-Example"><td class="number_column nobr">1 GiB</td></tr>'
    response.text = f'<a href="logout.php?auth=abcdef"></a><div class="main_column"><table class="torrent_table details">{header_html}{torrent_rows}</table></div>'
    tracker.session = FakeSession(response)
    tracker.cookie_validator = FakeCookieValidator()
    tracker.config = {"TRACKERS": {"BJSHARE": {"internal": True, "internal_groups": ["Mine"]}}}
    meta = SimpleNamespace(
        tag="-Example",
        category=category,
        title="Fictional Adventure",
        imdb_tt="tt999999999",
        tmdb_id="",
        language_checked=True,
        audio_languages={
            "Legendado": ["English"],
            "Dublado": ["Portuguese"],
            "Dual Áudio": ["English", "Portuguese"],
            "Nacional": ["Portuguese"],
        }[upload_audio],
        original_language="pt" if upload_audio == "Nacional" else "en",
        is_disc="",
        season_int=season,
        tv_pack=tv_pack,
        episode_int=0 if tv_pack else episode,
        skipping=None,
        unattended=unattended,
        unattended_confirm=False,
    )
    return tracker, meta


def audio_header(category, audio, *, season_class="season_01"):
    label = audio if category == "TV" else {"Dual Áudio": "Torrents Dual Áudios", "Legendado": "Torrents Legendados", "Dublado": "Torrents Dublados"}[audio]
    return f'<tr><td class="audio_header {season_class}"><strong>{label}</strong></td></tr>'


@pytest.mark.parametrize("category", ["MOVIE", "TV"])
@pytest.mark.parametrize("upload_audio", ["Legendado", "Dublado", "Dual Áudio", "Nacional"])
@pytest.mark.parametrize("existing_audio", ["Dual Áudio", "Legendado", "Dublado"])
def test_search_existing_audio_rules(category, upload_audio, existing_audio):
    tracker, meta = audio_search(category, upload_audio, audio_header(category, existing_audio))

    dupes = asyncio.run(tracker.search_existing(meta))

    blocked = (upload_audio == "Legendado" and existing_audio in ("Dual Áudio", "Dublado")) or (upload_audio == "Dublado" and existing_audio in ("Dual Áudio", "Legendado"))
    assert meta.skipping == ("BJSHARE" if blocked else None)  # noqa: S101
    assert [dupe["id"] for dupe in dupes] == ([] if blocked else ["123"])  # noqa: S101


@pytest.mark.parametrize("tv_pack", [True, False])
@pytest.mark.parametrize("season, season_class, blocked", [(1, "season_01", True), (2, "season_01", False), (None, "season_01", False), (1, "", False), (0, "season_00", True)])
def test_search_existing_audio_rules_match_season(season, season_class, blocked, tv_pack):
    tracker, meta = audio_search("TV", "Legendado", audio_header("TV", "Dual Áudio", season_class=season_class), season=season, tv_pack=tv_pack)

    dupes = asyncio.run(tracker.search_existing(meta))

    assert meta.skipping == ("BJSHARE" if blocked else None)  # noqa: S101
    assert bool(dupes) is not blocked  # noqa: S101


@pytest.mark.parametrize("category", ["MOVIE", "TV"])
@pytest.mark.parametrize(
    "header_html", ["", '<tr><td class="audio_header season_01">Desconhecido</td></tr>', "<tr><td>Dual Áudio Torrents Dual Áudios Dublado Legendado</td></tr>"]
)
def test_search_existing_audio_rules_ignore_missing_or_unrelated_labels(category, header_html):
    header_html += (
        '<tr><td><blockquote>Dual Áudio Torrents Dual Áudios Dublado Legendado</blockquote><div class="forum_post">Torrents Dublados Torrents Legendados</div></td></tr>'
    )
    tracker, meta = audio_search(category, "Legendado", header_html)

    dupes = asyncio.run(tracker.search_existing(meta))

    assert meta.skipping is None  # noqa: S101
    assert len(dupes) == 1  # noqa: S101


@pytest.mark.parametrize("category", ["MOVIE", "TV"])
def test_search_existing_audio_rules_normalize_case_and_whitespace(category):
    label = "Dual Áudio" if category == "TV" else "Torrents Dual Áudios"
    header = audio_header(category, "Dual Áudio").replace(label, "  " + "\n  ".join(label.upper().split()) + "  ")
    tracker, meta = audio_search(category, "Legendado", header)

    assert asyncio.run(tracker.search_existing(meta)) == []  # noqa: S101
    assert meta.skipping == "BJSHARE"  # noqa: S101


def series_release(release, audios, *, torrent_id, season_class="season_01"):
    """Rows as a series page lists one release: the release cell spans all of its audio versions."""
    rows = ""
    for index, audio in enumerate(audios):
        release_cell = f'<td rowspan="{2 * len(audios)}" class="{season_class}"><div class="year">2026</div><a href="#">{release}</a></td>' if index == 0 else ""
        rows += (
            f'<tr>{release_cell}<td colspan="5" class="edition_info audio_header {season_class}"><strong>{audio}</strong></td></tr>'
            f'<tr id="torrent{torrent_id + index}" class="torrent_row group_torrent {season_class}" data-torrentname="Fictional.Adventure.{release}.1080p-Example">'
            '<td>➟ [MKV]</td><td class="number_column nobr">1 GiB</td></tr>'
        )
    return rows


SERIES_SEASON_HEADER = '<tr class="group_torrent season_header"><td class="edition_info season_header">Temporada 01</td></tr>'


@pytest.mark.parametrize("episode, blocked", [(1, True), (2, False), (3, False)])
def test_search_existing_audio_rules_match_episode_on_series_page(episode, blocked):
    rows = SERIES_SEASON_HEADER + series_release("S01E02", ["Legendado"], torrent_id=200) + series_release("S01E01", ["Dual Áudio", "Legendado"], torrent_id=100)
    tracker, meta = audio_search("TV", "Legendado", "", tv_pack=False, episode=episode, torrent_rows=rows)

    dupes = asyncio.run(tracker.search_existing(meta))

    assert meta.skipping == ("BJSHARE" if blocked else None)  # noqa: S101
    assert bool(dupes) is not blocked  # noqa: S101


def test_search_existing_audio_rules_season_pack_covers_episode_upload():
    rows = SERIES_SEASON_HEADER + series_release("Temporada 1", ["Dual Áudio"], torrent_id=100)
    tracker, meta = audio_search("TV", "Legendado", "", tv_pack=False, episode=5, torrent_rows=rows)

    assert asyncio.run(tracker.search_existing(meta)) == []  # noqa: S101
    assert meta.skipping == "BJSHARE"  # noqa: S101


@pytest.mark.parametrize("existing_release, blocked", [("S01E01", False), ("Temporada 1", True)])
def test_search_existing_audio_rules_season_pack_upload_ignores_episodes(existing_release, blocked):
    rows = SERIES_SEASON_HEADER + series_release(existing_release, ["Dual Áudio"], torrent_id=100)
    tracker, meta = audio_search("TV", "Legendado", "", tv_pack=True, torrent_rows=rows)

    asyncio.run(tracker.search_existing(meta))

    assert meta.skipping == ("BJSHARE" if blocked else None)  # noqa: S101


@pytest.mark.parametrize("answer", [True, False])
def test_search_existing_audio_conflict_asks_attended_user(monkeypatch, answer):
    questions: list[str] = []

    async def fake_prompt(_func, question, **_kwargs):
        questions.append(question)
        return answer

    monkeypatch.setattr("src.trackers.GAZELLE.bjshare.prompt_in_thread", fake_prompt)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(closed=False))
    tracker, meta = audio_search("TV", "Legendado", audio_header("TV", "Dual Áudio"), unattended=False)

    dupes = asyncio.run(tracker.search_existing(meta))

    assert len(questions) == 1  # noqa: S101
    assert meta.skipping == (None if answer else "BJSHARE")  # noqa: S101
    assert bool(dupes) is answer  # noqa: S101


def test_search_existing_audio_conflict_does_not_ask_unattended(monkeypatch):
    async def fail_prompt(*_args, **_kwargs):
        raise AssertionError("unattended runs must not prompt")

    monkeypatch.setattr("src.trackers.GAZELLE.bjshare.prompt_in_thread", fail_prompt)
    tracker, meta = audio_search("TV", "Legendado", audio_header("TV", "Dual Áudio"), unattended=True)

    assert asyncio.run(tracker.search_existing(meta)) == []  # noqa: S101
    assert meta.skipping == "BJSHARE"  # noqa: S101


def test_get_database_identifier_returns_imdb_id():
    soup = BeautifulSoup(
        '<div class="box"><div class="head">Informações</div><table><tr>'
        '<td><b>Nota IMDB:</b></td><td><a href="https://href.li/?https://www.imdb.com/title/tt999999999">IMDb</a></td>'
        "</tr></table></div>",
        "html.parser",
    )

    assert BJShare.get_database_identifier(object.__new__(BJShare), soup) == "tt999999999"  # noqa: S101


def test_get_database_identifier_returns_tmdb_id():
    soup = BeautifulSoup(
        '<div class="box"><div class="head">Informações</div><table><tr>'
        '<td><b>TMDB:</b></td><td><a href="https://href.li/?https://www.themoviedb.org/tv/999999999">TMDB</a></td>'
        "</tr></table></div>",
        "html.parser",
    )

    assert BJShare.get_database_identifier(object.__new__(BJShare), soup) == "tv/999999999"  # noqa: S101


def test_search_existing_queries_only_media_identifiers():
    tracker = object.__new__(BJShare)
    response = FakeResponse()
    response.text = '<a href="logout.php?auth=abcdef"></a><div class="main_column"><table><tr id="torrent123"></tr></table></div>'
    tracker.session = FakeSession(response)
    tracker.cookie_validator = FakeCookieValidator()
    tracker.base_url = "https://bj-share.info"
    tracker.tracker = "BJSHARE"
    tracker.config = {"TRACKERS": {"BJSHARE": {}}}
    meta = SimpleNamespace(category="TV", title="Example", imdb_tt="tt1234567", tmdb_id="76543", tag="")

    asyncio.run(tracker.search_existing(meta))

    assert tracker.session.calls == [{"searchstr": "tt1234567"}]  # noqa: S101


def test_search_existing_falls_back_to_tmdb_when_imdb_finds_no_group():
    tracker = object.__new__(BJShare)
    tracker.session = FakeSession(FakeSearchResponse())
    tracker.cookie_validator = FakeCookieValidator()
    tracker.base_url = "https://bj-share.info"
    tracker.tracker = "BJSHARE"
    tracker.config = {"TRACKERS": {"BJSHARE": {}}}
    meta = SimpleNamespace(category="TV", title="Example", imdb_tt="tt1234567", tmdb_id="76543", tag="")

    asyncio.run(tracker.search_existing(meta))

    assert tracker.session.calls == [{"searchstr": "tt1234567"}, {"searchstr": "tv/76543"}]  # noqa: S101


def test_search_existing_does_not_query_title_without_media_identifiers():
    tracker = object.__new__(BJShare)
    tracker.session = FakeSession(FakeSearchResponse())
    tracker.cookie_validator = FakeCookieValidator()
    tracker.base_url = "https://bj-share.info"
    tracker.tracker = "BJSHARE"
    meta = SimpleNamespace(category="TV", title="Example", imdb_tt="", tmdb_id="")

    asyncio.run(tracker.search_existing(meta))

    assert tracker.session.calls == []  # noqa: S101


def test_get_database_overview_extracts_synopsis():
    html = """
    <div class="box torrent_description">
        <div class="body">
            <blockquote>Uma personagem inventada chega a uma cidade fictícia...</blockquote>
            <blockquote class="center"><iframe class="youtube" src="http://example.com"></iframe></blockquote>
        </div>
    </div>
    """
    soup = BeautifulSoup(html, "html.parser")
    tracker = object.__new__(BJShare)
    overview = tracker.get_database_overview(soup)
    assert overview == "Uma personagem inventada chega a uma cidade fictícia..."  # noqa: S101


def test_get_database_credits_extracts_creator_and_cast():
    soup = BeautifulSoup(
        '<div class="box"><div class="head">InformaÃ§Ãµes</div><table>'
        "<tr><td><b>Criador:</b></td><td>Creator Example</td></tr>"
        "<tr><td><b>Elenco:</b></td><td>Actor One, Actor Two</td></tr>"
        "</table></div>",
        "html.parser",
    )
    tracker = object.__new__(BJShare)

    assert tracker.get_database_credits(soup, "creator") == "Creator Example"  # noqa: S101
    assert tracker.get_database_credits(soup, "cast") == "Actor One, Actor Two"  # noqa: S101


def test_get_overview_returns_database_overview_when_already_has_the_info():
    tracker = object.__new__(BJShare)
    tracker.main_tmdb_data = {}
    BJShare.already_has_the_info = True
    BJShare.database_overview = "Sinopse do site BJ-Share"

    result = asyncio.run(tracker.get_overview())
    assert result == "Sinopse do site BJ-Share"  # noqa: S101


def test_get_subtitle_hardcoded_portuguese():
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    meta = Meta(
        {
            "language_checked": True,
            "subtitle_languages": ["Portuguese"],
            "hardcoded_subs": True,
        }
    )

    result = asyncio.run(tracker.get_subtitle(meta))
    assert result == "Queimada no vídeo"  # noqa: S101


@pytest.mark.parametrize("language", ["portuguese", "Português", "pt-BR", "pt"])
def test_get_subtitle_hardcoded_language_as_typed(language):
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    meta = Meta(
        {
            "language_checked": True,
            "subtitle_languages": [language],
            "hardcoded_subs": True,
            "hardcoded_subs_language": language,
        }
    )

    result = asyncio.run(tracker.get_subtitle(meta))
    assert result == "Queimada no vídeo"  # noqa: S101


def test_get_subtitle_embedded_portuguese():
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    meta = Meta(
        {
            "language_checked": True,
            "subtitle_languages": ["Portuguese"],
            "hardcoded_subs": False,
        }
    )

    result = asyncio.run(tracker.get_subtitle(meta))
    assert result == "Embutida"  # noqa: S101


def test_get_subtitle_no_portuguese():
    tracker = object.__new__(BJShare)
    tracker.tracker = "BJSHARE"
    meta = Meta(
        {
            "language_checked": True,
            "subtitle_languages": ["English"],
            "hardcoded_subs": False,
        }
    )

    result = asyncio.run(tracker.get_subtitle(meta))
    assert result == "Nenhuma"  # noqa: S101


@pytest.mark.parametrize(
    "audio_tags, is_disc, expected",
    [(["pt-PT"], "", "Outro"), (["pt-BR"], "", "Nacional"), (["pt"], "", "Nacional"), (["pt-PT", "pt-BR"], "", "Nacional"), (["pt-PT"], "BDMV", "Nacional")],
)
def test_get_audio_european_portuguese_is_outro(audio_tags, is_disc, expected):
    tracker = object.__new__(BJShare)
    tracks = [{"@type": "General"}, *({"@type": "Audio", "Language": tag} for tag in audio_tags)]
    meta = Meta(
        category="MOVIE",
        language_checked=True,
        audio_languages=["Portuguese"],
        original_language="pt",
        is_disc=is_disc,
        mediainfo={"media": {"track": tracks}},
    )

    assert asyncio.run(tracker.get_audio(meta)) == expected  # noqa: S101


@pytest.mark.parametrize(
    "imdb_countries, tmdb_countries, audio_tags, is_disc, expected",
    [
        # IMDb and TMDb agree: the audio tag is ignored.
        ("Brazil", ["BR"], ["pt-PT"], "", "Português"),
        ("Portugal", ["PT"], ["pt-BR"], "", "Português (pt)"),
        # They disagree: an audio tag with only one variant breaks the tie.
        ("Brazil", ["PT"], ["pt-BR"], "", "Português"),
        ("Brazil", ["PT"], ["pt-PT"], "", "Português (pt)"),
        # They disagree and the audio has no single variant: IMDb wins.
        ("Brazil", ["PT"], ["pt"], "", "Português"),
        ("Portugal", ["BR"], ["pt-BR", "pt-PT"], "", "Português (pt)"),
        ("Portugal", ["BR"], ["pt-BR"], "BDMV", "Português (pt)"),
        # Only one source names a country: it decides alone.
        ("", ["PT"], ["pt-BR"], "", "Português (pt)"),
        ("Brazil", [], ["pt-PT"], "", "Português"),
        ("United States", ["PT"], ["pt-BR"], "", "Português (pt)"),
        # Neither source names Brazil or Portugal: the audio tag decides.
        ("", [], ["pt-PT"], "", "Português (pt)"),
        ("", [], ["pt"], "", "Português"),
        # A co-production listing both countries is a doubt the audio tag settles.
        ("Brazil, Portugal", [], ["pt-PT"], "", "Português (pt)"),
        ("Brazil, Portugal", ["PT"], ["pt-BR"], "", "Português"),
        ("Brazil, Portugal", [], ["pt"], "", "Português"),
    ],
)
def test_get_languages_portuguese_origin(imdb_countries, tmdb_countries, audio_tags, is_disc, expected):
    tracker = object.__new__(BJShare)
    tracker.main_tmdb_data = {"original_language": "pt", "origin_country": tmdb_countries}
    tracks = [{"@type": "General"}, *({"@type": "Audio", "Language": tag} for tag in audio_tags)]
    meta = Meta(
        imdb_info={"country_list": imdb_countries},
        is_disc=is_disc,
        mediainfo={"media": {"track": tracks}},
    )

    assert tracker.get_languages(meta) == expected  # noqa: S101


def test_get_languages_without_imdb_info_uses_tmdb():
    tracker = object.__new__(BJShare)
    tracker.main_tmdb_data = {"original_language": "pt", "origin_country": ["PT"]}

    assert tracker.get_languages(Meta()) == "Português (pt)"  # noqa: S101


FRAGMENT_HTML = (
    '<td colspan="5"><div id="release_10"><blockquote>Lançado por: someone</blockquote></div>'
    '<div id="files_10" class="hidden"><table class="filelist_table">'
    '<tr class="colhead_dark"><td>Nome do Arquivo</td><td>Tamanho</td></tr>'
    "<tr><td>Fictional.Story.2020.m4b</td><td>1 MiB</td></tr>"
    '<tr><td colspan="2">Total de arquivos: 1</td></tr></table></div>'
    "<blockquote>Autor: Example Author</blockquote>"
    "<blockquote class='fullSize'><span class=\"size5\"><strong>Visão Geral</strong></span><br />\n"
    '<span style="font-style: italic;">A fictional</span> overview with a '
    '<a href="https://href.li/?https://example.com/page">link</a>.<br \n<br />'
    '<div style="text-align: right;"><a href="https://href.li/?https://github.com/someone/Upload-Assistant">'
    '<span class="size1">Compartilhado com Upload-Assistant</span></a></div></blockquote>'
    "<blockquote>Formato: M4B</blockquote>"
    '<div class="center"><a class="fancybox-thumbs" href="https://img.example/full.png"><img src="https://img.example/thumb.png" /></a></div></td>'
)


def test_parse_torrent_details_converts_book_description_to_bbcode():
    cell = BeautifulSoup(FRAGMENT_HTML, "html.parser").find("td")

    description, screenshots, files = BJShare.parse_torrent_details(cell)

    assert description == "[size=5][b]Visão Geral[/b][/size]\n[i]A fictional[/i] overview with a [url=https://example.com/page]link[/url]."  # noqa: S101
    assert screenshots == [{"img_url": "https://img.example/thumb.png", "raw_url": "https://img.example/full.png", "web_url": "https://img.example/full.png"}]  # noqa: S101
    assert files == ["Fictional.Story.2020.m4b"]  # noqa: S101


def test_parse_torrent_details_prefers_additional_information_block():
    html = (
        "<td><blockquote>Sinopse: A fictional synopsis.</blockquote>"
        "<blockquote>Informações Adicionais: <br><strong>Notes</strong> from the group."
        "<blockquote>A nested note.</blockquote></blockquote></td>"
    )
    cell = BeautifulSoup(html, "html.parser").find("td")

    description, _screenshots, _files = BJShare.parse_torrent_details(cell)

    assert description == "[b]Notes[/b] from the group.[quote]A nested note.[/quote]"  # noqa: S101


def test_get_group_external_ids_reads_information_box():
    html = (
        '<div class="box"><div class="head"><strong>Informações</strong></div><table>'
        '<tr><td>Nota IMDB:</td><td><a href="https://href.li/?https://www.imdb.com/title/tt0000123">IMDb</a></td></tr>'
        '<tr><td>TMDB:</td><td><a href="https://www.themoviedb.org/movie/456">TMDB</a></td></tr></table></div>'
    )

    assert BJShare.get_group_external_ids(BeautifulSoup(html, "html.parser")) == (123, 456)  # noqa: S101


class FakeMetadataResponse:
    def __init__(self, text="", location=""):
        self.text = text
        self.headers = {"location": location} if location else {}

    def raise_for_status(self):
        pass


class FakeMetadataSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.cookies = None

    async def get(self, url, *, params, follow_redirects=True):
        _ = follow_redirects
        self.calls.append((url.rsplit("/", 1)[-1], params))
        return self.responses.pop(0)


class FakeLoadedCookieValidator:
    async def load_session_cookies(self, _meta, _tracker):
        return object()


def metadata_tracker(responses):
    tracker = object.__new__(BJShare)
    tracker.session = FakeMetadataSession(responses)
    tracker.cookie_validator = FakeLoadedCookieValidator()
    return tracker


def test_get_torrent_metadata_uses_only_redirect_and_fragment_for_books():
    tracker = metadata_tracker([FakeMetadataResponse(location="torrents.php?id=20&torrentid=10#torrent10"), FakeMetadataResponse(FRAGMENT_HTML)])
    meta = Meta({"category": "BOOK"})

    tmdb, imdb, _tvdb, _mal, description, _category, _infohash, imagelist, file_name = asyncio.run(tracker.get_torrent_metadata(meta, "10"))

    assert tracker.session.calls == [  # noqa: S101
        ("torrents.php", {"torrentid": "10"}),
        ("ajax.php", {"action": "torrent_content", "torrentid": "10", "groupid": "20"}),
    ]
    assert (tmdb, imdb) == (0, 0)  # noqa: S101
    assert description.startswith("[size=5][b]Visão Geral[/b][/size]")  # noqa: S101
    assert "Upload-Assistant" not in description  # noqa: S101
    assert imagelist[0]["raw_url"] == "https://img.example/full.png"  # noqa: S101
    assert file_name == "Fictional.Story.2020.m4b"  # noqa: S101


def test_get_torrent_metadata_reads_group_page_for_movies():
    page = (
        '<div class="box"><div class="head">Informações</div>'
        '<a href="https://href.li/?https://www.imdb.com/title/tt0000123">IMDb</a></div>'
        f'<table><tr id="torrent_10">{FRAGMENT_HTML.replace("<td colspan", "<td data-colspan")}</tr></table>'
    )
    tracker = metadata_tracker([FakeMetadataResponse(location="torrents.php?id=20&torrentid=10"), FakeMetadataResponse(page)])

    result = asyncio.run(tracker.get_torrent_metadata(Meta({"category": "MOVIE"}), "10"))

    assert [call[0] for call in tracker.session.calls] == ["torrents.php", "torrents.php"]  # noqa: S101
    assert result[1] == 123  # noqa: S101
    assert result[4].startswith("[size=5]")  # noqa: S101


def test_get_torrent_metadata_stops_when_redirected_to_login():
    tracker = metadata_tracker([FakeMetadataResponse(location="login.php")])

    result = asyncio.run(tracker.get_torrent_metadata(Meta({"category": "BOOK"}), "10"))

    assert result == (0, 0, 0, 0, "", None, None, [], None)  # noqa: S101
    assert len(tracker.session.calls) == 1  # noqa: S101


def test_search_existing_reads_release_details_from_movie_page():
    rows = (
        '<tr class="group_torrent audio_header"><td class="audio_header edition_info"><strong>Torrents Dual Áudios</strong></td></tr>'
        '<tr class="resolution_header"><td>Full HD (1080p)</td></tr>'
        '<tr id="torrent100" class="torrent_row group_torrent" data-torrentname="Filme.Ficticio.2019.AMZN.WEB-DL.DDP5.1.H.264-Example.mkv">'
        '<td>[ | | ] ➟ [MKV / H.264 / WEB-DL / AMAZON / EXAMPLE / FREE] INTERNAL</td><td class="number_column nobr">5.83 GiB</td></tr>'
        '<tr class="resolution_header"><td>Ultra High Definition (4K / 2160p)</td></tr>'
        '<tr id="torrent101" class="torrent_row group_torrent" data-torrentname="Fictional.Film.2019.2160p.BluRay.REMUX.DV.HEVC-Example.mkv">'
        '<td>[ | | ] ➟ [MKV / H.265 / Blu-ray / Remux / Dolby Vision / HDR10 / FREE]</td><td class="number_column nobr">60 GiB</td></tr>'
    )
    tracker, meta = audio_search("MOVIE", "Dual Áudio", "", torrent_rows=rows)

    dupes = asyncio.run(tracker.search_existing(meta))

    assert [(dupe["res"], dupe["type"], dupe.get("internal", False), dupe["bjs_audio"]) for dupe in dupes] == [  # noqa: S101
        ("1080p", "WEB-DL", True, "Dual Áudio"),
        ("2160p", "Remux", False, "Dual Áudio"),
    ]
    assert dupes[1]["flags"] == ["DV", "HDR10"]  # noqa: S101


def test_release_details_reads_series_resolution_tags():
    row = BeautifulSoup("<tr><td>➟ [MKV / x264 / WEB-DL / Full HD / NETFLIX / FREE]</td></tr>", "html.parser").find("tr")

    assert BJShare.release_details(row, None, "Legendado") == {"res": "1080p", "type": "WEB-DL", "bjs_audio": "Legendado"}  # noqa: S101


@pytest.mark.parametrize("res, kept", [("1080p", True), ("720p", False), (None, False)])
def test_filter_dupes_uses_listed_resolution_when_name_has_none(res, kept):
    from src.dupe_checking import DupeChecker

    meta = Meta(
        {
            "category": "MOVIE",
            "type": "WEBDL",
            "resolution": "1080p",
            "name": "Fictional Film 2019 1080p AMZN WEB-DL DD+ 5.1 H.264-Example",
            "uuid": "Fictional.Film.2019.1080p.AMZN.WEB-DL.DDP5.1.H.264-Example",
            "filelist": ["Fictional.Film.2019.1080p.AMZN.WEB-DL.DDP5.1.H.264-Example.mkv"],
        }
    )
    candidate = {"name": "Filme.Ficticio.2019.AMZN.WEB-DL.DDP5.1.H.264-Other.mkv", "size": "5.83 GiB", "id": "100", "res": res}

    result = asyncio.run(DupeChecker({"DEFAULT": {}}).filter_dupes([candidate], meta, "BJSHARE"))

    assert bool(result) is kept  # noqa: S101


@pytest.mark.parametrize(
    "tags, header, expected",
    [
        ("MKV / x264 / Blu-ray / Extended Edition / IMAX / FREE", "1080p", {"res": "1080p", "type": "Encode", "flags": ["extended", "imax"]}),
        ("MKV / H.264 / BDRip / Director's Cut", "720p", {"res": "720p", "type": "Encode", "flags": ["directors"]}),
        ("ISO / H.264 / Blu-ray / 3D Half SBS / BD50", "1080p", {"res": "1080p", "type": "Full Disc", "flags": ["3D"]}),
        ("ISO / MPEG-2 / DVD5", "480p", {"res": "480p", "type": "Full Disc"}),
        ("MKV / H.265 / WEB / Remasterização 4K / Dolby Vision / HDR10+", "2160p", {"res": "2160p", "type": "WEB-DL", "flags": ["DV", "HDR10+", "4kremaster"]}),
        ("AVI / XviD / BRRip", "480p", {"res": "480p", "type": "BRRip"}),
        ("MKV / H.264 / HDTV / SD", None, {"res": "480p", "type": "HDTV"}),
        ("MKV / H.264 / WEBRip / HD", None, {"res": "720p", "type": "WEBRip"}),
    ],
)
def test_release_details_reads_site_tags(tags, header, expected):
    row = BeautifulSoup(f"<tr><td>[ | ] ➟ [{tags}]</td></tr>", "html.parser").find("tr")

    assert BJShare.release_details(row, header, None) == expected  # noqa: S101


def test_audio_label_reads_national_header():
    assert BJShare.audio_label("  Torrents   Nacionais ") == "Nacional"  # noqa: S101


@pytest.mark.parametrize("tag, internal", [("-Mine", True), ("-Example", False), ("", False)])
def test_search_existing_records_internal_upload(tag, internal):
    from src.slot_rules.trackers.bjshare import INTERNAL_UPLOAD_KEY

    tracker, meta = audio_search("MOVIE", "Dual Áudio", "")
    meta.tag = tag

    asyncio.run(tracker.search_existing(meta))

    assert getattr(meta, INTERNAL_UPLOAD_KEY) is internal  # noqa: S101


@pytest.mark.parametrize("exemption, internal", [(True, True), (False, False)])
def test_search_existing_internal_dupe_exemption_can_be_turned_off(exemption, internal):
    from src.slot_rules.trackers.bjshare import INTERNAL_UPLOAD_KEY

    tracker, meta = audio_search("MOVIE", "Dual Áudio", "")
    tracker.config["TRACKERS"]["BJSHARE"]["internal_dupe_exemption"] = exemption
    meta.tag = "-Mine"

    asyncio.run(tracker.search_existing(meta))

    assert getattr(meta, INTERNAL_UPLOAD_KEY) is internal  # noqa: S101
    assert tracker.is_internal_upload(meta) is True  # noqa: S101


def test_release_details_reads_open_matte():
    row = BeautifulSoup("<tr><td>➟ [MKV / x264 / Blu-ray / Open Matte]</td></tr>", "html.parser").find("tr")

    assert BJShare.release_details(row, "1080p", None)["flags"] == ["open_matte"]  # noqa: S101


def bare_tracker(main_tmdb_data: dict | None = None) -> BJShare:
    tracker = object.__new__(BJShare)
    tracker.main_tmdb_data = main_tmdb_data or {}
    BJShare.already_has_the_info = False
    BJShare.database_title = ""
    return tracker


@pytest.mark.parametrize(
    "audio, expected",
    [
        ("DTS:X 7.1", "DTS:X"),
        ("DD+ 5.1 Atmos", "E-AC-3"),
        ("E-AC-3 JOC 5.1", "E-AC-3"),
        ("DTS-ES 6.1", "DTS"),
        ("TrueHD 7.1 Atmos", "TrueHD"),
    ],
)
def test_get_audio_codec_uses_only_form_options(audio, expected):
    assert bare_tracker().get_audio_codec(Meta(audio=audio)) == expected  # noqa: S101
    assert expected in BJShare.AUDIO_CODECS  # noqa: S101


def test_get_release_date_uses_english_month_names():
    tracker = bare_tracker({"release_date": "2001-10-04"})
    assert tracker.get_release_date() == "04 Oct 2001"  # noqa: S101


def test_get_container_keeps_iso():
    assert bare_tracker().get_container(Meta(category="MOVIE", container="iso")) == "ISO"  # noqa: S101


def test_get_audio_without_audio_track_is_sem_audio():
    meta = Meta(category="MOVIE", language_checked=True, mediainfo={"media": {"track": [{"@type": "General"}, {"@type": "Video"}]}})
    assert asyncio.run(bare_tracker().get_audio(meta)) == "Sem Áudio"  # noqa: S101


@pytest.mark.parametrize(
    "subtitle_name, expected",
    [
        ("Fictional.Movie.2020.1080p.WEB-DL.pt-BR.srt", "Arquivos Separados"),
        ("Fictional.Movie.2020.1080p.WEB-DL.por.srt", "Arquivos Separados"),
        ("Subs/2_Portuguese.srt", "Arquivos Separados"),
        ("Fictional.Movie.2020.1080p.WEB-DL.pt-PT.srt", "Nenhuma"),
        ("Fictional.Movie.2020.1080p.WEB-DL.en.srt", "Nenhuma"),
        ("Fictional.Movie.BR.2020.1080p.WEB-DL.srt", "Nenhuma"),
    ],
)
def test_get_subtitle_reads_separate_portuguese_file(subtitle_name, expected):
    meta = Meta(
        language_checked=True,
        subtitle_languages=["English"],
        filelist=["/media/Fictional.Movie.BR.2020.1080p.WEB-DL.mkv" if ".BR." in subtitle_name else "/media/Fictional.Movie.2020.1080p.WEB-DL.mkv"],
        subtitle_files=[f"/media/{subtitle_name}"],
    )
    assert asyncio.run(bare_tracker().get_subtitle(meta)) == expected  # noqa: S101


def test_get_subtitle_prefers_embedded_portuguese_over_separate_file():
    meta = Meta(language_checked=True, subtitle_languages=["Portuguese"], filelist=["/media/Movie.mkv"], subtitle_files=["/media/Movie.pt-BR.srt"])
    assert asyncio.run(bare_tracker().get_subtitle(meta)) == "Embutida"  # noqa: S101


@pytest.mark.parametrize(
    "aka, expected",
    [
        ("AKA Kyojin no Shingeki", "Attack of Giants/Kyojin no Shingeki"),
        ("AKA 巨人の進撃", "Attack of Giants"),
        ("AKA Attack of Giants", "Attack of Giants"),
        ("", "Attack of Giants"),
    ],
)
def test_get_titles_joins_anime_romaji(aka, expected):
    meta = Meta(
        category="TV",
        anime=True,
        title="Attack of Giants",
        aka=aka,
        imdb_info={"title": "Attack of Giants"},
        tmdb_localized_data={"pt-BR": {"main": {"name": "Ataque dos Gigantes"}}},
    )
    assert bare_tracker().get_titles(meta)[0] == expected  # noqa: S101


def test_get_titles_keeps_database_title_for_anime():
    tracker = bare_tracker()
    BJShare.database_title = "Existing/Group Title"
    try:
        meta = Meta(
            category="TV",
            anime=True,
            title="Attack of Giants",
            aka="AKA Kyojin no Shingeki",
            imdb_info={"title": "Attack of Giants"},
            tmdb_localized_data={"pt-BR": {"main": {}}},
        )
        assert tracker.get_titles(meta)[0] == "Existing/Group Title"  # noqa: S101
    finally:
        BJShare.database_title = ""


def test_remaster_title_reads_atmos_from_mediainfo():
    tracks = [{"@type": "General"}, {"@type": "Audio", "Format": "E-AC-3", "Format_AdditionalFeatures": "JOC"}]
    meta = Meta(audio="DD+ 5.1", mediainfo={"media": {"track": tracks}})
    assert "Dolby Atmos" in bare_tracker().build_remaster_title(meta)  # noqa: S101


def test_get_credits_falls_back_to_localized_tmdb_credits():
    tracker = bare_tracker({"credits": {"cast": [{"name": "Ana Exemplo"}, {"name": "Bruno Ficticio"}], "crew": [{"job": "Director", "name": "Carla Diretora"}]}})
    meta = Meta(category="MOVIE")
    assert asyncio.run(tracker.get_credits(meta, "cast")) == "Ana Exemplo, Bruno Ficticio"  # noqa: S101
    assert asyncio.run(tracker.get_credits(meta, "director")) == "Carla Diretora"  # noqa: S101


def test_get_credits_creator_of_a_movie_is_its_director():
    meta = Meta(category="MOVIE", anime=True, tmdb_directors=["Carla Diretora"])
    assert asyncio.run(bare_tracker().get_credits(meta, "creator")) == "Carla Diretora"  # noqa: S101


def test_get_credits_optional_field_does_not_ask(monkeypatch):
    async def fail_ask(*_args, **_kwargs):
        raise AssertionError("asked")

    monkeypatch.setattr("src.trackers.GAZELLE.bjshare.ask", fail_ask)
    assert asyncio.run(bare_tracker().get_credits(Meta(category="MOVIE"), "director", ask_if_missing=False)) == ""  # noqa: S101


@pytest.mark.parametrize("anime, genres, expected", [(True, ["Animation", "Hentai"], "1"), (True, ["Animation"], "2"), (False, ["Hentai"], "2")])
def test_get_adulto_marks_hentai_anime(anime, genres, expected):
    assert bare_tracker().get_adulto(Meta(category="TV", anime=anime, genres=genres)) == expected  # noqa: S101


class RoutedSession:
    """Answers the ID search with an empty group, the title search with a result list and a group page with a release."""

    def __init__(self, search_rows: str, expires_at: str = "") -> None:
        self.expires_at = expires_at
        self.calls: list[dict[str, str]] = []
        self.cookies = None
        self.search_rows = search_rows

    async def get(self, _url, *, params, follow_redirects):
        assert follow_redirects  # noqa: S101
        self.calls.append(params)
        response = FakeResponse()
        if self.expires_at in params.values():
            response.text = '<form action="login.php"></form>'
        elif params.get("searchstr") == "Fictional Adventure":
            response.text = f'<table id="torrent_table">{self.search_rows}</table>'
        elif params.get("id") == "77":
            response.text = (
                '<div class="main_column"><table><tr id="torrent123" data-torrentname="Fictional.Adventure.2026.1080p-Example">'
                '<td>➟ [MKV / H.264 / WEB-DL / Full HD]</td><td class="number_column nobr">1 GiB</td></tr></table></div>'
            )
        return response


def bjs_search_row(imdb_tt: str, group: int) -> str:
    return (
        f'<tr class="torrent"><td><a href="https://www.imdb.com/title/{imdb_tt}">IMDb</a><a href="torrents.php?id={group}&amp;torrentid=123">Fictional Adventure</a></td></tr>'
    )


@pytest.mark.parametrize("category", ["MOVIE", "TV"])
def test_search_existing_leaves_an_empty_group_for_the_one_with_releases(category) -> None:
    tracker, meta = audio_search(category, "Dual Áudio", "")
    # The first result only shares the start of the ID, so it is another title.
    tracker.session = RoutedSession(bjs_search_row("tt9999999990", 66) + bjs_search_row("tt999999999", 77))

    dupes = asyncio.run(tracker.search_existing(meta))

    assert [(dupe["id"], dupe["res"], dupe["type"]) for dupe in dupes] == [("123", "1080p", "WEB-DL")]  # noqa: S101
    assert tracker.session.calls == [{"searchstr": "tt999999999"}, {"searchstr": "Fictional Adventure"}, {"id": "77"}]  # noqa: S101


def test_search_existing_ignores_title_results_of_another_imdb_id() -> None:
    tracker, meta = audio_search("MOVIE", "Dual Áudio", "")
    tracker.session = RoutedSession(bjs_search_row("tt111111111", 77))

    assert asyncio.run(tracker.search_existing(meta)) == []  # noqa: S101
    assert {"id": "77"} not in tracker.session.calls  # noqa: S101


@pytest.mark.parametrize("expires_at", ["Fictional Adventure", "77"])
def test_search_existing_skips_the_tracker_when_the_session_expires_in_the_title_search(expires_at) -> None:
    tracker, meta = audio_search("MOVIE", "Dual Áudio", "")
    tracker.session = RoutedSession(bjs_search_row("tt999999999", 77), expires_at)
    failures: list[str] = []

    async def record_failure(_meta, name, _text) -> None:
        failures.append(name)

    tracker.cookie_validator.handle_validation_failure = record_failure

    assert asyncio.run(tracker.search_existing(meta)) == []  # noqa: S101
    assert meta.skipping == tracker.tracker  # noqa: S101
    assert failures == [tracker.tracker]  # noqa: S101


def test_search_existing_keeps_a_group_that_has_releases() -> None:
    tracker, meta = audio_search("MOVIE", "Dual Áudio", "")

    assert len(asyncio.run(tracker.search_existing(meta))) == 1  # noqa: S101
    assert tracker.session.calls == [{"searchstr": "tt999999999"}]  # noqa: S101
