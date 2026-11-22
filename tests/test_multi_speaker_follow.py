import argparse
import json
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from replay import multi_speaker_follow as follow
from replay.core import ReplayError
from replay.multi_speaker_config import validated

SPEAKERS = [
    {"id": "left", "name": "左", "face": [50, 30, 20, 20], "enroll": [[1, 2]]},
    {"id": "right", "name": "右", "face": [90, 30, 20, 20], "enroll": [[3, 4]]},
]
CONFIG = {"version": 1, "still": {"at": 10, "crop": [100, 50, 1200, 960]}, "speakers": SPEAKERS,
          "captions": {"fontSize": 52, "wrap": 9, "iconSize": 200, "iconTop": 48, "gap": 24,
                       "unassignedTop": 700}}  # fmt: skip


def test_samples_cover_the_source_without_its_end() -> None:
    assert follow.sample_times(3.0, 1.0) == [0.0, 1.0, 2.0]
    assert follow.sample_times(2.5, 1.0) == [0.0, 1.0, 2.0]


def test_detection_batches_the_samples_and_keeps_the_boxes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[float]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        request = json.loads(Path(command[-1]).read_text("utf-8"))
        seen.append([item["timeSeconds"] for item in request["samples"]])
        rows = [{"faces": [{"x": 10.04, "y": 20, "width": 130, "height": 131}]}
                for _ in request["samples"]]  # fmt: skip
        return subprocess.CompletedProcess(command, 0, json.dumps(rows), "")

    monkeypatch.setattr(subprocess, "run", run)
    times = [float(index) for index in range(10)]
    found = follow.detect(tmp_path / "s.mp4", "native", times, tmp_path)
    assert seen == [[0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0], [8.0, 9.0]]
    assert found[9] == {"t": 9.0, "faces": [[10.0, 20.0, 130.0, 131.0]]}
    assert not (tmp_path / "faces-request.json").exists()


def test_detection_refuses_a_short_or_faceless_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, 0, "[]", ""))  # fmt: skip
    with pytest.raises(ReplayError, match="different number"):
        follow.detect(tmp_path / "s.mp4", "native", [0.0], tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda command, **_: subprocess.CompletedProcess(
        command, 0, '[{"faces": null}]', ""))  # fmt: skip
    with pytest.raises(ReplayError, match="no face list"):
        follow.detect(tmp_path / "s.mp4", "native", [0.0], tmp_path)


def test_speaker_faces_drop_small_and_chat_column_boxes() -> None:
    samples = [{"t": 0, "faces": [[500, 400, 200, 200], [10, 400, 200, 200], [900, 400, 80, 80]]}]
    assert follow.speaker_faces(samples, 300, 1920) == [[(500.0, 400.0, 200.0, 200.0)]]
    with pytest.raises(ReplayError, match="no face lists"):
        follow.speaker_faces([{"t": 0, "faces": None}], 0, 1920)


def test_speaker_faces_scale_the_smallest_face_with_the_source_width() -> None:
    samples = [{"t": 0, "faces": [[500, 400, 100, 100], [900, 400, 70, 70]]}]
    assert follow.speaker_faces(samples, 0, 1280) == [[(500.0, 400.0, 100.0, 100.0)]]


def test_the_window_report_counts_pairs_inside_and_lists_faces_outside() -> None:
    faces = [
        [(200.0, 300.0, 200.0, 200.0), (900.0, 250.0, 200.0, 200.0)],
        [(200.0, 300.0, 200.0, 200.0), (1250.0, 250.0, 200.0, 200.0)],
        [(300.0, 300.0, 200.0, 200.0)],
    ]
    crops = [(100, 50, 1200, 960), (100, 50, 1200, 960), (100, 50, 1200, 960)]
    report = follow.window_report(faces, crops, 100)
    assert report == {
        "samples": 3, "pairs": 2, "faces": 5, "pairsInside": 1,
        "outside": [[1, [1250.0, 250.0, 200.0, 200.0]]],
        "spread": [200.0, 250.0, 1450.0, 500.0],
    }  # fmt: skip
    assert follow.window_report([[]], [(0, 0, 10, 10)], 99)["spread"] == []


def test_the_target_is_the_nearest_offset_holding_every_face() -> None:
    assert follow.target([], 600, 1200) == 600.0
    assert follow.target([(700.0, 0.0, 200.0, 200.0)], 600, 1200) == 600.0
    assert follow.target([(500.0, 0.0, 200.0, 200.0)], 600, 1200) == 476.0
    assert follow.target([(1700.0, 0.0, 200.0, 200.0)], 600, 1200) == 724.0
    assert follow.target([(100.0, 0.0, 200.0, 200.0), (1500.0, 0.0, 200.0, 200.0)], 600,
                         1200) == 300.0  # fmt: skip


def test_offsets_rest_hold_a_rocking_shift_and_ease_it() -> None:
    lean = [(500.0, 0.0, 200.0, 200.0)]
    faces = [[], [], lean, [], [], [], []]
    times = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    moved = follow.offsets(faces, times, crop=(600, 0, 1200, 900), source_width=1920, frames=210)
    assert moved[0] == 600
    assert moved[15:20] == [600, 594, 590, 586, 582]
    assert moved[45:105] == [476] * 60
    assert moved[200] == 600


def test_a_held_shift_never_pushes_the_sample_own_faces_out() -> None:
    assert follow.held_goal([500.0, 700.0, 600.0], (650.0, 800.0), 600) == 650.0
    assert follow.held_goal([500.0, 700.0], (900.0, 800.0), 600) == 500.0
    assert follow.bounds([], 400) == (-np.inf, np.inf)


def test_offsets_follow_a_face_jumping_against_a_neighbour_shift() -> None:
    faces = [[(560.0, 0.0, 200.0, 200.0)], [(900.0, 0.0, 200.0, 200.0)], []]
    moved = follow.offsets(faces, [0.0, 1.0, 2.0], crop=(600, 0, 400, 900), source_width=1920,
                           frames=90)  # fmt: skip
    assert (moved[0], moved[45], moved[89]) == (536, 724, 724)


def test_the_speakers_split_midway_between_their_median_faces() -> None:
    faces = [
        [(100.0, 0.0, 100.0, 100.0), (900.0, 0.0, 100.0, 100.0)],
        [(120.0, 0.0, 100.0, 100.0), (940.0, 0.0, 100.0, 100.0)],
        [(130.0, 0.0, 100.0, 100.0)],
    ]
    assert follow.split_x(faces) == 565.0
    assert follow.sides(faces, 565.0) == [
        [[(100.0, 0.0, 100.0, 100.0)], [(120.0, 0.0, 100.0, 100.0)], [(130.0, 0.0, 100.0, 100.0)]],
        [[(900.0, 0.0, 100.0, 100.0)], [(940.0, 0.0, 100.0, 100.0)], []],
    ]
    with pytest.raises(ReplayError, match="together nowhere"):
        follow.split_x([[(130.0, 0.0, 100.0, 100.0)]])


def test_each_panel_rests_centred_on_its_own_speaker() -> None:
    faces = [[(300.0, 100.0, 200.0, 200.0), (1200.0, 100.0, 200.0, 200.0)]] * 2
    panels = validated({**CONFIG, "panels": {"sourceWidth": 400, "canvasWidth": 580}})
    moved = follow.panel_offsets(faces, [0.0, 1.0], config=panels, source_width=1920, frames=3)
    assert moved == [[200, 200, 200], [1100, 1100, 1100]]
    with pytest.raises(ReplayError, match="no panels"):
        follow.panel_offsets(faces, [0.0], config=validated(CONFIG), source_width=1920,
                             frames=1)  # fmt: skip


def test_the_panels_command_blends_the_windows_over_the_blurred_footage(tmp_path: Path) -> None:
    script = tmp_path / "select.txt"
    script.write_text("select='between(n,0,29)'\n", "utf-8")
    panels = validated({**CONFIG, "panels": {"sourceWidth": 400, "canvasWidth": 580}})
    command = follow.panels_command(
        source=Path("s.mp4"), masks=[Path("m0.png"), Path("m1.png")], audio=Path("a.wav"),
        script=script, moves=[Path("w0.cmd"), Path("w1.cmd")], config=panels, seconds=1.0,
        movie=Path("o.mp4"), ffmpeg="ff",
    )  # fmt: skip
    graph = command[command.index("-filter_complex") + 1]
    assert graph == (
        "[0:v]sendcmd=f='w0.cmd',sendcmd=f='w1.cmd',select='between(n,0,29)',setpts=N/30/TB,"
        "split=3[s0][s1][s2];[s2]crop=540:960:430:50,scale=45:80,gblur=sigma=3,scale=1080:1920,"
        "colorchannelmixer=rr=0.45:gg=0.45:bb=0.45,format=rgba[b0];"
        "[s0]crop@p0=400:960:0:50,scale=580:1392:flags=lanczos,format=rgba[p0];"
        "[1:v]format=gray[m0];[p0][m0]alphamerge[f0];[b0][f0]overlay=0:528[b1];"
        "[s1]crop@p1=400:960:0:50,scale=580:1392:flags=lanczos,format=rgba[p1];"
        "[2:v]format=gray[m1];[p1][m1]alphamerge[f1];[b1][f1]overlay=500:528[b2];"
        "[b2]setsar=1,format=yuv420p[v]"
    )
    assert command[command.index("-map") + 3] == "3:a"
    with pytest.raises(ReplayError, match="quote"):
        follow.panels_command(
            source=Path("s.mp4"), masks=[], audio=Path("a.wav"), script=script,
            moves=[Path("it's.cmd")], config=panels, seconds=1.0, movie=Path("o.mp4"),
            ffmpeg="ff",
        )  # fmt: skip
    with pytest.raises(ReplayError, match="no panels"):
        follow.panels_command(
            source=Path("s.mp4"), masks=[], audio=Path("a.wav"), script=script, moves=[],
            config=validated(CONFIG), seconds=1.0, movie=Path("o.mp4"), ffmpeg="ff",
        )  # fmt: skip


def test_offsets_stay_inside_the_source() -> None:
    edge = [(1800.0, 0.0, 100.0, 100.0)]
    moved = follow.offsets([edge], [0.0], crop=(600, 0, 1200, 900), source_width=1920, frames=3)
    assert moved == [720, 720, 720]


def test_sample_crops_take_the_window_at_each_sample_frame() -> None:
    crops = follow.sample_crops([0.0, 0.02, 9.0], [10, 12, 14], (600, 5, 1200, 900))
    assert crops == [(10, 5, 1200, 900), (12, 5, 1200, 900), (14, 5, 1200, 900)]


def test_kept_spans_become_half_open_frame_ranges() -> None:
    ranges = follow.frame_ranges([(0.0, 1.0), (2.01, 2.012), (3.3, 4.0)], 30)
    assert ranges == [(0, 30), (99, 120)]
    assert follow.select_filter(ranges) == "select='(between(n,0,29)+between(n,99,119))'"


def test_a_long_select_is_a_balanced_sum_ffmpeg_parses() -> None:
    assert follow.summed(["a", "b", "c", "d", "e"]) == "((a+b)+(c+(d+e)))"
    ranges = [(index * 10, index * 10 + 5) for index in range(107)]
    found = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=0.1:r=30", "-vf",
         follow.select_filter(ranges), "-f", "null", "-"], capture_output=True, check=False,
    )  # fmt: skip
    assert found.returncode == 0


def test_the_picture_command_overlays_the_cropped_panel(tmp_path: Path) -> None:
    script = tmp_path / "select.txt"
    script.write_text("select='between(n,0,29)'\n", "utf-8")
    command = follow.picture_command(
        source=Path("s.mp4"), still_png=Path("s.png"), mask=Path("m.png"), audio=Path("a.wav"),
        script=script, moves=Path("w.cmd"), crop=(100, 50, 1200, 960), seconds=1.0,
        movie=Path("o.mp4"), ffmpeg="ff",
    )  # fmt: skip
    graph = command[command.index("-filter_complex") + 1]
    assert graph == (
        "[0:v]sendcmd=f='w.cmd',select='between(n,0,29)',setpts=N/30/TB,crop=1200:960:100:50,"
        "scale=1080:864:flags=lanczos,format=rgba[p];[2:v]format=gray[m];[p][m]alphamerge[f];"
        "[1:v][f]overlay=0:1056:shortest=1,format=yuv420p[v]"
    )
    assert command[command.index("-t") + 1] == "1.000000"
    with pytest.raises(ReplayError, match="quote"):
        follow.picture_command(
            source=Path("s.mp4"), still_png=Path("s.png"), mask=Path("m.png"),
            audio=Path("a.wav"), script=script, moves=Path("it's.cmd"),
            crop=(100, 50, 1200, 960), seconds=1.0, movie=Path("o.mp4"), ffmpeg="ff",
        )  # fmt: skip


def write_wav(path: Path, frames: int, rate: int) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(np.zeros(frames, np.int16).tobytes())


def picture_arguments(tmp_path: Path, still_size: tuple[int, int]) -> argparse.Namespace:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "edit.json").write_text(json.dumps({"kept": [[0.0, 1.0], [2.0, 2.5]]}), "utf-8")
    write_wav(work / "delivered.wav", 300, 200)
    Image.new("RGB", still_size).save(tmp_path / "still.png")
    faces = {"samples": [{"t": 0.0, "faces": [[300, 100, 200, 200]]}, {"t": 1.0, "faces": []}]}
    (tmp_path / "faces.json").write_text(json.dumps(faces), "utf-8")
    return argparse.Namespace(config=tmp_path / "config.json", source=tmp_path / "s.mp4",
                              faces=tmp_path / "faces.json", work=work,
                              still=tmp_path / "still.png", movie=tmp_path / "out" / "m.mp4",
                              ffmpeg="ff", left=0.0, source_width=1920)  # fmt: skip


def test_picture_writes_the_movie_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    arguments = picture_arguments(tmp_path, (1080, 1920))
    assert follow.picture(arguments) == tmp_path / "out" / "m.mp4"
    assert (tmp_path / "work" / "select.txt").read_text("utf-8") == (
        "select='(between(n,0,29)+between(n,60,74))'"
    )
    assert commands[0][commands[0].index("-t") + 1] == "1.500000"
    assert (tmp_path / "work" / "window-0.cmd").read_text("utf-8").splitlines()[0] == (
        "0.000000 crop x 100;"
    )
    assert Image.open(tmp_path / "work" / "panel-mask-0.png").size == (1080, 864)
    with pytest.raises(ReplayError, match="exists already"):
        follow.picture(arguments)


def test_picture_with_panels_names_each_window_and_needs_no_still(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        Path(command[-1]).write_bytes(b"movie")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    arguments = picture_arguments(tmp_path, (100, 100))
    panels = {**CONFIG, "panels": {"sourceWidth": 400, "canvasWidth": 580}}
    (tmp_path / "config.json").write_text(json.dumps(panels), "utf-8")
    faces = {"samples": [{"t": 0.0, "faces": [[300, 100, 200, 200], [1200, 100, 200, 200]]}]}
    (tmp_path / "faces.json").write_text(json.dumps(faces), "utf-8")
    assert follow.picture(arguments) == tmp_path / "out" / "m.mp4"
    assert (tmp_path / "work" / "window-0.cmd").read_text("utf-8") == "0.000000 crop@p0 x 200;\n"
    assert (tmp_path / "work" / "window-1.cmd").read_text("utf-8") == "0.000000 crop@p1 x 1100;\n"
    assert Image.open(tmp_path / "work" / "panel-mask-1.png").size == (580, 1392)
    assert "-loop" in commands[0]


def test_picture_refuses_a_still_of_another_size_or_no_kept_spans(tmp_path: Path) -> None:
    arguments = picture_arguments(tmp_path, (100, 100))
    with pytest.raises(ReplayError, match="canvas size"):
        follow.picture(arguments)
    (tmp_path / "work" / "edit.json").write_text(json.dumps({"kept": {}}), "utf-8")
    with pytest.raises(ReplayError, match="no kept spans"):
        follow.picture(arguments)


def test_the_cli_dispatches_each_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(follow, "detect", lambda source, native, times, work: [
        {"t": 0.0, "faces": [[200, 100, 200, 200], [800, 100, 200, 200]]}])  # fmt: skip
    output = tmp_path / "faces" / "faces.json"
    assert follow.main(["faces", "s.mp4", "native", str(output), "--duration", "1"]) == 0
    assert json.loads(output.read_text("utf-8"))["step"] == 1.0
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    capsys.readouterr()
    assert (
        follow.main(
            ["window", str(tmp_path / "config.json"), str(output), "1920", "--percentile", "100"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "samples": 1, "pairs": 1, "faces": 2, "pairsInside": 1, "outside": 0,
        "spread": [200.0, 100.0, 1000.0, 300.0], "firstOutside": [], "offsets": [100, 100],
    }  # fmt: skip
    monkeypatch.setattr(follow, "picture", lambda arguments: Path("m.mp4"))
    assert follow.main(["picture", *["x"] * 6]) == 0
    assert capsys.readouterr().out == "m.mp4\n"


def test_the_window_cli_reports_each_panel(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    panels = {**CONFIG, "panels": {"sourceWidth": 400, "canvasWidth": 580}}
    (tmp_path / "config.json").write_text(json.dumps(panels), "utf-8")
    faces = {"samples": [{"t": 0.0, "faces": [[300, 100, 200, 200], [1200, 100, 200, 200]]}]}
    (tmp_path / "faces.json").write_text(json.dumps(faces), "utf-8")
    assert follow.main(["window", str(tmp_path / "config.json"), str(tmp_path / "faces.json"),
                        "1920", "--percentile", "100"]) == 0  # fmt: skip
    assert json.loads(capsys.readouterr().out) == {
        "left": {"samples": 1, "pairs": 0, "faces": 1, "pairsInside": 0, "outside": 0,
                 "spread": [300.0, 100.0, 500.0, 300.0], "firstOutside": [],
                 "offsets": [200, 200], "canvasFaceTop": 600.5},
        "right": {"samples": 1, "pairs": 0, "faces": 1, "pairsInside": 0, "outside": 0,
                  "spread": [1200.0, 100.0, 1400.0, 300.0], "firstOutside": [],
                  "offsets": [1100, 1100], "canvasFaceTop": 600.5},
    }  # fmt: skip


def test_no_faces_have_no_canvas_top() -> None:
    panels = validated({**CONFIG, "panels": {"sourceWidth": 400, "canvasWidth": 580}})
    assert follow.canvas_face_top([[]], panels) is None
    with pytest.raises(ReplayError, match="no panels"):
        follow.canvas_face_top([[]], validated(CONFIG))


def test_the_window_cli_refuses_evidence_without_samples(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(CONFIG), "utf-8")
    (tmp_path / "faces.json").write_text(json.dumps({"samples": {}}), "utf-8")
    with pytest.raises(ReplayError, match="no samples"):
        follow.main(["window", str(tmp_path / "config.json"), str(tmp_path / "faces.json"), "9"])


def test_faces_of_cut_samples_never_steer_the_window() -> None:
    faces = [[(10.0, 0.0, 5.0, 5.0)], [(20.0, 0.0, 5.0, 5.0)], [(30.0, 0.0, 5.0, 5.0)]]
    assert follow.kept_faces([0.0, 1.0, 2.0], faces, [(0.5, 1.5)]) == [
        [], [(20.0, 0.0, 5.0, 5.0)], []]  # fmt: skip


def test_faces_too_wide_apart_for_the_margin_keep_the_rest_window_while_it_holds_them() -> None:
    faces = [(614.0, 0.0, 100.0, 100.0), (1090.0, 0.0, 100.0, 100.0)]
    assert follow.target(faces, 600, 600) == 600.0  # inside 600..1200, under the margin
    assert follow.target(faces, 620, 600) == 602.0  # not inside: midway
