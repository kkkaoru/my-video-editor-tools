"""Runs one song's stages to a mix that passes ``check``, repairing what settings can repair.

The repairs are the ones the approved mix needed by hand: a lift on a buried or soft sound and a
rhythm span on a line off the song. Other failed rules have no setting to move, so the harness stops
and reports them. It never moves a limit, and a pass still does not replace listening.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from replay.core import ReplayError
from replay.cover_align import ALIGNMENT_FILE, load_alignment
from replay.cover_audio import Floats, run_tool
from replay.cover_captions import (
    FIT_FILE,
    PROBE_STEM,
    TRANSCRIPT_SUFFIX,
    layout_file,
)
from replay.cover_check import (
    FRAMES_PER_SECOND,
    LINE_REACH_SECONDS,
    MAX_EDGE_ERROR_MS,
    MIN_BODY_MARGIN_DB,
    MIN_OPENING_DB,
    MIN_TAIL_MARGIN_DB,
    OPENING_FRAMES,
    Note,
    Opening,
    Result,
    Stems,
    evaluate,
    line_openings,
    line_timing_errors,
    load_stems,
    note_margins,
    print_results,
)
from replay.cover_config import CoverConfig, load_cover_config, parse_cover_config
from replay.recordings import is_record

Span = tuple[float, float]
Stage = Callable[[CoverConfig], None]
Paths = Callable[[CoverConfig], tuple[Path, ...]]

MAX_ROUNDS = 6
# A lift is 3 dB, so two stacked ones are the most a sound took in the approved mix.
MAX_LIFT_LAYERS = 2
# A line this close to being inside the existing spans has nothing left for a new span to reach.
COVERED_SLACK_SECONDS = 0.1
OPENING_SECONDS = OPENING_FRAMES / FRAMES_PER_SECOND
SPAN_DIGITS = 3
SLOPE_DIGITS = 5
INTERCEPT_DIGITS = 3
STATE_FILE = "harness-state.json"
LOG_FILE = "harness-log.jsonl"
DERIVED_SUFFIX = ".harness.json"


@dataclass(frozen=True, kw_only=True)
class Step:
    """One stage: what decides whether its last result still holds, and what it leaves behind."""

    name: str
    settings: tuple[str, ...]
    inputs: Paths
    outputs: Paths
    code: tuple[str, ...]
    # The stage refuses to overwrite, so existing outputs are final.
    once: bool = False


@dataclass(frozen=True, kw_only=True)
class Repairs:
    """Spans a failed mix asks for: ``lifts`` on the lead's clock, ``rhythm`` on the acapella's."""

    lifts: tuple[Span, ...] = ()
    rhythm: tuple[Span, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Verdict:
    """One mix's rule results and the repairs its failures ask for."""

    results: list[Result]
    repairs: Repairs


@dataclass(kw_only=True)
class Session:
    """The settings being repaired, where they are kept and what the stages last ran on."""

    raw: dict[str, object]
    root: Path
    derived: Path
    base_digest: str
    stages: Mapping[str, Stage]
    digests: dict[str, str]


def _render_files(*names: str) -> Paths:
    """Paths of the named files in the render folder."""

    def paths(config: CoverConfig) -> tuple[Path, ...]:
        return tuple(config.paths.render_dir / name for name in names)

    return paths


def _separate_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.mixture_stem,)


def _separate_outputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.guide_stem, config.paths.backing_stem)


def _align_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.acapella_stem, config.paths.guide_stem)


def _section_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.backing_stem, config.paths.guide_stem)


def _tune_inputs(config: CoverConfig) -> tuple[Path, ...]:
    render = config.paths.render_dir
    return (
        render / ALIGNMENT_FILE,
        render / "guide-sec.wav",
        config.paths.acapella_stem,
        config.paths.source_video,
    )


def _transcribe_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.render_dir / "lead.wav", config.captions.binary)


def _transcript(config: CoverConfig) -> tuple[Path, ...]:
    return (config.captions.work_dir / f"{PROBE_STEM}{TRANSCRIPT_SUFFIX}",)


def _captions_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (*_transcribe_inputs(config), *_transcript(config))


def _captions_outputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.captions.work_dir / FIT_FILE, layout_file(config))


def _mix_inputs(config: CoverConfig) -> tuple[Path, ...]:
    render = config.paths.render_dir
    return (render / "lead.wav", render / "oke-sec.wav", config.captions.work_dir / FIT_FILE)


def _render_inputs(config: CoverConfig) -> tuple[Path, ...]:
    return (
        config.paths.render_dir / "mix.wav",
        config.paths.source_video,
        config.video.font,
        layout_file(config),
    )


def _render_outputs(config: CoverConfig) -> tuple[Path, ...]:
    return (config.paths.output_video,)


MIX_STEPS: tuple[Step, ...] = (
    Step(
        name="separate",
        settings=(),
        inputs=_separate_inputs,
        outputs=_separate_outputs,
        code=(),
        once=True,
    ),
    Step(
        name="align",
        settings=(
            "align.guide_start",
            "align.guide_seconds",
            "align.song_offset_hint",
            "align.fit_start",
            "align.fit_stop",
        ),
        inputs=_align_inputs,
        outputs=_render_files(ALIGNMENT_FILE),
        code=("cover_align.py", "cover_pitch.py"),
    ),
    Step(
        name="section",
        settings=("section",),
        inputs=_section_inputs,
        outputs=_render_files("oke-sec.wav", "guide-sec.wav"),
        code=("cover_mix.py",),
    ),
    Step(
        name="tune",
        settings=(
            "align.timing_start",
            "align.syllable_spans",
            "align.rhythm_spans",
            "align.hold_spans",
            "align.anchors",
            "align.contour_spans",
            "dereverb",
        ),
        inputs=_tune_inputs,
        outputs=_render_files("lead.wav", "plan.json", "aca-dry.wav"),
        code=("cover_tune.py", "cover_vocal.py"),
    ),
    Step(
        name="transcribe",
        settings=("duration",),
        inputs=_transcribe_inputs,
        outputs=_transcript,
        code=("cover_captions.py",),
    ),
    Step(
        name="captions",
        settings=("lyrics", "duration"),
        inputs=_captions_inputs,
        outputs=_captions_outputs,
        code=("cover_captions.py",),
    ),
    Step(
        name="mix",
        settings=("mix", "duration"),
        inputs=_mix_inputs,
        outputs=_render_files("mix.wav", "mix.vox.wav", "mix.oke.wav"),
        code=("cover_mix.py",),
    ),
)
RENDER_STEP = Step(
    name="render",
    settings=("video", "duration"),
    inputs=_render_inputs,
    outputs=_render_outputs,
    code=("cover_video.py",),
)


def note_lifts(notes: Iterable[Note]) -> list[Span]:
    """Spans to lift for buried sounds; a sound buried as a whole is lifted whole, tail included."""
    spans = []
    for note in notes:
        if note.body < MIN_BODY_MARGIN_DB:
            spans.append((note.start, note.stop))
        elif note.tail < MIN_TAIL_MARGIN_DB:
            spans.append((note.tail_start, note.stop))
    return spans


def opening_lifts(openings: Iterable[Opening]) -> list[Span]:
    """Spans to lift for lines that start too softly: the part of the sound the rule measures."""
    return [
        (item.sound_start, item.sound_start + OPENING_SECONDS)
        for item in openings
        if item.level < MIN_OPENING_DB
    ]


def dry_span(line: Span, *, times: Floats) -> Span:
    """A lyric line on the acapella's clock, reaching as far back as the rule looks for sounds."""
    # Frames can step back where the timing plan moves a phrase, and np.interp needs a rising axis.
    rising = np.maximum.accumulate(times)
    frames = np.arange(len(times)) / FRAMES_PER_SECOND
    start, stop = np.interp((max(line[0] - LINE_REACH_SECONDS, 0.0), line[1]), rising, frames)
    return (float(start), float(stop))


def late_lines(errors: Iterable[tuple[float, Span]]) -> list[Span]:
    """Each line off the song, once, in order."""
    return sorted({line for error, line in errors if error > MAX_EDGE_ERROR_MS})


def wanted_repairs(stems: Stems, results: Iterable[Result]) -> Repairs:
    """What the failed rules ask for; timing comes alone because it moves every later span."""
    failed = {item.rule for item in results if not item.passed}
    if "timing" in failed:
        errors = line_timing_errors(stems.lead, guide=stems.guide, lines=stems.lines)
        return Repairs(
            rhythm=tuple(dry_span(line, times=stems.times) for line in late_lines(errors))
        )
    lifts: list[Span] = []
    if failed & {"buried_note", "buried_end"}:
        lifts += note_lifts(note_margins(stems.voice, stems.backing, lead=stems.lead))
    if "weak_opening" in failed:
        lifts += opening_lifts(line_openings(stems.voice, lines=stems.lines))
    return Repairs(lifts=tuple(lifts))


def added_lifts(lifts: Iterable[Span], wanted: Iterable[Span]) -> list[Span]:
    """The wanted lifts that do not stack past the limit on what is already lifted."""
    added: list[Span] = []
    current = list(lifts)
    for start, stop in wanted:
        middle = (start + stop) / 2
        if sum(low <= middle <= high for low, high in current) < MAX_LIFT_LAYERS:
            added.append((start, stop))
            current.append((start, stop))
    return added


def _covered(span: Span, spans: Iterable[Span]) -> float:
    """Seconds of the span inside the others, which must not overlap each other."""
    return sum(max(min(span[1], stop) - max(span[0], start), 0.0) for start, stop in spans)


def added_rhythm(spans: Iterable[Span], wanted: Iterable[Span]) -> list[Span]:
    """The wanted rhythm spans that reach any further than the existing ones."""
    current = merged_spans(spans)
    return [
        span
        for span in wanted
        if span[1] - span[0] - _covered(span, current) > COVERED_SLACK_SECONDS
    ]


def merged_spans(spans: Iterable[Span]) -> list[Span]:
    """The spans in order with overlapping ones joined."""
    merged: list[Span] = []
    for start, stop in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def _record(raw: Mapping[str, object], key: str) -> dict[str, object]:
    value = raw[key]
    if not is_record(value):
        raise ReplayError(f"Cover config {key} must be an object")
    return value


def _spans(section: Mapping[str, object], key: str) -> list[Span]:
    """Spans of settings that ``parse_cover_config`` has already validated."""
    value = section[key]
    if not isinstance(value, list):
        raise ReplayError(f"Cover config {key} must be a list")
    return [(float(start), float(stop)) for start, stop in value]


def _as_json(spans: Iterable[Span]) -> list[list[float]]:
    return [[round(start, SPAN_DIGITS), round(stop, SPAN_DIGITS)] for start, stop in spans]


def apply_repairs(raw: dict[str, object], repairs: Repairs) -> bool:
    """Put the repairs that still have room into the settings; false when none has."""
    mix, align = _record(raw, "mix"), _record(raw, "align")
    lifts = _spans(mix, "lifts")
    rhythm = _spans(align, "rhythm_spans")
    new_lifts = added_lifts(lifts, repairs.lifts)
    new_rhythm = added_rhythm(rhythm, repairs.rhythm)
    mix["lifts"] = _as_json([*lifts, *new_lifts])
    align["rhythm_spans"] = _as_json(merged_spans([*rhythm, *new_rhythm]))
    return bool(new_lifts or new_rhythm)


def _setting(raw: Mapping[str, object], key: str) -> object:
    """The value at a dotted key of the settings."""
    section, _, name = key.partition(".")
    return _record(raw, section)[name] if name else raw[section]


def _file_digest(path: Path, *, step: str) -> str:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as error:
        raise ReplayError(f"The {step} stage needs {path}") from error


def step_digest(step: Step, *, raw: Mapping[str, object], config: CoverConfig) -> str:
    """What the step's result depends on: its settings, input contents and code."""
    code = tuple(Path(__file__).with_name(name) for name in step.code)
    return hashlib.sha256(
        json.dumps(
            [
                [_setting(raw, key) for key in step.settings],
                [_file_digest(path, step=step.name) for path in (*step.inputs(config), *code)],
            ],
        ).encode()
    ).hexdigest()


def _write_atomic(path: Path, text: str) -> None:
    partial = path.with_name(f"{path.name}.partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)


def _config(session: Session) -> CoverConfig:
    return parse_cover_config(session.raw, root=session.root)


def _save(session: Session) -> None:
    """Keep the repaired settings and the state before the next stage can fail."""
    _write_atomic(session.derived, json.dumps(session.raw, ensure_ascii=False, indent=2) + "\n")
    state = {"base": session.base_digest, "stages": session.digests}
    _write_atomic(_config(session).paths.render_dir / STATE_FILE, json.dumps(state))


def adopt_fit(session: Session) -> None:
    """Stretch the song by the fit ``align`` found, so ``section`` needs no number by hand."""
    alignment = load_alignment(_config(session).paths.render_dir)
    section = _record(session.raw, "section")
    section["slope"] = round(alignment.slope, SLOPE_DIGITS)
    section["intercept"] = round(alignment.intercept, INTERCEPT_DIGITS)


def run_steps(session: Session, steps: Iterable[Step]) -> None:
    """Run the steps whose outputs are missing or whose settings, inputs or code changed."""
    for step in steps:
        config = _config(session)
        present = all(path.is_file() for path in step.outputs(config))
        if not (step.once and present):
            digest = step_digest(step, raw=session.raw, config=config)
            if not present or session.digests.get(step.name) != digest:
                print(f"== {step.name}", flush=True)
                session.stages[step.name](config)
                session.digests[step.name] = digest
                _save(session)
        if step.name == "align":
            adopt_fit(session)


def measure(config: CoverConfig) -> Verdict:
    """The current mix's results, and the repairs for them."""
    stems = load_stems(config)
    results = evaluate(stems)
    return Verdict(results=results, repairs=wanted_repairs(stems, results))


def _summary(results: Iterable[Result]) -> str:
    return ", ".join(
        f"{item.rule} {item.value:.2f} (limit {item.limit:g})"
        for item in results
        if not item.passed
    )


def open_session(path: Path, *, stages: Mapping[str, Stage]) -> Session:
    """Start from the song's config, or from the repairs already made for that same config."""
    render_dir = load_cover_config(path).paths.render_dir
    text = path.read_text(encoding="utf-8")
    base_digest = hashlib.sha256(text.encode()).hexdigest()
    derived = path.with_name(f"{path.stem}{DERIVED_SUFFIX}")
    raw = json.loads(text)
    render_dir.mkdir(parents=True, exist_ok=True)
    digests: dict[str, str] = {}
    if (render_dir / STATE_FILE).is_file():
        state = json.loads((render_dir / STATE_FILE).read_text(encoding="utf-8"))
        digests = state["stages"]
        if state["base"] == base_digest and derived.is_file():
            raw = json.loads(derived.read_text(encoding="utf-8"))
    return Session(
        raw=raw,
        root=path.resolve().parent,
        derived=derived,
        base_digest=base_digest,
        stages=stages,
        digests=digests,
    )


def _log(session: Session, *, attempt: int, results: Iterable[Result]) -> None:
    """Add this round to the record of what was measured on which settings."""
    line = {
        "round": attempt,
        "results": [asdict(item) for item in results],
        "lifts": _setting(session.raw, "mix.lifts"),
        "rhythm_spans": _setting(session.raw, "align.rhythm_spans"),
    }
    with (_config(session).paths.render_dir / LOG_FILE).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(line) + "\n")


def repair_until_passed(session: Session, *, judge: Callable[[CoverConfig], Verdict]) -> None:
    """Mix, judge and repair until every rule passes, or stop with what is still failing."""
    summary = ""
    for attempt in range(1, MAX_ROUNDS + 1):
        run_steps(session, MIX_STEPS)
        config = _config(session)
        verdict = judge(config)
        print(f"== round {attempt}", flush=True)
        print_results(verdict.results)
        _log(session, attempt=attempt, results=verdict.results)
        if all(item.passed for item in verdict.results):
            return
        summary = _summary(verdict.results)
        if not apply_repairs(session.raw, verdict.repairs):
            raise ReplayError(
                f"The mix failed and no setting is left to repair it: {summary}. "
                f"Change the code or the song's settings after listening: {session.derived}"
            )
        _save(session)
    raise ReplayError(
        f"The mix still failed after {MAX_ROUNDS} rounds: {summary}. "
        f"Last settings: {session.derived}"
    )


def run_harness(
    path: Path,
    *,
    stages: Mapping[str, Stage],
    judge: Callable[[CoverConfig], Verdict] = measure,
) -> None:
    """One song from its config to a verified video; the config itself is never rewritten."""
    session = open_session(path, stages=stages)
    repair_until_passed(session, judge=judge)
    run_steps(session, (RENDER_STEP,))
    config = _config(session)
    stages["verify"](config)
    run_tool(("ffmpeg", "-v", "error", "-i", str(config.paths.output_video), "-f", "null", "-"))
    print(f"Passed every rule, so listen to it: {config.paths.output_video}")
    print(f"Settings used: {session.derived}")
