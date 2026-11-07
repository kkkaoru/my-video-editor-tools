import json
from pathlib import Path

import pytest

from replay.core import ReplayError
from replay.cover_config import load_cover_config, parse_cover_config


def valid_data() -> dict[str, object]:
    return {
        "paths": {
            "source_video": "in/source.mp4",
            "acapella_stem": "stems/a.wav",
            "guide_stem": "stems/g.wav",
            "mixture_stem": "stems/m.wav",
            "backing_stem": "stems/b.wav",
            "render_dir": "render",
            "output_video": "out/final.mp4",
        },
        "lyrics": ["first", "second"],
        "duration": 20,
        "align": {
            "coarse_guide_start": 1.0,
            "coarse_guide_seconds": 2.0,
            "guide_start": 3.0,
            "guide_seconds": 4.0,
            "song_offset_hint": 5.0,
            "fit_start": 0.0,
            "fit_stop": 7.0,
            "timing_start": 0.5,
            "syllable_spans": [],
            "rhythm_spans": [],
            "hold_spans": [],
            "anchors": [],
            "contour_spans": [],
        },
        "section": {"slope": 0.9, "intercept": 42.0, "pre_roll": 1.0, "length": 20.0},
        "mix": {
            "lifts": [],
            "lead_db": -3.5,
            "backing_db": -1.5,
            "master_db": 1.2,
            "fade_in": 0.2,
            "fade_out_start": 19.0,
            "fade_out": 0.6,
        },
        "dereverb": {"taps": 30, "window": 1024, "hop": 256, "delay": 3},
        "captions": {"binary": "../app/bin", "work_dir": "cap", "data_dir": "cap/data"},
        "video": {
            "font": "/fonts/face.ttc",
            "foreground_y": 380,
            "caption_center_y": 1540,
            "fps": 24,
        },
    }


def test_relative_paths_resolve_against_the_root_and_absolute_ones_stay() -> None:
    config = parse_cover_config(valid_data(), root=Path("/song"))
    assert config.paths.acapella_stem == Path("/song/stems/a.wav")
    assert config.captions.binary == Path("/song/../app/bin")
    assert config.video.font == Path("/fonts/face.ttc")


def test_values_are_converted_to_their_settings() -> None:
    config = parse_cover_config(valid_data(), root=Path("/song"))
    assert config.lyrics == ("first", "second")
    assert config.duration == 20.0
    assert config.mix.lead_db == -3.5
    assert config.dereverb.hop == 256
    assert config.section.slope == 0.9
    assert config.align.song_offset_hint == 5.0
    assert config.video.fps == 24


def test_load_reads_the_file_and_anchors_paths_at_its_folder(tmp_path: Path) -> None:
    path = tmp_path / "cover.json"
    path.write_text(json.dumps(valid_data()), encoding="utf-8")
    config = load_cover_config(path)
    assert config.paths.render_dir == tmp_path.resolve() / "render"


def test_load_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Cannot read cover config"):
        load_cover_config(tmp_path / "missing.json")


def test_load_rejects_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "cover.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ReplayError, match="Cannot read cover config"):
        load_cover_config(path)


def test_rejects_an_unknown_top_key() -> None:
    with pytest.raises(ReplayError, match="must have exactly"):
        parse_cover_config({**valid_data(), "extra": 1}, root=Path("/song"))


def test_rejects_a_section_with_a_missing_key() -> None:
    with pytest.raises(ReplayError, match="section must have exactly"):
        parse_cover_config({**valid_data(), "section": {"slope": 1.0}}, root=Path("/song"))


def test_syllable_spans_are_read_as_pairs() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["syllable_spans"] = [[1, 2.5]]
    assert parse_cover_config(data, root=Path("/song")).align.syllable_spans == ((1.0, 2.5),)


def test_rhythm_spans_are_read_as_pairs() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["rhythm_spans"] = [[0.5, 7]]
    assert parse_cover_config(data, root=Path("/song")).align.rhythm_spans == ((0.5, 7.0),)


def test_mix_lifts_are_read_as_pairs() -> None:
    data = valid_data()
    assert isinstance(data["mix"], dict)
    data["mix"]["lifts"] = [[14, 15.5]]
    assert parse_cover_config(data, root=Path("/song")).mix.lifts == ((14.0, 15.5),)


def test_hold_spans_are_read_as_pairs() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["hold_spans"] = [[10.5, 11]]
    assert parse_cover_config(data, root=Path("/song")).align.hold_spans == ((10.5, 11.0),)


def test_anchors_may_land_earlier_than_their_source() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["anchors"] = [[2, 1.5]]
    assert parse_cover_config(data, root=Path("/song")).align.anchors == ((2.0, 1.5),)


def test_contour_spans_must_run_forward() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["contour_spans"] = [[2, 1.5]]
    with pytest.raises(ReplayError, match="contour_spans must run forward"):
        parse_cover_config(data, root=Path("/song"))


def test_rejects_rhythm_spans_under_their_own_name() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["rhythm_spans"] = 1
    with pytest.raises(ReplayError, match="rhythm_spans must be a list"):
        parse_cover_config(data, root=Path("/song"))


def test_rejects_syllable_spans_that_are_not_a_list() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["syllable_spans"] = 1
    with pytest.raises(ReplayError, match="syllable_spans must be a list"):
        parse_cover_config(data, root=Path("/song"))


def test_rejects_a_syllable_span_without_two_values() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["syllable_spans"] = [[1]]
    with pytest.raises(ReplayError, match=r"\[start, stop\] pairs"):
        parse_cover_config(data, root=Path("/song"))


def test_rejects_a_syllable_span_running_backward() -> None:
    data = valid_data()
    assert isinstance(data["align"], dict)
    data["align"]["syllable_spans"] = [[2, 1]]
    with pytest.raises(ReplayError, match="must run forward"):
        parse_cover_config(data, root=Path("/song"))


def test_rejects_a_boolean_number() -> None:
    with pytest.raises(ReplayError, match="duration must be a number"):
        parse_cover_config({**valid_data(), "duration": True}, root=Path("/song"))


def test_rejects_a_non_positive_duration() -> None:
    with pytest.raises(ReplayError, match="duration must be positive"):
        parse_cover_config({**valid_data(), "duration": 0}, root=Path("/song"))


def test_rejects_a_fractional_count() -> None:
    dereverb = {"taps": 1.5, "window": 1024, "hop": 256, "delay": 3}
    with pytest.raises(ReplayError, match="taps must be a positive integer"):
        parse_cover_config({**valid_data(), "dereverb": dereverb}, root=Path("/song"))


def test_rejects_a_hop_as_large_as_the_window() -> None:
    dereverb = {"taps": 3, "window": 256, "hop": 256, "delay": 3}
    with pytest.raises(ReplayError, match="hop must be smaller than window"):
        parse_cover_config({**valid_data(), "dereverb": dereverb}, root=Path("/song"))


def test_rejects_an_empty_path() -> None:
    captions = {"binary": "", "work_dir": "cap", "data_dir": "cap/data"}
    with pytest.raises(ReplayError, match="binary must be a non-empty path"):
        parse_cover_config({**valid_data(), "captions": captions}, root=Path("/song"))


def test_rejects_empty_lyrics() -> None:
    with pytest.raises(ReplayError, match="lyrics must be a non-empty list"):
        parse_cover_config({**valid_data(), "lyrics": []}, root=Path("/song"))


def test_rejects_a_blank_lyric_line() -> None:
    with pytest.raises(ReplayError, match="lyrics must hold non-empty strings"):
        parse_cover_config({**valid_data(), "lyrics": ["ok", " "]}, root=Path("/song"))
