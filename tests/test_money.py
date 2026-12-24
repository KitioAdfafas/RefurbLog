import random
from fractions import Fraction

import pytest

from refurblog.models import CURRENCIES
from refurblog.money import (
    RATE_ONE,
    RATE_ORDER,
    SharesDoNotFit,
    fill_shares,
    home_shares,
    money_text,
    rate_pair,
    rate_text,
    read_money,
    read_rate,
    split_evenly,
    to_home,
)


@pytest.mark.parametrize(
    "text, cents",
    [
        ("120", 12000),
        ("120.5", 12050),
        ("120,50", 12050),
        ("0.05", 5),
        (" 0 ", 0),
        # Exactly three digits after a dot or comma are thousands, as in "7.380 denars".
        ("7.380", 738000),
        ("7,380", 738000),
        ("1 234,50", 123450),
        ("1\u00a0234", 123400),
        ("1\u202f234", 123400),
        ("1.234,56", 123456),
        ("1,234.56", 123456),
        ("1.234.567", 123456700),
        ("100000000", 10_000_000_000),
    ],
)
def test_amounts_are_read_the_way_people_write_them(text, cents):
    assert read_money(text) == cents


@pytest.mark.parametrize(
    "text",
    ["", " ", "abc", "-5", "1.2345", "0.123", "12.34.5", "1.234.56", "1,23,456", "1.234,567", "120 EUR", "1e3"]
    + [".5", "5.", "١٢", "100000000.01", "9" * 5000],
)
def test_unclear_amounts_are_refused(text):
    with pytest.raises(ValueError):
        read_money(text)


@pytest.mark.parametrize(
    "text, rate",
    [
        ("61.5", 61_500_000),
        ("61,5", 61_500_000),
        (" 61.500 ", 61_500_000),
        ("1", 1_000_000),
        ("0.853217", 853_217),
        ("1000000", 1_000_000_000_000),
    ],
)
def test_a_rate_never_has_thousands(text, rate):
    assert read_rate(text) == rate


@pytest.mark.parametrize(
    "text", ["", "0", "0.000000", "-1", "1.2345678", "1.000,5", "1 000", "1000001", "1000000.1", "x", "9" * 5000]
)
def test_wrong_rates_are_refused(text):
    with pytest.raises(ValueError):
        read_rate(text)


@pytest.mark.parametrize(
    "cents, currency, text",
    [
        (12000, "EUR", "120 EUR"),
        (3334, "EUR", "33.34 EUR"),
        (3350, "", "33.50"),
        (738000, "MKD", "7,380 MKD"),
        (123456705, "", "1,234,567.05"),
        (5, "USD", "0.05 USD"),
        (0, "EUR", "0 EUR"),
        (-3350, "EUR", "-33.50 EUR"),
    ],
)
def test_amounts_as_text(cents, currency, text):
    assert money_text(cents, currency) == text


@pytest.mark.parametrize(
    "rate, text", [(61_500_000, "61.5"), (1_000_000, "1"), (10_000_000, "10"), (853_217, "0.853217"), (1, "0.000001")]
)
def test_rates_as_text(rate, text):
    assert rate_text(rate) == text


def test_edit_reads_back_what_it_shows():
    numbers = random.Random(1)
    for _ in range(500):
        cents = numbers.randrange(10 ** numbers.randint(1, 10))
        rate = numbers.randint(1, 10 ** numbers.randint(1, 12))
        assert read_money(money_text(cents)) == cents
        assert read_rate(rate_text(rate)) == rate


def test_home_currency():
    assert to_home(12000, "EUR", 61_500_000, "MKD") == 738000
    assert to_home(738000, "MKD", 61_500_000, "EUR") == 12000
    assert to_home(10800, "USD", 1_080_000, "EUR") == 10000
    assert to_home(12345, "EUR", RATE_ONE, "EUR") == 12345


def test_a_rate_never_changes_the_home_currency():
    assert to_home(12345, "EUR", 61_500_000, "EUR") == 12345


def test_half_a_cent_goes_up():
    assert to_home(1, "EUR", 61_500_000, "MKD") == 62
    assert to_home(1, "EUR", 61_499_999, "MKD") == 61
    assert to_home(1, "MKD", 2_000_000, "EUR") == 1
    assert to_home(1, "MKD", 2_000_001, "EUR") == 0


def test_rates_are_typed_with_the_stronger_currency_first():
    assert rate_pair("MKD", "EUR") == rate_pair("EUR", "MKD") == ("EUR", "MKD")
    assert rate_pair("USD", "GBP") == ("GBP", "USD")
    assert sorted(RATE_ORDER) == sorted(CURRENCIES)
    # Another order would give every saved rate another meaning.
    assert RATE_ORDER == ("GBP", "EUR", "USD", "MKD")


def test_leftover_cents_go_to_the_last_device():
    assert split_evenly(12000, 4) == [3000, 3000, 3000, 3000]
    assert split_evenly(10001, 3) == [3333, 3333, 3335]
    assert split_evenly(2, 3) == [0, 0, 2]
    assert split_evenly(500, 1) == [500]


def test_empty_shares_split_what_is_left():
    assert fill_shares(12000, [None, None, None, None]) == [3000, 3000, 3000, 3000]
    assert fill_shares(12000, [4500, None, None, None]) == [4500, 2500, 2500, 2500]
    assert fill_shares(10000, [None, 0, None, None]) == [3333, 0, 3333, 3334]
    assert fill_shares(12000, [12000, None]) == [12000, 0]
    assert fill_shares(12000, [7000, 5000]) == [7000, 5000]


@pytest.mark.parametrize(
    "typed, left", [([4500, 4500], 3000), ([12001, None], -1), ([6000, 6001], -1), ([], 12000)]
)
def test_shares_that_do_not_add_up(typed, left):
    with pytest.raises(SharesDoNotFit) as problem:
        fill_shares(12000, typed)
    assert problem.value.left == left


def test_shares_also_add_up_in_the_home_currency():
    # Each share converted alone would give 6,150.01 for 100 EUR at 61.5, one too many.
    assert home_shares([3333, 3333, 3334], "EUR", 61_500_000, "MKD") == [204980, 204979, 205041]
    assert home_shares([3000, None, 0], "EUR", 61_500_000, "MKD") == [184500, None, 0]
    assert home_shares([3000, 4000], "EUR", RATE_ONE, "EUR") == [3000, 4000]


def test_home_shares_always_add_up_and_are_never_negative():
    numbers = random.Random(1)
    for _ in range(500):
        currency, home = numbers.choice(CURRENCIES), numbers.choice(CURRENCIES)
        rate = RATE_ONE if currency == home else numbers.randint(500_000, 90_000_000)
        total = numbers.randrange(10 ** numbers.randint(1, 8))
        shares = split_evenly(total, numbers.randint(1, 30))
        numbers.shuffle(shares)
        parts = home_shares(shares, currency, rate, home)
        assert sum(parts) == to_home(total, currency, rate, home)
        assert min(parts) >= 0

        one = Fraction(rate, RATE_ONE)
        if currency == home:
            one = Fraction(1)
        elif rate_pair(currency, home)[0] == home:
            one = 1 / one
        assert all(abs(part - share * one) <= 1 for part, share in zip(parts, shares, strict=True))
