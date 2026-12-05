"""Tests for live capture planning and control (``replay.youtube_live``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from replay import youtube_live
from replay.core import ReplayError

VIDEO_ID = "_PWSsTpRftA"


def test_video_id_of_accepts_the_live_forms() -> None:
    assert youtube_live.video_id_of(f"https://www.youtube.com/watch?v={VIDEO_ID}") == VIDEO_ID
    assert youtube_live.video_id_of(f"https://www.youtube.com/live/{VIDEO_ID}?feature=share") == (
        VIDEO_ID
    )
    assert youtube_live.video_id_of(f"https://youtu.be/{VIDEO_ID}") == VIDEO_ID
    with pytest.raises(ReplayError):
        youtube_live.video_id_of("https://www.youtube.com/@someone")


def test_chunk_seconds_keeps_the_minute_unit() -> None:
    assert youtube_live.chunk_seconds(10) == 600.0
    assert youtube_live.chunk_seconds(1) == 60.0
    for refused in (0, 121):
        with pytest.raises(ReplayError):
            youtube_live.chunk_seconds(refused)


def test_windows_take_only_whole_chunks() -> None:
    # A fragment edge leaves at most a second of slack; half a chunk is never published.
    assert youtube_live.windows(600, origin=0.0, base_index=0, available=598.0) == ()
    assert len(youtube_live.windows(600, origin=0.0, base_index=0, available=599.5)) == 1
    found = youtube_live.windows(600, origin=0.0, base_index=0, available=1200.0)
    assert [(item.index, item.start, item.end) for item in found] == [
        (0, 0.0, 600.0),
        (1, 600.0, 1200.0),
    ]
    # A resumed capture keeps numbering from where it stopped.
    continued = youtube_live.windows(600, origin=1200.0, base_index=2, available=1800.0)
    assert [(item.index, item.start) for item in continued] == [(2, 1200.0)]


def test_tail_window_keeps_what_a_finished_stream_holds() -> None:
    # A finished stream cannot complete its last window, so the rest is cut rather than lost.
    tail = youtube_live.tail_window(origin=14788.8, base_index=20, available=15255.6)
    assert tail is not None
    assert (tail.index, tail.start, round(tail.end, 1)) == (20, 14788.8, 15255.6)
    # Under a minute is not worth a recording; nothing held means no chunk.
    assert youtube_live.tail_window(origin=15200.0, base_index=20, available=15259.0) is None
    assert youtube_live.tail_window(origin=15255.6, base_index=20, available=15255.6) is None


def test_origin_of_defaults_to_the_oldest_second() -> None:
    assert youtube_live.origin_of(1800.0, None) == 0.0
    assert youtube_live.origin_of(1800.0, 600.0) == 1200.0
    # A stream shorter than the request starts at its own beginning.
    assert youtube_live.origin_of(120.0, 600.0) == 0.0


def test_transition_refuses_what_it_cannot_do() -> None:
    assert youtube_live.transition("running", "pause") == "paused"
    assert youtube_live.transition("paused", "resume") == "running"
    assert youtube_live.transition("running", "cancel") == "cancelled"
    assert youtube_live.transition("cancelled", "restart") == "running"
    with pytest.raises(ReplayError):
        youtube_live.transition("finished", "resume")
    with pytest.raises(ReplayError):
        youtube_live.transition("running", "skip")
    with pytest.raises(ReplayError):
        youtube_live.transition("unknown", "pause")


def test_resume_point_continues_after_the_latest_chunk() -> None:
    chunks = [
        {"index": 0, "start": 0.0, "end": 600.0, "state": "processed"},
        {"index": 1, "start": 600.0, "end": 1200.0, "state": "acquired"},
    ]
    assert youtube_live.resume_point(chunks, origin=0.0, base_index=0) == (1200.0, 2)
    assert youtube_live.resume_point([], origin=0.0, base_index=0) == (0.0, 0)


def test_clip_group_mixes_processed_and_acquired_chunks() -> None:
    chunks = [
        {"index": 0, "start": 0.0, "end": 600.0, "state": "processed", "original": "a"},
        {"index": 1, "start": 600.0, "end": 1200.0, "state": "acquired", "original": "b"},
        {"index": 2, "start": 1200.0, "end": 1800.0, "state": "pending", "original": None},
    ]
    group = youtube_live.clip_group(chunks, start=300.0, end=1500.0, name="clips")
    ranges = group["ranges"]
    assert isinstance(ranges, list)
    assert [(item["chunk"], item["start"], item["end"], item["state"]) for item in ranges] == [
        (0, 300.0, 600.0, "processed"),
        (1, 600.0, 1200.0, "acquired"),
    ]
    # A range only a pending chunk covers has no video to cut from.
    with pytest.raises(ReplayError):
        youtube_live.clip_group(chunks, start=1300.0, end=1700.0, name="clips")
    with pytest.raises(ReplayError):
        youtube_live.clip_group(chunks, start=900.0, end=900.0, name="clips")


def test_register_writes_a_state_the_capture_can_control(tmp_path: Path) -> None:
    state_path = youtube_live.register(
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        work=tmp_path,
        queue=tmp_path / "queue.json",
        back_minutes=10,
        chunk_minutes=5,
    )
    state = youtube_live.load(state_path)
    assert state["videoId"] == VIDEO_ID
    assert state["chunkSeconds"] == 300.0
    assert state["backSeconds"] == 600.0
    assert state["status"] == "running"
    assert state["chunks"] == []
    with pytest.raises(ReplayError):
        youtube_live.register(
            f"https://youtu.be/{VIDEO_ID}", work=tmp_path, queue=tmp_path / "queue.json"
        )
    assert youtube_live.control(state_path, "pause") == "paused"
    assert youtube_live.load(state_path)["status"] == "paused"
    assert youtube_live.control(state_path, "resume") == "running"


def test_restart_keeps_the_interval_already_taken_and_reopens_the_capture(tmp_path: Path) -> None:
    state_path = youtube_live.register(
        f"https://youtu.be/{VIDEO_ID}", work=tmp_path, queue=tmp_path / "queue.json"
    )
    state = youtube_live.load(state_path)
    state["origin"], state["baseIndex"] = 600.0, 1
    state["chunks"] = [
        {"index": 0, "start": 0.0, "end": 600.0, "state": "processed", "original": "a"},
        {"index": 1, "start": 600.0, "end": 1200.0, "state": "acquired", "original": "b"},
    ]
    youtube_live.save(state_path, state)
    assert youtube_live.control(state_path, "restart") == "running"
    restarted = youtube_live.load(state_path)
    assert restarted["origin"] is None
    rows = restarted["chunks"]
    assert isinstance(rows, list)
    # Re-acquiring a held window would publish the same chunk twice under a new stamp.
    assert [item["index"] for item in rows] == [0, 1]


def test_stamp_of_uses_the_stream_release_time_and_the_offset() -> None:
    metadata = {"id": VIDEO_ID, "release_timestamp": 1796393132}
    assert youtube_live.stamp_of(metadata, 0.0) == "2026-12-04_23-05-32"
    assert youtube_live.stamp_of(metadata, 600.0) == "2026-12-04_23-15-32"


def test_available_seconds_uses_the_spool_that_reports_a_length() -> None:
    # A growing matroska reports no duration while its fragments are open (2026-12-05), and the
    # other spool still knows how far the capture has got.
    assert youtube_live.available_seconds(0.0, 4588.8) == 4588.8
    assert youtube_live.available_seconds(600.0, 620.0) == 600.0
    assert youtube_live.available_seconds(0.0, 0.0) == 0.0


def test_spools_read_the_container_the_merge_chose(tmp_path: Path) -> None:
    # A webm video stream makes yt-dlp merge into mkv, so the capture must not look only for mp4.
    for name in (
        "spool.247+140.f247.mkv",
        "spool.247+140.f140.mkv",
        "spool.247+140.f247.mkv.ytdl",
        "spool.247+140.f247.mkv-Frag1900",
    ):
        (tmp_path / name).write_bytes(b"")
    assert sorted(youtube_live.spools(tmp_path)) == ["f140", "f247"]


def test_spools_name_the_growing_capture_files(tmp_path: Path) -> None:
    for name in (
        "spool.299+140.f299.mp4",
        "spool.299+140.f140.mp4",
        "spool.299+140.f299.mp4-Frag3",
        "spool.299+140.f140.mp4.ytdl",
    ):
        (tmp_path / name).write_bytes(b"")
    assert sorted(youtube_live.spools(tmp_path)) == ["f140", "f299"]


def test_publish_binds_the_chunk_as_its_own_recording(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "src" / "replay").mkdir(parents=True)
    root, queue = tmp_path / "originals", tmp_path / "queue.json"
    root.mkdir()
    queue.write_text(json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": []}))
    media = tmp_path / "chunk-0000.mp4"
    media.write_bytes(b"\x00" * 64)
    state: dict[str, object] = {"videoId": VIDEO_ID}
    metadata: dict[str, object] = {
        "id": VIDEO_ID,
        "release_timestamp": 1796393132,
        "channel": "Rua",
    }
    recording = youtube_live.publish(
        state,
        youtube_live.Window(0, 0.0, 600.0),
        media,
        metadata=metadata,
        root=root,
        queue=queue,
        checkout=checkout,
    )
    assert recording == f"youtube-{VIDEO_ID}-c0000"
    directory = next(root.glob(f"*_JST_{recording}"))
    original = directory / f"{directory.name}.mp4"
    assert original.is_file() and media.is_file() is False
    publication = json.loads((directory / "publication.json").read_text())
    assert publication["id"] == VIDEO_ID and publication["is_live"] is False
    assert json.loads((directory / "channel.json").read_text()) == {"channel": "Rua"}
    config = json.loads((checkout / "edits" / recording / "edit-config.json").read_text())
    assert config["video_id"] == VIDEO_ID
    assert config["source"] == str(original)
    # The chunk keeps every source frame, so its delivery stays on the stream's own clock.
    settings = json.loads((checkout / "edits" / recording / "video-config.json").read_text())
    assert settings == {"version": 1, "cut": {"nonSpeech": False}}
    assert json.loads(queue.read_text())["recordings"] == [recording]
