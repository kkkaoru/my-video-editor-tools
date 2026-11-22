"""Name each recognized word's speaker from a diarization, anchored by enrolled seconds.

Used by ``replay.multi_speaker_still``. The diarization is Nemotron 3.5 Transcribe's speaker branch
(``replay.speaker_turns``: ``segments`` of ``start``, ``end`` and
a numbered ``speaker`` on the recognition input's clock). Its numbers say nothing about who is who,
so each of a config speaker's ``enroll`` spans names the number that covers most of it; two config
speakers on one number, or an enrolled span no number talks in, is refused. A speaker may own
several numbers: over two hours a diarizer can give one voice a new number (the earlier
Nemotron-3-Diarization on rFIx2h_yonE, 2026-11-13: from 3671 s one speaker's turns went to a third
number, which overlapped the first
number 7 s and the other speaker 312 s in that hour); a span enrolled there names it. Each speaker's
numbers become one (``merged``) before the turns are steadied (``steadied``), so a voice split in
two never loses a window to the other. A word takes the speaker whose segments overlap it most when
that overlap is at least ``DOMINANT`` times the next one's; a word in no segment takes the one
speaker whose segments end or start within ``NEAR_SECONDS``. A run of unclear words between two
words of one speaker is theirs where each word's larger overlap is theirs too (or it lies in no
segment); any other word, and any word of an unnamed number, stays ``unassigned`` (grey, centred).
The segments are read by ``replay.diarized_words.read_diarization``.

WavLM x-vectors were measured first on 8VsPf99vRlk (two young women on one room microphone): the
enrolled voices scored 0.80 against each other and neither utterances nor 1.5 s windows split
into two groups (unimodal margins, even smoothed over 3 s), while Nemotron's turns matched the
user's named line (「味の素どこだ」 1327.0-1329.0 one speaker, the answer 「味の素探ししてるの」
the other) and diarized a five-minute probe in 1.3 s.

    python -m replay.multi_speaker_assign CONFIG DIARIZATION LABELS OUTPUT
"""

import argparse
import bisect
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from replay import multi_speaker_config as settings
from replay.core import ReplayError
from replay.diarized_words import SpeechSegment, read_diarization

DOMINANT = 2.0
NEAR_SECONDS = 0.5
SLACK_SECONDS = 1e-3
STEADY_WINDOW_SECONDS = 4.0
TOGETHER_SECONDS = 1.0
UNASSIGNED = "unassigned"


def overlap(first: settings.Span, second: settings.Span) -> float:
    return max(0.0, min(first[1], second[1]) - max(first[0], second[0]))


def numbers(config: settings.Config, segments: Sequence[SpeechSegment]) -> dict[int, str]:
    """Each diarization number a config speaker's enrolment names: per enrolled span, the number
    covering most of it."""
    found: dict[int, str] = {}
    for person in config.speakers:
        for span in person.enroll:
            covered: dict[int, float] = {}
            for segment in segments:
                share = overlap((segment.start, segment.end), span)
                covered[segment.speaker] = covered.get(segment.speaker, 0.0) + share
            best = max(covered, key=covered.__getitem__, default=None)
            if best is None or covered[best] == 0:
                raise ReplayError(f"No diarized speaker talks in {person.id}'s enrolment")
            if found.get(best, person.id) != person.id:
                raise ReplayError(f"{found[best]} and {person.id} enrol the same diarized speaker")
            found[best] = person.id
    return found


def merged(segments: Sequence[SpeechSegment], named: dict[int, str]) -> list[SpeechSegment]:
    """The segments with each speaker's numbers as one, the smallest; unnamed numbers kept."""
    first: dict[str, int] = {}
    for number, who in sorted(named.items()):
        first.setdefault(who, number)
    return [SpeechSegment(segment.start, segment.end, first[named[segment.speaker]])
            if segment.speaker in named else segment for segment in segments]  # fmt: skip


def steady_speaker(turn: SpeechSegment, near: Sequence[SpeechSegment]) -> int:
    middle = (turn.start + turn.end) / 2
    window = (middle - STEADY_WINDOW_SECONDS / 2, middle + STEADY_WINDOW_SECONDS / 2)
    amounts = {turn.speaker: turn.end - turn.start}
    for other in near:
        if other is not turn:
            share = overlap((other.start, other.end), window)
            amounts[other.speaker] = amounts.get(other.speaker, 0.0) + share
    return max(amounts, key=amounts.__getitem__)


def steadied(segments: Sequence[SpeechSegment]) -> list[SpeechSegment]:
    """Each turn takes whoever speaks most in the ``STEADY_WINDOW_SECONDS`` around it, unless
    another speaker talks over it for ``TOGETHER_SECONDS`` or more: the diarizer flickers between
    alike voices (transcribe app 9f3705c, ported). ``segments`` are in start order."""
    starts = [segment.start for segment in segments]
    longest = max((segment.end - segment.start for segment in segments), default=0.0)
    found = []
    for turn in segments:
        middle = (turn.start + turn.end) / 2
        reach = STEADY_WINDOW_SECONDS / 2 + longest
        near = segments[bisect.bisect_left(starts, middle - reach) :
                        bisect.bisect_right(starts, middle + reach)]  # fmt: skip
        together = any(
            other.speaker != turn.speaker
            and overlap((other.start, other.end), (turn.start, turn.end)) >= TOGETHER_SECONDS
            for other in near
        )
        speaker = turn.speaker if together else steady_speaker(turn, near)
        found.append(SpeechSegment(turn.start, turn.end, speaker))
    return found


def starts_of(segments: Sequence[SpeechSegment]) -> tuple[list[int], list[float], float]:
    """The turns' indices by start, those starts, and the longest turn: ``nearby``'s index."""
    order = sorted(range(len(segments)), key=lambda index: segments[index].start)
    longest = max((segment.end - segment.start for segment in segments), default=0.0)
    return order, [segments[index].start for index in order], longest


def nearby(word: settings.Label, segments: Sequence[SpeechSegment],
           index: tuple[list[int], list[float], float]) -> list[SpeechSegment]:  # fmt: skip
    """The turns that can overlap ``word`` or lie within ``NEAR_SECONDS`` of it, in their own
    order: ``coverage`` and ``speaker_of`` give the same answer from them as from every turn (the
    rest add nothing), without measuring every turn against every word."""
    order, starts, longest = index
    slack = NEAR_SECONDS + SLACK_SECONDS  # a superset, whatever the rounding of the bounds
    low = bisect.bisect_left(starts, word.start - longest - slack)
    high = bisect.bisect_right(starts, word.end + slack)
    return [segments[at] for at in sorted(order[low:high])]


def coverage(word: settings.Label, segments: Sequence[SpeechSegment]) -> dict[int, float]:
    """Seconds of the word each diarized number speaks over."""
    covered: dict[int, float] = {}
    for segment in segments:
        share = overlap((word.start, word.end), (segment.start, segment.end))
        if share > 0:
            covered[segment.speaker] = covered.get(segment.speaker, 0.0) + share
    return covered


def speaker_of(
    word: settings.Label, segments: Sequence[SpeechSegment], named: dict[int, str]
) -> str:
    covered = coverage(word, segments)
    if not covered:
        near = {
            segment.speaker
            for segment in segments
            if segment.start - NEAR_SECONDS <= word.end and word.start <= segment.end + NEAR_SECONDS
        }
        covered = dict.fromkeys(near, 1.0) if len(near) == 1 else {}
    ranked = sorted(covered.values(), reverse=True)
    if not ranked or len(ranked) > 1 and ranked[0] < DOMINANT * ranked[1]:
        return UNASSIGNED
    return named.get(max(covered, key=covered.__getitem__), UNASSIGNED)


def leading(word: settings.Label, segments: Sequence[SpeechSegment], named: dict[int, str]) -> str:
    """The speaker with the most overlap, however slight the lead; ``unassigned`` in silence."""
    covered = coverage(word, segments)
    best = max(covered, key=covered.__getitem__, default=None)
    return UNASSIGNED if best is None else named.get(best, UNASSIGNED)


def filled(labels: Sequence[settings.Label], speakers: Sequence[str],
           leads: Sequence[str]) -> list[str]:  # fmt: skip
    """``assignAll``: an unassigned word takes its lead, else the nearest assigned word's
    speaker in time (midpoints); all stay unassigned only when no word has a speaker."""
    found = [lead if who == UNASSIGNED else who for who, lead in zip(speakers, leads, strict=True)]
    known = [((label.start + label.end) / 2, who) for label, who in zip(labels, found, strict=True)
             if who != UNASSIGNED]  # fmt: skip
    if not known:
        return found
    return [who if who != UNASSIGNED else
            min(known, key=lambda item: abs(item[0] - (label.start + label.end) / 2))[1]
            for label, who in zip(labels, found, strict=True)]  # fmt: skip


def bridged(speakers: Sequence[str], leads: Sequence[str]) -> list[str]:
    """A run of unassigned words between two words of one speaker is theirs word by word, when
    that word's larger overlap is also theirs or it lies in no segment: two weak signals agree.
    A word whose larger overlap is the other speaker stays unassigned."""
    found = list(speakers)
    index = 0
    while index < len(found):
        end = index
        while end < len(found) and found[end] == UNASSIGNED:
            end += 1
        owner = found[index - 1] if index > 0 and end < len(found) else UNASSIGNED
        if end > index and owner != UNASSIGNED and owner == found[end]:
            for inside in range(index, end):
                found[inside] = owner if leads[inside] in (owner, UNASSIGNED) else UNASSIGNED
        index = end + 1
    return found


def assigned(
    config: settings.Config, labels: Sequence[settings.Label], segments: Sequence[SpeechSegment]
) -> dict[str, object]:
    """The assignment document ``multi_speaker_still edit`` reads: one speaker per label."""
    named = numbers(config, segments)  # the diarizer's own turns: enrolment is the user's word
    segments = steadied(merged(segments, named))
    index = starts_of(segments)
    near = [nearby(label, segments, index) for label in labels]
    leads = [leading(label, turns, named) for label, turns in zip(labels, near, strict=True)]
    speakers = bridged([speaker_of(label, turns, named)
                        for label, turns in zip(labels, near, strict=True)], leads)  # fmt: skip
    if config.assign_all:
        speakers = filled(labels, speakers, leads)
    ids = [*(person.id for person in config.speakers), UNASSIGNED]
    return {"version": 2, "numbers": {str(key): value for key, value in named.items()},
            "counts": {name: speakers.count(name) for name in ids}, "labels": speakers}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "diarization", "labels", "output"):
        parser.add_argument(name, type=Path)
    arguments = parser.parse_args(argv)
    if arguments.output.exists():
        raise ReplayError(f"{arguments.output} exists already")
    config = settings.load(arguments.config)
    if config.overlaps:
        raise ReplayError("This config sets overlaps: run replay.multi_speaker_overlap assign")
    document = assigned(config, settings.read_labels(arguments.labels),
                        read_diarization(arguments.diarization))  # fmt: skip
    arguments.output.write_text(json.dumps(document, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(document["counts"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
