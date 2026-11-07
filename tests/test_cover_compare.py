import json
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_compare
from replay.core import ReplayError
from replay.cover_compare import Plan


def tone(midi: float, *, rate: int, seconds: float = 1.0) -> NDArray[np.float64]:
    times = np.arange(int(rate * seconds)) / rate
    frequency = 440.0 * 2 ** ((midi - 69) / 12)
    phase = 2 * np.pi * frequency * times
    return 0.2 * (np.sin(phase) + np.sin(2 * phase) + np.sin(3 * phase))


def plain_plan(*, out: list[float], curve: list[float], notes: list[tuple[int, int]]) -> Plan:
    return Plan(
        notes=frozenset(notes),
        out=np.array(out),
        curve=np.array(curve),
        slope=1.0,
        intercept=0.0,
    )


def write_plan(path: Path, **fields: object) -> None:
    plan = {
        "notes": [{"a": 0, "b": 3, "c": 60.0, "t": 60}],
        "tune": 0.5,
        "out": [0.0, 0.01, 0.02, 0.03],
        "curve": [0.0, 0.0, 0.0, 0.0],
        "sl": 1.0,
        "ic": 0.0,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**plan, **fields}), encoding="utf-8")


def write_config(root: Path) -> Path:
    config = {
        "paths": {
            "source_video": "s.mp4",
            "acapella_stem": "a.wav",
            "guide_stem": "g.wav",
            "mixture_stem": "m.wav",
            "backing_stem": "b.wav",
            "render_dir": "after",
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
    }
    path = root / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_read_compare_plan_reads_notes_curve_and_clock(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    write_plan(path, sl=0.5, ic=2.0)
    plan = cover_compare.read_compare_plan(path)
    assert plan.notes == frozenset({(0, 3)})
    assert plan.curve.tolist() == [0.0, 0.0, 0.0, 0.0]
    assert (plan.slope, plan.intercept) == (0.5, 2.0)


def test_read_compare_plan_needs_the_curve_and_clock(tmp_path: Path) -> None:
    path = tmp_path / "plan.json"
    write_plan(path, curve="none")
    with pytest.raises(ReplayError, match="curve, sl and ic"):
        cover_compare.read_compare_plan(path)


def test_changed_runs_finds_each_run_up_to_the_edges() -> None:
    changed = np.array([True, False, False, True, True])
    assert cover_compare.changed_runs(changed) == [(0, 1), (3, 5)]


def test_plan_changes_names_every_moved_span_and_note() -> None:
    before = plain_plan(
        out=[0.0, 0.0, 0.0, 0.0], curve=[0.0, 0.0, 0.0, 0.0], notes=[(0, 1), (2, 3)]
    )
    after = plain_plan(
        out=[0.0, 0.03, 0.0, 0.0], curve=[0.0, 0.0, 0.5, 0.0], notes=[(0, 1), (2, 2)]
    )
    assert cover_compare.plan_changes(before, after) == [
        "timing 0.01-0.02 s moved up to 0.030 s",
        "shift 0.02-0.03 s changed up to 0.50 st",
        "notes only before [(2, 3)]",
        "notes only after [(2, 2)]",
    ]


def test_plan_changes_ignores_what_stays_under_the_limits() -> None:
    before = plain_plan(out=[0.0, 0.0], curve=[0.0, 0.0], notes=[(0, 1)])
    after = plain_plan(out=[0.004, 0.0], curve=[0.09, 0.0], notes=[(0, 1)])
    assert cover_compare.plan_changes(before, after) == [
        "notes only before []",
        "notes only after []",
    ]


def test_plan_changes_refuses_plans_of_another_source() -> None:
    before = plain_plan(out=[0.0], curve=[0.0], notes=[])
    after = plain_plan(out=[0.0, 0.0], curve=[0.0, 0.0], notes=[])
    with pytest.raises(ReplayError, match="same source"):
        cover_compare.plan_changes(before, after)


def test_harmonic_pitch_reads_a_tone_it_is_given_a_wrong_base_for() -> None:
    samples = tone(65.0, rate=44100)
    assert round(cover_compare.harmonic_pitch(samples, time=0.5, base=64.0), 1) == 65.0


def test_level_db_reads_the_level_of_a_full_scale_square() -> None:
    assert round(cover_compare.level_db(np.ones(44100), time=0.5), 1) == 0.0


def test_window_refuses_a_time_outside_the_audio() -> None:
    with pytest.raises(ReplayError, match=r"2\.00 s is outside the audio"):
        cover_compare.level_db(np.ones(44100), time=2.0)


def test_consonant_band_drops_when_the_band_has_nothing() -> None:
    times = np.arange(44100) / 44100
    inside = np.sin(2 * np.pi * 2500 * times)
    outside = np.sin(2 * np.pi * 500 * times)
    assert round(cover_compare.consonant_band_db(inside, time=0.5)) == -10
    assert round(cover_compare.consonant_band_db(outside, time=0.5)) == -119


def test_passage_base_reads_the_voice_of_the_span() -> None:
    assert round(cover_compare.passage_base(tone(65.0, rate=16000), span=(0.2, 0.6)), 0) == 65


def test_passage_base_refuses_a_span_without_voice() -> None:
    with pytest.raises(ReplayError, match=r"No voice in 0\.00-0\.50 s"):
        cover_compare.passage_base(np.zeros(16000), span=(0.0, 0.5))


def test_passage_base_reads_a_span_shorter_than_a_pitch_frame() -> None:
    assert round(cover_compare.passage_base(tone(65.0, rate=16000), span=(0.2, 0.22)), 0) == 65


def test_passage_base_refuses_a_span_outside_the_audio() -> None:
    with pytest.raises(ReplayError, match=r"2\.00-2\.10 s is outside the audio"):
        cover_compare.passage_base(np.zeros(16000), span=(2.0, 2.1))


def test_source_time_finds_the_closest_frame_where_the_map_steps_back() -> None:
    plan = plain_plan(out=[0.0, 0.1, 0.2, 0.15, 0.25], curve=[], notes=[])
    assert cover_compare.source_time(plan, time=0.24) == 0.04
    assert cover_compare.source_time(plan, time=0.16) == 0.03


def test_passage_rows_read_the_song_on_its_own_clock() -> None:
    plan = Plan(
        notes=frozenset(),
        out=np.zeros(1),
        curve=np.zeros(1),
        slope=1.0,
        intercept=0.5,
    )
    quiet = np.zeros(44100)
    song = np.r_[np.zeros(22050), tone(65.0, rate=44100, seconds=0.5)]
    rows = cover_compare.passage_rows(
        before=quiet, after=quiet, song=song, plan=plan, span=(0.2, 0.22), base=65.0
    )
    assert len(rows) == 1
    assert rows[0].startswith(" 0.20   0.00 |")
    assert rows[0].split("|")[1].split()[2] == "65.00"


def test_main_prints_changes_and_the_passage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_plan(tmp_path / "before" / "plan.json")
    write_plan(tmp_path / "after" / "plan.json", curve=[0.0, 0.0, 0.5, 0.0])
    monkeypatch.setattr(
        cover_compare, "read_mono", lambda path, rate: tone(65.0, rate=rate, seconds=0.5)
    )
    code = cover_compare.main(
        [
            str(tmp_path / "before"),
            "--config",
            str(write_config(tmp_path)),
            "--span",
            "0.2",
            "0.22",
        ]
    )
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[:5] == [
        "shift 0.02-0.03 s changed up to 0.50 st",
        "notes only before []",
        "notes only after []",
        "lead source | pitch before after song | level before after song | band before after song",
        "== 0.20-0.22",
    ]
    assert len(lines) == 6


def test_main_reports_a_missing_lead(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_plan(tmp_path / "before" / "plan.json")
    write_plan(tmp_path / "after" / "plan.json")
    code = cover_compare.main([str(tmp_path / "before"), "--config", str(write_config(tmp_path))])
    assert code == 1
    assert "lead.wav" in capsys.readouterr().err


def test_main_reports_a_missing_plan(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cover_compare.main([str(tmp_path / "before"), "--config", str(write_config(tmp_path))])
    assert code == 1
    assert "Run the tune stage first" in capsys.readouterr().err
