"""Speech presence: a silent recording is recognized as having nothing to caption."""

import shutil
import subprocess
from pathlib import Path

import pytest

from replay import speech_presence

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
needs_ffmpeg = pytest.mark.skipif(not Path(FFMPEG).exists(), reason="ffmpeg is not installed")


def audio(path: Path, *, source: str) -> Path:
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", source, "-t", "10",
         "-c:a", "pcm_s16le", str(path)],
        check=True, capture_output=True,
    )  # fmt: skip
    return path


@needs_ffmpeg
def test_a_silent_recording_has_no_speech(tmp_path: Path) -> None:
    quiet = audio(tmp_path / "quiet.wav", source="anullsrc=r=48000:cl=mono")

    assert speech_presence.has_speech(quiet, ffmpeg=FFMPEG) is False
    assert speech_presence.speech_seconds(quiet, ffmpeg=FFMPEG) == pytest.approx(0.0, abs=0.5)


@needs_ffmpeg
def test_a_voiced_recording_has_speech(tmp_path: Path) -> None:
    loud = audio(tmp_path / "loud.wav", source="sine=frequency=440:sample_rate=48000")

    assert speech_presence.has_speech(loud, ffmpeg=FFMPEG) is True


@needs_ffmpeg
def test_the_threshold_is_the_caller_s(tmp_path: Path) -> None:
    quiet = audio(tmp_path / "quiet.wav", source="anullsrc=r=48000:cl=mono")

    assert speech_presence.has_speech(quiet, ffmpeg=FFMPEG, minimum=0.0) is True


def test_an_unmeasurable_length_counts_as_speech(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_presence, "measured", lambda *_args, **_kwargs: None)

    assert speech_presence.has_speech(tmp_path / "unknown.wav", ffmpeg=FFMPEG) is True
    assert speech_presence.speech_seconds(tmp_path / "unknown.wav", ffmpeg=FFMPEG) is None


def test_a_missing_decoder_keeps_the_recognizer(tmp_path: Path) -> None:
    quiet = tmp_path / "quiet.wav"
    quiet.write_bytes(b"not audio")

    assert speech_presence.has_speech(quiet, ffmpeg=str(tmp_path / "absent")) is True
