"""One recording's caption density and audio analysis, from the artifacts its steps wrote.

The cleanup chunks record, frame by frame, the caption regions the OCR found and masked; ASR,
separation and the onsets record what the audio holds. This step gathers those numbers into
``analysis.json`` beside ``pipeline.json`` so the density the recognition used and the audio it
was measured against are kept for every recording, not only in transient chunks.

Nothing is re-decoded here: a missing artifact is listed in ``missing`` rather than guessed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

VERSION = 1
KIND = "media-analysis"


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _read(path: Path) -> object | None:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        value: object = json.loads(text)
    except ValueError:
        return None
    return value


def _record(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _entries(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def masks(admission: object) -> list[dict[str, object]]:
    """The per-frame caption regions an admission recorded (the OCR density source)."""
    return [entry for entry in _entries(_record(admission).get("masks")) if isinstance(entry, dict)]


def span(entry: dict[str, object]) -> float:
    start, end = _number(entry.get("startSeconds")), _number(entry.get("endSeconds"))
    if start is None or end is None or end <= start:
        return 0.0
    return end - start


def region(entry: dict[str, object]) -> tuple[int, int, int, int] | None:
    box = _record(entry.get("region"))
    found: list[int] = []
    for key in ("x", "y", "width", "height"):
        value = box.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        found.append(value)
    return (found[0], found[1], found[2], found[3])


def envelope(regions: Iterable[tuple[int, int, int, int]]) -> list[int] | None:
    """The rectangle every masked region fits in ``[x, y, width, height]``, if any."""
    found = list(regions)
    if not found:
        return None
    left = min(x for x, _, _, _ in found)
    top = min(y for _, y, _, _ in found)
    right = max(x + width for x, _, width, _ in found)
    bottom = max(y + height for _, y, _, height in found)
    return [left, top, right - left, bottom - top]


def caption_density(chunks: Sequence[Path]) -> dict[str, object]:
    """How much of every frame carried a recognised caption region, and where it sat."""
    frames = masked_frames = 0
    masked_seconds = 0.0
    regions: list[tuple[int, int, int, int]] = []
    counted = 0
    for chunk in chunks:
        for attempt in sorted(chunk.iterdir()):
            admission = _read(attempt / "admission.json")
            found = masks(admission)
            if not found:
                continue
            counted += 1
            frames += len(found)
            masked_frames += sum(1 for entry in found if region(entry) is not None)
            masked_seconds += sum(span(entry) for entry in found)
            regions.extend(item for item in (region(entry) for entry in found) if item is not None)
    box = envelope(regions)
    minutes = masked_seconds / 60 if masked_seconds else 0.0
    return {
        "chunks": counted,
        "frames": frames,
        "maskedFrames": masked_frames,
        "maskedShare": round(masked_frames / frames, 4) if frames else None,
        "maskedSeconds": round(masked_seconds, 2),
        "band": box,
        "bandAreaShare": round(box[2] * box[3] / (720 * 1280), 4) if box else None,
        "regionsPerMinute": round(masked_frames / minutes, 1) if minutes else None,
    }


def caption_survey(work: Path) -> dict[str, object] | None:
    """What the cleanup survey found about the source's own captions (``caption-absence-v1``)."""
    summary = _record(_read(work / "caption-absence-v1" / "summary.json"))
    if not summary:
        return None
    return {
        "reason": summary.get("reason"),
        "surveyedFrames": summary.get("totalFrames"),
    }


def audio_analysis(work: Path) -> dict[str, object]:
    """The audio numbers the steps measured: onsets, words, separation, silence."""
    prepared = work / "asr-v1" / "prepared"
    labels = _record(_read(prepared / "labels.json"))
    if not labels:
        labels = _record(_read(prepared / "labels-dtw-v1.json"))
    words = [entry for entry in _entries(labels.get("labels")) if isinstance(entry, dict)]
    spoken = sum(
        max(0.0, (end - start))
        for start, end in (
            (_number(entry.get("start")), _number(entry.get("end"))) for entry in words
        )
        if start is not None and end is not None
    )
    onsets = onset_counts(work)
    return {
        "onsets": onsets,
        "words": len(words) or None,
        "spokenSeconds": round(spoken, 2) if words else None,
        "wordsPerMinute": round(len(words) / (spoken / 60), 1) if spoken else None,
        "separated": (work / "separation-v1").is_dir(),
        "labelled": bool(words) or None,
    }


def onset_counts(work: Path) -> dict[str, object] | None:
    """The onset file's counts (windows, characters, unaligned windows), whichever exists."""
    for name in ("speech-onsets-voice-v1.json", "speech-onsets-v1.json"):
        counts = _record(_record(_read(work / name)).get("counts"))
        if counts:
            return counts
    return None


def missing(work: Path, chunks: Sequence[Path]) -> list[str]:
    wanted = {
        "cleanup chunks": bool(chunks),
        "caption survey": (work / "caption-absence-v1" / "summary.json").is_file(),
        "onsets": bool(onset_counts(work)),
        "asr labels": (work / "asr-v1" / "prepared" / "labels.json").is_file()
        or (work / "asr-v1" / "prepared" / "labels-dtw-v1.json").is_file(),
        "separation": (work / "separation-v1").is_dir(),
    }
    return [name for name, present in wanted.items() if not present]


def build(recording: str, work: Path, clean_work: Path) -> dict[str, object]:
    """The analysis of one recording; ``clean_work`` holds its cleanup chunk state."""
    state = clean_work / "state"
    chunks = sorted(p for p in state.glob("chunk-*") if p.is_dir()) if state.is_dir() else []
    caption = caption_density(chunks)
    survey = caption_survey(work)
    caption["survey"] = survey
    # No caption band found means cleanup had nothing to mask: the absent chunk state is the
    # expected outcome, not a gap.
    no_band = survey is not None and survey.get("reason") == "no-repeatable-caption-band-observed"
    absent = missing(work, chunks)
    return {
        "version": VERSION,
        "kind": KIND,
        "recording": recording,
        "caption": caption,
        "audio": audio_analysis(work),
        "missing": [name for name in absent if not (no_band and name == "cleanup chunks")],
    }


def written(recording: str, work: Path, clean_work: Path) -> tuple[Path, dict[str, object]]:
    """Write ``work/analysis.json`` (atomically); return it with the payload it holds."""
    target = work / "analysis.json"
    staged = work / ".analysis.json.partial"
    payload = build(recording, work, clean_work)
    staged.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    staged.replace(target)
    return target, payload


def write(recording: str, work: Path, clean_work: Path) -> Path:
    """Write ``work/analysis.json`` (atomically) and return it."""
    return written(recording, work, clean_work)[0]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording")
    parser.add_argument("work", type=Path, help="the recording's work directory")
    parser.add_argument("clean_work", type=Path, help="its cleanup work directory")
    args = parser.parse_args(argv)
    print(json.dumps({"analysis": str(write(args.recording, args.work, args.clean_work))}))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
