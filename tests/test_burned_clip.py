"""A clip's burned delivery is its captions burned, its BGM looped and mixed in, encoded by
Compressor to an MP4 beside it."""

import contextlib
import json
import plistlib
import re
import subprocess
from collections.abc import Generator
from pathlib import Path

import numpy as np
import pytest

from replay import burned_clip, compressor_guard, gpu_lease, music_loop
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"
REAL_RUN = subprocess.run
TONE = "0.1414*sin(2*PI*440*t)"  # RMS 0.1: -20 dBFS in each channel


def clip_at(root: Path) -> Path:
    """A 1 s, 30 fps clip whose stereo sound is a tone at -20 dBFS, with its caption plan beside
    it."""
    folder = root / "clip-1" / "delivery"
    folder.mkdir(parents=True)
    clip = folder / "x-clip-1-review.mp4"
    REAL_RUN(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x112:rate=30:d=1",
         "-f", "lavfi", "-i", f"aevalsrc={TONE}|{TONE}:s=48000:d=1",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(clip)],
        check=True,
    )  # fmt: skip
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    title = {"x": 0, "y": 600.0, "text": "あい", "startFrame": 3, "endFrame": 30,
             "graphemeFrames": [3, 9]}  # fmt: skip
    plan = {**base, "nameplate": None, "movie": clip.name, "frames": 30, "width": 64,
            "height": 112, "titles": [title]}  # fmt: skip
    clip.with_name("x-clip-1-review.captions.json").write_text(
        json.dumps(plan, ensure_ascii=False), encoding="utf-8"
    )
    return clip


def faked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """caption-burn copies the clip, and Compressor makes an MP4 of the staged movie."""
    burns: list[list[str]] = []

    def run(command: list[str], **options: object) -> object:
        if command[0] == "burn":
            burns.append(command)
            Path(command[3]).write_bytes(Path(command[1]).read_bytes())
            return subprocess.CompletedProcess(command, 0, "", "")
        return REAL_RUN(command, **options)  # type: ignore[call-overload]

    def encode(jobs: list[tuple[Path, Path, Path]], _work: Path, *, python: str) -> None:
        assert jobs[0][2].name == "preset.compressorsetting" and python
        for source, output, preset in jobs:
            text = preset.read_text(encoding="utf-8") if preset.exists() else ""
            bounds = re.search(r'<bounds width="(\d+)" height="(\d+)"', text)
            scale = ["-vf", f"scale={bounds[1]}:{bounds[2]}"] if bounds else []
            REAL_RUN(["ffmpeg", "-v", "error", "-y", "-i", str(source), *scale, "-c:v", "libx264",
                      "-c:a", "aac", "-brand", "mp42", str(output)], check=True)  # fmt: skip

    monkeypatch.setattr(burned_clip, "WORK", tmp_path / "work")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(burned_clip, "encoded", encode)
    return burns


def test_the_burned_delivery_sits_beside_the_clip_with_the_label_burned(tmp_path: Path) -> None:
    clip = tmp_path / "root" / "clip-1" / "delivery" / "x-clip-1-review.mp4"
    assert burned_clip.output_of(clip) == (
        tmp_path / "root" / "clip-1-burned" / "delivery" / "x-clip-1-burned-review.mp4"
    )
    with pytest.raises(ReplayError, match="does not carry its folder's label clip-1"):
        burned_clip.output_of(tmp_path / "root" / "clip-1" / "delivery" / "other.mp4")


def test_the_check_reads_the_first_video_stream_once_whatever_the_stream_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probed = {
        "stream_groups": [{"streams": [{"codec_type": "video", "width": 9, "height": 9}]}],
        "streams": [
            {"codec_type": "audio"},
            {"codec_type": "video", "width": 1080, "height": 1920, "nb_read_packets": "3117",
             "r_frame_rate": "30/1"},
        ],
        "format": {"tags": {"major_brand": "mp42"}},
    }  # fmt: skip

    def answer(command: list[str], **_options: object) -> object:
        return subprocess.CompletedProcess(command, 0, json.dumps(probed), "")

    monkeypatch.setattr(subprocess, "run", answer)
    assert burned_clip.shape(Path("m.mp4"), "ffprobe") == burned_clip.Shape(
        width=1080, height=1920, frames=3117, rate=30.0, audio=True, brand="mp42"
    )
    probed["streams"] = [{"codec_type": "audio"}]
    with pytest.raises(ReplayError, match="m.mp4 has no video stream"):
        burned_clip.shape(Path("m.mp4"), "ffprobe")


def test_the_viewer_gain_follows_the_voice_and_the_track() -> None:
    times = np.arange(3 * burned_clip.RATE) / burned_clip.RATE
    tone = 0.1414 * np.sin(2 * np.pi * 440 * times)  # RMS 0.1: -20 dBFS
    voice = np.stack([np.concatenate([tone, np.zeros(burned_clip.RATE)])] * 2, axis=1)
    # -20 dB of voice, the Viewer's offset, a track at -20.43 LUFS.
    wanted = -20 + burned_clip.OFFSET_DB + 20.43
    assert 20 * np.log10(burned_clip.gain(voice, -20.43)) == pytest.approx(wanted, abs=0.05)
    assert burned_clip.gain(voice, -60.0) == 1.0
    with pytest.raises(ReplayError, match="no audible voice"):
        burned_clip.gain(np.zeros((burned_clip.RATE, 2)), -20.0)


def test_the_envelope_silences_the_bgm_and_fades_both_sides() -> None:
    rate = burned_clip.RATE
    shape = burned_clip.envelope(6 * rate, rate, [(2.0, 3.0)], 0.5)

    def at(second: float) -> float:
        return float(shape[round(second * rate)])

    assert at(0.0) == 1.0 and at(1.0) == 1.0
    assert at(1.625) == pytest.approx(0.75, abs=1e-6)  # a linear ramp, not a slow start
    assert at(1.75) == pytest.approx(0.5, abs=1e-6)  # halfway down the 1.5-2 s fade
    assert shape[2 * rate : 3 * rate].max() == 0.0
    assert at(3.0) == 0.0
    assert at(3.125) == pytest.approx(0.25, abs=1e-6)
    assert at(3.25) == pytest.approx(0.5, abs=1e-6)  # halfway up the 3-3.5 s fade
    assert at(3.5) == 1.0 and at(6.0 - 1 / rate) == 1.0
    falling = shape[round(1.5 * rate) : round(2.0 * rate)]
    assert np.all(np.diff(falling) <= 1e-12)
    rising = shape[round(3.0 * rate) : round(3.5 * rate)]
    assert np.all(np.diff(rising) >= -1e-12)


def test_a_silence_outside_the_movie_or_a_bad_fade_is_refused() -> None:
    rate = burned_clip.RATE
    with pytest.raises(ReplayError, match="not inside the movie's 0-6 s"):
        burned_clip.envelope(6 * rate, rate, [(2.0, 7.0)], 0.5)
    with pytest.raises(ReplayError, match="not inside the movie's 0-6 s"):
        burned_clip.envelope(6 * rate, rate, [(2.0, 2.0)], 0.5)
    with pytest.raises(ReplayError, match="not a length of time"):
        burned_clip.envelope(6 * rate, rate, [(2.0, 3.0)], -0.5)


def test_the_silence_mutes_only_the_bgm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    music = tmp_path / "song.m4a"
    music.write_bytes(b"")
    (tmp_path / "track.json").write_text('{"loudness": -20.0}', encoding="utf-8")

    def loop(_music: Path, seconds: float, output: Path, *, window: object) -> dict[str, object]:
        music_loop.write_wav(output, np.full((round(seconds * burned_clip.RATE), 2), 0.25,
                                             np.float32), burned_clip.RATE)  # fmt: skip
        return {"seconds": seconds}

    monkeypatch.setattr(music_loop, "loop", loop)
    rate = burned_clip.RATE
    times = np.arange(6 * rate) / rate
    voice = np.stack([0.1 * np.sin(2 * np.pi * 440 * times)] * 2, axis=1)
    sound, report = burned_clip.mixed(
        voice, music, (0.0, 1.0), tmp_path, silences=[(2.0, 3.0)], fade=0.5
    )
    bgm = sound - voice
    assert np.abs(bgm[2 * rate : 3 * rate]).max() == 0.0
    assert bgm[round(0.5 * rate), 0] == pytest.approx(
        0.25 * burned_clip.gain(voice, -20.0), rel=0.02)  # fmt: skip
    envelope = report["envelope"]
    assert isinstance(envelope, dict)
    assert envelope["silences"] == [[2.0, 3.0]]
    assert envelope["fadeSeconds"] == 0.5
    assert envelope["bgmPeakInSilence"] == 0.0


def test_without_loop_fit_the_track_is_taken_from_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    music = tmp_path / "song.m4a"
    music.write_bytes(b"")
    (tmp_path / "track.json").write_text('{"loudness": -20.0}', encoding="utf-8")
    seen: list[tuple[float, float]] = []
    looping: list[bool] = []

    def excerpt(
        _music: Path,
        seconds: float,
        window: tuple[float, float],
        *,
        loops: bool = True,
        ffmpeg: str = "ffmpeg",
    ) -> np.ndarray:
        seen.append(window)
        looping.append(loops)
        assert seconds == pytest.approx(burned_clip.RATE / burned_clip.RATE)
        return np.full((burned_clip.RATE, 2), 0.25)

    monkeypatch.setattr(burned_clip, "excerpt", excerpt)
    times = np.arange(burned_clip.RATE) / burned_clip.RATE
    voice = np.stack([0.1 * np.sin(2 * np.pi * 440 * times)] * 2, axis=1)
    sound, report = burned_clip.mixed(voice, music, (12.0, 13.0), tmp_path, loop_fit=False)
    assert seen == [(12.0, 13.0)] and looping == [True]
    assert report["loopFit"] is False and report["window"] == [12.0, 13.0]
    assert (sound - voice)[100, 0] == pytest.approx(
        0.25 * burned_clip.gain(voice, -20.0), rel=0.02)  # fmt: skip


def test_a_silence_without_music_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="A silence needs a music track"):
        burned_clip.burned(tmp_path / "clip-1/delivery/x-clip-1-review.mp4",
                           silences=[(12.0, 13.0)])  # fmt: skip


def test_a_clip_is_burned_mixed_and_encoded_to_an_mp4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = clip_at(tmp_path / "root")
    burns = faked(monkeypatch, tmp_path)
    music = tmp_path / "music" / "song.m4a"
    music.parent.mkdir()
    music.write_bytes(b"")
    (music.parent / "track.json").write_text('{"loudness": -20.43}', encoding="utf-8")

    def loop(_music: Path, seconds: float, output: Path, *, window: object) -> dict[str, object]:
        assert window == (0.0, 360.0)
        samples = round(seconds * music_loop.OUTPUT_RATE)
        music_loop.write_wav(output, np.full((samples, 2), 0.25, np.float32), 48000)
        return {"seconds": seconds}

    monkeypatch.setattr(music_loop, "loop", loop)
    output, report = burned_clip.burned(
        clip, music=music, preset=Path("preset.compressorsetting"), burn=Path("burn")
    )
    assert output == tmp_path / "root/clip-1-burned/delivery/x-clip-1-burned-review.mp4"
    assert burns == [["burn", str(clip), str(clip.with_name("x-clip-1-review.captions.json")),
                      str(tmp_path / "work/x-clip-1-burned-review/picture.mp4")]]  # fmt: skip
    assert report["seconds"] == 1.0 and report["gainDb"] == pytest.approx(
        burned_clip.OFFSET_DB + 20.43 - 20.0, abs=0.3)  # fmt: skip
    made = burned_clip.shape(output, "ffprobe")
    assert (made.width, made.height, made.frames, made.audio, made.brand) == (
        64, 112, 30, True, "mp42",
    )  # fmt: skip
    assert output.with_suffix(".srt").read_text(encoding="utf-8") == (
        "1\n00:00:00,100 --> 00:00:01,000\nあい\n\n"
    )
    assert json.loads(output.with_suffix(".bgm.json").read_text(encoding="utf-8")) == {
        "file": "song.m4a"
    }
    assert not (tmp_path / "work" / "x-clip-1-burned-review").exists()


def test_the_small_size_keeps_the_aspect_on_an_even_long_side() -> None:
    def at(width: int, height: int) -> tuple[int, int] | None:
        return burned_clip.small_size(burned_clip.Shape(width, height, 1, 30.0, True, "mp42"))

    assert at(1080, 1920) == (720, 1280)
    assert at(1920, 1080) == (1280, 720)
    assert at(1080, 2338) == (720, 1558)
    assert at(720, 1280) is None and at(480, 852) is None


def test_a_large_clip_also_gets_a_small_mp4_beside_the_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = clip_at(tmp_path / "root")
    faked(monkeypatch, tmp_path)
    monkeypatch.setattr(burned_clip, "SMALL_SIDE", 32)
    preset = tmp_path / "preset.compressorsetting"
    sized = 'width="-100" height="-100"'
    preset.write_text(f"<bounds {sized}/><a {sized} frame-rate/>", encoding="utf-8")
    output, _report = burned_clip.burned(clip, preset=preset, burn=Path("burn"))
    small = output.with_name("x-clip-1-burned-review.720p.mp4")
    made = burned_clip.shape(small, "ffprobe")
    assert (made.width, made.height, made.frames, made.audio, made.brand) == (
        32, 56, 30, True, "mp42",
    )  # fmt: skip
    assert burned_clip.shape(output, "ffprobe").width == 64
    assert sorted(item.name for item in output.parent.iterdir()) == [
        "x-clip-1-burned-review.720p.mp4", "x-clip-1-burned-review.bgm.json",
        "x-clip-1-burned-review.mp4", "x-clip-1-burned-review.srt",
    ]  # fmt: skip


def test_the_small_preset_changes_only_the_frame_size(tmp_path: Path) -> None:
    preset = tmp_path / "p.compressorsetting"
    automatic = '<automatic color-spec="" width="-100" height="-100" frame-rate="-100"/>'
    preset.write_text(f'<bounds width="-100" height="-100" pixelAspect="0"/>{automatic}',
                      encoding="utf-8")  # fmt: skip
    small = burned_clip.small_preset(preset, (720, 1280), tmp_path)
    assert small == tmp_path / "p.720p.compressorsetting"
    assert small.read_text(encoding="utf-8") == (
        '<bounds width="720" height="1280" pixelAspect="0"/>'
        '<automatic color-spec="" width="720" height="1280" frame-rate="-100"/>'
    )
    preset.write_text('<bounds width="-100" height="-100"/>', encoding="utf-8")
    with pytest.raises(ReplayError, match="p.compressorsetting has no single source-sized frame"):
        burned_clip.small_preset(preset, (720, 1280), tmp_path)


def test_without_music_the_sound_stays_the_voice_and_the_mark_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = clip_at(tmp_path / "root")
    faked(monkeypatch, tmp_path)
    output, report = burned_clip.burned(
        clip, preset=Path("preset.compressorsetting"), burn=Path("burn")
    )
    assert report == {}
    assert json.loads(output.with_suffix(".bgm.json").read_text(encoding="utf-8")) == {"file": ""}


def test_a_loop_of_the_wrong_length_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def loop(_music: Path, _seconds: float, output: Path, *, window: object) -> dict[str, object]:
        music_loop.write_wav(output, np.zeros((10, 2), np.float32), 48000)
        return {}

    monkeypatch.setattr(music_loop, "loop", loop)
    with pytest.raises(ReplayError, match="The loop holds 10 samples at 48000 Hz, not 480"):
        burned_clip.mixed(np.zeros((480, 2)), tmp_path / "song.m4a", (0.0, 1.0), tmp_path)


def test_an_encode_that_changes_the_clip_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    clip = burned_clip.Shape(width=64, height=112, frames=30, rate=30.0, audio=True, brand="isom")
    made = {"shape": clip}
    monkeypatch.setattr(burned_clip, "shape", lambda *_args: made["shape"])
    made["shape"] = burned_clip.Shape(64, 112, 30, 30.0, True, "qt  ")
    with pytest.raises(ReplayError, match="is not an MP4 \\(brand 'qt  '\\)"):
        burned_clip.checked(Path("e.mp4"), clip, "ffprobe")
    made["shape"] = burned_clip.Shape(64, 112, 29, 30.0, True, "mp42")
    with pytest.raises(ReplayError, match="64x112 with 29 frames, not 64x112 with 30"):
        burned_clip.checked(Path("e.mp4"), clip, "ffprobe")
    made["shape"] = burned_clip.Shape(64, 112, 30, 30.0, False, "mp42")
    with pytest.raises(ReplayError, match="e.mp4 has no sound"):
        burned_clip.checked(Path("e.mp4"), clip, "ffprobe")
    made["shape"] = burned_clip.Shape(64, 112, 30, 30.0, True, "mp42")
    burned_clip.checked(Path("e.mp4"), clip, "ffprobe")


def test_compressor_gets_one_job_under_the_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []

    @contextlib.contextmanager
    def lease(directory: Path, name: str, *, step: str) -> Generator[None]:
        events.append(("lease", directory.name, name, step))
        yield

    monkeypatch.setattr(gpu_lease, "lease", lease)
    monkeypatch.setattr(compressor_guard, "ensure_controller",
                        lambda app: events.append(("guard", app.name)))  # fmt: skip
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object) -> None:
        commands.append(command)
        events.append(command[3:5])

    monkeypatch.setattr(subprocess, "run", run)
    staged = tmp_path / "staged.mov"
    jobs = [(staged, tmp_path / "made.mp4", Path("p.compressorsetting")),
            (staged, tmp_path / "small.mp4", Path("q.compressorsetting"))]  # fmt: skip
    burned_clip.encoded(jobs, tmp_path, python="python")
    assert events == [
        ("lease", "compressor-leases", "made", "burned-clip"),
        ("guard", "Compressor Creator Studio.app"),
        ["replay.compressor_batch", str(tmp_path / "jobs.json")],
    ]
    assert json.loads((tmp_path / "jobs.json").read_text(encoding="utf-8")) == {"jobs": [
        {"name": "made", "source": str(tmp_path / "staged.mov"),
         "preset": "p.compressorsetting", "output": str(tmp_path / "made.mp4")},
        {"name": "small", "source": str(tmp_path / "staged.mov"),
         "preset": "q.compressorsetting", "output": str(tmp_path / "small.mp4")},
    ]}  # fmt: skip
    assert commands[0][commands[0].index("--in-flight") + 1] == "2"


def test_the_command_prints_the_burned_delivery(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    def burned(clip: Path, **options: object) -> tuple[Path, dict[str, object]]:
        seen.update(options, clip=clip)
        return Path("out.mp4"), {"gainDb": -21.0}

    monkeypatch.setattr(burned_clip, "burned", burned)
    monkeypatch.setattr(burned_clip, "preferences_of_viewer", lambda: plistlib.dumps({}))
    assert burned_clip.main([
        "c.mp4", "--music", "s.m4a", "--music-window", "10", "70",
        "--music-silence", "12", "13", "--music-fade", "0.75", "--music-no-loop",
        "--work", "w",
    ]) == 0  # fmt: skip
    assert seen["clip"] == Path("c.mp4") and seen["window"] == (10.0, 70.0)
    assert seen["silences"] == [(12.0, 13.0)] and seen["fade"] == 0.75
    assert seen["loop_fit"] is False
    assert seen["work_root"] == Path("w")
    assert seen["viewer"] == burned_clip.Viewer(offset_db=burned_clip.OFFSET_DB, look=())
    assert json.loads(capsys.readouterr().out) == {"burned": "out.mp4", "music": {"gainDb": -21.0}}


def test_the_viewer_settings_give_the_offset_and_the_look(tmp_path: Path) -> None:
    clip = tmp_path / "x-clip-1-review.mp4"
    bgm = {"x-clip-1-review.mp4": {"offsetDB": -9, "mode": "automatic", "volume": 0.3}}
    looks = {str(clip): {"top": "#FFFFFF", "bottom": "#FFFFFF", "gradient": 0, "border": "#2DB84B"}}
    preferences = plistlib.dumps({
        burned_clip.VIEWER_BGM_KEY: json.dumps(bgm).encode(), burned_clip.VIEWER_LOOKS_KEY: looks,
    })  # fmt: skip
    assert burned_clip.viewer_settings(clip, preferences) == burned_clip.Viewer(
        offset_db=-9.0,
        look=("--top", "#FFFFFF", "--bottom", "#FFFFFF", "--border", "#2DB84B", "--no-gradient"),
    )


def test_a_clip_the_viewer_never_set_keeps_the_defaults(tmp_path: Path) -> None:
    preferences = plistlib.dumps({burned_clip.VIEWER_LOOKS_KEY: {"/other.mp4": {"top": "#000000"}}})
    assert burned_clip.viewer_settings(tmp_path / "a.mp4", preferences) == burned_clip.Viewer(
        offset_db=burned_clip.OFFSET_DB, look=()
    )


def test_a_manual_viewer_volume_is_used(tmp_path: Path) -> None:
    bgm = {"a.mp4": {"mode": "manual", "volume": 0.3}}
    preferences = plistlib.dumps({burned_clip.VIEWER_BGM_KEY: json.dumps(bgm).encode()})
    assert burned_clip.viewer_settings(tmp_path / "a.mp4", preferences) == burned_clip.Viewer(
        offset_db=burned_clip.OFFSET_DB, look=(), music=None, manual_volume=0.3
    )
    bad = plistlib.dumps(
        {burned_clip.VIEWER_BGM_KEY: json.dumps({"a.mp4": {"mode": "manual"}}).encode()}
    )
    with pytest.raises(ReplayError, match="without volume"):
        burned_clip.viewer_settings(tmp_path / "a.mp4", bad)


def test_the_viewer_settings_resolve_the_selected_or_default_track(tmp_path: Path) -> None:
    lib = tmp_path / "bgm"
    for tid, fname in (("t1", "one.m4a"), ("tdef", "def.m4a")):
        (lib / tid).mkdir(parents=True)
        (lib / tid / "track.json").write_text(json.dumps({"audio": fname}), encoding="utf-8")
        (lib / tid / fname).write_bytes(b"")
    clip = tmp_path / "a.mp4"
    prefs = plistlib.dumps(
        {
            burned_clip.VIEWER_DEFAULT_BGM_KEY: "tdef",
            burned_clip.VIEWER_BGM_KEY: json.dumps(
                {
                    "a.mp4": {
                        "selection": {"track": {"_0": "t1"}},
                        "mode": "automatic",
                        "offsetDB": -12,
                    }
                }
            ).encode(),
        }
    )
    assert burned_clip.viewer_settings(clip, prefs, library=lib).music == lib / "t1" / "one.m4a"
    off = plistlib.dumps(
        {
            burned_clip.VIEWER_DEFAULT_BGM_KEY: "tdef",
            burned_clip.VIEWER_BGM_KEY: json.dumps({"a.mp4": {"selection": {"off": {}}}}).encode(),
        }
    )
    assert burned_clip.viewer_settings(clip, off, library=lib).music is None
    fallback = plistlib.dumps({burned_clip.VIEWER_DEFAULT_BGM_KEY: "tdef"})
    assert (
        burned_clip.viewer_settings(clip, fallback, library=lib).music == lib / "tdef" / "def.m4a"
    )


def test_a_dated_delivery_finds_the_setting_saved_under_its_recording_id(
    tmp_path: Path,
) -> None:
    """The Viewer keys a dated delivery by its recording ID, which survives an offload or a
    rename, so the burn must look there before the file name (user, 2026-11-19: the set BGM
    went missing)."""
    lib = tmp_path / "bgm"
    (lib / "t1").mkdir(parents=True)
    (lib / "t1" / "track.json").write_text(json.dumps({"audio": "one.m4a"}), encoding="utf-8")
    (lib / "t1" / "one.m4a").write_bytes(b"")
    clip = tmp_path / "2026-11-12_21-59-42_JST_youtube-rFIx2h_yonE-review.mp4"
    setting = {"selection": {"track": {"_0": "t1"}}, "mode": "automatic", "offsetDB": -12}
    prefs = plistlib.dumps(
        {burned_clip.VIEWER_BGM_KEY: json.dumps({"youtube-rFIx2h_yonE": setting}).encode()}
    )
    assert burned_clip.setting_keys(clip) == ("youtube-rFIx2h_yonE", clip.name)
    assert burned_clip.viewer_settings(clip, prefs, library=lib) == burned_clip.Viewer(
        offset_db=-12.0, look=(), music=lib / "t1" / "one.m4a"
    )
    # A setting saved under the file name, and a clip that is no dated delivery, still resolve.
    named = plistlib.dumps({burned_clip.VIEWER_BGM_KEY: json.dumps({clip.name: setting}).encode()})
    assert burned_clip.viewer_settings(clip, named, library=lib).music == lib / "t1" / "one.m4a"
    clip = tmp_path / "2026-11-12_21-59-42_JST_youtube-rFIx2h_yonE-columns-review.mp4"
    assert burned_clip.setting_keys(clip) == (clip.name,)
    # A live capture publishes each chunk as its own recording, so its settings follow it too.
    chunk = tmp_path / "2026-12-04_23-15-32_JST_youtube-rFIx2h_yonE-c0002-review.mp4"
    assert burned_clip.setting_keys(chunk) == ("youtube-rFIx2h_yonE-c0002", chunk.name)


def test_the_viewer_offset_moves_the_gain() -> None:
    voice = np.full((burned_clip.RATE, 2), 0.1)
    assert 20 * np.log10(burned_clip.gain(voice, -20.0, -9.0)) == pytest.approx(-9.0)
    assert 20 * np.log10(burned_clip.gain(voice, -20.0)) == pytest.approx(
        burned_clip.OFFSET_DB)  # fmt: skip
    # A bed you can hear under speech, not the near-silent -22 dB of before (user, 2026-11-16).
    assert -18 < burned_clip.OFFSET_DB <= -10


def test_the_viewer_preferences_are_exported_by_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b"<plist/>", b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert burned_clip.preferences_of_viewer() == b"<plist/>"
    assert calls == [["defaults", "export", "works.kkkaoru.TranscriptViewer", "-"]]


def test_a_short_timed_track_ends_in_silence_and_a_loop_is_tiled(tmp_path: Path) -> None:
    music = tmp_path / "song.wav"
    music_loop.write_wav(music, np.full((480, 2), 0.5, np.float32), burned_clip.RATE)
    timed = burned_clip.excerpt(music, 960 / burned_clip.RATE, (0.0, 1.0), loops=False)
    tiled = burned_clip.excerpt(music, 960 / burned_clip.RATE, (0.0, 1.0))
    assert timed.shape == (960, 2) and tiled.shape == (960, 2)
    assert timed[100, 0] == pytest.approx(0.5, abs=1e-4) and timed[700, 0] == 0.0
    assert tiled[700, 0] == pytest.approx(0.5, abs=1e-4)


def test_a_track_that_is_no_loop_is_not_tiled_under_the_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    music = tmp_path / "song.m4a"
    music.write_bytes(b"")
    (tmp_path / "track.json").write_text('{"loudness": -20.0, "loop": false}', encoding="utf-8")
    looping: list[bool] = []

    def excerpt(
        _music: Path,
        _seconds: float,
        _window: tuple[float, float],
        *,
        loops: bool = True,
        ffmpeg: str = "ffmpeg",
    ) -> np.ndarray:
        looping.append(loops)
        return np.zeros((burned_clip.RATE, 2))

    monkeypatch.setattr(burned_clip, "excerpt", excerpt)
    burned_clip.mixed(np.full((burned_clip.RATE, 2), 0.1), music, (0.0, 1.0), tmp_path,
                      loop_fit=False)  # fmt: skip
    assert looping == [False]
