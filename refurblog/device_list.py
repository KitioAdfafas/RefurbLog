"""Arranges the device list: searches, sorts and groups it, with every price in the home currency."""

import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date

from refurblog.device_text import device_name
from refurblog.models import STATUSES, TYPES, Device, Lot
from refurblog.money import home_shares, to_home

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
    """Devices under one heading. A lot also has the total of all its devices, in the home currency."""

    title: str
    lot: Lot | None
    total: int | None
    devices: list[Device]


def read_view(args: Mapping[str, str]) -> View:
    """The view in an address. An unknown choice is the usual one."""
    group, sort = args.get("group", ""), args.get("sort", "")
    return View(args.get("q", "").strip(), group if group in GROUPS else "", sort if sort in SORTS else "")


def home_prices(devices: list[Device], home: str) -> dict[int, int | None]:
    """The price of every device in the home currency, by its id. It needs all devices of a lot."""
    prices, lots = {}, {}
    for device in devices:
        if device.lot:
            lots.setdefault(device.lot, []).append(device)
        elif device.price_cents is None:
            prices[device.id] = None
        else:
            prices[device.id] = to_home(device.price_cents, device.currency, device.rate, home)
    for lot, inside in lots.items():
        # In the order of the lot, so that every page rounds the same way.
        inside.sort(key=lambda device: device.id)
        shares = home_shares([device.price_cents for device in inside], lot.currency, lot.rate, home)
        prices |= {device.id: share for device, share in zip(inside, shares)}
    return prices


def bought_on(device: Device) -> date | None:
    """The day it was bought. Without one of its own, this is the day you got it."""
    return device.lot.bought_on if device.lot else device.bought_on or device.got_on


def days_ago(day: date, today: date) -> int:
    """Tomorrow counts as today, because the server can be in another time zone."""
    return max((today - day).days, 0)


def days_unsold(device: Device, today: date) -> int | None:
    """None for a device that is not for sale, or that has no date yet."""
    day = bought_on(device)
    return None if device.status == "kept" or day is None else days_ago(day, today)


def arrange(devices: list[Device], prices: Mapping[int, int | None], view: View, today: date) -> list[Group]:
    """The groups of the list. `devices` are all of them, newest first."""
    searched = _plain(view.q).split()
    found = [device for device in devices if _has_all(_text_of(device), searched)] if searched else devices
    if view.sort == "price":
        found = _biggest_first(found, {device.id: prices[device.id] for device in found})
    elif view.sort == "days":
        found = _biggest_first(found, {device.id: days_unsold(device, today) for device in found})

    if not view.group:
        return [Group("", None, None, found)] if found else []
    if view.group == "lot":
        return _lots(found, devices, prices)
    names = STATUSES if view.group == "status" else TYPES
    groups = [
        Group(name, None, None, [device for device in found if getattr(device, view.group) == code])
        for code, name in names.items()
    ]
    return [group for group in groups if group.devices]


def _lots(found: list[Device], devices: list[Device], prices: Mapping[int, int | None]) -> list[Group]:
    """One group per lot, in the order of their first device. Devices without a lot come last."""
    inside, known = {}, {}
    for device in found:
        inside.setdefault(device.lot, []).append(device)
    for device in devices:  # Also those that the search left out.
        if prices[device.id] is not None:
            known.setdefault(device.lot, []).append(prices[device.id])
    single = inside.pop(None, [])
    groups = [Group(lot.name, lot, sum(known[lot]) if lot in known else None, rows) for lot, rows in inside.items()]
    return groups + ([Group("No lot", None, None, single)] if single else [])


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
