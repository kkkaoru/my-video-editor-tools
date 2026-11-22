"""A multi-speaker vertical delivery whose picture is the moving source, not a still.

``replay.multi_speaker_still`` lays a fixed frame of the speakers under their caption rows. When
the characters move (rFIx2h_yonE, 2026-11-13: two 3D characters side by side, a chat column and
question cards beside them), the same layout takes the source video instead: a window of the size
of ``still.crop`` over every kept frame, scaled to the canvas width at the bottom, over the
still's blurred backdrop with the same feathered top edge. A 9:16 crop of the source height
cannot hold two characters side by side, so the window is wider than tall and the caption rows sit
above it.

The window rests at ``still.crop`` and slides sideways only as far as keeps every speaker's face
in it with ``MARGIN`` to spare (``target``): a sample's faces give the offsets that hold them,
the rest offset is the nearest of those. The shift a neighbouring sample needs is held
(``HOLD_SAMPLES``) and eased by a ``SMOOTH_SECONDS`` moving average, so a still pair keeps a
still frame and a rocking one a steady shifted frame. Measured on rFIx2h_yonE (Vision, every
second): the rest window held 3618 of 3620 two-face samples; the faces leaving it were one
character rocking out of it near the end (left face x 527 to 845 from second to second).
Only the horizontal offset moves; the vertical stays at ``still.crop`` (``window`` reports any
face it misses).

With the config's ``panels`` each speaker has a window of its own (``panel_offsets``): the faces
are split midway between the speakers' median face centres, each window rests centred on its
speaker and follows only that speaker's faces as above, and the windows lie side by side on the
canvas, the later fading in over their overlap, above the same footage blurred and darkened
(rFIx2h_yonE pattern D, 2026-11-13: 460 source pixels each at 580, faces outside 6 of 10729,
each a face jumping over 150 pixels within a second).

- ``faces``: Apple Vision face rectangles (``video_head_detect``) every ``--step`` seconds of the
  source, the evidence the window follows and is checked by.
- ``window``: how many samples' speaker faces (at least ``MIN_FACE_SHARE`` of the width, right
  of ``--left``, a chat column) the following window holds, those it misses, and the box holding a
  ``--percentile`` of the faces' edges.
- ``picture``: the delivery movie: the kept source frames (``edit.json``'s ``kept``, chosen by
  frame index so the picture never drifts from the cut audio), cropped by the following window,
  scaled and overlaid on the still, with ``delivered.wav``. ``multi_speaker_still render --reuse``
  then adds the captions.

    python -m replay.multi_speaker_follow faces SOURCE NATIVE OUTPUT --duration S [--step 1.0]
    python -m replay.multi_speaker_follow window CONFIG FACES WIDTH [--left 0] [--percentile 99]
    python -m replay.multi_speaker_follow picture CONFIG SOURCE FACES WORK STILL MOVIE [--left 0]
"""

import argparse
import json
import math
import subprocess
import sys
import wave
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image

from replay import source_vertical
from replay.core import ReplayError
from replay.multi_speaker_config import Config, Span, load
from replay.multi_speaker_still import CANVAS, feather_mask, panel_height, panel_masks
from replay.recordings import record

BATCH = 8  # video_head_detect's most frames a request
# Of the source width (120 px at 1920): smaller boxes are faces in a card or the chat, not a
# speaker. A fixed 120 px dropped every face of a 1280 px source (t__ULrIUydE: 95 to 115 px).
MIN_FACE_SHARE = 0.0625
FRAME_RATE = 30
PAIR = 2  # faces of the two speakers
BOX_KEYS = ("x", "y", "width", "height")
VIDEO_BITRATE = "10M"
MARGIN = 24  # source pixels kept between a face and the window's side
HOLD_SAMPLES = 1  # on each side
SMOOTH_SECONDS = 1.0
BLUR_SHRINK = 24  # the panels' backdrop: their footage at this fraction of the canvas, blurred
BLUR_SIGMA = 3
BACKDROP_LEVEL = 0.45  # darkened, so the captions above read on it

Box = tuple[float, float, float, float]


def sample_times(duration: float, step: float) -> list[float]:
    """Every ``step`` seconds from 0 up to, not at, ``duration``."""
    return [round(index * step, 3) for index in range(math.ceil(duration / step))]


def detect(
    source: Path, native: str, times: Sequence[float], work: Path
) -> list[dict[str, object]]:
    """Vision's face boxes ``[x, y, width, height]`` (top-left source pixels) at each time."""
    request = work / "faces-request.json"
    found: list[dict[str, object]] = []
    for first in range(0, len(times), BATCH):
        chunk = times[first : first + BATCH]
        request.write_text(json.dumps({"path": str(source.resolve()), "samples": [
            {"timeSeconds": at} for at in chunk]}), encoding="utf-8")  # fmt: skip
        result = subprocess.run(
            [native, "measure-media", "video_head_detect", str(request.resolve())],
            capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or len(rows) != len(chunk):
            raise ReplayError("The face detector returned a different number of frames")
        for at, row in zip(chunk, rows, strict=True):
            faces = record(row).get("faces")
            if not isinstance(faces, list):
                raise ReplayError("The face detector returned no face list")
            boxes = [[round(float(str(record(face)[key])), 1) for key in BOX_KEYS]
                     for face in faces]  # fmt: skip
            found.append({"t": at, "faces": boxes})
    request.unlink(missing_ok=True)
    return found


def speaker_faces(
    samples: Sequence[dict[str, object]], left: float, source_width: int
) -> list[list[Box]]:
    """Each sample's faces that can be a speaker's: at least ``MIN_FACE_SHARE`` of
    ``source_width`` wide and starting right of ``left`` (a chat column's icons)."""
    smallest = MIN_FACE_SHARE * source_width
    found = []
    for sample in samples:
        faces = sample["faces"]
        if not isinstance(faces, list):
            raise ReplayError("The face evidence holds no face lists")
        boxes = [(float(face[0]), float(face[1]), float(face[2]), float(face[3])) for face in faces]
        found.append([box for box in boxes if box[2] >= smallest and box[0] >= left])
    return found


def inside(box: Box, crop: tuple[int, int, int, int]) -> bool:
    x, y, width, height = crop
    return box[0] >= x and box[1] >= y and box[0] + box[2] <= x + width and \
        box[1] + box[3] <= y + height  # fmt: skip


def bounds(boxes: Sequence[Box], width: int) -> tuple[float, float]:
    """The left offsets whose ``width`` holds every box ``MARGIN`` inside: low, high (low above
    high when none can: faces wider apart than the window); unbounded without boxes."""
    if not boxes:
        return -math.inf, math.inf
    return max(box[0] + box[2] for box in boxes) + MARGIN - width, min(
        box[0] for box in boxes
    ) - MARGIN


def target(boxes: Sequence[Box], rest: int, width: int) -> float:
    """``rest`` while it holds every box (t__ULrIUydE: three faces fill a 600 px window, and
    keeping ``MARGIN`` from them shook a still background by their every pixel), else the offset of
    ``bounds`` nearest it; midway when no offset can hold the boxes."""
    if all(rest <= box[0] and box[0] + box[2] <= rest + width for box in boxes):
        return float(rest)
    low, high = bounds(boxes, width)
    return min(max(float(rest), low), high) if low <= high else (low + high) / 2


def held_goal(near: Sequence[float], own: tuple[float, float], rest: int) -> float:
    """The goal farthest from ``rest`` among ``near``, as far as still holds this sample's own
    faces (``own``: their ``bounds``): a neighbour's shift the other way never pushes them out."""
    farthest = max(near, key=lambda goal: abs(goal - rest))
    low, high = own
    return min(max(farthest, low), high) if low <= high else farthest


def offsets(
    faces: Sequence[Sequence[Box]],
    times: Sequence[float],
    *,
    crop: tuple[int, int, int, int],
    source_width: int,
    frames: int,
) -> list[int]:
    """The window's even left offset at each source frame: each sample's ``target``, the one
    farthest from rest within ``HOLD_SAMPLES`` samples (a character rocking in and out of the rest
    window keeps the window shifted rather than chasing her) while it holds the sample's own faces
    (``held_goal``), held until the next sample, eased by
    a ``SMOOTH_SECONDS`` moving average (shorter than the hold, so the window is fully shifted at
    every sample that needs it) and kept inside the source."""
    rest, width = crop[0], crop[2]
    goals = [target(boxes, rest, width) for boxes in faces]
    near = [goals[max(0, index - HOLD_SAMPLES) : index + HOLD_SAMPLES + 1]
            for index in range(len(goals))]  # fmt: skip
    steady = [held_goal(row, bounds(boxes, width), rest)
              for row, boxes in zip(near, faces, strict=True)]  # fmt: skip
    starts = np.searchsorted(np.round(np.asarray(times) * FRAME_RATE), np.arange(frames), "right")
    held = np.asarray([float(rest), *steady])[starts]
    size = max(1, round(SMOOTH_SECONDS * FRAME_RATE))
    padded = np.pad(held, (size // 2, size - 1 - size // 2), mode="edge")
    eased = np.convolve(padded, np.ones(size) / size, mode="valid")
    bounded = np.clip(eased, 0, source_width - width)
    return [2 * math.floor(value / 2) for value in bounded.tolist()]


def split_x(faces: Sequence[Sequence[Box]]) -> float:
    """The source x between the speakers: midway between the median centres of the leftmost and
    the rightmost face of every sample showing a pair."""
    pairs = [sorted(box[0] + box[2] / 2 for box in boxes) for boxes in faces if len(boxes) >= PAIR]
    if not pairs:
        raise ReplayError("The face evidence shows the speakers together nowhere")
    return float(np.median([row[0] for row in pairs]) + np.median([row[-1] for row in pairs])) / 2


def sides(faces: Sequence[Sequence[Box]], split: float) -> list[list[list[Box]]]:
    """Each sample's faces as the left speaker's and the right one's, by their centre."""
    return [[[box for box in boxes if (box[0] + box[2] / 2 < split) == (side == 0)]
             for boxes in faces] for side in range(PAIR)]  # fmt: skip


def panel_offsets(
    faces: Sequence[Sequence[Box]], times: Sequence[float], *, config: Config,
    source_width: int, frames: int,
) -> list[list[int]]:  # fmt: skip
    """With ``panels``, each speaker's window offsets: ``offsets`` over that speaker's own faces,
    resting where it centres the speaker's median face."""
    if config.panels is None:
        raise ReplayError("The config has no panels")
    width = config.panels[0]
    found = []
    for own in sides(faces, split_x(faces)):
        centres = [box[0] + box[2] / 2 for boxes in own for box in boxes]
        rest = 2 * round((float(np.median(centres)) - width / 2) / 2) if centres else 0
        crop = (min(max(0, rest), source_width - width), config.crop[1], width, config.crop[3])
        found.append(offsets(own, times, crop=crop, source_width=source_width, frames=frames))
    return found


def canvas_face_top(faces: Sequence[Sequence[Box]], config: Config) -> float | None:
    """With ``panels``, the highest any of these faces reaches on the canvas: where caption rows
    must end (``multi_speaker_still render --floor``) to never cover a face."""
    if config.panels is None:
        raise ReplayError("The config has no panels")
    tops = [box[1] for boxes in faces for box in boxes]
    if not tops:
        return None
    scale = config.panels[1] / config.panels[0]
    return round(CANVAS[1] - panel_height(config) + (min(tops) - config.crop[1]) * scale, 1)


def window_report(
    faces: Sequence[Sequence[Box]],
    crops: Sequence[tuple[int, int, int, int]],
    percentile: float,
) -> dict[str, object]:
    """How the window holds the speakers' faces: samples with two faces, those with both inside
    their sample's window, every face outside it (sample index and box), and the box holding
    ``percentile`` of each edge."""
    pairs = [index for index, boxes in enumerate(faces) if len(boxes) >= PAIR]
    seen = [box for boxes in faces for box in boxes]
    outside = [[index, list(box)] for index, boxes in enumerate(faces) for box in boxes
               if not inside(box, crops[index])]  # fmt: skip
    edges = np.array([[box[0], box[1], box[0] + box[2], box[1] + box[3]] for box in seen])
    spread = (
        [float(np.percentile(edges[:, 0], 100 - percentile)),
         float(np.percentile(edges[:, 1], 100 - percentile)),
         float(np.percentile(edges[:, 2], percentile)),
         float(np.percentile(edges[:, 3], percentile))]
        if seen else []
    )  # fmt: skip
    held = sum(1 for index in pairs if all(inside(box, crops[index]) for box in faces[index]))
    return {
        "samples": len(faces), "pairs": len(pairs), "faces": len(seen), "pairsInside": held,
        "outside": outside, "spread": spread,
    }  # fmt: skip


def summary(
    faces: Sequence[Sequence[Box]], times: Sequence[float], moved: Sequence[int],
    crop: tuple[int, int, int, int], percentile: float,
) -> dict[str, object]:  # fmt: skip
    """``window_report`` with the faces outside counted and the first ones listed."""
    report = window_report(faces, sample_crops(times, moved, crop), percentile)
    outside = report.pop("outside")
    if not isinstance(outside, list):
        raise ReplayError("The window report lists no faces outside")
    return {**report, "outside": len(outside), "firstOutside": outside[:20],
            "offsets": [min(moved), max(moved)]}  # fmt: skip


def evidence(path: Path, left: float, source_width: int) -> tuple[list[float], list[list[Box]]]:
    """The face evidence's sample times and speaker faces."""
    samples = record(json.loads(path.read_text(encoding="utf-8")))["samples"]
    if not isinstance(samples, list):
        raise ReplayError("The face evidence holds no samples")
    rows = [record(item) for item in samples]
    return [float(str(row["t"])) for row in rows], speaker_faces(rows, left, source_width)


def kept_faces(
    times: Sequence[float], faces: Sequence[Sequence[Box]], kept: Sequence[Span]
) -> list[list[Box]]:
    """The faces of samples the delivery shows; none for a cut one, which then never steers the
    window (t__ULrIUydE: an opening card cut before 60.7 s panned its first second from the
    chat)."""
    return [list(boxes) if any(start <= at <= end for start, end in kept) else []
            for at, boxes in zip(times, faces, strict=True)]  # fmt: skip


def sample_crops(
    times: Sequence[float], moved: Sequence[int], crop: tuple[int, int, int, int]
) -> list[tuple[int, int, int, int]]:
    """The window at each sample's frame."""
    last = len(moved) - 1
    return [(moved[min(last, round(at * FRAME_RATE))], *crop[1:]) for at in times]


def frame_ranges(kept: Sequence[Span], rate: int) -> list[tuple[int, int]]:
    """Each kept span as half-open source frame indices ``[first, end)`` at ``rate``. Rounding
    both edges to the nearest frame keeps every join within half a frame of the audio's, so the
    picture never drifts (``between(t, a, b)`` is inclusive and adds a frame per span)."""
    return [(round(start * rate), round(end * rate)) for start, end in kept
            if round(end * rate) > round(start * rate)]  # fmt: skip


def summed(terms: Sequence[str]) -> str:
    """``terms`` added as a balanced tree: FFmpeg's expression parser refuses a flat sum of more
    than 100 terms (ENOMEM; t__ULrIUydE's 107 kept spans, 2026-11-14)."""
    if len(terms) == 1:
        return terms[0]
    half = len(terms) // 2
    return f"({summed(terms[:half])}+{summed(terms[half:])})"


def select_filter(ranges: Sequence[tuple[int, int]]) -> str:
    return "select='" + summed([f"between(n,{first},{end - 1})" for first, end in ranges]) + "'"


def picture_command(*, source: Path, still_png: Path, mask: Path, audio: Path, script: Path,
                    moves: Path, crop: tuple[int, int, int, int], seconds: float, movie: Path,
                    ffmpeg: str) -> list[str]:  # fmt: skip
    """Cut, crop (``moves``: the window's ``sendcmd`` offsets on the source clock) and scale the
    source onto the still under a feathered edge, at ``FRAME_RATE``, exactly as long as the
    audio."""
    if "'" in str(moves):
        raise ReplayError("The window's command path must not contain a quote")
    x, y, width, height = crop
    lower = 2 * round(height * CANVAS[0] / width / 2)
    graph = (
        f"[0:v]sendcmd=f='{moves}',{script.read_text(encoding='utf-8').strip()},"
        f"setpts=N/{FRAME_RATE}/TB,"
        f"crop={width}:{height}:{x}:{y},scale={CANVAS[0]}:{lower}:flags=lanczos,format=rgba[p];"
        f"[2:v]format=gray[m];[p][m]alphamerge[f];"
        f"[1:v][f]overlay=0:{CANVAS[1] - lower}:shortest=1,format=yuv420p[v]"
    )
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-loop", "1", "-framerate",
        str(FRAME_RATE), "-i", str(still_png), "-loop", "1", "-framerate", str(FRAME_RATE),
        "-i", str(mask), "-i", str(audio), "-filter_complex", graph, "-map", "[v]", "-map", "3:a",
        "-t", f"{seconds:.6f}", "-r", str(FRAME_RATE), "-c:v", "h264_videotoolbox",
        "-b:v", VIDEO_BITRATE, "-g", "60", "-c:a", "aac", "-b:a", "256k",
        "-movflags", "+faststart", str(movie),
    ]  # fmt: skip


def panels_command(*, source: Path, masks: Sequence[Path], audio: Path, script: Path,
                   moves: Sequence[Path], config: Config, seconds: float, movie: Path,
                   ffmpeg: str) -> list[str]:  # fmt: skip
    """``picture_command`` with ``panels``: each speaker's window (its ``moves``) scaled side by
    side over the same footage blurred and darkened, each later panel fading in over the
    overlap."""
    if config.panels is None:
        raise ReplayError("The config has no panels")
    if any("'" in str(path) for path in moves):
        raise ReplayError("The window's command path must not contain a quote")
    x, y, width, height = config.crop
    own, canvas = config.panels
    lower = panel_height(config)
    places = [at for at, _ in panel_masks(config)]
    wide = 2 * round(height * CANVAS[0] / CANVAS[1] / 2)  # the crop's middle, cover-scaled
    sends = ",".join(f"sendcmd=f='{path}'" for path in moves)
    graph = (
        f"[0:v]{sends},{script.read_text(encoding='utf-8').strip()},setpts=N/{FRAME_RATE}/TB,"
        f"split={len(moves) + 1}{''.join(f'[s{index}]' for index in range(len(moves) + 1))};"
        f"[s{len(moves)}]crop={wide}:{height}:{x + (width - wide) // 2}:{y},"
        f"scale={CANVAS[0] // BLUR_SHRINK}:{CANVAS[1] // BLUR_SHRINK},gblur=sigma={BLUR_SIGMA},"
        f"scale={CANVAS[0]}:{CANVAS[1]},colorchannelmixer=rr={BACKDROP_LEVEL}:gg={BACKDROP_LEVEL}:"
        f"bb={BACKDROP_LEVEL},format=rgba[b0];"
        + "".join(
            f"[s{index}]crop@p{index}={own}:{height}:0:{y},scale={canvas}:{lower}:flags=lanczos,"
            f"format=rgba[p{index}];[{index + 1}:v]format=gray[m{index}];"
            f"[p{index}][m{index}]alphamerge[f{index}];"
            f"[b{index}][f{index}]overlay={at}:{CANVAS[1] - lower}[b{index + 1}];"
            for index, at in enumerate(places)
        )
        # the backdrop's cover crop scales by a hair off square pixels; players size by the SAR
        + f"[b{len(moves)}]setsar=1,format=yuv420p[v]"
    )
    inputs = [arg for path in masks for arg in ("-loop", "1", "-framerate", str(FRAME_RATE),
                                                  "-i", str(path))]  # fmt: skip
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(source), *inputs, "-i", str(audio),
        "-filter_complex", graph, "-map", "[v]", "-map", f"{len(masks) + 1}:a",
        "-t", f"{seconds:.6f}", "-r", str(FRAME_RATE), "-c:v", "h264_videotoolbox",
        "-b:v", VIDEO_BITRATE, "-g", "60", "-c:a", "aac", "-b:a", "256k",
        "-movflags", "+faststart", str(movie),
    ]  # fmt: skip


def picture(arguments: argparse.Namespace) -> Path:
    """The delivery movie (picture and delivered sound); never overwrites."""
    config = load(arguments.config)
    movie: Path = arguments.movie
    if movie.exists():
        raise ReplayError(f"{movie} exists already")
    document = record(json.loads((arguments.work / "edit.json").read_text(encoding="utf-8")))
    kept = document["kept"]
    if not isinstance(kept, list):
        raise ReplayError("edit.json holds no kept spans")
    spans = [(float(row[0]), float(row[1])) for row in kept]
    times, faces = evidence(arguments.faces, arguments.left, arguments.source_width)
    faces = kept_faces(times, faces, spans)
    frames = round(max(end for _, end in spans) * FRAME_RATE) + 1
    if config.panels is None:
        windows = [offsets(faces, times, crop=config.crop, source_width=arguments.source_width,
                           frames=frames)]  # fmt: skip
        with Image.open(arguments.still) as still_image:
            if still_image.size != CANVAS:
                raise ReplayError("The still is not the canvas size")
        masks = [(0, feather_mask(CANVAS[0], panel_height(config)))]
    else:
        windows = panel_offsets(faces, times, config=config, source_width=arguments.source_width,
                                frames=frames)  # fmt: skip
        masks = panel_masks(config)
    moves = [arguments.work / f"window-{index}.cmd" for index in range(len(windows))]
    mask_paths = [arguments.work / f"panel-mask-{index}.png" for index in range(len(masks))]
    for index, moved in enumerate(windows):
        lines = source_vertical.commands(moved, list(range(frames)), Fraction(1, FRAME_RATE))
        named = lines if config.panels is None else lines.replace(" crop x ", f" crop@p{index} x ")
        moves[index].write_text(named, encoding="utf-8")
    for path, (_, mask) in zip(mask_paths, masks, strict=True):
        mask.save(path)
    script = arguments.work / "select.txt"
    script.write_text(select_filter(frame_ranges(spans, FRAME_RATE)), encoding="utf-8")
    audio = arguments.work / "delivered.wav"
    with wave.open(str(audio), "rb") as stream:
        seconds = stream.getnframes() / stream.getframerate()
    partial = movie.with_name(f".partial-{movie.name}")
    partial.unlink(missing_ok=True)
    movie.parent.mkdir(parents=True, exist_ok=True)
    command = (
        picture_command(source=arguments.source, still_png=arguments.still, mask=mask_paths[0],
                        audio=audio, script=script, moves=moves[0], crop=config.crop,
                        seconds=seconds, movie=partial, ffmpeg=arguments.ffmpeg)
        if config.panels is None
        else panels_command(source=arguments.source, masks=mask_paths, audio=audio, script=script,
                            moves=moves, config=config, seconds=seconds, movie=partial,
                            ffmpeg=arguments.ffmpeg)
    )  # fmt: skip
    subprocess.run(command, check=True)
    partial.rename(movie)
    return movie


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    faced = commands.add_parser("faces")
    for name in ("source", "native", "output"):
        faced.add_argument(name)
    faced.add_argument("--step", type=float, default=1.0)
    faced.add_argument("--duration", type=float, required=True)
    windowed = commands.add_parser("window")
    windowed.add_argument("config", type=Path)
    windowed.add_argument("faces", type=Path)
    windowed.add_argument("width", type=int, help="the source's width in pixels")
    windowed.add_argument("--left", type=float, default=0.0)
    windowed.add_argument("--percentile", type=float, default=99.0)
    pictured = commands.add_parser("picture")
    for name in ("config", "source", "faces", "work", "still", "movie"):
        pictured.add_argument(name, type=Path)
    pictured.add_argument("--source-width", type=int, default=1920)
    pictured.add_argument("--left", type=float, default=0.0)
    pictured.add_argument("--ffmpeg", default="ffmpeg")
    arguments = parser.parse_args(argv)
    if arguments.command == "faces":
        output = Path(arguments.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        times = sample_times(arguments.duration, arguments.step)
        found = detect(Path(arguments.source), arguments.native, times, output.parent)
        document = {"source": arguments.source, "step": arguments.step, "samples": found}
        output.write_text(json.dumps(document) + "\n", encoding="utf-8")
        print(output)
    elif arguments.command == "window":
        config = load(arguments.config)
        times, faces = evidence(arguments.faces, arguments.left, arguments.width)
        frames = round(max(times, default=0.0) * FRAME_RATE) + 1
        if config.panels is None:
            moved = offsets(faces, times, crop=config.crop, source_width=arguments.width,
                            frames=frames)  # fmt: skip
            print(json.dumps(summary(faces, times, moved, config.crop, arguments.percentile)))
        else:
            crop = (0, config.crop[1], config.panels[0], config.crop[3])
            windows = panel_offsets(faces, times, config=config, source_width=arguments.width,
                                  frames=frames)  # fmt: skip
            print(json.dumps({person.id: {**summary(own, times, moved, crop, arguments.percentile),
                                          "canvasFaceTop": canvas_face_top(own, config)}
                              for person, own, moved in zip(config.speakers,
                                                            sides(faces, split_x(faces)), windows,
                                                            strict=True)}))  # fmt: skip
    else:
        print(picture(arguments))
    return 0


if __name__ == "__main__":
    sys.exit(main())
