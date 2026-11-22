"""A vertical delivery's picture rebuilt from its crop at the upscaler's resolution."""

import json
import os
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from replay import face_columns_remote as remote
from replay import gpu_lease
from replay import vertical_upscale as up
from replay.core import ReplayError

REAL_RUN = subprocess.run


def frames(path: Path) -> int:
    out = REAL_RUN(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=nb_frames", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    return int(out)


def crop_at(root: Path) -> Path:
    """A 2 s crop at 60 fps, 64x112: the delivery's frames are its 30 fps ones."""
    crop = root / "crop.mp4"
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
         "testsrc2=size=64x112:rate=60:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         str(crop)],
        check=True,
    )  # fmt: skip
    return crop


def delivery_at(root: Path) -> Path:
    delivery = root / "delivery.mp4"
    REAL_RUN(
        ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
         "testsrc2=size=32x56:rate=30:d=1", "-f", "lavfi", "-i",
         "aevalsrc=0.1*sin(2*PI*440*t)|0.1*sin(2*PI*440*t):s=48000:d=1",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(delivery)],
        check=True,
    )  # fmt: skip
    return delivery


def requests_at(root: Path, crop: Path, clips: list[tuple[float, float]]) -> Path:
    folder = root / "requests"
    folder.mkdir(parents=True)
    rows = [
        {"sourcePath": str(crop),
         "selection": {"startSeconds": start, "durationSeconds": duration, "rate": 1}}
        for start, duration in clips
    ]  # fmt: skip
    first = len(rows) // 2
    (folder / "g000.json").write_text(
        json.dumps({"recipe": {"clips": rows[:first]}}), encoding="utf-8"
    )
    # A later request may nest its recipes; both shapes are read.
    (folder / "g001.json").write_text(
        json.dumps({"recipes": [{"clips": rows[first:]}]}), encoding="utf-8"
    )
    (folder / "g000.response.json").write_text('{"status": "ok"}', encoding="utf-8")
    return folder


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The upscaler's canvas at a size a test can encode."""
    monkeypatch.setattr(up, "PANEL_WIDTH", 64)
    monkeypatch.setattr(up, "PANEL_HEIGHT", 112)
    monkeypatch.setattr(up, "CROP_SIZE", (64, 112))


def test_selections_keep_the_deliverys_frame_grid(tmp_path: Path) -> None:
    crop = tmp_path / "crop.mp4"
    crop.write_bytes(b"x")
    folder = requests_at(tmp_path, crop, [(26.2499667, 0.133333333), (49.2499667, 1.96666667)])
    # The crop's own starts, unrounded, and the clips' lengths on the delivery's frame grid.
    assert up.selections(folder, crop) == [(26.249967, 4), (49.249967, 59)]
    with pytest.raises(ReplayError, match="not the crop"):
        up.selections(folder, tmp_path / "other.mp4")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ReplayError, match="no request"):
        up.selections(empty, crop)
    other = requests_at(tmp_path / "second", crop, [(0.0, 1.0)])
    (other / "g000.json").write_text(json.dumps({"clips": [
        {"sourcePath": str(crop),
         "selection": {"startSeconds": 0, "durationSeconds": 1, "rate": 2}}]}),
        encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="own rate"):
        up.selections(other, crop)
    (other / "g000.json").write_text(json.dumps({"clips": [
        {"sourcePath": str(crop),
         "selection": {"startSeconds": 0, "durationSeconds": 0, "rate": 1}}]}),
        encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="starts inside the crop and lasts"):
        up.selections(other, crop)


def test_a_part_reads_the_crop_itself(tmp_path: Path) -> None:
    crop = crop_at(tmp_path)
    part = up.parts_of(tmp_path, 30, 12)[1]  # frames 12..24 of the delivery
    spans = [(0.0, 20), (0.666667, 10)]  # the crop's clips: frames 0..20 and 20..30
    assert up.spans_of(spans, part) == [(0.4, 8), (0.666667, 4)]
    job = up.sr_job(crop, up.spans_of(spans, part), Path("/m.pth"))
    assert job["segments"] == [[0.4, 8], [0.666667, 4]]
    # Every segment is its own seek into the crop, so its first frame is the frame it names.
    assert sum(count for _, count in up.spans_of(spans, part)) == part.frames


def test_the_sr_job_shows_the_same_window_to_both_sides(tmp_path: Path) -> None:
    job = up.sr_job(tmp_path / "crop.mp4", [(300.0, 3)], Path("/m.pth"))
    assert job["segments"] == [[300.0, 3]]
    assert job["panel"] == [up.PANEL_WIDTH, up.PANEL_HEIGHT]
    assert job["canvasWidth"] == up.PANEL_WIDTH == up.CROP_SIZE[0] * up.SCALE
    assert job["windows"] == {"left": [0, 0, 0], "right": [0, 0, 0]}
    assert job["column"] == up.CROP_SIZE[0]


def test_the_parts_are_joined_with_the_deliverys_own_sound(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])  # the delivery's 30 frames
    output = tmp_path / "out" / "x-review-upscaled.mp4"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "delivery": str(delivery), "crop": str(crop), "compose": str(compose),
        "output": str(output), "parts": 12, "codec": "hevc_videotoolbox",
        "remote": False}), encoding="utf-8")  # fmt: skip

    def upscale_part(job: Path, part: Path, count: int, checkout: Path,
                     codec: str = up.DEFAULT_CODEC) -> None:  # fmt: skip
        assert json.loads(job.read_text(encoding="utf-8"))["segments"][0][1] == count
        REAL_RUN(
            ["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
             f"testsrc2=size={up.PANEL_WIDTH}x{up.PANEL_HEIGHT}:rate=30:d={count}",
             "-frames:v", str(count), "-c:v", "libx264", "-pix_fmt", "yuv420p", str(part)],
            check=True,
        )  # fmt: skip

    monkeypatch.setattr(up, "upscale_part", upscale_part)

    assert up.upscale(config) == output
    assert frames(output) == 30
    listing = (
        output.with_name(f"parts-{output.stem}").joinpath("parts.txt").read_text(encoding="utf-8")
    )
    assert listing.count("part-") == 3  # 12 + 12 + 6
    codecs = REAL_RUN(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
         str(output)], capture_output=True, text=True, check=True).stdout.split()  # fmt: skip
    assert codecs == ["video", "audio"]


def test_a_delivery_of_other_frames_is_refused(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 2.0)])  # 60 frames, the delivery has 30
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "delivery": str(delivery), "crop": str(crop), "compose": str(compose),
        "output": str(tmp_path / "o.mp4"), "parts": 12, "codec": "hevc_videotoolbox",
        "remote": False}), encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="not the compose requests' 60"):
        up.upscale(config)


def test_parts_go_forward_here_and_backward_on_a_host(tmp_path: Path) -> None:
    parts = up.parts_of(tmp_path, 30, 12)
    assert [(p.index, p.first, p.frames) for p in parts] == [(0, 0, 12), (1, 12, 12), (2, 24, 6)]
    # The host takes the last part first and never one behind this machine's front.
    assert up.next_remote(parts, 0) == parts[2]
    parts[2].claim.touch()
    assert up.next_remote(parts, 0) == parts[1]
    assert up.next_remote(parts, 1) is None  # part 0 is ours, part 1 is claimed
    lock = threading.Lock()
    assert up.claimed(parts, 1, lock) is None


def test_the_host_makes_more_than_one_part_at_once(tmp_path: Path, small: None) -> None:
    seen: list[dict[str, object]] = []

    def helper_spy(*args: object, **kwargs: object) -> None:
        seen.append(dict(kwargs))

    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])
    output = tmp_path / "out" / "x-review-upscaled.mp4"
    for parts, expected in ((1, 1), (3, 3)):
        config = tmp_path / f"c{parts}.json"
        config.write_text(json.dumps({
            "version": 1, "delivery": str(delivery), "crop": str(crop),
            "compose": str(compose), "output": str(output), "parts": 6,
            "codec": "libx264", "remote": False, "hostParts": parts}),
            encoding="utf-8")  # fmt: skip
        import pytest as _pytest

        monkeypatch = _pytest.MonkeyPatch()
        try:
            monkeypatch.setattr(up, "helper", helper_spy)

            def made(job: Path, part: Path, count: int, checkout: Path,
                     codec: str = up.DEFAULT_CODEC) -> None:  # fmt: skip
                REAL_RUN(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                          f"testsrc2=size={up.PANEL_WIDTH}x{up.PANEL_HEIGHT}:rate=30:d={count}",
                          "-frames:v", str(count), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                          str(part)], check=True)  # fmt: skip

            monkeypatch.setattr(up, "upscale_part", made)
            up.upscale(config)
        finally:
            monkeypatch.undo()
        assert seen[-1]["workers"] == expected


def test_the_host_is_only_used_when_one_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = up.parts_of(tmp_path, 24, 12)
    made: list[str] = []

    def helper(*args: object, **kwargs: object) -> threading.Thread | None:
        return None

    monkeypatch.setattr(up, "remote_parts", helper)
    crop = tmp_path / "crop.mp4"
    assert up.helper(parts, None, crop=crop, spans=[(0.0, 24)], model=tmp_path,
                     codec="libx264", checkout=tmp_path, front_of=lambda: 0) is None  # fmt: skip
    monkeypatch.setattr(remote, "ready", lambda host: False)
    assert up.helper(parts, "my-win", crop=crop, spans=[(0.0, 24)], model=tmp_path,
                     codec="libx264", checkout=tmp_path, front_of=lambda: 0) is None  # fmt: skip
    monkeypatch.setattr(remote, "ready", lambda host: True)
    thread = up.helper(parts, "my-win", crop=crop, spans=[(0.0, 24)], model=tmp_path,
                       codec="libx264", checkout=tmp_path, front_of=lambda: 0)  # fmt: skip
    assert thread is not None
    thread.join()
    assert made == []


def test_the_host_may_encode_with_its_own_encoder(tmp_path: Path, small: None) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])
    output = tmp_path / "out" / "x-review-upscaled.mp4"
    config = tmp_path / "config.json"
    data = {
        "version": 1,
        "delivery": str(delivery),
        "crop": str(crop),
        "compose": str(compose),
        "output": str(output),
        "parts": 12,
        "codec": "hevc_videotoolbox",
        "remoteCodec": "hevc_amf",
        "remote": False,
    }
    config.write_text(json.dumps(data), encoding="utf-8")  # fmt: skip

    def upscale_part(job: Path, part: Path, count: int, checkout: Path,
                     codec: str = up.DEFAULT_CODEC) -> None:  # fmt: skip
        assert codec == "hevc_videotoolbox"  # this Mac keeps its own encoder
        REAL_RUN(["ffmpeg", "-nostdin", "-v", "error", "-n", "-f", "lavfi", "-i",
                  f"testsrc2=size={up.PANEL_WIDTH}x{up.PANEL_HEIGHT}:rate=30:d={count}",
                  "-frames:v", str(count), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                  str(part)], check=True)  # fmt: skip

    import pytest as _pytest

    monkeypatch = _pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(up, "upscale_part", upscale_part)
        assert up.upscale(config) == output
    finally:
        monkeypatch.undo()


def test_each_codec_names_the_stream_a_host_must_return() -> None:
    assert up.CODECS["libx264"][1] == {
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "r_frame_rate": "30/1",
    }
    assert up.CODECS["hevc_videotoolbox"][1]["codec_name"] == "hevc"
    assert up.CODECS["hevc_amf"][1]["profile"] == "Main"  # joins this Mac's parts
    assert "-c:v" in up.part_command(1, Path("/o.mp4"), "libx264")
    assert up.part_command(1, Path("/o.mp4"), "hevc_videotoolbox")[-2:] == ["yuv420p", "/o.mp4"]


def test_a_bad_config_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"version": 2}', encoding="utf-8")
    with pytest.raises(ReplayError, match="version 1"):
        up.upscale(config)
    config.write_text(json.dumps({
        "version": 1, "delivery": str(tmp_path / "d.mp4"), "crop": str(tmp_path / "c.mp4"),
        "compose": str(tmp_path / "c"), "output": str(tmp_path / "o.mp4"), "parts": 1,
        "codec": "libx264", "remote": False, "extra": 1}), encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="version 1"):
        up.upscale(config)
    config.write_text(json.dumps({
        "version": 1, "delivery": str(tmp_path / "d.mp4"), "crop": str(tmp_path / "c.mp4"),
        "compose": str(tmp_path / "c"), "output": str(tmp_path / "o.mp4"), "parts": 1,
        "codec": "libx264", "remote": False}), encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="must exist"):
        up.upscale(config)


def test_run_reports_a_failed_command() -> None:
    with pytest.raises(ReplayError, match="false failed"):
        up.run(["/usr/bin/false"])


def test_a_compose_number_must_be_a_number() -> None:
    with pytest.raises(ReplayError, match="startSeconds is a number"):
        up.number_of({"startSeconds": "1"}, "startSeconds")
    with pytest.raises(ReplayError, match="startSeconds is a number"):
        up.number_of({"startSeconds": True}, "startSeconds")
    assert up.number_of({"startSeconds": 2}, "startSeconds") == 2.0


def test_a_stale_claim_is_dropped(tmp_path: Path) -> None:
    part = up.parts_of(tmp_path, 12, 12)[0]
    part.claim.touch()
    old = time.time() - up.CLAIM_STALE_SECONDS - 1
    os.utime(part.claim, (old, old))
    assert up.claimed_by_host(part) is False
    assert not part.claim.exists()


def test_a_claim_taken_meanwhile_leaves_the_host_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = up.parts_of(tmp_path, 24, 12)
    parts[0].claim.touch()
    monkeypatch.setattr(up, "next_remote", lambda parts, front: parts[0])
    assert up.claimed(parts, 0, threading.Lock()) is None


def test_a_remote_part_is_downloaded_into_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = up.parts_of(tmp_path, 12, 12)[0]
    part.claim.touch()
    seen: list[str] = []

    def make(host: str, **kwargs: object) -> None:
        seen.append(host)
        download = kwargs["download"]
        assert isinstance(download, Path)
        download.write_bytes(b"movie")

    monkeypatch.setattr(remote, "make", make)
    monkeypatch.setattr(remote, "log", lambda message: None)
    up.make_remote(
        part, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 12)],
        model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
    )  # fmt: skip
    assert seen == ["my-win"]
    assert part.movie.read_bytes() == b"movie"
    assert not part.claim.exists()


def test_a_remote_part_this_machine_already_made_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = up.parts_of(tmp_path, 12, 12)[0]
    part.movie.write_bytes(b"here")

    def make(host: str, **kwargs: object) -> None:
        download = kwargs["download"]
        assert isinstance(download, Path)
        download.write_bytes(b"remote")

    monkeypatch.setattr(remote, "make", make)
    monkeypatch.setattr(remote, "log", lambda message: None)
    up.make_remote(
        part, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 12)],
        model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
    )  # fmt: skip
    assert part.movie.read_bytes() == b"here"
    assert not part.movie.with_name("remote-part-000.mp4").exists()


def test_a_refused_remote_part_leaves_its_claim_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    part = up.parts_of(tmp_path, 12, 12)[0]
    part.claim.touch()

    def make(host: str, **kwargs: object) -> None:
        raise ReplayError("the host refused it")

    monkeypatch.setattr(remote, "make", make)
    monkeypatch.setattr(remote, "log", lambda message: None)
    with pytest.raises(ReplayError, match="refused"):
        up.make_remote(
            part, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 12)],
            model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
        )  # fmt: skip
    assert not part.claim.exists()
    assert not part.movie.exists()


def test_remote_parts_stage_tensors_and_stop_without_a_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = up.parts_of(tmp_path, 24, 12)
    pushed: list[str] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(remote, "push", lambda host, checkout, tensors: pushed.append(host))
    monkeypatch.setattr(remote, "lease", lambda *a, **k: None)
    monkeypatch.setattr(remote, "log", lambda message: None)
    up.remote_parts(
        parts, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 24)],
        model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
        front_of=lambda: 0, workers=1,
    )  # fmt: skip
    assert pushed == ["my-win"]
    assert not parts[0].movie.with_name("tensors.sr-job.json").exists()


def test_remote_parts_drive_the_host_while_this_machine_goes_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = up.parts_of(tmp_path, 24, 12)
    made: list[int] = []
    released: list[str] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(remote, "push", lambda *a: None)
    monkeypatch.setattr(remote, "lease", lambda *a, **k: "lease")
    monkeypatch.setattr(gpu_lease, "release", lambda descriptor: released.append(descriptor))
    monkeypatch.setattr(remote, "log", lambda message: None)

    def make(part: up.Part, host: str, **kwargs: object) -> None:
        made.append(part.index)
        part.movie.write_bytes(b"x")

    monkeypatch.setattr(up, "make_remote", make)
    up.remote_parts(
        parts, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 24)],
        model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
        front_of=lambda: 0, workers=2,
    )  # fmt: skip
    assert made == [1]
    assert released == ["lease"]


def test_remote_parts_leave_the_rest_here_when_the_host_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = up.parts_of(tmp_path, 24, 12)
    logged: list[str] = []

    def lease(*args: object, **kwargs: object) -> None:
        raise ReplayError("the host went away")

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(remote, "push", lambda *a: None)
    monkeypatch.setattr(remote, "lease", lease)
    monkeypatch.setattr(remote, "log", logged.append)
    up.remote_parts(
        parts, "my-win", crop=tmp_path / "c.mp4", spans=[(0.0, 24)],
        model=tmp_path / "m.pth", codec="libx264", checkout=tmp_path,
        front_of=lambda: 0, workers=1,
    )  # fmt: skip
    assert any("the host went away" in line for line in logged)


def test_a_bad_parts_count_codec_remote_or_host_parts_is_refused(tmp_path: Path) -> None:
    base = {
        "version": 1, "delivery": str(tmp_path / "d.mp4"), "crop": str(tmp_path / "c.mp4"),
        "compose": str(tmp_path / "c"), "output": str(tmp_path / "o.mp4"), "parts": 1,
        "codec": "libx264", "remote": False,
    }  # fmt: skip
    config = tmp_path / "config.json"

    def refused(**changes: object) -> None:
        config.write_text(json.dumps({**base, **changes}), encoding="utf-8")
        with pytest.raises(ReplayError):
            up.upscale(config)

    refused(parts=0)
    refused(codec="nope")
    refused(remote="yes")
    config.write_text(json.dumps({**base, "parts": 0}), encoding="utf-8")
    with pytest.raises(ReplayError, match="positive whole number of frames"):
        up.upscale(config)
    config.write_text(json.dumps({**base, "codec": "nope"}), encoding="utf-8")
    with pytest.raises(ReplayError, match="codec is one of"):
        up.upscale(config)
    config.write_text(json.dumps({**base, "remote": "yes"}), encoding="utf-8")
    with pytest.raises(ReplayError, match="remote is true or false"):
        up.upscale(config)


def test_host_parts_must_be_a_positive_count(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "delivery": str(delivery), "crop": str(crop), "compose": str(compose),
        "output": str(tmp_path / "o.mp4"), "parts": 12, "codec": "libx264",
        "remote": False, "hostParts": 0}), encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="hostParts is a positive"):
        up.upscale(config)


def test_a_crop_of_another_size_is_refused(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])
    monkeypatch.setattr(up, "CROP_SIZE", (32, 56))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "delivery": str(delivery), "crop": str(crop), "compose": str(compose),
        "output": str(tmp_path / "o.mp4"), "parts": 12, "codec": "libx264",
        "remote": False}), encoding="utf-8")  # fmt: skip
    with pytest.raises(ReplayError, match="The crop is not"):
        up.upscale(config)


def test_a_host_that_leaves_parts_unmade_is_refused(
    tmp_path: Path, small: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    crop, delivery = crop_at(tmp_path), delivery_at(tmp_path)
    compose = requests_at(tmp_path, crop, [(0.0, 1.0)])
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "version": 1, "delivery": str(delivery), "crop": str(crop), "compose": str(compose),
        "output": str(tmp_path / "o.mp4"), "parts": 12, "codec": "libx264",
        "remote": False}), encoding="utf-8")  # fmt: skip
    joined: list[bool] = []

    class Worker:
        def join(self) -> None:
            joined.append(True)

    monkeypatch.setattr(up, "helper", lambda *a, **k: Worker())
    monkeypatch.setattr(up, "upscale_part", lambda *a, **k: None)
    with pytest.raises(ReplayError, match="left parts unmade"):
        up.upscale(config)
    assert joined == [True]


def test_upscale_part_pipes_the_upscaler_into_the_encoder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Source:
        def __init__(self, code: int) -> None:
            self.stdout = None
            self.returncode = code

        def __enter__(self) -> "Source":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    job, part = tmp_path / "job.json", tmp_path / "part-000.mp4"
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Source(0))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0))
    up.upscale_part(job, part, 3, tmp_path, "libx264")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Source(1))
    with pytest.raises(ReplayError, match="Upscaling"):
        up.upscale_part(job, part, 3, tmp_path, "libx264")


def test_probed_ignores_a_movie_it_cannot_read(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a movie")
    assert up.probed(broken) is None
    assert up.probed(tmp_path / "absent.mp4") is None


def test_main_builds_the_config_and_the_module_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"version": 2}', encoding="utf-8")
    with pytest.raises(ReplayError, match="version 1"):
        up.main(["build", str(config)])
    monkeypatch.setattr(sys, "argv", ["vertical_upscale", "build", str(config)])
    with pytest.raises(ReplayError, match="version 1"):
        runpy.run_module("replay.vertical_upscale", run_name="__main__")
