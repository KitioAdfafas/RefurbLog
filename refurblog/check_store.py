"""Saves the test checklist and the checkmarks of a device.

As in device_store, every function ends the read that is still open and then starts with a write.
Each returns False if the device is gone.
"""

from collections.abc import Mapping

from sqlalchemy.orm import Session

from refurblog.device_store import start_change, today
from refurblog.models import CHECKS, MARKS, Check, Device


class CheckDoesNotFit(ValueError):
    """The device has no such item, for example because its type was changed in the meantime."""


def set_result(db: Session, device_id: int, item: str, result: str) -> bool:
    """Save pass, fail or not_tested with today's date. The note stays."""
    check = _start(db, device_id, item, CHECKS)
    if check is None:
        return False
    check.result = result
    check.checked_on = None if result == "not_tested" else today()
    return _finish(db, check)


def set_note(db: Session, device_id: int, item: str, note: str) -> bool:
    """Save the note of an item. Its result and date stay. An empty text removes the note."""
    check = _start(db, device_id, item, CHECKS)
    if check is None:
        return False
    check.note = note
    return _finish(db, check)


def set_mark(db: Session, device_id: int, item: str, done: bool) -> bool:
    """Set a checkmark with today's date, or undo it. One that is set already keeps its date."""
    check = _start(db, device_id, item, MARKS)
    if check is None:
        return False
    if not done:
        check.result, check.checked_on = "not_tested", None
    elif check.result != "done":
        check.result, check.checked_on = "done", today()
    return _finish(db, check)


def _start(db: Session, device_id: int, item: str, lists: Mapping[str, Mapping[str, str]]) -> Check | None:
    """The saved item to change, or a new one. None if the device is gone."""
    if not start_change(db, Device, device_id):
        return None
    device = db.get(Device, device_id)
    if item not in lists[device.type]:
        db.rollback()
        raise CheckDoesNotFit
    check = next((check for check in device.checks if check.item == item), None)
    return check or Check(device_id=device_id, item=item, result="not_tested", note="")


def _finish(db: Session, check: Check) -> bool:
    """Save the item. One that says nothing any more needs no row."""
    if check.result != "not_tested" or check.note:
        db.add(check)
    elif check.id is not None:
        db.delete(check)
    db.commit()
    return True
