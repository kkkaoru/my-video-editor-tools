import json
from pathlib import Path

import numpy as np
import pytest

from replay import multi_speaker_config as settings
from replay import multi_speaker_overlap as overlap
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
    "overlaps": True,
}  # fmt: skip
# left (1) alone 0-1.5, both 1.5-2, right (2) alone 2-4
SEGMENTS = [SpeechSegment(0.0, 2.0, 1), SpeechSegment(1.5, 4.0, 2)]


@pytest.fixture(autouse=True)
def kana_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Readings without a dictionary: hiragana as katakana, everything else as written."""
    monkeypatch.setattr(overlap, "readings", lambda text: "".join(
        chr(ord(char) + 0x60) if "ぁ" <= char <= "ゖ" else char for char in text))  # fmt: skip


def float_wave(path: Path, samples: np.ndarray) -> None:
    body = samples.astype("<f4").tobytes()
    header = (b"RIFF" + (36 + len(body)).to_bytes(4, "little") + b"WAVEfmt "
              + (16).to_bytes(4, "little") + (3).to_bytes(2, "little") + (1).to_bytes(2, "little")
              + (16000).to_bytes(4, "little") + (64000).to_bytes(4, "little")
              + (4).to_bytes(2, "little") + (32).to_bytes(2, "little")
              + b"data" + len(body).to_bytes(4, "little"))  # fmt: skip
    path.write_bytes(header + body)


def test_regions_are_where_two_speakers_talk_long_enough() -> None:
    segments = [SpeechSegment(0, 2, 1), SpeechSegment(1.5, 3, 2), SpeechSegment(2.9, 3.05, 1)]
    assert overlap.regions(segments) == [(1.5, 2.0)]


def test_regions_are_grouped_into_padded_clips() -> None:
    assert overlap.grouped([(0.5, 1.0), (2.0, 3.0), (5.0, 6.0), (20.0, 21.0)], 21.5) == [
        ((0.0, 7.0), [(0.5, 1.0), (2.0, 3.0), (5.0, 6.0)]),
        ((19.0, 21.5), [(20.0, 21.0)]),
    ]  # fmt: skip


def test_waves_round_trip_in_both_forms(tmp_path: Path) -> None:
    overlap.write_wave(tmp_path / "a.wav", np.array([0.0, 0.5, -2.0], np.float32))
    assert overlap.read_wave(tmp_path / "a.wav").tolist() == pytest.approx(
        [0.0, 0.2475, -0.99], abs=1e-4
    )
    float_wave(tmp_path / "f.wav", np.array([0.25, -0.5]))
    assert overlap.read_wave(tmp_path / "f.wav").tolist() == [0.25, -0.5]


def test_other_waves_are_refused(tmp_path: Path) -> None:
    (tmp_path / "x.wav").write_bytes(b"RIFF....WAVEjunk" + bytes(40))
    with pytest.raises(ReplayError, match="not a WAV file"):
        overlap.read_wave(tmp_path / "x.wav")
    overlap.write_wave(tmp_path / "a.wav", np.zeros(4, np.float32))
    data = bytearray((tmp_path / "a.wav").read_bytes())
    data[24:28] = (44100).to_bytes(4, "little")
    (tmp_path / "a.wav").write_bytes(bytes(data))
    with pytest.raises(ReplayError, match="16 kHz mono"):
        overlap.read_wave(tmp_path / "a.wav")


def test_clips_write_the_separation_request(tmp_path: Path) -> None:
    overlap.write_wave(tmp_path / "mono.wav", np.full(10 * 16000, 0.1, np.float32))
    segments = [SpeechSegment(1.0, 5.0, 1), SpeechSegment(4.0, 6.0, 2)]
    report = overlap.clips(segments, tmp_path / "mono.wav", Path("m.mlpackage"), tmp_path, None)
    assert report == {"clips": 1, "regions": 1, "seconds": 3.0}
    request = json.loads((tmp_path / "request.json").read_text("utf-8"))
    assert request == {"library": "", "model": "m.mlpackage", "runs_on": "gpu", "clips": [
        {"input": str(tmp_path / "clips" / "00000.wav"),
         "outputs": [str(tmp_path / "clips" / "00000.track0.wav"),
                     str(tmp_path / "clips" / "00000.track1.wav")]}]}  # fmt: skip
    assert len(overlap.read_wave(tmp_path / "clips" / "00000.wav")) == 48000


def test_lone_speech_frames_exclude_the_other_speaker() -> None:
    assert overlap.alone(SEGMENTS, (0.5, 2.0), 1, 150).tolist() == [True] * 100 + [False] * 50


def test_a_track_preference_needs_enough_lone_speech() -> None:
    loud, quiet = np.full(4800, 0.1, np.float32), np.full(4800, 0.01, np.float32)
    assert overlap.preference([loud, quiet], np.ones(30, bool)) == pytest.approx(20.0)
    assert overlap.preference([loud, quiet], np.ones(29, bool)) is None
    assert overlap.level_db(np.zeros(3, np.float32)) == -120.0


def test_the_mapping_needs_a_clear_contrast() -> None:
    assert overlap.mapping({"left": 10.0, "right": -10.0}) == {"left": 0, "right": 1}
    assert overlap.mapping({"left": 20.0, "right": 30.0}) == {"left": 1, "right": 0}
    assert overlap.mapping({"left": 20.0, "right": 18.0}) is None
    assert overlap.mapping({"left": None, "right": -5.0}) == {"left": 0, "right": 1}
    assert overlap.mapping({"left": -1.0, "right": None}) is None
    assert overlap.mapping({"left": None, "right": None}) is None


def separated_clip(tmp_path: Path) -> None:
    """One clip of 0-3 s whose track 0 holds the left voice and track 1 the right one."""
    louder = np.zeros(48000, np.float32)
    louder[:16000] = 0.5
    other = np.zeros(48000, np.float32)
    other[24000:] = 0.5
    folder = tmp_path / "clips"
    folder.mkdir()
    float_wave(folder / "00000.track0.wav", louder + 0.001)
    float_wave(folder / "00000.track1.wav", other + 0.001)
    clip = {
        "start": 0.0,
        "end": 3.0,
        "regions": [[1.5, 2.0]],
        "tracks": [str(folder / "00000.track0.wav"), str(folder / "00000.track1.wav")],
    }
    (tmp_path / "clips.json").write_text(json.dumps({"clips": [clip]}), "utf-8")


def test_tracks_are_joined_per_speaker(tmp_path: Path) -> None:
    separated_clip(tmp_path)
    report = overlap.tracks(settings.validated(CONFIG), SEGMENTS, tmp_path)
    assert report == {"clips": 1, "mapped": 1}
    document = json.loads((tmp_path / "tracks.json").read_text("utf-8"))
    assert document == {
        "version": 1,
        "mapped": [{"left": 0, "right": 1}],
        "rows": {"left": [[0.0, 0.0, 3.0, 0]], "right": [[0.0, 0.0, 3.0, 0]]},
    }
    assert len(overlap.read_wave(tmp_path / "left.wav")) == 5 * 16000


def test_tracks_need_listed_clips(tmp_path: Path) -> None:
    (tmp_path / "clips.json").write_text('{"clips": {}}', "utf-8")
    with pytest.raises(ReplayError, match="lists no clips"):
        overlap.tracks(settings.validated(CONFIG), SEGMENTS, tmp_path)
    (tmp_path / "clips.json").write_text(
        '{"clips": [{"start": 0, "end": 1, "tracks": {}}]}', "utf-8"
    )
    with pytest.raises(ReplayError, match="lists no tracks"):
        overlap.tracks(settings.validated(CONFIG), SEGMENTS, tmp_path)


def test_own_words_come_back_to_the_source_clock_inside_the_regions() -> None:
    label = settings.Label
    rows = [[0.0, 10.0, 3.0, 0.0]]
    words = [
        label(1.1, 1.3, "や"),
        label(0.1, 0.3, "外"),
        label(1.2, 1.4, "無"),
        label(9, 9.5, "x"),
    ]
    assert overlap.own_words(words, rows, [[(11.0, 11.5)]], [(10.0, 11.25)]) == [
        (0, label(11.1, 11.3, "や"))
    ]  # fmt: skip


def test_an_echo_stays_with_the_louder_raw_speaker() -> None:
    label = settings.Label
    own = {"left": [label(1.0, 1.4, "いや"), label(2.0, 2.2, "a")],
           "right": [label(1.1, 1.4, "いや "), label(2.0, 2.2, "b")]}  # fmt: skip
    segments = [SpeechSegment(0.9, 1.5, 2), SpeechSegment(1.3, 1.5, 1)]
    assert overlap.unechoed(own, segments, {1: "left", 2: "right"}) == {
        "left": [label(2.0, 2.2, "a")],
        "right": [label(1.1, 1.4, "いや "), label(2.0, 2.2, "b")],
    }
    assert overlap.echoes(label(0, 1, "a"), label(0.6, 1.6, "a")) is False


def spliced_work(tmp_path: Path) -> list[settings.Label]:
    separated_clip(tmp_path)
    overlap.tracks(settings.validated(CONFIG), SEGMENTS, tmp_path)
    for who, words in (("left", [{"start": 1.5, "end": 1.9, "text": "あいう"}]),
                       ("right", [{"start": 1.6, "end": 1.95, "text": "かきく"}])):  # fmt: skip
        (tmp_path / f"asr-{who}").mkdir()
        (tmp_path / f"asr-{who}" / "labels.json").write_text(json.dumps({"labels": words}), "utf-8")
    label = settings.Label
    return [label(0.2, 0.6, "前"), label(1.6, 1.9, "あいうかきく"), label(2.5, 3.0, "後")]


def test_overlap_words_give_both_speakers_captions(tmp_path: Path) -> None:
    labels = spliced_work(tmp_path)
    document = overlap.spliced(settings.validated(CONFIG), labels, SEGMENTS, tmp_path)
    assert document["labels"] == ["left", "left", "right", "right"]
    assert document["words"] == [[0.2, 0.6, "前"], [1.5, 1.9, "あいう"], [1.6, 1.95, "かきく"],
                                 [2.5, 3.0, "後"]]  # fmt: skip
    assert document["counts"] == {"left": 2, "right": 2, "unassigned": 0}
    assert document["overlaps"] == {"clips": 1, "mapped": 1, "held": 0, "regions": 1,
                                    "replaced": 1, "added": {"left": 1, "right": 1}}  # fmt: skip


def test_voices_the_mixed_recognition_did_not_hear_leave_the_overlap_to_it(
    tmp_path: Path,
) -> None:
    labels = spliced_work(tmp_path)
    mixed = [labels[0], settings.Label(1.6, 1.9, "混ざった"), labels[2]]
    document = overlap.spliced(settings.validated(CONFIG), mixed, SEGMENTS, tmp_path)
    assert document["words"] == [[0.2, 0.6, "前"], [1.6, 1.9, "混ざった"], [2.5, 3.0, "後"]]
    assert document["overlaps"] == {"clips": 1, "mapped": 1, "held": 1, "regions": 0,
                                    "replaced": 0, "added": {"left": 0, "right": 0}}  # fmt: skip


def test_kept_voices_follow_the_transcribe_apps_rows() -> None:
    first = "キョウハイイテンキデスネアシタハアメ"
    assert overlap.kept_voices({"a": "キョウハイイテンキデスネ", "b": "アシタハアメ"}, first) == [
        "a", "b"]  # fmt: skip
    assert (
        overlap.kept_voices({"a": "キョウハイイテンキデスネ", "b": "ゼンゼンチガウ"}, first) == []
    )
    assert overlap.kept_voices({"a": "キョウハイイテンキデスネ", "b": "キョウハイイテンキ"},
                               first) == []  # fmt: skip
    assert overlap.kept_voices({"a": "キョウハイイテンキデスネ", "b": "アシタハアメ"},
                               "キョウハアシタハアメ") == []  # fmt: skip
    looping = "ハイ" * 10
    assert overlap.kept_voices({"a": "ゴ視聴アリガトウゴザイマシタ", "b": "アシタハアメ"},
                               looping) == ["b"]  # fmt: skip
    assert overlap.kept_voices({"a": "ア", "b": "アシタハアメダヨ"}, looping) == ["b"]
    assert overlap.kept_voices({"a": "アシタハアメ", "b": "キョウハハレ"}, looping) == ["a", "b"]


def test_loops_need_three_repeats_or_two_of_a_long_unit() -> None:
    assert overlap.loop_share("アアア") == 1.0
    assert overlap.loop_share("アイアイ") == 0.0
    assert overlap.loop_share("アイウエアイウエ") == 1.0
    assert overlap.loop_share("") == 0.0
    assert overlap.same_share("アイウエ", "アイウ") == 1.0
    assert overlap.support("", "アイウ") == 0.0


def test_the_cli_runs_each_step(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    labels = spliced_work(tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    rows = [{"start": item.start, "end": item.end, "text": item.text} for item in labels]
    (tmp_path / "labels.json").write_text(json.dumps({"labels": rows}), "utf-8")
    segments = [
        {"start": item.start, "end": item.end, "speaker": item.speaker} for item in SEGMENTS
    ]
    (tmp_path / "d.json").write_text(json.dumps({"segments": segments}), "utf-8")
    arguments = [
        "assign",
        str(tmp_path / "config.json"),
        str(tmp_path / "d.json"),
        str(tmp_path / "labels.json"),
        str(tmp_path),
        str(tmp_path / "out.json"),
    ]
    assert overlap.main(arguments) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == {"left": 2, "right": 2, "unassigned": 0}
    with pytest.raises(ReplayError, match="exists already"):
        overlap.main(arguments)
    assert overlap.main(["tracks", str(tmp_path / "config.json"), str(tmp_path / "d.json"),
                         str(tmp_path)]) == 0  # fmt: skip
    overlap.write_wave(tmp_path / "mono.wav", np.zeros(4 * 16000, np.float32))
    assert overlap.main(["clips", str(tmp_path / "d.json"), str(tmp_path / "mono.wav"), "m",
                         str(tmp_path / "cut"), "--first", "1"]) == 0  # fmt: skip


def test_number_rows_are_validated() -> None:
    assert overlap.pairs_of([[1, 2]]) == [(1.0, 2.0)]
    with pytest.raises(ReplayError, match="number rows"):
        overlap.numbers_of([["a"]])
    with pytest.raises(ReplayError, match="start, end"):
        overlap.pairs_of([[1, 2, 3]])


def test_splicing_needs_listed_clips(tmp_path: Path) -> None:
    spliced_work(tmp_path)
    (tmp_path / "tracks.json").write_text('{"mapped": {}, "rows": {}}', "utf-8")
    with pytest.raises(ReplayError, match="list no clips"):
        overlap.spliced(settings.validated(CONFIG), [], SEGMENTS, tmp_path)


def test_overlap_separation_refuses_a_speaker_on_two_numbers() -> None:
    twice = {**CONFIG, "speakers": [
        {"id": "left", "name": "a", "face": [0, 0, 2, 2], "enroll": [[0, 1], [8, 9]]},
        {"id": "right", "name": "b", "face": [0, 0, 2, 2], "enroll": [[2, 3]]},
    ]}  # fmt: skip
    segments = [SpeechSegment(0.0, 1.0, 1), SpeechSegment(2.0, 3.0, 2), SpeechSegment(8.0, 9.0, 3)]
    with pytest.raises(ReplayError, match="one diarization number a speaker"):
        overlap.single_numbers(settings.validated(twice), segments)
