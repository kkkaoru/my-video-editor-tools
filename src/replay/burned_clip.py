"""A clip's burned delivery (user, 2026-11-08): its captions burned, its BGM looped to it and mixed
in, then encoded by Compressor into the MP4 that is the burned delivery itself.

A clean clip (``<root>/<label>/delivery/<stem>.mp4`` with ``<stem>.captions.json``) never holds a
BGM; the BGM is written into the sound only here (「BGMは burned になるまでは書き込まない」). The
burned delivery is always Compressor's MP4 encode, never the burn's own movie nor a QuickTime movie
(「常に burned では mp4エンコード済みの内容が出力されるように」).

1. ``caption-burn`` draws the plan's captions on the clip's frames with the viewers' renderer.
2. With ``--music``, replay.music_loop fits the track to the clip as a loop of whole bars. It is
   mixed at the Viewer's automatic gain: the voice's audible level (the power mean of its seconds
   above AUDIBLE_DB) plus OFFSET_DB, against the track's ``loudness`` in ``track.json`` beside it.
   ``--music-silence START END`` (repeatable) removes the BGM between the two seconds, fading out
   over ``--music-fade`` seconds into it and in again after it.
   The gain's offset and the captions' look (face colours, gradient, border) are the Viewer's
   settings for the clip (``viewer_settings``, read from its preferences by ``main``), so the
   burn sounds and looks as the Viewer plays it (user, 2026-11-14).
3. Compressor encodes the burned picture and the sound, kept as PCM until then, with PRESET, the
   MPEG-4 preset made in Compressor's own UI. Its MP4 must keep the clip's frame size and frame
   count. It becomes ``<root>/<label>-burned/delivery/<stem, label-burned>.mp4``, with the SRT made
   from the plan and ``.bgm.json`` (the track's file name, or empty: the sound is final, so the
   viewers add no BGM) beside it. The intermediates go.
4. In the same Compressor batch, PRESET with only its frame size set to SMALL_SIDE on the short
   side encodes the same staged movie (user, 2026-11-14: X serves at most 720p, so its own
   downscale is avoided; 「720pエンコードは compressor でして」) as ``<stem>.720p.mp4`` beside the
   delivery. Its stem does not end in ``-review``, so the viewers'
   catalogs never take it for the delivery. A clip already that small gets none.

    python -m replay.burned_clip CLIP.mp4 [--music TRACK] [--music-window START END]
        [--music-silence START END]... [--music-fade SECONDS] [--music-no-loop]
        [--work WORK_ROOT]
"""

import argparse
import json
import math
import plistlib
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay import (
    bgm_library,
    caption_plan,
    compressor_guard,
    gpu_lease,
    music_loop,
    speech_edit_evidence,
)
from replay.compressor_batch import COMPRESSOR
from replay.core import ReplayError
from replay.recordings import record
from replay.repository import root as checkout_root

PRESET = (
    Path.home() / "Library/Group Containers/PTN9T2S29T.com.apple.videoProApps/Library"
    "/Application Support/Compressor/Settings/Replay Burned MP4 H264 v1.compressorsetting"
)
BURN = checkout_root() / "edits/work/caption-render/build/release/caption-burn"
LEASES = checkout_root() / "edits/work/compressor-leases"
WORK = checkout_root() / "edits/work/burned-clips"
SUFFIX = "-burned"
RATE = music_loop.OUTPUT_RATE  # the clip's sound is taken at the loop's rate
CHANNELS = 2
OFFSET_DB = -12.0  # VideoBGMSetting.offsetDB, the Viewer's automatic mode
AUDIBLE_DB = -50.0  # BGMLevel.silenceDB: quieter seconds never pull the BGM down
PEAK = 0.99
DEFAULT_FADE = 2.5  # seconds of a silence's fade out and fade in
MUSIC_WINDOW = (0.0, 360.0)  # a 30-minute spectrum takes gigabytes; a loop needs some bars only
BRANDS = frozenset({"mp42", "mp41", "isom"})
TINY = 1e-12
SMALL_SIDE = 720
SMALL_SUFFIX = ".720p"
VIEWER_DOMAIN = "works.kkkaoru.TranscriptViewer"
VIEWER_BGM_KEY = "TranscriptViewer.videoBGM"  # JSON data keyed like VideoBGMSetting.key
RECORDING = re.compile(r"(?:replay-[0-9]{1,32}|youtube-[A-Za-z0-9_-]{11}(?:-c\d{4})?)")
STAMP_LENGTH = 19
VIEWER_DEFAULT_BGM_KEY = "TranscriptViewer.defaultBGM"
VIEWER_LOOKS_KEY = "TranscriptViewer.captionLooks"  # keyed by the movie's full path
LOOK_OPTIONS = (("top", "--top"), ("bottom", "--bottom"), ("border", "--border"))


@dataclass(frozen=True, slots=True)
class Viewer:
    """The Viewer's settings for one clip: its automatic BGM offset (or manual volume), its
    chosen track, and its captions' look as caption-burn options."""

    offset_db: float = OFFSET_DB
    look: tuple[str, ...] = ()
    music: Path | None = None
    manual_volume: float | None = None


NO_VIEWER_SETTINGS = Viewer()


@dataclass(frozen=True, slots=True)
class Shape:
    """What the check of a movie reads."""

    width: int
    height: int
    frames: int
    rate: float
    audio: bool
    brand: str


def output_of(clip: Path) -> Path:
    """The burned delivery's path: the clip's label and stem with SUFFIX, in a sibling folder."""
    label = clip.parents[1].name
    if label not in clip.stem:
        raise ReplayError(f"{clip.name} does not carry its folder's label {label}")
    burned = f"{label}{SUFFIX}"
    return clip.parents[2] / burned / "delivery" / f"{clip.stem.replace(label, burned)}.mp4"


def shape(movie: Path, ffprobe: str) -> Shape:
    """The movie's first video stream, whether it has sound, and its brand. JSON keeps a stream
    group's copies of the streams apart (csv printed a video's size twice)."""
    found = record(json.loads(subprocess.run(
        [ffprobe, "-v", "error", "-count_packets", "-show_entries",
         "stream=codec_type,width,height,nb_read_packets,r_frame_rate:format_tags=major_brand",
         "-of", "json", str(movie)],
        capture_output=True, text=True, check=True,
    ).stdout))  # fmt: skip
    streams = [record(item) for item in caption_plan.rows_of(found.get("streams"))]
    video = [item for item in streams if item.get("codec_type") == "video"]
    if not video:
        raise ReplayError(f"{movie.name} has no video stream")
    numerator, _, denominator = str(video[0]["r_frame_rate"]).partition("/")
    tags = record(record(found.get("format", {})).get("tags", {}))
    return Shape(
        width=int(str(video[0]["width"])), height=int(str(video[0]["height"])),
        frames=int(str(video[0]["nb_read_packets"])),
        rate=int(numerator) / int(denominator or "1"),
        audio=any(item.get("codec_type") == "audio" for item in streams),
        brand=str(tags.get("major_brand", "")),
    )  # fmt: skip


def sound_of(movie: Path, ffmpeg: str) -> NDArray[np.float64]:
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(movie), "-vn", "-ac", str(CHANNELS),
         "-ar", str(RATE), "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return np.frombuffer(raw, np.float32).reshape(-1, CHANNELS).astype(np.float64)


def track_audio(track_id: str, library: Path) -> Path:
    """The audio file for ``track_id`` in ``library``."""
    if not track_id or Path(track_id).name != track_id:
        raise ReplayError(f"Invalid BGM track ID: {track_id!r}")
    meta_path = library / track_id / "track.json"
    if not meta_path.is_file():
        raise ReplayError(f"BGM track {track_id!r} has no track.json in {library}")
    meta = record(json.loads(meta_path.read_text(encoding="utf-8")))
    audio = meta.get("audio")
    if not isinstance(audio, str) or Path(audio).name != audio:
        raise ReplayError(f"BGM track {track_id!r} has an invalid audio field")
    audio_path = meta_path.with_name(audio)
    if not audio_path.is_file():
        raise ReplayError(f"BGM audio missing: {audio_path}")
    return audio_path


def _selected_track_id(bgm: dict[str, object] | None, default_id: object) -> str | None:
    if isinstance(bgm, dict) and isinstance(bgm.get("selection"), dict):
        selection = record(bgm["selection"])
        if "off" in selection:
            return None
        if "track" in selection and isinstance(selection["track"], dict):
            track_id = record(selection["track"]).get("_0")
            return str(track_id) if isinstance(track_id, str) and track_id else None
    return default_id if isinstance(default_id, str) and default_id else None


def setting_keys(clip: Path) -> tuple[str, ...]:
    """The keys the Viewer may store ``clip``'s settings under: its recording ID, the identity a
    dated delivery keeps through offloads and renames, then its file name."""
    stem = clip.stem
    dated = stem[STAMP_LENGTH : STAMP_LENGTH + len("_JST_")] == "_JST_" and stem.endswith("-review")
    recording = stem[STAMP_LENGTH + len("_JST_") : -len("-review")] if dated else ""
    if not RECORDING.fullmatch(recording):
        return (clip.name,)
    return (recording, clip.name)


def viewer_settings(clip: Path, preferences: bytes, *, library: Path | None = None) -> Viewer:
    """``clip``'s settings in the Viewer's exported preferences (``defaults export``); the
    defaults where it has none."""
    stored = plistlib.loads(preferences)
    raw = stored.get(VIEWER_BGM_KEY)
    bgm_map = record(json.loads(raw)) if isinstance(raw, bytes) else {}
    entry = next((bgm_map[key] for key in setting_keys(clip) if key in bgm_map), None)
    bgm = record(entry) if isinstance(entry, dict) else None
    offset = OFFSET_DB
    manual_volume: float | None = None
    if isinstance(bgm, dict):
        mode = bgm.get("mode", "automatic")
        if mode == "manual":
            if "volume" not in bgm:
                raise ReplayError(
                    f"The Viewer plays {clip.name}'s BGM at a manual volume without volume"
                )
            manual_volume = float(str(bgm["volume"]))
        elif mode == "automatic":
            offset = float(str(bgm.get("offsetDB", OFFSET_DB)))
        else:
            raise ReplayError(f"Unknown BGM mode {mode!r} for {clip.name}")
    track_id = _selected_track_id(bgm, stored.get(VIEWER_DEFAULT_BGM_KEY))
    music: Path | None = None
    if track_id is not None:
        lib_root = bgm_library.library_root() if library is None else library
        if lib_root.is_dir():
            music = track_audio(track_id, lib_root)
    looks = stored.get(VIEWER_LOOKS_KEY)
    look = looks.get(str(clip)) if isinstance(looks, dict) else None
    options: tuple[str, ...] = ()
    if isinstance(look, dict):
        built = [part for key, option in LOOK_OPTIONS if key in look
                 for part in (option, str(look[key]))]  # fmt: skip
        if look.get("gradient") in (0, False):
            built.append("--no-gradient")
        options = tuple(built)
    return Viewer(offset_db=offset, look=options, music=music, manual_volume=manual_volume)


def preferences_of_viewer() -> bytes:
    """The Viewer's preferences as an XML property list."""
    return subprocess.run(["defaults", "export", VIEWER_DOMAIN, "-"],
                          capture_output=True, check=True).stdout  # fmt: skip


def gain(voice: NDArray[np.float64], loudness: float, offset_db: float = OFFSET_DB) -> float:
    """The Viewer's automatic BGM gain under ``voice`` at its ``offset_db``."""
    level = voice.mean(axis=1)
    seconds = level[: len(level) // RATE * RATE].reshape(-1, RATE)
    levels = 10 * np.log10(np.mean(seconds**2, axis=1) + TINY)
    audible = levels[levels > AUDIBLE_DB]
    if not len(audible):
        raise ReplayError("The clip has no audible voice to level a BGM against")
    video = 10 * math.log10(float(np.mean(10 ** (audible / 10))))
    return min(1.0, 10 ** ((video + offset_db - loudness) / 20))


def envelope(
    length: int, rate: int, silences: Sequence[tuple[float, float]], fade: float
) -> NDArray[np.float64]:
    """The BGM's gain: 1 outside, 0 inside each ``(start, end)`` silence, a linear ramp of
    ``fade`` seconds down into it and up out of it. Silences must lie inside the movie."""
    if not math.isfinite(fade) or fade < 0:
        raise ReplayError(f"The fade {fade!r} s is not a length of time")
    duration = length / rate
    times = np.arange(length, dtype=np.float64) / rate
    gain = np.ones(length, dtype=np.float64)
    for start, end in silences:
        if not (0.0 <= start < end <= duration):
            raise ReplayError(
                f"The silence {start:g}-{end:g} s is not inside the movie's 0-{duration:g} s"
            )
        if fade > 0:
            falling = (times >= start - fade) & (times < start)
            gain[falling] *= 1 - (times[falling] - (start - fade)) / fade
            rising = (times >= end) & (times < end + fade)
            gain[rising] *= (times[rising] - end) / fade
        gain[(times >= start) & (times < end)] = 0.0
    return gain


def excerpt(
    music: Path,
    seconds: float,
    window: tuple[float, float],
    *,
    loops: bool = True,
    ffmpeg: str = "ffmpeg",
) -> NDArray[np.float64]:
    """The track from ``window[0]`` for ``seconds``, tiled when the track is shorter, or followed
    by silence when it is no loop (a track timed to its clip restarted under the clip's last
    frame, user 2026-11-14)."""
    count = round(seconds * RATE)
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{window[0]:.6f}", "-t", f"{seconds:.6f}",
         "-i", str(music), "-vn", "-ac", str(CHANNELS), "-ar", str(RATE), "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    audio = np.frombuffer(raw, np.float32).reshape(-1, CHANNELS).astype(np.float64)
    if not len(audio):
        raise ReplayError(f"The track {music.name} has no samples from {window[0]:g} s")
    if len(audio) < count and not loops:
        return np.vstack([audio, np.zeros((count - len(audio), CHANNELS))])
    if len(audio) < count:
        audio = np.tile(audio, (math.ceil(count / len(audio)), 1))
    return audio[:count]


def track_of(music: Path) -> dict[str, object]:
    """The library's ``track.json`` beside ``music``."""
    return record(json.loads(music.with_name("track.json").read_text(encoding="utf-8")))


def mixed(
    voice: NDArray[np.float64],
    music: Path,
    window: tuple[float, float],
    work: Path,
    *,
    silences: Sequence[tuple[float, float]] = (),
    fade: float = DEFAULT_FADE,
    loop_fit: bool = True,
    offset_db: float = OFFSET_DB,
    manual_volume: float | None = None,
    ffmpeg: str = "ffmpeg",
) -> tuple[NDArray[np.float64], dict[str, object]]:
    """``voice`` with the track at the Viewer's gain; the loop's or the excerpt's report."""
    looped: NDArray[np.float64]
    if loop_fit:
        loop = work / "music-loop.wav"
        report = music_loop.loop(music, len(voice) / RATE, loop, window=window)
        raw_loop, rate = music_loop.read_wav(loop)
        if rate != RATE or len(raw_loop) != len(voice):
            raise ReplayError(
                f"The loop holds {len(raw_loop)} samples at {rate} Hz, not {len(voice)}"
            )
        looped = raw_loop.astype(np.float64)
    else:
        looped = excerpt(music, len(voice) / RATE, window,
                         loops=track_of(music).get("loop") is not False, ffmpeg=ffmpeg)  # fmt: skip
        report = {"version": 1, "music": str(music), "window": list(window),
                  "seconds": len(voice) / RATE, "loopFit": False}  # fmt: skip
    if manual_volume is not None:
        level = min(1.0, max(0.0, manual_volume))
    else:
        loudness = float(str(track_of(music)["loudness"]))
        level = gain(voice, loudness, offset_db)
    shape = envelope(len(voice), RATE, silences, fade)
    bgm = level * looped[:, :CHANNELS].astype(np.float64) * shape[:, None]
    sound = voice + bgm
    peak = float(np.abs(sound).max())
    if peak > PEAK:
        sound *= PEAK / peak
    silenced = shape == 0.0
    in_silence = float(np.abs(bgm[silenced]).max()) if np.any(silenced) else 0.0
    return sound, {
        **report,
        "gainDb": 20 * math.log10(level),
        "peak": peak,
        "envelope": {
            "fadeSeconds": fade,
            "silences": [[start, end] for start, end in silences],
            "bgmPeakInSilence": in_silence,
        },
    }


def encoded(jobs: Sequence[tuple[Path, Path, Path]], work: Path, *, python: str) -> None:
    """Compressor's encodes of ``(source, output, preset)`` in one batch, all at once, under the
    machine-wide Compressor lease."""
    listed = work / "jobs.json"
    rows = [{"name": output.stem, "source": str(source), "preset": str(preset),
             "output": str(output)} for source, output, preset in jobs]  # fmt: skip
    listed.write_text(json.dumps({"jobs": rows}, indent=1) + "\n", encoding="utf-8")
    with gpu_lease.lease(LEASES, jobs[0][1].stem, step="burned-clip"):
        compressor_guard.ensure_controller(COMPRESSOR.parents[2])
        subprocess.run(
            [python, "-B", "-m", "replay.compressor_batch", str(listed), "--state",
             str(work / "state"), "--batch-name", "Burned MP4", "--in-flight", str(len(jobs)),
             "--executable", str(COMPRESSOR)],
            check=True,
        )  # fmt: skip


def small_size(clip: Shape) -> tuple[int, int] | None:
    """The frame size with SMALL_SIDE on the short side (even), or None when already that small."""
    short = min(clip.width, clip.height)
    if short <= SMALL_SIDE:
        return None
    long = round(max(clip.width, clip.height) * SMALL_SIDE / short / 2) * 2
    return (SMALL_SIDE, long) if clip.width < clip.height else (long, SMALL_SIDE)


def small_preset(preset: Path, size: tuple[int, int], work: Path) -> Path:
    """PRESET at ``size``: its source-sized (-100) frame is the only change, in both the bounds
    and the automatic conversion (Compressor keeps the source size when only the bounds change)."""
    text = preset.read_text(encoding="utf-8")
    sized = f'width="{size[0]}" height="{size[1]}"'
    source = 'width="-100" height="-100"'
    for old, new in ((f"<bounds {source}", f"<bounds {sized}"),
                     (f" {source} frame-rate", f" {sized} frame-rate")):  # fmt: skip
        if text.count(old) != 1:
            raise ReplayError(f"{preset.name} has no single source-sized frame to scale")
        text = text.replace(old, new)
    small = work / f"{preset.stem}{SMALL_SUFFIX}.compressorsetting"
    small.write_text(text, encoding="utf-8")
    return small


def checked(movie: Path, clip: Shape, ffprobe: str, size: tuple[int, int] | None = None) -> None:
    made = shape(movie, ffprobe)
    if made.brand not in BRANDS:
        raise ReplayError(f"{movie.name} is not an MP4 (brand {made.brand!r})")
    width, height = size or (clip.width, clip.height)
    if (made.width, made.height, made.frames) != (width, height, clip.frames):
        raise ReplayError(
            f"{movie.name} is {made.width}x{made.height} with {made.frames} frames, not "
            f"{width}x{height} with {clip.frames}"
        )
    if not made.audio:
        raise ReplayError(f"{movie.name} has no sound")


def burned(
    clip: Path,
    *,
    music: Path | None = None,
    window: tuple[float, float] = MUSIC_WINDOW,
    silences: Sequence[tuple[float, float]] = (),
    fade: float = DEFAULT_FADE,
    loop_fit: bool = True,
    preset: Path = PRESET,
    burn: Path = BURN,
    work_root: Path | None = None,
    viewer: Viewer = NO_VIEWER_SETTINGS,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
    python: str = sys.executable,
) -> tuple[Path, dict[str, object]]:
    """Write ``clip``'s burned delivery (see the module docstring); its path and the BGM report."""
    track = viewer.music if music is None else music
    if silences and track is None:
        raise ReplayError("A silence needs a music track to be silent")
    plan_path = clip.with_name(f"{clip.stem}{caption_plan.SUFFIX}")
    plan = caption_plan.validate(json.loads(plan_path.read_text(encoding="utf-8")))
    output = output_of(clip)
    small_output = output.with_name(f"{output.stem}{SMALL_SUFFIX}.mp4")
    source = shape(clip, ffprobe)
    root = WORK if work_root is None else work_root
    work = root / output.stem
    shutil.rmtree(work, ignore_errors=True)  # an earlier attempt's state would pass for done
    work.mkdir(mode=0o700, parents=True)
    try:
        picture, sound, staged, made, small = (
            work / "picture.mp4",
            work / "sound.wav",
            work / "staged.mov",
            work / "encoded.mp4",
            work / "small.mp4",
        )
        subprocess.run([str(burn), str(clip), str(plan_path), str(picture), *viewer.look],
                       capture_output=True, text=True, check=True)  # fmt: skip
        voice = sound_of(clip, ffmpeg)[: round(source.frames / source.rate * RATE)]
        report: dict[str, object] = {}
        if track is not None:
            voice, report = mixed(voice, track, window, work, silences=silences, fade=fade,
                                  loop_fit=loop_fit, offset_db=viewer.offset_db,
                                  manual_volume=viewer.manual_volume, ffmpeg=ffmpeg)  # fmt: skip
        music_loop.write_wav(sound, voice.astype(np.float32), RATE)
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-nostdin", "-i", str(picture), "-i", str(sound),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "pcm_s16le", str(staged)],
            check=True,
        )  # fmt: skip
        size = small_size(source)
        jobs = [(staged, made, preset)]
        if size is not None:
            jobs.append((staged, small, small_preset(preset, size, work)))
        encoded(jobs, work, python=python)
        checked(made, source, ffprobe)
        if size is not None:
            checked(small, source, ffprobe, size)
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        for movie, target in ((made, output), (small, small_output)) if size else ((made, output),):
            landed = target.with_name(f".{target.name}")  # the work may sit on another volume
            shutil.copyfile(movie, landed)
            landed.replace(target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        for target in (output, small_output):
            target.with_name(f".{target.name}").unlink(missing_ok=True)
    output.with_suffix(".srt").write_text(speech_edit_evidence.srt(plan), encoding="utf-8")
    mark = {"file": track.name if track is not None else ""}
    output.with_suffix(".bgm.json").write_text(
        json.dumps(mark, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return output, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clip", type=Path)
    parser.add_argument("--music", type=Path)
    parser.add_argument("--music-window", type=float, nargs=2, metavar=("START", "END"),
                        default=MUSIC_WINDOW)  # fmt: skip
    parser.add_argument("--music-silence", type=float, nargs=2, action="append",
                        metavar=("START", "END"), default=[])  # fmt: skip
    parser.add_argument("--music-fade", type=float, default=DEFAULT_FADE)
    parser.add_argument("--music-no-loop", action="store_true",
                        help="use the track from the window start, no whole-bar loop")  # fmt: skip
    parser.add_argument("--preset", type=Path, default=PRESET)
    parser.add_argument("--burn", type=Path, default=BURN)
    parser.add_argument("--work", type=Path, default=WORK,
                        help="work root; the external scratch when needed")  # fmt: skip
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args(argv)
    window = (args.music_window[0], args.music_window[1])
    silences = [(row[0], row[1]) for row in args.music_silence]
    output, report = burned(
        args.clip, music=args.music, window=window, silences=silences, fade=args.music_fade,
        loop_fit=not args.music_no_loop, preset=args.preset, burn=args.burn, work_root=args.work,
        viewer=viewer_settings(args.clip.absolute(), preferences_of_viewer()),
        ffmpeg=args.ffmpeg, ffprobe=args.ffprobe,
    )  # fmt: skip
    print(json.dumps({"burned": str(output), "music": report}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
