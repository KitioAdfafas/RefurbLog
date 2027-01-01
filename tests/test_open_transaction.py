"""The store functions that an import uses many times in one transaction, and the small things around them."""

import sqlite3
import stat
from contextlib import closing
from datetime import date

import pytest
from sqlalchemy import func, select, text
from test_cost_store import cost_values
from test_lot_store import GOT, add_single, everything, lot_values, new_rows
from test_part_store import part_values, price, put, stocked, take
from test_part_store import new_part as add_part_row
from test_sale_store import PRICE, sale

from refurblog import create_app
from refurblog.battery_store import set_battery
from refurblog.check_store import CheckDoesNotFit, put_check, set_mark, set_result
from refurblog.cost_store import add_cost, new_cost
from refurblog.csv_tables import MOST_BYTES, MOST_LINES, TABLES, plain_text, safe_text
from refurblog.database import get_db
from refurblog.device_store import (
    PartDoesNotFit,
    SaleDoesNotFit,
    add_device,
    keep_number,
    new_device,
    put_in_pile,
    today,
)
from refurblog.lot_store import LotDevice, add_lot, new_lot
from refurblog.models import CHECKS, PART_STATES, STATUSES, Check, Cost, Device, LastRate, Lot, NumberDay, Part
from refurblog.part_store import SOLD, add_part, new_part, part_state, put_history, sell_part, take_out, throw_away
from refurblog.sale_store import put_sale, sell_device
from refurblog.sums import device_sums
from refurblog.updates import copy_before, keep_newest

DAY = date(2026, 12, 27)
MOVED = date(2026, 12, 28)
NOT_SOLD = dict.fromkeys(SOLD)
SOLD_FOR = {"sold_cents": 2500, "sold_currency": "MKD", "sold_rate": 61_500_000}


def device_values(**changes):
    return {"type": "laptop", "model": "Dell", "status": "arrived", "got_on": GOT} | changes


def move(device_id, cents=1500, currency="EUR"):
    return {"device_id": device_id, "taken_on": MOVED, **price(cents, currency)}


def now_at(state, device_id=None, **changes):
    """Where a part is now."""
    return {"state": state, "state_on": MOVED, "device_id": device_id, "buyer_told": False} | NOT_SOLD | changes


def all_rows(db):
    """Every row of every table, and the last id that each table gave out."""
    ids = db.execute(text("SELECT name, seq FROM sqlite_sequence ORDER BY name")).all()
    return everything(db) | {"sqlite_sequence": ids}


# Many of them in one transaction

MAKE = {
    "new_device": lambda db, device, part: new_device(db, device_values(), "key-1"),
    "new_lot": lambda db, device, part: new_lot(
        db, lot_values(total_cents=None), [*new_rows(3000), LotDevice(device.id, 2000)], "arrived", GOT, "key-1"
    ),
    "new_cost": lambda db, device, part: new_cost(db, cost_values(), "key-1", device_id=device.id),
    "new_part": lambda db, device, part: new_part(db, part_values("ordered", device, 900), "key-1"),
    "put_history": lambda db, device, part: put_history(db, part, [move(device.id)], now_at("in_stock")),
    "put_sale": lambda db, device, part: put_sale(device, sale()),
    "put_in_pile": lambda db, device, part: put_in_pile(device),
    "put_check": lambda db, device, part: put_check(db, device, "powers_on", "pass", "Slow", DAY),
}


@pytest.mark.parametrize("make", MAKE.values(), ids=MAKE)
def test_nothing_stays_after_a_rollback(db, make):
    device = add_single(db, **PRICE)
    part = add_part_row(db, device=device)
    add_part_row(db, "arrived", device, 900)
    before = all_rows(db)
    new_cost(db, cost_values(note="first in this transaction"), "key-0")
    first = all_rows(db)
    make(db, device, part)
    after = all_rows(db)
    # It neither ended the transaction nor forgot what came before.
    assert after != first and after["costs"][0] == first["costs"][0]
    db.rollback()
    assert all_rows(db) == before


def test_new_rows_are_the_ones_of_the_normal_functions(db):
    """The same values, saved in both ways, differ only in their ids, keys and numbers."""

    def row(thing):
        skipped = ("id", "form_key", "number", "device_id", "lot_id")
        return {column.name: getattr(thing, column.name) for column in thing.__table__.columns
                if column.name not in skipped}

    values = device_values(**PRICE, note="Hinge")
    assert row(new_device(db, values, "a")) == row(db.get(Device, add_device(db, values, "b")))
    lots = [new_lot(db, lot_values(), new_rows(7000, 5000), "arrived", GOT, "c")]
    db.commit()
    lots.append(db.get(Lot, add_lot(db, lot_values(), new_rows(7000, 5000), "arrived", GOT, "d")))
    assert row(lots[0]) == row(lots[1])
    assert [row(device) for device in lots[0].devices] == [row(device) for device in lots[1].devices]
    cost = new_cost(db, cost_values(), "e", lot_id=lots[0].id)
    assert cost.lot_id == lots[0].id
    db.commit()
    assert row(cost) == row(db.get(Cost, add_cost(db, cost_values(), "f", lot_id=lots[1].id)))
    part = new_part(db, part_values("in_stock", cents=900), "g")
    db.commit()
    assert row(part) == row(db.get(Part, add_part(db, part_values("in_stock", cents=900), "h")))


def test_rates_are_only_remembered_by_the_normal_functions(db):
    def rates():
        return dict(db.execute(select(LastRate.currency, LastRate.rate)).all())

    paid = {"currency": "MKD", "rate": 61_500_000}
    device = new_device(db, device_values(price_cents=100, **paid), "a")
    new_lot(db, lot_values(**paid), new_rows(12000), "arrived", GOT, "b")
    new_cost(db, cost_values(**paid), "c")
    part = new_part(db, part_values("in_stock", cents=900) | paid, "d")
    put_history(db, part, [move(device.id, currency="USD")], now_at("sold", **SOLD_FOR))
    put_sale(device, sale(sold_currency="GBP"))
    db.commit()
    assert rates() == {}
    add_device(db, device_values(price_cents=100, **paid), "e")
    assert rates() == {"MKD": 61_500_000}
    add_cost(db, cost_values(currency="USD", rate=1_080_000), "f")
    add_lot(db, lot_values(currency="GBP", rate=850_000), new_rows(12000), "arrived", GOT, "g")
    add_part(db, part_values("in_stock", cents=900, rate=2_000_000), "h")
    assert rates() == {"MKD": 61_500_000, "USD": 1_080_000, "GBP": 850_000, "EUR": 2_000_000}


# Numbers


def test_new_device_keeps_its_number(db):
    assert new_device(db, device_values(), "a", number="20261224-07").number == "20261224-07"
    assert new_device(db, device_values(), "b").number == "20261224-08"
    db.commit()
    assert db.get(Device, add_device(db, device_values(), "c")).number == "20261224-09"


def test_number_can_be_from_another_day_than_the_arrival(db):
    device = new_device(db, device_values(got_on=date(2026, 12, 20)), "a", number="20261224-02")
    assert (device.number, device.got_on) == ("20261224-02", date(2026, 12, 20))
    assert new_device(db, device_values(got_on=date(2026, 12, 20)), "b").number == "20261220-01"


@pytest.mark.parametrize("status", ["arrived", "on_the_way"])
def test_number_needs_the_date_of_the_arrival(db, status):
    with pytest.raises(ValueError):
        new_device(db, device_values(status=status, got_on=None), "a", number="20261224-05")
    assert db.scalar(select(func.count()).select_from(Device)) == 0


def test_keep_number_never_lowers_the_counter(db):
    db.add(NumberDay(day=GOT, last=9))
    keep_number(db, "20261224-03")
    assert db.scalar(select(NumberDay.last)) == 9
    keep_number(db, "20261224-120")
    assert db.scalars(select(NumberDay.last).execution_options(populate_existing=True)).one() == 120
    assert new_device(db, device_values(), "a").number == "20261224-121"


@pytest.mark.parametrize(
    "number", ["", "7", "20261224", "20261224-7", "20261224-007", "20261224-00", "20261301-01", "20261224-٠٧", "20261224-" + "9" * 30]
)
def test_something_else_is_not_a_number(db, number):
    with pytest.raises(ValueError):
        keep_number(db, number)
    assert db.scalar(select(func.count()).select_from(NumberDay)) == 0


# Sales and the For parts pile


def test_sale_keeps_a_device_in_the_pile(db):
    device = add_single(db, **PRICE)
    waiting = add_part_row(db, "arrived", device, 900)
    put_in_pile(device)
    db.expire_all()
    assert (device.status, waiting.state, waiting.device_id) == ("for_parts", "in_stock", None)
    put_sale(device, sale())
    assert (device.status, device.sold_cents, device.sold_on) == ("for_parts", 12000, sale()["sold_on"])


def test_sale_leaves_waiting_parts_with_you(db):
    device = add_single(db, **PRICE)
    waiting = add_part_row(db, "to_order", device)
    put_sale(device, sale())
    db.expire_all()
    assert (device.status, waiting.state, waiting.device_id) == ("sold", "to_order", None)


@pytest.mark.parametrize("values", [
    {}, PRICE | {"status": "on_the_way"}, PRICE | {"got_on": date(2026, 12, 26)},
], ids=["no price", "not here", "came later"])
def test_impossible_sale(db, values):
    with pytest.raises(SaleDoesNotFit):
        put_sale(add_single(db, **values), sale())


def test_only_a_device_that_is_here_goes_into_the_pile(db):
    sold = add_single(db, **PRICE)
    sell_device(db, sold.id, sale())
    for device in (sold, add_single(db, status="bought")):
        with pytest.raises(PartDoesNotFit):
            put_in_pile(device)


# The history of a part

IMPOSSIBLE = {
    "installed without a device": (now_at("installed"), []),
    "in stock with a device": (now_at("in_stock", 1), [move(1)]),
    "in stock without a price and moves": (now_at("in_stock"), []),
    "sold without a price and moves": (now_at("sold", **SOLD_FOR), []),
    "sold without an amount": (now_at("sold"), [move(1)]),
    "sold without a rate": (now_at("sold", **SOLD_FOR | {"sold_rate": None}), [move(1)]),
    "an amount without a sale": (now_at("in_stock", **SOLD_FOR), [move(1)]),
    "thrown away after a move without a device": (now_at("thrown_away"), [move(1)]),
    "thrown away without a price, a move or a device": (now_at("thrown_away"), []),
    "thrown away in one that does not exist": (now_at("thrown_away", 99), []),
    "thrown away in another one that is not here": (now_at("thrown_away", 2), [move(1)]),
    "ordered after a move": (now_at("ordered", 1), [move(1)]),
    "to order after a move": (now_at("to_order"), [move(1)]),
    "arrived without a price": (now_at("arrived", 1), []),
    "installed in one that is not here": (now_at("installed", 2), [move(1)]),
    "was in one that is not here": (now_at("in_stock"), [move(1), move(2)]),
    "installed in one that does not exist": (now_at("installed", 99), [move(1)]),
    "was in one that does not exist": (now_at("in_stock"), [move(99)]),
    "was in one that is sold": (now_at("in_stock"), [move(3)]),
    "installed in one from the pile": (now_at("installed", 4), [move(1)]),
    "to order for one that is sold": (now_at("to_order", 3), []),
    "to order for one from the pile": (now_at("to_order", 4), []),
    "to order for one that does not exist": (now_at("to_order", 99), []),
}


@pytest.mark.parametrize(("now", "moves"), IMPOSSIBLE.values(), ids=IMPOSSIBLE)
def test_impossible_history(db, now, moves):
    device = add_single(db)
    add_single(db, status="on_the_way")
    sell_device(db, add_single(db, **PRICE).id, sale())
    put_in_pile(add_single(db))
    part = new_part(db, part_values(device=device), "a")
    db.commit()
    before = all_rows(db)
    with pytest.raises(PartDoesNotFit):
        put_history(db, part, moves, now)
    assert all_rows(db) == before


@pytest.mark.parametrize(("start", "now"), [
    (part_values("to_order"), now_at("to_order")),
    (part_values("to_order", cents=900), now_at("to_order", 2)),
    (part_values("ordered", cents=900), now_at("ordered", 2)),
    (part_values("in_stock", cents=900), now_at("arrived", 2)),
    (part_values("in_stock", cents=900), now_at("in_stock")),
    (part_values("in_stock", cents=900), now_at("installed", 1)),
    (part_values("in_stock", cents=900), now_at("sold", **SOLD_FOR)),
    (part_values("in_stock", cents=900), now_at("thrown_away")),
    (part_values("in_stock", cents=900), now_at("thrown_away", 2)),
    (part_values(device_id=2), now_at("installed", 2, buyer_told=True)),
    (part_values(device_id=2), now_at("thrown_away", 2)),
], ids=lambda value: f"{value['state']}-{value.get('device_id')}")
def test_history_without_a_move(db, start, now):
    add_single(db)
    add_single(db, status="on_the_way")
    part = new_part(db, start, "a")
    put_history(db, part, [], now)
    db.commit()
    assert {name: getattr(part, name) for name in now} == now and part.moves == []


def test_history_gives_the_same_sums(db):
    """Once step by step, the way a person does it, and once with the whole history in one go."""

    def three():
        return [add_single(db, model=model, **PRICE) for model in ("Old Acer", "Dell", "Latitude")]

    def shape(devices):
        db.expire_all()
        names = {device.id: device.model for device in devices}
        sums = device_sums(devices, "EUR")
        lines = [[(line.label, line.cents) for line in sums[device.id].lines] for device in devices]
        parts = [
            (part.name, part.state, names.get(part.device_id), part.price_cents, part.sold_cents,
             [(names[move.device_id], move.price_cents, move.currency, move.rate) for move in part.moves])
            for part in db.scalars(select(Part).order_by(Part.id))
            if {part.device_id, *(move.device_id for move in part.moves)} & names.keys()
        ]
        return lines, parts

    hand, whole = three(), three()
    acer, dell, latitude = hand
    bought = add_part_row(db, "in_stock", cents=3333, currency="MKD", name="Bought")
    assert put(db, bought, acer)
    assert take_mkd(db, bought, 2222)
    assert put(db, bought, dell)
    assert take_mkd(db, bought, 1111, to=latitude)
    inside = stocked(db, acer, 1500)
    assert sell_part(db, inside.id, price(2500), DAY, part_state(inside))
    broken = add_part_row(db, device=dell, name="Broken")
    assert take(db, broken, 700, to=latitude) and throw_away(db, broken.id, DAY, part_state(broken))

    acer, dell, latitude = (device.id for device in whole)
    part = new_part(db, part_values("in_stock", cents=3333, currency="MKD", name="Bought"), "a")
    put_history(db, part, [move(acer, 2222, "MKD"), move(dell, 1111, "MKD")], now_at("installed", latitude))
    part = new_part(db, part_values(device_id=acer), "b")
    put_history(db, part, [move(acer, 1500)], now_at("sold", sold_cents=2500, sold_currency="EUR",
                                                     sold_rate=61_500_000))
    part = new_part(db, part_values(device_id=dell, name="Broken"), "c")
    put_history(db, part, [move(dell, 700)], now_at("thrown_away", latitude))
    db.commit()

    assert shape(hand) == shape(whole)
    assert [len(lines) for lines in shape(hand)[0]] == [4, 4, 3]


def take_mkd(db, part, cents, to=None):
    return take_out(db, part.id, price(cents, "MKD"), DAY, part_state(part), to and to.id)


# Checks and the battery


def test_checks_and_battery_on_another_day(db):
    device = add_single(db, type="laptop")
    assert set_result(db, device.id, "powers_on", "pass", DAY)
    assert set_result(db, device.id, "screen", "fail")
    assert set_mark(db, device.id, "vents", True, DAY)
    assert set_mark(db, device.id, "vents", True)  # It is done already, so it keeps its date.
    assert set_mark(db, device.id, "wiped", True)
    days = dict(db.execute(select(Check.item, Check.checked_on)).all())
    assert days == {"powers_on": DAY, "screen": today(), "vents": DAY, "wiped": today()}
    assert set_battery(db, device.id, 55, DAY)
    assert (device.battery_percent, device.battery_on) == (55, DAY)
    assert set_battery(db, device.id, 54)
    assert (device.battery_percent, device.battery_on) == (54, today())


def test_check_is_saved_with_everything_it_says(db):
    device = add_single(db, type="laptop")

    def rows():
        return db.execute(select(Check.item, Check.result, Check.note, Check.checked_on).order_by(Check.id)).all()

    put_check(db, device, "powers_on", "fail", "Only with a charger", DAY)
    put_check(db, device, "screen", "not_tested", "Looks dark", None)
    put_check(db, device, "vents", "done", "", DAY)
    assert rows() == [
        ("powers_on", "fail", "Only with a charger", DAY),
        ("screen", "not_tested", "Looks dark", None),
        ("vents", "done", "", DAY),
    ]
    # The same item again in the same transaction changes the row, and one that says nothing needs none.
    put_check(db, device, "powers_on", "pass", "", MOVED)
    put_check(db, device, "screen", "not_tested", "", None)
    assert rows() == [("powers_on", "pass", "", MOVED), ("vents", "done", "", DAY)]
    db.commit()
    assert [check.item for check in device.checks] == ["powers_on", "vents"]


@pytest.mark.parametrize(("item", "result", "day"), [
    ("imei", "pass", DAY), ("nothing", "pass", DAY), ("powers_on", "done", DAY), ("vents", "pass", DAY),
    ("powers_on", "maybe", DAY), ("powers_on", "pass", None), ("vents", "done", None),
])
def test_check_that_does_not_fit(db, item, result, day):
    device = add_single(db, type="laptop")
    with pytest.raises(CheckDoesNotFit):
        put_check(db, device, item, result, "", day)
    assert db.scalar(select(func.count()).select_from(Check)) == 0


# Copies of the database


def content(db_file):
    with closing(sqlite3.connect(db_file)) as database:
        return list(database.iterdump())


def test_copy_before_an_import(data_dir, monkeypatch):
    app = create_app(data_dir)
    with app.app_context():
        add_device(get_db(), device_values(note="Кирилица"), "a")

    class Clock:
        @staticmethod
        def now():
            return date(2027, 1, 1)

    monkeypatch.setattr("refurblog.updates.datetime", Clock)
    backups = data_dir / "backups"
    copies = [copy_before(data_dir / "refurblog.db", backups, "before-import") for _ in range(2)]
    assert [copy.name for copy in copies] == [
        "before-import-20270101-000000.db", "before-import-20270101-000000-2.db"
    ]
    assert sorted(backups.iterdir()) == sorted(copies)
    for copy in copies:
        assert content(copy) == content(data_dir / "refurblog.db")
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert stat.S_IMODE(backups.stat().st_mode) == 0o700


def test_copy_removes_only_its_own_leftovers(data_dir):
    create_app(data_dir)
    backups = data_dir / "backups"
    backups.mkdir()
    for name in ("before-import-20260101-120000.db.partial", "before-update-20260101-120000.db.partial"):
        (backups / name).touch()
    copy = copy_before(data_dir / "refurblog.db", backups, "before-import")
    assert {file.name for file in backups.iterdir()} == {copy.name, "before-update-20260101-120000.db.partial"}


def test_only_the_newest_copies_stay(data_dir):
    backups = data_dir / "backups"
    backups.mkdir()
    old = ["before-import-20251231-235959.db", "before-import-20260101-120000.db"]
    # The tenth copy of one second is newer than the second one.
    new = [f"before-import-20260101-120000{more}.db" for more in ("-2", "-9", "-10")]
    others = [
        "before-update-20250101-120000.db", "refurblog-20250101.db", "notes.db", "before-import-mine.db",
        "before-import-20250101-120000.db.partial", "before-import-20250101-120000 (copy).db",
    ]
    for name in (*new, *old, *others):
        (backups / name).touch()
    keep_newest(backups, "before-import", 3)
    assert {file.name for file in backups.iterdir()} == {*new, *others}
    keep_newest(backups, "before-import", 3)
    assert {file.name for file in backups.iterdir()} == {*new, *others}


# The tables of the CSV files


def test_columns_of_the_files():
    assert list(TABLES) == ["lots", "devices", "costs", "parts", "taken_out", "checks"]
    assert ",".join(column.name for column in TABLES["devices"]) == (
        "Ref,Number,Type,Brand,Model,Serial number or IMEI,Status,Got on,Condition,Grade,CPU,RAM GB,Drive type,"
        "Drive GB,Charger,Battery health,Battery now,Battery date,Reminders,Lot,Price,Currency,Rate,Bought on,"
        "Expected price,Expected currency,Expected rate,Sold for,Sold currency,Sold rate,Sold on,Home currency,"
        "Note,Lot name,Cost,Profit"
    )
    needed = {table: [column.name for column in columns if column.needed] for table, columns in TABLES.items()}
    assert needed == {
        "lots": ["Ref", "Name", "Bought on"],
        "devices": ["Type", "Model", "Status"],
        "costs": ["Kind", "Amount", "Currency", "Date"],
        "parts": ["Name", "Kind", "Health", "State", "State date"],
        "taken_out": ["Part", "Device", "Price", "Currency", "Date"],
        "checks": ["Device", "Item", "Result"],
    }
    ignored = {table: [column.name for column in columns if column.ignored] for table, columns in TABLES.items()}
    assert ignored == {
        "lots": ["Cost", "Profit"],
        "devices": ["Lot name", "Cost", "Profit"],
        "costs": ["For name"],
        "parts": ["Device name", "Worth now"],
        "taken_out": [],
        "checks": [],
    }
    kinds = {column.kind for columns in TABLES.values() for column in columns}
    assert kinds == {"text", "serial", "amount", "rate", "day", "whole", "pick", "yes_no", "ref"}
    assert (MOST_BYTES, MOST_LINES) == (5_000_000, 20_000)


TEXTS = ["=1+1", "+389", "-5", "@x", "'=x", "''=x", "'hello", "a=b", "", "'", "''", "'5", "'00123", "'12E5", "''12E5", "00123", "12E5"]


@pytest.mark.parametrize("serial", [False, True])
@pytest.mark.parametrize("text", TEXTS)
def test_text_comes_back_the_same(text, serial):
    cell = safe_text(text, serial)
    assert plain_text(cell) == text
    assert not cell.startswith(("=", "+", "-", "@"))


@pytest.mark.parametrize(("serial", "cell"), [
    ("00123", "'00123"), ("12E5", "'12E5"), ("356938035643809", "'356938035643809"), ("5-10", "'5-10"),
    ("PF2ABC", "PF2ABC"), ("", ""),
])
def test_serial_that_a_spreadsheet_would_change(serial, cell):
    assert safe_text(serial, serial=True) == cell
    assert plain_text(cell) == serial


def test_normal_text_stays_as_it_is():
    assert [safe_text(text) for text in ("a=b", "00123", "5-10", "'hello", "'")] == [
        "a=b", "00123", "5-10", "'hello", "'"
    ]


# The app that the tests of the import and export use


def test_full_app_has_everything(full):
    with full.app_context():
        db = get_db()
        devices = list(db.scalars(select(Device)))
        assert {device.status for device in devices} == set(STATUSES)
        assert {device.sold_currency for device in devices if device.sold_on} == {"EUR", "MKD", "USD"}
        assert {device.sold_on is None for device in devices if device.status == "for_parts"} == {True, False}
        assert any(device.status == "on_the_way" and device.number for device in devices)
        assert any(device.expected_cents for device in devices) and any(device.battery_on for device in devices)
        assert {lot.total_cents is None for lot in db.scalars(select(Lot))} == {True, False}
        costs = db.scalars(select(Cost))
        assert {(cost.device_id is None, cost.lot_id is None) for cost in costs} == {
            (False, True), (True, False), (True, True)
        }
        parts = list(db.scalars(select(Part)))
        assert {part.state for part in parts} == set(PART_STATES)
        moved = {part.state for part in parts if len(part.moves) == 2}
        assert moved == {"in_stock", "installed", "sold", "thrown_away"}
        checks = list(db.scalars(select(Check)))
        assert {check.result for check in checks} == {"pass", "fail", "not_tested", "done"}
        assert any(check.note for check in checks)
        assert {check.item for check in checks} & CHECKS["phone"].keys() - CHECKS["laptop"].keys()
