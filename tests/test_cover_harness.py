import json
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_harness, cover_song
from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE
from replay.cover_check import Note, Opening, Result, Stems
from replay.cover_config import CoverConfig, load_cover_config
from replay.cover_harness import Repairs, Verdict

Floats = NDArray[np.float64]

PASS = Result("peak", 0.8, 0.85, True)
BURIED = Result("buried_note", 8.0, 11.0, False, 1.0)
TILT = Result("processed_tilt", 5.0, 3.5, False, 1.0)
LIFT = Repairs(lifts=((1.0, 2.0),))
RAW_STAGES = ("separate", "align", "section", "tune", "transcribe", "captions", "mix", "render")


def tone(seconds: float, *, amp: float = 0.1) -> Floats:
    samples = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    return amp * np.sin(2 * np.pi * 1000.0 * samples)


def silence(seconds: float) -> Floats:
    return np.zeros(int(seconds * SAMPLE_RATE))


def make_raw(
    *,
    lifts: Sequence[Sequence[float]] = (),
    rhythm: Sequence[Sequence[float]] = (),
    lead_db: float = 0,
) -> dict[str, object]:
    return {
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
            "rhythm_spans": list(rhythm),
            "hold_spans": [],
            "anchors": [],
            "contour_spans": [],
        },
        "section": {"slope": 1, "intercept": 1, "pre_roll": 1, "length": 1},
        "mix": {
            "lifts": list(lifts),
            "lead_db": lead_db,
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


def write_song(root: Path) -> Path:
    """A song's config and the files that no stage makes."""
    (root / "cover.json").write_text(json.dumps(make_raw()), encoding="utf-8")
    for name in ("s.mp4", "a.wav", "g.wav", "m.wav", "b.wav", "bin", "f.ttc"):
        (root / name).write_bytes(b"input")
    return root / "cover.json"


def write_made(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"made")


def fake_stages(root: Path, calls: list[str]) -> dict[str, cover_harness.Stage]:
    """Stages that only record the call and leave the files the next stage reads."""
    render, captions = root / "render", root / "cap"
    outputs = {
        "separate": (),
        "section": (render / "oke-sec.wav", render / "guide-sec.wav"),
        "tune": (render / "lead.wav", render / "plan.json", render / "aca-dry.wav"),
        "transcribe": (captions / "lead-probe.transcript.json",),
        "captions": (captions / "fit.json", captions / "out" / "fit.transcript.json"),
        "mix": (render / "mix.wav", render / "mix.vox.wav", render / "mix.oke.wav"),
        "render": (root / "v.mp4",),
        "verify": (),
    }

    def stage(name: str) -> cover_harness.Stage:
        def run(_config: CoverConfig) -> None:
            calls.append(name)
            list(map(write_made, outputs[name]))

        return run

    def align(_config: CoverConfig) -> None:
        calls.append("align")
        np.savez(
            render / "alignment.npz",
            mx=np.zeros(1),
            mg=np.zeros(1),
            path=np.zeros((1, 2), dtype=np.int64),
            G0=1.0,
            sl=0.975770281,
            ic=42.3226931,
            ea=np.zeros(1),
        )

    return {**{name: stage(name) for name in outputs}, "align": align}


def judge_by(verdicts: list[Verdict]) -> Callable[[CoverConfig], Verdict]:
    remaining = iter(verdicts)

    def judge(_config: CoverConfig) -> Verdict:
        return next(remaining)

    return judge


def no_decode(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    decoded: list[tuple[str, ...]] = []

    def run_tool(command: tuple[str, ...]) -> bytes:
        decoded.append(command)
        return b""

    monkeypatch.setattr(cover_harness, "run_tool", run_tool)
    return decoded


def derived(root: Path) -> dict[str, dict[str, object]]:
    data: dict[str, dict[str, object]] = json.loads(
        (root / "cover.harness.json").read_text(encoding="utf-8")
    )
    return data


def test_note_lifts_take_a_buried_note_whole() -> None:
    note = Note(start=1.0, stop=2.0, tail_start=1.6, body=10.9, tail=3.0)
    assert cover_harness.note_lifts([note]) == [(1.0, 2.0)]


def test_note_lifts_take_only_the_end_of_a_note_buried_there() -> None:
    note = Note(start=1.0, stop=2.0, tail_start=1.6, body=11.0, tail=6.9)
    assert cover_harness.note_lifts([note]) == [(1.6, 2.0)]


def test_note_lifts_leave_a_clear_note() -> None:
    note = Note(start=1.0, stop=2.0, tail_start=1.6, body=11.0, tail=7.0)
    assert cover_harness.note_lifts([note]) == []


def test_opening_lifts_take_the_measured_part_of_a_soft_opening() -> None:
    soft = Opening(level=-1.6, line_start=3.0, sound_start=3.1)
    clear = Opening(level=-1.5, line_start=5.0, sound_start=5.0)
    assert cover_harness.opening_lifts([soft, clear]) == [(3.1, 3.35)]


def test_dry_span_reads_the_clock_of_the_timing_plan() -> None:
    times = np.array([0.5, 0.6, 0.7, 0.8, 0.9])
    assert cover_harness.dry_span((0.7, 0.9), times=times) == pytest.approx((0.01, 0.04))


def test_dry_span_survives_a_clock_stepping_back() -> None:
    times = np.array([0.0, 0.1, 0.2, 0.15, 0.3, 0.4])
    assert cover_harness.dry_span((0.2, 0.3), times=times) == pytest.approx((0.01, 0.04))


def test_dry_span_stops_at_the_start_of_the_clock() -> None:
    times = np.array([0.0, 0.1, 0.2])
    assert cover_harness.dry_span((0.05, 0.1), times=times) == pytest.approx((0.0, 0.01))


def test_late_lines_name_each_line_off_the_song_once_in_order() -> None:
    errors = [
        (70.0, (5.0, 6.0)),
        (80.0, (5.0, 6.0)),
        (61.0, (1.0, 2.0)),
        (60.0, (3.0, 4.0)),
    ]
    assert cover_harness.late_lines(errors) == [(1.0, 2.0), (5.0, 6.0)]


def test_added_lifts_stop_at_two_layers() -> None:
    assert cover_harness.added_lifts([(1.0, 2.0), (1.2, 1.8)], [(1.4, 1.6)]) == []


def test_added_lifts_stack_a_second_layer_and_leave_other_places() -> None:
    wanted = [(1.4, 1.6), (1.4, 1.6), (3.0, 4.0)]
    assert cover_harness.added_lifts([(1.0, 2.0)], wanted) == [(1.4, 1.6), (3.0, 4.0)]


def test_added_rhythm_refuses_a_line_already_inside_the_spans() -> None:
    assert cover_harness.added_rhythm([(0.5, 5.0)], [(1.0, 5.05)]) == []


def test_added_rhythm_keeps_a_line_reaching_past_the_spans() -> None:
    assert cover_harness.added_rhythm([(0.5, 5.0)], [(1.0, 5.2)]) == [(1.0, 5.2)]


def test_merged_spans_join_overlapping_and_touching_spans() -> None:
    spans = [(5.0, 6.0), (1.0, 2.0), (1.5, 3.0), (3.0, 4.0)]
    assert cover_harness.merged_spans(spans) == [(1.0, 4.0), (5.0, 6.0)]


def test_apply_repairs_keeps_existing_spans_and_rounds_new_ones() -> None:
    raw = make_raw(lifts=[[1, 2]], rhythm=[[4, 5]])
    repairs = Repairs(lifts=((3.12344, 3.5),), rhythm=((4.5, 6.00049),))
    assert cover_harness.apply_repairs(raw, repairs) is True
    assert raw == make_raw(lifts=[[1.0, 2.0], [3.123, 3.5]], rhythm=[[4.0, 6.0]])


def test_apply_repairs_reports_when_nothing_has_room() -> None:
    raw = make_raw(lifts=[[1, 2], [1, 2]])
    assert cover_harness.apply_repairs(raw, Repairs(lifts=((1.2, 1.8),))) is False


def test_wanted_repairs_fix_timing_alone_and_on_the_acapella_clock() -> None:
    sound = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    guide = np.r_[silence(0.58), tone(0.5), silence(0.92)]
    stems = Stems(
        voice=sound,
        backing=sound,
        backing_source=sound,
        lead=sound,
        guide=guide,
        dry=sound,
        shift=np.zeros(200),
        curve=np.zeros(200),
        times=np.arange(200) / 100 + 0.1,
        peak=0.8,
        lines=[(0.5, 1.0)],
        cue_spans=[(0.4, 1.0)],
        fps=24,
    )
    results = [
        Result("timing", 80.0, 60.0, False, 0.5),
        Result("buried_note", 0.0, 11.0, False, 0.5),
    ]
    repairs = cover_harness.wanted_repairs(stems, results)
    assert repairs.lifts == ()
    assert repairs.rhythm[0] == pytest.approx((0.3, 0.9))
    assert len(repairs.rhythm) == 1


def test_wanted_repairs_lift_buried_notes_and_soft_openings() -> None:
    voice = np.r_[silence(0.5), tone(0.5, amp=0.05), tone(1.0, amp=0.1), silence(0.5)]
    backing = np.r_[silence(0.5), tone(1.5, amp=0.03), silence(0.5)]
    stems = Stems(
        voice=voice,
        backing=backing,
        backing_source=backing,
        lead=voice,
        guide=voice,
        dry=voice,
        shift=np.zeros(200),
        curve=np.zeros(200),
        times=np.arange(250) / 100,
        peak=0.8,
        lines=[(0.5, 2.0)],
        cue_spans=[(0.4, 2.0)],
        fps=24,
    )
    results = [
        Result("buried_end", 5.0, 7.0, False, 0.5),
        Result("weak_opening", -20.0, -1.5, False, 0.5),
    ]
    repairs = cover_harness.wanted_repairs(stems, results)
    assert repairs.rhythm == ()
    assert repairs.lifts[0] == pytest.approx((0.5, 2.0), abs=0.02)
    assert repairs.lifts[1] == pytest.approx((0.5, 0.75), abs=0.02)
    assert len(repairs.lifts) == 2


def test_wanted_repairs_have_nothing_for_a_rule_without_a_setting() -> None:
    sound = tone(1.0)
    stems = Stems(
        voice=sound,
        backing=sound,
        backing_source=sound,
        lead=sound,
        guide=sound,
        dry=sound,
        shift=np.zeros(200),
        curve=np.zeros(200),
        times=np.arange(100) / 100,
        peak=0.8,
        lines=[(0.0, 1.0)],
        cue_spans=[(0.0, 1.0)],
        fps=24,
    )
    assert cover_harness.wanted_repairs(stems, [TILT]) == Repairs()


def test_harness_runs_every_stage_once_when_the_mix_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoded = no_decode(monkeypatch)
    (tmp_path / "g.wav").unlink(missing_ok=True)
    config = write_song(tmp_path)
    calls: list[str] = []
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, calls),
        judge=judge_by([Verdict(results=[PASS], repairs=Repairs())]),
    )
    assert calls == [
        "align",
        "section",
        "tune",
        "transcribe",
        "captions",
        "mix",
        "render",
        "verify",
    ]
    assert decoded == [("ffmpeg", "-v", "error", "-i", str(tmp_path / "v.mp4"), "-f", "null", "-")]


def test_harness_runs_separate_only_while_its_stems_are_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    (tmp_path / "b.wav").unlink()
    calls: list[str] = []
    stages = fake_stages(tmp_path, calls)
    original = stages["separate"]

    def separate(settings: CoverConfig) -> None:
        original(settings)
        (tmp_path / "b.wav").write_bytes(b"made")

    cover_harness.run_harness(
        config,
        stages={**stages, "separate": separate},
        judge=judge_by([Verdict(results=[PASS], repairs=Repairs())]),
    )
    assert calls[:2] == ["separate", "align"]


def test_harness_takes_the_section_fit_from_align(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    cover_harness.run_harness(
        write_song(tmp_path),
        stages=fake_stages(tmp_path, []),
        judge=judge_by([Verdict(results=[PASS], repairs=Repairs())]),
    )
    assert derived(tmp_path)["section"] == {
        "slope": 0.97577,
        "intercept": 42.323,
        "pre_roll": 1,
        "length": 1,
    }


def test_a_lift_repeats_only_the_mix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    original = config.read_text(encoding="utf-8")
    calls: list[str] = []
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, calls),
        judge=judge_by(
            [
                Verdict(results=[BURIED], repairs=LIFT),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    assert calls == [
        "align",
        "section",
        "tune",
        "transcribe",
        "captions",
        "mix",
        "mix",
        "render",
        "verify",
    ]
    assert derived(tmp_path)["mix"]["lifts"] == [[1.0, 2.0]]
    assert config.read_text(encoding="utf-8") == original


def test_a_rhythm_span_repeats_tune_and_whatever_its_lead_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    calls: list[str] = []
    stages = fake_stages(tmp_path, calls)
    lead = tmp_path / "render" / "lead.wav"
    tune = stages["tune"]

    def changing_tune(settings: CoverConfig) -> None:
        tune(settings)
        lead.write_bytes(lead.read_bytes() + str(len(calls)).encode())

    cover_harness.run_harness(
        config,
        stages={**stages, "tune": changing_tune},
        judge=judge_by(
            [
                Verdict(
                    results=[Result("timing", 80.0, 60.0, False, 1.0)],
                    repairs=Repairs(rhythm=((1.0, 2.0),)),
                ),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    assert calls.count("tune") == 2
    assert calls.count("transcribe") == 2
    assert calls.count("captions") == 2
    assert calls.count("mix") == 2
    assert calls.count("section") == 1
    assert derived(tmp_path)["align"]["rhythm_spans"] == [[1.0, 2.0]]


def test_an_unchanged_lead_keeps_the_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    calls: list[str] = []
    cover_harness.run_harness(
        write_song(tmp_path),
        stages=fake_stages(tmp_path, calls),
        judge=judge_by(
            [
                Verdict(
                    results=[Result("timing", 80.0, 60.0, False, 1.0)],
                    repairs=Repairs(rhythm=((1.0, 2.0),)),
                ),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    assert calls.count("tune") == 2
    assert calls.count("transcribe") == 1


def test_a_rule_without_a_repair_stops_before_the_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    calls: list[str] = []
    with pytest.raises(ReplayError, match=r"no setting is left.*processed_tilt 5.00 \(limit 3.5\)"):
        cover_harness.run_harness(
            write_song(tmp_path),
            stages=fake_stages(tmp_path, calls),
            judge=judge_by([Verdict(results=[TILT], repairs=Repairs())]),
        )
    assert "render" not in calls


def test_repairs_that_never_pass_stop_at_the_round_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    calls: list[str] = []
    verdicts = [
        Verdict(results=[BURIED], repairs=Repairs(lifts=((float(n), float(n) + 0.5),)))
        for n in range(6)
    ]
    with pytest.raises(ReplayError, match="after 6 rounds: buried_note 8.00"):
        cover_harness.run_harness(
            write_song(tmp_path), stages=fake_stages(tmp_path, calls), judge=judge_by(verdicts)
        )
    assert calls.count("mix") == 6
    assert "render" not in calls


def test_the_log_holds_each_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    no_decode(monkeypatch)
    cover_harness.run_harness(
        write_song(tmp_path),
        stages=fake_stages(tmp_path, []),
        judge=judge_by(
            [
                Verdict(results=[BURIED], repairs=LIFT),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    lines = (tmp_path / "render" / "harness-log.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["lifts"] for line in lines] == [[], [[1.0, 2.0]]]
    assert json.loads(lines[1])["results"] == [
        {"rule": "peak", "value": 0.8, "limit": 0.85, "passed": True, "at": None}
    ]


def test_a_second_run_reuses_the_repairs_and_every_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, []),
        judge=judge_by(
            [
                Verdict(results=[BURIED], repairs=LIFT),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    calls: list[str] = []
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, calls),
        judge=judge_by([Verdict(results=[PASS], repairs=Repairs())]),
    )
    assert calls == ["verify"]
    assert derived(tmp_path)["mix"]["lifts"] == [[1.0, 2.0]]


def test_a_changed_config_drops_the_old_repairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, []),
        judge=judge_by(
            [
                Verdict(results=[BURIED], repairs=LIFT),
                Verdict(results=[PASS], repairs=Repairs()),
            ]
        ),
    )
    config.write_text(json.dumps(make_raw(lead_db=-1)), encoding="utf-8")
    cover_harness.run_harness(
        config,
        stages=fake_stages(tmp_path, []),
        judge=judge_by([Verdict(results=[PASS], repairs=Repairs())]),
    )
    assert derived(tmp_path)["mix"]["lifts"] == []
    assert derived(tmp_path)["mix"]["lead_db"] == -1


def test_a_changed_setting_reruns_its_stage_after_a_deleted_output_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_decode(monkeypatch)
    config = write_song(tmp_path)
    judge = [Verdict(results=[PASS], repairs=Repairs())]
    cover_harness.run_harness(config, stages=fake_stages(tmp_path, []), judge=judge_by(judge))
    (tmp_path / "v.mp4").unlink()
    calls: list[str] = []
    cover_harness.run_harness(config, stages=fake_stages(tmp_path, calls), judge=judge_by(judge))
    assert calls == ["render", "verify"]


def test_a_missing_input_names_the_stage(tmp_path: Path) -> None:
    config = write_song(tmp_path)
    (tmp_path / "bin").unlink()
    with pytest.raises(ReplayError, match=r"transcribe stage needs .*bin"):
        cover_harness.run_harness(config, stages=fake_stages(tmp_path, []), judge=judge_by([]))


def test_measure_judges_the_stems_and_asks_for_repairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_song(tmp_path)
    sound = np.r_[silence(0.5), tone(0.5), silence(1.0)]
    stems = Stems(
        voice=sound,
        backing=sound,
        backing_source=sound,
        lead=sound,
        guide=sound,
        dry=sound,
        shift=np.zeros(200),
        curve=np.zeros(200),
        times=np.arange(200) / 100,
        peak=0.8,
        lines=[(0.5, 1.0)],
        cue_spans=[(0.4, 1.0)],
        fps=24,
    )

    def load_stems(_config: CoverConfig) -> Stems:
        return stems

    monkeypatch.setattr(cover_harness, "load_stems", load_stems)
    verdict = cover_harness.measure(load_cover_config(tmp_path / "cover.json"))
    assert {item.rule for item in verdict.results if not item.passed} == {
        "buried_note",
        "buried_end",
    }
    assert verdict.repairs.rhythm == ()
    assert verdict.repairs.lifts[0] == pytest.approx((0.5, 1.0), abs=0.02)
    assert len(verdict.repairs.lifts) == 1


def test_cli_reports_a_failed_harness(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = write_song(tmp_path)
    (tmp_path / "a.wav").unlink()
    assert cover_song.main(["harness", "--config", str(config)]) == 1
    assert "align stage needs" in capsys.readouterr().err


def test_cli_reports_a_missing_config(tmp_path: Path) -> None:
    assert cover_song.main(["harness", "--config", str(tmp_path / "missing.json")]) == 1
