from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from src import trackerstatus
from src.meta import Meta
from src.trackers.UNIT3D.cinematik import Cinematik
from src.trackers.UNIT3D.retromoviesclub import RetroMoviesClub


class _Helper:
    def __init__(self, answer: bool = False) -> None:
        self.answer = answer
        self.questions: list[str] = []

    async def prompt_yes_no(self, message: str, default: bool = False) -> bool:
        del default
        self.questions.append(message)
        return self.answer


@pytest.fixture
def attended(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trackerstatus.sys, "stdin", SimpleNamespace(closed=False))


def _rmc() -> RetroMoviesClub:
    return RetroMoviesClub.__new__(RetroMoviesClub)


async def _run(name: str, tracker: Any, meta: Meta, helper: _Helper) -> bool:
    return await trackerstatus.TrackerStatusManager({})._run_additional_checks(name, tracker, meta, helper)


def _tracker_lines(caplog: pytest.LogCaptureFixture, name: str) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith(f"{name}:")]


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["MOVIE", ""])
async def test_rmc_known_year_after_2000_is_skipped_without_a_prompt(category: str, attended: None, caplog: pytest.LogCaptureFixture) -> None:
    helper = _Helper(answer=True)
    meta = Meta(category=category, year=2006)

    with caplog.at_level("INFO", logger="UploadAssistant"):
        assert await _run("RETROMOVIESCLUB", _rmc(), meta, helper) is False  # noqa: S101

    assert helper.questions == []  # noqa: S101
    assert meta.tracker_status["RETROMOVIESCLUB"]["status_message"] == "released 2006; tracker only accepts movies from 2000 or earlier"  # noqa: S101
    lines = _tracker_lines(caplog, "RETROMOVIESCLUB")
    assert len(lines) == 1  # noqa: S101
    assert "skipped" in lines[0] and "released 2006; tracker only accepts movies from 2000 or earlier" in lines[0]  # noqa: S101


@pytest.mark.asyncio
async def test_rmc_non_movie_category_is_skipped_without_a_prompt(attended: None) -> None:
    helper = _Helper(answer=True)
    meta = Meta(category="TV", year=1995)

    assert await _run("RETROMOVIESCLUB", _rmc(), meta, helper) is False  # noqa: S101

    assert helper.questions == []  # noqa: S101
    assert meta.tracker_status["RETROMOVIESCLUB"]["status_message"] == "category is TV; tracker only accepts movies"  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False])
async def test_rmc_unknown_category_still_asks_to_upload_anyway(attended: None, answer: bool) -> None:
    """An empty (undetected) category is not a certain violation, so the user is asked."""
    helper = _Helper(answer=answer)
    meta = Meta(category="", year=1995)

    assert await _run("RETROMOVIESCLUB", _rmc(), meta, helper) is answer  # noqa: S101
    assert helper.questions == ["RETROMOVIESCLUB: one or more upload checks failed. Do you want to proceed with the upload anyway?"]  # noqa: S101


@pytest.mark.asyncio
async def test_rmc_unknown_category_unattended_is_skipped(attended: None) -> None:
    helper = _Helper(answer=True)

    assert await _run("RETROMOVIESCLUB", _rmc(), Meta(category="", unattended=True), helper) is False  # noqa: S101
    assert helper.questions == []  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("year", [1999, 2000, None])
async def test_rmc_old_or_unknown_year_passes(attended: None, year: int | None) -> None:
    helper = _Helper()
    meta = Meta(category="MOVIE", year=year)

    assert await _run("RETROMOVIESCLUB", _rmc(), meta, helper) is True  # noqa: S101
    assert helper.questions == []  # noqa: S101
    assert "status_message" not in meta.tracker_status.get("RETROMOVIESCLUB", {})  # noqa: S101


@pytest.mark.asyncio
async def test_cinematik_non_disc_is_skipped_without_a_prompt(attended: None) -> None:
    helper = _Helper(answer=True)
    tracker = Cinematik.__new__(Cinematik)
    meta = Meta(category="MOVIE", is_disc="")

    assert await _run("CINEMATIK", tracker, meta, helper) is False  # noqa: S101
    assert helper.questions == []  # noqa: S101
    assert meta.tracker_status["CINEMATIK"]["status_message"] == "not a disc; tracker only accepts disc-based content"  # noqa: S101

    assert await _run("CINEMATIK", tracker, Meta(category="MOVIE", is_disc="BDMV"), helper) is True  # noqa: S101


def _plain_false_sync(_meta: Meta) -> bool:
    return False


async def _plain_false_async(_meta: Meta) -> bool:
    return False


def _definitive_sync(_meta: Meta) -> bool:
    from src.exceptions import TrackerRuleError

    raise TrackerRuleError("fixture rule broken")


async def _definitive_async(_meta: Meta) -> bool:
    from src.exceptions import TrackerRuleError

    raise TrackerRuleError("fixture rule broken")


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [_plain_false_sync, _plain_false_async])
@pytest.mark.parametrize("answer", [True, False])
async def test_plain_false_still_asks_to_upload_anyway(attended: None, check: Callable[[Meta], Any], answer: bool) -> None:
    helper = _Helper(answer=answer)

    assert await _run("FIXTURE", SimpleNamespace(get_additional_checks=check), Meta(), helper) is answer  # noqa: S101
    assert helper.questions == ["FIXTURE: one or more upload checks failed. Do you want to proceed with the upload anyway?"]  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [_definitive_sync, _definitive_async])
async def test_definitive_failure_from_sync_or_async_check_skips_without_a_prompt(attended: None, check: Callable[[Meta], Any]) -> None:
    helper = _Helper(answer=True)
    meta = Meta()

    assert await _run("FIXTURE", SimpleNamespace(get_additional_checks=check), meta, helper) is False  # noqa: S101
    assert helper.questions == []  # noqa: S101
    assert meta.tracker_status["FIXTURE"]["status_message"] == "fixture rule broken"  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [_plain_false_async, _definitive_async])
async def test_unattended_failures_are_skipped_without_a_prompt(attended: None, check: Callable[[Meta], Any]) -> None:
    helper = _Helper(answer=True)

    assert await _run("FIXTURE", SimpleNamespace(get_additional_checks=check), Meta(unattended=True), helper) is False  # noqa: S101
    assert helper.questions == []  # noqa: S101


@pytest.mark.asyncio
async def test_tracker_without_checks_passes(attended: None) -> None:
    helper = _Helper()

    assert await _run("FIXTURE", SimpleNamespace(), Meta(), helper) is True  # noqa: S101
    assert helper.questions == []  # noqa: S101


@pytest.mark.asyncio
@pytest.mark.parametrize("check", [_definitive_sync, _definitive_async])
async def test_run_tracker_checks_reports_definitive_failure_as_false(check: Callable[[Meta], Any], caplog: pytest.LogCaptureFixture) -> None:
    tracker = SimpleNamespace(tracker="FIXTURE", get_additional_checks=check)

    with caplog.at_level("INFO", logger="UploadAssistant"):
        assert await trackerstatus.run_tracker_checks(tracker, Meta()) is False  # noqa: S101

    assert any("FIXTURE:" in line and "fixture rule broken" in line for line in _tracker_lines(caplog, "FIXTURE"))  # noqa: S101
