"""Makes uploaded photos small and removes everything that is hidden in them, such as the location."""

import ctypes
from io import SEEK_END, BytesIO
from typing import BinaryIO

from PIL import Image, ImageOps

from refurblog.heic import MOST_PIXELS, NotAPhoto, PhotoTooLarge, is_heic, read_heic
from refurblog.login import hashing

# The long side of a saved photo. A smaller photo keeps its size.
LONGEST_SIDE = 1400
# A large photo is already made smaller while it is read, but not below this.
LEAST_SIDE = 1200

# A PNG has to be opened at full size, and so has a JPEG that is not saved in one go from top to bottom.
MOST_PNG_PIXELS = 5_000_000
MOST_PROGRESSIVE_PIXELS = 8_500_000
# Phones save the colors with less detail than the light. With all of it, each pixel needs twice the memory.
MOST_PROGRESSIVE_DETAILED_PIXELS = 4_000_000
# Photos for print have four colors, and then each pixel needs much more memory.
MOST_PROGRESSIVE_CMYK_PIXELS = 3_000_000
# So many pixels never need more than this. The rest of a larger file is hidden data, and Pillow would read it all.
MOST_PNG_BYTES = 40_000_000

PNG = b"\x89PNG\r\n\x1a\n"

# Markers in a JPEG: the size of a photo of the normal kind, the start of its pixels, and those that stand alone.
JPEG_SIMPLE = b"\xc0\xc1"
JPEG_SCAN = b"\xda"
JPEG_WITHOUT_LENGTH = bytes([0, 1, *range(0xD0, 0xDA)])

# Pillow has a limit of its own. The ones here are lower and take its place.
Image.MAX_IMAGE_PIXELS = None

# On Linux every thread keeps memory that is free again, up to many MB. With this, pieces from 1 MB on go back
# to the system at once. Other systems do not have these two functions.
SYSTEM = ctypes.CDLL(None)
M_MMAP_THRESHOLD = -3
if hasattr(SYSTEM, "mallopt"):
    SYSTEM.mallopt.argtypes, SYSTEM.mallopt.restype = [ctypes.c_int, ctypes.c_int], ctypes.c_int
    SYSTEM.mallopt(M_MMAP_THRESHOLD, 1 << 20)
if hasattr(SYSTEM, "malloc_trim"):
    SYSTEM.malloc_trim.argtypes, SYSTEM.malloc_trim.restype = [ctypes.c_size_t], ctypes.c_int


def clean_photo(file: BinaryIO) -> bytes:
    """Turn an uploaded photo into a small JPEG with nothing in it but the picture.

    Only one photo is cleaned at a time, and never while a password is hashed. Both need a lot of memory.
    """
    with hashing:
        try:
            return _to_jpeg(_read_photo(file))
        finally:
            if hasattr(SYSTEM, "malloc_trim"):
                SYSTEM.malloc_trim(0)  # This gives the smaller pieces back.


def _read_photo(file: BinaryIO) -> Image.Image:
    """The picture as it will be saved: small, the right way up and with nothing see-through."""
    try:
        file.seek(0)
        start = file.read(12)
        if start.startswith(PNG) and file.seek(0, SEEK_END) > MOST_PNG_BYTES:
            raise PhotoTooLarge
        photo = read_heic(file, LEAST_SIDE) if is_heic(start) else _open_photo(file)
        if photo.mode == "I;16":
            # Pillow would make everything white that is brighter than 255, but white is 65535 here.
            photo = photo.point(lambda value: value / 256)
        if photo.has_transparency_data:
            photo = photo.convert("RGBA")
            white = Image.new("RGB", photo.size, "white")
            white.paste(photo, mask=photo)
            white.info = photo.info  # It can say which way up the photo is.
            photo = white
        elif photo.mode != "RGB":
            photo = photo.convert("RGB")
        photo.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
        return ImageOps.exif_transpose(photo)
    except (NotAPhoto, MemoryError):
        raise
    except Exception as error:  # A broken file can lead to almost any error.
        raise NotAPhoto from error


def _open_photo(file: BinaryIO) -> Image.Image:
    """Read a JPEG or a PNG. A small file can claim to be enormous, so its size is checked before that."""
    photo = Image.open(file, formats=("JPEG", "PNG"))
    pixels, long_side = photo.width * photo.height, max(photo.size)
    if photo.format == "PNG":
        if pixels > MOST_PNG_PIXELS:
            raise PhotoTooLarge
    else:
        if pixels > _most_progressive_pixels(photo) and not _is_in_one_go(file):
            raise PhotoTooLarge
        # Pillow only does this if no side gets smaller than asked, so both are given.
        shrink = max((step for step in (2, 4, 8) if long_side // step >= LEAST_SIDE), default=1)
        photo.draft("RGB", (max(photo.width // shrink, 1), max(photo.height // shrink, 1)))
        if photo.width * photo.height > MOST_PIXELS:
            raise PhotoTooLarge
    photo.load()
    return photo


def _most_progressive_pixels(photo: Image.Image) -> int:
    """How large a JPEG can be if it is not saved in one go. It depends on how much is saved for each pixel."""
    if photo.mode == "CMYK":
        return MOST_PROGRESSIVE_CMYK_PIXELS
    # Every color has a width and a height, and the largest one has a value for each pixel.
    sizes = [(across, down) for _color, across, down, _table in photo.layer]
    full = max(across for across, _ in sizes) * max(down for _, down in sizes)
    is_detailed = sum(across * down for across, down in sizes) > 2 * full
    return MOST_PROGRESSIVE_DETAILED_PIXELS if is_detailed else MOST_PROGRESSIVE_PIXELS


def _is_in_one_go(file: BinaryIO) -> bool:
    """Say if a JPEG is saved from top to bottom with all its colors together. This is how phones do it.

    The others are rare. Almost all of them can only be read with the whole photo in memory, and not only
    those that are called progressive.
    """
    file.seek(2)
    colors = None
    while byte := file.read(1):
        if byte != b"\xff":
            continue  # There can be odd bytes between the parts. Each part begins with FF and its marker.
        while (marker := file.read(1)) == b"\xff":
            pass
        if marker in JPEG_WITHOUT_LENGTH:
            continue
        part = file.read(max(int.from_bytes(file.read(2)) - 2, 0))
        if marker in JPEG_SIMPLE:
            colors = part[5:6]
        elif marker == JPEG_SCAN:
            return part[:1] == colors
    return False


def _to_jpeg(photo: Image.Image) -> bytes:
    photo.info = {}  # Otherwise Pillow saves the comment again.
    file = BytesIO()
    photo.save(file, "JPEG", quality=82)
    return file.getvalue()
