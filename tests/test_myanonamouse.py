# ruff: noqa: S101
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from torf import Torrent

from src import myanonamouse as mam_api
from src import payload_preview
from src.meta import Meta
from src.trackers import myanonamouse as mam_module
from src.trackers import myanonamouse_rules as rules
from src.trackers.myanonamouse import MyAnonamouse, leaked_folder, output_name, torrent_errors
from src.trackersetup import STATIC_AUTH_TYPES, tracker_class_map

ANNOUNCE = "https://t.myanonamouse.net/tracker.php/FictionalKey_123/announce"
CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE}}}
SEARCH_CONFIG: dict[str, Any] = {"DEFAULT": {"mam_api_key": "fictional-session"}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE}}}


@pytest.fixture(autouse=True)
def _isolated_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """No session cookie from the environment and no search results left over from another test."""
    monkeypatch.delenv("MAM_API_KEY", raising=False)
    monkeypatch.delenv("MAM_ID", raising=False)
    monkeypatch.setattr(mam_module, "_SEARCH_RESULTS", {})
    monkeypatch.setattr(rules, "SEARCH_PAUSE_SECONDS", 0.0)


def test_registered_as_a_book_only_tracker() -> None:
    assert tracker_class_map["MYANONAMOUSE"] is MyAnonamouse
    assert STATIC_AUTH_TYPES["MYANONAMOUSE"] == "other_api"
    assert MyAnonamouse.supported_categories == ("BOOK",)


@pytest.mark.parametrize(
    "name, problem",
    [
        ("Jane Fictional", None),
        ("J. K. Fictional", None),
        ("Mary-Ann O'Writer", None),
        ("Various", "Various"),
        ("Unknown", "Various"),
        ("JANE FICTIONAL", "upper- or lower-case"),
        ("jane fictional", "upper- or lower-case"),
        ("John Fictional, Jr", "comma before a suffix"),
        ("Fictional, Jane", "no commas"),
        ("Professor Jane Fictional", "honorifics"),
        ("Jane Fictional Ph.D.", "honorifics"),
        ("Dr. Jane Fictional", "honorifics"),
        ("JK Fictional", "separate two initials"),
        ("J.K. Fictional", "separate two initials"),
    ],
)
def test_person_format_follows_rule_6_2(name: str, problem: str | None) -> None:
    errors = rules.person_errors(name)
    if problem is None:
        assert errors == []
    else:
        assert any(problem in error for error in errors), errors


def test_names_in_scripts_without_case_are_not_flagged() -> None:
    assert rules.person_errors("虚构 作者") == []


@pytest.mark.parametrize(
    "series, ok",
    [("The Clockwork Orchard", True), ("Clockwork Orchard Series", False), ("Clockwork Orchard #3", False), ("Clockwork Orchard, Book 2", False)],
)
def test_series_name_has_no_word_series_or_number(series: str, ok: bool) -> None:
    assert (rules.series_errors(series) == []) is ok


@pytest.mark.parametrize(
    "title, ok",
    [("The Clockwork Orchard: A Gardener's Guide", True), ("The Clockwork Orchard (Unabridged)", False), ("The Clockwork Orchard 64 kbps", False), ("", False)],
)
def test_title_leaves_extras_to_other_fields(title: str, ok: bool) -> None:
    assert (rules.title_errors(title) == []) is ok


def test_forbidden_authors_match_any_spacing_of_initials() -> None:
    assert rules.forbidden_author(["J. R. R. Tolkien"]) == "J.R.R. Tolkien"
    assert rules.forbidden_author(["Jane Fictional"]) is None
    assert set(rules.restricted_authors(["J.D. Salinger"])) == {"J. D. Salinger"}
    assert rules.forbidden_title("Four Against Darkness: Fictional Expansion") == "Four Against Darkness"


@pytest.mark.parametrize(
    "media_type, files, ok",
    [
        (1, ["Book/01.m4b", "Book/cover.jpg"], True),
        (1, ["Book/01.flac"], False),  # lossless audiobooks are forbidden (rule 8.1)
        (1, ["Book/cover.jpg"], False),  # no primary file
        (2, ["Book.epub"], True),
        (2, ["Book.mobi"], False),
        (2, ["Book.zip"], False),
        (6, ["Comic #1.cbz"], True),
        (6, ["Comic #1.epub"], False),
        (5, ["Manga v01.epub"], True),
        (7, ["Magazine.pdf", "Magazine.ncx"], True),
        (2, ["README"], False),
    ],
)
def test_allowed_formats_per_media_type(media_type: int, files: list[str], ok: bool) -> None:
    assert (rules.format_errors(media_type, files) == []) is ok


def test_category_rules() -> None:
    assert rules.category_errors([13, 53], 1, 2) == []
    assert any("also needs" in e for e in rules.category_errors([53], 1, 2))  # Urban Fantasy needs Fantasy
    assert len(rules.category_errors([5, 20], 1, 2)) == 1  # Comedy and Humor exclude each other, reported once
    assert any("cannot be combined" in e for e in rules.category_errors([57, 13], 1, 2))
    assert any("is not a" in e for e in rules.category_errors([4], 1, 2))  # Business/Money is Nonfiction only
    assert rules.category_errors([], 1, 2) == ["choose at least one category"]
    assert all(2 in c.media_types and 1 in c.main_types for c in rules.categories_for(1, 2))


def test_language_default_only_when_unambiguous() -> None:
    assert rules.default_language("English") == 1
    assert rules.default_language("Portuguese") is None  # Portuguese or Brazilian Portuguese
    assert rules.default_language("Spanish") is None
    assert rules.default_language("") is None


def test_fast_fillout_leaves_out_empty_fields() -> None:
    data = rules.fast_fillout(
        title="The Clockwork Orchard",
        authors=["Jane Fictional"],
        main_type=1,
        media_type=2,
        categories=[13],
        language=1,
        tags="Retail",
        description="A fictional book.",
        flags=[],
    )
    assert data == {
        "title": "The Clockwork Orchard",
        "authors": ["Jane Fictional"],
        "main_cat": 1,
        "mediaType": 2,
        "categories": [13],
        "language": 1,
        "tags": "Retail",
        "description": "A fictional book.",
    }


def test_torrent_errors() -> None:
    good = {"announce": ANNOUNCE, "info": {"private": 1, "name": "x"}}
    assert torrent_errors(good, ANNOUNCE, 1000) == []
    assert torrent_errors({**good, "info": {"name": "x"}}, ANNOUNCE, 1000) == ["the torrent is not private"]
    assert torrent_errors({**good, "announce-list": [["https://other.example/announce"]]}, ANNOUNCE, 1000)
    assert torrent_errors({**good, "info": {"private": 1, "meta version": 2}}, ANNOUNCE, 1000)
    assert torrent_errors(good, "https://t.myanonamouse.net/tracker.php/Other/announce", 1000)
    assert torrent_errors(good, ANNOUNCE, rules.MAX_TORRENT_BYTES)


def test_missing_announce_is_refused_and_unattended_runs_are_allowed() -> None:
    no_announce: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": "https://example.invalid/announce"}}}
    assert not asyncio.run(MyAnonamouse(no_announce).get_additional_checks(Meta(category="BOOK")))
    assert asyncio.run(MyAnonamouse(CONFIG).get_additional_checks(Meta(category="BOOK")))
    # Everything that can be detected is; a missing value stops an unattended run when it is asked.
    assert asyncio.run(MyAnonamouse(CONFIG).get_additional_checks(Meta(category="BOOK", unattended=True)))


# ------------------------------------------------------------------ detection


def test_genres_name_categories_most_specific_first() -> None:
    assert rules.genre_categories(["Fiction / Science Fiction / Space Opera"]) == [45]
    assert rules.genre_categories(["Urban Fantasy", "Mystery & Thrillers"]) == [53, 34, 51]
    assert rules.genre_categories(["litrpg"]) == [29]
    assert rules.genre_categories(["Cookbooks"]) == [14]
    assert rules.genre_categories(["General"]) == []


@pytest.mark.parametrize(
    ("genres", "main_type"),
    [
        (["Fiction / Fantasy / Epic"], 1),
        (["Juvenile Nonfiction"], 2),
        (["science fiction", "space opera"], 1),
        (["Biographies & Memoirs"], 2),
        (["Business", "Self-Help"], 2),
        (["History"], None),
        ([], None),
    ],
)
def test_main_type_from_genres(genres: list[str], main_type: int | None) -> None:
    assert rules.detect_main_type(genres) == main_type


@pytest.mark.parametrize(
    ("genres", "main_type"),
    [
        # Keywords made from Audible Brazil's genre tags.
        (["literatura", "ficção"], 1),
        (["infantis", "literatura", "ficção"], 1),
        (["ficção histórica"], 1),
        (["romance", "contemporâneo"], 1),
        (["negócios", "carreiras"], 2),
        (["religião", "espiritualidade", "cristianismo"], 2),
        (["história", "américas"], 2),
        (["relacionamentos", "criação de filhos e desenvolvimento pessoal"], 2),
        (["infantis"], None),
    ],
)
def test_main_type_from_portuguese_keywords(genres: list[str], main_type: int | None) -> None:
    assert rules.detect_main_type(genres) == main_type


def test_portuguese_keywords_name_categories() -> None:
    assert rules.genre_categories(["ficção científica", "fantasia"]) == [45, 13]
    # "ação" inside "educação" or "criação" is not Action/Adventure.
    assert rules.genre_categories(["educação"]) == [11]
    assert rules.genre_categories(["criação de filhos e desenvolvimento pessoal"]) == [46]
    assert rules.genre_categories(["ciências sociais", "ciência da computação"]) == [39, 7]
    assert rules.detect_categories(["mistério", "intriga", "suspense"], 1, 1) == [34, 51]


@pytest.mark.parametrize(
    ("categories", "main_type"),
    [
        ([["Science Fiction & Fantasy", "Science Fiction", "Space Opera"], ["Mystery, Thriller & Suspense", "Thriller & Suspense"]], 1),
        ([["Biografias e Memórias", "Apresentadores e Celebridades"]], 2),
        ([["Literatura e Ficção", "Gênero Ficção", "Ficção Literária"], ["Comédia e Humor", "Literatura e Ficção"]], 1),
        # The most specific known name decides each path.
        ([["Literature & Fiction", "Literary History & Criticism"]], 2),
        ([["Children's Audiobooks", "Biographies", "Historical"]], 2),
        ([["Audiolivros Infantis", "Ficção Científica e Fantasia"]], 1),
        # Accents and case do not matter.
        ([["literatura e ficcao"]], 1),
        ([["Literature & Fiction"], ["History"]], None),
        ([["Audiolivros Infantis"]], None),
        ([], None),
    ],
)
def test_main_type_from_audible_categories(categories: list[list[str]], main_type: int | None) -> None:
    assert rules.audible_main_type(categories) == main_type


def test_audible_categories_decide_before_keywords(tmp_path: Path) -> None:
    meta, _content = _ebook_meta(tmp_path)
    meta.keywords = ["romance"]
    meta.audible_categories = [["Biografias e Memórias", "Apresentadores e Celebridades"], ["História", "Américas"]]
    form = MyAnonamouse(CONFIG)._detect(meta)
    assert form["main_cat"] == 2
    assert form["categories"] == "Romance, Biographical, Historical"
    # Without the store's categories, the keywords decide.
    meta.audible_categories = []
    assert MyAnonamouse(CONFIG)._detect(meta)["main_cat"] == 1


def test_detected_categories_are_valid_together() -> None:
    # Urban Fantasy needs Fantasy; Comedy and Humor exclude each other.
    assert rules.detect_categories(["urban fantasy"], 1, 2) == [13, 53]
    assert rules.detect_categories(["humor", "comedy"], 1, 2) == [20]
    # Literary Fiction excludes most genres, so the later one is dropped.
    assert rules.detect_categories(["literary fiction", "mystery"], 1, 2) == [57]
    # Nonfiction-only categories are not offered for fiction.
    assert rules.detect_categories(["cooking", "fantasy"], 1, 2) == [13]
    assert len(rules.detect_categories(["horror", "mystery", "romance", "western", "crime"], 1, 2)) == rules.MAX_DETECTED_CATEGORIES
    assert not rules.category_errors(rules.detect_categories(["horror", "mystery", "romance", "western"], 1, 2), 1, 2)


def test_language_variants_from_region_names() -> None:
    assert rules.detect_language("Portuguese (Brazil)") == 52
    assert rules.detect_language("Portuguese", "pt-BR") == 52
    assert rules.detect_language("Portuguese") is None
    assert rules.detect_language("Persian") == 39
    assert rules.detect_language("German") == 37
    # Other regions use the variant that is not split off.
    assert rules.detect_language("Portuguese (Angola)") == 34
    assert rules.detect_language("Spanish (Latin America)") == 4
    assert rules.detect_language("Spanish (Spain)") == 55
    assert rules.detect_language("Chinese (Traditional)") is None


def test_language_variant_from_audible_store_or_config() -> None:
    assert rules.detect_language("Portuguese", store="www.audible.com.br") == 52
    assert rules.detect_language("Spanish", store="audible.es") == 55
    assert rules.detect_language("English", store="audible.com.br") == 1
    assert rules.detect_language("Portuguese", preferred=[52]) == 52
    # A preference for another language's variant does not apply.
    assert rules.detect_language("Spanish", preferred=[52]) is None
    assert rules.language_id("Brazilian Portuguese") == rules.language_id("52") == 52
    assert rules.language_variants("Portuguese") == (34, 52)
    assert rules.language_variants("English") == ()


def test_config_preference_and_variant_only_question(tmp_path: Path) -> None:
    meta, _content = _ebook_meta(tmp_path)
    meta.book_language = "Portuguese"
    config: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE, "preferred_languages": ["Brazilian Portuguese", "unknown"]}}}
    assert MyAnonamouse(config)._detect(meta)["language"] == 52
    assert MyAnonamouse(CONFIG)._detect(meta)["language"] == ""
    assert [c.label for c in MyAnonamouse._language_choices(meta)] == ["Portuguese", "Brazilian Portuguese"]
    meta.audible_url = "https://www.audible.com.br/pd/B000000000"
    assert MyAnonamouse(CONFIG)._detect(meta)["language"] == 52


def test_subtitle_people_and_tags() -> None:
    assert rules.split_subtitle("The Clockwork Orchard: A Novel of Gears") == ("The Clockwork Orchard", "A Novel of Gears")
    assert rules.split_subtitle("No Subtitle Here") == ("No Subtitle Here", "")
    assert rules.split_people("Jane Fictional, Rob Imaginary, Jr.; jane fictional") == ["Jane Fictional", "Rob Imaginary Jr."]
    assert rules.default_tags(["Fiction / Fantasy", "epic"], [13]) == "Fantasy, Epic"
    assert rules.default_tags([], [13, 53]) == "Fantasy, Urban Fantasy"
    assert rules.parse_categories("Fantasy, 53", 1, 2) == [13, 53]
    assert isinstance(rules.parse_categories("Cooking", 1, 2), str)


def _ebook_meta(tmp_path: Path) -> tuple[Meta, Path]:
    content = tmp_path / "media" / "The Clockwork Orchard"
    content.mkdir(parents=True)
    epub = content / "The Clockwork Orchard.epub"
    epub.write_bytes(b"fictional epub" * 100)
    (tmp_path / "tmp" / "mam").mkdir(parents=True)
    meta = Meta(
        category="BOOK",
        base_dir=str(tmp_path),
        uuid="mam",
        path=str(content),
        filelist=[str(epub)],
        book_title="The Clockwork Orchard: A Fictional Tale",
        author="Jane Fictional",
        book_language="English",
        book_series="The Orchard Cycle",
        book_series_index="2",
        genres=["Fiction / Urban Fantasy"],
        overview="A fictional overview.",
        tracker_status={"MYANONAMOUSE": {}},
        # A question would stop the run: these tests check that nothing needs one.
        unattended=True,
    )
    return meta, content


def _fake_torrent_creation(tracker: MyAnonamouse, content: Path, *, private: bool = True) -> None:
    async def create(meta: Meta, name: str, _source: str, announce_url: str = "") -> None:
        torrent = Torrent(path=str(content), private=private, trackers=[announce_url])
        torrent.generate()
        torrent.write(str(Path(meta.base_dir) / "tmp" / meta.uuid / f"[{name}].torrent"), overwrite=True)

    tracker.common.create_torrent_for_upload = create  # type: ignore[method-assign]


def _refuse_network(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("MyAnonamouse must not contact any site")

    monkeypatch.setattr(httpx.AsyncClient, "send", refuse)


def _saved(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json").read_text(encoding="utf-8"))


def test_upload_fills_in_the_fast_fillout_and_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)

    assert asyncio.run(tracker.upload(meta)) is True

    fillout = tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json"
    text = fillout.read_text(encoding="utf-8")
    # The saved JSON is printed whole on one line, so it can be copied as is.
    assert text in capsys.readouterr().out.splitlines()
    assert json.loads(text) == {
        "title": "The Clockwork Orchard",
        "subtitle": "A Fictional Tale",
        "authors": ["Jane Fictional"],
        "series": [{"name": "The Orchard Cycle", "number": "2"}],
        "main_cat": 1,
        "mediaType": 2,
        "categories": [13, 53],
        "language": 1,
        "tags": "Urban Fantasy",
        "description": "A fictional overview.",
    }
    status = meta.tracker_status["MYANONAMOUSE"]
    assert status["skip_client_injection"] is True
    assert "Nothing was sent" in status["status_message"]
    assert status["download_files"] == [str(fillout), str(tmp_path / "tmp" / "mam" / "[MYANONAMOUSE].torrent")]
    assert not any(key.startswith("myanonamouse.") for key in meta.manual_answers)


def test_add_to_client_is_a_config_choice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    config: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE, "add_to_client": True}}}
    tracker = MyAnonamouse(config)
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is True
    assert meta.tracker_status["MYANONAMOUSE"]["skip_client_injection"] is False


def test_output_dir_keeps_a_named_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    output = tmp_path / "out" / "mam"
    config: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE, "output_dir": str(output)}}}
    tracker = MyAnonamouse(config)
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is True

    status = meta.tracker_status["MYANONAMOUSE"]
    torrent_copy = output / "The Clockwork Orchard [MAM].torrent"
    fillout_copy = output / "The Clockwork Orchard [MAM].json"
    assert fillout_copy.read_text(encoding="utf-8") == (tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json").read_text(encoding="utf-8")
    assert Torrent.read(str(torrent_copy)).metainfo.get("announce") == ANNOUNCE
    assert str(fillout_copy) in status["status_message"]
    # The Web UI download link only serves files from tmp.
    assert status["download_files"][0] == str(tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json")


def test_output_dir_inside_the_release_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    config: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE, "output_dir": str(content / "out")}}}
    tracker = MyAnonamouse(config)
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is True
    assert not (content / "out").exists()


def test_output_name_is_safe_on_windows() -> None:
    assert output_name('A: "Fictional" <Tale>?.') == "A Fictional Tale"
    assert output_name("x" * 300) == "x" * 150


def test_preview_shows_editable_values_and_web_ui_edits_are_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    tracker = MyAnonamouse(CONFIG)
    preview = asyncio.run(tracker.get_payload_preview(meta))

    kinds = {item.key: item.kind for item in preview.fields}
    assert kinds["title"] == kinds["categories"] == kinds["tags"] == "text"
    assert kinds["mediaType"] == kinds["main_cat"] == kinds["language"] == "choice"
    assert kinds["flag_vio"] == "flag"
    assert "narrators" not in kinds and "flag_abridged" not in kinds  # audiobooks only
    assert preview.name == "The Clockwork Orchard"
    assert all(item.role == "" for item in preview.fields)

    changes = payload_preview.accept_edits(
        meta,
        {"MYANONAMOUSE": preview},
        {"MYANONAMOUSE": {"title": "The Clockwork Orchard Revised", "subtitle": "-", "categories": "Fantasy", "flag_vio": True, "language": "36", "tags": "Retail"}},
    )
    assert len(changes) == 6

    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is True
    saved = _saved(tmp_path)
    assert saved["title"] == "The Clockwork Orchard Revised"
    assert "subtitle" not in saved  # "-" clears an optional value
    assert saved["categories"] == [13]
    assert saved["flags"] == ["vio"]
    assert saved["language"] == 36
    assert saved["tags"] == "Retail"


def test_preview_notes_what_is_missing_or_breaks_a_rule(tmp_path: Path) -> None:
    meta, _content = _ebook_meta(tmp_path)
    meta.genres = []
    meta.book_language = "Portuguese"
    meta.author = "JANE FICTIONAL"
    notes = {item.key: item.note for item in asyncio.run(MyAnonamouse(CONFIG).get_payload_preview(meta)).fields}
    assert "not detected" in notes["main_cat"]
    assert "not detected" in notes["categories"]
    assert "--book-language pt-BR" in notes["language"]
    assert "upper- or lower-case" in notes["authors"]


def test_only_undetected_values_are_asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    meta.genres = ["Adventure"]  # Action/Adventure exists for both main types
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)
    # Unattended, the missing main type stops the run.
    assert asyncio.run(tracker.upload(meta)) is False

    meta.answers = {"myanonamouse.main_type": "1"}
    assert asyncio.run(tracker.upload(meta)) is True
    saved = _saved(tmp_path)
    assert saved["main_cat"] == 1
    # The categories are detected again for the answered main type.
    assert saved["categories"] == [1]


def test_upload_refuses_a_public_torrent_and_forbidden_formats(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content, private=False)
    assert asyncio.run(tracker.upload(meta)) is False

    (content / "extras.zip").write_bytes(b"zip")
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is False
    assert not (tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json").exists()


def test_forbidden_author_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    meta.payload_edits = {"MYANONAMOUSE": {"authors": "Simon Scarrow"}}
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is False


# ------------------------------------------------------------------ duplicate search


def _item(tid: int, title: str, author: str, *, main_cat: int = 14, vip: str = "0", added: str = "2024-01-01 10:00:00", isbn: str = "") -> dict[str, Any]:
    return {
        "id": str(tid),
        "title": title,
        "author_info": json.dumps({"1": author}),
        "narrator_info": "",
        "series_info": json.dumps({"7": ["The Orchard Cycle", "2"]}),
        "main_cat": str(main_cat),
        "catname": "Ebooks - Fantasy",
        "filetypes": "epub pdf",
        "lang_code": "ENG",
        "vip": vip,
        "added": added,
        "size": "1000",
        "isbn": isbn,
    }


def test_build_queries_are_distinct_and_capped() -> None:
    queries = rules.build_queries(
        title="The Clockwork Orchard: A Gardener's Guide",
        authors=["Jane Fictional"],
        series="The Orchard Cycle",
        file_stem="Jane Fictional - The Clockwork Orchard (retail)",
    )
    assert len(queries) == rules.MAX_SEARCHES
    assert queries[0] == rules.SearchQuery("The Clockwork Orchard Jane Fictional", ("title", "author"), "title and author")
    assert [q.why for q in queries] == ["title and author", "title", "full title with subtitle", "series and author", "file name"]
    assert all(not set(q.text) & set(":()'-") for q in queries)
    payload = queries[0].payload()
    assert payload["tor"]["srchIn"] == ["title", "author"]  # type: ignore[index]
    assert rules.build_queries(title="", authors=[]) == []
    assert rules.search_text("Jane_Fictional-The_Clockwork_Orchard") == "Jane Fictional The Clockwork Orchard"


def test_parse_and_score_candidates() -> None:
    parsed = rules.parse_candidate(_item(11, "The Clockwork Orchard", "Jane Fictional", isbn="978-0-00-000000-2"))
    assert parsed is not None
    assert parsed.authors == ("Jane Fictional",)
    assert parsed.series == ("The Orchard Cycle #2",)
    assert parsed.filetypes == ("epub", "pdf")
    assert parsed.link == "https://www.myanonamouse.net/t/11"
    scored = rules.score_candidate(parsed, title="The Clockwork Orchard: A Guide", authors=["Jane  Fictional"], isbn="9780000000002", audiobook=False)
    assert set(scored.reasons) == {"same title", "same author", "same ISBN", "same main category (E-Books)"}
    other = rules.score_candidate(
        rules.parse_candidate(_item(12, "A Different Book", "Jane Fictional")), title="The Clockwork Orchard", authors=["Jane Fictional"], audiobook=False
    )  # type: ignore[arg-type]
    assert rules.likely_duplicates([scored, other]) == [scored]
    assert rules.parse_candidate({"id": "x"}) is None


def test_title_similarity_ignores_accents_and_needs_three_words_to_contain() -> None:
    assert rules.title_similarity("A Noite em que Te Conheci", "a noite em que te conheci") == 1.0
    assert rules.title_similarity("Coração Fictício", "Coracao Ficticio") == 1.0
    assert rules.title_similarity("Dune", "Dune Messiah") < 0.8
    assert rules.title_similarity("The Clockwork Orchard Garden", "The Clockwork Orchard Garden Omnibus Edition") >= 0.9


def test_earliest_copy_decides_vip() -> None:
    older = rules.parse_candidate(_item(1, "T", "A", vip="1", added="2020-01-01 00:00:00"))
    newer = rules.parse_candidate(_item(2, "T", "A", added="2023-01-01 00:00:00"))
    audio = rules.parse_candidate(_item(3, "T", "A", main_cat=13, added="2010-01-01 00:00:00"))
    assert rules.earliest_in_main_cat([newer, older, audio], 14) == older  # type: ignore[list-item]


def _fake_search(monkeypatch: pytest.MonkeyPatch, replies: list[list[dict[str, Any]] | Exception]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def search(payload: dict[str, Any], api_key: str) -> list[dict[str, Any]]:
        assert api_key == "fictional-session"
        sent.append(payload)
        reply = replies[len(sent) - 1] if len(sent) <= len(replies) else []
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(mam_module, "search_torrents", search)
    return sent


def _search_meta() -> Meta:
    return Meta(
        category="BOOK",
        uuid="search",
        title="The Clockwork Orchard",
        author="Jane Fictional",
        book_series="The Orchard Cycle",
        filelist=["/media/Jane Fictional - The Clockwork Orchard.epub"],
    )


def test_search_runs_at_most_five_queries_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _fake_search(monkeypatch, [])
    tracker = MyAnonamouse(SEARCH_CONFIG)
    meta = _search_meta()
    assert asyncio.run(tracker.search_existing(meta)) == []
    assert 1 <= len(sent) <= rules.MAX_SEARCHES
    asyncio.run(tracker.search_existing(meta))
    assert len(sent) <= rules.MAX_SEARCHES  # the second call reuses the results


def test_search_stops_at_a_clear_duplicate(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _fake_search(monkeypatch, [[_item(21, "The Clockwork Orchard", "Jane Fictional", vip="1")]])
    dupes = asyncio.run(MyAnonamouse(SEARCH_CONFIG).search_existing(_search_meta()))
    assert len(sent) == 1
    assert dupes == [
        {
            "name": "The Clockwork Orchard by Jane Fictional",
            "size": 1000,
            "link": "https://www.myanonamouse.net/t/21",
            "id": 21,
            "type": "epub",
            "flags": ["VIP"],
        }
    ]


def test_refused_session_stops_the_searches(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _fake_search(monkeypatch, [PermissionError("not signed in")])
    tracker = MyAnonamouse(SEARCH_CONFIG)
    meta = _search_meta()
    assert asyncio.run(tracker.search_existing(meta)) == []
    assert len(sent) == 1
    result = asyncio.run(tracker._search(meta))
    assert result is not None and not result.complete


def test_no_session_cookie_means_no_search(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _fake_search(monkeypatch, [])
    assert asyncio.run(MyAnonamouse(CONFIG).search_existing(_search_meta())) == []
    assert sent == []


def test_search_endpoint_reply_handling(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = iter(
        [
            httpx.Response(200, json={"data": [_item(5, "T", "A")], "total": 1}),
            httpx.Response(200, json={"error": "Nothing returned, out of 0"}),
            httpx.Response(403, text="Error, you are not signed in <br />Other error"),
            httpx.Response(200, text="Error, you are not signed in"),
            httpx.Response(200, json={"error": "Something else"}),
        ]
    )
    requests: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return next(replies)

    monkeypatch.setattr(mam_api.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    payload = rules.SearchQuery("T", ("title",), "title").payload()
    assert [i["id"] for i in asyncio.run(mam_api.search_torrents(payload, "fictional-session"))] == ["5"]
    assert requests[0].url == mam_api.SEARCH_URL
    assert "mam_id=fictional-session" in requests[0].headers["cookie"]
    assert json.loads(requests[0].content)["tor"]["text"] == "T"
    assert asyncio.run(mam_api.search_torrents(payload, "fictional-session")) == []
    for _ in range(2):
        with pytest.raises(PermissionError):
            asyncio.run(mam_api.search_torrents(payload, "fictional-session"))
    with pytest.raises(RuntimeError):
        asyncio.run(mam_api.search_torrents(payload, "fictional-session"))


def test_upload_reuses_the_duplicate_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _fake_search(monkeypatch, [[_item(31, "The Clockwork Orchard", "Jane Fictional", vip="1")]])
    meta, content = _ebook_meta(tmp_path)
    tracker = MyAnonamouse(SEARCH_CONFIG)
    _fake_torrent_creation(tracker, content)

    dupes = asyncio.run(tracker.search_existing(meta))
    assert [d["id"] for d in dupes] == [31]
    assert asyncio.run(tracker.upload(meta)) is True
    assert len(sent) == 1


# ------------------------------------------------------------------ MediaInfo privacy


def test_mediainfo_runs_on_the_bare_file_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "home" / "fictional-user" / "Audiobooks"
    folder.mkdir(parents=True)
    audio = folder / "Fictional Tale.m4b"
    audio.write_bytes(b"audio")
    calls: list[dict[str, Any]] = []

    def fake_mediainfo(path: str, **kwargs: Any) -> str:
        calls.append({"path": path, **kwargs})
        return json.dumps({"media": {"@ref": path, "track": []}})

    monkeypatch.setattr(mam_module, "run_mediainfo", fake_mediainfo)
    meta = Meta(category="BOOK", filelist=[str(audio)])
    report = asyncio.run(MyAnonamouse(CONFIG)._media_info(meta, 1))

    assert calls == [{"path": "Fictional Tale.m4b", "output": "JSON", "full": False, "cwd": audio.resolve().parent}]
    assert report is not None and "fictional-user" not in report


def test_mediainfo_that_still_names_the_folder_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "Fictional Tale.m4b"
    audio.write_bytes(b"audio")
    monkeypatch.setattr(mam_module, "run_mediainfo", lambda _path, **_kwargs: json.dumps({"media": {"@ref": str(audio.resolve())}}))
    assert asyncio.run(MyAnonamouse(CONFIG)._media_info(Meta(category="BOOK", filelist=[str(audio)]), 1)) is None


def test_leaked_folder_finds_every_json_spelling() -> None:
    folder = Path("C:/Users/fictional-user/Audiobooks") if Path("C:/").drive else Path("/home/fictional-user/Audiobooks")
    assert leaked_folder(json.dumps({"@ref": str(folder / "a.m4b")}), folder)
    assert leaked_folder(str(folder).replace("\\", "/") + "/a.m4b", folder)
    assert not leaked_folder(json.dumps({"@ref": "a.m4b"}), folder)
