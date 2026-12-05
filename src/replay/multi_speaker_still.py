"""A multi-speaker vertical delivery whose picture is one fixed still of the source.

For streams whose characters are a static image (two VTubers' standing pictures beside a chat
column, 8VsPf99vRlk, 2026-11-11), managed apart from the single-speaker recording pipeline (user,
2026-10-20). The edit root's ``multi-speaker-config.json`` (``validated``) drives every step:

- **Picture** (``still``): the frame at ``still.at``, its ``still.crop`` (the characters, both
  faces) scaled to the 1080 px canvas width and placed at the bottom; above it the crop's top rows
  stretched and blurred, or the config's ``still.backdrop`` image (``backdrop``); one round icon
  per speaker cut from its ``face`` box, centred on its column at the top. The captions are drawn
  by the viewers below the icons, in the speaker's
  column, from a version-2 caption plan (``speaker_caption_plan`` with a ``Geometry``), so the
  icon sits with its speaker's captions and the characters stay clear of both. With
  ``captions.rows`` the picture has no icons: each speaker's icon (face ringed in its colour) is a
  file beside the still that the plan places by ``iconBox`` at the left of that speaker's row,
  and the viewers draw icons, names (below each icon, in the captions' style, from the caption
  edits' ``label``) and captions. A ``captions.banner`` is never in the picture either: the
  caption edits hold it as a text logo the viewers draw at the top with the captions' renderer,
  above the rows (docs/caption-plan.md "Caption edits"); a ``captions.logo`` likewise is the
  edits' picture logo, centred at the top. The rows keep to the side margins (``safe_margins``):
  each icon in from the left one as far as keeps its centred name inside it (``icon_inset``), its
  captions wrapped between the icon's column and the right one. Speakers who talk at once
  keep overlapping captions on their own rows; a caption is never cut short so another
  speaker can take the timeline.
- **Audio** (``delivered_audio``): the original mix, keeping the room's own sound (生活音). Only
  music is replaced by the separated voice (the BGM removal). Music is told from room sound by
  pitch: in a window of what separation left out of the voice, the strongest tone holds
  ``TONAL_PROMINENCE`` of the power and lies within ``TONAL_CENTS`` of an equal-tempered note;
  ``MUSIC_SECONDS`` of such windows, with breaks under ``MUSIC_JOIN_SECONDS``, are music. Measured
  on 8VsPf99vRlk: its opening BGM (D#5, E5, B4 peaks at -49 dBFS under the talk) holds 39 of the
  first 150 windows, the rest of the stream one to five per 150 (chance), while cooking and room
  noise is broadband.
- **Cuts** (``kept_spans``): a stretch is cut only when neither speech (recognized words) nor
  sound (the delivered audio ``SOUND_ABOVE_FLOOR_DB`` over the recording's own floor) is in it for
  ``MIN_CUT_SECONDS``, and the live chat shows no reaction to it: a gap whose comments, read
  ``CHAT_LAG`` later, reach the video's own ``CHAT_PERCENTILE`` per-minute rate is kept.
- **Speakers** (``replay.multi_speaker_assign``): each word's speaker from a diarization whose
  numbers the speakers' enrolled seconds name; a word without a clear speaker stays
  ``unassigned``. A caption holds one speaker's turn.

    python -m replay.multi_speaker_still still CONFIG FRAME.png OUT.png [--icons IMAGE.png]
    python -m replay.multi_speaker_still edit CONFIG MIX.wav VOCALS.wav LABELS SPEAKERS CHAT WORK
    python -m replay.multi_speaker_still render CONFIG WORK STILL.png MOVIE [--reuse EARLIER.mp4]
        [--source SOURCE.mp4]
    python -m replay.multi_speaker_still source WORK SOURCE.mp4 MOVIE [--within START END]
    python -m replay.multi_speaker_still logo IMAGE OUT.png

``--icons`` cuts the rows icons' ``face`` boxes from another image (a thumbnail drawn better
than any frame), else from the frame. ``edit`` writes ``WORK/edit.json`` (kept source spans,
music spans, cues on the delivery clock) and ``WORK/delivered.wav``; ``render`` writes the
delivery movie, its ``.srt`` and its caption plan with the derived ``.srt.speakers.json``, and
with rows its first caption edits (the names' style and any text logo); with ``--source`` it
also writes ``<stem>.source.json``, which ``source`` writes alone for an earlier delivery or a
slice of one. ``logo`` cuts a logo out of the plain page around it (the colour of its corner,
reached from the edges) into a transparent PNG cropped to it, the file a ``captions.logo`` names."""

import argparse
import bisect
import dataclasses
import hashlib
import io
import itertools
import json
import math
import os
import subprocess
import sys
import wave
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import numpy.typing as npt
from PIL import Image, ImageDraw, ImageFilter

from replay import (
    caption_layout_file,
    caption_plan,
    caption_revision,
    caption_safe_zone,
    speaker_caption_plan,
)
from replay.core import ReplayError
from replay.excitement import read_chat
from replay.multi_speaker_config import (
    Config,
    Label,
    Span,
    Speaker,
    load,
    read_labels,
    read_mono,
)
from replay.recordings import record
from replay.speaker_subtitles import SpeakerCue

CANVAS = (1080, 1920)
FILL_SIGMA = 40  # the stretched rows above the picture, softened into a plain backdrop
FILL_ROWS = 4
FEATHER_ROWS = 96  # the picture's top edge fades into the backdrop over these rows
RING_SHARE = 4 / 150  # the icon's white ring, as the plan icons draw it
BLOCK_SECONDS = 0.5
FLOOR_PERCENTILE = 10  # the recording's own floor: its quietest tenth
SOUND_ABOVE_FLOOR_DB = 12.0
MUSIC_SECONDS = 20.0
MUSIC_JOIN_SECONDS = 8.0
MUSIC_WINDOW_SECONDS = 2.0
MUSIC_BAND = (150.0, 4000.0)  # Hz: above hum, below the hiss of room noise
TONAL_PROMINENCE = 0.05
TONAL_CENTS = 15.0
MUSIC_FLOOR_DB = -60.0  # a residual this quiet is nothing anyone hears
MUSIC_REMOVED_DB = 6.0  # the voice this far below the mix: the separator took music out there
MUSIC_REMOVED_SECONDS = 1.0  # shorter dips sit between words, not in music
MUSIC_REMOVED_GAP_SECONDS = 1.0  # a break this short inside one stretch of removed music
MIN_CUT_SECONDS = 1.5
PAD_SECONDS = 0.3  # kept around speech and sound, so word tails and decays stay
CHAT_LAG = (2.0, 15.0)  # comments react this long after what they see
CHAT_PERCENTILE = 90
CHAT_MINIMUM = 2  # comments: one alone is no reaction
PHRASE_ENDS = ("、", "。", "?", "!", "？", "！", "…")
TURN_GAP = 0.6  # seconds of pause that end a caption turn
WORD_PIECE_GAP = 0.15  # seconds: pieces of one recognized word this close are one saying
FADE_SECONDS = 0.01  # at each join, so a cut never clicks
FRAME_SECONDS = 1 / 30
SOURCE_VERSION = 1
NAME_SHARE = 0.18  # a rows icon's name, of the icon size
ROW_LINES = 3  # a row caption wraps into at most this many lines (user, 2026-11-12)
# A recognized word is said in at most this long per grapheme: a longer label holds a pause or
# the other voice before it (「い」 over 2 s before 「っぱいお食べ」), so it starts this late.
SPOKEN_GRAPHEME_SECONDS = 0.4
NAME_GAP = 6
ROW_RING_SHARE = 6 / 150  # a rows icon's ring, in its speaker's colour
WHITE, BLACK = "#FFFFFF", "#000000"
SILENT_DB = -120.0
PERCENT = 100.0
BANNER_WEIGHT = 0.03  # of the size: how far the text logo's face grows past the glyphs (bolder)
BANNER_OUTLINE = 0.06  # of the size: the text logo's one white outline, wide enough to read
SCENE_STEP = 24  # a channel step past the backdrop's own smooth gradient: something drawn
SCENE_SHARE = 0.02  # of a row's pixels so changed: the scene (the characters) begins there
# A full-height kana or kanji's top above the baseline, in em (NotoSansJP Bold, measured on a
# burned frame, rFIx2h_yonE 2026-11-13): a row's caption outline starts this high.
GLYPH_TOP_EM = 0.871
EDITS_SUFFIX = ".caption-edits.json"  # CaptionEdits (native/caption-render) beside the plan
PAGE_STEP = 24  # a channel step from a logo's corner colour that is still its plain page


def column_centres(count: int) -> list[float]:
    """Each speaker column's centre x on the canvas, equal columns left to right."""
    return [(index + 0.5) * CANVAS[0] / count for index in range(count)]


def panel_height(config: Config) -> int:
    """The bottom panel's height: the crop (with ``panels``, each speaker's window) at the
    canvas (each panel's) width, rounded to even."""
    _, _, width, height = config.crop
    if config.panels is not None:
        width, canvas = config.panels
        return 2 * round(height * canvas / width / 2)
    return 2 * round(height * CANVAS[0] / width / 2)


def panel_masks(config: Config) -> list[tuple[int, Image.Image]]:
    """With ``panels``, each speaker's panel left to right: its canvas x and its mask, the top
    edge feathered like the still's and each later panel fading in over the overlap (no seam)."""
    if config.panels is None:
        raise ReplayError("The config has no panels")
    canvas, lower = config.panels[1], panel_height(config)
    count = len(config.speakers)
    if canvas > CANVAS[0] or canvas * count < CANVAS[0]:
        raise ReplayError("The panels do not fill the canvas width without leaving it")
    overlap = (canvas * count - CANVAS[0]) // max(1, count - 1)
    feather = np.asarray(feather_mask(canvas, lower), np.float32)
    ramp = np.clip((np.arange(canvas) + 0.5) / max(1, overlap), 0.0, 1.0)
    found = []
    for index in range(count):
        mask = feather * ramp if index else feather
        found.append(((canvas - overlap) * index, Image.fromarray(mask.astype(np.uint8), "L")))
    return found


def feather_mask(width: int, height: int) -> Image.Image:
    """A panel's mask: opaque, its top ``FEATHER_ROWS`` fading in from transparent."""
    mask = Image.new("L", (width, height), 255)
    mask.paste(Image.linear_gradient("L").resize((width, FEATHER_ROWS)), (0, 0))
    return mask


def scene(
    source: Image.Image, config: Config, lower: int
) -> list[tuple[int, Image.Image, Image.Image]]:
    """The still's panels as (canvas x, picture, mask): the crop at the canvas width, or with
    ``panels`` each speaker's window at rest, the first at the crop's left, the last at its
    right."""
    x, y, width, height = config.crop
    if config.panels is None:
        panel = source.crop((x, y, x + width, y + height)).resize(
            (CANVAS[0], lower), Image.Resampling.LANCZOS)  # fmt: skip
        return [(0, panel, feather_mask(CANVAS[0], lower))]
    own, canvas = config.panels
    step = (width - own) / max(1, len(config.speakers) - 1)
    return [(at, source.crop((round(x + index * step), y, round(x + index * step) + own,
                              y + height)).resize((canvas, lower), Image.Resampling.LANCZOS), mask)
            for index, (at, mask) in enumerate(panel_masks(config))]  # fmt: skip


def backdrop(config: Config, panel: Image.Image) -> Image.Image:
    """What lies above the characters: the config's ``still.backdrop``, else the panel's top rows
    stretched over the canvas and softened into a plain backdrop."""
    if config.backdrop is None:
        rows = panel.crop((0, 0, panel.width, FILL_ROWS)).resize(CANVAS)
        return rows.filter(ImageFilter.GaussianBlur(FILL_SIGMA))
    with Image.open(config.backdrop) as image:
        if image.size != CANVAS:
            raise ReplayError(f"{config.backdrop} is not the canvas size {CANVAS}")
        return image.convert("RGB")


def caption_top(config: Config) -> int:
    return config.icon_top + config.icon_size + config.gap


def round_icon(face: Image.Image, size: int) -> Image.Image:
    """The face filling a disc inside a white ring, transparent outside."""
    ring = max(2, round(size * RING_SHARE))
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    disc = Image.new("L", (size, size), 0)
    ImageDraw.Draw(disc).ellipse((0, 0, size - 1, size - 1), fill=255)
    icon.paste((255, 255, 255, 255), (0, 0), disc)
    inner = size - 2 * ring
    mask = Image.new("L", (inner, inner), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, inner - 1, inner - 1), fill=255)
    icon.paste(face.convert("RGB").resize((inner, inner), Image.Resampling.LANCZOS),
               (ring, ring), mask)  # fmt: skip
    return icon


def still(frame: Image.Image, config: Config) -> Image.Image:
    """The delivery's picture: the characters at the bottom, a soft backdrop above them and each
    speaker's round icon at the top of its column."""
    x, y, width, height = config.crop
    if x + width > frame.width or y + height > frame.height:
        raise ReplayError("The still's crop lies outside the frame")
    source = frame.convert("RGB")
    lower = panel_height(config)
    upper = CANVAS[1] - lower
    if upper < (rows_bottom(config) if config.rows else caption_top(config)):
        raise ReplayError("The characters leave no room above them for the captions")
    panels = scene(source, config, lower)
    picture = backdrop(config, panels[0][1])
    for at, panel, mask in panels:
        picture.paste(panel, (at, upper), mask)
    if header_height(config) and not config.rows:
        raise ReplayError("A logo needs captions.rows below it")
    if config.rows:  # the viewers draw each row's icon from the caption plan
        return picture
    centres = column_centres(len(config.speakers))
    for person, centre in zip(config.speakers, centres, strict=True):
        fx, fy, fw, fh = person.face
        icon = round_icon(source.crop((fx, fy, fx + fw, fy + fh)), config.icon_size)
        picture.paste(icon, (round(centre - config.icon_size / 2), config.icon_top), icon)
    return picture


def geometry(config: Config, floor: int | None = None) -> speaker_caption_plan.Geometry:
    """Columns under the icons at the top, or with ``captions.rows`` one row per speaker, top
    first, its icon at the left and its captions starting beside it (a chat's rows), placed as
    ``row_tops`` places them above ``floor``."""
    if config.rows:
        shift = ink_shift(config.font_size)
        tops = {who: top - shift for who, top in row_tops(config, floor).items()}
        start = (safe_margins(config)[0] + icon_column(config) + NAME_GAP + config.gap
                 + rim(config.font_size) - CANVAS[0] / 2)  # fmt: skip
        return speaker_caption_plan.Geometry(
            lanes=dict.fromkeys(config.rows, start), font_size=config.font_size,
            wrap=config.wrap, top=tops[config.rows[0]], unassigned_top=config.unassigned_top,
            tops=tops, left=True,
        )  # fmt: skip
    centres = column_centres(len(config.speakers))
    lanes = {
        person.id: centre - CANVAS[0] / 2
        for person, centre in zip(config.speakers, centres, strict=True)
    }
    return speaker_caption_plan.Geometry(
        lanes=lanes, font_size=config.font_size, wrap=config.wrap,
        top=caption_top(config), unassigned_top=config.unassigned_top,
    )  # fmt: skip


def rim(size: float) -> float:
    """The captions' outer outline at ``size``: how far it reaches past the glyphs."""
    return float(str(speaker_caption_plan.lane_style(CANVAS[0], size)["rim"]))


def ink_shift(size: float) -> float:
    """How far below a caption box's top its first line's outline starts (``GLYPH_TOP_EM``):
    a row's captions start this much above it, so their outline's top is the icon's top."""
    return (caption_layout_file.PADDING
            + (caption_layout_file.EM_ASCENT - GLYPH_TOP_EM) * size - rim(size))  # fmt: skip


def row_height(size: float) -> float:
    """A row caption's box at ``size``: the tallest a caption of ``ROW_LINES`` lines is."""
    return (
        caption_layout_file.EM_LINE_HEIGHT + (ROW_LINES - 1) * caption_layout_file.EM_ADVANCE
    ) * size


def fitted(config: Config, floor: int) -> Config:
    """``config`` with its row captions at the largest whole size at which every row of
    ``ROW_LINES`` lines fits between the frame's top and ``floor`` (the scene's top), ``gap``
    apart and at least ``iconTop`` from both, and ``ROW_LINES`` lines inside the side margins
    hold the longest cue (``2 * wrap`` full-width graphemes); never below its ``fontSize``."""
    rows = len(config.rows)
    header = header_height(config)
    room = (floor - 2 * config.icon_top - (header + config.gap if header else 0)
            - (rows - 1) * config.gap) / rows  # fmt: skip
    tall = room / row_height(1.0)
    # ``row_width`` loses the outline on both sides, which grows with the size it allows
    wide = ROW_LINES * text_width(config) / (2 * config.wrap + 2 * ROW_LINES * rim(1.0))
    return dataclasses.replace(config, font_size=max(config.font_size, math.floor(min(tall, wide))))


def icon_inset(config: Config) -> int:
    """How far a rows icon sits in from its column's sides: the widest name, centred under it in
    the captions' style at ``NAME_SHARE`` of the icon, then stays inside the column."""
    size = NAME_SHARE * config.icon_size
    widest = max(len(caption_revision.graphemes(person.name)) for person in config.speakers)
    return max(0, math.ceil((widest * size + 2 * rim(size) - config.icon_size) / 2))


def icon_column(config: Config) -> int:
    """A rows icon's column: the icon and its inset on each side."""
    return config.icon_size + 2 * icon_inset(config)


def text_width(config: Config) -> float:
    """A row's glyphs: the frame less the side margins, the icon's column, the gap and the name
    gap, which keeps the text off both its icon and the margin."""
    left, right = safe_margins(config)
    return CANVAS[0] - left - right - icon_column(config) - config.gap - 2 * NAME_GAP


def icon_height(config: Config) -> int:
    """A rows icon's box: its disc and room for its speaker's name, which the viewers draw."""
    return config.icon_size + NAME_GAP + round(2 * NAME_SHARE * config.icon_size)


def safe_margins(config: Config) -> tuple[int, int]:
    """The text's side margins in pixels: the config's percents, else the frame's own."""
    if config.safe_percents is None:
        return caption_safe_zone.safe_zone(*CANVAS)
    left, right = config.safe_percents
    return round(left * CANVAS[0] / PERCENT), round(right * CANVAS[0] / PERCENT)


def banner_style(config: Config) -> dict[str, object]:
    """The text logo's plan style: the captions' at its size, with its face grown by
    ``BANNER_WEIGHT`` of the size (bolder), one white outline of ``BANNER_OUTLINE`` and a second,
    outer one of no width (black, its colour kept for the viewers to change), no shadow (user,
    2026-11-12), in its colours."""
    if config.banner is None:
        raise ReplayError("The config has no text logo")
    base = speaker_caption_plan.lane_style(CANVAS[0], config.font_size)
    factor = config.banner.font_size / float(str(base["fontSize"]))
    scaled = {key: float(str(base[key])) * factor for key in ("shadowOffsetY", "shadowSigma")}
    weight = config.banner.font_size * BANNER_WEIGHT
    white = weight + config.banner.font_size * BANNER_OUTLINE
    return {**base, **scaled, "fontSize": config.banner.font_size, "faceGrow": weight,
            "keyline": weight, "whiteBorder": white, "rim": white, "shadowOpacity": 0.0,
            "whiteBorderColor": WHITE, "rimColor": BLACK,
            "gradientTop": config.banner.color_top,
            "gradientBottom": config.banner.color_bottom}  # fmt: skip


def header_height(config: Config) -> int:
    """The height of what sits at the top above the rows: the picture logo or the text logo."""
    if config.logo is not None:
        return config.logo.height
    return 0 if config.banner is None else banner_height(config)


def banner_height(config: Config) -> int:
    """The text logo's block: one line of the font with its rim above and below."""
    style = banner_style(config)
    size, rim = float(str(style["fontSize"])), float(str(style["rim"]))
    return math.ceil(caption_layout_file.EM_ADVANCE * size + 2 * rim)


def row_box(config: Config) -> int:
    """A row's height: a two-line caption or the icon, whichever is taller."""
    return math.ceil(max(row_height(config.font_size), icon_height(config)))


def row_tops(config: Config, floor: int | None = None) -> dict[str, int]:
    """Each speaker's row top in ``captions.rows`` order, ``gap`` apart. Given the ``scene_top``
    as ``floor``, the block sits halfway between the logo's
    bottom and the scene, when that leaves at least ``gap`` on each side (else right below the
    logo); without a logo, halfway between the frame's top edge and the scene, never above
    ``iconTop`` (user, 2026-11-12)."""
    step = row_box(config) + config.gap
    block = (len(config.rows) - 1) * step + row_box(config)
    header = header_height(config)
    if not header:
        top = config.icon_top if floor is None else max(config.icon_top, (floor - block) // 2)
        return {who: top + index * step for index, who in enumerate(config.rows)}
    logo_bottom = config.icon_top + header
    top = logo_bottom + config.gap
    if floor is not None:
        free = floor - logo_bottom - block
        if free >= 2 * config.gap:
            top = logo_bottom + free // 2
    return {who: top + index * step for index, who in enumerate(config.rows)}


def scene_top(picture: Image.Image) -> int:
    """The first row of the still that differs from its plain backdrop (its top row): where the
    characters and whatever is drawn with them begin, measured on the picture itself."""
    pixels = np.asarray(picture.convert("RGB"), dtype=np.int16)
    changed = (np.abs(pixels - pixels[0]).max(axis=2) > SCENE_STEP).mean(axis=1) > SCENE_SHARE
    found = np.flatnonzero(changed)
    return int(found[0]) if found.size else picture.height


def row_width(config: Config) -> float:
    """A row caption's line width: ``text_width`` less the outline on each side, so the margins,
    the gap and the name gap reach the outline, not the glyphs."""
    return text_width(config) - 2 * rim(config.font_size)


def luminance(colour: str) -> float:
    """WCAG relative luminance of ``#RRGGBB``."""
    channels = [int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    """WCAG contrast ratio of two ``#RRGGBB`` colours."""
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def contrasted(
    plan: dict[str, object], config: Config
) -> tuple[dict[str, object], dict[str, object]]:
    """``plan`` with each speaker that has a config ``keyline`` drawn with that black keyline in
    its titles' own style (the white band thinner by as much, the outline unmoved), and each
    speaker's ratios: its fill's worst against white (the band) and against black (a keyline)."""
    base = record(plan["style"])
    size = float(str(base["fontSize"]))
    keylines = {person.id: person.keyline for person in config.speakers}
    found: dict[str, object] = {}
    styles: dict[str, dict[str, object]] = {}
    for item in caption_plan.rows(plan["speakers"], "speakers"):
        who = str(item["id"])
        fills = [str(item["colorTop"]), str(item["colorBottom"])]
        white, black = (
            min(contrast(f, WHITE) for f in fills),
            min(contrast(f, BLACK) for f in fills),
        )
        keyline = float(str(base["keyline"]))
        share = keylines.get(who)
        if share is not None:
            keyline = min(max(keyline, share * size), float(str(base["whiteBorder"])))
            styles[who] = {**base, "keyline": keyline}
        found[who] = {"fillOnWhite": round(white, 2), "fillOnBlack": round(black, 2),
                      "keyline": round(keyline, 2)}  # fmt: skip
    titles = [{**title, "style": styles[str(title["speaker"])]}
              if str(title.get("speaker")) in styles else title
              for title in caption_plan.rows(plan["titles"], "titles")]  # fmt: skip
    return caption_plan.validate({**plan, "titles": titles}), found


def paged(plan: dict[str, object], width: float, joins: Sequence[int] = ()) -> dict[str, object]:
    """Each speaker's titles paged and wrapped anew at natural breaks, at most ``ROW_LINES``
    lines of ``width`` (the single-speaker revision's ``caption_revision.natural_pages``), so a
    row never runs into the next. A row's first line stays at its top whatever the page's lines.
    No page holds titles from both sides of a ``joins`` frame (a clip's joined ranges), and no
    break splits a speaker's name (one the dictionary lacks reads as pieces: "み|らい|ちゃ")."""
    rate = caption_plan.integer(plan["rate"], "rate")
    titles = caption_plan.rows(plan["titles"], "titles")
    found = [title for title in titles if "speaker" not in title]
    speakers = caption_plan.rows(plan["speakers"], "speakers")
    names = [str(item["name"]) for item in speakers]
    for item in speakers:
        own = [title for title in titles if title.get("speaker") == item["id"]]
        for part in itertools.groupby(own, key=lambda title: joined_part(title, joins)):
            pages = caption_revision.natural_pages(
                list(part[1]), record(plan["style"]), width=width, rate=rate, terms=names,
                lines=ROW_LINES,
            )  # fmt: skip
            found += [{**page, "y": own[0]["y"]} for page in pages]
    found.sort(key=lambda title: int(str(title["startFrame"])))
    return caption_plan.validate({**plan, "titles": found})


def voiced(plan: dict[str, object], voice: caption_revision.VoiceMap) -> dict[str, object]:
    """Each row's pages with their first grapheme at the start of its voice (``caption_revision``'s
    ``voice_aligned``, row by row). A page never moves back over another row's grapheme: that
    voice is the other speaker's."""
    rate = caption_plan.integer(plan["rate"], "rate")
    titles = caption_plan.rows(plan["titles"], "titles")
    found: list[dict[str, object]] = []
    for who in dict.fromkeys(title.get("speaker") for title in titles):
        own = [title for title in titles if title.get("speaker") == who]
        heard = [
            frame
            for title in titles
            if title.get("speaker") != who
            for frame in caption_revision.onset_frames(title)
        ]
        kept: list[dict[str, object]] = []
        for title, moved in zip(own, caption_revision.voice_aligned(own, voice, rate), strict=True):
            span = (
                caption_revision.onset_frames(moved)[0],
                caption_revision.onset_frames(title)[0],
            )
            taken = any(span[0] <= frame < span[1] for frame in heard)
            kept.append(title if taken else {**moved, "endFrame": title["endFrame"]})
        for title, after in itertools.pairwise(kept):
            end = min(int(str(title["endFrame"])), int(str(after["startFrame"])))
            found.append({**title, "endFrame": end})
        found += kept[-1:]
    found.sort(key=lambda title: int(str(title["startFrame"])))
    return caption_plan.validate({**plan, "titles": found})


def logo_cutout(image: Image.Image) -> Image.Image:
    """``image`` with its plain page (within ``PAGE_STEP`` of its top-left corner's colour and
    reached from its edges) transparent, cropped to what is left."""
    pixels = np.asarray(image.convert("RGB"), np.int16)
    alpha = np.where(outside(np.abs(pixels - pixels[0, 0]).max(axis=2) <= PAGE_STEP), 0, 255)
    cut = Image.fromarray(np.dstack([pixels, alpha]).astype(np.uint8), "RGBA")
    box = cut.getchannel("A").getbbox()
    if box is None:
        raise ReplayError("The logo image is all page")
    return cut.crop(box)


def outside(page: npt.NDArray[np.bool_]) -> npt.NDArray[np.bool_]:
    """The ``page`` pixels connected to the image's edges through page pixels: each pass takes
    every run of page pixels along a row, then a column, that touches one already reached."""
    reached = np.zeros_like(page)
    for edge in (np.s_[0, :], np.s_[-1, :], np.s_[:, 0], np.s_[:, -1]):
        reached[edge] = page[edge]
    while True:
        before = reached
        for grid in (page, page.T):
            rows = np.arange(grid.shape[0])[:, None] * (grid.shape[1] + 1)
            runs = np.cumsum(~grid, axis=1) + rows  # a key per run of page pixels
            seen = reached if grid is page else reached.T
            touched = grid & np.isin(runs, runs[seen])
            reached = touched if grid is page else touched.T
        if np.array_equal(reached, before):
            return reached


def write_logo(config: Config, movie: Path) -> tuple[dict[str, object], Path]:
    """The config's logo at its width beside ``movie`` (``<stem>.logo-<sha12>.png``) and the
    caption edits' ``logo`` that draws it centred at ``iconTop``."""
    if config.logo is None:
        raise ReplayError("The config has no picture logo")
    width, height = config.logo.width, config.logo.height
    with Image.open(config.logo.path) as image:
        scaled = image.convert("RGBA").resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    scaled.save(buffer, "PNG")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    path = movie.with_name(f"{movie.stem}.logo-{digest[:12]}.png")
    path.write_bytes(data)
    return {"image": path.name, "imageSha256": digest,
            "box": [(CANVAS[0] - width) // 2, config.icon_top, width, height]}, path  # fmt: skip


def joined_part(title: dict[str, object], joins: Sequence[int]) -> int:
    """How many ``joins`` frames ``title`` starts at or after: the joined range it belongs to."""
    return bisect.bisect_right(joins, int(str(title["startFrame"])))


def rows_bottom(config: Config) -> int:
    return row_tops(config)[config.rows[-1]] + row_box(config)


def name_icon(face: Image.Image, config: Config, person: Speaker) -> Image.Image:
    """A rows icon: the face in a disc ringed in the speaker's colour; the viewers draw the name."""
    size = config.icon_size
    colour = person.color or WHITE
    ring = max(2, round(size * ROW_RING_SHARE))
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    disc = Image.new("L", (size, size), 0)
    ImageDraw.Draw(disc).ellipse((0, 0, size - 1, size - 1), fill=255)
    icon.paste(colour, (0, 0), disc)
    inner = size - 2 * ring
    mask = Image.new("L", (inner, inner), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, inner - 1, inner - 1), fill=255)
    icon.paste(face.convert("RGB").resize((inner, inner), Image.Resampling.LANCZOS),
               (ring, ring), mask)  # fmt: skip
    return icon


def icon_path(still_png: Path, who: str) -> Path:
    return still_png.with_name(f"{still_png.stem}.speaker-{who}.png")


def write_icons(frame: Image.Image, config: Config, still_png: Path) -> list[Path]:
    """Each speaker's rows icon beside the still, where ``render`` finds it."""
    source = frame.convert("RGB")
    written = []
    for person in config.speakers:
        fx, fy, fw, fh = person.face
        path = icon_path(still_png, person.id)
        name_icon(source.crop((fx, fy, fx + fw, fy + fh)), config, person).save(path)
        written.append(path)
    return written


def speaker_table(
    config: Config, still_png: Path | None = None, floor: int | None = None
) -> dict[str, object]:
    """The plan's speakers; with rows, each one's icon beside ``still_png`` and its box, placed
    as ``row_tops`` places them above ``floor``."""
    tops = row_tops(config, floor) if config.rows else {}
    left = safe_margins(config)[0]
    if config.rows:  # the icon keeps the name gap off the margin, and its column's inset
        left += max(NAME_GAP, icon_inset(config))
    found = []
    for person in config.speakers:
        item: dict[str, object] = {"id": person.id, "name": person.name}
        if person.color:
            item["color"] = person.color
        if config.rows and still_png is not None:
            path = icon_path(still_png, person.id).resolve()
            item |= {"icon": str(path), "iconSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     caption_plan.ICON_BOX: [left, tops[person.id], config.icon_size,
                                              icon_height(config)]}  # fmt: skip
        found.append(item)
    return {"speakers": found}


def block_levels(samples: npt.NDArray[np.float32], rate: int) -> npt.NDArray[np.float64]:
    """dBFS of each ``BLOCK_SECONDS`` block of mono samples (the last partial block too)."""
    size = round(BLOCK_SECONDS * rate)
    count = math.ceil(len(samples) / size)
    padded = np.zeros(count * size, np.float64)
    padded[: len(samples)] = samples
    power = (padded.reshape(count, size) ** 2).mean(axis=1)
    with np.errstate(divide="ignore"):
        levels = 10 * np.log10(power)
    return np.asarray(np.maximum(levels, SILENT_DB), np.float64)


def runs(flags: Sequence[bool]) -> list[tuple[int, int]]:
    """``[first, end)`` block indices of each run of true flags."""
    found: list[tuple[int, int]] = []
    start: int | None = None
    for index, flag in enumerate([*flags, False]):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            found.append((start, index))
            start = None
    return found


def joined(found: Sequence[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for first, end in found:
        if merged and first - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((first, end))
    return merged


def floor_of(levels: npt.NDArray[np.float64]) -> float:
    return float(np.percentile(levels, FLOOR_PERCENTILE))


def tonal(residual: npt.NDArray[np.float32], rate: int) -> list[bool]:
    """Each ``MUSIC_WINDOW_SECONDS`` window of the residual: does a musical note dominate it?"""
    size = round(MUSIC_WINDOW_SECONDS * rate)
    frequencies = np.fft.rfftfreq(size, 1 / rate)
    band = (frequencies > MUSIC_BAND[0]) & (frequencies < MUSIC_BAND[1])
    if not band.any():
        return []  # a rate this low holds no note of the band
    taper = np.hanning(size)
    flags = []
    for first in range(0, len(residual) - size + 1, size):
        window = residual[first : first + size].astype(np.float64)
        power = np.abs(np.fft.rfft(window * taper))[band] ** 2
        level = 10 * np.log10(max(float((window**2).mean()), 1e-12))
        strongest = int(power.argmax())
        cents = 1200 * math.log2(float(frequencies[band][strongest]) / 440)
        flags.append(
            level >= MUSIC_FLOOR_DB
            and power[strongest] >= TONAL_PROMINENCE * power.sum()
            and abs(cents - 100 * round(cents / 100)) < TONAL_CENTS
        )
    return flags


def removed_spans(
    mix: npt.NDArray[np.float32], voice: npt.NDArray[np.float32], rate: int
) -> list[Span]:  # fmt: skip
    """Where the separated voice is well below the mix: the music the separator took out.

    A separator that removes the music leaves the voice that much quieter there. Where it does
    not, the voice is the mix again and splicing it would only scramble the speech, so the music
    is measured, not guessed from the residual's tone: ``replay.bgm_separation``'s output for
    youtube-t__ULrIUydE (2026-11-15) was the mix itself outside the spans that vanish here.
    """
    size = round(BLOCK_SECONDS * rate)
    count = min(len(mix), len(voice)) // size
    if count == 0:
        return []
    mix_power = (mix[: count * size].reshape(count, size) ** 2).mean(axis=1)
    voice_power = (voice[: count * size].reshape(count, size) ** 2).mean(axis=1)
    drop = 10 * np.log10(np.maximum(mix_power, 1e-12) / np.maximum(voice_power, 1e-12))
    found = joined(
        runs((drop >= MUSIC_REMOVED_DB).tolist()), round(MUSIC_REMOVED_GAP_SECONDS / BLOCK_SECONDS)
    )
    return [
        (first * BLOCK_SECONDS, end * BLOCK_SECONDS)
        for first, end in found
        if (end - first) * BLOCK_SECONDS >= MUSIC_REMOVED_SECONDS
    ]


def music_spans(flags: Sequence[bool]) -> list[Span]:
    """Stretches of musical windows lasting ``MUSIC_SECONDS``, breaks under
    ``MUSIC_JOIN_SECONDS`` joined."""
    found = joined(runs(flags), round(MUSIC_JOIN_SECONDS / MUSIC_WINDOW_SECONDS))
    return [(first * MUSIC_WINDOW_SECONDS, end * MUSIC_WINDOW_SECONDS) for first, end in found
            if (end - first) * MUSIC_WINDOW_SECONDS >= MUSIC_SECONDS]  # fmt: skip


def chat_threshold(offsets: Sequence[float], duration: float) -> float:
    """Comments a second at the video's own ``CHAT_PERCENTILE`` per-minute rate."""
    minutes = max(1, math.ceil(duration / 60))
    counts = np.bincount(np.minimum((np.asarray(offsets) // 60).astype(int), minutes - 1),
                         minlength=minutes)  # fmt: skip
    return float(np.percentile(counts, CHAT_PERCENTILE)) / 60


def chat_reacts(gap: Span, offsets: Sequence[float], threshold: float) -> bool:
    """The chat reacted to the gap: its lagged window holds the video's high rate of comments."""
    first, last = gap[0] + CHAT_LAG[0], gap[1] + CHAT_LAG[1]
    count = sum(1 for offset in offsets if first <= offset < last)
    return count >= max(CHAT_MINIMUM, threshold * (last - first))


def kept_spans(
    levels: npt.NDArray[np.float64],
    labels: Sequence[Label],
    offsets: Sequence[float],
    duration: float,
) -> tuple[list[Span], list[dict[str, object]]]:
    """The source spans the delivery keeps, and every quiet gap with why it was cut or kept."""
    active = (levels >= floor_of(levels) + SOUND_ABOVE_FLOOR_DB).tolist()
    for label in labels:
        first = int(label.start / BLOCK_SECONDS)
        for index in range(first, min(len(active), math.ceil(label.end / BLOCK_SECONDS))):
            active[index] = True
    threshold = chat_threshold(offsets, duration)
    gaps: list[dict[str, object]] = []
    cuts: list[Span] = []
    for first, end in runs([not flag for flag in active]):
        start = 0.0 if first == 0 else first * BLOCK_SECONDS + PAD_SECONDS
        stop = duration if end == len(active) else end * BLOCK_SECONDS - PAD_SECONDS
        stop = min(stop, duration)
        if stop - start < MIN_CUT_SECONDS:
            continue
        reacted = chat_reacts((start, stop), offsets, threshold)
        gaps.append({"start": start, "end": stop, "cut": not reacted,
                     "reason": "chat" if reacted else "quiet"})  # fmt: skip
        if not reacted:
            cuts.append((start, stop))
    kept: list[Span] = []
    cursor = 0.0
    for start, stop in cuts:
        if start > cursor:
            kept.append((cursor, start))
        cursor = stop
    if cursor < duration:
        kept.append((cursor, duration))
    return kept, gaps


def to_delivery(seconds: float, kept: Sequence[Span]) -> float | None:
    """A source time on the delivery clock, or None inside a cut."""
    elapsed = 0.0
    for start, end in kept:
        if start <= seconds <= end:
            return elapsed + seconds - start
        elapsed += end - start
    return None


def sliced(kept: Sequence[Span], start: float, end: float) -> list[Span]:
    """The source spans that delivery seconds ``start`` to ``end`` play, in order."""
    found: list[Span] = []
    elapsed = 0.0
    for first, last in kept:
        begin, stop = max(start, elapsed), min(end, elapsed + last - first)
        if stop > begin:
            found.append((first + begin - elapsed, first + stop - elapsed))
        elapsed += last - first
    return found


def source_record(movie: Path, kept: Sequence[Span]) -> dict[str, object]:
    """``<stem>.source.json``: the source movie and the spans of it the delivery plays back to
    back (docs/operations.md "Moving characters"), so a viewer can open the original at a time."""
    spans = [[round(start, 6), round(end, 6)] for start, end in kept]
    return read_source({"version": SOURCE_VERSION, "movie": str(movie.resolve()), "kept": spans})


def read_source(document: object) -> dict[str, object]:
    """``document`` if it is a valid source record: an absolute movie and ordered, non-overlapping
    spans, each longer than nothing."""
    if not isinstance(document, dict) or document.get("version") != SOURCE_VERSION:
        raise ReplayError(f"A source record is version {SOURCE_VERSION}")
    movie, kept = document.get("movie"), document.get("kept")
    if not isinstance(movie, str) or not Path(movie).is_absolute():
        raise ReplayError("A source record's movie is an absolute path")
    if not isinstance(kept, list) or not kept:
        raise ReplayError("A source record keeps at least one span")
    last = 0.0
    for span in kept:
        if not (isinstance(span, list) and len(span) == 2
                and all(isinstance(item, (int, float)) and not isinstance(item, bool)
                        for item in span)):  # fmt: skip
            raise ReplayError("A source record's spans are [start, end] seconds")
        if not last <= span[0] < span[1]:
            raise ReplayError("A source record's spans are ordered and never overlap")
        last = span[1]
    return document


def write_source(movie: Path, source: Path, kept: Sequence[Span]) -> Path:
    path = movie.with_name(f"{movie.stem}.source.json")
    path.write_text(json.dumps(source_record(source, kept)) + "\n", encoding="utf-8")
    return path


def whole_words(labels: Sequence[Label], speakers: Sequence[str]) -> list[str]:
    """``speakers`` with a word recognized in pieces ("マ" "ジ") said by one speaker: a
    one-grapheme piece next to the rest of its word (``caption_revision.splits_word``) takes the
    speaker of that rest, the later piece the earlier's when both are one grapheme. Diarization's
    turns can fall between the pieces, and a caption would then cut the word in two."""
    owners = list(speakers)
    order = sorted(range(len(labels)), key=lambda index: labels[index].start)
    for first, second in itertools.pairwise(order):
        left, right = labels[first], labels[second]
        if (
            owners[first] == owners[second]
            or right.start - left.end >= WORD_PIECE_GAP
            or not caption_revision.splits_word(left.text, right.text)
        ):
            continue
        if len(caption_revision.graphemes(caption_revision.unspaced(right.text))) == 1:
            owners[second] = owners[first]
        else:
            owners[first] = owners[second]
    return owners


def turns(labels: Sequence[Label], speakers: Sequence[str]) -> list[tuple[str, list[Label]]]:
    """Each speaker's labels on their own, split where that voice pauses ``TURN_GAP``: words spoken
    at once by the other speaker never cut a turn into fragments."""
    grouped: list[tuple[str, list[Label]]] = []
    last: dict[str, int] = {}
    for label, who in sorted(zip(labels, speakers, strict=True), key=lambda pair: pair[0].start):
        open_turn = last.get(who)
        if open_turn is not None and label.start - grouped[open_turn][1][-1].end < TURN_GAP:
            grouped[open_turn][1].append(label)
        else:
            last[who] = len(grouped)
            grouped.append((who, [label]))
    return grouped


def breaks_after(label: Label, following: Label) -> bool:
    """A caption may end after ``label``: at its punctuation or before a new recognized phrase
    (Whisper starts each with a space)."""
    return label.text.rstrip().endswith(PHRASE_ENDS) or following.text.startswith(" ")


def boundary(piece: Sequence[Label], following: Label) -> int:
    """Where ``piece`` ends best: after its last phrase boundary in its second half, else whole."""
    after = [*piece[1:], following]
    for index in range(len(piece) - 1, len(piece) // 2 - 1, -1):
        if breaks_after(piece[index], after[index]):
            return index + 1
    return len(piece)


def pieces(group: Sequence[Label], limit: int) -> list[list[Label]]:
    """``group`` in captions of at most ``limit`` characters where it can, each ending at a phrase
    boundary rather than inside a word; the words after it start the next caption."""
    found: list[list[Label]] = []
    for label in group:
        if found and len("".join(item.text for item in found[-1]) + label.text) <= limit:
            found[-1].append(label)
            continue
        carried: list[Label] = []
        if found:
            cut = boundary(found[-1], label)
            carried = found[-1][cut:]
            del found[-1][cut:]
        found.append([*carried, label])
    return found


def cues(
    grouped: Sequence[tuple[str, Sequence[Label]]], kept: Sequence[Span], limit: int
) -> list[SpeakerCue]:
    """Each turn's captions on the delivery clock: its labels in pieces of at most ``limit``
    characters (a label longer than that is a piece alone)."""
    found: list[SpeakerCue] = []
    for who, group in grouped:
        for piece in pieces(group, limit):
            text = "".join(item.text for item in piece).strip()
            start, end = to_delivery(piece[0].start, kept), to_delivery(piece[-1].end, kept)
            if text and start is not None and end is not None and end > start:
                found.append(SpeakerCue(round(start, 3), round(end, 3), who, text))
    return lane_cues(found)


def lane_cues(found: Sequence[SpeakerCue]) -> list[SpeakerCue]:
    """One speaker's captions never overlap: each ends where that speaker's next begins."""
    result: list[SpeakerCue] = []
    last: dict[str, int] = {}
    for cue in sorted(found, key=lambda item: (item.start, item.end)):
        before = last.get(cue.speaker)
        if before is not None and result[before].end > cue.start:
            previous = result[before]
            if cue.start <= previous.start:
                continue  # wholly shadowed: the later piece of the same speaker shows instead
            result[before] = SpeakerCue(previous.start, cue.start, previous.speaker, previous.text)
        last[cue.speaker] = len(result)
        result.append(cue)
    return result


def srt_clock(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    whole, fraction = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{whole:02},{fraction:03}"


def srt(found: Sequence[SpeakerCue]) -> str:
    """Each caption with its speaker's id (``[left] text``), which the viewers colour and name
    from ``.srt.speakers.json``; unassigned captions carry no tag."""
    blocks = []
    for index, cue in enumerate(sorted(found, key=lambda item: (item.start, item.speaker)), 1):
        tag = "" if cue.speaker == "unassigned" else f"[{cue.speaker}] "
        text = f"{tag}{cue.text}"
        blocks.append(f"{index}\n{srt_clock(cue.start)} --> {srt_clock(cue.end)}\n{text}\n")
    return "\n".join(blocks)


def cut_filter(kept: Sequence[Span]) -> str:
    """The kept source ranges as the ffmpeg ``select`` that ``replay.excitement --cut-filter``
    reads, so the live chat lands on the delivery's clock."""
    return "select='" + "+".join(f"between(t,{start:.3f},{end:.3f})" for start, end in kept) + "'\n"


def delivered_audio(mix: Path, vocals: Path, music: Sequence[Span], kept: Sequence[Span],
                    output: Path) -> None:  # fmt: skip
    """The mix with its music replaced by the voice, cut to ``kept``, a short fade at each join."""
    with wave.open(str(mix), "rb") as left, wave.open(str(vocals), "rb") as right:
        if (left.getframerate(), left.getnchannels(), left.getsampwidth()) != (
            right.getframerate(), right.getnchannels(), right.getsampwidth()
        ):  # fmt: skip
            raise ReplayError("The mix and the voice differ in format")
        rate, channels = left.getframerate(), left.getnchannels()
        source = np.frombuffer(left.readframes(left.getnframes()), np.int16).reshape(-1, channels)
        voice = np.frombuffer(right.readframes(right.getnframes()), np.int16).reshape(-1, channels)
    audio = source.copy()
    for start, end in music:
        first, last = round(start * rate), min(round(end * rate), len(voice), len(audio))
        audio[first:last] = voice[first:last]
    fade = round(FADE_SECONDS * rate)
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)[:, None]
    partial = output.with_name(f"partial-{output.name}")
    with wave.open(str(partial), "wb") as stream:
        stream.setnchannels(channels)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        for start, end in kept:
            piece = audio[round(start * rate) : round(end * rate)].astype(np.float32)
            if len(piece) > 2 * fade:
                piece[:fade] *= ramp
                piece[-fade:] *= ramp[::-1]
            stream.writeframes(np.round(piece).astype(np.int16).tobytes())
    partial.rename(output)


def words_of(value: object) -> list[Label]:
    """The assignment's spliced ``words`` as labels."""
    if not isinstance(value, list):
        raise ReplayError("The assignment's words are [start, end, text] rows")
    found = []
    for row in value:
        if (
            not isinstance(row, list)
            or len(row) != 3
            or not isinstance(row[0], (int, float))
            or not isinstance(row[1], (int, float))
            or not isinstance(row[2], str)
        ):
            raise ReplayError("The assignment's words are [start, end, text] rows")
        found.append(Label(float(row[0]), float(row[1]), row[2]))
    return found


def spoken(labels: Sequence[Label]) -> list[Label]:
    """Each label starting no earlier than its graphemes can be said before its end. Apply it after
    ``whole_words``: the pieces of a word still touch there."""
    return [dataclasses.replace(label, start=max(label.start, label.end - SPOKEN_GRAPHEME_SECONDS
                                                 * len(caption_revision.graphemes(label.text))))
            for label in labels]  # fmt: skip


def grown(found: Sequence[SpeakerCue], words: Sequence[SpeakerCue]) -> list[SpeakerCue]:
    """Each cue as it is said: growing from each of its speaker's ``words`` that starts inside it,
    so the plan shows and pages it word by word. Its text grows in proportion to the words'
    graphemes: a retyped cue keeps its own letters."""
    result: list[SpeakerCue] = []
    for cue in found:
        said = [
            word
            for word in words
            if word.speaker == cue.speaker and cue.start <= word.start < cue.end
        ]
        sizes = list(
            itertools.accumulate(
                len(caption_revision.graphemes(word.text.strip())) for word in said
            )
        )
        shown = caption_revision.graphemes(cue.text)
        steps: list[tuple[float, int]] = []
        for word, size in zip(said[1:], sizes, strict=False):
            count = round(len(shown) * size / sizes[-1])
            # a word starting with the one before it (two recognitions of one moment) adds no step
            later = word.start > (steps[-1][0] if steps else cue.start)
            if later and 0 < count < len(shown) and (not steps or count > steps[-1][1]):
                steps.append((word.start, count))
        starts = [cue.start, *(start for start, _ in steps)]
        counts = [*(count for _, count in steps), len(shown)]
        ends = [*starts[1:], cue.end]
        result += [SpeakerCue(start, end, cue.speaker, "".join(shown[:count]))
                   for start, end, count in zip(starts, ends, counts, strict=True)]  # fmt: skip
    return result


def delivered_words(
    labels: Sequence[Label], speakers: Sequence[str], kept: Sequence[Span]
) -> list[list[object]]:
    """Each kept word as [start, end, speaker, text] on the delivery clock, as ``grown`` reads."""
    found: list[list[object]] = []
    for label, who in zip(labels, speakers, strict=True):
        start, end = to_delivery(label.start, kept), to_delivery(label.end, kept)
        if start is not None and end is not None:
            found.append([round(start, 3), round(end, 3), who, label.text])
    return found


def edit(arguments: argparse.Namespace) -> dict[str, object]:
    """Decide the cuts, the music and the captions; write ``edit.json`` and the delivered audio."""
    config = load(arguments.config)
    work: Path = arguments.work
    assigned = record(json.loads(arguments.speakers.read_text(encoding="utf-8")))
    words = assigned.get("words")  # spliced overlaps (replay.multi_speaker_overlap assign)
    labels = read_labels(arguments.labels) if words is None else words_of(words)
    owners = assigned["labels"]
    if not isinstance(owners, list) or len(owners) != len(labels):
        raise ReplayError("The speaker assignment is not of these labels")
    mix, rate = read_mono(arguments.mix)
    voice, voice_rate = read_mono(arguments.vocals)
    if rate != voice_rate:
        raise ReplayError("The mix and the voice differ in rate")
    duration = len(mix) / rate
    music = [(0.0, duration)] if config.voice_only else removed_spans(mix, voice[: len(mix)], rate)
    delivered = mix.copy()
    for start, end in music:
        first, last = round(start * rate), round(end * rate)
        delivered[first:last] = voice[first:last]
    offsets = [comment.offset for comment in read_chat(arguments.chat, duration=duration)]
    kept, gaps = kept_spans(block_levels(delivered, rate), labels, offsets, duration)
    said = whole_words(labels, [str(item) for item in owners])
    labels = spoken(labels)
    found = cues(turns(labels, said), kept, 2 * config.wrap)
    work.mkdir(parents=True, exist_ok=True)
    delivered_audio(arguments.mix, arguments.vocals, music, kept, work / "delivered.wav")
    document: dict[str, object] = {
        "version": 1, "sourceSeconds": duration, "kept": kept, "music": music, "gaps": gaps,
        "deliverySeconds": sum(end - start for start, end in kept),
        "cues": [[cue.start, cue.end, cue.speaker, cue.text] for cue in found],
        "words": delivered_words(labels, said, kept),
    }  # fmt: skip
    (work / "edit.json").write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n",
                                    encoding="utf-8")  # fmt: skip
    (work / "filter.txt").write_text(cut_filter(kept), encoding="utf-8")
    return {key: document[key] for key in ("sourceSeconds", "deliverySeconds")} | {
        "cuts": sum(1 for gap in gaps if gap["cut"]),
        "chatKept": sum(1 for gap in gaps if not gap["cut"]),
        "music": len(music),
        "cues": len(found),
    }


def render_command(still_png: Path, audio: Path, movie: Path, ffmpeg: str, seconds: float
                   ) -> list[str]:  # fmt: skip
    """The still for exactly the audio's ``seconds``, 30 fps H.264 with AAC, ready to stream.
    ``-shortest`` is not used: with a looped image it ran about 2 s past the audio."""
    return [
        ffmpeg, "-v", "error", "-nostdin", "-loop", "1", "-framerate", "30", "-i", str(still_png),
        "-i", str(audio), "-map", "0:v", "-map", "1:a", "-t", f"{seconds:.6f}", "-c:v", "libx264",
        "-tune", "stillimage", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-r", "30", "-g", "60", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart",
        str(movie),
    ]  # fmt: skip


def render(arguments: argparse.Namespace) -> list[Path]:
    """The delivery movie beside its SRT, caption plan and ``.srt.speakers.json``; nothing that
    exists is overwritten. The icons are in the picture, so the plan's speakers have none."""
    config = load(arguments.config)
    movie: Path = arguments.movie
    document = record(json.loads((arguments.work / "edit.json").read_text(encoding="utf-8")))
    rows = document["cues"]
    if not isinstance(rows, list):
        raise ReplayError("edit.json holds no cues")
    found = [SpeakerCue(float(row[0]), float(row[1]), str(row[2]), str(row[3])) for row in rows]
    said = document.get("words", [])  # [start, end, speaker, text] on the delivery clock
    if not isinstance(said, list):
        raise ReplayError("edit.json's words are [start, end, speaker, text] rows")
    # a word cut to nothing at a range's edge, or a bare space, shows nothing to grow by
    words = [SpeakerCue(float(row[0]), float(row[1]), str(row[2]), str(row[3])) for row in said
             if float(row[1]) > float(row[0]) and str(row[3]).strip()]  # fmt: skip
    subtitles = movie.with_suffix(".srt")
    if movie.exists() or subtitles.exists():
        raise ReplayError(f"{movie} or its SRT exists already")
    movie.parent.mkdir(parents=True, exist_ok=True)
    partial = movie.with_name(f".partial-{movie.name}")
    partial.unlink(missing_ok=True)
    audio = arguments.work / "delivered.wav"
    with wave.open(str(audio), "rb") as stream:
        seconds = stream.getnframes() / stream.getframerate()
    if arguments.reuse is None:
        subprocess.run(render_command(arguments.still, audio, partial, arguments.ffmpeg, seconds),
                       check=True)  # fmt: skip
        partial.rename(movie)
    else:  # only the captions changed: link the earlier movie of this very sound and picture
        earlier = stream_seconds(arguments.reuse, arguments.ffprobe)["audio"]
        if abs(earlier - seconds) > FRAME_SECONDS:
            raise ReplayError(f"{arguments.reuse} is not as long as {audio}")
        os.link(arguments.reuse, movie)
    subtitles.write_text(srt(found), encoding="utf-8")
    floor = arguments.floor
    if config.rows:
        if floor is None and config.backdrop is not None:  # a drawn backdrop is no plain one
            floor = CANVAS[1] - panel_height(config)
        if floor is None:
            with Image.open(arguments.still) as picture:
                floor = scene_top(picture)
        config = fitted(config, floor)
    plan, icons, dropped = speaker_caption_plan.build(
        grown(found, words), speaker_table(config, arguments.still, floor), movie, burned=False,
        ffprobe=arguments.ffprobe,
        geometry=geometry(config, floor),
    )  # fmt: skip
    if config.rows:
        left, right = safe_margins(config)
        plan = paged({**plan, "safeLeft": left, "safeRight": right}, row_width(config),
                     joins(document, int(str(plan["rate"]))))  # fmt: skip
        plan = voiced(plan, caption_revision.voice_map(arguments.ffmpeg, movie))
    plan, ratios = contrasted(plan, config)
    written = speaker_caption_plan.write(plan, movie, icons)
    print(json.dumps({"unshown": dropped, "contrast": ratios}))
    sources = [] if arguments.source is None else [
        write_source(movie, arguments.source, kept_of(document))]  # fmt: skip
    return [movie, subtitles, *written, *(write_edits(config, movie) if config.rows else []),
            *sources]  # fmt: skip


def kept_of(document: dict[str, object]) -> list[Span]:
    """``edit.json``'s kept source spans."""
    rows = document.get("kept")
    if not isinstance(rows, list):
        raise ReplayError("edit.json holds no kept spans")
    return [(float(row[0]), float(row[1])) for row in rows]


def joins(document: dict[str, object], rate: int) -> list[int]:
    """The frames where a clip's joined ranges meet: ``edit.json``'s optional ``joins`` (seconds
    on the movie's clock, in order), none for a whole delivery."""
    found = document.get("joins", [])
    if not isinstance(found, list) or not all(
        isinstance(at, int | float) and not isinstance(at, bool) for at in found
    ):
        raise ReplayError("edit.json's joins are a list of seconds")
    frames = [round(float(at) * rate) for at in found]
    if frames != sorted(frames):
        raise ReplayError("edit.json's joins are in order")
    return frames


def write_edits(config: Config, movie: Path) -> list[Path]:
    """The rows' first caption edits beside ``movie``: the names drawn live under the icons in
    the captions' style, captions shown whole (no typing animation), any text logo and the
    config's side margins. Never overwrites the viewers' edits."""
    edits = movie.with_name(movie.stem + EDITS_SUFFIX)
    if edits.exists():
        raise ReplayError(f"{edits} exists already")
    document: dict[str, object] = {
        "version": 1, "titles": [], "offsetX": 0, "offsetY": 0, "spacing": 0, "icons": {},
        "label": {"share": NAME_SHARE}, "typeOn": False,
    }  # fmt: skip
    if config.banner is not None:
        document["banner"] = {"text": config.banner.text, "x": 0, "top": config.icon_top,
                              "style": banner_style(config)}  # fmt: skip
    written = [edits]
    if config.logo is not None:
        document["logo"], path = write_logo(config, movie)
        written.append(path)
    if config.safe_percents is not None:
        document["safeLeftPercent"], document["safeRightPercent"] = config.safe_percents
    edits.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return written


def stream_seconds(movie: Path, ffprobe: str) -> dict[str, float]:
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json",
         str(movie)], capture_output=True, text=True, check=True,
    )  # fmt: skip
    streams = record(json.loads(result.stdout))["streams"]
    if not isinstance(streams, list):
        raise ReplayError(f"{movie} has no streams")
    return {str(record(item)["codec_type"]): float(str(record(item)["duration"]))
            for item in streams}  # fmt: skip


def check(movie: Path, ffmpeg: str, ffprobe: str) -> dict[str, object]:
    """This path's completion check: the picture ends within a frame of the sound, the whole
    movie decodes without an error, and the caption plan and ``.srt.speakers.json`` beside it
    are valid and agree. ``edit_completion`` does not apply: it gates a replay edit's stages."""
    seconds = stream_seconds(movie, ffprobe)
    if (
        set(seconds) != {"video", "audio"}
        or abs(seconds["video"] - seconds["audio"]) > FRAME_SECONDS
    ):
        raise ReplayError(f"{movie} picture and sound differ in length: {seconds}")
    plan = caption_plan.validate(json.loads(movie.with_suffix(".captions.json").read_text("utf-8")))
    sidecar = movie.with_name(movie.stem + speaker_caption_plan.SPEAKERS_SUFFIX)
    if json.loads(sidecar.read_text("utf-8")) != speaker_caption_plan.speakers_json(plan):
        raise ReplayError(f"{sidecar.name} does not match the caption plan")
    subprocess.run([ffmpeg, "-v", "error", "-xerror", "-nostdin", "-i", str(movie), "-f", "null",
                    "-"], check=True)  # fmt: skip
    titles = plan["titles"]
    return {"movie": str(movie), "seconds": seconds, "decoded": True,
            "titles": len(titles) if isinstance(titles, list) else 0}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pictured = commands.add_parser("still")
    pictured.add_argument("config", type=Path)
    pictured.add_argument("frame", type=Path)
    pictured.add_argument("output", type=Path)
    pictured.add_argument("--icons", type=Path, help="the image the faces are cut from (FRAME)")
    edited = commands.add_parser("edit")
    for name in ("config", "mix", "vocals", "labels", "speakers", "chat", "work"):
        edited.add_argument(name, type=Path)
    rendered = commands.add_parser("render")
    for name in ("config", "work", "still", "movie"):
        rendered.add_argument(name, type=Path)
    rendered.add_argument("--reuse", type=Path, help="an earlier movie of the same sound")
    rendered.add_argument("--floor", type=int, help="the canvas row the caption rows end above "
                          "(default: the still's scene top), e.g. above the faces")  # fmt: skip
    rendered.add_argument("--source", type=Path, help="the source movie, recorded beside MOVIE")
    rendered.add_argument("--ffmpeg", default="ffmpeg")
    rendered.add_argument("--ffprobe", default="ffprobe")
    recorded = commands.add_parser("source")
    for name in ("work", "source", "movie"):
        recorded.add_argument(name, type=Path)
    recorded.add_argument("--within", type=float, nargs=2, metavar=("START", "END"),
                          help="the delivery seconds of WORK's edit MOVIE is cut from")  # fmt: skip
    cut = commands.add_parser("logo")
    cut.add_argument("image", type=Path)
    cut.add_argument("output", type=Path)
    checked = commands.add_parser("check")
    checked.add_argument("movie", type=Path)
    checked.add_argument("--ffmpeg", default="ffmpeg")
    checked.add_argument("--ffprobe", default="ffprobe")
    arguments = parser.parse_args(argv)
    if arguments.command == "still":
        config = load(arguments.config)
        with Image.open(arguments.frame) as frame:
            still(frame, config).save(arguments.output)
            icons = []
            if config.rows:
                with Image.open(arguments.icons or arguments.frame) as faces:
                    icons = write_icons(faces, config, arguments.output)
        print(arguments.output, *icons)
    elif arguments.command == "edit":
        print(json.dumps(edit(arguments)))
    elif arguments.command == "source":
        document = record(json.loads((arguments.work / "edit.json").read_text(encoding="utf-8")))
        kept = kept_of(document)
        if arguments.within is not None:
            kept = sliced(kept, *arguments.within)
        print(write_source(arguments.movie, arguments.source, kept))
    elif arguments.command == "logo":
        with Image.open(arguments.image) as image:
            logo_cutout(image).save(arguments.output)
        print(arguments.output)
    elif arguments.command == "check":
        print(json.dumps(check(arguments.movie, arguments.ffmpeg, arguments.ffprobe)))
    else:
        for path in render(arguments):
            print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
