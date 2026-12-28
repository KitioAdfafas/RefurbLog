"""Made-up photos for the tests. All of them are drawn here, and nobody took them."""

import base64
import struct
from collections.abc import Iterable
from io import BytesIO

import pillow_heif
from PIL import ExifTags, Image, ImageCms

SECRET = b"221b Baker Street"


def drawing(width: int, height: int) -> Image.Image:
    """A bright picture with a red corner at the top left and a blue one at the bottom right."""
    image = Image.new("RGB", (width, height), (200, 215, 190))
    side = min(width, height) // 4
    image.paste("red", (0, 0, side, side))
    image.paste("blue", (width - side, height - side, width, height))
    return image


def phone_jpeg(width: int, height: int, turn: int = 1, **save) -> bytes:
    """A drawing with everything that a phone hides in a photo. The secret is in it 5 times.

    `turn` is how the phone was held, as the number that phones save.
    """
    hidden = Image.Exif()
    hidden[ExifTags.Base.Make] = SECRET.decode()
    hidden[ExifTags.Base.Orientation] = turn
    hidden[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (51.0, 31.0, 25.0),
        ExifTags.GPS.GPSLongitudeRef: "W",
        ExifTags.GPS.GPSLongitude: (0.0, 9.0, 31.0),
        ExifTags.GPS.GPSAreaInformation: SECRET,
    }
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    options = {
        "format": "JPEG",
        "exif": hidden,
        "xmp": b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>" + SECRET + b"</x:xmpmeta>",
        "comment": SECRET,
        "icc_profile": profile + SECRET,
    }
    file = BytesIO()
    drawing(width, height).save(file, **options | save)
    return file.getvalue()


def jpeg_in_scans(width: int, height: int) -> bytes:
    """A gray JPEG, written by hand, that has one color after the other instead of all of them together.

    That is a tiny file, but it can only be read with the whole photo in memory.
    """
    nothing = bytes([1, *bytes(15), 0])  # The only word of this code is a single 0, and it means "no change".
    blocks = -(-width // 8) * -(-height // 8)
    return b"".join((
        b"\xff\xd8",
        _segment(b"\xdb", bytes(1), b"\x10" * 64),
        _segment(b"\xc0", struct.pack(">BHHB", 8, height, width, 3), *(bytes([color, 0x11, 0]) for color in (1, 2, 3))),
        _segment(b"\xc4", b"\x00", nothing, b"\x10", nothing),
        *(_segment(b"\xda", bytes([1, color, 0, 0, 63, 0])) + bytes(-(-blocks // 4)) for color in (1, 2, 3)),
        b"\xff\xd9",
    ))


def _segment(marker: bytes, *parts: bytes) -> bytes:
    """One part of a JPEG: its marker, its length and what is in it."""
    content = b"".join(parts)
    return b"\xff" + marker + struct.pack(">H", 2 + len(content)) + content


def noise(width: int, height: int) -> Image.Image:
    """A picture that makes a file as large as one from a phone."""
    image, part = Image.new("RGB", (width, height)), Image.effect_noise((512, 512), 30)
    for x in range(0, width, 512):
        for y in range(0, height, 512):
            image.paste(part, (x, y))
    return image


def phone_heic(
    photo: Image.Image, side: int = 512, crops: Iterable[tuple] = (), turn: int = 0, mirror: int | None = None
) -> bytes:
    """Save this picture as a HEIC in square tiles, as phones do. What is left of the last tiles is black.

    A crop is the left, the top, the width and the height of what should be seen. All the rest is still in the file.
    After that it is turned to the left, by as many quarters as `turn` says. With a `mirror` of 0 top and bottom
    then change places, and with 1 left and right.
    """
    columns, rows = -(-photo.width // side), -(-photo.height // side)
    full = Image.new("RGB", (columns * side, rows * side))
    full.paste(photo)
    places = [(x * side, y * side, x * side + side, y * side + side) for y in range(rows) for x in range(columns)]
    encoded, tiles = {}, []
    for tile in map(full.crop, places):
        if (content := tile.tobytes()) not in encoded:  # Most tiles of a test photo are the same.
            file = BytesIO()
            pillow_heif.from_pillow(tile).save(file, quality=30)
            encoded[content] = file.getvalue()
        tiles.append(encoded[content])
    start = tiles[0].index(b"hvcC") - 4
    settings = tiles[0][start : start + int.from_bytes(tiles[0][start : start + 4])]

    # Number 1 is the whole photo, and the others are its tiles.
    grid = struct.pack(">4B2H", 0, 0, rows - 1, columns - 1, *photo.size)
    parts = [grid, *(tile[tile.index(b"mdat") + 4 :] for tile in tiles)]
    head = _box(b"ftyp", b"heic", bytes(4), b"mif1heic")
    names, places, at = [], [], len(head) + 8
    for number, part in enumerate(parts, 1):
        kind = b"grid" if number == 1 else b"hvc1"
        names.append(_box(b"infe", struct.pack(">IHH4sB", 2 << 24, number, 0, kind, 0)))
        places.append(struct.pack(">HHHII", number, 0, 1, at, len(part)))
        at += len(part)
    numbers = range(2, len(parts) + 1)
    changes = [_crop(photo, *crop) for crop in crops] + [_box(b"irot", bytes([turn]))]
    if mirror is not None:
        changes.append(_box(b"imir", bytes([mirror])))
    properties = _box(
        b"ipco",
        _box(b"ispe", struct.pack(">III", 0, *photo.size)),
        settings,
        _box(b"ispe", struct.pack(">III", 0, side, side)),
        *changes,
    )
    owners = _box(
        b"ipma",
        struct.pack(">IIHBB", 0, len(parts), 1, 1 + len(changes), 1),
        bytes(0x80 | number for number, _change in enumerate(changes, 4)),
        *(struct.pack(">HBBB", number, 2, 0x82, 3) for number in numbers),
    )
    about = _box(
        b"meta",
        bytes(4),
        _box(b"hdlr", bytes(8), b"pict", bytes(13)),
        _box(b"pitm", struct.pack(">IH", 0, 1)),
        _box(b"iloc", struct.pack(">IBBH", 0, 0x44, 0, len(parts)), *places),
        _box(b"iinf", struct.pack(">IH", 0, len(parts)), *names),
        _box(b"iref", bytes(4), _box(b"dimg", struct.pack(f">HH{len(numbers)}H", 1, len(numbers), *numbers))),
        _box(b"iprp", properties, owners),
    )
    return head + _box(b"mdat", *parts) + about


def _crop(photo: Image.Image, left: int, top: int, width: int, height: int) -> bytes:
    """A HEIC saves how far the middle of the crop is from the middle of the photo, in halves of a pixel."""
    right, down = 2 * left + width - photo.width, 2 * top + height - photo.height
    return _box(b"clap", struct.pack(">IIIIiIiI", width, 1, height, 1, right, 2, down, 2))


def _box(kind: bytes, *parts: bytes) -> bytes:
    """One part of a HEIC file: its length, its kind and what is in it."""
    content = b"".join(parts)
    return struct.pack(">I4s", 8 + len(content), kind) + content


# A drawing of 700 x 600 in tiles of 512, stored sideways as phones do.
SIDEWAYS_HEIC = base64.b64decode(
    """
    AAAAHGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZgAAAk1tZXRhAAAAAAAAACFoZGxyAAAAAAAAAABwaWN0AAAAAAAAAAAAAAAAAAAAABBpZGF0AAAB
    AQK8AlgAAAB0aWxvYwEAAABEQAAFAAEAAQAAAAAAAAABAAAAAAAAAAgAAgAAAAAAAAJxAAEAAAAAAAAA0wADAAAAAAAAA0QAAQAAAAAAAABxAAQA
    AAAAAAADtQABAAAAAAAAAHEABQAAAAAAAAQmAAEAAAAAAAAAfQAAAHdpaW5mAAAAAAAFAAAAFWluZmUCAAAAAAEAAGdyaWQAAAAAFWluZmUCAAAB
    AAIAAGh2YzEAAAAAFWluZmUCAAABAAMAAGh2YzEAAAAAFWluZmUCAAABAAQAAGh2YzEAAAAAFWluZmUCAAABAAUAAGh2YzEAAAAADnBpdG0AAAAA
    AAEAAAD3aXBycAAAAMFpcGNvAAAAFGlzcGUAAAAAAAACvAAAAlgAAAB4aHZjQwEDcAAAAJAAAAAAAFrwAPz9+PgAAA8DYAABABhAAQwB//8DcAAA
    AwCQAAADAAADAFq6AkBhAAEAK0IBAQNwAAADAJAAAAMAAAMAWqAEAgCAWW6kkprm4CGgwIAAAAyAAAADAIRiAAEAB0QBwXKwYkAAAAAUaXNwZQAA
    AAAAAAIAAAACAAAAABBwaXhpAAAAAAMICAgAAAAJaXJvdAEAAAAuaXBtYQAAAAAAAAAFAAEDAYSFAAIDggMEAAMDggMEAAQDggMEAAUDggMEAAAA
    IGlyZWYAAAAAAAAAFGRpbWcAAQAEAAIAAwAEAAUAAAI6bWRhdAAAAM8oAa8ZEHgOyIsWJET3fIU3//e3J/4OC/5wBXis/yxXxLbpCyNLVKM6wN58
    fvMrM2ulSE3FkecQT6nI7O0ozyER9CmxC5qCHAPIImRarlOnt7WDDDbZAHT7uQ+evYtNS46C4ulBKp52e1dVNM8OV/NWYVp/mP3Ief9vCeHMirSJ
    U/MsV1iOAAAQkM2hEtYeBFXWBfEqwAAAAwAIqI2FmAAAAwAAAwALeAAAAwAAAwAAAwBIQAAAAwAAAwAAG/AAAAMAAAMAAasAAAMAAAMAB+QAAABt
    KAGvGRBdMUpKEfd8hTe0bJf87Vv6IFeKz/LGyjzqAcIXoxABY6a3OoB6hWjyAAADAP+TBajgAAADAAAHNIcAAAMAAAMAACjgAAADAAADAAAPWAAA
    AwAAAwABHwAAAwAAAwAFtAAAAwAAAwAPmAAAAG0oAa8ZEF0xSkoR93yFN7Rsl/ztW/ogV4rP8sbKPOoBwhejEAFjprc6gHqFaPIAAAMA/5MFqOAA
    AAMAAAc0hwAAAwAAAwAAKOAAAAMAAAMAAA9YAAADAAADAAEfAAADAAADAAW0AAADAAADAA+YAAAAeSgBrxkQagwoogge93yFN7Rsl/ztW/ooNUgb
    exP9yF1zM2mVT0LbRVvwHqARgFqFEMgAdECj216gYghppAAAAwOOmGFybQAAAwAABiySTwAAAwAAAwAWEBQ+gAAAAwAFpBy5AAADAABLwCJiAAAD
    AAFzKUIAAAMAA7Y=
    """
)
