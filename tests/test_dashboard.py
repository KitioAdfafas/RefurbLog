import html
import re
from datetime import date

import pytest
from conftest import add_cost, add_device, add_lot, add_part, change_status, first_start, sell, words
from test_part_sales import bought, sell_part, stocked, to_pile
from test_parts import lists, plain, step

from refurblog.models import PICK_STATUSES
from refurblog.money import to_home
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


# With parts


def whole_bar(client, address="/"):
    """The label, the link and the width of every part of the bar, also of the stock. They have to fill it."""
    drawn = re.findall(
        r'<a class="part ([^"]*)" href="([^"]*)" tabindex="-1">\s*<title>([^<]*)</title>\s*<svg x="([\d.]+)%" width="([\d.]+)%"',
        block(client, address), re.S,
    )
    assert len(drawn) == block(client, address).count("<a ")
    end = 0
    for *_, x, width in drawn:
        assert hundredths(x) == end and hundredths(width) > 0
        end += hundredths(width)
    assert end == (10000 if drawn else 0)
    return [(classes, html.unescape(label), html.unescape(href), width) for classes, href, label, _, width in drawn]


@pytest.fixture
def with_parts(owner):
    """The lot of 4 laptops for 35 EUR each. The Old Acer is for parts, and gave an SSD and RAM to two others.

    One SSD was sold, RAM for 20 EUR is in stock, and a battery is still to order.
    """
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    for part_id, name, price, device in ((1, "SSD", "15", "1"), (2, "RAM", "10", "2")):
        add_part(owner, name=name, where="installed", device="4")
        stocked(owner, part_id, price, device=device)
    to_pile(owner)
    change_status(owner, 2, status="ready")
    sell_part(owner, bought(owner, "20", name="SSD 128 GB"), price="30")
    bought(owner, "20")
    add_part(owner, price="35", device="1")
    return owner


def test_dashboard_with_parts(with_parts):
    assert numbers(with_parts) == (
        "Tied up 150 EUR 130 in devices, 20 in parts Unsold 3 devices unsold 1 ready to sell "
        "Profit in December +10 EUR 0 devices, 1 part sold To order 1 part 35 EUR planned"
    )
    assert " style=" not in with_parts.get("/").text


def test_planned_part_without_a_price_is_named(owner):
    add_part(owner, name="Screen")
    add_device(owner)
    for more, text in (
        ({}, "1 part 1 without a price"),
        ({"price": "35"}, "2 parts 35 EUR planned, 1 without a price"),
        ({"device": "1"}, "3 parts 35 EUR planned, 2 without a price"),
    ):
        if more:
            add_part(owner, **more)
        assert numbers(owner).endswith(f"To order {text}")
        # The shopping list says the same.
        assert list(lists(owner)) == [f"To order {re.sub('^[0-9]+ parts? ', '', text)}"]


def test_stock_is_the_last_part_of_the_bar(with_parts):
    assert whole_bar(with_parts) == [
        ("status-ready", 'Aspire 3 17", 45 EUR, Ready', "/?device=2#device-2", "30.00"),
        ("status-arrived", 'Dell 14", 50 EUR, Arrived', "/?device=1#device-1", "33.33"),
        ("status-arrived open", "Latitude E5430, 35 EUR, Arrived", "/?device=3#device-3", "23.33"),
        ("stock", "Parts in stock, 20 EUR", "/parts", "13.34"),
    ]
    assert re.findall(r"<text[^>]*>([^<]*)</text>", block(with_parts))[-2:] == ["Parts", "20"]
    # It stays there in every view, and has its own gray.
    assert whole_bar(with_parts, "/?group=status&sort=price&q=dell")[-1][1:3] == ("Parts in stock, 20 EUR", "/parts")
    assert re.search(r"\.part\.stock \{\s*--fill: #D3DCE4;", with_parts.get("/static/app.css").text)


def test_part_on_its_way_to_the_stock_is_in_the_bar(owner):
    add_device(owner, price="60", currency="EUR")
    add_part(owner, where="ordered", price="40", device="1")
    assert [label for _, label, *_ in whole_bar(owner)] == ['Dell 14", 100 EUR, Arrived']
    # The one for the Dell is on its way, but not to the stock.
    add_part(owner, where="here", price="5")
    assert whole_bar(owner)[-1][1] == "Parts in stock, 5 EUR"
    add_part(owner, where="ordered", price="20")
    assert "Tied up 125 EUR 100 in devices, 25 in parts" in numbers(owner)
    assert whole_bar(owner)[-1] == ("stock", "Parts in stock or on the way, 25 EUR", "/parts", "20.00")


def test_bar_with_a_device_below_zero(owner):
    for model, price in (("Old Acer", "35"), ("Aspire", "60")):
        add_device(owner, model=model, price=price, currency="EUR")
    add_part(owner, name="SSD", where="installed", device="1")
    stocked(owner, price="40")
    # The Acer cost 5 EUR less than its SSD was worth, so only 55 are left in the two devices.
    assert "Tied up 95 EUR 55 in devices, 40 in parts Unsold 2 devices" in numbers(owner)
    assert [(label, width) for _, label, _, width in whole_bar(owner)] == [
        ("Aspire, 60 EUR, Arrived", "60.00"), ("Parts in stock, 40 EUR", "40.00"),
    ]


def test_devices_whose_parts_were_worth_more_than_they_cost(owner):
    add_device(owner, model="Old Acer")
    add_part(owner, name="SSD", where="installed", device="1")
    stocked(owner, price="40")
    assert "Tied up 0 EUR 0 in devices, 40 in parts 1 device has no price yet Unsold 1 device" in numbers(owner)
    assert numbers(owner).endswith(
        "The parts you took out were worth 40 EUR more than you spent on your devices so far."
    )
    add_cost(owner, price="35")
    change_status(owner, 1, status="kept")
    add_device(owner, model="Latitude", price="35", currency="EUR")
    add_part(owner, name="RAM", where="installed", device="2")
    stocked(owner, 2, price="37.50")
    assert "Tied up 75 EUR 0 in devices, 77.50 in parts Unsold 1 device" in numbers(owner)
    assert numbers(owner).endswith("The parts you took out were worth 2.50 EUR more than your devices cost.")
    # Below 0 as a whole, there is nothing to split.
    for part_id in (1, 2):
        sell_part(owner, part_id, price="50")
    assert "Tied up 0 EUR Your parts brought in 2.50 EUR more than your devices cost. Unsold" in numbers(owner)
    assert "took out" not in numbers(owner)
    assert whole_bar(owner) == []


def test_profit_counts_sold_parts(example):
    sell_part(example, bought(example, "20"), price="25")
    assert "Profit in December +190 EUR 3 devices, 1 part sold" in numbers(example)
    sell_part(example, bought(example, "20"), price="12.50")
    assert "Profit in December +182.50 EUR 3 devices, 2 parts sold" in numbers(example)


def test_part_sold_in_another_month_is_not_named(example):
    sell_part(example, bought(example, "20"), price="25", sold_on="2026-11-30")
    assert "Profit in December +185 EUR 3 devices sold" in numbers(example)


def test_dashboard_without_parts_is_the_same(example):
    before = block(example)
    # Only the number of parts to order, as it always was.
    assert re.findall(r"[^<>]*\bparts?\b[^<>]*", re.sub(r"<[^>]*>", "<>", before)) == ["0 parts"]
    assert "stock" not in before and "planned" not in before and [part["label"] for part in bar(example)] == [
        "Old Acer, 35 EUR, Arrived"
    ]
    # Parts that are in a device and cost nothing are not named either.
    add_part(example, name="Battery", where="installed", device="4", health="weak")
    assert block(example) == before


@pytest.mark.parametrize(("fields", "text", "parts_of_the_bar"), [
    ({"price": "35"}, "Tied up 0 EUR Unsold 0 devices unsold 0 ready to sell {profit} To order 1 part 35 EUR planned", []),
    ({}, "Tied up 0 EUR Unsold 0 devices unsold 0 ready to sell {profit} To order 1 part 1 without a price", []),
    ({"where": "here", "price": "20"}, (
        "Tied up 20 EUR 0 in devices, 20 in parts Unsold 0 devices unsold 0 ready to sell {profit} To order 0 parts"
    ), [("stock", "Parts in stock, 20 EUR", "/parts", "100.00")]),
    ({"where": "ordered", "price": "20"}, (
        "Tied up 20 EUR 0 in devices, 20 in parts Unsold 0 devices unsold 0 ready to sell {profit} To order 0 parts"
    ), [("stock", "Parts in stock or on the way, 20 EUR", "/parts", "100.00")]),
])
def test_numbers_with_only_parts(owner, fields, text, parts_of_the_bar):
    assert 'class="numbers' not in owner.get("/").text
    add_part(owner, **fields)
    assert numbers(owner) == text.format(profit="Profit in December 0 EUR 0 devices sold")
    assert whole_bar(owner) == parts_of_the_bar and ("<svg" in block(owner)) == bool(parts_of_the_bar)
    # There is no device in the For parts pile either.
    page = owner.get("/")
    assert "No devices yet." in words(page) and "No devices in the list." not in words(page)
    assert 'href="/devices/add">Add device</a>' in page.text


def test_only_a_sold_part(owner):
    sell_part(owner, bought(owner, "20"), price="30")
    assert "Profit in December +10 EUR 0 devices, 1 part sold" in numbers(owner)
    assert "Tied up 0 EUR Unsold" in numbers(owner) and "<svg" not in block(owner)


# The same numbers on every page


def cents(text):
    """An amount on a page as whole cents, such as 738050 for "7,380.50"."""
    whole, _, part = text.replace(",", "").partition(".")
    return int(whole + part.ljust(2, "0"))


def found(pattern, text):
    """What the pattern finds, or an empty text."""
    match = re.search(pattern, text)
    return match[1] if match else ""


def rows_of(page):
    """The name and the amount of every line in a piece of the Money page."""
    rows = re.findall(r'<span class="what">([^<]*)</span>.*?<strong>([^<]*)</strong>', page, re.S)
    return [(html.unescape(name), amount) for name, amount in rows]


def compare_tied_up(client):
    """The amount, how it is split, the hints, and every device and the stock."""
    home, page = numbers(client).split("Tied up ")[1], client.get("/money").text.split('class="card tied-up"')[1]
    money = plain(page).split("Tied up ")[1]
    for pattern in (
        r"^(\S+ \w+)", r"(\S+ in devices, \S+ in parts)", r"(Your parts brought in .*? cost\.)",
        r"(The parts you took out were worth .*? (?:cost|so far)\.)",
    ):
        assert found(pattern, home) == found(pattern, money), pattern
    assert found(r"Unsold (\d+)", home) == found(r"(\d+|No) unsold device", money).replace("No", "0")
    assert found(r"(\d+) devices? ha(?:s|ve) no price", home) == found(r"(\d+) without a price", money)
    # The bar leaves out what is 0. The lot page only has its own devices.
    in_bar = [re.match(r"(.*?), (\S+) (?:EUR|MKD)", label).groups() for _, label, *_ in whole_bar(client)]
    assert sorted(in_bar) == sorted((name, amount) for name, amount in rows_of(page) if amount not in ("", "0"))
    lot = client.get("/lots/1").text
    in_lot = re.findall(r'<strong>([^<]*)</strong>\s*<span class="amount"><span class="unseen">Cost </span>([^<]*)<', lot)
    assert len(in_lot) == lot.count(">Cost </span>")
    assert {(html.unescape(name), amount) for name, amount in in_lot} <= set(rows_of(page))


def compare_profit(client):
    """The profit of December, and how many devices and parts were sold in it."""
    _, *december = client.get("/money").text.split("<h2>December 2026</h2>")
    month = re.split("General costs|Thrown away parts|</section>", december[0])[0] if december else ""
    assert found(r"Profit in December (\S+)", numbers(client)) == (found(r"Profit (\S+)", plain(month)) or "0")
    devices, parts = month.count('href="/devices/'), month.count('href="/parts/')
    text = f"{devices} device{'s' if devices != 1 else ''}"
    if parts:
        text += f", {parts} part{'s' if parts != 1 else ''}"
    assert f" {text} sold To order" in numbers(client)


def compare_pages(client):
    """Check that the pages say the same. Returns what is tied up, the profit, and the three amounts of the lot."""
    compare_tied_up(client)
    compare_profit(client)
    home, lot = numbers(client), words(client.get("/lots/1"))
    [to_order] = [title for title in lists(client) if title.startswith("To order")]
    planned = found(r"To order \d+ parts? ?(.*?)(?: The parts you took out|$)", home)
    assert planned == to_order.removeprefix("To order").strip()
    # Below 0, the page shows 0 and says how much is missing.
    tied_up = cents(found(r"Tied up (\S+)", home)) - cents(found(r"brought in (\S+)", home) or "0")
    return (
        tied_up, cents(found(r"Profit in December \+?(\S+)", home)),
        cents(found(r"Paid (\S+)", lot)), cents(found(r"Got back (\S+)", lot)),
        cents(found(r"Profit so far \+?(\S+)", lot) or "0"),
    )


@pytest.mark.parametrize("currency", ["EUR", "MKD"])
def test_every_page_has_the_same_numbers(client, currency):
    """All of it belongs to one lot, except for parts in stock that never were in its devices.

    So the lot is always ahead by its profit minus what is still tied up in it.
    """
    first_start(client, currency=currency)
    euros = {} if currency == "EUR" else {"currency": "EUR", "rate": "61.4949", "rate_for": "EUR"}

    def check(tied_up, profit, outside="0"):
        seen_tied_up, seen_profit, paid, got_back, lot_profit = compare_pages(client)
        other = to_home(cents(outside), "EUR", 61_494_900, currency)
        assert got_back - paid == lot_profit - (seen_tied_up - other)
        assert seen_profit == lot_profit
        if currency == "EUR":
            assert (seen_tied_up, seen_profit) == (cents(tied_up), cents(profit))

    add_lot(client, **{"price": "100.01"} | euros)
    add_cost(client, "/lots/1", price="20", **euros)
    check("120.01", "0")
    # The Acer cost 30.01, so it is below 0 now.
    add_part(client, name="SSD", where="installed", device="4")
    stocked(client, 1, "33.33", **euros)
    check("120.01", "0")
    add_part(client, name="RAM", where="installed", device="3")
    stocked(client, 2, "17.77", device="1", **euros)
    check("120.01", "0")
    add_part(client, name="Screen", where="ordered", price="25", **euros)
    check("145.01", "0", outside="25")
    add_part(client, where="ordered", price="35", device="2", **euros)
    add_part(client, name="Fan", price="12.50", **euros)
    add_part(client, name="Keyboard", device="3")
    check("180.01", "0", outside="25")
    sell_part(client, 1, "40", **euros)
    check("146.68", "6.67", outside="25")
    sell(client, 1, price="120", **euros)
    check("98.91", "78.90", outside="25")
    # The battery on its way to the Aspire is not in the profit, and goes to stock.
    sell(client, 2, price="100", **euros)
    check("68.91", "148.90", outside="60")
    sell(client, 3, price="70", **euros)
    check("56.68", "206.67", outside="60")
    assert "The parts you took out were worth" in numbers(client)
    # Only the Acer is left, for less than nothing.
    for part_id in (3, 4):
        assert step(client, "cancel", part_id, lost="0").status_code == 302
    check("-3.32", "206.67")
    assert "Tied up 0 " in numbers(client) and "Your parts brought in" in numbers(client)
    # Devices without a price count with what is known.
    for model in ("Unknown", "Only costs"):
        add_device(client, model=model)
    add_cost(client, "/devices/6", price="50", **euros)
    bought(client, "10", **euros)
    assert "2 devices have no price yet" in numbers(client)
    compare_pages(client)
