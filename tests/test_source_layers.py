"""The bust copy's layers: written beside it, and stacking back into the same picture."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from replay import source_bust as busted
from replay import source_layers as layers
from replay.core import ReplayError

INSET = (0, 0, 240, 180)
NATIVE = Path("edits/work/ocr-release-build-v1-native/build/arm64-apple-macosx/release")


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


def fake_matte(root: Path) -> None:
    """A matte tool that writes the masks its request asks for, half of the window each."""
    tool = root / busted.MATTE
    tool.write_text(
        """#!/bin/sh
set -eu
python3 - "$1" <<'PY'
import json, pathlib, subprocess, sys
found = json.loads(pathlib.Path(sys.argv[1]).read_text())
directory = pathlib.Path(found["directory"]); directory.mkdir(parents=True, exist_ok=True)
width, height = found["crop"]["width"], found["crop"]["height"]
for index in range(found["start"], found["start"] + found["count"]):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
                    "-i", f"color=black:s={width}x{height}", "-frames:v", "1",
                    str(directory / f"mask-{index:05d}.png")], check=True)
(directory / found["bounds"]).write_text(json.dumps(
    {"width": width, "height": height, "bounds": [0, 0, width, height]}))
PY
""",
        encoding="utf-8",
    )
    tool.chmod(0o755)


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


def synthetic_root(tmp_path: Path) -> tuple[Path, Path]:
    """An edit root whose bust record names a synthetic copy, and that copy."""
    source = source_movie(tmp_path)
    native = tmp_path / "release" / "apple-pro-apps"
    native.parent.mkdir(parents=True)
    native.write_text("", encoding="utf-8")
    fake_matte(native.parent)
    fake_picture(native.parent)
    directory = tmp_path / "bust"
    busted.prepared(
        source, directory, INSET, ffmpeg="ffmpeg", ffprobe="ffprobe", native=str(native)
    )
    return tmp_path, directory


def test_the_layers_are_written_beside_the_copy(tmp_path: Path) -> None:
    root, directory = synthetic_root(tmp_path)
    built = directory / busted.LAYERS
    for path in built.glob("*.mp4"):
        path.unlink()
    found = layers.build(
        Path(json.loads((directory / busted.RECORD).read_text(encoding="utf-8"))["source"]),
        directory,
        layers.shape_of(json.loads((directory / busted.RECORD).read_text(encoding="utf-8"))),
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        native=str(root / "release" / "apple-pro-apps"),
    )
    assert [layer["role"] for layer in cast("list[dict[str, Any]]", found["layers"])] == [
        "background",
        "character",
    ]
    for name in (busted.LAYER_BACKGROUND, busted.LAYER_CHARACTER, busted.LAYER_ALPHA):
        assert (built / name).is_file()
    assert json.loads((built / layers.RECORD).read_text(encoding="utf-8")) == found


def test_stacking_the_layers_gives_back_the_copy(tmp_path: Path) -> None:
    """The two layers composited are the copy the pipeline read, frame for frame."""
    root, directory = synthetic_root(tmp_path)
    built = directory / busted.LAYERS
    found = json.loads((built / layers.RECORD).read_text(encoding="utf-8"))
    character = next(layer for layer in found["layers"] if layer["role"] == "character")
    x, y = character["offset"]
    stacked = tmp_path / "stacked.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(built / busted.LAYER_BACKGROUND),
         "-i", str(built / busted.LAYER_CHARACTER), "-i", str(built / busted.LAYER_ALPHA),
         "-filter_complex",
         "[2:v]format=gray[m];[1:v][m]alphamerge[c];"
         f"[0:v][c]overlay={x}:{y}:format=yuv420,format=yuv420p",
         "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", str(stacked)],
        check=True,
    )  # fmt: skip
    recorded = json.loads((directory / busted.RECORD).read_text(encoding="utf-8"))
    copy = directory / Path(str(recorded["output"])).name
    measured = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(copy), "-i", str(stacked),
         "-lavfi", "ssim", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    ).stderr  # fmt: skip
    assert "SSIM" in measured
    score = float(measured.split("All:")[1].split()[0])
    assert score > 0.99, measured


def test_a_record_without_its_composition_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="has no window"):
        layers.shape_of({"crop": [0, 0, 1, 1]})


def test_the_command_writes_the_layers_of_a_recorded_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, directory = synthetic_root(tmp_path)
    for path in (directory / busted.LAYERS).glob("*.mp4"):
        path.unlink()
    code = layers.main(
        [str(root), "--ffmpeg", "ffmpeg", "--ffprobe", "ffprobe",
         "--native", str(root / "release" / "apple-pro-apps")]
    )  # fmt: skip
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["directory"] == str(directory / busted.LAYERS)
    assert [layer["role"] for layer in printed["layers"]] == ["background", "character"]


def test_a_root_without_a_bust_copy_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = layers.main([str(tmp_path), "--ffmpeg", "ffmpeg", "--ffprobe", "ffprobe"])
    assert code == 1
    assert "No bust copy is recorded" in capsys.readouterr().err
