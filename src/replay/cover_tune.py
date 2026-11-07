"""Per-note tuning and syllable timing of the acapella.

Targets come from the guide stem's notes (phrase drift removed) and otherwise the detected scale.
Phrases slide whole and are cut where the voice is quietest; spans named in the config also follow
the guide-clock stem syllable by syllable.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay.core import ReplayError
from replay.cover_align import Alignment, active_frames, load_alignment
from replay.cover_audio import SAMPLE_RATE, Floats, ffmpeg, read_mono, run_tool, write_mono
from replay.cover_captions import energy
from replay.cover_config import CoverConfig
from replay.cover_vocal import dereverberate, fix_vocal, reduce_room, repair_breaks

SAMPLES_PER_FRAME = 441
FRAMES_PER_SECOND = 100
STRENGTH = 0.85
MAX_SHIFT = 1.5
MAX_TIMING = 0.15
HOT_SHIFT = 0.5
HOT_MARGIN_DB = 3.0
HOT_SLIDE_FACTOR = 0.5
SLIDE_SPREAD = 0.5
NOTE_DEVIATION = 0.6
NOTE_MIN_SPAN = 8
PHRASE_GAP_FRAMES = 25
# A separated guide often drops the end of a held note, which still names the note's pitch.
GUIDE_UNVOICED_LIMIT = 0.6
DRIFT_LIMIT = 1.5
GUIDE_AGREEMENT = 0.8
SCALE_SEARCH = 3
OCTAVE = 12
MAJOR = np.array([0, 2, 4, 5, 7, 9, 11])
CURVE_SMOOTH_FRAMES = 3
CROSSFADE_SECONDS = 0.01
SPECTRUM_WINDOW = 1024
SPECTRUM_LOW = 150.0
SPECTRUM_HIGH = 6000.0
SPECTRUM_BANDS = 32
OFFSET_MEDIAN_FRAMES = 11
STRETCH_KEY_FRAMES = 5
# Seconds per frame, a local stretch of 20% at most.
MAX_STEP = 0.002
# Between sounds nothing is heard stretching, so the move belongs there, not in the vowels.
MAX_QUIET_STEP = 0.006
# A marked vowel may go past MAX_STEP: one sustained sound takes this without a sense of slowing.
HOLD_STRETCH = 1.35
OFF_MELODY_SEMITONES = 2.0
KEEP_DRY_FADE_FRAMES = 3
SPOKEN_MASK_HALF = 0.5
ONSET_SMOOTH_FRAMES = 3
ONSET_REACH_FRAMES = 4
ONSET_ABOVE_MEDIAN = 1.4
ONSET_SNAP_FRAMES = 4
# A note this long is heard as a held tone, so its wobble is heard too.
FLATTEN_MIN_FRAMES = 14
FLATTEN_SMOOTH_FRAMES = 5
PITCH_BLIP_FRAMES = 3
HELD_JOIN_FRAMES = 2
PITCHMAP_FRAME_STEP = 2
# shortcut: measured on rubberband 4.0.0 with -3 -F --pitchmap (88-92 ms early) plus 20 ms from
# pitch frames naming their window's start; if the tool changes, cover_check's shift_lag fails.
PITCHMAP_DELAY_SAMPLES = 4851
RHYTHM_EDGE_REACH_FRAMES = 12
RHYTHM_NOTE_REACH_FRAMES = 8
RHYTHM_NOTE_PITCH = 1.0
EDGE_VOICE_RANGE_DB = 30.0
EDGE_BELOW_VOICE_DB = 12.0
EDGE_SMOOTH_FRAMES = 3
EDGE_SMOOTH_NEEDED = 2
SPOKEN_REACH_FRAMES = 70
SPOKEN_RANGE_DB = 30.0
SPOKEN_HELD_SHARE = 0.35


@dataclass(kw_only=True)
class Note:
    """One held pitch: frame span, centre, guide pitch, target, applied shift, phrase drift."""

    a: int
    b: int
    c: float
    g: float | None = None
    t: int = 0
    s: float = 0.0
    off: float = 0.0


@dataclass(frozen=True, kw_only=True)
class GuideKey:
    tune: float
    root: int
    scale: tuple[int, ...]


@dataclass(frozen=True, kw_only=True)
class VoiceTiming:
    """Pieces cut in quiet places and the seconds each frame moves."""

    bounds: tuple[int, ...]
    offsets: Floats


def guide_key(guide_midi: Floats) -> GuideKey:
    """Tuning offset and major scale that best hold the guide's voiced frames."""
    voiced = guide_midi[~np.isnan(guide_midi)]
    if voiced.size == 0:
        raise ReplayError("Guide vocal has no voiced frames")
    tune = float(np.median(voiced - np.round(voiced)))
    classes = np.bincount(np.round(voiced - tune).astype(int) % OCTAVE, minlength=OCTAVE)
    root = int(np.argmax([classes[(MAJOR + r) % OCTAVE].sum() for r in range(OCTAVE)]))
    return GuideKey(tune=tune, root=root, scale=tuple(int(n) for n in (MAJOR + root) % OCTAVE))


def nearest_scale(pitch: float, scale: tuple[int, ...]) -> int:
    """The closest in-scale note number."""
    center = int(pitch)
    options = [
        n for n in range(center - SCALE_SEARCH, center + SCALE_SEARCH + 1) if n % OCTAVE in scale
    ]
    return min(options, key=lambda n: abs(n - pitch))


def bridge_pitch_blips(midi: Floats) -> Floats:
    """Fill a few frames that jump away and come straight back: a misread, not the voice."""
    bridged = midi.copy()
    index = 1
    while index < len(midi) - 1:
        before = bridged[index - 1]
        width = next(
            (
                size
                for size in range(1, PITCH_BLIP_FRAMES + 1)
                if index + size < len(midi)
                and abs(midi[index + size] - before) < NOTE_DEVIATION
                and (abs(midi[index : index + size] - before) >= NOTE_DEVIATION).all()
            ),
            0,
        )
        if width:
            after = midi[index + width]
            bridged[index : index + width] = np.linspace(before, after, width + 2)[1:-1]
        index += width + 1
    return bridged


def _note_end(midi: Floats, start: int) -> int:
    """Last frame still within the deviation of the running median."""
    end = start
    while (
        end + 1 < len(midi)
        and not np.isnan(midi[end + 1])
        and abs(midi[end + 1] - np.nanmedian(midi[start : end + 1])) < NOTE_DEVIATION
    ):
        end += 1
    return end


def find_notes(midi: Floats) -> list[Note]:
    """Held pitches of the voice."""
    notes = []
    index = 0
    while index < len(midi):
        if np.isnan(midi[index]):
            index += 1
            continue
        end = _note_end(midi, index)
        if end - index >= NOTE_MIN_SPAN:
            center = float(np.nanmedian(midi[index : end + 1]))
            notes.append(Note(a=index, b=end, c=center))
        index = end + 1
    return notes


def group_phrases(notes: list[Note]) -> list[list[Note]]:
    """Notes separated by a long enough gap start a new phrase."""
    if not notes:
        raise ReplayError("Acapella has no held notes")
    phrases = [[notes[0]]]
    for note in notes[1:]:
        if note.a - phrases[-1][-1].b >= PHRASE_GAP_FRAMES:
            phrases.append([note])
        else:
            phrases[-1].append(note)
    return phrases


def _wrapped(difference: float) -> float:
    """A pitch difference folded into one octave around zero."""
    return ((difference + 6) % OCTAVE) - 6


def _read_guide(note: Note, *, guide: Floats, frame_map: NDArray[np.int64]) -> float | None:
    pitches = guide[frame_map[note.a : note.b + 1]]
    if np.isnan(pitches).mean() > GUIDE_UNVOICED_LIMIT:
        return None
    return float(np.nanmedian(pitches))


def _target(note: Note, *, drift: float, key: GuideKey) -> int:
    estimate = note.c + drift
    if note.g is None:
        return nearest_scale(estimate - key.tune, key.scale)
    guide = note.c + _wrapped(note.g - note.c)
    if abs(estimate - guide) <= GUIDE_AGREEMENT:
        return int(np.round(guide - key.tune))
    return nearest_scale(estimate - key.tune, key.scale)


def _shift_toward(note: Note, *, tune: float) -> float:
    return float(np.clip((note.t + tune - note.c) * STRENGTH, -MAX_SHIFT, MAX_SHIFT))


def assign_targets(
    phrase: list[Note], *, guide: Floats, frame_map: NDArray[np.int64], key: GuideKey
) -> None:
    """Fill each note's guide pitch, target and shift; the phrase's own drift is removed first."""
    for note in phrase:
        note.g = _read_guide(note, guide=guide, frame_map=frame_map)
    gaps = [_wrapped(n.g - n.c) for n in phrase if n.g is not None]
    close = [gap for gap in gaps if abs(gap) < DRIFT_LIMIT]
    drift = float(np.median(close)) if close else 0.0
    for note in phrase:
        note.t = _target(note, drift=drift, key=key)
        note.s = _shift_toward(note, tune=key.tune)
        note.off = drift


def hold_note_tails(notes: list[Note], *, key: GuideKey) -> None:
    """A short step off the scale right after a held note is a noisy guide, not a new note."""
    for held, tail in zip(notes, notes[1:], strict=False):
        if (
            tail.b - tail.a < FLATTEN_MIN_FRAMES
            and tail.a - held.b <= HELD_JOIN_FRAMES
            and abs(tail.t - held.t) == 1
            and tail.t % OCTAVE not in key.scale
        ):
            tail.t = held.t
            tail.s = _shift_toward(tail, tune=key.tune)


def soften_hot_slides(notes: list[Note], *, midi: Floats, source: Floats) -> None:
    """A loud slide has no steady pitch to fix and a hard shift distorts it; held notes keep it.

    A slide running straight into the same note is that tone's start: softening it would leave a
    step inside the tone.
    """
    levels = [
        10
        * np.log10((source[n.a * SAMPLES_PER_FRAME : n.b * SAMPLES_PER_FRAME] ** 2).mean() + 1e-12)
        for n in notes
    ]
    hot = float(np.median(levels)) + HOT_MARGIN_DB
    for index, (note, level) in enumerate(zip(notes, levels, strict=True)):
        span = midi[note.a : note.b + 1]
        tone = notes[index + 1] if index + 1 < len(notes) else None
        if tone is not None and tone.t == note.t and tone.a - note.b <= HELD_JOIN_FRAMES:
            continue
        if level > hot and np.nanpercentile(span, 90) - np.nanpercentile(span, 10) >= SLIDE_SPREAD:
            softened = float(np.clip(note.s * HOT_SLIDE_FACTOR, -HOT_SHIFT, HOT_SHIFT))
            span_text = f"{note.a / FRAMES_PER_SECOND:.2f}-{note.b / FRAMES_PER_SECOND:.2f}"
            print(f"hot slide {span_text} rms {level:.1f} shift {note.s:+.2f} -> {softened:+.2f}")
            note.s = softened


def leave_spoken_notes(notes: list[Note], *, levels: Floats) -> None:
    """Few held pitches among much voice is speech: it has no melody to correct, only artifacts."""
    voiced = levels > levels.max() - SPOKEN_RANGE_DB
    held = np.zeros(len(levels), dtype=bool)
    for note in notes:
        held[note.a : note.b + 1] = True
    for note in notes:
        low, high = max(note.a - SPOKEN_REACH_FRAMES, 0), note.b + SPOKEN_REACH_FRAMES
        share = int((held & voiced)[low:high].sum()) / max(int(voiced[low:high].sum()), 1)
        if share < SPOKEN_HELD_SHARE:
            note.s = 0.0


def leave_off_melody_phrases(phrases: list[list[Note]]) -> None:
    """A phrase mostly away from the song's notes is talked: pulling it flattens the speech."""
    for phrase in phrases:
        heard = [abs(_wrapped(n.c - n.g)) for n in phrase if n.g is not None]
        if heard and float(np.median(heard)) >= OFF_MELODY_SEMITONES:
            for note in phrase:
                note.s = 0.0


def voiced_notes(notes: list[Note], *, levels: Floats) -> list[Note]:
    """Without notes read from a room tail: their shift would only slide into the next sound."""
    floor = levels.max() - SPOKEN_RANGE_DB
    return [note for note in notes if np.median(levels[note.a : note.b + 1]) > floor]


def _glide_over_guide(
    glide: Note, *, previous: Note | None, guide: Floats, frames: NDArray[np.int64], key: GuideKey
) -> bool:
    """A sung tail after a corrected note, over a guide holding one note, which names it."""
    glide.g = _read_guide(glide, guide=guide, frame_map=frames)
    if glide.g is None or previous is None or previous.s == 0:
        return False
    pitches = guide[frames[glide.a : glide.b + 1]]
    folded = np.array([_wrapped(p - glide.g) for p in pitches[~np.isnan(pitches)]])
    if (
        np.percentile(folded, 90) - np.percentile(folded, 10) > GUIDE_AGREEMENT
        or abs(_wrapped(glide.g - glide.c)) > DRIFT_LIMIT
        or glide.a - previous.b >= PHRASE_GAP_FRAMES
    ):
        return False
    glide.off = previous.off
    glide.t = _target(glide, drift=glide.off, key=key)
    return True


def _glide_into_tone(glide: Note, *, following: Note | None, tune: float) -> bool:
    """The start of a tone with no guide to read: it belongs to the tone it runs into."""
    if (
        following is None
        or following.s == 0
        or following.a - glide.b > HELD_JOIN_FRAMES
        or following.b - following.a < FLATTEN_MIN_FRAMES
        or abs(following.t + tune - glide.c) > DRIFT_LIMIT
    ):
        return False
    glide.off = following.off
    glide.t = following.t
    return True


def find_glides(
    notes: list[Note], *, midi: Floats, guide: Floats, frame_map: NDArray[np.int64], key: GuideKey
) -> list[Note]:
    """Sung frames too unsteady to be notes, where a neighbour says which note they mean.

    One shift cannot steady them. Beside a corrected note only, so speech stays untouched.
    """
    claimed = np.isnan(midi)
    for note in notes:
        claimed[note.a : note.b + 1] = True
    edges = np.flatnonzero(np.diff(np.concatenate(([True], claimed, [True])).astype(int)))
    glides = []
    for start, stop in zip(edges[::2], edges[1::2], strict=True):
        if stop - 1 - start < NOTE_MIN_SPAN:
            continue
        glide = Note(a=int(start), b=int(stop) - 1, c=float(np.median(midi[start:stop])))
        previous = next((n for n in reversed(notes) if n.b < glide.a), None)
        following = next((n for n in notes if n.a > glide.b), None)
        if _glide_over_guide(
            glide, previous=previous, guide=guide, frames=frame_map, key=key
        ) or _glide_into_tone(glide, following=following, tune=key.tune):
            glide.s = _shift_toward(glide, tune=key.tune)
            glides.append(glide)
    return glides


def keep_unshifted(tuned: Floats, *, dry: Floats, curve: Floats) -> Floats:
    """The dry voice wherever no shift applies: the pitch tool costs detail even at zero shift."""
    kernel = np.ones(KEEP_DRY_FADE_FRAMES) / KEEP_DRY_FADE_FRAMES
    edged = np.pad((curve == 0).astype(float), KEEP_DRY_FADE_FRAMES // 2, mode="edge")
    untouched = np.convolve(edged, kernel, "valid").clip(0.0, 1.0)
    weight = np.interp(np.arange(len(tuned)) / SAMPLES_PER_FRAME, np.arange(len(curve)), untouched)
    # The tool scrambles low-band phase, so the two only keep their level at equal power.
    kept: Floats = np.sqrt(weight) * dry[: len(tuned)] + np.sqrt(1 - weight) * tuned
    return kept


def _run_in_start(note: Note, *, midi: Floats, after: int) -> int:
    """Where a held note's unsteady run-in starts: frames its shift would push further away."""
    start = note.a
    while start - 1 > after and (midi[start - 1] - note.c) * note.s > 0:
        start -= 1
    return start


def _held_stop(note: Note, *, following: Note | None, midi: Floats, pitch: Floats) -> int:
    """Frame after a held note, past a misread that separates it from the same tone."""
    stop = note.b + 1
    if (
        following is not None
        and following.t == note.t
        and 0 < following.a - stop <= PITCH_BLIP_FRAMES
        and (abs(midi[stop : following.a] - pitch[stop : following.a]) > 0).all()
    ):
        return following.a
    return stop


def guide_contour(
    midi: Floats, *, guide: Floats, landing: Floats, spans: tuple[tuple[float, float], ...]
) -> Floats:
    """Shift that puts the voice on the guide's own moving pitch where it lands; NaN elsewhere."""
    contour = np.full(len(midi), np.nan)
    positions = np.round(landing).astype(int).clip(0, len(guide) - 1)
    for start, stop in spans:
        low, high = int(start * FRAMES_PER_SECOND), int(stop * FRAMES_PER_SECOND)
        contour[low:high] = np.clip(
            guide[positions[low:high]] - midi[low:high], -MAX_SHIFT, MAX_SHIFT
        )
    return contour


def shift_curve(
    notes: list[Note],
    *,
    frames: NDArray[np.int64],
    midi: Floats,
    contour: Floats | None = None,
) -> Floats:
    """Semitone shift per frame, 15 ms smoothing: linear between notes, flat on short ones.

    A held tone also has its own wobble taken out, as far as a note's shift reaches its target,
    and through a misread that split it, where the voice's real dip would otherwise stay. A frame
    the contour names takes that shift instead.
    """
    pitch = bridge_pitch_blips(midi)
    corners = sorted([(n.a, n.s) for n in notes] + [(n.b, n.s) for n in notes])
    curve = np.interp(frames, [c[0] for c in corners], [c[1] for c in corners])
    window = np.ones(FLATTEN_SMOOTH_FRAMES) / FLATTEN_SMOOTH_FRAMES
    ends = [-1, *(note.b for note in notes)]
    for note, after, following in zip(notes, ends, [*notes[1:], None], strict=False):
        if note.s != 0 and note.b - note.a >= FLATTEN_MIN_FRAMES:
            start = _run_in_start(note, midi=midi, after=after)
            stop = _held_stop(note, following=following, midi=midi, pitch=pitch)
            span = np.pad(pitch[start:stop], FLATTEN_SMOOTH_FRAMES // 2, mode="edge")
            steady = np.convolve(span, window, "valid")
            curve[start:stop] = np.clip(
                note.s + STRENGTH * (note.c - steady), -MAX_SHIFT, MAX_SHIFT
            )
    if contour is not None:
        curve = np.where(np.isnan(contour), curve, contour)
    kernel = np.ones(CURVE_SMOOTH_FRAMES) / CURVE_SMOOTH_FRAMES
    smoothed: Floats = np.convolve(curve, kernel, "same")
    return smoothed


def pitchmap_text(curve: Floats, *, frames: NDArray[np.int64]) -> str:
    """Pitch map lines placed late by what the tool applies early, or a shift hits the prior one."""
    lines = [f"0 {curve[0]:.4f}\n"]
    lines += [
        f"{int(a * SAMPLES_PER_FRAME) + PITCHMAP_DELAY_SAMPLES} {curve[a]:.4f}\n"
        for a in frames[::PITCHMAP_FRAME_STEP]
    ]
    return "".join(lines)


def phrase_moves(
    phrases: list[list[Note]],
    *,
    alignment: Alignment,
    frames: NDArray[np.int64],
    timing_start: float,
) -> list[float]:
    """Seconds each phrase moves as a whole to the steady grid."""
    path = alignment.path
    x_times = path[:, 0] / FRAMES_PER_SECOND
    song_times = path[:, 1] / FRAMES_PER_SECOND + alignment.guide_start
    residual = (song_times - alignment.intercept) / alignment.slope - x_times
    active = active_frames(alignment.activity, path) & (x_times > timing_start)
    if not active.any():
        raise ReplayError("No active voice after the timing start")
    per_frame = np.interp(frames / FRAMES_PER_SECOND, x_times[active], residual[active])
    per_frame -= np.median(per_frame)
    return [
        float(np.clip(np.median(per_frame[p[0].a : p[-1].b + 1]), -MAX_TIMING, MAX_TIMING))
        for p in phrases
    ]


def _log_bands(samples: Floats) -> Floats:
    """Log power in voice bands at the frame rate."""
    starts = range(0, max(len(samples) - SPECTRUM_WINDOW, 0), SAMPLES_PER_FRAME)
    window = np.hanning(SPECTRUM_WINDOW)
    power = np.array(
        [np.abs(np.fft.rfft(samples[i : i + SPECTRUM_WINDOW] * window)) ** 2 for i in starts]
    )
    bands = np.geomspace(SPECTRUM_LOW, SPECTRUM_HIGH, SPECTRUM_BANDS + 1)
    bins = (bands * SPECTRUM_WINDOW / SAMPLE_RATE).astype(int)
    grouped = np.array(
        [
            power[:, low : max(high, low + 1)].mean(axis=1)
            for low, high in zip(bins, bins[1:], strict=False)
        ]
    ).T
    logged: Floats = np.log(grouped + 1e-10)
    return logged


def _spectrum(samples: Floats) -> Floats:
    """Unit-length log spectra, centred per band, at the frame rate."""
    logged = _log_bands(samples)
    logged -= logged.mean(axis=0)
    unit: Floats = logged / (np.linalg.norm(logged, axis=1, keepdims=True) + 1e-9)
    return unit


def onset_frames(samples: Floats) -> NDArray[np.int64]:
    """Frames where the sound rises most sharply: syllable starts."""
    rise = np.diff(_log_bands(samples), axis=0).clip(0).sum(axis=1)
    rise = np.convolve(rise, np.hanning(ONSET_SMOOTH_FRAMES), "same")
    floor = ONSET_ABOVE_MEDIAN * np.median(rise)
    return np.array(
        [
            k + 1
            for k, value in enumerate(rise)
            if value > floor
            and value == rise[max(k - ONSET_REACH_FRAMES, 0) : k + ONSET_REACH_FRAMES + 1].max()
        ],
        dtype=np.int64,
    )


def spectral_path(voice: Floats, guide: Floats) -> NDArray[np.int64]:
    """Voice frame to guide frame by dynamic time warping within the timing limit."""
    a, b = _spectrum(voice), _spectrum(guide)
    band = int(MAX_TIMING * FRAMES_PER_SECOND)
    total = np.full((len(a) + 1, len(b) + 1), np.inf)
    total[0, 0] = 0.0
    for i in range(len(a)):
        low, high = max(i - band, 0), min(i + band + 1, len(b))
        cost = 1 - b[low:high] @ a[i]
        for offset, j in enumerate(range(low, high)):
            total[i + 1, j + 1] = cost[offset] + min(total[i, j], total[i, j + 1], total[i + 1, j])
    i, j = len(a), len(b)
    path = []
    while i and j:
        path.append((i - 1, j - 1))
        moves = ((i - 1, j - 1), (i - 1, j), (i, j - 1))
        i, j = min(moves, key=lambda move: total[move])
    return np.array(path[::-1], dtype=np.int64)


def syllable_offsets(path: NDArray[np.int64], *, count: int) -> Floats:
    """Seconds each frame is away from the guide, without brief outliers."""
    offsets = np.interp(np.arange(count), path[:, 0], path[:, 1] - path[:, 0]) / FRAMES_PER_SECOND
    padded = np.pad(offsets, OFFSET_MEDIAN_FRAMES // 2, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, OFFSET_MEDIAN_FRAMES)
    steady: Floats = np.median(windows, axis=1)
    return steady


def snap_to_onsets(
    offsets: Floats, *, voice: NDArray[np.int64], guide: NDArray[np.int64]
) -> Floats:
    """Offsets that land each syllable start on the guide's, between them a straight line.

    The spectral path tells which guide syllable is meant; it is too coarse for where it starts.
    """
    if not guide.size:
        return offsets
    voice = voice[voice < len(offsets)]
    landing = voice + offsets[voice] * FRAMES_PER_SECOND
    nearest = guide[np.abs(guide[:, None] - landing).argmin(axis=0)]
    close = np.abs(nearest - landing) <= ONSET_SNAP_FRAMES
    if not close.any():
        return offsets
    snapped: Floats = np.interp(
        np.arange(len(offsets)), voice[close], (nearest - voice)[close] / FRAMES_PER_SECOND
    )
    return snapped


def guide_offsets(voice: Floats, guide: Floats, *, count: int) -> Floats:
    """Seconds each voice frame must move to sing with the guide."""
    return snap_to_onsets(
        syllable_offsets(spectral_path(voice, guide), count=count),
        voice=onset_frames(voice),
        guide=onset_frames(guide),
    )


def sounding(levels: Floats) -> NDArray[np.bool_]:
    """Frames holding sound, relative to the signal's own typical level."""
    typical = np.median(levels[levels > levels.max() - EDGE_VOICE_RANGE_DB])
    votes = np.convolve(levels > typical - EDGE_BELOW_VOICE_DB, np.ones(EDGE_SMOOTH_FRAMES), "same")
    active: NDArray[np.bool_] = votes >= EDGE_SMOOTH_NEEDED
    return active


def _voice_edges(levels: Floats) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
    """Frames where sound starts and stops."""
    active = sounding(levels)
    changes = np.flatnonzero(np.diff(active.astype(int))) + 1
    return changes[active[changes]], changes[~active[changes]]


def _nearest_edges(voice: NDArray[np.int64], guide: NDArray[np.int64]) -> list[tuple[int, int]]:
    if not guide.size:
        return []
    nearest = guide[np.abs(guide[:, None] - voice).argmin(axis=0)]
    return [
        (int(v), int(g))
        for v, g in zip(voice, nearest, strict=True)
        if abs(g - v) <= RHYTHM_EDGE_REACH_FRAMES
    ]


def _matching_notes(voice: list[Note], guide: list[Note]) -> list[tuple[int, int]]:
    pairs = []
    for note in voice:
        close = [
            other.a
            for other in guide
            if abs(other.a - note.a) <= RHYTHM_NOTE_REACH_FRAMES
            and abs(_wrapped(other.c - note.c)) < RHYTHM_NOTE_PITCH
        ]
        if close:
            pairs.append((note.a, min(close, key=lambda start: abs(start - note.a))))
    return pairs


def rhythm_offsets(
    voice: Floats,
    guide: Floats,
    *,
    voice_notes: list[Note],
    guide_notes: list[Note],
    count: int,
    anchors: tuple[tuple[float, float], ...] = (),
) -> Floats:
    """Offsets that land sound starts, sound ends and note starts on the guide's.

    Ends are what makes a held note as long as the song's; onsets alone leave it short. An anchor
    replaces what was found near it: a vowel ending on a voiced consonant has no edge to find.
    """
    voice_starts, voice_stops = _voice_edges(energy(voice))
    guide_starts, guide_stops = _voice_edges(energy(guide))
    placed = [
        (int(source * FRAMES_PER_SECOND), int(lead * FRAMES_PER_SECOND)) for source, lead in anchors
    ]
    found = (
        _nearest_edges(voice_starts, guide_starts)
        + _nearest_edges(voice_stops, guide_stops)
        + _matching_notes(voice_notes, guide_notes)
    )
    pairs = sorted(
        placed
        + [
            pair
            for pair in found
            if all(abs(pair[0] - frame) > RHYTHM_NOTE_REACH_FRAMES for frame, _ in placed)
        ]
    )
    kept: list[tuple[int, int]] = []
    for pair in pairs:
        if not kept or (pair[0] > kept[-1][0] and pair[1] > kept[-1][1]):
            kept.append(pair)
    if not kept:
        return np.zeros(count)
    offsets: Floats = np.interp(
        np.arange(count), [v for v, _ in kept], [(g - v) / FRAMES_PER_SECOND for v, g in kept]
    )
    return offsets


def _guide_on_voice_clock(alignment: Alignment, *, count: int) -> Floats:
    """Guide pitch on the steady song grid, the same clock as the stretched guide stem."""
    song = alignment.intercept + alignment.slope * np.arange(count) / FRAMES_PER_SECOND
    positions = ((song - alignment.guide_start) * FRAMES_PER_SECOND).astype(int)
    pitch = alignment.guide_midi
    inside = (positions >= 0) & (positions < len(pitch))
    steady: Floats = np.where(inside, pitch[positions.clip(0, len(pitch) - 1)], np.nan)
    return steady


def _follow_offsets(
    config: CoverConfig, *, voice: Floats, notes: list[Note], alignment: Alignment, count: int
) -> Floats:
    """Offsets inside the configured spans, read only when a span needs the guide."""
    align = config.align
    follow = np.zeros(count)
    if not align.syllable_spans and not align.rhythm_spans:
        return follow
    guide = read_mono(config.paths.render_dir / "guide-sec.wav")
    if align.syllable_spans:
        follow = guide_offsets(voice, guide, count=count)
    if align.rhythm_spans:
        rhythm = rhythm_offsets(
            voice,
            guide,
            voice_notes=notes,
            guide_notes=find_notes(_guide_on_voice_clock(alignment, count=count)),
            count=count,
            anchors=align.anchors,
        )
        for start, stop in align.rhythm_spans:
            low, high = int(start * FRAMES_PER_SECOND), int(stop * FRAMES_PER_SECOND)
            follow[low:high] = rhythm[low:high]
    return follow


def _limit_rate(offsets: Floats, *, quiet: NDArray[np.bool_]) -> Floats:
    """Bound the local stretch so a vowel is never squeezed audibly."""
    steps = np.where(quiet, MAX_QUIET_STEP, MAX_STEP)
    limited = offsets.copy()
    for k in range(1, len(limited)):
        limited[k] = np.clip(limited[k], limited[k - 1] - steps[k], limited[k - 1] + steps[k])
    for k in range(len(limited) - 2, -1, -1):
        limited[k] = np.clip(limited[k], limited[k + 1] - steps[k], limited[k + 1] + steps[k])
    return limited


def plan_timing(
    phrases: list[list[Note]],
    *,
    moves: list[float],
    levels: Floats,
    follow: Floats,
    spans: tuple[tuple[float, float], ...],
    holds: tuple[tuple[float, float], ...] = (),
) -> VoiceTiming:
    """Phrases slide whole and are cut at the quietest frame between them.

    Inside a span the voice follows the guide syllable by syllable, with no cut, so only the
    pieces holding a span are stretched a second time. A hold lengthens its sound on top, and the
    rest of that piece keeps the delay until the cut, where the next phrase takes its own time.
    """
    count = len(follow)
    cuts = [
        p[-1].b + int(np.argmin(levels[p[-1].b : q[0].a + 1]))
        for p, q in zip(phrases, phrases[1:], strict=False)
    ]
    offsets = np.zeros(count)
    for first, last, move in zip((0, *cuts), (*cuts, count), moves, strict=True):
        offsets[first:last] = move
    followed = np.zeros(count, dtype=bool)
    for start, stop in spans:
        followed[int(start * FRAMES_PER_SECOND) : int(stop * FRAMES_PER_SECOND)] = True
    offsets[followed] = np.clip(follow[followed], -MAX_TIMING, MAX_TIMING)
    bounds = (0, *(cut for cut in cuts if not followed[cut]), count)
    quiet = np.ones(count, dtype=bool)
    quiet[: len(levels)] = ~sounding(levels)[:count]
    for first, last in zip(bounds, bounds[1:], strict=False):
        if followed[first:last].any():
            offsets[first:last] = _limit_rate(offsets[first:last], quiet=quiet[first:last])
    for start, stop in holds:
        begin, end = int(start * FRAMES_PER_SECOND), int(stop * FRAMES_PER_SECOND)
        cut = next(bound for bound in bounds if bound > begin)
        offsets[begin:cut] += (
            (np.arange(begin, cut).clip(max=end) - begin) * (HOLD_STRETCH - 1) / FRAMES_PER_SECOND
        )
    return VoiceTiming(bounds=bounds, offsets=offsets)


def _stretch_piece(piece: Floats, *, offsets: Floats, work: Path) -> Floats:
    """The piece on its own time map; the rest of the voice is not processed a second time."""
    relative = offsets - offsets[0]
    keys = np.arange(0, len(offsets), STRETCH_KEY_FRAMES)[1:]
    source = keys * SAMPLES_PER_FRAME
    target = source + (relative[keys] * SAMPLE_RATE).astype(int)
    time_map, before, after = (
        work / "stretch.txt",
        work / "stretch-in.wav",
        work / "stretch-out.wav",
    )
    time_map.write_text(
        "".join(f"{s} {t}\n" for s, t in zip(source, target, strict=True)), encoding="utf-8"
    )
    write_mono(before, piece)
    seconds = (len(piece) + relative[-1] * SAMPLE_RATE) / SAMPLE_RATE
    try:
        run_tool(
            ("rubberband", "-q", "-3", "-F", "-M", str(time_map), "-D", f"{seconds:.6f}")
            + (str(before), str(after))
        )
        return read_mono(after)
    finally:
        for path in (time_map, before, after):
            path.unlink(missing_ok=True)


def retime(samples: Floats, *, timing: VoiceTiming, work: Path) -> Floats:
    """Place every piece at its time, with short fades at the cuts."""
    length = len(samples)
    fade = int(CROSSFADE_SECONDS * SAMPLE_RATE)
    output = np.zeros(length)
    count = len(timing.offsets)
    for first, last in zip(timing.bounds, timing.bounds[1:], strict=False):
        begin = first * SAMPLES_PER_FRAME
        end = min(last * SAMPLES_PER_FRAME, length) if last < count else length
        offsets = timing.offsets[first:last]
        piece = samples[begin:end]
        if np.ptp(offsets) > 0:
            piece = _stretch_piece(piece, offsets=offsets, work=work)
        weight = np.ones(len(piece))
        if first:
            weight[:fade] = np.linspace(0, 1, fade)
        if last < count:
            weight[-fade:] = np.linspace(1, 0, fade)
        start = begin + int(offsets[0] * SAMPLE_RATE)
        low, high = max(start, 0), min(start + len(piece), length)
        output[low:high] += (piece * weight)[low - start : high - start]
    return output


def tune(config: CoverConfig) -> None:
    """Room reduction, per-note pitch map, voice timing and the final vocal repair."""
    render = config.paths.render_dir
    render.mkdir(parents=True, exist_ok=True)
    alignment = load_alignment(render)
    midi, guide, path = alignment.acapella_midi, alignment.guide_midi, alignment.path
    frames = np.arange(len(midi))
    frame_map = np.interp(frames, path[:, 0], path[:, 1]).astype(int).clip(0, len(guide) - 1)
    key = guide_key(guide)
    print(f"guide tuning {key.tune:+.3f} semitones, key root {key.root}, scale {list(key.scale)}")
    notes = find_notes(midi)
    phrases = group_phrases(notes)
    for phrase in phrases:
        assign_targets(phrase, guide=guide, frame_map=frame_map, key=key)
    hold_note_tails(notes, key=key)
    acapella = read_mono(config.paths.acapella_stem)
    soften_hot_slides(notes, midi=midi, source=acapella)
    source_levels = energy(acapella)
    leave_spoken_notes(notes, levels=source_levels)
    leave_off_melody_phrases(phrases)
    glides = find_glides(notes, midi=midi, guide=guide, frame_map=frame_map, key=key)
    tuned_notes = sorted(
        [*voiced_notes(notes, levels=source_levels), *glides], key=lambda note: note.a
    )
    mono, dry = render / "aca-mono.wav", render / "aca-dry.wav"
    source = str(config.paths.source_video)
    ffmpeg(
        "-i",
        source,
        "-vn",
        "-af",
        "pan=mono|c0=.5*c0+.5*c1,volume=-3dB",
        "-c:a",
        "pcm_f32le",
        str(mono),
    )
    repaired, break_spans = repair_breaks(dereverberate(read_mono(mono), config.dereverb), midi)
    reduced, deepest_room_cut = reduce_room(repaired)
    write_mono(dry, reduced)
    print(f"voice breaks repaired {break_spans}, room gap cut up to {deepest_room_cut:.1f} dB")
    moves = phrase_moves(
        phrases, alignment=alignment, frames=frames, timing_start=config.align.timing_start
    )
    spans = config.align.syllable_spans + config.align.rhythm_spans
    follow = _follow_offsets(
        config, voice=reduced, notes=notes, alignment=alignment, count=len(frames)
    )
    timing = plan_timing(
        phrases,
        moves=moves,
        levels=energy(reduced),
        follow=follow,
        spans=spans,
        holds=config.align.hold_spans,
    )
    print(f"timing pieces {len(timing.bounds) - 1}, moves up to {abs(timing.offsets).max():.3f} s")
    landing = frames + timing.offsets * FRAMES_PER_SECOND
    contour = guide_contour(
        midi,
        guide=_guide_on_voice_clock(alignment, count=len(frames)),
        landing=landing,
        spans=config.align.contour_spans,
    )
    curve = shift_curve(tuned_notes, frames=frames, midi=midi, contour=contour)
    print(f"pitch shift rms {curve.std():.3f} max {abs(curve).max():.2f}")
    print(f"notes {len(notes)} glides {len(glides)} phrases {len(phrases)}")
    pitchmap = render / "pitchmap.txt"
    pitchmap.write_text(pitchmap_text(curve, frames=frames), encoding="utf-8")
    plan = {
        "notes": [asdict(note) for note in tuned_notes],
        "tune": key.tune,
        "scale": list(key.scale),
        "sl": alignment.slope,
        "ic": alignment.intercept,
        "out": (frames / FRAMES_PER_SECOND + timing.offsets).tolist(),
        "curve": curve.tolist(),
    }
    (render / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    tuned = render / "lead-tuned.wav"
    run_tool(
        (
            "rubberband",
            "-q",
            "-3",
            "-F",
            "--pitchmap",
            str(pitchmap),
            "-p",
            "0",
            str(dry),
            str(tuned),
        )
    )
    raw = render / "lead-raw.wav"
    kept = keep_unshifted(read_mono(tuned), dry=reduced, curve=curve)
    write_mono(raw, retime(kept, timing=timing, work=render))
    spoken = np.interp(frames, landing, (curve == 0).astype(float)) > SPOKEN_MASK_HALF
    fixed = fix_vocal(read_mono(raw), spoken=spoken)
    write_mono(render / "lead.wav", fixed.samples)
    print(
        f"band max cut {fixed.band_max_cut_db:.1f} dB, ride threshold "
        f"{fixed.ride_threshold_db:.1f} dBFS, ride max {fixed.ride_max_db:.1f} dB"
    )
