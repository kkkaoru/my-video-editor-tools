import json
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_captions
from replay.core import ReplayError
from replay.cover_config import CoverConfig, parse_cover_config


def make_config(root: Path) -> CoverConfig:
    return parse_cover_config(
        {
            "paths": {
                "source_video": "s.mp4",
                "acapella_stem": "a.wav",
                "guide_stem": "g.wav",
                "mixture_stem": "m.wav",
                "backing_stem": "b.wav",
                "render_dir": "render",
                "output_video": "v.mp4",
            },
            "lyrics": ["ab", "cd"],
            "duration": 3.5,
            "align": {
                "coarse_guide_start": 1,
                "coarse_guide_seconds": 1,
                "guide_start": 1,
                "guide_seconds": 1,
                "song_offset_hint": 1,
                "fit_start": 1,
                "fit_stop": 1,
                "timing_start": 1,
                "syllable_spans": [],
                "rhythm_spans": [],
                "hold_spans": [],
                "anchors": [],
                "contour_spans": [],
            },
            "section": {"slope": 1, "intercept": 1, "pre_roll": 1, "length": 1},
            "mix": {
                "lifts": [],
                "lead_db": 0,
                "backing_db": 0,
                "master_db": 0,
                "fade_in": 1,
                "fade_out_start": 1,
                "fade_out": 1,
            },
            "dereverb": {"taps": 1, "window": 8, "hop": 4, "delay": 1},
            "captions": {"binary": "app/bin", "work_dir": "cap", "data_dir": "data"},
            "video": {"font": "f.ttc", "foreground_y": 1, "caption_center_y": 1, "fps": 24},
        },
        root=root,
    )


def voice_levels() -> NDArray[np.float64]:
    levels = np.full(300, -60.0)
    levels[100:200] = 0.0
    levels[145:156] = -40.0
    levels[150] = -50.0
    return levels


def test_energy_measures_overlapping_windows() -> None:
    levels = cover_captions.energy(np.full(882 + 441 * 3, 0.1))
    assert levels.round(6).tolist() == [-20.0, -20.0, -20.0]


def test_spoken_tokens_drop_blank_words() -> None:
    word = {"text": "a", "start": 0, "end": 1.5}
    blank = {"text": " ", "start": 1.5, "end": 2}
    assert cover_captions.spoken_tokens({"words": [word, blank]}) == [word]


def test_spoken_tokens_need_a_word_list() -> None:
    with pytest.raises(ReplayError, match="no word list"):
        cover_captions.spoken_tokens({"words": "a"})


def test_spoken_tokens_need_text() -> None:
    with pytest.raises(ReplayError, match="must have text"):
        cover_captions.spoken_tokens({"words": [{"start": 0, "end": 1}]})


def test_spoken_tokens_need_times() -> None:
    with pytest.raises(ReplayError, match="start and end times"):
        cover_captions.spoken_tokens({"words": [{"text": "a", "start": "0", "end": 1}]})


def test_spoken_tokens_need_a_spoken_word() -> None:
    with pytest.raises(ReplayError, match="no spoken words"):
        cover_captions.spoken_tokens({"words": [{"text": " ", "start": 0, "end": 1}]})


def test_line_last_tokens_find_the_token_of_each_line_end() -> None:
    tokens: list[dict[str, object]] = [{"text": "ab"}, {"text": "c"}, {"text": "de"}]
    assert cover_captions.line_last_tokens(("abc", "de"), tokens) == [1, 2]


def test_line_last_tokens_need_the_first_line_heard() -> None:
    with pytest.raises(ReplayError, match="heard nothing of the first lyric line"):
        cover_captions.line_last_tokens(("xyz", "ab"), [{"text": "ab"}])


def test_valley_returns_the_edges_of_the_dip() -> None:
    levels = np.zeros(100)
    levels[48:53] = -30.0
    levels[50] = -40.0
    assert cover_captions.valley(levels, time=0.5, floor=-20.0) == (0.49, 0.53)


def test_valley_prefers_a_nearer_dip_over_a_deeper_one() -> None:
    levels = np.zeros(100)
    levels[30] = -60.0
    levels[60] = -30.0
    assert cover_captions.valley(levels, time=0.6, floor=-20.0) == (0.61, 0.61)


def test_valley_without_a_dip_stays_at_the_time() -> None:
    assert cover_captions.valley(np.zeros(100), time=0.5, floor=-20.0) == (0.5, 0.5)


def test_fit_lines_place_edges_in_the_voice_valleys() -> None:
    tokens: list[dict[str, object]] = [
        {"text": "ab", "start": 1.0, "end": 1.4, "speaker": 3},
        {"text": "cd", "start": 1.6, "end": 2.0, "speaker": 3},
    ]
    assert cover_captions.fit_lines(tokens, lines=("ab", "cd"), levels=voice_levels()) == [
        {"start": 1.0, "end": 1.46, "text": "ab。", "speaker": 3},
        {"start": 1.56, "end": 1.99, "text": "cd。", "speaker": 3},
    ]


def test_fit_lines_need_a_word_after_each_inner_line() -> None:
    tokens: list[dict[str, object]] = [{"text": "abcd", "start": 1.0, "end": 2.0}]
    with pytest.raises(ReplayError, match="heard nothing after a lyric line"):
        cover_captions.fit_lines(tokens, lines=("ab", "cd"), levels=voice_levels())


def test_seconds_reject_a_non_number() -> None:
    with pytest.raises(ReplayError, match="start must be a number"):
        cover_captions._seconds({"start": "0"}, "start")


def test_transcribe_runs_the_app_on_a_probe_video(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ffmpeg_calls: list[tuple[str, ...]] = []
    runs: list[tuple[tuple[str, ...], str, str, Path]] = []

    def fake_ffmpeg(*arguments: str) -> None:
        ffmpeg_calls.append(arguments)

    def fake_tool(command: tuple[str, ...], *, env: dict[str, str], cwd: Path) -> bytes:
        runs.append((command, env["TMPDIR"], env["TRANSCRIBE_DATA_DIR"], cwd))
        return b""

    monkeypatch.setattr(cover_captions, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_captions, "run_tool", fake_tool)
    cover_captions.transcribe(make_config(tmp_path))
    assert ffmpeg_calls[0][-1] == str(tmp_path / "cap/lead-probe.mp4")
    assert "3.5" in ffmpeg_calls[0]
    assert "color=black:s=1080x1920:r=24" in ffmpeg_calls[0]
    assert runs == [
        (
            (str(tmp_path / "app/bin"), "--headless", str(tmp_path / "cap/lead-probe.mp4")),
            str(tmp_path / "cap"),
            str(tmp_path / "data"),
            tmp_path / "cap",
        )
    ]


def test_transcribe_removes_the_previous_probe_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    work = tmp_path / "cap"
    work.mkdir()
    (work / "lead-probe.transcript.json").touch()
    (work / "lead-probe-2.transcript.json").touch()
    (work / "fit.json").touch()
    left: list[list[str]] = []

    def fake_ffmpeg(*_: str) -> None:
        return None

    def fake_tool(_: tuple[str, ...], *, env: dict[str, str], cwd: Path) -> bytes:
        assert env["TMPDIR"] == str(cwd)
        left.append(sorted(path.name for path in cwd.iterdir()))
        return b""

    monkeypatch.setattr(cover_captions, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_captions, "run_tool", fake_tool)
    cover_captions.transcribe(make_config(tmp_path))
    assert left == [["fit.json"]]


def test_layout_file_is_under_the_work_folder(tmp_path: Path) -> None:
    assert cover_captions.layout_file(make_config(tmp_path)) == (
        tmp_path / "cap/out/fit.transcript.json"
    )


def test_captions_write_the_fit_and_call_the_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    work = tmp_path / "cap"
    (work / "out").mkdir(parents=True)
    (work / "out/stale").touch()
    (work / "lead-probe.transcript.json").write_text(
        json.dumps(
            {
                "info": {"duration": 1.0},
                "words": [
                    {"text": "ab", "start": 1.0, "end": 1.4, "speaker": 3},
                    {"text": "cd", "start": 1.6, "end": 2.0, "speaker": 3},
                ],
            }
        ),
        encoding="utf-8",
    )
    commands: list[tuple[str, ...]] = []

    def fake_read(_: Path, __: int) -> NDArray[np.float64]:
        return np.zeros(1)

    def fake_energy(_: NDArray[np.float64]) -> NDArray[np.float64]:
        return voice_levels()

    def fake_tool(command: tuple[str, ...], *, env: dict[str, str], cwd: Path) -> bytes:
        commands.append(command)
        return env["TMPDIR"].encode() + str(cwd).encode()

    monkeypatch.setattr(cover_captions, "read_mono", fake_read)
    monkeypatch.setattr(cover_captions, "energy", fake_energy)
    monkeypatch.setattr(cover_captions, "run_tool", fake_tool)
    cover_captions.captions(make_config(tmp_path))
    fitted = json.loads((work / "fit.json").read_text(encoding="utf-8"))
    assert fitted["info"] == {"duration": 3.5}
    assert fitted["voice"] == [{"start": 1.0, "end": 1.46}, {"start": 1.56, "end": 1.99}]
    assert fitted["words"][1]["text"] == "cd。"
    assert commands == [
        (str(tmp_path / "app/bin"), "--relayout", str(work / "fit.json"), str(work / "out/fit"))
    ]
    assert list((work / "out").iterdir()) == []
    assert capsys.readouterr().out == "  1.000   1.460 ab。\n  1.560   1.990 cd。\n"


def test_captions_ask_for_the_transcribe_stage(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Run the transcribe stage first"):
        cover_captions.captions(make_config(tmp_path))


def test_captions_need_transcript_info(tmp_path: Path) -> None:
    work = tmp_path / "cap"
    work.mkdir()
    (work / "lead-probe.transcript.json").write_text('{"words": []}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must have info"):
        cover_captions.captions(make_config(tmp_path))


def test_fitted_lines_read_the_fit_of_the_captions_stage(tmp_path: Path) -> None:
    work = tmp_path / "cap"
    work.mkdir()
    (work / "fit.json").write_text(
        '{"words": [{"start": 1, "end": 2.5, "text": "a"}, {"start": 3, "end": 4, "text": "b"}]}',
        encoding="utf-8",
    )
    assert cover_captions.fitted_lines(make_config(tmp_path)) == [(1.0, 2.5), (3.0, 4.0)]


def test_fitted_lines_ask_for_the_captions_stage(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Run the captions stage first"):
        cover_captions.fitted_lines(make_config(tmp_path))


def test_fitted_lines_reject_broken_json(tmp_path: Path) -> None:
    work = tmp_path / "cap"
    work.mkdir()
    (work / "fit.json").write_text("{", encoding="utf-8")
    with pytest.raises(ReplayError, match="Run the captions stage first"):
        cover_captions.fitted_lines(make_config(tmp_path))


def test_fitted_lines_need_a_record(tmp_path: Path) -> None:
    work = tmp_path / "cap"
    work.mkdir()
    (work / "fit.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ReplayError, match="must be a record"):
        cover_captions.fitted_lines(make_config(tmp_path))
