"""Saves how full the battery of a device is, and if it has reminders.

As in device_store, every function ends the read that is still open and then starts with a write.
Each returns False if the device is gone.
"""

from sqlalchemy.orm import Session

from refurblog.device_store import set_values, start_change, today
from refurblog.models import Device
from refurblog.reminders import can_remind


class BatteryDoesNotFit(ValueError):
    """The device has no reminders any more, for example because it was sold in the meantime."""


def set_battery(db: Session, device_id: int, percent: int) -> bool:
    """Save the percentage with today's date. That starts the timer again, also for the emails."""
    return _change(db, device_id, {"battery_percent": percent, "battery_on": today(), "emailed_on": None})


def set_remind(db: Session, device_id: int, on: bool) -> bool:
    """Turn the reminders of a device on or off. Its percentage and date stay."""
    return _change(db, device_id, {"remind": on})


def _change(db: Session, device_id: int, values: dict) -> bool:
    if not start_change(db, Device, device_id):
        return False
    device = db.get(Device, device_id)
    if not can_remind(device):
        db.rollback()
        raise BatteryDoesNotFit
    set_values(device, values)
    db.commit()
    return True
