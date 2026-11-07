from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_check, cover_song
from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, ffmpeg
from replay.cover_check import Result, Stems
from replay.cover_config import CoverConfig, parse_cover_config
from replay.cover_video import Cue

Floats = NDArray[np.float64]


def tone(seconds: float, *, hz: float = 1000.0, amp: float = 0.1) -> Floats:
    return amp * np.sin(2 * np.pi * hz * np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE)


def silence(seconds: float) -> Floats:
    return np.zeros(int(seconds * SAMPLE_RATE))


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


def test_sound_runs_find_each_sound() -> None:
    levels = np.r_[np.full(50, -90.0), np.full(50, -20.0), np.full(50, -90.0), np.full(50, -20.0)]
    levels = np.r_[levels, np.full(50, -90.0)]
    assert cover_check.sound_runs(levels) == [(50, 100), (150, 200)]


def test_sound_runs_include_a_sound_already_playing_at_the_start() -> None:
    levels = np.r_[np.full(50, -20.0), np.full(50, -90.0)]
    assert cover_check.sound_runs(levels) == [(0, 50)]


def test_buried_rules_pass_a_voice_well_above_the_backing() -> None:
    voice = np.r_[silence(0.5), tone(1.0, amp=0.1), silence(0.5)]
    backing = np.r_[silence(0.5), tone(1.0, amp=0.01), silence(0.5)]
    note, end = cover_check.buried_rules(voice, backing, lead=voice)
    assert note.passed is True
    assert note.value == pytest.approx(20.0, abs=0.1)
    assert end.passed is True
    assert end.value == pytest.approx(20.0, abs=0.1)
    assert note.at == 0.49


def test_buried_rules_fail_a_voice_close_to_the_backing() -> None:
    voice = np.r_[silence(0.5), tone(1.0, amp=0.1), silence(0.5)]
    backing = np.r_[silence(0.5), tone(1.0, amp=0.05), silence(0.5)]
    note, end = cover_check.buried_rules(voice, backing, lead=voice)
    assert note.passed is False
    assert note.value == pytest.approx(6.0, abs=0.1)
    assert end.passed is False


def test_buried_rules_fail_only_the_end_when_a_note_fades_into_the_backing() -> None:
    voice = np.r_[silence(0.5), tone(1.0, amp=0.2), tone(0.75, amp=0.06), silence(0.5)]
    backing = np.r_[silence(0.5), tone(1.75, amp=0.03), silence(0.5)]
    note, end = cover_check.buried_rules(voice, backing, lead=voice)
    assert note.passed is True
    assert note.value == pytest.approx(12.0, abs=0.5)
    assert end.passed is False
    assert end.value == pytest.approx(6.0, abs=0.5)


def test_note_margins_refuse_a_lead_without_a_long_sound() -> None:
    voice = np.r_[silence(1.0), tone(0.05), silence(1.0)]
    with pytest.raises(ReplayError, match="long enough"):
        cover_check.note_margins(voice, voice, lead=voice)


def test_line_spread_rule_passes_level_lines() -> None:
    voice = np.r_[tone(1.0), tone(1.0)]
    result = cover_check.line_spread_rule(voice, lines=[(0.0, 1.0), (1.0, 2.0)])
    assert result.passed is True
    assert result.value == pytest.approx(0.0, abs=0.01)


def test_line_spread_rule_fails_a_line_louder_than_the_others() -> None:
    voice = np.r_[tone(1.0), tone(1.0, amp=0.2)]
    result = cover_check.line_spread_rule(voice, lines=[(0.0, 1.0), (1.0, 2.0)])
    assert result.passed is False
    assert result.value == pytest.approx(6.02, abs=0.01)


def test_opening_rule_fails_a_line_that_starts_soft() -> None:
    voice = np.r_[silence(0.5), tone(0.3, amp=0.03), tone(1.5, amp=0.1), silence(0.5)]
    result = cover_check.opening_rule(voice, lines=[(0.5, 2.3)])
    assert result.passed is False
    assert result.value == pytest.approx(-10.5, abs=0.2)
    assert result.at == 0.5


def test_opening_rule_passes_a_line_that_starts_at_its_level() -> None:
    voice = np.r_[silence(0.5), tone(1.8, amp=0.1), silence(0.5)]
    result = cover_check.opening_rule(voice, lines=[(0.5, 2.3)])
    assert result.passed is True
    assert result.value == pytest.approx(0.0, abs=0.01)


def test_opening_rule_refuses_lines_without_sound() -> None:
    voice = np.r_[silence(0.5), tone(0.5), silence(5.0)]
    with pytest.raises(ReplayError, match="No lyric line"):
        cover_check.opening_rule(voice, lines=[(4.0, 5.0)])


def test_peak_rule_passes_the_limiter_level() -> None:
    assert cover_check.peak_rule(0.84).passed is True


def test_peak_rule_fails_above_the_limiter() -> None:
    assert cover_check.peak_rule(0.9).passed is False


def test_read_peak_sees_a_peak_on_one_channel(tmp_path: Path) -> None:
    stereo = np.array([0.1, 0.0, 0.9, 0.0, -0.2, 0.0], dtype=np.float32)
    path = tmp_path / "stereo.wav"
    ffmpeg(
        "-f",
        "f32le",
        "-ar",
        "44100",
        "-ac",
        "2",
        "-i",
        "-",
        "-c:a",
        "pcm_f32le",
        str(path),
        stdin=stereo.tobytes(),
    )
    assert cover_check.read_peak(path) == pytest.approx(0.9, abs=1e-6)


def test_dynamics_rule_passes_an_unchanged_voice() -> None:
    dry = np.r_[tone(1.0, amp=0.02), tone(1.0, amp=0.1), tone(1.0, amp=0.5)]
    result = cover_check.dynamics_rule(dry, dry=dry)
    assert result.passed is True
    assert result.value == 0.0


def test_dynamics_rule_fails_a_flattened_voice() -> None:
    dry = np.r_[tone(1.0, amp=0.1), tone(1.0, amp=0.5)]
    result = cover_check.dynamics_rule(tone(2.0, amp=0.2), dry=dry)
    assert result.passed is False
    assert result.value == pytest.approx(14.0, abs=0.1)


def test_top_lift_rule_passes_an_unchanged_voice() -> None:
    dry = tone(1.0, hz=500.0) + tone(1.0, hz=7000.0)
    result = cover_check.top_lift_rule(dry, dry=dry)
    assert result.passed is True
    assert result.value == 0.0


def test_top_lift_rule_fails_a_raised_top() -> None:
    dry = tone(1.0, hz=500.0) + tone(1.0, hz=7000.0)
    voice = tone(1.0, hz=500.0) + tone(1.0, hz=7000.0, amp=0.2)
    result = cover_check.top_lift_rule(voice, dry=dry)
    assert result.passed is False
    assert result.value == pytest.approx(6.02, abs=0.01)


def test_backing_top_rule_passes_a_kept_top() -> None:
    source = tone(1.0, hz=500.0) + tone(1.0, hz=10000.0)
    result = cover_check.backing_top_rule(source, source=source)
    assert result.passed is True
    assert result.value == 0.0


def test_backing_top_rule_fails_a_lost_top() -> None:
    source = tone(1.0, hz=500.0) + tone(1.0, hz=10000.0)
    backing = tone(1.0, hz=500.0) + tone(1.0, hz=10000.0, amp=0.05)
    result = cover_check.backing_top_rule(backing, source=source)
    assert result.passed is False
    assert result.value == pytest.approx(6.02, abs=0.01)


def test_tilt_rule_passes_an_unchanged_line() -> None:
    dry = tone(1.0, hz=1800.0) + tone(1.0, hz=3000.0)
    times = np.arange(101) / 100
    result = cover_check.tilt_rule(dry, dry=dry, times=times, lines=[(0.0, 1.0)])
    assert result.passed is True
    assert result.value == pytest.approx(0.0, abs=0.01)


def test_tilt_rule_fails_a_line_reshaped_around_two_kilohertz() -> None:
    dry = tone(1.0, hz=1800.0) + tone(1.0, hz=3000.0)
    lead = tone(1.0, hz=1800.0, amp=0.05) + tone(1.0, hz=3000.0)
    times = np.arange(101) / 100
    result = cover_check.tilt_rule(lead, dry=dry, times=times, lines=[(0.0, 1.0)])
    assert result.passed is False
    assert result.value == pytest.approx(6.02, abs=0.01)
    assert result.at == 0.0


def test_squeeze_rule_passes_a_voice_at_its_own_speed() -> None:
    result = cover_check.squeeze_rule(dry=tone(1.0), times=np.arange(101) / 100)
    assert result.passed is True
    assert result.value == pytest.approx(1.0, abs=1e-6)


def test_squeeze_rule_passes_the_tuners_own_limit() -> None:
    result = cover_check.squeeze_rule(dry=tone(1.0), times=np.arange(101, dtype=np.float64) * 0.008)
    assert result.passed is True


def test_squeeze_rule_fails_a_squeezed_sound() -> None:
    result = cover_check.squeeze_rule(dry=tone(1.0), times=np.arange(101, dtype=np.float64) * 0.005)
    assert result.passed is False
    assert result.value == pytest.approx(0.5, abs=1e-6)


def test_shift_lag_rule_passes_a_shift_on_its_note() -> None:
    curve = np.r_[np.zeros(100), np.ones(100)]
    assert cover_check.shift_lag_rule(curve.copy(), curve=curve) == Result(
        "shift_lag", 0.0, 20.0, True
    )


def test_shift_lag_rule_fails_a_shift_arriving_early() -> None:
    curve = np.r_[np.zeros(100), np.ones(100)]
    shift = np.r_[np.zeros(90), np.ones(110)]
    assert cover_check.shift_lag_rule(shift, curve=curve) == Result("shift_lag", 100.0, 20.0, False)


def test_shift_lag_rule_fails_a_shift_arriving_late() -> None:
    curve = np.r_[np.zeros(100), np.ones(100)]
    shift = np.r_[np.zeros(110), np.ones(90)]
    assert cover_check.shift_lag_rule(shift, curve=curve) == Result("shift_lag", 100.0, 20.0, False)


def test_shift_lag_rule_passes_when_nothing_moved() -> None:
    assert cover_check.shift_lag_rule(np.zeros(200), curve=np.zeros(200)) == Result(
        "shift_lag", 0.0, 20.0, True
    )


def test_measured_shift_reads_the_change_and_drops_an_octave_slip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    times = np.arange(16000) / 16000
    low = 0.5 * np.sin(2 * np.pi * 220.0 * times)
    high = 0.5 * np.sin(2 * np.pi * 220.0 * 2 ** (1 / 12) * times)
    octave = 0.5 * np.sin(2 * np.pi * 440.0 * times[:8000])
    stems = {"same.wav": low, "up.wav": high, "octave.wav": octave}
    monkeypatch.setattr(cover_check, "read_mono", lambda path, rate: stems[path.name])
    moved = cover_check.measured_shift(Path("up.wav"), dry=Path("same.wav"))
    assert np.nanmedian(moved) == pytest.approx(1.0, abs=0.01)
    assert len(moved) == 94
    slipped = cover_check.measured_shift(Path("octave.wav"), dry=Path("same.wav"))
    assert np.isnan(slipped[10:40]).all()
    assert len(slipped) == 44


def test_read_curve_refuses_a_plan_without_one(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text('{"notes": []}', encoding="utf-8")
    with pytest.raises(ReplayError, match="the plan has no curve"):
        cover_check.read_curve(plan)


def test_timing_rule_passes_sounds_close_to_the_guide() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    guide = np.r_[silence(0.53), tone(0.5), silence(1.0)]
    result = cover_check.timing_rule(lead, guide=guide, lines=[(0.5, 1.0)])
    assert result.passed is True
    assert result.value == pytest.approx(30.0, abs=10.0)


def test_timing_rule_fails_sounds_away_from_the_guide() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    guide = np.r_[silence(0.6), tone(0.5), silence(1.0)]
    result = cover_check.timing_rule(lead, guide=guide, lines=[(0.5, 1.0)])
    assert result.passed is False
    assert result.value == pytest.approx(100.0, abs=10.0)
    assert result.at == 0.5


def test_timing_rule_skips_a_line_without_sound() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(2.0)]
    guide = np.r_[silence(0.5), tone(0.5), silence(2.0)]
    result = cover_check.timing_rule(lead, guide=guide, lines=[(0.5, 1.0), (2.0, 2.5)])
    assert result.passed is True
    assert result.value == 0.0


def test_timing_rule_refuses_when_nothing_is_near_the_guide() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(3.0)]
    guide = np.r_[silence(3.0), tone(0.5), silence(0.5)]
    with pytest.raises(ReplayError, match="near the guide"):
        cover_check.timing_rule(lead, guide=guide, lines=[(0.5, 1.0)])


def test_caption_rules_pass_a_screen_slightly_ahead_of_its_voice() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    late, early, overlap = cover_check.caption_lead_rules(
        lead, lines=[(0.5, 1.0)], cue_spans=[(0.4, 0.9)], fps=24
    )
    assert late.passed is True
    assert late.value == pytest.approx(73.33, abs=0.01)
    assert early.passed is True
    assert overlap.passed is True


def test_caption_rules_fail_a_screen_on_the_voice_because_it_reads_late() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    late, early, _ = cover_check.caption_lead_rules(
        lead, lines=[(0.5, 1.0)], cue_spans=[(0.5, 0.9)], fps=24
    )
    assert late.passed is False
    assert late.value == pytest.approx(-10.0, abs=0.01)
    assert early.passed is True


def test_caption_rules_measure_the_screen_on_its_video_frame() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    late, _, _ = cover_check.caption_lead_rules(
        lead, lines=[(0.5, 1.0)], cue_spans=[(0.461, 0.9)], fps=24
    )
    assert late.value == pytest.approx(-10.0, abs=0.01)


def test_caption_rules_fail_a_screen_too_far_ahead() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    _, early, _ = cover_check.caption_lead_rules(
        lead, lines=[(0.5, 1.0)], cue_spans=[(0.2, 0.9)], fps=24
    )
    assert early.passed is False
    assert early.value == pytest.approx(281.67, abs=0.01)


def test_caption_rules_fail_two_screens_at_once() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(0.5), tone(0.5), silence(0.5)]
    _, _, overlap = cover_check.caption_lead_rules(
        lead, lines=[(0.5, 1.0), (1.5, 2.0)], cue_spans=[(0.4, 1.5), (1.4, 2.0)], fps=24
    )
    assert overlap.passed is False
    assert overlap.value == pytest.approx(0.1, abs=1e-9)


def test_caption_rules_refuse_lines_far_from_any_sound() -> None:
    lead = np.r_[silence(0.5), tone(0.5), silence(5.0)]
    with pytest.raises(ReplayError, match="near a sound"):
        cover_check.caption_lead_rules(lead, lines=[(4.0, 5.0)], cue_spans=[(3.9, 4.9)], fps=24)


def test_evaluate_passes_a_clean_mix_on_every_rule() -> None:
    voice = np.r_[silence(0.5), tone(1.0, amp=0.1), silence(0.5)]
    stems = Stems(
        voice=voice,
        backing=voice * 0.01,
        backing_source=voice * 0.01,
        lead=voice,
        guide=voice,
        dry=voice,
        shift=np.zeros(201),
        curve=np.zeros(201),
        times=np.arange(201) / 100,
        peak=0.5,
        lines=[(0.5, 1.5)],
        cue_spans=[(0.4, 1.4)],
        fps=24,
    )
    results = cover_check.evaluate(stems)
    assert [item.rule for item in results] == [
        "buried_note",
        "buried_end",
        "line_spread",
        "weak_opening",
        "peak",
        "lost_dynamics",
        "top_lift",
        "backing_top_loss",
        "processed_tilt",
        "squeezed_sound",
        "shift_lag",
        "timing",
        "caption_late",
        "caption_early",
        "caption_overlap",
    ]
    assert [item.rule for item in results if not item.passed] == []


def test_load_stems_reads_the_render_folder_and_leads_the_captions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    render = config.paths.render_dir
    render.mkdir()
    (render / "plan.json").write_text(
        '{"notes": [], "tune": 0.5, "out": [0.0, 0.01], "curve": [0.25, 0.5]}', encoding="utf-8"
    )
    monkeypatch.setattr(
        cover_check,
        "read_mono",
        lambda path: np.array([{"mix.vox.wav": 1.0, "lead.wav": 2.0}.get(path.name, 0.0)]),
    )
    monkeypatch.setattr(cover_check, "read_peak", lambda path: 0.5)
    monkeypatch.setattr(cover_check, "measured_shift", lambda tuned, dry: np.array([0.25]))
    monkeypatch.setattr(cover_check, "fitted_lines", lambda _: [(1.0, 2.0)])
    monkeypatch.setattr(cover_check, "read_cues", lambda _: [Cue(start=1.0, end=2.0, text="a")])
    stems = cover_check.load_stems(config)
    assert stems.voice.tolist() == [1.0]
    assert stems.lead.tolist() == [2.0]
    assert stems.times.tolist() == [0.0, 0.01]
    assert stems.curve.tolist() == [0.25, 0.5]
    assert stems.shift.tolist() == [0.25]
    assert stems.peak == 0.5
    assert stems.lines == [(1.0, 2.0)]
    assert stems.cue_spans == [(0.9, 2.0)]
    assert stems.fps == 24


def test_check_prints_every_rule_and_returns_on_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [Result("peak", 0.5, 0.85, True), Result("timing", 45.0, 60.0, True, 12.38)]
    monkeypatch.setattr(cover_check, "load_stems", lambda _: None)
    monkeypatch.setattr(cover_check, "evaluate", lambda _: results)
    cover_check.check(make_config(tmp_path))
    assert capsys.readouterr().out == (
        "ok   peak: 0.50 (limit 0.85)\nok   timing: 45.00 (limit 60) at 12.38s\n"
    )


def test_check_names_every_failed_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [
        Result("peak", 0.9, 0.85, False),
        Result("timing", 45.0, 60.0, True),
        Result("top_lift", 8.0, 3.0, False),
    ]
    monkeypatch.setattr(cover_check, "load_stems", lambda _: None)
    monkeypatch.setattr(cover_check, "evaluate", lambda _: results)
    with pytest.raises(ReplayError, match="The mix failed: peak, top_lift"):
        cover_check.check(make_config(tmp_path))
    assert capsys.readouterr().out.startswith("FAIL peak: 0.90 (limit 0.85)\n")


def test_the_check_stage_is_on_the_command_line() -> None:
    assert cover_song.STAGES["check"] is cover_check.check


def test_line_openings_measure_the_first_sound_of_each_line() -> None:
    voice = np.r_[silence(0.5), tone(0.25, hz=1000.0, amp=0.05), tone(1.0, hz=1000.0, amp=0.1)]
    [opening] = cover_check.line_openings(voice, lines=[(0.4, 1.75)])
    assert opening.line_start == 0.4
    assert opening.sound_start == pytest.approx(0.5, abs=0.02)
    assert opening.level == pytest.approx(-6.0, abs=1.0)


def test_line_timing_errors_pair_each_line_with_its_distance_from_the_guide() -> None:
    lead = np.r_[silence(0.5), tone(0.5, hz=1000.0, amp=0.1), silence(1.0)]
    guide = np.r_[silence(0.58), tone(0.5, hz=1000.0, amp=0.1), silence(0.92)]
    [(start, start_line), (stop, stop_line)] = cover_check.line_timing_errors(
        lead, guide=guide, lines=[(0.45, 1.1)]
    )
    assert start == pytest.approx(80.0, abs=20.0)
    assert stop == pytest.approx(80.0, abs=20.0)
    assert start_line == (0.45, 1.1)
    assert stop_line == (0.45, 1.1)
