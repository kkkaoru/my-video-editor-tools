"""Measured absence of burned-in source captions, for a source whose cleanup profile finds none.

A recording whose stacked layout leaves its captions out of the picture (``video_config.stack``)
needs no survey: what a survey could find there is the text the picture keeps, such as a game's
dialogue, which is not to be removed. Its summary records that layout, which ``verify`` compares
with the recording's configuration again.

The cleanup bootstrap refuses a blanket mask when its profile OCR sees no variable Japanese
subtitle band. That sparse profile alone is not proof. Here the same profile OCR and the same
verifier (``replay_cleanup_plan.verify_profile``) run on a copy of the bootstrap request that
samples at least ``MINIMUM_FRAMES`` evenly spaced frames; only that verifier's own no-band refusal
yields a summary. The summary binds the request and the OCR outputs by hash. ``verify`` checks
those hashes and reads the pinned observations again through the current band learner (not the
producer code pins, which later unrelated edits change, nor the source file, which disk relief may
have taken off the disk: none of this reads its bytes), so the gate never trusts the verdict.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path

from replay import replay_cleanup_plan as plan
from replay import subtitle_cleanup_workflow as cleanup
from replay import video_config
from replay.core import ReplayError
from replay.edit_completion import NO_CAPTION_BAND
from replay.recordings import record
from replay.subtitle_profile import learn_subtitle_bands

MINIMUM_FRAMES = 120
SURVEY_SAMPLES = 240
NO_BANDS = "No variable Japanese subtitle bands"
# The reason the delivery gate accepts for an uncaptioned source.
REASON = NO_CAPTION_BAND
CROPPED = "source-captions-left-out-by-the-layout"
KEPT = "source-captions-kept-by-choice"


def pin(path: Path) -> dict[str, str]:
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def no_band(request: Path, output: Path) -> bool:
    """True only when the verified profile at ``output`` is refused for want of a caption band."""
    try:
        plan.verify_profile(request, output)
    except (OSError, ValueError) as error:
        return str(error).startswith(NO_BANDS)
    return False


def band_free(request: Path, output: Path) -> bool:
    """The surveyed observations, read again on their own clock, hold no caption band."""
    job = plan.load(request, stored=True)
    profile = output / "profile"
    frames, _ = cleanup.collector_frames(
        profile / "inputs.json", profile / "complete.json", job.data
    )
    if tuple(frame.requested_time for frame in frames) != job.times:
        return False
    try:
        learn_subtitle_bands(frames)
    except ValueError as error:
        return str(error).startswith(NO_BANDS)
    return False


def survey_request(request: Path, destination: Path, samples: int = SURVEY_SAMPLES) -> Path:
    """Copy the bootstrap request with ``samples`` profile frames (never fewer than it had)."""
    data = record(json.loads(request.read_text(encoding="utf-8")))
    data["profileSamples"] = max(samples, int(str(data.get("profileSamples", 0))))
    destination.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return destination


def summary(
    request: Path, output: Path, *, verified: Callable[[Path, Path], bool] = no_band
) -> dict[str, object]:
    """The absence summary of a surveyed profile; refused unless it is thick and band-free."""
    job = plan.load(request, stored=True)
    frames = len(job.times)
    if frames < MINIMUM_FRAMES:
        raise ReplayError(f"The caption absence survey has {frames} frames, fewer than 120")
    if not verified(request, output):
        raise ReplayError("The survey did not verify a source without caption bands")
    profile = output / "profile"
    return {
        "version": 1,
        "reason": REASON,
        "sourceSHA256": job.source.sha256,
        "totalFrames": frames,
        "request": pin(request),
        "survey": str(output),
        "profileInputs": pin(profile / "inputs.json"),
        "profileComplete": pin(profile / "complete.json"),
    }


def left_out(edit_root: Path, root: Path) -> dict[str, str] | None:
    """The pinned summary of a layout that leaves the source's captions out; None without one."""
    present, orientation = video_config.setting(edit_root, "orientation")
    if not present or orientation in ("source", video_config.REFRAME):
        return None
    # A bust layout crops nothing away: her panel is cut out of the source and drawn over the
    # picture, so the source's captions are still in the delivery.
    if not isinstance(orientation, dict) or "stack" not in orientation:
        return None
    if not video_config.stack(orientation)[1]:
        return None
    summary_path = root / "summary.json"
    if not summary_path.exists():
        root.mkdir(mode=0o700, exist_ok=True)
        document = {"version": 1, "reason": CROPPED, "editRoot": str(edit_root),
                    "orientation": orientation}  # fmt: skip
        summary_path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    return pin(summary_path)


def layout_failure(recorded: Mapping[str, object]) -> str | None:
    try:
        loaded = video_config.load(Path(str(recorded.get("editRoot"))))
        current = record(loaded).get("orientation")
        left = video_config.stack(current)[1]
    except (OSError, ValueError, ReplayError) as error:
        return f"the layout does not leave the captions out ({error})"
    if current != recorded.get("orientation") or not left:
        return "the layout that leaves the captions out changed"
    return None


def kept(edit_root: Path, root: Path) -> dict[str, str] | None:
    """The pinned summary of a recording whose caption removal is switched off; None otherwise.

    The intake lets a recording keep its source captions (``video-config.json``
    ``cleanup.sourceCaptions: false``). Such a recording needs no survey and no mask: the cleanup
    composes the source unchanged, and the delivery gate accepts the recorded choice only while
    the configuration still makes it.
    """
    present, cleanup = video_config.setting(edit_root, "cleanup")
    if not present or not isinstance(cleanup, dict) or cleanup.get("sourceCaptions") is not False:
        return None
    summary_path = root / "summary.json"
    if not summary_path.exists():
        root.mkdir(mode=0o700, exist_ok=True)
        document = {"version": 1, "reason": KEPT, "editRoot": str(edit_root)}
        summary_path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    return pin(summary_path)


def choice_failure(recorded: Mapping[str, object]) -> str | None:
    """Why a recorded choice to keep the source captions no longer holds, or ``None``."""
    edit_root = Path(str(recorded.get("editRoot")))
    present, cleanup = video_config.setting(edit_root, "cleanup")
    if not present or not isinstance(cleanup, dict) or cleanup.get("sourceCaptions") is not False:
        return "the recording now removes its source captions"
    return None


def verify(pinned: Mapping[str, object]) -> str | None:
    """Why a pinned absence summary no longer holds, or ``None`` when the full check passes."""
    path = Path(str(pinned.get("path")))
    if not path.is_file() or pin(path) != pinned:
        return "the caption absence summary is missing or changed"
    recorded = record(json.loads(path.read_text(encoding="utf-8")))
    if recorded.get("reason") == CROPPED:
        return layout_failure(recorded)
    if recorded.get("reason") == KEPT:
        return choice_failure(recorded)
    request = Path(str(record(recorded.get("request")).get("path")))
    try:
        measured = summary(request, Path(str(recorded.get("survey"))), verified=band_free)
    except (OSError, ValueError, ReplayError) as error:
        return f"caption absence not verified ({error})"
    if measured != recorded:
        return "the caption absence summary differs from its survey"
    return None
