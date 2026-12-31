"""When a device that was put away needs charging. A reminder is never saved, only worked out."""

from calendar import monthrange
from collections.abc import Iterable
from datetime import date, timedelta

from refurblog.models import LOW_BATTERY, NOT_HERE_YET, Device, Settings

# These are not here yet, or are not waiting for a buyer any more.
NO_REMINDERS = (*NOT_HERE_YET, "kept", "sold", "for_parts")


def can_remind(device: Device) -> bool:
    """If this device can have reminders at all."""
    return device.number is not None and device.status not in NO_REMINDERS


def due_on(device: Device, settings: Settings) -> date | None:
    """The day it needs charging. None if there is no percentage yet, or if it has no reminders."""
    if device.battery_on is None or not device.remind or not can_remind(device):
        return None
    if device.battery_percent < LOW_BATTERY:
        return device.battery_on + timedelta(days=settings.low_wait_days)
    return _months_later(device.battery_on, settings.high_wait_months)


def due_devices(devices: Iterable[Device], settings: Settings, day: date) -> list[Device]:
    """The devices that need charging on this day. The one that waits longest is first."""
    waiting = [(due, device.id, device) for device in devices if (due := due_on(device, settings)) and due <= day]
    return [device for *_, device in sorted(waiting, key=lambda row: row[:2])]


def _months_later(day: date, months: int) -> date:
    """The same day of a later month, or its last day if that month is shorter."""
    years, month = divmod(day.month - 1 + months, 12)
    year, month = day.year + years, month + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))
