"""External tool calls and raw sample exchange shared by the cover song stages."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError

SAMPLE_RATE = 44100
Floats = NDArray[np.float64]


def run_tool(
    command: Sequence[str],
    *,
    stdin: bytes | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
) -> bytes:
    """Run one external tool to completion and return its stdout; a timeout kills it."""
    try:
        result = subprocess.run(
            list(command),
            input=stdin,
            capture_output=True,
            check=True,
            env=env,
            cwd=cwd,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", "replace").strip()
        raise ReplayError(f"{command[0]} failed: {detail}") from error
    except OSError as error:
        raise ReplayError(f"{command[0]} could not start") from error
    return result.stdout


def ffmpeg(*arguments: str, stdin: bytes | None = None, timeout: float | None = None) -> None:
    """Run ffmpeg quietly; outputs may overwrite since the stage owns them."""
    run_tool(
        ("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments),
        stdin=stdin,
        timeout=timeout,
    )


def read_mono(path: Path, rate: int | None = None) -> Floats:
    """Decoded mono samples, resampled by ffmpeg when ``rate`` is given."""
    resample = ("-ar", str(rate)) if rate is not None else ()
    pcm = run_tool(
        ("ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", *resample, "-")
    )
    return np.frombuffer(pcm, dtype="<f4").astype(np.float64)


def write_mono(path: Path, samples: Floats) -> None:
    """Write mono 32-bit float PCM at the working sample rate."""
    raw = np.asarray(samples, dtype=np.float32).tobytes()
    rate = str(SAMPLE_RATE)
    ffmpeg(
        "-f", "f32le", "-ar", rate, "-ac", "1", "-i", "-", "-c:a", "pcm_f32le", str(path), stdin=raw
    )
