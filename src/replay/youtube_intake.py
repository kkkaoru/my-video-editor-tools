"""Take requested YouTube videos from their URLs to the recording queue, unattended.

``python -m replay.youtube_intake --queue Q.json --root ORIGINALS --ffmpeg-directory DIR URL...``

What runs side by side and what runs in turn (the queue and the pipeline own everything after the
download, ``docs/operations.md``):

- each video has its own thread, so one waiting for YouTube's processed archive holds up no other;
- at most ``DOWNLOADS`` downloads run at once: they wait on the network, not on this machine;
- a video is bound (``edit_completion init-youtube``) and queued only once its final original is
  on disk: a pipeline started on a provisional copy is stranded when the archive replaces it.
  ``--accept-provisional`` queues the copy YouTube serves now instead, and then nothing replaces
  it: that recording's edits stay bound to that copy.
  ``--cookies-from-browser BROWSER[:PROFILE]`` lets yt-dlp read that signed-in session for a
  members-only video; the cookies never pass through this process or its arguments.

A video without a ``video-config.json`` gets one from its measured frame: a portrait source keeps
its frame, a landscape one is cropped to 9:16 around the character, or --display bust keeps the
source's centre and places the character's measured bust over the bottom of it. Write the file
first to choose otherwise: prepare copies it once. Every step is safe to repeat, so
``replay.volume_resume`` can rerun the whole command.
"""

import argparse
import json
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from replay import character_bust, edit_completion, recording_queue, youtube_original
from replay.core import ReplayError
from replay.recordings import record

DOWNLOADS = threading.BoundedSemaphore(3)
RETRY_SECONDS = 900.0
# 15 minutes apart: a 1.6 h archive took about 16 h to leave post_live (2026-11-04).
ATTEMPTS = 96
FAILURES = (ReplayError, OSError, ValueError, subprocess.SubprocessError)
# A link to one video as it is pasted: a watch URL with other parameters, a live path (a stream
# just ended, 2026-11-09) or youtu.be; YouTube IDs are 11 characters.
LINK = re.compile(
    r"https://(?:(?:www\.|m\.)?youtube\.com/(?:watch\?(?:[^#]*&)?v=|live/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})(?:[?&#].*)?"
)
LAYOUT = {
    "canvas": [1080, 1920],
    "align": "centre",
    "originX": 0,
    "regionTop": 1300,
    "regionBottom": 1800,
    "regionRight": 1080,
}
# What the intake asks before a video is queued: the source's own aspect (auto detects it), how a
# wide source is shown on the portrait canvas, and the three edits every recording must decide.
ASPECTS = ("auto", "landscape", "portrait")
# The subtitle preset a Viewer chose for this kind of video, kept beside the recording's settings
# and copied beside the delivery before its caption plan is built (``replay.caption_plan``).
PRESET = "caption-preset.json"
# The wide source's display: a fixed crop, one that follows the character, the bust over the
# source's centre, or the screen kept whole between bars with the bust over its bottom.
DISPLAYS = ("fixed", "character", "bust", "screen")
SWITCHES = ("on", "off")


def canonical_url(url: str) -> str:
    """The watch URL of a link to one YouTube video, the only form the download takes; any other
    link is refused at once instead of failing every retry for a day."""
    found = LINK.fullmatch(url)
    if found is None:
        raise ReplayError(f"Not a link to one YouTube video: {url}")
    return f"https://www.youtube.com/watch?v={found.group(1)}"


def video_id_of(url: str) -> str:
    return url.rsplit("=", 1)[-1]


def final_original(root: Path, video_id: str, *, accept_provisional: bool = False) -> Path | None:
    """The video's verified original, unless it is still the provisional copy (when refused)."""
    for directory in root.glob(f"*_JST_youtube-{video_id}"):
        if accept_provisional or not youtube_original.is_provisional(directory):
            found = directory / f"{directory.name}.mp4"
            return found if found.is_file() else None
    return None


def wait_for_original(
    url: str,
    *,
    root: Path,
    ffmpeg_directory: Path,
    accept_provisional: bool = False,
    cookies_from_browser: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Download until the wanted original is there; a failed attempt resumes at the next one."""
    video_id = video_id_of(url)
    for attempt in range(ATTEMPTS):
        found = final_original(root, video_id, accept_provisional=accept_provisional)
        if found is not None:
            return found
        if attempt > 0:
            sleep(RETRY_SECONDS)
        try:
            with DOWNLOADS:
                youtube_original.download_verified(
                    url=url,
                    root=root,
                    ffmpeg_directory=ffmpeg_directory,
                    cookies_from_browser=cookies_from_browser,
                )
        except FAILURES as error:
            print(f"{video_id}: attempt {attempt + 1}: {error}", flush=True)
    found = final_original(root, video_id, accept_provisional=accept_provisional)
    if found is None:
        raise ReplayError(f"No final original of {video_id} after {ATTEMPTS} attempts")
    return found


def measured_config(
    original: Path,
    *,
    ffprobe: str = "ffprobe",
    aspect: str = "auto",
    display: str | None = None,
    inset: Callable[[], tuple[int, int, int, int]] | None = None,
    defaults: Path | None = None,
    speakers: int = 1,
    caption_removal: bool = True,
    silence_cut: bool = True,
    speech_correction: bool = True,
    subtitles: bool = False,
    bgm: bool = False,
) -> dict[str, object]:
    """The per-video settings for this original's frame and the intake's choices.

    A portrait source keeps its own frame and the display choice does not apply; a wide one is
    cropped to 9:16 either at a fixed framing or around the tracked character, and the tracked
    crop is upscaled to the canvas. ``display`` bust keeps the source's centre and places the
    character's bust over its bottom: its window comes from ``inset``, which is called only for a
    wide source (measuring it is a detection pass over the video). The output canvas is portrait
    in every case.
    """
    if aspect not in ASPECTS:
        raise ReplayError(f"aspect is one of {', '.join(ASPECTS)}")
    if display is not None and display not in DISPLAYS:
        raise ReplayError(f"display is one of {', '.join(DISPLAYS)}")
    if not 1 <= speakers <= 8:
        raise ReplayError("speakers is 1 to 8")
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "json", str(original)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    stream = record(json.loads(probe.stdout)["streams"][0])
    portrait = int(str(stream["height"])) > int(str(stream["width"]))
    if aspect == "portrait" and display is not None:
        raise ReplayError("a portrait source keeps its frame: the display choice does not apply")
    resolved = "portrait" if portrait and aspect == "auto" else aspect
    if resolved == "auto":
        resolved = "portrait" if portrait else "landscape"
    if resolved == "landscape" and display is None:
        raise ReplayError("a wide source needs a display choice: fixed or character")
    orientation: object = "source"
    if resolved == "landscape":
        orientation = {"aspect": [9, 16], "follow": display}
        if display == "character":
            orientation = {**orientation, "upscale": True}
        elif display in ("bust", "screen"):
            if inset is None:
                raise ReplayError("a bust display needs the measured character window")
            orientation = {**orientation, "follow": "bust", "inset": list(inset())}
            if display == "screen":
                orientation = {**orientation, "picture": "screen"}
    channel = json.loads((original.parent / "channel.json").read_text(encoding="utf-8"))
    # ``bgm`` stays accepted (the Viewer's command line) but no longer bakes the mix in: the
    # movie is always voice-only and the separated bed beside it restores the music.
    audio: dict[str, object] = {"repair": speech_correction}
    return {
        "version": 1,
        "orientation": orientation,
        "speakers": {"count": speakers},
        "captions": {"layout": LAYOUT},
        "cut": {"nonSpeech": silence_cut},
        "cleanup": {"sourceCaptions": not subtitles, "commentBoxes": False},
        "audio": audio,
        "channelLabel": str(record(channel)["channel"]),
    }


def bust_window(
    original: Path, *, defaults: Path, ffmpeg_directory: Path, checkout: Path
) -> Callable[[], tuple[int, int, int, int]]:
    """A measurement of the character's bust window, taken only when the source is wide.

    The detector and its checkpoint come from the pipeline's own defaults (``yolo``), so the
    intake measures with exactly the model the pipeline pins; nothing about the video is assumed.
    """
    settings = record(json.loads(defaults.read_text(encoding="utf-8")))
    yolo = record(settings["yolo"])

    def measure() -> tuple[int, int, int, int]:
        found = character_bust.measured(
            original,
            ffmpeg=str(ffmpeg_directory / "ffmpeg"),
            ffprobe=str(ffmpeg_directory / "ffprobe"),
            weights=Path(str(yolo["weights"])),
            weights_sha256=str(yolo["sha256"]),
            config_directory=Path(str(yolo["configDirectory"])),
            work=checkout / "edits",
        )
        print(f"{original.name}: bust window {list(found.window)}", flush=True)
        return found.window

    return measure


def intake(
    url: str,
    *,
    root: Path,
    ffmpeg_directory: Path,
    queue: Path,
    checkout: Path,
    accept_provisional: bool = False,
    cookies_from_browser: str | None = None,
    aspect: str = "auto",
    display: str | None = None,
    inset: Callable[[], tuple[int, int, int, int]] | None = None,
    defaults: Path | None = None,
    speakers: int = 1,
    caption_removal: bool = True,
    silence_cut: bool = True,
    speech_correction: bool = True,
    subtitles: bool = False,
    bgm: bool = False,
    caption_preset: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    captures: Path | None = None,
) -> str:
    """One video: its original, its settings and edit configuration, its place in the queue."""
    recording = f"youtube-{video_id_of(url)}"
    # The queue holds a recording only once its file is whole, so a long download needs its own
    # record to be listed as ``downloading`` instead of being invisible.
    progress = captures / f"{recording}.json" if captures is not None else None
    if progress is not None:
        progress.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        progress.write_text('{"status": "running"}\n', encoding="utf-8")
    try:
        original = wait_for_original(
            url,
            root=root,
            ffmpeg_directory=ffmpeg_directory,
            accept_provisional=accept_provisional,
            cookies_from_browser=cookies_from_browser,
            sleep=sleep,
        )
    finally:
        if progress is not None:
            progress.unlink(missing_ok=True)
    if display in ("bust", "screen") and inset is None:
        if defaults is None:
            raise ReplayError("a bust display needs the pipeline's detector defaults")
        inset = bust_window(
            original, defaults=defaults, ffmpeg_directory=ffmpeg_directory, checkout=checkout
        )
    edit_root = checkout / "edits" / recording
    edit_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if caption_preset is not None:
        chosen = json.loads(caption_preset)
        if not isinstance(chosen, dict) or chosen.get("version") != 1:
            raise ReplayError("--caption-preset is a version-1 subtitle preset selection")
        if not isinstance(chosen.get("preset"), str) or not isinstance(chosen.get("style"), dict):
            raise ReplayError("--caption-preset names its preset and carries its style")
        (edit_root / PRESET).write_text(
            json.dumps(chosen, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    settings = edit_root / "video-config.json"
    if not settings.exists():
        config = measured_config(
            original,
            aspect=aspect,
            display=display,
            speakers=speakers,
            caption_removal=caption_removal,
            silence_cut=silence_cut,
            speech_correction=speech_correction,
            subtitles=subtitles,
            inset=inset,
        )
        text = json.dumps(config, ensure_ascii=False, indent=1)
        settings.write_text(text + "\n", encoding="utf-8")
    if not (edit_root / "edit-config.json").exists():
        edit_completion.create_youtube_config(
            edit_root,
            source=original,
            publication=original.parent / "publication.json",
            engine=checkout / "src/replay",
            executor_scope=checkout,
        )
    recording_queue.add(queue, recording)
    print(f"{recording}: queued with {original}", flush=True)
    return recording


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--ffmpeg-directory", type=Path, required=True)
    parser.add_argument("--accept-provisional", action="store_true")
    parser.add_argument("--cookies-from-browser")
    parser.add_argument("--aspect", choices=ASPECTS, default="auto")
    parser.add_argument("--display", choices=DISPLAYS)
    # The pipeline's own defaults (the pinned detector), read only for a measured bust window.
    parser.add_argument("--defaults", type=Path)
    parser.add_argument("--speakers", type=int, default=1)
    # The Viewer's chosen subtitle combination, as its own stored selection (JSON).
    parser.add_argument("--caption-preset")
    parser.add_argument("--caption-removal", choices=SWITCHES, default="on")
    parser.add_argument("--silence-cut", choices=SWITCHES, default="on")
    parser.add_argument("--speech-correction", choices=SWITCHES, default="on")
    # The session's two output choices, the same flags both intakes take (TranscriptViewer).
    parser.add_argument("--subtitles", choices=SWITCHES, default="off")
    # Accepted for compatibility: the movie is always voice-only, and the music the session
    # keeps is the separated bed written beside it (``.bgm.m4a``).
    parser.add_argument("--bgm", choices=SWITCHES, default="off")
    # Where a download in progress is recorded, so the Viewer lists it while it is fetched.
    parser.add_argument("--jobs", type=Path)
    parser.add_argument("urls", nargs="+")
    args = parser.parse_args(argv)
    try:
        urls = [canonical_url(url) for url in args.urls]
    except ReplayError as refused:
        parser.error(str(refused))
    checkout = Path.cwd().resolve()
    if args.display in ("bust", "screen") and args.defaults is None:
        parser.error(
            f"--display {args.display} needs --defaults (the pipeline's detector settings)"
        )
    captures = args.jobs / "captures" if args.jobs is not None else None
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        jobs = {
            url: pool.submit(
                intake,
                url,
                root=args.root,
                ffmpeg_directory=args.ffmpeg_directory,
                queue=args.queue,
                checkout=checkout,
                accept_provisional=args.accept_provisional,
                cookies_from_browser=args.cookies_from_browser,
                aspect=args.aspect,
                display=args.display,
                defaults=args.defaults,
                speakers=args.speakers,
                silence_cut=args.silence_cut == "on",
                speech_correction=args.speech_correction == "on",
                subtitles=args.subtitles == "on",
                caption_preset=args.caption_preset,
                captures=captures,
            )
            for url in urls
        }
    failed = {url: job.exception() for url, job in jobs.items() if job.exception() is not None}
    for url, error in failed.items():
        print(f"{url}: {error}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
