"""Parts of a face-columns movie made on another machine (user, 2026-11-14: my-win の Radeon で
処理を分担、SSH の宛先は環境変数で管理).

``REPLAY_REMOTE_SSH`` names an ssh host (Windows with OpenSSH's cmd shell) prepared by
``scripts/remote-sr-setup.ps1``: ``%USERPROFILE%\\replay-offload`` holds a portable FFmpeg and
PyTorch on ROCm in ``backends\\rocm\\venv`` (DirectML is never used, user 2026-11-14). Unset, or
a host that does not answer, leaves every part here.

This Mac decodes and crops each frame (``face_columns_sr --send-windows``) and streams the windows
through ssh: x86 FFmpeg converts YUV to RGB differently (0.7 levels darker on average), so the
host never decodes. It upscales them (``--engines rocm``) and encodes the part with the same
encoder arguments; the part comes back by scp and is checked (codec, size, level, time base,
frame count) before the joiner's stream copy may take it.

A host is one GPU shared by every job that offloads to it: ``lease`` holds its only slot in
``edits/work/remote-<host>`` (a ``gpu_lease`` directory beside ``gpu-leases``, so urgent
recordings and ``holders.jsonl`` work as on this Mac) for one part at a time, and gives up once
the caller has nothing left for the host. Each part ends with ``release``: the host keeps no
process and no file of a part that is made, refused or given up.
"""

import base64
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from replay import gpu_lease
from replay.core import ReplayError
from replay.recordings import record

ENV = "REPLAY_REMOTE_SSH"
ROOT = "replay-offload"  # under the remote user's profile; ssh starts there
HOME = rf"%USERPROFILE%\{ROOT}"
LINUX_MARKER = f"{ROOT}/.linux-cuda"
CONNECT = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=20")
_LINUX_HOSTS: dict[str, bool] = {}
READY_SECONDS = 30
RELEASE_SECONDS = 30
CODE = ("__init__.py", "core.py", "recordings.py", "face_columns_sr.py")
TENSORS = "tensors.npz"
# Parts the host makes at once: a second stream added nothing (600 frames in 29.5 s against 300 in
# 14.2 s, 2026-11-14, measured before DirectML was dropped): one stream keeps the GPU busy.
STREAMS = 1
HOST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")  # becomes a folder name
PART_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # becomes a host command
# Ends the part's own processes on the host: a killed ssh leaves its tree running there.
KILL = (
    "$ErrorActionPreference='SilentlyContinue'; Get-CimInstance Win32_Process -Filter "
    "\"Name='python.exe' or Name='ffmpeg.exe'\" | Where-Object {{ $_.CommandLine -like "
    "'*jobs\\{name}.json*' -or $_.CommandLine -like '*parts\\{name}.mp4*' }} | "
    "Stop-Process -Id {{ $_.ProcessId }} -Force"
)
LEASE_SETTINGS = '{"capacity": 1}\n'  # one job at a time: one stream saturates the host's GPU
# The local parts' stream, which the joiner copies (libx264 high, level 4.0 at 1080 x 1920 30 fps).
STREAM = {
    "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p", "sample_aspect_ratio": "1:1",
    "level": 40, "r_frame_rate": "30/1", "time_base": "1/15360",
}  # fmt: skip


def host_from_env() -> str | None:
    return os.environ.get(ENV, "").strip() or None


def leases(host: str) -> Path:
    """The host's lease directory, made with its one-slot settings on first use."""
    if not HOST_NAME.fullmatch(host):
        raise ReplayError(f"{ENV} must be an ssh host alias (letters, digits, - and _)")
    directory = gpu_lease.root().parent / f"remote-{host}"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with (directory / "settings.json").open("x", encoding="utf-8") as settings:
            settings.write(LEASE_SETTINGS)
    except FileExistsError:
        pass  # kept: capacity or priority may have been set by hand
    return directory


def lease(host: str, recording: str, *, step: str, wanted: Callable[[], bool],
          poll_seconds: float = gpu_lease.POLL_SECONDS) -> int | None:  # fmt: skip
    """The host's lease (release it with ``gpu_lease.release``), or None once ``wanted`` says the
    caller has nothing left for the host while it waited."""
    waiter = gpu_lease.Waiter(leases(host), recording, step=step)
    try:
        while (descriptor := waiter.try_acquire()) is None:
            if not wanted():
                return None
            time.sleep(poll_seconds)
    finally:
        waiter.close()
    return descriptor


def is_linux(host: str) -> bool:
    """Whether ``host`` is a prepared Linux CUDA host (such as Colab) rather than Windows ROCm."""
    cached = _LINUX_HOSTS.get(host)
    if cached is not None:
        return cached
    try:
        found = subprocess.run(
            ["ssh", *CONNECT, host, f"test -f {LINUX_MARKER} && echo linux"],
            capture_output=True, text=True, errors="replace", timeout=READY_SECONDS,
            stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return False
    linux = found.returncode == 0 and found.stdout.strip() == "linux"
    _LINUX_HOSTS[host] = linux
    return linux


def ready(host: str) -> bool:
    """Whether ``host`` answers and holds Python + PyTorch + FFmpeg (Linux CUDA or Windows ROCm)."""
    if is_linux(host):
        check_linux = (
            f"test -f {LINUX_MARKER} && command -v python3 >/dev/null"
            " && command -v ffmpeg >/dev/null && echo ready"
        )
        try:
            found = subprocess.run(
                ["ssh", *CONNECT, host, check_linux], capture_output=True, text=True,
                errors="replace", timeout=READY_SECONDS, stdin=subprocess.DEVNULL, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return False
        return found.returncode == 0 and found.stdout.strip() == "ready"
    check = (rf"if exist {ROOT}\backends\rocm\venv\Scripts\python.exe "
             rf"if exist {ROOT}\bin\ffmpeg.exe echo ready")  # fmt: skip
    try:
        found = subprocess.run(
            ["ssh", *CONNECT, host, check], capture_output=True, text=True,
            errors="replace", timeout=READY_SECONDS, stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return False
    return found.returncode == 0 and found.stdout.strip() == "ready"


def copy(sources: Sequence[str], target: str) -> None:
    subprocess.run(["scp", "-q", *CONNECT, *sources, target], check=True,
                   stdin=subprocess.DEVNULL)  # fmt: skip


def push(host: str, checkout: Path, tensors: Path) -> None:
    """This checkout's upscaler and the pinned model's tensors onto the host."""
    if is_linux(host):
        subprocess.run(
            ["ssh", *CONNECT, host, f"mkdir -p {ROOT}/src/replay {ROOT}/jobs {ROOT}/parts"],
            check=True, stdin=subprocess.DEVNULL, timeout=READY_SECONDS,
        )  # fmt: skip
    copy([str(checkout / "src" / "replay" / name) for name in CODE], f"{host}:{ROOT}/src/replay/")
    copy([str(tensors)], f"{host}:{ROOT}/{TENSORS}")


def remote_job(job_text: str) -> str:
    """The part's job for the host: the same windows, the pushed tensors as its model."""
    return json.dumps({**record(json.loads(job_text)), "model": TENSORS}) + "\n"


def command(name: str, encoder: Sequence[str], *, linux: bool = False) -> str:
    """The host's shell line: the windows on stdin upscaled into the encoder."""
    if linux:
        tools = ["ffmpeg", *encoder[1:-1], f"parts/{name}.mp4"]
        return (
            f"cd {ROOT} && rm -f parts/{name}.mp4 && PYTHONPATH=src "
            f"python3 -B -m replay.face_columns_sr jobs/{name}.json --engines rocm --windows-in "
            "| " + " ".join(tools)
        )
    tools = [rf"{HOME}\bin\ffmpeg.exe", *encoder[1:-1], rf"parts\{name}.mp4"]
    return (
        rf"cd /d {HOME} && set PYTHONPATH=src&& set TEMP={HOME}\tmp&& set TMP={HOME}\tmp&& "
        rf"set MIOPEN_USER_DB_PATH={HOME}\backends\rocm\cache\miopen&& "
        rf"set MIOPEN_CUSTOM_CACHE_DIR={HOME}\backends\rocm\cache\miopen&& "
        rf"del /q parts\{name}.mp4 2>nul & backends\rocm\venv\Scripts\python.exe -B -m "
        rf"replay.face_columns_sr jobs\{name}.json --engines rocm --windows-in | " + " ".join(tools)
    )


def release(host: str, name: str) -> None:
    """Ends whatever still works on the part ``name`` on ``host`` and removes its files: a part
    that is made, refused or given up leaves no process (and no part) behind there."""
    if not PART_NAME.fullmatch(name):
        raise ReplayError(f"{name!r} is not a part name")
    if is_linux(host):
        cleanup = (
            f"pkill -f 'jobs/{name}.json' 2>/dev/null; "
            f"rm -f {ROOT}/parts/{name}.mp4 {ROOT}/jobs/{name}.json"
        )
        try:
            subprocess.run(["ssh", *CONNECT, host, cleanup], check=False,
                           stdin=subprocess.DEVNULL, timeout=RELEASE_SECONDS)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as error:
            log(f"{host} did not release {name}: {error}")
        return
    script = KILL.format(name=name).encode("utf-16-le")
    kill = f"powershell -NoProfile -EncodedCommand {base64.b64encode(script).decode()}"
    leftovers = rf"del /q {ROOT}\parts\{name}.mp4 {ROOT}\jobs\{name}.json"
    try:
        subprocess.run(["ssh", *CONNECT, host, f"{kill} & {leftovers}"], check=False,
                       stdin=subprocess.DEVNULL, timeout=RELEASE_SECONDS)  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as error:
        log(f"{host} did not release {name}: {error}")


def verify(path: Path, frames: int, size: tuple[int, int],
           stream_of: Mapping[str, object] | None = None) -> None:  # fmt: skip
    """Refuses a part whose stream the joiner could not copy beside the local ones
    (``stream_of`` names the expected stream when it is not this clip's)."""
    stream_of = dict(STREAM if stream_of is None else stream_of)
    found = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
         "stream=" + ",".join([*stream_of, "width", "height", "nb_read_packets"]),
         "-of", "json",
         str(path)], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    streams = record(json.loads(found.stdout)).get("streams")
    stream = record(streams[0]) if isinstance(streams, list) and streams else {}
    wanted = {**stream_of, "width": size[0], "height": size[1],
              "nb_read_packets": str(frames)}  # fmt: skip
    wrong = {key: stream.get(key) for key, value in wanted.items() if stream.get(key) != value}
    if wrong:
        raise ReplayError(f"The remote part {path.name} differs: {wrong}")


def make(host: str, *, name: str, job: Path, sender: Sequence[str], encoder: Sequence[str],
         frames: int, size: tuple[int, int], download: Path,
         stream: Mapping[str, object] | None = None) -> None:  # fmt: skip
    """One part on the host, checked, at ``download``. ``sender`` writes the part's windows."""
    staged = job.with_name(f"{name}.remote.json")
    staged.write_text(remote_job(job.read_text(encoding="utf-8")), encoding="utf-8")
    try:
        copy([str(staged)], f"{host}:{ROOT}/jobs/{name}.json")
        environment = {**os.environ, "PYTHONPATH": str(Path.cwd().resolve() / "src")}
        linux = is_linux(host)
        with subprocess.Popen(list(sender), stdout=subprocess.PIPE, env=environment,
                              stdin=subprocess.DEVNULL) as windows:  # fmt: skip
            remote = subprocess.run(["ssh", *CONNECT, host, command(name, encoder, linux=linux)],
                                    stdin=windows.stdout, check=False)  # fmt: skip
        if windows.returncode or remote.returncode:
            raise ReplayError(f"Sending ({windows.returncode}) or the host "
                              f"({remote.returncode}) failed for {name}")  # fmt: skip
        copy([f"{host}:{ROOT}/parts/{name}.mp4"], str(download))
    finally:
        staged.unlink(missing_ok=True)
        release(host, name)  # the host keeps no process and no part, made or given up
    verify(download, frames, size, stream)


def log(message: str) -> None:
    print(f"remote: {message}", file=sys.stderr, flush=True)
