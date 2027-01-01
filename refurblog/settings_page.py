"""The Settings page: the waiting times of the charging reminders, the emails, the backups, and the home currency."""

import os
import re

from flask import Blueprint, Flask, Response, current_app, redirect, render_template, request, url_for

from refurblog import clock
from refurblog.backup_state import BACKUP_HOUR, last_backup_text
from refurblog.backups import KEEP, BackupProblem, OtherBackups, restore_steps
from refurblog.database import get_db, get_settings
from refurblog.device_text import day_text
from refurblog.jobs import (
    OwnDisk,
    backup_now,
    data_dir_of,
    is_on_same_disk,
    last_try,
    running_since,
    save_folder,
    send_test,
    warning_now,
)
from refurblog.mail import PORT, MailProblem, read_setup
from refurblog.models import CURRENCIES, LOW_BATTERY, Settings
from refurblog.reminder_mail import waiting_devices
from refurblog.settings_store import change_currency, change_waits, currency_locked
from refurblog.typed import Typed

# The database has the same limits.
MOST_DAYS = 30
MOST_MONTHS = 12
LONGEST_FOLDER = 1000

settings_page = Blueprint("settings_page", __name__)


def init_settings_page(app: Flask) -> None:
    """Give the app its Settings page."""
    app.register_blueprint(settings_page)


@settings_page.get("/settings")
def show():
    """Everything that can be set."""
    return settings_page_text()


@settings_page.post("/settings/reminders")
def save_waits():
    """Change how long a device can wait before it needs charging."""
    typed = Typed(request.form)
    low_days = _whole_number(typed, "low_wait_days", MOST_DAYS)
    high_months = _whole_number(typed, "high_wait_months", MOST_MONTHS)
    if typed.errors:
        return settings_page_text(typed.errors, _typed("low_wait_days", "high_wait_months")), 422
    change_waits(get_db(), low_days, high_months)
    return redirect(url_for("settings_page.show"))


@settings_page.post("/settings/currency")
def save_currency():
    """Change the home currency, as long as there is no price."""
    typed = Typed(request.form)
    currency = typed.pick("currency", CURRENCIES, "Pick your home currency.")
    if typed.errors:
        return settings_page_text(typed.errors, _typed("currency")), 422
    if not change_currency(get_db(), currency):
        message = "The home currency was not changed, because a price was saved in the meantime."
        return settings_page_text(message=message), 409
    return redirect(url_for("settings_page.show"))


@settings_page.post("/settings/backup-folder")
def save_backup_folder():
    """Check a backup folder and use it from now on. After a problem the old one stays."""
    typed = Typed(request.form)
    folder = typed.text("backup_folder", LONGEST_FOLDER)
    if typed.errors:
        return settings_page_text(typed.errors, _typed("backup_folder")), 422
    # An answer only counts for the folder that the question was about.
    own_disk, take_over = (request.form.get(name) == folder for name in ("own_disk", "take_over"))
    try:
        save_folder(current_app, folder, take_over, own_disk)
    except BackupProblem as problem:
        ask = {OwnDisk: "own_disk", OtherBackups: "take_over"}.get(type(problem), "")
        shown = {"backup_folder": folder, "ask": ask, "own_disk": folder if own_disk else ""}
        return settings_page_text({"backup_folder": problem.text}, shown), 422
    return redirect(url_for("settings_page.show", _anchor="backups"))


@settings_page.post("/settings/backup")
def back_up():
    """Start a backup now. The page then shows how it goes."""
    # A thread cannot use the short name of the app, which only means something inside a request.
    backup_now(current_app._get_current_object(), request.form.get("seen"))
    return redirect(url_for("settings_page.show", _anchor="backups"))


@settings_page.post("/settings/test-email")
def send_test_email():
    """Send a test email and say how it went."""
    setup, _ = read_setup(os.environ)
    if setup is None:  # The page was open since before a restart.
        return settings_page_text(), 409
    try:
        send_test(current_app)
    except MailProblem as problem:
        return settings_page_text(test_email={"test_problem": problem.text}), 502
    return settings_page_text(test_email={"test_sent": True})


@settings_page.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then does not bring back old values."""
    response.headers["Cache-Control"] = "no-store"
    return response


def settings_page_text(
    errors: dict | None = None, typed: dict | None = None, message: str = "", test_email: dict | None = None
) -> str:
    """The whole page. Every field that is not in `typed` shows what is saved.

    `errors` has a message for every field with a mistake, and `message` is shown above everything.
    `test_email` says how the test email went.
    """
    settings = get_settings()
    saved = {
        "low_wait_days": settings.low_wait_days,
        "high_wait_months": settings.high_wait_months,
        "currency": settings.home_currency,
        "backup_folder": settings.backup_folder,
    }
    return render_template(
        "settings.html",
        typed=saved | (typed or {}),
        errors=errors or {},
        message=message,
        home=settings.home_currency,
        locked=currency_locked(get_db()),
        low_battery=LOW_BATTERY,
        email=_about_email(settings) | (test_email or {}),
        backup=_about_backups(settings),
    )


def _about_email(settings: Settings) -> dict:
    """What the Email box says. The password stays out of it."""
    setup, missing = read_setup(os.environ)
    return {
        "to": setup.to if setup else "",
        "gaps": _gaps_text(missing),
        "last": day_text(settings.email_sent_on) if settings.email_sent_on else "none yet",
        "problem": settings.email_problem,
        "tries_again": bool(settings.email_problem and waiting_devices(get_db(), settings, clock.now().date())),
    }


def _gaps_text(missing: list[str]) -> str:
    """What is missing in the .env file, or wrong with it, in whole sentences."""
    sentences = []
    *most, last = [name for name in missing if name != PORT] or [""]
    if last:
        names = f"{', '.join(most)} and {last} are" if most else f"{last} is"
        sentences.append(f"{names} missing in the .env file.")
    if PORT in missing:
        sentences.append(f"{PORT} has to be a number, such as 587.")
    return " ".join(sentences)


def _about_backups(settings: Settings) -> dict:
    """What the Backups box says. Nothing here looks at the backup folder, because a NAS can hang."""
    folder = settings.backup_folder
    steps = restore_steps(data_dir_of(current_app), folder)
    return {
        "folder": folder,
        "warning": warning_now(current_app),
        "is_running": running_since(current_app) is not None,
        "last": last_backup_text(settings, clock.now()),
        "last_try": last_try(settings),
        "on_same_disk": is_on_same_disk(current_app, folder),
        "hour": BACKUP_HOUR,
        "keep": KEEP,
        "steps": re.split(r"\n\d+\. ", steps)[1:],
    }


def _whole_number(typed: Typed, name: str, most: int) -> int:
    """A whole number from 1 to `most`. After a mistake there is a message, and the number means nothing."""
    text = typed.text(name)
    number = int(text) if re.fullmatch(r"\d{1,9}", text) else 0
    if not 1 <= number <= most:
        typed.errors[name] = f"Type a whole number from 1 to {most}."
    return number


def _typed(*names: str) -> dict[str, str]:
    """What was typed in these fields, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in names}
