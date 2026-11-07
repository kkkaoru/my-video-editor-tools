import subprocess
from pathlib import Path

import numpy as np
import pytest

from replay import cover_audio
from replay.core import ReplayError


def test_run_tool_returns_stdout_and_passes_its_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[object] = []

    def fake_run(command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        seen.append((command, options["input"], options["env"], options["cwd"], options["timeout"]))
        return subprocess.CompletedProcess(command, 0, stdout=b"out")

    monkeypatch.setattr(subprocess, "run", fake_run)
    output = cover_audio.run_tool(
        ("tool", "-x"), stdin=b"in", env={"A": "1"}, cwd=tmp_path, timeout=5.0
    )
    assert output == b"out"
    assert seen == [(["tool", "-x"], b"in", {"A": "1"}, tmp_path, 5.0)]


def test_run_tool_reports_a_failure_with_its_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **_: object) -> None:
        raise subprocess.CalledProcessError(1, command, stderr=b"bad input\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ReplayError, match="tool failed: bad input"):
        cover_audio.run_tool(("tool",))


def test_run_tool_reports_a_tool_that_cannot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(_: list[str], **__: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ReplayError, match="tool could not start"):
        cover_audio.run_tool(("tool",))


def test_ffmpeg_runs_quietly_and_overwrites(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[str, ...], bytes | None, float | None]] = []

    def fake_tool(command: tuple[str, ...], *, stdin: bytes | None, timeout: float | None) -> bytes:
        calls.append((command, stdin, timeout))
        return b""

    monkeypatch.setattr(cover_audio, "run_tool", fake_tool)
    cover_audio.ffmpeg("-i", "a.wav", stdin=b"x", timeout=5.0)
    assert calls == [
        (("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", "a.wav"), b"x", 5.0)
    ]


def test_read_mono_decodes_float_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[tuple[str, ...]] = []

    def fake_tool(command: tuple[str, ...]) -> bytes:
        commands.append(command)
        return np.array([0.5, -0.25], dtype="<f4").tobytes()

    monkeypatch.setattr(cover_audio, "run_tool", fake_tool)
    assert cover_audio.read_mono(Path("a.wav")).tolist() == [0.5, -0.25]
    assert commands == [("ffmpeg", "-v", "error", "-i", "a.wav", "-f", "f32le", "-ac", "1", "-")]


def test_read_mono_resamples_when_a_rate_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[tuple[str, ...]] = []

    def fake_tool(command: tuple[str, ...]) -> bytes:
        commands.append(command)
        return b""

    monkeypatch.setattr(cover_audio, "run_tool", fake_tool)
    assert cover_audio.read_mono(Path("a.wav"), 16000).tolist() == []
    assert commands[0][-3:] == ("-ar", "16000", "-")


def test_write_mono_pipes_float_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[str, ...], bytes | None]] = []

    def fake_ffmpeg(*arguments: str, stdin: bytes | None = None) -> None:
        calls.append((arguments, stdin))

    monkeypatch.setattr(cover_audio, "ffmpeg", fake_ffmpeg)
    cover_audio.write_mono(Path("o.wav"), np.array([0.5]))
    assert calls == [
        (
            ("-f", "f32le", "-ar", "44100", "-ac", "1", "-i", "-", "-c:a", "pcm_f32le", "o.wav"),
            b"\x00\x00\x00?",
        )
    ]
