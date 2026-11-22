"""A movie ends on its last vowel drawn out from its own steady periods while it fades, its picture
held to the new end."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from replay import ending_fade
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"
RATE = 16000
PERIOD = 80  # 200 Hz
# (frequency, bandwidth, amplitude) of three formants
NASAL = ((250.0, 60.0, 1.0), (1200.0, 300.0, 0.05), (2500.0, 400.0, 0.02))
VOWEL_I = ((300.0, 60.0, 1.0), (2300.0, 120.0, 0.5), (3000.0, 200.0, 0.3))


def nasal_into_i(nasal: int = 40, turn: int = 6, steady: int = 8) -> np.ndarray:
    """Glottal pulses every PERIOD samples from 0.2 s, each ringing its formants for 12 ms:
    ``nasal`` periods shaped like ん, ``turn`` turning into い, then ``steady`` periods of い."""
    count = nasal + turn + steady
    mix = np.clip((np.arange(count) - nasal + 1) / (turn + 1), 0.0, 1.0)[:, None, None]
    shapes = (1 - mix) * np.array(NASAL) + mix * np.array(VOWEL_I)
    frequency, bandwidth, amplitude = shapes[..., 0:1], shapes[..., 1:2], shapes[..., 2:3]
    ring = np.arange(round(0.012 * RATE)) / RATE
    pulses = (amplitude * np.exp(-np.pi * bandwidth * ring)
              * np.sin(2 * np.pi * frequency * ring)).sum(axis=1)  # fmt: skip
    starts = round(0.2 * RATE) + np.arange(count) * PERIOD
    out = np.zeros(starts[-1] + len(ring))
    np.add.at(out, starts[:, None] + np.arange(len(ring)), pulses)
    peak = float(np.abs(out).max())
    return 0.3 * out / peak


def test_the_periods_drawn_out_are_the_steady_vowel_after_the_turn() -> None:
    marks = ending_fade.vowel_periods(nasal_into_i(), RATE)
    # The い from its pulse at 6880, and the last turning period (6/7 い, within ENVELOPE_DB); the
    # rest of the turn and the ん are left out. The join is the last full period's mark.
    assert marks.tolist() == [6817, 6896, 6976, 7056, 7136, 7216]


def test_a_vowel_with_too_few_steady_periods_is_refused() -> None:
    with pytest.raises(ReplayError, match="too few steady periods to draw out \\(1\\)"):
        ending_fade.vowel_periods(nasal_into_i(steady=2), RATE)
    with pytest.raises(ReplayError, match="too few periods to draw out \\(1\\)"):
        ending_fade.steady(nasal_into_i(), RATE, np.array([6896, 6976, 7056]))


def test_the_marks_sit_a_period_apart_on_the_same_peak() -> None:
    signal = nasal_into_i()
    marks = ending_fade.pitch_marks(signal, PERIOD, 3500, 6350)  # the ん
    assert np.unique(np.diff(marks)).tolist() == [80]
    assert float(signal[marks].min()) == pytest.approx(float(signal[marks].max()), rel=0.01)
    with pytest.raises(ReplayError, match="Too little sound"):
        ending_fade.pitch_marks(signal, PERIOD, 0, 100)


def test_named_vowels_take_the_periods_inside() -> None:
    signal = nasal_into_i()
    marks = ending_fade.vowel_periods(signal, RATE, (0.43, 0.465))
    assert marks.tolist() == [6976, 7056, 7136, 7216, 7296, 7376]
    with pytest.raises(ReplayError, match="Nothing voiced inside"):
        ending_fade.vowel_periods(np.zeros(RATE), RATE, (0.4, 0.45))
    with pytest.raises(ReplayError, match="holds too few periods"):
        ending_fade.vowel_periods(signal, RATE, (0.452, 0.463))


def test_the_vowel_goes_on_from_its_last_period_falling_in_pitch_and_level() -> None:
    source = nasal_into_i()
    audio = np.stack([source, source], axis=1).astype(np.float32)
    marks = ending_fade.vowel_periods(source, RATE)
    made = ending_fade.drawn_out(audio, RATE, marks, 0.5)
    join = 7216
    assert len(made) == join + 8000
    assert np.array_equal(made[:join], audio[:join])
    tenths = made[join : join + 8000, 0].astype(np.float64).reshape(10, 800)
    levels = 10 * np.log10((tenths**2).mean(axis=1))
    assert np.all(np.diff(levels) < 0)  # falling all the way
    assert levels[0] - levels[2] == pytest.approx(9.4, abs=1.0)  # 6 dB and more in 150 ms
    assert float(np.abs(made[-1]).max()) < 1e-6
    _, _, start_lag = ending_fade.voicing(tenths[0], RATE)
    _, _, end_lag = ending_fade.voicing(tenths[7], RATE)
    assert float(np.median(start_lag)) == pytest.approx(80, abs=1.5)  # the voice's own 200 Hz
    # 350-400 ms in, three quarters of the way down: about 1.1 semitones lower.
    assert float(np.median(end_lag)) == pytest.approx(85, abs=1.5)
    seam = float(np.abs(np.diff(made[join - 160 : join + 160, 0])).max())
    assert seam <= 1.05 * float(np.abs(np.diff(source[marks[0] : join])).max())


def test_drawing_out_needs_periods_room_and_time() -> None:
    audio = np.stack([nasal_into_i()] * 2, axis=1).astype(np.float32)
    with pytest.raises(ReplayError, match="Cannot draw 2 periods out over 0.5 s"):
        ending_fade.drawn_out(audio, RATE, np.array([7284, 7364]), 0.5)
    with pytest.raises(ReplayError, match="Cannot draw 3 periods out over 0.01 s"):
        ending_fade.drawn_out(audio, RATE, np.array([7204, 7284, 7364]), 0.01)
    with pytest.raises(ReplayError, match="windows run past the sound"):
        ending_fade.drawn_out(audio, RATE, np.array([40, 120, 200]), 0.5)


def test_the_fade_falls_in_decibels_then_to_silence() -> None:
    gain = ending_fade.fade(1000, 10000)
    assert gain[0] == 1.0 and len(gain) == 1000
    assert float(gain[400]) == pytest.approx(10 ** (-22.5 / 20), rel=0.01)  # halfway: -22.5 dB
    assert float(gain[800]) == pytest.approx(10 ** (-45 / 20), rel=0.001)
    assert float(gain[-1]) < 1e-5
    fade = ending_fade.raised_cosine(100)
    assert fade[0] == 1.0 and fade[50] == pytest.approx(0.5)


def test_the_movie_must_end_on_a_voice() -> None:
    with pytest.raises(ReplayError, match="too short"):
        ending_fade.last_voiced(np.zeros(10), RATE)
    with pytest.raises(ReplayError, match="without a voiced sound"):
        ending_fade.last_voiced(np.zeros(RATE), RATE)


def movie(path: Path, *, audio: bool = True) -> Path:
    """A 1 s, 30 fps movie whose sound is a tone (a vowel to the end)."""
    sound = ["-f", "lavfi", "-i", "sine=f=220:d=1:sample_rate=48000", "-c:a", "aac"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x112:rate=30:d=1",
         *(sound if audio else []), "-c:v", "libx264", "-shortest", str(path)],
        check=True,
    )  # fmt: skip
    return path


def plan_beside(path: Path) -> Path:
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    page = {"x": 0, "y": 600.0}
    titles = [
        {**page, "text": "あい", "startFrame": 0, "endFrame": 10, "graphemeFrames": [0, 3]},
        {**page, "text": "うえ", "startFrame": 12, "endFrame": 30, "graphemeFrames": [12, 15]},
    ]
    plan = {**base, "nameplate": None, "movie": path.name, "frames": 30, "titles": titles}
    target = path.with_name(f"{path.stem}.captions.json")
    target.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    return target


def test_a_movie_ends_on_its_drawn_out_vowel_with_its_captions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ending_fade, "VIDEO_CODEC", ("-c:v", "libx264"))
    source = movie(tmp_path / "clip.mp4")
    plan_beside(source)
    first, join = ending_fade.ended(source, source, hold=0.5)
    assert join == pytest.approx(0.98, abs=0.02) and join - first == pytest.approx(0.05, abs=0.01)
    frames, fps, rate, channels = ending_fade.movie_shape(source, "ffprobe")
    assert (frames, fps, rate, channels) == (45, 30.0, 48000, 1)
    plan = json.loads(source.with_name("clip.captions.json").read_text(encoding="utf-8"))
    assert plan["frames"] == 45 and [title["endFrame"] for title in plan["titles"]] == [10, 45]
    assert (
        source.with_suffix(".srt")
        .read_text(encoding="utf-8")
        .endswith("00:00:00,400 --> 00:00:01,500\nうえ\n\n")
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "clip.captions.json", "clip.mp4", "clip.srt",
    ]  # fmt: skip


def test_an_ending_within_the_picture_keeps_the_frames(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = movie(tmp_path / "clip.mp4")
    output = tmp_path / "ended.mp4"
    assert (
        ending_fade.main(["--vowel", "0.2", "0.3", "--hold", "0.3", str(source), str(output)]) == 0
    )
    frames, *_ = ending_fade.movie_shape(output, "ffprobe")
    assert frames == 30 and not output.with_suffix(".srt").exists()
    assert capsys.readouterr().out.startswith("drew the periods from 0.2")


def test_a_movie_without_sound_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="one video and one audio stream"):
        ending_fade.movie_shape(movie(tmp_path / "silent.mp4", audio=False), "ffprobe")
