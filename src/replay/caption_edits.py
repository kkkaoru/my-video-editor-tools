"""Carry a delivery's saved caption edits onto the plan a new revision built.

An edit names a plan title by its start frame, speaker and text (``CaptionEdits.matches``), so a
reprocessed revision loses every saved correction: the new paging splits the same speech at other
frames (2026-11-24: the user's corrections to ``youtube-FeR-drWHf4c`` were not in the new
revision). This keys each edit to the title of the new plan that says the same words — or, when the
new paging spread that speech over several titles, to each of them, carrying the correction into
the words it corrects — and reports the ones no title says, so nothing is dropped without a name.
"""

import argparse
import difflib
import itertools
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

THRESHOLD = 0.9
# Titles one edit may be spread over: a re-page splits a line in two, rarely in four.
MAX_WINDOW = 4
# How closely a title's words must match the stretch of the edit they are taken to be.
SPAN_THRESHOLD = 0.5
_PUNCTUATION = str.maketrans("", "", " \t\n、。,.!?！？・…")


def keyed(text: object) -> str:
    """The text with what a re-run may add or drop: breaks, spaces and punctuation."""
    return str(text).translate(_PUNCTUATION)


def folded(text: object) -> str:
    """`keyed`, with katakana read as hiragana: a re-run may write either for the same word."""
    return "".join(chr(ord(char) - 0x60) if "ァ" <= char <= "ヶ" else char for char in keyed(text))


def carried(
    edits: dict[str, Any], plan: dict[str, Any], *, threshold: float = THRESHOLD
) -> tuple[dict[str, Any], list[str]]:
    """`edits` keyed to `plan`'s titles by their words, and the edit texts that named none."""
    titles = plan.get("titles") or []
    kept: list[dict[str, Any]] = []
    unmatched: list[str] = []
    for edit in edits.get("titles") or []:
        said = str(edit.get("text", ""))
        if edit.get("parts"):
            unmatched.append(said)  # a split names frames of its own, not one title's
            continue
        title = keyed_title(said, titles, threshold)
        if title is not None:
            kept.append(keyed_edit(edit, title))
            continue
        if tied(said, titles, threshold):
            unmatched.append(said)  # two titles say it: which one was corrected is unknown
            continue
        spread = spread_edits(edit, titles, threshold)
        if spread is None:
            unmatched.append(said)
            continue
        kept.extend(spread)
    return {**edits, "titles": kept}, unmatched


def scores_of(said: str, titles: Sequence[Any]) -> list[tuple[float, Any]]:
    """Each title's closeness to `said`, the closest first."""
    return sorted(
        (
            (
                difflib.SequenceMatcher(None, keyed(said), keyed(title.get("text", ""))).ratio(),
                title,
            )
            for title in titles
        ),
        key=lambda item: -item[0],
    )  # fmt: skip


def keyed_title(said: str, titles: Sequence[Any], threshold: float) -> Any | None:
    """The one title of `titles` that says `said`, or None when none or several do."""
    scores = scores_of(said, titles)
    if not scores or scores[0][0] < threshold:
        return None
    if len(scores) > 1 and scores[1][0] == scores[0][0]:
        return None
    return scores[0][1]


def tied(said: str, titles: Sequence[Any], threshold: float) -> bool:
    """Whether two titles each say `said` as well: not a re-page, so not carried either."""
    scores = scores_of(said, titles)
    return len(scores) > 1 and scores[0][0] >= threshold and scores[1][0] == scores[0][0]


def keyed_edit(edit: dict[str, Any], title: Any) -> dict[str, Any]:
    """`edit` naming `title`: its start frame, speaker and text, its own corrections kept."""
    moved = {name: value for name, value in edit.items() if value is not None}
    moved.update(startFrame=title.get("startFrame"), text=title.get("text"))
    if title.get("speaker") is None:
        moved.pop("speaker", None)
    else:
        moved["speaker"] = title["speaker"]
    return moved


def spread_edits(
    edit: dict[str, Any], titles: Sequence[Any], threshold: float
) -> list[dict[str, Any]] | None:
    """`edit` carried into the consecutive titles that together say it, else None.

    The new paging split the corrected speech over several titles (2026-11-24: one corrected title
    of ``youtube-FeR-drWHf4c`` became two), so each title that says part of it gets the words the
    viewer corrected, its own other words kept.
    """
    if any(edit.get(name) is not None for name in ("dx", "dy", "newSpeaker")):
        return None  # a move or a re-speaking belongs to one title, not to a stretch of them
    window = spread_window(str(edit.get("text", "")), titles, threshold)
    if window is None:
        return None
    if edit.get("removed"):
        return [keyed_edit({"removed": True}, title) for title in window]
    said, new = str(edit.get("text", "")), edit.get("newText")
    if not isinstance(new, str) or not new:
        return None
    moved = spliced(said, new, [str(title.get("text", "")) for title in window])
    if moved is None:
        return None
    return [
        keyed_edit({"newText": text}, title)
        for title, text in zip(window, moved, strict=True)
        if text is not None
    ]


def spread_window(said: str, titles: Sequence[Any], threshold: float) -> list[Any] | None:
    """The consecutive titles that together say `said`, or None when none or several do.

    The window may say more than the edit (the new paging kept words the old one dropped), so it is
    scored by how much of the edit it says, then by how few words it says besides.
    """
    said_key = folded(said)
    if not said_key:
        return None
    keys = [folded(title.get("text", "")) for title in titles]
    best: tuple[tuple[float, int], int, int] | None = None
    ties = 0
    for start in range(len(titles)):
        joined = keys[start]
        for end in range(start + 1, min(start + MAX_WINDOW, len(titles))):
            joined += keys[end]
            matched = sum(
                block.size
                for block in difflib.SequenceMatcher(None, said_key, joined).get_matching_blocks()
            )
            score = (round(matched / len(said_key), 6), -(len(joined) - matched))
            if best is None or score > best[0]:
                best, ties = (score, start, end + 1), 0
            elif score == best[0] and (start, end + 1) != (best[1], best[2]):
                ties += 1
    if best is None or ties or best[0][0] < threshold:
        return None
    return list(titles[best[1] : best[2]])


def spliced(said: str, new: str, texts: Sequence[str]) -> list[str | None] | None:
    """`texts` with `said`'s words replaced by `new`, one text per title; None if unplaceable.

    The words of `said` sit in one stretch of the window (the new paging may say more before and
    after them); that stretch becomes `new`, cut at the same page breaks the new paging has, so each
    title keeps its own other words and its own lines.
    """
    window = "".join(texts)
    blocks = [
        block
        for block in difflib.SequenceMatcher(None, said, window).get_matching_blocks()
        if block.size
    ]
    if not blocks:
        return None
    start, end = blocks[0].b, blocks[-1].b + blocks[-1].size
    if difflib.SequenceMatcher(None, keyed(said), keyed(window[start:end])).ratio() < (
        SPAN_THRESHOLD
    ):
        return None
    cuts = [start]
    for boundary in itertools.accumulate(len(text) for text in texts[:-1]):
        if start < boundary < end:
            cuts.append(boundary)
    cuts.append(end)
    words = [0]
    for cut in cuts[1:-1]:
        words.append(new_index(said, new, said_index(blocks, cut, len(said))))
    words.append(len(new))
    moved: list[str | None] = []
    offset = 0
    for text in texts:
        page_start, page_end = offset, offset + len(text)
        offset = page_end
        low, high = max(page_start, start), min(page_end, end)
        if low >= high:
            moved.append(None)
            continue
        segment = max(0, sum(1 for cut in cuts if cut <= low) - 1)
        replacement = new[words[segment] : words[segment + 1]]
        if segment > 0:
            replacement = replacement.lstrip("\n")
        if segment < len(words) - 2:
            replacement = replacement.rstrip("\n")
        rebuilt = window[page_start:low] + replacement + window[high:page_end]
        moved.append(None if rebuilt == text else rebuilt)
    return moved


def said_index(blocks: Sequence[difflib.Match], cut: int, size: int) -> int:
    """`said`'s place for `cut` of the window, read from the words both texts share."""
    for block in blocks:
        if block.b <= cut < block.b + block.size:
            return block.a + (cut - block.b)
    later = next((block for block in blocks if block.b > cut), None)
    return later.a if later is not None else size


def new_index(said: str, new: str, index: int) -> int:
    """`new`'s place for `index` of `said`, read from the words both texts share."""
    for tag, said_start, said_end, new_start, _new_end in difflib.SequenceMatcher(
        None, said, new
    ).get_opcodes():
        if tag == "equal" and said_start <= index <= said_end:
            return new_start + (index - said_start)
        if said_start <= index < said_end:
            return new_start
    return len(new)


def following(
    titles: Sequence[dict[str, Any]], *, stacking_unassigned: bool = True
) -> list[dict[str, Any]]:
    """``CaptionEdits.yieldSameSpeaker``: the earlier caption of one speaker ends where a later one
    starts, so a split part never runs into that speaker's next caption, and one left with no
    frames is dropped. Unassigned captions may overlap only where the plan stacks them (version 2);
    a version-1 plan holds one at a time, so an edit retimed over its neighbour is trimmed.
    """

    def key(title: dict[str, Any]) -> object | None:
        speaker = title.get("speaker")
        return speaker if speaker is not None else (None if stacking_unassigned else "")

    result: list[dict[str, Any]] = []
    ends: dict[object, int] = {}
    for title in titles:
        speaker = key(title)
        if speaker is None:
            result.append(title)
            continue
        start = int(str(title["startFrame"]))
        index = next(
            (number for number in range(len(result) - 1, -1, -1) if key(result[number]) == speaker),
            None,
        )
        end = ends.get(speaker)
        if end is not None and start < end and index is not None:
            previous = result[index]
            if start > int(str(previous["startFrame"])):
                result[index] = {**previous, "endFrame": start}
                ends[speaker] = start
            else:
                result.pop(index)
        result.append(title)
        ends[speaker] = max(ends.get(speaker) or 0, int(str(title["endFrame"])))
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("edits", type=Path, help="the saved caption edits to carry")
    parser.add_argument("plan", type=Path, help="the caption plan of the new revision")
    parser.add_argument("--out", type=Path, help="where to write them (default: beside the plan)")
    parser.add_argument("--threshold", type=float, default=THRESHOLD)
    given = parser.parse_args(argv)
    edits = json.loads(given.edits.read_text(encoding="utf-8"))
    plan = json.loads(given.plan.read_text(encoding="utf-8"))
    moved, unmatched = carried(edits, plan, threshold=given.threshold)
    out = given.out or given.plan.with_name(
        given.plan.name.replace(".captions.json", ".caption-edits.json")
    )
    out.write_text(json.dumps(moved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{out}: {len(moved['titles'])} of {len(edits.get('titles') or [])} edits carried")
    for said in unmatched:
        print(f"not carried, no plan title says it: {said!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
