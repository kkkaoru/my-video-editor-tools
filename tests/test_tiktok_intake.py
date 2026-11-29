"""TikTok intake: the newest videos the checkout lacks, through its own authorized acquisition."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from replay import failure_notify, recording_queue, tiktok_intake, video_config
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


def test_a_row_the_api_could_not_resolve_is_never_a_candidate() -> None:
    """An unresolved row has no finished media, so taking it would queue a doomed download."""
    listed = [
        {"replay_id": "7000000000000000004", "available": False, "completed": False,
         "start_time": 1_700_000_300},
        *LISTED[1:],
    ]  # fmt: skip
    assert [
        row["replay_id"] for row in tiktok_intake.latest(tiktok_intake.rows(listed), limit=1)
    ] == (["7000000000000000002"])


def test_a_failure_whose_message_is_on_stdout_is_reported_not_dropped(tmp_path: Path) -> None:
    """The CLI prints its own errors on stdout; reading only stderr said ``no message``."""

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 1, "Error: Invalid replay duration.\n", "")

    with pytest.raises(ReplayError, match="Invalid replay duration"):
        tiktok_intake.intake(queue=queue_at(tmp_path), jobs_root=tmp_path, run=run)


def test_a_download_still_running_in_another_intake_is_waited_for_not_failed(
    tmp_path: Path,
) -> None:
    """Two clicks in a row: the second sees the first's running record and waits for it."""
    queue = queue_at(tmp_path)
    jobs_root = tmp_path / "jobs"
    jobs_root.mkdir()
    movie = tmp_path / "newest.mp4"
    movie.write_bytes(b"movie")
    record = jobs_root / "7000000000000000002.json"
    record.write_text(
        json.dumps({"status": "running", "output": str(movie), "size": 0}), encoding="utf-8"
    )
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        record.write_text(
            json.dumps({"status": "complete", "output": str(movie), "size": 5}), encoding="utf-8"
        )

    _, run = runner()
    taken = tiktok_intake.intake(queue=queue, jobs_root=jobs_root, run=run, sleep=sleep)
    assert taken == ["7000000000000000002"]
    assert polls == [tiktok_intake.POLL_SECONDS]
    assert recording_queue.load_queue(queue)[2] == ("7000000000000000002",)


def test_a_download_that_never_started_is_reported_without_waiting(tmp_path: Path) -> None:
    """No record at all is a real failure: waiting on it would only delay the message."""

    def sleep(_seconds: float) -> None:
        raise AssertionError("a download that never started must not be waited for")

    _, run = runner()
    with pytest.raises(ReplayError, match="Not downloaded yet"):
        tiktok_intake.intake(
            queue=queue_at(tmp_path), jobs_root=tmp_path / "jobs", run=run, sleep=sleep
        )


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


def test_the_session_choices_become_the_recordings_settings(tmp_path: Path) -> None:
    """字幕/BGM のチェックは video-config.json に書かれ、既存の設定は上書きしない。"""
    queue = queue_at(tmp_path)
    jobs_root = completed_jobs(tmp_path, "7000000000000000002")
    _, run = runner()
    tiktok_intake.intake(
        queue=queue, jobs_root=jobs_root, checkout=tmp_path, subtitles=True, bgm=True, run=run
    )
    settings = tmp_path / "edits" / "replay-7000000000000000002" / "video-config.json"
    config = json.loads(settings.read_text(encoding="utf-8"))
    assert config == {
        "version": 1,
        "cleanup": {"sourceCaptions": False},
        "audio": {"delivery": "original-mix", "intent": video_config.SESSION_BGM_INTENT},
    }
    video_config.validated(config)
    # A recording that already decided keeps its settings.
    settings.write_text('{"version": 1, "clips": false}', encoding="utf-8")
    tiktok_intake.write_session_config(settings.parent, subtitles=False, bgm=False)
    assert json.loads(settings.read_text(encoding="utf-8")) == {"version": 1, "clips": False}


def test_the_default_choices_remove_the_captions_and_the_music() -> None:
    """Unchecked, both choices are the pipeline's own default, unchanged."""
    default = tiktok_intake.session_config(subtitles=False, bgm=False)
    assert default == {"version": 1, "cleanup": {"sourceCaptions": True}}
    video_config.validated(default)


def test_skipping_the_silent_cut_is_written_for_the_cut_step(tmp_path: Path) -> None:
    """無音カットを切ると ``cut.nonSpeech: false`` が残り、切の工程が全フレームを保つ。"""
    config = tiktok_intake.session_config(subtitles=False, bgm=False, silence_cut=False)
    assert config["cut"] == {"nonSpeech": False}
    video_config.validated(config)
    root = tmp_path / "edits" / "replay-7000000000000000002"
    tiktok_intake.write_session_config(root, subtitles=False, bgm=False, silence_cut=False)
    written = json.loads((root / "video-config.json").read_text(encoding="utf-8"))
    assert written["cut"] == {"nonSpeech": False}
    # On stays the pipeline's default: no key, so an existing file is unchanged.
    assert "cut" not in tiktok_intake.session_config(
        subtitles=False, bgm=False, silence_cut=True
    )


def test_the_command_passes_the_silent_cut_choice_to_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--silence-cut off`` reaches the intake that writes video-config.json."""
    queue = queue_at(tmp_path)
    taken: list[dict[str, object]] = []

    def fake(**kwargs: object) -> list[str]:
        taken.append(kwargs)
        return []

    monkeypatch.setattr(tiktok_intake, "intake", fake)
    code = tiktok_intake.main(
        [
            "--queue", str(queue), "--silence-cut", "off", "--bgm", "off",
            "--subtitles", "off",
        ]
    )  # fmt: skip
    assert code == 0
    assert taken[0]["silence_cut"] is False
    assert taken[0]["bgm"] is False
    assert taken[0]["subtitles"] is False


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


def test_a_refused_intake_reaches_a_person_instead_of_only_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A capture that never starts must notify, not wait for someone to read the log."""
    seen: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def notify(*args: object, **kwargs: object) -> None:
        seen.append((args, kwargs))

    monkeypatch.setattr(failure_notify, "notify", notify)
    _, refusing_list = runner(list_exit=1)
    monkeypatch.setattr(subprocess, "run", refusing_list)
    assert tiktok_intake.main(["--queue", str(queue_at(tmp_path))]) == 1
    assert "tiktok-intake:" in capsys.readouterr().out
    assert seen[0][0][:2] == ("intake", "tiktok-intake")
    assert "no session" in str(seen[0][1]["cause"])
