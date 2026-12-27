"""Turns what was typed about a device into values, or into messages about mistakes."""

from collections.abc import Mapping
from datetime import date

from refurblog.device_store import today
from refurblog.models import (
    CONDITIONS,
    CURRENCIES,
    DRIVE_TYPES,
    GRADES,
    NOT_HERE_YET,
    PICK_STATUSES,
    TYPES,
    Device,
)
from refurblog.money import money_text, rate_text
from refurblog.typed import LONGEST_NOTE, Typed

CHARGER = {"yes": True, "no": False}

# The fields under "More details".
FOLDED = (
    "price",
    "currency",
    "rate",
    "rate_for",
    "bought_on",
    "brand",
    "serial",
    "cpu",
    "ram_gb",
    "drive_type",
    "drive_gb",
    "condition",
    "grade",
    "charger",
    "battery_health",
    "note",
)


def new_fields(home: str) -> dict[str, str]:
    """What each field of the Add page starts with."""
    return {
        "type": "laptop",
        "model": "",
        "status": "arrived",
        "got_on": today().isoformat(),
        **dict.fromkeys(FOLDED, ""),
        "currency": home,
        "condition": "untested",
    }


def fields_of(device: Device, home: str) -> dict[str, str]:
    """What each field starts with when a device is edited."""
    price = device.price_cents
    fields = {
        "price": None if price is None else money_text(price),
        "currency": device.currency or home,
        "rate": rate_text(device.rate) if device.rate else "",
        "rate_for": device.currency,
    }
    fields |= {name: getattr(device, name) for name in new_fields(home) if name not in fields}
    fields["got_on"] = (device.got_on or today()).isoformat()
    fields["charger"] = {True: "yes", False: "no"}.get(device.charger)
    return {name: "" if value is None else str(value) for name, value in fields.items()}


def read_device(form: Mapping[str, str], home: str, device: Device | None = None) -> tuple[dict, dict]:
    """The values to save, and a message for every field with a mistake.

    When there are messages, the values are not complete and must not be saved. `device` is the saved
    one if this is a change. It keeps its date when it goes back on its way. The price and purchase date
    of a device in a lot come from the lot, so they are not among the values.
    """
    typed = Typed(form)
    lot = device.lot if device else None
    keeps_status = _has_no_status(form, device)
    values = {
        "type": typed.pick("type", TYPES, "Pick laptop, phone or tablet."),
        "model": typed.text("model"),
        "status": device.status if keeps_status else typed.pick("status", PICK_STATUSES, "Pick a status."),
        "brand": typed.text("brand"),
        "serial": typed.text("serial"),
        "cpu": typed.text("cpu"),
        "ram_gb": typed.size("ram_gb"),
        "drive_type": None,
        "drive_gb": typed.size("drive_gb"),
        "condition": typed.pick("condition", CONDITIONS) or "untested",
        "grade": typed.pick("grade", GRADES),
        "charger": CHARGER.get(typed.pick("charger", CHARGER)),
        "battery_health": typed.percent("battery_health"),
        "note": typed.text("note", LONGEST_NOTE),
    }
    if not values["model"]:
        typed.errors.setdefault("model", "Type the model.")
    # The page hides these two when they do not matter, so a mistake there would be a riddle.
    if values["type"] == "laptop":
        values["drive_type"] = typed.pick("drive_type", DRIVE_TYPES)
    if values["status"] not in NOT_HERE_YET:
        values["got_on"] = typed.day("got_on")
    if lot:
        _check_arrival(typed, values.get("got_on"), lot.bought_on)
    elif "price" in form or "bought_on" in form:  # Both are missing if it was in a lot when the page was opened.
        values |= _read_price(typed, home, values.get("got_on", device.got_on if device else None))
    if device and device.sold_on:
        _check_sale(typed, values, device.sold_on)
    if keeps_status:
        del values["status"]  # Whatever it is by now, it stays.
    if values["drive_type"] == "none" and values["drive_gb"]:
        typed.errors["drive_gb"] = "Pick a drive type, or leave the size empty."
    return values, typed.errors


def _has_no_status(form: Mapping[str, str], device: Device | None) -> bool:
    """If the device was sold or for parts when its Edit page was opened. That page has no status to pick."""
    return device is not None and "status" not in form


def _check_sale(typed: Typed, values: dict, sold_on: date) -> None:
    """A sale needs a price, and the device has to be here by then. Otherwise the profit would be wrong."""
    if "price_cents" in values and values["price_cents"] is None:
        typed.errors.setdefault("price", "It is sold, so it needs a price.")
    if values.get("got_on") and values["got_on"] > sold_on:
        typed.errors.setdefault("got_on", "This is after the sale.")


def _read_price(typed: Typed, home: str, got_on: date | None) -> dict:
    """The price and the purchase date of a device that was bought on its own."""
    values = {"price_cents": typed.money("price"), "currency": None, "rate": None, "bought_on": None}
    # Without a price there is nothing to convert, so the currency and the rate do not matter.
    if typed.text("price"):
        values["currency"] = typed.pick("currency", CURRENCIES, "Pick a currency.")
        values["rate"] = typed.rate("rate", values["currency"], home)
    if typed.text("bought_on"):
        values["bought_on"] = typed.day("bought_on", "Type the date you bought it.")
        if "bought_on" not in typed.errors and got_on and values["bought_on"] > got_on:
            typed.errors["bought_on"] = "This is after the date you got it."
    return values


def _check_arrival(typed: Typed, got_on: date | None, bought_on: date | None) -> None:
    if got_on and bought_on and got_on < bought_on:
        typed.errors.setdefault("got_on", "This is before the purchase date.")


def read_status(form: Mapping[str, str], device: Device) -> tuple[dict, dict]:
    """The same for the status box, which only asks for the date when a number is due."""
    typed = Typed(form)
    values = {"status": typed.pick("status", PICK_STATUSES, "Pick a status.")}
    if device.number is None and values["status"] not in NOT_HERE_YET:
        values["got_on"] = typed.day("got_on")
        _check_arrival(typed, values["got_on"], device.lot.bought_on if device.lot else device.bought_on)
    return values, typed.errors
