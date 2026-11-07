"""Pitch tracking and time alignment features of a sung voice at 10 ms frames."""

from __future__ import annotations

import importlib
import wave
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.cover_audio import Floats

RATE = 16000
HOP = 160
YIN_MIN_HZ = 120
YIN_MAX_HZ = 1100
YIN_WINDOW = 800
YIN_SILENCE = 1e-5
YIN_THRESHOLD = 0.2
YIN_UNVOICED = 0.3
FEATURE_WINDOW = 1024
MEL_BANDS = 40
MEL_LOW_HZ = 100
MEL_HIGH_HZ = 7500
PITCH_CLASSES = 12
CHROMA_WEIGHT = 6
DTW_INFINITY = 1e9
DTW_STEP_PENALTY = 0.3
EPSILON = 1e-9
MOVE_DIAGONAL = 0
MOVE_UP = 1
MOVE_LEFT = 2


@dataclass(frozen=True, kw_only=True)
class VoiceFeatures:
    """Frame-aligned features of one voice."""

    midi: Floats
    bands: Floats
    energy: Floats


def read_wav_section(path: Path, *, start: float = 0.0, seconds: float | None = None) -> Floats:
    """A 16-bit PCM WAV section as mono samples at the analysis rate."""
    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            source_rate = handle.getframerate()
            width = handle.getsampwidth()
            handle.setpos(int(start * source_rate))
            count = (
                handle.getnframes() - int(start * source_rate)
                if seconds is None
                else int(seconds * source_rate)
            )
            raw = handle.readframes(count)
    except (wave.Error, OSError) as error:
        raise ReplayError(f"Cannot read WAV input: {path}") from error
    if width != 2:
        raise ReplayError(f"Stem must be 16-bit PCM: {path}")
    samples = np.frombuffer(raw, dtype=np.int16).reshape(-1, channels).mean(1) / 32768
    # SciPy is optional in the locked environment and only this resampling needs it.
    signal = importlib.import_module("scipy.signal")
    return np.asarray(signal.resample_poly(samples, RATE, source_rate), dtype=np.float64)


def _yin_frame(block: Floats, *, shortest: int, longest: int) -> tuple[float, float]:
    """Frequency and confidence-cost of one block (0 Hz, cost 1 when silent)."""
    head = block[:YIN_WINDOW]
    head_energy = np.sum(head**2)
    if head_energy < YIN_SILENCE:
        return 0.0, 1.0
    size = 2 * len(block)
    product = np.fft.rfft(block, size) * np.fft.rfft(head[::-1], size)
    correlation = np.fft.irfft(product)[YIN_WINDOW - 1 : YIN_WINDOW - 1 + longest + 1]
    running = np.concatenate(([0], np.cumsum(block**2)))
    lagged = running[YIN_WINDOW : YIN_WINDOW + longest + 1] - running[: longest + 1]
    difference = head_energy + lagged - 2 * correlation
    difference[0] = 0
    tail = difference[1:] * np.arange(1, longest + 1) / np.maximum(np.cumsum(difference[1:]), 1e-12)
    normalized = np.concatenate(([1], tail))
    candidates = np.where(normalized[shortest:longest] < YIN_THRESHOLD)[0]
    if len(candidates) == 0:
        lag = int(np.argmin(normalized[shortest:longest])) + shortest
    else:
        lag = int(candidates[0]) + shortest
        while lag + 1 < longest and normalized[lag + 1] < normalized[lag]:
            lag += 1
    before, center, after = normalized[lag - 1], normalized[lag], normalized[lag + 1]
    bend = before - 2 * center + after
    refined = lag + (0.5 * (before - after) / bend if abs(bend) > EPSILON else 0)
    return float(RATE / refined), float(center)


def yin(samples: Floats) -> Floats:
    """YIN fundamental frequency per frame; 0 where unvoiced."""
    shortest = int(RATE / YIN_MAX_HZ)
    longest = int(RATE / YIN_MIN_HZ)
    count = (len(samples) - YIN_WINDOW - longest) // HOP
    frequency = np.zeros(count)
    cost = np.ones(count)
    for index in range(count):
        block = samples[index * HOP : index * HOP + YIN_WINDOW + longest]
        frequency[index], cost[index] = _yin_frame(block, shortest=shortest, longest=longest)
    frequency[cost > YIN_UNVOICED] = 0
    return frequency


def to_midi(frequency: Floats) -> Floats:
    """MIDI note numbers; NaN where unvoiced."""
    notes = np.full_like(frequency, np.nan)
    voiced = frequency > 0
    notes[voiced] = 69 + 12 * np.log2(frequency[voiced] / 440)
    return notes


def log_mel_features(samples: Floats) -> tuple[Floats, Floats]:
    """Mean-removed log mel bands and log energy per frame."""
    window = np.hanning(FEATURE_WINDOW + 1)[:-1]
    starts = range(0, len(samples) - FEATURE_WINDOW + 1, HOP)
    frames = np.array([samples[s : s + FEATURE_WINDOW] * window for s in starts])
    power = (np.abs(np.fft.rfft(frames, axis=1) / window.sum()) ** 2).T
    bins = np.linspace(0, RATE / 2, power.shape[0])
    edges = np.linspace(_mel(MEL_LOW_HZ), _mel(MEL_HIGH_HZ), MEL_BANDS + 2)
    hertz = 700 * (10 ** (edges / 2595) - 1)
    bands = np.stack(
        [power[(bins >= hertz[i]) & (bins < hertz[i + 2])].sum(0) for i in range(MEL_BANDS)]
    )
    logs = np.log(bands + EPSILON)
    return logs - logs.mean(0, keepdims=True), np.log(power.sum(0) + EPSILON)


def _mel(hertz: float) -> float:
    return float(2595 * np.log10(1 + hertz / 700))


def voice_features(samples: Floats) -> VoiceFeatures:
    """Pitch and spectral features trimmed to the same frame count."""
    frequency = yin(samples)
    bands, energy = log_mel_features(samples)
    count = min(bands.shape[1], len(frequency))
    return VoiceFeatures(
        midi=to_midi(frequency)[:count],
        bands=bands[:, :count],
        energy=energy[:count],
    )


def chroma(notes: Floats) -> Floats:
    """One-hot pitch class per voiced frame."""
    classes = np.zeros((PITCH_CLASSES, len(notes)))
    voiced = ~np.isnan(notes)
    classes[np.round(notes[voiced]).astype(int) % PITCH_CLASSES, np.where(voiced)[0]] = 1
    return classes


def stacked_features(voice: VoiceFeatures, *, shift: int = 0) -> Floats:
    """Spectral bands with chroma, which holds note identity against timbre differences."""
    return np.vstack([voice.bands, CHROMA_WEIGHT * np.roll(chroma(voice.midi), shift, axis=0)])


def unit_columns(features: Floats) -> Floats:
    return features / np.maximum(np.linalg.norm(features, axis=0), EPSILON)


def _next_row(
    costs: list[float], *, low: int, previous: list[float]
) -> tuple[list[float], list[int]]:
    """One DTW row inside its band; ties prefer diagonal, then up, then left."""
    row = [DTW_INFINITY] * len(previous)
    moves = [MOVE_DIAGONAL] * len(previous)
    for column, cost in enumerate(costs, low):
        best = previous[column - 1] if column else DTW_INFINITY
        move = MOVE_DIAGONAL
        up = previous[column] + DTW_STEP_PENALTY
        if up < best:
            best, move = up, MOVE_UP
        left = row[column - 1] + DTW_STEP_PENALTY if column else DTW_INFINITY
        if left < best:
            best, move = left, MOVE_LEFT
        row[column] = best + cost
        moves[column] = move
    return row, moves


def _first_row(
    costs: list[float], *, low: int, width: int, free_start: bool
) -> tuple[list[float], list[int]]:
    """The first DTW row: free to start anywhere in its band, or anchored at the first column."""
    row = [DTW_INFINITY] * width
    if free_start:
        row[low : low + len(costs)] = costs
        return row, [MOVE_DIAGONAL] * width
    if low:
        raise ReplayError("Anchored alignment band must include the first guide frame")
    row[: len(costs)] = accumulate(costs, lambda total, cost: total + DTW_STEP_PENALTY + cost)
    return row, [MOVE_LEFT] * width


def _trace_back(moves: NDArray[np.int8], *, end: int, free_start: bool) -> NDArray[np.int64]:
    """Walk the stored moves back to the first row (and first column when anchored)."""
    row, column = moves.shape[0] - 1, end
    path = [(row, column)]
    while row > 0 or (column > 0 and not free_start):
        move = moves[row, column]
        row -= int(move != MOVE_LEFT)
        column -= int(move != MOVE_UP)
        if row < 0 or column < 0:
            break
        path.append((row, column))
    return np.array(path[::-1])


def dtw_path(
    first: Floats,
    second: Floats,
    *,
    centers: NDArray[np.float64],
    band: int,
    free_start: bool,
) -> NDArray[np.int64]:
    """Monotonic frame path through cosine costs, searched around ``centers`` for each frame."""
    a, b = unit_columns(first), unit_columns(second)
    width = b.shape[1]
    moves = np.zeros((a.shape[1], width), dtype=np.int8)
    row: list[float] = []
    for index, center in enumerate(centers):
        low, high = max(0, int(center - band)), min(width, int(center + band))
        costs = (1 - (a[:, index] @ b[:, low:high])).tolist()
        if index == 0:
            row, choices = _first_row(costs, low=low, width=width, free_start=free_start)
        else:
            row, choices = _next_row(costs, low=low, previous=row)
        moves[index] = choices
    end = int(np.argmin(row))
    return _trace_back(moves, end=end, free_start=free_start)
