"""Stretches a song section to the acapella clock and mixes the lead over the backing."""

from __future__ import annotations

import subprocess
from itertools import pairwise
from pathlib import Path

import numpy as np

from replay.core import ReplayError
from replay.cover_audio import SAMPLE_RATE, Floats, ffmpeg, read_mono, run_tool
from replay.cover_captions import fitted_lines
from replay.cover_config import CoverConfig, MixLevels, SectionTiming

VOCAL_EQ = (
    "highpass=f=70,equalizer=f=280:t=q:w=1:g=2.5,equalizer=f=500:t=q:w=2:g=-2.5,"
    "equalizer=f=1300:t=q:w=1:g=-1"
)
# Only the centre of the backing's voice band ducks under the singer: harp, top and width stay.
VOICE_BAND_DUCK = "sidechaincompress=threshold=0.08:ratio=2.5:attack=10:release=180:knee=4"
# A soft voice must duck too: the backing coming back on a line's quiet end is what buries it.
KEY_LIFT = "compand=attacks=0.005:decays=0.2:points=-70/-70|-50/-20|-20/-14|0/-8"
CROSSOVER = "acrossover=split=250 5000"
KEY_LOW_HZ = 250
LIMITER = "alimiter=limit=0.84:attack=2:release=60:level=disabled"
BACKING_TOP_DB = 2
PCM = "pcm_f32le"
CLAUSE_BAND_HZ = (150.0, 8000.0)
CLAUSE_MAX_DB = 3.0
CLAUSE_RAMP_SECONDS = 0.12
CLAUSE_WINDOW_SECONDS = 0.1
CLAUSE_VOICE_RANGE_DB = 30.0
CLAUSE_QUIET_PERCENTILE = 25
CLAUSE_RAISE_SURPLUS_DB = 3.0
# More than this covers the top of the voice, however much surplus the clause seems to have.
CLAUSE_RAISE_MAX_DB = 1.5
LIFT_DB = 3.0
GAIN_BLOCK_SAMPLES = 256
NO_GAIN = "anull"
# This graph can write every output and then spin without exiting, about 4 runs in 10.
MIX_TIMEOUT_SECONDS = 30.0
MIX_ATTEMPTS = 10


def stretch_section(source: Path, output: Path, *, timing: SectionTiming) -> None:
    """The song section at the acapella clock, where 0 is the song's ``intercept``."""
    seek = timing.intercept - timing.pre_roll * timing.slope
    seconds = (timing.length + 2 * timing.pre_roll) * timing.slope
    cut, stretched = (
        output.with_name(output.name + ".cut.wav"),
        output.with_name(output.name + ".st.wav"),
    )
    try:
        ffmpeg("-ss", str(seek), "-t", str(seconds), "-i", str(source), "-c:a", PCM, str(cut))
        # The R2 engine at crispness 6 keeps 8-12 kHz, where the R3 engine lost 3.9 dB of the harp.
        ratio = str(1 / timing.slope)
        run_tool(("rubberband", "-q", "-2", "-c", "6", "-t", ratio, str(cut), str(stretched)))
        pre, length = str(timing.pre_roll), str(timing.length)
        ffmpeg("-ss", pre, "-t", length, "-i", str(stretched), "-c:a", PCM, str(output))
    finally:
        cut.unlink(missing_ok=True)
        stretched.unlink(missing_ok=True)


def section(config: CoverConfig) -> None:
    """Backing and guide, both on the acapella clock."""
    render = config.paths.render_dir
    render.mkdir(parents=True, exist_ok=True)
    stretch_section(config.paths.backing_bounce, render / "oke-sec.wav", timing=config.section)
    stretch_section(config.paths.guide_stem, render / "guide-sec.wav", timing=config.section)


def _band_level(samples: Floats, *, start: float, end: float) -> float:
    """Level in dB of the audible band: the backing's sub-bass says nothing about the balance."""
    piece = samples[int(start * SAMPLE_RATE) : int(end * SAMPLE_RATE)]
    bins = np.fft.rfftfreq(len(piece), 1 / SAMPLE_RATE)
    inside = (bins >= CLAUSE_BAND_HZ[0]) & (bins <= CLAUSE_BAND_HZ[1])
    power = (np.abs(np.fft.rfft(piece))[inside] ** 2).sum() + 1e-12
    return float(10 * np.log10(power / len(piece) ** 2))


def clause_gains(samples: Floats, *, clauses: list[tuple[float, float]]) -> tuple[float, ...]:
    """Decibels bringing each clause to the mean of all clauses."""
    levels = np.array([_band_level(samples, start=a, end=b) for a, b in clauses])
    return tuple(float(g) for g in (levels.mean() - levels).clip(-CLAUSE_MAX_DB, CLAUSE_MAX_DB))


def _quiet_margin(voice: Floats, backing: Floats, *, start: float, end: float) -> float:
    """How far the clause's quiet voice stands above the backing, where burying is heard."""
    starts = np.arange(start, end - CLAUSE_WINDOW_SECONDS, CLAUSE_WINDOW_SECONDS)
    sung = np.array([_band_level(voice, start=a, end=a + CLAUSE_WINDOW_SECONDS) for a in starts])
    under = np.array([_band_level(backing, start=a, end=a + CLAUSE_WINDOW_SECONDS) for a in starts])
    heard = sung > sung.max() - CLAUSE_VOICE_RANGE_DB
    return float(np.percentile((sung - under)[heard], CLAUSE_QUIET_PERCENTILE))


def backing_gains(
    voice: Floats,
    backing: Floats,
    *,
    clauses: list[tuple[float, float]],
    voice_gains: tuple[float, ...],
) -> tuple[float, ...]:
    """Decibels evening the margin across clauses once the voice gains are applied.

    A clause's average hides its quiet end, so the backing rises only under a clear surplus.
    """
    margins = np.array(
        [
            _quiet_margin(voice, backing, start=a, end=b) + gain
            for (a, b), gain in zip(clauses, voice_gains, strict=True)
        ]
    )
    surplus = margins - margins.mean()
    gains = np.where(surplus > 0, (surplus - CLAUSE_RAISE_SURPLUS_DB).clip(0), surplus)
    return tuple(float(g) for g in gains.clip(-CLAUSE_MAX_DB, CLAUSE_RAISE_MAX_DB))


def gain_filter(gains: tuple[float, ...], *, clauses: list[tuple[float, float]]) -> str:
    """Gain following the clauses, moving only around the middle of the gap between them."""
    edges = [(after[0] + before[1]) / 2 for before, after in pairwise(clauses)]
    moves = [after - before for before, after in pairwise(gains)]
    steps = "".join(
        f"{move:+.3f}*clip((t-{edge:.3f})/{CLAUSE_RAMP_SECONDS}+0.5,0,1)"
        for move, edge in zip(moves, edges, strict=True)
    )
    return (
        f"asetnsamples=n={GAIN_BLOCK_SAMPLES},"
        f"volume='pow(10,({gains[0]:.3f}{steps})/20)':eval=frame"
    )


def lift_filters(lifts: tuple[tuple[float, float], ...], *, duration: float) -> str:
    """Filters raising the spans the editor marked, such as a line's soft opening."""
    return ",".join(
        gain_filter((0.0, LIFT_DB, 0.0), clauses=[(0.0, start), (start, stop), (stop, duration)])
        for start, stop in lifts
    )


def mix_graph(levels: MixLevels, *, voice: str = NO_GAIN, backing: str = NO_GAIN) -> str:
    """The filter graph with level taps ``[vt]``/``[ot]`` beside the final ``[out]``."""
    fades = (
        f"afade=t=in:d={levels.fade_in},afade=t=out:st={levels.fade_out_start}:d={levels.fade_out}"
    )
    return ";".join(
        (
            f"[0:a]aformat=channel_layouts=mono,{VOCAL_EQ},"
            f"volume={levels.lead_db}dB,{voice},pan=stereo|c0=c0|c1=c0,asplit[v][key0]",
            f"[key0]highpass=f={KEY_LOW_HZ},lowpass=f=5000,{KEY_LIFT}[key]",
            f"[1:a]aformat=channel_layouts=stereo,{CROSSOVER}[lo][mid][hi]",
            "[key]aformat=channel_layouts=mono[keym]",
            "[mid]pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0-0.5*c1,"
            "channelsplit=channel_layout=stereo[centre][sides]",
            f"[centre][keym]{VOICE_BAND_DUCK}[ducked]",
            "[ducked][sides]join=inputs=2:channel_layout=stereo,pan=stereo|c0=c0+c1|c1=c0-c1[midd]",
            f"[hi]volume={BACKING_TOP_DB}dB[top]",
            f"[lo][midd][top]amix=inputs=3:normalize=0,{fades},volume={levels.backing_db}dB,{backing}[o]",
            "[v]asplit[v1][vt]",
            "[o]asplit[o1][ot]",
            "[v1][o1]amix=inputs=2:normalize=0:duration=longest,"
            f"volume={levels.master_db}dB,{LIMITER}[out]",
        )
    )


def _run_mix(config: CoverConfig, graph: str) -> None:
    """Final mix and processed stems; atrim on one output hangs the others, so each has ``-t``."""
    render = config.paths.render_dir
    seconds = str(config.duration)
    arguments = (
        "-i",
        str(render / "lead.wav"),
        "-i",
        str(render / "oke-sec.wav"),
        "-filter_complex",
        graph,
        "-map",
        "[out]",
        "-t",
        seconds,
        "-ar",
        "44100",
        "-c:a",
        PCM,
        str(render / "mix.wav"),
        "-map",
        "[vt]",
        "-t",
        seconds,
        "-c:a",
        PCM,
        str(render / "mix.vox.wav"),
        "-map",
        "[ot]",
        "-t",
        seconds,
        "-c:a",
        PCM,
        str(render / "mix.oke.wav"),
    )
    for _ in range(MIX_ATTEMPTS):
        try:
            ffmpeg(*arguments, timeout=MIX_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            continue
        return
    raise ReplayError(f"ffmpeg did not finish the mix in {MIX_ATTEMPTS} attempts")


def mix(config: CoverConfig) -> None:
    """Mix once to measure each lyric clause, then again with voice and backing evened out.

    The voice goes to its mean, which holds the total, and the backing follows the voice's quiet
    part, which holds the balance. Nothing moves inside a clause, so the voice keeps its dynamics.
    """
    render = config.paths.render_dir
    clauses = fitted_lines(config)
    _run_mix(config, mix_graph(config.mix))
    sung = read_mono(render / "mix.vox.wav")
    voice = clause_gains(sung, clauses=clauses)
    backing = backing_gains(
        sung, read_mono(render / "mix.oke.wav"), clauses=clauses, voice_gains=voice
    )
    print(
        "clause voice dB",
        [round(g, 1) for g in voice],
        "backing dB",
        [round(g, 1) for g in backing],
    )
    _run_mix(
        config,
        mix_graph(
            config.mix,
            voice=",".join(
                filter(
                    None,
                    (
                        gain_filter(voice, clauses=clauses),
                        lift_filters(config.mix.lifts, duration=config.duration),
                    ),
                )
            ),
            backing=gain_filter(backing, clauses=clauses),
        ),
    )
