#!/usr/bin/env python3
"""Is the BGM under a written export the track at the movie's own clock?

A bed that plays through sits at the movie's own time: the sound at 100 s of the movie is the
track at 100 s. A bed that repeats one short part of the track sounds the same seconds again and
again, a bed that restarts at every join piece returns to the track's start, and a missing bed
sounds nothing at all.

Speech hides a bed mixed under it, so probes are taken where the movie is quietest: there the bed
is what the file carries, and the track is what it should be. Each probe looks for the track near
the movie's clock first, and only when that fails searches the whole track to say where the sound
it did find actually came from.

Usage:
  .venv/bin/python scripts/check-bgm-bed.py MOVIE TRACK [--step 60] [--window 8] [--report]

Exit status 0 only when every probe finds the track at the movie's own clock.
"""

from __future__ import annotations

import argparse
import subprocess

import numpy as np

ANALYSIS_RATE = 2_000
# A probe correlates at least this well with the track to count as the bed's own sound.
FOUND = 0.15
# A bed mixed under speech only shows as a small peak. These two files measured the same probes:
# a written bed averaged 0.0157 at the movie's clock, a bed that never played through averaged
# 0.0026, so the clock average is what tells them apart (2026-11-21).
CLOCK_MEAN = 0.008
# The peak must sit at the movie's clock this often, or the bed restarts or repeats instead.
ON_CLOCK_SHARE = 0.7
# How far from the movie's clock a probe may find the track and still be the same pass (s).
NEAR = 10.0
# Two moments this far apart in the movie must not sound the same place in the track.
APART_SECONDS = 60.0
# How far a lag may sit from the movie's own clock and still be that pass (s).
ADVANCE_TOLERANCE = 2.0


def decode(path: str, rate: int) -> np.ndarray:
    """Mono float samples of the file's first audio track, at `rate`, through ffmpeg."""
    done = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-f",
            "f32le",
            "-",
        ],
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    if done.returncode != 0:
        raise SystemExit(f"ffmpeg could not read {path}: {done.stderr.decode()[:400]}")
    return np.frombuffer(done.stdout, dtype=np.float32)


def decimate(signal: np.ndarray, factor: int) -> np.ndarray:
    usable = len(signal) - len(signal) % factor
    return signal[:usable].reshape(-1, factor).mean(axis=1)


def lag_score(correlation: np.ndarray, low: int, high: int, scale: float) -> tuple[int, float]:
    window = np.abs(correlation[low:high])
    if window.size == 0:
        return low, 0.0
    offset = int(np.argmax(window))
    return low + offset, float(window[offset] / scale)


def quiet_starts(signal: np.ndarray, size: int, step: int, span: float, rate: int) -> list[float]:
    """The quietest `size`-sample window in every `span` seconds of `signal`, as start times."""
    starts: list[float] = []
    block = int(span * rate)
    begin = 0
    while begin + size <= len(signal):
        end = min(begin + block, len(signal) - size + 1)
        best = None
        for at in range(begin, end, step):
            rms = float(np.sqrt((signal[at : at + size].astype(np.float64) ** 2).mean()))
            if best is None or rms < best[0]:
                best = (rms, at)
        if best is not None:
            starts.append(best[1] / rate)
        begin = end
    return starts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie")
    parser.add_argument("track")
    parser.add_argument("--step", type=float, default=60.0, help="one probe per this many seconds")
    parser.add_argument("--window", type=float, default=8.0)
    parser.add_argument("--report", action="store_true", help="print scores and always exit 0")
    arguments = parser.parse_args()

    source_rate = 8_000
    export = decimate(decode(arguments.movie, source_rate), source_rate // ANALYSIS_RATE)
    track = decimate(decode(arguments.track, source_rate), source_rate // ANALYSIS_RATE)
    rate = ANALYSIS_RATE
    size = int(arguments.window * rate)
    if len(track) <= size * 2 or len(export) <= size:
        print("check-bgm-bed FAIL the movie or the track is too short to measure")
        return 2
    track_seconds = len(track) / rate
    print(
        f"check-bgm-bed movie {len(export) / rate:.1f}s track {track_seconds:.1f}s"
        f" window {arguments.window:.0f}s step {arguments.step:.0f}s"
    )

    track_norm = float(np.linalg.norm(track)) or 1.0
    fft_size = 1 << int(np.ceil(np.log2(len(track) + size)))
    track_spectrum = np.fft.rfft(track, fft_size)
    last_lag = len(track) - size

    probes: list[tuple[float, float, float]] = []
    clock_scores: list[float] = []
    floor_scores: list[float] = []
    off_clock: list[str] = []
    for start in quiet_starts(export, size, rate, arguments.step, rate):
        begin = int(start * rate)
        window = export[begin : begin + size]
        if len(window) < size:
            break
        correlation = np.fft.irfft(
            track_spectrum * np.conj(np.fft.rfft(window, fft_size)), fft_size
        )
        scale = float(np.linalg.norm(window)) * track_norm or 1.0
        expected = start % track_seconds
        low = max(0, int((expected - NEAR) * rate))
        high = min(last_lag, int((expected + NEAR) * rate))
        lag, score = lag_score(correlation, low, high, scale)
        where = lag / rate
        # Where the sound it did find comes from, so a repeat can be named. A bed mixed well
        # under speech only shows as a small peak, so both scores are always reported and the
        # file's own floor is what they are read against (see --report).
        whole_lag, whole_score = lag_score(correlation, 0, last_lag, scale)
        clock_scores.append(score)
        floor_scores.append(whole_score)
        print(
            f"  movie {start:8.1f}s  near {score:.4f} (track {where:8.2f}s)"
            f"  whole {whole_score:.4f} (track {whole_lag / rate:8.2f}s)"
        )
        if abs(where - expected) <= ADVANCE_TOLERANCE:
            probes.append((start, where, score))
        else:
            if whole_score >= FOUND:
                off_clock.append(
                    f"{start:.0f}s sounds {whole_lag / rate:.1f}s of the track,"
                    f" not {expected:.1f}s (score {whole_score:.3f})"
                )
                print(
                    f"  movie {start:8.1f}s  track {whole_lag / rate:8.2f}s"
                    f"  score {whole_score:.3f}  off clock"
                )
            else:
                off_clock.append(f"{start:.0f}s has no BGM (best score {whole_score:.3f})")
                print(f"  movie {start:8.1f}s  no BGM  best score {whole_score:.3f}")

    repeats: list[str] = []
    for index, (when, where, _) in enumerate(probes):
        for later_when, later_where, _ in probes[index + 1 :]:
            if later_when - when >= APART_SECONDS and abs(later_where - where) < ADVANCE_TOLERANCE:
                repeats.append(
                    f"{when:.0f}s and {later_when:.0f}s both sound {where:.1f}s of the track"
                )

    for line in repeats[:5]:
        print(f"  repeat: {line}")
    for line in off_clock[:5]:
        print(f"  missing: {line}")
    mean_clock = float(np.mean(clock_scores)) if clock_scores else 0.0
    mean_floor = float(np.mean(floor_scores)) if floor_scores else 0.0
    print(
        f"check-bgm-bed scores clock mean {mean_clock:.4f} floor mean {mean_floor:.4f}"
        f" probes {len(clock_scores)}"
    )
    if arguments.report:
        print(
            f"check-bgm-bed report {len(probes)} on clock, {len(off_clock)} off,"
            f" {len(repeats)} repeat"
        )
        return 0
    if mean_clock < CLOCK_MEAN:
        print(
            f"check-bgm-bed FAIL the bed averages {mean_clock:.4f} at the movie's clock,"
            f" under the {CLOCK_MEAN} a written bed reaches: it is missing, or it plays a part"
            f" that is not the movie's own seconds"
        )
        return 1
    share = len(probes) / len(clock_scores) if clock_scores else 0.0
    if share < ON_CLOCK_SHARE:
        print(
            f"check-bgm-bed FAIL only {len(probes)} of {len(clock_scores)} probes peak within"
            f" {ADVANCE_TOLERANCE:.0f}s of the movie's clock: the bed restarts or repeats"
        )
        return 1
    if repeats or off_clock:
        print(
            f"check-bgm-bed FAIL {len(off_clock)} probe(s) not at the movie's clock,"
            f" {len(repeats)} repeated part(s)"
        )
        return 1
    print(
        f"check-bgm-bed PASS the bed plays through at {len(probes)} of"
        f" {len(clock_scores)} probe(s), clock mean {mean_clock:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
