"""A jingle library kept apart from replays and BGM: short movies (with audio) and their facts.

Each jingle lives in `ROOT/<id>/` as `<id><suffix>` (an unchanged copy of the imported movie),
`<id>.jpg` (its middle frame) and `jingle.json`. The ID is the start of the movie's SHA-256, so
importing the same file again is a no-op, and the stored name never carries a recording ID that
the disk relief could tie to that recording. A jingle is staged in a hidden directory and renamed
into place only after every stream decodes, so a listed jingle is always complete. TranscriptViewer
lists the library in its Jingle window.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from replay.core import ReplayError
from replay.recordings import record

DEFAULT_ROOT = Path("edits/jingle-library")
MOVIE_SUFFIXES = frozenset({".mp4", ".mov", ".m4v"})
ID_LENGTH = 12
PROBE_TIMEOUT_SECONDS = 60
DECODE_TIMEOUT_SECONDS = 600


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe(movie: Path, ffprobe: str) -> tuple[float, int, int]:
    """Duration, width and height of a movie that has one video and at least one audio stream."""
    done = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
         "-of", "json", str(movie)],
        capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise ReplayError(f"{movie.name}: ffprobe failed: {done.stderr.strip()[-400:]}")
    data = record(json.loads(done.stdout))
    found = data.get("streams")
    streams = [record(stream) for stream in found] if isinstance(found, list) else []
    videos = [stream for stream in streams if stream.get("codec_type") == "video"]
    if len(videos) != 1 or not any(stream.get("codec_type") == "audio" for stream in streams):
        raise ReplayError(f"{movie.name}: a jingle needs one video and an audio stream")
    width, height = videos[0].get("width"), videos[0].get("height")
    duration = float(str(record(data.get("format")).get("duration")))
    if not isinstance(width, int) or not isinstance(height, int) or not duration > 0:
        raise ReplayError(f"{movie.name}: missing size or duration")
    return duration, width, height


def decodes(movie: Path, ffmpeg: str) -> bool:
    """Every stream decodes without a reported error."""
    done = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(movie), "-f", "null", "-"],
        capture_output=True, text=True, timeout=DECODE_TIMEOUT_SECONDS, check=False,
    )  # fmt: skip
    return done.returncode == 0 and not done.stderr.strip()


def thumbnail(movie: Path, image: Path, *, at: float, ffmpeg: str) -> None:
    done = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{at:.3f}", "-i", str(movie),
         "-frames:v", "1", "-q:v", "3", str(image)],
        capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS, check=False,
    )  # fmt: skip
    if done.returncode != 0 or not image.is_file():
        raise ReplayError(f"{movie.name}: thumbnail failed: {done.stderr.strip()[-400:]}")


def add(
    source: Path, *, title: str | None, root: Path, ffmpeg: str, ffprobe: str
) -> tuple[str, str]:
    """Copy one local movie into the library unless present; return its ID and status."""
    if source.suffix.lower() not in MOVIE_SUFFIXES or not source.is_file():
        raise ReplayError(f"Expected a local {'/'.join(sorted(MOVIE_SUFFIXES))} file: {source}")
    digest = sha256(source)
    identifier = digest[:ID_LENGTH]
    # Never parents: a missing edits/ must fail, not grow a library elsewhere.
    root.mkdir(mode=0o700, exist_ok=True)
    final = root / identifier
    with (root / f".jingle-{identifier}.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (final / "jingle.json").is_file():
            return identifier, "present"
        if final.exists():
            raise ReplayError(f"{final} exists without jingle.json; inspect it before retrying")
        staging = root / f".partial-{identifier}"
        shutil.rmtree(staging, ignore_errors=True)  # only ever our own interrupted attempt
        staging.mkdir(mode=0o700)
        movie = staging / f"{identifier}{source.suffix.lower()}"
        shutil.copyfile(source, movie)  # a copy: the source belongs to its own delivery
        if sha256(movie) != digest or not decodes(movie, ffmpeg):
            raise ReplayError(f"{source.name}: the copied movie does not decode")
        duration, width, height = probe(movie, ffprobe)
        image = staging / f"{identifier}.jpg"
        thumbnail(movie, image, at=duration / 2, ffmpeg=ffmpeg)
        value = {
            "version": 1, "id": identifier, "title": title or source.stem,
            "duration": round(duration, 3), "width": width, "height": height,
            "sha256": digest, "source": str(source.resolve()),
            "movie": movie.name, "thumbnail": image.name,
        }  # fmt: skip
        with (staging / "jingle.json").open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        staging.rename(final)
        return identifier, "added"


def listed(root: Path) -> list[dict[str, object]]:
    return [
        record(json.loads(path.read_text(encoding="utf-8")))
        for path in sorted(root.glob("*/jingle.json"))
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    adding = commands.add_parser("add", help="import a local movie")
    adding.add_argument("file", type=Path)
    adding.add_argument("--title", help="default: the file name without its suffix")
    adding.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "ffmpeg")
    adding.add_argument("--ffprobe", default=shutil.which("ffprobe") or "ffprobe")
    listing = commands.add_parser("list", help="print each jingle's record as one JSON line")
    for command in (adding, listing):
        command.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    if args.command == "list":
        for value in listed(args.root):
            print(json.dumps(value, ensure_ascii=False), flush=True)
        return 0
    identifier, state = add(
        args.file, title=args.title, root=args.root, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe
    )
    print(json.dumps({"id": identifier, "status": state, "path": str(args.root / identifier)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
