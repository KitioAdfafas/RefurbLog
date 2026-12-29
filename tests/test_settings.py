import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    add_part,
    fields_in,
    read_form,
    read_token,
    submit,
    words,
)
from sqlalchemy import select

from refurblog.database import get_db, get_settings
from refurblog.models import Cost, LastRate
from refurblog.rates import remember_rate
from refurblog.settings_page import settings_page_text
from refurblog.settings_store import change_currency

WAITS = "/settings/reminders"
CURRENCY = "/settings/currency"
WRONG_DAYS = "Type a whole number from 1 to 30."
WRONG_MONTHS = "Type a whole number from 1 to 12."
LOCKED = "It cannot change any more"
TOO_LATE = "The home currency was not changed, because a price was saved in the meantime."
COST = {"kind": "fuel", "amount_cents": 500, "currency": "EUR", "rate": 1_000_000, "spent_on": date(2026, 12, 25)}


def settings(app):
    """The saved waiting times and the home currency."""
    with app.app_context():
        saved = get_settings()
        return saved.low_wait_days, saved.high_wait_months, saved.home_currency


def last_rates(app):
    with app.app_context():
        return get_db().scalars(select(LastRate.currency)).all()


def save_waits(client, days="2", months="6"):
    return submit(client, "/settings", to=WAITS, low_wait_days=days, high_wait_months=months)


def pick(client, currency):
    return submit(client, "/settings", to=CURRENCY, currency=currency)


def device_with_price(client):
    add_device(client, price="35", currency="EUR")


def device_with_a_price_of_0(client):
    add_device(client, price="0", currency="EUR")


def device_with_expected_price(client):
    add_device(client)
    submit(client, "/devices/1/expected", price="120", currency="EUR")


def lot_without_a_total(client):
    add_lot(client, mode="each", price="")


def lot_cost(client):
    lot_without_a_total(client)
    add_cost(client, "/lots/1")


def device_cost(client):
    add_device(client)
    add_cost(client)


def general_cost(client):
    add_cost(client, "/money")


def part_with_price(client):
    add_part(client, price="15", currency="EUR")


def part_taken_out_with_price(client):
    """The part was in the device from the start, so only taking it out gave it a price."""
    add_device(client)
    add_part(client, where="installed", device="1")
    address = "/parts/1/take-out"
    client.post(address, data=read_form(client, address) | {"price": "15"})


# The way there


def test_settings_is_in_the_menu(owner):
    add_device(owner)
    for address in ("/", "/parts", "/money", "/devices/1", "/settings", "/nothing/here"):
        header, rest = owner.get(address).text.split("</header>")
        for part in (header, rest.split('<div id="menu"')[1].split("</div>")[0]):
            [(link, current)] = re.findall(r'<a href="([^"]*)"( aria-current="page")?>Settings</a>', part)
            assert link == "/settings" and bool(current) == (address == "/settings")
    assert owner.get("/settings").text.count('aria-current="page"') == 2


def test_settings_stays_marked_after_a_mistake(owner):
    page = save_waits(owner, days="x").text
    assert re.findall(r'<a href="([^"]*)" aria-current="page">', page) == ["/settings", "/settings"]


def test_settings_needs_the_password(app, owner):
    stranger = app.test_client()
    assert "/settings" not in stranger.get("/login").text
    assert stranger.get("/settings").location == "/login?next=/settings"
    token = {"csrf_token": read_token(stranger.get("/login"))}
    waits = stranger.post(WAITS, data=token | {"low_wait_days": "2", "high_wait_months": "6"})
    currency = stranger.post(CURRENCY, data=token | {"currency": "MKD"})
    assert waits.location == currency.location == "/login"
    assert settings(app) == (1, 3, "EUR")


# Charging reminders


def test_waiting_times_are_saved(app, owner):
    form = fields_in(owner.get("/settings"), WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == ("1", "3")
    answer = save_waits(owner)
    assert (answer.status_code, answer.location) == (302, "/settings")
    assert settings(app) == (2, 6, "EUR")
    form = fields_in(owner.get("/settings"), WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == ("2", "6")


@pytest.mark.parametrize(("days", "months", "expected"), [("30", "12", (30, 12)), (" 2 ", "１", (2, 1))])
def test_waiting_times_that_are_fine(app, owner, days, months, expected):
    assert save_waits(owner, days, months).status_code == 302
    assert settings(app)[:2] == expected


@pytest.mark.parametrize("typed", ["", "0", "31", "-1", "1.5", "x", "1e1", "²", "9" * 5000])
def test_wrong_days(app, owner, typed):
    page = save_waits(owner, days=typed)
    assert page.status_code == 422 and WRONG_DAYS in words(page) and WRONG_MONTHS not in words(page)
    form = fields_in(page, WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == (typed, "6")
    assert settings(app) == (1, 3, "EUR")


def test_wrong_months(app, owner):
    for typed in ("", "0", "13", "1.5"):
        page = save_waits(owner, months=typed)
        assert page.status_code == 422 and WRONG_MONTHS in words(page) and WRONG_DAYS not in words(page)
        assert fields_in(page, WAITS)["high_wait_months"] == typed
    page = words(save_waits(owner, "", ""))
    assert WRONG_DAYS in page and WRONG_MONTHS in page
    assert settings(app) == (1, 3, "EUR")


def test_form_without_its_fields(app, owner):
    assert submit(owner, "/settings", to=WAITS).status_code == 422
    assert submit(owner, "/settings", to=CURRENCY).status_code == 422
    assert settings(app) == (1, 3, "EUR")


def test_back_does_not_bring_back_old_values(owner):
    refused = save_waits(owner, days="x")
    assert refused.status_code == 422
    for page in (owner.get("/settings"), refused):
        assert page.headers["Cache-Control"] == "no-store"


# Home currency


def test_currency_can_change_before_the_first_price(app, owner):
    add_device(owner)
    with app.app_context():
        remember_rate(get_db(), "USD", 900_000)
        get_db().commit()
    page = owner.get("/settings")
    assert fields_in(page, CURRENCY)["currency"] == "EUR" and LOCKED not in words(page)
    assert re.findall(r'type="radio" name="currency" value="(\w+)"', page.text) == ["EUR", "MKD", "USD", "GBP"]
    answer = pick(owner, "MKD")
    assert (answer.status_code, answer.location) == (302, "/settings")
    assert settings(app) == (1, 3, "MKD") and last_rates(app) == []
    assert fields_in(owner.get("/settings"), CURRENCY)["currency"] == "MKD"


def test_same_currency_keeps_the_last_rates(app, owner):
    with app.app_context():
        remember_rate(get_db(), "USD", 900_000)
        get_db().commit()
    assert pick(owner, "EUR").status_code == 302
    assert last_rates(app) == ["USD"]


@pytest.mark.parametrize("make_price", [
    device_with_price, device_with_a_price_of_0, device_with_expected_price, lot_without_a_total, lot_cost,
    device_cost, general_cost, part_with_price, part_taken_out_with_price,
])
def test_currency_is_locked_by_any_price(app, owner, make_price):
    form = fields_in(owner.get("/settings"), CURRENCY)
    make_price(owner)
    page = owner.get("/settings")
    assert 'name="currency"' not in page.text and CURRENCY not in page.text
    assert f"EUR. {LOCKED}, because there are prices." in words(page)
    before = last_rates(app)
    answer = owner.post(CURRENCY, data=form.to_dict() | {"currency": "MKD"})
    assert answer.status_code == 409
    assert settings(app) == (1, 3, "EUR") and last_rates(app) == before


def test_part_without_a_price_locks_nothing(app, owner):
    add_device(owner)
    add_part(owner)
    add_part(owner, where="installed", device="1")
    assert pick(owner, "MKD").status_code == 302
    assert settings(app)[2] == "MKD"


def test_price_saved_while_the_page_was_open(app, owner):
    form = fields_in(owner.get("/settings"), CURRENCY).to_dict() | {"currency": "MKD"}
    device_with_price(owner)
    page = owner.post(CURRENCY, data=form)
    assert page.status_code == 409 and TOO_LATE in words(page)
    assert LOCKED in words(page) and 'name="currency"' not in page.text
    assert settings(app)[2] == "EUR"


def test_unknown_currency(app, owner):
    page = pick(owner, "XXX")
    assert page.status_code == 422 and "Pick your home currency." in words(page)
    assert settings(app)[2] == "EUR"


def test_price_that_is_being_saved_counts(app, owner):
    """The change has to wait for the other one, and then sees its price."""

    def change():
        with app.app_context():
            get_settings()  # The read that is still open when a form is sent.
            return change_currency(get_db(), "MKD")

    with app.app_context(), ThreadPoolExecutor(1) as pool:
        db = get_db()
        db.add(Cost(**COST, form_key="first"))
        db.flush()
        changed = pool.submit(change)
        with pytest.raises(TimeoutError):
            changed.result(timeout=0.5)
        db.commit()
        assert changed.result(timeout=10) is False
    assert settings(app)[2] == "EUR"


# For other forms on this page


def test_page_text_for_another_form(app, owner):
    with app.test_request_context("/settings"):
        page = settings_page_text(
            errors={"high_wait_months": "Wrong."}, typed={"high_wait_months": "<x>"}, message="Something <b> else."
        )
    assert "Something &lt;b&gt; else." in page and "Wrong." in page
    assert 'value="&lt;x&gt;"' in page and re.search(r'name="low_wait_days" value="1"', page)
