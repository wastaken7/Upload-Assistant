# ruff: noqa: S101
"""Exercise the final CLI and WebUI summaries without contacting trackers."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src import trackerstatus, webui_events
from src.meta import Meta


@pytest.fixture
def review(monkeypatch, capsys):
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "animez-dupe-summary")
    monkeypatch.setattr(webui_events, "_current_item", None)
    monkeypatch.setattr(trackerstatus, "record_event_async", AsyncMock())
    config = {"DEFAULT": {}, "TRACKERS": {"ANIMEZ": {"announce_url": "https://tracker.example/announce"}}}

    async def run(*answers, mixed=False, failed=False, unattended=False, confirm=False):
        responses = iter(answers)

        async def prompt(_helper, question, *, default=False):
            prompt_id = webui_events.prompt_open("yes_no", question, default=default)
            webui_events.prompt_close(prompt_id)
            return next(responses)

        monkeypatch.setattr(trackerstatus.UploadHelper, "prompt_yes_no", prompt)
        names = ["ANIMEZ", "EXOTICAZ"] if mixed else ["ANIMEZ"]
        for name in names:
            results = [{"id": 23, "anime_id": 17, "name": "Example - 03 [Other]"}] if name == "ANIMEZ" else []
            search = AsyncMock(return_value=results)
            if name == "ANIMEZ" and failed:
                search.side_effect = ValueError("incomplete catalog")
            tracker = SimpleNamespace(tracker=name, banned_groups=[], get_name=AsyncMock(return_value="Example"), search_existing=search)
            monkeypatch.setitem(trackerstatus.tracker_class_map, name, Mock(return_value=tracker, supported_categories=("TV",)))
        meta = Meta(category="TV", name="Example S01E03", episode="E03", trackers=names, unattended=unattended, unattended_confirm=confirm)
        webui_events.begin_item("Example.mkv", 1, 1)
        count = await trackerstatus.TrackerStatusManager(config).process_all_trackers(meta)
        prefix = webui_events.event_prefix("animez-dupe-summary")
        events = [json.loads(line[len(prefix) :]) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
        prompts = [event for event in events if event["kind"] == "prompt" and event["action"] == "open"]
        statuses = {event["tracker"]: event for event in events if event["kind"] == "tracker"}
        return count, prompts, statuses

    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("approve", [False, True])
async def test_animez_review_is_never_reported_as_clear(review, caplog, approve, mixed):
    count, prompts, statuses = await review(approve, True, mixed=mixed)
    assert count == int(approve) + int(mixed)
    assert prompts[0]["context"]["kind"] == "dupes"
    assert prompts[0]["default"] is False
    animez = statuses["ANIMEZ"]
    assert animez["status"] == ("pending" if approve else "dupe")
    assert not any("ANIMEZ" in message and "no potential dupes" in message.lower() for message in caplog.messages)
    if approve or mixed:
        final = prompts[1]
        assert final["question"] == ("Upload to all?" if mixed and approve else "Upload?")
        assert final["default"] is False
        context = final["context"]
        assert context["kind"] == "dupe_clear"
        assert context["clear_trackers"] == ("EXOTICAZ" if mixed else "")
        assert context["dupe_trackers"] == ("" if approve else "ANIMEZ")
        if approve:
            assert "Possible duplicates" in animez["message"]
            assert context["check_messages"] == [f"ANIMEZ: {animez['message']}"]
        else:
            assert not context.get("check_messages")
    else:
        assert len(prompts) == 1
    if mixed:
        assert statuses["EXOTICAZ"]["message"] == "No potential dupes found"


@pytest.mark.asyncio
async def test_animez_override_still_requires_final_consent(review):
    count, prompts, statuses = await review(True, False)
    assert len(prompts) == 2
    assert count == 0
    assert statuses["ANIMEZ"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_animez_unattended_confirmation_reports_override(review, caplog):
    count, prompts, statuses = await review(True, unattended=True, confirm=True)
    assert count == len(prompts) == 1
    assert "Possible duplicates" in statuses["ANIMEZ"]["message"]
    assert "no potential dupes" not in caplog.text.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("unattended", [False, True])
async def test_animez_failed_search_cannot_be_overridden(review, unattended):
    count, prompts, statuses = await review(failed=True, unattended=unattended)
    assert not prompts
    assert count == 0
    assert statuses["ANIMEZ"]["status"] == "skipped"
    assert "Duplicate search failed" in statuses["ANIMEZ"]["message"]
