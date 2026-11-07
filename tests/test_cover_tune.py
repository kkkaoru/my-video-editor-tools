import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_tune
from replay.core import ReplayError
from replay.cover_align import Alignment
from replay.cover_config import CoverConfig, DereverbSettings, parse_cover_config
from replay.cover_tune import GuideKey, Note, VoiceTiming
from replay.cover_vocal import VocalFix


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
                "timing_start": 0.0,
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


C_MAJOR = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))


def test_guide_key_finds_the_tuning_and_major_scale() -> None:
    guide = np.array([60.1, 62.1, 64.1, 65.1, 67.1, 69.1, 71.1, np.nan])
    key = cover_tune.guide_key(guide)
    assert key.tune == pytest.approx(0.1)
    assert key.root == 0
    assert key.scale == (0, 2, 4, 5, 7, 9, 11)


def test_guide_key_needs_voiced_frames() -> None:
    with pytest.raises(ReplayError, match="no voiced frames"):
        cover_tune.guide_key(np.array([np.nan]))


def test_nearest_scale_prefers_the_closer_note() -> None:
    assert cover_tune.nearest_scale(63.4, C_MAJOR.scale) == 64


def test_nearest_scale_takes_the_lower_note_on_a_tie() -> None:
    assert cover_tune.nearest_scale(61.0, C_MAJOR.scale) == 60


def test_find_notes_splits_on_pitch_and_drops_short_spans() -> None:
    midi = np.array([np.nan] + [60.0] * 9 + [62.0] * 9 + [np.nan, 70.0, 70.0])
    assert cover_tune.find_notes(midi) == [
        Note(a=1, b=9, c=60.0),
        Note(a=10, b=18, c=62.0),
    ]


def test_group_phrases_splits_at_a_long_gap() -> None:
    first, second, third = (
        Note(a=0, b=10, c=60.0),
        Note(a=20, b=30, c=60.0),
        Note(a=55, b=60, c=60.0),
    )
    assert cover_tune.group_phrases([first, second, third]) == [[first, second], [third]]


def test_group_phrases_needs_a_note() -> None:
    with pytest.raises(ReplayError, match="no held notes"):
        cover_tune.group_phrases([])


def test_assign_targets_follows_the_guide_after_removing_the_drift() -> None:
    note = Note(a=0, b=9, c=60.3)
    cover_tune.assign_targets([note], guide=np.full(10, 60.0), frame_map=np.arange(10), key=C_MAJOR)
    assert note.g == 60.0
    assert note.t == 60
    assert note.s == pytest.approx(-0.255)
    assert note.off == pytest.approx(-0.3)


def test_assign_targets_uses_the_scale_without_a_voiced_guide() -> None:
    note = Note(a=0, b=9, c=61.2)
    cover_tune.assign_targets(
        [note], guide=np.full(10, np.nan), frame_map=np.arange(10), key=C_MAJOR
    )
    assert note.g is None
    assert note.t == 62
    assert note.s == pytest.approx(0.68)
    assert note.off == 0.0


def test_assign_targets_uses_the_scale_when_the_guide_disagrees() -> None:
    note = Note(a=0, b=9, c=60.0)
    cover_tune.assign_targets([note], guide=np.full(10, 64.0), frame_map=np.arange(10), key=C_MAJOR)
    assert note.g == 64.0
    assert note.t == 60
    assert note.s == 0.0


def test_assign_targets_limits_the_shift() -> None:
    note = Note(a=0, b=9, c=63.0)
    key = GuideKey(tune=0.0, root=0, scale=(0,))
    cover_tune.assign_targets([note], guide=np.full(10, np.nan), frame_map=np.arange(10), key=key)
    assert note.t == 60
    assert note.s == -1.5


def test_soften_hot_slides_touches_only_a_loud_slide(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = [
        Note(a=0, b=9, c=60.0, t=60, s=1.5),
        Note(a=10, b=19, c=60.0, t=62, s=1.5),
        Note(a=20, b=29, c=60.0, t=64, s=1.5),
        Note(a=30, b=39, c=60.0, t=65, s=1.5),
        Note(a=40, b=49, c=60.0, t=67, s=1.5),
    ]
    midi = np.full(50, 60.0)
    midi[30:40] = np.linspace(60.0, 62.0, 10)
    source = np.full(441 * 50, 0.01)
    source[441 * 30 :] = 0.5
    cover_tune.soften_hot_slides(notes, midi=midi, source=source)
    assert [note.s for note in notes] == [1.5, 1.5, 1.5, 0.5, 1.5]
    assert capsys.readouterr().out == "hot slide 0.30-0.39 rms -6.0 shift +1.50 -> +0.50\n"


def test_soften_hot_slides_keeps_the_start_of_a_held_tone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = [Note(a=0, b=9, c=60.0, t=62, s=1.5), Note(a=11, b=30, c=60.0, t=62, s=1.2)]
    midi = np.full(31, 60.0)
    midi[0:10] = np.linspace(60.0, 62.0, 10)
    cover_tune.soften_hot_slides(notes, midi=midi, source=np.full(441 * 31, 0.5))
    assert [note.s for note in notes] == [1.5, 1.2]
    assert capsys.readouterr().out == ""


def test_hold_note_tails_keeps_a_short_off_scale_step_on_the_held_note() -> None:
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    held = Note(a=0, b=20, c=65.0, t=65, s=0.0)
    tail = Note(a=21, b=29, c=65.6, t=66, s=0.34)
    cover_tune.hold_note_tails([held, tail], key=key)
    assert tail.t == 65
    assert tail.s == pytest.approx(-0.51)


def test_hold_note_tails_leaves_a_note_on_the_scale() -> None:
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    held = Note(a=0, b=20, c=64.0, t=64, s=0.0)
    tail = Note(a=21, b=29, c=65.0, t=65, s=0.0)
    cover_tune.hold_note_tails([held, tail], key=key)
    assert tail.t == 65
    assert tail.s == 0.0


def test_find_glides_reads_a_tail_over_a_steady_guide() -> None:
    midi = np.array([60.0] * 20 + [62.5, 61.5] * 10 + [np.nan] * 5)
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.5, off=0.0)]
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    glides = cover_tune.find_glides(
        notes, midi=midi, guide=np.full(45, 62.0), frame_map=np.arange(45), key=key
    )
    assert [(g.a, g.b, g.c, g.t, g.s) for g in glides] == [(20, 39, 62.0, 62, 0.0)]


def test_find_glides_leaves_a_tail_after_an_uncorrected_note() -> None:
    midi = np.array([60.0] * 20 + [62.5, 61.5] * 10 + [np.nan] * 5)
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.0, off=0.0)]
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    glides = cover_tune.find_glides(
        notes, midi=midi, guide=np.full(45, 62.0), frame_map=np.arange(45), key=key
    )
    assert glides == []


def test_find_glides_leaves_a_tail_over_a_moving_guide() -> None:
    midi = np.array([60.0] * 20 + [62.5, 61.5] * 10 + [np.nan] * 5)
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.5, off=0.0)]
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    guide = np.linspace(60.0, 64.0, 45)
    glides = cover_tune.find_glides(notes, midi=midi, guide=guide, frame_map=np.arange(45), key=key)
    assert glides == []


def test_find_glides_gives_a_start_without_a_guide_to_the_tone_it_runs_into() -> None:
    midi = np.array([64.5, 63.5] * 10 + [64.0] * 20)
    notes = [Note(a=20, b=39, c=64.0, t=65, s=0.85, off=0.0)]
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    glides = cover_tune.find_glides(
        notes, midi=midi, guide=np.full(40, np.nan), frame_map=np.arange(40), key=key
    )
    assert [(g.a, g.b, g.c, g.t, g.s) for g in glides] == [(0, 19, 64.0, 65, 0.85)]


def test_find_glides_skips_a_run_too_short_to_read() -> None:
    midi = np.array([64.5, 63.5] * 2 + [64.0] * 20)
    notes = [Note(a=4, b=23, c=64.0, t=65, s=0.85, off=0.0)]
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    glides = cover_tune.find_glides(
        notes, midi=midi, guide=np.full(24, np.nan), frame_map=np.arange(24), key=key
    )
    assert glides == []


def test_assign_targets_trusts_a_held_note_the_guide_partly_lost() -> None:
    guide = np.array([69.0] * 5 + [np.nan] * 5)
    note = Note(a=0, b=9, c=69.0)
    key = GuideKey(tune=0.0, root=0, scale=(0, 2, 4, 5, 7, 9, 11))
    cover_tune.assign_targets([note], guide=guide, frame_map=np.arange(10), key=key)
    assert note.g == 69.0


def test_bridge_pitch_blips_fills_frames_that_jump_and_come_back() -> None:
    midi = np.array([64.5, 64.4, 65.6, 65.6, 65.6, 64.0, 64.1])
    bridged = cover_tune.bridge_pitch_blips(midi)
    assert bridged.round(2).tolist() == [64.5, 64.4, 64.3, 64.2, 64.1, 64.0, 64.1]
    assert midi[2] == 65.6


def test_bridge_pitch_blips_keeps_a_real_step_and_a_gap() -> None:
    step = np.array([60.0, 60.0, 62.0, 62.0, 62.0, 62.0, 62.0])
    gap = np.array([60.0, np.nan, 60.0, 60.0])
    assert cover_tune.bridge_pitch_blips(step).tolist() == step.tolist()
    assert cover_tune.bridge_pitch_blips(gap)[[0, 2, 3]].tolist() == [60.0, 60.0, 60.0]


def test_bridge_pitch_blips_keeps_a_jump_longer_than_a_blip() -> None:
    midi = np.array([60.0, 62.0, 62.0, 62.0, 62.0, 60.0])
    assert cover_tune.bridge_pitch_blips(midi).tolist() == midi.tolist()


def test_voiced_notes_drops_a_note_read_from_a_room_tail() -> None:
    levels = np.array([-5.0] * 10 + [-50.0] * 10)
    kept = Note(a=0, b=9, c=60.0)
    assert cover_tune.voiced_notes([kept, Note(a=10, b=19, c=60.0)], levels=levels) == [kept]


def test_guide_contour_reads_the_guide_where_the_frame_lands_within_the_limit() -> None:
    midi = np.full(6, 60.0)
    guide = np.array([60.0, 60.0, 60.5, 61.0, 65.0, 60.0])
    contour = cover_tune.guide_contour(
        midi, guide=guide, landing=np.arange(6.0) + 1, spans=((0.01, 0.04),)
    )
    assert contour[[1, 2, 3]].tolist() == [0.5, 1.0, 1.5]
    assert np.isnan(contour[[0, 4, 5]]).all()


def test_shift_curve_flattens_through_a_misread_between_notes_of_one_tone() -> None:
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.5), Note(a=23, b=40, c=60.0, t=60, s=0.5)]
    midi = np.full(41, 60.0)
    midi[15:20] = 59.0
    midi[20:23] = 57.0
    midi[23:28] = 59.0
    curve = cover_tune.shift_curve(notes, frames=np.arange(41), midi=midi)
    assert curve[20:23].round(3).tolist() == [1.35, 1.35, 1.35]


def test_shift_curve_leaves_a_misread_between_different_tones_to_the_corners() -> None:
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.5), Note(a=23, b=40, c=60.0, t=61, s=0.5)]
    midi = np.full(41, 60.0)
    midi[15:20] = 59.0
    midi[20:23] = 57.0
    midi[23:28] = 59.0
    curve = cover_tune.shift_curve(notes, frames=np.arange(41), midi=midi)
    assert curve[21].round(3) == 0.5


def test_shift_curve_does_not_read_an_unvoiced_gap_as_a_misread() -> None:
    notes = [Note(a=0, b=19, c=60.0, t=60, s=0.5), Note(a=23, b=40, c=60.0, t=60, s=0.5)]
    midi = np.full(41, 60.0)
    midi[20:23] = np.nan
    curve = cover_tune.shift_curve(notes, frames=np.arange(41), midi=midi)
    assert curve[21].round(3) == 0.5
    assert int(np.isnan(curve).sum()) == 0


def test_shift_curve_takes_the_contour_where_it_is_named() -> None:
    notes = [Note(a=0, b=8, c=60.0, s=1.0)]
    contour = np.array([np.nan] * 3 + [-1.0] * 3 + [np.nan] * 3)
    curve = cover_tune.shift_curve(
        notes, frames=np.arange(9), midi=np.full(9, 60.0), contour=contour
    )
    assert curve[[1, 4, 7]].round(3).tolist() == [1.0, -1.0, 1.0]


def test_shift_curve_is_flat_on_notes_and_linear_between() -> None:
    notes = [Note(a=0, b=2, c=60.0, s=1.0), Note(a=6, b=8, c=60.0, s=-1.0)]
    curve = cover_tune.shift_curve(notes, frames=np.arange(9), midi=np.full(9, 60.0))
    assert curve.round(3).tolist() == [0.667, 1.0, 0.833, 0.5, 0.0, -0.5, -0.833, -1.0, -0.667]


def test_shift_curve_takes_the_wobble_out_of_a_held_tone() -> None:
    notes = [Note(a=0, b=19, c=60.0, s=1.0)]
    midi = np.array([60.0] * 10 + [61.0] * 10)
    curve = cover_tune.shift_curve(notes, frames=np.arange(20), midi=midi)
    assert curve[3:6].round(3).tolist() == [1.0, 1.0, 1.0]
    assert curve[14:17].round(3).tolist() == [0.15, 0.15, 0.15]


def test_shift_curve_keeps_a_short_note_flat() -> None:
    notes = [Note(a=0, b=9, c=60.0, s=1.0)]
    midi = np.array([60.0] * 5 + [61.0] * 5)
    curve = cover_tune.shift_curve(notes, frames=np.arange(10), midi=midi)
    assert curve[1:9].round(3).tolist() == [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]


def test_shift_curve_pulls_a_run_in_the_shift_would_push_further_away() -> None:
    notes = [Note(a=10, b=29, c=60.0, s=1.0)]
    midi = np.array([np.nan] * 3 + [63.0] * 7 + [60.0] * 20)
    curve = cover_tune.shift_curve(notes, frames=np.arange(30), midi=midi)
    assert curve[1:2].round(3).tolist() == [1.0]
    assert curve[4:7].round(3).tolist() == [-1.5, -1.5, -1.5]
    assert curve[15:18].round(3).tolist() == [1.0, 1.0, 1.0]


def test_shift_curve_leaves_a_scoop_its_shift_already_helps() -> None:
    notes = [Note(a=10, b=29, c=60.0, s=1.0)]
    midi = np.array([58.0] * 10 + [60.0] * 20)
    curve = cover_tune.shift_curve(notes, frames=np.arange(30), midi=midi)
    assert curve[1:8].round(3).tolist() == [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]


def test_shift_curve_stops_a_run_in_at_the_previous_note() -> None:
    notes = [Note(a=0, b=9, c=63.0, s=0.5), Note(a=10, b=29, c=60.0, s=1.0)]
    midi = np.array([63.0] * 10 + [60.0] * 20)
    curve = cover_tune.shift_curve(notes, frames=np.arange(30), midi=midi)
    assert curve[1:8].round(3).tolist() == [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]


def test_pitchmap_text_delays_each_shift_by_the_tools_lead() -> None:
    assert cover_tune.pitchmap_text(np.array([0.5, 0.6, 0.7, 0.8]), frames=np.arange(4)) == (
        "0 0.5000\n4851 0.5000\n5733 0.7000\n"
    )


def test_phrase_moves_moves_each_phrase_by_its_residual() -> None:
    x = np.arange(100)
    y = x + np.where(x >= 50, 5, 0)
    alignment = Alignment(
        acapella_midi=np.zeros(100),
        guide_midi=np.zeros(110),
        path=np.column_stack((x, y)),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=np.arange(100, dtype=np.float64),
    )
    phrases = [[Note(a=10, b=30, c=60.0)], [Note(a=60, b=80, c=60.0)]]
    moves = cover_tune.phrase_moves(
        phrases, alignment=alignment, frames=np.arange(100), timing_start=0.0
    )
    assert moves == pytest.approx([-0.025, 0.025])


def test_phrase_moves_needs_voice_after_the_start() -> None:
    x = np.arange(10)
    alignment = Alignment(
        acapella_midi=np.zeros(10),
        guide_midi=np.zeros(10),
        path=np.column_stack((x, x)),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=np.arange(10, dtype=np.float64),
    )
    with pytest.raises(ReplayError, match="No active voice"):
        cover_tune.phrase_moves(
            [[Note(a=0, b=9, c=60.0)]], alignment=alignment, frames=x, timing_start=100.0
        )


def two_phrases() -> list[list[Note]]:
    return [[Note(a=0, b=9, c=60.0)], [Note(a=20, b=29, c=60.0)]]


def test_plan_timing_cuts_each_gap_at_its_quietest_frame() -> None:
    levels = np.zeros(30)
    levels[14] = -60.0
    timing = cover_tune.plan_timing(
        two_phrases(), moves=[0.01, -0.02], levels=levels, follow=np.zeros(30), spans=()
    )
    assert timing.bounds == (0, 14, 30)
    assert timing.offsets.tolist() == [0.01] * 14 + [-0.02] * 16


def test_plan_timing_hold_lengthens_a_sound_and_leaves_the_next_phrase_in_place() -> None:
    levels = np.zeros(30)
    levels[14] = -60.0
    timing = cover_tune.plan_timing(
        two_phrases(),
        moves=[0.01, -0.02],
        levels=levels,
        follow=np.zeros(30),
        spans=(),
        holds=((0.05, 0.09),),
    )
    assert timing.bounds == (0, 14, 30)
    assert (
        timing.offsets.round(4).tolist()
        == [
            0.01,
            0.01,
            0.01,
            0.01,
            0.01,
            0.01,
            0.0135,
            0.017,
            0.0205,
            0.024,
            0.024,
            0.024,
            0.024,
            0.024,
        ]
        + [-0.02] * 16
    )


def test_plan_timing_follows_the_guide_with_no_cut_inside_a_span() -> None:
    levels = np.zeros(30)
    levels[14] = -60.0
    timing = cover_tune.plan_timing(
        two_phrases(),
        moves=[0.0, 0.0],
        levels=levels,
        follow=np.full(30, 0.02),
        spans=((0.1, 0.2),),
    )
    assert timing.bounds == (0, 30)
    assert timing.offsets.round(3).tolist() == [
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.002, 0.004, 0.006, 0.008, 0.01, 0.012, 0.014, 0.016, 0.018, 0.02,
        0.018, 0.016, 0.014, 0.012, 0.01, 0.008, 0.006, 0.004, 0.002, 0.0,
    ]  # fmt: skip


def test_plan_timing_limits_how_far_a_span_moves() -> None:
    timing = cover_tune.plan_timing(
        [[Note(a=0, b=29, c=60.0)]],
        moves=[0.0],
        levels=np.zeros(30),
        follow=np.full(30, 1.0),
        spans=((0.0, 0.3),),
    )
    assert timing.offsets.tolist() == [0.15] * 30


def test_plan_timing_takes_a_big_move_in_the_gap_and_not_in_the_vowels() -> None:
    """Squeezing the voice around a gap is what made the rhythm of a line sound off."""
    levels = np.zeros(30)
    levels[10:20] = -60.0
    follow = np.zeros(30)
    follow[15:] = 0.03
    timing = cover_tune.plan_timing(
        [[Note(a=0, b=29, c=60.0)]], moves=[0.0], levels=levels, follow=follow, spans=((0.0, 0.3),)
    )
    assert timing.offsets.round(3).tolist() == [
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.006, 0.012, 0.018, 0.024, 0.03,
        0.03, 0.03, 0.03, 0.03, 0.03, 0.03, 0.03, 0.03, 0.03, 0.03,
    ]  # fmt: skip


def test_plan_timing_still_limits_a_move_inside_a_vowel() -> None:
    follow = np.zeros(30)
    follow[15:] = 0.03
    timing = cover_tune.plan_timing(
        [[Note(a=0, b=29, c=60.0)]],
        moves=[0.0],
        levels=np.zeros(30),
        follow=follow,
        spans=((0.0, 0.3),),
    )
    assert timing.offsets.round(3).tolist() == [
        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0, 0.0, 0.002, 0.004, 0.006, 0.008, 0.01,
        0.012, 0.014, 0.016, 0.018, 0.02, 0.022, 0.024, 0.026, 0.028, 0.03,
    ]  # fmt: skip


def test_leave_off_melody_phrases_keeps_talking_as_it_was_said() -> None:
    """A phrase far from the song's notes was flattened toward them and sounded processed."""
    talked = [
        Note(a=0, b=9, c=64.6, g=68.0, s=-0.4),
        Note(a=10, b=19, c=63.4, g=68.3, s=0.6),
        Note(a=20, b=29, c=66.6, g=68.3, s=0.4),
    ]
    cover_tune.leave_off_melody_phrases([talked])
    assert [note.s for note in talked] == [0.0, 0.0, 0.0]


def test_leave_off_melody_phrases_keeps_correcting_a_sung_phrase() -> None:
    sung = [Note(a=0, b=9, c=64.6, g=65.0, s=0.4), Note(a=10, b=19, c=69.0, g=67.0, s=-1.0)]
    unknown = [Note(a=30, b=39, c=60.0, s=0.2)]
    cover_tune.leave_off_melody_phrases([sung, unknown])
    assert [note.s for note in sung] == [0.4, -1.0]
    assert unknown[0].s == 0.2


def test_keep_unshifted_returns_the_dry_voice_where_no_shift_applies() -> None:
    """The pitch tool scrambles detail even at zero shift, so it must not touch these frames."""
    dry = np.full(4410, 0.5)
    tuned = np.full(4410, -0.25)
    curve = np.zeros(10)
    curve[5:] = 0.5
    kept = cover_tune.keep_unshifted(tuned, dry=dry, curve=curve)
    assert kept[:1323].tolist() == [0.5] * 1323
    assert kept[3087:].tolist() == [-0.25] * 1323


def test_keep_unshifted_holds_the_level_across_the_join() -> None:
    """The two are out of phase, so an equal-gain fade left a 3 dB hole at a loud onset."""
    random = np.random.default_rng(7)
    dry = random.normal(size=44100)
    tuned = random.normal(size=44100)
    curve = np.zeros(100)
    curve[50:] = 0.5
    kept = cover_tune.keep_unshifted(tuned, dry=dry, curve=curve)
    around = np.sqrt((kept[21609:22491] ** 2).mean())
    assert 20 * np.log10(around) == pytest.approx(0.0, abs=0.5)


def test_syllable_offsets_drop_a_brief_outlier() -> None:
    x = np.arange(20)
    y = x + 2
    y[10] = 30
    assert cover_tune.syllable_offsets(np.column_stack((x, y)), count=20).tolist() == [0.02] * 20


def test_spectral_path_finds_a_delay_between_two_voices() -> None:
    positions = np.arange(44100)
    voice = np.sin(2 * np.pi * 440 * positions / 44100) * (
        np.sin(2 * np.pi * 3 * positions / 44100) > 0
    )
    guide = np.roll(voice, 2205)
    path = cover_tune.spectral_path(voice, guide)
    assert cover_tune.syllable_offsets(path, count=95)[50] == 0.05


def test_spectral_path_stays_within_the_timing_limit() -> None:
    positions = np.arange(44100)
    voice = np.sin(2 * np.pi * 440 * positions / 44100) * (
        np.sin(2 * np.pi * 3 * positions / 44100) > 0
    )
    path = cover_tune.spectral_path(voice, np.roll(voice, 11025))
    assert int(np.abs(path[:, 1] - path[:, 0]).max()) <= 15


def test_onset_frames_find_where_a_tone_starts() -> None:
    samples = np.zeros(44100)
    samples[8820:17640] = np.sin(2 * np.pi * 440 * np.arange(8820) / 44100)
    samples[26460:35280] = np.sin(2 * np.pi * 880 * np.arange(8820) / 44100)
    # The analysis window reaches a tone two frames before it starts.
    assert {18, 58} <= set(cover_tune.onset_frames(samples).tolist())


def test_snap_to_onsets_lands_on_the_near_guide_onset_and_draws_a_line() -> None:
    snapped = cover_tune.snap_to_onsets(
        np.zeros(8), voice=np.array([2, 6, 50]), guide=np.array([3, 8])
    )
    assert snapped.tolist() == [0.01, 0.01, 0.01, 0.0125, 0.015, 0.0175, 0.02, 0.02]


def test_snap_to_onsets_keeps_the_offsets_without_a_near_onset() -> None:
    offsets = np.full(4, 0.01)
    assert cover_tune.snap_to_onsets(
        offsets, voice=np.array([1]), guide=np.array([100])
    ).tolist() == [0.01, 0.01, 0.01, 0.01]
    assert cover_tune.snap_to_onsets(
        offsets, voice=np.array([1]), guide=np.array([], dtype=np.int64)
    ).tolist() == [0.01, 0.01, 0.01, 0.01]


def test_guide_offsets_join_the_path_and_the_onsets(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_onsets(samples: NDArray[np.float64]) -> NDArray[np.int64]:
        return np.array([int(samples[0])])

    def fake_path(_: NDArray[np.float64], __: NDArray[np.float64]) -> NDArray[np.int64]:
        return np.array([[0, 0], [9, 9]])

    monkeypatch.setattr(cover_tune, "onset_frames", fake_onsets)
    monkeypatch.setattr(cover_tune, "spectral_path", fake_path)
    offsets = cover_tune.guide_offsets(np.full(1, 2.0), np.full(1, 4.0), count=3)
    assert offsets.tolist() == [0.02, 0.02, 0.02]


def test_retime_fades_at_the_cut_and_shifts_the_later_piece(tmp_path: Path) -> None:
    timing = VoiceTiming(bounds=(0, 10, 20), offsets=np.array([0.0] * 10 + [0.01] * 10))
    moved = cover_tune.retime(np.ones(8820), timing=timing, work=tmp_path)
    assert moved[0] == 1.0
    assert moved[4409] == 0.0
    assert moved[4851] == 0.0
    assert moved[6615] == 1.0
    assert moved[8819] == 1.0


def test_retime_clips_a_piece_moved_before_the_start(tmp_path: Path) -> None:
    timing = VoiceTiming(bounds=(0, 20), offsets=np.full(20, -0.01))
    moved = cover_tune.retime(np.ones(8820), timing=timing, work=tmp_path)
    assert moved[0] == 1.0
    assert moved[8378] == 1.0
    assert moved[8379] == 0.0


def test_retime_stretches_a_piece_on_its_time_map_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    maps: list[str] = []
    commands: list[tuple[str, ...]] = []

    def fake_tool(command: tuple[str, ...]) -> bytes:
        commands.append(command)
        maps.append(Path(command[5]).read_text(encoding="utf-8"))
        Path(command[-1]).write_bytes(Path(command[-2]).read_bytes())
        return b""

    monkeypatch.setattr(cover_tune, "run_tool", fake_tool)
    timing = VoiceTiming(bounds=(0, 20), offsets=np.arange(20, dtype=np.float64) * 0.001)
    moved = cover_tune.retime(np.full(8820, 0.5), timing=timing, work=tmp_path)
    assert maps == ["2205 2425\n4410 4851\n6615 7276\n"]
    assert commands[0][:7] == (
        "rubberband",
        "-q",
        "-3",
        "-F",
        "-M",
        str(tmp_path / "stretch.txt"),
        "-D",
    )
    assert commands[0][7] == "0.219000"
    assert len(moved) == 8820
    assert moved[100] == pytest.approx(0.5, abs=1e-3)
    assert list(tmp_path.iterdir()) == []


def test_tune_runs_every_step_and_saves_the_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_config(tmp_path)
    x = np.arange(70)
    midi = np.array([60.0] * 20 + [np.nan] * 30 + [62.0] * 20)
    alignment = Alignment(
        acapella_midi=midi,
        guide_midi=midi,
        path=np.column_stack((x, x)),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=np.arange(70, dtype=np.float64),
    )
    ffmpeg_calls: list[tuple[str, ...]] = []
    tool_calls: list[tuple[str, ...]] = []
    written: list[str] = []
    read: list[str] = []

    def fake_load(_: Path) -> Alignment:
        return alignment

    def fake_ffmpeg(*arguments: str) -> None:
        ffmpeg_calls.append(arguments)

    def fake_tool(command: tuple[str, ...]) -> bytes:
        tool_calls.append(command)
        return b""

    def fake_read(path: Path) -> NDArray[np.float64]:
        read.append(path.name)
        return np.ones(30870)

    def fake_write(path: Path, _: NDArray[np.float64]) -> None:
        written.append(path.name)

    def fake_dereverb(samples: NDArray[np.float64], _: DereverbSettings) -> NDArray[np.float64]:
        return samples

    def fake_repair(
        samples: NDArray[np.float64], _: NDArray[np.float64]
    ) -> tuple[NDArray[np.float64], int]:
        return samples, 1

    def fake_reduce(samples: NDArray[np.float64]) -> tuple[NDArray[np.float64], float]:
        return samples, 4.0

    def fake_fix(samples: NDArray[np.float64], *, spoken: NDArray[np.bool_]) -> VocalFix:
        assert spoken.any()
        return VocalFix(
            samples=samples, band_max_cut_db=1.0, ride_threshold_db=-2.0, ride_max_db=3.0
        )

    monkeypatch.setattr(cover_tune, "load_alignment", fake_load)
    monkeypatch.setattr(cover_tune, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_tune, "run_tool", fake_tool)
    monkeypatch.setattr(cover_tune, "read_mono", fake_read)
    monkeypatch.setattr(cover_tune, "write_mono", fake_write)
    monkeypatch.setattr(cover_tune, "dereverberate", fake_dereverb)
    monkeypatch.setattr(cover_tune, "repair_breaks", fake_repair)
    monkeypatch.setattr(cover_tune, "reduce_room", fake_reduce)
    monkeypatch.setattr(cover_tune, "fix_vocal", fake_fix)
    cover_tune.tune(config)
    render = tmp_path / "render"
    plan = json.loads((render / "plan.json").read_text(encoding="utf-8"))
    assert plan["notes"] == [
        {"a": 0, "b": 19, "c": 60.0, "g": 60.0, "t": 60, "s": 0.0, "off": 0.0},
        {"a": 50, "b": 69, "c": 62.0, "g": 62.0, "t": 62, "s": 0.0, "off": 0.0},
    ]
    assert plan["tune"] == 0.0
    assert plan["scale"] == [0, 2, 4, 5, 7, 9, 11]
    assert plan["out"][:3] == [0.0, 0.01, 0.02]
    pitchmap = (render / "pitchmap.txt").read_text(encoding="utf-8")
    assert pitchmap.startswith("0 0.0000\n4851 0.0000\n5733 0.0000\n")
    assert plan["curve"][:2] == [0.0, 0.0]
    assert ffmpeg_calls[0][:3] == ("-i", str(tmp_path / "s.mp4"), "-vn")
    assert tool_calls[0][:7] == (
        "rubberband",
        "-q",
        "-3",
        "-F",
        "--pitchmap",
        str(render / "pitchmap.txt"),
        "-p",
    )
    assert read == ["a.wav", "aca-mono.wav", "lead-tuned.wav", "lead-raw.wav"]
    assert written == ["aca-dry.wav", "lead-raw.wav", "lead.wav"]
    assert capsys.readouterr().out.endswith(
        "voice breaks repaired 1, room gap cut up to 4.0 dB\n"
        "timing pieces 2, moves up to 0.000 s\n"
        "pitch shift rms 0.000 max 0.00\nnotes 2 glides 0 phrases 2\n"
        "band max cut 1.0 dB, ride threshold -2.0 dBFS, ride max 3.0 dB\n"
    )


def test_leave_spoken_notes_clears_a_short_note_among_much_voice() -> None:
    note = Note(a=100, b=110, c=60.0, s=1.0)
    cover_tune.leave_spoken_notes([note], levels=np.zeros(300))
    assert note.s == 0.0


def test_leave_spoken_notes_keeps_a_note_that_fills_the_voice() -> None:
    note = Note(a=100, b=190, c=60.0, s=1.0)
    cover_tune.leave_spoken_notes([note], levels=np.zeros(300))
    assert note.s == 1.0


def test_leave_spoken_notes_does_not_count_silence_as_voice() -> None:
    levels = np.full(300, -90.0)
    levels[100:111] = -10.0
    note = Note(a=100, b=110, c=60.0, s=1.0)
    cover_tune.leave_spoken_notes([note], levels=levels)
    assert note.s == 1.0


def test_rhythm_offsets_land_the_voice_on_the_guide_edges() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 500 * np.arange(132300) / 44100)
    voice = tone.copy()
    voice[:44100] = 0.0
    voice[88200:] = 0.0
    guide = tone.copy()
    guide[:46305] = 0.0
    guide[90405:] = 0.0
    offsets = cover_tune.rhythm_offsets(voice, guide, voice_notes=[], guide_notes=[], count=300)
    assert offsets[[0, 150, 299]].tolist() == pytest.approx([0.05, 0.05, 0.05], abs=0.011)


def test_rhythm_offsets_ignore_edges_out_of_reach() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 500 * np.arange(132300) / 44100)
    voice = tone.copy()
    voice[:44100] = 0.0
    voice[88200:] = 0.0
    guide = np.roll(voice, 44100)
    offsets = cover_tune.rhythm_offsets(voice, guide, voice_notes=[], guide_notes=[], count=300)
    assert offsets[[0, 150, 299]].tolist() == [0.0, 0.0, 0.0]


def test_rhythm_offsets_follow_a_guide_note_of_the_same_pitch_class() -> None:
    silence = np.zeros(13230)
    offsets = cover_tune.rhythm_offsets(
        silence,
        silence,
        voice_notes=[Note(a=50, b=60, c=60.0)],
        guide_notes=[Note(a=55, b=65, c=72.5), Note(a=51, b=65, c=65.0), Note(a=70, b=80, c=60.0)],
        count=100,
    )
    assert offsets[[0, 99]].tolist() == pytest.approx([0.05, 0.05])


def test_rhythm_offsets_let_an_anchor_replace_what_was_found_near_it() -> None:
    silence = np.zeros(13230)
    offsets = cover_tune.rhythm_offsets(
        silence,
        silence,
        voice_notes=[Note(a=50, b=60, c=60.0)],
        guide_notes=[Note(a=55, b=65, c=60.0)],
        count=100,
        anchors=((0.52, 0.5),),
    )
    assert offsets[[0, 99]].tolist() == pytest.approx([-0.02, -0.02])


def test_rhythm_offsets_drop_a_pair_that_would_run_backward() -> None:
    silence = np.zeros(13230)
    offsets = cover_tune.rhythm_offsets(
        silence,
        silence,
        voice_notes=[Note(a=50, b=60, c=60.0), Note(a=52, b=60, c=60.0)],
        guide_notes=[Note(a=54, b=65, c=60.0)],
        count=100,
    )
    assert offsets[[0, 99]].tolist() == pytest.approx([0.04, 0.04])


def test_guide_on_voice_clock_reads_the_steady_grid() -> None:
    midi = np.array([60.0, 61.0, 62.0, 63.0])
    alignment = Alignment(
        acapella_midi=midi,
        guide_midi=midi,
        path=np.zeros((1, 2), dtype=np.int64),
        guide_start=1.0,
        slope=1.0,
        intercept=1.015,
        activity=midi,
    )
    steady = cover_tune._guide_on_voice_clock(alignment, count=4)
    assert steady[:3].tolist() == [61.0, 62.0, 63.0]
    assert np.isnan(steady[3])


def test_follow_offsets_read_nothing_without_spans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_read(path: Path) -> NDArray[np.float64]:
        raise AssertionError(path)

    monkeypatch.setattr(cover_tune, "read_mono", no_read)
    midi = np.array([60.0])
    alignment = Alignment(
        acapella_midi=midi,
        guide_midi=midi,
        path=np.zeros((1, 2), dtype=np.int64),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=midi,
    )
    follow = cover_tune._follow_offsets(
        make_config(tmp_path), voice=midi, notes=[], alignment=alignment, count=3
    )
    assert follow.tolist() == [0.0, 0.0, 0.0]


def test_follow_offsets_use_rhythm_inside_its_span_and_syllables_elsewhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_read(_: Path) -> NDArray[np.float64]:
        return np.zeros(4410)

    def fake_syllables(
        _: NDArray[np.float64], __: NDArray[np.float64], *, count: int
    ) -> NDArray[np.float64]:
        return np.full(count, 0.02)

    def fake_rhythm(
        _: NDArray[np.float64],
        __: NDArray[np.float64],
        *,
        voice_notes: list[Note],
        guide_notes: list[Note],
        count: int,
        anchors: tuple[tuple[float, float], ...],
    ) -> NDArray[np.float64]:
        assert voice_notes == []
        assert guide_notes == []
        assert anchors == ()
        return np.full(count, 0.05)

    monkeypatch.setattr(cover_tune, "read_mono", fake_read)
    monkeypatch.setattr(cover_tune, "guide_offsets", fake_syllables)
    monkeypatch.setattr(cover_tune, "rhythm_offsets", fake_rhythm)
    config = make_config(tmp_path)
    config = replace(
        config,
        align=replace(config.align, syllable_spans=((0.0, 0.01),), rhythm_spans=((0.02, 0.04),)),
    )
    midi = np.array([60.0])
    alignment = Alignment(
        acapella_midi=midi,
        guide_midi=midi,
        path=np.zeros((1, 2), dtype=np.int64),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=midi,
    )
    follow = cover_tune._follow_offsets(
        config, voice=np.zeros(4410), notes=[], alignment=alignment, count=5
    )
    assert follow.tolist() == [0.02, 0.02, 0.05, 0.05, 0.02]


def test_follow_offsets_stay_zero_outside_a_lone_rhythm_span(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_read(_: Path) -> NDArray[np.float64]:
        return np.zeros(4410)

    def fake_rhythm(
        _: NDArray[np.float64],
        __: NDArray[np.float64],
        *,
        voice_notes: list[Note],
        guide_notes: list[Note],
        count: int,
        anchors: tuple[tuple[float, float], ...],
    ) -> NDArray[np.float64]:
        assert voice_notes == []
        assert guide_notes == []
        assert anchors == ()
        return np.full(count, 0.05)

    monkeypatch.setattr(cover_tune, "read_mono", fake_read)
    monkeypatch.setattr(cover_tune, "rhythm_offsets", fake_rhythm)
    config = make_config(tmp_path)
    config = replace(config, align=replace(config.align, rhythm_spans=((0.02, 0.04),)))
    midi = np.array([60.0])
    alignment = Alignment(
        acapella_midi=midi,
        guide_midi=midi,
        path=np.zeros((1, 2), dtype=np.int64),
        guide_start=0.0,
        slope=1.0,
        intercept=0.0,
        activity=midi,
    )
    follow = cover_tune._follow_offsets(
        config, voice=np.zeros(4410), notes=[], alignment=alignment, count=5
    )
    assert follow.tolist() == [0.0, 0.0, 0.05, 0.05, 0.0]
