"""Remote face-columns parts: the host check, the pushed code, the cmd line and the part check."""

import base64
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from replay import face_columns_remote as remote
from replay import gpu_lease
from replay.core import ReplayError


def test_the_host_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPLAY_REMOTE_SSH", " my-win ")
    assert remote.host_from_env() == "my-win"
    monkeypatch.setenv("REPLAY_REMOTE_SSH", "")
    assert remote.host_from_env() is None
    monkeypatch.delenv("REPLAY_REMOTE_SSH")
    assert remote.host_from_env() is None


def test_a_host_is_ready_when_it_answers_with_its_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    def answered(command: list[str], **options: object) -> SimpleNamespace:
        asked.append(command)
        return SimpleNamespace(returncode=0, stdout="ready\r\n")

    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    monkeypatch.setattr(subprocess, "run", answered)
    assert remote.ready("my-win") is True
    assert asked == [[
        "ssh", *remote.CONNECT, "my-win",
        r"if exist replay-offload\backends\rocm\venv\Scripts\python.exe "
        r"if exist replay-offload\bin\ffmpeg.exe echo ready",
    ]]  # fmt: skip
    monkeypatch.setattr(subprocess, "run", lambda command, **options: SimpleNamespace(
        returncode=0, stdout=""))  # fmt: skip
    assert remote.ready("my-win") is False

    def silent(command: list[str], **options: object) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(subprocess, "run", silent)
    assert remote.ready("my-win") is False


def test_the_code_and_tensors_are_pushed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    copied: list[list[str]] = []
    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: copied.append(command))
    remote.push("my-win", tmp_path, tmp_path / "tensors.npz")
    code = tmp_path / "src" / "replay"
    assert copied == [
        ["scp", "-q", *remote.CONNECT, f"{code}/__init__.py",
         f"{code}/core.py", f"{code}/recordings.py", f"{code}/face_columns_sr.py",
         "my-win:replay-offload/src/replay/"],
        ["scp", "-q", *remote.CONNECT, f"{tmp_path}/tensors.npz",
         "my-win:replay-offload/tensors.npz"],
    ]  # fmt: skip


def test_the_remote_job_takes_the_pushed_tensors() -> None:
    assert remote.remote_job('{"model": "/mac/model.pth", "column": 3}') == (
        '{"model": "tensors.npz", "column": 3}\n'
    )


def test_the_host_pipes_the_windows_into_the_same_encoder() -> None:
    encoder = ["ffmpeg", "-v", "error", "-crf", "16", "/mac/parts/part-0003.mp4"]
    assert remote.command("part-0003", encoder) == (
        r"cd /d %USERPROFILE%\replay-offload && set PYTHONPATH=src&& "
        r"set TEMP=%USERPROFILE%\replay-offload\tmp&& set TMP=%USERPROFILE%\replay-offload\tmp&& "
        r"set MIOPEN_USER_DB_PATH=%USERPROFILE%\replay-offload\backends\rocm\cache\miopen&& "
        r"set MIOPEN_CUSTOM_CACHE_DIR=%USERPROFILE%\replay-offload\backends\rocm\cache\miopen&& "
        r"del /q parts\part-0003.mp4 2>nul & backends\rocm\venv\Scripts\python.exe -B -m "
        r"replay.face_columns_sr jobs\part-0003.json --engines rocm --windows-in | "
        r"%USERPROFILE%\replay-offload\bin\ffmpeg.exe -v error -crf 16 parts\part-0003.mp4"
    )


def probed(stream: dict[str, object]) -> object:
    return lambda command, **options: SimpleNamespace(stdout=json.dumps({"streams": [stream]}))


GOOD = {
    "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p", "sample_aspect_ratio": "1:1",
    "level": 40, "r_frame_rate": "30/1", "time_base": "1/15360", "width": 1080, "height": 1920,
    "nb_read_packets": "120",
}  # fmt: skip


def test_a_remote_part_must_match_the_local_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = tmp_path / "remote-part-0003.mp4"
    monkeypatch.setattr(subprocess, "run", probed(GOOD))
    remote.verify(part, 120, (1080, 1920))
    monkeypatch.setattr(subprocess, "run", probed({**GOOD, "nb_read_packets": "119"}))
    with pytest.raises(ReplayError, match="nb_read_packets': '119'"):
        remote.verify(part, 120, (1080, 1920))
    monkeypatch.setattr(subprocess, "run", lambda command, **options: SimpleNamespace(stdout="{}"))
    with pytest.raises(ReplayError, match="differs"):
        remote.verify(part, 120, (1080, 1920))


class Sender:
    """The local windows sender: a context manager with a return code."""

    def __init__(self, code: int) -> None:
        self.returncode = code
        self.stdout = None

    def __enter__(self) -> "Sender":
        return self

    def __exit__(self, *details: object) -> None:
        return None


def test_a_part_is_made_on_the_host_fetched_and_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = tmp_path / "part-0003.sr-job.json"
    job.write_text('{"model": "/mac/model.pth"}\n', encoding="utf-8")
    ran: list[list[str]] = []
    staged: list[str] = []

    def run(command: list[str], **options: object) -> SimpleNamespace:
        ran.append(command)
        if command[0] == "scp" and command[-1].endswith(".json"):
            staged.append(Path(command[-2]).read_text(encoding="utf-8"))
        if command[0] == "ffprobe":
            return SimpleNamespace(stdout=json.dumps({"streams": [GOOD]}))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: Sender(0))
    remote.make("my-win", name="part-0003", job=job, sender=["send"], encoder=["ffmpeg", "out"],
                frames=120, size=(1080, 1920), download=tmp_path / "remote.mp4")  # fmt: skip
    assert staged == ['{"model": "tensors.npz"}\n']
    assert [command[0] for command in ran] == ["scp", "ssh", "scp", "ssh", "ffprobe"]
    assert ran[2][-2:] == ["my-win:replay-offload/parts/part-0003.mp4", f"{tmp_path}/remote.mp4"]
    assert not (tmp_path / "part-0003.remote.json").exists()
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: Sender(1))
    with pytest.raises(ReplayError, match=r"Sending \(1\) or the host \(0\) failed"):
        remote.make("my-win", name="part-0003", job=job, sender=["send"],
                    encoder=["ffmpeg", "out"], frames=120, size=(1080, 1920),
                    download=tmp_path / "remote.mp4")  # fmt: skip


def test_a_released_part_leaves_no_process_and_no_file_on_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: ran.append(command))
    remote.release("my-win", "part-0003")
    (line,) = ran
    assert line[:6] == ["ssh", *remote.CONNECT, "my-win"]
    assert len(line) == 7
    kill, _, files = line[6].partition(" & ")
    name, _, encoded = kill.partition(" -EncodedCommand ")
    assert name == "powershell -NoProfile"
    script = base64.b64decode(encoded).decode("utf-16-le")
    assert "Stop-Process -Id { $_.ProcessId } -Force" in script
    assert "*jobs\\part-0003.json*" in script  # this part's own processes, never another's
    assert files == r"del /q replay-offload\parts\part-0003.mp4 replay-offload\jobs\part-0003.json"
    with pytest.raises(ReplayError, match="is not a part name"):
        remote.release("my-win", "part-0003 & echo x")

    def unreachable(command: list[str], **options: object) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(command, 30)

    monkeypatch.setattr(subprocess, "run", unreachable)
    remote.release("my-win", "part-0003")  # a host that does not answer is no reason to fail


def test_a_failed_part_is_still_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # fmt: skip
    job = tmp_path / "part-0003.sr-job.json"
    job.write_text('{"model": "/mac/model.pth"}\n', encoding="utf-8")
    ran: list[list[str]] = []

    def run(command: list[str], **options: object) -> SimpleNamespace:
        ran.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(remote, "is_linux", lambda host: False)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", lambda command, **options: Sender(1))
    with pytest.raises(ReplayError, match="failed for part-0003"):
        remote.make("my-win", name="part-0003", job=job, sender=["send"],
                    encoder=["ffmpeg", "out"], frames=120, size=(1080, 1920),
                    download=tmp_path / "remote.mp4")  # fmt: skip
    assert "-EncodedCommand" in ran[-1][-1]
    assert not (tmp_path / "part-0003.remote.json").exists()


def test_the_log_names_the_remote(capsys: pytest.CaptureFixture[str]) -> None:
    remote.log("part-0003.mp4 made")
    assert capsys.readouterr().err == "remote: part-0003.mp4 made\n"


def test_a_host_has_one_lease_beside_this_macs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "gpu-leases")
    directory = remote.leases("my-win")
    assert directory == tmp_path / "remote-my-win"
    assert (directory / "settings.json").read_text(encoding="utf-8") == '{"capacity": 1}\n'
    (directory / "settings.json").write_text('{"capacity": 2}\n', encoding="utf-8")
    assert remote.leases("my-win") == directory
    assert gpu_lease.settings(directory) == (2, ())
    with pytest.raises(ReplayError, match="ssh host alias"):
        remote.leases("../gpu-leases")


def test_a_lease_waits_while_wanted_and_gives_up_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "gpu-leases")
    asked: list[bool] = []

    def wanted() -> bool:
        asked.append(True)
        return len(asked) < 2

    first = remote.lease("my-win", "rec", step="face-columns", wanted=wanted)
    assert first is not None
    assert remote.lease("my-win", "rec", step="face-columns", wanted=wanted,
                        poll_seconds=0.0) is None  # fmt: skip
    assert asked == [True, True]
    assert list((tmp_path / "remote-my-win" / "waiting").iterdir()) == []
    gpu_lease.release(first)
    again = remote.lease("my-win", "rec", step="face-columns", wanted=wanted)
    assert again is not None
    gpu_lease.release(again)
