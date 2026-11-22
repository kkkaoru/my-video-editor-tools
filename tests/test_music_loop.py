"""Music is fitted to a movie as a loop by its beats, bars and harmony, and wraps on the beat."""

import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from replay import music_loop
from replay.core import ReplayError

RATE = 22050
BEAT = 0.5  # 120 BPM
CHORDS = (
    (261.6, 329.6, 392.0),
    (349.2, 440.0, 523.3),
    (392.0, 493.9, 587.3),
    (220.0, 261.6, 329.6),
)


def song(bars: int = 20, rate: int = RATE) -> np.ndarray:
    """Four-beat bars at 120 BPM: a kick on each downbeat, a hat on every beat, a chord per bar
    cycling C, F, G, Am (so bar i and bar i + 4 sound alike)."""
    total = round(bars * 4 * BEAT * rate)
    out = np.zeros(total)
    times = np.arange(round(4 * BEAT * rate)) / rate
    rng = np.random.default_rng(3)
    for bar in range(bars):
        start = round(bar * 4 * BEAT * rate)
        chord = sum(np.sin(2 * np.pi * f * times) for f in CHORDS[bar % 4]) * 0.08
        out[start : start + len(times)] += chord
        for beat in range(4):
            at = start + round(beat * BEAT * rate)
            hit = np.arange(round(0.08 * rate)) / rate
            out[at : at + len(hit)] += rng.normal(0, 0.15, len(hit)) * np.exp(-hit * 60)
            if beat == 0:
                kick = np.arange(round(0.2 * rate)) / rate
                out[at : at + len(kick)] += 0.8 * np.sin(2 * np.pi * 60 * kick) * np.exp(-kick * 15)
    return out.astype(np.float32)


def test_the_analysis_finds_the_tempo_the_bars_and_their_downbeats() -> None:
    analysis = music_loop.analysed(song())
    assert analysis.beat_seconds == pytest.approx(BEAT, rel=0.03)
    spacing = np.diff(analysis.bars)
    assert np.median(spacing) == pytest.approx(4 * BEAT, rel=0.03)
    # Downbeats sit on the kicks (bar starts are multiples of two seconds).
    phases = (np.array(analysis.bars) / (4 * BEAT)) % 1
    assert np.all(np.minimum(phases, 1 - phases) < 0.06)
    assert analysis.chroma.shape == (len(analysis.bars) - 1, 12)
    assert analysis.bands.shape[0] == len(analysis.bars) - 1


def test_a_loop_is_whole_bars_whose_end_runs_into_a_bar_like_its_start() -> None:
    analysis = music_loop.analysed(song())
    fit = music_loop.fitted(analysis, 16.0)
    assert fit.bars == 8 and fit.stretch == pytest.approx(1.0, abs=0.03)
    assert fit.chroma > 0.95  # bar s + 8 holds the same chord as bar s
    with pytest.raises(ReplayError, match="No run of whole bars fits"):
        music_loop.fitted(analysis, 3.0, max_stretch=0.01)


def test_quiet_bars_are_never_in_a_loop() -> None:
    music = song(bars=24)
    music[round(10 * 4 * BEAT * RATE) : round(14 * 4 * BEAT * RATE)] *= 0.001  # bars 10-13 fade out
    analysis = music_loop.analysed(music)
    fit = music_loop.fitted(analysis, 8.0)
    assert not (fit.start < 28.0 and fit.end > 20.0)


def test_the_fold_keeps_the_level_for_any_correlation() -> None:
    left = np.random.default_rng(1).normal(0, 1, (400, 1)).astype(np.float32)
    a, b = music_loop.crossfade(
        left, np.random.default_rng(2).normal(0, 1, (400, 1)).astype(np.float32)
    )
    assert np.allclose(a[100:] ** 2 + b[100:] ** 2, 1, atol=0.1)  # uncorrelated: equal power
    a, b = music_loop.crossfade(left, left)
    assert np.allclose(a + b, 1, atol=1e-6)  # the same: equal gain
    a, b = music_loop.crossfade(np.zeros((10, 1), np.float32), left[:10])
    assert np.allclose(a**2 + b**2, 1)


def write(path: Path, samples: np.ndarray, rate: int) -> Path:
    music_loop.write_wav(path, np.stack([samples, samples], axis=1), rate)
    return path


def test_a_loop_is_rendered_to_the_movies_length_and_wraps_on_the_beat(tmp_path: Path) -> None:
    music = write(tmp_path / "song.wav", song(rate=48000), 48000)
    output = tmp_path / "loop.wav"
    report = music_loop.loop(music, 15.8, output)
    loop, rate = music_loop.read_wav(output)
    assert rate == 48000 and len(loop) == round(15.8 * 48000)
    fit = report["fit"]
    assert isinstance(fit, dict) and fit["bars"] == 8
    wrap = report["wrap"]
    assert isinstance(wrap, dict)
    assert wrap["beatSpacingErrorSeconds"] < 0.05
    assert abs(wrap["levelStepDb"] - wrap["musicStepDb"]) < 3
    assert wrap["wrapJump"] < 10 * wrap["typicalJump"] + 0.01
    assert sorted(path.name for path in tmp_path.iterdir()) == ["loop.wav", "song.wav"]


def test_the_command_writes_the_loop_and_its_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    music = write(tmp_path / "song.wav", song(rate=48000), 48000)
    report = tmp_path / "loop.json"
    assert music_loop.main([str(music), "8.0", str(tmp_path / "loop.wav"), "--report", str(report),
                            "--from", "0", "--to", "30"]) == 0  # fmt: skip
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["window"] == [0.0, 30.0] and written["fit"]["bars"] == 4
    assert json.loads(capsys.readouterr().out)["seconds"] == 8.0


def test_too_little_music_is_refused() -> None:
    with pytest.raises(ReplayError, match="shorter than one analysis window"):
        music_loop.spectrum(np.zeros(100, np.float32))
    with pytest.raises(ReplayError, match="too short to find its tempo"):
        music_loop.beat_period(np.ones(10))
    with pytest.raises(ReplayError, match="too few bars"):
        music_loop.analysed(song(bars=1))


def test_only_16_bit_wavs_are_read(tmp_path: Path) -> None:
    path = tmp_path / "eight.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(1)
        stream.setframerate(RATE)
        stream.writeframes(bytes(10))
    with pytest.raises(ReplayError, match="not 16-bit"):
        music_loop.read_wav(path)


def test_a_loop_needs_music_after_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def short(command: list[str], **_options: object) -> None:
        music_loop.write_wav(Path(command[-1]), np.zeros((10, 2), np.float32), 48000)

    music = write(tmp_path / "song.wav", song(rate=48000), 48000)
    analysis = music_loop.analysed(song())
    fit = music_loop.fitted(analysis, 16.0)
    monkeypatch.setattr(subprocess, "run", short)
    monkeypatch.setattr(music_loop, "decoded", lambda *_a, **_k: np.zeros((48000, 2), np.float32))
    with pytest.raises(ReplayError, match="Nothing follows the loop's end"):
        music_loop.rendered(music, analysis, fit, 16.0, offset=0.0, work=tmp_path / "w",
                            ffmpeg="ffmpeg", rubberband="rubberband")  # fmt: skip
