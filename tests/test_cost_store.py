import secrets
from datetime import date

import pytest
from conftest import all_at_once
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from test_lot_store import add, add_single, change, everything, saved_rows

from refurblog.cost_store import add_cost, change_cost, delete_cost
from refurblog.device_store import delete_device
from refurblog.lot_store import delete_lot
from refurblog.models import Cost, Lot
from refurblog.rates import last_rate

SPENT = date(2026, 12, 25)


def cost_values(**changes):
    return {
        "kind": "shipping", "amount_cents": 2000, "currency": "EUR", "rate": 61_500_000,
        "spent_on": SPENT, "note": "",
    } | changes


def spend(db, amount=2000, key=None, device_id=None, lot_id=None, **values):
    """Save a cost and return its id. Without a device or lot it is a general one."""
    values = cost_values(amount_cents=amount, **values)
    return add_cost(db, values, key or secrets.token_hex(16), device_id=device_id, lot_id=lot_id)


def saved_costs(db):
    """The amount of every cost, with the device and the lot it belongs to."""
    return db.execute(select(Cost.amount_cents, Cost.device_id, Cost.lot_id).order_by(Cost.id)).all()


# Adding and changing


def test_cost_of_a_device_a_lot_and_neither(db):
    lot = add(db)
    device = lot.devices[0]
    spend(db, 500, device_id=device.id, kind="fees", note="Ad")
    spend(db, 2000, lot_id=lot.id)
    spend(db, 700, kind="supplies")
    assert saved_costs(db) == [(500, device.id, None), (2000, None, lot.id), (700, None, None)]
    [fee] = device.costs
    assert (fee.kind, fee.currency, fee.rate, fee.spent_on, fee.note) == ("fees", "EUR", 61_500_000, SPENT, "Ad")
    assert [cost.amount_cents for cost in lot.costs] == [2000]


def test_costs_come_in_the_order_of_their_dates(db):
    device = add_single(db)
    for amount, day in (1, 25), (2, 24), (3, 25):
        spend(db, amount, device_id=device.id, spent_on=date(2026, 12, day))
    assert [cost.amount_cents for cost in device.costs] == [2, 1, 3]


def test_same_cost_form_twice_adds_one_cost(db):
    first = spend(db, key="same")
    assert spend(db, key="same") == first
    assert len(saved_costs(db)) == 1


def test_same_cost_form_at_the_same_moment(app, db):
    jobs = [lambda db: add_cost(db, cost_values(), "same")] * 8
    assert len(set(all_at_once(app, jobs))) == 1
    assert len(saved_costs(db)) == 1


def test_cost_for_something_that_is_gone(db):
    assert spend(db, device_id=99) is None
    assert spend(db, lot_id=99) is None
    assert saved_costs(db) == []


def test_change_and_delete_a_cost(db):
    device = add_single(db)
    cost_id = spend(db, device_id=device.id)
    assert change_cost(db, cost_id, cost_values(kind="fuel", amount_cents=900, note="To the seller"))
    [cost] = device.costs
    assert (cost.id, cost.kind, cost.amount_cents, cost.note) == (cost_id, "fuel", 900, "To the seller")
    delete_cost(db, cost_id)
    delete_cost(db, cost_id)
    assert saved_costs(db) == []
    assert change_cost(db, cost_id, cost_values()) is False


def test_cost_remembers_its_rate(db):
    cost_id = spend(db)
    assert last_rate(db, "EUR") == 61_500_000
    spend(db, rate=61_700_000)
    # A new note does not make the old rate the last one again.
    change_cost(db, cost_id, cost_values(note="New"))
    assert last_rate(db, "EUR") == 61_700_000
    change_cost(db, cost_id, cost_values(rate=61_400_000))
    assert last_rate(db, "EUR") == 61_400_000


# Costs of something that is deleted. None of them may turn into a general cost.


def test_deleted_device_takes_its_costs_along(db):
    device = add_single(db)
    spend(db, 500, device_id=device.id)
    spend(db, 600, device_id=device.id)
    spend(db, 700)
    delete_device(db, device.id)
    assert saved_costs(db) == [(700, None, None)]


def test_deleted_device_of_a_lot_leaves_the_lot_costs(db):
    lot = add(db)
    gone, stays = lot.devices[0].id, lot.devices[1].id
    spend(db, 500, device_id=gone)
    spend(db, 600, device_id=stays)
    spend(db, 2000, lot_id=lot.id)
    delete_device(db, gone)
    assert saved_costs(db) == [(600, stays, None), (2000, None, lot.id)]


def test_last_device_takes_the_lot_costs_along(db):
    lot = add(db, 12000)
    spend(db, 500, device_id=lot.devices[0].id)
    spend(db, 2000, lot_id=lot.id)
    delete_device(db, lot.devices[0].id)
    assert saved_costs(db) == [] and db.scalars(select(Lot)).all() == []


def test_deleted_lot_gives_its_costs_to_the_devices(db):
    lot = add(db, 4000, 4000, 4000)
    ids = [device.id for device in lot.devices]
    spend(db, 500, device_id=ids[0], kind="fees")
    spend(db, 1000, lot_id=lot.id, kind="customs", currency="USD", rate=56_900_000, note="Border")
    spend(db, 700)
    delete_lot(db, lot.id)
    assert saved_costs(db) == [
        (500, ids[0], None), (700, None, None), (333, ids[0], None), (333, ids[1], None), (334, ids[2], None),
    ]
    shares = db.scalars(select(Cost).where(Cost.kind == "customs")).all()
    assert {(cost.currency, cost.rate, cost.spent_on, cost.note) for cost in shares} == {
        ("USD", 56_900_000, SPENT, "Border")
    }


def test_shares_of_nothing_are_not_saved(db):
    lot = add(db, 4000, 4000, 4000)
    last = lot.devices[-1].id
    spend(db, 2, lot_id=lot.id)
    delete_lot(db, lot.id)
    assert saved_costs(db) == [(2, last, None)]


def test_device_taken_out_leaves_lot_costs_behind(db):
    lot = add(db, 6000, 6000)
    taken = lot.devices[1].id
    spend(db, 500, device_id=taken)
    spend(db, 2000, lot_id=lot.id)
    assert change(db, lot.id, saved_rows(lot)[:1], total_cents=6000)
    assert saved_costs(db) == [(500, taken, None), (2000, None, lot.id)]


# What the database itself refuses


@pytest.mark.parametrize(("wrong", "rule"), [
    ({"kind": "rent"}, "ck_costs_kind"),
    ({"amount_cents": 0}, "ck_costs_amount_cents"),
    ({"amount_cents": -1}, "ck_costs_amount_cents"),
    ({"currency": "XXX"}, "ck_costs_currency"),
    ({"rate": 0}, "ck_costs_rate"),
    ({"device_id": 1, "lot_id": 1}, "ck_costs_owner"),
    ({"device_id": 99}, "FOREIGN KEY constraint failed"),
    ({"lot_id": 99}, "FOREIGN KEY constraint failed"),
])
def test_database_refuses_impossible_costs(db, wrong, rule):
    add(db)
    with pytest.raises(IntegrityError) as refused:
        db.execute(insert(Cost).values(cost_values(form_key="key") | wrong))
    assert str(refused.value.orig).endswith(rule)


def test_impossible_cost_is_not_saved(db):
    before = everything(db)
    with pytest.raises(IntegrityError):
        spend(db, 0)
    assert everything(db) == before
