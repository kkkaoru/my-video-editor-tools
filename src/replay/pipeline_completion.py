"""Publish a recording pipeline's movie as a dated delivery and assess it quickly.

The recording pipeline runs every stage as a step with a receipt (``recording_steps`` and
``recording_caption_steps``). This backend of ``edit_completion`` judges the five required stages
from those receipts and a few fast technical checks of the published movie, in minutes:

- ``bgm_removal``: the separation step pinned its plan and voice; the movie has one audio stream
  as long as its video. A recording whose editing intent keeps its music (``deliveryAudio``,
  ``replay.caption_layout``) passes only when compose and finish both recorded delivering that
  original mix with the intent's reason; the index names the exemption (``declaredIntents``);
- ``silence_cut``: the cut-plan step passed and the movie holds exactly the planned frames;
- ``source_caption_mask``: the cleanup step passed, every chunk of the cleanup has an accepted
  receipt, and the composition used the cleaned source; or the source's 240-frame profile survey
  is verified again (``caption_absence.verify``) to carry no caption band;
- ``transcription``: the sidecar SRT holds one cue per displayed caption, in order, with only
  its newly spoken text (``transcript``);
- ``dynamic_captions``: every caption was placed; the caption plan beside the movie
  (``replay.caption_plan``, drawn live by the viewers since 2026-11-03) is valid, is this
  movie's (its name and frames) and shows every displayed caption the SRT was written from, in
  order (``caption_plan.chain_failure``); and the whole movie decodes without errors
  (``replay.movie_decode``: split at a keyframe and counted against the probe's packets when that
  is safe, else one pass). A delivery published before the plan existed (its evidence pins the
  ``caption-render`` step that burned its captions) passes with a rendered caption part instead.

Receipts are local evidence, not attestations; ``qualityApproved`` stays false.
"""

import argparse
import difflib
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from replay import caption_absence, caption_edits, caption_plan, caption_revision, movie_decode
from replay.core import ReplayError
from replay.delivery_output_names import delivery_stem
from replay.edit_completion import REQUIRED_STAGES, load_config
from replay.recordings import record

BACKEND = "recording-pipeline-v1"
INDEX_NAME = "pipeline-evidence.json"
RATE = 30
STEP_NAMES = (
    "clocks", "separation", "cleanup-bootstrap", "cleanup", "asr", "yolo-track",
    "cut-plan", "paging", "placement", "caption-parts", "compose", "finish",
)  # fmt: skip
LEGACY_RENDER = "caption-render"  # the step that burned captions before the caption plan
EDITS_SUFFIX = ".caption-edits.json"  # a viewer's saved corrections, beside the delivery


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1 << 24):
            digest.update(block)
    return digest.hexdigest()


def read(path: Path) -> dict[str, object]:
    return record(json.loads(path.read_text(encoding="utf-8")))


def srt_time(frame: int) -> str:
    milliseconds = frame * 1000 // RATE
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, milliseconds = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def chains(candidate: Path) -> list[tuple[str, int, int, str]]:
    """Each growing chain of placed cues: its final text, frames and first cue's carried words.

    A cue that starts on the frame the previous one ends, at the same origin, and extends its
    text is the same caption revealing more words (``motion_reveal_stages``).
    """
    rows = read(candidate).get("candidates")
    if not isinstance(rows, list) or not rows:
        raise ReplayError("The placement candidate has no cues")
    shown: list[tuple[str, int, int, float, float, str]] = []
    for raw in rows:
        item = record(raw)
        cue = record(item["cue"])
        text = str(cue["text"])
        start = round(float(str(cue["start"])) * RATE)
        end = round(float(str(cue["end"])) * RATE)
        x, y = float(str(item["x"])), float(str(item["y"]))
        if shown:
            last = shown[-1]
            grows = start == last[2] and (x, y) == (last[3], last[4])
            if grows and len(text) > len(last[0]) and text.startswith(last[0]):
                shown[-1] = (text, last[1], end, x, y, last[5])
                continue
        shown.append((text, start, end, x, y, str(cue.get("carried", ""))))
    return [(text, start, end, carried) for text, start, end, _, _, carried in shown]


def displayed(candidate: Path) -> list[tuple[str, int, int]]:
    """Displayed captions: each growing chain of placed cues as its final, full text and frames."""
    return [(text, start, end) for text, start, end, _ in chains(candidate)]


def transcript(candidate: Path) -> list[tuple[str, int, int]]:
    """The SRT's captions: each displayed caption with only its newly spoken text.

    A page that leads with the replaced page's last words (paging's ``carried``) shows again what
    the previous caption ended with; the SRT already holds that. Measured against what was shown,
    not against ``carried``: a replaced page's last stage too short for a frame never showed its
    words, and a page growing on after a frame's gap shows all of the previous caption again
    (replay-7705784453142645510: 「全て」 then 「全て進め!お前は」 carrying 「全て進め!」
    lost 「進め!」, and 「人気」 then 「ありがとう!人気ア」 carrying 「ありがとう!」 repeated
    「人気」). A word a cut split in two pages is one caption here.
    """
    captions: list[tuple[str, int, int]] = []
    before = ""
    for text, start, end, carried in chains(candidate):
        flat = text.replace("\n", "")
        words = spoken(text, flat[: overlap(before, flat)] if carried else "")
        if captions and caption_revision.joins(
            captions[-1][0], words, start - captions[-1][2], RATE
        ):
            captions[-1] = (captions[-1][0] + words, captions[-1][1], end)
        else:
            captions.append((words, start, end))
        before = flat
    return captions


def overlap(before: str, flat: str) -> int:
    """How much of ``flat``'s lead, short of all of it, ``before`` ended with."""
    return next((size for size in range(len(flat) - 1, 0, -1) if before.endswith(flat[:size])), 0)


def spoken(text: str, carried: str) -> str:
    """``text`` without its leading ``carried`` words (compared without line breaks)."""
    flat = text.replace("\n", "")
    if not carried:
        return text
    if len(flat) <= len(carried) or not flat.startswith(carried):
        raise ReplayError("A caption's carried words do not lead its text")
    position, remaining = 0, len(carried)
    while remaining:
        remaining -= text[position] != "\n"
        position += 1
    return text[position:].lstrip()  # a line may end in the space a word led with (eWgX, 11-03)


def records(value: object) -> list[dict[str, object]]:
    return [record(row) for row in value] if isinstance(value, list) else []


def saved_edits(movie: Path) -> list[dict[str, object]]:
    """The saved caption edits for this delivery: its own, else the newest earlier revision's."""
    beside = movie.with_name(f"{movie.stem}{EDITS_SUFFIX}")
    earlier = beside if beside.is_file() else earlier_edits(movie)
    return records(read(earlier).get("titles")) if earlier is not None else []


def earlier_edits(movie: Path) -> Path | None:
    """The newest other revision's saved edits of this delivery's stem, if any."""
    parents = movie.parents
    if len(parents) < 4 or parents[2].name != "revisions":
        return None
    beside = movie.with_name(f"{movie.stem}{EDITS_SUFFIX}")
    others = sorted(
        (path for path in (parents[3] / "revisions").glob(f"*/delivery/*{EDITS_SUFFIX}")
         if path.with_name(path.name.replace(EDITS_SUFFIX, ".mp4")).stem == movie.stem
         and path != beside), key=lambda path: path.stat().st_mtime, reverse=True)  # fmt: skip
    return others[0] if others else None


def carried_edits(movie: Path, plan: dict[str, object]) -> list[dict[str, object]]:
    """This movie's saved edits, keyed to ``plan`` and written beside it for the viewers.

    A viewer saves its corrections beside the delivery it was made on; a reprocessed revision
    re-pages the same speech at other frames (2026-11-24: the corrections to
    ``youtube-FeR-drWHf4c`` were missing from its new revision), so they are keyed to this plan's
    titles by their words before anything draws them.
    """
    beside = movie.with_name(f"{movie.stem}{EDITS_SUFFIX}")
    if beside.is_file():
        return records(read(beside).get("titles"))
    earlier = earlier_edits(movie)
    if earlier is None:
        return []
    moved, unmatched = caption_edits.carried(read(earlier), plan)
    if unmatched:
        print(f"not carried, no single plan title says it: {unmatched}", file=sys.stderr)
    beside.write_text(
        json.dumps({"version": 1, **moved}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return records(moved.get("titles"))


def plan_srt(plan: dict[str, object], edits: Sequence[dict[str, object]]) -> str:
    """The SRT of the captions a viewer draws from ``plan``: one block per page, edits applied.

    Keyed by the page's start frame, then by its words: an edit names the page it corrected.
    A page split into parts draws those parts; a removed page is left out.
    """
    pages = [
        (str(title.get("text", "")), caption_plan.integer(title["startFrame"], "startFrame"),
         caption_plan.integer(title["endFrame"], "endFrame"))
        for title in records(plan.get("titles"))
    ]  # fmt: skip
    for edit in edits:
        frame = edit.get("startFrame")
        hit = next((index for index, (_, start, _) in enumerate(pages) if start == frame), None)
        if hit is None:
            said = caption_edits.keyed(edit.get("text", ""))
            scores = sorted(
                ((difflib.SequenceMatcher(None, said, caption_edits.keyed(text)).ratio(), index)
                 for index, (text, _, _) in enumerate(pages)),
                key=lambda item: -item[0],
            )  # fmt: skip
            hit = scores[0][1] if scores and scores[0][0] >= caption_edits.THRESHOLD else None
        if hit is None:
            continue
        text, start, end = pages[hit]
        if edit.get("removed"):
            pages[hit] = ("", start, end)
        elif edit.get("parts"):
            parts = "\n".join(str(record(part).get("text", "")) for part in records(edit["parts"]))
            pages[hit] = (parts, start, end)
        elif edit.get("newText") is not None:
            pages[hit] = (str(edit["newText"]), start, end)
        else:
            pages[hit] = (text, start, end)
    return srt([page for page in pages if page[0]])


def write_sidecar(movie: Path, plan: dict[str, object], edits: Sequence[dict[str, object]]) -> Path:
    """Write the drawn captions' SRT beside ``movie`` and pin it in the revision's evidence."""
    sidecar = movie.with_suffix(".srt")
    sidecar.write_text(plan_srt(plan, edits), encoding="utf-8")
    index = movie.parent.parent / "metadata" / INDEX_NAME
    if index.is_file():
        value = read(index)
        value["srt"] = pin(sidecar)
        index.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    return sidecar


def drawn_srt(movie: Path, captions: Sequence[tuple[str, int, int]]) -> str:
    """The SRT beside ``movie``: the drawn plan's pages with its saved edits, else the spoken."""
    path = movie.with_name(f"{movie.stem}{caption_plan.SUFFIX}")
    if path.is_file():
        plan = read(path)
        if plan.get("burned") is False and records(plan.get("titles")):
            return plan_srt(plan, saved_edits(movie))
    return srt(captions)


def srt(captions: Sequence[tuple[str, int, int]]) -> str:
    blocks = [
        f"{number}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n"
        for number, (text, start, end) in enumerate(captions, start=1)
    ]
    return "\n".join(blocks)


def pin(path: Path) -> dict[str, object]:
    return {"path": str(path), "sha256": sha256(path), "bytes": path.stat().st_size}


def publish(
    root: Path,
    *,
    movie: Path,
    steps: Path,
    candidate: Path,
    revision: str,
    plan_from: Path | None = None,
) -> tuple[Path, Path]:
    """Link the movie into the recording's storage revision, write its SRT and evidence index.

    ``plan_from`` names the movie whose caption plan and saved edits draw the SRT when the plan
    is not beside the new revision's movie yet (a republished master carries it afterwards).
    """
    config = load_config(root)
    if config.storage_root is None:
        raise ReplayError("Bind the recording's storage root first")
    stem = delivery_stem(config.source, root.name)
    revision_root = config.storage_root / "revisions" / revision
    delivery = revision_root / "delivery" / f"{stem}.mp4"
    delivery.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    (revision_root / "metadata").mkdir(mode=0o700, exist_ok=True)
    if not delivery.exists():
        os.link(movie, delivery)
    if not delivery.samefile(movie):
        raise ReplayError(f"{delivery} exists and is not the pipeline's movie")
    sidecar = delivery.with_suffix(".srt")
    if not sidecar.exists():
        # The drawn pages when a plan is already beside the movie, else the spoken words.
        sidecar.write_text(
            drawn_srt(plan_from or delivery, transcript(candidate)), encoding="utf-8"
        )
    index = revision_root / "metadata" / INDEX_NAME
    value = {
        "version": 1,
        "backend": BACKEND,
        "recording": root.name,
        "configurationSHA256": sha256(root / "edit-config.json"),
        "source": str(config.source),
        "movie": pin(delivery),
        "srt": pin(sidecar),
        "candidate": pin(candidate),
        # Only a receipt that exists is pinned: ``caption-parts`` feeds ``caption-plan``, which
        # runs after publish, so requiring it here stopped every publish (user, 2026-12-05).
        "steps": {
            name: pin(steps / f"{name}.json")
            for name in (*STEP_NAMES, LEGACY_RENDER)
            if (steps / f"{name}.json").is_file()
        },
        "qualityApproved": False,
    }
    music = declared_music({name: read(steps / f"{name}.json") for name in ("compose", "finish")})
    if music is not None:
        value["declaredIntents"] = {"bgm_removal": music}
    index.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    return delivery, index


def probe(movie: Path, ffprobe: str) -> dict[str, object]:
    out = subprocess.run(
        [ffprobe, "-v", "error", "-count_packets", "-show_entries",
         "stream=codec_type,nb_read_packets,duration", "-of", "json", str(movie)],
        capture_output=True, text=True, check=True, timeout=1800,
    ).stdout  # fmt: skip
    return record(json.loads(out))


def outputs(receipt: dict[str, object]) -> dict[str, object]:
    return record(receipt.get("outputs"))


def mask_failure(cleanup: dict[str, object]) -> str | None:
    """Every cleanup chunk accepted, or a source verified again to carry no caption band."""
    if "captionFree" in cleanup:
        return caption_absence.verify(record(cleanup["captionFree"]))
    description = read(Path(str(record(cleanup["description"])["path"])))
    work = Path(str(description["work"]))
    receipts = sorted((work / "state").glob("chunk-*/chunk-receipt.json"))
    chunks = len(list((work / "configs").glob("chunk-*.json")))
    accepted = [r for r in receipts if read(r).get("accepted")]
    if not receipts or len(accepted) != chunks:
        return f"{len(accepted)} of {chunks} cleanup chunks accepted"
    return None


def declared_music(steps: dict[str, dict[str, object]]) -> dict[str, object] | None:
    """The recorded intent to deliver the original mix (music kept), or None for the voice.

    Raises unless compose and finish agree on it and it records why the music is kept.
    """
    finished, composed = outputs(steps["finish"]), outputs(steps["compose"])
    if "deliveryAudio" not in finished and "deliveryAudio" not in composed:
        return None
    declared = record(finished.get("deliveryAudio"))
    reason = declared.get("intent")
    if (
        declared != composed.get("deliveryAudio")
        or declared.get("source") != "original-mix"
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        raise ReplayError("compose and finish disagree on the declared delivered audio")
    return {"source": declared["source"], "intent": reason}


def caption_failure(
    steps: dict[str, dict[str, object]], movie: Path, candidate: Path, frames: int
) -> str | None:
    """Why the movie's captions fail: its caption plan, or a legacy burned render without one."""
    path = movie.with_name(f"{movie.stem}{caption_plan.SUFFIX}")
    if not path.is_file():
        if LEGACY_RENDER in steps and outputs(steps[LEGACY_RENDER]).get("parts"):
            return None
        return "no caption plan beside the movie"
    try:
        plan = caption_plan.validate(read(path))
    except ReplayError as error:
        return f"the caption plan is invalid: {error}"
    if plan["movie"] != movie.name or plan["frames"] != frames:
        return "the caption plan is not this movie's"
    # An upgraded plan drawn live shows the spoken words alone; a burned one, the rendered pages.
    if plan["burned"] is False and caption_plan.REVISION_KEY in plan:
        return caption_revision.words_failure(
            plan, "".join(item[0] for item in transcript(candidate))
        )
    return caption_plan.chain_failure(plan, displayed(candidate))


def stage_failures(index: dict[str, object], *, ffmpeg: str, ffprobe: str) -> dict[str, str]:
    """The failed stages with their reason; an empty mapping means all five passed."""
    steps = {name: read(Path(str(record(pinned)["path"])))
             for name, pinned in record(index["steps"]).items()}  # fmt: skip
    movie = Path(str(record(index["movie"])["path"]))
    failures: dict[str, str] = {}
    listed = probe(movie, ffprobe).get("streams")
    streams = [record(s) for s in listed] if isinstance(listed, list) else []
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    cut_rows = read(Path(str(record(outputs(steps["cut-plan"])["cuts"])["path"]))).get("cuts")
    planned = sum(
        int(str(record(row)["source_end_frame"])) - int(str(record(row)["source_start_frame"]))
        for row in (cut_rows if isinstance(cut_rows, list) else [])
    )
    try:
        music = declared_music(steps)
    except ReplayError as error:
        music, failures["bgm_removal"] = None, str(error)
    if music != record(index.get("declaredIntents", {})).get("bgm_removal"):
        failures["bgm_removal"] = "the index does not name the declared music intent"
    if not record(outputs(steps["separation"])).get("vocals") or len(audio) != 1 or len(video) != 1:
        failures["bgm_removal"] = "no pinned separated voice or not exactly one audio stream"
    elif abs(float(str(audio[0]["duration"])) - float(str(video[0]["duration"]))) > 1 / RATE:
        failures["bgm_removal"] = "audio and video lengths differ"
    if not video or int(str(video[0]["nb_read_packets"])) != planned:
        failures["silence_cut"] = f"movie frames differ from the {planned} planned frames"
    mask = mask_failure(outputs(steps["cleanup"]))
    if mask is not None:
        failures["source_caption_mask"] = mask
    captions = transcript(Path(str(record(index["candidate"])["path"])))
    sidecar = Path(str(record(index["srt"])["path"]))
    drawn = drawn_srt(movie, captions)
    if not sidecar.is_file() or sidecar.read_text(encoding="utf-8") != drawn:
        failures["transcription"] = "the SRT sidecar differs from the displayed captions"
    placement = outputs(steps["placement"])
    frames = int(str(video[0]["nb_read_packets"])) if video else 0
    shown = caption_failure(steps, movie, Path(str(record(index["candidate"])["path"])), frames)
    if placement.get("failedRuns") != 0:
        failures["dynamic_captions"] = "some captions were not placed"
    elif shown is not None:
        failures["dynamic_captions"] = shown
    elif not movie_decode.decodes(movie, ffmpeg=ffmpeg, ffprobe=ffprobe, frames=frames):
        failures["dynamic_captions"] = "the movie does not decode cleanly"
    return failures


def assess(index_path: Path, *, delivery: Path, root: Path) -> dict[str, str]:
    """Edit-completion failures for a pipeline delivery (empty when complete)."""
    index = read(index_path)
    try:
        if index.get("version") != 1 or index.get("backend") != BACKEND:
            raise ReplayError("Unsupported pipeline evidence")
        if index.get("recording") != root.name:
            raise ReplayError("Pipeline evidence names another recording")
        if index.get("configurationSHA256") != sha256(root / "edit-config.json"):
            raise ReplayError("The edit configuration changed after publication")
        movie = record(index["movie"])
        if not delivery.samefile(Path(str(movie["path"]))):
            raise ReplayError("The evidence names another movie")
        if delivery.stat().st_size != movie["bytes"]:
            raise ReplayError("The movie changed after publication")
        for pinned in (index["srt"], index["candidate"], *record(index["steps"]).values()):
            entry = record(pinned)
            if sha256(Path(str(entry["path"]))) != entry["sha256"]:
                raise ReplayError(f"{entry['path']} changed after publication")
    except (ReplayError, OSError, KeyError, ValueError) as error:
        return dict.fromkeys(REQUIRED_STAGES, f"Invalid pipeline evidence: {error}")
    return stage_failures(index, ffmpeg="ffmpeg", ffprobe="ffprobe")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    published = commands.add_parser("publish")
    for name in ("root", "movie", "steps", "candidate"):
        published.add_argument(name, type=Path)
    published.add_argument("--revision", required=True)
    args = parser.parse_args(argv)
    delivery, index = publish(
        args.root, movie=args.movie, steps=args.steps, candidate=args.candidate,
        revision=args.revision,
    )  # fmt: skip
    print(json.dumps({"delivery": str(delivery), "index": str(index)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
