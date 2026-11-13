"""A short vertical clip of a two-character delivery that fills the 9:16 screen with both characters
side by side (user, 2026-11-14: 画面占有率が高い縦クリップ; both characters and both faces always on
screen, no speaker-follow, no top/bottom split).

A two-character delivery (``replay.multi_speaker_follow`` with ``panels``) shows its characters in
a band at the bottom under blurred backdrop for the caption rows. The clip drops the backdrop: each
character fills one column of the canvas at the source's full height, from a window that pans with
her face. As in the delivery's panels (``multi_speaker_still.panel_masks``) the columns overlap by
``OVERLAP`` canvas pixels, the right one fading in across it, so the seam is soft; each face keeps
to the clear part of its column. The windows are upscaled by AI (``replay.face_columns_sr``, on the
Neural Engine and the GPU at once) rather than stretched (user, 2026-11-14: 拡大の粗さを補正).

The windows follow Vision faces found on every frame of the range (``faces``, kept beside the
config). Frames without a face take the faces before and after (interpolated); the path is eased
by a ``SMOOTH``-frame moving average while it stays inside the corridor every seen face allows.

The captions are the delivery's titles that start in the range, moved to the clip's clock and
centred at ``captionTop``, without icons (the picture shows who speaks); ``splits`` gives a
title's later part to another speaker where the diarization heard her start. They are live: the
plan is written beside the clip and nothing is burned.

The config (``edits/<clip folder>/face-columns.json``)::

    {"version": 1, "delivery": DELIVERY.mp4, "source": SOURCE.mp4, "sound": DELIVERED.wav,
     "range": [FIRST, END], "sourceOffset": S, "sideSplit": X, "captionTop": Y,
     "splits": [{"frame": F, "at": TEXT, "speaker": ID}], "root": DELIVERIES, "folder": NAME}

``range`` is in delivery frames inside one kept span, where the source time is the delivery's plus
``sourceOffset``. ``sideSplit`` is a source x between the two faces. The clip is
``ROOT/FOLDER/delivery/<delivery stamp>_JST_FOLDER-review.mp4``.

    python -m replay.face_columns_clip faces CONFIG NATIVE
    python -m replay.face_columns_clip render CONFIG [--replace]
"""

import argparse
import json
import math
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from replay import caption_plan
from replay.core import ReplayError
from replay.recordings import record

VERSION = 1
CANVAS = (1080, 1920)
MIN_FACE = 120  # source px: smaller boxes are faces in a card or the chat, not a character
DETECT_BATCH = 8  # video_head_detect's most frames a request
CONFIG_KEYS = frozenset({
    "version", "delivery", "source", "sound", "range", "sourceOffset", "sideSplit", "captionTop",
    "splits", "root", "folder",
})  # fmt: skip
SPLIT_KEYS = frozenset({"frame", "at", "speaker"})
PAIR = 2  # a range's [first, end]
BOX_LENGTH = 4  # a face's [x, y, width, height]
RATE = 30
PANEL = 580  # canvas px per column, as the delivery's panels
OVERLAP = 2 * PANEL - CANVAS[0]
SOURCE_HEIGHT = 1080
COLUMN = round(PANEL * SOURCE_HEIGHT / CANVAS[1])  # source px per window
SCALE = CANVAS[1] / SOURCE_HEIGHT
# The part of each window clear of the overlap, in source px from the window's left edge.
CLEAR = {"left": (0.0, (PANEL - OVERLAP) / SCALE), "right": (OVERLAP / SCALE, float(COLUMN))}
SIDES = ("left", "right")
SMOOTH = 15  # frames
SMOOTH_ROUNDS = 40  # ease, then keep to the corridor, this many times
FADE = 0.03  # s of audio fade at each end
PADDING, EM_ASCENT = 24.0, 1.16  # CaptionPlacement's, to turn a block top into the plan's y
EDITS = {"version": 1, "titles": [], "offsetX": 0, "offsetY": 0, "spacing": 0, "icons": {},
         "typeOn": False, "safeLeftPercent": 7.5, "safeRightPercent": 7.5}  # fmt: skip
FACES_SUFFIX = ".faces.json"
JOB_SUFFIX = ".sr-job.json"
# The upscaler's environment: --extra coreml-extraction --extra ctc-alignment (coremltools, torch).
SR_PYTHON = Path("edits/.venv-face-sr/bin/python")
SR_MODEL = Path("edits/models/realesr-animevideov3/realesr-animevideov3.pth")

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Split:
    frame: int
    at: str
    speaker: str


@dataclass(frozen=True)
class Config:
    path: Path
    delivery: Path
    source: Path
    sound: Path
    first: int
    end: int
    source_offset: float
    side_split: float
    caption_top: float
    splits: tuple[Split, ...]
    root: Path
    folder: str

    @property
    def frames(self) -> int:
        return self.end - self.first

    @property
    def faces(self) -> Path:
        return self.path.with_suffix(FACES_SUFFIX)

    @property
    def movie(self) -> Path:
        stamp, separator, _ = self.delivery.name.partition("_JST_")
        if not separator:
            raise ReplayError("The delivery's name starts <stamp>_JST_")
        name = f"{stamp}_JST_{self.folder}-review.mp4"
        return self.root / self.folder / "delivery" / name


def number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ReplayError(f"{name} is a number")
    return float(value)


def integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayError(f"{name} is a whole number")
    return value


def text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ReplayError(f"{name} is text")
    return value


def absolute(value: object, name: str) -> Path:
    path = Path(text(value, name))
    if not path.is_absolute():
        raise ReplayError(f"{name} is an absolute path")
    return path


def split_of(value: object) -> Split:
    item = record(value)
    if set(item) != SPLIT_KEYS:
        raise ReplayError(f"A split has exactly {', '.join(sorted(SPLIT_KEYS))}")
    return Split(integer(item["frame"], "A split's frame"), text(item["at"], "A split's at"),
                 text(item["speaker"], "A split's speaker"))  # fmt: skip


def load(path: Path) -> Config:
    """The validated config at ``path``."""
    try:
        raw = record(json.loads(path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as error:
        raise ReplayError(f"Unreadable config {path}") from error
    if set(raw) != CONFIG_KEYS or raw["version"] != VERSION:
        raise ReplayError(
            f"A face-columns config is version 1 with {', '.join(sorted(CONFIG_KEYS))}"
        )
    span = raw["range"]
    if not isinstance(span, list) or len(span) != PAIR:
        raise ReplayError("range is [first, end] in delivery frames")
    first, end = integer(span[0], "range's first"), integer(span[1], "range's end")
    splits = raw["splits"]
    if first < 0 or end <= first or not isinstance(splits, list):
        raise ReplayError("range runs forward from frame 0 or later, splits is a list")
    folder = text(raw["folder"], "folder")
    if not folder.isascii() or "/" in folder:
        raise ReplayError("folder is one ASCII folder name")
    return Config(
        path=path, delivery=absolute(raw["delivery"], "delivery"),
        source=absolute(raw["source"], "source"), sound=absolute(raw["sound"], "sound"),
        first=first, end=end, source_offset=number(raw["sourceOffset"], "sourceOffset"),
        side_split=number(raw["sideSplit"], "sideSplit"),
        caption_top=number(raw["captionTop"], "captionTop"),
        splits=tuple(split_of(item) for item in splits), root=absolute(raw["root"], "root"),
        folder=folder,
    )  # fmt: skip


def frames_of(title: dict[str, object]) -> list[int]:
    found = title["graphemeFrames"]
    if not isinstance(found, list):
        raise ReplayError("A title's graphemeFrames is a list")
    return [integer(item, "A grapheme frame") for item in found]


def split_title(title: dict[str, object], split: Split, style: object) -> list[dict[str, object]]:
    """``title`` cut where ``split.at`` starts: the part before it keeps the speaker, the rest
    (lines joined) goes to ``split.speaker`` with ``style`` from ``split.frame``."""
    whole = text(title["text"], "A title's text")
    frames = frames_of(title)
    at = whole.find(split.at)
    if at <= 0:
        raise ReplayError(f"{split.at!r} does not follow other text in {whole!r}")
    head = whole[:at].rstrip("\n")
    tail = [(letter, frame) for letter, frame in zip(whole[at:], frames[at:], strict=True)
            if letter != "\n"]  # fmt: skip
    later = {**title, "text": "".join(letter for letter, _ in tail), "startFrame": split.frame,
             "speaker": split.speaker, "graphemeFrames": [frame for _, frame in tail]}  # fmt: skip
    if style is None:
        later.pop("style", None)
    else:
        later["style"] = style
    return [{**title, "text": head, "endFrame": split.frame,
             "graphemeFrames": frames[: len(head)]}, later]  # fmt: skip


def speaker_style(titles: Sequence[dict[str, object]], speaker: str) -> object:
    """The style of ``speaker``'s first title (her keyline), or None for the plan's."""
    return next((title.get("style") for title in titles if title.get("speaker") == speaker), None)


def chosen_titles(plan: dict[str, object], config: Config) -> list[dict[str, object]]:
    """The plan's titles starting in the range, each split applied, on the delivery clock."""
    found = plan["titles"]
    if not isinstance(found, list):
        raise ReplayError("A plan's titles is a list")
    titles = [record(item) for item in found]
    inside = [t for t in titles if config.first <= integer(t["startFrame"], "start") < config.end]
    result: list[dict[str, object]] = []
    for title in inside:
        start, end = integer(title["startFrame"], "start"), integer(title["endFrame"], "end")
        split = next((s for s in config.splits if start < s.frame < end), None)
        result += (
            [title]
            if split is None
            else split_title(title, split, speaker_style(inside, split.speaker))
        )
    unused = [s for s in config.splits
              if not any(item["startFrame"] == s.frame for item in result)]  # fmt: skip
    if unused:
        raise ReplayError(f"No title in the range holds the split at frame {unused[0].frame}")
    return result


def clip_plan(plan: dict[str, object], config: Config) -> dict[str, object]:
    """The validated plan of the clip: the chosen titles on its clock, centred at ``captionTop``,
    the speakers without icons."""
    style = record(plan["style"])
    height = number(plan["height"], "height")
    titles = []
    for title in chosen_titles(plan, config):
        size = number(record(title.get("style", style))["fontSize"], "fontSize")
        moved = {key: value for key, value in title.items() if key != "alignment"}
        moved.update(
            x=0.0,
            y=height / 2 - config.caption_top - PADDING - EM_ASCENT * size,
            startFrame=integer(title["startFrame"], "start") - config.first,
            endFrame=min(integer(title["endFrame"], "end"), config.end) - config.first,
            graphemeFrames=[min(f, config.end - 1) - config.first for f in frames_of(title)],
        )
        titles.append(moved)
    speakers = plan.get("speakers")
    if not isinstance(speakers, list):
        raise ReplayError("A two-character delivery's plan has speakers")
    bare = [{**{key: value for key, value in record(item).items()
                if key not in ("icon", "iconSha256", "iconBox")}, "laneX": 0.0}
            for item in speakers]  # fmt: skip
    kept = {key: value for key, value in plan.items() if key not in ("titles", "speakers")}
    return caption_plan.validate({**kept, "movie": config.movie.name, "frames": config.frames,
                                  "titles": titles, "speakers": bare})  # fmt: skip


def side_boxes(samples: Sequence[object], side: str, split: float) -> list[Box | None]:
    """Each sample's face of the character on ``side`` of ``split`` (at least MIN_FACE wide)."""
    found: list[Box | None] = []
    for sample in samples:
        faces = record(sample).get("faces")
        if not isinstance(faces, list):
            raise ReplayError("A face sample holds a face list")
        boxes = [tuple(number(v, "A face box") for v in face) for face in faces
                 if isinstance(face, list) and len(face) == BOX_LENGTH]  # fmt: skip
        own = [box for box in boxes if box[2] >= MIN_FACE
               and (box[0] + box[2] / 2 < split) == (side == "left")]  # fmt: skip
        found.append((own[0][0], own[0][1], own[0][2], own[0][3]) if own else None)
    return found


def window_path(boxes: Sequence[Box | None], side: str, width: float) -> list[int]:
    """Each frame's window left edge: the face centred in the column's clear part, gaps
    interpolated, eased inside the corridor each seen face allows, kept in the source."""
    seen = [index for index, box in enumerate(boxes) if box is not None]
    if not seen:
        raise ReplayError(f"No {side} face in the range")
    low, high = CLEAR[side]
    centres = [box[0] + box[2] / 2 - (low + high) / 2 for box in boxes if box is not None]
    path = np.interp(np.arange(len(boxes)), seen, centres)
    floor = np.array([-math.inf if box is None else box[0] + box[2] - high for box in boxes])
    ceiling = np.array([math.inf if box is None else box[0] - low for box in boxes])
    kernel = np.ones(SMOOTH) / SMOOTH
    for _ in range(SMOOTH_ROUNDS):
        path = np.clip(path, floor, ceiling)
        path = np.convolve(np.pad(path, SMOOTH // 2, mode="edge"), kernel, mode="valid")
    whole = np.clip(np.round(path), np.ceil(floor), np.floor(ceiling))
    return [int(value) for value in np.clip(whole, 0, width - COLUMN)]


def sr_job(
    config: Config, paths: dict[str, list[int]], width: int, checkout: Path
) -> dict[str, object]:
    """What ``replay.face_columns_sr`` upscales: the windows' source frames and their places."""
    return {
        "source": str(config.source), "start": round(config.first / RATE + config.source_offset, 3),
        "frames": config.frames, "sourceSize": [width, SOURCE_HEIGHT], "column": COLUMN,
        "panel": [PANEL, CANVAS[1]], "canvasWidth": CANVAS[0], "model": str(checkout / SR_MODEL),
        "windows": paths,
    }  # fmt: skip


def srt(titles: Sequence[dict[str, object]]) -> str:
    """The clip's transcript, one cue per title as ``[speaker] text``."""

    def stamp(frame: int) -> str:
        ms = round(frame * 1000 / RATE)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    return "".join(
        f"{index}\n{stamp(integer(t['startFrame'], 'start'))} --> "
        f"{stamp(integer(t['endFrame'], 'end'))}\n[{t['speaker']}] "
        f"{text(t['text'], 'text').replace(chr(10), '')}\n\n"
        for index, t in enumerate(titles, 1)
    )


def render_command(config: Config, output: Path) -> list[str]:
    """The encoder of the upscaled canvas frames (rgb24 on stdin) with the clip's sound."""
    start, seconds = config.first / RATE, config.frames / RATE
    sound = f"[1:a]afade=t=in:d={FADE},afade=t=out:st={seconds - FADE:.3f}:d={FADE}[s]"
    return [
        "ffmpeg", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{CANVAS[0]}x{CANVAS[1]}", "-r", str(RATE), "-i", "pipe:0",
        "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(config.sound),
        "-filter_complex", f"[0:v]setsar=1,format=yuv420p[v];{sound}", "-map", "[v]",
        "-map", "[s]", "-frames:v", str(config.frames), "-c:v", "libx264", "-profile:v", "high",
        # medium: the same SSIM as slow on this footage (0.99339 vs 0.99348), a third faster
        "-crf", "16", "-preset", "medium", "-c:a", "aac", "-b:a", "256k", "-ar", "44100",
        "-movflags", "+faststart", str(output),
    ]  # fmt: skip


def encode(config: Config, job: Path, output: Path) -> None:
    """The upscaler's frames piped into the encoder."""
    checkout = Path.cwd().resolve()
    upscale = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr", str(job)]
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    with subprocess.Popen(upscale, stdout=subprocess.PIPE, env=environment,
                          stdin=subprocess.DEVNULL) as upscaler:  # fmt: skip
        encoder = subprocess.run(render_command(config, output), stdin=upscaler.stdout, check=False)
    if upscaler.returncode or encoder.returncode:
        raise ReplayError(f"Upscaling ({upscaler.returncode}) or encoding "
                          f"({encoder.returncode}) failed")  # fmt: skip


def face_samples(config: Config) -> list[object]:
    try:
        found = json.loads(config.faces.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ReplayError(f"Find the faces first: {config.faces} is missing") from error
    if not isinstance(found, list) or len(found) != config.frames:
        raise ReplayError("The faces hold one sample per clip frame")
    return found


def detect(source: Path, native: str, times: Sequence[float], work: Path) -> list[object]:
    """Vision's face boxes ``[x, y, width, height]`` (top-left source px) at each time."""
    # shortcut: repeats multi_speaker_follow.detect, which is not committed yet; reuse it once it is
    request = work / "faces-request.json"
    found: list[object] = []
    for first in range(0, len(times), DETECT_BATCH):
        chunk = times[first : first + DETECT_BATCH]
        request.write_text(json.dumps({"path": str(source.resolve()), "samples": [
            {"timeSeconds": at} for at in chunk]}), encoding="utf-8")  # fmt: skip
        result = subprocess.run(
            [native, "measure-media", "video_head_detect", str(request.resolve())],
            capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or len(rows) != len(chunk):
            raise ReplayError("The face detector returned a different number of frames")
        for at, row in zip(chunk, rows, strict=True):
            faces = record(row).get("faces")
            if not isinstance(faces, list):
                raise ReplayError("The face detector returned no face list")
            found.append({"t": at, "faces": [
                [round(number(record(face)[key], "A face box"), 1)
                 for key in ("x", "y", "width", "height")] for face in faces]})  # fmt: skip
    request.unlink(missing_ok=True)
    return found


def find_faces(config: Config, native: str) -> Path:
    """Vision faces at the middle of every clip frame, written beside the config."""
    times = [round(config.source_offset + (config.first + index + 0.5) / RATE, 4)
             for index in range(config.frames)]  # fmt: skip
    found = detect(config.source, native, times, config.path.parent)
    config.faces.write_text(json.dumps(found) + "\n", encoding="utf-8")
    return config.faces


def render(config: Config, *, replace: bool) -> Path:
    """The clip movie, its caption plan, transcript and speakers, and default caption edits
    (kept when the Viewer already saved some)."""
    movie = config.movie
    if movie.exists() and not replace:
        raise ReplayError(f"{movie} exists; pass --replace to make it again")
    samples = face_samples(config)
    width = 1920  # shortcut: assumes a 1920 x 1080 source, probe it when another size comes
    paths = {side: window_path(side_boxes(samples, side, config.side_split), side, float(width))
             for side in SIDES}  # fmt: skip
    plan = clip_plan(record(json.loads(config.delivery.with_suffix(".captions.json").read_text(
        encoding="utf-8"))), config)  # fmt: skip
    movie.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    job = config.path.with_name(config.path.stem + JOB_SUFFIX)
    job.write_text(json.dumps(sr_job(config, paths, width, Path.cwd().resolve())) + "\n",
                   encoding="utf-8")  # fmt: skip
    partial = movie.with_name(f"partial-{movie.name}")
    partial.unlink(missing_ok=True)
    encode(config, job, partial)
    partial.replace(movie)
    stem = movie.with_suffix("")
    stem.with_suffix(".captions.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    edits = movie.with_name(f"{stem.name}.caption-edits.json")
    if not edits.exists():
        edits.write_text(json.dumps(EDITS, indent=2) + "\n", encoding="utf-8")
    titles = plan["titles"]
    if not isinstance(titles, list):
        raise ReplayError("The clip plan's titles is a list")
    stem.with_suffix(".srt").write_text(srt([record(t) for t in titles]), encoding="utf-8")
    speakers = config.delivery.with_suffix(".srt.speakers.json")
    stem.with_suffix(".srt.speakers.json").write_bytes(speakers.read_bytes())
    return movie


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.face_columns_clip")
    commands_ = parser.add_subparsers(dest="command", required=True)
    faces = commands_.add_parser("faces")
    faces.add_argument("config", type=Path)
    faces.add_argument("native")
    made = commands_.add_parser("render")
    made.add_argument("config", type=Path)
    made.add_argument("--replace", action="store_true")
    arguments = parser.parse_args(argv)
    config = load(arguments.config)
    if arguments.command == "faces":
        print(find_faces(config, arguments.native))
    else:
        print(render(config, replace=arguments.replace))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
