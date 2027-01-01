"""Which reminders go into the daily email, and its text."""

from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from refurblog.clock import from_saved, last_time
from refurblog.device_text import day_text
from refurblog.models import Device, Settings
from refurblog.reminders import due_devices, due_on

EMAIL_HOUR = 9
REMIND_AGAIN = timedelta(days=7)
TRY_AGAIN = timedelta(hours=1)


def email_waits(settings: Settings, now: datetime, starting: bool = False) -> bool:
    """If this is no time for an email: before 9, after the one of today, or too soon after one that failed.

    A start tries a failed one again right away.
    """
    day = now.astimezone().date()
    if last_time(now, EMAIL_HOUR).date() != day or settings.email_sent_on == day:
        return True
    tried = settings.email_tried_at and from_saved(settings.email_tried_at)
    # One from the future was tried while the clock was wrong.
    return not starting and bool(tried) and timedelta(0) <= now - tried < TRY_AGAIN


def to_email(devices: Iterable[Device], settings: Settings, day: date) -> list[Device]:
    """The due devices whose reminder was not in an email yet, or was ignored for a week."""
    return [device for device in due_devices(devices, settings, day) if _is_new(device, settings, day)]


def waiting_devices(db: Session, settings: Settings, day: date) -> list[Device]:
    """The devices in the database that belong in an email on this day."""
    return to_email(db.scalars(select(Device).where(Device.battery_on.is_not(None))), settings, day)


def email_text(devices: Sequence[Device]) -> tuple[str, str]:
    """The subject and the text of the email about these devices."""
    is_one = len(devices) == 1
    subject = f"RefurbLog: {len(devices)} {'device' if is_one else 'devices'} to charge"
    lines = [
        "This device needs charging:" if is_one else "These devices need charging:",
        "",
        *(_line(device) for device in devices),
        "",
        f"After charging {'it' if is_one else 'one'}, open RefurbLog, tap Charged and type the new percentage.",
    ]
    return subject, "\n".join(lines) + "\n"


def _is_new(device: Device, settings: Settings, day: date) -> bool:
    last = device.emailed_on
    # One from the future was sent while the clock was wrong. One from before it was due was about an older wait.
    return last is None or last > day or day - last >= REMIND_AGAIN or last < due_on(device, settings)


def _line(device: Device) -> str:
    name = " ".join(device.name.split())  # A line break could look like one more device.
    return f"- {name} ({device.number}): {device.battery_percent}% on {day_text(device.battery_on)}"
