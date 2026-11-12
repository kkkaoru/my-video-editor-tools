"""Second version of the repair: an STTN-filled background and a difference matte.

The first version pasted every pixel of a grown letter mask flipped, so the clothes and floor
around each letter moved across with it. Here the background under the mirrored letters is
filled by the repository's pinned STTN (coherent over frames), and only pixels standing off that
background (the letters, and what remains of them while they fade) are flipped back on top.
"""

import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import mirror  # noqa: E402

STTN = Path("edits/models/sttn-det/e109b9ddc1d0e8f153199dfa05c1d767546906d8")
STTN_SHA = (
    "25b0c2c30042d82efd1893bd42ec726764262d94115393a1718f8d65d2a7817b",
    "ca29b24caaee28ee8f5f979781bb52fbfef02719025c56988bdf306fea8a454f",
)
FADE_SECONDS = 0.6  # text fades in and out in place over a few tenths of a second
CHUNK = 90
CONTEXT = 10
MEASURED_AXIS = 0.402  # median line centre over every showing of 7706843730221402886
W, H = 1080, 1920


def rows_of(boxes, texts=None):
    """One box per text row: OCR splits a line into pieces (塩加減が / いいね) on some frames.
    With texts, returns (box, text) pairs, the pieces' texts joined left to right."""
    texts = texts if texts is not None else [""] * len(boxes)
    rows = []
    for b, t in sorted(zip(boxes, texts, strict=True), key=lambda item: item[0][0]):
        cy = b[1] + b[3] / 2
        for row in rows:
            box = row[0]
            if abs(box[1] + box[3] / 2 - cy) < 0.5 * max(box[3], b[3]):
                x0, y0 = min(box[0], b[0]), min(box[1], b[1])
                x1, y1 = max(box[0] + box[2], b[0] + b[2]), max(box[1] + box[3], b[1] + b[3])
                box[:] = [x0, y0, x1 - x0, y1 - y0]
                row[1] += t
                break
        else:
            rows.append([list(b), t])
    return [(box, t) for box, t in rows]


MISREAD_DIGITS = str.maketrans(
    "Oo〇lI|q", "0000119"
)  # how OCR misreads a counter's digits (1O連, 1q連)


def counter(text):
    """A combo counter read (13連, 1O連): a number and a character or two; longer text that holds a
    digit (ああ、それで1000 for いいのさ) is an ordinary line misread."""
    return len(text) <= 4 and bool(re.search(r"\d", text))


def same_text(a, b):
    """Whether two reads are one showing. A counter is the same only with the same number (13連 and
    14連 are two showings, 13連 and 13運 one); other text when a good part of it agrees."""
    if not a or not b:
        return True  # nothing read to tell them apart
    if counter(a) and counter(b):

        def number(t):
            return re.sub(r"\D", "", t.translate(MISREAD_DIGITS))

        return number(a) == number(b)
    match = difflib.SequenceMatcher(None, a, b).find_longest_match(0, len(a), 0, len(b))
    return match.size >= 0.5 * min(len(a), len(b))


def fade_misread(s, t):
    """t is s fading, read as something else: a few reads right after s's last, at s's last size
    and place (20連 read as 120種 as it fades). A real next line pops in, or shows much longer."""
    a, b = max(s["reads"]), min(t["reads"])
    if not 0 < b - a <= 3 or max(t["reads"]) - b > 6:
        return False
    last, next_ = s["boxes"][a], t["boxes"][b]
    return (
        0.85 <= next_[2] / last[2] <= 1.15
        and abs(next_[0] + next_[2] / 2 - last[0] - last[2] / 2) < 0.15 * last[2]
    )


def axis_of(lines):
    """The game's screen centre: every line is centred on it, however it pops, drifts or fades
    (measured: per-showing medians 0.398-0.403 of the width). Flipping about this one fixed axis
    removes the frame-to-frame shake of a per-frame OCR centre."""
    centres = sorted(b[0] + b[2] / 2 for boxes in lines.values() for b in boxes if b[2] >= 0.3)
    # a short clip may hold no full-width read: then the axis measured over the whole video
    return centres[len(centres) // 2] if len(centres) >= 20 else MEASURED_AXIS


def plan_frames(lines, first, last, axis, fps=30, texts=None):
    """Per frame index: one rectangle per text line, its centre the flip axis of that frame.

    Lines are tracked by height in the frame. A frame's own OCR box gives the axis only when it is
    a full read (at least 80% of the line's median width); a partial read, a frame without one and
    the fading ends take the centre interpolated between the nearest full reads (held at the ends).
    """
    fade = round(FADE_SECONDS * fps)
    texts = texts or {}
    boxes = [
        (k, b, t)
        for k in range(first - fade, last + fade + 1)
        for b, t in rows_of(lines.get(k, []), texts.get(k))
    ]
    tracks = []
    # in frame order, so a track is one showing: a line unseen for over 2 fades has ended, and a
    # different text at the same height (悪くねえな then 13連, 13連 then 14連) is a new showing
    for k, b, t in sorted(boxes, key=lambda item: item[0]):
        cy = b[1] + b[3] / 2
        for track in tracks:
            if (
                abs(track["cy"] - cy) < 0.6 * track["h"]
                and k - track["last"] <= 2 * fade
                and same_text(track["text"], t)
            ):
                track["boxes"].setdefault(k, b)
                track["last"] = k
                track["cy"], track["h"] = cy, b[3]  # follow the line as it drifts up
                track["text"] = track["text"] if len(track["text"]) >= len(t) else t
                break
        else:
            tracks.append({"cy": cy, "h": b[3], "last": k, "boxes": {k: b}, "text": t})
    tracks = [t for t in tracks if len(t["boxes"]) >= 2]
    for track in tracks:
        track["width"] = max(b[2] for b in track["boxes"].values())
        track["top"] = min(b[1] for b in track["boxes"].values())
        track["bottom"] = max(b[1] + b[3] for b in track["boxes"].values())
    # pieces of one line (its halves, a few of its characters) shown at the same time are one line
    merged = True
    while merged:
        merged = False
        for t in tracks:
            for o in tracks:
                if (
                    o is t
                    or max(o["boxes"]) + 2 * fade < min(t["boxes"])
                    or max(t["boxes"]) + 2 * fade < min(o["boxes"])
                ):
                    continue
                # pieces shown together are one line; one after the other only if they read alike
                together = min(max(o["boxes"]), max(t["boxes"])) >= max(
                    min(o["boxes"]), min(t["boxes"])
                )
                if not together and not same_text(t["text"], o["text"]):
                    continue
                # two counters at once are the old number fading under the new one
                if (
                    together
                    and counter(t["text"])
                    and counter(o["text"])
                    and not same_text(t["text"], o["text"])
                ):
                    continue
                # one row: boxes overlapping in height (where both are read, else end to start);
                # two stacked rows (10連 above 悪くねえな) overlap little
                shared = sorted(set(t["boxes"]) & set(o["boxes"]))
                if shared:
                    pairs = [(t["boxes"][k], o["boxes"][k]) for k in shared]
                else:
                    early, late = (t, o) if max(t["boxes"]) < min(o["boxes"]) else (o, t)
                    pairs = [
                        (early["boxes"][max(early["boxes"])], late["boxes"][min(late["boxes"])])
                    ]
                overlap = sorted(
                    max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])) / min(a[3], b[3])
                    for a, b in pairs
                )
                if overlap[len(overlap) // 2] >= 0.6:
                    for k, b in o["boxes"].items():
                        t["boxes"][k] = mirror.union([t["boxes"][k], b]) if k in t["boxes"] else b
                    t["top"], t["bottom"] = min(t["top"], o["top"]), max(t["bottom"], o["bottom"])
                    t["width"] = max(t["width"], o["width"])
                    tracks.remove(o)
                    merged = True
                    break
            if merged:
                break
    plan, showings = {}, []
    for track in tracks:
        widths = sorted(b[2] for b in track["boxes"].values())
        width = widths[len(widths) // 2]
        good = {k: b for k, b in track["boxes"].items() if b[2] >= 0.8 * width}
        if not good:
            continue
        keys = sorted(good)
        # one rectangle for the whole showing, symmetric about the axis and wide enough for its
        # largest frame
        half = max(max(axis - b[0], b[0] + b[2] - axis) for b in track["boxes"].values())
        top = sorted(b[1] for b in good.values())[len(good) // 2]
        rect = [axis - half, track["top"], 2 * half, track["bottom"] - track["top"]]
        frames = []
        for k in range(max(first, keys[0] - fade), min(last, keys[-1] + fade) + 1):
            before = [g for g in keys if g <= k]
            after = [g for g in keys if g >= k]
            if before and after and before[-1] != after[0] and after[0] - before[-1] > 2 * fade:
                continue  # a gap this long is two showings, not one
            if rect not in plan.get(k, []):
                plan.setdefault(k, []).append(rect)
            frames.append(k)
        if frames:
            # before its first full read a showing pops in, after its last one it fades
            showings.append(
                {
                    "rect": rect,
                    "frames": set(frames),
                    "first": keys[0],
                    "last": keys[-1],
                    "reads": set(track["boxes"]),
                    "good": good,
                    "boxes": dict(track["boxes"]),
                    "text": track["text"],
                }
            )
    # two reads of one line at once (a row read whole on some frames and in pieces on others) are
    # one showing: shown together over mostly the same rows
    joined = True
    while joined:
        joined = False
        for s in showings:
            for t in showings:
                if t is s or not (s["frames"] & t["frames"]):
                    continue
                top, bottom = (
                    max(s["rect"][1], t["rect"][1]),
                    min(s["rect"][1] + s["rect"][3], t["rect"][1] + t["rect"][3]),
                )
                if bottom - top >= 0.6 * min(s["rect"][3], t["rect"][3]) and (
                    same_text(s["text"], t["text"])
                    or fade_misread(s, t)
                    or not (counter(s["text"]) or counter(t["text"]))
                    and difflib.SequenceMatcher(None, s["text"], t["text"]).ratio() >= 0.4
                ):
                    rect = mirror.union([s["rect"], t["rect"]])
                    for k in s["frames"] | t["frames"]:
                        rects = [r for r in plan.get(k, []) if r not in (s["rect"], t["rect"])]
                        plan[k] = rects + [rect]
                    s.update(
                        rect=rect,
                        frames=s["frames"] | t["frames"],
                        first=min(s["first"], t["first"]),
                        last=max(s["last"], t["last"]),
                        reads=s["reads"] | t["reads"],
                        boxes={
                            k: mirror.union([b, s["boxes"][k]]) if k in s["boxes"] else b
                            for k, b in t["boxes"].items()
                        }
                        | {k: b for k, b in s["boxes"].items() if k not in t["boxes"]},
                        good={
                            k: mirror.union([b, s["good"][k]]) if k in s["good"] else b
                            for k, b in t["good"].items()
                        }
                        | {k: b for k, b in s["good"].items() if k not in t["good"]},
                        text=s["text"]
                        if fade_misread(s, t)
                        else max(s["text"], t["text"], key=len),
                    )
                    showings.remove(t)
                    joined = True
                    break
            if joined:
                break
    # a row shows one line at a time: a showing's pop-in and fade padding stop where another
    # showing over the same rows is read at all (14連 popping in ends 13連's fade)
    for s in showings:
        y0, y1 = s["rect"][1], s["rect"][1] + s["rect"][3]
        rows = [
            t
            for t in showings
            if t is not s and t["rect"][1] < y1 and t["rect"][1] + t["rect"][3] > y0
        ]
        # only a line that comes after this one (or went before it): two stacked lines shown
        # together
        # (焦げてるぞ over あおれ！) fade together
        after = min(
            (min(t["reads"]) for t in rows if min(t["reads"]) > max(s["reads"])), default=None
        )
        before = max(
            (max(t["reads"]) for t in rows if max(t["reads"]) < min(s["reads"])), default=None
        )
        gone = {
            k
            for k in s["frames"]
            if (after is not None and k >= after and k > max(s["reads"]))
            or (before is not None and k <= before and k < min(s["reads"]))
        }
        s["frames"] -= gone
        if os.environ.get("MIRROR_DEBUG"):
            print(
                "showing",
                s["text"],
                "reads",
                min(s["reads"]),
                max(s["reads"]),
                "frames",
                min(s["frames"], default=None),
                max(s["frames"], default=None),
                "after",
                after,
                flush=True,
            )
        for k in gone:
            plan[k] = [
                r
                for r in plan[k]
                if r != s["rect"] or any(k in t["frames"] and t["rect"] == r for t in showings)
            ]
    return plan, showings


def decode(source, start, count):
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{start:.4f}",
            "-i",
            source,
            "-frames:v",
            str(count),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(proc.stdout, np.uint8).reshape(-1, H, W, 3).copy()


def crop_of(rect):
    x, y, w, h = rect
    return (
        max(0, int((x - 0.12 * w) * W)),
        max(0, int((y - 0.6 * h) * H)),
        min(W, int((x + 1.12 * w) * W)),
        min(H, int((y + 1.6 * h) * H)),
    )


def letter_matte(crop, line_height):
    """Only the letters' own pixels: the warm fill and the dark brown outline next to it.

    A grown mask also took the white clothes and the dark floor around the letters, which were
    then flipped across with them (a pale rim beside こんな, dark marks on the clothes).
    """
    hue, saturation, value = cv2.split(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV))
    # yellow and cream fills (hue 15-40), and orange ones only when strongly saturated: pink skin
    # shares the orange hues at low saturation
    # yellow fills are saturated, cream ones bright; the shelf's lit front edge is neither
    warm = (
        (hue >= 15) & (hue <= 40) & ((saturation >= 90) | ((saturation >= 35) & (value >= 190)))
    ) | ((hue >= 5) & (hue < 15) & (saturation >= 120))
    fill = (warm & (value >= 140)).astype(np.uint8)
    fill = cv2.morphologyEx(fill, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # whatever its colour, a glyph's fill is a bright area closed in by its dark outline: the white
    # counters and the pale pop-in frames that colour rules miss
    dark = (value <= 120).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(1 - dark, connectivity=4)
    rows, cols = crop.shape[:2]
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if (
            x == 0
            or y == 0
            or x + w == cols
            or y + h == rows
            or area < 4
            or max(w, h) > line_height
        ):
            continue
        part = labels == label
        # a stroke is several pixels thick; the shelf's lit edge on the dark floor is a 2 px line
        thick = cv2.distanceTransform(part.astype(np.uint8), cv2.DIST_L2, 3).max() >= 2
        if not thick or value[part].mean() < 140:
            continue
        # outlined in the letters' dark brown, not the grey of a comment avatar or a clothes seam
        ring = cv2.dilate(part.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool) & ~part
        tone = (value <= 120) & ((hue <= 30) | (hue >= 170)) & (saturation >= 50)
        if (
            tone[ring].mean() >= 0.7
        ):  # a glyph is ringed all round; clothes are bordered by it on one side
            fill[part] = 1
    # the outline is a dark brown (S 50-180 measured); colour alone cannot tell it from the ladle's
    # stick
    brown = ((value <= 120) & ((hue <= 30) | (hue >= 170)) & (saturation >= 50)).astype(np.uint8)
    # a glyph's fill is ringed by its brown outline; a warm object (the ladle's wooden handle) is
    # not
    ring_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    count, labels = cv2.connectedComponents(fill)
    kept = np.zeros_like(fill)
    for label in range(1, count):
        part = (labels == label).astype(np.uint8)
        # judged by its outer edge: a boxed glyph (固 in an orange box) holds a pale inside that is
        # no outline. That pale inside is the glyph's too
        whole = part.copy()
        contours, _ = cv2.findContours(part, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(whole, contours, -1, 1, cv2.FILLED)
        ring = cv2.dilate(whole, ring_kernel) & ~whole.astype(bool) & ~fill.astype(bool)
        if ring.any() and brown[ring > 0].mean() >= 0.4:
            inside = (whole > 0) & (part == 0)
            kept |= part | (inside & (value >= 170) & (saturation <= 60)).astype(np.uint8)
    fill = kept
    # the outline is about as wide as the stroke it surrounds, so each glyph takes a ring scaled to
    # its own stroke: one width for the whole rectangle put a dark halo of floor around small glyphs
    # ... and wider (its soft lower edge) where the colour is the outline's for certain: brighter
    # and
    # more saturated than the floor (V ~48) and the shelf
    clearly = brown & ((saturation >= 140) & (value >= 58)).astype(np.uint8)
    distance = cv2.distanceTransform(fill, cv2.DIST_L2, 3)
    count, labels = cv2.connectedComponents(fill)
    outline = np.zeros_like(fill)
    for label in range(1, count):
        part = (labels == label).astype(np.uint8)
        reach = distance[part > 0].max()
        for width, colour in ((4 * reach + 3, brown), (7 * reach + 9, clearly)):
            k = int(width) | 1
            outline |= (
                cv2.dilate(part, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))) & colour
            )
    letters = cv2.morphologyEx(fill | outline, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    # a boxed glyph (固: an orange box, darker strokes, a white border) has no brown outline. As one
    # orange piece, white all round, with outlined glyphs on both sides in its rows, it is a letter
    orange = ((hue >= 5) & (hue <= 30) & (saturation >= 100) & (value >= 100)).astype(
        np.uint8
    )  # not the outline (V <= 120 at the edge)
    # its border is a light, slightly tinted rim (V ~155, S ~60 measured), or a neighbour's outline
    pale = ((value >= 140) & (saturation <= 90)) | (letters > 0)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(orange)
    span = int(line_height)
    for label in range(1, count):
        x, y, w, h, area = stats[label]
        if (
            area < (0.3 * line_height) ** 2
            or max(w, h) > line_height
            or letters[labels == label].mean() > 0.5
        ):
            continue
        whole = (labels == label).astype(np.uint8)
        contours, _ = cv2.findContours(whole, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(whole, contours, -1, 1, cv2.FILLED)
        ring = cv2.dilate(whole, ring_kernel).astype(bool) & ~whole.astype(bool)
        band = letters[y : y + h]
        if (
            pale[ring].mean() >= 0.7
            and band[:, max(0, x - span) : x].any()
            and band[:, x + w : x + w + span].any()
        ):
            letters |= whole
    return letters > 0


def tight_mask(crop, rect, x0, y0):
    """The letters: the matte's components that overlap this frame's line rectangle."""
    found = letter_matte(crop, rect[3] * H)
    count, labels = cv2.connectedComponents(found.astype(np.uint8))
    # OCR boxes can stop short of a line's last glyph, so the line is taken a little wider; the
    # rectangle already spans every read's height, so only a little taller (a ladle stick under
    # 塩加減)
    rx0, ry0 = int((rect[0] - 0.08 * rect[2]) * W) - x0, int((rect[1] - 0.15 * rect[3]) * H) - y0
    rx1, ry1 = int((rect[0] + 1.08 * rect[2]) * W) - x0, int((rect[1] + 1.15 * rect[3]) * H) - y0
    inside = np.zeros_like(found)
    inside[max(0, ry0) : max(0, ry1), max(0, rx0) : max(0, rx1)] = True
    keep = np.zeros_like(found)
    for label in range(1, count):
        part = labels == label
        rows, cols = np.flatnonzero(part.any(axis=1)), np.flatnonzero(part.any(axis=0))
        tall, wide = rows[-1] - rows[0] + 1, cols[-1] - cols[0] + 1
        # the ladle's stick: taller than a line and thin; a glyph (or a run of joined glyphs) is not
        if tall > 0.8 * rect[3] * H and wide < 0.4 * tall:
            continue
        if (part & inside).sum() >= 0.5 * part.sum():
            keep |= part
    return keep


DRIFT = -2.7  # px per frame: a fading line rises (measured)
REACH = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (61, 61))  # drift of a line while it fades
# where a fading line may have gone since its clear frame: mostly up (it rises), a little down
RISE = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (61, 151))
RISE_ANCHOR = (30, 30)  # a letter pixel reaches 120 px above it, 30 px below
WAKE = cv2.getStructuringElement(
    cv2.MORPH_ELLIPSE, (31, 31)
)  # how far a fading line's fit may lag it
STANDOFF = 30  # a remnant letter pixel differs this much from the rough background
RIM = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))  # anti-aliased edge and glow of a letter
NEAR = 12  # frames: a pop-in lasts about 4 and a fade about 8
GONE = 0.08  # opacity below which a fading line has gone
CLEAR = 0.7  # of the largest letter area nearby: below it the line is still popping in, or fading


class Letters:
    """A showing's letters per frame, kept only inside its crop (it has none elsewhere): a
    whole-frame mask per showing took gigabytes on a long window. Read as whole frames."""

    def __init__(self, count, crop):
        self.crop = crop
        x0, y0, x1, y1 = crop
        self.data = np.zeros((count, y1 - y0, x1 - x0), bool)

    def __getitem__(self, key):
        index, *region = key if isinstance(key, tuple) else (key,)
        x0, y0, x1, y1 = self.crop
        frame = np.zeros((H, W), bool)
        frame[y0:y1, x0:x1] = self.data[index]
        return frame[tuple(region)] if region else frame


def letter_masks(frames, showings, first):
    """Each showing's letters found by colour. Up to its last full OCR read a showing takes its own
    letters (popping in, then held); after it, it is fading and names that last clear frame, whose
    letters are fitted to it. A glyph inside two showings' rectangles belongs to the nearer one.

    Returns (own, fades, masks): letters taken as they are per frame, the fading showings per frame
    as (showing letters per frame, clear frame), and the region the fill may need per frame."""
    count = len(frames)
    shape = frames.shape[:3]
    found = {}
    crops = {n: crop_of(s["rect"]) for n, s in enumerate(showings)}  # a showing's letters lie in it
    for n, s in enumerate(showings):
        line = Letters(count, crops[n])
        x0, y0, x1, y1 = crops[n]
        for i in range(count):
            if first + i in s["frames"]:
                # rows: this frame's own full read where there is one (the showing's rectangle spans
                # its pop-in too, tall enough to take in a ladle beside a full-size line)
                box = s["good"].get(first + i)
                rows = s["rect"] if box is None else [s["rect"][0], box[1], s["rect"][2], box[3]]
                line.data[i] = tight_mask(frames[i, y0:y1, x0:x1], rows, x0, y0)
        found[n] = line
    rows = np.arange(H)[:, None]

    def centre(s, k):
        """The line's middle row at frame k: from its nearest full read, as a held line drifts up
        (そうじゃねえだろ rises over the rows 私が固まった had a second before)."""
        near = min(s["good"], key=lambda g: abs(g - k), default=None)
        box = s["rect"] if near is None else s["good"][near]
        return (box[1] + box[3] / 2) * H

    # per showing, the frames it has letters in: kept current as letters are taken away, so this
    # equals scanning the whole window again for every pair (which took nearly all the time)
    present = {n: line.data.any(axis=(1, 2)) for n, line in found.items()}
    for n, s in enumerate(showings):
        x0, y0, x1, y1 = crops[n]
        for o, t in enumerate(showings):
            if o == n:
                continue
            for i in np.flatnonzero(present[n] & present[o]):
                nearer = np.abs(rows[y0:y1] - centre(t, first + i)) < np.abs(
                    rows[y0:y1] - centre(s, first + i)
                )
                found[n].data[i] &= ~(found[o][i, y0:y1, x0:x1] & nearer)
                present[n][i] = found[n].data[i].any()
    own = np.zeros(shape, bool)
    masks = np.zeros(shape, bool)
    fades = [[] for _ in range(count)]
    # a fading line's outline stays "found" on the dark floor
    sizes_of = {
        n: (found[n].data & (frames[:, y0:y1, x0:x1].max(axis=3) >= 140)).sum(axis=(1, 2))
        for n, (x0, y0, x1, y1) in crops.items()
    }
    # per showing: the frames from its first near-full frame to its clear one (shown whole)
    held = {}
    for n, s in enumerate(showings):
        sizes = sizes_of[n]
        upto = min(count, s["last"] - first + 1)
        top = CLEAR * sizes[:upto].max(initial=0)
        clear = next((i for i in range(upto - 1, -1, -1) if sizes[i] >= top > 0), -1)
        full = next(
            (i for i in range(count) if first + i in s["frames"] and sizes[i] >= top > 0), -1
        )
        held[n] = range(full, clear + 1) if full >= 0 else range(0)
    for n, s in enumerate(showings):
        line = found[n]
        sizes = sizes_of[n]
        cx0, cy0, cx1, cy1 = crops[n]
        crop = np.s_[cy0:cy1, cx0:cx1]
        grown = {}  # the dilated reference letters, the same for every frame that names them

        def dilated(k, kernel, grown=grown, line=line, **anchor):
            if k not in grown:
                grown[k] = cv2.dilate(line[k].astype(np.uint8), kernel, **anchor) > 0
            return grown[k]

        y0, y1 = s["rect"][1], s["rect"][1] + s["rect"][3]
        # a line still shown whole, read as another showing over its rows (10連 inside
        # 10連悪くねえな)
        shown_in = [
            held[o]
            for o, t in enumerate(showings)
            if o != n and t["rect"][1] < y1 and t["rect"][1] + t["rect"][3] > y0
        ]
        # OCR still reads a line well into its fade: the reference is the last frame up to the last
        # read where the line is near its full strength
        upto = min(count, s["last"] - first + 1)
        clear = next(
            (
                i
                for i in range(upto - 1, -1, -1)
                if sizes[i] >= CLEAR * sizes[:upto].max(initial=0) > 0
            ),
            -1,
        )
        # a fade ends where another showing over the same rows is first read: the next line has come
        y0, y1 = s["rect"][1], s["rect"][1] + s["rect"][3]
        ends = [
            t["first"]
            for t in showings
            if t is not s
            and t["first"] > s["last"]
            and t["rect"][1] < y1
            and t["rect"][1] + t["rect"][3] > y0
        ]
        end = min(ends, default=first + count) - first
        # popping in, the line grows to full size: its first near-full frame is the reference the
        # smaller frames before it are fitted to (colour finds little of a line 10 px tall)
        frames_of = [i for i in range(count) if first + i in s["frames"]]
        full = next(
            (i for i in frames_of if sizes[i] >= CLEAR * sizes[:upto].max(initial=0) > 0), -1
        )
        for i in range(count):
            if first + i not in s["frames"]:
                continue
            if i >= end and i > clear:
                if os.environ.get("MIRROR_DEBUG"):
                    print(
                        first + i,
                        "gone",
                        s.get("text"),
                        "end",
                        first + end,
                        "last",
                        s["last"],
                        flush=True,
                    )
                continue  # gone: its letters are no longer there to take
            if 0 <= clear < i and any(i in h for h in shown_in):
                own[i][crop] |= line.data[i]
                masks[i][crop] |= line.data[i]
            elif 0 <= clear < i:
                fades[i].append((line, clear, None))
                masks[i] |= dilated(clear, RISE, anchor=RISE_ANCHOR)
                masks[i][crop] |= line.data[i]
            elif 0 <= i < full and first + i < min(s["reads"]) and not present[n][i]:
                continue  # not shown yet: neither read nor seen, so nothing to place or erase
            elif 0 <= i < full:
                # its size then: the OCR box against the full line's (none: from the fit alone)
                # unread: between the reads around it (full size at the full frame), as a pop grows
                # steadily; before any read, no larger than the first one
                whole = s["boxes"].get(first + full)
                ratio = (
                    {
                        k - first: b[2] / whole[2]
                        for k, b in s["boxes"].items()
                        if first <= k < first + full
                    }
                    if whole
                    else {}
                )
                ratio[full] = 1.0
                before = [k for k in ratio if k <= i]
                after = min(k for k in ratio if k >= i)
                if before:
                    k0 = max(before)
                    t = (i - k0) / (after - k0) if after > k0 else 0.0
                    size = (
                        ratio[k0] * (ratio[after] / ratio[k0]) ** t,
                        True,
                    )  # grows by a steady factor
                else:
                    size = (ratio[after], False)
                fades[i].append((line, full, size))
                masks[i] |= dilated(full, RIM)
                masks[i][crop] |= line.data[i]
            else:
                own[i][crop] |= line.data[i]
                masks[i][crop] |= line.data[i]
    return own, fades, masks


def soft_alpha(mask, picture):
    """The binary matte fitted to the picture's own edges (guided filter), solid inside."""
    guide = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    p = mask.astype(np.float32)

    def mean(x):
        return cv2.boxFilter(x, -1, (7, 7))

    mean_i, mean_p = mean(guide), mean(p)
    a = (mean(guide * p) - mean_i * mean_p) / (mean(guide * guide) - mean_i * mean_i + 1e-3)
    q = mean(a) * guide + mean(mean_p - a * mean_i)
    inside = cv2.erode(mask.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    return np.maximum(np.clip((q - 0.15) / 0.7, 0, 1), inside) * (
        cv2.dilate(mask.astype(np.uint8), RIM) > 0
    )


def warped(picture, scale, shift, centre):
    matrix = np.float32(
        [[scale, 0, (1 - scale) * centre[0]], [0, scale, (1 - scale) * centre[1] + shift]]
    )
    return cv2.warpAffine(
        picture, matrix, (picture.shape[1], picture.shape[0]), flags=cv2.INTER_LINEAR
    )


def fitted_alpha(
    seen,
    filled,
    region,
    found,
    clear_alpha,
    clear_picture,
    axis_column,
    expected=0.0,
    held=None,
    size=None,
):
    """A popping or fading line as its clear frame's letters, scaled about the line's centre (pop),
    shifted (drift) and made translucent (fade). Returns the fit's score and the opacity map.

    Only the letters' known shape is placed: judging each pixel alone against the filled background
    took folds of the clothes for faint letters and flipped them across.
    """
    # where letters show: what colour found of them, and what stands off the rough background
    evidence = np.maximum(
        found, 0.5 * np.clip(np.abs(seen - filled).max(axis=2) / 60, 0, 1) * region
    )
    rows = np.flatnonzero(clear_alpha.max(axis=1) > 0.5)
    if not len(rows) or (held is None and not evidence.any()):
        return 0.0, np.zeros_like(clear_alpha), clear_picture, 0.0
    centre = (axis_column, float(rows.mean()))

    def small(x):
        return cv2.resize(x, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)

    e, c, half_centre = small(evidence), small(clear_alpha), (centre[0] / 2, centre[1] / 2)
    norm = np.sqrt((e * e).sum())

    def score(scale, shift):
        w = warped(c, scale, shift / 2, half_centre)
        return float((e * w).sum() / (norm * np.sqrt((w * w).sum()) + 1e-6))

    # a fading line keeps its size and only drifts; a line popping in is opaque and needs no fit
    # the drift is steady (about 2.7 px a frame upward): only shifts near the expected one, so
    # another
    # line's letters nearby cannot be taken for this one
    if expected is None:
        # popping in: the clear letters scaled about the line's centre, in place
        scales = np.arange(0.1, 1.01, 0.05)
        if size is not None:  # near the size OCR read it at, or below the size read next
            read, here = size
            # the fit leans large (the evidence spreads past the letters): a known size is taken as
            # it is
            scales = np.array([min(read, 1.0)]) if here else scales[scales <= read + 0.05]
            scales = scales if len(scales) else np.array([0.1])
        best = max((score(sc, 0.0), sc, 0.0) for sc in scales)
    else:
        # some fades rise faster than the usual drift (10連悪くねえな: about 9 px a frame)
        best = max(
            (score(1.0, sh), 1.0, sh) for sh in range(4 * min(round(expected), 0) - 16, 9, 2)
        )
    if held is not None:
        best = (best[0], 1.0, held)  # placed where the drift carries it (see repaired_window)
    return (
        best[0],
        warped(clear_alpha, best[1], best[2], centre),
        warped(clear_picture, best[1], best[2], centre),
        best[2],
    )


def opacity(seen, background, shape, letters):
    """How opaque a fitted line is here (falling as it fades): how far each letter pixel has gone
    from the background toward the clear letter, smoothed over the neighbouring letter pixels."""
    toward = letters - background
    length = (toward * toward).sum(axis=2)
    core = ((shape > 0.9) & (length > 60 * 60)).astype(np.float32)
    if core.sum() < 50:
        return 1.0
    ratio = np.clip(((seen - background) * toward).sum(axis=2) / np.maximum(length, 1), 0, 1) * core
    return float(
        np.percentile(ratio[core > 0], 65)
    )  # above the median: a slightly misplaced shape reads low


def repaired_window(frames, plan, showings, first, inpaint, axis):
    """What is seen is O = aL + (1-a)B: letters L at opacity a over the background B. The letters
    mirrored about the axis are then  flip(O) + (1 - flip(a)) (B - flip(B)).  Fully opaque letter
    pixels are therefore the source's own pixels, moved; B is the source wherever no letter is,
    and the STTN fill only under the letters and their rim."""
    from replay import source_comment_clean

    own, fades, masks = letter_masks(frames, showings, first)
    if not masks.any():
        return frames, masks
    centre = round(axis * W)
    alphas = {}  # per frame, its box's alpha (zero elsewhere): a whole-window array took ~9 GB
    own_alpha = {}
    boxes, fitted = {}, {}
    placed = {}  # per fading line: the last frame it was placed in and its shift there
    erase = np.zeros(frames.shape[:3], bool)
    for i in range(len(frames)):
        rects = plan.get(first + i, [])
        if not rects or not masks[i].any():
            continue
        crops = [crop_of(rect) for rect in rects]
        y0, y1 = min(c[1] for c in crops), max(c[3] for c in crops)
        half = min(centre, W - centre, max(max(centre - c[0], c[2] - centre) for c in crops))
        x0, x1 = centre - half, centre + half
        boxes[i] = (y0, y1, x0, x1)
        picture = frames[i, y0:y1, x0:x1]
        alpha = soft_alpha(own[i, y0:y1, x0:x1], picture)
        total = alpha.copy()
        fitted[i] = []
        for line, j, size in fades[i]:
            # a rough background is enough to see where the letters are; the real fill follows
            # other lines shown now (the next counter popping in) are no evidence of this one
            others = cv2.dilate(own[i, y0:y1, x0:x1].astype(np.uint8), RIM) > 0
            region = masks[i, y0:y1, x0:x1] & ~others
            rough = cv2.inpaint(
                picture, masks[i, y0:y1, x0:x1].astype(np.uint8), 5, cv2.INPAINT_TELEA
            ).astype(np.float32)
            args = (
                picture.astype(np.float32),
                rough,
                region,
                soft_alpha(line[i, y0:y1, x0:x1], picture),
                soft_alpha(line[j, y0:y1, x0:x1], frames[j, y0:y1, x0:x1]),
                frames[j, y0:y1, x0:x1].astype(np.float32),
                half,
                DRIFT * (i - j) if j < i else None,
            )
            score, shape, letters, shift = fitted_alpha(*args, size=size)
            last = placed.get(id(line))
            if score < 0.5 and last is not None and j < i:
                # late in a fade the letters are too faint to fit, yet they are still there: they
                # keep drifting from where they were last placed
                score, shape, letters, shift = fitted_alpha(
                    *args, held=last[1] + DRIFT * (i - last[0])
                )
                score = 0.5
            shape = shape * ~others
            if os.environ.get("MIRROR_DEBUG"):
                print(
                    first + i,
                    "fade of",
                    first + j,
                    "score",
                    round(score, 2),
                    "evidence",
                    int(region.sum()),
                    flush=True,
                )
            # faded out: nothing of the line is left to move, and filling there only blurs what is
            # judged against a background filled from just around the placed letters: the rough
            # fill over the whole search region is too far off to tell a faint line from none
            hole = cv2.dilate((shape > 0.02).astype(np.uint8), RIM)
            near_background = cv2.inpaint(picture, hole, 5, cv2.INPAINT_TELEA).astype(np.float32)
            if (
                j < i
                and opacity(picture.astype(np.float32), near_background, shape, letters) < GONE
            ):
                continue
            # a line popping in is there at some size: its best scale is placed even when faint
            # one line read as two showings (10連, then 10連悪くねえな) fades once: from the later
            # clear
            # frame, whose drift since is the shorter guess
            same = [
                n
                for n, (other, _, popping, other_clear) in enumerate(fitted[i])
                if not popping
                and j < i
                and (np.minimum(other, shape) > 0.5).sum()
                > 0.5 * max((other > 0.5).sum(), (shape > 0.5).sum())
            ]
            if same and fitted[i][same[0]][3] >= j:
                continue
            for n in reversed(same):
                del fitted[i][n]
            if score >= 0.5 or j > i:
                if j < i:
                    # the fit lags the drift a little: what stands off the background just around
                    # the
                    # placed letters is the rest of them, left mirrored if not erased (10連's top)
                    near = cv2.dilate((shape > 0.1).astype(np.uint8), WAKE) > 0
                    erase[i, y0:y1, x0:x1] |= (
                        near
                        & region
                        & (np.abs(picture.astype(np.float32) - rough).max(axis=2) > STANDOFF)
                    )
                placed[id(line)] = (i, shift)
                fitted[i].append((shape, letters, j > i, j))
                total = np.maximum(total, shape)
            else:
                # not placed: what colour finds of the line is taken as it is
                alpha = np.maximum(alpha, soft_alpha(line[i, y0:y1, x0:x1], picture))
                total = np.maximum(total, alpha)
        alphas[i] = total
        own_alpha[i] = alpha
    under = erase.copy()
    for i, total in alphas.items():
        y0, y1, x0, x1 = boxes[i]
        inked = np.zeros(frames.shape[1:3], np.uint8)
        inked[y0:y1, x0:x1] = total > 0.02
        under[i] |= cv2.dilate(inked, RIM) > 0
    if not under.any():
        return frames, alphas
    rows = np.flatnonzero(under.any(axis=(0, 2)))
    top, bottom = max(0, rows[0] - 64), min(H, rows[-1] + 65)
    band = frames[:, top:bottom].copy()
    # the fill reads the pixels it replaces (the letters would come back): they are first replaced
    # by a spatial fill, so nothing of the letters is left for it to copy
    for k in np.flatnonzero(under.any(axis=(1, 2))):
        hole = under[k, top:bottom].astype(np.uint8)
        band[k] = cv2.inpaint(band[k], hole, 3, cv2.INPAINT_TELEA)
    for a in range(0, len(frames), CHUNK):
        band[a : a + CHUNK] = source_comment_clean.fill(
            band[a : a + CHUNK].copy(), under[a : a + CHUNK, top:bottom].copy(), inpaint
        )
    out = (
        frames  # repaired in place: frame i is read only before it is written, and callers drop it
    )
    for i, (y0, y1, x0, x1) in boxes.items():
        seen = frames[i, y0:y1, x0:x1].astype(np.float32)
        filled = seen.copy()
        a, b = max(y0, top), min(y1, bottom)
        filled[a - y0 : b - y0] = band[i, a - top : b - top, x0:x1]
        total = alphas[i]
        alpha = own_alpha[i]
        edge = (cv2.dilate((total > 0.02).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0) | erase[
            i, y0:y1, x0:x1
        ]
        shown = np.where(edge[..., None], filled, seen)
        if os.environ.get("MIRROR_DUMP") == str(first + i):
            np.savez(
                Path(__file__).parent / "review" / "dump.npz",
                seen=seen,
                filled=filled,
                alpha=total,
                under=under[i, y0:y1, x0:x1],
            )
        # letters at full strength: the source's own pixels moved; the fill only under them, so no
        # fill error travels across
        source = np.where((alpha > 0.05)[..., None], filled, seen)
        flipped = (1 - alpha[:, ::-1])[..., None]
        result = seen[:, ::-1] + flipped * (shown - source[:, ::-1])
        for shape, letters, popping, _ in fitted[i]:
            # fading: the clear frame's letters drawn again at this frame's opacity. Moving the
            # translucent pixels themselves would need the background under them exactly.
            # a line popping in is opaque, only small
            strength = 1.0 if popping else opacity(seen, filled, shape, letters)
            weight = (shape * strength)[:, ::-1][..., None]
            result = result + weight * (letters[:, ::-1] - result)
        out[i, y0:y1, x0:x1] = result.clip(0, 255).astype(np.uint8)
    return out, alphas


def windows_of(plan):
    windows, run = [], []
    for k in sorted(plan):
        if run and k - run[-1] > 1:
            windows.append((run[0], run[-1]))
            run = []
        run.append(k)
    if run:
        windows.append((run[0], run[-1]))
    return windows


def render(source, start, duration, output, side_by_side, lines, texts=None, fps=30):
    axis = axis_of(lines)
    from replay import subtitle_sttn

    first, last = round(start * fps), round((start + duration) * fps) - 1
    plan, showings = plan_frames(lines, first, last, axis, fps, texts)
    inpaint = subtitle_sttn.Inpainter(
        STTN, checkpoint_sha=STTN_SHA[0], architecture_sha=STTN_SHA[1]
    )
    fixed = {}
    for a, b in windows_of(plan):
        # frames around the showing give the fill the background the letters hide
        lead = min(CONTEXT, a)
        frames = decode(source, (a - lead) / fps, b - a + 1 + lead + CONTEXT)
        repaired, _ = repaired_window(frames, plan, showings, a - lead, inpaint, axis)
        count = min(b - a + 1, len(repaired) - lead)
        fixed.update({a + i: repaired[lead + i] for i in range(count)})
    (Path(output).with_suffix(".plan.json")).write_text(
        json.dumps({str(k): v for k, v in plan.items()})
    )
    reader = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(start),
            "-t",
            str(duration),
            "-i",
            source,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ],
        stdout=subprocess.PIPE,
    )
    width = W * 2 if side_by_side else W
    writer = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{width}x{H}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-ss",
            str(start),
            "-t",
            str(duration),
            "-i",
            source,
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "h264_videotoolbox",
            "-b:v",
            "12M",
            "-c:a",
            "aac",
            "-shortest",
            output,
        ],
        stdin=subprocess.PIPE,
    )
    index = first
    while True:
        raw = reader.stdout.read(W * H * 3)
        if len(raw) < W * H * 3:
            break
        frame = np.frombuffer(raw, np.uint8).reshape(H, W, 3)
        out = fixed.get(index, frame)
        writer.stdin.write((np.hstack([frame, out]) if side_by_side else out).tobytes())
        index += 1
    writer.stdin.close()
    writer.wait()
    reader.wait()


if __name__ == "__main__":
    base, start, fps = Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
    source, clip_start, clip_length = sys.argv[4], float(sys.argv[5]), float(sys.argv[6])
    spans = mirror.intervals(base, start, fps)
    inside = [s for s in spans if s["end"] >= clip_start and s["start"] <= clip_start + clip_length]
    texts = {}
    lines = mirror.frame_lines(
        source, inside, base / "frames", Path(__file__).parent / "ocr", texts=texts
    )
    render(source, clip_start, clip_length, sys.argv[7], sys.argv[8] == "sbs", lines, texts)
