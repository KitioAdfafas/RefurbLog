"""Checks an import, and saves it in one go or not at all.

Every line goes through the reader of its form and then through the function that saves such a form. So the rules
are those of the pages, and this file only knows what no page has: how lines belong together, what is here already,
and what a file can get wrong that a form cannot.

The preview does everything that saving does, and then takes it back. It cannot show something else.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from itertools import chain, pairwise
from types import SimpleNamespace

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from werkzeug.datastructures import MultiDict

from refurblog.check_store import CheckDoesNotFit, put_check
from refurblog.cost_form import read_cost
from refurblog.cost_store import new_cost
from refurblog.csv_export import RESULT_WORDS, tables_of
from refurblog.csv_file import CsvLine, Mistake, Upload
from refurblog.csv_tables import TABLES
from refurblog.device_form import read_device
from refurblog.device_store import (
    PartDoesNotFit,
    SaleDoesNotFit,
    every_device,
    every_part,
    keep_number,
    new_device,
    put_in_pile,
    start_change,
)
from refurblog.lot_form import MOST_ROWS, read_lot
from refurblog.lot_store import LotDevice, new_lot
from refurblog.models import (
    CHECKS,
    CONDITIONS,
    COST_KINDS,
    CURRENCIES,
    DRIVE_TYPES,
    EXPECTED_COLUMNS,
    GRADES,
    HEALTHS,
    MARKS,
    NOT_HERE_YET,
    NOT_IN_YET,
    PART_KINDS,
    PART_STATES,
    PRICE,
    SALE_COLUMNS,
    STATUSES,
    TYPES,
    Check,
    Cost,
    Device,
    Lot,
    NumberDay,
    Part,
    PartMove,
    Settings,
)
from refurblog.money import RATE_ONE, rate_pair, rate_text, read_rate
from refurblog.part_form import read_part, read_part_sale, read_take_out
from refurblog.part_store import SOLD, new_part, put_history
from refurblog.sale_form import read_expected, read_sale
from refurblog.sale_store import put_sale
from refurblog.settings_store import currency_locked
from refurblog.sums import device_sums
from refurblog.typed import Typed

EMPTY_NUMBER = "Leave it empty to get a new one."
NOT_A_NUMBER = f"This is not a number of RefurbLog, such as 20261224-01. {EMPTY_NUMBER}"
NO_HOME = 'Fill in "Home currency", so that it is clear what this rate means.'
NOT_LIKE_LOT = "This is not the same as in its lot. Leave it empty."
NEEDS_SALE = "It has the status Sold, so it needs a price and a date of the sale."
NEEDS_PRICE = "It is sold, so it needs a price."
HAS_SALE = "It has a sale, so its status must be Sold or For parts."
NO_PRICE = "It has no price, so it counts as a part that was inside when you got the device."
IN_ORDER = "Put the lines of a part in order, oldest first."
PART_HAS_SALE = "It has a sale, so its state must be Sold."
NO_FIT = "The price, the device and the lines in taken_out.csv do not fit this state."
TEST_RESULTS = "Pick Pass, Fail or Not tested."
MARK_RESULTS = "Pick Done or Not tested."

# No list has this code, so the forms refuse it. An empty cell stays empty, because some fields may be.
_UNKNOWN = "?"
_YES_NO = {"yes": "Yes", "no": "No"}
_MONEY = {code: code for code in CURRENCIES}

# The words of the app in the cells of a column, by their code. "Kind" is another list in every file.
_LISTS = {
    "Type": TYPES,
    "Status": STATUSES,
    "Condition": CONDITIONS,
    "Grade": {code: code for code in GRADES},
    "Drive type": DRIVE_TYPES,
    "Charger": _YES_NO,
    "Reminders": _YES_NO,
    "Buyer told": _YES_NO,
    "Health": HEALTHS,
    "State": PART_STATES,
    "Result": RESULT_WORDS,
    "Currency": _MONEY,
    "Expected currency": _MONEY,
    "Sold currency": _MONEY,
    "Home currency": _MONEY,
}
_KINDS = {"costs": COST_KINDS, "parts": PART_KINDS}

# The column for each field of a form. It fills in the form, and says where a mistake is.
_PRICE = {"price": "Price", "currency": "Currency", "rate": "Rate"}
_SALE = {"price": "Sold for", "currency": "Sold currency", "rate": "Sold rate"}
_DEVICE = {
    "type": "Type",
    "model": "Model",
    "status": "Status",
    "got_on": "Got on",
    "brand": "Brand",
    "serial": "Serial number or IMEI",
    "cpu": "CPU",
    "ram_gb": "RAM GB",
    "drive_type": "Drive type",
    "drive_gb": "Drive GB",
    "condition": "Condition",
    "grade": "Grade",
    "charger": "Charger",
    "battery_health": "Battery health",
    "note": "Note",
}
_SINGLE = _DEVICE | _PRICE | {"bought_on": "Bought on"}
_BATTERY = {"percent": "Battery now", "battery_on": "Battery date"}
_EXPECTED = {"price": "Expected price", "currency": "Expected currency", "rate": "Expected rate"}
_DEVICE_SALE = _SALE | {"sold_on": "Sold on"}
_LOT = _PRICE | {
    "price": "Total price",
    "shares": "Total price",
    "devices": "Ref",
    "name": "Name",
    "bought_from": "Bought from",
    "bought_on": "Bought on",
    "note": "Note",
}
_LOT_ROW = {"row_share": "Price", "row_model": "Got on"}
_COST = _PRICE | {"price": "Amount", "kind": "Kind", "spent_on": "Date", "note": "Note"}
_PART = _PRICE | {
    "name": "Name",
    "kind": "Kind",
    "health": "Health",
    "where": "State",
    "device": "Device",
    "shop_url": "Shop link",
}
_PART_SALE = _SALE | {"sold_on": "State date"}
_TAKE_OUT = _PRICE | {"taken_on": "Date"}
_CHECK = {"note": "Note", "date": "Date"}

# What has to be the same for two devices without a number and a serial number to be the same one.
_SAME_DEVICE = (
    "type", "brand", "model", "serial", "status", "got_on", "condition", "grade", "cpu", "ram_gb", "drive_type",
    "drive_gb", "charger", "battery_health", "battery_percent", "battery_on", "remind", "note", "sold_on",
)
_SAME_PART = "name", "kind", "health", "state", "state_on", "shop_url", "buyer_told"
_SAME_COST = "kind", "spent_on", "note"


@dataclass(frozen=True)
class Skipped:
    """A line of a file, and something to know about it. It is not always skipped: warnings look the same."""

    table: str
    line: int
    text: str


@dataclass(frozen=True)
class Plan:
    """What an import does. With a mistake, it does nothing.

    `cost` and `profit` are what the same columns of devices.csv add up to, for the devices that are added. `state`
    is the same as long as the files, the plan and the amounts that are here already have not changed.
    """

    added: dict[str, int]
    skipped: list[Skipped]
    warnings: list[Skipped]
    mistakes: list[Mistake]
    cost: int
    profit: int
    rates: list[str]
    state: str


class PreviewChanged(Exception):
    """This is not what the preview showed, or it has a mistake. Nothing was saved, and the plan is the new one."""

    def __init__(self, plan: Plan):
        super().__init__("The import is not what the preview showed any more")
        self.plan = plan


def preview_import(db: Session, upload: Upload) -> Plan:
    """What an import of this upload would do. It changes nothing.

    The upload has to come from settle, and without an open question. Otherwise 1.200 is read as in the forms.
    """
    start_change(db, Settings, 1)
    try:
        return _Import(db, upload, _prefix("preview")).run()
    finally:
        db.rollback()


def save_import(db: Session, upload: Upload, key: str, seen: str) -> Plan:
    """Save everything in this upload together. `seen` is the state of the plan that was confirmed.

    Raises PreviewChanged if the plan is another one by now. The same key twice imports once, and then the plan
    only has what that import added.
    """
    prefix = _prefix(key)
    start_change(db, Settings, 1)
    try:
        if any(_added(db, prefix).values()):
            cost, profit = _sums(db, prefix)
            return Plan(_added(db, prefix), [], [], [], cost, profit, [], seen)
        plan = _Import(db, upload, prefix).run()
        if plan.mistakes or plan.state != seen:
            raise PreviewChanged(plan)
        db.commit()
        return plan
    finally:
        db.rollback()  # After the commit there is nothing to take back.


def _prefix(key: str) -> str:
    """How the form_key of every row of this import starts."""
    return f"import-{key}-"


def _added(db: Session, prefix: str) -> dict[str, int]:
    """How many rows this import added, by their table."""
    rows = {
        "lots": (Lot, Lot, None),
        "devices": (Device, Device, None),
        "costs": (Cost, Cost, None),
        "parts": (Part, Part, None),
        "taken_out": (PartMove, Part, PartMove.part),
        "checks": (Check, Device, Check.device_id == Device.id),
    }
    added = {}
    for table, (row, keyed, link) in rows.items():
        query = select(func.count(row.id)).where(keyed.form_key.startswith(prefix, autoescape=True))
        added[table] = db.scalar(query if link is None else query.join(keyed, link))
    return added


def _sums(db: Session, prefix: str) -> tuple[int, int]:
    """The cost and the profit of the devices of this import."""
    db.flush()
    db.expire_all()  # The lists of a device do not have what was added to it since.
    devices = [device for device in every_device(db) if device.form_key.startswith(prefix)]
    sums = device_sums(devices, db.get(Settings, 1).home_currency).values()
    return sum(one.cost for one in sums), sum(one.profit or 0 for one in sums)


class _Line:
    """One line of a file, and what becomes of it."""

    def __init__(self, table: str, line: CsvLine):
        self.table, self.number, self.cells = table, line.line, line.cells
        self.is_bad = False  # It has a mistake, or a line that it needs has one.
        self.here = ""  # If it is skipped, this says why.
        self.owner: _Line | None = None  # the line of its device, lot or part
        self.inside: list[_Line] = []  # the devices of a lot, or the moves of a part
        self.values: dict = {}  # what the form read
        self.more: dict = {}  # the sale of a device, or where a part is now
        self.device: Device | None = None  # what a device will be. It is never saved itself.
        self.row = None  # what was saved

    @property
    def is_new(self) -> bool:
        return not self.is_bad and not self.here

    @property
    def name(self) -> str:
        """What a device, lot or part is called in the file."""
        if self.table == "devices":
            return Device(brand=self.cells["Brand"], model=self.cells["Model"]).name
        return self.cells["Name"]

    def code(self, column: str) -> str:
        """The code for the word in this cell. Capital letters do not matter."""
        cell = self.cells[column]
        codes = _LISTS.get(column) or _KINDS[self.table]
        found = (code for code, word in codes.items() if word.casefold() == cell.casefold())
        return next(found, _UNKNOWN) if cell else ""


class _Form(dict):
    """A line as its form would send it. It remembers which fields were read, because a form can skip some."""

    def __init__(self, line: _Line, columns: Mapping[str, str], **fixed: str):
        super().__init__(
            (name, line.code(column) if column in _LISTS or column == "Kind" else line.cells[column])
            for name, column in columns.items()
        )
        if "currency" in self:
            self["rate_for"] = self["currency"]
        self.update(fixed)
        self.was_read = set()

    def get(self, name, default=None):
        self.was_read.add(name)
        return super().get(name, default)


class _Import:
    """One import, inside a transaction that is already open. Nobody else can save until it ends."""

    def __init__(self, db: Session, upload: Upload, prefix: str):
        self.db, self.upload, self.prefix = db, upload, prefix
        self.home = db.get(Settings, 1).home_currency
        self.lines = {
            table: [_Line(table, line) for line in upload.tables.get(table, [])] for table in TABLES
        }
        self.mistakes: dict[tuple, Mistake] = {}
        self.warnings: list[Skipped] = []
        self.rates: dict[str, None] = {}
        by_place = {(line.table, line.number): line for line in chain(*self.lines.values())}
        for mistake in upload.mistakes:
            self._wrong(by_place[mistake.table, mistake.line], mistake.column, mistake.text)

    def run(self) -> Plan:
        """Do everything except the commit, and say what it was."""
        if self._is_from_another_home():
            return self._plan("")
        before = self._fingerprint()
        self._link()
        self._find_here()
        self._read_devices()
        self._read_lots()
        self._skip_equal_devices()
        self._skip_lots()
        self._read_costs()
        self._read_parts()
        self._read_checks()
        self._keep_numbers()
        self._pass_on_mistakes()
        self._save()
        return self._plan(before)

    # Mistakes and warnings

    def _wrong(self, line: _Line, column: str, text: str) -> None:
        """Only the first mistake of a cell counts, because the others come from it."""
        line.is_bad = True
        self.mistakes.setdefault((line.table, line.number, column), Mistake(line.table, line.number, column, text))

    def _wrong_fields(self, line: _Line, columns: Mapping[str, str], errors: dict[str, str]) -> None:
        """The messages of a form, at the columns of its fields."""
        for name, text in errors.items():
            # Without a currency, nobody can know yet if it needs a rate.
            if name != "rate" or "currency" not in errors:
                self._wrong(line, columns[name], text)

    def _warn(self, line: _Line, text: str) -> None:
        self.warnings.append(Skipped(line.table, line.number, text))

    def _not_used(self, line: _Line, column: str) -> None:
        self._warn(line, f'"{column}" is not used here, so it is left out.')

    def _check_skipped(self, line: _Line, form: _Form, columns: Mapping[str, str], missing: str) -> None:
        """Look at the cells that the form did not read. One that makes no sense can belong to a split amount."""
        kinds = {column.name: column.kind for column in TABLES[line.table]}
        for name, column in columns.items():
            if name in form.was_read or not line.cells[column] or column in _PRICE.values():
                continue
            typed = Typed(form)
            if kinds[column] == "day":
                typed.day(name, missing)
            elif form[name] == _UNKNOWN:
                typed.pick(name, ())
            if typed.errors:
                self._wrong(line, column, typed.errors[name])
            else:
                self._not_used(line, column)

    def _check_amounts(self, line: _Line) -> None:
        """What a form does not say about a currency and its rate, because its page would hide that field."""
        for currency_column, rate_column in _currencies(line.table):
            currency, rate = line.code(currency_column), line.cells[rate_column]
            typed = Typed({"currency": currency, "rate": rate, "rate_for": currency})
            if currency:
                typed.pick("currency", CURRENCIES, "Pick a currency.")
            if currency == self.home:
                if rate and _rate_of(rate) != RATE_ONE:
                    self._wrong(line, rate_column, f"{self.home} is your home currency, so it needs no rate.")
            elif rate:
                typed.rate("rate", currency, self.home)
                if currency and not typed.errors and not line.cells["Home currency"]:
                    self._wrong(line, "Home currency", NO_HOME)
            self._wrong_fields(line, {"currency": currency_column, "rate": rate_column}, typed.errors)

    def _is_from_another_home(self) -> bool:
        """If the rates in a file are for another home currency. Nothing else about it matters then."""
        found = False
        for table, lines in self.lines.items():
            others = set()
            for line in lines if table != "checks" else ():
                home = line.code("Home currency")
                if home == _UNKNOWN:
                    self._wrong(line, "Home currency", "Pick a currency.")
                elif home and home != self.home and home not in others:
                    others.add(home)
                    text = f"This file is from a RefurbLog with the home currency {home}, and yours is {self.home}."
                    if not currency_locked(self.db):
                        text += " You have no prices yet, so you can change it in Settings first."
                    self._wrong(line, "Home currency", text)
            found = found or bool(others)
        return found

    # How lines belong together

    def _link(self) -> None:
        refs = {table: self._refs(table) for table in ("lots", "devices", "parts")}
        for line in self.lines["devices"]:
            self._point(line, "Lot", refs, "lots")
        for line in self.lines["costs"]:
            self._point(line, "For", refs, "devices", "lots")
        for line in self.lines["parts"]:
            self._point(line, "Device", refs, "devices")
        for line in self.lines["taken_out"]:
            part = self._find(line, "Part", refs, "parts", needed=True)
            line.owner = self._find(line, "Device", refs, "devices", needed=True)
            if part:
                part.inside.append(line)
        for line in self.lines["checks"]:
            line.owner = self._find(line, "Device", refs, "devices", needed=True)

    def _refs(self, table: str) -> dict[str, _Line]:
        found = {}
        for line in self.lines[table]:
            ref = line.cells["Ref"]
            if ref and found.setdefault(ref, line) is not line:
                self._wrong(line, "Ref", f"Line {found[ref].number} has this Ref too.")
        return found

    def _point(self, line: _Line, column: str, refs: dict[str, dict[str, _Line]], *tables: str) -> None:
        line.owner = self._find(line, column, refs, *tables)
        if line.owner and column == "Lot":
            line.owner.inside.append(line)

    def _find(
        self, line: _Line, column: str, refs: dict[str, dict[str, _Line]], *tables: str, needed: bool = False
    ) -> _Line | None:
        """The line that this cell points to. Without one, that is a mistake, unless the cell may be empty."""
        ref = line.cells[column]
        found = [refs[table][ref] for table in tables if ref in refs[table]] if ref else []
        if len(found) == 1:
            return found[0]
        if found:
            text = f"{ref} is in {tables[0]}.csv and in {tables[1]}.csv. Use another Ref for one of them."
            self._wrong(line, column, text)
        elif ref:
            self._wrong(line, column, f"There is no {ref} in {' or '.join(f'{table}.csv' for table in tables)}.")
        elif needed:
            self._wrong(line, column, f"Fill in the Ref of a line in {tables[0]}.csv.")
        return None

    # What is here already

    def _find_here(self) -> None:
        """Skip every device that is here with the same number or serial number.

        What is left is compared line by line: the other devices without a serial number, general costs, and parts
        that were never in a device or meant for one.
        """
        parts = every_part(self.db)
        devices = every_device(self.db, parts)
        self.numbers = {device.number: device for device in devices if device.number}
        serials = {key: device for device in devices if (key := _serial_key(device.serial))}
        matched = set()
        for line in self.lines["devices"]:
            key = _serial_key(line.cells["Serial number or IMEI"])
            same = self.numbers.get(line.cells["Number"])
            what = "number"
            if same is None or (key and key != (_serial_key(same.serial) or key)):
                same, what = serials.get(key), _serial_word(key)
            if same is not None:
                matched.add(same)
                label = f"{same.number} {same.name}" if same.number else same.name
                line.here = f"{line.name}. Its {what} is already here: {label}"
                if what == "number" and line.name.casefold() != same.name.casefold():
                    text = f"It has the number of {same.name}. If it is another device, leave the number empty."
                    self._warn(line, text)
        general = self.db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None)))
        self.here = {
            "devices": Counter(
                self._device_key(device, device.lot or device)
                for device in devices
                if device not in matched and not _serial_key(device.serial)
            ),
            "costs": Counter(self._cost_key(cost) for cost in general),
            "parts": Counter(self._part_key(part) for part in parts if part.device_id is None and not part.moves),
        }

    def _device_key(self, device: Device, bought: Device | Lot | SimpleNamespace) -> tuple:
        """Everything about a device. In a lot, the currency, the rate and the date are those of the lot."""
        return (
            *(getattr(device, name) for name in _SAME_DEVICE),
            bought.bought_on,
            *self._money_key(device.price_cents, bought.currency, bought.rate),
            *self._money_key(*(getattr(device, name) for name in EXPECTED_COLUMNS)),
            *self._money_key(*(getattr(device, name) for name in SALE_COLUMNS[:3])),
        )

    def _cost_key(self, cost: Cost | SimpleNamespace) -> tuple:
        money = self._money_key(cost.amount_cents, cost.currency, cost.rate)
        return *(getattr(cost, name) for name in _SAME_COST), *money

    def _part_key(self, part: Part | SimpleNamespace) -> tuple:
        money = chain(*(self._money_key(*(getattr(part, name) for name in names)) for names in (PRICE, SOLD)))
        return *(getattr(part, name) for name in _SAME_PART), *money

    def _money_key(self, cents: int | None, currency: str | None, rate: int | None) -> tuple:
        """Without an amount, the rest means nothing. The rate of the home currency never does."""
        if cents is None:
            return None, None, None
        return cents, currency, None if currency == self.home else rate

    def _skip_equal(self, line: _Line, key: tuple, here: Counter, name: str) -> None:
        """Skip this line if everything in it is here already. Each one that is here counts once."""
        if here[key]:
            here[key] -= 1
            line.here = f"{name}. Already here"

    def _skip_equal_devices(self) -> None:
        for line in self._new("devices"):
            lot = line.owner
            if line.cells["Number"] or _serial_key(line.device.serial) or (lot and lot.is_bad):
                continue
            bought = SimpleNamespace(**lot.values) if lot else line.device
            self._skip_equal(line, self._device_key(line.device, bought), self.here["devices"], line.name)

    def _skip_lots(self) -> None:
        """A lot is skipped with all of its devices, or it is a mistake. Its shares would not add up any more."""
        for lot in self.lines["lots"]:
            count, known = len(lot.inside), sum(bool(device.here) for device in lot.inside)
            if known and known == count:
                lot.here = f"{lot.name}. Already here"
            elif known:
                text = f"{known} of the {count} devices of this lot {'is' if known == 1 else 'are'} already here."
                self._wrong(lot, "Ref", f"{text} A lot can only be added whole.")

    def _new(self, table: str) -> Iterable[_Line]:
        return (line for line in self.lines[table] if line.is_new)

    def _skip_with(self, line: _Line, name: str) -> bool:
        """Skip a line together with the device or lot that it belongs to."""
        if line.owner and line.owner.here:
            line.here = f"{name}. It belongs to {line.owner.name}, which is already here."
        return bool(line.here)

    # What the forms say

    def _read_devices(self) -> None:
        serials = {}
        for line in self.lines["devices"]:
            if line.here:
                continue
            self._check_amounts(line)
            self._read_device(line)
            key = _serial_key(line.cells["Serial number or IMEI"])
            if key and serials.setdefault(key, line) is not line:
                self._warn(line, f"Same {_serial_word(key)} as line {serials[key].number}")

    def _read_device(self, line: _Line) -> None:
        """The device with its battery, its expected price and its sale."""
        status = line.code("Status")
        # As in the app, it has to be here before it can be sold, go into the pile, or go back on its way.
        was_here = status in ("sold", "for_parts") or (status in NOT_HERE_YET and bool(line.cells["Number"]))
        columns = _DEVICE if line.cells["Lot"] else _SINGLE
        form = _Form(line, columns, **({"status": "arrived"} if was_here else {}))
        values, errors = read_device(form, self.home)
        self._wrong_fields(line, columns, errors)
        self._check_skipped(line, form, columns, "Type the date you got it.")
        values |= self._read_battery(line, is_here=values["status"] not in NOT_HERE_YET)
        expected, errors = read_expected(_Form(line, _EXPECTED), self.home)
        self._wrong_fields(line, _EXPECTED, errors)
        line.values = values | expected
        line.more = self._read_sale(line, status, values.get("got_on"))
        line.device = Device(**line.values | line.more | {"status": status})

    def _read_battery(self, line: _Line, is_here: bool) -> dict:
        typed = Typed(_Form(line, _BATTERY | {"remind": "Reminders"}))
        values = {"remind": typed.pick("remind", _YES_NO) != "no"}
        percent = typed.percent("percent")
        used = [column for column in _BATTERY.values() if line.cells[column]]
        day = typed.day("battery_on", "Type the date of this percentage.") if used else None
        if used and percent is None:
            typed.errors.setdefault("percent", "Type a number from 0 to 100.")
        self._wrong_fields(line, _BATTERY | {"remind": "Reminders"}, typed.errors)
        if is_here:
            return values | {"battery_percent": percent, "battery_on": day}
        for column in used if not typed.errors else ():
            self._not_used(line, column)
        return values

    def _read_sale(self, line: _Line, status: str, got_on: date | None) -> dict:
        """The sale of a device, or nothing if it has none."""
        if not line.cells["Sold for"] and not line.cells["Sold on"]:
            if status == "sold":
                self._wrong(line, "Sold for", NEEDS_SALE)
            return {}
        if status in STATUSES and status not in ("sold", "for_parts"):
            self._wrong(line, "Status", HAS_SALE)
        sale, errors = read_sale(_Form(line, _DEVICE_SALE), self.home, got_on or date.min)
        self._wrong_fields(line, _DEVICE_SALE, errors)
        return sale

    def _read_lots(self) -> None:
        for lot in self.lines["lots"]:
            if lot.inside and all(device.here for device in lot.inside):
                continue
            self._check_amounts(lot)
            self._read_lot(lot)
            for device in lot.inside:
                if not device.here:
                    self._check_like_lot(device, lot)

    def _read_lot(self, lot: _Line) -> None:
        # The form refuses a lot with one more than this, so the others would only take time.
        devices = lot.inside[: MOST_ROWS + 1]
        places = range(1, len(devices) + 1)
        form = MultiDict(_Form(lot, _LOT, mode="total" if lot.cells["Total price"] else "each"))
        for place, device in zip(places, devices):
            form.update({"row_device": str(place), "row_type": "", "row_model": "", "row_share": device.cells["Price"]})
        known = {place: device.device for place, device in zip(places, devices) if device.is_new}
        values, shares, errors = read_lot(form, self.home, known)
        if len(lot.inside) > MOST_ROWS:
            errors.pop("shares", None)
        self._wrong_fields(lot, _LOT, {name: text for name, text in errors.items() if "-" not in name})
        for name, text in errors.items():
            field, _, place = name.partition("-")
            if place and not devices[int(place)].here:
                self._wrong(devices[int(place)], _LOT_ROW[field], text)
        # These two are for new devices, and here all of them are known.
        lot.values = {name: value for name, value in values.items() if name not in ("status", "got_on")}
        for device, share in zip(devices, shares):
            if device.device:
                device.device.price_cents = share.price_cents

    def _check_like_lot(self, device: _Line, lot: _Line) -> None:
        """A device has the currency, the rate and the date of its lot. Its own columns can only repeat them."""
        currency = lot.code("Currency")
        rate = RATE_ONE if currency == self.home else _rate_of(lot.cells["Rate"])
        for column, same, own in (
            ("Currency", currency, device.code("Currency")),
            ("Rate", rate, _rate_of(device.cells["Rate"])),
            ("Bought on", lot.cells["Bought on"], device.cells["Bought on"]),
        ):
            if same and device.cells[column] and own != same:
                self._wrong(device, column, NOT_LIKE_LOT)

    def _read_costs(self) -> None:
        for line in self.lines["costs"]:
            if self._skip_with(line, line.cells["Kind"]):
                continue
            self._check_amounts(line)
            line.values, errors = read_cost(_Form(line, _COST), self.home)
            self._wrong_fields(line, _COST, errors)
            if line.is_new and not line.owner:
                key = self._cost_key(SimpleNamespace(**line.values))
                self._skip_equal(line, key, self.here["costs"], line.cells["Kind"])

    def _read_parts(self) -> None:
        for part in self.lines["parts"]:
            self._skip_part(part)
            for move in part.inside:
                move.here = part.here
        for move in self.lines["taken_out"]:
            if not move.here:
                self._check_amounts(move)
                device = move.owner and move.owner.device
                price, day, errors = read_take_out(_Form(move, _TAKE_OUT), self.home, device)
                self._wrong_fields(move, _TAKE_OUT, errors)
                move.values = price | {"taken_on": day}
        for part in self.lines["parts"]:
            if part.here:
                continue
            self._check_order(part)
            self._check_amounts(part)
            self._read_part(part)
            if part.is_new and not part.owner and not part.inside:
                key = self._part_key(SimpleNamespace(**part.values | part.more))
                self._skip_equal(part, key, self.here["parts"], part.name)

    def _check_order(self, part: _Line) -> None:
        """Each price comes off one device and goes onto the next, so another order would give another profit."""
        dated = [move for move in part.inside if not move.is_bad]
        for before, move in pairwise(dated):
            if move.values["taken_on"] < before.values["taken_on"]:
                text = f"This is before the date in line {before.number}. {IN_ORDER}"
                self._wrong(move, "Date", text)

    def _skip_part(self, part: _Line) -> None:
        """Skip a part with its devices. If only some of them are here, its price would leave one of those."""
        devices = [line.owner for line in (part, *part.inside) if line.owner]
        known = [device for device in devices if device.here]
        if known and len(known) == len(devices):
            part.here = f"{part.name}. It belongs to {known[0].name}, which is already here."
        elif known:
            self._wrong(part, "Ref", f"This part was also in {known[0].name}, which is already here.")

    def _read_part(self, part: _Line) -> None:
        """What a part is, and where it is now. The form only knows new parts, so it gets the place it started at."""
        state, moves = part.code("State"), part.inside
        where, came_with = {"arrived": "here", "to_order": state, "ordered": state}.get(state, "here"), None
        if state not in PART_STATES:
            where = ""
        elif where == "here" and state != "arrived" and not part.cells["Price"]:
            # Without a price it was inside a device already, unless it never was in one.
            if moves or state in ("installed", "thrown_away"):
                where, came_with = "installed", moves[0].owner if moves else part.owner
        form = _Form(part, _PART, where=where, device="1" if came_with else "")
        values, errors = read_part(form, self.home)
        if moves and not moves[0].owner:
            errors.pop("device", None)  # The line of that move already says that its device is not there.
        self._wrong_fields(part, _PART, errors)
        if where == "installed" and part.cells["Currency"]:
            self._warn(part, NO_PRICE)
        device = part.owner
        if device and device.is_new and state in NOT_IN_YET and device.code("Status") in ("sold", "for_parts"):
            place = "sold" if device.more else "in For parts"
            self._wrong(part, "Device", f"{device.name} is {place}, so no part can be on its way to it.")
        sold, day = self._read_part_sale(part, state)
        typed = Typed(_Form(part, {"buyer_told": "Buyer told"}))
        told = typed.pick("buyer_told", _YES_NO) == "yes"
        self._wrong_fields(part, {"buyer_told": "Buyer told"}, typed.errors)
        # Every part starts on the list, and put_history checks that it can have come from there to here.
        part.values = values | {"state": "to_order", "state_on": day, "device_id": None}
        part.more = {"state": state, "state_on": day, "buyer_told": told, **sold}

    def _read_part_sale(self, part: _Line, state: str) -> tuple[dict, date | None]:
        """The sale of a part, and its date. That is the date of its state for any other one."""
        if state != "sold":
            if part.cells["Sold for"]:
                self._wrong(part, "State", PART_HAS_SALE)
            typed = Typed(_Form(part, {"day": "State date"}))
            day = typed.day("day", "Type the date.")
            self._wrong_fields(part, {"day": "State date"}, typed.errors)
            return dict.fromkeys(SOLD), day
        # The form asks the saved part for its last move.
        moves = [
            SimpleNamespace(taken_on=move.values["taken_on"], device=move.owner.device)
            for move in part.inside
            if not move.is_bad and move.owner.device
        ]
        price, day, errors = read_part_sale(_Form(part, _PART_SALE), self.home, SimpleNamespace(moves=moves))
        self._wrong_fields(part, _PART_SALE, errors)
        return dict(zip(SOLD, (price[name] for name in PRICE))), day

    def _read_checks(self) -> None:
        found = {}
        for line in self.lines["checks"]:
            if self._skip_with(line, line.cells["Item"]):
                continue
            kind = line.owner.code("Type") if line.owner else ""
            item = None
            if kind in TYPES:
                words = {word.casefold(): code for code, word in (CHECKS[kind] | MARKS[kind]).items()}
                item = words.get(line.cells["Item"].casefold())
                if item is None:
                    self._wrong(line, "Item", f"The checklist of a {TYPES[kind].lower()} has no such item.")
                elif found.setdefault((line.owner, item), line) is not line:
                    self._wrong(line, "Item", f"Line {found[line.owner, item].number} has this item too.")
            result, form = line.code("Result"), _Form(line, _CHECK)
            if result not in RESULT_WORDS:
                self._wrong(line, "Result", _result_text(item))
            typed = Typed(form)
            values = {"item": item, "result": result, "note": typed.text("note"), "day": None}
            if result != "not_tested":
                values["day"] = typed.day("date", "Type the date.")
            self._wrong_fields(line, _CHECK, typed.errors)
            self._check_skipped(line, form, _CHECK, "Type the date.")
            line.values = values

    # Numbers

    def _keep_numbers(self) -> None:
        """Keep every number of the file first, so that a new number never takes one of them."""
        last = dict(self.db.execute(select(NumberDay.day, NumberDay.last)).all())
        found = {}
        for line in self.lines["devices"]:
            number = line.cells["Number"]
            if not number or line.here:
                continue
            if number in self.numbers:
                name = self.numbers[number].name
                self._wrong(line, "Number", f"The number {number} belongs to {name} already. {EMPTY_NUMBER}")
            elif found.setdefault(number, line) is not line:
                text = f"Line {found[number].number} has this number too. {EMPTY_NUMBER}"
                self._wrong(line, "Number", text)
            else:
                self._keep_number(line, number, last)

    def _keep_number(self, line: _Line, number: str, last: dict[date, int]) -> None:
        try:
            keep_number(self.db, number)
        except ValueError:
            self._wrong(line, "Number", NOT_A_NUMBER)
            return
        day, counter = number.split("-")
        if int(counter) <= last.get(datetime.strptime(day, "%Y%m%d").date(), 0):
            self._wrong(line, "Number", f"The number {number} was used before. {EMPTY_NUMBER}")

    # Saving

    def _pass_on_mistakes(self) -> None:
        """A line that needs one with a mistake cannot be added either, but it has no mistake of its own."""
        for lot in self.lines["lots"]:
            lot.is_bad = lot.is_bad or any(device.is_bad for device in lot.inside)
            for device in lot.inside:
                device.is_bad = device.is_bad or lot.is_bad
        for table in ("costs", "taken_out", "parts", "checks"):
            for line in self.lines[table]:
                needed = (line.owner, *line.inside)
                line.is_bad = line.is_bad or any(other.is_bad for other in needed if other)

    def _save(self) -> None:
        """Save what has no mistake, in the order of the app: a sale comes last, because nothing changes after it."""
        for line in self._new("devices"):
            self._save_device(line)
        for lot in self._new("lots"):
            devices = [LotDevice(device.row.id, device.device.price_cents) for device in lot.inside]
            # There are no new devices in it, which would need a status and a date.
            lot.row = new_lot(self.db, lot.values, devices, "", None, self._key(lot))
            self._note_rate(lot.values, PRICE[1:])
        for line in self._new("costs"):
            owner = {f"{line.owner.table[:-1]}_id": line.owner.row.id} if line.owner else {}
            new_cost(self.db, line.values, self._key(line), **owner)
            self._note_rate(line.values, PRICE[1:])
        for part in self._new("parts"):
            self._save_part(part)
        for line in self._new("checks"):
            item, result, note, day = (line.values[name] for name in ("item", "result", "note", "day"))
            try:
                put_check(self.db, line.owner.row, item, result, note, day)
            except CheckDoesNotFit:
                self._wrong(line, "Result", _result_text(item))
        for line in self._new("devices"):
            if line.device.status == "for_parts":
                put_in_pile(line.row)
        for line in self._new("devices"):
            if line.more:
                self._save_sale(line)

    def _key(self, line: _Line) -> str:
        return f"{self.prefix}{line.table}-{line.number}"

    def _save_device(self, line: _Line) -> None:
        number = line.cells["Number"] or None
        line.row = new_device(self.db, line.values, self._key(line), number)
        if number and line.device.status in NOT_HERE_YET:
            line.row.status = line.device.status  # It went back on its way, and keeps its number and its date.
        for names in (PRICE[1:], EXPECTED_COLUMNS[1:]):
            self._note_rate(line.values, names)

    def _save_part(self, part: _Line) -> None:
        row = new_part(self.db, part.values, self._key(part))
        moves = [move.values | {"device_id": move.owner.row.id} for move in part.inside]
        try:
            put_history(self.db, row, moves, part.more | {"device_id": part.owner.row.id if part.owner else None})
        except PartDoesNotFit:
            self._wrong(part, "State", NO_FIT)
            return
        for values in (part.values, *moves):
            self._note_rate(values, PRICE[1:])
        self._note_rate(part.more, SOLD[1:])

    def _save_sale(self, line: _Line) -> None:
        try:
            put_sale(line.row, line.more)
        except SaleDoesNotFit:
            # The form made sure of the dates, so only the price can be missing. Without this, the next save would
            # still have the sale in it, and the database would refuse that.
            self.db.expire(line.row)
            self._wrong(line, "Price", NEEDS_PRICE)
            return
        self._note_rate(line.more, SALE_COLUMNS[1:3])

    def _note_rate(self, values: dict, names: tuple[str, ...]) -> None:
        """Keep a rate for the plan, such as "1 EUR = 61.5 MKD"."""
        currency, rate = (values.get(name) for name in names)
        if currency and currency != self.home:
            first, second = rate_pair(currency, self.home)
            self.rates[f"1 {first} = {rate_text(rate)} {second}"] = None

    # The plan

    def _fingerprint(self) -> str:
        """The same as long as nothing with an amount has changed here. The checklist can go on in the meantime."""
        tables = tables_of(self.db, self.home)
        return repr([lines for table, lines in tables.items() if table != "checks"])

    def _plan(self, before: str) -> Plan:
        cost, profit = _sums(self.db, self.prefix)
        added = _added(self.db, self.prefix)
        skipped = [
            Skipped(table, line.number, line.here) for table, lines in self.lines.items() for line in lines if line.here
        ]
        tables = list(TABLES)
        columns = {table: [column.name for column in TABLES[table]] for table in tables}
        warnings = sorted(self.warnings, key=lambda one: (tables.index(one.table), one.line))
        mistakes = sorted(
            self.mistakes.values(),
            key=lambda one: (tables.index(one.table), one.line, columns[one.table].index(one.column)),
        )
        shown = added, skipped, warnings, mistakes, cost, profit, list(self.rates)
        # Also the lines themselves, because no sum has the amount of a general cost or a part in stock.
        seen = self.home, before, shown, self.upload.tables
        state = hashlib.sha256(repr(seen).encode()).hexdigest()
        return Plan(*shown, state)


def _currencies(table: str) -> list[tuple[str, str]]:
    """The columns of every currency and its rate."""
    names = [column.name for column in TABLES[table]]
    return [(names[place - 1], name) for place, name in enumerate(names) if name.endswith(("Rate", "rate"))]


def _rate_of(cell: str) -> int | None:
    """The rate in this cell, or None if it has none that can be read."""
    try:
        return read_rate(cell)
    except ValueError:
        return None


def _serial_key(text: str) -> str:
    """The same for every way to type a serial number or IMEI. Empty without a digit, such as "N/A"."""
    plain = "".join(text.split()).casefold()
    digits = re.sub("[-/]", "", plain)
    if _is_imei(digits):
        return digits
    return plain if any(sign.isdigit() for sign in plain) else ""


def _is_imei(key: str) -> bool:
    return bool(re.fullmatch("[0-9]{15}", key))


def _serial_word(key: str) -> str:
    return "IMEI" if _is_imei(key) else "serial number"


def _result_text(item: str | None) -> str:
    return MARK_RESULTS if any(item in items for items in MARKS.values()) else TEST_RESULTS
