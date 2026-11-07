"""Fits sung lyric lines to a transcript and lays them out with the transcribe app.

ASR tokens place each line; the voice's own energy valleys set its edges. Line breaking and display
timing stay in the app (``--relayout``), so its rules are not repeated here.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
from pathlib import Path

import numpy as np

from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, Floats, ffmpeg, read_mono, run_tool
from replay.cover_config import CoverConfig
from replay.recordings import is_record

HOP = 441
WINDOW = 882
VALLEY_REACH = 0.5
VALLEY_RISE_DB = 6.0
EDGE_REACH = 1.0
VOICED_BELOW_PEAK_DB = 30.0
# The app starts a new group after a sentence mark, so this is a hard break between lyric lines.
SENTENCE_MARK = "。"
DIP_SPAN = 8
RISE_SPAN = 12
MIN_PROMINENCE_DB = 10.0
# A plosive closure can be deeper than a line boundary, so nearness to the ASR position dominates.
DISTANCE_DB_PER_SECOND = 150.0
FRAMES_PER_SECOND = 100
PROBE_STEM = "lead-probe"
# The app wraps lines for the frame it sees, so the probe has the final video's shape.
PROBE_FRAME = "color=black:s=1080x1920:r=24"
FIT_FILE = "fit.json"
LAYOUT_DIR = "out"
LAYOUT_BASE = "fit"
TRANSCRIPT_SUFFIX = ".transcript.json"


def energy(samples: Floats) -> Floats:
    """Level in dB of overlapping 20 ms windows at 10 ms steps."""
    count = (len(samples) - WINDOW) // HOP
    return np.array(
        [
            10 * np.log10((samples[i * HOP : i * HOP + WINDOW] ** 2).mean() + 1e-12)
            for i in range(count)
        ]
    )


def spoken_tokens(transcript: dict[str, object]) -> list[dict[str, object]]:
    """Validated non-blank word records of the transcript."""
    words = transcript.get("words")
    if not isinstance(words, list):
        raise ReplayError("Transcript has no word list")
    tokens = []
    for word in words:
        if not is_record(word) or not isinstance(word.get("text"), str):
            raise ReplayError("Transcript word must have text")
        if not isinstance(word.get("start"), int | float) or not isinstance(
            word.get("end"), int | float
        ):
            raise ReplayError("Transcript word must have start and end times")
        if str(word["text"]).strip():
            tokens.append(word)
    if not tokens:
        raise ReplayError("Transcript has no spoken words")
    return tokens


def _seconds(token: dict[str, object], key: str) -> float:
    value = token[key]
    if isinstance(value, int | float):
        return float(value)
    raise ReplayError(f"Transcript word {key} must be a number")


def line_last_tokens(lines: tuple[str, ...], tokens: list[dict[str, object]]) -> list[int]:
    """Index of the token holding the last character of each line the recognizer also heard."""
    texts = [str(t["text"]) for t in tokens]
    owner = [index for index, text in enumerate(texts) for _ in text]
    matcher = difflib.SequenceMatcher(None, "".join(lines), "".join(texts), autojunk=False)
    pairs = [
        (block.a + k, block.b + k)
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    ]
    last = []
    for end in np.cumsum([len(line) for line in lines]):
        hits = [heard for sung, heard in pairs if sung < end]
        if not hits:
            raise ReplayError("The recognizer heard nothing of the first lyric line")
        last.append(owner[hits[-1]])
    return last


def valley(levels: Floats, *, time: float, floor: float) -> tuple[float, float]:
    """Edges of the dip that best explains a line boundary: deep and near what was heard."""
    low = max(int((time - VALLEY_REACH) * FRAMES_PER_SECOND), 0)
    high = min(int((time + VALLEY_REACH) * FRAMES_PER_SECOND), len(levels) - 1)
    best: tuple[float, int] | None = None
    for k in range(low, high + 1):
        if levels[k] != levels[max(k - DIP_SPAN, 0) : k + DIP_SPAN + 1].min():
            continue
        before = levels[max(k - RISE_SPAN, 0) : k + 1].max()
        after = levels[k : k + RISE_SPAN + 1].max()
        score = -levels[k] - DISTANCE_DB_PER_SECOND * abs(k / FRAMES_PER_SECOND - time)
        if min(before, after) - levels[k] >= MIN_PROMINENCE_DB and (
            best is None or score >= best[0]
        ):
            best = (float(score), k)
    if best is None:
        return time, time
    left = right = best[1]
    limit = max(levels[best[1]] + VALLEY_RISE_DB, floor)
    while left > 0 and levels[left - 1] < limit:
        left -= 1
    while right < len(levels) - 1 and levels[right + 1] < limit:
        right += 1
    half_window = WINDOW / SAMPLE_RATE / 2
    return (left + 1) / FRAMES_PER_SECOND, right / FRAMES_PER_SECOND + half_window


def fit_lines(
    tokens: list[dict[str, object]], *, lines: tuple[str, ...], levels: Floats
) -> list[dict[str, object]]:
    """One word per lyric line, ending in a sentence mark, with edges in the voice's valleys."""
    last = line_last_tokens(lines, tokens)
    if any(index + 1 >= len(tokens) for index in last[:-1]):
        raise ReplayError("The recognizer heard nothing after a lyric line")
    floor = float(levels.max()) - VOICED_BELOW_PEAK_DB
    voiced = levels > floor
    edges = [
        valley(
            levels,
            time=(_seconds(tokens[i], "end") + _seconds(tokens[i + 1], "start")) / 2,
            floor=floor,
        )
        for i in last[:-1]
    ]
    reach = max(int((_seconds(tokens[0], "start") - EDGE_REACH) * FRAMES_PER_SECOND), 0)
    start = int(np.argmax(voiced[reach:])) + reach
    stop = len(voiced) - 1 - int(np.argmax(voiced[::-1]))
    starts = [start / FRAMES_PER_SECOND] + [edge[1] for edge in edges]
    ends = [edge[0] for edge in edges] + [stop / FRAMES_PER_SECOND]
    return [
        {
            "start": round(begin, 3),
            "end": round(end, 3),
            "text": line + SENTENCE_MARK,
            "speaker": tokens[0].get("speaker"),
        }
        for begin, end, line in zip(starts, ends, lines, strict=True)
    ]


def fitted_lines(config: CoverConfig) -> list[tuple[float, float]]:
    """Start and end of each lyric line as the captions stage fitted them to the voice."""
    source = config.captions.work_dir / FIT_FILE
    try:
        transcript = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReplayError(f"Run the captions stage first: {source}") from error
    if not is_record(transcript):
        raise ReplayError("Fitted lyrics must be a record")
    return [(_seconds(t, "start"), _seconds(t, "end")) for t in spoken_tokens(transcript)]


def _app_environment(config: CoverConfig) -> dict[str, str]:
    return {
        **os.environ,
        "TMPDIR": str(config.captions.work_dir),
        "TRANSCRIBE_DATA_DIR": str(config.captions.data_dir),
    }


def transcribe(config: CoverConfig) -> None:
    """Transcript of the finished lead by the app's headless run on a black probe video."""
    work = config.captions.work_dir
    work.mkdir(parents=True, exist_ok=True)
    # The app never overwrites: an old transcript would stay in place and the new one get a suffix.
    for stale in work.glob(f"{PROBE_STEM}*"):
        stale.unlink()
    probe = work / f"{PROBE_STEM}.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        PROBE_FRAME,
        "-i",
        str(config.paths.render_dir / "lead.wav"),
        "-shortest",
        "-t",
        str(config.duration),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        str(probe),
    )
    command = (str(config.captions.binary), "--headless", str(probe))
    run_tool(command, env=_app_environment(config), cwd=work)


def layout_file(config: CoverConfig) -> Path:
    """Where the app writes the laid-out cues."""
    return config.captions.work_dir / LAYOUT_DIR / f"{LAYOUT_BASE}{TRANSCRIPT_SUFFIX}"


def captions(config: CoverConfig) -> None:
    """Fit the lyrics to the transcript, then let the app lay out the display cues."""
    work = config.captions.work_dir
    source = work / f"{PROBE_STEM}{TRANSCRIPT_SUFFIX}"
    try:
        transcript = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReplayError(f"Run the transcribe stage first: {source}") from error
    info = transcript.get("info") if is_record(transcript) else None
    if not is_record(transcript) or not is_record(info):
        raise ReplayError("Transcript must have info")
    levels = energy(read_mono(config.paths.render_dir / "lead.wav", SAMPLE_RATE))
    words = fit_lines(spoken_tokens(transcript), lines=config.lyrics, levels=levels)
    transcript["words"] = words
    transcript["voice"] = [{"start": word["start"], "end": word["end"]} for word in words]
    info["duration"] = config.duration
    fitted = work / FIT_FILE
    fitted.write_text(json.dumps(transcript, ensure_ascii=False), encoding="utf-8")
    output = work / LAYOUT_DIR
    shutil.rmtree(output, ignore_errors=True)
    output.mkdir(parents=True)
    command = (str(config.captions.binary), "--relayout", str(fitted), str(output / LAYOUT_BASE))
    run_tool(command, env=_app_environment(config), cwd=work)
    print("\n".join(f"{w['start']:7.3f} {w['end']:7.3f} {w['text']}" for w in words))
