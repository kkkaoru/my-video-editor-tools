"""Order and discover compute backends across Mac, My-Win, and Google Colab.

``python -m replay.remote_orchestra status``
``python -m replay.remote_orchestra order colab-replay my-win mac``

The priority order lives in ``edits/work/remote-orchestra/settings.json`` (or ``REPLAY_REMOTE_SSH``
as a comma-separated override). ``source_clean_run`` and ``vertical_upscale`` try ready backends in
this order, so all available machines work together while higher-ranked ones are served first.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from replay import face_columns_remote as remote
from replay import gpu_lease
from replay.core import ReplayError, write_private_text
from replay.recordings import record

LOCAL = "mac"
DEFAULT_SETTINGS = Path("edits/work/remote-orchestra/settings.json")
MAX_CAPACITY = 5
# A Colab runtime runs one chunk: its ssh tunnel is exclusive.
# A Colab runtime shares one multiplexed ssh connection (ControlMaster), so it can carry more
# than one chunk; each STTN worker needs about VRAM_PER_WORKER_GIB of the GPU.
# Three, not two: an L4 carrying two chunks measured 69% GPU busy (19/30 samples above 80%) at
# 14.0 GiB of 23.0 GiB used, so a third chunk fits the card and fills the idle third (2026-12-06).
COLAB_CAPACITY = 3
# Per-worker footprint measured on my-win (one STTN process: 1.1 GiB private) plus workspace;
# 70% of a host's free memory may be used, at most MAX_CAPACITY workers per host.
VRAM_PER_WORKER_GIB = 2.5  # my-win; an L4 chunk measured 6.8 GiB, which the cap above covers
RAM_PER_WORKER_GIB = 2.0
HEADROOM_FRACTION = 0.70
CPU_HIGH_WATER = 85.0
PROBE_INTERVAL_SECONDS = 30.0
_LAST_PROBED: dict[str, float] = {}
ALIASES = {
    "mac": LOCAL,
    "local": LOCAL,
    "my-win": "my-win",
    "win": "my-win",
    "google-colab": "colab-replay",
    "colab": "colab-replay",
    "colab-replay": "colab-replay",
    "google-colab-2": "colab-replay2",
    "colab2": "colab-replay2",
    "colab-replay2": "colab-replay2",
}


def settings_path() -> Path:
    return gpu_lease.root().parent / "remote-orchestra" / "settings.json"


def normalize(name: str) -> str:
    key = name.strip()
    mapped = ALIASES.get(key.lower())
    if mapped is not None:
        return mapped
    if not remote.HOST_NAME.fullmatch(key):
        raise ReplayError(f"Invalid backend name: {name!r}")
    return key


def validated_order(items: Sequence[str]) -> tuple[str, ...]:
    if not items:
        raise ReplayError("Backend order must name at least one backend.")
    seen: list[str] = []
    for item in items:
        backend = normalize(item)
        if backend not in seen:
            seen.append(backend)
    if LOCAL not in seen:
        seen.append(LOCAL)
    return tuple(seen)


def load_order(
    *, path: Path | None = None, environ: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """The configured backend priority order; env ``REPLAY_REMOTE_SSH`` overrides the file."""
    env = os.environ if environ is None else environ
    raw_env = env.get(remote.ENV, "").strip()
    if raw_env:
        return validated_order(
            tuple(normalize(part.strip()) for part in raw_env.split(",") if part.strip())
        )
    target = settings_path() if path is None else path
    if not target.is_file():
        return (LOCAL,)
    data = record(json.loads(target.read_text(encoding="utf-8")))
    raw = data.get("order")
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ReplayError(f"Invalid backend order in {target}.")
    return validated_order(tuple(normalize(str(item)) for item in raw))


def save_order(items: Sequence[str], *, path: Path | None = None) -> tuple[str, ...]:
    order = validated_order(items)
    target = settings_path() if path is None else path
    write_private_text(target, json.dumps({"version": 1, "order": list(order)}, indent=2) + "\n")
    return order


def safe_capacity(vram_free_gib: float, ram_free_gib: float, *, cpu_percent: float = 0.0) -> int:
    """OOM- and load-bounded worker count from measured free VRAM, RAM, and CPU load."""
    if ram_free_gib < RAM_PER_WORKER_GIB or vram_free_gib < VRAM_PER_WORKER_GIB:
        return 0
    if cpu_percent >= CPU_HIGH_WATER:
        return 1
    by_vram = int((vram_free_gib * HEADROOM_FRACTION) // VRAM_PER_WORKER_GIB)
    by_ram = int((ram_free_gib * HEADROOM_FRACTION) // RAM_PER_WORKER_GIB)
    return max(1, min(MAX_CAPACITY, by_vram, by_ram))


def set_capacity(host: str, capacity: int) -> Path:
    """Write ``capacity`` into the remote host's live lease settings (read on each acquire)."""
    if not 0 <= capacity <= MAX_CAPACITY:
        raise ReplayError(f"Capacity must be 0..{MAX_CAPACITY}.")
    directory = remote.leases(host)
    target = directory / "settings.json"
    write_private_text(target, json.dumps({"capacity": capacity}) + "\n")
    return target


def refresh_host_capacity(host: str, *, now: float | None = None) -> int | None:
    """Measure a host's free RAM + CPU load (at most once per ``PROBE_INTERVAL_SECONDS``)
    and update its live lease capacity so it stays busy without OOM."""
    current = time.monotonic() if now is None else now
    if current - _LAST_PROBED.get(host, -PROBE_INTERVAL_SECONDS) < PROBE_INTERVAL_SECONDS:
        return None
    _LAST_PROBED[host] = current
    if remote.is_linux(host):
        # A Colab runtime's capacity is a constant: probing over ssh competes with the chunk
        # streams for the same tunnel. Two streams fit an L4's 24 GiB with VRAM_PER_WORKER_GIB
        # each; more Colab throughput still comes from more runtimes (`colab_remote scale`).
        set_capacity(host, COLAB_CAPACITY)
        return COLAB_CAPACITY
    ps = (
        "$o=Get-CimInstance Win32_OperatingSystem;"
        "$c=(Get-CimInstance Win32_Processor|"
        "Measure-Object -Property LoadPercentage -Average).Average;"
        "Write-Output ('{0},{1}' -f [math]::Round($o.FreePhysicalMemory/1MB,2),[math]::Round($c,1))"
    )
    try:
        found = subprocess.run(
            ["ssh", *remote.CONNECT, host, f'powershell -NoProfile -Command "{ps}"'],
            capture_output=True, text=True, errors="replace", timeout=10,
            stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return None
    if found.returncode != 0:
        return None
    parts = found.stdout.strip().splitlines()[-1].split(",") if found.stdout.strip() else []
    if len(parts) != 2:
        return None
    try:
        ram_free_gib, cpu_percent = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    # Assume 16 GiB VRAM baseline on RX 6900 XT unless RAM/CPU forces lower.
    cap = safe_capacity(15.8, ram_free_gib, cpu_percent=cpu_percent)
    set_capacity(host, cap)
    return cap


def ready_backends(order: Sequence[str]) -> list[str]:
    """Every backend in ``order`` that is currently reachable (``mac`` is always ready)."""
    return [item for item in order if item == LOCAL or remote.ready(item)]


def first_ready_remote(
    explicit: str | None = None,
    *,
    path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """The highest-priority ready remote host, or None when none answers."""
    if explicit is not None:
        candidates = [
            normalize(part)
            for part in explicit.split(",")
            if part.strip() and normalize(part) != LOCAL
        ]
    else:
        candidates = [b for b in load_order(path=path, environ=environ) if b != LOCAL]
    for host in candidates:
        if remote.ready(host):
            return host
    return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    ordering = sub.add_parser("order")
    ordering.add_argument("backends", nargs="+", help="e.g. colab-replay my-win mac")
    args = parser.parse_args(argv)
    try:
        if args.command == "order":
            saved = save_order(args.backends)
            print("order:", ", ".join(saved))
            return 0
        order = load_order()
        for backend in order:
            state = (
                "ready (local)"
                if backend == LOCAL
                else ("ready" if remote.ready(backend) else "offline")
            )
            print(f"{backend}: {state}")
        return 0
    except (ReplayError, OSError, ValueError) as error:
        print(f"remote-orchestra: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
