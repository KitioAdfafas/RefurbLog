"""Turns what was typed about a cost into values, or into messages about mistakes."""

from collections.abc import Mapping

from refurblog.device_store import today
from refurblog.models import COST_KINDS, CURRENCIES, Cost
from refurblog.money import money_text, rate_text
from refurblog.typed import Typed


def new_cost(home: str, kind: str = "shipping") -> dict[str, str]:
    """What each field of the Add page starts with."""
    return {
        "kind": kind,
        "price": "",
        "currency": home,
        "rate": "",
        "rate_for": "",
        "spent_on": today().isoformat(),
        "note": "",
    }


def cost_fields(cost: Cost) -> dict[str, str]:
    """What each field starts with when a cost is edited."""
    return {
        "kind": cost.kind,
        "price": money_text(cost.amount_cents),
        "currency": cost.currency,
        "rate": rate_text(cost.rate),
        "rate_for": cost.currency,
        "spent_on": cost.spent_on.isoformat(),
        "note": cost.note,
    }


def read_cost(form: Mapping[str, str], home: str) -> tuple[dict, dict]:
    """The values to save, and a message for every field with a mistake.

    When there are messages, the values are not complete and must not be saved.
    """
    typed = Typed(form)
    currency = typed.pick("currency", CURRENCIES, "Pick a currency.")
    values = {
        "kind": typed.pick("kind", COST_KINDS, "Pick what it was for."),
        "amount_cents": typed.money("price"),
        "currency": currency,
        "rate": typed.rate("rate", currency, home),
        "spent_on": typed.day("spent_on", "Type the date you paid it."),
        "note": typed.text("note"),
    }
    if not values["amount_cents"]:
        example = "Type an amount, such as 120 or 120.50."
        typed.errors["price"] = example if values["amount_cents"] is None else "Type an amount above 0."
    return values, typed.errors
