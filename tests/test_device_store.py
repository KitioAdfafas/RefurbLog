import secrets
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from refurblog import create_app
from refurblog.database import get_db, get_settings, make_engine
from refurblog.device_store import add_device, change_device, delete_device, today
from refurblog.models import Device, NumberDay
from refurblog.updates import MIGRATIONS, update_database


@pytest.fixture
def db(app):
    with app.app_context():
        yield get_db()


def values(**changes):
    return {"type": "laptop", "model": "Dell", "status": "arrived", "got_on": date(2026, 12, 24)} | changes


def add(db, **changes):
    return db.get(Device, add_device(db, values(**changes), secrets.token_hex(16)))


def test_numbers_count_up_and_start_again_every_day(db):
    assert [add(db).number for _ in range(2)] == ["20261224-01", "20261224-02"]
    assert add(db, got_on=date(2026, 12, 25)).number == "20261225-01"


def test_counter_goes_on_after_99(db):
    db.add(NumberDay(day=date(2026, 12, 24), last=98))
    db.commit()
    assert [add(db).number for _ in range(2)] == ["20261224-99", "20261224-100"]


@pytest.mark.parametrize("status", ["bought", "on_the_way"])
def test_number_comes_when_the_device_arrives(db, status):
    device = add(db, status=status)
    assert (device.number, device.got_on) == (None, None)
    assert change_device(db, device.id, {"status": "arrived", "got_on": date(2026, 12, 26)})
    assert (device.number, device.got_on) == ("20261226-01", date(2026, 12, 26))


def test_number_never_changes(db):
    device = add(db)
    change_device(db, device.id, {"got_on": date(2026, 12, 20)})
    assert (device.number, device.got_on) == ("20261224-01", date(2026, 12, 20))
    change_device(db, device.id, {"status": "on_the_way"})
    assert (device.number, device.got_on) == ("20261224-01", date(2026, 12, 20))
    change_device(db, device.id, {"status": "ready"})
    assert device.number == "20261224-01"


def test_deleted_numbers_and_ids_are_not_used_again(db):
    first = add(db)
    old_id = first.id
    delete_device(db, old_id)
    delete_device(db, old_id)
    second = add(db)
    assert second.number == "20261224-02" and second.id > old_id
    assert change_device(db, old_id, {"model": "Other"}) is False


def test_refused_save_uses_up_no_number(db):
    with pytest.raises(IntegrityError):
        add(db, type="toaster")
    assert add(db).number == "20261224-01"


def test_refused_change_changes_nothing(db):
    device = add(db, status="on_the_way")
    with pytest.raises(IntegrityError):
        change_device(db, device.id, {"status": "arrived", "got_on": date(2026, 12, 24), "grade": "D"})
    assert (device.status, device.number, device.got_on) == ("on_the_way", None, None)
    assert add(db).number == "20261224-01"


@pytest.mark.parametrize("status", ["arrived", "on_the_way"])
def test_double_tap_adds_one_device(db, status):
    first = add_device(db, values(status=status), "same")
    assert add_device(db, values(status=status), "same") == first
    assert db.scalars(select(Device.id)).all() == [first]


@pytest.mark.parametrize("wrong", [
    {"status": "lost"}, {"condition": "fine"}, {"grade": "D"}, {"drive_type": "tape"},
    {"battery_health": 101}, {"battery_health": -1}, {"ram_gb": 0}, {"drive_gb": 0},
])
def test_database_refuses_impossible_values(db, wrong):
    with pytest.raises(IntegrityError):
        add(db, **wrong)


def test_database_refuses_a_device_that_is_here_without_a_number(db):
    db.add(Device(**values(), form_key="key"))
    with pytest.raises(IntegrityError, match="has_number"):
        db.commit()


def test_database_refuses_the_same_number_twice(db):
    db.add_all(Device(**values(), form_key=key, number="20261224-01") for key in ("one", "two"))
    with pytest.raises(IntegrityError, match="devices.number"):
        db.commit()


def test_saved_device_is_not_reported_as_an_error(app, db):
    def delete_in_another_tab(_session):
        with app.extensions["refurblog_sessions"].kw["bind"].begin() as connection:
            connection.exec_driver_sql("DELETE FROM devices")

    event.listen(db, "after_commit", delete_in_another_tab)
    assert add_device(db, values(), "key") == 1


def test_misspelled_detail_is_not_ignored(db):
    device = add(db)
    with pytest.raises(AttributeError, match="modell"):
        change_device(db, device.id, {"modell": "Latitude"})


def test_details_start_as_not_filled_in(db):
    device = add(db)
    assert [device.brand, device.serial, device.cpu, device.note] == [""] * 4
    assert [device.ram_gb, device.drive_type, device.drive_gb, device.grade] == [None] * 4
    assert [device.charger, device.battery_health, device.condition] == [None, None, "untested"]


def all_at_once(app, jobs):
    """Run every job in its own thread, each with the read open that the login check leaves behind."""
    everyone_is_ready = Barrier(len(jobs))

    def work(job):
        with app.app_context():
            get_settings()
            everyone_is_ready.wait()
            return job(get_db())

    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(work, jobs))


def test_eight_devices_at_the_same_moment(app):
    numbers = all_at_once(app, [lambda db: add(db).number] * 8)
    assert sorted(numbers) == [f"20261224-0{n}" for n in range(1, 9)]


def test_eight_deletes_at_the_same_moment(app, db):
    ids = [add(db).id for _ in range(8)]
    db.rollback()
    all_at_once(app, [lambda db, device_id=device_id: delete_device(db, device_id) for device_id in ids])
    assert db.scalars(select(Device)).all() == []


def test_same_device_arrives_twice_at_the_same_moment(app, db):
    device = add(db, status="on_the_way")
    arrive = {"status": "arrived", "got_on": date(2026, 12, 24)}
    device_id = device.id
    db.rollback()
    assert all_at_once(app, [lambda db: change_device(db, device_id, arrive)] * 4) == [True] * 4
    db.expire_all()
    assert device.number == "20261224-01"
    assert add(db).number == "20261224-02"


def test_today_follows_the_time_zone(monkeypatch):
    try:
        for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):  # It is never the same day in both.
            monkeypatch.setenv("TZ", zone)
            time.tzset()
            assert today() == datetime.now(ZoneInfo(zone)).date()
    finally:
        monkeypatch.undo()
        time.tzset()


def test_update_from_the_first_version_keeps_the_settings(data_dir, tmp_path):
    first_version = tmp_path / "migrations"
    (first_version / "versions").mkdir(parents=True)
    shutil.copy(MIGRATIONS / "env.py", first_version)
    shutil.copy(MIGRATIONS / "versions/0001_settings.py", first_version / "versions")
    update_database(data_dir / "refurblog.db", data_dir / "backups", first_version)
    with make_engine(data_dir / "refurblog.db").begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO settings (id, password_hash, login_key, home_currency) VALUES (1, 'hash', 'key', 'MKD')"
        )

    with create_app(data_dir).app_context():
        settings = get_settings()
        assert (settings.password_hash, settings.login_key, settings.home_currency) == ("hash", "key", "MKD")
        assert get_db().scalars(select(Device)).all() == []
    assert len(list((data_dir / "backups").glob("before-update-*.db"))) == 1
