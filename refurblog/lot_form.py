"""Turns what was typed about a lot into values and devices, or into messages about mistakes."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest

from refurblog.device_store import today
from refurblog.device_text import device_name
from refurblog.lot_store import LotDevice
from refurblog.models import CURRENCIES, NOT_HERE_YET, STATUSES, TYPES, Device
from refurblog.money import RATE_ONE, SharesDoNotFit, fill_shares, money_text, read_money
from refurblog.typed import LONGEST_NOTE, Typed

MODES = {"total": "One total", "each": "Per device"}
MOST_ROWS = 100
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


def change_rows(rows: list[Row], do: str, brought: Device | None) -> list[Row]:
    """The rows after one of the buttons: a new row, one less, or a device you already have."""
    if do == "row" and len(rows) < MOST_ROWS:
        return [*rows, Row(type=rows[-1].type if rows else "laptop")]
    if take := re.fullmatch("take-([0-9]{1,3})", do):
        return [row for place, row in enumerate(rows) if place != int(take[1])]
    if do == "bring" and brought and brought.id not in [row.device_id for row in rows]:
        new = Row(brought.id, brought.type, device_name(brought))
        place = next((place for place, row in enumerate(rows) if row.empty), len(rows))
        if place < MOST_ROWS:
            return [*rows[:place], new, *rows[place + 1 :]]
    return rows


def read_lot(
    form: MultiDict, home: str, known: Mapping[int, Device]
) -> tuple[dict, list[LotDevice], dict[str, str]]:
    """The values to save, the devices, and a message for every field with a mistake.

    The values also have the status and the date for new devices. When there are messages, nothing
    may be saved. A message about a row has its place in the name, such as "row_model-0".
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
        "status": typed.pick("status", STATUSES, "Pick a status."),
        "got_on": None,
    }
    if not values["name"]:
        typed.errors.setdefault("name", "Type a name for the lot.")
    # The page hides the date when it does not matter, so a mistake there would be a riddle.
    if values["status"] not in NOT_HERE_YET:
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
        if no_price and device and device.lot_id is None and device.price_cents is not None:
            price = money_text(device.price_cents, device.currency)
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
