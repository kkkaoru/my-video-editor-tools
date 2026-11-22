"""A delivered vertical movie's picture again, upscaled by AI and kept at that resolution.

A landscape recording's vertical delivery is the ``source-vertical`` crop (608x1080) scaled to
the 1080x1920 canvas. This rebuilds the *same* frames from that crop with
``replay.face_columns_sr`` (Real-ESRGAN x4 on the Neural Engine and the GPU), output at the x4
resolution instead of scaled back down, with the delivery's own audio copied, so picture and
sound keep the delivery's clock (user, 2026-11-15).

The delivery's picture is the crop's clips in the recording's ``compose-v1/requests`` at the
delivery's rate. Each clip keeps the crop's height and quadruples its width; the SR job gives
both "sides" the same window, and the canvas is exactly one panel wide, so the column join
blends a window with itself.

    python -m replay.vertical_upscale build CONFIG.json

    {"version": 1, "delivery": DELIVERY.mp4, "crop": CROP.mp4,
     "compose": edits/work/recordings/<rec>/<rec>/compose-v1/requests,
     "output": OUT.mp4, "parts": 9000}

``parts`` is the frames of one SR run (each process pays its program's load); the parts are
joined without re-encoding.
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
from pathlib import Path

from replay import face_columns_remote as remote
from replay import gpu_lease, remote_orchestra
from replay.core import ReplayError
from replay.recordings import record

VERSION = 1
KEYS = frozenset(
    {"version", "delivery", "crop", "compose", "output", "parts", "codec", "remoteCodec",
     "remote", "hostParts"}
)  # fmt: skip
OPTIONAL = frozenset({"remoteCodec", "hostParts"})  # absent: same encoder, one part
RATE = 30  # the deliveries' rate
SCALE = 4  # Real-ESRGAN realesr-animevideov3's factor
PANEL_WIDTH, PANEL_HEIGHT = 608 * SCALE, 1080 * SCALE
CROP_SIZE = (608, 1080)
SR_PYTHON = Path("edits/.venv-face-sr/bin/python")
SR_MODEL = Path("edits/models/realesr-animevideov3/realesr-animevideov3.pth")
BASE_CRF = 10  # the SR's input: only enough to keep the crop's own pixels
PART_CRF = 65  # hevc_videotoolbox's quality on the upscaled frames
LEASE_STEP = "vertical-upscale"
# A claim older than this is a host that died (a reboot, a lost Wi-Fi run): its part is
# offered again instead of never being made.
CLAIM_STALE_SECONDS = 900
# A part's encoder, and the stream a host's part is checked against. HEVC on this Mac's
# VideoToolbox is the fastest here; libx264 is the one encoder this Mac and a Windows host share
# (user, 2026-11-15: my-win's Radeon joins the upscale), so a shared run uses it on both.
CODECS: dict[str, tuple[list[str], dict[str, object]]] = {
    "hevc_videotoolbox": (
        [
            "-c:v",
            "hevc_videotoolbox",
            "-q:v",
            str(PART_CRF),
            "-tag:v",
            "hvc1",
            "-pix_fmt",
            "yuv420p",
        ],
        {"codec_name": "hevc", "pix_fmt": "yuv420p", "r_frame_rate": "30/1"},
    ),
    # The host's own HEVC encoder (a Radeon's AMF): its Main@5.2 parts concatenate with this
    # Mac's VideoToolbox ones (measured 2026-11-15), so an HEVC video can share work too.
    "hevc_amf": (
        [
            "-c:v",
            "hevc_amf",
            "-quality",
            "quality",
            "-rc",
            "cqp",
            "-qp_i",
            "22",
            "-qp_p",
            "24",
            "-pix_fmt",
            "yuv420p",
        ],
        {
            "codec_name": "hevc",
            "profile": "Main",
            "level": 180,
            "pix_fmt": "yuv420p",
            "r_frame_rate": "30/1",
        },
    ),
    "libx264": (
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-level",
            "5.2",
            "-tag:v",
            "avc1",
            "-pix_fmt",
            "yuv420p",
        ],
        {"codec_name": "h264", "pix_fmt": "yuv420p", "r_frame_rate": "30/1"},
    ),
}
DEFAULT_CODEC = "hevc_videotoolbox"
SHARED_CODEC = "libx264"


@dataclass(frozen=True)
class Part:
    """One SR run's frames: its job, its movie and the marker that a host claimed it."""

    index: int
    first: int
    frames: int
    job: Path
    movie: Path
    claim: Path


def parts_of(folder: Path, frames: int, size: int) -> list[Part]:
    return [
        Part(
            index,
            first,
            min(size, frames - first),
            folder / f"part-{index:04}.sr-job.json",
            folder / f"part-{index:04}.mp4",
            folder / f"part-{index:04}.claim",
        )
        for index, first in enumerate(range(0, frames, size))
    ]


def selections(requests: Path, crop: Path) -> list[tuple[float, int]]:
    """The crop the delivery plays, in order: each compose clip's own start, and its length in
    delivery frames. Reads start on the crop's timeline, so no span edge is ever rounded."""
    found: list[tuple[float, int]] = []
    files = sorted(
        path
        for path in requests.glob("g*.json")
        if not path.name.endswith((".response.json", ".aligned.json"))
    )
    if not files:
        raise ReplayError("The compose requests hold no request")
    for path in files:
        walked: list[dict[str, object]] = []
        walk(json.loads(path.read_text(encoding="utf-8")), walked)
        for item in walked:
            selection = record(item["selection"])
            if selection.get("rate") != 1:
                raise ReplayError("A compose clip outside the source's own rate is not rebuilt")
            if Path(str(item["sourcePath"])) != crop:
                raise ReplayError(f"A compose clip comes from {item['sourcePath']}, not the crop")
            start = number_of(selection, "startSeconds")
            seconds = number_of(selection, "durationSeconds")
            if seconds <= 0 or start < 0:
                raise ReplayError("A compose clip starts inside the crop and lasts")
            found.append((round(start, 6), round(seconds * RATE)))
    if not found:
        raise ReplayError("A delivery without frames has no picture to rebuild")
    return found


def number_of(item: Mapping[str, object], key: str) -> float:
    """A compose clip's ``key`` as a number, refusing anything else."""
    value = item.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ReplayError(f"A compose clip's {key} is a number")
    return float(value)


def walk(value: object, out: list[dict[str, object]]) -> None:
    """Every compose clip (``sourcePath`` and its ``selection``) in the document's own order."""
    if isinstance(value, dict):
        row = record(value)
        if "sourcePath" in row and isinstance(row.get("selection"), dict):
            out.append(row)
        for item in row.values():
            walk(item, out)
    elif isinstance(value, list):
        for item in value:
            walk(item, out)


def sr_job(crop: Path, spans: Sequence[tuple[float, int]], output_model: Path) -> dict[str, object]:
    """What ``replay.face_columns_sr`` upscales for one part: the same window on both sides."""
    frames = sum(count for _, count in spans)
    return {
        "source": str(crop),
        "segments": [[seconds, count] for seconds, count in spans],
        "sourceSize": list(CROP_SIZE), "column": CROP_SIZE[0],
        "panel": [PANEL_WIDTH, PANEL_HEIGHT], "canvasWidth": PANEL_WIDTH,
        "model": str(output_model), "windows": {"left": [0] * frames, "right": [0] * frames},
    }  # fmt: skip


def part_command(frames: int, output: Path, codec: str = DEFAULT_CODEC, *,
                 ffmpeg: str = "ffmpeg") -> list[str]:  # fmt: skip
    """One part's upscaled canvas frames (rgb24 on stdin), kept at the upscaled resolution."""
    settings, _ = CODECS[codec]
    return [
        ffmpeg, "-nostdin", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{PANEL_WIDTH}x{PANEL_HEIGHT}", "-r", str(RATE), "-i", "pipe:0",
        "-frames:v", str(frames), *settings, str(output),
    ]  # fmt: skip


def mux_command(listing: Path, delivery: Path, output: Path, *,
                ffmpeg: str = "ffmpeg") -> list[str]:  # fmt: skip
    """The parts joined without re-encoding, with the delivery's own sound."""
    return [
        ffmpeg, "-nostdin", "-v", "error", "-n", "-f", "concat", "-safe", "0",
        "-i", str(listing), "-i", str(delivery), "-map", "0:v", "-map", "1:a",
        "-c", "copy", "-movflags", "+faststart", str(output),
    ]  # fmt: skip


def run(command: Sequence[str]) -> None:
    result = subprocess.run(command, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise ReplayError(f"{Path(command[0]).name} failed ({result.returncode})")


def spans_of(spans: Sequence[tuple[float, int]], part: Part) -> list[tuple[float, int]]:
    """The whole spans a part covers, cut on its own edges."""
    end = part.first + part.frames
    found: list[tuple[float, int]] = []
    at = 0
    for seconds, count in spans:
        low, high = max(at, part.first), min(at + count, end)
        if low < high:
            found.append((round(seconds + (low - at) / RATE, 6), high - low))
        at += count
    return found


def claimed_by_host(part: Part) -> bool:
    """Whether a host holds this part now: its claim is fresh enough to still be alive."""
    try:
        held = part.claim.stat().st_mtime
    except FileNotFoundError:
        return False
    if time.time() - held < CLAIM_STALE_SECONDS:
        return True
    part.claim.unlink(missing_ok=True)
    return False


def next_remote(parts: Sequence[Part], front: int) -> Part | None:
    """The last part nobody has, behind this machine's front (it goes forward)."""
    free = [part for part in parts[front + 1:] if not claimed_by_host(part)
            and not part.movie.exists()]  # fmt: skip
    return free[-1] if free else None


def claimed(parts: Sequence[Part], front: int, lock: threading.Lock) -> Part | None:
    """The next part for the host, its claim written, or None when it has nothing left."""
    with lock:
        part = next_remote(parts, front)
        if part is not None:
            try:
                part.claim.touch(exist_ok=False)
            except FileExistsError:
                return None
        return part


def make_remote(part: Part, host: str, *, crop: Path, spans: Sequence[tuple[float, int]],
                model: Path, codec: str, checkout: Path) -> None:  # fmt: skip
    """One claimed part on ``host``; the claim goes when it is done or fails."""
    download = part.movie.with_name(f"remote-{part.movie.name}")
    try:
        part.job.write_text(json.dumps(sr_job(crop, spans_of(spans, part), model)) + "\n",
                            encoding="utf-8")  # fmt: skip
        download.unlink(missing_ok=True)
        sender = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
                  str(part.job), "--send-windows"]  # fmt: skip
        remote.make(host, name=part.movie.stem, job=part.job, sender=sender,
                    encoder=part_command(part.frames, part.movie, codec), frames=part.frames,
                    size=(PANEL_WIDTH, PANEL_HEIGHT), download=download,
                    stream=CODECS[codec][1])  # fmt: skip
        if part.movie.exists():  # this machine got there first
            download.unlink()
        else:
            download.replace(part.movie)
        remote.log(f"{part.movie.name} made on {host}")
    finally:
        download.unlink(missing_ok=True)  # a refused part
        part.claim.unlink(missing_ok=True)


def remote_parts(parts: Sequence[Part], host: str, *, crop: Path,
                 spans: Sequence[tuple[float, int]], model: Path, codec: str,
                 checkout: Path, front_of: Callable[[], int],
                 workers: int = 1) -> None:  # fmt: skip
    """Parts from the back on ``host`` while this machine goes forward; a failure leaves its
    part here. ``workers`` parts are made at once: the host's cores and its encoder engine
    idle while one part waits for the other."""
    staged = parts[0].movie.with_name("tensors.sr-job.json")
    tensors = parts[0].movie.with_name(remote.TENSORS)
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    lock = threading.Lock()
    try:
        staged.write_text(json.dumps(sr_job(crop, spans_of(spans, parts[0]), model)),
                          encoding="utf-8")  # fmt: skip
        subprocess.run([str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
                        str(staged), "--tensors", str(tensors)], env=environment, check=True,
                       stdin=subprocess.DEVNULL)  # fmt: skip
        remote.push(host, checkout, tensors)
        descriptor = remote.lease(
            host,
            LEASE_STEP,
            step=LEASE_STEP,
            wanted=lambda: next_remote(parts, front_of()) is not None,
        )
        if descriptor is None:
            return

        def drive() -> None:
            while (part := claimed(parts, front_of(), lock)) is not None:
                make_remote(part, host, crop=crop, spans=spans, model=model, codec=codec,
                            checkout=checkout)  # fmt: skip

        try:
            threads = [threading.Thread(target=drive, daemon=True) for _ in range(workers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            gpu_lease.release(descriptor)
    except (ReplayError, subprocess.CalledProcessError, OSError) as error:
        remote.log(f"stopped, the rest is made here: {error}")
    finally:
        staged.unlink(missing_ok=True)
        tensors.unlink(missing_ok=True)


def helper(parts: Sequence[Part], host: str | None, *, crop: Path,
           spans: Sequence[tuple[float, int]], model: Path, codec: str, checkout: Path,
           front_of: Callable[[], int], workers: int = 1) -> threading.Thread | None:  # fmt: skip
    """The host's worker when it answers and there is more than one part to share."""
    if host is None or len(parts) < 2 or not remote.ready(host):
        if host is not None:
            remote.log(f"{host} does not answer or is not set up; every part is made here")
        return None
    thread = threading.Thread(
        target=remote_parts, args=(parts, host), daemon=True,
        kwargs={"crop": crop, "spans": spans, "model": model, "codec": codec,
                "checkout": checkout, "front_of": front_of, "workers": workers})  # fmt: skip
    thread.start()
    return thread


def upscale(config: Path, *, checkout: Path | None = None) -> Path:
    """The whole rebuild: the base, its parts (here and on a host) and their join with the
    delivery's sound."""
    data = record(json.loads(config.read_text(encoding="utf-8")))
    if data.get("version") != VERSION or KEYS - OPTIONAL - set(data) or set(data) - KEYS:
        raise ReplayError(f"A vertical upscale config is version {VERSION} with {sorted(KEYS)}")
    root = (checkout or Path.cwd()).resolve()
    delivery, crop_out = Path(str(data["delivery"])), Path(str(data["output"]))
    crop = Path(str(data["crop"]))
    parts_frames = data["parts"]
    if not isinstance(parts_frames, int) or parts_frames < 1:
        raise ReplayError("parts is a positive whole number of frames")
    for name in ("codec", "remoteCodec"):
        if name in data and data[name] not in CODECS:
            raise ReplayError(f"{name} is one of {', '.join(CODECS)}")
    if not isinstance(data["remote"], bool):
        raise ReplayError("remote is true or false")
    if not (delivery.is_file() and crop.is_file()):
        raise ReplayError("The delivery and its crop movies must exist")
    spans = selections(Path(str(data["compose"])), crop)
    frames = sum(count for _, count in spans)
    # The delivery's own frames are those clips: anything else is another cut than this one.
    delivered = probed(delivery)
    if delivered is not None and delivered[2] != frames:
        raise ReplayError(
            f"The delivery's {delivered[2]} frames are not the compose requests' {frames}"
        )
    folder = crop_out.with_name(f"parts-{crop_out.stem}")
    folder.mkdir(parents=True, exist_ok=True)
    shape = probed(crop)
    if shape is None or shape[:2] != CROP_SIZE:
        raise ReplayError(f"The crop is not {CROP_SIZE[0]}x{CROP_SIZE[1]}")
    codec = str(data["codec"])
    host_codec = str(data.get("remoteCodec", codec))
    host_parts = data.get("hostParts", 1)
    if not isinstance(host_parts, int) or isinstance(host_parts, bool) or host_parts < 1:
        raise ReplayError("hostParts is a positive whole number of parts")
    remote_spec = data["remote"]
    host = (
        remote_orchestra.first_ready_remote(remote_spec if isinstance(remote_spec, str) else None)
        if remote_spec
        else None
    )
    parts = parts_of(folder, frames, parts_frames)
    front = 0
    worker = helper(parts, host, crop=crop, spans=spans, model=root / SR_MODEL,
                    codec=host_codec, checkout=root, front_of=lambda: front,
                    workers=host_parts)  # fmt: skip
    for part in parts:
        front = part.index
        if claimed_by_host(part) or probed(part.movie, frames=part.frames) == (
                PANEL_WIDTH, PANEL_HEIGHT, part.frames):  # fmt: skip
            continue
        wanted = sr_job(crop, spans_of(spans, part), root / SR_MODEL)
        part.job.write_text(json.dumps(wanted) + "\n", encoding="utf-8")
        part.movie.unlink(missing_ok=True)
        upscale_part(part.job, part.movie, part.frames, root, codec)
    if worker is not None:
        worker.join()
    missing = [part.movie.name for part in parts if not part.movie.is_file()]
    if missing:
        raise ReplayError(f"The host left parts unmade: {', '.join(missing)}")
    listing = folder / "parts.txt"
    listing.write_text("".join(f"file '{part.movie.resolve().as_posix()}'\n" for part in parts),
                       encoding="utf-8")  # fmt: skip
    crop_out.parent.mkdir(parents=True, exist_ok=True)
    partial = crop_out.with_name(f"partial-{crop_out.name}")
    partial.unlink(missing_ok=True)
    run(mux_command(listing, delivery, partial))
    partial.replace(crop_out)
    return crop_out


def upscale_part(job: Path, part: Path, frames: int, checkout: Path,
                 codec: str = DEFAULT_CODEC) -> None:  # fmt: skip
    """One part: the upscaler's frames piped into the encoder."""
    upscaler = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr", str(job)]
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    with subprocess.Popen(
        upscaler, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, env=environment
    ) as source:
        encoder = subprocess.run(part_command(frames, part, codec), stdin=source.stdout)
    if source.returncode or encoder.returncode:
        raise ReplayError(f"Upscaling ({source.returncode}) or encoding "
                          f"({encoder.returncode}) failed")  # fmt: skip


def probed(path: Path, frames: int | None = None) -> tuple[int, int, int] | None:
    """``(width, height, frames)`` of a movie, or None when absent or not what was asked."""
    if not path.is_file():
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,nb_frames", "-of", "json", str(path)],
            capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        ).stdout  # fmt: skip
        stream = record(json.loads(out)["streams"][0])
        found = (int(str(stream["width"])), int(str(stream["height"])),
                 int(str(stream["nb_frames"])))  # fmt: skip
    except (subprocess.CalledProcessError, KeyError, IndexError, ValueError):
        return None
    return found if frames is None or found[2] == frames else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.vertical_upscale")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("config", type=Path)
    arguments = parser.parse_args(argv)
    print(upscale(arguments.config))
    return 0


if __name__ == "__main__":
    sys.exit(main())
