"""A saved caption edit follows its words onto the plan of a reprocessed revision."""

import difflib
import json
import runpy
import sys
from pathlib import Path

import pytest

from replay import caption_edits


def plan(*titles: tuple[int, str]) -> dict[str, object]:
    return {
        "rate": 30,
        "titles": [
            {"startFrame": start, "endFrame": start + 40, "text": text} for start, text in titles
        ],
    }


def test_an_edit_is_keyed_to_the_new_plan_title_that_says_the_same_words() -> None:
    edits = {
        "version": 1,
        "offsetX": 0,
        "titles": [
            {"startFrame": 18695, "text": "深夜のコンビニ\n行きたくないかっていう",
             "newText": "深夜のコンビニ\n行きたくないか"},
            {"startFrame": 18826, "text": "カシミラ\nやることがあったからー、",
             "newText": "かしみる\nやることがあったからー、"},
            {"startFrame": 18807, "text": "えー、ちょっと、", "removed": True},
        ],
    }  # fmt: skip
    moved, unmatched = caption_edits.carried(
        edits,
        plan(
            (19334, "深夜のコンビニ\n行きたくないかっていう"),
            (19427, "えーちょっと"),
            (19455, "カシミラ\nやることがあったからー"),
        ),
    )
    assert unmatched == []
    assert [(edit["startFrame"], edit["text"]) for edit in moved["titles"]] == [
        (19334, "深夜のコンビニ\n行きたくないかっていう"),
        (19455, "カシミラ\nやることがあったからー"),
        (19427, "えーちょっと"),
    ]
    assert [edit.get("newText") for edit in moved["titles"]] == [
        "深夜のコンビニ\n行きたくないか",
        "かしみる\nやることがあったからー、",
        None,
    ]
    assert moved["titles"][2]["removed"] is True
    assert (moved["version"], moved["offsetX"]) == (1, 0)


def test_an_edit_no_single_title_says_and_a_tie_are_reported_not_moved() -> None:
    edits = {
        "titles": [
            {"startFrame": 20217, "text": "ミライちゃんにー、\nつかめてくれー!ってー、",
             "newText": "みらいちゃにー\n捕まえてくるー!ってー"},
            {"startFrame": 10, "text": "どうも", "newText": "どーも"},
            {"startFrame": 20, "text": "とと", "parts": [{"text": "と", "startFrame": 20}]},
        ]
    }  # fmt: skip
    moved, unmatched = caption_edits.carried(
        edits,
        plan((20830, "つかめてくれーってー\nふふふっ豪語"), (100, "どうも"), (200, "どうも")),
    )
    assert moved["titles"] == []
    assert unmatched == [
        "ミライちゃんにー、\nつかめてくれー!ってー、",
        "どうも",
        "とと",
    ]


def test_the_command_writes_the_edits_beside_the_plan(tmp_path: Path) -> None:
    edits = tmp_path / "old" / "movie.caption-edits.json"
    edits.parent.mkdir()
    edits.write_text(
        json.dumps({"titles": [{"startFrame": 5, "text": "どうも", "newText": "どーも"}]}),
        encoding="utf-8",
    )
    plan_path = tmp_path / "new" / "movie.captions.json"
    plan_path.parent.mkdir()
    plan_path.write_text(json.dumps(plan((90, "どうも"))), encoding="utf-8")
    assert caption_edits.main([str(edits), str(plan_path)]) == 0
    written = json.loads(
        (plan_path.parent / "movie.caption-edits.json").read_text(encoding="utf-8")
    )
    assert written["titles"] == [{"startFrame": 90, "text": "どうも", "newText": "どーも"}]


def test_an_edit_the_new_paging_split_over_two_titles_is_carried_into_both() -> None:
    edits = {
        "titles": [
            {"startFrame": 20217, "text": "ミライちゃんにー、\nつかめてくれー!ってー、",
             "newText": "みらいちゃにー\n捕まえてくるー!ってー"}
        ]
    }  # fmt: skip
    moved, unmatched = caption_edits.carried(
        edits,
        plan(
            (20783, "思いなー\n思ってーミライチャにー"),
            (20830, "つかめてくれーってー\nふふふっ豪語"),
        ),
    )
    assert unmatched == []
    assert [(edit["startFrame"], edit["text"], edit["newText"]) for edit in moved["titles"]] == [
        (20783, "思いなー\n思ってーミライチャにー", "思いなー\n思ってーみらいちゃにー"),
        (20830, "つかめてくれーってー\nふふふっ豪語", "捕まえてくるー!ってー\nふふふっ豪語"),
    ]


def test_a_removal_the_new_paging_split_over_two_titles_removes_both() -> None:
    edits = {
        "titles": [{"startFrame": 20217, "text": "えー、ちょっと、追いかけて", "removed": True}]
    }
    moved, unmatched = caption_edits.carried(
        edits, plan((10, "えーちょっと"), (60, "追いかけてみるーってー"))
    )
    assert unmatched == []
    assert [(edit["startFrame"], edit["removed"]) for edit in moved["titles"]] == [
        (10, True),
        (60, True),
    ]


def test_an_edit_no_title_and_no_pair_of_titles_says_is_reported() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "まったく別のことば", "newText": "別のことば"}]}
    moved, unmatched = caption_edits.carried(
        edits, plan((10, "えーちょっと"), (60, "追いかけてみるーってー"))
    )
    assert moved["titles"] == []
    assert unmatched == ["まったく別のことば"]


def test_an_edit_takes_the_new_title_s_speaker_and_drops_a_stale_one() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "どうも", "newText": "どーも", "speaker": "old"}]}
    moved, unmatched = caption_edits.carried(
        edits, {"titles": [{"startFrame": 90, "text": "どうも", "speaker": "A"}]}
    )
    assert unmatched == []
    assert moved["titles"] == [
        {"startFrame": 90, "text": "どうも", "newText": "どーも", "speaker": "A"}
    ]
    stale = caption_edits.carried(
        {"titles": [{"startFrame": 5, "text": "どうも", "newText": "どーも", "speaker": "A"}]},
        {"titles": [{"startFrame": 90, "text": "どうも"}]},
    )[0]
    assert stale["titles"] == [{"startFrame": 90, "text": "どうも", "newText": "どーも"}]


def test_an_edit_that_moves_a_title_is_not_spread_over_several() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "えーちょっと追いかけて", "dx": 12}]}
    moved, unmatched = caption_edits.carried(
        edits, plan((10, "えーちょっと"), (60, "追いかけてみるーってー"))
    )
    assert moved["titles"] == []
    assert unmatched == ["えーちょっと追いかけて"]


def test_a_spread_edit_that_corrects_no_words_is_reported() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "えーちょっと追いかけて"}]}
    moved, unmatched = caption_edits.carried(
        edits, plan((10, "えーちょっと"), (60, "追いかけてみるーってー"))
    )
    assert moved["titles"] == []
    assert unmatched == ["えーちょっと追いかけて"]


def test_an_edit_with_no_words_is_reported() -> None:
    moved, unmatched = caption_edits.carried(
        {"titles": [{"startFrame": 5, "text": "", "newText": "x"}]}, plan((10, "どうも"))
    )
    assert moved["titles"] == []
    assert unmatched == [""]


def test_two_windows_that_say_an_edit_equally_well_are_reported() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "どうもどうも", "newText": "どーもどーも"}]}
    moved, unmatched = caption_edits.carried(
        edits, plan((10, "どうも"), (20, "どうも"), (30, "どうも"))
    )
    assert moved["titles"] == []
    assert unmatched == ["どうもどうも"]


def test_an_edit_the_new_paging_wrote_in_the_other_kana_is_reported() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "カシミラ", "newText": "かしみる"}]}
    moved, unmatched = caption_edits.carried(edits, plan((10, "かしみ"), (60, "ら")))
    assert moved["titles"] == []
    assert unmatched == ["カシミラ"]


def test_an_edit_the_new_paging_spread_far_apart_is_reported() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "あい", "newText": "あい"}]}
    moved, unmatched = caption_edits.carried(edits, plan((10, "あ"), (20, "XXXXXX"), (30, "い")))
    assert moved["titles"] == []
    assert unmatched == ["あい"]


def test_a_page_the_edit_does_not_touch_keeps_its_words() -> None:
    edits = {"titles": [{"startFrame": 5, "text": "えーちょっと", "newText": "えーっと"}]}
    moved, unmatched = caption_edits.carried(edits, plan((10, "えーちょっとやばい"), (20, "です")))
    assert unmatched == []
    assert moved["titles"] == [
        {"startFrame": 10, "text": "えーちょっとやばい", "newText": "えーっとやばい"}
    ]


def test_said_index_reads_a_cut_between_the_words_both_texts_share() -> None:
    blocks = [difflib.Match(0, 0, 2), difflib.Match(5, 10, 2)]
    assert caption_edits.said_index(blocks, 7, 20) == 5
    assert caption_edits.said_index([difflib.Match(0, 0, 2)], 7, 20) == 20


def test_new_index_reads_a_place_outside_the_words_both_texts_share() -> None:
    assert caption_edits.new_index("あいう", "あX", 2) == 1
    assert caption_edits.new_index("あ", "あ", 5) == 1


def test_the_command_names_the_edits_it_cannot_carry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edits = tmp_path / "old" / "movie.caption-edits.json"
    edits.parent.mkdir()
    edits.write_text(
        json.dumps({"titles": [{"startFrame": 5, "text": "まったく別", "newText": "別"}]}),
        encoding="utf-8",
    )
    plan_path = tmp_path / "new" / "movie.captions.json"
    plan_path.parent.mkdir()
    plan_path.write_text(json.dumps(plan((90, "どうも"))), encoding="utf-8")
    assert caption_edits.main([str(edits), str(plan_path), "--threshold", "0.9"]) == 0
    assert "not carried, no plan title says it: 'まったく別'" in capsys.readouterr().out


def test_the_module_runs_as_a_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    edits = tmp_path / "movie.caption-edits.json"
    edits.write_text(
        json.dumps({"titles": [{"startFrame": 5, "text": "どうも", "newText": "どーも"}]}),
        encoding="utf-8",
    )
    plan_path = tmp_path / "movie.captions.json"
    plan_path.write_text(json.dumps(plan((90, "どうも"))), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["caption_edits", str(edits), str(plan_path)])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("replay.caption_edits", run_name="__main__")
    assert exit_info.value.code == 0
