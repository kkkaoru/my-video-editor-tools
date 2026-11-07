"""The sound of the mix, measured through the real ffmpeg graph on synthetic tones."""

from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_mix
from replay.cover_audio import SAMPLE_RATE, read_mono, write_mono
from replay.cover_config import CoverConfig, parse_cover_config

Floats = NDArray[np.float64]


def make_config(root: Path, *, duration: float, lifts: list[list[float]]) -> CoverConfig:
    return parse_cover_config(
        {
            "paths": {
                "source_video": "s.mp4",
                "acapella_stem": "a.wav",
                "guide_stem": "g.wav",
                "mixture_stem": "m.wav",
                "backing_stem": "b.wav",
                "render_dir": "render",
                "output_video": "v.mp4",
            },
            "lyrics": ["line"],
            "duration": duration,
            "align": {
                "coarse_guide_start": 1,
                "coarse_guide_seconds": 1,
                "guide_start": 1,
                "guide_seconds": 1,
                "song_offset_hint": 1,
                "fit_start": 1,
                "fit_stop": 1,
                "timing_start": 1,
                "syllable_spans": [],
                "rhythm_spans": [],
                "hold_spans": [],
                "anchors": [],
                "contour_spans": [],
            },
            "section": {"slope": 0.8, "intercept": 40.0, "pre_roll": 1.0, "length": 10.0},
            "mix": {
                "lifts": lifts,
                "lead_db": 0.0,
                "backing_db": 0.0,
                "master_db": 0.0,
                "fade_in": 0.01,
                "fade_out_start": duration - 0.01,
                "fade_out": 0.01,
            },
            "dereverb": {"taps": 1, "window": 8, "hop": 4, "delay": 1},
            "captions": {"binary": "bin", "work_dir": "cap", "data_dir": "data"},
            "video": {"font": "f.ttc", "foreground_y": 1, "caption_center_y": 1, "fps": 24},
        },
        root=root,
    )


def tone(hz: float, db: float, seconds: float) -> Floats:
    positions = np.arange(int(seconds * SAMPLE_RATE))
    samples: Floats = 10 ** (db / 20) * np.sin(2 * np.pi * hz * positions / SAMPLE_RATE)
    return samples


def run_mix(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    voice: Floats,
    backing: Floats,
    clauses: list[tuple[float, float]],
    lifts: list[list[float]] | None = None,
) -> Path:
    """Mix the two stems for real; only the wait for ffmpeg's occasional hang is shortened."""

    def fake_lines(_: CoverConfig) -> list[tuple[float, float]]:
        return clauses

    monkeypatch.setattr(cover_mix, "fitted_lines", fake_lines)
    monkeypatch.setattr(cover_mix, "MIX_TIMEOUT_SECONDS", 5.0)
    render = root / "render"
    render.mkdir()
    write_mono(render / "lead.wav", voice)
    write_mono(render / "oke-sec.wav", backing)
    duration = len(voice) / SAMPLE_RATE
    cover_mix.mix(make_config(root, duration=duration, lifts=lifts or []))
    return render


def stem(path: Path) -> Floats:
    """One channel's worth of a stereo stem: ``read_mono`` folds stereo 3 dB up."""
    samples: Floats = read_mono(path) / 2**0.5
    return samples


def level(samples: Floats, *, start: float, stop: float) -> float:
    piece = samples[int(start * SAMPLE_RATE) : int(stop * SAMPLE_RATE)]
    return round(float(10 * np.log10((piece**2).mean())), 1)


def tone_level(samples: Floats, *, hz: float, start: float, stop: float) -> float:
    """Level of one frequency, so stems with several tones can be read separately."""
    piece = samples[int(start * SAMPLE_RATE) : int(stop * SAMPLE_RATE)]
    positions = np.arange(len(piece))
    wave = np.exp(-2j * np.pi * hz * positions / SAMPLE_RATE)
    return round(float(20 * np.log10(np.abs(np.dot(piece, wave)) * 2 / len(piece) / 2**0.5)), 1)


def test_the_voice_keeps_its_soft_to_loud_range(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fast compressor halved this range and lifted consonants by up to 10 dB."""
    voice = np.concatenate((tone(1000, -36, 1.0), tone(1000, -12, 1.0), tone(1000, -36, 1.0)))
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=voice,
        backing=tone(100, -40, 3.0),
        clauses=[(0.0, 3.0)],
    )
    vox = stem(render / "mix.vox.wav")
    soft = level(vox, start=0.2, stop=0.8)
    assert level(vox, start=1.2, stop=1.8) - soft == pytest.approx(24.0, abs=0.2)
    assert level(vox, start=2.2, stop=2.8) == soft


def test_the_voice_eq_never_lifts_the_tinny_bands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Lifts at 3 and 9 kHz made a voice already sharp around 1.7 and 5 kHz sound distorted."""
    voice = np.concatenate(
        (tone(1700, -20, 1.0), tone(3000, -20, 1.0), tone(5000, -20, 1.0), tone(9000, -20, 1.0))
    )
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=voice,
        backing=tone(100, -60, 4.0),
        clauses=[(0.0, 4.0)],
    )
    vox = stem(render / "mix.vox.wav")
    assert tone_level(vox, hz=1700, start=0.2, stop=0.8) <= -23.0
    assert tone_level(vox, hz=3000, start=1.2, stop=1.8) <= -23.0
    assert tone_level(vox, hz=5000, start=2.2, stop=2.8) <= -23.0
    assert tone_level(vox, hz=9000, start=3.2, stop=3.8) <= -23.0


def test_a_clean_voice_comes_out_without_distortion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=tone(1000, -8, 2.0),
        backing=np.zeros(2 * SAMPLE_RATE),
        clauses=[(0.0, 2.0)],
    )
    piece = stem(render / "mix.wav")[SAMPLE_RATE // 2 : SAMPLE_RATE // 2 + SAMPLE_RATE]
    spectrum = np.abs(np.fft.rfft(piece * np.hanning(len(piece)))) ** 2
    around = np.arange(len(spectrum))
    outside = spectrum[np.abs(around - 1000) > 20].sum()
    assert 10 * np.log10(outside / spectrum.sum()) < -60.0


def test_a_hot_mix_stays_under_the_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=tone(1000, -2, 2.0),
        backing=tone(100, -2, 2.0),
        clauses=[(0.0, 2.0)],
    )
    mixed = stem(render / "mix.wav")
    assert np.abs(mixed).max() < 0.86


def test_lyric_lines_come_out_level_and_keep_the_total(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Whole-song level must not swing, so a soft and a loud line meet at their mean."""
    voice = np.concatenate((tone(1000, -22, 2.0), tone(1000, -18, 2.0), tone(1000, -20, 2.0)))
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=voice,
        backing=tone(100, -50, 6.0),
        clauses=[(0.0, 2.0), (2.0, 4.0), (4.0, 6.0)],
    )
    vox = stem(render / "mix.vox.wav")
    assert level(vox, start=0.3, stop=1.7) == pytest.approx(-23.8, abs=0.2)
    assert level(vox, start=2.3, stop=3.7) == pytest.approx(-23.8, abs=0.2)
    assert level(vox, start=4.3, stop=5.7) == pytest.approx(-23.8, abs=0.2)
    mixed = stem(render / "mix.wav")
    assert level(mixed, start=0.3, stop=1.7) == pytest.approx(
        level(mixed, start=2.3, stop=3.7), abs=0.2
    )


def test_nothing_moves_inside_a_lyric_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    voice = np.concatenate((tone(1000, -24, 1.5), tone(1000, -16, 0.5), tone(1000, -20, 2.0)))
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=voice,
        backing=tone(100, -50, 4.0),
        clauses=[(0.0, 2.0), (2.0, 4.0)],
    )
    vox = stem(render / "mix.vox.wav")
    inside = level(vox, start=1.6, stop=1.9) - level(vox, start=0.3, stop=1.2)
    assert round(inside, 1) == 8.0


def test_a_soft_voice_still_ducks_the_backing_voice_band_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The backing coming back on a line's soft end is what buried the end of a word."""
    backing = tone(100, -26, 3.0) + tone(1000, -26, 3.0) + tone(9000, -26, 3.0)
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=np.concatenate((np.zeros(SAMPLE_RATE), tone(1500, -40, 2.0))),
        backing=backing,
        clauses=[(0.0, 3.0)],
    )
    oke = stem(render / "mix.oke.wav")
    without = tone_level(oke, hz=1000, start=0.4, stop=0.9)
    under = tone_level(oke, hz=1000, start=1.6, stop=2.8)
    assert under - without < -3.0
    assert tone_level(oke, hz=100, start=1.6, stop=2.8) == pytest.approx(
        tone_level(oke, hz=100, start=0.4, stop=0.9), abs=0.2
    )
    assert tone_level(oke, hz=9000, start=1.6, stop=2.8) == pytest.approx(
        tone_level(oke, hz=9000, start=0.4, stop=0.9), abs=0.2
    )


def test_the_backing_keeps_its_top_above_the_rest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The harp and the song's top went missing once."""
    backing = tone(100, -26, 2.0) + tone(9000, -26, 2.0)
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=np.zeros(2 * SAMPLE_RATE),
        backing=backing,
        clauses=[(0.0, 2.0)],
    )
    oke = stem(render / "mix.oke.wav")
    top = tone_level(oke, hz=9000, start=0.4, stop=1.6)
    bottom = tone_level(oke, hz=100, start=0.4, stop=1.6)
    assert top - bottom == pytest.approx(2.0, abs=0.2)


def test_a_line_with_surplus_raises_the_backing_only_a_little() -> None:
    """Raising the backing 3 dB under a loud line covered the top of the voice."""
    voice = np.concatenate((tone(1000, -30, 2.0), tone(1000, -30, 2.0), tone(1000, -6, 2.0)))
    gains = cover_mix.backing_gains(
        voice,
        tone(1000, -40, 6.0),
        clauses=[(0.0, 2.0), (2.0, 4.0), (4.0, 6.0)],
        voice_gains=(0.0, 0.0, 0.0),
    )
    assert gains == (-3.0, -3.0, 1.5)


def test_a_marked_opening_rises_and_the_rest_stays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=tone(1000, -20, 4.0),
        backing=tone(100, -50, 4.0),
        clauses=[(0.0, 4.0)],
        lifts=[[1.0, 2.0]],
    )
    vox = stem(render / "mix.vox.wav")
    outside = level(vox, start=0.3, stop=0.8)
    assert level(vox, start=1.2, stop=1.8) - outside == pytest.approx(3.0, abs=0.1)
    assert level(vox, start=2.2, stop=3.5) == outside


def test_overlapping_marks_add_up_for_a_softer_syllable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    render = run_mix(
        tmp_path,
        monkeypatch,
        voice=tone(1000, -20, 4.0),
        backing=tone(100, -50, 4.0),
        clauses=[(0.0, 4.0)],
        lifts=[[1.0, 3.0], [1.5, 2.5]],
    )
    vox = stem(render / "mix.vox.wav")
    outside = level(vox, start=0.3, stop=0.8)
    assert level(vox, start=1.15, stop=1.35) - outside == pytest.approx(3.0, abs=0.1)
    assert level(vox, start=1.7, stop=2.3) - outside == pytest.approx(6.0, abs=0.1)
