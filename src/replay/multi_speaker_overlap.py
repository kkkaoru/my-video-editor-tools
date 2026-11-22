"""Two voices at once: separate each overlap with MossFormer2 and recognize each voice alone.

Used by ``replay.multi_speaker_assign`` when the config sets ``overlaps``. Nemotron's raw turns
(not ``multi_speaker_assign.steadied``, which keeps an overlap only from one second up) mark where
two speakers talk together. ``clips`` cuts those regions from the recognition input (16 kHz mono
on the diarization clock) with ``PAD_SECONDS`` of context on each side, merges neighbours into
clips of at most ``CLIP_SECONDS`` and writes the request of the transcribe app's
``separate-coreml`` (MossFormer2 on Core ML, two float tracks per clip). ``tracks`` names each
clip's tracks by their level where only one speaker talks (``MARGIN_DB`` apart; a clip that no
speaker's lone speech decides stays on the mixed recognition) and joins each speaker's tracks with
``GAP_SECONDS`` of silence for ``replay.asr_context_streams run --no-context`` (the pinned
whisper-large-v3), with the table that maps that recognition back to the source clock.

    python -m replay.multi_speaker_overlap clips DIARIZATION MONO.wav MODEL WORK [--first N]
    python -m replay.multi_speaker_overlap tracks CONFIG DIARIZATION WORK
    python -m replay.multi_speaker_overlap assign CONFIG DIARIZATION LABELS WORK OUTPUT

``assign`` is ``replay.multi_speaker_assign`` with the overlaps spliced in: inside a mapped clip's
regions the mixed recognition's words give way to each speaker's own words (``WORK/asr-<id>/
labels.json``), kept only where that speaker's raw turn covers them (Whisper invents text on a
quiet track), and a clip's voices only when the mixed recognition heard them (``kept_voices``,
ported from the transcribe app): otherwise the mixed words stay. Both speakers then have captions
at once there. This overrides the caption plan's
decision 5 (overlap is never given an identity) for configs with ``overlaps``. The document adds
``words``, the labels its ``labels`` name, which ``multi_speaker_still edit`` reads instead of
the mixed recognition's.
"""

import argparse
import json
import sys
import wave
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
import numpy.typing as npt

from replay import multi_speaker_config as settings
from replay.caption_linguistics import readings
from replay.core import ReplayError
from replay.diarized_words import SpeechSegment, read_diarization
from replay.multi_speaker_assign import UNASSIGNED, assigned, leading, numbers
from replay.recordings import record

RATE = 16_000
MIN_OVERLAP_SECONDS = 0.2
PAD_SECONDS = 1.0
CLIP_SECONDS = 8.0  # the Core ML window MossFormer2 was exported with
GAP_SECONDS = 1.0  # silence between joined clips, so no recognized word spans two of them
FRAME_RATE = 100  # activity masks per second
MARGIN_DB = 3.0
MIN_ALONE_SECONDS = 0.3
SILENCE_DB = -120.0
FULL_SCALE = 32767
HEADROOM = 0.99
# Each voice's words are held to what the mixed recognition heard there (transcribe app 7a8d285,
# ``lanes.rs`` ``choose_rows``, its constants as measured there: over an hour of overlaps, held
# rows said 22 characters where unchecked ones said 39, and found 0.569 of the delivered captions
# against 0.532, without made-up closing phrases or one voice read twice).
FIRST_PASS_SUPPORT = 0.05  # less shared with the mixed recognition is noise it could not hear
ROW_SUPPORT = 0.5  # every kept voice shares this much, or the mixed recognition reads better
SAME_TEXT_SHARE = 0.72  # two voices sharing this much say the same thing
SHORTEST_RUN = 3  # shorter runs of readings agree by chance
LOOP_SHARE = 0.5  # this much taken by one repeated unit is Whisper stuck in a loop
LOOP_MINIMUM_REPEATS = 3
LONG_UNIT_READINGS = 4
LONGEST_UNIT_READINGS = 20
SHORTEST_TRACK = 2  # with a looping mixed recognition, a track with fewer readings says nothing
STOCK_PHRASE_SLACK = 2  # how far past a stock phrase a track may run and still be only that
STOCK_PHRASES = (
    "最後までご視聴いただきありがとうございました", "ご覧いただきありがとうございました",
    "チャンネル登録よろしくお願いします", "ご視聴ありがとうございました",
    "ご視聴ありがとうございます", "チャンネル登録お願いします", "おやすみなさい", "お疲れ様でした",
)  # fmt: skip

Spans = list[settings.Span]


def regions(segments: Sequence[SpeechSegment]) -> Spans:
    """Where at least two diarized speakers talk at once, for ``MIN_OVERLAP_SECONDS`` or more."""
    events = sorted(
        [(item.start, 1, item.speaker) for item in segments]
        + [(item.end, -1, item.speaker) for item in segments]
    )
    active: dict[int, int] = {}
    found: Spans = []
    start: float | None = None
    for moment, step, speaker in events:
        active[speaker] = active.get(speaker, 0) + step
        together = sum(1 for count in active.values() if count > 0) >= 2
        if together and start is None:
            start = moment
        elif not together and start is not None:
            if moment - start >= MIN_OVERLAP_SECONDS:
                found.append((start, moment))
            start = None
    return found


def grouped(spans: Sequence[settings.Span], duration: float) -> list[tuple[settings.Span, Spans]]:
    """Clips of at most ``CLIP_SECONDS``: each region with ``PAD_SECONDS`` around it, joined to the
    previous clip while the union still fits."""
    found: list[tuple[settings.Span, Spans]] = []
    for start, end in spans:
        first, last = max(0.0, start - PAD_SECONDS), min(duration, end + PAD_SECONDS)
        if found and last - found[-1][0][0] <= CLIP_SECONDS:
            (opened, _), inside = found[-1]
            found[-1] = ((opened, last), [*inside, (start, end)])
        else:
            found.append(((first, last), [(start, end)]))
    return found


def read_wave(path: Path) -> npt.NDArray[np.float32]:
    """16 kHz mono samples in [-1, 1] from 16-bit PCM or 32-bit float (which ``wave`` cannot
    read)."""
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE" or data[12:16] != b"fmt ":
        raise ReplayError(f"{path} is not a WAV file")
    form, channels = int.from_bytes(data[20:22], "little"), int.from_bytes(data[22:24], "little")
    rate, bits = int.from_bytes(data[24:28], "little"), int.from_bytes(data[34:36], "little")
    if rate != RATE or channels != 1 or (form, bits) not in ((1, 16), (3, 32)):
        raise ReplayError(f"{path} is not 16 kHz mono 16-bit PCM or 32-bit float")
    at = data.find(b"data", 36)
    size = int.from_bytes(data[at + 4 : at + 8], "little")
    body = data[at + 8 : at + 8 + size]
    if form == 3:
        return np.frombuffer(body, "<f4").astype(np.float32)
    return (np.frombuffer(body, "<i2") / FULL_SCALE).astype(np.float32)


def write_wave(path: Path, samples: npt.NDArray[np.float32]) -> None:
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    scale = min(1.0, HEADROOM / peak) if peak > 0 else 1.0
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(np.round(samples * scale * FULL_SCALE).astype(np.int16).tobytes())


def clips(segments: Sequence[SpeechSegment], mono: Path, model: Path, work: Path,
          first: int | None) -> dict[str, object]:  # fmt: skip
    """The clip files, ``clips.json`` and ``separate-coreml``'s ``request.json`` in ``work``."""
    audio = read_wave(mono)
    found = grouped(regions(segments), len(audio) / RATE)[:first]
    folder = work / "clips"
    folder.mkdir(parents=True, exist_ok=True)
    rows, requested = [], []
    for index, ((start, end), inside) in enumerate(found):
        clip = folder / f"{index:05}.wav"
        write_wave(clip, audio[round(start * RATE) : round(end * RATE)])
        outputs = [str(folder / f"{index:05}.track{side}.wav") for side in (0, 1)]
        rows.append({"start": start, "end": end, "regions": inside, "tracks": outputs})
        requested.append({"input": str(clip), "outputs": outputs})
    request = {"library": "", "model": str(model), "runs_on": "gpu", "clips": requested}
    (work / "request.json").write_text(json.dumps(request) + "\n", encoding="utf-8")
    (work / "clips.json").write_text(json.dumps({"clips": rows}) + "\n", encoding="utf-8")
    return {"clips": len(rows), "regions": sum(len(inside) for _, inside in found),
            "seconds": round(sum(end - start for (start, end), _ in found), 1)}  # fmt: skip


def alone(segments: Sequence[SpeechSegment], span: settings.Span, number: int,
          frames: int) -> npt.NDArray[np.bool_]:  # fmt: skip
    """Frames of ``span`` where ``number`` talks and no other diarized speaker does."""
    own = np.zeros(frames, bool)
    others = np.zeros(frames, bool)
    for item in segments:
        first = max(0, round((item.start - span[0]) * FRAME_RATE))
        last = min(frames, round((item.end - span[0]) * FRAME_RATE))
        if first < last:
            (own if item.speaker == number else others)[first:last] = True
    return own & ~others


def level_db(samples: npt.NDArray[np.float32]) -> float:
    power = float(np.mean(np.square(samples, dtype=np.float64))) if len(samples) else 0.0
    return SILENCE_DB if power <= 0 else 10 * float(np.log10(power))


def preference(
    tracks: Sequence[npt.NDArray[np.float32]], mask: npt.NDArray[np.bool_]
) -> float | None:
    """How much louder track 0 is than track 1 over ``mask``'s frames, in dB, if it has enough of
    them."""
    if mask.sum() < MIN_ALONE_SECONDS * FRAME_RATE:
        return None
    picked = np.repeat(mask, RATE // FRAME_RATE)
    levels = [level_db(track[: len(picked)][picked[: len(track)]]) for track in tracks]
    return levels[0] - levels[1]


def mapping(preferred: dict[str, float | None]) -> dict[str, int] | None:
    """Each of two speakers' track. With both speakers' lone speech the difference of their
    preferences decides (MossFormer2 often leaves one track quieter overall, so both can prefer the
    same one); with one speaker's, its own preference by ``MARGIN_DB``; otherwise none."""
    known = {who: value for who, value in preferred.items() if value is not None}
    if len(known) == len(preferred):
        first, second = known
        contrast = known[first] - known[second]
        if abs(contrast) < 2 * MARGIN_DB:
            return None
        return {first: 0, second: 1} if contrast > 0 else {first: 1, second: 0}
    if len(known) != 1 or abs(next(iter(known.values()))) < MARGIN_DB:
        return None
    who, value = next(iter(known.items()))
    own = 0 if value > 0 else 1
    return {other: own if other == who else 1 - own for other in preferred}


def single_numbers(config: settings.Config, segments: Sequence[SpeechSegment]) -> dict[str, int]:
    """Each speaker's one diarization number; a speaker enrolled on several is refused, as the
    tracks are named by one number each."""
    owned = numbers(config, segments)
    if len(set(owned.values())) != len(owned):
        raise ReplayError("Overlap separation takes one diarization number a speaker")
    return {who: number for number, who in owned.items()}


def tracks(config: settings.Config, segments: Sequence[SpeechSegment], work: Path
           ) -> dict[str, object]:  # fmt: skip
    """Each speaker's tracks joined into ``work/<id>.wav`` and ``work/tracks.json`` (each clip's
    mapping, and per speaker the ``[joinedStart, sourceStart, seconds, clip]`` rows)."""
    named = single_numbers(config, segments)
    rows = record(json.loads((work / "clips.json").read_text(encoding="utf-8")))["clips"]
    if not isinstance(rows, list):
        raise ReplayError("clips.json lists no clips")
    joined: dict[str, list[npt.NDArray[np.float32]]] = {who: [] for who in named}
    table: dict[str, list[list[float]]] = {who: [] for who in named}
    mapped: list[dict[str, int] | None] = []
    gap = np.zeros(round(GAP_SECONDS * RATE), np.float32)
    for index, row in enumerate(map(record, rows)):
        start, end = float(str(row["start"])), float(str(row["end"]))
        paths = row["tracks"]
        if not isinstance(paths, list):
            raise ReplayError("A clip lists no tracks")
        sides = [read_wave(Path(str(path))) for path in paths]
        frames = round((end - start) * FRAME_RATE)
        chosen = mapping({who: preference(sides, alone(segments, (start, end), number, frames))
                          for who, number in named.items()})  # fmt: skip
        mapped.append(chosen)
        for who, side in (chosen or {}).items():
            at = sum(len(piece) for piece in joined[who]) / RATE
            table[who].append([at, start, len(sides[side]) / RATE, index])
            joined[who] += [sides[side], gap]
    for who, pieces in joined.items():
        write_wave(work / f"{who}.wav", np.concatenate([*pieces, gap]))
    document = {"version": 1, "mapped": mapped, "rows": table}
    (work / "tracks.json").write_text(json.dumps(document) + "\n", encoding="utf-8")
    return {"clips": len(mapped), "mapped": sum(1 for item in mapped if item is not None)}


def numbers_of(value: object) -> list[list[float]]:
    """A JSON list of number rows, refused unless it is one."""
    if not isinstance(value, list) or not all(
        isinstance(row, list) and all(isinstance(item, (int, float)) for item in row)
        for row in value
    ):
        raise ReplayError("Expected a list of number rows")
    return [[float(item) for item in row] for row in value]


def pairs_of(value: object) -> Spans:
    rows = numbers_of(value)
    if not all(len(row) == 2 for row in rows):
        raise ReplayError("Expected [start, end] spans")
    return [(row[0], row[1]) for row in rows]


def located(rows: Sequence[Sequence[float]], moment: float) -> Sequence[float] | None:
    """The joined-track row (``[joinedStart, sourceStart, seconds, clip]``) holding ``moment``."""
    return next((row for row in rows if row[0] <= moment < row[0] + row[2]), None)


def inside(moment: float, spans: Sequence[settings.Span]) -> bool:
    return any(start <= moment < end for start, end in spans)


def own_words(labels: Sequence[settings.Label], rows: Sequence[Sequence[float]],
              clip_regions: Sequence[Spans], turns: Sequence[settings.Span]
              ) -> list[tuple[int, settings.Label]]:  # fmt: skip
    """A speaker's recognized track words on the source clock with their clip, kept inside the
    clip's overlap regions where that speaker's raw turns cover them."""
    found = []
    for label in labels:
        row = located(rows, (label.start + label.end) / 2)
        if row is None:
            continue
        shift = row[1] - row[0]
        moved = settings.Label(label.start + shift, label.end + shift, label.text)
        middle = (moved.start + moved.end) / 2
        clip = round(row[3])
        if inside(middle, clip_regions[clip]) and inside(middle, turns):
            found.append((clip, moved))
    return found


def shared(left: str, right: str) -> int:
    """Readings in runs of at least ``SHORTEST_RUN`` that both say, in order."""
    blocks = SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks()
    return sum(block.size for block in blocks if block.size >= SHORTEST_RUN)


def support(track: str, other: str) -> float:
    """Share of ``track``'s readings also said in ``other``."""
    return shared(track, other) / max(1, len(track))


def same_share(left: str, right: str) -> float:
    """Share of the shorter text the longer one also says."""
    return shared(left, right) / max(1, min(len(left), len(right)))


def repeats(text: str, at: int, unit: int) -> int:
    count = 1
    while text[at : at + unit] == text[at + count * unit : at + (count + 1) * unit]:
        count += 1
    return count


def loop_share(text: str) -> float:
    """How much of ``text`` is one unit said again and again: three times, or twice when the
    unit is long."""
    longest = 0
    for unit in range(1, LONGEST_UNIT_READINGS + 1):
        at = 0
        while at + unit * 2 <= len(text):
            count = repeats(text, at, unit)
            if count >= LOOP_MINIMUM_REPEATS or (count >= 2 and unit >= LONG_UNIT_READINGS):
                longest = max(longest, count * unit)
            at += 1 if count == 1 else count * unit
    return longest / max(1, len(text))


def loops(text: str) -> bool:
    return loop_share(text) >= LOOP_SHARE


def only_stock_phrase(track: str) -> bool:
    return any(len(track) <= len(phrase) + STOCK_PHRASE_SLACK and phrase in track
               for phrase in map(readings, STOCK_PHRASES))  # fmt: skip


def kept_voices(tracks: Mapping[str, str], first: str) -> list[str]:
    """The speakers whose track readings become captions over one clip, given the mixed
    recognition's readings ``first`` there; none leaves the clip to the mixed recognition. A track
    is kept when it does not loop and shares ``FIRST_PASS_SUPPORT`` with ``first`` (with a looping
    ``first``: when it says something besides a stock phrase); of two saying the same, the longer.
    One voice left, or one sharing under ``ROW_SUPPORT`` with ``first``, keeps none."""
    checked = not loops(first)
    kept = [who for who, sound in tracks.items() if not loops(sound) and (
        support(sound, first) >= FIRST_PASS_SUPPORT if checked
        else len(sound) >= SHORTEST_TRACK and not only_stock_phrase(sound))]  # fmt: skip
    rows: list[str] = []
    for who in sorted(kept, key=lambda name: -len(tracks[name])):
        if all(same_share(tracks[row], tracks[who]) < SAME_TEXT_SHARE for row in rows):
            rows.append(who)
    unsure = checked and (len(rows) == 1 or any(support(tracks[row], first) < ROW_SUPPORT
                                                for row in rows))  # fmt: skip
    return [] if unsure else rows


def echoes(first: settings.Label, second: settings.Label) -> bool:
    """The same text at the same time on both tracks: one voice leaking into the other track."""
    shared = min(first.end, second.end) - max(first.start, second.start)
    shortest = min(first.end - first.start, second.end - second.start)
    return first.text.strip() == second.text.strip() and shared >= shortest / 2


def unechoed(own: dict[str, list[settings.Label]], segments: Sequence[SpeechSegment],
             named: dict[int, str]) -> dict[str, list[settings.Label]]:  # fmt: skip
    """Each echo kept only on the speaker who talks most over it in the raw turns."""
    found = {who: list(words) for who, words in own.items()}
    first, second = own
    for word in own[first]:
        for other in own[second]:
            if echoes(word, other):
                loser = second if leading(word, segments, named) == first else first
                dropped = other if loser == second else word
                if dropped in found[loser]:
                    found[loser].remove(dropped)
    return found


def spliced(config: settings.Config, labels: Sequence[settings.Label],
            segments: Sequence[SpeechSegment], work: Path) -> dict[str, object]:  # fmt: skip
    """``multi_speaker_assign.assigned`` with each mapped overlap's words from its tracks."""
    document = assigned(config, labels, segments)
    owners = document["labels"]
    if not isinstance(owners, list):
        raise ReplayError("The assignment names no speakers")
    named = single_numbers(config, segments)
    clip_rows = record(json.loads((work / "clips.json").read_text(encoding="utf-8")))["clips"]
    joined = record(json.loads((work / "tracks.json").read_text(encoding="utf-8")))
    mapped, rows = joined["mapped"], record(joined["rows"])
    if not isinstance(clip_rows, list) or not isinstance(mapped, list):
        raise ReplayError("clips.json and tracks.json list no clips")
    clip_regions = [pairs_of(record(row)["regions"]) for row in clip_rows]
    clipped = {
        who: own_words(settings.read_labels(work / f"asr-{who}" / "labels.json"),
                       numbers_of(rows[who]), clip_regions,
                       [(item.start, item.end) for item in segments if item.speaker == number])
        for who, number in named.items()
    }  # fmt: skip
    voices = {index: kept_voices(
        {who: readings("".join(label.text for clip, label in words if clip == index))
         for who, words in clipped.items()},
        readings("".join(label.text for label in labels
                         if inside((label.start + label.end) / 2, clip_regions[index]))),
    ) for index, chosen in enumerate(mapped) if chosen}  # fmt: skip
    taken = [span for index, who in voices.items() if who for span in clip_regions[index]]
    pairs = [(label, str(who)) for label, who in zip(labels, owners, strict=True)
             if not inside((label.start + label.end) / 2, taken)]  # fmt: skip
    replaced = len(labels) - len(pairs)
    own = {who: [label for clip, label in words if who in voices.get(clip, [])]
           for who, words in clipped.items()}  # fmt: skip
    kept = unechoed(own, segments, {number: who for who, number in named.items()})
    for who, words in kept.items():
        pairs += [(label, who) for label in words]
    added = {who: len(words) for who, words in kept.items()}
    pairs.sort(key=lambda pair: (pair[0].start, pair[0].end))
    speakers = [who for _, who in pairs]
    ids = [*(person.id for person in config.speakers), UNASSIGNED]
    return document | {
        "version": 3, "counts": {name: speakers.count(name) for name in ids}, "labels": speakers,
        "words": [[label.start, label.end, label.text] for label, _ in pairs],
        "overlaps": {"clips": len(mapped), "mapped": sum(1 for item in mapped if item),
                     "held": sum(1 for who in voices.values() if not who),
                     "regions": len(taken), "replaced": replaced,
                     "added": added},
    }  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    cut = commands.add_parser("clips")
    for name in ("diarization", "mono", "model", "work"):
        cut.add_argument(name, type=Path)
    cut.add_argument("--first", type=int)
    joined = commands.add_parser("tracks")
    for name in ("config", "diarization", "work"):
        joined.add_argument(name, type=Path)
    named = commands.add_parser("assign")
    for name in ("config", "diarization", "labels", "work", "output"):
        named.add_argument(name, type=Path)
    arguments = parser.parse_args(argv)
    segments = read_diarization(arguments.diarization)
    if arguments.command == "clips":
        report = clips(segments, arguments.mono, arguments.model, arguments.work, arguments.first)
    elif arguments.command == "tracks":
        report = tracks(settings.load(arguments.config), segments, arguments.work)
    else:
        if arguments.output.exists():
            raise ReplayError(f"{arguments.output} exists already")
        labels = settings.read_labels(arguments.labels)
        document = spliced(settings.load(arguments.config), labels, segments, arguments.work)
        arguments.output.write_text(json.dumps(document, ensure_ascii=False) + "\n",
                                    encoding="utf-8")  # fmt: skip
        report = {key: document[key] for key in ("counts", "overlaps")}
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
