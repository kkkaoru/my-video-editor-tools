"""A highlight clip joins chosen ranges of a delivery without cutting a caption mid-line."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from replay import caption_faces
from replay import highlight_clip as clip
from replay.core import ReplayError

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
CUES = [(1.0, 3.0, ("a",)), (4.0, 10.0, ("b",)), (12.0, 13.0, ("c",))]


def test_times_and_ranges_read_minutes_and_seconds() -> None:
    assert clip.seconds("1:02") == 62.0
    assert clip.seconds("7.5") == 7.5
    assert clip.span("0:51-1:02") == (51.0, 62.0)
    with pytest.raises(ReplayError, match="Unreadable time"):
        clip.seconds("x:10")
    with pytest.raises(ReplayError, match="START before END"):
        clip.span("1:02-0:51")
    with pytest.raises(ReplayError, match="START before END"):
        clip.span("12")


def test_edges_inside_a_caption_move_out_to_keep_it_whole() -> None:
    assert clip.snapped(2.0, CUES, start=True) == 1.0
    assert clip.snapped(2.0, CUES, start=False) == 3.0
    assert clip.snapped(3.5, CUES, start=True) == 3.5
    assert clip.snapped(8.0, CUES, start=True) == 10.0
    assert clip.snapped(5.0, CUES, start=False) == 4.0
    assert clip.adjusted([(2.0, 3.5), (12.5, 20.0)], CUES, 15.0) == [(1.0, 3.5), (12.0, 15.0)]
    with pytest.raises(ReplayError, match="overlap"):
        clip.adjusted([(2.0, 8.0), (5.0, 11.0)], CUES, 15.0)


def test_exact_edges_stay_where_a_caption_plan_wants_them() -> None:
    # A delivery whose captions are drawn beside it is not cut whole: the asked edges are kept.
    assert clip.adjusted([(2.0, 3.5), (12.5, 20.0)], CUES, 15.0, keep_edges=True) == [
        (2.0, 3.5),
        (12.5, 15.0),
    ]


def test_joined_cues_follow_each_range_in_order() -> None:
    assert clip.joined_cues(CUES, [(1.0, 3.5), (12.0, 15.0)]) == [
        (0.0, 2.0, ("a",)),
        (2.5, 3.5, ("c",)),
    ]


def test_the_command_trims_fades_and_concatenates() -> None:
    command = clip.command(Path("/m.mp4"), [(1.0, 2.0), (5.0, 7.0)], Path("/o.mp4"), ffmpeg=FFMPEG)
    assert command[command.index("-filter_complex") + 1] == (
        "[0:v]trim=1.000:2.000,setpts=PTS-STARTPTS[v0];"
        "[0:a]atrim=1.000:2.000,asetpts=PTS-STARTPTS,"
        "afade=t=in:d=0.015,afade=t=out:st=0.985:d=0.015[a0];"
        "[0:v]trim=5.000:7.000,setpts=PTS-STARTPTS[v1];"
        "[0:a]atrim=5.000:7.000,asetpts=PTS-STARTPTS,"
        "afade=t=in:d=0.015,afade=t=out:st=1.985:d=0.015[a1];"
        "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]"
    )


def test_a_longer_fade_out_ends_only_the_clips_last_sound() -> None:
    command = clip.command(Path("/m.mp4"), [(1.0, 3.0), (5.0, 8.0)], Path("/o.mp4"),
                           ffmpeg=FFMPEG, fade_out=0.5)  # fmt: skip
    graph = command[command.index("-filter_complex") + 1]
    assert "afade=t=out:st=1.985:d=0.015" in graph  # the join keeps its 15 ms guard
    assert "afade=t=out:st=2.500:d=0.500" in graph  # the end trails off over half a second


def delivery(tmp_path: Path) -> Path:
    movie = tmp_path / "lib" / "rec" / "delivery" / "S_JST_rec-review.mp4"
    movie.parent.mkdir(parents=True)
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=108x192:rate=10:d=15",
         "-f", "lavfi", "-i", "sine=d=15", "-c:v", "libx264", "-c:a", "aac", "-shortest",
         str(movie)],
        check=True,
    )  # fmt: skip
    movie.with_suffix(".srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\na\n\n2\n00:00:12,000 --> 00:00:13,000\nc\n",
        encoding="utf-8",
    )
    return movie


def test_a_clip_is_its_own_recording_folder_with_transcript_and_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    movie = delivery(tmp_path)
    assert clip.main([str(movie), "clip1", "0:02-0:03.5", "12.5-14"]) == 0
    folder = tmp_path / "lib" / "rec-clip1"
    output = folder / "delivery" / "S_JST_rec-clip1-review.mp4"
    assert capsys.readouterr().out == f"{output}\n"
    assert clip.duration(output, FFPROBE) == pytest.approx(4.5, abs=0.1)
    assert output.with_suffix(".srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,000 --> 00:00:02,000\na\n\n2\n00:00:02,500 --> 00:00:03,500\nc\n"
    )
    assert json.loads((folder / "highlight.json").read_text(encoding="utf-8")) == {
        "version": 1,
        "source": str(movie),
        "requested": [[2.0, 3.5], [12.5, 14.0]],
        "adjusted": [[1.0, 3.5], [12.0, 14.0]],
    }
    assert not caption_faces.path(output).exists()
    with pytest.raises(ReplayError, match="choose another name"):
        clip.make(movie, "clip1", [(2.0, 3.0)], ffmpeg=FFMPEG, ffprobe=FFPROBE)


def test_a_clips_caption_plan_keeps_the_words_its_frames_keep() -> None:
    plan = {
        "version": 1, "clock": "delivery", "burned": False, "width": 1080, "height": 1920,
        "rate": 30, "frames": 40, "style": {"fontSize": 82}, "nameplate": None,
        "titles": [{"text": "あい\nうえ", "startFrame": 0, "endFrame": 8,
                    "graphemeFrames": [0, 2, 3, 5], "x": -100, "y": 200}],
    }  # fmt: skip
    moved = clip.migrated_plan(plan, [(2, 6)], [0], movie="clip.mp4", frames=4)
    assert moved["movie"] == "clip.mp4" and moved["frames"] == 4
    assert moved["style"] == {"fontSize": 82} and moved["burned"] is False
    assert moved["titles"] == [{"text": "い\nう", "startFrame": 0, "endFrame": 4,
                                "graphemeFrames": [0, 1, 3], "x": -100, "y": 200}]  # fmt: skip
    two = clip.migrated_plan(plan, [(2, 4), (4, 8)], [0, 2], movie="c.mp4", frames=6)
    titles = cast(list[dict[str, object]], two["titles"])
    assert [(t["text"], t["startFrame"], t["graphemeFrames"]) for t in titles] == [
        ("い\n", 0, [0, 1]),
        ("う", 2, [3]),
    ]
    with pytest.raises(ReplayError, match="nameplate"):
        clip.migrated_plan({**plan, "nameplate": {"icon": "b.png"}}, [(2, 6)], [0],
                           movie="c.mp4", frames=4)  # fmt: skip


def test_a_revisions_delivery_puts_its_clip_beside_the_recording(tmp_path: Path) -> None:
    # <lib>/<recording>/revisions/<rev>/delivery: the clip is <lib>/<recording>-<name>, so the
    # viewer lists it as its own video instead of another revision of the recording.
    movie = tmp_path / "lib" / "rec" / "revisions" / "rev" / "delivery" / "S_JST_rec-review.mp4"
    movie.parent.mkdir(parents=True)
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=108x192:rate=10:d=15",
         "-f", "lavfi", "-i", "sine=d=15", "-c:v", "libx264", "-c:a", "aac", "-shortest",
         str(movie)],
        check=True,
    )  # fmt: skip
    movie.with_suffix(".srt").write_text("1\n00:00:01,000 --> 00:00:03,000\na\n", encoding="utf-8")
    assert clip.placed(movie, "cut") == (tmp_path / "lib", "rec-cut")
    assert clip.placed(tmp_path / "lib" / "rec" / "delivery" / "x.mp4", "cut") == (
        tmp_path / "lib",
        "rec-cut",
    )


def test_a_clip_carries_the_deliverys_face_track_when_it_has_one(tmp_path: Path) -> None:
    movie = delivery(tmp_path)
    source = {
        "version": 1, "clock": "delivery", "rate": 10, "width": 108, "height": 192,
        "source": {"model": "m", "modelSha256": "a" * 64, "file": "t.json", "sha256": "b" * 64},
        "samples": [
            {"frame": frame, "faceCount": 1,
             "box": {"x": 1.0, "y": 2.0, "w": 3.0, "h": 4.0, "score": 0.5}}
            for frame in (12, 20, 30, 34, 121, 130)
        ],
    }  # fmt: skip
    caption_faces.write(source, movie)
    output = clip.make(movie, "clip1", [(2.0, 3.5), (12.5, 14.0)], ffmpeg=FFMPEG, ffprobe=FFPROBE)
    faces = caption_faces.read(output)
    assert faces == {
        "version": 1, "clock": "delivery", "rate": 10, "width": 108, "height": 192,
        "source": source["source"],
        "samples": [
            {"frame": frame, "faceCount": 1,
             "box": {"x": 1.0, "y": 2.0, "w": 3.0, "h": 4.0, "score": 0.5}}
            for frame in (2, 10, 20, 24, 26, 35)
        ],
    }  # fmt: skip


def test_a_movie_outside_a_delivery_folder_or_a_bad_name_is_refused(tmp_path: Path) -> None:
    movie = delivery(tmp_path)
    with pytest.raises(ReplayError, match="delivery movie"):
        clip.make(movie, "a/b", [(2.0, 3.0)], ffmpeg=FFMPEG, ffprobe=FFPROBE)
    with pytest.raises(ReplayError, match="delivery movie"):
        clip.make(tmp_path / "x.mp4", "c", [(2.0, 3.0)], ffmpeg=FFMPEG, ffprobe=FFPROBE)
    with pytest.raises(SystemExit, match="Usage"):
        clip.main(["only"])


def test_a_movie_with_two_programs_still_has_one_frame_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printed = SimpleNamespace(stdout="30/1\n\n30/1\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: printed)
    assert clip.frame_rate(Path("/m.mp4"), FFMPEG) == 30


def test_frame_spans_are_the_frames_trim_keeps(monkeypatch: pytest.MonkeyPatch) -> None:
    assert clip.frame_spans([(1.0, 3.5), (12.0, 14.0)], 10) == [(10, 35), (120, 140)]
    assert clip.frame_spans([(1.01, 3.49)], 10) == [(11, 35)]

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "30000/1001\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ReplayError, match="not an integer"):
        clip.frame_rate(Path("/m.mp4"), FFPROBE)
    monkeypatch.setattr(
        subprocess, "run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, "x/y\n", ""))  # fmt: skip
    with pytest.raises(ReplayError, match="no readable frame rate"):
        clip.frame_rate(Path("/m.mp4"), FFPROBE)
    monkeypatch.setattr(
        subprocess, "run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, "1/0\n", ""))  # fmt: skip
    with pytest.raises(ReplayError, match="no readable frame rate"):
        clip.frame_rate(Path("/m.mp4"), FFPROBE)


def test_a_caption_plan_that_is_not_an_object_is_ignored(tmp_path: Path) -> None:
    movie = tmp_path / "x.mp4"
    movie.write_text("", encoding="utf-8")
    found = movie.with_name(f"{movie.stem}.captions.json")
    found.write_text("[]", encoding="utf-8")
    assert clip.plan_of(movie) is None


def test_titles_outside_the_spans_and_onsets_are_dropped() -> None:
    plan = {
        "version": 1, "clock": "delivery", "burned": False, "width": 1080, "height": 1920,
        "rate": 30, "frames": 40, "style": {"fontSize": 82}, "nameplate": None,
        "titles": [{"text": "あい", "startFrame": 0, "endFrame": 8,
                    "graphemeFrames": [0, 4], "x": -100, "y": 200}],
    }  # fmt: skip
    # A span after the title, and one whose onsets all fall outside it.
    assert clip.migrated_titles(plan["titles"], [(20, 30)], [0]) == []  # type: ignore[arg-type]
    assert clip.migrated_titles(plan["titles"], [(6, 8)], [0]) == []  # type: ignore[arg-type]


def test_a_line_break_at_the_kept_edge_is_stripped() -> None:
    titles = [{"text": "\nあい", "startFrame": 0, "endFrame": 8,
               "graphemeFrames": [0, 4, 6], "x": -100, "y": 200}]  # fmt: skip
    moved = clip.migrated_titles(titles, [(0, 8)], [0])
    assert moved[0]["text"] == "あい"
    assert moved[0]["graphemeFrames"] == [4, 6]


def test_titles_that_are_not_a_list_and_onsets_that_are_not_a_list_are_refused() -> None:
    with pytest.raises(ReplayError, match="lists its titles"):
        clip.migrated_plan({"nameplate": None, "titles": 5}, [(0, 4)], [0], movie="c.mp4", frames=4)
    titles = [{"text": "あ", "startFrame": 0, "endFrame": 4, "graphemeFrames": 5, "x": 0, "y": 0}]
    with pytest.raises(ReplayError, match="lists its grapheme onsets"):
        clip.migrated_titles(titles, [(0, 4)], [0])


def test_a_clip_writes_the_migrated_caption_plan_of_its_delivery(tmp_path: Path) -> None:
    movie = delivery(tmp_path)
    plan = {
        "version": 1, "clock": "delivery", "burned": False, "width": 108, "height": 192,
        "rate": 10, "frames": 150, "style": {"fontSize": 40}, "nameplate": None,
        "titles": [{"text": "あい", "startFrame": 20, "endFrame": 40,
                    "graphemeFrames": [20, 30], "x": -100, "y": 200}],
    }  # fmt: skip
    movie.with_name(f"{movie.stem}.captions.json").write_text(
        json.dumps(plan, ensure_ascii=False), encoding="utf-8"
    )
    output = clip.make(movie, "clip1", [(2.0, 3.5)], ffmpeg=FFMPEG, ffprobe=FFPROBE)
    moved = json.loads(output.with_name(f"{output.stem}.captions.json").read_text(encoding="utf-8"))
    assert moved["movie"] == output.name
    title = cast(list[dict[str, object]], moved["titles"])[0]
    assert title["text"] == "あい"
    assert title["x"] == -100 and title["y"] == 200
    start = cast(int, title["startFrame"])
    assert title["graphemeFrames"] == [start, start + 10]


def test_a_fade_out_needs_a_number_between_zero_and_five() -> None:
    with pytest.raises(SystemExit, match="needs a number"):
        clip.main(["m.mp4", "name", "1-2", "--fade-out"])
    with pytest.raises(SystemExit, match="between 0 and 5"):
        clip.main(["m.mp4", "name", "1-2", "--fade-out", "0"])
    with pytest.raises(SystemExit, match="between 0 and 5"):
        clip.main(["m.mp4", "name", "1-2", "--fade-out", "9"])
