"""A marshmallow message drawn mechanically as one clean card.

The reference is the service's own card (`https://help.marshmallow-qa.com/assets/card.png` for
the mascot, `https://pbs.twimg.com/media/DkjOpmZU4AARhHn` for the layout): a pink rounded frame
with transparent outer corners, a white rounded inner card holding the message in the reference's
rounded gothic at generous line spacing, the small grey マシュマロ wordmark near the card's foot,
and the mascot entirely inside the bottom pink band below the card (never over the wordmark or
past the frame).

An existing line break is an authored line or paragraph break: each line wraps to the card's
width, and a blank line leaves a blank line of the reference's spacing.

    python -m replay.marshmallow render TEXT OUT.png [--width 1080] [--layout IMAGE]
        [--logo IMAGE] [--font FILE] [--spacing 1.9] [--text-share 0.038] [--text-inset 0.06]
    python -m replay.marshmallow build DELIVERY-MOVIE --start S --end S [--out DIR]
        [--text TEXT | --ocr SCREENSHOT.png]
    python -m replay.marshmallow ocr SCREENSHOT.png

``render`` writes one card. ``build`` writes the card beside the delivery, updates
``<stem>.caption-stand-in.png`` and ``<stem>.marshmallow.json`` with the canvas, safe margins
and frame intervals.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

from replay import caption_plan
from replay.core import ReplayError

VERSION = 1
SUFFIX = ".marshmallow.json"
CARD_SUFFIX = ".marshmallow.png"
STAND_IN_SUFFIX = ".caption-stand-in.png"

# The reference card's colours, measured on the two files the service publishes:
# the pink frame rgb(244,150,154), the white inner card, the #333333 ink, and the #AAAAAA wordmark.
PINK = (244, 150, 154, 255)
WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)
INK = (51, 51, 51, 255)
LABEL = (170, 170, 170, 255)

# Geometry as fractions of the card's width, measured on the reference layout (600 x 381 px):
# the white card sits 11 px inside the top/sides, its bottom is at 331 px so the bottom pink band
# is 50 px tall, and the 40 px mascot sits inside that band (336..375 px) below the card.
FRAME_RADIUS = 0.029
CARD_INSET = 0.0183
CARD_RADIUS = 0.011
BOTTOM_BAND = 0.075
TEXT_INSET = 0.06
TEXT_TOP = 0.065
LABEL_SHARE = 0.027
LOGO_SHARE = 0.062
LINE_SPACING = 1.65
TEXT_SHARE = 0.038
SAFE_TOP_SHARE = 0.054
DEFAULT_WIDTH = 1080
SUPERSAMPLE = 4

DEFAULT_LAYOUT = Path("edits/marshmallow-assets/layout.webp")
DEFAULT_LOGO = Path("edits/marshmallow-assets/mascot.png")
OCR_BINARY = Path("edits/work/marshmallow/ocr")
# Rounded gothic first (matches the reference's soft strokes), then Hiragino W4, then Noto.
FONT_CANDIDATES = (
    "/System/Library/Fonts/ヒラギノ丸ゴ ProN W4.ttc",
    "/System/Library/Fonts/ヒラギノ丸ゴ ProN W4.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "~/Library/Fonts/NotoSansJP-VariableFont_wght.ttf",
    "/Library/Fonts/NotoSansJP-VariableFont_wght.ttf",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
)


@dataclass(frozen=True, slots=True)
class Card:
    """How one card is drawn: its width in pixels and the text styling on it."""

    width: int = DEFAULT_WIDTH
    text_share: float = TEXT_SHARE
    spacing: float = LINE_SPACING
    text_inset: float = TEXT_INSET

    def validate(self) -> None:
        if self.width < 320 or self.width > 4096:
            raise ReplayError("A marshmallow card is 320–4096 pixels wide")
        if not 0.02 <= self.text_share <= 0.2:
            raise ReplayError("The message's size is 0.02–0.2 of the card's width")
        if not 1.0 <= self.spacing <= 3.0:
            raise ReplayError("The line spacing is 1.0–3.0 lines")
        if not 0.0 <= self.text_inset <= 0.3:
            raise ReplayError("The text inset is 0.0–0.3 of the card's width")


# The default card, shared so no call site builds one as an argument default.
REFERENCE = Card()


def font(size: int, path: Path | None = None) -> ImageFont.FreeTypeFont:
    """The message's font at `size`, from `path` or the first installed candidate."""
    chosen = path
    if chosen is None:
        for candidate in FONT_CANDIDATES:
            resolved = Path(candidate).expanduser()
            if resolved.is_file():
                chosen = resolved
                break
    if chosen is None or not chosen.is_file():
        raise ReplayError("No Japanese font for the marshmallow card; pass --font")
    face = ImageFont.truetype(str(chosen), size)
    # A variable font defaults to its thin master; set a regular/medium weight when it has one.
    for weight in (500, 400):
        try:
            face.set_variation_by_axes([weight])
            break
        except (OSError, ValueError):
            continue
    return face


def wrapped(text: str, font_: ImageFont.FreeTypeFont, width: float) -> list[str]:
    """`text` broken into lines that fit `width`.

    Each input line is a paragraph of the message; a blank line is kept as an empty string so
    the card leaves a blank line between paragraphs, as the original message does.
    """
    raw = text.strip("\n").splitlines()
    if not raw:
        return [""]
    lines: list[str] = []
    for paragraph in raw:
        stripped = paragraph.strip()
        if not stripped:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        current = ""
        for character in stripped:
            candidate = current + character
            if current and font_.getlength(candidate) > width:
                lines.append(current)
                current = character
            else:
                current = candidate
        lines.append(current)
    return lines or [""]


def rounded_mask(size: tuple[int, int], box: tuple[int, int, int, int], radius: int) -> Image.Image:
    """An anti-aliased alpha mask for a rounded rectangle on `size`."""
    hi_size = (size[0] * SUPERSAMPLE, size[1] * SUPERSAMPLE)
    hi_box = (
        box[0] * SUPERSAMPLE,
        box[1] * SUPERSAMPLE,
        (box[2] + 1) * SUPERSAMPLE - 1,
        (box[3] + 1) * SUPERSAMPLE - 1,
    )
    mask = Image.new("L", hi_size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(hi_box, radius=radius * SUPERSAMPLE, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def render(
    text: str,
    out: Path,
    card: Card = REFERENCE,
    *,
    layout: Path | None = DEFAULT_LAYOUT,
    logo: Path | None = DEFAULT_LOGO,
    font_path: Path | None = None,
) -> Path:
    """Draw `text` as one marshmallow card at `out` and return it."""
    card.validate()
    message = text.strip()
    if not message:
        raise ReplayError("A marshmallow card needs the message's text")
    width = card.width
    size = max(12, round(width * card.text_share))
    face = font(size, font_path)
    inset = round(width * card.text_inset)
    lines = wrapped(message, face, width - 2 * inset)
    line_height = round(size * card.spacing)
    ascent, descent = face.getmetrics()
    text_top = round(width * TEXT_TOP)
    text_height = (len(lines) - 1) * line_height + ascent + descent
    label_size = max(10, round(width * LABEL_SHARE))
    label = font(label_size, font_path)
    # The wordmark sits inside the white card with a clear gap below the last line of text.
    label_gap = round(line_height * 0.9)
    label_pad = round(label_size * 1.1)
    inset_x = round(width * CARD_INSET)
    card_bottom = text_top + text_height + label_gap + label_size + label_pad
    bottom_band = round(width * BOTTOM_BAND)
    canvas = (width, card_bottom + bottom_band)

    # Transparent outside the pink frame so no white background remains in the outer corners;
    # the inner card is a crisp white rounded rectangle over the pink frame (user, 2026-11-18).
    outer_mask = rounded_mask(
        canvas, (0, 0, canvas[0] - 1, canvas[1] - 1), round(width * FRAME_RADIUS)
    )
    inner_mask = rounded_mask(
        canvas,
        (inset_x, inset_x, width - inset_x - 1, card_bottom),
        round(width * CARD_RADIUS),
    )
    picture = Image.new("RGBA", canvas, CLEAR)
    pink_layer = Image.new("RGBA", canvas, PINK)
    pink_layer.putalpha(outer_mask)
    picture = Image.alpha_composite(picture, pink_layer)
    white_layer = Image.new("RGBA", canvas, WHITE)
    white_layer.putalpha(ImageChops.multiply(outer_mask, inner_mask))
    picture = Image.alpha_composite(picture, white_layer)
    draw = ImageDraw.Draw(picture)
    # The reference centres short lines, and aligns a multi-line block to its left edge so its
    # wrapped lines start together (as in the screenshot).
    left_aligned = len(lines) > 5
    y = text_top
    for line in lines:
        if line:
            line_width = face.getlength(line)
            x = inset if left_aligned else (width - line_width) / 2
            draw.text((x, y), line, font=face, fill=INK)
        y += line_height
    label_width = label.getlength("マシュマロ")
    draw.text(
        ((width - label_width) / 2, card_bottom - label_size - label_pad),
        "マシュマロ",
        font=label,
        fill=LABEL,
    )
    # The mascot lives in the bottom pink band below the white card, never over the wordmark
    # and never past the frame's bottom edge.
    if logo is not None and Path(logo).is_file():
        mascot = Image.open(logo).convert("RGBA")
        logo_height = min(round(width * LOGO_SHARE), max(8, bottom_band - 8))
        ratio = logo_height / mascot.height
        mascot = mascot.resize((round(mascot.width * ratio), logo_height), Image.Resampling.LANCZOS)
        top = card_bottom + (bottom_band - logo_height) // 2
        picture.alpha_composite(mascot, (round((width - mascot.width) / 2), top))
    elif layout is not None and Path(layout).is_file():
        pass
    out.parent.mkdir(parents=True, exist_ok=True)
    picture.save(out)
    return out


def ocr_text(screenshot: Path, binary: Path = OCR_BINARY) -> str:
    """Read the Japanese lines of `screenshot` with the local Vision OCR helper."""
    if not screenshot.is_file():
        raise ReplayError(f"Screenshot does not exist: {screenshot}")
    if not binary.is_file():
        raise ReplayError(f"OCR helper is not built: {binary}")
    completed = subprocess.run(
        [str(binary), str(screenshot)], capture_output=True, text=True, check=False
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        raise ReplayError(f"OCR failed for {screenshot}: {completed.stderr.strip()}")
    return completed.stdout


def intervals(
    frames: int, spans: Sequence[tuple[float, float]], rate: int = 30
) -> list[dict[str, int]]:
    """Intervals in delivery frames, refused unless each lies inside the movie."""
    if not spans:
        raise ReplayError("At least one marshmallow interval is required")
    result: list[dict[str, int]] = []
    for start, end in spans:
        if not (math.isfinite(start) and math.isfinite(end)) or not 0 <= start < end:
            raise ReplayError("A marshmallow interval is start < end in delivery seconds")
        first = round(start * rate)
        last = min(frames, round(end * rate))
        if first >= last:
            raise ReplayError("A marshmallow interval is empty")
        result.append({"startFrame": first, "endFrame": last})
    return result


def build(
    movie: Path,
    *,
    start: float,
    end: float,
    text: str,
    out: Path | None = None,
    card: Card = REFERENCE,
    logo: Path | None = DEFAULT_LOGO,
    font_path: Path | None = None,
) -> tuple[Path, Path]:
    """Write the card and its sidecar beside `movie`; returns both paths."""
    plan_path = movie.with_name(f"{movie.stem}.captions.json")
    if not plan_path.is_file():
        raise ReplayError(f"{movie} has no caption plan to take its canvas from")
    plan = caption_plan.validate(json.loads(plan_path.read_text(encoding="utf-8")))
    directory = out or movie.parent
    image = render(
        text, directory / f"{movie.stem}{CARD_SUFFIX}", card, logo=logo, font_path=font_path
    )
    stand_in = directory / f"{movie.stem}{STAND_IN_SUFFIX}"
    shutil.copyfile(image, stand_in)
    rate = caption_plan.integer(plan["rate"], "rate")
    spans = intervals(caption_plan.integer(plan["frames"], "frames"), [(start, end)], rate)
    document = {
        "version": VERSION,
        "movie": movie.name,
        "image": image.name,
        "text": text,
        "textShare": card.text_share,
        "spacing": card.spacing,
        "textInset": card.text_inset,
        "width": caption_plan.integer(plan["width"], "width"),
        "height": caption_plan.integer(plan["height"], "height"),
        "rate": rate,
        "safeLeft": caption_plan.integer(plan.get("safeLeft", 0), "safeLeft"),
        "safeRight": caption_plan.integer(plan.get("safeRight", 0), "safeRight"),
        "safeTop": caption_plan.integer(
            plan.get(
                "safeTop",
                round(caption_plan.integer(plan["height"], "height") * SAFE_TOP_SHARE),
            ),
            "safeTop",
        ),
        "intervals": spans,
    }
    sidecar = directory / f"{movie.stem}{SUFFIX}"
    sidecar.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return image, sidecar


def _read_message(text_file: Path | None, ocr_file: Path | None) -> str:
    if text_file is not None:
        return text_file.read_text(encoding="utf-8")
    if ocr_file is not None:
        return ocr_text(ocr_file)
    raise ReplayError("Supply --text FILE or --ocr SCREENSHOT.png")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    draw = commands.add_parser("render", help="draw one card from a text file or screenshot")
    draw.add_argument("text", type=Path, nargs="?")
    draw.add_argument("out", type=Path)
    draw.add_argument("--ocr", type=Path, help="screenshot to OCR instead of a text file")
    draw.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    draw.add_argument("--spacing", type=float, default=LINE_SPACING)
    draw.add_argument("--text-share", type=float, default=TEXT_SHARE)
    draw.add_argument("--text-inset", type=float, default=TEXT_INSET)
    draw.add_argument("--logo", type=Path, default=DEFAULT_LOGO)
    draw.add_argument("--font", type=Path)
    create = commands.add_parser("build", help="write a delivery's card and its sidecar")
    create.add_argument("movie", type=Path)
    create.add_argument("--start", type=float, required=True)
    create.add_argument("--end", type=float, required=True)
    create.add_argument("--text", type=Path, help="the message's text file")
    create.add_argument("--ocr", type=Path, help="screenshot to OCR into the message")
    create.add_argument("--out", type=Path)
    create.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    create.add_argument("--spacing", type=float, default=LINE_SPACING)
    create.add_argument("--text-share", type=float, default=TEXT_SHARE)
    create.add_argument("--text-inset", type=float, default=TEXT_INSET)
    create.add_argument("--logo", type=Path, default=DEFAULT_LOGO)
    create.add_argument("--font", type=Path)
    scan = commands.add_parser("ocr", help="print OCR text from a marshmallow screenshot")
    scan.add_argument("screenshot", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "ocr":
        print(ocr_text(arguments.screenshot), end="")
        return 0
    card = Card(
        width=arguments.width,
        text_share=arguments.text_share,
        spacing=arguments.spacing,
        text_inset=arguments.text_inset,
    )
    message = _read_message(getattr(arguments, "text", None), getattr(arguments, "ocr", None))
    if arguments.command == "render":
        print(
            render(
                message,
                arguments.out,
                card,
                logo=arguments.logo,
                font_path=arguments.font,
            )
        )
        return 0
    image, sidecar = build(
        arguments.movie,
        start=arguments.start,
        end=arguments.end,
        text=message,
        out=arguments.out,
        card=card,
        logo=arguments.logo,
        font_path=arguments.font,
    )
    print(f"{image}\n{sidecar}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
