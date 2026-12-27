"""Arranges the device list: searches, sorts and groups it, with what every device cost so far."""

import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date

from refurblog.device_text import device_name
from refurblog.models import STATUSES, TYPES, Device, Lot
from refurblog.sums import is_unsold, lot_sums

GROUPS = {"": "None", "lot": "Lot", "status": "Status", "type": "Type"}
SORTS = {"": "Newest", "price": "Price", "days": "Days unsold"}

# Phones type curly quotes, and some people a real inch sign.
_PLAIN_QUOTES = str.maketrans(dict.fromkeys("“”„‟″", '"') | dict.fromkeys("‘’‚‛′", "'"))


@dataclass(frozen=True)
class View:
    """What was typed and picked above the list."""

    q: str
    group: str
    sort: str

    @property
    def args(self) -> dict[str, str]:
        """What the address needs to show the same view again."""
        return {name: text for name, text in asdict(self).items() if text}


@dataclass(frozen=True)
class Group:
    """Devices under one heading. A lot also has everything paid for it, in the home currency."""

    title: str
    lot: Lot | None
    total: int | None
    devices: list[Device]


def read_view(args: Mapping[str, str]) -> View:
    """The view in an address. An unknown choice is the usual one."""
    group, sort = args.get("group", ""), args.get("sort", "")
    return View(args.get("q", "").strip(), group if group in GROUPS else "", sort if sort in SORTS else "")


def in_list(devices: list[Device]) -> list[Device]:
    """The devices of the list. The ones in the For parts pile have left it for good, also the sold ones."""
    return [device for device in devices if device.status != "for_parts"]


def bought_on(device: Device) -> date | None:
    """The day it was bought. Without one of its own, this is the day you got it."""
    return device.lot.bought_on if device.lot else device.bought_on or device.got_on


def days_ago(day: date, today: date) -> int:
    """Tomorrow counts as today, because the server can be in another time zone."""
    return max((today - day).days, 0)


def days_unsold(device: Device, today: date) -> int | None:
    """None for a device that is not for sale, or that has no date yet."""
    day = bought_on(device)
    return None if day is None or not is_unsold(device) else days_ago(day, today)


def arrange(
    devices: list[Device], costs: Mapping[int, int | None], view: View, today: date, home: str
) -> list[Group]:
    """The groups of the list. `devices` are all that are in it, newest first. The sold ones come after the others."""
    searched = _plain(view.q).split()
    found = [device for device in devices if _has_all(_text_of(device), searched)] if searched else devices
    if view.sort == "price":
        found = _biggest_first(found, costs)
    elif view.sort == "days":
        found = _biggest_first(found, {device.id: days_unsold(device, today) for device in found})

    found = sorted(found, key=lambda device: device.sold_on is not None)

    if not view.group:
        return [Group("", None, None, found)] if found else []
    if view.group == "lot":
        return _lots(found, home)
    names = STATUSES if view.group == "status" else TYPES
    groups = [
        Group(name, None, None, [device for device in found if getattr(device, view.group) == code])
        for code, name in names.items()
    ]
    return [group for group in groups if group.devices]


def _lots(found: list[Device], home: str) -> list[Group]:
    """One group per lot, in the order of their first device. Devices without a lot come last."""
    inside = {}
    for device in found:
        inside.setdefault(device.lot, []).append(device)
    single = inside.pop(None, [])
    groups = [Group(lot.name, lot, _paid(lot, home), rows) for lot, rows in inside.items()]
    return groups + ([Group("No lot", None, None, single)] if single else [])


def _paid(lot: Lot, home: str) -> int | None:
    """Everything paid for a lot, also for the devices that the search left out. None if nothing is noted."""
    sums = lot_sums(lot, home)
    return None if sums.price is None and not sums.paid else sums.paid


def _biggest_first(devices: list[Device], numbers: Mapping[int, int | None]) -> list[Device]:
    """Devices without a number come last. Equal ones stay in their order."""
    return sorted(devices, key=lambda device: (numbers[device.id] is None, -(numbers[device.id] or 0)))


def _has_all(text: str, words: list[str]) -> bool:
    return all(word in text for word in words)


def _text_of(device: Device) -> str:
    """Everything the search looks at. The line breaks keep a word from matching across two fields."""
    lot = device.lot
    parts = [device.number, device_name(device), device.serial, device.note]
    return _plain("\n".join(filter(None, [*parts, lot and lot.name, lot and lot.note])))


def _plain(text: str) -> str:
    """Text to compare, without differences in case or in the kind of quotes."""
    return unicodedata.normalize("NFKC", text.translate(_PLAIN_QUOTES)).casefold()
