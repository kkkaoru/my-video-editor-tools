"""Mirrored text per sampled frame: a confident line read only after a horizontal flip."""

import json
import re
import sys
from pathlib import Path

JAPANESE = re.compile(r"[぀-ヿ一-鿿]")


def load(path):
    rows = {}
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        rows[Path(row["path"]).stem] = row["lines"]
    return rows


def overlap(a, b):
    x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    return x * y / min(a[2] * a[3], b[2] * b[3])


def mirrored(flipped, original):
    hits = []
    for line in flipped:
        japanese = len(JAPANESE.findall(line["text"]))
        # a short counter such as 32連 is one kanji, read confidently
        if line["confidence"] < 0.3 or (
            japanese < 2
            and not (line["confidence"] >= 0.9 and japanese and len(line["text"].strip()) >= 2)
        ):
            continue
        x, y, w, h = line["box"]
        box = [1 - x - w, y, w, h]  # where it sits in the unflipped frame
        if any(o["confidence"] >= 0.5 and overlap(box, o["box"]) > 0.3 for o in original):
            continue
        hits.append({"text": line["text"], "box": box, "confidence": line["confidence"]})
    return hits


if __name__ == "__main__":
    base, start, fps = Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])
    flipped, original = load(base / "f.jsonl"), load(base / "o.jsonl")
    for stem in sorted(flipped):
        hits = mirrored(flipped[stem], original.get(stem, []))
        if hits:
            t = start + int(stem) / fps
            print(f"{t:8.1f}", " | ".join(f"{h['text']}({h['confidence']:.1f})" for h in hits))


def orange_share(png, box):
    import cv2

    image = cv2.imread(str(png))
    h, w = image.shape[:2]
    x, y, bw, bh = box
    crop = image[int(y * h) : int((y + bh) * h), int(x * w) : int((x + bw) * w)]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    orange = (hue >= 5) & (hue <= 25) & (sat >= 110) & (val >= 90)
    return float(orange.mean())
