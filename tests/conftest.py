import html
import re

import pytest
from sqlalchemy import func, select

from refurblog import create_app
from refurblog.database import get_db
from refurblog.models import Device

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


def count_devices(app):
    with app.app_context():
        return get_db().scalar(select(func.count()).select_from(Device))


@pytest.fixture
def data_dir(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def app(data_dir):
    return create_app(data_dir)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def owner(client):
    """The browser that did the first start, so it is logged in."""
    first_start(client)
    return client
