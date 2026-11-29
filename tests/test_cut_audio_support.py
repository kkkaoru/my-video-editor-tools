import json
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

import pytest

from replay import caption_native_continuation
from replay.audio_clock import AudioFrameClock
from replay.caption_projection import CutSpan
from replay.caption_repair import ClockLabel
from replay.core import ReplayError
from replay.cut_audio_support import (
    RATE_CHANGE,
    _binding,
    _bridges_holes,
    _cuts,
    _local,
    intersect,
    main,
    run,
)
from replay.stages import StageError, file_digest


def test_trim_rounds_inward_rebuilds_offsets_and_preserves_internal_gap() -> None:
    clock = AudioFrameClock((1200, 8000), (4000, 6000), 8000, Fraction(1, 8000))
    result = intersect(
        (CutSpan(0, 6, 0), CutSpan(8, 20, 6)),
        (ClockLabel("声", 0.3, 0.5, "raw:1"),),
        clock,
        fps=10,
    )
    assert result.first_frame == 2
    assert result.end_frame == 17
    assert result.removed == ((0, 2), (17, 20))
    assert result.cuts == (CutSpan(2, 6, 0), CutSpan(8, 17, 4))


def test_whole_unsupported_cuts_are_removed_and_offsets_compact() -> None:
    result = intersect(
        (CutSpan(0, 1, 0), CutSpan(3, 8, 1), CutSpan(11, 12, 6)),
        (),
        AudioFrameClock((1600,), (6400,), 8000, Fraction(1, 8000)),
        fps=10,
    )
    assert result.cuts == (CutSpan(3, 8, 0),)
    assert result.removed == ((0, 1), (11, 12))


@pytest.mark.parametrize(
    "label",
    [
        ClockLabel("声", 0.1, 0.21, "a"),
        ClockLabel("長い", 0.1, 0.9, "b"),
        ClockLabel("点", 0.1, 0.1, "c"),
        ClockLabel("末尾", 0.9, 1.1, "d"),
        ClockLabel("末尾点", 1.0, 1.0, "e"),
    ],
)
def test_rejects_speech_and_unresolved_points_in_removed_frames(label: ClockLabel) -> None:
    with pytest.raises(ReplayError, match="recognized"):
        intersect(
            (CutSpan(0, 12, 0),),
            (label,),
            AudioFrameClock((1600,), (6400,), 8000, Fraction(1, 8000)),
            fps=10,
        )


def test_half_open_boundaries_and_nested_labels_protect_maximum_extent() -> None:
    clock = AudioFrameClock((1600,), (6400,), 8000, Fraction(1, 8000))
    labels = (ClockLabel("中", 0.2, 1.0, "a"), ClockLabel("点", 0.2, 0.2, "b"))
    assert intersect((CutSpan(0, 12, 0),), labels, clock, fps=10).removed == ((0, 2), (10, 12))
    with pytest.raises(ReplayError, match="recognized"):
        intersect(
            (CutSpan(0, 12, 0),),
            (ClockLabel("長い", 0.2, 1.1, "a"), ClockLabel("短い", 0.3, 0.4, "b")),
            clock,
            fps=10,
        )


@pytest.mark.parametrize("fps", [0, 121, True])
def test_invalid_fps(fps: int) -> None:
    with pytest.raises(ReplayError, match="frame rate"):
        intersect(
            (CutSpan(0, 10, 0),),
            (),
            AudioFrameClock((0,), (8000,), 8000, Fraction(1, 8000)),
            fps=fps,
        )


@pytest.mark.parametrize(
    "cuts",
    [
        (),
        (CutSpan(0, 2, 1),),
        (CutSpan(0, 4, 0), CutSpan(3, 6, 4)),
        (CutSpan(0, 4, 0), CutSpan(5, 6, 5)),
        (CutSpan(False, 4, 0),),
    ],
)
def test_invalid_cut_order_or_budget(cuts: tuple[CutSpan, ...]) -> None:
    with pytest.raises(ReplayError):
        intersect(cuts, (), AudioFrameClock((0,), (8000,), 8000, Fraction(1, 8000)), fps=10)


def test_empty_support_and_all_removed_are_explicit_failures() -> None:
    with pytest.raises(ReplayError, match="No complete"):
        intersect(
            (CutSpan(0, 10, 0),), (), AudioFrameClock((1,), (1,), 8000, Fraction(1, 8000)), fps=10
        )
    with pytest.raises(ReplayError, match="every retained"):
        intersect(
            (CutSpan(20, 30, 0),),
            (),
            AudioFrameClock((0,), (8000,), 8000, Fraction(1, 8000)),
            fps=10,
        )


def test_label_after_removed_ranges_is_unchanged() -> None:
    assert intersect(
        (CutSpan(0, 10, 0),),
        (ClockLabel("外", 2.0, 2.1, "outside-existing-cuts"),),
        AudioFrameClock((1600,), (8000,), 8000, Fraction(1, 8000)),
        fps=10,
    ).cuts == (CutSpan(2, 10, 0),)


def write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def bind(path: Path) -> dict[str, str]:
    return {"path": str(path), "sha256": file_digest(path)}


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "edits/work").mkdir(parents=True)
    clock = write(
        tmp_path / "clock.json",
        {
            "streams": [{"sample_rate": "8000", "time_base": "1/8000"}],
            "frames": [{"pts": 1200, "nb_samples": 6400}],
        },
    )
    labels = write(
        tmp_path / "labels.json",
        {
            "clock": "source-presentation",
            "parentSHA256": {str(clock): file_digest(clock)},
            "labels": [asdict(ClockLabel("声", 0.3, 0.7, "raw"))],
        },
    )
    cuts = write(
        tmp_path / "cuts.json",
        {
            "version": 1,
            "clock": "source-presentation",
            "fps": 10,
            "sourceFrames": 10,
            "cuts": [asdict(CutSpan(0, 10, 0))],
            "sourceQuiet": [],
            "parentSHA256": {str(labels): file_digest(labels), str(clock): file_digest(clock)},
        },
    )
    return write(
        tmp_path / "config.json",
        {
            "version": 1,
            "artifacts": {"cuts": bind(cuts), "labels": bind(labels), "audioClock": bind(clock)},
        },
    )


def test_cli_preserves_inputs_and_publishes_separate_candidate(config: Path) -> None:
    output = config.parent / "edits/work/revised.json"
    before = file_digest(config.parent / "cuts.json")
    assert main([str(config), str(output)]) == 0
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["cuts"] == [
        {"source_start_frame": 2, "source_end_frame": 9, "output_start_frame": 0}
    ]
    assert document["audioSupport"]["removedFrames"] == [[0, 2], [9, 10]]
    assert document["deliveryComplete"] is False
    assert document["nonSpeechRemovalVerified"] is False
    assert document["sourceQuiet"] == []
    assert file_digest(config.parent / "cuts.json") == before
    with pytest.raises(ReplayError, match="new repository"):
        run(config, output)


@pytest.mark.parametrize("field,value", [("clock", "edited"), ("fps", True), ("sourceFrames", 0)])
def test_invalid_plan_header(config: Path, field: str, value: object) -> None:
    cuts = config.parent / "cuts.json"
    document = json.loads(cuts.read_text(encoding="utf-8"))
    document[field] = value
    write(cuts, document)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["artifacts"]["cuts"] = bind(cuts)
    write(config, data)
    with pytest.raises(ReplayError, match="candidate cut plan"):
        run(config, config.parent / "edits/work/new.json")


def test_rejects_mismatched_lineage_and_extent(config: Path) -> None:
    cuts = config.parent / "cuts.json"
    document = json.loads(cuts.read_text(encoding="utf-8"))
    document["parentSHA256"] = {}
    write(cuts, document)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["artifacts"]["cuts"] = bind(cuts)
    write(config, data)
    with pytest.raises(ReplayError, match="identical"):
        run(config, config.parent / "edits/work/new.json")


def test_rejects_extent(config: Path) -> None:
    cuts = config.parent / "cuts.json"
    document = json.loads(cuts.read_text(encoding="utf-8"))
    document["sourceFrames"] = 9
    write(cuts, document)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["artifacts"]["cuts"] = bind(cuts)
    write(config, data)
    with pytest.raises(ReplayError, match="extent"):
        run(config, config.parent / "edits/work/new.json")


def test_changed_pin_and_invalid_config(config: Path) -> None:
    (config.parent / "clock.json").write_text("{}", encoding="utf-8")
    with pytest.raises(StageError):
        run(config, config.parent / "edits/work/new.json")
    write(config, {"version": 2, "artifacts": {}})
    with pytest.raises(ReplayError, match="bindings"):
        run(config, config.parent / "edits/work/new.json")


def test_paths_and_external_json_are_not_trusted(config: Path, tmp_path: Path) -> None:
    link = tmp_path / "link.json"
    link.symlink_to(config)
    with pytest.raises(ReplayError, match="canonical"):
        _local(link)
    with pytest.raises(ReplayError, match="canonical"):
        _local(tmp_path.parent / "outside.json", output=True)
    with pytest.raises(ReplayError, match="bounded"):
        _local(tmp_path)
    with pytest.raises(ReplayError, match="new repository"):
        _local(tmp_path / "not-work.json", output=True)
    with pytest.raises(ReplayError, match="explicit"):
        _binding({"path": 1, "sha256": "bad"})


@pytest.mark.parametrize(
    "rows", [None, [], [{"source_start_frame": True}], [{"source_start_frame": 0}]]
)
def test_malformed_cuts(rows: object) -> None:
    with pytest.raises(ReplayError):
        _cuts({"cuts": rows})


def test_speech_inside_decoded_audio_may_start_in_the_trimmed_partial_frame() -> None:
    # 10/6 (2026-10-22): audio from 0.901 s, first whole frame 28 (0.9333 s), speech at 0.931 s.
    clock = AudioFrameClock((7208,), (65536,), 8000, Fraction(1, 8000))
    result = intersect(
        (CutSpan(0, 300, 0),), (ClockLabel("開始", 0.931, 1.354, "a"),), clock, fps=30
    )
    assert result.removed == ((0, 28), (272, 300))
    assert result.cuts == (CutSpan(28, 272, 0),)
    with pytest.raises(ReplayError, match="recognized"):
        intersect((CutSpan(0, 300, 0),), (ClockLabel("点", 0.931, 0.931, "b"),), clock, fps=30)


def test_a_hole_in_the_audio_stream_splits_the_cut_across_it() -> None:
    # Audio 0-0.8 s, then nothing until 2.5 s (lost packets), then 2.5-4 s; a short 0.5 s gap
    # at 3 s stays inside the cut as before.
    clock = AudioFrameClock(
        (0, 6400, 20000, 28000), (6400, 1600, 4000, 4000), 8000, Fraction(1, 8000)
    )
    result = intersect((CutSpan(0, 40, 0),), (), clock, fps=10)
    assert result.cuts == (CutSpan(0, 10, 0), CutSpan(25, 40, 10))
    assert result.removed == ((10, 25),)
    assert (result.first_frame, result.end_frame) == (0, 40)


def test_a_silent_label_over_an_audio_hole_is_removed_and_reported() -> None:
    # 11/03 (2026-11-04): a 1.97 s source hole, ASR text over it with 20 ms of samples.
    clock = AudioFrameClock((0, 20000), (8000, 8000), 8000, Fraction(1, 8000))
    labels = (ClockLabel("声", 1.5, 1.7, "raw:1"), ClockLabel("縁", 0.99, 2.505, "raw:2"))
    result = intersect((CutSpan(0, 40, 0),), labels, clock, fps=10)
    assert result.removed == ((10, 25), (35, 40))
    assert result.silent_labels == labels


@pytest.mark.parametrize(
    "label",
    [
        ClockLabel("聞こえる", 0.8, 1.5, "raw:1"),  # 0.2 s of samples before the hole
        ClockLabel("点", 1.5, 1.5, "raw:2"),
    ],
)
def test_audible_speech_or_a_point_in_an_audio_hole_is_refused(label: ClockLabel) -> None:
    clock = AudioFrameClock((0, 20000), (8000, 8000), 8000, Fraction(1, 8000))
    with pytest.raises(ReplayError, match="intersects recognized speech"):
        intersect((CutSpan(0, 40, 0),), (label,), clock, fps=10)


def test_speech_across_a_whole_audio_hole_keeps_both_ends_and_is_kept() -> None:
    # 11/13 (2026-11-14): 「治」 recognized from before a 2 s source hole to after it.
    clock = AudioFrameClock((0, 20000), (8000, 8000), 8000, Fraction(1, 8000))
    label = ClockLabel("治", 0.8, 2.7, "raw:1")
    result = intersect((CutSpan(0, 40, 0),), (label,), clock, fps=10)
    assert result.removed == ((10, 25), (35, 40))
    assert result.cuts == (CutSpan(0, 10, 0), CutSpan(25, 35, 10))
    assert result.silent_labels == ()


def test_speech_starting_in_the_partial_frame_before_a_hole_is_kept() -> None:
    # 11/24 (2026-11-24): 「で」 recognized from 439.0157 s, inside the last partial frame of
    # audio (which ends 439.022 s), across a 1.067 s source hole, to 0.24 s after it.
    clock = AudioFrameClock((0, 16712), (8176, 15288), 8000, Fraction(1, 8000))
    label = ClockLabel("で", 1.0157, 2.332, "raw:1")
    result = intersect((CutSpan(0, 40, 0),), (label,), clock, fps=10)
    assert result.removed == ((10, 21),)
    assert result.cuts == (CutSpan(0, 10, 0), CutSpan(21, 40, 10))
    assert result.silent_labels == ()


def test_speech_starting_inside_a_hole_is_refused() -> None:
    clock = AudioFrameClock((0, 16712), (8176, 15288), 8000, Fraction(1, 8000))
    with pytest.raises(ReplayError, match="intersects recognized speech"):
        intersect((CutSpan(0, 40, 0),), (ClockLabel("で", 1.5, 2.332, "raw:1"),), clock, fps=10)


def test_a_whole_removed_frame_of_decoded_audio_under_a_bridging_label_is_not_bridged() -> None:
    decoded = ((Fraction(0), Fraction(11, 10)), (Fraction(5, 2), Fraction(4)))
    assert not _bridges_holes(Fraction(4, 5), Fraction(27, 10), ((10, 25),), 10, decoded)
    assert _bridges_holes(
        Fraction(4, 5), Fraction(27, 10), ((10, 25),), 10, ((Fraction(0), Fraction(1)),)
    )
    assert not _bridges_holes(
        Fraction(4, 5), Fraction(2), ((10, 25),), 10, ((Fraction(0), Fraction(1)),)
    )
    assert not _bridges_holes(Fraction(4, 5), Fraction(9, 10), ((10, 25),), 10, decoded)


def test_a_short_cut_mostly_inside_a_sub_second_hole_is_split_around_it() -> None:
    # eWgX9jkjNpA (2026-11-03): a 0.998 s hole left 1538 samples for a 1.03 s cut.
    clock = AudioFrameClock((0, 15000), (7000, 8000), 8000, Fraction(1, 8000))
    result = intersect((CutSpan(5, 12, 0), CutSpan(14, 23, 7)), (), clock, fps=10)
    assert result.cuts == (CutSpan(5, 8, 0), CutSpan(19, 23, 3))
    assert result.removed == ((8, 12), (14, 19))


def test_the_rate_bound_is_the_clocked_audio_stages_own() -> None:
    assert float(RATE_CHANGE) == caption_native_continuation.MAXIMUM_RATE_CHANGE


def test_speech_ending_with_the_audio_is_kept_despite_its_microsecond_rounding() -> None:
    # 11/11 (2026-11-11): audio ends 1.0222292 s, its last word at 1.022230 s (written rounded up).
    clock = AudioFrameClock((0,), (49067,), 48000, Fraction(1, 48000))
    result = intersect((CutSpan(0, 40, 0),), (ClockLabel("す!", 0.9, 1.02223, "a"),), clock, fps=30)
    assert result.removed == ((30, 40),)
    assert result.cuts == (CutSpan(0, 30, 0),)
    with pytest.raises(ReplayError, match="recognized"):
        intersect((CutSpan(0, 40, 0),), (ClockLabel("す!", 0.9, 1.022232, "a"),), clock, fps=30)
