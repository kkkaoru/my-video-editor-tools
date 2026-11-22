"""A question card in the anonymous-question style (Marshmallow): the question on a white rounded
card over a coloured ground, the service name small under it and the logo below the card, drawn
anew at any scale instead of an upscaled screenshot (a clip's question image, 2026-11-13).

Lengths are points at ``scale`` 1; the defaults are measured from a 1256 px wide (2x) screenshot
of a Marshmallow question as shown on stream: ground #E9A4A4, ink #343434, footer #B6B6B6.

    python -m replay.qa_card OUTPUT --text "質問\\n二行目" --scale 3 --logo LOGO.png
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from replay.core import ReplayError

DEFAULT_FONT = Path("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc")


@dataclass(frozen=True, kw_only=True)
class CardStyle:
    width: float = 628.0
    scale: float = 3.0
    background: str = "#E9A4A4"
    card: str = "#FFFFFF"
    ink: str = "#343434"
    footer_ink: str = "#B6B6B6"
    footer_text: str = "マシュマロ"
    font: Path = DEFAULT_FONT
    margin: float = 11.0  # the ground around the card
    top: float = 12.5
    card_height: float = 281.0
    radius: float = 12.0
    padding: float = 34.0  # the text's side inset in the card
    font_size: float = 25.0
    line_pitch: float = 47.0
    text_middle: float = 145.5  # the text block's centre below the image's top
    footer_size: float = 15.0
    footer_bottom: float = 19.5  # the footer's centre above the card's bottom
    logo: Path | None = None
    logo_size: float = 42.0
    logo_gap: float = 6.5
    bottom: float = 10.0


def lines(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    """``text``'s lines (at its own breaks), each wrapped by grapheme to ``width`` as the site
    wraps Japanese."""
    found: list[str] = []
    for line in text.split("\n"):
        current = ""
        for letter in line:
            if current and font.getlength(current + letter) > width:
                found.append(current)
                current = ""
            current += letter
        found.append(current)
    return found


def read_logo(path: Path) -> Image.Image:
    with Image.open(path) as image:
        return image.convert("RGBA")


def render(text: str, style: CardStyle) -> Image.Image:
    """The card as an RGB image ``style.width * style.scale`` pixels wide."""
    if not text.strip():
        raise ReplayError("A question card needs text")
    k = style.scale
    logo = None if style.logo is None else read_logo(style.logo)
    card_bottom = style.top + style.card_height
    height = card_bottom + style.bottom + (style.logo_gap + style.logo_size if logo else 0.0)
    image = Image.new("RGB", (round(style.width * k), round(height * k)), style.background)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (style.margin * k, style.top * k, (style.width - style.margin) * k, card_bottom * k),
        radius=style.radius * k,
        fill=style.card,
    )
    font = ImageFont.truetype(str(style.font), round(style.font_size * k))
    inner = (style.width - 2 * (style.margin + style.padding)) * k
    rows = lines(text, font, inner)
    first = (style.text_middle - (len(rows) - 1) * style.line_pitch / 2) * k
    for index, row in enumerate(rows):
        at = ((style.margin + style.padding) * k, first + index * style.line_pitch * k)
        draw.text(at, row, font=font, fill=style.ink, anchor="lm")
    footer = ImageFont.truetype(str(style.font), round(style.footer_size * k))
    draw.text((style.width / 2 * k, (card_bottom - style.footer_bottom) * k), style.footer_text,
              font=footer, fill=style.footer_ink, anchor="mm")  # fmt: skip
    if logo is not None:
        side = round(style.logo_size * k)
        logo = logo.resize((side, side), Image.Resampling.LANCZOS)  # the logo unaltered but sized
        corner = (round((style.width * k - side) / 2), round((card_bottom + style.logo_gap) * k))
        image.paste(logo, corner, logo)
    return image


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--text", required=True, help="the question; \\n breaks a line")
    parser.add_argument("--width", type=float, default=CardStyle.width, help="points")
    parser.add_argument("--scale", type=float, default=CardStyle.scale, help="pixels per point")
    parser.add_argument("--background", default=CardStyle.background)
    parser.add_argument("--card", default=CardStyle.card)
    parser.add_argument("--ink", default=CardStyle.ink)
    parser.add_argument("--footer-ink", default=CardStyle.footer_ink)
    parser.add_argument("--footer-text", default=CardStyle.footer_text)
    parser.add_argument("--font", type=Path, default=DEFAULT_FONT)
    parser.add_argument("--logo", type=Path, help="the service's logo image, drawn under the card")
    arguments = parser.parse_args(argv)
    style = CardStyle(
        width=arguments.width, scale=arguments.scale, background=arguments.background,
        card=arguments.card, ink=arguments.ink, footer_ink=arguments.footer_ink,
        footer_text=arguments.footer_text, font=arguments.font, logo=arguments.logo,
    )  # fmt: skip
    if arguments.output.exists():
        raise ReplayError(f"{arguments.output} exists already")
    render(arguments.text.replace("\\n", "\n"), style).save(arguments.output)
    print(arguments.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
