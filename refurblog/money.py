"""Reads and shows amounts, splits them over devices, and turns them into the home currency.

Amounts are whole cents and rates are whole millionths. No step uses decimals that a computer
cannot store exactly.
"""

import re
from itertools import accumulate, pairwise

MOST_CENTS = 100_000_000_00
RATE_ONE = 1_000_000  # The rate 1, and the rate of the home currency.
MOST_RATE = 1_000_000 * RATE_ONE

# A rate says how much one of the earlier currency is worth in the later one, as in 1 EUR = 61.5 MKD.
# Saved rates only make sense in this order, so it must never change.
RATE_ORDER = ("GBP", "EUR", "USD", "MKD")

_PLAIN = re.compile(r"([0-9]+)(?:[.,]([0-9]{1,2}))?")
# Groups of three digits with the same sign between them. The cents then need the other sign.
_THOUSANDS = re.compile(
    r"([1-9][0-9]{0,2}([., \u00a0\u202f])[0-9]{3}(?:\2[0-9]{3})*)(?:(?!\2)[.,]([0-9]{1,2}))?"
)
_RATE = re.compile(r"([0-9]+)(?:[.,]([0-9]{1,6}))?")


class SharesDoNotFit(ValueError):
    """The typed shares do not add up to the total. `left` is what is missing, or below 0 if too much."""

    def __init__(self, left: int):
        super().__init__(f"{left} cents are left")
        self.left = left


def read_money(text: str) -> int:
    """The cents in a typed amount. "7.380" is seven thousand, "7.38" is seven and 38 cents."""
    text = text.strip()
    if match := _PLAIN.fullmatch(text):
        whole, part = match.groups()
    elif match := _THOUSANDS.fullmatch(text):
        whole, _, part = match.groups()
        whole = re.sub("[^0-9]", "", whole)
    else:
        raise ValueError("Not an amount")
    cents = int(whole) * 100 + int((part or "").ljust(2, "0"))
    if cents > MOST_CENTS:
        raise ValueError("The amount is too big")
    return cents


def read_rate(text: str) -> int:
    """The millionths in a typed rate. A dot or comma always starts the decimals here."""
    match = _RATE.fullmatch(text.strip())
    if not match:
        raise ValueError("Not a rate")
    whole, part = match.groups()
    rate = int(whole) * RATE_ONE + int((part or "").ljust(6, "0"))
    if not 0 < rate <= MOST_RATE:
        raise ValueError("The rate is too small or too big")
    return rate


def money_text(cents: int, currency: str = "") -> str:
    """An amount such as "7,380 MKD" or "33.34 EUR". Whole amounts have no decimals."""
    whole, part = divmod(abs(cents), 100)
    text = f"{'-' if cents < 0 else ''}{whole:,}" + (f".{part:02}" if part else "")
    return f"{text} {currency}".rstrip()


def signed_text(cents: int, currency: str = "") -> str:
    """A profit such as "+85 EUR", or a loss such as "-15 EUR"."""
    return ("+" if cents > 0 else "") + money_text(cents, currency)


def gain_text(cents: int, currency: str) -> str:
    """A profit inside a sentence, such as "profit of 85 EUR" or "loss of 15 EUR"."""
    return f"{'loss' if cents < 0 else 'profit'} of {money_text(abs(cents), currency)}"


def rate_text(rate: int) -> str:
    """A rate such as "61.5"."""
    whole, part = divmod(rate, RATE_ONE)
    return f"{whole}.{part:06}".rstrip("0").rstrip(".")


def rate_pair(currency: str, home: str) -> tuple[str, str]:
    """The currencies in the order a rate is typed: ("EUR", "MKD") for "1 EUR = 61.5 MKD"."""
    first, second = sorted((currency, home), key=RATE_ORDER.index)
    return first, second


def to_home(cents: int, currency: str, rate: int, home: str) -> int:
    """An amount in the home currency. Half a cent goes up."""
    if currency == home:
        return cents
    if rate_pair(currency, home)[0] == currency:
        top, bottom = cents * rate, RATE_ONE
    else:
        top, bottom = cents * RATE_ONE, rate
    return (2 * top + bottom) // (2 * bottom)


def split_evenly(cents: int, count: int) -> list[int]:
    """The same share for everyone. Leftover cents go to the last one."""
    share, left = divmod(cents, count)
    return [share] * (count - 1) + [share + left]


def is_even(total: int, shares: list[int]) -> bool:
    """If these are the shares of an even split. The leftover cents can be at any place."""
    return sorted(shares) == sorted(split_evenly(total, len(shares)))


def fill_shares(total: int, typed: list[int | None]) -> list[int]:
    """The typed shares, with what is left of the total split evenly over the empty ones."""
    left = total - sum(share for share in typed if share is not None)
    empty = typed.count(None)
    if left < 0 or (left and not empty):
        raise SharesDoNotFit(left)
    filled = iter(split_evenly(left, empty) if empty else [])
    return [next(filled) if share is None else share for share in typed]


def home_shares(shares: list[int | None], currency: str, rate: int, home: str) -> list[int | None]:
    """The shares in the home currency, which add up to the converted total.

    Rounding each share alone could be a few cents off for the whole lot. So this converts the
    running sum after each share, and a share is the step from one sum to the next.
    """
    sums = accumulate((share or 0 for share in shares), initial=0)
    steps = pairwise(to_home(cents, currency, rate, home) for cents in sums)
    return [None if share is None else after - before for share, (before, after) in zip(shares, steps)]
