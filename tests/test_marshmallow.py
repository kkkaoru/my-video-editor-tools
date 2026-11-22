"""A marshmallow card is drawn from the message's own text and the service's reference files."""

import json
from pathlib import Path

import pytest
from PIL import Image

from replay import caption_plan, marshmallow
from replay.core import ReplayError

FIXTURE = Path(__file__).parent / "fixtures" / "caption-plan-v1.json"
MESSAGE = (
    "アラサー喪女！2年くらい2人で遊んだり旅行したりしてる好きな人がいて、"
    "想いを伝えたけど曖昧な返事しかこず未だ仲のいい友人！"
)


def pixel(picture: Image.Image, at: tuple[int, int]) -> tuple[int, ...]:
    value = picture.getpixel(at)
    assert isinstance(value, tuple)
    return value


def test_a_card_is_the_reference_layout_with_transparent_outer_corners(tmp_path: Path) -> None:
    out = tmp_path / "card.png"
    marshmallow.render(MESSAGE, out, marshmallow.Card(width=540))
    with Image.open(out) as picture:
        width, height = picture.size
        # Outer corners outside the rounded pink frame are transparent (no white background).
        assert pixel(picture, (0, 0))[3] == 0
        assert pixel(picture, (width - 1, 0))[3] == 0
        assert pixel(picture, (0, height - 1))[3] == 0
        assert pixel(picture, (width - 1, height - 1))[3] == 0
        # The frame is the reference's pink, the card inside it white.
        assert pixel(picture, (4, height // 2))[:3] == marshmallow.PINK[:3]
        assert pixel(picture, (width // 2, 40))[:3] == (255, 255, 255)
        assert width == 540
        short = tmp_path / "short.png"
        marshmallow.render("あ", short, marshmallow.Card(width=540))
        with Image.open(short) as small:
            assert height > small.size[1]


def test_the_message_is_wrapped_to_the_cards_own_width() -> None:
    face = marshmallow.font(20)
    lines = marshmallow.wrapped(MESSAGE, face, 200)
    assert len(lines) > 3
    assert all(face.getlength(line) <= 200 for line in lines)
    assert "".join(lines) == MESSAGE
    # An authored line break and a blank line stay.
    assert marshmallow.wrapped("あ\n\nい", face, 200) == ["あ", "", "い"]


def test_a_card_refuses_a_message_it_cannot_draw(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="needs the message"):
        marshmallow.render("   ", tmp_path / "empty.png")
    with pytest.raises(ReplayError, match="320–4096"):
        marshmallow.Card(width=200).validate()
    with pytest.raises(ReplayError, match="line spacing"):
        marshmallow.Card(spacing=0.5).validate()


def test_an_interval_lies_inside_the_movie() -> None:
    assert marshmallow.intervals(900, [(0, 20)]) == [{"startFrame": 0, "endFrame": 600}]
    assert marshmallow.intervals(900, [(29.5, 40)]) == [{"startFrame": 885, "endFrame": 900}]
    with pytest.raises(ReplayError, match="At least one"):
        marshmallow.intervals(900, [])
    with pytest.raises(ReplayError, match="start < end"):
        marshmallow.intervals(900, [(5, 5)])
    with pytest.raises(ReplayError, match="empty"):
        marshmallow.intervals(900, [(40, 60)])


def test_build_writes_the_card_and_its_sidecar_beside_the_movie(tmp_path: Path) -> None:
    plan = json.loads(FIXTURE.read_text(encoding="utf-8"))
    plan["movie"] = "movie.mp4"
    plan["safeLeft"], plan["safeRight"] = 81, 81
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(b"")
    (tmp_path / "movie.captions.json").write_text(
        json.dumps(caption_plan.validate(plan)), encoding="utf-8"
    )
    image, sidecar = marshmallow.build(movie, start=0, end=10, text=MESSAGE)
    assert image.name == "movie.marshmallow.png"
    assert image.is_file()
    assert (tmp_path / "movie.caption-stand-in.png").is_file()
    document = json.loads(sidecar.read_text(encoding="utf-8"))
    assert document["image"] == image.name
    assert (document["width"], document["height"]) == (plan["width"], plan["height"])
    assert (document["safeLeft"], document["safeRight"]) == (81, 81)
    assert document["intervals"] == [{"startFrame": 0, "endFrame": 300}]


def test_a_movie_without_a_plan_cannot_place_a_card(tmp_path: Path) -> None:
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(b"")
    with pytest.raises(ReplayError, match="no caption plan"):
        marshmallow.build(movie, start=0, end=10, text=MESSAGE)


def test_the_card_options_are_bounded() -> None:
    with pytest.raises(ReplayError, match="0.02–0.2"):
        marshmallow.Card(text_share=0.5).validate()
    with pytest.raises(ReplayError, match="0.0–0.3"):
        marshmallow.Card(text_inset=0.5).validate()


def test_a_missing_font_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReplayError, match="No Japanese font"):
        marshmallow.font(20, tmp_path / "absent.ttf")


def test_an_empty_message_wraps_to_one_empty_line() -> None:
    assert marshmallow.wrapped("", marshmallow.font(20), 200) == [""]


def test_the_ocr_helper_reads_the_screenshot(tmp_path: Path) -> None:
    screenshot = tmp_path / "shot.png"
    screenshot.write_bytes(b"png")
    with pytest.raises(ReplayError, match="does not exist"):
        marshmallow.ocr_text(tmp_path / "absent.png", tmp_path / "ocr")
    helper = tmp_path / "ocr"
    with pytest.raises(ReplayError, match="not built"):
        marshmallow.ocr_text(screenshot, helper)
    helper.write_text("#!/bin/sh\necho こんにちは\n", encoding="utf-8")
    helper.chmod(0o755)
    assert marshmallow.ocr_text(screenshot, helper) == "こんにちは\n"
    refusing = tmp_path / "refuse"
    refusing.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusing.chmod(0o755)
    with pytest.raises(ReplayError, match="OCR failed"):
        marshmallow.ocr_text(screenshot, refusing)


def test_the_command_line_draws_a_card_and_writes_a_delivery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    message = tmp_path / "message.txt"
    message.write_text(MESSAGE, encoding="utf-8")
    out = tmp_path / "card.png"
    assert marshmallow.main(["render", str(message), str(out), "--width", "540"]) == 0
    assert out.is_file()
    assert capsys.readouterr().out.strip() == str(out)
    monkeypatch.setattr(marshmallow, "ocr_text", lambda path: MESSAGE)
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"png")
    scanned = tmp_path / "scanned.png"
    assert marshmallow.main(["render", "--ocr", str(shot), str(scanned), "--width", "540"]) == 0
    plan = json.loads(FIXTURE.read_text(encoding="utf-8"))
    plan["movie"] = "movie.mp4"
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(b"")
    (tmp_path / "movie.captions.json").write_text(
        json.dumps(caption_plan.validate(plan)), encoding="utf-8"
    )
    assert (
        marshmallow.main(
            ["build", str(movie), "--start", "0", "--end", "10",
             "--text", str(message), "--width", "540"]
        )
        == 0
    )  # fmt: skip
    assert (tmp_path / "movie.marshmallow.png").is_file()
    printed = capsys.readouterr().out.strip().splitlines()
    assert printed[-1].endswith("movie.marshmallow.json")
    assert marshmallow.main(["ocr", str(shot)]) == 0
    assert capsys.readouterr().out == MESSAGE
    with pytest.raises(ReplayError, match="Supply --text FILE or --ocr"):
        marshmallow.main(["build", str(movie), "--start", "0", "--end", "10"])
