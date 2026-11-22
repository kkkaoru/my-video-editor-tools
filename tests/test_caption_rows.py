"""Captions beside an icon start on the icon's right edge, one x per row."""

import json
import shutil
from pathlib import Path

import pytest

from replay import caption_plan, caption_rows
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v2.json"
BOX = [92, 652, 160, 224]


def plan(*titles: dict[str, object], **fields: object) -> dict[str, object]:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    base["iconSpans"] = [
        {"speaker": "left", "box": BOX, "startFrame": 0, "endFrame": 300},
        {"speaker": "right", "box": BOX, "startFrame": 0, "endFrame": 300},
    ]
    return caption_plan.validate({**base, "titles": list(titles), **fields})


def title(
    text: str,
    start: int,
    end: int,
    x: float,
    y: float = 221.0,
    speaker: str = "left",
    alignment: str | None = None,
) -> dict[str, object]:
    return {
        "text": text,
        "startFrame": start,
        "endFrame": end,
        "x": x,
        "y": y,
        "graphemeFrames": [start] * len(text),
        "speaker": speaker,
        **({"alignment": alignment} if alignment else {}),
    }


def titles_of(value: dict[str, object]) -> list[dict[str, object]]:
    return caption_plan.rows(value["titles"], "titles")


def test_a_centred_caption_starts_on_its_icons_right_edge() -> None:
    value = plan(title("ああああ", 0, 30, -100))
    fixed = caption_rows.aligned(value)
    only = titles_of(fixed)[0]
    # 1920 wide: the icon ends at 252, so the text starts at 264 and the anchor sits 264-960.
    assert only["x"] == pytest.approx(264 - 960)
    assert only["alignment"] == "left"


def test_every_caption_of_a_row_starts_at_the_same_x() -> None:
    value = plan(
        title("ああああ", 0, 30, -100),
        title("いい", 30, 60, -50),
        title("うううううう", 60, 90, 0),
    )
    fixed = titles_of(caption_rows.aligned(value))
    assert [item["x"] for item in fixed] == [pytest.approx(264 - 960)] * 3


def test_a_caption_already_on_that_edge_and_one_without_an_icon_stay() -> None:
    value = plan(title("ああ", 0, 30, 264 - 960, alignment="left"))
    assert caption_rows.aligned(value) == value
    plain = json.loads(FIXTURE.read_text(encoding="utf-8"))
    plain["titles"] = [title("ああ", 0, 30, -100)]
    assert caption_rows.aligned(caption_plan.validate(plain)) == caption_plan.validate(plain)


def test_a_caption_wider_than_the_room_beside_its_icon_is_reported_not_moved() -> None:
    value = plan(title("あ" * 60, 0, 30, -100))
    notes: list[str] = []
    fixed = caption_rows.aligned(value, out=notes)
    assert titles_of(fixed)[0]["x"] == -100
    assert len(notes) == 1 and "wider than the room" in notes[0]


def test_fix_writes_the_plan_and_a_dry_run_leaves_it(tmp_path: Path) -> None:
    target = tmp_path / "movie.captions.json"
    target.write_text(
        json.dumps(plan(title("ああああ", 0, 30, -100)), ensure_ascii=False), encoding="utf-8"
    )
    original = target.read_text(encoding="utf-8")
    assert "dry run" in caption_rows.fix(target, dry_run=True)
    assert target.read_text(encoding="utf-8") == original
    assert "1 aligned" in caption_rows.fix(target)
    assert titles_of(json.loads(target.read_text(encoding="utf-8")))[0]["alignment"] == "left"


def test_a_negative_gap_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "movie.captions.json"
    shutil.copy(FIXTURE, target)
    with pytest.raises(ReplayError, match="cannot be negative"):
        caption_rows.main([str(target), "--gap", "-1"])


def test_a_title_without_a_speaker_stays_where_it_is() -> None:
    bare = title("ああああ", 0, 30, -100)
    del bare["speaker"]
    fixed = titles_of(caption_rows.aligned(plan(bare)))
    assert fixed[0]["x"] == -100


def test_a_speaker_with_no_span_over_the_title_stays_where_it_is() -> None:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    base["iconSpans"] = [{"speaker": "left", "box": BOX, "startFrame": 100, "endFrame": 300}]
    value = caption_plan.validate({**base, "titles": [title("ああああ", 0, 30, -100)]})
    assert titles_of(caption_rows.aligned(value))[0]["x"] == -100


def test_a_speaker_who_draws_its_icon_on_every_frame_places_the_caption() -> None:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    caption_plan.rows(base["speakers"], "speakers")[0][caption_plan.ICON_BOX] = BOX
    value = caption_plan.validate({**base, "titles": [title("ああああ", 0, 30, -100)]})
    fixed = titles_of(caption_rows.aligned(value))
    assert fixed[0]["x"] == pytest.approx(264 - 960)


def test_main_reports_each_plan_and_its_notes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    narrow = tmp_path / "narrow.captions.json"
    narrow.write_text(
        json.dumps(plan(title("ああああ", 0, 30, -100)), ensure_ascii=False), encoding="utf-8"
    )
    wide = tmp_path / "wide.captions.json"
    wide.write_text(
        json.dumps(plan(title("あ" * 60, 0, 30, -100)), ensure_ascii=False), encoding="utf-8"
    )
    assert caption_rows.main([str(narrow), str(wide)]) == 0
    printed = capsys.readouterr().out
    assert "1 aligned" in printed
    assert "wider than the room" in printed
