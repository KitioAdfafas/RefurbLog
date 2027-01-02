"""Runs the nightly backup, the one that is asked for in Settings, and the daily email with the reminders.

The scheduler only looks every minute. If a backup or an email is due is in the database, so a late minute, a restart
or a second process never makes one more. Each has its own lock, which keeps two from running at the same time, and its
own thread, so a NAS that hangs does not stop the email.
"""

import fcntl
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from threading import Event, Thread

import click
from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask
from flask.cli import ScriptInfo
from flask.helpers import get_debug_flag
from sqlalchemy import select

from refurblog import backups, clock
from refurblog.backup_state import backup_due, backup_warning
from refurblog.backups import (
    DID_NOT_WORK,
    KEY_FILE,
    MARK,
    NO_ANSWER,
    BackupProblem,
    choose_folder,
    make_backup,
    on_same_disk,
)
from refurblog.clock import from_saved, to_saved
from refurblog.database import get_db, get_settings
from refurblog.device_store import start_change
from refurblog.mail import MailProblem, read_setup, send
from refurblog.models import Device, Settings
from refurblog.reminder_mail import email_text, email_waits, waiting_devices

LOCK_FILE = ".backup.lock"
EMAIL_LOCK_FILE = ".email.lock"
LOOK_EVERY = timedelta(minutes=1)
DOUBLE_TAP = timedelta(minutes=1)
OWN_DISK = "This folder is on this computer's own disk. If it should be a NAS, it is not connected right now."

TEST_ACCEPT_LIMIT = 60  # seconds, because a page waits for it
TEST_SUBJECT = "RefurbLog: test email"
TEST_TEXT = "This is a test email from RefurbLog. Your charging reminders will come to this address.\n"

logger = logging.getLogger(__name__)


class OwnDisk(BackupProblem):
    """The folder is not on another disk. It may still be what was meant."""


@dataclass(frozen=True)
class Result:
    """How a backup to this folder went. The problem is empty if it worked."""

    typed: str
    tried: datetime
    problem: str


@dataclass(frozen=True)
class DueEmail:
    """An email with reminders. `charged` has the percentage and its date for the id of every device in it."""

    subject: str
    text: str
    charged: dict[int, tuple[int, date]]


@dataclass(frozen=True)
class EmailResult:
    """How sending this email went. The problem is empty if it worked."""

    email: DueEmail
    tried: datetime
    problem: str


@dataclass
class Jobs:
    """What this process knows about the backups and emails, besides what is saved."""

    data_dir: Path
    started_at: datetime  # From here on it could make backups, so there was a password too.
    scheduler: BackgroundScheduler | None = None
    unsaved: Result | None = None  # from while the database could not be written to
    unsaved_email: EmailResult | None = None  # the same for an email
    same_disk: dict[str, bool] = field(default_factory=dict)  # for a folder that was typed, if it was looked up


class Scheduler(BackgroundScheduler):
    """Also goes on after the clock was wrong. If it is set back, the normal one sleeps until the old time comes again.
    If it jumps ahead by years, the normal one fills the memory with every minute since then.
    """

    def _process_jobs(self) -> float:
        most = LOOK_EVERY.total_seconds()
        now = datetime.now(timezone.utc)
        for job in self.get_jobs():
            if not now - timedelta(days=1) < job.next_run_time < now + 2 * LOOK_EVERY:
                job.modify(next_run_time=now)
        wait = super()._process_jobs()
        # This wait does not depend on the clock, so it always ends.
        return most if wait is None else min(wait, most)


def start_jobs(app: Flask, data_dir: Path, run: bool = True) -> None:
    """Look every minute if a backup or an email is due.

    The first look is right away, and the start does not wait for it. Without `run` nothing is ever started,
    and nobody is told that a backup is missing.
    """
    jobs = Jobs(data_dir, clock.now())
    app.extensions["refurblog_jobs"] = jobs
    app.add_template_global(partial(warning_now, app) if run else lambda: "", "backup_warning")
    if not run or not belongs_here():
        return
    # UTC, so that it never skips or repeats an hour. Only clock.now() knows the time zone of the server.
    # Without these settings it drops a job that is late, such as after the computer slept.
    options = {"misfire_grace_time": None, "coalesce": True, "max_instances": 1}
    jobs.scheduler = Scheduler(timezone=timezone.utc, daemon=True, job_defaults=options)
    jobs.scheduler.add_job(_look, "interval", seconds=LOOK_EVERY.total_seconds(), args=[app])
    jobs.scheduler.start()
    _in_background(_first_look, app)
    logger.info("The nightly backups are on.")


def belongs_here() -> bool:
    """If this process should run the jobs. Not a command such as new-password, and not the reloader itself."""
    context = click.get_current_context(silent=True)
    if context is None or context.find_object(ScriptInfo) is None:
        return True  # This is not the flask command, but a server such as gunicorn.
    if context.info_name != "run":
        return False
    reload = context.params.get("reload")
    if reload is None:
        reload = get_debug_flag()
    # The reloader starts the app in a second process, and this is how that one can tell.
    return not reload or os.environ.get("WERKZEUG_RUN_MAIN") == "true"


def run_backup(
    app: Flask,
    now: datetime,
    asked: bool = False,
    starting: bool = False,
    seen: str | None = None,
    has_begun: Event | None = None,
) -> None:
    """Make a backup if one is due and none is running, and save how it went. This never raises an error.

    `asked` makes one that is not due. `seen` is the last try that the page showed when it was asked for.
    """
    jobs = _jobs(app)
    question = (app, now, asked, starting, seen)
    try:
        # The lock is only taken for a backup, so that a look never stands in the way of one.
        if _due_folder(*question) is None:
            return
        with alone(jobs.data_dir / LOCK_FILE) as is_free:
            typed = _due_folder(*question) if is_free else None  # Another one may have finished by now.
            if typed is None:
                return
            _note_start(jobs, now)
            if has_begun:
                has_begun.set()
            try:
                jobs.unsaved = Result(typed, now, _try_backup(jobs.data_dir, typed, now))
                _save_result(app)
            finally:
                _note_start(jobs, None)
        _look_up_disk(jobs, typed)
    except Exception:
        logger.exception("Something went wrong around a backup.")
    finally:
        if has_begun:
            has_begun.set()


def run_email(app: Flask, now: datetime, starting: bool = False) -> None:
    """Send the daily email if something is due, and save how it went. This never raises an error."""
    jobs = _jobs(app)
    try:
        if _due_email(app, now, starting) is None:
            return
        with alone(jobs.data_dir / EMAIL_LOCK_FILE) as is_free:
            email = _due_email(app, now, starting) if is_free else None  # Another one may have sent it by now.
            setup, _ = read_setup(os.environ)
            if email is None or setup is None:
                return
            problem = ""
            try:
                send(setup, email.subject, email.text)
            except MailProblem as error:
                problem = error.text
            jobs.unsaved_email = EmailResult(email, now, problem)
            _save_email_result(app)
    except Exception:
        logger.exception("Something went wrong around an email.")


def send_test(app: Flask) -> None:
    """Send a test email, or raise a MailProblem. It does not count as the email of today.

    If it worked, an email that failed is tried again within a minute.
    """
    setup, _ = read_setup(os.environ)
    if setup is None:
        raise MailProblem("email is not set up")
    send(setup, TEST_SUBJECT, TEST_TEXT, TEST_ACCEPT_LIMIT)
    try:
        with app.app_context():
            db = get_db()
            start_change(db, Settings, 1)
            settings = get_settings()
            settings.email_tried_at, settings.email_problem = None, ""
            db.commit()
    except Exception:  # It was sent all the same. An email that failed then waits for its normal hour.
        logger.exception("The result of the test email could not be saved.")


def backup_now(app: Flask, seen: str | None = None) -> None:
    """Start a backup, unless one is running. This does not wait for its end, only until the page can show it."""
    has_begun = Event()
    _in_background(run_backup, app, clock.now(), asked=True, seen=seen, has_begun=has_begun)
    has_begun.wait(10)


def running_since(app: Flask) -> datetime | None:
    """When the backup was started that is running now, also by another process."""
    file = _jobs(app).data_dir / LOCK_FILE
    try:
        started = file.read_text()
        if not started:
            return None
        with alone(file) as is_free:
            if is_free:  # Its process was stopped in the middle, and left this behind.
                file.write_text("")
                return None
        return datetime.fromisoformat(started).astimezone()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.exception("It is not clear if a backup is running.")
        return None


def warning_now(app: Flask) -> str:
    """What is wrong with the backups right now, or nothing. Only for pages that need a login."""
    jobs, settings = _jobs(app), get_settings()
    unsaved = jobs.unsaved
    problem = unsaved.problem if unsaved and unsaved.typed == settings.backup_folder else ""
    return backup_warning(settings, clock.now(), jobs.started_at, running_since(app), problem)


def data_dir_of(app: Flask) -> Path:
    return _jobs(app).data_dir


def last_try(settings: Settings) -> str:
    """The last try as a text, to tell if there was another one."""
    return settings.backup_tried_at.isoformat() if settings.backup_tried_at else ""


def is_on_same_disk(app: Flask, typed: str) -> bool:
    """If the backups are on the disk with the data, as far as it is known. This does not look at the folder."""
    return not typed or _jobs(app).same_disk.get(typed, False)


def save_folder(app: Flask, typed: str, take_over: bool = False, own_disk: bool = False) -> None:
    """Check a folder and use it from now on, or raise a BackupProblem and keep the old one.

    `take_over` accepts one with the backups of another RefurbLog, and `own_disk` one that is not on another disk.
    """
    jobs = _jobs(app)
    if typed:
        # This has to come before the mark. An empty mount folder with a mark would pass for the NAS.
        is_own, same_disk = _in_time(lambda: _look_at_disk(jobs.data_dir, typed))
        if is_own and not own_disk:
            raise OwnDisk(OWN_DISK)
        choose_folder(jobs.data_dir, typed, take_over)
        jobs.same_disk[typed] = same_disk
    with app.app_context():
        db = get_db()
        start_change(db, Settings, 1)
        settings = get_settings()
        settings.backup_folder = typed
        settings.backup_tried_at = None  # After a problem, the next look tries it again.
        db.commit()


@contextmanager
def alone(file: Path) -> Iterator[bool]:
    """Take the lock in this file, or say that somebody else has it. It also ends when its process does."""
    handle = os.open(file, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            is_free = True
        except BlockingIOError:
            is_free = False
        yield is_free
    finally:
        os.close(handle)


def _jobs(app: Flask) -> Jobs:
    return app.extensions["refurblog_jobs"]


def _look(app: Flask) -> None:
    """One look of the scheduler. It never waits for a backup or an email, so the next one is always on time."""
    _in_background(_look_for_both, app, clock.now())


def _look_for_both(app: Flask, now: datetime) -> None:
    _in_background(run_email, app, now)
    run_backup(app, now)


def _first_look(app: Flask) -> None:
    _in_background(run_email, app, clock.now(), starting=True)
    run_backup(app, clock.now(), starting=True)
    with app.app_context():
        settings = get_settings()
        typed = settings.backup_folder if settings else ""
    try:
        _look_up_disk(_jobs(app), typed)
    except OSError:
        logger.exception("The disk of the backup folder is not known.")


def _in_background(work: Callable, *args, **options) -> None:
    # A daemon does not keep the server from stopping while a NAS hangs.
    Thread(target=work, args=args, kwargs=options, daemon=True).start()


def _due_folder(app: Flask, now: datetime, asked: bool, starting: bool, seen: str | None) -> str | None:
    """The folder that needs a backup now, as it was typed. None if nothing is due."""
    jobs = _jobs(app)
    _save_result(app)
    with app.app_context():
        settings = get_settings()
        if settings is None:  # Nobody has set a password yet.
            jobs.started_at = now
            return None
        jobs.started_at = min(jobs.started_at, now)  # It is later than now if the clock was set back.
        typed, tried = settings.backup_folder, settings.backup_tried_at
        if asked:
            is_new = tried and seen is not None and seen != last_try(settings)
            is_second_tap = is_new and now - from_saved(tried) < DOUBLE_TAP
            return None if is_second_tap else typed
        # Without a key, this data came from a backup. Trying it is what tells that the backups wait.
        was_restored = typed and not (jobs.data_dir / KEY_FILE).exists()
        return typed if was_restored or backup_due(settings, now, starting) else None


def _try_backup(data_dir: Path, typed: str, now: datetime) -> str:
    """Make the backup. Returns the problem, or nothing if it worked."""
    try:
        make_backup(data_dir, typed, now.astimezone().date())
    except BackupProblem as problem:
        logger.error("There is no new backup: %s", problem.text)
        return problem.text
    except Exception:
        logger.exception("The backup did not work.")
        return DID_NOT_WORK
    return ""


def _save_result(app: Flask) -> None:
    """Save how the last backup went. If that does not work, the next look does it before anything else."""
    jobs = _jobs(app)
    result = jobs.unsaved
    if result is None:  # Another look has just saved it.
        return
    with app.app_context():
        db = get_db()
        if start_change(db, Settings, 1):
            settings = get_settings()
            # If another folder was saved in the meantime, this says nothing about it.
            if settings.backup_folder == result.typed:
                settings.backup_tried_at = to_saved(result.tried)
                settings.backup_problem = result.problem
                if not result.problem:
                    settings.backup_ok_at = to_saved(result.tried)
            db.commit()
    jobs.unsaved = None


def _due_email(app: Flask, now: datetime, starting: bool) -> DueEmail | None:
    """The email that has to go out now, or None. Nothing is read from the database any more once this returns."""
    _save_email_result(app)
    if read_setup(os.environ)[0] is None:
        return None
    with app.app_context():
        settings = get_settings()
        if settings is None or email_waits(settings, now, starting):  # Without settings, nobody has set a password yet.
            return None
        devices = waiting_devices(get_db(), settings, now.astimezone().date())
        if not devices:
            return None
        sent = {device.id: (device.battery_percent, device.battery_on) for device in devices}
        return DueEmail(*email_text(devices), sent)


def _save_email_result(app: Flask) -> None:
    """Save how the last email went. If that does not work, the next look does it before anything else.

    So an email that was sent never goes out again.
    """
    jobs = _jobs(app)
    result = jobs.unsaved_email
    if result is None:
        return
    day = result.tried.astimezone().date()
    with app.app_context():
        db = get_db()
        if start_change(db, Settings, 1):
            settings = get_settings()
            settings.email_tried_at = to_saved(result.tried)
            settings.email_problem = result.problem
            if not result.problem:
                settings.email_sent_on = day
                for device in db.scalars(select(Device).where(Device.id.in_(result.email.charged))):
                    # If it was charged in the meantime, this email was about the time before that.
                    if (device.battery_percent, device.battery_on) == result.email.charged[device.id]:
                        device.emailed_on = day
            db.commit()
    if jobs.unsaved_email is result:  # Another thread can have a newer one by now.
        jobs.unsaved_email = None


def _look_up_disk(jobs: Jobs, typed: str) -> None:
    """Remember if this folder is on the disk with the data. Without the mark, it is not the folder but its place."""
    if typed and (Path(typed) / MARK).is_file():
        jobs.same_disk[typed] = on_same_disk(jobs.data_dir, Path(typed))


def _note_start(jobs: Jobs, now: datetime | None) -> None:
    """Note in the lock file when this backup was started, for the pages of every process."""
    try:
        (jobs.data_dir / LOCK_FILE).write_text(now.isoformat() if now else "")
    except OSError:  # The backup itself is more important.
        logger.exception("The start of the backup could not be noted.")


def _look_at_disk(data_dir: Path, typed: str) -> tuple[bool, bool]:
    """If this folder is on the disk of this computer, and if that is the one with the data."""
    folder = Path(typed).resolve()
    if not typed.startswith("/") or not folder.is_dir() or data_dir.resolve() in (folder, *folder.parents):
        return False, False  # It cannot be used at all, and choose_folder says why.
    same_disk = on_same_disk(data_dir, folder)
    return same_disk or on_same_disk(Path("/"), folder), same_disk


def _in_time(work: Callable):
    """The answer of this work, or a BackupProblem if the folder does not answer. Then it hangs on its own."""
    answers = []

    def run():
        try:
            answers.append((work(), None))
        except Exception as error:
            logger.exception("The folder could not be checked.")
            answers.append((None, error))

    thread = Thread(target=run, daemon=True)
    thread.start()
    thread.join(backups.ANSWER_WAIT)
    if not answers:
        raise BackupProblem(NO_ANSWER)
    [(answer, error)] = answers
    if error:
        raise BackupProblem(DID_NOT_WORK) from error
    return answer
