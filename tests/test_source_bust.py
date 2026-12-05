"""A bust recording keeps the source's centre and cuts the character out of her own corner."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from replay import source_bust as busted
from replay.core import ReplayError
from replay.source_lead_in import video_pts

INSET = (1400, 540, 520, 520)
WIDE = (1920, 1080)
PICTURE = (0, 0, 1920, 1080)


def configured(root: Path, orientation: object) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "video-config.json").write_text(
        json.dumps({"version": 1, "orientation": orientation}), encoding="utf-8"
    )
    return root


def source_movie(root: Path) -> Path:
    """A 1 s 240x180 picture whose luma is its column, with a tone."""
    output = root / "2026-11-29_21-58-26_JST_youtube-x.mp4"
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


def fake_picture(root: Path) -> Path:
    """A stand-in for the native measurement: the whole frame is the picture."""
    tool = root / "source-picture"
    tool.write_text(
        f"""#!{sys.executable}
import json, subprocess, sys
request = json.load(open(sys.argv[1]))
size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
  "-show_entries", "stream=width,height", "-of", "csv=p=0", request["path"]],
  capture_output=True, text=True, check=True).stdout.strip().split(",")
print(json.dumps({{"rect": [0, 0, int(size[0]), int(size[1])]}}))
""",
        encoding="utf-8",
    )
    tool.chmod(0o700)
    return tool


def fake_matte(root: Path) -> Path:
    """A stand-in for the native tool: writes the stretch the request asks for, and says so."""
    tool = root / "foreground-matte"
    tool.write_text(
        f"""#!{sys.executable}
import json, subprocess, sys
request = json.load(open(sys.argv[1]))
crop, rate = request["crop"], request["rate"]
directory, prefix = request["directory"], request["prefix"]
start = request.get("start", 0)
count = request.get("count", rate)
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
  "-i", f"color=c=white:s={{crop['width']}}x{{crop['height']}}:r={{rate}}",
  "-frames:v", str(count), "-start_number", str(start),
  f"{{directory}}/{{prefix}}-%05d.png"], check=True)
bounds = {{"width": crop["width"], "height": crop["height"],
  "bounds": [0, 0, crop["width"], crop["height"]]}}
json.dump(bounds, open(f"{{directory}}/{{request.get('bounds', 'masks-bounds.json')}}", "w"))
print(json.dumps({{"masks": [{{"seconds": (start + index) / rate}} for index in range(count)],
  "width": crop["width"], "height": crop["height"], "frames": count,
  "duration": rate / rate,
  "bounds": [0, 0, crop["width"], crop["height"]]}}))
""",
        encoding="utf-8",
    )
    tool.chmod(0o700)
    return tool


def test_the_window_is_read_only_from_a_bust_orientation(tmp_path: Path) -> None:
    """Every other framing belongs to another module, and the stack's guard must not fire."""
    root = configured(
        tmp_path / "recording", {"aspect": [9, 16], "follow": "bust", "inset": list(INSET)}
    )
    assert busted.intent(root) == INSET
    for other in (
        "source",
        {"aspect": [9, 16], "follow": "fixed"},
        {"aspect": [9, 16], "follow": "character"},
    ):
        assert busted.intent(configured(tmp_path / f"other-{len(str(other))}", other)) is None
    assert busted.intent(tmp_path / "unconfigured") is None


def test_a_bust_orientation_without_its_window_is_refused(tmp_path: Path) -> None:
    root = configured(tmp_path / "recording", {"aspect": [9, 16], "follow": "bust"})
    with pytest.raises(ReplayError, match="orientation.inset is"):
        busted.intent(root)


def test_the_picture_is_the_centre_and_the_bust_is_flush_with_the_bottom() -> None:
    """The excerpt's geometry: a 9:16 centre crop, the window scaled to the panel's share."""
    shape = busted.placement(PICTURE, WIDE, INSET)
    assert shape.crop == (656, 0, 608, 1080)
    assert shape.placed == (204, 1317, 670, 670)
    placed_x, placed_y, placed_w, placed_h = shape.placed
    assert placed_x * 2 + placed_w == 1078  # centred to the even pixel
    # The panel reaches the edge she is cut by, and the window's last rows — the page's own
    # border — hang past it instead of being drawn across the frame.
    assert placed_y + placed_h == 1920 + round(placed_h * busted.OVERHANG)


def test_a_window_the_panel_cannot_hold_whole_is_bounded_by_its_height() -> None:
    """A window taller than the panel's share of the canvas is scaled by its height."""
    shape = busted.placement(PICTURE, WIDE, (1434, 0, 486, 1080))
    assert shape.placed[3] == round(busted.PANEL_HEIGHT_SHARE * 1920 / 2) * 2
    assert shape.placed[2] < shape.placed[3]


def test_her_silhouette_frames_the_panel_not_the_window() -> None:
    """A window carries margin around her: the box inside it is what makes her fill the canvas."""
    loose = busted.placement(PICTURE, WIDE, (1400, 540, 520, 520))
    tight = busted.placement(PICTURE, WIDE, (1400, 540, 520, 520), box=(90, 20, 340, 480))
    assert tight.inset == (1490, 560, 340, 480)
    assert tight.placed[2] < tight.placed[3] or tight.placed[2] > loose.placed[2]
    # She is framed, so the panel follows her own proportions rather than the window's square.
    assert tight.placed[2] != tight.placed[3]


def test_a_box_outside_its_window_is_refused() -> None:
    for outside in ((0, 0, 0, 480), (500, 0, 40, 40), (-4, 0, 40, 40)):
        with pytest.raises(ReplayError):
            busted.placement(PICTURE, WIDE, (1400, 540, 520, 520), box=outside)


def test_a_window_outside_the_frame_is_refused() -> None:
    for outside in ((1700, 540, 520, 520), (-2, 540, 520, 520), (1400, 540, 0, 520)):
        with pytest.raises(ReplayError):
            busted.placement(PICTURE, WIDE, outside)


def test_a_picture_outside_the_frame_is_refused() -> None:
    for outside in ((1700, 0, 520, 1080), (0, 0, 0, 1080), (0, 1000, 1920, 200)):
        with pytest.raises(ReplayError):
            busted.placement(outside, WIDE, INSET)


def test_the_crop_is_the_largest_9_by_16_inside_the_picture() -> None:
    """A decorated page's game is shorter than the frame: the crop follows the game."""
    assert busted.inside((24, 80, 1472, 832), (9, 16)) == (526, 80, 468, 832)
    # A picture narrower than 9:16 is bounded by its width instead.
    assert busted.inside((0, 0, 300, 1080), (9, 16)) == (0, 272, 300, 534)
    assert busted.inside((0, 0, 1920, 1080), (9, 16)) == (656, 0, 608, 1080)


def test_the_graph_cuts_the_window_out_and_overlays_it() -> None:
    graph = busted.graph(busted.placement(PICTURE, WIDE, INSET), "30/1")
    assert "crop=608:1080:656:0" in graph
    assert "crop=520:520:1400:540" in graph
    assert "scale=670:670" in graph
    assert "alphamerge" in graph
    assert "overlay=204:1317" in graph
    assert "fps=30/1" in graph


def test_the_matte_tool_is_the_natives_neighbour(tmp_path: Path) -> None:
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    with pytest.raises(ReplayError, match="is not beside"):
        busted.matte_tool(str(native))
    (native.parent / busted.MATTE).write_text("", encoding="utf-8")
    assert busted.matte_tool(str(native)) == str(native.parent / busted.MATTE)
    with pytest.raises(ReplayError, match="is not beside"):
        busted.picture_tool(str(native))
    (native.parent / busted.PICTURE).write_text("", encoding="utf-8")
    assert busted.picture_tool(str(native)) == str(native.parent / busted.PICTURE)


def test_the_masks_are_asked_for_once(tmp_path: Path) -> None:
    """A second call reuses the sequence instead of running the detector again."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    directory.mkdir()
    tool = fake_matte(tmp_path)
    masks = busted.masks_for(source, directory, INSET, matte=str(tool))
    made = sorted(masks.directory.glob("mask-*.png"))
    assert len(made) == busted.MATTE_RATE
    assert not (directory / "matte-request.json").exists()
    first = made[0].stat().st_mtime_ns
    assert busted.masks_for(source, directory, INSET, matte=str(tool)) == masks
    assert made[0].stat().st_mtime_ns == first


def test_a_bust_copy_keeps_every_source_frame(tmp_path: Path) -> None:
    """The composed picture is 1080x1920, frame for frame, and its record says what it is."""
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    copy = busted.prepared(
        source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    )  # fmt: skip
    assert size_of(copy) == "1080,1920,1:1"
    assert video_pts(copy, "ffprobe") == video_pts(source, "ffprobe")
    recorded = json.loads((directory / busted.RECORD).read_text(encoding="utf-8"))
    assert recorded["window"] == [0, 0, 240, 180]
    assert recorded["placed"] == [204, 1468, 670, 502]
    assert recorded["box"] == [0, 0, 240, 180]
    assert recorded["masks"] == busted.MATTE_RATE
    assert not (directory / busted.MASKS).exists()
    # A second call is the same file, not another render.
    assert busted.prepared(
        source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    ) == copy  # fmt: skip


def test_a_mask_run_that_stopped_early_is_not_reused(tmp_path: Path) -> None:
    """A prefix of the sequence would hold her still for the rest of the copy: remake it."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    directory.mkdir()
    tool = fake_matte(tmp_path)
    masks = busted.masks_for(source, directory, INSET, matte=str(tool))
    made = sorted(masks.directory.glob("mask-*.png"))
    assert len(made) == busted.MATTE_RATE
    # A run killed part-way leaves fewer masks than its receipt claims.
    made[-1].unlink()
    again = busted.masks_for(source, directory, INSET, matte=str(tool))
    assert again == masks
    assert len(sorted(masks.directory.glob("mask-*.png"))) == busted.MATTE_RATE


def test_a_copy_that_no_longer_matches_its_record_is_refused(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    copy = busted.prepared(
        source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    )  # fmt: skip
    copy.write_bytes(copy.read_bytes() + b"0")
    with pytest.raises(ReplayError, match="no longer matches"):
        busted.prepared(
            source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
            native=str(native),
        )  # fmt: skip


def test_a_changed_window_makes_another_copy(tmp_path: Path) -> None:
    """The recording's window is the intake's measurement: a new one is a new picture."""
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    busted.prepared(
        source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    )  # fmt: skip
    assert busted.relaid(
        (0, 0, 240, 180), source, directory, ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    ) == source  # fmt: skip
    other = busted.relaid(
        (20, 0, 200, 180), source, directory, ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    )  # fmt: skip
    assert other != source and other.parent.parent == directory
    assert json.loads((other.parent / busted.RECORD).read_text())["window"] == [20, 0, 200, 180]


def test_the_matte_reads_above_a_face_measured_window() -> None:
    """Hair, ears and a ribbon reach above the window, so the masks are read with headroom."""
    picture = (0, 0, 1920, 1080)
    assert busted.headroom(picture, (1400, 540, 520, 520)) == (1400, 410, 520, 650)


def test_the_headroom_stops_at_the_picture() -> None:
    """The picture's own top edge bounds the reading window: there is nothing above it to read."""
    picture = (0, 40, 1920, 1000)
    assert busted.headroom(picture, (1400, 50, 520, 520)) == (1400, 40, 520, 530)


def test_a_silhouette_that_fills_the_reading_window_is_cut() -> None:
    """The flag says the panel would draw a silhouette cut by the window's top edge."""
    directory = Path("/nonexistent")
    assert busted.Masks(directory, (0, 0, 520, 520)).cut
    assert not busted.Masks(directory, (0, 8, 520, 512)).cut


class FakeRun:
    """A stand-in for one run of the matte tool: it writes what the request asks for."""

    def __init__(self, request: Path, masks: int | None = None, code: int = 0) -> None:
        self.request = request
        self.masks = masks
        self.code = code
        self.returncode = code

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        if self.masks == 0 and self.code != 0:
            return "", "died"
        found = json.loads(self.request.read_text(encoding="utf-8"))
        start, count = found["start"], found["count"]
        directory = Path(found["directory"])
        directory.mkdir(parents=True, exist_ok=True)
        written = count if self.masks is None else min(count, self.masks)
        for index in range(start, start + written):
            (directory / f"mask-{index:05d}.png").write_bytes(b"")
        (directory / found["bounds"]).write_text(
            json.dumps(
                {"width": found["crop"]["width"], "height": found["crop"]["height"],
                 "bounds": [0, 0, found["crop"]["width"], found["crop"]["height"]]}
            ),
            encoding="utf-8",
        )  # fmt: skip
        return json.dumps({"bounds": [0, 0, 1, 1]}), "" if self.code == 0 else "died"

    def kill(self) -> None:
        self.returncode = -9


def test_a_matte_run_the_service_stopped_is_restarted_and_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped run keeps its masks; the restart asks only for the ones still missing."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    started: list[int] = []
    restarts: list[int] = []

    def run(matte: str, request: Path) -> FakeRun:
        found = json.loads(request.read_text(encoding="utf-8"))
        started.append(found["start"])
        first = len(started) == 1
        return FakeRun(request, masks=2 if first else None, code=1 if first else 0)

    monkeypatch.setattr(busted, "start_run", run)
    monkeypatch.setattr(busted, "spans_of", lambda total: [(0, total)])
    monkeypatch.setattr(busted, "restart_service", lambda: restarts.append(1))
    found = busted.masks_for(source, directory, INSET, matte="matte")
    assert started == [0, 2]
    assert restarts == [1]
    assert found.bounds == (0, 0, 520, 520)


def test_a_matte_that_never_finishes_is_reported_with_its_masks_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    restarts: list[int] = []

    monkeypatch.setattr(busted, "start_run", lambda matte, request: FakeRun(request, masks=0))
    monkeypatch.setattr(busted, "spans_of", lambda total: [(0, total)])
    monkeypatch.setattr(busted, "restart_service", lambda: restarts.append(1))
    with pytest.raises(ReplayError, match="stopped after 0 masks of"):
        busted.masks_for(source, directory, INSET, matte="matte")
    assert len(restarts) == busted.RESTARTS


def test_a_run_that_says_nothing_but_writes_every_mask_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the run prints is not what proves it: the masks on disk are."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    monkeypatch.setattr(busted, "start_run", lambda matte, request: FakeRun(request))
    monkeypatch.setattr(busted, "spans_of", lambda total: [(0, total)])
    found = busted.masks_for(source, directory, INSET, matte="matte")
    assert found.bounds == (0, 0, 520, 520)
    assert len(list(found.directory.glob("mask-*.png"))) == busted.MATTE_RATE


def test_the_sequence_is_split_into_the_machines_cores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One run reads about four masks a second whatever the others do: the stretches run at once."""
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    spans = busted.spans_of(1_000)
    assert len(spans) == 8
    assert spans[0] == (0, 125) and spans[-1][0] + spans[-1][1] == 1_000
    # A short sequence is not split further than it has masks.
    assert busted.spans_of(3) == [(0, 1), (1, 1), (2, 1)]
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    assert busted.spans_of(1_000) == [(0, 1_000)]


def test_a_stopped_run_resumes_from_the_masks_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The masks an interrupted run left are kept, and only the rest are inferred again."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    masks = directory / busted.MASKS
    masks.mkdir(parents=True)
    for index in range(2):
        (masks / f"mask-{index:05d}.png").write_bytes(b"")
    (masks / busted.MASKS_BOUNDS).write_text(
        json.dumps({"width": 520, "height": 520, "count": 2, "bounds": [4, 5, 300, 400]}),
        encoding="utf-8",
    )
    asked: list[tuple[int, int]] = []

    def run(matte: str, request: Path) -> FakeRun:
        found = json.loads(request.read_text(encoding="utf-8"))
        asked.append((found["start"], found["count"]))
        return FakeRun(request)

    monkeypatch.setattr(busted, "start_run", run)
    monkeypatch.setattr(busted, "spans_of", lambda total: [(0, total)])
    found = busted.masks_for(source, directory, INSET, matte="matte")
    assert asked == [(2, busted.MATTE_RATE - 2)]
    assert len(list(found.directory.glob("mask-*.png"))) == busted.MATTE_RATE


def test_masks_without_their_union_are_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the union the box is unknown, so the sequence is read from the start."""
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    masks = directory / busted.MASKS
    masks.mkdir(parents=True)
    (masks / "mask-00000.png").write_bytes(b"")
    asked: list[int] = []

    def run(matte: str, request: Path) -> FakeRun:
        found = json.loads(request.read_text(encoding="utf-8"))
        asked.append(found["start"])
        return FakeRun(request)

    monkeypatch.setattr(busted, "start_run", run)
    monkeypatch.setattr(busted, "spans_of", lambda total: [(0, total)])
    busted.masks_for(source, directory, INSET, matte="matte")
    assert asked == [0]


def bust_copy(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A source, the bust copy made from it, and the native tools that made it."""
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    busted.prepared(
        source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
        native=str(native),
    )  # fmt: skip
    return source, directory, native


def test_a_record_that_does_not_say_how_many_masks_were_written_is_refused(
    tmp_path: Path,
) -> None:
    source, directory, native = bust_copy(tmp_path)
    receipt = directory / busted.RECORD
    recorded = json.loads(receipt.read_text(encoding="utf-8"))
    del recorded["seconds"]
    recorded["masks"] = 0
    receipt.write_text(json.dumps(recorded), encoding="utf-8")
    with pytest.raises(ReplayError, match="no longer matches"):
        busted.prepared(
            source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
            native=str(native),
        )  # fmt: skip


def test_a_copy_that_moved_a_source_frame_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    real = video_pts

    def drifted(path: Path, ffprobe: str) -> list[int]:
        if Path(path).parent == directory:
            return []
        return real(path, ffprobe)

    monkeypatch.setattr(busted, "video_pts", drifted)
    with pytest.raises(ReplayError, match="moved a source frame"):
        busted.prepared(
            source, directory, (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
            native=str(native),
        )  # fmt: skip


def test_a_copy_that_draws_the_pages_line_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    monkeypatch.setattr(busted, "bottom_line", lambda *args, **kwargs: 3)
    with pytest.raises(ReplayError, match="3-row line"):
        busted.prepared(
            source, tmp_path / "bust", (0, 0, 240, 180), ffmpeg="ffmpeg", ffprobe="ffprobe",
            native=str(native),
        )  # fmt: skip


def test_the_layers_are_the_picture_her_cut_out_and_the_mask_that_cuts_her_out(
    tmp_path: Path,
) -> None:
    """A viewer lays the two over each other; the copy the pipeline reads is the same three."""
    source, directory, _ = bust_copy(tmp_path)
    layers = directory / busted.LAYERS
    recorded = json.loads((layers / busted.LAYERS_RECORD).read_text(encoding="utf-8"))
    assert recorded["canvas"] == [1080, 1920]
    assert recorded["audio"] == busted.LAYER_BACKGROUND
    roles = {layer["role"]: layer for layer in recorded["layers"]}
    assert set(roles) == {"background", "character"}
    assert roles["character"]["alpha"] == busted.LAYER_ALPHA
    for name in (busted.LAYER_BACKGROUND, busted.LAYER_CHARACTER, busted.LAYER_ALPHA):
        assert (layers / name).is_file()
    # The character's own file is the panel alone, placed on the canvas by its offset.
    x, y, width, height = roles["character"]["offset"] + roles["character"]["size"]
    assert roles["character"]["size"][0] < recorded["canvas"][0]
    assert x + width <= recorded["canvas"][0]
    # The panel hangs past the bottom edge by the overhang the copy takes off her page.
    assert recorded["canvas"][1] <= y + height < recorded["canvas"][1] * 1.1


def band(low: float, high: float, width: int = 4) -> list[busted.Colour]:
    """A row whose pixels run between two brightnesses: the game's picture is not flat."""
    return [(low, low, low), (high, high, high)] * (width // 2)


def flat(value: float, width: int = 4) -> list[busted.Colour]:
    """A row of one colour: the page is flat."""
    return [(value, value, value)] * width


def test_each_row_is_averaged_and_measured_across_its_width() -> None:
    row = [(0.0, 0.0, 0.0), (100.0, 60.0, 20.0)]
    assert busted.row_means([row]) == [(50.0, 30.0, 10.0)]
    assert busted.row_spread([row]) == [60.0]


def test_the_pages_own_rows_say_where_the_picture_stops() -> None:
    """The last rows of the measured rectangle are the page the game is drawn on."""
    rows = [band(0.0, 100.0) for _ in range(4)] + [flat(200.0) for _ in range(2)]
    assert busted.page_rows(rows + [flat(200.0) for _ in range(2)], 6) == 2


def test_a_picture_that_reaches_its_own_bottom_edge_keeps_every_row() -> None:
    """The last row is the game's, not the page's: nothing is taken off the picture."""
    rows = [band(0.0, 100.0) for _ in range(6)]
    assert busted.page_rows(rows + [flat(200.0) for _ in range(2)], 6) == 0


def test_rows_are_only_measured_with_the_pages_rows_below_the_picture() -> None:
    """Without rows below it, or with too short a picture, there is nothing to measure."""
    rows = [band(0.0, 100.0) for _ in range(6)]
    assert busted.page_rows(rows, 6) == 0
    assert busted.page_rows(rows + [flat(200.0) for _ in range(2)], 3) == 0


def test_a_page_the_same_colour_as_the_picture_marks_no_boundary() -> None:
    assert busted.page_rows([flat(50.0) for _ in range(8)], 6) == 0


def test_a_bright_row_as_varied_as_the_picture_is_not_the_page() -> None:
    """Closer to the page's colour is not enough: the page is flatter than the picture too."""
    rows = [band(0.0, 100.0) for _ in range(5)] + [band(150.0, 250.0)]
    assert busted.page_rows(rows + [flat(200.0) for _ in range(2)], 6) == 0


def test_the_pictures_last_rows_are_taken_off_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Raw:
        stdout = bytes(busted.ROW_SAMPLES * 3 * 32)

    def run(*args: object, **kwargs: object) -> Raw:
        return Raw()

    monkeypatch.setattr(subprocess, "run", run)
    source = tmp_path / "movie.mp4"
    picture = (0, 0, 240, 140)
    assert busted.picture_bottom(source, picture, ffmpeg="ffmpeg", frame_height=180) == 140


def test_a_picture_with_no_rows_below_it_is_left_whole(tmp_path: Path) -> None:
    source = tmp_path / "movie.mp4"
    picture = (0, 0, 240, 180)
    assert busted.picture_bottom(source, picture, ffmpeg="ffmpeg", frame_height=180) == 180


def test_a_band_too_narrow_to_measure_is_no_line(tmp_path: Path) -> None:
    """The strip beside her has to be wide enough to compare with the frame above it."""
    output = tmp_path / "copy.mp4"
    panel = (0, 0, 1076, 100)
    assert busted.bottom_line(output, ffmpeg="ffmpeg", panel=panel) == 0


def test_a_picture_too_small_for_the_canvas_is_refused() -> None:
    with pytest.raises(ReplayError, match="too small"):
        busted.inside((0, 0, 1, 1), (9, 16))


def probe(root: Path, name: str, body: str) -> Path:
    """A stand-in for ffprobe that answers with ``body``."""
    tool = root / name
    tool.write_text(f"#!{sys.executable}\nprint({body!r})\n", encoding="utf-8")
    tool.chmod(0o700)
    return tool


def test_a_source_that_reports_no_size_or_duration_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"")
    with pytest.raises(ReplayError, match="no frame size"):
        busted.frame_size(source, str(probe(tmp_path, "no-size", "{}")))
    with pytest.raises(ReplayError, match="no duration"):
        busted.seconds_of(source, str(probe(tmp_path, "no-duration", '{"format": {}}')))


def test_a_picture_measurement_without_a_rectangle_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"")
    tool = probe(tmp_path, "no-rect", "{}")
    with pytest.raises(ReplayError, match="no rectangle"):
        busted.picture_for(source, tmp_path, tool=str(tool))


def test_a_union_that_names_no_box_is_refused(tmp_path: Path) -> None:
    masks = tmp_path / "masks"
    masks.mkdir()
    with pytest.raises(ReplayError, match="did not report"):
        busted.merge_bounds(masks, [(0, 1)])
    (masks / busted.MASKS_BOUNDS).write_text(json.dumps({"bounds": "no"}), encoding="utf-8")
    with pytest.raises(ReplayError, match="did not report"):
        busted.bounds_of(masks)


def test_the_stretches_are_merged_into_one_union(tmp_path: Path) -> None:
    """Two runs report a box each; the panel is framed by both, and each file is spent."""
    masks = tmp_path / "masks"
    masks.mkdir()
    for start, box in ((0, [10, 20, 30, 40]), (50, [5, 15, 60, 50])):
        (masks / f"masks-bounds-{start:05d}.json").write_text(
            json.dumps({"width": 100, "height": 200, "bounds": box}), encoding="utf-8"
        )
    busted.merge_bounds(masks, [(0, 50), (50, 50)])
    found = json.loads((masks / busted.MASKS_BOUNDS).read_text(encoding="utf-8"))
    assert found["bounds"] == [5, 15, 60, 50]
    assert not list(masks.glob("masks-bounds-*.json"))


def test_a_source_too_short_for_a_silhouette_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = source_movie(tmp_path)
    monkeypatch.setattr(busted, "seconds_of", lambda path, ffprobe: 0.0)
    with pytest.raises(ReplayError, match="too short"):
        busted.masks_for(source, tmp_path / "bust", INSET, matte="matte")


def test_a_stretch_already_read_is_not_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One stretch with every mask is skipped; a run that hangs is killed and reported."""
    source = source_movie(tmp_path)
    masks = tmp_path / "masks"
    masks.mkdir()
    (masks / "mask-00000.png").write_bytes(b"")

    class Hanging:
        returncode = -9

        def __init__(self) -> None:
            self.hung = False

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            if not self.hung:
                self.hung = True
                raise subprocess.TimeoutExpired("matte", 1.0)
            return "", ""

        def kill(self) -> None:
            pass

    monkeypatch.setattr(busted, "start_run", lambda *args: Hanging())
    failed = busted.read_spans("matte", source, masks, INSET, [(0, 1), (1, 2)], tmp_path)
    assert failed == [(1, 2)]


def test_the_shared_model_service_is_restarted(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        asked.append(command)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    busted.restart_service()
    assert asked == [["sudo", "-n", "/usr/bin/killall", "-9", "modelmanagerd"]]


def test_the_copy_needs_a_directory_of_its_own(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    with pytest.raises(ReplayError, match="apart from its source"):
        busted.prepared(
            source, tmp_path, INSET, ffmpeg="ffmpeg", ffprobe="ffprobe", native="native",
        )  # fmt: skip


def test_a_record_without_its_picture_is_refused(tmp_path: Path) -> None:
    source = source_movie(tmp_path)
    directory = tmp_path / "bust"
    directory.mkdir()
    (directory / busted.RECORD).write_text(json.dumps({"window": list(INSET)}), encoding="utf-8")
    with pytest.raises(ReplayError, match="no longer matches"):
        busted.prepared(
            source, directory, INSET, ffmpeg="ffmpeg", ffprobe="ffprobe", native="native",
        )  # fmt: skip


def test_the_copy_carries_the_sources_colour_and_its_own_audio_codec() -> None:
    shape = busted.placement(PICTURE, WIDE, INSET)
    stream: dict[str, object] = {
        "r_frame_rate": "30/1",
        "time_base": "1/30",
        "color_range": "tv",
        "color_space": "bt709",
    }
    command = busted.render_command(
        Path("in.mp4"), Path("out.mp4"), shape, stream, {"codec_name": "aac"},
        ffmpeg="ffmpeg", masks=Path("masks"),
    )  # fmt: skip
    assert "-color_range" in command and "tv" in command
    assert command[command.index("-c:a") + 1] == "copy"
    other = busted.render_command(
        Path("in.mp4"), Path("out.mp4"), shape, stream, {"codec_name": "opus"},
        ffmpeg="ffmpeg", masks=Path("masks"),
    )  # fmt: skip
    assert other[other.index("-c:a") + 1] == "alac"


def test_a_fitted_picture_keeps_the_whole_screen_between_two_bars() -> None:
    """``picture: "screen"`` keeps the measured game whole instead of cropping it to 9:16."""
    shape = busted.placement(PICTURE, WIDE, INSET, screen=True)
    assert shape.crop == PICTURE
    # A 1600x832 screen at the canvas width: 1080 wide, 562 high, centred with equal bars.
    assert shape.picture[2] == 1080
    assert shape.picture[3] % 2 == 0
    assert shape.picture[1] == (1920 - shape.picture[3]) // 2
    assert shape.bars == (shape.picture[1], 1920 - shape.picture[1] - shape.picture[3])
    assert shape.bars[0] == shape.bars[1]
    assert shape.bars[0] > 0


def test_a_fitted_picture_leaves_the_character_framed_by_the_canvas() -> None:
    """She keeps the crop layout's size whatever shape the screen is."""
    fitted = busted.placement(PICTURE, WIDE, INSET, screen=True)
    cropped = busted.placement(PICTURE, WIDE, INSET)
    assert fitted.placed[2] == cropped.placed[2]
    assert fitted.placed[3] == cropped.placed[3]
    assert fitted.placed[1] == cropped.placed[1]


def test_a_fitted_picture_fills_the_canvas_with_a_blurred_copy() -> None:
    shape = busted.placement(PICTURE, WIDE, INSET, screen=True)
    graph = busted.graph(shape, "30/1")
    placed_x, _, placed_w, placed_h = shape.picture
    assert f"crop={PICTURE[2]}:{PICTURE[3]}:{PICTURE[0]}:{PICTURE[1]}" in graph
    assert f"scale={placed_w}:{placed_h}" in graph
    # the room above and below is the picture itself, blurred, never a flat bar
    assert f"gblur=sigma={busted.BLUR_SIGMA}" in graph
    assert f"overlay={placed_x}:" in graph
    assert "pad=" not in graph


def test_a_fitted_copy_records_the_blurred_fill_it_was_made_with() -> None:
    """A copy made before the fill was blurred is not the copy this code makes now."""
    assert busted.FILL == "blur"
    assert "fill" in busted.IDENTITY


def test_the_masks_stop_at_the_sources_last_frame(tmp_path: Path) -> None:
    """Masks that outlast the source add frames to the copy that the source never had."""
    import shutil

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    assert ffmpeg is not None
    assert ffprobe is not None
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=480x270:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],  # fmt: skip
        check=True,
        capture_output=True,
        timeout=120,
    )
    masks = tmp_path / "masks"
    masks.mkdir()
    one = masks / "mask-00000.png"
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=480x480:d=1",
         "-vf", "drawbox=x=120:y=120:w=240:h=240:c=white:t=fill", "-frames:v", "1", str(one)],
        check=True, capture_output=True, timeout=120,
    )  # fmt: skip
    # Twelve masks at MATTE_RATE cover 2.4 s: their last one runs past the source's last frame.
    for index in range(1, 12):
        (masks / f"mask-{index:05d}.png").write_bytes(one.read_bytes())
    shape = busted.placement(
        (0, 0, 480, 270), (480, 270), (300, 60, 160, 200), box=(0, 0, 160, 200)
    )
    stream: dict[str, object] = {"time_base": "1/15360", "r_frame_rate": "30/1"}
    pts = video_pts(source, ffprobe)
    copy = tmp_path / "copy.mp4"
    command = busted.render_command(
        source, copy, shape, stream, {"codec_name": "aac"}, ffmpeg=ffmpeg, masks=masks,
        frames=len(pts),
    )  # fmt: skip
    command[command.index("-enc_time_base") + 1] = "1/15360"
    subprocess.run(command, check=True, capture_output=True, timeout=300)
    assert len(video_pts(copy, ffprobe)) == len(pts)
    assert video_pts(copy, ffprobe) == pts


def test_a_cropped_picture_is_still_stretched_to_the_canvas() -> None:
    graph = busted.graph(busted.placement(PICTURE, WIDE, INSET), "30/1")
    assert "pad=" not in graph
    assert "scale=1080:1920" in graph


def test_the_fitted_intent_is_read_from_the_orientation(tmp_path: Path) -> None:
    root = configured(
        tmp_path / "recording",
        {"aspect": [9, 16], "follow": "bust", "inset": list(INSET), "picture": "screen"},
    )
    assert busted.fits(root) is True
    assert busted.intent(root) == INSET
    assert (
        busted.fits(
            configured(
                tmp_path / "plain", {"aspect": [9, 16], "follow": "bust", "inset": list(INSET)}
            )
        )
        is False
    )
    assert busted.fits(tmp_path / "unconfigured") is False


def test_a_denser_matte_is_reused_and_cut_at_its_own_rate(tmp_path: Path) -> None:
    """A matte read on another host is denser than the model service's five a second.

    The copy has to be cut at the rate the masks were read at, or ffmpeg would play 87,000 masks
    as if they were 29,000 and her silhouette would run ahead of the picture.
    """
    directory = tmp_path / "copy"
    masks = directory / busted.MASKS
    masks.mkdir(parents=True)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"not really a movie")
    for index in range(30):
        (masks / f"mask-{index:05d}.png").write_bytes(b"x")
    (directory / busted.MASKS_RECORD).write_text(
        json.dumps(
            {
                "window": [0, 0, 490, 490],
                "rate": 15,
                "sourceSize": source.stat().st_size,
                "seconds": 2.0,
                "count": 30,
                "bounds": [1, 2, 3, 4],
            }
        ),
        encoding="utf-8",
    )
    found = busted.masks_for(source, directory, (0, 0, 490, 490), matte="true", ffprobe="ffprobe")
    assert found.rate == 15
    assert found.bounds == (1, 2, 3, 4)
    command = busted.layers_command(
        source,
        tmp_path / "layers",
        busted.Placement(
            crop=(0, 0, 1080, 1920),
            inset=(0, 0, 490, 490),
            window=(0, 0, 490, 490),
            placed=(204, 1168, 670, 836),
        ),
        {"r_frame_rate": "30/1", "time_base": "1/30"},
        {},
        ffmpeg="ffmpeg",
        masks=found.directory,
        copy=None,
        rate=found.rate,
    )
    at = command.index(str(found.directory / "mask-%05d.png"))
    assert command[at - 5 : at - 3] == ["-framerate", "15"]


def test_a_mat_that_missed_the_window_is_remade_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matte read at fifteen a second must not be replayed as the five-a-second one.

    The window it covered is measured by the copy, so a set made for another window is not this
    sequence: it is thrown away and read again rather than cut at the wrong rate.
    """
    directory = tmp_path / "copy"
    masks = directory / busted.MASKS
    masks.mkdir(parents=True)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"not really a movie")
    for index in range(30):
        (masks / f"mask-{index:05d}.png").write_bytes(b"x")
    (masks / busted.MASKS_BOUNDS).write_text(
        json.dumps({"width": 490, "height": 612, "bounds": [0, 0, 490, 612]}), encoding="utf-8"
    )
    (directory / busted.MASKS_RECORD).write_text(
        json.dumps(
            {
                "window": [1406, 568, 490, 490],
                "rate": 15,
                "sourceSize": source.stat().st_size,
                "seconds": 2.0,
                "count": 30,
                "bounds": [0, 0, 490, 612],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(busted, "seconds_of", lambda *_a, **_k: 2.0)
    seen: list[Path] = []

    def watched(_matte: str, _source: Path, where: Path, *_rest: object, **_keys: object) -> None:
        seen.append(where)
        assert not list(where.glob("mask-*.png")), "the stale masks were kept"

    monkeypatch.setattr(busted, "read_spans", watched)
    with pytest.raises(ReplayError):
        busted.masks_for(source, directory, (1406, 446, 490, 612), matte="true")
    assert seen == [masks]
    assert not list(masks.glob("mask-*.png"))
