"""Checks a joined export against its plain render: every caption is drawn when it speaks,
and nothing is drawn in the gaps between captions.

The two renders differ only where the captions, icons and nameplate are drawn, so a sample
whose frames are identical has nothing drawn and a sample that changed has something drawn.
Positions are not checked: a delivery places captions per frame (above a face, top, bottom),
so the drawn row differs from the saved plan's y.

    python3 TranscriptViewer/scripts/check-join-captions.py \
        --out JOINED.mp4 --ref PLAIN.mp4 --expect JOIN-EXPECT.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# A caption covers a few percent of the frame; two encodes of the same footage differ in
# well under a thousandth of it.
DRAWN = 0.002
EMPTY = 0.0005
DRAWN_PIXEL = 12


def parse() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="the joined export")
    parser.add_argument("--ref", required=True, help="the same join without captions")
    parser.add_argument("--expect", required=True, help="the captions the join should draw")
    return parser.parse_args()


def frame(path: str, when: float, width: int, height: int) -> bytes:
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{when:.3f}",
        "-i",
        path,
        "-frames:v",
        "1",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-",
    ]
    return subprocess.run(command, capture_output=True, check=True).stdout[: width * height]


def changed(out: str, ref: str, when: float, width: int, height: int) -> float:
    drawn = frame(out, when, width, height)
    plain = frame(ref, when, width, height)
    if not drawn or not plain:
        raise SystemExit(f"no frame at {when:.2f}s")
    over = sum(1 for a, b in zip(drawn, plain, strict=True) if abs(a - b) > DRAWN_PIXEL)
    return over / (width * height)


def moving(ref: str, when: float, width: int, height: int) -> bool:
    """Whether the plain render's own next frame differs, so a difference there proves nothing."""
    here = frame(ref, when, width, height)
    next_frame = frame(ref, when + 1 / 30, width, height)
    if not here or not next_frame:
        return True
    over = sum(1 for a, b in zip(here, next_frame, strict=True) if abs(a - b) > DRAWN_PIXEL)
    return over / (width * height) > EMPTY


def main() -> int:
    arguments = parse()
    expected = json.loads(Path(arguments.expect).read_text(encoding="utf-8"))
    width = int(expected["width"])
    height = int(expected["height"])
    failures: list[str] = []
    counted = {"caption": 0, "icon": 0, "empty": 0}
    skipped = 0
    for kind, limit, wanted in (
        ("caption", DRAWN, expected["captions"]),
        ("icon", DRAWN, expected["icons"]),
        ("empty", EMPTY, expected["empty"]),
    ):
        for item in wanted:
            when = float(item["sample"])
            if kind == "empty" and moving(arguments.ref, when, width, height):
                # Footage in motion differs between two encodes of it; only a still frame
                # shows a drawn caption by itself.
                skipped += 1
                continue
            fraction = changed(arguments.out, arguments.ref, when, width, height)
            counted[kind] += 1
            if kind == "empty":
                if fraction > limit:
                    failures.append(
                        f"nothing should be drawn at {when:.2f}s ({fraction:.4f} changed)"
                    )
                continue
            if fraction < limit:
                name = item.get("text") or item.get("speaker")
                failures.append(
                    f"{kind} {name!r} is not drawn at {when:.2f}s ({fraction:.4f} changed)"
                )
    for kind, count in counted.items():
        print(f"{kind}: {count} checked")
    if skipped:
        print(f"empty: {skipped} skipped for moving footage")
    for failure in failures[:40]:
        print(f"FAIL {failure}")
    if len(failures) > 40:
        print(f"FAIL ... and {len(failures) - 40} more")
    missing = [kind for kind, count in counted.items() if count == 0 and expected[f"{kind}s"]]
    if missing:
        print(f"FAIL nothing was checked for {', '.join(missing)}")
    print("PASS" if not failures and not missing else "FAIL")
    return 0 if not failures and not missing else 1


if __name__ == "__main__":
    sys.exit(main())
