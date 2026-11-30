"""Reads the red seven-segment temperature displays on the vaccine fridge and freezer from a camera picture.

The camera doesn't move, so each display sits in a fixed box of the picture (given as fractions of the width and
height, so the camera's resolution doesn't matter). In that box the lit segments are the strongly red pixels (or,
when the camera has switched to black-and-white night vision, the brightest ones). Lit columns are grouped into
glyphs; tall glyphs are digits, a short wide one in the middle is a minus sign, a small one at the bottom is a
decimal point and small ones at the top (the °F / °C mark) are ignored. Each digit is read by looking at where its
seven segments should be, allowing for the slant of the display. Anything that doesn't read cleanly gives None, so
a person standing in front of the fridge or a reflection never turns into a wrong temperature.
"""
from __future__ import annotations

# Which segments are lit for each digit: a top, b upper right, c lower right, d bottom, e lower left, f upper
# left, g middle.
DIGITS = {
    "abcdef": "0", "bc": "1", "abdeg": "2", "abcdg": "3", "bcfg": "4", "acdfg": "5", "acdefg": "6",
    "abc": "7", "abcdefg": "8", "abcdfg": "9", "abcf": "7",  # some displays light the upper left for 7
}
# Where each segment's middle is, as (across, down) fractions of an upright digit.
SEGMENTS = {"a": (0.5, 0.06), "b": (0.88, 0.28), "c": (0.88, 0.72), "d": (0.5, 0.94), "e": (0.12, 0.72),
            "f": (0.12, 0.28), "g": (0.5, 0.5)}
LIT_SHARE = 0.35       # a segment counts as lit when this share of the pixels around its middle are lit,
UNLIT_SHARE = 0.15     # as dark at or below this share; anything between makes the digit unknown
MIN_DIGIT_PX = 12      # digits shorter than this are too small to read


MIN_PEAK_RED = 25      # a box whose reddest pixels are less red than this shows nothing lit
RED_SHARE = 0.4        # lit: at least this share of the box's peak redness (red minus green/blue)...
BRIGHT_SHARE = 0.7     # ...and at least this share of its peak red level (leaves out the JPEG halo)


def lit_mask(pixels: list[tuple[int, int, int]], width: int, height: int) -> list[list[bool]]:
    """Which pixels belong to lit segments. "Red enough" is judged against the reddest pixels in the box, so a
    dimmer or brighter picture works the same; LED centres so bright they look white are added when they touch
    red. In a black-and-white (night vision) picture the brightest pixels count, which is less certain, so
    those reads mostly come out unknown."""
    colourful = sum(1 for r, g, b in pixels if max(r, g, b) - min(r, g, b) > 40)
    if colourful > len(pixels) * 0.005:
        reds = [r - max(g, b) for r, g, b in pixels]
        peak = sorted(reds)[int(len(reds) * 0.995)]
        if peak < MIN_PEAK_RED:
            return [[False] * width for _ in range(height)]
        peak_r = sorted(r for r, _, _ in pixels)[int(len(pixels) * 0.995)]
        cut, cut_r = max(18, peak * RED_SHARE), max(60, peak_r * BRIGHT_SHARE)
        lit = [red >= cut and px[0] >= cut_r for red, px in zip(reds, pixels)]
        bright = [r >= 235 and r >= g and r >= b for r, g, b in pixels]
        for _ in range(3):  # grow into over-bright LED centres
            grown = lit[:]
            for i, b in enumerate(bright):
                if b and not lit[i]:
                    x, y = i % width, i // width
                    if any(lit[j] for j in (i - 1 if x else i, i + 1 if x < width - 1 else i,
                                            i - width if y else i, i + width if y < height - 1 else i)):
                        grown[i] = True
            lit = grown
    else:  # night vision: no colour, so take pixels well above the box's typical brightness
        lum = sorted((r * 3 + g * 6 + b) // 10 for r, g, b in pixels)
        cut = max(140, lum[int(len(lum) * 0.9)])
        lit = [(r * 3 + g * 6 + b) // 10 >= cut for r, g, b in pixels]
    return [lit[y * width:(y + 1) * width] for y in range(height)]


def _clean(mask: list[list[bool]]) -> list[list[bool]]:
    """Drops lone lit pixels (JPEG noise): a pixel stays lit only if at least two of its neighbours are."""
    h, w = len(mask), len(mask[0]) if mask else 0
    out = [[False] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            if mask[y][x]:
                n = sum(mask[yy][xx] for yy in range(max(0, y - 1), min(h, y + 2))
                        for xx in range(max(0, x - 1), min(w, x + 2))) - 1
                out[y][x] = n >= 2
    return out


def _components(mask: list[list[bool]]) -> list[list[tuple[int, int]]]:
    """The groups of touching lit pixels (8-way)."""
    h, w = len(mask), len(mask[0]) if mask else 0
    seen = [[False] * w for _ in range(h)]
    out = []
    for y in range(h):
        for x in range(w):
            if mask[y][x] and not seen[y][x]:
                seen[y][x] = True
                stack, part = [(x, y)], []
                while stack:
                    cx, cy = stack.pop()
                    part.append((cx, cy))
                    for ny in range(max(0, cy - 1), min(h, cy + 2)):
                        for nx in range(max(0, cx - 1), min(w, cx + 2)):
                            if mask[ny][nx] and not seen[ny][nx]:
                                seen[ny][nx] = True
                                stack.append((nx, ny))
                out.append(part)
    return out


def drop_unit_mark(mask: list[list[bool]]) -> list[list[bool]]:
    """Removes the small °F / °C mark at the top right, which can touch the last digit's columns."""
    parts = _components(mask)
    if not parts:
        return mask
    boxes = [(min(p[0] for p in c), min(p[1] for p in c), max(p[0] for p in c) + 1, max(p[1] for p in c) + 1)
             for c in parts]
    tallest = max(b[3] - b[1] for b in boxes)
    digits = [b for b in boxes if b[3] - b[1] >= tallest * 0.75]
    top = min(b[1] for b in digits)
    last = max(digits, key=lambda b: b[2])
    out = [row[:] for row in mask]
    for c, b in zip(parts, boxes):
        small = b[3] - b[1] < tallest * 0.45
        if small and b[3] <= top + tallest * 0.5 and b[0] >= last[0] + (last[2] - last[0]) * 0.6:
            for x, y in c:
                out[y][x] = False
    return out


def glyphs(mask: list[list[bool]]) -> list[tuple[int, int, int, int]]:
    """(left, top, right, bottom) of each group of lit columns, left to right (right and bottom exclusive)."""
    h, w = len(mask), len(mask[0]) if mask else 0
    cols = [sum(mask[y][x] for y in range(h)) for x in range(w)]
    out, start = [], None
    for x in range(w + 1):
        on = x < w and cols[x] > 0
        if on and start is None:
            start = x
        elif not on and start is not None:
            rows = [y for y in range(h) if any(mask[y][start:x])]
            out.append((start, rows[0], x, rows[-1] + 1))
            start = None
    return _join(out, mask)


def _join(boxes: list[tuple[int, int, int, int]], mask) -> list[tuple[int, int, int, int]]:
    """A slanted digit's parts can look like separate column groups when one gap is a pixel wide; glyphs closer
    than a tenth of the tallest one's height are joined."""
    if not boxes:
        return boxes
    tallest = max(b[3] - b[1] for b in boxes)
    out = [boxes[0]]
    for b in boxes[1:]:
        p = out[-1]
        if b[0] - p[2] <= max(1, tallest // 10) and (b[3] - b[1] > tallest * 0.4 and p[3] - p[1] > tallest * 0.4):
            out[-1] = (p[0], min(p[1], b[1]), b[2], max(p[3], b[3]))
        else:
            out.append(b)
    return out


def _share(mask, x: float, y: float, r: int) -> float:
    h, w = len(mask), len(mask[0])
    xs = range(max(0, int(x) - r), min(w, int(x) + r + 1))
    ys = range(max(0, int(y) - r), min(h, int(y) + r + 1))
    cells = [mask[yy][xx] for yy in ys for xx in xs]
    return sum(cells) / len(cells) if cells else 0.0


HOLES = ((0.5, 0.28), (0.5, 0.72))  # the dark middles of the top and bottom halves of every digit
DEFAULT_WIDTH = 0.5  # an upright digit's width as a share of its height, when no digit on show is full width


def read_digit(mask, box: tuple[int, int, int, int], height: int, slant: float, width_share: float) -> str | None:
    """One digit, placed by its right edge: every digit but 1 has segment a or b at its top right, while the
    left edge is missing on 1, 4 and 7. width_share is the upright digit width / height on this display."""
    left, top, right, bottom = box
    if (right - left) - height * slant < height * 0.25:  # only the right-hand segments: a "1"
        return "1"
    upright = width_share * height
    base = right - upright - height * slant  # where the digit's bottom left corner would be
    r = max(1, int(height * 0.06))

    def at(u, v):
        return _share(mask, base + u * upright + (1 - v) * height * slant, top + v * height, r)

    if any(at(u, v) > 0.2 for u, v in HOLES):  # a filled-in shape (a red sleeve, a reflection) is no digit
        return None
    shares = {seg: at(u, v) for seg, (u, v) in SEGMENTS.items()}
    if any(UNLIT_SHARE < x < LIT_SHARE for x in shares.values()):
        return None  # a segment half lit: rather unknown than a guess between, say, 9 and 3
    return DIGITS.get("".join(seg for seg, x in shares.items() if x >= LIT_SHARE))


def read_text(mask: list[list[bool]], slant: float = 0.18) -> str | None:
    """The number on the display as text ("-9", "8", "3.5"), or None if it doesn't read cleanly."""
    mask = _clean(mask)
    if not any(any(row) for row in mask):
        return None
    mask = drop_unit_mark(mask)
    boxes = glyphs(mask)
    if not boxes:
        return None
    height = max(b[3] - b[1] for b in boxes)
    if height < MIN_DIGIT_PX:
        return None
    tall = [b for b in boxes if b[3] - b[1] >= height * 0.75]
    shares = [((b[2] - b[0]) - (b[3] - b[1]) * slant) / (b[3] - b[1]) for b in tall]
    full = [x for x in shares if x >= 0.4]  # digits with both sides lit show the display's digit width
    width_share = max(full) if full else DEFAULT_WIDTH
    top, bottom = min(b[1] for b in tall), max(b[3] for b in tall)
    last_digit = max(b[2] for b in tall)
    text = ""
    for b in boxes:
        bh, bw = b[3] - b[1], b[2] - b[0]
        middle = (b[1] + b[3]) / 2
        if bh >= height * 0.75:
            digit = read_digit(mask, b, bh, slant, width_share)
            if digit is None:
                return None
            text += digit
        elif (not text and bh <= height * 0.35 and bw >= bh * 1.1
              and top + height * 0.3 <= middle <= top + height * 0.7):
            text += "-"  # a minus sign: before the digits, short and wide, level with their middle
        elif text and bh <= height * 0.3 and bw <= height * 0.3 and b[3] >= bottom - height * 0.2:
            text += "."  # a decimal point sits on the baseline after a digit
        elif b[0] >= last_digit - height * 0.1 and b[3] <= top + height * 0.6:
            continue  # what's left of the °F / °C mark, at the top right after the digits
        else:
            return None  # something unexplained among the digits (glare, a hand): don't guess
    if not any(c.isdigit() for c in text) or text.endswith(".") or text.count(".") > 1:
        return None
    return text


def read_value(mask: list[list[bool]], slant: float = 0.18) -> float | None:
    text = read_text(mask, slant)
    try:
        return float(text) if text is not None else None
    except ValueError:
        return None


def crop_box(size: tuple[int, int], box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """Pixel box (left, top, right, bottom) for a box given as fractions of the picture's width and height."""
    w, h = size
    return (int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h))


def read_picture(jpeg: bytes, boxes: dict[str, tuple[float, float, float, float]], slant: float = 0.18
                 ) -> dict[str, float | None]:
    """{name: value or None} for each display box in a camera picture (needs Pillow)."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(jpeg)) as im:
        im = im.convert("RGB")
        out = {}
        for name, box in boxes.items():
            part = im.crop(crop_box(im.size, box))
            raw = part.tobytes()
            mask = lit_mask(list(zip(raw[0::3], raw[1::3], raw[2::3])), part.width, part.height)
            out[name] = read_value(mask, slant)
    return out
