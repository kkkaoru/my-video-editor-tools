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
- PyTorch on the GPU (Metal Performance Shaders): the network in channels-last memory, then the
  same resize as half precision band matmuls, each block of ``GPU_BLOCK`` outputs reading only
  the inputs its weights reach (65 -> 58 ms a frame together; the columns stay within 1/255 of
  the antialiased interpolation).

The ANE's columns are within 2/255 of the GPU's (every 10th frame of the first clip; no step at
the tile seams). The process decodes the source, crops each frame's windows, upscales, joins the
columns with the right one fading in across their overlap, and writes rgb24 canvas frames to
stdout in order; at most ``IN_FLIGHT`` frames are held.

It runs in ``edits/.venv-face-sr`` (``--extra coreml-extraction --extra ctc-alignment``:
coremltools, torch), started by ``replay.face_columns_clip render`` with a job written beside the
config::

    {"source": SOURCE.mp4, "start": SECONDS, "frames": N, "sourceSize": [W, H], "column": C,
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
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from multiprocessing.connection import Connection, wait
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from types import ModuleType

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
GPU_BLOCK = 120  # outputs per band matmul on the GPU (120 and 240 measured alike, 960 slower)
BUILD = 2  # the Core ML program's layout; part of its file name
CHUNK_BYTES = 1 << 20
ENGINES = ("ane", "gpu")
TENSORS = frozenset(
    {f"body.{n}.{kind}" for n in range(0, LAYERS, 2) for kind in ("weight", "bias")}
    | {f"body.{n}.weight" for n in range(1, LAYERS, 2)}
)
# The program takes 0..255 and gives 0..255: the first convolution divides, the last multiplies.
LAYER_SCALE = {0: 1 / 255, LAYERS - 1: 255.0}
JOB_KEYS = frozenset({
    "source", "start", "frames", "sourceSize", "column", "panel", "canvasWidth", "model", "windows",
})  # fmt: skip


@dataclass(frozen=True)
class Job:
    source: Path
    start: float
    frames: int
    width: int
    height: int
    column: int
    panel_width: int
    panel_height: int
    canvas_width: int
    model: Path
    windows: dict[str, list[int]]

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


def pair(value: object, name: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != WINDOWS:
        raise ReplayError(f"{name} is [width, height]")
    return whole(value[0], name), whole(value[1], name)


def load_job(path: Path) -> Job:
    """The validated job at ``path``."""
    raw = record(json.loads(path.read_text(encoding="utf-8")))
    if set(raw) != JOB_KEYS:
        raise ReplayError(f"A face-columns SR job has exactly {', '.join(sorted(JOB_KEYS))}")
    start = raw["start"]
    if isinstance(start, bool) or not isinstance(start, int | float) or start < 0:
        raise ReplayError("start is seconds from the source's start")
    frames = whole(raw["frames"], "frames")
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
        source=Path(str(raw["source"])), start=float(start), frames=frames, width=width,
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


def spans(matrix: Matrix, block: int) -> list[tuple[int, int, int, int]]:
    """``(first, end, first input, end input)`` for each block of ``block`` output rows of a resize
    matrix: the inputs its weights reach."""
    found = []
    for first in range(0, matrix.shape[0], block):
        end = min(first + block, matrix.shape[0])
        used = np.flatnonzero(np.abs(matrix[first:end]).sum(axis=0))
        found.append((first, end, int(used[0]), int(used[-1]) + 1))
    return found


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
    """The source's rgb24 frames from ``start``."""
    size = job.width * job.height * 3
    command = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{job.start:.3f}",
               "-i", str(job.source), "-frames:v", str(job.frames), "-f", "rawvideo",
               "-pix_fmt", "rgb24", "-"]  # fmt: skip
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        stream = process.stdout
        if stream is None:
            raise ReplayError("The decoder has no output")
        while len(data := stream.read(size)) == size:
            yield np.frombuffer(data, np.uint8).reshape(job.height, job.width, 3)


def upscale(job: Job, frames: Iterable[Pixels], engines: Sequence[Engine],
            write: Callable[[bytes], object]) -> None:  # fmt: skip
    """Every frame's canvas, written in order; the engines share the frames."""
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
            for count, frame in enumerate(frames, 1):
                slots.acquire()
                todo.put((count - 1, windows_of(frame, job, count - 1)))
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


def gpu_engine(torch: ModuleType, tensors: dict[str, npt.NDArray[np.float32]], job: Job,
               device: str = "mps") -> Engine:  # fmt: skip
    """The x4 network and the resize in PyTorch (half precision)."""
    where = torch.device(device)
    last = torch.channels_last

    def tensor(values: Matrix) -> object:
        found = torch.from_numpy(np.ascontiguousarray(values)).to(where).half()
        # convolution weights in the same channels-last memory as the pictures
        return found.contiguous(memory_format=last) if values.ndim == 4 else found

    params = {key: tensor(tensors[key]) for key in TENSORS}
    rows, cols = tensors["rows"], tensors["cols"]
    row_bands = [(tensor(rows[first:end, start:stop]), start, stop)
                 for first, end, start, stop in spans(rows, GPU_BLOCK)]  # fmt: skip
    col_bands = [(tensor(cols[first:end, start:stop].T), start, stop)
                 for first, end, start, stop in spans(cols, GPU_BLOCK)]  # fmt: skip
    functional = torch.nn.functional

    def run(windows: Pixels) -> Pixels:
        with torch.inference_mode():
            x = torch.from_numpy(windows).to(where).permute(0, 3, 1, 2).half()
            x = x.contiguous(memory_format=last) / 255
            out = x
            for layer in range(0, LAYERS, 2):
                out = functional.conv2d(out, params[f"body.{layer}.weight"],
                                        params[f"body.{layer}.bias"], padding=1)  # fmt: skip
                if layer < LAYERS - 1:
                    out = functional.prelu(out, params[f"body.{layer + 1}.weight"])
            base = functional.interpolate(x, scale_factor=SCALE, mode="nearest")
            big = (functional.pixel_shuffle(out, SCALE) + base).clamp(0, 1)
            narrow = torch.cat([big[..., start:stop] @ band for band, start, stop in col_bands], 3)
            small = torch.cat(
                [band @ narrow[:, :, start:stop] for band, start, stop in row_bands], 2
            )
            pixels = (small.clamp(0, 1) * 255 + 0.5).byte().permute(0, 2, 3, 1)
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


@contextmanager
def engines(job: Job, names: Sequence[str]) -> Iterator[list[Engine]]:
    torch = importlib.import_module("torch")
    with ExitStack() as stack:
        made: dict[str, Callable[[], Engine]] = {
            "ane": lambda: stack.enter_context(ane_process(job)),
            "gpu": lambda: gpu_engine(torch, tensors_of(torch, job), job),
        }
        yield [made[name]() for name in names]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.face_columns_sr")
    parser.add_argument("job", type=Path)
    parser.add_argument("--engines", default=",".join(ENGINES))
    arguments = parser.parse_args(argv)
    names = arguments.engines.split(",")
    if not names or not set(names) <= set(ENGINES):
        raise ReplayError(f"--engines takes {', '.join(ENGINES)}")
    job = load_job(arguments.job)
    with engines(job, names) as built:
        upscale(job, decoded(job), built, sys.stdout.buffer.write)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
