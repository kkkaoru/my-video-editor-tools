"""TikTok intake: the newest videos the checkout lacks, through its own authorized acquisition."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from replay import recording_queue, tiktok_intake
from replay.core import ReplayError

QUEUE = {"version": 1, "slots": 1, "paused": False, "recordings": []}
LISTED = [
    {"replay_id": "7000000000000000001", "title": "older", "available": True,
     "duration": 60.0, "start_time": 1_700_000_100, "completed": True},
    {"replay_id": "7000000000000000002", "title": "newest", "available": True,
     "duration": 90.0, "start_time": 1_700_000_200, "completed": False},
    {"replay_id": "7000000000000000003", "title": "middle", "available": True,
     "duration": 30.0, "start_time": 1_700_000_150, "completed": False},
]  # fmt: skip


def queue_at(tmp_path: Path) -> Path:
    path = tmp_path / "queue.json"
    path.write_text(json.dumps(QUEUE), encoding="utf-8")
    return path


def completed_jobs(tmp_path: Path, *replay_ids: str) -> Path:
    """Complete download records with their files, as the acquisition leaves them."""
    jobs_root = tmp_path / "private" / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    for replay_id in replay_ids:
        movie = tmp_path / f"{replay_id}.mp4"
        movie.write_bytes(b"movie")
        (jobs_root / f"{replay_id}.json").write_text(
            json.dumps({"status": "complete", "output": str(movie), "size": 5}),
            encoding="utf-8",
        )
    return jobs_root


def runner(
    *, listed: object = LISTED, list_exit: int = 0, download_exit: int = 0
) -> tuple[list[list[str]], Callable[..., subprocess.CompletedProcess[str]]]:
    """A stand-in for the authorized wrapper: listing JSON, then a download summary."""
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[-1] == "recordings":
            return subprocess.CompletedProcess(
                command, list_exit, json.dumps(listed), "" if list_exit == 0 else "no session"
            )
        return subprocess.CompletedProcess(
            command, download_exit, "Saved: 2", "" if download_exit == 0 else "denied"
        )

    return commands, run


def test_the_listing_and_the_download_are_the_checkouts_own_acquisition() -> None:
    assert tiktok_intake.list_command() == ["bash", "scripts/replay-authorized.sh", "recordings"]
    assert tiktok_intake.download_command() == [
        "bash",
        "scripts/replay-authorized.sh",
        "download-all",
    ]


def test_only_videos_the_checkout_lacks_are_taken_newest_first() -> None:
    taken = tiktok_intake.latest(tiktok_intake.rows(LISTED), limit=2)
    assert [row["replay_id"] for row in taken] == [
        "7000000000000000002",
        "7000000000000000003",
    ]
    assert tiktok_intake.latest(tiktok_intake.rows(LISTED), limit=1)[0]["replay_id"] == (
        "7000000000000000002"
    )
    assert tiktok_intake.latest(tiktok_intake.rows([LISTED[0]]), limit=1) == []
    for refused in (0, tiktok_intake.MAX_LIMIT + 1):
        with pytest.raises(ReplayError):
            tiktok_intake.latest(tiktok_intake.rows(LISTED), limit=refused)


def test_a_malformed_listing_is_refused_rather_than_guessed() -> None:
    broken: object
    for broken in (
        {"recordings": []},
        [{"replay_id": "not-a-number", "completed": False}],
        [{"replay_id": "7000000000000000002"}],
        [{"replay_id": "7000000000000000002", "completed": False, "start_time": "x"}],
    ):
        with pytest.raises(ReplayError):
            tiktok_intake.rows(broken)


def test_a_new_video_is_downloaded_by_the_wrapper_and_queued(tmp_path: Path) -> None:
    queue = queue_at(tmp_path)
    jobs_root = completed_jobs(tmp_path, "7000000000000000002")
    commands, run = runner()
    taken = tiktok_intake.intake(queue=queue, jobs_root=jobs_root, run=run)
    assert taken == ["7000000000000000002"]
    assert [command[-1] for command in commands] == ["recordings", "download-all"]
    assert recording_queue.load_queue(queue)[2] == ("7000000000000000002",)

    # Again with nothing new: no download is started at all.
    commands, run = runner(listed=[LISTED[0]])
    assert tiktok_intake.intake(queue=queue, jobs_root=jobs_root, run=run) == []
    assert [command[-1] for command in commands] == ["recordings"]


def test_a_refused_listing_or_download_is_reported_and_queues_nothing(tmp_path: Path) -> None:
    queue = queue_at(tmp_path)
    _, refusing_list = runner(list_exit=1)
    with pytest.raises(ReplayError):
        tiktok_intake.intake(queue=queue, jobs_root=tmp_path / "jobs", run=refusing_list)
    _, refusing_download = runner(download_exit=1)
    with pytest.raises(ReplayError):
        tiktok_intake.intake(queue=queue, jobs_root=tmp_path / "jobs", run=refusing_download)
    assert recording_queue.load_queue(queue)[2] == ()


def test_the_command_queues_the_latest_video_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    queue = queue_at(tmp_path)
    completed_jobs(tmp_path, "7000000000000000002")
    monkeypatch.chdir(tmp_path)
    commands, run = runner()
    monkeypatch.setattr(subprocess, "run", run)
    assert tiktok_intake.main(["--queue", str(queue)]) == 0
    assert capsys.readouterr().out.split() == ["7000000000000000002:", "queued"]
    assert recording_queue.load_queue(queue)[2] == ("7000000000000000002",)


def test_a_dry_run_prints_the_candidates_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands, run = runner()
    monkeypatch.setattr(subprocess, "run", run)
    assert (
        tiktok_intake.main(["--queue", str(tmp_path / "q.json"), "--limit", "2", "--dry-run"]) == 0
    )
    assert capsys.readouterr().out.splitlines() == [
        "7000000000000000002 newest",
        "7000000000000000003 middle",
    ]
    assert [command[-1] for command in commands] == ["recordings"]
    assert not (tmp_path / "q.json").exists()


def test_a_download_that_was_skipped_is_not_queued(tmp_path: Path) -> None:
    """Another process may hold the lock and then die: only a completed record is queued."""
    queue = queue_at(tmp_path)
    _, run = runner()
    with pytest.raises(ReplayError):
        tiktok_intake.intake(queue=queue, jobs_root=tmp_path / "jobs", run=run)
    assert recording_queue.load_queue(queue)[2] == ()
