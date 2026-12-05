from __future__ import annotations

import json
import struct
import wave
from pathlib import Path

import pytest

from replay import parakeet_asr
from replay.asr_dtw_timing import TimedToken
from replay.core import ReplayError


def wav(path: Path, *, seconds: float = 1.0, rate: int = 16000, channels: int = 1) -> Path:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(struct.pack("<" + "h" * frames, *([0] * frames)))
    return path


def stub(path: Path, payload: str, *, code: int = 0, noise: str = "") -> Path:
    script = path / "stub.sh"
    body = path / "payload.json"
    body.write_text(payload, encoding="utf-8")
    complaint = path / "stderr.txt"
    complaint.write_text(noise, encoding="utf-8")
    script.write_text(
        f"#!/bin/sh\ncat {complaint} >&2\ncat {body}\nexit {code}\n", encoding="utf-8"
    )
    script.chmod(0o755)
    return script


def recognition(*words: tuple[str, float, float]) -> str:
    return json.dumps(
        {
            "text": "".join(word for word, _, _ in words),
            "words": [
                {"word": word, "start": start, "end": end, "confidence": 1}
                for word, start, end in words
            ],
        },
        ensure_ascii=False,
    )


def test_transcribes_into_whisper_shape(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(("はい", 0.1, 0.4), ("そうですね", 0.5, 1.0)))
    output = parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)
    document = json.loads(output.read_text(encoding="utf-8"))
    assert document["language"] == "ja"
    assert document["text"] == "はいそうですね"
    assert [(row["start"], row["end"]) for row in document["segments"]] == [
        (0.1, 0.4),
        (0.5, 1.0),
    ]
    assert document["segments"][0]["words"][0]["probability"] == 1.0


def test_refuses_empty_recognition(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition())
    with pytest.raises(ReplayError, match="no speech"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_failed_inference(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(("はい", 0.1, 0.4)), code=2)
    with pytest.raises(ReplayError, match="Parakeet failed"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_keeps_the_tail_of_a_failed_inference(tmp_path: Path) -> None:
    """The model prints its error last, so a banner-heavy stderr must not hide it."""
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(), code=2, noise="banner\n" * 100 + "model refused")
    with pytest.raises(ReplayError, match="model refused"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_occupied_output(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(("はい", 0.1, 0.4)))
    (tmp_path / "raw.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ReplayError, match="Occupied"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


@pytest.mark.parametrize("rate,channels", [(8000, 1), (16000, 2)])
def test_refuses_unexpected_pcm(tmp_path: Path, rate: int, channels: int) -> None:
    source = wav(tmp_path / "a.wav", rate=rate, channels=channels)
    binary = stub(tmp_path, recognition(("はい", 0.1, 0.4)))
    with pytest.raises(ReplayError, match="mono PCM16/16kHz"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_span_beyond_audio(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav", seconds=0.5)
    binary = stub(tmp_path, recognition(("はい", 0.1, 9.0)))
    with pytest.raises(ReplayError, match="exceeds the measured audio"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_unordered_spans(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(("はい", 0.6, 0.8), ("そう", 0.1, 0.4)))
    with pytest.raises(ReplayError, match="not ordered"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_blank_word(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition((" ", 0.1, 0.4)))
    with pytest.raises(ReplayError, match="empty"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_refuses_non_object_result(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, "[]")
    with pytest.raises(ReplayError, match="not an object"):
        parakeet_asr.transcribe(source, tmp_path / "raw.json", binary=binary)


def test_duration_reports_seconds(tmp_path: Path) -> None:
    assert parakeet_asr.duration(wav(tmp_path / "a.wav", seconds=2.5)) == 2.5


def long_wav(path: Path, *, seconds: float) -> Path:
    frames = int(seconds * 16000)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * frames)
    return path


def test_chunks_cover_the_audio_with_source_offsets(tmp_path: Path) -> None:
    source = long_wav(tmp_path / "long.wav", seconds=130)
    made = parakeet_asr.chunks(source, tmp_path / "chunks")
    assert [round(offset) for _, offset in made] == [0, 60, 120]
    lengths = [parakeet_asr.duration(path) for path, _ in made]
    assert lengths == [60.0, 60.0, 10.0]


def test_chunks_refuse_a_window_the_model_cannot_hear(tmp_path: Path) -> None:
    source = long_wav(tmp_path / "long.wav", seconds=70)
    with pytest.raises(ReplayError, match="at most 60 seconds"):
        parakeet_asr.chunks(source, tmp_path / "chunks", seconds=90)


def test_chunks_refuse_empty_audio(tmp_path: Path) -> None:
    source = long_wav(tmp_path / "empty.wav", seconds=0)
    with pytest.raises(ReplayError, match="No audio to chunk"):
        parakeet_asr.chunks(source, tmp_path / "chunks")


def test_chunks_refuse_unexpected_pcm(tmp_path: Path) -> None:
    source = wav(tmp_path / "stereo.wav", channels=2)
    with pytest.raises(ReplayError, match="mono PCM16/16kHz"):
        parakeet_asr.chunks(source, tmp_path / "chunks")


def test_chunked_labels_land_on_one_monotonic_source_clock(tmp_path: Path) -> None:
    """The wiring's whole point: per-chunk labels must not restart at zero or leave gaps."""
    source = long_wav(tmp_path / "long.wav", seconds=130)
    made = parakeet_asr.chunks(source, tmp_path / "chunks")
    rows: list[dict[str, object]] = []
    for path, offset in made:
        length = parakeet_asr.duration(path)
        rows += parakeet_asr.split(
            "はい そう",
            tokens(("はい", 0.0, length / 2), ("そう", length / 2, length)),
            length,
            offset=offset,
        )
    starts = [float(row["start"]) for row in rows]  # type: ignore[arg-type]
    ends = [float(row["end"]) for row in rows]  # type: ignore[arg-type]
    assert starts == sorted(starts)  # no chunk restarts the clock at zero
    assert starts[0] == 0.0
    assert max(ends) <= 130.0  # nothing lands past the source
    assert max(starts) >= 120.0  # the last chunk is on the clock, not lost


def writing_stub(directory: Path, payload: str, *, code: int = 0) -> Path:
    """A fake timing recognizer: whisper.cpp writes ``<stem>.json`` beside ``-of``, not stdout."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "stub.sh"
    body = directory / "payload.json"
    body.write_text(payload, encoding="utf-8")
    script.write_text(
        '#!/bin/sh\nout=""\nprev=""\nfor a in "$@"; do\n'
        '  if [ "$prev" = "-of" ]; then out="$a"; fi\n  prev="$a"\ndone\n'
        f'cat {body} > "$out.json"\nexit {code}\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def dtw_payload(*characters: str) -> str:
    tokens = [
        {"text": character, "offsets": {"from": index * 300, "to": (index + 1) * 300}}
        for index, character in enumerate(characters)
    ]
    return json.dumps(
        {"transcription": [{"offsets": {"from": 0, "to": 60000}, "tokens": tokens}]},
        ensure_ascii=False,
    )


def test_tokens_read_whisper_character_times(tmp_path: Path) -> None:
    binary = writing_stub(tmp_path / "whisper", dtw_payload("は", "い", "。"))
    found = parakeet_asr.tokens(
        wav(tmp_path / "a.wav"), tmp_path / "a-dtw", binary=binary, model=tmp_path / "m.bin"
    )
    assert [token.text for token in found] == ["は", "い", "。"]
    assert [round(token.start, 2) for token in found] == [0.0, 0.3, 0.6]


def dtw_aborting_stub(directory: Path, payload: str) -> Path:
    """A timing recognizer whose DTW pass aborts, as whisper.cpp does on some chunks."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "stub.sh"
    body = directory / "payload.json"
    body.write_text(payload, encoding="utf-8")
    script.write_text(
        '#!/bin/sh\nout=""\nprev=""\ndtw=0\nfor a in "$@"; do\n'
        '  if [ "$prev" = "-of" ]; then out="$a"; fi\n'
        '  if [ "$a" = "-dtw" ]; then dtw=1; fi\n  prev="$a"\ndone\n'
        f'if [ "$dtw" = "1" ]; then exit 134; fi\ncat {body} > "$out.json"\nexit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_tokens_keep_the_own_clock_when_the_dtw_pass_aborts(tmp_path: Path) -> None:
    binary = dtw_aborting_stub(tmp_path / "whisper", dtw_payload("は", "い"))
    found = parakeet_asr.tokens(
        wav(tmp_path / "a.wav"), tmp_path / "a-dtw", binary=binary, model=tmp_path / "m.bin"
    )
    assert [token.text for token in found] == ["は", "い"]


def test_tokens_refuse_a_failed_timing_recognition(tmp_path: Path) -> None:
    binary = writing_stub(tmp_path / "whisper", dtw_payload("は"), code=2)
    with pytest.raises(ReplayError, match="timing recognition failed"):
        parakeet_asr.tokens(
            wav(tmp_path / "a.wav"), tmp_path / "a-dtw", binary=binary, model=tmp_path / "m.bin"
        )


def test_labels_clock_every_chunk_onto_the_source(tmp_path: Path) -> None:
    mono = long_wav(tmp_path / "long.wav", seconds=130)
    parakeet = stub(tmp_path, recognition(("はい。", 0.0, 0.7)))
    whisper = writing_stub(tmp_path / "whisper", dtw_payload("は", "い", "。"))
    rows = parakeet_asr.labels(
        mono,
        tmp_path / "out",
        binary=parakeet,
        model=tmp_path / "m.bin",
        whisper_binary=whisper,
        whisper_model=tmp_path / "w.bin",
    )
    assert [round(float(str(row["start"]))) for row in rows] == [0, 60, 120]
    assert all(str(row["text"]) == "はい。" for row in rows)


def test_labels_refuse_a_chunk_without_speech(tmp_path: Path) -> None:
    mono = long_wav(tmp_path / "long.wav", seconds=70)
    parakeet = stub(tmp_path, recognition())
    whisper = writing_stub(tmp_path / "whisper", dtw_payload("は"))
    with pytest.raises(ReplayError, match="no speech"):
        parakeet_asr.labels(
            mono,
            tmp_path / "out",
            binary=parakeet,
            model=tmp_path / "m.bin",
            whisper_binary=whisper,
            whisper_model=tmp_path / "w.bin",
        )


def test_recognition_is_the_document_the_publisher_wraps(tmp_path: Path) -> None:
    mono = long_wav(tmp_path / "long.wav", seconds=70)
    parakeet = stub(tmp_path, recognition(("はい。", 0.0, 0.7)))
    whisper = writing_stub(tmp_path / "whisper", dtw_payload("は", "い", "。"))
    document = parakeet_asr.recognition(
        mono,
        tmp_path / "out",
        binary=parakeet,
        model=tmp_path / "m.bin",
        whisper_binary=whisper,
        whisper_model=tmp_path / "w.bin",
    )
    summary = document["summary"]
    rows = document["labels"]
    assert isinstance(summary, dict) and isinstance(rows, list)
    assert summary["engine"] == "parakeet"
    assert summary["labels"] == len(rows) == 2  # 70 s is two 60 s chunks
    assert round(float(summary["audioSeconds"])) == 70


def loud(path: Path, *, seconds: float = 70.0) -> Path:
    """Audio with real energy, so the silence decision can tell a miss from a quiet chunk."""
    frames = int(seconds * 16000)
    values = [8000 if (index // 40) % 2 else -8000 for index in range(frames)]
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(struct.pack("<" + "h" * frames, *values))
    return path


def test_music_heavy_chunk_falls_back_to_the_timing_clock(tmp_path: Path) -> None:
    """Measured on a real replay: the dialogue model drops loud chunks, so the clock speaks."""
    mono = loud(tmp_path / "loud.wav")
    parakeet = stub(tmp_path, recognition())  # hears nothing on this chunk
    whisper = writing_stub(tmp_path / "whisper", dtw_payload("は", "い"))
    rows = parakeet_asr.labels(
        mono,
        tmp_path / "out",
        binary=parakeet,
        model=tmp_path / "m.bin",
        whisper_binary=whisper,
        whisper_model=tmp_path / "w.bin",
    )
    assert [row["text"] for row in rows] == ["はい", "はい"]  # 70 s is two chunks
    assert all(str(row["provenance"]).startswith("whisper-fallback:") for row in rows)


def test_cli_writes_the_result(tmp_path: Path) -> None:
    source = wav(tmp_path / "a.wav")
    binary = stub(tmp_path, recognition(("はい", 0.1, 0.4)))
    output = tmp_path / "raw.json"
    assert parakeet_asr.main([str(source), str(output), "--binary", str(binary)]) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["text"] == "はい"


def tokens(*rows: tuple[str, float, float]) -> list[TimedToken]:
    return [TimedToken(text, start, end, False) for text, start, end in rows]


def test_split_clocks_each_word_from_the_tokens() -> None:
    labels = parakeet_asr.split("はい そう", tokens(("はい", 0.0, 0.5), ("そう", 0.5, 1.0)), 2.0)
    assert [row["text"] for row in labels] == ["はい", "そう"]
    assert [(row["start"], row["end"]) for row in labels] == [(0.0, 0.5), (0.5, 1.0)]


def test_split_labels_a_continuous_run_as_one_utterance() -> None:
    """A per-word label stops the caption planner carrying a page's last words forward."""
    labels = parakeet_asr.split(
        "はい そう また",
        tokens(("はい", 0.0, 0.5), ("そう", 0.5, 1.0), ("また", 2.0, 2.5)),
        3.0,
    )
    assert [row["provenance"] for row in labels] == [
        "parakeet:0",
        "parakeet:0",
        "parakeet:1",
    ]


def test_split_keeps_a_short_pause_inside_the_utterance() -> None:
    labels = parakeet_asr.split("はい そう", tokens(("はい", 0.0, 0.5), ("そう", 0.9, 1.4)), 2.0)
    assert [row["provenance"] for row in labels] == ["parakeet:0", "parakeet:0"]


def test_split_keeps_a_break_with_its_word() -> None:
    labels = parakeet_asr.split("はい、そう", tokens(("はい、そう", 0.0, 1.0)), 2.0)
    assert [row["text"] for row in labels] == ["はい、", "そう"]
    assert [row["start"] for row in labels] == [0.0, 0.6]


def test_split_shares_an_unmatched_character_between_its_neighbours() -> None:
    labels = parakeet_asr.split("はあい", tokens(("はい", 0.0, 1.0)), 2.0)
    assert len(labels) == 1
    assert labels[0]["start"] == 0.0


def test_split_refuses_text_the_tokens_never_heard() -> None:
    with pytest.raises(ReplayError, match="matched"):
        parakeet_asr.split("あいう", tokens(("漢字", 0.0, 1.0)), 2.0)


def test_split_refuses_text_past_the_audio() -> None:
    with pytest.raises(ReplayError, match="past the measured audio"):
        parakeet_asr.split("はい そう", tokens(("はい そう", 0.0, 5.0)), 1.0)


def test_split_moves_a_chunk_onto_the_source_clock() -> None:
    labels = parakeet_asr.split(
        "はい そう", tokens(("はい", 0.0, 0.5), ("そう", 0.5, 1.0)), 2.0, offset=60.0
    )
    assert [(row["start"], row["end"]) for row in labels] == [(60.0, 60.5), (60.5, 61.0)]


def test_split_refuses_empty_text() -> None:
    with pytest.raises(ReplayError, match="no characters"):
        parakeet_asr.split("  ", tokens(("はい", 0.0, 1.0)), 2.0)


def test_a_quiet_chunk_is_skipped_before_its_timing_clock(tmp_path: Path) -> None:
    """Silence is not a miss: the chunk leaves before a clock is asked for it (11/5: a quiet
    first chunk of a live capture stopped ASR on a failed timing recognition)."""
    mono = long_wav(tmp_path / "quiet.wav", seconds=70)
    parakeet = stub(tmp_path, recognition())
    whisper = writing_stub(tmp_path / "whisper", dtw_payload("は"), code=2)
    with pytest.raises(ReplayError, match="no speech"):
        parakeet_asr.labels(
            mono,
            tmp_path / "out",
            binary=parakeet,
            model=tmp_path / "m.bin",
            whisper_binary=whisper,
            whisper_model=tmp_path / "w.bin",
        )


def loud_wav(path: Path, *, seconds: float) -> Path:
    frames = int(seconds * 16000)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(struct.pack("<" + "h" * frames, *([3000, -3000] * (frames // 2))))
    return path


def test_a_chunk_neither_engine_heard_is_skipped_rather_than_fatal(tmp_path: Path) -> None:
    """A music-only chunk or a tail fragment is not a timing failure (11/5: a 0.02 s tail
    chunk of a live capture returned no clock tokens and stopped the whole ASR stage)."""
    mono = loud_wav(tmp_path / "loud.wav", seconds=70)
    parakeet = stub(tmp_path, recognition())
    whisper = writing_stub(tmp_path / "whisper", json.dumps({"transcription": []}))
    with pytest.raises(ReplayError, match="no speech"):
        parakeet_asr.labels(
            mono,
            tmp_path / "out",
            binary=parakeet,
            model=tmp_path / "m.bin",
            whisper_binary=whisper,
            whisper_model=tmp_path / "w.bin",
        )
