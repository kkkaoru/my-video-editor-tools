import json
from pathlib import Path

import pytest

from replay import multi_speaker_assign as assign
from replay import multi_speaker_config as settings
from replay.core import ReplayError
from replay.diarized_words import SpeechSegment

CONFIG = {
    "version": 1,
    "still": {"at": 0, "crop": [0, 0, 2, 2]},
    "speakers": [
        {"id": "left", "name": "a", "face": [0, 0, 2, 2], "enroll": [[0, 1]]},
        {"id": "right", "name": "b", "face": [0, 0, 2, 2], "enroll": [[2, 3]]},
    ],
    "captions": {"fontSize": 52, "wrap": 9, "iconSize": 200, "iconTop": 48, "gap": 24,
                 "unassignedTop": 700},
}  # fmt: skip
SEGMENTS = [
    SpeechSegment(0.0, 1.5, 7), SpeechSegment(2.0, 3.0, 4), SpeechSegment(4.0, 6.0, 7),
    SpeechSegment(5.0, 5.5, 4), SpeechSegment(8.0, 9.0, 9),
]  # fmt: skip


def label(start: float, end: float) -> settings.Label:
    return settings.Label(start, end, "や")


def test_enrolment_names_the_diarized_numbers() -> None:
    assert assign.numbers(settings.validated(CONFIG), SEGMENTS) == {7: "left", 4: "right"}


def test_a_speaker_enrolled_twice_owns_both_numbers_merged_into_one() -> None:
    twice = {**CONFIG, "speakers": [
        {"id": "left", "name": "a", "face": [0, 0, 2, 2], "enroll": [[0, 1], [8, 9]]},
        {"id": "right", "name": "b", "face": [0, 0, 2, 2], "enroll": [[2, 3]]},
    ]}  # fmt: skip
    named = assign.numbers(settings.validated(twice), SEGMENTS)
    assert named == {7: "left", 9: "left", 4: "right"}
    assert assign.merged(SEGMENTS + [SpeechSegment(10.0, 11.0, 2)], named) == [
        SpeechSegment(0.0, 1.5, 7), SpeechSegment(2.0, 3.0, 4), SpeechSegment(4.0, 6.0, 7),
        SpeechSegment(5.0, 5.5, 4), SpeechSegment(8.0, 9.0, 7), SpeechSegment(10.0, 11.0, 2),
    ]  # fmt: skip
    found = assign.assigned(settings.validated(twice), [label(8.2, 8.4)], SEGMENTS)
    assert found["labels"] == ["left"]
    assert found["numbers"] == {"7": "left", "9": "left", "4": "right"}


def test_two_speakers_on_one_number_are_refused() -> None:
    with pytest.raises(ReplayError, match="enrol the same"):
        assign.numbers(settings.validated(CONFIG), [SpeechSegment(0.0, 3.0, 1)])


def test_an_enrolment_nobody_speaks_in_is_refused() -> None:
    with pytest.raises(ReplayError, match="No diarized speaker"):
        assign.numbers(settings.validated(CONFIG), [SpeechSegment(5.0, 6.0, 1)])


def test_a_word_takes_its_dominant_or_near_speaker() -> None:
    named = {7: "left", 4: "right"}
    assert assign.speaker_of(label(0.2, 0.8), SEGMENTS, named) == "left"
    assert assign.speaker_of(label(4.9, 5.6), SEGMENTS, named) == "unassigned"  # overlapped
    assert assign.speaker_of(label(4.0, 5.2), SEGMENTS, named) == "left"
    assert assign.speaker_of(label(3.2, 3.4), SEGMENTS, named) == "right"  # near one speaker
    assert assign.speaker_of(label(7.0, 7.2), SEGMENTS, named) == "unassigned"  # near none
    assert assign.speaker_of(label(8.2, 8.4), SEGMENTS, named) == "unassigned"  # unnamed number


def test_the_leading_speaker_needs_no_dominance() -> None:
    named = {7: "left", 4: "right"}
    assert assign.leading(label(4.9, 5.6), SEGMENTS, named) == "left"
    assert assign.leading(label(7.0, 7.2), SEGMENTS, named) == "unassigned"
    assert assign.leading(label(8.2, 8.4), SEGMENTS, named) == "unassigned"


def test_a_word_is_measured_only_against_the_turns_that_can_reach_it() -> None:
    index = assign.starts_of(SEGMENTS)
    assert assign.nearby(label(4.9, 5.6), SEGMENTS, index) == [SEGMENTS[2], SEGMENTS[3]]
    assert assign.nearby(label(3.2, 3.4), SEGMENTS, index) == [SEGMENTS[1]]  # near, not over
    # a candidate by its start (the longest turn is 2 s) that adds nothing: same answer as all turns
    assert assign.nearby(label(7.0, 7.2), SEGMENTS, index) == [SEGMENTS[3]]
    named = {7: "left", 4: "right"}
    assert assign.speaker_of(label(7.0, 7.2), [SEGMENTS[3]], named) == "unassigned"
    # a long turn that began long before the word still reaches it
    long_turn = [SpeechSegment(0.0, 20.0, 7), SpeechSegment(15.0, 16.0, 4)]
    assert assign.nearby(label(18.0, 18.5), long_turn, assign.starts_of(long_turn)) == [
        SpeechSegment(0.0, 20.0, 7), SpeechSegment(15.0, 16.0, 4)
    ]  # fmt: skip
    assert assign.nearby(label(1.0, 2.0), [], assign.starts_of([])) == []


def test_a_run_inside_a_turn_is_bridged_where_the_lead_agrees() -> None:
    speakers = ["left", "unassigned", "unassigned", "unassigned", "left", "unassigned", "right"]
    leads = ["left", "left", "unassigned", "right", "left", "left", "right"]
    assert assign.bridged(speakers, leads) == [
        "left", "left", "left", "unassigned", "left", "unassigned", "right"
    ]  # fmt: skip


def test_runs_at_the_edges_stay_unassigned() -> None:
    assert assign.bridged(["unassigned", "left", "unassigned"], ["left", "left", "left"]) == [
        "unassigned", "left", "unassigned"
    ]  # fmt: skip


def test_the_document_counts_each_speaker() -> None:
    labels = [label(0.2, 0.8), label(2.2, 2.4), label(4.9, 5.6)]
    turns = [SpeechSegment(0.0, 1.5, 7), SpeechSegment(2.0, 6.0, 4), SpeechSegment(4.5, 6.0, 7)]
    assert assign.assigned(settings.validated(CONFIG), labels, turns) == {
        "version": 2, "numbers": {"7": "left", "4": "right"},
        "counts": {"left": 1, "right": 1, "unassigned": 1},
        "labels": ["left", "right", "unassigned"],
    }  # fmt: skip


def test_the_cli_writes_the_document_once(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    labels = [{"start": 0.2, "end": 0.8, "text": "や"}, {"start": 2.2, "end": 2.4, "text": "う"}]
    (tmp_path / "labels.json").write_text(json.dumps({"labels": labels}), "utf-8")
    segments = [{"start": 0.0, "end": 1.5, "speaker": 1}, {"start": 2.0, "end": 3.0, "speaker": 2}]
    (tmp_path / "d.json").write_text(json.dumps({"segments": segments}), "utf-8")
    arguments = [
        str(tmp_path / name) for name in ("config.json", "d.json", "labels.json", "o.json")
    ]
    assert assign.main(arguments) == 0
    assert json.loads((tmp_path / "o.json").read_text("utf-8"))["labels"] == ["left", "right"]
    with pytest.raises(ReplayError, match="exists already"):
        assign.main(arguments)


def test_a_short_flicker_takes_the_steady_speaker() -> None:
    turns = [SpeechSegment(0.0, 3.0, 1), SpeechSegment(3.0, 3.4, 2), SpeechSegment(3.4, 6.0, 1)]
    assert [turn.speaker for turn in assign.steadied(turns)] == [1, 1, 1]


def test_turns_spoken_together_keep_their_speakers() -> None:
    turns = [SpeechSegment(0.0, 3.0, 1), SpeechSegment(1.0, 2.5, 2), SpeechSegment(3.0, 6.0, 1)]
    assert [turn.speaker for turn in assign.steadied(turns)] == [1, 2, 1]


def test_a_long_answer_keeps_its_speaker() -> None:
    turns = [SpeechSegment(0.0, 2.0, 1), SpeechSegment(2.0, 6.0, 2)]
    assert [turn.speaker for turn in assign.steadied(turns)] == [1, 2]


def test_the_cli_leaves_an_overlaps_config_to_the_overlap_step(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps({**CONFIG, "overlaps": True}), "utf-8")
    with pytest.raises(ReplayError, match="multi_speaker_overlap assign"):
        assign.main([str(tmp_path / "config.json"), "d.json", "l.json", str(tmp_path / "o.json")])


def test_filled_takes_the_lead_then_the_nearest_speaker() -> None:
    labels = [settings.Label(0, 1, "a"), settings.Label(1, 2, "b"), settings.Label(5, 6, "c"),
              settings.Label(9, 10, "d")]  # fmt: skip
    speakers = ["left", "unassigned", "unassigned", "right"]
    leads = ["left", "right", "unassigned", "right"]
    assert assign.filled(labels, speakers, leads) == ["left", "right", "right", "right"]
    assert assign.filled(labels[:1], ["unassigned"], ["unassigned"]) == ["unassigned"]


def test_assign_all_leaves_no_word_unassigned() -> None:
    labels = [label(0.2, 0.8), label(2.2, 2.4), label(4.9, 5.6)]
    turns = [SpeechSegment(0.0, 1.5, 7), SpeechSegment(2.0, 6.0, 4), SpeechSegment(4.5, 6.0, 7)]
    found = assign.assigned(settings.validated({**CONFIG, "assignAll": True}), labels, turns)
    assert found["labels"] == ["left", "right", "right"]
    with pytest.raises(ReplayError, match="voiceOnly are true or false"):
        settings.validated({**CONFIG, "assignAll": 1})
