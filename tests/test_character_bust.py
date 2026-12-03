"""The character's bust window is measured from the source's own frames, never assumed."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import character_bust as bust
from replay.core import ReplayError


def small_movie(root: Path) -> Path:
    """A 1 s 640x360 picture, enough for a probe and a frame count."""
    output = root / "2026-11-29_21-58-26_JST_youtube-x.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "nullsrc=size=640x360:rate=30:d=1",
         "-vf", "geq=lum='X':cb=128:cr=128", "-c:v", "libx264", "-qp", "0",
         "-pix_fmt", "yuv420p", str(output)],
        check=True,
    )  # fmt: skip
    return output


def test_samples_are_the_middle_of_equal_slices() -> None:
    """A short scene at the start cannot win the vote: every slice contributes once."""
    assert bust.sample_times(100.0, 4) == (12.5, 37.5, 62.5, 87.5)
    assert bust.sample_times(10.0) == tuple(10.0 * (index + 0.5) / 30 for index in range(30))


@pytest.mark.parametrize(("duration", "count"), [(0.0, 4), (-1.0, 4), (1.0, 0)])
def test_a_source_needs_a_positive_duration_and_a_sample(duration: float, count: int) -> None:
    with pytest.raises(ReplayError):
        bust.sample_times(duration, count)


def test_only_the_bottom_right_corner_counts() -> None:
    """A face in the middle or the top left is the game, not the corner character."""
    faces = [
        (560.0, 200.0, 600.0, 240.0),  # corner
        (100.0, 60.0, 140.0, 100.0),  # top left
        (300.0, 180.0, 340.0, 220.0),  # centre
    ]
    assert bust.corner_faces(faces, (640, 360)) == [(560.0, 200.0, 40.0, 40.0)]


def test_faces_are_grouped_by_their_centre_x() -> None:
    """Two characters are two groups, ordered left to right, whatever the detection order."""
    boxes = [(520.0, 100.0, 40.0, 40.0), (100.0, 100.0, 40.0, 40.0), (525.0, 300.0, 38.0, 38.0)]
    groups = bust.clusters(boxes, 640)
    assert groups == [[1], [0, 2]]


def test_the_window_is_a_square_above_the_face() -> None:
    """The bust keeps her head and shoulders: a square of 3.2 face widths, face 52% down."""
    found = bust.window((1400.0, 500.0, 150.0, 150.0), (1920, 1080))
    side = 480
    assert found == (1236, 326, side, side)
    assert found[1] < 500 < found[1] + side


def test_a_face_at_the_frame_edge_keeps_the_window_inside() -> None:
    """Her own window is cut by the frame's edges: the crop moves inside rather than shrinking."""
    found = bust.window((1800.0, 900.0, 100.0, 100.0), (1920, 1080))
    left, top, width, height = found
    assert (left, top) == (1920 - width, 1080 - height)
    assert width == height == 320


def test_the_window_is_even_sized() -> None:
    """A 4:2:0 crop needs even offsets and sizes."""
    assert bust.even(3.0) == 4
    assert bust.even(5.0) == 4
    assert bust.even(0.0) == 0
    assert bust.even(480.6) == 480


def test_a_face_too_small_for_a_bust_window_is_refused() -> None:
    with pytest.raises(ReplayError):
        bust.window((10.0, 10.0, 0.4, 0.4), (1920, 1080))


def measured_with(
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    faces: list[tuple[float, float, float, float]],
    duration: float | None = None,
) -> bust.Measured:
    """``measured`` with the detector replaced: the frames and faces are the test's."""

    def frame_at(
        path: Path, seconds: float, size: tuple[int, int], *, ffmpeg: str
    ) -> NDArray[np.uint8]:
        return np.zeros((size[1], size[0], 3), dtype=np.uint8)

    def faces_of(
        model: object, frames: list[NDArray[np.uint8]], *, scale: float
    ) -> list[tuple[float, float, float, float]]:
        return list(faces)

    monkeypatch.setattr(bust, "frame_at", frame_at)
    monkeypatch.setattr(bust, "faces_of", faces_of)
    monkeypatch.setattr(bust, "predictor", lambda *arguments: object())
    return bust.measured(
        source,
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        weights=source.parent / "weights.pt",
        weights_sha256="0" * 64,
        config_directory=source.parent,
        work=source.parent,
        duration=duration,
    )


def test_the_corner_character_is_measured_from_every_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window follows the character's median face, and the record says how it was measured."""
    source = small_movie(tmp_path)
    faces = [(560.0 + index % 3, 200.0, 600.0 + index % 3, 240.0) for index in range(bust.SAMPLES)]
    found = measured_with(source, monkeypatch, faces)
    assert found.size == (640, 360)
    assert found.window == (512, 154, 128, 128)
    assert found.face[:2] == (561.0, 200.0)
    recorded = found.record(tmp_path / "weights.pt", "0" * 64)
    assert recorded["window"] == [512, 154, 128, 128]
    assert recorded["rule"] == {
        "cornerX": bust.CORNER_X,
        "cornerY": bust.CORNER_Y,
        "cluster": bust.CLUSTER,
        "bust": bust.BUST,
        "faceDrop": bust.FACE_DROP,
        "samples": bust.SAMPLES,
        "sampleWidth": bust.SAMPLE_WIDTH,
        "imgsz": bust.IMGSZ,
        "floor": bust.FLOOR,
    }


def test_a_source_without_a_corner_face_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No corner character means no bust: the intake must not fall back to a guessed window."""
    source = small_movie(tmp_path)
    with pytest.raises(ReplayError, match="No character face"):
        measured_with(source, monkeypatch, [(100.0, 60.0, 140.0, 100.0)])


def test_a_character_seen_in_too_few_samples_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An intro that shows the character twice is not a measurement of the recording."""
    source = small_movie(tmp_path)
    faces = [(560.0, 200.0, 600.0, 240.0)] * (bust.MIN_SAMPLES - 1)
    with pytest.raises(ReplayError, match="shows in only"):
        measured_with(source, monkeypatch, faces)


def test_the_duration_comes_from_the_file_unless_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe's own duration is used, and a stated duration overrides it."""
    source = small_movie(tmp_path)
    found = measured_with(source, monkeypatch, [(560.0, 200.0, 600.0, 240.0)] * bust.SAMPLES)
    assert found.samples == bust.sample_times(1.0)
    stated = measured_with(
        source, monkeypatch, [(560.0, 200.0, 600.0, 240.0)] * bust.SAMPLES, duration=2.0
    )
    assert stated.samples == bust.sample_times(2.0)
    json.dumps(found.record(source.parent / "weights.pt", "0" * 64))


def test_a_frame_is_decoded_at_the_source_size(tmp_path: Path) -> None:
    """The sample is one decoded frame, cropped to nothing: the detector sees the source itself."""
    source = small_movie(tmp_path)
    frame = bust.frame_at(source, 0.5, (640, 360), ffmpeg="ffmpeg")
    # The sample is scaled to SAMPLE_WIDTH wide, keeping the source's aspect.
    assert frame.shape == (bust.even(360 * bust.SAMPLE_WIDTH / 640), bust.SAMPLE_WIDTH, 3)
    assert frame.dtype == np.uint8
    # The fixture's luma is its column, so the left edge is darker than the right one.
    assert frame[:, 10].mean() < frame[:, -10].mean()


def test_a_frame_past_the_end_is_an_error(tmp_path: Path) -> None:
    """A sample with no decoded frame is refused, not silently zero-filled."""
    source = small_movie(tmp_path)
    with pytest.raises(ReplayError, match="No frame at"):
        bust.frame_at(source, 30.0, (640, 360), ffmpeg="ffmpeg")


def test_every_face_of_every_frame_is_read() -> None:
    """The detector's boxes are scaled back to source pixels and kept per frame."""

    class Values:
        def __init__(self, values: list[object]) -> None:
            self._values = values

        def tolist(self) -> list[object]:
            return self._values

    class Boxes:
        cls = Values([0])
        conf = Values([0.9])
        xyxy = Values([[100.0, 50.0, 140.0, 90.0]])

    class Result:
        boxes = Boxes()

    class Model:
        def predict(
            self,
            frames: list[NDArray[np.uint8]],
            *,
            imgsz: int,
            device: str,
            conf: float,
            verbose: bool,
        ) -> list[Result]:
            assert (imgsz, device, conf, verbose) == (bust.IMGSZ, bust.DEVICE, bust.FLOOR, False)
            return [Result() for _ in frames]

    frames = [np.zeros((90, 160, 3), dtype=np.uint8)] * 2
    assert bust.faces_of(Model(), frames, scale=2.0) == [
        (200.0, 100.0, 280.0, 180.0),
        (200.0, 100.0, 280.0, 180.0),
    ]


def test_the_detector_refuses_an_unverified_checkpoint(tmp_path: Path) -> None:
    """The pinned checkpoint is checked before any model is loaded."""
    with pytest.raises(ReplayError):
        bust.predictor(tmp_path / "missing.pt", "0" * 64, config_directory=tmp_path, work=tmp_path)
