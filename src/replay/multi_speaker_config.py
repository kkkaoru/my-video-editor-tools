"""Settings and speech inputs of a multi-speaker still delivery (``replay.multi_speaker_still``).

``edits/<recording>/multi-speaker-config.json``, version 1::

    {"version": 1,
     "still": {"at": 3000, "crop": [580, 160, 700, 560]},
     "speakers": [{"id": "left", "name": "…", "face": [630, 295, 210, 210],
                   "enroll": [[68.4, 79.8]], "color": "#RRGGBB"},
                  {"id": "right", "name": "…", "face": [1000, 305, 210, 210],
                   "enroll": [[1326.8, 1328.85]]}],
     "captions": {"fontSize": 52, "wrap": 9, "iconSize": 200, "iconTop": 48, "gap": 24,
                  "unassignedTop": 700, "rows": ["left", "right"]},
     "overlaps": true}

``still.at`` is the source second whose frame is the picture, ``crop`` the characters in it,
``backdrop`` (optional) a canvas-size image beside the config shown above them instead of the
crop's top rows stretched and blurred (a plate rebuilt from the stream's own background), and
each ``face`` the box its speaker's round icon is cut from (source pixels). A speaker's optional
``keyline`` (a fraction of the font size, at most ``KEYLINE_LIMIT``) widens the black line between
its captions' fill and their white band, for a fill too light to read against white.
``enroll`` lists source seconds where that speaker alone talks. ``captions`` sizes are canvas
pixels: font size, characters a line, the icon's size and top, the gap below it to the
captions, and where unassigned captions start. ``banner`` (optional, ``{"text": "…", "fontSize": 96,
"colorTop": "#RRGGBB", "colorBottom": "#RRGGBB"}``) is a text logo the viewers draw at the top
with the captions' renderer, never part of the picture; the rows then start below it.
``safeLeftPercent`` and ``safeRightPercent`` (optional, both or neither, 0 to 40) are the text's
side margins in percent of the width, as the native app's; without them the frame's own
(``caption_safe_zone``). ``logo`` (optional, ``{"image": "logo.png", "width": 640}``) is a picture
logo (a file beside the config, transparent around it: ``multi_speaker_still logo``) the viewers
draw ``width`` pixels wide, centred at the top; the rows then start below it, as with ``banner``
(one of the two at most). ``rows`` (optional) lists every
speaker top to bottom: each speaker's captions then start one two-line caption and ``gap``
below the previous one's, alone or at once with the other's, so the order never changes; without
it all start at the same height.
``overlaps`` (optional, false) gives words spoken at once to both speakers
(``replay.multi_speaker_overlap``). ``assignAll`` (optional, false) leaves no word unassigned:
each takes its diarization lead, else the nearest assigned word's speaker. ``voiceOnly``
(optional, false) delivers the separated voice throughout instead of the mix: for a stream whose
music plays under all of the talk (rFIx2h_yonE: residual -35 dBFS everywhere, the tonal detector
found only part of it). ``panels`` (optional, ``{"sourceWidth": 460, "canvasWidth": 580}``)
gives each speaker a window of its own, ``sourceWidth`` source pixels of ``still.crop``'s height,
scaled to ``canvasWidth`` canvas pixels side by side, overlapping in the middle
(``replay.multi_speaker_follow``). Kept apart from the
picture and caption code, which ``replay.multi_speaker_assign`` does not need.
"""

import json
import math
import re
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image

from replay.core import ReplayError
from replay.recordings import record

CONFIG_NAME = "multi-speaker-config.json"
# Columns, left to right: two speakers, or three (t__ULrIUydE, user 2026-11-14).
SPEAKER_IDS = (("left", "right"), ("left", "middle", "right"))
CONFIG_KEYS = frozenset({"version", "still", "speakers", "captions"})
OPTIONAL_KEYS = frozenset({"overlaps", "assignAll", "voiceOnly", "panels"})
PANEL_KEYS = frozenset({"sourceWidth", "canvasWidth"})
SPEAKER_KEYS = frozenset({"id", "name", "face", "enroll", "color", "keyline"})
KEYLINE_LIMIT = 0.2  # of the font size: a keyline wider than this would swallow the white band
CAPTION_KEYS = frozenset({"fontSize", "wrap", "iconSize", "iconTop", "gap", "unassignedTop"})
OPTIONAL_CAPTION_KEYS = frozenset({"rows", "banner", "logo", "safeLeftPercent", "safeRightPercent"})
LOGO_KEYS = frozenset({"image", "width"})
BANNER_KEYS = frozenset({"text", "fontSize", "colorTop", "colorBottom"})
SAFE_ZONE_LIMIT = 40.0  # percent of the width, the native app's limit
HEX = re.compile(r"#[0-9A-Fa-f]{6}")
SAMPLE_PEAK = 32768.0

Span = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Speaker:
    id: str
    name: str
    face: tuple[int, int, int, int]
    enroll: tuple[Span, ...]
    color: str | None
    keyline: float | None = None  # this speaker's captions' black keyline, of the font size


@dataclass(frozen=True, slots=True)
class Banner:
    text: str
    font_size: float
    color_top: str
    color_bottom: str


@dataclass(frozen=True, slots=True)
class Logo:
    path: Path
    width: int
    height: int  # the image's at ``width``


@dataclass(frozen=True, slots=True)
class Config:
    at: float
    crop: tuple[int, int, int, int]
    speakers: tuple[Speaker, ...]
    font_size: float
    wrap: int
    icon_size: int
    icon_top: int
    gap: int
    unassigned_top: int
    rows: tuple[str, ...] = ()
    overlaps: bool = False
    assign_all: bool = False
    voice_only: bool = False
    panels: tuple[int, int] | None = None  # source and canvas width of each speaker's window
    banner: Banner | None = None
    safe_percents: tuple[float, float] | None = None
    logo: Logo | None = None
    backdrop: Path | None = None  # the canvas-size picture above the characters


@dataclass(frozen=True, slots=True)
class Label:
    start: float
    end: float
    text: str


def box(value: object, name: str) -> tuple[int, int, int, int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(type(item) is int and item >= 0 for item in value)
        or min(value[2:]) < 2
    ):
        raise ReplayError(f"{CONFIG_NAME}: {name} is [x, y, width, height] in source pixels")
    return value[0], value[1], value[2], value[3]


def number(value: object, name: str, *, positive: bool = True) -> float:
    if type(value) not in (int, float) or not math.isfinite(float(str(value))):
        raise ReplayError(f"{CONFIG_NAME}: {name} is a number")
    if positive and float(str(value)) <= 0 or float(str(value)) < 0:
        raise ReplayError(f"{CONFIG_NAME}: {name} is out of range")
    return float(str(value))


def spans(value: object, name: str) -> tuple[Span, ...]:
    if not isinstance(value, list) or not value:
        raise ReplayError(f"{CONFIG_NAME}: {name} is a list of [start, end] seconds")
    found = []
    for item in value:
        if not isinstance(item, list) or len(item) != 2:
            raise ReplayError(f"{CONFIG_NAME}: {name} is a list of [start, end] seconds")
        start, end = number(item[0], name, positive=False), number(item[1], name)
        if end <= start:
            raise ReplayError(f"{CONFIG_NAME}: {name} spans end after they start")
        found.append((start, end))
    return tuple(found)


def speaker(value: object) -> Speaker:
    item = record(value)
    if not {"id", "name", "face", "enroll"} <= set(item) <= SPEAKER_KEYS:
        raise ReplayError(f"{CONFIG_NAME}: a speaker has id, name, face, enroll and color?")
    name, colour = item["name"], item.get("color")
    if not isinstance(name, str) or not name.strip():
        raise ReplayError(f"{CONFIG_NAME}: a speaker's name is a non-empty string")
    if colour is not None and (not isinstance(colour, str) or len(colour) != 7 or colour[0] != "#"):
        raise ReplayError(f"{CONFIG_NAME}: a speaker's color is #RRGGBB")
    keyline = None if "keyline" not in item else number(item["keyline"], "a speaker's keyline")
    if keyline is not None and keyline > KEYLINE_LIMIT:
        raise ReplayError(
            f"{CONFIG_NAME}: a speaker's keyline is at most {KEYLINE_LIMIT} of the size"
        )
    return Speaker(str(item["id"]), name, box(item["face"], "a speaker's face"),
                   spans(item["enroll"], "a speaker's enroll"),
                   None if colour is None else colour.upper(), keyline)  # fmt: skip


def validated(value: object, base: Path = Path()) -> Config:
    """The config, refused with the first offending key unless strictly well formed; a logo's
    image is read from ``base``."""
    data = record(value)
    if data.get("version") != 1 or not CONFIG_KEYS <= set(data) <= CONFIG_KEYS | OPTIONAL_KEYS:
        raise ReplayError(f"{CONFIG_NAME} has version 1, still, speakers and captions")
    still = record(data["still"])
    if not {"at", "crop"} <= set(still) <= {"at", "crop", "backdrop"}:
        raise ReplayError(f"{CONFIG_NAME}: still has at, crop and backdrop?")
    backdrop = still.get("backdrop")
    if backdrop is not None and not isinstance(backdrop, str):
        raise ReplayError(f"{CONFIG_NAME}: still.backdrop is an image file name")
    people = data["speakers"]
    if not isinstance(people, list):
        raise ReplayError(f"{CONFIG_NAME}: speakers is a list")
    found = tuple(speaker(item) for item in people)
    ids = tuple(item.id for item in found)
    if ids not in SPEAKER_IDS:
        raise ReplayError(f"{CONFIG_NAME}: speakers are left, (middle,) right, in that order")
    captions = record(data["captions"])
    if not CAPTION_KEYS <= set(captions) <= CAPTION_KEYS | OPTIONAL_CAPTION_KEYS:
        raise ReplayError(f"{CONFIG_NAME}: captions has {', '.join(sorted(CAPTION_KEYS))}")
    wrap = captions["wrap"]
    if type(wrap) is not int or wrap < 1:
        raise ReplayError(f"{CONFIG_NAME}: captions.wrap is a positive whole number")
    rows = captions.get("rows", [])
    if not isinstance(rows, list) or rows and sorted(map(str, rows)) != sorted(ids):
        raise ReplayError(f"{CONFIG_NAME}: captions.rows lists every speaker once, top first")
    if "logo" in captions and "banner" in captions:
        raise ReplayError(f"{CONFIG_NAME}: captions has a logo or a banner, not both")
    overlaps = data.get("overlaps", False)
    assign_all = data.get("assignAll", False)
    voice_only = data.get("voiceOnly", False)
    if (
        not isinstance(overlaps, bool)
        or not isinstance(assign_all, bool)
        or not isinstance(voice_only, bool)
    ):
        raise ReplayError(f"{CONFIG_NAME}: overlaps, assignAll and voiceOnly are true or false")
    config_crop = box(still["crop"], "still.crop")
    whole = {key: int(number(captions[key], f"captions.{key}", positive=key == "iconSize"))
             for key in ("iconSize", "iconTop", "gap", "unassignedTop")}  # fmt: skip
    return Config(
        at=number(still["at"], "still.at", positive=False),
        crop=config_crop,
        backdrop=None if backdrop is None else base / backdrop,
        banner=banner(captions["banner"]) if "banner" in captions else None,
        safe_percents=safe_percents(captions),
        logo=logo(captions["logo"], base) if "logo" in captions else None,
        speakers=found,
        font_size=number(captions["fontSize"], "captions.fontSize"),
        wrap=wrap,
        icon_size=whole["iconSize"],
        icon_top=whole["iconTop"],
        gap=whole["gap"],
        unassigned_top=whole["unassignedTop"],
        rows=tuple(str(item) for item in rows),
        overlaps=overlaps,
        assign_all=assign_all,
        voice_only=voice_only,
        panels=panels(data["panels"], config_crop) if "panels" in data else None,
    )


def panels(value: object, crop: tuple[int, int, int, int]) -> tuple[int, int]:
    item = record(value)
    widths = [item.get(key) for key in ("sourceWidth", "canvasWidth")]
    if set(item) != PANEL_KEYS or not all(type(width) is int and width >= 2 for width in widths):
        raise ReplayError(f"{CONFIG_NAME}: panels is {{sourceWidth, canvasWidth}} in pixels")
    if int(str(widths[0])) > crop[2]:
        raise ReplayError(f"{CONFIG_NAME}: panels.sourceWidth is wider than still.crop")
    return int(str(widths[0])), int(str(widths[1]))


def logo(value: object, base: Path) -> Logo:
    item = record(value)
    image, width = item.get("image"), item.get("width")
    if set(item) != LOGO_KEYS or not isinstance(image, str) or type(width) is not int or width < 1:
        raise ReplayError(f"{CONFIG_NAME}: captions.logo is {{image, width}}")
    path = base / image
    try:
        with Image.open(path) as found:
            size = found.size
    except OSError as error:
        raise ReplayError(f"{CONFIG_NAME}: captions.logo.image {path} is no image") from error
    return Logo(path, width, max(1, round(width * size[1] / size[0])))


def banner(value: object) -> Banner:
    item = record(value)
    text, top, bottom = item.get("text"), item.get("colorTop"), item.get("colorBottom")
    if (
        set(item) != BANNER_KEYS
        or not isinstance(text, str)
        or not text.strip()
        or not all(isinstance(colour, str) and HEX.fullmatch(colour) for colour in (top, bottom))
    ):
        raise ReplayError(
            f"{CONFIG_NAME}: captions.banner is {{text, fontSize, colorTop, colorBottom}}"
        )
    return Banner(text, number(item["fontSize"], "captions.banner.fontSize"), str(top).upper(),
                  str(bottom).upper())  # fmt: skip


def safe_percents(captions: dict[str, object]) -> tuple[float, float] | None:
    given = [key for key in ("safeLeftPercent", "safeRightPercent") if key in captions]
    if not given:
        return None
    values = [number(captions.get(key), f"captions.{key}", positive=False) for key in
              ("safeLeftPercent", "safeRightPercent")]  # fmt: skip
    if max(values) > SAFE_ZONE_LIMIT:
        raise ReplayError(f"{CONFIG_NAME}: a safe zone is at most {SAFE_ZONE_LIMIT:g} %")
    return values[0], values[1]


def load(path: Path) -> Config:
    """The config at ``path``."""
    return validated(json.loads(path.read_text(encoding="utf-8")), path.parent)


def read_labels(path: Path) -> list[Label]:
    rows = record(json.loads(path.read_text(encoding="utf-8")))["labels"]
    if not isinstance(rows, list):
        raise ReplayError("The recognition labels are not a list")
    return [Label(float(str(record(row)["start"])), float(str(record(row)["end"])),
                  str(record(row)["text"])) for row in rows]  # fmt: skip


def read_mono(path: Path) -> tuple[npt.NDArray[np.float32], int]:
    """A 16-bit WAV as mono samples in [-1, 1] and its rate."""
    with wave.open(str(path), "rb") as stream:
        if stream.getsampwidth() != 2:
            raise ReplayError(f"{path} is not 16-bit PCM")
        rate, channels = stream.getframerate(), stream.getnchannels()
        data = np.frombuffer(stream.readframes(stream.getnframes()), np.int16)
    mono = data.reshape(-1, channels).astype(np.float32).mean(axis=1) / SAMPLE_PEAK
    return np.asarray(mono, np.float32), rate
