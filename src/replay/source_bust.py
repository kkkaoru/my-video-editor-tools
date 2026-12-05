"""A wide source recomposed for the portrait canvas: its centre above the character's bust.

Applied when the recording's ``video-config.json`` orientation asks for the bust layout
(``{"aspect": [9, 16], "follow": "bust", "inset": [x, y, width, height]}``, written by the intake
after ``replay.character_bust`` measured the character's window). The picture is the source's
centre at 9:16, scaled to the 1080x1920 canvas, with the character cut out of that window and
scaled onto the bottom centre: the same composition ``replay.vertical_excerpt`` makes of a finished
delivery, so a recording taken this way and an excerpt cut from one share one framing.

The cut-out is Apple Vision's foreground instance mask (the ``foreground-matte`` tool of the native
package), one mask per sampled instant of the window, held until the next: the character's own
window also carries the stream's chat column and frame art beside her, and a rectangular panel put
that beside her on the portrait canvas. The mask is a measurement of each frame, so a gesture keeps
its shape; the masks are only as dense as ``MATTE_RATE``, which the silhouette's own motion needs
and nothing finer.

The window's scale is the excerpt's own (the canvas width over the centre crop) unless the
character is larger than the reference's: the panel is then held to ``PANEL_SHARE`` of the canvas
width and ``PANEL_HEIGHT_SHARE`` of its height, so a character filling the corner does not cover
the picture it is meant to sit under.

Audio, clocks and captions stay bound to the prepared copy, so a window changed later only changes
the picture: ``relaid`` makes another copy with the same frames for the composition to read.

Every frame keeps its PTS; video is HEVC as in ``source_decodable``, audio is copied or made ALAC
as there. No ``+faststart``: only local tools read this copy.
"""

import hashlib
import json
import os
import subprocess
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from replay import source_decodable as decodable
from replay import video_config
from replay.core import ReplayError
from replay.recordings import record
from replay.source_lead_in import BITRATE, COLOUR, sha256, video_pts, video_stream
from replay.vertical_excerpt import CANVAS, even

DIRECTORY = "source-bust"
RECORD = "bust.json"
# The copy's own pixels: a version bump here says an existing copy must be remade. Adding the
# separated layers beside it does not change the copy, so they are versioned apart.
CODE_VERSION = "bust-v5"
LAYERS_VERSION = "layers-v1"
# The layers kept apart beside the copy: the picture behind her, her cut-out without the picture,
# the mask that cuts her out, and the record that says where each one goes.
LAYERS = "layers"
LAYERS_RECORD = "layers.json"
LAYER_BACKGROUND = "background.mp4"
LAYER_CHARACTER = "character.mp4"
LAYER_ALPHA = "character-alpha.mp4"
# The cut-out and its mask are the panel alone, so their bitrate is the copy's scaled by the share
# of the canvas the panel covers.
PANEL_BITRATE_SHARE = 0.35
IDENTITY = ("source", "sourceSize", "sourceSHA256", "window", "picture", "matte", "codeVersion",
            "fitted", "fill", "output")  # fmt: skip
# The panel's largest size on the canvas, as shares of its width and height.
PANEL_SHARE = 0.62
PANEL_HEIGHT_SHARE = 0.46
# Share of the panel that hangs past the canvas's bottom edge. A bust window is measured from her
# face, so its last tenth is the page she stands on — a decorated page's border, or the table under
# her — and a panel flush with the edge would draw that band across the whole canvas.
OVERHANG = 0.10
ASPECT = (9, 16)
# Masks per second of source: the silhouette moves far slower than the picture, and every mask is
# one Vision pass over one decoded frame.
MATTE_RATE = 5
# How much of a bust window's height the matte reads above it, so a silhouette that crosses the
# window's top edge is not cut flat.
HEADROOM_SHARE = 0.25
# The page's rows the picture measurement may report at its bottom edge, and how close to the
# page's colour a row has to be to be one of them.
PAGE_ROWS = 8
# How many columns a row is sampled at when the page's rows are measured, and how far along the
# line from the picture's colour to the page's a row has to be to count as the page.
ROW_SAMPLES = 64
PAGE_SHARE = 0.5
# A line at the copy's bottom edge is much brighter than the frame above it and flatter than it.
LINE_BRIGHTNESS = 1.6
LINE_OFFSET = 12.0
LINE_FLATNESS = 0.6
MATTE = "foreground-matte"
PICTURE = "source-picture"
# What fills the canvas above and below the picture when it is fitted rather than cropped
# (``picture: "screen"``): the picture itself, blurred. The fill is made at a quarter of the
# canvas and scaled back up, which is where the blur comes from: a heavy Gaussian at full size
# costs as much as the copy's own encode.
BLUR_DIVISOR = 4
BLUR_SIGMA = 12
FILL = "blur"
SCREEN = "screen"
MASKS = "masks"
MASKS_BOUNDS = "masks-bounds.json"
# The shared model service stops answering after about ten thousand masks. A run that stops is
# restarted this many times before the copy gives up, resuming from the masks it already wrote.
RESTARTS = 4
# Runs of one recording read at once: one run reads about four masks a second whatever the others
# do, so the stretches share the machine's cores instead of waiting for one another.
MOST_RUNS = 8
# A stretch that reads for longer than this is a stuck run, not a slow one.
SPAN_SECONDS = 6 * 60 * 60
RESTART_PAUSE = 12.0
MASKS_RECORD = "masks.json"


@dataclass(frozen=True, slots=True)
class Placement:
    """Where the source's picture and its character's window land on the portrait canvas."""

    crop: tuple[int, int, int, int]  # x, y, width, height of the picture's 9:16 crop
    inset: tuple[int, int, int, int]  # x, y, width, height of the framed character
    window: tuple[int, int, int, int]  # the measured window the character sits inside
    placed: tuple[int, int, int, int]  # x, y, width, height on the canvas
    # Where the picture lands on the canvas and what is left above and below it: the bars a fitted
    # picture sits between, all zero when the crop fills the canvas.
    picture: tuple[int, int, int, int] = (0, 0, 0, 0)
    bars: tuple[int, int] = (0, 0)


def fits(edit_root: Path) -> bool:
    """Whether the picture is fitted with bars above and below instead of cropped to 9:16.

    The default keeps the largest 9:16 crop of the measured picture. ``"picture": "screen"`` keeps
    the whole measured rectangle: the game screen itself, uncropped, at the canvas width, with
    ``BARS`` filling the canvas above and below it.
    """
    present, orientation = video_config.setting(edit_root, "orientation")
    if not present or not isinstance(orientation, dict):
        return False
    return orientation.get("picture") == SCREEN


def intent(edit_root: Path) -> tuple[int, int, int, int] | None:
    """The recording's measured character window, or None for any other orientation."""
    present, orientation = video_config.setting(edit_root, "orientation")
    if not present or not isinstance(orientation, dict) or orientation.get("follow") != "bust":
        return None
    inset = orientation.get("inset")
    if not isinstance(inset, list) or len(inset) != 4:
        raise ReplayError(
            "A bust orientation needs the window the intake measured:"
            ' {"aspect": [9, 16], "follow": "bust", "inset": [x, y, width, height]}'
        )
    x, y, width, height = (int(str(value)) for value in inset)
    return (x, y, width, height)


def headroom(
    picture: tuple[int, int, int, int], inset: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    """The window the matte reads: `inset` raised to take in what reaches above her face.

    A bust window is measured from her face, so hair, ears and a ribbon's loop cross its top edge:
    a mask that stops at the edge cuts them flat, and the panel draws that cut. The room above the
    window inside the picture bounds how far it can be raised.
    """
    x, y, width, height = inset
    raise_by = min(round(height * HEADROOM_SHARE), y - picture[1])
    if raise_by < 2:
        return inset
    return (x, y - raise_by, width, height + raise_by)


def inside(
    picture: tuple[int, int, int, int], aspect: tuple[int, int]
) -> tuple[int, int, int, int]:
    """The largest `aspect` rectangle centred in `picture`, as x, y, width, height."""
    x, y, width, height = picture
    aspect_width, aspect_height = aspect
    crop_height = even(height)
    crop_width = even(crop_height * aspect_width / aspect_height)
    if crop_width > width:
        crop_width = even(width)
        crop_height = even(crop_width * aspect_height / aspect_width)
    if crop_width < 2 or crop_height < 2:
        raise ReplayError("The picture is too small for the portrait canvas")
    return (
        even(x + (width - crop_width) / 2),
        even(y + (height - crop_height) / 2),
        crop_width,
        crop_height,
    )


def placement(
    picture: tuple[int, int, int, int],
    size: tuple[int, int],
    inset: tuple[int, int, int, int],
    box: tuple[int, int, int, int] | None = None,
    *,
    screen: bool = False,
) -> Placement:
    """The picture's 9:16 crop and the character's place on the canvas, from the source's size.

    ``screen`` keeps the measured rectangle whole instead of cropping it to 9:16: it is fitted to
    the canvas width and centred, and ``BARS`` fill the canvas above and below it. The character
    is then framed by the canvas rather than by the picture's scale, so she keeps the size she has
    in the crop layout whatever shape the game screen is.

    ``box`` is where her silhouette actually is inside ``inset``, measured from the masks. A window
    is measured from her face, so it carries margin on every side; framing the panel by the window
    would leave her small in the middle of the canvas, while the box makes her span it the same way
    in every recording. Without a box the window itself is framed.

    """
    width, height = size
    x, y, inset_width, inset_height = inset
    window_x, window_y, window_width, window_height = inset
    if x < 0 or y < 0 or inset_width < 2 or inset_height < 2:
        raise ReplayError("The bust window is not inside the source frame")
    if x + inset_width > width or y + inset_height > height:
        raise ReplayError("The bust window lies outside the source frame")
    if box is not None:
        box_x, box_y, box_width, box_height = box
        if (
            box_width < 2
            or box_height < 2
            or box_x < 0
            or box_y < 0
            or box_x + box_width > inset_width
            or box_y + box_height > inset_height
        ):
            raise ReplayError("The measured character does not fit her window")
        x, y, inset_width, inset_height = (
            x + box_x,
            y + box_y,
            even(box_width),
            even(box_height),
        )
    if (
        picture[0] < 0
        or picture[1] < 0
        or picture[2] < 2
        or picture[3] < 2
        or picture[0] + picture[2] > width
        or picture[1] + picture[3] > height
    ):
        raise ReplayError("The measured picture is not inside the source frame")
    crop = (
        (even(picture[0]), even(picture[1]), even(picture[2]), even(picture[3]))
        if screen
        else inside(picture, ASPECT)
    )
    # The excerpt's scale, held to the panel's largest share of the canvas. A fitted picture is
    # scaled to the canvas itself, so the character is framed by the canvas alone.
    scale = min(
        PANEL_SHARE * CANVAS[0] / inset_width,
        PANEL_HEIGHT_SHARE * CANVAS[1] / inset_height,
    )
    if not screen:
        scale = min(scale, CANVAS[0] / crop[2])
    placed_width, placed_height = even(inset_width * scale), even(inset_height * scale)
    if placed_height > CANVAS[1] // 2:
        raise ReplayError("The bust window is too large for the bottom of the portrait canvas")
    # The cut-out keeps her own silhouette, so it sits flush with the canvas edge she is cut by
    # (the excerpt's 48-pixel margin is what a rectangular panel needed under its border). The
    # window's last rows are the page she stands on, so the panel starts a little below the edge:
    # what hangs past the canvas is that page, not her.
    overhang = round(placed_height * OVERHANG)
    fitted = fitted_picture(crop) if screen else (0, 0, CANVAS[0], CANVAS[1])
    return Placement(
        crop=crop,
        inset=(x, y, inset_width, inset_height),
        placed=(
            even((CANVAS[0] - placed_width) / 2),
            CANVAS[1] - placed_height + overhang,
            placed_width,
            placed_height,
        ),
        window=(window_x, window_y, window_width, window_height),
        picture=fitted,
        bars=(fitted[1], CANVAS[1] - fitted[1] - fitted[3]) if screen else (0, 0),
    )  # fmt: skip


def fitted_picture(crop: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """The canvas rectangle a whole measured picture fills: the canvas width, centred, or the
    canvas height when the picture is taller than it is wide."""
    _, _, crop_width, crop_height = crop
    scale = min(CANVAS[0] / crop_width, CANVAS[1] / crop_height)
    placed_width, placed_height = even(crop_width * scale), even(crop_height * scale)
    return (
        even((CANVAS[0] - placed_width) / 2),
        even((CANVAS[1] - placed_height) / 2),
        placed_width,
        placed_height,
    )


def ending(frames: int | None) -> str:
    """The trim that stops the resampled masks at the source's last frame, or nothing."""
    return "" if frames is None else f"trim=end_frame={int(frames)},"


def background(shape: Placement) -> str:
    """The picture on the canvas: the crop filling it, or the whole screen over a blurred copy.

    The room the fitted picture leaves above and below is the picture itself, enlarged to the
    canvas and blurred, so the canvas is never a flat bar (user, 2026-12-05)."""
    crop_x, crop_y, crop_w, crop_h = shape.crop
    placed_x, placed_y, placed_w, placed_h = shape.picture
    cropped = f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y}"
    if shape.bars == (0, 0) and shape.picture == (0, 0, CANVAS[0], CANVAS[1]):
        return f"{cropped},scale={CANVAS[0]}:{CANVAS[1]}:flags=lanczos,setsar=1"
    fill_w, fill_h = even(CANVAS[0] / BLUR_DIVISOR), even(CANVAS[1] / BLUR_DIVISOR)
    return (
        f"{cropped},split=2[sharp][fill];"
        f"[fill]scale={fill_w}:{fill_h}:force_original_aspect_ratio=increase,"
        f"crop={fill_w}:{fill_h},gblur=sigma={BLUR_SIGMA},"
        f"scale={CANVAS[0]}:{CANVAS[1]}:flags=bicubic,setsar=1[blurred];"
        f"[sharp]scale={placed_w}:{placed_h}:flags=lanczos,setsar=1[main];"
        f"[blurred][main]overlay={placed_x}:{placed_y}"
    )


def graph(shape: Placement, fps: str, *, frames: int | None = None) -> str:
    """The filter graph: the centre crop as the picture, the cut-out character over its bottom.

    The masks arrive at ``MATTE_RATE`` per second and are resampled to the source's own ``fps``
    before they are merged as the window's alpha, so a mask is held until the next one rather than
    drifting. ``frames`` is the source's own frame count: the masks' last frame covers the whole
    of the source's final ``1/MATTE_RATE`` seconds, so resampled they can outlast it, and an
    overlay whose second input is longer than the first repeats the first's last frame to the end
    of the second — one or two frames the source never had."""
    crop_x, crop_y, crop_w, crop_h = shape.crop
    x, y, width, height = shape.inset
    placed_x, placed_y, placed_w, placed_h = shape.placed
    # The masks cover the measured window; the panel frames her silhouette inside it.
    mask_x, mask_y = x - shape.window[0], y - shape.window[1]
    return (
        f"[0:v]split=2[a][b];"
        f"[a]{background(shape)}[bg];"
        f"[b]crop={width}:{height}:{x}:{y},"
        f"scale={placed_w}:{placed_h}:flags=lanczos,setsar=1[window];"
        f"[1:v]format=gray,crop={width}:{height}:{mask_x}:{mask_y},"
        f"scale={placed_w}:{placed_h}:flags=bicubic,"
        f"fps={fps},{ending(frames)}setpts=PTS-STARTPTS[mask];"
        f"[window][mask]alphamerge[cut];"
        f"[bg][cut]overlay={placed_x}:{placed_y}:eof_action=repeat,format=yuv420p[v]"
    )


def layers_graph(
    shape: Placement, fps: str, *, composite: bool = True, frames: int | None = None
) -> str:
    """The same composition as ``graph``, but with each part left on its own output.

    ``[bg]`` is the picture the canvas is filled with, ``[char]`` her cut-out over black at the
    panel's size, and ``[alpha]`` the grey mask that cuts her out. A viewer lays the two over each
    other; ``composite`` adds the copy the pipeline reads, so both stay in step."""
    crop_x, crop_y, crop_w, crop_h = shape.crop
    x, y, width, height = shape.inset
    placed_x, placed_y, placed_w, placed_h = shape.placed
    mask_x, mask_y = x - shape.window[0], y - shape.window[1]
    picture = f"[a]{background(shape)}"
    window = (
        f"[b]crop={width}:{height}:{x}:{y},"
        f"scale={placed_w}:{placed_h}:flags=lanczos,setsar=1[window];"
    )
    mask = (
        f"[1:v]format=gray,crop={width}:{height}:{mask_x}:{mask_y},"
        f"scale={placed_w}:{placed_h}:flags=bicubic,"
        f"fps={fps},{ending(frames)}setpts=PTS-STARTPTS,format=gray[mask];"
    )
    if not composite:
        return (
            f"[0:v]split=2[a][b];"
            f"{picture}[bg];"
            f"{window}"
            f"{mask}"
            f"[mask]split=2[alpha][maskmix];"
            f"[window][maskmix]alphamerge[cut];"
            f"[cut]format=yuv420p[char]"
        )
    return (
        f"[0:v]split=2[a][b];"
        f"{picture}[bga];"
        f"[bga]split=2[bg][bgmix];"
        f"{window}"
        f"{mask}"
        f"[mask]split=2[alpha][maskmix];"
        f"[window][maskmix]alphamerge[cut];"
        f"[cut]split=2[charmix][cutmix];"
        f"[charmix]format=yuv420p[char];"
        f"[bgmix][cutmix]overlay={placed_x}:{placed_y}:eof_action=repeat,format=yuv420p[v]"
    )


def render_command(
    source: Path,
    output: Path,
    shape: Placement,
    stream: dict[str, object],
    audio: dict[str, object],
    *,
    ffmpeg: str,
    masks: Path,
    rate: int = MATTE_RATE,
    frames: int | None = None,
) -> list[str]:
    colour = [
        argument
        for key, option in COLOUR
        if isinstance(stream.get(key), str) and stream[key] != "unknown"
        for argument in (option, str(stream[key]))
    ]
    audio_codec = (
        ["-c:a", "copy"]
        if audio.get("codec_name") in decodable.AUDIO_CODECS
        else ["-c:a", "alac", "-sample_fmt", "s32p"]
    )
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(source),
        "-framerate", str(rate), "-start_number", "0", "-i", str(masks / "mask-%05d.png"),
        "-filter_complex", graph(shape, str(stream["r_frame_rate"]), frames=frames),
        "-map", "[v]", "-map", "0:a", "-fps_mode", "passthrough",
        "-enc_time_base", str(Fraction(str(stream["time_base"]))),
        "-c:v", "hevc_videotoolbox", "-b:v", BITRATE, "-tag:v", "hvc1", *colour, *audio_codec,
        str(output),
    ]  # fmt: skip


def layers_command(
    source: Path,
    directory: Path,
    shape: Placement,
    stream: dict[str, object],
    audio: dict[str, object],
    *,
    ffmpeg: str,
    masks: Path,
    copy: Path | None,
    rate: int = MATTE_RATE,
    frames: int | None = None,
) -> list[str]:
    """The copy, its two layers and the mask, all from one decode of the source.

    Without ``copy`` only the layers are written: a recording whose stages already ran keeps the
    copy it has."""
    colour = [
        argument
        for key, option in COLOUR
        if isinstance(stream.get(key), str) and stream[key] != "unknown"
        for argument in (option, str(stream[key]))
    ]
    audio_codec = (
        ["-c:a", "copy"]
        if audio.get("codec_name") in decodable.AUDIO_CODECS
        else ["-c:a", "alac", "-sample_fmt", "s32p"]
    )
    frame_rate = str(stream["r_frame_rate"])
    time_base = str(Fraction(str(stream["time_base"])))
    timing = ["-fps_mode", "passthrough", "-enc_time_base", time_base]
    panel = f"{int(BITRATE) * PANEL_BITRATE_SHARE:.0f}k" if BITRATE.endswith("k") else BITRATE
    return [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(source),
        "-framerate", str(rate), "-start_number", "0", "-i", str(masks / "mask-%05d.png"),
        "-filter_complex",
        layers_graph(shape, frame_rate, composite=copy is not None, frames=frames),
        *(
            ["-map", "[v]", "-map", "0:a", *timing,
             "-c:v", "hevc_videotoolbox", "-b:v", BITRATE, "-tag:v", "hvc1", *colour,
             *audio_codec, str(copy)]  # fmt: skip
            if copy is not None
            else []
        ),
        "-map", "[bg]", *timing,
        "-c:v", "hevc_videotoolbox", "-b:v", BITRATE, "-tag:v", "hvc1", *colour,
        str(directory / LAYER_BACKGROUND),
        "-map", "[char]", *timing,
        "-c:v", "hevc_videotoolbox", "-b:v", panel, "-tag:v", "hvc1", *colour,
        str(directory / LAYER_CHARACTER),
        "-map", "[alpha]", *timing,
        "-c:v", "hevc_videotoolbox", "-b:v", "2500k", "-tag:v", "hvc1", "-pix_fmt", "yuv420p",
        str(directory / LAYER_ALPHA),
    ]  # fmt: skip


def layers_record(shape: Placement, stream: dict[str, object]) -> dict[str, object]:
    """What a viewer reads to lay the two over each other on the canvas."""
    placed_x, placed_y, placed_w, placed_h = shape.placed
    return {
        "version": 1,
        "codeVersion": LAYERS_VERSION,
        "canvas": [CANVAS[0], CANVAS[1]],
        "rate": str(stream["r_frame_rate"]),
        "audio": LAYER_BACKGROUND,
        "layers": [
            {
                "role": "background",
                "path": LAYER_BACKGROUND,
                "offset": [0, 0],
                "size": [CANVAS[0], CANVAS[1]],
            },
            {
                "role": "character",
                "path": LAYER_CHARACTER,
                "alpha": LAYER_ALPHA,
                "offset": [placed_x, placed_y],
                "size": [placed_w, placed_h],
            },
        ],
    }


def matte_tool(native: str) -> str:
    """The native package's foreground-matte tool, beside the native binary the pipeline pins."""
    tool = Path(native).parent / MATTE
    if not tool.is_file():
        raise ReplayError(
            f"The native package's {MATTE} is not beside {native}; build it with"
            " bash scripts/native-swift.sh build -c release"
        )
    return str(tool)


def picture_tool(native: str) -> str:
    """The native package's source-picture tool, beside the native binary the pipeline pins."""
    tool = Path(native).parent / PICTURE
    if not tool.is_file():
        raise ReplayError(
            f"The native package's {PICTURE} is not beside {native}; build it with"
            " bash scripts/native-swift.sh build -c release"
        )
    return str(tool)


def picture_for(source: Path, directory: Path, *, tool: str) -> tuple[int, int, int, int]:
    """The source's picture rectangle: the game the portrait canvas carries, not its page."""
    request = directory / "picture-request.json"
    request.write_text(json.dumps({"path": str(source.resolve())}), encoding="utf-8")
    try:
        result = subprocess.run(
            [tool, str(request)],
            capture_output=True,
            text=True,
            check=True,
            stdin=subprocess.DEVNULL,
        )
    finally:
        request.unlink(missing_ok=True)
    found = record(json.loads(result.stdout)).get("rect")
    if not isinstance(found, list) or len(found) != 4:
        raise ReplayError("The picture measurement returned no rectangle")
    return (int(str(found[0])), int(str(found[1])), int(str(found[2])), int(str(found[3])))


Colour = tuple[float, float, float]


def row_means(rows: list[list[Colour]]) -> list[Colour]:
    """Each row's average colour across its width."""
    return [
        (
            sum(pixel[0] for pixel in row) / len(row),
            sum(pixel[1] for pixel in row) / len(row),
            sum(pixel[2] for pixel in row) / len(row),
        )
        for row in rows
    ]


def row_spread(rows: list[list[Colour]]) -> list[float]:
    """Each row's brightness spread across its width: a page is flat, a game's picture is not."""
    return [
        max(sum(pixel) / 3 for pixel in row) - min(sum(pixel) / 3 for pixel in row) for row in rows
    ]


def page_rows(rows: list[list[Colour]], picture_rows: int) -> int:
    """How many of the picture's last rows are the page rather than the picture.

    A decorated page is the frame the game is drawn on, and it reaches a row or two into the
    rectangle a change measurement reports; scaled to the portrait canvas, that sliver becomes a
    pale line across the bottom of the frame. The page's own rows below the picture say what it
    looks like, so the boundary is measured instead of assumed: a row belongs to the page when it
    is closer to the page's colour than to the picture's, and flatter than the picture is.
    """
    page = rows[picture_rows:]
    if not page or picture_rows < 4:
        return 0
    means = row_means(rows)
    spread = row_spread(rows)
    page_mean = (
        sum(row[0] for row in means[picture_rows:]) / len(page),
        sum(row[1] for row in means[picture_rows:]) / len(page),
        sum(row[2] for row in means[picture_rows:]) / len(page),
    )
    page_spread = sum(spread[picture_rows:]) / len(page)
    picture_mean = (
        sum(row[0] for row in means[:picture_rows]) / picture_rows,
        sum(row[1] for row in means[:picture_rows]) / picture_rows,
        sum(row[2] for row in means[:picture_rows]) / picture_rows,
    )
    picture_spread = sum(spread[:picture_rows]) / picture_rows
    axis = [page_mean[channel] - picture_mean[channel] for channel in range(3)]
    length = sum(value * value for value in axis)
    if length <= 0:
        return 0
    count = 0
    for index in range(picture_rows - 1, -1, -1):
        offset = [means[index][channel] - picture_mean[channel] for channel in range(3)]
        share = sum(offset[channel] * axis[channel] for channel in range(3)) / length
        flatter = abs(spread[index] - page_spread) < abs(spread[index] - picture_spread)
        if share < PAGE_SHARE or not flatter:
            break
        count += 1
    return count


def picture_bottom(
    source: Path,
    picture: tuple[int, int, int, int],
    *,
    ffmpeg: str,
    frame_height: int,
    seconds: float = 1.0,
    probe: int = 24,
) -> int:
    """The picture's height without the page's rows at its bottom edge."""
    x, y, width, height = picture
    rows = min(probe, height)
    below = min(PAGE_ROWS, frame_height - y - height)
    if rows < 4 or below < 1:
        return height
    result = subprocess.run(
        [
            ffmpeg, "-v", "error", "-nostdin", "-ss", str(seconds), "-i", str(source),
            "-vf", f"crop={even(width)}:{rows + below}:{even(x)}:{y + height - rows},"
            f"scale={ROW_SAMPLES}:{rows + below}:flags=area",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    data = result.stdout
    sampled: list[list[Colour]] = [
        [
            (
                float(data[offset + column * 3]),
                float(data[offset + column * 3 + 1]),
                float(data[offset + column * 3 + 2]),
            )
            for column in range(ROW_SAMPLES)
        ]
        for offset in range(0, len(data), ROW_SAMPLES * 3)
    ]
    if len(sampled) != rows + below:
        return height
    trimmed = height - page_rows(sampled, rows)
    if trimmed < height // 2:
        return height
    return even(trimmed)


def bottom_line(
    output: Path,
    *,
    ffmpeg: str,
    panel: tuple[int, int, int, int],
    probe: int = 16,
    above: int = 24,
) -> int:
    """How many rows at the copy's bottom edge are a line rather than the picture.

    The background carries the game's picture beside her panel, so a band that runs along the
    copy's bottom edge — the page's own rows scaled with it — shows as a bright, flat strip at
    both sides of her. The rows `above` it are the frame it would sit on: a row is a line when it
    is much brighter than those and flatter than they are.
    """
    x, _, width, _ = panel
    left, right = min(x, CANVAS[0] - x - width), max(0, min(x, CANVAS[0] - x - width))
    columns = min(left, right)
    if columns < 8:
        return 0
    result = subprocess.run(
        [
            ffmpeg, "-v", "error", "-nostdin", "-sseof", "-0.5", "-i", str(output),
            "-vf", f"crop={CANVAS[0]}:{probe + above}:0:{CANVAS[1] - probe - above},"
            f"scale={ROW_SAMPLES}:{probe + above}:flags=area",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    data = result.stdout
    rows: list[list[Colour]] = [
        [
            (
                float(data[offset + column * 3]),
                float(data[offset + column * 3 + 1]),
                float(data[offset + column * 3 + 2]),
            )
            for column in range(ROW_SAMPLES)
        ]
        for offset in range(0, len(data), ROW_SAMPLES * 3)
    ]
    if len(rows) != probe + above:
        return 0
    edge = max(2, ROW_SAMPLES * columns // CANVAS[0])
    sides = [row[:edge] + row[-edge:] for row in rows]
    luma = [sum(sum(pixel) / 3 for pixel in row) / len(row) for row in sides]
    # The frame above the band is the reference; the band itself is a step brighter than it and
    # runs to the copy's edge, so every row of it is brighter than the row above.
    reference = sorted(luma[:above])[above // 2]
    count = 0
    for index in range(len(rows) - 1, above - 1, -1):
        if luma[index] < reference * LINE_BRIGHTNESS + LINE_OFFSET:
            break
        if luma[index] < luma[index - 1]:
            break
        count += 1
    return count


def frame_size(source: Path, ffprobe: str) -> tuple[int, int]:
    """The source's display frame size, which bounds the picture inside it."""
    result = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "json", str(source)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    found = record(json.loads(result.stdout)).get("streams")
    if not isinstance(found, list) or not found or not isinstance(found[0], dict):
        raise ReplayError("The source reports no frame size")
    first = record(found[0])
    return (int(str(first["width"])), int(str(first["height"])))


def seconds_of(source: Path, ffprobe: str) -> float:
    """The source's duration, which is how many masks the copy needs to cover it."""
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(source)],
        capture_output=True,
        text=True,
        check=True,
    )
    found = record(json.loads(result.stdout)).get("format")
    if not isinstance(found, dict) or not isinstance(record(found).get("duration"), str):
        raise ReplayError("The source reports no duration")
    return float(str(record(found)["duration"]))


@dataclass(frozen=True, slots=True)
class Masks:
    """The window's masks and the box her silhouette fills inside that window."""

    directory: Path
    bounds: tuple[int, int, int, int]  # x, y, width, height in window pixels
    rate: int = MATTE_RATE  # masks per second; a remote matte reads them denser

    @property
    def cut(self) -> bool:
        """Whether her silhouette reaches the reading window's top edge, and is cut there."""
        return self.bounds[1] <= 0


def restart_service() -> None:
    """Restart the shared foreground-model service.

    The service stops answering after about ten thousand inferences — every later request is
    cancelled — and nothing in this process recovers it. The restart is passwordless by a sudoers
    entry for exactly this command, so an unattended recording heals itself instead of stopping.
    """
    subprocess.run(
        ["sudo", "-n", "/usr/bin/killall", "-9", "modelmanagerd"],
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    time.sleep(RESTART_PAUSE)


def spans_of(total: int) -> list[tuple[int, int]]:
    """The stretches of the sequence read at once: the model answers several runs together.

    One run reads about four masks a second; several runs of the same recording each read at that
    rate, so the recording is split into as many stretches as the machine has cores to carry.
    """
    shares = max(1, min(MOST_RUNS, (os.cpu_count() or 2) // 2))
    shares = min(shares, total)
    size = -(-total // shares)
    return [(index, min(size, total - index)) for index in range(0, total, size)]


def missing_span(masks: Path, span: tuple[int, int]) -> tuple[int, int] | None:
    """Where a stretch still needs masks, or None when it has them all."""
    start, count = span
    made = 0
    while made < count and (masks / f"mask-{start + made:05d}.png").is_file():
        made += 1
    if made == count:
        return None
    return start + made, count - made


def read_spans(
    matte: str,
    source: Path,
    masks: Path,
    inset: tuple[int, int, int, int],
    spans: list[tuple[int, int]],
    directory: Path,
) -> list[tuple[int, int]]:
    """Read the stretches at once, each run keeping its own union beside the masks it wrote."""
    running: list[tuple[tuple[int, int], subprocess.Popen[str], Path]] = []
    for span in spans:
        needed = missing_span(masks, span)
        if needed is None:
            continue
        request = directory / f"matte-request-{span[0]:05d}.json"
        request.write_text(
            json.dumps(
                {
                    "path": str(source.resolve()),
                    "crop": {"x": inset[0], "y": inset[1], "width": inset[2], "height": inset[3]},
                    "rate": MATTE_RATE,
                    "directory": str(masks.resolve()),
                    "prefix": "mask",
                    "start": needed[0],
                    "count": needed[1],
                    "bounds": f"masks-bounds-{span[0]:05d}.json",
                }
            ),
            encoding="utf-8",
        )
        running.append((span, start_run(matte, request), request))
    failed: list[tuple[int, int]] = []
    for span, process, request in running:
        try:
            process.communicate(timeout=SPAN_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        request.unlink(missing_ok=True)
        if process.returncode != 0 or missing_span(masks, span) is not None:
            failed.append(span)
    return failed


def start_run(matte: str, request: Path) -> subprocess.Popen[str]:
    """Start one run of the matte tool over its stretch of the sequence."""
    return subprocess.Popen(
        [matte, str(request)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        stdin=subprocess.DEVNULL,
    )


def merge_bounds(masks: Path, spans: list[tuple[int, int]]) -> None:
    """One union over every stretch: the panel is framed by where she is over the whole source."""
    left = top = 10**9
    right = bottom = -1
    width = height = 0
    earlier = masks / MASKS_BOUNDS
    if earlier.is_file():
        found = record(json.loads(earlier.read_text(encoding="utf-8")))
        box = found.get("bounds")
        if isinstance(box, list) and len(box) == 4:
            width = int(str(found.get("width") or 0))
            height = int(str(found.get("height") or 0))
            x, y, w, h = (int(str(value)) for value in box)
            left, top, right, bottom = x, y, x + w, y + h
    for span in spans:
        path = masks / f"masks-bounds-{span[0]:05d}.json"
        if not path.is_file():
            continue
        found = record(json.loads(path.read_text(encoding="utf-8")))
        box = found.get("bounds")
        if not isinstance(box, list) or len(box) != 4:
            continue
        width = max(width, int(str(found.get("width") or 0)))
        height = max(height, int(str(found.get("height") or 0)))
        x, y, w, h = (int(str(value)) for value in box)
        left, top = min(left, x), min(top, y)
        right, bottom = max(right, x + w), max(bottom, y + h)
    if right < 0:
        raise ReplayError("The foreground matte did not report where the character is")
    for span in spans:
        (masks / f"masks-bounds-{span[0]:05d}.json").unlink(missing_ok=True)
    (masks / MASKS_BOUNDS).write_text(
        json.dumps(
            {"width": width, "height": height, "bounds": [left, top, right - left, bottom - top]}
        ),
        encoding="utf-8",
    )


def bounds_of(masks: Path) -> tuple[int, int, int, int]:
    """The union the runs left behind."""
    found = record(json.loads((masks / MASKS_BOUNDS).read_text(encoding="utf-8")))
    box = found.get("bounds")
    if not isinstance(box, list) or len(box) != 4:
        raise ReplayError("The foreground matte did not report where the character is")
    x, y, w, h = (int(str(value)) for value in box)
    return x, y, w, h


def masks_for(
    source: Path,
    directory: Path,
    inset: tuple[int, int, int, int],
    *,
    matte: str,
    ffprobe: str = "ffprobe",
) -> Masks:
    """The window's foreground masks for the whole source, made once.

    A run that stopped early — killed with the pipeline, or a decoder that gave out — leaves a
    prefix of the sequence, and a copy composed from a prefix holds the last mask still for the
    rest of the recording. Only a sequence whose receipt says it reached the source's end is
    reused; anything else is remade.
    """
    masks = directory / MASKS
    receipt = directory / MASKS_RECORD
    if masks.is_dir() and receipt.is_file():
        recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
        made = len(list(masks.glob("mask-*.png")))
        bounds = recorded.get("bounds")
        held = recorded.get("rate")
        rate = held if isinstance(held, int) and held >= 1 else MATTE_RATE
        if (
            recorded.get("window") == list(inset)
            and isinstance(held, int)
            and rate == held
            and recorded.get("sourceSize") == source.stat().st_size
            and recorded.get("count") == made
            and isinstance(recorded.get("seconds"), float)
            and made >= int(float(str(recorded["seconds"])) * rate) - 1
            and isinstance(bounds, list)
            and len(bounds) == 4
        ):
            box = [int(str(value)) for value in bounds]
            return Masks(masks, (box[0], box[1], box[2], box[3]), rate)
    masks.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A sequence read at another density is not this one: the copy would play it at the wrong
    # speed, and her silhouette would run ahead of the picture. It is thrown away, not reused.
    if receipt.is_file():
        held = record(json.loads(receipt.read_text(encoding="utf-8"))).get("rate")
        if held != MATTE_RATE:
            for old in list(masks.glob("mask-*.png")) + list(masks.glob("masks-bounds*.json")):
                old.unlink()
            receipt.unlink()
    duration = seconds_of(source, ffprobe)
    total = int(round(duration * MATTE_RATE))
    if total < 1:
        raise ReplayError("The source is too short to read a silhouette from")
    # A run the model service stopped leaves a prefix of masks and the union it reached. The masks
    # it made are kept and only the rest is inferred, so an interrupted two-hour recording does not
    # start over.
    if not list(masks.glob("mask-*.png")) or not (masks / MASKS_BOUNDS).is_file():
        for old in list(masks.glob("mask-*.png")) + list(masks.glob("masks-bounds-*.json")):
            old.unlink()
    spans = spans_of(total)
    for attempt in range(RESTARTS + 1):
        pending = [span for span in spans if missing_span(masks, span) is not None]
        if not pending:
            break
        failed = read_spans(matte, source, masks, inset, pending, directory)
        if not failed or attempt == RESTARTS:
            break
        restart_service()
    left = [span for span in spans if missing_span(masks, span) is not None]
    if left:
        raise ReplayError(
            f"The foreground matte stopped after {len(list(masks.glob('mask-*.png')))} masks of"
            f" {total}: the shared model service was restarted {RESTARTS} times; the masks it"
            " wrote are kept, and the next run resumes from them"
        )
    merge_bounds(masks, spans)
    count = len(list(masks.glob("mask-*.png")))
    if count < total - 1:
        raise ReplayError(
            f"The foreground matte stopped after {count} masks; the copy would freeze her"
        )
    box = list(bounds_of(masks))
    receipt.write_text(
        json.dumps(
            {
                "window": list(inset),
                "rate": MATTE_RATE,
                "sourceSize": source.stat().st_size,
                "seconds": duration,
                "count": count,
                "bounds": box,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return Masks(masks, (box[0], box[1], box[2], box[3]))


def prepared(
    source: Path,
    directory: Path,
    inset: tuple[int, int, int, int],
    *,
    ffmpeg: str,
    ffprobe: str,
    native: str,
    fitted: bool = False,
) -> Path:
    """The verified bust copy of ``source``, made once: a later window makes another copy.

    ``fitted`` keeps the measured screen whole between bars instead of cropping it to 9:16, so a
    recording whose intent changed that way needs another copy and the record says which one it
    holds."""
    if directory.resolve() == source.resolve().parent:
        raise ReplayError("The bust copy needs a directory apart from its source")
    output, receipt = directory / source.name, directory / RECORD
    # The masks say how densely they were read, and the copy is cut at that rate: a matte read on
    # another host is denser than the model service's own five a second.
    rate = MATTE_RATE
    recorded_masks = directory / MASKS_RECORD
    if recorded_masks.is_file():
        found_rate = record(json.loads(recorded_masks.read_text(encoding="utf-8"))).get("rate")
        if isinstance(found_rate, int) and not isinstance(found_rate, bool) and found_rate >= 1:
            rate = found_rate
    if receipt.exists():
        recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
        picture = recorded.get("picture")
        if not isinstance(picture, list) or len(picture) != 4:
            raise ReplayError("The bust copy no longer matches its record; remove it to redo")
    else:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        measured = picture_for(source, directory, tool=picture_tool(native))
        # The page's rows reach into the measurement's bottom edge only once the stream has
        # started; one sample near the beginning can miss them, so three are read and the
        # shortest picture is kept.
        length = seconds_of(source, ffprobe)
        frame_height = frame_size(source, ffprobe)[1]
        picture = [
            measured[0],
            measured[1],
            measured[2],
            min(
                picture_bottom(
                    source, measured, ffmpeg=ffmpeg, frame_height=frame_height, seconds=at
                )
                for at in (length * 0.25, length * 0.5, length * 0.75)
            ),
        ]
    expected = {
        "source": str(source),
        "sourceSize": source.stat().st_size,
        "sourceSHA256": sha256(source),
        "window": list(inset),
        "picture": picture,
        "matte": {"rate": rate, "tool": MATTE},
        "codeVersion": CODE_VERSION,
        "fitted": fitted,
        "fill": FILL if fitted else None,
        "output": str(output),
    }
    if receipt.exists():
        if {key: recorded.get(key) for key in IDENTITY} != {
            key: expected[key] for key in IDENTITY
        } or recorded.get("outputSHA256") != sha256(output):
            raise ReplayError("The bust copy no longer matches its record; remove it to redo")
        seconds, wrote = recorded.get("seconds"), recorded.get("masks")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            seconds = seconds_of(source, ffprobe)
        if not isinstance(wrote, int) or wrote < int(seconds * rate) - 1:
            raise ReplayError("The bust copy no longer matches its record; remove it to redo")
        return output
    stream = video_stream(source, ffprobe)
    _, audio = decodable.streams(source, ffprobe)
    found = frame_size(source, ffprobe)
    pts = video_pts(source, ffprobe)
    measured = (
        int(str(picture[0])),
        int(str(picture[1])),
        int(str(picture[2])),
        int(str(picture[3])),
    )
    reading = headroom(measured, inset)
    masks = masks_for(source, directory, reading, matte=matte_tool(native), ffprobe=ffprobe)
    # Her silhouette, not the window, frames the panel: a window is measured from her face and
    # carries margin on every side, which would leave her small in the middle of the canvas. The
    # reading window is the one the masks were measured in, so her box is inside it.
    shape = placement(measured, found, reading, box=masks.bounds, screen=fitted)
    layers = directory / LAYERS
    layers.mkdir(mode=0o700, exist_ok=True)
    partial = directory / f"partial-{output.name}"
    partial.unlink(missing_ok=True)
    subprocess.run(
        layers_command(
            source,
            layers,
            shape,
            stream,
            audio,
            ffmpeg=ffmpeg,
            masks=masks.directory,
            copy=partial,
            rate=masks.rate,
            frames=len(pts),
        ),  # fmt: skip
        check=True,
    )
    if video_pts(partial, ffprobe) != pts:
        raise ReplayError("The bust copy moved a source frame; it is not used")
    line = bottom_line(partial, ffmpeg=ffmpeg, panel=shape.placed)
    if line:
        raise ReplayError(
            f"The bust copy draws a {line}-row line along its bottom edge; the picture's page"
            " rows were not all taken off it"
        )
    partial.rename(output)
    (layers / LAYERS_RECORD).write_text(
        json.dumps(layers_record(shape, stream), indent=1) + "\n", encoding="utf-8"
    )
    receipt.write_text(
        json.dumps({**expected, "crop": list(shape.crop), "placed": list(shape.placed),
                    "box": list(masks.bounds),
                    "reading": list(reading),
                    "frames": len(pts), "seconds": seconds_of(source, ffprobe),
                    "masks": len(list(masks.directory.glob("mask-*.png"))),
                    "outputSHA256": sha256(output)}, indent=2) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    # The masks are regenerable from the source and the record names how: a 2-hour recording's
    # sequence is gigabytes of intermediates that nothing reads again.
    for old in list(masks.directory.glob("mask-*.png")) + list(
        masks.directory.glob("masks-bounds*.json")
    ):
        old.unlink()
    masks.directory.rmdir()
    (directory / MASKS_RECORD).unlink(missing_ok=True)
    return output


def relaid(
    inset: tuple[int, int, int, int],
    source: Path,
    directory: Path,
    *,
    ffmpeg: str,
    ffprobe: str,
    native: str,
    fitted: bool = False,
) -> Path:
    """The picture to compose the recording from: ``source``, or a copy carrying ``inset``'s
    window when it changed after ``directory``'s copy was prepared."""
    original = record(json.loads((directory / RECORD).read_text(encoding="utf-8")))
    if original.get("window") == list(inset):
        return source
    # The new copy is made from the recording's own original, never from a copy of it: a copy
    # already carries one window, and re-cutting it would compound the crop.
    # shortcut: the copy is named by its window, not its filters; after changing graph, remove
    # the layout directories made with the old filters, or they are reused.
    digest = hashlib.sha256(
        json.dumps([list(inset), fitted, FILL if fitted else None]).encode()
    ).hexdigest()[:12]
    return prepared(
        Path(str(original["source"])),
        directory / f"layout-{digest}",
        inset,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        native=native,
        fitted=fitted,
    )
