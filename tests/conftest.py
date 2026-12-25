import html
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from threading import Barrier

import pytest
from sqlalchemy import func, select

from refurblog import create_app
from refurblog.database import get_db, get_settings
from refurblog.models import Device
from refurblog.updates import MIGRATIONS

PASSWORD = "a long password"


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


class FormReader(HTMLParser):
    """Reads what a browser would send for the form with this address."""

    def __init__(self, address):
        super().__init__()
        self.address = address
        self.fields = {}
        self.inside = False
        self.select = self.textarea = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs["action"] == self.address
        if not self.inside:
            return
        if tag == "input" and (attrs["type"] != "radio" or "checked" in attrs):
            self.fields[attrs["name"]] = attrs["value"]
        elif tag == "select":
            self.select = attrs["name"]
        elif tag == "option" and ("selected" in attrs or self.select not in self.fields):
            self.fields[self.select] = attrs["value"]
        elif tag == "textarea":
            self.textarea = attrs["name"]
            self.fields[self.textarea] = ""

    def handle_data(self, data):
        if self.textarea:
            self.fields[self.textarea] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "textarea" and self.textarea:
            # A browser leaves out the first line break and sends the others as two characters.
            text = self.fields[self.textarea].removeprefix("\n")
            self.fields[self.textarea] = text.replace("\n", "\r\n")
            self.textarea = None


def read_form(client, address):
    reader = FormReader(address)
    reader.feed(client.get(address).text)
    return reader.fields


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


def count_devices(app):
    with app.app_context():
        return get_db().scalar(select(func.count()).select_from(Device))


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


def migrations_up_to(newest, folder):
    """A folder with the updates up to this one, to make a database the way an older RefurbLog did."""
    migrations = folder / f"migrations-{newest}"
    (migrations / "versions").mkdir(parents=True)
    shutil.copy(MIGRATIONS / "env.py", migrations)
    for file in MIGRATIONS.glob("versions/*.py"):
        if file.name[:4] <= newest:
            shutil.copy(file, migrations / "versions")
    return migrations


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
