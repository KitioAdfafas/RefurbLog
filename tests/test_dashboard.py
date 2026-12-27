import html
import re
from datetime import date

import pytest
from conftest import add_cost, add_device, add_lot, change_status, first_start, sell

from refurblog.models import PICK_STATUSES
from refurblog.sums import bar_parts


@pytest.fixture(autouse=True)
def december(monkeypatch):
    """The devices of these tests are sold on 25 December 2026."""
    monkeypatch.setattr("refurblog.pages.today", lambda: date(2026, 12, 27))


@pytest.fixture
def example(owner):
    """The lot of 4 laptops for 120 EUR and 20 EUR shipping. Three of them are sold."""
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    for device_id, price in ((1, "120"), (2, "100"), (3, "70")):
        sell(owner, device_id, price=price)
    return owner


def block(client, address="/"):
    page = client.get(address)
    assert page.status_code == 200
    [found] = re.findall(r'<section class="numbers[ "].*?</section>', page.text, re.S)
    return found


def numbers(client, address="/"):
    """The text of the block without the bar, as someone reads it."""
    without_bar = re.sub(r"<svg.*</svg>", "", block(client, address), flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", without_bar)).split())


def bar(client, address="/"):
    """Every part of the bar: the device it opens, its name for a screen reader, its start and its width."""
    found = re.findall(
        r'<a class="part status-(\w+)( open)?" href="([^"]*)" tabindex="-1">\s*<title>([^<]*)</title>\s*<svg x="([\d.]+)%" width="([\d.]+)%"',
        block(client, address), re.S,
    )
    assert len(found) == block(client, address).count("<a ")
    return [
        {"status": status, "open": bool(is_open), "href": html.unescape(href), "label": html.unescape(label), "x": x, "width": width}
        for status, is_open, href, label, x, width in found
    ]


def labels(client, address="/"):
    return [part["label"] for part in bar(client, address)]


def hundredths(percent):
    whole, part = percent.split(".")
    assert len(part) == 2
    return int(whole) * 100 + int(part)


# The numbers


def test_dashboard_of_the_example(example):
    assert numbers(example) == (
        "Tied up 35 EUR Unsold 1 device unsold 0 ready to sell "
        "Profit in December +185 EUR 3 devices sold To order 0 parts"
    )


def test_dashboard_before_a_sale(owner):
    add_lot(owner, status="listed")
    assert numbers(owner) == (
        "Tied up 120 EUR Unsold 4 devices unsold 4 ready to sell "
        "Profit in December 0 EUR 0 devices sold To order 0 parts"
    )


def test_one_device_sold_at_a_loss(owner):
    add_device(owner, price="135", currency="EUR")
    sell(owner, price="120")
    assert "Profit in December -15 EUR 1 device sold" in numbers(owner)


def test_dashboard_ignores_general_costs(example):
    before = numbers(example)
    add_cost(example, "/money", price="20", spent_on="2026-12-25")
    assert "+185 EUR" in before and numbers(example) == before


@pytest.mark.parametrize("address", ["/?q=dell", "/?q=nothing+like+this", "/?group=lot&sort=price", "/?device=1"])
def test_dashboard_ignores_the_search(example, address):
    assert numbers(example, address) == numbers(example)
    assert labels(example, address) == ["Old Acer, 35 EUR, Arrived"]


@pytest.mark.parametrize("day", [date(2027, 1, 1), date(2027, 12, 25)])
def test_profit_is_of_this_month(example, monkeypatch, day):
    monkeypatch.setattr("refurblog.pages.today", lambda: day)
    assert f"Profit in {day:%B} 0 EUR 0 devices sold" in numbers(example)
    assert "Tied up 35 EUR" in numbers(example)


def test_devices_without_a_price_are_mentioned(owner):
    add_device(owner, model="Known", price="30", currency="EUR")
    assert "no price" not in numbers(owner)
    add_device(owner, model="Unknown")
    assert "Tied up 30 EUR 1 device has no price yet Unsold 2 devices" in numbers(owner)
    add_device(owner, model="Only costs")
    add_cost(owner, "/devices/3", price="5")
    assert "Tied up 35 EUR 2 devices have no price yet Unsold 3 devices" in numbers(owner)


def test_dashboard_in_another_currency(client):
    first_start(client, currency="MKD")
    add_device(client, price="20", currency="EUR", rate="61.5", rate_for="EUR")
    assert "Tied up 1,230 MKD" in numbers(client) and labels(client) == ['Dell 14", 1,230 MKD, Arrived']


def test_no_numbers_without_devices(owner):
    page = owner.get("/").text
    # A list that is still open in another tab replaces its block with this.
    assert 'class="numbers' not in page and '<div id="numbers"></div>' in page


# The bar


def test_bar_has_one_part_per_unsold_device(owner):
    for model, price in (("A", "10"), ("B", "10"), ("C", "10"), ("Sold", "50"), ("Kept", "50")):
        add_device(owner, model=model, price=price, currency="EUR")
    sell(owner, 4)
    change_status(owner, 5, status="kept")
    parts = bar(owner)
    assert [(part["label"], part["href"]) for part in parts] == [
        ("C, 10 EUR, Arrived", "/?device=3#device-3"),
        ("B, 10 EUR, Arrived", "/?device=2#device-2"),
        ("A, 10 EUR, Arrived", "/?device=1#device-1"),
    ]
    assert [(part["x"], part["width"]) for part in parts] == [("0.00", "33.33"), ("33.33", "33.33"), ("66.66", "33.34")]


def test_parts_touch_and_fill_the_bar(owner):
    for price in ("7", "11", "13", "0.01", "900", "33.34", "1"):
        add_device(owner, price=price, currency="EUR")
    end = 0
    for part in bar(owner):
        assert hundredths(part["x"]) == end and hundredths(part["width"]) > 0
        end += hundredths(part["width"])
    assert end == 10000


@pytest.mark.parametrize(("amounts", "parts"), [
    ([], []),
    ([5], [(0, 10000)]),
    ([0, 0], [(0, 0), (0, 0)]),
    ([1, 1, 1], [(0, 3333), (3333, 3333), (6666, 3334)]),
    ([10_000_000_000, 1], [(0, 9999), (9999, 1)]),
    ([1, 0, 1], [(0, 5000), (5000, 0), (5000, 5000)]),
])
def test_bar_parts(amounts, parts):
    assert bar_parts(amounts) == parts


def test_many_equal_parts_are_equally_wide():
    widths = [width for _, width in bar_parts([700] * 3000)]
    assert sum(widths) == 10000 and set(widths) == {3, 4}


def test_order_of_the_bar(owner):
    """By color as in the design, nearest to a sale first. The biggest comes first in each color."""
    for status, price in (
        ("arrived", "40"), ("on_the_way", "95"), ("waiting", "35"), ("testing", "50"), ("waiting", "65"),
        ("testing", "70"), ("ready", "45"), ("listed", "110"), ("reserved", "20"), ("bought", "30"),
    ):
        add_device(owner, model="X", status=status, price=price, currency="EUR")
    assert labels(owner) == [
        "X, 110 EUR, Listed", "X, 45 EUR, Ready", "X, 20 EUR, Reserved", "X, 70 EUR, Testing", "X, 50 EUR, Testing",
        "X, 65 EUR, Waiting for parts", "X, 35 EUR, Waiting for parts",
        "X, 95 EUR, On the way", "X, 40 EUR, Arrived", "X, 30 EUR, Bought",
    ]
    assert [part["status"] for part in bar(owner)] == [
        "listed", "ready", "reserved", "testing", "testing", "waiting", "waiting", "on_the_way", "arrived", "bought",
    ]


@pytest.mark.parametrize("status", PICK_STATUSES)
def test_home_opens_with_every_status(owner, status):
    add_device(owner, price="30", currency="EUR", status=status)
    assert len(labels(owner)) == (0 if status == "kept" else 1)


def test_no_bar_when_nothing_is_tied_up(owner):
    add_device(owner, price="30", currency="EUR")
    assert "<svg" in block(owner)
    sell(owner)
    assert "Tied up 0 EUR Unsold 0 devices unsold" in numbers(owner) and "<svg" not in block(owner)


@pytest.mark.parametrize("fields", [{}, {"price": "0", "currency": "EUR"}])
def test_device_that_cost_nothing_has_no_part(owner, fields):
    add_device(owner, model="Free", **fields)
    assert "<svg" not in block(owner)
    add_device(owner, model="Paid", price="30", currency="EUR")
    assert labels(owner) == ["Paid, 30 EUR, Arrived"]
    assert "2 devices" in numbers(owner)


def test_open_device_is_raised(owner):
    for model in ("First", "Second"):
        add_device(owner, model=model, price="30", currency="EUR")
    assert [part["open"] for part in bar(owner, "/?device=1")] == [False, True]
    # On a PC the first device is open until another one is picked. On a phone none is.
    assert [part["open"] for part in bar(owner)] == [True, False]
    assert "unasked" in block(owner) and "unasked" not in block(owner, "/?device=1")
    assert [part["open"] for part in bar(owner, "/?device=2&q=first")] == [False, True]
    assert [part["open"] for part in bar(owner, "/?q=nothing+like+this")] == [False, False]


def test_part_opens_its_device_in_the_same_view(owner):
    add_device(owner, model="First", price="30", currency="EUR")
    # The search could leave the device out, so it ends.
    [part] = bar(owner, "/?group=status&sort=price&q=nothing+like+this")
    assert part["href"] == "/?device=1&group=status&sort=price#device-1"
    page = owner.get(part["href"].split("#")[0]).text
    assert 'id="device-1"' in page and 'aria-current="true"' in page


def test_bar_follows_the_view(owner):
    add_device(owner, price="30", currency="EUR")
    form = re.search(r'<form id="view"[^>]*>', owner.get("/").text)[0]
    assert 'hx-select-oob="#numbers"' in form


def test_text_only_where_the_amount_fits(owner):
    # A cut amount would look like another amount.
    add_device(owner, model="Wide", price="2345.55", currency="EUR")
    add_device(owner, model="Narrow", price="123.45", currency="EUR")
    drawn = re.findall(r"<text[^>]*>([^<]*)</text>", block(owner))
    assert drawn == ["Wide", "2,345.55"]
    assert labels(owner) == ["Wide, 2,345.55 EUR, Arrived", "Narrow, 123.45 EUR, Arrived"]


@pytest.mark.parametrize("model", ['"><script>alert(1)</script>', 'Лаптоп "ќ"', "x" * 200])
def test_name_shows_as_typed(owner, model):
    add_device(owner, model=model, price="30", currency="EUR")
    assert labels(owner) == [f"{model}, 30 EUR, Arrived"]
    assert "<script>" not in block(owner) and " style=" not in owner.get("/").text
