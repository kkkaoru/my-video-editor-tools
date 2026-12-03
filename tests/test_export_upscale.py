"""The export's own movie upscaled to 1080p or 720p, and the receipt that proves it."""

import contextlib
import io
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import pytest

from replay import export_upscale as up
from replay import face_columns_remote as remote
from replay import gpu_lease, remote_orchestra
from replay.core import ReplayError

REAL_RUN = subprocess.run


def movie_at(root: Path, *, size: str = "64x112", seconds: str = "1", rate: str = "30") -> Path:
    """A movie with sound: the export's own file."""
    path = root / "export.mp4"
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
         f"testsrc2=size={size}:rate={rate}:d={seconds}", "-f", "lavfi", "-i",
         f"aevalsrc=0.1*sin(2*PI=440*t):s=48000:d={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
        check=False,
    )  # fmt: skip
    if not path.exists():
        REAL_RUN(
            ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
             f"testsrc2=size={size}:rate={rate}:d={seconds}", "-f", "lavfi", "-i",
             f"aevalsrc=0.1*sin(2*PI*440*t):s=48000:d={seconds}",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
            check=True,
        )  # fmt: skip
    return path


def config_at(root: Path, movie: Path, *, short_edge: int = 1080, parts: int = 300) -> Path:
    path = root / "config.json"
    path.write_text(
        json.dumps({"version": 1, "input": str(movie), "output": str(root / "out.mp4"),
                    "shortEdge": short_edge, "parts": parts}) + "\n", encoding="utf-8")  # fmt: skip
    return path


def test_a_probe_reads_the_movies_own_frame(tmp_path: Path) -> None:
    movie = up.probe(movie_at(tmp_path))
    assert (movie.width, movie.height) == (64, 112)
    assert movie.frames == 30
    assert (movie.rate.numerator, movie.rate.denominator) == (30, 1)


def test_a_movie_without_a_frame_is_refused(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a movie")
    with pytest.raises(ReplayError):
        up.probe(broken)


def test_a_stream_without_a_rate_is_refused() -> None:
    with pytest.raises(ReplayError):
        up.probed({"width": 64, "height": 112, "nb_frames": "3", "r_frame_rate": "x/y"},
                  Path("m.mp4"))  # fmt: skip


def test_frames_come_from_the_duration_without_nb_frames() -> None:
    movie = up.probed(
        {"width": 64, "height": 112, "duration": "2.0", "r_frame_rate": "30/1"}, Path("m.mp4")
    )  # fmt: skip
    assert movie.frames == 60


def test_the_target_keeps_the_frame_and_an_even_size() -> None:
    portrait = up.Movie(Path("m.mp4"), 64, 112, 30, Fraction(30))
    assert up.target_size(portrait, 1080) == (1080, 1890)
    assert up.target_size(portrait, 720) == (720, 1260)
    assert up.target_size(portrait, 2160) == (2160, 3780)
    landscape = up.Movie(Path("m.mp4"), 112, 64, 30, Fraction(30))
    assert up.target_size(landscape, 1080) == (1890, 1080)


def test_the_render_edge_is_a_target_above_a_delivered_source() -> None:
    """The pass renders above the source: a target at or below it was written as it was, which made
    the 720p switch's high-quality export a plain downscale."""
    assert up.RENDER_EDGE in up.TARGETS
    assert up.RENDER_EDGE > 1080


def test_a_target_outside_the_delivered_edges_is_refused() -> None:
    movie = up.Movie(Path("m.mp4"), 64, 112, 30, Fraction(30))
    with pytest.raises(ReplayError):
        up.target_size(movie, 480)


def test_the_parts_cover_every_frame_once(tmp_path: Path) -> None:
    parts = up.parts_of(tmp_path, 605, 300)
    assert [part.frames for part in parts] == [300, 300, 5]
    assert [part.first for part in parts] == [0, 300, 600]


def test_a_part_per_clip_range_when_the_ranges_add_up(tmp_path: Path) -> None:
    movie = up.Movie(Path("m.mp4"), 64, 112, 90, Fraction(30))
    parts = up.parts_of(tmp_path, 90, 300, up.counts({"parts": 300, "ranges": [30, 20, 40]}, movie))
    assert [part.frames for part in parts] == [30, 20, 40]
    assert [part.first for part in parts] == [0, 30, 50]
    assert [part.index for part in parts] == [0, 1, 2]


def test_ranges_that_do_not_add_up_fall_back_to_equal_parts(tmp_path: Path) -> None:
    movie = up.Movie(Path("m.mp4"), 64, 112, 90, Fraction(30))
    assert up.counts({"parts": 40, "ranges": [30, 30]}, movie) == [40, 40, 10]
    assert up.counts({"parts": 40, "ranges": []}, movie) == [40, 40, 10]
    assert [part.frames for part in up.parts_of(tmp_path, 90, 40, [30, 30])] == [40, 40, 10]


def test_a_config_may_name_its_ranges_and_backends(tmp_path: Path) -> None:
    movie = movie_at(tmp_path)
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 1, "input": str(movie), "output": str(tmp_path / "out.mp4"),
                    "shortEdge": 1080, "parts": 300, "ranges": [15, 15],
                    "backends": ["my-win", "mac"]}) + "\n", encoding="utf-8")  # fmt: skip
    config = up.config_of(path)
    assert config["ranges"] == [15, 15]
    assert config["backends"] == ["my-win", "mac"]


def test_a_part_shows_the_whole_frame_to_both_sides(tmp_path: Path) -> None:
    movie = up.Movie(Path("m.mp4"), 64, 112, 30, Fraction(30))
    part = up.parts_of(tmp_path, 30, 300)[0]
    job = up.job_for(movie, part, Path("model.pth"))
    assert job["panel"] == [256, 448]
    assert job["canvasWidth"] == 256
    assert job["column"] == 64
    assert job["windows"] == {"left": [0] * 30, "right": [0] * 30}
    assert job["segments"] == [[0.0, 30]]


def test_the_encoder_resamples_the_panel_to_the_target() -> None:
    arguments = up.scaled((1080, 1890), Fraction(30))
    assert arguments[0:2] == ["-vf", "scale=1080:1890:flags=lanczos"]
    assert arguments[2:4] == ["-r", "30/1"]
    assert "libx264" in arguments


def test_a_config_needs_its_five_fields(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 1, "input": "a.mp4"}) + "\n", encoding="utf-8")
    with pytest.raises(ReplayError):
        up.config_of(path)


def test_a_config_of_another_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 2, "input": "a", "output": "b", "shortEdge": 1080,
                    "parts": 10}) + "\n", encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError):
        up.config_of(path)


def test_a_movie_already_at_the_target_is_not_upscaled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = movie_at(tmp_path)
    config = config_at(tmp_path, movie, short_edge=720)
    big = up.Movie(movie, 1080, 1890, 30, Fraction(30))
    monkeypatch.setattr(up, "probe", lambda path: big)
    assert up.build(config, order=("mac",)) == 0
    receipt = json.loads((tmp_path / "out.mp4.upscale.json").read_text(encoding="utf-8"))
    assert receipt["upscaled"] is False
    assert receipt["parts"] == []


def test_verify_accepts_a_receipt_that_proves_the_upscale(tmp_path: Path) -> None:
    receipt = tmp_path / "out.mp4.upscale.json"
    receipt.write_text(
        json.dumps({"version": 1, "upscaled": True, "shortEdge": 1080,
                    "outputSize": [1080, 1890], "outputFrames": 30, "inputFrames": 30,
                    "parts": [{"index": 0, "frames": 30, "backend": "mac"}]}) + "\n",
        encoding="utf-8")  # fmt: skip
    assert up.verify(receipt) == 0


def test_verify_refuses_a_movie_that_was_passed_through(tmp_path: Path) -> None:
    receipt = tmp_path / "out.mp4.upscale.json"
    receipt.write_text(
        json.dumps({"version": 1, "upscaled": False, "shortEdge": 1080,
                    "outputSize": [64, 112], "outputFrames": 30, "inputFrames": 30,
                    "parts": []}) + "\n", encoding="utf-8")  # fmt: skip
    assert up.verify(receipt) == 1


def test_verify_refuses_a_part_without_a_backend(tmp_path: Path) -> None:
    receipt = tmp_path / "out.mp4.upscale.json"
    receipt.write_text(
        json.dumps({"version": 1, "upscaled": True, "shortEdge": 720,
                    "outputSize": [720, 1260], "outputFrames": 30, "inputFrames": 30,
                    "parts": [{"index": 0, "frames": 30, "backend": ""}]}) + "\n",
        encoding="utf-8")  # fmt: skip
    assert up.verify(receipt) == 1


def test_the_parts_are_joined_with_the_movies_own_sound(tmp_path: Path) -> None:
    movie = movie_at(tmp_path)
    folder = tmp_path / "parts"
    folder.mkdir()
    made = []
    for index in range(2):
        part = up.Part(index, index * 15, 15, folder / f"j{index}.json",
                       folder / f"part-{index}.mp4", folder / f"c{index}")  # fmt: skip
        REAL_RUN(
            ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
             "testsrc2=size=128x224:rate=30:d=0.5", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(part.movie)], check=True)  # fmt: skip
        made.append(part)
    output = tmp_path / "joined.mp4"
    up.joined(made, up.probe(movie), output, folder=folder)
    written = up.probe(output)
    assert (written.width, written.height) == (128, 224)
    assert written.frames == 30
    assert subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=codec_type", "-of", "csv=p=0", str(output)],
        capture_output=True, text=True, check=False).stdout.strip() == "audio"  # fmt: skip


def test_a_part_short_of_its_frames_is_not_reused(tmp_path: Path) -> None:
    movie = up.probe(movie_at(tmp_path))
    folder = tmp_path / "parts"
    folder.mkdir()
    part = up.parts_of(folder, 30, 30)[0]
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
         "testsrc2=size=128x224:rate=30:d=0.5", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(part.movie)], check=True)  # fmt: skip
    assert part.frames == 30
    assert up.fresh(part, movie) is False
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
         "testsrc2=size=128x224:rate=30:d=1", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(part.movie)], check=True)  # fmt: skip
    assert up.fresh(part, movie) is True


def test_a_join_refuses_parts_that_are_not_the_movies_frames(tmp_path: Path) -> None:
    movie = movie_at(tmp_path)
    folder = tmp_path / "parts"
    folder.mkdir()
    part = up.parts_of(folder, 30, 30)[0]
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
         "testsrc2=size=128x224:rate=30:d=0.5", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(part.movie)], check=True)  # fmt: skip
    with pytest.raises(ReplayError, match="not the movie's 30"):
        up.joined([part], up.probe(movie), tmp_path / "joined.mp4", folder=folder)


def test_a_claim_left_by_a_dead_host_is_offered_again(tmp_path: Path) -> None:
    part = up.parts_of(tmp_path, 30, 300)[0]
    part.claim.touch()
    assert up.claimed(part) is False
    part.claim.unlink()
    assert up.claimed(part) is True


def test_a_part_made_meanwhile_leaves_the_host_nothing(tmp_path: Path) -> None:
    parts = up.parts_of(tmp_path, 600, 300)
    parts[0].movie.touch()
    parts[1].claim.touch()
    assert up.next_remote(parts, 0) is None


def test_a_local_part_runs_the_upscaler_into_its_encoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    part = up.parts_of(tmp_path, 30, 300)[0]
    ran: list[list[str]] = []

    class Done:
        returncode = 0
        stdout = None

        def __enter__(self) -> "Done":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def fake_popen(command, **kwargs):  # type: ignore[no-untyped-def]
        ran.append(list(command))
        return Done()

    def fake_run(command, **kwargs):  # type: ignore[no-untyped-def]
        ran.append(list(command))
        part.movie.write_bytes(b"")
        return Done()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(remote, "verify", lambda *a, **k: None)
    assert up.make_local(movie, part, model=Path("m.pth"), size=(1080, 1890),
                         checkout=tmp_path) == up.LOCAL  # fmt: skip
    assert "replay.face_columns_sr" in ran[0]
    assert "-f" in ran[1] and "rawvideo" in ran[1]


def test_a_failed_local_part_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    part = up.parts_of(tmp_path, 30, 300)[0]

    class Failed:
        returncode = 1
        stdout = None

        def __enter__(self) -> "Failed":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Failed())
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Failed())
    with pytest.raises(ReplayError):
        up.make_local(movie, part, model=Path("m.pth"), size=(1080, 1890),
                      checkout=tmp_path)  # fmt: skip


def test_a_host_is_only_used_when_one_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_orchestra, "first_ready_remote", lambda order: "my-win")
    assert up.host_of(("my-win", "mac")) == "my-win"
    monkeypatch.setattr(remote_orchestra, "first_ready_remote", lambda order: "mac")
    assert up.host_of(("mac",)) is None
    monkeypatch.setattr(remote_orchestra, "first_ready_remote", lambda order: None)
    assert up.host_of(("mac",)) is None


def test_the_order_comes_from_the_config_or_the_orchestra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_orchestra, "load_order", lambda: ("mac",))
    assert up.default_order({}) == ("mac",)
    monkeypatch.setattr(remote_orchestra, "validated_order", lambda items: tuple(items))
    assert up.default_order({"backends": ["my-win", "mac"]}) == ("my-win", "mac")


def test_a_config_number_must_be_positive() -> None:
    movie = up.Movie(Path("m.mp4"), 64, 112, 30, Fraction(30))
    with pytest.raises(ReplayError):
        up.counts({"parts": 0}, movie)


def test_a_probe_without_a_picture_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Answered:
        returncode = 0
        stdout = json.dumps({"streams": []})
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Answered())
    with pytest.raises(ReplayError):
        up.probe(tmp_path / "m.mp4")


def test_a_hosts_ffmpeg_line_carries_the_input_and_the_codec(tmp_path: Path) -> None:
    line = up.part_command(30, (256, 448), (1080, 1890), Fraction(30), tmp_path / "p.mp4")
    assert line[1] == "-nostdin" and line[-1] == str(tmp_path / "p.mp4")
    assert "pipe:0" in line and "libx264" in line


def test_a_stale_claim_is_cleared_and_offered_again(tmp_path: Path) -> None:
    part = up.parts_of(tmp_path, 30, 300)[0]
    part.claim.touch()
    old = time.time() - up.CLAIM_STALE_SECONDS - 1
    os.utime(part.claim, (old, old))
    assert up.claimed(part) is False
    assert not part.claim.exists()


def test_a_part_made_on_a_host_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    part = up.parts_of(tmp_path, 30, 300)[0]
    logged: list[str] = []

    def fake_make(host: str, **kwargs: object) -> None:
        Path(str(kwargs["download"])).write_bytes(b"")

    monkeypatch.setattr(remote, "make", fake_make)
    monkeypatch.setattr(remote, "log", logged.append)
    assert up.make_remote(part, "my-win", movie=movie, model=Path("m.pth"),
                          size=(1080, 1890), checkout=tmp_path) == "my-win"  # fmt: skip
    assert part.movie.exists()
    assert logged and "my-win" in logged[0]


def test_a_host_that_fails_leaves_the_part_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    part = up.parts_of(tmp_path, 30, 300)[0]

    def refuse(host: str, **kwargs: object) -> None:
        raise ReplayError("the host went away")

    monkeypatch.setattr(remote, "make", refuse)
    with pytest.raises(ReplayError):
        up.make_remote(part, "my-win", movie=movie, model=Path("m.pth"),
                       size=(1080, 1890), checkout=tmp_path)  # fmt: skip
    assert not part.claim.exists()


def test_the_hosts_tensors_are_built_and_pushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    parts = up.parts_of(tmp_path, 30, 300)

    class Done:
        returncode = 0

    pushed: list[tuple[object, ...]] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    monkeypatch.setattr(remote, "push", lambda *a: pushed.append(a))
    up.push_tensors(parts, "my-win", movie=movie, model=Path("m.pth"), checkout=tmp_path)
    assert pushed and pushed[0][0] == "my-win"


def test_tensors_that_fail_stop_the_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    parts = up.parts_of(tmp_path, 30, 300)

    class Failed:
        returncode = 1

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Failed())
    with pytest.raises(ReplayError):
        up.push_tensors(parts, "my-win", movie=movie, model=Path("m.pth"), checkout=tmp_path)


def test_a_host_takes_the_back_parts_and_gives_the_lease_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 90, Fraction(30))
    parts = up.parts_of(tmp_path, 90, 30)
    made: dict[int, str] = {}
    released: list[object] = []
    monkeypatch.setattr(remote, "lease", lambda *a, **k: "lease")
    monkeypatch.setattr(gpu_lease, "release", lambda descriptor: released.append(descriptor))
    monkeypatch.setattr(up, "push_tensors", lambda *a, **k: None)
    monkeypatch.setattr(up, "make_remote", lambda part, host, **k: host)
    up.remote_parts(parts, "my-win", movie=movie, model=Path("m.pth"), size=(1080, 1890),
                    checkout=tmp_path, made=made, front_of=lambda: 0)  # fmt: skip
    assert made == {2: "my-win", 1: "my-win"}
    assert released == ["lease"]


def test_a_host_without_a_lease_makes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 90, Fraction(30))
    made: dict[int, str] = {}
    monkeypatch.setattr(remote, "lease", lambda *a, **k: None)
    up.remote_parts(up.parts_of(tmp_path, 90, 30), "my-win", movie=movie, model=Path("m.pth"),
                    size=(1080, 1890), checkout=tmp_path, made=made,
                    front_of=lambda: 0)  # fmt: skip
    assert made == {}


def test_a_host_that_stops_leaves_its_part_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 90, Fraction(30))
    logged: list[str] = []
    monkeypatch.setattr(remote, "lease", lambda *a, **k: "lease")
    monkeypatch.setattr(gpu_lease, "release", lambda descriptor: None)
    monkeypatch.setattr(up, "push_tensors", lambda *a, **k: None)
    monkeypatch.setattr(remote, "log", logged.append)

    def stop(part: up.Part, host: str, **kwargs: object) -> str:
        raise ReplayError("the host went away")

    monkeypatch.setattr(up, "make_remote", stop)
    up.remote_parts(up.parts_of(tmp_path, 90, 30), "my-win", movie=movie, model=Path("m.pth"),
                    size=(1080, 1890), checkout=tmp_path, made={},
                    front_of=lambda: 0)  # fmt: skip
    assert logged


def test_tensors_that_fail_leave_the_rest_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 90, Fraction(30))
    logged: list[str] = []
    monkeypatch.setattr(remote, "lease", lambda *a, **k: "lease")
    monkeypatch.setattr(gpu_lease, "release", lambda descriptor: None)
    monkeypatch.setattr(remote, "log", logged.append)

    def refuse(*args: object, **kwargs: object) -> None:
        raise ReplayError("no tensors")

    monkeypatch.setattr(up, "push_tensors", refuse)
    up.remote_parts(up.parts_of(tmp_path, 90, 30), "my-win", movie=movie, model=Path("m.pth"),
                    size=(1080, 1890), checkout=tmp_path, made={},
                    front_of=lambda: 0)  # fmt: skip
    assert logged


def test_every_part_is_made_here_without_a_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 60, Fraction(30))
    parts = up.parts_of(tmp_path, 60, 30)
    monkeypatch.setattr(up, "host_of", lambda order: None)
    monkeypatch.setattr(gpu_lease, "root", lambda: "root")
    monkeypatch.setattr(gpu_lease, "lease", lambda *a, **k: contextlib.nullcontext())

    def here(movie: up.Movie, part: up.Part, **kwargs: object) -> str:
        REAL_RUN(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
             f"testsrc2=size=128x224:rate=30:d={part.frames / 30}", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(part.movie)], check=True)  # fmt: skip
        return up.LOCAL

    monkeypatch.setattr(up, "make_local", here)
    made = up.run_parts(parts, movie, model=Path("m.pth"), size=(1080, 1890),
                        checkout=tmp_path, order=("mac",))  # fmt: skip
    assert made == {0: "mac", 1: "mac"}


def test_a_join_that_fails_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Failed:
        returncode = 1
        stderr = "no"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Failed())
    movie = up.Movie(tmp_path / "m.mp4", 64, 112, 30, Fraction(30))
    with pytest.raises(ReplayError):
        up.joined(up.parts_of(tmp_path, 30, 300), movie, tmp_path / "o.mp4", folder=tmp_path)


def test_build_makes_the_parts_and_writes_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = movie_at(tmp_path)
    config = config_at(tmp_path, movie, short_edge=1080, parts=15)

    def fake_run_parts(parts: list[up.Part], movie: up.Movie, **kwargs: object) -> dict[int, str]:
        for part in parts:
            REAL_RUN(
                ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                 "testsrc2=size=1080x1890:rate=30:d=0.5", "-c:v", "libx264",
                 "-preset", "veryfast", "-pix_fmt", "yuv420p", str(part.movie)],
                check=True)  # fmt: skip
        return {part.index: "my-win" for part in parts}

    monkeypatch.setattr(up, "run_parts", fake_run_parts)
    assert up.build(config, order=("mac",)) == 0
    receipt = json.loads((tmp_path / "out.mp4.upscale.json").read_text(encoding="utf-8"))
    assert receipt["upscaled"] is True
    assert [part["backend"] for part in receipt["parts"]] == ["my-win", "my-win"]


def test_verify_refuses_a_receipt_without_a_size_or_with_other_frames(
    tmp_path: Path,
) -> None:
    receipt = tmp_path / "r.json"
    receipt.write_text(
        json.dumps({"version": 1, "upscaled": True, "shortEdge": 1080,
                    "outputFrames": 31, "inputFrames": 30,
                    "parts": [{"index": 0, "backend": "mac"}]}) + "\n",
        encoding="utf-8")  # fmt: skip
    assert up.verify(receipt) == 1


def test_main_builds_and_verifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []

    def note(step: str) -> int:
        called.append(step)
        return 0

    monkeypatch.setattr(up, "build", lambda path: note("build"))
    monkeypatch.setattr(up, "verify", lambda path: note("verify"))
    assert up.main(["build", str(tmp_path / "c.json")]) == 0
    assert up.main(["verify", str(tmp_path / "r.json")]) == 0
    assert called == ["build", "verify"]


def test_a_write_keeps_the_720_short_edge_when_720_is_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """720p with the 720p switch on: the picture still passes the upscaler, at 720p."""
    movie = movie_at(tmp_path, size="720x1280")
    config = config_at(tmp_path, movie, short_edge=720, parts=15)

    def fake_run_parts(parts: list[up.Part], movie: up.Movie, **kwargs: object) -> dict[int, str]:
        for part in parts:
            REAL_RUN(
                ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                 "testsrc2=size=720x1280:rate=30:d=0.5", "-c:v", "libx264",
                 "-preset", "veryfast", "-pix_fmt", "yuv420p", str(part.movie)],
                check=True)  # fmt: skip
        return {part.index: "mac" for part in parts}

    monkeypatch.setattr(up, "run_parts", fake_run_parts)
    assert up.build(config, order=("mac",)) == 0
    receipt = json.loads((tmp_path / "out.mp4.upscale.json").read_text(encoding="utf-8"))
    assert receipt["upscaled"] is True
    assert min(receipt["outputSize"]) == 720
    assert up.verify(tmp_path / "out.mp4.upscale.json") == 0


def test_a_movie_bigger_than_the_target_is_written_as_it_is(tmp_path: Path) -> None:
    """A 1080p movie asked for at 720p is not grown; the receipt still proves the size."""
    receipt = tmp_path / "out.mp4.upscale.json"
    receipt.write_text(
        json.dumps({"version": 1, "upscaled": False, "shortEdge": 720,
                    "outputSize": [720, 1280], "parts": [],
                    "reason": up.ALREADY_AT_TARGET}) + "\n",
        encoding="utf-8")  # fmt: skip
    assert up.verify(receipt) == 0


def test_a_config_may_name_the_app_that_asked(tmp_path: Path) -> None:
    """The builder stops with the app that asked, so the pid travels in the config."""
    movie = movie_at(tmp_path)
    path = config_at(tmp_path, movie)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["parentPid"] = os.getpid()
    path.write_text(json.dumps(raw) + "\n", encoding="utf-8")
    assert up.config_of(path)["parentPid"] == os.getpid()


def test_the_builder_stops_when_the_app_that_asked_is_gone() -> None:
    """A quit Viewer used to leave this process running on its own (user, 2026-11-23)."""
    gone = subprocess.run(
        [sys.executable, "-c",
         "from replay.export_upscale import watch_parent; watch_parent(999_999)"],
        capture_output=True, text=True, timeout=30, check=False,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")})  # fmt: skip
    assert gone.returncode == 3
    assert "the asking app is gone" in gone.stderr


def test_status_names_what_an_interrupted_upscale_left(tmp_path: Path) -> None:
    (tmp_path / "a.upscale-config.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "a.upscaled-upscale").mkdir()
    report = _capture(lambda: up.status(tmp_path))
    assert report["leftovers"] == ["a.upscale-config.json", "a.upscaled-upscale"]
    assert report["stalled"] is False


def test_status_calls_a_job_nobody_writes_to_stalled(tmp_path: Path) -> None:
    config = tmp_path / "a.upscale-config.json"
    config.write_text("{}\n", encoding="utf-8")
    old = time.time() - up.STALL_SECONDS - 60
    os.utime(config, (old, old))
    assert _capture(lambda: up.status(tmp_path))["stalled"] is True
    assert up.status(tmp_path) == 1


def test_status_of_a_folder_with_nothing_left_is_quiet(tmp_path: Path) -> None:
    report = _capture(lambda: up.status(tmp_path))
    assert report == {"leftovers": [], "idleSeconds": 0.0, "stalled": False}
    assert up.status(tmp_path) == 0


def _capture(call: Callable[[], int]) -> dict[str, object]:
    """What ``call`` printed, as JSON."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        call()
    report: dict[str, object] = json.loads(buffer.getvalue())
    return report
