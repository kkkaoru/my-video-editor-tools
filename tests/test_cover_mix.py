import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_mix
from replay.core import ReplayError
from replay.cover_config import CoverConfig, MixLevels, SectionTiming, parse_cover_config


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
            "lyrics": ["line"],
            "duration": 20.5,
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
            "section": {"slope": 0.8, "intercept": 40.0, "pre_roll": 1.0, "length": 10.0},
            "mix": {
                "lifts": [],
                "lead_db": -3.5,
                "backing_db": -1.5,
                "master_db": 1.2,
                "fade_in": 0.2,
                "fade_out_start": 19.0,
                "fade_out": 0.5,
            },
            "dereverb": {"taps": 1, "window": 8, "hop": 4, "delay": 1},
            "captions": {"binary": "bin", "work_dir": "cap", "data_dir": "data"},
            "video": {"font": "f.ttc", "foreground_y": 1, "caption_center_y": 1, "fps": 24},
        },
        root=root,
    )


def test_stretch_section_cuts_stretches_trims_and_cleans(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "song.wav"
    output = tmp_path / "sec.wav"
    calls: list[tuple[str, ...]] = []

    def fake_ffmpeg(*arguments: str) -> None:
        calls.append(arguments)
        Path(arguments[-1]).touch()

    def fake_tool(command: tuple[str, ...]) -> bytes:
        calls.append(command)
        Path(command[-1]).touch()
        return b""

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_mix, "run_tool", fake_tool)
    timing = SectionTiming(slope=0.8, intercept=40.0, pre_roll=1.0, length=10.0)
    cover_mix.stretch_section(source, output, timing=timing)
    assert calls[0][:4] == ("-ss", "39.2", "-t", "9.600000000000001")
    assert calls[1][:7] == ("rubberband", "-q", "-2", "-c", "6", "-t", "1.25")
    assert calls[2][:4] == ("-ss", "1.0", "-t", "10.0")
    assert sorted(path.name for path in tmp_path.iterdir()) == ["sec.wav"]


def test_stretch_section_removes_intermediates_when_a_tool_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_ffmpeg(*arguments: str) -> None:
        Path(arguments[-1]).touch()

    def failing_tool(_: tuple[str, ...]) -> bytes:
        raise ReplayError("rubberband failed")

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_mix, "run_tool", failing_tool)
    timing = SectionTiming(slope=0.8, intercept=40.0, pre_roll=1.0, length=10.0)
    with pytest.raises(ReplayError, match="rubberband failed"):
        cover_mix.stretch_section(tmp_path / "song.wav", tmp_path / "sec.wav", timing=timing)
    assert list(tmp_path.iterdir()) == []


def test_section_stretches_the_backing_and_the_guide(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, str, float]] = []

    def fake_stretch(source: Path, output: Path, *, timing: SectionTiming) -> None:
        calls.append((source.name, output.name, timing.slope))

    monkeypatch.setattr(cover_mix, "stretch_section", fake_stretch)
    cover_mix.section(make_config(tmp_path))
    assert calls == [("b.wav", "oke-sec.wav", 0.8), ("g.wav", "guide-sec.wav", 0.8)]
    assert (tmp_path / "render").is_dir()


def test_mix_graph_ducks_only_the_centre_of_the_voice_band_and_applies_the_levels() -> None:
    levels = MixLevels(
        lead_db=-3.5, backing_db=-1.5, master_db=1.2, fade_in=0.2, fade_out_start=19.0, fade_out=0.5
    )
    graph = cover_mix.mix_graph(levels)
    assert "volume=-3.5dB,anull,pan=stereo|c0=c0|c1=c0,asplit[v][key0]" in graph
    assert "[key0]highpass=f=250,lowpass=f=5000,compand=attacks=0.005:decays=0.2:" in graph
    assert "acrossover=split=250 5000[lo][mid][hi]" in graph
    assert "[centre][keym]sidechaincompress=threshold=0.08:ratio=2.5" in graph
    assert (
        "[ducked][sides]join=inputs=2:channel_layout=stereo,pan=stereo|c0=c0+c1|c1=c0-c1[midd]"
        in graph
    )
    assert "[hi]volume=2dB[top]" in graph
    assert "[lo][midd][top]amix=inputs=3" in graph
    assert "afade=t=in:d=0.2,afade=t=out:st=19.0:d=0.5,volume=-1.5dB,anull[o]" in graph
    assert "volume=1.2dB,alimiter=limit=0.84" in graph


def test_mix_graph_puts_each_gain_on_its_own_stem() -> None:
    levels = MixLevels(
        lead_db=-3.5, backing_db=-1.5, master_db=1.2, fade_in=0.2, fade_out_start=19.0, fade_out=0.5
    )
    graph = cover_mix.mix_graph(levels, voice="VOICE", backing="BACKING")
    assert "volume=-3.5dB,VOICE,pan=stereo" in graph
    assert "volume=-1.5dB,BACKING[o]" in graph


def test_clause_gains_bring_each_clause_to_the_mean() -> None:
    tone = np.sin(2 * np.pi * 1000 * np.arange(88200) / 44100)
    tone[:44100] *= 0.1
    tone[44100:] *= 0.14
    gains = cover_mix.clause_gains(tone, clauses=[(0.0, 1.0), (1.0, 2.0)])
    assert gains == pytest.approx((1.46, -1.46), abs=0.01)


def test_clause_gains_stop_at_the_limit() -> None:
    tone = np.sin(2 * np.pi * 1000 * np.arange(88200) / 44100)
    tone[:44100] *= 0.1
    tone[44100:] *= 0.01
    gains = cover_mix.clause_gains(tone, clauses=[(0.0, 1.0), (1.0, 2.0)])
    assert gains == (-3.0, 3.0)


def test_clause_gains_ignore_what_lies_below_the_audible_band() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(88200) / 44100)
    tone[44100:] += 0.5 * np.sin(2 * np.pi * 50 * np.arange(44100) / 44100)
    gains = cover_mix.clause_gains(tone, clauses=[(0.0, 1.0), (1.0, 2.0)])
    assert gains == pytest.approx((0.0, 0.0), abs=0.01)


def test_quiet_margin_reads_the_quiet_part_and_skips_silence() -> None:
    tone = np.sin(2 * np.pi * 1000 * np.arange(132300) / 44100)
    voice = tone.copy()
    voice[:44100] *= 0.1
    voice[44100:88200] *= 0.01
    voice[88200:] = 0.0
    backing = 0.01 * tone
    assert cover_mix._quiet_margin(voice, backing, start=0.0, end=3.0) == pytest.approx(
        0.0, abs=0.01
    )


def test_backing_gains_lower_a_small_margin_and_raise_only_a_clear_surplus() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(132300) / 44100)
    gains = cover_mix.backing_gains(
        tone,
        tone,
        clauses=[(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)],
        voice_gains=(0.0, 2.0, 4.0),
    )
    assert gains == pytest.approx((-2.0, 0.0, 0.0), abs=0.01)


def test_backing_gains_stop_at_the_limit() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(132300) / 44100)
    gains = cover_mix.backing_gains(
        tone,
        tone,
        clauses=[(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)],
        voice_gains=(0.0, 0.0, 30.0),
    )
    assert gains == pytest.approx((-3.0, -3.0, 1.5), abs=0.01)


def test_gain_filter_moves_only_in_the_gap_between_clauses() -> None:
    assert cover_mix.gain_filter((1.0, -1.0), clauses=[(0.0, 1.0), (2.0, 3.0)]) == (
        "asetnsamples=n=256,"
        "volume='pow(10,(1.000-2.000*clip((t-1.500)/0.12+0.5,0,1))/20)':eval=frame"
    )


def test_mix_measures_the_clauses_and_mixes_again_with_their_gains(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_ffmpeg(*arguments: str, timeout: float) -> None:
        assert timeout == 30.0
        calls.append(arguments)

    def fake_lines(_: CoverConfig) -> list[tuple[float, float]]:
        return [(0.0, 1.0), (2.0, 3.0)]

    def fake_read(path: Path) -> NDArray[np.float64]:
        tone = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(132300) / 44100)
        if path.name == "mix.oke.wav":
            tone[88200:] *= 0.5
        return tone

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_mix, "fitted_lines", fake_lines)
    monkeypatch.setattr(cover_mix, "read_mono", fake_read)
    cover_mix.mix(make_config(tmp_path))
    assert len(calls) == 2
    first, second = calls
    assert first[first.index("-filter_complex") + 1].count("anull") == 2
    assert second[second.index("-filter_complex") + 1].count("anull") == 0
    assert (
        "volume=-1.5dB,asetnsamples=n=256,"
        "volume='pow(10,(-3.000+3.010*clip((t-1.500)/0.12+0.5,0,1))/20)':eval=frame[o]"
        in second[second.index("-filter_complex") + 1]
    )
    assert second.count("-t") == 3
    assert second.count("20.5") == 3
    assert [Path(item).name for item in second if item.endswith(".wav")] == [
        "lead.wav",
        "oke-sec.wav",
        "mix.wav",
        "mix.vox.wav",
        "mix.oke.wav",
    ]


def test_mix_runs_again_when_ffmpeg_does_not_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs: list[float] = []

    def fake_ffmpeg(*_: str, timeout: float) -> None:
        runs.append(timeout)
        if len(runs) == 1:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

    def fake_lines(_: CoverConfig) -> list[tuple[float, float]]:
        return [(0.0, 1.0), (2.0, 3.0)]

    def fake_read(_: Path) -> NDArray[np.float64]:
        return 0.1 * np.sin(2 * np.pi * 1000 * np.arange(132300) / 44100)

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_mix, "fitted_lines", fake_lines)
    monkeypatch.setattr(cover_mix, "read_mono", fake_read)
    cover_mix.mix(make_config(tmp_path))
    assert runs == [30.0, 30.0, 30.0]


def test_mix_fails_after_every_attempt_times_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs: list[float] = []

    def fake_ffmpeg(*_: str, timeout: float) -> None:
        runs.append(timeout)
        raise subprocess.TimeoutExpired("ffmpeg", timeout)

    def fake_lines(_: CoverConfig) -> list[tuple[float, float]]:
        return [(0.0, 1.0)]

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(cover_mix, "fitted_lines", fake_lines)
    with pytest.raises(ReplayError, match="did not finish the mix in 10 attempts"):
        cover_mix.mix(make_config(tmp_path))
    assert len(runs) == 10


def test_mix_asks_for_the_captions_stage_before_any_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runs: list[float] = []

    def fake_ffmpeg(*_: str, timeout: float) -> None:
        runs.append(timeout)

    monkeypatch.setattr(cover_mix, "ffmpeg", fake_ffmpeg)
    with pytest.raises(ReplayError, match="Run the captions stage first"):
        cover_mix.mix(make_config(tmp_path))
    assert runs == []
