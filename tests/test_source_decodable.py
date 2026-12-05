"""VP9/Opus sources get a natively decodable copy; frame PTS and audio samples are kept."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from replay import source_decodable as decodable
from replay.core import ReplayError
from replay.source_lead_in import sha256, video_pts


def movie(tmp_path: Path, video: str, audio: str) -> Path:
    """A 1 s 64x96 picture with a 1 s tone in the given codecs."""
    output = tmp_path / "2026-10-21_07-30-17_JST_youtube-Eg9-gl3Z954.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=30:d=1",
         "-f", "lavfi", "-i", "sine=duration=1:sample_rate=48000", "-c:v", video,
         "-pix_fmt", "yuv420p", "-c:a", audio, str(output)],
        check=True,
    )  # fmt: skip
    return output


def pcm(path: Path) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip


def test_a_decodable_source_is_used_as_is(tmp_path: Path) -> None:
    source = movie(tmp_path, "libx264", "aac")
    store = tmp_path / "store"
    assert decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe") == source
    assert store.exists() is False


def test_vp9_and_opus_are_reencoded_keeping_every_pts_and_the_audio(tmp_path: Path) -> None:
    source = movie(tmp_path, "libvpx-vp9", "libopus")
    store = tmp_path / "store"
    output = decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert output == store / "2026-10-21_07-30-17_JST_youtube-Eg9-gl3Z954.mp4"
    video, audio = decodable.streams(output, "ffprobe")
    assert (video["codec_name"], audio["codec_name"]) == ("hevc", "alac")
    assert video_pts(output, "ffprobe") == video_pts(source, "ffprobe")
    original = np.frombuffer(pcm(source), dtype="<i2").astype(np.int32)
    copied = np.frombuffer(pcm(output), dtype="<i2").astype(np.int32)
    assert copied.shape == original.shape
    assert int(np.abs(copied - original).max()) <= 1
    receipt = json.loads((store / "decodable.json").read_text(encoding="utf-8"))
    assert receipt["sourceCodecs"] == ["vp9", "opus"]
    assert receipt["outputCodecs"] == ["hevc", "alac"]
    assert receipt["outputSHA256"] == sha256(output)
    again = decodable.prepared(source, store, ffmpeg="/missing", ffprobe="ffprobe")
    assert again == output
    output.unlink()
    rebuilt = decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert rebuilt == output and output.is_file()
    output.write_bytes(b"changed")
    with pytest.raises(ReplayError, match="no longer matches"):
        decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_only_the_undecodable_stream_is_reencoded(tmp_path: Path) -> None:
    source = movie(tmp_path, "libx264", "libopus")
    output = decodable.prepared(source, tmp_path / "store", ffmpeg="ffmpeg", ffprobe="ffprobe")
    video, audio = decodable.streams(output, "ffprobe")
    assert (video["codec_name"], audio["codec_name"]) == ("h264", "alac")


def test_the_source_directory_and_bad_copies_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path, "libvpx-vp9", "libopus")
    with pytest.raises(ReplayError, match="apart from its source"):
        decodable.prepared(source, tmp_path, ffmpeg="ffmpeg", ffprobe="ffprobe")
    real = decodable.streams
    monkeypatch.setattr(
        decodable,
        "streams",
        lambda path, ffprobe: (
            ({"codec_name": "vp9"}, {"codec_name": "opus"})
            if path.name.startswith("partial-")
            else real(path, ffprobe)
        ),
    )
    with pytest.raises(ReplayError, match="not in decodable codecs"):
        decodable.prepared(source, tmp_path / "a", ffmpeg="ffmpeg", ffprobe="ffprobe")
    monkeypatch.setattr(decodable, "streams", real)
    monkeypatch.setattr(
        decodable,
        "video_pts",
        lambda path, ffprobe: [1] if path.name.startswith("partial-") else [0],
    )
    with pytest.raises(ReplayError, match="moved a source frame"):
        decodable.prepared(source, tmp_path / "b", ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_a_copy_that_moved_a_frame_is_encoded_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path, "libvpx-vp9", "libopus")
    real = video_pts
    copies = []

    def counted(path: Path, ffprobe: str) -> list[int]:
        if path.name.startswith("partial-"):
            copies.append(path.name)
            return [1] if len(copies) == 1 else real(path, ffprobe)
        return real(path, ffprobe)

    monkeypatch.setattr(decodable, "video_pts", counted)
    output = decodable.prepared(source, tmp_path / "store", ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert output.is_file() and len(copies) == 2


def test_a_source_without_one_video_and_one_audio_stream_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, '{"streams": []}', ""),
    )
    with pytest.raises(ReplayError, match="one video and one audio stream"):
        decodable.streams(tmp_path / "x.mp4", "ffprobe")


def spliced(tmp_path: Path, lost: str = "41,53") -> Path:
    """4 s of H.264 with B frames whose packets 41-53 (inside a GOP) were lost, as in a live
    splice: the software decoder then emits a frame out of presentation order."""
    full = tmp_path / "full.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=30:d=4",
         "-f", "lavfi", "-i", "sine=duration=4:sample_rate=48000", "-c:v", "libx264",
         "-x264-params", "bframes=3:b-adapt=0:b-pyramid=none:scenecut=0", "-g", "60",
         "-pix_fmt", "yuv420p", "-c:a", "aac", str(full)],
        check=True,
    )  # fmt: skip
    output = tmp_path / "2026-10-27_18-30-29_JST_replay-1.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(full), "-c", "copy", "-bsf:v",
         f"noise=drop='between(n,{lost})'", str(output)],
        check=True,
    )  # fmt: skip
    return output


def test_a_spliced_source_is_reencoded_keeping_only_frames_decoded_in_order(
    tmp_path: Path,
) -> None:
    source = spliced(tmp_path)
    decoded = decodable.decoded_pts(source, "ffprobe")
    assert any(later <= earlier for earlier, later in zip(decoded, decoded[1:], strict=False))
    assert decodable.splices(source, "ffprobe") == [27136]
    store = tmp_path / "store"
    output = decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe")
    assert output == store / source.name
    kept = decodable.decoded_pts(output, "ffprobe")
    assert kept == video_pts(output, "ffprobe")
    assert all(later > earlier for earlier, later in zip(kept, kept[1:], strict=False))
    receipt = json.loads((store / "decodable.json").read_text(encoding="utf-8"))
    assert receipt["splices"] == [27136]
    changed = sorted(set(video_pts(source, "ffprobe")) - set(kept))
    assert set(receipt["droppedPts"]) <= set(changed)
    assert receipt["restampedPts"] == sorted(set(kept) - set(video_pts(source, "ffprobe")))
    assert receipt["maxNudgeTicks"] >= 0
    assert decodable.hardware_pts(output, "ffmpeg") == kept
    assert receipt["outputCodecs"] == ["hevc", "aac"]
    assert decodable.prepared(source, store, ffmpeg="/missing", ffprobe="ffprobe") == output


def test_a_repair_that_loses_too_much_or_decodes_otherwise_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = spliced(tmp_path)
    # No allowance at all: the one frame the repair loses is over the limit.
    monkeypatch.setattr(decodable, "DROPS_PER_SPLICE", 0)
    monkeypatch.setattr(decodable, "MAX_CHANGED_SHARE", 0.0)
    with pytest.raises(ReplayError, match="would lose"):
        decodable.prepared(source, tmp_path / "store", ffmpeg="ffmpeg", ffprobe="ffprobe")
    monkeypatch.setattr(decodable, "hardware_pts", lambda _movie, _ffmpeg: [2, 1])
    with pytest.raises(ReplayError, match="does not decode its frames in order"):
        decodable.prepared(source, tmp_path / "store2", ffmpeg="ffmpeg", ffprobe="ffprobe")


def test_a_nudged_timeline_is_accepted_and_a_jump_or_a_wholesale_move_is_refused() -> None:
    source = [0, 3000, 6000, 9000]
    assert decodable.changed_pts(source, [0, 3000, 6000, 9060], 8) == {
        "droppedPts": [],
        "restampedPts": [9060],
        "maxNudgeTicks": 60,
    }
    assert decodable.changed_pts(source, source, 8) == {"droppedPts": [], "restampedPts": []}
    assert decodable.frame_ticks([]) == 1
    with pytest.raises(ReplayError, match="would lose"):
        decodable.changed_pts(source, [0, 9000], 0)
    with pytest.raises(ReplayError, match="re-stamp"):
        decodable.changed_pts(source, [0, 3000, 6000, 30000], 8)
    many = [index * 3000 for index in range(100)]
    with pytest.raises(ReplayError, match="re-stamp"):
        decodable.changed_pts(
            many, [pts + 60 if index < 3 else pts for index, pts in enumerate(many)], 8
        )


def test_a_source_with_one_packet_has_no_splice(tmp_path: Path) -> None:
    source = tmp_path / "one.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x96:rate=30:d=0.034",
         "-frames:v", "1", "-c:v", "libx264", str(source)],
        check=True,
    )  # fmt: skip
    assert decodable.splices(source, "ffprobe") == []


def test_a_splice_that_decodes_in_order_keeps_the_source_and_is_checked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = spliced(tmp_path, "0,0")
    store = tmp_path / "store"
    monkeypatch.setattr(decodable, "splices", lambda _source, _ffprobe: [512])
    assert decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe") == source
    assert json.loads((store / "splice-check.json").read_text(encoding="utf-8"))["splices"] == [512]

    def decoded(_movie: Path, _ffprobe: str) -> list[int]:
        raise AssertionError("a checked source is not decoded again")

    monkeypatch.setattr(decodable, "decoded_pts", decoded)
    assert decodable.prepared(source, store, ffmpeg="ffmpeg", ffprobe="ffprobe") == source
