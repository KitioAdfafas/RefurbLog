import re
from datetime import date

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    add_part,
    change_status,
    fields_in,
    first_start,
    read_form,
    read_token,
    sell,
    words,
)
from test_device_parts import cost_lines, moves, places, undo_sale
from test_money_page import parts as money
from test_parts import CHANGED, NO_AMOUNT, cost, lists, saved_parts, step

from refurblog.device_store import today
from refurblog.device_text import day_text, month_text

DELL, ACER = "5", "4"
CAME, SOLD_ON = "2026-12-25", "2026-12-26"
UNDO_FIRST = "Undo its sale first."


@pytest.fixture(autouse=True)
def december(monkeypatch):
    """The dashboard shows the month of these sales."""
    monkeypatch.setattr("refurblog.pages.today", lambda: date(2026, 12, 27))


@pytest.fixture
def shop(owner):
    """A lot of 4 laptops for 35 EUR each, and a Pixel for 60 EUR. Part 1 is the SSD of the Old Acer."""
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    add_device(owner, model="Pixel 6a", price="60", currency="EUR")
    add_part(owner, name="SSD", kind="drive", where="installed", device=ACER)
    return owner


def stocked(client, part_id=1, price="15", **fields):
    """Take a part out and into stock."""
    answer = step(client, "take-out", part_id, price=price, **{"taken_on": CAME} | fields)
    assert answer.status_code == 302


def bought(client, price="20", **fields):
    """Buy RAM for stock. Returns its id."""
    add_part(client, **{"name": "RAM", "kind": "ram", "where": "here", "price": price} | fields)
    return saved_parts(client.application)[-1]["id"]


def sell_part(client, part_id=1, price="25", sold_on=SOLD_ON, **fields):
    answer = step(client, "sale", part_id, price=price, sold_on=sold_on, **fields)
    assert (answer.status_code, answer.location) == (302, f"/parts/{part_id}")


def throw_away(client, part_id=1):
    """Open the page, throw the part away, and return what the page said."""
    said = words(client.get(f"/parts/{part_id}/throw-away"))
    answer = step(client, "throw-away", part_id)
    assert (answer.status_code, answer.location) == (302, f"/parts/{part_id}")
    return said


def to_pile(client, device_id=4):
    address = f"/devices/{device_id}/for-parts"
    assert client.post(address, data=read_form(client, address)).status_code == 302


def profit(client, device_id):
    """What the page of a sold device says about its profit."""
    return re.search(r"Profit (\S+) EUR", words(client.get(f"/devices/{device_id}")))[1]


def dashboard_profit(client):
    return re.search(r"Profit in December (\S+) EUR", words(client.get("/")))[1]


def tied_up(client):
    return re.match(r"Tied up (\S+) EUR", money(client)[1])[1]


def every_page(client, part_id):
    """The text of every page with a number that a part can change.

    Without the date since when it is in stock, because an undone sale brings it back today.
    """
    addresses = ["/", "/money", "/parts", "/lots/1", f"/parts/{part_id}", *(f"/devices/{n}" for n in range(1, 6))]
    return {address: re.sub(r"Since \d+ \w+ \d{4}", "", words(client.get(address))) for address in addresses}


def buttons(client, part_id=1):
    return re.findall(r'class="button[^>]*>([^<]*)<', client.get(f"/parts/{part_id}").text.split("<main>")[1])


# Selling


def test_sell_a_part(app, shop):
    stocked(shop)
    assert buttons(shop) == ["Put in", "Sell", "Throw away", "Edit", "Delete"]
    sell_part(shop)
    assert places(app) == [("sold", None)]
    page = words(shop.get("/parts/1"))
    assert "Sold for 25 EUR on 26 December 2026" in page and "Profit +10 EUR" in page and "Since" not in page
    assert buttons(shop) == ["Change sale", "Undo sale", "Edit", "Delete"]
    assert money(shop)[0] == ["December 2026 Profit +10 EUR SSD, part +10"]
    assert dashboard_profit(shop) == "+10"
    # What it was taken out for stays off the Acer, and it is not in stock any more.
    assert cost(shop, 4) == "20 EUR" and not any(title.startswith("In stock") for title in lists(shop))
    assert tied_up(shop) == "185"


def test_sell_a_bought_part_with_a_loss(shop):
    ram = bought(shop)
    before = tied_up(shop)
    sell_part(shop, ram, price="12.50")
    assert "Profit -7.50 EUR" in words(shop.get(f"/parts/{ram}"))
    assert money(shop)[0] == ["December 2026 Profit -7.50 EUR RAM, part -7.50"]
    assert (before, tied_up(shop)) == ("220", "200")


def test_parts_and_devices_sold_in_the_same_month(shop):
    stocked(shop)
    sell_part(shop)
    sell(shop, 1, price="120")
    assert money(shop)[0] == ['December 2026 Profit +95 EUR Dell 14" +85 SSD, part +10']
    assert dashboard_profit(shop) == "+95"


def test_sell_page_starts_with(shop):
    stocked(shop)
    form = read_form(shop, "/parts/1/sale")
    assert (form["price"], form["currency"], form["sold_on"]) == ("", "EUR", today().isoformat())
    page = words(shop.get("/parts/1/sale"))
    assert "Sell SSD" in page and "Break-even price: 15 EUR" in page
    sell_part(shop)
    form = read_form(shop, "/parts/1/sale")
    assert (form["price"], form["currency"], form["sold_on"]) == ("25", "EUR", SOLD_ON)
    assert "Change sale of SSD" in words(shop.get("/parts/1/sale"))


@pytest.mark.parametrize(("fields", "message"), [
    ({"price": ""}, NO_AMOUNT),
    ({"price": "ten"}, NO_AMOUNT),
    ({"currency": "MKD"}, "Type the rate, such as 61.5."),
    ({"sold_on": ""}, "Type the date you sold it."),
    ({"sold_on": "2099-01-01"}, "The date must be between 1 January 2000 and tomorrow."),
    ({"sold_on": "2026-12-24"}, "This is before the date you took it out of Old Acer."),
])
def test_mistakes_in_a_sale(app, shop, fields, message):
    stocked(shop)
    before = saved_parts(app)
    typed = {"price": "25", "sold_on": SOLD_ON} | fields
    answer = step(shop, "sale", **typed)
    assert answer.status_code == 422 and message in words(answer) and saved_parts(app) == before
    # What was typed is still there.
    again = fields_in(answer, "/parts/1/sale")
    assert {name: again[name] for name in typed} == typed


def test_part_sold_on_the_day_it_was_taken_out(app, shop):
    stocked(shop)
    sell_part(shop, sold_on=CAME)
    assert saved_parts(app)[0]["state_on"] == date(2026, 12, 25)


def test_part_that_was_never_in_a_device_can_have_any_sale_date(app, shop):
    # The app only knows when you typed that it is here, and that can be later than the sale.
    sell_part(shop, bought(shop), sold_on="2026-11-03")
    assert saved_parts(app)[1]["state_on"] == date(2026, 11, 3)


def test_part_given_away_for_nothing(shop):
    stocked(shop)
    sell_part(shop, price="0")
    assert money(shop)[0] == ["December 2026 Profit -15 EUR SSD, part -15"]


# Changing and undoing a sale


def test_another_price_changes_the_profit_once(shop):
    stocked(shop)
    sell_part(shop)
    sell_part(shop, price="40")
    assert money(shop)[0] == ["December 2026 Profit +25 EUR SSD, part +25"]
    assert dashboard_profit(shop) == "+25"


def test_another_date_moves_the_profit_to_its_month(shop):
    ram = bought(shop)
    sell_part(shop, ram, price="30")
    assert dashboard_profit(shop) == "+10"
    sell_part(shop, ram, price="30", sold_on="2026-11-30")
    assert money(shop)[0] == ["November 2026 Profit +10 EUR RAM, part +10"]
    assert dashboard_profit(shop) == "0"
    # Both at once, and back over the end of a month.
    sell_part(shop, ram, price="35", sold_on="2026-12-01")
    assert money(shop)[0] == ["December 2026 Profit +15 EUR RAM, part +15"]
    assert dashboard_profit(shop) == "+15"


@pytest.mark.parametrize("which", ["taken out", "taken out of the pile", "taken out of a sold device", "bought", "free"])
def test_undoing_a_sale_puts_every_number_back(app, shop, which):
    part_id = 1
    if which == "taken out of the pile":
        to_pile(shop)
    if which.startswith("taken out"):
        stocked(shop)
    else:
        part_id = bought(shop, "20" if which == "bought" else "0")
    if which == "taken out of a sold device":
        sell(shop, 4, price="50")
    pages, rows = every_page(shop, part_id), saved_parts(app)
    sell_part(shop, part_id, price="1,500", currency="MKD", rate="61.5", rate_for="MKD")
    sell_part(shop, part_id, price="40", sold_on=CAME)
    sold = every_page(shop, part_id)
    assert all(sold[address] != pages[address] for address in ("/", "/money", "/parts", f"/parts/{part_id}"))
    step(shop, "sale/undo", part_id)
    assert every_page(shop, part_id) == pages
    assert saved_parts(app) == [row | {"state_on": today()} if row["id"] == part_id else row for row in rows]


def test_undo_asks_first(app, shop):
    stocked(shop)
    sell_part(shop)
    page = shop.get("/parts/1/sale/undo")
    text = words(page)
    assert "Undo the sale of SSD?" in text and "It was sold for 25 EUR on 26 December 2026." in text
    assert "Its profit of 10 EUR leaves December 2026. It goes back to stock." in text
    assert 'href="/parts/1">Keep it</a>' in page.text and places(app) == [("sold", None)]
    answer = step(shop, "sale/undo")
    assert (answer.status_code, answer.location) == (302, "/parts/1") and places(app) == [("in_stock", None)]


def test_undo_says_loss_and_both_currencies(client):
    first_start(client, currency="MKD")
    euros = {"currency": "EUR", "rate": "61.5", "rate_for": "EUR"}
    add_part(client, name="RAM", where="here", price="1000")
    sell_part(client, price="10", **euros)
    text = words(client.get("/parts/1/sale/undo"))
    assert "It was sold for 10 EUR (615 MKD) on" in text and "Its loss of 385 MKD leaves December 2026." in text


# Two currencies


def test_bought_in_one_currency_and_sold_in_another(app, shop):
    # 1 EUR is 1.25 USD and 61.5 MKD, so it cost 8 EUR and brought in 20.
    ram = bought(shop, "10", currency="USD", rate="1.25", rate_for="USD")
    assert "Break-even price: 8 EUR" in words(shop.get(f"/parts/{ram}/sale"))
    sell_part(shop, ram, price="1,230", currency="MKD", rate="61.5", rate_for="MKD")
    page = words(shop.get(f"/parts/{ram}"))
    assert "Sold for 1,230 MKD (20 EUR) on" in page and "Profit +12 EUR" in page and "10 USD (8 EUR)" in page
    # A new rate for either currency changes nothing any more.
    for currency, rate in (("USD", "2"), ("MKD", "30")):
        bought(shop, "0", currency=currency, rate=rate, rate_for=currency)
    assert money(shop)[0] == ["December 2026 Profit +12 EUR RAM, part +12"] and dashboard_profit(shop) == "+12"
    # Another price for the sale keeps the rate of that day.
    sell_part(shop, ram, price="615")
    assert saved_parts(app)[1]["sold_rate"] == 61_500_000
    assert money(shop)[0] == ["December 2026 Profit +2 EUR RAM, part +2"]


def test_taken_out_in_one_currency_and_sold_in_another(client):
    first_start(client, currency="MKD")
    add_device(client, price="2000", currency="MKD")
    add_part(client, name="SSD", kind="drive", where="installed", device="1")
    stocked(client, price="10", currency="EUR", rate="61.5", rate_for="EUR")
    sell_part(client, price="20", currency="USD", rate="50", rate_for="USD")
    assert money(client)[0] == ["December 2026 Profit +385 MKD SSD, part +385"]
    assert "1,385 MKD" in words(client.get("/devices/1"))
    step(client, "sale/undo")
    assert money(client)[0] == [] and "Parts in stock 615" in money(client)[1]


# What has to come first


def test_sell_page_of_a_part_inside(app, shop):
    page = shop.get("/parts/1/sale")
    assert "Take it out of Old Acer first." in words(page) and 'href="/parts/1/take-out"' in page.text
    assert "Sell" not in buttons(shop) and "<form" not in page.text.split("<main>")[1]
    answer = shop.post("/parts/1/sale", data={"csrf_token": read_token(page), "price": "25", "sold_on": SOLD_ON})
    assert answer.status_code == 409 and places(app) == [("installed", 4)]


def test_part_that_arrived_for_a_device_is_not_sold_from_there(app, shop):
    battery = bought(shop, "35", name="Battery", kind="battery", device="1")
    assert buttons(shop, battery) == ["Put in", "Throw away", "Cancelled or refunded", "Edit", "Delete"]
    page = shop.get(f"/parts/{battery}/sale")
    assert 'It is for Dell 14" and counts in its cost. Put it in and take it out first.' in words(page)
    assert f'href="/parts/{battery}/put-in"' in page.text and "<form" not in page.text.split("<main>")[1]
    form = {
        "csrf_token": read_token(page), "seen": read_form(shop, f"/parts/{battery}/put-in")["seen"],
        "price": "50", "currency": "EUR", "sold_on": SOLD_ON,
    }
    before = saved_parts(app)
    assert shop.post(f"/parts/{battery}/sale", data=form).status_code == 409 and saved_parts(app) == before
    # That way, undoing the sale puts every number back.
    step(shop, "put-in", battery)
    stocked(shop, battery, price="35")
    pages = every_page(shop, battery)
    sell_part(shop, battery, price="50")
    step(shop, "sale/undo", battery)
    assert every_page(shop, battery) == pages


@pytest.mark.parametrize("page", ["sale", "throw-away"])
def test_part_inside_a_sold_device(app, shop, page):
    old = read_form(shop, "/parts/1/throw-away")
    sell(shop, 4, price="50")
    before = profit(shop, 4)
    assert buttons(shop) == ["Edit", "Delete"]
    asked = shop.get(f"/parts/1/{page}")
    assert f"Old Acer is sold. {UNDO_FIRST}" in words(asked) and 'href="/devices/4"' in asked.text
    assert "<form" not in asked.text.split("<main>")[1]
    answer = shop.post(f"/parts/1/{page}", data=old | {"price": "25", "currency": "EUR", "sold_on": SOLD_ON})
    assert answer.status_code == 409 and places(app) == [("installed", 4)] and profit(shop, 4) == before
    undo_sale(shop, 4)
    assert buttons(shop) == ["Take out", "Throw away", "Edit", "Delete"]


@pytest.mark.parametrize(("page", "fields"), [
    ("sale", {"where": "to_order"}), ("sale", {"where": "ordered"}),
    ("throw-away", {"where": "to_order"}), ("throw-away", {"where": "ordered"}), ("sale/undo", {"where": "ordered"}),
])
def test_page_that_does_not_fit_leads_to_the_part(app, shop, page, fields):
    part_id = bought(shop, **fields)
    before = saved_parts(app)
    assert shop.get(f"/parts/{part_id}/{page}").location == f"/parts/{part_id}"
    form = {"csrf_token": read_token(shop.get("/parts/add")), "price": "25", "currency": "EUR", "sold_on": SOLD_ON}
    answer = shop.post(f"/parts/{part_id}/{page}", data=form)
    assert answer.status_code == 409 and CHANGED in answer.text and saved_parts(app) == before
    # It is the page of the part, and not a form that cannot work.
    assert not fields_in(answer, f"/parts/{part_id}/{page}")


def test_nothing_to_undo_for_a_part_in_stock(app, shop):
    # This is the same as a second tap on Undo sale: it is in stock already.
    ram = bought(shop)
    before = saved_parts(app)
    form = {"csrf_token": read_token(shop.get("/parts/add"))}
    for answer in (shop.get(f"/parts/{ram}/sale/undo"), shop.post(f"/parts/{ram}/sale/undo", data=form)):
        assert (answer.status_code, answer.location) == (302, f"/parts/{ram}")
    assert saved_parts(app) == before


def test_thrown_away_part_is_not_sold_or_thrown_away_again(app, shop):
    stocked(shop)
    throw_away(shop)
    assert buttons(shop) == ["Edit", "Delete"]
    for page in ("sale", "sale/undo", "throw-away"):
        assert shop.get(f"/parts/1/{page}").location == "/parts/1"


# A part of a device that is sold or in the pile


def test_sell_a_part_of_a_device_that_is_sold(shop):
    stocked(shop)
    sell(shop, 4, price="50")
    sell_part(shop)
    # The Acer cost 20 EUR without it.
    assert money(shop)[0] == ["December 2026 Profit +40 EUR Old Acer +30 SSD, part +10"]
    step(shop, "sale/undo")
    assert money(shop)[0] == ["December 2026 Profit +30 EUR Old Acer +30"]


def test_sell_a_part_of_a_device_in_the_pile(shop):
    to_pile(shop)
    stocked(shop)
    sell_part(shop)
    title, [row] = next((title, rows) for title, rows in lists(shop).items() if title.startswith("For parts"))
    assert (title, row) == ("For parts 20 EUR left", "Old Acer 20 EUR left Cost 35, took out SSD")
    assert money(shop)[0] == ["December 2026 Profit +10 EUR SSD, part +10"]


# Throwing away


def test_part_thrown_away_from_a_device(app, shop):
    part_id = bought(shop, "35", name="Battery", device="1")
    step(shop, "put-in", part_id)
    before = tied_up(shop)
    said = throw_away(shop, part_id)
    assert "Throw away Battery?" in said and 'Dell 14" keeps its cost of 35 EUR.' in said
    assert "This cannot be undone." in said and "loss" not in said and "go back" not in said
    assert places(app)[1] == ("thrown_away", 1)
    assert cost(shop, 1) == "70 EUR" and tied_up(shop) == before and money(shop)[0] == []
    assert 'Its cost stays with Dell 14"' in words(shop.get(f"/parts/{part_id}"))


def test_arrived_part_thrown_away(app, shop):
    part_id = bought(shop, "35", name="Battery", device="1")
    assert 'Dell 14" keeps its cost of 35 EUR.' in throw_away(shop, part_id)
    assert places(app)[1] == ("thrown_away", 1) and cost(shop, 1) == "70 EUR" and money(shop)[0] == []


def test_part_that_was_inside_thrown_away(app, shop):
    said = throw_away(shop)
    assert "The cost of Old Acer stays the same." in said and "EUR" not in said
    assert places(app) == [("thrown_away", 4)] and cost(shop, 4) == "35 EUR" and money(shop)[0] == []


def test_part_thrown_away_from_stock_goes_back(app, shop):
    stocked(shop)
    before = tied_up(shop)
    assert cost(shop, 4) == "20 EUR"
    said = throw_away(shop)
    assert "Its 15 EUR go back to Old Acer." in said and "profit" not in said and "loss" not in said
    assert places(app) == [("thrown_away", 4)] and cost(shop, 4) == "35 EUR"
    assert tied_up(shop) == before == "200" and money(shop)[0] == []


def test_it_goes_back_to_the_last_device(shop):
    step(shop, "take-out", price="15", device="1")
    stocked(shop, price="12", taken_on=today().isoformat())
    assert (cost(shop, 1), cost(shop, 4)) == ("38 EUR", "20 EUR")
    assert 'Its 12 EUR go back to Dell 14".' in throw_away(shop)
    assert (cost(shop, 1), cost(shop, 4)) == ("50 EUR", "20 EUR")


def test_bought_part_that_was_in_a_device_goes_back_there(shop):
    # It has been in the Dell, so it does not count as a loss, although it was bought for stock.
    ram = bought(shop)
    step(shop, "put-in", ram, device="1")
    stocked(shop, ram, price="15")
    assert cost(shop, 1) == "40 EUR"
    assert 'Its 15 EUR go back to Dell 14".' in throw_away(shop, ram)
    assert cost(shop, 1) == "55 EUR" and money(shop)[0] == []


def test_bought_part_thrown_away_from_stock_is_a_loss(app, shop):
    ram = bought(shop)
    now = month_text(today())
    said = throw_away(shop, ram)
    assert f"This is a loss of 20 EUR in {now}." in said and "go back" not in said and "keeps" not in said
    assert places(app)[1] == ("thrown_away", None) and tied_up(shop) == "200"
    assert money(shop)[0] == [f"{now} Profit 0 EUR Thrown away parts -20 EUR RAM 20 Left -20 EUR"]
    assert f"This is a loss of 20 EUR in {now}." in words(shop.get(f"/parts/{ram}"))


def test_free_part_thrown_away(app, shop):
    ram = bought(shop, "0")
    assert "It was free, so nothing is lost." in throw_away(shop, ram)
    assert places(app)[1] == ("thrown_away", None) and money(shop)[0] == []


def test_part_of_a_sold_device_thrown_away_from_stock(shop):
    stocked(shop)
    sell(shop, 4, price="50", sold_on="2026-12-25")
    assert profit(shop, 4) == "+30"
    said = throw_away(shop)
    assert "Its 15 EUR go back to Old Acer. The profit of Old Acer in December 2026 gets 15 EUR lower." in said
    assert profit(shop, 4) == "+15" and money(shop)[0] == ["December 2026 Profit +15 EUR Old Acer +15"]


def test_part_of_the_pile_thrown_away(shop):
    to_pile(shop)
    said = throw_away(shop)
    assert "The cost of Old Acer stays the same." in said
    assert lists(shop)["For parts 35 EUR left"] == ["Old Acer 35 EUR left Cost 35, nothing taken out yet"]


def test_part_of_the_pile_thrown_away_from_stock(shop):
    to_pile(shop)
    stocked(shop)
    before = tied_up(shop)
    assert "For parts 20 EUR left" in lists(shop)
    assert "Its 15 EUR go back to Old Acer." in throw_away(shop)
    assert lists(shop)["For parts 35 EUR left"] == ["Old Acer 35 EUR left Cost 35, nothing taken out yet"]
    # It leaves the stock, and cost left is in no other number.
    assert (before, tied_up(shop)) == ("180", "165") and money(shop)[0] == []


def test_part_of_a_sold_device_in_the_pile_thrown_away(shop):
    to_pile(shop)
    stocked(shop)
    sell(shop, 4, price="8", sold_on="2026-12-25")
    assert profit(shop, 4) == "-12"
    assert "The profit of Old Acer in December 2026 gets 15 EUR lower." in throw_away(shop)
    assert profit(shop, 4) == "-27"


def test_part_of_a_kept_device_thrown_away_from_stock(shop):
    stocked(shop)
    change_status(shop, 4, status="kept")
    before = tied_up(shop)
    assert "Its 15 EUR go back to Old Acer." in throw_away(shop)
    assert (before, tied_up(shop)) == ("180", "165") and money(shop)[0] == []


def test_thrown_away_in_another_currency(client):
    first_start(client, currency="MKD")
    euros = {"currency": "EUR", "rate": "61.5", "rate_for": "EUR"}
    add_device(client, price="2000", currency="MKD")
    add_part(client, name="SSD", kind="drive", where="installed", device="1")
    stocked(client, price="10", **euros)
    ram = bought(client, "20", **euros)
    assert 'Its 615 MKD go back to Dell 14".' in throw_away(client)
    assert cost(client, 1) == "2,000 MKD"
    now = month_text(today())
    assert f"This is a loss of 1,230 MKD in {now}." in throw_away(client, ram)
    assert money(client)[0] == [f"{now} Profit 0 MKD Thrown away parts -1,230 MKD RAM 1,230 Left -1,230 MKD"]


def test_the_page_names_the_month_that_gets_the_loss(app, shop, monkeypatch):
    # The page was open while a new month began.
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 11, 30))
    ram = bought(shop)
    old = read_form(shop, f"/parts/{ram}/throw-away")
    assert "in November 2026" in words(shop.get(f"/parts/{ram}/throw-away"))
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 12, 1))
    answer = shop.post(f"/parts/{ram}/throw-away", data=old)
    assert answer.status_code == 409 and "This is a loss of 20 EUR in December 2026." in words(answer)
    assert "A new month has begun. Check it again." in answer.text and CHANGED not in answer.text
    assert places(app)[1] == ("in_stock", None)
    again = fields_in(answer, f"/parts/{ram}/throw-away")
    assert shop.post(f"/parts/{ram}/throw-away", data=again).status_code == 302
    assert money(shop)[0][0].startswith("December 2026 Profit 0 EUR Thrown away parts -20 EUR")


def test_new_month_does_not_matter_if_a_device_has_the_cost(app, shop, monkeypatch):
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 11, 30))
    old = read_form(shop, "/parts/1/throw-away")
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 12, 1))
    assert shop.post("/parts/1/throw-away", data=old).status_code == 302
    assert places(app) == [("thrown_away", 4)] and saved_parts(app)[0]["state_on"] == date(2026, 12, 1)


def test_part_that_changed_before_a_new_month_began(shop, monkeypatch):
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 11, 30))
    ram = bought(shop)
    old = read_form(shop, f"/parts/{ram}/throw-away")
    step(shop, "edit", ram, price="25")
    monkeypatch.setattr("refurblog.parts.today", lambda: date(2026, 12, 1))
    answer = shop.post(f"/parts/{ram}/throw-away", data=old)
    assert answer.status_code == 409 and CHANGED in answer.text and "A new month" not in answer.text
    assert "This is a loss of 25 EUR in December 2026." in words(answer)


def test_throwing_away_can_be_left(app, shop):
    page = shop.get("/parts/1/throw-away")
    assert 'href="/parts/1">Keep it</a>' in page.text and places(app) == [("installed", 4)]


# Sent twice, or from an old tab


@pytest.mark.parametrize(("page", "state"), [
    ("sale", "sold"), ("sale/undo", "in_stock"), ("throw-away", "thrown_away"),
])
def test_step_tapped_twice_is_done_once(app, shop, page, state):
    stocked(shop)
    if page == "sale/undo":
        sell_part(shop)
    form = read_form(shop, f"/parts/1/{page}")
    if page == "sale":
        form |= {"price": "25", "sold_on": SOLD_ON}
    answers = [shop.post(f"/parts/1/{page}", data=form) for _ in range(2)]
    assert [(answer.status_code, answer.location) for answer in answers] == [(302, "/parts/1")] * 2
    assert places(app)[0][0] == state and len(moves(app)) == 1


def test_old_sale_page_does_not_change_a_newer_sale(app, shop):
    stocked(shop)
    sell_part(shop)
    old = {page: read_form(shop, f"/parts/1/{page}") for page in ("sale", "sale/undo")}
    sell_part(shop, price="40")
    for page, form in old.items():
        answer = shop.post(f"/parts/1/{page}", data=form | {"price": "30"})
        assert answer.status_code == 409 and "was changed in the meantime." in answer.text, page
        # Sending that page again does not get around it. Only opening it again does.
        if page == "sale":
            assert shop.post("/parts/1/sale", data=fields_in(answer, "/parts/1/sale")).status_code == 409
    assert saved_parts(app)[0]["sold_cents"] == 4000
    # The page to undo it shows the sale as it is now, to decide again.
    assert "Its profit of 25 EUR leaves" in words(answer)
    assert shop.post("/parts/1/sale/undo", data=fields_in(answer, "/parts/1/sale/undo")).status_code == 302


def test_old_sale_page_of_a_part_that_was_put_in(app, shop):
    stocked(shop)
    old = {page: read_form(shop, f"/parts/1/{page}") for page in ("sale", "throw-away")}
    step(shop, "put-in", device="1")
    answer = shop.post("/parts/1/sale", data=old["sale"] | {"price": "25", "sold_on": SOLD_ON})
    assert answer.status_code == 409 and CHANGED in answer.text and 'Take it out of Dell 14" first.' in words(answer)
    # Throwing it away would cost another device something now, so the page asks again.
    answer = shop.post("/parts/1/throw-away", data=old["throw-away"])
    assert answer.status_code == 409 and 'Dell 14" keeps its cost of 15 EUR.' in words(answer)
    assert places(app) == [("installed", 1)]


def test_old_page_after_the_sale_of_the_device_it_goes_back_to(app, shop):
    stocked(shop)
    old = read_form(shop, "/parts/1/throw-away")
    sell(shop, 4, price="50")
    answer = shop.post("/parts/1/throw-away", data=old)
    assert answer.status_code == 409 and "gets 15 EUR lower" in words(answer)
    assert places(app) == [("in_stock", None)] and profit(shop, 4) == "+30"


# An old profit never changes without a word


def test_pages_say_that_the_profit_of_a_sold_part_changes(shop):
    ram = bought(shop)
    assert "profit" not in words(shop.get(f"/parts/{ram}/edit"))
    sell_part(shop, ram)
    assert "This price counts in the profit of RAM in December 2026." in words(shop.get(f"/parts/{ram}/edit"))
    said = words(shop.get(f"/parts/{ram}/delete"))
    assert "Its sale and the profit of 5 EUR leave December 2026." in said
    step(shop, "edit", ram, price="22")
    assert money(shop)[0] == ["December 2026 Profit +3 EUR RAM, part +3"]
    step(shop, "delete", ram)
    assert money(shop)[0] == []


def test_price_of_a_move_of_a_sold_part(shop):
    step(shop, "take-out", price="15", device="1", taken_on=CAME)
    stocked(shop, price="12")
    assert "profit" not in words(shop.get("/moves/2/edit"))
    sell_part(shop)
    # Only what it was taken out for last is taken off its sale price.
    assert "profit" not in words(shop.get("/moves/1/edit"))
    assert "This price counts in the profit of SSD in December 2026." in words(shop.get("/moves/2/edit"))
    # What was paid for it first is not in that profit.
    assert "profit" not in words(shop.get("/parts/1/edit"))
    said = words(shop.get("/parts/1/delete"))
    assert 'Dell 14" then costs 3 EUR less, and Old Acer 15 EUR more.' in said
    assert "Its sale and the profit of 13 EUR leave December 2026." in said


@pytest.mark.parametrize("back", ["thrown away", "put in again"])
def test_price_of_a_move_back_into_the_same_device(shop, back):
    # It comes off the Acer and goes straight back on, so no profit changes with it.
    stocked(shop)
    if back == "put in again":
        step(shop, "put-in", device=ACER)
    sell(shop, 4, price="50")
    if back == "thrown away":
        throw_away(shop)
    assert "profit" not in words(shop.get("/moves/1/edit"))
    step_answer = shop.post("/moves/1/edit", data=read_form(shop, "/moves/1/edit") | {"price": "3"})
    assert step_answer.status_code == 302 and profit(shop, 4) == "+15"


def test_what_was_paid_first_is_not_in_the_profit_of_a_part_that_moved(shop):
    ram = bought(shop)
    step(shop, "put-in", ram, device="1")
    stocked(shop, ram, price="15")
    sell_part(shop, ram)
    assert "profit" not in words(shop.get(f"/parts/{ram}/edit"))
    step(shop, "edit", ram, price="22")
    # The Dell paid the 2 EUR more, and the sale earned the same.
    assert cost(shop, 1) == "42 EUR" and money(shop)[0] == ["December 2026 Profit +10 EUR RAM, part +10"]


def test_price_of_a_lost_part_says_so(shop):
    ram = bought(shop)
    throw_away(shop, ram)
    assert f"This price counts as a loss in {month_text(today())}." in words(shop.get(f"/parts/{ram}/edit"))
    stocked(shop)
    throw_away(shop)
    assert "loss" not in words(shop.get("/parts/1/edit"))


# The lot


def test_payback_of_the_lot_with_a_sold_part(shop):
    stocked(shop)
    before = words(shop.get("/lots/1"))
    assert "Got back 0 EUR" in before
    sell_part(shop)
    assert "Got back 25 EUR" in words(shop.get("/lots/1"))
    step(shop, "sale/undo")
    assert words(shop.get("/lots/1")) == before
    throw_away(shop)
    assert "Got back 0 EUR" in words(shop.get("/lots/1")) and "Paid 140 EUR" in words(shop.get("/lots/1"))


def test_lines_of_a_part_that_went_back(shop):
    stocked(shop)
    throw_away(shop)
    assert cost_lines(shop, 4)[-2:] == ["SSD, taken out -15", "SSD, thrown away 15"]


# The pages themselves


PAGES = ("/parts/1/sale", "/parts/1/sale/undo", "/parts/1/throw-away")


def test_page_that_does_not_exist(shop):
    for page in ("sale", "sale/undo", "throw-away"):
        for part_id in ("9", "99999999999999999999"):
            assert shop.get(f"/parts/{part_id}/{page}").status_code == 404


def test_part_that_was_deleted_in_the_meantime(shop):
    stocked(shop)
    forms = {page: read_form(shop, f"/parts/1/{page}") for page in ("sale", "throw-away")}
    sell_part(shop)
    forms["sale/undo"] = read_form(shop, "/parts/1/sale/undo")
    step(shop, "delete")
    for page, form in forms.items():
        answer = shop.post(f"/parts/1/{page}", data=form | {"price": "25", "sold_on": SOLD_ON})
        assert answer.status_code == 404, page


def test_pages_need_a_login_and_a_form(app, shop):
    stocked(shop)
    stranger = app.test_client()
    form = {"csrf_token": read_token(stranger.get("/login")), "price": "25", "currency": "EUR", "sold_on": SOLD_ON}
    before = saved_parts(app)
    for address in PAGES:
        assert stranger.get(address).location.startswith("/login")
        assert stranger.post(address, data=form).location.startswith("/login")
        assert shop.post(address).status_code == 400
    assert saved_parts(app) == before


@pytest.mark.parametrize("name", ['"><script>alert(1)</script>', "Паста", "x" * 200])
def test_names_show_as_typed(shop, name):
    add_device(shop, model=name, price="35", currency="EUR")
    add_part(shop, name=name, where="installed", device="6")
    stocked(shop, 2)
    pages = [shop.get(f"/parts/2/{page}").text for page in ("sale", "throw-away")]
    sell_part(shop, 2)
    pages += [shop.get(address).text for address in ("/parts/2/sale/undo", "/parts/2/delete", "/money", "/parts/2")]
    for page in pages:
        assert "<script>alert" not in page and "x" * 201 not in page
        assert " style=" not in page


def test_sale_page_is_not_kept_by_the_browser(shop):
    stocked(shop)
    assert shop.get("/parts/1/sale").headers["Cache-Control"] == "no-store"


def test_day_of_a_thrown_away_part(app, shop):
    throw_away(shop)
    assert saved_parts(app)[0]["state_on"] == today()
    assert f"Since {day_text(today())}" in words(shop.get("/parts/1"))
