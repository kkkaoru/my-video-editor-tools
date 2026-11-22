"""STTN refills on a remote host: the wire, the host's answers and the inpainter's averaging."""

import io
import os
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import torch

from replay import face_columns_remote, subtitle_sttn
from replay import sttn_remote as remote

SERVER = """
import sys
from pathlib import Path
from replay import sttn_remote

def opener(folder):
    def run(x, patches):
        if x.shape[2] == 8:
            raise RuntimeError("no device")
        return x
    return run

sys.exit(sttn_remote.serve(Path(sys.argv[1]), sys.stdin.buffer, sys.stdout.buffer, opener=opener))
"""
ARCHITECTURE = """
import torch


class MultiHeadedAttention(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.patchsize = [(3, 2)]
        self.query_embedding = torch.nn.Conv2d(4, 4, 1)
        self.key_embedding = torch.nn.Conv2d(4, 4, 1)
        self.value_embedding = torch.nn.Conv2d(4, 4, 1)
        self.output_linear = torch.nn.Conv2d(4, 4, 1)


class FeedForward(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.conv = torch.nn.Sequential(torch.nn.Conv2d(4, 4, 3, padding=2, dilation=2))

    def forward(self, x):
        return self.conv(x)


class Block(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.attention = MultiHeadedAttention()
        self.feed_forward = FeedForward()

    def forward(self, state):
        x = state["x"] + self.attention(state["x"], state["m"], state["b"], state["c"])
        return {**state, "x": x + self.feed_forward(x)}


class InpaintGenerator(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.encoder = torch.nn.Conv2d(3, 4, 1)
        self.transformer = torch.nn.Sequential(Block())
        self.decoder = torch.nn.Conv2d(4, 3, 1)
"""


def graphs(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host folder of stand-in network files (only their digests matter to the wire)."""
    monkeypatch.setattr(subtitle_sttn, "PATCHES", {4: ((108, 4),), 8: ((108, 8),)})
    folder.mkdir()
    (folder / "architecture.py").write_bytes(b"four")
    (folder / "sttn.pth").write_bytes(b"eight")
    return folder


def network(folder: Path) -> Path:
    """A tiny network in the pinned architecture's shape: one block, a dilated feed-forward conv."""
    folder.mkdir()
    (folder / "architecture.py").write_text(ARCHITECTURE, encoding="utf-8")
    namespace: dict[str, object] = {}
    exec(compile(ARCHITECTURE, "architecture", "exec"), namespace)
    generator = namespace["InpaintGenerator"]
    assert isinstance(generator, type)
    torch.manual_seed(0)
    torch.save({"netG": generator().state_dict()}, folder / "sttn.pth")
    return folder


def server(folder: Path) -> list[str]:
    return [sys.executable, "-B", "-c", SERVER, str(folder)]


def pipe(data: bytes) -> io.BufferedReader:
    read, write = os.pipe()
    os.write(write, data)
    os.close(write)
    return os.fdopen(read, "rb")


def test_runs_are_the_inpainters_neighbour_runs_holding_a_needed_frame() -> None:
    every = remote.runs(25, np.ones(25, bool))
    assert [(near.start, near.stop, decode.tolist()) for near, decode in every] == [
        (0, 16, list(range(16))),
        (15, 25, list(range(10))),
    ]
    wanted = np.zeros(25, bool)
    wanted[20] = True
    found = remote.runs(25, wanted)
    assert [(near.start, near.stop, decode.tolist()) for near, decode in found] == [(15, 25, [5])]


def test_the_masked_input_matches_the_encoders_formula() -> None:
    frames = np.array([[[[0, 255, 51]], [[255, 255, 255]]]], np.uint8)
    masks = np.array([[[0], [1]]], np.uint8)
    x = remote.masked_input(frames, masks)
    assert x.shape == (1, 3, 2, 1)
    assert x[0, :, 0, 0].tolist() == pytest.approx([-1.0, 1.0, -0.6])
    assert x[0, :, 1, 0].tolist() == [0.0, 0.0, 0.0]


def test_the_host_answers_the_needed_frames_rows_and_its_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    frames = np.full((2, 4, 432, 3), 255, np.uint8)
    masks = np.zeros((2, 4, 432), np.uint8)
    request = io.BytesIO()
    remote.send(request, {"h": 4, "t": 2, "top": 1, "bottom": 3, "decode": [1],
                          "patches": [[108, 4]]},
                zlib.compress(frames.tobytes() + masks.tobytes()))  # fmt: skip
    remote.send(request, {"h": 8, "t": 1, "top": 0, "bottom": 1, "decode": [0],
                          "patches": [[108, 8]]}, b"")  # fmt: skip
    remote.send(request, {"t": 1}, b"")
    answers = io.BytesIO()
    opened: list[str] = []
    patches: list[object] = []

    def opener(path: Path) -> object:
        opened.append(path.name)

        def run(x: np.ndarray, found: object) -> np.ndarray:
            patches.append(found)
            return x

        return run

    assert remote.serve(folder, pipe(request.getvalue()), answers, opener=opener) == 0
    replies = pipe(answers.getvalue())
    hello, _ = remote.receive(replies)
    assert hello == {"models": remote.digests(folder), "bytes": 0}
    first, values = remote.receive(replies)
    assert set(first) == {"seconds", "bytes"}
    rows = np.frombuffer(values, np.float16).reshape(1, 3, 2, 432)
    assert float(rows.min()) == 255.0
    assert remote.receive(replies)[0]["error"].startswith("error: Error -5")
    assert remote.receive(replies)[0] == {"error": "KeyError: 'h'", "bytes": 0}
    assert opened == ["onnx"]
    assert patches == [((108, 4),)]


def test_a_header_is_bounded_and_a_read_has_a_deadline() -> None:
    with pytest.raises(ValueError, match="byte budget"):
        remote.receive(pipe(remote.LENGTH.pack(remote.MAX_HEADER + 1)))
    with pytest.raises(ValueError, match="JSON object"):
        remote.receive(pipe(remote.LENGTH.pack(2) + b"[]"))
    read, write = os.pipe()
    with os.fdopen(read, "rb") as stalled, pytest.raises(TimeoutError, match="0.01 s"):
        remote.read_exact(stalled, 1, 0.01)
    os.close(write)


def test_the_remote_inpainter_averages_the_hosts_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    painter = remote.RemoteInpainter("host", folder, command=server(folder))
    frames = np.zeros((25, 4, 432, 3), np.uint8)
    frames[15] = 255  # the frame both runs hold
    masks = np.zeros((25, 4, 432), np.uint8)
    needed = np.ones(25, bool)
    needed[3] = False
    out = painter.tile(frames, masks, slice(1, 3), needed)
    assert out.shape == (25, 2, 432, 3)
    assert out.dtype == np.float32
    assert (float(out[0].max()), float(out[3].max()), float(out[15].min())) == (0.0, 0.0, 255.0)
    assert painter.host_seconds >= 0.0
    with pytest.raises(RuntimeError, match="RuntimeError: no device"):
        painter.tile(np.zeros((1, 8, 432, 3), np.uint8), np.zeros((1, 8, 432), np.uint8),
                     slice(0, 8))  # fmt: skip
    painter.close()


def test_the_inpainter_refuses_other_graphs_and_a_host_that_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    hosted = graphs(tmp_path / "hosted", monkeypatch)
    (hosted / "sttn.pth").write_bytes(b"other")
    with pytest.raises(RuntimeError, match="differs"):
        remote.RemoteInpainter("host", folder, command=server(hosted))
    with pytest.raises(RuntimeError, match="did not start: The stream ended"):
        remote.RemoteInpainter("host", folder, command=[sys.executable, "-c", "pass"])


def test_a_closed_host_fails_the_tile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    painter = remote.RemoteInpainter("host", folder, command=server(folder))
    painter._process.kill()
    painter._process.wait()
    with pytest.raises(EOFError, match="ended"):
        painter.tile(np.zeros((1, 4, 432, 3), np.uint8), np.zeros((1, 4, 432), np.uint8),
                     slice(0, 4))  # fmt: skip
    painter.close()


def test_the_inpainter_runs_ssh_with_the_hosts_serve_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    started: list[list[str]] = []
    real = subprocess.Popen

    def popen(command: list[str], **options: object) -> subprocess.Popen[bytes]:
        started.append(command)
        process: subprocess.Popen[bytes] = real(
            server(folder), stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(face_columns_remote, "is_linux", lambda host: False)
    remote.RemoteInpainter("my-win", folder).close()
    assert started == [["ssh", *face_columns_remote.CONNECT, "my-win", remote.SERVE]]  # fmt: skip
    started.clear()
    monkeypatch.setattr(face_columns_remote, "is_linux", lambda host: True)
    remote.RemoteInpainter("colab", folder).close()
    assert started == [["ssh", *face_columns_remote.CONNECT, "colab", remote.SERVE_LINUX]]


def test_precision_names_the_network_and_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    assert remote.precision(folder) == "torch-rocm-fp32-undilated-splitk64-f80a67a33929af40"


def test_a_host_that_stops_answering_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    silent = SERVER.replace("        return x", "        import time; time.sleep(60)")
    painter = remote.RemoteInpainter(
        "host", folder, command=[*server(folder)[:3], silent, str(folder)]
    )
    monkeypatch.setattr(remote, "READ_SECONDS", 0.5)
    with pytest.raises(TimeoutError, match="0.5 s"):
        painter.tile(np.zeros((1, 4, 432, 3), np.uint8), np.zeros((1, 4, 432), np.uint8),
                     slice(0, 4))  # fmt: skip
    assert painter._process.wait(timeout=5) == -9
    painter.close()


def test_split_scores_equal_the_plain_product() -> None:
    torch.manual_seed(1)
    q, k = torch.rand(1, 2, 2048, dtype=torch.float64), torch.rand(1, 2, 2048, dtype=torch.float64)
    plain = torch.matmul(q, k.transpose(-2, -1)) / 2048**0.5
    assert torch.allclose(remote.scores(torch, q, k), plain, rtol=1e-12, atol=0)
    short = torch.rand(1, 4, 64)
    assert torch.equal(remote.scores(torch, short, short),
                       torch.matmul(short, short.transpose(-2, -1)) / 8)  # fmt: skip


def test_the_undilated_conv_gives_the_dilated_sums() -> None:
    torch.manual_seed(2)
    dilated = torch.nn.Conv2d(3, 5, 3, padding=2, dilation=2).double()
    x = torch.rand(2, 3, 6, 8, dtype=torch.float64)
    with torch.no_grad():
        assert torch.allclose(remote.undilated(dilated)(x), dilated(x), rtol=1e-12, atol=1e-12)
    with pytest.raises(ValueError, match="dilation 2"):
        remote.undilated(torch.nn.Conv2d(3, 5, 3, padding=1))


def test_the_runner_is_the_pinned_network_with_both_rewrites(tmp_path: Path) -> None:
    folder = network(tmp_path / "sttn")
    namespace: dict[str, object] = {}
    exec(compile(ARCHITECTURE, "architecture", "exec"), namespace)
    reference = namespace["InpaintGenerator"]
    attention: Any = namespace["MultiHeadedAttention"]
    assert isinstance(reference, type)
    attention.forward = subtitle_sttn.patch_attention
    plain = reference()
    plain.load_state_dict(torch.load(folder / "sttn.pth", weights_only=True)["netG"])
    x = np.random.default_rng(3).uniform(-1, 1, (2, 3, 4, 6)).astype(np.float32)
    with torch.no_grad():
        features = plain.encoder(torch.from_numpy(x))
        state = {"x": features, "m": None, "b": 1, "c": 4}
        expected = torch.tanh(plain.decoder(plain.transformer(state)["x"])).numpy()
    run = remote.rocm_runner(folder, device="cpu")
    assert np.allclose(run(x, ((3, 2),)), expected, atol=1e-6)


def test_main_serves_the_named_graphs(monkeypatch: pytest.MonkeyPatch) -> None:
    served: list[Path] = []

    def serve(folder: Path, reader: object, writer: object) -> int:
        served.append(folder)
        return 0

    monkeypatch.setattr(remote, "serve", serve)
    assert remote.main(["serve", "onnx"]) == 0
    assert served == [Path("onnx")]


def test_push_copies_the_module_and_every_graph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = graphs(tmp_path / "onnx", monkeypatch)
    ran: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **options: ran.append(command))
    assert remote.main(["push", "my-win", str(folder)]) == 0
    assert ran[1][-2:] == [remote.__file__, "my-win:replay-offload/src/replay/"]
    assert ran[0][-1] == r"if not exist replay-offload\sttn mkdir replay-offload\sttn"
    assert ran[2][-3:] == [str(folder / "architecture.py"), str(folder / "sttn.pth"),
                           "my-win:replay-offload/sttn/"]  # fmt: skip
