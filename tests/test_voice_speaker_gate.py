"""Only the recording's own speaker stays in its separated voice, and nothing else changes."""

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from replay import voice_repair_models as models
from replay import voice_speaker_gate as gate
from replay.core import ReplayError
from replay.separation_window_pipeline import pcm_layout
from replay.stages import file_digest

RATE = 44_100
SPEAKER, OTHER, FAINT, LOUD = 8000, -8000, 100, 16000


def write_stem(path: Path, levels: list[tuple[float, float, int]], seconds: int) -> Path:
    """A 16-bit stereo stem, zero except each (start, end, level) span held at its level."""
    samples = np.zeros(seconds * RATE * 2, np.int16)
    for start, end, level in levels:
        samples[int(start) * RATE * 2 : int(end) * RATE * 2] = level
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(samples.tobytes())
    return path


def by_level(samples: models.Samples, _rate: int) -> np.ndarray:
    """A stand-in x-vector: positive samples are the speaker, negative ones another voice."""
    return np.array([1.0, 0.0] if float(samples.mean()) > 0 else [0.0, 1.0])


def at(path: Path, second: float) -> int:
    offset, frames = pcm_layout(path)
    stem = np.memmap(path, np.int16, "r", offset, (frames * 2,))
    return int(stem[int(second * RATE) * 2])


def test_windows_overlap_inside_a_span_and_a_span_too_short_to_judge_has_none() -> None:
    assert gate.windows([(0.0, 3.0), (5.0, 5.3), (6.0, 6.6)]) == [
        (0, (0.0, 1.5)),
        (0, (0.75, 2.25)),
        (0, (1.5, 3.0)),
        (2, (6.0, 6.6)),
    ]


def test_the_dominant_voice_ignores_a_minority() -> None:
    vectors = np.array([[2.0, 0.0]] * 8 + [[0.0, 3.0]] * 2)
    assert gate.dominant(vectors).tolist() == [1.0, 0.0]


def test_a_low_window_among_the_speaker_s_stays_and_a_low_span_does_not() -> None:
    similarities = [0.9, 0.9, 0.1, 0.9, 0.9, 0.1, 0.1, 0.1]
    owners = [0, 0, 0, 0, 0, 1, 1, 1]
    assert gate.other_voices(similarities, owners) == [
        False, False, False, False, False, True, True, True,
    ]  # fmt: skip


def test_spans_join_when_they_touch_or_lie_within_the_gap() -> None:
    assert gate.merged([(3.0, 4.0), (0.0, 1.0), (1.0, 2.0)]) == [(0.0, 2.0), (3.0, 4.0)]
    assert gate.merged([(0.0, 1.0), (2.0, 3.0)], gap=1.0) == [(0.0, 3.0)]


def test_a_window_s_own_part_ends_where_the_next_one_in_its_span_starts() -> None:
    found = [(0, (0.0, 1.5)), (0, (0.75, 2.25)), (0, (1.5, 3.0)), (2, (6.0, 6.6))]
    assert gate.window_cores(found) == [(0.0, 0.75), (0.75, 1.5), (1.5, 3.0), (6.0, 6.6)]


def test_only_stretches_holding_five_seconds_of_low_windows_count_and_only_those_windows() -> None:
    assert gate.lasting([(0.0, 1.0), (2.0, 3.5), (5.0, 6.0)]) == []
    assert gate.lasting([(0.0, 3.0), (4.0, 7.0)]) == [(0.0, 3.0), (4.0, 7.0)]


def test_another_voice_and_faint_sound_become_zeros_and_the_speaker_stays(tmp_path: Path) -> None:
    vocals = write_stem(
        tmp_path / "vocals.wav",
        [(0, 10, SPEAKER), (10, 20, OTHER), (20, 21, FAINT), (21, 22, LOUD), (22, 40, SPEAKER)],
        seconds=40,
    )
    before = file_digest(vocals)
    (tmp_path / "out").mkdir()
    receipt = gate.gate(
        vocals,
        tmp_path / "out",
        spans=[(0.0, 10.0), (10.0, 20.0), (22.0, 40.0)],
        embedding=by_level,
    )
    gated = tmp_path / "out" / "vocals.wav"
    assert file_digest(vocals) == before
    assert receipt["sourceSHA256"] == before
    assert receipt["otherVoiceSpans"] == [[10.0, 20.0]]
    assert receipt["otherVoiceSeconds"] == 10.0
    assert receipt["voicedSeconds"] == 38.0
    assert receipt["qualityApproved"] is False
    assert at(gated, 5.0) == SPEAKER
    assert at(gated, 15.0) == 0
    assert at(gated, 20.5) == 0
    assert at(gated, 21.5) == LOUD
    assert at(gated, 30.0) == SPEAKER


def test_a_short_low_stretch_is_the_speaker_shouting_and_stays(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    vocals = write_stem(
        tmp_path / "in" / "vocals.wav",
        [(0, 15, SPEAKER), (15, 18, OTHER), (18, 40, SPEAKER)],
        seconds=40,
    )
    receipt = gate.gate(vocals, tmp_path, spans=[(0.0, 40.0)], embedding=by_level)
    assert receipt["otherVoiceSpans"] == []
    assert at(tmp_path / "vocals.wav", 16.0) == OTHER


def test_a_stem_without_a_voice_stays_as_it_is(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    vocals = write_stem(tmp_path / "in" / "vocals.wav", [(0, 1, FAINT), (1, 2, LOUD)], seconds=3)
    receipt = gate.gate(vocals, tmp_path, spans=[], embedding=by_level)
    assert receipt["otherVoiceSeconds"] == 0
    assert receipt["faintSeconds"] == 0
    assert at(tmp_path / "vocals.wav", 0.5) == FAINT
    assert at(tmp_path / "vocals.wav", 1.5) == LOUD


def test_faint_follows_the_voice_s_own_level_so_a_quieter_stem_loses_the_same(
    tmp_path: Path,
) -> None:
    (tmp_path / "in").mkdir()
    vocals = write_stem(
        tmp_path / "in" / "vocals.wav", [(0, 8, SPEAKER // 4), (10, 11, FAINT // 4)], seconds=12
    )
    receipt = gate.gate(vocals, tmp_path, spans=[(0.0, 8.0)], embedding=by_level)
    assert receipt["faintSeconds"] == 1.0
    assert at(tmp_path / "vocals.wav", 10.5) == 0


def test_a_stem_that_is_not_16_bit_stereo_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "mono.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(b"\0\0" * 100)
    with pytest.raises(ReplayError, match="16-bit stereo"):
        gate.gate(path, tmp_path, spans=[], embedding=by_level)


def test_main_writes_the_receipt_last_from_what_silero_hears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "in").mkdir()
    vocals = write_stem(tmp_path / "in" / "vocals.wav", [(0, 8, SPEAKER)], seconds=8)
    binary, model = tmp_path / "vad", tmp_path / "model"
    binary.write_bytes(b"binary")
    model.write_bytes(b"model")
    calls: list[object] = []

    def detect(*arguments: object) -> str:
        calls.append(arguments)
        return "Speech segment 0: start = 0.00, end = 800.00\n"

    monkeypatch.setattr(gate, "detect", detect)
    monkeypatch.setattr(models, "load_embedding", lambda _path: by_level)
    directory = tmp_path / "out"
    arguments = [
        str(vocals), str(directory), "--speaker", str(tmp_path / "speaker"),
        "--vad-binary", str(binary), "--vad-binary-sha256", file_digest(binary),
        "--vad-model", str(model), "--vad-model-sha256", file_digest(model), "--ffmpeg", "/ffmpeg",
    ]  # fmt: skip
    assert gate.main(arguments) == 0
    assert calls == [(vocals, "/ffmpeg", binary, model, directory)]
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["voicedSeconds"] == 8.0
    assert receipt["voice"]["path"] == str(directory / "vocals.wav")
    assert json.loads(capsys.readouterr().out) == {
        "voicedSeconds": 8.0, "otherVoiceSeconds": 0, "faintSeconds": 0,
    }  # fmt: skip


def test_main_refuses_a_voice_detector_off_its_pin(tmp_path: Path) -> None:
    binary = tmp_path / "vad"
    binary.write_bytes(b"binary")
    arguments = [
        str(tmp_path / "vocals.wav"), str(tmp_path / "out"), "--speaker", str(tmp_path),
        "--vad-binary", str(binary), "--vad-binary-sha256", "0" * 64,
        "--vad-model", str(binary), "--vad-model-sha256", file_digest(binary), "--ffmpeg", "/f",
    ]  # fmt: skip
    with pytest.raises(ReplayError, match="does not match its pin"):
        gate.main(arguments)
