import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryFile

import pillow_heif
import pytest
from PIL import Image, ImageChops
from photo_samples import SECRET, SIDEWAYS_HEIC, drawing, jpeg_in_scans, noise, phone_heic, phone_jpeg

from refurblog.heic import read_heic
from refurblog.login import hashing
from refurblog.photo_clean import NotAPhoto, PhotoTooLarge, clean_photo

OPPOSITE = {
    "top left": "bottom right", "top right": "bottom left", "bottom left": "top right", "bottom right": "top left"
}


def grid(width, height):
    """How a HEIC says that it is made of 2 x 2 tiles and has this size."""
    return struct.pack(">4B2H", 0, 0, 1, 1, width, height)


def size_of(width, height):
    """How a HEIC says the size of the whole photo, or of its tiles."""
    return struct.pack(">4sIII", b"ispe", 0, width, height)


# These are in SIDEWAYS_HEIC.
GRID, SIZE, TILE_SIZE = grid(700, 600), size_of(700, 600), size_of(512, 512)


def upload(content):
    """A file on the disk without a name, as an upload is."""
    file = TemporaryFile()
    file.write(content)
    file.seek(0)
    return file


def clean(content):
    """Clean this photo and open the answer."""
    with upload(content) as file:
        return Image.open(BytesIO(clean_photo(file)))


def save(image, kind, **options):
    file = BytesIO()
    image.save(file, kind, **options)
    return file.getvalue()


def corners(image):
    """The colors just inside the four corners."""
    right, bottom = image.width - 1, image.height - 1
    x, y = image.width // 20, image.height // 20
    return {
        "top left": image.getpixel((x, y)),
        "top right": image.getpixel((right - x, y)),
        "bottom left": image.getpixel((x, bottom - y)),
        "bottom right": image.getpixel((right - x, bottom - y)),
    }


def near(color, other):
    return all(abs(one - two) <= 12 for one, two in zip(color, other, strict=True))


def is_turned(image, red):
    """The red corner is here, the blue one is opposite, and the other two are neither."""
    names = {}
    for place, (r, g, b) in corners(image).items():
        names[place] = "red" if r > 200 and g < 60 > b else "blue" if b > 200 and r < 60 > g else "other"
    return names == dict.fromkeys(OPPOSITE, "other") | {red: "red", OPPOSITE[red]: "blue"}


def edges_are_bright(image):
    """Every pixel of the four edges has a color of the drawing. A gap would be black."""
    width, height = image.size
    edges = [(0, 0, width, 1), (0, height - 1, width, height), (0, 0, 1, height), (width - 1, 0, width, height)]
    return all(max(color) > 120 for edge in edges for color in image.crop(edge).get_flattened_data())


def biggest_difference(one, two):
    return max(high for _low, high in ImageChops.difference(one, two).getextrema())


def replace(content, old, new):
    assert content.count(old) == 1
    return content.replace(old, new)


def without_pixels(photo):
    """The same HEIC, but where the pixels should be there is nothing to decode."""
    start = photo.index(b"mdat") + 4
    return photo[:start] + bytes(len(photo) - start)


@pytest.mark.parametrize(("turn", "red"), [(1, "top left"), (3, "bottom right"), (6, "top right"), (8, "bottom left")])
def test_sideways_photo_is_turned(turn, red):
    photo = clean(phone_jpeg(800, 600, turn))
    assert photo.size == ((600, 800) if turn in (6, 8) else (800, 600))
    assert is_turned(photo, red)


@pytest.mark.parametrize(("turn", "red", "size"), [
    (0, "top left", (700, 600)), (1, "bottom left", (600, 700)), (2, "bottom right", (700, 600)), (3, "top right", (600, 700)),
])
def test_sideways_heic_is_turned(turn, red, size):
    content = replace(SIDEWAYS_HEIC, b"irot\x01", b"irot" + bytes([turn]))
    photo = clean(content)
    assert photo.size == size
    assert is_turned(photo, red) and edges_are_bright(photo)
    # In pieces it is the same picture as in one go, and it has no black edge at any smaller size.
    with upload(content) as file:
        assert biggest_difference(read_heic(file, 1200), pillow_heif.open_heif(BytesIO(content)).to_pillow()) == 0
        for least_side, shrink in [(300, 2), (150, 4), (80, 8)]:
            small = read_heic(file, least_side)
            assert small.size == (size[0] // shrink, size[1] // shrink)
            assert is_turned(small, red) and edges_are_bright(small)


@pytest.mark.parametrize(("turn", "mirror", "red", "size"), [
    (0, None, "top left", (500, 400)), (1, None, "bottom left", (400, 500)),
    (0, 1, "top right", (500, 400)), (1, 0, "top left", (400, 500)),
])
def test_cropped_part_of_a_heic_is_gone(turn, mirror, red, size):
    # The last tiles are half empty, and everything around the crop is yellow.
    photo = Image.new("RGB", (800, 600), "yellow")
    photo.paste(drawing(500, 400), (200, 100))
    content = phone_heic(photo, crops=[(200, 100, 500, 400)], turn=turn, mirror=mirror)
    answer = clean(content)
    assert answer.size == size
    assert is_turned(answer, red) and edges_are_bright(answer)
    with upload(content) as file:
        assert biggest_difference(read_heic(file, 1200), pillow_heif.open_heif(BytesIO(content)).to_pillow()) == 0
        for least_side, shrink in [(200, 2), (120, 4), (60, 8)]:
            small = read_heic(file, least_side)
            assert max(small.size) == 500 // shrink
            assert is_turned(small, red) and edges_are_bright(small)
            assert not any(green > 150 and blue < 100 for _red, green, blue in small.get_flattened_data())


@pytest.mark.parametrize("crops", [
    [(-50, 0, 500, 400)], [(400, 0, 500, 400)], [(0, 0, 900, 600)], [(900, 700, 100, 100)], [(0, 0, 0, 400)],
    [(0, 0, 700, 500), (0, 0, 700, 500)],
], ids=["starts outside", "ends outside", "larger than the photo", "all of it outside", "nothing left", "two crops"])
def test_heic_with_a_wrong_crop(crops):
    with upload(phone_heic(drawing(800, 600), crops=crops)) as file, pytest.raises(NotAPhoto):
        clean_photo(file)


def test_nothing_hidden_is_left():
    content = phone_jpeg(800, 600)
    assert content.count(SECRET) == 5
    with upload(content) as file:
        answer = clean_photo(file)
    assert answer.count(SECRET) == 0
    photo = Image.open(BytesIO(answer))
    assert dict(photo.getexif()) == {}
    assert set(photo.info) == {"jfif", "jfif_version", "jfif_unit", "jfif_density"}


def test_large_photo_gets_small():
    photo = clean(phone_jpeg(4032, 3024))
    assert (photo.format, photo.size) == ("JPEG", (1400, 1050))
    assert is_turned(photo, "top left")
    assert photo.quantization == Image.open(BytesIO(save(drawing(8, 8), "JPEG", quality=82))).quantization
    assert clean(phone_jpeg(800, 600)).size == (800, 600)


def test_very_long_photo_keeps_its_shape():
    assert clean(phone_jpeg(6000, 100)).size == (1400, 23)
    assert clean(phone_jpeg(6000, 1)).size == (1400, 1)


def test_see_through_png_gets_a_white_background():
    # Black that cannot be seen is around a gray square, in every way a PNG can save that.
    alpha = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
    alpha.paste((120, 120, 120, 255), (20, 20, 60, 60))
    one_color = Image.new("RGB", (80, 80), (0, 0, 0))
    one_color.paste((120, 120, 120), (20, 20, 60, 60))
    palette = one_color.quantize(2)
    black = palette.getpixel((0, 0))
    for content in (
        save(alpha, "PNG"),
        save(alpha.convert("LA"), "PNG"),
        save(one_color, "PNG", transparency=(0, 0, 0)),
        save(palette, "PNG", transparency=black),
    ):
        photo = clean(content)
        assert near(photo.getpixel((4, 4)), (255, 255, 255))
        assert near(photo.getpixel((40, 40)), (120, 120, 120))


@pytest.mark.parametrize("mode", ["gray", "CMYK", "16-bit PNG"])
def test_other_kinds_of_photos(mode):
    original = drawing(800, 600)
    if mode == "CMYK":
        content = save(original.convert("CMYK"), "JPEG", quality=95)
    else:
        original = original.convert("L")
        # 16 bits have 257 times as many steps.
        deep = original.convert("I").point(lambda value: value * 257).convert("I;16")
        content = save(original, "JPEG", quality=95) if mode == "gray" else save(deep, "PNG")
    photo = clean(content)
    assert (photo.mode, photo.size) == ("RGB", (800, 600))
    assert all(near(color, corners(original.convert("RGB"))[place]) for place, color in corners(photo).items())


def test_two_photos_in_one_file():
    second = Image.new("RGB", (800, 600), "yellow")
    content = phone_jpeg(800, 600, 6, format="MPO", save_all=True, append_images=[second])
    assert Image.open(BytesIO(content)).n_frames == 2
    photo = clean(content)
    assert (photo.format, photo.size) == ("JPEG", (600, 800))
    assert is_turned(photo, "top right")


@pytest.mark.parametrize("wrong", ["empty", "text", "html", "gif", "webp", "cut off jpeg", "cut off heic", "heic start, then text"])
def test_only_real_photos(wrong):
    jpeg = phone_jpeg(800, 600)
    content = {
        "empty": b"",
        "text": b"This is not a photo. " * 100,
        "html": b"<!doctype html><html><body><script>alert(1)</script></body></html>",
        "gif": save(drawing(80, 60), "GIF"),
        "webp": save(drawing(80, 60), "WEBP"),
        "cut off jpeg": jpeg[: len(jpeg) * 3 // 4],
        "cut off heic": SIDEWAYS_HEIC[:-60],
        "heic start, then text": SIDEWAYS_HEIC[:28] + b"This is not a photo. " * 100,
    }[wrong]
    with upload(content) as file, pytest.raises(NotAPhoto) as problem:
        clean_photo(file)
    assert problem.type is NotAPhoto


def test_photo_that_needs_too_much_memory():
    # None of these can be decoded, so the answer comes from the size alone.
    png = save(drawing(2240, 2240), "PNG", compress_level=1)
    progressive = phone_jpeg(3400, 2520, progressive=True)
    jpeg = save(drawing(800, 600), "JPEG")
    jpeg = replace(jpeg, struct.pack(">BHH", 8, 600, 800), struct.pack(">BHH", 8, 60000, 60000))
    large = replace(without_pixels(SIDEWAYS_HEIC), GRID, grid(60000, 60000))
    large = replace(large, SIZE, size_of(60000, 60000))
    large_tiles = replace(without_pixels(SIDEWAYS_HEIC), TILE_SIZE, size_of(1600, 1600))
    for content in (png[: len(png) // 2], progressive[: len(progressive) // 2], jpeg, large, large_tiles):
        with upload(content) as file, pytest.raises(PhotoTooLarge):
            clean_photo(file)


def test_progressive_photo_with_four_colors():
    # It needs more memory than one with three colors, so it cannot have as many pixels.
    large = save(drawing(2001, 1500).convert("CMYK"), "JPEG", progressive=True)
    for content in (large, large[: len(large) // 2]):
        with upload(content) as file, pytest.raises(PhotoTooLarge):
            clean_photo(file)
    original = drawing(2000, 1500).convert("CMYK")
    photo = clean(save(original, "JPEG", quality=95, progressive=True))
    assert photo.size == (1400, 1050)
    assert all(near(color, corners(original.convert("RGB"))[place]) for place, color in corners(photo).items())


def test_lower_limit_is_only_for_progressive_photos_with_four_colors():
    assert clean(phone_jpeg(2915, 2915, progressive=True)).size == (1400, 1400)
    assert clean(save(drawing(2399, 2399).convert("CMYK"), "JPEG")).size == (1400, 1400)


def test_progressive_photo_with_full_color_detail():
    # Phones save the colors with less detail. Photo editors can keep all of it, which needs twice the memory.
    large = save(drawing(2001, 2000), "JPEG", progressive=True, subsampling="4:4:4")
    for content in (large, large[: len(large) // 2]):
        with upload(content) as file, pytest.raises(PhotoTooLarge):
            clean_photo(file)
    assert clean(save(drawing(2000, 2000), "JPEG", progressive=True, subsampling="4:4:4")).size == (1400, 1400)


def test_lower_limit_is_only_for_progressive_photos_with_full_color_detail():
    assert clean(save(drawing(2915, 2915), "JPEG", progressive=True, subsampling="4:2:2")).size == (1400, 1400)
    assert clean(save(drawing(2915, 2915).convert("L"), "JPEG", progressive=True)).size == (1400, 1400)
    assert clean(save(drawing(4000, 3000), "JPEG", subsampling="4:4:4")).size == (1400, 1050)


def as_mpo(jpeg):
    """The same JPEG, but it says that a second photo comes after it."""
    mpo = save(drawing(8, 8), "MPO", save_all=True, append_images=[drawing(8, 8)])
    start = mpo.index(b"MPF\0") - 4
    mpo = jpeg[:2] + mpo[start : start + 2 + int.from_bytes(mpo[start + 2 : start + 4])] + jpeg[2:]
    assert Image.open(BytesIO(mpo)).format == "MPO"
    return mpo


def test_jpeg_with_one_color_after_the_other():
    # It is not marked as progressive, but needs as much memory. C9 is another rare kind that is not marked either.
    large = jpeg_in_scans(3000, 3000)
    rare = replace(phone_jpeg(4032, 3024), b"\xff\xc0\0\x11\x08", b"\xff\xc9\0\x11\x08")
    for content in (large, as_mpo(large), rare):
        assert not Image.open(BytesIO(content)).info.get("progressive")
        with upload(content) as file, pytest.raises(PhotoTooLarge):
            clean_photo(file)
    # All its colors have full detail too, so it has the same limit as a progressive one with that.
    with upload(jpeg_in_scans(2001, 2000)) as file, pytest.raises(PhotoTooLarge):
        clean_photo(file)
    assert clean(jpeg_in_scans(2000, 2000)).size == (1400, 1400)


def test_large_jpeg_with_odd_bytes_between_its_parts():
    photo = phone_jpeg(4032, 3024)
    second = 4 + int.from_bytes(photo[4:6])
    for odd in (b"\xff\xff", b"\xff\0", b"odd"):
        assert clean(photo[:second] + odd + photo[second:]).size == (1400, 1050)


def test_png_with_an_enormous_hidden_part():
    # Pillow would say that this is not a photo, so it did not get to see it.
    with upload(save(drawing(80, 60), "PNG")[:20]) as file:
        file.truncate(40_000_001)
        with pytest.raises(PhotoTooLarge):
            clean_photo(file)
    # A JPEG can be that large.
    with upload(phone_jpeg(800, 600)) as file:
        file.truncate(40_000_001)
        assert clean_photo(file)


@pytest.mark.parametrize("changes", [
    {GRID: grid(700, 0)},
    {GRID: grid(0, 600)},
    {TILE_SIZE: size_of(0, 512)},
    {TILE_SIZE: size_of(640, 512)},
    {TILE_SIZE: size_of(256, 512)},
    # The picture is larger than its tiles, or so small that a whole column of them is outside.
    {GRID: grid(1100, 600), SIZE: size_of(1100, 600)},
    {GRID: grid(300, 600), SIZE: size_of(300, 600)},
], ids=["no height", "no width", "tile without width", "wide tile", "narrow tile", "large picture", "small picture"])
def test_heic_with_wrong_sizes(changes):
    content = SIDEWAYS_HEIC
    for old, new in changes.items():
        content = replace(content, old, new)
    with upload(content) as file, pytest.raises(ValueError):
        read_heic(file, 1200)


def test_heic_that_is_too_narrow():
    # Made 8 times smaller, nothing is left of it.
    with upload(phone_heic(drawing(800, 5))) as file, pytest.raises(ValueError):
        read_heic(file, 100)


def test_heic_with_broken_tiles():
    with upload(without_pixels(SIDEWAYS_HEIC)) as file, pytest.raises(ValueError):
        read_heic(file, 1200)


def test_small_heic_with_an_enormous_picture_inside():
    # The file says 500 x 500, and only the picture that it leads to is larger than any tile may be.
    content = phone_heic(drawing(500, 500), side=2560)
    content = replace(content, b"grid", b"iden")
    with upload(content) as file, pytest.raises(NotAPhoto) as problem:
        clean_photo(file)
    assert "Security limit exceeded" in str(problem.value.__cause__)


def test_photo_waits_while_a_password_is_hashed():
    with ThreadPoolExecutor(1) as pool:
        with hashing:
            photo = pool.submit(clean, phone_jpeg(800, 600))
            with pytest.raises(TimeoutError):
                photo.result(timeout=0.5)
        assert photo.result(timeout=10).size == (800, 600)


def fresh_python(code, *words):
    """Run this code in a Python of its own and return the lines it prints."""
    command = [sys.executable, "-c", code, *words]
    return subprocess.check_output(command, cwd=Path(__file__).parent.parent, text=True).splitlines()


# For each photo: how much memory was needed at most until then, and how much is still in use after it.
# Both are in MB and without what was there before the first photo.
# ru_maxrss cannot say this, because it begins with the peak of the program that started this Python.
MEASURE = """
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from refurblog.photo_clean import clean_photo

def memory(name):
    status = Path("/proc/self/status").read_text()
    return int(status.split(name + ":")[1].split()[0]) / 1024

def clean(photo):
    with open(photo, "rb") as file:
        clean_photo(file)

threads = [ThreadPoolExecutor(1) for _ in range(int(sys.argv[1]))]
before = memory("VmRSS")
for at, photo in enumerate(sys.argv[2:]):
    if threads:
        threads[at % len(threads)].submit(clean, photo).result()
    else:
        clean(photo)
    print(memory("VmHWM") - before, memory("VmRSS") - before)
"""


def measure(*photos, threads=0):
    """Clean these photos one after the other, each in the next of these threads."""
    return [tuple(map(float, line.split())) for line in fresh_python(MEASURE, str(threads), *photos)]


measures_memory = pytest.mark.skipif(
    not Path("/proc/self/status").exists(), reason="Only Linux says in /proc how much memory a program needs."
)


LARGE = {
    "jpeg 48 MP": lambda: phone_jpeg(8064, 6048),
    "jpeg 2390 wide": lambda: phone_jpeg(2390, 2390),
    "progressive 8 MP": lambda: phone_jpeg(3264, 2448, progressive=True),
    "progressive CMYK 3 MP": lambda: save(
        Image.merge("CMYK", [noise(2000, 1500).getchannel("R")] * 4), "JPEG", progressive=True
    ),
    "progressive 4:4:4 4 MP": lambda: save(noise(2000, 2000), "JPEG", progressive=True, subsampling="4:4:4"),
    "png 5 MP": lambda: save(drawing(2236, 2236).convert("RGBA"), "PNG", compress_level=1),
    "heic 24 MP": lambda: phone_heic(noise(5712, 4284)),
}


@measures_memory
@pytest.mark.parametrize("photo", LARGE)
def test_memory_of_a_large_photo(photo, tmp_path):
    file = tmp_path / "photo"
    file.write_bytes(LARGE[photo]())
    [(peak, _left)] = measure(file)
    assert peak < 50


@measures_memory
def test_ten_photos_do_not_add_up(tmp_path):
    for name, content in {"heic": phone_heic(noise(4096, 3072)), "jpeg": phone_jpeg(4032, 3024)}.items():
        (tmp_path / name).write_bytes(content)
    memory = measure(*[tmp_path / "heic", tmp_path / "jpeg"] * 5)
    assert len(memory) == 10
    for second, tenth in zip(memory[1], memory[9], strict=True):
        assert tenth - second < 15


@measures_memory
def test_photos_in_several_threads_do_not_add_up(tmp_path):
    # The server cleans them in 4 threads, and each of these gets each kind of photo once.
    photos = {
        "heic": phone_heic(noise(4096, 3072)), "png": LARGE["png 5 MP"](), "progressive": LARGE["progressive 8 MP"]()
    }
    for name, content in photos.items():
        (tmp_path / name).write_bytes(content)
    memory = measure(*[tmp_path / name for name in photos] * 4, threads=4)
    assert len(memory) == 12
    for second, last in zip(memory[1], memory[11], strict=True):
        assert last - second < 15


START = """
import sys
from pathlib import Path
from refurblog import create_app
from refurblog.photo_clean import NotAPhoto, clean_photo

data, *photos = sys.argv[1:]
print(create_app(Path(data)).test_client().get("/start").status_code)
for photo in photos:
    with open(photo, "rb") as file:
        try:
            print(clean_photo(file)[:3].hex())
        except NotAPhoto:
            print("not a photo")
"""


def test_app_starts_without_the_heic_library(monkeypatch, tmp_path):
    # Python finds this one first.
    (tmp_path / "_pillow_heif.py").write_text("raise ImportError('There is no build for this computer.')")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "heic").write_bytes(SIDEWAYS_HEIC)
    (tmp_path / "jpeg").write_bytes(phone_jpeg(800, 600))
    answers = fresh_python(START, tmp_path / "data", tmp_path / "heic", tmp_path / "jpeg")
    assert answers == ["200", "not a photo", "ffd8ff"]
