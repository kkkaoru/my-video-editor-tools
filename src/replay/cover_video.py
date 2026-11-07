"""The 9:16 video: source over its blurred self, lyric PNGs and the mixed audio."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from replay.core import ReplayError
from replay.cover_audio import ffmpeg
from replay.cover_captions import SENTENCE_MARK, layout_file
from replay.cover_config import CoverConfig
from replay.recordings import is_record

CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1920
FONT_SIZE = 70
MIN_FONT_SIZE = 36
STROKE = 7
SHADOW_OFFSET = (7, 8)
SHADOW_ALPHA = 210
SHADOW_BLUR = 5
MARGIN = 90
BLUR_SIGMA = 40
BACKGROUND_BRIGHTNESS = -0.10
# Text that appears with the voice reads as late, because reading starts after it appears.
CAPTION_LEAD_SECONDS = 0.1
# Keeps a frame exactly on a cut from showing both lines.
CAPTION_CUT_SECONDS = 0.001


@dataclass(frozen=True, kw_only=True)
class AppCue:
    """One cue as the app laid it out."""

    start: float
    end: float
    lines: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Cue:
    """One screen: a whole lyric line on one row."""

    start: float
    end: float
    text: str


def _app_cue(item: object) -> AppCue:
    if not is_record(item):
        raise ReplayError("Caption cue must be an object")
    start, end, lines = item.get("start"), item.get("end"), item.get("lines")
    if not isinstance(start, int | float) or not isinstance(end, int | float):
        raise ReplayError("Caption cue must have start and end times")
    if not isinstance(lines, list) or not lines:
        raise ReplayError("Caption cue must have text lines")
    return AppCue(start=float(start), end=float(end), lines=tuple(_text(line) for line in lines))


def _text(line: object) -> str:
    if not isinstance(line, str):
        raise ReplayError("Caption cue must have text lines")
    return line


def _screen(group: list[AppCue]) -> Cue:
    """The app's rows, and cues it split inside a lyric line, join again into one line."""
    text = "".join(line for cue in group for line in cue.lines)
    return Cue(start=group[0].start, end=group[-1].end, text=text.removesuffix(SENTENCE_MARK))


def group_screens(cues: list[AppCue]) -> list[Cue]:
    """Each lyric line ends in the sentence mark, which closes its screen and is never shown."""
    screens = []
    group: list[AppCue] = []
    for cue in cues:
        group.append(cue)
        if cue.lines[-1].endswith(SENTENCE_MARK):
            screens.append(_screen(group))
            group = []
    if group:
        raise ReplayError("The last caption cue does not end a lyric line")
    return screens


def read_cues(path: Path) -> list[Cue]:
    """One screen per lyric line from the app's layout."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReplayError(f"Run the captions stage first: {path}") from error
    items = data.get("cues") if is_record(data) else None
    if not isinstance(items, list) or not items:
        raise ReplayError("Caption layout has no cues")
    return group_screens([_app_cue(item) for item in items])


def lead_cues(cues: list[Cue]) -> list[Cue]:
    """Each screen slightly ahead of its voice, the one before it leaving as it appears."""
    starts = [max(round(cue.start - CAPTION_LEAD_SECONDS, 3), 0.0) for cue in cues]
    return [
        Cue(start=start, end=min(cue.end, round(after - CAPTION_CUT_SECONDS, 3)), text=cue.text)
        for cue, start, after in zip(cues, starts, (*starts[1:], cues[-1].end + 1.0), strict=True)
    ]


def fit_font_size(texts: list[str], *, font_path: Path) -> int:
    """The largest size up to ``FONT_SIZE`` that keeps the widest line inside the side margins."""
    from PIL import ImageFont

    font = ImageFont.truetype(str(font_path), FONT_SIZE)
    widest = max(font.getlength(text) for text in texts)
    size = int((CANVAS_WIDTH - 2 * MARGIN) * FONT_SIZE / (widest + 2 * STROKE))
    if size < MIN_FONT_SIZE:
        raise ReplayError(f"Caption is too long for one line: {max(texts, key=font.getlength)}")
    return min(size, FONT_SIZE)


def draw_cue(text: str, *, font_path: Path, font_size: int, center_y: int, output: Path) -> None:
    """White text, black outline and an offset soft shadow on a transparent canvas."""
    # Pillow is imported only to draw (the other stages import this package without it).
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    font = ImageFont.truetype(str(font_path), font_size)
    scale = font_size / FONT_SIZE
    stroke = round(STROKE * scale)
    canvas = (CANVAS_WIDTH, CANVAS_HEIGHT)
    face = Image.new("RGBA", canvas, (0, 0, 0, 0))
    shadow = Image.new("RGBA", canvas, (0, 0, 0, 0))
    draw = ImageDraw.Draw(face)
    dark = (0, 0, 0, SHADOW_ALPHA)
    x, y = (CANVAS_WIDTH - draw.textlength(text, font=font)) / 2, center_y - font_size / 2
    ImageDraw.Draw(shadow).text(
        (x + SHADOW_OFFSET[0] * scale, y + SHADOW_OFFSET[1] * scale),
        text,
        font=font,
        fill=dark,
        stroke_width=stroke,
        stroke_fill=dark,
    )
    draw.text(
        (x, y),
        text,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke,
        stroke_fill=(0, 0, 0, 255),
    )
    blurred = shadow.filter(ImageFilter.GaussianBlur(SHADOW_BLUR * scale))
    blurred.alpha_composite(face)
    blurred.save(output)


def video_graph(cues: list[Cue], *, foreground_y: int) -> str:
    """Blurred background, sharp source at ``foreground_y`` and one timed overlay per cue."""
    parts = [
        "[0:v]split[a][b]",
        f"[a]scale={CANVAS_WIDTH}:{CANVAS_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={CANVAS_WIDTH}:{CANVAS_HEIGHT},gblur=sigma={BLUR_SIGMA},"
        f"eq=brightness={BACKGROUND_BRIGHTNESS:.2f}[bg]",
        f"[b]scale={CANVAS_WIDTH}:-2:flags=lanczos[fg]",
        f"[bg][fg]overlay=(W-w)/2:{foreground_y}[v0]",
    ]
    parts += [
        f"[v{i}][{i + 2}:v]overlay=enable='between(t,{cue.start},{cue.end})'[v{i + 1}]"
        for i, cue in enumerate(cues)
    ]
    parts.append(f"[v{len(cues)}]format=yuv420p[vo]")
    return ";".join(parts)


def render(config: CoverConfig) -> None:
    """Draw the cues and encode the finished video."""
    cues = lead_cues(read_cues(layout_file(config)))
    folder = config.paths.render_dir / "cues"
    folder.mkdir(parents=True, exist_ok=True)
    video = config.video
    rate = str(video.fps)
    inputs: list[str] = []
    font_size = fit_font_size([cue.text for cue in cues], font_path=video.font)
    try:
        for index, cue in enumerate(cues):
            image = folder / f"cue{index}.png"
            draw_cue(
                cue.text,
                font_path=video.font,
                font_size=font_size,
                center_y=video.caption_center_y,
                output=image,
            )
            inputs += ["-loop", "1", "-framerate", rate, "-i", str(image)]
        config.paths.output_video.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg(
            "-i",
            str(config.paths.source_video),
            "-i",
            str(config.paths.render_dir / "mix.wav"),
            *inputs,
            "-filter_complex",
            video_graph(cues, foreground_y=video.foreground_y),
            "-map",
            "[vo]",
            "-map",
            "1:a",
            "-t",
            str(config.duration),
            "-r",
            rate,
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            "16",
            "-c:a",
            "aac",
            "-b:a",
            "256k",
            "-movflags",
            "+faststart",
            "-shortest",
            str(config.paths.output_video),
        )
    finally:
        shutil.rmtree(folder, ignore_errors=True)
