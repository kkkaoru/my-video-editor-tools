"""STTN caption refills on a remote host's GPU (user, 2026-11-14: 字幕除去も my-win の Radeon で).

A chunk job started with ``REPLAY_STTN_REMOTE`` naming a host prepared like the face-columns
host (``face_columns_remote``) fills its tiles there: ``RemoteInpainter`` is a drop-in
``subtitle_sttn.Tiler``. It runs the same neighbour runs as ``subtitle_sttn.Inpainter`` (no
reference frames) and averages them here; the host only runs one run's network on its frames.

The host runs the pinned checkpoint and architecture (copied to ``MODELS`` on it and checked by
digest) in PyTorch on ROCm (AMD TheRock nightly for gfx1030, ``backends\rocm\venv``) in float32:
RDNA2 has no bfloat16 and float16 overflows on real content. DirectML is never used (user,
2026-11-14). Two exact rewrites make it fast there (measured 2026-11-14, h240 4.30 s to 0.46 s a
run, under 0.01 8-bit levels from the CPU reference): each 3x3 dilation-2 feed-forward conv runs as
one dilation-1 conv over the four even/odd sub-images (MIOpen has no fast dilated kernel), and the
attention scores of a few tokens with very long rows are summed from ``SPLIT_K`` partial products
(rocBLAS is slow on that shape).

The host process is ``python -m replay.sttn_remote serve`` over one ssh connection per chunk; it
imports only NumPy and PyTorch. A request is a JSON header (with the tile height's attention
patches) and the run's uint8 frames and masks (zlib level 1); the answer is the needed frames'
requested rows as float16 0..255 (finer than bfloat16's own step). Every read has a deadline:
a host that stalls fails the chunk, which ``source_clean_run`` then runs again, never half here
and half there.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import importlib.util
import json
import math
import os
import select
import struct
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Any

import numpy as np
from numpy.typing import NDArray

HOST_ENV = "REPLAY_STTN_REMOTE"
MODELS = "sttn"  # the checkpoint's folder under the host's replay-offload
# subtitle_sttn's names and NEIGHBORS: that module needs OpenCV, which the host lacks.
FILES = ("architecture.py", "sttn.pth")
WIDTH = 432
NEIGHBORS = 10
LENGTH = struct.Struct("<I")
MAX_HEADER = 1 << 20
LEVEL = 1
READ_SECONDS = 120.0  # a run takes under a second; a new height's first compiles for seconds
HELLO_SECONDS = 180.0  # the host hashes the checkpoint and loads the network first
SPLIT_K = 64
LONG_ROWS = 1024  # values per token above which the scores are split (h240's 414720 per 21)
COMPUTE = f"torch-rocm-fp32-undilated-splitk{SPLIT_K}"
DEVICE = "cuda"  # ROCm's HIP device in PyTorch
# On the host: MIOpen keeps its compiled kernels in the ROCm backend's cache.
SERVE = (
    r"cd /d %USERPROFILE%\replay-offload && set PYTHONPATH=src&& "
    r"set TEMP=%USERPROFILE%\replay-offload\backends\tmp&& "
    r"set TMP=%USERPROFILE%\replay-offload\backends\tmp&& "
    r"set MIOPEN_USER_DB_PATH=%USERPROFILE%\replay-offload\backends\rocm\cache\miopen&& "
    r"set MIOPEN_CUSTOM_CACHE_DIR=%USERPROFILE%\replay-offload\backends\rocm\cache\miopen&& "
    r"backends\rocm\venv\Scripts\python.exe -B -m replay.sttn_remote serve " + MODELS
)
SERVE_LINUX = f"cd replay-offload && PYTHONPATH=src python3 -B -m replay.sttn_remote serve {MODELS}"

Runner = Any  # (masked NCHW float32 frames, attention patches) -> tanh output, float32


def digests(folder: Path) -> dict[str, str]:
    """The pinned architecture's and checkpoint's SHA-256 by file name."""
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in FILES}


def precision(models: Path) -> str:
    """The remote fill's precision for chunk pins, naming the exact network and rewrites."""
    joined = json.dumps(digests(models), sort_keys=True).encode()
    return f"{COMPUTE}-{hashlib.sha256(joined).hexdigest()[:16]}"


def send(stream: IO[bytes], header: dict[str, object], payload: bytes = b"") -> None:
    text = json.dumps({**header, "bytes": len(payload)}).encode()
    stream.write(LENGTH.pack(len(text)) + text + payload)
    stream.flush()


def read_exact(stream: IO[bytes], size: int, deadline: float | None) -> bytes:
    """``size`` bytes; ``deadline`` seconds per wait for more (None: block)."""
    parts: list[bytes] = []
    left = size
    while left:
        if deadline is not None:
            ready, _, _ = select.select([stream], [], [], deadline)
            if not ready:
                raise TimeoutError(f"No answer within {deadline:g} s")
        chunk = os.read(stream.fileno(), left)
        if not chunk:
            raise EOFError("The stream ended")
        parts.append(chunk)
        left -= len(chunk)
    return b"".join(parts)


def receive(stream: IO[bytes], deadline: float | None = None) -> tuple[dict[str, Any], bytes]:
    (size,) = LENGTH.unpack(read_exact(stream, LENGTH.size, deadline))
    if size > MAX_HEADER:
        raise ValueError("A header exceeds its byte budget")
    header = json.loads(read_exact(stream, size, deadline))
    if not isinstance(header, dict):
        raise ValueError("A header must be a JSON object")
    payload = read_exact(stream, int(header["bytes"]), deadline)
    return header, payload


def masked_input(frames: NDArray[np.uint8], masks: NDArray[np.uint8]) -> NDArray[np.float32]:
    """The encoder's input: ``(byte / 255 * 2 - 1) * (1 - mask)``, NCHW, float32."""
    pixels = frames.astype(np.float32) / 255 * 2 - 1
    pixels *= 1 - masks[..., None].astype(np.float32)
    return np.ascontiguousarray(pixels.transpose(0, 3, 1, 2))


def answer(run: Runner, header: dict[str, Any], payload: bytes) -> NDArray[np.float16]:
    """One run's needed frames and rows as 0..255 values."""
    count, height = int(header["t"]), int(header["h"])
    patches = tuple((int(width), int(tall)) for width, tall in header["patches"])
    raw = zlib.decompress(payload)
    split = count * height * WIDTH * 3
    frames = np.frombuffer(raw[:split], np.uint8).reshape(count, height, WIDTH, 3)
    masks = np.frombuffer(raw[split:], np.uint8).reshape(count, height, WIDTH)
    predicted = run(masked_input(frames, masks), patches)
    decode = np.asarray(header["decode"], np.intp)
    top, bottom = int(header["top"]), int(header["bottom"])
    rows = np.asarray(predicted, np.float32)[decode, :, top:bottom]
    return ((rows + 1) / 2 * 255).astype(np.float16)


def scores(torch: Any, q: Any, k: Any) -> Any:
    """``q k^T / sqrt(d)`` of one level; a few tokens with very long rows (h240's coarsest level)
    as ``SPLIT_K`` partial products summed, which rocBLAS computes 3x faster."""
    batch, tokens, size = q.shape
    if batch != 1 or size % SPLIT_K or size // tokens < LONG_ROWS:
        return torch.matmul(q, k.transpose(-2, -1)) / math.sqrt(size)
    parts = q.reshape(tokens, SPLIT_K, size // SPLIT_K).transpose(0, 1)
    keys = k.reshape(tokens, SPLIT_K, size // SPLIT_K).permute(1, 2, 0)
    return torch.bmm(parts, keys).sum(0, keepdim=True) / math.sqrt(size)


def split_attention(self: Any, x: Any, m: Any, b: int, c: int) -> Any:
    """``subtitle_sttn.patch_attention`` (the pinned attention without its unused mask) with the
    scores from ``scores``."""
    torch = importlib.import_module("torch")
    functional = importlib.import_module("torch.nn.functional")
    frames_total, _, h, w = x.size()
    t = frames_total // b
    d_k = c // len(self.patchsize)
    weight = torch.cat([self.query_embedding.weight, self.key_embedding.weight,
                        self.value_embedding.weight])  # fmt: skip
    bias = torch.cat([self.query_embedding.bias, self.key_embedding.bias,
                      self.value_embedding.bias])  # fmt: skip
    q_all, k_all, v_all = functional.conv2d(x, weight, bias).chunk(3, dim=1)
    output = []
    for level, (width, height) in enumerate(self.patchsize):
        out_w, out_h = w // width, h // height
        shape = (b, t, d_k, out_h, height, out_w, width)
        q, k, v = (
            z[:, level * d_k : (level + 1) * d_k]
            .reshape(shape)
            .permute(0, 1, 3, 5, 2, 4, 6)
            .reshape(b, t * out_h * out_w, -1)
            for z in (q_all, k_all, v_all)
        )
        y = torch.matmul(functional.softmax(scores(torch, q, k), dim=-1), v)
        y = y.view(b, t, out_h, out_w, d_k, height, width).permute(0, 1, 4, 2, 5, 3, 6)
        output.append(y.reshape(frames_total, d_k, h, w))
    return self.output_linear(torch.cat(output, 1))


def undilated(conv: Any) -> Any:
    """A 3x3, dilation-2, padding-2 conv as the same weights' dilation-1 conv over the input's
    four even/odd sub-images (even height and width): the same sums."""
    if (tuple(conv.kernel_size), tuple(conv.dilation), tuple(conv.padding)) != ((3, 3), (2, 2),
                                                                               (2, 2)):  # fmt: skip
        raise ValueError("Only a 3x3 conv with dilation 2 and padding 2 is rewritten")
    import torch

    plain = torch.nn.Conv2d(conv.in_channels, conv.out_channels, 3, padding=1).to(conv.weight)
    plain.load_state_dict(conv.state_dict())

    class Undilated(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.conv = plain

        def forward(self, x: Any) -> Any:
            n, c, h, w = x.shape
            sub = x.reshape(n, c, h // 2, 2, w // 2, 2).permute(3, 5, 0, 1, 2, 4)
            y = self.conv(sub.reshape(4 * n, c, h // 2, w // 2))
            k = y.shape[1]
            return (
                y.reshape(2, 2, n, k, h // 2, w // 2).permute(2, 3, 4, 0, 5, 1).reshape(n, k, h, w)
            )

    return Undilated()


def rocm_runner(folder: Path, device: str = DEVICE) -> Runner:
    """The pinned network on ``device`` in float32 with the two rewrites, as one run's function."""
    torch = importlib.import_module("torch")
    spec = importlib.util.spec_from_file_location("replay_sttn_remote_architecture",
                                                  folder / FILES[0])  # fmt: skip
    if spec is None or spec.loader is None:
        raise ValueError("Cannot load the STTN architecture")
    architecture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(architecture)
    architecture.MultiHeadedAttention.forward = split_attention
    network = architecture.InpaintGenerator()
    state = torch.load(folder / FILES[1], map_location="cpu", weights_only=True)
    network.load_state_dict(state.get("netG", state))
    network = network.eval().to(device)
    for block in network.transformer:
        block.feed_forward.conv[0] = undilated(block.feed_forward.conv[0])
    attentions = [module for module in network.modules() if hasattr(module, "patchsize")]

    def run(x: NDArray[np.float32], patches: tuple[tuple[int, int], ...]) -> NDArray[np.float32]:
        for attention in attentions:
            attention.patchsize = list(patches)
        with torch.no_grad():
            features = network.encoder(torch.from_numpy(x).to(device))
            state = {"x": features, "m": None, "b": 1, "c": features.shape[1]}
            found = torch.tanh(network.decoder(network.transformer(state)["x"]))
            return np.asarray(found.cpu().numpy(), np.float32)

    return run


def serve(folder: Path, reader: IO[bytes], writer: IO[bytes], *, opener: Any = rocm_runner) -> int:
    """Answer requests until the stream ends; a failed request is answered with its error."""
    send(writer, {"models": digests(folder)})
    run = opener(folder)
    while True:
        try:
            header, payload = receive(reader)
        except EOFError:
            return 0
        try:
            started = time.perf_counter()
            values = answer(run, header, payload).tobytes()
            send(writer, {"seconds": round(time.perf_counter() - started, 4)}, values)
        except (ValueError, KeyError, TypeError, RuntimeError, zlib.error) as error:
            send(writer, {"error": f"{type(error).__name__}: {error}"})


def runs(count: int, wanted: NDArray[np.bool_]) -> list[tuple[slice, NDArray[np.intp]]]:
    """``subtitle_sttn.Inpainter``'s neighbour runs (no references) holding a needed frame."""
    found = []
    for centre in range(NEIGHBORS // 2, count + NEIGHBORS, 2 * NEIGHBORS):
        near = slice(max(0, centre - NEIGHBORS), min(count, centre + NEIGHBORS + 1))
        decode = np.flatnonzero(wanted[near])
        if len(decode):
            found.append((near, decode))
    return found


class RemoteInpainter:
    """``subtitle_sttn.Tiler`` on ``host``; one ssh connection for the inpainter's life."""

    def __init__(self, host: str, models: Path, *, command: Sequence[str] | None = None) -> None:
        from replay.face_columns_remote import CONNECT, is_linux
        from replay.subtitle_sttn import PATCHES

        pins = digests(models)
        self._patches = PATCHES
        serve = SERVE_LINUX if is_linux(host) else SERVE
        self._process = subprocess.Popen(
            list(command) if command is not None else ["ssh", *CONNECT, host, serve],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )  # fmt: skip
        self._lock = threading.Lock()
        self.host_seconds = 0.0  # the last tile's network time on the host
        try:
            hello, _ = receive(self._out, HELLO_SECONDS)
        except (TimeoutError, EOFError, ValueError) as error:
            self.close()
            raise RuntimeError(f"The STTN host {host} did not start: {error}") from error
        if hello.get("models") != pins:
            self.close()
            raise RuntimeError(f"The STTN network on {host} differs from {models}")

    @property
    def _in(self) -> IO[bytes]:
        stream = self._process.stdin
        if stream is None:
            raise RuntimeError("The STTN host has no input")
        return stream

    @property
    def _out(self) -> IO[bytes]:
        stream = self._process.stdout
        if stream is None:
            raise RuntimeError("The STTN host has no output")
        return stream

    def tile(
        self,
        frames: NDArray[np.uint8],
        masks: NDArray[np.uint8],
        rows: slice,
        needed: NDArray[np.bool_] | None = None,
    ) -> NDArray[np.float32]:
        """Like ``Inpainter.tile``: the rows' predicted pixels (0..255), unneeded frames 0."""
        count, height = frames.shape[:2]
        start, stop = rows.indices(height)[:2]
        wanted = np.ones(count, bool) if needed is None else needed
        found = runs(count, wanted)
        out = np.zeros((count, stop - start, WIDTH, 3), np.float32)
        weight = np.zeros(count, np.float32)
        self.host_seconds = 0.0
        failures: list[BaseException] = []

        def requests() -> None:
            try:
                for near, decode in found:
                    payload = zlib.compress(
                        np.ascontiguousarray(frames[near]).tobytes()
                        + np.ascontiguousarray(masks[near]).tobytes(),
                        LEVEL,
                    )
                    patches = [list(item) for item in self._patches[height]]
                    header = {"h": height, "t": near.stop - near.start, "top": start,
                              "bottom": stop, "decode": decode.tolist(),
                              "patches": patches}  # fmt: skip
                    send(self._in, header, payload)
            except OSError as error:
                failures.append(error)

        with self._lock:  # one tile at a time: answers come back in request order
            writer = threading.Thread(target=requests)
            writer.start()
            try:
                for near, decode in found:
                    header, payload = receive(self._out, READ_SECONDS)
                    if "error" in header:
                        raise RuntimeError(f"The STTN host failed: {header['error']}")
                    self.host_seconds += float(header.get("seconds", 0.0))
                    shape = (len(decode), 3, stop - start, WIDTH)
                    values = np.frombuffer(payload, np.float16).reshape(shape)
                    at = decode + near.start
                    out[at] += values.transpose(0, 2, 3, 1)
                    weight[at] += 1
            except (RuntimeError, TimeoutError, EOFError, ValueError):
                self._process.kill()  # the writer may block on a host that stopped reading
                raise
            finally:
                writer.join()
        if failures:
            raise RuntimeError(f"Sending to the STTN host failed: {failures[0]}")
        return np.asarray(out / np.maximum(weight, 1)[:, None, None, None], np.float32)

    def close(self) -> None:
        if self._process.stdin is not None:
            with contextlib.suppress(BrokenPipeError):  # the host has gone already
                self._process.stdin.close()
        try:
            self._process.wait(timeout=READ_SECONDS)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()


def push(host: str, models: Path) -> None:
    """This module and the pinned network onto a host whose ROCm backend is set up
    (``scripts/remote-sr-setup.ps1``)."""
    from replay.face_columns_remote import CONNECT, ROOT, copy

    subprocess.run(["ssh", *CONNECT, host, rf"if not exist {ROOT}\{MODELS} mkdir {ROOT}\{MODELS}"],
                   check=True, stdin=subprocess.DEVNULL)  # fmt: skip
    copy([str(Path(__file__))], f"{host}:{ROOT}/src/replay/")
    copy([str(models / name) for name in FILES], f"{host}:{ROOT}/{MODELS}/")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serving = commands.add_parser("serve", help="answer runs on stdin (on the host)")
    serving.add_argument("models", type=Path)
    pushing = commands.add_parser("push", help="copy this module and the network to a host")
    pushing.add_argument("host")
    pushing.add_argument("models", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "push":
        push(arguments.host, arguments.models)
        return 0
    return serve(arguments.models, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    raise SystemExit(main())
