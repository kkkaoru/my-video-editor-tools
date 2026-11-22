from pathlib import Path

import pytest
from PIL import Image, ImageFont

from replay import qa_card
from replay.core import ReplayError
from replay.qa_card import CardStyle


@pytest.fixture
def default_font(monkeypatch: pytest.MonkeyPatch) -> None:
    base = ImageFont.load_default(20)
    assert isinstance(base, ImageFont.FreeTypeFont)

    def fake_truetype(_path: str, size: int) -> object:
        return base.font_variant(size=size)

    monkeypatch.setattr(ImageFont, "truetype", fake_truetype)


@pytest.mark.usefixtures("default_font")
def test_lines_keep_breaks_and_wrap_by_letter() -> None:
    font = ImageFont.truetype("f.ttc", 10)
    assert qa_card.lines("abcdefgh\nij", font, font.getlength("abc")) == ["abc", "def", "gh", "ij"]


@pytest.mark.usefixtures("default_font")
def test_render_draws_the_card_text_and_footer_at_scale() -> None:
    image = qa_card.render("WWWW", CardStyle(scale=2.0))
    assert image.size == (1256, 607)
    assert image.getpixel((5, 5)) == (233, 164, 164)
    assert image.getpixel((628, 40)) == (255, 255, 255)
    assert image.crop((90, 200, 400, 360)).getextrema()[0] == (52, 255)
    assert image.crop((500, 500, 760, 570)).getextrema()[0] == (182, 255)


@pytest.mark.usefixtures("default_font")
def test_render_puts_the_logo_unaltered_under_the_card(tmp_path: Path) -> None:
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (10, 10), (10, 200, 30, 255)).save(logo)
    image = qa_card.render("Q", CardStyle(scale=1.0, logo=logo))
    assert image.size == (628, 352)
    assert image.getpixel((314, 320)) == (10, 200, 30)


def test_render_refuses_empty_text() -> None:
    with pytest.raises(ReplayError, match="needs text"):
        qa_card.render(" ", CardStyle())


@pytest.mark.usefixtures("default_font")
def test_main_writes_the_card_and_refuses_to_overwrite(tmp_path: Path) -> None:
    output = tmp_path / "card.png"
    assert qa_card.main([str(output), "--text", "A\\nB", "--scale", "1"]) == 0
    with Image.open(output) as image:
        assert image.size == (628, 304)
    with pytest.raises(ReplayError, match="exists already"):
        qa_card.main([str(output), "--text", "A"])
