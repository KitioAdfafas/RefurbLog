import secrets
from datetime import date

import pytest
from conftest import all_at_once
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from refurblog.device_store import add_device, change_device, delete_device
from refurblog.lot_store import LotChanged, LotDevice, add_lot, change_lot, delete_lot, lot_state
from refurblog.models import Base, Device, Lot
from refurblog.rates import last_rate

BOUGHT = date(2026, 12, 20)
GOT = date(2026, 12, 24)


def lot_values(**changes):
    return {
        "name": "December laptops", "bought_on": BOUGHT,
        "total_cents": 12000, "currency": "EUR", "rate": 61_500_000,
    } | changes


def new_rows(*shares):
    return [LotDevice(None, share, model=f"Laptop {row}") for row, share in enumerate(shares, 1)]


def add(db, *shares, devices=None, status="arrived", key=None, **values):
    """Save a lot and return it. Without shares it has 4 devices for 30 each."""
    devices = devices or new_rows(*(shares or [3000] * 4))
    return db.get(Lot, add_lot(db, lot_values(**values), devices, status, GOT, key or secrets.token_hex(16)))


def change(db, lot_id, devices, seen=None, status="arrived", key=None, **values):
    """Change a lot. Without `seen` the page was opened just before."""
    key = key or secrets.token_hex(16)
    lot = db.get(Lot, lot_id)
    seen = seen or (lot_state(lot) if lot else "")
    return change_lot(db, lot_id, lot_values(**values), devices, seen, status, GOT, key)


def add_single(db, **values):
    single = {"type": "phone", "model": "Single", "status": "arrived", "got_on": GOT} | values
    return db.get(Device, add_device(db, single, secrets.token_hex(16)))


def saved_rows(lot):
    """The devices of a lot, the way its Edit page sends them back."""
    return [LotDevice(device.id, device.price_cents) for device in lot.devices]


def shares_of(lot):
    return [device.price_cents for device in lot.devices]


def numbers_of(lot):
    return [device.number for device in lot.devices]


def price_of(device):
    return device.price_cents, device.currency, device.rate, device.bought_on


def everything(db):
    """Every row of every table, as the next read on the same page would see it."""
    return {name: db.execute(select(table)).all() for name, table in Base.metadata.tables.items()}


# Adding a lot


def test_lot_gets_numbers_in_order(db):
    lot = add(db, note="From the market")
    assert numbers_of(lot) == ["20261224-01", "20261224-02", "20261224-03", "20261224-04"]
    assert [device.model for device in lot.devices] == ["Laptop 1", "Laptop 2", "Laptop 3", "Laptop 4"]
    assert [device.got_on for device in lot.devices] == [GOT] * 4
    assert [price_of(device) for device in lot.devices] == [(3000, None, None, None)] * 4
    assert (lot.name, lot.bought_from, lot.bought_on, lot.note) == ("December laptops", "", BOUGHT, "From the market")
    assert (lot.total_cents, lot.currency, lot.rate) == (12000, "EUR", 61_500_000)


@pytest.mark.parametrize("status", ["bought", "on_the_way"])
def test_lot_on_the_way_has_no_numbers(db, status):
    lot = add(db, status=status)
    assert [(device.status, device.number, device.got_on) for device in lot.devices] == [(status, None, None)] * 4
    assert [device.model for device in lot.devices] == ["Laptop 1", "Laptop 2", "Laptop 3", "Laptop 4"]
    assert add_single(db).number == "20261224-01"


@pytest.mark.parametrize("shares", [[3000] * 3, [3000] * 5, [6000, 6000, None]])
def test_shares_must_add_up(db, shares):
    before = everything(db)
    with pytest.raises(ValueError, match="add up"):
        add(db, *shares)
    assert everything(db) == before


def test_price_per_device_needs_no_total(db):
    lot = add(db, 3000, None, total_cents=None)
    assert (lot.total_cents, shares_of(lot)) == (None, [3000, None])


def test_free_lot(db):
    lot = add(db, 0, 0, total_cents=0)
    first, second = lot.devices
    delete_device(db, second.id)
    assert (lot.total_cents, shares_of(lot)) == (0, [0])
    delete_lot(db, lot.id)
    assert price_of(first) == (0, "EUR", 61_500_000, BOUGHT)


def test_lot_needs_a_device(db):
    before = everything(db)
    with pytest.raises(ValueError, match="at least one"):
        add_lot(db, lot_values(total_cents=None), [], "arrived", GOT, "key")
    assert everything(db) == before


def test_same_lot_form_twice_adds_one_lot(db):
    lot_id = add(db, key="same").id
    assert add(db, key="same").id == lot_id
    assert db.scalars(select(Lot.id)).all() == [lot_id]
    assert len(db.scalars(select(Device)).all()) == 4
    assert add_single(db).number == "20261224-05"


def test_lot_form_sent_again_after_its_lot_was_deleted(db):
    delete_lot(db, add(db, key="same").id)
    before = everything(db)
    with pytest.raises(LotChanged):
        add(db, key="same")
    assert everything(db) == before


def test_new_lot_takes_in_a_device_you_already_have(db):
    single = add_single(db, price_cents=9900, currency="MKD", rate=1_000_000, bought_on=date(2026, 12, 1))
    lot = add(db, devices=[LotDevice(None, 7000, "tablet", "New"), LotDevice(single.id, 5000)], key="same")
    assert [(device.model, device.type, device.number) for device in lot.devices] == [
        ("Single", "phone", "20261224-01"), ("New", "tablet", "20261224-02"),
    ]
    assert price_of(single) == (5000, None, None, None)
    # The second tap comes when the device is already in the lot.
    assert add(db, devices=[LotDevice(None, 7000), LotDevice(single.id, 5000)], key="same").id == lot.id


def test_new_lot_cannot_take_a_device_from_another_lot(db):
    device_id = add(db).devices[0].id
    before = everything(db)
    with pytest.raises(LotChanged):
        add(db, devices=[LotDevice(None, 7000), LotDevice(device_id, 5000)])
    assert everything(db) == before


def test_lots_saved_at_the_same_moment(app):
    numbers = all_at_once(app, [lambda db: numbers_of(add(db, 4000, 4000, 4000))] * 8)
    # Every lot has its numbers one after the other.
    assert sorted(numbers) == [[f"20261224-{first + n:02}" for n in range(3)] for first in range(1, 25, 3)]


def test_deleted_lot_does_not_give_away_its_id(db):
    old_id = add(db).id
    delete_lot(db, old_id)
    assert add(db).id > old_id


# Changing a lot


def test_change_lot(db):
    lot = add(db)
    rows = [LotDevice(device.id, 2500) for device in lot.devices] + new_rows(5000)
    assert change(db, lot.id, rows, name="Four and one", total_cents=15000, currency="MKD", rate=1_000_000)
    assert (lot.name, lot.total_cents, lot.currency, lot.rate) == ("Four and one", 15000, "MKD", 1_000_000)
    assert shares_of(lot) == [2500, 2500, 2500, 2500, 5000]
    assert numbers_of(lot) == [f"20261224-0{n}" for n in range(1, 6)]


def test_from_a_total_to_a_price_per_device_and_back(db):
    lot = add(db, 6000, 6000)
    first, second = [device.id for device in lot.devices]
    assert change(db, lot.id, [LotDevice(first, 7000), LotDevice(second, None)], total_cents=None)
    assert (lot.total_cents, shares_of(lot)) == (None, [7000, None])
    assert change(db, lot.id, [LotDevice(first, 7000), LotDevice(second, 5000)], total_cents=12000)
    assert (lot.total_cents, shares_of(lot)) == (12000, [7000, 5000])


def test_new_device_of_an_old_lot_can_still_be_on_the_way(db):
    lot = add(db, 12000)
    rows = [LotDevice(lot.devices[0].id, 6000), *new_rows(6000)]
    assert change(db, lot.id, rows, status="on_the_way")
    assert [(device.status, device.number) for device in lot.devices] == [
        ("arrived", "20261224-01"), ("on_the_way", None),
    ]


def test_taken_out_device_becomes_single(db):
    lot = add(db, 6000, 6000)
    first, second = lot.devices
    new_day = date(2026, 12, 19)
    assert change(db, lot.id, [LotDevice(first.id, 12000)], bought_on=new_day)
    assert (second.lot_id, second.number) == (None, "20261224-02")
    assert price_of(second) == (None, None, None, new_day)
    assert (lot.bought_on, shares_of(lot)) == (new_day, [12000])


@pytest.mark.parametrize(("new_day", "kept"), [(GOT, GOT), (date(2026, 12, 25), BOUGHT)])
def test_taken_out_device_was_never_bought_after_it_came(db, new_day, kept):
    lot = add(db, 6000, 6000)
    first, second = lot.devices
    db.execute(text("UPDATE devices SET got_on = :day WHERE id = 1"), {"day": new_day})
    assert change(db, lot.id, [LotDevice(first.id, 12000)], bought_on=new_day)
    assert (second.got_on, second.bought_on) == (GOT, kept)


def test_device_that_another_tab_took_out_does_not_come_back(db):
    lot = add(db, 6000, 6000)
    seen, rows = lot_state(lot), saved_rows(lot)
    assert change(db, lot.id, [LotDevice(rows[0].device_id, 12000)])
    before = everything(db)
    with pytest.raises(LotChanged):
        change(db, lot.id, rows, seen=seen, name="Other")
    assert everything(db) == before


def test_device_you_already_have_joins_the_lot(db):
    lot = add(db, 12000)
    single = add_single(db, price_cents=9900, currency="MKD", rate=1_000_000, bought_on=date(2026, 12, 1))
    rows = [LotDevice(lot.devices[0].id, 7000), LotDevice(single.id, 5000)]
    assert change(db, lot.id, rows)
    assert (single.lot_id, single.number, single.model) == (lot.id, "20261224-02", "Single")
    assert price_of(single) == (5000, None, None, None)


def test_changing_a_lot_twice_adds_its_new_row_once(db):
    lot = add(db, 12000)
    rows = [LotDevice(lot.devices[0].id, 6000), *new_rows(6000)]
    assert change(db, lot.id, rows, key="same")
    before = everything(db)
    assert change(db, lot.id, rows, key="same")
    assert everything(db) == before


def test_new_row_is_added_once_at_the_same_moment(app, db):
    lot = add(db, 12000)
    lot_id, rows = lot.id, [LotDevice(lot.devices[0].id, 6000), *new_rows(6000)]
    db.rollback()
    assert all_at_once(app, [lambda db: change(db, lot_id, rows, key="same")] * 4) == [True] * 4
    db.expire_all()
    assert (shares_of(lot), numbers_of(lot)) == ([6000, 6000], ["20261224-01", "20261224-02"])


def test_taking_out_twice_is_fine(db):
    lot = add(db, 6000, 6000)
    seen, first = lot_state(lot), lot.devices[0].id
    for _ in range(2):
        assert change(db, lot.id, [LotDevice(first, 12000)], seen=seen, key="same")
    assert shares_of(lot) == [12000]


def test_device_added_in_another_tab_is_not_lost(db):
    lot = add(db, 6000, 6000)
    seen, rows = lot_state(lot), saved_rows(lot)
    assert change(db, lot.id, [*rows, *new_rows(0)])
    before = everything(db)
    with pytest.raises(LotChanged):
        change(db, lot.id, rows, seen=seen)
    assert everything(db) == before


def test_device_that_is_gone_or_in_another_lot(db):
    lot, other = add(db, 12000), add(db, 12000)
    first = lot.devices[0].id
    gone = add_single(db).id
    delete_device(db, gone)
    before = everything(db)
    for missing in (gone, other.devices[0].id):
        with pytest.raises(LotChanged):
            change(db, lot.id, [LotDevice(first, 6000), *new_rows(0), LotDevice(missing, 6000)], name="Other")
        assert everything(db) == before


def test_change_of_a_deleted_lot(db):
    lot = add(db, 12000)
    lot_id, rows = lot.id, saved_rows(lot)
    delete_lot(db, lot_id)
    before = everything(db)
    assert change(db, lot_id, [*rows, *new_rows(0)]) is False
    assert everything(db) == before


def test_wrong_changes_change_nothing(db):
    lot = add(db, 6000, 6000)
    rows = saved_rows(lot)
    before = everything(db)
    for problem, devices, wrong in (
        (ValueError, rows[:1], {}),
        (ValueError, [], {"total_cents": None}),
        (ValueError, [*rows, rows[0]], {"total_cents": 18000}),
        (IntegrityError, [*rows, *new_rows(0)], {"status": "lost"}),
        (IntegrityError, rows, {"currency": "XXX"}),
        (AttributeError, rows, {"nam": "Other"}),
    ):
        with pytest.raises(problem):
            change(db, lot.id, devices, **wrong)
        assert everything(db) == before


# Deleting a device of a lot


def delete_nth(db, lot, place):
    delete_device(db, lot.devices[place].id)
    return shares_of(lot)


def test_deleted_device_gives_its_share_to_the_others(db):
    assert delete_nth(db, add(db), 1) == [4000, 4000, 4000]


def test_own_shares_stay_when_a_device_is_deleted(db):
    assert delete_nth(db, add(db, 6000, 3000, 2000, 1000), 3) == [6333, 3333, 2334]


def test_even_shares_stay_even_wherever_the_leftover_cent_is(db):
    lot = add(db, 2503, 2500, 2500, 2500, total_cents=10003)
    assert delete_nth(db, lot, 3) == [3334, 3334, 3335]
    assert delete_nth(db, lot, 0) == [5001, 5002]


def test_deleting_the_last_device_deletes_the_lot(db):
    lot_id = add(db, 12000).id
    other = add(db)
    delete_device(db, db.get(Lot, lot_id).devices[0].id)
    assert db.scalars(select(Lot.id)).all() == [other.id]
    assert shares_of(other) == [3000] * 4


def test_deleting_with_a_price_per_device(db):
    lot = add(db, 3000, 4000, None, total_cents=None)
    assert delete_nth(db, lot, 0) == [4000, None]
    assert delete_nth(db, lot, 1) == [4000]
    assert lot.total_cents is None


def test_deleting_a_single_device_changes_no_lot(db):
    lot, single = add(db), add_single(db)
    delete_device(db, single.id)
    assert (lot.total_cents, shares_of(lot)) == (12000, [3000] * 4)


def test_devices_of_a_lot_deleted_at_the_same_moment(app, db):
    lot = add(db, 7000, 2000, 1000, 1000, 1000)
    ids = [device.id for device in lot.devices[:3]]
    db.rollback()
    all_at_once(app, [lambda db, device_id=device_id: delete_device(db, device_id) for device_id in ids])
    db.expire_all()
    assert len(lot.devices) == 2 and sum(shares_of(lot)) == 12000


# Deleting a lot


def test_deleted_lot_keeps_its_devices(db):
    lot, other = add(db), add(db)
    lot_id, devices = lot.id, list(lot.devices)
    delete_lot(db, lot_id)
    delete_lot(db, lot_id)
    assert db.scalars(select(Lot.id)).all() == [other.id]
    assert [device.lot_id for device in devices] == [None] * 4
    assert [price_of(device) for device in devices] == [(3000, "EUR", 61_500_000, BOUGHT)] * 4
    assert [device.number for device in devices] == [f"20261224-0{n}" for n in range(1, 5)]
    assert shares_of(other) == [3000] * 4


def test_deleted_lot_with_a_device_without_a_price(db):
    lot = add(db, None, total_cents=None)
    [device] = lot.devices
    delete_lot(db, lot.id)
    assert price_of(device) == (None, None, None, BOUGHT)


# The price of a device


def test_price_of_a_single_device(db):
    device = add_single(db, price_cents=3000, currency="EUR", rate=61_500_000, bought_on=BOUGHT)
    assert price_of(device) == (3000, "EUR", 61_500_000, BOUGHT)
    change_device(db, device.id, {"price_cents": None, "currency": None, "rate": None, "bought_on": None})
    assert price_of(device) == (None, None, None, None)


def test_price_of_a_device_in_a_lot_cannot_change_alone(db):
    device = add(db).devices[0]
    values = {"model": "Latitude", "price_cents": 1, "currency": "MKD", "rate": 1_000_000, "bought_on": GOT}
    assert change_device(db, device.id, values)
    assert (device.model, *price_of(device)) == ("Latitude", 3000, None, None, None)


@pytest.mark.parametrize(("change", "rule"), [
    ("devices SET lot_id = 99", "FOREIGN KEY constraint failed"),
    ("devices SET price_cents = 100", "ck_devices_price"),
    ("devices SET currency = 'EUR', rate = 1", "ck_devices_price"),
    ("devices SET price_cents = 100, currency = 'EUR'", "ck_devices_price"),
    ("devices SET price_cents = -1, currency = 'EUR', rate = 1", "ck_devices_price_cents"),
    ("devices SET price_cents = 1, currency = 'XXX', rate = 1", "ck_devices_currency"),
    ("devices SET price_cents = 1, currency = 'EUR', rate = 0", "ck_devices_rate"),
    ("devices SET lot_id = 1, bought_on = '2026-12-24'", "ck_devices_price"),
    ("devices SET lot_id = 1, price_cents = 1, currency = 'EUR', rate = 1", "ck_devices_price"),
    ("lots SET total_cents = -1", "ck_lots_total_cents"),
    ("lots SET currency = 'XXX'", "ck_lots_currency"),
    ("lots SET rate = 0", "ck_lots_rate"),
    ("last_rates SET currency = 'XXX'", "ck_last_rates_currency"),
    ("last_rates SET rate = 0", "ck_last_rates_rate"),
])
def test_database_refuses_impossible_prices(db, change, rule):
    delete_device(db, add(db, 6000, 6000).devices[1].id)
    db.execute(text("UPDATE devices SET lot_id = NULL, price_cents = NULL"))
    with pytest.raises(IntegrityError) as refused:
        db.execute(text(f"UPDATE {change}"))
    assert str(refused.value.orig).endswith(rule)


def test_database_keeps_a_lot_that_still_has_devices(db):
    add(db)
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        db.execute(text("DELETE FROM lots"))


# The last rate


def test_last_rate(db):
    assert last_rate(db, "EUR") is None
    lot = add(db, 12000)
    assert last_rate(db, "EUR") == 61_500_000
    add(db, rate=61_700_000)
    assert last_rate(db, "EUR") == 61_700_000
    assert last_rate(db, "USD") is None
    # A new name does not make the old rate of that lot the last one again.
    assert change(db, lot.id, saved_rows(lot), name="Other")
    assert last_rate(db, "EUR") == 61_700_000
    assert change(db, lot.id, saved_rows(lot), rate=61_400_000)
    assert last_rate(db, "EUR") == 61_400_000


def test_lot_without_any_price_does_not_set_the_last_rate(db):
    add(db, None, total_cents=None)
    assert last_rate(db, "EUR") is None
    add(db, None, 100, total_cents=None)
    assert last_rate(db, "EUR") == 61_500_000
