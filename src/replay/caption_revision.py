"""Bring a delivery's caption plan up to the current caption logic, without any render.

``captionRevision`` in ``<stem>.captions.json`` names the logic that wrote the plan (absent: 0), so
old plans can be found and upgraded in place. Revisions:

1. A page no longer leads with the replaced page's last words. Paging's ``carried`` words kept
   the old text on screen for its reading time, and read as nonsense: "なっちゃったイリアムは" for
   the spoken "イリアムは" (user, 2026-11-08). A one-grapheme page split from its word ("合" then
   "わない配信は" across a cut) joins its neighbour.
2. No grapheme appears during a digital silence of the delivered audio: "ございます" was shown over
   the second of silence after it was said (user, 2026-11-08). The transcribe app's rule that no
   caption is timed into silence, measured on the delivered audio, so no model runs.
3. Page and line breaks fall at natural places: not inside a word or phrase ("22" then "時には",
   "風呂" then "キャン"), nor before words that read with the last ("時間" then "ないよ")
   (user, 2026-11-08). Each stretch of speech is paged anew at the least cost, the transcribe app's
   way, keeping paging's breaks where they read well. Words the dictionary does not know are
   measured on the video's own text: "キャン" nearly always follows "風呂".
4. A line break before a leaning word is the last resort whatever the balance ("長い/んだよ"), and a
   line of a grapheme or two is avoided ("とか/する") (user, 2026-11-08). ``audit`` lists the rest.
5. A page holds one sentence where it can: a sentence end inside a page costs ("いやわかるー" then
   "そう"), a word that opens the next phrase does not end a page ("そんな" then "時間はない"), and
   a closing particle stays with its sentence ("さー" then "スキンケア") (user, 2026-11-08).
6. A page's first grapheme starts with its voice, measured on the delivered audio: one in a silence
   waits for the voice ("風" shown 0.8 s before it was said), and one after a voice no grapheme
   claims moves to that voice's start ("髪" shown 0.2 s after it was said) (user, 2026-11-08).
   ``edit`` applies the same rule and ``audit --voice`` lists what it would move.
7. A noun said twice at once shows once, at its first saying ("髪髪" for "髪") (user, 2026-11-08).

Paging still carries, for its burned path and its readability gate; a plan that is drawn live is
upgraded when it is written (``recording_caption_steps.caption_plan_step``). Burned plans describe
the pixels and multi-speaker plans never carried, so those only get the number.

    python -m replay.caption_revision scan ROOT...
    python -m replay.caption_revision upgrade PLAN... [--correct FROM=TO]... [--glossary FILE]...
        [--dry-run]
    python -m replay.caption_revision upgrade --all ROOT...
    python -m replay.caption_revision audit PLAN... [--glossary FILE]... [--voice]
    python -m replay.caption_revision edit PLAN --speech OLD=NEW...

``upgrade`` touches exactly the plans it is given; only ``--all`` walks a tree. ``--correct`` is an
explicit edit of one video's words, grapheme for grapheme, in its plan and SRT. ``edit`` rewrites a
stretch of speech: ``NEW`` has ``|`` between pages and ``/`` between lines, and its graphemes keep
the times of the ones they match, the rest spaced between them. ``audit --voice`` also reads the
movie for titles with no voice under them. The old files are replaced with no backup
(user, 2026-11-08).
"""

import argparse
import bisect
import difflib
import itertools
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

import regex

from replay import (
    asr_glossary,
    caption_display_hold,
    caption_linguistics,
    caption_plan,
    caption_safe_wrap,
)
from replay.core import ReplayError
from replay.recordings import record

GRAPHEME = regex.compile(r"\X")
# Motion's line advance per font size (``CaptionPlacement.emAdvance``).
EM_ADVANCE = 1.448
# A carried word was spoken within the last pages, not necessarily the very last.
RECENT_CHARACTERS = 40
MOST_SKIPPED_CHARACTERS = 24  # spoken words no title shows, before the reading counts as wrong
WORD_REACH_SECONDS = 2.0  # transcribe app ``SPLIT_WORD_REACH_SECONDS``: no page reads across more
LONGEST_PAGE_SECONDS = 7.0  # transcribe app ``MAX_CUE_SECONDS``
LONGEST_RUN_CHARACTERS = 4000  # well inside ``caption_linguistics.MAX_TEXT_LENGTH``
SHORTEST_WORD_COUNT = 3  # fewer sightings say nothing about a word the dictionary lacks
WORD_SHARE = 0.8  # of a piece's sightings that follow the same piece
FRAGMENT_COUNT = 2  # sightings that show a piece only ever glued to the same morpheme
FRAGMENT_GRAPHEMES = 2  # a single kana is no evidence of a piece the dictionary invented
FRAGMENT_MORPHEMES = 3  # a contraction the dictionary splits spans a few morphemes ("かも|しん")
DEPENDENT_PARTS = frozenset({"助詞", "助動詞"})
GEMINATES = ("っ", "ッ")  # a sokuon belongs to the kana after it
MAX_LINES = 2
THREE_LINES = 3  # a run allowing this many lines may wrap a page twice (two-speaker rows)
# Page cost weights, the transcribe app's (``captions.rs``): only their order matters much. A page
# ends at a clause rather than a particle, at a particle rather than mid-phrase, and it breaks a
# word only when nothing else fits.
CLAUSE_COST = 0.0
CLOSING_COST = 0.3
CONNECTIVE_COST = 0.6
PARTICLE_COST = 1.2
PLAIN_COST = 2.0
HEAVY_PHRASE_COST = 4.0
LEANING_COST = 6.0
WORD_COST = 15.0
KATAKANA_COST = 25.0
INSIDE_COST = 40.0
PAGE_COST = 1.0
WIDTH_PAGE_COST = 1.5
TINY_PAGE_COST = 6.0
SHORT_PAGE_COST = 2.0
FLASH_COST = 30.0
FAST_PAGE_COST = 3.0
FASTEST_PAGE_COST = 20.0
OVERLONG_PAGE_COST = 100.0
SPLIT_LINE_COST = 40.0  # above FLASH_COST: a short page reads better than a word split over lines
FORCED_PAGE_COST = 1000.0
LINE_EMS_PER_COST = 4.0  # full-width characters of imbalance a line break accepts per unit of cost
STRAY_GRAPHEMES = 2
SHORT_PAGE_GRAPHEMES = 4
PAGE_TARGET_SECONDS = 3.0
SHORTEST_PAGE_SECONDS = 5.0 / 6.0
SHORTEST_SPEECH_SECONDS = 0.1
FAST_READING = 12.0  # full-width characters per second
# Onsets are all a plan has: the app's 0.25 s between words, plus about a grapheme's own time.
PHRASE_PAUSE_SECONDS = 0.35
# Paging heard the speech: its breaks at natural places stay (2009 pages became 1612, not 1519).
KEPT_BREAK_CREDIT = 2.0
# A page should hold one sentence: this outweighs a page's own cost, not a flash or a stray page.
SENTENCE_INSIDE_COST = 3.0
SENTENCE_MARGIN = 3  # graphemes from a page's edge within which a sentence end is the page's end
PREDICATE_PARTS = frozenset({"動詞", "形容詞"})
INFLECTING = frozenset({"動詞", "形容詞", "助動詞"})
OPEN_FORMS = ("未然", "連用", "仮定")  # forms an ending still follows
LINE_TIERS = (0.0, 1.0, 2.0)  # a phrase end, one leaving a stray line, any break that fits
OPENING_PARTS = frozenset({"連体詞", "接頭詞"})  # they read with what follows ("そんな|時間")
VOICE_NOISE = "-50dB"  # what counts as no voice for ``audit --voice``, above any BGM-free room
# Kana said twice around a slip ("たいんたい"), but not two beats said on ("ゆるりゆるり").
# A beat cannot start on a small kana or ん ("めちゃくちゃ", "なんやかんや", "ってなって").
KANA_SLIP = regex.compile(
    r"((?:(?![んっゃゅょぁぃぅぇぉ])\p{Hiragana}){2,3})([^っ\P{Hiragana}])\1(?!\2)"
)
# Said twice on purpose, unlike a slip ("場面場面で", "毎日毎日"); 〇〇 stands in for a word.
DOUBLED_ON_PURPOSE = frozenset(
    {"毎日", "毎週", "毎月", "毎年", "毎回", "場面", "一つ", "一人", "〇"}
)
DOUBLED = regex.compile(r"(.)\1+")
REPEATED_BEATS = regex.compile(r"(\p{Hiragana}{2,4})\1")
HAN = regex.compile(r"\p{Han}")
LONG_KANA = regex.compile(r"\p{Hiragana}ー$")
REPAGED_REVISION = 5  # the last revision that repaged: a later one keeps explicit edits' pages
# Below a video's speech loudness: above its breaths (-27 dB under -18.3 LUFS), below its words.
WORD_GAP_BELOW_SPEECH_DB = 8.0
LOUDNESS = re.compile(r"\bI:\s+(-?[\d.]+) LUFS")
SHORTEST_WORD_GAP_SECONDS = 0.04
SHORTEST_VOICE_SECONDS = 0.08
LONGEST_CUE_SHIFT_SECONDS = 1.5  # further, the same words are another saying
CONTEXT = 12  # characters a finding quotes from each side of a page break
SILENCE_NOISE = "-70dB"
SHORTEST_SILENCE_SECONDS = 0.3
SILENCE_EDGE_SECONDS = 0.1  # an onset this near a silence's edge is timing error, not misplaced
# transcribe app ``VOICE_ONSET_REACH_SECONDS``: further, a voice's start belongs to other words.
VOICE_ONSET_REACH_SECONDS = 0.6
FASTEST_GRAPHEMES_PER_SECOND = 20.0  # closing words up further would invent speech
SILENCE_START = re.compile(r"silence_start: (-?[\d.]+)")
SILENCE_END = re.compile(r"silence_end: (-?[\d.]+)")
SRT_CUE = re.compile(r"(\d+)\n(\S+ --> \S+)\n(.*?)(?:\n\n|\n*\Z)", re.S)


@dataclass(frozen=True)
class SpeechRun:
    """One stretch of speech by grapheme, with everything paging needs."""

    titles: list[dict[str, object]]
    marks: list[str]
    frames: list[int]
    source: list[int]  # each grapheme's index in ``titles``
    costs: list[float]  # how badly a break reads before each grapheme
    widths: list[float]  # total width before each grapheme
    starts: frozenset[int]  # graphemes that open a title
    size: float
    width: float
    rate: int
    lines: int = MAX_LINES  # the most lines a page may wrap into


def revision(plan: dict[str, object]) -> int:
    return caption_plan.integer(plan.get(caption_plan.REVISION_KEY, 0), caption_plan.REVISION_KEY)


def graphemes(text: str) -> list[str]:
    return GRAPHEME.findall(text)


def unspaced(text: str) -> str:
    return "".join(text.split())


def spoken_end(rest: str, spoken: str, position: int) -> int | None:
    """Where ``rest`` ends in ``spoken`` when it comes next, or None. A title growing through
    several caption chains has each earlier chain's words there too: ``rest`` may follow them.
    A title may also show once what ``spoken`` holds twice ("あ、席?" for "あ、あ、席?")."""
    if spoken.startswith(rest, position):
        return position + len(rest)
    for skip in range(1, len(rest)):
        if not spoken.startswith(rest[:skip], position):
            return None
        end = spoken_end(rest, spoken, position + skip)
        if end is not None:
            return end
        for size in range(1, skip + 1):
            if spoken.startswith(rest[skip - size : skip], position + skip):
                end = spoken_end(rest[skip:], spoken, position + skip + size)
                if end is not None:
                    return end
    return None


def undoubled(text: str) -> str:
    """``text`` with a character said again at once said once: a title may show once what the words
    hold twice, and so carry it ("ふふふっ令和" for "ふふふっ令令和")."""
    return DOUBLED.sub(r"\1", text)


def carried_options(
    title: dict[str, object], spoken: str, position: int
) -> Iterator[tuple[int, int]]:
    """Each way to read ``title`` at ``position`` in ``spoken``: how many leading graphemes, line
    breaks included, were spoken just before it rather than here, and where the rest ends.

    ``spoken`` holds the words alone (the SRT, or paging's chains): looks alike cannot tell a
    carried word from a real repeat ("あ", "あもしかして").
    """
    shown = graphemes(str(title["text"]))
    recent = spoken[max(position - RECENT_CHARACTERS, 0) : position]
    words = ""
    for index in range(len(shown)):
        rest = unspaced("".join(shown[index:]))
        carried = words in recent or undoubled(words) in undoubled(recent)
        end = spoken_end(rest, spoken, position) if rest and carried else None
        if end is not None:
            yield index, end
        words += unspaced(shown[index])


def without_carried(
    title: dict[str, object], count: int, style: dict[str, object]
) -> dict[str, object]:
    """``title`` without its first ``count`` graphemes, its last line staying where it was."""
    shown = graphemes(str(title["text"]))
    kept = count
    while kept < len(shown) and not shown[kept].strip():
        kept += 1
    text = "".join(shown[kept:])
    lines = str(title["text"]).count("\n") - text.count("\n")
    size = float(str(record(title.get("style", style))["fontSize"]))
    return {
        **title,
        "text": text,
        "graphemeFrames": caption_plan.rows_of(title["graphemeFrames"])[kept:],
        "y": float(str(title["y"])) - lines * EM_ADVANCE * size,
    }


def carried_counts(titles: Sequence[dict[str, object]], spoken: str) -> list[int]:
    """Each title's carried graphemes, over the one reading that ends with the spoken words: a
    title like "なくないない" alone reads several ways. Paging can drop a repeat the words hold
    ("ほっ" said four times, shown three), so a title may lie a few spoken characters further on."""
    layers: list[dict[int, tuple[int, int]]] = []
    positions = [0]
    for title in titles:
        layer: dict[int, tuple[int, int]] = {}
        for skipped in range(MOST_SKIPPED_CHARACTERS + 1):
            for position in positions:
                for count, end in carried_options(title, spoken, position + skipped):
                    layer.setdefault(end, (position, count))
            if layer:
                break
        if not layer:
            raise ReplayError(f"{title['text']!r} is not the next spoken words")
        layers.append(layer)
        positions = list(layer)
    ends = (
        [end for end in layers[-1] if len(spoken) - end <= MOST_SKIPPED_CHARACTERS]
        if layers
        else []
    )
    if layers and not ends:
        raise ReplayError(f"The captions do not end with the {len(spoken)} spoken characters")
    counts: list[int] = []
    position = max(ends, default=0)
    for layer in reversed(layers):
        position, count = layer[position]
        counts.append(count)
    return counts[::-1]


def strip_carried(
    titles: list[dict[str, object]], spoken: str, style: dict[str, object]
) -> list[dict[str, object]]:
    """Every title without the words it carries from the titles before it."""
    counts = carried_counts(titles, spoken)
    return [
        without_carried(title, count, style) if count else title
        for title, count in zip(titles, counts, strict=True)
    ]


def splits_word(left: str, right: str) -> bool:
    """Whether a one-grapheme side of this boundary is a piece of a word across it."""
    first, second = unspaced(left), unspaced(right)
    if not first or not second or min(len(graphemes(first)), len(graphemes(second))) > 1:
        return False
    # "ハ" then "ハチ" is one page revealing more words, not two pieces.
    if second.startswith(first):
        return False
    return len(first) not in caption_linguistics.boundaries(first + second)[1]


def joins(left: str, right: str, gap: int, rate: int) -> bool:
    """Whether a page and the next one, ``gap`` frames later, are one word split between them."""
    return (
        "\n" not in left and gap < caption_display_hold.LINGER * rate and splits_word(left, right)
    )


def join_split_words(
    titles: list[dict[str, object]], rate: int
) -> tuple[list[dict[str, object]], list[tuple[str, str]]]:
    """The titles with split one-grapheme pieces joined when the line still fits (the plan's own
    longest line is the bound), and the joined pairs' texts."""
    longest = max(
        (len(graphemes(line)) for title in titles for line in str(title["text"]).split("\n")),
        default=0,
    )
    joined: list[dict[str, object]] = []
    pairs: list[tuple[str, str]] = []
    for title in titles:
        previous = joined[-1] if joined else None
        if previous is not None:
            left, right = str(previous["text"]), str(title["text"])
            first_line = (left + right).split("\n")[0]
            gap = int(str(title["startFrame"])) - int(str(previous["endFrame"]))
            if len(graphemes(first_line)) <= longest and joins(left, right, gap, rate):
                joined[-1] = {
                    **title,
                    "text": left + right,
                    "startFrame": previous["startFrame"],
                    "graphemeFrames": [
                        *caption_plan.rows_of(previous["graphemeFrames"]),
                        *caption_plan.rows_of(title["graphemeFrames"]),
                    ],
                }
                pairs.append((left, right))
                continue
        joined.append(title)
    return joined, pairs


def silent_spans(
    ffmpeg: str,
    movie: Path,
    noise: str = SILENCE_NOISE,
    shortest: float = SHORTEST_SILENCE_SECONDS,
) -> list[tuple[float, float]]:
    """The movie's silences in seconds, in order; digital ones unless ``noise`` says otherwise."""
    filter_text = f"silencedetect=noise={noise}:d={shortest}"
    command = [ffmpeg, "-nostdin", "-hide_banner", "-i", str(movie), "-vn", "-af", filter_text]
    log = subprocess.run(
        [*command, "-f", "null", "-"], capture_output=True, text=True, check=True
    ).stderr
    starts = SILENCE_START.findall(log)
    ends = SILENCE_END.findall(log)
    return [(float(start), float(end)) for start, end in zip(starts, ends, strict=False)]


def phrase_end(text: str, index: int) -> bool:
    """Whether a phrase ends after grapheme ``index``: its characters are said together."""
    said = len(unspaced("".join(graphemes(text)[: index + 1])))
    return said in caption_linguistics.boundaries(unspaced(text))[0]


def within_voice(
    title: dict[str, object], silences: Sequence[tuple[float, float]], rate: int
) -> dict[str, object]:
    """``title`` with no onset inside a silence: words running into one close up before it, and a
    title starting in one waits for the voice when that is near."""
    frames = [int(str(frame)) for frame in caption_plan.rows_of(title["graphemeFrames"])]
    begin, end = int(str(title["startFrame"])), int(str(title["endFrame"]))
    edge, reach = round(SILENCE_EDGE_SECONDS * rate), round(VOICE_ONSET_REACH_SECONDS * rate)
    text, burst = str(title["text"]), 0
    for start, stop in silences:
        quiet, voice = math.ceil(start * rate), math.floor(stop * rate)
        if voice <= begin or quiet >= end:
            continue
        held = [index for index, frame in enumerate(frames) if quiet + edge < frame < voice - edge]
        if held and held[0] > burst and frames[burst] < quiet:
            closing = held[-1]
            # The rest of a phrase timed just after the silence was said before it ("ござ|います").
            while (
                closing + 1 < len(frames)
                and frames[closing + 1] < voice + edge
                and not phrase_end(text, closing)
            ):
                closing += 1
            origin = frames[burst]
            if (quiet - origin) * FASTEST_GRAPHEMES_PER_SECOND >= (closing - burst) * rate:
                scale = (quiet - origin) / (frames[closing] - origin)
                frames[burst : closing + 1] = [
                    origin + round((frame - origin) * scale)
                    for frame in frames[burst : closing + 1]
                ]
        elif held and voice - frames[held[0]] <= reach and voice < end:
            frames = [voice if index >= held[0] and frame < voice else frame
                      for index, frame in enumerate(frames)]  # fmt: skip
        burst = bisect.bisect_left(frames, voice)
    return {**title, "graphemeFrames": frames}


@dataclass(frozen=True)
class VoiceMap:
    """The delivered audio's silences, in seconds: ``quiet`` holds no voice at all, and ``gaps`` are
    the short drops between one voice and the next."""

    quiet: Sequence[tuple[float, float]] = ()
    gaps: Sequence[tuple[float, float]] = ()


def speech_loudness(ffmpeg: str, movie: Path) -> float:
    """The movie's gated loudness in LUFS, which only speech reaches in a delivery without BGM."""
    command = [ffmpeg, "-nostdin", "-hide_banner", "-i", str(movie), "-vn", "-af", "ebur128"]
    log = subprocess.run(
        [*command, "-f", "null", "-"], capture_output=True, text=True, check=True
    ).stderr
    found = LOUDNESS.findall(log)
    if not found:
        raise ReplayError(f"{movie}: ffmpeg reported no loudness")
    return float(found[-1])


def voice_map(ffmpeg: str, movie: Path) -> VoiceMap:
    # shortcut: a movie keeping its BGM hides the silences and its sounds pass for voice, so nothing
    # is measured; pass the voice-only audio (``caption_plan_step``'s) if such a plan needs it.
    if movie.with_suffix(".bgm.json").is_file():
        return VoiceMap()
    noise = f"{speech_loudness(ffmpeg, movie) - WORD_GAP_BELOW_SPEECH_DB:.1f}dB"
    return VoiceMap(
        silent_spans(ffmpeg, movie, VOICE_NOISE),
        silent_spans(ffmpeg, movie, noise, SHORTEST_WORD_GAP_SECONDS),
    )


def voice_after_silence(
    frames: Sequence[int], quiet: Sequence[tuple[float, float]], rate: int
) -> int | None:
    """Where the voice starts when a page's first onset lies in a silence and it is the voice of
    this grapheme: nearby, or the next grapheme comes after it, so no other words lie between."""
    first = frames[0] / rate
    for start, stop in quiet:
        if start <= first < stop - SILENCE_EDGE_SECONDS:
            voice = math.floor(stop * rate)
            later = next((frame for frame in frames if frame > frames[0]), None)
            if stop - first <= VOICE_ONSET_REACH_SECONDS or (later is not None and later >= voice):
                return voice
    return None


def unclaimed_voice(
    first: int, earlier: int | None, gaps: Sequence[tuple[float, float]], rate: int
) -> int | None:
    """The start of a voice just before a page's first onset that starts after the last page's last
    onset: no other grapheme claims it, so it is this one's."""
    at = first / rate
    after = -math.inf if earlier is None else earlier / rate + SILENCE_EDGE_SECONDS
    index = bisect.bisect_left([stop for _, stop in gaps], at) - 1
    while index >= 0:
        voice, close = gaps[index][1], gaps[index + 1][0] if index + 1 < len(gaps) else math.inf
        if at - voice > VOICE_ONSET_REACH_SECONDS or voice < after:
            return None
        if close - voice >= SHORTEST_VOICE_SECONDS:
            near = close >= at - SILENCE_EDGE_SECONDS and voice < at - SILENCE_EDGE_SECONDS
            return math.ceil(voice * rate) if near else None
        index -= 1
    return None


def onset_frames(title: dict[str, object]) -> list[int]:
    return [int(str(frame)) for frame in caption_plan.rows_of(title["graphemeFrames"])]


def plan_on_onsets(plan: dict[str, object], onsets: Path) -> dict[str, object]:
    """``plan`` with its graphemes on the measured onsets in ``onsets``."""
    document = record(json.loads(onsets.read_text(encoding="utf-8")))
    tokens = document.get("tokens")
    if not isinstance(tokens, list) or not tokens:
        raise ReplayError(f"{onsets} has no speech tokens")
    rate = caption_plan.integer(plan["rate"], "rate")
    frames = caption_plan.integer(plan["frames"], "frames")
    titles = timed_to_onsets(
        caption_plan.rows(plan["titles"], "titles"),
        [record(token) for token in tokens],
        rate=rate,
        frames=frames,
    )
    return caption_plan.validate({**plan, "titles": titles})


def timed_to_onsets(
    titles: Sequence[dict[str, object]],
    tokens: Sequence[Mapping[str, object]],
    *,
    rate: int,
    frames: int,
) -> list[dict[str, object]]:
    """Each grapheme on the measured onset of the same character.

    Paging keeps a token's start for every character in it, so a caption appears before or after
    the voice. A character the onsets do not contain keeps its frame. A title never overlaps the
    next, and no grapheme leaves its title.
    """
    shown = [dict(title) for title in titles]
    placed = _onset_places(shown, tokens, rate, LONGEST_CUE_SHIFT_SECONDS)
    for index, title in enumerate(shown):
        own = onset_frames(title)
        moved = [placed.get((index, slot), frame) for slot, frame in enumerate(own)]
        title["graphemeFrames"] = _filled(graphemes(str(title["text"])), moved)
    return _fitted(shown, frames, rate)


def _onset_places(
    titles: Sequence[dict[str, object]],
    tokens: Sequence[Mapping[str, object]],
    rate: int,
    reach: float,
) -> dict[tuple[int, int], int]:
    slots: list[tuple[int, int, str, int]] = []
    for index, title in enumerate(titles):
        frames = onset_frames(title)
        for slot, mark in enumerate(graphemes(str(title["text"]))):
            if mark != "\n":
                slots.append((index, slot, mark, frames[slot]))
    heard = [str(record(token)["text"]) for token in tokens]
    times = [float(str(record(token)["start"])) for token in tokens]
    places: dict[tuple[int, int], int] = {}
    limit = round(reach * rate)
    matcher = difflib.SequenceMatcher(
        None, [mark for _, _, mark, _ in slots], heard, autojunk=False
    )
    for tag, left, right, low, _high in matcher.get_opcodes():
        if tag != "equal":
            continue
        # The alignment itself is the evidence: a run of two or more characters matched in order
        # cannot be a different saying, so its onsets win however far the paging clock was off.
        # A single matched character keeps the reach guard, which is what rejects a stray one.
        trusted = right - left >= 2
        for step in range(right - left):
            index, slot, _, frame = slots[left + step]
            onset = round(times[low + step] * rate)
            if trusted or abs(onset - frame) <= limit:
                places[(index, slot)] = onset
    return places


def _filled(marks: Sequence[str], frames: list[int]) -> list[int]:
    """A line break takes the next character's onset, else the previous one."""
    filled = list(frames)
    for slot, mark in enumerate(marks):
        if mark != "\n":
            continue
        following = next((frame for frame in filled[slot + 1 :] if frame >= 0), None)
        previous = next((frame for frame in reversed(filled[:slot]) if frame >= 0), None)
        filled[slot] = following if following is not None else (previous or 0)
    return filled


def _fitted(titles: list[dict[str, object]], frames: int, rate: int) -> list[dict[str, object]]:
    """Titles in order, each grapheme inside its title, none overlapping the next.

    The last grapheme leaves the reveal tail fully visible, as the parts' reveals do: an onset on
    the page's last frame shows the whole text for a single frame. A tail that does not fit before
    the next page's first onset ends this page later, in the silence, instead of pulling the reveal
    earlier: no character is shown before the onset measured for it.
    """
    tail = math.ceil(caption_display_hold.REVEAL_TAIL * rate)
    following = [min(onset_frames(title)) for title in titles[1:]] + [frames]
    previous_end = 0
    for index, title in enumerate(titles):
        own = onset_frames(title)
        measured = min(own)
        if measured < previous_end:
            previous_end = _close_previous(titles, title, measured)
        start = min(max(measured, previous_end), frames - 2)
        shifted = [max(frame, start) for frame in own]
        monotonic: list[int] = []
        for frame in shifted:
            monotonic.append(frame if not monotonic else max(frame, monotonic[-1]))
        end = min(max(int(str(title["endFrame"])), monotonic[-1] + 1, start + 1), frames)
        if following[index] > monotonic[-1] + 1:  # the tail fits in the silence, not in the reveal
            end = max(end, min(monotonic[-1] + tail + 1, following[index], frames))
        title["graphemeFrames"] = [
            min(max(frame, onset), end - 1)
            for frame, onset in zip(
                caption_display_hold.reveal_tail(monotonic, start, end, rate),
                monotonic,
                strict=True,
            )
        ]
        title["startFrame"] = start
        title["endFrame"] = end
        previous_end = end
    for index in range(1, len(titles)):
        previous, title = titles[index - 1], titles[index]
        start = int(str(title["startFrame"]))
        if start >= int(str(previous["endFrame"])):
            continue
        # Two pages cross: the page that has not started yet waits. A grapheme is never moved
        # before the onset measured for it (11/2: the old clamp here and in ``_close_previous``
        # put 1,645 of 3,987 graphemes more than 2 frames early, 43 more than 15, one 1.97 s).
        start = max(int(str(previous["endFrame"])), onset_frames(previous)[-1] + 1)
        end = max(int(str(title["endFrame"])), start + 1)
        previous["endFrame"] = start
        title["startFrame"] = start
        title["endFrame"] = min(end, frames)
        title["graphemeFrames"] = [
            min(max(frame, start), int(str(title["endFrame"])) - 1) for frame in onset_frames(title)
        ]
    return titles


def _close_previous(titles: Sequence[dict[str, object]], title: dict[str, object], at: int) -> int:
    """End the page before ``title`` at ``at`` and return that end.

    The end moves to the page's own last onset, never the onsets to the end: a page keeps the
    measured clock of its words, and the page that follows waits for it.
    """
    index = titles.index(title)
    if index == 0 or at <= int(str(titles[index - 1]["startFrame"])):
        return at
    previous = titles[index - 1]
    end = max(at, onset_frames(previous)[-1] + 1)
    previous["endFrame"] = end
    return end


def voice_aligned(
    titles: Sequence[dict[str, object]], voice: VoiceMap, rate: int
) -> list[dict[str, object]]:
    """``titles`` with each page's first grapheme at the start of its voice."""
    result: list[dict[str, object]] = []
    for title in titles:
        frames = onset_frames(title)
        previous = result[-1] if result else None
        earlier = onset_frames(previous)[-1] if previous else None
        begin, end = int(str(title["startFrame"])), int(str(title["endFrame"]))
        waits = voice_after_silence(frames, voice.quiet, rate)
        if waits is not None and waits < end:
            frames = [max(frame, waits) for frame in frames]
            begin = max(begin, waits) if begin == onset_frames(title)[0] else begin
        else:
            moved = unclaimed_voice(frames[0], earlier, voice.gaps, rate)
            if moved is not None:
                frames[0], begin = moved, min(begin, moved)
                if previous is not None and int(str(previous["endFrame"])) > begin:
                    result[-1] = {**previous, "endFrame": begin}
        result.append({**title, "startFrame": begin, "graphemeFrames": frames})
    return result


def voice_findings(plan: dict[str, object], voice: VoiceMap) -> list[tuple[int, str, str]]:
    """Pages whose first grapheme is off its voice: what ``voice_aligned`` would move."""
    rate = caption_plan.integer(plan["rate"], "rate")
    titles = caption_plan.rows(plan["titles"], "titles")
    found: list[tuple[int, str, str]] = []
    for old, new in zip(titles, voice_aligned(titles, voice, rate), strict=True):
        was, now = onset_frames(old)[0], onset_frames(new)[0]
        if was != now:
            kind = "before voice" if now > was else "after voice"
            found.append((was, kind, f"{(now - was) / rate:+.2f}s {unspaced(str(old['text']))}"))
    return found


def page_onsets(title: dict[str, object]) -> list[tuple[str, int]]:
    """The title's graphemes and onsets, without its line breaks."""
    shown = graphemes(str(title["text"]))
    frames = [int(str(frame)) for frame in caption_plan.rows_of(title["graphemeFrames"])]
    return [(mark, frame) for mark, frame in zip(shown, frames, strict=True) if mark != "\n"]


def feature_part(features: Sequence[str], index: int) -> str:
    return features[index] if index < len(features) else ""


def leans(features: Sequence[str]) -> bool:
    """Whether a morpheme reads with the one before it ("入っ|てる", "そういう|の")."""
    return features[0] in DEPENDENT_PARTS or feature_part(features, 1) in {"非自立", "接尾"}


def phrase_cost(previous: Sequence[str], item: Sequence[str]) -> float:
    """How badly a break reads between two phrases (transcribe app ``break_class``)."""
    before, kind = feature_part(previous, 0), feature_part(previous, 1)
    opening = feature_part(item, 0)
    if before == "記号":
        return CLAUSE_COST
    if kind == "接続助詞":  # before an opening word too: "来てくれて|ありがとう" is one sentence
        return CONNECTIVE_COST
    if opening in {"感動詞", "接続詞", "フィラー"} or kind == "終助詞":
        return CLOSING_COST
    if (
        before in {"動詞", "形容詞", "助動詞"}
        and feature_part(previous, 5) == "基本形"
        and opening != "名詞"
    ):
        return CLOSING_COST
    # A formal noun reads with what follows ("の|かな", which the dictionary takes for a verb).
    if before in OPENING_PARTS or (before == "名詞" and kind == "非自立"):
        return LEANING_COST
    if kind in {"格助詞", "係助詞"} and opening in {"動詞", "形容詞"}:
        return HEAVY_PHRASE_COST
    if before == "助詞":
        return PARTICLE_COST
    if before == "名詞" and opening == "名詞" and feature_part(item, 1) != "代名詞":
        return HEAVY_PHRASE_COST
    return PLAIN_COST


def reads_as_one(tail: str, head: str, words: str) -> bool:
    """Whether ``words``, the video's own text, nearly always has ``tail`` before ``head``: a word
    the dictionary does not know ("風呂キャン")."""
    together = words.count(tail + head)
    return together >= SHORTEST_WORD_COUNT and together >= WORD_SHARE * words.count(head)


def is_fragment(tail: str, head: str, words: str) -> bool:
    """Whether ``words`` has ``tail`` only ever followed by ``head``: a piece the dictionary cut
    out of a contraction or compound it does not know ("かもしん|ない": the video says
    "かもしんない" and never "かもしん"). A piece of two graphemes or more that the video never
    uses on its own is not a word of its own, however common ``head`` is — which is what
    ``reads_as_one`` cannot see, since it measures from the head."""
    if len(graphemes(tail)) < FRAGMENT_GRAPHEMES:
        return False
    together = words.count(tail + head)
    return together >= FRAGMENT_COUNT and together >= WORD_SHARE * words.count(tail)


def morpheme_cost(
    tail: tuple[str, list[str]], item: tuple[str, list[str]], *, phrase: bool, words: str
) -> float:
    """How badly a break reads before the morpheme ``item``, after the morpheme ``tail``."""
    # Dictionary pieces of a name or loanword read as anything ("カシス|ミルク", "クリ|エイ|ター").
    if caption_linguistics.KATAKANA_PAIR.fullmatch(tail[0][-1] + item[0][0]):
        return KATAKANA_COST
    # A leaning word follows anything often ("ます|ようこそ"): only content words measure as one.
    # A predicate the dictionary knows starts its own phrase however often the same word comes
    # before it ("いっぱい|食べ" said three times is no unknown word).
    predicate = item[1][0] in PREDICATE_PARTS and feature_part(item[1], 1) == "自立"
    measured = not leans(tail[1]) and not predicate and reads_as_one(tail[0], item[0], words)
    if measured or not (phrase or leans(item[1])):
        return WORD_COST
    # An inflected word's ending is the same word ("くれ|てる", "ござい|ます", "お待た|せ").
    if (
        leans(item[1])
        and tail[1][0] in INFLECTING
        and feature_part(tail[1], 5).startswith(OPEN_FORMS)
    ):
        return WORD_COST
    if not phrase or leans(item[1]) or tail[0].endswith(GEMINATES):
        return LEANING_COST
    # A one-grapheme noun before a noun is the compound's head ("黒|胡椒", "生|ハム"), not a phrase.
    if tail[1][0] == item[1][0] == "名詞" and len(graphemes(tail[0])) == 1:
        return LEANING_COST
    return phrase_cost(tail[1], item[1])


def break_costs(marks: Sequence[str], words: str, terms: Sequence[str] = ()) -> list[float]:
    """How badly a break reads before each of ``marks``: between phrases, before a word leaning on
    the last, inside a word the video measures or the glossary's ``terms`` name, or inside a
    morpheme. A space ends a segment."""
    shown = [index for index, mark in enumerate(marks) if mark.strip()]
    offsets = dict(zip(accumulate((len(marks[i]) for i in shown), initial=0), shown, strict=False))
    flat = "".join(marks[index] for index in shown)
    costs = [INSIDE_COST] * (len(marks) + 1)
    phrases = set(caption_linguistics.boundaries(flat)[0])
    tokens = [
        (item.surface(), item.feature().split(","))
        for item in caption_linguistics._tokenizer().tokenize(flat)
    ]
    position = 0
    for index, item in enumerate(tokens):
        if index and position in offsets:
            previous = tokens[index - 1]
            cost = morpheme_cost(previous, item, phrase=position in phrases, words=words)
            # A contraction the dictionary splits leaves a content morpheme that the video never
            # says apart from the content morpheme after it ("かも|しん|ない"): one word.
            for back in range(2, FRAGMENT_MORPHEMES + 1):
                piece = tokens[index - back : index]
                if index < back or item[1][0] in DEPENDENT_PARTS:
                    break
                if piece[-1][1][0] not in DEPENDENT_PARTS and is_fragment(
                    "".join(token[0] for token in piece), item[0], words
                ):
                    cost = max(cost, WORD_COST)
            costs[offsets[position]] = cost
            # A drawn-out kana ends what is said ("わかるー", "さー"); the dictionary lacks it.
            if (
                previous[0] == "ー"
                and LONG_KANA.search(flat[:position])
                and item[1][0] not in DEPENDENT_PARTS
            ):
                costs[offsets[position]] = CLOSING_COST
        position += len(item[0])
    for term in terms:
        for match in re.finditer(re.escape(term), flat):
            for inner in range(match.start() + 1, match.end()):
                if inner in offsets:
                    costs[offsets[inner]] = max(costs[offsets[inner]], WORD_COST)
    for index, mark in enumerate(marks):
        following = marks[index + 1] if index + 1 < len(marks) else ""
        if not mark.strip() and following not in caption_linguistics.PROHIBITED_LINE_START:
            costs[index] = costs[index + 1] = CLAUSE_COST
        if (
            mark in caption_linguistics.PROHIBITED_LINE_START
            or following in caption_linguistics.PROHIBITED_LINE_START
            and not mark.strip()
        ):
            costs[index] = INSIDE_COST
    return costs


def speech_runs(
    titles: Sequence[dict[str, object]], rate: int
) -> Iterator[list[dict[str, object]]]:
    """The titles in stretches of speech: a longer pause, or another style, is never read across."""
    run: list[dict[str, object]] = []
    for title in titles:
        if run and (
            page_onsets(title)[0][1] - page_onsets(run[-1])[-1][1] > WORD_REACH_SECONDS * rate
            or title.get("style") != run[-1].get("style")
            or sum(len(str(item["text"])) for item in run) > LONGEST_RUN_CHARACTERS
        ):
            yield run
            run = []
        run.append(title)
    if run:
        yield run


def speech_run(
    titles: list[dict[str, object]],
    words: str,
    terms: Sequence[str],
    *,
    size: float,
    width: float,
    rate: int,
    lines: int = MAX_LINES,
) -> SpeechRun:
    """``titles`` as one sequence of graphemes, ready to page into at most ``lines`` lines."""
    onsets = [
        (mark, frame, at) for at, title in enumerate(titles) for mark, frame in page_onsets(title)
    ]
    marks = [mark for mark, _, _ in onsets]
    source = [at for _, _, at in onsets]
    return SpeechRun(
        titles=titles,
        marks=marks,
        frames=[frame for _, frame, _ in onsets],
        source=source,
        costs=break_costs(marks, words, terms),
        widths=list(
            accumulate((caption_safe_wrap.measure_em(mark, size)[0] for mark in marks), initial=0.0)
        ),
        starts=frozenset(at for at in range(len(marks)) if at == 0 or source[at] != source[at - 1]),
        size=size,
        width=width,
        rate=rate,
        lines=lines,
    )


def inked(run: SpeechRun, start: int, end: int) -> tuple[int, int]:
    """``start`` and ``end`` without the spaces at their edges."""
    while start < end and not run.marks[start].strip():
        start += 1
    while end > start and not run.marks[end - 1].strip():
        end -= 1
    return start, end


def wrap_point(run: SpeechRun, start: int, end: int) -> int | None:
    """Where a page wraps: 0 when one line fits, else the most even break weighing how badly it
    reads (transcribe app ``balanced_split``), or None when two lines cannot hold it."""
    if run.widths[end] - run.widths[start] <= run.width:
        return 0
    if run.widths[end] - run.widths[start] > MAX_LINES * run.width + run.size:
        return None
    best, chosen = (math.inf, math.inf), None
    for point in range(start + 1, end):
        score = two_line_score(run, start, point, end)
        if score is not None and score < best:
            best, chosen = score, point
    return chosen


def two_line_score(run: SpeechRun, start: int, point: int, end: int) -> tuple[float, float] | None:
    """How a wrap before ``point`` reads (line tier, then imbalance and how badly the break reads),
    or None when a line is too wide."""
    first, stop = inked(run, start, point)
    second, last = inked(run, point, end)
    left, right = run.widths[stop] - run.widths[first], run.widths[last] - run.widths[second]
    if max(left, right) > run.width:
        return None
    return (
        line_tier(run, point, (stop - first, last - second)),
        abs(left - right) / run.size + run.costs[point] * LINE_EMS_PER_COST,
    )


def wrap_points(run: SpeechRun, start: int, end: int) -> tuple[int, ...] | None:
    """Where a page wraps: () when one line fits, two lines as ``wrap_point`` wraps them, else,
    when the run allows three, the break pair weighing worst line tier, then imbalance and how
    badly the breaks read; None when no allowed lines hold it. Two lines that must break inside a
    word ("かしす/みるく") give way to three that read better."""
    two = wrap_point(run, start, end)
    if two == 0:
        return ()
    if run.lines < THREE_LINES or run.widths[end] - run.widths[start] > (
        run.lines * run.width + run.size
    ):
        return None if two is None else (two,)
    scored = None if two is None else two_line_score(run, start, two, end)
    three = (
        None if scored is not None and scored[0] < LINE_TIERS[-1] else three_lines(run, start, end)
    )
    if two is not None and (three is None or scored is None or three[0] >= scored):
        return (two,)
    return None if three is None else three[1]


def three_lines(
    run: SpeechRun, start: int, end: int
) -> tuple[tuple[float, float], tuple[int, int]] | None:
    """The best pair of breaks wrapping graphemes ``start`` to ``end`` into three lines, with how
    it reads (worst line tier, then imbalance and how badly the breaks read)."""
    best, chosen = (math.inf, math.inf), None
    for first_break in range(start + 1, end - 1):
        for second_break in range(first_break + 1, end):
            spans = [
                inked(run, *edge)
                for edge in ((start, first_break), (first_break, second_break), (second_break, end))
            ]
            wide = [run.widths[stop] - run.widths[begin] for begin, stop in spans]
            if max(wide) > run.width or min(stop - begin for begin, stop in spans) == 0:
                continue
            counts = [stop - begin for begin, stop in spans]
            score = (
                max(
                    line_tier(run, first_break, (counts[0], counts[1])),
                    line_tier(run, second_break, (counts[1], counts[2])),
                ),
                (max(wide) - min(wide)) / run.size
                + (run.costs[first_break] + run.costs[second_break]) * LINE_EMS_PER_COST,
            )
            if score < best:
                best, chosen = score, (first_break, second_break)
    return None if chosen is None else (best, chosen)


def line_tier(run: SpeechRun, point: int, counts: tuple[int, int]) -> float:
    """How far a line break is from the best kind, whatever the balance: a phrase end with no stray
    line, then a phrase end, then anything that fits ("長い/んだよ" only when nothing else does)."""
    if run.costs[point] >= LEANING_COST:
        return LINE_TIERS[2]
    return LINE_TIERS[1] if min(counts) <= STRAY_GRAPHEMES else LINE_TIERS[0]


def page_cost(run: SpeechRun, span: tuple[int, int]) -> float:
    """How badly a page reads; a page shows graphemes ``start`` to ``end``. Fewer, readable pages
    win (transcribe app ``page_cost``)."""
    start, end = inked(run, *span)
    if start == end:
        return 0.0
    points = wrap_points(run, start, end)
    wide = run.widths[end] - run.widths[start]
    if points is None:
        return FORCED_PAGE_COST + wide / run.size
    count = sum(1 for mark in run.marks[start:end] if mark.strip())
    seconds = (run.frames[end - 1] - run.frames[start]) / run.rate
    closes = (
        run.frames[span[1]] if span[1] < len(run.marks) else int(str(run.titles[-1]["endFrame"]))
    )
    speed = wide / run.size / max(seconds, SHORTEST_SPEECH_SECONDS)
    return (
        PAGE_COST
        + (seconds / PAGE_TARGET_SECONDS) ** 2
        + WIDTH_PAGE_COST * (wide / run.width) ** 2
        + (TINY_PAGE_COST if count <= STRAY_GRAPHEMES else 0.0)
        + (SHORT_PAGE_COST if STRAY_GRAPHEMES < count <= SHORT_PAGE_GRAPHEMES else 0.0)
        + (FLASH_COST if (closes - run.frames[start]) / run.rate < SHORTEST_PAGE_SECONDS else 0.0)
        + min(max(speed / FAST_READING - 1.0, 0.0) * FAST_PAGE_COST, FASTEST_PAGE_COST)
        + (OVERLONG_PAGE_COST if seconds > LONGEST_PAGE_SECONDS else 0.0)
        + sum(
            max(run.costs[point], SPLIT_LINE_COST)
            if run.costs[point] >= WORD_COST
            else run.costs[point]
            for point in points
            if run.costs[point] >= LEANING_COST
        )
        + (TINY_PAGE_COST if stray_lines(run, (start, end), points) else 0.0)
        + SENTENCE_INSIDE_COST * sentence_ends_inside(run, start, end)
    )


def ends_sentence(run: SpeechRun, point: int) -> bool:
    """Whether a sentence ends before grapheme ``point``, by its words: a pause also falls inside
    one ("おすすめワールド" then "紹介動画")."""
    return run.costs[point] <= CLOSING_COST


def sentence_ends_inside(run: SpeechRun, start: int, end: int) -> int:
    """Sentence ends inside a page, not counting those just by its edges."""
    return sum(
        ends_sentence(run, point)
        for point in range(start + SENTENCE_MARGIN, end - SENTENCE_MARGIN + 1)
    )


def stray_lines(run: SpeechRun, span: tuple[int, int], points: Sequence[int]) -> bool:
    """Whether a wrapped page has a line of a grapheme or two."""
    edges = [span[0], *points, span[1]]
    lines = [inked(run, begin, stop) for begin, stop in itertools.pairwise(edges)]
    return bool(points) and min(stop - begin for begin, stop in lines) <= STRAY_GRAPHEMES


def break_cost(run: SpeechRun, point: int) -> float:
    """What ending a page before grapheme ``point`` costs; infinite if a grapheme would never show.
    A pause makes a phrase end natural, and a natural break paging already chose stays."""
    if point >= len(run.marks):
        return 0.0
    if point not in run.starts and run.frames[point] <= run.frames[point - 1]:
        return math.inf
    cost = run.costs[point]
    if cost < HEAVY_PHRASE_COST and run.frames[point] - run.frames[point - 1] >= (
        PHRASE_PAUSE_SECONDS * run.rate
    ):
        cost = CLAUSE_COST
    return cost - KEPT_BREAK_CREDIT if point in run.starts and cost < LEANING_COST else cost


def page_spans(run: SpeechRun) -> list[tuple[int, int]]:
    """The cheapest pages over the whole run, each (first grapheme, end)."""
    count = len(run.marks)
    best = [0.0, *[math.inf] * count]
    origin = [0] * (count + 1)
    for end in range(1, count + 1):
        stop = break_cost(run, end)
        if stop == math.inf:
            continue
        for start in range(end - 1, -1, -1):
            too_wide = run.widths[end] - run.widths[start] > run.lines * run.width + run.size
            if too_wide and best[end] < math.inf:
                break
            if best[start] == math.inf:
                continue
            cost = best[start] + page_cost(run, (start, end)) + stop
            if cost < best[end]:
                best[end], origin[end] = cost, start
    spans: list[tuple[int, int]] = []
    end = count
    while end:
        spans.append((origin[end], end))
        end = origin[end]
    return spans[::-1]


def shown_page(run: SpeechRun, span: tuple[int, int], points: Sequence[int]) -> dict[str, object]:
    """The page for ``span``, wrapped at ``points``, its last line where its last title's was."""
    start, end = inked(run, *span)
    last = run.titles[run.source[end - 1]]
    marks, frames = run.marks[start:end], run.frames[start:end]
    if points:
        lines = [
            inked(run, begin, stop) for begin, stop in itertools.pairwise([start, *points, end])
        ]
        marks, frames = [], []
        for begin, stop in lines:
            if marks:
                marks.append("\n")
                frames.append(run.frames[begin])
            marks += run.marks[begin:stop]
            frames += run.frames[begin:stop]
    text = "".join(marks)
    begins = (
        run.titles[run.source[start]]["startFrame"] if start in run.starts else run.frames[start]
    )
    kept = span[1] >= len(run.marks) or span[1] in run.starts
    moved = text.count("\n") - str(last["text"]).count("\n")
    return {
        **last,
        "text": text,
        "startFrame": begins,
        "endFrame": last["endFrame"] if kept else run.frames[span[1]],
        "graphemeFrames": frames,
        "y": float(str(last["y"])) + moved * EM_ADVANCE * run.size,
    }


def natural_pages(
    titles: list[dict[str, object]],
    style: dict[str, object],
    *,
    width: float,
    rate: int,
    terms: Sequence[str] = (),
    lines: int = MAX_LINES,
) -> list[dict[str, object]]:
    """The titles paged and wrapped anew, speech run by speech run, at natural breaks into at most
    ``lines`` lines; a run with a page that nothing can wrap stays as it was."""
    words = "".join(unspaced(str(title["text"])) for title in titles)
    result: list[dict[str, object]] = []
    for titles_run in speech_runs(titles, rate):
        size = float(str(record(titles_run[0].get("style", style))["fontSize"]))
        run = speech_run(titles_run, words, terms, size=size, width=width, rate=rate, lines=lines)
        spans = [span for span in page_spans(run) if inked(run, *span)[0] < inked(run, *span)[1]]
        wraps = [wrap_points(run, *inked(run, *span)) for span in spans]
        if None in wraps:
            result += titles_run
            continue
        result += [
            shown_page(run, span, points or ()) for span, points in zip(spans, wraps, strict=True)
        ]
    return result


def break_findings(
    plan: dict[str, object], terms: Sequence[str] = ()
) -> list[tuple[int, str, str]]:
    """Each unnatural break in a plan, as (frame, kind, where it falls): a line or page break before
    a word leaning on the last or inside a word, and a stray line of a grapheme or two."""
    titles = caption_plan.rows(plan["titles"], "titles")
    rate = caption_plan.integer(plan["rate"], "rate")
    words = "".join(unspaced(str(title["text"])) for title in titles)
    found: list[tuple[int, str, str]] = []
    for title in titles:
        lines = str(title["text"]).split("\n")
        start = int(str(title["startFrame"]))
        if len(lines) > 1:
            marks = [mark for mark, _ in page_onsets(title)]
            at = len(graphemes(lines[0]))
            if break_costs(marks, words, terms)[at] >= LEANING_COST:
                found.append((start, "line", "/".join(lines)))
            if min(len(graphemes(line)) for line in lines) <= STRAY_GRAPHEMES:
                found.append((start, "stray line", "/".join(lines)))
    for left, right in zip(titles, titles[1:], strict=False):
        before, after = page_onsets(left), page_onsets(right)
        marks = [mark for mark, _ in before + after]
        if after[0][1] - before[-1][1] <= PHRASE_PAUSE_SECONDS * rate and (
            break_costs(marks, words, terms)[len(before)] >= LEANING_COST
        ):
            shown = (
                f"{unspaced(str(left['text']))[-CONTEXT:]}|{unspaced(str(right['text']))[:CONTEXT]}"
            )
            found.append((int(str(right["startFrame"])), "page", shown))
    return sorted(found + sentence_findings(titles, words, terms, rate))


def sentence_findings(
    titles: Sequence[dict[str, object]], words: str, terms: Sequence[str], rate: int
) -> list[tuple[int, str, str]]:
    """Pages holding a sentence end, or a word said twice in a row ("髪髪", "たいんたい")."""
    found: list[tuple[int, str, str]] = []
    for title in titles:
        marks = [mark for mark, _ in page_onsets(title)]
        frames = [frame for _, frame in page_onsets(title)]
        start = int(str(title["startFrame"]))
        shown = "/".join(str(title["text"]).split("\n"))
        run = SpeechRun(
            titles=[title],
            marks=marks,
            frames=frames,
            source=[0] * len(marks),
            costs=break_costs(marks, words, terms),
            widths=[],
            starts=frozenset(),
            size=1.0,
            width=1.0,
            rate=rate,
        )
        if sentence_ends_inside(run, 0, len(marks)):
            found.append((start, "sentence inside", shown))
        if said_twice("".join(marks)):
            found.append((start, "repeat", shown))
    return found


def said_twice(text: str) -> bool:
    """Whether a word follows itself ("髪髪", not the 日 and 日曜 of "20日日曜") or kana slip."""
    words = [item.surface() for item in caption_linguistics._tokenizer().tokenize(text)]
    doubled = any(a == b and HAN.search(a) for a, b in zip(words, words[1:], strict=False))
    return doubled or KANA_SLIP.search(REPEATED_BEATS.sub(r"\1", text)) is not None


def kept_graphemes(shown: Sequence[str]) -> list[int]:
    """Which of ``shown`` stay when a noun in kanji said again at once is said once."""
    inked = [index for index, mark in enumerate(shown) if mark.strip()]
    if any(len(shown[index]) != 1 for index in inked):
        return list(range(len(shown)))  # shortcut: a multi-character grapheme keeps its page as is
    flat = "".join(shown[index] for index in inked)
    dropped: set[int] = set()
    position, previous = 0, ""
    for item in caption_linguistics._tokenizer().tokenize(flat):
        word, noun = item.surface(), item.feature().split(",")[0] == "名詞"
        if noun and word == previous and HAN.search(word) and word not in DOUBLED_ON_PURPOSE:
            dropped.update(inked[position : position + len(word)])
        previous = word
        position += len(word)
    return [index for index in range(len(shown)) if index not in dropped]


def said_once(title: dict[str, object], size: float) -> dict[str, object]:
    """``title`` with each noun said twice at once shown once, on the first saying's onsets; a line
    left empty goes, and the page's last line stays where it was."""
    shown = graphemes(str(title["text"]))
    kept = kept_graphemes(shown)
    if len(kept) == len(shown):
        return title
    frames = onset_frames(title)
    pairs = [(shown[index], frames[index]) for index in kept]
    while pairs and pairs[-1][0] == "\n":
        pairs.pop()
    while pairs and pairs[0][0] == "\n":
        pairs.pop(0)
    text = "".join(mark for mark, _ in pairs)
    lost = str(title["text"]).count("\n") - text.count("\n")
    return {
        **title,
        "text": text,
        "graphemeFrames": [frame for _, frame in pairs],
        "y": float(str(title["y"])) + lost * EM_ADVANCE * size,
    }


def voiceless_findings(
    plan: dict[str, object], silences: Sequence[tuple[float, float]]
) -> list[tuple[int, str, str]]:
    """Titles whose every grapheme starts in a silence of the movie: they caption no voice."""
    rate = caption_plan.integer(plan["rate"], "rate")
    found: list[tuple[int, str, str]] = []
    for title in caption_plan.rows(plan["titles"], "titles"):
        onsets = [frame / rate for _, frame in page_onsets(title)]
        if onsets and all(
            any(start <= onset <= end for start, end in silences) for onset in onsets
        ):
            found.append((int(str(title["startFrame"])), "no voice", unspaced(str(title["text"]))))
    return found


def words_failure(plan: dict[str, object], spoken: str) -> str | None:
    """Why an upgraded plan does not show the spoken words in order, or None."""
    try:
        carried_counts(caption_plan.rows(plan["titles"], "titles"), unspaced(spoken))
    except ReplayError as error:
        return str(error)
    return None


def corrected(plan: dict[str, object], corrections: Sequence[tuple[str, str]]) -> dict[str, object]:
    """``plan`` with each explicit correction made; one that matches no title is refused."""
    titles = caption_plan.rows(plan["titles"], "titles")
    for wrong, right in corrections:
        if len(graphemes(wrong)) != len(graphemes(right)) or "\n" in wrong + right:
            raise ReplayError(f"{wrong!r} and {right!r} must have equal graphemes on one line")
        if not any(wrong in str(title["text"]) for title in titles):
            raise ReplayError(f"No caption shows {wrong!r}")
        titles = [{**title, "text": str(title["text"]).replace(wrong, right)} for title in titles]
    return {**plan, "titles": titles}


def upgraded(
    plan: dict[str, object],
    spoken: str,
    corrections: Sequence[tuple[str, str]] = (),
    silences: Sequence[tuple[float, float]] = (),
    terms: Sequence[str] = (),
    voice: VoiceMap | None = None,
) -> tuple[dict[str, object], list[tuple[str, str]]]:
    """The validated plan at the current revision and the page pairs joined on the way;
    ``spoken`` is every caption's words in order, without carried ones, ``silences`` the
    delivered audio's, and ``terms`` the words of the glossary no page break may split."""
    pairs: list[tuple[str, str]] = []
    result = plan
    drawn = plan["version"] == caption_plan.VERSION and plan["burned"] is False
    rate = caption_plan.integer(plan["rate"], "rate")
    if drawn and revision(plan) < 1:
        titles = strip_carried(
            caption_plan.rows(plan["titles"], "titles"), unspaced(spoken), record(plan["style"])
        )
        titles, pairs = join_split_words(titles, rate)
        result = {**plan, "titles": titles}
    if drawn and revision(plan) < 2:
        titles = caption_plan.rows(result["titles"], "titles")
        result = {**result, "titles": [within_voice(title, silences, rate) for title in titles]}
    result = corrected(result, corrections)
    if drawn and revision(plan) < REPAGED_REVISION:
        margins = caption_plan.integer(plan.get("safeLeft", 0), "safeLeft") + caption_plan.integer(
            plan.get("safeRight", 0), "safeRight"
        )
        width = float(caption_plan.integer(plan["width"], "width") - margins)
        titles = caption_plan.rows(result["titles"], "titles")
        titles = natural_pages(titles, record(plan["style"]), width=width, rate=rate, terms=terms)
        result = {**result, "titles": titles}
    if drawn and revision(plan) < caption_plan.REVISION:
        size = float(str(record(plan["style"])["fontSize"]))
        titles = [
            said_once(
                title,
                float(str(record(title["style"])["fontSize"])) if title.get("style") else size,
            )
            for title in caption_plan.rows(result["titles"], "titles")
        ]
        result = {**result, "titles": titles}
    if drawn and voice is not None and revision(plan) < caption_plan.REVISION:
        titles = voice_aligned(caption_plan.rows(result["titles"], "titles"), voice, rate)
        result = {**result, "titles": titles}
    return (
        caption_plan.validate({**result, caption_plan.REVISION_KEY: caption_plan.REVISION}),
        pairs,
    )


def srt_cues(text: str) -> list[tuple[str, str]]:
    """The SRT's cues as (time line, text)."""
    return [(match[2], match[3]) for match in SRT_CUE.finditer(text.replace("\r\n", "\n"))]


def srt_text(cues: Sequence[tuple[str, str]]) -> str:
    return "".join(
        f"{index}\n{times}\n{text}\n\n" for index, (times, text) in enumerate(cues, start=1)
    )


def upgraded_srt(
    cues: list[tuple[str, str]],
    pairs: Sequence[tuple[str, str]],
    corrections: Sequence[tuple[str, str]],
) -> list[tuple[str, str]]:
    """The cues with the plan's joined pages joined where a cue is one's whole right side, then
    corrected."""
    # shortcut: a page spanning several cues stays split in the SRT, join by words if one is seen.
    pending, result = list(pairs), list[tuple[str, str]]()
    for times, text in cues:
        pair = next(
            (
                item
                for item in pending
                if result
                and unspaced(result[-1][1]).endswith(unspaced(item[0]))
                and unspaced(text) == unspaced(item[1])
            ),
            None,
        )
        if pair is None:
            result.append((times, text))
            continue
        pending.remove(pair)
        start = result[-1][0].split(" --> ")[0]
        result[-1] = (f"{start} --> {times.split(' --> ')[1]}", result[-1][1] + text)
    for wrong, right in corrections:
        result = [(times, text.replace(wrong, right)) for times, text in result]
    return result


def cue_seconds(stamp: str) -> float:
    hours, minutes, seconds = stamp.strip().replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def cue_said_once(text: str) -> str:
    shown = graphemes(text)
    return "".join(shown[index] for index in kept_graphemes(shown))


def cues_on_voice(
    cues: Sequence[tuple[str, str]], titles: Sequence[dict[str, object]], rate: int
) -> list[tuple[str, str]]:
    """The cues starting where the page saying their first words starts its voice."""
    result = list(cues)
    onsets = sorted((onset_frames(title)[0], unspaced(str(title["text"]))) for title in titles)
    for index, (times, text) in enumerate(cues):
        begin, end = (cue_seconds(part) for part in times.split(" --> "))
        words = unspaced(text)
        near = [
            frame
            for frame, shown in onsets
            if abs(frame / rate - begin) <= LONGEST_CUE_SHIFT_SECONDS
            and (shown.startswith(words) or words.startswith(shown))
        ]
        if not near or min(near, key=lambda f: abs(f / rate - begin)) / rate >= end:
            continue
        frame = min(near, key=lambda f: abs(f / rate - begin))
        result[index] = (f"{srt_stamp(frame, rate)} --> {times.split(' --> ')[1]}", text)
        if index == 0:
            continue
        opening, _, closing = result[index - 1][0].partition(" --> ")
        # Pulling the previous end before its own start makes the SRT unreadable, so the
        # whole movie drops out of the library.
        if cue_seconds(closing) <= frame / rate or cue_seconds(opening) > frame / rate:
            continue
        result[index - 1] = (f"{opening} --> {srt_stamp(frame, rate)}", result[index - 1][1])
    return result


def replace(path: Path, data: str) -> None:
    """Replace ``path`` atomically; the user keeps no backups of old captions."""
    fresh = path.with_name(f".{path.name}.new")
    fresh.write_text(data, encoding="utf-8")
    fresh.chmod(0o600)
    fresh.replace(path)


def glossary_terms(files: Sequence[str]) -> tuple[str, ...]:
    """The words of the glossary ``files`` that are one word on screen."""
    return asr_glossary.load([Path(file) for file in files]).guarded() if files else ()


def upgrade(
    path: Path,
    corrections: Sequence[tuple[str, str]] = (),
    *,
    dry_run: bool = False,
    terms: Sequence[str] = (),
) -> str:
    """Upgrade one plan and the SRT beside it; a plan the SRT does not confirm is refused."""
    plan = caption_plan.validate(json.loads(path.read_text(encoding="utf-8")))
    old = revision(plan)
    if old >= caption_plan.REVISION and not corrections:
        return f"{path}: already revision {old}"
    srt = path.with_name(path.name.removesuffix(caption_plan.SUFFIX) + ".srt")
    cues = srt_cues(srt.read_text(encoding="utf-8")) if srt.is_file() else None
    drawn = plan["version"] == caption_plan.VERSION and plan["burned"] is False
    if cues is None and old < 1 and drawn:
        raise ReplayError(f"{path}: no SRT beside it tells the spoken words")
    movie = path.with_name(str(plan["movie"]))
    if old < caption_plan.REVISION and drawn and not movie.is_file():
        raise ReplayError(f"{path}: no movie beside it tells the silences")
    silences = silent_spans("ffmpeg", movie) if old < 2 and drawn else []
    voice = voice_map("ffmpeg", movie) if old < caption_plan.REVISION and drawn else None
    new, pairs = upgraded(
        plan, "".join(text for _, text in cues or ()), corrections, silences, terms, voice
    )
    cues = None if cues is None else upgraded_srt(cues, pairs, corrections)
    before, after = (
        len(caption_plan.rows(plan["titles"], "titles")),
        len(caption_plan.rows(new["titles"], "titles")),
    )
    note = " (dry run)" if dry_run else ""
    rate = caption_plan.integer(plan["rate"], "rate")
    timed = (
        cues_on_voice(
            [(times, cue_said_once(text)) for times, text in cues],
            caption_plan.rows(new["titles"], "titles"),
            rate,
        )
        if cues is not None and voice is not None
        else cues
    )
    if not dry_run:
        if timed is not None and (pairs or corrections or timed != cues):
            cues = timed
            replace(srt, srt_text(cues))
            # A saved summary is bound to the SRT's text, so the Mac Viewer stops using it.
            note = ", SRT changed: regenerate its summary"
        data = json.dumps(new, ensure_ascii=False, indent=1, allow_nan=False) + "\n"
        replace(path, data)
    return (
        f"{path}: revision {old} to {caption_plan.REVISION}, {before} to {after} titles, "
        f"{len(pairs)} joined{note}"
    )


def plans(roots: Sequence[Path]) -> Iterator[Path]:
    for root in roots:
        yield from sorted(root.rglob(f"*{caption_plan.SUFFIX}"))


def scan(roots: Sequence[Path], out: Callable[[str], object] = print) -> int:
    """List the plans under ``roots`` older than the current revision; returns how many."""
    stale = 0
    for path in plans(roots):
        found = revision(record(json.loads(path.read_text(encoding="utf-8"))))
        if found < caption_plan.REVISION:
            stale += 1
            out(f"{found}\t{path}")
    return stale


def audit(
    paths: Sequence[Path],
    terms: Sequence[str],
    out: Callable[[str], object] = print,
    *,
    voice: bool = False,
) -> int:
    """Print every unnatural break in ``paths`` with its time; 1 if there is any. With ``voice``,
    also the titles with no voice under them, which reads the movie beside each plan."""
    total = 0
    for path in paths:
        plan = caption_plan.validate(json.loads(path.read_text(encoding="utf-8")))
        rate = caption_plan.integer(plan["rate"], "rate")
        found = break_findings(plan, terms)
        if voice:
            movie = path.with_name(str(plan["movie"]))
            voiced = voice_map("ffmpeg", movie)
            found = sorted(
                found + voiceless_findings(plan, voiced.quiet) + voice_findings(plan, voiced)
            )
        total += len(found)
        for frame, kind, shown in found:
            out(f"{frame // rate // 60:02d}:{frame // rate % 60:02d}\t{kind}\t{shown}")
        out(f"{path}: {len(found)} unnatural breaks")
    return 1 if total else 0


def correction(text: str) -> tuple[str, str]:
    wrong, separator, right = text.partition("=")
    if not (wrong and separator and right):
        raise argparse.ArgumentTypeError("a correction is FROM=TO")
    return wrong, right


def respaced(old: Sequence[str], frames: Sequence[int], new: Sequence[str]) -> list[int]:
    """Onsets for the graphemes ``new`` that replace ``old``: a grapheme that matches keeps its
    time, the others are spaced evenly between those, within the stretch's first and last time. A
    word kept from a repeat keeps the first saying's time ("髪髪" to "髪")."""
    known: dict[int, int] = {}
    matcher = difflib.SequenceMatcher(None, list(old), list(new), autojunk=False)
    blocks = matcher.get_matching_blocks()
    matched = {block.a + offset for block in blocks for offset in range(block.size)}
    for block in blocks:
        for offset in range(block.size):
            known[block.b + offset] = frames[block.a + offset]
        first = block.a
        while (
            block.size and first > 0 and first - 1 not in matched and old[first - 1] == old[first]
        ):
            first -= 1
            known[block.b] = frames[first]
    known.setdefault(0, frames[0])
    known.setdefault(len(new) - 1, frames[-1])
    anchors = sorted(known)
    result = [0] * len(new)
    for left, right in zip(anchors, anchors[1:], strict=False):
        for index in range(left, right):
            share = (index - left) / (right - left)
            result[index] = round(known[left] + (known[right] - known[left]) * share)
    result[-1] = known[anchors[-1]]
    return result


def page_title(
    base: dict[str, object],
    marks: Sequence[str],
    frames: Sequence[int],
    span: tuple[int, int],
    *,
    size: float,
    width: float,
    rate: int,
    line: int | None = None,
) -> dict[str, object]:
    """A page of ``marks`` shown over frames ``span``, styled as ``base`` and placed where its last
    line was, wrapped before grapheme ``line`` or else where it reads best."""
    flat = {
        **base,
        "text": "".join(marks),
        "startFrame": span[0],
        "endFrame": span[1],
        "graphemeFrames": list(frames),
        "y": float(str(base["y"])) - str(base["text"]).count("\n") * EM_ADVANCE * size,
    }
    run = speech_run([flat], "", (), size=size, width=width, rate=rate)
    point = wrap_point(run, 0, len(marks)) if line is None else line
    if point is None:
        raise ReplayError(f"No two lines hold {''.join(marks)!r}")
    return shown_page(run, (0, len(marks)), (point,) if point else ())


@dataclass(frozen=True)
class SpeechEdit:
    """What an edit made: the plan, and the new pages with their frames, for the SRT."""

    plan: dict[str, object]
    pages: list[tuple[str, int, int]]


def edited_speech(plan: dict[str, object], old: str, new: str) -> SpeechEdit:
    """``plan`` with the speech ``old``, found once across its pages, replaced by ``new``."""
    titles = caption_plan.rows(plan["titles"], "titles")
    rate = caption_plan.integer(plan["rate"], "rate")
    onsets = [(mark, frame, at) for at, t in enumerate(titles) for mark, frame in page_onsets(t)]
    flat = "".join(mark for mark, _, _ in onsets)
    wanted = unspaced(old)
    if flat.count(wanted) != 1 or len(flat) != len(onsets):
        raise ReplayError(f"{old!r} is not shown exactly once in whole graphemes")
    first = flat.index(wanted)
    stop = first + len(wanted)
    touched = range(onsets[first][2], onsets[stop - 1][2] + 1)
    margins = caption_plan.integer(plan.get("safeLeft", 0), "safeLeft") + caption_plan.integer(
        plan.get("safeRight", 0), "safeRight"
    )
    width = float(caption_plan.integer(plan["width"], "width") - margins)
    base = titles[touched[0]]
    size = float(str(record(base.get("style", plan["style"]))["fontSize"]))
    shapes = [page.split("/") for page in new.split("|")]
    marks_new = [graphemes("".join(lines)) for lines in shapes]
    replaced = respaced(
        graphemes(wanted),
        [frame for _, frame, _ in onsets[first:stop]],
        [mark for marks in marks_new for mark in marks],
    )
    head = [item for item in onsets[:first] if item[2] == touched[0]]
    tail = [item for item in onsets[stop:] if item[2] == touched[-1]]
    pieces: list[tuple[list[str], list[int], int | None]] = []
    if head:
        pieces.append(([m for m, _, _ in head], [f for _, f, _ in head], None))
    position = 0
    for lines, marks in zip(shapes, marks_new, strict=True):
        wrap = len(graphemes(lines[0])) if len(lines) > 1 else None
        pieces.append((marks, replaced[position : position + len(marks)], wrap))
        position += len(marks)
    if tail:
        pieces.append(([m for m, _, _ in tail], [f for _, f, _ in tail], None))
    start = int(str(base["startFrame"]))
    closing = int(str(titles[touched[-1]]["endFrame"]))
    fresh: list[dict[str, object]] = []
    for index, (marks, frames, wrap) in enumerate(pieces):
        begins = start if index == 0 else frames[0]
        ends = pieces[index + 1][1][0] if index + 1 < len(pieces) else closing
        fresh.append(
            page_title(
                base, marks, frames, (begins, ends), size=size, width=width, rate=rate, line=wrap
            )
        )
    offset = 1 if head else 0
    pages = [
        (unspaced(str(t["text"])), int(str(t["startFrame"])), int(str(t["endFrame"])))
        for t in fresh[offset : offset + len(shapes)]
    ]
    result = {**plan, "titles": [*titles[: touched[0]], *fresh, *titles[touched[-1] + 1 :]]}
    return SpeechEdit(caption_plan.validate(result), pages)


def srt_stamp(frame: int, rate: int) -> str:
    total = round(frame * 1000 / rate)
    return (
        f"{total // 3_600_000:02d}:{total // 60_000 % 60:02d}:"
        f"{total // 1000 % 60:02d},{total % 1000:03d}"
    )


def edited_srt(
    cues: Sequence[tuple[str, str]], old: str, pages: Sequence[tuple[str, int, int]], rate: int
) -> list[tuple[str, str]]:
    """The cues with the speech ``old`` replaced by ``pages``; what else the cues it crosses say
    stays, on their own times outside the new pages."""
    flat = [unspaced(text) for _, text in cues]
    joined = "".join(flat)
    wanted = unspaced(old)
    if joined.count(wanted) != 1:
        raise ReplayError(f"{old!r} is not in the SRT exactly once")
    first = joined.index(wanted)
    stop = first + len(wanted)
    bounds = list(accumulate((len(text) for text in flat), initial=0))
    start_cue = bisect.bisect_right(bounds, first) - 1
    end_cue = bisect.bisect_left(bounds, stop) - 1
    before = flat[start_cue][: first - bounds[start_cue]]
    after = flat[end_cue][stop - bounds[end_cue] :]
    opening = cues[start_cue][0].split(" --> ")[0]
    closing = cues[end_cue][0].split(" --> ")[1]
    middle: list[tuple[str, str]] = []
    if before:
        middle.append((f"{opening} --> {srt_stamp(pages[0][1], rate)}", before))
    middle += [
        (f"{srt_stamp(begin, rate)} --> {srt_stamp(end, rate)}", text) for text, begin, end in pages
    ]
    if after:
        middle.append((f"{srt_stamp(pages[-1][2], rate)} --> {closing}", after))
    return [*cues[:start_cue], *middle, *cues[end_cue + 1 :]]


def edit(path: Path, speech: Sequence[tuple[str, str]]) -> str:
    """Rewrite stretches of one video's speech in its plan and the SRT beside it."""
    plan = caption_plan.validate(json.loads(path.read_text(encoding="utf-8")))
    srt = path.with_name(path.name.removesuffix(caption_plan.SUFFIX) + ".srt")
    cues = srt_cues(srt.read_text(encoding="utf-8")) if srt.is_file() else None
    rate = caption_plan.integer(plan["rate"], "rate")
    for old, new in speech:
        done = edited_speech(plan, old, new)
        plan = done.plan
        if cues is not None:
            cues = edited_srt(cues, old, done.pages, rate)
    movie = path.with_name(str(plan["movie"]))
    if movie.is_file():
        titles = voice_aligned(
            caption_plan.rows(plan["titles"], "titles"), voice_map("ffmpeg", movie), rate
        )
        plan = caption_plan.validate({**plan, "titles": titles})
        cues = None if cues is None else cues_on_voice(cues, titles, rate)
    if cues is not None:
        replace(srt, srt_text(cues))
    replace(path, json.dumps(plan, ensure_ascii=False, indent=1, allow_nan=False) + "\n")
    return f"{path}: {len(speech)} edits, SRT changed: regenerate its summary"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    scanning = commands.add_parser("scan")
    scanning.add_argument("roots", nargs="+", type=Path)
    auditing = commands.add_parser("audit")
    auditing.add_argument("paths", nargs="+", type=Path)
    auditing.add_argument("--glossary", action="append", default=[], help="words never split")
    auditing.add_argument("--voice", action="store_true", help="find titles over no voice")
    editing = commands.add_parser("edit")
    editing.add_argument("path", type=Path)
    editing.add_argument("--speech", action="append", type=correction, required=True)
    upgrading = commands.add_parser("upgrade")
    upgrading.add_argument("paths", nargs="+", type=Path)
    upgrading.add_argument("--all", action="store_true", help="the paths are trees to walk")
    upgrading.add_argument("--correct", action="append", type=correction, default=[])
    upgrading.add_argument("--glossary", action="append", default=[], help="words never split")
    upgrading.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "scan":
        print(f"{scan(args.roots)} plans older than revision {caption_plan.REVISION}")
        return 0
    if args.command == "audit":
        return audit(args.paths, glossary_terms(args.glossary), voice=args.voice)
    if args.command == "edit":
        print(edit(args.path, args.speech))
        return 0
    if args.all and args.correct:
        parser.error("--correct is one video's edit, not for --all")
    failed = 0
    terms = glossary_terms(args.glossary)
    for path in plans(args.paths) if args.all else args.paths:
        try:
            print(upgrade(path, args.correct, dry_run=args.dry_run, terms=terms))
        except ReplayError as error:
            failed += 1
            print(error, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
