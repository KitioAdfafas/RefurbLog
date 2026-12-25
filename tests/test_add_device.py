import re
from datetime import date, timedelta

import pytest
from conftest import add_device, count_devices, read_hidden, read_token
from markupsafe import escape
from sqlalchemy import select

from refurblog.database import get_db
from refurblog.device_form import FOLDED, fields_of, new_fields, read_device
from refurblog.device_store import today
from refurblog.device_text import day_text, device_name, size_text, specs_line
from refurblog.models import Device

EVERY_DETAIL = {
    "type": "laptop",
    "brand": "Dell",
    "model": "Latitude",
    "serial": "ABC123",
    "cpu": "i5-1135G7",
    "ram_gb": "16",
    "drive_type": "ssd",
    "drive_gb": "240",
    "condition": "partly",
    "grade": "B",
    "charger": "no",
    "battery_health": "78",
    "note": "Loose hinge\nNo screws",
}


def only_device(app):
    with app.app_context():
        return get_db().scalars(select(Device)).one()


def device(**changes):
    empty = {"type": "laptop", "brand": "", "model": "Dell", "cpu": ""}
    return Device(**empty | changes)


def read(**changes):
    return read_device(new_fields("EUR") | {"model": "Dell"} | changes, "EUR")


def test_only_type_and_model_are_needed(owner):
    page = owner.get(add_device(owner).location)
    assert "20261224-01" in page.text and "Dell 14&#34;" in page.text
    assert "Arrived" in page.text and "Not noted" in page.text


def test_add_page_starts_with_the_usual_answers(owner):
    page = owner.get("/devices/add")
    assert re.search(r'value="laptop"[^>]* checked', page.text)
    assert re.search(r'value="arrived"[^>]* selected', page.text)
    assert f'value="{today().isoformat()}"' in page.text
    assert "<details>" in page.text  # folded
    assert page.headers["Cache-Control"] == "no-store"


def test_header_leads_to_adding_only_after_login(app, owner):
    assert 'href="/devices/add"' in owner.get("/").text
    assert 'href="/devices/add"' not in app.test_client().get("/login").text


def test_every_detail_is_saved(app, owner):
    typed = EVERY_DETAIL | {"brand": " Dell ", "note": "Loose hinge\r\nNo screws"}
    typed |= {"price": "120", "currency": "EUR"}
    page = owner.get(add_device(owner, **typed).location).text
    saved = only_device(app)
    assert {name: getattr(saved, name) for name in EVERY_DETAIL} == EVERY_DETAIL | {
        "ram_gb": 16,
        "drive_gb": 240,
        "charger": False,
        "battery_health": 78,
    }
    assert (saved.status, saved.got_on) == ("arrived", date(2026, 12, 24))
    shown = ["Laptop", "24 December 2026", "Dell", "Latitude", "ABC123", "i5-1135G7", "16 GB"]
    shown += ["240 GB SSD", "Partly working", "B - Visible wear", "No", "78%"]
    shown += ["Loose hinge\nNo screws"]
    assert [text for text in shown if f"<dd>{text}</dd>" not in page] == []
    assert "Not noted" not in page


def test_battery_at_zero_is_not_the_same_as_not_noted(app, owner):
    page = owner.get(add_device(owner, battery_health="0").location).text
    assert only_device(app).battery_health == 0 and "<dd>0%</dd>" in page


def test_device_on_the_way_has_no_number(owner):
    # The date is hidden then, so a mistake in it cannot matter.
    page = owner.get(add_device(owner, status="on_the_way", got_on="nonsense").location)
    assert "Gets its number when it arrives." in page.text and "20261224" not in page.text


@pytest.mark.parametrize(
    ("field", "typed", "message"),
    [
        ("type", "toaster", "Pick laptop, phone or tablet."),
        ("model", "   ", "Type the model."),
        ("model", "x" * 201, "Use at most 200 characters."),
        ("status", "sold", "Pick a status."),
        ("got_on", "", "Type the date you got it."),
        ("got_on", "24.12.2026", "Type the date you got it."),
        ("got_on", "1999-12-31", "The date must be between 1 January 2000 and tomorrow."),
        ("brand", "x" * 201, "Use at most 200 characters."),
        ("ram_gb", "lots", "Type a whole number of GB, such as 16."),
        ("ram_gb", "0", "Type a whole number of GB, such as 16."),
        ("ram_gb", "9" * 5000, "Type a whole number of GB, such as 16."),
        ("drive_gb", "9" * 30, "Type a whole number of GB, such as 16."),
        ("drive_gb", "1001 TB", "Type a whole number of GB, such as 16."),
        ("battery_health", "101", "Type a number from 0 to 100."),
        ("battery_health", "-1", "Type a number from 0 to 100."),
        ("drive_type", "tape", "Pick one from the list."),
        ("condition", "great", "Pick one from the list."),
        ("grade", "D", "Pick one from the list."),
        ("charger", "maybe", "Pick one from the list."),
        ("note", "x" * 5001, "Use at most 5000 characters."),
    ],
)
def test_mistakes_are_explained_and_nothing_is_lost(app, owner, field, typed, message):
    answer = add_device(owner, **{"serial": "Keep me", field: typed})
    assert answer.status_code == 422 and message in answer.text
    assert 'value="Keep me"' in answer.text
    assert ("<details open>" in answer.text) == (field in FOLDED)
    assert answer.headers["Cache-Control"] == "no-store"
    assert count_devices(app) == 0


def test_mistake_keeps_every_field(owner):
    answer = add_device(owner, **EVERY_DETAIL | {"model": "", "status": "ready"}).text
    for name in ("brand", "serial", "cpu", "ram_gb", "drive_gb", "battery_health"):
        assert re.search(rf'name="{name}" value="{EVERY_DETAIL[name]}"', answer)
    for code in ("ready", "ssd", "partly", "B", "no"):
        assert re.search(rf'value="{code}"[^>]* selected', answer)
    assert "Loose hinge\nNo screws</textarea>" in answer


def test_size_without_a_drive_is_a_mistake(owner):
    answer = add_device(owner, drive_type="none", drive_gb="256")
    assert answer.status_code == 422
    assert "Pick a drive type, or leave the size empty." in answer.text


def test_date_may_be_one_day_ahead(owner):
    assert add_device(owner, got_on=(today() + timedelta(days=1)).isoformat()).status_code == 302
    assert add_device(owner, got_on=(today() + timedelta(days=2)).isoformat()).status_code == 422


@pytest.mark.parametrize(
    ("typed", "gb"), [("16", 16), ("16GB", 16), (" 16 gb ", 16), ("1 TB", 1000), ("2tb", 2000)]
)
def test_sizes_can_have_a_unit(typed, gb):
    values, errors = read(drive_gb=typed, ram_gb=typed)
    assert (values["drive_gb"], values["ram_gb"], errors) == (gb, gb, {})


@pytest.mark.parametrize("typed", ["85", "85%", " 85 % "])
def test_battery_can_have_a_percent_sign(typed):
    values, errors = read(battery_health=typed)
    assert (values["battery_health"], errors) == (85, {})


def test_empty_fields():
    values, errors = read(condition="")
    assert errors == {} and values["condition"] == "untested"
    assert [values[name] for name in ("brand", "serial", "cpu", "note")] == [""] * 4
    for name in ("ram_gb", "drive_type", "drive_gb", "grade", "charger", "battery_health"):
        assert values[name] is None


@pytest.mark.parametrize("typed", [EVERY_DETAIL, {"type": "phone", "model": "iPhone 11"}])
def test_saved_device_gives_the_same_fields_back(app, owner, typed):
    add_device(owner, **typed)
    saved = only_device(app)
    values, errors = read_device(fields_of(saved, "EUR"), "EUR")
    assert errors == {} and values["got_on"] == date(2026, 12, 24)
    assert all(getattr(saved, name) == value for name, value in values.items())


def test_fields_of_a_device_on_the_way_offer_today(app, owner):
    add_device(owner, status="on_the_way")
    assert fields_of(only_device(app), "EUR")["got_on"] == today().isoformat()


@pytest.mark.parametrize(
    ("gb", "text"),
    [
        (8, "8 GB"),
        (512, "512 GB"),
        (1000, "1 TB"),
        (1024, "1 TB"),
        (1500, "1.5 TB"),
        (2048, "2 TB"),
        (4096, "4 TB"),
    ],
)
def test_size_text(gb, text):
    assert size_text(gb) == text


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        (
            {"cpu": "i5-1135G7", "ram_gb": 16, "drive_type": "ssd", "drive_gb": 240},
            "i5-1135G7, 16 GB, 240 GB SSD",
        ),
        ({"cpu": "i5-1135G7", "ram_gb": 16, "drive_type": "none"}, "i5-1135G7, 16 GB, no drive"),
        ({"drive_type": "hdd"}, "HDD"),
        ({"type": "phone", "cpu": "A13", "ram_gb": 4, "drive_gb": 64}, "A13, 4 GB, 64 GB"),
        ({}, "No specs yet"),
    ],
)
def test_specs_line(fields, text):
    assert specs_line(device(**fields)) == text


@pytest.mark.parametrize(
    ("brand", "model", "name"),
    [
        ("Dell", "Latitude", "Dell Latitude"),
        ("Dell", 'dell 14"', 'dell 14"'),
        ("LG", "LGram", "LG LGram"),
        ("", "Latitude", "Latitude"),
    ],
)
def test_name_does_not_repeat_the_brand(brand, model, name):
    assert device_name(device(brand=brand, model=model)) == name


def test_day_text():
    assert day_text(date(2026, 1, 5)) == "5 January 2026"


@pytest.mark.parametrize("drive_type", ["ssd", "none", "tape"])
def test_phone_has_no_drive_type(app, owner, drive_type):
    # The field is hidden for a phone, so whatever was left in it cannot matter.
    add_device(owner, type="phone", drive_type=drive_type, drive_gb="64")
    saved = only_device(app)
    assert (saved.drive_type, saved.drive_gb) == (None, 64)


def test_double_tap_and_back_button(app, owner):
    page = owner.get("/devices/add")
    form = {
        "csrf_token": read_token(page),
        "once": read_hidden(page, "once"),
        "type": "laptop",
        "model": "Dell",
        "status": "arrived",
        "got_on": "2026-12-24",
    }
    first = owner.post("/devices/add", data=form).location
    assert owner.post("/devices/add", data=form).location == first
    assert owner.post("/devices/add", data=form | {"model": "Aspire 3"}).location != first
    assert count_devices(app) == 2


def test_two_identical_laptops_can_be_added(app, owner):
    assert add_device(owner).location != add_device(owner).location
    assert add_device(owner, once="").location != add_device(owner, once="").location
    assert count_devices(app) == 4


def test_identical_laptop_can_be_added_after_a_mistake(app, owner):
    # Reloading the page with the mistake must not lead back to the device saved from it.
    page = owner.get("/devices/add")
    mistake = {
        "csrf_token": read_token(page),
        "once": read_hidden(page, "once"),
        "type": "laptop",
        "model": "",
        "status": "arrived",
        "got_on": "2026-12-24",
    }
    for _ in range(2):
        once = read_hidden(owner.post("/devices/add", data=mistake), "once")
        fixed = mistake | {"model": "ThinkPad", "once": once}
        saved = owner.post("/devices/add", data=fixed).location
        assert owner.post("/devices/add", data=fixed).location == saved  # a double tap
    assert count_devices(app) == 2


def test_note_with_many_lines_is_not_too_long(owner):
    # Browsers count a line break as one character but send two.
    assert add_device(owner, note="x\r\n" * 2500).status_code == 302


@pytest.mark.parametrize("model", ["<script>alert(1)</script>", 'Лаптоп "ќ"', "x" * 200])
def test_text_shows_as_typed(owner, model):
    page = owner.get(add_device(owner, model=model).location)
    assert str(escape(model)) in page.text and "<script>" not in page.text


@pytest.mark.parametrize(
    "address", ["/devices/1", "/devices/0", "/devices/" + "9" * 21, "/devices/abc"]
)
def test_unknown_device(owner, address):
    page = owner.get(address)
    assert page.status_code == 404 and "This page does not exist." in page.text


def test_devices_need_the_password(app, owner):
    add_device(owner)
    stranger = app.test_client()
    assert stranger.get("/devices/1").location.startswith("/login?next=")
    assert stranger.get("/devices/add").location.startswith("/login?next=")
