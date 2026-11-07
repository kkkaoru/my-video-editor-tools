import json
from pathlib import Path

import pytest
from PIL import Image, ImageFont

from replay import cover_video
from replay.core import ReplayError
from replay.cover_config import CoverConfig, parse_cover_config
from replay.cover_video import AppCue, Cue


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
                "output_video": "out/v.mp4",
            },
            "lyrics": ["line"],
            "duration": 3.5,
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
            "video": {"font": "f.ttc", "foreground_y": 380, "caption_center_y": 1000, "fps": 24},
        },
        root=root,
    )


@pytest.fixture
def default_font(monkeypatch: pytest.MonkeyPatch) -> None:
    base = ImageFont.load_default(70)
    assert isinstance(base, ImageFont.FreeTypeFont)

    def fake_truetype(_path: str, size: int) -> object:
        return base.font_variant(size=size)

    monkeypatch.setattr(ImageFont, "truetype", fake_truetype)


def test_the_rows_of_a_lone_cue_join_into_one_line_without_the_mark() -> None:
    cues = [AppCue(start=1.0, end=2.0, lines=("ab", "cd。"))]
    assert cover_video.group_screens(cues) == [Cue(start=1.0, end=2.0, text="abcd")]


def test_cues_split_inside_a_line_join_into_one_line() -> None:
    cues = [
        AppCue(start=1.0, end=2.0, lines=("a", "b")),
        AppCue(start=2.0, end=3.0, lines=("cd。",)),
        AppCue(start=3.0, end=4.0, lines=("ef。",)),
    ]
    assert cover_video.group_screens(cues) == [
        Cue(start=1.0, end=3.0, text="abcd"),
        Cue(start=3.0, end=4.0, text="ef"),
    ]


def test_only_the_end_of_a_line_drops_the_mark() -> None:
    cues = [AppCue(start=1.0, end=2.0, lines=("ab。", "cd。"))]
    assert cover_video.group_screens(cues) == [Cue(start=1.0, end=2.0, text="ab。cd")]


def test_symbols_in_a_line_stay() -> None:
    cues = [AppCue(start=1.0, end=2.0, lines=("(a b)!♡。",))]
    assert cover_video.group_screens(cues) == [Cue(start=1.0, end=2.0, text="(a b)!♡")]


def test_an_unfinished_line_is_rejected() -> None:
    with pytest.raises(ReplayError, match="does not end a lyric line"):
        cover_video.group_screens([AppCue(start=1.0, end=2.0, lines=("ab",))])


def test_read_cues_groups_the_layout(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text(
        json.dumps({"cues": [{"start": 1, "end": 2, "lines": ["a。"]}]}), encoding="utf-8"
    )
    assert cover_video.read_cues(path) == [Cue(start=1.0, end=2.0, text="a")]


def test_lead_cues_show_each_screen_early_and_never_two_at_once() -> None:
    cues = [
        Cue(start=0.05, end=2.0, text="a"),
        Cue(start=2.05, end=3.0, text="b"),
        Cue(start=4.0, end=5.0, text="c"),
    ]
    assert cover_video.lead_cues(cues) == [
        Cue(start=0.0, end=1.949, text="a"),
        Cue(start=1.95, end=3.0, text="b"),
        Cue(start=3.9, end=5.0, text="c"),
    ]


def test_read_cues_asks_for_the_captions_stage(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="Run the captions stage first"):
        cover_video.read_cues(tmp_path / "missing.json")


def test_read_cues_need_cues(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text('{"cues": []}', encoding="utf-8")
    with pytest.raises(ReplayError, match="no cues"):
        cover_video.read_cues(path)


def test_read_cues_reject_a_non_object_cue(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text('{"cues": [1]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must be an object"):
        cover_video.read_cues(path)


def test_read_cues_reject_missing_times(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text('{"cues": [{"start": 1, "lines": ["a"]}]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="start and end times"):
        cover_video.read_cues(path)


def test_read_cues_reject_empty_lines(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text('{"cues": [{"start": 1, "end": 2, "lines": []}]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must have text lines"):
        cover_video.read_cues(path)


def test_read_cues_reject_a_non_text_line(tmp_path: Path) -> None:
    path = tmp_path / "layout.json"
    path.write_text('{"cues": [{"start": 1, "end": 2, "lines": [1]}]}', encoding="utf-8")
    with pytest.raises(ReplayError, match="must have text lines"):
        cover_video.read_cues(path)


@pytest.mark.usefixtures("default_font")
def test_a_short_line_keeps_the_full_font_size() -> None:
    assert cover_video.fit_font_size(["ab"], font_path=Path("f.ttc")) == 70


@pytest.mark.usefixtures("default_font")
def test_the_widest_line_sets_a_size_that_stays_inside_the_side_margins() -> None:
    long_line = "W" * 16
    size = cover_video.fit_font_size(["ab", long_line], font_path=Path("f.ttc"))
    assert 36 <= size < 70
    assert 860 < ImageFont.truetype("f.ttc", size).getlength(long_line) <= 900


@pytest.mark.usefixtures("default_font")
def test_a_line_too_long_for_a_readable_size_is_rejected() -> None:
    with pytest.raises(ReplayError, match="too long for one line"):
        cover_video.fit_font_size(["ab", "W" * 100], font_path=Path("f.ttc"))


@pytest.mark.usefixtures("default_font")
def test_draw_cue_centres_one_row_on_a_transparent_canvas(tmp_path: Path) -> None:
    output = tmp_path / "cue.png"
    cover_video.draw_cue("ab", font_path=Path("f.ttc"), font_size=70, center_y=1000, output=output)
    with Image.open(output) as image:
        assert image.size == (1080, 1920)
        assert image.getpixel((0, 0)) == (0, 0, 0, 0)
        box = image.getbbox()
    assert box is not None
    assert 900 < box[1] < box[3] < 1100


@pytest.mark.usefixtures("default_font")
def test_draw_cue_scales_the_outline_with_the_font(tmp_path: Path) -> None:
    large, small = tmp_path / "large.png", tmp_path / "small.png"
    cover_video.draw_cue("ab", font_path=Path("f.ttc"), font_size=70, center_y=1000, output=large)
    cover_video.draw_cue("ab", font_path=Path("f.ttc"), font_size=35, center_y=1000, output=small)
    with Image.open(large) as big_image, Image.open(small) as small_image:
        big_box, small_box = big_image.getbbox(), small_image.getbbox()
    assert big_box is not None
    assert small_box is not None
    assert small_box[2] - small_box[0] < (big_box[2] - big_box[0]) * 0.6


def test_video_graph_chains_one_overlay_per_screen() -> None:
    cues = [
        Cue(start=1.0, end=2.0, text="a"),
        Cue(start=2.5, end=3.0, text="b"),
    ]
    assert cover_video.video_graph(cues, foreground_y=380) == (
        "[0:v]split[a][b];"
        "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "gblur=sigma=40,eq=brightness=-0.10[bg];"
        "[b]scale=1080:-2:flags=lanczos[fg];"
        "[bg][fg]overlay=(W-w)/2:380[v0];"
        "[v0][2:v]overlay=enable='between(t,1.0,2.0)'[v1];"
        "[v1][3:v]overlay=enable='between(t,2.5,3.0)'[v2];"
        "[v2]format=yuv420p[vo]"
    )


def test_render_draws_every_screen_encodes_and_removes_the_images(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = make_config(tmp_path)
    layout = tmp_path / "cap/out/fit.transcript.json"
    layout.parent.mkdir(parents=True)
    layout.write_text(
        json.dumps({"cues": [{"start": 1, "end": 2, "lines": ["a", "b。"]}]}), encoding="utf-8"
    )
    drawn: list[tuple[str, int, int]] = []
    encoded: list[tuple[str, ...]] = []

    def fake_fit(_: list[str], *, font_path: Path) -> int:
        return len(font_path.name) + 50

    def fake_draw(
        text: str, *, font_path: Path, font_size: int, center_y: int, output: Path
    ) -> None:
        drawn.append((text, font_size, center_y))
        output.write_bytes(font_path.name.encode())

    def fake_ffmpeg(*arguments: str) -> None:
        encoded.append(arguments)

    monkeypatch.setattr(cover_video, "fit_font_size", fake_fit)
    monkeypatch.setattr(cover_video, "draw_cue", fake_draw)
    monkeypatch.setattr(cover_video, "ffmpeg", fake_ffmpeg)
    cover_video.render(config)
    assert drawn == [("ab", 55, 1000)]
    assert encoded[0][:4] == (
        "-i",
        str(tmp_path / "s.mp4"),
        "-i",
        str(tmp_path / "render/mix.wav"),
    )
    assert encoded[0][-1] == str(tmp_path / "out/v.mp4")
    assert "3.5" in encoded[0]
    assert (tmp_path / "out").is_dir()
    assert not (tmp_path / "render/cues").exists()


def test_render_removes_the_images_when_encoding_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = make_config(tmp_path)
    layout = tmp_path / "cap/out/fit.transcript.json"
    layout.parent.mkdir(parents=True)
    layout.write_text(
        json.dumps({"cues": [{"start": 1, "end": 2, "lines": ["a。"]}]}), encoding="utf-8"
    )

    def fake_fit(_: list[str], *, font_path: Path) -> int:
        return len(font_path.name)

    def fake_draw(_: str, *, font_path: Path, font_size: int, center_y: int, output: Path) -> None:
        output.write_text(f"{font_path}{font_size}{center_y}", encoding="utf-8")

    def failing_ffmpeg(*_: str) -> None:
        raise ReplayError("encode failed")

    monkeypatch.setattr(cover_video, "fit_font_size", fake_fit)
    monkeypatch.setattr(cover_video, "draw_cue", fake_draw)
    monkeypatch.setattr(cover_video, "ffmpeg", failing_ffmpeg)
    with pytest.raises(ReplayError, match="encode failed"):
        cover_video.render(config)
    assert not (tmp_path / "render/cues").exists()
