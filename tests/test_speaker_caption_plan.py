import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from replay import caption_layout_file, caption_plan
from replay import speaker_caption_plan as speakers
from replay.core import ReplayError
from replay.speaker_reconcile import DiarizedSegment
from replay.speaker_subtitles import SpeakerCue

FIXTURES = Path(__file__).parent / "fixtures"
VIDEO = {
    "width": 1920, "height": 1080, "r_frame_rate": "30/1", "nb_frames": "300",
    "start_time": "0.000000",
}  # fmt: skip
CUES = (
    SpeakerCue(2.0, 2.74, "middle", "こん"),
    SpeakerCue(2.74, 4.3, "middle", "こんば"),
    SpeakerCue(4.3, 5.6, "middle", "こんばんは"),
    SpeakerCue(3.0, 4.0, "left", "やあ"),
    SpeakerCue(3.5, 4.5, "unassigned", "うん"),
    SpeakerCue(3.6, 4.6, "unassigned", "あ"),
    SpeakerCue(6.01, 6.02, "right", "え"),
    SpeakerCue(7.0, 8.0, "right", "おはようございますみなさん元気ですか"),
)


def ffprobe(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, json.dumps({"streams": [VIDEO]}), "")

    monkeypatch.setattr(subprocess, "run", run)


def built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: object = None
) -> tuple[dict[str, object], dict[str, Path], int]:
    ffprobe(monkeypatch)
    used = {"left", "middle", "right"}
    return speakers.build(CUES, table or speakers.default_table(used), tmp_path / "m.mp4",
                          burned=False, ffprobe="probe")  # fmt: skip


def test_the_lane_style_is_the_fixtures_scaled_style_20() -> None:
    fixture = json.loads((FIXTURES / "caption-plan-v2.json").read_text(encoding="utf-8"))
    style = speakers.lane_style(1920)
    assert {key: round(value, 6) if isinstance(value, float) else value
            for key, value in style.items()} == fixture["style"]  # fmt: skip


def test_lane_colours_mix_halfway_to_white() -> None:
    assert [speakers.lighter(c) for c in ("#C48CFF", "#7CDC8C", "#6CD4FF")] == [
        "#E2C6FF", "#BEEEC6", "#B6EAFF"
    ]  # fmt: skip


def test_the_lane_base_is_the_bottom_mode_position() -> None:
    assert speakers.lane_base(1080, 40.0) == pytest.approx(-418.0723276723277, abs=1e-9)


def test_growing_cues_reveal_one_title_per_speaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, icons, dropped = built(tmp_path, monkeypatch)
    assert icons == {}
    assert dropped == 1  # "え" shows on no frame
    base = speakers.lane_base(1080, 40.0)
    assert plan["titles"] == [
        {"text": "こんばんは", "startFrame": 60, "endFrame": 168,
         "graphemeFrames": [60, 71, 83, 129, 148], "x": 180.0, "y": base,
         "speaker": "middle"},
        {"text": "やあ", "startFrame": 90, "endFrame": 120, "graphemeFrames": [90, 105],
         "x": -310.0, "y": base, "speaker": "left"},
        {"text": "うん", "startFrame": 105, "endFrame": 135, "graphemeFrames": [105, 120],
         "x": 0.0, "y": base},
        {"text": "あ", "startFrame": 108, "endFrame": 138, "graphemeFrames": [108], "x": 0.0,
         "y": base},
        {"text": "おはようございますみなさ\nん元気ですか", "startFrame": 210, "endFrame": 240,
         "graphemeFrames": [210, 211, 213, 215, 216, 218, 220, 221, 223, 225, 226, 228, 228,
                           230, 231, 233, 235, 236, 238],
         "x": 690.0, "y": base, "speaker": "right"},
    ]  # fmt: skip
    assert plan["speakers"] == [
        {"id": "left", "name": "左", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
         "laneX": -310.0},
        {"id": "middle", "name": "中央", "colorTop": "#BEEEC6", "colorBottom": "#7CDC8C",
         "laneX": 180.0},
        {"id": "right", "name": "右", "colorTop": "#B6EAFF", "colorBottom": "#6CD4FF",
         "laneX": 690.0},
    ]  # fmt: skip
    resolved = caption_layout_file.resolve(plan, {"version": 1, "mode": "plan"}, None)
    assert resolved[3]["y"] == pytest.approx(base + 72.32767232767233 + 12, abs=1e-9)


def test_icons_are_pinned_beside_the_plan_with_the_derived_speakers_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    icon = FIXTURES / "synthetic-multi.speaker-left.png"
    table = {"speakers": [
        {"id": "left", "name": "ひだり", "color": "#112233", "icon": str(icon),
         "iconSha256": hashlib.sha256(icon.read_bytes()).hexdigest()},
        {"id": "middle", "name": "まんなか"}, {"id": "right", "name": "みぎ"},
    ]}  # fmt: skip
    plan, icons, _ = built(tmp_path, monkeypatch, table)
    assert icons == {"m.speaker-left.png": icon}
    written = speakers.write(plan, tmp_path / "m.mp4", icons)
    assert [path.name for path in written] == [
        "m.speaker-left.png", "m.captions.json", "m.srt.speakers.json"
    ]  # fmt: skip
    assert (tmp_path / "m.speaker-left.png").read_bytes() == icon.read_bytes()
    assert caption_plan.validate(json.loads((tmp_path / "m.captions.json").read_text("utf-8")))
    assert json.loads((tmp_path / "m.srt.speakers.json").read_text(encoding="utf-8")) == {
        "speakers": {"left": {"label": "ひだり", "color": "#112233"},
                     "middle": {"label": "まんなか", "color": "#7CDC8C"},
                     "right": {"label": "みぎ", "color": "#6CD4FF"}}
    }  # fmt: skip
    assert speakers.write(plan, tmp_path / "m.mp4", icons) == written


def test_an_icon_of_another_digest_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    icon = FIXTURES / "synthetic-multi.speaker-left.png"
    table = {"speakers": [{"id": "left", "name": "a", "icon": str(icon), "iconSha256": "0" * 64},
                          {"id": "middle", "name": "b"}, {"id": "right", "name": "c"}]}  # fmt: skip
    plan, icons, _ = built(tmp_path, monkeypatch, table)
    with pytest.raises(ReplayError, match="is not speaker left's icon"):
        speakers.write(plan, tmp_path / "m.mp4", icons)


def test_one_speaker_is_not_a_version_2_plan(tmp_path: Path) -> None:
    cues = (SpeakerCue(0, 1, "left", "あ"), SpeakerCue(1, 2, "unassigned", "い"))
    with pytest.raises(ReplayError, match="Fewer than two speakers"):
        speakers.build(cues, {}, tmp_path / "m.mp4", burned=False, ffprobe="probe")


def test_a_speaker_missing_from_the_table_is_refused(tmp_path: Path) -> None:
    table = {"speakers": [{"id": "left", "name": "a"}, {"id": "middle", "name": "b"}]}
    with pytest.raises(ReplayError, match=r"Speakers \['right'\] are not in the speaker table"):
        speakers.build(CUES, table, tmp_path / "m.mp4", burned=False, ffprobe="probe")


def test_a_table_out_of_lane_order_is_refused(tmp_path: Path) -> None:
    table = {"speakers": [{"id": "middle", "name": "b"}, {"id": "left", "name": "a"}]}
    with pytest.raises(ReplayError, match="each lane once, left to right"):
        speakers.speaker_table(table, {"left"})


def test_a_table_entry_of_an_unknown_lane_is_refused() -> None:
    with pytest.raises(ReplayError, match="A speaker has id"):
        speakers.speaker_table({"speakers": [{"id": "far", "name": "x"}]}, set())


def test_an_icon_without_its_digest_is_refused() -> None:
    table = {"speakers": [{"id": "left", "name": "a", "icon": "/i.png"}]}
    with pytest.raises(ReplayError, match="icon with its SHA-256"):
        speakers.speaker_table(table, set())


def test_a_relative_icon_is_refused() -> None:
    table = {"speakers": [{"id": "left", "name": "a", "icon": "i.png", "iconSha256": "0"}]}
    with pytest.raises(ReplayError, match="absolute path"):
        speakers.speaker_table(table, set())


def test_the_cli_writes_beside_the_movie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cues = tmp_path / "cues.csv"
    cues.write_text("start,end,speaker,text\n2.0,3.0,left,あ\n2.5,3.5,right,い\n", encoding="utf-8")
    ffprobe(monkeypatch)
    assert speakers.main(["build", str(cues), str(tmp_path / "m.mp4"), "--burned"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [str(tmp_path / "m.captions.json"), str(tmp_path / "m.srt.speakers.json"),
                     '{"titles": 2, "unshown": 0}']  # fmt: skip
    plan = json.loads((tmp_path / "m.captions.json").read_text(encoding="utf-8"))
    assert plan["burned"] is True
    assert [item["id"] for item in plan["speakers"]] == ["left", "right"]


def test_the_cli_reads_a_speaker_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cues = tmp_path / "cues.csv"
    cues.write_text("start,end,speaker,text\n2.0,3.0,left,あ\n2.5,3.5,middle,い\n", "utf-8")
    table = tmp_path / "speakers.json"
    listed = {"speakers": [{"id": "left", "name": "L"}, {"id": "middle", "name": "M"}]}
    table.write_text(json.dumps(listed), "utf-8")
    ffprobe(monkeypatch)
    assert speakers.main(["build", str(cues), str(tmp_path / "m.mp4"), "--unburned",
                          "--speakers", str(table)]) == 0  # fmt: skip
    capsys.readouterr()
    plan = json.loads((tmp_path / "m.captions.json").read_text(encoding="utf-8"))
    assert [item["name"] for item in plan["speakers"]] == ["L", "M"]


def test_a_geometry_places_columns_at_the_top(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffprobe(monkeypatch)
    cues = (SpeakerCue(1.0, 2.0, "left", "あいうえおかきくけこ"),
            SpeakerCue(1.0, 2.0, "right", "や"),
            SpeakerCue(3.0, 4.0, "unassigned", "うん"))  # fmt: skip
    geometry = speakers.Geometry(lanes={"left": -270.0, "right": 270.0}, font_size=52.0, wrap=9,
                                 top=272.0, unassigned_top=700.0)  # fmt: skip
    table = speakers.default_table({"left", "right"})
    plan, _, _ = speakers.build(cues, table, tmp_path / "m.mp4", burned=False, ffprobe="probe",
                                geometry=geometry)  # fmt: skip
    assert plan["style"] == speakers.lane_style(1080, 52.0)
    assert plan["titles"] == [
        {"text": "あいうえお\nかきくけこ", "startFrame": 30, "endFrame": 60,
         "graphemeFrames": [30, 33, 36, 39, 42, 42, 45, 48, 51, 54, 57], "x": -270.0,
         "y": 183.68, "speaker": "left"},
        {"text": "や", "startFrame": 30, "endFrame": 60, "graphemeFrames": [30], "x": 270.0,
         "y": 183.68, "speaker": "right"},
        {"text": "うん", "startFrame": 90, "endFrame": 120, "graphemeFrames": [90, 105], "x": 0.0,
         "y": -244.31999999999994},
    ]  # fmt: skip
    resolved = caption_layout_file.resolve(plan, {"version": 1, "mode": "top", "margin": 272}, None)
    assert resolved[1]["y"] == pytest.approx(183.68, abs=1e-9)


def test_geometry_rows_put_each_speaker_at_its_own_top(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffprobe(monkeypatch)
    cues = (SpeakerCue(1.0, 2.0, "left", "や"), SpeakerCue(1.0, 2.0, "right", "うん"))
    geometry = speakers.Geometry(lanes={"left": -270.0, "right": 270.0}, font_size=52.0, wrap=9,
                                 top=272.0, unassigned_top=700.0,
                                 tops={"left": 272.0, "right": 465.0})  # fmt: skip
    plan, _, _ = speakers.build(cues, speakers.default_table({"left", "right"}), tmp_path / "m.mp4",
                                burned=False, ffprobe="probe", geometry=geometry)  # fmt: skip
    titles = plan["titles"]
    assert isinstance(titles, list)
    assert [(title["speaker"], title["y"]) for title in titles] == [
        ("left", 183.68), ("right", -9.319999999999936)
    ]  # fmt: skip


def test_a_geometry_must_place_every_speaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffprobe(monkeypatch)
    cues = (SpeakerCue(1.0, 2.0, "left", "や"), SpeakerCue(1.0, 2.0, "right", "や"))
    with pytest.raises(ReplayError, match="places each speaker"):
        speakers.build(cues, speakers.default_table({"left", "right"}), tmp_path / "m.mp4",
                       burned=False, ffprobe="probe",
                       geometry=speakers.Geometry(lanes={"left": 0.0}))  # fmt: skip


def test_left_aligned_rows_carry_each_icons_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ffprobe(monkeypatch)
    icon = FIXTURES / "synthetic-multi.speaker-left.png"
    table = {"speakers": [
        {"id": "left", "name": "ひだり", "icon": str(icon),
         "iconSha256": hashlib.sha256(icon.read_bytes()).hexdigest(),
         "iconBox": [24, 48, 160, 224]},
        {"id": "right", "name": "みぎ"},
    ]}  # fmt: skip
    cues = (SpeakerCue(1.0, 2.0, "left", "や"), SpeakerCue(1.0, 2.0, "right", "ね"),
            SpeakerCue(3.0, 4.0, "unassigned", "うん"))  # fmt: skip
    geometry = speakers.Geometry(lanes={"left": -332.0, "right": -332.0}, font_size=52.0, wrap=9,
                                 top=48.0, unassigned_top=544.0,
                                 tops={"left": 48.0, "right": 296.0}, left=True)  # fmt: skip
    plan, _, _ = speakers.build(cues, table, tmp_path / "m.mp4", burned=False, ffprobe="probe",
                                geometry=geometry)  # fmt: skip
    titles, table_out = plan["titles"], plan["speakers"]
    assert isinstance(titles, list)
    assert isinstance(table_out, list)
    assert [(title.get("speaker"), title.get("alignment")) for title in titles] == [
        ("left", "left"), ("right", "left"), (None, None)
    ]  # fmt: skip
    assert table_out[0] == {
        "id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
        "laneX": -332.0, "icon": "m.speaker-left.png",
        "iconSha256": hashlib.sha256(icon.read_bytes()).hexdigest(), "iconBox": [24, 48, 160, 224],
    }  # fmt: skip


def test_a_title_ends_by_the_movies_last_frame() -> None:
    chain = [SpeakerCue(9.0, 10.016, "left", "やったー")]
    assert speakers.title(chain, 30, frames=300) == {
        "text": "やったー", "startFrame": 270, "endFrame": 300,
        "graphemeFrames": [270, 277, 285, 293],
    }  # fmt: skip


def version_one(tmp_path: Path) -> dict[str, object]:
    """The fixture plan (three titles, 0.47-5.23 s) as a validated version 1."""
    return caption_plan.validate(
        json.loads((FIXTURES / "caption-plan-v1.json").read_text(encoding="utf-8"))
    )


def test_two_diarized_voices_recolour_the_titles_and_add_the_table() -> None:
    plan = version_one(Path())
    segments = (DiarizedSegment(0.0, 1.5, 0), DiarizedSegment(1.5, 6.0, 1))
    result = speakers.recoloured(plan, segments, ())
    assert result is not None and result["version"] == caption_plan.SPEAKERS_VERSION
    titles = result["titles"]
    assert isinstance(titles, list)
    # 0.47-1.13 s is the first voice alone, 1.33-4.0 s both, 4.0-5.23 s the second alone.
    assert [title.get("speaker") for title in titles] == ["left", None, "middle"]
    assert result["speakers"] == [
        {"id": "left", "name": "左", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
         "laneX": -310.0},
        {"id": "middle", "name": "中央", "colorTop": "#BEEEC6", "colorBottom": "#7CDC8C",
         "laneX": 180.0},
    ]  # fmt: skip


def test_the_cuts_move_the_title_back_to_the_source_clock() -> None:
    plan = version_one(Path())
    segments = (DiarizedSegment(0.0, 1.5, 0), DiarizedSegment(1.5, 6.0, 1))
    # 60 source frames (0-1.99 s) removed: every title moves two seconds later in the source,
    # where only the second voice speaks, so the plan stays single-speaker.
    assert speakers.recoloured(plan, segments, ((0, 59),)) is None


def test_one_diarized_voice_keeps_the_single_speaker_plan() -> None:
    plan = version_one(Path())
    assert speakers.recoloured(plan, (DiarizedSegment(0.0, 6.0, 3),), ()) is None


def test_a_version_two_plan_is_left_alone() -> None:
    plan = version_one(Path())
    second = speakers.recoloured(
        plan, (DiarizedSegment(0.0, 1.5, 0), DiarizedSegment(1.5, 6.0, 1)), ()
    )
    assert second is not None
    assert speakers.recoloured(second, (DiarizedSegment(0.0, 6.0, 0),), ()) is None


def test_a_fourth_diarized_voice_stays_unassigned() -> None:
    plan = version_one(Path())
    # Three voices each hold one title; the fourth speaks only after the last title, so the three
    # lanes are taken and it has nowhere to go.
    segments = (
        DiarizedSegment(0.4, 1.2, 0), DiarizedSegment(1.3, 4.0, 1),
        DiarizedSegment(4.0, 5.3, 2), DiarizedSegment(5.5, 6.0, 3),
    )  # fmt: skip
    result = speakers.recoloured(plan, segments, ())
    assert result is not None
    table = result["speakers"]
    assert isinstance(table, list)
    assert [item["id"] for item in table] == ["left", "middle", "right"]
    titles = result["titles"]
    assert isinstance(titles, list)
    assert [title.get("speaker") for title in titles] == ["left", "middle", "right"]


def plan_with_titles() -> dict[str, object]:
    """A version-1 plan of three titles, one in each of three voices' stretches."""
    return {
        "version": 1,
        "clock": "delivery",
        "movie": "d-review.mp4",
        "burned": False,
        "rate": 30,
        "width": 1080,
        "height": 1920,
        "frames": 600,
        "style": {
            "fontName": "NotoSansJP-Thin_Bold",
            "fontSize": 40.0,
            "faceGrow": 0.3,
            "keyline": 1.36,
            "whiteBorder": 9.5,
            "rim": 12.3,
            "shadowOpacity": 0.7,
            "shadowOffsetY": 15.0,
            "shadowSigma": 5.3,
            "gradientTop": "#97D8F7",
            "gradientBottom": "#2FB0EE",
            "topLocation": 0.2688,
            "bottomLocation": 0.3944,
            "outputGamma": 1.961,
        },
        "nameplate": None,
        "titles": [
            {
                "text": "こんばんは",
                "startFrame": 60,
                "endFrame": 120,
                "x": 0,
                "y": 700.5,
                "graphemeFrames": [60, 66, 72, 78, 84],
            },
            {
                "text": "やあ",
                "startFrame": 300,
                "endFrame": 360,
                "x": 0,
                "y": 700.5,
                "graphemeFrames": [300, 330],
            },
            {
                "text": "おはよう",
                "startFrame": 540,
                "endFrame": 600,
                "x": 0,
                "y": 700.5,
                "graphemeFrames": [540, 555, 570, 585],
            },
        ],
    }


def test_a_roster_names_each_voice_and_its_colour() -> None:
    """The roster's names and colours, not the lanes', so a voice is its person."""
    segments = (
        DiarizedSegment(1.0, 5.0, 7),
        DiarizedSegment(9.0, 13.0, 3),
        DiarizedSegment(17.0, 21.0, 9),
    )
    roster = [
        {"id": "kasumi", "name": "Kumadoji Kasumi", "color": "#3FBF5F",
         "enroll": [[2.0, 4.0]]},
        {"id": "mirai", "name": "Mirai-cha", "color": "#A855F7",
         "enroll": [[10.0, 12.0]]},
        {"id": "cassis", "name": "Kashisumiruku", "color": "#4FC3F7",
         "enroll": [[18.0, 20.0]]},
    ]  # fmt: skip
    found = speakers.rostered(plan_with_titles(), segments, (), roster)
    assert found is not None
    assert [title["speaker"] for title in cast("list[dict[str, Any]]", found["titles"])] == [
        "kasumi",
        "mirai",
        "cassis",
    ]
    table = {item["id"]: item for item in cast("list[dict[str, Any]]", found["speakers"])}
    assert table["kasumi"]["name"] == "Kumadoji Kasumi"
    assert table["kasumi"]["colorBottom"] == "#3FBF5F"
    assert table["mirai"]["colorBottom"] == "#A855F7"
    assert table["cassis"]["colorBottom"] == "#4FC3F7"


def test_two_speakers_enrolled_in_one_voice_are_refused() -> None:
    segments = (DiarizedSegment(1.0, 5.0, 7), DiarizedSegment(9.0, 13.0, 3))
    roster = [
        {"id": "a", "name": "A", "color": "#3FBF5F", "enroll": [[2.0, 4.0]]},
        {"id": "b", "name": "B", "color": "#A855F7", "enroll": [[3.0, 4.5]]},
    ]
    with pytest.raises(ReplayError, match="Two speakers enrolled in one voice"):
        speakers.rostered(plan_with_titles(), segments, (), roster)


def test_an_enrolled_stretch_no_voice_covers_is_refused() -> None:
    segments = (DiarizedSegment(1.0, 5.0, 7), DiarizedSegment(9.0, 13.0, 3))
    roster = [
        {"id": "a", "name": "A", "color": "#3FBF5F", "enroll": [[2.0, 4.0]]},
        {"id": "b", "name": "B", "color": "#A855F7", "enroll": [[30.0, 31.0]]},
    ]
    with pytest.raises(ReplayError, match="No single voice speaks"):
        speakers.rostered(plan_with_titles(), segments, (), roster)
