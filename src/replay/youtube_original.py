"""Verified YouTube originals, with a provisional copy while a stream archive is processed.

Right after a stream ends YouTube serves the archive as ``post_live`` DASH while it is still being
processed: it can lack the last seconds and refuse fragments of its best audio format. Such a
download is kept as a *provisional* original, using the best audio format that downloads whole,
and its measured stream lengths are recorded. Once YouTube serves the processed archive, a later
run downloads it, verifies it against the metadata duration and replaces the provisional original
at the same path. Downloads stage in ``.<stem>.<live_status>.partial`` and abort on any
unavailable fragment, so a failed attempt is resumed instead of becoming an original.

A volume detaching mid-run (``replay.volume_resume`` reruns the command) leaves a state the next
run resumes: staging keeps its ``.part`` fragments and verified evidence, and a replacement cut
between its two renames is finished or rolled back before anything else.
"""

import fcntl
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from replay.core import ReplayError
from replay.recordings import record
from replay.volume_resume import require_mounted
from replay.youtube_delivery import _metadata, _yt_dlp, channel_record, source_stem, write_channel

FINISHED = frozenset({"not_live", "was_live", "post_live"})
PROCESSING = "post_live"
# Metadata duration is whole seconds (±1 s); muxed stream ends add under one AAC packet/frame.
TOLERANCE_SECONDS = 1.5
# post_live DASH serves ~1 s fragments; sequential fetching took ~4 h for a 1.5 h archive.
FRAGMENT_WORKERS = 8
STREAM_KINDS = ("video", "audio")
EVIDENCE = frozenset({"publication.json", "channel.json"})
REPLACED = ".provisional.replaced"
# While an archive is processed YouTube's VP9 runs far below its H.264 at the same size, and yt-dlp
# prefers VP9 by codec: format 247 at 1.18 Mbps smeared on motion where format 136 at 1.88 Mbps did
# not (4I9Uv3UJiaM, 2026-11-06). The largest picture at the highest bitrate is chosen instead.
PROVISIONAL_SORT = "res,vbr"
# An AAC packet lasts about 23 ms: a longer one is a gap the join left (TD1muDoK2Tg, 2026-11-09: one
# packet of 391 s where fragments 716-1104 had been left out of the joined audio).
HOLE_SECONDS = 0.5


def expected_duration(metadata: object) -> tuple[str, float]:
    data = record(metadata)
    status = data.get("live_status")
    if status not in FINISHED:
        raise ReplayError(f"YouTube video is not a finished upload or archive: {status}")
    duration = data.get("duration")
    if (
        isinstance(duration, bool)
        or not isinstance(duration, (int, float))
        or not math.isfinite(duration)
        or duration <= 0
    ):
        raise ReplayError("YouTube metadata has no duration to verify the download against")
    return str(status), float(duration)


def audio_formats(metadata: object) -> list[str]:
    """Audio-only format IDs, best first (yt-dlp lists formats from worst to best)."""
    formats = record(metadata).get("formats")
    if not isinstance(formats, list):
        raise ReplayError("YouTube metadata lists no formats")
    choices = [record(item) for item in reversed(formats)]
    return [
        str(item["format_id"])
        for item in choices
        if item.get("vcodec") == "none"
        and item.get("acodec") not in (None, "none")
        and isinstance(item.get("format_id"), str)
    ]


def stream_durations(ffprobe: Path, media: Path) -> dict[str, float]:
    result = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,duration",
            "-of",
            "json",
            str(media),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    streams = record(json.loads(result.stdout)).get("streams")
    if not isinstance(streams, list):
        raise ReplayError("ffprobe returned no streams")
    durations: dict[str, float] = {}
    for kind in STREAM_KINDS:
        found = [record(s) for s in streams if record(s).get("codec_type") == kind]
        if len(found) != 1:
            raise ReplayError(f"Expected one {kind} stream in the download")
        try:
            durations[kind] = float(str(found[0].get("duration")))
        except ValueError as error:
            raise ReplayError(f"Downloaded {kind} stream has no duration") from error
    return durations


def audio_holes(ffprobe: Path, media: Path) -> list[float]:
    """The audio packets lasting over ``HOLE_SECONDS``: gaps where a join left fragments out."""
    result = subprocess.run(
        [str(ffprobe), "-v", "error", "-select_streams", "a", "-show_entries",
         "packet=duration_time", "-of", "csv=p=0", str(media)],
        capture_output=True, text=True, check=True, timeout=600,
    )  # fmt: skip
    return [
        float(value)
        for value in result.stdout.split()
        if value.replace(".", "", 1).isdigit() and float(value) > HOLE_SECONDS
    ]


def check_durations(durations: dict[str, float], duration: float, *, provisional: bool) -> None:
    """A processed archive matches the metadata; a provisional one may only fall short.

    YouTube's ``duration`` can be the broadcast window rather than the length of the archive it
    serves (measured on tigqkdnOnIY: every stream ends at 4791.267 s while the field says 4920 s,
    and the live join and the processed ladder both stop at the same millisecond). Independent
    video and audio streams cannot both be truncated at the same millisecond, so their agreement
    is the completeness measurement; the metadata only bounds the upper side. A truncated fetch is
    caught where it happens rather than here: ``_yt_dlp`` passes --no-skip-unavailable-fragments,
    so an incomplete fragment set fails the download instead of shortening it uniformly.
    """
    ends = tuple(durations.values())
    together = len(ends) > 1 and max(ends) - min(ends) <= TOLERANCE_SECONDS
    for kind, seconds in durations.items():
        too_short = seconds < duration - TOLERANCE_SECONDS
        if not 0 < seconds <= duration + TOLERANCE_SECONDS or (
            too_short and not provisional and not together
        ):
            raise ReplayError(
                f"Downloaded {kind} lasts {seconds:.3f}s, YouTube reports {duration:.0f}s;"
                " the archive is incomplete"
            )


def is_provisional(directory: Path) -> bool:
    try:
        evidence = json.loads((directory / "publication.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(evidence, dict) and evidence.get("provisional") is True


def processed(metadata: object) -> bool:
    """Whether YouTube already serves the finished ladder, whatever its status label says.

    A processing archive exposes one provisional stream; the finished one exposes several heights
    in more than one codec, each carrying its fragments. The label lags behind that (measured on
    ``tigqkdnOnIY``: ``post_live`` with 963 fragments at 1080p), and waiting on the label alone
    keeps a short provisional original in place indefinitely.
    """
    raw = record(metadata).get("formats")
    if not isinstance(raw, list):
        return False
    video = [
        item
        for item in raw
        if isinstance(item, dict)
        and item.get("vcodec") not in (None, "none")
        and item.get("height")
    ]
    heights = {item.get("height") for item in video}
    codecs = {item.get("vcodec") for item in video}
    return len(heights) >= 3 and len(codecs) >= 2 and all(item.get("fragments") for item in video)


def fetch(
    common: list[str],
    ffmpeg_directory: Path,
    target: str,
    url: str,
    fmt: str,
    *,
    sort: str | None = None,
    keep_fragments: bool = False,
) -> None:
    subprocess.run(
        [
            *common,
            "--ffmpeg-location",
            str(ffmpeg_directory),
            "--no-overwrites",
            "--abort-on-unavailable-fragments",
            "--concurrent-fragments",
            str(FRAGMENT_WORKERS),
            *(("--keep-fragments",) if keep_fragments else ()),
            "--match-filter",
            "!is_live",
            *(() if sort is None else ("--format-sort", sort)),
            "-f",
            fmt,
            "--merge-output-format",
            "mp4",
            "--remux-video",
            "mp4",
            "-o",
            target,
            url,
        ],
        check=True,
    )


def fetch_provisional(
    common: list[str], ffmpeg_directory: Path, target: str, url: str, audio: list[str]
) -> str:
    """Use the best audio format the processing archive serves whole; return its ID.

    The archive refuses (HTTP 401) a growing run of fragments per attempt, so a format is resumed
    while each attempt adds fragments, and abandoned only when an attempt adds none. Every attempt
    keeps its complete fragments and joins them all again in order (``restart``): yt-dlp's own
    resume state can run ahead of what it joined.
    """
    staging = Path(target).parent
    device = staging.stat().st_dev
    for format_id in audio:
        while True:
            restart(staging)
            before = partial_bytes(staging, format_id)
            try:
                fetch(
                    common, ffmpeg_directory, target, url, f"bv*+{format_id}",
                    sort=PROVISIONAL_SORT, keep_fragments=True,
                )  # fmt: skip
            except subprocess.CalledProcessError as error:
                if not staging.is_dir() or staging.stat().st_dev != device:
                    # A detached volume is not a refused format: keep its fragments for a rerun.
                    raise ReplayError(f"{staging} went away during the download") from error
                if partial_bytes(staging, format_id) > before:
                    continue
                break
            for fragment in staging.glob("*-Frag*"):  # joined into the original now
                fragment.unlink()
            return format_id
        # This format's leftovers must not reach the original.
        for leftover in staging.glob(f"*.f{format_id}.*"):
            leftover.unlink()
    raise ReplayError("No audio format of the processing archive downloads completely")


def partial_bytes(staging: Path, format_id: str) -> int:
    """The bytes of this format's fragments: what an attempt adds that the next one keeps."""
    return sum(path.stat().st_size for path in staging.glob(f"*.f{format_id}.*-Frag*"))


def restart(staging: Path) -> None:
    """Drop each stream's joined part and resume state, keeping its fragments: the next attempt
    joins them again from the first (TD1muDoK2Tg, 2026-11-09: resumed after refusals, yt-dlp left
    fragments 716-1104 out of the joined audio and stranded them beside it)."""
    for path in staging.iterdir():
        if path.suffix == ".ytdl" or (path.suffix == ".part" and "-Frag" not in path.name):
            path.unlink()


def write_evidence(staging: Path, evidence: dict[str, object]) -> None:
    """Write publication.json atomically; a rerun accepts only identical evidence."""
    path = staging / "publication.json"
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != evidence:
            raise ReplayError(f"{path} records a different download")
        return
    pending = staging.parent / f"{staging.name}.publication"
    pending.write_text(json.dumps(evidence), encoding="utf-8")
    os.replace(pending, path)


def settle_replacement(root: Path, video_id: str) -> None:
    """Finish or roll back a replacement interrupted between its renames."""
    for replaced in root.glob(f".*_JST_youtube-{video_id}{REPLACED}"):
        directory = root / replaced.name[1 : -len(REPLACED)]
        if directory.exists():
            shutil.rmtree(replaced)
        else:
            # The verified staging stays; the next attempt reuses it for the replacement.
            replaced.rename(directory)


def download_verified(
    *, url: str, root: Path, ffmpeg_directory: Path, cookies_from_browser: str | None = None
) -> Path:
    """Download, verify and publish the original; replace a provisional one once processed."""
    common = _yt_dlp(cookies_from_browser)
    video_id = url.rsplit("=", 1)[-1]
    if url not in (
        f"https://www.youtube.com/watch?v={video_id}",
        f"https://youtube.com/watch?v={video_id}",
    ):
        raise ReplayError("Expected a canonical YouTube watch URL")
    source_stem(video_id, {"id": video_id, "timestamp": 1})
    require_mounted(root)
    if not root.is_dir():
        raise ReplayError(f"Originals root {root} does not exist")
    with (root / f".youtube-{video_id}.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        settle_replacement(root, video_id)
        existing = tuple(root.glob(f"*_JST_youtube-{video_id}"))
        if any((root / f"{video_id}.{extension}").exists() for extension in ("mp4", "mkv")) or (
            existing and not all(is_provisional(path) for path in existing)
        ):
            raise ReplayError(
                "Original already exists; verify or migrate it, do not download again"
            )
        metadata = _metadata(common, url)
        stem = source_stem(video_id, metadata)
        channel = channel_record(metadata)
        status, duration = expected_duration(metadata)
        provisional = status == PROCESSING and not processed(metadata)
        directory = root / stem
        if existing and (provisional or existing != (directory,)):
            raise ReplayError("A provisional original waits for YouTube's processed archive")
        # yt-dlp resumes a failed attempt's .part fragments; a post_live archive's streams are
        # never reused once YouTube serves the processed archive under another status.
        staging = root / f".{stem}.{status}.partial"
        staging.mkdir(mode=0o700, exist_ok=True)
        target = str(staging / f"{stem}.%(ext)s")
        recorded = staging / "publication.json"
        if recorded.exists():
            # Verified before an interruption: re-probe and publish it, fetch nothing again.
            prior = record(json.loads(recorded.read_text(encoding="utf-8"))).get("audio_format")
            audio = prior if isinstance(prior, str) else None
        elif provisional:
            audio = fetch_provisional(
                common, ffmpeg_directory, target, url, audio_formats(metadata)
            )
        else:
            fetch(common, ffmpeg_directory, target, url, "bv*+ba/b")
            audio = None
        media = staging / f"{stem}.mp4"
        if {p.name for p in staging.iterdir()} - EVIDENCE != {media.name}:
            raise ReplayError(f"Unexpected files beside the download in {staging}")
        durations = stream_durations(ffmpeg_directory / "ffprobe", media)
        check_durations(durations, duration, provisional=provisional)
        holes = audio_holes(ffmpeg_directory / "ffprobe", media)
        if holes:
            media.unlink()  # the next attempt downloads and joins it again
            raise ReplayError(
                f"The downloaded audio has {len(holes)} gaps ({sum(holes):.0f} s); fetched again"
            )
        data = record(metadata)
        write_evidence(
            staging,
            {
                **{key: data.get(key) for key in ("id", "release_timestamp", "timestamp")},
                "live_status": status,
                "duration": duration,
                "provisional": provisional,
                "streams": durations,
                **({"audio_format": audio} if audio is not None else {}),
            },
        )
        write_channel(staging, channel)
        if existing:
            # The verified processed archive replaces the provisional copy at the same path.
            replaced = root / f".{stem}{REPLACED}"
            directory.rename(replaced)
            staging.rename(directory)
            shutil.rmtree(replaced)
        else:
            staging.rename(directory)
        return directory


def main() -> None:
    if len(sys.argv) not in (4, 5):
        raise SystemExit(
            "Usage: python -m replay.youtube_original URL ROOT FFMPEG_DIRECTORY [BROWSER]"
        )
    try:
        print(
            download_verified(
                url=sys.argv[1],
                root=Path(sys.argv[2]),
                ffmpeg_directory=Path(sys.argv[3]),
                cookies_from_browser=sys.argv[4] if len(sys.argv) == 5 else None,
            )
        )
    except (ReplayError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
