import re

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    add_part,
    change_status,
    count_devices,
    fields_in,
    first_start,
    read_form,
    sell,
    words,
)
from markupsafe import escape
from sqlalchemy import event, func, select

from refurblog.cost_store import add_cost as save_cost
from refurblog.database import get_db
from refurblog.device_store import today
from refurblog.device_text import month_text
from refurblog.lot_store import LotDevice
from refurblog.lot_store import add_lot as save_lot
from refurblog.models import Cost
from refurblog.sale_store import sell_device

ADD = "/money/costs/add"


@pytest.fixture
def example(owner):
    """The lot of 4 laptops for 120 EUR and 20 EUR shipping. Three of them are sold."""
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    for device_id, price in ((1, "120"), (2, "100"), (3, "70")):
        sell(owner, device_id, price=price)
    return owner


def add_general(client, **fields):
    """Fill in the page to add a general cost and save. Returns the answer."""
    return add_cost(client, "/money", **{"spent_on": "2026-12-25"} | fields)


def parts(client):
    """The text of every month on the page, and of the part about what is tied up."""
    page = client.get("/money")
    assert page.status_code == 200
    found = re.findall(r'<section class="card (month|tied-up)".*?</section>', page.text, re.S)
    texts = re.finditer(r'<section class="card (?:month|tied-up)".*?</section>', page.text, re.S)
    plain = [" ".join(re.sub(r"<[^>]*>", " ", text[0]).split()).replace("&#34;", '"') for text in texts]
    return [text for kind, text in zip(found, plain) if kind == "month"], plain[found.index("tied-up")]


def part_step(client, page, part_id=1, **fields):
    """Fill in one of the pages of a part and send it."""
    address = f"/parts/{part_id}/{page}"
    assert client.post(address, data=read_form(client, address) | fields).status_code == 302


def count_costs(app):
    with app.app_context():
        return get_db().scalar(select(func.count()).select_from(Cost))


# Months


def test_months_on_the_money_page(example):
    add_general(example, price="20", note="thermal paste")
    months, _ = parts(example)
    assert months == [
        'December 2026 Profit +185 EUR Dell 14" +85 Aspire 3 17" +65 Latitude E5430 +35 '
        "General costs -20 EUR Supplies, thermal paste 20 Left +165 EUR"
    ]


def test_months_newest_first(owner):
    add_device(owner, price="30", currency="EUR", got_on="2026-10-01")
    sell(owner, sold_on="2026-11-30")
    add_general(owner, spent_on="2026-12-01")
    add_general(owner, spent_on="2025-12-31")
    months, _ = parts(owner)
    assert [month.split(" Profit")[0] for month in months] == ["December 2026", "November 2026", "December 2025"]


def test_month_without_general_costs(example):
    # What is left is the profit, so it is not said twice.
    [month], _ = parts(example)
    assert "Profit +185 EUR" in month and "General costs" not in month and "Left" not in month


def test_month_with_only_general_costs(owner):
    add_general(owner, price="20.50")
    [month], _ = parts(owner)
    assert month == "December 2026 Profit 0 EUR General costs -20.50 EUR Supplies 20.50 Left -20.50 EUR"


def test_loss(owner):
    add_device(owner, price="135", currency="EUR")
    sell(owner, price="120")
    [month], _ = parts(owner)
    assert 'Profit -15 EUR Dell 14" -15' in month


def test_empty_money_page(owner):
    page = words(owner.get("/money"))
    assert "No sales or general costs yet." in page and "Tied up 0 EUR No unsold devices" in page
    add_general(owner)
    assert "No sales or general costs yet." not in words(owner.get("/money"))


def test_costs_of_a_device_or_lot_are_not_general(owner):
    add_lot(owner)
    add_cost(owner, "/lots/1")
    add_cost(owner, "/devices/1")
    assert "No sales or general costs yet." in words(owner.get("/money"))


def test_money_page_in_another_currency(client):
    first_start(client, currency="MKD")
    add_general(client, price="20", currency="EUR", rate="61.5", rate_for="EUR")
    [month], _ = parts(client)
    assert "General costs -1,230 MKD Supplies 1,230 Left -1,230 MKD" in month


def test_months_lead_to_the_device_and_the_cost(example):
    add_general(example)
    page = example.get("/money").text.split('class="card month"')[1].split("</section>")[0]
    # The lot cost is the first one.
    assert re.findall(r'href="([^"]*)"', page) == ["/devices/1", "/devices/2", "/devices/3", "/costs/2/edit"]


@pytest.mark.parametrize("note", ['"><script>alert(1)</script>', "Паста", "x" * 200])
def test_note_shows_as_typed(owner, note):
    add_general(owner, note=note)
    assert f"Supplies, {escape(note)}</span>" in owner.get("/money").text


# Parts in a month


def test_loss_on_the_money_page(owner):
    now = month_text(today())
    add_device(owner, price="30", currency="EUR")
    sell(owner, price="80", sold_on=today().isoformat())
    before = parts(owner)[0]
    assert before == [f'{now} Profit +50 EUR Dell 14" +50']
    for name, price in (("Keyboard", "12"), ("Fan", "8")):
        add_part(owner, name=name, where="here", price=price)
    part_step(owner, "throw-away", 1)
    part_step(owner, "throw-away", 2)
    # The profit stays the same, and what is left gets lower.
    assert parts(owner)[0] == [
        f'{now} Profit +50 EUR Dell 14" +50 Thrown away parts -20 EUR Keyboard 12 Fan 8 Left +30 EUR'
    ]
    add_general(owner, price="5", spent_on=today().isoformat())
    assert parts(owner)[0] == [
        f'{now} Profit +50 EUR Dell 14" +50 General costs -5 EUR Supplies 5 '
        "Thrown away parts -20 EUR Keyboard 12 Fan 8 Left +25 EUR"
    ]


def test_month_with_only_a_loss(owner):
    add_part(owner, name="Keyboard", where="here", price="12.50")
    part_step(owner, "throw-away")
    assert parts(owner)[0] == [
        f"{month_text(today())} Profit 0 EUR Thrown away parts -12.50 EUR Keyboard 12.50 Left -12.50 EUR"
    ]
    assert "No sales or general costs yet." not in words(owner.get("/money"))


def test_lost_order_on_the_money_page(owner):
    add_part(owner, name="Screen", where="ordered", price="40")
    part_step(owner, "cancel", lost="10")
    assert parts(owner)[0] == [f"{month_text(today())} Profit 0 EUR Thrown away parts -10 EUR Screen 10 Left -10 EUR"]


def test_months_lead_to_the_parts(owner):
    for name in ("Sold", "Lost"):
        add_part(owner, name=name, where="here", price="12")
    part_step(owner, "sale", 1, price="20", sold_on=today().isoformat())
    part_step(owner, "throw-away", 2)
    page = owner.get("/money").text.split('class="card month"')[1].split("</section>")[0]
    assert re.findall(r'href="([^"]*)"', page) == ["/parts/1", "/parts/2"]


# Tied up


def test_stock_on_the_money_page(owner):
    add_device(owner, price="130", currency="EUR")
    assert parts(owner)[1] == 'Tied up 130 EUR 1 unsold device Dell 14" 130'
    add_part(owner, name="RAM", where="here", price="12")
    add_part(owner, name="Fan", where="here", price="8")
    assert parts(owner)[1] == (
        'Tied up 150 EUR 130 in devices, 20 in parts 1 unsold device Dell 14" 130 Parts in stock 20'
    )
    assert 'href="/parts"' in owner.get("/money").text.split('class="card tied-up"')[1].split("</section>")[0]


def test_only_parts_are_tied_up(owner):
    add_part(owner, where="here", price="20")
    assert parts(owner)[1] == "Tied up 20 EUR 0 in devices, 20 in parts No unsold devices Parts in stock 20"
    part_step(owner, "sale", price="25", sold_on=today().isoformat())
    assert parts(owner)[1] == "Tied up 0 EUR No unsold devices"


def test_part_on_its_way_to_the_stock_is_not_called_in_stock(owner):
    # Its price counts from the day it was ordered. One for a device is in the cost of that device.
    add_device(owner, price="30", currency="EUR")
    add_part(owner, where="ordered", price="35", device="1")
    add_part(owner, where="here", price="5")
    assert parts(owner)[1].endswith("65 in devices, 5 in parts 1 unsold device Dell 14\" 65 Parts in stock 5")
    add_part(owner, where="ordered", price="20")
    assert parts(owner)[1].endswith("Parts in stock or on the way 25")


def test_devices_whose_parts_were_worth_more_than_they_cost(owner):
    add_device(owner, model="Old Acer", price="35", currency="EUR")
    add_part(owner, name="SSD", kind="drive", where="installed", device="1")
    part_step(owner, "take-out", price="40")
    # Nobody has less than nothing tied up in devices, but the page says where the 5 EUR are.
    assert parts(owner)[1] == (
        "Tied up 35 EUR 0 in devices, 40 in parts "
        "The parts you took out were worth 5 EUR more than your devices cost. "
        "1 unsold device Old Acer 0 Parts in stock 40"
    )
    part_step(owner, "sale", price="50", sold_on=today().isoformat())
    assert parts(owner)[1] == (
        "Tied up 0 EUR Your parts brought in 5 EUR more than your devices cost. 1 unsold device Old Acer 0"
    )


def test_tied_up_lists_the_unsold_devices(example):
    _, tied_up = parts(example)
    assert tied_up == "Tied up 35 EUR 1 unsold device Old Acer 35"
    add_device(example, model="Pixel 6a", price="65", currency="EUR")
    _, tied_up = parts(example)
    assert tied_up == "Tied up 100 EUR 2 unsold devices Pixel 6a 65 Old Acer 35"
    assert 'href="/devices/4"' in example.get("/money").text


def test_tied_up_leaves_out_kept_devices(owner):
    add_device(owner, price="30", currency="EUR")
    change_status(owner, 1, status="kept")
    assert parts(owner)[1] == "Tied up 0 EUR No unsold devices"


def test_tied_up_says_which_prices_are_missing(owner):
    add_device(owner, model="Known", price="30", currency="EUR")
    add_device(owner, model="Unknown")
    add_device(owner, model="Only costs")
    add_cost(owner, "/devices/3", price="5")
    assert parts(owner)[1] == (
        "Tied up 35 EUR 3 unsold devices, 2 without a price Only costs No price 5 Unknown No price Known 30"
    )
    for device_id in (2, 3):
        change_status(owner, device_id, status="kept")
    assert parts(owner)[1] == "Tied up 30 EUR 1 unsold device Known 30"


def test_free_device_costs_nothing(owner):
    add_device(owner, price="0", currency="EUR")
    assert parts(owner)[1] == 'Tied up 0 EUR 1 unsold device Dell 14" 0'


def test_parts_of_a_device_without_a_price(owner):
    # Nobody knows what it cost, so the page only compares with what was spent.
    add_device(owner, model="Old Acer")
    add_part(owner, name="SSD", kind="drive", where="installed", device="1")
    part_step(owner, "take-out", price="15")
    assert parts(owner)[1] == (
        "Tied up 0 EUR 0 in devices, 15 in parts "
        "The parts you took out were worth 15 EUR more than you spent on your devices so far. "
        "1 unsold device, 1 without a price Old Acer No price 0 Parts in stock 15"
    )


# General costs


def test_general_cost_starts_with_supplies(app, owner):
    fields = read_form(owner, ADD)
    del fields["csrf_token"], fields["once"]
    assert fields == {"kind": "supplies", "price": "", "currency": "EUR", "spent_on": today().isoformat(), "note": ""}
    assert "Add general cost</h1>" in owner.get(ADD).text
    assert f'href="{ADD}"' in owner.get("/money").text

    answer = add_general(owner)
    assert (answer.status_code, answer.location) == (302, "/money")
    assert "Edit general cost</h1>" in owner.get("/costs/1/edit").text
    form = read_form(owner, "/costs/1/edit") | {"price": "21"}
    assert owner.post("/costs/1/edit", data=form).location == "/money"
    assert "General costs -21 EUR" in parts(owner)[0][0]

    page = owner.get("/costs/1/delete")
    assert "Delete this general cost?" in page.text and 'href="/money">Keep it</a>' in page.text
    # A double tap ends on the same page.
    for _ in range(2):
        assert owner.post("/costs/1/delete", data=fields_in(page, "/costs/1/delete")).location == "/money"
    assert count_costs(app) == 0


def test_mistake_in_a_general_cost(app, owner):
    answer = add_general(owner, price="", kind="fees", note="Keep me")
    assert answer.status_code == 422 and "Type an amount, such as 120 or 120.50." in answer.text
    typed = fields_in(answer, ADD)
    assert (typed["kind"], typed["note"], typed["spent_on"]) == ("fees", "Keep me", "2026-12-25")
    assert "Add general cost</h1>" in answer.text and count_costs(app) == 0


def test_general_cost_tapped_twice_is_saved_once(app, owner):
    form = read_form(owner, ADD) | {"price": "20"}
    assert [owner.post(ADD, data=form).location for _ in range(2)] == ["/money", "/money"]
    assert count_costs(app) == 1


def test_back_button_opens_a_fresh_form(owner):
    assert owner.get(ADD).headers["Cache-Control"] == "no-store"


def test_general_cost_changes_no_device(example):
    before = words(example.get("/devices/1")), words(example.get("/lots/1"))
    add_general(example, price="1000")
    assert (words(example.get("/devices/1")), words(example.get("/lots/1"))) == before
    assert parts(example)[1].startswith("Tied up 35 EUR")


# The way there


def current(client, address):
    """The links that say they are the page you are on: once in the header and once in the menu."""
    return re.findall(r'<a href="([^"]*)" aria-current="page">', client.get(address).text)


def test_header_shows_where_you_are(owner):
    assert current(owner, "/") == ["/", "/"]  # Without devices, the menu is another one.
    add_device(owner)
    assert current(owner, "/") == ["/", "/"]
    assert current(owner, "/money") == ["/money", "/money"]
    assert current(owner, "/devices/1") == current(owner, "/nothing/here") == []


@pytest.mark.parametrize("address", ["/", "/money", "/devices/1", "/nothing/here"])
def test_every_page_leads_to_devices_and_money(owner, address):
    add_device(owner)
    page = owner.get(address).text
    header, rest = page.split("</header>")
    menu = rest.split('<div id="menu"')[1].split("</div>")[0]
    for part in (header, menu):
        assert re.findall(r'<a href="([^"]*)"[^>]*>(Devices|Money)</a>', part) == [("/", "Devices"), ("/money", "Money")]


def test_no_links_without_a_login(app, owner):
    stranger = app.test_client()
    assert "/money" not in stranger.get("/login").text
    for address in ("/money", ADD):
        assert stranger.get(address).location.startswith("/login")
    assert stranger.post(ADD).status_code in (302, 400) and count_costs(app) == 0


def test_no_styles_the_browser_would_block(example):
    add_general(example)
    for address in ("/money", ADD):
        page = example.get(address)
        assert page.status_code == 200 and " style=" not in page.text


# Speed


def test_money_page_asks_the_database_only_a_few_times(app, owner):
    euros = {"currency": "EUR", "rate": 1_000_000}
    with app.app_context():
        db = get_db()
        for lot in range(20):
            values = {"name": f"Lot {lot}", "bought_on": today(), "total_cents": 10000, **euros}
            rows = [LotDevice(None, 1000, model=f"Laptop {row}") for row in range(10)]
            lot_id = save_lot(db, values, rows, "arrived", today(), f"key-{lot}")
            cost = {"kind": "shipping", "amount_cents": 500, "spent_on": today(), **euros}
            save_cost(db, cost, f"lot-{lot}", lot_id=lot_id)
            save_cost(db, cost, f"device-{lot}", device_id=10 * lot + 1)
            save_cost(db, cost, f"general-{lot}")
            sale = {"sold_cents": 5000, "sold_currency": "EUR", "sold_rate": 1_000_000, "sold_on": today()}
            sell_device(db, 10 * lot + 2, sale)
        engine = db.get_bind()
    assert count_devices(app) == 200
    asked = []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    [month], tied_up = parts(owner)
    assert month.count("Laptop") == 20 and tied_up.count("Laptop") == 180
    assert len(asked) <= 8, asked
