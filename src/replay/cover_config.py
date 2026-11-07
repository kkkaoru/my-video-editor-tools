"""Validated per-song settings of a cover video: every song-specific value lives in this JSON."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from replay.core import ReplayError
from replay.recordings import is_record

TOP_KEYS = frozenset(
    {"paths", "lyrics", "duration", "align", "section", "mix", "dereverb", "captions", "video"}
)
PATH_KEYS = frozenset(
    {
        "source_video",
        "acapella_stem",
        "guide_stem",
        "mixture_stem",
        "backing_stem",
        "render_dir",
        "output_video",
    }
)
ALIGN_KEYS = frozenset(
    {
        "coarse_guide_start",
        "coarse_guide_seconds",
        "guide_start",
        "guide_seconds",
        "song_offset_hint",
        "fit_start",
        "fit_stop",
        "timing_start",
        "syllable_spans",
        "rhythm_spans",
        "hold_spans",
        "anchors",
        "contour_spans",
    }
)
SECTION_KEYS = frozenset({"slope", "intercept", "pre_roll", "length"})
MIX_KEYS = frozenset(
    {
        "lead_db",
        "backing_db",
        "master_db",
        "fade_in",
        "fade_out_start",
        "fade_out",
        "lifts",
    }
)
DEREVERB_KEYS = frozenset({"taps", "window", "hop", "delay"})
CAPTION_KEYS = frozenset({"binary", "work_dir", "data_dir"})
VIDEO_KEYS = frozenset({"font", "foreground_y", "caption_center_y", "fps"})


@dataclass(frozen=True, kw_only=True)
class CoverPaths:
    source_video: Path
    acapella_stem: Path
    guide_stem: Path
    mixture_stem: Path
    backing_stem: Path
    render_dir: Path
    output_video: Path


@dataclass(frozen=True, kw_only=True)
class AlignSettings:
    coarse_guide_start: float
    coarse_guide_seconds: float
    guide_start: float
    guide_seconds: float
    song_offset_hint: float
    fit_start: float
    fit_stop: float
    timing_start: float
    syllable_spans: tuple[tuple[float, float], ...]
    rhythm_spans: tuple[tuple[float, float], ...]
    hold_spans: tuple[tuple[float, float], ...]
    anchors: tuple[tuple[float, float], ...]
    contour_spans: tuple[tuple[float, float], ...]


@dataclass(frozen=True, kw_only=True)
class SectionTiming:
    slope: float
    intercept: float
    pre_roll: float
    length: float


@dataclass(frozen=True, kw_only=True)
class MixLevels:
    lead_db: float
    backing_db: float
    master_db: float
    fade_in: float
    fade_out_start: float
    fade_out: float
    lifts: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, kw_only=True)
class DereverbSettings:
    taps: int
    window: int
    hop: int
    delay: int


@dataclass(frozen=True, kw_only=True)
class CaptionApp:
    binary: Path
    work_dir: Path
    data_dir: Path


@dataclass(frozen=True, kw_only=True)
class VideoLayout:
    font: Path
    foreground_y: int
    caption_center_y: int
    fps: int


@dataclass(frozen=True, kw_only=True)
class CoverConfig:
    paths: CoverPaths
    lyrics: tuple[str, ...]
    duration: float
    align: AlignSettings
    section: SectionTiming
    mix: MixLevels
    dereverb: DereverbSettings
    captions: CaptionApp
    video: VideoLayout


def _section(data: dict[str, object], name: str, *, keys: frozenset[str]) -> dict[str, object]:
    """The named object, holding exactly the expected keys."""
    value = data.get(name)
    if not is_record(value) or set(value) != keys:
        raise ReplayError(f"Cover config {name} must have exactly: {sorted(keys)}")
    return value


def _number(data: dict[str, object], key: str) -> float:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ReplayError(f"Cover config {key} must be a number")
    return float(value)


def _positive(data: dict[str, object], key: str) -> float:
    value = _number(data, key)
    if value <= 0:
        raise ReplayError(f"Cover config {key} must be positive")
    return value


def _count(data: dict[str, object], key: str) -> int:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ReplayError(f"Cover config {key} must be a positive integer")
    return value


def _path(data: dict[str, object], key: str, *, root: Path) -> Path:
    """A non-empty path; relative ones are anchored at the config file's folder."""
    value = data[key]
    if not isinstance(value, str) or not value:
        raise ReplayError(f"Cover config {key} must be a non-empty path")
    return root / value


def _pairs(data: dict[str, object], key: str) -> tuple[tuple[float, float], ...]:
    """Pairs of seconds the editor marked in the config."""
    value = data[key]
    if not isinstance(value, list):
        raise ReplayError(f"Cover config {key} must be a list")
    pairs = []
    for pair in value:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ReplayError(f"Cover config {key} must hold [start, stop] pairs")
        pairs.append((_number({"start": pair[0]}, "start"), _number({"stop": pair[1]}, "stop")))
    return tuple(pairs)


def _spans(data: dict[str, object], key: str) -> tuple[tuple[float, float], ...]:
    spans = _pairs(data, key)
    if not all(0 <= start < stop for start, stop in spans):
        raise ReplayError(f"Cover config {key} must run forward from zero")
    return spans


def _lyrics(data: dict[str, object]) -> tuple[str, ...]:
    value = data["lyrics"]
    if not isinstance(value, list) or not value:
        raise ReplayError("Cover config lyrics must be a non-empty list")
    lines = tuple(line for line in value if isinstance(line, str) and line.strip())
    if len(lines) != len(value):
        raise ReplayError("Cover config lyrics must hold non-empty strings")
    return lines


def _dereverb(data: dict[str, object]) -> DereverbSettings:
    section = _section(data, "dereverb", keys=DEREVERB_KEYS)
    settings = DereverbSettings(
        taps=_count(section, "taps"),
        window=_count(section, "window"),
        hop=_count(section, "hop"),
        delay=_count(section, "delay"),
    )
    if settings.hop >= settings.window:
        raise ReplayError("Cover config hop must be smaller than window")
    return settings


def parse_cover_config(data: object, *, root: Path) -> CoverConfig:
    """Validate the decoded JSON; relative paths resolve against ``root``."""
    if not is_record(data) or set(data) != TOP_KEYS:
        raise ReplayError(f"Cover config must have exactly: {sorted(TOP_KEYS)}")
    paths = _section(data, "paths", keys=PATH_KEYS)
    align = _section(data, "align", keys=ALIGN_KEYS)
    section = _section(data, "section", keys=SECTION_KEYS)
    mix = _section(data, "mix", keys=MIX_KEYS)
    captions = _section(data, "captions", keys=CAPTION_KEYS)
    video = _section(data, "video", keys=VIDEO_KEYS)
    return CoverConfig(
        paths=CoverPaths(**{key: _path(paths, key, root=root) for key in PATH_KEYS}),
        lyrics=_lyrics(data),
        duration=_positive(data, "duration"),
        align=AlignSettings(
            coarse_guide_start=_number(align, "coarse_guide_start"),
            coarse_guide_seconds=_positive(align, "coarse_guide_seconds"),
            guide_start=_number(align, "guide_start"),
            guide_seconds=_positive(align, "guide_seconds"),
            song_offset_hint=_number(align, "song_offset_hint"),
            fit_start=_number(align, "fit_start"),
            fit_stop=_positive(align, "fit_stop"),
            timing_start=_number(align, "timing_start"),
            syllable_spans=_spans(align, "syllable_spans"),
            rhythm_spans=_spans(align, "rhythm_spans"),
            hold_spans=_spans(align, "hold_spans"),
            anchors=_pairs(align, "anchors"),
            contour_spans=_spans(align, "contour_spans"),
        ),
        section=SectionTiming(
            slope=_positive(section, "slope"),
            intercept=_number(section, "intercept"),
            pre_roll=_positive(section, "pre_roll"),
            length=_positive(section, "length"),
        ),
        mix=MixLevels(
            lead_db=_number(mix, "lead_db"),
            backing_db=_number(mix, "backing_db"),
            master_db=_number(mix, "master_db"),
            fade_in=_positive(mix, "fade_in"),
            fade_out_start=_positive(mix, "fade_out_start"),
            fade_out=_positive(mix, "fade_out"),
            lifts=_spans(mix, "lifts"),
        ),
        dereverb=_dereverb(data),
        captions=CaptionApp(
            binary=_path(captions, "binary", root=root),
            work_dir=_path(captions, "work_dir", root=root),
            data_dir=_path(captions, "data_dir", root=root),
        ),
        video=VideoLayout(
            font=_path(video, "font", root=root),
            foreground_y=_count(video, "foreground_y"),
            caption_center_y=_count(video, "caption_center_y"),
            fps=_count(video, "fps"),
        ),
    )


def load_cover_config(path: Path) -> CoverConfig:
    """Read and validate one song's config file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReplayError(f"Cannot read cover config: {path}") from error
    return parse_cover_config(data, root=path.resolve().parent)
