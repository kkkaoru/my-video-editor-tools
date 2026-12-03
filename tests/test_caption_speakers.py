"""A delivery gets its speakers from another delivery's look, its titles on one of them."""

import json
from pathlib import Path
from typing import Any, cast

import pytest

from replay import caption_layout_file, caption_plan, caption_speakers
from replay.core import ReplayError
from replay.recordings import record

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def speakers_of(plan: dict[str, object]) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", plan["speakers"])


def titles_of(plan: dict[str, object]) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", plan["titles"])


def style_of(plan: dict[str, object]) -> dict[str, Any]:
    return cast("dict[str, Any]", plan["style"])


def movie(directory: Path, name: str = "target", plan: str = "caption-plan-v1.json") -> Path:
    target = directory / f"{name}.mp4"
    (directory / f"{name}.captions.json").write_text(
        json.dumps(fixture(plan), ensure_ascii=False), encoding="utf-8"
    )
    return target


def names(*values: str) -> list[str]:
    return list(values)


def test_every_title_takes_the_default_speaker_and_the_donor_colours() -> None:
    plan = caption_speakers.converted(
        fixture("caption-plan-v1.json"),
        fixture("caption-plan-v2.json"),
        names("みらいちゃ", "かしすくみるく", "熊童子かすみ"),
        "熊童子かすみ",
    )

    assert plan["version"] == 2
    assert [speaker["id"] for speaker in speakers_of(plan)] == ["left", "middle", "right"]
    assert [speaker["name"] for speaker in speakers_of(plan)] == [
        "みらいちゃ",
        "かしすくみるく",
        "熊童子かすみ",
    ]
    donor = fixture("caption-plan-v2.json")
    assert speakers_of(plan)[0]["colorBottom"] == donor["speakers"][0]["colorBottom"]
    assert {title["speaker"] for title in titles_of(plan)} == {"right"}
    assert style_of(plan) == donor["style"]


def test_the_donor_icons_and_their_frames_are_not_copied() -> None:
    donor = fixture("caption-plan-v2.json")
    donor["iconSpans"] = [
        {"speaker": "left", "box": [92, 652, 160, 224], "startFrame": 0, "endFrame": 30}
    ]
    donor["iconsHidden"] = [[0, 10]]

    plan = caption_speakers.converted(
        fixture("caption-plan-v1.json"), caption_plan.validate(donor), names("あ", "い"), "あ"
    )

    assert "iconSpans" not in plan
    assert "iconsHidden" not in plan
    assert not any("icon" in speaker for speaker in speakers_of(plan))


def test_a_separation_a_human_did_survives_a_rename() -> None:
    donor = fixture("caption-plan-v2.json")
    plan = caption_speakers.converted(donor, donor, names("くま", "みらい", "かすみ"), "くま")

    assert [title.get("speaker") for title in titles_of(plan)] == [
        title.get("speaker") for title in donor["titles"]
    ]


def test_titles_of_a_speaker_the_table_lost_go_back_to_unassigned() -> None:
    donor = fixture("caption-plan-v2.json")

    plan = caption_speakers.converted(donor, donor, names("あ", "い"), "あ")

    assert {title["speaker"] for title in titles_of(plan) if "speaker" in title} == {
        "left",
        "middle",
    }
    assert any("speaker" not in title for title in titles_of(plan))


@pytest.mark.parametrize(
    "value", [names("ひとり"), names("あ", "あ"), names("あ", "unassigned"), names(" ", "あ")]
)
def test_two_distinct_named_speakers_are_required(value: list[str]) -> None:
    with pytest.raises(ReplayError):
        caption_speakers.converted(fixture("caption-plan-v1.json"), None, value, value[0])


def test_the_default_speaker_is_one_of_them() -> None:
    with pytest.raises(ReplayError, match="default speaker"):
        caption_speakers.converted(fixture("caption-plan-v1.json"), None, names("あ", "い"), "う")


def test_without_a_donor_the_plan_keeps_its_own_look() -> None:
    plan = caption_speakers.converted(
        fixture("caption-plan-v1.json"), None, names("あ", "い"), "い"
    )

    assert style_of(plan) == fixture("caption-plan-v1.json")["style"]
    assert speakers_of(plan)[0]["colorBottom"] == style_of(plan)["gradientBottom"]


def test_the_labels_beside_the_movie_name_each_lane(tmp_path: Path) -> None:
    target = movie(tmp_path)
    plan = caption_speakers.converted(
        fixture("caption-plan-v1.json"), None, names("あ", "い"), "あ"
    )

    written = caption_speakers.write(target, plan)

    assert written == (tmp_path / "target.captions.json", tmp_path / "target.srt.speakers.json")
    labels = json.loads((tmp_path / "target.srt.speakers.json").read_text(encoding="utf-8"))
    assert labels["speakers"]["left"] == {
        "label": "あ",
        "color": speakers_of(plan)[0]["colorBottom"],
    }
    assert caption_plan.validate(json.loads(written[0].read_text(encoding="utf-8")))["version"] == 2


def test_apply_copies_the_donor_layout_and_preset(tmp_path: Path) -> None:
    target = movie(tmp_path)
    donor = movie(tmp_path, "donor", "caption-plan-v2.json")
    (tmp_path / "donor.caption-layout.json").write_text(
        json.dumps({"version": 1, "mode": "plan"}), encoding="utf-8"
    )
    (tmp_path / "donor.subtitle-preset.json").write_text(
        json.dumps({"version": 1, "preset": "mint"}), encoding="utf-8"
    )

    written = caption_speakers.apply(target, names("あ", "い"), "い", donor)

    assert [path.name for path in written] == [
        "target.captions.json", "target.srt.speakers.json", "target.caption-layout.json",
        "target.subtitle-preset.json"]  # fmt: skip
    assert json.loads((tmp_path / "target.subtitle-preset.json").read_text())["preset"] == "mint"
    assert json.loads((tmp_path / "target.caption-layout.json").read_text())["mode"] == "plan"


def test_a_preset_the_donor_does_not_name_is_set_aside(tmp_path: Path) -> None:
    target = movie(tmp_path)
    donor = movie(tmp_path, "donor", "caption-plan-v2.json")
    (tmp_path / "target.subtitle-preset.json").write_text(
        json.dumps({"version": 1, "preset": "mint"}), encoding="utf-8"
    )

    written = caption_speakers.apply(target, names("あ", "い"), "あ", donor)

    assert (tmp_path / "target.subtitle-preset.json").exists() is False
    assert (tmp_path / "target.subtitle-preset.json.bak").exists()
    assert written[-1].name == "target.subtitle-preset.json.bak"


def test_apply_without_a_donor_leaves_the_layout_and_preset_alone(tmp_path: Path) -> None:
    target = movie(tmp_path)
    (tmp_path / "target.subtitle-preset.json").write_text(
        json.dumps({"version": 1, "preset": "mint"}), encoding="utf-8"
    )

    written = caption_speakers.apply(target, names("あ", "い"), "あ")

    assert [path.name for path in written] == ["target.captions.json", "target.srt.speakers.json"]
    assert (tmp_path / "target.subtitle-preset.json").exists()


def test_the_command_writes_what_it_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = movie(tmp_path)
    donor = movie(tmp_path, "donor", "caption-plan-v2.json")

    status = caption_speakers.main([
        str(target), "--speaker", "みらいちゃ", "--speaker", "熊童子かすみ",
        "--default", "熊童子かすみ", "--from", str(donor)])  # fmt: skip

    assert status == 0
    assert str(tmp_path / "target.srt.speakers.json") in capsys.readouterr().out
    plan = json.loads((tmp_path / "target.captions.json").read_text(encoding="utf-8"))
    assert [speaker["name"] for speaker in speakers_of(plan)] == ["みらいちゃ", "熊童子かすみ"]


def test_the_donor_edit_settings_come_without_its_words_or_frames(tmp_path: Path) -> None:
    target = movie(tmp_path)
    donor = movie(tmp_path, "donor", "caption-plan-v2.json")
    (tmp_path / "target.caption-edits.json").write_text(
        json.dumps(
            {"version": 1, "offsetX": 0, "titles": [{"startFrame": 0, "text": "あ"}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (tmp_path / "donor.caption-edits.json").write_text(
        json.dumps(
            {
                "version": 1,
                "safeLeftPercent": 7.5,
                "safeRightPercent": 7.5,
                "label": {"share": 0.18},
                "typeOn": False,
                "titles": [{"startFrame": 9, "text": "い"}],
                "logo": {"image": "donor-logo.png", "box": [0, 0, 1, 1]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    written = caption_speakers.apply(target, names("あ", "い"), "あ", donor)

    assert written[-1].name == "target.caption-edits.json"
    edits = json.loads((tmp_path / "target.caption-edits.json").read_text(encoding="utf-8"))
    assert edits["safeLeftPercent"] == 7.5 and edits["label"] == {"share": 0.18}
    assert edits["typeOn"] is False
    assert edits["titles"] == [{"startFrame": 0, "text": "あ"}]
    assert "logo" not in edits


def test_icon_spans_sit_beside_each_caption_row() -> None:
    plan = fixture("caption-plan-v2.json")
    table = speakers_of(plan)
    plan["speakers"] = [{**table[0], "iconBox": [92, 0, 160, 224]}, *table[1:]]
    first = titles_of(plan)[0]
    plan["titles"] = [
        {**first, "speaker": "left", "y": -100.0, "startFrame": 10, "endFrame": 20},
        {**first, "speaker": "left", "y": -300.0, "startFrame": 20, "endFrame": 30},
        {**first, "speaker": "left", "y": -300.0, "startFrame": 30, "endFrame": 40},
        {**first, "speaker": "middle", "y": -100.0, "startFrame": 40, "endFrame": 50},
    ]
    placed = [{"y": title["y"]} for title in titles_of(plan)]
    spans = caption_speakers.spans_beside(plan, placed)
    # one span per run of a row, each beside its own caption: clear of that caption's words and
    # inside the side margins (user, 2026-12-01)
    assert [(s["speaker"], s["startFrame"], s["endFrame"]) for s in spans] == [
        ("left", 10, 20),
        ("left", 20, 40),
    ]
    left, _right, top, bottom = caption_speakers.margins(plan)
    height = float(str(plan["height"]))
    for span, title, at in zip(spans, titles_of(plan), placed, strict=False):
        box = [float(value) for value in cast("list[float]", span["box"])]
        assert box[0] >= left
        assert not caption_speakers.meets_caption(plan, title, at, box)
        font = float(str(record(title.get("style", plan["style"]))["fontSize"]))
        # The icon's start sits on its caption's start, not centred on it (user, 2026-12-01), and
        # stays inside the safe margins.
        start = (
            height / 2
            - float(str(at["y"]))
            - caption_layout_file.PADDING
            - caption_layout_file.EM_ASCENT * font
        )
        assert box[1] == round(max(top, min(start, height - bottom - box[3])))


def test_every_icon_shares_the_plans_one_column() -> None:
    plan = fixture("caption-plan-v2.json")
    table = speakers_of(plan)
    plan["speakers"] = [{**table[0], "iconBox": [92, 0, 160, 224]}, *table[1:]]
    first = titles_of(plan)[0]
    plan["titles"] = [
        {**first, "speaker": "left", "y": -100.0, "startFrame": 10, "endFrame": 20},
        {**first, "speaker": "left", "y": -300.0, "startFrame": 20, "endFrame": 30},
    ]
    placed = [{"y": title["y"]} for title in titles_of(plan)]
    spans = caption_speakers.spans_beside(plan, placed)
    # One x for every icon, whatever its caption's width (user, 2026-12-01).
    assert {cast("list[float]", span["box"])[0] for span in spans} == {
        round(caption_layout_file.icon_column(plan))
    }


def test_a_caption_wider_than_its_room_is_wrapped() -> None:
    plan = fixture("caption-plan-v2.json")
    table = speakers_of(plan)
    plan["speakers"] = [{**table[0], "iconBox": [92, 0, 160, 224]}, *table[1:]]
    first = titles_of(plan)[0]
    left, right = caption_layout_file.side_margins(plan)
    gap = caption_layout_file.ICON_GAP * float(str(plan["height"]))
    room = float(str(plan["width"])) - right - left - 160 - gap
    size = float(str(record(plan["style"])["fontSize"]))
    long_text = "あ" * (int(room / size) + 2)
    wide = {
        **first, "speaker": "left", "text": long_text,
        "graphemeFrames": [0] * len(long_text),
    }  # fmt: skip
    plan["titles"] = [wide]
    fitted = caption_layout_file.fitted(plan, wide)
    style = record(fitted.get("style", plan["style"]))
    assert "\n" in str(fitted["text"])
    assert len(cast("list[object]", fitted["graphemeFrames"])) == len(str(fitted["text"]))
    assert caption_layout_file.estimated_block_width(fitted, style) <= room


def test_icon_spans_refuse_a_free_box() -> None:
    plan = fixture("caption-plan-v2.json")
    table = speakers_of(plan)
    plan["speakers"] = [{**table[0], "iconBox": [92, 0, 160, 224]}, *table[1:]]
    first = titles_of(plan)[0]
    plan["titles"] = [{**first, "speaker": "left", "y": -100.0, "startFrame": 10, "endFrame": 20}]
    placed: list[dict[str, object]] = [{"y": -100.0}]
    plan["iconSpans"] = [
        {"speaker": "left", "box": [92, 0, 160, 224], "startFrame": 10, "endFrame": 20}
    ]
    with pytest.raises(ReplayError, match="overlaps|not beside"):
        caption_speakers.validate_beside(plan, placed)
    plan["iconSpans"] = caption_speakers.spans_beside(plan, placed)
    caption_speakers.validate_beside(plan, placed)


def test_icon_spans_refuse_titles_that_are_not_the_plans_own() -> None:
    plan = fixture("caption-plan-v2.json")
    with pytest.raises(ReplayError, match="not the plan's own"):
        caption_speakers.spans_beside(plan, [])
