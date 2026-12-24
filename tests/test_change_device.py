import re
from html.parser import HTMLParser

import pytest
from conftest import add_device, count_devices, read_token, submit

from refurblog.database import get_db
from refurblog.device_store import today
from refurblog.models import Device

EVERY_FIELD = {
    "type": "laptop",
    "brand": "Dell",
    "model": 'Latitude 14"',
    "status": "waiting",
    "got_on": "2026-12-20",
    "serial": "ABC123",
    "cpu": "i5-1135G7",
    "ram_gb": "16",
    "drive_type": "ssd",
    "drive_gb": "240",
    "condition": "partly",
    "grade": "B",
    "charger": "no",
    "battery_health": "0",
    "note": "Loose hinge\n\n<b>No</b> screws",
}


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


def test_edit_opens_with_everything_filled_in(owner):
    add_device(owner, **EVERY_FIELD)
    page = owner.get("/devices/1/edit").text
    assert "<details open>" in page and "The number stays 20261220-01." in page
    fields = read_form(owner, "/devices/1/edit")
    fields.pop("csrf_token")
    assert fields == EVERY_FIELD | {"note": "Loose hinge\r\n\r\n<b>No</b> screws"}


@pytest.mark.parametrize("fields", [EVERY_FIELD, {}, {"status": "on_the_way"}, {"type": "phone"}])
def test_saving_without_changes_changes_nothing(app, owner, fields):
    add_device(owner, **fields)
    before = saved(app)
    assert edit(owner, 1).location == "/devices/1"
    assert saved(app) == before


def test_edit_keeps_the_date_of_a_device_that_went_back(app, owner):
    add_device(owner, got_on="2026-12-20")
    change_status(owner, 1, status="on_the_way")
    before = saved(app)
    edit(owner, 1)
    assert saved(app) == before and before["got_on"].isoformat() == "2026-12-20"


def test_back_button_does_not_bring_old_values_into_edit(owner):
    # Saving them would undo what was changed since, such as the status.
    add_device(owner)
    page = owner.get("/devices/1/edit")
    assert page.headers["Cache-Control"] == "no-store"
    assert re.search(r'<form[^>]* action="/devices/1/edit"[^>]* autocomplete="off"', page.text)


def test_edit_changes_everything_but_the_number(owner):
    add_device(owner)
    assert edit(owner, 1, model="Latitude", got_on="2026-12-20").location == "/devices/1"
    page = owner.get("/devices/1").text
    assert "Latitude" in page and "20 December 2026" in page and "20261224-01" in page


def test_details_can_be_emptied_again(app, owner):
    add_device(owner, **EVERY_FIELD)
    edit(owner, 1, charger="", grade="", ram_gb="", note="")
    after = saved(app)
    assert [after[name] for name in ("charger", "grade", "ram_gb", "note")] == [None, None, None, ""]
    assert owner.get("/devices/1").text.count("<dd>Not noted</dd>") == 4


def test_mistake_while_editing_keeps_what_was_typed(app, owner):
    add_device(owner)
    before = saved(app)
    answer = edit(owner, 1, model="", brand="Keep me")
    assert answer.status_code == 422 and "Type the model." in answer.text
    assert 'value="Keep me"' in answer.text and "The number stays 20261224-01." in answer.text
    assert saved(app) == before


def test_arriving_through_edit_gives_a_number(owner):
    add_device(owner, status="on_the_way")
    assert "Decides the device number" in owner.get("/devices/1/edit").text
    edit(owner, 1, status="arrived", got_on="2026-12-23")
    assert "20261223-01" in owner.get("/devices/1").text


def test_device_page_leads_to_edit_and_edit_to_delete(owner):
    add_device(owner)
    assert 'href="/devices/1/edit"' in owner.get("/devices/1").text
    assert 'href="/devices/1/delete"' in owner.get("/devices/1/edit").text
    assert 'href="/devices/1"' in owner.get("/devices/1/delete").text


def test_status_box(owner):
    add_device(owner, status="on_the_way")
    page = owner.get("/devices/1").text
    assert 'name="got_on"' in page and f'value="{today().isoformat()}"' in page
    answer = change_status(owner, 1, status="arrived", got_on="2026-12-24")
    assert answer.location == "/devices/1"
    page = owner.get("/devices/1").text
    assert "20261224-01" in page and 'name="got_on"' not in page
    change_status(owner, 1, status="ready")
    assert re.search(r'value="ready"[^>]* selected', owner.get("/devices/1").text)


def test_status_box_does_not_need_a_date_before_the_device_is_here(app, owner):
    add_device(owner, status="bought")
    change_status(owner, 1, status="on_the_way", got_on="nonsense")
    after = saved(app)
    assert (after["status"], after["number"], after["got_on"]) == ("on_the_way", None, None)


def test_number_and_date_stay_when_the_status_goes_back(app, owner):
    add_device(owner)
    before = saved(app)
    change_status(owner, 1, status="on_the_way")
    assert saved(app) == before | {"status": "on_the_way"}
    # A page from before the device had its number still sends a date.
    change_status(owner, 1, status="testing", got_on="2026-12-01")
    assert saved(app) == before | {"status": "testing"}


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"status": "sold"}, "Pick a status."),
        ({}, "Pick a status."),
        ({"status": "arrived", "got_on": ""}, "Type the date you got it."),
        (
            {"status": "arrived", "got_on": "1999-12-31"},
            "The date must be between 1 January 2000 and tomorrow.",
        ),
    ],
)
def test_status_box_mistakes(app, owner, fields, message):
    add_device(owner, status="on_the_way")
    before = saved(app)
    answer = change_status(owner, 1, **fields)
    assert answer.status_code == 422 and message in answer.text
    assert saved(app) == before
    # The page still shows the saved status, and the box what was picked.
    assert "</i>On the way</p>" in answer.text
    picked = "arrived" if fields.get("status") == "arrived" else "on_the_way"
    assert re.findall(r'value="(\w+)" selected', answer.text) == [picked]


def test_delete_asks_first(app, owner):
    add_device(owner)
    page = owner.get("/devices/1/delete").text
    assert "Delete Dell 14&#34; (20261224-01)?" in re.sub(r"</?span[^>]*>", "", page)
    assert "This cannot be undone. Its number will not be used again." in page
    assert count_devices(app) == 1
    assert submit(owner, "/devices/1/delete").location == "/"
    assert count_devices(app) == 0


def test_delete_without_a_number(owner):
    add_device(owner, status="on_the_way")
    page = owner.get("/devices/1/delete").text
    assert "Delete Dell 14&#34;?" in page and "This cannot be undone." in page
    assert "number" not in page


def test_device_deleted_in_another_tab(app, owner):
    add_device(owner, model="Gone")
    add_device(owner, model="Still here")
    token = read_token(owner.get("/devices/1/edit"))
    submit(owner, "/devices/1/delete")
    late = {
        "csrf_token": token,
        "type": "laptop",
        "model": "Late",
        "status": "ready",
        "got_on": "2026-12-24",
    }
    assert owner.post("/devices/1/edit", data=late).status_code == 404
    assert owner.post("/devices/1/status", data=late).status_code == 404
    assert owner.post("/devices/1/delete", data={"csrf_token": token}).location == "/"  # a double tap
    assert "Still here" in owner.get("/devices/2").text and count_devices(app) == 1


def test_device_deleted_while_a_change_is_being_saved(owner, monkeypatch):
    add_device(owner)
    monkeypatch.setattr("refurblog.devices.change_device", lambda *_: False)
    assert edit(owner, 1).status_code == 404
    assert change_status(owner, 1, status="ready").status_code == 404


@pytest.mark.parametrize("page", ["edit", "delete"])
@pytest.mark.parametrize("device_id", ["1", "9" * 21])
def test_unknown_device_cannot_be_changed(owner, page, device_id):
    answer = owner.get(f"/devices/{device_id}/{page}")
    assert answer.status_code == 404 and "This page does not exist." in answer.text


def test_changing_needs_the_password_and_a_real_form(app, owner):
    add_device(owner)
    before = saved(app)
    stranger = app.test_client()
    token = read_token(stranger.get("/login"))
    fields = {"type": "laptop", "model": "Stolen", "status": "ready", "got_on": "2026-12-24"}
    for page in ("edit", "status", "delete"):
        address = f"/devices/1/{page}"
        answer = stranger.post(address, data=fields | {"csrf_token": token})
        assert answer.location.startswith("/login")
        assert owner.post(address, data=fields).status_code == 400
    assert stranger.get("/devices/1/edit").location.startswith("/login?next=")
    assert saved(app) == before
