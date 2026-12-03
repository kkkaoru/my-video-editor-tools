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
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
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
# A stack shrinks to fit the safe band, but never below this: a factor of 0 made the style's
# fontSize zero, which is not a style at all, so the whole placement was refused and every row
# fell back to its raw plan coordinate (measured 2026-12-01).
MIN_STACK_SCALE = 0.35
ICON_HEIGHT, ICON_GAP, ICON_RING = 0.08, 0.03, 4 / 150  # speaker icons, of the canvas height
SLACK = 0.5  # pixels: two rectangles closer than this do not draw over one another
# Canvas pixels between an icon and its live name, at an icon 160 px wide
# (``CaptionSpeakerIcons.labelGap``).
LABEL_GAP = 6.0 / 160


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
    ``band``, exactly one face scoring that much centred in the band; a band holding no such face
    (speakers separated by hand can share one lane) leaves the highest face on the canvas;
    without a band, exactly one face in the sample, scoring that much. A box touching the canvas
    top is a face clipped by the frame: no caption fits above it, so it never anchors."""
    if faces is None:
        return []
    tops = []
    for sample in rows(faces["samples"], "samples"):
        if faces["version"] == caption_faces.VERSION:
            found = sample["box"]
            single = [found] if sample["faceCount"] == 1 and isinstance(found, dict) else []
        else:
            boxes = [
                item for item in rows(sample["boxes"], "boxes") if real(item["y"], "y") > 0
            ]  # fmt: skip
            single = boxes if band is None and len(boxes) == 1 else []
            if band is not None:
                inside = [
                    item for item in boxes
                    if real(item["score"], "score") >= min_score
                    and band[0] <= real(item["x"], "x") + real(item["w"], "w") / 2 < band[1]
                ]  # fmt: skip
                if not inside:
                    scored = [item for item in boxes if real(item["score"], "score") >= min_score]
                    inside = [min(scored, key=lambda item: real(item["y"], "y"))] if scored else []
                single = inside
        if len(single) == 1 and real(single[0]["score"], "score") >= min_score:
            frame = Fraction(int(str(sample["frame"])))
            found = record(single[0])
            tops.append(
                TrackingPosition(
                    frame, real(found["x"], "x"), real(found["y"], "y"),
                    real(found["w"], "w"),
                )
            )  # fmt: skip
    return tops


def face_index(
    faces: dict[str, object] | None, min_score: float
) -> dict[int, list[TrackingPosition]]:
    """Every face box scoring ``min_score``, by sampled frame.

    A caption clears a face that is in its way whichever speaker that face belongs to; the
    single-face rule above cannot see the second face on a frame, which left a block drawn
    across 熊童子かすみ's face while it cleared its own speaker's, lower down (measured
    2026-12-01). The index is built once per score: a scan per title stalled the Viewer's main
    queue for 2 s on a 1500-title plan (measured 2026-12-01)."""
    index: dict[int, list[TrackingPosition]] = {}
    if faces is None:
        return index
    for sample in rows(faces["samples"], "samples"):
        if faces["version"] == caption_faces.VERSION:
            boxes = [sample["box"]] if isinstance(sample["box"], dict) else []
        else:
            boxes = rows(sample["boxes"], "boxes")
        frame = int(str(sample["frame"]))
        found = index.setdefault(frame, [])
        for box in boxes:
            item = record(box)
            if real(item["score"], "score") >= min_score and real(item["y"], "y") > 0:
                found.append(
                    TrackingPosition(
                        Fraction(frame), real(item["x"], "x"), real(item["y"], "y"),
                        real(item["w"], "w"),
                    )
                )  # fmt: skip
    return index


def faces_in_the_way(
    index: dict[int, list[TrackingPosition]], frames: list[int], left: float, right: float,
    start: int, end: int,
) -> list[TrackingPosition]:  # fmt: skip
    """The faces overlapping ``[left, right)`` at the frames of ``[start, end]``, or at the
    nearest frame either side when that range holds none (the hold ``person_top_with_hold``
    applies)."""
    low, high = bisect_left(frames, start), bisect_right(frames, end)
    picked = [
        item for frame in frames[low:high] for item in index[frame]
        if item.x < right and item.x + item.width > left
    ]  # fmt: skip
    if not picked and low > 0 and high < len(frames):
        picked = [
            item for frame in (frames[low - 1], frames[high]) for item in index[frame]
            if item.x < right and item.x + item.width > left
        ]  # fmt: skip
    return picked


def estimated_block_width(title: Mapping[str, object], style: Mapping[str, object]) -> float:
    """``CaptionPlacement.estimatedBlockWidth``: the widest line at 0.6 em per ASCII character,
    0.5 em per half-width form and 1 em per other character, with the rim on both sides."""
    widest = max(
        sum(0.6 if c.isascii() else 0.5 if "\uff61" <= c <= "\uffdc" else 1.0 for c in line)
        for line in str(title["text"]).split("\n")
    )
    return widest * real(style["fontSize"], "fontSize") + 2 * (real(style["rim"], "rim") + 2)


def wrapped(
    text: str, frames: Sequence[int], style: Mapping[str, object], room: float
) -> tuple[str, list[int]]:
    """``text`` wrapped into lines whose estimated block fits ``room`` canvas pixels, with one
    onset frame per character as the plan needs, a line break taking the frame of the character it
    puts first.

    A caption beside its speaker's icon only has the room between that icon and the far margin,
    so a caption wider than it is wrapped there instead of being drawn into the icon or past the
    margin (user, 2026-12-01)."""
    out: list[str] = []
    onsets: list[int] = []
    line = ""
    for index, char in enumerate(text):
        onset = frames[index] if index < len(frames) else 0
        if char == "\n":
            out.append(char)
            onsets.append(onset)
            line = ""
            continue
        if line and estimated_block_width({"text": line + char}, style) > room:
            out.append("\n")
            onsets.append(onset)
            line = ""
        out.append(char)
        onsets.append(onset)
        line += char
    return "".join(out), onsets


def fitted(plan: dict[str, object], title: dict[str, object]) -> dict[str, object]:
    """``title`` with its text wrapped to the room it has: beside its icon, inside the margins.

    A centred block's half must fit both right of the icon the title shows and left of the far
    margin; the narrower of the two is the room its lines are wrapped to, so the icon derived
    from that block's left edge never lands on the words (user, 2026-12-01)."""
    width, height = real(plan["width"], "width"), real(plan["height"], "height")
    left, right = side_margins(plan)
    right = width - right
    icon = icon_box_of(plan, title)
    reach = left + (float(icon[2]) + ICON_GAP * height if icon is not None else 0.0)
    room = right - reach if icon is not None else 2 * min(right - width / 2, width / 2 - reach)
    raw_frames = title.get("graphemeFrames")
    frames = (
        [int(real(frame, "graphemeFrames")) for frame in raw_frames]
        if isinstance(raw_frames, list)
        else []
    )
    text, onsets = wrapped(
        str(title["text"]), frames, record(title.get("style", plan["style"])), room
    )
    return title if text == title["text"] else {**title, "text": text, "graphemeFrames": onsets}


def side_margins(plan: Mapping[str, object]) -> tuple[float, float]:
    """The plan's left and right safe margins, or this frame size's where it has none."""
    default = caption_safe_zone.safe_zone(
        int(real(plan["width"], "width")), int(real(plan["height"], "height"))
    )
    return (
        real(plan["safeLeft"], "safeLeft") if "safeLeft" in plan else float(default[0]),
        real(plan["safeRight"], "safeRight") if "safeRight" in plan else float(default[1]),
    )


def icon_column(plan: Mapping[str, object]) -> float:
    """The one x every speaker icon is drawn at: the plan's left safe margin.

    Every icon in the delivery sits in a single column instead of drifting with each caption's
    width, and each caption's block starts a gap right of that column, so the icon column and the
    caption's left edge are both fixed and computed (user, 2026-12-01)."""
    return side_margins(plan)[0]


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


def icon_span_index(
    plan: Mapping[str, object],
) -> dict[object, list[tuple[int, int, list[int]]]]:
    """Each speaker's icon spans sorted by start frame, built once per plan.

    Reading every span for every title made a 2760-title plan take seconds and left the Viewer's
    main queue blocked past its watchdog limit (measured 2026-12-01)."""
    index: dict[object, list[tuple[int, int, list[int]]]] = {}
    spans = plan.get(caption_plan.ICON_SPANS)
    if isinstance(spans, list):
        for span in spans:
            if isinstance(span, dict):
                index.setdefault(span.get("speaker"), []).append(
                    (
                        int(str(span["startFrame"])),
                        int(str(span["endFrame"])),
                        caption_plan.icon_box(span["box"]),
                    )
                )  # fmt: skip
    for items in index.values():
        items.sort()
    return index


def span_at(
    index: Mapping[object, list[tuple[int, int, list[int]]]], speaker: object, start: int
) -> list[int] | None:
    """The icon box of ``speaker``'s span over ``start``, if one covers it."""
    items = index.get(speaker)
    if not items:
        return None
    at = bisect_right(items, start, key=lambda item: item[0]) - 1
    return items[at][2] if at >= 0 and start < items[at][1] else None


def icon_box_of(
    plan: dict[str, object], title: dict[str, object],
    index: Mapping[object, list[tuple[int, int, list[int]]]] | None = None,
) -> list[int] | None:  # fmt: skip
    """``CaptionPlacement.iconBox``: the icon span over a title's start, else its speaker's box
    when that speaker draws one on every frame."""
    speaker = title.get("speaker")
    if speaker is None:
        return None
    start = int(str(title["startFrame"]))
    if index is not None:
        found = span_at(index, speaker, start)
        if found is not None:
            return found
    spans = plan.get(caption_plan.ICON_SPANS)
    if isinstance(spans, list) and index is None:
        for span in rows(spans, caption_plan.ICON_SPANS):
            if span["speaker"] == speaker and (
                int(str(span["startFrame"])) <= start < int(str(span["endFrame"]))
            ):
                return caption_plan.icon_box(span["box"])
        return None
    for item in rows(plan.get("speakers", []), "speakers"):
        if item["id"] == speaker and caption_plan.ICON_BOX in item:
            return caption_plan.icon_box(item[caption_plan.ICON_BOX])
    return None


def column_icon(plan: dict[str, object]) -> list[int] | None:
    """Any icon box the plan draws: every icon shares one column, so a row clears it whether or
    not its own speaker's span covers that frame (``clear_of_icon``)."""
    for item in rows(plan.get("speakers", []), "speakers"):
        if caption_plan.ICON_BOX in item:
            return caption_plan.icon_box(item[caption_plan.ICON_BOX])
    for span in rows(plan.get(caption_plan.ICON_SPANS, []), caption_plan.ICON_SPANS):
        return caption_plan.icon_box(span["box"])
    return None


def clear_of_icon(
    plan: dict[str, object], title: dict[str, object], x: float,
    index: Mapping[object, list[tuple[int, int, list[int]]]] | None = None,
) -> float:  # fmt: skip
    """``CaptionPlacement.clearOfIcon``: a title's x with its block starting a gap right of the
    icon column, so the caption never meets the icon drawn beside it and every icon shares one x
    (user, 2026-12-01). A row whose own span misses the frame still clears the column: another
    speaker's icon is drawn there, and the row was drawn across it (measured 2026-12-03, the
    viewer's 4WAX 17:05.745). A plan with no icon at all keeps the x it resolved."""
    icon = icon_box_of(plan, title, index) or column_icon(plan)
    if icon is None:
        return x
    gap = ICON_GAP * real(plan["height"], "height")
    block = estimated_block_width(title, record(title.get("style", plan["style"])))
    left = icon_column(plan) + float(icon[2]) + gap
    return left + block / 2 - real(plan["width"], "width") / 2


def icon_reach(
    plan: dict[str, object], title: dict[str, object], top: float, box: float,
    index: Mapping[object, list[tuple[int, int, list[int]]]] | None = None,
    label: Mapping[str, object] | None = None,
) -> tuple[float, float]:  # fmt: skip
    """How far the icon drawn beside a title reaches below its plan box: a title shows the icon
    span over its start, else its speaker's every-frame box (``icon_box_of``), and
    ``CaptionSpeakerIcons.beside`` draws it with its top at the row's top, so it reaches only as
    far below as its own height exceeds the block. Measuring the span's stored absolute box
    instead spent the icon's whole offset from the canvas top on every row and shrank
    three-speaker stacks to the floor (measured 2026-12-01: 1735px reach, row at top 1927 on a
    1920 canvas); reading only spans left a row whose speaker draws an every-frame box with no
    reach at all, so two icons were packed 12 px apart and drawn over one another (measured
    2026-12-03, the viewer's 4WAX 17:05.745)."""
    icon = icon_box_of(plan, title, index)
    if icon is None:
        return (0.0, 0.0)
    return 0.0, max(0.0, label_bottom(plan, title, icon, box, label) - box)


def label_bottom(
    plan: Mapping[str, object], title: Mapping[str, object], icon: Sequence[float], box: float,
    label: Mapping[str, object] | None = None,
) -> float:  # fmt: skip
    """How far below the row's top the icon and its live name reach, in canvas pixels: a plan
    with ``label`` draws the icon in the box's top square and the speaker's name centred under it
    (``CaptionSpeakerIcons.nameBitmap``), which reaches past the square the icon file fills."""
    side = float(icon[2])
    low = max(float(icon[3]), side)
    shape = label_shape(plan, title, side, label)
    if shape is not None:
        low = max(low, shape[0] + shape[1])
    return low


def label_shape(
    plan: Mapping[str, object], title: Mapping[str, object], side: float,
    label: Mapping[str, object] | None = None,
) -> tuple[float, float] | None:  # fmt: skip
    """The live name's top below the icon's top and its height, in canvas pixels: centred under
    the icon's square at ``label.share`` of its width, one ``LABEL_GAP`` below it
    (``CaptionSpeakerIcons.nameBitmap``). ``None`` when no live name is drawn."""
    setting = label if label is not None else plan.get("label")
    if setting is None:
        return None
    share = real(record(setting)["share"], "share")
    if not speaker_name(plan, title) or share <= 0:
        return None
    return side + LABEL_GAP * side, EM_LINE_HEIGHT * share * side


def speaker_name(plan: Mapping[str, object], title: Mapping[str, object]) -> str:
    """The name of the speaker the title belongs to, as the live name under its icon spells it."""
    return next(
        (
            str(record(item)["name"])
            for item in rows(plan.get("speakers", []), "speakers")
            if record(item).get("id") == title.get("speaker") and "name" in record(item)
        ),
        "",
    )


def label_rect(
    plan: Mapping[str, object], title: Mapping[str, object], square: Sequence[float],
    label: Mapping[str, object] | None = None,
) -> tuple[float, float, float, float] | None:  # fmt: skip
    """The speaker's live name as drawn under ``square`` (left, top, right, bottom, the icon's
    drawn place): centred under the icon, its width the name's own advance at the label's size."""
    side = float(square[2]) - float(square[0])
    shape = label_shape(plan, title, side, label)
    if shape is None:
        return None
    style = record(plan["style"])
    size = real(record(label if label is not None else plan["label"])["share"], "share") * side
    # The name's style is the caption style scaled to the label's size
    # (``CaptionSpeakerIcons.labelStyle``), so its rim follows the icon's width.
    scaled = {
        "fontSize": size,
        "rim": real(style["rim"], "rim") * size / real(style["fontSize"], "fontSize"),
    }
    half = estimated_block_width({"text": speaker_name(plan, title)}, scaled) / 2
    centre = (float(square[0]) + float(square[2])) / 2
    top = float(square[1]) + shape[0]
    return (centre - half, top, centre + half, top + shape[1])


def stacked(
    titles: list[dict[str, object]], placed: list[float], boxes: list[float],
    spans: list[tuple[float, float]], canvas: float, reach: list[tuple[float, float]],
    margins: tuple[float, float], ceilings: list[float],
) -> tuple[list[float], list[float]]:  # fmt: skip
    """``CaptionPlacement.packStacks``: each title's top with the titles alive together whose
    blocks meet (``shares``) packed as one stack, ``STACK_GAP`` apart, from the blocks' own heights
    and their icons' ``reach``, and clamped inside ``margins``: a moment with three speakers keeps
    its rows together and never draws one above the top margin (user, 2026-12-01). The order is
    where each would sit alone, so a speaker keeps its place; the icons' lane is always kept, so
    a row's icon never lands on the nameplate under the row above it (measured 2026-12-01, where
    the narrower caption-only spacing drew it over the label); a stack taller than its room shrinks
    to the legible floor and is reported by the safe-zone check."""
    tops = list(placed)
    scales = [1.0] * len(titles)
    starts = [int(str(title["startFrame"])) for title in titles]
    ends = [int(str(title["endFrame"])) for title in titles]

    def shares(one: int, other: int) -> bool:
        """Two titles share a stack when both are unassigned, when the plan puts them at one x
        (``stack_group``: speakers sharing one place show together), or when the lanes they
        occupy meet across the canvas: keyed on the exact x alone, two captions alive together at
        slightly different x were drawn on one row (measured 2026-12-02, the viewer's 4WAX
        17:05.688)."""
        if titles[one].get("speaker") is None or titles[other].get("speaker") is None:
            return titles[one].get("speaker") is None and titles[other].get("speaker") is None
        if abs(real(titles[one].get("x", 0.0), "x") - real(titles[other].get("x", 0.0), "x")) < 1:
            return True
        return spans[one][0] < spans[other][1] and spans[other][0] < spans[one][1]

    def packed(order: list[int]) -> tuple[list[float], float]:
        out = list(tops)
        base = sum(boxes[other] for other in order)
        fixed = sum(reach[other][0] + reach[other][1] for other in order)
        gaps = STACK_GAP * (len(order) - 1)
        total = base + fixed + gaps
        # The whole stack clears the highest live face, not just each row its own: a lower row
        # anchored on a lower face would be drawn across the speaker above it.
        face = min(ceilings[other] for other in order)
        scale = 1.0
        # The stack must fit the safe band as well as the room above its face: packing the rows on
        # their captions alone to fit the band drew the next row's icon over the nameplate
        # under the one above (measured 2026-12-01), so the band shrinks the stack instead.
        band = canvas - margins[0] - margins[1]
        room = min(face - margins[0], band) if math.isfinite(face) else band
        # A stack taller than the band is drawn smaller to fit it: held at the top margin its
        # last row crossed the bottom margin (measured: block top 1989 on a 1920 canvas). Only
        # the block shrinks; the icon reach is not the caption's to spend. The floor keeps the
        # factor non-zero, so the style stays valid even when the room is very small.
        if total > room > 0 and base > 0:
            scale = min(1.0, max(MIN_STACK_SCALE, (room - fixed - gaps) / base))
            total = base * scale + fixed + gaps
        # The stack is anchored on the row of the speaker whose captions carry through the cluster:
        # a caption that joins for a moment (a split part) is packed above the speaker who was
        # there before and after, so that speaker's line does not jump between its neighbouring
        # subtitles (user, 2026-12-03). Anchoring on the longest row alone moved the speaker whose
        # chain outlived it (measured: the left row at 30764-30809 moved 251 px for a 33-frame part
        # that appeared at 30765).
        low = min(starts[other] for other in order)
        high = max(ends[other] for other in order)

        def carries(other: int) -> tuple[int, int]:
            speaker = titles[other].get("speaker")
            if speaker is None:
                return (0, 0)
            held = sum(
                ends[each] - starts[each]
                for each in range(len(titles))
                if titles[each].get("speaker") == speaker
                and starts[each] <= high
                and ends[each] >= low
            )
            return (held, ends[other] - starts[other])

        anchor = max(order, key=carries)

        # The anchor keeps the top it would have alone, and every other row keeps its own top too
        # unless it would be drawn over a row it is alive with, and then moves just clear of it. A
        # caption that spans a speaker change therefore stays put while the captions that come and
        # go move around it (user, 2026-12-03); packing the whole cluster from one cursor moved
        # captions that had not changed by hundreds of pixels (measured: the left row 1519 -> 1268
        # because a row that had already ended was counted in its stack).
        def span(other: int) -> float:
            return boxes[other] * scale + reach[other][0] + reach[other][1]

        out[anchor] = max(margins[0], min(placed[anchor], canvas - margins[1] - span(anchor)))
        placed_rows = [anchor]
        for other in sorted(order, key=lambda member: (starts[member], member)):
            if other == anchor:
                continue
            top = placed[other]
            for _ in range(len(order)):
                moved = False
                for taken in placed_rows:
                    if not (starts[other] < ends[taken] and starts[taken] < ends[other]):
                        continue
                    meets = (
                        top < out[taken] + span(taken) + STACK_GAP
                        and out[taken] < top + span(other) + STACK_GAP
                    )
                    if not meets:
                        continue
                    above = out[taken] - span(other) - STACK_GAP
                    below = out[taken] + span(taken) + STACK_GAP
                    top = above if above >= margins[0] else below
                    moved = True
                if not moved:
                    break
            out[other] = max(margins[0], min(top, canvas - margins[1] - span(other)))
            placed_rows.append(other)
        return out, scale

    seen = [False] * len(titles)
    for index in range(len(titles)):
        if seen[index]:
            continue
        seen[index] = True
        cluster = [index]
        cursor = 0
        while cursor < len(cluster):
            member = cluster[cursor]
            cursor += 1
            for other in range(len(titles)):
                if seen[other] or not shares(member, other):
                    continue
                if starts[member] < ends[other] and starts[other] < ends[member]:
                    seen[other] = True
                    cluster.append(other)
        if len(cluster) < 2:
            continue
        by_icon = sorted(cluster, key=lambda other: (placed[other] - reach[other][0], other))
        packed_tops, scale = packed(by_icon)
        for other in by_icon:
            tops[other] = packed_tops[other]
            scales[other] = scale
    return tops, scales


def resolve(
    plan: dict[str, object], layout: dict[str, object], faces: dict[str, object] | None,
    label: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:  # fmt: skip
    """Every title's resolved Motion position and the basis its vertical position came from."""
    return placed_titles(plan, layout, faces, label)[0]


def placed_titles(
    plan: dict[str, object], layout: dict[str, object], faces: dict[str, object] | None,
    label: Mapping[str, object] | None = None,
) -> tuple[list[dict[str, object]], list[float]]:  # fmt: skip
    """``resolve``'s positions with the size each block is drawn at: a stack that had to shrink
    to fit and a block drawn smaller beside its icon are measured at that size, not the plan's."""
    caption_plan.validate(plan)
    validate(layout)
    own = record(layout.get("speakers", {}))
    lanes = bands(plan)
    icons = icon_span_index(plan)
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
    indexes: dict[float, dict[int, list[TrackingPosition]]] = {}
    index_frames: dict[float, list[int]] = {}
    titles = rows(plan["titles"], "titles")
    placed: list[float] = []
    boxes: list[float] = []
    spans: list[tuple[float, float]] = []
    reach: list[tuple[float, float]] = []
    ceilings: list[float] = []
    resolved: list[dict[str, object]] = []
    for title in titles:
        speaker = title.get("speaker") if lanes else None
        given = {**layout, **record(own.get(str(speaker), {}))}
        mode, values = given["mode"], settings(given)
        size = real(record(title.get("style", common))["fontSize"], "fontSize")
        ceiling = math.inf
        lines = str(title["text"]).count("\n") + 1
        baseline = height / 2 - real(title["y"], "y")
        top = baseline - PADDING - EM_ASCENT * size
        box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
        margin, basis = values["margin"], "mode"
        # The block's horizontal span, so only a face actually in the way lifts the row: a face
        # beside the block is not the caption's to cover (measured 2026-12-01: a row sat on
        # 熊童子かすみ's face while clearing its own speaker's, which was lower).
        half = estimated_block_width(title, record(title.get("style", common))) / 2
        block_x = inside_safe_zone(
            max(-width / 2, min(real(title["x"], "x") + values["offsetX"], width / 2)), title, plan
        )  # fmt: skip
        block_x = clear_of_icon(plan, title, block_x, icons)
        # A block cleared of the icon column can still reach past the right margin: drawn at the
        # size that fits beside the icon, it never leaves the safe zone (measured 2026-12-03: a
        # lane caption 23 px past the margin). The rim does not shrink with the text, so the size
        # that fits is solved rather than scaled (a linear shrink left it 0.4 px over). A block
        # too wide for the margins itself keeps its icon clearance and is reported by the
        # safe-zone check.
        side_left, side_right = side_margins(plan)
        left_edge = width / 2 + block_x - half
        room = width - side_right - left_edge
        if (
            "safeLeft" in plan
            and "safeRight" in plan
            and room < 2 * half <= width - side_left - side_right
        ):
            style = record(title.get("style", common))
            rim = 2 * (real(style["rim"], "rim") + 2)
            em = (2 * half - rim) / size
            size = max(size * MIN_STACK_SCALE, min(size, (room - rim) / em))
            half = estimated_block_width(title, {**style, "fontSize": size}) / 2
            block_x = left_edge + half - width / 2
            box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
            top = baseline - PADDING - EM_ASCENT * size
        left_edge, right_edge = width / 2 + block_x - half, width / 2 + block_x + half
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
                ceiling = face.top - values["faceGap"]
                score = values["minScore"]
                if score not in indexes:
                    indexes[score] = face_index(faces, score)
                    index_frames[score] = sorted(indexes[score])
                in_the_way = faces_in_the_way(
                    indexes[score], index_frames[score], left_edge, right_edge,
                    int(str(title["startFrame"])), int(str(title["endFrame"])),
                )  # fmt: skip
                try:
                    other = person_top_with_hold(
                        in_the_way, Fraction(int(str(title["startFrame"]))),
                        Fraction(int(str(title["endFrame"]))),
                        maximum_drift=values["maxDrift"],
                        times=[item.time for item in in_the_way],
                    )  # fmt: skip
                except UnknownPerson:
                    pass
                else:
                    ceiling = min(ceiling, other.top - values["faceGap"])
                # A block taller than the room above the face is drawn smaller to fit it:
                # clamped onto the face it is the defect the viewer reported (2026-12-01).
                room = ceiling - top_margin
                if box > room > 0:
                    size *= room / box
                    box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
                place = max(margin, min(height - margin, ceiling) - box)
            except UnknownPerson:
                basis, place = "plan", top
        placed.append(max(top_margin, min(place + values["offsetY"], height - bottom_margin - box)))
        boxes.append(box)
        above, below = icon_reach(plan, title, top, box, icons, label)
        reach.append((above, below))
        # The lane a row occupies is its block plus the icon column when it carries an icon: a
        # caption beside another row's icon is in the way of it even when the two blocks do not
        # meet (measured 2026-12-02, where the row's own icon sat between the two).
        lane_left = min(block_x - half, icon_column(plan)) if above or below else block_x - half
        spans.append((lane_left, block_x + half))
        ceilings.append(ceiling)
        resolved.append({"x": block_x, "basis": basis, "size": size})
    final, scales = (
        stacked(
            titles, placed, boxes, spans, height, reach, (top_margin, bottom_margin), ceilings
        )
        if lanes
        else (placed, [1.0] * len(titles))
    )  # fmt: skip
    sizes = [float(str(item["size"])) * scale for item, scale in zip(resolved, scales, strict=True)]
    return [
        {"x": item["x"], "basis": item["basis"],
         "y": height / 2
         - (bottom + PADDING + EM_ASCENT * float(str(item["size"])) * scale)}
        for item, bottom, scale in zip(resolved, final, scales, strict=True)
    ], sizes  # fmt: skip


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


def drawn(
    plan: dict[str, object], layout: dict[str, object] | None = None,
    faces: dict[str, object] | None = None, label: dict[str, object] | None = None,
) -> list[dict[str, object]]:  # fmt: skip
    """Every title's drawn rectangles: its text block, the speaker icon beside it and the
    speaker's live name under that icon (``label``, the edits' setting).

    ``resolve`` gives the Motion positions; this turns them into the canvas rectangles the readers
    draw — the block from the style's em metrics and its estimated width, the icon at the row's top
    as ``CaptionSpeakerIcons.beside`` puts it — so two things drawn at one moment can be measured
    for overlap instead of eyeballed."""
    width, height = real(plan["width"], "width"), real(plan["height"], "height")
    common = record(plan["style"])
    icons = icon_span_index(plan)
    column = icon_column(plan)
    safe_right = real(plan["safeRight"], "safeRight") if "safeRight" in plan else 0.0
    found: list[dict[str, object]] = []
    positions, sizes = placed_titles(plan, layout or {}, faces, label)
    for title, placed, size in zip(rows(plan["titles"], "titles"), positions, sizes, strict=True):
        style = record(title.get("style", common))
        # The block is drawn at the size ``placed_titles`` kept after shrinking it to fit its
        # room: measuring it at the plan's size reported blocks that are never drawn.
        lines = str(title["text"]).count("\n") + 1
        box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
        half = estimated_block_width(title, {**style, "fontSize": size}) / 2
        top = height / 2 - real(placed["y"], "y") - PADDING - EM_ASCENT * size
        centre = width / 2 + real(placed["x"], "x")
        left = centre if title.get("alignment") == "left" else centre - half
        icon = icon_box_of(plan, title, icons)
        square: tuple[float, float, float, float] | None = None
        if icon is not None:
            square_x = max(0.0, min(column, width - safe_right - float(icon[2])))
            square_y = max(0.0, min(top, height - float(icon[3])))
            square = (
                square_x, square_y, square_x + float(icon[2]), square_y + float(icon[3])
            )  # fmt: skip
        found.append(
            {"startFrame": title["startFrame"], "endFrame": title["endFrame"],
             "text": title["text"], "speaker": title.get("speaker"),
             "block": (left, top, left + 2 * half, top + box), "icon": square,
             "label": None if square is None else label_rect(plan, title, square, label)}
        )  # fmt: skip
    return found


def rectangle(value: object) -> tuple[float, float, float, float] | None:
    """A drawn rectangle as ``meets`` reads it, or None when nothing is drawn there."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    left, top, right, bottom = value
    return (float(left), float(top), float(right), float(bottom))


def meets(one: tuple[float, float, float, float], other: tuple[float, float, float, float]) -> bool:
    """Whether two drawn rectangles share pixels (left, top, right, bottom)."""
    return (
        one[0] < other[2] - SLACK
        and other[0] < one[2] - SLACK
        and one[1] < other[3] - SLACK
        and other[1] < one[3] - SLACK
    )


def collisions(
    plan: dict[str, object], layout: dict[str, object] | None = None,
    faces: dict[str, object] | None = None, label: dict[str, object] | None = None,
) -> list[dict[str, object]]:  # fmt: skip
    """Every pair of drawn rectangles that share pixels while both are alive: a block over a
    block, a block over an icon, an icon over an icon, and the same against a speaker's live name
    (``label_rect``). Each entry names the frame, both kinds and both speakers, so a delivery that
    draws one thing over another is detected by ``check`` instead of by eye (user, 2026-12-03)."""
    items = drawn(plan, layout, faces, label)
    order = sorted(range(len(items)), key=lambda number: int(str(items[number]["startFrame"])))
    found: list[dict[str, object]] = []
    for position, number in enumerate(order):
        first = items[number]
        for later in order[position + 1 :]:
            second = items[later]
            if int(str(second["startFrame"])) >= int(str(first["endFrame"])):
                break
            frame = max(int(str(first["startFrame"])), int(str(second["startFrame"])))
            for kind, value in (
                ("block", first["block"]),
                ("icon", first["icon"]),
                ("label", first["label"]),
            ):
                rect = rectangle(value)
                for other_kind, other_value in (
                    ("block", second["block"]),
                    ("icon", second["icon"]),
                    ("label", second["label"]),
                ):
                    other_rect = rectangle(other_value)
                    if rect is None or other_rect is None or not meets(rect, other_rect):
                        continue
                    found.append(
                        {"frame": frame, "one": kind, "oneSpeaker": first["speaker"],
                         "oneText": first["text"], "other": other_kind,
                         "otherSpeaker": second["speaker"], "otherText": second["text"],
                         "oneBox": [round(value, 1) for value in rect],
                         "otherBox": [round(value, 1) for value in other_rect]}
                    )  # fmt: skip
    return found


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
    positions, sizes = placed_titles(plan, layout or {}, faces)
    for title, placed, size in zip(rows(plan["titles"], "titles"), positions, sizes, strict=True):
        style = record(title.get("style", common))
        # The block is drawn at the size ``placed_titles`` kept after shrinking it to fit its
        # room: measuring it at the plan's size reported blocks that are never drawn.
        lines = str(title["text"]).count("\n") + 1
        box = EM_LINE_HEIGHT * size + (lines - 1) * EM_ADVANCE * size
        block = estimated_block_width(title, {**style, "fontSize": size})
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
