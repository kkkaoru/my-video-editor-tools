"""One per-video config drives the pipeline's per-video settings; without it nothing changes."""

import json
from pathlib import Path

import pytest

from replay import (
    caption_layout,
    caption_palette,
    source_comment_clean,
    source_vertical,
    video_config,
)
from replay import recording_caption_steps as captions
from replay import recording_steps as steps
from replay.core import ReplayError

ICON = {"name": "speaker", "icon": "/abs/icon.png", "iconSha256": "a" * 64}
LAYOUT = {"canvas": [1920, 1080], "align": "left", "originX": 780, "regionTop": 560,
          "regionBottom": 1056, "regionRight": 1880}  # fmt: skip
ROSTERED = {"id": "a", "name": "A", "color": "#7ED9A6", "enroll": [[1.0, 2.0]]}


def write(root: Path, value: object) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "video-config.json").write_text(json.dumps(value), encoding="utf-8")
    return root


def test_without_the_file_every_reader_keeps_its_side_file_or_default(tmp_path: Path) -> None:
    assert video_config.load(tmp_path) is None
    assert video_config.value(tmp_path, "clips", True) is True
    assert caption_palette.intent(tmp_path) is None
    assert source_vertical.intent(tmp_path) is None
    assert source_comment_clean.intent(tmp_path) is False
    assert caption_layout.captions_settings({"version": 1}, tmp_path) == {"version": 1}


def test_a_full_config_is_accepted_and_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    value = {
        "version": 1, "orientation": {"aspect": [9, 16], "follow": "character"},
        "speakers": {"count": 1, **ICON},
        "captions": {"palette": {"gradientTop": "#B6DF9E", "gradientBottom": "#6DBE3C"},
                     "layout": {**LAYOUT, "nameplate": {"font": "/f.ttf", "fontSha256": "b" * 64,
                                                        "iconX": 1, "iconY": 2, "iconSize": 3,
                                                        "nameSize": 3}}},
        "audio": {"delivery": "original-mix", "intent": "kept",
                  "loudness": {"targetLufs": -16, "truePeakDbtp": -1}},
        "cut": {"nonSpeech": True}, "cleanup": {"sourceCaptions": True, "commentBoxes": True},
        "clips": False, "channelLabel": "label", "asrGlossary": ["/g.json"],
    }  # fmt: skip
    root = write(tmp_path / "edit", value)
    assert video_config.main([str(root)]) == 0
    assert json.loads(capsys.readouterr().out) == value
    assert caption_palette.intent(root) == {"gradientTop": "#B6DF9E", "gradientBottom": "#6DBE3C"}
    assert source_vertical.intent(root) == (9, 16)
    assert source_comment_clean.intent(root) is True
    assert video_config.caption_layout(root) == (True, {
        "version": 1, **LAYOUT,
        "speaker": {**ICON, "font": "/f.ttf", "fontSha256": "b" * 64, "iconX": 1, "iconY": 2,
                    "iconSize": 3, "nameSize": 3},
    })  # fmt: skip
    assert video_config.delivery_audio(root) == (
        True, {"version": 1, "source": "original-mix", "intent": "kept"}
    )  # fmt: skip
    assert video_config.value(root, "clips", True) is False
    with pytest.raises(SystemExit, match="Usage"):
        video_config.main([])


def test_the_config_reaches_captions_json_and_keeps_the_voice_by_default(tmp_path: Path) -> None:
    root = write(tmp_path / "edit", {
        "version": 1, "captions": {"layout": LAYOUT},
        "audio": {"delivery": "vocals", "loudness": {"targetLufs": -16, "truePeakDbtp": -2}},
    })  # fmt: skip
    assert caption_layout.captions_settings({"version": 1}, root) == {
        "version": 1, "layout": {"version": 1, **LAYOUT},
        "voiceLoudness": {"targetLufs": -16, "truePeakDbtp": -2},
        "voiceRepair": True, "voiceDeesser": True, "voiceJudge": True,
    }  # fmt: skip
    assert (
        source_vertical.intent(write(tmp_path / "e2", {"version": 1, "orientation": "source"}))
        is None
    )


def test_a_stack_gives_its_panels_and_what_it_leaves_out() -> None:
    assert video_config.stack({
        "stack": [{"crop": [0, 8, 4, 4], "height": 1000},
                  {"crop": [4, 8, 2, 4], "height": 920, "width": 812}],
        "leftOut": [[0, 0, 6, 8]],
    }) == ([((0, 8, 4, 4), 1000, 1080), ((4, 8, 2, 4), 920, 812)], [(0, 0, 6, 8)])  # fmt: skip


def test_a_stack_panel_s_width_leaves_even_sides() -> None:
    with pytest.raises(ReplayError, match="leaves even sides"):
        video_config.stack({
            "stack": [{"crop": [0, 8, 4, 4], "height": 960},
                      {"crop": [4, 8, 2, 4], "height": 960, "width": 814}],
        })  # fmt: skip
    with pytest.raises(ReplayError, match="leaves even sides"):
        video_config.stack({
            "stack": [{"crop": [0, 8, 4, 4], "height": 960},
                      {"crop": [4, 8, 2, 4], "height": 960, "width": 1084}],
        })  # fmt: skip
    with pytest.raises(ReplayError, match="each a crop and a height"):
        video_config.stack({
            "stack": [{"crop": [0, 8, 4, 4], "height": 960},
                      {"crop": [4, 8, 2, 4], "height": 960, "blur": 8}],
        })  # fmt: skip


def test_a_caption_fill_stays_out_of_captions_json(tmp_path: Path) -> None:
    root = write(tmp_path / "edit", {"version": 1, "captions": {"fill": "#C0C4E1"}})
    assert video_config.value(root, "fill", None) == "#C0C4E1"
    assert "plainFill" not in caption_layout.captions_settings({"version": 1}, root)


def test_a_setting_held_by_both_the_config_and_its_side_file_is_refused(tmp_path: Path) -> None:
    root = write(tmp_path / "edit", {"version": 1, "orientation": "source"})
    (root / "reframe.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ReplayError, match="orientation is set by both"):
        source_vertical.intent(root)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([], "object with version 1"),
        ({"version": 1, "colour": 1}, "unknown keys colour"),
        ({"version": 1, "orientation": "portrait"}, "orientation is"),
        ({"version": 1, "orientation": {"stack": "panels"}}, "orientation is"),
        ({"version": 1, "orientation": {"stack": [], "other": 1}}, "orientation is"),
        (
            {"version": 1, "orientation": {"stack": [{"crop": [0, 0, 2, 2], "height": 1920}]}},
            "at least two panels",
        ),
        (
            {
                "version": 1,
                "orientation": {
                    "stack": [
                        {"crop": [0, 0, 2, 2], "height": 960},
                        {"crop": [0, 0, 2, 2], "height": 950},
                    ]
                },
            },
            "add up to 1920",
        ),
        (
            {
                "version": 1,
                "orientation": {
                    "stack": [
                        {"crop": [1, 0, 2, 2], "height": 960},
                        {"crop": [0, 0, 2, 2], "height": 960},
                    ]
                },
            },
            "even source pixels",
        ),
        (
            {
                "version": 1,
                "orientation": {
                    "stack": [
                        {"crop": [0, 0, 2, 2], "height": 960},
                        {"crop": [0, 0, 2, 2], "height": 960},
                    ],
                    "leftOut": "top",
                },
            },
            "leftOut is a list",
        ),
        (
            {
                "version": 1,
                "orientation": {
                    "stack": [
                        {"crop": [0, 0, 4, 4], "height": 960},
                        {"crop": [0, 8, 4, 4], "height": 960},
                    ],
                    "leftOut": [[0, 2, 4, 2]],
                },
            },
            "shows what leftOut",
        ),
        ({"version": 1, "captions": {"fill": "white"}}, "captions.fill"),
        ({"version": 1, "cut": {"speakerOnly": "yes"}}, "cut.speakerOnly must be true or false"),
        ({"version": 1, "speakers": {"count": 9}}, "speakers.count is 1 to 8"),
        ({"version": 1, "speakers": {"icon": "/i"}}, "icon needs the speaker's name"),
        ({"version": 1, "speakers": {"bad": 1}}, "speakers takes only"),
        ({"version": 1, "speakers": {"count": 3, "roster": []}}, "roster lists at least two"),
        (
            {"version": 1, "speakers": {"count": 3, "roster": [ROSTERED, {**ROSTERED, "id": "b"}]}},
            "speakers.count is the roster's length",
        ),
        (
            {"version": 1, "speakers": {"count": 2, "roster": [ROSTERED, ROSTERED]}},
            "two rostered speakers share an id",
        ),
        (
            {
                "version": 1,
                "speakers": {
                    "count": 2,
                    "roster": [ROSTERED, {**ROSTERED, "id": "b", "color": "green"}],
                },
            },
            "colour is #RRGGBB",
        ),  # fmt: skip
        (
            {
                "version": 1,
                "speakers": {
                    "count": 2,
                    "roster": [ROSTERED, {**ROSTERED, "id": "b", "enroll": []}],
                },
            },
            "enrolls a stretch it talks in",
        ),  # fmt: skip
        (
            {
                "version": 1,
                "speakers": {
                    "count": 2,
                    "roster": [ROSTERED, {**ROSTERED, "id": "b", "enroll": [[5.0, 4.0]]}],
                },
            },
            "end after start",
        ),  # fmt: skip
        (
            {
                "version": 1,
                "speakers": {"count": 2, "roster": [ROSTERED, {"id": "b", "name": "B"}]},
            },
            "a rostered speaker is {id, name, color, enroll}",
        ),  # fmt: skip
        (
            {
                "version": 1,
                "speakers": {
                    "count": 2,
                    "roster": [ROSTERED, {**ROSTERED, "id": " ", "name": "B"}],
                },
            },
            "needs an id and a name",
        ),  # fmt: skip
        ({"version": 1, "captions": {"layout": {"nameplate": {}}}}, "nameplate needs"),
        ({"version": 1, "audio": {"delivery": "music"}}, "vocals or original-mix"),
        ({"version": 1, "audio": {"delivery": "original-mix"}}, "why the music is kept"),
        (
            {
                "version": 1,
                "audio": {"delivery": "original-mix", "intent": video_config.SESSION_BGM_INTENT},
            },
            "needs a reason recorded for this recording",
        ),  # fmt: skip
        ({"version": 1, "audio": {"loudness": {"targetLufs": -18}}}, "numeric targetLufs"),
        ({"version": 1, "audio": {"deesser": "yes"}}, "audio.deesser must be true or false"),
        ({"version": 1, "audio": {"judge": 1}}, "audio.judge must be true or false"),
        ({"version": 1, "audio": {"repair": "on"}}, "audio.repair must be true or false"),
        ({"version": 1, "audio": {"restore": True}}, "audio takes only"),
        ({"version": 1, "cut": {"nonSpeech": "yes"}}, "cut.nonSpeech must be true or false"),
        ({"version": 1, "cleanup": {"sourceCaptions": 1}}, "true or false"),
        ({"version": 1, "cleanup": {"commentBoxes": "yes"}}, "true or false"),
        ({"version": 1, "cleanup": {"overlays": []}}, "cleanup.overlays is a non-empty list"),
        ({"version": 1, "cleanup": {"overlays": [[1, 2, 4, 4]]}}, "even source pixels"),
        ({"version": 1, "clips": 0}, "clips must be true or false"),
        ({"version": 1, "channelLabel": " "}, "channelLabel is a non-empty string"),
        ({"version": 1, "asrGlossary": ["relative.json"]}, "absolute paths"),
        ({"version": 1, "verticals": {"inset": [1, 2, 3]}}, "needs inset"),
        ({"version": 1, "verticals": {"inset": [0, 0, 1, 9], "ranges": [[0, 1]]}}, "needs inset"),
        ({"version": 1, "verticals": {"inset": [0, 0, 9, 9], "ranges": []}}, "start, end"),
        ({"version": 1, "verticals": {"inset": [0, 0, 9, 9], "ranges": [[5, 2]]}}, "start, end"),
    ],
)
def test_malformed_configs_name_the_offending_key(value: object, message: str) -> None:
    with pytest.raises(ReplayError, match=message):
        video_config.validated(value)


def channel_pipeline(tmp_path: Path, config: dict[str, object]) -> steps.Pipeline:
    original = tmp_path / "original"
    original.mkdir(parents=True)
    (original / "channel.json").write_text('{"channel_id": "UC1"}', encoding="utf-8")
    root = write(tmp_path / "edit", config)
    (root / "edit-config.json").write_text("{}", encoding="utf-8")
    return steps.Pipeline(tmp_path / "pipeline.json", {"editRoot": str(root)})


def test_the_channel_label_is_set_once_from_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = channel_pipeline(tmp_path, {"version": 1, "channelLabel": "かしすみるく"})
    monkeypatch.setattr(
        captions, "load_config", lambda _root: type("C", (), {"source": tmp_path / "original/x"})
    )
    calls: list[list[str]] = []

    def request(action: list[str]) -> dict[str, object]:
        calls.append(action)
        return {"version": 1, "channels": {"UC1": {"label": "old"}}}

    assert captions.channel_label(pipeline, request=request) == {
        "channelLabel": {"channelId": "UC1", "label": "かしすみるく"}
    }
    assert calls == [["list"], ["set", "UC1", "かしすみるく"]]
    assert (
        captions.channel_label(
            channel_pipeline(tmp_path / "plain", {"version": 1}), request=request
        )
        == {}
    )


def test_the_judge_reaches_captions_json_only_when_enabled(tmp_path: Path) -> None:
    on = write(tmp_path / "on", {"version": 1, "audio": {"judge": True}})
    off = write(
        tmp_path / "off",
        {"version": 1, "audio": {"judge": False, "deesser": False, "repair": False}},
    )
    assert caption_layout.captions_settings({"version": 1}, on) == {
        "version": 1, "voiceJudge": True, "voiceDeesser": True, "voiceRepair": True,
    }  # fmt: skip
    assert caption_layout.captions_settings({"version": 1}, off) == {"version": 1}


def test_computation_only_voice_correction_is_the_config_default(tmp_path: Path) -> None:
    plain = write(tmp_path / "plain", {"version": 1})
    assert caption_layout.captions_settings({"version": 1}, plain) == {
        "version": 1, "voiceRepair": True, "voiceDeesser": True, "voiceJudge": True,
    }  # fmt: skip


def test_the_deesser_reaches_captions_json_only_when_enabled(tmp_path: Path) -> None:
    on = write(tmp_path / "on", {"version": 1, "audio": {"deesser": True}})
    off = write(
        tmp_path / "off",
        {"version": 1, "audio": {"deesser": False, "judge": False, "repair": False}},
    )
    assert caption_layout.captions_settings({"version": 1}, on) == {
        "version": 1, "voiceDeesser": True, "voiceJudge": True, "voiceRepair": True,
    }  # fmt: skip
    assert caption_layout.captions_settings({"version": 1}, off) == {"version": 1}


def test_cleanup_overlays_give_their_boxes() -> None:
    config = {"version": 1, "cleanup": {"sourceCaptions": True, "overlays": [[24, 268, 696, 64]]}}
    assert video_config.validated(config) == config
    assert video_config.overlays([[24, 268, 696, 64], [0, 0, 2, 2]]) == [
        (24, 268, 696, 64), (0, 0, 2, 2),
    ]  # fmt: skip


def test_verticals_give_the_inset_and_float_ranges() -> None:
    assert video_config.verticals({"inset": [1356, 680, 312, 324], "ranges": [[238, 840.5]]}) == (
        (1356, 680, 312, 324),
        [(238.0, 840.5)],
    )


def test_a_speech_edit_names_words_respellings_and_spans_to_silence() -> None:
    wanted = {"cut": ["フォロー"], "omit": ["シェアハピ"], "replace": [["コシアン", "こしあん"]],
              "mute": [{"source": [1146.38, 1147.43], "text": "フォローありがとう"}]}  # fmt: skip
    assert video_config.validated({"version": 1, "speechEdit": wanted})["speechEdit"] == wanted
    assert video_config.speech_edit({"cut": ["ハートミー"]}) == {"cut": ["ハートミー"]}


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({}, "speechEdit takes"),
        ([], "speechEdit takes"),
        ({"cuts": ["a"]}, "speechEdit takes"),
        ({"cut": "フォロー"}, "speechEdit.cut is a list of words"),
        ({"omit": [" "]}, "speechEdit.omit is a list of words"),
        ({"cut": ["a\nb"]}, "speechEdit.cut is a list of words"),
        ({"replace": [["コシアン"]]}, r"speechEdit.replace is a list of \[word, respelling\]"),
        ({"replace": "x"}, r"speechEdit.replace is a list of \[word, respelling\]"),
        ({"mute": [{"source": [2.0, 1.0], "text": "a"}]}, "speechEdit.mute is a list"),
        ({"mute": [{"source": [1, 2]}]}, "speechEdit.mute is a list"),
        ({"mute": [{"source": [True, 2], "text": "a"}]}, "speechEdit.mute is a list"),
        ({"mute": [{"source": [1, 2], "text": " "}]}, "speechEdit.mute is a list"),
        ({"mute": {"source": [1, 2], "text": "a"}}, "speechEdit.mute is a list"),
    ],
)
def test_a_malformed_speech_edit_is_refused(value: object, message: str) -> None:
    with pytest.raises(ReplayError, match=message):
        video_config.validated({"version": 1, "speechEdit": value})


def test_a_fitted_screen_is_a_bust_intent_with_the_whole_picture(tmp_path: Path) -> None:
    """``picture: "screen"`` only means something beside the bust's measured window."""
    fitted = {"aspect": [9, 16], "follow": "bust", "inset": [1400, 540, 520, 520],
              "picture": "screen"}  # fmt: skip
    checked = video_config.validated({"version": 1, "orientation": fitted})
    assert checked["orientation"] == fitted
    with pytest.raises(ReplayError, match="orientation.picture is"):
        video_config.validated({"version": 1, "orientation": {**fitted, "picture": "whole"}})
    with pytest.raises(ReplayError, match="only means something beside the bust"):
        video_config.validated(
            {
                "version": 1,
                "orientation": {"aspect": [9, 16], "follow": "fixed", "picture": "screen"},
            }
        )
