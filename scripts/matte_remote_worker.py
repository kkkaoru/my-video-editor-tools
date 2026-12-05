"""Make a recording's window silhouettes on a remote host, one mask per ``--rate`` seconds.

Runs on the offload host (``scripts/remote-sr-setup.ps1``'s tree) and is driven by
``replay.source_matte_remote``: it decodes the window straight from the recording, samples it at
``--rate`` and writes ``mask-00000.png`` upward as 8-bit grey, the same sequence the on-Mac
``foreground-matte`` writes.

    python matte_remote_worker.py --source S.mp4 --window 1406,568,490,490 --rate 15 \
        --out DIR --model-dir C:\\...\\anime-seg --checkpoint ...\\isnetis.ckpt --img-size 640

``--start``/``--count`` resume a sequence a stopped run left; the numbering continues from
``--start`` so the masks join the ones already there.
"""

from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import numpy as np


def repo_module(directory: Path, name: str) -> ModuleType:
    """A module of the model checkout the host was prepared with."""
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    return importlib.import_module(name)


def window(value: str) -> tuple[int, int, int, int]:
    """``x,y,w,h`` of the window the masks cover."""
    parts = [int(part) for part in value.split(",")]
    if len(parts) != 4 or parts[2] < 8 or parts[3] < 8:
        raise SystemExit(f"--window needs x,y,w,h; got {value}")
    return (parts[0], parts[1], parts[2], parts[3])


def whole(ffmpeg: str, source: Path) -> tuple[int, int]:
    """The source's own frame size: the context the model is asked about by default."""
    probe = str(Path(ffmpeg).with_name("ffprobe"))
    if not Path(probe).exists():
        probe = "ffprobe"
    found = subprocess.run(
        [probe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(source)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    width, height = (int(part) for part in found.stdout.strip().split(",")[:2])
    return width, height


def frames(
    ffmpeg: str, source: Path, box: tuple[int, int, int, int], rate: int, start: int, count: int
) -> Iterator[np.ndarray]:
    """The context's frames at ``rate`` per second from ``start``, as RGB ``uint8`` arrays."""
    x, y, width, height = box
    command = [
        ffmpeg, "-v", "error", "-nostdin",
        "-ss", f"{start / rate:.6f}", "-i", str(source),
        "-vf", f"crop={width}:{height}:{x}:{y},fps={rate}",
        "-frames:v", str(count),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]  # fmt: skip
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert process.stdout is not None
    size = width * height * 3
    try:
        while True:
            buffer = process.stdout.read(size)
            if len(buffer) < size:
                break
            yield np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 3)
    finally:
        process.stdout.close()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            # ffmpeg is still writing the frames we stopped reading; it has nothing left to say.
            process.kill()
            process.wait()


def steepened(mask: np.ndarray, black: float, white: float) -> np.ndarray:
    """The mask with its input levels set: below ``black`` is background, above ``white`` is her.

    The model answers a wide soft ramp, and the window's own background is pale enough to sit at a
    quarter or a third of it.  Cutting the ramp at its two ends keeps her whole and drops the
    background, which a plain gain around half cannot do without thinning her hair.
    """
    plane = np.asarray(mask, dtype=np.float32)
    if plane.ndim == 3:
        plane = plane[:, :, 0]
    if white <= black:
        raise SystemExit(f"--white must be above --black; got {black} and {white}")
    return np.clip((plane - black) / (white - black), 0.0, 1.0)


def prepared(frame: np.ndarray, size: int) -> np.ndarray:
    """A frame padded to the model's square input, as ``inference.get_mask`` prepares it."""
    image = (frame / 255.0).astype(np.float32)
    height, width = image.shape[:2]
    tall, wide = (
        (size, int(size * width / height)) if height > width else (int(size * height / width), size)
    )
    top, left = (size - tall) // 2, (size - wide) // 2
    canvas = np.zeros((size, size, 3), dtype=np.float32)
    canvas[top : top + tall, left : left + wide] = cv2_resize(image, wide, tall)
    return np.transpose(canvas, (2, 0, 1))


def cv2_resize(image: np.ndarray, width: int, height: int) -> np.ndarray:
    """``cv2.resize`` without importing OpenCV at module scope: the Mac has no such requirement."""
    import cv2  # noqa: PLC0415 - the host's environment

    return cv2.resize(image, (width, height))


def unbatched(prediction: np.ndarray, frame: np.ndarray, size: int) -> np.ndarray:
    """One model answer cropped back out of the square input and scaled to the frame."""
    import cv2  # noqa: PLC0415

    while prediction.ndim > 2:
        prediction = prediction[0]
    height, width = frame.shape[:2]
    tall, wide = (
        (size, int(size * width / height)) if height > width else (int(size * height / width), size)
    )
    top, left = (size - tall) // 2, (size - wide) // 2
    plane = prediction[top : top + tall, left : left + wide]
    return cv2.resize(plane, (width, height))[:, :, np.newaxis]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--window", type=window, required=True)
    parser.add_argument(
        "--context",
        type=window,
        default=None,
        help="the region the model sees; the whole frame when it is not given, which is what"
        " separates her from her own backdrop",
    )
    parser.add_argument("--rate", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--img-size", type=int, default=640)
    parser.add_argument("--net", default="isnet_is")
    parser.add_argument("--black", type=float, default=0.0, help="input level that is background")
    parser.add_argument("--white", type=float, default=1.0, help="input level that is her")
    parser.add_argument("--batch", type=int, default=1, help="frames the model carries at once")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=0, help="0 for every frame after --start")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    arguments = parser.parse_args(argv)
    import cv2  # noqa: PLC0415 - the host's environment, not this checkout's
    import torch  # noqa: PLC0415
    from torch.cuda import amp  # noqa: PLC0415

    train = repo_module(arguments.model_dir, "train")
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    model = train.AnimeSegmentation.try_load(
        arguments.net, str(arguments.checkpoint), device, img_size=arguments.img_size
    )
    model.eval()
    model.to(torch.device(device))
    arguments.out.mkdir(parents=True, exist_ok=True)
    total = arguments.count or 10**9
    window_x, window_y, window_w, window_h = arguments.window
    # Asked about the bust window alone the model answers her pale backdrop as foreground — 74 %
    # of the window against her own 37 % — so the whole frame is what it sees unless told otherwise.
    context = arguments.context or (0, 0, *whole(arguments.ffmpeg, arguments.source))
    # The model is asked about the whole frame, where she is a subject rather than the picture,
    # and only the window's part of its answer is kept.
    top = max(0, window_y - context[1])
    left = max(0, window_x - context[0])
    batch = max(1, arguments.batch)
    written = 0

    def carry(held: list[np.ndarray], index: int) -> None:
        """Carry ``held`` through the model once and write their window's masks from ``index``."""
        nonlocal written
        if not held:
            return
        stack = (
            torch.from_numpy(np.stack([prepared(frame, arguments.img_size) for frame in held]))
            .float()
            .to(model.device)
        )
        with torch.no_grad(), amp.autocast():
            prediction = model(stack).float().cpu().numpy()
        for offset, frame in enumerate(held):
            alpha = unbatched(prediction[offset], frame, arguments.img_size)
            alpha = steepened(alpha, arguments.black, arguments.white)
            cropped = alpha[top : top + window_h, left : left + window_w]
            if cropped.shape != (window_h, window_w):
                cropped = cv2.resize(cropped, (window_w, window_h), interpolation=cv2.INTER_LINEAR)
            name = arguments.out / f"mask-{index + offset:05d}.png"
            cv2.imwrite(str(name), np.round(np.clip(cropped, 0.0, 1.0) * 255.0).astype(np.uint8))
        written += len(held)

    held: list[np.ndarray] = []
    for frame in frames(arguments.ffmpeg, arguments.source, context, arguments.rate,
                        arguments.start, total):  # fmt: skip
        held.append(frame)
        if len(held) >= batch:
            carry(held, arguments.start + written)
            held = []
            if written % 200 < batch:
                print(f"frame {written}", file=sys.stderr, flush=True)
    carry(held, arguments.start + written)
    print(f"wrote {written}", flush=True)
    return 0 if written else 1


if __name__ == "__main__":
    raise SystemExit(main())
