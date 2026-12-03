"""The watcher stays silent while a queue works and reports each actionable event once."""

import json
import os
from pathlib import Path
from typing import TypedDict

import pytest

from replay import disk_budget, recording_progress
from replay import recording_pipeline as pipelines
from replay import recording_watch as watch


class Values(TypedDict):
    defaults: dict[str, object]
    jobs: Path
    checkout: Path
    now: float


class Room:
    def __init__(self, spare: int) -> None:
        self.spare = spare


def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, object]]) -> Values:
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / "queue-runner.log").write_text(
        "not json\n" + json.dumps({"at": 1, "recordings": rows}) + "\nQueue tick failed\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(disk_budget, "measure", lambda _path: Room(1))
    defaults: dict[str, object] = {
        "root": str(tmp_path / "edits/work/recordings"),
        "python": "/py",
        "deliveryRoot": str(tmp_path),
    }
    return {
        "defaults": defaults,
        "jobs": jobs,
        "checkout": tmp_path,
        "now": (jobs / "queue-runner.log").stat().st_mtime,
    }


def kinds(queue: Path, values: Values) -> list[object]:
    return [event["kind"] for event in watch.report(queue, **values)]


def test_a_working_queue_is_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[dict[str, object]] = [
        {"recording": "1", "state": "running"},
        {"recording": "2", "state": "ready"},
        {"recording": "3", "state": "launched"},
    ]
    values = setup(tmp_path, monkeypatch, rows)
    assert kinds(tmp_path / "q.json", values) == []
    assert not (tmp_path / "q.json.events.jsonl").exists()


def test_a_held_recording_reports_its_log_once_and_a_later_failure_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "held"}])
    layout = pipelines.layout_of("7", values["defaults"], tmp_path)
    layout.directory.mkdir(parents=True)
    (layout.directory / "pipeline-v1.launch").touch()
    (layout.directory / "pipeline-v1.log").write_text("boom\n", encoding="utf-8")
    queue = tmp_path / "q.json"
    first = watch.report(queue, **values)
    assert [(event["kind"], event["launch"], event["log"]) for event in first] == [
        ("held", "pipeline-v1", "boom")
    ]
    assert "resumes at the failed step" in str(first[0]["resume"])
    assert watch.report(queue, **values) == []
    (layout.directory / "pipeline-v2.launch").touch()
    assert kinds(queue, values) == ["held"]


def test_a_finished_recording_a_failed_intake_and_a_stopped_runner_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "done"}])
    jobs = values["jobs"]
    (jobs / "intake-a.status").write_text("1\n", encoding="utf-8")
    (jobs / "intake-b.status").write_text("0\n", encoding="utf-8")
    (jobs / "intake-a.log").write_text("no original\n", encoding="utf-8")
    queue = tmp_path / "q.json"
    assert kinds(queue, values) == ["intake-failed", "finished"]
    stale = values["now"] + watch.STALE_SECONDS + 1
    assert kinds(queue, {**values, "now": stale}) == ["runner-stopped"]
    assert kinds(queue, {**values, "now": stale}) == []
    (jobs / "queue-runner.log").unlink()
    assert kinds(queue, {**values, "now": stale + watch.STALE_SECONDS}) == ["runner-stopped"]


def test_a_volume_below_its_floor_and_an_unreadable_queue_state_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = setup(tmp_path, monkeypatch, [])
    monkeypatch.setattr(disk_budget, "measure", lambda _path: Room(-5))
    assert kinds(tmp_path / "q.json", values) == ["disk-low"]
    capsys.readouterr()
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)

    def unreadable(*_arguments: object, **_options: object) -> list[dict[str, object]]:
        raise OSError("gone")

    monkeypatch.setattr(watch, "report", unreadable)
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs"]
    assert watch.main([*arguments, "--once"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "kind": "watch-failed",
        "detail": "OSError: gone",
    }
    slept: list[float] = []

    def stop(seconds: float) -> None:
        slept.append(seconds)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        watch.main(arguments, sleep=stop)
    assert slept == [60.0]


def test_a_tail_without_a_log_is_empty_and_a_log_without_a_tick_has_no_rows(
    tmp_path: Path,
) -> None:
    assert watch.log_tail(tmp_path, "pipeline-v1") == ""
    log = tmp_path / "runner.log"
    log.write_text('{"at": 1}\n', encoding="utf-8")
    assert watch.last_tick(log) == []


def test_until_event_keeps_polling_while_silent_and_exits_at_the_first_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: {})
    monkeypatch.chdir(tmp_path)
    answers = iter([[], [{"kind": "held"}]])
    monkeypatch.setattr(watch, "report", lambda *_a, **_k: next(answers))
    slept: list[float] = []
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--until-event"]
    assert watch.main(arguments, sleep=slept.append) == 0
    assert slept == [60.0]


def test_each_finished_step_is_reported_once_with_its_place_and_status_shows_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "running"}])
    steps = pipelines.layout_of("7", values["defaults"], tmp_path).steps
    steps.mkdir(parents=True)
    (steps / "audio-clock.json").write_text(
        json.dumps({"endedAt": 1.0, "wallSeconds": 9.0}), encoding="utf-8"
    )
    (steps / "unrelated.json").write_text("{}", encoding="utf-8")
    queue = tmp_path / "q.json"
    assert watch.report(queue, **values) == [
        {
            "key": "step-ok:7:audio-clock:1.0",
            "kind": "step-ok",
            "recording": "7",
            "step": "audio-clock",
            "done": f"1/{len(watch.STEPS)}",
            "wallSeconds": 9.0,
        }
    ]
    assert watch.report(queue, **values) == []
    capsys.readouterr()
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    running = [
        recording_progress.Progress("web-hls", 42, "read of a.mp4"),
        recording_progress.Progress("asr", -1, "no measure yet"),
    ]
    monkeypatch.setattr(recording_progress, "running_steps", lambda *_a, **_k: running)
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--status"]
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["7"]}), encoding="utf-8")
    assert watch.main(arguments) == 0
    count = len(watch.STEPS)
    assert capsys.readouterr().out == (
        f"7: running, 1/{count} steps, last audio-clock, next clocks, yolo-track, separation\n"
        f"  finish: unknown ({count - 1} steps have no measured run yet, elapsed 0h00m)\n"
        "  web-hls: 42% (read of a.mp4)\n"
        "  asr: ? (no measure yet)\n"
    )


def test_the_status_lists_a_recording_queued_since_the_runner_last_ticked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The queue file says what exists: a recording queued after the tick is not missing."""
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "running"}])
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.setattr(recording_progress, "running_steps", lambda *_a, **_k: [])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["8", "7"]}), encoding="utf-8")
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--status"]
    assert watch.main(arguments) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if " steps, " in line][0].startswith("8: queued, 0/")
    assert [line for line in out if " steps, " in line][1].startswith("7: running, 0/")


def test_a_paused_queue_names_the_pause_instead_of_showing_no_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The queue's pause stops every launch: without its own line, its rows read as stalled."""
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "ready"}])
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.setattr(recording_progress, "running_steps", lambda *_a, **_k: [])
    monkeypatch.chdir(tmp_path)
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--status"]
    (tmp_path / "q.json").write_text(
        json.dumps({"version": 1, "slots": 1, "paused": True, "recordings": ["7"]}),
        encoding="utf-8",
    )
    assert watch.main(arguments) == 0
    printed = capsys.readouterr().out.splitlines()
    assert "  queue: paused (no step is launched until resume)" in printed
    (tmp_path / "q.json").write_text(
        json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": ["7"]}),
        encoding="utf-8",
    )
    assert watch.main(arguments) == 0
    assert "paused" not in capsys.readouterr().out


def test_a_done_recording_is_not_in_the_status_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A recording published before a step was added is done: it leaves the list, not a count."""
    values = setup(tmp_path, monkeypatch, [{"recording": "7", "state": "done"}])
    steps = pipelines.layout_of("7", values["defaults"], tmp_path).steps
    steps.mkdir(parents=True)
    (steps / "web-hls.json").write_text(
        json.dumps({"endedAt": 1.0, "wallSeconds": 9.0}), encoding="utf-8"
    )
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["7"]}), encoding="utf-8")
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--status"]
    assert watch.main(arguments) == 0
    assert capsys.readouterr().out == ""


def test_a_failed_intake_is_reported_because_its_click_queued_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    values = setup(tmp_path, monkeypatch, [])
    jobs = values["jobs"]
    (jobs / "intake-a.status").write_text("1\n", encoding="utf-8")
    (jobs / "intake-a.log").write_text(
        "tiktok-intake: TikTok listing failed (exit 1): no message\n", encoding="utf-8"
    )
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps({"recordings": []}), encoding="utf-8")
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--status"]
    assert watch.main(arguments) == 0
    assert capsys.readouterr().out == (
        "intake-failed: intake-a: tiktok-intake: TikTok listing failed (exit 1): no message\n"
    )


def test_a_later_successful_intake_clears_the_failure_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = setup(tmp_path, monkeypatch, [])
    jobs = values["jobs"]
    (jobs / "intake-a.status").write_text("1\n", encoding="utf-8")
    (jobs / "intake-b.status").write_text("0\n", encoding="utf-8")
    os.utime(jobs / "intake-b.status", (1_000.0, 1_000.0))
    os.utime(jobs / "intake-a.status", (1.0, 1.0))
    assert watch.intake_failure(jobs) is None


def test_a_finished_capture_no_queue_row_mentions_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The intake is started by hand, so without this a capture nobody queued stays unseen."""
    values = setup(tmp_path, monkeypatch, [])
    captures = tmp_path / "captures"
    captures.mkdir()
    for name, status, age in (
        ("11", "complete", 3_600.0),
        ("12", "complete", 60.0),
        ("13", "recording", 3_600.0),
        ("14", "complete", 3 * 24 * 3_600.0),
    ):
        record = captures / f"{name}.json"
        record.write_text(json.dumps({"status": status}), encoding="utf-8")
        os.utime(record, (values["now"] - age, values["now"] - age))
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["12"]}), encoding="utf-8")
    events = watch.report(tmp_path / "q.json", captures=captures, **values)
    assert [(event["kind"], event["recording"]) for event in events] == [("capture-unqueued", "11")]

    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    arguments = [
        "--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs",
        "--captures", "captures", "--check",
    ]  # fmt: skip
    assert watch.main(arguments) == 1
    assert "11: capture finished" in capsys.readouterr().out


def test_the_check_names_a_hidden_recording_and_a_finished_one_still_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The old tick-only status fails the check: it hid the new row and kept the done one."""
    values = setup(
        tmp_path,
        monkeypatch,
        [{"recording": "7", "state": "done"}, {"recording": "9", "state": "running"}],
    )
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["7", "8", "9"]}), encoding="utf-8")
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs", "--check"]
    assert watch.main(arguments) == 0, capsys.readouterr().out

    def tick_only(_queue: Path, log: Path, **_kwargs: object) -> object:
        for row in watch.last_tick(log):
            yield f"{row['recording']}: {row['state']}, 0/{len(watch.STEPS)} steps, last -, next -"

    monkeypatch.setattr(watch, "status_lines", tick_only)
    assert watch.main(arguments) == 1
    out = capsys.readouterr().out
    assert "8 is queued but missing from the status list" in out
    assert "7 finished but is still in the status list" in out
    assert out.endswith("status check: 2 problem(s)\n")


def test_a_capture_still_downloading_is_listed_before_its_intake_queues_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The intake queues a recording only once its file is whole, so a download has no row."""
    values = setup(tmp_path, monkeypatch, [])
    captures = tmp_path / "captures"
    captures.mkdir()
    (captures / "9.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    (captures / "8.json").write_text(json.dumps({"status": "complete"}), encoding="utf-8")
    monkeypatch.setattr(pipelines, "load_defaults", lambda _path: values["defaults"])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "q.json").write_text(json.dumps({"recordings": []}), encoding="utf-8")
    arguments = ["--queue", "q.json", "--defaults", "d.json", "--jobs", "jobs",
                 "--captures", "captures", "--status"]  # fmt: skip
    assert watch.main(arguments) == 0
    printed = [line for line in capsys.readouterr().out.splitlines() if " steps, " in line]
    assert printed == [f"9: downloading, 0/{len(watch.STEPS)} steps, last -, next {watch.STEPS[0]}"]
    # The check must not call that row a finished recording still in the list.
    assert watch.main([*arguments[:-1], "--check"]) == 0, capsys.readouterr().out
    # Once the intake queues it, the queue row is the only one.
    (tmp_path / "q.json").write_text(json.dumps({"recordings": ["9"]}), encoding="utf-8")
    assert watch.main(arguments) == 0
    printed = [line for line in capsys.readouterr().out.splitlines() if " steps, " in line]
    assert printed[0].startswith("9: queued, 0/")
    assert len(printed) == 1
