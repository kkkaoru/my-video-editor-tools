"""Before, after and the song over a passage.

``python -m replay.cover_compare BEFORE_RENDER_DIR --config AFTER.json --span START STOP``

Fixing a passage must not move the rest of the song, so this prints every change in the tuning plan
first. Then it reads pitch from the harmonics, since YIN misreads single frames, and the 1.5-3.5 kHz
level, since a vowel running into a voiced consonant shows in that band and not in the total level.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, Floats, read_mono
from replay.cover_config import load_cover_config
from replay.cover_pitch import HOP, RATE, YIN_MIN_HZ, YIN_WINDOW, to_midi, yin
from replay.cover_verify import FRAMES_PER_SECOND, read_plan
from replay.recordings import is_record

Span = tuple[float, float]

MOVED_SECONDS = 0.005
CHANGED_SEMITONES = 0.1
ROW_SECONDS = 0.02
PITCH_WINDOW_SECONDS = 0.05
LEVEL_WINDOW_SECONDS = 0.03
FFT_SIZE = 1 << 16
HARMONICS = (1, 2, 3)
HARMONIC_REACH = (0.87, 1.15)
CONSONANT_BAND_HZ = (1500.0, 3500.0)
SILENCE_POWER = 1e-12
YIN_BLOCK = YIN_WINDOW + RATE // YIN_MIN_HZ + HOP


@dataclass(frozen=True)
class Plan:
    notes: frozenset[tuple[int, int]]
    out: Floats
    curve: Floats
    slope: float
    intercept: float


def read_compare_plan(path: Path) -> Plan:
    """The fields of a tuning plan that a comparison reads."""
    notes, _, out = read_plan(path)
    plan = json.loads(path.read_text(encoding="utf-8"))
    curve = plan.get("curve") if is_record(plan) else None
    slope = plan.get("sl") if is_record(plan) else None
    intercept = plan.get("ic") if is_record(plan) else None
    if (
        not isinstance(curve, list)
        or not isinstance(slope, float)
        or not isinstance(intercept, float)
    ):
        raise ReplayError("Tuning plan must have curve, sl and ic")
    return Plan(
        notes=frozenset((int(note["a"]), int(note["b"])) for note in notes),
        out=out,
        curve=np.array(curve, dtype=np.float64),
        slope=slope,
        intercept=intercept,
    )


def changed_runs(changed: NDArray[np.bool_]) -> list[tuple[int, int]]:
    """Start and stop index of each run of true values."""
    edges = np.flatnonzero(np.diff(np.r_[0, changed.astype(int), 0]))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def plan_changes(before: Plan, after: Plan) -> list[str]:
    """Every difference between two plans, in source seconds."""
    if len(before.out) != len(after.out) or len(before.curve) != len(after.curve):
        raise ReplayError("The plans must come from the same source")
    moved = abs(after.out - before.out)
    shift = abs(after.curve - before.curve)
    return [
        *(
            f"timing {a / FRAMES_PER_SECOND:.2f}-{b / FRAMES_PER_SECOND:.2f} s "
            f"moved up to {moved[a:b].max():.3f} s"
            for a, b in changed_runs(moved > MOVED_SECONDS)
        ),
        *(
            f"shift {a / FRAMES_PER_SECOND:.2f}-{b / FRAMES_PER_SECOND:.2f} s "
            f"changed up to {shift[a:b].max():.2f} st"
            for a, b in changed_runs(shift > CHANGED_SEMITONES)
        ),
        f"notes only before {sorted(before.notes - after.notes)}",
        f"notes only after {sorted(after.notes - before.notes)}",
    ]


def _window(samples: Floats, *, time: float, seconds: float) -> Floats:
    """Samples centred on a time, which must lie inside the audio."""
    start = max(int((time - seconds / 2) * SAMPLE_RATE), 0)
    window = samples[start : int((time + seconds / 2) * SAMPLE_RATE)]
    if window.size < 2:
        raise ReplayError(f"{time:.2f} s is outside the audio")
    return window


def harmonic_pitch(samples: Floats, *, time: float, base: float) -> float:
    """MIDI pitch near ``base``: the median of what the first harmonics say."""
    window = _window(samples, time=time, seconds=PITCH_WINDOW_SECONDS)
    spectrum = np.abs(np.fft.rfft(window * np.hanning(window.size), n=FFT_SIZE))
    bins = np.fft.rfftfreq(FFT_SIZE, 1 / SAMPLE_RATE)
    fundamental = 440.0 * 2 ** ((base - 69) / 12)
    readings = []
    for harmonic in HARMONICS:
        center = fundamental * harmonic
        inside = (bins > center * HARMONIC_REACH[0]) & (bins < center * HARMONIC_REACH[1])
        peak = float(bins[inside][np.argmax(spectrum[inside])])
        readings.append(69 + 12 * np.log2(peak / harmonic / 440))
    return float(np.median(readings))


def level_db(samples: Floats, *, time: float) -> float:
    """Level of the whole signal around a time."""
    window = _window(samples, time=time, seconds=LEVEL_WINDOW_SECONDS)
    return float(10 * np.log10(np.mean(window**2) + SILENCE_POWER))


def consonant_band_db(samples: Floats, *, time: float) -> float:
    """Level of the band that drops when a vowel closes into a voiced consonant."""
    window = _window(samples, time=time, seconds=LEVEL_WINDOW_SECONDS)
    spectrum = np.abs(np.fft.rfft(window * np.hanning(window.size))) ** 2
    bins = np.fft.rfftfreq(window.size, 1 / SAMPLE_RATE)
    inside = (bins > CONSONANT_BAND_HZ[0]) & (bins < CONSONANT_BAND_HZ[1])
    return float(10 * np.log10(spectrum[inside].sum() / window.size**2 + SILENCE_POWER))


def passage_base(lead: Floats, *, span: Span) -> float:
    """Typical pitch of a passage, around which the harmonics are searched."""
    # A YIN frame reads past its own time, so the audio runs on after the last frame of the span.
    passage = lead[int(span[0] * RATE) : int(span[1] * RATE) + YIN_BLOCK]
    if passage.size < YIN_BLOCK:
        raise ReplayError(f"{span[0]:.2f}-{span[1]:.2f} s is outside the audio")
    pitch = to_midi(yin(passage))
    if np.isnan(pitch).all():
        raise ReplayError(f"No voice in {span[0]:.2f}-{span[1]:.2f} s")
    return float(np.nanmedian(pitch))


def source_time(plan: Plan, *, time: float) -> float:
    """Source second that lands closest to a lead second; the map steps back at phrase cuts."""
    return float(np.argmin(abs(plan.out - time))) / FRAMES_PER_SECOND


def passage_rows(
    *, before: Floats, after: Floats, song: Floats, plan: Plan, span: Span, base: float
) -> list[str]:
    """One line per time: its source second, then before, after and the song's readings."""
    rows = []
    for time in np.arange(span[0], span[1], ROW_SECONDS):
        song_time = plan.intercept + plan.slope * time
        tracks = ((before, time), (after, time), (song, song_time))
        pitches = " ".join(f"{harmonic_pitch(s, time=t, base=base):6.2f}" for s, t in tracks)
        levels = " ".join(f"{level_db(s, time=t):6.1f}" for s, t in tracks)
        bands = " ".join(f"{consonant_band_db(s, time=t):6.1f}" for s, t in tracks)
        rows.append(
            f"{time:5.2f} {source_time(plan, time=time):6.2f} | {pitches} | {levels} | {bands}"
        )
    return rows


def compare(before_dir: Path, *, config_path: Path, spans: Sequence[Span]) -> None:
    """Print what changed between two versions and how a passage sits against the song."""
    config = load_cover_config(config_path)
    after_dir = config.paths.render_dir
    after_plan = read_compare_plan(after_dir / "plan.json")
    print("\n".join(plan_changes(read_compare_plan(before_dir / "plan.json"), after_plan)))
    before = read_mono(before_dir / "lead.wav", SAMPLE_RATE)
    after = read_mono(after_dir / "lead.wav", SAMPLE_RATE)
    tracked = read_mono(after_dir / "lead.wav", RATE)
    song = read_mono(config.paths.guide_stem, SAMPLE_RATE)
    print(
        "lead source | pitch before after song | level before after song | band before after song"
    )
    for span in spans:
        print(f"== {span[0]:.2f}-{span[1]:.2f}")
        base = passage_base(tracked, span=span)
        rows = passage_rows(
            before=before, after=after, song=song, plan=after_plan, span=span, base=base
        )
        print("\n".join(rows))


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path, help="render folder of the version to compare against")
    parser.add_argument("--config", required=True, type=Path, help="config of the new version")
    parser.add_argument(
        "--span",
        action="append",
        default=[],
        nargs=2,
        type=float,
        metavar=("START", "STOP"),
        help="lead seconds of a passage to print; repeatable",
    )
    options = parser.parse_args(arguments)
    try:
        compare(
            options.before,
            config_path=options.config,
            spans=[(start, stop) for start, stop in options.span],
        )
    except ReplayError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
