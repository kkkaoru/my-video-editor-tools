import pytest

from replay.caption_safe_zone import safe_vertical, safe_width, safe_zone
from replay.core import ReplayError


def test_each_listed_size_has_its_own_margins() -> None:
    assert safe_zone(720, 1280) == (40, 40)
    assert safe_zone(1080, 1920) == (54, 54)
    assert safe_zone(1280, 720) == (70, 70)
    assert safe_zone(1920, 1080) == (106, 106)
    assert safe_zone(3840, 2160) == (212, 212)


def test_an_unlisted_size_scales_the_row_nearest_in_aspect() -> None:
    assert safe_zone(2560, 1440) == (140, 140)
    assert safe_zone(1440, 2560) == (80, 80)
    assert safe_zone(1000, 1000) == (56, 56)


def test_the_portrait_width_is_a_tenth_wider_than_the_calibration() -> None:
    assert safe_width(1080, 1920) == 972


def test_the_top_and_bottom_margin_is_a_tenth_of_the_height() -> None:
    assert safe_vertical(1920) == (192, 192)
    assert safe_vertical(1080) == (108, 108)
    assert safe_vertical(1285) == (128, 128)


def test_a_frame_without_a_size_is_refused() -> None:
    with pytest.raises(ReplayError):
        safe_zone(0, 1920)
    with pytest.raises(ReplayError):
        safe_vertical(0)
