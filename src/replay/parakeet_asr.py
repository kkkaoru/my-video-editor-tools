"""Parakeet Japanese dialogue ASR through the checkout's pinned nemo-speech binary.

Text only. The model's word spans cover whole utterances (one span over a sentence), so this
module never invents finer clocks: caption timing still comes from ``replay.asr_dtw_timing``,
whose whisper.cpp token times are the clock. The result is whisper-shaped so the existing
assembly consumes it unchanged.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import wave
from array import array
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from replay.asr_dtw_timing import (
    LONGEST_SPOKEN_CHARACTER_SECONDS,
    TimedToken,
    matched_characters,
    parse_tokens,
    time_at,
    timed_characters,
)
from replay.caption_io import mlx_groups
from replay.core import ReplayError

# dena-ai/parakeet-tdt_ctc-0.6b-ja-dialogue, CC BY 4.0. Conversion and measurements are
# recorded beside the model in PROVENANCE.md.
BINARY: Final = Path("edits/work/nemo-speech-patch/build-mac/bin/nemo-speech")
MODEL: Final = Path("edits/models/parakeet-ja-dialogue/parakeet-ja-dialogue-q8_0.gguf")
MODEL_SHA256: Final = "f45df375514e9ff3e2a551cac04011792c8e84e8e59740278192fb45133ba827"
RATE: Final = 16000
MAX_SAMPLES: Final = 60 * RATE
# Below this the chunk holds nothing to caption; above it an empty recognition is a miss.
SILENCE_RMS: Final = 200
# A live capture's tail can be a few milliseconds; the model exits non-zero on such a chunk.
MINIMUM_SECONDS: Final = 0.1
TIMEOUT_SECONDS: Final = 600
BREAKS: Final = "。、！？…!?,"
SHORTEST_LABEL_SECONDS: Final = 0.01
# A pause this long ends the utterance: the caption planner groups and carries a page's last
# words only within one utterance, so a per-word label would stop every page from carrying.
UTTERANCE_GAP_SECONDS: Final = 0.5


def _number(value: object, name: str) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ReplayError(f"Parakeet {name} is not a number")
    return float(value)


def _text(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ReplayError(f"Parakeet {name} is not a string")
    return value


def _words(document: object, duration: float) -> list[dict[str, object]]:
    """One whisper-shaped segment per recognized span, refusing clocks outside the audio."""
    if not isinstance(document, dict):
        raise ReplayError("Parakeet result is not an object")
    raw = document.get("words", [])
    if not isinstance(raw, list):
        raise ReplayError("Parakeet words are not a list")
    segments: list[dict[str, object]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ReplayError("Parakeet word is not an object")
        word = _text(item.get("word"), "word")
        start = _number(item.get("start"), "start")
        end = _number(item.get("end"), "end")
        probability = _number(item.get("confidence", 1.0), "confidence")
        if not word.strip():
            raise ReplayError("Parakeet word is empty")
        if not 0 <= start <= end <= duration:
            raise ReplayError("Parakeet span exceeds the measured audio")
        if segments and start < _number(segments[-1]["start"], "start"):
            raise ReplayError("Parakeet spans are not ordered")
        segments.append(
            {
                "start": start,
                "end": end,
                "text": word,
                "words": [{"word": word, "start": start, "end": end, "probability": probability}],
            }
        )
    return segments


def duration(source: Path) -> float:
    """Seconds of exact mono PCM16/16 kHz input; anything else is refused before inference."""
    with wave.open(str(source), "rb") as audio:
        count = audio.getnframes()
        if (
            audio.getnchannels() != 1
            or audio.getsampwidth() != 2
            or audio.getframerate() != RATE
            or audio.getcomptype() != "NONE"
            or not 0 < count <= MAX_SAMPLES
        ):
            raise ReplayError("Expected at most 60 seconds of mono PCM16/16kHz WAV")
    return count / RATE


def energy(source: Path) -> float:
    """A chunk's RMS. The silence decision is measured from the audio, never assumed."""
    with wave.open(str(source), "rb") as audio:
        frames = audio.readframes(audio.getnframes())
    if not frames:
        return 0.0
    samples = array("h", frames)
    if sys.byteorder == "big":
        samples.byteswap()
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def _seconds(value: float | None) -> float:
    if value is None:
        raise ReplayError("The timing recognition left a character untimed")
    return value


def _word_spans(text: str) -> list[tuple[int, int]]:
    """Ranges of ``text`` without its whitespace, one per word, a break staying with its word."""
    spans: list[tuple[int, int]] = []
    start = 0
    index = 0
    for character in text:
        if character.isspace():
            if index > start:
                spans.append((start, index))
            start = index
            continue
        index += 1
        if character in BREAKS:
            spans.append((start, index))
            start = index
    if index > start:
        spans.append((start, index))
    return spans


def split(
    text: str,
    tokens: Sequence[TimedToken],
    duration: float,
    *,
    offset: float = 0.0,
    source: str = "parakeet",
) -> list[dict[str, object]]:
    """Word labels clocked by the timing recognition's characters.

    Parakeet returns one span per utterance, so a word's clock is the time of the characters it
    matched in the tokens; an unmatched character shares the time between its matched neighbours.
    Sharing an utterance span out evenly would invent the clock the caption stage refuses.
    ``offset`` moves a chunk's labels onto the source clock; ``duration`` stays the chunk's own.
    """
    heard = timed_characters(tokens)
    own = [character for character in text if not character.isspace()]
    if not own or not heard:
        raise ReplayError("The timing recognition or the text has no characters")
    matched = matched_characters("".join(own), "".join(character for character, _ in heard))
    anchors = [(index, heard[at][1]) for index, at in enumerate(matched) if at is not None]
    if not anchors:
        raise ReplayError("No character of the text matched the timing recognition")
    times = [_seconds(time_at(index, anchors)) for index in range(len(own))]
    labels: list[dict[str, object]] = []
    latest = 0.0
    utterance = 0
    for first, last in _word_spans(text):
        begin = max(times[first], latest)
        if begin + SHORTEST_LABEL_SECONDS > duration:
            raise ReplayError("Parakeet text runs past the measured audio")
        if labels and begin - latest >= UTTERANCE_GAP_SECONDS:
            utterance += 1
        spoken = begin + (last - first) * LONGEST_SPOKEN_CHARACTER_SECONDS
        following = times[last] if last < len(times) else spoken
        end = min(max(min(following, spoken), begin + SHORTEST_LABEL_SECONDS), duration)
        labels.append(
            {
                "text": "".join(own[first:last]),
                "start": round(offset + begin, 3),
                "end": round(offset + end, 3),
                "provenance": f"{source}:{utterance}",
            }
        )
        latest = end
    return labels


def chunks(source: Path, directory: Path, *, seconds: float = 60.0) -> list[tuple[Path, float]]:
    """Cut one WAV into chunk files the model still hears, with each chunk's source offset.

    The model returns empty text for long input instead of failing, so nothing here may exceed
    ``seconds`` (60 s measured safe); the caller batches the files through one GPU-backed run.
    """
    if not 0 < seconds <= 60.0:
        raise ReplayError("Chunks must be at most 60 seconds")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with wave.open(str(source), "rb") as audio:
        if (
            audio.getnchannels() != 1
            or audio.getsampwidth() != 2
            or audio.getframerate() != RATE
            or audio.getcomptype() != "NONE"
        ):
            raise ReplayError("Expected mono PCM16/16kHz WAV")
        step = int(seconds * RATE)
        made: list[tuple[Path, float]] = []
        while payload := audio.readframes(step):
            path = directory / f"chunk-{len(made):04d}.wav"
            with wave.open(str(path), "wb") as piece:
                piece.setnchannels(1)
                piece.setsampwidth(2)
                piece.setframerate(RATE)
                piece.writeframes(payload)
            made.append((path, len(made) * seconds))
    if not made:
        raise ReplayError("No audio to chunk")
    return made


def transcribe(
    source: Path,
    output: Path,
    *,
    binary: Path = BINARY,
    model: Path = MODEL,
    timeout: int = TIMEOUT_SECONDS,
    allow_empty: bool = False,
) -> Path:
    """Recognize one bounded WAV; the output keeps parakeet's spans, never split or stretched."""
    if output.exists():
        raise ReplayError("Occupied recognition output")
    measured = duration(source)
    # A detached shell stops the child on terminal reads; stdin is closed instead.
    finished = subprocess.run(
        [
            str(binary),
            "transcribe",
            "-m",
            str(model),
            "-l",
            "ja",
            "-f",
            "json",
            "--word-times",
            str(source),
        ],  # fmt: skip
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if finished.returncode != 0:
        # nemo-speech prints its own error last; the head is only the session banner.
        raise ReplayError(f"Parakeet failed: {finished.stderr[-400:]!r}")
    document = json.loads(finished.stdout)
    segments = _words(document, measured)
    result = {
        "language": "ja",
        "text": "".join(_text(segment["text"], "text") for segment in segments),
        "segments": segments,
    }
    groups = mlx_groups(result, duration=measured)
    if not groups and not allow_empty:
        # An empty recognition is not independent evidence of silence.
        raise ReplayError("Parakeet returned no speech")
    output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n", "utf-8")
    return output


def tokens(
    source: Path,
    output: Path,
    *,
    binary: Path,
    model: Path,
    timeout: int = TIMEOUT_SECONDS,
    allow_empty: bool = False,
) -> list[TimedToken]:
    """The clock for one chunk: whisper.cpp's token times, which parakeet does not provide.

    Parakeet's own spans cover whole utterances, so its text is placed on this clock instead of
    on a clock this module would have to invent.
    """
    arguments = [
        str(binary), "-m", str(model), "-f", str(source), "-l", "ja",
        "-ojf", "-pp", "-dtw", "large.v3.turbo", "-of", str(output.with_suffix("")),
    ]  # fmt: skip
    produced = output.with_suffix(".json")
    finished = subprocess.run(
        arguments,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if finished.returncode != 0 or not produced.is_file():
        # whisper.cpp's DTW pass aborts on some real chunks (``filter_width < a->ne[2]``); the
        # same run without ``-dtw`` still returns its own token offsets (c0001, 2026-12-05).
        # shortcut: coarser token times for such a chunk; upgrade when whisper.cpp fixes the abort.
        produced.unlink(missing_ok=True)
        finished = subprocess.run(
            [argument for argument in arguments if argument not in ("-dtw", "large.v3.turbo")],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    if finished.returncode != 0 or not produced.is_file():
        raise ReplayError(f"The timing recognition failed: {finished.stderr[:400]!r}")
    found = parse_tokens(produced.read_bytes())
    if not found and not allow_empty:
        raise ReplayError("The timing recognition returned no tokens")
    return found


def labels(
    mono: Path,
    directory: Path,
    *,
    binary: Path = BINARY,
    model: Path = MODEL,
    whisper_binary: Path,
    whisper_model: Path,
    timeout: int = TIMEOUT_SECONDS,
) -> list[dict[str, object]]:
    """Whole-recording word labels: every chunk recognized, then clocked onto the source.

    Chunks are cut because long input comes back empty rather than failing, and each chunk's text
    is placed on its own timing tokens and moved by that chunk's offset, so the labels form one
    monotonic clock over the recording.
    """
    made = chunks(mono, directory / "chunks")
    rows: list[dict[str, object]] = []
    for path, offset in made:
        if duration(path) < MINIMUM_SECONDS:
            continue  # a tail this short cannot hold a word, and the model refuses it
        heard = transcribe(
            path,
            directory / f"{path.stem}.json",
            binary=binary,
            model=model,
            timeout=timeout,
            allow_empty=True,
        )
        text = _text(json.loads(heard.read_text(encoding="utf-8")).get("text"), "text")
        if not text.strip() and energy(path) < SILENCE_RMS:
            continue  # quiet audio, not a miss: nothing to caption here, and no clock to ask for
        clock = tokens(
            path,
            directory / f"{path.stem}-dtw",
            binary=whisper_binary,
            model=whisper_model,
            timeout=timeout,
            allow_empty=True,
        )
        if not text.strip() and not clock:
            continue  # neither engine heard a word here, so there is nothing to caption
        source = "parakeet"
        if not text.strip():
            # Music-heavy speech the dialogue model drops; the timing clock already heard it.
            text = "".join(token.text for token in clock)
            source = "whisper-fallback"
        rows += split(text, clock, duration(path), offset=offset, source=source)
    if not rows:
        raise ReplayError("Parakeet returned no speech")
    return rows


def source_seconds(source: Path) -> float:
    """Seconds of a whole recording; unlike ``duration`` this has no 60 s cap to enforce."""
    with wave.open(str(source), "rb") as audio:
        if (
            audio.getnchannels() != 1
            or audio.getsampwidth() != 2
            or audio.getframerate() != RATE
            or audio.getcomptype() != "NONE"
        ):
            raise ReplayError("Expected mono PCM16/16kHz WAV")
        return audio.getnframes() / RATE


def recognition(
    mono: Path,
    directory: Path,
    *,
    binary: Path = BINARY,
    model: Path = MODEL,
    whisper_binary: Path,
    whisper_model: Path,
    timeout: int = TIMEOUT_SECONDS,
) -> dict[str, object]:
    """The document the publisher wraps: parakeet's labels plus the summary it records.

    Shaped like ``asr_context_streams``' own output (``summary`` and ``labels``) so the manifest,
    clock and digest contract around it stays the one the projection already checks.
    """
    rows = labels(
        mono,
        directory,
        binary=binary,
        model=model,
        whisper_binary=whisper_binary,
        whisper_model=whisper_model,
        timeout=timeout,
    )
    return {
        "summary": {
            "version": 1,
            "method": "parakeet-tdt-ctc-0.6b-ja-dialogue, 60 s chunks, whisper.cpp DTW clock",
            "engine": "parakeet",
            "model": str(model),
            "labels": len(rows),
            "audioSeconds": round(source_seconds(mono), 1),
        },
        "labels": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--binary", type=Path, default=BINARY)
    parser.add_argument("--model", type=Path, default=MODEL)
    args = parser.parse_args(argv)
    transcribe(args.source, args.output, binary=args.binary, model=args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
