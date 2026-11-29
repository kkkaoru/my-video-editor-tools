"""Judge an exported movie's BGM mechanically: one music bed, or two.

An export that mixes the library BGM over footage whose own music bed is still there plays
two different pieces of music at once — the dissonance a doubled BGM makes. Both signals are
known files: the source movie and the library track. In speech-free windows (the gaps between
the export's own cues) the export's audio is fitted as

    export ~ a * source + b * library

so ``a`` says how much of the source's music survived and ``b`` how much library BGM was
mixed. ``a`` and ``b`` both well above zero means two beds.

The lag of each known signal is found by FFT cross-correlation, because a piece is a range of
the source, not its start.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

RATE = 16_000
WINDOW_SECONDS = 4.0
# Windows overlap, so the export's last piece is measured too: a join a few seconds before the
# end leaves no window of its own otherwise.
HOP_SECONDS = 2.0
# The lag search runs on every STEP-th sample (1 kHz) and is then refined at full rate, so a
# four-hour source costs a few seconds instead of minutes and a gigabyte of FFT buffers.
STEP = 16
# The smallest fitted scale that counts as a signal being audible in the export.
AUDIBLE = 0.1
# The smallest share of its track a bed may sit at and still be under the export, when the
# export records no gain to compare against: -46 dB, quieter than any mixed bed.
SCALE_FLOOR = 0.005
# A source bed fitted at this scale or more is still in the export at full level.
PRESENT = 0.3
# Seconds the bed's measured position may drift from the export's own clock.
CONTINUES = 0.25
# How alike the export must sound a loop earlier for a jump back to be that loop wrapping.
REPEATS = 0.5
# A window whose bed matches the library this well has its position measured.
MATCHED = 0.4
# How much better the best place must be than the next one for a position to be measured.
UNAMBIGUOUS = 0.05
# How finely the export's bed is placed inside its loop, in seconds.
OFFSET_STEP = 0.25
# A window whose voice is found in the source this well has its bed isolated.
FOUND = 0.8


def read_wav(path: Path) -> NDArray[np.float32]:
    with wave.open(str(path)) as handle:
        if handle.getframerate() != RATE or handle.getnchannels() != 1:
            raise ValueError(f"{path.name}: expected mono {RATE} Hz")
        return (
            np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16).astype(np.float32)
            / 32768.0
        )


def extract(movie: Path, destination: Path) -> NDArray[np.float32]:
    """The movie's first audio track as mono 16 kHz samples, written to `destination`."""
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(movie),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-f",
            "wav",
            str(destination),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"{movie.name}: {result.stderr.strip() or 'no audio'}")
    return read_wav(destination)


def best_lag(probe: NDArray[np.float32], track: NDArray[np.float32]) -> tuple[int, float, float]:
    """Lag of `probe` inside `track`, how alike the two are there, and the best other place.

    A span of the bed that straddles the loop's seam is explained by two places at once, so the
    best other place is as alike as the best one and the span measures no position.
    """
    if len(track) < len(probe):
        track = np.pad(track, (0, len(probe) - len(track)))
    coarse_probe = probe[::STEP].astype(np.float64)
    coarse_track = track[::STEP].astype(np.float64)
    scores = np.abs(_correlate(coarse_probe, coarse_track))
    lag = int(np.argmax(scores)) * STEP
    # The coarse peak is within one coarse step; search the full-rate samples around it.
    best = (lag, 0.0)
    for shift in range(max(0, lag - STEP), min(len(track) - len(probe), lag + STEP) + 1):
        score = _cosine(probe, track[shift : shift + len(probe)])
        if abs(score) > abs(best[1]):
            best = (shift, score)
    scores[max(0, best[0] // STEP - 1) : best[0] // STEP + 2] = 0
    return best[0], best[1], float(scores.max())


def _cosine(left: NDArray[np.float32], right: NDArray[np.float32]) -> float:
    """How alike two spans of audio are, from -1 to 1; 0 when either is silent."""
    left_energy = np.sum(left.astype(np.float64) ** 2)
    right_energy = np.sum(right.astype(np.float64) ** 2)
    energy = float(np.sqrt(left_energy * right_energy))
    if energy <= 0:
        return 0.0
    return float(np.dot(left.astype(np.float64), right.astype(np.float64)) / energy)


def _correlate(probe: NDArray[np.float64], track: NDArray[np.float64]) -> NDArray[np.float64]:
    """How alike `probe` and every span of `track` are, from -1 to 1."""
    size = 1 << int(np.ceil(np.log2(len(track) + len(probe))))
    correlation = np.fft.irfft(np.fft.rfft(track, size) * np.conj(np.fft.rfft(probe, size)), size)[
        : len(track) - len(probe) + 1
    ]
    energy: NDArray[np.float64] = np.concatenate([[0.0], np.cumsum(track.astype(np.float64) ** 2)])
    local = np.sqrt(
        np.maximum(
            energy[len(probe) : len(probe) + len(correlation)] - energy[: len(correlation)], 1e-12
        )
    )
    probe_energy = float(np.sqrt(np.sum(probe**2)))
    if probe_energy <= 0:
        return np.zeros(len(correlation))
    return correlation / (local * probe_energy)


def fit(
    export: NDArray[np.float32], source: NDArray[np.float32], library: NDArray[np.float32]
) -> tuple[float, float]:
    """Least squares ``a``, ``b`` of ``export ~ a * source + b * library``."""
    design = np.stack([source, library], axis=1)
    coefficients, *_ = np.linalg.lstsq(design, export, rcond=None)
    return float(coefficients[0]), float(coefficients[1])


def speech_free(start: float, end: float, cues: list[tuple[float, float]]) -> bool:
    """Whether no cue covers the span from `start` to `end`."""
    return not any(cue_start < end and start < cue_end for cue_start, cue_end in cues)


def judge(
    export: NDArray[np.float32],
    source: NDArray[np.float32],
    library: NDArray[np.float32],
    cues: list[tuple[float, float]],
    expect_bgm: bool = False,
    loop: float | None = None,
    bed_start: float | None = None,
    bed_gain: float | None = None,
) -> tuple[bool, list[str]]:
    """Whether the export holds one music bed, and one line of evidence per window.

    With `expect_bgm`, the library bed must also be heard: an export the viewer was told to put
    the BGM under, whose gaps are as silent as its source's, lost its BGM instead of mixing it.
    With `loop`, the bed must wrap by that length and no other: the length the export's own
    `.bgm.json` records for the loop it was mixed with. With `bed_start` too, the bed's place
    comes from the export's clock, so a library that repeats itself inside its loop measures the
    place the export plays instead of another copy of it.
    """
    window = int(WINDOW_SECONDS * RATE)
    hop = int(HOP_SECONDS * RATE)
    lines: list[str] = []
    fits: list[tuple[float, float]] = []
    # Where in the library the bed sits, per window: the bed carrying on moves forward with the
    # export's clock, and a bed that starts over jumps back to a place the export never repeated.
    positions: list[tuple[float, float, float]] = []
    starts = list(range(0, max(0, len(export) - window), hop))
    if len(export) >= window and starts[-1:] != [len(export) - window]:
        starts.append(len(export) - window)
    # With the bed's place recorded the library is taken from the export's own clock instead of
    # searched for, so a bed mixed at the configured level is measured rather than lost under the
    # fixed AUDIBLE scale: an automatic -18 dB bed sits at about 0.02 of its track (user,
    # 2026-11-28).
    placed = bed_start is not None and loop is not None
    for start in starts:
        if not speech_free(start / RATE, (start + window) / RATE, cues):
            continue
        probe = export[start : start + window]
        if float(np.sqrt(np.mean(probe**2))) < 1e-3:
            continue
        source_lag, source_match, _ = best_lag(probe, source)
        library_lag, _, _ = best_lag(probe, library)
        aligned_source = source[source_lag : source_lag + window]
        aligned_library = library[library_lag : library_lag + window]
        if len(aligned_source) < window or len(aligned_library) < window:
            continue
        a, b = fit(probe, aligned_source, aligned_library)
        fits.append((a, b))
        # The bed alone is what carries on: the voice is subtracted first, and only where it
        # was found, so another movie's footage measures no position rather than a wrong one.
        bed, bed_match = (None, 0.0)
        if abs(source_match) >= FOUND:
            lag, match, rival = best_lag(probe - a * aligned_source, library)
            # A span straddling the loop's seam is explained by two places alike: it is skipped
            # rather than measured at whichever of them won by a hair.
            if abs(match) >= MATCHED and abs(match) - rival >= UNAMBIGUOUS:
                bed, bed_match = lag, match
        if bed is not None:
            positions.append((start / RATE, bed / RATE, bed_match))
        lines.append(
            f"t={start / RATE:7.2f}s source={a:+.3f} library={b:+.3f}"
            f" source_at={source_lag / RATE:.2f}s"
            + (f" bed_at={bed / RATE:.2f}s match={bed_match:+.2f}" if bed is not None else "")
        )
    if not fits and not placed:
        if expect_bgm:
            # An export told to carry the BGM, with nothing measured, is not evidence of a bed.
            return False, ["no window to judge the BGM the export was told to mix"]
        return True, ["no speech-free window to judge"]
    doubled = [index for index, (a, b) in enumerate(fits) if a > PRESENT and b > AUDIBLE]
    heard = [index for index, (_, b) in enumerate(fits) if abs(b) > AUDIBLE]
    lines.append(
        f"windows={len(fits)} doubled={len(doubled)}"
        + (f" at {[lines[index].split()[0] for index in doubled]}" if doubled else "")
        + f" bgm={len(heard)}/{len(fits)}"
    )
    if doubled:
        return False, lines
    # Where the bed sits in its loop is judged over the whole export when the loop is recorded:
    # a bed mixed 30 dB under a four-hour movie's voice is too quiet to place window by window.
    if bed_start is not None and loop is not None:
        off = misplaced(export, library, bed_start, loop)
        if off:
            return False, lines + [off]
        # One bed, one level: the whole export projected onto the loop where its clock puts it is
        # the bed's own level, because the voice is not the bed and averages out of the
        # projection (user, 2026-11-28).
        scale = bed_scale(export, library, bed_start, loop)
        if expect_bgm:
            if scale is None:
                return False, lines + ["no window to judge the BGM the export was told to mix"]
            if bed_gain:
                if not 0.5 * bed_gain <= abs(scale) <= 2 * bed_gain:
                    return False, lines + [
                        f"the bed is mixed at {abs(scale):.3f} of the track, not the"
                        f" {bed_gain:.3f} it was configured with"
                    ]
            elif abs(scale) < SCALE_FLOOR:
                lines.append("no library BGM heard under the export")
                return False, lines
        if scale is not None:
            lines.append(f"bed={abs(scale):.3f} of the track")
        return True, lines
    restarted = restarts(export, positions, window, loop)
    if restarted:
        return False, lines + restarted
    if expect_bgm and not heard:
        lines.append("no library BGM heard under the export")
        return False, lines
    return True, lines


def bed_scale(
    export: NDArray[np.float32],
    library: NDArray[np.float32],
    start: float,
    length: float,
) -> float | None:
    """How much of the library at the recorded place the whole export carries.

    The bed is one signal under the export and the voice is not it: projecting the export onto
    the loop at the offset its clock gives measures the bed's level without needing the voice's
    own alignment, which a window under speech cannot give (user, 2026-11-28).
    """
    first = int(round(start * RATE))
    size = int(round(length * RATE))
    if size <= 0 or first < 0 or first + size > len(library) or len(export) < size:
        return None
    clock = np.resize(library[first : first + size].astype(np.float64), len(export))
    return float(np.dot(export, clock) / np.dot(clock, clock))


def misplaced(
    export: NDArray[np.float32],
    library: NDArray[np.float32],
    start: float,
    length: float,
) -> str | None:
    """Where in its loop the export's bed is mixed, against where its clock puts it.

    A join mixes one folded loop under the whole export: at time ``t`` the bed is the library
    at ``start + t mod length``. Projecting the whole export onto that loop at every offset
    finds the one offset it was mixed at, so a bed a piece starts over at is a bed no single
    offset explains — or one the export's clock does not give (user, 2026-11-21).
    """
    first = int(round(start * RATE))
    size = int(round(length * RATE))
    if size <= 0 or first < 0 or first + size > len(library) or len(export) < size:
        return None
    clock = np.resize(library[first : first + size].astype(np.float64), len(export))
    best_offset, best = 0.0, 0.0
    for step in range(0, size, int(round(OFFSET_STEP * RATE))):
        bed = np.roll(clock, -step)
        scale = float(np.dot(export, bed) / np.dot(bed, bed))
        if abs(scale) > abs(best):
            best_offset, best = step / RATE, scale
    # A bed too quiet to place, or one heard at another offset than the loop's own copies.
    if abs(best) < AUDIBLE / 4:
        return None
    if min(best_offset, length - best_offset) <= CONTINUES:
        return None
    return (
        f"the bed is mixed {best_offset:.2f}s into its {length:.2f}s loop, not where the"
        " export's clock puts it: it started over instead of carrying on"
    )


def restarts(
    export: NDArray[np.float32],
    positions: list[tuple[float, float, float]],
    window: int,
    loop: float | None = None,
) -> list[str]:
    """Where the bed starts a different loop, instead of carrying on as the export advances.

    A bed mixed under the whole export moves through its loop with the export's clock and wraps
    by that one loop's length. The export must then sound the same a loop earlier; a piece that
    begins its own loop from the start sounds like nothing the export played before, which is
    the restart heard at a piece switch.

    The loop the export records is the length to hold the bed to. Without one, the length is
    taken from the jump itself and the export must sound the same a loop earlier.
    """
    judged = [(at, place) for at, place, match in positions if abs(match) >= MATCHED]
    lengths: set[float] = set()
    for (before, here), (after, there) in zip(judged, judged[1:], strict=False):
        elapsed = after - before
        moved = there - here
        if loop is not None:
            # Where the bed should be, the export's clock having moved on by `elapsed`.
            expected = elapsed % loop
            if min(abs(moved - expected), abs(moved - (expected - loop))) <= CONTINUES:
                continue
            return [
                f"t={after:7.2f}s the bed moved {moved:+.2f}s, not the {expected:+.2f}s its"
                f" {loop:.2f}s loop gives: it started over instead of carrying on"
            ]
        if abs(moved - elapsed) <= CONTINUES:
            continue
        if moved > elapsed:
            return [f"t={after:7.2f}s the bed jumped forward {moved - elapsed:+.2f}s"]
        length = elapsed - moved
        earlier = int(round((after - length) * RATE))
        now = int(round(after * RATE))
        if earlier < 0 or now + window > len(export):
            return [f"t={after:7.2f}s the bed went back {length:.2f}s with no loop to repeat"]
        repeat = _cosine(export[earlier : earlier + window], export[now : now + window])
        if abs(repeat) < REPEATS:
            return [
                f"t={after:7.2f}s the bed started over {length:.2f}s back, where the export"
                f" sounds nothing like it ({repeat:+.2f})"
            ]
        lengths.add(round(length, 2))
    if len(lengths) > 1:
        return [f"the bed wraps by {sorted(lengths)} s: more than one loop"]
    return []


def cues_of(export: Path) -> list[tuple[float, float]]:
    """The export's own subtitle cues, as the spans speech occupies."""
    subtitle = export.with_suffix(".srt")
    if not subtitle.is_file():
        return []
    spans: list[tuple[float, float]] = []
    for line in subtitle.read_text(encoding="utf-8", errors="replace").splitlines():
        if "-->" not in line:
            continue
        left, right = line.split("-->")
        spans.append((_seconds(left.strip()), _seconds(right.strip())))
    return spans


def _seconds(stamp: str) -> float:
    parts = stamp.replace(",", ".").split(":")
    if len(parts) != 3:
        return 0.0
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])


def music_of(export: Path) -> Path | None:
    """The library track the app recorded beside the export, when it recorded one."""
    file = _mark(export).get("file")
    if not isinstance(file, str) or not file:
        return None
    path = Path(file)
    # A mark naming the track alone means the library's own file, beside the export.
    return path if path.is_absolute() else export.parent / path


def loop_of(export: Path) -> float | None:
    """The loop the app recorded for the export's bed, in seconds: one length for the whole join."""
    loop = _mark(export).get("loop")
    if not isinstance(loop, dict):
        return None
    length = loop.get("length")
    return float(length) if isinstance(length, (int, float)) and length > 0 else None


def bed_start_of(export: Path) -> float | None:
    """Where in the library track the recorded loop begins, in seconds."""
    loop = _mark(export).get("loop")
    if not isinstance(loop, dict):
        return None
    start = loop.get("start")
    return float(start) if isinstance(start, (int, float)) and start >= 0 else None


def bed_gain_of(export: Path) -> float | None:
    """The bed's gain the app recorded for the export, as the level the export was mixed at."""
    gain = _mark(export).get("gain")
    return float(gain) if isinstance(gain, (int, float)) and gain > 0 else None


def _mark(export: Path) -> dict[str, object]:
    mark = export.with_suffix(".bgm.json")
    if not mark.is_file():
        return {}
    loaded = json.loads(mark.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument(
        "source", type=Path, nargs="?", help="the movie the export's footage came from"
    )
    parser.add_argument(
        "--library", type=Path, help="the library BGM; default: the export's .bgm.json"
    )
    parser.add_argument("--scratch", type=Path, required=True, help="where to write the WAVs")
    parser.add_argument(
        "--expect-bgm",
        action="store_true",
        help="fail when the library bed is not heard in the export",
    )
    arguments = parser.parse_args(argv)
    arguments.scratch.mkdir(parents=True, exist_ok=True)
    if arguments.source is None:
        parser.error("a source movie is required to judge an export")
    # The rule the viewer's own playback makes: a movie whose audio already carries music is
    # exported with that music, so a library track mixed under it is a second bed however quietly
    # it sits (a -30 dB bed is far below what a fitted scale can resolve).
    recorded = music_of(arguments.export)
    if recorded is not None and arguments.source.with_suffix(".bgm.json").is_file():
        print(
            f"bgm-check FAIL {arguments.export.name}: {recorded.name} mixed under"
            f" {arguments.source.name}, which holds its own music bed"
        )
        return 1
    library = arguments.library or recorded
    if library is None:
        print(f"bgm-check PASS {arguments.export.name}: no library BGM recorded")
        return 0
    export = extract(arguments.export, arguments.scratch / "export.wav")
    source = extract(arguments.source, arguments.scratch / "source.wav")
    track = extract(library, arguments.scratch / "library.wav")
    one_bed, lines = judge(
        export,
        source,
        track,
        cues_of(arguments.export),
        expect_bgm=arguments.expect_bgm,
        loop=loop_of(arguments.export),
        bed_start=bed_start_of(arguments.export),
        bed_gain=bed_gain_of(arguments.export),
    )
    for line in lines:
        print(line)
    print(
        f"bgm-check {'PASS' if one_bed else 'FAIL'} {arguments.export.name} library={library.name}"
    )
    return 0 if one_bed else 1


if __name__ == "__main__":
    sys.exit(main())
