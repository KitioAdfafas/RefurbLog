"""Draws the photos of the demo. They are plain drawings, so nobody takes them for photos of real devices."""

from functools import cache
from io import BytesIO

from PIL import Image, ImageDraw

# The colors of the app.
TABLE, LINES = "#CFE1EF", "#B9D0E2"
EDGE, DARK, GRAY, LIGHT, WHITE = "#A3C3DE", "#14212E", "#51606E", "#DCE4EA", "#FFFFFF"
SCREENS = ("#1F5C99", "#F2B233", "#123F6C")

WIDTH, HEIGHT = 1200, 900
# Everything is drawn larger and then made smaller, which makes the edges smooth.
FINER = 2


@cache
def drawn_photo(kind: str, number: int) -> bytes:
    """A JPEG of a laptop, phone or tablet. Each number shows another side, and from 4 on another device."""
    draw_side = SIDES[kind][(number - 1) % 3]
    screen = SCREENS[(number - 1) // 3 % len(SCREENS)]
    picture = Image.new("RGB", (WIDTH * FINER, HEIGHT * FINER), TABLE)
    pen = Pen(ImageDraw.Draw(picture))
    for x in range(0, WIDTH, 60):
        pen.box(x, 0, x + 2, HEIGHT, LINES)
    for y in range(0, HEIGHT, 60):
        pen.box(0, y, WIDTH, y + 2, LINES)
    draw_side(pen, screen)
    file = BytesIO()
    picture.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS).save(file, "JPEG", quality=82)
    return file.getvalue()


class Pen:
    """Draws on the larger picture with the numbers of the smaller one."""

    def __init__(self, draw: ImageDraw.ImageDraw):
        self._draw = draw

    def box(self, left: int, top: int, right: int, bottom: int, color: str, round_by: int = 0) -> None:
        # Pillow also fills the pixels at the right and bottom end.
        ends = [left * FINER, top * FINER, right * FINER - 1, bottom * FINER - 1]
        self._draw.rounded_rectangle(ends, round_by * FINER, fill=color)

    def circle(self, x: int, y: int, size: int, color: str) -> None:
        self.box(x - size, y - size, x + size, y + size, color, size)

    def line(self, points: list[tuple[int, int]], color: str, width: int) -> None:
        self._draw.line([(x * FINER, y * FINER) for x, y in points], color, width * FINER, joint="curve")


def _desktop(pen: Pen, left: int, top: int, right: int, bottom: int, screen: str) -> None:
    """A screen that is on, with a window in it."""
    pen.box(left, top, right, bottom, screen, 8)
    wide, high = right - left, bottom - top
    pen.box(left + wide // 8, top + high // 6, left + wide * 5 // 8, top + high * 2 // 3, WHITE, 10)
    pen.box(left + wide // 8, top + high // 6, left + wide * 5 // 8, top + high // 6 + 28, LIGHT, 10)
    pen.box(left + wide * 3 // 8, bottom - 44, left + wide * 5 // 8, bottom - 14, LIGHT, 10)


def _laptop_open(pen: Pen, screen: str) -> None:
    pen.box(240, 110, 960, 620, EDGE, 40)
    pen.box(262, 132, 938, 606, DARK, 26)
    _desktop(pen, 290, 160, 910, 560, screen)
    pen.box(140, 600, 1060, 740, EDGE, 40)
    pen.box(164, 622, 1036, 716, GRAY, 26)
    pen.box(510, 622, 690, 642, DARK, 8)


def _laptop_keyboard(pen: Pen, _screen: str) -> None:
    pen.box(110, 120, 1090, 790, EDGE, 48)
    pen.box(134, 144, 1066, 766, GRAY, 34)
    pen.box(190, 190, 1010, 500, DARK, 18)
    for row in range(5):
        for key in range(13):
            left, top = 204 + key * 61, 204 + row * 58
            if row < 4 or key not in range(4, 9):
                pen.box(left, top, left + 54, top + 50, GRAY, 8)
    pen.box(448, 436, 746, 486, GRAY, 8)
    pen.box(440, 550, 760, 730, EDGE, 16)


def _laptop_closed(pen: Pen, screen: str) -> None:
    pen.box(130, 150, 1070, 750, EDGE, 48)
    pen.box(152, 172, 1048, 728, GRAY, 34)
    pen.circle(600, 450, 54, EDGE)
    pen.circle(600, 450, 38, screen)
    pen.line([(800, 640), (880, 610), (930, 625)], LIGHT, 5)  # a scratch


def _phone_front(pen: Pen, screen: str) -> None:
    pen.box(390, 50, 810, 850, EDGE, 76)
    pen.box(412, 72, 788, 828, DARK, 58)
    pen.box(432, 92, 768, 808, screen, 40)
    pen.box(530, 110, 670, 136, DARK, 13)
    for row in range(4):
        for column in range(3):
            left, top = 472 + column * 92, 230 + row * 100
            pen.box(left, top, left + 72, top + 72, WHITE if (row + column) % 2 else LIGHT, 18)
    pen.box(530, 780, 670, 788, WHITE, 4)


def _phone_back(pen: Pen, screen: str) -> None:
    pen.box(390, 50, 810, 850, EDGE, 76)
    pen.box(412, 72, 788, 828, screen, 58)
    pen.box(446, 106, 610, 270, DARK, 36)
    for x, y in ((492, 152), (564, 224)):
        pen.circle(x, y, 30, GRAY)
        pen.circle(x, y, 16, EDGE)
    pen.circle(564, 152, 12, WHITE)


def _phone_cracked(pen: Pen, _screen: str) -> None:
    pen.box(390, 50, 810, 850, EDGE, 76)
    pen.box(412, 72, 788, 828, DARK, 58)
    pen.box(432, 92, 768, 808, GRAY, 40)
    for end in ((432, 210), (540, 92), (768, 190), (768, 420), (610, 560), (432, 470)):
        middle = (660 + end[0]) // 2 + 14, (290 + end[1]) // 2 - 12
        pen.line([(660, 290), middle, end], WHITE, 4)


def _tablet_front(pen: Pen, screen: str) -> None:
    pen.box(130, 130, 1070, 770, EDGE, 64)
    pen.box(154, 154, 1046, 746, DARK, 46)
    _desktop(pen, 196, 196, 1004, 704, screen)


def _tablet_back(pen: Pen, screen: str) -> None:
    pen.box(130, 130, 1070, 770, EDGE, 64)
    pen.box(154, 154, 1046, 746, GRAY, 46)
    pen.circle(224, 224, 32, DARK)
    pen.circle(224, 224, 16, EDGE)
    pen.circle(600, 450, 44, screen)


def _tablet_port(pen: Pen, _screen: str) -> None:
    pen.box(130, 390, 1070, 510, EDGE, 60)
    pen.box(154, 412, 1046, 488, GRAY, 38)
    pen.box(540, 430, 660, 470, DARK, 20)
    for x in (*range(270, 420, 36), *range(786, 940, 36)):
        pen.circle(x, 450, 9, DARK)


SIDES = {
    "laptop": (_laptop_open, _laptop_keyboard, _laptop_closed),
    "phone": (_phone_front, _phone_back, _phone_cracked),
    "tablet": (_tablet_front, _tablet_back, _tablet_port),
}
