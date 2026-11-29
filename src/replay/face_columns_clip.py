"""A vertical movie of a two-character delivery that fills the 9:16 screen with both characters
side by side (user, 2026-11-14: 画面占有率が高い縦クリップ; both characters and both faces always on
screen, no speaker-follow, no top/bottom split): a short clip, a clip of several joined ranges,
or the whole delivery.

A two-character delivery (``replay.multi_speaker_follow`` with ``panels``) shows its characters in
a band at the bottom under blurred backdrop for the caption rows. This movie drops the backdrop:
each character fills one column of the canvas at the source's full height, from a window that
pans with her face. As in the delivery's panels (``multi_speaker_still.panel_masks``) the columns
overlap by ``OVERLAP`` canvas pixels, the right one fading in across it, so the seam is soft;
each face keeps to the clear part of its column. The windows are upscaled by AI
(``replay.face_columns_sr``, on the Neural Engine and the GPU at once) rather than stretched
(user, 2026-11-14: 拡大の粗さを補正).

``ranges`` are delivery frames, joined in order. The delivery's kept spans (its
``.source.json``) turn them into source frames; a range crossing a cut becomes two segments.
Each segment's windows follow the Vision faces sampled in it (``faces``: ``[{"frame":
SOURCE_FRAME, "faces": [[x, y, w, h], ...]}]``, any spacing): unsampled frames take the faces
before and after (interpolated), and the path is eased by a ``SMOOTH``-frame moving average
while it stays inside the corridor every seen face allows. A segment with no face of a side
keeps its neighbour's window. ``picture`` writes a face check beside the config: how many
sampled faces stay inside the clear part of their column.

The captions are a plan's rows of captions with their speakers' icons (``multi_speaker_still``),
placed on screen (user, 2026-11-14): a title whose time meets no title of the other speaker
ends at ``captionBottom`` with its icon, alone; titles that meet keep the plan's row order (the
upper row's speaker above). A title whose faces (the sampled ones in its time) lie under it
moves above them where there is room. A title keeps its place from start to end.
The icons show only with their titles (``iconSpans`` in ``docs/caption-plan.md``). ``plan``
is on the delivery's clock (titles starting in a range) or the clip's; ``splits`` give a
title's later part to another speaker where the diarization heard her start. Nothing is
burned; ``cards`` are images over their own frames (``card CONFIG`` cuts a card the source
shows whole and fits it to the canvas: the columns cut a 16:9 card).
``plan`` also writes ``<stem>.faces.json`` (both columns' sampled faces on the canvas)
and gives the ``left``/``right`` speakers their column centre (``faceLaneX``), so the
Viewer's above-face position works on the clip (user, 2026-11-14).

The config (``edits/<folder>/face-columns.json``)::

    {"version": 2, "delivery": DELIVERY.mp4, "source": SOURCE.mp4, "faces": FACES.json,
     "plan": PLAN.captions.json, "planClock": "delivery" | "clip",
     "sound": SOUND.wav, "soundClock": "delivery" | "clip", "ranges": [[FIRST, END], ...],
     "sideSplit": X, "captionBottom": Y, "splits": [{"frame": F, "at": TEXT, "speaker": ID}],
     "cards": [{"image": PNG, "first": F, "until": FRAME, "top": Y, "width": W,
                "fade": FRAMES}, ...],
     "root": DELIVERIES, "folder": NAME}

``sideSplit`` is a source x between the two faces; ``captionBottom`` is the canvas row the
lowest captions and icons end above.
The movie is ``ROOT/FOLDER/delivery/<delivery stamp>_JST_FOLDER-review.mp4``.

    python -m replay.face_columns_clip faces CONFIG NATIVE
    python -m replay.face_columns_clip cards CONFIG  # the cards it shows, fitted for ``cards``
    python -m replay.face_columns_clip picture CONFIG [--replace]
    python -m replay.face_columns_clip plan CONFIG
    python -m replay.face_columns_clip remote CONFIG   # REPLAY_REMOTE_SSH helps a running picture
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import threading
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt

from replay import caption_faces, caption_plan, gpu_lease
from replay import face_columns_remote as remote
from replay.caption_layout_file import EM_ADVANCE, EM_ASCENT, EM_LINE_HEIGHT, PADDING
from replay.clip import apply_corrections
from replay.core import ReplayError
from replay.multi_speaker_still import write_source
from replay.recordings import record

Box = tuple[float, float, float, float]
Band = tuple[float, float]  # canvas rows: top, bottom
Segment = tuple[int, int]  # (first source frame, frames)


@dataclass(frozen=True)
class Split:
    frame: int
    at: str
    speaker: str


@dataclass(frozen=True)
class Card:
    image: Path
    first: int
    until: int
    top: int
    width: int
    fade: int


@dataclass(frozen=True)
class Config:
    path: Path
    delivery: Path
    source: Path
    faces: Path
    plan: Path
    plan_clock: str
    sound: Path
    sound_clock: str
    ranges: tuple[tuple[int, int], ...]
    side_split: float
    caption_bottom: float
    splits: tuple[Split, ...]
    cards: tuple[Card, ...]
    root: Path
    folder: str

    @property
    def frames(self) -> int:
        return sum(end - first for first, end in self.ranges)

    @property
    def recording(self) -> str:
        """The name its GPU leases go under: the config's folder."""
        return self.path.parent.name

    @property
    def movie(self) -> Path:
        stamp, separator, _ = self.delivery.name.partition("_JST_")
        if not separator:
            raise ReplayError("The delivery's name starts <stamp>_JST_")
        name = f"{stamp}_JST_{self.folder}-review.mp4"
        return self.root / self.folder / "delivery" / name


@dataclass(frozen=True)
class Part:
    index: int
    first: int  # the part's first movie frame
    frames: int
    wanted: str  # its upscaler job
    part: Path

    @property
    def job(self) -> Path:
        return self.part.with_name(f"{self.part.stem}{JOB_SUFFIX}")

    @property
    def partial(self) -> Path:
        return self.part.with_name(f"partial-{self.part.name}")

    @property
    def claim(self) -> Path:
        """Present while the remote host makes the part."""
        return self.part.with_suffix(".remote")

    @property
    def made(self) -> bool:
        """Made before (here, remotely or before an interruption) from the same job."""
        return (self.part.exists() and self.job.exists()
                and self.job.read_text(encoding="utf-8") == self.wanted)  # fmt: skip


VERSION = 2
CANVAS = (1080, 1920)
MIN_FACE = 120  # source px: smaller boxes are faces in a card or the chat, not a character
DETECT_BATCH = 8  # video_head_detect's most frames a request
FACE_EVERY = 6  # frames between face samples; the path interpolates between them
CONFIG_KEYS = frozenset({
    "version", "delivery", "source", "faces", "plan", "planClock", "sound", "soundClock",
    "ranges", "sideSplit", "captionBottom", "splits", "cards", "root", "folder",
})  # fmt: skip
CARD_KEYS = frozenset({"image", "first", "until", "top", "width", "fade"})
SPLIT_KEYS = frozenset({"frame", "at", "speaker"})
CLOCKS = frozenset({"delivery", "clip"})
PAIR = 2  # a range's [first, end]
BOX_LENGTH = 4  # a face's [x, y, width, height]
RATE = 30
CARD_SAMPLES = 2  # a second: how often the opening is looked at for a card
CARD_FADE = 15  # frames: the card's last ones fade into the columns
SAMPLE = (320, 180)  # px: the size a source frame is looked at for a card
PANEL = 580  # canvas px per column, as the delivery's panels
OVERLAP = 2 * PANEL - CANVAS[0]
# shortcut: a 1920 x 1080 source; probe it when another size comes
SOURCE_WIDTH, SOURCE_HEIGHT = 1920, 1080
COLUMN = round(PANEL * SOURCE_HEIGHT / CANVAS[1])  # source px per window
SCALE = CANVAS[1] / SOURCE_HEIGHT
# Where in a window (source px) a face may sit: clear of the other column's fade-in.
CLEAR = {"left": (0.0, (PANEL - OVERLAP) / SCALE), "right": (OVERLAP / SCALE, float(COLUMN))}
SIDES = ("left", "right")
COLUMN_LEFT = {"left": 0, "right": CANVAS[0] - PANEL}  # canvas x of each column
# Each column's centre from the canvas centre: a speaker named for a side has its face there,
# so the Viewer's above-face bands split the canvas between the columns.
FACE_LANES = {side: COLUMN_LEFT[side] + (PANEL - CANVAS[0]) / 2 for side in SIDES}
FACES_MODEL = "Apple Vision VNDetectFaceRectanglesRequest"
SMOOTH = 15  # frames
SMOOTH_ROUNDS = 40  # ease, then keep to the corridor, this many times
FADE = 0.03  # s of audio fade at each end
ROW_GAP = 16.0  # canvas px between two titles' rows, and between a title and the faces
# Frames a part: the movie is made in parts so an interruption (an SSD drop) loses one at most.
CHUNK_FRAMES = 9000
# A shorter movie still comes in this many parts (none under MIN_PART_FRAMES), so a remote host
# (REPLAY_REMOTE_SSH) shares a clip too; the plan never depends on whether one answers.
SHARED_PARTS = 4
MIN_PART_FRAMES = 900
# A part's job in the GPU leases cleanup chunks also take, here and on the remote host.
LEASE_JOB = "face-columns"
ICON_KEYS = ("icon", "iconSha256", "iconBox")
EDITS = {"version": 1, "titles": [], "offsetX": 0, "offsetY": 0, "spacing": 0, "icons": {},
         "typeOn": False, "safeLeftPercent": 7.5, "safeRightPercent": 7.5}  # fmt: skip
CHECK_SUFFIX = ".face-check.json"
JOB_SUFFIX = ".sr-job.json"
SOURCE_SUFFIX = ".source.json"
PLAN_SUFFIX = ".captions.json"
SPEAKERS_SUFFIX = ".srt.speakers.json"
# The upscaler's own environment (coremltools and torch), kept apart from the project's.
SR_PYTHON = Path("edits/.venv-face-sr/bin/python")
SR_MODEL = Path("edits/models/realesr-animevideov3/realesr-animevideov3.pth")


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


def clock(value: object, name: str) -> str:
    if value not in CLOCKS:
        raise ReplayError(f"{name} is delivery or clip")
    return str(value)


def split_of(value: object) -> Split:
    item = record(value)
    if set(item) != SPLIT_KEYS:
        raise ReplayError(f"A split has exactly {', '.join(sorted(SPLIT_KEYS))}")
    return Split(integer(item["frame"], "A split's frame"), text(item["at"], "A split's at"),
                 text(item["speaker"], "A split's speaker"))  # fmt: skip


def range_of(value: object) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != PAIR:
        raise ReplayError("A range is [first, end] in delivery frames")
    first, end = integer(value[0], "A range's first"), integer(value[1], "A range's end")
    if first < 0 or end <= first:
        raise ReplayError("A range runs forward from frame 0 or later")
    return first, end


def card_of(value: object) -> Card:
    item = record(value)
    if set(item) != CARD_KEYS:
        raise ReplayError(f"A card has exactly {', '.join(sorted(CARD_KEYS))}")
    card = Card(image=absolute(item["image"], "The card's image"),
                **{key: integer(item[key], f"The card's {key}")
                   for key in ("first", "until", "top", "width", "fade")})  # fmt: skip
    if not 0 < card.fade <= card.until - card.first:
        raise ReplayError("The card fades out inside the frames it shows")
    if not 0 <= card.top < CANVAS[1]:
        raise ReplayError("The card's top is on the canvas")
    return card


def cards_of(value: object) -> tuple[Card, ...]:
    """The config's cards, each over its own frames of the clip."""
    if not isinstance(value, list):
        raise ReplayError("cards is a list of card records")
    cards = tuple(card_of(item) for item in value)
    spans = sorted((card.first, card.until) for card in cards)
    if any(later[0] < earlier[1] for earlier, later in zip(spans, spans[1:], strict=False)):
        raise ReplayError("Cards do not overlap")
    return cards


def longest_run(flags: npt.NDArray[np.bool_]) -> tuple[int, int]:
    """The first and end of the longest run of true flags."""
    best = (0, 0)
    start: int | None = None
    for index, on in enumerate([*flags, False]):
        if on and start is None:
            start = index
        elif not on and start is not None:
            if index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    return best


def sheet_box(pixels: npt.NDArray[np.uint8]) -> tuple[int, int, int, int] | None:
    """The card's box in one frame (left, top, right, bottom) or ``None``: a wide, tall block of
    flat, colourless pixels. The chat is a narrow column, white clothes are patchy."""
    height, width = pixels.shape[:2]
    low, high = pixels.min(axis=2).astype(int), pixels.max(axis=2).astype(int)
    sheet = (low > 205) & (high - low < 22)
    left, right = longest_run(sheet.sum(axis=0) > 0.35 * height)
    if right - left < 0.25 * width:
        return None
    block = sheet[:, left:right]  # its rows: the card's text leaves gaps across the whole width
    top, bottom = longest_run(block.sum(axis=1) > 0.5 * (right - left))
    if bottom - top < 0.4 * height or block[top:bottom].mean() < 0.85:
        return None
    return left, top, right, bottom


def card_spans(boxes: Sequence[tuple[int, int, int, int] | None],
               frames: int) -> list[tuple[int, int]]:  # fmt: skip
    """The clip frames each card shows in: a run of samples that see one."""
    step = RATE // CARD_SAMPLES
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for index, box in enumerate([*boxes, None]):
        if box is not None and start is None:
            start = index * step
        elif box is None and start is not None:
            spans.append((start, min(index * step, frames)))
            start = None
    return [(first, end) for first, end in spans if end > first]


def source_first_frame(config: Config) -> int:
    """The source frame the clip opens on."""
    segments = source_segments(config.ranges, kept_spans(config.delivery))
    return segments[0][0]


def card_boxes(config: Config) -> list[tuple[int, int, int, int] | None]:
    """Each ``CARD_SAMPLES``-a-second look at the clip's source: the card it shows, or none.

    Read as a stream: two hours of samples do not fit in memory."""
    first = source_first_frame(config)
    size = SAMPLE[0] * SAMPLE[1] * 3
    boxes: list[tuple[int, int, int, int] | None] = []
    with subprocess.Popen(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{first / RATE:.6f}",
         "-i", str(config.source), "-t", f"{config.frames / RATE:.6f}",
         "-vf", f"fps={CARD_SAMPLES},scale={SAMPLE[0]}:{SAMPLE[1]}",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE,
    ) as reader:  # fmt: skip
        assert reader.stdout is not None
        while len(raw := reader.stdout.read(size)) == size:
            boxes.append(sheet_box(np.frombuffer(raw, np.uint8).reshape(SAMPLE[1], SAMPLE[0], 3)))
    return boxes


def card_image(config: Config, clip_frame: int, box: tuple[int, int, int, int]) -> Path:
    """The card of one clip frame cut out whole and fitted into the canvas, beside the config."""
    # shortcut: the clip is one continuous run of the source, as card_boxes reads it
    second = (source_first_frame(config) + clip_frame) / RATE
    left, top, right, bottom = box
    scale = min(CANVAS[0] / (right - left), CANVAS[1] / (bottom - top))
    size = (int((right - left) * scale), int((bottom - top) * scale))
    image = config.path.with_name(f"{config.path.stem}.card{clip_frame}.png")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{second:.6f}",
         "-i", str(config.source), "-frames:v", "1", "-vf",
         f"crop={right - left}:{bottom - top}:{left}:{top},"
         f"scale={size[0]}:{size[1]}:flags=lanczos,"
         f"pad={CANVAS[0]}:{CANVAS[1]}:(ow-iw)/2:(oh-ih)/2:color=black",
         str(image)],
        check=True,
    )  # fmt: skip
    return image


def full_box(config: Config, clip_frame: int) -> tuple[int, int, int, int]:
    """The card's box in the source's own pixels at one clip frame."""
    # shortcut: the clip is one continuous run of the source, as card_boxes reads it
    second = (source_first_frame(config) + clip_frame) / RATE
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{second:.6f}", "-i", str(config.source),
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    frame = np.frombuffer(raw, np.uint8).reshape(SOURCE_HEIGHT, SOURCE_WIDTH, 3)
    box = sheet_box(frame)
    if box is None:
        raise ReplayError("The card is gone at its first frame")
    return box


def fit_cards(config: Config) -> str:
    """Write each card of the clip whole on the canvas beside the config and print the ``cards``
    entry that shows them: a 16:9 source's cards are cut by the columns (user, 2026-11-19)."""
    spans = card_spans(card_boxes(config), config.frames)
    if not spans:
        raise ReplayError("The clip shows no card")
    entries = []
    for first, end in spans:
        image = card_image(config, first, full_box(config, first))
        entries.append({"image": str(image), "first": first, "until": end, "top": 0,
                        "width": CANVAS[0], "fade": min(CARD_FADE, end - first)})  # fmt: skip
    return json.dumps(entries, indent=1)


def load(path: Path) -> Config:
    """The validated config at ``path``."""
    try:
        raw = record(json.loads(path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as error:
        raise ReplayError(f"Unreadable config {path}") from error
    legacy = raw.pop("card", None)  # a single card at the clip's opening, before cards
    if "cards" not in raw:
        raw["cards"] = [] if legacy is None else [legacy]
    if set(raw) != CONFIG_KEYS or raw["version"] != VERSION:
        raise ReplayError(
            f"A face-columns config is version 2 with {', '.join(sorted(CONFIG_KEYS))}"
        )
    ranges, splits = raw["ranges"], raw["splits"]
    if not isinstance(ranges, list) or not ranges or not isinstance(splits, list):
        raise ReplayError("ranges is a list of [first, end], splits is a list")
    folder = text(raw["folder"], "folder")
    if not folder.isascii() or "/" in folder:
        raise ReplayError("folder is one ASCII folder name")
    return Config(
        path=path, delivery=absolute(raw["delivery"], "delivery"),
        source=absolute(raw["source"], "source"), faces=absolute(raw["faces"], "faces"),
        plan=absolute(raw["plan"], "plan"), plan_clock=clock(raw["planClock"], "planClock"),
        sound=absolute(raw["sound"], "sound"), sound_clock=clock(raw["soundClock"], "soundClock"),
        ranges=tuple(range_of(item) for item in ranges),
        side_split=number(raw["sideSplit"], "sideSplit"),
        caption_bottom=number(raw["captionBottom"], "captionBottom"),
        splits=tuple(split_of(item) for item in splits), cards=cards_of(raw["cards"]),
        root=absolute(raw["root"], "root"), folder=folder,
    )  # fmt: skip


def kept_spans(delivery: Path) -> list[Segment]:
    """The delivery's kept source spans as (first source frame, frames), in delivery order."""
    found = record(json.loads(delivery.with_suffix(SOURCE_SUFFIX).read_text(encoding="utf-8")))
    kept = found.get("kept")
    if not isinstance(kept, list):
        raise ReplayError("The delivery's source record keeps a list of spans")
    spans = []
    for item in kept:
        if not isinstance(item, list) or len(item) != PAIR:
            raise ReplayError("A kept span is [start, end] in source seconds")
        first = round(number(item[0], "A kept start") * RATE)
        end = round(number(item[1], "A kept end") * RATE)
        if end > first:
            spans.append((first, end - first))
    return spans


def source_segments(ranges: Sequence[tuple[int, int]], spans: Sequence[Segment]) -> list[Segment]:
    """The source frames of the delivery ``ranges``, split where a kept span ends."""
    segments: list[Segment] = []
    for first, end in ranges:
        at = 0  # the delivery frame the span starts at
        for source, count in spans:
            low, high = max(first, at), min(end, at + count)
            if low < high:
                segments.append((source + low - at, high - low))
            at += count
        if end > at:
            raise ReplayError(f"The range [{first}, {end}) runs past the delivery's {at} frames")
    return segments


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


def on_clip_clock(titles: Sequence[dict[str, object]], config: Config) -> list[dict[str, object]]:
    """The titles starting in a range, moved to the clip's clock and cut at the range's end."""
    if config.plan_clock == "clip":
        ranges, shifts = [(0, config.frames)], [0]
    else:
        ranges = list(config.ranges)
        starts = np.cumsum([0] + [end - first for first, end in ranges[:-1]])
        shifts = [int(start) - first for start, (first, _) in zip(starts, ranges, strict=True)]
    moved = []
    for (first, end), shift in zip(ranges, shifts, strict=True):
        for title in titles:
            if first <= integer(title["startFrame"], "start") < end:
                moved.append({**title, "startFrame": integer(title["startFrame"], "start") + shift,
                              "endFrame": min(integer(title["endFrame"], "end"), end) + shift,
                              "graphemeFrames": [min(f, end - 1) + shift
                                                 for f in frames_of(title)]})  # fmt: skip
    return moved


def chosen_titles(plan: dict[str, object], config: Config) -> list[dict[str, object]]:
    """The plan's titles in the ranges, each split applied (splits on the plan's clock), on the
    clip's clock."""
    found = plan["titles"]
    if not isinstance(found, list):
        raise ReplayError("A plan's titles is a list")
    titles = [record(item) for item in found]
    result: list[dict[str, object]] = []
    for title in titles:
        start, end = integer(title["startFrame"], "start"), integer(title["endFrame"], "end")
        split = next((s for s in config.splits if start < s.frame < end), None)
        result += (
            [title]
            if split is None
            else split_title(title, split, speaker_style(titles, split.speaker))
        )
    unused = [s for s in config.splits
              if not any(item["startFrame"] == s.frame for item in result)]  # fmt: skip
    if unused:
        raise ReplayError(f"No title holds the split at frame {unused[0].frame}")
    return on_clip_clock(result, config)


def icon_box(speaker: dict[str, object]) -> list[int]:
    found = speaker.get("iconBox")
    if not isinstance(found, list) or len(found) != BOX_LENGTH:
        raise ReplayError(f"Speaker {speaker.get('id')} has no icon box: the plan has no rows")
    return [integer(value, "An icon box value") for value in found]


def face_bands(segments: Sequence[Segment], samples: dict[int, object]) -> list[Band | None]:
    """Each movie frame's sampled faces (both characters, at least MIN_FACE wide) as the canvas
    rows they cover, top and bottom; None where no frame was sampled or no face was found."""
    bands: list[Band | None] = []
    for first, count in segments:
        for frame in range(first, first + count):
            boxes = large_faces(samples[frame]) if frame in samples else []
            bands.append(
                (
                    min(box[1] for box in boxes) * SCALE,
                    max(box[1] + box[3] for box in boxes) * SCALE,
                )
                if boxes
                else None
            )
    return bands


def row_shape(title: dict[str, object], style: dict[str, object], lift: float,
              icon: int) -> tuple[float, float]:  # fmt: skip
    """How far above and below its icon's top a title with its icon reaches (canvas px), its
    text box starting ``lift`` above the icon's top."""
    size = number(record(title.get("style", style))["fontSize"], "fontSize")
    lines = text(title["text"], "A title's text").count("\n") + 1
    tall = 2 * PADDING + (EM_LINE_HEIGHT + (lines - 1) * EM_ADVANCE) * size
    return max(lift, 0.0), max(float(icon), tall - lift)


def slotted(titles: Sequence[dict[str, object]], boxes: dict[str, list[int]],
            style: dict[str, object], bands: Sequence[Band | None],
            bottom: float) -> list[dict[str, object]]:  # fmt: skip
    """Each title with its icon placed on screen (user, 2026-11-14): alone, it ends at
    ``bottom``; meeting the other speaker's titles it keeps the rows' order (the upper row's
    speaker above her, the other at ``bottom``). Where its time's faces lie under it, it moves
    above them when there is room. A title takes its speaker's row geometry (her titles' most
    common y), so a part split off to her lands right."""
    order = sorted(boxes, key=lambda speaker: boxes[speaker][1])
    found = Counter((str(t.get("speaker")), number(t["y"], "y")) for t in titles)
    rows = {speaker: max((count, y) for (who, y), count in found.items() if who == speaker)[1]
            for speaker in {who for who, _ in found}}  # fmt: skip
    spans = [(integer(t["startFrame"], "start"), integer(t["endFrame"], "end"),
              str(t.get("speaker"))) for t in titles]  # fmt: skip
    lifts: dict[str, float] = {}
    shapes = []
    for (_, _, speaker), title in zip(spans, titles, strict=True):
        if speaker not in boxes:
            raise ReplayError(f"Title {title['text']!r} has no speaker with an icon")
        size = number(record(title.get("style", style))["fontSize"], "fontSize")
        box_top = CANVAS[1] / 2 - rows[speaker] - PADDING - EM_ASCENT * size
        lifts.setdefault(speaker, boxes[speaker][1] - box_top)
        shapes.append(row_shape(title, style, lifts[speaker], boxes[speaker][3]))
    tops = [bottom - below for _, below in shapes]  # every title first as if alone
    for index, ((start, end, speaker), (above, below)) in enumerate(zip(spans, shapes,
                                                                         strict=True)):  # fmt: skip
        met = [k for k, (first, last, other) in enumerate(spans)
               if other != speaker and first < end and start < last]  # fmt: skip
        upper = bool(met) and order.index(speaker) < order.index(spans[met[0]][2])
        if upper:
            tops[index] = min(tops[k] - shapes[k][0] for k in met) - ROW_GAP - below
        seen = [band for band in bands[start:end] if band is not None]
        if not seen or (not upper and met):
            continue
        face_top, face_bottom = min(b[0] for b in seen), max(b[1] for b in seen)
        if tops[index] - above < face_bottom and face_top < tops[index] + below:
            lifted = face_top - ROW_GAP - below
            if lifted - above >= CANVAS[1] - bottom:
                tops[index] = lifted
    placed = []
    for (_, _, speaker), title, top in zip(spans, titles, tops, strict=True):
        x, y, width, height = boxes[speaker]
        # the text moves with its icon, from the speaker's row (y counts up, the canvas down)
        placed.append({**title, "y": rows[speaker] - (round(top) - y),
                       "icon": [x, round(top), width, height]})  # fmt: skip
    return placed


def icon_spans(titles: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    """The slotted titles' icons: one span per run of a speaker's titles in one box that follow
    on without a gap."""
    spans: list[dict[str, object]] = []
    for title in titles:
        start, end = integer(title["startFrame"], "start"), integer(title["endFrame"], "end")
        last = next((span for span in reversed(spans) if span["speaker"] == title["speaker"]),
                    None)  # fmt: skip
        if last is not None and last["box"] == title["icon"] and last["endFrame"] == start:
            last["endFrame"] = end
        else:
            spans.append({"speaker": title["speaker"], "box": title["icon"], "startFrame": start,
                          "endFrame": end})  # fmt: skip
    return spans


def clip_plan(plan: dict[str, object], config: Config,
              bands: Sequence[Band | None]) -> dict[str, object]:  # fmt: skip
    """The validated plan of the clip: the chosen titles on its clock in their slots, their
    icons shown with them (``iconSpans``) instead of the speakers' own boxes."""
    speakers = plan.get("speakers")
    if not isinstance(speakers, list):
        raise ReplayError("A two-character delivery's plan has speakers")
    found = [record(item) for item in speakers]
    boxes = {str(item["id"]): icon_box(item) for item in found}
    placed = slotted(
        chosen_titles(plan, config), boxes, record(plan["style"]), bands, config.caption_bottom
    )
    titles = [{key: value for key, value in title.items() if key != "icon"} for title in placed]
    stem = config.movie.stem
    bare = [{**{key: value for key, value in item.items() if key != "iconBox"},
             "icon": f"{stem}.speaker-{item['id']}.png",
             **({caption_plan.FACE_LANE: FACE_LANES[item["id"]]} if item["id"] in SIDES else {})}
            for item in found]  # fmt: skip
    kept = {key: value for key, value in plan.items() if key not in ("titles", "speakers")}
    return caption_plan.validate({**kept, "movie": config.movie.name, "frames": config.frames,
                                  "titles": titles, "speakers": bare,
                                  caption_plan.ICON_SPANS: icon_spans(placed)})  # fmt: skip


def face_track(config: Config, segments: Sequence[Segment],
               samples: dict[int, object]) -> dict[str, object]:  # fmt: skip
    """Every sampled movie frame's two characters' faces where the columns show them on the
    canvas: a version-2 face track (``replay.caption_faces``)."""
    paths = {side: side_paths(segments, samples, side, config)[0] for side in SIDES}
    sources = [frame for first, count in segments for frame in range(first, first + count)]
    rows = [{"frame": frame, "boxes": [canvas_box(box, side, paths[side][frame])
                                       for side in SIDES
                                       if (box := side_box(samples[source], side,
                                                           config.side_split))]}
            for frame, source in enumerate(sources) if source in samples]  # fmt: skip
    return caption_faces.validate({
        "version": caption_faces.ALL_FACES_VERSION, "clock": "delivery", "rate": RATE,
        "width": CANVAS[0], "height": CANVAS[1],
        "source": {"model": FACES_MODEL, "modelSha256": "", "file": config.faces.name,
                   "sha256": caption_plan.sha256(config.faces)},
        "samples": rows})  # fmt: skip


def canvas_box(box: Box, side: str, window: int) -> dict[str, object]:
    """A source face box in its column's window as canvas pixels (Vision gives no score)."""
    return {"x": round(COLUMN_LEFT[side] + (box[0] - window) * SCALE, 2),
            "y": round(box[1] * SCALE, 2), "w": round(box[2] * SCALE, 2),
            "h": round(box[3] * SCALE, 2), "score": 1.0}  # fmt: skip


def large_faces(sample: object) -> list[Box]:
    """The sample's faces at least MIN_FACE wide."""
    faces = record(sample).get("faces")
    if not isinstance(faces, list):
        raise ReplayError("A face sample holds a face list")
    boxes = [(number(face[0], "A face box"), number(face[1], "A face box"),
              number(face[2], "A face box"), number(face[3], "A face box"))
             for face in faces if isinstance(face, list) and len(face) == BOX_LENGTH]  # fmt: skip
    return [box for box in boxes if box[2] >= MIN_FACE]


def side_box(sample: object, side: str, split: float) -> Box | None:
    """The sample's face of the character on ``side`` of ``split`` (at least MIN_FACE wide)."""
    own = [box for box in large_faces(sample)
           if (box[0] + box[2] / 2 < split) == (side == "left")]  # fmt: skip
    return (own[0][0], own[0][1], own[0][2], own[0][3]) if own else None


def window_path(boxes: Sequence[Box | None], side: str, width: float) -> list[int] | None:
    """Each frame's window left edge: the face centred in the column's clear part, gaps
    interpolated, eased inside the corridor each seen face allows, kept in the source; None
    without a face."""
    seen = [index for index, box in enumerate(boxes) if box is not None]
    if not seen:
        return None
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


def face_lookup(config: Config) -> dict[int, object]:
    try:
        found = json.loads(config.faces.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ReplayError(f"Find the faces first: {config.faces} is missing") from error
    if not isinstance(found, list):
        raise ReplayError("The faces are a list of samples")
    return {integer(record(item).get("frame"), "A sample's frame"): item for item in found}


def side_paths(segments: Sequence[Segment], samples: dict[int, object], side: str,
               config: Config) -> tuple[list[int], list[Box | None]]:  # fmt: skip
    """The side's windows over all segments (a faceless segment keeps its neighbour's), and
    each frame's sampled box."""
    boxes = [[side_box(samples[frame], side, config.side_split) if frame in samples else None
              for frame in range(first, first + count)] for first, count in segments]  # fmt: skip
    paths = [window_path(found, side, float(SOURCE_WIDTH)) for found in boxes]
    if all(path is None for path in paths):
        raise ReplayError(f"No {side} face in the ranges")
    whole: list[int] = []
    for index, ((_, count), path) in enumerate(zip(segments, paths, strict=True)):
        before = next((p[-1] for p in reversed(paths[:index]) if p is not None), None)
        after = next((p[0] for p in paths[index + 1 :] if p is not None), None)
        held = before if before is not None else after
        whole += path if path is not None else [int(held or 0)] * count
    return whole, [box for found in boxes for box in found]


def face_check(
    paths: dict[str, list[int]], boxes: dict[str, list[Box | None]]
) -> dict[str, object]:
    """Per side: sampled faces, how many keep inside their column's clear part, the worst
    overshoot (source px)."""
    report: dict[str, object] = {}
    for side in SIDES:
        low, high = CLEAR[side]
        over = [max(path + low - box[0], box[0] + box[2] - path - high, 0.0)
                for path, box in zip(paths[side], boxes[side], strict=True)
                if box is not None]  # fmt: skip
        report[side] = {"faces": len(over), "inside": sum(1 for value in over if value == 0),
                        "worstPx": round(max(over, default=0.0), 1)}  # fmt: skip
    return report


def sr_job(segments: Sequence[Segment], config: Config, paths: dict[str, list[int]],
           checkout: Path) -> dict[str, object]:  # fmt: skip
    """What ``replay.face_columns_sr`` upscales: the windows' source frames and their places.
    A segment starts half a frame early so the seek keeps its first frame."""
    return {
        "source": str(config.source),
        "segments": [[round(max(first - 0.5, 0) / RATE, 4), count] for first, count in segments],
        "sourceSize": [SOURCE_WIDTH, SOURCE_HEIGHT], "column": COLUMN,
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


def sound_graph(config: Config) -> str:
    """The clip's sound from input 1 as ``[s]``: the ranges cut and joined when the sound is on
    the delivery's clock, faded in and out."""
    seconds = config.frames / RATE
    fades = f"afade=t=in:d={FADE},afade=t=out:st={seconds - FADE:.3f}:d={FADE}[s]"
    if config.sound_clock == "clip":
        return f"[1:a]atrim=0:{seconds:.6f},{fades}"
    cut = "".join(f"[1:a]atrim={first / RATE:.6f}:{end / RATE:.6f},asetpts=PTS-STARTPTS[a{k}];"
                  for k, (first, end) in enumerate(config.ranges))  # fmt: skip
    joined = "".join(f"[a{k}]" for k in range(len(config.ranges)))
    return f"{cut}{joined}concat=n={len(config.ranges)}:v=0:a=1,{fades}"


def chunked(segments: Sequence[Segment], paths: dict[str, list[int]],
            size: int) -> list[tuple[int, list[Segment], dict[str, list[int]]]]:  # fmt: skip
    """The movie cut into parts of at most ``size`` frames: each part's first frame, its source
    segments and its windows."""
    parts: list[tuple[int, list[Segment]]] = []
    current: list[Segment] = []
    start = done = 0
    for first, count in segments:
        offset = 0
        while offset < count:
            take = min(size - (done - start), count - offset)
            current.append((first + offset, take))
            offset += take
            done += take
            if done - start == size:
                parts.append((start, current))
                current, start = [], done
    if current:
        parts.append((start, current))
    return [(first, own, {side: paths[side][first : first + sum(c for _, c in own)]
                          for side in SIDES}) for first, own in parts]  # fmt: skip


def card_overlays(config: Config, first: int, frames: int) -> tuple[list[str], str]:
    """The inputs and the graph of the cards this part shows, each fitted into the canvas over
    its own frames (a 16:9 source's card is cut by the columns)."""
    inputs: list[str] = []
    steps: list[str] = []
    label = "[0:v]"
    for shown in config.cards:
        low, high = max(shown.first, first), min(shown.until, first + frames)
        if low >= high:
            continue
        # shortcut: a card starting before this part keeps only the frames it shows here
        local, end = low - first, high - first
        fade = min(shown.fade, end - local)
        index = len(inputs) // 8 + 1
        inputs += ["-loop", "1", "-framerate", str(RATE), "-t", f"{end / RATE + 1:.3f}",
                   "-i", str(shown.image)]  # fmt: skip
        steps.append(
            # Fitted, not just widened: a card taller than the canvas below its top is shrunk.
            f"[{index}:v]scale={shown.width}:{CANVAS[1] - shown.top}:"
            "force_original_aspect_ratio=decrease:flags=lanczos,format=rgba,"
            f"fade=t=out:start_frame={max(end - local - fade, 0)}:nb_frames={fade}:"
            f"alpha=1[c{index}]"
        )
        steps.append(
            f"{label}[c{index}]overlay=x=(W-w)/2:y={shown.top}:"
            f"enable='between(n,{local},{end - 1})':eof_action=pass[o{index}]"
        )
        label = f"[o{index}]"
    return inputs, ";".join([*steps, f"{label}setsar=1,format=yuv420p[v]"])


def part_command(config: Config, first: int, frames: int, output: Path) -> list[str]:
    """The encoder of one part's upscaled canvas frames (rgb24 on stdin) with its cards."""
    card, picture = card_overlays(config, first, frames)
    return [
        "ffmpeg", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{CANVAS[0]}x{CANVAS[1]}", "-r", str(RATE), "-i", "pipe:0", *card,
        "-filter_complex", picture, "-map", "[v]", "-frames:v", str(frames),
        "-c:v", "libx264", "-profile:v", "high",
        # medium: the same SSIM as slow on this footage (0.99339 vs 0.99348), a third faster
        "-crf", "16", "-preset", "medium", str(output),
    ]  # fmt: skip


def mux_command(config: Config, listing: Path, output: Path) -> list[str]:
    """The parts joined without re-encoding, with the clip's sound."""
    return [
        "ffmpeg", "-v", "error", "-n", "-f", "concat", "-safe", "0", "-i", str(listing),
        "-i", str(config.sound), "-filter_complex", sound_graph(config), "-map", "0:v",
        "-map", "[s]", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "44100",
        "-movflags", "+faststart", str(output),
    ]  # fmt: skip


def encode(config: Config, job: Path, output: Path, *, first: int, frames: int) -> None:
    """The upscaler's frames of one part piped into the encoder."""
    checkout = Path.cwd().resolve()
    upscale = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr", str(job)]
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    with subprocess.Popen(upscale, stdout=subprocess.PIPE, env=environment,
                          stdin=subprocess.DEVNULL) as upscaler:  # fmt: skip
        encoder = subprocess.run(part_command(config, first, frames, output),
                                 stdin=upscaler.stdout, check=False)  # fmt: skip
    if upscaler.returncode or encoder.returncode:
        raise ReplayError(f"Upscaling ({upscaler.returncode}) or encoding "
                          f"({encoder.returncode}) failed")  # fmt: skip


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
    """Vision faces at every ``FACE_EVERY``-th frame of each segment and its last, at the
    frames' middles, written to ``faces``."""
    segments = source_segments(config.ranges, kept_spans(config.delivery))
    wanted = sorted(
        {
            frame
            for first, count in segments
            for frame in [*range(first, first + count, FACE_EVERY), first + count - 1]
        }
    )
    found = detect(config.source, native, [(frame + 0.5) / RATE for frame in wanted],
                   config.path.parent)  # fmt: skip
    rows = [{"frame": frame, "faces": record(row)["faces"]}
            for frame, row in zip(wanted, found, strict=True)]  # fmt: skip
    config.faces.write_text(json.dumps(rows) + "\n", encoding="utf-8")
    return config.faces


def planned(config: Config) -> tuple[list[Part], dict[str, object]]:
    """The movie's parts and its face check."""
    segments = source_segments(config.ranges, kept_spans(config.delivery))
    samples = face_lookup(config)
    found = {side: side_paths(segments, samples, side, config) for side in SIDES}
    paths = {side: found[side][0] for side in SIDES}
    check = face_check(paths, {side: found[side][1] for side in SIDES})
    folder = config.movie.with_name(f"parts-{config.movie.stem}")
    checkout = Path.cwd().resolve()
    parts = [Part(index, first, sum(count for _, count in own),
                  json.dumps(sr_job(own, config, windows, checkout)) + "\n",
                  folder / f"part-{index:04}.mp4")
             for index, (first, own, windows)
             in enumerate(chunked(segments, paths, part_size(config.frames)))]  # fmt: skip
    return parts, check


def part_size(frames: int) -> int:
    """Frames a part of a movie of ``frames``."""
    return min(CHUNK_FRAMES, max(MIN_PART_FRAMES, math.ceil(frames / SHARED_PARTS)))


def make_here(config: Config, part: Part) -> None:
    part.part.unlink(missing_ok=True)
    part.job.write_text(part.wanted, encoding="utf-8")
    part.partial.unlink(missing_ok=True)
    with gpu_lease.lease(gpu_lease.root(), config.recording, step=f"{LEASE_JOB} {part.part.name}",
                         job=LEASE_JOB):  # fmt: skip
        encode(config, part.job, part.partial, first=part.first, frames=part.frames)
    part.partial.replace(part.part)


def next_remote(parts: Sequence[Part]) -> Part | None:
    """The last part nobody has, after the one being made here (this machine goes forward); never
    the first, which may carry the card."""
    front = max((part.index for part in parts if part.partial.exists()), default=0)
    free = [part for part in parts[front + 1 :] if not part.made and not part.claim.exists()]
    return free[-1] if free else None


def claimed(parts: Sequence[Part], lock: threading.Lock) -> Part | None:
    """The next remote part, its claim written, or None when the host is done."""
    with lock:
        part = next_remote(parts)
        if part is not None:
            part.claim.touch(exist_ok=False)
        return part


def make_remote(config: Config, part: Part, host: str) -> None:
    """One claimed part on ``host``; the claim goes when it is done or fails."""
    checkout = Path.cwd().resolve()
    download = part.part.with_name(f"remote-{part.part.name}")
    try:
        part.job.write_text(part.wanted, encoding="utf-8")
        download.unlink(missing_ok=True)
        sender = [str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
                  str(part.job), "--send-windows"]  # fmt: skip
        remote.make(host, name=part.part.stem, job=part.job, sender=sender,
                    encoder=part_command(config, part.first, part.frames, part.part),
                    frames=part.frames, size=CANVAS, download=download)  # fmt: skip
        if part.part.exists():  # this machine got there first
            download.unlink()
        else:
            download.replace(part.part)
        remote.log(f"{part.part.name} made on {host}")
    finally:
        download.unlink(missing_ok=True)  # a refused part
        part.claim.unlink()


def remote_parts(config: Config, parts: Sequence[Part], host: str) -> None:
    """Parts from the back on ``host``, ``remote.STREAMS`` at once, until they meet this
    machine's; a stream's first failure stops it and leaves its part here."""
    checkout = Path.cwd().resolve()
    staged = parts[0].part.with_name(f"tensors{JOB_SUFFIX}")
    tensors = parts[0].part.with_name(remote.TENSORS)
    environment = {**os.environ, "PYTHONPATH": str(checkout / "src")}
    try:
        staged.write_text(parts[0].wanted, encoding="utf-8")
        subprocess.run([str(checkout / SR_PYTHON), "-B", "-m", "replay.face_columns_sr",
                        str(staged), "--tensors", str(tensors)], env=environment, check=True,
                       stdin=subprocess.DEVNULL)  # fmt: skip
        remote.push(host, checkout, tensors)
        lock = threading.Lock()

        def work() -> None:
            try:
                while (descriptor := remote.lease(host, config.recording, step=LEASE_JOB,
                                                  wanted=lambda: next_remote(parts) is not None)
                       ) is not None:  # fmt: skip
                    try:
                        if (part := claimed(parts, lock)) is None:
                            return
                        make_remote(config, part, host)
                    finally:
                        gpu_lease.release(descriptor)
            except (ReplayError, subprocess.CalledProcessError, OSError) as error:
                remote.log(f"a stream stopped, its part is made here: {error}")

        streams = [threading.Thread(target=work) for _ in range(remote.STREAMS)]
        for stream in streams:
            stream.start()
        for stream in streams:
            stream.join()
    except (subprocess.CalledProcessError, OSError) as error:
        remote.log(f"stopped, the rest is made here: {error}")
    finally:
        staged.unlink(missing_ok=True)
        tensors.unlink(missing_ok=True)


def helper(config: Config, parts: Sequence[Part]) -> threading.Thread | None:
    """The remote host's worker when ``REPLAY_REMOTE_SSH`` names a ready host."""
    host = remote.host_from_env()
    if host is None or len(parts) < PAIR:
        return None
    if not remote.ready(host):
        remote.log(f"{host} does not answer or is not set up; every part is made here")
        return None
    thread = threading.Thread(target=remote_parts, args=(config, parts, host), daemon=True)
    thread.start()
    return thread


def picture(config: Config, *, replace: bool) -> Path:
    """The clip movie (upscaled columns, sound, card) and its face check beside the config. The
    movie is made in parts (kept in a folder beside it until it is joined); a run after an
    interruption reuses the parts made from the same job. A remote host (``REPLAY_REMOTE_SSH``)
    makes parts from the back meanwhile."""
    movie = config.movie
    if movie.exists() and not replace:
        raise ReplayError(f"{movie} exists; pass --replace to make it again")
    parts, check = planned(config)
    config.path.with_name(config.path.stem + CHECK_SUFFIX).write_text(
        json.dumps(check) + "\n", encoding="utf-8")  # fmt: skip
    if any(card.until > config.frames for card in config.cards):
        raise ReplayError("A card shows inside the clip")
    folder = parts[0].part.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for part in parts:
        part.claim.unlink(missing_ok=True)  # left by a run that was stopped
    remote_worker = helper(config, parts)
    for part in parts:
        if not part.made and not part.claim.exists():
            make_here(config, part)
    if remote_worker is not None:
        remote_worker.join()
    for part in parts:
        if not part.made:  # the host's last part, when it failed
            make_here(config, part)
    listing = folder / "parts.txt"
    listing.write_text("".join(f"file '{part.part}'\n" for part in parts), encoding="utf-8")
    partial = movie.with_name(f"partial-{movie.name}")
    partial.unlink(missing_ok=True)
    subprocess.run(mux_command(config, listing, partial), check=True, stdin=subprocess.DEVNULL)
    partial.replace(movie)
    shutil.rmtree(folder)
    return movie


def help_remotely(config: Config) -> int:
    """Remote parts for a picture already running here (started before it could ask a host)."""
    host = remote.host_from_env()
    if host is None or not remote.ready(host):
        raise ReplayError(f"Set {remote.ENV} to a host prepared by scripts/remote-sr-setup.ps1")
    parts, _ = planned(config)
    remote_parts(config, parts, host)
    return sum(part.made for part in parts)


def subtitles(plan: dict[str, object], edits: dict[str, object]) -> str:
    """The SRT beside the clip: its plan's titles with the viewer's saved edits applied, so a
    caption deleted in the Viewer is not in the subtitles the movie no longer draws."""
    return srt(record_list(apply_corrections(plan, edits)["titles"]))


def write_plan(config: Config) -> Path:
    """The clip's caption plan, speaker icons, transcript and speakers beside the movie, and
    default caption edits (kept when the Viewer already saved some)."""
    source = record(json.loads(config.plan.read_text(encoding="utf-8")))
    segments = source_segments(config.ranges, kept_spans(config.delivery))
    samples = face_lookup(config)
    plan = clip_plan(source, config, face_bands(segments, samples))
    movie = config.movie
    movie.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stem = movie.with_suffix("")
    for old, new in zip(record_list(source["speakers"]), record_list(plan["speakers"]),
                        strict=True):  # fmt: skip
        shutil.copyfile(config.plan.with_name(text(old["icon"], "icon")),
                        movie.with_name(text(new["icon"], "icon")))  # fmt: skip
    faces = json.dumps(face_track(config, segments, samples), separators=(",", ":"))
    caption_faces.path(movie).write_text(faces + "\n", encoding="utf-8")  # regenerated in place
    path = stem.with_suffix(PLAN_SUFFIX)
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    edits = movie.with_name(f"{stem.name}.caption-edits.json")
    if not edits.exists():
        edits.write_text(json.dumps(EDITS, indent=2) + "\n", encoding="utf-8")
    # The SRT says what the movie draws: the plan with the viewer's saved deletions and
    # corrections applied, never the plan alone (user, 2026-11-24: a caption deleted in the
    # Viewer was still in the SRT beside the movie).
    stem.with_suffix(".srt").write_text(
        subtitles(plan, json.loads(edits.read_text(encoding="utf-8"))), encoding="utf-8"
    )
    speakers = config.plan.with_name(config.plan.name.removesuffix(PLAN_SUFFIX) + SPEAKERS_SUFFIX)
    stem.with_suffix(SPEAKERS_SUFFIX).write_bytes(speakers.read_bytes())
    # The movie plays its ranges back to back, so the viewer can open the original at its time
    # and switch between them (docs/operations.md "From a YouTube URL to HLS" step 4).
    write_source(movie, config.source, [
        (first / RATE, (first + count) / RATE) for first, count in segments])  # fmt: skip
    return path


def record_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise ReplayError("Expected a list of records")
    return [record(item) for item in value]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m replay.face_columns_clip")
    commands_ = parser.add_subparsers(dest="command", required=True)
    faces = commands_.add_parser("faces")
    faces.add_argument("config", type=Path)
    faces.add_argument("native")
    commands_.add_parser("cards").add_argument("config", type=Path)
    made = commands_.add_parser("picture")
    made.add_argument("config", type=Path)
    made.add_argument("--replace", action="store_true")
    commands_.add_parser("plan").add_argument("config", type=Path)
    commands_.add_parser("remote").add_argument("config", type=Path)
    arguments = parser.parse_args(argv)
    config = load(arguments.config)
    if arguments.command == "faces":
        print(find_faces(config, arguments.native))
    elif arguments.command == "cards":
        print(fit_cards(config))
    elif arguments.command == "picture":
        print(picture(config, replace=arguments.replace))
    elif arguments.command == "remote":
        print(help_remotely(config))
    else:
        print(write_plan(config))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
