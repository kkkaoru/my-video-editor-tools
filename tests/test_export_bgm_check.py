"""Two music beds in one export are measured, not guessed."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest
from numpy.typing import NDArray

from replay import export_bgm_check
from replay.export_bgm_check import (
    RATE,
    WINDOW_SECONDS,
    bed_start_of,
    best_lag,
    cues_of,
    extract,
    judge,
    loop_of,
    misplaced,
    music_of,
    read_wav,
    restarts,
    speech_free,
)

# A 60 s span: one known music bed, one known library track, and windows long enough to fit.
SECONDS = 60
FRAMES = SECONDS * RATE


def bed(seed: int, seconds: int = SECONDS) -> NDArray[np.float32]:
    """A steady music-like bed: a few detuned tones, so a fit has something to lock onto."""
    time = np.arange(seconds * RATE) / RATE
    rng = np.random.default_rng(seed)
    tones = [
        np.sin(2 * np.pi * frequency * time) * amplitude
        for frequency, amplitude in zip(
            rng.uniform(180, 900, 6), rng.uniform(0.05, 0.2, 6), strict=True
        )
    ]
    return np.sum(tones, axis=0).astype(np.float32)


def melody(seed: int, seconds: int = SECONDS) -> NDArray[np.float32]:
    """A bed whose notes change twice a second, so every place in it is told from the others."""
    rng = np.random.default_rng(seed)
    notes = rng.uniform(180, 900, 2 * seconds)
    index = np.minimum((np.arange(seconds * RATE) * 2 // RATE).astype(int), len(notes) - 1)
    time = np.arange(seconds * RATE) / RATE
    tones: NDArray[np.float32] = (0.2 * np.sin(2 * np.pi * notes[index] * time)).astype(np.float32)
    return tones


def test_two_beds_are_doubled() -> None:
    source = bed(1)
    library = bed(2)
    export = source + 0.3 * library
    one_bed, lines = judge(export, source, library, [])
    assert one_bed is False
    assert any("doubled=1" in line or "doubled=" in line for line in lines)


def test_one_bed_passes() -> None:
    source = bed(1)
    library = bed(2)
    one_bed, _ = judge(0.3 * library, source, library, [])
    assert one_bed is True


def test_a_piece_is_found_at_its_own_lag() -> None:
    source = bed(1, seconds=2 * SECONDS)
    library = bed(2)
    start = 20 * RATE
    export = source[start : start + FRAMES] + 0.3 * library
    one_bed, lines = judge(export, source, library, [])
    assert one_bed is False
    assert any("source_at=20.00s" in line for line in lines)


def test_speech_windows_are_left_out() -> None:
    assert speech_free(0, WINDOW_SECONDS, [(WINDOW_SECONDS, 2 * WINDOW_SECONDS)])
    assert not speech_free(1, WINDOW_SECONDS + 1, [(WINDOW_SECONDS, 2 * WINDOW_SECONDS)])


def test_a_quiet_export_is_not_judged() -> None:
    silent = np.zeros(FRAMES, dtype=np.float32)
    one_bed, lines = judge(silent, bed(1), bed(2), [])
    assert one_bed is True
    assert lines == ["no speech-free window to judge"]


def test_a_bed_that_starts_over_elsewhere_than_its_loop_is_flagged() -> None:
    """A piece whose bed begins at another place in the loop is the restart heard at a switch."""
    source = bed(1)
    library = melody(2)
    first, second = library[: 12 * RATE], library[30 * RATE : 42 * RATE]
    # The bed sits well under the voice, as a mixed export's does: a bed at the voice's own level
    # would be the doubling this check reports first.
    export = (0.5 * source[: 24 * RATE] + 0.05 * np.concatenate([first, second])).astype(np.float32)
    one_bed, lines = judge(export, source, library, [], loop=24.0)
    assert one_bed is False
    assert any("started over" in line for line in lines), lines


def test_a_bed_that_wraps_its_loop_carries_on() -> None:
    """Wrapping by the recorded loop is the bed carrying on, not a restart."""
    source = bed(1)
    library = melody(2)
    loop = library[: 24 * RATE]
    export = (0.5 * source[: 48 * RATE] + 0.05 * np.concatenate([loop, loop])).astype(np.float32)
    one_bed, lines = judge(export, source, library, [], loop=24.0)
    assert one_bed is True, lines
    assert any("bed_at=" in line for line in lines)


def test_a_bed_mixed_where_the_export_clock_puts_it_passes() -> None:
    """The loop is mixed at the export's own clock: no offset of it is heard but the clock's."""
    source = bed(1)
    library = melody(2)
    loop, bed_start = 24.0, 0.0
    looped = np.resize(library[: int(loop * RATE)], 48 * RATE)
    export = 0.5 * source[: 48 * RATE] + 0.05 * looped
    one_bed, lines = judge(export, source, library, [], loop=loop, bed_start=bed_start)
    assert one_bed is True, lines


def test_a_bed_mixed_at_another_offset_of_its_loop_is_flagged() -> None:
    """A bed a piece starts over at sits at an offset the export's clock does not give."""
    source = bed(1)
    library = melody(2)
    loop, bed_start = 24.0, 0.0
    looped = np.roll(np.resize(library[: int(loop * RATE)], 48 * RATE), -6 * RATE)
    export = 0.5 * source[: 48 * RATE] + 0.05 * looped
    one_bed, lines = judge(export, source, library, [], loop=loop, bed_start=bed_start)
    assert one_bed is False
    assert any("not where the export's clock" in line for line in lines), lines


def test_the_recorded_loop_and_track_are_read(tmp_path: Path) -> None:
    export = tmp_path / "join.mp4"
    export.with_suffix(".bgm.json").write_text(
        '{"file": "/library/a.m4a", "loop": {"start": 12.5, "length": 26.5}}',
        encoding="utf-8",
    )
    assert loop_of(export) == 26.5
    assert bed_start_of(export) == 12.5
    assert music_of(export) == tmp_path / "/library/a.m4a"
    (tmp_path / "b.m4a").write_bytes(b"")
    export.with_suffix(".bgm.json").write_text('{"file": "b.m4a"}', encoding="utf-8")
    assert music_of(export) == tmp_path / "b.m4a"
    assert loop_of(export) is None


def test_a_wav_of_another_rate_or_width_is_refused(tmp_path: Path) -> None:
    import wave

    path = tmp_path / "wrong.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(b"\x00\x00\x00\x00")
    with pytest.raises(ValueError, match="expected mono"):
        read_wav(path)


def test_extract_reports_what_ffmpeg_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import wave

    def written(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        with wave.open(str(destination), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(np.zeros(RATE, dtype=np.int16).tobytes())
        return subprocess.CompletedProcess([], 0, "", "")

    destination = tmp_path / "out.wav"
    monkeypatch.setattr(subprocess, "run", written)
    assert len(extract(tmp_path / "movie.mp4", destination)) == RATE

    def failed(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 1, "", "no audio stream")

    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(ValueError, match="no audio stream"):
        extract(tmp_path / "movie.mp4", destination)


def test_a_track_shorter_than_the_probe_is_padded() -> None:
    lag, match, rival = best_lag(bed(1, seconds=4), bed(1, seconds=2))
    assert lag == 0
    assert match > 0.5
    assert rival <= abs(match)


def test_a_silent_span_matches_nothing() -> None:
    silent = np.zeros(RATE, dtype=np.float32)
    loud = bed(3, seconds=1)
    assert export_bgm_check._cosine(silent, loud) == 0.0
    assert not export_bgm_check._correlate(silent.astype(np.float64), loud.astype(np.float64)).any()


def test_windows_under_speech_and_past_the_source_are_skipped() -> None:
    source = bed(1, seconds=SECONDS // 2)
    library = bed(2)
    export = (0.5 * library).astype(np.float32)
    covered, lines = judge(export, source, library, [(0.0, 60.0)])
    assert covered is True
    assert lines == ["no speech-free window to judge"]
    # The source is half the export's length: its last windows cannot align.
    covered, lines = judge(export, source, library, [])
    assert covered is True, lines
    assert any(line.startswith("windows=") for line in lines)


def test_an_export_that_lost_the_bgm_it_was_told_to_mix_fails() -> None:
    source = bed(1)
    one_bed, lines = judge(0.5 * source, source, bed(2), [], expect_bgm=True)
    assert one_bed is False
    assert "no library BGM heard under the export" in lines


def test_misplaced_leaves_an_unmeasurable_bed_alone() -> None:
    library = melody(2)
    export = np.zeros(8 * RATE, dtype=np.float32)
    assert misplaced(export, library, -1.0, 2.0) is None
    assert misplaced(export, library, 0.0, 0.0) is None
    assert misplaced(export, library, 0.0, 2.0) is None
    assert misplaced(np.zeros(1 * RATE, dtype=np.float32), library, 0.0, 2.0) is None


def test_restarts_without_a_recorded_loop() -> None:
    periodic = np.resize(melody(4, seconds=2), 8 * RATE).astype(np.float32)
    window = int(WINDOW_SECONDS * RATE)
    assert restarts(periodic, [(0.0, 10.0, 0.9), (2.0, 12.0, 0.9)], window) == []
    jumped = restarts(periodic, [(0.0, 10.0, 0.9), (2.0, 14.0, 0.9)], window)
    assert "jumped forward" in jumped[0]
    short = np.resize(melody(4, seconds=2), 4 * RATE).astype(np.float32)
    gone = restarts(short, [(0.0, 10.0, 0.9), (2.0, 11.0, 0.9)], window)
    assert "no loop to repeat" in gone[0]
    noise = np.random.default_rng(5).normal(0, 0.1, 8 * RATE).astype(np.float32)
    over = restarts(noise, [(0.0, 10.0, 0.9), (2.0, 11.0, 0.9)], window)
    assert "started over" in over[0]
    # A 0.25 s tone repeats at every length below: two jumps back of different lengths both
    # sound the same as earlier in the export, so the bed wraps by more than one loop.
    tick = np.resize(np.sin(2 * np.pi * 4 * np.arange(RATE // 4) / RATE), 8 * RATE)
    twice = restarts(
        tick.astype(np.float32), [(0.0, 10.0, 0.9), (2.0, 11.0, 0.9), (4.0, 11.5, 0.9)], window
    )
    assert "more than one loop" in twice[0]


def test_cues_come_from_the_exports_own_subtitles(tmp_path: Path) -> None:
    export = tmp_path / "join.mp4"
    assert cues_of(export) == []
    export.with_suffix(".srt").write_text(
        "1\n00:00:01,500 --> 00:00:03,000\nあ\n\n2\n00:00:04.000 --> 00:00:05.000\nい\n",
        encoding="utf-8",
    )
    assert cues_of(export) == [(1.5, 3.0), (4.0, 5.0)]
    assert export_bgm_check._seconds("1:2") == 0.0


def test_a_mark_that_is_absent_or_not_an_object_reads_nothing(tmp_path: Path) -> None:
    export = tmp_path / "join.mp4"
    assert music_of(export) is None
    assert loop_of(export) is None
    assert bed_start_of(export) is None
    export.with_suffix(".bgm.json").write_text("[]", encoding="utf-8")
    assert music_of(export) is None
    export.with_suffix(".bgm.json").write_text('{"file": "", "loop": 3}', encoding="utf-8")
    assert music_of(export) is None
    assert loop_of(export) is None
    assert bed_start_of(export) is None
    export.with_suffix(".bgm.json").write_text(
        '{"loop": {"length": 0, "start": -1}}', encoding="utf-8"
    )
    assert loop_of(export) is None
    assert bed_start_of(export) is None


def test_main_judges_the_export_against_its_recorded_track(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    export = tmp_path / "join.mp4"
    export.write_bytes(b"")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")
    library = tmp_path / "bgm.m4a"
    library.write_bytes(b"")
    export.with_suffix(".bgm.json").write_text('{"file": "bgm.m4a"}', encoding="utf-8")
    beds = {export: 0.5 * bed(2), source: bed(1), library: bed(2)}
    monkeypatch.setattr(export_bgm_check, "extract", lambda movie, _out: beds[movie])
    assert export_bgm_check.main([str(export), str(source), "--scratch", str(tmp_path / "s")]) == 0
    assert "PASS" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        export_bgm_check.main([str(export), "--scratch", str(tmp_path / "s")])


def test_main_refuses_a_library_bed_over_a_source_that_holds_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    export = tmp_path / "join.mp4"
    export.write_bytes(b"")
    export.with_suffix(".bgm.json").write_text('{"file": "bgm.m4a"}', encoding="utf-8")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")
    source.with_suffix(".bgm.json").write_text("{}", encoding="utf-8")
    assert export_bgm_check.main([str(export), str(source), "--scratch", str(tmp_path / "s")]) == 1
    assert "holds its own music bed" in capsys.readouterr().out


def test_main_passes_an_export_with_no_library_track(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    export = tmp_path / "join.mp4"
    export.write_bytes(b"")
    source = tmp_path / "source.mp4"
    source.write_bytes(b"")
    assert export_bgm_check.main([str(export), str(source), "--scratch", str(tmp_path / "s")]) == 0
    assert "no library BGM recorded" in capsys.readouterr().out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))


def test_a_quiet_bed_at_the_configured_level_is_heard() -> None:
    """A bed at the automatic level an export is configured with is still the bed.

    An automatic -18 dB bed sits at about 0.02 of its track, far under the fixed AUDIBLE scale,
    so the recorded place and gain are what measure it (user, 2026-11-28).
    """
    source = bed(1)
    library = melody(2)
    export = (source + 0.02 * library).astype(np.float32)
    one_bed, lines = judge(
        export,
        source,
        library,
        [],
        expect_bgm=True,
        loop=float(SECONDS),
        bed_start=0.0,
        bed_gain=0.02,
    )
    assert one_bed is True, lines
    summary = next(line for line in lines if line.startswith("bed="))
    measured = float(summary.split("=")[1].split()[0])
    assert 0.5 * 0.02 <= measured <= 2 * 0.02, summary


def test_an_export_that_lost_a_quiet_bed_fails() -> None:
    """The same export without its bed is not heard, however quiet the bed it was given."""
    source = bed(1)
    library = melody(2)
    one_bed, lines = judge(
        source,
        source,
        library,
        [],
        expect_bgm=True,
        loop=float(SECONDS),
        bed_start=0.0,
        bed_gain=0.02,
    )
    assert one_bed is False
    assert any("not the" in line or "no library BGM heard" in line for line in lines), lines


def test_a_bed_at_another_level_than_configured_fails() -> None:
    """A bed mixed at four times the configured gain is not the export that was configured."""
    source = bed(1)
    library = melody(2)
    export = (source + 0.08 * library).astype(np.float32)
    one_bed, lines = judge(
        export,
        source,
        library,
        [],
        expect_bgm=True,
        loop=float(SECONDS),
        bed_start=0.0,
        bed_gain=0.02,
    )
    assert one_bed is False
    assert any("it was configured with" in line for line in lines), lines


def test_expect_bgm_without_a_window_to_judge_fails() -> None:
    """An export told to carry the BGM, with nothing measured, is no evidence of one."""
    source = bed(1)
    one_bed, lines = judge(source, source, bed(2), [(0.0, float(SECONDS))], expect_bgm=True)
    assert one_bed is False
    assert "no window to judge the BGM the export was told to mix" in lines


def test_a_quiet_export_without_the_expectation_is_still_skipped() -> None:
    """Without the expectation a windowless export is still reported, not failed."""
    source = bed(1)
    one_bed, lines = judge(source, source, bed(2), [(0.0, float(SECONDS))])
    assert one_bed is True
    assert lines == ["no speech-free window to judge"]
