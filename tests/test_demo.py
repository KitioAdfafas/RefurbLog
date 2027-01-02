"""The demo: made-up data in a folder of its own, and never anything of the real app."""

import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

import pytest
from conftest import PASSWORD, add_device, read_form, read_token, sell, submit, words
from PIL import Image
from sqlalchemy import Date, DateTime, String, func, select

from refurblog import create_app, jobs
from refurblog import demo as demo_module
from refurblog.database import get_db, get_settings
from refurblog.demo import DEMO_PASSWORD, demo_wanted, new_demo_folder
from refurblog.demo_photos import drawn_photo
from refurblog.device_store import every_device, every_part
from refurblog.jobs import run_backup
from refurblog.models import STATUSES, Base, Cost, Device, Lot, Part, Photo
from refurblog.problems import StartProblem
from refurblog.reminders import due_on
from refurblog.sums import device_sums, four_numbers, lot_sums, months, part_list, pile_left, pile_of

LINE = "Everything here is made up. It starts over every day and with every restart."
COOKIE, DEMO_COOKIE = "refurblog_session", "refurblog_demo_session"
LEFT_OUT = ("/settings/password", "/settings/backup-folder", "/settings/backup", "/settings/test-email")
MAIL = {
    "REFURBLOG_SMTP_HOST": "smtp.example.com",
    "REFURBLOG_SMTP_USER": "me@example.com",
    "REFURBLOG_SMTP_PASSWORD": "mail-secret-1234",
    "REFURBLOG_EMAIL_TO": "you@example.com",
}


@pytest.fixture(autouse=True)
def demo_place(tmp_path, monkeypatch):
    """Where the demos of a test make their folders, instead of /var/tmp."""
    place = tmp_path / "demo-place"
    place.mkdir()
    monkeypatch.setattr(demo_module, "PLACE", str(place))
    return place


@pytest.fixture
def clock(monkeypatch):
    """Sets the date for the whole app, and the time of its clock. Only what this patches knows about it."""

    def set_clock(day, hour="12:00"):
        moment = datetime.fromisoformat(f"{day} {hour}").astimezone()

        class Day(date):
            @classmethod
            def today(cls):
                return date.fromisoformat(day)

        monkeypatch.setattr("refurblog.device_store.date", Day)
        monkeypatch.setattr("refurblog.clock.now", lambda: moment)
        return date.fromisoformat(day)

    return set_clock


def log_in(client, password=DEMO_PASSWORD):
    return submit(client, "/login", password=password)


@pytest.fixture
def start(monkeypatch):
    """Starts a demo and gives a browser that is logged in."""

    def start_demo():
        monkeypatch.setenv("REFURBLOG_DEMO", "1")
        client = create_app().test_client()
        assert log_in(client).status_code == 302
        return client

    return start_demo


@pytest.fixture
def demo(start):
    return start()


def addresses(app):
    """Every address that opens a page, with the ids of some rows that are there and of one that is not."""
    with app.app_context():
        tables = {"device_id": Device, "lot_id": Lot, "cost_id": Cost, "part_id": Part, "photo_id": Photo}
        ids = {name: [*get_db().scalars(select(table.id))][::3] + [9999] for name, table in tables.items()}
    found = []
    for rule in app.url_map.iter_rules():
        if "GET" not in rule.methods or rule.endpoint in ("static", "photos.file"):
            continue
        assert len(rule.arguments) < 2
        if not rule.arguments:
            found.append(rule.rule)
        for name in rule.arguments:
            found += [re.sub("<.*>", str(row_id), rule.rule) for row_id in ids.get(name, [1, 2, 9999])]
    assert len(found) > 60
    return found


# The data


def test_example_lot_has_exactly_its_numbers(demo):
    with demo.application.app_context():
        [lot] = get_db().scalars(select(Lot).where(Lot.name == "Lot of 4 laptops"))
        assert [device.name for device in lot.devices] == ['Dell 14"', 'Aspire 3 17"', "Latitude E5430", "Old Acer"]
        sums = device_sums(lot.devices, "EUR")
        dell, aspire, latitude, acer = (sums[device.id] for device in lot.devices)
        for device in (dell, aspire, latitude, acer):
            assert [line.cents for line in device.lines[:2]] == [3000, 500]
        assert [device.cost for device in (dell, aspire, latitude, acer)] == [5000, 4500, 3500, 1000]
        assert [device.sold_for for device in (dell, aspire, latitude)] == [12000, 10000, 7000]
        assert [device.profit for device in (dell, aspire, latitude)] == [7000, 5500, 3500]
        together = lot_sums(lot, "EUR")
        assert (together.paid, together.got_back, together.ahead, together.profit) == (14000, 29000, 15000, 16000)
        assert lot.devices[3].status == "for_parts" and lot.devices[3].sold_on is None
        address, dell_id = f"/lots/{lot.id}", lot.devices[0].id
    page = words(demo.get(address))
    assert "Paid 140 EUR" in page and "Got back 290 EUR" in page and "150 ahead" in page
    assert "Profit so far +160 EUR" in page
    assert "+70 EUR" in words(demo.get(f"/devices/{dell_id}"))
    assert "Old Acer 10 EUR left Cost 35, took out SSD and RAM" in words(demo.get("/parts"))


@pytest.mark.parametrize("day", [
    "2027-01-01", "2027-01-02", "2027-01-31", "2027-03-01", "2028-02-29", "2028-03-01", "2027-05-31", "2027-06-15",
    "2027-12-31",
])
def test_demo_on_any_day(clock, start, day):
    day = clock(day)
    demo = start()
    with demo.application.app_context():
        db = get_db()
        parts = every_part(db)
        devices = every_device(db, parts)
        general = db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None))).all()
        numbers = four_numbers(devices, "EUR", day, parts)
        assert (numbers.profit, numbers.sold, numbers.sold_parts) == (16000, 3, 0)
        assert pile_left(pile_of(devices, "EUR")) == 1000
        rows = months(devices, general, "EUR", parts)
        firsts = [day.replace(day=1)]
        for _ in range(3):
            firsts.append((firsts[-1] - timedelta(days=1)).replace(day=1))
        assert [month.first for month in rows] == firsts
        assert all(2 <= len(month.sold) <= 3 for month in rows)
        assert all(month.general for month in rows)
        assert any(profit < 0 for month in rows[1:] for _, profit in month.sold)

        due = [(due_on(device, get_settings()), device) for device in devices]
        due = sorted(when for when, _ in due if when)
        assert due[:2] == [day - timedelta(days=5), day] and len(due) == 3
        assert timedelta(days=12) <= due[2] - day <= timedelta(days=15)

        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                if isinstance(column.type, (Date, DateTime)):
                    newest = db.scalar(select(func.max(column)))
                    assert newest is None or newest <= day, column
        for device in devices:
            bought = device.lot.bought_on if device.lot else device.bought_on
            assert device.got_on is None or not bought or bought <= device.got_on
            if device.number:
                assert device.number.startswith(f"{device.got_on:%Y%m%d}-")
            days = [check.checked_on for check in device.checks if check.checked_on] + [device.battery_on]
            days += [cost.spent_on for cost in device.costs] + [move.taken_on for move in device.taken_out]
            assert all(device.got_on <= when for when in days if when), device.name
            assert device.sold_on is None or all(when <= device.sold_on for when in days if when), device.name
    page = demo.get("/")
    assert f"Profit in {day:%B} +160 EUR" in words(page)
    assert page.text.count('<li class="due">') == 2 and "Due today" in page.text


def test_every_screen_has_something(demo):
    with demo.application.app_context():
        db = get_db()
        parts = every_part(db)
        devices = every_device(db, parts)
        assert {device.status for device in devices} == set(STATUSES)
        assert {device.type for device in devices} == {"laptop", "phone", "tablet"}
        assert {device.grade for device in devices} >= {"A", "B", "C"}
        assert {device.currency for device in devices} >= {"EUR", "MKD", "USD"}
        assert [device.name for device in devices if device.price_cents is None] and len(devices) > 20
        models = [device.model for device in devices]
        assert any(models.count(model) == 2 for model in models)
        assert any(device.battery_health and device.battery_health < 60 for device in devices)
        assert any(not device.remind for device in devices)

        assert {part.state for part in parts} == {
            "to_order", "ordered", "arrived", "in_stock", "installed", "sold", "thrown_away"}
        to_order = part_list(parts, ("to_order",), "EUR")
        assert to_order.without_price == 1 and to_order.total
        assert len(part_list(parts, ("in_stock",), "EUR").rows) == 2
        assert {"weak", "dead"} <= {part.health for part in parts if part.state == "installed"}
        rows = pile_of(devices, "EUR")
        assert sorted(row.left for row in rows) == [0, 1000] and all(row.taken for row in rows)

        full = [device for device in devices if len([c for c in device.checks if c.result in ("pass", "fail")]) >= 10]
        assert any(check.result == "fail" and check.note for device in full for check in device.checks)
        assert any(0 < len(device.checks) < 10 for device in devices) and any(not device.checks for device in devices)
        assert any(check.result == "done" for device in devices for check in device.checks)
        photos = [len(device.photos) for device in devices if device.photos]
        assert len(photos) == 5 and set(photos) == {2, 3}

    parts_page = words(demo.get("/parts"))
    for text in ("without a price", "On the way and arrived", "In stock", "Weak or dead", "Paid off", "10 EUR left"):
        assert text in parts_page
    assert "+160 EUR" in words(demo.get("/money")) and "Thrown away parts" in words(demo.get("/money"))
    home = words(demo.get("/"))
    assert "Charge these" in home and "1 device has no price yet" in home
    grouped = words(demo.get("/?group=status"))
    assert all(text in grouped for code, text in STATUSES.items() if code != "for_parts")


def test_photos_are_small_drawings(demo):
    with demo.application.app_context():
        ids = get_db().scalars(select(Photo.id)).all()
    for photo_id in ids:
        answer = demo.get(f"/photos/{photo_id}/file")
        assert answer.status_code == 200 and len(answer.data) < 100_000
        picture = Image.open(BytesIO(answer.data))
        assert picture.format == "JPEG" and max(picture.size) <= 1400 and not picture.getexif()
    pictures = [demo.get(f"/photos/{photo_id}/file").data for photo_id in ids]
    assert len(set(pictures)) == len(ids)  # No two devices have the same one.
    assert drawn_photo("phone", 1) is drawn_photo("phone", 1)  # They are drawn once, also for the next day.


def test_nothing_looks_real(demo):
    with demo.application.app_context():
        db = get_db()
        serials = db.scalars(select(Device.serial)).all()
        assert all(re.fullmatch(r"DEMO-\d{4}", serial) for serial in serials) and len(set(serials)) == len(serials)
        texts = []
        for table in Base.metadata.sorted_tables:
            if table.name == "settings":
                continue
            for column in table.columns:
                if isinstance(column.type, String) and column.name not in ("form_key", "file_name", "number"):
                    texts += [text for text in db.scalars(select(column)) if text]
    assert len(texts) > 100
    for text in texts:
        assert not re.search(r"\d{15}|@|://|www\.|\.com", text), text
        assert not re.search(r"\+?\d(?:[ ()/-]?\d){6,}", text), text  # a phone number


def test_filling_uses_the_rules_of_the_app(demo):
    """Everything can be opened and saved again with its normal form."""
    with demo.application.app_context():
        ids = get_db().scalars(select(Device.id)).all()
    for device_id in ids:
        address = f"/devices/{device_id}/edit"
        answer = demo.post(address, data=read_form(demo, address))
        assert answer.status_code == 302, words(answer)
    assert "+160 EUR" in words(demo.get("/"))


# The line and the login


def test_every_page_says_demo(demo):
    opened = 0
    for address in addresses(demo.application):
        page = demo.get(address, follow_redirects=True)
        assert page.status_code in (200, 404), address
        assert page.mimetype == "text/html", address
        assert page.text.count(LINE) == 1, address
        assert page.text.index(LINE) < page.text.index("<header>")
        opened += page.status_code == 200
    assert opened > 60
    assert "This page does not exist." in demo.get("/nothing/here").text
    demo.application.config["MAX_CONTENT_LENGTH"] = 10
    for address in ("/devices/1/photos", "/devices/add"):
        page = demo.post(address, data={"csrf_token": "x" * 100})
        assert page.status_code == 413 and page.text.count(LINE) == 1
    demo.application.config["MAX_CONTENT_LENGTH"] = None
    page = demo.post("/devices/add")
    assert page.status_code == 400 and page.text.count(LINE) == 1
    visitor = demo.application.test_client()
    for address in ("/login", "/nothing/here"):
        assert visitor.get(address).text.count(LINE) == 1
    wrong = log_in(visitor, "wrong password")
    assert wrong.status_code == 422 and wrong.text.count(LINE) == 1


def test_password_is_filled_in(demo):
    visitor = demo.application.test_client()
    assert visitor.get("/").location == "/login"
    page = visitor.get("/login")
    fields = read_form(visitor, "/login")
    assert fields["password"] == DEMO_PASSWORD == "demo-demo"
    assert "demo-demo" in re.sub(r"<[^>]*>", " ", page.text)
    assert visitor.post("/login", data=fields).location == "/"
    assert visitor.get("/").status_code == 200


def test_normal_app_never_says_demo(full, client):
    pages = [client.get(address, follow_redirects=True) for address in addresses(full)]
    visitor = full.test_client()
    pages += [client.get("/nothing/here"), visitor.get("/login"), log_in(visitor, "wrong password")]
    assert all("demo" not in page.text.lower() for page in pages)
    settings = client.get("/settings").text
    assert all(text in settings for text in ("<h2>Email</h2>", "<h2>Backups</h2>", "<h2>Password</h2>"))


def test_settings_of_the_demo(mail_server, start):
    demo = start()
    for method in (demo.get, demo.post):
        for address in LEFT_OUT:
            token = read_token(demo.get("/settings"))
            answer = method(address, data={"csrf_token": token, "backup_folder": "/tmp"})
            assert answer.status_code == 404 and "This page does not exist." in answer.text
            assert 'aria-label="Menu"' in answer.text  # It still is a page of somebody who is logged in.
            assert demo.application.test_client().open(address, method=method.__name__.upper()).status_code == 404
    page = demo.get("/settings")
    assert page.status_code == 200 and "Charging reminders" in page.text and "Home currency" in page.text
    for secret in (*MAIL.values(), "Email", "Backup", "Change password", str(demo_module.PLACE)):
        assert secret not in page.text
    assert mail_server.steps == [] and mail_server.connections == []
    saved = submit(demo, "/settings", to="/settings/reminders", low_wait_days="2", high_wait_months="4")
    assert saved.status_code == 302
    assert 'value="4"' in demo.get("/settings").text


def test_command_for_a_new_password_says_that_this_is_the_demo(demo):
    """Somebody with the demo in the .env file would otherwise think that the password of the real app is new."""
    result = demo.application.test_cli_runner().invoke(args=["new-password"], input=f"{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 1 and "REFURBLOG_DEMO" in result.output
    assert log_in(demo.application.test_client()).status_code == 302


# On or off


@pytest.mark.parametrize(("value", "on"), [
    ("1", True), ("true", True), ("yes", True), ("on", True), ("ON", True), (" 1 ", True),
    (None, False), ("", False), ("0", False), ("false", False), ("no", False), ("off", False), ("False", False),
])
def test_clear_setting(value, on):
    assert demo_wanted({} if value is None else {"REFURBLOG_DEMO": value}) is on


@pytest.mark.parametrize("value", ["2", "demo", "ture"])
def test_unclear_setting(monkeypatch, tmp_path, demo_place, value):
    with pytest.raises(StartProblem):
        demo_wanted({"REFURBLOG_DEMO": value})
    monkeypatch.setenv("REFURBLOG_DEMO", value)
    real = tmp_path / "real"
    page = create_app(real).test_client().get("/")
    assert page.status_code == 503 and "RefurbLog cannot start" in page.text
    assert "REFURBLOG_DEMO has to be 1 for the demo, or empty." in page.text
    assert not real.exists() and not (tmp_path / "not-the-real-data").exists() and not list(demo_place.iterdir())


# The folder


def test_folder_is_private_and_in_its_place(demo, demo_place):
    [folder] = demo_place.iterdir()
    assert folder.name.startswith("refurblog-demo-") and stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert {"refurblog.db", "photos", "secret_key"} <= {file.name for file in folder.iterdir()}


def test_folder_has_a_second_place(monkeypatch, tmp_path):
    monkeypatch.setattr(demo_module, "PLACE", str(tmp_path / "missing"))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    folder = new_demo_folder()
    assert Path(folder.name).parent == tmp_path
    folder.cleanup()
    assert not Path(folder.name).exists()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "missing too"))
    monkeypatch.setenv("REFURBLOG_DEMO", "1")
    page = create_app().test_client().get("/")
    assert page.status_code == 503 and "RefurbLog cannot make a folder for the demo." in page.text


def test_only_the_process_that_made_the_folder_removes_it(demo_place):
    folder = new_demo_folder()
    child = os.fork()
    if not child:
        folder.cleanup()
        os._exit(0)
    os.waitpid(child, 0)
    assert Path(folder.name).is_dir()
    folder.cleanup()
    assert not list(demo_place.iterdir())


# A new day


def test_new_day_while_it_runs(clock, start, demo_place):
    clock("2027-01-31")
    demo = start()
    [first] = demo_place.iterdir()
    assert add_device(demo, model="Added today", got_on="2027-01-30").status_code == 302
    demo.get("/")
    demo.get("/static/app.css")
    assert list(demo_place.iterdir()) == [first] and "Added today" in demo.get("/").text
    token = read_token(demo.get("/settings"))

    clock("2027-02-01")
    demo.get("/static/app.css")  # The styles are the same on every day.
    assert list(demo_place.iterdir()) == [first]
    page = demo.get("/")
    assert page.status_code == 200 and "Profit in February +160 EUR" in words(page)
    assert "Added today" not in page.text
    [second] = demo_place.iterdir()
    assert second != first
    # A form that was open at midnight can still be sent.
    form = {"csrf_token": token, "low_wait_days": "3", "high_wait_months": "4"}
    assert demo.post("/settings/reminders", data=form).status_code == 302
    assert "Photo 1 of 3" in demo.get("/photos/1").text and demo.get("/photos/1/file").mimetype == "image/jpeg"
    # A clock that is set back would leave dates in the future.
    clock("2027-01-31")
    assert "Profit in January +160 EUR" in words(demo.get("/"))
    assert len(list(demo_place.iterdir())) == 1


def test_requests_around_midnight(clock, start, demo_place):
    """One that is still running ends with the old data and photos. All new ones get the same new demo."""
    clock("2027-01-31")
    demo = start()
    app = demo.application
    [first] = demo_place.iterdir()
    inside, go_on, found = threading.Event(), threading.Event(), {}

    def slow():
        before = get_db().scalar(select(func.count()).select_from(Device))
        get_db().rollback()  # The next read makes a new connection.
        inside.set()
        assert go_on.wait(30)
        photo = get_db().scalars(select(Photo)).first()
        newest = get_db().scalar(select(func.max(Device.got_on)))
        file = app.extensions["refurblog_photos"] / photo.file_name
        found.update(count=before, newest=newest, photo=file.is_file())
        return "done"

    # A page that is only there on the first day, and that is still open.
    app.view_functions["money_page.show"] = slow
    cookie = demo.get_cookie(DEMO_COOKIE).value
    answers = []

    def visit(address):
        browser = app.test_client()
        browser.set_cookie(DEMO_COOKIE, cookie)
        answers.append(browser.get(address))

    late = threading.Thread(target=visit, args=["/money"])
    late.start()
    assert inside.wait(30)
    clock("2027-02-01")
    others = [threading.Thread(target=visit, args=["/"]) for _ in range(4)]
    for other in others:
        other.start()
    for other in others:
        other.join(30)
    # Nobody had to wait for the slow one.
    assert [answer.status_code for answer in answers] == [200] * 4
    assert all("Profit in February" in words(answer) for answer in answers)
    assert first.is_dir() and len(list(demo_place.iterdir())) == 2
    go_on.set()
    late.join(30)
    assert answers[-1].text == "done"
    assert found["count"] > 20 and found["photo"] and found["newest"] <= date(2027, 1, 31)
    [second] = demo_place.iterdir()
    assert second != first


def test_new_day_that_cannot_be_made(clock, start, demo_place, monkeypatch, caplog):
    """The disk is full, for example. The demo goes on with what it has, and tries again after a minute."""
    seconds, tries = [1000.0], []
    monkeypatch.setattr(demo_module, "monotonic", lambda: seconds[0])
    clock("2027-01-31")
    demo = start()
    app, cookie = demo.application, demo.get_cookie(DEMO_COOKIE).value
    [first] = demo_place.iterdir()

    def fail(*_args):
        tries.append(1)
        time.sleep(0.3)  # So that the other requests are there before this one is over.
        raise OSError(28, "No space left on device")

    def visit(address):
        browser = app.test_client()
        browser.set_cookie(DEMO_COOKIE, cookie)
        return browser.get(address).status_code

    def logged():
        return [record for record in caplog.records if record.name == "refurblog.demo"]

    with monkeypatch.context() as patch:
        patch.setattr(demo_module, "fill_demo", fail)
        clock("2027-02-01")
        with ThreadPoolExecutor(4) as pool:
            assert set(pool.map(visit, ["/", "/devices/1", "/photos/1/file", "/parts"])) == {200}
        assert len(tries) == len(logged()) == 1
        seconds[0] += 59
        with ThreadPoolExecutor(1) as pool:
            with app.wsgi_app._making:  # Nobody waits in line, also if somebody else is there.
                assert pool.submit(visit, "/photos/1/file").result(10) == 200
        assert [visit(address) for address in ("/", "/devices/1", "/money")] == [200] * 3
        assert len(tries) == len(logged()) == 1
        seconds[0] += 2
        assert [visit("/"), visit("/")] == [200, 200]
        assert len(tries) == len(logged()) == 2
        assert list(demo_place.iterdir()) == [first]
    assert visit("/") == 200 and list(demo_place.iterdir()) == [first]
    seconds[0] += 61
    assert "Profit in February +160 EUR" in words(demo.get("/"))
    [second] = demo_place.iterdir()
    assert second != first and len(logged()) == 2


def test_start_that_goes_wrong_leaves_nothing_behind(monkeypatch, demo_place):
    def fail(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(demo_module, "fill_demo", fail)
    monkeypatch.setenv("REFURBLOG_DEMO", "1")
    page = create_app().test_client().get("/")
    assert page.status_code == 503 and "RefurbLog cannot make a folder for the demo." in page.text
    assert not list(demo_place.iterdir())


# Nothing of the real app


def jpeg():
    file = BytesIO()
    Image.new("RGB", (60, 40), "red").save(file, "JPEG")
    return file.getvalue()


@pytest.fixture
def real(full, client, data_dir, clock_at):
    """The folder of a real RefurbLog with photos, backups and keys, and the browser that is logged in to it."""
    fields = {"csrf_token": read_token(client.get("/devices/1")), "once": "x"}
    answer = client.post("/devices/1/photos", data=fields | {"photos": (BytesIO(jpeg()), "a.jpg")})
    assert answer.status_code == 302
    run_backup(full, datetime.now().astimezone(), asked=True)
    assert list(data_dir.glob("backups/refurblog-*.db")) and list(data_dir.glob("photos/*.jpg"))
    return data_dir


def look(folder):
    """Names, bytes, rights and times of everything in a folder, and of the folder itself."""
    return {
        str(path): (path.read_bytes() if path.is_file() else None, info.st_mode, info.st_mtime_ns, info.st_ctime_ns)
        for path in [folder, *sorted(folder.rglob("*"))]
        for info in [path.lstat()]
    }


USE_DEMO = """
import json, os, sys
from io import BytesIO
from pathlib import Path

real = os.environ["REFURBLOG_DATA"]
touched, connected = [], []


def watch(event, args):
    for arg in args:
        if isinstance(arg, (str, bytes, os.PathLike)):
            path = os.fsdecode(arg)
            if real in path or "\\0" not in path and os.path.abspath(path).startswith(real):
                touched.append([event, path])
    if event.startswith(("socket.connect", "socket.getaddrinfo", "smtplib")):
        connected.append(event)


sys.addaudithook(watch)

from conftest import add_cost, add_device, add_part, read_form, read_token, sell, submit
from refurblog import create_app, demo

demo.PLACE = sys.argv[1]
app = create_app()
browser = app.test_client()
done = [submit(browser, "/login", password="demo-demo")]
done += [add_device(browser, model="From the demo", price="10", currency="EUR")]
new = done[-1].location.split("/")[2].partition("?")[0].partition("#")[0]
done += [add_cost(browser, f"/devices/{new}"), sell(browser, new)]
done += [add_part(browser, where="here", price="5", currency="EUR")]
fields = {"csrf_token": read_token(browser.get("/devices/1")), "once": "x"}
photo = BytesIO(Path(sys.argv[2]).read_bytes())
done += [browser.post("/devices/1/photos", data=fields | {"photos": (photo, "a.jpg")})]
pages = [browser.get(address) for address in ("/", "/parts", "/money", "/settings", "/devices/1")]
pages += [browser.post(address) for address in ("/settings/backup", "/settings/test-email", "/settings/backup-folder")]
files = len(list(Path(app.extensions["refurblog_photos"]).iterdir()))
seen = list(touched)
open(os.path.join(real, "secret_key")).close()  # This is how a mistake would look.
print(json.dumps({
    "done": [answer.status_code for answer in done], "pages": [page.status_code for page in pages],
    "touched": seen, "works": len(touched) > len(seen), "connected": connected, "files": files,
    "names": "From the demo" in pages[0].text,
}))
"""


def in_process(tmp_path, data_dir, **more):
    """The environment for a program of its own."""
    path = os.pathsep.join([os.getcwd(), str(Path(__file__).parent)])
    return dict(os.environ) | {"REFURBLOG_DATA": str(data_dir), "PYTHONPATH": path, "PYTHONUNBUFFERED": "1"} | more


def test_real_data_is_byte_for_byte_the_same(tmp_path, real, demo_place):
    """In a process of its own, where an audit hook sees every file, folder and database that is opened."""
    (tmp_path / "use_demo.py").write_text(USE_DEMO)
    (tmp_path / "photo.jpg").write_bytes(jpeg())
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    before = look(real)
    run = subprocess.run(
        [sys.executable, str(tmp_path / "use_demo.py"), str(demo_place), str(tmp_path / "photo.jpg")],
        cwd=cwd, env=in_process(tmp_path, real, REFURBLOG_DEMO="1", **MAIL), text=True, capture_output=True, timeout=90,
    )
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["done"] == [302] * 6 and result["pages"] == [200] * 5 + [404] * 3
    assert result["names"] and result["files"] == 13
    assert result["touched"] == [] and result["works"]
    assert result["connected"] == []
    assert look(real) == before
    assert not list(demo_place.iterdir()) and not list(cwd.iterdir())
    assert "mail-secret" not in run.stderr and "@example.com" not in run.stderr


def test_real_app_after_the_demo(real, client, full, start, monkeypatch):
    pages = ("/", "/parts", "/money", "/lots/1", "/devices/1")
    before = [words(client.get(address)) for address in pages]
    cookie = client.get_cookie(COOKIE).value
    monkeypatch.setenv("REFURBLOG_DATA", str(real))
    demo = start()
    add_device(demo, model="From the demo")
    sell(demo, 1, price="999")
    monkeypatch.delenv("REFURBLOG_DEMO")
    again = create_app(real)
    browser = again.test_client()
    browser.set_cookie(COOKIE, cookie)
    assert [words(browser.get(address)) for address in pages] == before
    assert log_in(again.test_client(), PASSWORD).status_code == 302


def test_demo_does_not_use_a_folder_it_is_given(monkeypatch, tmp_path):
    monkeypatch.setenv("REFURBLOG_DEMO", "1")
    create_app(tmp_path / "real")
    assert not (tmp_path / "real").exists() and not (tmp_path / "not-the-real-data").exists()


def test_demo_login_does_not_open_the_real_app(app, owner, demo):
    def opens(app, **cookies):
        browser = app.test_client()
        for name, value in cookies.items():
            browser.set_cookie(name, value)
        return browser.get("/").status_code == 200

    real_cookie, demo_cookie = owner.get_cookie(COOKIE).value, demo.get_cookie(DEMO_COOKIE).value
    assert owner.get_cookie(DEMO_COOKIE) is None and demo.get_cookie(COOKIE) is None
    # The same browser has both, and each app reads its own.
    both = {COOKIE: real_cookie, DEMO_COOKIE: demo_cookie}
    assert opens(app, **both) and opens(demo.application, **both)
    for name in (COOKIE, DEMO_COOKIE):
        assert not opens(app, **{name: demo_cookie})
        assert not opens(demo.application, **{name: real_cookie})
    assert log_in(app.test_client()).status_code == 422
    assert log_in(demo.application.test_client(), PASSWORD).status_code == 422


def test_no_email_and_no_backup(mail_server, clock, start, demo_place, monkeypatch, caplog):
    """Everything is there that the jobs of the normal app need, also devices to remind of."""
    monkeypatch.setattr(jobs, "belongs_here", lambda: True)
    monkeypatch.setattr(jobs, "LOOK_EVERY", timedelta(seconds=0.1))
    threads = set(threading.enumerate())
    clock("2027-01-02", "02:59")
    demo = start()
    for day, hour in (("2027-01-02", "03:00"), ("2027-01-02", "09:00"), ("2027-01-02", "23:59"),
                      ("2027-01-03", "03:00"), ("2027-01-03", "09:00")):
        clock(day, hour)
        page = demo.get("/")
        assert "Charge these" in page.text and "backup-warning" not in page.text and "No backup" not in page.text
        assert "no backup" not in demo.get("/settings").text
        time.sleep(0.3)
    assert set(threading.enumerate()) <= threads
    assert mail_server.steps == [] and mail_server.connections == []
    [folder] = demo_place.iterdir()
    assert not list(folder.glob("backups/refurblog-*")) and not list(folder.glob(".*lock"))
    assert "backups are on" not in caplog.text


# In a real server


SERVE = """
import os
from refurblog import create_app, demo

demo.PLACE = os.environ["DEMO_PLACE"]
"""


def wait_until(check, seconds=40):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "This took too long"
        time.sleep(0.05)


@pytest.fixture
def server(tmp_path, demo_place):
    """Starts a server with the demo in a process group of its own. It gives the process and its log."""
    (tmp_path / "serve.py").write_text(SERVE)
    started = []

    def run(*command):
        log = tmp_path / "log"
        with open(log, "w") as output:
            process = subprocess.Popen(
                [sys.executable, "-m", *command], cwd=tmp_path, stdout=output, stderr=output, start_new_session=True,
                env=in_process(tmp_path, tmp_path / "real", REFURBLOG_DEMO="1", DEMO_PLACE=str(demo_place)),
            )
        started.append(process)
        return process, log

    yield run
    for process in started:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(10)


GUNICORN = ["gunicorn", "--workers", "1", "--threads", "4", "--bind", "127.0.0.1:0", "serve:create_app()"]


@pytest.mark.parametrize(("command", "how", "ready"), [
    (GUNICORN, signal.SIGTERM, "Booting worker"),
    ([*GUNICORN, "--preload"], signal.SIGTERM, "Booting worker"),
    (["flask", "--app", "serve:create_app", "run", "--port", "0"], signal.SIGINT, "Running on"),
], ids=["gunicorn", "preload", "flask"])
def test_folder_is_gone_after_a_normal_stop(tmp_path, demo_place, server, command, how, ready):
    process, log = server(*command)
    wait_until(lambda: ready in log.read_text() and list(demo_place.glob("*/photos/*.jpg")))
    process.send_signal(how)
    process.wait(30)
    assert not list(demo_place.iterdir()), log.read_text()
    assert not (tmp_path / "real").exists() and "Traceback" not in log.read_text()


def test_worker_that_restarts_leaves_the_folder_of_the_main_process(demo_place, server):
    """With --preload, the workers are copies of the process that made the folder."""
    process, log = server(*GUNICORN, "--preload")
    workers = lambda: re.findall(r"Booting worker with pid: (\d+)", log.read_text())  # noqa: E731
    wait_until(workers)
    [folder] = demo_place.iterdir()
    time.sleep(1)
    os.kill(int(workers()[0]), signal.SIGTERM)
    wait_until(lambda: len(workers()) == 2)
    assert (folder / "refurblog.db").is_file() and len(list(folder.glob("photos/*.jpg"))) == 12
    process.send_signal(signal.SIGTERM)
    process.wait(30)
    assert not list(demo_place.iterdir()), log.read_text()
