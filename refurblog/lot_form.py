"""Turns what was typed about a lot into values and devices, or into messages about mistakes."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest

from refurblog.device_store import today
from refurblog.device_text import device_name
from refurblog.lot_store import LotDevice
from refurblog.models import CURRENCIES, NOT_HERE_YET, PICK_STATUSES, TYPES, Device, Lot
from refurblog.money import RATE_ONE, SharesDoNotFit, fill_shares, is_even, money_text, rate_text, read_money
from refurblog.typed import LONGEST_NOTE, Typed

MODES = {"total": "One total", "each": "Per device"}
MOST_ROWS = 100
FILL_IN = "Fill in this device first."
TOO_MANY = f"A lot can have at most {MOST_ROWS} devices."


@dataclass(frozen=True)
class Row:
    """One device of the form as it was typed. A device you already have has an id, and its name as model."""

    device_id: int | None = None
    type: str = "laptop"
    model: str = ""
    share: str = ""

    @property
    def empty(self) -> bool:
        return self.device_id is None and not self.model.strip() and not self.share.strip()


@dataclass(frozen=True)
class Preview:
    """How the price is split so far. `left` is what is missing from the total, or below 0 if too much."""

    shares: list[tuple[str, int | None]]
    total: int | None
    left: int = 0


def new_lot(home: str) -> dict[str, str]:
    """What each field of the page starts with."""
    return {
        "name": "",
        "bought_from": "",
        "bought_on": today().isoformat(),
        "status": "arrived",
        "got_on": today().isoformat(),
        "mode": "total",
        "price": "",
        "currency": home,
        "rate": "",
        "rate_for": "",
        "note": "",
    }


def lot_fields(lot: Lot) -> dict[str, str]:
    """What each field starts with when a lot is edited."""
    each = lot.total_cents is None and any(device.price_cents is not None for device in lot.devices)
    return new_lot(lot.currency) | {
        "name": lot.name,
        "bought_from": lot.bought_from,
        "bought_on": lot.bought_on.isoformat(),
        "mode": "each" if each else "total",
        "price": "" if lot.total_cents is None else money_text(lot.total_cents),
        "rate": rate_text(lot.rate),
        "rate_for": lot.currency,
        "note": lot.note,
    }


def rows_of(lot: Lot) -> list[Row]:
    """The devices of a lot. Even shares are empty, so that they follow the total."""
    devices = list(lot.devices)
    even = lot.total_cents is not None and is_even(lot.total_cents, [device.price_cents for device in devices])
    if even:
        # The leftover cents go to the last one again, so saving without a change changes nothing.
        devices.sort(key=lambda device: device.price_cents)
    return [
        Row(
            device.id,
            device.type,
            device_name(device),
            "" if even or device.price_cents is None else money_text(device.price_cents),
        )
        for device in devices
    ]


def read_was_in(form: MultiDict) -> set[int]:
    """The devices that the lot had when its Edit page was opened."""
    ids = [read_id(text) for text in form.getlist("was_in")]
    if None in ids:
        raise BadRequest
    return set(ids)


def read_rows(form: MultiDict) -> list[Row]:
    """The rows as they were typed, also the empty ones."""
    columns = [form.getlist(f"row_{name}") for name in ("device", "type", "model", "share")]
    # No browser sends these. Guessing could save a lot without some of its devices.
    if len({len(column) for column in columns}) > 1 or any(text and read_id(text) is None for text in columns[0]):
        raise BadRequest
    return [Row(read_id(device), *typed) for device, *typed in zip(*columns)]


def read_id(text: str) -> int | None:
    """The id of a device, or None if this is not one."""
    return int(text) if re.fullmatch("[0-9]{1,18}", text) else None


def row_for(device: Device) -> Row:
    """The row of a device you already have. One that is only taken out for now gets its share back."""
    if device.lot is None:
        return Row(device.id, device.type, device_name(device))
    return next(row for row in rows_of(device.lot) if row.device_id == device.id)


def unfinished(rows: list[Row]) -> int | None:
    """The place of the first device without a model, or None if there is none."""
    return next((place for place, row in enumerate(rows) if row.device_id is None and not row.model.strip()), None)


def change_rows(rows: list[Row], do: str, brought: Row | None) -> list[Row]:
    """The rows after one of the buttons: a new row, one less, or a device you already have."""
    if do == "row" and len(rows) < MOST_ROWS:
        return [*rows, Row(type=rows[-1].type if rows else "laptop")]
    if take := re.fullmatch("take-([0-9]{1,3})", do):
        return [row for place, row in enumerate(rows) if place != int(take[1])]
    if do == "bring" and brought and brought.device_id not in [row.device_id for row in rows]:
        place = next((place for place, row in enumerate(rows) if row.empty), len(rows))
        if place < MOST_ROWS:
            return [*rows[:place], brought, *rows[place + 1 :]]
    return rows


def still_sold(device: Device) -> str:
    """Why this device cannot be taken out of its lot. Its sale needs the price it has there."""
    return f"{device_name(device)} is sold. Undo its sale before you take it out."


def read_lot(
    form: MultiDict, home: str, known: Mapping[int, Device]
) -> tuple[dict, list[LotDevice], dict[str, str]]:
    """The values to save, the devices, and a message for every field with a mistake.

    The values also have the status and the date for new devices, or None if there are none. When
    there are messages, nothing may be saved. A message about a row has its place in the name, such
    as "row_model-0".
    `known` has the devices you already have.
    """
    rows = {place: row for place, row in enumerate(read_rows(form)) if not row.empty}
    fields = form.to_dict()
    for place, row in rows.items():
        fields |= {f"row_{name}-{place}": getattr(row, name) for name in ("type", "model", "share")}
    typed = Typed(fields)

    values = {
        "name": typed.text("name"),
        "bought_from": typed.text("bought_from"),
        "bought_on": typed.day("bought_on", "Type the date you bought it."),
        "note": typed.text("note", LONGEST_NOTE),
        "status": None,
        "got_on": None,
    }
    if not values["name"]:
        typed.errors.setdefault("name", "Type a name for the lot.")
    # The page hides these two when they do not matter, so a mistake there would be a riddle.
    has_new = any(row.device_id is None for row in rows.values())
    if has_new:
        values["status"] = typed.pick("status", PICK_STATUSES, "Pick a status.")
    if has_new and values["status"] not in NOT_HERE_YET:
        values["got_on"] = typed.day("got_on", "Type the date you got them.")
        if values["got_on"] and values["bought_on"] and values["bought_on"] > values["got_on"]:
            typed.errors.setdefault("bought_on", "This is after the date you got them.")

    shares = _read_prices(typed, values, list(rows), home)
    devices = []
    for (place, row), share in zip(rows.items(), shares):
        name = f"row_model-{place}"
        if row.device_id is None:
            kind = typed.pick(f"row_type-{place}", TYPES, "Pick laptop, phone or tablet.")
            model = typed.text(name)
            if not model:
                typed.errors.setdefault(name, "Type the model.")
            devices.append(LotDevice(None, share, kind, model))
            continue
        if row.device_id in [device.device_id for device in devices]:
            typed.errors[name] = "This device is already in the list."
        device = known.get(row.device_id)
        if device and device.got_on and values["bought_on"] and device.got_on < values["bought_on"]:
            typed.errors.setdefault(name, "You got this device before the purchase date of the lot.")
        no_price = share is None and values["total_cents"] is None and "price" not in typed.errors
        if no_price and device and device.sold_on:
            typed.errors.setdefault(f"row_share-{place}", "It is sold, so it needs a price.")
        # Even shares are empty on the page, so they would be gone without a word too.
        had_share = device and device.lot and device.lot.total_cents is not None and form.get("mode") == "each"
        if no_price and device and device.price_cents is not None and (device.lot is None or had_share):
            price = money_text(device.price_cents, (device.lot or device).currency)
            typed.errors.setdefault(f"row_share-{place}", f"Its price of {price} would be lost. Type a price.")
        devices.append(LotDevice(row.device_id, share))
    if not devices:
        typed.errors["devices"] = "Add at least one device."
    if len(devices) > MOST_ROWS:
        typed.errors["devices"] = TOO_MANY
    return values, devices, typed.errors


def _read_prices(typed: Typed, values: dict, places: list[int], home: str) -> list[int | None]:
    """Add the total, the currency and the rate to the values, and return the share of every row."""
    has_total = typed.pick("mode", MODES, "Pick one total or a price per device.") != "each"
    total = typed.money("price") if has_total else None
    names = [f"row_share-{place}" for place in places]
    shares = [typed.money(name) for name in names]
    has_shares = any(typed.text(name) for name in names)
    if has_total and has_shares and not typed.text("price"):
        typed.errors["price"] = "Type the total price."

    values |= {"total_cents": total, "currency": home, "rate": RATE_ONE}
    # Without a price there is nothing to convert, so the currency and the rate do not matter.
    if has_shares or (has_total and typed.text("price")):
        values["currency"] = typed.pick("currency", CURRENCIES, "Pick a currency.")
        values["rate"] = typed.rate("rate", values["currency"], home)

    if total is not None and places and not typed.errors.keys() & names:
        try:
            return fill_shares(total, shares)
        except SharesDoNotFit as error:
            typed.errors["shares"] = (
                f"The shares add up to {money_text(total - error.left)}, but the total is {money_text(total)}."
            )
    return shares


def preview(typed: Mapping[str, str], rows: list[Row]) -> Preview:
    """The split to show while typing. What cannot be read yet has no amount."""
    rows = [row for row in rows if not row.empty]
    names = [row.model.strip() or "New device" for row in rows]
    shares = [_amount(row.share) for row in rows]
    if typed["mode"] == "each":
        known = [share for share in shares if share is not None]
        return Preview(list(zip(names, shares)), sum(known) if known else None)
    total = _amount(typed["price"])
    left = 0
    all_read = all(share is not None or not row.share.strip() for row, share in zip(rows, shares))
    if total is not None and rows and all_read:
        try:
            shares = fill_shares(total, shares)
        except SharesDoNotFit as error:
            left = error.left
    return Preview(list(zip(names, shares)), total, left)


def _amount(text: str) -> int | None:
    try:
        return read_money(text)
    except ValueError:
        return None
