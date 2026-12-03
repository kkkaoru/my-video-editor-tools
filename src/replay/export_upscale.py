"""A written movie's picture again, upscaled by AI to 1080p or 720p.

The Viewer's export writes the ranges it was asked for; this rebuilds that movie's frames through
``replay.face_columns_sr`` (Real-ESRGAN x4 on the Neural Engine and the GPU) and keeps the chosen
short edge, with the movie's own audio copied, so the export stays at the target resolution
instead of being stretched to it (user, 2026-11-22). Parts are made here and on the backends
``replay.remote_orchestra`` finds ready (my-win's Radeon, a Colab runtime), so every machine
shares the range.

    python -m replay.export_upscale build CONFIG.json
    python -m replay.export_upscale verify RECEIPT.json
    python -m replay.export_upscale status FOLDER

    {"version": 1, "input": IN.mp4, "output": OUT.mp4, "shortEdge": 1080, "parts": 300}

``parts`` is the frames of one SR run (each process pays its program's load); ``shortEdge`` is
1080 or 720; ``ranges`` splits the movie into the clip ranges the export was made from, so one
range's frames are made on one backend; ``backends`` is the machine order to prefer. The receipt
beside the output names each part's backend and the written movie's own size, so ``verify`` proves
the upscale ran rather than passed the input through.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from replay import face_columns_remote as remote
from replay import gpu_lease, remote_orchestra
from replay.core import ReplayError, write_private_text
from replay.recordings import record

VERSION = 1
KEYS = frozenset(
    {"version", "input", "output", "shortEdge", "parts", "backends", "ranges", "parentPid"}
)
OPTIONAL = frozenset({"backends", "ranges", "parentPid"})
TARGETS = (2160, 1080, 720)
# The edge the pass renders at: above every delivered source, so a 1080 movie is really upscaled
# (a target at or below the source was written as it was, adding no detail).
RENDER_EDGE = 2160
# A movie already larger than the target is written as it is: upscaling it would only grow it.
ALREADY_AT_TARGET = "the movie is already at the target size"
SCALE = 4  # Real-ESRGAN realesr-animevideov3's factor
SR_PYTHON = Path("edits/.venv-face-sr/bin/python")
SR_MODEL = Path("edits/models/realesr-animevideov3/realesr-animevideov3.pth")
LEASE_STEP = "export-upscale"
LOCAL = "mac"
# A job nobody has written to for this long is not progressing, and ``status`` says so.
STALL_SECONDS = 900
PARENT_POLL_SECONDS = 5
# A claim older than this is a host that died: its part is offered again instead of never made.
CLAIM_STALE_SECONDS = 900
# libx264 is the one encoder this Mac, a Windows host and a Colab runtime all run, so every
# part joins the next without re-encoding (user, 2026-11-22).
ENCODER = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-level", "5.2",
    "-tag:v", "avc1", "-pix_fmt", "yuv420p",
]  # fmt: skip
STREAM = {"codec_name": "h264", "pix_fmt": "yuv420p"}


@dataclass(frozen=True)
class Movie:
    """A movie's own frame: its size, its frames and its rate."""

    path: Path
    width: int
    height: int
    frames: int
    rate: Fraction


@dataclass(frozen=True)
class Part:
    """One SR run's frames: its job, its movie and the marker a host claimed it with."""

    index: int
    first: int
    frames: int
    job: Path
    movie: Path
    claim: Path


def number(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ReplayError(f"{name} is a whole number above zero")
    return value


def probed(stream: Mapping[str, object], path: Path) -> Movie:
    """The frame a probe read, refusing a movie without one."""
    rate_text = str(stream.get("r_frame_rate", "0/1"))
    try:
        rate = Fraction(rate_text)
    except (ValueError, ZeroDivisionError):
        raise ReplayError(f"The movie's rate is not a fraction: {rate_text}") from None
    width = number(stream.get("width"), "The movie's width")
    height = number(stream.get("height"), "The movie's height")
    frames = stream.get("nb_frames")
    if isinstance(frames, str) and frames.isdigit():
        count = int(frames)
    else:
        seconds = float(str(stream.get("duration", "0")))
        count = round(seconds * float(rate))
    return Movie(path, width, height, number(count, "The movie's frames"), rate)


def probe(path: Path, *, ffprobe: str = "ffprobe") -> Movie:
    """``path``'s own frame, read by ``ffprobe``."""
    run = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,nb_frames,r_frame_rate,duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if run.returncode:
        raise ReplayError(f"{path.name} cannot be read: {run.stderr.strip()}")
    streams = record(json.loads(run.stdout)).get("streams")
    if not isinstance(streams, list) or not streams:
        raise ReplayError(f"{path.name} holds no picture")
    return probed(record(streams[0]), path)


def even(value: int) -> int:
    return value if value % 2 == 0 else value + 1


def target_size(movie: Movie, short_edge: int) -> tuple[int, int]:
    """The size ``movie`` is written at: its own frame, its short edge ``short_edge``."""
    if short_edge not in TARGETS:
        raise ReplayError(f"shortEdge is one of {', '.join(str(t) for t in TARGETS)}")
    if movie.width <= movie.height:
        return even(short_edge), even(round(short_edge * movie.height / movie.width))
    return even(round(short_edge * movie.width / movie.height)), even(short_edge)


def parts_of(folder: Path, frames: int, size: int,
             ranges: Sequence[int] = ()) -> list[Part]:  # fmt: skip
    """One part per SR run: ``ranges`` when they add up to ``frames`` (a part per clip range,
    so each range's frames are made on one backend), equal ``size``-frame parts otherwise."""
    counts = [max(1, count) for count in ranges] if sum(ranges) == frames else []
    if not counts:
        counts = [min(size, frames - first) for first in range(0, frames, size)]
    parts: list[Part] = []
    first = 0
    for index, count in enumerate(counts):
        parts.append(
            Part(
                index,
                first,
                count,
                folder / f"part-{index:04}.sr-job.json",
                folder / f"part-{index:04}.mp4",
                folder / f"part-{index:04}.claim",
            )
        )
        first += count
    return parts


def job_for(movie: Movie, part: Part, model: Path) -> dict[str, object]:
    """What ``replay.face_columns_sr`` upscales for one part: the whole frame, both sides alike.

    The canvas is exactly one panel wide and both windows start at the frame's left edge, so the
    column join blends a window with itself and the panel *is* the upscaled frame.
    """
    panel = (movie.width * SCALE, movie.height * SCALE)
    return {
        "source": str(movie.path),
        "segments": [[part.first / float(movie.rate), part.frames]],
        "sourceSize": [movie.width, movie.height], "column": movie.width,
        "panel": list(panel), "canvasWidth": panel[0], "model": str(model),
        "windows": {"left": [0] * part.frames, "right": [0] * part.frames},
    }  # fmt: skip


def scaled(size: tuple[int, int], rate: Fraction) -> list[str]:
    """The encoder's arguments: the panel resampled to ``size`` at the movie's own rate."""
    return [
        "-vf", f"scale={size[0]}:{size[1]}:flags=lanczos",
        "-r", f"{rate.numerator}/{rate.denominator}",
        *ENCODER,
    ]  # fmt: skip


def part_command(frames: int, panel: tuple[int, int], size: tuple[int, int], rate: Fraction,
                 output: Path) -> list[str]:  # fmt: skip
    """A host's whole ffmpeg line: the upscaler's raw frames on stdin into its part.

    ``face_columns_remote.command`` keeps ``[1:-1]`` of this list, so the input, the filter and
    the codec all travel and the last element is the host's own path.
    """
    return [
        "ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{panel[0]}x{panel[1]}", "-framerate", f"{rate.numerator}/{rate.denominator}",
        "-i", "pipe:0",
        "-frames:v", str(frames), *scaled(size, rate), str(output),
    ]  # fmt: skip


def make_local(movie: Movie, part: Part, *, model: Path, size: tuple[int, int],
               checkout: Path) -> str:  # fmt: skip
    """One part here, the Neural Engine and the GPU together, straight into its encoder."""
    part.job.write_text(json.dumps(job_for(movie, part, model)) + "\n", encoding="utf-8")
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    upscale = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr", str(part.job)]
    encode = [
        "ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{movie.width * SCALE}x{movie.height * SCALE}",
        "-framerate", f"{movie.rate.numerator}/{movie.rate.denominator}",
        "-i", "-", *scaled(size, movie.rate), str(part.movie),
    ]  # fmt: skip
    with subprocess.Popen(upscale, stdout=subprocess.PIPE, env=environment,
                          stdin=subprocess.DEVNULL) as upscaler:  # fmt: skip
        encoder = subprocess.run(encode, stdin=upscaler.stdout, check=False)
    if upscaler.returncode or encoder.returncode:
        raise ReplayError(f"Upscaling ({upscaler.returncode}) or encoding "
                          f"({encoder.returncode}) failed for {part.movie.name}")  # fmt: skip
    remote.verify(part.movie, part.frames, size, STREAM)
    return LOCAL


def make_remote(part: Part, host: str, *, movie: Movie, model: Path, size: tuple[int, int],
                checkout: Path) -> str:  # fmt: skip
    """One claimed part on ``host``; the claim goes when it is done or fails."""
    download = part.movie.with_name(f"remote-{part.movie.name}")
    try:
        part.job.write_text(json.dumps(job_for(movie, part, model)) + "\n", encoding="utf-8")
        download.unlink(missing_ok=True)
        sender = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
                  str(part.job), "--send-windows"]  # fmt: skip
        panel = (movie.width * SCALE, movie.height * SCALE)
        remote.make(host, name=part.movie.stem, job=part.job, sender=sender,
                    encoder=part_command(part.frames, panel, size, movie.rate, part.movie),
                    frames=part.frames, size=size, download=download, stream=STREAM)  # fmt: skip
        if not part.movie.exists():  # this machine may have got there first
            download.replace(part.movie)
        remote.log(f"{part.movie.name} made on {host}")
        return host
    finally:
        download.unlink(missing_ok=True)
        part.claim.unlink(missing_ok=True)


def claimed(part: Part) -> bool:
    """Whether this part is the host's: its claim written now, or one left by a dead host."""
    try:
        part.claim.touch(exist_ok=False)
        return True
    except FileExistsError:
        age = time.time() - part.claim.stat().st_mtime
        if age < CLAIM_STALE_SECONDS:
            return False
        part.claim.unlink(missing_ok=True)
        return False


def next_remote(parts: Sequence[Part], front: int) -> Part | None:
    """The last part nobody has, behind this machine's front (it goes forward)."""
    free = [part for part in parts[front + 1:] if not part.movie.exists()
            and not part.claim.exists()]  # fmt: skip
    return free[-1] if free else None


def push_tensors(parts: Sequence[Part], host: str, *, movie: Movie, model: Path,
                 checkout: Path) -> None:  # fmt: skip
    """This geometry's weights and resizes onto ``host`` before any part of it is made.

    Every part shares the movie's geometry, so one job's tensors serve them all; a host left with
    another job's tensors multiplies the wrong shapes.
    """
    sample = parts[0]
    sample.job.write_text(json.dumps(job_for(movie, sample, model)) + "\n", encoding="utf-8")
    tensors = sample.job.with_name("tensors.npz")
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    made = subprocess.run(
        [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
         str(sample.job), "--tensors", str(tensors)],
        env=environment, check=False,
    )  # fmt: skip
    if made.returncode:
        raise ReplayError("The host's tensors could not be built")
    remote.push(host, checkout, tensors)


def remote_parts(parts: Sequence[Part], host: str, *, movie: Movie, model: Path,
                 size: tuple[int, int], checkout: Path, made: dict[int, str],
                 front_of: Callable[[], int]) -> None:  # fmt: skip
    """Parts from the back on ``host`` while this machine goes forward; a failure leaves its
    part here."""
    lock = threading.Lock()

    def take() -> Part | None:
        with lock:
            part = next_remote(parts, front_of())
            if part is None or not claimed(part):
                return None
            return part

    try:
        descriptor = remote.lease(
            host,
            LEASE_STEP,
            step=LEASE_STEP,
            wanted=lambda: next_remote(parts, front_of()) is not None,
        )
        if descriptor is None:
            return
        try:
            push_tensors(parts, host, movie=movie, model=model, checkout=checkout)
            while (part := take()) is not None:
                try:
                    made[part.index] = make_remote(part, host, movie=movie, model=model,
                                                   size=size, checkout=checkout)  # fmt: skip
                except (ReplayError, subprocess.CalledProcessError, OSError) as error:
                    remote.log(f"stopped, {part.movie.name} is made here: {error}")
                    part.claim.unlink(missing_ok=True)
                    return
        finally:
            gpu_lease.release(descriptor)
    except (ReplayError, OSError) as error:
        remote.log(f"stopped, the rest is made here: {error}")


def host_of(order: Sequence[str]) -> str | None:
    """The first backend in ``order`` that answers and is set up, if it is not this machine."""
    found = remote_orchestra.first_ready_remote(",".join(order))
    return found if found != LOCAL else None


def fresh(part: Part, movie: Movie) -> bool:
    """Whether the part on disk holds exactly its frames.

    A run killed while the group movie was still being written leaves a short part, and a join
    of those is not the movie: the reuse skips only a part that is its own frames.
    """
    if not part.movie.exists():
        return False
    try:
        return probe(part.movie).frames == part.frames
    except ReplayError:
        return False


def run_parts(parts: Sequence[Part], movie: Movie, *, model: Path, size: tuple[int, int],
              checkout: Path, order: Sequence[str]) -> dict[int, str]:  # fmt: skip
    """Every part made once: the host from the back, this machine forward."""
    made: dict[int, str] = {}
    front = 0

    def front_of() -> int:
        return front

    host = host_of(order) if len(parts) > 1 else None
    thread: threading.Thread | None = None
    if host is not None:
        thread = threading.Thread(
            target=remote_parts, daemon=True,
            args=(parts, host),
            kwargs={"movie": movie, "model": model, "size": size, "checkout": checkout,
                    "made": made, "front_of": front_of})  # fmt: skip
        thread.start()
    lease = gpu_lease.root()
    for part in parts:
        while not fresh(part, movie):
            if host is not None and thread is not None and part.claim.exists():
                thread.join(timeout=gpu_lease.POLL_SECONDS)
                if not thread.is_alive():
                    thread = None
                continue
            front = part.index
            with gpu_lease.lease(lease, f"export-{movie.path.stem}", step=LEASE_STEP,
                                 job="face-columns"):  # fmt: skip
                if fresh(part, movie):
                    break
                made[part.index] = make_local(movie, part, model=model, size=size,
                                              checkout=checkout)  # fmt: skip
                if not fresh(part, movie):
                    raise ReplayError(f"{part.movie.name} is not its {part.frames} frames")
    if thread is not None:
        thread.join()
    return made


def joined(parts: Sequence[Part], movie: Movie, output: Path, *, folder: Path,
           ffmpeg: str = "ffmpeg") -> None:  # fmt: skip
    """The parts in order with the movie's own audio, so picture and sound keep its clock."""
    frames = sum(probe(part.movie).frames for part in parts)
    if frames != movie.frames:
        raise ReplayError(f"The parts hold {frames} frames, not the movie's {movie.frames}")
    listing = folder / "parts.txt"
    listing.write_text(
        "".join(f"file '{part.movie.resolve().as_posix()}'\n" for part in parts),
        encoding="utf-8",
    )
    silent = folder / "picture.mp4"
    for arguments in (
        [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(silent)],
        [ffmpeg, "-y", "-v", "error", "-i", str(silent), "-i", str(movie.path),
         "-map", "0:v:0", "-map", "1:a?", "-c", "copy", "-movflags", "+faststart",
         str(output)],
    ):  # fmt: skip
        run = subprocess.run(arguments, capture_output=True, text=True, check=False)
        if run.returncode:
            raise ReplayError(f"Joining the parts failed: {run.stderr.strip()}")


def receipt_of(config: Mapping[str, object], movie: Movie, output: Path,
               made: Mapping[int, str], size: tuple[int, int]) -> dict[str, object]:  # fmt: skip
    """What ``verify`` reads: the target, the written size and each part's backend."""
    written = probe(output)
    return {
        "version": VERSION, "input": str(movie.path), "output": str(output),
        "shortEdge": number(config.get("shortEdge"), "shortEdge"),
        "inputSize": [movie.width, movie.height],
        "outputSize": [written.width, written.height],
        "outputFrames": written.frames, "inputFrames": movie.frames,
        "upscaled": bool(made),
        "resampled": min(written.width, written.height) == min(movie.width, movie.height),
        "parts": [
            {"index": index, "frames": frames, "backend": made.get(index, LOCAL)}
            for index, frames in enumerate(counts(config, movie))
        ],
    }  # fmt: skip


def counts(config: Mapping[str, object], movie: Movie) -> list[int]:
    """Each part's frames, in order: the config's own ranges when they add up, else ``parts``."""
    size = number(config.get("parts"), "parts")
    listed = config.get("ranges")
    if isinstance(listed, list) and listed:
        ranges = [number(item, "ranges") for item in listed]
        if sum(ranges) == movie.frames:
            return ranges
    return [min(size, movie.frames - first) for first in range(0, movie.frames, size)]


def config_of(path: Path) -> dict[str, object]:
    raw = record(json.loads(path.read_text(encoding="utf-8")))
    if not set(raw) <= KEYS or not {"version", "input", "output", "shortEdge", "parts"} <= set(raw):
        raise ReplayError(f"A upscale config has {', '.join(sorted(KEYS - OPTIONAL))}")
    if raw["version"] != VERSION:
        raise ReplayError(f"A upscale config is version {VERSION}")
    return raw


def checkout_of() -> Path:
    return Path.cwd().resolve()


def watch_parent(pid: int) -> None:
    """Stop when the app that asked for this upscale is gone.

    A Viewer quit mid-upscale used to leave this process running on its own, with nothing on
    screen and no way to see it (user, 2026-11-23): it now ends itself instead.
    """
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            print(json.dumps({"stopped": "the asking app is gone"}), file=sys.stderr)
            sys.stderr.flush()
            os._exit(3)
        except PermissionError:
            pass
        time.sleep(PARENT_POLL_SECONDS)


def build(config_path: Path, *, order: Sequence[str] | None = None) -> int:
    """Upscale the config's movie and write the receipt ``verify`` reads."""
    config = config_of(config_path)
    parent = config.get("parentPid")
    if isinstance(parent, int) and parent > 1:
        threading.Thread(target=watch_parent, args=(parent,), daemon=True).start()
    movie = probe(Path(str(config["input"])))
    output = Path(str(config["output"]))
    short_edge = number(config.get("shortEdge"), "shortEdge")
    size = target_size(movie, short_edge)
    if min(movie.width, movie.height) > short_edge:
        write_private_text(
            output.with_name(f"{output.name}.upscale.json"),
            json.dumps({"version": VERSION, "input": str(movie.path), "output": str(output),
                        "shortEdge": config["shortEdge"], "inputSize": [movie.width, movie.height],
                        "upscaled": False, "reason": ALREADY_AT_TARGET,
                        "parts": []}) + "\n")  # fmt: skip
        return 0
    folder = output.with_name(f"{output.stem}-upscale")
    folder.mkdir(parents=True, exist_ok=True)
    parts = parts_of(folder, movie.frames, number(config.get("parts"), "parts"),
                     counts(config, movie))  # fmt: skip
    made = run_parts(parts, movie, model=checkout_of() / SR_MODEL, size=size,
                     checkout=checkout_of(),
                     order=list(order if order is not None else default_order(config)))  # fmt: skip
    joined(parts, movie, output, folder=folder)
    receipt = receipt_of(config, movie, output, made, size)
    write_private_text(output.with_name(f"{output.name}.upscale.json"),
                       json.dumps(receipt, indent=1) + "\n")  # fmt: skip
    print(json.dumps(receipt["outputSize"]))
    return 0


def default_order(config: Mapping[str, object]) -> tuple[str, ...]:
    listed = config.get("backends")
    if isinstance(listed, list) and listed and all(isinstance(item, str) for item in listed):
        return remote_orchestra.validated_order([str(item) for item in listed])
    return remote_orchestra.load_order()


def verify(receipt_path: Path) -> int:
    """Whether the receipt proves the write reached the target: 1080p or 720p, every part made."""
    raw = record(json.loads(receipt_path.read_text(encoding="utf-8")))
    problems: list[str] = []
    already = raw.get("reason") == ALREADY_AT_TARGET
    if raw.get("upscaled") is not True and not already:
        problems.append("the movie was not upscaled")
    parts = raw.get("parts")
    if already:
        pass
    elif not isinstance(parts, list) or not parts:
        problems.append("the receipt names no part")
    else:
        for item in parts:
            row = record(item)
            if not isinstance(row.get("backend"), str) or not row["backend"]:
                problems.append(f"part {row.get('index')} names no backend")
    size = raw.get("outputSize")
    short_edge = raw.get("shortEdge")
    if isinstance(size, list) and len(size) == 2 and isinstance(short_edge, int):
        if min(int(size[0]), int(size[1])) != short_edge:
            problems.append(f"the movie is {size}, not its {short_edge} short edge")
    else:
        problems.append("the receipt names no size")
    if raw.get("outputFrames") != raw.get("inputFrames"):
        problems.append("the movie's frames changed")
    print(json.dumps({"verified": not problems, "problems": problems}))
    return 0 if not problems else 1


def status(folder: Path) -> int:
    """What an interrupted upscale left in ``folder``, and whether one is still writing.

    A run that ended without its app leaves a config, a parts folder or a receipt behind and
    nobody notices; this names them and says how long ago the newest one was written, so the
    Viewer's self-check and a person can both see it (user, 2026-11-23).
    """
    leftovers = sorted(
        [*folder.glob("*.upscale-config.json"), *folder.glob("*.upscaled-upscale"),
         *folder.glob("*.upscale.json")])  # fmt: skip
    newest = max((path.stat().st_mtime for path in leftovers), default=0.0)
    idle = time.time() - newest if leftovers else 0.0
    report = {
        "leftovers": [path.name for path in leftovers],
        "idleSeconds": round(idle, 1),
        "stalled": bool(leftovers) and idle > STALL_SECONDS,
    }
    print(json.dumps(report))
    return 1 if report["stalled"] else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.export_upscale")
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", help="upscale a written movie")
    build_command.add_argument("config", type=Path)
    verify_command = commands.add_parser("verify", help="check that an upscale ran")
    verify_command.add_argument("receipt", type=Path)
    status_command = commands.add_parser("status", help="report an interrupted upscale")
    status_command.add_argument("folder", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "build":
        return build(arguments.config)
    if arguments.command == "status":
        return status(arguments.folder)
    return verify(arguments.receipt)


if __name__ == "__main__":
    sys.exit(main())
