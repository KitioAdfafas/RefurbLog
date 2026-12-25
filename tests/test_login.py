import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import PASSWORD, first_start, read_token, submit
from sqlalchemy import text

import refurblog.login
from refurblog import create_app
from refurblog.database import get_db, get_settings, make_engine
from refurblog.login import PUBLIC, LoginLimiter, safe_next


def test_login_page_leads_to_first_start_when_there_is_no_password(client):
    assert client.get("/login").location == "/start"


def test_every_page_needs_the_password(app, owner):
    stranger = app.test_client()
    for rule in app.url_map.iter_rules():
        if "GET" in rule.methods and not rule.arguments and rule.endpoint not in PUBLIC:
            assert stranger.get(rule.rule).location.startswith("/login")


def test_unknown_address_needs_no_password(app, owner):
    page = app.test_client().get("/nothing/here")
    assert page.status_code == 404 and "This page does not exist." in page.text


def test_wrong_and_right_password(app, owner):
    phone = app.test_client()
    assert "That password is not right." in submit(phone, "/login", password="wrong").text
    assert phone.get("/").location == "/login"
    assert submit(phone, "/login", password=PASSWORD).location == "/"
    assert phone.get("/").status_code == 200


def test_login_returns_to_the_page_you_asked_for(app):
    app.add_url_rule("/devices/<number>", "device", lambda number: number)
    first_start(app.test_client())
    phone = app.test_client()
    login_page = phone.get("/devices/20261224-01?show=parts").location
    assert submit(phone, login_page, password=PASSWORD).location == "/devices/20261224-01?show=parts"


def test_login_form_remembers_the_page_you_asked_for(app, owner):
    page = app.test_client().get("/login?next=/devices/1?show=parts%26sort=name").text
    [address] = re.findall(r'action="([^"]*)"', page)
    assert address == "/login?next=/devices/1?show%3Dparts%26sort%3Dname"


def test_form_sent_while_logged_out_leads_to_login(app, owner):
    # Its address may only accept forms, so login must not lead back to it.
    assert app.test_client().post("/logout").location == "/login"


@pytest.mark.parametrize("target", [
    None, "", "https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "javascript:alert(1)",
])
def test_login_never_leads_to_another_site(target):
    assert safe_next(target) == "/"


@pytest.mark.parametrize(("current", "target"), [
    ("http://localhost/?q=dell&sort=price", "/login?next=/?q%3Ddell%26sort%3Dprice"),
    ("http://localhost/", "/login"),
    ("", "/login"),
    ("https://evil.example/devices/1", "/login?next=/devices/1"),
    ("http://[", "/login"),
])
def test_search_after_a_logout_opens_the_login_page(app, owner, current, target):
    # Otherwise the login page would land in the list. It leads back to the page, not to the part.
    answer = app.test_client().get("/?q=del", headers={"HX-Request": "true", "HX-Current-URL": current})
    assert (answer.status_code, answer.data, answer.headers["HX-Redirect"]) == (204, b"", target)


def test_row_button_after_a_logout_opens_the_login_page(app, owner):
    headers = {"HX-Request": "true", "HX-Current-URL": "http://localhost/lots/add"}
    answer = app.test_client().post("/lots/add", headers=headers)
    assert (answer.status_code, answer.headers["HX-Redirect"]) == (204, "/login?next=/lots/add")


def test_part_of_a_page_before_the_first_start(client):
    answer = client.get("/", headers={"HX-Request": "true"})
    assert (answer.status_code, answer.headers["HX-Redirect"]) == (204, "/start")


def test_login_page_is_skipped_when_logged_in(owner):
    assert owner.get("/login").location == "/"
    assert owner.get("/login?next=/devices/1").location == "/devices/1"
    assert owner.get("/login?next=//evil.example").location == "/"


def test_second_login_page_in_the_same_browser_leads_on_too(app, owner):
    phone = app.test_client()
    token = read_token(phone.get("/login?next=/devices/2"))
    submit(phone, "/login", password=PASSWORD)
    answer = phone.post("/login?next=/devices/2", data={"csrf_token": token, "password": PASSWORD})
    assert answer.location == "/devices/2"


def test_sixth_try_has_to_wait(app, owner):
    phone = app.test_client()
    for _ in range(5):
        submit(phone, "/login", password="wrong")
    answer = submit(phone, "/login", password=PASSWORD)
    assert answer.status_code == 429
    assert "Too many wrong passwords. Try again in 30 seconds." in answer.text


def test_passwords_are_checked_one_at_a_time(app, owner, monkeypatch):
    # Every check needs about 32 MB, so several at once would go over the memory target.
    running, most = [], []

    def slow_check(*_):
        running.append(1)
        most.append(len(running))
        time.sleep(0.02)
        running.pop()
        return False

    monkeypatch.setattr(refurblog.login, "check_password_hash", slow_check)
    phones = [app.test_client() for _ in range(4)]
    tokens = [read_token(phone.get("/login")) for phone in phones]

    def guess(phone, token):
        return phone.post("/login", data={"csrf_token": token, "password": "wrong"}).status_code

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(guess, phones, tokens)) == [422] * 4
    assert most == [1] * 4


@pytest.mark.parametrize(("seconds", "words"), [
    (1, "1 second"), (30, "30 seconds"), (60, "60 seconds"), (61, "2 minutes"), (900, "15 minutes"),
])
def test_wait_is_shown_in_plain_words(app, owner, monkeypatch, seconds, words):
    monkeypatch.setattr(LoginLimiter, "start_try", lambda self, address: seconds)
    answer = submit(app.test_client(), "/login", password=PASSWORD)
    assert f"Try again in {words}." in answer.text


def test_right_password_clears_the_count(app, owner):
    phone = app.test_client()
    for _ in range(3):
        for _ in range(4):
            assert submit(phone, "/login", password="wrong").status_code == 422
        assert submit(phone, "/login", password=PASSWORD).location == "/"
        submit(phone, "/", to="/logout")


def test_wait_doubles_up_to_15_minutes():
    now = [0.0]
    limiter = LoginLimiter(clock=lambda: now[0])
    assert [limiter.start_try("phone") for _ in range(5)] == [0] * 5
    waits = []
    for _ in range(7):
        waits.append(limiter.start_try("phone"))
        now[0] += waits[-1]
        assert limiter.start_try("phone") == 0
    assert waits == [30, 60, 120, 240, 480, 900, 900]
    assert limiter.start_try("pc") == 0


def test_refused_try_does_not_make_the_wait_longer():
    now = [0.0]
    limiter = LoginLimiter(clock=lambda: now[0])
    for _ in range(5):
        limiter.start_try("phone")
    now[0] = 10.5
    assert [limiter.start_try("phone") for _ in range(20)] == [20] * 20
    now[0] = 30
    assert limiter.start_try("phone") == 0


def test_an_hour_without_tries_clears_the_count():
    now = [0.0]
    limiter = LoginLimiter(clock=lambda: now[0])
    for _ in range(5):
        limiter.start_try("phone")
    now[0] = 3600
    assert [limiter.start_try("phone") for _ in range(5)] == [0] * 5
    assert limiter.start_try("phone") == 30


def test_many_tries_at_once_cannot_slip_through():
    class SlowAddress(str):
        """Pauses whenever the count is read or written, so the tries overlap."""

        def __hash__(self):
            time.sleep(0.001)
            return super().__hash__()

    limiter = LoginLimiter(clock=lambda: 0.0)
    with ThreadPoolExecutor(20) as pool:
        waits = list(pool.map(limiter.start_try, [SlowAddress("phone")] * 100))
    assert waits.count(0) == 5


def test_same_letters_from_another_keyboard(app, client):
    first_start(client, password=unicodedata.normalize("NFC", "лозинќа-é"))
    typed = unicodedata.normalize("NFD", "лозинќа-é")
    assert submit(app.test_client(), "/login", password=typed).location == "/"


def test_login_survives_a_restart(data_dir):
    before = create_app(data_dir).test_client()
    first_start(before)
    after = create_app(data_dir).test_client()
    after.set_cookie("refurblog_session", before.get_cookie("refurblog_session").value)
    assert after.get("/").status_code == 200


def test_login_lasts_31_days_after_the_last_visit(app, owner, monkeypatch):
    def visit(day):
        """Open the home page on that day, with the cookie as it is."""
        monkeypatch.setattr(time, "time", lambda: start + day * 24 * 3600)
        phone = app.test_client()
        phone.set_cookie("refurblog_session", cookie)
        page = phone.get("/")
        return page.status_code, phone.get_cookie("refurblog_session")

    start = time.time()
    cookie = owner.get_cookie("refurblog_session").value
    assert owner.get_cookie("refurblog_session").expires is not None
    status, renewed = visit(30)
    assert status == 200
    assert visit(32)[0] == 302
    cookie = renewed.value
    assert visit(60)[0] == 200
    assert visit(62)[0] == 302


def test_log_out(owner):
    assert owner.get("/logout").status_code == 405
    submit(owner, "/", to="/logout")
    assert owner.get("/").location == "/login"


def test_log_out_button_is_only_there_when_logged_in(app, owner):
    assert "Log out" in owner.get("/").text
    assert "Log out" in owner.get("/nothing/here").text
    stranger = app.test_client()
    assert "Log out" not in stranger.get("/login").text
    assert "Log out" not in stranger.get("/nothing/here").text


def test_unreadable_settings_still_show_a_page(app, owner):
    with app.app_context():
        get_db().execute(text("DROP TABLE settings"))
        get_db().commit()
    page = owner.get("/")
    assert page.status_code == 500 and "Something went wrong." in page.text


def test_new_password_logs_out_everywhere(app, owner):
    typed = "a newer password\n" * 2
    assert app.test_cli_runner().invoke(args=["new-password"], input=typed).exit_code == 0
    assert owner.get("/").location == "/login"
    assert "That password is not right." in submit(owner, "/login", password=PASSWORD).text
    assert submit(owner, "/login", password="a newer password").location == "/"


def test_new_password_works_without_waiting_for_the_old_one(app, owner):
    phone = app.test_client()
    for _ in range(6):
        answer = submit(phone, "/login", password="forgotten")
    assert answer.status_code == 429
    app.test_cli_runner().invoke(args=["new-password"], input="a newer password\n" * 2)
    assert submit(phone, "/login", password="a newer password").location == "/"


def test_new_password_says_what_happened_and_shows_no_password(app, owner):
    result = app.test_cli_runner().invoke(args=["new-password"], input="a newer password\n" * 2)
    assert "The new password is set. Every phone and PC has to log in again." in result.output
    assert "a newer password" not in result.output


def test_new_password_asks_again_after_a_mistake(app, owner):
    typed = "short\n" + "a newer password\n" + "a typing mistake\n" + "a newer password\n" * 2
    result = app.test_cli_runner().invoke(args=["new-password"], input=typed)
    assert "The password needs at least 8 characters." in result.output
    assert result.exit_code == 0
    assert submit(app.test_client(), "/login", password="a newer password").location == "/"


def test_new_password_before_first_start(app):
    result = app.test_cli_runner().invoke(args=["new-password"], input="a newer password\n" * 2)
    assert result.exit_code == 1
    assert "There is no password yet. Open RefurbLog in a browser to set it up." in result.output
    with app.app_context():
        assert get_settings() is None


@pytest.mark.parametrize("moment", ["password_problem", "generate_password_hash"])
def test_app_can_save_while_the_command_waits_or_hashes(app, owner, data_dir, monkeypatch, moment):
    real = getattr(refurblog.login, moment)

    def save_something_else_first(*args, **options):
        with make_engine(data_dir / "refurblog.db").begin() as connection:
            connection.execute(text("PRAGMA busy_timeout = 0"))
            connection.execute(text("UPDATE settings SET home_currency = 'MKD'"))
        return real(*args, **options)

    monkeypatch.setattr(refurblog.login, moment, save_something_else_first)
    result = app.test_cli_runner().invoke(args=["new-password"], input="a newer password\n" * 2)
    assert result.exit_code == 0, result.output
    with app.app_context():
        assert get_settings().home_currency == "MKD"
    assert submit(app.test_client(), "/login", password="a newer password").location == "/"
