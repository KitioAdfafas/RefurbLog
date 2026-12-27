"""Turns what was typed about a part into values, or into messages about mistakes."""

from collections.abc import Mapping
from datetime import date

from refurblog.device_store import today
from refurblog.lot_form import read_id
from refurblog.models import CURRENCIES, HEALTHS, PART_KINDS, PRICE, Device, Part, PartMove
from refurblog.money import money_text, rate_text
from refurblog.typed import NO_AMOUNT, Typed

# Where a new part can be. One that is here has arrived for its device, or is in stock without one.
WHERE = {"to_order": "To order", "ordered": "Ordered", "here": "Here", "installed": "Was inside"}


def new_part(home: str, device: str = "", kind: str = "battery") -> dict[str, str]:
    """What each field of the Add page starts with."""
    return {
        "name": "",
        "kind": kind,
        "device": device,
        "where": "to_order",
        "price": "",
        "currency": home,
        "rate": "",
        "rate_for": "",
        "shop_url": "",
        "health": "good",
    }


def part_fields(part: Part, home: str) -> dict[str, str]:
    """What each field starts with when a part is edited or ordered."""
    return {
        "name": part.name,
        "kind": part.kind,
        "shop_url": part.shop_url,
        "health": part.health,
        **price_fields(part, home),
    }


def price_fields(row: Part | PartMove, home: str) -> dict[str, str]:
    """What the fields of a price start with. Without one they are empty."""
    return _amount_fields(row.price_cents, row.currency, row.rate, home)


def sale_fields(part: Part, home: str) -> dict[str, str]:
    """What each field starts with when a part is sold, or when its sale is changed."""
    day = part.state_on if part.state == "sold" else today()
    return _amount_fields(part.sold_cents, part.sold_currency, part.sold_rate, home) | {"sold_on": day.isoformat()}


def take_out_fields(part: Part, home: str) -> dict[str, str]:
    """What each field starts with when a part is taken out. The price is the one that counts until now."""
    last = part.moves[-1] if part.moves else part
    return price_fields(last, home) | {"device": "", "taken_on": today().isoformat()}


def can_have_price(part: Part) -> bool:
    """If a price can be typed. A part that was already inside came with the device, so it never gets one."""
    return part.state == "to_order" or part.price_cents is not None


def read_part(form: Mapping[str, str], home: str, part: Part | None = None) -> tuple[dict, dict]:
    """The values to save, and a message for every field with a mistake.

    When there are messages, the values are not complete and must not be saved. `part` is the saved one if
    this is a change. That does not move it, so where it is and its device are not among the values.
    """
    typed = Typed(form)
    values = {
        "name": typed.text("name"),
        "kind": typed.pick("kind", PART_KINDS, "Pick what kind of part it is."),
        "health": typed.pick("health", HEALTHS, "Pick good, weak or dead."),
        "shop_url": typed.link("shop_url"),
    }
    if not values["name"]:
        typed.errors["name"] = "Type a name, such as Battery 45 Wh."
    if part is None:
        values |= _read_place(typed, form)
        if values["state"] != "installed":
            values |= _read_price(typed, home, needed=values["state"] not in ("to_order", None))
        elif typed.text("price"):
            typed.errors["price"] = "It came with the device, so leave this empty."
    elif can_have_price(part):
        values |= _read_price(typed, home, needed=part.state != "to_order")
    return values, typed.errors


def read_price(form: Mapping[str, str], home: str) -> tuple[dict, dict]:
    """The same for a page that only asks for a price, which it needs."""
    typed = Typed(form)
    return _read_price(typed, home, needed=True), typed.errors


def read_take_out(
    form: Mapping[str, str], home: str, device: Device | None
) -> tuple[dict, date | None, dict]:
    """The price and the date of a part that is taken out of this device, and the messages."""
    typed = Typed(form)
    price = _read_price(typed, home, needed=True)
    day = typed.day("taken_on", "Type the date you took it out.")
    if day and device and device.got_on and day < device.got_on:
        typed.errors.setdefault("taken_on", f"This is before the date you got {device.name}.")
    return price, day, typed.errors


def read_part_sale(form: Mapping[str, str], home: str, part: Part) -> tuple[dict, date | None, dict]:
    """The price and the date of the sale of this part, and the messages."""
    typed = Typed(form)
    price = _read_price(typed, home, needed=True)
    day = typed.day("sold_on", "Type the date you sold it.")
    last = part.moves[-1] if part.moves else None
    if day and last and day < last.taken_on:
        typed.errors.setdefault("sold_on", f"This is before the date you took it out of {last.device.name}.")
    return price, day, typed.errors


def read_lost(form: Mapping[str, str], part: Part) -> tuple[dict | None, dict]:
    """What did not come back of the price of an order, or None if everything did. It keeps currency and rate."""
    typed = Typed(form)
    cents, paid = typed.money("lost"), part.price_cents or 0
    if cents and cents > paid:
        typed.errors["lost"] = f"You paid {money_text(paid, part.currency or '')}, so it cannot be more."
    lost = {"price_cents": cents, "currency": part.currency, "rate": part.rate} if cents else None
    return lost, typed.errors


def _amount_fields(cents: int | None, currency: str | None, rate: int | None, home: str) -> dict[str, str]:
    return {
        "price": "" if cents is None else money_text(cents),
        "currency": currency or home,
        "rate": rate_text(rate) if rate else "",
        "rate_for": currency or "",
    }


def _read_place(typed: Typed, form: Mapping[str, str]) -> dict:
    """The state of a new part, and the device it is in or meant for."""
    state = typed.pick("where", WHERE, "Pick where it is.")
    device_id = read_id(form.get("device", ""))
    if device_id is None:
        if form.get("device"):
            typed.errors["device"] = "Pick one from the list."
        elif state == "installed":
            typed.errors["device"] = "Pick the device it was inside."
    if state == "here":
        state = "in_stock" if device_id is None else "arrived"
    return {"state": state, "state_on": today(), "device_id": device_id}


def _read_price(typed: Typed, home: str, needed: bool) -> dict:
    """A price with its currency and rate, or all three empty if it is not needed and none was typed."""
    if not needed and not typed.text("price"):
        return dict.fromkeys(PRICE)
    cents, currency = typed.money("price"), typed.pick("currency", CURRENCIES, "Pick a currency.")
    if cents is None:
        typed.errors["price"] = NO_AMOUNT
    return {"price_cents": cents, "currency": currency, "rate": typed.rate("rate", currency, home)}
