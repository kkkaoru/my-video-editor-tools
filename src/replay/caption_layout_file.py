"""A delivery's caption position: where live-drawn captions go, as an editable intent.

``<movie stem>.caption-layout.json`` beside the delivery movie names a kind of position (the
plan's own, above the face, bottom, top or centre) plus a pixel offset; the user, an agent
(``python -m replay.caption_position``) or a viewer edits it, and the web viewer, the Mac
TranscriptViewer and caption-burn resolve it with the same rule (``resolve``, specified in
``docs/caption-plan.md``). Without the file every title stays where the plan puts it.

The title box is computed from the style font's em metrics, as ``caption_fixed_y_job``'s
envelope: its top is the 24 px padding plus Noto Sans JP's 1.16 em ascender above the first
baseline, its height one line's native measurement (150 px at the calibrated 82.9558 pt) plus
1.448 em (the line advance) a further line, so every implementation gets it without measuring
glyphs. The defaults reproduce the burned
placement: above the face by the 60 px clearance, inside a 120 px margin, with one face
(``faceCount == 1``) scoring at least 0.5, held across an unobserved title only from both sides
within 150 px (``replay.caption_fixed_y.person_top_with_hold``).
"""

import json
import math
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path

from replay import caption_faces, caption_plan, caption_safe_zone
from replay.caption_fixed_y import UnknownPerson, person_top_with_hold
from replay.caption_plan import read_json, real, rows
from replay.core import ReplayError, write_private_text
from replay.fcp_tracking_caption import TrackingPosition
from replay.recordings import record

VERSION = 1
SUFFIX = ".caption-layout.json"
MODES = ("plan", "aboveFace", "bottom", "top", "center")
DEFAULTS: dict[str, float] = {
    "offsetX": 0.0, "offsetY": 0.0, "margin": 120.0, "faceGap": 60.0, "minScore": 0.5,
    "maxDrift": 150.0,
}  # fmt: skip
NON_NEGATIVE = frozenset({"margin", "faceGap", "maxDrift"})
EM_ASCENT, EM_ADVANCE = 1.16, 1.448
# One line's native measurement at the style-20 calibration: 150 px at 82.95580110497238 pt.
EM_LINE_HEIGHT = 150 / 82.95580110497238
PADDING = 24.0
SPEAKERS_VERSION = 2  # per-speaker options (``docs/caption-plan.md`` "Multiple speakers")
STACK_GAP = 12.0  # between stacked titles, as ``speaker_subtitles._LaneStack``
ICON_HEIGHT, ICON_GAP, ICON_RING = 0.08, 0.02, 4 / 150  # speaker icons, of the canvas height


def options(value: dict[str, object]) -> None:
    """A layout's (or one speaker's) mode and numbers, each in range when given."""
    if "mode" in value and value["mode"] not in MODES:
        raise ReplayError(f"A caption layout mode is one of {', '.join(MODES)}")
    for key in set(value) & set(DEFAULTS):
        number = real(value[key], key)
        if key in NON_NEGATIVE and number < 0 or key == "minScore" and not 0 <= number <= 1:
            raise ReplayError(f"Caption layout {key} is out of range")


def validate(value: object) -> dict[str, object]:
    """A version-1 layout (a mode and optional numbers; absent ones take ``DEFAULTS``), or a
    version-2 one that may also give a speaker its own options (``speakers``)."""
    layout = record(value)
    version = layout.get("version")
    keys = {"version", "mode", *DEFAULTS} | ({"speakers"} if version == SPEAKERS_VERSION else set())
    if not {"version", "mode"} <= set(layout) <= keys:
        raise ReplayError(f"A caption layout has version, mode and {', '.join(DEFAULTS)}")
    if version not in (VERSION, SPEAKERS_VERSION):
        raise ReplayError("A caption layout is version 1 or 2")
    options(layout)
    for speaker, given in record(layout.get("speakers", {})).items():
        entry = record(given)
        if not set(entry) <= {"mode", *DEFAULTS}:
            raise ReplayError(
                f"Caption layout speaker {speaker!r} has mode and {', '.join(DEFAULTS)}"
            )
        options(entry)
    return layout


def path(movie: Path) -> Path:
    return movie.with_name(f"{movie.stem}{SUFFIX}")


def read(movie: Path) -> dict[str, object]:
    """The movie's layout, or the plan's own position when it has none."""
    target = path(movie)
    if not target.is_file():
        return {"version": VERSION, "mode": "plan"}
    return validate(json.loads(target.read_text(encoding="utf-8")))


def write(layout: dict[str, object], movie: Path) -> Path:
    """Replace the movie's layout atomically."""
    target = path(movie)
    write_private_text(target, json.dumps(validate(layout), indent=1) + "\n")
    return target


def settings(layout: dict[str, object]) -> dict[str, float]:
    return {key: real(layout.get(key, default), key) for key, default in DEFAULTS.items()}


def bands(plan: dict[str, object]) -> dict[str, tuple[float, float]]:
    """Each speaker's horizontal band: split at the midpoints between neighbouring lane
    centres (a midpoint belongs to the right band), the outer bands open-ended."""
    width = float(str(plan["width"]))
    lanes = sorted(
        (width / 2 + real(item.get("faceLaneX", item["laneX"]), "faceLaneX"), str(item["id"]))
        for item in rows(plan.get("speakers", []), "speakers")
    )
    edges = [(left[0] + right[0]) / 2 for left, right in zip(lanes, lanes[1:], strict=False)]
    lows, highs = [-math.inf, *edges], [*edges, math.inf]
    return {lane[1]: (low, high) for lane, low, high in zip(lanes, lows, highs, strict=False)}


def face_tops(
    faces: dict[str, object] | None, min_score: float, band: tuple[float, float] | None = None
) -> list[TrackingPosition]:
    """The face-top observations a title may use, its time the delivery frame.

    Version-1 faces: one face scoring at least ``min_score``. Version-2 faces: with a speaker's
    ``band``, exactly one face scoring that much centred in the band; without, exactly one face
    in the sample, scoring that much."""
    if faces is None:
        return []
    tops = []
    for sample in rows(faces["samples"], "samples"):
        if faces["version"] == caption_faces.VERSION:
            found = sample["box"]
            single = [found] if sample["faceCount"] == 1 and isinstance(found, dict) else []
        else:
            boxes = rows(sample["boxes"], "boxes")
            single = boxes if band is None and len(boxes) == 1 else []
            if band is not None:
                single = [
                    item for item in boxes
                    if real(item["score"], "score") >= min_score
                    and band[0] <= real(item["x"], "x") + real(item["w"], "w") / 2 < band[1]
                ]  # fmt: skip
        if len(single) == 1 and real(single[0]["score"], "score") >= min_score:
            frame = Fraction(int(str(sample["frame"])))
            found = record(single[0])
            tops.append(TrackingPosition(frame, real(found["x"], "x"), real(found["y"], "y")))
    return tops


def estimated_block_width(title: Mapping[str, object], style: Mapping[str, object]) -> float:
    """``CaptionPlacement.estimatedBlockWidth``: the widest line at 0.6 em per ASCII character,
    0.5 em per half-width form and 1 em per other character, with the rim on both sides."""
    widest = max(
        sum(0.6 if c.isascii() else 0.5 if "\uff61" <= c <= "\uffdc" else 1.0 for c in line)
        for line in str(title["text"]).split("\n")
    )
    return widest * real(style["fontSize"], "fontSize") + 2 * (real(style["rim"], "rim") + 2)


def inside_safe_zone(x: float, title: Mapping[str, object], plan: Mapping[str, object]) -> float:
    """``CaptionPlacement.insideSafeZone``: a centred title's block between the plan's margins,
    in the middle of them when it is wider than they leave; no margins change nothing."""
    if "safeLeft" not in plan or "alignment" in title:
        return x
    width = real(plan["width"], "width")
    low = real(plan["safeLeft"], "safeLeft") - width / 2
    high = width / 2 - real(plan["safeRight"], "safeRight")
    block = estimated_block_width(title, record(title.get("style", plan["style"])))
    return (
        (low + high) / 2 if high - low <= block else max(low + block / 2, min(x, high - block / 2))
    )


def vertical_margins(plan: Mapping[str, object]) -> tuple[float, float]:
    """The plan's top and bottom margins, or this frame size's where it has none."""
    default = caption_safe_zone.safe_vertical(int(real(plan["height"], "height")))
    return (
        real(plan["safeTop"], "safeTop") if "safeTop" in plan else float(default[0]),
        real(plan["safeBottom"], "safeBottom") if "safeBottom" in plan else float(default[1]),
    )


def stack_group(title: dict[str, object]) -> str:
    """The titles a version-2 plan's title stacks with: the unassigned ones, or the titles at its
    x (speakers sharing one place show together when their times overlap, user 2026-11-14; a
    title clear of them stays where it is)."""
    if title.get("speaker") is None:
        return ""
    return f"x{real(title['x'], 'x')}"


def icon_reach(
    plan: dict[str, object], title: dict[str, object], top: float, box: float
) -> tuple[float, float]:
    """How far the icon span over a title's start reaches above and below the title's plan box: a
    span moves with its title (``CaptionIconSpan.following``), so stacking keeps the icons, and
    the names under them, clear as well."""
    start = int(str(title["startFrame"]))
    for span in rows(plan.get(caption_plan.ICON_SPANS, []), caption_plan.ICON_SPANS):
        if span["speaker"] == title.get("speaker") and (
            int(str(span["startFrame"])) <= start < int(str(span["endFrame"]))
        ):
            _, y, _, h = caption_plan.icon_box(span["box"])
            return max(0.0, top - y), max(0.0, y + h - top - box)
    return 0.0, 0.0


def stacked(
    titles: list[dict[str, object]], placed: list[float], boxes: list[float],
    groups: list[str | None], canvas: float, reach: list[tuple[float, float]],
) -> list[float]:  # fmt: skip
    """Titles of a version-2 plan stacked in their group (``stack_group``) where they overlap in
    time (``speaker_subtitles._LaneStack``), each as its box with its icon's ``reach``: of its
    own bottom and those just above and just below each active title, each takes the nearest to
    its own (the higher on a tie) that clears every active title by ``STACK_GAP`` and stays on
    the canvas; else the highest that clears them; no clamp after."""
    result = list(placed)
    active: list[tuple[float, float, int, str]] = []  # top, bottom, endFrame, group
    for index, title in enumerate(titles):
        group = groups[index]
        if group is None:
            continue
        above, below = reach[index]
        start, height = int(str(title["startFrame"])), boxes[index] + above + below
        live = [item for item in active if item[2] > start and item[3] == group]
        own = placed[index] + boxes[index] + below
        candidates = {own, *(item[0] - STACK_GAP for item in live),
                      *(item[1] + STACK_GAP + height for item in live)}  # fmt: skip
        clear = [candidate for candidate in candidates
                 if all(candidate <= item[0] - STACK_GAP
                        or candidate - height >= item[1] + STACK_GAP for item in live)]  # fmt: skip
        shown = [candidate for candidate in clear if height <= candidate <= canvas]
        bottom = (min(shown, key=lambda candidate: (abs(candidate - own), candidate)) if shown
                  else min(clear))  # fmt: skip
        result[index] = bottom - below - boxes[index]
        active.append((bottom - height, bottom, int(str(title["endFrame"])), group))
    return result


def resolve(
    plan: dict[str, object], layout: dict[str, object], faces: dict[str, object] | None
) -> list[dict[str, object]]:
    """Every title's resolved Motion position and the basis its vertical position came from."""
    caption_plan.validate(plan)
    validate(layout)
    own = record(layout.get("speakers", {}))
    lanes = bands(plan)
    if not set(own) <= set(lanes):
        raise ReplayError("The caption layout names a speaker the plan does not have")
    if faces is not None:
        caption_faces.validate(faces)
        if (faces["width"], faces["height"]) != (plan["width"], plan["height"]):
            raise ReplayError("The face track is not on the plan's canvas")
    width, height = float(str(plan["width"])), float(str(plan["height"]))
    top_margin, bottom_margin = vertical_margins(plan)
    common = record(plan["style"])
    observed: dict[tuple[object, float], tuple[list[TrackingPosition], list[Fraction]]] = {}
    titles = rows(plan["titles"], "titles")
    placed: list[float] = []
    boxes: list[float] = []
    groups: list[str | None] = []
    reach: list[tuple[float, float]] = []
    resolved: list[dict[str, object]] = []
    for title in titles:
        speaker = title.get("speaker") if lanes else None
        given = {**layout, **record(own.get(str(speaker), {}))}
        mode, values = given["mode"], settings(given)
        size = real(record(title.get("style", common))["fontSize"], "fontSize")
        lines = str(title["text"]).count("\n") + 1
        baseline = height / 2 - real(title["y"], "y")
        top = baseline - PADDING - EM_ASCENT * size
        box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
        margin, basis = values["margin"], "mode"
        if mode == "plan":
            basis, place = "plan", top
        elif mode == "top":
            place = margin
        elif mode == "bottom":
            place = height - margin - box
        elif mode == "center":
            place = (height - box) / 2
        else:
            band = (
                lanes[str(speaker)]
                if speaker is not None
                and faces is not None
                and faces["version"] != caption_faces.VERSION
                else None
            )
            key = (band, values["minScore"])
            if key not in observed:
                tops = face_tops(faces, values["minScore"], band)
                observed[key] = (tops, [item.time for item in tops])
            try:
                face = person_top_with_hold(
                    observed[key][0], Fraction(int(str(title["startFrame"]))),
                    Fraction(int(str(title["endFrame"]))),
                    maximum_drift=values["maxDrift"], times=observed[key][1],
                )  # fmt: skip
                basis = "held" if face.held else "face"
                place = max(margin, min(height - margin, face.top - values["faceGap"]) - box)
            except UnknownPerson:
                basis, place = "plan", top
        placed.append(max(top_margin, min(place + values["offsetY"], height - bottom_margin - box)))
        boxes.append(box)
        groups.append(stack_group(title))
        reach.append(icon_reach(plan, title, top, box))
        x = inside_safe_zone(
            max(-width / 2, min(real(title["x"], "x") + values["offsetX"], width / 2)), title, plan
        )
        resolved.append({"x": x, "basis": basis, "size": size})
    final = stacked(titles, placed, boxes, groups, height, reach) if lanes else placed
    return [
        {"x": item["x"], "basis": item["basis"],
         "y": height / 2 - (bottom + PADDING + EM_ASCENT * float(str(item["size"])))}
        for item, bottom in zip(resolved, final, strict=True)
    ]  # fmt: skip


def speaker_icons(plan: dict[str, object]) -> list[dict[str, object]]:
    """The squares of a version-2 plan's speaker icons (canvas pixels, top-left origin); a speaker
    with ``iconBox`` takes that box instead."""
    width, height = int(str(plan["width"])), int(str(plan["height"]))
    size = math.floor(ICON_HEIGHT * height + 0.5)
    ring = max(2, math.floor(size * ICON_RING + 0.5))
    y = height - math.floor(ICON_GAP * height + 0.5) - size
    return [
        boxed(caption_plan.icon_box(item[caption_plan.ICON_BOX]), str(item["id"]))
        if caption_plan.ICON_BOX in item else
        {"id": item["id"],
         "x": max(0, min(math.floor(width / 2 + real(item["laneX"], "laneX") - size / 2 + 0.5),
                         width - size)),
         "y": y, "size": size, "ring": ring}
        for item in rows(caption_plan.validate(plan).get("speakers", []), "speakers")
        if "icon" in item
    ]  # fmt: skip


def boxed(box: list[int], speaker: str) -> dict[str, object]:
    """An ``iconBox`` icon: its file drawn as it is, no disc or ring (``height`` marks it)."""
    x, y, width, height = box
    return {"id": speaker, "x": x, "y": y, "size": width, "height": height, "ring": 0}


def read_plan(movie: Path) -> dict[str, object]:
    """The plan beside ``movie``, validated."""
    return read_json(movie.with_name(f"{movie.stem}{caption_plan.SUFFIX}"))


def resolve_movie(movie: Path) -> list[dict[str, object]]:
    """The titles of the plan beside ``movie`` under its layout and face track."""
    return resolve(read_plan(movie), read(movie), caption_faces.read(movie))


def escapes(
    plan: dict[str, object], layout: dict[str, object] | None = None,
    faces: dict[str, object] | None = None,
) -> list[dict[str, object]]:  # fmt: skip
    """The resolved titles whose block leaves the plan's safe margins, each as its frames, text,
    box and the edges it crosses. ``resolve`` keeps every block between the top and bottom margin
    and, when the plan has them, the side ones; this reports any that still do not fit."""
    width, height = real(plan["width"], "width"), real(plan["height"], "height")
    top_margin, bottom_margin = vertical_margins(plan)
    common = record(plan["style"])
    found: list[dict[str, object]] = []
    resolved = resolve(plan, layout or {}, faces)
    for title, placed in zip(rows(plan["titles"], "titles"), resolved, strict=True):
        style = record(title.get("style", common))
        size = real(style["fontSize"], "fontSize")
        lines = str(title["text"]).count("\n") + 1
        box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
        block = estimated_block_width(title, style)
        top = height / 2 - real(placed["y"], "y") - PADDING - EM_ASCENT * size
        centre = width / 2 + real(placed["x"], "x")
        edges = {"left": centre - block / 2, "right": centre + block / 2,
                 "top": top, "bottom": top + box}  # fmt: skip
        limits = {
            "top": top_margin, "bottom": height - bottom_margin,
            "left": real(plan["safeLeft"], "safeLeft") if "safeLeft" in plan else 0.0,
            "right": width - real(plan["safeRight"], "safeRight") if "safeRight" in plan else width,
        }  # fmt: skip
        # A block wider or taller than the margins leave is centred there by every reader; only a
        # block that would fit is a placement that escaped.
        fits = {"left": block <= limits["right"] - limits["left"],
                "top": box <= limits["bottom"] - limits["top"]}  # fmt: skip
        crossed = [
            side for side in ("left", "right", "top", "bottom")
            if fits["top" if side in ("top", "bottom") else "left"]
            and (edges[side] < limits[side] if side in ("left", "top") else
                 edges[side] > limits[side])
        ]  # fmt: skip
        if crossed:
            found.append(
                {"startFrame": title["startFrame"], "endFrame": title["endFrame"],
                 "text": title["text"], "crossed": crossed, **edges})  # fmt: skip
    return found
