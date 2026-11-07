import json
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_verify
from replay.core import ReplayError
from replay.cover_config import CoverConfig, parse_cover_config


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
            "section": {"slope": 1, "intercept": 1, "pre_roll": 1, "length": 1},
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


def test_note_errors_read_the_moved_position_and_skip_unvoiced_notes() -> None:
    midi = np.array([np.nan, np.nan, 60.5, 60.5, np.nan, np.nan])
    times = np.array([0.02, 0.03, 0.04, 0.05, 0.0, 0.01])
    notes = [
        {"a": 0.0, "b": 1.0, "c": 60.0, "t": 60.0},
        {"a": 4.0, "b": 5.0, "c": 60.0, "t": 60.0},
    ]
    errors = cover_verify.note_errors(notes, midi=midi, times=times, tune=0.25)
    assert errors.tolist() == [0.25]


def test_best_lag_finds_the_shift() -> None:
    second = np.random.default_rng(2).normal(size=(4, 200))
    first = np.roll(second, -5, axis=1)
    assert cover_verify._best_lag(first, second, center=100) == 5


def test_best_lag_skips_windows_outside_the_guide() -> None:
    second = np.random.default_rng(2).normal(size=(4, 120))
    assert cover_verify._best_lag(second, second, center=60) == 0


def test_window_lags_report_milliseconds_per_second(monkeypatch: pytest.MonkeyPatch) -> None:
    bands = np.random.default_rng(2).normal(size=(4, 250))

    def fake_features(samples: NDArray[np.float64]) -> tuple[NDArray[np.float64], None]:
        return (np.roll(bands, int(samples[0]), axis=1), None)

    monkeypatch.setattr(cover_verify, "log_mel_features", fake_features)
    assert cover_verify.window_lags(np.array([-2.0]), np.array([0.0])) == [20, 20]


def test_plan_note_needs_an_object() -> None:
    with pytest.raises(ReplayError, match="must be an object"):
        cover_verify._plan_note(1)


def test_plan_note_needs_every_number() -> None:
    with pytest.raises(ReplayError, match="must have t"):
        cover_verify._plan_note({"a": 0, "b": 1, "c": 60})


def test_read_plan_returns_the_notes_and_times(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(
        json.dumps(
            {"notes": [{"a": 0, "b": 1, "c": 60, "t": 61, "s": 1}], "tune": 0.5, "out": [0.1, 0.2]}
        ),
        encoding="utf-8",
    )
    notes, tune, times = cover_verify.read_plan(path)
    assert notes == [{"a": 0.0, "b": 1.0, "c": 60.0, "t": 61.0}]
    assert tune == 0.5
    assert times.tolist() == [0.1, 0.2]


def test_read_plan_asks_for_the_tune_stage(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Run the tune stage first"):
        cover_verify.read_plan(tmp_path / "plan.json")


def test_read_plan_rejects_a_partial_plan(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    path.write_text('{"notes": [], "tune": 1}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must have notes, tune and out"):
        cover_verify.read_plan(path)


def test_verify_prints_pitch_and_lag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    render = tmp_path / "render"
    render.mkdir()
    (render / "plan.json").write_text(
        json.dumps(
            {
                "notes": [{"a": 0, "b": 1, "c": 60.5, "t": 60}],
                "tune": 0.0,
                "out": [0.0, 0.01],
            }
        ),
        encoding="utf-8",
    )
    read: list[tuple[str, int]] = []

    def fake_read(path: Path, rate: int) -> NDArray[np.float64]:
        read.append((path.name, rate))
        return np.zeros(1)

    def fake_yin(_: NDArray[np.float64]) -> NDArray[np.float64]:
        return np.array([440.0, 440.0])

    def fake_midi(_: NDArray[np.float64]) -> NDArray[np.float64]:
        return np.array([60.125, 60.125])

    def fake_lags(_: NDArray[np.float64], __: NDArray[np.float64]) -> list[int]:
        return [10, -30, 20]

    monkeypatch.setattr(cover_verify, "read_mono", fake_read)
    monkeypatch.setattr(cover_verify, "yin", fake_yin)
    monkeypatch.setattr(cover_verify, "to_midi", fake_midi)
    monkeypatch.setattr(cover_verify, "window_lags", fake_lags)
    cover_verify.verify(make_config(tmp_path))
    assert read == [("lead.wav", 16000), ("guide-sec.wav", 16000)]
    assert capsys.readouterr().out == (
        "before: mean abs 0.500, within 25c 0%\n"
        "lead: median +0.125, mean abs 0.125, within 25c 100%, n=1\n"
        "one second window lag ms [10, -30, 20]\n"
        "median abs lag 20 ms\n"
    )


def test_verify_needs_a_voiced_note(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    render = tmp_path / "render"
    render.mkdir()
    (render / "plan.json").write_text(
        json.dumps(
            {"notes": [{"a": 0, "b": 1, "c": 60, "t": 60}], "tune": 0.0, "out": [0.0, 0.01]}
        ),
        encoding="utf-8",
    )

    def fake_read(_: Path, __: int) -> NDArray[np.float64]:
        return np.zeros(16000)

    monkeypatch.setattr(cover_verify, "read_mono", fake_read)
    with pytest.raises(ReplayError, match="no voiced note"):
        cover_verify.verify(make_config(tmp_path))
