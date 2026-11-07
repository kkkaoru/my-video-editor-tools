import importlib
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.cover_pitch import (
    VoiceFeatures,
    chroma,
    dtw_path,
    log_mel_features,
    read_wav_section,
    stacked_features,
    to_midi,
    unit_columns,
    voice_features,
    yin,
)


def test_yin_finds_a_sine_and_counts_its_frames() -> None:
    tone = np.sin(2 * np.pi * 220 * np.arange(16000) / 16000)
    frequency = yin(tone)
    assert len(frequency) == 94
    assert np.median(frequency) == pytest.approx(220, abs=0.5)


def test_yin_leaves_silence_unvoiced() -> None:
    assert yin(np.zeros(2000)).tolist() == [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


def test_yin_leaves_noise_mostly_unvoiced() -> None:
    noise = np.random.default_rng(1).normal(size=16000)
    assert (yin(noise) > 0).mean() < 0.1


def test_to_midi_marks_unvoiced_frames_as_nan() -> None:
    notes = to_midi(np.array([440.0, 0.0, 880.0]))
    assert notes[0] == 69.0
    assert np.isnan(notes[1])
    assert notes[2] == 81.0


def test_log_mel_features_have_one_column_per_hop() -> None:
    noise = np.random.default_rng(1).normal(size=4096)
    bands, energy = log_mel_features(noise)
    assert bands.shape == (40, 20)
    assert energy.shape == (20,)
    assert float(np.abs(bands.mean(0)).max()) < 1e-9


def test_voice_features_trim_to_the_same_frame_count() -> None:
    tone = np.sin(2 * np.pi * 220 * np.arange(4096) / 16000)
    voice = voice_features(tone)
    assert voice.midi.shape == (19,)
    assert voice.bands.shape == (40, 19)
    assert voice.energy.shape == (19,)


def test_chroma_marks_the_pitch_class_of_voiced_frames() -> None:
    classes = chroma(np.array([60.0, np.nan, 73.2]))
    assert classes[0].tolist() == [1.0, 0.0, 0.0]
    assert classes[1].tolist() == [0.0, 0.0, 1.0]
    assert classes.sum() == 2.0


def test_stacked_features_weight_and_transpose_the_chroma() -> None:
    voice = VoiceFeatures(
        midi=np.array([60.0]),
        bands=np.array([[0.5]]),
        energy=np.array([1.0]),
    )
    stacked = stacked_features(voice, shift=2)
    assert stacked[:, 0].tolist() == [
        0.5,
        0.0,
        0.0,
        6.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
    ]


def test_unit_columns_keep_zero_columns_finite() -> None:
    columns = unit_columns(np.array([[3.0, 0.0], [4.0, 0.0]]))
    assert columns.tolist() == [[0.6, 0.0], [0.8, 0.0]]


def test_read_wav_section_seeks_and_resamples(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "stem.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(4)
        handle.writeframes(np.array([0, 0, 16384, 0, 0, 16384, 0, 0], dtype=np.int16).tobytes())
    seen: list[tuple[list[float], int, int]] = []

    def resample_poly(samples: NDArray[np.float64], up: int, down: int) -> NDArray[np.float64]:
        seen.append((samples.tolist(), up, down))
        return samples

    monkeypatch.setattr(
        importlib,
        "import_module",
        {"scipy.signal": SimpleNamespace(resample_poly=resample_poly)}.__getitem__,
    )
    result = read_wav_section(path, start=0.25, seconds=0.5)
    assert result.tolist() == [0.25, 0.25]
    assert seen == [([0.25, 0.25], 16000, 4)]


def test_read_wav_section_reads_to_the_end_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "stem.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(4)
        handle.writeframes(np.array([16384, 8192, 0], dtype=np.int16).tobytes())

    def resample_poly(samples: NDArray[np.float64], _: int, __: int) -> NDArray[np.float64]:
        return samples

    monkeypatch.setattr(
        importlib,
        "import_module",
        {"scipy.signal": SimpleNamespace(resample_poly=resample_poly)}.__getitem__,
    )
    assert read_wav_section(path, start=0.25).tolist() == [0.25, 0.0]


def test_read_wav_section_rejects_other_sample_widths(tmp_path: Path) -> None:
    path = tmp_path / "stem.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(1)
        handle.setframerate(4)
        handle.writeframes(b"\x80\x80")
    with pytest.raises(ReplayError, match="must be 16-bit PCM"):
        read_wav_section(path)


def test_read_wav_section_reports_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Cannot read WAV input"):
        read_wav_section(tmp_path / "missing.wav")


def test_dtw_follows_the_diagonal_of_equal_sequences() -> None:
    path = dtw_path(
        np.eye(3), np.eye(3), centers=np.array([0.0, 1.0, 2.0]), band=3, free_start=False
    )
    assert path.tolist() == [[0, 0], [1, 1], [2, 2]]


def test_dtw_holds_the_guide_when_the_first_sequence_lingers() -> None:
    first = np.array([[1.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
    second = np.array([[1.0, 0.0], [0.0, 1.0]])
    path = dtw_path(first, second, centers=np.array([0.0, 1.0, 2.0]), band=3, free_start=False)
    assert path.tolist() == [[0, 0], [1, 0], [2, 1]]


def test_dtw_walks_the_guide_when_the_second_sequence_lingers() -> None:
    first = np.array([[1.0, 0.0], [0.0, 1.0]])
    second = np.array([[1.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
    path = dtw_path(first, second, centers=np.array([0.0, 1.0]), band=3, free_start=False)
    assert path.tolist() == [[0, 0], [0, 1], [1, 2]]


def test_dtw_free_start_begins_inside_a_later_band() -> None:
    first = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    path = dtw_path(first, np.eye(3), centers=np.array([2.0, 3.0]), band=1, free_start=True)
    assert path.tolist() == [[0, 1], [1, 2]]


def test_dtw_anchored_start_needs_the_first_guide_frame_in_band() -> None:
    with pytest.raises(ReplayError, match="must include the first guide frame"):
        dtw_path(np.eye(3), np.eye(3), centers=np.array([2.0, 2.0, 2.0]), band=1, free_start=False)
