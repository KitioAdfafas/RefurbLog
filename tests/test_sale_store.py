from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_cost_store import spend
from test_lot_store import GOT, add, add_single, change, everything, saved_rows

from refurblog.device_store import SaleDoesNotFit, change_device
from refurblog.lot_store import LotDevice
from refurblog.models import Device
from refurblog.rates import last_rate
from refurblog.sale_store import sell_device, set_expected, undo_sale

SOLD = date(2026, 12, 25)
PRICE = {"price_cents": 3500, "currency": "EUR", "rate": 61_500_000}


def sale(**changes):
    return {"sold_cents": 12000, "sold_currency": "EUR", "sold_rate": 61_500_000, "sold_on": SOLD} | changes


def expected(cents=12000, currency="EUR", rate=61_500_000):
    return {"expected_cents": cents, "expected_currency": currency, "expected_rate": rate}


def sold_single(db, **values):
    """A single device that is already sold."""
    device = add_single(db, **PRICE | values)
    assert sell_device(db, device.id, sale())
    return device


def sale_of(device):
    return device.status, device.sold_cents, device.sold_currency, device.sold_rate, device.sold_on


# Selling


def test_sell_and_change_the_sale(db):
    device = add_single(db, **PRICE)
    assert sell_device(db, device.id, sale())
    assert sale_of(device) == ("sold", 12000, "EUR", 61_500_000, SOLD)
    assert sell_device(db, device.id, sale(sold_cents=11000, sold_on=GOT))
    assert sale_of(device) == ("sold", 11000, "EUR", 61_500_000, GOT)


def test_free_device_can_be_sold_for_nothing(db):
    device = add_single(db, **PRICE | {"price_cents": 0})
    assert sell_device(db, device.id, sale(sold_cents=0))
    assert device.status == "sold"


def test_device_of_a_lot_can_be_sold(db):
    lot = add(db)
    assert sell_device(db, lot.devices[0].id, sale())
    assert [device.status for device in lot.devices] == ["sold", "arrived", "arrived", "arrived"]


@pytest.mark.parametrize(("device", "sold_on"), [
    ({}, SOLD),
    (PRICE | {"status": "on_the_way"}, SOLD),
    (PRICE, date(2026, 12, 23)),
], ids=["no price", "no number", "sold before it came"])
def test_sale_that_does_not_fit(db, device, sold_on):
    device_id = add_single(db, **device).id
    before = everything(db)
    with pytest.raises(SaleDoesNotFit):
        sell_device(db, device_id, sale(sold_on=sold_on))
    assert everything(db) == before


def test_sale_of_a_device_that_is_gone(db):
    assert sell_device(db, 99, sale()) is False
    assert undo_sale(db, 99, "testing") is False
    assert set_expected(db, 99, expected()) is False


def test_sale_remembers_its_rate(db):
    device = sold_single(db)
    sell_device(db, device.id, sale(sold_rate=62_000_000))
    assert last_rate(db, "EUR") == 62_000_000
    spend(db, rate=61_000_000)
    # A new price does not make the old rate the last one again.
    sell_device(db, device.id, sale(sold_rate=62_000_000, sold_cents=1))
    assert last_rate(db, "EUR") == 61_000_000


# Undoing


def test_undone_sale_leaves_nothing_behind(db):
    device = add_single(db, **PRICE)
    spend(db, 500, device_id=device.id)
    set_expected(db, device.id, expected())
    sell_device(db, device.id, sale())
    assert undo_sale(db, device.id, "testing")
    assert sale_of(device) == ("testing", None, None, None, None)
    assert (device.price_cents, device.expected_cents, len(device.costs)) == (3500, 12000, 1)


def test_undoing_twice_keeps_the_newer_status(db):
    device = sold_single(db)
    undo_sale(db, device.id, "testing")
    change_device(db, device.id, {"status": "ready"})
    assert undo_sale(db, device.id, "testing")
    assert device.status == "ready"


# Changes while there is a sale


def test_edit_from_another_tab_keeps_the_sale(db):
    device = sold_single(db)
    assert change_device(db, device.id, {"status": "listed", "note": "New"})
    assert sale_of(device) == ("sold", 12000, "EUR", 61_500_000, SOLD) and device.note == "New"


def test_device_cannot_lose_what_its_sale_needs(db):
    device_id = sold_single(db).id
    before = everything(db)
    for values in (
        {"price_cents": None, "currency": None, "rate": None},
        {"got_on": date(2026, 12, 26)},
    ):
        with pytest.raises(SaleDoesNotFit):
            change_device(db, device_id, values | {"note": "New"})
        assert everything(db) == before


def test_sold_device_cannot_leave_its_lot(db):
    lot = add(db, 6000, 6000)
    sell_device(db, lot.devices[0].id, sale())
    rows = saved_rows(lot)
    before = everything(db)
    with pytest.raises(SaleDoesNotFit):
        change(db, lot.id, rows[1:], total_cents=6000)
    assert everything(db) == before


def test_sold_device_needs_a_price_in_every_lot(db):
    lot = add(db, 6000, 6000)
    sell_device(db, lot.devices[0].id, sale())
    first, second = saved_rows(lot)
    single_id = sold_single(db).id
    before = everything(db)
    with pytest.raises(SaleDoesNotFit):
        change(db, lot.id, [LotDevice(first.device_id, None), second], total_cents=None)
    assert everything(db) == before
    with pytest.raises(SaleDoesNotFit):
        add(db, devices=[LotDevice(single_id, None)], total_cents=None)
    assert everything(db) == before


def test_sold_device_can_join_a_lot_with_a_price(db):
    device = sold_single(db)
    lot = add(db, devices=[LotDevice(device.id, 4000)], total_cents=4000)
    assert (device.lot_id, device.price_cents, device.status) == (lot.id, 4000, "sold")


# The expected price


def test_expected_price(db):
    device = add_single(db)
    for values in (expected(), expected(738000, "MKD", 1_000_000), expected(None, None, None)):
        assert set_expected(db, device.id, values)
        assert {name: getattr(device, name) for name in values} == values
    assert last_rate(db, "EUR") == 61_500_000


# What the database itself refuses


@pytest.mark.parametrize(("change", "rule"), [
    ("status = 'sold'", "ck_devices_sale"),
    ("sold_cents = 100", "ck_devices_sale"),
    ("sold_on = '2026-12-25'", "ck_devices_sale"),
    ("sold_cents = 1, sold_currency = 'EUR', sold_rate = 1, sold_on = '2026-12-25'", "ck_devices_sale"),
    ("sold_cents = -1, sold_currency = 'EUR', sold_rate = 1, sold_on = '2026-12-25', status = 'sold'", "ck_devices_sold_cents"),
    ("sold_cents = 1, sold_currency = 'XXX', sold_rate = 1, sold_on = '2026-12-25', status = 'sold'", "ck_devices_sold_currency"),
    ("sold_cents = 1, sold_currency = 'EUR', sold_rate = 0, sold_on = '2026-12-25', status = 'sold'", "ck_devices_sold_rate"),
    ("expected_cents = 100", "ck_devices_expected"),
    ("expected_currency = 'EUR', expected_rate = 1", "ck_devices_expected"),
    ("expected_cents = -1, expected_currency = 'EUR', expected_rate = 1", "ck_devices_expected_cents"),
    ("expected_cents = 1, expected_currency = 'XXX', expected_rate = 1", "ck_devices_expected_currency"),
    ("expected_cents = 1, expected_currency = 'EUR', expected_rate = 0", "ck_devices_expected_rate"),
])
def test_database_refuses_half_a_sale(db, change, rule):
    add_single(db, **PRICE)
    with pytest.raises(IntegrityError) as refused:
        db.execute(text(f"UPDATE devices SET {change}"))
    assert str(refused.value.orig).endswith(rule)


def test_database_keeps_the_price_of_a_sold_device(db):
    sold_single(db)
    with pytest.raises(IntegrityError, match="ck_devices_sale"):
        db.execute(text("UPDATE devices SET price_cents = NULL, currency = NULL, rate = NULL"))


def test_database_allows_a_sale_from_the_for_parts_pile(db):
    device = sold_single(db)
    db.execute(text("UPDATE devices SET status = 'for_parts'"))
    db.commit()
    assert db.get(Device, device.id).sold_cents == 12000
