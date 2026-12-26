import re
from datetime import timedelta

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    change_status,
    edit,
    fields_in,
    first_start,
    read_form,
    read_token,
    saved,
    sell,
    submit,
    words,
)

from refurblog.database import get_db
from refurblog.device_store import SaleDoesNotFit, change_device, today
from refurblog.models import EXPECTED_COLUMNS, SALE_COLUMNS
from refurblog.sale_store import sell_device, undo_sale

# rate_for is hidden in the page and says which currency the rate was typed for.
DOLLARS = {"currency": "USD", "rate": "56.9", "rate_for": "USD"}
SALE = {"sold_cents": 12000, "sold_currency": "EUR", "sold_rate": 1_000_000}


@pytest.fixture
def device(owner):
    """A device that cost 35 EUR."""
    add_device(owner, price="35", currency="EUR")
    return owner


@pytest.fixture
def lot(owner):
    """A lot of 4 laptops, which cost 35 EUR each."""
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    return owner


def page_of(client, device_id=1):
    return words(client.get(f"/devices/{device_id}"))


def sale_of(app, device_id=1):
    device = saved(app, device_id)
    return device["status"], *(device[name] for name in SALE_COLUMNS)


def expect(client, device_id=1, **fields):
    """Fill in the page for the expected price and save. Returns the answer."""
    address = f"/devices/{device_id}/expected"
    return client.post(address, data=read_form(client, address) | {"price": "120"} | fields)


def undo(client, device_id=1, **fields):
    address = f"/devices/{device_id}/sale/undo"
    return client.post(address, data=read_form(client, address) | fields)


# Selling


def test_sell_a_device(app, lot):
    assert 'href="/devices/1/sale">Sell</a>' in lot.get("/devices/1").text
    answer = sell(lot)
    assert (answer.status_code, answer.location) == (302, "/devices/1")
    assert saved(app)["sold_on"].isoformat() == "2026-12-25"
    assert sale_of(app)[:4] == ("sold", 12000, "EUR", 1_000_000)
    page, text = lot.get("/devices/1").text, page_of(lot)
    assert "Sold for 120 EUR on 25 December 2026" in text and "Profit +85 EUR" in text
    assert "Break-even price 35 EUR" in text and "</i>Sold</p>" in page
    assert 'href="/devices/1/sale">Change sale</a>' in page and 'href="/devices/1/sale/undo">Undo sale</a>' in page
    assert "Change status" not in page and ">Sell<" not in page and "Expected" not in text
    # The others are still for sale.
    assert "Sold for" not in page_of(lot, 2) and ">Sell<" in lot.get("/devices/2").text


def test_new_sale_starts_with(device):
    fields = read_form(device, "/devices/1/sale")
    del fields["csrf_token"]
    assert fields == {"seen": "", "price": "", "currency": "EUR", "sold_on": today().isoformat()}
    page = device.get("/devices/1/sale")
    assert "Sell Dell 14&#34;</h1>" in page.text and "Break-even price: 35 EUR" in words(page)


def test_sale_at_a_loss_shows_a_minus(device):
    sell(device, price="20")
    assert "Profit -15 EUR" in page_of(device)


def test_sale_for_nothing(device):
    sell(device, price="0")
    assert "Sold for 0 EUR on" in page_of(device) and "Profit -35 EUR" in page_of(device)


def test_cost_after_the_sale_lowers_the_profit(device):
    sell(device)
    add_cost(device, price="5")
    assert "Profit +80 EUR" in page_of(device) and "Sold for 120 EUR" in page_of(device)


def test_kept_device_can_be_sold(app, device):
    change_status(device, 1, status="kept")
    assert ">Sell<" in device.get("/devices/1").text
    sell(device)
    assert sale_of(app)[0] == "sold"


def test_sale_in_another_currency(app, client):
    first_start(client, currency="MKD")
    add_device(client, price="1000", currency="MKD")
    sell(client, price="20", **DOLLARS)
    assert sale_of(app)[:4] == ("sold", 2000, "USD", 56_900_000)
    assert "Sold for 20 USD (1,138 MKD) on 25 December 2026" in page_of(client)
    assert "Profit +138 MKD" in page_of(client)
    # The rate field remembers it.
    assert 'value="56.9"' in client.get("/lots/rate?currency=USD").text


def test_change_a_sale(app, device):
    sell(device, price="1,234.56", **DOLLARS)
    before = sale_of(app)
    fields = read_form(device, "/devices/1/sale")
    del fields["csrf_token"], fields["seen"]
    assert fields == {
        "price": "1,234.56", "currency": "USD", "rate": "56.9", "rate_for": "USD", "sold_on": "2026-12-25",
    }
    assert "Change sale of Dell 14&#34;</h1>" in device.get("/devices/1/sale").text
    device.post("/devices/1/sale", data=read_form(device, "/devices/1/sale"))
    assert sale_of(app) == before
    assert sell(device, price="110", currency="EUR", sold_on="2026-12-24").location == "/devices/1"
    assert "Sold for 110 EUR on 24 December 2026" in page_of(device) and "Profit +75 EUR" in page_of(device)


@pytest.mark.parametrize(("name", "text", "message"), [
    ("price", "", "Type an amount, such as 120 or 120.50."),
    ("price", "abc", "Type an amount, such as 120 or 120.50."),
    ("price", "-5", "Type an amount, such as 120 or 120.50."),
    ("currency", "XXX", "Pick a currency."),
    ("currency", "MKD", "Type the rate, such as 61.5."),
    ("sold_on", "", "Type the date you sold it."),
    ("sold_on", "2026-12-23", "This is before the date you got it."),
    ("sold_on", (today() + timedelta(days=2)).isoformat(), "The date must be between 1 January 2000 and tomorrow."),
])
@pytest.mark.parametrize("already_sold", [False, True])
def test_sale_mistakes(app, device, already_sold, name, text, message):
    if already_sold:
        sell(device)
    before = saved(app)
    answer = sell(device, **{"price": "77", name: text})
    assert answer.status_code == 422 and message in answer.text and "Not saved yet." in answer.text
    # What was typed is still there.
    assert name == "price" or 'value="77"' in answer.text
    assert name == "sold_on" or 'value="2026-12-25"' in answer.text
    if text != "MKD":  # That message is beside the rate.
        assert re.search(rf'id="{name}"[^>]*aria-invalid="true"', answer.text)
    assert saved(app) == before


def test_sold_on_the_day_it_came(app, device):
    assert sell(device, sold_on="2026-12-24").status_code == 302
    assert sale_of(app)[0] == "sold"


def stopped(client, answer, message, link):
    """If the page says why this device cannot be sold, instead of showing the form."""
    return message in words(answer) and link in answer.text and 'name="sold_on"' not in answer.text


def test_no_sale_without_a_price(app, owner):
    add_device(owner)
    add_lot(owner, models=["No price"], mode="each", price="")
    before = saved(app)
    message = "Type what you paid for it first, or 0 if it was free."
    assert stopped(owner, owner.get("/devices/1/sale"), message, 'href="/devices/1/edit"')
    assert stopped(owner, owner.get("/devices/2/sale"), message, 'href="/lots/1/edit"')
    # A form from before the price was removed.
    form = {"csrf_token": read_token(owner.get("/devices/1/edit")), "price": "120", "currency": "EUR", "sold_on": "2026-12-25"}
    answer = owner.post("/devices/1/sale", data=form)
    assert answer.status_code == 422 and stopped(owner, answer, message, 'href="/devices/1/edit"')
    assert saved(app) == before


def test_no_sale_before_it_arrives(app, owner):
    add_device(owner, status="on_the_way", price="35", currency="EUR")
    assert stopped(owner, owner.get("/devices/1/sale"), "Change its status first.", 'href="/devices/1"')
    form = {"csrf_token": read_token(owner.get("/devices/1/edit")), "price": "120", "currency": "EUR", "sold_on": "2026-12-25"}
    assert owner.post("/devices/1/sale", data=form).status_code == 422
    assert sale_of(app)[0] == "on_the_way"
    # With a number it can be sold, whatever its status is.
    change_status(owner, 1, status="arrived", got_on="2026-12-24")
    change_status(owner, 1, status="on_the_way")
    sell(owner)
    assert sale_of(app)[0] == "sold"


def test_price_removed_while_the_sale_is_being_saved(app, device, monkeypatch):
    def too_late(db, device_id, *sale):
        change_device(db, device_id, {"price_cents": None, "currency": None, "rate": None})
        return sell_device(db, device_id, *sale)

    form = read_form(device, "/devices/1/sale") | {"price": "120"}
    monkeypatch.setattr("refurblog.sales.sell_device", too_late)
    answer = device.post("/devices/1/sale", data=form)
    assert answer.status_code == 422 and "Type what you paid for it first" in answer.text
    assert sale_of(app)[0] == "arrived"


# Undoing


def test_undo_a_sale(app, device):
    add_cost(device, price="5")
    sell(device)
    page = device.get("/devices/1/sale/undo")
    assert "Undo the sale of Dell 14&#34;?</h1>" in page.text and 'href="/devices/1">Keep it</a>' in page.text
    assert "120 EUR on 25 December 2026" in words(page)
    assert "Its profit of 80 EUR leaves December 2026. Its costs stay." in words(page)
    assert read_form(device, "/devices/1/sale/undo")["status"] == "testing"
    assert sale_of(app)[0] == "sold"
    answer = undo(device)
    assert (answer.status_code, answer.location) == (302, "/devices/1")
    assert sale_of(app) == ("testing", None, None, None, None)
    assert "Break-even price 40 EUR" in page_of(device) and "Sold for" not in page_of(device)


def test_undo_a_sale_at_a_loss(device):
    sell(device, price="20")
    assert "Its loss of 15 EUR leaves December 2026." in words(device.get("/devices/1/sale/undo"))


def test_undo_with_another_status(app, device):
    sell(device)
    undo(device, status="listed")
    assert sale_of(app)[0] == "listed"


@pytest.mark.parametrize("status", ["", "nonsense", "sold", "for_parts"])
def test_undo_needs_a_real_status(app, device, status):
    sell(device)
    answer = undo(device, status=status)
    assert answer.status_code == 422 and "Pick a status." in answer.text
    assert re.findall(r'value="(\w+)" selected', answer.text) == ["testing"]
    assert sale_of(app)[0] == "sold"


def test_undo_tapped_twice(app, device):
    sell(device)
    form = read_form(device, "/devices/1/sale/undo")
    device.post("/devices/1/sale/undo", data=form)
    change_status(device, 1, status="ready")
    assert device.post("/devices/1/sale/undo", data=form).location == "/devices/1"
    assert sale_of(app)[0] == "ready"
    assert device.get("/devices/1/sale/undo").location == "/devices/1"


# Old tabs

CHANGED = "This sale was changed in the meantime."


def test_old_tab_cannot_bring_back_a_sale(app, device):
    sell(device)
    form = read_form(device, "/devices/1/sale") | {"price": "110"}
    undo(device, status="listed")
    before = saved(app)
    answer = device.post("/devices/1/sale", data=form)
    assert answer.status_code == 409 and CHANGED in answer.text and 'value="110"' in answer.text
    assert 'href="/devices/1/sale">Open it again.</a>' in answer.text
    assert saved(app) == before


@pytest.mark.parametrize("already_sold", [False, True])
def test_old_tab_cannot_replace_a_sale(app, device, already_sold):
    if already_sold:
        sell(device, price="90")
    form = read_form(device, "/devices/1/sale") | {"price": "110"}
    sell(device, price="120")
    before = saved(app)
    # Sending it again, also after a mistake, changes nothing about that.
    for price in ("110", "", "110"):
        answer = device.post("/devices/1/sale", data=form | {"price": price})
        assert answer.status_code == (409 if price else 422)
        form["seen"] = fields_in(answer, "/devices/1/sale").get("seen", "")
    assert saved(app) == before


def test_old_tab_cannot_undo_another_sale(app, device):
    sell(device)
    form = read_form(device, "/devices/1/sale/undo")
    sell(device, price="200")
    before = saved(app)
    answer = device.post("/devices/1/sale/undo", data=form | {"status": "ready"})
    assert answer.status_code == 409 and CHANGED in answer.text and "200 EUR" in words(answer)
    assert saved(app) == before
    # The page now shows the new sale, so its button works.
    again = fields_in(answer, "/devices/1/sale/undo").to_dict()
    assert again["status"] == "ready"
    assert device.post("/devices/1/sale/undo", data=again).status_code == 302
    assert sale_of(app)[0] == "ready"


def test_save_sale_tapped_twice(app, device):
    form = read_form(device, "/devices/1/sale") | {"price": "120"}
    assert [device.post("/devices/1/sale", data=form).location for _ in range(2)] == ["/devices/1"] * 2
    form = read_form(device, "/devices/1/sale") | {"price": "110"}
    assert [device.post("/devices/1/sale", data=form).location for _ in range(2)] == ["/devices/1"] * 2
    assert sale_of(app)[1] == 11000


def test_other_changes_do_not_disturb_an_open_sale_page(app, device):
    form = read_form(device, "/devices/1/sale") | {"price": "120"}
    edit(device, 1, brand="Dell", price="40")
    assert device.post("/devices/1/sale", data=form).status_code == 302
    assert sale_of(app)[0] == "sold"


# The other pages


def test_sold_is_never_offered_as_a_status(owner):
    add_device(owner, price="35", currency="EUR")
    add_lot(owner, models=["In a lot"])
    addresses = ["/devices/add", "/devices/1", "/devices/1/edit", "/lots/add", "/lots/1/edit"]
    assert all('value="listed"' in owner.get(address).text for address in addresses)
    assert not any('value="sold"' in owner.get(address).text for address in addresses)
    sell(owner)
    for address in (*addresses, "/devices/1/sale/undo"):
        assert 'value="sold"' not in owner.get(address).text
    assert 'name="status"' not in owner.get("/devices/1").text + owner.get("/devices/1/edit").text


def test_edit_a_sold_device(app, device):
    sell(device)
    page = device.get("/devices/1/edit")
    assert 'href="/devices/1/sale/undo"' in page.text and "Sold" in words(page)
    before = saved(app)
    assert edit(device, 1).status_code == 302
    assert saved(app) == before
    edit(device, 1, brand="Dell", price="40")
    assert saved(app) == before | {"brand": "Dell", "price_cents": 4000}


def test_old_tab_cannot_undo_a_sale(app, device):
    form = read_form(device, "/devices/1/edit")
    token = read_token(device.get("/devices/1"))
    sell(device)
    before = saved(app)
    assert device.post("/devices/1/edit", data=form | {"brand": "Dell", "status": "ready"}).status_code == 302
    assert saved(app) == before | {"brand": "Dell"}
    assert device.post("/devices/1/status", data={"csrf_token": token, "status": "ready"}).status_code == 302
    assert saved(app) == before | {"brand": "Dell"}


def test_edit_from_before_it_came_keeps_the_date(app, owner):
    add_device(owner, status="on_the_way", price="35", currency="EUR")
    form = read_form(owner, "/devices/1/edit")  # Has the date of today in a hidden field.
    change_status(owner, 1, status="arrived", got_on="2026-12-24")
    sell(owner)
    before = saved(app)
    assert owner.post("/devices/1/edit", data=form | {"brand": "Dell"}).status_code == 302
    assert saved(app) == before | {"brand": "Dell"}


def test_edit_from_before_the_sale_was_undone(app, device):
    sell(device)
    form = read_form(device, "/devices/1/edit")
    undo(device, status="listed")
    before = saved(app)
    assert device.post("/devices/1/edit", data=form | {"brand": "Dell"}).status_code == 302
    assert saved(app) == before | {"brand": "Dell"}
    # After a mistake, the box has the saved status and not the first one.
    answer = device.post("/devices/1/edit", data=form | {"model": ""})
    assert answer.status_code == 422 and re.search(r'value="listed" selected', answer.text)


@pytest.mark.parametrize(("name", "text", "message"), [
    ("price", "", "It is sold, so it needs a price."),
    ("got_on", "2026-12-26", "This is after the sale."),
])
def test_edit_says_what_a_sale_needs(app, device, name, text, message):
    sell(device)
    before = saved(app)
    answer = edit(device, 1, **{name: text})
    assert answer.status_code == 422 and message in answer.text
    assert re.search(rf'id="{name}"[^>]*aria-invalid="true"', answer.text)
    assert saved(app) == before


def test_free_device_can_be_edited_after_its_sale(app, owner):
    add_device(owner, price="0", currency="EUR")
    sell(owner)
    assert edit(owner, 1, brand="Dell").status_code == 302 and saved(app)["brand"] == "Dell"


def test_date_of_a_sold_device_in_a_lot(app, lot):
    sell(lot)
    answer = edit(lot, 1, got_on="2026-12-26")
    assert answer.status_code == 422 and "This is after the sale." in answer.text
    assert edit(lot, 1, brand="Dell").status_code == 302 and saved(app)["brand"] == "Dell"


def test_sold_while_edit_is_being_saved(app, device, monkeypatch):
    def too_late(db, device_id, values):
        sell_device(db, device_id, SALE | {"sold_on": today()})
        return change_device(db, device_id, values)

    form = read_form(device, "/devices/1/edit") | {"price": ""}
    monkeypatch.setattr("refurblog.devices.change_device", too_late)
    answer = device.post("/devices/1/edit", data=form)
    assert answer.status_code == 422 and "It is sold, so it needs a price." in answer.text
    assert saved(app)["price_cents"] == 3500


def test_sale_undone_while_edit_is_being_saved(app, device, monkeypatch):
    def too_late(db, device_id, values):
        undo_sale(db, device_id, "listed")
        return change_device(db, device_id, values)

    sell(device)
    form = read_form(device, "/devices/1/edit") | {"brand": "Dell"}
    monkeypatch.setattr("refurblog.devices.change_device", too_late)
    assert device.post("/devices/1/edit", data=form).status_code == 302
    assert (saved(app)["status"], saved(app)["brand"]) == ("listed", "Dell")


def test_delete_page_of_a_sold_device(device):
    assert "leaves" not in words(device.get("/devices/1/delete"))
    sell(device)
    assert "Its profit of 85 EUR leaves December 2026." in words(device.get("/devices/1/delete"))
    sell(device, price="20", sold_on="2026-12-24")
    assert "Its loss of 15 EUR leaves December 2026." in words(device.get("/devices/1/delete"))


# The expected price


def test_expected_price(app, device):
    assert 'href="/devices/1/expected">Add expected price</a>' in device.get("/devices/1").text
    assert "Expected profit" not in page_of(device)
    answer = expect(device)
    assert (answer.status_code, answer.location) == (302, "/devices/1")
    assert "Expected price 120 EUR Expected profit +85 EUR" in page_of(device)
    assert 'href="/devices/1/expected">Change expected price</a>' in device.get("/devices/1").text
    fields = read_form(device, "/devices/1/expected")
    del fields["csrf_token"]
    assert fields == {"price": "120", "currency": "EUR"}
    expect(device, price="")
    assert [saved(app)[name] for name in EXPECTED_COLUMNS] == [None] * 3
    assert "Expected price" not in page_of(device) and "Expected profit" not in page_of(device)


def test_expected_price_of_a_device_without_a_price(owner):
    add_device(owner)
    expect(owner)
    assert "Expected price 120 EUR" in page_of(owner) and "Expected profit" not in page_of(owner)


def test_expected_price_only_shows_while_it_is_for_sale(app, device):
    expect(device)
    change_status(device, 1, status="kept")
    assert "xpected" not in page_of(device)
    sell(device)
    assert "xpected" not in page_of(device)
    undo(device)
    assert "Expected price 120 EUR" in page_of(device)


def test_expected_price_in_another_currency(app, client):
    first_start(client, currency="MKD")
    add_device(client, price="1000", currency="MKD")
    expect(client, price="20", **DOLLARS)
    assert "Expected price 20 USD (1,138 MKD) Expected profit +138 MKD" in page_of(client)
    before = saved(app)
    client.post("/devices/1/expected", data=read_form(client, "/devices/1/expected"))
    assert saved(app) == before


@pytest.mark.parametrize(("fields", "message"), [
    ({"price": "abc"}, "Type an amount, such as 120 or 120.50."),
    ({"currency": "XXX"}, "Pick a currency."),
    ({"currency": "MKD"}, "Type the rate, such as 61.5."),
])
def test_expected_price_mistakes(app, device, fields, message):
    expect(device, price="100")
    before = saved(app)
    answer = expect(device, **fields)
    assert answer.status_code == 422 and message in answer.text and "Not saved yet." in answer.text
    assert saved(app) == before


def test_removing_the_expected_price_needs_no_rate(app, device):
    expect(device)
    assert expect(device, price="", currency="MKD").status_code == 302
    assert saved(app)["expected_cents"] is None


# Something gone, and the login


@pytest.mark.parametrize("page", ["sale", "sale/undo", "expected"])
@pytest.mark.parametrize("device_id", [9, 2**63])
def test_sale_pages_of_something_gone(owner, page, device_id):
    assert owner.get(f"/devices/{device_id}/{page}").status_code == 404


def test_device_deleted_in_another_tab(device):
    forms = {page: read_form(device, f"/devices/1/{page}") | {"price": "120"} for page in ("sale", "expected")}
    submit(device, "/devices/1/delete")
    for page, form in forms.items():
        assert device.post(f"/devices/1/{page}", data=form).status_code == 404


@pytest.mark.parametrize(("name", "page"), [("sell_device", "sale"), ("undo_sale", "sale/undo"), ("set_expected", "expected")])
def test_device_deleted_while_saving(device, monkeypatch, name, page):
    sell(device)
    form = read_form(device, f"/devices/1/{page}")
    monkeypatch.setattr(f"refurblog.sales.{name}", lambda *_: False)
    assert device.post(f"/devices/1/{page}", data=form).status_code == 404


def test_sale_pages_need_a_login(app, device):
    stranger = app.test_client()
    token = read_token(stranger.get("/login"))
    before = saved(app)
    form = {"price": "120", "currency": "EUR", "sold_on": "2026-12-25", "status": "testing"}
    for page in ("sale", "sale/undo", "expected"):
        address = f"/devices/1/{page}"
        assert stranger.get(address).location.startswith("/login")
        assert stranger.post(address, data=form | {"csrf_token": token}).location.startswith("/login")
        assert device.post(address, data=form).status_code == 400  # not from a page of RefurbLog
    assert saved(app) == before


def test_back_button_opens_a_fresh_form(device):
    for page in ("sale", "expected"):
        assert device.get(f"/devices/1/{page}").headers["Cache-Control"] == "no-store"


def test_no_styles_the_browser_would_block(device):
    expect(device)
    pages = [device.get("/devices/1").text]
    sell(device)
    pages += [device.get(f"/devices/1{page}").text for page in ("", "/sale", "/sale/undo", "/expected", "/edit")]
    assert not any(" style=" in page for page in pages)


def test_names_show_as_typed(owner):
    add_device(owner, model="<b>Dell</b>", price="35", currency="EUR")
    pages = [owner.get(f"/devices/1/{page}").text for page in ("sale", "expected")]
    sell(owner)
    pages += [owner.get(f"/devices/1/{page}").text for page in ("sale", "sale/undo")]
    assert all("&lt;b&gt;Dell&lt;/b&gt;" in page and "<b>" not in page for page in pages)


def test_gain_text(app):
    gain_text = app.jinja_env.filters["gain_text"]
    texts = [gain_text(cents, "EUR") for cents in (8500, -1550, 0)]
    assert texts == ["profit of 85 EUR", "loss of 15.50 EUR", "profit of 0 EUR"]
