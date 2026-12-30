import errno
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from threading import Event

import click
import pytest
from conftest import PASSWORD
from flask.cli import ScriptInfo

from refurblog import create_app, jobs
from refurblog.backup_state import backup_due, backup_warning
from refurblog.backups import choose_folder, make_backup
from refurblog.clock import from_saved, to_saved
from refurblog.database import get_db, get_settings
from refurblog.jobs import alone, belongs_here, run_backup, running_since
from refurblog.models import Settings

NOT_THERE = "The backup folder is not there. Is the disk or NAS connected?"
FULL = "The disk with the backup folder is full."
OTHER = "These backups belong to another RefurbLog. If you just restored one, save the folder again in Settings."
STUCK = "The backup has not finished. Is the disk or NAS connected? If it is, restart RefurbLog."


@pytest.fixture
def made(monkeypatch):
    """The days of the backups that were started. They are really made."""
    days = []

    def count(data_dir, typed, day):
        days.append(day.isoformat())
        return make_backup(data_dir, typed, day)

    monkeypatch.setattr(jobs, "make_backup", count)
    return days


@pytest.fixture
def scheduler(monkeypatch):
    """The scheduler of an app really runs in this test. Returns a function that starts one."""
    started = []
    monkeypatch.setattr(jobs, "belongs_here", lambda: True)

    def start(data_dir):
        app = create_app(data_dir)
        started.append(app.extensions["refurblog_jobs"].scheduler)
        return app

    yield start
    for one in started:
        one.shutdown()


@pytest.fixture
def hanging(monkeypatch):
    """A NAS that stops answering in the middle of a backup, until `answer` is set."""
    inside, answer = Event(), Event()

    def hang(data_dir, typed, day):
        inside.set()
        assert answer.wait(20)
        return make_backup(data_dir, typed, day)

    monkeypatch.setattr(jobs, "make_backup", hang)
    yield inside, answer
    answer.set()


def set_folder(app, folder):
    """Choose this folder, as Settings does."""
    data_dir = app.extensions["refurblog_jobs"].data_dir
    choose_folder(data_dir, str(folder))
    change(app, backup_folder=str(folder))


def change(app, **values):
    with app.app_context():
        for name, value in values.items():
            setattr(get_settings(), name, value)
        get_db().commit()


def state(app):
    """When a backup last worked and was last tried, and the problem."""
    with app.app_context():
        saved = get_settings()
        moments = (saved.backup_ok_at, saved.backup_tried_at)
        return *(moment and f"{from_saved(moment):%Y-%m-%d %H:%M}" for moment in moments), saved.backup_problem


def wait_until(check):
    end = time.monotonic() + 20
    while not check():
        assert time.monotonic() < end, "This took too long"
        time.sleep(0.02)


def run_all(*work):
    threads = [threading.Thread(target=one) for one in work]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
        assert not thread.is_alive()


# When


def test_backup_is_due_from_3_at_night(app, owner, clock_at, made):
    change(app, backup_ok_at=to_saved(clock_at("2026-12-29 03:00")))
    for time_, expected in [
        ("2026-12-30 02:59", []), ("2026-12-30 03:00", ["2026-12-30"]), ("2026-12-30 03:01", ["2026-12-30"]),
        ("2026-12-31 02:59", ["2026-12-30"]), ("2026-12-31 03:00", ["2026-12-30", "2026-12-31"]),
    ]:
        run_backup(app, clock_at(time_))
        assert made == expected


def test_3_at_night_is_in_the_zone_of_the_server(in_skopje, app, owner, clock_at, made, monkeypatch):
    change(app, backup_ok_at=to_saved(clock_at("2026-12-30 01:00+00:00")))
    run_backup(app, clock_at("2026-12-30 01:59+00:00"))  # 02:59 in Skopje, and the good one is from 02:00
    assert made == []
    run_backup(app, clock_at("2026-12-30 02:00+00:00"))
    assert made == ["2026-12-30"]


@pytest.mark.parametrize("day", ["2027-03-28", "2027-10-31"])
def test_one_backup_when_the_clock_changes(in_skopje, app, owner, clock_at, made, day):
    """In March 02:00 becomes 03:00, and in October the hour from 02:00 comes twice."""
    moment = clock_at(f"{day} 00:00")
    change(app, backup_ok_at=to_saved(moment - timedelta(hours=21)))
    for minute in range(0, 24 * 60, 5):
        run_backup(app, moment + timedelta(minutes=minute))
    assert made == [day]


@pytest.mark.parametrize("last", ["2026-12-29 03:00", "2026-12-25 03:00"])
def test_missed_backup_runs_at_the_next_start(app, owner, clock_at, made, last):
    """Off for one night or for five: one backup."""
    change(app, backup_ok_at=to_saved(clock_at(last)), backup_tried_at=to_saved(clock_at(last)))
    run_backup(app, clock_at("2026-12-30 09:00"), starting=True)
    for minute in range(1, 60):
        run_backup(app, clock_at(f"2026-12-30 09:{minute:02}"))
    assert made == ["2026-12-30"]


def test_start_does_not_back_up_twice(app, owner, clock_at, made):
    run_backup(app, clock_at("2026-12-30 03:00"))
    run_backup(app, clock_at("2026-12-30 03:10"), starting=True)
    assert made == ["2026-12-30"]


def test_backup_by_hand_does_not_replace_the_night(app, owner, clock_at, made):
    run_backup(app, clock_at("2026-12-30 03:00"))
    run_backup(app, clock_at("2026-12-30 14:00"), asked=True)
    run_backup(app, clock_at("2026-12-31 02:59"))
    assert made == ["2026-12-30"] * 2
    run_backup(app, clock_at("2026-12-31 03:00"))
    assert made == ["2026-12-30"] * 2 + ["2026-12-31"]


def test_failed_backup_is_tried_again_after_an_hour(app, owner, clock_at, made, nas):
    set_folder(app, nas)
    away = nas.rename(nas.with_name("away"))
    run_backup(app, clock_at("2026-12-30 03:00"))
    run_backup(app, clock_at("2026-12-30 03:59"))
    assert len(made) == 1
    run_backup(app, clock_at("2026-12-30 04:00"))
    assert len(made) == 2
    run_backup(app, clock_at("2026-12-30 04:01"), starting=True)
    assert len(made) == 3
    away.rename(nas)
    run_backup(app, clock_at("2026-12-30 05:01"))
    run_backup(app, clock_at("2026-12-30 08:00"))
    assert len(made) == 4 and state(app) == ("2026-12-30 05:01", "2026-12-30 05:01", "")


def test_failed_backup_by_hand_is_tried_again_too(app, owner, clock_at, made, nas):
    set_folder(app, nas)
    run_backup(app, clock_at("2026-12-30 03:00"))
    away = nas.rename(nas.with_name("away"))
    run_backup(app, clock_at("2026-12-30 14:00"), asked=True)
    away.rename(nas)
    run_backup(app, clock_at("2026-12-30 15:00"))
    assert len(made) == 3 and state(app)[2] == ""


def test_last_backup_in_the_future(app, owner, clock_at, made):
    future = to_saved(clock_at("2031-01-01 03:00"))
    change(app, backup_ok_at=future, backup_tried_at=future)
    run_backup(app, clock_at("2026-12-30 09:00"))
    assert made == ["2026-12-30"] and state(app)[0] == "2026-12-30 09:00"
    run_backup(app, clock_at("2026-12-30 09:01"))
    assert made == ["2026-12-30"]


def test_new_install_gets_its_first_backup(app, owner, clock_at, made):
    run_backup(app, clock_at("2026-12-30 14:00"))
    run_backup(app, clock_at("2026-12-30 14:01"))
    assert made == ["2026-12-30"]


def test_before_the_first_start_nothing_runs(app, clock_at, made, caplog):
    run_backup(app, clock_at("2026-12-30 03:00"), starting=True)
    run_backup(app, clock_at("2026-12-30 03:00"), asked=True)
    assert made == [] and not caplog.records


# How it went


def test_result_is_saved(app, owner, clock_at, nas):
    run_backup(app, clock_at("2026-12-29 03:00"))
    assert state(app) == ("2026-12-29 03:00", "2026-12-29 03:00", "")
    set_folder(app, nas)
    away = nas.rename(nas.with_name("away"))
    run_backup(app, clock_at("2026-12-30 03:00"))
    assert state(app) == ("2026-12-29 03:00", "2026-12-30 03:00", NOT_THERE)
    away.rename(nas)
    run_backup(app, clock_at("2026-12-30 04:00"))
    assert state(app) == ("2026-12-30 04:00", "2026-12-30 04:00", "")
    assert (nas / "refurblog-20261230.db").is_file()


def test_failed_backup_goes_nowhere_else(app, owner, data_dir, clock_at, nas):
    set_folder(app, nas)
    shutil.rmtree(nas)
    run_backup(app, clock_at("2026-12-30 03:00"))
    nas.mkdir()  # Only the empty folder of a NAS that is not mounted.
    run_backup(app, clock_at("2026-12-30 04:00"))
    assert state(app) == (None, "2026-12-30 04:00", NOT_THERE)
    assert not list(nas.iterdir()) and not list(data_dir.glob("backups/refurblog-*"))


def test_full_folder(app, owner, clock_at, nas, monkeypatch):
    set_folder(app, nas)
    with monkeypatch.context() as patch:
        def full(*_args):
            raise OSError(errno.ENOSPC, "No space left on device")

        patch.setattr("refurblog.backups.shutil.copyfileobj", full)
        run_backup(app, clock_at("2026-12-30 03:00"))
    assert state(app)[2] == FULL


@pytest.mark.skipif(os.geteuid() == 0, reason="Nothing is read-only for root")
def test_read_only_folder(app, owner, clock_at, nas):
    set_folder(app, nas)
    nas.chmod(0o500)
    run_backup(app, clock_at("2026-12-30 03:00"))
    nas.chmod(0o700)
    assert state(app)[2] == "RefurbLog cannot write to the backup folder."


def test_crash_in_a_job_does_not_stop_the_next(app, owner, clock_at, monkeypatch, caplog):
    with monkeypatch.context() as patch:
        def crash(*_args):
            raise RuntimeError("Something nobody thought of")

        patch.setattr(jobs, "make_backup", crash)
        run_backup(app, clock_at("2026-12-30 03:00"))
    assert state(app) == (None, "2026-12-30 03:00", "The backup did not work. The details are in RefurbLog's log.")
    assert "Something nobody thought of" in caplog.text
    run_backup(app, clock_at("2026-12-30 04:00"))
    assert state(app)[2] == ""


def test_problem_is_in_the_log(app, owner, clock_at, nas, caplog):
    set_folder(app, nas)
    shutil.rmtree(nas)
    run_backup(app, clock_at("2026-12-30 03:00"))
    assert NOT_THERE in caplog.text


def test_result_that_cannot_be_saved_yet(app, owner, clock_at, made, monkeypatch, caplog):
    """The backup is not made again and again until the database can be written to."""
    with monkeypatch.context() as patch:
        def locked(*_args):
            raise RuntimeError("database is locked")

        patch.setattr(jobs, "start_change", locked)
        run_backup(app, clock_at("2026-12-30 03:00"))
        run_backup(app, clock_at("2026-12-30 03:01"))
    assert "database is locked" in caplog.text and state(app) == (None, None, "")
    run_backup(app, clock_at("2026-12-30 03:02"))
    assert len(made) == 1 and state(app) == ("2026-12-30 03:00", "2026-12-30 03:00", "")


def test_reason_that_cannot_be_saved_is_shown(app, owner, clock_at, nas, monkeypatch):
    """The disk with the data can be too full to save even that."""
    set_folder(app, nas)
    shutil.rmtree(nas)

    def full(*_args):
        raise RuntimeError("database or disk is full")

    monkeypatch.setattr(jobs, "start_change", full)
    run_backup(app, clock_at("2026-12-30 03:00"))
    assert state(app)[2] == ""
    with app.app_context():
        assert jobs.warning_now(app) == f"There is no backup yet. {NOT_THERE}"


def test_folder_that_was_changed_during_the_backup(app, owner, clock_at, nas, hanging):
    """The new folder has no backup yet, so the result of the old one says nothing about it."""
    inside, answer = hanging
    night = clock_at("2026-12-30 03:00")
    thread = threading.Thread(target=run_backup, args=(app, night))
    thread.start()
    assert inside.wait(20)
    set_folder(app, nas)
    answer.set()
    thread.join(20)
    assert state(app) == (None, None, "")
    run_backup(app, clock_at("2026-12-30 03:01"))
    assert (nas / "refurblog-20261230.db").is_file() and state(app)[0] == "2026-12-30 03:01"


# After a restore


def test_backups_wait_after_a_restore(app, owner, data_dir, tmp_path, clock_at, nas):
    set_folder(app, nas)
    run_backup(app, clock_at("2026-12-29 03:00"))
    run_backup(app, clock_at("2026-12-30 03:00"))
    # This copy lists a good backup from this night already, but the restored app still says at once that it waits.
    run_backup(app, clock_at("2026-12-30 14:00"), asked=True)
    before = {file.name: file.read_bytes() for file in nas.glob("*.db")}
    restored = tmp_path / "restored"
    restored.mkdir()
    shutil.copy(nas / "refurblog-20261230.db", restored / "refurblog.db")
    shutil.copytree(nas / "photos", restored / "photos")

    second = create_app(restored)
    run_backup(second, clock_at("2026-12-30 15:00"), starting=True)
    assert state(second)[2] == OTHER
    for time_ in ("2026-12-30 16:00", "2026-12-31 03:00", "2027-01-01 03:00"):
        run_backup(second, clock_at(time_))
    assert {file.name: file.read_bytes() for file in nas.glob("*.db")} == before

    jobs.save_folder(second, str(nas), take_over=True)
    run_backup(second, clock_at("2027-01-01 03:02"))
    assert state(second) == ("2027-01-01 03:02", "2027-01-01 03:02", "")
    assert (nas / "refurblog-20270101.db").is_file()


# Only one


def test_two_processes_make_one_backup(app, owner, data_dir, clock_at, made):
    night, second = clock_at("2026-12-30 03:00"), create_app(data_dir)
    run_all(*(lambda one=one: run_backup(one, night, starting=True) for one in (app, second) * 4))
    assert made == ["2026-12-30"]


def test_other_process_finishes_right_before_the_lock(app, owner, data_dir, clock_at, made, monkeypatch):
    """Both saw that a backup is due. The second one has to look again once it has the lock."""
    night, second = clock_at("2026-12-30 03:00"), create_app(data_dir)

    def late(file):
        monkeypatch.undo()
        monkeypatch.setattr(jobs, "make_backup", lambda *args: made.append("second") or make_backup(*args))
        run_backup(second, night)
        return alone(file)

    monkeypatch.setattr(jobs, "alone", late)
    run_backup(app, night)
    assert made == ["second"]


def test_nothing_starts_a_second_backup(app, owner, data_dir, clock_at, hanging, monkeypatch):
    """Not a tap, not the next minute, not a restart and not the next night."""
    inside, answer = hanging
    night = clock_at("2026-12-30 03:00")
    thread = threading.Thread(target=run_backup, args=(app, night))
    thread.start()
    assert inside.wait(20)
    inside.clear()
    second = create_app(data_dir)
    run_backup(app, clock_at("2026-12-30 03:01"))
    jobs.backup_now(app)
    run_backup(second, clock_at("2026-12-30 03:02"), starting=True)
    run_backup(second, clock_at("2026-12-31 03:00"))
    assert not inside.is_set()
    assert running_since(app) == running_since(second) == night
    answer.set()
    thread.join(20)
    assert running_since(app) is None and state(app)[0] == "2026-12-30 03:00"
    run_backup(app, clock_at("2026-12-31 03:00"))
    assert state(app)[0] == "2026-12-31 03:00"


def test_lock_does_not_wait(tmp_path):
    with alone(tmp_path / "lock") as first, alone(tmp_path / "lock") as second:
        assert first and not second
    with alone(tmp_path / "lock") as again:
        assert again


def test_backup_that_was_killed_is_not_running(app, owner, data_dir, clock_at, made):
    """The lock ends with its process, but what it wrote is still there."""
    clock_at("2026-12-30 03:10")
    (data_dir / ".backup.lock").write_text("2026-12-30T02:00:00+00:00")
    assert running_since(app) is None
    run_backup(app, clock_at("2026-12-30 03:10"), starting=True)
    assert made == ["2026-12-30"] and state(app)[2] == ""


# Who runs them


@pytest.mark.parametrize(("command", "debug", "reload", "main", "runs"), [
    (None, "", None, "", True),  # gunicorn
    ("run", "", None, "", True), ("run", "1", None, "", False), ("run", "1", None, "true", True),
    ("run", "1", False, "", True),  # --debug --no-reload
    ("run", "", True, "", False), ("run", "", True, "true", True),  # --reload
    ("flask", "", None, "", False),  # new-password
])
def test_who_runs_the_jobs(monkeypatch, command, debug, reload, main, runs):
    monkeypatch.setenv("FLASK_DEBUG", debug)
    monkeypatch.setenv("WERKZEUG_RUN_MAIN", main)
    if command is None:
        assert belongs_here() is runs
        return
    context = click.Context(click.Command(command), info_name=command, obj=ScriptInfo())
    context.params = {"reload": reload} if command == "run" else {}
    with context:
        assert belongs_here() is runs


def test_other_server_that_uses_click_runs_the_jobs():
    with click.Context(click.Command("main"), info_name="uvicorn"):
        assert belongs_here()


def test_tests_start_no_scheduler(app):
    assert app.extensions["refurblog_jobs"].scheduler is None


def test_late_job_is_not_dropped(data_dir, scheduler):
    app = scheduler(data_dir)
    [job] = app.extensions["refurblog_jobs"].scheduler.get_jobs()
    assert job.misfire_grace_time is None and job.coalesce and job.max_instances == 1
    assert job.trigger.interval == timedelta(minutes=1)


def test_missed_night_does_not_delay_the_start(app, owner, data_dir, clock_at, hanging, scheduler):
    inside, answer = hanging
    clock_at("2026-12-30 09:00")
    second = scheduler(data_dir)  # It returns while the backup hangs.
    assert inside.wait(20)
    client = second.test_client()
    assert client.get("/login").status_code == 200
    answer.set()
    wait_until(lambda: state(second)[0] == "2026-12-30 09:00")


def test_wake_up_after_3_makes_one_backup(app, owner, data_dir, clock_at, made, scheduler):
    """The computer slept from 23:00 to 08:00, so APScheduler is hours late."""
    change(app, backup_ok_at=to_saved(clock_at("2026-12-29 03:00")))
    clock_at("2026-12-29 23:00")
    second = scheduler(data_dir)
    [job] = second.extensions["refurblog_jobs"].scheduler.get_jobs()
    time.sleep(0.2)
    assert made == []
    clock_at("2026-12-30 08:00")
    job.modify(next_run_time=job.next_run_time - timedelta(hours=9, seconds=30))  # Not a whole number of minutes.
    wait_until(lambda: state(second)[0] == "2026-12-30 08:00")
    assert made == ["2026-12-30"]


SERVE = """
import logging
from refurblog import create_app

logging.basicConfig(level=logging.INFO)
if __name__ == "__main__":
    from flask.cli import main
    main()
"""


def test_clock_that_is_set_back_while_the_app_runs(app, owner, data_dir, clock_at, made, scheduler, monkeypatch):
    """The server started with a clock that was a year ahead. The looks go on after it was corrected."""

    class Clock(datetime):
        ahead = timedelta(days=365)

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + cls.ahead

    monkeypatch.setattr("apscheduler.schedulers.base.datetime", Clock)
    monkeypatch.setattr(jobs, "datetime", Clock)
    monkeypatch.setattr(jobs, "LOOK_EVERY", timedelta(seconds=0.2))
    clock_at("2027-12-30 12:00")
    second = scheduler(data_dir)
    wait_until(lambda: state(second)[0] == "2027-12-30 12:00")
    Clock.ahead = timedelta(0)
    clock_at("2026-12-30 12:00")
    wait_until(lambda: state(second)[0] == "2026-12-30 12:00")
    assert made == ["2027-12-30", "2026-12-30"]


def test_clock_that_jumps_years_ahead(app, owner, data_dir, clock_at, made, scheduler, monkeypatch):
    """The server started with an empty clock battery. APScheduler would list every minute since then in the memory."""
    clock_at("2026-12-30 12:00")
    second = scheduler(data_dir)
    wait_until(lambda: made)
    [job] = second.extensions["refurblog_jobs"].scheduler.get_jobs()
    looks, minutes = [], []
    monkeypatch.setattr(jobs, "_in_background", lambda *_args, **_options: looks.append(1))
    next_minute = type(job.trigger).get_next_fire_time
    monkeypatch.setattr(
        type(job.trigger), "get_next_fire_time", lambda *args: minutes.append(1) or next_minute(*args)
    )
    job.modify(next_run_time=job.next_run_time - timedelta(days=30))
    wait_until(lambda: looks)
    assert len(looks) == 1 and len(minutes) < 10


def test_warning_after_the_clock_was_set_back(app, owner, data_dir, clock_at, nas):
    clock_at("2027-12-30 12:00")
    second = create_app(data_dir)
    run_backup(second, clock_at("2026-12-28 12:00"))
    clock_at("2026-12-30 05:00")
    with second.app_context():
        assert jobs.warning_now(second) == "No backup since 28 December."


@pytest.mark.parametrize("command", [
    ["serve.py", "--app", "refurblog", "run", "--debug", "--port", "0"],
    ["-m", "gunicorn", "--workers", "1", "--threads", "4", "--bind", "127.0.0.1:0", "serve:create_app()"],
])
def test_server_really_makes_one_backup(tmp_path, data_dir, app, owner, command):
    """In a process of its own, with the reloader. It has missed its night, and the log shows one start."""
    (tmp_path / "serve.py").write_text(SERVE)
    log = tmp_path / "log"
    env = dict(os.environ) | {"REFURBLOG_DATA": str(data_dir), "PYTHONPATH": os.getcwd(), "PYTHONUNBUFFERED": "1"}
    with open(log, "w") as output:
        server = subprocess.Popen(
            [sys.executable, *command], cwd=tmp_path, env=env, stdout=output, stderr=output, start_new_session=True
        )
    try:
        wait_until(lambda: state(app)[0])
        time.sleep(1.5)  # A second one would start by now.
    finally:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait(20)
    assert len(list(data_dir.glob("backups/refurblog-*.db"))) == 1
    assert log.read_text().count("The nightly backups are on.") == 1, log.read_text()


def test_new_password_makes_no_backup(tmp_path, data_dir, app, owner):
    env = dict(os.environ) | {"REFURBLOG_DATA": str(data_dir), "PYTHONPATH": os.getcwd()}
    subprocess.run(
        [sys.executable, "-m", "flask", "--app", "refurblog", "new-password"], cwd=tmp_path, env=env, check=True,
        input=f"{PASSWORD} 2\n{PASSWORD} 2\n", text=True, capture_output=True,
    )
    assert state(app) == (None, None, "")


def test_server_stops_while_the_nas_hangs(tmp_path, data_dir, app, owner):
    """Restarting is what the page says to do, so a backup that hangs must not keep the server alive."""
    program = tmp_path / "hang.py"
    program.write_text(
        "import sys, threading, time\n"
        "from refurblog import create_app, jobs\n"
        "inside = threading.Event()\n"
        "jobs.make_backup = lambda *args: (inside.set(), time.sleep(60))\n"
        "create_app()\n"
        "assert inside.wait(20)\n"
        "print('hangs')\n"
    )
    env = dict(os.environ) | {"REFURBLOG_DATA": str(data_dir), "PYTHONPATH": os.getcwd()}
    run = subprocess.run(
        [sys.executable, str(program)], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=30
    )
    assert run.stdout == "hangs\n" and run.returncode == 0, run.stderr
    assert running_since(app) is None


# What the warning says


def settings(ok=None, tried=None, problem=""):
    return Settings(
        backup_ok_at=ok and to_saved(ok),
        backup_tried_at=(tried or ok) and to_saved(tried or ok),
        backup_problem=problem,
    )


def test_warning_texts(clock_at):
    now, night = clock_at("2026-12-30 09:00"), clock_at("2026-12-30 03:00")
    older, last_year = clock_at("2026-12-27 03:00"), clock_at("2025-12-27 03:00")
    up = clock_at("2026-12-20 12:00")
    for saved, expected in [
        (settings(night), ""),
        (settings(older), "No backup since 27 December."),
        (settings(last_year), "No backup since 27 December 2025."),
        (settings(older, now, NOT_THERE), f"No backup since 27 December. {NOT_THERE}"),
        (settings(night, now, NOT_THERE), f"The last backup did not work. {NOT_THERE}"),
        (settings(None, now, NOT_THERE), f"There is no backup yet. {NOT_THERE}"),
        (settings(), "There is no backup yet."),
    ]:
        assert backup_warning(saved, now, up) == expected


def test_warning_without_a_result(clock_at):
    """It shows two hours after a night that this app was there for."""
    up, saved = clock_at("2026-12-29 12:00"), settings(clock_at("2026-12-29 03:00"))
    assert backup_warning(saved, clock_at("2026-12-30 04:59"), up) == ""
    assert backup_warning(saved, clock_at("2026-12-30 05:00"), up) == "No backup since 29 December."


@pytest.mark.parametrize("ok", ["2026-12-29 03:00", None])
def test_start_after_3_gets_two_hours_too(clock_at, ok):
    """The missed backup runs right away, so a computer that is off at night does not warn every morning."""
    up, saved = clock_at("2026-12-30 09:00"), settings(ok and clock_at(ok))
    assert backup_warning(saved, up, up) == "" == backup_warning(saved, clock_at("2026-12-30 10:59"), up)
    late = backup_warning(saved, clock_at("2026-12-30 11:00"), up)
    # A new install only counts from the first 03:00 on.
    assert late == ("No backup since 29 December." if ok else "")


def test_warning_while_a_backup_hangs(clock_at):
    up, night = clock_at("2026-12-01 12:00"), clock_at("2026-12-30 03:00")
    saved = settings(clock_at("2026-12-29 03:00"))
    assert backup_warning(saved, clock_at("2026-12-30 04:59"), up, night) == ""
    assert backup_warning(saved, clock_at("2026-12-30 05:00"), up, night) == STUCK
    # Also one that was started by hand, after a good night.
    assert backup_warning(settings(night), clock_at("2026-12-30 16:00"), up, clock_at("2026-12-30 14:00")) == STUCK


def test_due_and_warning_do_not_need_the_app(clock_at):
    now = clock_at("2026-12-30 03:00")
    assert backup_due(settings(), now) and not backup_due(settings(now), now)
