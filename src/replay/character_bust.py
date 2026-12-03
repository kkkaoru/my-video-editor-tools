"""The character's bust window in the bottom-right corner of a wide source.

The intake's ``--display bust`` (TranscriptViewer's バストアップ checkbox) asks for a portrait
canvas whose picture is the source's centre and whose bottom carries the character's bust
(``replay.source_bust``). This module measures that window from the source itself, so the window
is a measurement of the recording rather than a per-video constant: the pinned avatar-face
checkpoint of ``replay.yolo_track`` reads frames spread over the whole video, the faces whose
centre lies in the bottom-right corner cluster by place, and the cluster with the most samples is
the character's face.

The window is ``BUST`` face widths square, with the face centre ``FACE_DROP`` of the way down: a
bust-up keeps the head's hair above the face and the shoulders below it. The reference delivery's
panel (312x324 of a 1920x1080 source) is that shape, so a recording of the same stream gets the
same framing whatever its own character's size.

A source with no face in the corner raises instead of falling back to a fixed crop: an unverified
window would show the wrong part of the picture for the whole delivery. The result is a
measurement, not detection evidence: the sampled times, the checkpoint's sha256 and the faces they
gave are returned with the window so a caller can keep them beside the copy it composes.
"""

import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.recordings import record
from replay.yolo_track import Adapter, ModelLike, require_mps, row_from
from replay.yolo_train import check_checkpoint, check_settings

SAMPLES = 30
# The detector's input width, and the width each sampled frame is scaled to before it: the
# checkpoint was trained on frames of this width, so it sees the pixels it was trained on. 640
# (``yolo_track``'s training width) loses these small avatar faces; 960 keeps them.
SAMPLE_WIDTH = 960
IMGSZ = 960
FLOOR = 0.15
# A face belongs to the bottom-right character by its centre: right of CORNER_X of the width and
# below CORNER_Y of the height.
CORNER_X = 0.60
CORNER_Y = 0.45
# Faces within CLUSTER of the width are the same character; the largest cluster wins.
CLUSTER = 0.06
MIN_SAMPLES = 3
# The window: BUST face widths square, the face centre FACE_DROP of the way down it.
BUST = 3.2
FACE_DROP = 0.52
DEVICE = "mps"
Box = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class Measured:
    """The character's bust window, and the faces it was measured from."""

    window: Box
    size: tuple[int, int]
    face: tuple[float, float, float, float]
    samples: tuple[float, ...]
    faces: tuple[tuple[float, float, float, float], ...]

    def record(self, weights: Path, weights_sha256: str) -> dict[str, object]:
        """What a copy made with this window records about how it was measured."""
        return {
            "window": list(self.window),
            "sourceSize": list(self.size),
            "face": [round(value, 2) for value in self.face],
            "samples": [round(value, 3) for value in self.samples],
            "faces": [[round(value, 1) for value in face] for face in self.faces],
            "weights": {"path": str(weights), "sha256": weights_sha256},
            "rule": {
                "cornerX": CORNER_X,
                "cornerY": CORNER_Y,
                "cluster": CLUSTER,
                "bust": BUST,
                "faceDrop": FACE_DROP,
                "samples": SAMPLES,
                "sampleWidth": SAMPLE_WIDTH,
                "imgsz": IMGSZ,
                "floor": FLOOR,
            },
        }


def sample_times(duration: float, count: int = SAMPLES) -> tuple[float, ...]:
    """The middle of each of `count` equal slices of the video, so a short scene cannot win."""
    if not duration > 0 or count < 1:
        raise ReplayError("A source needs a positive duration to be sampled")
    return tuple(duration * (index + 0.5) / count for index in range(count))


def corner_faces(
    faces: Sequence[tuple[float, float, float, float]], size: tuple[int, int]
) -> list[tuple[float, float, float, float]]:
    """The faces whose centre is in the bottom-right corner, as (x, y, width, height)."""
    width, height = size
    found = []
    for left, top, right, bottom in faces:
        centre_x, centre_y = (left + right) / 2, (top + bottom) / 2
        if centre_x > CORNER_X * width and centre_y > CORNER_Y * height:
            found.append((left, top, right - left, bottom - top))
    return found


def clusters(boxes: Sequence[tuple[float, float, float, float]], width: int) -> list[list[int]]:
    """Indices grouped by face centre x: one group per character, left to right."""
    centres = [left + box_width / 2 for left, _, box_width, _ in boxes]
    groups: list[list[int]] = []
    for index in sorted(range(len(boxes)), key=lambda item: centres[item]):
        if groups and centres[index] - centres[groups[-1][0]] < CLUSTER * width:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def window(face: tuple[float, float, float, float], size: tuple[int, int]) -> Box:
    """The bust window around `face` (x, y, width, height), inside the source's frame."""
    width, height = size
    left, top, face_width, face_height = face
    side = BUST * face_width
    if side < 2:
        raise ReplayError("The measured face is too small for a bust window")
    origin_x = left + face_width / 2 - side / 2
    origin_y = top + face_height / 2 - FACE_DROP * side
    # A character at the frame's edge is cut by it: the window moves inside, never shrinks.
    origin_x = max(0.0, min(origin_x, width - side))
    origin_y = max(0.0, min(origin_y, height - side))
    return (
        even(origin_x),
        even(origin_y),
        even(min(side, width)),
        even(min(side, height)),
    )


def even(value: float) -> int:
    """The nearest even integer: a 4:2:0 crop needs even offsets and sizes."""
    return 2 * round(value / 2)


def frame_at(
    source: Path, seconds: float, size: tuple[int, int], *, ffmpeg: str
) -> NDArray[np.uint8]:
    """The frame shown at `seconds`, scaled to SAMPLE_WIDTH wide, as BGR."""
    width, height = size
    scaled = even(height * SAMPLE_WIDTH / width)
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{seconds:.3f}", "-i", str(source),
         "-frames:v", "1", "-vf", f"scale={SAMPLE_WIDTH}:{scaled}", "-f", "rawvideo",
         "-pix_fmt", "bgr24", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    expected = SAMPLE_WIDTH * scaled * 3
    if len(raw) != expected:
        raise ReplayError(f"No frame at {seconds:.3f}s of {source.name}")
    return np.frombuffer(raw, np.uint8).reshape(scaled, SAMPLE_WIDTH, 3)


def predictor(weights: Path, weights_sha256: str, config_directory: Path, work: Path) -> Any:
    """The pinned detector, on the GPU, with every Ultralytics directory under `work`."""
    check_checkpoint(weights, weights_sha256)
    check_settings(config_directory, work)
    os.environ["YOLO_CONFIG_DIR"] = str(config_directory)
    os.environ["ULTRALYTICS_OFFLINE"] = "1"
    require_mps()
    from ultralytics.engine.results import Results
    from ultralytics.models.yolo.model import YOLO

    return Adapter(YOLO(str(weights)), Results)


def faces_of(
    model: ModelLike, frames: Sequence[NDArray[np.uint8]], *, scale: float
) -> list[tuple[float, float, float, float]]:
    """Every face of every frame, in source pixels, as (left, top, right, bottom)."""
    found: list[tuple[float, float, float, float]] = []
    for result in model.predict(
        list(frames), imgsz=IMGSZ, device=DEVICE, conf=FLOOR, verbose=False
    ):
        row = row_from(0, result.boxes, scale=scale)
        found.extend((left, top, right, bottom) for left, top, right, bottom, _ in row.faces)
    return found


def measured(
    source: Path,
    *,
    ffmpeg: str,
    ffprobe: str,
    weights: Path,
    weights_sha256: str,
    config_directory: Path,
    work: Path,
    duration: float | None = None,
) -> Measured:
    """The source's bottom-right character bust window, measured from sampled frames."""
    probe = json.loads(
        subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:format=duration", "-of", "json", str(source)],
            capture_output=True, text=True, check=True,
        ).stdout
    )  # fmt: skip
    streams = record(probe).get("streams")
    if not isinstance(streams, list) or len(streams) != 1:
        raise ReplayError("The source must hold exactly one video stream")
    stream = record(streams[0])
    size = (int(str(stream["width"])), int(str(stream["height"])))
    length = (
        duration
        if duration is not None
        else float(str(record(record(probe)["format"])["duration"]))
    )
    times = sample_times(length)
    frames = [frame_at(source, seconds, size, ffmpeg=ffmpeg) for seconds in times]
    faces = faces_of(predictor(weights, weights_sha256, config_directory, work), frames,
                     scale=size[0] / SAMPLE_WIDTH)  # fmt: skip
    cornered = corner_faces(faces, size)
    groups = clusters(cornered, size[0])
    if not groups:
        raise ReplayError(f"No character face in the bottom-right corner of {source.name}")
    best = max(groups, key=len)
    if len(best) < MIN_SAMPLES:
        raise ReplayError(
            f"The bottom-right character of {source.name} shows in only {len(best)} of"
            f" {len(times)} samples"
        )
    median = np.median(np.asarray([cornered[index] for index in best], dtype=np.float64), axis=0)
    face = (float(median[0]), float(median[1]), float(median[2]), float(median[3]))
    return Measured(
        window=window(face, size),
        size=size,
        face=face,
        samples=times,
        faces=tuple(
            (float(box[0]), float(box[1]), float(box[2]), float(box[3])) for box in cornered
        ),
    )
