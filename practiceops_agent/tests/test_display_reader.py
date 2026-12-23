"""The fridge and freezer display reader: synthetic seven-segment digits and the two real displays."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import display_reader as dr  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
PATTERN = {d: seg for seg, d in dr.DIGITS.items() if seg != "abcf"}  # digit -> lit segments
# Each segment as a line from (across, down) to (across, down) in an upright digit, matching SEGMENTS.
LINES = {"a": ((0.12, 0.06), (0.88, 0.06)), "b": ((0.88, 0.06), (0.88, 0.5)), "c": ((0.88, 0.5), (0.88, 0.94)),
         "d": ((0.12, 0.94), (0.88, 0.94)), "e": ((0.12, 0.5), (0.12, 0.94)), "f": ((0.12, 0.06), (0.12, 0.5)),
         "g": ((0.12, 0.5), (0.88, 0.5))}


def draw(text: str, height: int = 40, slant: float = 0.18, unit_mark: bool = True) -> list[list[bool]]:
    """A display showing `text` the way the fridge controller draws it: slanted digits, a °-style mark."""
    width = height // 2
    w = 20 + len(text) * (width + height // 3) + int(height * slant) + 30
    h = height + 30
    mask = [[False] * w for _ in range(h)]
    thick = max(2, height // 10)

    def dot(x, y):
        for yy in range(int(y) - thick // 2, int(y) + thick // 2 + 1):
            for xx in range(int(x) - thick // 2, int(x) + thick // 2 + 1):
                if 0 <= yy < h and 0 <= xx < w:
                    mask[yy][xx] = True

    x0, top = 10, 15
    for ch in text:
        if ch == "-":
            for i in range(width):
                dot(x0 + i + height * slant * 0.5, top + height * 0.5)
            x0 += width + height // 3
            continue
        if ch == ".":
            dot(x0, top + height - thick)
            dot(x0 + 1, top + height - thick)
            x0 += thick * 3
            continue
        for seg in PATTERN[ch]:
            (u1, v1), (u2, v2) = LINES[seg]
            for i in range(41):
                u, v = u1 + (u2 - u1) * i / 40, v1 + (v2 - v1) * i / 40
                dot(x0 + u * width + (1 - v) * height * slant, top + v * height)
        x0 += width + height // 3
    if unit_mark:  # the small °C, touching the last digit's top right corner
        for i in range(height // 4):
            dot(x0 - height // 6 + i // 2 + height * slant, top + 1)
            dot(x0 - height // 6 + height * slant, top + 1 + i // 2)
    return mask


@pytest.mark.parametrize("digit", list("0123456789"))
def test_every_digit_reads(digit):
    assert dr.read_text(draw(digit)) == digit


@pytest.mark.parametrize("text", ["-9", "8", "38", "-22", "4.5", "-18.4", "10", "-1"])
def test_whole_readings(text):
    assert dr.read_text(draw(text)) == text
    assert dr.read_value(draw(text)) == float(text)


def test_upright_displays_read_with_no_slant():
    assert dr.read_text(draw("47", slant=0.0), slant=0.0) == "47"


def test_nothing_lit_or_too_small_is_unknown():
    assert dr.read_value([[False] * 40 for _ in range(30)]) is None
    assert dr.read_value(draw("5", height=8, unit_mark=False)) is None


def test_a_blob_that_isnt_a_digit_is_unknown():
    mask = [[False] * 60 for _ in range(60)]
    for y in range(10, 50):
        for x in range(10, 40):
            mask[y][x] = True  # a solid red patch, like a red jacket in front of the display
    assert dr.read_value(mask) is None


def test_crop_box_is_in_fractions():
    assert dr.crop_box((3840, 2160), (0.5, 0.25, 0.75, 0.5)) == (1920, 540, 2880, 1080)


def test_the_real_displays_read():
    pytest.importorskip("PIL")
    for name, expected in (("freezer_display.jpg", -9.0), ("fridge_display.jpg", 8.0)):
        jpeg = (FIXTURES / name).read_bytes()
        assert dr.read_picture(jpeg, {"d": (0, 0, 1, 1)}) == {"d": expected}, name


def test_a_night_vision_picture_reads_by_brightness():
    w, h = 40, 30
    pixels = [(20, 20, 20)] * (w * h)
    for y in range(5, 25):
        for x in range(25, 28):
            pixels[y * w + x] = (230, 230, 230)
    mask = dr.lit_mask(pixels, w, h)
    assert mask[10][26] and not mask[10][5]


@pytest.mark.parametrize("brightness", [0.5, 0.7, 0.9, 1.15, 1.3, 1.5])
@pytest.mark.parametrize("shift", [(0, 0), (-12, 0), (12, 0), (0, -10), (0, 10)])
def test_the_real_displays_hold_up_to_light_and_small_camera_moves(brightness, shift):
    """Never a wrong number: each read is right (in practice all of these are) or unknown."""
    pytest.importorskip("PIL")
    import io

    from PIL import Image, ImageEnhance

    for name, expected in (("freezer_display.jpg", -9.0), ("fridge_display.jpg", 8.0)):
        im = ImageEnhance.Brightness(Image.open(FIXTURES / name).convert("RGB")).enhance(brightness)
        moved = Image.new("RGB", im.size)
        moved.paste(im, shift)
        buf = io.BytesIO()
        moved.save(buf, "JPEG", quality=80)
        value = dr.read_picture(buf.getvalue(), {"d": (0, 0, 1, 1)})["d"]
        assert value in (expected, None), (name, brightness, shift, value)  # never a wrong number
        if brightness <= 1.3:  # heavily over-exposed pictures may come out unknown, which is fine
            assert value == expected, (name, brightness, shift)
