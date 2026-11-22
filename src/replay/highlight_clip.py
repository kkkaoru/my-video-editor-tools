"""One clip joining chosen ranges of a finished delivery, listed by the viewers as its own video.

Each range edge that falls inside a caption moves out to that caption's own edge when it is at
most SNAP_SECONDS away (so no burned-in caption is cut mid-line), else to the nearer cue edge.
The ranges are joined in order, each with a short audio fade so the joins do not click. The clip
is a recording folder beside the delivery's, ``<folder>-<name>/delivery/<stamp>_JST_<folder>-
<name>-review.mp4``, with the delivery's transcript cut and joined the same way, its face track
(``<stem>.faces.json``, when the delivery has one) moved onto the clip's frames, and a record of
the requested and adjusted ranges (``highlight.json``).

    python -m replay.highlight_clip DELIVERY.mp4 NAME START-END [START-END ...]

Times are ``M:SS`` or seconds, on the delivery's own clock. ``--exact`` keeps every edge where it
was asked for, for a delivery whose captions are a plan beside it rather than burned in.
"""

import json
import math
import subprocess
import sys
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

from replay import caption_faces
from replay.core import ReplayError
from replay.source_lead_in import BITRATE
from replay.vertical_excerpt import AUDIO_BITRATE, Cue, cues_in, srt_cues, srt_text

SNAP_SECONDS = 3.0
FADE_SECONDS = 0.015
RECORD = "highlight.json"

Span = tuple[float, float]


def seconds(text: str) -> float:
    minutes, _, rest = text.rpartition(":")
    try:
        return (int(minutes) * 60 if minutes else 0) + float(rest)
    except ValueError as error:
        raise ReplayError(f"Unreadable time: {text}") from error


def span(text: str) -> Span:
    start, separator, end = text.partition("-")
    if not separator or seconds(start) >= seconds(end):
        raise ReplayError(f"A range is START-END with START before END: {text}")
    return seconds(start), seconds(end)


def snapped(edge: float, cues: Sequence[Cue], *, start: bool) -> float:
    """``edge`` moved out of the cue it cuts, if any (see the module docstring)."""
    for first, last, _ in cues:
        if first < edge < last:
            outward = first if start else last
            if abs(outward - edge) <= SNAP_SECONDS:
                return outward
            return first if edge - first <= last - edge else last
    return edge


def adjusted(spans: Sequence[Span], cues: Sequence[Cue], duration: float, *,
             keep_edges: bool = False) -> list[Span]:  # fmt: skip
    """The spans to cut: ``keep_edges`` leaves them as asked, else moved out of the cues."""
    if keep_edges:
        return [(max(0.0, a), min(duration, b)) for a, b in spans]
    result = [
        (max(0.0, snapped(a, cues, start=True)), min(duration, snapped(b, cues, start=False)))
        for a, b in spans
    ]
    if any(b0 > a1 for (_, b0), (a1, _) in zip(result, result[1:], strict=False)):
        raise ReplayError("The ranges overlap once kept captions whole; give them in order")
    return result


def joined_cues(cues: Sequence[Cue], spans: Sequence[Span]) -> list[Cue]:
    joined: list[Cue] = []
    offset = 0.0
    for item in spans:
        joined += cues_in(cues, item, offset)
        offset += item[1] - item[0]
    return joined


def command(movie: Path, spans: Sequence[Span], output: Path, *, ffmpeg: str,
            fade_out: float = FADE_SECONDS) -> list[str]:  # fmt: skip
    """The trims, joined in order. ``fade_out`` lasts the clip's final sound, so an abrupt cut
    on speech trails off instead of stopping the waveform dead."""
    parts, labels = [], []
    for index, (start, end) in enumerate(spans):
        tail = fade_out if index == len(spans) - 1 else FADE_SECONDS
        out = end - start - tail
        fade = f"afade=t=in:d={FADE_SECONDS},afade=t=out:st={out:.3f}:d={tail:.3f}"
        parts += [
            f"[0:v]trim={start:.3f}:{end:.3f},setpts=PTS-STARTPTS[v{index}]",
            f"[0:a]atrim={start:.3f}:{end:.3f},asetpts=PTS-STARTPTS,{fade}[a{index}]",
        ]
        labels.append(f"[v{index}][a{index}]")
    graph = ";".join([*parts, f"{''.join(labels)}concat=n={len(spans)}:v=1:a=1[v][a]"])
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(movie), "-filter_complex", graph,
        "-map", "[v]", "-map", "[a]", "-c:v", "hevc_videotoolbox", "-b:v", BITRATE,
        "-tag:v", "hvc1", "-c:a", "aac", "-b:a", AUDIO_BITRATE, "-movflags", "+faststart",
        str(output),
    ]  # fmt: skip


def duration(movie: Path, ffprobe: str) -> float:
    return float(
        subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(movie),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout  # fmt: skip
    )


def frame_rate(movie: Path, ffprobe: str) -> int:
    """The movie's integer constant frame rate."""
    found = (
        subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=r_frame_rate",
                "-of",
                "csv=p=0",
                str(movie),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        .stdout.strip()
        .splitlines()[0]
    )
    numerator, _, denominator = found.partition("/")
    try:
        value = Fraction(int(numerator), int(denominator or "1"))
    except (ValueError, ZeroDivisionError) as error:
        raise ReplayError(f"{movie.name} has no readable frame rate") from error
    if value.denominator != 1:
        raise ReplayError(f"{movie.name}'s frame rate is not an integer")
    return int(value)


def frame_spans(spans: Sequence[Span], rate: int) -> list[tuple[int, int]]:
    """The source frames ``trim`` keeps for each span: the frames whose time is ``[start, end)``."""
    epsilon = 1e-9
    return [
        (math.ceil(start * rate - epsilon), math.ceil(end * rate - epsilon)) for start, end in spans
    ]


def plan_of(movie: Path) -> dict[str, object] | None:
    """The delivery's caption plan, when it has one (the Viewer draws those captions)."""
    found = movie.with_name(f"{movie.stem}.captions.json")
    if not found.is_file():
        return None
    plan = json.loads(found.read_text(encoding="utf-8"))
    return plan if isinstance(plan, dict) else None


def migrated_titles(
    titles: Sequence[dict[str, object]], spans: Sequence[tuple[int, int]], offsets: Sequence[int]
) -> list[dict[str, object]]:
    """``titles`` cut and moved onto the clip's frames, one span at a time.

    A title keeps the graphemes whose onset falls inside the span, so a cut at a grapheme edge
    shows exactly the words the clip keeps. Onsets are counted over the plan's own characters
    (the builder writes one per extended cluster, and a line break is one).
    """
    found: list[dict[str, object]] = []
    for title in titles:
        start = int(str(title["startFrame"]))
        end = int(str(title["endFrame"]))
        listed = title["graphemeFrames"]
        if not isinstance(listed, list):
            raise ReplayError("A caption title lists its grapheme onsets")
        onsets = [int(str(item)) for item in listed]
        text = str(title["text"])
        for (first, last), offset in zip(spans, offsets, strict=False):
            low, high = max(start, first), min(end, last)
            if low >= high:
                continue
            keep = [index for index, at in enumerate(onsets) if low <= at < high]
            if not keep:
                continue
            word = text[keep[0] : keep[-1] + 1]
            kept = onsets[keep[0] : keep[-1] + 1]
            while word.startswith("\n") and len(word) > 1:
                word, kept = word[1:], kept[1:]
            if not kept:
                continue
            new_start = low - first + offset
            new_end = high - first + offset
            moved = [min(max(at - first + offset, new_start), new_end - 1) for at in kept]
            piece = {key: value for key, value in title.items()
                     if key in {"x", "y", "style", "alignment", "speaker"}}  # fmt: skip
            piece.update({"text": word, "startFrame": new_start, "endFrame": new_end,
                          "graphemeFrames": moved})  # fmt: skip
            found.append(piece)
    return found


def migrated_plan(
    plan: dict[str, object],
    spans: Sequence[tuple[int, int]],
    offsets: Sequence[int],
    *,
    movie: str,
    frames: int,
) -> dict[str, object]:
    """``plan`` for the clip: its style and canvas kept, its titles on the clip's own clock."""
    if plan.get("nameplate") is not None:
        raise ReplayError("A caption plan with a nameplate is not migrated into a clip")
    moved = {key: value for key, value in plan.items() if key != "titles"}
    moved.update({"movie": movie, "frames": frames, "burned": False,
                  "titles": migrated_titles(_titles(plan), spans, offsets)})  # fmt: skip
    return moved


def _titles(plan: dict[str, object]) -> list[dict[str, object]]:
    listed = plan.get("titles")
    if not isinstance(listed, list):
        raise ReplayError("A caption plan lists its titles")
    return [item for item in listed if isinstance(item, dict)]


def placed(movie: Path, name: str) -> tuple[Path, str]:
    """The library root and the excerpt's folder name: beside the *recording*, not beside the
    revision, so the catalog lists the clip as its own video instead of another revision."""
    revision = movie.parents[1]
    if revision.parent.name == "revisions":
        recording = revision.parent.parent
        return recording.parent, f"{recording.name}-{name}"
    return movie.parents[2], f"{revision.name}-{name}"


def make(movie: Path, name: str, requested: Sequence[Span], *, ffmpeg: str, ffprobe: str,
         keep_edges: bool = False, fade_out: float = FADE_SECONDS) -> Path:  # fmt: skip
    stamp, separator, _ = movie.name.partition("_JST_")
    if not separator or movie.parent.name != "delivery" or not name.isascii() or "/" in name:
        raise ReplayError("Give a delivery movie (<stamp>_JST_… in a delivery folder) and a name")
    cues = srt_cues(movie.with_suffix(".srt").read_text(encoding="utf-8"))
    faces = caption_faces.read(movie)
    spans = adjusted(requested, cues, duration(movie, ffprobe), keep_edges=keep_edges)
    root, folder = placed(movie, name)
    output = root / folder / "delivery" / f"{stamp}_JST_{folder}-review.mp4"
    if output.exists():
        raise ReplayError(f"{output} exists; choose another name")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = output.with_name(f"partial-{output.name}")
    partial.unlink(missing_ok=True)
    subprocess.run(command(movie, spans, partial, ffmpeg=ffmpeg, fade_out=fade_out), check=True)
    partial.rename(output)
    output.with_suffix(".srt").write_text(srt_text(joined_cues(cues, spans)), encoding="utf-8")
    plan = plan_of(movie)
    if plan is not None:
        kept = frame_spans(spans, frame_rate(movie, ffprobe))
        offsets = [sum(end - start for start, end in kept[:index])
                   for index in range(len(kept))]  # fmt: skip
        moved = migrated_plan(plan, kept, offsets, movie=output.name, frames=sum(
            end - start for start, end in kept))  # fmt: skip
        output.with_name(f"{output.stem}.captions.json").write_text(
            json.dumps(moved, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    if faces is not None:
        caption_faces.write(
            caption_faces.joined(faces, frame_spans(spans, frame_rate(movie, ffprobe))), output
        )
    (output.parents[1] / RECORD).write_text(
        json.dumps(
            {"version": 1, "source": str(movie), "requested": [list(item) for item in requested],
             "adjusted": [list(item) for item in spans]}, indent=1,
        ) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    return output


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    keep_edges = "--exact" in arguments
    arguments = [item for item in arguments if item != "--exact"]
    fade_out = FADE_SECONDS
    if "--fade-out" in arguments:
        at = arguments.index("--fade-out")
        if at + 1 >= len(arguments):
            raise SystemExit("--fade-out needs a number of seconds")
        fade_out = float(arguments[at + 1])
        del arguments[at : at + 2]
        if not 0 < fade_out < 5:
            raise SystemExit("--fade-out is between 0 and 5 seconds")
    if len(arguments) < 3:
        raise SystemExit("Usage: python -m replay.highlight_clip DELIVERY.mp4 NAME "
                         "[--exact] [--fade-out SECONDS] START-END ...")  # fmt: skip
    movie, name, *ranges = arguments
    print(make(Path(movie), name, [span(item) for item in ranges], ffmpeg="ffmpeg",
               ffprobe="ffprobe", keep_edges=keep_edges, fade_out=fade_out))  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
