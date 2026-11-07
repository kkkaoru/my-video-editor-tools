"""Measures the finished lead against the tuning plan and the guide on the same clock."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from replay.core import ReplayError
from replay.cover_audio import Floats, read_mono
from replay.cover_config import CoverConfig
from replay.cover_pitch import RATE, log_mel_features, to_midi, unit_columns, yin
from replay.recordings import is_record

FRAMES_PER_SECOND = 100
IN_TUNE_SEMITONES = 0.25
UNVOICED_LIMIT = 0.5
LAG_WINDOW_FRAMES = 50
LAG_STEP_FRAMES = 100
LAG_SEARCH_FRAMES = 30
MILLISECONDS_PER_FRAME = 10
NOTE_FIELDS = ("a", "b", "c", "t")


def note_errors(
    notes: list[dict[str, float]], *, midi: Floats, times: Floats, tune: float
) -> Floats:
    """Distance of each voiced note from its target, at the note's moved position."""
    errors = []
    for note in notes:
        low = int(times[int(note["a"])] * FRAMES_PER_SECOND)
        high = int(times[int(note["b"])] * FRAMES_PER_SECOND)
        span = midi[low : high + 1]
        if np.isnan(span).mean() <= UNVOICED_LIMIT:
            errors.append(float(np.nanmedian(span)) - (note["t"] + tune))
    return np.array(errors)


def _best_lag(first: Floats, second: Floats, *, center: int) -> int:
    """Frame lag of the most similar ``second`` window around ``center``."""
    window = first[:, center - LAG_WINDOW_FRAMES : center + LAG_WINDOW_FRAMES]
    limit = second.shape[1]
    scores = [
        float(np.sum(window * second[:, low : low + 2 * LAG_WINDOW_FRAMES]))
        if (low := center - LAG_WINDOW_FRAMES + lag) >= 0 and low + 2 * LAG_WINDOW_FRAMES <= limit
        else -1.0
        for lag in range(-LAG_SEARCH_FRAMES, LAG_SEARCH_FRAMES + 1)
    ]
    return int(np.argmax(scores)) - LAG_SEARCH_FRAMES


def window_lags(lead: Floats, guide: Floats) -> list[int]:
    """Lag in milliseconds of each one-second window of the lead against the guide."""
    lead_bands, _ = log_mel_features(lead)
    guide_bands, _ = log_mel_features(guide)
    count = min(lead_bands.shape[1], guide_bands.shape[1])
    first = unit_columns(lead_bands[:, :count])
    second = unit_columns(guide_bands[:, :count])
    centers = range(LAG_WINDOW_FRAMES, count - LAG_WINDOW_FRAMES, LAG_STEP_FRAMES)
    return [_best_lag(first, second, center=center) * MILLISECONDS_PER_FRAME for center in centers]


def _plan_note(item: object) -> dict[str, float]:
    """The numeric fields of one planned note."""
    if not is_record(item):
        raise ReplayError("Tuning plan note must be an object")
    fields = {}
    for key in NOTE_FIELDS:
        value = item.get(key)
        if not isinstance(value, int | float):
            raise ReplayError(f"Tuning plan note must have {key}")
        fields[key] = float(value)
    return fields


def read_plan(path: Path) -> tuple[list[dict[str, float]], float, Floats]:
    """Notes, tuning offset and moved frame times of the tuning plan."""
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReplayError(f"Run the tune stage first: {path}") from error
    notes = plan.get("notes") if is_record(plan) else None
    tune = plan.get("tune") if is_record(plan) else None
    times = plan.get("out") if is_record(plan) else None
    if not isinstance(notes, list) or not isinstance(tune, float) or not isinstance(times, list):
        raise ReplayError("Tuning plan must have notes, tune and out")
    return [_plan_note(item) for item in notes], tune, np.array(times, dtype=np.float64)


def verify(config: CoverConfig) -> None:
    """Print pitch error before and after, and the residual timing against the guide."""
    render = config.paths.render_dir
    notes, tune, times = read_plan(render / "plan.json")
    before = np.array([note["c"] - (note["t"] + tune) for note in notes])
    within = 100 * (abs(before) < IN_TUNE_SEMITONES).mean()
    print(f"before: mean abs {abs(before).mean():.3f}, within 25c {within:.0f}%")
    lead = read_mono(render / "lead.wav", RATE)
    errors = note_errors(notes, midi=to_midi(yin(lead)), times=times, tune=tune)
    if errors.size == 0:
        raise ReplayError("The lead has no voiced note")
    print(
        f"lead: median {np.median(errors):+.3f}, mean abs {abs(errors).mean():.3f}, "
        f"within 25c {100 * (abs(errors) < IN_TUNE_SEMITONES).mean():.0f}%, n={len(errors)}"
    )
    lags = window_lags(lead, read_mono(render / "guide-sec.wav", RATE))
    print("one second window lag ms", lags)
    print(f"median abs lag {np.median(np.abs(lags)):.0f} ms")
