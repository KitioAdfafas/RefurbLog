"""Saves devices and gives them their numbers.

Every function first ends the read that the login check left open, and then starts with a write.
That way SQLite lets saves at the same moment wait for each other instead of failing.
"""

from datetime import date

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from refurblog.models import NOT_HERE_YET, Device, NumberDay


def today() -> date:
    """The date on the server's clock. The TZ setting picks the time zone."""
    return date.today()


def add_device(db: Session, values: dict, form_key: str) -> int:
    """Save a new device and return its id. The same form sent twice adds one device."""
    db.rollback()
    device = Device(**values, form_key=form_key)
    try:
        if device.status in NOT_HERE_YET:
            device.got_on = None
        else:
            device.number = _next_number(db, device.got_on)
        db.add(device)
        db.flush()
        device_id = device.id  # After the commit this would be one more read, which could fail.
        db.commit()
    except IntegrityError:
        # This also gives the number back.
        db.rollback()
        first = db.scalar(select(Device.id).where(Device.form_key == form_key))
        if first is None:
            raise
        return first
    return device_id


def change_device(db: Session, device_id: int, values: dict) -> bool:
    """Change a device. Its number stays. Returns False if the device is gone."""
    db.rollback()
    # This changes nothing, but from here on nobody else can save until this is done.
    if not db.execute(update(Device).where(Device.id == device_id).values(id=Device.id)).rowcount:
        db.rollback()
        return False
    device = db.get(Device, device_id)
    for name, value in values.items():
        getattr(device, name)  # A misspelled name stops here instead of being ignored.
        setattr(device, name, value)
    try:
        if device.number is None and device.status not in NOT_HERE_YET:
            with db.no_autoflush:
                device.number = _next_number(db, device.got_on)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return True


def delete_device(db: Session, device_id: int) -> None:
    """Delete a device for good. Its number stays used."""
    db.rollback()
    db.execute(delete(Device).where(Device.id == device_id))
    db.commit()


def _next_number(db: Session, day: date) -> str:
    """The date and that day's next counter, such as 20261224-01."""
    first = insert(NumberDay).values(day=day, last=1)
    counter = db.scalar(
        first.on_conflict_do_update(
            index_elements=[NumberDay.day], set_={"last": NumberDay.last + 1}
        ).returning(NumberDay.last)
    )
    return f"{day:%Y%m%d}-{counter:02}"
