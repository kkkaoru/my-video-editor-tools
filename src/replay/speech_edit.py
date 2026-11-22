"""Cut a recording's acknowledgments from its delivered movie and keep words out of its captions.

``video-config.json`` ``speechEdit`` asks for it (user, 2026-11-08: ハートミー、ナイスミー、
フォローありがとう are cut automatically, シェアハピ is never captioned, and an acknowledgment the
captions missed is silenced in place, not cut)::

    "speechEdit": {"cut": ["ハートミー", "ナイスミー", "フォロー"],
                   "omit": ["シェアハピセンキュー", "シェアハピ"],
                   "replace": [["コシアン", "こしあん"]],
                   "mute": [{"source": [1146.38, 1147.43], "text": "フォローありがとう"}]}

An acknowledgment is a ``cut`` word with what thanks or names with it: ありがとう before or after
(フォローもありがとう too), ナイス before, the viewer's name in katakana right before, or a name
with さん after. A bare word that its sentence goes on from ("ハートミーの柄") is kept. Its span
starts and ends in the voice's pauses when one is near, else at the recognised onsets; picture and
sound lose it, joined with 10 ms fades. ``omit`` words leave the captions only, ``replace``
respells them, and each ``mute`` span (seconds of the original recording, mapped through the cut
plan) is silenced with 20 ms ramps, the picture kept.

The edited movie is published as revision ``speech-<sha12>`` of the delivery, beside its caption
plan, SRT and face track moved onto the new clock and ``metadata/speech-edit-evidence.json``, which
the completion gate reads (``assess``). The delivery it came from is superseded and deleted. Its
sound must be the voice alone: music would hide the pauses and be silenced with the voice.

    python -m replay.speech_edit plan EDIT_ROOT DELIVERY.mp4 CUTS.json   # what would change
"""

import argparse
import json
import math
import re
import shutil
import subprocess
import wave
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay import (
    caption_faces,
    caption_plan,
    caption_revision,
    edit_completion,
    video_config,
    youtube_master,
)
from replay.core import ReplayError
from replay.recordings import record
from replay.speech_edit_evidence import (
    EVIDENCE,
    Intent,
    assess,
    intent,
    sha256,
    srt,
)

THANKS = r"(?:ありがと(?:うございます|ございます|う|ー)?(?:ね[ーぇ]?)?)"
NICE = r"(?:ナイス|ナイ|ない)"
SEPARATOR = r"[、。,!！?？]*"
NAME = r"[ァ-ヴ][ァ-ヴー]{1,9}"
HONOURED = r"[ぁ-ゖァ-ヴー]{1,10}(?:さん|ちゃん|くん|様)"
CONTINUES = re.compile(r"[ぁ-ゖ一-龯々]")  # a sentence goes on after the word
QUOTES = ("と", "って")  # 「フォローありがとうと思ってる」 quotes the words: no acknowledgment
SEPARATORS = frozenset("、。,!！?？")
ANALYSIS_RATE = 16000
LEVEL_SECONDS = 0.01
FLOOR_PERCENTILE = 20
PAUSE_ABOVE_FLOOR_DB = 10.0
PAUSE_LOWEST_DB = -50.0  # a pause threshold never below this: breaths stay voice
SILENT_DB = -120.0
SHORTEST_PAUSE_SECONDS = 0.08
LOOK_BACK_SECONDS = 0.4
ONSET_SLACK_SECONDS = 0.15
LOOK_AHEAD_SECONDS = 1.5
# Spoken graphemes take at least this long: onsets packed tighter were placed badly, and the next
# pause up to FOLLOW_SLACK_SECONDS past the next word's onset ends the span instead.
SECONDS_PER_GRAPHEME = 0.09
FOLLOW_SLACK_SECONDS = 0.4
DIP_ABOVE_PAUSE_DB = 10.0  # a gap between quick words is at most this above a pause
SHORTEST_GAP_SECONDS = 0.04
GAP_REACH_SECONDS = 0.3
ONSET_LEAD_SECONDS = 0.02
JOINT_FADE_SECONDS = 0.01
MUTE_RAMP_SECONDS = 0.02
FACE_KEYS = frozenset({"frame", "boxes"})
VIDEO_CODEC = ("-c:v", "h264_videotoolbox", "-b:v", "18M", "-profile:v", "high")
COLOUR = ("-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709",
          "-colorspace", "bt709", "-tag:v", "avc1")  # fmt: skip
AUDIO_CODEC = ("-c:a", "aac", "-b:a", "256k")
MINIMUM_PSNR = 35.0
SAMPLE_FRAMES = 30
REVISION = "speech-"
CARRIED = (".bgm.json", ".nameplate.png", ".caption-layout.json")
OWN_SIDECARS = (
    ".srt", ".captions.json", ".faces.json", ".srt.excitement.json", *CARRIED,
)  # fmt: skip
SUMMARIES = ".srt.summaries"
PSNR = re.compile(r"average:([0-9.]+|inf)")


@dataclass(frozen=True, slots=True)
class Mark:
    """One shown grapheme: its text, onset frame and page."""

    text: str
    frame: int
    title: int


@dataclass(frozen=True, slots=True)
class Span:
    """Delivery frames [start, end) and what is said there."""

    start: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class Edit:
    """What the movie loses or silences and what its captions show."""

    cuts: tuple[Span, ...]
    mutes: tuple[Span, ...]
    omitted: tuple[Span, ...]
    replaced: tuple[Span, ...]
    plan: dict[str, object]
    frames: int


def shown(plan: dict[str, object]) -> list[Mark]:
    """Every grapheme the plan shows, in order, without line breaks."""
    return [
        Mark(mark, frame, index)
        for index, title in enumerate(caption_plan.rows(plan["titles"], "titles"))
        for mark, frame in caption_revision.page_onsets(title)
    ]


def pattern(words: Sequence[str]) -> re.Pattern[str]:
    """An acknowledgment of one of ``words`` (see the module docstring)."""
    core = "(?:" + "|".join(sorted(map(re.escape, words), key=len, reverse=True)) + ")"
    return re.compile(
        rf"(?P<thanks>{THANKS}{SEPARATOR})?(?P<name>{NAME}(?={NICE}?{core}))?(?P<nice>{NICE})?"
        rf"{core}(?P<after>も?{SEPARATOR}{THANKS})?(?P<honoured>{SEPARATOR}{HONOURED})?"
    )


def owners(marks: Sequence[Mark]) -> tuple[str, list[int]]:
    """The marks' text and the mark each of its characters belongs to (one past the end last)."""
    text = "".join(mark.text for mark in marks)
    owner = [index for index, mark in enumerate(marks) for _ in mark.text]
    return text, [*owner, len(marks)]


def acknowledged(marks: Sequence[Mark], words: Sequence[str]) -> list[tuple[int, int]]:
    """The acknowledgments among ``marks`` as index ranges [first, stop), touching ones merged."""
    if not words:
        return []
    text, owner = owners(marks)
    regex = pattern(words)
    found: list[tuple[int, int]] = []
    for match in regex.finditer(text):
        first, stop = owner[match.start()], owner[match.end()]
        bare = not (match["nice"] or match["after"] or match["honoured"])
        if bare and continued(marks, stop, regex.match(text, match.end()) is not None):
            continue
        if quoted(marks, stop):
            continue
        while stop < len(marks) and marks[stop].text in SEPARATORS:
            stop += 1  # its 「!」 goes with it
        between = "".join(mark.text for mark in marks[found[-1][1] : first]) if found else "x"
        if found and set(between) <= SEPARATORS:
            found[-1] = (found[-1][0], stop)
        else:
            found.append((first, stop))
    return found


def quoted(marks: Sequence[Mark], stop: int) -> bool:
    """Whether a quoting 「と」 or 「って」 follows the words on their page."""
    after = "".join(
        mark.text for mark in marks[stop : stop + 2] if mark.title == marks[stop - 1].title
    )
    return after.startswith(QUOTES)


def continued(marks: Sequence[Mark], stop: int, another: bool) -> bool:
    """Whether the sentence goes on from the word ending before mark ``stop`` on its page."""
    return (
        stop < len(marks)
        and marks[stop].title == marks[stop - 1].title
        and CONTINUES.match(marks[stop].text) is not None
        and not another
    )


def occurrences(
    marks: Sequence[Mark], words: Sequence[str], taken: set[int]
) -> list[tuple[int, int]]:
    """Index ranges of ``words`` among ``marks``, longest first, clear of ``taken`` and of each
    other."""
    text, owner = owners(marks)
    found: list[tuple[int, int]] = []
    used = set(taken)
    for word in sorted(words, key=len, reverse=True):
        at = text.find(word)
        while at >= 0:
            first, stop = owner[at], owner[at + len(word)]
            if used.isdisjoint(range(first, stop)):
                found.append((first, stop))
                used.update(range(first, stop))
            at = text.find(word, at + 1)
    return sorted(found)


def levels(samples: NDArray[np.int16]) -> NDArray[np.float64]:
    """RMS level in dBFS every 10 ms of 16 kHz mono samples."""
    size = round(ANALYSIS_RATE * LEVEL_SECONDS)
    frames = samples[: len(samples) // size * size].astype(np.float64).reshape(-1, size)
    power = (frames**2).mean(axis=1) / 32768**2
    return np.where(power > 0, 10 * np.log10(np.maximum(power, 1e-30)), SILENT_DB)


def pause_level(level: NDArray[np.float64]) -> float:
    """Below this the voice pauses: the recording's floor plus PAUSE_ABOVE_FLOOR_DB, never below
    PAUSE_LOWEST_DB."""
    floor = float(np.percentile(level, FLOOR_PERCENTILE)) if len(level) else SILENT_DB
    return max(floor + PAUSE_ABOVE_FLOOR_DB, PAUSE_LOWEST_DB)


def quiet_runs(
    level: NDArray[np.float64], below: float, seconds: float
) -> list[tuple[float, float]]:
    """Runs of at least ``seconds`` quieter than ``below`` dBFS, in seconds."""
    quiet = np.concatenate([[0], (level < below).astype(np.int8), [0]])
    edges = np.flatnonzero(np.diff(quiet))
    shortest = round(seconds / LEVEL_SECONDS)
    return [
        (start * LEVEL_SECONDS, end * LEVEL_SECONDS)
        for start, end in zip(edges[::2], edges[1::2], strict=True)
        if end - start >= shortest
    ]


def pauses(level: NDArray[np.float64]) -> list[tuple[float, float]]:
    """Where the voice pauses (``pause_level``) for at least SHORTEST_PAUSE_SECONDS."""
    return quiet_runs(level, pause_level(level), SHORTEST_PAUSE_SECONDS)


def gaps(level: NDArray[np.float64]) -> list[tuple[float, float]]:
    """Shorter breaks between words: at most DIP_ABOVE_PAUSE_DB above a pause for
    SHORTEST_GAP_SECONDS: a word boundary in quick speech (a stop's closure is shorter or
    louder)."""
    return quiet_runs(level, pause_level(level) + DIP_ABOVE_PAUSE_DB, SHORTEST_GAP_SECONDS)


def quietest(level: NDArray[np.float64], start: float, end: float) -> float:
    """The quietest 10 ms in [start, end), in seconds (``start`` when it holds none)."""
    first, stop = round(start / LEVEL_SECONDS), round(end / LEVEL_SECONDS)
    part = level[first:stop]
    return start if not len(part) else (first + int(np.argmin(part))) * LEVEL_SECONDS


def cut_span(
    marks: Sequence[Mark],
    found: tuple[int, int],
    level: NDArray[np.float64],
    breaks: tuple[Sequence[tuple[float, float]], Sequence[tuple[float, float]]],
    rate: int,
) -> Span:
    """The delivery frames an acknowledgment takes; ``breaks`` are the voice's pauses and gaps.

    It starts in the last pause (else gap) just before its first onset, else at that onset; it
    ends in the first pause after its last onset, else in the last gap before the next word's
    onset, else at that onset. When its onsets are packed tighter than speech allows, the next
    word's onset was placed early: a pause or gap up to FOLLOW_SLACK_SECONDS past it counts."""
    quiet, short = breaks
    first, stop = found
    spoken = [index for index in range(first, stop) if marks[index].text not in SEPARATORS]
    onset, last = marks[spoken[0]].frame / rate, marks[spoken[-1]].frame / rate
    earlier = [mark for mark in marks[:first] if mark.text not in SEPARATORS]
    later = [mark for mark in marks[stop:] if mark.text not in SEPARATORS]
    previous = earlier[-1].frame / rate if earlier else 0.0
    following = later[0].frame / rate if later else len(level) * LEVEL_SECONDS
    before = [
        pause for pause in quiet
        if max(previous, onset - LOOK_BACK_SECONDS) <= pause[1] <= onset + ONSET_SLACK_SECONDS
    ]  # fmt: skip
    near = [gap for gap in short if max(previous, onset - GAP_REACH_SECONDS) <= gap[1] <= onset]
    if before:
        start = round(max(previous, sum(before[-1]) / 2) * rate)
    elif near:
        start = round(max(previous, sum(near[-1]) / 2) * rate)
    else:  # never into the word before: the frame at or after the onset's lead
        start = math.ceil(max(previous, onset - ONSET_LEAD_SECONDS) * rate - 1e-6)
    packed = following - onset < len(spoken) * SECONDS_PER_GRAPHEME
    slack = FOLLOW_SLACK_SECONDS if packed else 0.0
    horizon = min(last + LOOK_AHEAD_SECONDS, following + slack)
    after = [pause for pause in quiet if last <= pause[0] < horizon]
    inside = [gap for gap in short if last <= gap[0] < following]
    late = [gap for gap in short if following <= gap[0] < horizon] if packed else []
    if after:
        end = round(sum(after[0]) / 2 * rate)
    elif inside or late:
        end = round(sum(inside[-1] if inside else late[0]) / 2 * rate)
    elif following - last <= LOOK_AHEAD_SECONDS:  # never into the word after
        end = math.floor((following - ONSET_LEAD_SECONDS) * rate + 1e-6)
    else:
        end = round(quietest(level, last + LEVEL_SECONDS * 10, last + LOOK_AHEAD_SECONDS) * rate)
    text = "".join(mark.text for mark in marks[first:stop])
    return Span(start, max(end, start + 1), text)


def merged(spans: Sequence[Span], frames: int) -> list[Span]:
    """``spans`` within [0, frames), sorted, overlapping or touching ones joined."""
    result: list[Span] = []
    for span in sorted(spans, key=lambda item: item.start):
        start, end = max(0, span.start), min(frames, span.end)
        if end <= start:
            continue
        if result and start <= result[-1].end:
            last = result.pop()
            result.append(Span(last.start, max(last.end, end), f"{last.text}{span.text}"))
        else:
            result.append(Span(start, end, span.text))
    return result


def mover(cuts: Sequence[Span]) -> Callable[[int], int]:
    """A delivery frame's frame on the edited clock (a cut frame moves to where its cut was)."""
    starts = [cut.start for cut in cuts]
    removed = list(np.cumsum([0, *(cut.end - cut.start for cut in cuts)]))

    def move(frame: int) -> int:
        at = bisect_right(starts, frame) - 1
        if at < 0:
            return frame
        cut = cuts[at]
        return cut.start - int(removed[at]) if frame < cut.end else frame - int(removed[at + 1])

    return move


def kept(cuts: Sequence[Span], frames: int) -> list[tuple[int, int]]:
    """The delivery frame ranges [start, end) the edited movie keeps."""
    ranges, at = [], 0
    for cut in cuts:
        if cut.start > at:
            ranges.append((at, cut.start))
        at = cut.end
    return [*ranges, *([(at, frames)] if at < frames else [])]


def source_span(
    rows: Sequence[dict[str, object]], start: float, end: float, rate: int
) -> Span | None:
    """The delivery frames that show source seconds [start, end) (cut-plan rows), or None."""
    first, last = round(start * rate), round(end * rate)
    shown_frames = [
        (int(str(row["output_start_frame"])) + max(first, source) - source,
         int(str(row["output_start_frame"])) + min(last, stop) - source)
        for row in rows
        for source, stop in [(int(str(row["source_start_frame"])),
                              int(str(row["source_end_frame"])))]
        if source < last and first < stop
    ]  # fmt: skip
    if not shown_frames:
        return None
    return Span(shown_frames[0][0], shown_frames[-1][1], "")


def edited_titles(
    plan: dict[str, object],
    marks: Sequence[Mark],
    removed: set[int],
    replacements: dict[int, tuple[int, list[str]]],
    move: Callable[[int], int],
) -> list[dict[str, object]]:
    """The plan's pages with ``removed`` marks gone, ``replacements`` (first mark: stop, new
    graphemes) respelled and every frame moved; a changed page is laid out again."""
    titles = caption_plan.rows(plan["titles"], "titles")
    rate = caption_plan.integer(plan["rate"], "rate")
    margins = caption_plan.integer(plan.get("safeLeft", 0), "safeLeft") + caption_plan.integer(
        plan.get("safeRight", 0), "safeRight"
    )
    width = float(caption_plan.integer(plan["width"], "width") - margins)
    pages: list[dict[str, object]] = []
    owned: dict[int, list[int]] = {}
    for index, mark in enumerate(marks):
        owned.setdefault(mark.title, []).append(index)
    for number, title in enumerate(titles):
        texts: list[str] = []
        frames: list[int] = []
        changed, skip = False, -1
        for index in owned.get(number, []):
            if index < skip:
                continue
            if index in replacements:
                stop, new = replacements[index]
                old = [mark.text for mark in marks[index:stop]]
                frames.extend(
                    move(frame)
                    for frame in caption_revision.respaced(
                        old, [m.frame for m in marks[index:stop]], new
                    )
                )
                texts.extend(new)
                changed, skip = True, stop
            elif index in removed:
                changed = True
            else:
                texts.append(marks[index].text)
                frames.append(move(marks[index].frame))
        if not texts:
            continue
        own = owned.get(number, [])
        # A page whose first words went shows from its first kept word, not over the gone ones.
        begin = frames[0] if own and own[0] in removed else move(int(str(title["startFrame"])))
        span = (min(begin, frames[0]), max(move(int(str(title["endFrame"]))), frames[-1] + 1))
        if not changed:
            moved = [
                move(int(str(frame))) for frame in caption_plan.rows_of(title["graphemeFrames"])
            ]
            pages.append(
                {**title, "startFrame": span[0], "endFrame": span[1], "graphemeFrames": moved}
            )
            continue
        style = record(title.get("style", plan["style"]))
        size = float(str(style["fontSize"]))
        pages.append(
            caption_revision.page_title(
                title, texts, frames, span, size=size, width=width, rate=rate
            )
        )
    return settled(pages)


def settled(pages: list[dict[str, object]]) -> list[dict[str, object]]:
    """One speaker's pages never overlap. Another speaker keeps its own clock, so two people
    talking at once both stay on screen. A page still ends no earlier than its last grapheme."""
    result = sorted(pages, key=lambda page: int(str(page["startFrame"])))
    groups: dict[object, list[int]] = {}
    for index, page in enumerate(result):
        groups.setdefault(page.get("speaker"), []).append(index)
    for indexes in groups.values():
        _settle_speaker(result, indexes)
    return sorted(result, key=lambda page: int(str(page["startFrame"])))


def _settle_speaker(result: list[dict[str, object]], indexes: list[int]) -> None:
    """Close one speaker's pages onto each other, in the order ``indexes`` already has."""
    for cursor in range(len(indexes) - 1):
        _close_page(result, indexes[cursor], indexes[cursor + 1])


def _close_page(result: list[dict[str, object]], left: int, right: int) -> None:
    """End ``left`` where ``right`` starts, never before its last grapheme; ``right`` then starts
    after that."""
    page, following = result[left], result[right]
    last = int(str(caption_plan.rows_of(page["graphemeFrames"])[-1]))
    end = max(last + 1, min(int(str(page["endFrame"])), int(str(following["startFrame"]))))
    result[left] = {**page, "endFrame": end}
    if int(str(following["startFrame"])) < end:
        frames = [
            max(end, int(str(frame))) for frame in caption_plan.rows_of(following["graphemeFrames"])
        ]
        closing = max(int(str(following["endFrame"])), frames[-1] + 1)
        result[right] = {
            **following,
            "startFrame": end,
            "graphemeFrames": frames,
            "endFrame": closing,
        }


def edit(
    plan: dict[str, object],
    wanted: Intent,
    *,
    level: NDArray[np.float64],
    rows: Sequence[dict[str, object]],
) -> Edit:
    """Everything the speech edit changes, on the delivery clock of ``plan``'s movie."""
    rate, frames = (
        caption_plan.integer(plan["rate"], "rate"),
        caption_plan.integer(plan["frames"], "frames"),
    )
    marks = shown(plan)
    breaks = (pauses(level), gaps(level))
    found = acknowledged(marks, wanted.cut)
    cuts = merged([cut_span(marks, item, level, breaks, rate) for item in found], frames)
    taken = {index for first, stop in found for index in range(first, stop)}
    omitted = occurrences(marks, wanted.omit, taken)
    removed = taken | {index for first, stop in omitted for index in range(first, stop)}
    respelled = [
        (first, stop, caption_revision.graphemes(new))
        for old, new in wanted.replace
        for first, stop in occurrences(marks, (old,), removed)
    ]
    mutes = merged(
        [
            Span(span.start, span.end, mute.text)
            for mute in wanted.mute
            if (span := source_span(rows, mute.start, mute.end, rate)) is not None
        ],
        frames,
    )
    move = mover(cuts)
    titles = edited_titles(
        plan, marks, removed, {first: (stop, new) for first, stop, new in respelled}, move
    )
    remaining = frames - sum(cut.end - cut.start for cut in cuts)
    edited = caption_plan.validate({**plan, "frames": remaining, "titles": titles})

    def spans(ranges: Sequence[tuple[int, int]]) -> tuple[Span, ...]:
        return tuple(
            Span(marks[first].frame, marks[stop - 1].frame + 1,
                 "".join(mark.text for mark in marks[first:stop]))
            for first, stop in ranges
        )  # fmt: skip

    return Edit(
        cuts=tuple(cuts),
        mutes=tuple(mutes),
        omitted=spans(omitted),
        replaced=spans([(first, stop) for first, stop, _ in respelled]),
        plan=edited,
        frames=remaining,
    )


def moved_faces(track: dict[str, object], cuts: Sequence[Span]) -> dict[str, object]:
    """The face track on the edited clock: samples inside a cut go."""
    move = mover(cuts)
    samples = [record(sample) for sample in caption_plan.rows_of(track["samples"])]
    kept_samples = [
        {**sample, "frame": move(int(str(sample["frame"])))}
        for sample in samples
        if not any(cut.start <= int(str(sample["frame"])) < cut.end for cut in cuts)
    ]
    return {**track, "samples": kept_samples}


def selection(ranges: Sequence[tuple[int, int]]) -> str:
    """An ffmpeg ``select`` expression keeping the frame ranges [start, end)."""
    return "+".join(f"between(n,{start},{end - 1})" for start, end in ranges)


def stream_audio(movie: Path, ffprobe: str) -> tuple[int, int]:
    """The movie's audio sample rate and channel count."""
    found = record(json.loads(subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=sample_rate,channels", "-of", "json", str(movie)],
        capture_output=True, text=True, check=True,
    ).stdout))  # fmt: skip
    streams = caption_plan.rows_of(found.get("streams"))
    if len(streams) != 1:
        raise ReplayError(f"{movie.name} does not hold exactly one audio stream")
    stream = record(streams[0])
    return int(str(stream["sample_rate"])), int(str(stream["channels"]))


def shaped_audio(
    source: NDArray[np.float32],
    ranges: Sequence[tuple[int, int]],
    mutes: Sequence[Span],
    *,
    per_frame: int,
    sample_rate: int,
) -> Iterator[NDArray[np.float32]]:
    """Each kept range's sound (a short source is padded with silence), silenced over ``mutes``
    and faded at each joint."""
    ramp = max(1, round(MUTE_RAMP_SECONDS * sample_rate))
    fade = round(JOINT_FADE_SECONDS * sample_rate)
    for number, (start, end) in enumerate(ranges):
        part = np.zeros(((end - start) * per_frame, source.shape[1]), np.float32)
        found = source[start * per_frame : end * per_frame]
        part[: len(found)] = found
        at = np.arange(start * per_frame, end * per_frame)
        gain = np.ones(len(part))
        for mute in mutes:
            low, high = mute.start * per_frame, mute.end * per_frame
            gain = np.minimum(gain, np.clip(np.maximum(low - at, at - high) / ramp, 0.0, 1.0))
        edge = min(fade, len(gain))
        if number and edge:
            gain[:edge] *= np.linspace(0.0, 1.0, edge)
        if number < len(ranges) - 1 and edge:
            gain[-edge:] *= np.linspace(1.0, 0.0, edge)
        yield (part * gain[:, None]).astype(np.float32)


def render(
    movie: Path, edited: Edit, frames: int, output: Path, *, ffmpeg: str, ffprobe: str, rate: int
) -> None:
    """``movie`` without the cut frames, its sound shaped by ``shaped_audio``, encoded once."""
    work = output.parent
    sample_rate, channels = stream_audio(movie, ffprobe)
    if sample_rate % rate:
        raise ReplayError(f"{sample_rate} Hz audio does not divide into {rate} fps frames")
    raw, wav, script = (work / f".{output.stem}.{suffix}" for suffix in ("f32", "wav", "filter"))
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-nostdin", "-i", str(movie), "-vn", "-ac", str(channels),
         "-ar", str(sample_rate), "-f", "f32le", str(raw)],
        check=True,
    )  # fmt: skip
    ranges = kept(edited.cuts, frames)
    source = np.memmap(raw, dtype=np.float32, mode="r").reshape(-1, channels)
    with wave.open(str(wav), "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        for part in shaped_audio(source, ranges, edited.mutes, per_frame=sample_rate // rate,
                                 sample_rate=sample_rate):  # fmt: skip
            stream.writeframes((np.clip(part, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    del source
    script.write_text(
        f"[0:v]select='{selection(ranges)}',setpts=N/({rate}*TB)[v]", encoding="utf-8"
    )
    partial = output.with_name(f".{output.name}.partial.mp4")
    try:
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-nostdin", "-i", str(movie), "-i", str(wav),
             "-/filter_complex", str(script), "-map", "[v]", "-map", "1:a:0",
             "-fps_mode", "passthrough", *VIDEO_CODEC, *COLOUR, *AUDIO_CODEC,
             "-movflags", "+faststart", str(partial)],
            check=True,
        )  # fmt: skip
        partial.rename(output)
    finally:
        for path in (raw, wav, script, partial):
            path.unlink(missing_ok=True)


def mapped_psnr(
    movie: Path, edited: Path, ranges: Sequence[tuple[int, int]], *, ffmpeg: str, rate: int
) -> float:
    """The mean PSNR of every SAMPLE_FRAMES-th edited frame against the frame it came from."""
    pick = f"select='not(mod(n,{SAMPLE_FRAMES}))',setpts=N"
    script = edited.with_name(f".{edited.stem}.psnr-filter")
    script.write_text(
        f"[0:v]{pick}[a];[1:v]select='{selection(ranges)}',setpts=N/({rate}*TB),{pick}[b];"
        "[a][b]psnr",
        encoding="utf-8",
    )
    try:
        result = subprocess.run(
            [ffmpeg, "-v", "info", "-nostdin", "-i", str(edited), "-i", str(movie),
             "-/filter_complex", str(script), "-f", "null", "-"],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
    finally:
        script.unlink(missing_ok=True)
    found = PSNR.findall(result.stderr)
    if not found:
        raise ReplayError("ffmpeg reported no PSNR")
    return float("inf") if found[-1] == "inf" else float(found[-1])


def spans_of(spans: Sequence[Span]) -> list[dict[str, object]]:
    return [{"startFrame": span.start, "endFrame": span.end, "text": span.text} for span in spans]


def evidence_of(
    root: Path, published: Path, edited: Edit, wanted: Intent, measured: dict[str, object]
) -> dict[str, object]:
    """What ``assess`` checks: the delivery it came from (which passed its gate), the intent, the
    changes and the movie, plan and SRT made."""
    plan = published.with_name(f"{published.stem}{caption_plan.SUFFIX}")
    return {
        "version": 1, "kind": "speech-edit",
        "intent": {"cut": list(wanted.cut), "omit": list(wanted.omit),
                   "replace": [list(pair) for pair in wanted.replace],
                   "mute": [asdict(mute) for mute in wanted.mute]},
        "editConfigSHA256": sha256(root / "edit-config.json"),
        "base": measured["base"],
        "cuts": spans_of(edited.cuts), "mutes": spans_of(edited.mutes),
        "omitted": spans_of(edited.omitted), "replaced": spans_of(edited.replaced),
        "movie": {"path": str(published), "bytes": published.stat().st_size,
                  "sha256": sha256(published), "frames": edited.frames},
        "plan": {"path": str(plan), "sha256": sha256(plan)},
        "srt": {"path": str(published.with_suffix(".srt")),
                "sha256": sha256(published.with_suffix(".srt"))},
        "psnrMeanDb": measured["psnr"], "minimumPsnrDb": MINIMUM_PSNR,
        "code": {str(Path(__file__).resolve()): sha256(Path(__file__).resolve())},
        "madeAt": datetime.now(UTC).isoformat(),
        "qualityApproved": False,
    }  # fmt: skip


def publish(
    root: Path,
    base: Path,
    staged: Path,
    edited: Edit,
    wanted: Intent,
    measured: dict[str, object],
) -> Path:
    """``staged`` as revision ``speech-<sha12>`` beside its plan, SRT and face track, older
    revisions under the name superseded, the gate passed; then the base and its sidecars go."""
    revision = base.parents[2] / f"{REVISION}{sha256(staged)[:12]}"
    published = revision / "delivery" / base.name
    published.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    (revision / "metadata").mkdir(mode=0o700, exist_ok=True)
    shutil.move(staged, published)
    plan = {**edited.plan, "movie": published.name}
    plate = caption_plan.nameplate(plan["nameplate"])
    icon = None if plate is None else base.parent / str(plate["icon"])
    caption_plan.write(plan, published.parent, icon)
    published.with_suffix(".srt").write_text(srt(plan), encoding="utf-8")
    faces = caption_faces.path(base)
    if faces.is_file():
        caption_faces.write(
            moved_faces(record(json.loads(faces.read_text("utf-8"))), edited.cuts), published
        )
    for suffix in CARRIED:
        if base.with_suffix(suffix).is_file() and not published.with_suffix(suffix).exists():
            shutil.copy2(base.with_suffix(suffix), published.with_suffix(suffix))
    evidence = revision / "metadata" / EVIDENCE
    evidence.write_text(
        json.dumps(evidence_of(root, published, edited, wanted, measured),
                   indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    edit_completion.supersede_replaced(root, published)
    failures = assess(evidence, delivery=published, root=root)
    if failures:
        raise ReplayError(f"The speech-edited movie fails its completion check: {failures}")
    reason = f"replaced by its speech edit {published} ({EVIDENCE})"
    youtube_master.delete([base, *(base.with_suffix(suffix) for suffix in OWN_SIDECARS)], reason)
    summaries = base.with_suffix(SUMMARIES)
    if summaries.is_dir():
        youtube_master.delete(sorted(summaries.iterdir()), reason)
        summaries.rmdir()
    return published


def made(
    root: Path,
    base: Path,
    wanted: Intent,
    *,
    gate: dict[str, object],
    rows: Sequence[dict[str, object]],
    work: Path,
    ffmpeg: str,
    ffprobe: str,
) -> Path:
    """Edit ``base`` as ``wanted`` asks and publish it. ``gate`` is the caller's proof that
    ``base`` passed its completion gate unchanged since (``passed`` true and what shows it): a
    caption revision rewrites the SRT the delivery's own evidence pins, and the edited movie gets
    an SRT and a plan of its own."""
    if gate.get("passed") is not True:
        raise ReplayError(f"{base.name} has not passed its completion gate: {gate}")
    plan = caption_plan.validate(
        json.loads(base.with_name(f"{base.stem}{caption_plan.SUFFIX}").read_text("utf-8"))
    )
    rate, frames = (
        caption_plan.integer(plan["rate"], "rate"),
        caption_plan.integer(plan["frames"], "frames"),
    )
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    edited = edit(plan, wanted, level=levels(analysis_samples(base, ffmpeg)), rows=rows)
    staged = work / base.name
    staged.unlink(missing_ok=True)
    render(base, edited, frames, staged, ffmpeg=ffmpeg, ffprobe=ffprobe, rate=rate)
    probe = youtube_master.probe(staged, ffprobe)
    if (
        probe.frames != edited.frames
        or not probe.audio
        or abs(probe.audio[0] - probe.video_seconds) > 1 / rate
    ):
        raise ReplayError(f"The edited movie holds {probe.frames} frames, not {edited.frames}")
    psnr = mapped_psnr(base, staged, kept(edited.cuts, frames), ffmpeg=ffmpeg, rate=rate)
    if psnr < MINIMUM_PSNR:
        raise ReplayError(f"The edited movie differs from its delivery (PSNR {psnr:.1f} dB)")
    measured: dict[str, object] = {
        "base": {"path": str(base), "bytes": base.stat().st_size, "sha256": sha256(base),
                 "frames": frames, "gate": gate},
        "psnr": round(psnr, 2),
    }  # fmt: skip
    return publish(root, base, staged, edited, wanted, measured)


def published_before(base: Path) -> Path | None:
    """The speech edit of ``base`` an earlier run published (it then deleted ``base``), if any."""
    if base.exists():
        return None
    found = sorted(base.parents[2].glob(f"{REVISION}*/delivery/{base.name}"))
    edited = [path for path in found if (path.parents[1] / "metadata" / EVIDENCE).is_file()]
    return max(edited, key=lambda path: path.stat().st_mtime) if edited else None


def analysis_samples(movie: Path, ffmpeg: str) -> NDArray[np.int16]:
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(movie), "-vn", "-ac", "1",
         "-ar", str(ANALYSIS_RATE), "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return np.frombuffer(raw, dtype="<i2")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    planned = commands.add_parser("plan", help="print what the speech edit would change")
    planned.add_argument("root", type=Path)
    planned.add_argument("delivery", type=Path)
    planned.add_argument("cuts", type=Path, help="the cut plan's supported-cuts.json")
    planned.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args(argv)
    wanted = intent(video_config.value(args.root, "speechEdit", None))
    if wanted is None:
        raise ReplayError(f"{args.root} has no speechEdit in video-config.json")
    plan = caption_plan.validate(
        json.loads(
            args.delivery.with_name(f"{args.delivery.stem}{caption_plan.SUFFIX}").read_text("utf-8")
        )
    )
    rows = [
        record(row)
        for row in caption_plan.rows_of(record(json.loads(args.cuts.read_text("utf-8")))["cuts"])
    ]
    edited = edit(
        plan, wanted, level=levels(analysis_samples(args.delivery, args.ffmpeg)), rows=rows
    )
    rate = caption_plan.integer(plan["rate"], "rate")
    for kind, spans in (("cut", edited.cuts), ("mute", edited.mutes), ("omit", edited.omitted),
                        ("replace", edited.replaced)):  # fmt: skip
        for span in spans:
            print(f"{kind:7s} {span.start / rate:9.3f}-{span.end / rate:9.3f} {span.text}")
    removed = sum(cut.end - cut.start for cut in edited.cuts)
    print(f"cuts {len(edited.cuts)} ({removed / rate:.1f} s), mutes {len(edited.mutes)}, "
          f"omitted {len(edited.omitted)}, replaced {len(edited.replaced)}; "
          f"{edited.frames} frames left of {plan['frames']}")  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
