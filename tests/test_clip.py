"""The clip builder: ranges on the delivery clock moved onto the clip's."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from replay import clip
from replay.core import ReplayError


def test_aRangeIsReadFromClockTimes() -> None:
    assert clip.Span.parse("00:00:10.500-00:00:20.250") == clip.Span(10.5, 20.25)
    assert clip.Span.parse("10-20") == clip.Span(10.0, 20.0)


@pytest.mark.parametrize("text", ["nonsense", "20-10", "1:2:3:4-5"])
def test_anUnreadableRangeIsRefused(text: str) -> None:
    with pytest.raises(ReplayError):
        clip.Span.parse(text)


def test_theTimelinePutsEachRangeAfterItsDip() -> None:
    timeline = clip.Timeline(
        (clip.Span(100, 108), clip.Span(50, 58), clip.Span(200, 300)), rate=30, dip=0.5
    )
    assert timeline.offsets == (0.0, 9.0, 18.0)
    assert timeline.length == pytest.approx(118.0)
    assert timeline.frames == 3540


@pytest.mark.parametrize(
    "ranges,dip",
    [((), 0.5), ((clip.Span(0, 1), clip.Span(2, 3)), 0.0)],
)
def test_aTimelineNeedsRangesAndADip(ranges: tuple[clip.Span, ...], dip: float) -> None:
    with pytest.raises(ReplayError):
        clip.Timeline(ranges, rate=30, dip=dip)


def test_theRateMustBePositive() -> None:
    with pytest.raises(ReplayError):
        clip.Timeline((clip.Span(0, 1),), rate=0, dip=0.5)


def test_aTimeIsLocatedInItsOwnRange() -> None:
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(50, 58)), rate=30, dip=0.5)
    assert timeline.locate(101.0) == (30, 0)
    assert timeline.locate(51.0) == (round(9.0 * 30) + 30, 1)
    assert timeline.locate(0.0) is None
    # A time outside a range is held inside it, never dropped.
    assert timeline.clamp(0.0, 0) == 0
    assert timeline.clamp(999.0, 0) == round(8 * 30)


def test_humanEditsReplaceThePlanTextBeforeTheMove() -> None:
    plan = {
        "titles": [
            {
                "text": "つもされるの足",
                "startFrame": 10,
                "endFrame": 20,
                "speaker": "left",
                "x": 1.0,
                "y": 2.0,
                "alignment": "left",
            },
            {"text": "消す", "startFrame": 30, "endFrame": 40, "speaker": "left"},
        ],
        "speakers": [
            {"id": "left", "laneX": 4.0, "iconBox": [1, 2, 3, 4]},
            {"id": "right", "laneX": 8.0},
        ],
    }
    edits = {
        "titles": [
            {
                "startFrame": 10,
                "speaker": "left",
                "text": "つもされるの足",
                "newText": "足ツボされるの？",
                "newSpeaker": "right",
            },
            {"startFrame": 30, "speaker": "left", "text": "消す", "removed": True},
        ],
        "added": [{"text": "うわー", "startFrame": 50, "endFrame": 60, "speaker": "left"}],
    }
    corrected = clip.apply_corrections(plan, edits)
    assert [title["text"] for title in corrected["titles"]] == ["足ツボされるの？", "うわー"]
    assert corrected["titles"][0]["speaker"] == "right"
    assert corrected["titles"][0]["x"] == 8.0
    assert len(corrected["titles"][0]["graphemeFrames"]) == len("足ツボされるの？")
    # An inserted caption keeps the lane's anchor alignment; centred, it would cover the icon.
    assert corrected["titles"][1]["alignment"] == "left"
    # An inserted caption is edited by its start and words too, and never doubles a title.
    doubled = {
        "titles": [{"startFrame": 10, "speaker": "left", "text": "あ", "newText": "い"}],
        "added": [
            {"text": "あ", "startFrame": 10, "endFrame": 20, "speaker": "left"},
            {"text": "う", "startFrame": 30, "endFrame": 40, "speaker": "left"},
        ],
    }
    plan = {
        "titles": [{"text": "あ", "startFrame": 10, "endFrame": 20, "speaker": "left"}],
        "speakers": [{"id": "left", "laneX": 1.0}],
    }
    again = clip.apply_corrections(plan, doubled)
    assert [title["text"] for title in again["titles"]] == ["い", "う"]


def test_thePlanIsMovedOntoTheClipClock() -> None:
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(200, 210)), rate=30, dip=0.5)
    plan: dict[str, Any] = {
        "version": 2,
        "rate": 30,
        "frames": 99999,
        "burned": True,
        "titles": [
            # Starts before the range and still shows from its first frame.
            {"text": "あ", "startFrame": 2990, "endFrame": 3010, "graphemeFrames": [2990, 3005]},
            {"text": "い", "startFrame": 3030, "endFrame": 3090, "graphemeFrames": [3030, 3060]},
            # Entirely outside every range.
            {"text": "う", "startFrame": 9000, "endFrame": 9030, "graphemeFrames": [9000]},
        ],
        "iconSpans": [
            {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 3030, "endFrame": 3090},
            {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 9000, "endFrame": 9030},
        ],
    }
    moved = clip.move_plan(plan, timeline)
    assert moved["burned"] is False
    assert moved["frames"] == 570
    assert [title["text"] for title in moved["titles"]] == ["あ", "い"]
    assert moved["titles"][0]["startFrame"] == 0
    assert moved["titles"][0]["endFrame"] == 10
    assert moved["titles"][1]["startFrame"] == 30
    assert moved["iconSpans"] == [
        {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 30, "endFrame": 90}
    ]


def test_aReSpeakeredIconMovesWithTheEditedCaptionRow() -> None:
    source = [
        {"speaker": "right", "box": [20, 1400, 160, 224], "startFrame": 10, "endFrame": 20},
        {"speaker": "left", "box": [80, 1600, 160, 224], "startFrame": 30, "endFrame": 40},
    ]
    source_titles = [
        {"speaker": "right", "startFrame": 10, "endFrame": 20, "x": -300, "y": -500},
        {"speaker": "left", "startFrame": 30, "endFrame": 40, "x": -300, "y": -700},
    ]
    edited_title = {
        "speaker": "left",
        "startFrame": 10,
        "endFrame": 20,
        "x": -280,
        "y": -500,
    }

    assert clip.icon_spans(
        [edited_title],
        [{"id": "left"}, {"id": "right"}],
        source,
        source_titles=source_titles,
    ) == [{"speaker": "left", "box": [100, 1400, 160, 224], "startFrame": 10, "endFrame": 20}]


def test_iconSpansKeepTheDeliveryTimesAndFollowEditedSpeakers() -> None:
    # A delivery's spans keep their own times and boxes; a caption edited to another speaker
    # takes that speaker's icon for its own frames.
    source = [
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 60},
        {"speaker": "middle", "box": [40, 600, 120, 120], "startFrame": 60, "endFrame": 90},
    ]
    speakers = [
        {"id": "left", "iconBox": [1, 2, 3, 4]},
        {"id": "middle", "iconBox": [92, 652, 160, 224]},
    ]
    titles = [
        {"text": "あ", "startFrame": 0, "endFrame": 30, "speaker": "middle"},
        {"text": "い", "startFrame": 30, "endFrame": 60, "speaker": "left"},
        {"text": "う", "startFrame": 60, "endFrame": 90, "speaker": "middle"},
    ]
    assert clip.icon_spans(titles, speakers, source) == [
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 30},
        {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 30, "endFrame": 60},
        {"speaker": "middle", "box": [40, 600, 120, 120], "startFrame": 60, "endFrame": 90},
    ]
    # Without a delivery span to follow, a speaker's own box is used.
    assert clip.icon_spans(titles[:1], speakers) == [
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 30}
    ]
    # A run split across two delivery spans joins back into one, like the native rule.
    split_source = [
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 30},
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 30, "endFrame": 60},
    ]
    contiguous = [
        {"text": "あ", "startFrame": 0, "endFrame": 30, "speaker": "middle"},
        {"text": "い", "startFrame": 30, "endFrame": 60, "speaker": "middle"},
    ]
    assert clip.icon_spans(contiguous, speakers, split_source) == [
        {"speaker": "middle", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 60}
    ]
    # The speaker icon's dx/dy/scale move and resize the box, like the native rule.
    assert clip.icon_spans(
        titles[:1], speakers, source, icons={"middle": {"dx": 10, "dy": -20, "scale": 0.5}}
    ) == [{"speaker": "middle", "box": [102, 632, 80, 112], "startFrame": 0, "endFrame": 30}]


def test_theLiveEditsAreMovedToo() -> None:
    timeline = clip.Timeline((clip.Span(100, 110),), rate=30, dip=0.5)
    edits = {
        "version": 1,
        "offsetX": 4,
        "titles": [
            {
                "text": "x",
                "startFrame": 3030,
                "speaker": "left",
                "parts": [
                    {"text": "a", "speaker": "left", "startFrame": 3030, "endFrame": 3045},
                    {"text": "b", "speaker": "right", "startFrame": 3045, "endFrame": 3060},
                ],
            }
        ],
        "added": [{"text": "y", "startFrame": 9000, "endFrame": 9030}],
        "standIn": [{"startFrame": 3010, "endFrame": 3090}],
        "countdown": {"startFrame": 3000, "endFrame": 3030, "images": ["a.png"]},
    }
    source_titles = [{"text": "x", "startFrame": 3030, "endFrame": 3060, "speaker": "left"}]
    moved = clip.move_edits(edits, timeline, source_titles)
    assert moved["offsetX"] == 4
    # Title edits have no endFrame; preserve their identity and move split parts to the clip clock.
    assert moved["titles"] == [
        {
            "text": "x",
            "startFrame": 30,
            "speaker": "left",
            "parts": [
                {"text": "a", "speaker": "left", "startFrame": 30, "endFrame": 45},
                {"text": "b", "speaker": "right", "startFrame": 45, "endFrame": 60},
            ],
        }
    ]
    assert moved["added"] == []
    assert moved["standIn"] == [{"startFrame": 10, "endFrame": 90}]
    assert moved["countdown"] == {"startFrame": 0, "endFrame": 30, "images": ["a.png"]}
    assert clip.move_edits({}, timeline)["countdown"] is None


def test_aCaptionRepeatedByTheLeadInIsDrawnInBoth() -> None:
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(90, 120)), rate=30, dip=0.5)
    moved = clip.move_plan(
        {
            "titles": [
                {"text": "\u3042", "startFrame": 3090, "endFrame": 3120, "graphemeFrames": [3090]}
            ],
            "iconSpans": [],
        },
        timeline,
    )
    assert [title["startFrame"] for title in moved["titles"]] == [90, 660]


def test_aRepeatedWindowIsDrawnOnTheLaterPass() -> None:
    # The opening repeats footage that appears again; the countdown belongs to that later pass.
    timeline = clip.Timeline((clip.Span(100, 110), clip.Span(90, 120)), rate=30, dip=0.5)
    assert clip.placed_window(timeline, clip.Span(102, 105)) == {
        "startFrame": round((11 + 12) * 30),
        "endFrame": round((11 + 15) * 30),
    }


def test_aWindowAcrossRangesBecomesOnePerRange() -> None:
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(200, 210)), rate=30, dip=0.5)
    assert clip.windows(timeline, clip.Span(106, 202)) == [
        {"startFrame": 180, "endFrame": 240},
        {"startFrame": 270, "endFrame": 330},
    ]
    assert clip.windows(timeline, clip.Span(150, 160)) == []


def test_theTranscriptIsReadAndMoved() -> None:
    cues = clip.read_srt(
        "1\n00:01:40,000 --> 00:01:41,500\nあ\n\n2\n00:03:20,000 --> 00:03:21,000\nい\n"
    )
    assert cues == [
        {"start": 100.0, "end": 101.5, "text": "あ"},
        {"start": 200.0, "end": 201.0, "text": "い"},
    ]
    # A delivery transcript names the speaker in front.
    assert clip.read_srt("1\n00:01:40,000 --> 00:01:41,500\n[middle] 痛いよ\n") == [
        {"start": 100.0, "end": 101.5, "text": "痛いよ", "speaker": "middle"}
    ]
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(200, 210)), rate=30, dip=0.5)
    assert clip.cues_as_titles(cues, timeline) == [
        {"text": "あ", "startFrame": 0, "endFrame": 45, "graphemeFrames": [0]},
        {"text": "い", "startFrame": 270, "endFrame": 300, "graphemeFrames": [270]},
    ]
    # A cue the plan already shows adds nothing; a missing one takes the nearest style.
    titles = [
        {"text": "あ", "startFrame": 0, "endFrame": 45, "x": 1.0, "y": 2.0, "speaker": "left"}
    ]
    assert clip.merged(list(titles), clip.cues_as_titles(cues, timeline)) == [
        titles[0],
        {
            "text": "い",
            "startFrame": 270,
            "endFrame": 300,
            "graphemeFrames": [270],
            "x": 1.0,
            "y": 2.0,
            "speaker": "left",
        },
    ]
    # A title that covers only part of a cue gives way to the whole cue.
    partial = [{"text": "け", "startFrame": 10, "endFrame": 30, "x": 0.0, "y": 0.0}]
    assert clip.merged(
        partial, [{"text": "あけ", "startFrame": 0, "endFrame": 30, "graphemeFrames": [0]}]
    ) == [
        {"text": "あけ", "startFrame": 0, "endFrame": 30, "graphemeFrames": [0], "x": 0.0, "y": 0.0}
    ]


def test_oneSpeakersCaptionsNeverOverlap() -> None:
    # A plan is refused when one speaker's captions overlap, and a refused plan draws nothing.
    titles = [
        {
            "text": "あ",
            "startFrame": 0,
            "endFrame": 30,
            "speaker": "left",
            "graphemeFrames": [0, 10],
        },
        {"text": "い", "startFrame": 20, "endFrame": 40, "speaker": "left"},
        {"text": "う", "startFrame": 20, "endFrame": 40, "speaker": "right"},
    ]
    assert clip.spoken_in_turn(titles) == [
        {
            "text": "あ",
            "startFrame": 0,
            "endFrame": 20,
            "speaker": "left",
            "graphemeFrames": [0, 10],
        },
        {"text": "い", "startFrame": 20, "endFrame": 40, "speaker": "left"},
        {"text": "う", "startFrame": 20, "endFrame": 40, "speaker": "right"},
    ]


def test_subtitlesCarryTheClipClock() -> None:
    titles = [
        {"text": "あ", "startFrame": 0, "endFrame": 30},
        {"text": "い", "startFrame": 30, "endFrame": 3600},
    ]
    assert clip.srt(titles, 30) == (
        "1\n00:00:00,000 --> 00:00:01,000\nあ\n\n2\n00:00:01,000 --> 00:02:00,000\nい\n"
    )


def test_aLitJoinHasNoBlackAndDoesNotFade() -> None:
    timeline = clip.Timeline(
        (clip.Span(0, 8), clip.Span(10, 18), clip.Span(20, 30)),
        rate=30,
        dip=0.5,
        holds=(0.0, 1.0),
    )
    assert timeline.offsets == (0.0, 8.0, 17.0)
    command = clip.ffmpeg_command(Path("in.mp4"), timeline, Path("out.mp4"))
    graph = command[command.index("-filter_complex") + 1]
    assert "[0:v]setpts=PTS-STARTPTS[v0]" in graph
    assert command.count("color=c=black:s=1080x1920:r=30") == 1
    assert "concat=n=4:v=1:a=1" in graph


def test_two_litJoinsHaveNoBlackFramesOrFades() -> None:
    timeline = clip.Timeline(
        (clip.Span(0, 8), clip.Span(10, 18), clip.Span(20, 30)),
        rate=30,
        dip=0.5,
        holds=(0.0, 0.0),
    )
    command = clip.ffmpeg_command(Path("in.mp4"), timeline, Path("out.mp4"))
    graph = command[command.index("-filter_complex") + 1]
    assert "fade=" not in graph
    assert "color=c=black" not in command
    assert "concat=n=3:v=1:a=1" in graph


def test_theCutDipsThroughBlackBetweenRanges() -> None:
    timeline = clip.Timeline((clip.Span(100, 108), clip.Span(200, 210)), rate=30, dip=0.5)
    command = clip.ffmpeg_command(Path("in.mp4"), timeline, Path("out.mp4"))
    assert command[1] == "-n"
    graph = command[command.index("-filter_complex") + 1]
    # Each range is its own seeked input, so only the ranges are decoded.
    assert command[command.index("-ss") + 1] == "100.000"
    assert command[command.index("-t") + 1] == "8.000"
    assert command.count("-i") == 4
    assert "fade=t=out:st=7.500:d=0.500" in graph
    assert "fade=t=in:st=0:d=0.500" in graph
    assert "color=c=black:s=1080x1920:r=30" in command
    assert "concat=n=3:v=1:a=1" in graph
    assert command[-1] == "out.mp4"
    assert "-r" in command


def test_buildWritesEverythingBesideTheClip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "delivery"
    folder.mkdir()
    movie = folder / "2026-01-01_00-00-00_JST_youtube-abcdefghijk-review.mp4"
    movie.write_bytes(b"")
    stem = movie.stem
    (folder / f"{stem}{clip.PLAN_SUFFIX}").write_text(
        json.dumps(
            {
                "version": 2,
                "rate": 30,
                "frames": 9000,
                "titles": [
                    {
                        "text": "あ",
                        "startFrame": 3000,
                        "endFrame": 3090,
                        "graphemeFrames": [3000],
                        "speaker": "left",
                    },
                ],
                "iconSpans": [
                    {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 3000, "endFrame": 3090}
                ],
                "speakers": [{"id": "left", "icon": f"{stem}.speaker-left.png"}],
            }
        ),
        encoding="utf-8",
    )
    (folder / f"{stem}.srt").write_text("1\n00:01:40,000 --> 00:01:41,500\nあ\n", encoding="utf-8")
    (folder / f"{stem}.logo.png").write_bytes(b"logo")
    (folder / f"{stem}{clip.EDITS_SUFFIX}").write_text(
        json.dumps(
            {
                "version": 1,
                "logo": {"image": f"{stem}.logo.png"},
                "standIn": [{"startFrame": 3000, "endFrame": 3060}],
            }
        ),
        encoding="utf-8",
    )
    (folder / f"{stem}.speaker-left.png").write_bytes(b"")
    stand_in = tmp_path / "woman.png"
    stand_in.write_bytes(b"")
    numbers = [tmp_path / f"{number}.png" for number in (3, 2, 1)]
    for image in numbers:
        image.write_bytes(b"")

    def fake_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "ffprobe":
            if "format=duration" in command:
                return subprocess.CompletedProcess(command, 0, "8.0\n", "")
            return subprocess.CompletedProcess(command, 0, "30/1\n", "")
        Path(command[-1]).write_bytes(b"")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("replay.clip.subprocess.run", fake_run)
    out = clip.build(
        movie,
        [clip.Span(100, 108)],
        tmp_path / "out",
        0.5,
        (stand_in, clip.Span(100, 102)),
        (numbers, clip.Span(103, 105)),
    )
    assert out.name == f"{stem}-clip.mp4"
    written = json.loads((tmp_path / "out" / f"{stem}-clip{clip.PLAN_SUFFIX}").read_text())
    assert written["frames"] == 240 and written["burned"] is False
    assert written["movie"] == f"{stem}-clip.mp4"
    assert written["iconSpans"] == [
        {"speaker": "left", "box": [1, 2, 3, 4], "startFrame": 0, "endFrame": 90}
    ]
    edits = json.loads((tmp_path / "out" / f"{stem}-clip{clip.EDITS_SUFFIX}").read_text())
    # Baked-in corrections must not be repeated in the edits: the viewer applies
    # edits on load, so a repeated insert would overlap itself and refuse the plan.
    assert edits["titles"] == []
    assert edits["added"] == []
    assert edits["standIn"] == [{"startFrame": 0, "endFrame": 60}]
    assert edits["countdown"] == {
        "startFrame": 90,
        "endFrame": 150,
        "images": [f"{stem}-clip.countdown-{number}.png" for number in (1, 2, 3)],
    }
    assert (tmp_path / "out" / f"{stem}-clip.srt").read_text().startswith("1\n00:00:00,000")
    record = json.loads((tmp_path / "out" / f"{stem}-clip{clip.RECORD_SUFFIX}").read_text())
    assert record["ranges"] == [[100.0, 108.0]]
    assert (tmp_path / "out" / f"{stem}-clip.caption-stand-in.png").is_file()
    assert (tmp_path / "out" / f"{stem}.logo.png").read_bytes() == b"logo"
    assert written["speakers"] == [{"id": "left", "icon": f"{stem}-clip.speaker-left.png"}]
    assert (tmp_path / "out" / f"{stem}-clip.speaker-left.png").is_file()


def test_existingClipIsNotOverwritten(tmp_path: Path) -> None:
    movie = tmp_path / "source.mp4"
    movie.write_bytes(b"source")
    (tmp_path / f"{movie.stem}{clip.PLAN_SUFFIX}").write_text("{}", encoding="utf-8")
    out_dir = tmp_path / "delivery"
    out = out_dir / f"{movie.stem}-clip.mp4"
    out_dir.mkdir()
    out.write_bytes(b"existing output")

    with pytest.raises(ReplayError, match="refusing to overwrite"):
        clip.build(movie, [clip.Span(0, 1)], out_dir, 0.5)
    assert out.read_bytes() == b"existing output"


def test_anExistingClipIsKeptUnlessReplacing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = tmp_path / "a.mp4"
    movie.write_bytes(b"")
    (tmp_path / "a.captions.json").write_text('{"titles": [], "speakers": []}', encoding="utf-8")
    (tmp_path / "out").mkdir()
    existing = tmp_path / "out" / "a-clip.mp4"
    existing.write_bytes(b"old")
    monkeypatch.setattr(clip, "_rate", lambda _: 30)
    with pytest.raises(ReplayError):
        clip.build(movie, [clip.Span(0, 1)], tmp_path / "out", 0.5)
    assert existing.read_bytes() == b"old"


def test_aMovieWithoutAPlanIsRefused(tmp_path: Path) -> None:
    movie = tmp_path / "a.mp4"
    movie.write_bytes(b"")
    with pytest.raises(ReplayError):
        clip.build(movie, [clip.Span(0, 1)], tmp_path / "out", 0.5)


def test_theCommandLineRefusesHalfAWindow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clip, "build", lambda *a, **k: tmp_path / "x.mp4")
    with pytest.raises(SystemExit):
        clip.main(["build", "a.mp4", "0-1", "--out", str(tmp_path), "--stand-in", "a.png"])
    with pytest.raises(SystemExit):
        clip.main(["build", "a.mp4", "0-1", "--out", str(tmp_path), "--countdown", "a.png"])


def test_theCommandLinePrintsTheClip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clip, "build", lambda *a, **k: tmp_path / "x.mp4")
    assert clip.main(["build", "a.mp4", "0-1", "--out", str(tmp_path)]) == 0
