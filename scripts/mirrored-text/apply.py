"""Unmirror the game text over a whole video: every detected span in the game-text band, in one
pass over the source that copies the other frames through and re-encodes once.

Usage: apply.py FULL_DIR SOURCE OUTPUT
FULL_DIR holds the 300 s probes seg-<start> (4 fps, f.jsonl/o.jsonl), as made for all-spans.txt.
"""

import json
import subprocess
import sys
from pathlib import Path

import mirror
import mirror2
from mirror2 import CONTEXT, H, W

SEGMENT = 300  # s per probe
PROBE_FPS = 4
FPS = 30
BAND = (0.38, 0.62)  # a game line's top, as a share of the height (every line of the review span)
SEARCHERS = 4  # segments searched at once (each fans out its own OCR processes)
RIGHT = 0.85  # a box reaching past this is the bowl rim's pattern read as お金, not a line
OCR = Path(__file__).parent / "ocr"


def in_band(span):
    x, y, w, _ = span["box"]
    return BAND[0] <= y <= BAND[1] and x + w < RIGHT


def segment_windows(base, source):
    start = int(base.name[4:])
    spans = [s for s in mirror.intervals(base, start, PROBE_FPS) if in_band(s)]
    if not spans:
        return []
    texts = {}
    lines = mirror.frame_lines(source, spans, base / "frames", OCR, texts=texts)
    axis = mirror2.axis_of(lines)
    first, last = round(start * FPS), round((start + SEGMENT) * FPS) - 1
    plan, showings = mirror2.plan_frames(lines, first, last, axis, FPS, texts)
    found = [(a, b, plan, showings, axis) for a, b in mirror2.windows_of(plan)]
    print(f"segment {start}: {len(spans)} spans, {len(found)} windows", flush=True)
    return found


def windows(full, source):
    """(first, last, plan, showings, axis) for each run of frames to repair, in order."""
    from concurrent.futures import ThreadPoolExecutor

    # segments own their frames/ dirs; OCR runs in subprocesses, so threads overlap them
    with ThreadPoolExecutor(SEARCHERS) as pool:
        found = [
            w
            for ws in pool.map(lambda b: segment_windows(b, source), full.glob("seg-*"))
            for w in ws
        ]
    found.sort(key=lambda w: w[0])
    for (_, b, *_), (a, *_) in zip(found, found[1:], strict=False):
        assert a > b, "windows of two segments overlap"
    return found


PIECE = 9000  # frames per resumable piece (an SSD drop loses only the piece in progress)
MAX_WORKERS = 4  # pieces at once at most; how many run is decided by the free memory
FLOOR = 30  # % free memory run-guarded.sh stops everything under
SHED = 35  # % free under which the newest piece is stopped (it is redone later)
PEAK = 12.4 * 2**30  # bytes one worker was measured to reach (11-12, 2 workers); raised as seen
SETTLE = 60  # s after a start before the next: a new worker's memory takes a while to grow
ENCODE = [
    "-c:v",
    "libx264",
    "-preset",
    "medium",
    "-crf",
    "14",
    "-profile:v",
    "high",
    "-pix_fmt",
    "yuv420p",
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
]


def frame_count(source):
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            source,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return int(out.split()[0])  # ffprobe repeats it for the stream group


def pieces(total, todo):
    """[first, end) runs of about PIECE frames, each cut outside every window."""
    inside = {i for a, b, *_ in todo for i in range(a, b + 1)}
    cuts, at = [0], PIECE
    while at < total:
        while at in inside:
            at += 1
        cuts.append(at)
        at += PIECE
    return list(zip(cuts, [*cuts[1:], total], strict=True))


GPU = None  # one lock per pool: concurrent MPS graph builds abort (MPSKernelDAG visible function)


def share_gpu(lock):
    global GPU
    GPU = lock


class Locked:
    """The inpainter, holding GPU only while it runs: the colour fitting around it is CPU work
    that the other workers can do meanwhile."""

    def __init__(self, inner):
        self.inner = inner

    def tile(self, *args, **kwargs):
        with GPU:
            return self.inner.tile(*args, **kwargs)


def render_piece(source, first, end, todo, path):
    from replay import subtitle_sttn

    inpaint = Locked(
        subtitle_sttn.Inpainter(
            mirror2.STTN, checkpoint_sha=mirror2.STTN_SHA[0], architecture_sha=mirror2.STTN_SHA[1]
        )
    )
    part = path.with_suffix(".part.mp4")
    reader = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{first / FPS:.6f}",
            "-i",
            source,
            "-map",
            "0:v:0",
            "-frames:v",
            str(end - first),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-",
        ],
        stdout=subprocess.PIPE,
    )
    writer = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{W}x{H}",
            "-r",
            str(FPS),
            "-i",
            "-",
            *ENCODE,
            str(part),
        ],
        stdin=subprocess.PIPE,
    )
    index, n, fixed = first, 0, {}
    while True:
        raw = reader.stdout.read(W * H * 3)
        if len(raw) < W * H * 3:
            break
        if n < len(todo) and index == todo[n][0]:
            a, b, plan, showings, axis = todo[n]
            lead = min(CONTEXT, a)
            frames = mirror2.decode(source, (a - lead) / FPS, b - a + 1 + lead + CONTEXT)
            repaired, _ = mirror2.repaired_window(frames, plan, showings, a - lead, inpaint, axis)
            fixed = {a + i: repaired[lead + i] for i in range(min(b - a + 1, len(repaired) - lead))}
            n += 1
            print(f"{path.name}: window {n}/{len(todo)} at {a / FPS:.1f} s", flush=True)
        frame = fixed.pop(index, None)
        writer.stdin.write(raw if frame is None else frame.tobytes())
        index += 1
    writer.stdin.close()
    if writer.wait() or reader.wait() or index != end or n != len(todo):
        raise RuntimeError(
            f"{path.name}: frames {first}..{index} of {end}, windows {n}/{len(todo)}"
        )
    part.rename(path)
    print(f"{path.name}: done", flush=True)


def free_percent():
    out = subprocess.run(["memory_pressure"], capture_output=True, text=True, check=True).stdout
    return int(
        next(line for line in out.splitlines() if "free percentage" in line)
        .split(":")[1]
        .strip()
        .rstrip("%")
    )


def run_piece(lock, *args):
    share_gpu(lock)
    render_piece(*args)


def stop(process):
    import psutil

    tree = psutil.Process(process.pid)
    for child in [*tree.children(recursive=True), tree]:
        child.kill()
    process.join()


def schedule(lock, tasks):
    """Run each (args, path) piece in its own process, adding one while the free memory leaves room
    for another worker's peak above FLOOR and stopping the newest under SHED."""
    import multiprocessing
    import time

    import psutil

    context = multiprocessing.get_context("spawn")
    total, peak = psutil.virtual_memory().total, PEAK
    pending, running, started = list(tasks), [], 0.0
    limit = MAX_WORKERS  # lowered to what fitted when a piece had to be stopped: no start/stop loop
    while pending or running:
        for item in list(running):
            process, task, _ = item
            if process.is_alive():
                continue
            running.remove(item)
            limit = MAX_WORKERS  # the piece that needed the room is done; the next may need less
            if process.exitcode:
                for other, *_ in running:
                    stop(other)
                raise RuntimeError(f"{task[1].name}: exit {process.exitcode}")
        for process, *_ in running:
            try:
                tree = psutil.Process(process.pid)
                peak = max(
                    peak, sum(p.memory_info().rss for p in [tree, *tree.children(recursive=True)])
                )
            except psutil.NoSuchProcess:
                pass
        free = free_percent()
        # the newest piece goes, only while this holds GPU: a worker killed holding it would leave
        # every other waiting forever (11-12); if it is busy, this is tried again in 5 s
        if free < SHED and len(running) > 1 and lock.acquire(timeout=1):
            try:
                process, task, _ = running.pop()
                stop(process)
            finally:
                lock.release()
            pending.insert(0, task)
            limit = len(running)
            print(
                f"{task[1].name}: stopped at {free}% free, redone later; at most {limit} now",
                flush=True,
            )
        room = free - FLOOR >= 100 * peak / total
        if (
            pending
            and len(running) < limit
            and (not running or room and time.monotonic() - started >= SETTLE)
        ):
            task = pending.pop(0)
            process = context.Process(target=run_piece, args=(lock, *task[0], task[1]))
            process.start()
            running.append((process, task, time.monotonic()))
            started = time.monotonic()
            print(
                f"{task[1].name}: started, {len(running)} running, {free}% free,"
                f" peak {peak / 2**30:.1f} GB",
                flush=True,
            )
        time.sleep(5)


def main(full, source, output):
    import multiprocessing

    output = Path(output)
    todo = windows(full, source)
    output.with_suffix(".windows.json").write_text(json.dumps([[a, b] for a, b, *_ in todo]))
    runs = pieces(frame_count(source), todo)
    work = output.with_suffix(".pieces")
    work.mkdir(exist_ok=True)
    paths = [work / f"piece-{first:07d}.mp4" for first, _ in runs]
    context = multiprocessing.get_context("spawn")
    schedule(
        context.Lock(),
        [
            ((source, first, end, [w for w in todo if first <= w[0] < end]), path)
            for (first, end), path in zip(runs, paths, strict=True)
            if not path.exists()
        ],
    )
    listing = work / "pieces.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in paths))
    # one mux: the source's audio and metadata, a fresh timecode (its tmcd track cannot be copied)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-i",
            source,
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c",
            "copy",
            "-timecode",
            "00:00:00:00",
            "-map_metadata",
            "1",
            "-movflags",
            "+faststart",
            str(output),
        ],
        check=True,
    )
    print(f"done: {len(paths)} pieces, {len(todo)} windows", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
