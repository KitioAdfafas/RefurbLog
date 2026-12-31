import os
import re
from datetime import date

import pytest
from conftest import (
    add_device,
    change_status,
    count_devices,
    edit,
    fields_in,
    read_form,
    read_token,
    saved,
    sell,
    submit,
    words,
)
from test_device_parts import undo_sale
from test_for_parts import to_pile
from test_parts import plain

from refurblog.battery_store import BatteryDoesNotFit, set_battery, set_remind
from refurblog.database import get_db
from refurblog.models import Device, Settings
from refurblog.reminders import can_remind, due_devices, due_on

CHANGED = "This device was changed in the meantime. Check it again."
NOT_A_PERCENTAGE = "Type a number from 0 to 100."
BOX = '<section class="battery-box"'


@pytest.fixture
def on_day(monkeypatch):
    """Sets the date of the server's clock everywhere, such as on_day("2027-03-24")."""

    def set_day(text):
        day = date.fromisoformat(text)

        class Calendar(date):
            @classmethod
            def today(cls):
                return day

        # Every module asks today() in device_store.
        monkeypatch.setattr("refurblog.device_store.date", Calendar)
        return day

    return set_day


@pytest.fixture
def laptop(owner, on_day):
    """A Dell 14" that is here since 24 December 2026, which is today."""
    on_day("2026-12-24")
    add_device(owner, price="30", currency="EUR")
    return owner


def put_away(client, percent, device_id=1):
    """Type the percentage on the device page and save. Returns the answer."""
    return submit(client, f"/devices/{device_id}", to=f"/devices/{device_id}/battery", percent=percent)


def charge(client, percent, device_id=1, address="/"):
    """Tap Charged on the dashboard, type the percentage and save. Returns the answer."""
    battery = f"/devices/{device_id}/battery"
    form = fields_in(client.get(address), battery).to_dict()
    assert form, "This device is not on the dashboard"
    return client.post(battery, data=form | {"percent": percent})


def remind(client, on, device_id=1):
    """Tap the button on the device page that turns reminders on or off."""
    address = f"/devices/{device_id}/remind"
    form = fields_in(client.get(f"/devices/{device_id}"), address).to_dict()
    assert form["on"] == ("yes" if on else "")
    return client.post(address, data=form)


def mark_as_emailed(app):
    """As if the reminder of the first device was in the email of 25 December 2026."""
    with app.app_context():
        get_db().get(Device, 1).emailed_on = date(2026, 12, 25)
        get_db().commit()


def due(client, address="/"):
    """The reminders on the dashboard, each as someone reads it, without its form."""
    page = client.get(address)
    assert page.status_code == 200
    items = re.findall(r'<li class="due">(.*?)</li>', page.text, re.S)
    return [plain(re.sub(r"<details.*?</details>", "", item, flags=re.S)) for item in items]


def box(client, device_id=1):
    """The text of the Battery box on the device page, or None if there is none."""
    page = client.get(f"/devices/{device_id}").text
    found = re.search(rf"{BOX}.*?</section>", page, re.S)
    return found and plain(found[0])


def make_device(percent=50, put_away="2026-12-24", **values):
    day = put_away and date.fromisoformat(put_away)
    return Device(**{"number": "20261224-01", "status": "ready", "remind": True,
                     "battery_percent": percent, "battery_on": day} | values)


WAITS = Settings(low_wait_days=1, high_wait_months=3)


@pytest.mark.parametrize(("percent", "put_away", "due"), [
    (0, "2026-12-24", "2026-12-25"),
    (39, "2026-12-24", "2026-12-25"),
    (39, "2026-12-31", "2027-01-01"),
    (40, "2026-12-24", "2027-03-24"),
    (100, "2026-12-24", "2027-03-24"),
    (40, "2026-10-31", "2027-01-31"),
    (40, "2026-11-30", "2027-02-28"),  # the last day of a short month
    (40, "2027-11-30", "2028-02-29"),
])
def test_due_date(percent, put_away, due):
    assert due_on(make_device(percent, put_away), WAITS) == date.fromisoformat(due)


@pytest.mark.parametrize(("months", "due"), [(1, "2027-01-31"), (2, "2027-02-28"), (12, "2027-12-31")])
def test_due_date_after_other_months(months, due):
    waits = Settings(low_wait_days=1, high_wait_months=months)
    assert due_on(make_device(40, "2026-12-31"), waits) == date.fromisoformat(due)


@pytest.mark.parametrize("values", [
    {"percent": None, "put_away": None}, {"remind": False}, {"status": "sold"}, {"status": "on_the_way"},
])
def test_no_due_date(values):
    assert due_on(make_device(**values), WAITS) is None


@pytest.mark.parametrize(("status", "can"), [
    ("bought", False), ("on_the_way", False), ("arrived", True), ("testing", True), ("waiting", True),
    ("ready", True), ("listed", True), ("reserved", True), ("kept", False), ("sold", False), ("for_parts", False),
])
def test_which_devices_can_have_reminders(status, can):
    assert can_remind(make_device(status=status)) is can


def test_device_without_a_number_has_no_reminders():
    assert not can_remind(make_device(number=None))


def test_the_longest_waiting_one_is_first():
    late, today, tomorrow = (make_device(39, day) for day in ("2026-12-20", "2026-12-23", "2026-12-24"))
    # Put away long before the others, but it became due after the first one.
    full = make_device(80, "2026-09-22")
    found = due_devices([tomorrow, today, full, late], WAITS, date(2026, 12, 24))
    assert found == [late, full, today]


@pytest.mark.parametrize(("percent", "before", "day", "text"), [
    ("39", "2026-12-24", "2026-12-25", 'Dell 14" 39% on 24 December Due today'),
    ("40", "2027-03-23", "2027-03-24", 'Dell 14" 40% on 24 December 2026 Due today'),
])
def test_day_before_and_the_day_itself(laptop, on_day, percent, before, day, text):
    put_away(laptop, percent)
    on_day(before)
    assert due(laptop) == []
    assert "Charge these" not in words(laptop.get("/"))
    on_day(day)
    assert due(laptop) == [text]
    assert "Charge these" in words(laptop.get("/"))


def test_reminder_stays_until_it_is_charged(laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-31")
    assert due(laptop) == ['Dell 14" 39% on 24 December Due 25 December']
    on_day("2027-01-04")
    # In another year, the date says which one it was.
    assert due(laptop) == ['Dell 14" 39% on 24 December 2026 Due 25 December 2026']


def test_reminder_leads_to_the_device(laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-25")
    [item] = re.findall(r'<li class="due">(.*?)</li>', laptop.get("/").text, re.S)
    assert 'href="/devices/1"' in item


def test_percentage_is_saved_with_the_date(app, laptop):
    answer = put_away(laptop, "61 %")
    assert (answer.status_code, answer.location) == (302, "/devices/1#battery")
    assert (saved(app)["battery_percent"], saved(app)["battery_on"]) == (61, date(2026, 12, 24))


def test_changed_waiting_times_count_at_once(owner, on_day):
    on_day("2026-12-24")
    add_device(owner)
    add_device(owner, model="Old Acer")
    put_away(owner, "39", 1)
    put_away(owner, "40", 2)
    submit(owner, "/settings", to="/settings/reminders", low_wait_days="2", high_wait_months="6")
    on_day("2026-12-25")
    assert due(owner) == []
    on_day("2026-12-26")
    assert due(owner) == ['Dell 14" 39% on 24 December Due today']
    on_day("2027-06-23")
    assert len(due(owner)) == 1
    on_day("2027-06-24")
    assert due(owner)[1] == "Old Acer 40% on 24 December 2026 Due today"


def test_charged_restarts_the_timer(app, laptop, on_day):
    put_away(laptop, "39")
    mark_as_emailed(app)
    on_day("2026-12-26")
    put_away(laptop, "80")
    now = saved(app)
    assert (now["battery_percent"], now["battery_on"], now["emailed_on"]) == (80, date(2026, 12, 26), None)
    assert due(laptop) == []
    on_day("2027-03-26")
    assert due(laptop) == ['Dell 14" 80% on 26 December 2026 Due today']


def test_charged_with_less_than_40(laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-26")
    charge(laptop, "30")
    assert due(laptop) == []
    on_day("2026-12-27")
    assert due(laptop) == ['Dell 14" 30% on 26 December Due today']


def test_charged_from_the_dashboard(app, laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-25")
    answer = charge(laptop, "80")
    assert (answer.status_code, answer.location) == (302, "/")
    assert saved(app)["battery_percent"] == 80
    assert due(laptop) == []


@pytest.mark.parametrize("typed", ["", "101", "-1", "half", "50.5"])
def test_wrong_percentage(app, laptop, typed):
    answer = put_away(laptop, typed)
    assert answer.status_code == 422
    assert NOT_A_PERCENTAGE in words(answer)
    assert fields_in(answer, "/devices/1/battery")["percent"] == typed
    assert saved(app)["battery_percent"] is saved(app)["battery_on"] is None


@pytest.mark.parametrize("typed", ["", "101", "-1", "half"])
def test_wrong_percentage_on_the_dashboard(app, laptop, on_day, typed):
    put_away(laptop, "39")
    before = saved(app)
    on_day("2026-12-25")
    answer = charge(laptop, typed)
    assert answer.status_code == 422
    text = words(answer)
    assert "Charge these" in text and text.count(NOT_A_PERCENTAGE) == 1
    # The menu marks the same page as on the dashboard.
    marked = re.findall(r'<a [^>]*aria-current[^>]*>', laptop.get("/").text)
    assert marked and re.findall(r'<a [^>]*aria-current[^>]*>', answer.text) == marked
    # It is open, so the message is in sight, and it can be sent again from here.
    assert len(re.findall(r'<details class="charge" open>', answer.text)) == 1
    form = fields_in(answer, "/devices/1/battery").to_dict()
    assert form["percent"] == typed
    assert saved(app) == before
    assert laptop.post("/devices/1/battery", data=form | {"percent": "80"}).location == "/"


def test_wrong_percentage_below_show_more(owner, on_day):
    many_due(owner, on_day, 5)
    answer = charge(owner, "101", 5)
    assert answer.status_code == 422
    assert '<details class="more" open>' in answer.text
    assert NOT_A_PERCENTAGE in words(answer)


def test_wrong_percentage_for_one_that_was_just_charged(laptop, on_day):
    """The dashboard does not show it any more, so the message is on its own page."""
    put_away(laptop, "39")
    on_day("2026-12-25")
    form = fields_in(laptop.get("/"), "/devices/1/battery").to_dict()
    put_away(laptop, "80")
    answer = laptop.post("/devices/1/battery", data=form | {"percent": "101"})
    assert answer.status_code == 422
    assert BOX in answer.text and NOT_A_PERCENTAGE in words(answer)


def test_reminders_off_and_on(app, laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-26")
    answer = remind(laptop, False)
    assert (answer.status_code, answer.location) == (302, "/devices/1#battery")
    assert due(laptop) == []
    assert "Reminders are off for this device." in box(laptop)
    assert saved(app)["battery_percent"] == 39
    remind(laptop, True)
    assert "Reminders are off" not in box(laptop)
    assert due(laptop) == ['Dell 14" 39% on 24 December Due 25 December']


def test_battery_box(laptop, on_day):
    assert "Put it away?" in box(laptop) and "Turn reminders" not in box(laptop)
    put_away(laptop, "61")
    text = box(laptop)
    assert "61% on 24 December 2026" in text and "Charge it on 24 March 2027" in text
    assert "Put it away?" not in text
    on_day("2027-03-24")
    assert "Charge it today" in box(laptop)
    on_day("2027-03-25")
    assert "Charge it now. It was due on 24 March 2027" in box(laptop)


def sell_it(client):
    sell(client)


def keep_it(client):
    change_status(client, 1, status="kept")


def move_it_to_for_parts(client):
    to_pile(client, 1)


@pytest.mark.parametrize("stop", [sell_it, keep_it, move_it_to_for_parts])
def test_reminders_stop(laptop, on_day, stop):
    put_away(laptop, "39")
    on_day("2026-12-25")
    assert len(due(laptop)) == 1 and box(laptop)
    stop(laptop)
    assert due(laptop) == []
    assert box(laptop) is None


def test_undone_sale_brings_the_reminder_back(laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-26")
    sell(laptop)
    undo_sale(laptop, 1)
    assert due(laptop) == ['Dell 14" 39% on 24 December Due 25 December']


def test_kept_device_that_is_for_sale_again(laptop, on_day):
    put_away(laptop, "39")
    on_day("2026-12-26")
    keep_it(laptop)
    change_status(laptop, 1, status="ready")
    assert due(laptop) == ['Dell 14" 39% on 24 December Due 25 December']


@pytest.mark.parametrize("status", ["bought", "on_the_way"])
def test_device_on_its_way_has_no_battery_box(owner, status):
    add_device(owner, status=status, got_on="")
    assert box(owner) is None


@pytest.mark.parametrize("percent", ["80", "101"])
@pytest.mark.parametrize("address", ["/", "/devices/1"])
def test_sold_in_another_tab(app, laptop, on_day, address, percent):
    put_away(laptop, "39")
    on_day("2026-12-25")
    form = fields_in(laptop.get(address), "/devices/1/battery").to_dict()
    sell(laptop)
    before = saved(app)
    answer = laptop.post("/devices/1/battery", data=form | {"percent": percent})
    assert answer.status_code == 409
    assert CHANGED in words(answer) and "Sold" in words(answer)
    assert saved(app) == before


def test_reminders_turned_off_for_one_that_was_sold(app, laptop):
    token = read_token(laptop.get("/devices/1"))
    sell(laptop)
    answer = laptop.post("/devices/1/remind", data={"csrf_token": token, "on": ""})
    assert answer.status_code == 409 and CHANGED in words(answer)
    assert saved(app)["remind"] is True


def test_deleted_in_another_tab(app, laptop):
    put_away(laptop, "39")
    page = laptop.get("/devices/1")
    battery, reminders = (fields_in(page, f"/devices/1/{name}").to_dict() for name in ("battery", "remind"))
    laptop.post("/devices/1/delete", data=read_form(laptop, "/devices/1/delete"))
    assert count_devices(app) == 0
    for percent in ("80", "101"):
        assert laptop.post("/devices/1/battery", data=battery | {"percent": percent}).status_code == 404
    assert laptop.post("/devices/1/remind", data=reminders).status_code == 404


def test_reminders_do_not_need_email(laptop, on_day):
    assert not [name for name in os.environ if name.startswith(("REFURBLOG_SMTP_", "REFURBLOG_EMAIL_"))]
    put_away(laptop, "39")
    on_day("2026-12-25")
    assert due(laptop) == ['Dell 14" 39% on 24 December Due today']


def test_the_store_checks_the_device_itself(db):
    """The device can be sold after the page looked at it, but before it is saved."""
    db.add(make_device(None, None, form_key="a", type="laptop", model="Dell", number="1", status="kept"))
    db.commit()
    for save in (lambda: set_battery(db, 1, 80), lambda: set_remind(db, 1, False)):
        with pytest.raises(BatteryDoesNotFit):
            save()
    device = db.get(Device, 1)
    assert device.battery_percent is None and device.remind
    assert not set_battery(db, 99, 80) and not set_remind(db, 99, False)


def test_editing_a_device_keeps_its_battery(app, laptop):
    put_away(laptop, "39")
    remind(laptop, False)
    mark_as_emailed(app)
    before = saved(app)
    edit(laptop, 1, model="Dell 15")
    after = saved(app)
    assert after["model"] == "Dell 15"
    for name in ("battery_percent", "battery_on", "remind", "emailed_on"):
        assert after[name] == before[name]


def many_due(client, on_day, count):
    """This many devices that are due on 1 January 2027, the first one longest."""
    for place in range(1, count + 1):
        on_day("2026-12-24")
        add_device(client, model=f"Laptop {place}")
        on_day(f"2026-12-{23 + place}")
        put_away(client, "39", place)
    on_day("2027-01-01")


def test_seven_due_reminders(owner, on_day):
    many_due(owner, on_day, 7)
    names = [text.split(" 39%")[0] for text in due(owner)]
    assert names == [f"Laptop {place}" for place in range(1, 8)]
    page = owner.get("/").text
    in_sight, more = page.split('<details class="more">')
    assert in_sight.count('<li class="due">') == 3
    assert more.count('<li class="due">') == 4
    assert "Show 4 more" in plain(more)


def test_three_due_reminders_need_no_button(owner, on_day):
    many_due(owner, on_day, 3)
    assert len(due(owner)) == 3
    assert 'class="more"' not in owner.get("/").text


@pytest.mark.parametrize("address", ["/?q=nothing-like-this", "/?q=dell&sort=price&group=status", "/?device=1"])
def test_search_keeps_the_reminders(laptop, on_day, address):
    put_away(laptop, "39")
    on_day("2026-12-25")
    assert len(due(laptop, address)) == 1
    # The answer to a search only replaces these two, so the list of reminders must not be in them.
    page = laptop.get(address).text
    assert page.index('id="numbers"') < page.index("Charge these") < page.index('id="view"') < page.index('id="list"')
    assert "Charge these" not in re.search(r'<div id="numbers">.*?</section></div>', page, re.S)[0]


def test_name_is_only_text(owner, on_day):
    on_day("2026-12-24")
    add_device(owner, model="<b>Bold</b>")
    put_away(owner, "39")
    on_day("2026-12-25")
    assert "<b>Bold" not in owner.get("/").text


def test_battery_needs_the_password(app, laptop):
    before = saved(app)
    stranger = app.test_client()
    for address in ("battery", "remind"):
        token = read_token(stranger.get("/login"))
        answer = stranger.post(f"/devices/1/{address}", data={"csrf_token": token, "percent": "80", "on": ""})
        assert answer.status_code == 302 and "/login" in answer.location
    assert saved(app) == before


def test_battery_needs_a_token(app, laptop):
    for address in ("battery", "remind"):
        assert laptop.post(f"/devices/1/{address}", data={"percent": "80", "on": ""}).status_code == 400
    assert saved(app)["battery_percent"] is None and saved(app)["remind"]
