"""Maps the acapella clock onto the song clock from pitch and spectra of the guide vocal."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.bgm_separation import SeparationConfig, _read_wav, _write_wav, separate_vocals
from replay.core import ReplayError
from replay.cover_audio import Floats
from replay.cover_config import CoverConfig
from replay.cover_pitch import (
    VoiceFeatures,
    dtw_path,
    read_wav_section,
    stacked_features,
    unit_columns,
    voice_features,
)

COARSE_BAND = 700
FINE_BAND = 120
SHIFT_RANGE = range(-6, 7)
QUIET_PERCENTILE = 40
FRAMES_PER_SECOND = 100
ALIGNMENT_FILE = "alignment.npz"
COARSE_FILE = "coarse-alignment.json"


@dataclass(frozen=True, kw_only=True)
class Alignment:
    """What tuning needs from alignment: pitch tracks, the frame path and the steady fit."""

    acapella_midi: Floats
    guide_midi: Floats
    path: NDArray[np.int64]
    guide_start: float
    slope: float
    intercept: float
    activity: Floats


@dataclass(frozen=True, kw_only=True)
class CoarseTry:
    """One transposition of the coarse search."""

    similarity: float
    shift: int
    path: NDArray[np.int64]


def separate(config: CoverConfig) -> None:
    """Vocals of the song and the instrumental as mixture minus vocals; never overwrites."""
    paths = config.paths
    separate_vocals(paths.mixture_stem, paths.guide_stem, SeparationConfig(device="mps"))
    mixture, _ = _read_wav(paths.mixture_stem)
    vocals, _ = _read_wav(paths.guide_stem)
    _write_wav(paths.backing_stem, np.ascontiguousarray(mixture - vocals))


def active_frames(energy: Floats, path: NDArray[np.int64]) -> NDArray[np.bool_]:
    """Path entries that are not in the quiet part of the acapella."""
    active: NDArray[np.bool_] = energy[path[:, 0]] > np.percentile(energy, QUIET_PERCENTILE)
    return active


def _song_times(path: NDArray[np.int64], guide_start: float) -> tuple[Floats, Floats]:
    return path[:, 0] / FRAMES_PER_SECOND, path[:, 1] / FRAMES_PER_SECOND + guide_start


def _coarse_try(
    acapella: VoiceFeatures, *, second: Floats, centers: Floats, shift: int
) -> CoarseTry:
    """The path and its mean similarity at one transposition."""
    first = stacked_features(acapella, shift=shift)
    path = dtw_path(first, second, centers=centers, band=COARSE_BAND, free_start=False)
    aligned = unit_columns(first)[:, path[:, 0]] * unit_columns(second)[:, path[:, 1]]
    similarity = float(np.mean(np.sum(aligned, axis=0)))
    print(f"shift {shift} similarity {similarity:.4f}")
    return CoarseTry(similarity=similarity, shift=shift, path=path)


def _similarity(attempt: CoarseTry) -> float:
    return attempt.similarity


def analyze(config: CoverConfig) -> None:
    """Coarse search over the whole guide section with transposition, to find the song offset."""
    settings = config.align
    start = settings.coarse_guide_start
    acapella = voice_features(read_wav_section(config.paths.acapella_stem))
    guide = voice_features(
        read_wav_section(
            config.paths.guide_stem, start=start, seconds=settings.coarse_guide_seconds
        )
    )
    second = stacked_features(guide)
    frames = acapella.bands.shape[1]
    centers = np.arange(frames) * second.shape[1] / frames
    attempts = [
        _coarse_try(acapella, second=second, centers=centers, shift=shift) for shift in SHIFT_RANGE
    ]
    best = max(attempts, key=_similarity)
    x_times, song_times = _song_times(best.path, start)
    slope, intercept = np.polyfit(x_times, song_times, 1)
    print(f"best shift {best.shift}, fit song={slope:.4f}*x+{intercept:.3f}")
    config.paths.render_dir.mkdir(parents=True, exist_ok=True)
    result = {"shift": best.shift, "slope": float(slope), "intercept": float(intercept)}
    (config.paths.render_dir / COARSE_FILE).write_text(json.dumps(result), encoding="utf-8")


def align(config: CoverConfig) -> None:
    """Fine path on a band centred at the song offset, then a steady fit over the active voice."""
    settings = config.align
    start = settings.guide_start
    acapella = voice_features(read_wav_section(config.paths.acapella_stem))
    guide = voice_features(
        read_wav_section(config.paths.guide_stem, start=start, seconds=settings.guide_seconds)
    )
    frames = acapella.bands.shape[1]
    offset = int((settings.song_offset_hint - start) * FRAMES_PER_SECOND)
    path = dtw_path(
        stacked_features(acapella),
        stacked_features(guide),
        centers=np.arange(frames, dtype=np.float64) + offset,
        band=FINE_BAND,
        free_start=True,
    )
    x_times, song_times = _song_times(path, start)
    chosen = (x_times > settings.fit_start) & (x_times < settings.fit_stop)
    chosen &= active_frames(acapella.energy, path)
    slope, intercept = np.polyfit(x_times[chosen], song_times[chosen], 1)
    residual = np.std(song_times[chosen] - (slope * x_times[chosen] + intercept))
    print(f"fit song={slope:.5f}*x+{intercept:.3f} rms residual {residual:.3f}")
    print(f"tempo ratio as varispeed: {12 * np.log2(1 / slope):.3f} semitones")
    config.paths.render_dir.mkdir(parents=True, exist_ok=True)
    np.savez(
        config.paths.render_dir / ALIGNMENT_FILE,
        mx=acapella.midi,
        mg=guide.midi,
        path=path,
        G0=start,
        sl=slope,
        ic=intercept,
        ea=acapella.energy,
    )


def load_alignment(render_dir: Path) -> Alignment:
    """Read what the align stage saved."""
    try:
        with np.load(render_dir / ALIGNMENT_FILE) as saved:
            return Alignment(
                acapella_midi=saved["mx"],
                guide_midi=saved["mg"],
                path=saved["path"],
                guide_start=float(saved["G0"]),
                slope=float(saved["sl"]),
                intercept=float(saved["ic"]),
                activity=saved["ea"],
            )
    except (OSError, KeyError, ValueError) as error:
        raise ReplayError(f"Run the align stage first: {render_dir}") from error
