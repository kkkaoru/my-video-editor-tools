"""AI upscaling of the face-columns clip's windows on the Neural Engine and the GPU at once (user,
2026-11-14: AI 超解像を採用、CoreML / MPS / Metal を必要な所にだけ組み合わせて処理時間を短く).

Real-ESRGAN realesr-animevideov3 (SRVGGNetCompact, x4, pinned in ``edits/models``) upscales each
source window; PyTorch's antialiased bicubic takes it down to the column. Two engines pull frames
from one queue, each as fast as it can:

- Core ML on the Neural Engine, one call per frame, in its own process: ``predict`` keeps the GIL
  (other threads ran at a quarter speed), which starved the GPU engine and the writer, so frames
  go there and back through shared memory (22.7 s -> 17.5 s for the 330-frame clip). Both
  windows go in as row tiles with ``REACH`` rows of margin (what 18 stacked 3 x 3 convolutions
  see), so the stitched columns equal a whole-window pass, and the resize runs inside as two
  matmuls on each tile's band, so the x4 picture never leaves the engine. The 0..255 scaling,
  the layout changes and the rounding are folded into the program, leaving the CPU one cast per
  frame. The program is built here from the weights (coremltools' MIL builder) and kept beside
  them, keyed by shape and weights.
- PyTorch on the GPU (Metal Performance Shaders): the network in channels-last memory, then two
  Metal kernels (``TAIL_SHADER``): the pixel shuffle, the residual, the clamp and the column
  resize in one pass that never writes the x4 picture, then the row resize straight to bytes.
  Each output reads only the taps its resize weights reach (65 -> 53 ms a frame with
  channels-last; the columns stay within 1/255 of the antialiased interpolation).

The ANE's columns are within 2/255 of the GPU's (every 10th frame of the first clip; no step at
the tile seams). The process decodes the source, crops each frame's windows, upscales, joins the
columns with the right one fading in across their overlap, and writes rgb24 canvas frames to
stdout in order; at most ``IN_FLIGHT`` frames are held.

It runs in ``edits/.venv-face-sr`` (``--extra coreml-extraction --extra ctc-alignment``:
coremltools, torch), started by ``replay.face_columns_clip render`` with a job written beside the
config::

    {"source": SOURCE.mp4, "segments": [[SECONDS, FRAMES], ...], "sourceSize": [W, H], "column": C,
     "panel": [PW, PH], "canvasWidth": CW, "model": MODEL.pth, "windows": {"left": [X...], ...}}

    python -m replay.face_columns_sr JOB [--engines ane,gpu]
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import math
import multiprocessing
import os
import queue
import subprocess
import sys
import threading
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from multiprocessing.connection import Connection, wait
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from types import ModuleType
from typing import BinaryIO

import numpy as np
import numpy.typing as npt

from replay.core import ReplayError
from replay.recordings import record

Pixels = npt.NDArray[np.uint8]
Matrix = npt.NDArray[np.float32]
Engine = Callable[[Pixels], Pixels]  # (2, H, C, 3) windows -> (2, PH, PW, 3) columns

MODEL_SHA256 = "b8a8376811077954d82ca3fcf476f1ac3da3e8a68a4f4d71363008000a18b75d"
SCALE = 4
LAYERS = 35  # body.0 .. body.34: 18 convolutions with a PReLU after all but the last
REACH = 18  # source rows each output row depends on
# the tallest tile measured on the ANE with two windows: 576 rows (2 tiles) runs 6% faster than 306
# (4 tiles, 13% of the rows twice) with the same columns; 1080 falls back to the CPU
MAX_TILE = 576
BAND_LEAK = 1e-4  # resize weight a tile may lose outside its rows
WINDOWS = 2
SIDES = ("left", "right")
IN_FLIGHT = 12  # decoded frames not yet written
BUILD = 2  # the Core ML program's layout; part of its file name
CHUNK_BYTES = 1 << 20
ENGINES = ("ane", "gpu", "rocm")
LOCAL_ENGINES = "ane,gpu"
TENSORS = frozenset(
    {f"body.{n}.{kind}" for n in range(0, LAYERS, 2) for kind in ("weight", "bias")}
    | {f"body.{n}.weight" for n in range(1, LAYERS, 2)}
)
# The program takes 0..255 and gives 0..255: the first convolution divides, the last multiplies.
LAYER_SCALE = {0: 1 / 255, LAYERS - 1: 255.0}
JOB_KEYS = frozenset({
    "source", "segments", "sourceSize", "column", "panel", "canvasWidth", "model", "windows",
})  # fmt: skip
# The GPU's tail. columns: (N, H, W, 48) half network output (channels-last; channel c*16+a*4+b is
# x4 pixel (4i+a, 4j+b) of colour c) plus the (N, H, W, 3) byte windows -> (N, 3, 4H, PW) half, each
# output column summing its taps of the clamped x4 row; rows: -> (N, PH, PW, 3) bytes, rounded as
# PyTorch's half ``(v * 255 + 0.5).byte()``. dims: H, W, PW, column taps, PH, row taps.
TAIL_SHADER = """
#include <metal_stdlib>
using namespace metal;
kernel void columns(device const half* out [[buffer(0)]], device const uchar* x8 [[buffer(1)]],
                    device const float* weights [[buffer(2)]],
                    device const int* firsts [[buffer(3)]], device half* narrow [[buffer(4)]],
                    constant int* dims [[buffer(5)]], uint3 at [[thread_position_in_grid]]) {
    int H = dims[0], W = dims[1], PW = dims[2], L = dims[3];
    int k = at.x, r = at.y, nc = at.z;
    if (k >= PW || r >= 4 * H) return;
    int c = nc % 3, i = r >> 2, a = r & 3;
    long row = (long(nc / 3) * H + i) * W;
    float sum = 0.0f;
    for (int t = 0; t < L; t++) {
        int m = firsts[k] + t, j = m >> 2, b = m & 3;
        half base = half(float(x8[(row + j) * 3 + c]) / 255.0f);
        half v = out[(row + j) * 48 + c * 16 + a * 4 + b] + base;
        sum += weights[k * L + t] * float(clamp(v, half(0), half(1)));
    }
    narrow[(long(nc) * 4 * H + r) * PW + k] = half(sum);
}
kernel void rows(device const half* narrow [[buffer(0)]], device const float* weights [[buffer(1)]],
                 device const int* firsts [[buffer(2)]], device uchar* pixels [[buffer(3)]],
                 constant int* dims [[buffer(4)]], uint3 at [[thread_position_in_grid]]) {
    int H = dims[0], PW = dims[2], PH = dims[4], L = dims[5];
    int k = at.x, p = at.y, nc = at.z;
    if (k >= PW || p >= PH) return;
    float sum = 0.0f;
    for (int t = 0; t < L; t++)
        sum += weights[p * L + t] * float(narrow[(long(nc) * 4 * H + firsts[p] + t) * PW + k]);
    half v = clamp(half(sum), half(0), half(1));
    long at_pixel = ((long(nc / 3) * PH + p) * PW + k) * 3 + nc % 3;
    pixels[at_pixel] = uchar(float(v * half(255) + half(0.5)));
}
"""
WIRE_LENGTH = 4  # bytes of each sent frame's length
WIRE_LEVEL = 1  # zlib: 2.6 x smaller at 70 frames a second on one core
RATE = 30  # the deliveries' frames a second: a job's segment starts are seconds on this grid
GROUP = (64, 4, 1)  # threads per group: 64 output columns by 4 rows


@dataclass(frozen=True)
class Job:
    source: Path
    segments: tuple[tuple[float, int], ...]  # (seconds into the source, frames), decoded in turn
    width: int
    height: int
    column: int
    panel_width: int
    panel_height: int
    canvas_width: int
    model: Path
    windows: dict[str, list[int]]

    @property
    def frames(self) -> int:
        return sum(count for _, count in self.segments)

    @property
    def overlap(self) -> int:
        return 2 * self.panel_width - self.canvas_width


@dataclass(frozen=True)
class Tile:
    start: int  # first source row fed in
    height: int  # source rows fed in
    offset: int  # kept rows start this far into the tile
    rows: int  # kept rows


def whole(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReplayError(f"{name} is a whole number")
    return value


def listed(value: object) -> list[object]:
    if not isinstance(value, list) or not value:
        raise ReplayError("segments is a list of [seconds, frames]")
    return value


def segment_of(value: object) -> tuple[float, int]:
    if not isinstance(value, list) or len(value) != WINDOWS:
        raise ReplayError("A segment is [seconds, frames]")
    start, count = value
    if isinstance(start, bool) or not isinstance(start, int | float) or start < 0:
        raise ReplayError("A segment starts at seconds from the source's start")
    if whole(count, "A segment's frames") == 0:
        raise ReplayError("A segment has frames")
    return float(start), count


def pair(value: object, name: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != WINDOWS:
        raise ReplayError(f"{name} is [width, height]")
    return whole(value[0], name), whole(value[1], name)


def load_job(path: Path) -> Job:
    """The validated job at ``path``."""
    raw = record(json.loads(path.read_text(encoding="utf-8")))
    if set(raw) != JOB_KEYS:
        raise ReplayError(f"A face-columns SR job has exactly {', '.join(sorted(JOB_KEYS))}")
    segments = tuple(segment_of(item) for item in listed(raw["segments"]))
    frames = sum(count for _, count in segments)
    windows = record(raw["windows"])
    if set(windows) != set(SIDES):
        raise ReplayError("windows holds left and right")
    paths = {}
    for side in SIDES:
        found = windows[side]
        if not isinstance(found, list) or len(found) != frames:
            raise ReplayError("Each side has one window per frame")
        paths[side] = [whole(x, "A window's left edge") for x in found]
    width, height = pair(raw["sourceSize"], "sourceSize")
    panel_width, panel_height = pair(raw["panel"], "panel")
    column = whole(raw["column"], "column")
    if any(x + column > width for side in SIDES for x in paths[side]):
        raise ReplayError("A window runs past the source")
    job = Job(
        source=Path(str(raw["source"])), segments=segments, width=width,
        height=height, column=column, panel_width=panel_width, panel_height=panel_height,
        canvas_width=whole(raw["canvasWidth"], "canvasWidth"), model=Path(str(raw["model"])),
        windows=paths,
    )  # fmt: skip
    if not 0 < job.overlap <= job.panel_width:
        raise ReplayError("The two columns overlap inside the canvas")
    return job


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def tile_plan(height: int, out_height: int) -> list[Tile]:
    """Equal row tiles, the fewest that fit ``MAX_TILE`` with their margin, splitting both the
    window and the column into whole rows."""
    for count in range(1, height + 1):
        rows = height // count
        tall = min(rows + 2 * REACH, height)
        if height % count or out_height % count or tall > MAX_TILE:
            continue
        starts = [min(max(k * rows - REACH, 0), height - tall) for k in range(count)]
        return [Tile(start, tall, k * rows - start, rows) for k, start in enumerate(starts)]
    raise ReplayError(f"No row tiles split {height} and {out_height} rows")


def bands(rows: Matrix, tiles: Sequence[Tile], out_height: int) -> list[Matrix]:
    """Each tile's part of the row resize (x4 tile rows -> its output rows)."""
    out_rows = out_height // len(tiles)
    found = []
    for k, tile in enumerate(tiles):
        wanted = rows[k * out_rows : (k + 1) * out_rows]
        band = wanted[:, SCALE * tile.start : SCALE * (tile.start + tile.height)]
        if float(np.abs(wanted).sum() - np.abs(band).sum()) > BAND_LEAK:
            raise ReplayError(f"Tile {k}'s resize reaches outside the tile")
        found.append(np.ascontiguousarray(band, np.float32))
    return found


def windows_shape(job: Job) -> tuple[int, int, int, int]:
    return WINDOWS, job.height, job.column, 3


def columns_shape(job: Job) -> tuple[int, int, int, int]:
    return WINDOWS, job.panel_height, job.panel_width, 3


def taps(matrix: Matrix) -> tuple[Matrix, npt.NDArray[np.int32]]:
    """Each output row of a resize matrix as the same number of consecutive weights from its first
    input: ``(weights[out, taps], firsts[out])``, every nonzero weight kept."""
    used = [np.flatnonzero(row) for row in matrix]
    count = max(int(found[-1] - found[0]) + 1 for found in used)
    firsts = np.array([min(int(found[0]), matrix.shape[1] - count) for found in used], np.int32)
    weights = np.stack([matrix[k, first : first + count] for k, first in enumerate(firsts)])
    return np.ascontiguousarray(weights, np.float32), firsts


def windows_of(frame: Pixels, job: Job, index: int) -> Pixels:
    return np.stack([frame[:, job.windows[side][index] : job.windows[side][index] + job.column]
                     for side in SIDES])  # fmt: skip


def ramp(job: Job) -> npt.NDArray[np.float32]:
    """The right column's opacity across the overlap (as the delivery's panels)."""
    return np.minimum(1, (np.arange(job.overlap, dtype=np.float32) + 0.5) / job.overlap)[:, None]


def joined(columns: Pixels, job: Job, alpha: npt.NDArray[np.float32]) -> Pixels:
    """Both columns on the canvas, the right one fading in across the overlap."""
    left, right = columns
    canvas = np.empty((job.panel_height, job.canvas_width, 3), np.uint8)
    at = job.canvas_width - job.panel_width
    canvas[:, :at] = left[:, :at]
    canvas[:, job.panel_width :] = right[:, job.overlap :]
    mixed = left[:, at:] * (1 - alpha) + right[:, : job.overlap] * alpha
    canvas[:, at : job.panel_width] = np.rint(mixed).astype(np.uint8)
    return canvas


def decoded(job: Job) -> Iterator[Pixels]:
    """The source's rgb24 frames of each segment in turn, at the deliveries' own rate.

    Every segment is its own seek into the source: the source is a delivery's crop or movie, so
    a segment's first frame is exactly the frame its clock says (a joined intermediate would
    round two frames' timestamps together at every span edge)."""
    size = job.width * job.height * 3
    for start, count in job.segments:
        command = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.4f}",
                   "-i", str(job.source), "-vf", f"fps={RATE}", "-frames:v", str(count),
                   "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]  # fmt: skip
        with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
            stream = process.stdout
            if stream is None:
                raise ReplayError("The decoder has no output")
            while len(data := stream.read(size)) == size:
                yield np.frombuffer(data, np.uint8).reshape(job.height, job.width, 3)


def cropped(job: Job, frames: Iterable[Pixels]) -> Iterator[Pixels]:
    """Each frame's two windows."""
    for index, frame in enumerate(frames):
        yield windows_of(frame, job, index)


def sent(windows: Iterable[Pixels]) -> Iterator[bytes]:
    """Each frame's windows as a length and their zlib bytes: a third of the size, so Wi-Fi
    carries more frames a second than the host makes."""
    for found in windows:
        packed = zlib.compress(found.tobytes(), WIRE_LEVEL)
        yield len(packed).to_bytes(WIRE_LENGTH, "big") + packed


def received(job: Job, stream: BinaryIO) -> Iterator[Pixels]:
    """Windows sent by ``--send-windows`` on another machine: the same decoder's pixels whatever
    the host (x86 FFmpeg converts YUV to RGB differently: 0.7 levels darker on average)."""
    shape = windows_shape(job)
    while len(head := stream.read(WIRE_LENGTH)) == WIRE_LENGTH:
        data = zlib.decompress(stream.read(int.from_bytes(head, "big")))
        if len(data) != math.prod(shape):
            raise ReplayError("The sent windows have another size than the job's")
        yield np.frombuffer(data, np.uint8).reshape(shape)


def upscale(job: Job, windows: Iterable[Pixels], engines: Sequence[Engine],
            write: Callable[[bytes], object]) -> None:  # fmt: skip
    """Every frame's canvas, written in order; the engines share the frames' windows."""
    todo: queue.Queue[tuple[int, Pixels] | None] = queue.Queue()
    done: dict[int, Pixels] = {}
    failures: list[BaseException] = []
    ready = threading.Condition()
    slots = threading.Semaphore(IN_FLIGHT)

    def fail(error: BaseException) -> None:
        with ready:
            failures.append(error)
            ready.notify_all()

    def work(engine: Engine) -> None:
        while (item := todo.get()) is not None:
            index, windows = item
            try:
                columns = engine(windows)
            except Exception as error:  # handed to the writer, which raises it
                fail(error)
                return
            with ready:
                done[index] = columns
                ready.notify_all()

    def feed() -> None:
        count = 0
        try:
            for count, found in enumerate(windows, 1):
                slots.acquire()
                todo.put((count - 1, found))
        except Exception as error:  # handed to the writer, which raises it
            fail(error)
        if count != job.frames:
            fail(ReplayError(f"The source gave {count} of {job.frames} frames"))
        for _ in engines:
            todo.put(None)

    threads = [threading.Thread(target=work, args=(engine,), daemon=True) for engine in engines]
    threads.append(threading.Thread(target=feed, daemon=True))
    for thread in threads:
        thread.start()

    def arrived(index: int) -> Callable[[], bool]:
        return lambda: index in done or bool(failures)

    alpha = ramp(job)
    for index in range(job.frames):
        with ready:
            ready.wait_for(arrived(index))
            if index not in done:
                raise ReplayError("Upscaling failed") from failures[0]
            columns = done.pop(index)
        write(joined(columns, job, alpha).tobytes())
        slots.release()


def weights(torch: ModuleType, job: Job) -> dict[str, npt.NDArray[np.float32]]:
    """The pinned model's tensors."""
    if digest(job.model) != MODEL_SHA256:
        raise ReplayError(f"{job.model} does not match its pin")
    loaded = torch.load(str(job.model), map_location="cpu", weights_only=True)
    params = record(record(loaded)["params"])
    found = {str(key): np.asarray(torch.Tensor.numpy(value), np.float32)
             for key, value in params.items()}  # fmt: skip
    if set(found) != TENSORS:
        raise ReplayError("The model is not SRVGGNetCompact with 18 convolutions")
    return found


def resize_matrix(torch: ModuleType, size: int, out: int) -> Matrix:
    """PyTorch's antialiased bicubic from ``size`` to ``out`` as a matrix."""
    eye = torch.eye(size).reshape(1, 1, size, size)
    found = torch.nn.functional.interpolate(eye, size=(out, size), mode="bicubic", antialias=True)
    return np.asarray(found[0, 0].numpy(), np.float32)


def gpu_engine(torch: ModuleType, tensors: dict[str, npt.NDArray[np.float32]], job: Job) -> Engine:
    """The x4 network in PyTorch (half precision), the tail in ``TAIL_SHADER``."""
    where = torch.device("mps")  # the tail kernels are Metal
    last = torch.channels_last
    kernels = torch.mps.compile_shader(TAIL_SHADER)

    def tensor(values: Matrix) -> object:
        found = torch.from_numpy(np.ascontiguousarray(values)).to(where).half()
        # convolution weights in the same channels-last memory as the pictures
        return found.contiguous(memory_format=last) if values.ndim == 4 else found

    def placed(values: npt.NDArray[np.float32] | npt.NDArray[np.int32]) -> object:
        return torch.from_numpy(values).to(where)

    params = {key: tensor(tensors[key]) for key in TENSORS}
    col_taps, row_taps = taps(tensors["cols"]), taps(tensors["rows"])
    sizes = [job.height, job.column, job.panel_width, col_taps[0].shape[1], job.panel_height,
             row_taps[0].shape[1]]  # fmt: skip
    dims = placed(np.array(sizes, np.int32))
    col_weights, col_firsts = placed(col_taps[0]), placed(col_taps[1])
    row_weights, row_firsts = placed(row_taps[0]), placed(row_taps[1])
    col_grid = (job.panel_width, SCALE * job.height, WINDOWS * 3)
    row_grid = (job.panel_width, job.panel_height, WINDOWS * 3)
    functional = torch.nn.functional

    def run(windows: Pixels) -> Pixels:
        with torch.inference_mode():
            bytes_in = torch.from_numpy(np.ascontiguousarray(windows)).to(where)
            x = bytes_in.permute(0, 3, 1, 2).half().contiguous(memory_format=last) / 255
            out = x
            for layer in range(0, LAYERS, 2):
                out = functional.conv2d(out, params[f"body.{layer}.weight"],
                                        params[f"body.{layer}.bias"], padding=1)  # fmt: skip
                if layer < LAYERS - 1:
                    out = functional.prelu(out, params[f"body.{layer + 1}.weight"])
            out = out.contiguous(memory_format=last)
            narrow = torch.empty((WINDOWS, 3, SCALE * job.height, job.panel_width),
                                 dtype=torch.float16, device=where)  # fmt: skip
            kernels.columns(out, bytes_in, col_weights, col_firsts, narrow, dims,
                            threads=col_grid, group_size=GROUP)  # fmt: skip
            pixels = torch.empty(columns_shape(job), dtype=torch.uint8, device=where)
            kernels.rows(narrow, row_weights, row_firsts, pixels, dims, threads=row_grid,
                         group_size=GROUP)  # fmt: skip
            return np.asarray(pixels.cpu().numpy(), np.uint8)

    return run


def program(mb: ModuleType, fp16: object, tensors: dict[str, npt.NDArray[np.float32]], job: Job,
            target: object) -> object:  # fmt: skip
    """The MIL program: (2, H, C, 3) 0..255 windows in, (2, PH, PW, 3) columns + 0.5 out."""
    tiles = tile_plan(job.height, job.panel_height)
    tile_bands = bands(tensors["rows"], tiles, job.panel_height)
    cols = np.ascontiguousarray(tensors["cols"].T)
    half = np.float16

    def weight(layer: int) -> npt.NDArray[np.float16]:
        return (tensors[f"body.{layer}.weight"] * LAYER_SCALE.get(layer, 1.0)).astype(half)

    def bias(layer: int) -> npt.NDArray[np.float16]:
        # the first layer's bias is not scaled: only its input is 255 times larger
        scale = LAYER_SCALE[layer] if layer == LAYERS - 1 else 1.0
        return (tensors[f"body.{layer}.bias"] * scale).astype(half)

    spec = mb.TensorSpec(shape=(WINDOWS, job.height, job.column, 3), dtype=fp16)

    def body(x: object) -> object:
        x = mb.transpose(x=x, perm=[0, 3, 1, 2])
        parts = [mb.slice_by_index(x=x, begin=[0, 0, tile.start, 0],
                                   end=[WINDOWS, 3, tile.start + tile.height, job.column])
                 for tile in tiles]  # fmt: skip
        stacked = mb.concat(values=parts, axis=0)
        out = stacked
        for layer in range(0, LAYERS, 2):
            out = mb.conv(x=out, weight=weight(layer), bias=bias(layer), pad_type="custom",
                          pad=[1, 1, 1, 1])  # fmt: skip
            if layer < LAYERS - 1:
                out = mb.prelu(x=out, alpha=tensors[f"body.{layer + 1}.weight"].astype(half))
        out = mb.pixel_shuffle(x=out, upscale_factor=SCALE)
        base = mb.upsample_nearest_neighbor(x=stacked, scale_factor_height=SCALE,
                                            scale_factor_width=SCALE)  # fmt: skip
        big = mb.clip(x=mb.add(x=out, y=base), alpha=half(0), beta=half(255))
        narrow = mb.matmul(x=big, y=cols.astype(half))
        columns = []
        for k, tile in enumerate(tiles):
            part = mb.slice_by_index(
                x=narrow, begin=[WINDOWS * k, 0, 0, 0],
                end=[WINDOWS * (k + 1), 3, SCALE * tile.height, job.panel_width],
            )  # fmt: skip
            # the band on the right: a constant left operand does not compile for the ANE
            turned = mb.transpose(x=part, perm=[0, 1, 3, 2])
            band = np.ascontiguousarray(tile_bands[k].T).astype(half)
            columns.append(mb.matmul(x=turned, y=band))
        small = mb.transpose(x=mb.concat(values=columns, axis=3), perm=[0, 3, 2, 1])
        clipped = mb.clip(x=small, alpha=half(0), beta=half(255))
        return mb.add(x=clipped, y=half(0.5), name="columns")

    return mb.program(input_specs=[spec], opset_version=target)(body)


def ane_engine(job: Job, tensors: dict[str, npt.NDArray[np.float32]]) -> Engine:
    """The Core ML program on the Neural Engine, built once per shape and weights."""
    ct = importlib.import_module("coremltools")
    name = (f"columns-v{BUILD}-{job.height}x{job.column}-to-{job.panel_height}x{job.panel_width}"
            f"-{MODEL_SHA256[:12]}.mlpackage")  # fmt: skip
    package = job.model.with_name(name)
    if not package.exists():
        mil = importlib.import_module("coremltools.converters.mil")
        types = importlib.import_module("coremltools.converters.mil.mil.types")
        built = program(mil.Builder, types.fp16, tensors, job, ct.target.macOS15)
        model = ct.convert(built, convert_to="mlprogram", compute_precision=ct.precision.FLOAT16,
                           minimum_deployment_target=ct.target.macOS15,
                           outputs=[ct.TensorType(name="columns", dtype=np.float16)])  # fmt: skip
        partial = package.with_name(f"partial-{name}")
        model.save(str(partial))
        partial.replace(package)
    # shortcut: a program the ANE cannot compile runs on the CPU without an error (~4x slower);
    # only the 1080-row source is measured, check MLComputePlan when another size comes.
    loaded = ct.models.MLModel(str(package), compute_units=ct.ComputeUnit.CPU_AND_NE)

    def run(windows: Pixels) -> Pixels:
        found = loaded.predict({"x": windows.astype(np.float16)})["columns"]
        return np.asarray(found, np.float16).astype(np.uint8)  # + 0.5 is in the program

    return run


def view(memory: SharedMemory, shape: tuple[int, ...]) -> Pixels:
    """Pixels in shared memory; keep no reference, or the memory cannot close."""
    return np.ndarray(shape, np.uint8, memory.buf)


def quiet_stdout() -> None:
    os.dup2(2, 1)  # the parent's stdout is the canvas pipe: nothing else may reach it


def serve(job: Job, names: Sequence[str], channel: Connection) -> None:
    """The Neural Engine's loop in its own process: windows in shared memory ``names[0]``, columns
    back in ``names[1]``, one message each way per frame. The process's exit unmaps the memory."""
    quiet_stdout()
    inputs, outputs = (SharedMemory(name=name) for name in names)
    try:
        engine = ane_engine(job, tensors_of(importlib.import_module("torch"), job))
        channel.send(True)
        while True:
            channel.recv()  # EOFError once the parent closes its end
            view(outputs, columns_shape(job))[:] = engine(view(inputs, windows_shape(job)))
            channel.send(True)
    except EOFError:
        return
    except Exception as error:  # sent to the parent, which raises it
        channel.send(f"{type(error).__name__}: {error}")


def answer(channel: Connection, sentinel: int) -> None:
    """The process's reply; its exit (even before it could close the channel) raises."""
    if channel not in wait([channel, sentinel]):
        raise ReplayError("The Neural Engine process ended")
    try:
        reply = channel.recv()
    except EOFError as error:
        raise ReplayError("The Neural Engine process ended") from error
    if reply is not True:
        raise ReplayError(f"The Neural Engine failed: {reply}")


@contextmanager
def ane_process(job: Job) -> Iterator[Engine]:
    """``ane_engine`` run by ``serve`` in a spawned process."""
    context = multiprocessing.get_context("spawn")
    shapes = windows_shape(job), columns_shape(job)
    memories = [SharedMemory(create=True, size=math.prod(shape)) for shape in shapes]
    parent, child = context.Pipe()
    # small arguments: spawn writes them while holding the pipe's read end, so a child that dies
    # before reading 64 KiB would block the parent; the child loads the weights itself
    small = replace(job, windows={})
    worker = context.Process(target=serve, daemon=True,
                             args=(small, [memory.name for memory in memories], child))  # fmt: skip
    try:
        worker.start()
        child.close()
        answer(parent, worker.sentinel)

        def run(windows: Pixels) -> Pixels:
            view(memories[0], shapes[0])[:] = windows
            parent.send(True)
            answer(parent, worker.sentinel)
            return view(memories[1], shapes[1]).copy()

        yield run
    finally:
        parent.close()
        if worker.pid is not None:
            worker.join()
        for memory in memories:
            memory.close()
            memory.unlink()


def tensors_of(torch: ModuleType, job: Job) -> dict[str, npt.NDArray[np.float32]]:
    """The weights and both resize matrices."""
    tensors = weights(torch, job)
    tensors["rows"] = resize_matrix(torch, SCALE * job.height, job.panel_height)
    tensors["cols"] = resize_matrix(torch, SCALE * job.column, job.panel_width)
    return tensors


def rocm_engine(torch: ModuleType, tensors: dict[str, npt.NDArray[np.float32]],
                device: str = "cuda") -> Engine:  # fmt: skip
    """The whole upscale in PyTorch on ROCm (a Radeon through ``REPLAY_REMOTE_SSH``; DirectML is
    never used, user 2026-11-14): the network in half precision as on the GPU; the shuffle, the
    residual, the clamps, both resizes (columns, then rows) and the rounding in single."""
    where = torch.device(device)  # ROCm builds of PyTorch name the HIP device ``cuda``
    functional, placed = torch.nn.functional, torch.from_numpy
    params = {key: placed(tensors[key]).to(where).half() for key in TENSORS}
    cols = placed(np.ascontiguousarray(tensors["cols"].T)).to(where)
    rows = placed(tensors["rows"]).to(where)

    def run(windows: Pixels) -> Pixels:
        with torch.inference_mode():
            x = placed(np.ascontiguousarray(windows)).to(where).permute(0, 3, 1, 2).float() / 255
            out = x.half()
            for layer in range(0, LAYERS, 2):
                out = functional.conv2d(out, params[f"body.{layer}.weight"],
                                        params[f"body.{layer}.bias"], padding=1)  # fmt: skip
                if layer < LAYERS - 1:
                    out = functional.prelu(out, params[f"body.{layer + 1}.weight"])
            base = functional.interpolate(x, scale_factor=SCALE, mode="nearest")
            big = (functional.pixel_shuffle(out.float(), SCALE) + base).clamp(0, 1)
            small = (rows @ (big @ cols)).clamp(0, 1)
            pixels = torch.floor(small * 255 + 0.5).to(torch.uint8).permute(0, 2, 3, 1)
            return np.asarray(pixels.cpu().numpy(), np.uint8)

    return run


@contextmanager
def engines(job: Job, names: Sequence[str]) -> Iterator[list[Engine]]:
    with ExitStack() as stack:
        made: dict[str, Callable[[], Engine]] = {
            "ane": lambda: stack.enter_context(ane_process(job)),
            "gpu": lambda: gpu_engine(
                torch := importlib.import_module("torch"), tensors_of(torch, job), job
            ),  # fmt: skip
            # the remote job's model is ``--tensors``' file, pushed beside the code
            "rocm": lambda: rocm_engine(importlib.import_module("torch"), dict(np.load(job.model))),
        }
        yield [made[name]() for name in names]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.face_columns_sr")
    parser.add_argument("job", type=Path)
    parser.add_argument("--engines", default=LOCAL_ENGINES)
    parser.add_argument("--tensors", type=Path, help="write the weights and resizes; no frames")
    parser.add_argument("--send-windows", action="store_true",
                        help="write the decoded windows instead of the canvases")  # fmt: skip
    parser.add_argument("--windows-in", action="store_true",
                        help="upscale the windows on stdin, not the source's")  # fmt: skip
    arguments = parser.parse_args(argv)
    names = arguments.engines.split(",")
    if not names or not set(names) <= set(ENGINES):
        raise ReplayError(f"--engines takes {', '.join(ENGINES)}")
    job = load_job(arguments.job)
    if arguments.tensors is not None:
        torch = importlib.import_module("torch")
        with arguments.tensors.open("wb") as stream:
            np.savez(stream, allow_pickle=False, **tensors_of(torch, job))
        return 0
    if arguments.send_windows:
        for packed in sent(cropped(job, decoded(job))):
            sys.stdout.buffer.write(packed)
        sys.stdout.buffer.flush()
        return 0
    windows = (
        received(job, sys.stdin.buffer) if arguments.windows_in else cropped(job, decoded(job))
    )
    with engines(job, names) as built:
        upscale(job, windows, built, sys.stdout.buffer.write)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
