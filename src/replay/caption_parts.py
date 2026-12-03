"""Split a fixed-Y caption candidate into Motion alpha parts and their Compressor jobs, resumably.

The generic form of the per-recording ``prepare_parts.py``:

- the cues are split into windows of at most ``MAX_SECONDS`` at whole frames inside gaps of at
  least ``MIN_GAP`` seconds; no cue crosses a window boundary;
- per window ``replay.motion_measured`` exports the part plans (one part per window unless it
  holds more than ``MAX_PART_SENTENCES`` stages), then per part
  ``replay.motion_reveal_stages`` (template) and ``replay.motion_finish`` (style settings) write the
  finished ``.moti``;
- ``jobs.json`` lists one Compressor job per part, rendering into ``<render root>/<part>/``.

Windows, plans and finished parts that already exist are reused, so an interrupted run
continues; a window whose plan export was cut short is exported again.

A recording's caption layout may give another frame (``--width``/``--height``) and left-aligned
lines (``--align left``): the parts are then built from a copy of the template whose paragraphs
are left-aligned (Motion places a left-aligned title's position at the start of every line).
"""

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from replay.caption_palette import Palette, restamp, validated
from replay.core import ReplayError
from replay.motion_caption import MAX_PART_SENTENCES
from replay.recordings import record

RATE = 30
MAX_SECONDS = 110
MIN_GAP = Fraction(1, 15)
WIDTH, HEIGHT = 1080, 1920
EXPECTED_TEXT = "Title"
# Motion's paragraph alignment control: 0 left, 1 centred (the template's).
CENTRED = 'name="Alignment" id="401" flags="8606777360" default="0" value="1"'
LEFT = 'name="Alignment" id="401" flags="8606777360" default="0" value="0"'
LEFT_TEMPLATE = "template-left.moti"
RENDER_NAME = "compressor-batch-v1/motion-alpha.mov"

Run = Callable[[Sequence[str]], None]
# Windows are independent and each runs its producers one after another, so several run at once.
WINDOW_WORKERS = 6


@dataclass(frozen=True, slots=True)
class Window:
    """Output frames ``[start, end)`` and the cues entirely inside them."""

    index: int
    start: int
    end: int
    cues: tuple[dict[str, object], ...]


def cue_time(cue: dict[str, object], key: str) -> Fraction:
    return Fraction(str(record(cue["cue"])[key]))


def busy_spans(cues: Sequence[dict[str, object]]) -> list[tuple[Fraction, Fraction]]:
    """The stretches the captions cover, overlaps joined, in order."""
    spans = sorted((cue_time(cue, "start"), cue_time(cue, "end")) for cue in cues)
    merged: list[tuple[Fraction, Fraction]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def free_spans(
    spans: Sequence[tuple[Fraction, Fraction]], span: Fraction
) -> list[tuple[Fraction, Fraction]]:
    """The stretches no caption covers, from the movie's start to ``span``."""
    free: list[tuple[Fraction, Fraction]] = []
    at = Fraction(0)
    for start, end in spans:
        if start > at:
            free.append((at, start))
        at = max(at, end)
    if span > at:
        free.append((at, span))
    return free


def frame_in(span: tuple[Fraction, Fraction], low: int, limit: int) -> int | None:
    """The latest whole frame inside ``span`` that is after ``low`` and within ``limit``."""
    first = max(math.ceil(span[0] * RATE), low + 1)
    frame = min(math.floor(span[1] * RATE), limit)
    return frame if first <= frame else None


def boundaries(cues: Sequence[dict[str, object]], total: int) -> list[int]:
    """Latest whole frame inside a long-enough gap that keeps each window within the limit.

    A gap is a stretch no caption covers, so captions that overlap or run into each other never
    put a boundary inside one. A stretch of speech leaves no gap of ``MIN_GAP``; the widest one
    still splits two captions apart rather than cutting through one, so continuous speech is
    windowed instead of refused. The silence before the first caption and after the last one
    counts too: a delivery that opens with minutes of speechless footage has room to cut there
    (user, 2026-12-01).
    """
    span = Fraction(total, RATE)
    gaps = free_spans(busy_spans(cues), span)
    edges: list[int] = []
    low = 0
    while total - low > MAX_SECONDS * RATE:
        limit = low + MAX_SECONDS * RATE
        roomy = [gap for gap in gaps if gap[1] - gap[0] >= MIN_GAP]
        best = None
        for gap in roomy:
            frame = frame_in(gap, low, limit)
            if frame is not None and (best is None or frame > best):
                best = frame
        if best is None:
            widest: tuple[Fraction, int] | None = None
            for gap in gaps:
                frame = frame_in(gap, low, limit)
                if frame is None:
                    continue
                if widest is None or (gap[1] - gap[0], frame) > widest:
                    widest = (gap[1] - gap[0], frame)
            best = None if widest is None else widest[1]
        if best is None:
            raise ReplayError(f"No caption gap allows a boundary in ({low}, {limit}]")
        edges.append(best)
        low = best
    return edges


def windows(cues: Sequence[dict[str, object]]) -> list[Window]:
    total = math.ceil(max(cue_time(cue, "end") for cue in cues) * RATE) + 1
    edges = [0, *boundaries(cues, total), total]
    result = []
    for index, (start, end) in enumerate(zip(edges, edges[1:], strict=False)):
        low, high = Fraction(start, RATE), Fraction(end, RATE)
        inside, crossing = [], []
        for cue in cues:
            first, last = cue_time(cue, "start"), cue_time(cue, "end")
            if low <= first and last <= high:
                inside.append(cue)
            elif first < high and last > low:
                crossing.append(cue)
        if crossing:
            raise ReplayError(f"A cue crosses the window boundary {start}/{end}")
        result.append(Window(index, start, end, tuple(inside)))
    if sum(len(window.cues) for window in result) != len(cues):
        raise ReplayError("Windows do not hold every cue exactly once")
    return result


def shifted(document: dict[str, object], window: Window) -> dict[str, object]:
    """The candidate restricted to the window, with cue times relative to its start."""
    offset = Fraction(window.start, RATE)
    cues = []
    for cue in window.cues:
        timing = record(cue["cue"])
        start, end = cue_time(cue, "start") - offset, cue_time(cue, "end") - offset
        cues.append({**cue, "cue": {**timing, "start": float(start), "end": float(end)}})
    part = {**document, "candidates": cues}
    part.pop("plannedRuns", None)
    return part


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_once(path: Path, text: str) -> None:
    if path.exists():
        if path.read_text(encoding="utf-8") != text:
            raise ReplayError(f"{path} exists with different content")
        return
    with path.open("x", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(text)


def module(name: str, *arguments: str) -> list[str]:
    return [sys.executable, "-B", "-m", f"replay.{name}", *arguments]


def run_checked(command: Sequence[str]) -> None:
    subprocess.run(list(command), check=True)


def left_template(template: Path, output: Path) -> Path:
    """A copy of ``template`` with every paragraph left-aligned (written once)."""
    text = template.read_text(encoding="utf-8")
    if CENTRED not in text or LEFT in text:
        raise ReplayError(f"{template} is not the centred caption template")
    path = output / LEFT_TEMPLATE
    write_once(path, text.replace(CENTRED, LEFT))
    return path


def export_plans(
    window: Window,
    path: Path,
    plans: Path,
    run: Run,
    size: tuple[int, int] = (WIDTH, HEIGHT),
) -> list[dict[str, object]]:
    """The window's part plans, exporting them unless a complete export exists."""
    manifest = plans / "manifest.json"
    if not manifest.exists():
        if plans.exists():
            shutil.rmtree(plans)  # an export cut short
        run(
            module("motion_measured", str(path), str(plans), "--sha256", sha256(path),
                   "--width", str(size[0]), "--height", str(size[1]), "--rate", str(RATE),
                   "--frames", str(window.end - window.start), "--expected-text", EXPECTED_TEXT,
                   "--max-stages", str(MAX_PART_SENTENCES))
        )  # fmt: skip
    listed = record(json.loads(manifest.read_text("utf-8"))).get("parts")
    if not isinstance(listed, list):
        raise ReplayError(f"{manifest} lists no parts")
    return [record(item) for item in listed]


def finished_part(
    two: Path,
    final: Path,
    plan: Path,
    *,
    template: Path,
    finish: Sequence[str],
    run: Run,
    palette: Palette | None = None,
    tokens: Path | None = None,
    offset: int = 0,
) -> None:
    """Write the staged and the finished ``.moti`` unless the finished one exists.

    With speech `tokens` the reveal follows the spoken onsets, `offset` being the part's first
    frame on their clock, and the part's grapheme onset frames are recorded beside it.
    With a recording `palette` the finished part is written beside, restamped with the colour
    intent it renders, and only then given its final name.
    """
    if final.exists():
        return
    two.unlink(missing_ok=True)
    timing: list[str] = []
    if tokens is not None:
        reveal = final.with_name(f"{final.stem}.reveal.json")
        reveal.unlink(missing_ok=True)
        timing = ["--tokens", str(tokens), "--offset-frame", str(offset), "--record", str(reveal)]
    run(module("motion_reveal_stages", str(template), str(plan), str(two), *timing))
    if palette is None:
        run(module("motion_finish", str(two), str(final), *finish))
    else:
        unstamped = final.with_name(f"{final.stem}.unstamped.moti")
        unstamped.unlink(missing_ok=True)
        run(module("motion_finish", str(two), str(unstamped), *finish))
        text = restamp(unstamped.read_text(encoding="utf-8"), palette)
        write_once(final, text)
        unstamped.unlink()
    two.unlink()  # the staged part; nothing reads it once the finished one exists


def prepare(
    candidate: Path,
    output: Path,
    render_root: Path,
    *,
    template: Path,
    finish: Sequence[str],
    preset: Path,
    run: Run = run_checked,
    palette: Palette | None = None,
    tokens: Path | None = None,
    size: tuple[int, int] = (WIDTH, HEIGHT),
    align: str = "centre",
) -> Path:
    """Write every window, plan, finished part, ``parts.json`` and ``jobs.json``."""
    document = record(json.loads(candidate.read_text(encoding="utf-8")))
    listed = document.get("candidates")
    if not isinstance(listed, list) or not listed:
        raise ReplayError("The candidate has no cues")
    cues = [record(cue) for cue in listed]
    for directory in (output / "windows", output / "moti", render_root):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if align == "left":
        template = left_template(template, output)

    def window_parts(window: Window) -> list[dict[str, object]]:
        if not window.cues:  # a silence longer than a window between two boundaries: no parts
            return []
        path = output / "windows" / f"candidate-w{window.index:03d}.json"
        write_once(path, json.dumps(shifted(document, window), ensure_ascii=False))
        plans = output / f"plans-w{window.index:03d}"
        found: list[dict[str, object]] = []
        for index, item in enumerate(export_plans(window, path, plans, run, size)):
            name = f"w{window.index:03d}-part-{index:04d}"
            final = output / "moti" / f"{name}.moti"
            offset = window.start + int(str(item["offsetFrame"]))
            finished_part(
                output / "moti" / f"{name}.two-layer.moti", final,
                plans / f"part-{index:04d}.json", template=template, finish=finish, run=run,
                palette=palette, tokens=tokens, offset=offset,
            )  # fmt: skip
            (render_root / name).mkdir(mode=0o700, exist_ok=True)
            found.append(
                {
                    "name": name,
                    "window": window.index,
                    "offsetFrame": offset,
                    "frames": int(str(item["frames"])),
                    "stages": item["stages"],
                    "moti": str(final),
                    "renderDir": str(render_root / name),
                }
            )
        return found

    # map keeps window order, so parts.json and jobs.json match a serial run.
    with ThreadPoolExecutor(max_workers=WINDOW_WORKERS) as pool:
        parts = [part for found in pool.map(window_parts, windows(cues)) for part in found]
    write_once(output / "parts.json", json.dumps(parts, indent=1) + "\n")
    jobs = [
        {
            "name": str(part["name"]),
            "source": str(part["moti"]),
            "preset": str(preset),
            "output": str(Path(str(part["renderDir"])) / RENDER_NAME),
        }
        for part in parts
    ]
    write_once(output / "jobs.json", json.dumps({"jobs": jobs}, indent=1) + "\n")
    return output / "parts.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("render_root", type=Path)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--preset", type=Path, required=True)
    parser.add_argument("--palette", nargs=2, metavar=("TOP", "BOTTOM"))
    parser.add_argument("--tokens", type=Path, help="speech tokens timing the caption reveal")
    parser.add_argument("--width", type=int, default=WIDTH)
    parser.add_argument("--height", type=int, default=HEIGHT)
    parser.add_argument("--align", choices=("centre", "left"), default="centre")
    arguments = list(sys.argv[1:] if argv is None else argv)
    split = arguments.index("--") if "--" in arguments else len(arguments)
    args = parser.parse_args(arguments[:split])
    finish = arguments[split + 1 :]  # motion_finish style arguments after ``--``
    print(
        prepare(
            args.candidate, args.output, args.render_root,
            template=args.template, finish=finish, preset=args.preset, tokens=args.tokens,
            size=(args.width, args.height), align=args.align,
            palette=None if args.palette is None else validated(
                {"gradientTop": args.palette[0], "gradientBottom": args.palette[1]}
            ),
        )
    )  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
