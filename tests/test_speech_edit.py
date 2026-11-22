"""A delivery loses the acknowledgments its video-config names; its captions follow the cut."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from replay import edit_completion, movie_decode, speech_edit, speech_edit_evidence, youtube_master
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"
FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
RATE = 30
INTENT = {
    "cut": ["ハートミー", "フォロー"],
    "omit": ["シェアハピ"],
    "replace": [["コシアン", "こしあん"]],
    "mute": [{"source": [7.0, 7.5], "text": "フォローありがとう"}],
}


def title(text: str, start: int, end: int, onsets: list[int]) -> dict[str, object]:
    return {
        "text": text,
        "startFrame": start,
        "endFrame": end,
        "x": 0,
        "y": 600.0,
        "graphemeFrames": onsets,
    }


def plan(*titles: dict[str, object], frames: int = 300) -> dict[str, object]:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return {**base, "nameplate": None, "frames": frames, "titles": list(titles)}


def marks(text: str, start: int = 0, step: int = 3, page: int = 0) -> list[speech_edit.Mark]:
    return [speech_edit.Mark(mark, start + index * step, page) for index, mark in enumerate(text)]


def voiced(spans: list[tuple[float, float]], seconds: float = 10.0) -> np.ndarray:
    """16 kHz samples: a tone over ``spans`` (seconds), digital silence elsewhere."""
    samples = np.zeros(round(seconds * 16000), dtype=np.int16)
    for start, end in spans:
        first, stop = round(start * 16000), round(end * 16000)
        samples[first:stop] = (8000 * np.sin(np.arange(stop - first) / 5)).astype(np.int16)
    return samples


def movie(path: Path, *, seconds: float = 10.0, audio: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sound = ["-f", "lavfi", "-i", f"sine=f=440:d={seconds}:sample_rate=48000", "-c:a", "aac"]
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=64x112:rate={RATE}:d={seconds}",
            *(sound if audio else []),
            "-c:v",
            "libx264",
            "-crf",
            "12",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


SPOKEN = plan(
    title("こんにちは", 0, 30, [3, 6, 9, 12, 15]),
    title("フォロー\nありがとう", 60, 120, [60, 62, 64, 66, 70, 70, 72, 74, 76, 78]),
    title("シェアハピです", 150, 180, [150, 152, 154, 156, 158, 160, 162]),
    title("コシアン好き", 200, 240, [200, 203, 206, 209, 212, 215]),
)
# The voice: each page spoken over its own frames, the acknowledgment ending in a pause.
VOICE = voiced([(0.1, 0.6), (2.0, 2.9), (5.0, 5.6), (6.66, 7.3)])
ROWS: list[dict[str, object]] = [
    {"source_start_frame": 30, "source_end_frame": 330, "output_start_frame": 0}
]


def test_an_intent_reads_the_setting_and_none_without_it() -> None:
    assert speech_edit_evidence.intent(None) is None
    found = speech_edit_evidence.intent(INTENT)
    assert found == speech_edit_evidence.Intent(
        cut=("ハートミー", "フォロー"),
        omit=("シェアハピ",),
        replace=(("コシアン", "こしあん"),),
        mute=(speech_edit_evidence.Mute(7.0, 7.5, "フォローありがとう"),),
    )
    assert (
        speech_edit_evidence.recorded_intent(
            {
                "cut": ["ハートミー", "フォロー"],
                "omit": ["シェアハピ"],
                "replace": [["コシアン", "こしあん"]],
                "mute": [{"start": 7.0, "end": 7.5, "text": "フォローありがとう"}],
            }
        )
        == found
    )
    with pytest.raises(ReplayError, match="speechEdit takes"):
        speech_edit_evidence.intent({"cuts": []})


def test_shown_graphemes_leave_out_line_breaks() -> None:
    found = speech_edit.shown(SPOKEN)
    assert "".join(mark.text for mark in found[5:14]) == "フォローありがとう"
    assert [(mark.frame, mark.title) for mark in found[8:10]] == [(66, 1), (70, 1)]


def test_acknowledgments_take_their_thanks_names_and_marks() -> None:
    def cut(text: str, words: list[str], pages: list[int] | None = None) -> list[str]:
        shown_marks = [
            speech_edit.Mark(mark, index * 3, (pages or [0] * len(text))[index])
            for index, mark in enumerate(text)
        ]
        return [text[first:stop] for first, stop in speech_edit.acknowledged(shown_marks, words)]

    assert cut("なのにフォローありがとうこんばんは", ["フォロー"]) == ["フォローありがとう"]
    assert cut("ありがとう!ナイフォローシナモンさん", ["フォロー"]) == [
        "ありがとう!ナイフォローシナモンさん"
    ]
    assert cut("こんばんはクレタフォローもありがとう", ["フォロー"]) == [
        "クレタフォローもありがとう"
    ]
    assert cut("スキン可愛いよ!フォローありがとう!1枚", ["フォロー"]) == ["フォローありがとう!"]
    assert cut("フォローありがとう、ないフォロー楽しい", ["フォロー"]) == [
        "フォローありがとう、ないフォロー"
    ]
    # A bare word: cut where its page ends or another acknowledgment follows, kept mid-sentence.
    assert cut("みんなハートミー", ["ハートミー"]) == ["ハートミー"]
    assert cut("ハートミーの柄", ["ハートミー"]) == []
    assert cut("フォローないフォロー人気", ["フォロー"]) == ["フォローないフォロー"]
    assert cut("ハートミー拾っとく", ["ハートミー"], [0, 0, 0, 0, 0, 1, 1, 1, 1]) == ["ハートミー"]
    # Quoted words are no acknowledgment.
    assert cut("男がフォローありがとうと思ってる", ["フォロー"]) == []
    assert speech_edit.acknowledged(marks("フォロー"), []) == []


def test_occurrences_skip_taken_marks_and_whole_graphemes() -> None:
    shown_marks = [
        speech_edit.Mark(mark, index, 0)
        for index, mark in enumerate(["⚪︎", "シ", "ェ", "ア", "ハ", "ピ"])
    ]
    assert speech_edit.occurrences(shown_marks, ["シェアハピ"], set()) == [(1, 6)]
    assert speech_edit.occurrences(shown_marks, ["シェアハピ"], {2}) == []
    assert speech_edit.occurrences(shown_marks, ["⚪︎シ"], set()) == [(0, 2)]


def test_levels_pauses_and_gaps_come_from_the_voice() -> None:
    level = speech_edit.levels(voiced([(0.0, 1.0), (1.05, 2.0), (2.5, 3.0)]))
    assert len(level) == 1000
    assert level[0] > -20 and level[102] == speech_edit.SILENT_DB
    assert speech_edit.pause_level(level) == speech_edit.PAUSE_LOWEST_DB
    assert speech_edit.pause_level(np.zeros(0)) == speech_edit.PAUSE_LOWEST_DB
    assert np.round(speech_edit.pauses(level), 3).tolist() == [[2.0, 2.5], [3.0, 10.0]]
    assert np.round(speech_edit.gaps(level), 3).tolist()[:2] == [[1.0, 1.05], [2.0, 2.5]]
    assert speech_edit.quietest(level, 0.5, 1.5) == pytest.approx(1.0)
    assert speech_edit.quietest(level, 5.0, 6.0) == 5.0


def test_a_cut_starts_and_ends_in_the_voices_pauses() -> None:
    level = speech_edit.levels(VOICE)
    breaks = (speech_edit.pauses(level), speech_edit.gaps(level))
    shown_marks = speech_edit.shown(SPOKEN)
    span = speech_edit.cut_span(shown_marks, (5, 14), level, breaks, RATE)
    # The pause before (0.6-2.0 s) and the one after (2.9-5.0 s) are each split in their middle.
    assert (span.start, span.end, span.text) == (39, 118, "フォローありがとう")


def test_a_cut_inside_speech_keeps_clear_of_the_words_around_it() -> None:
    level = speech_edit.levels(voiced([(0.0, 4.0)]))
    breaks = (speech_edit.pauses(level), speech_edit.gaps(level))
    shown_marks = marks("なのにフォローありがとうこんばんは", step=6)
    span = speech_edit.cut_span(shown_marks, (3, 12), level, breaks, RATE)
    assert (span.start, span.end) == (18, 71)  # the onset's lead, then the next word's
    far = [*marks("フォローありがとう", step=3), speech_edit.Mark("こ", 200, 0)]
    level = speech_edit.levels(voiced([(0.0, 3.0), (3.4, 9.0)], seconds=30.0))  # mostly silent
    breaks = (speech_edit.pauses(level), speech_edit.gaps(level))
    span = speech_edit.cut_span(far, (0, 9), level, breaks, RATE)
    assert span.end == 96  # the gap before the far next word: the 3.0-3.4 s pause
    softer = voiced([(0.0, 9.0)], seconds=30.0)
    softer[32000:33600] //= 4  # 2.0-2.1 s quieter, never a gap
    level = speech_edit.levels(softer)
    breaks = (speech_edit.pauses(level), speech_edit.gaps(level))
    span = speech_edit.cut_span(far, (0, 9), level, breaks, RATE)
    assert 60 <= span.end <= 63  # no break near: the quietest moment after the last onset


def test_a_packed_acknowledgment_ends_in_the_gap_after_the_misplaced_next_word() -> None:
    # 19:26 and 29:37: the next word's onset sits in the acknowledgment's own voice.
    level = speech_edit.levels(voiced([(0.0, 1.0), (1.05, 3.0)]))
    breaks = (speech_edit.pauses(level), speech_edit.gaps(level))
    shown_marks = [*marks("フォローありがとう", step=1), speech_edit.Mark("演", 20, 1)]
    span = speech_edit.cut_span(shown_marks, (0, 9), level, breaks, RATE)
    assert span.end == 31  # the 1.0-1.05 s gap, past the next word's onset at frame 20
    inside = [*marks("フォローありがとう", step=3), speech_edit.Mark("演", 40, 1)]
    span = speech_edit.cut_span(inside, (0, 9), level, breaks, RATE)
    assert span.end == 31  # the last gap before the next word's onset
    early = [speech_edit.Mark("あ", 0, 0), *marks("フォロー", start=31, step=3)]
    span = speech_edit.cut_span(early, (1, 5), level, breaks, RATE)
    assert span.start == 31  # a gap just before the first onset


def test_spans_merge_move_frames_and_leave_kept_ranges() -> None:
    spans = [
        speech_edit.Span(10, 20, "a"),
        speech_edit.Span(18, 25, "b"),
        speech_edit.Span(40, 40, "c"),
        speech_edit.Span(280, 320, "d"),
    ]
    cuts = speech_edit.merged(spans, 300)
    assert cuts == [speech_edit.Span(10, 25, "ab"), speech_edit.Span(280, 300, "d")]
    move = speech_edit.mover(cuts)
    assert [move(5), move(10), move(24), move(25), move(279), move(299)] == [
        5,
        10,
        10,
        10,
        264,
        265,
    ]
    assert speech_edit.mover([])(7) == 7
    assert speech_edit.kept(cuts, 300) == [(0, 10), (25, 280)]
    assert speech_edit.kept([speech_edit.Span(0, 5, "")], 10) == [(5, 10)]
    assert speech_edit.selection([(0, 10), (25, 280)]) == "between(n,0,9)+between(n,25,279)"


def test_source_seconds_map_through_the_cut_plan() -> None:
    rows: list[dict[str, object]] = [
        {"source_start_frame": 30, "source_end_frame": 90, "output_start_frame": 0},
        {"source_start_frame": 120, "source_end_frame": 330, "output_start_frame": 60},
    ]
    assert speech_edit.source_span(rows, 2.0, 2.5, RATE) == speech_edit.Span(30, 45, "")
    assert speech_edit.source_span(rows, 2.5, 4.5, RATE) == speech_edit.Span(45, 75, "")
    assert speech_edit.source_span(rows, 0.0, 0.5, RATE) is None


def test_an_edit_cuts_mutes_omits_and_respells() -> None:
    wanted = speech_edit_evidence.intent(INTENT)
    assert wanted is not None
    edited = speech_edit.edit(SPOKEN, wanted, level=speech_edit.levels(VOICE), rows=ROWS)
    assert [(cut.start, cut.end) for cut in edited.cuts] == [(39, 118)]
    assert [(mute.start, mute.end, mute.text) for mute in edited.mutes] == [
        (180, 195, "フォローありがとう")
    ]
    assert [span.text for span in edited.omitted] == ["シェアハピ"]
    assert [span.text for span in edited.replaced] == ["コシアン"]
    assert edited.frames == 221
    titles = edited.plan["titles"]
    assert isinstance(titles, list)
    assert [page["text"] for page in titles] == ["こんにちは", "です", "こしあん好き"]
    assert [page["startFrame"] for page in titles] == [0, 160 - 79, 200 - 79]  # from 「で」
    assert titles[1]["graphemeFrames"] == [81, 83]
    assert edited.plan["frames"] == 221


def test_pages_settle_without_overlapping() -> None:
    pages = speech_edit.settled([title("あい", 0, 50, [0, 40]), title("うえ", 20, 60, [20, 30])])
    assert [(page["startFrame"], page["endFrame"], page["graphemeFrames"]) for page in pages] == [
        (0, 41, [0, 40]),
        (41, 60, [41, 41]),
    ]


def test_another_speaker_keeps_its_clock_while_one_speaker_still_closes() -> None:
    pages = speech_edit.settled(
        [
            {**title("あい", 0, 100, [0, 90]), "speaker": "left"},
            {**title("うえ", 20, 40, [20, 30]), "speaker": "right"},
            {**title("おか", 50, 80, [50, 70]), "speaker": "left"},
        ]
    )
    assert [
        (page["speaker"], page["startFrame"], page["endFrame"], page["graphemeFrames"])
        for page in pages
    ] == [
        ("left", 0, 91, [0, 90]),
        ("right", 20, 40, [20, 30]),
        ("left", 91, 92, [91, 91]),
    ]


def test_the_srt_and_face_track_follow_the_edited_plan() -> None:
    edited = plan(title("こんにちは", 0, 30, [3, 6, 9, 12, 15]), title("です", 81, 100, [81, 83]))
    assert speech_edit_evidence.srt(edited) == (
        "1\n00:00:00,100 --> 00:00:01,000\nこんにちは\n\n2\n00:00:02,700 --> 00:00:03,333\nです\n\n"
    )
    track = {
        "version": 2,
        "samples": [
            {"frame": 0, "boxes": []},
            {"frame": 50, "boxes": []},
            {"frame": 120, "boxes": []},
        ],
    }
    moved = speech_edit.moved_faces(track, [speech_edit.Span(39, 118, "")])
    assert moved["samples"] == [{"frame": 0, "boxes": []}, {"frame": 41, "boxes": []}]


def test_shaped_audio_silences_mutes_and_fades_joints() -> None:
    source = np.ones((100, 2), np.float32)
    parts = list(
        speech_edit.shaped_audio(
            source, [(0, 4), (6, 12)], [speech_edit.Span(8, 9, "")], per_frame=10, sample_rate=1000
        )
    )
    first, second = parts
    assert first.shape == (40, 2) and second.shape == (60, 2)
    assert first[0, 0] == 1.0 and first[-1, 0] == 0.0  # faded into the joint
    assert second[0, 0] == 0.0  # faded in after the joint
    assert second[15, 0] == pytest.approx(0.25) and second[35, 0] == pytest.approx(0.25)  # ramps
    assert np.all(second[20:30] == 0.0)  # the mute
    assert np.all(second[40:] == 0.0)  # padded with silence past the source


def test_a_movie_is_rendered_without_its_cuts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_edit, "VIDEO_CODEC", ("-c:v", "libx264", "-crf", "12"))
    base = movie(tmp_path / "base.mp4")
    assert speech_edit.stream_audio(base, FFPROBE) == (48000, 1)
    edited = speech_edit.Edit(
        (speech_edit.Span(60, 90, "x"),), (speech_edit.Span(200, 210, "m"),), (), (), {}, 270
    )
    output = tmp_path / "out.mp4"
    speech_edit.render(base, edited, 300, output, ffmpeg=FFMPEG, ffprobe=FFPROBE, rate=RATE)
    probe = youtube_master.probe(output, FFPROBE)
    assert probe.frames == 270 and len(probe.audio) == 1 and abs(probe.audio[0] - 9.0) < 0.04
    assert (
        speech_edit.mapped_psnr(base, output, [(0, 60), (90, 300)], ffmpeg=FFMPEG, rate=RATE) > 40
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == ["base.mp4", "out.mp4"]
    silent = movie(tmp_path / "silent.mp4", audio=False)
    with pytest.raises(ReplayError, match="exactly one audio stream"):
        speech_edit.stream_audio(silent, FFPROBE)
    monkeypatch.setattr(speech_edit, "stream_audio", lambda *_: (44100, 1))
    with pytest.raises(ReplayError, match="does not divide"):
        speech_edit.render(base, edited, 300, output, ffmpeg=FFMPEG, ffprobe=FFPROBE, rate=8)


def test_psnr_needs_ffmpegs_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Reported:
        stderr = "no numbers here"

    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: Reported())
    with pytest.raises(ReplayError, match="no PSNR"):
        speech_edit.mapped_psnr(
            tmp_path / "a.mp4", tmp_path / "b.mp4", [(0, 1)], ffmpeg=FFMPEG, rate=RATE
        )
    Reported.stderr = "average:inf"
    assert speech_edit.mapped_psnr(
        tmp_path / "a.mp4", tmp_path / "b.mp4", [(0, 1)], ffmpeg=FFMPEG, rate=RATE
    ) == float("inf")


def recording(tmp_path: Path) -> tuple[Path, Path]:
    """An edit root with its configs, and a gated delivery beside its plan and sidecars."""
    root = tmp_path / "edits" / "replay-42"
    root.mkdir(parents=True)
    (root / "edit-config.json").write_text('{"version": 1}\n', encoding="utf-8")
    (root / "video-config.json").write_text(
        json.dumps({"version": 1, "speechEdit": INTENT}), encoding="utf-8"
    )
    base = movie(
        tmp_path / "store" / "replay-42" / "revisions" / "rev" / "delivery" / "replay-42-review.mp4"
    )
    (base.parent / "replay-42-review.captions.json").write_text(
        json.dumps({**SPOKEN, "movie": base.name}, ensure_ascii=False), encoding="utf-8"
    )
    base.with_suffix(".srt").write_text("old\n", encoding="utf-8")
    base.with_suffix(".bgm.json").write_text('{"file": ""}\n', encoding="utf-8")
    faces = {
        "version": 2,
        "clock": "delivery",
        "rate": 30,
        "width": 64,
        "height": 112,
        "source": {"model": "m", "modelSha256": "0" * 64, "file": "t", "sha256": "0" * 64},
        "samples": [{"frame": 0, "boxes": []}, {"frame": 100, "boxes": []}],
    }
    base.with_suffix(".faces.json").write_text(json.dumps(faces), encoding="utf-8")
    summaries = base.with_suffix(".srt.summaries")
    summaries.mkdir()
    (summaries / "current.json").write_text("{}", encoding="utf-8")
    return root, base


def test_a_delivery_is_edited_published_and_its_base_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_edit, "VIDEO_CODEC", ("-c:v", "libx264", "-crf", "12"))
    monkeypatch.setattr(youtube_master, "DELETIONS", tmp_path / "deletions.md")
    monkeypatch.setattr(speech_edit, "analysis_samples", lambda *_: VOICE)
    superseded: list[Path] = []
    monkeypatch.setattr(
        edit_completion, "supersede_replaced", lambda _root, path: superseded.append(path)
    )
    root, base = recording(tmp_path)
    wanted = speech_edit_evidence.intent(INTENT)
    assert wanted is not None and speech_edit.published_before(base) is None
    with pytest.raises(ReplayError, match="has not passed"):
        speech_edit.made(
            root,
            base,
            wanted,
            gate={},
            rows=ROWS,
            work=tmp_path / "work",
            ffmpeg=FFMPEG,
            ffprobe=FFPROBE,
        )
    published = speech_edit.made(
        root,
        base,
        wanted,
        gate={"passed": True},
        rows=ROWS,
        work=tmp_path / "work",
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    assert published.parents[1].name.startswith("speech-") and published.name == base.name
    assert superseded == [published]
    assert not base.exists() and not base.with_suffix(".srt.summaries").exists()
    assert speech_edit.published_before(base) == published
    assert published.with_suffix(".bgm.json").is_file()
    faces = json.loads(published.with_suffix(".faces.json").read_text(encoding="utf-8"))
    assert [sample["frame"] for sample in faces["samples"]] == [0]
    evidence = json.loads(
        (published.parents[1] / "metadata" / speech_edit_evidence.EVIDENCE).read_text("utf-8")
    )
    assert evidence["cuts"] == [{"startFrame": 39, "endFrame": 118, "text": "フォローありがとう"}]
    assert evidence["base"]["gate"] == {"passed": True} and evidence["movie"]["frames"] == 221
    assert "replaced by its speech edit" in (tmp_path / "deletions.md").read_text(encoding="utf-8")
    assert (
        speech_edit_evidence.assess(
            published.parents[1] / "metadata" / speech_edit_evidence.EVIDENCE,
            delivery=published,
            root=root,
        )
        == {}
    )


def test_an_edit_failing_its_checks_keeps_the_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_edit, "VIDEO_CODEC", ("-c:v", "libx264", "-crf", "12"))
    monkeypatch.setattr(speech_edit, "analysis_samples", lambda *_: VOICE)
    root, base = recording(tmp_path)
    wanted = speech_edit_evidence.intent(INTENT)
    assert wanted is not None
    monkeypatch.setattr(speech_edit, "mapped_psnr", lambda *_a, **_k: 12.0)
    with pytest.raises(ReplayError, match="PSNR 12.0"):
        speech_edit.made(
            root,
            base,
            wanted,
            gate={"passed": True},
            rows=ROWS,
            work=tmp_path / "w",
            ffmpeg=FFMPEG,
            ffprobe=FFPROBE,
        )
    monkeypatch.setattr(
        youtube_master, "probe", lambda *_: youtube_master.Probe((64, 112), 9, 0.3, ())
    )
    with pytest.raises(ReplayError, match="holds 9 frames, not 221"):
        speech_edit.made(
            root,
            base,
            wanted,
            gate={"passed": True},
            rows=ROWS,
            work=tmp_path / "w",
            ffmpeg=FFMPEG,
            ffprobe=FFPROBE,
        )
    assert base.is_file()


def test_a_published_edit_failing_its_gate_keeps_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_edit, "VIDEO_CODEC", ("-c:v", "libx264", "-crf", "12"))
    monkeypatch.setattr(speech_edit, "analysis_samples", lambda *_: VOICE)
    monkeypatch.setattr(edit_completion, "supersede_replaced", lambda *_: [])
    monkeypatch.setattr(speech_edit, "assess", lambda *_a, **_k: {"transcription": "differs"})
    root, base = recording(tmp_path)
    wanted = speech_edit_evidence.intent(INTENT)
    assert wanted is not None
    with pytest.raises(ReplayError, match="fails its completion check"):
        speech_edit.made(
            root,
            base,
            wanted,
            gate={"passed": True},
            rows=ROWS,
            work=tmp_path / "w",
            ffmpeg=FFMPEG,
            ffprobe=FFPROBE,
        )
    assert base.is_file()


def edited_delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    monkeypatch.setattr(speech_edit, "VIDEO_CODEC", ("-c:v", "libx264", "-crf", "12"))
    monkeypatch.setattr(youtube_master, "DELETIONS", tmp_path / "deletions.md")
    monkeypatch.setattr(speech_edit, "analysis_samples", lambda *_: VOICE)
    monkeypatch.setattr(edit_completion, "supersede_replaced", lambda *_: [])
    root, base = recording(tmp_path)
    wanted = speech_edit_evidence.intent(INTENT)
    assert wanted is not None
    published = speech_edit.made(
        root,
        base,
        wanted,
        gate={"passed": True},
        rows=ROWS,
        work=tmp_path / "work",
        ffmpeg=FFMPEG,
        ffprobe=FFPROBE,
    )
    return root, published, published.parents[1] / "metadata" / speech_edit_evidence.EVIDENCE


def test_the_gate_refuses_changed_evidence_settings_or_movies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, published, evidence = edited_delivery(tmp_path, monkeypatch)
    data = json.loads(evidence.read_text(encoding="utf-8"))

    def failing(**changes: object) -> dict[str, str]:
        evidence.write_text(json.dumps({**data, **changes}), encoding="utf-8")
        return speech_edit_evidence.assess(evidence, delivery=published, root=root)

    assert set(failing(version=2)["silence_cut"].split(":")[:1]) == {"Invalid speech-edit evidence"}
    assert "edit configuration changed" in failing(editConfigSHA256="0")["bgm_removal"]
    assert "speechEdit changed" in failing(intent={**data["intent"], "omit": []})["transcription"]
    assert "another movie" in failing(movie={**data["movie"], "bytes": 1})["dynamic_captions"]
    assert "had not passed" in failing(base={**data["base"], "gate": {}})["silence_cut"]
    assert failing(cuts=[])["silence_cut"].startswith("movie frames differ")
    evidence.write_text(json.dumps(data), encoding="utf-8")
    published.with_suffix(".srt").write_text("other\n", encoding="utf-8")
    assert speech_edit_evidence.assess(evidence, delivery=published, root=root) == {
        "transcription": "the SRT differs from the caption plan's pages"
    }
    plan_path = published.with_name(f"{published.stem}.captions.json")
    plan_data = json.loads(plan_path.read_text(encoding="utf-8"))
    plan_path.chmod(0o600)
    plan_path.write_text(json.dumps({**plan_data, "movie": "other.mp4"}), encoding="utf-8")
    assert (
        "another movie"
        in speech_edit_evidence.assess(evidence, delivery=published, root=root)["dynamic_captions"]
    )
    plan_path.write_text(json.dumps(plan_data), encoding="utf-8")
    published.with_suffix(".srt").write_text(speech_edit_evidence.srt(plan_data), encoding="utf-8")
    monkeypatch.setattr(movie_decode, "decodes", lambda *_a, **_k: False)
    monkeypatch.setattr(speech_edit_evidence, "probe", lambda *_: (221, 7.367, []))
    assert speech_edit_evidence.assess(evidence, delivery=published, root=root) == {
        "bgm_removal": "not exactly one audio stream as long as the video",
        "dynamic_captions": "the movie does not decode cleanly",
    }
    (root / "video-config.json").write_text('{"version": 1}', encoding="utf-8")
    assert (
        "speechEdit changed"
        in speech_edit_evidence.assess(evidence, delivery=published, root=root)["bgm_removal"]
    )


def test_the_completion_gate_reads_speech_edit_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, published, _ = edited_delivery(tmp_path, monkeypatch)
    assert edit_completion.assess_delivery(published, root=root) == {}


def test_the_plan_command_prints_what_would_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(speech_edit, "analysis_samples", lambda *_: VOICE)
    root, base = recording(tmp_path)
    cuts = tmp_path / "supported-cuts.json"
    cuts.write_text(json.dumps({"cuts": ROWS}), encoding="utf-8")
    assert speech_edit.main(["plan", str(root), str(base), str(cuts)]) == 0
    out = capsys.readouterr().out
    assert "cut         1.300-    3.933 フォローありがとう" in out
    assert "mute        6.000-    6.500 フォローありがとう" in out
    assert out.strip().endswith("221 frames left of 300")
    (root / "video-config.json").write_text('{"version": 1}', encoding="utf-8")
    with pytest.raises(ReplayError, match="has no speechEdit"):
        speech_edit.main(["plan", str(root), str(base), str(cuts)])


def test_analysis_samples_are_the_movies_mono_16k_voice(tmp_path: Path) -> None:
    samples = speech_edit.analysis_samples(movie(tmp_path / "base.mp4", seconds=1.0), FFMPEG)
    assert samples.dtype == np.dtype("<i2") and abs(len(samples) - 16000) < 1100


def test_the_gate_probe_needs_one_video_stream(tmp_path: Path) -> None:
    source = movie(tmp_path / "base.mp4", seconds=1.0)
    frames, seconds, audio = speech_edit_evidence.probe(source)
    assert frames == 30 and abs(seconds - 1.0) < 0.05 and len(audio) == 1
    sound = tmp_path / "sound.m4a"
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-i", str(source), "-vn", "-c:a", "copy", str(sound)],
        check=True,
    )
    with pytest.raises(ReplayError, match="exactly one video stream"):
        speech_edit_evidence.probe(sound)
