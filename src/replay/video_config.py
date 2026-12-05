"""One per-video settings file, ``edits/<recording>/video-config.json``, read by the pipeline steps.

Every key is optional; an absent key keeps the pipeline default (``DEFAULTS-v1.json`` and the
built-in behaviour), so a recording without the file behaves exactly as before. The file replaces
the older per-feature side files (``reframe.json``, ``cleanup.json``, ``caption-colors.json``,
``caption-layout.json``, ``delivery-audio.json``); a recording may hold the file or those side
files, never both for the same setting. Schema (version 1)::

    {
      "version": 1,
      "orientation": "source" | {"aspect": [9, 16], "follow": "character"}
                     | {"aspect": [9, 16], "follow": "bust", "inset": [1400, 540, 520, 520]}
                     | {"stack": [{"crop": [480, 228, 960, 852], "height": 960},
                                  {"crop": [1582, 680, 338, 400], "height": 960,
                                   "width": 812}],
                        "leftOut": [[0, 32, 1920, 196]]},
      "speakers": {"count": 1, "name": "streamer", "icon": "/abs/icon.png",
                   "iconSha256": "<sha256>"},
      "captions": {
        "palette": {"gradientTop": "#RRGGBB", "gradientBottom": "#RRGGBB"},
        "fill": "#RRGGBB",
        "layout": {"canvas": [1920, 1080], "align": "left" | "centre", "originX": 780,
                   "regionTop": 560, "regionBottom": 1056, "regionRight": 1880,
                   "nameplate": {"font": "/abs/font.ttf", "fontSha256": "<sha256>",
                                 "iconX": 600, "iconY": 860, "iconSize": 150,
                                 "nameSize": 36}}
      },
      "audio": {"delivery": "vocals" | "original-mix", "intent": "why the music is kept",
                "loudness": {"targetLufs": -18, "truePeakDbtp": -1}, "repair": true,
                "deesser": true,
                "judge": true},
      "cut": {"nonSpeech": true, "speakerOnly": true},
      "cleanup": {"sourceCaptions": true, "commentBoxes": false, "overlays": [[24, 268, 696, 64]]},
      "clips": true,
      "channelLabel": "かしすみるく",
      "asrGlossary": ["/abs/glossary.json"],
      "verticals": {"inset": [1356, 680, 312, 324], "ranges": [[238, 840]]},
      "speechEdit": {"cut": ["ハートミー", "フォロー"], "omit": ["シェアハピ"],
                     "replace": [["コシアン", "こしあん"]],
                     "mute": [{"source": [1146.38, 1147.43], "text": "フォローありがとう"}]}
    }

A ``nameplate`` needs ``speakers`` (its name and icon). ``cut.nonSpeech`` and
``cleanup.sourceCaptions`` accept only ``true``: the recording pipeline always cuts non-speech and
always cleans (or verifies the absence of) source captions, so turning either off is refused rather
than silently ignored. ``cleanup.overlays`` lists boxes (x, y, width, height in even source
pixels) around overlays fixed on the stream, such as a goal banner, that the edit removes
(``replay.source_overlay_clean``). ``audio.repair``, ``audio.deesser`` and ``audio.judge``
(computation-only corrections; the repair's WavLM only verifies) default to ``true`` in a
video-config.json; ``false`` turns them off. ``speakers.count`` is 1: several speakers use the
multi-speaker flow.
``verticals`` asks ``replay.vertical_excerpt`` for 9:16 excerpts of the finished delivery: the
source's centre with its ``inset`` (x, y, width, height in source pixels: the character's own
window) placed at the bottom, for each ``[start, end]`` range of delivery seconds.

A ``bust`` orientation keeps the source's centre as the picture and places the character's
measured window (``inset``, x, y, width and height in even source pixels) over the bottom of it,
cut out of its own background (``replay.source_bust``); the intake measures that window
(``replay.character_bust``), so it is a measurement of the recording, not a per-video constant.
An ``orientation`` with ``stack`` recomposes the source (``replay.source_stack``): its panels, top
to bottom, each a ``crop`` of the source (x, y, width, height in even source pixels) scaled to the
canvas's width and its own ``height``; a smaller ``width`` centres it, its sides continuing its
outermost columns, blurred. ``leftOut`` names what they must not show, the source's burned-in
captions: that
replaces the caption survey, whose band could only be the text the picture keeps. Changing the
panels later redoes only the picture (``source_stack.relaid``). ``captions.fill`` makes the caption
face that one colour instead of style 20's gradient, keeping its edges and shadow; only the caption
plan reads it. ``cut.speakerOnly`` keeps only the recording's own speaker in its separated voice
(``replay.voice_speaker_gate``). ``speechEdit`` cuts the acknowledgments of its ``cut`` words from
the finished delivery, keeps its ``omit`` words out of the captions, respells ``replace`` pairs and
silences each ``mute`` span (seconds of the original recording) in place (``replay.speech_edit``).
"""

import json
import re
import sys
from pathlib import Path

from replay.core import ReplayError
from replay.recordings import record

NAME = "video-config.json"
# Why a recording keeps its original music: the session start asked for it (the intake's
# ``--bgm on``). ``audio.delivery: original-mix`` refuses an empty intent.
SESSION_BGM_INTENT = "セッション開始時にBGMを含める選択をした（TranscriptViewer）"
KEYS = frozenset(
    {"version", "orientation", "speakers", "captions", "audio", "cut", "cleanup", "clips",
     "channelLabel", "asrGlossary", "verticals", "speechEdit"}
)  # fmt: skip
SPEAKER_KEYS = frozenset({"count", "name", "icon", "iconSha256", "roster"})
CAPTION_KEYS = frozenset({"palette", "layout", "fill"})
AUDIO_KEYS = frozenset({"delivery", "intent", "loudness", "repair", "deesser", "judge"})
LOUDNESS_KEYS = frozenset({"targetLufs", "truePeakDbtp"})
NAMEPLATE_KEYS = frozenset({"font", "fontSha256", "iconX", "iconY", "iconSize", "nameSize"})
# The portrait framing choices the intake offers: a fixed crop of the source, one that follows the
# character's face (with an optional upscale of the crop), or the character's bust measured in the
# bottom-right corner and placed over the source's centre (``replay.source_bust``).
REFRAME = {"aspect": [9, 16], "follow": "character"}
FIXED = {"aspect": [9, 16], "follow": "fixed"}
# ``picture: "screen"`` keeps the measured screen whole between bars instead of cropping it to
# 9:16 (``replay.source_bust``); it only means something beside the bust's window.
REFRAME_KEYS = frozenset({"aspect", "follow", "upscale", "inset", "picture"})
SCREEN_PICTURE = "screen"
BUST = "bust"
STACK_KEYS = frozenset({"stack", "leftOut"})
PANEL_KEYS = frozenset({"crop", "height", "width"})
PANEL_REQUIRED = frozenset({"crop", "height"})
STACK_CANVAS = (1080, 1920)
COLOUR = re.compile(r"#[0-9A-F]{6}")
Box = tuple[int, int, int, int]
DELIVERIES = frozenset({"vocals", "original-mix"})
VERTICAL_KEYS = frozenset({"inset", "ranges"})
SPEECH_EDIT_KEYS = frozenset({"cut", "omit", "replace", "mute"})
MUTE_KEYS = frozenset({"source", "text"})
# Side files the config replaces, by the setting they hold.
SIDE_FILES = {
    "orientation": "reframe.json",
    "cleanup": "cleanup.json",
    "palette": "caption-colors.json",
    "layout": "caption-layout.json",
    "audio": "delivery-audio.json",
}


def section(data: dict[str, object], key: str, keys: frozenset[str]) -> dict[str, object]:
    value = data.get(key, {})
    if not isinstance(value, dict) or not set(value) <= keys:
        raise ReplayError(f"{NAME}: {key} takes only {', '.join(sorted(keys))}")
    return value


def flag(value: object, name: str, *, fixed: bool = False) -> bool:
    if type(value) is not bool or (fixed and value is not True):
        allowed = "true (the pipeline cannot turn it off)" if fixed else "true or false"
        raise ReplayError(f"{NAME}: {name} must be {allowed}")
    return value


def validated(value: object) -> dict[str, object]:
    """The config, refused with the first offending key unless strictly well formed."""
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ReplayError(f"{NAME} must be an object with version 1")
    unknown = set(value) - KEYS
    if unknown:
        raise ReplayError(f"{NAME}: unknown keys {', '.join(sorted(unknown))}")
    data: dict[str, object] = value
    orientation = data.get("orientation", "source")
    if orientation not in ("source", REFRAME, FIXED):
        if isinstance(orientation, dict) and "stack" in orientation:
            stack(orientation)
        else:
            reframe(orientation)
    speakers = section(data, "speakers", SPEAKER_KEYS)
    count = speakers.get("count", 1)
    if speakers and (type(count) is not int or not 1 <= count <= 8):
        raise ReplayError(
            f"{NAME}: speakers.count is 1 to 8 (several speakers: multi-speaker flow)"
        )
    if "roster" in speakers:
        roster = speakers["roster"]
        if not isinstance(roster, list) or len(roster) < 2:
            raise ReplayError(f"{NAME}: speakers.roster lists at least two speakers")
        if type(count) is int and count != len(roster):
            raise ReplayError(f"{NAME}: speakers.count is the roster's length")
        seen: set[str] = set()
        for item in roster:
            if not isinstance(item, dict) or set(item) != {"id", "name", "color", "enroll"}:
                raise ReplayError(f"{NAME}: a rostered speaker is {{id, name, color, enroll}}")
            if not all(isinstance(item[key], str) and str(item[key]).strip() for key in
                       ("id", "name")):  # fmt: skip
                raise ReplayError(f"{NAME}: a rostered speaker needs an id and a name")
            if str(item["id"]) in seen:
                raise ReplayError(f"{NAME}: two rostered speakers share an id")
            seen.add(str(item["id"]))
            if COLOUR.fullmatch(str(item["color"])) is None:
                raise ReplayError(f"{NAME}: a rostered speaker's colour is #RRGGBB")
            enroll = item["enroll"]
            if not isinstance(enroll, list) or not enroll:
                raise ReplayError(f"{NAME}: a rostered speaker enrolls a stretch it talks in")
            for span in enroll:
                if (
                    not isinstance(span, list)
                    or len(span) != 2
                    or not all(
                        isinstance(value, (int, float)) and not isinstance(value, bool)
                        for value in span
                    )  # fmt: skip
                    or float(span[1]) <= float(span[0])
                    or float(span[0]) < 0
                ):
                    raise ReplayError(
                        f"{NAME}: an enrolled stretch is [start, end] seconds, end after start"
                    )
    if ("icon" in speakers or "iconSha256" in speakers) and "name" not in speakers:
        raise ReplayError(f"{NAME}: a speaker icon needs the speaker's name")
    captions = section(data, "captions", CAPTION_KEYS)
    nameplate = record(captions.get("layout", {})).get("nameplate")
    if nameplate is not None and not {"name", "icon", "iconSha256"} <= set(speakers):
        raise ReplayError(f"{NAME}: a caption nameplate needs speakers.name and speakers.icon")
    if "fill" in captions and COLOUR.fullmatch(str(captions["fill"])) is None:
        raise ReplayError(f"{NAME}: captions.fill is an upper-case #RRGGBB colour")
    audio = section(data, "audio", AUDIO_KEYS)
    if audio.get("delivery", "vocals") not in DELIVERIES:
        raise ReplayError(f"{NAME}: audio.delivery is vocals or original-mix")
    if audio.get("delivery") == "original-mix":
        reason = str(audio.get("intent", "")).strip()
        if not reason:
            raise ReplayError(f"{NAME}: audio.intent must say why the music is kept")
        # A session-wide toggle is not a decision about this recording, and it used to bake the
        # mix into the movie for good (youtube-nq7rRvTu82Q, 2026-12-03): the movie stays
        # voice-only and its .bgm.m4a sidecar carries the music.
        if reason == SESSION_BGM_INTENT:
            raise ReplayError(
                f"{NAME}: audio.delivery original-mix needs a reason recorded for this "
                "recording; the intake's session toggle is not one"
            )
    if "loudness" in audio:
        loudness = section(audio, "loudness", LOUDNESS_KEYS)
        if set(loudness) != LOUDNESS_KEYS or not all(
            isinstance(level, (int, float)) and not isinstance(level, bool)
            for level in loudness.values()
        ):
            raise ReplayError(f"{NAME}: audio.loudness needs numeric targetLufs and truePeakDbtp")
    for key in ("repair", "deesser", "judge"):
        if key in audio:
            flag(audio[key], f"audio.{key}")
    cut = section(data, "cut", frozenset({"nonSpeech", "speakerOnly"}))
    if "nonSpeech" in cut:
        flag(cut["nonSpeech"], "cut.nonSpeech")
    if "speakerOnly" in cut:
        flag(cut["speakerOnly"], "cut.speakerOnly")
    cleanup = section(data, "cleanup", frozenset({"sourceCaptions", "commentBoxes", "overlays"}))
    if "sourceCaptions" in cleanup:
        flag(cleanup["sourceCaptions"], "cleanup.sourceCaptions")
    if "commentBoxes" in cleanup:
        flag(cleanup["commentBoxes"], "cleanup.commentBoxes")
    if "overlays" in cleanup:
        overlays(cleanup["overlays"])
    if "clips" in data:
        flag(data["clips"], "clips")
    if "channelLabel" in data and (
        not isinstance(data["channelLabel"], str) or not data["channelLabel"].strip()
    ):
        raise ReplayError(f"{NAME}: channelLabel is a non-empty string")
    glossary = data.get("asrGlossary", [])
    if not isinstance(glossary, list) or not all(
        isinstance(item, str) and Path(item).is_absolute() for item in glossary
    ):
        raise ReplayError(f"{NAME}: asrGlossary is a list of absolute paths")
    if "verticals" in data:
        verticals(data["verticals"])
    if "speechEdit" in data:
        speech_edit(data["speechEdit"])
    return data


def speech_edit(value: object) -> dict[str, object]:
    """``speechEdit``, refused unless well formed: word lists, [word, respelling] pairs and spans
    of the original recording's seconds with what is said there."""
    if not isinstance(value, dict) or not value or not set(value) <= SPEECH_EDIT_KEYS:
        raise ReplayError(f"{NAME}: speechEdit takes {', '.join(sorted(SPEECH_EDIT_KEYS))}")
    data: dict[str, object] = value
    for key in ("cut", "omit"):
        if not words(data.get(key, [])):
            raise ReplayError(f"{NAME}: speechEdit.{key} is a list of words")
    pairs = data.get("replace", [])
    if not isinstance(pairs, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and words(pair) for pair in pairs
    ):
        raise ReplayError(f"{NAME}: speechEdit.replace is a list of [word, respelling] pairs")
    mutes = data.get("mute", [])
    if not isinstance(mutes, list) or not all(muted(item) for item in mutes):
        raise ReplayError(f"{NAME}: speechEdit.mute is a list of {{source: [start, end], text}}")
    return data


def words(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(word, str) and word.strip() and "\n" not in word for word in value
    )


def muted(item: object) -> bool:
    """A span to silence: source seconds [start, end) after zero, and what is said there."""
    if not isinstance(item, dict) or set(item) != MUTE_KEYS:
        return False
    source, text = item["source"], item["text"]
    return (
        isinstance(source, list)
        and len(source) == 2
        and all(
            isinstance(second, (int, float)) and not isinstance(second, bool) for second in source
        )
        and 0 <= source[0] < source[1]
        and isinstance(text, str)
        and bool(text.strip())
    )


def box(value: object, name: str) -> Box:
    """x, y, width and height in even source pixels, as a 4:2:0 crop needs them."""
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(type(item) is int and item >= 0 and item % 2 == 0 for item in value)
        or min(value[2:]) < 2
    ):
        raise ReplayError(f"{NAME}: {name} is [x, y, width, height] in even source pixels")
    return value[0], value[1], value[2], value[3]


def overlays(value: object) -> list[Box]:
    """``cleanup.overlays``: boxes around the fixed overlays the edit removes."""
    if not isinstance(value, list) or not value:
        raise ReplayError(f"{NAME}: cleanup.overlays is a non-empty list of boxes")
    return [box(item, "a cleanup.overlays box") for item in value]


def overlapping(first: Box, second: Box) -> bool:
    return (
        first[0] < second[0] + second[2]
        and second[0] < first[0] + first[2]
        and first[1] < second[1] + second[3]
        and second[1] < first[1] + first[3]
    )


def reframe(value: object) -> dict[str, object]:
    """A portrait framing intent: the 9:16 aspect, whether the crop follows the character's face,
    stays fixed, or keeps the measured bust (``inset``) over the source's centre, and whether the
    crop is upscaled to the canvas."""
    if (
        not isinstance(value, dict)
        or not {"aspect", "follow"} <= set(value) <= REFRAME_KEYS
        or value.get("aspect") != [9, 16]
        or value.get("follow") not in ("character", "fixed", BUST)
    ):
        raise ReplayError(
            f'{NAME}: orientation is "source", a 9:16 intent (follow character, fixed or bust)'
            " or a stack"
        )
    if "upscale" in value:
        flag(value["upscale"], "orientation.upscale")
    # The bust layout places a measured window, so it is the one intent that needs the box; the
    # other two crops are decided by the pipeline and refuse it.
    if value["follow"] == BUST:
        box(value.get("inset"), "orientation.inset")
        if "picture" in value and value["picture"] != SCREEN_PICTURE:
            raise ReplayError(f'{NAME}: orientation.picture is "{SCREEN_PICTURE}" or absent')
    elif "picture" in value:
        raise ReplayError(f"{NAME}: orientation.picture only means something beside the bust")
    elif "inset" in value:
        raise ReplayError(f"{NAME}: only a bust orientation takes an inset")
    return value


def stack(value: object) -> tuple[list[tuple[Box, int, int]], list[Box]]:
    """A stack's panels, top to bottom (crop, height and width on the canvas), and what they leave
    out."""
    panels = value.get("stack") if isinstance(value, dict) else None
    if not isinstance(value, dict) or not set(value) <= STACK_KEYS or not isinstance(panels, list):
        raise ReplayError(f'{NAME}: orientation is "source", {json.dumps(REFRAME)} or a stack')
    rows = [record(panel) for panel in panels]
    if len(rows) < 2 or not all(PANEL_REQUIRED <= set(row) <= PANEL_KEYS for row in rows):
        raise ReplayError(f"{NAME}: a stack has at least two panels, each a crop and a height")
    heights = [row["height"] for row in rows]
    if (
        not all(type(item) is int and item > 0 and item % 2 == 0 for item in heights)
        or sum(int(str(item)) for item in heights) != STACK_CANVAS[1]
    ):
        raise ReplayError(f"{NAME}: a stack's even heights add up to {STACK_CANVAS[1]}")
    widths = [row.get("width", STACK_CANVAS[0]) for row in rows]
    # Each side of a narrower panel is as wide, and even for 4:2:0.
    if not all(
        type(item) is int and 0 < item <= STACK_CANVAS[0] and (STACK_CANVAS[0] - item) % 4 == 0
        for item in widths
    ):
        raise ReplayError(f"{NAME}: a stack panel's width leaves even sides of {STACK_CANVAS[0]}")
    crops = [box(row["crop"], "a stack panel's crop") for row in rows]
    left = value.get("leftOut", [])
    if not isinstance(left, list):
        raise ReplayError(f"{NAME}: leftOut is a list of boxes")
    out = [box(item, "a leftOut box") for item in left]
    if any(overlapping(crop, item) for crop in crops for item in out):
        raise ReplayError(f"{NAME}: a stack panel shows what leftOut leaves out")
    panels = [
        (crop, int(str(row["height"])), int(str(width)))
        for crop, row, width in zip(crops, rows, widths, strict=True)
    ]
    return panels, out


def verticals(value: object) -> tuple[tuple[int, int, int, int], list[tuple[float, float]]]:
    """The vertical excerpts' inset box and delivery-second ranges, refused unless well formed."""
    data = record(value)
    inset, ranges = data.get("inset"), data.get("ranges")
    if (
        set(data) != VERTICAL_KEYS
        or not isinstance(inset, list)
        or len(inset) != 4
        or not all(type(item) is int and item >= 0 for item in inset)
        or min(inset[2:]) < 2
    ):
        raise ReplayError(f"{NAME}: verticals needs inset [x, y, width, height] and ranges")
    if (
        not isinstance(ranges, list)
        or not ranges
        or not all(
            isinstance(item, list)
            and len(item) == 2
            and all(type(bound) in (int, float) and bound >= 0 for bound in item)
            and item[0] < item[1]
            for item in ranges
        )
    ):
        raise ReplayError(f"{NAME}: verticals.ranges is a list of [start, end] seconds")
    x, y, width, height = inset
    return (x, y, width, height), [(float(start), float(end)) for start, end in ranges]


def load(edit_root: Path) -> dict[str, object] | None:
    """The recording's validated config, or None without the file."""
    path = edit_root / NAME
    if not path.exists():
        return None
    return validated(json.loads(path.read_text(encoding="utf-8")))


def setting(edit_root: Path, name: str) -> tuple[bool, object]:
    """``(present, value)`` of one top-level setting; refuses a side file holding it too."""
    config = load(edit_root)
    side = SIDE_FILES.get(name)
    present = config is not None and name in _settings(config)
    if present and side is not None and (edit_root / side).exists():
        raise ReplayError(f"{edit_root.name}: {name} is set by both {NAME} and {side}")
    return present, _settings(config).get(name) if config is not None else None


def _settings(config: dict[str, object]) -> dict[str, object]:
    """Top-level settings plus the caption sub-settings, keyed as ``SIDE_FILES`` names them."""
    captions = record(config.get("captions", {}))
    picked = ("palette", "layout", "fill")
    return {**config, **{key: captions[key] for key in picked if key in captions}}


def caption_layout(edit_root: Path) -> tuple[bool, dict[str, object] | None]:
    """The layout in ``caption_layout``'s form: a nameplate becomes its ``speaker``."""
    present, value = setting(edit_root, "layout")
    if not present:
        return False, None
    layout = {"version": 1, **{k: v for k, v in record(value).items() if k != "nameplate"}}
    if "nameplate" in record(value):
        speaker = record(record(load(edit_root))["speakers"])
        layout["speaker"] = {
            "name": speaker["name"], "icon": speaker["icon"], "iconSha256": speaker["iconSha256"],
            **record(record(value)["nameplate"]),
        }  # fmt: skip
    return True, layout


def delivery_audio(edit_root: Path) -> tuple[bool, dict[str, object] | None]:
    """The delivered-audio intent in ``caption_layout``'s form; None keeps the voice."""
    present, value = setting(edit_root, "audio")
    if not present or record(value).get("delivery", "vocals") == "vocals":
        return present, None
    audio = record(value)
    return True, {"version": 1, "source": audio["delivery"], "intent": audio["intent"]}


def value(edit_root: Path, name: str, default: object) -> object:
    """A setting's value, ``default`` when the config does not give it."""
    present, found = setting(edit_root, name)
    return found if present else default


def main(argv: list[str] | None = None) -> int:
    """``python -m replay.video_config EDIT_ROOT``: validate and print the recording's config."""
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        raise SystemExit(f"Usage: python -m replay.video_config EDIT_ROOT  (checks {NAME})")
    print(json.dumps(load(Path(arguments[0])), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
