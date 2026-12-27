import re
from datetime import date

import pytest
from conftest import (
    add_device,
    add_lot,
    change_status,
    count_devices,
    count_lots,
    edit,
    fields_in,
    first_start,
    saved,
    saved_lot,
    sell,
    shares,
    shown,
    submit,
    words,
)

from refurblog.database import get_db
from refurblog.lot_store import change_lot
from refurblog.models import Lot
from refurblog.sale_store import sell_device

EDIT = "/lots/1/edit"
EACH = {"mode": "each", "price": ""}
CHANGED = "This lot was changed in the meantime. Open it again."
HINT = "Empty a share to split the rest evenly."
STAYS = "stays in your list, but without a price."


def open_edit(client):
    return fields_in(client.get(EDIT), EDIT)


def send(client, form, do="save", **changes):
    """Press one of the buttons, after typing these changes. A list fills in one text per row."""
    form = form.copy()
    for name, value in ({"do": do} | changes).items():
        form.setlist(name, value if isinstance(value, list) else [value])
    return client.post(EDIT, data=form)


def press(client, form, do, **changes):
    """Press a button that does not save. Returns the form that is on the page then."""
    answer = send(client, form, do, **changes)
    assert answer.status_code == 200
    return fields_in(answer, EDIT)


def add_row(client, form, model="New one", share=""):
    """Press "Add another device" and fill in the new row."""
    form = press(client, form, "row")
    for name, text in {"row_model": model, "row_share": share}.items():
        form.setlist(name, [*form.getlist(name)[:-1], text])
    return form


def everything(app):
    """All that is saved about the first lot and about every device."""
    return saved_lot(app), [saved(app, place) for place in range(1, count_devices(app) + 1)]


def in_lot(app):
    with app.app_context():
        return [device.id for device in get_db().get(Lot, 1).devices]


# Opening and saving


def test_lot_page_leads_to_edit_and_edit_to_delete(owner):
    add_lot(owner)
    assert f'href="{EDIT}"' in owner.get("/lots/1").text
    page = owner.get(EDIT)
    assert 'href="/lots/1/delete"' in page.text and "Edit December laptops" in words(page)
    assert "What to add" not in page.text and "Delete lot" not in owner.get("/lots/add").text


@pytest.mark.parametrize("fields", [
    {},
    {"shares": ["45", "", "", ""]},
    {"price": "100", "models": ("Dell", "Acer", "HP")},  # 33.33, 33.33 and 33.34
    {"price": "1234.50", "currency": "EUR", "bought_from": "Pazar3", "note": "\r\nTwo\r\nlines", "bought_on": "2026-12-19"},
    {"currency": "MKD", "rate": "61.123456", "rate_for": "MKD"},
    {"shares": ["30", "", "40", "0"], **EACH},
    {"price": ""},
    {"price": "0"},
    {"status": "on_the_way"},
])
def test_saving_without_a_change_changes_nothing(app, owner, fields):
    assert add_lot(owner, **fields).status_code == 302
    before = everything(app)
    answer = send(owner, open_edit(owner))
    assert answer.status_code == 302 and answer.location == "/lots/1"
    assert everything(app) == before


def test_edit_starts_with_the_saved_values(client):
    first_start(client, currency="MKD")
    typed = {
        "name": "December laptops", "bought_from": "Pazar3", "bought_on": "2026-12-19", "mode": "total",
        "price": "1,234.50", "currency": "EUR", "rate": "61.5", "rate_for": "EUR", "note": "Hello",
    }
    add_lot(client, **typed)
    form = open_edit(client)
    assert {name: form[name] for name in typed} == typed
    assert form.getlist("row_device") == ["1", "2", "3", "4"]
    assert form.getlist("row_model") == ['Dell 14"', 'Aspire 3 17"', "Latitude E5430", "Old Acer"]


def test_name_of_a_saved_device_is_its_brand_and_model(owner):
    add_lot(owner, ("E5430",))
    edit(owner, 1, brand="Dell")
    assert open_edit(owner).getlist("row_model") == ["Dell E5430"]


def test_every_field_can_be_changed(app, owner):
    add_lot(owner)
    answer = send(
        owner, open_edit(owner), name="Phones", bought_from="Pazar3", bought_on="2026-12-19",
        price="7.380", currency="MKD", rate="61.5", rate_for="MKD", note="Hello",
    )
    assert answer.location == "/lots/1"
    lot = saved_lot(app)
    del lot["form_key"]
    assert lot == {
        "id": 1, "name": "Phones", "bought_from": "Pazar3", "bought_on": date(2026, 12, 19),
        "total_cents": 738000, "currency": "MKD", "rate": 61_500_000, "note": "Hello",
    }
    assert shares(app) == [184500] * 4 and saved(app)["number"] == "20261225-01"


def test_mistake_keeps_what_was_typed(app, owner):
    add_lot(owner)
    before = everything(app)
    form = press(owner, open_edit(owner), "take-3")
    answer = send(owner, form, name="", bought_from="Pazar3", row_share=["45", "", ""])
    assert answer.status_code == 422 and "Not saved yet." in words(answer) and everything(app) == before
    again = fields_in(answer, EDIT)
    assert (again["name"], again["bought_from"], again.getlist("row_share")) == ("", "Pazar3", ["45", "", ""])
    assert send(owner, again, name="Phones").status_code == 302
    assert shares(app) == [4500, 3750, 3750]


def test_edit_is_not_kept_by_the_browser(owner):
    add_lot(owner)
    for address in ("/lots/add", EDIT):
        assert owner.get(address).headers["Cache-Control"] == "no-store"
    assert send(owner, open_edit(owner), name="").headers["Cache-Control"] == "no-store"


# Shares


def test_even_shares_are_shown_empty(app, owner):
    add_lot(owner)
    page = owner.get(EDIT)
    form = fields_in(page, EDIT)
    assert form.getlist("row_share") == [""] * 4 and HINT not in words(page)
    assert send(owner, form, price="200").status_code == 302 and shares(app) == [5000] * 4


def test_own_shares_are_shown(app, owner):
    add_lot(owner, shares=["45", "", "", ""])
    page = owner.get(EDIT)
    form = fields_in(page, EDIT)
    assert form.getlist("row_share") == ["45", "25", "25", "25"] and HINT in words(page)
    assert HINT in words(send(owner, form, "row"))  # A new row without anything typed does not count.
    answer = send(owner, form, price="200")
    assert answer.status_code == 422
    assert "The shares add up to 120, but the total is 200." in words(answer) and HINT in words(answer)
    answer = send(owner, form, price="200", row_share=["45", "25", "25", ""])
    assert answer.status_code == 302 and shares(app) == [4500, 2500, 2500, 10500]


def test_no_hint_while_a_share_is_empty(owner):
    page = add_lot(owner, shares=["45", "", "", ""], do="row")
    assert HINT not in words(page)
    assert HINT not in words(owner.get("/lots/add"))


def test_even_shares_with_the_leftover_cent_in_the_middle(app, owner):
    # The device that was there first comes first in the lot, but was last in the form.
    add_device(owner, got_on="2026-12-25")
    add_lot(
        owner, ("Acer", "HP", "Dell"), price="100",
        row_device=["", "", "1"], row_type=["laptop"] * 3, row_share=[""] * 3,
    )
    assert shares(app) == [3334, 3333, 3333]
    before = everything(app)
    form = open_edit(owner)
    assert form.getlist("row_share") == [""] * 3
    assert send(owner, form).status_code == 302 and everything(app) == before


# Devices


def test_new_row_in_an_old_lot(app, owner):
    add_lot(owner)
    form = add_row(owner, open_edit(owner))
    assert form.getlist("row_device") == ["1", "2", "3", "4", ""]
    assert send(owner, form, got_on="2026-12-25").status_code == 302
    assert shares(app) == [2400] * 5
    assert (saved(app, 5)["number"], saved(app, 5)["model"]) == ("20261225-05", "New one")


def test_status_and_date_are_only_for_new_rows(app, owner):
    add_lot(owner)
    form = open_edit(owner)
    # The page hides both without a new row, so a mistake there would be a riddle.
    assert send(owner, form, status="nonsense", got_on="").status_code == 302
    assert send(owner, form, got_on="2026-12-01").status_code == 302
    assert saved(app)["status"] == "arrived" and saved(app)["got_on"] == date(2026, 12, 25)
    form = add_row(owner, form)
    answer = send(owner, form, status="nonsense")
    assert answer.status_code == 422 and "Pick a status." in words(answer)
    assert send(owner, form, status="on_the_way", got_on="").status_code == 302
    assert (saved(app)["status"], saved(app, 5)["status"]) == ("arrived", "on_the_way")


def test_double_tap_adds_the_new_row_once(app, owner):
    add_lot(owner)
    form = add_row(owner, press(owner, open_edit(owner), "take-0"))
    assert [send(owner, form).location for _ in range(2)] == ["/lots/1"] * 2
    assert in_lot(app) == [2, 3, 4, 5] and count_devices(app) == 5


def test_take_out(app, owner):
    add_lot(owner, bought_on="2026-12-19")
    answer = send(owner, open_edit(owner), "take-1")
    form = fields_in(answer, EDIT)
    assert f'Aspire 3 17" {STAYS}' in words(answer) and words(answer).count(STAYS) == 1
    assert form.getlist("row_device") == ["1", "3", "4"] and shares(app) == [3000] * 4
    # Another button does not forget it.
    form = press(owner, form, "row")
    assert send(owner, form).status_code == 302
    assert in_lot(app) == [1, 3, 4] and shares(app) == [4000] * 3
    device = saved(app, 2)
    assert (device["lot_id"], device["price_cents"], device["number"]) == (None, None, "20261225-02")
    assert device["bought_on"] == date(2026, 12, 19)
    assert shown(owner, "Lot", 2) is None and shown(owner, "Price", 2) == "Not noted"


def test_take_out_and_put_back_before_saving(app, owner):
    add_lot(owner, shares=["45", "", "", ""])
    before = everything(app)
    answer = send(owner, open_edit(owner), "take-0")
    options = re.findall(r'<option value="(\d+)">([^<]*)</option>', answer.text.split('name="bring"')[1])
    assert options == [("1", "Dell 14&#34; (20261225-01)")]
    answer = send(owner, fields_in(answer, EDIT), "bring", bring="1")
    form = fields_in(answer, EDIT)
    assert STAYS not in words(answer) and form.getlist("row_device") == ["2", "3", "4", "1"]
    assert send(owner, form).status_code == 302 and everything(app) == before


@pytest.mark.parametrize("fields", [
    {"shares": ["45", "35", "20", "20"]},
    {"shares": ["30", "40", "", "0"], **EACH},
    {},
])
def test_two_devices_taken_out_and_put_back(app, owner, fields):
    # Each one gets back the share or price it had.
    add_lot(owner, **fields)
    before = everything(app)
    form = open_edit(owner)
    for do in ("take-0", "take-0"):
        form = press(owner, form, do)
    for device_id in ("2", "1"):
        form = press(owner, form, "bring", bring=device_id)
    assert send(owner, form).status_code == 302 and everything(app) == before


def test_devices_of_the_lot_are_not_offered(owner):
    add_lot(owner)
    assert 'name="bring"' not in owner.get(EDIT).text
    add_lot(owner, ("In another lot",))
    add_device(owner, model="Single")
    options = re.findall(r'<option value="(\d+)">', owner.get(EDIT).text.split('name="bring"')[1])
    assert options == ["6"]


def test_put_in_a_device_you_already_have(app, owner):
    add_device(owner, model="Single", price="80", currency="EUR", got_on="2026-12-25")
    add_lot(owner, ("Dell",))
    with app.app_context():
        lot_id = get_db().get(Lot, 1).id
    form = press(owner, open_edit(owner), "bring", bring="1")
    assert form.getlist("row_model") == ["Dell", "Single"]
    for _ in range(2):  # also with a double tap
        assert send(owner, form).status_code == 302
    assert saved(app)["lot_id"] == lot_id and shares(app) == [6000, 6000]


def test_put_in_and_taken_out_again_before_saving(app, owner):
    # It was never in this lot, so it keeps its price.
    add_device(owner, model="Single", price="80", currency="EUR", got_on="2026-12-25")
    add_lot(owner, ("Dell",))
    before = everything(app)
    form = press(owner, open_edit(owner), "bring", bring="1")
    answer = send(owner, form, "take-1")
    assert STAYS not in words(answer)
    assert send(owner, fields_in(answer, EDIT)).status_code == 302 and everything(app) == before


def test_all_devices_taken_out(app, owner):
    add_lot(owner, ("Dell",))
    answer = send(owner, press(owner, open_edit(owner), "take-0"))
    assert answer.status_code == 422 and "Add at least one device." in words(answer) and in_lot(app) == [1]


def test_taken_out_because_it_came_before_the_lot(app, owner):
    # The purchase date moves past the day the first one came. Taken out, it keeps the old date,
    # because nobody gets a device before buying it.
    add_lot(owner, ("Dell", "Acer"), bought_on="2026-12-19", status="on_the_way")
    change_status(owner, 1, status="arrived", got_on="2026-12-20")
    answer = send(owner, open_edit(owner), bought_on="2026-12-23")
    assert answer.status_code == 422
    assert "You got this device before the purchase date of the lot." in words(answer)
    assert send(owner, press(owner, fields_in(answer, EDIT), "take-0")).status_code == 302
    assert saved_lot(app)["bought_on"] == date(2026, 12, 23)
    assert saved(app)["bought_on"] == date(2026, 12, 19)
    assert edit(owner, 1).status_code == 302


@pytest.mark.parametrize("ids", [["x"], ["1", ""], ["-1"]])
def test_hidden_ids_that_no_browser_sends(app, owner, ids):
    add_lot(owner)
    before = everything(app)
    assert send(owner, open_edit(owner), "row", was_in=ids).status_code == 400 and everything(app) == before


# One total or a price per device


def test_from_total_to_price_per_device(app, owner):
    add_lot(owner, ("Dell", "Acer"))
    form = open_edit(owner)
    assert send(owner, form, mode="each", row_share=["50", "60"]).status_code == 302
    assert (saved_lot(app)["total_cents"], shares(app)) == (None, [5000, 6000])
    form = open_edit(owner)
    assert (form["mode"], form["price"], form.getlist("row_share")) == ("each", "", ["50", "60"])
    assert send(owner, form, mode="total").status_code == 422  # the total is missing
    assert send(owner, form, mode="total", price="100", row_share=["", ""]).status_code == 302
    assert (saved_lot(app)["total_cents"], shares(app)) == (10000, [5000, 5000])
    assert open_edit(owner)["mode"] == "total"


def test_shares_are_not_lost_when_only_the_kind_of_price_changes(app, owner):
    # Even shares are empty on the page, so nothing would be left of them.
    add_lot(owner, ("Dell", "Acer"))
    before = everything(app)
    answer = send(owner, open_edit(owner), mode="each")
    assert answer.status_code == 422 and everything(app) == before
    assert words(answer).count("Its price of 60 EUR would be lost. Type a price.") == 2


def test_price_can_be_removed(app, owner):
    add_lot(owner, ("Dell", "Acer"))
    assert send(owner, open_edit(owner), price="").status_code == 302
    assert (saved_lot(app)["total_cents"], shares(app)) == (None, [None, None])
    assert open_edit(owner)["mode"] == "total"
    add_lot(owner, ("Dell", "Acer"))
    assert send(owner, open_edit(owner), mode="each", row_share=["30", "40"]).status_code == 302
    assert send(owner, open_edit(owner), row_share=["30", ""]).status_code == 302
    assert shares(app) == [3000, None]


# Sold devices


OUT = 'Dell 14" is sold. Undo its sale before you take it out.'


@pytest.mark.parametrize("own_shares", [["", "", "", ""], ["45", "25", "25", "25"]])
def test_sold_device_cannot_leave_its_lot(app, owner, own_shares):
    add_lot(owner, shares=own_shares)
    old = press(owner, open_edit(owner), "take-0")  # Taken out here, and then sold in another tab.
    sell(owner)
    before = everything(app)
    answer = send(owner, old, name="Late")
    assert answer.status_code == 422 and OUT in words(answer) and everything(app) == before
    assert STAYS not in words(answer) and "add up" not in words(answer)
    # The row is back, so saving again works.
    form = fields_in(answer, EDIT)
    assert form.getlist("row_device") == ["2", "3", "4", "1"] and 'id="row_model-3-error"' in answer.text
    assert send(owner, form).status_code == 302
    assert everything(app) == ({**before[0], "name": "Late"}, before[1])


def test_sold_device_comes_back_with_its_share(app, owner):
    # The others were given everything. An empty share would then be 0, and the profit too high.
    add_lot(owner)
    old = press(owner, open_edit(owner), "take-0")
    sell(owner)
    before = everything(app)
    form = fields_in(send(owner, old, row_share=["40", "40", "40"]), EDIT)
    assert form.getlist("row_share") == ["40", "40", "40", "30"]
    answer = send(owner, form)
    assert answer.status_code == 422 and "The shares add up to 150, but the total is 120." in words(answer)
    assert everything(app) == before


def test_take_out_button_of_a_sold_device(app, owner):
    add_lot(owner)
    sell(owner)
    answer = send(owner, open_edit(owner), "take-0")
    form = fields_in(answer, EDIT)
    assert answer.status_code == 200 and OUT in words(answer) and 'id="row_model-0-error"' in answer.text
    assert form.getlist("row_device") == ["1", "2", "3", "4"]
    # The others can still go.
    assert send(owner, press(owner, form, "take-1")).status_code == 302 and in_lot(app) == [1, 3, 4]


def test_only_device_of_a_lot_is_sold(app, owner):
    add_lot(owner, ('Dell 14"',))
    old = press(owner, open_edit(owner), "take-0")
    sell(owner)
    answer = send(owner, old)
    assert answer.status_code == 422 and OUT in words(answer) and "Add at least one device." not in words(answer)
    assert in_lot(app) == [1]


def test_sold_device_can_be_put_in_and_taken_out_again(app, owner):
    add_device(owner, model="Single", price="35", currency="EUR", got_on="2026-12-25")
    sell(owner)
    add_lot(owner, ("Dell",))
    form = press(owner, open_edit(owner), "bring", bring="1")
    assert press(owner, form, "take-1").getlist("row_device") == ["2"]
    assert send(owner, form).status_code == 302 and in_lot(app) == [1, 2]
    assert saved(app)["status"] == "sold" and shares(app) == [6000, 6000]


@pytest.mark.parametrize("change", [
    {"mode": "each", "row_share": ["", "40"]}, {"mode": "each", "row_share": ["", ""]}, {"price": ""},
])
@pytest.mark.parametrize("fields", [{}, {"shares": ["30", "40"], **EACH}])
def test_sold_device_needs_a_price_in_its_lot(app, owner, fields, change):
    add_lot(owner, ("Dell", "Acer"), **fields)
    sell(owner)
    before = everything(app)
    answer = send(owner, open_edit(owner), **change | ({"row_share": ["", ""]} if "price" in change else {}))
    assert answer.status_code == 422 and everything(app) == before
    assert words(answer).count("It is sold, so it needs a price.") == 1
    assert 'id="row_share-0-error"' in answer.text


def test_price_of_a_sold_device_can_change(app, owner):
    add_lot(owner, ("Dell", "Acer"))
    sell(owner)
    assert send(owner, open_edit(owner), mode="each", row_share=["0", "50"]).status_code == 302
    assert shares(app) == [0, 5000] and saved(app)["status"] == "sold"


def test_sold_while_its_lot_is_being_saved(app, owner, monkeypatch):
    add_lot(owner)
    form = press(owner, open_edit(owner), "take-0")

    def too_late(db, *change):
        sale = {"sold_cents": 1, "sold_currency": "EUR", "sold_rate": 1_000_000, "sold_on": date(2026, 12, 25)}
        sell_device(db, 1, sale)
        return change_lot(db, *change)

    monkeypatch.setattr("refurblog.lots.change_lot", too_late)
    answer = send(owner, form)
    assert answer.status_code == 422 and OUT in words(answer) and in_lot(app) == [1, 2, 3, 4]


def test_changed_lot_with_a_sold_device(app, owner):
    # The old page never had this device, so it does not take it out either.
    add_device(owner, price="35", currency="EUR", got_on="2026-12-25")
    sell(owner)
    add_lot(owner, ("Dell",))
    old = open_edit(owner)
    send(owner, press(owner, open_edit(owner), "bring", bring="1"))
    answer = send(owner, old)
    assert answer.status_code == 409 and CHANGED in words(answer) and "is sold" not in words(answer)


# Two tabs


def test_changed_in_another_tab(app, owner):
    add_lot(owner)
    old = open_edit(owner)
    send(owner, add_row(owner, open_edit(owner)))
    before = everything(app)
    answer = send(owner, old, name="Late")
    assert answer.status_code == 409 and CHANGED in words(answer) and f'href="{EDIT}"' in answer.text
    assert everything(app) == before
    # This page never had the new one, so it neither takes it out nor offers it.
    assert STAYS not in words(answer) and 'name="bring"' not in answer.text
    # Pressing Save again does not help either.
    assert send(owner, fields_in(answer, EDIT)).status_code == 409 and everything(app) == before


def test_device_taken_out_in_another_tab(app, owner):
    # It got a price of its own since. The old page must not put it back.
    add_lot(owner)
    old = open_edit(owner)
    send(owner, press(owner, open_edit(owner), "take-1"))
    edit(owner, 2, price="80", currency="EUR")
    before = everything(app)
    answer = send(owner, old)
    assert answer.status_code == 409 and CHANGED in words(answer) and everything(app) == before


def test_device_deleted_in_another_tab(app, owner):
    add_lot(owner)
    old = open_edit(owner)
    submit(owner, "/devices/2/delete")
    answer = send(owner, old)
    assert answer.status_code == 409 and CHANGED in words(answer) and shares(app) == [4000] * 3


def test_put_in_device_that_another_tab_put_in_another_lot(app, owner):
    # The lot itself did not change, so taking the device out is enough.
    add_device(owner, model="Single", got_on="2026-12-25")
    add_lot(owner, ("Dell",))
    form = press(owner, open_edit(owner), "bring", bring="1")
    add_lot(owner, ("Single",), row_device=["1"])
    answer = send(owner, form)
    assert answer.status_code == 409 and CHANGED not in words(answer) and in_lot(app) == [2]
    assert "This device is in another lot now, or was deleted. Take it out." in words(answer)
    assert 'id="row_model-1-error"' in answer.text
    assert send(owner, press(owner, fields_in(answer, EDIT), "take-1"), name="Late").status_code == 302


@pytest.mark.parametrize("change", [
    {"price": "200"}, {"name": "Other"}, {"bought_from": "Pazar3"}, {"note": "Hello"}, {"bought_on": "2026-12-19"},
    {"currency": "MKD", "rate": "61.5", "rate_for": "MKD"}, {"row_share": ["30", "90"]},
    {"mode": "each", "row_share": ["60", "60"]},
])
def test_old_page_does_not_undo_a_change(app, owner, change):
    # Even if only the name was changed there, the old page would bring back everything else.
    add_lot(owner, ("Dell", "Acer"))
    old = open_edit(owner)
    assert send(owner, old, **change).status_code == 302
    before = everything(app)
    answer = send(owner, old, name="Late")
    assert answer.status_code == 409 and CHANGED in words(answer) and everything(app) == before


def test_status_of_a_device_does_not_block_an_open_page(app, owner):
    add_lot(owner)
    old = open_edit(owner)
    change_status(owner, 1, status="ready")
    assert send(owner, old, name="Late").status_code == 302
    assert saved(app)["status"] == "ready" and saved_lot(app)["name"] == "Late"


@pytest.mark.parametrize("change", [
    {"price": "200", "name": "Other"}, {"row_share": ["30", "90"]}, {"mode": "each", "row_share": ["50", ""]}, {"price": ""},
])
def test_double_tap(app, owner, change):
    if change.get("mode") == "each":
        add_lot(owner, ("Dell", "Acer"), ["30", "40"], **EACH)
    else:
        add_lot(owner, ("Dell", "Acer"))
    form = open_edit(owner)
    assert [send(owner, form, **change).status_code for _ in range(2)] == [302, 302]


def test_deleted_in_another_tab(app, owner):
    add_lot(owner)
    form = open_edit(owner)
    submit(owner, "/lots/1/delete")
    for do in ("save", "row"):
        assert send(owner, form, do).status_code == 404
    assert owner.get(EDIT).status_code == 404 and (count_lots(app), count_devices(app)) == (0, 4)


def test_deleted_while_a_change_is_being_saved(owner, monkeypatch):
    add_lot(owner)
    monkeypatch.setattr("refurblog.lots.change_lot", lambda *_: False)
    assert send(owner, open_edit(owner)).status_code == 404


# Deleting


def test_delete_asks_first(app, owner):
    add_lot(owner)
    page = owner.get("/lots/1/delete")
    text = "Delete December laptops? Its 4 devices stay in your list, each with its share as its price."
    assert text in words(page) and "This cannot be undone." in words(page)
    assert 'href="/lots/1"' in page.text and count_lots(app) == 1
    assert submit(owner, "/lots/1/delete").location == "/" and count_lots(app) == 0


@pytest.mark.parametrize(("models", "fields", "text"), [
    (("Dell",), {}, "Its device stays in your list, with its share as its price."),
    (("Dell", "Acer"), {"shares": ["30", "40"], **EACH}, "Its 2 devices stay in your list, each with its price."),
    (("Dell",), {"shares": ["30"], **EACH}, "Its device stays in your list, with its price."),
    (("Dell", "Acer"), {"price": ""}, "Its 2 devices stay in your list."),
])
def test_delete_says_what_happens_to_the_devices(owner, models, fields, text):
    add_lot(owner, models, **fields)
    assert f"Delete December laptops? {text} This" in words(owner.get("/lots/1/delete"))


def test_deleted_lot_keeps_its_devices(app, owner):
    add_lot(owner, bought_on="2026-12-19")
    token = open_edit(owner)["csrf_token"]
    for _ in range(2):  # also with a double tap
        assert owner.post("/lots/1/delete", data={"csrf_token": token}).location == "/"
    assert count_devices(app) == 4
    for place in (1, 2, 3, 4):
        assert (shown(owner, "Price", place), shown(owner, "Lot", place)) == ("30 EUR", None)
        assert shown(owner, "Purchase date", place) == "19 December 2026"
        assert f"20261225-0{place}" in owner.get(f"/devices/{place}").text


@pytest.mark.parametrize(("models", "fields", "text"), [
    (("Dell", "Acer", "HP", "Asus"), {}, "Its share of 30 EUR goes to the other 3 devices in December laptops."),
    (("Dell", "Acer"), {}, "Its share of 60 EUR goes to the other device in December laptops."),
    (("Dell", "Acer"), {"shares": ["30", ""], **EACH}, "December laptops then costs 30 EUR less."),
    (("Dell",), {}, "It is the last device in December laptops, so the lot is deleted too."),
])
def test_deleting_a_device_says_where_its_share_goes(owner, models, fields, text):
    add_lot(owner, models, **fields)
    assert text in words(owner.get("/devices/1/delete"))


@pytest.mark.parametrize("fields", [{"price": ""}, {"price": "0"}, {"shares": ["", "30"], **EACH}])
def test_deleting_a_device_without_a_price_changes_no_price(owner, fields):
    add_lot(owner, ("Dell", "Acer"), **fields)
    text = words(owner.get("/devices/1/delete"))
    assert "This cannot be undone." in text and "December laptops" not in text


# Other


@pytest.mark.parametrize("page", ["edit", "delete"])
def test_unknown_lot_cannot_be_changed(owner, page):
    assert owner.get(f"/lots/7/{page}").status_code == 404


def test_changing_needs_the_password_and_a_real_form(app, owner):
    add_lot(owner)
    form, stranger = open_edit(owner), app.test_client()
    for page in ("edit", "delete"):
        assert stranger.get(f"/lots/1/{page}").location.startswith("/login")
        assert owner.post(f"/lots/1/{page}", data={"do": "save"}).status_code == 400
        stranger.post(f"/lots/1/{page}", data=form)
    assert count_lots(app) == 1 and saved_lot(app)["name"] == "December laptops"


def test_names_show_as_typed(owner):
    add_lot(owner, ("<i>Лаптоп</i>", "Acer"), name="<b>Декември</b>")
    taken = send(owner, open_edit(owner), "take-0").text
    changed = send(owner, open_edit(owner), seen="old", note="Late").text
    pages = [owner.get(f"/{address}").text for address in ("lots/1/edit", "lots/1/delete", "devices/1/delete")]
    for page in (taken, changed, *pages):
        assert "&lt;b&gt;Декември" in page and "<b>" not in page and "<i>Л" not in page


def test_row_buttons_stay_on_the_edit_page(owner):
    add_lot(owner)
    page = owner.get(EDIT).text
    assert page.count(f'hx-post="{EDIT}"') == 6 and "/lots/add" not in page.split("<main>")[1]


