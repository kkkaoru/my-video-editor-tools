"""A fixed overlay is learned from the scene changing under it and filled segment by segment;
recorded segments are not filled again, and every other pixel is kept."""

import json
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from numpy.typing import NDArray

from replay import gpu_lease, subtitle_sttn
from replay import source_comment_clean as comments
from replay import source_overlay_clean as clean
from replay.core import ReplayError
from replay.source_lead_in import sha256, video_pts

WIDTH, HEIGHT = 216, 384
PURPLE = (255, 0, 170)
BOX = (8, 40, 200, 36)
STTN: dict[str, object] = {"directory": "/sttn", "checkpointSHA256": "c" * 64,
                           "architectureSHA256": "a" * 64}  # fmt: skip


class Flat:
    """A stand-in STTN tiler predicting one flat grey."""

    def tile(
        self,
        frames: NDArray[np.uint8],
        masks: NDArray[np.uint8],
        rows: slice,
        needed: NDArray[np.bool_] | None = None,
    ) -> NDArray[np.float32]:
        return np.full((len(frames), rows.stop - rows.start, frames.shape[2], 3), 40, np.float32)


def scene(index: int, *, bars: bool = True, moved: bool = False) -> NDArray[np.uint8]:
    """A frame every pixel of which changes from one frame to the next: a triangle wave sliding
    sideways (the same down each column, no edge for the encoder to ring at), with two purple bars
    (the overlay) from frame 5 on; `moved` shows them 60 rows lower in frames 2-3 and 240 rows
    lower in frame 4, farther than one band of the fill holds."""
    ramp = (255 - np.abs((np.arange(WIDTH) * 4 + index * 37) % 510 - 255)).astype(np.uint8)
    frame = np.empty((HEIGHT, WIDTH, 3), np.uint8)
    frame[..., 0], frame[..., 1], frame[..., 2] = ramp, 255 - ramp, 128
    if bars and index >= 5:
        cv2.rectangle(frame, (16, 48), (199, 53), PURPLE, -1)
        cv2.rectangle(frame, (16, 62), (199, 67), PURPLE, -1)
    if bars and moved and 2 <= index < 5:
        lower = 60 if index < 4 else 240
        cv2.rectangle(frame, (16, 48 + lower), (199, 53 + lower), PURPLE, -1)
        cv2.rectangle(frame, (16, 62 + lower), (199, 67 + lower), PURPLE, -1)
    return frame


def movie(tmp_path: Path, *, moved: bool = False) -> Path:
    """2 s of `scene` (59 frames: the tone ends the movie) at frame steps 528/544/16000."""
    directory = tmp_path / "decodable"
    directory.mkdir()
    output = directory / "2026-10-25_11-00-00_JST_youtube-x.mp4"
    frames = b"".join(scene(index, moved=moved).tobytes() for index in range(60))
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pixel_format", "bgr24",
         "-video_size", f"{WIDTH}x{HEIGHT}", "-framerate", "30", "-i", "pipe:0",
         "-f", "lavfi", "-i", "sine=duration=2:sample_rate=48000",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
                "settb=1/16000,setpts='16*round(N*100/3)'",
         "-fps_mode", "passthrough", "-enc_time_base", "1/16000", "-video_track_timescale",
         "16000", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
         "-color_primaries", "bt709", "-color_trc", "bt709", "-c:a", "aac", "-shortest",
         str(output)],
        input=frames, check=True,
    )  # fmt: skip
    return output


def decoded(path: Path) -> NDArray[np.int16]:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf",
         "scale=in_color_matrix=bt709:flags=accurate_rnd+full_chroma_int+full_chroma_inp,"
         "format=bgr24", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return np.frombuffer(raw, np.uint8).reshape(-1, HEIGHT, WIDTH, 3).astype(np.int16)


def audio_packets(path: Path) -> list[str]:
    """Each audio packet's pts, duration and size, then the codec."""
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_name:packet=pts,duration,size", "-of", "csv=p=0", str(path)],
        capture_output=True, check=True, text=True,
    ).stdout.split()  # fmt: skip


def learned_band(source: Path, monkeypatch: pytest.MonkeyPatch) -> clean.Band:
    monkeypatch.setattr(clean, "SAMPLES", 12)
    return clean.band_of(clean.learned(source, [BOX], (HEIGHT, WIDTH), 2.0, ffmpeg="ffmpeg"))


@contextmanager
def counted(events: list[str]) -> Iterator[None]:
    events.append("lease")
    yield


def test_the_copy_lives_beside_the_delivery_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(storage_root=tmp_path / "deliveries/youtube-x")
    monkeypatch.setattr(clean, "load_config", lambda _root: config)
    found = clean.location(tmp_path / "youtube-x", tmp_path / "v/a.mp4")
    assert found == tmp_path / "deliveries/source-overlay-clean/youtube-x/a.mp4"
    config.storage_root = None
    with pytest.raises(ReplayError, match="no bound storage"):
        clean.location(tmp_path / "youtube-x", tmp_path / "v/a.mp4")


def test_the_overlay_is_the_pixels_that_stay_while_the_scene_changes() -> None:
    crops = np.zeros((10, 2, 3, 3), np.uint8)
    crops[:] = (np.arange(10) * 40 % 256).astype(np.uint8)[:, None, None, None]
    crops[1:, 0, 1] = PURPLE  # shown in 9 of the 10 samples
    crops[5:, 1, 2] = PURPLE  # shown in only half of them
    pixels, medians = clean.overlay_pixels(crops, (0, 0, 3, 2))
    assert pixels.tolist() == [[False, True, False], [False, False, False]]
    assert medians[0, 1].tolist() == [255, 0, 170]


def test_a_box_whose_scene_never_changes_or_that_holds_no_overlay_is_refused() -> None:
    still = np.full((10, 2, 3, 3), 90, np.uint8)
    with pytest.raises(ReplayError, match=r"box \[4, 6, 3, 2\] never changes"):
        clean.overlay_pixels(still, (4, 6, 3, 2))
    moving = (np.arange(10) * 40 % 256).astype(np.uint8)[:, None, None, None]
    with pytest.raises(ReplayError, match=r"No fixed overlay stays in the box \[4, 6, 3, 2\]"):
        clean.overlay_pixels(np.broadcast_to(moving, (10, 2, 3, 3)).copy(), (4, 6, 3, 2))


def test_the_band_holds_the_overlay_with_context_on_even_rows() -> None:
    pixels = np.zeros((384, 216), bool)
    pixels[49:67, 16:200] = True
    band = clean.band_of(clean.Overlay(pixels, np.zeros((384, 216, 3), np.uint8)))
    assert (band.top, band.bottom) == (24, 92)
    assert band.pixels.shape == (68, 216)
    assert bool(band.mask[23:45, 14:202].all())
    assert not band.mask[22].any()
    assert not band.mask[:, 13].any()
    assert bool(band.changed[20:48, 11:205].all())
    assert not band.changed[19].any()
    assert band.medians.shape == (18 * 184, 3)


def test_a_frame_shows_the_overlay_when_nearly_all_of_its_pixels_match() -> None:
    pixels = np.zeros((2, 10), bool)
    pixels[0] = True
    medians = np.zeros((2, 10, 3), np.uint8)
    medians[0] = PURPLE
    band = clean.band_of(clean.Overlay(pixels, medians))
    rows = np.zeros((2, 10, 3), np.uint8)
    rows[0, :9] = PURPLE
    assert clean.showing(rows, band) is True
    rows[0, 8] = (0, 0, 0)
    assert clean.showing(rows, band) is False


def test_the_overlay_is_learned_from_frames_spread_over_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    monkeypatch.setattr(clean, "SAMPLES", 12)
    overlay = clean.learned(source, [BOX], (HEIGHT, WIDTH), 2.0, ffmpeg="ffmpeg")
    # The bars' insides; their chroma-subsampled edges vary with the scene and MARGIN covers them.
    assert overlay.pixels[50:53, 18:197].all()
    assert overlay.pixels[64:67, 18:197].all()
    assert not overlay.pixels[55:61].any()
    assert not overlay.pixels[:47].any()
    assert not overlay.pixels[69:].any()
    assert np.abs(overlay.medians[50, 100].astype(int) - PURPLE).max() <= 6
    with pytest.raises(ReplayError, match="reaches outside the frame"):
        clean.learned(source, [(8, 40, 210, 36)], (HEIGHT, WIDTH), 2.0, ffmpeg="ffmpeg")
    with pytest.raises(ReplayError, match="No frame decoded at 0.083 s"):
        clean.learned(source, [BOX], (HEIGHT, WIDTH + 2), 2.0, ffmpeg="ffmpeg")


def test_the_evidence_is_learned_once_and_again_only_for_other_boxes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    monkeypatch.setattr(clean, "SAMPLES", 12)
    work = tmp_path / "work"
    work.mkdir()
    first, digest = clean.evidence_of(source, [BOX], (HEIGHT, WIDTH), 2.0, work, "s",
                                      ffmpeg="ffmpeg")  # fmt: skip
    again, same = clean.evidence_of(source, [BOX], (HEIGHT, WIDTH), 2.0, work, "s",
                                    ffmpeg="/missing")  # fmt: skip
    assert (same, again.pixels.tolist()) == (digest, first.pixels.tolist())
    assert json.loads((work / "learned.json").read_text(encoding="utf-8"))["boxes"] == [
        [8, 40, 200, 36]]  # fmt: skip
    other, changed = clean.evidence_of(source, [(8, 56, 200, 20)], (HEIGHT, WIDTH), 2.0, work, "s",
                                       ffmpeg="ffmpeg")  # fmt: skip
    assert changed == sha256(work / "overlays.npz")
    assert not other.pixels[50].any()
    assert bool(other.pixels[65].any())


def test_recorded_segments_are_skipped_and_stale_ones_filled_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    band = learned_band(source, monkeypatch)
    events: list[str] = []
    monkeypatch.setattr(gpu_lease, "lease", lambda _root, _id: counted(events))
    monkeypatch.setattr(clean, "CHUNK", 5)
    monkeypatch.setattr(clean, "SEGMENT", 20)
    work = tmp_path / "work"
    work.mkdir()
    base: dict[str, object] = {"sourceSHA256": "s", "evidenceSHA256": "e"}

    def fill(ffmpeg: str = "ffmpeg") -> list[bool]:
        return clean.filled_segments(
            source, band, Flat, shape=(HEIGHT, WIDTH), frames=59, rate=Fraction(30),
            directory=work, base=base, ffmpeg=ffmpeg, lease="youtube-x",
        )  # fmt: skip

    shown = fill()
    # The first chunk (frames 0-4) shows no overlay and holds no lease; every other chunk does.
    assert (shown, len(events)) == ([False] * 5 + [True] * 54, 11)
    segment = json.loads((work / "segments/segment-00001.json").read_text(encoding="utf-8"))
    assert (segment["index"], segment["start"], segment["stop"]) == (1, 20, 40)
    assert segment["bandSHA256"] == sha256(work / "segments/segment-00001.mp4")
    (work / "segments/segment-00001.json").unlink()
    stale = work / "segments/segment-00002.json"
    stale.write_text(stale.read_text(encoding="utf-8").replace('"e"', '"other"'), encoding="utf-8")
    events.clear()
    assert fill() == shown
    assert len(events) == 8  # segments 1 and 2 again, four chunks each
    events.clear()
    assert fill(ffmpeg="/missing") == shown  # every segment recorded: nothing is decoded
    assert events == []


def test_a_source_shorter_than_its_probe_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    band = learned_band(source, monkeypatch)
    monkeypatch.setattr(gpu_lease, "lease", lambda _root, _id: counted([]))
    monkeypatch.setattr(clean, "SEGMENT", 30)
    with pytest.raises(ReplayError, match="youtube-x.mp4 ended before its last frame was read"):
        clean.filled_segments(
            source, band, Flat, shape=(HEIGHT, WIDTH), frames=60, rate=Fraction(30),
            directory=tmp_path, base={}, ffmpeg="ffmpeg", lease="x",
        )  # fmt: skip


def test_a_source_longer_than_its_probe_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    band = learned_band(source, monkeypatch)
    monkeypatch.setattr(gpu_lease, "lease", lambda _root, _id: counted([]))
    monkeypatch.setattr(clean, "SEGMENT", 30)
    with pytest.raises(ReplayError, match="holds more frames than its probe listed"):
        clean.filled_segments(
            source, band, Flat, shape=(HEIGHT, WIDTH), frames=58, rate=Fraction(30),
            directory=tmp_path, base={}, ffmpeg="ffmpeg", lease="x",
        )  # fmt: skip


def test_a_band_or_copy_whose_encoder_fails_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    band = learned_band(source, monkeypatch)
    monkeypatch.setattr(gpu_lease, "lease", lambda _root, _id: counted([]))
    failing = ["sh", "-c", "cat > /dev/null; exit 3"]
    frames = comments.frames_of(comments.decoder(source, ffmpeg="ffmpeg"), (HEIGHT, WIDTH))
    with pytest.raises(ReplayError, match="A band segment was not encoded completely"):
        clean.filled_segment(frames, 59, band, Flat, source=source, width=WIDTH, encode=failing,
                             lease="x")  # fmt: skip
    monkeypatch.setattr(clean, "SEGMENT", 30)
    work = tmp_path / "work"
    work.mkdir()
    shown = clean.filled_segments(
        source, band, Flat, shape=(HEIGHT, WIDTH), frames=59, rate=Fraction(30), directory=work,
        base={}, ffmpeg="ffmpeg", lease="x",
    )  # fmt: skip
    none = clean.Palette(np.zeros((0, 3), np.int16), 1)
    with pytest.raises(ReplayError, match="The overlay-cleaned copy was not encoded completely"):
        clean.assemble(source, band, shown, shape=(HEIGHT, WIDTH), directory=work,
                       encode=failing, ffmpeg="ffmpeg", palette=none, inpainter=Flat,
                       lease="x")  # fmt: skip
    with pytest.raises(ReplayError, match="segment-00001.mp4 holds more frames than its segment"):
        clean.assemble(source, band, shown[:-1], shape=(HEIGHT, WIDTH), directory=work,
                       encode=["sh", "-c", "cat > /dev/null"], ffmpeg="ffmpeg", palette=none,
                       inpainter=Flat, lease="x")  # fmt: skip


def test_overlays_are_filled_frames_keep_their_pts_and_the_copy_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = movie(tmp_path)
    loaded: list[str] = []

    def inpainter(directory: Path, *, checkpoint_sha: str, architecture_sha: str) -> Flat:
        loaded.append(f"{directory} {checkpoint_sha[:1]} {architecture_sha[:1]}")
        return Flat()

    monkeypatch.setattr("replay.source_overlay_clean.subtitle_sttn.Inpainter", inpainter)
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "leases")
    monkeypatch.setattr(clean, "SAMPLES", 12)
    monkeypatch.setattr(clean, "CHUNK", 5)
    monkeypatch.setattr(clean, "SEGMENT", 20)
    monkeypatch.setattr(clean, "PROBES", 6)
    output = tmp_path / "clean/2026-10-25_11-00-00_JST_youtube-x.mp4"
    made = clean.prepared(
        source, output, [BOX], sttn=STTN, ffmpeg="ffmpeg", ffprobe="ffprobe", lease="youtube-x"
    )
    assert made == output
    assert loaded == ["/sttn c a"]
    assert video_pts(output, "ffprobe") == video_pts(source, "ffprobe")
    # The sound is the source's, packet for packet: every step after reads its audio from the copy.
    sound = audio_packets(output)
    assert (sound[-1], len(sound)) == ("aac", 96)
    assert sound == audio_packets(source)
    before, after = decoded(source), decoded(output)
    # Frames without the overlay only pass through the encoder again.
    unchanged = np.abs(after[:5] - before[:5])
    assert (float(unchanged.mean()), float(np.percentile(unchanged, 99))) < (1.0, 4.0)
    # The bars now continue the scene above and below them (refilled from it: the stand-in model's
    # flat grey is far from it), and before they were purple.
    scenery = np.stack([scene(index, bars=False) for index in range(5, 59)]).astype(np.int16)
    assert float(np.abs(after[5:, 50:53, 20:196] - scenery[:, 50:53, 20:196]).mean()) < 8.0
    assert float(np.abs(before[5:, 50:53, 20:196] - scenery[:, 50:53, 20:196]).mean()) > 60.0
    above, below = np.abs(after[:, :12] - before[:, :12]), np.abs(after[:, 100:] - before[:, 100:])
    assert float(np.percentile(above, 99)) <= 4.0
    assert float(np.percentile(below, 99)) <= 4.0
    receipt = json.loads((tmp_path / "clean/overlay-clean.json").read_text(encoding="utf-8"))
    assert sorted(receipt) == [
        "absent", "boxes", "codeVersion", "evidenceSHA256", "frames", "framesShowing", "moved",
        "movedSettings", "output", "outputSHA256", "palette", "settings", "source", "sourceSHA256",
        "sourceSize", "sttn",
    ]  # fmt: skip
    assert (receipt["frames"], receipt["framesShowing"], receipt["absent"]) == (59, 54, [[0, 5]])
    # The bars' purple is never in the scene, but no frame shows it out of place.
    assert (receipt["palette"], receipt["moved"]) == ([[255, 0, 176]], [])
    assert receipt["movedSettings"] == {
        "version": "overlay-moved-v3", "colours": 3, "dominant": 0.1, "rare": 0.0001,
        "probes": 6, "least": 0.05, "context": 30,
    }  # fmt: skip
    assert receipt["boxes"] == [[8, 40, 200, 36]]
    assert receipt["codeVersion"] == "overlay-clean-v1"
    assert receipt["evidenceSHA256"] == sha256(tmp_path / "clean/overlays.npz")
    assert receipt["outputSHA256"] == sha256(output)
    assert not (tmp_path / "clean/segments").exists()
    assert "Removed 6 band segment files" in capsys.readouterr().err
    again = clean.prepared(
        source, output, [BOX], sttn=STTN, ffmpeg="/missing", ffprobe="ffprobe", lease="youtube-x"
    )
    assert (again, loaded) == (output, ["/sttn c a"])
    with pytest.raises(ReplayError, match="no longer matches"):
        clean.prepared(
            source, output, [(8, 40, 200, 38)], sttn=STTN, ffmpeg="/missing", ffprobe="ffprobe",
            lease="youtube-x",
        )  # fmt: skip
    output.write_bytes(b"changed")
    with pytest.raises(ReplayError, match="no longer matches"):
        clean.prepared(
            source, output, [BOX], sttn=STTN, ffmpeg="/missing", ffprobe="ffprobe",
            lease="youtube-x",
        )  # fmt: skip


def test_the_copy_needs_its_own_directory_and_every_frame_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path)
    with pytest.raises(ReplayError, match="its own directory"):
        clean.prepared(
            source, source, [BOX], sttn=STTN, ffmpeg="ffmpeg", ffprobe="ffprobe", lease="x"
        )
    monkeypatch.setattr("replay.source_overlay_clean.subtitle_sttn.Inpainter",
                        lambda *_a, **_k: Flat())  # fmt: skip
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "leases")
    monkeypatch.setattr(clean, "SAMPLES", 12)
    monkeypatch.setattr(
        "replay.source_overlay_clean.video_pts",
        lambda path, ffprobe: video_pts(path, ffprobe)[:-1] if path.name.startswith("partial-")
        else video_pts(path, ffprobe),
    )  # fmt: skip
    output = tmp_path / "clean" / source.name
    with pytest.raises(ReplayError, match="moved a source frame"):
        clean.prepared(
            source, output, [BOX], sttn=STTN, ffmpeg="ffmpeg", ffprobe="ffprobe", lease="x"
        )
    assert not output.exists()
    assert not (tmp_path / "clean/overlay-clean.json").exists()
    # The filled segment stays for the next attempt.
    assert sorted(path.name for path in (tmp_path / "clean/segments").iterdir()) == [
        "segment-00000.json", "segment-00000.mp4"]  # fmt: skip


def test_overlays_shown_elsewhere_are_filled_by_their_palette(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path, moved=True)
    monkeypatch.setattr(
        "replay.source_overlay_clean.subtitle_sttn.Inpainter", lambda *_args, **_kwargs: Flat()
    )
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "leases")
    monkeypatch.setattr(clean, "SAMPLES", 12)
    monkeypatch.setattr(clean, "CHUNK", 3)  # the three lowered frames fill one chunk
    monkeypatch.setattr(clean, "SEGMENT", 20)
    monkeypatch.setattr(clean, "PROBES", 6)
    monkeypatch.setattr(clean, "CONTEXT_FRAMES", 2)
    fills: list[tuple[int, int, int]] = []
    fill = comments.fill

    def recorded(
        chunk: NDArray[np.uint8], mask: NDArray[np.bool_], inpaint: subtitle_sttn.Tiler
    ) -> NDArray[np.uint8]:
        if chunk.shape[1] == HEIGHT:  # a whole frame: the overlays out of place
            rows = np.flatnonzero(mask.any(axis=(0, 2)))
            fills.append((len(chunk), int(rows[0]), int(rows[-1])))
        return fill(chunk, mask, inpaint)

    monkeypatch.setattr(comments, "fill", recorded)
    output = tmp_path / "clean/2026-10-25_11-00-00_JST_youtube-x.mp4"
    clean.prepared(
        source, output, [BOX], sttn=STTN, ffmpeg="ffmpeg", ffprobe="ffprobe", lease="youtube-x"
    )
    receipt = json.loads((tmp_path / "clean/overlay-clean.json").read_text(encoding="utf-8"))
    assert (receipt["absent"], receipt["moved"]) == ([[0, 5]], [[2, 5]])
    assert receipt["palette"] == [[255, 0, 176]]
    # Frame 4's bars are too far below those of frames 2-3 for one band: two fills, each also
    # reading frames 0-1, which show what the bars cover.
    assert fills == [(4, 106, 129), (3, 286, 309)]
    before, after = decoded(source), decoded(output)
    # The lowered bars now continue the scene, and before they were purple.
    scenery = np.stack([scene(index, bars=False) for index in range(2, 5)]).astype(np.int16)
    assert float(np.abs(after[2:4, 110:113, 20:196] - scenery[:2, 110:113, 20:196]).mean()) < 8.0
    assert float(np.abs(before[2:4, 110:113, 20:196] - scenery[:2, 110:113, 20:196]).mean()) > 60.0
    assert float(np.abs(after[4, 290:293, 20:196] - scenery[2, 290:293, 20:196]).mean()) < 8.0
    assert float(np.abs(before[4, 290:293, 20:196] - scenery[2, 290:293, 20:196]).mean()) > 60.0
    # The frames before them show no purple and only pass through the encoder again.
    unchanged = np.abs(after[:2] - before[:2])
    assert (float(unchanged.mean()), float(np.percentile(unchanged, 99))) < (1.0, 4.0)


def test_the_palette_is_the_overlay_s_dominant_colours_the_scene_rarely_shows() -> None:
    pixels = np.zeros((40, 40), bool)
    pixels[2:4, 2:12] = True
    medians = np.zeros((40, 40, 3), np.uint8)
    medians[2:4, 2:12] = PURPLE
    medians[3, 8:11] = (250, 250, 250)  # 3 of the 20 pixels: dominant, but the scene is white too
    medians[3, 11] = (0, 200, 0)  # 1 of the 20: rare in the scene, but not dominant
    probes = np.zeros((10, 40, 40, 3), np.uint8)
    probes[:, 30:] = (245, 245, 245)
    probes[0, 30, 30] = PURPLE  # one probe's stray pixel
    palette = clean.palette_of(clean.Overlay(pixels, medians), probes)
    assert palette.colours.tolist() == [[255, 0, 170]]
    assert palette.least == 1


def test_a_frame_shows_the_overlays_elsewhere_by_their_palette() -> None:
    palette = clean.Palette(np.array([[255, 0, 170]], np.int16), 3)
    frame = np.zeros((6, 8, 3), np.uint8)
    frame[2, 3] = frame[2, 4] = (240, 20, 190)  # within the tolerance of the purple
    assert clean.elsewhere(frame, palette) is None
    frame[3, 3] = PURPLE
    mask = clean.elsewhere(frame, palette)
    assert mask is not None
    assert int(mask.sum()) == 35
    assert mask[5].tolist() == [False, True, True, True, True, True, False, False]
    assert clean.elsewhere(frame, clean.Palette(np.zeros((0, 3), np.int16), 1)) is None


def test_only_a_run_s_first_chunk_reads_the_frames_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = movie(tmp_path, moved=True)
    monkeypatch.setattr(
        "replay.source_overlay_clean.subtitle_sttn.Inpainter", lambda *_args, **_kwargs: Flat()
    )
    monkeypatch.setattr(gpu_lease, "root", lambda: tmp_path / "leases")
    monkeypatch.setattr(clean, "SAMPLES", 12)
    monkeypatch.setattr(clean, "CHUNK", 2)  # frames 2-3 fill the first chunk, frame 4 the next
    monkeypatch.setattr(clean, "SEGMENT", 20)
    monkeypatch.setattr(clean, "PROBES", 6)
    monkeypatch.setattr(clean, "CONTEXT_FRAMES", 2)
    fills: list[tuple[int, int, int]] = []
    fill = comments.fill

    def recorded(
        chunk: NDArray[np.uint8], mask: NDArray[np.bool_], inpaint: subtitle_sttn.Tiler
    ) -> NDArray[np.uint8]:
        if chunk.shape[1] == HEIGHT:
            rows = np.flatnonzero(mask.any(axis=(0, 2)))
            fills.append((len(chunk), int(rows[0]), int(rows[-1])))
        return fill(chunk, mask, inpaint)

    monkeypatch.setattr(comments, "fill", recorded)
    clean.prepared(
        source, tmp_path / "clean/2026-10-25_11-00-00_JST_youtube-x.mp4", [BOX], sttn=STTN,
        ffmpeg="ffmpeg", ffprobe="ffprobe", lease="youtube-x",
    )  # fmt: skip
    assert fills == [(4, 106, 129), (1, 286, 309)]


def test_reference_frames_get_one_pixel_each_on_the_group_s_middle_row() -> None:
    group = [np.zeros((40, 30), bool), np.zeros((40, 30), bool)]
    group[0][10:15] = True
    group[1][16:21] = True
    marked = clean.dots(3, group)
    assert marked.shape == (3, 40, 30)
    assert np.argwhere(marked).tolist() == [[0, 15, 0], [1, 15, 8], [2, 15, 16]]
    assert clean.dots(0, group).shape == (0, 40, 30)


def test_frames_are_filled_in_runs_whose_rows_fit_one_band() -> None:
    masks = [np.zeros((300, 8), bool) for _ in range(4)]
    masks[0][10:21] = True
    masks[1][15:31] = True
    masks[2][200:211] = True  # rows 10-210 with the context around are taller than a band
    masks[3][205:216] = True
    assert clean.band_runs(masks) == [(0, 2), (2, 4)]
    assert clean.band_runs(masks[2:3]) == [(0, 1)]
    assert clean.band_runs([]) == []


def test_absent_runs_are_frame_ranges() -> None:
    assert clean.absent([False, False, True, False, True, True, False]) == [[0, 2], [3, 4], [6, 7]]
    assert clean.absent([True]) == []


def test_the_intent_is_the_config_s_cleanup_overlays(tmp_path: Path) -> None:
    assert clean.intent(tmp_path) == []
    config = tmp_path / "video-config.json"
    config.write_text('{"version": 1, "cleanup": {"sourceCaptions": true}}', encoding="utf-8")
    assert clean.intent(tmp_path) == []
    config.write_text(
        '{"version": 1, "cleanup": {"overlays": [[24, 268, 696, 64]]}}', encoding="utf-8"
    )
    assert clean.intent(tmp_path) == [(24, 268, 696, 64)]
    config.write_text('{"version": 1, "cleanup": {"overlays": []}}', encoding="utf-8")
    with pytest.raises(ReplayError, match="non-empty list of boxes"):
        clean.intent(tmp_path)


def test_the_command_cleans_a_recording_naming_overlays_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    defaults = tmp_path / "defaults.json"
    defaults.write_text(json.dumps({"sttn": STTN}), encoding="utf-8")
    root = tmp_path / "youtube-x"
    root.mkdir()
    arguments = [str(root), str(tmp_path / "s.mp4"), "--defaults", str(defaults)]
    with pytest.raises(ReplayError, match="youtube-x names no cleanup.overlays"):
        clean.main(arguments)
    (root / "video-config.json").write_text(
        '{"version": 1, "cleanup": {"overlays": [[8, 40, 200, 36]]}}', encoding="utf-8"
    )
    calls: list[tuple[Path, Path, list[clean.Box], str]] = []
    monkeypatch.setattr(clean, "location", lambda _r, source: tmp_path / "out" / source.name)

    def prepared(source: Path, output: Path, boxes: list[clean.Box], **options: object) -> Path:
        calls.append((source, output, boxes, str(options["lease"])))
        return output

    monkeypatch.setattr(clean, "prepared", prepared)
    assert clean.main(arguments) == 0
    assert calls == [(tmp_path / "s.mp4", tmp_path / "out/s.mp4", [(8, 40, 200, 36)], "youtube-x")]
    assert capsys.readouterr().out == f"{tmp_path / 'out/s.mp4'}\n"
