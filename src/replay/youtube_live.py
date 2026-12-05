"""Capture a live YouTube stream in minutes-long chunks, each processed on its own.

``python -m replay.youtube_live register URL [--back-minutes N] [--chunk-minutes N]``
``python -m replay.youtube_live capture JOB``      keeps fetching and cutting chunks
``python -m replay.youtube_live status JOB``
``python -m replay.youtube_live pause|resume|cancel|restart JOB``
``python -m replay.youtube_live clips JOB --from MINUTES --to MINUTES [--name NAME]``

A live stream cannot be partially downloaded (yt-dlp refuses ``--download-sections`` on a live
HLS format, 2026-12-05), so the capture is one yt-dlp run with the live options
(``--live-from-start``, ``--wait-for-video``, ``--hls-use-mpegts``): it writes one growing file
per format, and each completed chunk window is cut from those two files with ``-c copy``. A copy
keeps every chunk at the stream's own quality, so the chunks of one stream play as one video.

A chunk is published as its own recording (``youtube-<id>-c<NNNN>``) with its dated original,
publication evidence and edit configuration, and is queued for the recording pipeline: face
tracking, music separation, speech repair, transcription and encoding therefore run per chunk,
in the queue's own process, so capture never waits on processing.
"""

import argparse
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from replay import edit_completion, recording_queue
from replay.core import ReplayError
from replay.recordings import record

JST = timezone(timedelta(hours=9))
DEFAULT_CHUNK_MINUTES = 10
POLL_SECONDS = 5.0
UPLOAD_SECONDS = 300.0
Runner = Callable[[Sequence[str]], int]
# A chunk is whole when the capture covers its window; a second of slack absorbs fragment edges.
CHUNK_SLACK = 1.0
# The shortest chunk worth publishing: the smallest unit a chunk can be asked for (2026-12-05).
MIN_TAIL = 60.0
# The capture is one yt-dlp run; the spools it grows are read while it writes them.
SPOOL = "spool.%(format_id)s.%(ext)s"
STATUSES = ("running", "paused", "cancelled", "finished")
ACTIONS = {"pause": "paused", "resume": "running", "cancel": "cancelled"}
CHUNK_ID = re.compile(r"youtube-([A-Za-z0-9_-]{11})-c(\d{4})")
LIVE_LINK = re.compile(
    r"https://(?:(?:www\.|m\.)?youtube\.com/(?:watch\?(?:[^#]*&)?v=|live/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})(?:[?&#].*)?"
)
STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"


@dataclass(frozen=True, slots=True)
class Window:
    """One chunk of the stream, in seconds from its start."""

    index: int
    start: float
    end: float


def video_id_of(url: str) -> str:
    found = LIVE_LINK.fullmatch(url)
    if found is None:
        raise ReplayError(f"Not a link to one YouTube video: {url}")
    return found[1]


def chunk_seconds(minutes: int) -> float:
    if not 1 <= minutes <= 120:
        raise ReplayError("A chunk is 1 to 120 minutes")
    return minutes * 60.0


def windows(
    chunk: float, *, origin: float, base_index: int, available: float
) -> tuple[Window, ...]:
    """The whole chunks the capture already holds, from ``origin`` on.

    A window is cut only once the capture covers its end, so a chunk is never published short;
    ``base_index`` is the index of the chunk that starts at ``origin``, so a resumed capture
    keeps the numbering of the chunks it already took.
    """
    found: list[Window] = []
    index = base_index
    while origin + (index - base_index + 1) * chunk <= available + CHUNK_SLACK:
        start = origin + (index - base_index) * chunk
        found.append(Window(index, start, start + chunk))
        index += 1
    return tuple(found)


def tail_window(*, origin: float, base_index: int, available: float) -> Window | None:
    """The last window of a stream that ended, which ``windows`` can never cut whole.

    A finished stream cannot complete its final window, so what the capture already holds is
    cut as a shorter chunk rather than dropped; under a minute it is not worth a recording.
    """
    held = available - origin
    if held < MIN_TAIL:
        return None
    return Window(base_index, origin, origin + held)


def origin_of(available: float, back_seconds: float | None) -> float:
    """Where the first chunk starts: the stream's own start, or the requested minutes back.

    With no request the stream is taken from its oldest available second; a requested offset
    that the capture does not hold yet starts at once and the caller waits for the rest.
    """
    if back_seconds is None:
        return 0.0
    return max(0.0, available - back_seconds)


def transition(status: str, action: str) -> str:
    """The status a control action leaves; a finished capture cannot be resumed."""
    if status not in STATUSES:
        raise ReplayError(f"Unknown capture status {status}")
    if action == "restart":
        return "running"
    if action not in ACTIONS:
        raise ReplayError(f"Unknown capture action {action}")
    if action == "resume" and status == "finished":
        raise ReplayError("A finished capture has nothing left to resume")
    return ACTIONS[action]


def resume_point(
    chunks: Sequence[dict[str, object]], *, origin: float, base_index: int
) -> tuple[float, int]:
    """Where a resumed capture continues: after the latest chunk already taken.

    Everything up to that chunk's end is held, so the new capture starts there instead of
    fetching the stream from its beginning again.
    """
    taken = [record(item) for item in chunks if item.get("state") in {"acquired", "processed"}]
    if not taken:
        return origin, base_index
    last = max(taken, key=lambda item: int(str(item["index"])))
    return float(str(last["end"])), int(str(last["index"])) + 1


def clip_group(
    chunks: Sequence[dict[str, object]], *, start: float, end: float, name: str
) -> dict[str, object]:
    """The ranges a clip group covers, each marked by what the recording holds for it.

    A group may mix processed and acquired-but-unprocessed chunks; a range with no acquired
    chunk at all is refused, because there is no video to cut from.
    """
    if end <= start:
        raise ReplayError("A clip group ends after it starts")
    ranges: list[dict[str, object]] = []
    for item in sorted(chunks, key=lambda row: float(str(row.get("start", 0.0)))):
        low, high = float(str(item["start"])), float(str(item["end"]))
        if high <= start or low >= end:
            continue
        state = str(item.get("state"))
        if state not in {"acquired", "processed"}:
            continue
        ranges.append(
            {
                "chunk": int(str(item["index"])),
                "chunkStart": low,
                "chunkEnd": high,
                "start": max(low, start),
                "end": min(high, end),
                "state": state,
                "original": item.get("original"),
            }
        )
    if not ranges:
        raise ReplayError("No acquired chunk covers that range; capture it first")
    return {"version": 1, "name": name, "start": start, "end": end, "ranges": ranges}


def original_of(root: Path, recording: str) -> Path:
    """The chunk recording's own dated original, wherever its directory sits under ``root``."""
    found = sorted(root.glob(f"*_JST_{recording}/*_JST_{recording}.mp4"))
    if len(found) != 1:
        raise ReplayError(f"{recording}: its original is not under {root}")
    return found[0]


def render_group(
    ffmpeg: Path, group: dict[str, object], *, root: Path, out: Path, work: Path
) -> Path:
    """Cut each range out of its chunk's original and join them into one clip.

    The chunks are copies of one stream, so a copy-cut and a concat keep the stream's own quality.
    """
    found = group.get("ranges")
    ranges = [record(item) for item in found] if isinstance(found, list) else []
    if not ranges:
        raise ReplayError("The clip group covers no acquired chunk")
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    parts: list[Path] = []
    for number, item in enumerate(ranges):
        recording = str(item.get("original") or "")
        source = original_of(root, recording)
        start = float(str(item["start"])) - float(str(item["chunkStart"]))
        length = float(str(item["end"])) - float(str(item["start"]))
        part = work / f"part-{number:03d}.mp4"
        done = subprocess.run(
            [
                str(ffmpeg), "-v", "error", "-y",
                "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(source),
                "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", str(part),
            ],
            capture_output=True, text=True,
        )  # fmt: skip
        if done.returncode != 0:
            raise ReplayError(f"Cutting {recording} failed: {done.stderr.strip()[-400:]}")
        parts.append(part)
    listing = work / "parts.txt"
    listing.write_text("".join(f"file '{part.name}'\n" for part in parts), encoding="utf-8")
    done = subprocess.run(
        [
            str(ffmpeg), "-v", "error", "-y", "-f", "concat", "-safe", "0",
            "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out),
        ],
        capture_output=True, text=True, cwd=work,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReplayError(f"Joining the clip failed: {done.stderr.strip()[-400:]}")
    for part in parts:
        part.unlink(missing_ok=True)
    listing.unlink(missing_ok=True)
    return out


def _run(argv: Sequence[str]) -> int:
    """A command's exit code; the upload path reports a failed put without its output."""
    return subprocess.run([str(arg) for arg in argv], capture_output=True, text=True).returncode


def upload_chunks(
    state_path: Path, *, bucket: str, root: Path, runner: Runner | None = None
) -> list[str]:
    """Put each acquired chunk's original in the bucket once, in the order they were cut."""
    put = runner or _run
    state = load(state_path)
    uploaded: list[str] = []
    for item in chunks_of(state):
        chunk = record(item)
        if chunk.get("uploaded") is True or chunk.get("state") != "acquired":
            continue
        recording = str(chunk.get("original") or "")
        key = f"live/{state.get('videoId')}/{recording}.mp4"
        argv = [
            "cf", "r2", "objects", "put", key, "--bucket-name", bucket,
            "--file", str(original_of(root, recording)), "--content-type", "video/mp4",
        ]  # fmt: skip
        if put(argv) != 0:
            raise ReplayError(f"Upload failed for {key}; earlier chunks were already uploaded")
        chunk["uploaded"] = True
        save(state_path, state)
        uploaded.append(key)
    return uploaded


def load(path: Path) -> dict[str, object]:
    return record(json.loads(path.read_text(encoding="utf-8")))


def chunks_of(state: dict[str, object]) -> list[object]:
    """The state's chunk rows; a state without them is a capture that has cut nothing yet."""
    found = state.get("chunks")
    return list(found) if isinstance(found, list) else []


def save(path: Path, state: dict[str, object]) -> None:
    """Write the capture's state atomically: a reader never sees half a chunk list."""
    state["updatedAt"] = int(time.time())
    staged = path.with_name(f".{path.name}.{os.getpid()}")
    staged.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(staged, path)


def register(
    url: str,
    *,
    work: Path,
    queue: Path,
    root: Path | None = None,
    back_minutes: int | None = None,
    chunk_minutes: int = DEFAULT_CHUNK_MINUTES,
) -> Path:
    """Start a capture's record; a second registration of the same stream is refused."""
    video_id = video_id_of(url)
    directory = work / video_id
    state_path = directory / "live.json"
    if state_path.exists():
        raise ReplayError(f"{video_id} is already registered at {state_path}")
    chunk = chunk_seconds(chunk_minutes)
    if back_minutes is not None and not 0 <= back_minutes <= 24 * 60:
        raise ReplayError("The back offset is 0 to 1440 minutes")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    queue.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not queue.exists():
        # The capture's own queue: its chunks are processed beside the capture, not after it.
        queue.write_text(
            json.dumps({"version": 1, "slots": 3, "paused": False, "recordings": []}) + "\n",
            encoding="utf-8",
        )
    save(
        state_path,
        {
            "version": 1,
            "videoId": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "chunkSeconds": chunk,
            "backSeconds": None if back_minutes is None else back_minutes * 60.0,
            "root": str(root) if root is not None else None,
            "queue": str(queue),
            "status": "running",
            "origin": None,
            "chunks": [],
            "createdAt": int(time.time()),
        },
    )
    return state_path


def manifest(ytdlp: Path, url: str, *, wait_seconds: int = 60) -> dict[str, object]:
    """The live stream's own metadata, read with the live options the capture uses."""
    done = subprocess.run(
        [
            str(ytdlp), "-J", "--no-warnings", "--live-from-start",
            "--wait-for-video", str(wait_seconds), url,
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return record(json.loads(done.stdout))


# The merge picks its container from the selected streams: mp4 for an mp4/m4a pair, mkv when
# either stream is webm (2026-12-05).
SPOOL_MEDIA_SUFFIXES = frozenset({".mp4", ".mkv", ".webm", ".m4a", ".opus"})


def spools(directory: Path) -> dict[str, Path]:
    """The growing capture files, keyed by their stream name (``f299`` video, ``f140`` audio).

    yt-dlp writes ``spool.<format id>.<stream>.<ext>``: one growing file per selected stream of the
    live format (``bv*+ba`` gives two).
    """
    found: dict[str, Path] = {}
    for path in directory.glob("spool.*"):
        parts = path.name.split(".")
        if len(parts) >= 4 and parts[0] == "spool" and path.suffix in SPOOL_MEDIA_SUFFIXES:
            found[parts[-2]] = path
    return found


def merged_spool(directory: Path) -> Path | None:
    """The one file yt-dlp leaves when it merges the capture's streams as the stream ends."""
    for path in directory.glob("spool.*"):
        if len(path.name.split(".")) == 3 and path.suffix in SPOOL_MEDIA_SUFFIXES:
            return path
    return None


def roles(ffprobe: Path, found: dict[str, Path]) -> tuple[str, str] | None:
    """Which growing file holds the picture and which the sound; None until both can be read.

    The stream names carry no reliable meaning, so the first stream of each file is asked for its
    codec type once; the answer holds for the whole capture.
    """
    video: list[str] = []
    audio: list[str] = []
    for name, path in found.items():
        done = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "0",
             "-show_entries", "stream=codec_type", "-of", "json", str(path)],
            capture_output=True, text=True,
        )  # fmt: skip
        if done.returncode != 0:
            return None
        streams = record(json.loads(done.stdout)).get("streams")
        first = (
            record(streams[0]).get("codec_type") if isinstance(streams, list) and streams else None
        )
        (video if first == "video" else audio).append(name)
    if not video or not audio:
        return None
    return video[0], audio[0]


def duration(ffprobe: Path, media: Path) -> float:
    """Seconds the file holds now; a growing capture is unreadable between fragments."""
    done = subprocess.run(
        [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(media)],
        capture_output=True, text=True,
    )  # fmt: skip
    if done.returncode != 0:
        return 0.0
    text = record(json.loads(done.stdout)["format"]).get("duration")
    return float(str(text)) if text not in (None, "N/A") else 0.0


def available_seconds(*spans: float) -> float:
    """How much of the stream the spools hold: a growing container reports no duration between
    fragments, and the other spool still knows how far the capture has got (2026-12-05).
    """
    known = [span for span in spans if span > 0]
    return min(known) if known else 0.0


def cut(
    ffmpeg: Path, ffprobe: Path, *, video: Path, audio: Path, window: Window, out: Path
) -> None:
    """Cut one chunk from both growing files into a file the Viewer and QuickTime can play.

    A live stream often offers only VP9, which AVFoundation cannot open and the pipeline's
    copy-decode refuses, so that picture is re-encoded to H.264; an H.264 source is copied
    frame for frame (2026-12-05).
    """
    length = window.end - window.start
    probed = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, start_new_session=True,
    )  # fmt: skip
    picture = (["-c:v", "copy"] if probed.stdout.strip() == "h264" else
               ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-profile:v", "high"])  # fmt: skip
    # A copy comes first: seeking far into a spool that is still being written hands a
    # re-encode broken frames, while the finished cut file re-encodes cleanly.
    copied = out if picture == ["-c:v", "copy"] else out.with_name(f".{out.name}.cut.mp4")
    done = subprocess.run(
        [
            str(ffmpeg), "-v", "error", "-y",
            "-ss", f"{window.start:.3f}", "-t", f"{length:.3f}", "-i", str(video),
            "-ss", f"{window.start:.3f}", "-t", f"{length:.3f}", "-i", str(audio),
            "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
            "-movflags", "+faststart", str(copied),
        ],
        capture_output=True, text=True,
        # A detached capture has no terminal: sharing its session made the cut stop on a
        # terminal write (T state, 2026-12-05) and no chunk ever closed.
        start_new_session=True,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReplayError(f"Cutting chunk {window.index} failed: {done.stderr.strip()[-400:]}")
    if copied == out:
        return
    # The re-encode writes into a name the MP4 muxer recognises: a `.h264` suffix would pick
    # the raw elementary-stream muxer and leave a file no player opens (2026-12-05).
    recoded = out.with_name(f".{out.stem}.recode.mp4")
    done = subprocess.run(
        [
            str(ffmpeg), "-v", "error", "-y", "-i", str(copied),
            *picture, "-c:a", "copy", "-movflags", "+faststart", str(recoded),
        ],
        capture_output=True, text=True, start_new_session=True,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReplayError(f"Re-encoding chunk {window.index} failed: {done.stderr.strip()[-400:]}")
    os.replace(recoded, out)
    copied.unlink()


def stamp_of(metadata: dict[str, object], start: float) -> str:
    """The chunk's JST start, from the stream's own release time and its offset."""
    released = metadata.get("release_timestamp") or metadata.get("timestamp")
    if isinstance(released, bool) or not isinstance(released, (int, float)):
        raise ReplayError("The live stream reports no release time")
    return datetime.fromtimestamp(float(released) + start, JST).strftime(STAMP_FORMAT)


def publish(
    state: dict[str, object],
    window: Window,
    media: Path,
    *,
    metadata: dict[str, object],
    root: Path,
    queue: Path,
    checkout: Path,
) -> str:
    """Make the chunk a recording of its own: its dated original, evidence and edit config."""
    video_id = str(state["videoId"])
    recording = f"youtube-{video_id}-c{window.index:04d}"
    stamp = stamp_of(metadata, window.start)
    directory = root / f"{stamp}_JST_{recording}"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    original = directory / f"{stamp}_JST_{recording}.mp4"
    if original.exists():
        # A restarted capture cuts the same window again; its recording is already published.
        media.unlink()
    else:
        try:
            os.replace(media, original)
        except OSError as error:
            # The work directory and the originals may sit on different volumes: a copy is the
            # only way across, and the name still appears only when the copy has finished.
            if error.errno != errno.EXDEV:
                raise
            staged = original.with_name(f".{original.name}.{os.getpid()}")
            shutil.copyfile(media, staged)
            os.replace(staged, original)
            media.unlink()
    publication = directory / "publication.json"
    publication.write_text(
        json.dumps(
            {
                "id": video_id,
                "release_timestamp": int(
                    datetime.strptime(stamp, STAMP_FORMAT).replace(tzinfo=JST).timestamp()
                ),
                "is_live": False,
                "live_status": "was_live",
                "chunk": {"index": window.index, "start": window.start, "end": window.end},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    channel = directory / "channel.json"
    channel.write_text(
        json.dumps({"channel": str(metadata.get("channel") or metadata.get("uploader") or "")})
        + "\n",
        encoding="utf-8",
    )
    edit_root = checkout / "edits" / recording
    edit_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A chunk is a stretch of the stream's own clock, so a clip group can mix it with the chunks
    # still unprocessed only when the delivery keeps every source frame: the quiet analysis
    # still measures, but its cuts are not applied (2026-12-05).
    settings = edit_root / "video-config.json"
    if not settings.is_file():
        settings.write_text(
            json.dumps({"version": 1, "cut": {"nonSpeech": False}}) + "\n", encoding="utf-8"
        )
    # A restarted capture cuts the same window again; its recording is already bound.
    if not (edit_root / "edit-config.json").is_file():
        edit_completion.create_youtube_config(
            edit_root,
            source=original,
            publication=publication,
            engine=checkout / "src/replay",
            executor_scope=checkout,
        )
    recording_queue.add(queue, recording)
    return recording


def capture(
    state_path: Path,
    *,
    ytdlp: Path,
    ffmpeg: Path,
    ffprobe: Path,
    root: Path,
    queue: Path,
    checkout: Path,
    sleep: Callable[[float], None] = time.sleep,
    probe: Callable[[Path, str], dict[str, object]] = lambda path, url: manifest(path, url),
) -> str:
    """Keep fetching and cutting chunks until the stream ends or the capture is stopped.

    yt-dlp cannot seek inside a live stream, so the capture always reads from the stream's own
    start and only the cutting skips what an earlier run already took: a resumed capture
    re-reads, and never re-publishes, the chunks it holds.
    """
    state = load(state_path)
    if state["status"] != "running":
        return str(state["status"])
    directory = state_path.parent
    # The queue a capture publishes to is the one its own registration recorded, so a capture
    # started without --queue still feeds the runner watching that queue.
    if isinstance(state.get("queue"), str):
        queue = Path(str(state["queue"]))
    url = str(state["url"])
    chunk = float(str(state["chunkSeconds"]))
    back = None if state.get("backSeconds") is None else float(str(state["backSeconds"]))
    metadata = probe(ytdlp, url)
    origin = None if state.get("origin") is None else float(str(state["origin"]))
    base = int(str(state.get("baseIndex") or 0))
    if origin is not None:
        origin, base = resume_point(
            [record(item) for item in chunks_of(state)], origin=origin, base_index=base
        )
        state["origin"], state["baseIndex"] = origin, base
        save(state_path, state)
    child = subprocess.Popen(
        [
            str(ytdlp), "--no-warnings", "--hls-use-mpegts", "--no-part",
            "--wait-for-video", "60", "--live-from-start",
            # H.264/AAC first: a chunk is played in QuickTime and the Viewer, cut into clips and
            # copy-decoded by the pipeline, and none of those read VP9 in MP4 (2026-12-05).
            "-f", "bv*[vcodec^=avc1]+ba[acodec^=mp4a]/b[ext=mp4]/bv*+ba/b",
            "-o", str(directory / SPOOL), url,
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip
    picked: tuple[str, str] | None = None

    def take(window: Window, video: Path, audio: Path) -> None:
        nonlocal state
        media = directory / f"chunk-{window.index:04d}.mp4"
        cut(ffmpeg, ffprobe, video=video, audio=audio, window=window, out=media)
        recording = publish(
            state, window, media, metadata=metadata, root=root, queue=queue, checkout=checkout
        )
        print(f"{recording}: {window.start:.0f}s-{window.end:.0f}s queued", flush=True)
        state = load(state_path)
        state["chunks"] = [
            *[record(item) for item in chunks_of(state)],
            {
                "index": window.index,
                "start": window.start,
                "end": window.end,
                "state": "acquired",
                "original": recording,
            },
        ]
        state["baseIndex"] = window.index + 1
        state["origin"] = window.end
        save(state_path, state)

    try:
        while child.poll() is None:
            state = load(state_path)
            if state["status"] != "running":
                break
            found = spools(directory)
            if len(found) < 2:
                sleep(POLL_SECONDS)
                continue
            if picked is None or not set(picked) <= set(found):
                picked = roles(ffprobe, found)
                if picked is None:
                    sleep(POLL_SECONDS)
                    continue
            video, audio = picked
            available = available_seconds(
                duration(ffprobe, found[video]), duration(ffprobe, found[audio])
            )
            if state.get("origin") is None:
                # A requested offset waits until the capture holds it plus one whole chunk.
                if back is not None and available < back + chunk:
                    sleep(POLL_SECONDS)
                    continue
                state["origin"] = origin_of(available, back)
                state["baseIndex"] = 0
                save(state_path, state)
                state = load(state_path)
            for window in windows(
                chunk,
                origin=float(str(state["origin"])),
                base_index=int(str(state["baseIndex"])),
                available=available,
            ):
                take(window, found[video], found[audio])
            sleep(POLL_SECONDS)
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                child.kill()
    state = load(state_path)
    if state["status"] == "running":
        # The stream ended: yt-dlp has merged the capture's streams into one file, and its last
        # window can never complete, so what it holds is cut rather than dropped (2026-12-05).
        merged = merged_spool(directory)
        found = spools(directory)
        names = roles(ffprobe, found) if len(found) >= 2 else None
        pair: tuple[Path, Path] | None = None
        if merged is not None:
            pair = (merged, merged)
        elif names is not None:
            pair = (found[names[0]], found[names[1]])
        if pair is not None and state.get("origin") is not None:
            available = available_seconds(duration(ffprobe, pair[0]), duration(ffprobe, pair[1]))
            for window in windows(
                chunk,
                origin=float(str(state["origin"])),
                base_index=int(str(state["baseIndex"])),
                available=available,
            ):
                take(window, *pair)
            tail = tail_window(
                origin=float(str(state["origin"])),
                base_index=int(str(state["baseIndex"])),
                available=available,
            )
            if tail is not None:
                take(tail, *pair)
        state = load(state_path)
        state["status"] = "finished"
    save(state_path, state)
    return str(state["status"])


def control(state_path: Path, action: str, *, queue: Path | None = None) -> str:
    """Pause, resume, cancel or restart a capture and the processing of its chunks.

    The state file switches the capture; the queue's paused order holds the chunks already
    published, so one action covers both halves of the same stream.
    """
    state = load(state_path)
    status = transition(str(state["status"]), action)
    state["status"] = status
    if action == "restart":
        state["origin"] = None
        # Continue after the latest interval already taken; re-acquiring a held one would
        # publish the same window twice under a new stamp.
        state["chunks"] = [
            record(item)
            for item in chunks_of(state)
            if record(item).get("state") in {"acquired", "processed"}
        ]
    save(state_path, state)
    if queue is not None and state.get("videoId"):
        recording_queue.set_stream_paused(
            queue, f"youtube-{state['videoId']}", action in {"pause", "cancel"}
        )
    return status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=Path("edits/work/youtube-live"))
    parser.add_argument("--root", type=Path, default=Path("youtube-originals"))
    parser.add_argument(
        "--queue", type=Path, default=Path("edits/work/recording-pipeline/queue.json")
    )
    parser.add_argument("--ytdlp", type=Path, default=Path(".venv/bin/yt-dlp"))
    parser.add_argument("--ffmpeg", type=Path, default=Path("ffmpeg"))
    parser.add_argument("--ffprobe", type=Path, default=Path("ffprobe"))
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("register")
    start.add_argument("url")
    start.add_argument("--back-minutes", type=int)
    start.add_argument("--chunk-minutes", type=int, default=DEFAULT_CHUNK_MINUTES)
    for name in ("capture", "status", "pause", "resume", "cancel", "restart"):
        commands.add_parser(name).add_argument("job", type=Path)
    clips = commands.add_parser("clips")
    clips.add_argument("job", type=Path)
    clips.add_argument("--from", dest="start", type=int, required=True)
    clips.add_argument("--to", dest="end", type=int, required=True)
    clips.add_argument("--name", default="clips")
    clips.add_argument("--render", action="store_true")
    upload = commands.add_parser("upload")
    upload.add_argument("job", type=Path)
    upload.add_argument("--bucket", required=True)
    upload.add_argument("--watch", action="store_true")
    args = parser.parse_args(argv)
    checkout = Path.cwd().resolve()
    try:
        if args.command == "register":
            print(
                register(
                    args.url,
                    work=args.work,
                    queue=args.queue,
                    root=args.root,
                    back_minutes=args.back_minutes,
                    chunk_minutes=args.chunk_minutes,
                )
            )
        elif args.command == "capture":
            print(
                capture(
                    args.job,
                    ytdlp=args.ytdlp,
                    ffmpeg=args.ffmpeg,
                    ffprobe=args.ffprobe,
                    root=args.root,
                    queue=args.queue,
                    checkout=checkout,
                )
            )
        elif args.command == "clips":
            state = load(args.job)
            group = clip_group(
                [record(item) for item in chunks_of(state)],
                start=args.start * 60.0,
                end=args.end * 60.0,
                name=args.name,
            )
            out = args.job.parent / f"{args.name}.clips.json"
            out.write_text(json.dumps(group, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(out)
            if args.render:
                clip = args.job.parent / f"{args.name}.mp4"
                render_group(
                    args.ffmpeg,
                    group,
                    root=args.root,
                    out=clip,
                    work=args.job.parent / f"{args.name}.parts",
                )
                print(clip)
        elif args.command == "upload":
            while True:
                print("\n".join(upload_chunks(args.job, bucket=args.bucket, root=args.root)))
                if not args.watch or load(args.job).get("status") not in ("running", "paused"):
                    break
                time.sleep(UPLOAD_SECONDS)
        elif args.command == "status":
            print(json.dumps(load(args.job), indent=1, ensure_ascii=False))
        else:
            print(control(args.job, args.command, queue=args.queue))
    except (ReplayError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
