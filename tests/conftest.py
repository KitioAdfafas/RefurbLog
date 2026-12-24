import re

import pytest

from refurblog import create_app

PASSWORD = "a long password"


def read_token(page):
    """The hidden value that proves a form came from RefurbLog."""
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]


def submit(client, address, to=None, **fields):
    """Open a page and send its form."""
    token = read_token(client.get(address))
    return client.post(to or address, data={"csrf_token": token} | fields)


def first_start(client, password=PASSWORD, currency="EUR"):
    return submit(client, "/start", password=password, again=password, currency=currency)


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
