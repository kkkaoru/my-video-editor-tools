"""Join clip groups from several deliveries into one movie, with a transition per group.

``python -m replay.clip_sequence CONFIG.json OUTPUT.mp4 [--ffmpeg PATH]``

The config names each group's movie, its ranges (seconds, joined in order), how it meets the group
before it, and — for a fade — how long the fade is (user, 2026-11-19):

    {"version": 1, "groups": [
      {"movie": "/…/a-review.mp4", "name": "1", "ranges": [{"start": 13121.09, "end": 13145.10}]},
      {"movie": "/…/b-review.mp4", "name": "1", "ranges": [{"start": 3702.18, "end": 3732.93}],
       "transition": "fade", "fadeSeconds": 0.8},
      {"movie": "/…/c-review.mp4", "name": "1", "ranges": [{"start": 10, "end": 20}],
       "transition": "fadeThroughBlack", "fadeSeconds": 1.0},
      {"movie": "/…/d-review.mp4", "name": "1", "ranges": [{"start": 5, "end": 12}],
       "transition": "jingle", "fadeSeconds": 0.6, "jingle": "/…/jingle.wav"}]}

``cut`` joins with no overlap; ``fade`` and ``fadeThroughBlack`` cross-fade the picture (the second
through black) and the sound; ``jingle`` cross-fades and mixes its jingle into the seam. One ffmpeg
pass does the whole sequence, so the deliveries keep their own frames and clocks.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from replay.core import ReplayError
from replay.recordings import record

VERSION = 1
TRANSITIONS = ("cut", "fade", "fadeThroughBlack", "jingle")
# The picture's encoder: VideoToolbox HEVC keeps a vertical delivery's sharpness at a fair size.
BITRATE = "12M"
AUDIO_BITRATE = "192k"
# A jingle is heard over the seam, not after it: it starts this long before the join.
JINGLE_LEAD = 0.15


@dataclass(frozen=True, kw_only=True)
class Span:
    start: float
    end: float

    @property
    def seconds(self) -> float:
        return self.end - self.start


@dataclass(frozen=True, kw_only=True)
class Group:
    movie: Path
    name: str
    spans: tuple[Span, ...]
    transition: str = "cut"
    fade: float = 0.5
    jingle: Path | None = None

    @property
    def seconds(self) -> float:
        return sum(span.seconds for span in self.spans)


def _span(value: object) -> Span:
    item = record(value)
    start, end = item.get("start"), item.get("end")
    if type(start) is not float and type(start) is not int:
        raise ReplayError("A range needs a numeric start")
    if type(end) is not float and type(end) is not int:
        raise ReplayError("A range needs a numeric end")
    if float(end) <= float(start):
        raise ReplayError("A range must end after it starts")
    return Span(start=float(start), end=float(end))


def load(path: Path) -> tuple[Group, ...]:
    """The sequence a config names, validated: a bad group refuses the whole run."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ReplayError(f"Invalid clip sequence config {path}") from error
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ReplayError(f"A clip sequence is version {VERSION}")
    raw = data.get("groups")
    if not isinstance(raw, list) or not raw:
        raise ReplayError("A clip sequence needs at least one group")
    groups: list[Group] = []
    for value in raw:
        item = record(value)
        movie, name = item.get("movie"), item.get("name")
        if not isinstance(movie, str) or not movie:
            raise ReplayError("A group needs its movie's path")
        if not isinstance(name, str) or not name:
            raise ReplayError("A group needs a name")
        ranges = item.get("ranges")
        if not isinstance(ranges, list) or not ranges:
            raise ReplayError(f"Group {name} has no ranges")
        transition = item.get("transition", "cut")
        if transition not in TRANSITIONS:
            raise ReplayError(f"Group {name} names an unknown transition {transition!r}")
        fade = item.get("fadeSeconds", 0.5)
        if type(fade) is not float and type(fade) is not int:
            raise ReplayError(f"Group {name} needs a numeric fadeSeconds")
        jingle = item.get("jingle")
        if transition == "jingle" and not isinstance(jingle, str):
            raise ReplayError(f"Group {name} uses a jingle but names none")
        found = Group(
            movie=Path(movie),
            name=name,
            spans=tuple(_span(span) for span in ranges),
            transition=str(transition),
            fade=float(fade),
            jingle=None if not isinstance(jingle, str) else Path(jingle),
        )
        if found.fade < 0 or found.fade > min(span.seconds for span in found.spans):
            raise ReplayError(f"Group {name}'s fade does not fit its shortest range")
        groups.append(found)
    if groups[0].transition != "cut":
        raise ReplayError("The first group has nothing before it: its transition must be cut")
    return tuple(groups)


def _group_graph(graph: list[str], group: Group, index: int, first: int) -> tuple[str, str]:
    """The group's own ranges, joined in order, as ``[g{index}v]``/``[g{index}a]``.

    Each range is its own input, seeked to its start, so a range deep into a two-hour delivery
    costs a seek instead of a decode from the beginning.
    """
    labels = []
    for order in range(len(group.spans)):
        source = first + order
        graph.append(f"[{source}:v]setpts=PTS-STARTPTS[v{index}_{order}]")
        graph.append(f"[{source}:a]asetpts=PTS-STARTPTS[a{index}_{order}]")
        labels.append(f"[v{index}_{order}][a{index}_{order}]")
    if len(group.spans) == 1:
        return f"[v{index}_0]", f"[a{index}_0]"
    graph.append(f"{''.join(labels)}concat=n={len(group.spans)}:v=1:a=1[g{index}v][g{index}a]")
    return f"[g{index}v]", f"[g{index}a]"


def command(groups: Sequence[Group], output: Path, *, ffmpeg: str = "ffmpeg") -> list[str]:
    """One ffmpeg pass joining every group in order with the transitions they name."""
    inputs: list[str] = []
    starts: list[int] = []
    count = 0
    for group in groups:
        starts.append(count)
        for span in group.spans:
            # Input seeking: a range deep in a delivery is read from its start, not decoded
            # up to it.
            inputs += [
                "-ss", f"{span.start:.3f}", "-t", f"{span.seconds:.3f}", "-i", str(group.movie),
            ]  # fmt: skip
            count += 1
    jingles: list[Path] = []
    for group in groups:
        if group.jingle is not None and group.jingle not in jingles:
            jingles.append(group.jingle)
    for jingle in jingles:
        inputs += ["-i", str(jingle)]

    graph: list[str] = []
    made: list[tuple[str, str]] = []
    for index, group in enumerate(groups):
        made.append(_group_graph(graph, group, index, starts[index]))

    current_v, current_a = made[0]
    played = groups[0].seconds
    mixes: list[str] = []
    for index, group in enumerate(groups[1:], start=1):
        next_v, next_a = made[index]
        out_v, out_a = f"[v{index}j]", f"[a{index}j]"
        if group.transition == "cut":
            graph.append(f"{current_v}{current_a}{next_v}{next_a}concat=n=2:v=1:a=1{out_v}{out_a}")
            played += group.seconds
        else:
            kind = "fadeblack" if group.transition == "fadeThroughBlack" else "fade"
            offset = max(0.0, played - group.fade)
            graph.append(
                f"{current_v}{next_v}xfade=transition={kind}:duration={group.fade:.3f}"
                f":offset={offset:.3f}{out_v}"
            )
            graph.append(f"{current_a}{next_a}acrossfade=d={group.fade:.3f}:c1=tri:c2=tri{out_a}")
            if group.transition == "jingle" and group.jingle is not None:
                stream = count + jingles.index(group.jingle)
                mixes.append(
                    f"[{stream}:a]atrim=0:{group.fade:.3f},asetpts=PTS-STARTPTS,"
                    f"adelay={int(offset * 1000)}|{int(offset * 1000)}[j{index}]"
                )
            played = played + group.seconds - group.fade
        current_v, current_a = out_v, out_a

    graph += mixes
    if mixes:
        streams = "".join(f"[j{index}]" for index in range(1, len(groups)))
        graph.append(
            f"{current_a}{streams}amix=inputs={1 + len(mixes)}:duration=first:normalize=0[aout]"
        )
        current_a = "[aout]"

    return [
        ffmpeg,
        "-v",
        "error",
        "-nostdin",
        *inputs,
        "-filter_complex",
        ";".join(graph),
        "-map",
        current_v,
        "-map",
        current_a,
        "-c:v",
        "hevc_videotoolbox",
        "-b:v",
        BITRATE,
        "-tag:v",
        "hvc1",
        "-c:a",
        "aac",
        "-b:a",
        AUDIO_BITRATE,
        "-movflags",
        "+faststart",
        str(output),
    ]


def build(
    config: Path,
    output: Path,
    *,
    ffmpeg: str = "ffmpeg",
    run: object = subprocess.run,
) -> Path:
    """Render the sequence to ``output``; a missing input or a failed encode refuses it."""
    groups = load(config)
    for group in groups:
        if not group.movie.is_file():
            raise ReplayError(f"Group {group.name}'s movie is missing: {group.movie}")
        if group.jingle is not None and not group.jingle.is_file():
            raise ReplayError(f"Group {group.name}'s jingle is missing: {group.jingle}")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f"partial-{output.name}")
    partial.unlink(missing_ok=True)
    finished = run(command(groups, partial, ffmpeg=ffmpeg), check=False)  # type: ignore[operator]
    if getattr(finished, "returncode", 1) != 0 or not partial.is_file():
        raise ReplayError(f"The sequence did not render: {output}")
    partial.replace(output)
    return output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args(argv)
    try:
        build(args.config, args.output, ffmpeg=args.ffmpeg)
    except ReplayError as error:
        print(f"clip-sequence: {error}", file=sys.stderr)
        return 1
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
