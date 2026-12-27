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
    read_form,
    saved,
    saved_lot,
    shares,
    shown,
    words,
)
from markupsafe import escape
from werkzeug.datastructures import MultiDict

from refurblog.database import get_db
from refurblog.device_store import today
from refurblog.lot_form import MOST_ROWS, Row, change_rows, preview, read_rows
from refurblog.lot_store import delete_lot

EACH = {"mode": "each", "price": ""}
FILL_IN = "Fill in this device first."


def rows_in(page):
    """The rows of the form on this page: device, type, model and share."""
    form = fields_in(page, "/lots/add")
    names = ("row_device", "row_type", "row_model", "row_share")
    return list(zip(*(form.getlist(name) for name in names), strict=True))


def refused(app, answer, *messages):
    """If nothing was saved and the page says why."""
    text = words(answer)
    assert answer.status_code == 422 and "Not saved yet. Check the messages below." in text
    for message in messages:
        assert message in text
    assert count_lots(app) == 0
    return True


# Saving and opening a lot


def test_add_a_lot(app, owner):
    answer = add_lot(owner)
    assert answer.status_code == 302 and answer.location == "/lots/1"
    page = owner.get(answer.location)
    text = words(page)
    assert "December laptops" in text and "Bought 25 December 2026" in text and "120 EUR" in text
    assert re.findall(r"Cost 30\b", text) == ["Cost 30"] * 4
    assert re.findall(r"20261225-\d+", text) == ["20261225-01", "20261225-02", "20261225-03", "20261225-04"]
    assert text.index('Dell 14"') < text.index('Aspire 3 17"') < text.index("Latitude E5430") < text.index("Old Acer")
    assert re.findall(r'href="(/devices/\d+)"', page.text) == [f"/devices/{place}" for place in (1, 2, 3, 4)]
    assert shares(app) == [3000] * 4


def test_every_field_is_saved(app, owner):
    page = owner.get(add_lot(owner, bought_from=" Pazar3 ", bought_on="2026-12-19", note="Two\r\nlines").location)
    lot = saved_lot(app)
    del lot["form_key"]
    assert lot == {
        "id": 1,
        "name": "December laptops",
        "bought_from": "Pazar3",
        "bought_on": date(2026, 12, 19),
        "total_cents": 12000,
        "currency": "EUR",
        "rate": 1_000_000,
        "note": "Two\nlines",
    }
    assert "Bought 19 December 2026" in words(page) and "Pazar3" in page.text and "Two\nlines" in page.text


def test_form_starts_with_the_usual_answers(owner):
    page = owner.get("/lots/add")
    form = fields_in(page, "/lots/add")
    assert (form["name"], form["status"], form["mode"], form["currency"]) == ("", "arrived", "total", "EUR")
    assert form["bought_on"] == form["got_on"] == today().isoformat()
    assert rows_in(page) == [("", "laptop", "", "")] * 2
    assert page.headers["Cache-Control"] == "no-store"


def test_adding_leads_to_a_device_or_a_lot(owner):
    for address, here in {"/devices/add": "One device", "/lots/add": "Lot"}.items():
        page = owner.get(address).text.split('aria-label="What to add"')[1].split("</nav>")[0]
        links = re.findall(r'<a href="([^"]*)"( aria-current="page")?>([^<]*)</a>', page)
        assert [(link, text) for link, _, text in links] == [("/devices/add", "One device"), ("/lots/add", "Lot")]
        assert [text for _, current, text in links if current] == [here]


def test_lot_on_the_way(app, owner):
    # The page hides the date you got them then, so it cannot be wrong.
    text = words(owner.get(add_lot(owner, status="on_the_way", got_on="").location))
    assert text.count("On the way") == 4 and "20261225" not in text
    assert saved(app)["number"] is None and saved(app)["got_on"] is None


def test_types_of_the_rows(app, owner):
    add_lot(owner, ("Pixel 7", "iPad", "Dell"), row_type=["phone", "tablet", "laptop"])
    assert [saved(app, place)["type"] for place in (1, 2, 3)] == ["phone", "tablet", "laptop"]


# Shares and prices


def test_own_share(app, owner):
    text = words(owner.get(add_lot(owner, shares=["45", "", "", ""]).location))
    assert shares(app) == [4500, 2500, 2500, 2500]
    assert re.findall(r"Cost \d+", text) == ["Cost 45", "Cost 25", "Cost 25", "Cost 25"]


def test_shares_that_do_not_add_up(app, owner):
    answer = add_lot(owner, ("Dell", "Acer"), ["45", "45"])
    assert refused(app, answer, "The shares add up to 90, but the total is 120.")
    assert rows_in(answer) == [("", "laptop", "Dell", "45"), ("", "laptop", "Acer", "45")]


def test_too_much_is_typed(app, owner):
    answer = add_lot(owner, ("Dell", "Acer", "HP"), ["100", "30", ""])
    assert refused(app, answer, "The shares add up to 130, but the total is 120.")


def test_price_per_device(app, owner):
    text = words(owner.get(add_lot(owner, ("Dell", "Acer"), ["30", "40"], **EACH).location))
    assert "70 EUR" in text and "Cost 30" in text and "Cost 40" in text and "without a price" not in text
    assert saved_lot(app)["total_cents"] is None


def test_price_per_device_can_be_missing(app, owner):
    text = words(owner.get(add_lot(owner, ("Dell", "Acer"), ["30", ""], **EACH).location))
    assert "30 EUR" in text and "1 device without a price" in text
    assert shares(app) == [3000, None]
    text = words(owner.get(add_lot(owner, ("Dell", "Acer", "HP"), ["30", "", ""], **EACH).location))
    assert "2 devices without a price" in text


def test_total_that_is_hidden_does_not_matter(app, owner):
    # The page hides the total when every device has its own price.
    add_lot(owner, ("Dell", "Acer"), ["30", "40"], mode="each", price="free")
    assert shares(app) == [3000, 4000] and saved_lot(app)["total_cents"] is None
    # Without any price the rate of this one is not needed either.
    assert add_lot(owner, mode="each", price="120", currency="MKD").status_code == 302


def test_lot_without_a_price(app, owner):
    text = words(owner.get(add_lot(owner, price="", currency="MKD", rate="nonsense").location))
    assert "No price noted" in text and "EUR" not in text and "without a price" not in text
    assert shares(app) == [None] * 4
    # There is nothing to convert, so whatever was left in currency and rate does not matter.
    assert (saved_lot(app)["currency"], saved_lot(app)["rate"]) == ("EUR", 1_000_000)


def test_share_without_a_total(app, owner):
    answer = add_lot(owner, shares=["45", "", "", ""], price="")
    assert refused(app, answer, "Type the total price.") and "add up" not in answer.text


def test_free_lot(app, owner):
    assert "0 EUR" in words(owner.get(add_lot(owner, price="0").location))
    assert shares(app) == [0] * 4


def test_lot_in_another_currency(app, client):
    first_start(client, currency="MKD")
    text = words(client.get(add_lot(client, rate="61,5", rate_for="EUR").location))
    assert "120 EUR" in text and "7,380 MKD" in text
    assert saved_lot(app)["rate"] == 61_500_000
    # The next lot starts with this rate.
    assert 'value="61.5"' in client.get("/lots/rate?currency=EUR").text


@pytest.mark.parametrize("typed", [{}, {"rate": "61.5", "rate_for": "USD"}, {"rate": "x", "rate_for": "EUR"}])
def test_rate_is_needed_for_another_currency(app, client, typed):
    first_start(client, currency="MKD")
    answer = add_lot(client, **typed)
    assert refused(app, answer, "Type the rate, such as 61.5.") and "1 EUR =" in answer.text


def test_price_per_device_needs_the_rate_too(app, client):
    first_start(client, currency="MKD")
    assert refused(app, add_lot(client, ("Dell",), ["30"], **EACH), "Type the rate, such as 61.5.")


@pytest.mark.parametrize("mode", ["total", "each"])
def test_wrong_share_says_so_at_its_row(app, owner, mode):
    answer = add_lot(owner, ("Dell", "Acer"), ["130", "free"], mode=mode)
    assert refused(app, answer, "Type an amount, such as 120 or 120.50.") and "add up" not in answer.text
    assert re.search(r'name="row_share" value="free"[^>]*aria-describedby="row_share-1-error" aria-invalid="true"', answer.text)
    assert 'id="row_share-1-error"' in answer.text and 'id="row_share-0-error"' not in answer.text


def test_wrong_total(app, owner):
    answer = add_lot(owner, shares=["45", "", "", ""], price="free")
    assert refused(app, answer, "Type an amount, such as 120 or 120.50.") and "Type the total price." not in answer.text


# Rows


def test_empty_rows_are_ignored(app, owner):
    add_lot(owner, ("", "Dell", " ", "Acer"))
    assert shares(app) == [6000, 6000] and count_devices(app) == 2


def test_row_with_a_share_needs_a_model(app, owner):
    answer = add_lot(owner, ("Dell", ""), ["", "45"])
    assert refused(app, answer, "Type the model.") and 'id="row_model-1-error"' in answer.text


@pytest.mark.parametrize("typed", [{"row_share": ["60"]}, {"row_model": []}, {"row_device": ["", "zz"]}])
def test_rows_that_no_browser_sends(app, owner, typed):
    # Nothing is saved without the rows that cannot be read.
    assert add_lot(owner, ("Dell", "Acer"), **typed).status_code == 400
    assert (count_lots(app), count_devices(app)) == (0, 0)


def test_long_model_is_refused(app, owner):
    assert refused(app, add_lot(owner, ("x" * 201,)), "Use at most 200 characters.")


def test_lot_needs_a_name_and_a_device(app, owner):
    answer = add_lot(owner, ("", ""), name=" ")
    assert refused(app, answer, "Type a name for the lot.", "Add at least one device.") and "add up" not in answer.text


@pytest.mark.parametrize(("typed", "message"), [
    ({"status": "sold"}, "Pick a status."),
    ({"mode": "nonsense"}, "Pick one total or a price per device."),
    ({"currency": "XXX"}, "Pick a currency."),
    ({"row_type": ["toaster"]}, "Pick laptop, phone or tablet."),
    ({"note": "x" * 5001}, "Use at most 5000 characters."),
    ({"bought_from": "x" * 201}, "Use at most 200 characters."),
    ({"bought_on": ""}, "Type the date you bought it."),
    ({"got_on": ""}, "Type the date you got them."),
    ({"got_on": "2026-12-24"}, "This is after the date you got them."),
])
def test_other_mistakes(app, owner, typed, message):
    assert refused(app, add_lot(owner, ("Dell",), **typed), message)


def test_everything_typed_is_still_there_after_a_mistake(client):
    first_start(client, currency="MKD")
    typed = {
        "name": "",
        "bought_from": "Pazar3",
        "bought_on": "2026-12-19",
        "status": "testing",
        "got_on": "2026-12-20",
        "mode": "each",
        "currency": "EUR",
        "rate": "61.5",
        "rate_for": "EUR",
        "note": "\r\nTwo\r\nlines",
        "row_type": ["phone", "laptop"],
    }
    answer = add_lot(client, ("Pixel", ""), ["30", ""], **typed)
    form = fields_in(answer, "/lots/add")
    assert answer.status_code == 422 and {name: form[name] for name in typed} == typed | {"row_type": "phone"}
    assert rows_in(answer) == [("", "phone", "Pixel", "30"), ("", "laptop", "", "")]


# Buttons in the form


@pytest.mark.parametrize("do", ["row", "take-0", "bring", "show", "nonsense", "take-9", "take-x", None])
def test_only_save_saves(app, owner, do):
    typed = {"note": "Keep me", "price": "free", "bought_on": "", "do": do or []}
    answer = add_lot(owner, ("Dell", "Acer"), ["45", ""], **typed)
    assert answer.status_code == 200 and (count_lots(app), count_devices(app)) == (0, 0)
    form = fields_in(answer, "/lots/add")
    assert (form["name"], form["note"], form["price"], form["bought_on"]) == ("December laptops", "Keep me", "free", "")
    rows = [("", "laptop", "Dell", "45"), ("", "laptop", "Acer", "")]
    assert rows_in(answer) == {"row": [*rows, ("", "laptop", "", "")], "take-0": rows[1:]}.get(do, rows)
    assert "Not saved yet" not in answer.text and 'class="error"' not in answer.text


def test_enter_saves(owner):
    # Enter uses the first button of the form.
    form = owner.get("/lots/add").text.split('action="/lots/add"')[1]
    first = re.search(r"<button[^>]*>", form)[0]
    assert 'name="do" value="save"' in first and 'tabindex="-1"' in first and "hx-" not in first


def test_row_buttons_replace_only_the_rows(owner):
    add_device(owner)
    page = owner.get("/lots/add").text
    buttons = re.findall(r'<button[^>]*value="(?:row|bring|take-\d+)"[^>]*>', page)
    assert len(buttons) == 4 and page.count('id="lot-devices"') == page.count('id="split"') == 1
    for button in buttons:
        assert 'hx-post="/lots/add"' in button and 'hx-swap="outerHTML"' in button
        assert 'hx-target="#lot-devices"' in button and 'hx-select="#lot-devices"' in button


def test_new_row_has_the_type_above_it_and_the_focus(owner):
    answer = add_lot(owner, ("Pixel", "iPad"), row_type=["phone", "tablet"], do="row")
    assert rows_in(answer)[2] == ("", "tablet", "", "")
    assert re.findall(r'id="row_model-(\d+)"[^>]* autofocus', answer.text) == ["2"]
    assert "autofocus" not in owner.get("/lots/add").text


@pytest.mark.parametrize(
    "models, typed, unfinished",
    [
        (("Pixel", ""), {}, "1"),
        (("", "Pixel"), {}, "0"),
        (("", ""), {}, "0"),
        (("Pixel", "  "), {}, "1"),
        (("Pixel", ""), {"shares": ["", "45"]}, "1"),
    ],
)
def test_no_new_row_before_the_others_have_a_model(owner, models, typed, unfinished):
    answer = add_lot(owner, models, do="row", **typed)
    assert answer.status_code == 200 and len(rows_in(answer)) == 2
    assert re.findall(r'id="row_model-(\d+)-error">([^<]*)<', answer.text) == [(unfinished, FILL_IN)]
    assert re.findall(r'id="row_model-(\d+)"[^>]* autofocus', answer.text) == [unfinished]


def test_other_buttons_do_not_ask_for_the_model(owner):
    for do in ("show", "take-0", "bring"):
        assert FILL_IN not in words(add_lot(owner, ("Pixel", ""), do=do))


def test_all_rows_can_be_taken_out(owner):
    answer = add_lot(owner, ("Dell",), do="take-0")
    assert rows_in(answer) == []
    assert rows_in(add_lot(owner, (), do="row")) == [("", "laptop", "", "")]


def test_at_most_100_devices(app, owner):
    many = [f"Laptop {place}" for place in range(MOST_ROWS)]
    answer = add_lot(owner, many, do="row")
    assert answer.status_code == 200 and "A lot can have at most 100 devices." in answer.text
    assert len(rows_in(answer)) == 100
    assert refused(app, add_lot(owner, [*many, "One more"]), "A lot can have at most 100 devices.")
    assert add_lot(owner, [*many, ""], do="save").status_code == 302 and count_devices(app) == 100


def test_put_in_when_the_lot_is_full(owner):
    add_device(owner)
    many = [f"Laptop {place}" for place in range(MOST_ROWS)]
    answer = bring(owner, 1, many)
    assert "A lot can have at most 100 devices." in answer.text and len(rows_in(answer)) == 100
    # An empty row still has room for it.
    answer = bring(owner, 1, [*many[:-1], ""])
    assert "at most 100" not in answer.text and rows_in(answer)[-1][0] == "1"


def test_double_tap_adds_one_lot(app, owner):
    form = fields_in(owner.get("/lots/add"), "/lots/add")
    form["name"], form["do"] = "Phones", "save"
    form.setlist("row_model", ["Pixel", "iPhone"])
    answers = [owner.post("/lots/add", data=form) for _ in range(2)]
    assert [answer.location for answer in answers] == ["/lots/1", "/lots/1"]
    assert (count_lots(app), count_devices(app)) == (1, 2)


def test_two_equal_lots_one_after_the_other(app, owner):
    assert [add_lot(owner).location for _ in range(2)] == ["/lots/1", "/lots/2"]
    assert count_devices(app) == 8


def test_hidden_value_stays_until_a_mistake(owner):
    page = add_lot(owner, once="abc", do="row")
    assert fields_in(page, "/lots/add")["once"] == "abc"
    page = add_lot(owner, once="abc", name="")
    assert fields_in(page, "/lots/add")["once"] not in ("abc", "")


def test_form_sent_again_after_its_lot_was_deleted(app, owner):
    # The Back button can bring the old form back.
    add_lot(owner, ("Dell",), once="abc")
    with app.app_context():
        delete_lot(get_db(), 1)
    answer = add_lot(owner, ("Dell",), once="abc")
    assert answer.status_code == 409 and (count_lots(app), count_devices(app)) == (0, 1)
    assert "This form was already saved, and its lot was deleted since. Save again to add it once more." in words(answer)
    again = fields_in(answer, "/lots/add")
    again["do"] = "save"
    assert owner.post("/lots/add", data=again).status_code == 302 and count_devices(app) == 2


# A device you already have


def bring(client, device_id, models=("Acer", ""), **fields):
    """Pick a device you already have and put it in. Returns the page with the rows."""
    # The day on which add_device got it.
    return add_lot(client, models, do="bring", bring=str(device_id), **{"bought_on": "2026-12-24"} | fields)


def save_again(client, page, **changes):
    """Send the form on this page with its Save button."""
    form = fields_in(page, "/lots/add")
    for name, text in ({"do": "save"} | changes).items():
        form[name] = text
    return client.post("/lots/add", data=form)


def test_put_in_a_device_you_already_have(app, owner):
    add_device(owner, brand="Dell", model="E5430", type="phone", price="80", currency="EUR")
    page = bring(owner, 1)
    # It takes the first empty row, and is not offered a second time.
    assert rows_in(page) == [("", "laptop", "Acer", ""), ("1", "phone", "Dell E5430", "")]
    assert 'name="bring"' not in page.text
    text = words(owner.get(save_again(owner, page).location))
    assert "Dell E5430" in text and "20261224-01" in text
    device = saved(app)
    assert (device["number"], device["lot_id"], device["price_cents"]) == ("20261224-01", 1, 6000)
    assert (device["model"], device["brand"], device["type"]) == ("E5430", "Dell", "phone")


def test_list_of_devices_you_already_have(owner):
    assert 'name="bring"' not in owner.get("/lots/add").text
    add_device(owner, model="First")
    add_device(owner, model="Second", status="on_the_way")
    add_lot(owner, ("In a lot",))
    box = owner.get("/lots/add").text.split('name="bring"')[1].split("</select>")[0]
    options = re.findall(r'<option value="([^"]*)">([^<]*)</option>', box)
    assert options == [("", "Pick one"), ("2", "Second"), ("1", "First (20261224-01)")]


@pytest.mark.parametrize("picked", ["", "99", "2", "x", "9" * 30])
def test_put_in_something_that_is_not_free(owner, picked):
    add_device(owner)
    add_lot(owner, ("In a lot",))
    answer = bring(owner, picked)
    assert answer.status_code == 200 and rows_in(answer) == [("", "laptop", "Acer", ""), ("", "laptop", "", "")]


def test_device_is_put_in_only_once(app, owner):
    add_device(owner)
    row = {"row_device": ["1"], "row_type": ["laptop"], "row_model": ["Dell"], "row_share": [""]}
    assert len(rows_in(add_lot(owner, **row, do="bring", bring="1"))) == 1
    twice = {name: value * 2 for name, value in row.items()}
    assert refused(app, add_lot(owner, **twice), "This device is already in the list.")


def test_device_that_another_tab_put_in_a_lot(app, owner):
    add_device(owner)
    page = bring(owner, 1)
    save_again(owner, page, name="First")
    answer = save_again(owner, page, name="Second", once="another")
    assert answer.status_code == 409 and count_lots(app) == 1
    assert "This device is in another lot now, or was deleted. Take it out." in words(answer)
    assert len(rows_in(answer)) == 2 and 'id="row_model-1-error"' in answer.text
    assert 'id="row_model-0-error"' not in answer.text and "already saved" not in answer.text


def test_put_in_and_saved_twice(app, owner):
    # The second time the device is in a lot already, namely in this one.
    add_device(owner)
    page = bring(owner, 1)
    assert [save_again(owner, page).location for _ in range(2)] == ["/lots/1", "/lots/1"]


def test_device_that_came_before_the_lot_was_bought(app, owner):
    add_device(owner, got_on="2026-12-24")
    page = bring(owner, 1)
    answer = save_again(owner, page, bought_on="2026-12-25")
    assert refused(app, answer, "You got this device before the purchase date of the lot.")
    assert 'id="row_model-1-error"' in answer.text
    assert save_again(owner, page, bought_on="2026-12-24").status_code == 302


@pytest.mark.parametrize("mode", ["total", "each"])
def test_own_price_is_not_lost_without_a_word(app, owner, mode):
    add_device(owner, price="110", currency="EUR")
    page = bring(owner, 1, mode=mode, price="")
    answer = save_again(owner, page)
    assert refused(app, answer, "Its price of 110 EUR would be lost. Type a price.")
    assert 'id="row_share-1-error"' in answer.text and saved(app)["price_cents"] == 11000
    form = {"price": "120"} if mode == "total" else {"row_share": "90"}
    if mode == "each":
        page = add_lot(
            owner, do="show", mode=mode, price="", bought_on="2026-12-24",
            row_device=["1"], row_type=["laptop"], row_model=["Dell"], row_share=["90"],
        )
    assert save_again(owner, page, **form).status_code == 302
    assert saved(app)["price_cents"] == (6000 if mode == "total" else 9000)


def test_wrong_price_is_the_only_message_about_the_price(owner):
    add_device(owner, price="110", currency="EUR")
    page = bring(owner, 1)
    for change in ({"price": "free"}, {"row_share": "200"}):
        assert "would be lost" not in save_again(owner, page, **change).text


def test_picked_but_not_put_in(app, owner):
    add_device(owner)
    answer = add_lot(owner, ("Acer",), bring="1", bought_on="2026-12-24")
    assert refused(app, answer, "Press Put in to add this device, or choose Pick one.")
    # It is still picked, also after another button.
    for page in (answer, add_lot(owner, ("Acer",), bring="1", do="row")):
        assert fields_in(page, "/lots/add")["bring"] == "1"
    assert save_again(owner, answer, bring="").status_code == 302


# The split, which changes while you type


def typed_lot(*rows, mode="total", price="120", currency="EUR"):
    form = MultiDict({"mode": mode, "price": price, "currency": currency})
    for model, share in rows:
        for name, text in {"device": "", "type": "laptop", "model": model, "share": share}.items():
            form.add(f"row_{name}", text)
    return form


@pytest.mark.parametrize(("form", "split", "total", "left"), [
    (typed_lot(("Dell", "45"), ("Acer", "")), [4500, 7500], 12000, 0),
    (typed_lot(("Dell", ""), ("", ""), ("Acer", "")), [6000, 6000], 12000, 0),
    (typed_lot(("Dell", "45"), ("Acer", "45")), [4500, 4500], 12000, 3000),
    (typed_lot(("Dell", "130"), ("Acer", "")), [13000, None], 12000, -1000),
    # What cannot be read yet does not lead to a wrong split.
    (typed_lot(("Dell", "4x"), ("Acer", "")), [None, None], 12000, 0),
    (typed_lot(("Dell", "45"), ("Acer", ""), price="12x"), [4500, None], None, 0),
    (typed_lot(("Dell", "45"), ("Acer", ""), price=""), [4500, None], None, 0),
    (typed_lot(("Dell", "30"), ("Acer", "40"), mode="each", price="999"), [3000, 4000], 7000, 0),
    (typed_lot(("Dell", "30"), ("Acer", ""), mode="each"), [3000, None], 3000, 0),
    (typed_lot(("Dell", ""), mode="each"), [None], None, 0),
    (typed_lot(), [], 12000, 0),
])
def test_preview(form, split, total, left):
    result = preview(form, read_rows(form))
    assert ([share for _, share in result.shares], result.total, result.left) == (split, total, left)


def split_in(page):
    return " ".join(re.sub(r"<[^>]*>", " ", page.text.split('id="split"')[1].split("</section>")[0]).split()[1:])


def show(client, *rows, **fields):
    models, amounts = zip(*rows)
    return split_in(add_lot(client, models, amounts, do="show", **fields))


def test_split_on_the_page(owner):
    assert show(owner, ("Dell", "45"), ("Acer", "")).endswith("Dell 45 EUR Acer 75 EUR Total 120 EUR")
    assert show(owner, ("Dell", "45"), ("Acer", "45")).endswith("Total 120 EUR 30 EUR is left to split.")
    assert show(owner, ("Dell", "130")).endswith("Total 120 EUR 10 EUR too much.")
    assert show(owner, ("Dell", "30"), ("Acer", ""), **EACH).endswith("Dell 30 EUR Acer No price Total 30 EUR")
    assert "New device 45 EUR" in show(owner, ("", "45"))
    assert "Total" not in split_in(owner.get("/lots/add"))


def test_split_refreshes_itself(owner):
    part = re.search(r'<section id="split"[^>]*>', owner.get("/lots/add").text)[0]
    for attribute in (
        'aria-live="polite"', 'hx-post="/lots/add"', 'hx-trigger="input delay:300ms from:closest form"',
        'hx-include="closest form"', 'hx-select="#split"', 'hx-swap="outerHTML"',
    ):
        assert attribute in part
    assert """hx-vals='{"do":"show"}'""" in part


def test_change_rows_keeps_the_old_list():
    rows = [Row(None, "laptop", "Dell", "45")]
    assert change_rows(rows, "take-0", None) == [] and len(rows) == 1


# Other pages


@pytest.mark.parametrize("address", ["/lots/1", "/lots/0", "/lots/" + "9" * 21, "/lots/x"])
def test_unknown_lot(owner, address):
    assert owner.get(address).status_code == 404


def test_lot_pages_need_a_login(app, client):
    first_start(client)
    add_lot(client)
    stranger = app.test_client()
    for address in ("/lots/add", "/lots/1"):
        assert stranger.get(address).location.startswith("/login")
    stranger.post("/lots/add", data=typed_lot(("Dell", "")))
    assert count_lots(app) == 1


def test_names_show_as_typed(owner):
    name, model = "<b>Декември</b> \"x\" & 'y'", '<i>Лаптоп</i> 14"'
    page = owner.get(add_lot(owner, (model,), name=name, bought_from="<u>Пазар</u>").location).text
    form = add_lot(owner, (model,), name=name, bought_from="<u>Пазар</u>", do="show")
    for text in (page, form.text, owner.get("/devices/1").text, owner.get("/devices/1/edit").text):
        assert str(escape(name)) in text and str(escape(model)) in text
        assert not re.search(r"<b>|<i>|<u>", text)
    assert rows_in(form)[0][2] == model


def test_device_page_leads_to_its_lot(owner):
    add_lot(owner, bought_on="2026-12-19")
    assert '<a href="/lots/1">December laptops</a>' in owner.get("/devices/1").text
    assert (shown(owner, "Lot"), shown(owner, "Share of the lot")) == ("December laptops", "30 EUR")
    assert shown(owner, "Price") is None and shown(owner, "Purchase date") == "19 December 2026"


def test_single_device_has_no_lot(owner):
    add_device(owner, price="30", currency="EUR")
    assert shown(owner, "Lot") is None and shown(owner, "Price") == "30 EUR"


def test_device_with_its_own_price_in_a_lot(owner):
    add_lot(owner, ("Dell", "Acer"), ["30", ""], **EACH)
    assert shown(owner, "Price") == "30 EUR" and shown(owner, "Share of the lot") is None
    assert shown(owner, "Price", 2) == "Not noted"


def test_shares_in_the_home_currency_add_up(client):
    # Each share is 0.8547 EUR. Rounded alone they would add up to 2.55, but the lot costs 2.56.
    first_start(client, currency="EUR")
    add_lot(client, ("Dell", "Acer", "HP"), price="3", currency="USD", rate="1.17", rate_for="USD")
    texts = [shown(client, "Share of the lot", place) for place in (1, 2, 3)]
    assert texts == ["1 USD (0.85 EUR)", "1 USD (0.86 EUR)", "1 USD (0.85 EUR)"]
    assert "2.56 EUR" in client.get("/lots/1").text


def test_device_in_a_lot_has_no_price_fields(app, owner):
    add_lot(owner)
    page = owner.get("/devices/1/edit")
    assert "Its price and purchase date come from December laptops." in words(page).replace(" .", ".")
    assert '<a href="/lots/1">December laptops</a>' in page.text
    assert not {"price", "currency", "rate", "bought_on"} & set(read_form(owner, "/devices/1/edit"))
    assert edit(owner, 1, model="Another", price="999", currency="EUR").status_code == 302
    device = saved(app)
    assert (device["model"], device["price_cents"], device["lot_id"]) == ("Another", 3000, 1)


def test_edit_page_from_before_the_lot_was_deleted_keeps_the_price(app, owner):
    add_lot(owner, bought_on="2026-12-19")
    form = read_form(owner, "/devices/1/edit")
    with app.app_context():
        delete_lot(get_db(), 1)
    assert owner.post("/devices/1/edit", data=form | {"model": "Another"}).status_code == 302
    device = saved(app)
    assert (device["model"], device["price_cents"], device["currency"]) == ("Another", 3000, "EUR")
    assert device["bought_on"] == date(2026, 12, 19)


def test_mistake_on_an_edit_page_from_before_the_lot_was_deleted(app, owner):
    # The page now has price fields, which start with the price that the device got.
    add_lot(owner, bought_on="2026-12-19")
    form = read_form(owner, "/devices/1/edit")
    with app.app_context():
        delete_lot(get_db(), 1)
    answer = owner.post("/devices/1/edit", data=form | {"model": "", "brand": "Dell"})
    again = fields_in(answer, "/devices/1/edit").to_dict()
    assert answer.status_code == 422 and (again["model"], again["brand"]) == ("", "Dell")
    assert owner.post("/devices/1/edit", data=again | {"model": "Another"}).status_code == 302
    device = saved(app)
    assert (device["model"], device["price_cents"], device["currency"]) == ("Another", 3000, "EUR")
    assert device["bought_on"] == date(2026, 12, 19)


def test_device_in_a_lot_cannot_arrive_before_the_lot_was_bought(app, owner):
    add_lot(owner, status="on_the_way")
    answer = change_status(owner, 1, status="arrived", got_on="2026-12-24")
    assert answer.status_code == 422 and "This is before the purchase date." in answer.text
    answer = edit(owner, 1, status="arrived", got_on="2026-12-24")
    assert answer.status_code == 422 and "This is before the purchase date." in answer.text
    assert saved(app)["number"] is None
    assert change_status(owner, 1, status="arrived", got_on="2026-12-25").status_code == 302
