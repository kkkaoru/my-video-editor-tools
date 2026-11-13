"""A face-columns clip shows both characters side by side, each window keeping her face clear."""

import json
import subprocess
from pathlib import Path

import pytest

from replay import face_columns_clip as clip
from replay.core import ReplayError

STYLE: dict[str, object] = json.loads(
    Path(__file__)
    .with_name("fixtures")
    .joinpath("caption-plan-v2.json")
    .read_text(encoding="utf-8")
)["style"]
DELIVERY_NAME = "2026-11-12_21-59-42_JST_rec-review.mp4"


def titles() -> list[dict[str, object]]:
    return [
        {"text": "まえ", "startFrame": 90, "endFrame": 100, "x": -262.0, "y": 823.0,
         "graphemeFrames": [90, 95], "speaker": "left", "alignment": "left"},
        {"text": "しないとねそう\nやっぱ", "startFrame": 100, "endFrame": 140, "x": -262.0,
         "y": 823.0, "graphemeFrames": [100, 102, 104, 106, 108, 120, 122, 124, 126, 128, 130],
         "speaker": "left", "alignment": "left"},
        {"text": "ことを", "startFrame": 140, "endFrame": 190, "x": -262.0, "y": 399.0,
         "graphemeFrames": [140, 150, 160], "speaker": "right", "alignment": "left",
         "style": {**STYLE, "keyline": 2.5}},
        {"text": "あと", "startFrame": 200, "endFrame": 260, "x": -262.0, "y": 399.0,
         "graphemeFrames": [200, 210], "speaker": "right"},
    ]  # fmt: skip


def plan() -> dict[str, object]:
    return {
        "version": 2, "clock": "delivery", "movie": DELIVERY_NAME, "burned": False,
        "width": 1080, "height": 1920, "rate": 30, "frames": 400, "style": STYLE,
        "nameplate": None, "safeLeft": 81, "safeRight": 81,
        "speakers": [
            {"id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
             "laneX": -262.0, "icon": "rec.speaker-left.png", "iconSha256": "0" * 64,
             "iconBox": [81, 50, 160, 224]},
            {"id": "right", "name": "みぎ", "colorTop": "#B6EAFF", "colorBottom": "#6CD4FF",
             "laneX": -262.0},
        ],
        "titles": titles(),
    }  # fmt: skip


def config_data(tmp_path: Path) -> dict[str, object]:
    return {
        "version": 1, "delivery": str(tmp_path / "rec" / "delivery" / DELIVERY_NAME),
        "source": str(tmp_path / "source.mp4"), "sound": str(tmp_path / "delivered.wav"),
        "range": [100, 250], "sourceOffset": 58.1, "sideSplit": 1300, "captionTop": 1600,
        "splits": [{"frame": 120, "at": "そう", "speaker": "right"}],
        "root": str(tmp_path / "deliveries"), "folder": "rec-clip-columns",
    }  # fmt: skip


def written(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "face-columns.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def config(tmp_path: Path) -> clip.Config:
    return clip.load(written(tmp_path, config_data(tmp_path)))


def test_a_config_names_its_clip_faces_and_frames(tmp_path: Path) -> None:
    loaded = config(tmp_path)
    assert loaded.frames == 150
    assert loaded.splits == (clip.Split(120, "そう", "right"),)
    assert loaded.faces == tmp_path / "face-columns.faces.json"
    assert loaded.movie == (
        tmp_path / "deliveries/rec-clip-columns/delivery"
        / "2026-11-12_21-59-42_JST_rec-clip-columns-review.mp4"
    )  # fmt: skip


def test_a_bad_config_is_refused(tmp_path: Path) -> None:
    good = config_data(tmp_path)
    with pytest.raises(ReplayError, match="version 1 with"):
        clip.load(written(tmp_path, {**good, "extra": 1}))
    with pytest.raises(ReplayError, match="range is"):
        clip.load(written(tmp_path, {**good, "range": [1]}))
    with pytest.raises(ReplayError, match="runs forward"):
        clip.load(written(tmp_path, {**good, "range": [5, 5]}))
    with pytest.raises(ReplayError, match="whole number"):
        clip.load(written(tmp_path, {**good, "range": [1.5, 5]}))
    with pytest.raises(ReplayError, match="one ASCII folder"):
        clip.load(written(tmp_path, {**good, "folder": "a/b"}))
    with pytest.raises(ReplayError, match="absolute path"):
        clip.load(written(tmp_path, {**good, "source": "source.mp4"}))
    with pytest.raises(ReplayError, match="sourceOffset is a number"):
        clip.load(written(tmp_path, {**good, "sourceOffset": True}))
    with pytest.raises(ReplayError, match="delivery is text"):
        clip.load(written(tmp_path, {**good, "delivery": ""}))
    with pytest.raises(ReplayError, match="A split has exactly"):
        clip.load(written(tmp_path, {**good, "splits": [{"frame": 1}]}))
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(ReplayError, match="Unreadable config"):
        clip.load(tmp_path / "broken.json")


def test_the_clip_needs_a_stamped_delivery(tmp_path: Path) -> None:
    loaded = clip.load(written(tmp_path, {**config_data(tmp_path), "delivery": "/d/plain.mp4"}))
    with pytest.raises(ReplayError, match="_JST_"):
        _ = loaded.movie


def test_a_split_gives_the_rest_of_a_title_to_the_other_speaker() -> None:
    title = titles()[1]
    assert clip.split_title(title, clip.Split(120, "そう", "right"), {"fontSize": 85}) == [
        {"text": "しないとね", "startFrame": 100, "endFrame": 120, "x": -262.0, "y": 823.0,
         "graphemeFrames": [100, 102, 104, 106, 108], "speaker": "left", "alignment": "left"},
        {"text": "そうやっぱ", "startFrame": 120, "endFrame": 140, "x": -262.0, "y": 823.0,
         "graphemeFrames": [120, 122, 126, 128, 130], "speaker": "right", "alignment": "left",
         "style": {"fontSize": 85}},
    ]  # fmt: skip
    with pytest.raises(ReplayError, match="does not follow other text"):
        clip.split_title(title, clip.Split(120, "しない", "right"), None)
    with pytest.raises(ReplayError, match="does not follow other text"):
        clip.split_title(title, clip.Split(120, "ない！", "right"), None)


def test_the_range_takes_titles_starting_in_it_split_and_restyled(tmp_path: Path) -> None:
    chosen = clip.chosen_titles(plan(), config(tmp_path))
    assert [(t["text"], t["speaker"], t["startFrame"], t["endFrame"]) for t in chosen] == [
        ("しないとね", "left", 100, 120),
        ("そうやっぱ", "right", 120, 140),
        ("ことを", "right", 140, 190),
        ("あと", "right", 200, 260),
    ]
    assert chosen[1]["style"] == {**STYLE, "keyline": 2.5}
    unheld = clip.load(written(tmp_path, {**config_data(tmp_path), "splits": [
        {"frame": 150, "at": "を", "speaker": "left"}, {"frame": 205, "at": "x", "speaker": "left"}
    ]}))  # fmt: skip
    with pytest.raises(ReplayError, match="does not follow other text"):
        clip.chosen_titles(plan(), unheld)
    missing = clip.load(written(tmp_path, {**config_data(tmp_path), "splits": [
        {"frame": 99, "at": "そう", "speaker": "right"}]}))  # fmt: skip
    with pytest.raises(ReplayError, match="holds the split at frame 99"):
        clip.chosen_titles(plan(), missing)


def test_a_split_speaker_without_titles_takes_the_plans_style(tmp_path: Path) -> None:
    other = clip.load(written(tmp_path, {**config_data(tmp_path), "splits": [
        {"frame": 120, "at": "そう", "speaker": "middle"}]}))  # fmt: skip
    assert "style" not in clip.chosen_titles(plan(), other)[1]


def test_the_clip_plan_centres_titles_on_its_clock_without_icons(tmp_path: Path) -> None:
    made = clip.clip_plan(plan(), config(tmp_path))
    assert made["movie"] == "2026-11-12_21-59-42_JST_rec-clip-columns-review.mp4"
    assert made["frames"] == 150
    assert made["speakers"] == [
        {"id": "left", "name": "ひだり", "colorTop": "#E2C6FF", "colorBottom": "#C48CFF",
         "laneX": 0.0},
        {"id": "right", "name": "みぎ", "colorTop": "#B6EAFF", "colorBottom": "#6CD4FF",
         "laneX": 0.0},
    ]  # fmt: skip
    placed = made["titles"]
    assert isinstance(placed, list)
    assert placed[-1] == {
        "text": "あと", "startFrame": 100, "endFrame": 150, "x": 0.0, "y": -710.4,
        "graphemeFrames": [100, 110], "speaker": "right",
    }  # fmt: skip
    with pytest.raises(ReplayError, match="has speakers"):
        clip.clip_plan({**plan(), "speakers": None}, config(tmp_path))


def test_each_side_takes_its_own_large_face() -> None:
    samples: list[object] = [
        {"t": 0.0, "faces": [[1500, 400, 200, 200], [900, 500, 210, 210], [100, 100, 60, 60]]},
        {"t": 0.1, "faces": [[900, 500, 210, 210]]},
    ]  # fmt: skip
    assert clip.side_boxes(samples, "left", 1300) == [(900.0, 500.0, 210.0, 210.0)] * 2
    assert clip.side_boxes(samples, "right", 1300) == [(1500.0, 400.0, 200.0, 200.0), None]
    with pytest.raises(ReplayError, match="holds a face list"):
        clip.side_boxes([{"t": 0.0}], "left", 1300)


def test_a_window_keeps_the_face_in_its_clear_part_through_gaps() -> None:
    boxes: list[clip.Box | None] = [
        (1500.0, 400.0, 200.0, 200.0), None, None, (1530.0, 400.0, 200.0, 200.0)
    ]  # fmt: skip
    assert clip.window_path(boxes, "right", 1920.0) == [1430, 1430, 1430, 1430]
    assert clip.window_path([(10.0, 0.0, 100.0, 100.0)], "left", 1920.0) == [0]
    assert clip.window_path([(1800.0, 0.0, 200.0, 200.0)], "right", 1920.0) == [1594]
    with pytest.raises(ReplayError, match="No left face"):
        clip.window_path([None], "left", 1920.0)


def test_the_sr_job_names_the_source_frames_and_each_window(tmp_path: Path) -> None:
    paths = {"left": [700, 701], "right": [1400, 1402]}
    assert clip.sr_job(config(tmp_path), paths, 1920, Path("/repo")) == {
        "source": str(tmp_path / "source.mp4"), "start": 61.433, "frames": 150,
        "sourceSize": [1920, 1080], "column": 326, "panel": [580, 1920], "canvasWidth": 1080,
        "model": "/repo/edits/models/realesr-animevideov3/realesr-animevideov3.pth",
        "windows": {"left": [700, 701], "right": [1400, 1402]},
    }  # fmt: skip


def test_the_transcript_has_one_cue_per_title() -> None:
    assert clip.srt([
        {"text": "しないと\nね", "startFrame": 0, "endFrame": 45, "speaker": "left"},
        {"text": "そう", "startFrame": 45, "endFrame": 108030, "speaker": "right"},
    ]) == (
        "1\n00:00:00,000 --> 00:00:01,500\n[left] しないとね\n\n"
        "2\n00:00:01,500 --> 01:00:01,000\n[right] そう\n\n"
    )  # fmt: skip


def test_the_render_command_takes_canvas_frames_and_seeks_the_sound(tmp_path: Path) -> None:
    command = clip.render_command(config(tmp_path), Path("/o.mp4"))
    assert command[:16] == [
        "ffmpeg", "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1080x1920",
        "-r", "30", "-i", "pipe:0", "-ss", "3.333",
    ]  # fmt: skip
    assert command[command.index("-filter_complex") + 1] == (
        "[0:v]setsar=1,format=yuv420p[v];[1:a]afade=t=in:d=0.03,afade=t=out:st=4.970:d=0.03[s]"
    )
    assert command[command.index("-preset") + 1] == "medium"
    assert command[-1] == "/o.mp4"


class Upscaler:
    def __init__(self, returncode: int) -> None:
        self.stdout = "FRAMES"
        self.returncode = returncode

    def __enter__(self) -> "Upscaler":
        return self

    def __exit__(self, *_: object) -> None:
        return None


def test_encode_pipes_the_upscaler_into_the_encoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    upscalers: list[tuple[list[str], dict[str, str]]] = []
    encoders: list[tuple[str, str, bool]] = []
    codes = {"upscaler": 0, "encoder": 0}

    def popen(command: list[str], *, stdout: int, env: dict[str, str], stdin: int) -> Upscaler:
        upscalers.append((command, env))
        return Upscaler(codes["upscaler"])

    def run(command: list[str], *, stdin: str, check: bool) -> subprocess.CompletedProcess[bytes]:
        encoders.append((command[-1], stdin, check))
        return subprocess.CompletedProcess(command, codes["encoder"])

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", run)
    clip.encode(config(tmp_path), Path("/w/job.json"), Path("/o.mp4"))
    command, environment = upscalers[0]
    assert command == [str(tmp_path.resolve() / "edits/.venv-face-sr/bin/python"), "-B", "-m",
                       "replay.face_columns_sr", "/w/job.json"]  # fmt: skip
    assert environment["PYTHONPATH"] == str(tmp_path.resolve() / "src")
    assert encoders == [("/o.mp4", "FRAMES", False)]
    codes["upscaler"] = 1
    with pytest.raises(ReplayError, match=r"Upscaling \(1\) or encoding \(0\) failed"):
        clip.encode(config(tmp_path), Path("/w/job.json"), Path("/o.mp4"))


def test_faces_are_one_sample_per_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded = config(tmp_path)
    with pytest.raises(ReplayError, match="Find the faces first"):
        clip.face_samples(loaded)
    loaded.faces.write_text("[]", encoding="utf-8")
    with pytest.raises(ReplayError, match="one sample per clip frame"):
        clip.face_samples(loaded)
    asked: list[list[float]] = []

    def detect(source: Path, native: str, times: list[float], work: Path) -> list[object]:
        asked.append(times)
        assert (source, native, work) == (tmp_path / "source.mp4", "NATIVE", tmp_path)
        return [{"t": at, "faces": []} for at in times]

    monkeypatch.setattr(clip, "detect", detect)
    assert clip.find_faces(loaded, "NATIVE") == loaded.faces
    assert asked[0][:2] == [61.45, 61.4833]
    assert len(clip.face_samples(loaded)) == 150


def prepared(tmp_path: Path) -> clip.Config:
    loaded = config(tmp_path)
    loaded.delivery.parent.mkdir(parents=True)
    loaded.delivery.with_suffix(".captions.json").write_text(json.dumps(plan()), encoding="utf-8")
    loaded.delivery.with_suffix(".srt.speakers.json").write_text('{"speakers": {}}\n',
                                                                 encoding="utf-8")  # fmt: skip
    faces = [[1000, 500, 200, 200], [1500, 400, 200, 200]]
    loaded.faces.write_text(json.dumps([{"t": 0, "faces": faces}] * 150), encoding="utf-8")
    return loaded


def test_render_writes_the_clip_and_its_sidecars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = prepared(tmp_path)
    ran: list[Path] = []

    def encode(loaded: clip.Config, job: Path, output: Path) -> None:
        ran.append(output)
        output.write_bytes(b"movie")

    monkeypatch.setattr(clip, "encode", encode)
    movie = clip.render(loaded, replace=False)
    assert movie.read_bytes() == b"movie"
    assert ran[0].name == f"partial-{movie.name}"
    job = json.loads((tmp_path / "face-columns.sr-job.json").read_text(encoding="utf-8"))
    assert job["windows"]["left"][0] == 959
    stem = movie.with_suffix("")
    assert (
        json.loads(stem.with_suffix(".captions.json").read_text(encoding="utf-8"))["frames"] == 150
    )
    assert (
        stem.with_suffix(".srt")
        .read_text(encoding="utf-8")
        .startswith("1\n00:00:00,000 --> 00:00:00,667\n[left] しないとね\n\n")
    )
    assert (
        stem.with_suffix(".srt.speakers.json").read_text(encoding="utf-8") == '{"speakers": {}}\n'
    )
    edits = movie.with_name(f"{stem.name}.caption-edits.json")
    assert json.loads(edits.read_text(encoding="utf-8"))["typeOn"] is False
    with pytest.raises(ReplayError, match="pass --replace"):
        clip.render(loaded, replace=False)
    edits.write_text('{"kept": true}', encoding="utf-8")
    clip.render(loaded, replace=True)
    assert edits.read_text(encoding="utf-8") == '{"kept": true}'


def test_main_finds_faces_and_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = written(tmp_path, config_data(tmp_path))
    calls: list[str] = []

    def find_faces(loaded: clip.Config, native: str) -> Path:
        calls.append(native)
        return path

    def render(loaded: clip.Config, *, replace: bool) -> Path:
        calls.append(f"render {replace}")
        return path

    monkeypatch.setattr(clip, "find_faces", find_faces)
    monkeypatch.setattr(clip, "render", render)
    assert clip.main(["faces", str(path), "NATIVE"]) == 0
    assert clip.main(["render", str(path), "--replace"]) == 0
    assert calls == ["NATIVE", "render True"]
