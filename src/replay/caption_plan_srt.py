"""A caption plan for a delivery with no caption parts left: from its SRT and its audio.

Old deliveries burned their captions and their render work is gone, so only the movie and the SRT
remain. Each cue's graphemes are spaced over the voice inside it, then ``caption_revision`` pages
and times them as for any plan. A plan that already exists describes the burned pixels: its titles
are kept and it becomes drawn. The movie is not touched, and may show both (user, 2026-11-08).

    python -m replay.caption_plan_srt MOVIE... --style-from PLAN [--glossary FILE]... \
        [--ffprobe PATH] [--music-kept]

``--music-kept`` is for a movie whose audio keeps its BGM: it hides the silences and its sounds pass
for voice, so nothing is measured and graphemes are spaced over each cue.
"""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from replay import caption_plan, caption_revision
from replay.core import ReplayError
from replay.recordings import record

# shortcut: no face data remains, so captions sit in the lower third, clear of the burned ones
# above the face; the Viewer's 位置 moves them. Read a face track if these old videos get one.
LOWER_THIRD = -0.3
PIXEL_STYLE_KEYS = ("fontSize", "keyline", "rim", "shadowOffsetY", "shadowSigma", "whiteBorder")


def scaled_style(reference: dict[str, object], width: int, height: int) -> dict[str, object]:
    """The reference plan's style on a canvas of this size: its pixels follow the long edge."""
    scale = max(width, height) / max(
        caption_plan.integer(reference["width"], "width"),
        caption_plan.integer(reference["height"], "height"),
    )
    style = record(reference["style"])
    return {
        **style,
        **{key: float(str(style[key])) * scale for key in PIXEL_STYLE_KEYS},
    }


def voiced_onsets(
    begin: float, end: float, count: int, gaps: Sequence[tuple[float, float]]
) -> list[float]:
    """``count`` onsets spaced evenly over the voice in ``begin`` to ``end``; all of it if the gaps
    leave none."""
    spans: list[tuple[float, float]] = []
    at = begin
    for start, stop in gaps:
        if stop <= begin or start >= end:
            continue
        if start > at:
            spans.append((at, start))
        at = max(at, stop)
    if at < end:
        spans.append((at, end))
    spans = spans or [(begin, end)]
    total = sum(stop - start for start, stop in spans)
    onsets: list[float] = []
    for index in range(count):
        left = total * index / count
        for start, stop in spans:
            if left < stop - start:
                onsets.append(start + left)
                break
            left -= stop - start
        else:
            onsets.append(spans[-1][1])
    return onsets


def srt_titles(
    cues: Sequence[tuple[str, str]],
    *,
    gaps: Sequence[tuple[float, float]],
    rate: int,
    frames: int,
    y: float,
) -> list[dict[str, object]]:
    """One single-line title per cue, on the delivery's frames and never overlapping."""
    titles: list[dict[str, object]] = []
    closed = 0
    for times, text in cues:
        begin, end = (caption_revision.cue_seconds(part) for part in times.split(" --> "))
        marks = caption_revision.graphemes("".join(text.split("\n")).strip())
        first, last = max(round(begin * rate), closed), min(round(end * rate), frames)
        if not marks or first >= last:
            continue
        onsets = [
            min(max(round(at * rate), first), last - 1)
            for at in voiced_onsets(first / rate, last / rate, len(marks), gaps)
        ]
        titles.append(
            {
                "text": "".join(marks),
                "startFrame": first,
                "endFrame": last,
                "x": 0,
                "y": y,
                "graphemeFrames": onsets,
            }
        )
        closed = last
    return titles


def drawn_plan(
    movie: Path, *, reference: dict[str, object], ffprobe: str, voice: caption_revision.VoiceMap
) -> dict[str, object]:
    """The plan before any revision: the existing one's titles, or the SRT's."""
    existing = movie.with_suffix(caption_plan.SUFFIX)
    if existing.is_file():
        found = caption_plan.validate(json.loads(existing.read_text(encoding="utf-8")))
        return {**found, "burned": False, caption_plan.REVISION_KEY: 0}
    width, height, rate, frames = caption_plan.probed(movie, ffprobe)
    cues = caption_revision.srt_cues(movie.with_suffix(".srt").read_text(encoding="utf-8"))
    return {
        "version": caption_plan.VERSION,
        "clock": caption_plan.CLOCK,
        "movie": movie.name,
        "burned": False,
        "width": width,
        "height": height,
        "rate": rate,
        "frames": frames,
        "style": scaled_style(reference, width, height),
        "titles": srt_titles(
            cues, gaps=voice.gaps, rate=rate, frames=frames, y=LOWER_THIRD * height
        ),
        "nameplate": None,
    }


def write_plan(
    movie: Path,
    *,
    reference: dict[str, object],
    terms: Sequence[str],
    ffprobe: str,
    music_kept: bool = False,
) -> str:
    """Write the movie's current plan beside it; the SRT stays, so its summaries stay valid."""
    if not movie.with_suffix(".srt").is_file():
        raise ReplayError(f"{movie}: no SRT beside it")
    voice = (
        caption_revision.VoiceMap() if music_kept else caption_revision.voice_map("ffmpeg", movie)
    )
    plan = drawn_plan(movie, reference=reference, ffprobe=ffprobe, voice=voice)
    spoken = "".join(
        text
        for _, text in caption_revision.srt_cues(
            movie.with_suffix(".srt").read_text(encoding="utf-8")
        )
    )
    new, _ = caption_revision.upgraded(
        plan,
        spoken,
        silences=[] if music_kept else caption_revision.silent_spans("ffmpeg", movie),
        terms=terms,
        voice=voice,
    )
    path = movie.with_suffix(caption_plan.SUFFIX)
    caption_revision.replace(path, json.dumps(new, ensure_ascii=False, indent=1, allow_nan=False))
    return f"{path}: {len(caption_plan.rows(new['titles'], 'titles'))} titles"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movies", nargs="+", type=Path)
    parser.add_argument("--style-from", type=Path, required=True)
    parser.add_argument("--glossary", action="append", default=[])
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--music-kept", action="store_true")
    args = parser.parse_args(argv)
    reference = caption_plan.validate(json.loads(args.style_from.read_text(encoding="utf-8")))
    terms = caption_revision.glossary_terms(args.glossary)
    failed = 0
    for movie in args.movies:
        try:
            print(
                write_plan(
                    movie,
                    reference=reference,
                    terms=terms,
                    ffprobe=args.ffprobe,
                    music_kept=args.music_kept,
                )
            )
        except (ReplayError, OSError, ValueError) as error:
            failed += 1
            print(f"FAIL {movie}: {error}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
