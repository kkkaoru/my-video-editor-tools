"""Recording-independent runner for the sampled source-caption cleanup of a whole recording.

One JSON description names the recording's measured inputs (dated source and hash, physical
presentation clock, caption profile observations, native tool, pinned detector, roots and
budgets). Three steps reuse the shared stages: ``configs`` derives one chunk job per clock
chunk, ``run`` executes them with bounded concurrent streams and a free-space guard, and
``assemble`` adapts the validated chunks, prepares the assembly manifest, joins the media with
parallel probes (each chunk's probe already ran when ``run`` accepted it) and writes the pinned
cleanup configuration. Nothing here is specific to a
recording; every outcome stays a candidate (quality and delivery flags are false).
"""

import argparse
import hashlib
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from replay import (
    cleanup_learning,
    failure_notify,
    gpu_lease,
    memory_admission,
    remote_orchestra,
    sttn_remote,
    yolo_boxes,
)
from replay import delivery_source_assembly_parallel as assembly_runner
from replay import face_columns_remote as remote
from replay import recording_priority as priority
from replay import subtitle_cleanup_assembly as preparation
from replay import subtitle_sampled_consumer as consumer
from replay import subtitle_yolo_regions as yolo
from replay.core import ReplayError
from replay.recordings import record
from replay.stages import execution_lock
from replay.subtitle_cleanup_plan import clock_chunks
from replay.workflow_parallel import MEMORY_FREE_MIN, Load, headroom, read_load

KEYS = frozenset(
    {
        "version",
        "recording",
        "source",
        "sourceSHA256",
        "clock",
        "width",
        "height",
        "profileDirectory",
        "native",
        "detectorProgram",
        "detectorProgramSHA256",
        "settings",
        "work",
        "mediaRoot",
        "ffmpeg",
        "ffprobe",
        "chunkFrames",
        "streams",
        "freeFloorGiB",
        "stride",
        "auditStride",
        "workers",
        "repairWorkers",
        "radius",
    }
)
OPTIONAL_KEYS = frozenset({"regionDetector", "auditTile", "sttn", "yoloBoxes"})
# Run-only budgets: they shape the queue, not any chunk's result, so chunk jobs never see them.
RUN_KEYS = frozenset({"maxStreams"})
GIB = 2**30
MAX_STREAMS = 8
CHUNK_JOB = "cleanup-chunk"  # its memory_admission job name, computed on this Mac
# The same chunk computed on a remote host: its buffers live there, so its local footprint is a
# fraction of a local chunk's (0.26 GiB measured 2026-11-23 against the 9.5 GiB reserved above).
OFFLOAD_CHUNK_JOB = "cleanup-chunk-offload"
YOLO_BOXES = "yolo-boxes-v1"
# yolo-track writes this evidence after its boxes are complete (recording_steps.yolo_track).
YOLO_TRACK_OUTPUT = "yolo-track-v2.json"
# A boxes directory publishing nothing new this long is given up: chunks detect for themselves.
BOXES_STALL_SECONDS = 300.0
# The same before the first range: yolo-track may still wait for its GPU lease and memory.
BOXES_START_SECONDS = 3600.0
PROBES = "probes"  # accepted chunks' probes, kept until the assembly copies them
POLL_SECONDS = 15.0
# Polls to wait after a chunk starts before the next admission: a job reaches its STTN buffers
# (its peak) about 25 s in (YOLO ~6 s, repair pass ~19 s, measured 2026-10-20); longer waits
# outlast a whole job and serialise the queue (45 s did on 720x1280 chunks of ~48 s, 2026-10-21).
# The waiter wakes exactly when the settle ends instead of at the next poll (a fixed 15 s poll
# stretched 30 s settles to ~36 s between starts).
SETTLE_SECONDS = 20.0
# A chunk job's peak footprint (measured 9.5-10 GB on 2026-10-20; a 7 GiB gate with 6 leases lost
# throughput on 2026-10-24); a further job is admitted only while free memory covers it.
JOB_PEAK_BYTES = 10 * 1024**3
JOB_PERCENT = math.ceil(
    100 * JOB_PEAK_BYTES / (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
)
# The settle waits for a started chunk to reach its peak; with free memory for two more peaks
# above the floor that wait protects nothing and is skipped (bottleneck survey REPORT7 #4).
SETTLE_FREE_PERCENT = MEMORY_FREE_MIN + 2 * JOB_PERCENT
# Chunks started together run in lockstep, so the GPU idles while all of them decode or audit: on
# the 11/05 run 10-21% of the span after the skip above took over, 10% before it.
STAGGER_SECONDS = 8.0
# Beside the lease directories: chunks waiting for a memory reservation, in lease rank.
MEMORY_QUEUE = "memory-waiting"
LEASE_POLL_SECONDS = 2.0  # an admitted chunk waiting only for a GPU lease (REPORT7 #5)
# A remote host that was unreachable when the run began is probed again this often, so a machine
# back from a reboot takes chunks instead of idling for the rest of the cleanup.
REMOTE_REPROBE_SECONDS = 120.0

Runner = Callable[[Sequence[str], Path], int]
FreeBytes = Callable[[], int]
Measure = Callable[[], Load]


@dataclass(frozen=True, slots=True)
class Recording:
    """Validated description of one recording's cleanup inputs and budgets."""

    root: Path
    data: dict[str, object]

    def text(self, key: str) -> str:
        value = self.data[key]
        if not isinstance(value, str) or not value:
            raise ValueError(f"Expected text for {key}")
        return value

    def number(self, key: str) -> int:
        value = self.data[key]
        if type(value) is not int or value < 1:
            raise ValueError(f"Expected a positive integer for {key}")
        return value

    @property
    def max_streams(self) -> int:
        """Ceiling of concurrent chunks; ``streams`` always run, more only with headroom."""
        return self.number("maxStreams") if "maxStreams" in self.data else self.number("streams")

    @property
    def work(self) -> Path:
        return Path(self.text("work"))

    @property
    def media(self) -> Path:
        return Path(self.text("mediaRoot")) / self.text("recording")


def load(path: Path, *, root: Path) -> Recording:
    """Read a bounded description; absolute paths only, work directory inside the checkout."""
    return validate(record(json.loads(path.read_text(encoding="utf-8"))), root=root)


def validate(data: dict[str, object], *, root: Path) -> Recording:
    if not KEYS <= set(data) <= KEYS | OPTIONAL_KEYS | RUN_KEYS or data["version"] != 1:
        raise ValueError("Unsupported source cleanup description")
    if "regionDetector" in data:
        yolo.settings_from(data["regionDetector"])  # the YOLO search regions / repair masks
    tile = data.get("auditTile", 1)
    if type(tile) is not int or not 1 <= tile <= 4:
        raise ValueError("auditTile must be an integer from 1 to 4")
    result = Recording(root.resolve(), data)
    for key in (
        "source",
        "clock",
        "profileDirectory",
        "native",
        "detectorProgram",
        "settings",
        "work",
    ):
        if not Path(result.text(key)).is_absolute():
            raise ValueError(f"{key} must be an absolute path")
    if "yoloBoxes" in data and not Path(result.text("yoloBoxes")).is_absolute():
        raise ValueError("yoloBoxes must be an absolute path")
    if not result.work.resolve().is_relative_to(result.root / "edits/work"):
        raise ValueError("The work directory must live under the checkout's edits/work")
    if not 1 <= result.number("streams") <= MAX_STREAMS:
        raise ValueError("Invalid stream count")
    if not result.number("streams") <= result.max_streams <= MAX_STREAMS:
        raise ValueError("maxStreams must lie between streams and 8")
    return result


def _write_new(path: Path, value: object) -> None:
    text = json.dumps(value, indent=2, allow_nan=False) + "\n"
    if path.exists():
        if path.read_text(encoding="utf-8") != text:
            raise ValueError(f"{path.name} exists with different content; use a new work directory")
        return
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def configs(recording: Recording) -> int:
    """Write one chunk job description per clock chunk; returns the chunk count."""
    clock = record(json.loads(Path(recording.text("clock")).read_text(encoding="utf-8")))
    chunks = clock_chunks(clock, maximum_frames=recording.number("chunkFrames"))
    destination = recording.work / "configs"
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    for index, chunk in enumerate(chunks):
        name = f"chunk-{index:05d}"
        job = {
            "source": recording.text("source"),
            "sourceSHA256": recording.text("sourceSHA256"),
            "width": recording.number("width"),
            "height": recording.number("height"),
            "clock": {
                "pts": list(chunk.pts),
                "timeBase": str(clock["timeBase"]),
                "lastDuration": chunk.last_duration,
            },
            "native": recording.text("native"),
            "checkoutRoot": str(recording.root),
            "profileDirectory": recording.text("profileDirectory"),
            "detectorProgram": recording.text("detectorProgram"),
            "detectorProgramSHA256": recording.text("detectorProgramSHA256"),
            "output": str(recording.work / "state" / name),
            "mediaOutput": str(recording.media / "sampled" / name),
            "stride": recording.number("stride"),
            "auditStride": recording.number("auditStride"),
            "workers": recording.number("workers"),
            "repairWorkers": recording.number("repairWorkers"),
            "radius": recording.number("radius"),
            "colourKey": True,
            "colourGate": True,
            "ffmpeg": recording.text("ffmpeg"),
        }
        for key in sorted(OPTIONAL_KEYS & set(recording.data)):
            job[key] = recording.data[key]
        _write_new(destination / f"{name}.json", job)
    return len(chunks)


def subprocess_runner(command: Sequence[str], log: Path) -> int:
    with log.open("xb") as stream:
        return subprocess.run(list(command), stdout=stream, stderr=stream, check=False).returncode


def free_bytes() -> int:
    return shutil.disk_usage("/").free


def run(
    recording: Recording,
    *,
    first: int,
    last: int,
    runner: Runner = subprocess_runner,
    free: FreeBytes = free_bytes,
    measure: Measure = read_load,
    poll_seconds: float = POLL_SECONDS,
    settle_seconds: float = SETTLE_SECONDS,
    leases: Path | None = None,
    boxes_stall_seconds: float = BOXES_STALL_SECONDS,
    boxes_start_seconds: float = BOXES_START_SECONDS,
    stagger_seconds: float = STAGGER_SECONDS,
    reservations: Path | None = None,
    pressure: memory_admission.Pressure | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """Run chunk jobs ``first..last``; skip finished, stop below the floor.

    Each started chunk also holds a machine-wide memory reservation of its measured peak
    (``memory_admission``), so chunks of every recording and the pipelines' ML steps together
    stay within physical memory; a measured peak also caps the job's torch MPS allocations.

    The first chunk always runs; every further one waits until free memory covers one more job
    above ``MEMORY_FREE_MIN`` (chunk jobs reach ~10 GB, and two recordings' streams together
    exhausted a 48 GB machine). Up to ``streams`` run on memory alone; up to ``maxStreams`` while
    measured load and free memory leave headroom (16 chunks of 10-07: 278 s at 3, 245 s at 5,
    221 s at 8 streams), so the queue fills an idle machine and backs off while other stages share
    it.
    """
    floor = recording.number("freeFloorGiB") * GIB
    leases = gpu_lease.root() if leases is None else leases
    reservations = memory_admission.root() if reservations is None else reservations
    pressure = memory_admission.pressure if pressure is None else pressure
    total = memory_admission.physical()
    budgets = memory_admission.settings(reservations, total)
    caps = memory_admission.cap_environment(CHUNK_JOB, budgets, total)
    # "replay-<id>-p1" or "youtube-<id>-p1" (a YouTube ID may itself hold hyphens): the
    # pipeline leases under "<id>" or "youtube-<id>".
    replay_id = re.sub(r"-p[0-9]+$", "", recording.text("recording")).removeprefix("replay-")
    base = recording.number("streams")
    admission = threading.Condition()
    active = [0]
    last_start = [-float("inf")]

    def required_free_percent(job: str) -> int:
        """Free memory a chunk on this job needs on this Mac: its own peak above the floor.

        A chunk computed on a remote host keeps only its frame feed here (0.26 GiB measured
        2026-11-23), so charging it a local chunk's 10 GiB peak kept remote slots idle while
        chunks queued behind that free-memory floor.
        """
        peak = JOB_PEAK_BYTES if job == CHUNK_JOB else budgets.peaks[job]
        return MEMORY_FREE_MIN + math.ceil(100 * peak / total)

    def admitted(load: Load, floor_percent: int) -> bool:
        return load.memory_free_percent >= floor_percent and (active[0] < base or headroom(load))

    boxes_directory = Path(recording.text("yoloBoxes")) if "yoloBoxes" in recording.data else None
    stalled = threading.Event()

    def await_boxes(config: Path) -> str | None:
        """Wait (unadmitted, holding nothing) until yolo-track has streamed this chunk's boxes.

        "stored" once they are all there; "fallback" at once when yolo-track has finished
        without them (its evidence file exists but the boxes are not complete: a run before the
        boxes existed), or when an unfinished pass publishes nothing new for
        ``boxes_stall_seconds`` (``boxes_start_seconds`` before its first range); no later chunk
        waits then either, and the chunk job detects its boxes itself, as before. None without a
        boxes directory.
        """
        if boxes_directory is None:
            return None
        pts = record(record(json.loads(config.read_text(encoding="utf-8")))["clock"])["pts"]
        if not isinstance(pts, list) or not pts:
            raise ValueError(f"{config.name} has no clock")
        first, last = int(str(pts[0])), int(str(pts[-1]))
        seen, progressed = -1, clock()
        while True:
            if yolo_boxes.covered(boxes_directory, first, last):
                return "stored"
            if stalled.is_set():
                break
            if yolo_boxes.complete(boxes_directory) or (
                (boxes_directory.parent / YOLO_TRACK_OUTPUT).exists()
            ):
                stalled.set()  # yolo-track has ended: no more boxes will come
                break
            published = (
                len(list(boxes_directory.glob("range-*.json"))) if boxes_directory.is_dir() else 0
            )
            if published != seen:
                seen, progressed = published, clock()
            elif clock() - progressed > (boxes_stall_seconds if published else boxes_start_seconds):
                stalled.set()
                break
            sleep(min(poll_seconds, boxes_stall_seconds))
        return "fallback"

    # Ordered compute backends (Mac, My-Win, Google Colab): ready remote hosts run STTN chunks
    # alongside this Mac, and higher-ranked backends are tried first. A remote host that fails a
    # chunk leaves the offload for a backoff and is probed again between chunks, so a host that
    # comes back (after a reboot, or with its GPU free) still gets work.
    order = remote_orchestra.load_order() if "sttn" in recording.data else (remote_orchestra.LOCAL,)
    remotes = [backend for backend in order if backend != remote_orchestra.LOCAL]
    # A chunk runs on the named remote hosts; this Mac fills a slot only when the operator
    # named it or every named host has failed. A host that is merely busy is waited for, so a
    # run asked to use a GPU host does not quietly fill its remaining slots here (2026-12-06:
    # a Colab-only removal ran 14 chunks on this Mac while Colab sat at capacity).
    named_here = remote_orchestra.LOCAL in order or not remotes
    chunk_pool = tuple(remotes) or (remote_orchestra.LOCAL,)
    offload = [backend for backend in remotes if remote.ready(backend)]
    failed_at: dict[str, float] = {}  # backend -> when its last chunk failed
    failures: dict[str, int] = {}  # backend -> failed chunks in this run, for the backoff
    last_probe: dict[str, float] = {backend: time.monotonic() for backend in remotes}
    offload_lock = threading.Lock()
    # Chunks rotate the backend they try first, so every ready machine works at once instead of
    # the highest-ranked host absorbing the whole pool while the others idle.
    rotation = itertools.count()

    def refresh_offload() -> None:
        """Probe the remotes that are not in use, so a host back from a reboot joins the run."""
        for backend in remotes:
            with offload_lock:
                if backend in offload:
                    continue
                # A host that failed a chunk is retried after a backoff that doubles per failure.
                # Dropping it for the whole run cost its slots on one transient failure (11-23:
                # my-win answered again minutes later while 147 chunks queued on this Mac alone).
                if backend in failed_at:
                    backoff = REMOTE_REPROBE_SECONDS * 2 ** min(failures.get(backend, 1) - 1, 3)
                    if time.monotonic() - failed_at[backend] < backoff:
                        continue
                if time.monotonic() - last_probe.get(backend, 0.0) < REMOTE_REPROBE_SECONDS:
                    continue
                last_probe[backend] = time.monotonic()
            if remote.ready(backend):
                with offload_lock:
                    if backend not in offload:
                        offload.append(backend)
                        failed_at.pop(backend, None)
                        remote.log(f"{backend} answers again; its chunks join this run")

    (recording.work / "logs").mkdir(mode=0o700, parents=True, exist_ok=True)
    stop = threading.Event()

    def reprobe() -> None:
        """Probe the remotes for as long as the stage runs. Probing only at a chunk's start left
        a host dropped for the rest of the run once every thread was parked in admission (11-23:
        my-win was killed, its 4 in-flight chunks failed together, and no chunk start remained to
        notice it answering again, so the run sat on lease: null instead of rejoining)."""
        while not stop.is_set():
            refresh_offload()
            stop.wait(REMOTE_REPROBE_SECONDS)

    threading.Thread(target=reprobe, name="reprobe-remotes", daemon=True).start()
    retrying = threading.Event()  # the once-more pass of the chunks that failed
    # Attempts per finished chunk against the other recordings' typical rate (cleanup_learning).
    limit = cleanup_learning.threshold(
        cleanup_learning.attempts(
            path
            for work in cleanup_learning.recent_works(recording.work)
            for path in work.glob("state/chunk-*/chunk-receipt.json")
        )
    )
    recent: list[int] = []
    alerted: list[str] = []
    history: list[tuple[int, str]] = []  # (attempts, learning version) in finish order
    diverged: list[str] = []
    results: dict[int, dict[str, object]] = {}
    probed: list[Future[None]] = []
    started = time.time()

    def one(index: int) -> None:
        refresh_offload()
        name = f"chunk-{index:05d}"
        config = recording.work / "configs" / f"{name}.json"
        if finished(recording, name):
            results[index] = {"skipped": True}
            return
        if stop.is_set() or free() < floor:
            stop.set()
            results[index] = {"notStarted": True}
            return
        reason = priority.drained(leases.parent, replay_id)
        if reason is not None:
            # Drained at a chunk boundary: running chunks finish, no new one starts.
            results[index] = {"notStarted": True, "drained": reason}
            return
        boxes = await_boxes(config)
        if boxes is not None:
            decisions.write(
                json.dumps({"t": round(time.time(), 1), "chunk": index, "boxes": boxes}) + "\n"
            )
            decisions.flush()
        held: int | None = None
        device: str | None = None  # the remote host whose lease the chunk holds
        waiter = gpu_lease.Waiter(leases, replay_id, step=f"cleanup {name}", job=CHUNK_JOB)
        aways = {
            host: gpu_lease.Waiter(
                remote.leases(host), replay_id, start=waiter.start, step=f"cleanup {name}"
            )
            for host in offload
        }
        memory_queue = gpu_lease.Waiter(
            leases, replay_id, start=waiter.start, step=f"cleanup {name}", queue=MEMORY_QUEUE
        )
        reserved = CHUNK_JOB  # the job the reservation and the peak measurement are recorded under
        reservation = memory_admission.Reservation(
            reservations, reserved, replay_id, budgets.peaks[reserved]
        )
        with admission:
            # Memory admits a job first; then it also needs one of the machine-wide GPU leases.
            # Memory is served in the lease rank too: the job holds a marker in the memory queue
            # while it waits and reserves nothing while an urgent or a higher-ranked recording
            # waits there, so a freed reservation goes to the recording served first, not to
            # whichever process asks again soonest (10-28: 10/22 re-reserved within ~50 ms).
            memory_queue.register()
            try:
                while held is None:
                    elapsed = clock() - last_start[0]
                    remaining = settle_seconds - elapsed
                    load = measure() if active[0] >= 1 else None
                    if load is not None and load.memory_free_percent >= SETTLE_FREE_PERCENT:
                        # Room for two more peaks: no need to wait for this one, only to stagger.
                        remaining = min(remaining, stagger_seconds - elapsed)
                    if remaining > 0:
                        load = None
                    leased = False
                    admitted_here = active[0] < 1
                    # A recording ranked ahead blocks only the lease it waits for: its waiters
                    # hold this Mac's lease, not a remote host's, so a remote chunk still runs
                    # meanwhile (11-23: Eg9's waiters starved R91702 for 16 minutes while 4
                    # my-win slots sat idle and 147 chunks queued).
                    yielding = memory_queue.yields()
                    if active[0] < 1 or load is not None:
                        with offload_lock:
                            ready_backends = (
                                chunk_pool
                                if offload
                                else (
                                    (remote_orchestra.LOCAL,)
                                    if named_here or all(failures.get(b) for b in remotes)
                                    else ()
                                )
                            )
                            if not ready_backends:
                                continue  # no named host is ready yet: wait instead of running here
                        start = next(rotation) % len(ready_backends)
                        # Each candidate is charged only what its own backend costs on this Mac,
                        # in reserved memory and in the free memory it needs to start: a chunk
                        # computed on a remote host keeps only its frame feed here, so charging
                        # it a local peak left remote slots idle (1-2 of 4 ran while 497 chunks
                        # queued). Memory is still taken before a lease and returned at once
                        # without one.
                        for backend in ready_backends[start:] + ready_backends[:start]:
                            if yielding and backend == remote_orchestra.LOCAL:
                                continue
                            reserved = (
                                CHUNK_JOB
                                if backend == remote_orchestra.LOCAL
                                else OFFLOAD_CHUNK_JOB
                            )
                            if load is not None and not admitted(
                                load, required_free_percent(reserved)
                            ):
                                continue
                            admitted_here = True
                            reservation = memory_admission.Reservation(
                                reservations, reserved, replay_id, budgets.peaks[reserved]
                            )
                            if not reservation.try_reserve(budgets, pressure):
                                continue
                            leased = True
                            if backend == remote_orchestra.LOCAL:
                                held = waiter.try_acquire()
                                if held is not None:
                                    device = None
                                    break
                            elif backend in offload:
                                # A host that joined after this chunk started has no waiter yet:
                                # building the waiters once at chunk start left a rejoined host in
                                # the offload list but unable to take any work (11-23).
                                away = aways.get(backend)
                                if away is None:
                                    away = aways[backend] = gpu_lease.Waiter(
                                        remote.leases(backend),
                                        replay_id,
                                        start=waiter.start,
                                        step=f"cleanup {name}",
                                    )
                                remote_orchestra.refresh_host_capacity(backend)
                                held = away.try_acquire()
                                if held is not None:
                                    device = backend
                                    break
                            reservation.release()  # never hold memory while waiting for a lease
                    if not admitted_here and load is not None:
                        # Refused on memory or headroom: leave the queue so that other recordings
                        # use the free leases meanwhile. A settling job keeps its place, since a
                        # lease taken by a lower rank is not returned until that job ends.
                        waiter.close()
                        for away in aways.values():
                            away.close()
                    decisions.write(
                        json.dumps(
                            {"t": round(time.time(), 1), "chunk": index, "active": active[0],
                             "settleLeft": round(max(remaining, 0.0), 1),
                             "memoryFree": None if load is None else load.memory_free_percent,
                             "lease": held}
                        ) + "\n"
                    )  # fmt: skip
                    decisions.flush()
                    if held is None:
                        admission.wait(
                            poll_wait(poll_seconds, leased=leased, settle_left=remaining)
                        )
            finally:
                waiter.close()
                memory_queue.close()
                for away in aways.values():
                    away.close()
            active[0] += 1
            last_start[0] = clock()
        state = recording.work / "state" / name
        # A rerun (of a failed, stopped or set-aside chunk) is harder than a first run: the
        # attempt-rate anomaly counts first runs only.
        rerun = (
            state.exists()
            or (recording.work / "logs" / f"{name}.log").exists()
            or any((recording.work / "logs").glob(f"{name}.interrupted-*.log"))
        )
        if state.exists():
            # A stopped job left no receipt and its attempt cannot resume, or a job's audit
            # failed after every attempt: keep its state as evidence, drop its media and run
            # the chunk again.
            retired = recording.work / "interrupted" / f"{name}-{time.time_ns()}"
            retired.parent.mkdir(mode=0o700, exist_ok=True)
            state.rename(retired)
            shutil.rmtree(recording.media / "sampled" / name, ignore_errors=True)
        log = recording.work / "logs" / f"{name}.log"
        if log.exists():  # an earlier run of this chunk (the retry of a failed one) keeps its log
            log.rename(log.with_name(f"{name}.interrupted-{time.time_ns()}.log"))
        began = time.time()
        job = [sys.executable, "-B", "-m", "replay.subtitle_sampled_job", str(config)]
        variables = caps if device is None else {**caps, sttn_remote.HOST_ENV: device}
        command = (
            ["/usr/bin/env", *(f"{k}={v}" for k, v in variables.items()), *job]
            if variables
            else job
        )
        text = " ".join(job)
        try:
            with memory_admission.measuring(
                reservations, reserved, lambda arguments: arguments == text
            ):
                code = runner(command, recording.work / "logs" / f"{name}.log")
        finally:
            reservation.release()
            gpu_lease.release(held)
            with admission:
                active[0] -= 1
                admission.notify_all()
        if code and device is not None:
            with offload_lock:
                if device in offload:
                    offload.remove(device)
                failed_at[device] = time.monotonic()
                failures[device] = failures.get(device, 0) + 1
            # Said out loud: a host that leaves the run is otherwise invisible in the logs.
            remote.log(f"{device} failed {name} (exit {code}); offload retried after a backoff")
        results[index] = {
            "exit": code,
            **({} if device is None else {"device": device}),
            "startedAt": round(began, 1),
            "wallSeconds": round(time.time() - began, 1),
        }
        receipt_path = recording.work / "state" / name / "chunk-receipt.json"
        tried = cleanup_learning.attempts([receipt_path])
        with admission:
            if not rerun:
                recent.extend(tried)
            history.extend((count, learning_version(receipt_path)) for count in tried)
            if (
                not diverged
                and not cleanup_learning.braked(recording.work)
                and cleanup_learning.diverged(history, limit)
            ):
                diverged.append(name)
                brake = cleanup_learning.brake(
                    recording.work, f"{replay_id}: attempts did not settle across replacements",
                    [str(receipt_path), str(recording.work / "logs" / "admission.jsonl")],
                )  # fmt: skip
                failure_notify.notify(
                    replay_id, f"cleanup {name}", cls="learning-diverged",
                    cause=f"attempts per chunk rose or held above {limit:.2f} over the last "
                    f"{cleanup_learning.DIVERGE_SEGMENTS} store/code/model versions "
                    f"({receipt_path})",
                    action=f"learning braked ({brake}); fix the cause, then remove the brake",
                )  # fmt: skip
            if limit is not None and not alerted and cleanup_learning.anomalous(recent, limit):
                alerted.append(name)
                failure_notify.notify(
                    replay_id, f"cleanup {name}", cls="cleanup-attempts",
                    cause=f"the last {cleanup_learning.WINDOW} chunks averaged more than "
                    f"{limit:.2f} attempts ({state / 'chunk-receipt.json'})",
                    action="the chunks continue; improve the plan for what they escalate on",
                )  # fmt: skip
        if code == 0:
            probed.append(prober.submit(probe_ahead, recording, name))
        elif retrying.is_set():
            # A bulkhead: the other chunks went on, and the failed one already ran twice.
            failure_notify.notify(
                replay_id, f"cleanup {name}", cls="chunk", cause=f"chunk job exited {code}",
                action="the other chunks continue; a rerun redoes only failed chunks",
            )  # fmt: skip

    # One line per admission decision: the evidence for why streams did or did not overlap.
    # Accepted chunks are probed one at a time beside the queue (the assembly's input probes).
    with (
        (recording.work / "logs" / "admission.jsonl").open("a", encoding="utf-8") as decisions,
        ThreadPoolExecutor(max_workers=1) as prober,
        ThreadPoolExecutor(max_workers=recording.max_streams) as pool,
    ):
        list(pool.map(one, range(first, last + 1)))
        # Failed chunks run once more, at once (fixes landed since their start then apply, and
        # a transient fault clears); a second failure stays for a person.
        failed = [index for index, result in sorted(results.items()) if result.get("exit", 0)]
        # A chunk that failed although learned bands seeded its plan is not run again unchanged:
        # it escalates to a person (and the plan's learning) instead.
        learned = [index for index in failed if learned_applied(recording, index)]
        for index in learned:
            failure_notify.notify(
                replay_id, f"cleanup chunk-{index:05d}", cls="cleanup-learned",
                cause="failed with learned repair bands applied "
                f"({recording.work / 'state' / f'chunk-{index:05d}' / 'chunk-receipt.json'})",
                action="not retried; improve the plan or the audit for this case",
            )  # fmt: skip
        retried = [index for index in failed if index not in learned]
        retrying.set()
        list(pool.map(one, retried))
    for future in probed:
        future.result()  # an unexpected probe-ahead error is a bug: surface it
    summary: dict[str, object] = {
        "chunks": [first, last],
        "wallSeconds": round(time.time() - started, 1),
        "results": {str(key): value for key, value in sorted(results.items())},
        "retried": retried,
    }
    # Each run (a retry after failed chunks too) keeps its own summary; earlier ones stay.
    name = f"queue-summary-{first}-{last}"
    attempt = 1
    while (recording.work / f"{name}.json").exists():
        attempt += 1
        name = f"queue-summary-{first}-{last}-attempt-{attempt}"
    _write_new(recording.work / f"{name}.json", summary)
    return summary


def learning_version(path: Path) -> str:
    """The store/code/model version a chunk receipt says its plan used (``unknown`` without)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    learning = data.get("learning") if isinstance(data, dict) else None
    version = learning.get("version") if isinstance(learning, dict) else None
    return version if isinstance(version, str) else "unknown"


def learned_applied(recording: Recording, index: int) -> bool:
    """The chunk's receipt says learned repair bands seeded its plan."""
    path = recording.work / "state" / f"chunk-{index:05d}" / "chunk-receipt.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    count = data.get("learnedBands") if isinstance(data, dict) else None
    return isinstance(count, int) and count > 0


def poll_wait(poll_seconds: float, *, leased: bool, settle_left: float) -> float:
    """How long an unadmitted chunk waits before it asks again.

    Admitted but no lease free: poll leases fast, a slot frees any moment. A settling chunk wakes
    when its settle ends.
    """
    wait = min(poll_seconds, LEASE_POLL_SECONDS) if leased else poll_seconds
    return wait if settle_left <= 0 else min(wait, settle_left)


def finished(recording: Recording, name: str) -> bool:
    """The chunk has a receipt that is not an audit failure (``accepted: null``)."""
    receipt = recording.work / "state" / name / "chunk-receipt.json"
    if not receipt.exists():
        return False
    data = record(json.loads(receipt.read_text(encoding="utf-8")))
    return not ("accepted" in data and data["accepted"] is None)


def accepted_media(recording: Recording, name: str) -> Path | None:
    """The media of a chunk's accepted attempt, or None while it has none."""
    receipt = recording.work / "state" / name / "chunk-receipt.json"
    if not receipt.exists():
        return None
    accepted = record(json.loads(receipt.read_text(encoding="utf-8"))).get("accepted")
    if not isinstance(accepted, str) or not accepted:
        return None  # failed its audit after escalation
    config = recording.work / "configs" / f"{name}.json"
    output = record(json.loads(config.read_text(encoding="utf-8"))).get("mediaOutput")
    if not isinstance(output, str):
        raise ReplayError(f"{config.name} names no media output")
    return Path(output) / accepted / consumer.MEDIA_NAME


def probe_ahead(recording: Recording, name: str) -> None:
    """Probe an accepted chunk for the assembly; a failure only leaves the probe to it."""
    try:
        media = accepted_media(recording, name)
        if media is None or not media.is_file():
            return
        assembly_runner.prefetch(
            media, probes=recording.work / PROBES, ffprobe=Path(recording.text("ffprobe"))
        )
    except (ReplayError, OSError, ValueError) as error:
        print(f"{name}: probe ahead failed, the assembly probes it: {error}", file=sys.stderr)


def _pin(path: Path) -> dict[str, str]:
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def assemble(recording: Recording) -> Path:
    """Adapt validated chunks, join the media, and write the pinned cleanup configuration."""
    output = recording.work / "consumer"
    destination = recording.media / "assembly"
    # Only the published .mov is a result: an interrupted run's staging is derived, so a retry
    # clears it instead of wedging on the exclusive writes below.
    if (destination / "source.mov").exists():
        raise ReplayError("Assembly output is already published")
    shutil.rmtree(output, ignore_errors=True)
    shutil.rmtree(destination, ignore_errors=True)
    plan = consumer.adapt(
        consumer.Adaptation(
            configs=recording.work / "configs",
            states=recording.work / "state",
            settings=Path(recording.text("settings")),
            output=output,
            media_root=Path(recording.text("mediaRoot")),
            chunk_frames=recording.number("chunkFrames"),
            source_clock=Path(recording.text("clock")),
        )
    )
    preparation_directory = output / "assembly-preparation"
    preparation_directory.mkdir(mode=0o700)
    manifest = preparation.prepare(plan, preparation_directory)
    destination = recording.media / "assembly"
    destination.mkdir(mode=0o700, parents=True)
    assembly_runner.assemble_parallel(
        manifest,
        sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
        output=destination / "source.mov",
        evidence=output / "assembly-evidence",
        ffmpeg=Path(recording.text("ffmpeg")),
        ffprobe=Path(recording.text("ffprobe")),
        probes=recording.work / PROBES,
    )
    shutil.rmtree(recording.work / PROBES, ignore_errors=True)  # copied into the evidence
    cleanup = output / "source-cleanup.json"
    _write_new(
        cleanup,
        {
            "assemblyManifest": _pin(manifest),
            "assemblyReceipt": _pin(output / "assembly-evidence/receipt.json"),
            "cleanIndex": _pin(output / "assembly-evidence/single-source-index.json"),
        },
    )
    return cleanup


DEFAULT_KEYS = frozenset(
    {
        "native",
        "detectorProgram",
        "detectorProgramSHA256",
        "ffmpeg",
        "ffprobe",
        "mediaRoot",
        "chunkFrames",
        "streams",
        "freeFloorGiB",
        "stride",
        "auditStride",
        "workers",
        "repairWorkers",
        "radius",
    }
)


def canvas(ffprobe: str, source: Path) -> tuple[int, int]:
    """Decoded canvas of the first video stream."""
    shown = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries"]
        + ["stream=width,height", "-of", "csv=p=0", str(source)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    width, height = shown.split(",")[:2]
    return int(width), int(height)


def describe(bootstrap: Path, defaults: Path, *, root: Path, revision: str = "v1") -> Path:
    """Write a recording description from its bootstrap directory and the machine defaults.

    The bootstrap directory holds ``source.sha256`` ("<sha>  <path>") and
    ``cleanup-bootstrap-v1/{physical-clock.json,profile,settings.json}``; the defaults name the
    shared tools and budgets once for every recording.
    """
    bootstrap = bootstrap.resolve()
    machine = record(json.loads(defaults.read_text(encoding="utf-8")))
    if not DEFAULT_KEYS <= set(machine) <= DEFAULT_KEYS | OPTIONAL_KEYS | RUN_KEYS:
        raise ValueError("Unsupported cleanup defaults")
    digest, _, name = (
        (bootstrap / "source.sha256").read_text(encoding="utf-8").strip().partition("  ")
    )
    source = Path(name)
    if len(digest) != 64 or not source.is_absolute() or not source.is_file():
        raise ValueError("Invalid recorded source hash or missing source media")
    width, height = canvas(str(machine["ffprobe"]), source)
    prepared = bootstrap / "cleanup-bootstrap-v1"
    data: dict[str, object] = {
        **machine,
        "version": 1,
        # The revision keeps each cleanup's chunk and assembly media apart under the media root.
        "recording": f"{bootstrap.name}-{revision}",
        "source": str(source),
        "sourceSHA256": digest,
        "clock": str(prepared / "physical-clock.json"),
        "width": width,
        "height": height,
        "profileDirectory": str(prepared / "profile"),
        "settings": str(prepared / "settings.json"),
        "work": str(root.resolve() / "edits/work" / f"clean-{bootstrap.name}-{revision}"),
    }
    # Only a pipeline with a yolo-track stage produces boxes; naming a directory nobody writes
    # would stall the first chunk for BOXES_START_SECONDS (found 2026-12-05 on an unbound source).
    boxes = bootstrap / YOLO_BOXES
    if boxes.is_dir():
        # Where yolo-track streams the caption boxes its own pass detected (yolo_boxes); with
        # chunk-aligned batches they equal each chunk's own detection (parity 5/5, 2026-10-24).
        data["yoloBoxes"] = str(boxes)
    destination = (
        root.resolve() / "edits/work" / f"clean-{bootstrap.name}-{revision}.description.json"
    )
    validate(data, root=root)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")
    return destination


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("description", type=Path)
    parser.add_argument("step", choices=("describe", "configs", "run", "assemble"))
    parser.add_argument("--first", type=int, default=0)
    parser.add_argument("--last", type=int)
    parser.add_argument("--defaults", type=Path)
    parser.add_argument(
        "--revision", default="v1", help="describe: suffix of the new work directory (v1, v2, ...)"
    )
    args = parser.parse_args(argv)
    if args.step == "describe":
        if args.defaults is None:
            raise ValueError("describe needs --defaults")
        if not args.revision.isalnum():
            raise ValueError("The revision must be alphanumeric")
        print(describe(args.description, args.defaults, root=Path.cwd(), revision=args.revision))
        return 0
    recording = load(args.description, root=Path.cwd())
    if args.step == "configs":
        print(configs(recording))
    elif args.step == "run":
        count = len(list((recording.work / "configs").glob("chunk-*.json")))
        last = count - 1 if args.last is None else args.last
        # One runner per stage: a pipeline killed mid-run left its source_clean_run alive, and it
        # kept running chunks beside the replacement (11-23: two runners on the same chunks).
        with execution_lock(recording.work / "state", "cleanup") as acquired:
            if not acquired:
                raise ReplayError("Another run owns this recording's cleanup")
            summary = run(recording, first=args.first, last=last)
        results = record(summary["results"])
        failed = [k for k, v in results.items() if record(v).get("exit", 0) != 0]
        # A drain, or low memory or disk, leaves chunks unstarted: not a finished run to assemble.
        unstarted = [k for k, v in results.items() if record(v).get("notStarted") is True]
        print(json.dumps({"failed": failed, "notStarted": unstarted,
                          "wallSeconds": summary["wallSeconds"]}))  # fmt: skip
        return 1 if failed or unstarted else 0
    else:
        print(assemble(recording))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
