"""A bust copy's two layers kept apart: the picture behind her and her cut-out of it.

``python -m replay.source_layers EDIT_ROOT`` reads the recording's measured bust (``bust.json``
beside the copy) and writes, beside it, ``layers/background.mp4`` (the picture that fills the
canvas), ``layers/character.mp4`` (her cut-out at the panel's own size, over black) and
``layers/character-alpha.mp4`` (the grey mask that cuts her out), with ``layers/layers.json``
saying where each one goes. A viewer lays the two over each other and plays or exports them; the
copy the pipeline reads is the three composited, so both stay in step.

The copy is never rewritten: a recording whose stages already ran keeps its receipts. Only the
masks are made again when they are no longer beside the copy, and they are removed afterwards.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from replay import source_bust as busted
from replay import source_decodable as decodable
from replay.core import ReplayError
from replay.recordings import record
from replay.source_lead_in import video_pts, video_stream

RECORD = "layers.json"


def layer_paths(directory: Path) -> dict[str, Path]:
    """The three files a bust copy's layers are written to, inside ``directory``."""
    return {
        "background": directory / busted.LAYER_BACKGROUND,
        "character": directory / busted.LAYER_CHARACTER,
        "alpha": directory / busted.LAYER_ALPHA,
    }


def shape_of(recorded: dict[str, object]) -> busted.Placement:
    """The copy's measured composition, as its record kept it."""

    def box(key: str) -> tuple[int, int, int, int]:
        found = recorded.get(key)
        if not isinstance(found, list) or len(found) != 4:
            raise ReplayError(f"The bust copy's record has no {key}; remake the copy")
        values = tuple(int(str(item)) for item in found)
        return (values[0], values[1], values[2], values[3])

    return busted.Placement(
        crop=box("crop"), inset=box("window"), window=box("reading"), placed=box("placed")
    )


def masks_of(
    source: Path, directory: Path, reading: tuple[int, int, int, int], *, native: str,
    ffprobe: str,
) -> busted.Masks:  # fmt: skip
    """The copy's masks, made again when they are no longer beside it."""
    masks = busted.masks_for(
        source, directory, reading, matte=busted.matte_tool(native), ffprobe=ffprobe
    )
    return masks


def build(
    source: Path,
    directory: Path,
    shape: busted.Placement,
    *,
    ffmpeg: str,
    ffprobe: str,
    native: str,
) -> dict[str, object]:
    """Write the three layer files and their record; returns the record."""
    layers = directory / busted.LAYERS
    layers.mkdir(mode=0o700, exist_ok=True)
    stream = video_stream(source, ffprobe)
    _, audio = decodable.streams(source, ffprobe)
    masks = masks_of(source, directory, shape.window, native=native, ffprobe=ffprobe)
    for path in layer_paths(layers).values():
        path.unlink(missing_ok=True)
    subprocess.run(
        busted.layers_command(
            source,
            layers,
            shape,
            stream,
            audio,
            ffmpeg=ffmpeg,
            masks=masks.directory,
            copy=None,
            rate=masks.rate,
            frames=len(video_pts(source, ffprobe)),
        ),  # fmt: skip
        check=True,
    )
    document = busted.layers_record(shape, stream)
    (layers / RECORD).write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    return document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("edit_root", type=Path, help="The recording's edit root")
    parser.add_argument(
        "--directory",
        type=Path,
        default=None,
        help="The bust copy's directory, when it is not <edit_root>/bust",
    )
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument(
        "--native",
        default="edits/work/ocr-release-build-v1-native/build/arm64-apple-macosx/release/"
        "apple-pro-apps",
        help="The native binary whose foreground-matte measures her silhouette",
    )
    arguments = parser.parse_args(argv)
    try:
        directory = (
            arguments.directory if arguments.directory is not None else arguments.edit_root / "bust"
        )
        receipt = directory / busted.RECORD
        if not receipt.is_file():
            raise ReplayError(f"No bust copy is recorded at {receipt}")
        recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
        source = Path(str(recorded.get("source")))
        shape = shape_of(recorded)
        document = build(
            source,
            directory,
            shape,
            ffmpeg=arguments.ffmpeg,
            ffprobe=arguments.ffprobe,
            native=arguments.native,
        )
    except (OSError, ValueError, ReplayError, subprocess.CalledProcessError) as error:
        print(f"layers: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"directory": str(directory / busted.LAYERS), **document}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
