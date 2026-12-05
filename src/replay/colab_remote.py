"""Manage a Google Colab GPU runtime as an SSH offload host for STTN and Real-ESRGAN.

``python -m replay.colab_remote prepare [--session replay-gpu] [--gpu L4] [--alias colab-replay]``
``python -m replay.colab_remote status  [--alias colab-replay]``
``python -m replay.colab_remote stop    [--session replay-gpu]``

Uses the installed ``colab`` CLI and its existing OAuth credentials (``~/.config/colab-cli/``),
never reading or printing tokens. Once prepared, ``REPLAY_REMOTE_SSH=colab-replay`` (or
``REPLAY_STTN_REMOTE=colab-replay``) lets ``source_clean_run``, ``sttn_remote`` and
``vertical_upscale`` offload subtitle removal and x4 upscaling to the Colab NVIDIA GPU over SSH.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from replay import face_columns_remote as remote
from replay import sttn_remote
from replay.core import ReplayError

DEFAULT_COLAB = Path.home() / ".local" / "bin" / "colab"
DEFAULT_SESSION = "replay-gpu"
DEFAULT_ALIAS = "colab-replay"
DEFAULT_GPU = "L4"
# The pool this checkout scales, in order: session name and its ssh alias.
POOL = (
    ("replay-gpu", "colab-replay"),
    ("replay-gpu2", "colab-replay2"),
    ("replay-gpu3", "colab-replay3"),
)
CHUNKS_PER_HOST = 12  # a host earns its place at this much remaining work
MAX_COLAB_HOSTS = 2  # this account's working limit (a further assignment is refused)
MINIMUM_HOST_CU = 1.0  # a runtime bills per hour, so below one unit none is worth starting
ALLOWED_GPUS = ("T4", "L4", "G4", "A100", "H100")
SESSION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
# An L4 assignment queues for minutes; a 120 s cap killed a real start (2026-12-05).
SESSION_START_SECONDS = 900.0
STTN_MODEL_DIR = Path("edits/models/sttn-det/e109b9ddc1d0e8f153199dfa05c1d767546906d8")
REMOTE_CODE = (*remote.CODE, "sttn_remote.py")


def colab_binary(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    found = shutil.which("colab")
    if found is not None:
        return Path(found)
    if DEFAULT_COLAB.is_file():
        return DEFAULT_COLAB
    raise ReplayError("colab CLI not found; install google-colab-cli first.")


def validate_name(value: str, label: str) -> str:
    if not SESSION_NAME.fullmatch(value):
        raise ReplayError(f"{label} must be 1-64 letters, digits, - or _.")
    return value


def ssh_block(*, alias: str, session: str, colab: Path) -> str:
    """OpenSSH ProxyCommand block bridging SSH/SCP over Colab's WebSocket tunnel."""
    validate_name(alias, "SSH alias")
    validate_name(session, "Colab session")
    return "\n".join(
        [
            f"# >>> replay-colab-remote {alias} >>>",
            f"Host {alias}",
            "    User root",
            "    StrictHostKeyChecking no",
            "    UserKnownHostsFile /dev/null",
            "    LogLevel ERROR",
            "    ServerAliveInterval 30",
            # The Colab proxy serves one client per runtime: a second `colab ssh` is refused
            # (HTTP 429), which killed every concurrent STTN stream but one (2026-12-06). All
            # sessions share one master connection instead.
            "    ControlMaster auto",
            "    ControlPath ~/.ssh/replay-control-%C",
            "    ControlPersist 60",
            f"    ProxyCommand {colab} ssh --proxy-mode -s {session}",
            f"# <<< replay-colab-remote {alias} <<<",
        ]
    )


def ensure_ssh_config(
    *, alias: str, session: str, colab: Path, config_path: Path | None = None
) -> Path:
    """Idempotently install or update the ``Host <alias>`` block in ``~/.ssh/config``."""
    target = Path.home() / ".ssh" / "config" if config_path is None else config_path
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    block = ssh_block(alias=alias, session=session, colab=colab)
    begin = f"# >>> replay-colab-remote {alias} >>>"
    end = f"# <<< replay-colab-remote {alias} <<<"
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    pattern = re.compile(rf"{re.escape(begin)}.*?{re.escape(end)}\n?", re.DOTALL)
    if pattern.search(existing):
        updated = pattern.sub(block + "\n", existing, count=1)
    else:
        prefix = existing if not existing or existing.endswith("\n") else existing + "\n"
        updated = prefix + block + "\n"
    staged = target.with_name(f".{target.name}.{os.getpid()}")
    staged.write_text(updated, encoding="utf-8")
    staged.chmod(0o600)
    staged.replace(target)
    return target


def sessions(colab: Path) -> dict[str, str]:
    """Each runtime the CLI lists, by name, with its hardware (`L4`, `CPU`, `unknown`)."""
    result = subprocess.run(
        [str(colab), "sessions"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        raise ReplayError(
            f"colab sessions failed: {result.stderr.strip() or result.stdout.strip()}"
        )
    found: dict[str, str] = {}
    for line in result.stdout.splitlines():
        listed = re.match(r"^\[([A-Za-z0-9][A-Za-z0-9_-]*)\](.*)", line)
        if listed is None:
            continue
        hardware = re.search(r"Hardware:\s*(\S+)", listed.group(2))
        found[listed.group(1)] = hardware.group(1) if hardware else "unknown"
    return found


def session_active(colab: Path, session: str) -> bool:
    return session in sessions(colab)


def ensure_session(colab: Path, session: str, *, gpu: str, high_mem: bool = False) -> None:
    validate_name(session, "Colab session")
    if gpu not in ALLOWED_GPUS:
        raise ReplayError(f"Unsupported GPU {gpu!r}; choose from {', '.join(ALLOWED_GPUS)}.")
    listed = sessions(colab)
    if listed.get(session) == "CPU":
        # A runtime created without its accelerator has no CUDA, so every chunk would fail on
        # it: replace it instead of reusing it (found 2026-11-19, `colab hosts: 2 unchanged`).
        stop(session=session, colab_path=colab)
    elif session in listed:
        return
    cmd = [str(colab), "new", "-s", session, "--gpu", gpu]
    if high_mem:
        cmd.append("--high-mem")
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, timeout=SESSION_START_SECONDS)


def prepare(
    *,
    checkout: Path,
    session: str = DEFAULT_SESSION,
    gpu: str = DEFAULT_GPU,
    alias: str = DEFAULT_ALIAS,
    high_mem: bool = False,
    colab_path: Path | None = None,
    ssh_config: Path | None = None,
    sttn_dir: Path | None = None,
) -> None:
    """Create/reuse the Colab GPU session, wire SSH, and stage code + STTN weights."""
    colab = colab_binary(colab_path)
    ensure_session(colab, session, gpu=gpu, high_mem=high_mem)
    ensure_ssh_config(alias=alias, session=session, colab=colab, config_path=ssh_config)
    models = checkout / STTN_MODEL_DIR if sttn_dir is None else sttn_dir
    for name in sttn_remote.FILES:
        if not (models / name).is_file():
            raise ReplayError(f"Missing STTN model file: {models / name}")
    setup = (
        "python3 -c 'import torch; assert torch.cuda.is_available(), \"no CUDA\"' "
        "&& command -v ffmpeg >/dev/null "
        f"&& mkdir -p {remote.ROOT}/src/replay {remote.ROOT}/sttn "
        f"{remote.ROOT}/jobs {remote.ROOT}/parts "
        f"&& touch {remote.LINUX_MARKER}"
    )
    subprocess.run(
        ["ssh", *remote.CONNECT, alias, setup],
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    code_paths = [str(checkout / "src" / "replay" / name) for name in REMOTE_CODE]
    remote.copy(code_paths, f"{alias}:{remote.ROOT}/src/replay/")
    model_paths = [str(models / name) for name in sttn_remote.FILES]
    remote.copy(model_paths, f"{alias}:{remote.ROOT}/sttn/")
    # Clear cached OS detection so ready() checks the newly staged marker.
    remote._LINUX_HOSTS.pop(alias, None)
    if not remote.ready(alias):
        raise ReplayError(f"Colab host {alias} did not pass readiness check after staging.")


def status(*, alias: str = DEFAULT_ALIAS, colab_path: Path | None = None) -> int:
    colab = colab_binary(colab_path)
    subprocess.run([str(colab), "usage"], check=False, stdin=subprocess.DEVNULL, timeout=30)
    subprocess.run([str(colab), "sessions"], check=False, stdin=subprocess.DEVNULL, timeout=30)
    print(f"ssh {alias} ready: {remote.ready(alias)}")
    return 0


def stop(*, session: str = DEFAULT_SESSION, colab_path: Path | None = None) -> int:
    validate_name(session, "Colab session")
    colab = colab_binary(colab_path)
    subprocess.run(
        [str(colab), "stop", "-s", session],
        check=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    return 0


def remaining_chunks(work: Path) -> int:
    """Chunks the checkout's cleanup runs still owe: configured chunks without a receipt."""
    left = 0
    for folder in work.glob("clean-*"):
        configured = len(list((folder / "configs").glob("chunk-*")))
        if configured == 0:
            continue
        done = len(list((folder / "state").glob("chunk-*/chunk-receipt.json")))
        left += max(0, configured - done)
    return left


def wanted_hosts(left: int, *, most: int = MAX_COLAB_HOSTS) -> int:
    """How many Colab runtimes this much remaining work justifies (0..``most``)."""
    if left <= 0:
        return 0
    return max(1, min(most, -(-left // CHUNKS_PER_HOST)))


def active_sessions(colab: Path) -> set[str]:
    """The runtimes that can run a chunk: a CPU-only one has no CUDA and is not one."""
    return {name for name, hardware in sessions(colab).items() if hardware != "CPU"}


def compute_units(colab: Path) -> float:
    """The account's compute-unit balance, read from `colab usage` (never a token)."""
    result = subprocess.run(
        [str(colab), "usage"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        raise ReplayError(f"colab usage failed: {result.stderr.strip() or result.stdout.strip()}")
    found = re.search(r"Current balance:\s*([0-9]+(?:\.[0-9]+)?)", result.stdout)
    if found is None:
        raise ReplayError("colab usage reported no compute-unit balance")
    return float(found.group(1))


def affordable_hosts(balance: float, *, most: int = MAX_COLAB_HOSTS) -> int:
    """How many runtimes this balance pays for: one per unit, none once it is spent."""
    return max(0, min(most, int(balance // MINIMUM_HOST_CU)))


def scale(
    wanted: int,
    *,
    checkout: Path,
    gpu: str = DEFAULT_GPU,
    colab_path: Path | None = None,
    balance: float | None = None,
) -> list[str]:
    """Start or stop the pool's runtimes to ``wanted`` hosts; answers what changed.

    A runtime is billed per hour while it exists, so idle ones are stopped: the work left
    decides how many are worth having. Nothing here touches the checkout's files.
    """
    if not 0 <= wanted <= MAX_COLAB_HOSTS:
        raise ReplayError(f"wanted must be 0..{MAX_COLAB_HOSTS} Colab hosts")
    colab = colab_binary(colab_path)
    if balance is None:
        balance = compute_units(colab)
    # The work left says how many runtimes would help; the compute-unit balance says how many
    # the account can pay for. With no units the pool is empty and nothing new is started.
    wanted = min(wanted, affordable_hosts(balance))
    running = active_sessions(colab)
    changes: list[str] = []
    for index, (session, alias) in enumerate(POOL):
        if index < wanted and session not in running:
            ensure_session(colab, session, gpu=gpu)
            ensure_ssh_config(alias=alias, session=session, colab=colab)
            prepare(checkout=checkout, session=session, gpu=gpu, alias=alias, colab_path=colab)
            changes.append(f"started {session}")
        elif index >= wanted and session in running:
            stop(session=session, colab_path=colab)
            changes.append(f"stopped {session}")
    return changes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--session", default=DEFAULT_SESSION)
    prep.add_argument("--gpu", default=DEFAULT_GPU, choices=ALLOWED_GPUS)
    prep.add_argument("--alias", default=DEFAULT_ALIAS)
    prep.add_argument("--high-mem", action="store_true")
    st = sub.add_parser("status")
    st.add_argument("--alias", default=DEFAULT_ALIAS)
    sp = sub.add_parser("stop")
    sp.add_argument("--session", default=DEFAULT_SESSION)
    sc = sub.add_parser("scale")
    sc.add_argument("--wanted", type=int, help="exact number of runtimes to keep")
    sc.add_argument("--auto", action="store_true", help="size the pool from the work left")
    sc.add_argument("--gpu", default=DEFAULT_GPU, choices=ALLOWED_GPUS)
    args = parser.parse_args(argv)
    checkout = Path.cwd().resolve()
    try:
        if args.command == "prepare":
            prepare(
                checkout=checkout,
                session=args.session,
                gpu=args.gpu,
                alias=args.alias,
                high_mem=args.high_mem,
            )
            print(f"ready: {args.alias} (session={args.session}, gpu={args.gpu})")
            return 0
        if args.command == "status":
            return status(alias=args.alias)
        if args.command == "stop":
            return stop(session=args.session)
        if args.command == "scale":
            left = remaining_chunks(checkout / "edits" / "work")
            wanted = wanted_hosts(left) if args.auto or args.wanted is None else args.wanted
            balance = compute_units(colab_binary())
            wanted = min(wanted, affordable_hosts(balance))
            changes = scale(wanted, checkout=checkout, gpu=args.gpu, balance=balance)
            print(
                f"colab hosts: {wanted} (chunks left {left}, balance {balance:.2f} CU); "
                + (", ".join(changes) if changes else "unchanged")
            )
            return 0
    except (ReplayError, subprocess.SubprocessError, OSError) as error:
        print(f"colab-remote: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
