import html
import re
from datetime import timedelta

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    change_status,
    count_devices,
    first_start,
    read_form,
    sell,
    words,
)
from sqlalchemy import select

from refurblog.cost_store import add_cost as save_cost
from refurblog.cost_store import delete_cost
from refurblog.database import get_db
from refurblog.device_store import delete_device, today
from refurblog.lot_store import delete_lot
from refurblog.models import Cost
from refurblog.money import signed_text

# rate_for is hidden in the page and says which currency the rate was typed for.
DOLLARS = {"currency": "USD", "rate": "56.9", "rate_for": "USD"}


@pytest.fixture
def device(owner):
    """A device for 30 EUR."""
    add_device(owner, price="30", currency="EUR")
    return owner


@pytest.fixture
def lot(owner):
    """The 4 laptops for 120 EUR."""
    add_lot(owner)
    return owner


def costs(app):
    """Every saved cost, without its form key."""
    with app.app_context():
        return [
            {column.name: getattr(cost, column.name) for column in Cost.__table__.columns if column.name != "form_key"}
            for cost in get_db().scalars(select(Cost).order_by(Cost.id))
        ]


def lines(client, address="/devices/1"):
    """The text of every line of costs on a page."""
    found = re.search(r'<ul class="costs.*?</ul>', client.get(address).text, re.S)
    rows = re.findall(r"<li>(.*?)</li>", found[0], re.S) if found else []
    return [" ".join(re.sub(r"<[^>]*>", " ", row).split()) for row in rows]


def links(client, address):
    """Where the lines of costs on a page lead."""
    found = re.search(r'<ul class="costs.*?</ul>', client.get(address).text, re.S)[0]
    return re.findall(r'href="([^"]*)"', found)


# Adding


def test_add_a_cost_to_a_device(app, device):
    answer = add_cost(device, price="5")
    assert (answer.status_code, answer.location) == (302, "/devices/1")
    [cost] = costs(app)
    assert cost == {
        "id": 1, "kind": "shipping", "amount_cents": 500, "currency": "EUR", "rate": 1_000_000,
        "spent_on": today(), "note": "", "device_id": 1, "lot_id": None,
    }
    assert "Break-even price 35 EUR" in words(device.get("/devices/1"))
    assert lines(device) == ["Price 30", "Shipping 5"]


def test_add_a_cost_to_a_lot(app, lot):
    answer = add_cost(lot, "/lots/1", price="20")
    assert (answer.status_code, answer.location) == (302, "/lots/1")
    assert [(cost["device_id"], cost["lot_id"]) for cost in costs(app)] == [(None, 1)]
    for number in range(1, 5):
        assert "Break-even price 35 EUR" in words(lot.get(f"/devices/{number}"))
        assert lines(lot, f"/devices/{number}") == ["Share of the lot 30", "Shipping, share 5"]


def test_new_cost_starts_with(device):
    fields = read_form(device, "/devices/1/costs/add")
    del fields["csrf_token"], fields["once"]
    assert fields == {"kind": "shipping", "price": "", "currency": "EUR", "spent_on": today().isoformat(), "note": ""}


def test_cost_pages_say_whose_cost_it_is(owner):
    add_lot(owner)
    assert "Add cost to Dell 14&#34;</h1>" in owner.get("/devices/1/costs/add").text
    page = owner.get("/lots/1/costs/add").text
    assert "Add cost to December laptops</h1>" in page and "Split evenly over 4 devices." in page
    assert "Split evenly" not in owner.get("/devices/1/costs/add").text
    add_lot(owner, models=["Only one"])
    assert "Split evenly" not in owner.get("/lots/2/costs/add").text


@pytest.mark.parametrize(("fields", "message"), [
    ({"price": ""}, "Type an amount, such as 120 or 120.50."),
    ({"price": "abc"}, "Type an amount, such as 120 or 120.50."),
    ({"price": "0"}, "Type an amount above 0."),
    ({"price": "0,00"}, "Type an amount above 0."),
    ({"currency": "MKD"}, "Type the rate, such as 61.5."),
    ({"currency": "XXX"}, "Pick a currency."),
    ({"spent_on": "1999-12-31"}, "The date must be between 1 January 2000 and tomorrow."),
    ({"spent_on": (today() + timedelta(days=2)).isoformat()}, "The date must be between 1 January 2000 and tomorrow."),
    ({"spent_on": ""}, "Type the date you paid it."),
    ({"kind": "rent"}, "Pick what it was for."),
    ({"kind": ""}, "Pick what it was for."),
    ({"note": "x" * 201}, "Use at most 200 characters."),
])
@pytest.mark.parametrize("owner_page", ["/devices/1", "/lots/1"])
def test_cost_mistakes(app, lot, owner_page, fields, message):
    answer = add_cost(lot, owner_page, **{"price": "5", "note": "Keep me"} | fields)
    assert answer.status_code == 422 and message in answer.text
    assert "Not saved yet." in answer.text and ("Keep me" in answer.text or "note" in fields)
    assert costs(app) == []


@pytest.mark.parametrize(("name", "text"), [
    ("kind", "rent"), ("price", ""), ("price", "0"), ("currency", "XXX"), ("spent_on", ""), ("note", "x" * 201),
])
def test_message_is_beside_its_field(device, name, text):
    page = add_cost(device, **{name: text}).text
    assert f'id="{name}-error"' in page and re.search(rf'id="{name}"[^>]*aria-invalid="true"', page)


def test_save_tapped_twice_adds_one_cost(app, device):
    form = read_form(device, "/devices/1/costs/add") | {"price": "5"}
    first, second = (device.post("/devices/1/costs/add", data=form) for _ in range(2))
    assert first.location == second.location == "/devices/1"
    assert len(costs(app)) == 1
    # The same cost once more, on a page of its own, is a second cost.
    add_cost(device, price="5")
    assert len(costs(app)) == 2


def test_cost_in_another_currency(app, client):
    first_start(client, currency="MKD")
    add_lot(client, currency="EUR", rate="61.5", rate_for="EUR")
    add_cost(client, "/lots/1", price="20", **DOLLARS)
    assert (costs(app)[0]["currency"], costs(app)[0]["rate"]) == ("USD", 56_900_000)
    assert "Break-even price 2,129.50 MKD" in words(client.get("/devices/1"))
    assert lines(client) == ["Share of the lot 1,845", "Shipping, share 284.50"]
    assert "20 USD (1,138 MKD)" in lines(client, "/lots/1")[0]
    # The rate field remembers it.
    assert 'value="56.9"' in client.get("/lots/rate?currency=USD").text


# The device and lot pages


def test_device_with_costs_but_no_price(owner):
    add_device(owner)
    add_cost(owner, price="5")
    page = words(owner.get("/devices/1"))
    assert "Costs so far 5 EUR" in page and "No price noted yet" in page
    assert "Break-even price" not in page
    assert 'href="/devices/1/edit">Add the price</a>' in owner.get("/devices/1").text


def test_device_with_nothing_noted(owner):
    add_device(owner)
    page = words(owner.get("/devices/1"))
    assert "No price noted yet" in page and "Add cost" in page
    assert "Costs so far" not in page and "Break-even price" not in page and lines(owner) == []


def test_price_of_a_device_in_a_lot_is_added_on_the_page_of_the_lot(owner):
    add_lot(owner, models=["First", "Second"], shares=["30", ""], mode="each", price="")
    assert 'href="/lots/1/edit">Add the price</a>' in owner.get("/devices/2").text
    assert "Add the price" not in owner.get("/devices/1").text


def test_free_device_breaks_even_at_nothing(owner):
    add_device(owner, price="0", currency="EUR")
    assert "Break-even price 0 EUR" in words(owner.get("/devices/1")) and lines(owner) == ["Price 0"]


def test_bars_are_as_wide_as_their_part_of_the_cost(lot):
    add_cost(lot, "/lots/1", price="20")
    assert re.findall(r'<rect width="([^"]*)"', lot.get("/devices/1").text) == ["86%", "14%"]


def test_mistake_in_the_status_box_still_shows_the_costs(device):
    add_cost(device, price="5")
    answer = change_status(device, 1, status="nonsense")
    assert answer.status_code == 422 and "Break-even price 35 EUR" in words(answer)


def test_lines_lead_to_the_cost_or_the_lot(lot):
    add_cost(lot, "/devices/1")
    add_cost(lot, "/lots/1")
    assert links(lot, "/devices/1") == ["/lots/1", "/costs/1/edit"]
    assert links(lot, "/lots/1") == ["/costs/2/edit"]


def test_pages_lead_to_add_cost(lot):
    assert 'href="/devices/1/costs/add"' in lot.get("/devices/1").text
    assert 'href="/lots/1/costs/add"' in lot.get("/lots/1").text


def test_lot_page_lists_its_costs(lot):
    assert lines(lot, "/lots/1") == []
    add_cost(lot, "/lots/1", price="20", spent_on="2026-12-25", note="By van")
    add_cost(lot, "/lots/1", price="7", spent_on="2026-12-24", kind="fuel")
    assert lines(lot, "/lots/1") == ["Fuel 24 December 2026 7 EUR", "Shipping 25 December 2026 By van 20 EUR"]


def test_note_shows_as_typed(lot):
    add_cost(lot, "/devices/1", note="<b>Ad</b>")
    add_cost(lot, "/lots/1", note="<b>Van</b>")
    device, page = lot.get("/devices/1").text, lot.get("/lots/1").text
    assert "&lt;b&gt;Ad&lt;/b&gt;" in device and "&lt;b&gt;Van&lt;/b&gt;" in device and "<b>" not in device
    assert "&lt;b&gt;Van&lt;/b&gt;" in page and "<b>" not in page


# The payback of a lot


def lot_text(client):
    return words(client.get("/lots/1"))


def rows(client):
    """The text of every device on the page of the lot, without its number."""
    found = re.search(r'<ul class="in-lot">.*?</ul>', client.get("/lots/1").text, re.S)[0]
    texts = [" ".join(re.sub(r"<[^>]*>", " ", row).split()) for row in re.findall(r"<li>(.*?)</li>", found, re.S)]
    return [re.sub(r" \d{8}-\d\d", "", text).replace("&#34;", '"') for text in texts]


def test_payback_on_the_lot_page(lot):
    assert "Paid 120 EUR Got back 0 EUR 120 to go" in lot_text(lot) and "Profit so far" not in lot_text(lot)
    add_cost(lot, "/lots/1", price="20")
    sell(lot)
    assert "Paid 140 EUR Got back 120 EUR 20 to go Profit so far +85 EUR" in lot_text(lot)
    sell(lot, 2, price="100")
    sell(lot, 3, price="70")
    assert "Paid 140 EUR Got back 290 EUR 150 ahead Profit so far +185 EUR" in lot_text(lot)


def test_payback_that_is_exactly_even(lot):
    sell(lot)
    assert "Got back 120 EUR All paid back" in lot_text(lot)
    assert "to go" not in lot_text(lot) and "ahead" not in lot_text(lot)


def test_what_was_paid_for_a_lot(lot):
    add_cost(lot, "/lots/1", price="20", spent_on="2026-12-25")
    add_cost(lot, "/devices/1", price="5")
    add_cost(lot, "/devices/4", price="2.50")
    text = lot_text(lot)
    assert "Paid 147.50 EUR" in text
    assert "Lot price 120 EUR Shipping 25 December 2026 20 EUR Devices' own costs 7.50 EUR" in html.unescape(text)


def test_lot_page_shows_cost_and_profit_per_device(lot):
    add_cost(lot, "/lots/1", price="20")
    add_cost(lot, "/devices/3", price="5")
    sell(lot)
    sell(lot, 2, price="20")
    assert rows(lot) == [
        'Dell 14" Profit +85 Sold Cost 35, sold for 120',
        'Aspire 3 17" Profit -15 Sold Cost 35, sold for 20',
        "Latitude E5430 Cost 40 Arrived",
        "Old Acer Cost 35 Arrived",
    ]


def test_sold_for_exactly_its_cost_or_for_nothing(owner):
    add_lot(owner, models=["First", "Second"], shares=["30", "30"], price="60")
    sell(owner, price="30")
    sell(owner, 2, price="0")
    assert rows(owner) == ["First Profit 0 Sold Cost 30, sold for 30", "Second Profit -30 Sold Cost 30, sold for 0"]


def test_rows_of_a_lot_with_nothing_noted(owner):
    add_lot(owner, models=["First"], price="")
    assert rows(owner) == ["First Arrived"]


def test_lot_page_in_another_currency(client):
    first_start(client, currency="MKD")
    add_lot(client, currency="EUR", rate="61.5", rate_for="EUR")
    add_cost(client, "/lots/1", price="20", currency="EUR", rate="61.5", rate_for="EUR")
    sell(client, price="120", currency="EUR", rate="60", rate_for="EUR")
    text = lot_text(client)
    assert "Paid 8,610 MKD Got back 7,200 MKD 1,410 to go Profit so far +5,047.50 MKD" in text
    assert "Lot price 120 EUR (7,380 MKD)" in text and "20 EUR (1,230 MKD)" in text
    assert rows(client)[:2] == [
        'Dell 14" Profit +5,047.50 Sold Cost 2,152.50, sold for 7,200', 'Aspire 3 17" Cost 2,152.50 Arrived',
    ]


def test_payback_is_not_called_complete_while_a_price_is_missing(owner):
    add_lot(owner, models=["First", "Second"], shares=["30", ""], mode="each", price="")
    add_cost(owner, "/devices/2", price="5")
    sell(owner, price="35")
    text = lot_text(owner)
    assert "Paid 35 EUR Got back 35 EUR 1 device without a price" in text
    assert "All paid back" not in text and "to go" not in text
    assert rows(owner)[1] == "Second Cost 5 Arrived No price"


def test_lot_with_costs_but_no_price(owner):
    add_lot(owner, price="")
    add_cost(owner, "/lots/1", price="20")
    text = lot_text(owner)
    assert "Paid 20 EUR Got back 0 EUR No price noted" in text and "to go" not in text and "Lot price" not in text


def test_free_lot(owner):
    add_lot(owner, price="0")
    assert "Paid 0 EUR Got back 0 EUR" in lot_text(owner) and "Lot price 0 EUR" in lot_text(owner)


def test_kept_device_was_paid_for_too(lot):
    change_status(lot, 4, status="kept")
    assert "Paid 120 EUR" in lot_text(lot)


# Changing


@pytest.mark.parametrize("owner_page", ["/devices/1", "/lots/1"])
def test_edit_starts_with_what_is_saved(app, lot, owner_page):
    add_cost(lot, owner_page, kind="customs", price="1,234.56", spent_on="2026-12-20", note='The "border"', **DOLLARS)
    before = costs(app)
    fields = read_form(lot, "/costs/1/edit")
    del fields["csrf_token"]
    assert fields == {
        "kind": "customs", "price": "1,234.56", "currency": "USD", "rate": "56.9", "rate_for": "USD",
        "spent_on": "2026-12-20", "note": 'The "border"',
    }
    answer = lot.post("/costs/1/edit", data=read_form(lot, "/costs/1/edit"))
    assert (answer.status_code, answer.location) == (302, owner_page)
    assert costs(app) == before


def test_change_a_cost(app, device):
    add_cost(device)
    form = read_form(device, "/costs/1/edit") | {"price": "7.50", "kind": "fees", "note": "Ad"}
    assert device.post("/costs/1/edit", data=form).location == "/devices/1"
    assert lines(device) == ["Price 30", "Fees Ad 7.50"]
    assert len(costs(app)) == 1


def test_mistake_while_changing_a_cost(app, device):
    add_cost(device)
    before = costs(app)
    answer = device.post("/costs/1/edit", data=read_form(device, "/costs/1/edit") | {"price": "0", "note": "Keep me"})
    assert answer.status_code == 422 and "Type an amount above 0." in answer.text and "Keep me" in answer.text
    assert costs(app) == before


def test_general_cost_can_be_changed_and_deleted(app, owner):
    with app.app_context():
        save_cost(get_db(), {
            "kind": "supplies", "amount_cents": 2000, "currency": "EUR", "rate": 1_000_000, "spent_on": today(),
        }, "key")
    form = read_form(owner, "/costs/1/edit") | {"price": "21"}
    assert owner.post("/costs/1/edit", data=form).location == "/money"
    [cost] = costs(app)
    assert (cost["amount_cents"], cost["device_id"], cost["lot_id"]) == (2100, None, None)
    assert owner.post("/costs/1/delete", data=read_form(owner, "/costs/1/delete")).location == "/money"
    assert costs(app) == []


# Deleting


def delete_form(client):
    """The address and the fields of the button that deletes the first cost."""
    page = client.get("/costs/1/delete").text
    address = re.search(r'<form class="card form" method="post" action="([^"]*)"', page)[1]
    return address, read_form(client, "/costs/1/edit")["csrf_token"]


@pytest.mark.parametrize("owner_page", ["/devices/1", "/lots/1"])
def test_delete_a_cost_asks_first(app, lot, owner_page):
    add_cost(lot, owner_page, price="5", note="By van")
    assert 'href="/costs/1/delete"' in lot.get("/costs/1/edit").text
    page = lot.get("/costs/1/delete")
    assert "Shipping, 5 EUR" in words(page) and "By van" in words(page) and f'href="{owner_page}"' in page.text
    assert len(costs(app)) == 1
    address, token = delete_form(lot)
    # A double tap ends on the same page.
    for _ in range(2):
        assert lot.post(address, data={"csrf_token": token}).location == owner_page
    assert costs(app) == []


def test_delete_pages_say_what_happens_to_costs(owner):
    add_lot(owner, models=["First", "Second"])
    device, lot = "/devices/1/delete", "/lots/1/delete"
    assert "costs" not in words(owner.get(device)) and "costs" not in words(owner.get(lot))
    add_cost(owner, "/devices/1", price="5")
    assert "Its own costs of 5 EUR are deleted too." in words(owner.get(device))
    assert "lot costs" not in words(owner.get(device)) + words(owner.get(lot))
    add_cost(owner, "/lots/1", price="20")
    assert "Its own costs of 5 EUR are deleted too." in words(owner.get(device))
    assert "Its share of the lot costs goes to the other device." in words(owner.get(device))
    assert "Each gets its share of the lot costs." in words(owner.get(lot))


def test_delete_page_mentions_even_the_smallest_cost(owner):
    add_device(owner)
    add_cost(owner, price="0.20", currency="MKD", rate="61.5", rate_for="MKD")
    assert "Its own costs of 0 EUR are deleted too." in words(owner.get("/devices/1/delete"))


def test_delete_pages_of_a_lot_with_one_device(owner):
    add_lot(owner, models=["Only one"])
    assert "so the lot is deleted too." in words(owner.get("/devices/1/delete"))
    add_cost(owner, "/lots/1", price="20")
    page = words(owner.get("/devices/1/delete"))
    assert "so the lot and its costs are deleted too." in page and "Its share of the lot costs" not in page
    assert "It gets the lot costs." in words(owner.get("/lots/1/delete"))


# Something gone, and the login


@pytest.mark.parametrize("address", [
    "/devices/9/costs/add", "/lots/9/costs/add", "/costs/9/edit", "/costs/9/delete",
    f"/devices/{2**63}/costs/add", f"/costs/{2**63}/edit",
])
def test_cost_pages_of_something_gone(owner, address):
    assert owner.get(address).status_code == 404


def test_owner_deleted_in_another_tab(app, lot):
    pages = {page: read_form(lot, f"{page}/costs/add") | {"price": "5"} for page in ("/devices/1", "/lots/1")}
    with app.app_context():
        delete_device(get_db(), 1)
        delete_lot(get_db(), 1)
    for page, form in pages.items():
        assert lot.post(f"{page}/costs/add", data=form).status_code == 404
    assert costs(app) == [] and count_devices(app) == 3


def test_cost_deleted_in_another_tab(app, device):
    add_cost(device)
    form = read_form(device, "/costs/1/edit")
    with app.app_context():
        delete_cost(get_db(), 1)
    assert device.post("/costs/1/edit", data=form).status_code == 404


@pytest.mark.parametrize("while_saving", [
    ("add_cost", None, "/devices/1/costs/add"), ("change_cost", False, "/costs/1/edit"),
])
def test_deleted_while_a_cost_is_being_saved(device, monkeypatch, while_saving):
    name, answer, address = while_saving
    add_cost(device)
    form = read_form(device, address) | {"price": "6"}
    monkeypatch.setattr(f"refurblog.costs.{name}", lambda *_, **__: answer)
    assert device.post(address, data=form).status_code == 404


def test_back_button_opens_a_fresh_form(device):
    add_cost(device)
    for address in ("/devices/1/costs/add", "/costs/1/edit"):
        assert device.get(address).headers["Cache-Control"] == "no-store"


def test_cost_pages_need_a_login(app, lot):
    add_cost(lot)
    stranger = app.test_client()
    for address in ("/devices/1/costs/add", "/lots/1/costs/add", "/costs/1/edit", "/costs/1/delete"):
        assert stranger.get(address).location.startswith("/login")
        assert stranger.post(address).status_code in (302, 400)
    assert len(costs(app)) == 1


def test_no_styles_the_browser_would_block(lot):
    add_cost(lot)
    add_cost(lot, "/lots/1")
    for address in ("/devices/1", "/lots/1", "/devices/1/costs/add", "/costs/1/edit", "/costs/1/delete"):
        assert " style=" not in lot.get(address).text


def test_signed_text(app):
    assert app.jinja_env.filters["signed_text"] is signed_text
    assert [signed_text(cents, "EUR") for cents in (8500, -1550, 0)] == ["+85 EUR", "-15.50 EUR", "0 EUR"]
    assert signed_text(8500) == "+85"
