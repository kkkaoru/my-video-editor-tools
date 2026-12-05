"""A plan is upgraded to the current caption logic from its own words, only when named."""

import json
import math
import subprocess
from pathlib import Path

import pytest

from replay import caption_plan, caption_revision
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"


def title(
    text: str, start: int, end: int, onsets: list[int], y: float = 100.0
) -> dict[str, object]:
    return {
        "text": text,
        "startFrame": start,
        "endFrame": end,
        "x": 0,
        "y": y,
        "graphemeFrames": onsets,
    }


def plan(*titles: dict[str, object], **fields: object) -> dict[str, object]:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {**base, "titles": list(titles), **fields}


def pages(value: dict[str, object]) -> list[dict[str, object]]:
    return caption_plan.rows(value["titles"], "titles")


def written(tmp_path: Path, value: dict[str, object], srt: str | None) -> Path:
    path = tmp_path / "movie.captions.json"
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    (tmp_path / str(value["movie"])).touch()
    if srt is not None:
        (tmp_path / "movie.srt").write_text(srt, encoding="utf-8")
    return path


CARRIED = plan(
    title("無理ってなった", 0, 30, [0, 2, 4, 6, 8, 10, 12]),
    title("なったイリアムは", 30, 60, [30, 30, 30, 30, 34, 38, 42, 46]),
)
LONG = title("十分に長い行の字幕", 0, 9, [0, 1, 2, 3, 4, 5, 6, 7, 8])
SPLIT = plan(
    LONG,
    title("合", 20, 30, [20]),
    title("わない配信は", 33, 60, [33, 36, 39, 42, 45, 48]),
)
SRT = (
    "1\n00:00:00,000 --> 00:00:00,300\n十分に長い行の字幕\n\n"
    "2\n00:00:00,600 --> 00:00:01,000\n合\n\n"
    "3\n00:00:01,100 --> 00:00:02,000\nわない配信は\n\n"
)
SPLIT_WORDS = "十分に長い行の字幕合わない配信は"


NATURAL_PAGES = caption_revision.natural_pages
STYLE: dict[str, object] = {"fontSize": 83.0}


def spoken(text: str, start: int, step: int = 3, y: float = 100.0) -> dict[str, object]:
    count = len(caption_revision.graphemes(text))
    onsets = [start + index * step for index in range(count)]
    return title(text, start, start + count * step, onsets, y)


def paged(*titles: dict[str, object], terms: tuple[str, ...] = ()) -> list[str]:
    pages_ = NATURAL_PAGES(list(titles), STYLE, width=972.0, rate=30, terms=terms)
    return [str(page["text"]) for page in pages_]


@pytest.fixture(autouse=True)
def no_silences(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(caption_revision, "silent_spans", lambda _ffmpeg, _movie, *_filter: [])
    monkeypatch.setattr(caption_revision, "speech_loudness", lambda _ffmpeg, _movie: -18.0)


@pytest.fixture(autouse=True)
def as_paged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other revisions' tests read pages as they were; ``paged`` tests revision 3."""
    monkeypatch.setattr(caption_revision, "natural_pages", lambda titles, _style, **_fields: titles)


def test_a_carried_word_is_removed_and_the_title_keeps_its_own_onsets() -> None:
    new, pairs = caption_revision.upgraded(CARRIED, "無理ってなったイリアムは")
    assert new["captionRevision"] == 7
    assert pairs == []
    assert pages(new)[1]["text"] == "イリアムは"
    assert pages(new)[1]["graphemeFrames"] == [30, 34, 38, 42, 46]
    assert pages(new)[1]["startFrame"] == 30


def test_a_real_repeat_stays_because_it_was_spoken() -> None:
    value = plan(
        title("あ", 0, 10, [0]),
        title("あれかな", 12, 40, [12, 12, 20, 30]),
    )
    new, _ = caption_revision.upgraded(value, "ああれかな")
    assert pages(new)[1]["text"] == "あれかな"


def test_a_removed_first_line_keeps_the_last_line_in_place() -> None:
    value = plan(
        title("今の自分", 0, 30, [0, 2, 4, 6]),
        title("今の自分\nなんです", 30, 60, [30, 30, 30, 30, 30, 34, 38, 42, 46], y=300.0),
    )
    new, _ = caption_revision.upgraded(value, "今の自分なんです")
    assert pages(new)[1]["text"] == "なんです"
    size = float(json.loads(FIXTURE.read_text(encoding="utf-8"))["style"]["fontSize"])
    assert pages(new)[1]["y"] == pytest.approx(300.0 - 1.448 * size)


def test_a_title_growing_through_chains_reads_past_their_words() -> None:
    value = plan(
        title("どうするよ", 0, 20, [0, 2, 4, 6, 8]),
        title(
            "どうするよみたいなこんばんは", 20, 60, [20] * 5 + [22, 24, 26, 28, 40, 42, 44, 46, 48]
        ),
    )
    new, _ = caption_revision.upgraded(value, "どうするよみたいなみたいなこんばんは")
    assert pages(new)[1]["text"] == "みたいなこんばんは"


def test_a_title_may_show_once_what_the_words_hold_twice() -> None:
    value = plan(
        title("だったあ、席?", 0, 20, [0, 2, 4, 6, 8, 10, 12]),
        title("あ、席?あ、そう", 20, 50, [20, 20, 20, 20, 30, 32, 34, 36]),
    )
    new, _ = caption_revision.upgraded(value, "だったあ、あ、席?あ、そう")
    assert [item["text"] for item in pages(new)] == ["だったあ、席?", "あ、そう"]


def test_a_repeat_the_words_hold_and_no_title_shows_is_passed_over() -> None:
    value = plan(
        title("ほっほっほっ", 0, 20, [0, 2, 4, 6, 8, 10]),
        title("メッセージ", 22, 40, [22, 24, 26, 28, 30]),
    )
    new, _ = caption_revision.upgraded(value, "ほっほっほっほっメッセージ")
    assert [item["text"] for item in pages(new)] == ["ほっほっほっ", "メッセージ"]


def test_the_one_reading_that_ends_with_the_words_wins() -> None:
    value = plan(
        title("暇なくない", 0, 20, [0, 2, 4, 6, 8]),
        title("なくないない", 20, 40, [20, 20, 20, 20, 30, 32]),
        title("ない", 42, 50, [42, 44]),
    )
    new, _ = caption_revision.upgraded(value, "暇なくないないない")
    assert [item["text"] for item in pages(new)] == ["暇なくない", "ない", "ない"]


def test_words_that_do_not_follow_the_transcript_are_refused() -> None:
    with pytest.raises(ReplayError, match="not the next spoken words"):
        caption_revision.upgraded(CARRIED, "まったく別の言葉")
    with pytest.raises(ReplayError, match="do not end with"):
        caption_revision.upgraded(
            CARRIED,
            "無理ってなったイリアムはまだまだ続く言葉がこの先にも長く長く長く長く長く続いていく",
        )


def test_a_one_grapheme_piece_of_a_word_joins_its_neighbour() -> None:
    new, pairs = caption_revision.upgraded(SPLIT, SPLIT_WORDS)
    assert pairs == [("合", "わない配信は")]
    assert len(pages(new)) == 2
    assert pages(new)[1]["text"] == "合わない配信は"
    assert pages(new)[1]["startFrame"] == 20
    assert pages(new)[1]["endFrame"] == 60
    assert pages(new)[1]["graphemeFrames"] == [20, 33, 36, 39, 42, 45, 48]


def test_pages_stay_apart_over_a_pause_or_when_revealing_more() -> None:
    assert not caption_revision.splits_word("ハ", "ハチ")
    assert caption_revision.splits_word("合", "わない")
    assert not caption_revision.splits_word("今日は", "いい天気")
    far = plan(LONG, title("合", 20, 30, [20]), title("わない", 50, 60, [50, 52, 54]))
    new, pairs = caption_revision.upgraded(far, "十分に長い行の字幕合わない")
    assert pairs == []
    assert len(pages(new)) == 3


def test_a_join_that_would_outgrow_the_longest_line_is_left() -> None:
    value = plan(title("合", 0, 10, [0]), title("わない", 12, 40, [12, 14, 16]))
    joined, pairs = caption_revision.join_split_words(
        caption_plan.rows(value["titles"], "titles"), 30
    )
    assert pairs == []
    assert len(joined) == 2


def test_burned_and_multi_speaker_plans_only_get_the_number() -> None:
    new, _ = caption_revision.upgraded({**CARRIED, "burned": True}, "", silences=[(0.0, 9.0)])
    assert new["captionRevision"] == 7
    assert pages(new)[0]["graphemeFrames"] == [0, 2, 4, 6, 8, 10, 12]
    assert pages(new)[1]["text"] == "なったイリアムは"


def test_a_correction_is_grapheme_for_grapheme_and_must_match() -> None:
    new, _ = caption_revision.upgraded(SPLIT, SPLIT_WORDS, [("合わない配信は", "あわない配信は")])
    assert pages(new)[1]["text"] == "あわない配信は"
    with pytest.raises(ReplayError, match="equal graphemes"):
        caption_revision.upgraded(SPLIT, SPLIT_WORDS, [("合わない", "あわ")])
    with pytest.raises(ReplayError, match="No caption shows"):
        caption_revision.upgraded(SPLIT, SPLIT_WORDS, [("なかった", "あかった")])


def test_upgrade_replaces_the_plan_and_srt_and_leaves_no_backup(tmp_path: Path) -> None:
    path = written(tmp_path, SPLIT, SRT)
    message = caption_revision.upgrade(path, [("合わない配信は", "あわない配信は")])
    assert message == (
        f"{path}: revision 0 to 7, 3 to 2 titles, 1 joined, SRT changed: regenerate its summary"
    )
    assert json.loads(path.read_text(encoding="utf-8"))["titles"][1]["text"] == "あわない配信は"
    assert (tmp_path / "movie.srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:00,300\n十分に長い行の字幕\n\n"
        "2\n00:00:00,667 --> 00:00:02,000\nあわない配信は\n\n"
    )
    assert sorted(item.name for item in tmp_path.iterdir()) == [
        "movie.captions.json",
        "movie.srt",
        "synthetic-review.mp4",
    ]
    assert caption_revision.upgrade(path) == f"{path}: already revision 7"


def test_a_dry_run_changes_nothing_and_no_srt_is_refused(tmp_path: Path) -> None:
    path = written(tmp_path, SPLIT, SRT)
    before = path.read_text(encoding="utf-8")
    assert caption_revision.upgrade(path, dry_run=True).endswith("1 joined (dry run)")
    assert path.read_text(encoding="utf-8") == before
    (tmp_path / "movie.srt").unlink()
    with pytest.raises(ReplayError, match="no SRT"):
        caption_revision.upgrade(path)


def test_a_burned_plan_needs_no_srt_because_its_titles_stay(tmp_path: Path) -> None:
    path = written(tmp_path, {**SPLIT, "burned": True}, None)
    assert caption_revision.upgrade(path) == f"{path}: revision 0 to 7, 3 to 3 titles, 0 joined"
    assert json.loads(path.read_text(encoding="utf-8"))["captionRevision"] == 7


def test_scan_lists_only_old_plans_and_all_walks_only_when_asked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = written(tmp_path, SPLIT, SRT)
    other = tmp_path / "other"
    other.mkdir()
    new = written(other, {**SPLIT, "captionRevision": 7}, SRT)
    assert caption_revision.main(["scan", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert f"0\t{old}\n" in out
    assert str(new) not in out
    assert out.endswith("1 plans older than revision 7\n")
    assert caption_revision.main(["upgrade", "--all", str(tmp_path)]) == 0
    assert json.loads(old.read_text(encoding="utf-8"))["captionRevision"] == 7
    assert caption_revision.main(["scan", str(tmp_path)]) == 0
    assert capsys.readouterr().out.endswith("0 plans older than revision 7\n")


def test_words_running_into_a_silence_close_up_before_it() -> None:
    value = title("ABCDEF", 0, 100, [0, 10, 30, 40, 50, 90])
    new = caption_revision.within_voice(value, [(1.0, 2.5)], 30)
    assert new["graphemeFrames"] == [0, 6, 18, 24, 30, 90]


def test_the_rest_of_a_phrase_just_after_a_silence_closes_up_with_it() -> None:
    onsets = [0, 3, 6, 9, 12, 15, 30, 58, 58, 59, 60, 61, 62]
    value = title("ありがとうございます 天気", 0, 200, onsets)
    new = caption_revision.within_voice(value, [(0.5, 1.9)], 30)
    assert new["graphemeFrames"] == [0, 1, 2, 2, 3, 4, 8, 15, 15, 15, 60, 61, 62]


def test_a_title_starting_in_a_silence_waits_for_the_near_voice() -> None:
    value = title("ABC", 30, 100, [30, 33, 60])
    new = caption_revision.within_voice(value, [(0.5, 1.2)], 30)
    assert new["graphemeFrames"] == [36, 36, 60]


def test_onsets_stay_when_the_voice_is_far_or_the_words_could_not_fit() -> None:
    far = title("ABC", 30, 100, [30, 33, 60])
    assert caption_revision.within_voice(far, [(0.5, 3.0)], 30)["graphemeFrames"] == [30, 33, 60]
    packed = title("ABCDEF", 0, 100, [0, 8, 9, 40, 41, 42])
    moved = caption_revision.within_voice(packed, [(0.1, 2.5)], 30)
    assert moved["graphemeFrames"] == [0, 8, 9, 40, 41, 42]
    apart = title("AB", 0, 100, [0, 90])
    assert caption_revision.within_voice(apart, [(1.0, 2.0)], 30)["graphemeFrames"] == [0, 90]


def test_a_later_burst_closes_from_its_own_start() -> None:
    value = title("ABCD", 0, 200, [0, 60, 70, 90])
    new = caption_revision.within_voice(value, [(1.0, 1.5), (2.5, 3.5)], 30)
    assert new["graphemeFrames"] == [0, 60, 65, 75]


def test_silent_spans_read_the_filter_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.undo()
    log = (
        "[silencedetect @ 0x1] silence_start: 1.5\n"
        "[silencedetect @ 0x1] silence_end: 2.25 | silence_duration: 0.75\n"
        "[silencedetect @ 0x1] silence_start: 9\n"
    )
    calls: list[list[str]] = []

    def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "", log)

    monkeypatch.setattr(subprocess, "run", run)
    assert caption_revision.silent_spans("ff", tmp_path / "m.mp4") == [(1.5, 2.25)]
    assert calls[0][0] == "ff"


def test_a_drawn_plan_without_its_movie_is_refused(tmp_path: Path) -> None:
    path = written(tmp_path, SPLIT, SRT)
    (tmp_path / str(SPLIT["movie"])).unlink()
    with pytest.raises(ReplayError, match="no movie"):
        caption_revision.upgrade(path)


def test_words_failure_names_words_out_of_order() -> None:
    assert caption_revision.words_failure(CARRIED, "無理ってなったイリアムは") is None
    assert caption_revision.words_failure(CARRIED, "別の言葉") == (
        "'無理ってなった' is not the next spoken words"
    )


def test_the_command_line_reports_a_refused_plan_and_a_bad_correction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = written(tmp_path, SPLIT, None)
    assert caption_revision.main(["upgrade", str(path)]) == 1
    assert "no SRT" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        caption_revision.main(["upgrade", str(path), "--correct", "合わない"])
    with pytest.raises(SystemExit):
        caption_revision.main(["upgrade", "--all", str(tmp_path), "--correct", "合=あ"])


def test_validate_refuses_a_negative_revision() -> None:
    with pytest.raises(ReplayError, match="cannot be negative"):
        caption_plan.validate({**SPLIT, "captionRevision": -1})


def test_a_number_and_its_counter_are_one_page() -> None:
    assert paged(spoken("22", 0), spoken("時には", 6)) == ["22時には"]


def test_a_verb_is_not_split_from_its_ending() -> None:
    assert paged(spoken("朝入", 0), spoken("って…", 6)) == ["朝入って…"]


def test_a_particle_is_not_left_for_the_next_page() -> None:
    assert paged(spoken("シャワー浴びるぞって決めた", 0), spoken("のに", 39)) == [
        "シャワー\n浴びるぞって決めたのに"
    ]


def test_a_short_predicate_stays_with_its_noun() -> None:
    assert paged(spoken("お風呂入っている時間", 0), spoken("ないよ", 30)) == [
        "お風呂入っている\n時間ないよ"
    ]


def test_a_compound_noun_across_pages_rejoins_and_keeps_its_space() -> None:
    assert paged(spoken("そう朝のさ 朝", 0), spoken("活でさぁ", 21)) == ["そう朝のさ 朝活でさぁ"]


def test_full_pages_flow_on_so_a_verb_keeps_its_ending() -> None:
    assert paged(
        spoken("どんちゃんさん来", 0),
        spoken("てくれてありがとうようこそどうもありがとうございます", 24),
    ) == ["どんちゃんさん\n来てくれて", "ありがとう\nようこそどうも", "ありがとうございます"]


def test_a_natural_break_stays_and_a_long_pause_is_never_read_across() -> None:
    assert paged(spoken("今日はとても楽しかったです", 0), spoken("明日もまた配信します", 39)) == [
        "今日はとても\n楽しかったです",
        "明日もまた配信します",
    ]
    assert paged(spoken("22", 0), spoken("時には", 66)) == ["22", "時には"]


def test_another_style_starts_another_run() -> None:
    other = {**spoken("時には", 6), "style": {"fontSize": 40.0}}
    assert paged(spoken("22", 0), other) == ["22", "時には"]


def test_a_very_long_run_is_paged_in_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(caption_revision, "LONGEST_RUN_CHARACTERS", 1)
    assert paged(spoken("22", 0), spoken("時には", 6)) == ["22", "時には"]


def test_a_page_nothing_can_wrap_stays_as_it_was() -> None:
    same = "あ" * 40
    assert paged(title(same, 0, 30, [0] * 40)) == [same]


def test_a_wrapped_page_keeps_its_last_line_and_a_cut_page_ends_at_the_next_onset() -> None:
    new = NATURAL_PAGES(
        [
            spoken("どんちゃんさん来", 0, y=100.0),
            spoken("てくれてありがとうようこそどうもありがとうございます", 24, y=100.0),
        ],
        STYLE,
        width=972.0,
        rate=30,
    )
    assert new[0]["y"] == pytest.approx(220.184)
    assert new[0]["startFrame"] == 0
    assert new[0]["endFrame"] == 36
    assert new[0]["graphemeFrames"] == [
        0, 3, 6, 9, 12, 15, 18, 21, 21, 24, 27, 30, 33,
    ]  # fmt: skip
    assert new[1]["startFrame"] == 36
    assert new[2]["y"] == pytest.approx(100.0)
    assert new[2]["endFrame"] == 102


def test_the_video_measures_a_word_the_dictionary_lacks() -> None:
    assert caption_revision.break_costs(list("風呂キャン"), "風呂キャン風呂キャン風呂キャン") == [
        40.0, 40.0, 15.0, 40.0, 25.0, 40.0,
    ]  # fmt: skip


def test_a_glossary_term_is_one_word_on_screen() -> None:
    assert caption_revision.break_costs(list("朝活で"), "", ("朝活",)) == [40.0, 15.0, 6.0, 40.0]
    assert paged(spoken("ねえ朝活", 0), spoken("見たよね", 12), terms=("朝活",)) == [
        "ねえ朝活見たよね"
    ]


def test_a_katakana_name_is_not_read_as_its_dictionary_pieces() -> None:
    assert caption_revision.break_costs(list("カシスミルク"), "") == [
        40.0, 40.0, 25.0, 25.0, 40.0, 40.0, 40.0,
    ]  # fmt: skip


def test_a_space_is_a_break_unless_a_mark_follows_it() -> None:
    assert caption_revision.break_costs(list("Can you?"), "") == [
        40.0, 15.0, 15.0, 0.0, 0.0, 15.0, 40.0, 40.0, 40.0,
    ]  # fmt: skip
    assert caption_revision.break_costs(list("ね ?"), "") == [40.0, 40.0, 40.0, 40.0]


@pytest.mark.parametrize(
    ("previous", "item", "cost"),
    [
        (["記号", "一般"], ["名詞", "一般"], 0.0),
        (["助詞", "終助詞"], ["名詞", "一般"], 0.3),
        (["名詞", "一般"], ["接続詞", "*"], 0.3),
        (["動詞", "自立", "*", "*", "*", "基本形"], ["副詞", "一般"], 0.3),
        (["動詞", "自立", "*", "*", "*", "基本形"], ["名詞", "一般"], 2.0),
        (["助詞", "接続助詞"], ["名詞", "一般"], 0.6),
        (["助詞", "格助詞"], ["動詞", "自立"], 4.0),
        (["助詞", "格助詞"], ["名詞", "一般"], 1.2),
        (["名詞", "一般"], ["名詞", "一般"], 4.0),
        (["名詞", "一般"], ["名詞", "代名詞"], 2.0),
    ],
)
def test_a_phrase_break_costs_by_what_it_separates(
    previous: list[str], item: list[str], cost: float
) -> None:
    assert caption_revision.phrase_cost(previous, item) == cost


def test_an_onset_shared_with_the_next_grapheme_is_no_place_to_end_a_page() -> None:
    run = caption_revision.speech_run(
        [title("ありがとう", 0, 30, [0, 0, 6, 9, 12])],
        "",
        (),
        size=83.0,
        width=972.0,
        rate=30,
    )
    assert caption_revision.break_cost(run, 1) == math.inf
    assert caption_revision.break_cost(run, 5) == 0.0


def test_the_upgrade_pages_a_plan_with_the_glossary_terms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(caption_revision, "natural_pages", NATURAL_PAGES)
    glossary = tmp_path / "glossary.json"
    glossary.write_text(
        '{"version": 1, "replacements": [{"reading": "あさかつ", "word": "朝活"}], '
        '"protected": ["風呂キャン"]}',
        encoding="utf-8",
    )
    assert caption_revision.glossary_terms([str(glossary)]) == ("風呂キャン", "朝活")
    assert caption_revision.glossary_terms([]) == ()
    path = written(
        tmp_path,
        plan(spoken("22", 0), spoken("時には", 6), captionRevision=3),
        None,
    )
    assert caption_revision.main(["upgrade", str(path), f"--glossary={glossary}"]) == 0
    assert [page["text"] for page in pages(json.loads(path.read_text(encoding="utf-8")))] == [
        "22時には"
    ]


def test_a_line_never_breaks_before_a_leaning_word_when_a_phrase_end_fits() -> None:
    new = NATURAL_PAGES([spoken("長いんだよいやわかるー", 0)], STYLE, width=600.0, rate=30)
    assert [page["text"] for page in new] == ["長いんだよ\nいやわかるー"]


def test_a_stray_line_is_avoided_when_another_break_fits() -> None:
    new = NATURAL_PAGES([spoken("お風呂は好きなんです", 0)], STYLE, width=600.0, rate=30)
    assert [page["text"] for page in new] == ["お風呂は\n好きなんです"]


def test_a_leaning_word_does_not_measure_as_one_with_what_it_follows() -> None:
    assert caption_revision.break_costs(list("ですよね"), "ですよねですよねですよね") == [
        40.0, 40.0, 6.0, 6.0, 40.0,
    ]  # fmt: skip


def test_the_findings_name_each_unnatural_break() -> None:
    assert caption_revision.break_findings(
        plan(
            title("長い\nんだよ", 0, 30, [0, 3, 6, 6, 9, 12]),
            title("いやスキンケアとか\nする", 30, 60, [30, *range(31, 42)]),
            spoken("コントロールをする", 60),
            spoken("のもね", 87),
        )
    ) == [
        (0, "line", "長い/んだよ"),
        (0, "stray line", "長い/んだよ"),
        (30, "line", "いやスキンケアとか/する"),
        (30, "stray line", "いやスキンケアとか/する"),
        (87, "page", "コントロールをする|のもね"),
    ]


def test_a_natural_plan_has_no_findings_and_a_far_page_is_not_one() -> None:
    assert (
        caption_revision.break_findings(
            plan(spoken("今日はとても", 0), spoken("楽しかったです", 20), spoken("のもね", 900))
        )
        == []
    )


def test_the_audit_prints_times_and_fails_on_any_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = written(
        tmp_path,
        plan(title("長い\nんだよ", 2000, 2030, [2000, 2003, 2006, 2006, 2009, 2012]), frames=3000),
        None,
    )
    assert caption_revision.main(["audit", str(bad)]) == 1
    assert (
        capsys.readouterr().out
        == f"01:06\tline\t長い/んだよ\n01:06\tstray line\t長い/んだよ\n{bad}: 2 unnatural breaks\n"
    )
    good = written(tmp_path, plan(spoken("今日はとても", 0)), None)
    assert caption_revision.main(["audit", str(good)]) == 0
    assert capsys.readouterr().out == f"{good}: 0 unnatural breaks\n"


def test_a_word_said_twice_is_found_but_not_a_repeated_beat_or_a_longer_word() -> None:
    assert caption_revision.said_twice("そう髪髪乾かしたり") is True
    assert caption_revision.said_twice("浸かりたいんたいだ") is True
    assert caption_revision.said_twice("ゆるりゆるり") is False
    assert caption_revision.said_twice("12月20日日曜日") is False
    assert caption_revision.said_twice("めちゃくちゃ") is False


def test_a_sentence_end_is_cheap_and_what_reads_on_is_not() -> None:
    marks = list("いやわかるーそう")
    assert caption_revision.break_costs(marks, "")[6] == caption_revision.CLOSING_COST
    marks = list("欠かせられるのかなって")
    assert caption_revision.break_costs(marks, "")[7] == caption_revision.LEANING_COST
    marks = list("来てくれてありがとう")
    assert caption_revision.break_costs(marks, "")[5] == caption_revision.CONNECTIVE_COST


def test_a_page_with_a_sentence_end_inside_is_found() -> None:
    found = caption_revision.sentence_findings(
        [title("いやわかるーそう髪髪乾かしたり", 0, 30, list(range(15)))], "", (), 30
    )
    assert found == [
        (0, "sentence inside", "いやわかるーそう髪髪乾かしたり"),
        (0, "repeat", "いやわかるーそう髪髪乾かしたり"),
    ]


def test_a_first_grapheme_in_a_silence_waits_for_its_voice() -> None:
    # "風" at 2.0 s in a silence until 3.0 s, its next grapheme after that: no other words between.
    voice = caption_revision.VoiceMap(quiet=[(1.95, 3.0)])
    new = caption_revision.voice_aligned([title("風呂", 60, 120, [60, 92])], voice, 30)
    assert new == [title("風呂", 90, 120, [90, 92])]


def test_a_silence_leaves_a_lone_grapheme_far_from_any_voice_and_one_near_its_end() -> None:
    voice = caption_revision.VoiceMap(quiet=[(1.0, 3.0)])
    far = title("風", 60, 120, [60])
    assert caption_revision.voice_aligned([far], voice, 30) == [far]
    near = title("風呂", 87, 120, [87, 100])
    assert caption_revision.voice_aligned([near], voice, 30) == [near]


def test_a_first_grapheme_after_an_unclaimed_voice_moves_to_its_start() -> None:
    # Voices: 1.0-1.4 ("そう", said away), 1.6-1.76 (the word), 1.9 on.
    voice = caption_revision.VoiceMap(gaps=[(0.5, 1.0), (1.4, 1.6), (1.76, 1.9), (3.0, 3.5)])
    before = title("いや", 0, 36, [0, 15])
    late = title("髪乾", 36, 90, [54, 60])
    new = caption_revision.voice_aligned([before, late], voice, 30)
    assert new == [before, title("髪乾", 36, 90, [48, 60])]
    assert caption_revision.voice_aligned(new, voice, 30) == new


def test_moving_a_page_up_ends_the_last_page_there() -> None:
    voice = caption_revision.VoiceMap(gaps=[(0.5, 1.0), (1.3, 1.5)])
    new = caption_revision.voice_aligned(
        [title("前", 0, 39, [0]), title("後", 39, 60, [39])], voice, 30
    )
    assert new == [title("前", 0, 30, [0]), title("後", 30, 60, [30])]


def test_a_voice_the_last_page_said_or_a_far_or_short_one_is_not_claimed() -> None:
    gaps = [(0.5, 1.0), (1.3, 1.5)]
    assert caption_revision.unclaimed_voice(39, 29, gaps, 30) is None
    assert caption_revision.unclaimed_voice(90, None, gaps, 30) is None
    assert caption_revision.unclaimed_voice(39, None, [(0.5, 1.0), (1.02, 1.5)], 30) is None
    assert caption_revision.unclaimed_voice(10, None, [], 30) is None


def test_audit_voice_lists_what_the_alignment_would_move(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = written(
        tmp_path,
        plan(title("風呂", 60, 120, [60, 92]), title("無", 150, 180, [150]), burned=False),
        None,
    )
    monkeypatch.setattr(
        caption_revision,
        "voice_map",
        lambda _ffmpeg, _movie: caption_revision.VoiceMap(
            quiet=[(1.95, 3.0), (4.9, 7.0)], gaps=[(4.0, 4.5), (4.6, 5.0)]
        ),
    )
    assert caption_revision.main(["audit", str(path), "--voice"]) == 1
    out = capsys.readouterr().out
    assert "00:02\tbefore voice\t+1.00s 風呂\n" in out
    assert "00:05\tno voice\t無\n" in out


def test_voice_map_reads_both_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, float]] = []

    def spans(_ffmpeg: str, _movie: Path, noise: str, shortest: float = 0.3) -> list[object]:
        calls.append((noise, shortest))
        return []

    monkeypatch.setattr(caption_revision, "silent_spans", spans)
    monkeypatch.setattr(caption_revision, "speech_loudness", lambda _ffmpeg, _movie: -20.0)
    assert caption_revision.voice_map("ff", Path("m.mp4")) == caption_revision.VoiceMap([], [])
    assert calls == [("-50dB", 0.3), ("-28.0dB", 0.04)]


def test_speech_loudness_reads_the_summary_of_the_filter_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(command: list[str], **_fields: object) -> subprocess.CompletedProcess[str]:
        log = "t: 1 M: -20.0 S: -30.0 I: -21.5 LUFS\nSummary:\n  I:         -18.3 LUFS\n"
        return subprocess.CompletedProcess(command, 0, "", log)

    monkeypatch.undo()
    monkeypatch.setattr(subprocess, "run", run)
    assert caption_revision.speech_loudness("ff", Path("m.mp4")) == -18.3


def test_a_movie_with_no_loudness_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command: list[str], **_fields: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "", "no audio")

    monkeypatch.undo()
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ReplayError, match="no loudness"):
        caption_revision.speech_loudness("ff", Path("m.mp4"))


def test_a_later_revision_keeps_the_pages_of_an_edited_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: object, **_fields: object) -> None:
        raise AssertionError("repaged")

    monkeypatch.setattr(caption_revision, "natural_pages", refuse)
    voice = caption_revision.VoiceMap(quiet=[(1.95, 3.0)])
    old = {**plan(title("風呂", 60, 120, [60, 92])), "captionRevision": 5}
    new, _ = caption_revision.upgraded(old, "風呂", voice=voice)
    assert pages(new)[0]["graphemeFrames"] == [90, 92]
    assert new["captionRevision"] == 7


def test_respaced_keeps_what_matches_and_spaces_the_rest() -> None:
    assert caption_revision.respaced(list("あいう"), [0, 10, 20], list("あXう")) == [0, 10, 20]
    assert caption_revision.respaced(list("あいう"), [0, 10, 20], list("XYZ")) == [0, 10, 20]
    assert caption_revision.respaced(list("あいう"), [0, 10, 20], list("あう")) == [0, 20]


def test_an_edit_rewrites_pages_lines_and_the_srt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        caption_revision, "voice_map", lambda _ffmpeg, _movie: caption_revision.VoiceMap()
    )
    srt = (
        "1\n00:00:00,000 --> 00:00:01,000\nいやわかるそう\n\n"
        "2\n00:00:01,000 --> 00:00:02,000\n髪髪洗う\n\n"
    )
    path = written(
        tmp_path,
        plan(
            title("前いやわかるそう", 0, 30, [0, 3, 6, 9, 12, 15, 18, 21]),
            title("髪髪洗う後", 30, 60, [30, 34, 38, 42, 46]),
        ),
        srt,
    )
    speech = "いやわかるそう髪髪洗う=いやわかる|髪/洗う"
    assert caption_revision.main(["edit", str(path), "--speech", speech]) == 0
    titles = pages(json.loads(path.read_text(encoding="utf-8")))
    assert [(t["text"], t["startFrame"], t["endFrame"]) for t in titles] == [
        ("前", 0, 3),
        ("いやわかる", 3, 30),
        ("髪\n洗う", 30, 46),
        ("後", 46, 60),
    ]
    assert titles[2]["graphemeFrames"] == [30, 38, 38, 42]
    assert (tmp_path / "movie.srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,100 --> 00:00:01,000\nいやわかる\n\n"
        "2\n00:00:01,000 --> 00:00:01,533\n髪洗う\n\n"
    )


def test_an_edit_needs_words_shown_exactly_once() -> None:
    value = plan(title("同じ同じ", 0, 30, [0, 3, 6, 9]))
    with pytest.raises(ReplayError, match="exactly once"):
        caption_revision.edited_speech(value, "同じ", "違う")


def test_the_srt_edit_keeps_what_else_the_cues_say() -> None:
    cues = [("00:00:00,000 --> 00:00:01,000", "前あい"), ("00:00:01,000 --> 00:00:02,000", "う後")]
    assert caption_revision.edited_srt(cues, "あいう", [("あう", 15, 45)], 30) == [
        ("00:00:00,000 --> 00:00:00,500", "前"),
        ("00:00:00,500 --> 00:00:01,500", "あう"),
        ("00:00:01,500 --> 00:00:02,000", "後"),
    ]
    with pytest.raises(ReplayError, match="exactly once"):
        caption_revision.edited_srt(cues, "ない", [("あ", 0, 1)], 30)


def test_a_cue_starts_with_the_voice_of_the_page_saying_it() -> None:
    cues = [
        ("00:00:01,000 --> 00:00:02,000", "前の字幕"),
        ("00:00:02,000 --> 00:00:04,000", "風呂って"),
        ("00:00:04,000 --> 00:00:05,000", "髪"),
        ("00:00:05,000 --> 00:00:06,000", "他の言葉"),
    ]
    titles = [
        title("風呂って風呂の", 60, 100, [90, 92, 94, 96, 98, 99, 100]),
        title("髪", 100, 150, [114]),
        title("前の字幕", 30, 60, [30, 40, 50, 55]),
    ]
    assert caption_revision.cues_on_voice(cues, titles, 30) == [
        ("00:00:01,000 --> 00:00:02,000", "前の字幕"),
        ("00:00:03,000 --> 00:00:03,800", "風呂って"),
        ("00:00:03,800 --> 00:00:05,000", "髪"),
        ("00:00:05,000 --> 00:00:06,000", "他の言葉"),
    ]


def test_a_later_cue_does_not_pull_the_previous_end_before_its_start() -> None:
    cues = [
        ("00:00:10,000 --> 00:00:11,000", "あ"),
        ("00:00:10,200 --> 00:00:11,000", "い"),
    ]
    titles = [
        title("あ", 315, 360, [315]),
        title("い", 300, 330, [300]),
    ]
    timed = caption_revision.cues_on_voice(cues, titles, 30)
    for times, _ in timed:
        start, end = (caption_revision.cue_seconds(part) for part in times.split(" --> "))
        assert end >= start
    assert timed[0][0].startswith("00:00:10,500")


def test_the_same_words_said_long_after_are_another_saying() -> None:
    cues = [("00:00:01,000 --> 00:00:02,000", "同じ")]
    titles = [title("同じ", 150, 180, [150, 160])]
    assert caption_revision.cues_on_voice(cues, titles, 30) == cues


def test_a_carried_word_may_be_said_twice_in_the_words() -> None:
    titles = [
        title("んだふふっ令和", 0, 30, [0, 2, 4, 6, 8, 10, 12]),
        title("ふふっ令和最新版", 30, 60, [30, 30, 30, 30, 30, 40, 44, 48]),
    ]
    assert caption_revision.carried_counts(titles, "んだふふっ令令和最新版") == [0, 5]


def test_a_noun_said_twice_shows_once_at_its_first_saying() -> None:
    new = caption_revision.said_once(title("そう髪髪乾かす", 0, 30, [0, 2, 4, 6, 8, 10, 12]), 60.0)
    assert new == title("そう髪乾かす", 0, 30, [0, 2, 4, 8, 10, 12])


def test_a_repeat_that_is_not_one_noun_said_again_stays() -> None:
    page = title("ゆるりゆるり", 0, 30, [0, 1, 2, 3, 4, 5])
    assert caption_revision.said_once(page, 60.0) == page
    date = title("20日日曜日", 0, 30, [0, 1, 2, 3, 4, 5])
    assert caption_revision.said_once(date, 60.0) == date


def test_a_noun_doubled_on_purpose_stays() -> None:
    page = title("場面場面で", 0, 30, [0, 1, 2, 3, 4])
    assert caption_revision.said_once(page, 60.0) == page


def test_a_line_left_empty_goes_and_the_page_keeps_its_last_line() -> None:
    new = caption_revision.said_once(title("今日\n今日", 0, 30, [0, 3, 6, 6, 9]), 10.0)
    assert new == title("今日", 0, 30, [0, 3], y=114.48)


def test_a_multi_character_grapheme_keeps_its_page() -> None:
    assert caption_revision.kept_graphemes(["🇯🇵", "髪", "髪"]) == [0, 1, 2]


def test_a_cue_says_a_doubled_noun_once() -> None:
    assert caption_revision.cue_said_once("髪髪\n乾かす") == "髪\n乾かす"


def test_a_movie_keeping_its_bgm_is_not_measured_for_voice(tmp_path: Path) -> None:
    movie = tmp_path / "m.mp4"
    (tmp_path / "m.bgm.json").write_text("{}", encoding="utf-8")
    assert caption_revision.voice_map("no-such-ffmpeg", movie) == caption_revision.VoiceMap()


def test_a_run_allowing_three_lines_wraps_a_page_twice_only_when_two_cannot_hold_it() -> None:
    said = [spoken("お風呂は好きなんですけど今日はもう眠いので入らないよ", 0)]
    two = NATURAL_PAGES(said, STYLE, width=520.0, rate=30)
    assert [page["text"] for page in two] == [
        "お風呂は\n好きなんです",
        "けど今日は\nもう眠いので",
        "入らないよ",
    ]
    three = NATURAL_PAGES(said, STYLE, width=520.0, rate=30, lines=3)
    assert [page["text"] for page in three] == [
        "お風呂は好き\nなんですけど",
        "今日は\nもう眠いので\n入らないよ",
    ]
    # Each new line shows with its first grapheme.
    assert three[1]["graphemeFrames"] == [
        36,
        39,
        42,
        45,
        45,
        48,
        51,
        54,
        57,
        60,
        63,
        63,
        66,
        69,
        72,
        75,
    ]
    run = caption_revision.speech_run(said, "", (), size=83.0, width=520.0, rate=30, lines=3)
    assert caption_revision.wrap_points(run, 0, len(run.marks)) is None  # four lines' worth
    assert caption_revision.wrap_points(run, 0, 4) == ()


def test_a_one_grapheme_nouns_compound_is_not_broken() -> None:
    assert caption_revision.break_costs(list("黒胡椒が"), "") == [40.0, 6.0, 40.0, 6.0, 40.0]


def test_a_known_predicate_starts_a_phrase_however_often_it_follows() -> None:
    words = "いっぱい食べないいっぱい食べれるいっぱい食べれるぞ"
    assert caption_revision.break_costs(list("いっぱい食べ"), words)[4] == 2.0


def test_three_lines_wrap_a_page_rather_than_break_a_word() -> None:
    title = {"text": "かしすみるくのチャーハンおいしい", "startFrame": 0, "endFrame": 90,
             "graphemeFrames": list(range(16))}  # fmt: skip
    two = caption_revision.speech_run([title], "", (), size=100.0, width=800.0, rate=30, lines=2)
    assert caption_revision.wrap_points(two, 0, 16) == (8,)  # "かしすみるくのチ/ャーハン"
    three = caption_revision.speech_run([title], "", (), size=100.0, width=800.0, rate=30, lines=3)
    assert caption_revision.wrap_points(three, 0, 16) == (7, 12)
    named = {"text": "みらいちゃがかしすみるく", "startFrame": 0, "endFrame": 90,
             "graphemeFrames": list(range(12))}  # fmt: skip
    fits = caption_revision.speech_run(
        [named], "", ("かしすみるく",), size=100.0, width=800.0, rate=30, lines=3
    )
    assert caption_revision.wrap_points(fits, 0, 12) == (6,)


def test_an_inflected_words_ending_is_never_a_line_of_its_own() -> None:
    marks = caption_revision.graphemes("ありがとうございます好きなんです")
    costs = caption_revision.break_costs(marks, "")
    assert costs[8] == caption_revision.WORD_COST  # ござい|ます: one word
    assert costs[12] == caption_revision.LEANING_COST  # 好き|なんです: a phrase leaning on it
    said = [spoken("そんな思ってくれてるなんてってなるよね", 0)]
    pages = NATURAL_PAGES(said, STYLE, width=520.0, rate=30, lines=3)
    # two pages rather than "そんな思ってくれ/てるなんてって/なるよね"
    assert [page["text"] for page in pages] == ["そんな思って\nくれてる", "なんてって\nなるよね"]


def test_graphemes_move_onto_the_measured_onset_and_keep_their_order() -> None:
    early = title("ただいま", 0, 40, [0, 1, 2, 3])
    late = title("帰り", 40, 80, [70, 75])
    tokens = [
        {"text": "た", "start": 1.0},
        {"text": "だ", "start": 1.1},
        {"text": "い", "start": 1.2},
        {"text": "ま", "start": 1.4},
        {"text": "帰", "start": 1.6},
        {"text": "り", "start": 1.8},
    ]
    moved = caption_revision.timed_to_onsets([early, late], tokens, rate=30, frames=300)
    assert moved[0]["graphemeFrames"] == [30, 33, 36, 42]
    assert moved[0]["startFrame"] == 30
    assert moved[1]["graphemeFrames"] == [48, 54]
    assert moved[1]["startFrame"] == 48
    assert int(str(moved[0]["endFrame"])) <= int(str(moved[1]["startFrame"]))
    caption_plan.validate(plan(*moved, frames=300))


def test_the_plan_keeps_the_reveal_tail_visible_before_the_page_ends() -> None:
    """A page whose onsets reach its last frame flashes its text, as the parts' reveals do not."""
    page = title(
        "ね、あーもう本当に。",
        3609,
        3666,
        [3609, 3614, 3616, 3626, 3626, 3629, 3645, 3651, 3658, 3665],
    )
    fitted = caption_revision._fitted([page], 4000, 30)
    onsets = [int(str(frame)) for frame in caption_plan.rows_of(fitted[0]["graphemeFrames"])]
    assert int(str(fitted[0]["endFrame"])) - onsets[-1] >= 9


def test_a_page_whose_words_run_past_the_next_keeps_them_and_the_next_waits() -> None:
    """Two pages whose measured onsets cross: no character moves before its own onset.

    The old fit ended the first page at the second page's first onset and pulled every grapheme
    of the first page in front of it, which is what showed a cue's text before it was spoken.
    """
    first = title("ただいま", 0, 40, [0, 1, 2, 3])
    second = title("帰り", 40, 80, [40, 45])
    tokens = [
        {"text": "た", "start": 1.0},
        {"text": "だ", "start": 1.1},
        {"text": "い", "start": 1.2},
        {"text": "ま", "start": 1.4},
        {"text": "帰", "start": 1.35},
        {"text": "り", "start": 1.5},
    ]
    moved = caption_revision.timed_to_onsets([first, second], tokens, rate=30, frames=300)
    assert moved[0]["graphemeFrames"] == [30, 33, 36, 42]
    assert int(str(moved[0]["endFrame"])) == 43
    assert int(str(moved[1]["startFrame"])) == 43
    assert moved[1]["graphemeFrames"] == [43, 45]
    caption_plan.validate(plan(*moved, frames=300))


def test_a_run_of_matched_characters_wins_over_a_far_paging_clock() -> None:
    """The alignment is the evidence: a page's paging frames can be seconds off its onsets.

    c0004 title 106 kept six graphemes on one paging frame (6309) while the onsets had 6359, 6361,
    6364 and 6368, because the reach guard rejected every measured onset further than 2.5 s from
    the paging clock. A run of two or more characters matched in order cannot be another saying.
    """
    page = title("あいうえお", 0, 200, [0, 0, 0, 0, 0])
    tokens = [
        {"text": "あ", "start": 5.0},
        {"text": "い", "start": 5.1},
        {"text": "う", "start": 5.2},
        {"text": "え", "start": 5.3},
        {"text": "お", "start": 5.4},
    ]
    moved = caption_revision.timed_to_onsets([page], tokens, rate=30, frames=400)
    assert moved[0]["graphemeFrames"] == [150, 153, 156, 159, 162]


def test_one_matched_character_far_from_its_paging_frame_keeps_that_frame() -> None:
    """A single matched character is no evidence of position, so the reach guard rejects it."""
    page = title("あ", 0, 200, [0])
    moved = caption_revision.timed_to_onsets(
        [page], [{"text": "あ", "start": 5.0}], rate=30, frames=400
    )
    assert moved[0]["graphemeFrames"] == [0]


def test_a_piece_the_dictionary_cut_out_of_a_contraction_is_not_a_word() -> None:
    """The dictionary splits "かもしんない" into "かも|しん|ない"; the video never says "かもしん".

    A break there reads as a word split, not a phrase break, so the pager prefers a clause.
    """
    words = "かもしんない。かもしんない。それは瞬間的には成立してる。"
    costs = caption_revision.break_costs(list("成立してるかもしんない。"), words)
    at = len("成立してるかもしん")
    assert costs[at] == caption_revision.WORD_COST
    assert costs[len("成立してるかもしんない。")] == caption_revision.INSIDE_COST


def test_a_piece_the_video_also_says_alone_keeps_its_phrase_cost() -> None:
    """A run the video does say on its own is no contraction ("かもしん。かもしんない。")."""
    words = "かもしん。かもしんない。かもしんない。"
    assert not caption_revision.is_fragment("かもしん", "ない", words)
    costs = caption_revision.break_costs(list("成立してるかもしんない。"), words)
    assert costs[len("成立してるかもしん")] < caption_revision.WORD_COST


def test_one_kana_glued_to_its_successor_is_no_evidence_of_a_contraction() -> None:
    """A single kana follows anything ("ん|だ"); only a piece of two graphemes or more counts."""
    words = "んだ。んだ。"
    assert not caption_revision.is_fragment("ん", "だ", words)


def test_a_run_that_includes_a_particle_is_no_contraction() -> None:
    """Grammar glues particles to words everywhere ("です|よ"); that is no invented word."""
    words = "ですよねですよねですよね"
    assert caption_revision.break_costs(list("ですよね"), words) == [40.0, 40.0, 6.0, 6.0, 40.0]
