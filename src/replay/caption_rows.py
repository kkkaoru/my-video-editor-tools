"""Align a caption plan's text to one left edge per row, clear of the speaker's icon.

A plan's titles can each carry their own centred anchor, so consecutive captions start at
different x, and a centred block wide enough reaches into the speaker's icon: the text then
covers the icon, or starts on the icon's own left edge. This module rewrites only the geometry
(anchor, alignment) so that every caption beside one icon box starts at the same x, the icon's
right edge plus a gap; times, text, pages and sizes are untouched.

    python -m replay.caption_rows PLAN... [--gap PX] [--dry-run]

``--dry-run`` prints what would move. A plan without icons, or a title whose block cannot fit
right of its icon, is left as it is and reported.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from replay import caption_plan, caption_revision
from replay.caption_plan import integer, real, rows
from replay.core import ReplayError
from replay.recordings import record

VERSION = 1
# The room a caption keeps beside its speaker's icon, in canvas pixels.
GAP = 12.0


def icon_box(title: dict[str, object], plan: dict[str, object]) -> list[int] | None:
    """The icon box drawn beside ``title``: its speaker's span over the title's start, else the
    speaker's own box when that speaker draws an icon on every frame."""
    speaker = title.get("speaker")
    if not isinstance(speaker, str):
        return None
    spans = plan.get(caption_plan.ICON_SPANS)
    if isinstance(spans, list):
        for span in rows(spans, caption_plan.ICON_SPANS):
            if span["speaker"] == speaker and integer(span["startFrame"], "startFrame") <= integer(
                title["startFrame"], "startFrame"
            ) < integer(span["endFrame"], "endFrame"):
                return caption_plan.icon_box(span["box"])
        return None
    for item in rows(plan.get("speakers", []), "speakers"):
        if item["id"] == speaker and item.get(caption_plan.ICON_BOX) is not None:
            return caption_plan.icon_box(item[caption_plan.ICON_BOX])
    return None


def estimated_width(title: dict[str, object], style: dict[str, object]) -> float:
    """The widest line in canvas pixels: 0.6 em per ASCII character, 0.5 per half-width form,
    1 em per other, plus the rim on both sides (`CaptionPlacement.estimatedBlockWidth`)."""
    size = real(style["fontSize"], "fontSize")
    rim = real(style["rim"], "rim")
    widest = max(
        (
            sum(
                0.6 if character.isascii() else 0.5 if "\uff61" <= character <= "\uffdc" else 1.0
                for character in line
            )
            for line in str(title["text"]).split("\n")
        ),
        default=0.0,
    )
    return widest * size + 2 * (rim + 2)


def aligned(
    plan: dict[str, object], gap: float = GAP, out: list[str] | None = None
) -> dict[str, object]:
    """``plan`` with every caption beside an icon starting at that icon's right edge plus
    ``gap``: one anchor per row, and left-aligned lines so the anchor is the text's own edge."""
    width = integer(plan["width"], "width")
    style = record(plan["style"])
    titles: list[dict[str, object]] = []
    for title in rows(plan["titles"], "titles"):
        box = icon_box(title, plan)
        if box is None:
            titles.append(title)
            continue
        left = float(box[0] + box[2]) + gap
        own = estimated_width(title, record(title.get("style", style)))
        if left + own > width:
            if out is not None:
                out.append(
                    f"{Path(str(plan['movie'])).stem}: {title['text']!r} is wider than the room "
                    f"beside its icon ({own:.0f} px at x {left:.0f}); left as it is"
                )
            titles.append(title)
            continue
        titles.append({
            **title,
            "x": round(left - width / 2, 3),
            "alignment": "left",
        })  # fmt: skip
    return caption_plan.validate({**plan, "titles": titles})


def fix(
    path: Path, *, gap: float = GAP, dry_run: bool = False, out: list[str] | None = None
) -> str:
    """Align ``path``'s captions and write the plan back; ``dry_run`` only reports."""
    plan = caption_plan.validate(json.loads(path.read_text(encoding="utf-8")))
    fixed = aligned(plan, gap, out)
    before = rows(plan["titles"], "titles")
    after = rows(fixed["titles"], "titles")
    moved = sum(
        old["x"] != new["x"] or old.get("alignment") != new.get("alignment")
        for old, new in zip(before, after, strict=True)
    )
    if not dry_run and moved:
        caption_revision.replace(path, json.dumps(fixed, ensure_ascii=False, indent=1) + "\n")
    return f"{path}: {len(after)} captions, {moved} aligned{' (dry run)' if dry_run else ''}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--gap", type=float, default=GAP)
    parser.add_argument("--dry-run", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.gap < 0:
        raise ReplayError("The gap beside an icon cannot be negative")
    notes: list[str] = []
    for path in arguments.paths:
        print(fix(path, gap=arguments.gap, dry_run=arguments.dry_run, out=notes))
    for note in notes:
        print(note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
