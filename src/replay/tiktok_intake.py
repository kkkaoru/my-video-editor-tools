"""Take the creator's newest TikTok videos to the recording queue, unattended.

``python -m replay.tiktok_intake --queue Q.json [--limit N] [--dry-run]
                     [--subtitles on|off] [--bgm on|off] [--silence-cut on|off]``

The listing and the download are this checkout's own authorized acquisition
(``scripts/replay-authorized.sh``: ``replay recordings`` and ``replay download-all``), not a
third-party extractor — the session and the creator stay in the private files, and a video is
downloaded once through the download-job record that the pipeline binds to. Nothing is typed in
or passed as an argument, so an unauthorized caller has nothing to aim at; the only arguments are
the session's output choices, which become the recording's ``video-config.json``.

Only videos the checkout does not already hold are taken (``completed`` in the listing covers
both a finished job record and an original that disk relief moved to R2), newest broadcast first,
and each one is added to the queue that owns every stage after the download: vertical framing,
backup upload, YOLO caption boxes, caption cleanup, BGM separation, quiet cuts, voice repair,
transcription and delivery. A queued recording is paused, resumed, cancelled and retried with the
queue's own commands (``replay.recording_queue``), not by this module.
"""

import argparse
import json
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from replay import failure_notify, jobs, recording_queue, video_config
from replay.core import ReplayError
from replay.recordings import record

AUTHORIZED = "scripts/replay-authorized.sh"
LIST_TIMEOUT_SECONDS = 300.0
DOWNLOAD_TIMEOUT_SECONDS = 7_200.0
# A second click while the first intake still downloads the same video: wait for that record.
DOWNLOAD_WAIT_SECONDS = 900.0
POLL_SECONDS = 5.0
DEFAULT_LIMIT = 1
MAX_LIMIT = 20


def session_config(
    *, subtitles: bool, bgm: bool, silence_cut: bool = True
) -> dict[str, object]:
    """The choices a session start makes, as the recording's own settings.

    Keeping the source's own captions is ``cleanup.sourceCaptions: false`` (true removes them),
    keeping the music is ``audio.delivery: original-mix``, which must record why it is kept, and
    skipping the silent cut is ``cut.nonSpeech: false``, which the cut step reads to keep every
    source frame (``replay.recording_caption_steps``). On is the pipeline's own default, so only
    the skip is written.
    """
    config: dict[str, object] = {
        "version": 1,
        "cleanup": {"sourceCaptions": not subtitles},
    }
    if not silence_cut:
        config["cut"] = {"nonSpeech": False}
    if bgm:
        config["audio"] = {"delivery": "original-mix", "intent": video_config.SESSION_BGM_INTENT}
    return config


def write_session_config(
    edit_root: Path, *, subtitles: bool, bgm: bool, silence_cut: bool = True
) -> None:
    """Write the session's choices once; a recording that already has settings keeps them."""
    settings = edit_root / "video-config.json"
    if settings.exists():
        return
    edit_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    chosen = session_config(subtitles=subtitles, bgm=bgm, silence_cut=silence_cut)
    text = json.dumps(chosen, ensure_ascii=False, indent=1)
    settings.write_text(text + "\n", encoding="utf-8")


def list_command() -> list[str]:
    return ["bash", AUTHORIZED, "recordings"]


def download_command() -> list[str]:
    return ["bash", AUTHORIZED, "download-all"]


def rows(payload: object) -> list[dict[str, object]]:
    """The listing's rows, validated; a malformed row refuses the whole listing."""
    if not isinstance(payload, list):
        raise ReplayError("The recordings listing is not a list.")
    checked: list[dict[str, object]] = []
    for value in payload:
        row = record(value)
        replay_id, completed = row.get("replay_id"), row.get("completed")
        if not isinstance(replay_id, str) or not replay_id.isdigit():
            raise ReplayError("The recordings listing has a row without a numeric ID.")
        if not isinstance(completed, bool):
            raise ReplayError("The recordings listing has a row without its completed state.")
        start = row.get("start_time")
        if start is not None and type(start) is not int:
            raise ReplayError("The recordings listing has a row with an invalid start time.")
        checked.append(row)
    return checked


def latest(listed: Sequence[dict[str, object]], *, limit: int) -> list[dict[str, object]]:
    """The newest videos this checkout does not already hold, newest first.

    A row the API could not resolve (``available`` false) is not a finished replay, so taking it
    would queue a download that cannot succeed: only downloadable rows are candidates.
    """
    if not 1 <= limit <= MAX_LIMIT:
        raise ReplayError(f"--limit is 1 to {MAX_LIMIT}.")
    fresh = [
        row
        for row in listed
        if row.get("completed") is not True and row.get("available") is not False
    ]
    fresh.sort(key=lambda row: _start(row), reverse=True)
    return fresh[:limit]


def _start(row: dict[str, object]) -> int:
    start = row.get("start_time")
    return start if type(start) is int else 0


def listing(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, object]]:
    finished = run(list_command(), capture_output=True, text=True, timeout=LIST_TIMEOUT_SECONDS)
    if finished.returncode != 0:
        # The wrapper names a missing private file or a rejected session; it prints no values.
        raise ReplayError(
            f"TikTok listing failed (exit {finished.returncode}): {_reason(finished)}"
        )
    try:
        payload: object = json.loads(finished.stdout)
    except json.JSONDecodeError as error:
        raise ReplayError("TikTok listing returned unreadable JSON.") from error
    return rows(payload)


def download(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    finished = run(
        download_command(), capture_output=True, text=True, timeout=DOWNLOAD_TIMEOUT_SECONDS
    )
    if finished.returncode != 0:
        raise ReplayError(
            f"TikTok download failed (exit {finished.returncode}): {_reason(finished)}"
        )


def _complete(jobs_root: Path, replay_id: str) -> bool:
    """Whether the download-job record for this ID is complete with its file in place."""
    path = jobs_root / f"{replay_id}.json"
    if not path.is_file():
        return False
    try:
        return jobs.already_complete(path)
    except ReplayError:
        return False


def _running(jobs_root: Path, replay_id: str) -> bool:
    """Whether a download job for this ID exists and is still in flight."""
    try:
        data: object = json.loads((jobs_root / f"{replay_id}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("status") == "running"


def _last(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no message"


def _reason(finished: subprocess.CompletedProcess[str]) -> str:
    """What the command said, from either stream: the CLI reports its own errors on stdout."""
    detail = _last(finished.stderr)
    return detail if detail != "no message" else _last(finished.stdout)


def intake(
    *,
    queue: Path,
    jobs_root: Path = Path("private/jobs"),
    limit: int = DEFAULT_LIMIT,
    checkout: Path | None = None,
    subtitles: bool = False,
    bgm: bool = False,
    silence_cut: bool = True,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Download the newest videos and queue them; answers the recording IDs taken."""
    taken = [str(row["replay_id"]) for row in latest(listing(run=run), limit=limit)]
    if not taken:
        return []
    # The original acquisition downloads every pending video, deduplicating and locking per ID;
    # running it once for the whole batch keeps its own retries and completion records.
    download(run=run)
    # A batch that exits zero may have skipped an ID another process held the lock for: that
    # download is still in flight, so wait for its record rather than calling the click failed.
    # An ID with no running record never started, and only a completed record is queued.
    missing = [replay_id for replay_id in taken if not _complete(jobs_root, replay_id)]
    deadline = time.monotonic() + DOWNLOAD_WAIT_SECONDS
    while missing and time.monotonic() < deadline and all(_running(jobs_root, i) for i in missing):
        sleep(POLL_SECONDS)
        missing = [replay_id for replay_id in missing if not _complete(jobs_root, replay_id)]
    for replay_id in taken:
        if replay_id not in missing:
            write_session_config(
                (checkout or Path.cwd()) / "edits" / f"replay-{replay_id}",
                subtitles=subtitles,
                bgm=bgm,
                silence_cut=silence_cut,
            )
            recording_queue.add(queue, replay_id)
    if missing:
        raise ReplayError(f"Not downloaded yet: {', '.join(missing)}; run the intake again.")
    return taken


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument(
        "--dry-run", action="store_true", help="print what a real run would take, and stop"
    )
    parser.add_argument("--subtitles", choices=("on", "off"), default="off")
    parser.add_argument("--bgm", choices=("on", "off"), default="off")
    parser.add_argument("--silence-cut", choices=("on", "off"), default="on")
    args = parser.parse_args(argv)
    try:
        # Looked up here, not bound at import: a test replaces it for the whole command.
        if args.dry_run:
            for row in latest(listing(run=subprocess.run), limit=args.limit):
                print(f"{row['replay_id']} {row.get('title') or ''}".rstrip(), flush=True)
            return 0
        taken = intake(
            queue=args.queue,
            limit=args.limit,
            subtitles=args.subtitles == "on",
            bgm=args.bgm == "on",
            silence_cut=args.silence_cut == "on",
            run=subprocess.run,
        )
    except (ReplayError, OSError, subprocess.SubprocessError) as error:
        print(f"tiktok-intake: {error}")
        # Nobody reads an intake log: a refused listing or download must reach a person the way a
        # failed pipeline step does, or the capture waits until someone happens to look.
        failure_notify.notify(
            "intake",
            "tiktok-intake",
            cls="intake",
            cause=str(error),
            action="fix the session or the network, then run the intake again",
        )
        return 1
    if not taken:
        print("tiktok-intake: nothing new", flush=True)
    for replay_id in taken:
        print(f"{replay_id}: queued", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
