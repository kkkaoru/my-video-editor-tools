"""Prototype: find mirrored text intervals from sampled OCR, then unmirror it in place."""

import contextlib
import json
import re
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import detect

KANA = re.compile(r"[ぁ-ヺ一-鿿]")  # no prolonged-sound mark


def intervals(base: Path, start: float, fps: float, gap: float = 0.6, pad: float = 0.35):
    flipped, original = detect.load(base / "f.jsonl"), detect.load(base / "o.jsonl")
    samples = []
    for stem in sorted(flipped):
        for hit in detect.mirrored(flipped[stem], original.get(stem, [])):
            samples.append((start + int(stem) / fps, hit))
    groups = []
    for t, hit in samples:
        for g in groups:
            if t - g["end"] <= gap and any(detect.overlap(hit["box"], b) > 0.2 for b in g["boxes"]):
                g["end"] = t
                g["boxes"].append(hit["box"])
                g["hits"].append((t, hit))
                break
        else:
            groups.append({"start": t, "end": t, "boxes": [hit["box"]], "hits": [(t, hit)]})
    kept = []
    for g in groups:
        strong = [h for _, h in g["hits"] if h["confidence"] >= 0.5]
        chars = [set(KANA.findall(h["text"])) for _, h in g["hits"]]
        common = max((len(a & b) for i, a in enumerate(chars) for b in chars[i + 1 :]), default=0)
        if (
            len(strong) >= 2
            or (strong and common >= 3)
            or sum(h["confidence"] >= 0.9 for _, h in g["hits"]) >= 2
        ):
            xs = [b[0] for b in g["boxes"]]
            ys = [b[1] for b in g["boxes"]]
            x2 = [b[0] + b[2] for b in g["boxes"]]
            y2 = [b[1] + b[3] for b in g["boxes"]]
            kept.append(
                {
                    "start": g["start"] - pad,
                    "end": g["end"] + pad,
                    "box": [min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys)],
                    "lines": g["boxes"],
                    "text": max((h for _, h in g["hits"]), key=lambda h: h["confidence"])["text"],
                }
            )
    # merge groups overlapping in time and space (two lines of one caption)
    kept.sort(key=lambda k: k["start"])
    return kept


def text_mask(crop, line_height):
    """Letters: their warm fill (orange, yellow or cream) grown by the dark outline around it.

    The outline alone fails on a dark background, which it merges with.
    """
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    fill = ((h >= 5) & (h <= 35) & (s >= 35) & (v >= 140)).astype(np.uint8) * 255
    fill = cv2.morphologyEx(fill, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    grow = max(5, int(line_height * 0.22)) | 1
    grown = cv2.dilate(fill, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (grow, grow)))
    # A pale counter (32連) on white clothes has little fill to find; its dark outline closes it.
    outline = (((h <= 30) | (h >= 170)) & (s >= 70) & (v <= 150)).astype(np.uint8) * 255
    k = max(3, crop.shape[0] // 12) | 1
    closed = cv2.morphologyEx(
        outline, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    )
    closed = cv2.dilate(closed, np.ones((3, 3), np.uint8))
    if closed.mean() / 255 < 0.45:  # on a dark background the outline swallows the box
        pale = (h >= 5) & (h <= 35) & (s >= 20) & (v >= 150)
        count, labels = cv2.connectedComponents(closed)
        for label in range(1, count):
            part = labels == label
            if pale[part].mean() >= 0.15:  # dark scenery inside the box holds no letter fill
                grown[part] = 255
    return grown


def repair(frame, rects, masks=None):
    """Unmirror each line in place: its rectangle's letters are flipped about the rectangle's
    centre.

    ``masks`` (one per rectangle) replaces the letters found on this frame: text fading in or out
    keeps its place but loses the colour the mask looks for. Returns the masks used.
    """
    H, W = frame.shape[:2]
    used = []
    for index, (x, y, w, h) in enumerate(rects):
        x0, y0 = max(0, int((x - 0.06 * w) * W)), max(0, int((y - 0.25 * h) * H))
        x1, y1 = min(W, int((x + 1.06 * w) * W)), min(H, int((y + 1.25 * h) * H))
        crop = frame[y0:y1, x0:x1]
        mask = (
            text_mask(crop, h * H)
            if masks is None
            else (None if masks[index] is None else masks[index].copy())
        )
        if mask is None or mask.shape != crop.shape[:2] or not mask.any():
            used.append(None)
            continue
        # Flip about the line's own centre (the OCR rectangle): letters plus a handle beside them
        # would put the centre off the text and move it sideways.
        centre = int((x + w / 2) * W) - x0
        cols = np.flatnonzero(mask.any(axis=0))
        half = min(max(centre - cols[0], cols[-1] + 1 - centre), centre, crop.shape[1] - centre)
        a, b = centre - half, centre + half
        mask[:, :a] = 0
        mask[:, b:] = 0
        used.append(mask.copy())
        background = cv2.inpaint(crop, mask, 5, cv2.INPAINT_TELEA)
        if masks is not None:
            # A carried mask is used only while letters are still there: once the text has gone,
            # the frame under the mask is just the background, and flipping it would mirror that.
            inside = mask > 0
            contrast = np.abs(crop.astype(np.int16) - background.astype(np.int16)).max(axis=2)[
                inside
            ]
            if np.percentile(contrast, 90) < 25:
                used.append(None)
                continue
        text, flipped = crop.copy(), np.zeros_like(mask)
        text[:, a:b] = crop[:, a:b][:, ::-1]
        flipped[:, a:b] = mask[:, a:b][:, ::-1]
        alpha = cv2.GaussianBlur(flipped, (5, 5), 0)[..., None] / 255.0
        frame[y0:y1, x0:x1] = (text * alpha + background * (1 - alpha)).astype(np.uint8)
    return used


def merged(boxes):
    """Boxes of one line read on nearby frames, joined while they overlap."""
    rects = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if detect.overlap(rects[i], rects[j]) > 0.1:
                    rects[i] = union([rects[i], rects[j]])
                    del rects[j]
                    changed = True
                    break
            if changed:
                break
    return rects


def frame_lines(source, spans, work: Path, ocr: Path, fps=30, margin=0.5, texts=None):
    """Every frame's mirrored lines inside each span (the text moves while it animates)."""
    lines = {}
    for span in spans:
        a, b = span["start"] - margin, span["end"] + margin
        d = (
            work / f"span-{a:.2f}-{b:.2f}"
        )  # keyed by time: runs over other clip ranges share the cache
        if not (d / "f.jsonl").exists():
            for sub in ("o", "f"):
                (d / sub).mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-ss",
                    f"{a:.3f}",
                    "-t",
                    f"{b - a:.3f}",
                    "-i",
                    source,
                    "-vf",
                    f"fps={fps}",
                    "-start_number",
                    "0",
                    str(d / "o/%05d.png"),
                    "-vf",
                    f"fps={fps},hflip",
                    "-start_number",
                    "0",
                    str(d / "f/%05d.png"),
                ],
                check=True,
            )
            for sub in ("o", "f"):
                files = sorted(str(p) for p in (d / sub).glob("*.png"))
                chunks = [files[i : i + 30] for i in range(0, len(files), 30)]
                with contextlib.ExitStack() as outputs:
                    procs = [
                        subprocess.Popen(
                            [str(ocr), *c],
                            stdout=outputs.enter_context((d / f"{sub}-{i:03d}.part").open("w")),
                        )
                        for i, c in enumerate(chunks)
                    ]
                    for proc in procs:
                        proc.wait()
                (d / f"{sub}.jsonl").write_text(
                    "".join(p.read_text() for p in sorted(d.glob(f"{sub}-*.part")))
                )
            for sub in ("o", "f"):
                for png in (d / sub).glob("*.png"):
                    png.unlink()
        flipped, original = detect.load(d / "f.jsonl"), detect.load(d / "o.jsonl")
        for stem, rows in flipped.items():
            x, y, w, h = span["box"]
            region = [0.0, y - h, 1.0, 3 * h]  # animated text slides sideways, not far up or down
            hits = [
                h
                for h in detect.mirrored(rows, original.get(stem, []))
                if detect.overlap(h["box"], region) > 0.5
            ]
            if hits:
                lines[round((a + int(stem) / fps) * fps)] = [h["box"] for h in hits]
                if texts is not None:  # what each box reads, to tell one showing from the next
                    texts[round((a + int(stem) / fps) * fps)] = [h["text"] for h in hits]
    return lines


def nearest(lines, index, reach=6):
    """Boxes of the frames around this one: OCR reads a moving line only in part on some frames."""
    boxes = [b for k in range(index - reach, index + reach + 1) for b in lines.get(k, [])]
    return boxes or None


def union(boxes):
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    return [x0, y0, max(b[0] + b[2] for b in boxes) - x0, max(b[1] + b[3] for b in boxes) - y0]


def render(source, start, duration, spans, output, side_by_side, lines=None):
    W, H, fps = 1080, 1920, 30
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
    ow = W * 2 if side_by_side else W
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
            f"{ow}x{H}",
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
    from collections import deque

    fade = round(0.6 * fps)  # text fades in and out in place over a few tenths of a second
    pending = deque()  # (frame, original, index) not yet written, waiting for a detection ahead
    last = None  # (index, rects, masks) of the latest repaired detection

    def emit(frame, original):
        out = np.hstack([original, frame]) if side_by_side else frame
        writer.stdin.write(out.tobytes())

    index = 0
    while True:
        raw = reader.stdout.read(W * H * 3)
        if len(raw) < W * H * 3:
            break
        frame = np.frombuffer(raw, np.uint8).reshape(H, W, 3).copy()
        original = frame.copy()
        t = start + index / fps
        boxes = nearest(lines, round(t * fps)) if lines is not None else None

        def area(masks):
            return sum(int((m > 0).sum()) for m in masks if m is not None)

        if boxes:
            rects = merged(boxes)
            trial = frame.copy()
            masks = repair(trial, rects)
            if last is not None and index - last[0] <= fade and area(masks) < 0.5 * area(last[2]):
                # the text is fading: its colour is gone but its place is the last strong frame's
                repair(frame, last[1], last[2])
                emit(frame, original)
                index += 1
                continue
            frame = trial
            for old, old_original, old_index in pending:  # fading in before this detection
                if index - old_index <= fade:
                    repair(old, rects, masks)
                emit(old, old_original)
            pending.clear()
            last = (index, rects, masks)
            emit(frame, original)
        else:
            if last is not None and index - last[0] <= fade:  # fading out after the last one
                repair(frame, last[1], last[2])
                emit(frame, original)
            else:
                pending.append((frame, original, index))
                while len(pending) > fade:
                    emit(*pending.popleft()[:2])
        index += 1
    for old, old_original, _ in pending:
        emit(old, old_original)
    writer.stdin.close()
    writer.wait()
    reader.wait()


if __name__ == "__main__":
    base, start, fps = Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
    spans = intervals(base, start, fps)
    for s in spans:
        print(
            f"{s['start']:7.2f}-{s['end']:7.2f} {s['text']} box={[round(v, 3) for v in s['box']]}"
        )
    (base / "spans.json").write_text(json.dumps(spans, ensure_ascii=False, indent=1))
    if len(sys.argv) > 4:
        clip_start, clip_length = float(sys.argv[5]), float(sys.argv[6])
        inside = [
            s for s in spans if s["end"] >= clip_start and s["start"] <= clip_start + clip_length
        ]
        lines = frame_lines(sys.argv[4], inside, base / "frames", Path(__file__).parent / "ocr")
        render(
            sys.argv[4], clip_start, clip_length, spans, sys.argv[7], sys.argv[8] == "sbs", lines
        )
