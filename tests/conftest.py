import html
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage
from html.parser import HTMLParser
from threading import Barrier

import pytest
from sqlalchemy import func, select
from werkzeug.datastructures import MultiDict

from refurblog import create_app
from refurblog.database import get_db, get_settings
from refurblog.models import PICK_STATUSES, Device, Lot, Part
from refurblog.updates import MIGRATIONS

PASSWORD = "a long password"
MAIL_PASSWORD = "mail-secret-1234"


def read_token(page):
    """The hidden value that proves a form came from RefurbLog."""
    return read_hidden(page, "csrf_token")


def read_hidden(page, name):
    return html.unescape(re.search(rf'name="{name}" value="([^"]+)"', page.text)[1])


def submit(client, address, to=None, **fields):
    """Open a page and send its form."""
    token = read_token(client.get(address))
    return client.post(to or address, data={"csrf_token": token} | fields)


def first_start(client, password=PASSWORD, currency="EUR"):
    return submit(client, "/start", password=password, again=password, currency=currency)


def add_device(client, **fields):
    """Fill in the Add page and save. Returns the answer."""
    page = client.get("/devices/add")
    form = {
        "csrf_token": read_token(page),
        "once": read_hidden(page, "once"),
        "type": "laptop",
        "model": 'Dell 14"',
        "status": "arrived",
        "got_on": "2026-12-24",
    }
    return client.post("/devices/add", data=form | fields)


def add_lot(client, models=('Dell 14"', 'Aspire 3 17"', "Latitude E5430", "Old Acer"), shares=None, **fields):
    """Fill in the page for a new lot and save. Returns the answer. `shares` has one text per model."""
    page = client.get("/lots/add")
    form = {
        "csrf_token": read_token(page),
        "once": read_hidden(page, "once"),
        "do": "save",
        "name": "December laptops",
        "bought_on": "2026-12-25",
        "status": "arrived",
        "got_on": "2026-12-25",
        "mode": "total",
        "price": "120",
        "currency": "EUR",
        "row_device": [""] * len(models),
        "row_type": ["laptop"] * len(models),
        "row_model": list(models),
        "row_share": list(shares or [""] * len(models)),
    }
    return client.post("/lots/add", data=form | fields)


def add_cost(client, owner="/devices/1", **fields):
    """Fill in the page to add a cost to this device or lot, and save. Returns the answer."""
    address = f"{owner}/costs/add"
    return client.post(address, data=read_form(client, address) | {"price": "5"} | fields)


def add_part(client, **fields):
    """Fill in the page to add a part and save. Returns the answer. `where` and `device` say where it is."""
    form = {"name": "Battery", "kind": "battery"}
    return client.post("/parts/add", data=read_form(client, "/parts/add") | form | fields)


def sell(client, device_id=1, **fields):
    """Fill in the page to sell a device, or to change its sale, and save. Returns the answer."""
    address = f"/devices/{device_id}/sale"
    return client.post(address, data=read_form(client, address) | {"price": "120", "sold_on": "2026-12-25"} | fields)


class FormReader(HTMLParser):
    """Reads what a browser would send for the form with this address."""

    def __init__(self, address):
        super().__init__()
        self.address = address
        self.fields = MultiDict()  # The rows of a lot use the same names again and again.
        self.inside = False
        self.select = self.picked = self.textarea = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs["action"] == self.address
        if not self.inside:
            return
        if tag == "input" and (attrs["type"] not in ("radio", "checkbox") or "checked" in attrs):
            self.fields.add(attrs["name"], attrs["value"])
        elif tag == "select":
            self.select, self.picked = attrs["name"], None
        elif tag == "option" and ("selected" in attrs or self.picked is None):
            self.picked = attrs["value"]
        elif tag == "textarea":
            self.textarea, self.text = attrs["name"], ""

    def handle_data(self, data):
        if self.textarea:
            self.text += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select" and self.select:
            self.fields.add(self.select, self.picked)
            self.select = None
        elif tag == "textarea" and self.textarea:
            # A browser leaves out the first line break and sends the others as two characters.
            text = self.text.replace("\r\n", "\n").removeprefix("\n")
            self.fields.add(self.textarea, text.replace("\n", "\r\n"))
            self.textarea = None


def fields_in(page, address):
    """Everything a browser would send for the form on this page, also names that come more than once."""
    reader = FormReader(address)
    reader.feed(page.text)
    return reader.fields


def read_form(client, address):
    return fields_in(client.get(address), address).to_dict()


def edit(client, device_id, **changes):
    """Open the Edit page and send everything back as it is there, plus the changes."""
    address = f"/devices/{device_id}/edit"
    return client.post(address, data=read_form(client, address) | changes)


def change_status(client, device_id, **fields):
    """Use the status box on the device page."""
    return submit(client, f"/devices/{device_id}", to=f"/devices/{device_id}/status", **fields)


def saved(app, device_id=1):
    """Everything the database has about a device."""
    with app.app_context():
        device = get_db().get(Device, device_id)
        return {column.name: getattr(device, column.name) for column in Device.__table__.columns}


def saved_lot(app, lot_id=1):
    with app.app_context():
        lot = get_db().get(Lot, lot_id)
        return {column.name: getattr(lot, column.name) for column in Lot.__table__.columns}


def shares(app):
    """The saved share of every device in the first lot, in cents."""
    with app.app_context():
        return [device.price_cents for device in get_db().get(Lot, 1).devices]


def words(page):
    """The text of a page, as someone reads it."""
    text = re.sub(r"<[^>]*>", " ", page.text.split("<main>")[1])
    return " ".join(text.split()).replace("&#34;", '"')


def shown(client, label, device_id=1):
    """What the device page says beside this label, without the tags."""
    page = client.get(f"/devices/{device_id}").text
    found = re.search(rf"<dt>{label}</dt>\s*<dd>(.*?)</dd>", page)
    return found and re.sub(r"<[^>]*>", "", found[1])


def count_devices(app):
    with app.app_context():
        return get_db().scalar(select(func.count()).select_from(Device))


def count_lots(app):
    with app.app_context():
        return get_db().scalar(select(func.count()).select_from(Lot))


def all_at_once(app, jobs):
    """Run every job in its own thread, each with the read open that the login check leaves behind."""
    everyone_is_ready = Barrier(len(jobs))

    def work(job):
        with app.app_context():
            get_settings()
            everyone_is_ready.wait()
            return job(get_db())

    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(work, jobs))


class MailServer:
    """Stands in for the mail server. It keeps what it gets, and fails where a test wants it to."""

    def __init__(self):
        self.emails: list[EmailMessage] = []
        self.steps = []  # everything that was asked of it, such as "login"
        self.connections = []  # how each connection was made
        self.fails = {}  # the error for a step, such as {"login": SMTPAuthenticationError(535, b"No")}
        self.works_for = None  # It stops answering after this many emails.
        self.meanwhile = lambda: None  # what happens while an email is on its way

    def connect(self, kind, host, port, timeout, context=None):
        self.connections.append({"kind": kind, "host": host, "port": port, "timeout": timeout, "context": context})
        self.step("connect")
        return MailConnection(self)

    def step(self, name):
        self.steps.append(name)
        if name in self.fails:
            raise self.fails[name]


class MailConnection:
    """What smtplib gives for one connection, as far as RefurbLog uses it."""

    def __init__(self, server):
        self.server = server
        self.sock = self

    def settimeout(self, seconds):
        self.server.connections[-1][f"limit after {self.server.steps[-1]}"] = seconds

    def starttls(self, context):
        self.server.connections[-1]["context"] = context
        self.server.step("starttls")

    def login(self, user, password):
        self.server.connections[-1]["login"] = (user, password)
        self.server.step("login")

    def send_message(self, message):
        self.server.step("send")
        self.server.meanwhile()
        if self.server.works_for is not None and len(self.server.emails) >= self.server.works_for:
            raise TimeoutError("timed out")
        self.server.emails.append(message)

    def quit(self):
        self.server.step("quit")

    def close(self):
        self.server.steps.append("close")


def migrations_up_to(newest, folder):
    """A folder with the updates up to this one, to make a database the way an older RefurbLog did."""
    migrations = folder / f"migrations-{newest}"
    (migrations / "versions").mkdir(parents=True)
    shutil.copy(MIGRATIONS / "env.py", migrations)
    for file in MIGRATIONS.glob("versions/*.py"):
        if file.name[:4] <= newest:
            shutil.copy(file, migrations / "versions")
    return migrations


@pytest.fixture(autouse=True)
def nothing_real(tmp_path):
    """Keep every test away from the real .env, the real data folder and real emails."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("A test tried to send a real email")

    # Not the monkeypatch of the test, because a test can undo that one before it ends.
    with pytest.MonkeyPatch.context() as patch:
        for name in list(os.environ):
            if name.startswith(("REFURBLOG_SMTP_", "REFURBLOG_EMAIL_")) or name == "REFURBLOG_DEMO":
                patch.delenv(name)
        patch.setenv("FLASK_SKIP_DOTENV", "1")
        # Also for a program that a test starts. The folder is only made if a test uses it.
        patch.setenv("REFURBLOG_DATA", str(tmp_path / "not-the-real-data"))
        patch.setattr("refurblog.DEFAULT_DATA_DIR", tmp_path / "not-the-real-data")
        patch.setattr("smtplib.SMTP", refuse)
        patch.setattr("smtplib.SMTP_SSL", refuse)
        yield


@pytest.fixture
def mail_server(monkeypatch):
    """Email is set up, and this server gets what is sent."""
    server = MailServer()
    for name, value in {
        "REFURBLOG_SMTP_HOST": "smtp.example.com",
        "REFURBLOG_SMTP_USER": "me@example.com",
        "REFURBLOG_SMTP_PASSWORD": MAIL_PASSWORD,
        "REFURBLOG_EMAIL_TO": "you@example.com",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("smtplib.SMTP", lambda *args, **options: server.connect("SMTP", *args, **options))
    monkeypatch.setattr("smtplib.SMTP_SSL", lambda *args, **options: server.connect("SMTP_SSL", *args, **options))
    return server


@pytest.fixture(autouse=True)
def no_jobs():
    """No test makes a backup by itself, unless it asks for the scheduler. The app then runs like a second process."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("refurblog.jobs.belongs_here", lambda: False)
        yield


@pytest.fixture
def clock_at(monkeypatch):
    """Sets the server's clock to this time and returns it, such as clock_at("2026-12-30 03:00")."""

    def set_clock(text):
        moment = datetime.fromisoformat(text).astimezone()
        monkeypatch.setattr("refurblog.clock.now", lambda: moment)
        return moment

    return set_clock


@pytest.fixture
def nas(tmp_path, monkeypatch):
    """A folder on a disk of its own, as far as the list of mounts says."""
    folder, mounts = tmp_path / "nas", tmp_path / "mounts"
    folder.mkdir()
    mounts.write_text(f"/dev/disk / btrfs rw 0 0\nnas:/backups {folder} nfs rw 0 0\n")
    monkeypatch.setattr("refurblog.backups.MOUNTS", mounts)
    return folder


@pytest.fixture
def data_dir(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def app(data_dir):
    return create_app(data_dir)


@pytest.fixture
def db(app):
    with app.app_context():
        yield get_db()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def owner(client):
    """The browser that did the first start, so it is logged in."""
    first_start(client)
    return client


@pytest.fixture
def full(client, app):
    """An app with something of everything, filled in through its pages by the browser that is logged in."""
    mkd = {"currency": "MKD", "rate": "61.5", "rate_for": "MKD"}
    usd = {"currency": "USD", "rate": "1.08", "rate_for": "USD"}

    def saved_by(answer):
        assert answer.status_code == 302, words(answer)

    def step(part_id, page, **fields):
        address = f"/parts/{part_id}/{page}"
        saved_by(client.post(address, data=read_form(client, address) | fields))

    def part(name, **fields):
        saved_by(add_part(client, name=name, **fields))
        with app.app_context():
            return get_db().scalar(select(func.max(Part.id)))

    def moved(name):
        """A part that was inside device 2, went straight into device 3 and then into stock."""
        part_id = part(name, kind="ram", where="installed", device="2")
        step(part_id, "take-out", price="922.50", device="3", **mkd)
        step(part_id, "take-out", price="12.34", currency="EUR", device="")
        return part_id

    saved_by(first_start(client))
    # Devices 1 to 4 and 5 to 7.
    saved_by(add_lot(client, note="Кирилица, \"quotes\"\nand a second line"))
    saved_by(add_lot(client, ["iPhone 11", "Galaxy Tab", "No price yet"], ["1845", "922.50", ""], name="Phones",
                     bought_from="Market", mode="each", price="", row_type=["phone", "tablet", "laptop"], **mkd))
    # Devices 8 to 16.
    for status in PICK_STATUSES:
        saved_by(add_device(
            client, model=f"Single {status}", brand="HP", status=status, price="33.33", bought_on="2026-12-20",
            serial="00123", cpu="i5-1135G7", ram_gb="16", drive_type="ssd", drive_gb="240", condition="working",
            grade="B", charger="no", battery_health="78", note="=1+1", **usd,
        ))
    # Devices 17 to 20.
    for model, more in (("Sold in EUR", {}), ("Sold in MKD", mkd), ("Sold for parts", {}), ("For parts", {})):
        saved_by(add_device(client, model=model, price="30", **{"currency": "EUR"} | more))
    saved_by(change_status(client, 10, status="on_the_way"))
    saved_by(submit(client, "/devices/11/expected", price="150", **mkd))

    for owner, more in (("/lots/1", {}), ("/lots/2", usd), ("/devices/1", mkd), ("/devices/17", {}), ("/money", {})):
        saved_by(add_cost(client, owner, price="20.01", note="Paid in cash", **more))

    part("To order for stock", shop_url="shop.com/battery")
    part("To order", device="1", price="35")
    part("Ordered", where="ordered", device="2", price="1000", **mkd)
    part("Arrived", where="here", device="3", price="9.99")
    part("In stock", kind="drive", where="here", price="25", **usd)
    part("Was inside", kind="screen", where="installed", device="4", health="weak")
    bought = part("Bought and put in", kind="drive", where="here", price="25", **usd)
    step(bought, "put-in", device="1")
    moved("Moved, in stock")
    step(moved("Moved, installed"), "put-in", device="4")
    step(moved("Moved, sold"), "sale", price="10", **usd)
    step(moved("Moved, thrown away"), "throw-away")

    for device_id, item, result in ((1, "powers_on", "pass"), (1, "screen", "fail"), (5, "imei", "pass")):
        saved_by(submit(client, f"/devices/{device_id}", to=f"/devices/{device_id}/checks/{item}", result=result))
    for item in ("screen", "usb"):
        saved_by(submit(client, "/devices/1", to=f"/devices/1/checks/{item}/note", note="One is loose"))
    saved_by(submit(client, "/devices/1", to="/devices/1/marks/vents", done="yes"))
    saved_by(submit(client, "/devices/1", to="/devices/1/battery", percent="55"))
    saved_by(submit(client, "/devices/4", to="/devices/4/remind", on="no"))

    for device_id in (19, 20):
        address = f"/devices/{device_id}/for-parts"
        saved_by(client.post(address, data=read_form(client, address)))
    for device_id, more in ((2, {}), (17, {}), (18, {"price": "7380"} | mkd), (19, usd)):
        saved_by(sell(client, device_id, **more))
    return app


@pytest.fixture
def in_skopje(monkeypatch):
    """The server's clock is set to Skopje."""
    monkeypatch.setenv("TZ", "Europe/Skopje")
    time.tzset()
    yield
    # The test may have picked another zone with the same monkeypatch, so everything is undone first.
    monkeypatch.undo()
    time.tzset()
