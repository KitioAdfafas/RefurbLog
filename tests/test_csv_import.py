"""Checks and saves an import. Every test uses real files, so what csv_file.py reads is what gets imported."""

import csv
import random
import time
import traceback
from collections import Counter
from contextlib import suppress
from datetime import date, timedelta
from io import BytesIO, StringIO

import pytest
from conftest import all_at_once
from sqlalchemy import select
from test_open_transaction import all_rows
from test_part_store import price
from test_sale_store import sale

import refurblog.csv_import
from refurblog import create_app
from refurblog.battery_store import set_battery, set_remind
from refurblog.check_store import set_mark, set_note, set_result
from refurblog.cost_store import add_cost
from refurblog.csv_export import tables_of, write_export
from refurblog.csv_file import Mistake, read_upload, settle
from refurblog.csv_import import PreviewChanged, preview_import, save_import
from refurblog.csv_tables import TABLES
from refurblog.database import get_db
from refurblog.device_store import (
    PartDoesNotFit,
    PartsElsewhere,
    SaleDoesNotFit,
    add_device,
    change_device,
    delete_device,
    every_device,
    every_part,
    move_to_for_parts,
    next_number,
)
from refurblog.lot_store import LotDevice, add_lot, delete_lot
from refurblog.models import (
    CHECKS,
    COST_KINDS,
    EXPECTED_COLUMNS,
    MARKS,
    NOT_HERE_YET,
    PART_KINDS,
    PICK_STATUSES,
    TYPES,
    Check,
    Cost,
    Device,
    LastRate,
    Lot,
    Part,
    Settings,
)
from refurblog.part_store import (
    add_part,
    cancel_order,
    order_part,
    part_arrived,
    part_state,
    put_in,
    sell_part,
    take_out,
    throw_away,
    undo_part_sale,
)
from refurblog.sale_store import sell_device, set_expected, undo_sale
from refurblog.settings_store import currency_locked
from refurblog.sums import device_sums, four_numbers, lot_sums, months, pile_of

GOT = "2026-12-24"
DEVICE = {"Type": "Laptop", "Model": "Aspire 3", "Status": "Arrived", "Got on": GOT}
LOT = {"Ref": "L1", "Name": "Two laptops", "Bought on": GOT, "Total price": "120.00", "Currency": "EUR"}
COST = {"Kind": "Customs", "Amount": "5.00", "Currency": "EUR", "Date": GOT}
PART = {"Name": "SSD", "Kind": "Drive", "Health": "Good", "State": "In stock", "State date": GOT,
        "Price": "25.00", "Currency": "EUR"}
OUT = {"Part": "P1", "Device": "D1", "Price": "10.00", "Currency": "EUR", "Date": GOT}
CHECK = {"Device": "D1", "Item": "Screen", "Result": "Pass", "Date": GOT}
SOLD = {"Status": "Sold", "Price": "30.00", "Currency": "EUR", "Sold for": "100.00", "Sold currency": "EUR",
        "Sold on": "2026-12-29"}
MKD = {"Currency": "MKD", "Rate": "61.5", "Home currency": "EUR"}

NO_RATE = "EUR is your home currency, so it needs no rate."
NO_HOME = 'Fill in "Home currency", so that it is clear what this rate means.'
ONLY_WHOLE = "A lot can only be added whole."
NEEDS_SALE = "It has the status Sold, so it needs a price and a date of the sale."


def settled(*files, answers=None):
    """These files the way the preview gets them, with no question left."""
    upload, questions, _ = settle(read_upload([BytesIO(file) for file in files]), answers or {})
    assert questions == []
    return upload


def upload_of(**tables):
    """An upload with these lines. A cell that is not given is empty."""
    files = []
    for table, lines in tables.items():
        text = StringIO(newline="")
        names = [column.name for column in TABLES[table] if not column.ignored]
        assert all(line.keys() <= set(names) for line in lines)
        writer = csv.DictWriter(text, names, restval="", delimiter=";")
        writer.writeheader()
        writer.writerows(lines)
        files.append(text.getvalue().encode())
    return settled(*files)


def export_of(db, home="EUR", comma=False):
    """The upload of an export of this app."""
    target = BytesIO()
    write_export(tables_of(db, home), target, comma)
    db.rollback()
    return settled(target.getvalue())


def save(db, upload, key="key-1"):
    """Look at the preview and confirm it."""
    plan = preview_import(db, upload)
    assert plan.mistakes == []
    return save_import(db, upload, key, plan.state)


def wrong(db, **tables):
    """What is wrong in these files, as table, line, column and text. Nothing of them can be saved."""
    upload, before = upload_of(**tables), all_rows(db)
    plan = preview_import(db, upload)
    if plan.mistakes:
        with pytest.raises(PreviewChanged):
            save_import(db, upload, "key-wrong", plan.state)
    assert all_rows(db) == before
    return [(mistake.table, mistake.line, mistake.column, mistake.text) for mistake in plan.mistakes]


def devices_of(db):
    db.expire_all()
    return list(db.scalars(select(Device).order_by(Device.id)))


def skipped_lines(plan):
    return [(skipped.table, skipped.line) for skipped in plan.skipped]


def other_app(folder, home="EUR"):
    """A new and empty RefurbLog."""
    folder.mkdir()
    app = create_app(folder)
    with app.app_context():
        first_settings(get_db(), home)
    return app


def first_settings(db, home="EUR"):
    db.add(Settings(password_hash="not a hash", login_key="not a key", home_currency=home))
    db.commit()


@pytest.fixture
def db(db):
    first_settings(db)
    return db


# Everything comes back


def picture(db, home="EUR", day=date(2026, 12, 30)):
    """Everything that the app shows, without the ids. Those are different after a device was deleted."""
    db.expire_all()
    tables = tables_of(db, home)
    places = {}
    for table in ("lots", "devices", "parts"):
        places |= {line["Ref"]: f"{table} {place}" for place, line in enumerate(tables[table])}
    for lines in tables.values():
        for line in lines:
            refs = line.keys() & {"Ref", "Lot", "For", "Device", "Part"}
            line |= {name: places.get(line[name], "") for name in refs}
    # The moves of one part stay in their order. Between two parts, the order means nothing.
    tables["taken_out"].sort(key=lambda line: line["Part"])
    parts = every_part(db)
    devices = every_device(db, parts)
    general = list(db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None))))
    sums = device_sums(devices, home)
    return {
        "tables": tables,
        "devices": [
            ([(line.label, line.cents) for line in one.lines],
             one.profit, one.expected_profit, one.planned, one.not_in_yet)
            for one in (sums[device.id] for device in devices)
        ],
        "lots": [lot_sums(lot, home) for lot in db.scalars(select(Lot).order_by(Lot.id))],
        "months": [
            (month.first, month.left, [
                [(getattr(row, "name", ""), cents) for row, cents in rows]
                for rows in (month.sold, month.general, month.parts, month.lost)
            ])
            for month in months(devices, general, home, parts)
        ],
        "numbers": four_numbers(devices, home, day, parts),
        "pile": [(row.device.name, row.cost, row.left, row.sold_for, len(row.taken)) for row in pile_of(devices, home)],
    }


@pytest.mark.parametrize("comma", [False, True])
def test_export_and_import_into_an_empty_app(full, tmp_path, comma):
    with full.app_context():
        upload, before = export_of(get_db(), comma=comma), picture(get_db())
        following = next_number(get_db(), date(2026, 12, 24)), next_number(get_db(), date(2026, 12, 25))
    with other_app(tmp_path / "other").app_context():
        plan = save(get_db(), upload)
        assert picture(get_db()) == before
        assert following == (
            next_number(get_db(), date(2026, 12, 24)), next_number(get_db(), date(2026, 12, 25))
        )
    assert plan.added == {table: len(lines) for table, lines in before["tables"].items()}
    assert plan.skipped == plan.warnings == [] or all("Same" in warning.text for warning in plan.warnings)
    # Together they are what the two columns of devices.csv add up to.
    for name, total in (("Cost", plan.cost), ("Profit", plan.profit)):
        assert round(sum(float(line[name] or 0) for line in before["tables"]["devices"]) * 100) == total


RATES = {"EUR": 1_000_000, "MKD": 61_500_000, "USD": 1_080_000}


class History:
    """Uses the app at random, one step after the other, with the functions that its pages use."""

    def __init__(self, db, seed):
        self.db, self.random = db, random.Random(seed)
        self.day, self.keys = date(2026, 10, 1), 0

    def run(self, steps):
        actions = [getattr(self, name) for name in dir(self) if name.startswith("do_")]
        done = Counter()
        while sum(done.values()) < steps:
            action = self.random.choice(actions)
            self.day += timedelta(days=self.random.choice((0, 0, 1)))
            # Not every step is possible from everywhere.
            with suppress(PartDoesNotFit, SaleDoesNotFit, PartsElsewhere, IndexError):
                if action() is not False:
                    done[action.__name__] += 1
            self.db.rollback()

    def key(self):
        self.keys += 1
        return f"random-{self.keys}"

    def pick(self, table, *where):
        return self.random.choice(list(self.db.scalars(select(table).where(*where).order_by(table.id))))

    def money(self, names=("price_cents", "currency", "rate")):
        currency = self.random.choice(list(RATES))
        return dict(zip(names, (self.random.randint(0, 20_000), currency, RATES[currency])))

    def pick_open(self):
        """A device that can take parts."""
        return self.pick(Device, Device.sold_on.is_(None), Device.number.is_not(None), Device.status != "for_parts")

    def maybe(self, value, empty):
        return self.random.choice((value, value, empty))

    def do_device(self):
        status = self.random.choice([*PICK_STATUSES, "arrived", "ready"])
        none = dict.fromkeys(("price_cents", "currency", "rate"))
        add_device(self.db, {
            "type": self.random.choice(list(TYPES)), "model": self.random.choice(("Dell", "Acer")), "status": status,
            "got_on": self.day, "bought_on": self.maybe(self.day - timedelta(days=2), None),
            "serial": self.random.choice(("", "", "PF2ABC", "00123", "356938035643809")),
            "charger": self.random.choice((None, True, False)), **self.maybe(self.money(), none),
        }, self.key())

    def do_lot(self):
        count, kind = self.random.randint(1, 4), self.random.choice(("total", "each", "none"))
        shares = [self.random.randint(0, 9999) if kind != "none" else None for _ in range(count)]
        paid = self.money() if kind != "none" else {"currency": "EUR", "rate": 1_000_000}
        values = {"name": "Lot", "bought_on": self.day, "total_cents": sum(shares) if kind == "total" else None}
        rows = [LotDevice(None, share, model=f"Laptop {row}") for row, share in enumerate(shares)]
        status = self.random.choice(("arrived", "on_the_way"))
        values |= {"currency": paid["currency"], "rate": paid["rate"]}
        add_lot(self.db, values, rows, status, self.day, self.key())

    def do_cost(self):
        owner = self.random.choice(("device_id", "lot_id", None))
        owners = {owner: self.pick(Device if owner == "device_id" else Lot).id} if owner else {}
        amount = self.money(("amount_cents", "currency", "rate"))
        kind = self.random.choice(list(COST_KINDS))
        add_cost(self.db, amount | {"amount_cents": amount["amount_cents"] + 1, "kind": kind, "spent_on": self.day},
                 self.key(), **owners)

    def do_expect(self):
        set_expected(self.db, self.pick(Device).id, self.money(EXPECTED_COLUMNS))

    def do_sell(self):
        is_ready = Device.number.is_not(None), Device.price_cents.is_not(None)
        device = self.pick(Device, Device.sold_on.is_(None), *is_ready)
        amount = self.money(("sold_cents", "sold_currency", "sold_rate"))
        sell_device(self.db, device.id, amount | {"sold_on": self.day})

    do_sell_another = do_sell

    def do_undo(self):
        undo_sale(self.db, self.pick(Device, Device.sold_on.is_not(None)).id, "testing")

    def do_pile(self):
        if self.random.random() > 0.3:
            return False
        move_to_for_parts(self.db, self.pick(Device).id)

    def do_status(self):
        status = self.random.choice(list(PICK_STATUSES))
        device = self.pick(Device, Device.sold_on.is_(None))
        # As in the form, which only asks for the date once it is here.
        arrival = {} if status in NOT_HERE_YET else {"got_on": device.got_on or self.day}
        change_device(self.db, device.id, {"status": status} | arrival)

    def do_type(self):
        change_device(self.db, self.pick(Device).id, {"type": self.random.choice(list(TYPES))})

    def do_delete(self):
        if self.random.random() > 0.3:
            return False
        delete_device(self.db, self.pick(Device).id)

    def do_delete_lot(self):
        if self.random.random() > 0.3:
            return False
        delete_lot(self.db, self.pick(Lot).id)

    def do_part(self):
        state = self.random.choice(("to_order", "ordered", "in_stock", "arrived", "installed"))
        paid = self.money() if state not in ("to_order", "installed") else {}
        device = self.pick(Device, Device.sold_on.is_(None)).id
        add_part(self.db, {
            "name": "Part", "kind": self.random.choice(list(PART_KINDS)), "state": state, "state_on": self.day,
            "health": self.random.choice(("good", "weak")), **paid,
            "device_id": None if state == "in_stock" else device if state != "to_order" else self.maybe(device, None),
        }, self.key())

    do_another_part = do_part

    def do_order(self):
        part = self.pick(Part, Part.state == "to_order")
        order_part(self.db, part.id, self.money(), self.day, part_state(part))

    def do_arrive(self):
        part = self.pick(Part, Part.state == "ordered")
        part_arrived(self.db, part.id, self.day, part_state(part))

    def do_cancel(self):
        part = self.pick(Part, Part.state.in_(("ordered", "arrived")))
        lost = {name: getattr(part, name) for name in ("price_cents", "currency", "rate")}
        cancel_order(self.db, part.id, self.random.choice((None, lost)), self.day, part_state(part))

    def do_put_in(self):
        part, device = self.pick(Part, Part.state.in_(("arrived", "in_stock"))), self.pick_open()
        put_in(self.db, part.id, device.id, self.day, part_state(part))

    def do_take_out(self):
        part = self.pick(Part, Part.state == "installed", Part.device.has(Device.sold_on.is_(None)))
        to_device = self.random.choice((None, self.pick_open().id))
        take_out(self.db, part.id, self.money(), self.day, part_state(part), to_device)

    do_take_out_again = do_take_out_more = do_take_out
    do_put_in_again = do_put_in

    def do_throw_away(self):
        if self.random.random() > 0.3:
            return False
        part = self.pick(Part, Part.state.in_(("arrived", "in_stock", "installed")))
        throw_away(self.db, part.id, self.day, part_state(part))

    def do_sell_part(self):
        part = self.pick(Part, Part.state == "in_stock")
        sell_part(self.db, part.id, self.money(), self.day, part_state(part))

    def do_undo_part(self):
        part = self.pick(Part, Part.state == "sold")
        undo_part_sale(self.db, part.id, self.day, part_state(part))

    def do_check(self):
        device = self.pick(Device)
        item = self.random.choice(list(CHECKS[device.type]))
        set_result(self.db, device.id, item, self.random.choice(("pass", "fail", "not_tested")), self.day)
        set_note(self.db, device.id, item, self.random.choice(("", "Loose, \"a bit\"\nand old")))

    def do_mark(self):
        device = self.pick(Device)
        set_mark(self.db, device.id, self.random.choice(list(MARKS[device.type])), True, self.day)

    def do_battery(self):
        device = self.pick(Device, Device.status.in_(("arrived", "testing", "ready")))
        set_battery(self.db, device.id, self.random.randint(0, 100), self.day)
        set_remind(self.db, device.id, self.random.choice((True, False)))


@pytest.mark.parametrize("seed", range(20))
def test_random_history_comes_back(db, tmp_path, seed):
    History(db, seed).run(60)
    upload, before = export_of(db, comma=seed % 2 == 1), picture(db)
    again = preview_import(db, upload)
    assert again.mistakes == [] and not any(again.added.values())
    with other_app(tmp_path / "other").app_context():
        save(get_db(), upload)
        assert picture(get_db()) == before


# The preview


def test_preview_changes_nothing(full, tmp_path):
    with full.app_context():
        upload = export_of(get_db())
    other = other_app(tmp_path / "other")
    for app, folder in ((full, tmp_path / "data"), (other, tmp_path / "other")):
        with app.app_context():
            before = all_rows(get_db())
            get_db().rollback()
            files = {file: file.read_bytes() for file in folder.rglob("*") if file.is_file()}
            first = preview_import(get_db(), upload)
            assert preview_import(get_db(), upload) == first
            assert all_rows(get_db()) == before
            get_db().rollback()
            assert {file: file.read_bytes() for file in folder.rglob("*") if file.is_file()} == files


def test_plan_says_what_is_added(db):
    plan = preview_import(db, upload_of(
        lots=[LOT],
        devices=[
            DEVICE | {"Ref": "D1", "Lot": "L1"}, DEVICE | {"Lot": "L1", "Status": "Sold", "Sold for": "6150.00",
                "Sold currency": "MKD", "Sold rate": "61.5", "Sold on": "2026-12-29", "Home currency": "EUR"},
        ],
        costs=[COST | {"For": "D1"}, COST | {"For": "L1", "Amount": "1.08", "Currency": "USD", "Rate": "1.08",
                                             "Home currency": "EUR"}],
        parts=[PART], checks=[CHECK],
    ))
    assert plan.added == {"lots": 1, "devices": 2, "costs": 2, "parts": 1, "taken_out": 0, "checks": 1}
    assert (plan.cost, plan.profit) == (12000 + 500 + 100, 10000 - 6000 - 50)
    assert sorted(plan.rates) == ["1 EUR = 1.08 USD", "1 EUR = 61.5 MKD"]
    assert plan.skipped == plan.warnings == plan.mistakes == []


# All or nothing


def test_mistake_in_the_last_line_saves_nothing(db):
    lines = [DEVICE | {"Serial number or IMEI": f"PF{number}"} for number in range(200)]
    assert wrong(db, devices=[*lines, DEVICE | {"Model": ""}]) == [("devices", 202, "Model", "Type the model.")]


BREAKS = {"device": "new_device", "lot": "new_lot", "part": "put_history", "check": "put_check", "sale": "put_sale",
          "commit": None}


@pytest.mark.parametrize("breaks_at", BREAKS)
def test_error_while_saving_saves_nothing(db, monkeypatch, breaks_at):
    upload = upload_of(
        lots=[LOT], devices=[DEVICE | SOLD | {"Ref": "D1"}, DEVICE | {"Lot": "L1"}],
        costs=[COST | {"For": "D1"}], parts=[PART], checks=[CHECK],
    )
    before, seen = all_rows(db), preview_import(db, upload).state

    def fail(*_args, **_kwargs):
        raise RuntimeError("The disk is full")

    with monkeypatch.context() as patch:
        if BREAKS[breaks_at]:
            patch.setattr(refurblog.csv_import, BREAKS[breaks_at], fail)
        else:
            patch.setattr(db, "commit", fail)
        with pytest.raises(RuntimeError):
            save_import(db, upload, "key-1", seen)
    assert not db.in_transaction()
    assert all_rows(db) == before
    db.rollback()
    save_import(db, upload, "key-1", seen)
    assert len(devices_of(db)) == 2


def test_every_mistake_is_listed(db):
    assert wrong(
        db,
        devices=[
            DEVICE | {"Ref": "D1"}, DEVICE | {"Type": "Toaster", "Grade": "D", "Ref": "D2"},
            DEVICE | {"Price": "lots", "Currency": "EUR"},
        ],
        costs=[COST | {"For": "D1", "Date": "soon"}, COST | {"For": "D2"}],
        checks=[CHECK | {"Result": "Maybe"}, CHECK | {"Device": "D2"}],
    ) == [
        ("devices", 3, "Type", "Pick laptop, phone or tablet."),
        ("devices", 3, "Grade", "Pick one from the list."),
        ("devices", 4, "Price", "Type an amount, such as 120 or 120.50."),
        ("costs", 2, "Date", "Type the date you paid it."),
        ("checks", 2, "Result", "Pick Pass, Fail or Not tested."),
    ]


def test_mistakes_of_the_file_stay(db):
    """Those that were found while reading the file come first, and the forms say nothing more about that cell."""
    upload = upload_of(devices=[DEVICE | {"Serial number or IMEI": "3.5E+14", "Got on": "24/12/26"}])
    assert [mistake.column for mistake in upload.mistakes] == ["Serial number or IMEI", "Got on"]
    assert preview_import(db, upload).mistakes == upload.mistakes


def test_wrong_cell_in_a_field_that_the_form_skips(db):
    """A decimal comma without quotes: 12,50 became the price 12 and, one cell further, the 50."""
    def cells(header, line):
        return preview_import(db, settled(f"Type,Model,Status,Currency,{header}\n{line}\n".encode())).mistakes

    assert cells("Price,Grade,Got on", "Laptop,Dell,Arrived,EUR,12,50,2026-12-24") == [
        Mistake("devices", 2, "Grade", "Pick one from the list.")]
    assert cells("Price,Drive type,Got on", "Phone,iPhone,Arrived,EUR,12,50,2026-12-24") == [
        Mistake("devices", 2, "Drive type", "Pick one from the list.")]
    assert cells("Price,Got on,Note", "Laptop,Dell,Bought,EUR,12,50,x") == [
        Mistake("devices", 2, "Got on", "Type the date you got it.")]
    assert cells("Price,Reminders,Got on", "Laptop,Dell,Arrived,EUR,12,50,2026-12-24") == [
        Mistake("devices", 2, "Reminders", "Pick one from the list.")]
    # Here the price itself is empty, so the form looks at neither the currency nor the rate.
    assert wrong(db, devices=[DEVICE | {"Currency": "50"}, DEVICE | {"Rate": "abc"}]) == [
        ("devices", 2, "Currency", "Pick a currency."), ("devices", 3, "Rate", "Type the rate, such as 61.5.")]
    assert wrong(db, devices=[DEVICE | {"Ref": "D1"}], checks=[CHECK | {"Result": "Not tested", "Date": "50"}]) == [
        ("checks", 2, "Date", "Type the date.")]


def test_good_cell_that_is_not_used_is_named(db):
    plan = preview_import(db, upload_of(devices=[
        DEVICE | {"Type": "Phone", "Drive type": "SSD"}, DEVICE | {"Status": "On the way", "Battery now": "50",
                                                                   "Battery date": GOT},
    ]))
    assert plan.mistakes == []
    assert [(warning.line, warning.text) for warning in plan.warnings] == [
        (2, '"Drive type" is not used here, so it is left out.'),
        (3, '"Got on" is not used here, so it is left out.'),
        (3, '"Battery now" is not used here, so it is left out.'),
        (3, '"Battery date" is not used here, so it is left out.'),
    ]


# The same again


def test_same_key_twice(db, app):
    upload = upload_of(lots=[LOT], devices=[DEVICE | {"Ref": "D1", "Lot": "L1"}], checks=[CHECK], costs=[COST])
    seen = preview_import(db, upload).state
    first = save_import(db, upload, "key-1", seen)
    after = all_rows(db)
    second = save_import(db, upload, "key-1", seen)
    assert all_rows(db) == after
    assert first.added == second.added == {
        "lots": 1, "devices": 1, "costs": 1, "parts": 0, "taken_out": 0, "checks": 1}
    assert (first.cost, first.profit) == (second.cost, second.profit) == (12000, 0)


def test_same_key_at_the_same_moment(db, app):
    upload = upload_of(devices=[DEVICE], parts=[PART])
    seen = preview_import(db, upload).state
    plans = all_at_once(app, [lambda other: save_import(other, upload, "key-1", seen)] * 4)
    assert len(devices_of(db)) == 1 and all(plan.added == plans[0].added for plan in plans)


def test_same_file_twice(full):
    with full.app_context():
        db = get_db()
        upload, before = export_of(db), all_rows(db)
        plan = save(db, upload)
        assert not any(plan.added.values()) and (plan.cost, plan.profit, plan.rates) == (0, 0, [])
        assert len(plan.skipped) == sum(map(len, upload.tables.values()))
        assert all_rows(db) == before


def test_own_list_twice(db):
    """Without numbers and serial numbers. What the app filled in by itself is no difference."""
    def files():
        return upload_of(
            lots=[LOT | {"Total price": "100.00"}],
            devices=[DEVICE | {"Lot": "L1"}] * 3 + [DEVICE | {"Price": "12.00", "Currency": "EUR", "RAM GB": "16 GB"}],
            costs=[COST], parts=[PART],
        )

    save(db, files())
    before = all_rows(db)
    plan = save(db, files(), "key-2")
    assert not any(plan.added.values()) and len(plan.skipped) == 7
    assert all_rows(db) == before


def device(db, **values):
    """A device that is here already."""
    values = {"type": "laptop", "model": "Dell", "status": "arrived", "got_on": date(2026, 12, 24)} | values
    return add_device(db, values, f"here-{values}")


def test_duplicates(db):
    device(db, model="ThinkPad", serial="PF2-ABC")
    device(db, type="phone", model="Redmi Note 9", serial="35-693803-564380-9")
    plan = save(db, upload_of(
        devices=[
            DEVICE | {"Ref": "D1", "Serial number or IMEI": " pf2-abc "},
            DEVICE | {"Ref": "D2", "Type": "Phone", "Serial number or IMEI": "356938035643809"},
            # For a serial number, the line in it is a difference.
            DEVICE | {"Ref": "D3", "Serial number or IMEI": "PF2ABC"},
            DEVICE | {"Ref": "D4", "Number": "20261224-01"},
        ],
        costs=[COST | {"For": "D1"}, COST | {"For": "D3"}],
        parts=[PART | {"State": "Installed", "Price": "", "Currency": "", "Device": "D2"}],
        checks=[CHECK, CHECK | {"Device": "D3"}],
    ))
    assert plan.added == {"lots": 0, "devices": 1, "costs": 1, "parts": 0, "taken_out": 0, "checks": 1}
    assert [(skipped.table, skipped.line, skipped.text) for skipped in plan.skipped] == [
        ("devices", 2, "Aspire 3. Its serial number is already here: 20261224-01 ThinkPad"),
        ("devices", 3, "Aspire 3. Its IMEI is already here: 20261224-02 Redmi Note 9"),
        ("devices", 5, "Aspire 3. Its number is already here: 20261224-01 ThinkPad"),
        ("costs", 2, "Customs. It belongs to Aspire 3, which is already here."),
        ("parts", 2, "SSD. It belongs to Aspire 3, which is already here."),
        ("checks", 2, "Screen. It belongs to Aspire 3, which is already here."),
    ]


@pytest.mark.parametrize("nothing", ["-", "N/A", "unknown"])
def test_serial_number_without_a_digit_says_nothing(db, nothing):
    device(db, serial=nothing)
    plan = save(db, upload_of(devices=[DEVICE | {"Serial number or IMEI": nothing}] * 2))
    assert plan.added["devices"] == 2 and plan.warnings == []


def test_same_number_with_another_name_is_named(db):
    """It is skipped, but it could come from another RefurbLog, and its profit would be missing."""
    device(db, brand="Dell", model='14"')
    line = DEVICE | {"Number": "20261224-01"}
    plan = preview_import(db, upload_of(devices=[line | SOLD | {"Model": "HP 250"}]))
    assert skipped_lines(plan) == [("devices", 2)]
    assert [(warning.line, warning.text) for warning in plan.warnings] == [
        (2, 'It has the number of Dell 14". If it is another device, leave the number empty.')]
    assert preview_import(db, upload_of(devices=[line | {"Brand": "DELL", "Model": '14"'}])).warnings == []


def test_same_serial_twice_in_the_file(db):
    line = DEVICE | {"Serial number or IMEI": "PF2ABC"}
    plan = save(db, upload_of(devices=[line, DEVICE, line | {"Serial number or IMEI": "pf2 abc", "Model": "Other"}]))
    assert plan.added["devices"] == 3
    assert [(warning.line, warning.text) for warning in plan.warnings] == [(4, "Same serial number as line 2")]


def test_three_equal_lines_and_one_here(db):
    for upload in (upload_of(devices=[DEVICE], costs=[COST], parts=[PART]),
                   upload_of(devices=[DEVICE] * 3, costs=[COST] * 3, parts=[PART] * 3)):
        plan = save(db, upload, f"key-{len(upload.tables['costs'])}")
    assert [plan.added[table] for table in ("devices", "costs", "parts")] == [2, 2, 2]
    assert skipped_lines(plan) == [("devices", 2), ("costs", 2), ("parts", 2)]


def test_equal_lines_of_a_device_are_not_general(db):
    """The cost of a new device is never skipped because another one has the same. Its profit would be wrong."""
    first = device(db)
    add_cost(db, {"kind": "customs", "amount_cents": 500, "currency": "EUR", "rate": 1_000_000,
                  "spent_on": date(2026, 12, 24)}, "here", device_id=first)
    plan = save(db, upload_of(devices=[DEVICE | {"Ref": "D1"}], costs=[COST, COST | {"For": "D1"}]))
    assert plan.added["costs"] == 2 and plan.skipped == []


# Lots


def test_lot_that_is_partly_here(full):
    with full.app_context():
        db = get_db()
        tables = export_of(db).tables
        delete_device(db, 1)
        lines = [line.cells for line in tables["devices"]]
        # The number of the deleted device is used, so the line has none.
        lines[0] = lines[0] | {"Number": ""}
        found = wrong(db, lots=[line.cells for line in tables["lots"]], devices=lines)
    assert found == [("lots", 2, "Ref", f"3 of the 4 devices of this lot are already here. {ONLY_WHOLE}")]


def test_one_device_of_a_lot_is_here(db):
    device(db, serial="PF1")
    lines = [DEVICE | {"Lot": "L1", "Serial number or IMEI": serial} for serial in ("PF1", "PF2")]
    assert wrong(db, lots=[LOT], devices=lines) == [
        ("lots", 2, "Ref", f"1 of the 2 devices of this lot is already here. {ONLY_WHOLE}")]


def test_shares_have_to_add_up(db):
    def lot(*shares):
        return {"lots": [LOT], "devices": [DEVICE | {"Lot": "L1", "Price": share} for share in shares]}

    assert wrong(db, **lot("60.00", "50.00")) == [
        ("lots", 2, "Total price", "The shares add up to 110, but the total is 120.")]
    save(db, upload_of(**lot("", "50.00", "")))
    assert [one.price_cents for one in devices_of(db)] == [3500, 5000, 3500]


def test_leftover_cents(db):
    save(db, upload_of(lots=[LOT | {"Total price": "100.00"}], devices=[DEVICE | {"Lot": "L1"}] * 3))
    assert [one.price_cents for one in devices_of(db)] == [3333, 3333, 3334]
    assert db.scalar(select(Lot.total_cents)) == 10000


def test_lot_with_a_price_per_device(db):
    save(db, upload_of(
        lots=[LOT | MKD | {"Total price": ""}],
        devices=[DEVICE | {"Lot": "L1", "Price": "1845.00"}, DEVICE | MKD | {"Lot": "L1", "Bought on": GOT}],
    ))
    lot = db.scalar(select(Lot))
    assert (lot.total_cents, lot.currency, lot.rate) == (None, "MKD", 61_500_000)
    prices = [(one.price_cents, one.currency, one.bought_on) for one in devices_of(db)]
    assert prices == [(184500, None, None), (None, None, None)]


def test_device_has_to_agree_with_its_lot(db):
    differs = "This is not the same as in its lot. Leave it empty."
    own = {"Lot": "L1", "Currency": "USD", "Rate": "1.08", "Home currency": "EUR", "Bought on": "2026-12-23"}
    assert wrong(db, lots=[LOT | MKD], devices=[DEVICE | own, DEVICE | MKD | {"Lot": "L1", "Rate": "61,50"}]) == [
        ("devices", 2, "Currency", differs), ("devices", 2, "Rate", differs), ("devices", 2, "Bought on", differs)]


def test_mistakes_of_a_lot(db):
    assert wrong(db, lots=[LOT | {"Name": "", "Bought on": "2026-12-25"}, LOT | {"Ref": "L2"}],
                 devices=[DEVICE | {"Lot": "L1", "Price": "a few"}, DEVICE | {"Lot": "L3"}]) == [
        ("lots", 2, "Name", "Type a name for the lot."),
        ("lots", 3, "Ref", "Add at least one device."),
        ("devices", 2, "Got on", "You got this device before the purchase date of the lot."),
        ("devices", 2, "Price", "Type an amount, such as 120 or 120.50."),
        ("devices", 3, "Lot", "There is no L3 in lots.csv."),
    ]
    sold = DEVICE | SOLD | {"Lot": "L1", "Price": ""}
    assert wrong(db, lots=[LOT | {"Total price": ""}], devices=[sold]) == [
        ("devices", 2, "Price", "It is sold, so it needs a price.")]
    too_many = [("lots", 2, "Ref", "A lot can have at most 100 devices.")]
    assert wrong(db, lots=[LOT], devices=[DEVICE | {"Lot": "L1"}] * 101) == too_many


# Currencies


def test_foreign_currency_without_a_rate(db):
    text = "Type the rate, such as 61.5."
    mkd = MKD | {"Rate": ""}
    assert wrong(db, devices=[DEVICE | mkd | {"Price": "615.00"}], costs=[COST | mkd], lots=[
        LOT | mkd, LOT | {"Ref": "L2", "Total price": "", "Currency": ""}]) == [
        ("lots", 2, "Ref", "Add at least one device."), ("lots", 2, "Rate", text),
        ("lots", 3, "Ref", "Add at least one device."), ("devices", 2, "Rate", text), ("costs", 2, "Rate", text)]


def test_rate_for_the_home_currency(db):
    """The form ignores it, because its page hides the field. Here it means that something is mixed up."""
    lines = [DEVICE | {"Price": "30.00", "Currency": "EUR", "Rate": rate} for rate in ("1", "1.0", "1,00", "", "50")]
    assert wrong(db, devices=lines) == [("devices", 6, "Rate", NO_RATE)]
    expected = {"Expected price": "1.00", "Expected currency": "EUR", "Expected rate": "x"}
    sold = DEVICE | SOLD | {"Sold rate": "50"} | expected
    assert wrong(
        db, lots=[LOT | {"Rate": "50"}], devices=[DEVICE | {"Lot": "L1"}, sold],
        costs=[COST | {"Rate": "0.5"}], parts=[PART | {"Rate": "50", "Ref": "P1"}],
    ) == [("lots", 2, "Rate", NO_RATE), ("devices", 3, "Expected rate", NO_RATE), ("devices", 3, "Sold rate", NO_RATE),
          ("costs", 2, "Rate", NO_RATE), ("parts", 2, "Rate", NO_RATE)]


def test_rate_needs_the_home_currency(db):
    no_home = MKD | {"Home currency": ""}
    assert wrong(db, devices=[DEVICE | no_home | {"Price": "615.00"}], costs=[COST | no_home]) == [
        ("devices", 2, "Home currency", NO_HOME), ("costs", 2, "Home currency", NO_HOME)]


def test_currency_is_missing(db):
    """One mistake, and not one more about a rate that nobody can know yet."""
    assert wrong(db, devices=[DEVICE | {"Price": "30.00", "Rate": "61.5"}]) == [
        ("devices", 2, "Currency", "Pick a currency.")]


def test_another_home_currency(db):
    lines = [DEVICE | {"Price": "30.00", "Currency": currency, "Rate": rate, "Home currency": "MKD"}
             for currency, rate in (("EUR", "61.5"), ("MKD", "1"))]
    text = "This file is from a RefurbLog with the home currency MKD, and yours is EUR."
    more = f"{text} You have no prices yet, so you can change it in Settings first."
    assert wrong(db, devices=lines) == [("devices", 2, "Home currency", more)]
    device(db, price_cents=100, currency="EUR", rate=1_000_000)
    assert wrong(db, devices=lines) == [("devices", 2, "Home currency", text)]
    assert wrong(db, devices=[DEVICE | {"Home currency": "50"}]) == [
        ("devices", 2, "Home currency", "Pick a currency.")]


def test_import_locks_the_home_currency(db):
    db.add(LastRate(currency="MKD", rate=61_000_000))
    db.commit()
    assert not currency_locked(db)
    save(db, upload_of(devices=[DEVICE | MKD | {"Price": "615.00"}]))
    assert currency_locked(db)
    assert db.execute(select(LastRate.currency, LastRate.rate)).all() == [("MKD", 61_000_000)]


# Numbers


def test_numbers(db):
    device(db, model='Dell 14"', serial="PF1")
    for serial in ("PF2", "PF3"):
        delete_device(db, device(db, serial=serial))
    lines = [DEVICE | {"Number": number, "Serial number or IMEI": f"PF{row}"} for row, number in enumerate(
        ("20261224-01", "20261224-03", "20261224-07", "20261224-07", "7", "20261324-01"), 11)]
    not_one = "This is not a number of RefurbLog, such as 20261224-01. Leave it empty to get a new one."
    assert wrong(db, devices=lines) == [
        ("devices", 2, "Number",
         'The number 20261224-01 belongs to Dell 14" already. Leave it empty to get a new one.'),
        ("devices", 3, "Number", "The number 20261224-03 was used before. Leave it empty to get a new one."),
        ("devices", 5, "Number", "Line 4 has this number too. Leave it empty to get a new one."),
        ("devices", 6, "Number", not_one), ("devices", 7, "Number", not_one),
    ]


def test_new_numbers_go_around_those_in_the_file(db):
    numbers = ["", "20261224-02", "", "20261224-01"]
    save(db, upload_of(devices=[DEVICE | {"Number": number} for number in numbers]))
    assert [one.number for one in devices_of(db)] == ["20261224-03", "20261224-02", "20261224-04", "20261224-01"]


def test_device_that_went_back_on_its_way(db):
    line = DEVICE | {"Number": "20261224-05", "Status": "On the way"}
    save(db, upload_of(devices=[line, DEVICE | {"Status": "Bought", "Got on": ""}]))
    first, second = devices_of(db)
    assert (first.status, first.number, first.got_on) == ("on_the_way", "20261224-05", date(2026, 12, 24))
    assert (second.status, second.number, second.got_on) == ("bought", None, None)
    assert wrong(db, devices=[line | {"Number": "20261224-06", "Got on": ""}]) == [
        ("devices", 2, "Got on", "Type the date you got it.")]


def test_cost_and_profit_columns_are_ignored(db):
    names = "Type,Model,Status,Got on,Sold for,Sold currency,Sold on,Price,Currency,Cost,Profit"
    file = f'{names}\nLaptop,Dell,Sold,{GOT},100.00,EUR,2026-12-29,30.00,EUR,"999999","999999"\n'
    plan = save(db, settled(file.encode()))
    assert (plan.cost, plan.profit) == (3000, 7000)


# Sales, parts and checks


def test_sale_and_status_belong_together(db):
    sale_only = {name: value for name, value in SOLD.items() if name.startswith("Sold")}
    assert wrong(db, devices=[
        DEVICE | {"Status": "Sold", "Price": "30.00", "Currency": "EUR"}, DEVICE | sale_only,
        DEVICE | SOLD | {"Sold on": ""}, DEVICE | SOLD | {"Price": "", "Currency": ""},
        DEVICE | SOLD | {"Sold on": "2026-12-23"},
    ]) == [
        ("devices", 2, "Sold for", NEEDS_SALE),
        ("devices", 3, "Status", "It has a sale, so its status must be Sold or For parts."),
        ("devices", 4, "Sold on", "Type the date you sold it."),
        ("devices", 5, "Price", "It is sold, so it needs a price."),
        ("devices", 6, "Sold on", "This is before the date you got it."),
    ]


def test_sold_from_the_pile(db):
    save(db, upload_of(devices=[DEVICE | SOLD | {"Status": "For parts"}, DEVICE | {"Status": "For parts"}]))
    assert [(one.status, one.sold_cents) for one in devices_of(db)] == [("for_parts", 10000), ("for_parts", None)]


def test_part_with_a_history(db):
    save(db, upload_of(
        devices=[DEVICE | SOLD | {"Ref": "D1", "Status": "For parts"}, DEVICE | {"Ref": "D2"}],
        parts=[PART | {"Ref": "P1", "Price": "", "Currency": "", "State": "Installed", "State date": "2026-12-26",
                       "Device": "D2", "Health": "Weak", "Buyer told": "Yes", "Shop link": "shop.com/ssd"}],
        taken_out=[OUT, OUT | {"Device": "D2", "Price": "8.00"}, OUT | {"Price": "7.00"}],
    ))
    part = db.scalar(select(Part))
    assert (part.state, part.state_on, part.device_id, part.price_cents) == ("installed", date(2026, 12, 26), 2, None)
    assert (part.health, part.buyer_told, part.shop_url) == ("weak", True, "https://shop.com/ssd")
    assert [(move.device_id, move.price_cents) for move in part.moves] == [(1, 1000), (2, 800), (1, 700)]


def test_moves_of_a_part_have_to_be_in_order(db):
    """The same lines in another order give another profit, and a spreadsheet can sort them."""
    devices = [DEVICE | SOLD | {"Ref": "D1"}, DEVICE | SOLD | {"Ref": "D2"}]
    parts = [PART | {"Ref": "P1"}, PART | {"Ref": "P2"}]
    first, second = OUT | {"Price": "20.00", "Date": "2026-12-25"}, OUT | {"Device": "D2", "Date": "2026-12-28"}
    assert wrong(db, devices=devices, parts=parts, taken_out=[second, first]) == [
        ("taken_out", 3, "Date", "This is before the date in line 2. Put the lines of a part in order, oldest first.")]
    # The order only matters for the same part, and one day can have several moves.
    other = first | {"Part": "P2"}
    plan = preview_import(db, upload_of(devices=devices, parts=parts, taken_out=[first, first, second, other]))
    assert plan.mistakes == [] and plan.added["taken_out"] == 4


def test_sold_part(db):
    sold = PART | {"Ref": "P1", "State": "Sold", "State date": "2026-12-28"}
    amount = {"Sold for": "40.00", "Sold currency": "EUR"}
    save(db, upload_of(parts=[sold | amount]))
    part = db.scalar(select(Part))
    assert (part.state, part.state_on, part.sold_cents) == ("sold", date(2026, 12, 28), 4000)
    early = sold | amount | {"Price": "", "Currency": "", "State date": "2026-12-25"}
    assert wrong(db, devices=[DEVICE | {"Ref": "D1"}], taken_out=[OUT | {"Date": "2026-12-26"}], parts=[
        early, sold | {"Ref": "", "State date": "2026-12-27"}, PART | {"Name": "RAM"} | amount]) == [
        ("parts", 2, "State date", "This is before the date you took it out of Aspire 3."),
        ("parts", 3, "Sold for", "Type an amount, such as 120 or 120.50."),
        ("parts", 3, "Sold currency", "Pick a currency."),
        ("parts", 4, "State", "It has a sale, so its state must be Sold."),
    ]


def test_part_cannot_be_on_its_way_to_a_device_that_left(db):
    devices = [DEVICE | SOLD | {"Ref": "D1"}, DEVICE | {"Ref": "D2", "Status": "For parts"}]
    parts = [PART | {"State": state, "Device": ref} for state, ref in (("Ordered", "D1"), ("To order", "D2"))]
    assert wrong(db, devices=devices, parts=parts) == [
        ("parts", 2, "Device", "Aspire 3 is sold, so no part can be on its way to it."),
        ("parts", 3, "Device", "Aspire 3 is in For parts, so no part can be on its way to it."),
    ]
    # Nobody knows yet what this device will be.
    assert wrong(db, devices=[DEVICE | {"Ref": "D1", "Status": "Sold"}], parts=parts[:1]) == [
        ("devices", 2, "Sold for", NEEDS_SALE)]


def test_part_that_does_not_fit(db):
    inside = {"Price": "", "Currency": ""}
    text = "The price, the device and the lines in taken_out.csv do not fit this state."
    assert wrong(
        db, devices=[DEVICE | {"Ref": "D1"}, DEVICE | {"Ref": "D2", "Status": "Bought", "Got on": ""}],
        parts=[
            PART | {"Device": "D1"}, PART | {"State": "Arrived"}, PART | {"State": "Installed"},
            PART | {"State": "Installed", "Device": "D2"}, PART | {"State": "Ordered", "Ref": "P1"},
            PART | inside, PART | inside | {"State": "Installed"}, PART | {"State": "Lost"},
        ],
        taken_out=[OUT],
    ) == [
        ("parts", 2, "State", text), ("parts", 3, "State", text), ("parts", 4, "State", text),
        ("parts", 5, "State", text), ("parts", 6, "State", text),
        ("parts", 7, "Price", "Type an amount, such as 120 or 120.50."),
        ("parts", 7, "Currency", "Pick a currency."),
        ("parts", 8, "Device", "Pick the device it was inside."),
        ("parts", 9, "State", "Pick where it is."),
    ]


def test_part_after_a_move_out_of_nowhere(db):
    """The mistake is in the other file, so the part has none of its own."""
    inside = PART | {"Ref": "P1", "Price": "", "Currency": ""}
    assert wrong(db, parts=[inside], taken_out=[OUT | {"Device": "D9"}]) == [
        ("taken_out", 2, "Device", "There is no D9 in devices.csv.")]


def test_part_with_a_currency_but_no_price_is_named(db):
    inside = PART | {"State": "Installed", "Device": "D1", "Price": ""}
    plan = preview_import(db, upload_of(devices=[DEVICE | {"Ref": "D1"}], parts=[inside, inside | {"Currency": ""}]))
    assert plan.mistakes == []
    assert [(warning.line, warning.text) for warning in plan.warnings] == [
        (2, "It has no price, so it counts as a part that was inside when you got the device.")]


def test_part_that_was_in_a_device_that_is_here(db):
    device(db, model="HP 250 G7", serial="PF1")
    assert wrong(
        db, devices=[DEVICE | {"Ref": "D1", "Model": "HP", "Serial number or IMEI": "PF1"}, DEVICE | {"Ref": "D2"}],
        parts=[PART | {"Ref": "P1", "State": "Installed", "Device": "D2"}], taken_out=[OUT],
    ) == [("parts", 2, "Ref", "This part was also in HP, which is already here.")]


def test_checklist(db):
    laptop, phone = DEVICE | {"Ref": "D1"}, DEVICE | {"Ref": "D2", "Type": "Phone"}
    save(db, upload_of(devices=[laptop, phone], checks=[
        CHECK | {"Note": "Scratched"}, CHECK | {"Item": "vents cleaned", "Result": "done"},
        CHECK | {"Item": "Webcam", "Result": "Not tested", "Date": "", "Note": "Try it"},
        CHECK | {"Device": "D2", "Item": "Cameras", "Result": "Fail"},
    ]))
    day = date(2026, 12, 24)
    rows = select(Check.device_id, Check.item, Check.result, Check.checked_on, Check.note).order_by(Check.id)
    assert db.execute(rows).all() == [
        (1, "screen", "pass", day, "Scratched"), (1, "vents", "done", day, ""),
        (1, "webcam", "not_tested", None, "Try it"), (2, "cameras", "fail", day, ""),
    ]


def test_checks_that_do_not_fit(db):
    assert wrong(db, devices=[DEVICE | {"Ref": "D1", "Type": "Phone"}], checks=[
        CHECK, CHECK | {"Item": "Cameras", "Date": ""}, CHECK | {"Item": "Cameras"}, CHECK | {"Item": "Cameras"},
        CHECK | {"Item": "Buttons", "Result": "Done"}, CHECK | {"Item": "Reset and signed out"},
    ]) == [
        ("checks", 2, "Item", "The checklist of a phone has no such item."),
        ("checks", 3, "Date", "Type the date."),
        ("checks", 4, "Item", "Line 3 has this item too."),
        ("checks", 5, "Item", "Line 3 has this item too."),
        ("checks", 6, "Result", "Pick Pass, Fail or Not tested."),
        ("checks", 7, "Result", "Pick Done or Not tested."),
    ]


def test_refs(db):
    assert wrong(
        db, lots=[LOT | {"Ref": "A"}],
        devices=[DEVICE | {"Ref": "A", "Lot": "A"}, DEVICE | {"Ref": "B"}, DEVICE | {"Ref": "B"}],
        costs=[COST | {"For": "D12"}, COST | {"For": "A"}, COST | {"For": "B"}],
        parts=[PART | {"Device": "D12", "State": "Ordered"}], taken_out=[OUT | {"Device": "A"}],
        checks=[CHECK | {"Device": "D12"}],
    ) == [
        ("devices", 4, "Ref", "Line 3 has this Ref too."),
        ("costs", 2, "For", "There is no D12 in devices.csv or lots.csv."),
        ("costs", 3, "For", "A is in devices.csv and in lots.csv. Use another Ref for one of them."),
        ("parts", 2, "Device", "There is no D12 in devices.csv."),
        ("taken_out", 2, "Part", "There is no P1 in parts.csv."),
        ("checks", 2, "Device", "There is no D12 in devices.csv."),
    ]


# Other tabs, the log and the size


CHANGES = {
    "a new device": lambda db, first: device(db, model="New"),
    "a price": lambda db, first: change_device(
        db, first, {"price_cents": 100, "currency": "EUR", "rate": 1_000_000}),
    "a cost": lambda db, first: add_cost(db, {
        "kind": "fuel", "amount_cents": 1, "currency": "EUR", "rate": 1, "spent_on": date(2026, 12, 1)}, "k"),
    "a sale": lambda db, first: sell_device(db, db.scalar(select(Device.id).where(Device.model == "Priced")), sale()),
    "the home currency": lambda db, first: (
        setattr(db.get(Settings, 1), "home_currency", "MKD"), db.commit()),
}


def test_another_file_needs_another_confirm(db):
    """A general cost and a stock part are in no sum of the plan, but what was confirmed is still this file."""
    uploads = [
        upload_of(costs=[COST | {"Amount": amount}], parts=[PART | {"Price": price}])
        for amount, price in (("5.00", "25.00"), ("5000.00", "25.00"), ("5.00", "999.00"))
    ]
    first, *others = [preview_import(db, upload).state for upload in uploads]
    for upload, state in zip(uploads[1:], others):
        assert state != first
        with pytest.raises(PreviewChanged):
            save_import(db, upload, "key-1", first)


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_change_in_another_tab(db, change):
    first = device(db)
    device(db, model="Priced", **price())
    upload = upload_of(devices=[DEVICE])
    seen = preview_import(db, upload).state
    change(db, first)
    before = all_rows(db)
    with pytest.raises(PreviewChanged) as changed:
        save_import(db, upload, "key-1", seen)
    assert all_rows(db) == before
    assert changed.value.plan.state != seen and changed.value.plan == preview_import(db, upload)
    save_import(db, upload, "key-1", changed.value.plan.state)
    assert len(devices_of(db)) == len(before["devices"]) + 1


def test_nothing_private_in_the_log(db, caplog, monkeypatch):
    upload = upload_of(
        devices=[DEVICE | {
            "Ref": "D1", "Serial number or IMEI": "SECRET-1", "Note": "SECRET-2", "Number": "20261224-09"}],
        checks=[CHECK | {"Note": "SECRET-3"}],
    )
    seen = preview_import(db, upload).state
    real = refurblog.csv_import.put_check

    def broken(db, device, *_more):
        device.battery_percent = 101  # The database refuses this one, with everything else of that row.
        device.serial = "SECRET-4"
        return real(db, device, *_more)

    monkeypatch.setattr(refurblog.csv_import, "put_check", broken)
    with caplog.at_level(0), pytest.raises(Exception) as error:
        save_import(db, upload, "key-1", seen)
    # This is what the app writes to its log after an error.
    log = caplog.text + "".join(traceback.format_exception(error.value))
    assert "IntegrityError" in log and "SECRET" not in log and "20261224-09" not in log


def test_large_import(db):
    devices = [
        DEVICE | MKD | {"Ref": f"D{row}", "Serial number or IMEI": f"PF{row}", "Price": "1845.00"}
        for row in range(1000)
    ]
    refs = [{"For": line["Ref"]} for line in devices]
    items, marks = CHECKS["laptop"].values(), MARKS["laptop"].values()
    upload = upload_of(
        devices=devices, costs=[COST | ref for ref in refs] * 2,
        parts=[PART | {"State": "Installed", "Device": ref["For"]} for ref in refs],
        checks=[CHECK | {"Device": ref["For"], "Item": item} for ref in refs for item in items]
        + [CHECK | {"Device": ref["For"], "Item": mark, "Result": "Done"} for ref in refs for mark in marks],
    )
    assert sum(map(len, upload.tables.values())) == 20_000
    seen = preview_import(db, upload).state
    start = time.monotonic()
    plan = save_import(db, upload, "key-1", seen)
    assert time.monotonic() - start < 10
    assert sum(plan.added.values()) == 20_000 and plan.cost == 1000 * (3000 + 2 * 500 + 2500)
