"""Tell an agent about a recording queue only when it must act, each event once.

``python -m replay.recording_watch --queue Q --defaults D --jobs DIR`` polls what the runner and
the intake already write (``DIR/queue-runner.log``, ``DIR/intake*.status``) and prints one JSON
line per new event, which also goes to ``Q.events.jsonl`` so a later session sees it and a
restarted watcher stays silent about it. A run that works reports each finished step
(``step-ok``, with its place among the pipeline's steps); ``--status`` prints where every queued
recording is now, with each running step's percentage (``recording_progress``).

With ``--until-event`` it exits at the first new event, so an agent running it as a background
command is woken only then, and starts it again after acting.

A failed launch is not an event: the runner launches it again, and ``recording_pipeline run``
reuses every finished step's receipt, so it resumes at the step that failed. Only a recording that
failed ``MAX_FAILURES`` times (``held``) needs an agent, and fixing the shared code or running
``recording_queue unhold`` makes the runner resume it at that same step.
"""

import argparse
import json
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path

from replay import disk_budget, recording_progress
from replay import recording_pipeline as pipelines
from replay import recording_queue as queue_runner
from replay.core import ReplayError
from replay.recordings import record

STALE_SECONDS = 600.0  # ten missed ticks of the runner's 60 s poll
UNQUEUED_SECONDS = 1800.0  # a finished capture with no queue row this long was missed
UNQUEUED_WINDOW = 172800.0  # two days: older captures are history, not a missed handoff
POLL_SECONDS = 60.0
LOG_LINES = 12
STEPS = (*pipelines.ORDER, "retire-intermediates")
PROBLEM_STATES = frozenset({"held", "error", "launch-refused"})
RESUME = (
    "Fix the shared cause, then the runner resumes at the failed step by itself "
    "(a code change clears the hold; otherwise recording_queue unhold ID)."
)


def last_tick(log: Path) -> list[dict[str, object]]:
    """The recordings of the runner's latest tick (none before its first, or without a log)."""
    if not log.is_file():
        return []
    for line in reversed(log.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and isinstance(found.get("recordings"), list):
            return [record(row) for row in found["recordings"]]
    return []


def log_tail(directory: Path, launch: str) -> str:
    log = directory / f"{launch}.log"
    if not log.is_file():
        return ""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(line[:300] for line in lines[-LOG_LINES:])


def modified_time(path: Path) -> float:
    return path.stat().st_mtime


def finished_steps(steps: Path) -> list[tuple[str, dict[str, object]]]:
    """Every step's receipt, oldest first."""
    found = sorted(steps.glob("*.json"), key=modified_time)
    return [
        (path.stem, record(json.loads(path.read_text(encoding="utf-8"))))
        for path in found
        if path.stem in STEPS
    ]


def step_events(name: str, steps: Path) -> Iterator[dict[str, object]]:
    for number, (step, receipt) in enumerate(finished_steps(steps), start=1):
        yield {
            "key": f"step-ok:{name}:{step}:{receipt.get('endedAt')}",
            "kind": "step-ok",
            "recording": name,
            "step": step,
            "done": f"{number}/{len(STEPS)}",
            "wallSeconds": receipt.get("wallSeconds"),
        }


def running_lines(name: str, *, defaults: dict[str, object], checkout: Path) -> Iterator[str]:
    """One line per running step of the recording, with its percentage and basis."""
    for found in recording_progress.running_steps(
        name,
        edit_work=checkout / "edits/work",
        recordings=Path(str(defaults["root"])),
    ):
        percent = f"{found.percent}%" if found.percent >= 0 else "?"
        yield f"  {found.step}: {percent} ({found.basis})"


def elapsed_line(layout: pipelines.Layout) -> int:
    """Seconds since the recording's first finished step: its own clock, not a guess."""
    stamps = [path.stat().st_mtime for path in layout.steps.glob("*.json")]
    if not stamps:
        return 0
    return max(0, int(time.time() - min(stamps)))


def finish_line(
    name: str, left: Sequence[str], *, defaults: dict[str, object], checkout: Path,
    layout: pipelines.Layout,
) -> str | None:  # fmt: skip
    """The recording's estimated finish from the remaining steps' own finished-run medians.

    A step that has never finished anywhere has no median; the estimate then names how many
    steps it could not weigh instead of pretending to know. ``elapsed`` is measured from the
    recording's first finished step, so the app can count down and show time spent."""
    if not left:
        return None
    recordings = Path(str(defaults["root"]))
    running = {
        found.step: found.percent
        for found in recording_progress.running_steps(
            name, edit_work=checkout / "edits/work", recordings=recordings
        )
    }
    seconds, unknown = 0.0, 0
    for step in left:
        typical = recording_progress.typical_seconds(recordings, step)
        if typical is None:
            unknown += 1
            continue
        percent = running.get(step, 0)
        share = 1.0 if percent < 0 else max(0.0, 1.0 - percent / 100)
        seconds += typical * share
    elapsed = elapsed_line(layout)
    spent = f"elapsed {elapsed // 3600}h{(elapsed % 3600) // 60:02d}m"
    if seconds <= 0 and unknown:
        return f"  finish: unknown ({unknown} steps have no measured run yet, {spent})"
    stamp = datetime.fromtimestamp(time.time() + seconds).strftime("%m-%d %H:%M")
    hours, minutes = divmod(int(seconds) // 60, 60)
    caveat = "" if unknown == 0 else f", {unknown} steps unmeasured"
    return f"  finish: {stamp} (left {hours}h{minutes:02d}m, {spent}{caveat})"


def queue_names(queue: Path) -> list[str]:
    """The recordings the queue file holds, in its own order."""
    if not queue.is_file():
        return []
    payload = record(json.loads(queue.read_text(encoding="utf-8")))
    found = payload.get("recordings", [])
    if not isinstance(found, list):
        raise ReplayError(f"{queue} has no recordings list.")
    names: list[str] = []
    for value in found:
        name = value.get("recording") if isinstance(value, dict) else value
        if isinstance(name, str) and name:
            names.append(name)
    return names


def queue_paused(queue: Path) -> bool:
    """Whether the queue stops new launches (``recording_queue pause-all``).

    The pause is the queue's, not a recording's state, so no per-recording line carries it: a
    paused queue then reads exactly like a pipeline that never started, with no progress at all.
    """
    if not queue.is_file():
        return False
    return record(json.loads(queue.read_text(encoding="utf-8"))).get("paused") is True


def runner_log(jobs: Path) -> Path:
    """The newest launch's tick log: each runner launch writes its own timestamped file."""
    found = sorted(jobs.glob("queue-runner*.log"), key=modified_time)
    return found[-1] if found else jobs / "queue-runner.log"


def intake_failure(jobs: Path) -> str | None:
    """The newest intake job's failure, with the last line it logged.

    A launcher exits as soon as it has started the intake, so its own exit code says nothing
    about the intake: only the job's status file does.
    """
    statuses = sorted(jobs.glob("intake*.status"), key=modified_time)
    if not statuses:
        return None
    newest = statuses[-1]
    if newest.read_text(encoding="utf-8", errors="replace").strip() in ("", "0"):
        return None
    tail = log_tail(jobs, newest.stem).splitlines()[-1:]
    return f"intake-failed: {newest.stem}: {tail[0] if tail else 'no output'}"


def unqueued_events(captures: Path, queued: set[str], *, now: float) -> Iterator[dict[str, object]]:
    """A finished capture that no queue row mentions: nothing else would notice it.

    The intake is the only way a capture reaches the pipeline and nothing runs it on a schedule,
    so a capture nobody queued sits unseen for ever (user, 2026-11-25). The grace period keeps a
    capture that just finished from being reported before its intake has had time to queue it,
    and the window keeps last month's captures from being reported as missed every day.
    """
    for path in sorted(captures.glob("*.json"), key=modified_time):
        if path.stem in queued:
            continue
        try:
            found = record(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        age = now - modified_time(path)
        if found.get("status") != "complete" or not UNQUEUED_SECONDS <= age <= UNQUEUED_WINDOW:
            continue
        yield {
            "key": f"capture-unqueued:{path.stem}",
            "kind": "capture-unqueued",
            "recording": path.stem,
            "detail": f"capture finished {int(age // 60)} min ago with no queue row",
            "resume": "Run its intake (python -m replay.tiktok_intake) so the pipeline takes it.",
        }


def finished(name: str, *, state: str, defaults: dict[str, object], checkout: Path) -> bool:
    """Whether the recording is done: the runner said so, or every step has its receipt."""
    if state == "done":
        return True
    steps = pipelines.layout_of(name, defaults, checkout).steps
    return len(finished_steps(steps)) >= len(STEPS)


def downloading_names(captures: Path | None, queued: set[str]) -> list[str]:
    """Captures still being fetched: the intake queues a recording only once its file is whole."""
    if captures is None:
        return []
    found: list[str] = []
    for path in sorted(captures.glob("*.json"), key=modified_time):
        if path.stem in queued:
            continue
        try:
            row = record(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if row.get("status") == "running":
            found.append(path.stem)
    return found


def status_lines(
    queue: Path,
    log: Path,
    *,
    jobs: Path,
    defaults: dict[str, object],
    checkout: Path,
    captures: Path | None = None,
) -> Iterator[str]:
    """One line per recording still to do: its state, finished steps and the steps left.

    The queue file says which recordings exist, so one queued a moment ago is listed as
    ``queued`` instead of missing until the runner's next tick; the tick only adds the state of
    the ones it has already seen. Finished recordings leave the list here, so no caller has to
    filter them again. A failed intake is a line too: it is why a recording the user asked for
    is not in the list at all. A capture still downloading is listed as ``downloading``, because
    the intake queues it only after the file is whole and it would otherwise be invisible.
    """
    states = {str(row["recording"]): row for row in last_tick(log)}
    paused = queue_paused(queue)
    for name in queue_names(queue):
        layout = pipelines.layout_of(name, defaults, checkout)
        done = [found[0] for found in finished_steps(layout.steps)]
        state = str(states.get(name, {}).get("state", "queued"))
        if finished(name, state=state, defaults=defaults, checkout=checkout):
            continue
        left = [step for step in STEPS if step not in done]
        yield (
            f"{name}: {state}, {len(done)}/{len(STEPS)} steps, "
            f"last {done[-1] if done else '-'}, next {', '.join(left[:3]) or '-'}"
        )
        estimate = finish_line(name, left, defaults=defaults, checkout=checkout, layout=layout)
        if estimate is not None:
            yield estimate
        if paused:
            yield "  queue: paused (no step is launched until resume)"
        yield from running_lines(name, defaults=defaults, checkout=checkout)
    for name in downloading_names(captures, set(queue_names(queue))):
        yield f"{name}: downloading, 0/{len(STEPS)} steps, last -, next {STEPS[0]}"
        if paused:
            yield "  queue: paused (no step is launched until resume)"
    failure = intake_failure(jobs)
    if failure is not None:
        yield failure


def status_problems(
    queue: Path,
    log: Path,
    *,
    jobs: Path,
    defaults: dict[str, object],
    checkout: Path,
    captures: Path | None = None,
) -> list[str]:
    """What the printed status gets wrong: a recording it hides, or a finished one it keeps."""
    printed = list(
        status_lines(queue, log, jobs=jobs, defaults=defaults, checkout=checkout, captures=captures)
    )
    listed = {line.split(":", 1)[0] for line in printed if " steps, " in line}
    states = {str(row["recording"]): str(row["state"]) for row in last_tick(log)}
    wanted = [
        name
        for name in queue_names(queue)
        if not finished(
            name, state=states.get(name, "queued"), defaults=defaults, checkout=checkout
        )
    ]
    wanted += downloading_names(captures, set(queue_names(queue)))
    problems = [
        f"{name} is queued but missing from the status list"
        for name in wanted
        if name not in listed
    ]
    problems += [
        f"{name} finished but is still in the status list" for name in listed if name not in wanted
    ]
    failure = intake_failure(jobs)
    if failure is not None and failure not in printed:
        problems.append("the newest intake job failed and the status does not say so")
    return problems


def recording_events(
    row: dict[str, object], *, defaults: dict[str, object], checkout: Path
) -> Iterator[dict[str, object]]:
    name, state = str(row["recording"]), str(row["state"])
    yield from step_events(name, pipelines.layout_of(name, defaults, checkout).steps)
    if state == "done":
        yield {"key": f"finished:{name}", "kind": "finished", "recording": name}
    elif state in PROBLEM_STATES:
        layout = pipelines.layout_of(name, defaults, checkout)
        launches = queue_runner.launches(layout)
        launch = launches[-1] if launches else ""
        yield {
            "key": f"{state}:{name}:{launch}",
            "kind": state,
            "recording": name,
            "launch": launch,
            "error": row.get("error", ""),
            "log": log_tail(layout.directory, launch),
            "resume": RESUME,
        }


def events(
    defaults: dict[str, object],
    *,
    jobs: Path,
    intake: Path | None = None,
    captures: Path | None = None,
    queue: Path | None = None,
    checkout: Path,
    now: float,
) -> Iterator[dict[str, object]]:
    intake = intake or jobs
    runner = runner_log(jobs)
    status = jobs / "queue-runner.status"
    if status.is_file() or not runner.is_file() or now - runner.stat().st_mtime > STALE_SECONDS:
        yield {"key": f"runner-stopped:{int(now // STALE_SECONDS)}", "kind": "runner-stopped",
               "detail": f"No tick in {runner}: restart recording_queue run"}  # fmt: skip
    for found in sorted(intake.glob("intake*.status")):
        if found.read_text(encoding="utf-8").strip() != "0":
            yield {"key": f"intake-failed:{found.name}", "kind": "intake-failed",
                   "log": log_tail(intake, found.stem),
                   "resume": "Fix the cause and run the intake again."}  # fmt: skip
    if runner.is_file():
        for row in last_tick(runner):
            yield from recording_events(row, defaults=defaults, checkout=checkout)
    if captures is not None and queue is not None:
        try:
            queued: set[str] | None = set(queue_names(queue))
        except (OSError, ReplayError):
            queued = None  # an unreadable queue cannot say what is missing from it
        if queued is not None:
            yield from unqueued_events(captures, queued, now=now)
    for volume in (checkout, Path(str(defaults["deliveryRoot"]))):
        room = disk_budget.measure(volume)
        if room.spare < 0:
            yield {"key": f"disk-low:{volume}:{int(now // 3600)}", "kind": "disk-low",
                   "detail": f"{volume} is {-room.spare} bytes below its floor"}  # fmt: skip


def report(
    queue: Path,
    defaults: dict[str, object],
    *,
    jobs: Path,
    intake: Path | None = None,
    captures: Path | None = None,
    checkout: Path,
    now: float,
) -> list[dict[str, object]]:
    """The events not reported yet, printed and recorded."""
    store = queue.with_name(f"{queue.name}.events.jsonl")
    seen = (
        {record(json.loads(line))["key"] for line in store.read_text("utf-8").splitlines()}
        if store.is_file()
        else set()
    )
    fresh = []
    for event in events(
        defaults, jobs=jobs, intake=intake, captures=captures, queue=queue, checkout=checkout,
        now=now,
    ):  # fmt: skip
        if event["key"] in seen:
            continue
        seen.add(event["key"])
        fresh.append(event)
        with store.open("a", encoding="utf-8") as output:
            output.write(json.dumps(event, ensure_ascii=False) + "\n")
        print(json.dumps(event, ensure_ascii=False), flush=True)
    return fresh


def main(argv: Sequence[str] | None = None, *, sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--defaults", type=Path, required=True)
    parser.add_argument("--jobs", type=Path, required=True)
    # The intake's status files may sit in another directory than the runner's tick log.
    parser.add_argument("--intake", type=Path, default=None)
    # The capture job records (private/jobs): a finished capture no queue row mentions.
    parser.add_argument("--captures", type=Path, default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    # Fails when the status list and the queue disagree, so a hidden or stale row is caught.
    parser.add_argument("--check", action="store_true")
    # Exit at the first event: a background command wakes its agent only then.
    parser.add_argument("--until-event", action="store_true")
    args = parser.parse_args(argv)
    checkout = Path.cwd().resolve()
    defaults = pipelines.load_defaults(args.defaults)
    intake = args.intake or args.jobs
    if args.status or args.check:
        log = runner_log(args.jobs)
        if args.status:
            for line in status_lines(
                args.queue,
                log,
                jobs=intake,
                defaults=defaults,
                checkout=checkout,
                captures=args.captures,
            ):
                print(line)
        if not args.check:
            return 0
        problems = status_problems(
            args.queue,
            log,
            jobs=intake,
            defaults=defaults,
            checkout=checkout,
            captures=args.captures,
        )
        if args.captures is not None:
            problems += [
                f"{event['recording']}: {event['detail']}"
                for event in unqueued_events(
                    args.captures, set(queue_names(args.queue)), now=time.time()
                )
            ]
        for problem in problems:
            print(problem)
        print("status check: ok" if not problems else f"status check: {len(problems)} problem(s)")
        return 1 if problems else 0
    failed: set[str] = set()
    while True:
        try:
            fresh = report(
                args.queue,
                defaults,
                jobs=args.jobs,
                intake=intake,
                captures=args.captures,
                checkout=checkout,
                now=time.time(),
            )
            if args.until_event and fresh:
                return 0
        except (ReplayError, OSError, ValueError) as error:
            detail = f"{type(error).__name__}: {error}"
            if detail not in failed:
                failed.add(detail)
                print(json.dumps({"kind": "watch-failed", "detail": detail}), flush=True)
        if args.once:
            return 0
        sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
