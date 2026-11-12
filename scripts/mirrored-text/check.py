"""Readability check of a before/after clip: the game text the mirrored source shows must read
the same in the repaired half. Expected text = OCR of the source's game-text band flipped about the
game's axis; a frame fails when the repaired band does not read that text. The band is fixed, not
the plan under test, so a plan that drops or doubles a line cannot change what is expected.
Writes <clip>.readable.json per showing."""

import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

W, H, FPS = 1080, 1920, 30
READABLE = 0.5  # OCR confidence from which the source's flipped text counts as shown
SAME = 0.6  # text similarity from which the repaired line counts as read


def text_of(rows):
    """The game's own text: Japanese and counter digits. Viewer comments and UI numbers in the
    rectangle are Latin or lone digits and must not become the expected text."""
    rows = [
        r
        for r in rows
        if r["confidence"] >= 0.3 and re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", r["text"])
    ]
    text = "".join(
        r["text"] for r in sorted(rows, key=lambda r: (round(r["box"][1], 1), r["box"][0]))
    )
    return "".join(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff0-9]", text))


def confidence_of(rows):
    return max((r["confidence"] for r in rows), default=0.0)


AXIS = 0.402  # the game's screen centre (mirror2.MEASURED_AXIS)
BAND = (
    0,
    round(2 * AXIS * W),
    round(0.40 * H),
    round(0.62 * H),
)  # where every game line shows, symmetric about the axis


def judge(work, crops):
    """crops: (key, source crop flipped, repaired crop). Per key the source reads: what it says,
    what the repair says, and whether they match."""
    work.mkdir(parents=True, exist_ok=True)
    paths = []
    for key, want, got in crops:
        for kind, image in (("want", want), ("got", got)):
            path = work / f"{key}-{kind}.png"
            cv2.imwrite(str(path), image)
            paths.append(str(path))
    chunks = [paths[i : i + 40] for i in range(0, len(paths), 40)]
    results = {}
    for group in (chunks[i : i + 8] for i in range(0, len(chunks), 8)):
        procs = [
            subprocess.Popen(
                [str(Path(__file__).parent / "ocr"), *c], stdout=subprocess.PIPE, text=True
            )
            for c in group
        ]
        for p in procs:
            for line in p.communicate()[0].splitlines():
                row = json.loads(line)
                results[Path(row["path"]).stem] = row["lines"]
    for path in paths:
        Path(path).unlink()
    frames = {}
    for key in sorted({k.rsplit("-", 1)[0] for k in results}):
        want, got = results.get(key + "-want", []), results.get(key + "-got", [])
        if confidence_of(want) < READABLE or len(text_of(want)) < 2:
            continue  # the source itself does not read here (pop-in, fade)
        # share of the expected characters read in order; other text the band holds does not count
        # against it
        blocks = difflib.SequenceMatcher(
            None, text_of(want), text_of(got), autojunk=False
        ).get_matching_blocks()
        same = sum(b.size for b in blocks) / len(text_of(want))
        frames[key] = {
            "want": text_of(want),
            "got": text_of(got),
            "same": round(same, 2),
            "ok": same >= SAME,
        }
    return frames


def frames_of(path, start=None, frames=None, width=W):
    """Raw frames of a video; from the original at the clip's start when given (exact frames, so the
    expected side is the same however often the clip is rendered)."""
    seek = ["-ss", f"{start:.3f}"] if start is not None else []
    count = ["-frames:v", str(frames)] if frames else []
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            *seek,
            "-i",
            path,
            *count,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )  # the original is left unread past the clip
    while len(raw := proc.stdout.read(width * H * 3)) == width * H * 3:
        yield np.frombuffer(raw, np.uint8).reshape(H, width, 3)


def clip_crops(clip, start, source):
    x0, x1, y0, y1 = BAND
    # the expected side from the original, not the clip's re-encoded left half
    originals = frames_of(source, start)
    for n, frame in enumerate(frames_of(clip, width=2 * W)):
        original = next(originals, None)
        if original is None:
            break
        yield (
            f"{round(start * FPS) + n:06d}-0",
            original[y0:y1, x0:x1][:, ::-1],
            frame[y0:y1, W + x0 : W + x1],
        )


def main(clip, start, source):
    frames = judge(Path(clip).with_suffix(".check"), clip_crops(clip, start, source))
    showings, run = [], []
    for key in sorted(frames):
        k = int(key.split("-")[0])
        if run and k - int(run[-1].split("-")[0]) > 12:
            showings.append(run)
            run = []
        run.append(key)
    if run:
        showings.append(run)
    report = []
    for keys in showings:
        ok = sum(frames[k]["ok"] for k in keys)
        texts = [frames[k]["want"] for k in keys]
        report.append(
            {
                "start": int(keys[0].split("-")[0]) / FPS,
                "end": int(keys[-1].split("-")[0]) / FPS,
                "text": max(set(texts), key=texts.count),
                "frames": len(keys),
                "readable": ok,
            }
        )
    Path(clip).with_suffix(".readable.json").write_text(
        json.dumps({"showings": report, "frames": frames}, ensure_ascii=False, indent=1)
    )
    total, ok = len(frames), sum(f["ok"] for f in frames.values())
    print(
        f"line-frames the source shows: {total};"
        f" read in the result: {ok} ({100 * ok / max(total, 1):.1f}%)"
    )
    for row in report:
        print(
            f"  {row['start']:7.2f}-{row['end']:7.2f}s"
            f" {row['readable']:4d}/{row['frames']:4d}  {row['text']}"
        )
    return ok == total


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1], float(sys.argv[2]), sys.argv[3]) else 1)
