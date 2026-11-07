"""A wide source recomposed for the vertical canvas as a stack of its own regions.

Applied when the recording's ``video-config.json`` orientation holds a ``stack``
(``video_config.stack``): each panel, top to bottom, is a crop of the source scaled to the canvas's
width and the panel's height, nothing added around it: a character at the frame's edge is centred
by a crop as wide on each side of it as the frame allows, which enlarges it (the user rejected a
blurred fill beside a narrower panel, 2026-11-08). A stream's game picture over its character's
corner is the case it was made for: the regions are fixed, so no tracking runs, and what the panels
leave out (a band of burned-in captions) is never seen again by the rest of the pipeline.

Audio, clocks and captions stay bound to the prepared copy, so panels changed later only change the
picture: ``relaid`` makes another copy with the same frames for the composition to read.

Every frame keeps its PTS; video is HEVC as in ``source_decodable``, audio is copied or made ALAC
as there. No ``+faststart``: only local tools read this copy, and moving the index of a 15 GB file
to its front lost the file's last 5.8 MB, exactly the index's size (2026-11-07, FFmpeg 9.0.2, exit
code 0; the PTS check below caught it). The derived file keeps the source's name in the
``source-vertical`` directory beside a
record in the same form as ``source_vertical``'s; a rerun reuses it while its inputs and output
still match the record.
"""

import hashlib
import json
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from replay import source_decodable as decodable
from replay import video_config
from replay.core import ReplayError
from replay.recordings import record
from replay.source_lead_in import BITRATE, COLOUR, sha256, video_pts, video_stream
from replay.source_vertical import RECORD
from replay.yolo_track import probe_video

CODE_VERSION = "stack-v1"
IDENTITY = ("source", "sourceSize", "sourceSHA256", "codeVersion", "output")


@dataclass(frozen=True, slots=True)
class Stack:
    """The panels, top to bottom (crop in source pixels, height on the canvas), and what they
    leave out of the picture."""

    panels: tuple[tuple[video_config.Box, int], ...]
    left_out: tuple[video_config.Box, ...]


def intent(edit_root: Path) -> Stack | None:
    """The recording's stack, or None when its orientation is anything else."""
    present, orientation = video_config.setting(edit_root, "orientation")
    if not present or orientation in ("source", video_config.REFRAME):
        return None
    panels, left_out = video_config.stack(orientation)
    return Stack(tuple(panels), tuple(left_out))


def graph(stack: Stack) -> str:
    """The filter graph: the source split, each part cropped and scaled, the parts stacked."""
    width = video_config.STACK_CANVAS[0]
    names = [f"p{index}" for index in range(len(stack.panels))]
    split = "".join(f"[{name}]" for name in names)
    parts = [
        # setsar: a panel's shape a pixel off would make the movie 1081 wide for AVFoundation.
        f"[{name}]crop={w}:{h}:{x}:{y},scale={width}:{height}:flags=lanczos,setsar=1[{name}s]"
        for name, ((x, y, w, h), height) in zip(names, stack.panels, strict=True)
    ]
    stacked = "".join(f"[{name}s]" for name in names)
    return ";".join(
        [f"[0:v]split={len(names)}{split}", *parts, f"{stacked}vstack=inputs={len(names)}[v]"]
    )


def render_command(
    source: Path,
    output: Path,
    stack: Stack,
    stream: dict[str, object],
    audio: dict[str, object],
    *,
    ffmpeg: str,
) -> list[str]:
    colour = [
        argument
        for key, option in COLOUR
        if isinstance(stream.get(key), str) and stream[key] != "unknown"
        for argument in (option, str(stream[key]))
    ]
    audio_codec = (
        ["-c:a", "copy"]
        if audio.get("codec_name") in decodable.AUDIO_CODECS
        else ["-c:a", "alac", "-sample_fmt", "s32p"]
    )
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-filter_complex", graph(stack),
        "-map", "[v]", "-map", "0:a", "-fps_mode", "passthrough",
        "-enc_time_base", str(Fraction(str(stream["time_base"]))),
        "-c:v", "hevc_videotoolbox", "-b:v", BITRATE, "-tag:v", "hvc1", *colour, *audio_codec,
        str(output),
    ]  # fmt: skip


def panels_of(stack: Stack) -> list[object]:
    return [[list(crop), height] for crop, height in stack.panels]


def prepared(source: Path, directory: Path, stack: Stack, *, ffmpeg: str, ffprobe: str) -> Path:
    """The verified recomposed copy of ``source``, made once: later panels do not replace it."""
    if directory.resolve() == source.resolve().parent:
        raise ReplayError("The stacked copy needs a directory apart from its source")
    width, height, _ = probe_video(source, ffprobe)
    for (x, y, crop_width, crop_height), _ in stack.panels:
        if x + crop_width > width or y + crop_height > height:
            raise ReplayError("A stack panel lies outside the source frame")
    output, receipt = directory / source.name, directory / RECORD
    expected = {
        "source": str(source),
        "sourceSize": source.stat().st_size,
        "sourceSHA256": sha256(source),
        "panels": panels_of(stack),
        "leftOut": [list(box) for box in stack.left_out],
        "codeVersion": CODE_VERSION,
        "output": str(output),
    }
    if receipt.exists():
        recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
        if {key: recorded.get(key) for key in IDENTITY} != {
            key: expected[key] for key in IDENTITY
        } or recorded.get("outputSHA256") != sha256(output):
            raise ReplayError("The stacked copy no longer matches its record; remove it to redo")
        return output
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = video_stream(source, ffprobe)
    _, audio = decodable.streams(source, ffprobe)
    pts = video_pts(source, ffprobe)
    partial = directory / f"partial-{output.name}"
    partial.unlink(missing_ok=True)
    subprocess.run(render_command(source, partial, stack, stream, audio, ffmpeg=ffmpeg), check=True)
    if video_pts(partial, ffprobe) != pts:
        raise ReplayError("The stacked copy moved a source frame; it is not used")
    partial.rename(output)
    receipt.write_text(
        json.dumps({**expected, "frames": len(pts), "outputSHA256": sha256(output)}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    return output


def relaid(stack: Stack, source: Path, directory: Path, *, ffmpeg: str, ffprobe: str) -> Path:
    """The picture to compose the recording from: ``source``, or a copy with ``stack``'s panels
    when they changed after ``directory``'s copy was prepared."""
    original = record(json.loads((directory / RECORD).read_text(encoding="utf-8")))
    panels = panels_of(stack)
    if original.get("panels") == panels:
        return source
    if source.parent != directory:
        raise ReplayError("A lead-in copy's frames are not the new panels': prepare it again")
    digest = hashlib.sha256(json.dumps(panels).encode()).hexdigest()[:12]
    return prepared(
        Path(str(original["source"])),
        directory / f"layout-{digest}",
        stack,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
    )
