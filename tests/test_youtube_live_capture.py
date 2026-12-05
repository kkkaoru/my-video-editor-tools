"""Tests for the live capture's cutting, publishing and clip rendering.

The capture's tools are shell scripts here: no stream is fetched and no media is decoded, so a
test covers the decisions the capture makes around them.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from replay import youtube_live
from replay.core import ReplayError
from replay.recordings import record

VIDEO_ID = "_PWSsTpRftA"
METADATA: dict[str, object] = {
    "id": VIDEO_ID,
    "release_timestamp": 1796393132,
    "channel": "Rua",
}

FFPROBE = """\
for arg in "$@"; do
  case "$arg" in
    stream=codec_type)
      case "$*" in
        *f140*) printf '%s' '{"streams": [{"codec_type": "audio"}]}' ;;
        *) printf '%s' '{"streams": [{"codec_type": "video"}]}' ;;
      esac
      exit 0 ;;
    stream=codec_name) printf '%s\\n' "${CODEC:-h264}"; exit 0 ;;
    format=duration)
      printf '{"format": {"duration": "%s"}}' "$(cat "$AVAILABLE_FILE" 2>/dev/null || printf 0)"
      exit 0 ;;
  esac
done
exit 1
"""

YTDLP = """\
printf 0 > "$AVAILABLE_FILE"
sleep "${SPOOL_DELAY:-0}"
if [ "${SPOOLS:-1}" = 1 ]; then
  : > "$SPOOL_DIR/spool.299+140.f299.mp4"
  : > "$SPOOL_DIR/spool.299+140.f140.mp4"
fi
printf '%s' "${MID_SECONDS:-130}" > "$AVAILABLE_FILE"
sleep "${SPOOL_DELAY:-0}"
printf '%s' "${END_SECONDS:-130}" > "$AVAILABLE_FILE"
if [ "${MERGE:-1}" = 1 ]; then : > "$SPOOL_DIR/spool.299+140.mp4"; fi
"""

FFMPEG = """\
printf '%s\\n' "$*" >> "$ARGV_LOG"
for arg in "$@"; do last="$arg"; done
printf 'x' > "$last"
"""


def _tool(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _chunks(state: dict[str, object]) -> list[dict[str, object]]:
    return [record(item) for item in youtube_live.chunks_of(state)]


def _original(root: Path, recording: str, stamp: str = "2026-12-04_23-05-32") -> Path:
    directory = root / f"{stamp}_JST_{recording}"
    directory.mkdir(parents=True, exist_ok=True)
    original = directory / f"{stamp}_JST_{recording}.mp4"
    original.write_bytes(b"\x00" * 16)
    return original


def _paths(tmp_path: Path, *, chunk_minutes: int = 1) -> tuple[Path, Path, Path, Path]:
    work, root = tmp_path / "work", tmp_path / "originals"
    work.mkdir()
    root.mkdir()
    checkout = tmp_path / "checkout"
    (checkout / "src" / "replay").mkdir(parents=True)
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": []}))
    state_path = youtube_live.register(
        f"https://youtu.be/{VIDEO_ID}", work=work, queue=queue, chunk_minutes=chunk_minutes
    )
    return state_path, root, queue, checkout


def _capture(
    tmp_path: Path,
    state_path: Path,
    root: Path,
    queue: Path,
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mid: str = "130",
    end: str = "130",
    delay: str = "0",
    merge: str = "1",
    spools: str = "1",
    probe_body: str = FFPROBE,
) -> str:
    available = tmp_path / "available.txt"
    available.write_text("0", encoding="utf-8")
    monkeypatch.setenv("AVAILABLE_FILE", str(available))
    monkeypatch.setenv("SPOOL_DIR", str(state_path.parent))
    monkeypatch.setenv("SPOOL_DELAY", delay)
    monkeypatch.setenv("MID_SECONDS", mid)
    monkeypatch.setenv("END_SECONDS", end)
    monkeypatch.setenv("MERGE", merge)
    monkeypatch.setenv("SPOOLS", spools)
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    return youtube_live.capture(
        state_path,
        ytdlp=_tool(tmp_path / "yt-dlp", YTDLP),
        ffmpeg=_tool(tmp_path / "ffmpeg", FFMPEG),
        ffprobe=_tool(tmp_path / "ffprobe", probe_body),
        root=root,
        queue=queue,
        checkout=checkout,
        sleep=lambda _: None,
        probe=lambda path, url: METADATA,
    )


def test_capture_cuts_whole_chunks_and_finishes_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path)

    status = _capture(tmp_path, state_path, root, queue, checkout, monkeypatch, delay="0.4")

    state = youtube_live.load(state_path)
    assert status == "finished"
    assert [(row["index"], row["start"], row["end"]) for row in _chunks(state)] == [
        (0, 0.0, 60.0),
        (1, 60.0, 120.0),
    ]
    # A resumed capture continues after what it holds; nothing is cut twice.
    assert (state["origin"], state["baseIndex"]) == (120.0, 2)
    recordings = sorted(path.name.split("_JST_")[-1] for path in root.iterdir())
    assert recordings == [f"youtube-{VIDEO_ID}-c0000", f"youtube-{VIDEO_ID}-c0001"]
    assert json.loads(queue.read_text())["recordings"] == recordings


def test_capture_cuts_the_tail_of_a_stream_that_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path, chunk_minutes=2)
    state = youtube_live.load(state_path)
    state["origin"], state["baseIndex"] = 120.0, 2
    youtube_live.save(state_path, state)

    status = _capture(
        tmp_path, state_path, root, queue, checkout, monkeypatch, mid="200", end="200", merge="0"
    )

    state = youtube_live.load(state_path)
    assert status == "finished"
    # The last window of a finished stream can never complete, so what it holds is cut.
    assert [(row["index"], row["start"], row["end"]) for row in _chunks(state)] == [
        (2, 120.0, 200.0)
    ]


def test_capture_cuts_the_merged_file_after_the_stream_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path, chunk_minutes=2)
    state = youtube_live.load(state_path)
    state["origin"], state["baseIndex"] = 0.0, 0
    youtube_live.save(state_path, state)

    status = _capture(tmp_path, state_path, root, queue, checkout, monkeypatch, mid="180")

    state = youtube_live.load(state_path)
    assert status == "finished"
    assert [(row["index"], row["start"], row["end"]) for row in _chunks(state)] == [(0, 0.0, 120.0)]


def test_capture_waits_until_a_requested_offset_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path, chunk_minutes=2)
    state = youtube_live.load(state_path)
    state["backSeconds"] = 600.0
    youtube_live.save(state_path, state)

    # The capture never holds the requested ten minutes plus a whole chunk, so nothing is cut.
    status = _capture(tmp_path, state_path, root, queue, checkout, monkeypatch, mid="130")

    state = youtube_live.load(state_path)
    assert status == "finished"
    assert state["chunks"] == []
    assert state["origin"] is None


def test_capture_returns_a_stopped_status_without_fetching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path)
    assert youtube_live.control(state_path, "pause") == "paused"

    assert _capture(tmp_path, state_path, root, queue, checkout, monkeypatch) == "paused"


def test_cut_reencodes_a_picture_the_players_cannot_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEC", "vp9")
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    available = tmp_path / "available.txt"
    available.write_text("60", encoding="utf-8")
    monkeypatch.setenv("AVAILABLE_FILE", str(available))
    out = tmp_path / "chunk-0000.mp4"

    youtube_live.cut(
        _tool(tmp_path / "ffmpeg", FFMPEG),
        _tool(tmp_path / "ffprobe", FFPROBE),
        video=tmp_path / "spool.v.mp4",
        audio=tmp_path / "spool.a.mp4",
        window=youtube_live.Window(0, 0.0, 60.0),
        out=out,
    )

    assert out.is_file()
    log = (tmp_path / "argv.log").read_text(encoding="utf-8")
    assert "libx264" in log and "copy" in log
    # The re-encode writes into a name the MP4 muxer recognises, then replaces the copy.
    assert not out.with_name(f".{out.name}.cut.mp4").exists()


def test_cut_reports_a_failed_cut(tmp_path: Path) -> None:
    available = tmp_path / "available.txt"
    available.write_text("60", encoding="utf-8")
    with pytest.raises(ReplayError, match="Cutting chunk 0 failed"):
        youtube_live.cut(
            _tool(tmp_path / "ffmpeg", "exit 1\n"),
            _tool(tmp_path / "ffprobe", FFPROBE),
            video=tmp_path / "spool.v.mp4",
            audio=tmp_path / "spool.a.mp4",
            window=youtube_live.Window(0, 0.0, 60.0),
            out=tmp_path / "chunk-0000.mp4",
        )


def test_cut_reports_a_failed_reencode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEC", "vp9")
    available = tmp_path / "available.txt"
    available.write_text("60", encoding="utf-8")
    monkeypatch.setenv("AVAILABLE_FILE", str(available))
    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    # The copy succeeds; the re-encode that follows it is what fails.
    second = """\
printf '%s\\n' "$*" >> "$ARGV_LOG"
if [ "$(wc -l < "$ARGV_LOG")" -gt 1 ]; then exit 1; fi
for arg in "$@"; do last="$arg"; done
printf 'x' > "$last"
"""

    with pytest.raises(ReplayError, match="Re-encoding chunk 0 failed"):
        youtube_live.cut(
            _tool(tmp_path / "ffmpeg", second),
            _tool(tmp_path / "ffprobe", FFPROBE),
            video=tmp_path / "spool.v.mp4",
            audio=tmp_path / "spool.a.mp4",
            window=youtube_live.Window(0, 0.0, 60.0),
            out=tmp_path / "chunk-0000.mp4",
        )


def test_roles_reports_none_until_both_streams_are_readable(tmp_path: Path) -> None:
    found = {
        "f299": tmp_path / "spool.299+140.f299.mp4",
        "f140": tmp_path / "spool.299+140.f140.mp4",
    }
    assert youtube_live.roles(_tool(tmp_path / "ffprobe", "exit 1\n"), found) is None

    audio_only = """\
printf '%s' '{"streams": [{"codec_type": "audio"}]}'
"""
    assert youtube_live.roles(_tool(tmp_path / "ffprobe", audio_only), found) is None


def test_roles_names_the_picture_and_the_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    available = tmp_path / "available.txt"
    available.write_text("60", encoding="utf-8")
    monkeypatch.setenv("AVAILABLE_FILE", str(available))
    found = {
        "f299": tmp_path / "spool.299+140.f299.mp4",
        "f140": tmp_path / "spool.299+140.f140.mp4",
    }

    assert youtube_live.roles(_tool(tmp_path / "ffprobe", FFPROBE), found) == ("f299", "f140")


def test_duration_reports_zero_for_a_file_it_cannot_read(tmp_path: Path) -> None:
    assert youtube_live.duration(_tool(tmp_path / "ffprobe", "exit 1\n"), tmp_path / "a") == 0.0
    unknown = """\
printf '%s' '{"format": {"duration": "N/A"}}'
"""
    assert youtube_live.duration(_tool(tmp_path / "ffprobe", unknown), tmp_path / "a") == 0.0


def test_merged_spool_is_the_file_the_merge_left(tmp_path: Path) -> None:
    (tmp_path / "spool.299+140.f299.mp4").write_bytes(b"")
    assert youtube_live.merged_spool(tmp_path) is None
    (tmp_path / "spool.299+140.mp4").write_bytes(b"")
    assert youtube_live.merged_spool(tmp_path) == tmp_path / "spool.299+140.mp4"


def test_manifest_reads_the_live_metadata(tmp_path: Path) -> None:
    body = """\
printf '%s' '{"id": "x", "release_timestamp": 1}'
"""
    assert youtube_live.manifest(_tool(tmp_path / "yt-dlp", body), "url")["id"] == "x"


def test_original_of_needs_exactly_one_dated_original(tmp_path: Path) -> None:
    recording = f"youtube-{VIDEO_ID}-c0000"
    with pytest.raises(ReplayError, match="its original is not under"):
        youtube_live.original_of(tmp_path, recording)
    _original(tmp_path, recording)
    assert youtube_live.original_of(tmp_path, recording).is_file()


def test_render_group_cuts_and_joins_the_covered_ranges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    root, work, out = tmp_path / "originals", tmp_path / "parts", tmp_path / "clips.mp4"
    root.mkdir()
    first, second = f"youtube-{VIDEO_ID}-c0000", f"youtube-{VIDEO_ID}-c0001"
    _original(root, first)
    _original(root, second, stamp="2026-12-04_23-15-32")
    ranges = [
        {
            "chunk": 0,
            "chunkStart": 0.0,
            "chunkEnd": 600.0,
            "start": 300.0,
            "end": 600.0,
            "original": first,
        },
        {
            "chunk": 1,
            "chunkStart": 600.0,
            "chunkEnd": 1200.0,
            "start": 600.0,
            "end": 900.0,
            "original": second,
        },
    ]
    group: dict[str, object] = {"version": 1, "ranges": ranges}

    rendered = youtube_live.render_group(
        _tool(tmp_path / "ffmpeg", FFMPEG), group, root=root, out=out, work=work
    )

    assert rendered == out and out.is_file()
    # The parts and their listing are scratch: only the joined clip is left behind.
    assert sorted(path.name for path in work.iterdir()) == []


def test_render_group_refuses_a_group_with_no_range(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="covers no acquired chunk"):
        youtube_live.render_group(
            _tool(tmp_path / "ffmpeg", FFMPEG),
            {"version": 1, "ranges": []},
            root=tmp_path,
            out=tmp_path / "o.mp4",
            work=tmp_path / "w",
        )


def test_render_group_reports_a_failed_cut_or_join(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "originals"
    root.mkdir()
    recording = f"youtube-{VIDEO_ID}-c0000"
    _original(root, recording)
    ranges = [
        {
            "chunk": 0,
            "chunkStart": 0.0,
            "chunkEnd": 600.0,
            "start": 0.0,
            "end": 600.0,
            "original": recording,
        }
    ]
    group: dict[str, object] = {"version": 1, "ranges": ranges}
    with pytest.raises(ReplayError, match=f"Cutting {recording} failed"):
        youtube_live.render_group(
            _tool(tmp_path / "ffmpeg", "exit 1\n"),
            group,
            root=root,
            out=tmp_path / "o.mp4",
            work=tmp_path / "w",
        )

    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    second = """\
printf '%s\\n' "$*" >> "$ARGV_LOG"
if [ "$(wc -l < "$ARGV_LOG")" -gt 1 ]; then exit 1; fi
for arg in "$@"; do last="$arg"; done
printf 'x' > "$last"
"""
    with pytest.raises(ReplayError, match="Joining the clip failed"):
        youtube_live.render_group(
            _tool(tmp_path / "ffmpeg", second),
            group,
            root=root,
            out=tmp_path / "o.mp4",
            work=tmp_path / "w2",
        )


def test_upload_chunks_puts_each_acquired_original_once(tmp_path: Path) -> None:
    state_path, root, _, _ = _paths(tmp_path)
    recording = f"youtube-{VIDEO_ID}-c0000"
    _original(root, recording)
    state = youtube_live.load(state_path)
    state["chunks"] = [
        {"index": 0, "start": 0.0, "end": 60.0, "state": "acquired", "original": recording},
        {"index": 1, "start": 60.0, "end": 120.0, "state": "pending", "original": None},
    ]
    youtube_live.save(state_path, state)
    calls: list[list[str]] = []

    def put(argv: Sequence[str]) -> int:
        calls.append(list(argv))
        return 0

    keys = youtube_live.upload_chunks(state_path, bucket="b", root=root, runner=put)

    assert keys == [f"live/{VIDEO_ID}/{recording}.mp4"]
    assert calls[0][:4] == ["cf", "r2", "objects", "put"]
    rows = youtube_live.load(state_path)["chunks"]
    assert isinstance(rows, list) and rows[0]["uploaded"] is True
    # An uploaded chunk is not put again.
    assert youtube_live.upload_chunks(state_path, bucket="b", root=root, runner=put) == []


def test_upload_chunks_reports_a_failed_put(tmp_path: Path) -> None:
    state_path, root, _, _ = _paths(tmp_path)
    recording = f"youtube-{VIDEO_ID}-c0000"
    _original(root, recording)
    state = youtube_live.load(state_path)
    state["chunks"] = [
        {"index": 0, "start": 0.0, "end": 60.0, "state": "acquired", "original": recording}
    ]
    youtube_live.save(state_path, state)

    with pytest.raises(ReplayError, match="Upload failed for live/"):
        youtube_live.upload_chunks(state_path, bucket="b", root=root, runner=lambda argv: 1)


def test_publish_reuses_a_recording_a_restart_already_cut(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "src" / "replay").mkdir(parents=True)
    root, queue = tmp_path / "originals", tmp_path / "queue.json"
    root.mkdir()
    queue.write_text(json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": []}))
    window = youtube_live.Window(0, 0.0, 600.0)
    state: dict[str, object] = {"videoId": VIDEO_ID}
    first, second = tmp_path / "chunk-0000.mp4", tmp_path / "again.mp4"
    first.write_bytes(b"\x00" * 16)
    second.write_bytes(b"\x00" * 16)

    recording = youtube_live.publish(
        state, window, first, metadata=METADATA, root=root, queue=queue, checkout=checkout
    )
    again = youtube_live.publish(
        state, window, second, metadata=METADATA, root=root, queue=queue, checkout=checkout
    )

    assert again == recording
    # The window is already published: the second cut is dropped, not published twice.
    assert second.is_file() is False
    assert len(list(root.iterdir())) == 1
    assert json.loads(queue.read_text())["recordings"] == [recording]


def test_publish_copies_when_the_originals_sit_on_another_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "src" / "replay").mkdir(parents=True)
    root, queue = tmp_path / "originals", tmp_path / "queue.json"
    root.mkdir()
    queue.write_text(json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": []}))
    media = tmp_path / "chunk-0000.mp4"
    media.write_bytes(b"\x00" * 16)
    real = os.replace

    raised = False

    def replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        # Only the direct move of the cut crosses volumes; the staged copy then lands on root.
        nonlocal raised
        name = Path(target).name
        if not raised and name.endswith(".mp4") and not name.startswith("."):
            raised = True
            raise OSError(errno.EXDEV, "cross-device link")
        real(source, target)

    monkeypatch.setattr(os, "replace", replace)

    recording = youtube_live.publish(
        {"videoId": VIDEO_ID},
        youtube_live.Window(0, 0.0, 600.0),
        media,
        metadata=METADATA,
        root=root,
        queue=queue,
        checkout=checkout,
    )

    original = youtube_live.original_of(root, recording)
    assert original.read_bytes() == b"\x00" * 16 and media.is_file() is False
    assert sorted(path.name for path in original.parent.iterdir()) == sorted(
        [original.name, "publication.json", "channel.json"]
    )


def test_run_reports_the_exit_code(tmp_path: Path) -> None:
    assert youtube_live._run([str(_tool(tmp_path / "tool", "exit 3\n"))]) == 3


def test_register_refuses_a_back_offset_outside_a_day(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="back offset"):
        youtube_live.register(
            f"https://youtu.be/{VIDEO_ID}",
            work=tmp_path,
            queue=tmp_path / "queue.json",
            back_minutes=24 * 60 + 1,
        )


def test_stamp_of_needs_the_streams_release_time() -> None:
    with pytest.raises(ReplayError, match="release time"):
        youtube_live.stamp_of({"id": VIDEO_ID}, 0.0)
    with pytest.raises(ReplayError, match="release time"):
        youtube_live.stamp_of({"release_timestamp": True}, 0.0)


def test_publish_reports_an_error_other_than_a_cross_volume_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    (checkout / "src" / "replay").mkdir(parents=True)
    root, queue = tmp_path / "originals", tmp_path / "queue.json"
    root.mkdir()
    queue.write_text(json.dumps({"version": 1, "slots": 1, "paused": False, "recordings": []}))
    media = tmp_path / "chunk-0000.mp4"
    media.write_bytes(b"\x00" * 16)

    def replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        raise OSError(errno.EACCES, "permission denied")

    monkeypatch.setattr(os, "replace", replace)

    with pytest.raises(OSError):
        youtube_live.publish(
            {"videoId": VIDEO_ID},
            youtube_live.Window(0, 0.0, 600.0),
            media,
            metadata=METADATA,
            root=root,
            queue=queue,
            checkout=checkout,
        )


def test_capture_waits_while_the_roles_are_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path)
    # Both spools read as sound, so no chunk can be cut from them.
    both_audio = """\
printf '%s' '{"streams": [{"codec_type": "audio"}]}'
"""

    status = _capture(
        tmp_path, state_path, root, queue, checkout, monkeypatch, delay="0.3",
        probe_body=both_audio,
    )  # fmt: skip

    state = youtube_live.load(state_path)
    assert status == "finished" and state["chunks"] == []


def test_capture_cuts_whole_windows_from_the_merged_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path, chunk_minutes=2)
    state = youtube_live.load(state_path)
    state["origin"], state["baseIndex"] = 0.0, 0
    youtube_live.save(state_path, state)

    status = _capture(
        tmp_path, state_path, root, queue, checkout, monkeypatch, mid="250", end="250",
        delay="0.3", spools="0",
    )  # fmt: skip

    state = youtube_live.load(state_path)
    assert status == "finished"
    assert [(row["index"], row["start"], row["end"]) for row in _chunks(state)] == [
        (0, 0.0, 120.0),
        (1, 120.0, 240.0),
    ]


def test_capture_stops_and_terminates_the_fetch_when_it_is_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, queue, checkout = _paths(tmp_path)
    real, calls = youtube_live.load, []

    def load(path: Path) -> dict[str, object]:
        state = real(path)
        calls.append(1)
        if len(calls) > 3:
            state["status"] = "paused"
        return state

    monkeypatch.setattr(youtube_live, "load", load)

    # The control switch is read inside the loop, so a pause stops a running fetch.
    assert _capture(tmp_path, state_path, root, queue, checkout, monkeypatch, delay="2") == "paused"


def test_main_registers_reports_and_controls_a_capture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    work, root, queue = tmp_path / "work", tmp_path / "root", tmp_path / "queue.json"
    common = ["--work", str(work), "--root", str(root), "--queue", str(queue)]

    assert youtube_live.main([*common, "register", f"https://youtu.be/{VIDEO_ID}"]) == 0
    state_path = work / VIDEO_ID / "live.json"
    capsys.readouterr()
    assert youtube_live.main([*common, "status", str(state_path)]) == 0
    assert json.loads(capsys.readouterr().out)["videoId"] == VIDEO_ID
    # One action covers the capture and the queue its chunks were published to.
    assert youtube_live.main([*common, "pause", str(state_path)]) == 0
    assert youtube_live.load(state_path)["status"] == "paused"
    assert youtube_live.main([*common, "resume", str(state_path)]) == 0
    assert youtube_live.load(state_path)["status"] == "running"


def test_main_writes_a_clip_group_and_renders_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path, root, _, _ = _paths(tmp_path)
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    recording = f"youtube-{VIDEO_ID}-c0000"
    _original(root, recording)
    state = youtube_live.load(state_path)
    state["chunks"] = [
        {"index": 0, "start": 0.0, "end": 600.0, "state": "acquired", "original": recording}
    ]
    youtube_live.save(state_path, state)
    args = [
        "--root", str(root), "--ffmpeg", str(_tool(tmp_path / "ffmpeg", FFMPEG)),
        "clips", str(state_path), "--from", "0", "--to", "5", "--render",
    ]  # fmt: skip

    assert youtube_live.main(args) == 0
    assert (state_path.parent / "clips.clips.json").is_file()
    assert (state_path.parent / "clips.mp4").is_file()


def test_main_uploads_and_watches_until_the_capture_ends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_path, root, _, _ = _paths(tmp_path)
    state = youtube_live.load(state_path)
    state["status"] = "finished"
    youtube_live.save(state_path, state)

    assert (
        youtube_live.main(
            ["--root", str(root), "upload", str(state_path), "--bucket", "b", "--watch"]
        )  # fmt: skip
        == 0
    )
    assert capsys.readouterr().out.strip() == ""


def test_main_reports_a_missing_capture_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert youtube_live.main(["status", str(tmp_path / "missing.json")]) == 1
    assert "missing.json" in capsys.readouterr().err


def test_the_capture_reaches_its_entry_point_as_a_module() -> None:
    checkout = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(checkout / "src"))
    done = subprocess.run(
        [sys.executable, "-m", "replay.youtube_live", "--help"],
        capture_output=True,
        text=True,
        env=env,
        cwd=checkout,
    )

    assert done.returncode == 0
    assert "capture" in done.stdout
