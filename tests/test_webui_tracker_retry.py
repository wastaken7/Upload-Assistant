# ruff: noqa: S101
import hashlib
import io
import json
import os
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

import web_ui.context as webui_context
import web_ui.paths as webui_paths
import web_ui.processes as webui_processes
import web_ui.security as webui_security
import web_ui.server as server
import web_ui.session_state as webui_session_state
import web_ui.sessions as webui_sessions
import web_ui.tracker_retry as tracker_retry
from src import webui_events


class FeedStream:
    def __init__(self) -> None:
        self._chars: queue.Queue[str] = queue.Queue()

    def feed(self, text: str) -> None:
        for char in text:
            self._chars.put(char)

    def end(self) -> None:
        self._chars.put("")

    def read(self, _size: int = 1) -> str:
        return self._chars.get()


class FakeProcess:
    pid = 1

    def __init__(self) -> None:
        self.stdin = io.StringIO()
        self.stdout = FeedStream()
        self.stderr = io.StringIO()
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, _timeout: float | None = None) -> int | None:
        return self.returncode

    def exit(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.end()


def _wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.02)


def _gui_line(**event: object) -> str:
    return f"\n{webui_events.event_prefix(webui_processes._GUI_EVENT_NONCE)}{json.dumps(event)}\n"


def _logged_events(session_id: str) -> list[dict[str, object]]:
    state = webui_session_state.active_processes[session_id]
    with webui_sessions._session_condition(state):
        return [json.loads(payload) for _seq, payload in webui_sessions._session_events(state)]


def _start(session_id: str, args: str = "") -> object:
    """Start an upload and wait until its controller runs; returns the open stream."""
    response = server.app.test_client().post("/api/execute", json={"path": RELEASE, "args": args, "session_id": session_id}, buffered=False)
    assert response.status_code == 200
    for chunk in response.response:  # type: ignore[attr-defined]
        event = json.loads(chunk.decode().removeprefix("data: "))
        assert event["type"] != "error", event
        if event["type"] == "replay_done":
            return response
    raise AssertionError("stream ended before the upload started")


def _join_session_threads() -> None:
    for thread in threading.enumerate():
        if thread.name.startswith("webui-session-"):
            thread.join(timeout=10)


RELEASE = "Fictional Journey 2024"


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """Run uploads against FakeProcesses and record each launched command and environment."""
    release = str(tmp_path / RELEASE)
    monkeypatch.setattr(webui_session_state, "active_processes", {})
    monkeypatch.setattr(webui_security, "_is_authenticated", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: True)
    monkeypatch.setattr(webui_security, "_verify_same_origin", lambda: True)
    monkeypatch.setattr(webui_security, "_get_bearer_from_header", lambda: None)
    monkeypatch.setattr(webui_paths, "_validate_execution_path", lambda path, **_kwargs: str(Path(release).parent / Path(path).name))
    monkeypatch.setattr(webui_paths, "_assert_safe_resolved_path", lambda _: None)
    monkeypatch.setattr(webui_paths, "_validate_upload_assistant_args", lambda args, **_kwargs: list(args))
    monkeypatch.setattr(webui_processes, "_close_webui_process_io", lambda _: None)
    monkeypatch.setattr(webui_processes, "_terminate_process_tree", lambda process: process.exit(-15) or True)
    monkeypatch.setattr(webui_sessions, "_webui_session_settings", lambda: (True, 0.0))
    monkeypatch.setattr(tracker_retry, "supported_tracker_names", lambda: {"FAKE", "OTHER", "DUPE"})
    launches: list[tuple[list[str], dict[str, str], FakeProcess]] = []

    def spawn(command: list[str], _base_dir: Path, env: dict[str, str]):
        process = FakeProcess()
        launches.append((command, env, process))
        return process, "subprocess"

    monkeypatch.setattr(webui_processes, "_spawn_webui_upload_process", spawn)

    def finished_run(session_id: str, args: str, *trackers: tuple[str, str], item: dict[str, object] | None = None, **extra: object) -> None:
        """Run an upload whose trackers end with the given (tracker, status) results."""
        response = _start(session_id, args)
        process = launches[-1][2]
        # upload.py always announces the item before its tracker results.
        process.stdout.feed(_gui_line(kind="item", **(item or {"index": 1, "total": 1, "name": RELEASE})))
        for tracker, status in trackers:
            process.stdout.feed(_gui_line(kind="tracker", tracker=tracker, status=status, item=1, **extra))
        process.exit(0)
        _wait_for(lambda: webui_session_state.active_processes[session_id].get("finished") is True)
        response.close()  # type: ignore[attr-defined]

    yield release, launches, finished_run
    for _command, _env, process in launches:
        process.exit(0)
    _join_session_threads()


def _retry(session_id: str, trackers: object, item: object = 1):
    return server.app.test_client().post("/api/session_retry", json={"session_id": session_id, "item": item, "trackers": trackers})


def test_retry_reruns_only_the_failed_trackers_in_the_same_session(harness) -> None:
    release, launches, finished_run = harness
    finished_run("retry", "--trackers FAKE,OTHER,DUPE -tpc 3 --delete-tmp --debug", ("FAKE", "failed"), ("OTHER", "failed"), ("DUPE", "dupe"))

    response = _retry("retry", ["fake", "OTHER"])
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"success": True, "item": 1, "trackers": ["FAKE", "OTHER"]}

    command, env, process = launches[-1]
    # Same release (same tmp/<name> folder), the original options, only the failed trackers.
    assert command[3:] == [release, "--debug", "--trackers", "FAKE,OTHER", "--trackers-pass", "1"]
    assert env[webui_events.GUI_ITEM_POSITION_ENV] == "1/1"
    state = webui_session_state.active_processes["retry"]
    assert state["finished"] is False

    process.stdout.feed(_gui_line(kind="tracker", tracker="FAKE", status="success", item=1))
    process.stdout.feed(_gui_line(kind="tracker", tracker="OTHER", status="failed", item=1))
    process.exit(0)
    _wait_for(lambda: state.get("finished") is True)

    events = _logged_events("retry")
    types = [event["type"] for event in events]
    # The retry follows the first run in the same log, so the results view shows both.
    assert types.index("retry") > types.index("exit")
    assert next(event for event in events if event["type"] == "retry") | {"seq": 0} == {"type": "retry", "item": 1, "trackers": ["FAKE", "OTHER"], "seq": 0}
    assert tracker_retry.failed_trackers(state, 1) == {"OTHER"}


def test_retry_refuses_trackers_that_did_not_fail(harness) -> None:
    _release, launches, finished_run = harness
    finished_run("refuse", "", ("FAKE", "failed"), ("DUPE", "dupe"), ("OTHER", "skipped"))
    launched = len(launches)

    for trackers in (["DUPE"], ["OTHER"], ["FAKE", "DUPE"], ["NOPE"], [], "FAKE", [""]):
        assert _retry("refuse", trackers).status_code == 400, trackers
    assert _retry("refuse", ["FAKE"], item=2).status_code == 400
    assert _retry("refuse", ["FAKE"], item=True).status_code == 400
    assert _retry("missing", ["FAKE"]).status_code == 404
    assert len(launches) == launched


def test_retry_refuses_trackers_that_are_not_supported(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    finished_run("unsupported", "", ("FAKE", "failed"))
    monkeypatch.setattr(tracker_retry, "supported_tracker_names", lambda: {"OTHER"})

    response = _retry("unsupported", ["FAKE"])
    assert response.status_code == 400
    assert "FAKE" in response.get_json()["error"]
    assert len(launches) == 1


def test_running_session_cannot_be_retried(harness) -> None:
    _release, launches, _finished_run = harness
    response = _start("busy")
    assert len(launches) == 1
    assert _retry("busy", ["FAKE"]).status_code == 409
    response.close()  # type: ignore[attr-defined]


def test_retry_needs_a_web_session_and_csrf(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    finished_run("guarded", "", ("FAKE", "failed"))

    monkeypatch.setattr(webui_security, "_verify_csrf_header", lambda: False)
    assert _retry("guarded", ["FAKE"]).status_code == 403
    monkeypatch.setattr(webui_security, "_is_authenticated", lambda: False)
    assert _retry("guarded", ["FAKE"]).status_code == 401
    assert len(launches) == 1


def test_queue_runs_cannot_be_retried_when_the_path_expands_to_several_releases(harness) -> None:
    _release, launches, finished_run = harness
    finished_run("folder-queue", "--queue fictional", ("FAKE", "failed"))

    assert _retry("folder-queue", ["FAKE"]).status_code == 400
    assert len(launches) == 1


def test_retry_arguments_drop_tracker_selection_and_tmp_cleanup() -> None:
    run_args = ["--trackers", "FAKE,OTHER", "-rtk", "DUPE", "--trackers-pass=2", "-dtmp", "-dm", "--cleanup", "--upload-at", "22:00", "--debug", "-s", "4"]
    item_args = ["-tk=OTHER", "--tag", "FiCTiON"]

    assert tracker_retry.retry_arguments(run_args, item_args, ["FAKE"]) == ["--debug", "-s", "4", "--tag", "FiCTiON", "--trackers", "FAKE", "--trackers-pass", "1"]
    assert tracker_retry.is_retryable_args(["--debug"])
    assert not tracker_retry.is_retryable_args(["--site-upload", "FAKE"])
    assert not tracker_retry.is_retryable_args(["--queue=fictional"])


def test_execution_items_keep_each_queue_item_with_its_own_arguments(tmp_path, monkeypatch) -> None:
    queue_file = tmp_path / "webui_queue_1.txt"
    content = '"/media/Fictional Journey 2024" --tag FiCTiON\n\n/media/Fictional.Voyage.S01E02.mkv\n'
    queue_file.write_text(content, encoding="utf-8")
    monkeypatch.setattr(webui_paths, "_generated_queues", {os.path.normcase(os.path.realpath(queue_file)): hashlib.sha256(queue_file.read_bytes()).hexdigest()})

    assert tracker_retry.execution_items(str(queue_file)) == [
        ("/media/Fictional Journey 2024", ["--tag", "FiCTiON"]),
        ("/media/Fictional.Voyage.S01E02.mkv", []),
    ]
    assert tracker_retry.execution_items(str(tmp_path / "Fictional Journey 2024")) == [(str(tmp_path / "Fictional Journey 2024"), [])]


def test_failed_trackers_follow_the_latest_result_per_item() -> None:
    state: dict[str, object] = {}
    for event in (
        {"kind": "tracker", "tracker": "fake", "status": "pending", "item": 1},
        {"kind": "tracker", "tracker": "FAKE", "status": "failed", "item": 1},
        {"kind": "tracker", "tracker": "OTHER", "status": "failed", "item": 2},
        {"kind": "tracker", "tracker": "DUPE", "status": "dupe", "item": 1},
        {"kind": "stage", "key": "upload", "status": "fail", "item": 1},
        {"kind": "tracker", "tracker": "BAD", "status": "failed", "item": "1"},
    ):
        tracker_retry.record_gui_event(state, event)

    assert tracker_retry.failed_trackers(state, 1) == {"FAKE"}
    assert tracker_retry.failed_trackers(state, 2) == {"OTHER"}
    tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "FAKE", "status": "success", "item": 1})
    assert tracker_retry.failed_trackers(state, 1) == set()


def test_retry_events_keep_the_original_item_position(monkeypatch, capsys) -> None:
    monkeypatch.setattr(webui_events, "_current_item", None)
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "retry-position-test")
    monkeypatch.setenv(webui_events.GUI_ITEM_POSITION_ENV, "3/4")
    prefix = webui_events.event_prefix("retry-position-test")

    webui_events.begin_item("/media/Fictional Journey 2024", 1, 1)
    webui_events.tracker_result("FAKE", "success")
    events = [json.loads(line.removeprefix(prefix)) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]

    assert (events[0]["kind"], events[0]["index"], events[0]["total"]) == ("item", 3, 4)
    assert (events[1]["kind"], events[1]["item"]) == ("tracker", 3)

    monkeypatch.setenv(webui_events.GUI_ITEM_POSITION_ENV, "5/4")
    webui_events.begin_item("/media/Fictional Journey 2024", 1, 1)
    assert json.loads(capsys.readouterr().out.strip().removeprefix(prefix))["index"] == 1


def _queue_items(monkeypatch, *items: tuple[str, list[str]]) -> None:
    """Make the next run a WebUI queue of these (path, item arguments) items."""
    monkeypatch.setattr(tracker_retry, "execution_items", lambda _path: [(path, list(args)) for path, args in items])


def test_resumed_queue_retries_the_release_that_failed_not_the_first_queued(harness, monkeypatch) -> None:
    release, launches, finished_run = harness
    parent = Path(release).parent
    # A finished before an interruption; the resumed run skips it and reports B as item 1 of 1.
    _queue_items(monkeypatch, ("/media/Fictional Alpha", ["--tag", "ALPHA"]), ("/media/Fictional Beta", ["--tag", "BETA"]))
    finished_run("resumed", "", ("FAKE", "failed"), item={"index": 1, "total": 1, "name": "Fictional Beta"})

    response = _retry("resumed", ["FAKE"])
    assert response.status_code == 200, response.get_json()
    command, env, _process = launches[-1]
    assert command[3:6] == [str(parent / "Fictional Beta"), "--tag", "BETA"]
    assert env[webui_events.GUI_ITEM_POSITION_ENV] == "1/1"


def test_retry_refuses_when_the_failed_item_cannot_be_matched_to_one_release(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    _queue_items(monkeypatch, ("/one/Fictional Beta", []), ("/two/Fictional Beta", []))
    finished_run("ambiguous", "", ("FAKE", "failed"), item={"index": 1, "total": 2, "name": "Fictional Beta"})
    _queue_items(monkeypatch, ("/media/Fictional Alpha", []))
    finished_run("unknown", "", ("FAKE", "failed"), item={"index": 1, "total": 1, "name": "Fictional Gamma"})

    assert _retry("ambiguous", ["FAKE"]).status_code == 400
    assert _retry("unknown", ["FAKE"]).status_code == 400
    assert len(launches) == 2


def test_queue_item_with_its_own_queue_option_cannot_be_retried(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    _queue_items(monkeypatch, (f"/media/{RELEASE}", ["--queue", "episodes"]))
    finished_run("item-queue", "", ("FAKE", "failed"))

    assert _retry("item-queue", ["FAKE"]).status_code == 400
    assert len(launches) == 1


def test_retry_limits_the_final_tracker_list_to_the_retried_trackers(harness, monkeypatch) -> None:
    import upload
    from src.meta import Meta

    _release, launches, finished_run = harness
    finished_run("restrict", "", ("FAKE", "failed"), ("OTHER", "failed"))
    assert _retry("restrict", ["FAKE"]).status_code == 200
    assert launches[-1][1][webui_events.GUI_RETRY_TRACKERS_ENV] == "FAKE"

    # A user-args.json release rule re-adding a tracker that already succeeded cannot widen it.
    monkeypatch.setenv(webui_events.GUI_RETRY_TRACKERS_ENV, "FAKE")
    meta = Meta(trackers=["FAKE", "AITHER"])
    upload._restrict_to_retry_trackers(meta)
    assert meta.trackers == ["FAKE"]
    monkeypatch.delenv(webui_events.GUI_RETRY_TRACKERS_ENV)
    meta = Meta(trackers=["FAKE", "AITHER"])
    upload._restrict_to_retry_trackers(meta)
    assert meta.trackers == ["FAKE", "AITHER"]


def test_retry_keeps_the_anonymous_choice_made_at_confirmation(harness) -> None:
    _release, launches, finished_run = harness
    item = {"index": 1, "total": 1, "name": RELEASE}
    finished_run("anon-on", "--debug", ("FAKE", "failed"), item={**item, "run_options": {"anon": True}})
    finished_run("anon-off", "--anon -a --debug", ("FAKE", "failed"), item={**item, "run_options": {"anon": False}})

    assert _retry("anon-on", ["FAKE"]).status_code == 200
    assert "--anon" in launches[-1][0]
    launches[-1][2].exit(0)
    _wait_for(lambda: webui_session_state.active_processes["anon-on"].get("finished") is True)
    assert _retry("anon-off", ["FAKE"]).status_code == 200
    assert not {"--anon", "-a"} & set(launches[-1][0])


def test_item_run_options_report_the_anonymous_choice(monkeypatch, capsys) -> None:
    monkeypatch.setattr(webui_events, "_current_item", None)
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "anon-test")
    monkeypatch.delenv(webui_events.GUI_ITEM_POSITION_ENV, raising=False)
    prefix = webui_events.event_prefix("anon-test")

    webui_events.begin_item("/media/Fictional Journey 2024", 1, 1)
    webui_events.update_item(run_options={"anon": True})
    events = [json.loads(line.removeprefix(prefix)) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
    assert events[-1]["run_options"]["anon"] is True


def test_tracker_that_accepted_the_upload_is_not_retryable(harness) -> None:
    _release, launches, finished_run = harness
    finished_run("accepted", "", ("FAKE", "failed"), torrent_id="4242")

    assert tracker_retry.failed_trackers(webui_session_state.active_processes["accepted"], 1) == set()
    assert _retry("accepted", ["FAKE"]).status_code == 400
    assert len(launches) == 1


def test_failed_status_snapshot_keeps_the_accepted_torrent_id(monkeypatch, capsys) -> None:
    monkeypatch.setattr(webui_events, "_current_item", None)
    monkeypatch.setenv(webui_events.GUI_EVENTS_ENV, "1")
    monkeypatch.setenv(webui_events.GUI_EVENT_NONCE_ENV, "accepted-test")
    monkeypatch.delenv(webui_events.GUI_ITEM_POSITION_ENV, raising=False)
    prefix = webui_events.event_prefix("accepted-test")

    webui_events.begin_item("/media/Fictional Journey 2024", 1, 1)
    webui_events.publish_tracker_statuses({"FAKE": {"upload_success": False, "torrent_id": "4242", "status_message": "data error: no .torrent"}}, final=True)
    events = [json.loads(line.removeprefix(prefix)) for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]
    tracker_event = next(event for event in events if event["kind"] == "tracker")
    assert (tracker_event["status"], tracker_event["torrent_id"]) == ("failed", "4242")


def test_retry_command_does_not_publish_item_secrets(harness, monkeypatch) -> None:
    import web_ui.routes.sessions as webui_routes_sessions

    _release, launches, finished_run = harness
    printed: list[str] = []
    monkeypatch.setattr(webui_routes_sessions.console, "print", lambda *args, **_kwargs: printed.append(" ".join(map(str, args))))
    _queue_items(monkeypatch, (f"/media/{RELEASE}", ["--archive-password", "fictional-secret", "--archive-password=other-secret"]))
    finished_run("secret", "", ("FAKE", "failed"))

    assert _retry("secret", ["FAKE"]).status_code == 200
    assert "fictional-secret" in launches[-1][0]
    logged = json.dumps(_logged_events("secret")) + "\n".join(printed)
    assert "Executing:" in logged
    assert "fictional-secret" not in logged
    assert "other-secret" not in logged


def test_retry_refuses_when_another_run_starts_after_the_failed_trackers_were_read(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    finished_run("race", "--trackers FAKE", ("FAKE", "failed"))
    state = webui_session_state.active_processes["race"]

    def another_retry_ran():
        # Another retry reserved, ran and finished between this request's read and its reservation.
        with webui_sessions._session_condition(state):
            state["run_token"] = "another-run"  # noqa: S105
        return {"FAKE", "OTHER", "DUPE"}

    monkeypatch.setattr(tracker_retry, "supported_tracker_names", another_retry_ran)
    launched = len(launches)

    response = _retry("race", ["FAKE"])
    assert response.status_code == 409, response.get_json()
    assert len(launches) == launched


def test_finished_stream_does_not_discard_a_retry_started_after_it(harness, monkeypatch) -> None:
    _release, launches, _finished_run = harness
    # Legacy mode: a session lives only while a browser follows it.
    monkeypatch.setattr(webui_sessions, "_webui_session_settings", lambda: (False, 0.0))
    response = _start("legacy")
    state = webui_session_state.active_processes["legacy"]
    launches[-1][2].exit(0)
    _wait_for(lambda: state.get("finished") is True)
    stream = response.response  # type: ignore[attr-defined]
    for chunk in stream:
        if json.loads(chunk.decode().removeprefix("data: "))["type"] == "finished":
            break

    # A retry reserves the session before this stream's cleanup runs.
    with webui_sessions._session_condition(state):
        state.update({"run_token": "retry-run", "finished": False})
    response.close()  # type: ignore[attr-defined]

    assert webui_session_state.active_processes.get("legacy") is state


def test_retry_refuses_a_tracker_that_succeeded_after_the_failed_trackers_were_read(harness, monkeypatch) -> None:
    _release, launches, finished_run = harness
    finished_run("overlap", "--trackers FAKE", ("FAKE", "failed"))
    state = webui_session_state.active_processes["overlap"]

    def overlapping_retry_succeeded():
        # This request read the new run's token while its results still held the
        # old failure; that run then uploaded FAKE before this request reserves.
        with webui_sessions._session_condition(state):
            tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "FAKE", "status": "success", "item": 1})
        return {"FAKE", "OTHER", "DUPE"}

    monkeypatch.setattr(tracker_retry, "supported_tracker_names", overlapping_retry_succeeded)
    launched = len(launches)

    response = _retry("overlap", ["FAKE"])
    assert response.status_code == 409, response.get_json()
    assert len(launches) == launched
    assert state["finished"] is True


def test_pending_result_does_not_replace_the_last_terminal_result() -> None:
    state: dict[str, object] = {}
    for status in ("pending", "failed", "pending"):
        tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "FAKE", "status": status, "item": 1})
    assert tracker_retry.failed_trackers(state, 1) == {"FAKE"}

    tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "FAKE", "status": "success", "item": 1})
    tracker_retry.record_gui_event(state, {"kind": "tracker", "tracker": "FAKE", "status": "pending", "item": 1})
    assert tracker_retry.failed_trackers(state, 1) == set()


def test_interrupted_retry_leaves_the_tracker_retryable(harness) -> None:
    _release, launches, finished_run = harness
    finished_run("interrupted", "--trackers FAKE", ("FAKE", "failed"))
    assert _retry("interrupted", ["FAKE"]).status_code == 200
    state = webui_session_state.active_processes["interrupted"]
    process = launches[-1][2]

    # The retry replays the failure, reports FAKE as pending again, then is killed.
    process.stdout.feed(_gui_line(kind="item", index=1, total=1, name=RELEASE))
    process.stdout.feed(_gui_line(kind="tracker", tracker="FAKE", status="failed", item=1))
    process.stdout.feed(_gui_line(kind="tracker", tracker="FAKE", status="pending", item=1))
    _wait_for(lambda: any(e.get("type") == "gui" and e["data"].get("status") == "pending" for e in _logged_events("interrupted")))  # type: ignore[union-attr]
    process.exit(-15)
    _wait_for(lambda: state.get("finished") is True)

    assert tracker_retry.failed_trackers(state, 1) == {"FAKE"}
    assert _retry("interrupted", ["FAKE"]).status_code == 200


@pytest.mark.parametrize("selection", ["qui:7", "My Qbit,qbit.movies,qui:7"])
def test_retry_replace_client_still_requires_failed_tracker(harness, monkeypatch, selection):
    monkeypatch.setattr("web_ui.config_store.configured_client_names", lambda: ["qbit.movies", "My Qbit"])
    release, launches, finished_run = harness
    finished_run("routing", "--client previous --debug", ("FAKE", "failed"), ("OTHER", "success"))
    app = server.app.test_client()

    def submit(name, client):
        return app.post("/api/session_retry", json={"session_id": "routing", "trackers": [name], "client": client})

    monkeypatch.setattr("web_ui.config_store._load_config_from_file", lambda _: {"TORRENT_ROUTING": {"enabled": False}})
    assert submit("FAKE", selection).status_code == 400
    monkeypatch.setattr("web_ui.config_store._load_config_from_file", lambda _: {"TORRENT_ROUTING": {"enabled": True}})
    assert submit("OTHER", "qui:7").status_code == 400
    assert submit("FAKE", "--debug").status_code == 400
    assert submit("FAKE", "missing").status_code == 400
    assert submit("FAKE", "qui:0").status_code == 400
    assert submit("FAKE", selection).status_code == 200
    assert launches[-1][0][3:] == [release, "--debug", "--client", selection, "--trackers", "FAKE", "--trackers-pass", "1"]


def test_retry_configured_clients_must_have_displayable_names(harness, monkeypatch):
    valid = "a" * 80
    hidden = [valid + "a", "path/client"]
    monkeypatch.setattr("web_ui.config_store.configured_client_names", lambda: [valid, *hidden])
    monkeypatch.setattr("web_ui.config_store._load_config_from_file", lambda _: {})
    release, launches, finished_run = harness
    finished_run("labels", "--debug", ("FAKE", "failed"))
    app = server.app.test_client()
    data = {"session_id": "labels", "trackers": ["FAKE"]}
    for client in hidden:
        response = app.post("/api/session_retry", json={**data, "client": client})
        assert response.status_code == 400
        assert response.get_json()["error"] == "Invalid retry client"
    assert app.post("/api/session_retry", json={**data, "client": valid}).status_code == 200
    assert launches[-1][0][3:] == [release, "--debug", "--client", valid, "--trackers", "FAKE", "--trackers-pass", "1"]


@pytest.mark.parametrize("automatic", [False, True])
def test_retry_automatic_clears_prior_client_only_when_selected(harness, monkeypatch, automatic):
    release, launches, finished_run = harness
    finished_run("reroute", "--client qui:7 --debug", ("FAKE", "failed"), ("OTHER", "success"))
    app = server.app.test_client()
    data = {"session_id": "reroute", "trackers": ["FAKE"]}
    if automatic:
        data["client"] = ""
        monkeypatch.setattr("web_ui.config_store._load_config_from_file", lambda _: {"TORRENT_ROUTING": {"enabled": False}})
        assert app.post("/api/session_retry", json=data).status_code == 400
        monkeypatch.setattr("web_ui.config_store._load_config_from_file", lambda _: {"TORRENT_ROUTING": {"enabled": True}})
        assert app.post("/api/session_retry", json={**data, "trackers": ["OTHER"]}).status_code == 400
    assert app.post("/api/session_retry", json=data).status_code == 200
    initial = [] if automatic else ["--client", "qui:7"]
    assert launches[-1][0][3:] == [release, *initial, "--debug", "--trackers", "FAKE", "--trackers-pass", "1"]


@pytest.mark.parametrize("mode", ["cards", "disabled", "cardless"])
def test_retry_example_client_eligibility(harness, tmp_path, monkeypatch, mode) -> None:
    example = {
        "DEFAULT": {"default_torrent_client": "none"},
        "TORRENT_CLIENTS": {
            "qbittorrent": {"torrent_client": "qbit", "qbit_url": "http://127.0.0.1", "qbit_port": "8080"},
            "qbittorrent_unused": {"torrent_client": "qbit", "qbit_url": "http://127.0.0.1", "qbit_port": "8080"},
            "rtorrent": {"torrent_client": "rtorrent", "rtorrent_url": "http://127.0.0.1"},
        },
    }
    user = {
        **example,
        "TORRENT_ROUTING": {
            "enabled": True,
            "url": "https://qui.invalid",
            "api_key": "fixture",
            "instances": {
                "qbittorrent": {"types": {"TV": {}}},
                "qui:7": {"types": {"MOVIE": {}}},
            },
        },
    }
    if mode != "cards":
        user["TORRENT_ROUTING"] = {"enabled": mode == "cardless", "instances": {}}
        user["TRACKERS"] = {"FAKE": {"client_to_skip": ["qbittorrent_unused"]}}
    code_dir = tmp_path / "code"
    state_dir = tmp_path / "state"
    (code_dir / "data").mkdir(parents=True)
    (state_dir / "data").mkdir(parents=True)
    (code_dir / "data" / "example_config.py").write_text(f"config = {example!r}\n", encoding="utf-8")
    (state_dir / "data" / "config.py").write_text(f"config = {user!r}\n", encoding="utf-8")
    monkeypatch.setattr(webui_context, "CODE_DIR", code_dir)
    monkeypatch.setattr(webui_context, "STATE_DIR", state_dir)

    release, launches, finished_run = harness
    finished_run("routing-example", "--debug", ("FAKE", "failed"))
    app = server.app.test_client()

    def submit(client: str):
        return app.post("/api/session_retry", json={"session_id": "routing-example", "trackers": ["FAKE"], "client": client})

    for unused in ("qbittorrent_unused", "rtorrent"):
        rejected = submit(unused)
        assert rejected.status_code == 400
        assert rejected.get_json() == {"error": "Invalid retry client", "success": False}

    accepted = submit("qbittorrent")
    assert accepted.status_code == 200, accepted.get_json()
    assert launches[-1][0][3:] == [release, "--debug", "--client", "qbittorrent", "--trackers", "FAKE", "--trackers-pass", "1"]
