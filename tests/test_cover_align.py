import json
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_align
from replay.bgm_separation import SeparationConfig
from replay.core import ReplayError
from replay.cover_config import CoverConfig, parse_cover_config
from replay.cover_pitch import VoiceFeatures


def make_config(root: Path) -> CoverConfig:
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
            "duration": 1.0,
            "align": {
                "coarse_guide_start": 10.0,
                "coarse_guide_seconds": 1.0,
                "guide_start": 20.0,
                "guide_seconds": 1.0,
                "song_offset_hint": 20.0,
                "fit_start": 0.0,
                "fit_stop": 9.0,
                "timing_start": 0.0,
                "syllable_spans": [],
                "rhythm_spans": [],
                "hold_spans": [],
                "anchors": [],
                "contour_spans": [],
            },
            "section": {"slope": 1.0, "intercept": 1.0, "pre_roll": 1.0, "length": 1.0},
            "mix": {
                "lifts": [],
                "lead_db": 0,
                "backing_db": 0,
                "master_db": 0,
                "fade_in": 1,
                "fade_out_start": 1,
                "fade_out": 1,
            },
            "dereverb": {"taps": 1, "window": 8, "hop": 4, "delay": 1},
            "captions": {"binary": "bin", "work_dir": "cap", "data_dir": "data"},
            "video": {"font": "f.ttc", "foreground_y": 1, "caption_center_y": 1, "fps": 24},
        },
        root=root,
    )


def varied_voice() -> VoiceFeatures:
    rng = np.random.default_rng(3)
    return VoiceFeatures(
        midi=(60.0 + (np.arange(60) // 5) % 12).astype(np.float64),
        bands=rng.normal(size=(8, 60)),
        energy=np.arange(60, dtype=np.float64),
    )


def test_active_frames_drop_the_quiet_part() -> None:
    energy = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    path = np.array([[0, 0], [2, 1], [4, 2]])
    assert cover_align.active_frames(energy, path).tolist() == [False, True, True]


def test_analyze_finds_the_transposition_and_offset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = make_config(tmp_path)
    calls: list[tuple[str, float, float | None]] = []

    def fake_read(
        path: Path, *, start: float = 0.0, seconds: float | None = None
    ) -> NDArray[np.float64]:
        calls.append((path.name, start, seconds))
        return np.zeros(1)

    def fake_features(_: NDArray[np.float64]) -> VoiceFeatures:
        return varied_voice()

    monkeypatch.setattr(cover_align, "read_wav_section", fake_read)
    monkeypatch.setattr(cover_align, "voice_features", fake_features)
    cover_align.analyze(config)
    saved = json.loads((tmp_path / "render/coarse-alignment.json").read_text(encoding="utf-8"))
    assert calls == [("a.wav", 0.0, None), ("g.wav", 10.0, 1.0)]
    assert saved["shift"] == 0
    assert saved["slope"] == pytest.approx(1.0)
    assert saved["intercept"] == pytest.approx(10.0)


def test_align_saves_what_tuning_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_config(tmp_path)

    def fake_read(
        _: Path, *, start: float = 0.0, seconds: float | None = None
    ) -> NDArray[np.float64]:
        return np.array([start, seconds or 0.0])

    def fake_features(_: NDArray[np.float64]) -> VoiceFeatures:
        return varied_voice()

    monkeypatch.setattr(cover_align, "read_wav_section", fake_read)
    monkeypatch.setattr(cover_align, "voice_features", fake_features)
    cover_align.align(config)
    loaded = cover_align.load_alignment(tmp_path / "render")
    assert loaded.path[:2].tolist() == [[0, 0], [1, 1]]
    assert loaded.guide_start == 20.0
    assert loaded.slope == pytest.approx(1.0)
    assert loaded.intercept == pytest.approx(20.0)
    assert loaded.acapella_midi[:1].tolist() == [60.0]
    assert loaded.guide_midi.shape == (60,)
    assert loaded.activity[-1] == 59.0
    assert "fit song=1.00000*x+20.000" in capsys.readouterr().out


def test_load_alignment_asks_for_the_align_stage(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Run the align stage first"):
        cover_align.load_alignment(tmp_path)


def test_separate_writes_the_mixture_minus_vocals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    separated: list[tuple[str, str, str]] = []
    written: list[tuple[str, list[list[float]]]] = []

    def fake_separate(source: Path, output: Path, config: SeparationConfig) -> None:
        separated.append((source.name, output.name, config.device))

    def fake_read(path: Path) -> tuple[NDArray[np.float64], int]:
        samples = [[1.0, 0.5]] if path.name == "m.wav" else [[0.25, 0.25]]
        return np.array(samples), 44100

    def fake_write(path: Path, audio: NDArray[np.float64]) -> None:
        written.append((path.name, audio.tolist()))

    monkeypatch.setattr(cover_align, "separate_vocals", fake_separate)
    monkeypatch.setattr(cover_align, "_read_wav", fake_read)
    monkeypatch.setattr(cover_align, "_write_wav", fake_write)
    cover_align.separate(make_config(tmp_path))
    assert separated == [("m.wav", "g.wav", "mps")]
    assert written == [("b.wav", [[0.75, 0.25]])]
