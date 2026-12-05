"""YouTube intake: only a final original is bound and queued; one waiting video blocks no other."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from replay import (
    character_bust,
    edit_completion,
    video_config,
    youtube_intake,
    youtube_original,
)
from replay.core import ReplayError

URL = "https://www.youtube.com/watch?v=abcdefghijk"
STEM = "d_JST_youtube-abcdefghijk"


def original(root: Path, *, provisional: bool) -> Path:
    directory = root / STEM
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "publication.json").write_text(
        json.dumps({"provisional": provisional}), encoding="utf-8"
    )
    movie = directory / f"{STEM}.mp4"
    movie.write_text("movie", encoding="utf-8")
    return movie


def test_a_provisional_original_is_replaced_before_it_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    states = iter([True, False])
    waits: list[float] = []

    def download(**_kwargs: object) -> Path:
        return original(tmp_path, provisional=next(states))

    monkeypatch.setattr(youtube_original, "download_verified", download)
    found = youtube_intake.wait_for_original(
        URL, root=tmp_path, ffmpeg_directory=tmp_path, sleep=waits.append
    )
    assert found.name == "d_JST_youtube-abcdefghijk.mp4"
    assert waits == [900.0]


def test_a_final_original_downloads_nothing_and_failures_retry_then_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_kwargs: object) -> Path:
        raise ReplayError("A provisional original waits")

    monkeypatch.setattr(youtube_original, "download_verified", refuse)
    monkeypatch.setattr(youtube_intake, "ATTEMPTS", 2)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ReplayError, match="No final original"):
        youtube_intake.wait_for_original(
            URL, root=empty, ffmpeg_directory=tmp_path, sleep=lambda _s: None
        )
    original(tmp_path, provisional=False)
    found = youtube_intake.wait_for_original(
        URL, root=tmp_path, ffmpeg_directory=tmp_path, sleep=lambda _s: None
    )
    assert found.name == "d_JST_youtube-abcdefghijk.mp4"


def test_a_directory_without_its_movie_is_not_an_original(tmp_path: Path) -> None:
    original(tmp_path, provisional=False).unlink()
    assert youtube_intake.final_original(tmp_path, "abcdefghijk") is None


def test_a_provisional_copy_counts_only_when_accepted(tmp_path: Path) -> None:
    original(tmp_path, provisional=True)
    assert youtube_intake.final_original(tmp_path, "abcdefghijk") is None
    found = youtube_intake.final_original(tmp_path, "abcdefghijk", accept_provisional=True)
    assert found == tmp_path / "d_JST_youtube-abcdefghijk/d_JST_youtube-abcdefghijk.mp4"


def test_intake_binds_once_and_queues_and_main_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original(tmp_path / "root", provisional=False)
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    checkout = tmp_path / "checkout"
    bound: list[str] = []
    monkeypatch.setattr(
        youtube_intake, "measured_config", lambda _original, **_options: {"version": 1}
    )

    def bind(root: Path, *, source: Path, **_kwargs: object) -> Path:
        bound.append(source.name)
        (root / "edit-config.json").write_text("{}", encoding="utf-8")
        return root / "edit-config.json"

    monkeypatch.setattr(edit_completion, "create_youtube_config", bind)
    first = youtube_intake.intake(
        URL,
        root=tmp_path / "root",
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=checkout,
        display="fixed",
    )
    again = youtube_intake.intake(
        URL,
        root=tmp_path / "root",
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=checkout,
        display="fixed",
    )
    assert (first, again) == ("youtube-abcdefghijk", "youtube-abcdefghijk")
    assert bound == ["d_JST_youtube-abcdefghijk.mp4"]
    assert json.loads(queue.read_text(encoding="utf-8"))["recordings"] == ["youtube-abcdefghijk"]

    monkeypatch.chdir(checkout)
    arguments = ["--queue", str(queue), "--root", str(tmp_path / "root"),
                 "--ffmpeg-directory", str(tmp_path)]  # fmt: skip
    assert youtube_intake.main([*arguments, URL]) == 0

    def broken(_url: str, **_kwargs: object) -> str:
        raise ReplayError("broken")

    monkeypatch.setattr(youtube_intake, "intake", broken)
    assert youtube_intake.main([*arguments, URL]) == 1
    assert capsys.readouterr().err == "https://www.youtube.com/watch?v=abcdefghijk: broken\n"
    # A pasted live link reaches the intake as the watch URL.
    assert youtube_intake.main([*arguments, "https://www.youtube.com/live/abcdefghijk?si=x"]) == 1
    assert capsys.readouterr().err == "https://www.youtube.com/watch?v=abcdefghijk: broken\n"
    with pytest.raises(SystemExit) as refused:
        youtube_intake.main([*arguments, "https://www.youtube.com/playlist?list=PL1"])
    assert refused.value.code == 2
    assert capsys.readouterr().err.endswith(
        "error: Not a link to one YouTube video: https://www.youtube.com/playlist?list=PL1\n"
    )


def test_pasted_links_become_the_watch_url() -> None:
    assert (
        youtube_intake.canonical_url("https://www.youtube.com/live/TD1muDoK2Tg")
        == "https://www.youtube.com/watch?v=TD1muDoK2Tg"
    )
    assert (
        youtube_intake.canonical_url("https://youtu.be/TD1muDoK2Tg?t=30")
        == "https://www.youtube.com/watch?v=TD1muDoK2Tg"
    )
    assert (
        youtube_intake.canonical_url("https://m.youtube.com/watch?feature=share&v=TD1muDoK2Tg&t=4s")
        == "https://www.youtube.com/watch?v=TD1muDoK2Tg"
    )
    assert (
        youtube_intake.canonical_url("https://youtube.com/watch?v=TD1muDoK2Tg")
        == "https://www.youtube.com/watch?v=TD1muDoK2Tg"
    )
    with pytest.raises(ReplayError, match="Not a link to one YouTube video: https://www.youtube"):
        youtube_intake.canonical_url("https://www.youtube.com/live/TD1muDoK2T")
    with pytest.raises(ReplayError, match="Not a link to one YouTube video: http://youtu.be"):
        youtube_intake.canonical_url("http://youtu.be/TD1muDoK2Tg")


def test_the_signed_in_browser_reaches_the_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    seen: list[object] = []

    def download(**kwargs: object) -> Path:
        seen.append(kwargs["cookies_from_browser"])
        return original(root, provisional=False)

    monkeypatch.setattr(youtube_original, "download_verified", download)
    monkeypatch.setattr(
        youtube_intake, "measured_config", lambda _original, **_options: {"version": 1}
    )
    monkeypatch.setattr(edit_completion, "create_youtube_config", lambda root, **_kwargs: root)
    monkeypatch.chdir(checkout)
    arguments = ["--queue", str(queue), "--root", str(root), "--ffmpeg-directory", str(tmp_path),
                 "--cookies-from-browser", "chrome:Default", "--display", "fixed"]  # fmt: skip
    assert youtube_intake.main([*arguments, URL]) == 0
    assert seen == ["chrome:Default"]


@pytest.mark.parametrize(
    ("width", "height", "aspect", "display", "orientation"),
    [
        (1080, 1920, "auto", None, "source"),
        (1080, 1920, "portrait", None, "source"),
        (
            1920,
            1080,
            "auto",
            "character",
            {"aspect": [9, 16], "follow": "character", "upscale": True},
        ),
        (1920, 1080, "landscape", "fixed", {"aspect": [9, 16], "follow": "fixed"}),
    ],
)  # fmt: skip
def test_settings_follow_the_measured_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    height: int,
    aspect: str,
    display: str | None,
    orientation: object,
) -> None:
    movie = original(tmp_path, provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    output = json.dumps({"streams": [{"width": width, "height": height}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=output))
    settings = youtube_intake.measured_config(movie, aspect=aspect, display=display)
    assert settings == {
        "version": 1,
        "orientation": orientation,
        "speakers": {"count": 1},
        "captions": {"layout": {
            "canvas": [1080, 1920], "align": "centre", "originX": 0,
            "regionTop": 1300, "regionBottom": 1800, "regionRight": 1080,
        }},
        "cut": {"nonSpeech": True},
        "cleanup": {"sourceCaptions": True, "commentBoxes": False},
        "audio": {"repair": True},
        "channelLabel": "label",
    }  # fmt: skip
    video_config.validated(settings)  # raises when the settings are not valid


def test_the_bust_window_is_measured_with_the_pipelines_own_detector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The intake measures with the pinned checkpoint the pipeline runs, not its own guess."""
    defaults = tmp_path / "DEFAULTS-v1.json"
    defaults.write_text(
        json.dumps({
            "yolo": {
                "weights": "edits/models/yolo/avatar-face-caption-v2.pt",
                "sha256": "a" * 64,
                "configDirectory": "edits/models/yolo/config",
            }
        }),
        encoding="utf-8",
    )  # fmt: skip
    movie = original(tmp_path, provisional=False)
    calls: list[dict[str, object]] = []

    def measured(source: Path, **options: object) -> object:
        calls.append({"source": source, **options})
        return SimpleNamespace(window=(1400, 540, 520, 520))

    monkeypatch.setattr(character_bust, "measured", measured)
    window = youtube_intake.bust_window(
        movie,
        defaults=defaults,
        ffmpeg_directory=tmp_path / "bin",
        checkout=tmp_path,
    )()
    assert window == (1400, 540, 520, 520)
    assert calls[0]["source"] == movie
    assert calls[0]["ffmpeg"] == str(tmp_path / "bin/ffmpeg")
    assert calls[0]["ffprobe"] == str(tmp_path / "bin/ffprobe")
    assert calls[0]["weights"] == Path("edits/models/yolo/avatar-face-caption-v2.pt")
    assert calls[0]["weights_sha256"] == "a" * 64
    assert calls[0]["config_directory"] == Path("edits/models/yolo/config")
    assert calls[0]["work"] == tmp_path / "edits"


def test_a_bust_intake_writes_the_measured_window_into_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window the detector measured is what the queued recording's settings carry."""
    movie = original(tmp_path / "root", provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    wide = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=wide))
    monkeypatch.setattr(edit_completion, "create_youtube_config", lambda root, **_k: root)
    defaults = tmp_path / "DEFAULTS.json"
    defaults.write_text(
        json.dumps({"yolo": {"weights": "w.pt", "sha256": "0", "configDirectory": "c"}}),
        encoding="utf-8",
    )  # noqa: E501

    def measure() -> tuple[int, int, int, int]:
        return (1400, 540, 520, 520)

    youtube_intake.intake(
        URL,
        root=tmp_path / "root",
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=checkout,
        display="bust",
        defaults=defaults,
        inset=measure,
    )
    settings = json.loads(
        (checkout / "edits" / "youtube-abcdefghijk" / "video-config.json").read_text(
            encoding="utf-8"
        )
    )
    assert settings["orientation"] == {
        "aspect": [9, 16],
        "follow": "bust",
        "inset": [1400, 540, 520, 520],
    }
    video_config.validated(settings)


def test_a_bust_intake_without_the_detector_defaults_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is measured or queued when the defaults the detector needs are missing."""
    monkeypatch.setattr(
        youtube_intake, "wait_for_original", lambda _url, **_options: tmp_path / "original.mp4"
    )
    monkeypatch.setattr(
        youtube_intake, "character_bust", SimpleNamespace(measured=lambda *_a, **_k: None)
    )
    with pytest.raises(ReplayError, match="detector defaults"):
        youtube_intake.intake(
            URL,
            root=tmp_path,
            ffmpeg_directory=tmp_path / "bin",
            queue=tmp_path / "queue.json",
            checkout=tmp_path,
            display="bust",
        )


def test_a_bust_display_measures_the_window_only_for_a_wide_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The detector runs once, and only when the framing actually needs its measurement."""
    movie = original(tmp_path, provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    output = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=output))
    measured: list[bool] = []

    def inset() -> tuple[int, int, int, int]:
        measured.append(True)
        return (1400, 540, 520, 520)

    settings = youtube_intake.measured_config(movie, display="bust", inset=inset)
    assert settings["orientation"] == {
        "aspect": [9, 16],
        "follow": "bust",
        "inset": [1400, 540, 520, 520],
    }
    assert measured == [True]
    video_config.validated(settings)
    with pytest.raises(ReplayError, match="needs the measured character window"):
        youtube_intake.measured_config(movie, display="bust")


def test_the_intake_choices_reach_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = original(tmp_path, provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    output = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=output))
    settings = youtube_intake.measured_config(
        movie,
        display="character",
        speakers=3,
        subtitles=True,
        silence_cut=False,
        speech_correction=False,
    )
    assert settings["speakers"] == {"count": 3}
    assert settings["cleanup"] == {"sourceCaptions": False, "commentBoxes": False}
    assert settings["cut"] == {"nonSpeech": False}
    assert settings["audio"] == {"repair": False}
    video_config.validated(settings)


def test_keeping_the_music_leaves_the_movie_voice_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The BGM choice no longer bakes the mix in: the movie stays voice-only (youtube-nq7rRvTu82Q).

    The separated bed beside the movie carries the music, so a session-wide toggle can never
    turn into a permanent delivered-audio intent.
    """
    movie = original(tmp_path, provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    output = json.dumps({"streams": [{"width": 1080, "height": 1920}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=output))
    settings = youtube_intake.measured_config(movie, bgm=True)
    assert settings["audio"] == {"repair": True}
    video_config.validated(settings)


def test_a_wide_source_needs_a_display_choice_and_a_portrait_one_refuses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = original(tmp_path, provisional=False)
    wide = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=wide))
    with pytest.raises(ReplayError, match="needs a display choice"):
        youtube_intake.measured_config(movie)
    tall = json.dumps({"streams": [{"width": 1080, "height": 1920}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=tall))
    with pytest.raises(ReplayError, match="display choice does not apply"):
        youtube_intake.measured_config(movie, aspect="portrait", display="fixed")


def test_a_download_in_progress_is_listed_as_downloading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    captures = tmp_path / "jobs" / "captures"
    seen: list[list[str]] = []

    def download(**_kwargs: object) -> Path:
        seen.append(sorted(path.name for path in captures.glob("*.json")))
        return original(root, provisional=False)

    def bind(edit_root: Path, *, source: Path, **_kwargs: object) -> Path:
        (edit_root / "edit-config.json").write_text("{}", encoding="utf-8")
        return edit_root / "edit-config.json"

    monkeypatch.setattr(youtube_original, "download_verified", download)
    monkeypatch.setattr(
        youtube_intake, "measured_config", lambda _original, **_options: {"version": 1}
    )
    monkeypatch.setattr(edit_completion, "create_youtube_config", bind)
    youtube_intake.intake(
        URL,
        root=root,
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=tmp_path / "checkout",
        display="fixed",
        captures=captures,
    )
    assert seen == [["youtube-abcdefghijk.json"]]
    assert list(captures.glob("*.json")) == []


def test_a_screen_intake_keeps_the_whole_picture_between_bars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--display screen`` is the bust layout with the measured screen kept whole."""
    movie = original(tmp_path / "root", provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    wide = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=wide))
    monkeypatch.setattr(edit_completion, "create_youtube_config", lambda root, **_k: root)
    defaults = tmp_path / "DEFAULTS.json"
    defaults.write_text(
        json.dumps({"yolo": {"weights": "w.pt", "sha256": "0", "configDirectory": "c"}}),
        encoding="utf-8",
    )  # noqa: E501
    youtube_intake.intake(
        URL,
        root=tmp_path / "root",
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=checkout,
        display="screen",
        defaults=defaults,
        inset=lambda: (1400, 540, 520, 520),
    )
    settings = json.loads(
        (checkout / "edits" / "youtube-abcdefghijk" / "video-config.json").read_text(
            encoding="utf-8"
        )
    )
    assert settings["orientation"] == {
        "aspect": [9, 16],
        "follow": "bust",
        "inset": [1400, 540, 520, 520],
        "picture": "screen",
    }
    video_config.validated(settings)


def intake_into(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    display: str | None = None,
    caption_preset: str | None = None,
) -> Path:
    """One wide-source intake into a scratch checkout, returning the recording's edit root."""
    movie = original(tmp_path / "root", provisional=False)
    (movie.parent / "channel.json").write_text(json.dumps({"channel": "label"}), encoding="utf-8")
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps({"version": 1, "slots": 2, "paused": False, "recordings": []}),
        encoding="utf-8",
    )
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    wide = json.dumps({"streams": [{"width": 1920, "height": 1080}]})
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=wide))
    monkeypatch.setattr(edit_completion, "create_youtube_config", lambda root, **_k: root)
    youtube_intake.intake(
        URL,
        root=tmp_path / "root",
        ffmpeg_directory=tmp_path,
        queue=queue,
        checkout=checkout,
        display=display,
        caption_preset=caption_preset,
    )
    return checkout / "edits" / "youtube-abcdefghijk"


def test_the_viewers_subtitle_combination_is_kept_beside_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The combination the Viewer chose is stored, so the caption plan can draw it later."""
    chosen = {"version": 1, "preset": "large-sunset", "name": "大きめ×夕焼け",
              "style": {"fontName": "HiraginoSans-W6", "fontSize": 100},
              "colours": {"top": "#FFD166", "bottom": "#EF476F", "shadow": "#000000"}}  # fmt: skip
    root = intake_into(tmp_path, monkeypatch, display="fixed", caption_preset=json.dumps(chosen))
    stored = json.loads((root / youtube_intake.PRESET).read_text(encoding="utf-8"))
    assert stored == chosen


def test_a_combination_that_is_not_a_selection_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for refused in ('{"version": 2}', '{"version": 1, "preset": "x"}', "[]"):
        with pytest.raises(ReplayError, match="caption-preset"):
            intake_into(tmp_path / str(len(refused)), monkeypatch, caption_preset=refused)
