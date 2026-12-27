import html
import re
from datetime import date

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
    sell,
    submit,
    words,
)
from sqlalchemy import event, select
from test_parts import CHANGED, NO_AMOUNT, arrive, cost, lists, plain, saved_parts, step

from refurblog.database import get_db
from refurblog.device_store import move_to_for_parts, today
from refurblog.device_text import day_text
from refurblog.models import Device, Lot, Part, PartMove
from refurblog.parts import needs_warning

DELL, ACER, LATITUDE = "1", "2", "3"
SSD = {"name": "SSD", "kind": "drive", "where": "installed", "device": ACER}
WEAK = {"name": "Battery", "health": "weak", "where": "installed", "device": LATITUDE}
SOLD = "Undo its sale first."
PICK = "Pick a device."
NO_PLACE = "It cannot go into this device now. Pick another one."


@pytest.fixture
def shop(owner):
    """Three laptops for 35 EUR each. The Old Acer has an SSD."""
    for model in ('Dell 14"', "Old Acer", "Latitude E5430"):
        add_device(owner, model=model, price="35", currency="EUR")
    add_part(owner, **SSD)
    return owner


def stocked(client, price="15"):
    """Take the SSD out of the Acer and into stock."""
    assert step(client, "take-out", price=price).status_code == 302


def moves(app):
    """Every saved move: the part, the device it came out of, its price and its date."""
    with app.app_context():
        found = get_db().scalars(select(PartMove).order_by(PartMove.id))
        return [(move.part_id, move.device_id, move.price_cents, move.taken_on) for move in found]


def places(app):
    return [(part["state"], part["device_id"]) for part in saved_parts(app)]


def cost_lines(client, device_id=1):
    """The lines of what a device cost, as its page shows them."""
    page = client.get(f"/devices/{device_id}").text
    found = re.search(r'<ul class="costs bars">(.*?)</ul>', page, re.S)
    return [plain(row) for row in re.findall(r"<li>(.*?)</li>", found[1], re.S)] if found else []


def part_rows(client, device_id=1):
    """The list of parts on the page of a device."""
    page = client.get(f"/devices/{device_id}").text
    found = re.search(r'<ul class="own-parts">(.*?)</ul>', page, re.S)
    return [plain(row) for row in re.findall(r"<li>(.*?)</li>", found[1], re.S)] if found else []


def warnings(client, device_id=1):
    """The warnings above a device, with their buttons."""
    page = client.get(f"/devices/{device_id}").text
    return [plain(text) for text in re.findall(r'<section class="warning".*?</section>', page, re.S)]


def tell(client, part_id=1, device_id=3):
    """Tap The buyer knows in the warning."""
    address = f"/parts/{part_id}/told"
    return client.post(address, data=fields_in(client.get(f"/devices/{device_id}"), address))


def undo_sale(client, device_id):
    address = f"/devices/{device_id}/sale/undo"
    assert client.post(address, data=read_form(client, address)).status_code == 302


def offered(page, name="device"):
    """What can be picked in this box."""
    box = re.search(rf'<select id="{name}".*?</select>', page.text, re.S)[0]
    return [html.unescape(text) for text in re.findall(r"<option[^>]*>([^<]*)</option>", box)]


def number(app, device_id):
    with app.app_context():
        return get_db().get(Device, device_id).number


def to_pile(app, device_id):
    with app.app_context():
        assert move_to_for_parts(get_db(), device_id)


# Taking a part out


def test_take_a_part_out(app, shop):
    page = shop.get("/parts/1/take-out")
    assert "Take SSD out of Old Acer" in words(page) and "What is it worth?" in words(page)
    assert "This comes off the cost of Old Acer and moves with it." in words(page)
    answer = step(shop, "take-out", price="15", device=DELL)
    assert (answer.status_code, answer.location.split("?")[0]) == (302, "/parts/1")
    assert cost_lines(shop, 2) == ["Price 35", "SSD, taken out -15"] and cost(shop, 2) == "20 EUR"
    assert cost_lines(shop, 1) == ["Price 35", "SSD from Old Acer 15"] and cost(shop, 1) == "50 EUR"
    assert places(app) == [("installed", 1)] and moves(app) == [(1, 2, 1500, today())]


def test_take_out_into_stock(app, shop):
    step(shop, "take-out", price="12.50", taken_on="2026-12-25")
    assert lists(shop)["In stock 12.50 EUR"] == ["SSD 12.50 From Old Acer"]
    assert moves(app)[0][2:] == (1250, date(2026, 12, 25)) and cost(shop, 2) == "22.50 EUR"


def test_take_out_page_starts_with(app, shop):
    fields = read_form(shop, "/parts/1/take-out")
    del fields["csrf_token"], fields["seen"]
    assert fields == {"price": "", "currency": "EUR", "device": "", "taken_on": today().isoformat()}
    # A part with a price starts with that one, as it counts now.
    add_part(shop, name="Battery", price="35", where="here", device=DELL)
    step(shop, "put-in", 2)
    assert read_form(shop, "/parts/2/take-out")["price"] == "35"
    step(shop, "take-out", 2, price="30", device=ACER)
    assert read_form(shop, "/parts/2/take-out")["price"] == "30"
    step(shop, "take-out", 2, price="20", device=LATITUDE)
    assert read_form(shop, "/parts/2/take-out")["price"] == "20"


def test_take_out_on_the_day_the_device_came(app, shop):
    step(shop, "take-out", price="15", taken_on="2026-12-24")
    assert moves(app)[0][3] == date(2026, 12, 24)


def test_take_out_of_a_device_without_a_date(app, shop):
    with app.app_context():
        get_db().get(Device, 2).got_on = None
        get_db().commit()
    step(shop, "take-out", price="15", taken_on="2020-01-01")
    assert places(app) == [("in_stock", None)]


def test_part_moves_through_three_devices(app, shop):
    step(shop, "take-out", price="15", device=DELL)
    step(shop, "take-out", price="12", device=LATITUDE)
    assert [cost(shop, device_id) for device_id in (1, 2, 3)] == ["38 EUR", "20 EUR", "47 EUR"]
    assert cost_lines(shop, 1) == ["Price 35", "SSD from Old Acer 15", "SSD, taken out -12"]
    step(shop, "take-out", price="12", device=ACER)
    assert [cost(shop, device_id) for device_id in (1, 2, 3)] == ["38 EUR", "32 EUR", "35 EUR"]


@pytest.mark.parametrize(("field", "fields", "message"), [
    ("price", {"price": ""}, NO_AMOUNT),
    ("price", {"price": "abc"}, NO_AMOUNT),
    ("rate", {"currency": "USD"}, "Type the rate, such as 61.5."),
    ("device", {"device": "77"}, NO_PLACE),
    ("device", {"device": ACER}, NO_PLACE),
    ("device", {"device": "abc"}, NO_PLACE),
    ("taken_on", {"taken_on": ""}, "Type the date you took it out."),
    ("taken_on", {"taken_on": "2026-12-23"}, "This is before the date you got Old Acer."),
])
def test_mistakes_when_taking_out(app, shop, field, fields, message):
    before = saved_parts(app)
    answer = step(shop, "take-out", **{"price": "15"} | fields)
    assert answer.status_code == 422 and "Not saved yet." in answer.text
    errors = dict(re.findall(r'<p class="error" id="([\w-]+)-error">(.*?)</p>', answer.text))
    assert errors == {field: message}
    assert (saved_parts(app), moves(app)) == (before, [])
    # What was typed is still there.
    typed = fields_in(answer, "/parts/1/take-out")
    assert all(typed[name] == text for name, text in fields.items() if name != "device")


def test_take_out_of_a_sold_device(app, shop):
    old = read_form(shop, "/parts/1/take-out") | {"price": "15"}
    sell(shop, 2)
    assert "/parts/1/take-out" not in shop.get("/parts/1").text
    page = shop.get("/parts/1/take-out")
    assert SOLD in words(page) and "<form" not in page.text.split("<main>")[1] and 'href="/devices/2"' in page.text
    answer = shop.post("/parts/1/take-out", data=old)
    assert answer.status_code == 409 and SOLD in words(answer)
    assert places(app) == [("installed", 2)] and moves(app) == []
    undo_sale(shop, 2)
    assert step(shop, "take-out", price="15").status_code == 302


def test_take_out_of_the_pile(app, shop):
    to_pile(app, 2)
    assert "/parts/1/take-out" in shop.get("/parts/1").text
    step(shop, "take-out", price="15", device=DELL)
    assert cost(shop, 1) == "50 EUR"


def test_take_out_in_another_currency(app, shop):
    add_part(shop, name="RAM", kind="ram", where="installed", device=ACER)
    dollars = {"price": "20", "currency": "USD", "rate": "1.25", "rate_for": "USD"}
    step(shop, "take-out", 2, **dollars)
    assert cost_lines(shop, 2)[-1] == "RAM, taken out -16"
    assert "20 USD (16 EUR)" in words(shop.get("/parts/2"))


def test_take_out_tapped_twice(app, shop):
    for device in ("", LATITUDE):
        form = read_form(shop, "/parts/1/take-out") | {"price": "15", "device": device}
        # The new device came after the date, which does not matter for a form that is already saved.
        edit(shop, 3, got_on=today().isoformat())
        before = len(moves(app))
        answers = [shop.post("/parts/1/take-out", data=form | {"taken_on": "2026-12-25"}) for _ in range(2)]
        assert [answer.status_code for answer in answers] == [302, 302]
        assert answers[0].location == answers[1].location and len(moves(app)) == before + 1
        if not device:
            step(shop, "put-in", device=DELL)


@pytest.mark.parametrize("target", ["sold", "pile", "gone"])
def test_device_that_changed_since_the_page_was_opened(app, shop, target):
    forms = {"take-out": read_form(shop, "/parts/1/take-out") | {"price": "15", "device": DELL}}
    add_part(shop, name="Fan", kind="cooling", where="here", price="5")
    forms["put-in"] = read_form(shop, "/parts/2/put-in") | {"device": DELL}
    if target == "sold":
        sell(shop, 1)
    elif target == "pile":
        to_pile(app, 1)
    else:
        submit(shop, "/devices/1/delete")
    before = saved_parts(app)
    for part_id, (name, form) in enumerate(forms.items(), 1):
        answer = shop.post(f"/parts/{part_id}/{name}", data=form)
        assert answer.status_code == 422 and NO_PLACE in answer.text
    assert saved_parts(app) == before


# Putting a part in


def test_devices_to_put_a_part_into(app, shop):
    for model, fields in {"On its way": {"status": "bought"}, "Sold one": {}, "Dead one": {}}.items():
        add_device(shop, model=model, price="35", currency="EUR", **fields)
    sell(shop, 5)
    to_pile(app, 6)
    names = [f"{name} ({number(app, id)})" for id, name in ((3, "Latitude E5430"), (2, "Old Acer"), (1, 'Dell 14"'))]
    assert offered(shop.get("/parts/1/take-out")) == ["Stock", names[0], names[2]]
    stocked(shop)
    assert offered(shop.get("/parts/1/put-in")) == ["Pick a device", *names]


def test_put_a_part_in(app, shop):
    stocked(shop)
    assert 'href="/parts/1/put-in">Put in</a>' in shop.get("/parts/1").text
    answer = step(shop, "put-in", device=DELL)
    assert (answer.status_code, answer.location.split("?")[0]) == (302, "/parts/1")
    assert places(app) == [("installed", 1)] and saved_parts(app)[0]["state_on"] == today()
    assert cost_lines(shop, 1) == ["Price 35", "SSD from Old Acer 15"]
    assert cost(shop, 2) == "20 EUR"


def test_arrived_part_starts_with_its_device(app, shop):
    add_part(shop, price="35", device=DELL, where="ordered")
    arrive(shop, 2)
    assert 'Battery 35 For Dell 14", arrived Put in' in lists(shop)["On the way and arrived"]
    assert 'href="/parts/2/put-in"' in shop.get("/parts").text
    page = shop.get("/parts/2/put-in")
    assert fields_in(page, "/parts/2/put-in")["device"] == DELL and "not here yet" not in words(page)
    step(shop, "put-in", 2)
    assert places(app)[1] == ("installed", 1) and cost_lines(shop, 1) == ["Price 35", "Battery 35"]


def test_part_of_a_device_that_is_not_here_yet(app, shop):
    add_device(shop, model="On its way", status="bought")
    add_part(shop, price="35", device="4", where="here")
    page = shop.get("/parts/2/put-in")
    # Nothing is picked, so it cannot end up in another device by accident.
    assert "On its way is not here yet. Change its status first." in words(page)
    assert fields_in(page, "/parts/2/put-in")["device"] == ""
    answer = step(shop, "put-in", 2)
    assert answer.status_code == 422 and PICK in answer.text and places(app)[1] == ("arrived", 4)


def test_no_device_to_put_it_into(owner):
    add_part(owner, price="20", where="here")
    page = owner.get("/parts/1/put-in")
    assert "There is no device it can go into." in words(page)
    assert "<form" not in page.text.split("<main>")[1]


def test_put_in_offers_to_throw_the_old_one_away(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="Keyboard", kind="keyboard", health="dead", where="installed", device=LATITUDE)
    add_part(shop, name="Spare battery", where="installed", device=LATITUDE)
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    page = shop.get("/parts/5/put-in")
    assert words(page).count("Throw away the old") == 1 and "Throw away the old battery" in words(page)
    assert fields_in(page, "/parts/5/put-in").getlist("old") == ["2"]
    step(shop, "put-in", 5)
    # The other kind stays, and so does the good battery.
    assert places(app)[1:] == [("thrown_away", 3), ("installed", 3), ("installed", 3), ("installed", 3)]
    assert warnings(shop, 3) == ["Keyboard is dead Order a new one The buyer knows"]


def test_the_old_one_can_stay(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    form = read_form(shop, "/parts/3/put-in")
    del form["old"]
    assert shop.post("/parts/3/put-in", data=form).status_code == 302
    assert places(app)[1:] == [("installed", 3), ("installed", 3)]


def test_every_old_one_can_be_picked(app, shop):
    for name in ("RAM 2 GB", "RAM 4 GB"):
        add_part(shop, name=name, kind="ram", health="weak", where="installed", device=DELL)
    add_part(shop, name="RAM 8 GB", kind="ram", price="20", where="here", device=DELL)
    page = shop.get("/parts/4/put-in")
    assert "Throw away the old RAM: RAM 2 GB, weak" in words(page) and "RAM: RAM 4 GB, weak" in words(page)
    form = fields_in(page, "/parts/4/put-in")
    assert form.getlist("old") == ["2", "3"]
    form.setlist("old", ["3"])
    shop.post("/parts/4/put-in", data=form)
    assert places(app)[1:] == [("installed", 1), ("thrown_away", 1), ("installed", 1)]


def test_another_device_asks_about_its_own_old_one(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="New battery", price="35", where="here", device=DELL)
    assert "Throw away" not in words(shop.get("/parts/3/put-in"))
    # With JavaScript, picking the device brings its question.
    assert "Throw away the old battery" in words(shop.get("/parts/3/put-in?device=3"))
    # Without it, the page asks once more before anything is saved.
    before = saved_parts(app)
    answer = step(shop, "put-in", 3, device=LATITUDE)
    assert answer.status_code == 422 and saved_parts(app) == before
    assert "Latitude E5430 has an old battery. Pick if you throw it away." in words(answer)
    form = fields_in(answer, "/parts/3/put-in")
    assert (form["device"], form["old"]) == (LATITUDE, "2")
    assert shop.post("/parts/3/put-in", data=form).status_code == 302
    assert places(app)[1:] == [("thrown_away", 3), ("installed", 3)]


def test_answer_for_another_device_does_not_count(app, shop):
    for device in (LATITUDE, ACER):
        add_part(shop, **WEAK | {"device": device})
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    # The page asked about the Latitude, then the Acer was picked.
    answer = step(shop, "put-in", 4, device=ACER)
    assert answer.status_code == 422 and "Old Acer has an old battery." in words(answer)
    assert fields_in(answer, "/parts/4/put-in")["old"] == "3" and places(app)[3] == ("arrived", 3)


def test_answer_is_left_out_for_a_device_without_an_old_one(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    # The page asked about the Latitude, then the Dell was picked, which has no old battery.
    assert step(shop, "put-in", 3, device=DELL).status_code == 302
    assert places(app)[1:] == [("installed", 3), ("installed", 1)]


def test_old_one_that_is_gone_is_not_asked_about(app, shop):
    add_part(shop, **WEAK)
    for part_id in (3, 4):
        add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
        assert ("Throw away" in words(shop.get(f"/parts/{part_id}/put-in"))) == (part_id == 3)
        assert step(shop, "put-in", part_id).status_code == 302
    assert places(app)[1:] == [("thrown_away", 3), ("installed", 3), ("installed", 3)]


def test_answer_about_the_old_one_is_kept_after_a_mistake(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    form = read_form(shop, "/parts/3/put-in")
    del form["old"]
    answer = shop.post("/parts/3/put-in", data=form | {"seen": "old"})
    assert answer.status_code == 409 and "old" not in fields_in(answer, "/parts/3/put-in")


def test_put_in_tapped_twice(app, shop):
    add_part(shop, **WEAK)
    add_part(shop, name="New battery", price="35", where="here", device=LATITUDE)
    form = read_form(shop, "/parts/3/put-in")
    answers = [shop.post("/parts/3/put-in", data=form) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [302, 302]
    assert places(app)[1:] == [("thrown_away", 3), ("installed", 3)]


def test_weak_part_does_not_replace_itself(app, shop):
    add_part(shop, name="Spare battery", health="weak", price="5", where="here", device=DELL)
    form = read_form(shop, "/parts/2/put-in")
    answers = [shop.post("/parts/2/put-in", data=form) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [302, 302] and places(app)[1] == ("installed", 1)


@pytest.mark.parametrize(("fields", "page"), [
    ({"where": "ordered", "price": "5"}, "put-in"),
    ({"where": "installed", "device": DELL}, "put-in"),
    ({"where": "here", "price": "5"}, "take-out"),
    ({"where": "to_order"}, "take-out"),
])
def test_page_that_does_not_fit_leads_to_the_part(app, shop, fields, page):
    add_part(shop, **fields)
    assert shop.get(f"/parts/2/{page}").location == "/parts/2"
    before = saved_parts(app)
    form = read_form(shop, "/parts/2/edit") | {"price": "5", "device": LATITUDE, "taken_on": "2026-12-25"}
    answer = shop.post(f"/parts/2/{page}", data=form)
    assert answer.status_code == 409 and CHANGED in answer.text and saved_parts(app) == before


# The reminder about the specs


@pytest.mark.parametrize(("kind", "reminds"), [("drive", True), ("ram", True), ("battery", False)])
def test_reminder_about_the_specs(shop, kind, reminds):
    add_part(shop, name="Part", kind=kind, where="installed", device=ACER)

    def reminder(answer):
        page = shop.get(answer.location)
        assert ('href="/devices/1/edit"' in page.text) == ('specs of Dell 14"' in words(page))
        return re.findall(r"Check the specs of (.*?) \.", words(page))

    assert reminder(step(shop, "take-out", 2, price="5", device=DELL)) == (["Old Acer", 'Dell 14"'] if reminds else [])
    assert reminder(step(shop, "take-out", 2, price="5")) == (['Dell 14"'] if reminds else [])
    # Where it came from was changed long ago.
    assert reminder(step(shop, "put-in", 2, device=LATITUDE)) == (["Latitude E5430"] if reminds else [])
    assert "Check the specs" not in words(shop.get("/parts/2"))


def test_reminder_needs_a_move(shop):
    page = shop.get("/parts/1?moved=out")
    assert page.status_code == 200 and "Check the specs" not in words(page)
    stocked(shop)
    page = shop.get("/parts/1?moved=in")
    assert page.status_code == 200 and "Check the specs" not in words(page)


# Weak and dead parts


def test_warning_stays_until(app, shop):
    add_part(shop, **WEAK)
    assert warnings(shop, 3) == ["Battery is weak Order a new one The buyer knows"]
    assert lists(shop)["Weak or dead"] == ["Battery, weak In Latitude E5430"]
    page = shop.get("/devices/3")
    assert 'href="/parts/add?device=3&amp;kind=battery"' in page.text
    # A sale does not make it go away, but nothing can be ordered any more.
    sell(shop, 3)
    assert warnings(shop, 3) == ["Battery is weak The buyer knows"]
    answer = tell(shop, 2)
    assert (answer.status_code, answer.location) == (302, "/devices/3")
    assert warnings(shop, 3) == [] and "Weak or dead" not in lists(shop)
    assert "Health Weak, the buyer knows" in words(shop.get("/parts/2"))


def test_warning_comes_back_for_another_buyer(app, shop):
    add_part(shop, **WEAK)
    tell(shop, 2)
    step(shop, "take-out", 2, price="5", device=DELL)
    assert len(warnings(shop, 1)) == 1 and warnings(shop, 3) == []
    tell(shop, 2, device_id=1)
    sell(shop, 1)
    assert warnings(shop, 1) == []
    # It was brought back, and the next buyer knows nothing.
    undo_sale(shop, 1)
    assert len(warnings(shop, 1)) == 1


def test_warning_comes_back_when_it_gets_worse(shop):
    add_part(shop, **WEAK)
    tell(shop, 2)
    step(shop, "edit", 2, name="Old battery")
    assert warnings(shop, 3) == []
    step(shop, "edit", 2, health="dead")
    assert warnings(shop, 3) == ["Old battery is dead Order a new one The buyer knows"]


def test_warning_ends_with_a_new_part(app, shop):
    add_part(shop, **WEAK)
    answer = shop.get("/parts/add?device=3&kind=battery")
    form = fields_in(answer, "/parts/add").to_dict()
    assert (form["device"], form["kind"]) == (LATITUDE, "battery")
    shop.post("/parts/add", data=form | {"name": "New battery", "price": "35"})
    assert len(warnings(shop, 3)) == 1
    step(shop, "order", 3)
    arrive(shop, 3)
    step(shop, "put-in", 3)
    assert warnings(shop, 3) == []


def test_only_parts_inside_need_a_warning():
    def warns(**values):
        return needs_warning(Part(**{"state": "installed", "health": "weak", "buyer_told": False} | values))

    assert warns() and warns(health="dead")
    assert not warns(health="good") and not warns(buyer_told=True)
    assert not any(warns(state=state) for state in ("to_order", "ordered", "arrived", "in_stock", "sold", "thrown_away"))


def test_buyer_knows_from_an_old_page(app, shop):
    add_part(shop, **WEAK)
    form = fields_in(shop.get("/devices/3"), "/parts/2/told")
    step(shop, "edit", 2, health="dead")
    answer = shop.post("/parts/2/told", data=form)
    assert answer.status_code == 409 and CHANGED in answer.text and saved_parts(app)[1]["buyer_told"] is False
    form = fields_in(shop.get("/devices/3"), "/parts/2/told")
    assert [shop.post("/parts/2/told", data=form).location for _ in range(2)] == ["/devices/3"] * 2
    step(shop, "take-out", 2, price="5")
    answer = shop.post("/parts/2/told", data=form)
    assert answer.status_code == 409 and saved_parts(app)[1]["buyer_told"] is False


def test_buyer_of_a_part_in_stock(app, shop):
    add_part(shop, **WEAK)
    step(shop, "take-out", 2, price="5")
    answer = shop.post("/parts/2/told", data=read_form(shop, "/parts/2/edit"))
    assert answer.status_code == 409 and saved_parts(app)[1]["buyer_told"] is False


def test_nothing_to_order_for_a_device_in_the_pile(app, shop):
    add_part(shop, **WEAK)
    assert warnings(shop, 3) == ["Battery is weak Order a new one The buyer knows"]
    to_pile(app, 3)
    assert warnings(shop, 3) == ["Battery is weak The buyer knows"]


def test_part_name_shows_as_typed(shop):
    name = '<b>x</b>" onfocus="alert(1)'
    for kind in ("battery", "other"):
        add_part(shop, name=name, kind=kind, health="weak", where="installed", device=DELL)
    add_part(shop, name=name, price="5", where="here", device=DELL)
    for address in (
        "devices/1", "parts", "parts/2/take-out", "parts/4/put-in", "devices/1/sale", "devices/1/delete",
    ):
        page = shop.get(f"/{address}").text
        assert "<b>x" not in page and '" onfocus="' not in page and "&lt;b&gt;x" in page, address


# The parts and the money of a device


def test_parts_of_a_device(app, shop):
    assert part_rows(shop, 1) == []
    add_part(shop, **WEAK | {"device": DELL})
    add_part(shop, name="Screen", kind="screen", device=DELL, price="35")
    add_part(shop, name="Fan", kind="cooling", device=DELL)
    add_part(shop, name="Keyboard", kind="keyboard", device=DELL, price="12", where="ordered")
    add_part(shop, name="New battery", device=DELL, price="20", where="here")
    step(shop, "put-in", 6)
    add_part(shop, name="Case", kind="case", device=DELL, price="8.50", where="here")
    # The one that was thrown away is last. It has no cost, so nothing else on the page leads to it.
    assert part_rows(shop, 1) == [
        "Screen To order, 35 EUR", "Fan To order", "Keyboard Ordered, 12 EUR", "New battery Installed",
        "Case Arrived, 8.50 EUR", "Battery, weak Thrown away",
    ]
    page = shop.get("/devices/1").text
    assert 'href="/parts/2"' in page and 'href="/parts/add?device=1">Add part</a>' in page
    # Lines of parts lead there too.
    assert re.search(r'<a href="/parts/6">\s*<span class="what">New battery</span>', page)


def test_sold_device_takes_no_new_part(shop):
    sell(shop, 2)
    page = shop.get("/devices/2").text
    assert part_rows(shop, 2) == ["SSD Installed"] and "/parts/add" not in page
    sell(shop, 1)
    assert "<h2>Parts" not in shop.get("/devices/1").text


def test_added_part_leads_back_to_its_device(shop):
    form = fields_in(shop.get("/parts/add?device=1"), "/parts/add").to_dict() | {"name": "Battery"}
    wrong = shop.post("/parts/add", data=form | {"name": ""})
    form = fields_in(wrong, "/parts/add").to_dict() | {"name": "Battery"}
    assert shop.post("/parts/add", data=form).location == "/devices/1"
    form = fields_in(shop.get("/parts/add?device=1"), "/parts/add").to_dict() | {"name": "Fan", "device": ""}
    assert shop.post("/parts/add", data=form).location == "/parts"


def test_expected_profit_with_and_without(shop):
    step(shop, "take-out", price="15", device=DELL)
    submit(shop, "/devices/1/expected", price="120", currency="EUR")
    page = words(shop.get("/devices/1"))
    assert "Expected profit +70 EUR" in page and "to order" not in page
    add_part(shop, device=DELL, price="35")
    page = words(shop.get("/devices/1"))
    assert "Expected profit +70 EUR With 1 part to order +35 EUR" in page
    add_part(shop, name="Fan", kind="cooling", device=DELL, price="5")
    assert "With 2 parts to order +30 EUR" in words(shop.get("/devices/1"))
    # Nobody knows this price yet, so the page names it and leaves it out.
    add_part(shop, name="Screen", kind="screen", device=DELL)
    page = words(shop.get("/devices/1"))
    assert "With 2 parts to order +30 EUR Screen has no price yet, so it is not in this." in page
    add_part(shop, name="Case", kind="case", device=DELL)
    assert "Screen, Case have no price yet, so they are not in this." in words(shop.get("/devices/1"))


def test_only_a_part_without_a_price_is_to_order(shop):
    submit(shop, "/devices/1/expected", price="120", currency="EUR")
    add_part(shop, name="Screen", kind="screen", device=DELL)
    page = words(shop.get("/devices/1"))
    # The same profit twice would look as if the part was free.
    assert "Expected profit +85 EUR Screen has no price yet, so it is not in this." in page and "With 1" not in page


def test_sell_page_leaves_out_what_is_not_in_it(app, shop):
    add_part(shop, device=DELL, price="35", where="ordered")
    add_part(shop, name="Fan", kind="cooling", device=DELL, price="5", where="here")
    add_part(shop, name="Screen", kind="screen", device=DELL, price="40")
    assert cost(shop, 1) == "75 EUR"
    page = words(shop.get("/devices/1/sale"))
    assert "Break-even price: 35 EUR" in page
    assert "Battery is not in it yet. It goes to stock." in page and "Fan is not in it yet. It goes to stock." in page
    assert "Screen is not in it yet. It stays on the shopping list." in page and "SSD" not in page
    sell(shop, 1)
    assert "Profit +85 EUR" in words(shop.get("/devices/1"))
    assert places(app)[1:] == [("ordered", None), ("in_stock", None), ("to_order", None)]
    page = words(shop.get("/devices/1/sale"))
    assert "Break-even price: 35 EUR" in page and "not in it yet" not in page


def test_old_sell_page_says_what_goes_to_stock(app, shop):
    old = read_form(shop, "/devices/1/sale") | {"price": "120", "sold_on": "2026-12-25"}
    add_part(shop, device=DELL, price="35", where="ordered")
    answer = shop.post("/devices/1/sale", data=old)
    assert answer.status_code == 409 and "This device was changed in the meantime." in words(answer)
    assert "Battery is not in it yet. It goes to stock." in words(answer)
    assert places(app)[1] == ("ordered", 1) and "Sold for" not in words(shop.get("/devices/1"))
    # From a new page it works, also with a double tap. A part that was inside does not matter.
    form = read_form(shop, "/devices/1/sale") | {"price": "120", "sold_on": "2026-12-25"}
    add_part(shop, name="Fan", kind="cooling", where="installed", device=DELL)
    assert [shop.post("/devices/1/sale", data=form).status_code for _ in range(2)] == [302, 302]
    assert places(app)[1] == ("ordered", None)


def test_old_sell_page_after_a_part_was_ordered(app, shop):
    add_part(shop, device=DELL, price="35")
    old = read_form(shop, "/devices/1/sale") | {"price": "120", "sold_on": "2026-12-25"}
    step(shop, "order", 2)
    # The page said that it stays on the shopping list.
    assert shop.post("/devices/1/sale", data=old).status_code == 409 and places(app)[1] == ("ordered", 1)


def test_old_sell_page_after_a_part_was_put_in(app, shop):
    add_part(shop, device=DELL, price="35", where="ordered")
    old = read_form(shop, "/devices/1/sale") | {"price": "120", "sold_on": "2026-12-25"}
    arrive(shop, 2)  # It goes to stock all the same, so this page is still right.
    fresh = read_form(shop, "/devices/1/sale")
    assert fresh["seen"] == old["seen"]
    step(shop, "put-in", 2)  # Now the device costs more than the page showed.
    answer = shop.post("/devices/1/sale", data=old)
    assert answer.status_code == 409 and "This device was changed in the meantime." in words(answer)
    assert "Break-even price: 70 EUR" in words(answer) and places(app)[1] == ("installed", 1)


def test_old_sell_page_names_other_parts(app, shop):
    add_part(shop, device=DELL, price="35", where="here")
    old = read_form(shop, "/devices/1/sale") | {"price": "120", "sold_on": "2026-12-25"}
    step(shop, "put-in", 2)
    add_part(shop, name="Fan", kind="cooling", device=DELL, price="5", where="here")
    # One part is still not in it, but the page named the battery and not the fan.
    assert shop.post("/devices/1/sale", data=old).status_code == 409 and places(app)[2] == ("arrived", 1)


def test_parts_worth_more_than_the_device(shop):
    step(shop, "take-out", price="40", device=DELL)
    for address in ("/devices/2", "/devices/2/sale", "/?device=2"):
        page = words(shop.get(address))
        assert re.search(r"Break-even price:? 0 EUR", page), address
        assert "Its parts were worth 5 EUR more than it cost." in page, address
    assert "Its parts were worth" not in words(shop.get("/devices/1"))
    assert cost_lines(shop, 2) == ["Price 35", "SSD, taken out -40"]
    home = shop.get("/").text
    row = re.search(r'id="device-2".*?</a>', home, re.S)[0]
    assert '<span class="amount">0</span>' in row
    # The totals still know the real number.
    assert "105 EUR" in home and "105 EUR" in words(shop.get("/money"))
    assert "Old Acer 0 " in words(shop.get("/money")) and "-5" not in words(shop.get("/money"))
    sell(shop, 2, price="10")
    assert "Profit +15 EUR" in words(shop.get("/devices/2"))


def test_sell_page_below_zero_only_without_what_is_coming(shop):
    step(shop, "take-out", price="40")
    add_part(shop, device=ACER, price="20", where="ordered")
    assert cost(shop, 2) == "15 EUR" and "Its parts were worth" not in words(shop.get("/devices/2"))
    page = words(shop.get("/devices/2/sale"))
    assert "Break-even price: 0 EUR" in page and "Its parts were worth 5 EUR more than it cost." in page


def test_parts_of_a_device_without_a_price(shop):
    add_device(shop, model="Unknown")
    add_part(shop, name="RAM", kind="ram", where="installed", device="4")
    step(shop, "take-out", 2, price="10")
    page = words(shop.get("/devices/4"))
    assert "Costs so far 0 EUR" in page and "No price noted yet." in page
    assert "Its parts were worth 10 EUR more than you spent on it so far." in page


def test_lot_page_shows_no_cost_below_zero(owner):
    add_lot(owner)
    add_part(owner, name="SSD", kind="drive", where="installed", device="4")
    step(owner, "take-out", price="35.50", device="1")
    page = words(owner.get("/lots/1"))
    assert "Old Acer Cost 0 " in page and 'Dell 14" Cost 65.50 ' in page and "-5.50" not in page
    assert "Paid 120 EUR" in page


def test_lot_page_shows_no_cost_below_zero_after_a_sale(owner):
    add_lot(owner)
    add_part(owner, name="SSD", kind="drive", where="installed", device="4")
    step(owner, "take-out", price="35.50")
    sell(owner, 4, price="20")
    page = words(owner.get("/lots/1"))
    assert "Cost 0, sold for 20. Its parts were worth 5.50 more than it cost." in page and "-5.50" not in page
    sell(owner, 1)
    assert 'Cost 30, sold for 120 ' in words(owner.get("/lots/1")) + " "


def test_total_beside_the_lot_name_stays(owner):
    add_lot(owner)
    add_cost(owner, "/lots/1", price="20")
    add_part(owner, name="SSD", kind="drive", where="installed", device="4")

    def total():
        found = re.search(r'<h2 class="group-title">(.*?)</h2>', owner.get("/?group=lot").text, re.S)
        return plain(found[1])

    assert total() == "December laptops 140 EUR"
    step(owner, "take-out", price="40")  # In stock now, but it was paid with the lot.
    assert total() == "December laptops 140 EUR"
    add_part(owner, device="1", price="35", where="ordered")
    assert total() == "December laptops 175 EUR"


def test_total_beside_a_lot_without_a_price(owner):
    add_lot(owner, price="")
    page = words(owner.get("/?group=lot"))
    assert "December laptops" in page and "December laptops 0 EUR" not in page
    add_cost(owner, "/lots/1", price="20")
    assert "December laptops 20 EUR" in words(owner.get("/?group=lot"))


def test_tied_up_is_never_below_zero(owner):
    add_device(owner, model="Old Acer", price="35", currency="EUR")
    add_device(owner, model="Mine", price="50", currency="EUR")
    change_status(owner, 2, status="kept")
    add_part(owner, name="SSD", kind="drive", where="installed", device="1")
    hint = "Your parts brought in 5 EUR more than your devices cost."
    for address in ("/", "/money"):
        assert "Your parts" not in words(owner.get(address))
    step(owner, "take-out", price="40", device="2")
    for address in ("/", "/money"):
        page = words(owner.get(address))
        assert "Tied up 0 EUR" in page and hint in page and "-5" not in page, address


def test_bar_leaves_out_a_device_below_zero(shop):
    step(shop, "take-out", price="40", device=DELL)
    bar = re.search(r'<svg class="tied-bar".*?</section>', shop.get("/").text, re.S)[0]
    widths = re.findall(r'<svg x="([\d.]+)%" width="([\d.]+)%"', bar)
    names = [html.unescape(name).split(",")[0] for name in re.findall(r"<title>(.*?)</title>", bar)]
    assert names == ['Dell 14"', "Latitude E5430"]
    assert widths == [("0.00", "68.18"), ("68.18", "31.82")]


# The price of a move


def test_change_the_price_of_a_move(app, shop):
    step(shop, "take-out", price="15", device=DELL)
    page = shop.get("/parts/1")
    assert 'href="/moves/1/edit">Change this price</a>' in page.text
    form = read_form(shop, "/moves/1/edit")
    assert form["price"] == "15"
    assert "This comes off the cost of Old Acer and moves with the part." in words(shop.get("/moves/1/edit"))
    answer = shop.post("/moves/1/edit", data=form | {"price": "10"})
    assert (answer.status_code, answer.location) == (302, "/parts/1")
    assert (cost(shop, 1), cost(shop, 2)) == ("45 EUR", "25 EUR")
    # A double tap is fine, but an old page does not bring back an old price.
    assert shop.post("/moves/1/edit", data=form | {"price": "10"}).status_code == 302
    answer = shop.post("/moves/1/edit", data=form | {"price": "12"})
    assert answer.status_code == 409 and CHANGED in answer.text and moves(app)[0][2] == 1000


@pytest.mark.parametrize(("fields", "message"), [
    ({"price": ""}, NO_AMOUNT), ({"currency": "USD"}, "Type the rate, such as 61.5."),
])
def test_mistake_in_the_price_of_a_move(app, shop, fields, message):
    stocked(shop)
    form = read_form(shop, "/moves/1/edit") | fields
    answer = shop.post("/moves/1/edit", data=form)
    assert answer.status_code == 422 and message in answer.text and moves(app)[0][2] == 1500


def test_price_of_a_move_says_which_profit_changes(shop):
    step(shop, "take-out", price="15", device=DELL)
    assert "profit" not in words(shop.get("/moves/1/edit"))
    sell(shop, 1)
    page = words(shop.get("/moves/1/edit"))
    assert 'This price counts in the profit of Dell 14" in December 2026.' in page and page.count("profit") == 1
    sell(shop, 2)
    page = words(shop.get("/moves/1/edit"))
    assert "This price counts in the profit of Old Acer in December 2026." in page and page.count("profit") == 2
    step_answer = shop.post("/moves/1/edit", data=read_form(shop, "/moves/1/edit") | {"price": "10"})
    assert step_answer.status_code == 302 and "Profit +75 EUR" in words(shop.get("/devices/1"))


def test_price_of_a_move_counts_for_its_two_devices(shop):
    step(shop, "take-out", price="15", device=DELL)
    step(shop, "take-out", price="12", device=LATITUDE)
    for device in (1, 2, 3):
        sell(shop, device)

    def named(move):
        return set(re.findall(r"profit of (.*?) in December", words(shop.get(f"/moves/{move}/edit"))))

    assert (named(1), named(2)) == ({"Old Acer", 'Dell 14"'}, {'Dell 14"', "Latitude E5430"})


def test_move_that_does_not_exist(app, shop):
    for address in ("/moves/1/edit", "/moves/99999999999999999999/edit", "/parts/9/take-out", "/parts/9/put-in"):
        assert shop.get(address).status_code == 404
    stocked(shop)
    form = read_form(shop, "/moves/1/edit")
    step(shop, "delete")
    assert shop.post("/moves/1/edit", data=form).status_code == 404


# Old tabs


def test_old_page_after_a_sale(app, shop):
    # The part has not moved, but its costs are in the profit of a month now.
    old = {name: read_form(shop, f"/parts/1/{name}") for name in ("edit", "delete")}
    sell(shop, 2)
    for name, form in old.items():
        assert shop.post(f"/parts/1/{name}", data=form | {"name": "Other"}).status_code == 409, name
    assert [part["name"] for part in saved_parts(app)] == ["SSD"]


def test_old_page_after_the_sale_of_an_earlier_device(app, shop):
    # What it was taken out for is in the profit of the Acer now.
    step(shop, "take-out", price="15", device=DELL)
    old = read_form(shop, "/moves/1/edit")
    sell(shop, 2)
    answer = shop.post("/moves/1/edit", data=old | {"price": "10"})
    assert answer.status_code == 409 and moves(app)[0][2] == 1500


def test_old_page_after_another_price_of_a_move(app, shop):
    step(shop, "take-out", price="15", device=DELL)
    old = {name: read_form(shop, f"/parts/1/{name}") for name in ("take-out", "delete")}
    shop.post("/moves/1/edit", data=read_form(shop, "/moves/1/edit") | {"price": "10"})
    for name, form in old.items():
        assert shop.post(f"/parts/1/{name}", data=form | {"price": "15"}).status_code == 409, name
    assert places(app) == [("installed", 1)] and len(moves(app)) == 1


def test_old_delete_page_of_a_device_keeps_what_is_new(app, shop):
    def changes():
        yield lambda: add_part(shop, device=DELL, price="35", where="ordered")
        yield lambda: step(shop, "edit", 2, price="30")
        yield lambda: add_cost(shop, "/devices/1", price="5")
        yield lambda: shop.post("/costs/1/edit", data=read_form(shop, "/costs/1/edit") | {"price": "6"})
        yield lambda: edit(shop, 1, price="40")
        yield lambda: sell(shop, 1)

    for change in changes():
        old = read_form(shop, "/devices/1/delete")
        change()
        answer = shop.post("/devices/1/delete", data=old)
        assert answer.status_code == 409 and "This device was changed in the meantime." in answer.text
        assert count_devices(app) == 3
    # The page now shows how it is, so the same button works.
    assert "Its own costs of 6 EUR are deleted too." in words(answer)
    assert shop.post("/devices/1/delete", data=fields_in(answer, "/devices/1/delete")).location == "/"
    assert count_devices(app) == 2


def test_old_delete_page_after_only_a_sale(app, shop):
    old = read_form(shop, "/devices/1/delete")
    sell(shop, 1)
    assert shop.post("/devices/1/delete", data=old).status_code == 409 and count_devices(app) == 3


def test_old_delete_page_does_not_know_the_lot(app, owner):
    add_lot(owner, models=("Dell", "Acer", "Aspire"))

    def changes():
        yield lambda: add_cost(owner, "/lots/1", price="50")
        yield lambda: owner.post("/costs/1/edit", data=read_form(owner, "/costs/1/edit") | {"price": "60"})
        # Without the others it is the last one, and the lot goes with it.
        yield lambda: submit(owner, "/devices/1/delete")
        yield lambda: submit(owner, "/devices/2/delete")

    for change in changes():
        old = read_form(owner, "/devices/3/delete")
        change()
        answer = owner.post("/devices/3/delete", data=old)
        assert answer.status_code == 409 and "This device was changed in the meantime." in answer.text
    assert "so the lot and its costs are deleted too" in words(answer) and count_devices(app) == 1


def test_old_delete_page_of_what_is_now_the_last_device(app, owner):
    # With a price per device, its own price stays as it is when the other one goes.
    add_lot(owner, models=("Dell", "Acer"), shares=("10", "10"), mode="each", price="")
    add_cost(owner, "/lots/1", price="50")
    old = read_form(owner, "/devices/2/delete")
    submit(owner, "/devices/1/delete")
    answer = owner.post("/devices/2/delete", data=old)
    assert answer.status_code == 409 and "so the lot and its costs are deleted too" in words(answer)


def test_old_delete_page_after_the_lot_got_a_total(app, owner):
    add_lot(owner, models=("Dell", "Acer"), shares=("10", "10"), mode="each", price="")
    old = read_form(owner, "/devices/2/delete")
    assert "December laptops then costs 10 EUR less." in words(owner.get("/devices/2/delete"))
    with app.app_context():
        get_db().get(Lot, 1).total_cents = 2000
        get_db().commit()
    answer = owner.post("/devices/2/delete", data=old)
    assert answer.status_code == 409 and "Its share of 10 EUR goes to the other device" in words(answer)


# Deleting a device whose parts are somewhere else


def test_device_whose_parts_moved_on_stays(app, shop):
    add_part(shop, name="RAM", kind="ram", where="installed", device=ACER)
    old = read_form(shop, "/devices/2/delete")
    step(shop, "take-out", price="15", device=DELL)
    page = shop.get("/devices/2/delete")
    assert 'It cannot be deleted, because its SSD is in Dell 14".' in words(page)
    assert "<form" not in page.text.split("<main>")[1] and 'href="/parts/1"' in page.text
    assert "Delete for good" not in page.text and "This cannot be undone" not in page.text
    step(shop, "take-out", 2, price="5")
    assert 'because its SSD is in Dell 14", and its RAM is in stock.' in words(shop.get("/devices/2/delete"))
    # The other way around: without the Dell, nobody would have paid the Acer.
    assert "It cannot be deleted, because its SSD is from Old Acer." in words(shop.get("/devices/1/delete"))
    for form in (old, {"csrf_token": old["csrf_token"]}):
        answer = shop.post("/devices/2/delete", data=form)
        assert answer.status_code == 409 and "It cannot be deleted" in words(answer)
    assert count_devices(app) == 3


def test_why_a_device_stays_after_the_old_part_was_thrown_away(shop):
    add_part(shop, name="Battery", health="weak", where="installed", device=ACER)
    step(shop, "take-out", 2, price="5", device=DELL)
    add_part(shop, name="New battery", price="35", where="here", device=DELL)
    step(shop, "put-in", 3)
    assert "because its Battery was thrown away." in words(shop.get("/devices/2/delete"))


def test_why_a_device_stays_names_the_other_one(shop):
    # From the Acer into the Dell, then out of the Dell and back in.
    step(shop, "take-out", price="15", device=DELL)
    stocked(shop)
    step(shop, "put-in", device=DELL)
    assert "because its SSD is from Old Acer." in words(shop.get("/devices/1/delete"))


def test_device_can_go_when_its_part_is_back(app, shop):
    stocked(shop)
    step(shop, "put-in", device=ACER)
    assert submit(shop, "/devices/2/delete").location == "/" and saved_parts(app) == [] and moves(app) == []


# The rest


@pytest.fixture
def pages(shop):
    """Every page of this kind, with something on it."""
    add_part(shop, **WEAK)
    stocked(shop)
    return ("/parts/2/take-out", "/parts/1/put-in", "/moves/1/edit")


def test_forms_are_not_kept_by_the_browser(shop, pages):
    for address in pages:
        answer = shop.get(address)
        assert answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store"
    for address in (*pages, "/devices/3", "/parts"):
        assert " style=" not in shop.get(address).text


def test_pages_need_a_login(app, shop, pages):
    stranger = app.test_client()
    before = saved_parts(app)
    form = {"csrf_token": read_token(stranger.get("/login"))}
    for address in pages:
        assert stranger.get(address).location.startswith("/login")
    for address in (*pages, "/parts/2/told"):
        assert stranger.post(address, data=form).location.startswith("/login")
        assert shop.post(address).status_code == 400  # Without the hidden value of a form.
    assert saved_parts(app) == before


def test_move_in_the_home_currency(app, client):
    first_start(client, currency="MKD")
    euros = {"currency": "EUR", "rate": "61.5", "rate_for": "EUR"}
    add_device(client, price="35", **euros)
    add_part(client, name="SSD", kind="drive", where="installed", device="1")
    step(client, "take-out", price="40", **euros)
    assert "Its parts were worth 307.50 MKD more than it cost." in words(client.get("/devices/1"))
    assert "40 EUR (2,460 MKD)" in words(client.get("/parts/1"))
    assert f"Taken out of Dell 14\" {day_text(today())}" in words(client.get("/parts/1"))


def test_pages_do_not_read_every_part_on_its_own(app, shop):
    with app.app_context():
        engine = get_db().get_bind()
    asked = []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))

    def reads(address):
        asked.clear()
        assert shop.get(address).status_code == 200
        return len(asked)

    addresses = ("/parts", "/parts/1/take-out")
    add_part(shop, **WEAK)
    few = [reads(address) for address in addresses]
    for device_id in range(4, 12):
        add_device(shop, model=f"Laptop {device_id}", price="35", currency="EUR")
        add_part(shop, **WEAK | {"device": str(device_id)})
    assert [reads(address) for address in addresses] == few
