"""Jingle library: local movies copied, probed, decode-checked and published by content hash."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from replay import jingle_library
from replay.core import ReplayError

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"


def movie(path: Path, *, audio: bool = True) -> Path:
    """A synthetic 1 s 72x128 clip, with a tone unless `audio` is False."""
    sound = ["-f", "lavfi", "-i", "sine=duration=1"] if audio else []
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=72x128:r=10:d=1", *sound,
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(path)],
        check=True,
    )  # fmt: skip
    return path


def add(source: Path, root: Path, title: str | None = "Later") -> tuple[str, str]:
    return jingle_library.add(source, title=title, root=root, ffmpeg=FFMPEG, ffprobe=FFPROBE)


def test_a_movie_is_copied_with_its_thumbnail_and_record(tmp_path: Path) -> None:
    source = movie(tmp_path / "card_youtube-aNlmgzaggmc.mp4")
    root = tmp_path / "jingle-library"

    identifier, state = add(source, root)

    folder = root / identifier
    value = json.loads((folder / "jingle.json").read_text(encoding="utf-8"))
    assert state == "added"
    assert len(identifier) == 12
    assert value["sha256"].startswith(identifier)
    assert {key: value[key] for key in ("version", "title", "width", "height", "source")} == {
        "version": 1, "title": "Later", "width": 72, "height": 128, "source": str(source),
    }  # fmt: skip
    assert 0.9 < value["duration"] < 1.1
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        [f"{identifier}.mp4", f"{identifier}.jpg", "jingle.json"]
    )
    assert (folder / f"{identifier}.mp4").read_bytes() == source.read_bytes()
    assert source.is_file()
    assert add(source, root) == (identifier, "present")
    assert [path.name for path in root.glob(".partial-*")] == []


def test_the_title_defaults_to_the_file_stem(tmp_path: Path) -> None:
    root = tmp_path / "jingle-library"
    identifier, _ = add(movie(tmp_path / "A FEW.mov"), root, title=None)

    assert (
        json.loads((root / identifier / "jingle.json").read_text(encoding="utf-8"))["title"]
        == "A FEW"
    )


def test_a_movie_without_audio_is_refused_and_left_staged(tmp_path: Path) -> None:
    root = tmp_path / "jingle-library"

    with pytest.raises(ReplayError, match="one video and an audio stream"):
        add(movie(tmp_path / "silent.mp4", audio=False), root)

    assert [path.name for path in root.iterdir() if not path.name.startswith(".")] == []


def test_other_files_and_undecodable_movies_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "jingle-library"
    text = tmp_path / "note.txt"
    text.write_text("x", encoding="utf-8")
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a movie")

    with pytest.raises(ReplayError, match="Expected a local"):
        add(text, root)
    with pytest.raises(ReplayError, match="Expected a local"):
        add(tmp_path / "missing.mp4", root)
    with pytest.raises(ReplayError, match="does not decode"):
        add(broken, root)


def test_a_folder_without_its_record_is_never_overwritten(tmp_path: Path) -> None:
    source = movie(tmp_path / "a.mp4")
    root = tmp_path / "jingle-library"
    identifier = jingle_library.sha256(source)[:12]
    (root / identifier).mkdir(parents=True)

    with pytest.raises(ReplayError, match="exists without jingle.json"):
        add(source, root)


def test_probe_and_thumbnail_report_tool_failures(tmp_path: Path) -> None:
    source = movie(tmp_path / "a.mp4")

    with pytest.raises(ReplayError, match="ffprobe failed"):
        jingle_library.probe(tmp_path / "missing.mp4", FFPROBE)
    with pytest.raises(ReplayError, match="thumbnail failed"):
        jingle_library.thumbnail(source, tmp_path / "x.unknown", at=0, ffmpeg=FFMPEG)


def test_probe_needs_a_size_and_a_duration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = {
        "streams": [{"codec_type": "video"}, {"codec_type": "audio"}],
        "format": {"duration": "1.0"},
    }
    monkeypatch.setattr(
        subprocess, "run",
        lambda command, **_: subprocess.CompletedProcess(command, 0, json.dumps(output), ""),
    )  # fmt: skip

    with pytest.raises(ReplayError, match="missing size or duration"):
        jingle_library.probe(tmp_path / "a.mp4", FFPROBE)


def test_the_cli_adds_then_lists(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = movie(tmp_path / "a.mp4")
    root = tmp_path / "jingle-library"

    assert jingle_library.main(["add", str(source), "--title", "Later", "--root", str(root)]) == 0
    added = json.loads(capsys.readouterr().out)
    assert jingle_library.main(["list", "--root", str(root)]) == 0
    listed = json.loads(capsys.readouterr().out)

    assert added["status"] == "added"
    assert added["path"] == str(root / added["id"])
    assert listed["id"] == added["id"]
    assert listed["title"] == "Later"
