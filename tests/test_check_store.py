from datetime import date

import pytest
from conftest import all_at_once
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from test_lot_store import add_single, everything

from refurblog import check_store
from refurblog.check_store import CheckDoesNotFit, put_check, set_mark, set_note, set_result
from refurblog.device_store import change_device, delete_device
from refurblog.models import CHECKS, MARKS, Check, Device

FIRST = date(2026, 12, 24)
LATER = date(2026, 12, 27)


@pytest.fixture
def clock(monkeypatch):
    """Change `clock.day` to go to another day."""

    class Clock:
        day = FIRST

    monkeypatch.setattr(check_store, "today", lambda: Clock.day)
    return Clock


@pytest.fixture
def laptop(db, clock):
    return add_single(db, type="laptop", model="Dell").id


def rows(db):
    """Every saved item, in the order they were added."""
    return [
        (check.device_id, check.item, check.result, check.note, check.checked_on)
        for check in db.scalars(select(Check).order_by(Check.id))
    ]


def test_items_are_the_ones_of_the_guide():
    assert list(CHECKS["laptop"].values()) == [
        "Powers on", "BIOS lock", "Screen", "Keyboard", "Trackpad", "USB ports", "Video output", "Charging port",
        "Wi-Fi and Bluetooth", "Webcam", "Speakers and microphone", "Battery", "Drive health",
    ]
    assert list(CHECKS["phone"].values()) == [
        "Powers on", "iCloud or Google lock", "IMEI check", "Screen and touch", "Buttons", "Cameras",
        "Speakers and microphone", "Charging port", "Wi-Fi and mobile signal", "Battery health",
    ]
    assert list(MARKS["laptop"].values()) == ["Vents cleaned", "Thermal paste changed", "Drive wiped"]
    assert list(MARKS["phone"].values()) == ["Reset and signed out"]
    assert (CHECKS["tablet"], MARKS["tablet"]) == (CHECKS["phone"], MARKS["phone"])


def test_only_items_with_the_same_name_are_shared():
    laptop, phone = CHECKS["laptop"].items(), CHECKS["phone"].items()
    assert dict(laptop & phone) == {
        "powers_on": "Powers on", "sound": "Speakers and microphone", "charging": "Charging port"
    }
    assert CHECKS["laptop"].keys() & CHECKS["phone"].keys() == dict(laptop & phone).keys()


def test_result_saves_the_date(db, clock, laptop):
    assert set_result(db, laptop, "screen", "pass")
    assert rows(db) == [(laptop, "screen", "pass", "", FIRST)]
    clock.day = LATER
    assert set_result(db, laptop, "screen", "fail")
    assert rows(db) == [(laptop, "screen", "fail", "", LATER)]


def test_not_tested_without_a_note_leaves_no_row(db, laptop):
    assert set_result(db, laptop, "screen", "not_tested")
    assert rows(db) == []
    set_result(db, laptop, "screen", "pass")
    assert set_result(db, laptop, "screen", "not_tested")
    assert rows(db) == []


def test_not_tested_keeps_the_note_and_has_no_date(db, laptop):
    set_result(db, laptop, "webcam", "fail")
    set_note(db, laptop, "webcam", "No driver yet")
    assert set_result(db, laptop, "webcam", "not_tested")
    assert rows(db) == [(laptop, "webcam", "not_tested", "No driver yet", None)]


def test_note_without_a_result(db, laptop):
    assert set_note(db, laptop, "usb", "Left one is loose")
    assert rows(db) == [(laptop, "usb", "not_tested", "Left one is loose", None)]
    assert set_note(db, laptop, "usb", "")
    assert rows(db) == []


def test_note_changes_neither_result_nor_date(db, clock, laptop):
    set_result(db, laptop, "screen", "fail")
    clock.day = LATER
    assert set_note(db, laptop, "screen", "Two bright spots")
    assert rows(db) == [(laptop, "screen", "fail", "Two bright spots", FIRST)]
    assert set_note(db, laptop, "screen", "")
    assert rows(db) == [(laptop, "screen", "fail", "", FIRST)]


def test_checkmark_can_be_undone(db, clock, laptop):
    assert set_mark(db, laptop, "vents", True)
    assert rows(db) == [(laptop, "vents", "done", "", FIRST)]
    assert set_mark(db, laptop, "vents", False)
    assert rows(db) == []
    clock.day = LATER
    assert set_mark(db, laptop, "vents", True)
    assert rows(db) == [(laptop, "vents", "done", "", LATER)]


def test_undo_of_a_checkmark_that_is_not_set(db, laptop):
    assert set_mark(db, laptop, "paste", False)
    assert rows(db) == []


def test_checkmark_set_twice_keeps_its_first_date(db, clock, laptop):
    set_mark(db, laptop, "wiped", True)
    clock.day = LATER
    assert set_mark(db, laptop, "wiped", True)
    assert rows(db) == [(laptop, "wiped", "done", "", FIRST)]


@pytest.mark.parametrize(("kind", "action", "item", "value"), [
    ("phone", set_mark, "vents", True),
    ("tablet", set_mark, "paste", True),
    ("laptop", set_mark, "reset", True),
    ("laptop", set_mark, "reset", False),
    ("laptop", set_result, "imei", "pass"),
    ("phone", set_result, "keyboard", "pass"),
    ("phone", set_note, "keyboard", "Text"),
    ("laptop", set_result, "engine", "pass"),
    # A checkmark is not an item of the checklist, and the other way round.
    ("laptop", set_result, "vents", "pass"),
    ("laptop", set_note, "vents", "Text"),
    ("laptop", set_mark, "screen", True),
])
def test_item_of_another_list_is_refused(db, clock, kind, action, item, value):
    device = add_single(db, type=kind)
    before = everything(db)
    with pytest.raises(CheckDoesNotFit):
        action(db, device.id, item, value)
    assert everything(db) == before


def test_type_change_keeps_every_result(db, laptop):
    set_result(db, laptop, "screen", "fail")
    set_note(db, laptop, "powers_on", "Only with a charger")
    set_mark(db, laptop, "vents", True)
    before = rows(db)
    assert change_device(db, laptop, {"type": "tablet"})
    assert rows(db) == before
    assert set_result(db, laptop, "powers_on", "pass")
    assert change_device(db, laptop, {"type": "laptop"})
    assert rows(db) == [before[0], (laptop, "powers_on", "pass", "Only with a charger", FIRST), before[2]]


def test_devices_have_their_own_results(db, laptop):
    other = add_single(db, type="laptop").id
    set_result(db, laptop, "screen", "pass")
    set_result(db, other, "screen", "fail")
    set_mark(db, other, "vents", True)
    set_mark(db, laptop, "vents", False)
    assert [row[:3] for row in rows(db)] == [
        (laptop, "screen", "pass"), (other, "screen", "fail"), (other, "vents", "done")
    ]


def test_deleted_device_takes_its_results_along(db, laptop):
    other = add_single(db, type="laptop").id
    for device_id in (laptop, other):
        set_result(db, device_id, "screen", "pass")
        set_mark(db, device_id, "vents", True)
    delete_device(db, laptop)
    assert [row[:2] for row in rows(db)] == [(other, "screen"), (other, "vents")]


@pytest.mark.parametrize(("action", "item", "value"), [
    (set_result, "screen", "pass"), (set_note, "screen", "Text"), (set_mark, "vents", True)
])
def test_device_that_is_gone(db, clock, action, item, value):
    assert action(db, 99, item, value) is False
    assert rows(db) == []


def test_eight_taps_at_the_same_moment(app, db, laptop):
    db.rollback()
    taps = [lambda db: set_result(db, laptop, "screen", "fail"), lambda db: set_note(db, laptop, "screen", "Text")]
    assert all_at_once(app, taps * 4) == [True] * 8
    assert rows(db) == [(laptop, "screen", "fail", "Text", FIRST)]


# The rules of the database


def row(owner, **changes):
    return {"device_id": owner, "item": "screen", "result": "pass", "note": "", "checked_on": FIRST} | changes


@pytest.mark.parametrize(("wrong", "rule"), [
    ({"item": "engine"}, "ck_checks_item"),
    ({"result": "maybe"}, "ck_checks_result"),
    ({"result": "done"}, "ck_checks_mark"),
    ({"item": "vents"}, "ck_checks_mark"),
    ({"checked_on": None}, "ck_checks_day"),
    ({"result": "not_tested"}, "ck_checks_day"),
    ({"item": "screen"}, "UNIQUE"),
    ({"device_id": 99}, "FOREIGN KEY"),
    ({"device_id": None}, "NOT NULL"),
])
def test_database_refuses_impossible_checks(db, laptop, wrong, rule):
    db.execute(insert(Check).values(row(laptop)))
    with pytest.raises(IntegrityError, match=rf"{rule}\b"):
        db.execute(insert(Check).values(row(laptop, **{"item": "keyboard"} | wrong)))


def test_item_that_goes_and_comes_back_before_the_commit(db, laptop):
    assert set_result(db, laptop, "screen", "fail")
    device = db.get(Device, laptop)
    put_check(db, device, "screen", "not_tested", "", None)
    put_check(db, device, "screen", "pass", "", LATER)
    db.commit()
    assert rows(db) == [(laptop, "screen", "pass", "", LATER)]
