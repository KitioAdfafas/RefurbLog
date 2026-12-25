import re
from datetime import date, timedelta

import pytest
from conftest import add_device, change_status, count_devices, edit, first_start, read_form, saved

from refurblog.device_form import FOLDED, new_fields
from refurblog.device_store import today
from refurblog.models import PRICE_COLUMNS

# rate_for is hidden in the page and says which currency the rate was typed for.
EURO_PRICE = {"price": "30", "currency": "EUR", "rate": "61.5", "rate_for": "EUR"}
DENAR_PRICE = {"price": "1.845", "currency": "MKD", "rate": "61.5", "rate_for": "MKD"}


@pytest.fixture
def denar_owner(client):
    """The same as owner, but with MKD as the home currency."""
    first_start(client, currency="MKD")
    return client


def price_of(app, device_id=1):
    device = saved(app, device_id)
    return tuple(device[name] for name in PRICE_COLUMNS)


def shown(client, label, device_id=1):
    """What the device page says beside this label."""
    page = client.get(f"/devices/{device_id}").text
    return re.search(rf"<dt>{label}</dt>\s*<dd>([^<]*)</dd>", page)[1]


def rate_field(client, currency):
    """What the page puts in when this currency is picked."""
    return client.get(f"/lots/rate?currency={currency}")


# Price and rate


def test_price_in_the_home_currency(app, owner):
    add_device(owner, price="120,50", currency="EUR")
    assert price_of(app) == (12050, "EUR", 1_000_000, None)
    assert shown(owner, "Price") == "120.50 EUR"


def test_price_in_another_currency(app, denar_owner):
    add_device(denar_owner, **EURO_PRICE | {"rate": "61,5"})
    assert price_of(app) == (3000, "EUR", 61_500_000, None)
    assert shown(denar_owner, "Price") == "30 EUR (1,845 MKD)"


def test_price_in_a_weaker_currency(app, owner):
    # The rate is still typed as 1 EUR = 61.5 MKD.
    add_device(owner, **DENAR_PRICE)
    assert price_of(app) == (184500, "MKD", 61_500_000, None)
    assert shown(owner, "Price") == "1,845 MKD (30 EUR)"


@pytest.mark.parametrize("left", [{}, {"currency": "USD", "rate": "nonsense"}, {"currency": "XXX"}])
def test_price_is_optional(app, owner, left):
    # Without a price there is nothing to convert, so whatever was left in the other two cannot matter.
    assert add_device(owner, price=" ", **left).status_code == 302
    assert price_of(app) == (None, None, None, None)
    assert shown(owner, "Price") == "Not noted"


def test_free_device_costs_zero(app, owner):
    add_device(owner, price="0", currency="EUR")
    assert price_of(app) == (0, "EUR", 1_000_000, None)
    assert shown(owner, "Price") == "0 EUR"


@pytest.mark.parametrize("rate", ["", "0", "sixty", "-61.5", "1.234.567"])
def test_rate_is_needed_for_another_currency(app, denar_owner, rate):
    answer = add_device(denar_owner, **EURO_PRICE | {"rate": rate, "serial": "Keep me"})
    assert answer.status_code == 422 and "Type the rate, such as 61.5." in answer.text
    assert "<details open>" in answer.text and "1 EUR =" in answer.text
    for name, value in {"price": "30", "rate": rate, "serial": "Keep me"}.items():
        assert re.search(rf'name="{name}" value="{value}"', answer.text)
    assert re.search(r'value="EUR"[^>]* selected', answer.text)
    assert count_devices(app) == 0


@pytest.mark.parametrize("price", ["free", "-5", "12.345,678", "1e3", "٣٠", "9" * 30])
def test_wrong_price_opens_more_details(app, owner, price):
    answer = add_device(owner, price=price, currency="EUR")
    assert answer.status_code == 422 and "Type an amount, such as 120 or 120.50." in answer.text
    assert "<details open>" in answer.text and f'value="{price}"' in answer.text
    assert count_devices(app) == 0


@pytest.mark.parametrize(("home", "price"), [("MKD", EURO_PRICE), ("EUR", DENAR_PRICE)])
def test_rate_of_another_currency_is_not_used(app, client, home, price):
    # Without JavaScript, or with a slow answer, the page still has the rate of the currency from before.
    first_start(client, currency=home)
    add_device(client, **price)
    before = saved(app)
    answer = edit(client, 1, currency="GBP")
    assert answer.status_code == 422 and "Type the rate, such as 61.5." in answer.text
    assert "1 GBP =" in answer.text and 'name="rate" value=""' in answer.text
    assert 'name="rate_for" value="GBP"' in answer.text
    assert saved(app) == before
    assert 'name="rate" value=""' in rate_field(client, "GBP").text


def test_wrong_price_and_missing_rate_are_said_together(denar_owner):
    answer = add_device(denar_owner, price="free", currency="EUR").text
    assert "Type an amount, such as 120 or 120.50." in answer and "Type the rate, such as 61.5." in answer


def test_price_needs_a_real_currency(app, owner):
    answer = add_device(owner, price="30", currency="XXX")
    assert answer.status_code == 422 and "Pick a currency." in answer.text
    assert count_devices(app) == 0


def test_price_fields_are_under_more_details():
    assert {"price", "currency", "rate", "bought_on"} <= set(FOLDED)
    assert new_fields("USD")["currency"] == "USD"


# The rate field, which comes when a currency is picked


def test_picking_a_currency_puts_in_its_rate_field(owner):
    page = owner.get("/devices/add").text
    box = re.search(r'<select id="currency"[^>]*>', page)[0]
    address = re.search(r'hx-get="([^"]*)"', box)[1]
    assert 'hx-target="#rate"' in box and page.count('<div id="rate">') == 1
    # Only this part of the answer is used. After a logout the answer is the login page, which has no such part.
    assert 'hx-select="#rate"' in box
    assert '<div id="rate">' in owner.get(address, query_string={"currency": "MKD"}).text


def test_last_rate_is_filled_in(denar_owner):
    first = rate_field(denar_owner, "EUR").text
    assert "1 EUR =" in first and 'name="rate" value=""' in first
    add_device(denar_owner, **EURO_PRICE)
    assert 'name="rate" value="61.5"' in rate_field(denar_owner, "EUR").text
    assert 'name="rate" value=""' in rate_field(denar_owner, "USD").text


def test_rate_starts_with_the_stronger_currency(owner):
    assert "1 GBP =" in rate_field(owner, "GBP").text
    assert "1 EUR =" in rate_field(owner, "USD").text
    assert "1 EUR =" in rate_field(owner, "MKD").text


def test_old_rate_does_not_come_back(denar_owner):
    add_device(denar_owner, **EURO_PRICE)
    add_device(denar_owner, **EURO_PRICE | {"rate": "61.7"})
    edit(denar_owner, 1, model="Another name")
    assert 'value="61.7"' in rate_field(denar_owner, "EUR").text
    edit(denar_owner, 1, rate="61.4")
    assert 'value="61.4"' in rate_field(denar_owner, "EUR").text


def test_rate_field_for_the_home_currency_is_empty(owner):
    add_device(owner, price="30", currency="EUR")
    assert re.fullmatch(r'\s*<div id="rate">\s*</div>\s*', rate_field(owner, "EUR").text)


@pytest.mark.parametrize("address", ["/lots/rate?currency=XXX", "/lots/rate?currency=", "/lots/rate"])
def test_rate_address_with_nonsense(owner, address):
    assert owner.get(address).status_code == 404


def test_rate_needs_the_password(app, owner):
    assert rate_field(app.test_client(), "MKD").location.startswith("/login")


# The purchase date


def test_purchase_date(app, owner):
    add_device(owner, got_on="2026-12-24", bought_on="2026-12-19")
    assert price_of(app) == (None, None, None, date(2026, 12, 19))
    assert shown(owner, "Purchase date") == "19 December 2026"
    assert add_device(owner, got_on="2026-12-24", bought_on="2026-12-24").status_code == 302


def test_empty_purchase_date_means_the_day_you_got_it(app, owner):
    add_device(owner, got_on="2026-12-24", bought_on="")
    assert price_of(app) == (None, None, None, None)
    assert shown(owner, "Purchase date") == "24 December 2026"


def test_purchase_date_of_a_device_on_the_way(app, owner):
    # The date you got it is hidden then, so it cannot be compared with whatever is in it.
    add_device(owner, status="on_the_way", got_on="2026-12-01", bought_on="2026-12-19")
    assert saved(app)["bought_on"] == date(2026, 12, 19)
    add_device(owner, status="on_the_way")
    assert shown(owner, "Purchase date", 2) == "Not noted"


@pytest.mark.parametrize(("bought_on", "message"), [
    ("2026-12-25", "This is after the date you got it."),
    ("25.12.2026", "Type the date you bought it."),
    ("1999-12-31", "The date must be between 1 January 2000 and tomorrow."),
    ((today() + timedelta(days=2)).isoformat(), "The date must be between 1 January 2000 and tomorrow."),
])
def test_wrong_purchase_date(app, owner, bought_on, message):
    answer = add_device(owner, got_on="2026-12-24", bought_on=bought_on)
    assert answer.status_code == 422 and message in answer.text
    assert "<details open>" in answer.text and f'value="{bought_on}"' in answer.text
    assert count_devices(app) == 0


def test_device_cannot_arrive_before_its_purchase_date(app, owner):
    add_device(owner, status="on_the_way", bought_on="2026-12-19")
    before = saved(app)
    answer = change_status(owner, 1, status="arrived", got_on="2026-12-10")
    assert answer.status_code == 422 and "This is before the purchase date." in answer.text
    assert saved(app) == before
    assert change_status(owner, 1, status="arrived", got_on="2026-12-19").status_code == 302


def test_purchase_date_fits_the_date_of_a_device_that_went_back(app, owner):
    # The page hides the date then, but the device keeps it.
    add_device(owner, got_on="2026-12-10")
    answer = edit(owner, 1, status="on_the_way", bought_on="2026-12-19")
    assert answer.status_code == 422 and "This is after the date you got it." in answer.text
    assert edit(owner, 1, status="on_the_way", bought_on="2026-12-10").status_code == 302
    assert saved(app)["got_on"] == date(2026, 12, 10)


def test_only_the_wrong_date_gets_a_message(owner):
    answer = add_device(owner, got_on="", bought_on="2026-12-19").text
    assert "Type the date you got it." in answer and "This is after" not in answer


# Editing


@pytest.mark.parametrize(("typed", "again"), [
    (EURO_PRICE | {"bought_on": "2026-12-19"}, EURO_PRICE | {"bought_on": "2026-12-19"}),
    ({"price": "7.380", "currency": "MKD"}, {"price": "7,380", "currency": "MKD", "bought_on": ""}),
    (EURO_PRICE | {"price": "0"}, EURO_PRICE | {"price": "0", "bought_on": ""}),
    ({"price": "0,5", "currency": "MKD"}, {"price": "0.50", "currency": "MKD", "bought_on": ""}),
    ({}, {"price": "", "currency": "MKD", "bought_on": ""}),
])
def test_edit_shows_the_same_values_again(app, denar_owner, typed, again):
    add_device(denar_owner, **typed)
    fields = read_form(denar_owner, "/devices/1/edit")
    assert {name: fields[name] for name in ("price", "currency", "rate", "rate_for", "bought_on") if name in fields} == again
    before = saved(app)
    assert edit(denar_owner, 1).status_code == 302
    assert saved(app) == before


def test_price_can_be_changed_and_taken_away(app, denar_owner):
    add_device(denar_owner, **EURO_PRICE)
    edit(denar_owner, 1, price="1.845", currency="MKD")
    assert price_of(app) == (184500, "MKD", 1_000_000, None)
    edit(denar_owner, 1, price="")
    assert price_of(app) == (None, None, None, None)
