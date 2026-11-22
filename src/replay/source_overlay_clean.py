"""A copy of a source with the fixed overlays its recording names filled by STTN.

Applied when ``edits/<recording>/video-config.json`` lists ``cleanup.overlays``: boxes ``[x, y,
width, height]`` in source pixels, each around an overlay drawn over the whole stream (a goal
banner) that the edit removes. Its pixels are learned from the source itself: ``SAMPLES`` frames
spread over its length give each box pixel's median colour, and a pixel matching its median within
``TOLERANCE`` on every channel in at least ``STABLE`` of them is the overlay's, since the scene
under an overlay changes while its strokes stay put. A box with no such pixel, or with more than
``MOST`` of its pixels stable (a scene that never changed, which the overlay cannot be told from),
is refused. A frame shows the overlays when at least ``PRESENT`` of those pixels match their
median; its mask is then those pixels grown by ``MARGIN`` (the strokes' soft, compressed edges),
and a frame without them keeps its decoded pixels.

An overlay shown elsewhere for a while (moved, resized or retyped) is found by its colours. Its
dominant colours (up to ``COLOURS``, each held by at least ``DOMINANT`` of its pixels) that the
scene rarely shows (at most ``RARE`` of its pixels in nine of ten of ``PROBES`` frames spread over
the source) form the palette. A frame not showing the overlays in place whose palette pixels reach
``LEAST`` of their pixel count has those pixels, grown by ``MARGIN``, filled by the same STTN in
the last pass, ``CHUNK`` frames at a time, each run of frames whose pixels fit one band of the fill
filled on its own; a run's first chunk also gives the model the ``CONTEXT_FRAMES`` frames before
the run, which show what the moved overlay covers. A colour the scene shows too is never searched
for, so an overlay of common colours is filled only in place.

The overlays are learned once and kept as evidence (``overlays.npz`` with ``learned.json``). The
band of rows holding them, with ``source_comment_clean.CONTEXT`` around, is then filled the comment
boxes' way (``source_comment_clean.fill``: the pinned STTN, then a region far from its
surroundings' brightness refilled spatially), ``CHUNK`` frames at a time under a GPU lease each,
and stored segment by segment (``SEGMENT`` frames, each a band movie and a record binding it to the
source, the evidence and the settings). A run that stops (the external SSD detaches for a moment
under load) resumes at the first segment without a matching record: the source is decoded from its
start again and recorded segments are only skipped, so no seek has to land on an exact frame. Last,
one pass copies the pixels a fill can change from the bands into every frame showing the overlays
and encodes the whole video once more with every PTS kept and the audio copied
(``source_comment_clean.encoder``); the band segments are then removed. The copy keeps the source's
name in its own directory beside the evidence and a record (source and evidence SHA-256, boxes,
settings, STTN checkpoint, code version, the frame runs without the overlays in place, the palette
and the runs filled by it, output SHA-256); a rerun reuses it only while the record matches.
"""

import argparse
import functools
import json
import shutil
import subprocess
import sys
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

import cv2
import numpy as np
from numpy.typing import NDArray

from replay import gpu_lease, subtitle_sttn, video_config
from replay import source_comment_clean as comments
from replay.core import ReplayError
from replay.edit_completion import load_config
from replay.recordings import record
from replay.source_lead_in import sha256, video_pts, video_stream
from replay.yolo_track import probe_video

Box = tuple[int, int, int, int]
Image = NDArray[np.uint8]
Inpainter = Callable[[], subtitle_sttn.Tiler]

DIRECTORY = "source-overlay-clean"
RECORD = "overlay-clean.json"
EVIDENCE = "overlays.npz"
LEARNED = "learned.json"
SEGMENTS = "segments"
CODE_VERSION = "overlay-clean-v1"
# Measured on youtube-Ex34B2Bj6oU: over 123 samples its banner's strokes matched their median in
# every sample but the first (the stream's opening screen), its sky and pattern in few.
SAMPLES = 120
TOLERANCE = 30
STABLE = 0.9
MOST = 0.6
PRESENT = 0.9
MARGIN = 2
CHUNK = comments.CHUNK
SEGMENT = 20 * CHUNK  # about five minutes of a 30 fps source: what a detach can cost
BAND_BITRATE = "8M"  # over 3 bits a pixel for a 720-wide band: only its filled pixels are kept
# Its own version, so the band segments filled before the overlays shown elsewhere were found stay
# valid. youtube-Ex34B2Bj6oU's banner was typed and resized live for 83 s before it settled; its
# purple showed nowhere in the scene.
# v1 filled a chunk's frames as one, cut by the fill's bands; v2 lacked the frames before a run.
MOVED_VERSION = "overlay-moved-v3"
COLOURS = 3
DOMINANT = 0.1
RARE = 1e-4
PROBES = 24
LEAST = 0.05
# The frames before a moved run that its first chunk's fill reads, each with one pixel to fill
# DOT_STEP columns apart: youtube-Ex34B2Bj6oU's VRCHAT logo under 「寝てます」 came back whole.
CONTEXT_FRAMES = 30
DOT_STEP = 8  # beyond subtitle_sttn.MASK_GROWTH and REUSE_SLACK, so no frame reuses another's


@dataclass(frozen=True, slots=True)
class Overlay:
    """The overlays' own pixels in a frame and their median colours (BGR)."""

    pixels: NDArray[np.bool_]
    medians: Image


@dataclass(frozen=True, slots=True)
class Band:
    """The rows ``[top, bottom)`` the fill reads, with the overlays' pixels and medians there, what
    the fill replaces (``mask``) and every pixel it can change (``changed``: the mask grown as
    ``subtitle_sttn.fill_band`` and the brightness guard grow it)."""

    top: int
    bottom: int
    pixels: NDArray[np.bool_]
    medians: NDArray[np.int16]
    mask: NDArray[np.bool_]
    changed: NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class Palette:
    """The overlays' colours (BGR) searched for where they are not in place, and how many pixels
    of them a frame needs."""

    colours: NDArray[np.int16]
    least: int


def intent(edit_root: Path) -> list[Box]:
    """The overlays ``video-config.json`` asks to remove (validated there), or none."""
    present, cleanup = video_config.setting(edit_root, "cleanup")
    if not present or "overlays" not in record(cleanup):
        return []
    return video_config.overlays(record(cleanup)["overlays"])


def location(edit_root: Path, source: Path) -> Path:
    """The cleaned copy's path: ``<deliveryRoot>/source-overlay-clean/<recording>/<name>``."""
    storage = load_config(edit_root).storage_root
    if storage is None:
        raise ReplayError("The recording has no bound storage for an overlay-cleaned copy")
    return storage.parent / DIRECTORY / edit_root.name / source.name


def overlay_pixels(crops: Image, box: Box) -> tuple[NDArray[np.bool_], Image]:
    """(the overlay's pixels, their medians) in one box's sampled crops (samples, h, w, 3)."""
    median = np.median(crops, axis=0).astype(np.uint8)
    matching = np.abs(crops.astype(np.int16) - median).max(axis=-1) <= TOLERANCE
    stable = matching.mean(axis=0) >= STABLE
    if not stable.any():
        raise ReplayError(f"No fixed overlay stays in the box {list(box)}")
    if float(stable.mean()) > MOST:
        raise ReplayError(
            f"The scene in the box {list(box)} never changes: its overlay cannot be told from it"
        )
    return stable, median


def sample(source: Path, seconds: float, shape: tuple[int, int], *, ffmpeg: str) -> Image:
    """The frame at `seconds`, converted the way the decoder of every frame converts it."""
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{seconds:.3f}", "-i", str(source),
         "-frames:v", "1",
         "-vf", f"scale=in_color_matrix={comments.MATRIX}:flags={comments.SCALING},format=bgr24",
         "-f", "rawvideo", "pipe:1"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    if len(raw) != shape[0] * shape[1] * 3:
        raise ReplayError(f"No frame decoded at {seconds:.3f} s of {source.name}")
    return np.frombuffer(raw, np.uint8).reshape(*shape, 3)


def learned(
    source: Path, boxes: list[Box], shape: tuple[int, int], seconds: float, *, ffmpeg: str
) -> Overlay:
    """The overlays of `boxes`, learned from ``SAMPLES`` frames spread over `seconds`."""
    height, width = shape
    if any(x + w > width or y + h > height for x, y, w, h in boxes):
        raise ReplayError("An overlay box reaches outside the frame")
    frames = np.stack([
        sample(source, (index + 0.5) * seconds / SAMPLES, shape, ffmpeg=ffmpeg)
        for index in range(SAMPLES)
    ])  # fmt: skip
    pixels = np.zeros(shape, bool)
    medians = np.zeros((*shape, 3), np.uint8)
    for x, y, w, h in boxes:
        stable, median = overlay_pixels(frames[:, y : y + h, x : x + w], (x, y, w, h))
        pixels[y : y + h, x : x + w] |= stable
        medians[y : y + h, x : x + w][stable] = median[stable]
    return Overlay(pixels, medians)


def grown(mask: NDArray[np.bool_], radius: int) -> NDArray[np.bool_]:
    return cv2.dilate(mask.astype(np.uint8), np.ones((2 * radius + 1,) * 2, np.uint8)) > 0


def band_of(overlay: Overlay) -> Band:
    """The band around the overlays, its edges on even rows for 4:2:0 movies."""
    rows = np.flatnonzero(overlay.pixels.any(axis=1))
    top = max(0, int(rows[0]) - comments.CONTEXT) // 2 * 2
    bottom = min(overlay.pixels.shape[0], -(-(int(rows[-1]) + 1 + comments.CONTEXT) // 2) * 2)
    pixels = overlay.pixels[top:bottom]
    mask = grown(pixels, MARGIN)
    return Band(top, bottom, pixels, overlay.medians[top:bottom][pixels].astype(np.int16), mask,
                grown(mask, subtitle_sttn.MASK_GROWTH))  # fmt: skip


def showing(rows: Image, band: Band) -> bool:
    """Whether a frame's band shows the overlays: ``PRESENT`` of their pixels match medians."""
    seen = rows[band.pixels].astype(np.int16)
    matching = np.abs(seen - band.medians).max(axis=-1) <= TOLERANCE
    return float(matching.mean()) >= PRESENT


def colours_of(overlay: Overlay) -> list[NDArray[np.int16]]:
    """The overlays' dominant colours: each the median of the pixels left within ``TOLERANCE`` of
    the commonest colour left, while at least ``DOMINANT`` of all their pixels are."""
    pixels = overlay.medians[overlay.pixels].astype(np.int16)
    found: list[NDArray[np.int16]] = []
    left = pixels
    while len(found) < COLOURS and len(left):
        _, inverse, counts = np.unique(
            left // TOLERANCE, axis=0, return_inverse=True, return_counts=True
        )
        centre = np.median(left[inverse.reshape(-1) == np.argmax(counts)], axis=0)
        near = np.abs(left - centre).max(axis=-1) <= TOLERANCE
        if int(near.sum()) < DOMINANT * len(pixels):
            break
        found.append(np.median(left[near], axis=0).astype(np.int16))
        left = left[~near]
    return found


def palette_of(overlay: Overlay, probes: Image) -> Palette:
    """The overlays' dominant colours that at most ``RARE`` of the scene's pixels show in nine of
    ten `probes` (the overlays' own pixels and soft edges left out)."""
    scene = probes[:, ~grown(overlay.pixels, MARGIN + subtitle_sttn.MASK_GROWTH)].astype(np.int16)
    kept = [
        colour
        for colour in colours_of(overlay)
        if np.percentile((np.abs(scene - colour).max(axis=-1) <= TOLERANCE).mean(axis=1), 90)
        <= RARE
    ]
    least = max(1, round(LEAST * int(overlay.pixels.sum())))
    return Palette(np.array(kept, np.int16).reshape(-1, 3), least)


def probes_of(source: Path, shape: tuple[int, int], seconds: float, *, ffmpeg: str) -> Image:
    return np.stack([
        sample(source, (index + 0.5) * seconds / PROBES, shape, ffmpeg=ffmpeg)
        for index in range(PROBES)
    ])  # fmt: skip


def elsewhere(frame: Image, palette: Palette) -> NDArray[np.bool_] | None:
    """The mask of a frame that does not show the overlays in place but shows their colours (moved,
    resized or retyped): its palette pixels grown by ``MARGIN``, when it has ``palette.least``."""
    if not len(palette.colours):
        return None
    signed = frame.astype(np.int16)
    match = np.zeros(frame.shape[:2], bool)
    for colour in palette.colours:
        match |= np.abs(signed - colour).max(axis=-1) <= TOLERANCE
    return grown(match, MARGIN) if int(match.sum()) >= palette.least else None


def band_runs(masks: list[NDArray[np.bool_]]) -> list[tuple[int, int]]:
    """Consecutive ``[start, stop)`` runs of non-empty `masks` whose masked rows, with
    ``source_comment_clean.CONTEXT`` around, fit one band of its fill.

    The fill splits a taller span of rows into bands, a band's edge then cuts through the strokes,
    and the model's tile mirrors them over that edge as background: youtube-Ex34B2Bj6oU kept
    purple stripes where 「寝てます」 slid down from the top of the frame.
    """
    # shortcut: a frame whose own strokes span more rows than a band is still cut; split its fill
    # by rows if an overlay that tall is ever named.
    runs: list[tuple[int, int]] = []
    start, top, bottom = 0, 0, 0
    for index, mask in enumerate(masks):
        rows = np.flatnonzero(mask.any(axis=1))
        first, last = int(rows[0]), int(rows[-1])
        if index == 0:
            top, bottom = first, last
        elif max(bottom, last) - min(top, first) + 1 + 2 * comments.CONTEXT > comments.BAND:
            runs.append((start, index))
            start, top, bottom = index, first, last
        else:
            top, bottom = min(top, first), max(bottom, last)
    return [*runs, (start, len(masks))] if masks else []


def dots(count: int, group: list[NDArray[np.bool_]]) -> NDArray[np.bool_]:
    """Masks for `count` reference frames: one pixel each, on the middle of the rows `group`
    fills (the band stays the same) and ``DOT_STEP`` columns apart. The fill gives its model only
    frames with pixels to fill, and lets a frame whose pixels lie near the last computed frame's
    reuse that frame's fill instead."""
    rows = np.flatnonzero(np.logical_or.reduce(group).any(axis=1))
    marked = np.zeros((count, *group[0].shape), bool)
    columns = np.arange(count) * DOT_STEP % group[0].shape[1]
    marked[np.arange(count), (int(rows[0]) + int(rows[-1])) // 2, columns] = True
    return marked


def evidence_of(
    source: Path, boxes: list[Box], shape: tuple[int, int], seconds: float, directory: Path,
    digest: str, *, ffmpeg: str,
) -> tuple[Overlay, str]:  # fmt: skip
    """The overlays learned once for this source and these boxes (a resumed run reads them back),
    and the evidence's SHA-256."""
    evidence, learned_record = directory / EVIDENCE, directory / LEARNED
    wanted = {"sourceSHA256": digest, "boxes": [list(box) for box in boxes],
              "settings": settings(), "codeVersion": CODE_VERSION}  # fmt: skip
    if learned_record.exists() and evidence.exists():
        recorded = record(json.loads(learned_record.read_text(encoding="utf-8")))
        kept = {key: recorded.get(key) for key in wanted}
        if kept == wanted and recorded.get("evidenceSHA256") == sha256(evidence):
            with np.load(evidence) as data:
                return Overlay(data["pixels"], data["medians"]), sha256(evidence)
    overlay = learned(source, boxes, shape, seconds, ffmpeg=ffmpeg)
    partial = directory / f"partial-{EVIDENCE}"
    with partial.open("wb") as stream:
        np.savez_compressed(stream, pixels=overlay.pixels, medians=overlay.medians)
    partial.rename(evidence)
    digest = sha256(evidence)
    learned_record.write_text(
        json.dumps({**wanted, "evidenceSHA256": digest}, indent=2) + "\n", encoding="utf-8"
    )
    return overlay, digest


def band_encoder(
    output: Path, band: Band, width: int, rate: Fraction, *, ffmpeg: str
) -> list[str]:  # fmt: skip
    return [
        ffmpeg, "-v", "error", "-nostdin", "-f", "rawvideo", "-pixel_format", "bgr24",
        "-video_size", f"{width}x{band.bottom - band.top}", "-framerate", str(rate),
        "-i", "pipe:0",
        "-vf", f"scale=out_color_matrix={comments.MATRIX}:out_range=tv:flags={comments.SCALING},"
               "format=yuv420p",
        "-c:v", "hevc_videotoolbox", "-b:v", BAND_BITRATE, "-tag:v", "hvc1", str(output),
    ]  # fmt: skip


def segment_files(directory: Path, index: int) -> tuple[Path, Path]:
    """(band movie, record) of one segment."""
    base = directory / SEGMENTS / f"segment-{index:05d}"
    return base.with_suffix(".mp4"), base.with_suffix(".json")


def recorded_segment(directory: Path, index: int, expected: dict[str, object]) -> list[bool] | None:
    """The `shown` flags of a finished segment whose record matches `expected`, else None."""
    movie, receipt = segment_files(directory, index)
    if not receipt.exists() or not movie.exists():
        return None
    recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
    flags = recorded.get("shown")
    if (
        {key: recorded.get(key) for key in expected} != expected
        or not isinstance(flags, list)
        or not all(isinstance(flag, bool) for flag in flags)
        or recorded.get("bandSHA256") != sha256(movie)
    ):
        return None
    return flags


def reader(movie: Path, shape: tuple[int, int], *, ffmpeg: str) -> Iterator[Image]:
    """Every frame of `movie` in order, decoded ahead on a thread."""
    return comments.prefetched(comments.frames_of(comments.decoder(movie, ffmpeg=ffmpeg), shape))


def next_frame(frames: Iterator[Image], movie: Path) -> Image:
    frame = next(frames, None)
    if frame is None:
        raise ReplayError(f"{movie.name} ended before its last frame was read")
    return frame


def filled_segment(
    frames: Iterator[Image], count: int, band: Band, inpainter: Inpainter, *, source: Path,
    width: int, encode: list[str], lease: str,
) -> list[bool]:  # fmt: skip
    """Fill the band of the next `count` frames where they show the overlays and encode it; which
    of them showed the overlays."""
    shown: list[bool] = []
    with subprocess.Popen(encode, stdin=subprocess.PIPE) as process:
        sink = process.stdin
        if sink is None:
            raise ReplayError("ffmpeg took no input stream")
        # One buffer of band rows filled in place: the rest of each frame is not kept.
        chunk: Image = np.empty((CHUNK, band.bottom - band.top, width, 3), np.uint8)
        held = 0

        def flush() -> None:
            nonlocal held
            rows, marked = chunk[:held], shown[len(shown) - held :]
            if any(marked):
                masks = np.zeros((held, *band.mask.shape), bool)
                masks[np.array(marked)] = band.mask
                with gpu_lease.lease(gpu_lease.root(), lease):
                    rows = comments.fill(rows, masks, inpainter())
            sink.write(rows.data)
            held = 0

        for _ in range(count):
            chunk[held] = next_frame(frames, source)[band.top : band.bottom]
            shown.append(showing(chunk[held], band))
            held += 1
            if held == CHUNK:
                flush()
        if held:
            flush()
        sink.close()
    if process.returncode != 0:
        raise ReplayError("A band segment was not encoded completely")
    return shown


def filled_segments(
    source: Path, band: Band, inpainter: Inpainter, *, shape: tuple[int, int], frames: int,
    rate: Fraction, directory: Path, base: dict[str, object], ffmpeg: str, lease: str,
) -> list[bool]:  # fmt: skip
    """Every segment's band filled and stored, recorded ones skipped; which frames showed the
    overlays."""
    (directory / SEGMENTS).mkdir(mode=0o700, exist_ok=True)
    plan = [
        {**base, "index": index, "start": start, "stop": min(start + SEGMENT, frames)}
        for index, start in enumerate(range(0, frames, SEGMENT))
    ]  # fmt: skip
    done = [recorded_segment(directory, index, expected) for index, expected in enumerate(plan)]
    if all(flags is not None for flags in done):
        return [flag for flags in done if flags is not None for flag in flags]
    decoded = reader(source, shape, ffmpeg=ffmpeg)
    shown: list[bool] = []
    for index, (expected, flags) in enumerate(zip(plan, done, strict=True)):
        count = int(str(expected["stop"])) - int(str(expected["start"]))
        if flags is not None:
            for _ in range(count):  # a recorded segment's frames are only decoded past
                next_frame(decoded, source)
            shown += flags
            continue
        movie, receipt = segment_files(directory, index)
        partial = movie.with_name(f"partial-{movie.name}")
        partial.unlink(missing_ok=True)
        encode = band_encoder(partial, band, shape[1], rate, ffmpeg=ffmpeg)
        filled = filled_segment(decoded, count, band, inpainter, source=source, width=shape[1],
                                encode=encode, lease=lease)  # fmt: skip
        partial.rename(movie)
        receipt.write_text(
            json.dumps({**expected, "shown": filled, "bandSHA256": sha256(movie)}) + "\n",
            encoding="utf-8",
        )  # fmt: skip
        shown += filled
    if next(decoded, None) is not None:
        raise ReplayError(f"{source.name} holds more frames than its probe listed")
    return shown


def assemble(
    source: Path, band: Band, shown: list[bool], *, shape: tuple[int, int], directory: Path,
    encode: list[str], ffmpeg: str, palette: Palette, inpainter: Inpainter, lease: str,
) -> list[bool]:  # fmt: skip
    """Every frame encoded in order: with the changed pixels of its stored band where it showed
    the overlays, else filled where it shows their palette; which frames were filled so."""
    decoded = reader(source, shape, ffmpeg=ffmpeg)
    moved: list[bool] = []
    with subprocess.Popen(encode, stdin=subprocess.PIPE) as process:
        sink = process.stdin
        if sink is None:
            raise ReplayError("ffmpeg took no input stream")
        held: list[tuple[Image, NDArray[np.bool_]]] = []
        recent: deque[Image] = deque(maxlen=CONTEXT_FRAMES)  # the frames before a moved run
        fresh = True  # whether held starts its run, so the frames before it are still near

        def flush() -> None:
            nonlocal fresh
            if not held:
                return
            context = list(recent) if fresh else []
            for first, stop in band_runs([mask for _, mask in held]):
                group = [mask for _, mask in held[first:stop]]
                frames = np.stack([*context, *(frame for frame, _ in held[first:stop])])
                masks = np.concatenate([dots(len(context), group), np.stack(group)])
                with gpu_lease.lease(gpu_lease.root(), lease):
                    frames = comments.fill(frames, masks, inpainter())
                sink.write(frames[len(context) :].data)
            held.clear()
            fresh = False

        for index, start in enumerate(range(0, len(shown), SEGMENT)):
            movie, _ = segment_files(directory, index)
            bands = comments.frames_of(
                comments.decoder(movie, ffmpeg=ffmpeg), (band.bottom - band.top, shape[1])
            )
            for position in range(start, min(start + SEGMENT, len(shown))):
                frame, filled = next_frame(decoded, source), next_frame(bands, movie)
                mask = None if shown[position] else elsewhere(frame, palette)
                moved.append(mask is not None)
                if mask is not None:
                    held.append((frame, mask))
                    if len(held) == CHUNK:
                        flush()
                    continue
                flush()
                fresh = True
                if shown[position]:
                    frame[band.top : band.bottom][band.changed] = filled[band.changed]
                sink.write(frame.data)
                recent.append(frame)
            if next(bands, None) is not None:
                raise ReplayError(f"{movie.name} holds more frames than its segment")
        flush()
        sink.close()
    if process.returncode != 0:
        raise ReplayError("The overlay-cleaned copy was not encoded completely")
    return moved


def absent(shown: list[bool]) -> list[list[int]]:
    """The ``[start, stop)`` frame runs that did not show the overlays."""
    runs: list[list[int]] = []
    for index, flag in enumerate(shown):
        if flag:
            continue
        if runs and runs[-1][1] == index:
            runs[-1][1] = index + 1
        else:
            runs.append([index, index + 1])
    return runs


def settings() -> dict[str, object]:
    return {
        "samples": SAMPLES, "tolerance": TOLERANCE, "stable": STABLE, "most": MOST,
        "present": PRESENT, "margin": MARGIN, "chunk": CHUNK, "segment": SEGMENT,
        "bandBitrate": BAND_BITRATE, "context": comments.CONTEXT, "matrix": comments.MATRIX,
        "scaling": comments.SCALING, "guard": comments.GUARD,
    }  # fmt: skip


def moved_settings() -> dict[str, object]:
    return {
        "version": MOVED_VERSION, "colours": COLOURS, "dominant": DOMINANT, "rare": RARE,
        "probes": PROBES, "least": LEAST, "context": CONTEXT_FRAMES,
    }  # fmt: skip


def prepared(
    source: Path, output: Path, boxes: list[Box], *, sttn: dict[str, object], ffmpeg: str,
    ffprobe: str, lease: str,
) -> Path:  # fmt: skip
    """The verified overlay-cleaned copy of `source` at `output`."""
    directory = output.parent
    if directory.resolve() == source.resolve().parent or output.name != source.name:
        raise ReplayError("The overlay-cleaned copy needs its own directory and the source's name")
    stream = video_stream(source, ffprobe)
    width, height, rate = probe_video(source, ffprobe)
    shape = (height, width)
    digest = sha256(source)
    receipt = directory / RECORD
    expected = {
        "source": str(source),
        "sourceSize": source.stat().st_size,
        "sourceSHA256": digest,
        "boxes": [list(box) for box in boxes],
        "settings": settings(),
        "sttn": str(sttn["checkpointSHA256"]),
        "codeVersion": CODE_VERSION,
        "movedSettings": moved_settings(),
        "output": str(output),
    }
    if receipt.exists():
        recorded = record(json.loads(receipt.read_text(encoding="utf-8")))
        kept = {key: recorded.get(key) for key in expected}
        evidence = directory / EVIDENCE
        if (
            kept != expected
            or not evidence.exists()
            or recorded.get("evidenceSHA256") != sha256(evidence)
            or recorded.get("outputSHA256") != sha256(output)
        ):
            raise ReplayError("The overlay-cleaned copy no longer matches its record; remove it")
        return output
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    pts = video_pts(source, ffprobe)
    seconds = float((pts[-1] - pts[0]) * Fraction(str(stream["time_base"])))
    overlay, evidence_digest = evidence_of(source, boxes, shape, seconds, directory, digest,
                                           ffmpeg=ffmpeg)  # fmt: skip
    band = band_of(overlay)
    inpainter = functools.cache(
        lambda: subtitle_sttn.Inpainter(
            Path(str(sttn["directory"])),
            checkpoint_sha=str(sttn["checkpointSHA256"]),
            architecture_sha=str(sttn["architectureSHA256"]),
        )
    )
    base: dict[str, object] = {
        "sourceSHA256": digest, "evidenceSHA256": evidence_digest, "settings": settings(),
        "sttn": str(sttn["checkpointSHA256"]), "codeVersion": CODE_VERSION,
    }  # fmt: skip
    shown = filled_segments(source, band, inpainter, shape=shape, frames=len(pts), rate=rate,
                            directory=directory, base=base, ffmpeg=ffmpeg, lease=lease)  # fmt: skip
    palette = palette_of(overlay, probes_of(source, shape, seconds, ffmpeg=ffmpeg))
    script, partial = directory / "timing-commands.txt", directory / f"partial-{output.name}"
    partial.unlink(missing_ok=True)
    script.write_text(comments.timing(pts, rate), encoding="utf-8")
    encode = comments.encoder(source, partial, script, stream, shape, rate=rate, ffmpeg=ffmpeg)
    moved = assemble(source, band, shown, shape=shape, directory=directory, encode=encode,
                     ffmpeg=ffmpeg, palette=palette, inpainter=inpainter, lease=lease)  # fmt: skip
    if video_pts(partial, ffprobe) != pts:
        raise ReplayError("The overlay-cleaned copy moved a source frame; it is not used")
    partial.rename(output)
    receipt.write_text(
        json.dumps({**expected, "evidenceSHA256": evidence_digest, "frames": len(shown),
                    "framesShowing": sum(shown), "absent": absent(shown),
                    "palette": palette.colours.tolist(),
                    "moved": absent([not flag for flag in moved]),  # the runs filled by colour
                    "outputSHA256": sha256(output)}, indent=2) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    stored = sorted((directory / SEGMENTS).iterdir())
    size = sum(path.stat().st_size for path in stored)
    shutil.rmtree(directory / SEGMENTS)
    print(f"Removed {len(stored)} band segment files ({size} bytes) of {output}", file=sys.stderr)
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("edit_root", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--defaults", type=Path, required=True, help="the cleanup defaults")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    arguments = parser.parse_args(argv)
    boxes = intent(arguments.edit_root)
    if not boxes:
        raise ReplayError(f"{arguments.edit_root.name} names no cleanup.overlays")
    defaults = record(json.loads(arguments.defaults.read_text(encoding="utf-8")))
    output = prepared(
        arguments.source, location(arguments.edit_root, arguments.source), boxes,
        sttn=record(defaults["sttn"]), ffmpeg=arguments.ffmpeg, ffprobe=arguments.ffprobe,
        lease=arguments.edit_root.name,
    )  # fmt: skip
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
