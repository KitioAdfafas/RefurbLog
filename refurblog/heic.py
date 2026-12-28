"""Reads HEIC photos, the kind that iPhones take.

Such a photo is saved in many small tiles. Pillow would open all of them at full size, and a large photo
then needs more memory than the whole app may have. Here every tile is made smaller before the next one is read.
"""

import ctypes
import mmap
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import POINTER, c_char, c_char_p, c_int, c_size_t, c_uint8, c_uint32, c_void_p
from functools import cache
from typing import BinaryIO

from PIL import Image


class NotAPhoto(ValueError):
    """This file is not a photo that RefurbLog can read."""


class PhotoTooLarge(NotAPhoto):
    """This is a photo, but opening it needs too much memory."""


# What a photo may still have after it was made smaller while reading it, in pixels.
MOST_PIXELS = 6_000_000
# A larger tile comes from a camera that does not use small ones.
MOST_TILE_PIXELS = 2_500_000

# How a HEIC file starts, after the length of its first part.
KINDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"hevm", b"hevs", b"mif1", b"msf1"}

# Numbers from the header files of libheif.
RGB = 1
INTERLEAVED_RGB = 10
INTERLEAVED = 10
HORIZONTAL = 1
TURN, MIRROR, CROP = (int.from_bytes(name) for name in (b"irot", b"imir", b"clap"))


class Problem(ctypes.Structure):
    """What libheif calls heif_error."""

    _fields_ = [("code", c_int), ("subcode", c_int), ("message", c_char_p)]


class Tiling(ctypes.Structure):
    """What libheif calls heif_image_tiling."""

    _fields_ = [
        ("version", c_int),
        ("num_columns", c_uint32),
        ("num_rows", c_uint32),
        ("tile_width", c_uint32),
        ("tile_height", c_uint32),
        ("image_width", c_uint32),
        ("image_height", c_uint32),
        ("top_offset", c_uint32),
        ("left_offset", c_uint32),
        ("number_of_extra_dimensions", c_uint8),
        ("extra_dimension_size", c_uint32 * 8),
        ("spare", c_uint32 * 32),  # A newer libheif may write more than this one.
    ]


# The answer of each function, and what it takes.
FUNCTIONS = {
    "heif_context_alloc": (c_void_p, []),
    "heif_context_free": (None, [c_void_p]),
    "heif_context_set_max_decoding_threads": (None, [c_void_p, c_int]),
    "heif_context_set_maximum_image_size_limit": (None, [c_void_p, c_int]),
    "heif_context_read_from_memory_without_copy": (Problem, [c_void_p, c_void_p, c_size_t, c_void_p]),
    "heif_context_get_primary_image_handle": (Problem, [c_void_p, POINTER(c_void_p)]),
    "heif_image_handle_release": (None, [c_void_p]),
    "heif_image_handle_get_width": (c_int, [c_void_p]),
    "heif_image_handle_get_height": (c_int, [c_void_p]),
    "heif_image_handle_get_image_tiling": (Problem, [c_void_p, c_int, POINTER(Tiling)]),
    "heif_image_handle_decode_image_tile": (
        Problem, [c_void_p, POINTER(c_void_p), c_int, c_int, c_void_p, c_uint32, c_uint32]
    ),
    "heif_image_get_width": (c_int, [c_void_p, c_int]),
    "heif_image_get_height": (c_int, [c_void_p, c_int]),
    "heif_image_get_plane_readonly": (c_void_p, [c_void_p, c_int, POINTER(c_int)]),
    "heif_image_release": (None, [c_void_p]),
    # The changes that a photo gets after it is read: turns, mirrors and crops.
    "heif_image_handle_get_item_id": (c_uint32, [c_void_p]),
    "heif_item_get_transformation_properties": (c_int, [c_void_p, c_uint32, POINTER(c_uint32), c_int]),
    "heif_item_get_property_type": (c_uint32, [c_void_p, c_uint32, c_uint32]),
    "heif_item_get_property_transform_rotation_ccw": (c_int, [c_void_p, c_uint32, c_uint32]),
    "heif_item_get_property_transform_mirror": (c_int, [c_void_p, c_uint32, c_uint32]),
    "heif_item_get_property_transform_crop_borders": (
        None, [c_void_p, c_uint32, c_uint32, c_int, c_int, *[POINTER(c_int)] * 4]
    ),
}


def is_heic(start: bytes) -> bool:
    """Say if a file that starts with these 12 bytes is a HEIC."""
    return start[4:8] == b"ftyp" and start[8:12] in KINDS


@cache
def _load_library() -> ctypes.CDLL:
    """Load libheif when the first HEIC comes. RefurbLog starts without it, and then reads the other photos."""
    import _pillow_heif

    library = ctypes.CDLL(_pillow_heif.__file__)
    for name, (answer, takes) in FUNCTIONS.items():
        function = getattr(library, name)
        function.restype, function.argtypes = answer, takes
        if answer is Problem:
            function.errcheck = _raise_problem
    return library


def _raise_problem(problem: Problem, _function, _arguments) -> None:
    if problem.code:
        raise ValueError((problem.message or b"").decode(errors="replace"))


def read_heic(file: BinaryIO, least_side: int) -> Image.Image:
    """Read a HEIC, turned the right way up.

    It is made 1, 2, 4 or 8 times smaller, but its long side does not get below `least_side`.
    """
    library = _load_library()
    with _open_heic(library, file) as (context, handle):
        tiling = Tiling()
        library.heif_image_handle_get_image_tiling(handle, 1, tiling)
        left, top, right, bottom = _cut_off(library, context, handle)
        real_size = library.heif_image_handle_get_width(handle), library.heif_image_handle_get_height(handle)
    tile_w, tile_h = tiling.tile_width, tiling.tile_height
    columns, rows = tiling.num_columns, tiling.num_rows
    if tile_w * tile_h > MOST_TILE_PIXELS:
        raise PhotoTooLarge
    if (columns * tile_w - left - right, rows * tile_h - top - bottom) != real_size:
        raise ValueError("The crop does not fit the photo.")

    # As small as it may get. A pixel that is only partly cut off is left out too.
    for shrink in (8, 4, 2, 1):
        first_x, first_y = -(-left // shrink), -(-top // shrink)
        size = (columns * tile_w - right) // shrink - first_x, (rows * tile_h - bottom) // shrink - first_y
        if max(size) >= least_side and tile_w % shrink == tile_h % shrink == 0:
            break
    if min(size) < 1:
        raise ValueError("The photo is too narrow.")
    if size[0] * size[1] > MOST_PIXELS:
        raise PhotoTooLarge
    gap_x, gap_y = columns * tile_w - tiling.image_width, rows * tile_h - tiling.image_height
    if not (0 <= gap_x < tile_w and 0 <= gap_y < tile_h):
        raise ValueError("The tiles do not fit the photo.")

    photo = Image.new("RGB", size)
    for row in range(rows):
        # libheif keeps everything it has read until the file is closed. So each row opens it again,
        # and a large file does not end up in memory as a whole.
        with _open_heic(library, file) as (context, handle):
            # Only the size of the first tile was checked. This stops any picture inside the file
            # that has more pixels than 2000 x 2000.
            library.heif_context_set_maximum_image_size_limit(context, 2000)
            for column in range(columns):
                tile = _read_tile(library, handle, column, row, (tile_w, tile_h)).reduce(shrink)
                photo.paste(tile, (column * tile_w // shrink - first_x, row * tile_h // shrink - first_y))
    return photo


def _cut_off(library: ctypes.CDLL, context: int, handle: c_void_p) -> tuple[int, int, int, int]:
    """How many pixels of the joined tiles are not in the photo, on the left, at the top, right and bottom.

    The last tiles are not full, and a photo can be cropped. Turning it moves both to other sides.
    libheif has offsets for that, but they are wrong if a photo is turned or cropped.
    """
    stored = Tiling()
    library.heif_image_handle_get_image_tiling(handle, 0, stored)
    size = stored.image_width, stored.image_height
    left = top = 0
    right = stored.num_columns * stored.tile_width - stored.image_width
    bottom = stored.num_rows * stored.tile_height - stored.image_height
    photo, found = library.heif_image_handle_get_item_id(handle), (c_uint32 * 8)()
    # A file with two changes of the same kind is broken, and libheif does not read its tiles.
    for change in found[: library.heif_item_get_transformation_properties(context, photo, found, len(found))]:
        kind = library.heif_item_get_property_type(context, photo, change)
        if kind == CROP:
            crop = [c_int() for _ in range(4)]
            library.heif_item_get_property_transform_crop_borders(context, photo, change, *size, *crop)
            # A side is below 0 if the crop goes over the edge of the photo. Its size is not the real one then.
            more = [max(side.value, 0) for side in crop]
            left, top, right, bottom = left + more[0], top + more[1], right + more[2], bottom + more[3]
        elif kind == TURN:
            for _ in range(library.heif_item_get_property_transform_rotation_ccw(context, photo, change) // 90):
                left, top, right, bottom = top, right, bottom, left
                size = size[::-1]
        elif kind == MIRROR:
            if library.heif_item_get_property_transform_mirror(context, photo, change) == HORIZONTAL:
                left, right = right, left
            else:
                top, bottom = bottom, top
    return left, top, right, bottom


@contextmanager
def _open_heic(library: ctypes.CDLL, file: BinaryIO) -> Iterator[tuple[int, c_void_p]]:
    """Open the file in libheif. This is its context and the handle of the photo, and both end with the block."""
    with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_COPY) as content:
        # libheif reads from here until its context is free, and only after that this block closes the content.
        address = ctypes.addressof(c_char.from_buffer(content))
        context, handle = library.heif_context_alloc(), c_void_p()
        if not context:
            raise MemoryError
        try:
            library.heif_context_set_max_decoding_threads(context, 1)
            library.heif_context_read_from_memory_without_copy(context, address, len(content), None)
            library.heif_context_get_primary_image_handle(context, handle)
            yield context, handle
        finally:
            library.heif_image_handle_release(handle)
            library.heif_context_free(context)


def _read_tile(
    library: ctypes.CDLL, handle: c_void_p, column: int, row: int, size: tuple[int, int]
) -> Image.Image:
    """Read one tile at full size."""
    decoded, row_length = c_void_p(), c_int()
    try:
        library.heif_image_handle_decode_image_tile(handle, decoded, RGB, INTERLEAVED_RGB, None, column, row)
        real_size = (
            library.heif_image_get_width(decoded, INTERLEAVED),
            library.heif_image_get_height(decoded, INTERLEAVED),
        )
        pixels = library.heif_image_get_plane_readonly(decoded, INTERLEAVED, row_length)
        if real_size != size or not pixels or row_length.value < size[0] * 3:
            raise ValueError("A tile does not have the size that the file says.")
        # Pillow copies the pixels, so nobody needs the tile of libheif after this.
        memory = (c_char * (row_length.value * size[1])).from_address(pixels)
        return Image.frombytes("RGB", size, memory, "raw", "RGB", row_length.value)
    finally:
        library.heif_image_release(decoded)
