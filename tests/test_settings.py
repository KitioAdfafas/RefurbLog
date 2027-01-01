import logging
import re
import shutil
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event

import pytest
from conftest import (
    add_cost,
    add_device,
    add_lot,
    add_part,
    fields_in,
    first_start,
    read_form,
    read_token,
    submit,
    words,
)
from sqlalchemy import select

from refurblog import create_app, jobs
from refurblog.backups import NO_ANSWER, NOT_THERE, OTHER, OUTSIDE, WHOLE_PATH, choose_folder, make_backup
from refurblog.clock import from_saved
from refurblog.database import get_db, get_settings
from refurblog.models import Cost, Device, LastRate
from refurblog.rates import remember_rate
from refurblog.settings_page import settings_page_text
from refurblog.settings_store import change_currency, change_waits

FOLDER = "/settings/backup-folder"
BACKUP = "/settings/backup"
OWN_DISK = "This folder is on this computer's own disk. If it should be a NAS, it is not connected right now."
SAME_DISK = "This is on the same disk as your data. If that disk dies, both are lost."
STUCK = "The backup has not finished. Is the disk or NAS connected? If it is, restart RefurbLog."
WAITS = "/settings/reminders"
CURRENCY = "/settings/currency"
WRONG_DAYS = "Type a whole number from 1 to 30."
WRONG_MONTHS = "Type a whole number from 1 to 12."
LOCKED = "It cannot change any more"
TOO_LATE = "The home currency was not changed, because a price was saved in the meantime."
COST = {"kind": "fuel", "amount_cents": 500, "currency": "EUR", "rate": 1_000_000, "spent_on": date(2026, 12, 25)}


def settings(app):
    """The saved waiting times and the home currency."""
    with app.app_context():
        saved = get_settings()
        return saved.low_wait_days, saved.high_wait_months, saved.home_currency


def last_rates(app):
    with app.app_context():
        return get_db().scalars(select(LastRate.currency)).all()


def save_waits(client, days="2", months="6"):
    return submit(client, "/settings", to=WAITS, low_wait_days=days, high_wait_months=months)


def pick(client, currency):
    return submit(client, "/settings", to=CURRENCY, currency=currency)


def device_with_price(client):
    add_device(client, price="35", currency="EUR")


def device_with_a_price_of_0(client):
    add_device(client, price="0", currency="EUR")


def device_with_expected_price(client):
    add_device(client)
    submit(client, "/devices/1/expected", price="120", currency="EUR")


def lot_without_a_total(client):
    add_lot(client, mode="each", price="")


def lot_cost(client):
    lot_without_a_total(client)
    add_cost(client, "/lots/1")


def device_cost(client):
    add_device(client)
    add_cost(client)


def general_cost(client):
    add_cost(client, "/money")


def part_with_price(client):
    add_part(client, price="15", currency="EUR")


def part_taken_out_with_price(client):
    """The part was in the device from the start, so only taking it out gave it a price."""
    add_device(client)
    add_part(client, where="installed", device="1")
    address = "/parts/1/take-out"
    client.post(address, data=read_form(client, address) | {"price": "15"})


# The way there


def test_settings_is_in_the_menu(owner):
    add_device(owner)
    for address in ("/", "/parts", "/money", "/devices/1", "/settings", "/nothing/here"):
        header, rest = owner.get(address).text.split("</header>")
        for part in (header, rest.split('<div id="menu"')[1].split("</div>")[0]):
            [(link, current)] = re.findall(r'<a href="([^"]*)"( aria-current="page")?>Settings</a>', part)
            assert link == "/settings" and bool(current) == (address == "/settings")
    assert owner.get("/settings").text.count('aria-current="page"') == 2


def test_settings_stays_marked_after_a_mistake(owner):
    page = save_waits(owner, days="x").text
    assert re.findall(r'<a href="([^"]*)" aria-current="page">', page) == ["/settings", "/settings"]


def test_settings_needs_the_password(app, owner):
    stranger = app.test_client()
    assert "/settings" not in stranger.get("/login").text
    assert stranger.get("/settings").location == "/login?next=/settings"
    token = {"csrf_token": read_token(stranger.get("/login"))}
    waits = stranger.post(WAITS, data=token | {"low_wait_days": "2", "high_wait_months": "6"})
    currency = stranger.post(CURRENCY, data=token | {"currency": "MKD"})
    assert waits.location == currency.location == "/login"
    assert settings(app) == (1, 3, "EUR")


# Charging reminders


def test_waiting_times_are_saved(app, owner):
    form = fields_in(owner.get("/settings"), WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == ("1", "3")
    answer = save_waits(owner)
    assert (answer.status_code, answer.location) == (302, "/settings")
    assert settings(app) == (2, 6, "EUR")
    form = fields_in(owner.get("/settings"), WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == ("2", "6")


@pytest.mark.parametrize(("days", "months", "expected"), [("30", "12", (30, 12)), (" 2 ", "１", (2, 1))])
def test_waiting_times_that_are_fine(app, owner, days, months, expected):
    assert save_waits(owner, days, months).status_code == 302
    assert settings(app)[:2] == expected


@pytest.mark.parametrize("typed", ["", "0", "31", "-1", "1.5", "x", "1e1", "²", "9" * 5000])
def test_wrong_days(app, owner, typed):
    page = save_waits(owner, days=typed)
    assert page.status_code == 422 and WRONG_DAYS in words(page) and WRONG_MONTHS not in words(page)
    form = fields_in(page, WAITS)
    assert (form["low_wait_days"], form["high_wait_months"]) == (typed, "6")
    assert settings(app) == (1, 3, "EUR")


def test_wrong_months(app, owner):
    for typed in ("", "0", "13", "1.5"):
        page = save_waits(owner, months=typed)
        assert page.status_code == 422 and WRONG_MONTHS in words(page) and WRONG_DAYS not in words(page)
        assert fields_in(page, WAITS)["high_wait_months"] == typed
    page = words(save_waits(owner, "", ""))
    assert WRONG_DAYS in page and WRONG_MONTHS in page
    assert settings(app) == (1, 3, "EUR")


def test_form_without_its_fields(app, owner):
    assert submit(owner, "/settings", to=WAITS).status_code == 422
    assert submit(owner, "/settings", to=CURRENCY).status_code == 422
    assert settings(app) == (1, 3, "EUR")


def test_back_does_not_bring_back_old_values(owner):
    refused = save_waits(owner, days="x")
    assert refused.status_code == 422
    for page in (owner.get("/settings"), refused):
        assert page.headers["Cache-Control"] == "no-store"


# Home currency


def test_currency_can_change_before_the_first_price(app, owner):
    add_device(owner)
    with app.app_context():
        remember_rate(get_db(), "USD", 900_000)
        get_db().commit()
    page = owner.get("/settings")
    assert fields_in(page, CURRENCY)["currency"] == "EUR" and LOCKED not in words(page)
    assert re.findall(r'type="radio" name="currency" value="(\w+)"', page.text) == ["EUR", "MKD", "USD", "GBP"]
    answer = pick(owner, "MKD")
    assert (answer.status_code, answer.location) == (302, "/settings")
    assert settings(app) == (1, 3, "MKD") and last_rates(app) == []
    assert fields_in(owner.get("/settings"), CURRENCY)["currency"] == "MKD"


def test_same_currency_keeps_the_last_rates(app, owner):
    with app.app_context():
        remember_rate(get_db(), "USD", 900_000)
        get_db().commit()
    assert pick(owner, "EUR").status_code == 302
    assert last_rates(app) == ["USD"]


@pytest.mark.parametrize("make_price", [
    device_with_price, device_with_a_price_of_0, device_with_expected_price, lot_without_a_total, lot_cost,
    device_cost, general_cost, part_with_price, part_taken_out_with_price,
])
def test_currency_is_locked_by_any_price(app, owner, make_price):
    form = fields_in(owner.get("/settings"), CURRENCY)
    make_price(owner)
    page = owner.get("/settings")
    assert 'name="currency"' not in page.text and CURRENCY not in page.text
    assert f"EUR. {LOCKED}, because there are prices." in words(page)
    before = last_rates(app)
    answer = owner.post(CURRENCY, data=form.to_dict() | {"currency": "MKD"})
    assert answer.status_code == 409
    assert settings(app) == (1, 3, "EUR") and last_rates(app) == before


def test_part_without_a_price_locks_nothing(app, owner):
    add_device(owner)
    add_part(owner)
    add_part(owner, where="installed", device="1")
    assert pick(owner, "MKD").status_code == 302
    assert settings(app)[2] == "MKD"


def test_price_saved_while_the_page_was_open(app, owner):
    form = fields_in(owner.get("/settings"), CURRENCY).to_dict() | {"currency": "MKD"}
    device_with_price(owner)
    page = owner.post(CURRENCY, data=form)
    assert page.status_code == 409 and TOO_LATE in words(page)
    assert LOCKED in words(page) and 'name="currency"' not in page.text
    assert settings(app)[2] == "EUR"


def test_unknown_currency(app, owner):
    page = pick(owner, "XXX")
    assert page.status_code == 422 and "Pick your home currency." in words(page)
    assert settings(app)[2] == "EUR"


def test_price_that_is_being_saved_counts(app, owner):
    """The change has to wait for the other one, and then sees its price."""

    def change():
        with app.app_context():
            get_settings()  # The read that is still open when a form is sent.
            return change_currency(get_db(), "MKD")

    with app.app_context(), ThreadPoolExecutor(1) as pool:
        db = get_db()
        db.add(Cost(**COST, form_key="first"))
        db.flush()
        changed = pool.submit(change)
        with pytest.raises(TimeoutError):
            changed.result(timeout=0.5)
        db.commit()
        assert changed.result(timeout=10) is False
    assert settings(app)[2] == "EUR"


# For other forms on this page


def test_page_text_for_another_form(app, owner):
    with app.test_request_context("/settings"):
        page = settings_page_text(
            errors={"high_wait_months": "Wrong."}, typed={"high_wait_months": "<x>"}, message="Something <b> else."
        )
    assert "Something &lt;b&gt; else." in page and "Wrong." in page
    assert 'value="&lt;x&gt;"' in page and re.search(r'name="low_wait_days" value="1"', page)


# Backups


@pytest.fixture
def late(clock_at):
    """The app was started some days ago. It is asked for before `app`."""
    return clock_at("2026-12-25 12:00")


@pytest.fixture
def hanging(monkeypatch):
    """A NAS that stops answering in the middle of a backup, until `answer` is set. Also counts the backups."""
    answer, days = Event(), []

    def hang(data_dir, typed, day):
        days.append(day)
        assert answer.wait(20)
        return make_backup(data_dir, typed, day)

    monkeypatch.setattr(jobs, "make_backup", hang)
    yield answer, days
    answer.set()


def text_of(page):
    return words(page).replace("&#39;", "'")


def backup_state(app):
    with app.app_context():
        saved = get_settings()
        return saved.backup_folder, saved.backup_ok_at and from_saved(saved.backup_ok_at), saved.backup_problem


def save_folder(client, folder, **more):
    return submit(client, "/settings", to=FOLDER, backup_folder=str(folder), **more)


def back_up_now(client):
    return client.post(BACKUP, data=read_form(client, "/settings") | fields_in(client.get("/settings"), BACKUP).to_dict())


def finished(app):
    end = time.monotonic() + 20
    while jobs.running_since(app):
        assert time.monotonic() < end, "This took too long"
        time.sleep(0.02)


def test_backup_folder_is_saved(app, owner, data_dir, nas, clock_at):
    assert fields_in(owner.get("/settings"), FOLDER)["backup_folder"] == ""
    answer = save_folder(owner, f" {nas} ")
    assert (answer.status_code, answer.location) == (302, "/settings#backups")
    assert backup_state(app)[0] == str(nas)
    page = owner.get("/settings")
    assert fields_in(page, FOLDER)["backup_folder"] == str(nas) and SAME_DISK not in text_of(page)
    jobs.run_backup(app, clock_at("2026-12-30 03:00"))
    assert (nas / "refurblog-20261230.db").is_file() and not list(data_dir.glob("backups/refurblog-*"))
    assert save_folder(owner, "").status_code == 302
    assert backup_state(app)[0] == ""


@pytest.mark.parametrize(("typed", "text"), [
    ("backups", WHOLE_PATH), ("NAS/not-there", NOT_THERE), ("NAS/file", NOT_THERE), ("DATA", OUTSIDE),
    ("DATA/photos", OUTSIDE), ("/x" * 600, "Use at most 1000 characters."), ("NAS/\0", None),
])
def test_backup_folder_with_a_mistake(app, owner, data_dir, tmp_path, nas, typed, text):
    (nas / "file").touch()
    old = tmp_path / "old"
    old.mkdir()
    save_folder(owner, old, own_disk=str(old))
    typed = typed.replace("NAS", str(nas)).replace("DATA", str(data_dir))
    page = save_folder(owner, typed)
    assert page.status_code == 422 and (text or "The backup did not work.") in text_of(page)
    if text:
        assert fields_in(page, FOLDER)["backup_folder"] == typed
    assert backup_state(app)[0] == str(old)
    assert not (nas / "not-there").exists()


def test_read_only_backup_folder(app, owner, nas):
    nas.chmod(0o500)
    page = save_folder(owner, nas)
    nas.chmod(0o700)
    assert page.status_code == 422 and "RefurbLog cannot write to the backup folder." in text_of(page)
    assert backup_state(app)[0] == ""


@pytest.mark.parametrize("hangs", ["_look_at_disk", "choose_folder"])
def test_backup_folder_that_does_not_answer(app, owner, nas, monkeypatch, hangs):
    answer = Event()
    monkeypatch.setattr("refurblog.backups.ANSWER_WAIT", 0.1)
    if hangs == "_look_at_disk":
        monkeypatch.setattr(jobs, hangs, lambda *_args: answer.wait(20))
    else:
        monkeypatch.setattr("refurblog.backups._leave_mark", lambda *_args: answer.wait(20))
    page = save_folder(owner, nas)
    answer.set()
    assert page.status_code == 422 and NO_ANSWER in text_of(page) and backup_state(app)[0] == ""


def test_empty_mount_folder_asks_first(app, owner, nas, clock_at):
    """The NAS is away, and somebody saves the folder again because of the warning."""
    save_folder(owner, nas)
    nas.rename(nas.with_name("away"))
    nas.mkdir()
    mounts = nas.with_name("mounts")
    mounts.write_text(mounts.read_text().splitlines()[0])
    page = save_folder(owner, nas)
    assert page.status_code == 422 and OWN_DISK in text_of(page) and "Use it anyway" in page.text
    assert not list(nas.iterdir())  # No mark, or the next backup would go here.
    jobs.run_backup(app, clock_at("2026-12-30 03:00"))
    assert not list(nas.iterdir()) and backup_state(app)[2] == NOT_THERE


def test_folder_on_the_system_disk_asks_too(owner, tmp_path, data_dir, monkeypatch):
    """The data can be on a disk of its own, and then a missing NAS leaves a folder on another one."""
    folder, mounts = tmp_path / "mnt", tmp_path / "mounts"
    folder.mkdir()
    mounts.write_text(f"/dev/system / btrfs rw 0 0\n/dev/data {data_dir} ext4 rw 0 0\n")
    monkeypatch.setattr("refurblog.backups.MOUNTS", mounts)
    assert OWN_DISK in text_of(save_folder(owner, folder))
    assert save_folder(owner, folder, own_disk=str(folder)).status_code == 302
    assert SAME_DISK not in text_of(owner.get("/settings"))


def test_local_folder_can_be_used_anyway(app, owner, tmp_path):
    folder, other = tmp_path / "copies", tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    page = save_folder(owner, folder)
    [answer] = re.findall(r'<button[^>]* name="own_disk" value="([^"]*)"', page.text)
    assert answer == str(folder)
    assert SAME_DISK not in text_of(page)  # That is about the folder that is saved, and not about this one.
    # The answer is for this folder. If another one is typed now, it asks again.
    assert OWN_DISK in text_of(save_folder(owner, other, own_disk=answer))
    assert save_folder(owner, folder, own_disk=answer).status_code == 302
    assert backup_state(app)[0] == str(folder) and SAME_DISK in text_of(owner.get("/settings"))


def test_same_disk_is_said(owner):
    assert SAME_DISK in text_of(owner.get("/settings"))


@pytest.mark.parametrize("own_disk", [False, True])
def test_folder_with_other_backups_asks(app, owner, tmp_path, nas, own_disk):
    if own_disk:
        nas.with_name("mounts").write_text("/dev/disk / btrfs rw 0 0\n")
    other = tmp_path / "other"
    other.mkdir()
    create_app(other)
    choose_folder(other, str(nas))
    mark = (nas / ".refurblog-backups").read_bytes()
    said = {"own_disk": str(nas)} if own_disk else {}
    page = save_folder(owner, nas, **said)
    assert page.status_code == 422 and OTHER in text_of(page)
    assert "Use this folder from now on" in page.text and "Use it anyway" not in page.text
    assert (nas / ".refurblog-backups").read_bytes() == mark and backup_state(app)[0] == ""
    [answer] = re.findall(r'<button[^>]* name="take_over" value="([^"]*)"', page.text)
    # The button sends the form as it is on this page.
    form = fields_in(page, FOLDER).to_dict() | {"take_over": answer}
    assert owner.post(FOLDER, data=form).status_code == 302
    assert (nas / ".refurblog-backups").read_bytes() != mark and backup_state(app)[0] == str(nas)


def test_back_up_now(app, owner, data_dir, clock_at, hanging):
    answer, _ = hanging
    clock_at("2026-12-30 14:05")
    assert "Last backup: none yet" in text_of(owner.get("/settings"))
    sent = back_up_now(owner)
    assert (sent.status_code, sent.location) == (302, "/settings#backups")
    page = owner.get("/settings")
    assert "Backing up..." in text_of(page) and 'hx-trigger="every 2s"' in page.text
    assert f'action="{BACKUP}"' not in page.text
    answer.set()
    finished(app)
    page = owner.get("/settings")
    assert "Last backup: today at 14:05" in text_of(page) and "hx-trigger" not in page.text
    assert f'action="{BACKUP}"' in page.text
    assert (data_dir / "backups" / "refurblog-20261230.db").is_file()
    clock_at("2026-12-31 02:00")
    assert "Last backup: yesterday at 14:05" in text_of(owner.get("/settings"))
    clock_at("2027-01-01 02:00")
    assert "Last backup: 30 December 2026 at 14:05" in text_of(owner.get("/settings"))


def test_back_up_now_twice(app, owner, clock_at, hanging):
    answer, days = hanging
    clock_at("2026-12-30 14:05")
    form = fields_in(owner.get("/settings"), BACKUP).to_dict()
    owner.post(BACKUP, data=form)
    owner.post(BACKUP, data=form)  # while the first one runs
    answer.set()
    finished(app)
    clock_at("2026-12-30 14:05:20")
    owner.post(BACKUP, data=form)  # The first one was very fast.
    finished(app)
    assert len(days) == 1
    back_up_now(owner)  # A new tap on the new page does make one.
    finished(app)
    assert len(days) == 2
    clock_at("2026-12-30 18:00")
    owner.post(BACKUP, data=form)  # So does a page that was open for hours.
    finished(app)
    assert len(days) == 3


def test_backup_problem_is_in_settings(app, owner, nas, clock_at):
    clock_at("2026-12-30 14:00")
    save_folder(owner, nas)
    shutil.rmtree(nas)
    back_up_now(owner)
    finished(app)
    page = text_of(owner.get("/settings"))
    assert NOT_THERE in page and "Last backup: none yet" in page


def test_restore_steps_are_in_settings(owner, data_dir, nas):
    page = text_of(owner.get("/settings"))
    assert "How to restore a backup" in page and "data-old/backups" in page and str(data_dir) in page
    save_folder(owner, nas)
    page = text_of(owner.get("/settings"))
    assert "data-old/backups" not in page and "save the backup folder again" in page


def test_nas_that_is_away_is_not_called_the_same_disk(app, owner, nas, clock_at):
    save_folder(owner, nas)
    nas.rename(nas.with_name("away"))
    nas.mkdir()
    mounts = nas.with_name("mounts")
    mounts.write_text(mounts.read_text().splitlines()[0])
    jobs.run_backup(app, clock_at("2026-12-30 03:00"))
    page = text_of(owner.get("/settings"))
    assert NOT_THERE in page and SAME_DISK not in page


def test_same_disk_is_still_said_after_a_restart(app, owner, data_dir, tmp_path, clock_at):
    folder = tmp_path / "copies"
    folder.mkdir()
    save_folder(owner, folder, own_disk=str(folder))
    jobs.run_backup(app, clock_at("2026-12-30 03:00"))
    second = create_app(data_dir)
    jobs._first_look(second)  # What the scheduler does first. No backup is due.
    assert jobs.is_on_same_disk(second, str(folder))


def test_warning_on_the_dashboard(late, app, owner, nas, clock_at):
    add_device(owner)
    save_folder(owner, nas)
    jobs.run_backup(app, clock_at("2026-12-27 03:00"))
    assert "backup" not in text_of(owner.get("/"))
    away = nas.rename(nas.with_name("away"))
    jobs.run_backup(app, clock_at("2026-12-28 03:00"))
    page = owner.get("/")
    assert f"No backup since 27 December. {NOT_THERE} Open Settings" in text_of(page)
    assert 'href="/settings#backups"' in page.text
    # The search only loads the list again.
    assert page.text.index("No backup since") < page.text.index('id="numbers"')
    away.rename(nas)
    jobs.run_backup(app, clock_at("2026-12-28 04:00"))
    assert "backup" not in text_of(owner.get("/"))


def test_warning_without_an_error(late, app, owner, clock_at):
    add_device(owner)
    jobs.run_backup(app, clock_at("2026-12-29 03:00"))
    clock_at("2026-12-30 04:59")
    assert "backup" not in text_of(owner.get("/"))
    clock_at("2026-12-30 05:01")
    for address in ("/", "/settings"):
        assert "No backup since 29 December." in text_of(owner.get(address))


def test_warning_without_devices(late, app, owner, nas, clock_at):
    """An empty list can also be one where everything was deleted."""
    save_folder(owner, nas)
    shutil.rmtree(nas)
    jobs.run_backup(app, clock_at("2026-12-28 03:00"))
    assert NOT_THERE in text_of(owner.get("/"))


def test_no_warning_on_a_new_install(clock_at, data_dir):
    clock_at("2026-12-30 14:00")
    client = create_app(data_dir).test_client()
    first_start(client)
    add_device(client)
    for moment in ("2026-12-30 14:00", "2026-12-30 23:00", "2026-12-31 04:59"):
        clock_at(moment)
        assert "backup" not in text_of(client.get("/"))
    clock_at("2026-12-31 05:00")
    assert "There is no backup yet." in text_of(client.get("/"))


def test_no_warning_right_after_the_password_was_set(data_dir, clock_at):
    """The server was started the day before, so it ran at 03:00, but there was nothing to back up."""
    clock_at("2026-12-29 20:00")
    app = create_app(data_dir)
    jobs.run_backup(app, clock_at("2026-12-30 08:59"))
    clock_at("2026-12-30 09:00")
    client = app.test_client()
    first_start(client)
    assert "backup" not in text_of(client.get("/"))


def test_backup_that_hangs(late, app, owner, clock_at, hanging):
    """The pages open, and after two hours they say what is going on."""
    add_device(owner)
    clock_at("2026-12-30 14:00")
    back_up_now(owner)
    assert "Backing up..." in text_of(owner.get("/settings")) and STUCK not in text_of(owner.get("/"))
    clock_at("2026-12-30 16:00")
    assert STUCK in text_of(owner.get("/")) and STUCK in text_of(owner.get("/settings"))
    assert add_device(owner).status_code == 302  # Saving works too.


def test_pages_never_touch_the_backup_folder(app, owner, nas, clock_at, monkeypatch):
    add_device(owner)
    save_folder(owner, nas)
    clock_at("2026-12-30 14:00")

    def touched(*_args, **_options):
        raise AssertionError("A page looked at the backup folder")

    for name in ("os.stat", "os.lstat", "os.open", "os.listdir", "os.scandir"):
        real = getattr(__import__("os"), name[3:])
        monkeypatch.setattr(
            name, lambda path, *args, real=real, **options:
            touched() if str(path).startswith(str(nas)) else real(path, *args, **options)
        )
    with pytest.raises(AssertionError):
        nas.stat()
    for address in ("/", "/settings", "/devices/1", "/parts", "/money"):
        assert owner.get(address).status_code == 200


def test_backups_need_the_password(app, owner, nas, monkeypatch):
    monkeypatch.setattr(jobs, "make_backup", lambda *_args: pytest.fail("A stranger started a backup"))
    save_folder(owner, nas)
    stranger = app.test_client()
    token = {"csrf_token": read_token(stranger.get("/login"))}
    for address, fields in ((FOLDER, {"backup_folder": ""}), (BACKUP, {})):
        assert stranger.post(address, data=token | fields).location == "/login"
        assert owner.post(address, data=fields).status_code == 400  # without the token of the form
        assert owner.get(address).status_code == 405
    assert str(nas) not in stranger.get("/login").text and "backup" not in stranger.get("/login").text
    assert backup_state(app) == (str(nas), None, "")


# Email


TEST_EMAIL = "/settings/test-email"
NOT_SET_UP = "Not set up. Reminders still show on the dashboard."
NAMES = ("REFURBLOG_SMTP_HOST", "REFURBLOG_SMTP_USER", "REFURBLOG_SMTP_PASSWORD", "REFURBLOG_EMAIL_TO")


def send_test_email(client):
    return submit(client, "/settings", to=TEST_EMAIL)


def email_state(app):
    with app.app_context():
        saved = get_settings()
        return saved.email_sent_on, saved.email_tried_at, saved.email_problem


def change_email(app, **values):
    with app.app_context():
        for name, value in values.items():
            setattr(get_settings(), name, value)
        get_db().commit()


def test_email_box_says_what_is_missing(owner, monkeypatch):
    page = owner.get("/settings")
    assert NOT_SET_UP in text_of(page) and TEST_EMAIL not in page.text
    monkeypatch.setenv("REFURBLOG_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("REFURBLOG_SMTP_USER", "me@example.com")
    monkeypatch.setenv("REFURBLOG_SMTP_PASSWORD", "mail-secret")
    page = owner.get("/settings")
    assert "Not complete. REFURBLOG_EMAIL_TO is missing in the .env file." in text_of(page)
    assert TEST_EMAIL not in page.text and NOT_SET_UP not in text_of(page)
    monkeypatch.delenv("REFURBLOG_SMTP_USER")
    monkeypatch.delenv("REFURBLOG_SMTP_PASSWORD")
    assert (
        "Not complete. REFURBLOG_SMTP_USER, REFURBLOG_SMTP_PASSWORD and REFURBLOG_EMAIL_TO are missing in the .env file."
        in text_of(owner.get("/settings"))
    )
    for name in NAMES:
        monkeypatch.setenv(name, "x@example.com")
    page = owner.get("/settings")
    assert "Set up. Emails go to x@example.com." in text_of(page) and "Last email: none yet" in text_of(page)
    assert f'action="{TEST_EMAIL}#email"' in page.text and "mail-secret" not in page.text
    monkeypatch.setenv("REFURBLOG_SMTP_PORT", "abc")
    page = owner.get("/settings")
    assert "Not complete. REFURBLOG_SMTP_PORT has to be a number, such as 587." in text_of(page)


def test_last_email_and_its_problem(app, owner, mail_server, clock_at):
    change_email(app, email_sent_on=date(2026, 12, 27))
    page = text_of(owner.get("/settings"))
    assert "Last email: 27 December 2026" in page and "not sent" not in page
    change_email(app, email_problem="the mail server did not accept the login")
    problem = "The last email was not sent: the mail server did not accept the login."
    again = "RefurbLog tries again every hour."
    page = text_of(owner.get("/settings"))
    assert problem in page and again not in page  # Nothing is due any more, so nothing is tried.
    add_device(owner)
    clock_at("2027-01-01 12:00")
    with app.app_context():
        device = get_db().get(Device, 1)
        device.battery_percent, device.battery_on = 35, date(2026, 12, 31)
        get_db().commit()
    assert f"{problem} {again}" in text_of(owner.get("/settings"))


def test_send_test_email(app, owner, mail_server):
    add_device(owner)
    page = send_test_email(owner)
    assert page.status_code == 200 and "The test email was sent to you@example.com." in text_of(page)
    [message] = mail_server.emails
    assert message["Subject"] == "RefurbLog: test email" and message["To"] == "you@example.com"
    assert "Dell" not in message.get_content()
    assert email_state(app) == (None, None, "")
    with app.app_context():
        assert get_db().get(Device, 1).emailed_on is None


def test_working_test_email_lets_the_failed_one_go_out(app, owner, mail_server, clock_at):
    add_device(owner)
    with app.app_context():
        device = get_db().get(Device, 1)
        device.battery_percent, device.battery_on = 35, date(2026, 12, 31)
        get_db().commit()
    mail_server.works_for = 0
    jobs.run_email(app, clock_at("2027-01-01 09:00"))
    assert email_state(app)[2] == "the mail server did not answer"
    mail_server.works_for = None
    page = send_test_email(owner)
    assert "The last email was not sent" not in text_of(page) and email_state(app) == (None, None, "")
    jobs.run_email(app, clock_at("2027-01-01 09:02"))
    assert [message["Subject"] for message in mail_server.emails] == [
        "RefurbLog: test email", "RefurbLog: 1 device to charge",
    ]


def test_test_email_while_the_database_is_locked(app, owner, mail_server, monkeypatch, caplog):
    """It was sent, so the page must not say that something went wrong."""
    def locked(*_args):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(jobs, "start_change", locked)
    page = send_test_email(owner)
    assert page.status_code == 200 and "The test email was sent to" in text_of(page)
    assert len(mail_server.emails) == 1 and "database is locked" in caplog.text


def test_test_email_that_fails(app, owner, mail_server, caplog):
    caplog.set_level(logging.DEBUG)
    change_email(app, email_problem="the mail server did not answer")
    before = email_state(app)
    mail_server.fails["login"] = smtplib.SMTPAuthenticationError(535, b"An answer with a secret")
    page = send_test_email(owner)
    assert page.status_code == 502
    assert "The test email was not sent: the mail server did not accept the login." in text_of(page)
    assert email_state(app) == before
    assert "SMTPAuthenticationError 535" in caplog.text
    assert "secret" not in caplog.text and "Traceback" not in caplog.text


def test_saving_works_while_a_test_email_is_sent(app, owner, mail_server):
    """A slow mail server must not keep the database busy."""
    mail_server.meanwhile = lambda: change_waits_now(app)
    assert send_test_email(owner).status_code == 200
    assert settings(app)[:2] == (5, 6)


def change_waits_now(app):
    with app.app_context():
        change_waits(get_db(), 5, 6)


def test_test_email_without_a_setup(owner):
    page = send_test_email(owner)
    assert page.status_code == 409 and NOT_SET_UP in text_of(page)


def test_test_email_needs_the_password(app, owner, mail_server):
    stranger = app.test_client()
    token = {"csrf_token": read_token(stranger.get("/login"))}
    assert stranger.post(TEST_EMAIL, data=token).location == "/login"
    assert owner.post(TEST_EMAIL).status_code == 400  # without the token of the form
    assert owner.get(TEST_EMAIL).status_code == 405
    assert mail_server.steps == [] and "you@example.com" not in stranger.get("/login").text
