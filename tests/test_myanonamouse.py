# ruff: noqa: S101
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from torf import Torrent

from src.meta import Meta
from src.trackers import myanonamouse_rules as rules
from src.trackers.myanonamouse import MyAnonamouse, torrent_errors
from src.trackersetup import STATIC_AUTH_TYPES, tracker_class_map

ANNOUNCE = "https://t.myanonamouse.net/tracker.php/FictionalKey_123/announce"
CONFIG: dict[str, Any] = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": ANNOUNCE}}}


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


def test_unattended_runs_and_missing_announce_are_refused() -> None:
    assert not asyncio.run(MyAnonamouse(CONFIG).get_additional_checks(Meta(category="BOOK", unattended=True)))
    no_announce = {"DEFAULT": {}, "TRACKERS": {"MYANONAMOUSE": {"announce_url": "https://example.invalid/announce"}}}
    assert not asyncio.run(MyAnonamouse(no_announce).get_additional_checks(Meta(category="BOOK")))
    assert asyncio.run(MyAnonamouse(CONFIG).get_additional_checks(Meta(category="BOOK")))


def _ebook_meta(tmp_path: Path) -> tuple[Meta, Path]:
    content = tmp_path / "media" / "The Clockwork Orchard"
    content.mkdir(parents=True)
    (content / "The Clockwork Orchard.epub").write_bytes(b"fictional epub" * 100)
    (tmp_path / "tmp" / "mam").mkdir(parents=True)
    meta = Meta(
        category="BOOK",
        base_dir=str(tmp_path),
        uuid="mam",
        path=str(content),
        title="The Clockwork Orchard",
        author="Jane Fictional",
        book_language="English",
        overview="A fictional overview.",
        tracker_status={"MYANONAMOUSE": {}},
    )
    meta.answers = {
        "myanonamouse.searched": "yes",
        "myanonamouse.media_type": "2",
        "myanonamouse.main_type": "1",
        "myanonamouse.categories": "13, Urban Fantasy",
        "myanonamouse.title": "The Clockwork Orchard",
        "myanonamouse.authors": "Jane Fictional",
        "myanonamouse.language": "English",
        "myanonamouse.subtitle": "",
        "myanonamouse.series": "The Orchard Cycle",
        "myanonamouse.series_number": "2",
        "myanonamouse.isbn": "",
        "myanonamouse.tags": "Retail, first edition",
        "myanonamouse.use_overview": "yes",
        "myanonamouse.flags": "vio, clang",
        "myanonamouse.thumbnail": "",
        "myanonamouse.save": "yes",
        "myanonamouse.add_to_client": "no",
    }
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


def test_upload_writes_the_fast_fillout_and_sends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)

    assert asyncio.run(tracker.upload(meta)) is True

    saved = json.loads((tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json").read_text(encoding="utf-8"))
    assert saved == {
        "title": "The Clockwork Orchard",
        "authors": ["Jane Fictional"],
        "series": [{"name": "The Orchard Cycle", "number": "2"}],
        "main_cat": 1,
        "mediaType": 2,
        "categories": [13, 53],
        "language": 1,
        "tags": "Retail, first edition",
        "description": "A fictional overview.",
        "flags": ["vio", "cLang"],
    }
    status = meta.tracker_status["MYANONAMOUSE"]
    assert status["skip_client_injection"] is True
    assert "Nothing was sent" in status["status_message"]
    # Answers are not remembered: the next run asks again.
    assert not any(key.startswith("myanonamouse.") for key in meta.manual_answers)


def test_upload_stops_without_the_duplicate_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_network(monkeypatch)
    meta, content = _ebook_meta(tmp_path)
    meta.answers["myanonamouse.searched"] = "no"
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)

    assert asyncio.run(tracker.upload(meta)) is False
    assert not (tmp_path / "tmp" / "mam" / "[MYANONAMOUSE]fast_fillout.json").exists()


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
    meta.answers["myanonamouse.authors"] = "Simon Scarrow"
    tracker = MyAnonamouse(CONFIG)
    _fake_torrent_creation(tracker, content)
    assert asyncio.run(tracker.upload(meta)) is False
