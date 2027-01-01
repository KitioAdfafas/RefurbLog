import html
import re
import unicodedata

import pytest
from conftest import PASSWORD, count_devices, read_form, read_token, submit, words
from sqlalchemy import text

import refurblog.login
from refurblog.database import get_db, get_settings, make_engine

ADDRESS = "/settings/password"
NEW = "a newer password"
NOT_RIGHT = "That password is not right."
CHANGED = "The new password is set. Every other phone and PC has to log in again."
LOG_IN_AGAIN = "The password was changed. Log in with the new one."


def change(client, old=PASSWORD, password=NEW, again=None):
    """Fill in the page and save. Returns the answer."""
    return submit(client, ADDRESS, old_password=old, password=password, again=password if again is None else again)


def log_in(client, password):
    return submit(client, "/login", password=password)


def logged_in(app, password=PASSWORD):
    """One more browser that is logged in."""
    client = app.test_client()
    assert log_in(client, password).location == "/"
    return client


def saved(app):
    with app.app_context():
        settings = get_settings()
        return settings.password_hash, settings.login_key


def test_settings_lead_to_the_page(owner):
    page = owner.get("/settings")
    assert f'href="{ADDRESS}"' in page.text and CHANGED not in page.text
    page = owner.get(ADDRESS)
    assert page.status_code == 200
    fields = dict(re.findall(r'<input type="password" id="(\w+)" name="\1" autocomplete="([\w-]+)"', page.text))
    assert list(fields.values()) == ["current-password", "new-password", "new-password"]
    # A rule for something with the same id on another page once made a field invisible.
    css = owner.get("/static/app.css").text
    assert not [name for name in fields if re.search(rf"#{name}\b", css)]


def test_change_the_password(app, owner):
    answer = change(owner)
    assert answer.status_code == 302
    assert CHANGED in words(owner.get(answer.location))
    phone = app.test_client()
    assert NOT_RIGHT in log_in(phone, PASSWORD).text
    assert log_in(phone, NEW).location == "/"


def test_other_browsers_are_logged_out(app, owner):
    phone = logged_in(app)
    stolen = app.test_client()
    stolen.set_cookie("refurblog_session", owner.get_cookie("refurblog_session").value)
    assert stolen.get("/").status_code == 200
    change(owner)
    assert owner.get("/").status_code == 200
    assert phone.get("/").location == stolen.get("/").location == "/login"
    assert owner.get_cookie("refurblog_session").expires is not None  # It still lasts 31 days.


@pytest.mark.parametrize("old", ["wrong", "", NEW, PASSWORD + " "])
def test_wrong_old_password(app, owner, old):
    before = saved(app)
    answer = change(owner, old=old)
    assert answer.status_code == 422 and NOT_RIGHT in answer.text
    assert 'id="old_password-error"' in answer.text and 'aria-describedby="old_password-error"' in answer.text
    assert saved(app) == before and owner.get("/").status_code == 200


def test_guessing_is_slowed_down(app, owner):
    # The clock stands still. On a busy computer, the wait could already be 29 seconds otherwise.
    app.extensions["refurblog_login_limiter"] = refurblog.login.LoginLimiter(clock=lambda: 0.0)
    before = saved(app)
    for _ in range(5):
        assert change(owner, old="wrong").status_code == 422
    answer = change(owner)
    assert answer.status_code == 429
    assert "Too many wrong passwords. Try again in 30 seconds." in answer.text
    assert saved(app) == before
    # Guesses here and on the login page count together.
    assert log_in(app.test_client(), PASSWORD).status_code == 429


def test_right_password_clears_the_count(app, owner):
    for _ in range(4):
        change(owner, old="wrong")
    assert change(owner).status_code == 302
    for _ in range(4):
        assert change(owner, old="wrong").status_code == 422
    assert change(owner, old=NEW, password=PASSWORD).status_code == 302


def test_mistake_in_the_new_password_is_no_guess(app, owner):
    for _ in range(7):
        assert change(owner, password="short").status_code == 422
    assert change(owner).status_code == 302


@pytest.mark.parametrize(("fields", "message"), [
    ({"password": "1234567"}, "The password needs at least 8 characters."),
    ({"password": unicodedata.normalize("NFD", "éééé")}, "The password needs at least 8 characters."),
    ({"again": "something else"}, "The two passwords are not the same."),
    ({"again": ""}, "The two passwords are not the same."),
])
def test_new_password_mistakes(app, owner, fields, message):
    before = saved(app)
    answer = change(owner, **fields)
    assert answer.status_code == 422 and message in answer.text
    assert saved(app) == before


def test_missing_fields_are_a_mistake_too(app, owner):
    before = saved(app)
    assert submit(owner, ADDRESS).status_code == 422
    assert saved(app) == before


def test_same_letters_from_two_keyboards(app, owner):
    composed = unicodedata.normalize("NFC", "лозинќа-é")
    typed = unicodedata.normalize("NFD", composed)
    assert change(owner, password=typed, again=composed).status_code == 302
    assert change(owner, old=composed, password=NEW).status_code == 302


@pytest.mark.parametrize("fields", [
    {"old": "typed-old-1"}, {"again": "typed-again-1"}, {"password": "typed-1"}, {},
])
def test_no_password_comes_back_in_the_page(app, owner, caplog, fields):
    typed = {"old": PASSWORD, "password": "typed-new-1"} | fields
    answer = change(owner, **typed)
    assert answer.status_code == (422 if "old" in fields or "again" in fields or "password" in fields else 302)
    pages = [answer, owner.get(answer.location)] if answer.location else [answer]
    for page in pages:
        for secret in {"again": typed["password"], **typed}.values():
            assert secret not in html.unescape(page.text)
            assert secret not in str(page.headers) and secret not in caplog.text


def test_needs_a_login(app, owner):
    before = saved(app)
    stranger = app.test_client()
    assert stranger.get(ADDRESS).location == f"/login?next={ADDRESS}"
    token = read_token(stranger.get("/login"))
    form = {"old_password": PASSWORD, "password": NEW, "again": NEW}
    assert stranger.post(ADDRESS, data=form | {"csrf_token": token}).location == "/login"
    assert owner.post(ADDRESS, data=form).status_code == 400  # without the token of the form
    assert saved(app) == before


def test_before_the_first_start(client):
    assert client.get(ADDRESS).location == "/start"


@pytest.mark.parametrize("moment", ["check_password_hash", "generate_password_hash"])
def test_app_can_save_while_it_hashes(app, owner, data_dir, monkeypatch, moment):
    """Hashing takes a moment, and can wait for a photo. Nobody else may have to wait for that."""
    real = getattr(refurblog.login, moment)

    def save_something_else_first(*args, **options):
        with make_engine(data_dir / "refurblog.db").begin() as connection:
            connection.execute(text("PRAGMA busy_timeout = 0"))
            connection.execute(text("UPDATE settings SET home_currency = 'MKD'"))
        return real(*args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(refurblog.login, moment, save_something_else_first)
        assert change(owner).status_code == 302
    with app.app_context():
        assert get_settings().home_currency == "MKD"
    assert log_in(app.test_client(), NEW).location == "/"


def test_password_that_was_changed_in_the_meantime(app, owner, monkeypatch):
    """Somebody with the old password must not undo a change that was made because of them."""
    phone = logged_in(app)
    real = refurblog.login.generate_password_hash

    def other_one_is_faster(*args, **options):
        monkeypatch.setattr(refurblog.login, "generate_password_hash", real)
        # Hashing waits for the lock, and this thread has it.
        monkeypatch.setattr(refurblog.login, "hashing", refurblog.login.Lock())
        assert change(phone, password="the faster password").status_code == 302
        return real(*args, **options)

    monkeypatch.setattr(refurblog.login, "generate_password_hash", other_one_is_faster)
    answer = change(owner)
    assert answer.location == "/login" and owner.get("/").location == "/login"
    assert log_in(app.test_client(), "the faster password").location == "/"
    assert log_in(app.test_client(), NEW).status_code == 422


def test_wait_is_for_this_address_only(app, owner):
    """Somebody who guesses must not keep the owner out."""
    def guess(client, address, to, **fields):
        token = read_token(client.get(to))
        return client.post(to, data={"csrf_token": token} | fields, environ_base={"REMOTE_ADDR": address}).status_code

    new = {"password": NEW, "again": NEW}
    for _ in range(5):
        guess(owner, "192.0.2.1", ADDRESS, old_password="wrong", **new)
    assert guess(owner, "192.0.2.1", ADDRESS, old_password=PASSWORD, **new) == 429
    assert guess(app.test_client(), "192.0.2.2", "/login", password=PASSWORD) == 302
    assert guess(owner, "192.0.2.2", ADDRESS, old_password=PASSWORD, **new) == 302


def test_double_tap_says_that_the_password_was_changed(app, owner):
    """The browser shows the answer to the second one, which still has the old cookie."""
    form = {"csrf_token": read_token(owner.get(ADDRESS)), "old_password": PASSWORD, "password": NEW, "again": NEW}
    second = app.test_client()
    second.set_cookie("refurblog_session", owner.get_cookie("refurblog_session").value)
    assert owner.post(ADDRESS, data=form).status_code == 302
    assert second.post(ADDRESS, data=form).location == "/login"
    assert LOG_IN_AGAIN in words(second.get("/login"))
    assert log_in(second, NEW).location == "/"


def test_double_tap_right_after_the_login_check(app, owner, monkeypatch):
    """The first one is saved after the second one was let in, and before that one reads the old password."""
    phone = logged_in(app)
    real = refurblog.login.new_password_errors

    def first_one_is_saved(*args):
        monkeypatch.setattr(refurblog.login, "new_password_errors", real)
        assert change(phone).status_code == 302
        return real(*args)

    monkeypatch.setattr(refurblog.login, "new_password_errors", first_one_is_saved)
    assert change(owner).location == "/login"
    assert LOG_IN_AGAIN in words(owner.get("/login"))


def test_login_page_only_says_so_after_a_change(app, owner):
    phone = logged_in(app)
    assert LOG_IN_AGAIN not in words(app.test_client().get("/login"))
    submit(phone, "/", to="/logout")
    change(owner)
    assert LOG_IN_AGAIN not in words(phone.get("/login"))


def test_form_in_another_tab_still_works(app, owner):
    """What was typed there is not lost. Only other browsers have to log in again."""
    device = {"type": "laptop", "model": "Dell", "status": "arrived", "got_on": "2026-12-24"}
    form = read_form(owner, "/devices/add") | device
    change(owner)
    assert owner.post("/devices/add", data=form).status_code == 302
    assert count_devices(app) == 1


def test_failed_save_keeps_the_hash_out_of_the_log(app, owner, monkeypatch, caplog):
    before = saved(app)
    made = []
    real = refurblog.login.generate_password_hash

    def keep(*args, **options):
        made.append(real(*args, **options))
        return made[0]

    monkeypatch.setattr(refurblog.login, "generate_password_hash", keep)
    with app.app_context():
        full = "BEGIN SELECT RAISE(ABORT, 'disk is full'); END"
        get_db().execute(text(f"CREATE TRIGGER full BEFORE UPDATE ON settings {full}"))
        get_db().commit()
    assert change(owner).status_code == 500
    assert "disk is full" in caplog.text
    for secret in (*made, *before, NEW, PASSWORD):
        assert secret not in caplog.text
    assert saved(app) == before and owner.get("/").status_code == 200
