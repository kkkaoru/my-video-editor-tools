import json
from pathlib import Path

import pytest

from replay import cover_song
from replay.core import ReplayError
from replay.cover_config import CoverConfig


def write_config(root: Path) -> Path:
    path = root / "cover.json"
    data = {
        "paths": {
            "source_video": "s.mp4",
            "acapella_stem": "a.wav",
            "guide_stem": "g.wav",
            "mixture_stem": "m.wav",
            "backing_stem": "b.wav",
            "render_dir": "render",
            "output_video": "v.mp4",
        },
        "lyrics": ["line"],
        "duration": 1.0,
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
        "captions": {"binary": "bin", "work_dir": "cap", "data_dir": "data"},
        "video": {"font": "f.ttc", "foreground_y": 1, "caption_center_y": 1, "fps": 24},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_main_runs_the_named_stage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[str] = []

    def fake_stage(config: CoverConfig) -> None:
        seen.append(config.paths.render_dir.name)

    monkeypatch.setitem(cover_song.STAGES, "mix", fake_stage)
    assert cover_song.main(["mix", "--config", str(write_config(tmp_path))]) == 0
    assert seen == ["render"]


def test_main_reports_a_stage_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing_stage(_: CoverConfig) -> None:
        raise ReplayError("broken")

    monkeypatch.setitem(cover_song.STAGES, "mix", failing_stage)
    assert cover_song.main(["mix", "--config", str(write_config(tmp_path))]) == 1
    assert capsys.readouterr().err == "Error: broken\n"


def test_main_reports_an_invalid_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cover_song.main(["mix", "--config", str(tmp_path / "missing.json")]) == 1
    assert "Cannot read cover config" in capsys.readouterr().err


def test_main_rejects_an_unknown_stage(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        cover_song.main(["nope", "--config", str(tmp_path / "cover.json")])
