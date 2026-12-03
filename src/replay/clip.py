"""A clip cut from a delivery, with its captions moved onto the clip's clock.

A clip is a list of delivery ranges joined by dips through black. Everything the delivery's
viewer draws is carried over, never re-inferred and never burned in:

- ``.captions.json``: the delivery plan's titles and icon spans, moved onto the clip clock;
- ``.caption-edits.json``: the live stand-in image and countdown, moved the same way;
- ``.srt``: the same titles as plain text, for anything that reads subtitles;
- the images those files name, copied beside the clip;
- ``.clip.json``: the ranges and options, so the clip can be rebuilt exactly.

    python -m replay.clip build DELIVERY-MOVIE RANGE [RANGE ...] --out DIR
        [--dip 0.5] [--stand-in IMAGE --stand-in-window START-END]
        [--countdown IMAGE [IMAGE ...] --countdown-window START-END]

``RANGE`` and the windows are delivery times, ``HH:MM:SS.mmm-HH:MM:SS.mmm``.
"""

import argparse
import json
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from replay import caption_edits
from replay.core import ReplayError

PLAN_SUFFIX = ".captions.json"
EDITS_SUFFIX = ".caption-edits.json"
LAYOUT_SUFFIX = ".caption-layout.json"
RECORD_SUFFIX = ".clip.json"


@dataclass(frozen=True)
class Span:
    """A delivery range, in seconds."""

    start: float
    end: float

    @classmethod
    def parse(cls, text: str) -> "Span":
        try:
            start, end = (part.strip() for part in text.split("-", 1))
        except ValueError as error:
            raise ReplayError(f"range {text!r} is not START-END") from error
        span = cls(_seconds(start), _seconds(end))
        if span.end <= span.start:
            raise ReplayError(f"range {text!r} ends before it starts")
        return span


def _seconds(text: str) -> float:
    """``HH:MM:SS.mmm`` or plain seconds."""
    parts = text.split(":")
    if len(parts) > 3:
        raise ReplayError(f"time {text!r} is not HH:MM:SS.mmm")
    value = 0.0
    for part in parts:
        value = value * 60 + float(part)
    return value


HOLD = 1.0


@dataclass(frozen=True)
class Timeline:
    """Where each delivery range lands in the clip, and the dips that join them."""

    ranges: tuple[Span, ...]
    rate: int
    dip: float
    hold: float = HOLD
    holds: tuple[float, ...] | None = None

    def __post_init__(self) -> None:
        if not self.ranges:
            raise ReplayError("a clip needs at least one range")
        if self.rate <= 0:
            raise ReplayError("rate must be positive")
        if self.dip < 0 or (len(self.ranges) > 1 and self.dip == 0):
            raise ReplayError("a clip of several ranges needs a positive dip")
        if self.hold < 0 or any(gap < 0 for gap in self.gap_holds):
            raise ReplayError("the black hold cannot be negative")
        if self.holds is not None and len(self.holds) != max(0, len(self.ranges) - 1):
            raise ReplayError("one hold is needed per join")

    @property
    def gap_holds(self) -> tuple[float, ...]:
        """Seconds the screen stays off before each later range. Zero keeps that join lit."""
        if self.holds is not None:
            return self.holds
        return tuple(self.hold for _ in self.ranges[:-1])

    @property
    def offsets(self) -> tuple[float, ...]:
        """Clip seconds where each range starts, after the screen has been off."""
        found = [0.0]
        for span, gap in zip(self.ranges, self.gap_holds, strict=False):
            found.append(found[-1] + (span.end - span.start) + gap)
        return tuple(found)

    @property
    def length(self) -> float:
        return self.offsets[-1] + self.ranges[-1].end - self.ranges[-1].start

    @property
    def frames(self) -> int:
        return round(self.length * self.rate)

    def locate(self, seconds: float) -> tuple[int, int] | None:
        """(clip frame, range index) for a delivery time, or None outside every range."""
        for index, span in enumerate(self.ranges):
            if span.start <= seconds < span.end:
                return round((self.offsets[index] + seconds - span.start) * self.rate), index
        return None

    def clamp(self, seconds: float, index: int) -> int:
        """The clip frame for a delivery time, held inside range `index`."""
        span = self.ranges[index]
        held = min(max(seconds, span.start), span.end)
        return round((self.offsets[index] + held - span.start) * self.rate)


def move_plan(plan: dict[str, Any], timeline: Timeline) -> dict[str, Any]:
    """`plan` with every title and icon span on the clip clock."""
    titles = [
        moved
        for title in plan.get("titles") or []
        for moved in _placements(title, timeline, graphemes=True)
    ]
    spans = [
        moved
        for span in plan.get("iconSpans") or []
        for moved in _placements(span, timeline, graphemes=False)
    ]
    moved_plan = dict(plan)
    moved_plan["titles"] = titles
    moved_plan["iconSpans"] = spans
    moved_plan["frames"] = timeline.frames
    moved_plan["rate"] = timeline.rate
    moved_plan["burned"] = False
    return moved_plan


def _placement(
    item: dict[str, Any], timeline: Timeline, index: int, graphemes: bool
) -> dict[str, Any] | None:
    """`item` on one clip range's clock, if it overlaps that range."""
    if "startFrame" not in item or "endFrame" not in item:
        return None
    start_at = item["startFrame"] / timeline.rate
    end_at = item["endFrame"] / timeline.rate
    span = timeline.ranges[index]
    if end_at <= span.start or start_at >= span.end:
        return None
    start = timeline.clamp(start_at, index)
    end = timeline.clamp(end_at, index)
    if end <= start:
        return None
    moved = dict(item)
    moved["startFrame"] = start
    moved["endFrame"] = end
    if graphemes and "graphemeFrames" in item:
        moved["graphemeFrames"] = [
            min(max(timeline.clamp(frame / timeline.rate, index), start), end - 1)
            for frame in item["graphemeFrames"]
        ]
    return moved


def _placements(item: dict[str, Any], timeline: Timeline, graphemes: bool) -> list[dict[str, Any]]:
    """`item` on the clip clock, once per range it overlaps. A lead-in keeps its own copy."""
    return [
        moved
        for index in range(len(timeline.ranges))
        if (moved := _placement(item, timeline, index, graphemes)) is not None
    ]


def _move(item: dict[str, Any], timeline: Timeline, graphemes: bool) -> dict[str, Any] | None:
    """The first clip placement of `item`, or None when it misses every range."""
    found = _placements(item, timeline, graphemes)
    return found[0] if found else None


def _move_edit_parts(
    edit: dict[str, Any], timeline: Timeline, index: int
) -> list[dict[str, Any]] | None:
    """Move a title edit's split captions onto one clip range's clock."""
    parts = edit.get("parts")
    if not isinstance(parts, list):
        return None
    return [
        moved for part in parts if (moved := _placement(part, timeline, index, False)) is not None
    ]


def _move_title_edits(
    edits: Sequence[dict[str, Any]], timeline: Timeline, source_titles: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Move title edits by their source title, retaining the edit's identity on the clip clock."""
    found = []
    for edit in edits:
        source = next(
            (
                title
                for title in source_titles
                if title.get("startFrame") == edit.get("startFrame")
                and title.get("speaker") == edit.get("speaker")
                and str(title.get("text", "")).replace("\n", "")
                == str(edit.get("text", "")).replace("\n", "")
            ),
            None,
        )
        for index, span in enumerate(timeline.ranges):
            placement = _placement(source, timeline, index, False) if source is not None else None
            if placement is None and source is None:
                frame = edit.get("startFrame", -1) / timeline.rate
                if span.start <= frame < span.end:
                    placement = {"startFrame": timeline.clamp(frame, index)}
            if placement is None:
                continue
            moved = dict(edit)
            moved["startFrame"] = placement["startFrame"]
            parts = _move_edit_parts(edit, timeline, index)
            if parts is not None:
                moved["parts"] = parts
            found.append(moved)
    return found


def move_edits(
    edits: dict[str, Any],
    timeline: Timeline,
    source_titles: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """`edits` with its stand-in windows and countdown on the clip clock."""
    moved = dict(edits)
    moved["titles"] = _move_title_edits(edits.get("titles") or [], timeline, source_titles)
    moved["added"] = [
        found
        for found in (_move(item, timeline, graphemes=True) for item in edits.get("added") or [])
        if found is not None
    ]
    windows = []
    for window in edits.get("standIn") or []:
        found = _move(window, timeline, graphemes=False)
        if found is not None:
            windows.append(found)
    moved["standIn"] = windows
    countdown = edits.get("countdown")
    moved["countdown"] = _move(countdown, timeline, graphemes=False) if countdown else None
    return moved


def srt(titles: Sequence[dict[str, Any]], rate: int) -> str:
    """The titles as SubRip, one cue each, in frame order."""
    cues = []
    for number, title in enumerate(sorted(titles, key=lambda t: t["startFrame"]), start=1):
        cues.append(
            f"{number}\n{_stamp(title['startFrame'], rate)} --> "
            f"{_stamp(title['endFrame'], rate)}\n{title['text']}\n"
        )
    return "\n".join(cues)


def _stamp(frame: int, rate: int) -> str:
    millis = round(frame * 1000 / rate)
    hours, minutes = millis // 3600000, millis // 60000 % 60
    return f"{hours:02}:{minutes:02}:{millis // 1000 % 60:02},{millis % 1000:03}"


def read_srt(text: str) -> list[dict[str, Any]]:
    """Cues as ``{start, end, text}`` in delivery seconds."""
    cues = []
    for block in text.strip().split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) < 2 or "-->" not in lines[1]:
            continue
        start, _, end = lines[1].partition("-->")
        spoken = "\n".join(lines[2:])
        cue: dict[str, Any] = {
            "start": _seconds(start.strip().replace(",", ".")),
            "end": _seconds(end.strip().replace(",", ".")),
            "text": spoken,
        }
        # A delivery transcript names the speaker in front: "[middle] 痛いよ".
        if spoken.startswith("[") and "]" in spoken:
            speaker, _, rest = spoken.partition("]")
            cue["speaker"] = speaker[1:]
            cue["text"] = rest.strip()
        cues.append(cue)
    return cues


def cues_as_titles(cues: Sequence[dict[str, Any]], timeline: Timeline) -> list[dict[str, Any]]:
    """The transcript on the clip clock, one title per cue that any range covers."""
    found = []
    for cue in cues:
        for window in windows(timeline, Span(cue["start"], cue["end"])):
            found.append(
                {
                    "text": cue["text"],
                    **window,
                    "graphemeFrames": [window["startFrame"]] * len(cue["text"]),
                }
            )
    return found


def merged(titles: list[dict[str, Any]], cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`titles` plus a title for every cue no title already shows, styled like the nearest."""
    for cue in cues:
        # A title that already covers the whole cue is enough; a partial one gives way, so a
        # cue the plan only partly shows is not half lost.
        if any(
            t["startFrame"] <= cue["startFrame"] and t["endFrame"] >= cue["endFrame"]
            for t in titles
        ):
            continue
        nearest = min(titles, key=lambda t: abs(t["startFrame"] - cue["startFrame"]), default={})
        # A title starting inside the cue is part of it, not a second caption.
        titles = [t for t in titles if not (cue["startFrame"] <= t["startFrame"] < cue["endFrame"])]
        added: dict[str, Any] = {
            key: nearest[key] for key in ("x", "y", "style", "speaker") if key in nearest
        }
        titles.append({**added, **cue})
    return sorted(titles, key=lambda t: t["startFrame"])


def _unbroken(text: str) -> str:
    return text.replace("\n", "")


def apply_corrections(plan: dict[str, Any], edits: dict[str, Any]) -> dict[str, Any]:
    """The plan with the human caption edits applied, so a clip shows those words."""
    keyed = {
        (edit.get("startFrame"), edit.get("speaker"), _unbroken(str(edit.get("text", "")))): edit
        for edit in edits.get("titles") or []
    }
    speakers = plan.get("speakers") or []
    lanes = {speaker["id"]: speaker.get("laneX", 0.0) for speaker in speakers}
    rows: dict[str, float] = {}
    for title in plan.get("titles") or []:
        speaker = title.get("speaker")
        if speaker and speaker not in rows:
            rows[speaker] = float(title.get("y", 0.0))
    corrected: list[dict[str, Any]] = []
    for title in plan.get("titles") or []:
        edit = keyed.get(
            (title.get("startFrame"), title.get("speaker"), _unbroken(str(title.get("text", ""))))
        )
        if edit and edit.get("removed"):
            continue
        if edit and edit.get("parts"):
            corrected.extend(_part_title(part, title, lanes, rows) for part in edit["parts"])
            continue
        item = dict(title)
        if edit and edit.get("newText"):
            item["text"] = edit["newText"]
            item["graphemeFrames"] = [item["startFrame"]] * len(edit["newText"])
        if edit and edit.get("newSpeaker"):
            item["speaker"] = edit["newSpeaker"]
            if edit["newSpeaker"] in lanes:
                item["x"] = lanes[edit["newSpeaker"]]
            if edit["newSpeaker"] in rows:
                item["y"] = rows[edit["newSpeaker"]]
        corrected.append(item)
    added_edits = {
        (edit.get("startFrame"), _unbroken(str(edit.get("text", "")))): edit
        for edit in edits.get("titles") or []
    }
    # A lane's anchor alignment is the plan's, not the insertion's: a centred insert would
    # slide into the icon drawn beside its caption row.
    alignments: dict[str, Any] = {}
    for title in plan.get("titles") or []:
        if "alignment" in title:
            alignments.setdefault(str(title.get("speaker")), title["alignment"])
    fallback = next(iter(alignments.values()), None)
    taken = {(title.get("speaker"), title["startFrame"]) for title in corrected}
    for added in edits.get("added") or []:
        speaker = added.get("speaker")
        # An inserted caption is edited like any other: by its start and its words.
        own = added_edits.get((added["startFrame"], _unbroken(added["text"])))
        text = (own or {}).get("newText") or added["text"]
        if own and own.get("newSpeaker"):
            speaker = own["newSpeaker"]
        if (speaker, added["startFrame"]) in taken:
            continue
        corrected.append(
            {
                "text": text,
                "startFrame": added["startFrame"],
                "endFrame": added["endFrame"],
                "x": lanes.get(speaker, 0.0),
                "y": rows.get(speaker, 0.0),
                "graphemeFrames": [added["startFrame"]] * len(text),
                **(
                    {"alignment": alignments.get(str(speaker)) or fallback}
                    if alignments.get(str(speaker)) or fallback
                    else {}
                ),
                **({"speaker": speaker} if speaker else {}),
            }
        )
    updated = dict(plan)
    # An edit that retimes or splits a caption must not leave it running into the same speaker's
    # next one: the plan refuses that, and the viewer would draw both (`CaptionEdits.applied`).
    ordered = sorted(corrected, key=lambda title: int(title["startFrame"]))
    updated["titles"] = caption_edits.following(
        ordered, stacking_unassigned=int(plan.get("version", 1)) > 1
    )
    return updated


def _part_title(
    part: dict[str, Any], source: dict[str, Any], lanes: dict[str, float], rows: dict[str, float]
) -> dict[str, Any]:
    speaker = part.get("speaker") or source.get("speaker")
    speaker_id = speaker if isinstance(speaker, str) else None
    title = {
        "text": part["text"],
        "startFrame": part["startFrame"],
        "endFrame": part["endFrame"],
        "x": lanes.get(speaker_id or "", source.get("x", 0.0)),
        "y": rows.get(speaker_id or "", source.get("y", 0.0)),
        "graphemeFrames": [part["startFrame"]] * len(part["text"]),
    }
    if speaker:
        title["speaker"] = speaker
    if "alignment" in source:
        title["alignment"] = source["alignment"]
    return title


def icon_spans(
    titles: Sequence[dict[str, Any]],
    speakers: Sequence[dict[str, Any]],
    source: Sequence[dict[str, Any]] = (),
    icons: dict[str, dict[str, Any]] | None = None,
    *,
    source_titles: Sequence[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Build icon spans for the edited titles, keeping each icon beside its caption row."""
    boxes = {speaker["id"]: speaker["iconBox"] for speaker in speakers if speaker.get("iconBox")}
    icons = icons or {}
    result: list[dict[str, Any]] = []
    open_span: dict[str, int] = {}
    for title in sorted(titles, key=lambda t: (t["startFrame"], t["endFrame"])):
        speaker = title.get("speaker")
        if not speaker:
            continue
        source_title = min(
            (item for item in source_titles if item.get("speaker") == speaker),
            key=lambda item: (
                0 if item["startFrame"] <= title["startFrame"] < item["endFrame"] else 1,
                abs(item["startFrame"] - title["startFrame"]),
            ),
            default=None,
        )
        row_frame = source_title["startFrame"] if source_title is not None else title["startFrame"]
        row = next(
            (
                span
                for span in source
                if span.get("speaker") == speaker
                and span["startFrame"] <= row_frame < span["endFrame"]
            ),
            None,
        )
        box = row["box"] if row is not None else boxes.get(speaker)
        if box is None:
            continue
        dx = (
            0
            if source_title is None
            else round(title.get("x", source_title.get("x", 0)) - source_title.get("x", 0))
        )
        dy = (
            0
            if source_title is None
            else round(
                source_title.get("y", title.get("y", 0)) - title.get("y", source_title.get("y", 0))
            )
        )
        icon = icons.get(speaker, {})
        placed = [
            max(0, box[0] + dx + icon.get("dx", 0)),
            max(0, box[1] + dy + icon.get("dy", 0)),
            max(1, round(box[2] * icon.get("scale", 1))),
            max(1, round(box[3] * icon.get("scale", 1))),
        ]
        if (
            speaker in open_span
            and result[open_span[speaker]]["endFrame"] == title["startFrame"]
            and result[open_span[speaker]]["box"] == placed
        ):
            result[open_span[speaker]]["endFrame"] = title["endFrame"]
            continue
        result.append(
            {
                "speaker": speaker,
                "box": placed,
                "startFrame": title["startFrame"],
                "endFrame": title["endFrame"],
            }
        )
        open_span[speaker] = len(result) - 1
    return result


def spoken_in_turn(titles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`titles` in order with one speaker's captions never overlapping: a plan is refused
    otherwise, and a refused plan draws nothing at all."""
    kept: list[dict[str, Any]] = []
    for title in sorted(titles, key=lambda t: (t["startFrame"], t["endFrame"])):
        previous = kept[-1] if kept and kept[-1].get("speaker") == title.get("speaker") else None
        if previous is not None and title["startFrame"] < previous["endFrame"]:
            if title["startFrame"] <= previous["startFrame"]:
                continue
            previous["endFrame"] = title["startFrame"]
            previous["graphemeFrames"] = [
                min(frame, title["startFrame"] - 1) for frame in previous.get("graphemeFrames", [])
            ]
        kept.append(title)
    return kept


def ffmpeg_command(
    movie: Path,
    timeline: Timeline,
    out: Path,
    size: tuple[int, int] = (1080, 1920),
    audio_rate: int = 44100,
) -> list[str]:
    """The ffmpeg call that cuts `movie` into `out`: fades to black, holds, fades in."""
    rate = str(timeline.rate)
    count = len(timeline.ranges)
    args = ["ffmpeg", "-n"]
    # One input per range, seeked before it: decoding the whole movie per range is minutes
    # of work for a clip of seconds.
    for span in timeline.ranges:
        args += [
            "-ss",
            f"{span.start:.3f}",
            "-t",
            f"{span.end - span.start:.3f}",
            "-i",
            str(movie),
        ]
    # A solid black input only for a join that turns the screen off. A zero hold is a cut.
    gaps = timeline.gap_holds
    for gap in gaps:
        if gap <= 0:
            continue
        args += [
            "-f",
            "lavfi",
            "-t",
            f"{gap:.3f}",
            "-i",
            f"color=c=black:s={size[0]}x{size[1]}:r={timeline.rate}",
            "-f",
            "lavfi",
            "-t",
            f"{gap:.3f}",
            "-i",
            f"anullsrc=r={audio_rate}:cl=stereo",
        ]
    chain: list[str] = []
    for index, span in enumerate(timeline.ranges):
        duration = span.end - span.start
        fade = min(timeline.dip, duration / 2)
        video = "setpts=PTS-STARTPTS"
        sound = "asetpts=PTS-STARTPTS"
        if index > 0 and gaps[index - 1] > 0:
            video += f",fade=t=in:st=0:d={fade:.3f}"
            sound += f",afade=t=in:st=0:d={fade:.3f}"
        if index < count - 1 and gaps[index] > 0:
            video += f",fade=t=out:st={duration - fade:.3f}:d={fade:.3f}"
            sound += f",afade=t=out:st={duration - fade:.3f}:d={fade:.3f}"
        chain.append(f"[{index}:v]{video}[v{index}]")
        chain.append(f"[{index}:a]{sound}[a{index}]")
    parts = []
    black = count
    for index in range(count):
        parts.append(f"[v{index}][a{index}]")
        if index < count - 1 and gaps[index] > 0:
            parts.append(f"[{black}:v][{black + 1}:a]")
            black += 2
    chain.append(
        "".join(parts) + f"concat=n={count + sum(gap > 0 for gap in gaps)}:v=1:a=1[vout][aout]"
    )
    return [
        *args,
        "-filter_complex",
        ";".join(chain),
        "-map",
        "[vout]",
        "-map",
        "[aout]",
        "-r",
        rate,
        "-c:v",
        "libx264",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(out),
    ]


def build(
    movie: Path,
    ranges: Sequence[Span],
    out_dir: Path,
    dip: float,
    stand_in: tuple[Path, Span] | None = None,
    countdown: tuple[Sequence[Path], Span] | None = None,
    name: str | None = None,
    holds: Sequence[float] | None = None,
    replace: bool = False,
) -> Path:
    """Cut `movie` into `out_dir` with its plan, edits, subtitles and images beside it."""
    plan_path = movie.with_name(movie.stem + PLAN_SUFFIX)
    if not plan_path.is_file():
        raise ReplayError(f"{movie} has no caption plan ({plan_path.name})")
    stem = name or f"{movie.stem}-clip"
    if Path(stem).name != stem:
        raise ReplayError("clip name must be a file name")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{stem}.mp4"
    existing = [
        path
        for path in (
            out,
            out_dir / f"{stem}{PLAN_SUFFIX}",
            out_dir / f"{stem}{EDITS_SUFFIX}",
            out_dir / f"{stem}.srt",
            out_dir / f"{stem}{RECORD_SUFFIX}",
        )
        if path.exists() or path.is_symlink()
    ]
    if existing and not replace:
        raise ReplayError(f"refusing to overwrite existing clip file {existing[0]}")
    for path in existing:
        path.unlink()
    timeline = Timeline(
        tuple(ranges), _rate(movie), dip, holds=None if holds is None else tuple(holds)
    )
    size, audio_rate = _picture(movie) if len(ranges) > 1 else ((1080, 1920), 44100)
    subprocess.run(ffmpeg_command(movie, timeline, out, size, audio_rate), check=True)

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    source_moved = move_plan(plan, timeline)
    edits_path = movie.with_name(movie.stem + EDITS_SUFFIX)
    edits = json.loads(edits_path.read_text(encoding="utf-8")) if edits_path.is_file() else {}
    plan = apply_corrections(plan, edits)
    moved = move_plan(plan, timeline)
    for speaker in moved.get("speakers") or []:
        icon = speaker.get("icon")
        if not icon:
            continue
        name = f"{stem}.speaker-{speaker['id']}.png"
        shutil.copyfile(movie.parent / icon, out_dir / name)
        speaker["icon"] = name
    # The human edits are already in the titles. Do not merge the transcript over them.
    moved["titles"] = spoken_in_turn(moved["titles"])
    # The delivery's own icon spans keep their times and boxes; an edited speaker takes its own.
    moved["iconSpans"] = icon_spans(
        moved["titles"],
        moved.get("speakers") or [],
        source_moved.get("iconSpans") or [],
        icons=edits.get("icons") or {},
        source_titles=source_moved.get("titles") or [],
    )
    # The viewer refuses a plan whose movie name is not this file, and then draws nothing.
    moved["movie"] = out.name
    # The plan must measure exactly like the movie that was written, or nothing is drawn.
    moved["frames"] = round(_duration(out) * timeline.rate)
    moved["rate"] = timeline.rate
    for span in moved.get("iconSpans") or []:
        span["endFrame"] = min(span["endFrame"], moved["frames"])
    moved["iconSpans"] = [
        s for s in moved.get("iconSpans") or [] if s["startFrame"] < s["endFrame"]
    ]
    (out_dir / f"{stem}{PLAN_SUFFIX}").write_text(
        json.dumps(moved, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (out_dir / f"{stem}.srt").write_text(srt(moved["titles"], timeline.rate), encoding="utf-8")

    moved_edits = move_edits(edits, timeline, plan.get("titles") or [])
    # The human corrections are already baked into the plan's titles above. Leaving them in
    # the edits would apply them twice: the viewer applies edits on load, so an inserted
    # caption would appear twice and overlap itself, refusing the whole plan.
    moved_edits["titles"] = []
    moved_edits["added"] = []
    if stand_in is not None:
        moved_edits["standIn"] = windows(timeline, stand_in[1])
        shutil.copyfile(stand_in[0], out_dir / f"{stem}.caption-stand-in.png")
    if countdown is not None:
        names = []
        for number, image in enumerate(countdown[0], start=1):
            name = f"{stem}.countdown-{number}.png"
            shutil.copyfile(image, out_dir / name)
            names.append(name)
        # A lead-in repeats footage that appears again later; the countdown belongs to that
        # later pass, not the opening.
        moved_edits["countdown"] = {**placed_window(timeline, countdown[1]), "images": names}
    logo = (moved_edits.get("logo") or {}).get("image")
    if logo:
        shutil.copyfile(movie.parent / logo, out_dir / logo)
    for suffix in (LAYOUT_SUFFIX,):
        beside = movie.with_name(movie.stem + suffix)
        if beside.is_file():
            shutil.copyfile(beside, out_dir / f"{stem}{suffix}")
    (out_dir / f"{stem}{EDITS_SUFFIX}").write_text(
        json.dumps(moved_edits, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / f"{stem}{RECORD_SUFFIX}").write_text(
        json.dumps(
            {
                "version": 1,
                "movie": str(movie),
                "rate": timeline.rate,
                "dip": dip,
                "hold": timeline.hold,
                "holds": list(timeline.gap_holds),
                "ranges": [[span.start, span.end] for span in ranges],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return out


def placed_window(timeline: Timeline, span: Span) -> dict[str, int]:
    """Where `span` is drawn. A lead-in that repeats later footage is not the place."""
    found = windows(timeline, span)
    if not found:
        raise ReplayError(f"{span.start}-{span.end} is outside every range")
    return found[-1]


def windows(timeline: Timeline, span: Span) -> list[dict[str, int]]:
    """`span` as one clip window per delivery range it covers."""
    found = []
    for index, piece in enumerate(timeline.ranges):
        start = max(span.start, piece.start)
        end = min(span.end, piece.end)
        if end <= start:
            continue
        found.append(
            {"startFrame": timeline.clamp(start, index), "endFrame": timeline.clamp(end, index)}
        )
    return found


def _picture(movie: Path) -> tuple[tuple[int, int], int]:
    """Width, height and audio rate, so the black hold matches the movie."""
    found = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=width,height,sample_rate",
            "-of",
            "default=nw=1",
            str(movie),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    values = dict(line.split("=", 1) for line in found.splitlines() if "=" in line)
    return (int(values["width"]), int(values["height"])), int(values["sample_rate"])


def _duration(movie: Path) -> float:
    return float(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(movie),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )


def _rate(movie: Path) -> int:
    found = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate",
            "-of",
            "default=nw=1:nk=1",
            str(movie),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    # A movie with a data stream lists its video stream twice: its rate is the first line.
    found = found.splitlines()[0]
    numerator, _, denominator = found.partition("/")
    return round(float(numerator) / float(denominator or 1))


def _holds(joins: int, lit: Sequence[int]) -> tuple[float, ...] | None:
    """One hold per join; a listed join (1-based) stays lit."""
    if not lit:
        return None
    holds = [HOLD] * joins
    for number in lit:
        if number < 1 or number > joins:
            raise ReplayError(f"join {number} is not between the ranges")
        holds[number - 1] = 0.0
    return tuple(holds)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    cut = sub.add_parser("build", help="cut a clip from a delivery")
    cut.add_argument("movie", type=Path)
    cut.add_argument("ranges", nargs="+", type=Span.parse)
    cut.add_argument("--out", type=Path, required=True)
    cut.add_argument("--dip", type=float, default=0.5, help="seconds of black between ranges")
    cut.add_argument(
        "--no-blackout",
        type=int,
        action="append",
        default=[],
        help="1-based join that cuts without turning the screen off",
    )
    cut.add_argument(
        "--name", help="output stem, e.g. <JST>_JST_<folder name>-review for the viewers"
    )
    cut.add_argument("--replace", action="store_true", help="rebuild over an existing clip")
    cut.add_argument("--stand-in", type=Path, help="image shown where no caption is")
    cut.add_argument("--stand-in-window", type=Span.parse, help="delivery range for it")
    cut.add_argument("--countdown", type=Path, nargs="+", help="images, first shown first")
    cut.add_argument("--countdown-window", type=Span.parse, help="delivery range for them")
    args = parser.parse_args(argv)
    try:
        if (args.stand_in is None) != (args.stand_in_window is None):
            raise ReplayError("--stand-in and --stand-in-window go together")
        if (args.countdown is None) != (args.countdown_window is None):
            raise ReplayError("--countdown and --countdown-window go together")
        out = build(
            args.movie,
            args.ranges,
            args.out,
            args.dip,
            (args.stand_in, args.stand_in_window) if args.stand_in else None,
            (args.countdown, args.countdown_window) if args.countdown else None,
            args.name,
            _holds(len(args.ranges) - 1, args.no_blackout),
            args.replace,
        )
    except ReplayError as error:
        parser.error(str(error))
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
