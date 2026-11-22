"""Joining clip groups from several deliveries, with one transition per group."""

import json
import subprocess
from pathlib import Path

import pytest

from replay import clip_sequence
from replay.core import ReplayError


def config(tmp_path: Path, groups: list[dict[str, object]]) -> Path:
    path = tmp_path / "sequence.json"
    path.write_text(json.dumps({"version": 1, "groups": groups}), encoding="utf-8")
    return path


def group(movie: Path, *, start: float, end: float, **extra: object) -> dict[str, object]:
    return {"movie": str(movie), "name": "1", "ranges": [{"start": start, "end": end}], **extra}


def test_two_deliveries_are_joined_with_the_transition_each_group_names(tmp_path: Path) -> None:
    first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
    loaded = clip_sequence.load(
        config(
            tmp_path,
            [
                group(first, start=100, end=124),
                group(second, start=10, end=40, transition="fade", fadeSeconds=0.8),
            ],
        )
    )
    assert [item.transition for item in loaded] == ["cut", "fade"]
    assert loaded[0].seconds == pytest.approx(24)
    command = clip_sequence.command(loaded, tmp_path / "out.mp4")
    graph = command[command.index("-filter_complex") + 1]
    # The fade starts 0.8 s before the first group ends.
    assert "xfade=transition=fade:duration=0.800:offset=23.200" in graph
    assert "acrossfade=d=0.800" in graph
    assert command.count("-i") == 2  # one seeked input per range
    assert command[command.index("-map") + 1] == "[v1j]"


def test_a_cut_joins_without_overlap_and_a_black_fade_uses_fadeblack(tmp_path: Path) -> None:
    movie = tmp_path / "a.mp4"
    other = tmp_path / "b.mp4"
    loaded = clip_sequence.load(
        config(
            tmp_path,
            [
                group(movie, start=0, end=10),
                group(other, start=0, end=5),
                group(movie, start=20, end=25, transition="fadeThroughBlack", fadeSeconds=1.0),
            ],
        )
    )
    command = clip_sequence.command(loaded, tmp_path / "out.mp4")
    graph = command[command.index("-filter_complex") + 1]
    assert "concat=n=2:v=1:a=1[v1j][a1j]" in graph
    # 10 s + 5 s have played when the third group fades in from black.
    assert "xfade=transition=fadeblack:duration=1.000:offset=14.000" in graph
    assert command.count("-i") == 3  # one seeked input per range


def test_a_jingle_is_mixed_into_its_seam(tmp_path: Path) -> None:
    first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
    jingle = tmp_path / "jingle.wav"
    loaded = clip_sequence.load(
        config(
            tmp_path,
            [
                group(first, start=0, end=8),
                group(
                    second, start=0, end=6, transition="jingle", fadeSeconds=0.6, jingle=str(jingle)
                ),
            ],
        )
    )
    command = clip_sequence.command(loaded, tmp_path / "out.mp4")
    graph = command[command.index("-filter_complex") + 1]
    assert "adelay=7400|7400[j1]" in graph
    assert "amix=inputs=2:duration=first:normalize=0[aout]" in graph
    assert command.count("-i") == 3  # two movies and the jingle


def test_a_bad_sequence_is_refused_before_ffmpeg_runs(tmp_path: Path) -> None:
    movie = tmp_path / "a.mp4"
    with pytest.raises(ReplayError):
        clip_sequence.load(config(tmp_path, []))
    with pytest.raises(ReplayError):  # the first group has nothing to fade from
        clip_sequence.load(config(tmp_path, [group(movie, start=0, end=5, transition="fade")]))
    with pytest.raises(ReplayError):  # a fade longer than its own range
        clip_sequence.load(
            config(
                tmp_path,
                [
                    group(movie, start=0, end=5),
                    group(movie, start=10, end=11, transition="fade", fadeSeconds=3),
                ],
            )
        )
    with pytest.raises(ReplayError):  # jingle without a file
        clip_sequence.load(
            config(
                tmp_path,
                [group(movie, start=0, end=5), group(movie, start=8, end=9, transition="jingle")],
            )
        )
    with pytest.raises(ReplayError):
        clip_sequence.load(config(tmp_path, [{"name": "1", "ranges": []}]))


def test_a_missing_movie_or_a_failed_encode_does_not_publish(tmp_path: Path) -> None:
    absent = tmp_path / "absent.mp4"
    path = config(tmp_path, [group(absent, start=0, end=5)])
    with pytest.raises(ReplayError):
        clip_sequence.build(path, tmp_path / "out.mp4", run=subprocess.run)

    movie = tmp_path / "a.mp4"
    movie.write_bytes(b"movie")
    good = config(tmp_path, [group(movie, start=0, end=5)])
    calls: list[list[str]] = []

    def refusing(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, "", "boom")

    with pytest.raises(ReplayError):
        clip_sequence.build(good, tmp_path / "out.mp4", run=refusing)
    assert calls and not (tmp_path / "out.mp4").exists()


def test_an_unreadable_or_mistyped_config_is_refused(tmp_path: Path) -> None:
    missing = tmp_path / "absent.json"
    with pytest.raises(ReplayError, match="Invalid clip sequence config"):
        clip_sequence.load(missing)
    wrong = tmp_path / "wrong.json"
    wrong.write_text('{"version": 2, "groups": []}', encoding="utf-8")
    with pytest.raises(ReplayError, match="is version 1"):
        clip_sequence.load(wrong)
    movie = tmp_path / "a.mp4"
    for broken in (
        {"ranges": [{"start": 0, "end": 1}]},
        {"name": "", "ranges": [{"start": 0, "end": 1}]},
        {"name": "1", "ranges": []},
        {"name": "1", "ranges": [{"start": 0, "end": 1}], "transition": "whip"},
        {"name": "1", "ranges": [{"start": 0, "end": 1}], "fadeSeconds": "0.5"},
        {"name": "1", "ranges": [{"start": "0", "end": 1}]},
        {"name": "1", "ranges": [{"start": 0, "end": "1"}]},
        {"name": "1", "ranges": [{"start": 1, "end": 1}]},
    ):
        with pytest.raises(ReplayError):
            clip_sequence.load(config(tmp_path, [{**broken, "movie": str(movie)}]))


def test_a_group_with_two_ranges_is_concatenated(tmp_path: Path) -> None:
    movie = tmp_path / "a.mp4"
    loaded = clip_sequence.load(
        config(
            tmp_path,
            [
                {
                    "movie": str(movie),
                    "name": "1",
                    "ranges": [{"start": 0, "end": 2}, {"start": 5, "end": 7}],
                }
            ],
        )
    )
    command = clip_sequence.command(loaded, tmp_path / "out.mp4")
    graph = command[command.index("-filter_complex") + 1]
    assert "concat=n=2:v=1:a=1[g0v][g0a]" in graph


def test_a_missing_jingle_is_refused_before_ffmpeg_runs(tmp_path: Path) -> None:
    movie = tmp_path / "a.mp4"
    movie.write_bytes(b"movie")
    path = config(
        tmp_path,
        [
            group(movie, start=0, end=5),
            group(movie, start=8, end=9, transition="jingle", jingle=str(tmp_path / "no.wav")),
        ],
    )
    with pytest.raises(ReplayError, match="jingle is missing"):
        clip_sequence.build(path, tmp_path / "out.mp4", run=subprocess.run)


def test_a_rendered_sequence_is_published_and_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    movie = tmp_path / "a.mp4"
    movie.write_bytes(b"movie")
    path = config(tmp_path, [group(movie, start=0, end=5)])
    output = tmp_path / "out.mp4"

    def writing(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        Path(command[-1]).write_bytes(b"rendered")
        return subprocess.CompletedProcess(command, 0, "", "")

    assert clip_sequence.build(path, output, run=writing) == output
    assert output.read_bytes() == b"rendered"
    fake = tmp_path / "ffmpeg"
    fake.write_text('#!/bin/sh\nfor last; do :; done\ntouch "$last"\n', encoding="utf-8")
    fake.chmod(0o755)
    assert clip_sequence.main([str(path), str(output), "--ffmpeg", str(fake)]) == 0
    assert capsys.readouterr().out == f"{output}\n"
    bad = config(tmp_path, [])
    assert clip_sequence.main([str(bad), str(output)]) == 1
    assert "clip-sequence:" in capsys.readouterr().err
