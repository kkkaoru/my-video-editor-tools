"""Whether an audio stream holds speech, measured before the recognizers spend GPU minutes.

A replay of a game stream or a silent screen capture has nothing to recognize, yet the ASR stage
would decode it, run the model over the whole duration and find nothing. `speech_seconds`
measures the non-silent time with ffmpeg's own detector, and `has_speech` answers from that
measure, so one shared decision keeps the caption stages off such a recording. A stream whose
length cannot be measured counts as speech: a skip has to be justified by a measurement.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from replay.core import ReplayError

# Below this much non-silent audio a recording cannot hold a usable caption line.
DEFAULT_MIN_SPEECH_SECONDS = 5.0
# Speech in a live replay sits far above the room tone; two seconds of quiet is a pause, not a gap.
NOISE_FLOOR = "-35dB"
QUIET_SECONDS = "2"
DETECT_TIMEOUT_SECONDS = 900
DURATION = re.compile(r"Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)")
SILENCE = re.compile(r"silence_duration: (\d+(?:\.\d+)?)")


def measured(audio: Path, *, ffmpeg: str) -> tuple[float, float] | None:
    """The stream's length and its silent seconds, or None when ffmpeg cannot report a length."""
    done = subprocess.run(
        [ffmpeg, "-v", "info", "-nostdin", "-i", str(audio), "-map", "0:a:0",
         "-af", f"silencedetect=noise={NOISE_FLOOR}:d={QUIET_SECONDS}", "-f", "null", "-"],
        capture_output=True, text=True, timeout=DETECT_TIMEOUT_SECONDS, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReplayError(f"{audio.name}: silencedetect failed: {done.stderr.strip()[-300:]}")
    length = DURATION.search(done.stderr)
    if length is None:
        return None
    hours, minutes, seconds = length.groups()
    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    silent = sum(float(value) for value in SILENCE.findall(done.stderr))
    return duration, silent


def speech_seconds(audio: Path, *, ffmpeg: str) -> float | None:
    """The non-silent seconds of `audio`; None when they cannot be measured.

    A missing decoder or an unreadable stream answers None, so the caller keeps its recognizer:
    leaving the model off has to be justified by a measurement, never by a failed one.
    """
    try:
        lengths = measured(audio, ffmpeg=ffmpeg)
    except (OSError, subprocess.SubprocessError, ReplayError):
        return None
    return None if lengths is None else max(0.0, lengths[0] - lengths[1])


def has_speech(audio: Path, *, ffmpeg: str, minimum: float = DEFAULT_MIN_SPEECH_SECONDS) -> bool:
    """Whether `audio` holds at least `minimum` seconds of speech."""
    seconds = speech_seconds(audio, ffmpeg=ffmpeg)
    return True if seconds is None else seconds >= minimum
