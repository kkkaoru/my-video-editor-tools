"""Give a delivery's caption plan its speakers, taking the look from another delivery.

``python -m replay.caption_speakers MOVIE --speaker NAME... --default NAME [--from DONOR_MOVIE]``
writes MOVIE's plan as version 2: one speaker per ``--speaker`` in lane order (left, middle,
right), the donor plan's style and each lane's colours and place, every title on the default
speaker, and the labels beside the movie. Who says what is separated afterwards in
TranscriptViewer, one caption at a time, so nothing here invents a speaker per line
(user, 2026-11-29).

The donor's icons, icon spans, layout and subtitle preset come with it: a preset replaces the plan's
style, so a movie whose donor names none has its own preset set aside beside it.
"""

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from replay import caption_layout_file, caption_plan, caption_safe_zone
from replay.caption_plan import SUFFIX, UNASSIGNED, read_json, rows
from replay.core import ReplayError, write_private_text
from replay.recordings import record
from replay.speaker_caption_plan import LANES, SPEAKERS_SUFFIX, speakers_json

EDITS_SUFFIX = ".caption-edits.json"
# The donor's caption-edit settings that name no frame and no word of its own.
SETTINGS = (
    "safeLeftPercent",
    "safeRightPercent",
    "safeTopPercent",
    "safeBottomPercent",
    "label",
    "typeOn",
)


def plan_path(movie: Path) -> Path:
    """The movie's caption plan, beside it."""
    return movie.with_name(f"{movie.stem}{SUFFIX}")


def preset_path(movie: Path) -> Path:
    """The movie's subtitle preset, beside it."""
    return movie.with_name(f"{movie.stem}{caption_plan.PRESET_SUFFIX}")


def edits_path(movie: Path) -> Path:
    """The movie's saved caption edits, beside it."""
    return movie.with_name(f"{movie.stem}{EDITS_SUFFIX}")


def named(value: Sequence[str]) -> tuple[str, ...]:
    """The speakers' names in lane order: 2 or 3, each its own."""
    table = tuple(name.strip() for name in value)
    if not 2 <= len(table) <= len(LANES):
        raise ReplayError(f"A multi-speaker delivery has 2 to {len(LANES)} speakers")
    if not all(table) or len(set(table)) != len(table):
        raise ReplayError("Each speaker has a name of its own")
    if UNASSIGNED in table:
        raise ReplayError(f"{UNASSIGNED!r} names the titles without a speaker")
    return table


def speakers(
    plan: dict[str, object], donor: dict[str, object] | None, names: Sequence[str]
) -> list[dict[str, object]]:
    """One speaker per name, in lane order, with the donor's colour and place when it has them."""
    style = record((donor or plan)["style"])
    lanes = rows(donor["speakers"], "speakers") if donor is not None and "speakers" in donor else []
    table = []
    for index, (lane, name) in enumerate(zip(LANES, names, strict=False)):
        given = lanes[index] if index < len(lanes) else {}
        table.append({
            "id": lane, "name": name,
            "colorTop": given.get("colorTop", style["gradientTop"]),
            "colorBottom": given.get("colorBottom", style["gradientBottom"]),
            "laneX": given.get("laneX", 0.0),
        })  # fmt: skip
    return table


def converted(
    plan: dict[str, object], donor: dict[str, object] | None, names: Sequence[str], default: str
) -> dict[str, object]:
    """``plan`` as version 2 with ``names`` as its speakers, the donor's look, on ``default``.

    A version-1 plan's titles never overlap, so they all fit the default speaker. A version-2 plan
    keeps the separation a human did: a title naming one of the speakers keeps it, and one naming a
    speaker the table lost goes back to unassigned rather than onto a speaker it may overlap.
    """
    plan = caption_plan.validate(plan)
    donor = None if donor is None else caption_plan.validate(donor)
    names = named(names)
    if default.strip() not in names:
        raise ReplayError("The default speaker is one of the speakers")
    table = speakers(plan, donor, names)
    ids = {item["id"] for item in table}
    chosen = next(item["id"] for item in table if item["name"] == default.strip())
    single = plan["version"] == caption_plan.VERSION
    titles: list[dict[str, object]] = []
    for title in rows(plan["titles"], "titles"):
        if not single and title.get("speaker") in ids | {None}:
            titles.append(title)
        elif single or "speaker" not in title:
            titles.append({**title, "speaker": chosen})
        else:
            titles.append({key: value for key, value in title.items() if key != "speaker"})
    # The donor's icons and icon spans are that movie's own frames, so only its look is copied.
    return caption_plan.validate(
        {
            **{
                key: value for key, value in plan.items() if key not in ("iconSpans", "iconsHidden")
            },
            "version": caption_plan.SPEAKERS_VERSION,
            "style": (donor or plan)["style"],
            "speakers": table,
            "titles": titles,
        }
    )


def margins(plan: dict[str, object]) -> tuple[float, float, float, float]:
    """The plan's safe margins (left, right, top, bottom) in canvas pixels."""
    width, height = int(str(plan["width"])), int(str(plan["height"]))
    left, right = caption_safe_zone.safe_zone(width, height)
    top, bottom = caption_safe_zone.safe_vertical(height)
    return (
        float(str(plan["safeLeft"])) if "safeLeft" in plan else float(left),
        float(str(plan["safeRight"])) if "safeRight" in plan else float(right),
        float(str(plan["safeTop"])) if "safeTop" in plan else float(top),
        float(str(plan["safeBottom"])) if "safeBottom" in plan else float(bottom),
    )


def beside_box(
    plan: dict[str, object],
    title: Mapping[str, object],
    at: Mapping[str, object],
    box: Sequence[float],
) -> list[int]:
    """The icon ``box`` beside the caption ``title`` placed at ``at``, inside the safe zone.

    The left is the plan's icon column and the top the row the caption was placed on, so every
    icon shares one x, follows its own caption's row and is never placed freely (user, 2026-12-01).
    """
    width, height = float(str(plan["width"])), float(str(plan["height"]))
    left, right, top, bottom = margins(plan)
    width_of_icon = float(box[2])
    x = max(left, min(caption_layout_file.icon_column(plan), width - right - width_of_icon))
    font = float(str(record(title.get("style", plan["style"]))["fontSize"]))
    start = (
        height / 2
        - float(str(at["y"]))
        - caption_layout_file.PADDING
        - caption_layout_file.EM_ASCENT * font
    )
    y = max(top, min(start, height - bottom - float(box[3])))
    return [round(x), round(y), round(width_of_icon), round(float(box[3]))]


def meets_caption(
    plan: dict[str, object],
    title: Mapping[str, object],
    at: Mapping[str, object],
    box: Sequence[float],
) -> bool:
    """Whether ``box`` shares a pixel with the caption ``title`` placed at ``at``.

    ``CaptionSpeakerIcons.meetsCaption``: an icon computed beside its caption never does, so a plan
    that says otherwise is refused rather than drawn overlapping (user, 2026-12-01).
    """
    block = caption_layout_file.estimated_block_width(
        title, record(title.get("style", plan["style"]))
    )
    centre = float(str(plan["width"])) / 2 + float(str(at.get("x", 0.0)))
    block_left = centre if at.get("alignment") == "left" else centre - block / 2
    return float(box[0]) + float(box[2]) > block_left


def spans_beside(
    plan: dict[str, object], placed: Sequence[dict[str, object]]
) -> list[dict[str, object]]:
    """One icon span per run of a speaker's captions, its box beside that run's own row.

    ``placed`` are those titles' resolved positions, so an icon follows the row its caption was
    moved to instead of the plan's own y; a plan whose captions move would otherwise leave its
    icons on one row (user, 2026-12-01). Each box is derived from that row and the safe zone, so
    no icon sits where a person dragged it.
    """
    titles = rows(plan["titles"], "titles")
    if len(placed) != len(titles):
        raise ReplayError("The placed titles are not the plan's own")
    boxes: dict[str, list[float]] = {}
    for item in rows(plan.get("speakers", []), "speakers"):
        box = item.get("iconBox")
        if isinstance(box, list):
            boxes[str(item["id"])] = [float(str(value)) for value in box]
    spans: list[dict[str, object]] = []
    last: dict[str, int] = {}
    for title, at in zip(titles, placed, strict=True):
        speaker = str(title.get("speaker") or "")
        box = boxes.get(speaker)
        if box is None:
            continue
        beside = beside_box(plan, title, at, box)
        index = last.get(speaker)
        if (
            index is not None
            and spans[index]["box"] == beside
            and spans[index]["endFrame"] == title["startFrame"]
        ):
            spans[index]["endFrame"] = title["endFrame"]
            continue
        spans.append({
            "speaker": speaker, "box": beside,
            "startFrame": title["startFrame"], "endFrame": title["endFrame"],
        })  # fmt: skip
        last[speaker] = len(spans) - 1
    return spans


def validate_beside(plan: dict[str, object], placed: Sequence[dict[str, object]]) -> None:
    """Refuse an icon span whose box is not the one its caption's row and safe zone give.

    A box dragged somewhere by hand is a free placement, so the plan is refused instead of
    drawing the icon away from its caption (user, 2026-12-01).
    """
    expected = {span["startFrame"]: span["box"] for span in spans_beside(plan, placed)}
    titles = rows(plan["titles"], "titles")
    for span in rows(plan.get("iconSpans") or [], "iconSpans"):
        box = expected.get(span["startFrame"])
        stored = span["box"]
        if box is None:
            raise ReplayError(
                f"The icon span at frame {span['startFrame']} is not beside its caption"
            )
        if not isinstance(stored, list):
            raise ReplayError(f"The icon span at frame {span['startFrame']} has no box")
        at = placed[titles.index(next(t for t in titles if t["startFrame"] == span["startFrame"]))]
        title = next(t for t in titles if t["startFrame"] == span["startFrame"])
        if meets_caption(plan, title, at, [float(str(v)) for v in stored]):
            raise ReplayError(
                f"The icon span at frame {span['startFrame']} overlaps its caption's words"
            )
        if [round(float(str(value))) for value in stored] != box:
            raise ReplayError(
                f"The icon span at frame {span['startFrame']} is not beside its caption"
                " in the safe zone"
            )


def write(movie: Path, plan: dict[str, object]) -> tuple[Path, Path]:
    """Write the plan and its speaker labels beside ``movie``."""
    target = plan_path(movie)
    write_private_text(
        target, json.dumps(caption_plan.validate(plan), ensure_ascii=False, indent=1) + "\n"
    )
    labels = movie.with_name(f"{movie.stem}{SPEAKERS_SUFFIX}")
    write_private_text(labels, json.dumps(speakers_json(plan), ensure_ascii=False, indent=1) + "\n")
    return target, labels


def copied(movie: Path, donor_movie: Path | None) -> list[Path]:
    """Copy the donor's layout, subtitle preset and edit settings beside ``movie``.

    A movie without a preset draws its plan's style, so when the donor names none the movie's own
    preset is kept beside it as ``.bak`` instead of colouring the copied look. The donor's edits
    name its own words and frames, so only the settings that name neither come with them.
    """
    if donor_movie is None:
        return []
    written = [caption_layout_file.write(caption_layout_file.read(donor_movie), movie)]
    theirs, mine = preset_path(donor_movie), preset_path(movie)
    if theirs.exists():
        write_private_text(mine, theirs.read_text(encoding="utf-8"))
        written.append(mine)
    elif mine.exists():
        mine.replace(mine.with_name(f"{mine.name}.bak"))
        written.append(mine.with_name(f"{mine.name}.bak"))
    settings = settings_copied(movie, donor_movie)
    return written if settings is None else [*written, settings]


def settings_copied(movie: Path, donor_movie: Path) -> Path | None:
    """Carry the donor's frame-independent edit settings into ``movie``'s own edits."""
    theirs, mine = edits_path(donor_movie), edits_path(movie)
    if not theirs.exists() or not mine.exists():
        return None
    donor, target = read_json(theirs), read_json(mine)
    merged = {**target, **{key: donor[key] for key in SETTINGS if key in donor}}
    if merged == target:
        return None
    write_private_text(mine, json.dumps(merged, ensure_ascii=False, indent=1) + "\n")
    return mine


def apply(
    movie: Path, names: Sequence[str], default: str, donor_movie: Path | None = None
) -> list[Path]:
    """Rewrite ``movie``'s caption files for ``names``' speakers, the look from ``donor_movie``."""
    donor = None if donor_movie is None else read_json(plan_path(donor_movie))
    written = list(write(movie, converted(read_json(plan_path(movie)), donor, names, default)))
    return [*written, *copied(movie, donor_movie)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("movie", type=Path)
    parser.add_argument("--speaker", action="append", required=True, metavar="NAME")
    parser.add_argument("--default", required=True, metavar="NAME")
    parser.add_argument("--from", dest="donor", type=Path, metavar="MOVIE")
    arguments = parser.parse_args(argv)
    for path in apply(arguments.movie, arguments.speaker, arguments.default, arguments.donor):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
