import csv
import os
from datetime import date
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
from conftest import PASSWORD, add_cost, add_device, add_lot, add_part, edit, read_form, submit
from sqlalchemy import event, select, text
from test_cost_store import spend
from test_lot_store import add, add_single, new_rows
from test_part_store import DAY, LATER, new_part, price, put, stocked, take
from test_sums import example, expect, find, sell, sell_one

from refurblog.check_store import set_note, set_result
from refurblog.csv_export import device_template, tables_of, write_export, write_templates
from refurblog.csv_tables import TABLES, plain_text
from refurblog.database import get_db, get_settings
from refurblog.device_store import move_to_for_parts
from refurblog.models import Cost, Device, Lot, Part, PartMove
from refurblog.part_store import change_part, part_state, sell_part, take_out

DELL = (
    'D1,20261224-01,Laptop,Dell,"Dell 14""",DEMO-0001,Sold,2026-12-24,Working,B,i5-1135G7,16,SSD,240,No,78,,,Yes,L1,'
    "30.00,EUR,1,2026-12-24,120.00,EUR,1,120.00,EUR,1,2026-12-29,EUR,"
    '"Hinge is loose, still works",Lot of 4 laptops,50.00,70.00'
)
# Every line of the other files for the app of two_laptops.
OTHER_LINES = {
    "lots": ['L1,Two laptops,Market,2026-12-20,7380.00,MKD,61.5,EUR,"Paid in cash, no receipt",190.00,80.00'],
    "costs": ["L1,Customs,1230.00,MKD,61.5,2026-12-21,EUR,At the border,Two laptops"],
    "parts": [
        "P1,SSD,Drive,Good,Sold,2026-12-28,,No,2460.00,MKD,61.5,https://shop.com/ssd,50.00,USD,1.25,EUR,,30.00",
        "P2,Glass,Screen,Weak,Installed,2026-12-27,D2,Yes,10.00,EUR,1,,,,,EUR,Laptop 2,10.00",
    ],
    "taken_out": ["P1,D1,1845.00,MKD,61.5,2026-12-27,EUR"],
    "checks": ["D1,USB ports,Fail,2026-12-27,One is loose"],
}
FORMULAS = ('=HYPERLINK("http://example.com";"Click")', "+1+1", "-1+1", "@SUM(1)", "'=1+1")


def files_of(db, comma=False, home="EUR"):
    """The text of every file in the ZIP, by its name."""
    target = BytesIO()
    write_export(tables_of(db, home), target, comma)
    return unpacked(target)


def unpacked(target):
    with ZipFile(target) as zipped:
        assert zipped.testzip() is None
        files = {name: zipped.read(name) for name in zipped.namelist()}
    for content in files.values():
        assert content.startswith(b"\xef\xbb\xbf") and content.endswith(b"\r\n")
    return {name: content.decode("utf-8-sig") for name, content in files.items()}


def cells_of(file, comma=False):
    """Every line of a file the way csv reads it, the names of the columns first."""
    return list(csv.reader(StringIO(file, newline=""), delimiter=";" if comma else ",", strict=True))


def lines_of(db, table, home="EUR"):
    return tables_of(db, home)[table]


def line_of(lines, **values):
    """The only line with these values. A _ stands for a space in the name of a column."""
    wanted = {name.replace("_", " "): value for name, value in values.items()}
    [line] = [line for line in lines if wanted.items() <= line.items()]
    return line


def pick(line, *names):
    return tuple(line[name] for name in names)


def example_with_parts(db):
    """The lot of 4 laptops, with two parts out of the Acer and three sales."""
    lot = example(db)
    dell, aspire, acer = (find(lot, name) for name in ("Dell", "Aspire", "Acer"))
    assert move_to_for_parts(db, acer.id)
    assert take(db, new_part(db, device=acer, name="SSD"), 1500, to=dell)
    assert take(db, new_part(db, device=acer, name="RAM", kind="ram"), 1000, to=aspire)
    expect(db, dell, 12000)
    sell(db, lot, {"Dell": 12000, "Aspire": 10000, "Latitude": 7000}, day=date(2026, 12, 29))
    return lot


def two_laptops(db):
    """A lot for 120 EUR with 20 EUR customs. An SSD for 40 went into the first laptop, and out of it for 30.

    Then the SSD was sold for 40 and the laptop for 150. The second one got a screen for 10.
    """
    mkd = {"currency": "MKD", "rate": 61_500_000}
    lot = add(db, 369000, 369000, total_cents=738000, name="Two laptops", bought_from="Market",
              note="Paid in cash, no receipt", **mkd)
    first, second = lot.devices
    spend(db, 123000, lot_id=lot.id, kind="customs", spent_on=date(2026, 12, 21), note="At the border", **mkd)
    ssd = new_part(db, "in_stock", shop_url="https://shop.com/ssd", **price(246000, "MKD"))
    glass = new_part(db, "in_stock", cents=1000, name="Glass", kind="screen", health="weak")
    assert put(db, ssd, first) and put(db, glass, second)
    assert change_part(db, glass.id, {"buyer_told": True}, part_state(glass))
    assert take_out(db, ssd.id, price(184500, "MKD"), DAY, part_state(ssd))
    assert sell_part(db, ssd.id, price(5000, "USD", 1_250_000), LATER, part_state(ssd))
    assert set_result(db, first.id, "usb", "fail", DAY) and set_note(db, first.id, "usb", "One is loose")
    sell_one(db, first, 15000)


# The files


def test_six_files_with_the_right_columns(full):
    with full.app_context():
        files = files_of(get_db())
        tables = tables_of(get_db(), "EUR")
    assert sorted(files) == ["checks.csv", "costs.csv", "devices.csv", "lots.csv", "parts.csv", "taken_out.csv"]
    for table, columns in TABLES.items():
        first, *others = cells_of(files[f"{table}.csv"])
        names = [column.name for column in columns]
        assert first == names
        assert tables[table] and all(list(line) == names for line in tables[table])
        assert [[plain_text(cell) for cell in line] for line in others] == [
            list(line.values()) for line in tables[table]
        ]


def test_line_of_the_example(db):
    lot = example_with_parts(db)
    lot.name, lot.bought_on = "Lot of 4 laptops", date(2026, 12, 24)
    for name, value in {
        "brand": "Dell", "serial": "DEMO-0001", "condition": "working", "grade": "B", "cpu": "i5-1135G7", "ram_gb": 16,
        "drive_type": "ssd", "drive_gb": 240, "charger": False, "battery_health": 78,
        "note": "Hinge is loose, still works",
    }.items():
        setattr(find(lot, "Dell"), name, value)
    db.commit()
    assert files_of(db)["devices.csv"].split("\r\n")[1] == DELL


@pytest.mark.parametrize("table", OTHER_LINES)
def test_whole_lines_of_the_other_files(db, table):
    two_laptops(db)
    assert files_of(db)[f"{table}.csv"].split("\r\n")[1:-1] == OTHER_LINES[table]


def test_example_lot(db):
    example_with_parts(db)
    devices = lines_of(db, "devices")
    assert [pick(line, "Model", "Status", "Cost", "Profit") for line in devices] == [
        ('Dell 14"', "Sold", "50.00", "70.00"),
        ('Aspire 3 17"', "Sold", "45.00", "55.00"),
        ("Latitude E5430", "Sold", "35.00", "35.00"),
        ("Old Acer", "For parts", "10.00", ""),
    ]
    [lot] = lines_of(db, "lots")
    assert pick(lot, "Ref", "Total price", "Currency", "Rate", "Cost", "Profit") == (
        "L1", "120.00", "EUR", "1", "140.00", "160.00"
    )


def test_lines_of_the_other_files(full):
    with full.app_context():
        tables = tables_of(get_db(), "EUR")
    lot = line_of(tables["lots"], Ref="L2")
    assert pick(lot, "Name", "Bought from", "Bought on", "Total price", "Currency", "Rate", "Home currency") == (
        "Phones", "Market", "2026-12-25", "", "MKD", "61.5", "EUR"
    )
    assert lot["Profit"] == ""  # Nothing of it is sold.
    assert [pick(line, "For", "For name", "Kind", "Amount", "Currency", "Rate") for line in tables["costs"]] == [
        ("L1", "December laptops", "Shipping", "20.01", "EUR", "1"),
        ("L2", "Phones", "Shipping", "20.01", "USD", "1.08"),
        ("D1", 'Dell 14"', "Shipping", "20.01", "MKD", "61.5"),
        ("D17", "Sold in EUR", "Shipping", "20.01", "EUR", "1"),
        ("", "", tables["costs"][-1]["Kind"], "20.01", "EUR", "1"),
    ]
    part = line_of(tables["parts"], Name="Moved, installed")
    assert pick(part, "Kind", "Health", "State", "Device", "Device name", "Buyer told", "Price", "Worth now") == (
        "RAM", "Good", "Installed", "D4", "Old Acer", "No", "", "12.34"
    )
    sold = line_of(tables["parts"], Name="Moved, sold")
    assert pick(sold, "State", "Device", "Sold for", "Sold currency", "Sold rate") == (
        "Sold", "", "10.00", "USD", "1.08"
    )
    to_order = line_of(tables["parts"], Name="To order for stock")
    assert pick(to_order, "State", "Shop link", "Price", "Currency", "Worth now") == (
        "To order", "https://shop.com/battery", "", "", ""
    )
    moves = [line for line in tables["taken_out"] if line["Part"] == sold["Ref"]]
    assert [pick(line, "Device", "Price", "Currency", "Rate") for line in moves] == [
        ("D2", "922.50", "MKD", "61.5"), ("D3", "12.34", "EUR", "1")
    ]
    assert {pick(line, "Device", "Item", "Result", "Note") for line in tables["checks"]} == {
        ("D1", "Powers on", "Pass", ""),
        ("D1", "Screen", "Fail", "One is loose"),
        ("D1", "USB ports", "Not tested", "One is loose"),
        ("D1", "Vents cleaned", "Done", ""),
        ("D5", "IMEI check", "Pass", ""),
    }
    assert line_of(tables["checks"], Item="USB ports")["Date"] == ""


def test_battery_reminder_and_number(full):
    with full.app_context():
        devices = lines_of(get_db(), "devices")
        put_away = get_db().get(Device, 1).battery_on
    first = line_of(devices, Ref="D1")
    assert pick(first, "Battery now", "Battery date", "Reminders") == ("55", put_away.isoformat(), "Yes")
    assert line_of(devices, Ref="D4")["Reminders"] == "No"
    on_the_way = line_of(devices, Model="Single on_the_way")
    assert pick(on_the_way, "Number", "Got on", "Status") == ("", "", "On the way")


# Amounts


def test_amounts_keep_currency_and_rate(full):
    with full.app_context():
        tables = tables_of(get_db(), "EUR")
    sold = line_of(tables["devices"], Model="Sold in MKD")
    assert pick(sold, "Price", "Currency", "Rate") == ("30.00", "MKD", "61.5")
    assert pick(sold, "Sold for", "Sold currency", "Sold rate") == ("7380.00", "MKD", "61.5")
    assert pick(sold, "Cost", "Profit", "Home currency") == ("0.49", "119.51", "EUR")
    assert line_of(tables["costs"], For="D17")["Rate"] == "1"
    share = line_of(tables["devices"], Model="iPhone 11")
    assert pick(share, "Lot", "Price", "Currency", "Rate", "Bought on") == (
        "L2", "1845.00", "MKD", "61.5", "2026-12-25"
    )


def test_cost_and_profit(full):
    with full.app_context():
        tables = tables_of(get_db(), "EUR")
    sums = {line["Ref"]: pick(line, "Cost", "Profit") for line in (*tables["devices"], *tables["lots"])}
    expected = {
        "D1": ("58.48", ""),  # share 30 + shipping 5 + its own cost 0.33 + a drive 23.15
        "D2": ("-25.00", "145.00"),  # 30 + 5, without four parts of 15 each
        "D3": ("67.97", ""),  # 30 + 5 + 9.99 for a part that is not in it yet + 4 times 15 in and 12.34 out
        #                       + 12.34 for the one that was thrown away
        "D4": ("47.35", ""),  # 30 + 5.01 + a part for 12.34
        "D11": ("30.86", ""),  # Its expected price gives no profit.
        "L1": ("173.48", "141.92"),  # 120 + 20.01 + 0.33 + 23.15 + 9.99, and 145 minus 3.08 for the sold part
        "L2": ("63.53", ""),  # 30 + 15 + shipping 18.53
    }
    assert {ref: sums[ref] for ref in expected} == expected


def test_profit_of_a_lot_with_only_a_part_sold(db):
    lot = example(db)
    part = stocked(db, find(lot, "Acer"))
    assert sell_part(db, part.id, price(2000), LATER, part_state(part))
    assert pick(lines_of(db, "lots")[0], "Cost", "Profit") == ("140.00", "5.00")
    assert {line["Profit"] for line in lines_of(db, "devices")} == {""}


def test_lots_without_a_price(db):
    add(db, devices=new_rows(None, None), total_cents=None)
    spend(db, 500, lot_id=add(db, devices=new_rows(None, None), total_cents=None).id)
    add(db, 0, 0, total_cents=0)
    assert [pick(line, "Total price", "Cost", "Profit") for line in lines_of(db, "lots")] == [
        ("", "", ""), ("", "5.00", ""), ("0.00", "0.00", "")
    ]


def test_part_for_nothing(db):
    part = new_part(db, "in_stock", cents=0)
    assert put(db, part, add_single(db)) and take(db, part, 0)
    names = "Price", "Currency", "Rate"
    assert pick(lines_of(db, "parts")[0], *names, "Worth now") == ("0.00", "EUR", "1", "0.00")
    assert pick(lines_of(db, "taken_out")[0], *names) == ("0.00", "EUR", "1")


def test_old_rate_of_the_home_currency_is_not_written(db):
    # It is saved with the amount, but no sum uses it.
    add_single(db, price_cents=3500, currency="EUR", rate=61_500_000)
    assert lines_of(db, "devices")[0]["Rate"] == "1"
    assert pick(lines_of(db, "devices", home="MKD")[0], "Rate", "Cost") == ("61.5", "2152.50")


def test_unknown_price_is_empty_and_zero_is_not(db):
    unknown, free, spent = add_single(db), add_single(db, price_cents=0, currency="EUR", rate=1_000_000), add_single(db)
    spend(db, 500, device_id=spent.id)
    sell_one(db, free, 0)
    names = "Price", "Currency", "Rate", "Cost", "Profit"
    assert [pick(line, *names) for line in lines_of(db, "devices")] == [
        ("", "", "", "", ""), ("0.00", "EUR", "1", "0.00", "0.00"), ("", "", "", "5.00", "")
    ]


@pytest.mark.parametrize(("comma", "loss"), [(False, "-15.05"), (True, "-15,05")])
def test_loss_stays_a_number(db, comma, loss):
    sell_one(db, add_single(db, price_cents=3505, currency="EUR", rate=1_000_000), 2000)
    names, line = cells_of(files_of(db, comma)["devices.csv"], comma)
    assert line[names.index("Profit")] == loss


def test_decimal_comma(full):
    with full.app_context():
        db = get_db()
        db.get(Device, 18).note = "Paid 12.50; maybe 13.50"
        db.commit()
        point, comma = files_of(db), files_of(db, comma=True)
    names, *lines = cells_of(comma["devices.csv"], comma=True)
    sold = dict(zip(names, lines[17]))
    assert pick(sold, "Sold for", "Sold rate", "Cost") == ("7380,00", "61,5", "0,49")
    assert sold["Note"] == "Paid 12.50; maybe 13.50"
    for table, columns in TABLES.items():
        numbers = [column.kind in ("amount", "rate") for column in columns]
        as_point = [
            [cell.replace(",", ".") if is_number else cell for cell, is_number in zip(line, numbers)]
            for line in cells_of(comma[f"{table}.csv"], comma=True)
        ]
        assert as_point == cells_of(point[f"{table}.csv"])


# Texts


@pytest.mark.parametrize("comma", [False, True])
def test_texts_for_a_spreadsheet(db, comma):
    note = 'Кирилица, "quotes"; and more\nand a second line'
    add_single(db, note=note, serial="00123")
    file = files_of(db, comma)["devices.csv"]
    names, line = cells_of(file, comma)
    found = dict(zip(names, line))
    assert found["Note"] == note and found["Serial number or IMEI"] == "'00123"
    assert file.count("\r\n") == 2  # The line break inside the note is a single \n.
    assert pick(lines_of(db, "devices")[0], "Note", "Serial number or IMEI") == (note, "00123")


@pytest.mark.parametrize("formula", FORMULAS)
@pytest.mark.parametrize("field", ["brand", "model", "serial", "cpu", "note", "lot name", "part name", "check note"])
def test_no_cell_starts_a_formula(app, owner, field, formula):
    device = {field: formula} if field in ("brand", "model", "serial", "cpu", "note") else {}
    assert add_device(owner, **device).status_code == 302
    assert add_lot(owner, **{"name": formula} if field == "lot name" else {}).status_code == 302
    part = {"name": formula} if field == "part name" else {}
    assert add_part(owner, where="installed", device="1", **part).status_code == 302
    for address in ("/devices/1", "/lots/1"):
        assert add_cost(owner, address, **{"note": formula} if field == "note" else {}).status_code == 302
    note = formula if field == "check note" else "Fine"
    submit(owner, "/devices/1", to="/devices/1/checks/usb/note", note=note)
    with app.app_context():
        files, tables = files_of(get_db()), tables_of(get_db(), "EUR")
    cells = [cell for file in files.values() for line in cells_of(file) for cell in line]
    assert f"'{formula}" in cells and formula not in cells
    assert not [cell for cell in cells if cell.startswith(("=", "+", "-", "@"))]
    assert formula in [value for lines in tables.values() for line in lines for value in line.values()]


def test_no_secrets(full, mail_server, tmp_path):
    with full.app_context():
        db = get_db()
        settings = get_settings()
        settings.backup_folder = str(tmp_path / "my-backups")
        db.commit()
        secret = [PASSWORD, settings.password_hash, settings.login_key, settings.backup_folder, full.secret_key]
        secret += [value for name, value in os.environ.items() if name.startswith("REFURBLOG_")]
        everything = "\n".join(text for file in files_of(db).items() for text in file)
    assert len(secret) >= 9 and all(secret)
    assert not [value for value in secret if value in everything]
    assert "settings" not in everything.casefold()


# Which lines, and in which order


def test_order(client, full):
    # The newest move is of an older part, and the newest cost has the oldest date.
    address = "/parts/7/take-out"
    assert client.post(address, data=read_form(client, address) | {"price": "5", "device": ""}).status_code == 302
    assert add_cost(client, "/lots/1", price="7", spent_on="2026-01-01").status_code == 302
    with full.app_context():
        db = get_db()
        tables = tables_of(db, "EUR")
        for table, model, letter in (("devices", Device, "D"), ("lots", Lot, "L"), ("parts", Part, "P")):
            ids = db.scalars(select(model.id).order_by(model.id))
            assert [line["Ref"] for line in tables[table]] == [f"{letter}{row_id}" for row_id in ids]
        moves = db.execute(select(PartMove.part_id, PartMove.device_id).order_by(PartMove.id)).all()
        days = db.scalars(select(Cost.spent_on).order_by(Cost.id)).all()
    assert [pick(line, "Part", "Device") for line in tables["taken_out"]] == [(f"P{p}", f"D{d}") for p, d in moves]
    assert tables["taken_out"][-1]["Part"] == "P7"
    assert [line["Date"] for line in tables["costs"]] == [day.isoformat() for day in days]
    assert days[-1] == min(days)


def test_items_of_another_type_are_left_out(app, owner):
    add_device(owner)
    for item in ("powers_on", "keyboard"):
        submit(owner, "/devices/1", to=f"/devices/1/checks/{item}", result="pass")
    submit(owner, "/devices/1", to="/devices/1/marks/vents", done="yes")
    with app.app_context():
        assert [line["Item"] for line in lines_of(get_db(), "checks")] == ["Powers on", "Keyboard", "Vents cleaned"]
    assert edit(owner, 1, type="tablet").status_code == 302
    with app.app_context():
        assert [line["Item"] for line in lines_of(get_db(), "checks")] == ["Powers on"]


def test_empty_app(db):
    files = files_of(db)
    assert {name: cells_of(file) for name, file in files.items()} == {
        f"{table}.csv": [[column.name for column in columns]] for table, columns in TABLES.items()
    }


@pytest.mark.parametrize("comma", [False, True])
def test_templates(tmp_path, comma):
    path = tmp_path / "templates.zip"
    with path.open("wb") as target:
        write_templates(target, comma)
    files = unpacked(path)
    assert {name: cells_of(file, comma) for name, file in files.items()} == {
        f"{table}.csv": [[column.name for column in columns]] for table, columns in TABLES.items()
    }
    assert device_template(comma).decode("utf-8-sig") == files["devices.csv"]


# Reading


def test_few_reads_for_many_devices(db):
    def reads():
        db.expunge_all()
        seen = []
        listen = db.get_bind(), "before_cursor_execute", lambda *args: seen.append(args[2])
        event.listen(*listen)
        tables_of(db, "EUR")
        event.remove(*listen)
        return len(seen)

    example_with_parts(db)
    few = reads()
    for _ in range(3):
        add(db)
        spend(db, 500, device_id=add_single(db).id)
    assert reads() == few <= 10


def test_open_change_stays_open(db):
    # An import reads the tables in the middle of its own change.
    device = add_single(db)
    db.execute(text("UPDATE devices SET model = 'Changed'"))
    db.expire_all()
    assert lines_of(db, "devices")[0]["Model"] == "Changed"
    db.rollback()
    assert device.model == "Single"
