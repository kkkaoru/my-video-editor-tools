"""The face-columns upscaler: tiles that equal a whole pass, ordered frames from two engines."""

import hashlib
import importlib
import io
import json
import multiprocessing
import subprocess
import sys
import threading
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest
import torch

from replay import face_columns_sr as sr
from replay.core import ReplayError


def job_data(tmp_path: Path) -> dict[str, object]:
    return {
        "source": str(tmp_path / "source.mp4"), "segments": [[61.433, 2], [70, 1]],
        "sourceSize": [8, 4], "column": 3, "panel": [4, 6], "canvasWidth": 6,
        "model": str(tmp_path / "model.pth"),
        "windows": {"left": [0, 1, 2], "right": [5, 4, 3]},
    }  # fmt: skip


def written(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "job.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def job(tmp_path: Path) -> sr.Job:
    return sr.load_job(written(tmp_path, job_data(tmp_path)))


def test_a_job_names_its_source_windows_and_overlap(tmp_path: Path) -> None:
    loaded = job(tmp_path)
    assert loaded.segments == ((61.433, 2), (70.0, 1))
    assert (loaded.frames, loaded.width, loaded.height) == (3, 8, 4)
    assert (loaded.column, loaded.panel_width, loaded.panel_height) == (3, 4, 6)
    assert loaded.overlap == 2
    assert loaded.windows == {"left": [0, 1, 2], "right": [5, 4, 3]}


def test_a_bad_job_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="has exactly"):
        sr.load_job(written(tmp_path, {"source": "x"}))
    with pytest.raises(ReplayError, match="segments is a list"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "segments": []}))
    with pytest.raises(ReplayError, match=r"A segment is \[seconds, frames\]"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "segments": [[1]]}))
    with pytest.raises(ReplayError, match="starts at seconds"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "segments": [[-1, 3]]}))
    with pytest.raises(ReplayError, match="frames is a whole number"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "segments": [[1, True]]}))
    with pytest.raises(ReplayError, match="A segment has frames"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "segments": [[1, 0], [2, 3]]}))
    with pytest.raises(ReplayError, match="holds left and right"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "windows": {"left": []}}))
    with pytest.raises(ReplayError, match="one window per frame"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path),
                                       "windows": {"left": [0], "right": [0]}}))  # fmt: skip
    with pytest.raises(ReplayError, match=r"sourceSize is \[width, height\]"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "sourceSize": [8]}))
    with pytest.raises(ReplayError, match="runs past the source"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "column": 4}))
    with pytest.raises(ReplayError, match="overlap inside the canvas"):
        sr.load_job(written(tmp_path, {**job_data(tmp_path), "canvasWidth": 8}))


def test_tiles_keep_equal_rows_with_the_networks_reach() -> None:
    assert sr.tile_plan(1080, 1920) == [sr.Tile(0, 576, 0, 540), sr.Tile(504, 576, 36, 540)]
    assert sr.tile_plan(200, 300) == [sr.Tile(0, 200, 0, 200)]
    with pytest.raises(ReplayError, match="No row tiles split 997 and 1920 rows"):
        sr.tile_plan(997, 1920)


def test_each_tile_takes_its_band_of_the_row_resize() -> None:
    tiles = sr.tile_plan(1080, 1920)
    rows = sr.resize_matrix(torch, 4 * 1080, 1920)
    found = sr.bands(rows, tiles, 1920)
    assert [band.shape for band in found] == [(960, 2304), (960, 2304)]
    assert np.array_equal(found[1], rows[960:1920, 2016:4320])
    with pytest.raises(ReplayError, match="Tile 0's resize reaches outside the tile"):
        sr.bands(np.ones((4, 16), np.float32), [sr.Tile(0, 2, 0, 1), sr.Tile(1, 2, 0, 1)], 4)


def test_the_resize_matrix_is_pytorchs_antialiased_bicubic() -> None:
    picture = torch.rand(1, 1, 12, 9)
    matrix = sr.resize_matrix(torch, 12, 5)
    expected = torch.nn.functional.interpolate(picture, size=(5, 9), mode="bicubic",
                                               antialias=True)[0, 0].numpy()  # fmt: skip
    assert np.allclose(matrix @ picture[0, 0].numpy(), expected, atol=1e-5)


def test_each_output_keeps_the_same_count_of_consecutive_taps() -> None:
    matrix = np.array([[0, 1, 2, 0, 0], [0, 0, 3, 0, 0], [0, 0, 0, 4, 5]], np.float32)
    weights, firsts = sr.taps(matrix)
    assert firsts.tolist() == [1, 2, 3]
    assert weights.tolist() == [[1, 2], [3, 0], [4, 5]]


def test_the_columns_join_with_the_right_one_fading_in(tmp_path: Path) -> None:
    loaded = job(tmp_path)
    frame = np.arange(4 * 8 * 3, dtype=np.uint8).reshape(4, 8, 3)
    windows = sr.windows_of(frame, loaded, 1)
    assert windows.shape == (2, 4, 3, 3)
    assert np.array_equal(windows[1], frame[:, 4:7])
    columns = np.stack([np.full((6, 4, 3), 0, np.uint8), np.full((6, 4, 3), 200, np.uint8)])
    canvas = sr.joined(columns, loaded, sr.ramp(loaded))
    assert canvas.shape == (6, 6, 3)
    assert canvas[0, :, 0].tolist() == [0, 0, 50, 150, 200, 200]


def test_frames_come_from_the_source_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = job(tmp_path)
    seen: list[list[str]] = []

    class Decoder:
        def __init__(self, command: list[str], stdout: int) -> None:
            seen.append(command)
            chunks = iter([bytes(96), bytes(96), b"x"] if len(seen) == 1 else [bytes(96), b""])
            self.stdout = SimpleNamespace(read=lambda size: next(chunks))

        def __enter__(self) -> "Decoder":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", Decoder)
    frames = list(sr.decoded(loaded))
    assert [frame.shape for frame in frames] == [(4, 8, 3), (4, 8, 3), (4, 8, 3)]
    # Every segment seeks its own start and is sampled on the deliveries' 30 fps grid.
    assert seen[0][4] == "-ss" and seen[0][5] == "61.4330"
    assert seen[1][4] == "-ss" and seen[1][5] == "70.0000"
    for command in seen:
        assert f"fps={sr.RATE}" in command
        assert command[command.index("-i") + 1] == str(tmp_path / "source.mp4")
    assert seen[0][seen[0].index("-frames:v") + 1] == "2"
    assert seen[1][seen[1].index("-frames:v") + 1] == "1"


def test_frames_need_a_decoder_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Decoder:
        stdout = None

        def __init__(self, command: list[str], stdout: int) -> None:
            return None

        def __enter__(self) -> "Decoder":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", Decoder)
    with pytest.raises(ReplayError, match="no output"):
        list(sr.decoded(job(tmp_path)))


def frames_of(count: int) -> Iterator[np.ndarray]:
    return (np.full((4, 8, 3), index, np.uint8) for index in range(count))


def engine(windows: np.ndarray) -> np.ndarray:
    return np.full((2, 6, 4, 3), windows[0, 0, 0, 0] * 10, np.uint8)


def dropped() -> list[bytes]:
    return []


def test_two_engines_write_every_canvas_in_order(tmp_path: Path) -> None:
    loaded = job(tmp_path)
    written_frames: list[bytes] = []
    sr.upscale(loaded, sr.cropped(loaded, frames_of(3)), [engine, engine], written_frames.append)
    assert [frame[0] for frame in written_frames] == [0, 10, 20]
    assert len(written_frames[0]) == 6 * 6 * 3


def test_an_engine_failure_stops_the_writer(tmp_path: Path) -> None:
    def broken(windows: np.ndarray) -> np.ndarray:
        raise RuntimeError("engine")

    with pytest.raises(ReplayError, match="Upscaling failed"):
        sr.upscale(
            job(tmp_path), sr.cropped(job(tmp_path), frames_of(3)), [broken], dropped().append
        )


def test_a_short_or_broken_source_stops_the_writer(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Upscaling failed"):
        sr.upscale(
            job(tmp_path), sr.cropped(job(tmp_path), frames_of(2)), [engine], dropped().append
        )

    def broken() -> Iterator[np.ndarray]:
        yield np.zeros((4, 8, 3), np.uint8)
        raise OSError("decoder")

    with pytest.raises(ReplayError, match="Upscaling failed"):
        sr.upscale(job(tmp_path), sr.cropped(job(tmp_path), broken()), [engine], dropped().append)


def tensors() -> dict[str, np.ndarray]:
    """Small random SRVGGNetCompact weights: 3 -> 64 ... 64 -> 48 channels."""
    generator = np.random.default_rng(1)
    middle = range(2, sr.LAYERS - 1, 2)
    convolutions = {
        "body.0.weight": generator.normal(0, 0.05, (64, 3, 3, 3)),
        f"body.{sr.LAYERS - 1}.weight": generator.normal(0, 0.05, (48, 64, 3, 3)),
        **{f"body.{n}.weight": generator.normal(0, 0.05, (64, 64, 3, 3)) for n in middle},
        "body.0.bias": np.zeros(64), f"body.{sr.LAYERS - 1}.bias": np.zeros(48),
        **{f"body.{n}.bias": np.zeros(64) for n in middle},
        **{f"body.{n}.weight": np.full(64, 0.2) for n in range(1, sr.LAYERS, 2)},
    }  # fmt: skip
    return {key: value.astype(np.float32) for key, value in convolutions.items()}


def test_the_weights_are_the_pinned_compact_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = job(tmp_path)
    params = {key: torch.from_numpy(value) for key, value in tensors().items()}
    torch.save({"params": params}, loaded.model)
    with pytest.raises(ReplayError, match="does not match its pin"):
        sr.weights(torch, loaded)
    monkeypatch.setattr(sr, "MODEL_SHA256", hashlib.sha256(loaded.model.read_bytes()).hexdigest())
    assert sr.weights(torch, loaded).keys() == sr.TENSORS
    torch.save({"params": {"body.0.weight": params["body.0.weight"]}}, loaded.model)
    monkeypatch.setattr(sr, "MODEL_SHA256", hashlib.sha256(loaded.model.read_bytes()).hexdigest())
    with pytest.raises(ReplayError, match="not SRVGGNetCompact"):
        sr.weights(torch, loaded)


def silent_tensors(last_bias: np.ndarray) -> dict[str, np.ndarray]:
    """Zero convolutions: the network gives only the last bias, one value per x4 subpixel."""
    found = {key: np.zeros_like(value) for key, value in tensors().items()}
    found[f"body.{sr.LAYERS - 1}.bias"] = last_bias.astype(np.float32)
    found["rows"] = sr.resize_matrix(torch, 4 * 4, 6)
    found["cols"] = sr.resize_matrix(torch, 4 * 3, 4)
    return found


def test_the_gpu_engine_shuffles_adds_the_source_and_resizes(tmp_path: Path) -> None:
    windows = np.random.default_rng(2).integers(0, 256, (2, 4, 3, 3), np.uint8)
    bias = np.random.default_rng(3).normal(0, 0.2, 48)
    columns = sr.gpu_engine(torch, silent_tensors(bias), job(tmp_path))(windows)
    source = torch.from_numpy(windows).permute(0, 3, 1, 2).float() / 255
    network = torch.from_numpy(bias.astype(np.float32)).view(1, 48, 1, 1).expand(2, 48, 4, 3)
    big = torch.nn.functional.pixel_shuffle(network, 4)
    big = (big + torch.nn.functional.interpolate(source, scale_factor=4, mode="nearest")).clamp(
        0, 1
    )
    small = torch.nn.functional.interpolate(big, size=(6, 4), mode="bicubic", antialias=True)
    expected = (small.clamp(0, 1) * 255 + 0.5).byte().permute(0, 2, 3, 1).numpy()
    assert columns.shape == (2, 6, 4, 3)
    assert columns.dtype == np.uint8
    assert np.abs(columns.astype(int) - expected.astype(int)).max() <= 1


class Builder(ModuleType):
    """Records the MIL program as op names."""

    def __init__(self) -> None:
        super().__init__("builder")
        self.ops: list[str] = []

    def program(self, input_specs: list[object], opset_version: object) -> Callable[..., object]:
        return lambda body: body("x")

    def __getattr__(self, name: str) -> Callable[..., str]:
        def op(**arguments: object) -> str:
            self.ops.append(name)
            return name

        return op


def program_tensors() -> dict[str, np.ndarray]:
    found = tensors()
    found["rows"] = sr.resize_matrix(torch, 4 * 1080, 1920)
    found["cols"] = sr.resize_matrix(torch, 4 * 326, 580)
    return found


def test_the_program_runs_tiles_through_the_network_and_resizes_each_band(tmp_path: Path) -> None:
    builder = Builder()
    big = sr.Job(source=tmp_path, segments=((0, 1),), width=1920, height=1080, column=326,
                 panel_width=580, panel_height=1920, canvas_width=1080, model=tmp_path,
                 windows={"left": [0], "right": [0]})  # fmt: skip
    assert sr.program(builder, "fp16", program_tensors(), big, "macOS15") == "add"
    assert builder.ops.count("conv") == 18
    assert builder.ops.count("prelu") == 17
    assert builder.ops.count("matmul") == 3
    assert builder.ops[:3] == ["TensorSpec", "transpose", "slice_by_index"]


def test_the_ane_engine_builds_its_program_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = sr.Job(source=tmp_path, segments=((0, 1),), width=1920, height=1080, column=326,
                 panel_width=580, panel_height=1920, canvas_width=1080,
                 model=tmp_path / "model.pth", windows={"left": [0], "right": [0]})  # fmt: skip
    saved: list[str] = []

    class Converted:
        def save(self, path: str) -> None:
            saved.append(path)
            Path(path).mkdir()

    class Loaded:
        def __init__(self, path: str, compute_units: str) -> None:
            assert compute_units == "CPU_AND_NE"

        def predict(self, inputs: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
            return {"columns": np.full((2, 1920, 580, 3), 255.5, np.float16)}

    coreml = SimpleNamespace(
        target=SimpleNamespace(macOS15="macOS15"), precision=SimpleNamespace(FLOAT16="fp16"),
        TensorType=lambda **_: "output", convert=lambda *_, **__: Converted(),
        ComputeUnit=SimpleNamespace(CPU_AND_NE="CPU_AND_NE"),
        models=SimpleNamespace(MLModel=Loaded),
    )  # fmt: skip
    modules = {
        "coremltools": coreml,
        "coremltools.converters.mil": SimpleNamespace(Builder=Builder()),
        "coremltools.converters.mil.mil.types": SimpleNamespace(fp16="fp16"),
    }
    monkeypatch.setattr(importlib, "import_module", modules.__getitem__)
    run = sr.ane_engine(big, program_tensors())
    assert run(np.zeros((2, 1080, 326, 3), np.uint8)).max() == 255
    sr.ane_engine(big, program_tensors())
    assert len(saved) == 1
    assert Path(saved[0]).name.startswith("partial-columns-v2-1080x326-to-1920x580-")


def test_main_writes_the_canvases_from_the_chosen_engines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    path = written(tmp_path, job_data(tmp_path))
    asked: list[list[str]] = []

    @contextmanager
    def engines(loaded: sr.Job, names: list[str]) -> Iterator[list[sr.Engine]]:
        asked.append(names)
        yield [engine]

    monkeypatch.setattr(sr, "engines", engines)
    monkeypatch.setattr(sr, "decoded", lambda loaded: frames_of(3))
    assert sr.main([str(path), "--engines", "gpu"]) == 0
    assert asked == [["gpu"]]
    assert len(capsysbinary.readouterr().out) == 3 * 6 * 6 * 3
    with pytest.raises(ReplayError, match="--engines takes ane, gpu, rocm"):
        sr.main([str(path), "--engines", "cpu"])


def test_the_tensors_hold_the_weights_and_both_resizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sr, "weights", lambda module, given: tensors())
    found = sr.tensors_of(torch, job(tmp_path))
    assert (found["rows"].shape, found["cols"].shape) == ((6, 16), (4, 12))


def test_the_engines_open_the_ane_process_and_the_gpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = job(tmp_path)
    seen: list[str] = []

    @contextmanager
    def process(given: sr.Job) -> Iterator[sr.Engine]:
        seen.append("opened")
        yield engine
        seen.append("closed")

    monkeypatch.setattr(importlib, "import_module", lambda name: torch)
    monkeypatch.setattr(sr, "tensors_of", lambda module, given: {})
    monkeypatch.setattr(sr, "ane_process", process)
    monkeypatch.setattr(sr, "gpu_engine", lambda module, found, given: engine)
    with sr.engines(loaded, ["ane", "gpu"]) as built:
        assert built == [engine, engine]
        assert seen == ["opened"]
    assert seen == ["opened", "closed"]


class Kept:
    """The child's end of the pipe, which the parent's ``close`` must not close in a thread."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    def send(self, value: object) -> None:
        self.connection.send(value)

    def recv(self) -> object:
        return self.connection.recv()

    def close(self) -> None:
        return None


class Worker:
    """A spawned process stand-in: the target runs in a thread; the sentinel turns ready at exit."""

    made: list["Worker"] = []

    def __init__(self, target: Callable[..., None], daemon: bool, args: tuple[object, ...]) -> None:
        self.target, self.args = target, args
        self.alive, self.sentinel = multiprocessing.Pipe()
        self.pid: int | None = None
        self.thread = threading.Thread(target=self.run)
        Worker.made.append(self)

    def run(self) -> None:
        try:
            self.target(*self.args)
        finally:
            self.alive.close()

    def start(self) -> None:
        self.pid = 1
        self.thread.start()

    def join(self) -> None:
        self.thread.join()


def threaded(monkeypatch: pytest.MonkeyPatch) -> None:
    def pipe() -> tuple[Connection, Kept]:
        parent, child = multiprocessing.Pipe()
        return parent, Kept(child)

    context = SimpleNamespace(Pipe=pipe, Process=Worker)
    monkeypatch.setattr(multiprocessing, "get_context", lambda method: context)
    monkeypatch.setattr(sr, "quiet_stdout", lambda: None)
    monkeypatch.setattr(importlib, "import_module", lambda name: torch)
    monkeypatch.setattr(sr, "tensors_of", lambda module, given: {})


def test_the_ane_process_upscales_through_shared_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    threaded(monkeypatch)
    monkeypatch.setattr(sr, "ane_engine", lambda given, found: engine)
    Worker.made.clear()
    with sr.ane_process(job(tmp_path)) as run:
        first = run(np.full((2, 4, 3, 3), 1, np.uint8))
        second = run(np.full((2, 4, 3, 3), 2, np.uint8))
    assert (first.shape, int(first.max()), int(second.max())) == ((2, 6, 4, 3), 10, 20)
    small, names, _ = Worker.made[0].args
    assert isinstance(small, sr.Job)
    assert small.windows == {}
    assert isinstance(names, list)
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=names[0])


def test_an_ane_process_failure_is_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    threaded(monkeypatch)

    def broken(windows: np.ndarray) -> np.ndarray:
        raise RuntimeError("no engine")

    monkeypatch.setattr(sr, "ane_engine", lambda given, found: broken)
    with (
        pytest.raises(ReplayError, match="The Neural Engine failed: RuntimeError: no engine"),
        sr.ane_process(job(tmp_path)) as run,
    ):
        run(np.zeros((2, 4, 3, 3), np.uint8))


def test_an_ane_process_that_ends_unanswered_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    threaded(monkeypatch)
    monkeypatch.setattr(sr, "serve", lambda given, names, channel: None)
    with pytest.raises(ReplayError, match="The Neural Engine process ended"):
        sr.ane_process(job(tmp_path)).__enter__()


def test_a_closed_channel_means_the_process_ended() -> None:
    parent, child = multiprocessing.Pipe()
    child.close()
    alive, sentinel = multiprocessing.Pipe()
    with pytest.raises(ReplayError, match="The Neural Engine process ended"):
        sr.answer(parent, sentinel.fileno())
    alive.close()


def test_the_rocm_engine_matches_the_gpu_engine_on_another_device(tmp_path: Path) -> None:
    windows = np.random.default_rng(2).integers(0, 256, (2, 4, 3, 3), np.uint8)
    bias = np.random.default_rng(3).normal(0, 0.2, 48)
    found = silent_tensors(bias)
    columns = sr.rocm_engine(torch, found, device="cpu")(windows)
    expected = sr.gpu_engine(torch, found, job(tmp_path))(windows)
    assert columns.shape == (2, 6, 4, 3)
    assert columns.dtype == np.uint8
    assert np.abs(columns.astype(int) - expected.astype(int)).max() <= 1


def test_the_rocm_engine_reads_the_pushed_tensors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = sr.load_job(written(tmp_path, {**job_data(tmp_path),
                                            "model": str(tmp_path / "tensors.npz")}))  # fmt: skip
    np.savez(tmp_path / "tensors.npz", rows=np.ones((6, 16), np.float32))
    seen: list[list[str]] = []

    def rocm(module: ModuleType, found: dict[str, np.ndarray]) -> sr.Engine:
        seen.append(sorted(found))
        return engine

    monkeypatch.setattr(sr, "rocm_engine", rocm)
    with sr.engines(loaded, ["rocm"]) as built:
        assert built == [engine]
    assert seen == [["rows"]]


def test_windows_are_sent_and_received_as_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    path = written(tmp_path, job_data(tmp_path))
    monkeypatch.setattr(sr, "decoded", lambda loaded: frames_of(3))
    assert sr.main([str(path), "--send-windows"]) == 0
    sent = capsysbinary.readouterr().out
    assert sent[:4] == len(zlib.compress(bytes(72), 1)).to_bytes(4, "big")
    windows = list(sr.received(job(tmp_path), io.BytesIO(sent + b"x")))
    assert [found[0, 0, 0, 0] for found in windows] == [0, 1, 2]
    short = zlib.compress(bytes(5), 1)
    with pytest.raises(ReplayError, match="another size"):
        list(sr.received(job(tmp_path), io.BytesIO(len(short).to_bytes(4, "big") + short)))


def test_main_upscales_windows_from_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    path = written(tmp_path, job_data(tmp_path))
    sent = b"".join(sr.sent(np.full((3, 2, 4, 3, 3), 1, np.uint8)))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(sent)))

    @contextmanager
    def engines(loaded: sr.Job, names: list[str]) -> Iterator[list[sr.Engine]]:
        yield [engine]

    monkeypatch.setattr(sr, "engines", engines)
    assert sr.main([str(path), "--engines", "rocm", "--windows-in"]) == 0
    assert capsysbinary.readouterr().out[:1] == bytes([10])


def test_main_writes_the_tensors_for_a_host_without_torch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = written(tmp_path, job_data(tmp_path))
    monkeypatch.setattr(sr, "tensors_of", lambda module, given: {"rows": np.ones(2, np.float32)})
    assert sr.main([str(path), "--tensors", str(tmp_path / "tensors.npz")]) == 0
    assert np.load(tmp_path / "tensors.npz")["rows"].tolist() == [1.0, 1.0]
