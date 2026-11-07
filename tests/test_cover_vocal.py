import numpy as np
import pytest
from numpy.typing import NDArray

from replay import cover_vocal
from replay.core import ReplayError
from replay.cover_config import DereverbSettings


def test_dereverberate_lowers_a_late_echo() -> None:
    dry = np.random.default_rng(5).normal(size=8000)
    dry[4000:] = 0.0
    wet = dry.copy()
    wet[256:] += 0.6 * dry[:-256]
    settings = DereverbSettings(taps=8, window=256, hop=64, delay=2)
    result = cover_vocal.dereverberate(wet, settings)
    assert len(result) == 8000
    assert np.sqrt((wet[4040:4220] ** 2).mean()) > 0.6
    assert np.sqrt((result[4040:4220] ** 2).mean()) < 0.55


def test_dereverberate_rejects_non_finite_samples(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(bin_frames: NDArray[np.float64], _: DereverbSettings) -> NDArray[np.float64]:
        return np.full_like(bin_frames, np.nan)

    monkeypatch.setattr(cover_vocal, "_wpe_bin", broken)
    settings = DereverbSettings(taps=2, window=64, hop=16, delay=1)
    with pytest.raises(ReplayError, match="non-finite"):
        cover_vocal.dereverberate(np.ones(256), settings)


def test_repair_breaks_returns_unvoiced_input_as_it_is() -> None:
    samples = np.ones(44100)
    result, spans = cover_vocal.repair_breaks(samples, np.full(100, np.nan))
    assert result is samples
    assert spans == 0


def test_repair_breaks_leaves_a_steady_voice_alone() -> None:
    positions = np.arange(44100)
    samples = 0.2 * np.sin(2 * np.pi * 220 * positions / 44100)
    samples += 0.1 * np.sin(2 * np.pi * 440 * positions / 44100)
    result, spans = cover_vocal.repair_breaks(samples, np.full(100, 57.0))
    assert spans == 0
    assert np.array_equal(result, samples)


def test_repair_breaks_cancels_period_doubling_and_keeps_the_rest() -> None:
    positions = np.arange(44100)
    samples = 0.2 * np.sin(2 * np.pi * 220 * positions / 44100)
    samples[22050:26460] += 0.15 * np.sin(2 * np.pi * 110 * positions[22050:26460] / 44100)
    midi = np.full(100, 57.0)
    result, spans = cover_vocal.repair_breaks(samples, midi)
    assert spans == 1
    half = np.sin(2 * np.pi * 110 * positions[23500:25000] / 44100)
    assert abs(np.dot(samples[23500:25000], half)) > 100
    assert abs(np.dot(result[23500:25000], half)) < 10
    assert np.array_equal(result[:15000], samples[:15000])
    assert np.array_equal(result[35000:], samples[35000:])


def test_repair_breaks_skips_a_quiet_frame_a_long_pitch_hole_and_a_high_voice() -> None:
    positions = np.arange(44100)
    quiet = 0.001 * np.sin(2 * np.pi * 220 * positions / 44100)
    assert cover_vocal.repair_breaks(quiet, np.full(100, 57.0))[1] == 0
    high = 0.2 * np.sin(2 * np.pi * 800 * positions / 44100)
    assert cover_vocal.repair_breaks(high, np.full(100, 79.0))[1] == 0
    holed = np.full(100, np.nan)
    holed[0] = 57.0
    doubled = 0.2 * np.sin(2 * np.pi * 220 * positions / 44100)
    doubled[22050:26460] += 0.15 * np.sin(2 * np.pi * 110 * positions[22050:26460] / 44100)
    assert cover_vocal.repair_breaks(doubled, holed)[1] == 0


def test_reduce_room_lowers_a_quiet_gap_and_keeps_the_voice() -> None:
    tone = 0.2 * np.sin(2 * np.pi * 500 * np.arange(88200) / 44100)
    tone[44100:] *= 0.03
    result, deepest = cover_vocal.reduce_room(tone)
    assert deepest == pytest.approx(6.0, abs=0.01)
    assert np.sqrt((result[75000:85000] ** 2).mean()) == pytest.approx(0.00213, abs=0.00002)
    assert np.sqrt((result[10000:30000] ** 2).mean()) == pytest.approx(0.14137, abs=0.00002)


def test_reduce_room_leaves_a_tone_above_the_band() -> None:
    tone = 0.2 * np.sin(2 * np.pi * 5000 * np.arange(44100) / 44100)
    result, _ = cover_vocal.reduce_room(tone)
    assert np.abs(result - tone)[2000:-2000].max() < 0.002


def test_reduce_room_holds_through_a_short_dip_inside_a_word() -> None:
    tone = 0.2 * np.sin(2 * np.pi * 500 * np.arange(88200) / 44100)
    tone[44100:44541] *= 0.03
    result, deepest = cover_vocal.reduce_room(tone)
    assert deepest == 0.0
    assert np.abs(result - tone).max() < 1e-9


def test_tame_bands_lowers_a_harmonic_that_outweighs_the_mids() -> None:
    positions = np.arange(88200)
    high = 0.2 * np.sin(2 * np.pi * 2400 * positions / 44100)
    voice = 0.1 * np.sin(2 * np.pi * 800 * positions / 44100) + high
    voice[:44100] *= 0.1
    result, deepest = cover_vocal.tame_bands(voice)
    assert deepest == pytest.approx(6.0, abs=0.01)
    assert np.dot(result[50000:80000], high[50000:80000]) / np.dot(
        high[50000:80000], high[50000:80000]
    ) == pytest.approx(0.592, abs=0.01)


def test_tame_bands_keeps_a_voice_with_quiet_harmonics() -> None:
    positions = np.arange(88200)
    voice = 0.3 * np.sin(2 * np.pi * 800 * positions / 44100)
    voice += 0.03 * np.sin(2 * np.pi * 2400 * positions / 44100)
    voice[:44100] *= 0.1
    result, _ = cover_vocal.tame_bands(voice)
    assert np.abs(result - voice)[2000:-2000].max() < 1e-3


def test_tame_bands_lowers_only_the_fixed_peak_above_the_harmonics() -> None:
    noise = np.fft.rfft(np.random.default_rng(3).normal(size=88200))
    bins = np.fft.rfftfreq(88200, 1 / 44100)
    slope = 0.3 / np.maximum(bins, 300) * 300
    fixed_peak = np.where((bins > 4300) & (bins < 5200), 3.0, 1.0)
    low_peak = np.where((bins > 1900) & (bins < 2300), 2.0, 1.0)
    voice = np.fft.irfft(noise * slope * fixed_peak * low_peak, 88200)
    voice[:44100] *= 0.1
    result, deepest = cover_vocal.tame_bands(voice)
    assert deepest == pytest.approx(1.32, abs=0.01)
    bins_loud = np.fft.rfftfreq(40000, 1 / 44100)
    before = np.abs(np.fft.rfft(voice[46000:86000])) ** 2
    after = np.abs(np.fft.rfft(result[46000:86000])) ** 2
    near_peak = (bins_loud > 4500) & (bins_loud < 5000)
    near_low = (bins_loud > 2000) & (bins_loud < 2200)
    assert 10 * np.log10(after[near_peak].sum() / before[near_peak].sum()) == pytest.approx(
        -0.8, abs=0.1
    )
    assert 10 * np.log10(after[near_low].sum() / before[near_low].sum()) == pytest.approx(
        0.0, abs=0.1
    )


def test_tame_bands_leaves_a_spoken_vowel_its_high_formant() -> None:
    """Cutting 2-4 kHz of a spoken /i/ took the detail out of a talked line."""
    positions = np.arange(88200)
    high = 0.2 * np.sin(2 * np.pi * 2400 * positions / 44100)
    voice = 0.1 * np.sin(2 * np.pi * 800 * positions / 44100) + high
    voice[:44100] *= 0.1
    spoken = np.ones(200, dtype=bool)
    result, deepest = cover_vocal.tame_bands(voice, spoken=spoken)
    assert deepest == 0.0
    assert np.abs(result - voice)[2000:-2000].max() < 1e-9


def test_tame_bands_cuts_only_outside_the_spoken_frames() -> None:
    positions = np.arange(88200)
    high = 0.2 * np.sin(2 * np.pi * 2400 * positions / 44100)
    voice = 0.1 * np.sin(2 * np.pi * 800 * positions / 44100) + high
    voice[:44100] *= 0.1
    spoken = np.zeros(200, dtype=bool)
    spoken[100:150] = True
    result, deepest = cover_vocal.tame_bands(voice, spoken=spoken)
    assert deepest == pytest.approx(6.0, abs=0.01)
    assert np.abs(result - voice)[48000:62000].max() < 1e-9
    assert np.abs(result[72000:86000]).max() < 0.75 * np.abs(voice[72000:86000]).max()


def test_ride_keeps_a_steady_level() -> None:
    tone = 0.1 * np.sin(2 * np.pi * 500 * np.arange(44100) / 44100)
    result, threshold, deepest = cover_vocal.ride(tone)
    assert threshold == pytest.approx(-15.0, abs=0.1)
    assert deepest == 0.0
    assert np.array_equal(result, tone)


def test_ride_lowers_a_burst_before_it_sounds() -> None:
    tone = 0.05 * np.sin(2 * np.pi * 500 * np.arange(44100) / 44100)
    tone[22050:26460] *= 4
    result, _, deepest = cover_vocal.ride(tone)
    assert deepest == pytest.approx(1.35, abs=0.01)
    assert np.abs(result[24000:25000]).max() == pytest.approx(0.171, abs=0.002)
    assert np.abs(result[:10000]).max() == pytest.approx(0.05, abs=0.001)


def test_fix_vocal_reports_both_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_cut(
        samples: NDArray[np.float64], *, spoken: NDArray[np.bool_]
    ) -> tuple[NDArray[np.float64], float]:
        assert spoken.tolist() == [True]
        return samples * 2, 3.0

    def fake_ride(samples: NDArray[np.float64]) -> tuple[NDArray[np.float64], float, float]:
        return samples + 1, -17.0, 4.0

    monkeypatch.setattr(cover_vocal, "tame_bands", fake_cut)
    monkeypatch.setattr(cover_vocal, "ride", fake_ride)
    fixed = cover_vocal.fix_vocal(np.array([1.0]), spoken=np.array([True]))
    assert fixed.samples.tolist() == [3.0]
    assert fixed.band_max_cut_db == 3.0
    assert fixed.ride_threshold_db == -17.0
    assert fixed.ride_max_db == 4.0
