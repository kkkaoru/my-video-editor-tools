"""Intersect candidate cuts with the decoded audio envelope without inventing silence.

The envelope is every run of decoded audio frames: where the source's audio stream itself has a
hole of at least ``HOLE_SECONDS`` (packets lost in a live stream; 10/27: 7.55 s at 826.37 s, no
audio frame at all), the hole is not audio support either, so a cut across it is split around it.
A cut that kept such a hole would join seconds of video to the few samples around it, which the
clocked audio stages rightly refuse as an impossible rate change. Shorter gaps (10/27's 0.61 s at
its video splice passes the rate bound) and overlaps keep their existing clock policy, unless the
cut holding them is so short that its decoded audio would still break that bound (``RATE_CHANGE``;
eWgX9jkjNpA: a 0.998 s hole filling a 1.03 s cut): such a cut is split at every hole of a frame.
Recognition is evidence against removal, never proof of silence.
"""

import argparse
import json
import os
from bisect import bisect_right
from dataclasses import asdict, dataclass
from fractions import Fraction
from math import ceil, floor
from pathlib import Path

from replay.audio_clock import AudioFrameClock
from replay.caption_projection import CutSpan
from replay.caption_repair import ClockLabel
from replay.continuous_quiet_plan import _labels
from replay.core import ReplayError
from replay.input_hash_snapshot import InputHashSnapshot
from replay.recordings import record
from replay.stages import file_digest

MAX_BYTES = 128 * 1024 * 1024
MAX_CUTS = 200_000  # a 24 h source with frequent pauses stays below this
MAX_LABELS = 1_000_000  # a 24 h source with frequent pauses stays below this
HOLE_SECONDS = Fraction(1)
# Labels are written to the microsecond, so one ending with the audio may round past its end.
LABEL_RESOLUTION = Fraction(1, 1_000_000)
RATE_CHANGE = Fraction(1, 2)  # caption_native_continuation.MAXIMUM_RATE_CHANGE (an import cycle)


@dataclass(frozen=True, slots=True)
class SupportIntersection:
    cuts: tuple[CutSpan, ...]
    removed: tuple[tuple[int, int], ...]
    first_frame: int
    end_frame: int
    silent_labels: tuple[ClockLabel, ...] = ()


def _protect_labels(
    removed: tuple[tuple[int, int], ...],
    labels: tuple[ClockLabel, ...],
    fps: int,
    support: tuple[tuple[Fraction, Fraction], ...],
    decoded: tuple[tuple[Fraction, Fraction], ...],
) -> tuple[ClockLabel, ...]:
    """Reject every label in a removed frame, except speech wholly inside decoded audio and
    silent labels over a hole; return the silent ones.

    Trimming to whole frames removes the partial frame at each end of the decoded audio. An
    interval label inside the audio may start (or end) in that frame; the shared token
    projection keeps it and clamps it to the retained cut. A label across an internal hole
    with under one video frame of decoded samples in all has no audible speech (cuts and
    recognition share one decoded clock): it is recognition over missing audio, removed and
    reported. A label whose start lies in that same partial frame before a hole it spans
    keeps its speech the same way (11/24 2026-11-24). Points are never exempt.
    """
    holes = tuple((a[1], b[0]) for a, b in zip(support, support[1:], strict=False))
    silent: list[ClockLabel] = []
    ends = tuple(Fraction(end, fps) for _, end in removed)
    for label in labels:
        start, end = Fraction(str(label.start)), Fraction(str(label.end))
        index = bisect_right(ends, start)
        if index == len(removed):
            continue
        low, high = (Fraction(value, fps) for value in removed[index])
        point_removed = start == end and low <= start < high
        supported = start < end and any(
            low - LABEL_RESOLUTION <= start and end <= high + LABEL_RESOLUTION
            for low, high in support
        )
        if point_removed or (start < high and end > low and not supported):
            heard = sum(
                (max(min(end, b) - max(start, a), Fraction(0)) for a, b in decoded), Fraction(0)
            )
            over_hole = any(start < b and end > a for a, b in holes)
            if not point_removed and heard < Fraction(1, fps) and over_hole:
                silent.append(label)
            elif point_removed or not _bridges_holes(start, end, removed, fps, decoded):
                raise ReplayError("Audio-support trimming intersects recognized speech or a point")
    return tuple(silent)


def _bridges_holes(
    start: Fraction,
    end: Fraction,
    removed: tuple[tuple[int, int], ...],
    fps: int,
    decoded: tuple[tuple[Fraction, Fraction], ...],
) -> bool:
    """True when a label ends in a retained frame and every removed span under it holds only
    the partial edge frames of decoded audio around a hole: the join keeps all of its speech
    (11/13 2026-11-14: one word recognized across a 2 s source hole). Its start may also lie in
    the leading partial frame of the first such span, the one the whole-frame trim drops anyway
    (11/24 2026-11-24: 「で」 begins 16 ms before a 1.07 s hole and continues 0.24 s after it)."""
    frame = Fraction(1, fps)
    inside = [
        (Fraction(low, fps), Fraction(high, fps))
        for low, high in removed
        if Fraction(low, fps) < end and Fraction(high, fps) > start
    ]
    return bool(inside) and all(
        high < end
        and (
            start < low or (start - low < frame and any(a < start and b > low for a, b in decoded))
        )
        and all(min(high, b) - max(low, a) < frame for a, b in decoded)
        for low, high in inside
    )


def support_spans(
    clock: AudioFrameClock, *, fps: int, hole: Fraction = HOLE_SECONDS
) -> tuple[tuple[Fraction, Fraction], ...]:
    """The decoded audio's runs in source seconds, split at holes of at least ``hole``
    (and at least one video frame)."""
    spans: list[tuple[Fraction, Fraction]] = []
    for pts, samples in zip(clock.pts, clock.samples, strict=True):
        start = pts * clock.time_base
        end = start + Fraction(samples, clock.sample_rate)
        if spans and start - spans[-1][1] < max(hole, Fraction(1, fps)):
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return tuple(spans)


def whole_frames(spans: tuple[tuple[Fraction, Fraction], ...], fps: int) -> list[tuple[int, int]]:
    """The complete video frames inside each span."""
    frames = [(ceil(low * fps), floor(high * fps)) for low, high in spans]
    return [(low, high) for low, high in frames if low < high]


def intersect(
    cuts: tuple[CutSpan, ...],
    labels: tuple[ClockLabel, ...],
    clock: AudioFrameClock,
    *,
    fps: int,
) -> SupportIntersection:
    """Trim only unsupported outer frames; reject every intersecting native label.

    Whole video frames must fit the decoded envelope: ceil the start and floor
    the end. Removed points are rejected conservatively as unresolved evidence.
    Output offsets are rebuilt once; source and recognition clocks are unchanged.
    """
    if type(fps) is not int or not 1 <= fps <= 120:
        raise ReplayError("Invalid integral video frame rate")
    if not 1 <= len(cuts) <= MAX_CUTS or len(labels) > MAX_LABELS:
        raise ReplayError("Audio-support intersection exceeds its input budget")
    audio = support_spans(clock, fps=fps)
    frames = whole_frames(audio, fps)
    samples = support_spans(clock, fps=fps, hole=Fraction(0))
    fine = whole_frames(samples, fps)
    if not frames:
        raise ReplayError("No complete video frame lies inside decoded audio support")
    first, end = frames[0][0], frames[-1][1]
    result: list[CutSpan] = []
    removed: list[tuple[int, int]] = []
    source_end = old_offset = new_offset = 0
    for cut in cuts:
        if (
            any(type(value) is not int for value in asdict(cut).values())
            or cut.source_start_frame < source_end
            or cut.output_start_frame != old_offset
        ):
            raise ReplayError("Expected ordered disjoint cuts with contiguous output offsets")
        source_end = cut.source_end_frame
        old_offset += cut.duration_frames
        position = cut.source_start_frame
        decoded = sum(max(min(b, cut.source_end_frame) - max(a, position), 0) for a, b in fine)
        within = fine if decoded < (1 - RATE_CHANGE) * cut.duration_frames else frames
        for support_low, support_high in within:
            low = max(support_low, cut.source_start_frame)
            high = min(support_high, cut.source_end_frame)
            if low >= high:
                continue
            if position < low:
                removed.append((position, low))
            result.append(CutSpan(low, high, new_offset))
            new_offset += high - low
            position = high
        if position < cut.source_end_frame:
            removed.append((position, cut.source_end_frame))
    silent = _protect_labels(tuple(removed), labels, fps, audio, samples)
    if not result:
        raise ReplayError("Audio-support intersection removes every retained cut")
    return SupportIntersection(tuple(result), tuple(removed), first, end, silent)


def support_record(result: SupportIntersection) -> dict[str, object]:
    """The ``audioSupport`` evidence a candidate cut plan records (and its verifier rebuilds)."""
    return {
        "policy": "outer-envelope-whole-frames-no-recognition-removal",
        "firstFrame": result.first_frame,
        "endFrame": result.end_frame,
        "removedFrames": [list(span) for span in result.removed],
        "recognizedSpeechRemoved": False,
        "silentLabelsRemoved": [
            {"text": label.text, "start": label.start, "end": label.end}
            for label in result.silent_labels
        ],
        "internalGapsVerified": False,
    }


def _local(path: Path, *, output: bool = False) -> Path:
    path = path.absolute()
    if path != path.resolve(strict=not output) or not path.is_relative_to(Path.cwd()):
        raise ReplayError("Audio-support artifacts must be canonical checkout paths")
    if output:
        if (
            path.exists()
            or not path.parent.is_dir()
            or not path.is_relative_to(Path.cwd() / "edits/work")
        ):
            raise ReplayError("Expected a new repository work output")
    elif not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ReplayError("Expected a bounded regular JSON input")
    return path


def _read(path: Path) -> dict[str, object]:
    return record(json.loads(path.read_text(encoding="utf-8")))


def _binding(value: object) -> tuple[Path, str]:
    item = record(value)
    name, digest = item.get("path"), item.get("sha256")
    if set(item) != {"path", "sha256"} or not isinstance(name, str) or not isinstance(digest, str):
        raise ReplayError("Expected an explicit JSON artifact path and SHA256")
    return _local(Path(name)), digest


def _cuts(document: dict[str, object]) -> tuple[CutSpan, ...]:
    rows = document.get("cuts")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CUTS:
        raise ReplayError("Expected bounded candidate cut rows")
    result: list[CutSpan] = []
    for value in rows:
        row = record(value)
        start, end, offset = (
            row.get(key) for key in ("source_start_frame", "source_end_frame", "output_start_frame")
        )
        if type(start) is not int or type(end) is not int or type(offset) is not int:
            raise ReplayError("Cut frame coordinates must be integral")
        result.append(CutSpan(start, end, offset))
    return tuple(result)


def run(config: Path, output: Path) -> SupportIntersection:
    """Publish a separate candidate revision bound to the original cuts and labels."""
    config, output = _local(config), _local(output, output=True)
    document = _read(config)
    refs = record(document.get("artifacts"))
    if document.get("version") != 1 or set(refs) != {"cuts", "labels", "audioClock"}:
        raise ReplayError("Expected cuts, source labels and decoded audio-clock bindings")
    bindings = {name: _binding(value) for name, value in refs.items()}
    config_digest = file_digest(config)
    source = Path(__file__).resolve()
    parents = {str(path): digest for path, digest in bindings.values()}
    parents[str(config)] = config_digest
    parents[str(source)] = file_digest(source)
    for name in ("audio_clock.py", "continuous_quiet_plan.py"):
        dependency = source.with_name(name)
        parents[str(dependency)] = file_digest(dependency)
    snapshot = InputHashSnapshot.capture((Path(name), digest) for name, digest in parents.items())
    cuts = _read(bindings["cuts"][0])
    labels = _read(bindings["labels"][0])
    fps, source_frames = cuts.get("fps"), cuts.get("sourceFrames")
    if (
        cuts.get("version") != 1
        or cuts.get("clock") != "source-presentation"
        or type(fps) is not int
        or type(source_frames) is not int
        or source_frames <= 0
    ):
        raise ReplayError("Expected a source-presentation candidate cut plan")
    cut_parents = record(cuts.get("parentSHA256"))
    label_parents = record(labels.get("parentSHA256"))
    clock_path, clock_hash = bindings["audioClock"]
    label_path, label_hash = bindings["labels"]
    if (
        cut_parents.get(str(label_path)) != label_hash
        or cut_parents.get(str(clock_path)) != clock_hash
        or label_parents.get(str(clock_path)) != clock_hash
    ):
        raise ReplayError("Cuts and recognition must bind the identical decoded audio clock")
    original = _cuts(cuts)
    if original[-1].source_end_frame > source_frames:
        raise ReplayError("Candidate cut exceeds its source frame extent")
    clock = AudioFrameClock.from_probe(_read(clock_path))
    result = intersect(original, _labels(labels), clock, fps=fps)
    snapshot.finish()
    revised = dict(cuts)
    revised.update(
        {
            "cuts": [asdict(cut) for cut in result.cuts],
            "parentSHA256": {**cut_parents, **parents},
            "audioSupport": support_record(result),
            "nonSpeechRemovalVerified": False,
            "humanReviewed": False,
            "deliveryComplete": False,
        }
    )
    with output.open("x", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(revised, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    run(args.config, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
