"""Pass or fail for a finished mix, one rule for each fault a listener has reported.

The limits were set on one song, between the versions a listener rejected and the one approved.
A pass means no such fault was measured, not that the mix sounds good.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, Floats, read_mono, run_tool
from replay.cover_captions import HOP, energy, fitted_lines, layout_file
from replay.cover_config import CoverConfig
from replay.cover_pitch import RATE, to_midi, yin
from replay.cover_tune import MAX_SHIFT, sounding
from replay.cover_verify import read_plan
from replay.cover_video import lead_cues, read_cues
from replay.recordings import is_record

Span = tuple[float, float]
Bands = tuple[Span, ...]

FRAMES_PER_SECOND = SAMPLE_RATE / HOP
MILLISECONDS_PER_FRAME = 1000 / FRAMES_PER_SECOND
VOICE_BAND_HZ = (300.0, 5000.0)
NOTE_WINDOW_SECONDS = 0.05
NOTE_HOP_SECONDS = 0.025
NOTE_MIN_FRAMES = 8
TAIL_SHARE = 0.4
TAIL_MIN_SECONDS = 0.06
LINE_REACH_SECONDS = 0.1
OPENING_FRAMES = 25
EDGE_REACH_FRAMES = 12
RANGE_PERCENTILES = (95, 10)
REFERENCE_BAND_HZ = (300.0, 800.0)
TOP_BANDS_HZ: Bands = ((5500.0, 8000.0), (8000.0, 12000.0), (12000.0, 16000.0))
BACKING_TOP_HZ = (8000.0, 16000.0)
TILT_LOW_BAND_HZ = (1500.0, 2100.0)
TILT_HIGH_BAND_HZ = (2100.0, 3600.0)
SQUEEZE_PERCENTILE = 1
CAPTION_REACH_SECONDS = 0.3
LAG_REACH_FRAMES = 30
LAG_MS_PER_FRAME = 10.0
LAG_ERROR_DECIMALS = 6

# A sound under this margin over the backing's voice band was heard as buried.
MIN_BODY_MARGIN_DB = 11.0
MIN_TAIL_MARGIN_DB = 7.0
MAX_LINE_SPREAD_DB = 1.5
MIN_OPENING_DB = -1.5
# The limiter stops at 0.84, so more than this means it is gone or something follows it.
MAX_PEAK = 0.85
MAX_RANGE_LOSS_DB = 4.0
MAX_TOP_LIFT_DB = 3.0
MAX_BACKING_TOP_LOSS_DB = 1.0
# A rise over this between neighbouring bands, against the raw voice, was heard as processed.
MAX_TILT_DB = 3.5
# The tuner stretches or squeezes a sounding frame 20% at most, so this rate is its own edge.
MIN_SOUNDING_RATE = 0.79
MAX_EDGE_ERROR_MS = 60.0
MAX_SHIFT_LAG_MS = 20.0
MIN_CAPTION_LEAD_MS = 40.0
MAX_CAPTION_LEAD_MS = 200.0
MAX_CAPTION_OVERLAP_SECONDS = 0.0


@dataclass(frozen=True)
class Stems:
    """Everything one mix is judged on, all but ``dry`` on the clock of the finished video."""

    voice: Floats
    backing: Floats
    backing_source: Floats
    lead: Floats
    guide: Floats
    dry: Floats
    shift: Floats
    curve: Floats
    times: Floats
    peak: float
    lines: list[Span]
    cue_spans: list[Span]
    fps: int


@dataclass(frozen=True)
class Result:
    """One rule's measure, its limit and the time of the worst place, when it has one."""

    rule: str
    value: float
    limit: float
    passed: bool
    at: float | None = None


@dataclass(frozen=True, kw_only=True)
class Note:
    """One long sound of the lead and the voice's margin over the backing on it."""

    start: float
    stop: float
    tail_start: float
    body: float
    tail: float


@dataclass(frozen=True, kw_only=True)
class Opening:
    """How the first sound of a lyric line stands against the rest of the line."""

    level: float
    line_start: float
    sound_start: float


def sound_runs(levels: Floats) -> list[tuple[int, int]]:
    """Start and stop frames of each sound, also when the signal is already sounding at frame 0."""
    edges = np.flatnonzero(np.diff(np.r_[0, sounding(levels).astype(int), 0]))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def _windowed_band_db(samples: Floats, *, start: float, stop: float) -> float:
    """Mean level of the voice band over short windows, so a gap between peaks counts."""
    size = int(NOTE_WINDOW_SECONDS * SAMPLE_RATE)
    hops = np.arange(start, stop - NOTE_WINDOW_SECONDS + 1e-6, NOTE_HOP_SECONDS)
    frames = np.stack([samples[int(t * SAMPLE_RATE) :][:size] for t in hops])
    bins = np.fft.rfftfreq(size, 1 / SAMPLE_RATE)
    inside = (bins >= VOICE_BAND_HZ[0]) & (bins <= VOICE_BAND_HZ[1])
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(size), axis=1))[:, inside]
    return float(np.mean(10 * np.log10((spectrum**2).sum(axis=1) / size**2 + 1e-12)))


def note_margins(voice: Floats, backing: Floats, *, lead: Floats) -> list[Note]:
    """Whole-note margin and tail margin of the voice over the backing, per long sound."""
    count = min(len(voice), len(backing), len(lead))
    margins = []
    for a, b in sound_runs(energy(lead[:count])):
        if b - a < NOTE_MIN_FRAMES:
            continue
        start, stop = a / FRAMES_PER_SECOND, b / FRAMES_PER_SECOND
        tail = stop - max(TAIL_SHARE * (stop - start), TAIL_MIN_SECONDS)
        margins.append(
            Note(
                start=start,
                stop=stop,
                tail_start=tail,
                body=_windowed_band_db(voice, start=start, stop=stop)
                - _windowed_band_db(backing, start=start, stop=stop),
                tail=_windowed_band_db(voice, start=tail, stop=stop)
                - _windowed_band_db(backing, start=tail, stop=stop),
            )
        )
    if not margins:
        raise ReplayError("The lead has no sound long enough to judge")
    return margins


def buried_rules(voice: Floats, backing: Floats, *, lead: Floats) -> tuple[Result, Result]:
    """Whether any long sound, or the end of one, sits too close to the backing."""
    margins = note_margins(voice, backing, lead=lead)
    body = min(margins, key=lambda note: note.body)
    tail = min(margins, key=lambda note: note.tail)
    return (
        Result(
            "buried_note",
            body.body,
            MIN_BODY_MARGIN_DB,
            body.body >= MIN_BODY_MARGIN_DB,
            body.start,
        ),
        Result(
            "buried_end", tail.tail, MIN_TAIL_MARGIN_DB, tail.tail >= MIN_TAIL_MARGIN_DB, tail.start
        ),
    )


def line_spread_rule(voice: Floats, *, lines: list[Span]) -> Result:
    """Whether the song swings up and down from line to line."""
    pieces = [voice[int(a * SAMPLE_RATE) : int(b * SAMPLE_RATE)] for a, b in lines]
    levels = [10 * math.log10(float(np.mean(piece**2)) + 1e-12) for piece in pieces]
    spread = max(levels) - min(levels)
    return Result("line_spread", spread, MAX_LINE_SPREAD_DB, spread <= MAX_LINE_SPREAD_DB)


def _band_pass(samples: Floats, band: Span) -> Floats:
    """The samples with everything outside the band removed."""
    spectrum = np.fft.rfft(samples)
    bins = np.fft.rfftfreq(len(samples), 1 / SAMPLE_RATE)
    spectrum[(bins < band[0]) | (bins > band[1])] = 0
    return np.fft.irfft(spectrum, len(samples))


def _line_runs(runs: list[tuple[int, int]], line: Span) -> list[tuple[int, int]]:
    """The sounds starting inside a lyric line."""
    low = line[0] - LINE_REACH_SECONDS
    return [run for run in runs if low <= run[0] / FRAMES_PER_SECOND <= line[1]]


def line_openings(voice: Floats, *, lines: list[Span]) -> list[Opening]:
    """The opening of each lyric line that holds any sound."""
    runs = sound_runs(energy(voice))
    band = energy(_band_pass(voice, VOICE_BAND_HZ))
    openings = []
    for line in lines:
        inside = _line_runs(runs, line)
        if inside:
            typical = np.median(np.concatenate([band[a:b] for a, b in inside]))
            first = inside[0][0]
            openings.append(
                Opening(
                    level=float(np.median(band[first : first + OPENING_FRAMES]) - typical),
                    line_start=line[0],
                    sound_start=first / FRAMES_PER_SECOND,
                )
            )
    if not openings:
        raise ReplayError("No lyric line holds any sound")
    return openings


def opening_rule(voice: Floats, *, lines: list[Span]) -> Result:
    """Whether a line starts softer than the rest of it, which reads as a weak entry."""
    worst = min(line_openings(voice, lines=lines), key=lambda item: item.level)
    return Result(
        "weak_opening", worst.level, MIN_OPENING_DB, worst.level >= MIN_OPENING_DB, worst.line_start
    )


def peak_rule(peak: float) -> Result:
    """Whether the limiter still holds the mix."""
    return Result("peak", peak, MAX_PEAK, peak <= MAX_PEAK)


def _sounding_range(levels: Floats) -> float:
    """Level range of the sounding frames, which pauses cannot widen."""
    high, low = np.percentile(levels[sounding(levels)], RANGE_PERCENTILES)
    return float(high - low)


def dynamics_rule(voice: Floats, *, dry: Floats) -> Result:
    """Whether the voice lost its range to processing."""
    loss = _sounding_range(energy(dry)) - _sounding_range(energy(voice))
    return Result("lost_dynamics", loss, MAX_RANGE_LOSS_DB, loss <= MAX_RANGE_LOSS_DB)


def _bands_db(samples: Floats, bands: Bands) -> Floats:
    """Total level of each band over the whole signal."""
    power = np.abs(np.fft.rfft(samples)) ** 2
    bins = np.fft.rfftfreq(len(samples), 1 / SAMPLE_RATE)
    return np.array([10 * np.log10(power[(bins >= a) & (bins < b)].sum() + 1e-9) for a, b in bands])


def top_lift_rule(voice: Floats, *, dry: Floats) -> Result:
    """Whether the top of the voice rose against its mids, which sounds tinny and harsh."""
    bands = (REFERENCE_BAND_HZ, *TOP_BANDS_HZ)
    change = _bands_db(voice, bands) - _bands_db(dry[: len(voice)], bands)
    lift = float((change[1:] - change[0]).max())
    return Result("top_lift", lift, MAX_TOP_LIFT_DB, lift <= MAX_TOP_LIFT_DB)


def backing_top_rule(backing: Floats, *, source: Floats) -> Result:
    """Whether the mix lost the backing's top against its mids: the harp and the high notes."""
    bands = (REFERENCE_BAND_HZ, BACKING_TOP_HZ)
    count = min(len(backing), len(source))
    change = _bands_db(backing[:count], bands) - _bands_db(source[:count], bands)
    loss = float(change[0] - change[1])
    return Result(
        "backing_top_loss", loss, MAX_BACKING_TOP_LOSS_DB, loss <= MAX_BACKING_TOP_LOSS_DB
    )


def tilt_rule(lead: Floats, *, dry: Floats, times: Floats, lines: list[Span]) -> Result:
    """Whether a line's voice changed shape around 2 kHz, the mark of audible processing."""
    bands = (TILT_LOW_BAND_HZ, TILT_HIGH_BAND_HZ)
    tilts = []
    for start, stop in lines:
        low, high = np.searchsorted(times, (start, stop)) * HOP
        piece = lead[int(start * SAMPLE_RATE) : int(stop * SAMPLE_RATE)]
        change = _bands_db(piece, bands) - _bands_db(dry[low:high], bands)
        tilts.append((float(change[1] - change[0]), start))
    value, at = max(tilts)
    return Result("processed_tilt", value, MAX_TILT_DB, value <= MAX_TILT_DB, at)


def squeeze_rule(*, dry: Floats, times: Floats) -> Result:
    """Whether timing squeezed sustained sound, which clips the vowels short."""
    active = sounding(energy(dry))
    rates = np.diff(times) * FRAMES_PER_SECOND
    count = min(len(active), len(rates))
    rate = float(np.percentile(rates[:count][active[:count]], SQUEEZE_PERCENTILE))
    return Result("squeezed_sound", rate, MIN_SOUNDING_RATE, rate >= MIN_SOUNDING_RATE)


def measured_shift(tuned: Path, *, dry: Path) -> Floats:
    """Semitones the tuner really moved each frame, without a detector's octave slips."""
    before = to_midi(yin(read_mono(dry, RATE)))
    after = to_midi(yin(read_mono(tuned, RATE)))
    count = min(len(before), len(after))
    shift = after[:count] - before[:count]
    shift[np.abs(shift) > 2 * MAX_SHIFT] = np.nan
    return shift


def _lag_error(lag: int, *, measured: Floats, curve: Floats) -> tuple[float, int]:
    """Mismatch at one lag, so that a tie goes to the smallest lag."""
    count = min(len(measured), len(curve)) - abs(lag)
    moved = measured[max(lag, 0) :][:count]
    meant = curve[max(-lag, 0) :][:count]
    return round(float(np.nanmean((moved - meant) ** 2)), LAG_ERROR_DECIMALS), abs(lag)


def shift_lag_rule(shift: Floats, *, curve: Floats) -> Result:
    """Whether each pitch shift lands on the note it was meant for, or on its neighbour's tail."""
    lag = min(
        range(-LAG_REACH_FRAMES, LAG_REACH_FRAMES + 1),
        key=lambda item: _lag_error(item, measured=shift, curve=curve),
    )
    worst = abs(lag) * LAG_MS_PER_FRAME
    return Result("shift_lag", worst, MAX_SHIFT_LAG_MS, worst <= MAX_SHIFT_LAG_MS)


def _nearest_errors(voice: list[int], guide: list[int]) -> list[float]:
    """Absolute distance in milliseconds from each voice edge to the guide's nearest, if close."""
    if not voice or not guide:
        return []
    gaps = np.abs(np.array(voice)[:, None] - np.array(guide)).min(axis=1)
    return [float(gap * MILLISECONDS_PER_FRAME) for gap in gaps if gap <= EDGE_REACH_FRAMES]


def line_timing_errors(
    lead: Floats, *, guide: Floats, lines: list[Span]
) -> list[tuple[float, Span]]:
    """Typical distance from the song's edges and the line, for each line's starts and stops."""
    runs = sound_runs(energy(lead))
    reference = sound_runs(energy(guide))
    errors = []
    for line in lines:
        inside = _line_runs(runs, line)
        for edge in (0, 1):
            found = _nearest_errors([run[edge] for run in inside], [run[edge] for run in reference])
            if found:
                errors.append((float(np.median(found)), line))
    if not errors:
        raise ReplayError("No lyric line has a sound near the guide")
    return errors


def timing_rule(lead: Floats, *, guide: Floats, lines: list[Span]) -> Result:
    """Whether a line's sounds typically start or stop away from the song's."""
    value, line = max(line_timing_errors(lead, guide=guide, lines=lines))
    return Result("timing", value, MAX_EDGE_ERROR_MS, value <= MAX_EDGE_ERROR_MS, line[0])


def caption_lead_rules(
    lead: Floats, *, lines: list[Span], cue_spans: list[Span], fps: int
) -> tuple[Result, Result, Result]:
    """How far each screen, on its video frame, comes before its voice, and that none overlap."""
    starts = np.array([run[0] for run in sound_runs(energy(lead))]) / FRAMES_PER_SECOND
    leads = []
    for line, cue in zip(lines, cue_spans, strict=True):
        voice = starts[np.abs(starts - line[0]).argmin()]
        if abs(voice - line[0]) <= CAPTION_REACH_SECONDS:
            leads.append((float(voice - math.ceil(cue[0] * fps) / fps) * 1000, line[0]))
    if not leads:
        raise ReplayError("No lyric line starts near a sound")
    early, late = max(leads), min(leads)
    overlap = max(
        (a[1] - b[0] for a, b in zip(cue_spans, cue_spans[1:], strict=False)),
        default=0.0,
    )
    return (
        Result(
            "caption_late", late[0], MIN_CAPTION_LEAD_MS, late[0] >= MIN_CAPTION_LEAD_MS, late[1]
        ),
        Result(
            "caption_early",
            early[0],
            MAX_CAPTION_LEAD_MS,
            early[0] <= MAX_CAPTION_LEAD_MS,
            early[1],
        ),
        Result(
            "caption_overlap",
            overlap,
            MAX_CAPTION_OVERLAP_SECONDS,
            overlap <= MAX_CAPTION_OVERLAP_SECONDS,
        ),
    )


def evaluate(stems: Stems) -> list[Result]:
    """Every rule, on one mix."""
    return [
        *buried_rules(stems.voice, stems.backing, lead=stems.lead),
        line_spread_rule(stems.voice, lines=stems.lines),
        opening_rule(stems.voice, lines=stems.lines),
        peak_rule(stems.peak),
        dynamics_rule(stems.voice, dry=stems.dry),
        top_lift_rule(stems.voice, dry=stems.dry),
        backing_top_rule(stems.backing, source=stems.backing_source),
        tilt_rule(stems.lead, dry=stems.dry, times=stems.times, lines=stems.lines),
        squeeze_rule(dry=stems.dry, times=stems.times),
        shift_lag_rule(stems.shift, curve=stems.curve),
        timing_rule(stems.lead, guide=stems.guide, lines=stems.lines),
        *caption_lead_rules(
            stems.lead, lines=stems.lines, cue_spans=stems.cue_spans, fps=stems.fps
        ),
    ]


def read_peak(path: Path) -> float:
    """Largest sample of any channel, since folding to mono would hide a one-sided peak."""
    pcm = run_tool(("ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-"))
    return float(np.abs(np.frombuffer(pcm, dtype="<f4")).max())


def read_curve(path: Path) -> Floats:
    """The semitone shift the tuner meant for each frame."""
    plan = json.loads(path.read_text(encoding="utf-8"))
    curve = plan.get("curve") if is_record(plan) else None
    if not isinstance(curve, list):
        raise ReplayError(f"Run the tune stage again, the plan has no curve: {path}")
    return np.array(curve, dtype=np.float64)


def load_stems(config: CoverConfig) -> Stems:
    """The finished mix's stems and the display timing the video uses."""
    render = config.paths.render_dir
    _, _, times = read_plan(render / "plan.json")
    return Stems(
        voice=read_mono(render / "mix.vox.wav"),
        backing=read_mono(render / "mix.oke.wav"),
        backing_source=read_mono(render / "oke-sec.wav"),
        lead=read_mono(render / "lead.wav"),
        guide=read_mono(render / "guide-sec.wav"),
        dry=read_mono(render / "aca-dry.wav"),
        shift=measured_shift(render / "lead-tuned.wav", dry=render / "aca-dry.wav"),
        curve=read_curve(render / "plan.json"),
        times=times,
        peak=read_peak(render / "mix.wav"),
        lines=fitted_lines(config),
        cue_spans=[(cue.start, cue.end) for cue in lead_cues(read_cues(layout_file(config)))],
        fps=config.video.fps,
    )


def print_results(results: list[Result]) -> None:
    """One line per rule: its verdict, measure, limit and worst place."""
    for item in results:
        place = "" if item.at is None else f" at {item.at:.2f}s"
        verdict = "ok" if item.passed else "FAIL"
        print(f"{verdict:4} {item.rule}: {item.value:.2f} (limit {item.limit:g}){place}")


def check(config: CoverConfig) -> None:
    """Print each rule's measure, and fail the stage if any rule fails."""
    results = evaluate(load_stems(config))
    print_results(results)
    failed = [item.rule for item in results if not item.passed]
    if failed:
        raise ReplayError(f"The mix failed: {', '.join(failed)}")
