"""A plan is made from a delivery's SRT and audio when no caption parts remain."""

import json
from pathlib import Path

import pytest

from replay import caption_plan, caption_plan_srt, caption_revision
from replay.core import ReplayError
from replay.recordings import record

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"


def reference() -> dict[str, object]:
    return record(json.loads(FIXTURE.read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def no_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        caption_revision, "voice_map", lambda _ffmpeg, _movie: caption_revision.VoiceMap()
    )
    monkeypatch.setattr(caption_revision, "silent_spans", lambda _ffmpeg, _movie: [])
    monkeypatch.setattr(caption_plan, "probed", lambda _movie, _ffprobe: (1080, 1920, 30, 300))


def test_onsets_are_spaced_over_the_voice_and_skip_a_gap() -> None:
    assert caption_plan_srt.voiced_onsets(0.0, 3.0, 4, [(1.0, 2.0)]) == [0.0, 0.5, 2.0, 2.5]


def test_onsets_in_all_silence_use_the_whole_cue() -> None:
    assert caption_plan_srt.voiced_onsets(1.0, 2.0, 2, [(0.0, 3.0)]) == [1.0, 1.5]


def test_a_title_per_cue_that_never_overlaps_and_an_empty_cue_goes() -> None:
    cues = [
        ("00:00:00,000 --> 00:00:01,000", "あい\nう"),
        ("00:00:00,900 --> 00:00:02,000", "え"),
        ("00:00:02,000 --> 00:00:03,000", " "),
    ]
    assert caption_plan_srt.srt_titles(cues, gaps=[], rate=30, frames=300, y=-5.0) == [
        {
            "text": "あいう",
            "startFrame": 0,
            "endFrame": 30,
            "x": 0,
            "y": -5.0,
            "graphemeFrames": [0, 10, 20],
        },
        {
            "text": "え",
            "startFrame": 30,
            "endFrame": 60,
            "x": 0,
            "y": -5.0,
            "graphemeFrames": [30],
        },
    ]


def test_the_style_follows_the_long_edge() -> None:
    style = caption_plan_srt.scaled_style(reference(), 3840, 2160)
    assert style["fontSize"] == 165.91160220994475
    assert style["gradientTop"] == "#97D8F7"


def test_a_movie_with_only_an_srt_gets_a_drawn_plan_at_the_current_revision(tmp_path: Path) -> None:
    movie = tmp_path / "m-review.mp4"
    movie.touch()
    movie.with_suffix(".srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8"
    )
    assert caption_plan_srt.main([str(movie), "--style-from", str(FIXTURE)]) == 0
    plan = json.loads(movie.with_suffix(".captions.json").read_text(encoding="utf-8"))
    assert plan["burned"] is False
    assert plan["captionRevision"] == 7
    assert plan["movie"] == "m-review.mp4"
    assert plan["titles"][0]["text"] == "こんにちは"
    assert plan["titles"][0]["y"] == -576.0


def test_a_burned_plan_keeps_its_titles_and_becomes_drawn(tmp_path: Path) -> None:
    movie = tmp_path / "synthetic-review.mp4"
    movie.touch()
    movie.with_suffix(".srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nふぅ\n\n", encoding="utf-8"
    )
    burned = {
        **reference(),
        "burned": True,
        "nameplate": None,
        "titles": [
            {
                "text": "ふぅ",
                "startFrame": 14,
                "endFrame": 34,
                "x": 7.0,
                "y": 9.0,
                "graphemeFrames": [14, 18],
            }
        ],
    }
    movie.with_suffix(".captions.json").write_text(json.dumps(burned), encoding="utf-8")
    assert caption_plan_srt.main([str(movie), "--style-from", str(FIXTURE)]) == 0
    plan = json.loads(movie.with_suffix(".captions.json").read_text(encoding="utf-8"))
    assert plan["burned"] is False
    assert plan["titles"][0]["x"] == 7.0


def test_a_movie_with_no_srt_fails_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "gone-review.mp4"
    assert caption_plan_srt.main([str(missing), "--style-from", str(FIXTURE)]) == 1
    assert capsys.readouterr().out.startswith("FAIL ")
    with pytest.raises(ReplayError, match="no SRT"):
        caption_plan_srt.write_plan(missing, reference=reference(), terms=(), ffprobe="ffprobe")


def test_a_movie_keeping_its_music_is_not_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_ffmpeg: str, _movie: Path) -> None:
        raise AssertionError("measured")

    monkeypatch.setattr(caption_revision, "voice_map", refuse)
    monkeypatch.setattr(caption_revision, "silent_spans", refuse)
    movie = tmp_path / "m-review.mp4"
    movie.touch()
    movie.with_suffix(".srt").write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n\n", encoding="utf-8"
    )
    arguments = [str(movie), "--style-from", str(FIXTURE), "--music-kept"]
    assert caption_plan_srt.main(arguments) == 0
    plan = json.loads(movie.with_suffix(".captions.json").read_text(encoding="utf-8"))
    assert plan["titles"][0]["graphemeFrames"] == [30, 36, 42, 48, 54]
