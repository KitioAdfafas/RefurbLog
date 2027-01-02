"""Makes the CSV files of an export, and the empty ones to fill in.

Nothing from the settings is in them except the home currency, because the saved rates mean nothing without it.
"""

import csv
from collections.abc import Iterable
from datetime import date
from io import StringIO
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from refurblog.csv_tables import TABLES, Column, safe_text
from refurblog.device_store import every_device, every_part
from refurblog.models import (
    CHECKS,
    CONDITIONS,
    COST_KINDS,
    DRIVE_TYPES,
    HEALTHS,
    MARKS,
    PART_KINDS,
    PART_STATES,
    RESULTS,
    STATUSES,
    TYPES,
    Check,
    Cost,
    Device,
    Lot,
    Part,
    PartMove,
)
from refurblog.money import RATE_ONE, rate_text
from refurblog.sums import DeviceSums, LotSums, device_sums, lot_sums, part_list

# A checkmark is only ever done, so the lists of the app have no word for it.
RESULT_WORDS = RESULTS | {"done": "Done"}

Line = dict[str, str]
Tables = dict[str, list[Line]]


def tables_of(db: Session, home: str) -> Tables:
    """Every line of every file, as texts with a decimal point and ordered by id.

    It only reads, and an import calls it in the middle of its own change. So the caller ends the read, and does
    that before write_export, because nobody can save while it is open.
    """
    parts = every_part(db)
    devices = every_device(db, parts)[::-1]
    lots = db.scalars(select(Lot).order_by(Lot.id)).all()
    costs = db.scalars(select(Cost).order_by(Cost.id)).all()
    checks = db.scalars(select(Check).order_by(Check.id)).all()
    moves = sorted((move for part in parts for move in part.moves), key=lambda move: move.id)
    sums = device_sums(devices, home)
    by_id = {device.id: device for device in devices}
    lot_names = {lot.id: lot.name for lot in lots}
    tables = {
        "lots": [_lot_line(lot, lot_sums(lot, home), home) for lot in lots],
        "devices": [_device_line(device, sums[device.id], home) for device in devices],
        "costs": [_cost_line(cost, by_id, lot_names, home) for cost in costs],
        "parts": [_part_line(part, worth, home) for part, worth in part_list(parts, PART_STATES, home).rows],
        "taken_out": [_move_line(move, home) for move in moves],
        "checks": [line for check in checks if (line := _check_line(check, by_id[check.device_id]))],
    }
    return {
        table: [{column.name: line[column.name] for column in TABLES[table]} for line in lines]
        for table, lines in tables.items()
    }


def write_export(tables: Tables, target: BinaryIO, comma: bool) -> None:
    """Write the ZIP with one file for each table. With `comma`, 12.50 is written as 12,50."""
    with ZipFile(target, "w", ZIP_DEFLATED) as zipped:
        for table, lines in tables.items():
            zipped.writestr(f"{table}.csv", _file(table, lines, comma))


def write_templates(target: BinaryIO, comma: bool) -> None:
    """Write the same ZIP, where every file only has the names of its columns."""
    write_export({table: [] for table in TABLES}, target, comma)


def device_template(comma: bool) -> bytes:
    """The file for a list of devices, with only the names of its columns."""
    return _file("devices", [], comma)


def _file(table: str, lines: Iterable[Line], comma: bool) -> bytes:
    """One CSV file. The mark at its start tells a spreadsheet that it is UTF-8."""
    columns, text = TABLES[table], StringIO(newline="")
    writer = csv.writer(text, delimiter=";" if comma else ",")
    writer.writerow(column.name for column in columns)
    writer.writerows([_cell(column, line[column.name], comma) for column in columns] for line in lines)
    return text.getvalue().encode("utf-8-sig")


def _cell(column: Column, text: str, comma: bool) -> str:
    """A text as a spreadsheet needs it. Amounts are made here and never typed, so a loss can start with a minus."""
    if column.kind in ("amount", "rate"):
        return text.replace(".", ",") if comma else text
    return safe_text(text, serial=column.kind == "serial")


def _lot_line(lot: Lot, sums: LotSums, home: str) -> Line:
    return {
        "Ref": _ref("L", lot.id),
        "Name": lot.name,
        "Bought from": lot.bought_from,
        "Bought on": _day(lot.bought_on),
        "Total price": _amount(lot.total_cents),
        "Currency": lot.currency,
        "Rate": _rate(lot.currency, lot.rate, home),
        "Home currency": home,
        "Note": lot.note,
        "Cost": _amount(None if sums.price is None and not sums.paid else sums.paid),
        "Profit": _amount(sums.profit if sums.sold or sums.sold_parts else None),
    }


def _device_line(device: Device, sums: DeviceSums, home: str) -> Line:
    bought = device.lot or device  # In a lot, the currency, the rate and the date are those of the lot.
    return {
        "Ref": _ref("D", device.id),
        "Number": device.number or "",
        "Type": TYPES[device.type],
        "Brand": device.brand,
        "Model": device.model,
        "Serial number or IMEI": device.serial,
        "Status": STATUSES[device.status],
        "Got on": _day(device.got_on),
        "Condition": CONDITIONS[device.condition],
        "Grade": device.grade or "",
        "CPU": device.cpu,
        "RAM GB": _whole(device.ram_gb),
        "Drive type": DRIVE_TYPES[device.drive_type] if device.drive_type else "",
        "Drive GB": _whole(device.drive_gb),
        "Charger": _yes_no(device.charger),
        "Battery health": _whole(device.battery_health),
        "Battery now": _whole(device.battery_percent),
        "Battery date": _day(device.battery_on),
        "Reminders": _yes_no(device.remind),
        "Lot": _ref("L", device.lot_id),
        "Price": _amount(device.price_cents),
        "Currency": bought.currency or "",
        "Rate": _rate(bought.currency, bought.rate, home),
        "Bought on": _day(bought.bought_on),
        "Expected price": _amount(device.expected_cents),
        "Expected currency": device.expected_currency or "",
        "Expected rate": _rate(device.expected_currency, device.expected_rate, home),
        **_sale(device, home),
        "Sold on": _day(device.sold_on),
        "Home currency": home,
        "Note": device.note,
        "Lot name": device.lot.name if device.lot else "",
        # Without a price this is what was spent so far, and without a line nothing is known.
        "Cost": _amount(sums.cost if sums.lines else None),
        "Profit": _amount(sums.profit),
    }


def _cost_line(cost: Cost, devices: dict[int, Device], lot_names: dict[int, str], home: str) -> Line:
    if cost.device_id is not None:
        owner, name = _ref("D", cost.device_id), devices[cost.device_id].name
    else:
        owner, name = _ref("L", cost.lot_id), lot_names.get(cost.lot_id, "")
    return {
        "For": owner,
        "Kind": COST_KINDS[cost.kind],
        "Amount": _amount(cost.amount_cents),
        "Currency": cost.currency,
        "Rate": _rate(cost.currency, cost.rate, home),
        "Date": _day(cost.spent_on),
        "Home currency": home,
        "Note": cost.note,
        "For name": name,
    }


def _part_line(part: Part, worth: int | None, home: str) -> Line:
    return {
        "Ref": _ref("P", part.id),
        "Name": part.name,
        "Kind": PART_KINDS[part.kind],
        "Health": HEALTHS[part.health],
        "State": PART_STATES[part.state],
        "State date": _day(part.state_on),
        "Device": _ref("D", part.device_id),
        "Buyer told": _yes_no(part.buyer_told),
        **_price(part, home),
        "Shop link": part.shop_url,
        **_sale(part, home),
        "Home currency": home,
        "Device name": part.device.name if part.device else "",
        "Worth now": _amount(worth),
    }


def _move_line(move: PartMove, home: str) -> Line:
    return {
        "Part": _ref("P", move.part_id),
        "Device": _ref("D", move.device_id),
        **_price(move, home),
        "Date": _day(move.taken_on),
        "Home currency": home,
    }


def _check_line(check: Check, device: Device) -> Line | None:
    """None for an item that the type of the device does not have any more."""
    items = CHECKS[device.type] | MARKS[device.type]
    if check.item not in items:
        return None
    return {
        "Device": _ref("D", device.id),
        "Item": items[check.item],
        "Result": RESULT_WORDS[check.result],
        "Date": _day(check.checked_on),
        "Note": check.note,
    }


def _price(row: Part | PartMove, home: str) -> Line:
    return {
        "Price": _amount(row.price_cents),
        "Currency": row.currency or "",
        "Rate": _rate(row.currency, row.rate, home),
    }


def _sale(row: Device | Part, home: str) -> Line:
    return {
        "Sold for": _amount(row.sold_cents),
        "Sold currency": row.sold_currency or "",
        "Sold rate": _rate(row.sold_currency, row.sold_rate, home),
    }


def _ref(letter: str, row_id: int | None) -> str:
    return "" if row_id is None else f"{letter}{row_id}"


def _amount(cents: int | None) -> str:
    """An amount such as "7380.00". money_text is for people: it has a sign for thousands and can have no decimals."""
    if cents is None:
        return ""
    whole, part = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole}.{part:02}"


def _rate(currency: str | None, rate: int | None, home: str) -> str:
    """The rate as it is typed. The one that is saved for the home currency is never used, so it is 1 here."""
    if currency is None:
        return ""
    return rate_text(RATE_ONE if currency == home else rate)


def _day(day: date | None) -> str:
    return day.isoformat() if day else ""


def _whole(number: int | None) -> str:
    return "" if number is None else str(number)


def _yes_no(value: bool | None) -> str:
    return "" if value is None else "Yes" if value else "No"
