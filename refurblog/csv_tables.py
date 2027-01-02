"""The columns of the six CSV files, and the ' in front of texts that a spreadsheet would change."""

import re
from dataclasses import dataclass

MOST_BYTES = 5_000_000
MOST_LINES = 20_000

# A spreadsheet calculates a text that starts like this.
_FORMULA = re.compile(r"'*[=+\-@]")
# It turns 12E5 into 1200000, and 1.5E10 into 15000000000.
_POWER = re.compile(r"'*[0-9]+(?:[.,][0-9]+)?[eE][+-]?[0-9]+")


@dataclass(frozen=True)
class Column:
    """One column of a file. The kind says how its cells are written and read."""

    name: str
    kind: str = "text"  # or serial, amount, rate, day, whole, pick, yes_no or ref
    needed: bool = False  # An import needs it in every line.
    ignored: bool = False  # It is only there to read, so an import does not look at it.


def _money(name: str, currency: str, rate: str, needed: bool = False) -> tuple[Column, ...]:
    """The three columns of an amount."""
    return Column(name, "amount", needed), Column(currency, "pick", needed), Column(rate, "rate")


_HOME = Column("Home currency", "pick")
_SUMS = Column("Cost", "amount", ignored=True), Column("Profit", "amount", ignored=True)

# A ref is a name for a line, which lines in the other files can point to.
TABLES: dict[str, tuple[Column, ...]] = {
    "lots": (
        Column("Ref", "ref", needed=True),
        Column("Name", needed=True),
        Column("Bought from"),
        Column("Bought on", "day", needed=True),
        *_money("Total price", "Currency", "Rate"),
        _HOME,
        Column("Note"),
        *_SUMS,
    ),
    "devices": (
        Column("Ref", "ref"),
        Column("Number"),
        Column("Type", "pick", needed=True),
        Column("Brand"),
        Column("Model", needed=True),
        Column("Serial number or IMEI", "serial"),
        Column("Status", "pick", needed=True),
        Column("Got on", "day"),
        Column("Condition", "pick"),
        Column("Grade", "pick"),
        Column("CPU"),
        Column("RAM GB", "whole"),
        Column("Drive type", "pick"),
        Column("Drive GB", "whole"),
        Column("Charger", "yes_no"),
        Column("Battery health", "whole"),
        Column("Battery now", "whole"),
        Column("Battery date", "day"),
        Column("Reminders", "yes_no"),
        Column("Lot", "ref"),
        *_money("Price", "Currency", "Rate"),
        Column("Bought on", "day"),
        *_money("Expected price", "Expected currency", "Expected rate"),
        *_money("Sold for", "Sold currency", "Sold rate"),
        Column("Sold on", "day"),
        _HOME,
        Column("Note"),
        Column("Lot name", ignored=True),
        *_SUMS,
    ),
    "costs": (
        Column("For", "ref"),
        Column("Kind", "pick", needed=True),
        *_money("Amount", "Currency", "Rate", needed=True),
        Column("Date", "day", needed=True),
        _HOME,
        Column("Note"),
        Column("For name", ignored=True),
    ),
    "parts": (
        Column("Ref", "ref"),
        Column("Name", needed=True),
        Column("Kind", "pick", needed=True),
        Column("Health", "pick", needed=True),
        Column("State", "pick", needed=True),
        Column("State date", "day", needed=True),
        Column("Device", "ref"),
        Column("Buyer told", "yes_no"),
        *_money("Price", "Currency", "Rate"),
        Column("Shop link"),
        *_money("Sold for", "Sold currency", "Sold rate"),
        _HOME,
        Column("Device name", ignored=True),
        Column("Worth now", "amount", ignored=True),
    ),
    "taken_out": (
        Column("Part", "ref", needed=True),
        Column("Device", "ref", needed=True),
        *_money("Price", "Currency", "Rate", needed=True),
        Column("Date", "day", needed=True),
        _HOME,
    ),
    "checks": (
        Column("Device", "ref", needed=True),
        Column("Item", "pick", needed=True),
        Column("Result", "pick", needed=True),
        Column("Date", "day"),
        Column("Note"),
    ),
}


def safe_text(text: str, serial: bool = False) -> str:
    """The text for a cell, with a ' in front if a spreadsheet would calculate or change it.

    A text that already starts with one can need another. Otherwise plain_text would take off its own.
    """
    is_changed = _FORMULA.match(text) or (serial and _is_like_a_number(text)) or plain_text(text) != text
    return f"'{text}" if is_changed else text


def plain_text(cell: str) -> str:
    """The text that safe_text made this cell from."""
    text = cell.removeprefix("'")
    return text if text != cell and (_FORMULA.match(text) or _is_like_a_number(text)) else cell


def _is_like_a_number(text: str) -> bool:
    """If a spreadsheet could read this as a number or a date, and drop its first zeros or its last digits."""
    return bool(text) and (not any(sign.isalpha() for sign in text) or bool(_POWER.fullmatch(text)))
