"""A wide source is recomposed as a stack of its own regions, keeping every frame's time."""

import json
import subprocess
from pathlib import Path

import pytest

from replay import source_stack as stacked
from replay import source_vertical
from replay.core import ReplayError
from replay.source_lead_in import sha256, video_pts

ORIENTATION = {
    "stack": [
        {"crop": [0, 60, 120, 120], "height": 960},
        {"crop": [120, 0, 120, 120], "height": 960},
    ],
    "leftOut": [[0, 0, 120, 60]],
}
STACK = stacked.Stack(
    panels=(((0, 60, 120, 120), 960, 1080), ((120, 0, 120, 120), 960, 1080)),
    left_out=((0, 0, 120, 60),),
)
NARROW = stacked.Stack(
    panels=(((0, 60, 120, 120), 960, 1080), ((120, 0, 60, 120), 960, 540)),
    left_out=((0, 0, 120, 60),),
)


def configured(root: Path, orientation: object) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "video-config.json").write_text(
        json.dumps({"version": 1, "orientation": orientation}), encoding="utf-8"
    )
    return root


def source_movie(tmp_path: Path) -> Path:
    """A 1 s 240x180 picture whose luma is its column, with a tone."""
    output = tmp_path / "2026-11-07_15-02-30_JST_youtube-x.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "nullsrc=size=240x180:rate=30:d=1",
         "-f", "lavfi", "-i", "sine=duration=1:sample_rate=48000",
         "-vf", "geq=lum='X':cb=128:cr=128", "-c:v", "libx264", "-qp", "0",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(output)],
        check=True,
    )  # fmt: skip
    return output


def size_of(movie: Path) -> str:
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
         "stream=width,height,sample_aspect_ratio", "-of", "csv=p=0", str(movie)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def test_the_stack_is_read_only_from_a_stacked_orientation(tmp_path: Path) -> None:
    assert stacked.intent(tmp_path) is None
    assert stacked.intent(configured(tmp_path / "source", "source")) is None
    framed = {"aspect": [9, 16], "follow": "character"}
    assert stacked.intent(configured(tmp_path / "framed", framed)) is None
    root = configured(tmp_path / "stacked", ORIENTATION)
    assert stacked.intent(root) == STACK
    assert source_vertical.intent(root) is None


def test_a_narrower_panel_s_sides_continue_its_outermost_columns() -> None:
    assert stacked.panel_graph("p1", (1582, 680, 338, 400), 960, 812) == (
        "[p1]crop=338:400:1582:680,scale=812:960:flags=lanczos,setsar=1,split=3[p1c][p1l][p1r];"
        "[p1l]crop=2:960:0:0,scale=134:960,gblur=sigma=32:sigmaV=32,setsar=1[p1a];"
        "[p1r]crop=2:960:810:0,scale=134:960,gblur=sigma=32:sigmaV=32,setsar=1[p1b];"
        "[p1a][p1c][p1b]hstack=inputs=3[p1s]"
    )


def test_the_graph_crops_scales_and_stacks_each_panel() -> None:
    assert stacked.graph(STACK) == (
        "[0:v]split=2[p0][p1];"
        "[p0]crop=120:120:0:60,scale=1080:960:flags=lanczos,setsar=1[p0s];"
        "[p1]crop=120:120:120:0,scale=1080:960:flags=lanczos,setsar=1[p1s];"
        "[p0s][p1s]vstack=inputs=2[v]"
    )


def test_the_copy_fills_the_canvas_keeps_pts_and_audio_and_is_reused(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "out"
    output = stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert output == directory / source.name
    assert size_of(output) == "1080,1920,1:1"
    assert video_pts(output, "ffprobe") == video_pts(source, "ffprobe")
    record = json.loads((directory / "vertical.json").read_text(encoding="utf-8"))
    assert record["source"] == str(source)
    assert record["output"] == str(output)
    assert record["outputSHA256"] == sha256(output)
    assert record["panels"] == [[[0, 60, 120, 120], 960, 1080], [[120, 0, 120, 120], 960, 1080]]
    assert record["leftOut"] == [[0, 0, 120, 60]]
    assert record["frames"] == 30
    made = output.stat().st_mtime_ns
    again = stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert again == output
    assert output.stat().st_mtime_ns == made
    assert stacked.prepared(source, directory, NARROW, ffmpeg="ffmpeg", ffprobe="ffprobe") == output
    assert output.stat().st_mtime_ns == made
    output.write_bytes(b"changed")
    with pytest.raises(ReplayError, match="no longer matches"):
        stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_the_same_panels_compose_the_prepared_copy(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "out"
    output = stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert stacked.relaid(STACK, output, directory, ffmpeg="ffmpeg", ffprobe="ffprobe") == output
    assert sorted(path.name for path in directory.iterdir()) == [source.name, "vertical.json"]


def test_changed_panels_make_another_copy_with_the_same_frames(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "out"
    output = stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    before = sha256(output)
    laid = stacked.relaid(NARROW, output, directory, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert laid.parent.parent == directory
    assert laid.parent.name.startswith("layout-")
    assert laid.name == source.name
    assert size_of(laid) == "1080,1920,1:1"
    assert video_pts(laid, "ffprobe") == video_pts(source, "ffprobe")
    assert sha256(output) == before
    record = json.loads((laid.parent / "vertical.json").read_text(encoding="utf-8"))
    assert record["panels"] == [[[0, 60, 120, 120], 960, 1080], [[120, 0, 60, 120], 960, 540]]
    made = laid.stat().st_mtime_ns
    again = stacked.relaid(NARROW, output, directory, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert again == laid
    assert laid.stat().st_mtime_ns == made


def test_a_lead_in_copy_refuses_changed_panels_and_keeps_the_same_ones(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "out"
    stacked.prepared(source, directory, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    lead_in = tmp_path / "lead-in" / source.name
    assert stacked.relaid(STACK, lead_in, directory, ffmpeg="ffmpeg", ffprobe="ffprobe") == lead_in
    with pytest.raises(ReplayError, match="lead-in"):
        stacked.relaid(NARROW, lead_in, directory, ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_a_panel_outside_the_frame_and_the_source_directory_are_refused(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    with pytest.raises(ReplayError, match="apart from its source"):
        stacked.prepared(source, tmp_path, STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    wide = stacked.Stack(
        panels=(((200, 0, 120, 120), 960, 1080), ((0, 0, 120, 120), 960, 1080)), left_out=()
    )
    with pytest.raises(ReplayError, match="outside the source frame"):
        stacked.prepared(source, tmp_path / "out", wide, ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_a_copy_that_moved_a_frame_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = source_movie(tmp_path)
    times = iter([[0, 1], [0, 2]])
    monkeypatch.setattr(stacked, "video_pts", lambda _movie, _ffprobe: next(times))
    with pytest.raises(ReplayError, match="moved a source frame"):
        stacked.prepared(source, tmp_path / "out", STACK, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert (tmp_path / "out" / source.name).exists() is False
