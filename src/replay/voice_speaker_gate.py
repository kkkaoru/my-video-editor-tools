"""Keep only the recording's own speaker in its separated voice (``cut.speakerOnly``).

Separation keeps every voice and, faintly, some effects, so a game's vocal song reaches the voice
stem whole (n9aJ72etN0Q, 2026-11-07), where it would be transcribed and kept by the quiet cuts.
This gate writes a copy of the stem with zeros in place of:

- other voices. Silero VAD finds the voiced spans; each overlapping window of a span gets a WavLM
  x-vector (``replay.voice_repair_models``). The speaker is the recording's dominant voice: the
  mean of the windows nearest the median, refined a few times. A window counts as another voice
  when the median similarity of it and its neighbours in the span falls below ``OTHER_VOICE``,
  and it is gated only in a stretch holding ``LASTING_SECONDS`` of such windows; the speaker's
  windows between them stay. Measured on that recording, the speaker's windows have a median of
  0.93 (5th percentile 0.70) and the song's about 0.45, while the stream's own transcript showed
  the speaker behind every sparser low stretch: a shouted word ("痛い痛い"), or a line read in a
  character's voice in one-second bursts (6 s of them, 3 s of it voice);
- what is no voice and stays faint: 20 ms blocks outside the padded voiced spans whose peak stays
  ``FAINT_BELOW_VOICE_DB`` under the median peak of the voiced ones, so whatever level separation
  wrote the stem at. A loud unvoiced sound (a laugh Silero does not call speech) stays.

Everything downstream reads the zeros as digital silence: recognition has nothing to transcribe
there, and the quiet cuts remove it. The delivered mix keeps its music because it is rebuilt as
mix minus separated voice plus processed voice, both gated alike (``restore_music``).

    python -m replay.voice_speaker_gate VOCALS DIRECTORY --speaker MODEL-DIR --vad-binary BINARY
        --vad-binary-sha256 HEX --vad-model MODEL --vad-model-sha256 HEX --ffmpeg FFMPEG
"""

import argparse
import json
import shutil
import statistics
import sys
import wave
from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt

from replay import voice_repair_models as models
from replay.caption_voice_onset import detect, parse_spans
from replay.core import ReplayError
from replay.separation_window_pipeline import pcm_layout
from replay.stages import file_digest

VERSION = 1
OUTPUT = "vocals.wav"
RECEIPT = "receipt.json"
WINDOW_SECONDS = 1.5
HOP_SECONDS = 0.75
SHORTEST_WINDOW_SECONDS = 0.5  # shorter tails say little about whose voice they are
NEIGHBOURS = 2  # on each side, so a median over about four seconds of voice
REFINEMENTS = 3
KEPT_SHARE = 0.75  # of the windows, nearest the centre, that refine it
OTHER_VOICE = 0.6
JOIN_SECONDS = 2.0  # the speaker's comments over a song break it up only briefly
LASTING_SECONDS = 5.0
BLOCK_SECONDS = 0.02
FAINT_BELOW_VOICE_DB = 20.0
PEAK_CHUNK_BLOCKS = 10_000
VOICE_PAD_SECONDS = 0.2  # word tails Silero leaves out stay
SAMPLE_PEAK = 32768.0

Span = tuple[float, float]
Vector = npt.NDArray[np.float64]
Embedding = Callable[[models.Samples, int], Vector]


def windows(spans: Sequence[Span]) -> list[tuple[int, Span]]:
    """(span index, window) over each voiced span; a span too short to judge has none."""
    found: list[tuple[int, Span]] = []
    for index, (start, end) in enumerate(spans):
        at = start
        while at + SHORTEST_WINDOW_SECONDS <= end:
            found.append((index, (at, min(at + WINDOW_SECONDS, end))))
            if at + WINDOW_SECONDS >= end:
                break
            at += HOP_SECONDS
    return found


def normal(vectors: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    return vectors / np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-12)


def dominant(vectors: npt.NDArray[np.float64]) -> Vector:
    """The recording's main voice: unit vectors' median, moved to the mean of those nearest it."""
    units = normal(vectors)
    centre = normal(np.median(units, axis=0))
    keep = max(1, round(len(units) * KEPT_SHARE))
    for _ in range(REFINEMENTS):
        nearest = np.argsort(units @ centre)[-keep:]
        centre = normal(units[nearest].mean(axis=0))
    return centre


def other_voices(similarities: Sequence[float], owners: Sequence[int]) -> list[bool]:
    """Per window, whether the median similarity around it, within its span, is another voice's."""
    flags: list[bool] = []
    for index, owner in enumerate(owners):
        low, high = max(0, index - NEIGHBOURS), min(len(owners), index + NEIGHBOURS + 1)
        near = [similarities[at] for at in range(low, high) if owners[at] == owner]
        flags.append(statistics.median(near) < OTHER_VOICE)
    return flags


def window_cores(found: Sequence[tuple[int, Span]]) -> list[Span]:
    """Each window's own part: up to the next window's start in its span, so a low window takes
    nothing from a neighbour that overlaps it."""
    cores: list[Span] = []
    for index, (owner, (start, end)) in enumerate(found):
        following = found[index + 1] if index + 1 < len(found) else None
        same_span = following is not None and following[0] == owner
        cores.append((start, following[1][0] if same_span and following else end))
    return cores


def lasting(low: Sequence[Span]) -> list[Span]:
    """The spans of ``low`` in stretches, joined across ``JOIN_SECONDS``, that hold
    ``LASTING_SECONDS`` of them."""
    kept: list[Span] = []
    for first, last in merged(low, gap=JOIN_SECONDS):
        inside = [span for span in low if first <= span[0] and span[1] <= last]
        if sum(end - start for start, end in inside) >= LASTING_SECONDS:
            kept.extend(inside)
    return merged(kept)


def merged(spans: Sequence[Span], *, gap: float = 0.0) -> list[Span]:
    """Sorted spans with those at most ``gap`` apart joined."""
    joined: list[Span] = []
    for start, end in sorted(spans):
        if joined and start - joined[-1][1] <= gap:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def stem_layout(vocals: Path) -> tuple[int, int, int]:
    """(rate, data offset, frames) of a 16-bit stereo stem, refused otherwise."""
    with wave.open(str(vocals), "rb") as stream:
        rate = stream.getframerate()
        if stream.getnchannels() != 2 or stream.getsampwidth() != 2:
            raise ReplayError("The speaker gate reads a 16-bit stereo stem")
    offset, frames = pcm_layout(vocals)
    return rate, offset, frames


def mono(stem: npt.NDArray[np.int16], span: Span, rate: int) -> models.Samples:
    """The span of the stereo stem as mono samples in [-1, 1]."""
    first, last = round(span[0] * rate) * 2, round(span[1] * rate) * 2
    pair = np.asarray(stem[first:last], np.float32).reshape(-1, 2)
    return np.asarray(pair.mean(axis=1) / SAMPLE_PEAK, np.float32)


def other_voice_spans(
    stem: npt.NDArray[np.int16], spans: Sequence[Span], embedding: Embedding, rate: int
) -> list[Span]:
    """The lasting stretches of ``spans`` where another voice than the dominant one speaks."""
    found = windows(spans)
    if not found:
        return []
    vectors = np.stack([embedding(mono(stem, window, rate), rate) for _, window in found])
    similarities = normal(vectors) @ dominant(vectors)
    owners = [owner for owner, _ in found]
    flags = other_voices([float(value) for value in similarities], owners)
    cores = window_cores(found)
    return lasting([core for core, flag in zip(cores, flags, strict=True) if flag])


def block_peaks(stem: npt.NDArray[np.int16], samples: int) -> npt.NDArray[np.int32]:
    """Each whole block's absolute peak, a chunk at a time: a stem can hold gigabytes."""
    count = len(stem) // samples
    peaks = np.zeros(count, np.int32)
    for first in range(0, count, PEAK_CHUNK_BLOCKS):
        last = min(count, first + PEAK_CHUNK_BLOCKS)
        part = np.asarray(stem[first * samples : last * samples], np.int32)
        peaks[first:last] = np.abs(part).reshape(-1, samples).max(axis=1)
    return peaks


def faint_blocks(stem: npt.NDArray[np.int16], spans: Sequence[Span], rate: int) -> list[Span]:
    """The sounding 20 ms blocks outside the padded ``spans`` that stay far below the voice in
    them, joined. Without a voice there is no level to be far below, and nothing is faint."""
    frames = round(BLOCK_SECONDS * rate)
    peaks = block_peaks(stem, frames * 2)
    seconds = frames / rate
    heard, padded = np.zeros(len(peaks), bool), np.zeros(len(peaks), bool)
    for start, end in spans:
        heard[int(start / seconds) : int(end / seconds) + 1] = True
        low = max(0, int((start - VOICE_PAD_SECONDS) / seconds))
        padded[low : int((end + VOICE_PAD_SECONDS) / seconds) + 1] = True
    if not heard.any():
        return []
    limit = float(np.median(peaks[heard])) * 10 ** (-FAINT_BELOW_VOICE_DB / 20)
    faint = ~padded & (peaks > 0) & (peaks < limit)
    edges = np.flatnonzero(np.diff(np.concatenate(([0], faint.astype(np.int8), [0]))))
    return [
        (int(first) * seconds, int(last) * seconds)
        for first, last in zip(edges[::2], edges[1::2], strict=True)
    ]


def zeroed(stem: npt.NDArray[np.int16], spans: Sequence[Span], rate: int) -> None:
    """Zero ``spans`` of the writable stereo stem, on whole sample frames."""
    for start, end in spans:
        stem[round(start * rate) * 2 : round(end * rate) * 2] = 0


def gate(
    vocals: Path, directory: Path, *, spans: Sequence[Span], embedding: Embedding
) -> dict[str, object]:
    """Write the gated copy; the receipt it returns marks completion once written."""
    rate, offset, frames = stem_layout(vocals)
    stem = np.memmap(vocals, np.int16, "r", offset, (frames * 2,))
    others = other_voice_spans(stem, spans, embedding, rate)
    faint = faint_blocks(stem, spans, rate)
    staged = directory / f".{OUTPUT}.partial"
    shutil.copyfile(vocals, staged)
    copy = np.memmap(staged, np.int16, "r+", offset, (frames * 2,))
    zeroed(copy, [*others, *faint], rate)
    copy.flush()
    del copy
    output = directory / OUTPUT
    staged.rename(output)
    return {
        "version": VERSION,
        "source": str(vocals),
        "sourceSHA256": file_digest(vocals),
        "voice": {"path": str(output), "sha256": file_digest(output)},
        "otherVoiceBelow": OTHER_VOICE,
        "faintBelowVoiceDB": FAINT_BELOW_VOICE_DB,
        "voicedSeconds": round(sum(end - start for start, end in spans), 2),
        "otherVoiceSeconds": round(sum(end - start for start, end in others), 2),
        "otherVoiceSpans": [[round(start, 2), round(end, 2)] for start, end in others],
        "faintSeconds": round(sum(end - start for start, end in faint), 2),
        "qualityApproved": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vocals", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--speaker", type=Path, required=True)
    parser.add_argument("--vad-binary", type=Path, required=True)
    parser.add_argument("--vad-binary-sha256", required=True)
    parser.add_argument("--vad-model", type=Path, required=True)
    parser.add_argument("--vad-model-sha256", required=True)
    parser.add_argument("--ffmpeg", required=True)
    args = parser.parse_args(argv)
    for path, expected in ((args.vad_binary, args.vad_binary_sha256),
                           (args.vad_model, args.vad_model_sha256)):  # fmt: skip
        if file_digest(path) != expected:
            raise ReplayError(f"{path} does not match its pin")
    args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    heard = detect(args.vocals, args.ffmpeg, args.vad_binary, args.vad_model, args.directory)
    receipt = gate(
        args.vocals,
        args.directory,
        spans=parse_spans(heard),
        embedding=models.load_embedding(args.speaker),
    )
    (args.directory / RECEIPT).write_text(json.dumps(receipt, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({key: receipt[key] for key in ("voicedSeconds", "otherVoiceSeconds",
                                                    "faintSeconds")}))  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
