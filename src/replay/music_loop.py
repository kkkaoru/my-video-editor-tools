"""Fit music to a movie as a seamless loop, by its beats, bars and harmony (user, 2026-11-08: the
BGM of clip 1103-3084 must run from its end back into its start cleanly; the spectral fit used
before still sounded off, so the music is analysed and cut in musical time, reproducibly).

Analysis (``analysed``), on a mono 22.05 kHz copy:
- onset strength: the positive log-spectral flux of each 512-sample hop, its local mean removed;
- tempo: the onset strength's autocorrelation between 60 and 180 BPM, weighted toward 120 BPM;
- beats: dynamic programming over the onset strength (Ellis 2007): beats one period apart, onsets
  rewarded, a change of spacing penalised;
- bars: four beats, the downbeat being the phase whose beats carry the most bass;
- each bar's chroma (12 pitch classes), 24-band log spectrum and loudness.

Fitting (``fitted``): whole bars whose length is within MAX_STRETCH of the movie's, none of them
quieter than QUIET_BAR_DB below the music's typical bar; the start bar chosen so that the bar after
the last (what the end ran into) is most like the start bar, and the bar before the start most like
the last bar: chroma cosine, less the spectral distance and loudness step, less the stretch.

Rendering (``rendered``): those bars and the bar after them, stretched together by Rubber Band (R3,
pitch kept) to the movie's length plus that bar; the bar after the end folds over the start for one
beat with equal power, so the last sample runs on into the first on the beat grid.

The report gives the tempo, the choice, its stretch and seam scores, and measures the rendered loop
across its wrap: the beat spacing there against the grid, the level step and the sample jump.

    python -m replay.music_loop MUSIC SECONDS OUTPUT.wav [--report REPORT.json] [--from S --to E]
"""

import argparse
import json
import math
import subprocess
import wave
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError

ANALYSIS_RATE = 22050
HOP = 512
WINDOW = 2048
LOWEST_BPM, HIGHEST_BPM, PREFERRED_BPM = 60.0, 180.0, 120.0
TEMPO_SPREAD_OCTAVES = 1.0
TIGHTNESS = 100.0  # how strongly beat spacing keeps to the period (Ellis's alpha)
BEATS_PER_BAR = 4
BASS_HZ = (40.0, 160.0)
CHROMA_HZ = (55.0, 5000.0)
BANDS = 24
BAND_HZ = (40.0, 16000.0)
MAX_STRETCH = 0.04
QUIET_BAR_DB = 10.0
SPECTRAL_WEIGHT = 0.05  # per dB of mean band distance
LOUDNESS_WEIGHT = 0.05  # per dB of loudness step
STRETCH_WEIGHT = 2.0  # per unit of stretch away from 1
OUTPUT_RATE = 48000


@dataclass(frozen=True, slots=True)
class Analysis:
    """Beat and bar times (seconds) and each bar's features."""

    beat_seconds: float
    beats: tuple[float, ...]
    bars: tuple[float, ...]  # downbeats; bar i runs from bars[i] to bars[i + 1]
    chroma: NDArray[np.float64]
    bands: NDArray[np.float64]
    loudness: NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class Fit:
    """The bars chosen for the loop and how well its seam matches."""

    start_bar: int
    bars: int
    start: float
    end: float
    stretch: float
    score: float
    chroma: float
    spectral_db: float
    loudness_db: float


def decoded(
    path: Path,
    *,
    rate: int,
    channels: int,
    ffmpeg: str,
    start: float = 0.0,
    end: float | None = None,
) -> NDArray[np.float32]:
    """``path``'s samples from ``start`` to ``end`` seconds, float, ``channels`` wide."""
    span = [] if end is None else ["-t", f"{end - start:.6f}"]
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{start:.6f}", *span, "-i", str(path),
         "-vn", "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return np.frombuffer(raw, np.float32).reshape(-1, channels).copy()


def spectrum(mono: NDArray[np.float32]) -> NDArray[np.float64]:
    """Magnitudes, one row per HOP, WINDOW-sample Hann frames."""
    count = max(0, (len(mono) - WINDOW) // HOP + 1)
    if not count:
        raise ReplayError("The music is shorter than one analysis window")
    frames = np.lib.stride_tricks.sliding_window_view(mono, WINDOW)[::HOP][:count]
    return np.abs(np.fft.rfft(frames * np.hanning(WINDOW), axis=1)).astype(np.float64)


def onset_strength(magnitude: NDArray[np.float64]) -> NDArray[np.float64]:
    """Positive log-spectral flux per hop, its one-second local mean removed, never negative."""
    flux = np.maximum(0.0, np.diff(np.log1p(10 * magnitude), axis=0)).sum(axis=1)
    flux = np.concatenate([[0.0], flux])
    width = max(1, round(ANALYSIS_RATE / HOP))
    local = np.convolve(flux, np.ones(width) / width, mode="same")
    strength: NDArray[np.float64] = np.maximum(0.0, flux - local)
    return strength


def beat_period(onset: NDArray[np.float64]) -> float:
    """The beat period in hops: the onset strength's best autocorrelation lag, weighted toward
    PREFERRED_BPM, refined between hops."""
    frames_per_second = ANALYSIS_RATE / HOP
    centred = onset - onset.mean()
    correlation = np.correlate(centred, centred, "full")[len(centred) - 1 :]
    shortest = max(1, int(frames_per_second * 60 / HIGHEST_BPM))
    longest = min(len(correlation) - 2, int(frames_per_second * 60 / LOWEST_BPM))
    if longest <= shortest:
        raise ReplayError("The music is too short to find its tempo")
    lags = np.arange(shortest, longest + 1)
    bpm = 60 * frames_per_second / lags
    weight = np.exp(-0.5 * (np.log2(bpm / PREFERRED_BPM) / TEMPO_SPREAD_OCTAVES) ** 2)
    best = int(lags[np.argmax(correlation[lags] * weight)])
    low, middle, high = correlation[best - 1], correlation[best], correlation[best + 1]
    bend = low - 2 * middle + high
    return best + (0.5 * (low - high) / bend if bend < 0 else 0.0)


def tracked_beats(onset: NDArray[np.float64], period: float) -> list[int]:
    """Beat hops by dynamic programming (Ellis 2007)."""
    count = len(onset)
    # In units of its own spread, so the spacing penalty weighs the same for any music.
    score = onset / max(float(onset.std()), 1e-12)
    back = np.full(count, -1)
    near, far = max(1, round(period / 2)), max(2, round(2 * period))
    for index in range(near, count):
        earlier = np.arange(max(0, index - far), index - near + 1)
        if not len(earlier):
            continue
        cost = -TIGHTNESS * np.log((index - earlier) / period) ** 2
        options = score[earlier] + cost
        pick = int(np.argmax(options))
        if options[pick] > 0:
            score[index] += options[pick]
            back[index] = earlier[pick]
    tail = max(0, count - far)
    beat = tail + int(np.argmax(score[tail:]))
    beats = [beat]
    while back[beat] >= 0:
        beat = int(back[beat])
        beats.append(beat)
    return beats[::-1]


def downbeat_phase(beats: Sequence[int], magnitude: NDArray[np.float64]) -> int:
    """Which of every BEATS_PER_BAR beats starts a bar: the phase carrying the most bass."""
    freqs = np.fft.rfftfreq(WINDOW, 1 / ANALYSIS_RATE)
    bass = magnitude[:, (freqs >= BASS_HZ[0]) & (freqs < BASS_HZ[1])].sum(axis=1)
    energy = [
        float(bass[list(beats[phase::BEATS_PER_BAR])].sum()) for phase in range(BEATS_PER_BAR)
    ]
    return int(np.argmax(energy))


def bar_features(
    magnitude: NDArray[np.float64], edges: Sequence[int]
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Each bar's unit chroma, band levels (dB) and loudness (dB), between hop ``edges``."""
    freqs = np.fft.rfftfreq(WINDOW, 1 / ANALYSIS_RATE)
    power = magnitude**2
    pitched = (freqs >= CHROMA_HZ[0]) & (freqs < CHROMA_HZ[1])
    pitch = np.round(12 * np.log2(freqs[pitched] / 440.0)).astype(int) % 12
    # Log-spaced bands, each holding at least one bin (the lowest are narrower than a bin).
    edges_bins = np.unique(np.searchsorted(freqs, np.geomspace(BAND_HZ[0], BAND_HZ[1], BANDS + 1)))
    chroma, bands, loudness = [], [], []
    for first, stop in zip(edges[:-1], edges[1:], strict=True):
        bar = power[first:stop].mean(axis=0)
        classes = np.bincount(pitch, weights=bar[pitched], minlength=12)
        chroma.append(classes / max(float(np.linalg.norm(classes)), 1e-12))
        pairs = zip(edges_bins[:-1], edges_bins[1:], strict=True)
        bands.append([10 * math.log10(float(bar[low:high].mean()) + 1e-12) for low, high in pairs])
        loudness.append(10 * math.log10(float(bar.mean()) + 1e-12))
    return np.array(chroma), np.array(bands), np.array(loudness)


def analysed(mono: NDArray[np.float32]) -> Analysis:
    """The music's beats, bars and bar features (see the module docstring)."""
    magnitude = spectrum(mono)
    onset = onset_strength(magnitude)
    period = beat_period(onset)
    beats = tracked_beats(onset, period)
    phase = downbeat_phase(beats, magnitude)
    edges = list(beats[phase::BEATS_PER_BAR])
    if len(edges) < 3:
        raise ReplayError("The music holds too few bars to loop")
    chroma, bands, loudness = bar_features(magnitude, edges)
    seconds = HOP / ANALYSIS_RATE
    return Analysis(
        beat_seconds=period * seconds,
        beats=tuple(beat * seconds for beat in beats),
        bars=tuple(edge * seconds for edge in edges),
        chroma=chroma,
        bands=bands,
        loudness=loudness,
    )


def fitted(music: Analysis, seconds: float, *, max_stretch: float = MAX_STRETCH) -> Fit:
    """The best whole-bar loop of ``seconds`` (see the module docstring)."""
    count = len(music.bars) - 1  # bars with an end
    typical = float(np.median(music.loudness))
    best: Fit | None = None
    for start in range(1, count):
        for bars in range(1, count - start):
            follow = start + bars  # the bar the loop's end runs into
            length = music.bars[follow] - music.bars[start]
            stretch = seconds / length
            if stretch < 1 - max_stretch:
                break
            if stretch > 1 + max_stretch or follow >= count:
                continue
            if music.loudness[start - 1 : follow + 1].min() < typical - QUIET_BAR_DB:
                continue
            chroma = 0.5 * float(music.chroma[follow] @ music.chroma[start]
                                 + music.chroma[follow - 1] @ music.chroma[start - 1])  # fmt: skip
            ends = np.abs(music.bands[follow] - music.bands[start]).mean()
            befores = np.abs(music.bands[follow - 1] - music.bands[start - 1]).mean()
            spectral = 0.5 * float(ends + befores)
            step = abs(float(music.loudness[follow] - music.loudness[start]))
            score = (chroma - SPECTRAL_WEIGHT * spectral - LOUDNESS_WEIGHT * step
                     - STRETCH_WEIGHT * abs(stretch - 1))  # fmt: skip
            if best is None or score > best.score:
                best = Fit(start, bars, music.bars[start], music.bars[follow], stretch, score,
                           chroma, spectral, step)  # fmt: skip
    if best is None:
        raise ReplayError(f"No run of whole bars fits {seconds:.3f} s within {max_stretch:.0%}")
    return best


def write_wav(path: Path, audio: NDArray[np.float32], rate: int) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(audio.shape[1])
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes((np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes())


def read_wav(path: Path) -> tuple[NDArray[np.float32], int]:
    with wave.open(str(path), "rb") as stream:
        channels, width, rate = stream.getnchannels(), stream.getsampwidth(), stream.getframerate()
        data = stream.readframes(stream.getnframes())
    if width != 2:
        raise ReplayError(f"{path.name} is not 16-bit PCM")
    return (np.frombuffer(data, "<i2").reshape(-1, channels) / 32768).astype(np.float32), rate


def rendered(
    music: Path,
    analysis: Analysis,
    fit: Fit,
    seconds: float,
    *,
    offset: float,
    work: Path,
    ffmpeg: str,
    rubberband: str,
) -> tuple[NDArray[np.float32], float]:
    """The loop, OUTPUT_RATE stereo, exactly ``seconds`` long, and the music's own level step
    (dB) where it wraps; ``offset`` is where the analysed stretch began in ``music``."""
    follow = fit.start_bar + fit.bars
    bars = analysis.bars
    tail = bars[follow + 1] if follow + 1 < len(bars) else 2 * bars[follow] - bars[follow - 1]
    part = decoded(music, rate=OUTPUT_RATE, channels=2, ffmpeg=ffmpeg,
                   start=offset + fit.start, end=offset + tail)  # fmt: skip
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    source, made = work / "bars.wav", work / "stretched.wav"
    try:
        write_wav(source, part, OUTPUT_RATE)
        subprocess.run([rubberband, "-3", "-q", "-t", f"{fit.stretch:.8f}", str(source), str(made)],
                       check=True, capture_output=True)  # fmt: skip
        stretched, _ = read_wav(made)
    finally:
        for path in (source, made):
            path.unlink(missing_ok=True)
    length = round(seconds * OUTPUT_RATE)
    fold = min(round(analysis.beat_seconds * fit.stretch * OUTPUT_RATE), len(stretched) - length)
    if fold <= 0:
        raise ReplayError("Nothing follows the loop's end to fold over its start")
    body, after = stretched[:length].copy(), stretched[length : length + fold]
    rising, falling = crossfade(body[:fold], after)
    body[:fold] = body[:fold] * rising[:, None] + after * falling[:, None]
    quarter = round(0.25 * OUTPUT_RATE)
    # What the music itself does where the loop wraps: the end runs into the bar after it.
    natural = level_db(stretched[length : length + quarter]) - level_db(
        stretched[length - quarter : length]
    )
    return body, natural


def crossfade(
    entering: NDArray[np.float32], leaving: NDArray[np.float32]
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Gains that keep the level through the fold for two stretches of correlation ρ: each pair
    satisfies a² + b² + 2ρab = 1 along a quarter-sine path (equal power when ρ is 0, equal gain
    when 1), so similar bars neither swell nor dip where one becomes the other."""
    left, right = entering.astype(np.float64).ravel(), leaving.astype(np.float64).ravel()
    norm = math.sqrt(float(left @ left) * float(right @ right))
    rho = min(1.0, max(0.0, float(left @ right) / norm)) if norm > 0 else 0.0
    angle = np.linspace(0.0, np.pi / 2, len(entering))
    a, b = np.sin(angle), np.cos(angle)
    scale = 1 / np.sqrt(a**2 + b**2 + 2 * rho * a * b)
    return a * scale, b * scale


def level_db(part: NDArray[np.float32]) -> float:
    return 10 * math.log10(float(np.mean(part.astype(np.float64) ** 2)) + 1e-12)


def wrap_measures(loop: NDArray[np.float32], beat: float, rate: int) -> dict[str, float]:
    """The rendered loop across its wrap (four beats each side): the largest error of a beat
    spacing there against ``beat`` (seconds), the level step (dB, start less end, over 0.25 s) and
    the sample jump against the loop's typical one."""
    span = round(4 * beat * rate)
    joined = np.concatenate([loop[-span:], loop[:span]]).mean(axis=1)
    times = np.arange(round(len(joined) * ANALYSIS_RATE / rate)) / ANALYSIS_RATE
    resampled = np.interp(times, np.arange(len(joined)) / rate, joined).astype(np.float32)
    onset = onset_strength(spectrum(resampled))
    beats = np.array(tracked_beats(onset, beat * ANALYSIS_RATE / HOP)) * HOP / ANALYSIS_RATE
    spacing = np.diff(beats)
    quarter = round(0.25 * rate)
    return {
        "beatSpacingErrorSeconds": float(np.abs(spacing - beat).max()) if len(spacing) else 0.0,
        "levelStepDb": level_db(loop[:quarter]) - level_db(loop[-quarter:]),
        "wrapJump": float(np.abs(loop[0] - loop[-1]).max()),
        "typicalJump": float(np.median(np.abs(np.diff(loop.mean(axis=1))))),
    }


def loop(
    music: Path,
    seconds: float,
    output: Path,
    *,
    window: tuple[float, float] | None = None,
    ffmpeg: str = "ffmpeg",
    rubberband: str = "rubberband",
) -> dict[str, object]:
    """Write ``music`` fitted to ``seconds`` as a loop to ``output`` (16-bit WAV); the report."""
    offset, end = window or (0.0, None)
    mono = decoded(music, rate=ANALYSIS_RATE, channels=1, ffmpeg=ffmpeg, start=offset, end=end)
    analysis = analysed(mono[:, 0])
    fit = fitted(analysis, seconds)
    work = output.with_name(f".{output.stem}-music-loop")
    body, natural = rendered(music, analysis, fit, seconds, offset=offset, work=work,
                             ffmpeg=ffmpeg, rubberband=rubberband)  # fmt: skip
    write_wav(output, body, OUTPUT_RATE)
    if work.is_dir() and not any(work.iterdir()):
        work.rmdir()
    return {
        "version": 1,
        "music": str(music),
        "window": [offset, end],
        "seconds": seconds,
        "tempoBpm": 60 / analysis.beat_seconds,
        "beatSeconds": analysis.beat_seconds,
        "bars": len(analysis.bars) - 1,
        "fit": asdict(fit),
        "wrap": {
            **wrap_measures(body, analysis.beat_seconds * fit.stretch, OUTPUT_RATE),
            "musicStepDb": natural,
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("music", type=Path)
    parser.add_argument("seconds", type=float)
    parser.add_argument("output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--from", dest="start", type=float, default=0.0)
    parser.add_argument("--to", dest="end", type=float)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--rubberband", default="rubberband")
    args = parser.parse_args(argv)
    report = loop(args.music, args.seconds, args.output, window=(args.start, args.end),
                  ffmpeg=args.ffmpeg, rubberband=args.rubberband)  # fmt: skip
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if args.report is not None:
        args.report.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
