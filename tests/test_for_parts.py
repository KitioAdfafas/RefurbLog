import html
import re

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    add_part,
    change_status,
    count_devices,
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
from sqlalchemy import event
from test_device_parts import part_rows, places, undo_sale
from test_parts import cost, lists, plain, saved_parts, step

from refurblog.database import get_db

DELL, ASPIRE, LATITUDE, ACER = "1", "2", "3", "4"
ASKS = "Move Old Acer to For parts?"
CHANGED = "This device was changed in the meantime. Check it again."
MOVE = '/for-parts">Move to For parts</a>'


@pytest.fixture
def shop(owner):
    """The lot of 4 laptops for 120 EUR and 20 EUR shipping. The Old Acer has an SSD and RAM."""
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    for name, kind in (("SSD", "drive"), ("RAM", "ram")):
        add_part(owner, name=name, kind=kind, where="installed", device=ACER)
    return owner


def to_pile(client, device_id=4):
    """Move a device to For parts, the way someone does it."""
    address = f"/devices/{device_id}/for-parts"
    answer = client.post(address, data=read_form(client, address))
    assert (answer.status_code, answer.location) == (302, f"/devices/{device_id}")


def strip(client):
    """The SSD goes into the Dell for 15 EUR, and the RAM into the Aspire for 10 EUR."""
    step(client, "take-out", 1, price="15", device=DELL)
    step(client, "take-out", 2, price="10", device=ASPIRE)


def pile(client):
    """The title of the pile and its rows, or None if it is not on the Parts page."""
    return next(((title, rows) for title, rows in lists(client).items() if title.startswith("For parts")), None)


def new_device(client, model, price="", *parts):
    """A device of its own, with a part taken out into stock for each of these names and prices."""
    device_id = add_device(client, model=model, price=price, currency="EUR").location.split("/")[-1]
    for name, worth in parts:
        add_part(client, name=name, where="installed", device=device_id)
        step(client, "take-out", saved_parts(client.application)[-1]["id"], price=worth)
    return int(device_id)


# Moving a device to the pile


def test_moving_to_for_parts_asks_first(app, shop):
    assert f'href="/devices/4{MOVE}' in shop.get("/devices/4").text
    page = shop.get("/devices/4/for-parts")
    assert page.status_code == 200 and ASKS in words(page)
    assert "It leaves the device list for good. This cannot be undone." in words(page)
    assert "You can still take parts out and sell what is left of it." in words(page)
    assert "not in it yet" not in words(page) and 'href="/devices/4">Keep it</a>' in page.text
    assert saved(app, 4)["status"] == "arrived" and pile(shop) is None
    before = saved(app, 4)
    to_pile(shop)
    assert saved(app, 4) == before | {"status": "for_parts"}
    page = shop.get("/devices/4")
    assert "Old Acer For parts" in words(page) and MOVE not in page.text


def test_what_is_not_in_it_yet_stays_with_you(app, shop):
    add_part(shop, name="Battery", price="35", where="ordered", device=ACER)
    add_part(shop, name="Fan", kind="cooling", where="to_order", device=ACER)
    page = words(shop.get("/devices/4/for-parts"))
    assert "Battery is not in it yet. It goes to stock." in page
    assert "Fan is not in it yet. It stays on the shopping list." in page and "SSD" not in page
    to_pile(shop)
    assert places(app) == [("installed", 4), ("installed", 4), ("ordered", None), ("to_order", None)]
    assert cost_left(shop) == "35 EUR"


def test_old_page_after_a_part_was_ordered(app, shop):
    old = read_form(shop, "/devices/4/for-parts")
    add_part(shop, name="Battery", price="35", where="ordered", device=ACER)
    answer = shop.post("/devices/4/for-parts", data=old)
    assert answer.status_code == 409 and CHANGED in words(answer)
    assert "Battery is not in it yet. It goes to stock." in words(answer)
    assert saved(app, 4)["status"] == "arrived" and places(app)[2] == ("ordered", 4)
    # Now it was said, so the same button works.
    assert shop.post("/devices/4/for-parts", data=fields_in(answer, "/devices/4/for-parts")).status_code == 302
    assert saved(app, 4)["status"] == "for_parts" and places(app)[2] == ("ordered", None)


def test_old_page_still_right(app, shop):
    add_part(shop, name="Battery", price="35", where="ordered", device=ACER)
    old = read_form(shop, "/devices/4/for-parts")
    shop.post("/parts/3/arrived", data=fields_in(shop.get("/parts"), "/parts/3/arrived"))
    add_cost(shop, "/devices/4")
    assert places(app)[2] == ("arrived", 4)  # It goes to stock, as the page said.
    assert shop.post("/devices/4/for-parts", data=old).status_code == 302
    assert saved(app, 4)["status"] == "for_parts" and places(app)[2] == ("in_stock", None)


def test_moving_tapped_twice(app, shop):
    add_part(shop, name="Battery", price="35", where="ordered", device=ACER)
    form = read_form(shop, "/devices/4/for-parts")
    answers = [shop.post("/devices/4/for-parts", data=form) for _ in range(2)]
    assert [(answer.status_code, answer.location) for answer in answers] == [(302, "/devices/4")] * 2
    assert shop.get("/devices/4/for-parts").location == "/devices/4"


@pytest.mark.parametrize(("why", "text"), [
    ("sold", "Old Acer is sold. Undo its sale first."),
    ("coming", "Old Acer is not here yet. Change its status first."),
])
def test_what_cannot_be_moved(app, shop, why, text):
    device_id, old = 4, read_form(shop, "/devices/4/for-parts")
    if why == "sold":
        sell(shop, 4)
    else:
        add_device(shop, model="Old Acer", status="on_the_way")
        device_id = 5
    assert MOVE not in shop.get(f"/devices/{device_id}").text
    address, before = f"/devices/{device_id}/for-parts", saved(app, device_id)
    page = shop.get(address)
    assert text in words(page) and ASKS not in words(page) and "<form" not in page.text.split("<main>")[1]
    assert f'href="/devices/{device_id}">Open device</a>' in page.text
    answer = shop.post(address, data=old)
    assert answer.status_code == 409 and text in words(answer)
    assert saved(app, device_id) == before


def test_device_that_does_not_exist(shop):
    assert shop.get("/devices/99/for-parts").status_code == 404
    assert shop.post("/devices/99/for-parts", data=read_form(shop, "/devices/4/for-parts")).status_code == 404


def test_page_needs_a_login_and_a_form(app, shop):
    stranger = app.test_client()
    form = {"csrf_token": read_token(stranger.get("/login"))}
    assert stranger.get("/devices/4/for-parts").location.startswith("/login")
    assert stranger.post("/devices/4/for-parts", data=form).location.startswith("/login")
    assert shop.post("/devices/4/for-parts").status_code == 400  # Without the hidden value of a form.
    assert saved(app, 4)["status"] == "arrived"


# The pile on the Parts page


def test_pile_with_three_devices(owner):
    new_device(owner, "Old Acer", "35", ("SSD", "15"), ("RAM", "10"))
    new_device(owner, "HP ProBook", "30", ("Screen", "18"))
    new_device(owner, "ThinkPad X220", "20", ("Fan", "8"), ("Keyboard", "8"), ("Battery", "8"))
    for device_id in (1, 2, 3):
        to_pile(owner, device_id)
    assert pile(owner) == ("For parts 22 EUR left", [
        "ThinkPad X220 Paid off Cost 20, took out 3 parts",
        "HP ProBook 12 EUR left Cost 30, took out Screen",
        "Old Acer 10 EUR left Cost 35, took out SSD and RAM",
    ])
    page = owner.get("/parts").text
    assert all(f'href="/devices/{device_id}"' in page for device_id in (1, 2, 3))


def test_pile_without_any_part(owner):
    new_device(owner, "Old Acer", "35")
    new_device(owner, "Moto G")
    assert pile(owner) is None
    to_pile(owner, 1)
    assert pile(owner) == ("For parts 35 EUR left", ["Old Acer 35 EUR left Cost 35, nothing taken out yet"])
    to_pile(owner, 2)
    assert pile(owner)[1][0] == "Moto G No price Nothing taken out yet"


def test_pile_with_only_an_unknown_price(owner):
    new_device(owner, "Moto G", "", ("Screen", "10"), ("Battery", "5"))
    to_pile(owner, 1)
    # Nobody knows what is left, so the title does not say 0.
    assert pile(owner) == ("For parts", ["Moto G No price Took out Screen and Battery"])


def test_pile_counts_a_part_that_came_back_only_once(shop):
    to_pile(shop)
    step(shop, "take-out", 1, price="15")
    assert pile(shop)[1] == ["Old Acer 20 EUR left Cost 35, took out SSD"]
    step(shop, "delete", 1)
    assert pile(shop)[1] == ["Old Acer 35 EUR left Cost 35, nothing taken out yet"]


def test_pile_never_shows_a_cost_below_zero(owner):
    # The part left for 40 EUR and came back for 5, so the Acer got more than it cost.
    new_device(owner, "Dell", "35")
    new_device(owner, "Old Acer", "10")
    add_part(owner, name="SSD", kind="drive", where="installed", device="2")
    step(owner, "take-out", price="40", device="1")
    step(owner, "take-out", price="5", device="2")
    to_pile(owner, 2)
    assert pile(owner) == ("For parts 0 EUR left", ["Old Acer Paid off Cost 0, nothing taken out yet"])


def test_pile_in_another_currency(client):
    first_start(client, currency="MKD")
    euros = {"currency": "EUR", "rate": "61.5", "rate_for": "EUR"}
    add_device(client, model="Old Acer", price="35", **euros)
    add_part(client, name="SSD", kind="drive", where="installed", device="1")
    step(client, "take-out", price="15", **euros)
    to_pile(client, 1)
    assert pile(client) == ("For parts 1,230 MKD left", ["Old Acer 1,230 MKD left Cost 2,152.50, took out SSD"])


@pytest.mark.parametrize("name", ['"><script>alert(1)</script>', 'Лаптоп "ќ"', "x" * 200])
def test_names_in_the_pile_show_as_typed(owner, name):
    new_device(owner, name, "35", (name, "15"))
    to_pile(owner, 1)
    assert "<script>alert" not in owner.get("/parts").text
    assert pile(owner)[1] == [f"{name} 20 EUR left Cost 35, took out {name}"]


def test_pile_does_not_read_every_device_on_its_own(app, shop):
    with app.app_context():
        engine = get_db().get_bind()
    asked = []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))

    def reads():
        asked.clear()
        assert shop.get("/parts").status_code == 200
        return len(asked)

    to_pile(shop)
    few = reads()
    for number in range(6):
        new_device(shop, f"Laptop {number}", "35", ("SSD", "5"))
        to_pile(shop, 5 + number)
    assert reads() == few <= 8


# There is no way back


def test_no_way_back(app, shop):
    old_box = fields_in(shop.get("/devices/4"), "/devices/4/status").to_dict() | {"status": "ready"}
    old_edit = read_form(shop, "/devices/4/edit") | {"status": "bought", "note": "From an old tab"}
    to_pile(shop)
    page = shop.get("/devices/4")
    assert 'name="status"' not in page.text and "/devices/4/status" not in page.text
    answer = shop.post("/devices/4/status", data=old_box)
    assert answer.location == "/devices/4" and saved(app, 4)["status"] == "for_parts"
    shop.post("/devices/4/edit", data=old_edit)
    assert (saved(app, 4)["status"], saved(app, 4)["note"]) == ("for_parts", "From an old tab")
    assert "For parts" not in offered(shop.get("/devices/1"), "status")


def offered(page, name):
    box = re.search(rf'<select id="{name}".*?</select>', page.text, re.S)[0]
    return [html.unescape(text) for text in re.findall(r"<option[^>]*>([^<]*)</option>", box)]


def test_edit_a_device_in_the_pile(app, shop):
    to_pile(shop)
    page = shop.get("/devices/4/edit")
    assert 'name="status"' not in page.text and "Its status is For parts. That is for good." in words(page)
    edit(shop, 4, got_on="2026-12-26", note="Broken board")
    assert saved(app, 4)["got_on"].isoformat() == "2026-12-26"
    assert (saved(app, 4)["status"], saved(app, 4)["note"]) == ("for_parts", "Broken board")
    # After a mistake it is still the same page.
    page = shop.get("/devices/4/edit")
    answer = shop.post("/devices/4/edit", data=fields_in(page, "/devices/4/edit").to_dict() | {"model": ""})
    assert answer.status_code == 422 and 'name="status"' not in answer.text


def test_new_part_of_a_device_in_the_pile_was_inside(app, shop):
    assert fields_in(shop.get("/parts/add?device=4"), "/parts/add")["where"] == "to_order"
    to_pile(shop)
    page = shop.get("/parts/add?device=4")
    fields = fields_in(page, "/parts/add").to_dict()
    assert (fields["where"], fields["device"]) == ("installed", ACER)
    assert shop.post("/parts/add", data=fields | {"name": "Screen"}).location == "/devices/4"
    assert places(app)[-1] == ("installed", 4)


# What is left of a device


def cost_left(client, device_id=4):
    return re.search(r"Cost left (\S+ \S+)", words(client.get(f"/devices/{device_id}")))[1]


def test_cost_left_on_the_page_of_the_device(shop):
    strip(shop)
    assert cost(shop, 4) == "10 EUR"
    to_pile(shop)
    page = words(shop.get("/devices/4"))
    assert cost_left(shop) == "10 EUR" and "Break-even price" not in page
    assert "expected price" not in page and "SSD, taken out -15" in page
    # More can come out later.
    add_part(shop, name="Screen", kind="screen", where="installed", device=ACER)
    step(shop, "take-out", 3, price="12")
    page = words(shop.get("/devices/4"))
    assert "Cost left 0 EUR Its parts were worth 2 EUR more than it cost." in page
    assert pile(shop) == ("For parts 0 EUR left", ["Old Acer Paid off Cost 35, took out 3 parts"])


def test_cost_left_without_a_price(owner):
    new_device(owner, "Moto G")
    add_cost(owner)
    to_pile(owner, 1)
    page = words(owner.get("/devices/1"))
    assert "Costs so far 5 EUR" in page and "Cost left" not in page and "No price noted yet." in page


def test_cost_left_is_only_in_the_pile(shop):
    step(shop, "take-out", 1, price="12.75")
    to_pile(shop)
    assert cost_left(shop) == "22.25 EUR"
    for address in ("/", "/?group=lot", "/?q=acer", "/?device=4", "/money", "/lots/1"):
        assert "22.25" not in words(shop.get(address)), address
    row = next(row for row in lot_rows(shop) if row.startswith("Old Acer"))
    assert re.fullmatch(r"Old Acer For parts \d{8}-04", row)
    # What was paid for the lot stays the same.
    assert "Paid 140 EUR" in words(shop.get("/lots/1"))


def lot_rows(client):
    found = re.search(r'<ul class="in-lot">(.*?)</ul>', client.get("/lots/1").text, re.S)[1]
    return [plain(row) for row in re.findall(r"<li>(.*?)</li>", found, re.S)]


def test_sell_what_is_left(app, shop):
    strip(shop)
    to_pile(shop)
    page = shop.get("/devices/4/sale")
    assert "Break-even price: 10 EUR" in words(page)
    assert sell(shop, 4, price="8").location == "/devices/4"
    assert saved(app, 4)["status"] == "for_parts" and saved(app, 4)["sold_cents"] == 800
    page = words(shop.get("/devices/4"))
    assert "Sold for 8 EUR on 25 December 2026" in page and "Profit -2 EUR" in page and "Cost left" not in page
    assert "December 2026 Profit -2 EUR Old Acer -2" in words(shop.get("/money"))
    assert pile(shop) == ("For parts", ["Old Acer Sold for 8 EUR Cost 35, took out SSD and RAM"])
    # It counts as sold there, but it does not come back into the list.
    assert "Old Acer" not in words(shop.get("/"))
    assert next(row for row in lot_rows(shop) if "Acer" in row).endswith("Cost 10, sold for 8")


def test_sold_ones_are_last_in_the_pile(owner):
    for model in ("Old Acer", "HP ProBook", "ThinkPad X220"):
        new_device(owner, model, "35")
    for device_id in (1, 2, 3):
        to_pile(owner, device_id)
    sell(owner, 3, price="8")
    assert pile(owner) == ("For parts 70 EUR left", [
        "HP ProBook 35 EUR left Cost 35, nothing taken out yet",
        "Old Acer 35 EUR left Cost 35, nothing taken out yet",
        "ThinkPad X220 Sold for 8 EUR Cost 35, nothing taken out yet",
    ])


def test_given_away_for_nothing(shop):
    to_pile(shop)
    sell(shop, 4, price="0")
    assert pile(shop) == ("For parts", ["Old Acer Sold for 0 EUR Cost 35, nothing taken out yet"])


def test_undone_sale_goes_back_to_the_pile(app, shop):
    strip(shop)
    to_pile(shop)
    sell(shop, 4, price="8")
    page = shop.get("/devices/4/sale/undo")
    assert 'name="status"' not in page.text and "It goes back to For parts." in words(page)
    undo_sale(shop, 4)
    assert (saved(app, 4)["status"], saved(app, 4)["sold_on"]) == ("for_parts", None)
    assert pile(shop) == ("For parts 10 EUR left", ["Old Acer 10 EUR left Cost 35, took out SSD and RAM"])
    # Any other device still asks.
    sell(shop, 1)
    page = shop.get("/devices/1/sale/undo")
    assert 'name="status"' in page.text and "It goes back to For parts." not in words(page)


def test_nothing_goes_into_a_device_in_the_pile(owner):
    new_device(owner, "Old Acer", "35", ("SSD", "15"))
    to_pile(owner, 1)
    page = words(owner.get("/parts/1/put-in"))
    assert "There is no device it can go into. It has to be here, not sold and not in For parts." in page


def test_parts_can_still_be_taken_out(app, shop):
    to_pile(shop)
    assert part_rows(shop, 4) == ["SSD Installed", "RAM Installed"]
    assert step(shop, "take-out", 1, price="15", device=DELL).status_code == 302
    assert places(app)[0] == ("installed", 1) and cost_left(shop) == "20 EUR"
    sell(shop, 4, price="8")
    assert "Undo its sale first." in words(shop.get("/parts/2/take-out"))


# Deleting


def test_device_whose_parts_moved_on_stays(app, shop):
    step(shop, "take-out", 1, price="15", device=DELL)
    page = shop.get("/devices/4/delete")
    assert 'It cannot be deleted, because its SSD is in Dell 14".' in words(page)
    assert f'href="/devices/4{MOVE}' in page.text and "Delete for good" not in page.text
    to_pile(shop)
    page = shop.get("/devices/4/delete")
    assert "It cannot be deleted" in words(page) and MOVE not in page.text  # It is there already.
    assert submit(shop, "/devices/4", to="/devices/4/delete").status_code == 409 and count_devices(app) == 4


@pytest.mark.parametrize("why", ["sold", "coming"])
def test_refused_delete_page_only_offers_what_works(app, shop, why):
    step(shop, "take-out", 1, price="15", device=DELL)
    if why == "sold":
        sell(shop, 4)
    else:
        with app.app_context():
            get_db().connection().exec_driver_sql(
                "UPDATE devices SET number = NULL, got_on = NULL, status = 'on_the_way' WHERE id = 4"
            )
            get_db().commit()
    page = shop.get("/devices/4/delete")
    assert "It cannot be deleted" in words(page) and MOVE not in page.text


def test_device_in_the_pile_can_be_deleted(app, shop):
    to_pile(shop)
    assert submit(shop, "/devices/4/delete").status_code == 302
    assert count_devices(app) == 3 and pile(shop) is None and saved_parts(app) == []


def test_delete_page_says_which_old_profits_change(shop):
    says = 'This also changes the profit of Dell 14" in December 2026.'
    assert "changes the profit" not in words(shop.get("/devices/4/delete"))
    sell(shop, 1)
    page = words(shop.get("/devices/4/delete"))
    assert says in page and page.count("changes the profit") == 1
    assert "changes the profit" not in words(shop.get("/devices/1/delete"))


def test_old_delete_page_after_the_sale_of_a_neighbour(app, shop):
    old = read_form(shop, "/devices/4/delete")
    sell(shop, 1)
    answer = shop.post("/devices/4/delete", data=old)
    assert answer.status_code == 409 and count_devices(app) == 4
    assert CHANGED in words(answer) and 'the profit of Dell 14" in December 2026' in words(answer)
    assert "Profit +85 EUR" in words(shop.get("/devices/1"))
    # Now it was said, so the same button works.
    assert shop.post("/devices/4/delete", data=fields_in(answer, "/devices/4/delete")).status_code == 302
    assert count_devices(app) == 3


def test_delete_page_says_it_for_a_share_of_the_price_alone(owner):
    add_lot(owner, ("Dell", "Old Acer", "Free one"), price="60", shares=["35", "25", "0"])
    sell(owner, 1)
    assert "This also changes the profit of Dell in December 2026." in words(owner.get("/devices/2/delete"))
    # There is nothing to take over from this one.
    assert "changes the profit" not in words(owner.get("/devices/3/delete"))


def test_delete_page_names_only_profits_that_change(owner):
    # Everyone has a price of their own here, so nobody takes over a share.
    add_lot(owner, ("Dell", "Old Acer"), mode="each", price="", shares=["30", "30"])
    sell(owner, 1)
    assert "changes the profit" not in words(owner.get("/devices/2/delete"))
    add_cost(owner, "/lots/1", price="20")
    assert "This also changes the profit of Dell in December 2026." in words(owner.get("/devices/2/delete"))


# In a lot


def test_taking_a_device_in_the_pile_out_of_its_lot(app, shop):
    to_pile(shop)
    address = "/lots/1/edit"
    form = fields_in(shop.get(address), address)
    form.setlist("do", ["take-3"])
    answer = shop.post(address, data=form)
    assert "Old Acer stays in For parts, but without a price." in words(answer)
    form = fields_in(answer, address)
    form.setlist("do", ["save"])
    assert shop.post(address, data=form).status_code == 302
    assert (saved(app, 4)["status"], saved(app, 4)["lot_id"]) == ("for_parts", None)
    assert pile(shop) == ("For parts", ["Old Acer No price Nothing taken out yet"])


def test_deleting_the_lot_of_a_device_in_the_pile(app, shop):
    assert "Its 4 devices stay in your list, each with its share as its price." in words(shop.get("/lots/1/delete"))
    to_pile(shop)
    assert "Its 4 devices stay, each with its share as its price." in words(shop.get("/lots/1/delete"))
    submit(shop, "/lots/1/delete")
    assert pile(shop) == ("For parts 35 EUR left", ["Old Acer 35 EUR left Cost 35, nothing taken out yet"])


def test_new_page_has_nothing_the_browser_would_block(shop):
    pages = [shop.get("/devices/4/for-parts")]
    to_pile(shop)
    pages += [shop.get(address) for address in ("/parts", "/devices/4", "/", "/lots/1")]
    assert all(" style=" not in page.text and page.status_code == 200 for page in pages)


def test_a_kept_device_can_be_moved(app, shop):
    change_status(shop, 4, status="kept")
    to_pile(shop)
    assert saved(app, 4)["status"] == "for_parts"


# The lot page


def lot_page(client):
    return words(client.get("/lots/1"))


def test_lot_page_of_the_example(shop):
    strip(shop)
    to_pile(shop)
    for device_id, price in ((1, "120"), (2, "100"), (3, "70")):
        sell(shop, device_id, price=price)
    page = lot_page(shop)
    assert "Paid 140 EUR Got back 290 EUR 150 ahead Profit so far +160 EUR" in page
    # Its parts only moved inside the lot, so there is nothing to say about them.
    assert "Devices' own costs 0 EUR Add cost" in html.unescape(page) and "from parts" not in page


def test_lot_page_with_parts(shop):
    strip(shop)
    add_part(shop, name="Battery", where="here", price="35", device=LATITUDE)
    page = html.unescape(lot_page(shop))
    assert "Paid 175 EUR Got back 0 EUR 175 to go" in page and "from parts" not in page
    assert "Devices' own costs 0 EUR Parts from outside 35 EUR Add cost" in page
    step(shop, "put-in", 3)
    # What a device outside the lot paid for a part is money back, but not while the part is in stock.
    add_part(shop, name="Screen", kind="screen", where="installed", device=ACER)
    step(shop, "take-out", 4, price="25")
    assert "Got back 0 EUR 175 to go" in lot_page(shop)
    outside = new_device(shop, "Pixel 6a", "60")
    step(shop, "put-in", 4, device=str(outside))
    assert "Paid 175 EUR Got back 25 EUR 25 EUR of that from parts 150 to go" in lot_page(shop)
    to_pile(shop)
    for device_id, price in ((1, "120"), (2, "100"), (3, "80")):
        sell(shop, device_id, price=price)
    page = html.unescape(lot_page(shop))
    assert "Paid 175 EUR Got back 325 EUR 25 EUR of that from parts 150 ahead" in page
    assert "Parts from outside 35 EUR" in page
    assert " style=" not in shop.get("/lots/1").text


def test_lot_page_with_only_a_part_sold(shop):
    # Its profit counts for the lot, because the part came out of it.
    step(shop, "take-out", 1, price="15", taken_on="2026-12-25")
    step(shop, "sale", 1, price="25", sold_on="2026-12-25")
    assert (
        "Paid 140 EUR Got back 25 EUR 25 EUR of that from parts 115 to go Profit so far +10 EUR"
    ) in lot_page(shop)


def test_lot_page_without_a_price_names_what_came_back(owner):
    add_lot(owner, models=["Old Acer"], price="")
    add_part(owner, name="SSD", where="installed", device="1")
    assert "Paid" not in lot_page(owner)
    outside = new_device(owner, "Pixel 6a", "60")
    step(owner, "take-out", 1, price="15", device=str(outside))
    assert "Paid 0 EUR Got back 15 EUR 15 EUR of that from parts No price noted" in lot_page(owner)
