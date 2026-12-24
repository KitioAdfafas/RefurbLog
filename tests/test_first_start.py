import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from conftest import PASSWORD, first_start, read_token, submit
from werkzeug.security import check_password_hash

from refurblog.database import get_settings


def test_first_visit_leads_to_first_start(client):
    assert client.get("/").location == "/start"


def test_first_start_saves_and_logs_in(app, client):
    assert first_start(client, currency="MKD").location == "/"
    assert "No devices yet." in client.get("/").text
    with app.app_context():
        assert get_settings().home_currency == "MKD"
        assert PASSWORD not in get_settings().password_hash


@pytest.mark.parametrize(("mistake", "message"), [
    ({"password": "1234567", "again": "1234567"}, "The password needs at least 8 characters."),
    ({"again": "something else"}, "The two passwords are not the same."),
    ({"currency": ""}, "Pick your home currency."),
    ({"currency": "CHF"}, "Pick your home currency."),
])
def test_first_start_mistakes(app, client, mistake, message):
    fields = {"password": PASSWORD, "again": PASSWORD, "currency": "EUR"} | mistake
    answer = submit(client, "/start", **fields)
    assert answer.status_code == 422 and message in answer.text
    with app.app_context():
        assert get_settings() is None


def test_second_browser_cannot_take_over(app):
    first, second = app.test_client(), app.test_client()
    token = read_token(second.get("/start"))
    first_start(first)
    late = dict(csrf_token=token, password="another password", again="another password", currency="USD")
    assert second.post("/start", data=late).location == "/"
    with app.app_context():
        assert get_settings().home_currency == "EUR"


def test_form_without_its_token_is_refused(client):
    answer = client.post("/start", data={"password": PASSWORD, "again": PASSWORD, "currency": "EUR"})
    assert answer.status_code == 400 and "This form is no longer valid." in answer.text


def test_only_a_sent_form_can_save(app, client):
    fields = {"password": PASSWORD, "again": PASSWORD, "currency": "EUR"}
    assert client.head("/start").status_code == 200
    assert client.head("/start", data=fields).status_code == 200
    with app.app_context():
        assert get_settings() is None


def test_form_left_open_for_hours_still_works(client, monkeypatch):
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() - 3 * 3600)
    token = read_token(client.get("/start"))
    monkeypatch.undo()
    fields = dict(csrf_token=token, password=PASSWORD, again=PASSWORD, currency="EUR")
    assert client.post("/start", data=fields).location == "/"


def test_first_start_is_only_shown_once(owner):
    assert owner.get("/start").location == "/"


def test_missing_fields_are_a_mistake_too(client):
    answer = submit(client, "/start")
    assert answer.status_code == 422
    assert "The password needs at least 8 characters." in answer.text
    assert "Pick your home currency." in answer.text


def test_no_currency_is_picked_in_advance(client):
    page = client.get("/start").text
    assert page.count('name="currency"') == 4 and "checked" not in page


def test_after_a_mistake_only_the_currency_is_kept(client):
    answer = submit(client, "/start", password=PASSWORD, again="something else", currency="GBP")
    [picked] = [line for line in answer.text.splitlines() if "checked" in line]
    assert 'value="GBP"' in picked
    assert PASSWORD not in answer.text and "something else" not in answer.text


def test_same_letters_from_two_keyboards_are_one_password(app, client):
    composed = unicodedata.normalize("NFC", "лозинќа-é")
    typed = unicodedata.normalize("NFD", composed)
    assert composed != typed
    answer = submit(client, "/start", password=typed, again=composed, currency="EUR")
    assert answer.location == "/"
    with app.app_context():
        saved = get_settings().password_hash
    assert saved.startswith("scrypt:")
    assert check_password_hash(saved, unicodedata.normalize("NFKC", typed))


def test_accents_do_not_make_a_password_longer(client):
    typed = unicodedata.normalize("NFD", "éééé")
    assert len(typed) == 8
    answer = submit(client, "/start", password=typed, again=typed, currency="EUR")
    assert "The password needs at least 8 characters." in answer.text


def test_two_first_starts_at_the_same_moment(app):
    browsers = [app.test_client() for _ in range(4)]
    tokens = [read_token(browser.get("/start")) for browser in browsers]
    everyone_is_ready = Barrier(4)

    def start(browser, token):
        everyone_is_ready.wait()
        fields = dict(csrf_token=token, password=PASSWORD, again=PASSWORD, currency="EUR")
        return browser.post("/start", data=fields).location

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(start, browsers, tokens)) == ["/"] * 4
    logged_in = []
    for browser in browsers:
        with browser.session_transaction() as session:
            logged_in.append("login_key" in session)
    assert sorted(logged_in) == [False, False, False, True]


def test_login_starts_a_fresh_session(app, client):
    client.get("/start")
    with client.session_transaction() as session:
        session["from_before"] = "someone else's"
    first_start(client)
    with client.session_transaction() as session, app.app_context():
        assert dict(session) == {"login_key": get_settings().login_key, "_permanent": True}


def test_login_cookie_stays_with_refurblog(client):
    cookie = first_start(client).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
