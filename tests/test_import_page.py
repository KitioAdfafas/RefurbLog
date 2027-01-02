"""Export and import in Settings. Every test uses the pages the way a browser does."""

import csv
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from html import unescape
from io import BytesIO, StringIO
from threading import Barrier
from zipfile import ZipFile

import pytest
from conftest import (
    PASSWORD,
    add_device,
    count_devices,
    first_start,
    read_token,
    submit,
    words,
)
from sqlalchemy import select
from test_demo import demo, demo_place, start  # noqa: F401
from test_open_transaction import all_rows

from refurblog import create_app
from refurblog.csv_export import tables_of
from refurblog.csv_file import NO_FILE, NO_LINES, NOT_READABLE, SPREADSHEET, TOO_LARGE
from refurblog.csv_import import save_import
from refurblog.csv_tables import TABLES
from refurblog.database import get_db
from refurblog.device_store import today
from refurblog.models import Cost, Device

IMPORT = "/settings/import"
GONE = "This preview is gone. Choose the file again."
CHANGED = "Something changed in the meantime."
GOT = "2026-12-24"
DEVICE = {"Type": "Laptop", "Model": "Aspire 3", "Status": "Arrived", "Got on": GOT}
MKD = {"Currency": "MKD", "Rate": "61.5", "Home currency": "EUR"}
LOT = {"Ref": "L1", "Name": "Two laptops", "Bought on": GOT, "Total price": "7380.00"} | MKD
SOLD = {"Status": "Sold", "Sold for": "100.00", "Sold currency": "EUR", "Sold on": "2026-12-29"}
COST = {"Kind": "Customs", "Amount": "5.00", "Currency": "EUR", "Date": GOT}


def file_of(table, *lines):
    """A CSV file with these lines. A cell that is not given is empty."""
    text = StringIO(newline="")
    writer = csv.DictWriter(text, [column.name for column in TABLES[table]], restval="", delimiter=";")
    writer.writeheader()
    writer.writerows(lines)
    return f"{table}.csv", text.getvalue().encode()


def two_laptops():
    """A lot of 120 EUR with two laptops. The first one had a cost of 5 and was sold for 100."""
    return (
        file_of("lots", LOT),
        file_of("devices", DEVICE | SOLD | {"Ref": "D1", "Lot": "L1"}, DEVICE | {"Model": "Old Acer", "Lot": "L1"}),
        file_of("costs", COST | {"For": "D1"}),
    )


def send(client, *files):
    """Choose these files in Settings and ask for the preview. Returns the answer."""
    form = {"csrf_token": read_token(client.get("/settings"))}
    chosen = [(BytesIO(content), name) for name, content in files]
    return client.post(IMPORT, data=form | {"files": chosen}, content_type="multipart/form-data")


def upload(client, *files):
    """The address of the preview of these files."""
    answer = send(client, *files)
    assert answer.status_code == 302, words(answer)
    assert re.fullmatch(rf"{IMPORT}/[\w-]{{20,}}", answer.location)
    return answer.location


def confirm_form(client, address):
    """What the Import button sends. There has to be one."""
    form = fields_on(client.get(address), f"{address}/confirm")
    assert form["seen"]
    return form


def fields_on(page, action):
    """The hidden fields of the form with this address, or none at all without such a form."""
    form = re.search(rf'<form[^>]*action="{re.escape(action)}".*?</form>', page.text, re.DOTALL)
    found = re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form[0]) if form else []
    return {name: unescape(value) for name, value in found}


def has_button(page):
    """If this page can import something."""
    return "/confirm" in page.text


def rows(app):
    with app.app_context():
        return all_rows(get_db())


def files_in(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def copies(data_dir, kind="before-import"):
    return sorted((data_dir / "backups").glob(f"{kind}-*.db"))


# Login and export


def test_login_is_needed(app, owner):
    address = upload(owner, file_of("devices", DEVICE))
    before, form = rows(app), confirm_form(owner, address)
    stranger = app.test_client()
    for target in ("/settings/export?numbers=point", f"{IMPORT}/template?numbers=point",
                   f"{IMPORT}/templates?numbers=point", address):
        answer = stranger.get(target)
        assert answer.status_code == 302 and answer.location.startswith("/login")
    for target in (IMPORT, f"{address}/answers", f"{address}/confirm", f"{address}/cancel"):
        answer = stranger.post(target, data=form)
        assert answer.status_code == 302 and answer.location.startswith("/login")
        # Also with the login, a form from somewhere else does nothing.
        assert owner.post(target, data={"seen": form["seen"]}).status_code == 400
    assert rows(app) == before
    assert has_button(owner.get(address))


@pytest.mark.parametrize(("numbers", "amount"), [("point", "7380.00"), ("comma", "7380,00")])
def test_export_download(full, client, tmp_path, numbers, amount):
    answer = client.get("/settings/export", query_string={"numbers": numbers})
    assert answer.status_code == 200 and answer.mimetype == "application/zip"
    assert answer.headers["Cache-Control"] == "no-store"
    assert answer.headers["Content-Disposition"] == f"attachment; filename=refurblog-export-{today():%Y-%m-%d}.zip"
    with ZipFile(BytesIO(answer.data)) as zipped:
        assert sorted(zipped.namelist()) == sorted(f"{table}.csv" for table in TABLES)
        assert amount in zipped.read("devices.csv").decode()
    other = create_app(tmp_path / "other")
    browser = other.test_client()
    first_start(browser)
    address = upload(browser, ("export.zip", answer.data))
    assert browser.post(f"{address}/confirm", data=confirm_form(browser, address)).location == address
    assert exported(other) == exported(full)


def exported(app):
    """Every line of an export, without the names that only count inside one file."""
    with app.app_context():
        tables = tables_of(get_db(), "EUR")
    refs = {"Ref", "For", "Lot", "Device", "Part"}
    return {table: [{k: v for k, v in line.items() if k not in refs} for line in lines] for table, lines in tables.items()}


def test_templates_download(owner):
    for numbers, sign in (("point", ","), ("comma", ";")):
        answer = owner.get(f"{IMPORT}/template", query_string={"numbers": numbers})
        assert answer.mimetype == "text/csv" and answer.headers["Cache-Control"] == "no-store"
        assert answer.headers["Content-Disposition"] == "attachment; filename=devices.csv"
        names = [column.name for column in TABLES["devices"]]
        assert answer.data.decode("utf-8-sig") == sign.join(names) + "\r\n"
        answer = owner.get(f"{IMPORT}/templates", query_string={"numbers": numbers})
        assert answer.headers["Content-Disposition"] == "attachment; filename=refurblog-templates.zip"
        with ZipFile(BytesIO(answer.data)) as zipped:
            assert len(zipped.namelist()) == 6
            assert all(len(zipped.read(name).splitlines()) == 1 for name in zipped.namelist())


@pytest.mark.parametrize("address", ["/settings/export", f"{IMPORT}/template", f"{IMPORT}/templates"])
def test_download_needs_the_kind_of_numbers(owner, address):
    """No guess, because the wrong kind turns amounts into texts."""
    for query in ({}, {"numbers": "both"}):
        assert owner.get(address, query_string=query).location == "/settings#csv"


def test_box_in_settings(owner):
    page = owner.get("/settings")
    box = re.search(r'<section[^>]* id="csv">.*?</section>', page.text, re.DOTALL)[0]
    assert re.findall(r'name="numbers" value="(\w+)"( checked)?', box) == [("point", " checked"), ("comma", "")]
    assert f'action="{IMPORT}#csv"' in box and 'enctype="multipart/form-data"' in box
    for target in (f"{IMPORT}/template", f"{IMPORT}/templates"):
        assert f'formaction="{target}"' in box


# Preview and confirm


def test_preview_and_confirm(app, owner, data_dir):
    before = rows(app)
    address = upload(owner, *two_laptops())
    page = owner.get(address)
    text = words(page)
    assert page.status_code == 200 and "Nothing is saved yet." in text
    assert "Lots 1" in text and "Devices 2" in text and "Costs 1" in text
    assert "Parts" not in text.split("Will be added")[1] and "Checks" not in text
    assert "Cost 125 EUR" in text and "Profit +35 EUR" in text and "1 EUR = 61.5 MKD" in text
    assert "Import 2 devices" in text
    assert rows(app) == before and copies(data_dir) == []

    answer = owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    assert answer.status_code == 302 and answer.location == address
    result = words(owner.get(address))
    assert "Imported: 1 lot, 2 devices, 1 cost." in result
    assert str(copies(data_dir)[0]) in result
    assert not has_button(owner.get(address))
    home = owner.get("/").text
    assert "Aspire 3" in home and "Old Acer" in home and "+35 EUR" in words(owner.get("/devices/1"))


def test_skipped_and_warnings(app, owner):
    line = DEVICE | {"Serial number or IMEI": "PF2-ABC"}
    add_device(owner, model="Aspire 3", serial="PF2-ABC")
    page = owner.get(upload(owner, file_of(
        "devices", line, DEVICE | {"Serial number or IMEI": "X1"}, DEVICE | {"Serial number or IMEI": "X1"},
    )))
    text = words(page)
    assert "Skipped: 1 line" in text and "devices.csv, line 2" in text
    assert "Its serial number is already here: 20261224-01 Aspire 3" in text
    assert "devices.csv, line 4" in text and "Same serial number as line 3" in text
    assert "Import 2 devices" in text


def test_nothing_new(app, owner):
    address = upload(owner, file_of("costs", COST))
    assert "Import 1 cost" in words(owner.get(address))
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    page = owner.get(upload(owner, file_of("costs", COST)))
    assert "There is nothing new in this upload." in words(page) and not has_button(page)
    assert "Skipped: 1 line" in words(page)


def test_unknown_columns_are_named(owner):
    content = b"Type,Model,Status,Got on,Colour,<b>Shop</b>\r\nLaptop,Aspire 3,Arrived,2026-12-24,red,x\r\n"
    page = owner.get(upload(owner, ("list.csv", content)))
    assert "Colour, &lt;b&gt;Shop&lt;/b&gt;" in page.text
    assert has_button(page)


def test_cancel_leaves_nothing(app, owner, data_dir):
    owner.get("/settings")
    before, files = rows(app), files_in(data_dir)
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)
    answer = owner.post(f"{address}/cancel", data=form)
    assert answer.status_code == 302 and answer.location == "/settings#csv"
    assert is_gone(owner, address, form)
    assert rows(app) == before and files_in(data_dir) == files


def is_gone(client, address, form):
    """If this preview cannot be seen or used any more."""
    answers = [client.get(address)]
    answers += [client.post(f"{address}/{what}", data=form) for what in ("answers", "confirm")]
    return all(answer.status_code == 404 and GONE in words(answer) for answer in answers)


def test_double_confirm(app, owner, data_dir):
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)
    answers = [owner.post(f"{address}/confirm", data=form) for _ in range(2)]
    assert [answer.location for answer in answers] == [address] * 2
    assert count_devices(app) == 2 and len(copies(data_dir)) == 1


def test_double_confirm_at_the_same_time(app, owner, data_dir):
    address = upload(owner, *two_laptops())
    everyone_is_ready = Barrier(4, timeout=30)  # If one of them fails, the others do not wait forever.

    def confirm(_):
        browser = app.test_client()
        submit(browser, "/login", password=PASSWORD)
        form = confirm_form(browser, address)
        everyone_is_ready.wait()
        return browser.post(f"{address}/confirm", data=form).location, words(browser.get(address))

    with ThreadPoolExecutor(4) as pool:
        answers = set(pool.map(confirm, range(4)))
    assert len(answers) == 1 and "Imported: 1 lot, 2 devices, 1 cost." in answers.pop()[1]
    assert count_devices(app) == 2 and len(copies(data_dir)) == 1


def test_reload(app, owner, data_dir):
    address = upload(owner, *two_laptops())
    before = rows(app)
    assert words(owner.get(address)) == words(owner.get(address))
    assert rows(app) == before
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    after = rows(app)
    assert words(owner.get(address)) == words(owner.get(address))
    assert rows(app) == after and len(copies(data_dir)) == 1


# Mistakes and questions


def test_mistakes_have_no_import_button(app, owner, data_dir):
    address = upload(owner, file_of("devices", DEVICE, DEVICE | {"Status": "Lost"}), file_of("costs", COST | MKD | {"Rate": ""}))
    page, before = owner.get(address), rows(app)
    text = words(page)
    assert "2 mistakes. Fix them in the file and upload it again." in text
    assert "devices.csv 3 Status" in text and "costs.csv 2 Rate Type the rate, such as 61.5." in text
    assert "Will be added: 1 device" in text and "Cost" not in text.split("Will be added")[1]
    assert not has_button(page)
    form = {"csrf_token": read_token(page), "seen": "0" * 64}
    for sent in (form, {"csrf_token": form["csrf_token"]}):
        answer = owner.post(f"{address}/confirm", data=sent)
        assert answer.status_code == 409 and "2 mistakes." in words(answer) and not has_button(answer)
    assert rows(app) == before and copies(data_dir) == []


def test_one_mistake(owner):
    text = words(owner.get(upload(owner, file_of("devices", DEVICE | {"Model": ""}))))
    assert "1 mistake. Fix it in the file and upload it again." in text


def test_question_first(app, owner, data_dir):
    address = upload(owner, file_of("devices", DEVICE | {"Got on": "03/04/2026"}))
    page = owner.get(address)
    text = words(page)
    assert "What does 03/04/2026 mean in devices.csv?" in text
    assert "3 April 2026" in text and "4 March 2026" in text
    assert not has_button(page) and "mistake" not in text and "Will be added" not in text
    token = {"csrf_token": read_token(page)}
    answer = owner.post(f"{address}/confirm", data=token | {"seen": "x"})
    assert answer.status_code == 409 and "What does 03/04/2026 mean" in words(answer)
    # Nothing picked, or an answer that does not exist: the question stays.
    for sent in ({}, {"devices-day": "year"}):
        assert owner.post(f"{address}/answers", data=token | sent).location == address
        assert "What does 03/04/2026 mean" in words(owner.get(address))
    assert owner.post(f"{address}/answers", data=token | {"devices-day": "day"}).location == address
    page = owner.get(address)
    assert "03/04/2026 is 3 April 2026" in words(page)
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    with app.app_context():
        assert str(get_db().scalar(select(Device.got_on))) == "2026-04-03"


def test_answer_about_an_amount_stays_in_view(app, owner):
    """Only the sums would show a wrong answer otherwise, and a general cost is not even in those."""
    address = upload(owner, file_of("costs", COST | {"Amount": "1.200"}))
    page = owner.get(address)
    assert "What does 1.200 mean in costs.csv?" in words(page) and not has_button(page)
    owner.post(f"{address}/answers", data={"csrf_token": read_token(page), "costs-dot": "decimals"})
    page = owner.get(address)
    assert "What does 1.200 mean in costs.csv? 1.20" in words(page) and has_button(page)
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    with app.app_context():
        assert get_db().scalar(select(Cost.amount_cents)) == 120


def test_many_mistakes(owner):
    page = owner.get(upload(owner, file_of("devices", *[DEVICE | {"Model": ""}] * 500)))
    text = words(page)
    assert "500 mistakes." in text and "And 400 more" in text
    assert "devices.csv 101 Model" in text and "devices.csv 102 Model" not in text


def test_many_skipped_lines(owner):
    address = upload(owner, file_of("costs", *[COST] * 250))
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    text = words(owner.get(upload(owner, file_of("costs", *[COST] * 250))))
    assert "Skipped: 250 lines" in text and "And 150 more" in text


def test_preview_shows_texts_as_texts(owner):
    script = "<script>alert(1)</script>"
    serial = {"Serial number or IMEI": "X1", "Model": script}
    name, content = file_of("devices", DEVICE | serial, DEVICE | serial, DEVICE | {"Lot": script})
    content = content.replace(b"Type;", f"{script};Type;".encode(), 1).replace(b"\r\n;", b"\r\n;;")
    page = owner.get(upload(owner, (name, content)))
    assert "<script>alert" not in page.text
    assert page.text.count("&lt;script&gt;alert(1)&lt;/script&gt;") >= 2


# What can happen between the preview and Confirm


def test_restart_in_between(app, owner, data_dir):
    address = upload(owner, *two_laptops())
    form, before = confirm_form(owner, address), rows(app)
    again = create_app(data_dir)
    browser = again.test_client()
    submit(browser, "/login", password=PASSWORD)
    form["csrf_token"] = read_token(browser.get("/settings"))
    assert is_gone(browser, address, form)
    assert rows(again) == before and copies(data_dir) == []


def test_change_in_between(app, owner, data_dir):
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)
    add_device(owner, price="30", currency="EUR")
    before = rows(app)
    answer = owner.post(f"{address}/confirm", data=form)
    assert answer.status_code == 409 and CHANGED in words(answer) and has_button(answer)
    # Nothing was imported, so its copy is of no use.
    assert rows(app) == before and copies(data_dir) == []
    assert owner.post(f"{address}/confirm", data=fields_on(answer, f"{address}/confirm")).status_code == 302
    assert count_devices(app) == 3


def test_old_preview(app, owner, clock_at):
    clock_at("2026-12-30 10:00")
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)
    clock_at("2026-12-30 10:59")
    assert has_button(owner.get(address))
    clock_at("2026-12-30 11:01")
    # Any page is enough to forget the file, not only this one.
    owner.get("/")
    assert app.extensions["refurblog_import"].waiting is None
    assert is_gone(owner, address, form) and count_devices(app) == 0


def test_hour_that_ends_during_the_import(app, owner, clock_at, monkeypatch):
    """Another page is opened in that moment. What is being imported may not be forgotten."""
    clock_at("2026-12-30 10:00")
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)

    def save(*args):
        clock_at("2026-12-30 11:01")
        assert app.test_client().get("/login").status_code == 200
        return save_import(*args)

    monkeypatch.setattr("refurblog.import_page.save_import", save)
    assert owner.post(f"{address}/confirm", data=form).location == address
    assert "Imported: 1 lot, 2 devices, 1 cost." in words(owner.get(address))


def test_newer_upload(app, owner):
    old = upload(owner, *two_laptops())
    form = confirm_form(owner, old)
    new = upload(owner, file_of("devices", DEVICE))
    assert is_gone(owner, old, form)
    # Cancel in the old tab leaves the new one alone.
    owner.post(f"{old}/cancel", data=form)
    assert has_button(owner.get(new)) and count_devices(app) == 0


def test_result_stays_without_the_file(app, owner, clock_at):
    clock_at("2026-12-30 10:00")
    address = upload(owner, *two_laptops())
    form = confirm_form(owner, address)
    owner.post(f"{address}/confirm", data=form)
    assert app.extensions["refurblog_import"].waiting.upload is None
    clock_at("2026-12-31 10:00")
    assert "Imported: 1 lot" in words(owner.get(address))
    # From a tab that is still open on the preview.
    for what in ("answers", "cancel"):
        assert owner.post(f"{address}/{what}", data=form).location == address
    assert "Imported: 1 lot" in words(owner.get(address))


# The copy from before the import


def test_copy_before_the_import(app, owner, data_dir):
    add_device(owner, model="From before")
    folder = data_dir / "backups"
    folder.mkdir(exist_ok=True)
    nightly = [folder / f"refurblog-2026122{day}-030000.db" for day in range(7)]
    for file in nightly:
        file.write_bytes(b"nightly")
    for number in range(5):
        address = upload(owner, file_of("devices", DEVICE | {"Model": f"Number {number}"}))
        assert owner.post(f"{address}/confirm", data=confirm_form(owner, address)).status_code == 302
        newest = re.search(r"before-import-[\d-]+\.db", words(owner.get(address)))[0]
        with closing(sqlite3.connect(folder / newest)) as copy:
            models = [model for model, in copy.execute("SELECT model FROM devices ORDER BY id")]
        assert models == ["From before", *(f"Number {earlier}" for earlier in range(number))]
        assert (folder / newest).stat().st_mode & 0o777 == 0o600
    assert len(copies(data_dir)) == 3 and folder / newest in copies(data_dir)
    assert all(file.read_bytes() == b"nightly" for file in nightly)


def test_new_copy_stays_when_the_clock_was_set_back(owner, data_dir):
    """Also when summer time ends. The names of the copies have the time, so the older ones look newer then."""
    folder = data_dir / "backups"
    folder.mkdir(exist_ok=True)
    later = [folder / f"before-import-20990101-10000{number}.db" for number in range(3)]
    for file in later:
        file.write_bytes(b"later")
    address = upload(owner, file_of("devices", DEVICE))
    owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    new = folder / re.search(r"before-import-[\d-]+\.db", words(owner.get(address)))[0]
    assert copies(data_dir) == sorted([new, *later[1:]])


def test_many_imports_in_one_second(owner, data_dir, monkeypatch):
    """A name that became free may not come back, because its copy would then look like the oldest."""

    class SameSecond(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 30, 10)

    monkeypatch.setattr("refurblog.updates.datetime", SameSecond)
    for number in range(6):
        address = upload(owner, file_of("devices", DEVICE | {"Model": f"Number {number}"}))
        owner.post(f"{address}/confirm", data=confirm_form(owner, address))
    assert [file.name for file in copies(data_dir)] == [f"before-import-20261230-100000-{n}.db" for n in (4, 5, 6)]


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), sqlite3.OperationalError("disk is full")])
def test_copy_that_fails(app, owner, monkeypatch, error):
    address = upload(owner, *two_laptops())
    form, before = confirm_form(owner, address), rows(app)

    def fail(*_args):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr("refurblog.updates.copy_database", fail)
        answer = owner.post(f"{address}/confirm", data=form)
    assert answer.status_code == 500
    assert "Nothing was imported, because the copy from before the import could not be saved." in words(answer)
    assert rows(app) == before and has_button(answer)
    assert owner.post(f"{address}/confirm", data=form).status_code == 302 and count_devices(app) == 2


def test_old_copy_that_cannot_be_deleted(app, owner, monkeypatch):
    """The import is saved by then, so the page has to say so."""
    address = upload(owner, *two_laptops())

    def fail(*_args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("refurblog.import_page.keep_newest", fail)
    assert owner.post(f"{address}/confirm", data=confirm_form(owner, address)).location == address
    assert "Imported: 1 lot, 2 devices, 1 cost." in words(owner.get(address)) and count_devices(app) == 2


def test_error_while_saving(app, owner, data_dir, monkeypatch):
    address = upload(owner, *two_laptops())
    form, before = confirm_form(owner, address), rows(app)

    def fail(*_args):
        raise RuntimeError("broken")

    with monkeypatch.context() as patch:
        patch.setattr("refurblog.import_page.save_import", fail)
        patch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)
        assert owner.post(f"{address}/confirm", data=form).status_code == 500
    assert rows(app) == before and copies(data_dir) == []
    # The lock is free again, and the preview is still there.
    assert owner.post(f"{address}/confirm", data=form).location == address


# Files that cannot be used


def excel():
    content = BytesIO()
    with ZipFile(content, "w") as zipped:
        zipped.writestr("xl/workbook.xml", "<workbook/>")
    return content.getvalue()


FILES = {
    "nothing": ([], NO_FILE),
    "no name": ([("", b"")], NO_FILE),
    "empty": ([("devices.csv", b"")], NO_LINES),
    "too large": ([("devices.csv", b"x" * 5_000_001)], TOO_LARGE),
    "over 100 MB": ([("devices.csv", b"x" * 20_000)], TOO_LARGE),
    "a photo": ([("IMG_0001.jpg", b"\xff\xd8\xff\xe0 photo")], NOT_READABLE),
    "an Excel file": ([("devices.xlsx", excel())], SPREADSHEET),
}


@pytest.mark.parametrize("files", FILES)
def test_files_that_cannot_be_used(app, owner, files):
    chosen, text = FILES[files]
    before = rows(app)
    if files == "over 100 MB":
        app.config["MAX_CONTENT_LENGTH"] = 10_000
    answer = send(owner, *chosen)
    assert answer.status_code == (413 if files == "over 100 MB" else 422)
    box = re.search(r'<section[^>]* id="csv">.*?</section>', answer.text, re.DOTALL)[0]
    assert text in unescape(box) and 'aria-invalid="true"' in box
    assert rows(app) == before


def test_bad_file_leaves_the_preview_before_it(owner):
    address = upload(owner, *two_laptops())
    assert send(owner, ("devices.csv", b"")).status_code == 422
    assert has_button(owner.get(address))


def test_import_in_the_demo(demo):  # noqa: F811
    exported_demo = demo.get("/settings/export?numbers=point")
    assert exported_demo.mimetype == "application/zip"
    page = demo.get(upload(demo, ("export.zip", exported_demo.data)))
    assert "There is nothing new in this upload." in words(page)
    before = count_devices(demo.application)
    address = upload(demo, *two_laptops())
    assert demo.post(f"{address}/confirm", data=confirm_form(demo, address)).location == address
    result = demo.get(address).text
    assert "Imported: 1 lot, 2 devices, 1 cost." in result
    # That copy is gone with the demo.
    assert "before-import" not in result
    assert count_devices(demo.application) == before + 2
