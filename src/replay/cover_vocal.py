"""Offline repair of a mono vocal: room reduction (WPE), hot-band cut and a level rider."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, Floats
from replay.cover_config import DereverbSettings

Bools = NDArray[np.bool_]

WPE_ITERATIONS = 3
WPE_ACTIVITY_SPAN = 3
FIX_WINDOW = 2048
FIX_HOP = 256
TAME_MID = (300, 1400)
TAME_RANGE = (1400.0, 7000.0)
TAME_BANDS_PER_OCTAVE = 3
TAME_LIMIT_DB = -4.0
TAME_MAX_CUT_DB = 6.0
TAME_FIXED_MAX_DB = 2.5
# Below this a high voice's harmonics are further apart than a band, so a band's median follows the
# notes sung rather than the voice.
TAME_FIXED_FROM_HZ = 3000.0
TAME_NEIGHBOUR_BANDS = 7
TAME_LOUD_RANGE_DB = 45
TAME_LOUD_PERCENTILE = 60
TAME_SMOOTH_SECONDS = 0.04
SPOKEN_FRAMES_PER_SAMPLE = 100 / SAMPLE_RATE
RIDE_RATIO = 1.5
RIDE_MARGIN_DB = 8.0
RIDE_MAX_DB = 3.0
RIDE_RANGE_DB = 25
RIDE_ENVELOPE_SECONDS = 0.02
RIDE_HOLD_SECONDS = 0.008
RIDE_SMOOTH_SECONDS = 0.012
FLOOR = 1e-12
BREAK_WINDOW = 2048
BREAK_HOP = 441
BREAK_HARMONICS = 6
BREAK_PEAK_WIDTH = 0.06
BREAK_MIN_PEAK_HZ = 12
BREAK_BRIDGE_FRAMES = 15
BREAK_LEVEL_GATE_DB = -40.0
BREAK_RATIO_ON_DB = -12.0
BREAK_RATIO_FULL_DB = -7.0
BREAK_NO_RATIO_DB = -99.0
BREAK_MIN_FRAMES = 3
BREAK_DOUBLE_REPEAT = 0.5
BREAK_DOUBLE_GAIN = 0.05
BREAK_MAX_F0_HZ = 700.0
BREAK_SMOOTH_FRAMES = 3
ROOM_BAND = (200.0, 1200.0)
ROOM_FILTER_ORDER = 4
ROOM_BELOW_VOICE_DB = 10.0
ROOM_RATIO = 2.0
ROOM_MAX_CUT_DB = 6.0
ROOM_FRAME_SECONDS = 0.005
ROOM_HOLD_SECONDS = 0.03
ROOM_LOOKAHEAD_FRAMES = 2
ROOM_RELEASE_SECONDS = 0.12
ROOM_VOICE_PERCENTILE = 99
ROOM_VOICE_RANGE_DB = 20
ROOM_LEVEL_FLOOR = 1e-14


@dataclass(frozen=True, kw_only=True)
class VocalFix:
    samples: Floats
    band_max_cut_db: float
    ride_threshold_db: float
    ride_max_db: float


def _frames(
    samples: Floats, *, window: int, hop: int
) -> tuple[NDArray[np.complex128], Floats, int]:
    """Windowed spectra of the zero-padded signal, the window and the padded length."""
    shape = np.hanning(window)
    padded = np.concatenate((np.zeros(window), samples, np.zeros(window)))
    spectra = [
        np.fft.rfft(padded[i : i + window] * shape) for i in range(0, len(padded) - window, hop)
    ]
    return np.array(spectra), shape, len(padded)


def _overlap_add(
    spectra: NDArray[np.complex128], *, shape: Floats, hop: int, padded: int, length: int
) -> Floats:
    window = len(shape)
    output = np.zeros(padded)
    norm = np.zeros(padded)
    for index, spectrum in enumerate(spectra):
        start = index * hop
        output[start : start + window] += np.fft.irfft(spectrum, window) * shape
        norm[start : start + window] += shape**2
    trimmed: Floats = (output / np.maximum(norm, 1e-6))[window : window + length]
    return trimmed


def _wpe_bin(
    bin_frames: NDArray[np.complex128], settings: DereverbSettings
) -> NDArray[np.complex128]:
    """Subtract one bin's prediction from its own past, starting after the direct sound."""
    count = len(bin_frames)
    past = np.zeros((count, settings.taps), complex)
    for tap in range(settings.taps):
        start = settings.delay + tap
        past[start:, tap] = bin_frames[: count - start]
    kernel = np.ones(WPE_ACTIVITY_SPAN) / WPE_ACTIVITY_SPAN
    residual = bin_frames
    for _ in range(WPE_ITERATIONS):
        # Neighbouring frames share the voice's activity, which keeps the weight stable in silence.
        activity = np.convolve(np.abs(residual) ** 2, kernel, "same")
        activity = np.maximum(activity, 1e-3 * activity.mean() + FLOOR)
        weighted = past.conj().T / activity
        covariance = weighted @ past
        target = weighted @ bin_frames
        loading = 1e-6 * np.trace(covariance).real / settings.taps * np.eye(settings.taps)
        residual = bin_frames - past @ np.linalg.solve(covariance + loading, target)
    return residual


def dereverberate(samples: Floats, settings: DereverbSettings) -> Floats:
    """Single-channel WPE over every bin except DC and Nyquist."""
    spectra, shape, padded = _frames(samples, window=settings.window, hop=settings.hop)
    output = spectra.copy()
    for index in range(1, spectra.shape[1] - 1):
        output[:, index] = _wpe_bin(spectra[:, index], settings)
    result = _overlap_add(output, shape=shape, hop=settings.hop, padded=padded, length=len(samples))
    if not np.isfinite(result).all():
        raise ReplayError("Dereverberation produced non-finite samples")
    return result


def _f0_track(midi: Floats) -> tuple[Floats, NDArray[np.bool_]]:
    """F0 per frame and which frames count: a break usually loses its pitch, so short holes do."""
    frames = np.arange(len(midi))
    voiced = np.flatnonzero(~np.isnan(midi))
    after = np.searchsorted(voiced, frames).clip(0, len(voiced) - 1)
    before = (after - 1).clip(0)
    distance = np.minimum(np.abs(frames - voiced[after]), np.abs(frames - voiced[before]))
    f0: Floats = 440 * 2 ** ((np.interp(frames, voiced, midi[voiced]) - 69) / 12)
    return f0, distance <= BREAK_BRIDGE_FRAMES


def _repeat(segment: Floats, lag: int) -> float:
    """Normalized correlation of the segment with itself one lag later."""
    early, late = segment[:-lag], segment[lag:]
    return float((early * late).sum() / np.sqrt((early**2).sum() * (late**2).sum() + FLOOR))


def _peak(spectrum: Floats, bins: Floats, center: float) -> float:
    near = np.abs(bins - center) <= max(center * BREAK_PEAK_WIDTH, BREAK_MIN_PEAK_HZ)
    return float(spectrum[near].max()) if near.any() else 0.0


def _frame_break(segment: Floats, f0: float) -> tuple[int, float]:
    """The refined period and the half-harmonic ratio in dB, set only when the period doubled."""
    centred = segment - segment.mean()
    period = SAMPLE_RATE / f0
    lags = range(int(period * 0.94), int(period * 1.06) + 1)
    lag = max(lags, key=lambda candidate: _repeat(centred, candidate))
    doubled = range(int(2 * lag * 0.98), int(2 * lag * 1.02) + 1)
    repeat, double = _repeat(centred, lag), max(_repeat(centred, item) for item in doubled)
    # Noise and consonants have no second-period repetition, only a real doubling repeats better.
    if double < BREAK_DOUBLE_REPEAT or double - repeat < BREAK_DOUBLE_GAIN:
        return lag, BREAK_NO_RATIO_DB
    spectrum = np.abs(np.fft.rfft(segment * np.hanning(BREAK_WINDOW)))
    bins = np.fft.rfftfreq(BREAK_WINDOW, 1 / SAMPLE_RATE)
    f0_found = SAMPLE_RATE / lag
    half = sum(_peak(spectrum, bins, (k + 0.5) * f0_found) for k in range(BREAK_HARMONICS))
    whole = sum(_peak(spectrum, bins, (k + 1) * f0_found) for k in range(BREAK_HARMONICS))
    return lag, float(20 * np.log10(half / (whole + 1e-9) + 1e-9))


def _detect_breaks(samples: Floats, midi: Floats) -> tuple[NDArray[np.int64], Floats]:
    """Period and half-harmonic ratio per pitch frame; a period of 0 was not measured."""
    f0, counted = _f0_track(midi)
    count = min(len(f0), len(samples) // BREAK_HOP)
    periods = np.zeros(count, np.int64)
    ratios = np.full(count, BREAK_NO_RATIO_DB)
    for frame in range(count):
        start = max(frame * BREAK_HOP - BREAK_WINDOW // 2, 0)
        segment = samples[start : start + BREAK_WINDOW]
        if len(segment) < BREAK_WINDOW or not counted[frame] or f0[frame] > BREAK_MAX_F0_HZ:
            continue
        if 20 * np.log10(np.sqrt((segment**2).mean()) + 1e-9) < BREAK_LEVEL_GATE_DB:
            continue
        periods[frame], ratios[frame] = _frame_break(segment, float(f0[frame]))
    return periods, ratios


def _break_gain(ratios: Floats) -> tuple[Floats, int]:
    """How much of the repair each frame gets, and the number of spans."""
    amount = np.clip((ratios - BREAK_RATIO_ON_DB) / (BREAK_RATIO_FULL_DB - BREAK_RATIO_ON_DB), 0, 1)
    flagged = amount > 0
    # A held break stays one span through a pitch-pick miss of a frame or two.
    bridged = (
        flagged
        | (np.roll(flagged, 1) & np.roll(flagged, -1))
        | (np.roll(flagged, 2) & np.roll(flagged, -1))
        | (np.roll(flagged, 1) & np.roll(flagged, -2))
    )
    edges = np.flatnonzero(np.diff(np.r_[0, bridged.astype(np.int8), 0]))
    spans = [
        (int(a), int(b))
        for a, b in zip(edges[::2], edges[1::2], strict=True)
        if b - a >= BREAK_MIN_FRAMES
    ]
    gain = np.zeros(len(amount))
    for start, stop in spans:
        gain[start:stop] = np.maximum.accumulate(amount[start:stop])
    return _smooth(gain, BREAK_SMOOTH_FRAMES), len(spans)


def repair_breaks(samples: Floats, midi: Floats) -> tuple[Floats, int]:
    """Where the voice breaks into period doubling, average each sample with a period either side.

    That cancels the half-harmonics and keeps the harmonics. Returns the result and its span count.
    """
    if np.isnan(midi).all():
        return samples, 0
    periods, ratios = _detect_breaks(samples, midi)
    gain, spans = _break_gain(ratios)
    if not spans:
        return samples, 0
    positions = np.arange(len(samples))
    frames = np.arange(len(gain)) * BREAK_HOP
    measured = periods > 0
    lags = np.round(np.interp(positions, frames[measured], periods[measured])).astype(np.int64)
    combed = (
        0.5 * samples
        + 0.25 * samples[(positions - lags).clip(0, len(samples) - 1)]
        + 0.25 * samples[(positions + lags).clip(0, len(samples) - 1)]
    )
    curve = np.interp(positions, frames, gain)
    return (1 - curve) * samples + curve * combed, spans


def _room_band(samples: Floats) -> Floats:
    """The room band without phase shift: a Butterworth band-pass response, applied twice."""
    bins = np.fft.rfftfreq(len(samples), 1 / SAMPLE_RATE)
    warped = np.maximum(np.tan(np.pi * bins / SAMPLE_RATE), FLOOR)
    low, high = np.tan(np.pi * np.array(ROOM_BAND) / SAMPLE_RATE)
    normalized = (warped**2 - low * high) / (warped * (high - low))
    response = 1 / (1 + normalized ** (2 * ROOM_FILTER_ORDER))
    band: Floats = np.fft.irfft(np.fft.rfft(samples) * response, len(samples))
    return band


def _window_levels(samples: Floats, *, hop: int, window: int) -> Floats:
    """Power in dB of each hop-spaced window."""
    energy = np.cumsum(np.r_[0.0, samples**2])
    starts = np.arange((len(samples) - window) // hop) * hop
    levels: Floats = 10 * np.log10(
        (energy[starts + window] - energy[starts]) / window + ROOM_LEVEL_FLOOR
    )
    return levels


def _released(gains: Floats, *, coefficient: float) -> Floats:
    """Follows a rising gain at once and a falling one slowly."""
    output = np.zeros(len(gains))
    state = 0.0
    for index, gain in enumerate(gains):
        state = gain if gain > state else coefficient * state + (1 - coefficient) * gain
        output[index] = state
    return output


def reduce_room(samples: Floats) -> tuple[Floats, float]:
    """Lower the room band in the gaps between words: result and deepest cut in dB.

    The threshold follows the voice's own level, and the hold keeps short dips inside a word whole.
    """
    band = _room_band(samples)
    hop = int(ROOM_FRAME_SECONDS * SAMPLE_RATE)
    band_levels = _window_levels(band, hop=hop, window=2 * hop)
    levels = _window_levels(samples, hop=hop, window=2 * hop)
    voice = levels > np.percentile(levels, ROOM_VOICE_PERCENTILE) - ROOM_VOICE_RANGE_DB
    threshold = np.median(band_levels[voice]) - ROOM_BELOW_VOICE_DB
    wanted = -np.minimum((ROOM_RATIO - 1) * np.maximum(threshold - band_levels, 0), ROOM_MAX_CUT_DB)
    hold = int(ROOM_HOLD_SECONDS * SAMPLE_RATE / hop)
    padded = np.pad(wanted, (hold, ROOM_LOOKAHEAD_FRAMES), constant_values=-np.inf)
    held = np.lib.stride_tricks.sliding_window_view(padded, hold + ROOM_LOOKAHEAD_FRAMES + 1).max(1)
    gains = _released(held, coefficient=float(np.exp(-hop / (ROOM_RELEASE_SECONDS * SAMPLE_RATE))))
    curve = np.interp(np.arange(len(samples)), np.arange(len(gains)) * hop + hop, gains)
    return samples - band + band * 10 ** (curve / 20), abs(float(gains.min()))


def _smooth(values: Floats, span: int) -> Floats:
    kernel = np.hanning(span + 2)[1:-1]
    smoothed: Floats = np.convolve(values, kernel / kernel.sum(), "same")
    return smoothed


def _tame_cuts(power: Floats, bins: Floats, centres: Floats) -> Floats:
    """Cut in dB per frame and band: harmonics outweighing the mids and the voice's fixed peak."""
    log_bins = np.log2(np.maximum(bins, 1.0))
    weights = np.clip(
        1 - np.abs(log_bins[None, :] - np.log2(centres)[:, None]) * TAME_BANDS_PER_OCTAVE, 0, 1
    )
    middle = (bins >= TAME_MID[0]) & (bins < TAME_MID[1])
    mid_power = power[:, middle].sum(1, keepdims=True) + FLOOR
    ratio = 10 * np.log10((power @ weights.T + FLOOR) / mid_power)
    level = 10 * np.log10(power.sum(1) + FLOOR)
    # Quiet consonants and breaths legitimately lean high, only loud frames count.
    audible = level[level > level.max() - TAME_LOUD_RANGE_DB]
    loud = level > np.percentile(audible, TAME_LOUD_PERCENTILE)
    typical = np.median(ratio[loud], axis=0)
    padded = np.pad(typical, TAME_NEIGHBOUR_BANDS // 2, mode="edge")
    around = np.convolve(padded, np.ones(TAME_NEIGHBOUR_BANDS) / TAME_NEIGHBOUR_BANDS, "valid")
    fixed = np.clip(typical - around, 0, TAME_FIXED_MAX_DB) * (centres >= TAME_FIXED_FROM_HZ)
    moving = np.clip(ratio - TAME_LIMIT_DB, 0, TAME_MAX_CUT_DB)
    cuts: Floats = np.maximum(moving, fixed) * loud[:, None]
    return cuts


def tame_bands(samples: Floats, *, spoken: Bools | None = None) -> tuple[Floats, float]:
    """Lower only what sounds tinny, so the rest of the voice keeps its level and detail.

    A spoken vowel's high formant is the vowel itself, so ``spoken`` 10 ms frames keep theirs.
    """
    spectra, shape, padded = _frames(samples, window=FIX_WINDOW, hop=FIX_HOP)
    bins = np.fft.rfftfreq(FIX_WINDOW, 1 / SAMPLE_RATE).astype(np.float64)
    step = 2 ** (1 / TAME_BANDS_PER_OCTAVE)
    count = int(np.log(TAME_RANGE[1] / TAME_RANGE[0]) / np.log(step))
    centres = (TAME_RANGE[0] * step ** (np.arange(count) + 0.5)).astype(np.float64)
    frames = int(TAME_SMOOTH_SECONDS * SAMPLE_RATE / FIX_HOP)
    power = (np.abs(spectra) ** 2).astype(np.float64)
    raw_cuts = _tame_cuts(power, bins, centres)
    if spoken is not None:
        positions = (np.arange(len(raw_cuts)) * FIX_HOP * SPOKEN_FRAMES_PER_SAMPLE).astype(int)
        raw_cuts[spoken[positions.clip(0, len(spoken) - 1)]] = 0.0
    cuts = np.array([_smooth(band, frames) for band in raw_cuts.T]).T
    log_bins = np.log2(np.maximum(bins, 1.0))
    log_centres = np.log2(centres)
    curve = np.array([np.interp(log_bins, log_centres, cut, left=0, right=0) for cut in cuts])
    result = _overlap_add(
        spectra * 10 ** (-curve / 20), shape=shape, hop=FIX_HOP, padded=padded, length=len(samples)
    )
    return result, float(cuts.max())


def ride(samples: Floats) -> tuple[Floats, float, float]:
    """Lookahead level rider: result, threshold in dBFS and deepest cut in dB."""
    envelope = np.sqrt(_smooth(samples**2, int(RIDE_ENVELOPE_SECONDS * SAMPLE_RATE)).clip(0))
    level = 20 * np.log10(envelope + 1e-9)
    threshold = float(np.median(level[level > level.max() - RIDE_RANGE_DB])) + RIDE_MARGIN_DB
    reduction = np.clip((level - threshold) * (1 - 1 / RIDE_RATIO), 0, RIDE_MAX_DB)
    # Hold the deepest cut through the window so the attack is caught before it sounds.
    hold = int(RIDE_HOLD_SECONDS * SAMPLE_RATE)
    held = np.array(reduction)
    for step in (hold // 2, hold):
        held = np.maximum.reduce([held, np.roll(held, step), np.roll(held, -step)])
    smoothed = _smooth(held, int(RIDE_SMOOTH_SECONDS * SAMPLE_RATE))
    return samples * 10 ** (-smoothed / 20), threshold, float(smoothed.max())


def fix_vocal(samples: Floats, *, spoken: Bools) -> VocalFix:
    """Tame the tinny bands, then ride only the extreme levels."""
    cut, max_cut = tame_bands(samples, spoken=spoken)
    ridden, threshold, max_ride = ride(cut)
    return VocalFix(
        samples=ridden, band_max_cut_db=max_cut, ride_threshold_db=threshold, ride_max_db=max_ride
    )
