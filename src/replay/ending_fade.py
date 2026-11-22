"""End a movie on its last vowel drawn out while it fades (user, 2026-11-08: clip 1056 should not
fade from the middle of 「もちもちなのに」: its last 「に」 is drawn out while it fades; the same
ending is there for other movies when asked).

The vowel goes on as its own last pitch periods laid end to end at a gently falling pitch
(TD-PSOLA), so it keeps the voice's timbre and roughness. A phase vocoder that stretched the last
40 ms some 20 times, from where ん turned into い, sounded frozen, and a raised-cosine fade kept it
loud for half its length (user, 2026-11-08: 「フェードアウトしていない」「伸ばし方も不自然」).

- The periods are marked one by one on the same peak of each, back from the end of the movie's last
  voiced stretch. The last full-level period (within DECAY_DB of the loudest of the last
  RECENT_PERIODS) ends the vowel, so a decay or a fade at the very end is never drawn out.
- The periods before it whose spectral envelope (BANDS_HZ against their sum) stays within
  ENVELOPE_DB of its own are the grains: a consonant's transition into the vowel changes it. Fewer
  than FEWEST_GRAINS is refused. ``--vowel START END`` takes the periods inside instead.
- From the last period's mark the vowel goes on for ``--hold`` seconds: grains in a seeded random
  order, never the same twice running, each in a Hann window two of its periods long and brought to
  the last period's level, a period apart while the period lengthens by FALL_SEMITONES over the
  hold (each varied by JITTER), overlap-added and normalised by the summed windows. The level falls
  linearly in dB from the join to FADE_FLOOR_DB, then to silence over SILENCE_SECONDS. Whatever
  followed is dropped.
- The picture holds its last frame for the time added. The caption plan beside the movie (or
  ``--plan``) keeps its last page showing to the new end and is written beside the output with the
  SRT made from it.

    python -m replay.ending_fade MOVIE OUTPUT [--vowel START END] [--hold SECONDS] [--plan PLAN]
"""

import argparse
import json
import math
import subprocess
import wave
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from replay import caption_plan, speech_edit_evidence
from replay.core import ReplayError
from replay.recordings import record

FRAME_SECONDS = 0.005
WINDOW_SECONDS = 0.025
LOWEST_PITCH_HZ = 70
HIGHEST_PITCH_HZ = 500
VOICED = 0.6  # normalised autocorrelation of a periodic frame
LOUD_BELOW_PEAK_DB = 35.0  # a voiced frame is at most this far below the loudest one
TAIL_SECONDS = 3.0  # the last voiced stretch is looked for in the movie's last this much
PERIOD_WINDOWS = 5  # the stretch's period is the median lag of its last this many voiced windows
SEARCH_SECONDS = 0.25  # periods are marked over the stretch's last this much
DECAY_DB = 3.0
RECENT_PERIODS = 12
ENVELOPE_DB = 3.0
BANDS_HZ = (0.0, 1000.0, 2500.0, 5000.0)
FFT_SIZE = 4096  # longer than two periods at LOWEST_PITCH_HZ at 48 kHz
FEWEST_GRAINS = 3
MOST_GRAINS = 12
FALL_SEMITONES = 1.5
# Each period's length varies this much (sd): laid a fixed period apart the grains measured 0.07 %
# against the voice's own 0.3-1.0 % in 「なのに」, a mechanical evenness.
JITTER = 0.005
FADE_FLOOR_DB = -45.0
SILENCE_SECONDS = 0.02
SEED = 0
HOLD_SECONDS = 0.55
TINY = 1e-12
VIDEO_CODEC = ("-c:v", "h264_videotoolbox", "-b:v", "12M", "-profile:v", "high")
AUDIO_CODEC = ("-c:a", "aac", "-b:a", "256k")


def voicing(
    mono: NDArray[np.float64], rate: int
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.int64]]:
    """Each FRAME_SECONDS frame's level (dBFS), periodicity (the normalised autocorrelation peak
    between HIGHEST_PITCH_HZ and LOWEST_PITCH_HZ) and that peak's lag (samples), over the
    WINDOW_SECONDS from the frame's start."""
    hop, window = round(rate * FRAME_SECONDS), round(rate * WINDOW_SECONDS)
    short, long_ = rate // HIGHEST_PITCH_HZ, rate // LOWEST_PITCH_HZ
    count = max(0, (len(mono) - window) // hop + 1)
    level, periodic = np.full(count, -120.0), np.zeros(count)
    lag = np.zeros(count, np.int64)
    for index in range(count):
        frame = mono[index * hop : index * hop + window]
        frame = frame - frame.mean()
        energy = float(np.dot(frame, frame))
        if energy <= 0:
            continue
        level[index] = 10 * math.log10(energy / window)
        lags = np.correlate(frame, frame, "full")[window - 1 + short : window - 1 + long_]
        best = int(np.argmax(lags))
        periodic[index], lag[index] = float(lags[best]) / energy, short + best
    return level, periodic, lag


def last_voiced(mono: NDArray[np.float64], rate: int) -> tuple[int, int]:
    """Where the movie's last voiced stretch ends (the centre of its last voiced window, samples)
    and its period there (samples)."""
    offset = max(0, len(mono) - round(TAIL_SECONDS * rate))
    level, periodic, lag = voicing(mono[offset:], rate)
    if not len(level):
        raise ReplayError("The movie is too short to hold a vowel")
    voiced = np.flatnonzero((periodic >= VOICED) & (level >= level.max() - LOUD_BELOW_PEAK_DB))
    if not len(voiced):
        raise ReplayError("The movie ends without a voiced sound to draw out")
    hop, window = round(rate * FRAME_SECONDS), round(rate * WINDOW_SECONDS)
    # The last voiced window's centre: its later half may already hold the next consonant.
    end = offset + int(voiced[-1]) * hop + window // 2
    return end, int(np.median(lag[voiced[-PERIOD_WINDOWS:]]))


def matched(first: NDArray[np.float64], second: NDArray[np.float64]) -> float:
    """The normalised correlation of two equally long stretches."""
    energy = float(np.dot(first, first)) * float(np.dot(second, second))
    return float(np.dot(first, second)) / math.sqrt(energy + TINY)


def pitch_marks(
    signal: NDArray[np.float64], period: int, start: int, end: int
) -> NDArray[np.int64]:
    """One mark a period, back from ``end`` to ``start`` (samples), each on the same-polarity peak
    of its period: the last on the larger peak between one and a half and half a period before
    ``end``; each earlier one where a period back best matches the period around the one after,
    then on the nearest peak of that polarity."""
    half, reach, snap = period // 2, max(1, period // 4), max(1, period // 8)
    first = end - period - half
    if first < half or end > len(signal):
        raise ReplayError("Too little sound around the vowel's end to mark its periods")
    region = signal[first : end - half]
    polarity = 1.0 if region.max() >= -region.min() else -1.0
    marks, spacing = [first + int(np.argmax(polarity * region))], period
    while marks[-1] - spacing - reach - half >= max(start, 0):
        mark = marks[-1]
        template = signal[mark - half : mark + half]
        low = mark - spacing - reach
        scores = [
            matched(signal[at - half : at + half], template)
            for at in range(low, low + 2 * reach + 1)
        ]
        guess = low + int(np.argmax(scores))
        found = guess - snap + int(np.argmax(polarity * signal[guess - snap : guess + snap + 1]))
        spacing = mark - found
        marks.append(found)
    return np.array(marks[::-1], np.int64)


def decibels(samples: NDArray[np.float64]) -> float:
    return 10 * math.log10(float(np.mean(samples**2)) + TINY)


def envelope(
    signal: NDArray[np.float64], rate: int, marks: NDArray[np.int64], index: int
) -> NDArray[np.float64]:
    """The two periods around mark ``index``: their level in each of BANDS_HZ against the sum."""
    segment = signal[marks[index - 1] : marks[index + 1]]
    power = np.abs(np.fft.rfft(segment * np.hanning(len(segment)), FFT_SIZE)) ** 2
    frequencies = np.fft.rfftfreq(FFT_SIZE, 1 / rate)
    bands = np.array([
        float(power[(frequencies >= low) & (frequencies < high)].sum())
        for low, high in zip(BANDS_HZ, BANDS_HZ[1:], strict=False)
    ])  # fmt: skip
    total = float(bands.sum())
    return np.asarray(10 * np.log10(bands / (total + TINY) + TINY), np.float64)


def steady(signal: NDArray[np.float64], rate: int, marks: NDArray[np.int64]) -> NDArray[np.int64]:
    """The marks of the vowel's last full-level periods whose envelope matches the last one's."""
    levels = np.array([decibels(signal[a:b]) for a, b in zip(marks[:-1], marks[1:], strict=True)])
    loudest = float(levels[-RECENT_PERIODS:].max()) if len(levels) else 0.0
    full = np.flatnonzero(levels >= loudest - DECAY_DB)
    last = int(full[-1]) if len(full) else 0
    if last < FEWEST_GRAINS:  # a grain needs the period before its mark too
        raise ReplayError(f"The last vowel holds too few periods to draw out ({last})")
    reference, run = envelope(signal, rate, marks, last), [last]
    for index in range(last - 1, 0, -1):
        if len(run) == MOST_GRAINS or levels[index] < loudest - DECAY_DB:
            break
        if float(np.abs(envelope(signal, rate, marks, index) - reference).max()) > ENVELOPE_DB:
            break
        run.append(index)
    if len(run) < FEWEST_GRAINS:
        raise ReplayError(f"The last vowel holds too few steady periods to draw out ({len(run)})")
    return marks[sorted(run)]


def vowel_periods(
    mono: NDArray[np.float64], rate: int, vowel: tuple[float, float] | None = None
) -> NDArray[np.int64]:
    """The marks of the periods drawn out: the final vowel's steady last periods, or the periods
    inside ``vowel`` (seconds). The last mark is where the drawn-out vowel joins."""
    if vowel is None:
        end, period = last_voiced(mono, rate)
        search = end - round(SEARCH_SECONDS * rate)
        return steady(mono, rate, pitch_marks(mono, period, search, end))
    start, end = round(vowel[0] * rate), round(vowel[1] * rate)
    _, periodic, lag = voicing(mono[max(0, start - round(WINDOW_SECONDS * rate)) : end], rate)
    voiced = lag[periodic >= VOICED]
    if not len(voiced):
        raise ReplayError(f"Nothing voiced inside the vowel {vowel}")
    marks = pitch_marks(mono, int(np.median(voiced)), start, end)
    if len(marks) < FEWEST_GRAINS:
        raise ReplayError(f"The vowel {vowel} holds too few periods to draw out ({len(marks)})")
    return marks


def raised_cosine(count: int) -> NDArray[np.float64]:
    """A fade from 1 to 0 over ``count`` samples that starts and ends gently."""
    return 0.5 * (1 + np.cos(np.pi * np.arange(count) / max(1, count)))


def fade(count: int, rate: int) -> NDArray[np.float64]:
    """The drawn-out vowel's gain: linear in dB from 0 to FADE_FLOOR_DB, then to silence over the
    last SILENCE_SECONDS."""
    silence = round(SILENCE_SECONDS * rate)
    falling = 10 ** (FADE_FLOOR_DB * np.arange(count - silence) / (count - silence) / 20)
    return np.concatenate([falling, 10 ** (FADE_FLOOR_DB / 20) * raised_cosine(silence)])


def drawn_out(
    audio: NDArray[np.float32],
    rate: int,
    marks: NDArray[np.int64],
    hold: float,
    *,
    seed: int = SEED,
) -> NDArray[np.float32]:
    """``audio`` up to the last mark, then the periods at ``marks`` going on for ``hold`` seconds
    at a falling pitch while their level falls to silence."""
    extra = round(hold * rate)
    spacing = np.diff(marks)
    if len(marks) < FEWEST_GRAINS or extra <= round(SILENCE_SECONDS * rate):
        raise ReplayError(f"Cannot draw {len(marks)} periods out over {hold} s")
    halves = np.concatenate([spacing[:1], (spacing[:-1] + spacing[1:]) // 2, spacing[-1:]])
    if marks[0] < halves[0] or marks[-1] + halves[-1] > len(audio):
        raise ReplayError("The periods' windows run past the sound")
    source = audio.astype(np.float64)
    mono = source.mean(axis=1)
    levels = np.array([
        math.sqrt(float(np.mean(mono[mark - half : mark + half] ** 2)) + TINY)
        for mark, half in zip(marks, halves, strict=True)
    ])  # fmt: skip
    join, period, widest = int(marks[-1]), int(spacing[-1]), int(halves.max())
    rng = np.random.default_rng(seed)
    centres, order = [float(join)], [len(marks) - 1]  # the join's own period is laid first
    while centres[-1] < join + extra + period:
        progress = min(1.0, (centres[-1] - join) / extra)
        lengthened = period * 2 ** (FALL_SEMITONES * progress / 12)
        centres.append(centres[-1] + lengthened * (1 + JITTER * float(rng.standard_normal())))
        pick = int(rng.integers(len(marks) - 1))
        order.append(pick + int(pick >= order[-1]))  # never the period just laid
    base = join - widest
    laid = np.zeros((extra + 2 * widest + 3 * period, source.shape[1]))
    weight = np.zeros(len(laid))
    for index, centre in zip(order, centres, strict=True):
        half, mark = int(halves[index]), int(marks[index])
        window = np.hanning(2 * half + 2)[1:-1]
        grain = source[mark - half : mark + half] * (levels[-1] / levels[index])
        at = round(centre) - half - base
        laid[at : at + 2 * half] += grain * window[:, None]
        weight[at : at + 2 * half] += window
    covered = np.maximum(weight[widest : widest + extra], TINY)
    tail = laid[widest : widest + extra] / covered[:, None]
    return np.vstack([source[:join], tail * fade(extra, rate)[:, None]]).astype(np.float32)


def write_wav(path: Path, audio: NDArray[np.float32], rate: int) -> None:
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(audio.shape[1])
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes((np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes())


def movie_shape(movie: Path, ffprobe: str) -> tuple[int, float, int, int]:
    """Video frames, frame rate, audio sample rate and channels."""
    found = record(json.loads(subprocess.run(
        [ffprobe, "-v", "error", "-count_packets", "-show_entries",
         "stream=codec_type,nb_read_packets,r_frame_rate,sample_rate,channels", "-of", "json",
         str(movie)],
        capture_output=True, text=True, check=True,
    ).stdout))  # fmt: skip
    streams = [record(item) for item in caption_plan.rows_of(found.get("streams"))]
    video = [item for item in streams if item.get("codec_type") == "video"]
    audio = [item for item in streams if item.get("codec_type") == "audio"]
    if len(video) != 1 or len(audio) != 1:
        raise ReplayError(f"{movie.name} needs one video and one audio stream")
    numerator, denominator = str(video[0]["r_frame_rate"]).split("/")
    return (int(str(video[0]["nb_read_packets"])), int(numerator) / int(denominator),
            int(str(audio[0]["sample_rate"])), int(str(audio[0]["channels"])))  # fmt: skip


def ended_plan(plan: dict[str, object], movie: str, frames: int, old: int) -> dict[str, object]:
    """The plan on the longer movie: a page showing at its old end keeps showing to the new."""
    titles = [
        {**title, "endFrame": frames} if int(str(title["endFrame"])) >= old else title
        for title in caption_plan.rows(plan["titles"], "titles")
    ]
    return caption_plan.validate({**plan, "movie": movie, "frames": frames, "titles": titles})


def ended(
    movie: Path,
    output: Path,
    *,
    vowel: tuple[float, float] | None = None,
    hold: float = HOLD_SECONDS,
    plan: Path | None = None,
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
) -> tuple[float, float]:
    """Write ``movie`` ending on its drawn-out last vowel to ``output`` (it may be ``movie``); the
    seconds of the first period drawn out and of the join."""
    frames, fps, rate, channels = movie_shape(movie, ffprobe)
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-i", str(movie), "-vn", "-ac", str(channels),
         "-ar", str(rate), "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    audio = np.frombuffer(raw, np.float32).reshape(-1, channels)
    marks = vowel_periods(audio.mean(axis=1).astype(np.float64), rate, vowel)
    sound = drawn_out(audio, rate, marks, hold)
    total = max(frames, math.ceil(len(sound) / rate * fps - 1e-6))
    sound = np.vstack(
        [sound, np.zeros((round(total / fps * rate) - len(sound), channels), np.float32)]
    )
    wav, staged = (
        output.with_name(f".ending-{output.stem}.wav"),
        output.with_name(f".ending-{output.name}"),
    )
    try:
        write_wav(wav, sound, rate)
        held = ["-vf", f"tpad=stop_mode=clone:stop={total - frames}", *VIDEO_CODEC,
                "-pix_fmt", "yuv420p", "-tag:v", "avc1"]  # fmt: skip
        picture = held if total > frames else ["-c:v", "copy"]
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-nostdin", "-i", str(movie), "-i", str(wav),
             "-map", "0:v:0", "-map", "1:a:0", *picture, *AUDIO_CODEC, "-movflags", "+faststart",
             str(staged)],
            check=True,
        )  # fmt: skip
        staged.replace(output)
    finally:
        wav.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)
    beside = plan or movie.with_name(f"{movie.stem}{caption_plan.SUFFIX}")
    if beside.is_file():
        made = ended_plan(
            json.loads(beside.read_text(encoding="utf-8")), output.name, total, frames
        )
        target = output.with_name(f"{output.stem}{caption_plan.SUFFIX}")
        target.unlink(missing_ok=True)
        caption_plan.write(made, output.parent)
        output.with_suffix(".srt").write_text(speech_edit_evidence.srt(made), encoding="utf-8")
    return int(marks[0]) / rate, int(marks[-1]) / rate


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--vowel", type=float, nargs=2, metavar=("START", "END"))
    parser.add_argument("--hold", type=float, default=HOLD_SECONDS)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args(argv)
    vowel = None if args.vowel is None else (args.vowel[0], args.vowel[1])
    first, join = ended(
        args.movie, args.output, vowel=vowel, hold=args.hold, plan=args.plan,
        ffmpeg=args.ffmpeg, ffprobe=args.ffprobe,
    )  # fmt: skip
    print(f"drew the periods from {first:.3f} s out from {join:.3f} s for {args.hold} s: "
          f"{args.output}")  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
