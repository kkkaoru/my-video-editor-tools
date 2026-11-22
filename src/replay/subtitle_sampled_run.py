"""Sampled-OCR repair of one chunk with an audit gate and escalation to full OCR.

Attempt 1 uses the configured stride (the YOLO-admitted plan when configured). The repaired video
is audited by OCR of every Nth frame and by the caption-colour gate. Order of attempts:

1. ``attempt-sampled``: the sampled plan.
2. ``attempt-sampled-residual`` (only when 1 failed): what 1 left is repaired with 1's plan,
   without planning again; only frames around the findings gain repair boxes.
3. ``attempt-full`` (only when 2 failed or could not run): every frame recognised by OCR.
4. ``attempt-residual`` (only when 3 failed): what 3 left, repaired with 3's plan.

Before attempt 1 renders, a plan with an unknown frame on the audit grid reads the grid in the
source (``_read_ahead``): a frame without a caption box is left unmodified, so a caption the
detector missed there would fail the audit only after a whole render.

"What an attempt left" is its OCR residual lines or, when the OCR audit found none, the
caption-colour components of its colour-flagged frames (``Collaborators.colour_regions``,
which decodes only those frames). Every attempt is audited at the same gates; the first passing
one is accepted, and nothing is accepted when all fail. A healing attempt (2, 4) is the hook to
extend (10-25): add finding kinds to ``_left`` rather than new attempts beside it.
Each attempt keeps its own directory and nothing is overwritten.
The receipt states that regions came from sampling and that quality is not approved.
"""

import copy
import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from replay.caption_io import FrameObservation
from replay.subtitle_colour_residual import GATE, flagged
from replay.subtitle_region_fill import Region
from replay.subtitle_repair_audit import (
    MIN_CONFIDENCE,
    Residual,
    audit_indices,
    residual_lines,
    unplanned_lines,
)

FULL_STRIDE = 1
AUDIT_STRIDE = 5
# How much two reads of one label must overlap to be the same place (a still label drifts <1 px).
SAME_PLACE_IOU = 0.5


@dataclass(frozen=True, slots=True)
class Collaborators:
    """Injectable work: planning, rendering and auditing of one attempt."""

    plan: Callable[[int, Path], dict[str, object]]
    render: Callable[[dict[str, object], Path], Path]
    audit: Callable[[Path, Sequence[int]], Mapping[int, FrameObservation]]
    colour: Callable[[dict[str, object], Path, Sequence[int]], Sequence[int]] | None = None
    caption_coloured: Callable[[Sequence[Residual]], Sequence[bool]] | None = None
    # Registers the residual lines a failed full attempt left, as repair boxes for one more try.
    residual: Callable[[Sequence[Residual], int], None] | None = None
    # The residual caption-colour components of the given (colour-flagged) frames, as lines.
    colour_regions: (
        Callable[[dict[str, object], Path, Sequence[int]], Sequence[Residual]] | None
    ) = None
    # Whether an audited line (frame, line index) is interface text, never a caption residual:
    # moving (``subtitle_profile.audited_interface``) or a still label misread below the floor
    # (``subtitle_profile.still_label_reads``), with the profile's vocabulary.
    moving_interface: Callable[[Mapping[int, FrameObservation], int, int], bool] | None = None
    # Which below-floor OCR lines are caption-styled in the source (an unread caption).
    styled_caption: Callable[[Sequence[Residual]], Sequence[bool]] | None = None
    # Decisions the collaborators measured (the caption style), recorded in the receipt.
    notes: Callable[[], Mapping[str, object]] | None = None
    # The audit's OCR of the given frames in the source, before anything renders (the attempt's
    # directory holds its evidence).
    source_read: Callable[[Path, Sequence[int]], Mapping[int, FrameObservation]] | None = None
    # Unchanged caption-colour pixels per audited frame that fail an attempt: GATE where the
    # captions are pink-outlined, None where the probe finds none (pink is scene colour there, so
    # it cannot judge; ``subtitle_sampled_job.residual_gate``). Last, so the positional arguments
    # keep their order.
    colour_gate: int | None = GATE


@dataclass(frozen=True, slots=True)
class Attempt:
    """One attempt's receipt row, with the plan it rendered (as planned) and its video."""

    row: dict[str, object]
    plan: dict[str, object]
    video: Path


def _regions(plan: Mapping[str, object]) -> list[Region | None]:
    frames = plan["frames"]
    if not isinstance(frames, list):
        raise ValueError("Admission lacks per-frame entries")
    regions: list[Region | None] = []
    for entry in frames:
        box = entry.get("region") if isinstance(entry, dict) else None
        if isinstance(box, dict):
            regions.append((box["x"], box["y"], box["x"] + box["width"], box["y"] + box["height"]))
        else:
            regions.append(None)
    return regions


def _stacked(region: Region) -> Region:
    """The region with its own height added above and below it.

    A caption block taller than the profiled band stacks its extra lines there; only
    caption-coloured lines among them fail the audit, so scene text beside it stays interface.
    """
    left, top, right, bottom = region
    return left, top - (bottom - top), right, bottom + (bottom - top)


def _timed[T](checks: dict[str, float], name: str, work: Callable[[], T]) -> T:
    """``work``'s result; its wall time adds to ``checks[name]``."""
    started = time.monotonic()
    try:
        return work()
    finally:
        checks[name] = round(checks.get(name, 0.0) + time.monotonic() - started, 3)


def _judged(
    observed: Mapping[int, FrameObservation],
    regions: Sequence[Region | None],
    tools: Collaborators,
    checks: dict[str, float],
) -> tuple[tuple[Residual, ...], list[Residual]]:
    """The audit's rules over its reads: the residual lines and what they left out as interface."""

    def timed[T](name: str, work: Callable[[], T]) -> T:
        return _timed(checks, name, work)

    stacked = [None if box is None else _stacked(box) for box in regions]
    residuals = residual_lines(observed, stacked)
    if tools.styled_caption is not None:
        # OCR reads a caption left on a busy background with low confidence, and a caption the plan
        # never saw (above the learned band, or on a frame the plan left without a region) lies
        # outside every search region: such a line counts too when its source is caption-styled
        # (an unread or unplanned caption must not pass the audit).
        low = [
            item
            for item in residual_lines(observed, stacked, minimum_confidence=0.0)
            if item.confidence < MIN_CONFIDENCE
        ]
        low += unplanned_lines(observed, stacked)
        if low:
            rule = tools.styled_caption
            styled = timed("styledCaption", lambda: rule(low))
            residuals = (
                *residuals,
                *(item for item, keep in zip(low, styled, strict=True) if keep),
            )
    interface: list[Residual] = []
    if tools.moving_interface is not None and residuals:
        rule_moving = tools.moving_interface
        moving = timed(
            "interface", lambda: [_moving(item, observed, rule_moving) for item in residuals]
        )
        interface = [item for item, flag in zip(residuals, moving, strict=True) if flag]
        residuals = tuple(item for item, flag in zip(residuals, moving, strict=True) if not flag)
    if interface and residuals:
        # The same text at the same place cannot be interface at one frame and a caption at
        # another (2026-11-22: the quiz word passed the caption-colour rule on the one frame where
        # the animated answer's pink crossed its box, and failed its chunk on every attempt). A
        # still label drifts under a pixel between reads, so the place is a tolerance rather than
        # equality (2026-11-22: the stream's own "Hinoki" label was interface at frame 765 and a
        # caption residual at 760, and failed its chunk on all five attempts).
        places = [(item.text, item.box) for item in interface]
        same = {
            id(item)
            for item in residuals
            if any(item.text == text and _same_place(item.box, box) for text, box in places)
        }
        if same:
            interface += [item for item in residuals if id(item) in same]
            residuals = tuple(item for item in residuals if id(item) not in same)
    if tools.caption_coloured is not None and residuals:
        rule_coloured = tools.caption_coloured
        kept_lines = residuals
        flags = timed("captionColoured", lambda: rule_coloured(kept_lines))
        interface += [item for item, coloured in zip(residuals, flags, strict=True) if not coloured]
        residuals = tuple(item for item, coloured in zip(residuals, flags, strict=True) if coloured)
    return residuals, interface


def _read_ahead(
    plan: Mapping[str, object], directory: Path, tools: Collaborators, audit_stride: int
) -> dict[str, object] | None:
    """Repair boxes, before the first render, for what the plan's unknown frames show in the source.

    The detector missing a caption leaves its frames unknown, hence unmodified, and only the audit
    of a whole render finds the lines; the next attempt then renders the chunk again with them
    (2026-11-06: 266 of 287 chunks with an unknown frame failed so, against 57 of 561 without). A
    chunk without an unknown frame on the audit grid reads nothing. The audit's own rules judge the
    reads, and the boxes of the lines on unknown frames join the plan as a failed attempt's would;
    the attempt is still audited. The frames the plan does repair are left to that audit.
    """
    read, residual = tools.source_read, tools.residual
    if read is None or residual is None:
        return None
    regions = _regions(plan)
    indices = audit_indices(len(regions), audit_stride)
    frames = plan["frames"]
    unknown = {
        index
        for index in indices
        if isinstance(frames, list)
        and isinstance(frames[index], dict)
        and frames[index].get("classification") == "unknown"
    }
    if not unknown:
        return None
    checks: dict[str, float] = {}
    observed = _timed(checks, "ocr", lambda: read(directory, indices))
    lines = [item for item in _judged(observed, regions, tools, checks)[0] if item.frame in unknown]
    if lines:
        _timed(checks, "persistence", lambda: residual(lines, audit_stride))
    return {
        "unknownFrames": len(unknown),
        "seconds": checks,
        "lines": [_residual(item) for item in lines],
    }


def _attempt(
    stride: int,
    directory: Path,
    tools: Collaborators,
    audit_stride: int,
    planned: dict[str, object] | None = None,
) -> Attempt:
    """Plan (or reuse ``planned``), render and audit one attempt."""
    directory.mkdir(mode=0o700)
    marks = [time.monotonic()]
    plan = tools.plan(stride, directory) if planned is None else copy.deepcopy(planned)
    kept = copy.deepcopy(plan)  # rendering may widen the plan's regions in place
    # Only the first plan: full OCR read every frame, and a healing attempt knows what was left.
    read = None if planned is not None or stride == FULL_STRIDE else _read_ahead(
        plan, directory, tools, audit_stride
    )  # fmt: skip
    marks.append(time.monotonic())
    video = tools.render(plan, directory)
    marks.append(time.monotonic())
    regions = _regions(plan)
    indices = audit_indices(len(regions), audit_stride)
    # Wall time of each audit check (the OCR, then the rules over its reads): what the audit costs.
    checks: dict[str, float] = {}
    observed = _timed(checks, "ocr", lambda: tools.audit(video, indices))
    residuals, interface = _judged(observed, regions, tools, checks)
    gate = tools.colour
    counts: Sequence[int] = (
        () if gate is None else _timed(checks, "colourGate", lambda: gate(plan, video, indices))
    )
    marks.append(time.monotonic())
    over = flagged(counts, gate=tools.colour_gate)
    row: dict[str, object] = {
        "stride": stride,
        "directory": directory.name,
        "video": video.name,
        "sampling": plan.get("sampling"),
        "stageSeconds": plan.get("stageSeconds"),
        # Wall time of plan, render and audit (with the colour gate): where a chunk's time goes.
        "phaseSeconds": dict(
            zip(
                ("plan", "render", "audit"),
                (round(b - a, 3) for a, b in pairwise(marks)),
                strict=True,
            )
        ),
        "auditSeconds": checks,
        "auditStride": audit_stride,
        "auditedFrames": len(observed),
        "residualLines": [_residual(item) for item in residuals],
        "interfaceText": [_residual(item) for item in interface],
        "colourResidual": None
        if tools.colour is None
        else {
            "gate": tools.colour_gate,
            "flaggedFrames": [indices[i] for i in over],
            "maximum": max(counts, default=0),
        },
        "passed": not residuals and not over,
        "replanned": planned is None,
    }
    if read is not None:
        row["planRead"] = read
    return Attempt(row, kept, video)


def _moving(
    item: Residual,
    observed: Mapping[int, FrameObservation],
    rule: Callable[[Mapping[int, FrameObservation], int, int], bool],
) -> bool:
    """The residual is the line of its frame that the rule calls moving interface text."""
    frame = observed.get(item.frame)
    if frame is None:
        return False
    return any(
        line.text == item.text
        and item.box == (line.rectangle.x, line.rectangle.y, line.rectangle.width,
                         line.rectangle.height)
        and rule(observed, item.frame, index)
        for index, line in enumerate(frame.detections)
    )  # fmt: skip


def _same_place(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    """Two reads of one place: boxes that mostly overlap (a still label drifts under a pixel)."""
    if left is None or right is None:
        return left is right
    lx, ly, lw, lh = left
    rx, ry, rw, rh = right
    overlap_w = min(lx + lw, rx + rw) - max(lx, rx)
    overlap_h = min(ly + lh, ry + rh) - max(ly, ry)
    if overlap_w <= 0 or overlap_h <= 0:
        return False
    overlap = overlap_w * overlap_h
    union = lw * lh + rw * rh - overlap
    return bool(union > 0 and overlap / union >= SAME_PLACE_IOU)


def _residual(item: Residual) -> dict[str, object]:
    return {
        "frame": item.frame,
        "text": item.text,
        "confidence": item.confidence,
        "box": None if item.box is None else list(item.box),
    }


def _left(last: Attempt, tools: Collaborators) -> list[Residual]:
    """What a failed attempt left: its OCR residual lines, else its colour-flagged components."""
    left = _residuals(last.row)
    over = _flagged_frames(last.row)
    if not left and over and tools.colour_regions is not None:
        started = time.monotonic()
        left = list(tools.colour_regions(last.plan, last.video, over))
        seconds = last.row["auditSeconds"]
        if isinstance(seconds, dict):
            seconds["colourRegions"] = round(time.monotonic() - started, 3)
        # Kept in the receipt: the learning store holds them as candidates (cleanup_learning).
        last.row["colourRegions"] = [_residual(item) for item in left]
    return left


def _blocking(tried: Sequence[Attempt]) -> list[Residual]:
    """The lines every attempt left as a caption residual: why the chunk cannot pass.

    A repair that cannot remove a line leaves it in every attempt's residuals, so the chunk
    reports what blocks it instead of only failing (2026-11-22: a still label the rules judged
    interface on one frame only failed five attempts with nothing to say about it).
    """
    if len(tried) < 2:
        return _residuals(tried[0].row)
    first = _residuals(tried[0].row)
    return [
        item
        for item in first
        if all(
            any(
                other.text == item.text and _same_place(other.box, item.box)
                for other in _residuals(attempt.row)
            )
            for attempt in tried[1:]
        )
    ]


def _heal(tried: list[Attempt], directory: Path, tools: Collaborators, audit_stride: int) -> None:
    """When the last attempt failed, repair what it left with its own plan, once, and audit it."""
    last = tried[-1]
    if last.row["passed"] or tools.residual is None:
        return
    left = _left(last, tools)
    if not left:
        return
    # The audit found what the plan missed (a glyph neither detector nor colour key covered).
    tools.residual(left, audit_stride)
    stride = int(str(last.row["stride"]))
    tried.append(_attempt(stride, directory, tools, audit_stride, last.plan))


def _flagged_frames(attempt: Mapping[str, object]) -> list[int]:
    colour = attempt["colourResidual"]
    frames = colour.get("flaggedFrames") if isinstance(colour, dict) else None
    return [int(frame) for frame in frames] if isinstance(frames, list) else []


def _residuals(attempt: Mapping[str, object]) -> list[Residual]:
    lines = attempt["residualLines"]
    if not isinstance(lines, list):
        raise ValueError("Attempt lacks residual lines")
    return [
        Residual(int(line["frame"]), str(line["text"]), float(line["confidence"]),
                 (float(box[0]), float(box[1]), float(box[2]), float(box[3])))
        for line in lines
        if isinstance(line, dict) and isinstance(box := line.get("box"), list)
    ]  # fmt: skip


def run(
    output: Path,
    tools: Collaborators,
    *,
    stride: int = 6,
    audit_stride: int = AUDIT_STRIDE,
    pins: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Run the attempts in the module's order until one passes its audit; write the receipt."""
    if stride <= FULL_STRIDE or audit_stride < 1:
        raise ValueError("Sampled stride must exceed 1 and the audit stride must be positive")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    tried = [_attempt(stride, output / "attempt-sampled", tools, audit_stride)]
    _heal(tried, output / "attempt-sampled-residual", tools, audit_stride)
    if not tried[-1].row["passed"]:
        tried.append(_attempt(FULL_STRIDE, output / "attempt-full", tools, audit_stride))
        before = len(tried)
        _heal(tried, output / "attempt-residual", tools, audit_stride)
        if len(tried) > before and not tried[-1].row["passed"]:
            # The last attempt's own colour finding had no box before it ran, so heal it once more
            # (2026-11-22: a chunk kept 45 pink pixels and failed as if nothing were left to
            # repair).
            _heal(tried, output / "attempt-residual-colour", tools, audit_stride)
    attempts = [item.row for item in tried]
    accepted = next((item for item in reversed(attempts) if item["passed"]), None)
    receipt: dict[str, object] = {
        "version": 1,
        "kind": "sampled-ocr-repair-chunk",
        "attempts": attempts,
        "accepted": None if accepted is None else accepted["directory"],
        "escalated": len(attempts) > 1,
        "regionsFromSampling": True,
        "pins": dict(pins or {}),
        "qualityApproved": False,
        "deliveryComplete": False,
        **({} if tools.notes is None else dict(tools.notes())),
    }
    destination = output / "chunk-receipt.json"
    if accepted is None:
        # Why this chunk cannot pass, in the receipt rather than only in the failure message.
        receipt["blockingLines"] = [_residual(item) for item in _blocking(tried)]
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(receipt, stream, indent=2, sort_keys=True)
    if accepted is None:
        raise ValueError("Audit failed after escalation; receipt retained, nothing accepted")
    return receipt
