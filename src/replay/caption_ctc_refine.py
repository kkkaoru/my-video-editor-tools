"""Measured per-character tokens, used only when the native layout demands finer alignment.

The native planner refuses a recognition token whose measured text cannot fit the line
budget and reports "finer alignment is required". CTC forced alignment supplies exactly
that: real per-character onsets. Text is never changed; the concatenated text must stay
identical or the refinement is refused and the original failure stands.
"""

import fcntl
import hashlib
import json
import os
import subprocess
import sys
from math import ceil, isfinite
from pathlib import Path

from replay.caption_measured_job import _token
from replay.caption_timing import SpokenToken
from replay.core import ReplayError
from replay.recordings import record

ALIGNER_PYTHON = Path("edits/.venv-ctc-alignment/bin/python")
ALIGNER_MODEL = Path("edits/models/japanese-wav2vec2-large-rs35kh-2162c9ed")
ALIGNER_CODE = Path("src/replay/speech_onsets.py")
CODE_NAME = "aligner-code.txt"
MAX_TOKENS = 200000
SOURCE_NAME = "tokens.json"
REFINED_NAME = "refined.json"


def _integer(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayError("Expected an integer segment field")
    return value


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReplayError("Expected a numeric token time")
    number = float(value)
    if not isfinite(number):
        raise ReplayError("Expected a finite token time")
    return number


def _stream(directory: Path, rate: int) -> list[SpokenToken]:
    """The whole output-clock token stream, rebuilt from the prepared segment files."""
    index = record(json.loads((directory / "segments.json").read_text(encoding="utf-8")))
    entries = index.get("segments")
    if not isinstance(entries, list) or not entries:
        raise ReplayError("Expected a segment index")
    stream: list[SpokenToken] = []
    for value in entries:
        row = record(value)
        offset = _integer(row.get("offsetFrame")) / rate
        jobs = row.get("jobs")
        if not isinstance(jobs, list):
            raise ReplayError("Expected segment job membership")
        for job in jobs:
            path = directory / f"tokens-{_integer(job):04d}.json"
            document = record(json.loads(path.read_text(encoding="utf-8")))
            tokens = document.get("tokens")
            if (
                document.get("version") != 1
                or document.get("clock") != "output"
                or not isinstance(tokens, list)
            ):
                raise ReplayError("Recognized tokens must use their existing output clock")
            for item in tokens:
                token = _token(item)
                stream.append(
                    SpokenToken(
                        token.text, token.start + offset, token.end + offset, token.utterance
                    )
                )
    if not 0 < len(stream) <= MAX_TOKENS:
        raise ReplayError("Refinement input token count is out of range")
    return stream


def _read_refined(target: Path) -> list[tuple[str, float, float]] | None:
    """Measured characters as (text, start, end); spans are validated after splitting."""
    document = record(json.loads(target.read_text(encoding="utf-8")))
    tokens = document.get("tokens")
    if not isinstance(tokens, list) or not tokens:
        return None
    refined: list[tuple[str, float, float]] = []
    for value in tokens:
        raw = record(value)
        text = raw.get("text")
        if not isinstance(text, str):
            return None
        refined.append((text, _number(raw.get("start")), _number(raw.get("end"))))
    for _, start, end in refined:
        # A negative or reversed span is not a measurement; the whole result is refused
        # rather than clamped into a plausible time. Zero-length spans are merged later.
        if start < 0.0 or end < start:
            return None
    return refined


def _aligned(
    stream: list[SpokenToken], source: Path, audio: Path, target: Path, checkout: Path
) -> bool:
    """Align once per scratch: workers share it, so a peer's result is reused, not re-run.

    Without the lock every worker rewrote ``tokens.json`` while a peer's aligner was reading it
    and repeated the whole alignment on the same audio.
    """
    with (target.parent / f".{target.name}.lock").open("ab") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        if target.is_file():
            return True
        return _run_aligner(stream, source, audio, target, checkout)


def _run_aligner(
    stream: list[SpokenToken], source: Path, audio: Path, target: Path, checkout: Path
) -> bool:
    source.write_text(
        json.dumps(
            {
                "version": 1,
                "clock": "output",
                "tokens": [
                    {
                        "text": token.text,
                        "start": token.start,
                        "end": token.end,
                        "utterance": token.utterance,
                    }
                    for token in stream
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    try:
        subprocess.run(
            [
                str(checkout / ALIGNER_PYTHON),
                "-B",
                "-m",
                "replay.speech_onsets",
                str(source),
                str(audio),
                str(target),
                "--model",
                str(checkout / ALIGNER_MODEL),
            ],
            cwd=checkout,
            env=dict(os.environ, PYTHONPATH=str(checkout / "src")),
            check=True,
            stdout=subprocess.DEVNULL,
        )  # fmt: skip
    except subprocess.CalledProcessError:
        return False
    return target.is_file()


def _owner(refined: list[str], stream: list[SpokenToken]) -> list[int] | None:
    """Each refined character's source token, matched by exact text so nothing drifts."""
    owner: list[int] = []
    position = 0
    for index, token in enumerate(stream):
        matched = ""
        while position < len(refined) and len(matched) < len(token.text):
            matched += refined[position]
            owner.append(index)
            position += 1
        if matched != token.text:
            return None
    return owner if position == len(refined) else None


def _split(
    refined: list[tuple[str, float, float]],
    stream: list[SpokenToken],
    entries: list[object],
    rate: int,
) -> dict[int, tuple[SpokenToken, ...]] | None:
    """Per-segment local-clock windows, each keeping its segment's exact text."""
    owner = _owner([text for text, _, _ in refined], stream)
    if owner is None:
        return None
    result: dict[int, tuple[SpokenToken, ...]] = {}
    # Refined spans may overlap a segment boundary, but starts must still increase in text
    # order: a caption that begins before the one before it has no honest display slot.
    last_start = -1.0
    for value in entries:
        row = record(value)
        number = _integer(row.get("segment"))
        offset = _integer(row.get("offsetFrame")) / rate
        duration = _integer(row.get("frames")) / rate
        # Membership follows the source token, so a boundary can never cut a token's
        # characters apart from the text the segment already claims.
        members = {
            index for index, token in enumerate(stream) if offset <= token.start < offset + duration
        }
        # A character the aligner left with a zero-length span still has a measured onset: it
        # stays visible until the next onset, so its end comes from that onset. Merging it onto
        # the previous onset instead rebuilt the over-budget token this refinement must split.
        characters = [
            (index, text, start, end)
            for index, (text, start, end) in zip(owner, refined, strict=True)
            if index in members
        ]
        window: list[SpokenToken] = []
        prefix = ""
        for position, (index, text, start, end) in enumerate(characters):
            if end <= start:
                end = next(
                    (later for _, _, later, _ in characters[position + 1 :] if later > start),
                    start + 1.0 / rate,
                )
            if not window:
                # A refined span may overlap the previous segment's, but the segment's first
                # onset still has to follow the last one: a caption that begins before its
                # predecessor has no honest display slot. Later characters keep the merge rule
                # below, which frame-quantized onsets depend on.
                start = max(start, last_start + 1.0 / rate)
                end = max(end, start)
            low = max(0.0, start - offset)
            high = min(duration, end - offset)
            # A character whose onset falls in the segment's last frame can never be shown on a
            # frame of its own, so it joins the previous onset instead of claiming that instant.
            if (
                high > low
                and ceil(low * rate) / rate < duration
                and (not window or low > window[-1].start)
            ):
                # A refined character belongs to the utterance it was aligned from. A label
                # minted per character made every caption one character wide: caption planning
                # resets on any utterance change, so no word could ever be grouped or carried.
                window.append(SpokenToken(prefix + text, low, high, stream[index].utterance))
                last_start = start
                prefix = ""
            elif window:
                # A character the aligner left with no span, or on an onset it already gave
                # another character (its times are frame-quantized), keeps its text on the
                # previous onset rather than losing it or inventing a distinguishable time.
                last = window[-1]
                window[-1] = SpokenToken(
                    last.text + text, last.start, max(last.end, high), last.utterance
                )
            else:
                prefix += text
        if prefix and window:
            first = window[0]
            window[0] = SpokenToken(prefix + first.text, first.start, first.end, first.utterance)
            prefix = ""
        original = "".join(stream[index].text for index in sorted(members))
        if prefix or not window or "".join(token.text for token in window) != original:
            continue
        result[number] = tuple(window)
    return result or None


def refine(
    directory: Path,
    entries: list[object],
    rate: int,
    audio: Path,
    scratch: Path,
    *,
    checkout: Path,
) -> dict[int, tuple[SpokenToken, ...]] | None:
    """Per-segment measured characters, or ``None`` when refinement cannot be proven."""
    if not (checkout / ALIGNER_PYTHON).is_file() or not (checkout / ALIGNER_MODEL).is_dir():
        _note("unavailable aligner inputs")
        return None
    if not audio.is_file():
        # An absent aligner is an optional capability; absent candidate audio is a lost
        # producer output, so degrading it would resurface as a refusal about token size.
        raise ReplayError(
            f"Finer alignment needs the tempo candidate audio, missing at {audio}; "
            "re-run its producer (cut-tempo-audio) instead of relaxing the caption budget"
        )
    scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        refined = _refined_segments(directory, entries, rate, audio, scratch, checkout)
    except (ReplayError, OSError, ValueError, json.JSONDecodeError) as raised:
        # Refinement is an optional remedy; its own failures leave the original refusal.
        _note(f"failed: {type(raised).__name__}: {raised}")
        return None
    _note("no refined segments" if refined is None else f"{len(refined)} refined segments")
    return refined


def _note(reason: str) -> None:
    """Refinement is optional, so a refusal must still leave evidence in the stage log."""
    print(f"ctc-refine: {reason}", file=sys.stderr, flush=True)


def _stale(target: Path, stamp: Path, code: str) -> bool:
    """Whether a published alignment came from other aligner code than this one."""
    return target.is_file() and (
        not stamp.is_file() or stamp.read_text(encoding="utf-8").strip() != code
    )


def _refined_segments(
    directory: Path,
    entries: list[object],
    rate: int,
    audio: Path,
    scratch: Path,
    checkout: Path,
) -> dict[int, tuple[SpokenToken, ...]] | None:
    stream = _stream(directory, rate)
    source, target = scratch / SOURCE_NAME, scratch / REFINED_NAME
    code = hashlib.sha256((checkout / ALIGNER_CODE).read_bytes()).hexdigest()
    stamp = scratch / CODE_NAME
    if _stale(target, stamp, code):
        # An alignment published by other aligner code is not this code's result; it is
        # regenerable, so it is replaced rather than trusted.
        target.unlink()
        stamp.unlink(missing_ok=True)
    if (
        not target.is_file()
        and not _aligned(stream, source, audio, target, checkout)
        # A concurrent refine publishes the same alignment under this name, so a lost
        # publication race is not a missing alignment.
        and not target.is_file()
    ):
        _note("alignment produced no output")
        return None
    if not stamp.is_file():
        stamp.write_text(f"{code}\n", encoding="utf-8")
    try:
        refined = _read_refined(target)
    except ValueError:
        # Malformed aligner output is refused, never repaired into plausible times.
        _note("malformed aligner output")
        return None
    if refined is None:
        _note("aligner returned no tokens")
        return None
    if "".join(text for text, _, _ in refined) != "".join(token.text for token in stream):
        _note("refined text does not match the source tokens")
        return None
    return _split(refined, stream, entries, rate)
