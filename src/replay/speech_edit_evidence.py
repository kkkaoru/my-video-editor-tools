"""The completion gate's check of a speech-edited delivery (``replay.speech_edit``) and what the
check reads: its evidence, the ``speechEdit`` intent and the SRT a caption plan makes. Apart from
the edit itself, so the gate's import closure stays small.
"""

import hashlib
import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from replay import caption_plan, caption_revision, movie_decode, video_config
from replay.core import ReplayError
from replay.edit_config import REQUIRED_STAGES
from replay.recordings import record

EVIDENCE = "speech-edit-evidence.json"


@dataclass(frozen=True, slots=True)
class Mute:
    """A span of the original recording to silence, and what is said there."""

    start: float
    end: float
    text: str


@dataclass(frozen=True, slots=True)
class Intent:
    """What ``speechEdit`` asks for."""

    cut: tuple[str, ...]
    omit: tuple[str, ...]
    replace: tuple[tuple[str, str], ...]
    mute: tuple[Mute, ...]


def intent(value: object) -> Intent | None:
    """The ``speechEdit`` setting (``video_config`` validates it), or None without one."""
    if value is None:
        return None
    data = video_config.speech_edit(value)
    pairs = [caption_plan.rows_of(pair) for pair in caption_plan.rows_of(data.get("replace", []))]
    mutes = [record(item) for item in caption_plan.rows_of(data.get("mute", []))]
    spans = [
        [float(str(second)) for second in caption_plan.rows_of(item["source"])] for item in mutes
    ]
    return Intent(
        cut=tuple(str(word) for word in caption_plan.rows_of(data.get("cut", []))),
        omit=tuple(str(word) for word in caption_plan.rows_of(data.get("omit", []))),
        replace=tuple((str(old), str(new)) for old, new in pairs),
        mute=tuple(
            Mute(start, end, str(item["text"]))
            for (start, end), item in zip(spans, mutes, strict=True)
        ),
    )


def recorded_intent(value: object) -> Intent:
    """The intent an evidence record names."""
    data = record(value)
    pairs = [caption_plan.rows_of(pair) for pair in caption_plan.rows_of(data["replace"])]
    mutes = [record(item) for item in caption_plan.rows_of(data["mute"])]
    return Intent(
        cut=tuple(map(str, caption_plan.rows_of(data["cut"]))),
        omit=tuple(map(str, caption_plan.rows_of(data["omit"]))),
        replace=tuple((str(old), str(new)) for old, new in pairs),
        mute=tuple(Mute(float(str(item["start"])), float(str(item["end"])), str(item["text"]))
                   for item in mutes),
    )  # fmt: skip


def srt(plan: dict[str, object]) -> str:
    """One cue per page, from its first grapheme to its end."""
    rate = caption_plan.integer(plan["rate"], "rate")
    cues = []
    for title in caption_plan.rows(plan["titles"], "titles"):
        first = caption_revision.page_onsets(title)[0][1]
        stamp = (f"{caption_revision.srt_stamp(first, rate)} --> "
                 f"{caption_revision.srt_stamp(int(str(title['endFrame'])), rate)}")  # fmt: skip
        cues.append((stamp, str(title["text"])))
    return caption_revision.srt_text(cues)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe(movie: Path) -> tuple[int, float, list[float]]:
    """The movie's video packets and seconds, and each audio stream's seconds."""
    found = record(json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_packets", "-show_entries",
         "stream=codec_type,nb_read_packets,duration", "-of", "json", str(movie)],
        capture_output=True, text=True, check=True,
    ).stdout))  # fmt: skip
    streams = [record(item) for item in caption_plan.rows_of(found.get("streams"))]
    video = [item for item in streams if item.get("codec_type") == "video"]
    if len(video) != 1:
        raise ReplayError(f"{movie.name} does not hold exactly one video stream")
    audio = [float(str(item["duration"])) for item in streams if item.get("codec_type") == "audio"]
    return int(str(video[0]["nb_read_packets"])), float(str(video[0]["duration"])), audio


def assess(evidence_path: Path, *, delivery: Path, root: Path) -> dict[str, str]:
    """Edit-completion failures for a speech-edited delivery (empty when complete): the delivery
    it came from passed every stage; this movie is the one recorded, holds its frames less the cut
    ones, one audio stream as long as its video, a valid caption plan of its own and the SRT made
    from it, and decodes whole."""
    stages = REQUIRED_STAGES
    try:
        data = record(json.loads(evidence_path.read_text(encoding="utf-8")))
        if data.get("version") != 1 or data.get("kind") != "speech-edit":
            raise ReplayError("Unsupported speech-edit evidence")
        if data.get("editConfigSHA256") != sha256(root / "edit-config.json"):
            raise ReplayError("The edit configuration changed after the speech edit")
        current = intent(video_config.value(root, "speechEdit", None))
        if current is None or asdict(current) != asdict(recorded_intent(data["intent"])):
            raise ReplayError("video-config.json speechEdit changed after the speech edit")
        movie, base = record(data["movie"]), record(data["base"])
        if (
            not delivery.samefile(Path(str(movie["path"])))
            or delivery.stat().st_size != movie["bytes"]
        ):
            raise ReplayError("The evidence names another movie or it changed")
        if record(base.get("gate")).get("passed") is not True:
            raise ReplayError("The delivery it came from had not passed its gate")
        cut = sum(int(str(item["endFrame"])) - int(str(item["startFrame"]))
                  for item in map(record, caption_plan.rows_of(data["cuts"])))  # fmt: skip
        frames = int(str(base["frames"])) - cut
    except (ReplayError, OSError, KeyError, ValueError, TypeError) as error:
        return dict.fromkeys(stages, f"Invalid speech-edit evidence: {error}")
    failures: dict[str, str] = {}
    shown, seconds, audio = probe(delivery)
    rate = 1 / max(1.0, shown / max(seconds, 1e-9))
    if len(audio) != 1 or abs(audio[0] - seconds) > rate:
        failures["bgm_removal"] = "not exactly one audio stream as long as the video"
    if shown != frames or frames != movie["frames"]:
        failures["silence_cut"] = f"movie frames differ from the {frames} left after the cuts"
    plan_path = delivery.with_name(f"{delivery.stem}{caption_plan.SUFFIX}")
    try:
        plan = caption_plan.validate(json.loads(plan_path.read_text(encoding="utf-8")))
        if plan["movie"] != delivery.name or plan["frames"] != shown:
            raise ReplayError("the caption plan belongs to another movie")
        if delivery.with_suffix(".srt").read_text(encoding="utf-8") != srt(plan):
            failures["transcription"] = "the SRT differs from the caption plan's pages"
    except (ReplayError, OSError, ValueError) as error:
        failures["dynamic_captions"] = f"caption plan: {error}"
    if "dynamic_captions" not in failures and not movie_decode.decodes(
        delivery, ffmpeg="ffmpeg", ffprobe="ffprobe", frames=shown
    ):
        failures["dynamic_captions"] = "the movie does not decode cleanly"
    return failures
