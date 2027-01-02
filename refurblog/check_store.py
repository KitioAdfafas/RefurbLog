"""Saves the test checklist and the checkmarks of a device.

As in device_store, every function ends the read that is still open and then starts with a write.
Each returns False if the device is gone.
"""

from collections.abc import Mapping
from datetime import date

from sqlalchemy.orm import Session

from refurblog.device_store import start_change, today
from refurblog.models import CHECKS, MARKS, RESULTS, Check, Device


class CheckDoesNotFit(ValueError):
    """The device has no such item, for example because its type was changed in the meantime.

    Or the item cannot have this result, or the result has no date.
    """


def set_result(db: Session, device_id: int, item: str, result: str, day: date | None = None) -> bool:
    """Save pass, fail or not_tested with this date, or with today's. The note stays."""
    device = _start(db, device_id, item, CHECKS)
    if device is None:
        return False
    return _save(db, device, item, result, _saved(device, item).note, day or today())


def set_note(db: Session, device_id: int, item: str, note: str) -> bool:
    """Save the note of an item. Its result and date stay. An empty text removes the note."""
    device = _start(db, device_id, item, CHECKS)
    if device is None:
        return False
    check = _saved(device, item)
    return _save(db, device, item, check.result, note, check.checked_on)


def set_mark(db: Session, device_id: int, item: str, done: bool, day: date | None = None) -> bool:
    """Set a checkmark with this date, or with today's, or undo it. One that is set already keeps its date."""
    device = _start(db, device_id, item, MARKS)
    if device is None:
        return False
    check = _saved(device, item)
    return _save(db, device, item, "done" if done else "not_tested", check.note, check.checked_on or day or today())


def put_check(db: Session, device: Device, item: str, result: str, note: str, day: date | None) -> Check:
    """Give an item or a checkmark this result, note and date. Raises CheckDoesNotFit if that cannot be.

    One that is not tested has no date. One that says nothing any more needs no row.
    """
    results = RESULTS if item in CHECKS[device.type] else ("done", "not_tested")
    if item not in CHECKS[device.type] | MARKS[device.type] or result not in results:
        raise CheckDoesNotFit
    if result == "not_tested":
        day = None
    elif day is None:
        raise CheckDoesNotFit
    check = _saved(device, item)
    check.result, check.note, check.checked_on = result, note, day
    is_saved, says_something = check in device.checks, result != "not_tested" or bool(note)
    # The list of the device stays right this way, so the same item can come again before the commit.
    if says_something and not is_saved:
        device.checks.append(check)
    elif is_saved and not says_something:
        device.checks.remove(check)
        db.flush()  # Otherwise the same item could come again before this row is gone.
    # A new one is not flushed: an import has thousands, and that would more than double its time.
    return check


def _start(db: Session, device_id: int, item: str, lists: Mapping[str, Mapping[str, str]]) -> Device | None:
    """The device to change, or None if it is gone."""
    if not start_change(db, Device, device_id):
        return None
    device = db.get(Device, device_id)
    if item not in lists[device.type]:
        db.rollback()
        raise CheckDoesNotFit
    return device


def _saved(device: Device, item: str) -> Check:
    """The saved item, or a new one that is not in the list of the device yet."""
    check = next((check for check in device.checks if check.item == item), None)
    return check or Check(item=item, result="not_tested", note="")


def _save(db: Session, device: Device, item: str, result: str, note: str, day: date | None) -> bool:
    try:
        put_check(db, device, item, result, note, day)
    except CheckDoesNotFit:
        db.rollback()
        raise
    db.commit()
    return True
