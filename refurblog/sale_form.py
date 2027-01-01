"""Turns what was typed about a sale or an expected price into values, or into messages about mistakes."""

from collections.abc import Mapping
from datetime import date

from refurblog.models import CURRENCIES, EXPECTED_COLUMNS
from refurblog.typed import NO_AMOUNT, Typed


def read_sale(form: Mapping[str, str], home: str, got_on: date) -> tuple[dict, dict]:
    """The sale, and a message for every field with a mistake. With messages, nothing may be saved."""
    typed = Typed(form)
    currency = typed.pick("currency", CURRENCIES, "Pick a currency.")
    values = {
        "sold_cents": typed.money("price"),
        "sold_currency": currency,
        "sold_rate": typed.rate("rate", currency, home),
        "sold_on": typed.day("sold_on", "Type the date you sold it."),
    }
    if values["sold_cents"] is None:
        typed.errors.setdefault("price", NO_AMOUNT)
    if values["sold_on"] and values["sold_on"] < got_on:
        typed.errors.setdefault("sold_on", "This is before the date you got it.")
    return values, typed.errors


def read_expected(form: Mapping[str, str], home: str) -> tuple[dict, dict]:
    """The same for the expected price, which may be empty."""
    typed = Typed(form)
    if not typed.text("price"):
        return dict.fromkeys(EXPECTED_COLUMNS), {}
    currency = typed.pick("currency", CURRENCIES, "Pick a currency.")
    values = {
        "expected_cents": typed.money("price"),
        "expected_currency": currency,
        "expected_rate": typed.rate("rate", currency, home),
    }
    return values, typed.errors
