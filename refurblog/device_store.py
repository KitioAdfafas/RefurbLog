"""Saves devices and gives them their numbers.

Every function first ends the read that the login check left open, and then starts with a write.
That way SQLite lets saves at the same moment wait for each other instead of failing.

The functions that start with new_, put_ or keep_, here and in the other stores, are the exception. They work
inside a transaction that is already open, so that many of them can be saved together. They never commit, roll
back or remember a rate. After an error, the caller has to roll back. Lists that were read before, such as the
parts of a device, are only right again after expire_all.
"""

import hashlib
import re
from collections import defaultdict
from datetime import date, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, object_session, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from refurblog.models import (
    NOT_HERE_YET,
    NOT_IN_YET,
    PRICE,
    PRICE_COLUMNS,
    SALE_COLUMNS,
    Base,
    Cost,
    Device,
    Lot,
    NumberDay,
    Part,
)
from refurblog.money import is_even, split_evenly
from refurblog.photo_files import photos_removed
from refurblog.rates import remember_rate


class SaleDoesNotFit(ValueError):
    """The device would have a sale without a price or a number, or one from before it came."""


class PartDoesNotFit(ValueError):
    """This cannot be done with the part or the device from where it is now."""


class DeviceChanged(Exception):
    """The device is not what the page showed any more."""


class PartsElsewhere(ValueError):
    """The device cannot be deleted, because the cost of another one or of the stock comes from its parts."""


def today() -> date:
    """The date on the server's clock. The TZ setting picks the time zone."""
    return date.today()


def every_part(db: Session) -> list[Part]:
    """All parts with their moves, the oldest first, in one read."""
    return list(db.scalars(select(Part).options(joinedload(Part.moves)).order_by(Part.id)).unique())


def every_device(db: Session, parts: list[Part] | None = None) -> list[Device]:
    """All devices, newest first, with everything that sums.py needs, in a few reads and not one per device.

    `parts` is the answer of every_part, for a page that needs both. Without it, that is one more read here.
    """
    parts = every_part(db) if parts is None else parts
    costs = selectinload(Device.lot).selectinload(Lot.costs), selectinload(Device.costs)
    devices = list(db.scalars(select(Device).options(*costs).order_by(Device.id.desc())))
    # Everything is here already, so these lists do not have to be read again.
    in_lot, inside, taken_out = defaultdict(list), defaultdict(list), defaultdict(list)
    for device in reversed(devices):
        in_lot[device.lot].append(device)
    for part in parts:
        inside[part.device_id].append(part)
        for move in part.moves:
            set_committed_value(move, "part", part)
            taken_out[move.device_id].append(move)
    for device in devices:
        set_committed_value(device, "parts", inside[device.id])
        set_committed_value(device, "taken_out", sorted(taken_out[device.id], key=lambda move: move.id))
        if device.lot:
            set_committed_value(device.lot, "devices", in_lot[device.lot])
    return devices


def add_device(db: Session, values: dict, form_key: str) -> int:
    """Save a new device and return its id. The same form sent twice adds one device."""
    db.rollback()
    try:
        device = new_device(db, values, form_key)
        device_id = device.id  # After the commit this would be one more read, which could fail.
        if device.price_cents is not None:
            remember_rate(db, device.currency, device.rate)
        db.commit()
    except IntegrityError:
        # This also gives the number back.
        db.rollback()
        first = db.scalar(select(Device.id).where(Device.form_key == form_key))
        if first is None:
            raise
        return first
    return device_id


def new_device(db: Session, values: dict, form_key: str, number: str | None = None) -> Device:
    """Add a device. It gets the next number once it is here, or keeps the one it had in another RefurbLog.

    With a number it has been here, so it also needs the date. Raises ValueError without one.
    """
    device = Device(**values, form_key=form_key)
    if number is not None:
        if device.got_on is None:
            raise ValueError("A device with a number needs the date it arrived")
        keep_number(db, number)
        device.number = number
    elif device.status in NOT_HERE_YET:
        device.got_on = None
    else:
        device.number = next_number(db, device.got_on)
    db.add(device)
    db.flush()
    return device


def change_device(db: Session, device_id: int, values: dict) -> bool:
    """Change a device. Its number stays. Returns False if the device is gone.

    The price of a device in a lot only changes together with the lot. A device in the For parts pile stays
    there. A sold one stays sold until its sale is undone, and raises SaleDoesNotFit if the sale would no
    longer make sense.
    """
    if not start_change(db, Device, device_id):
        return False
    device = db.get(Device, device_id)
    if device.lot_id is not None:
        values = {name: value for name, value in values.items() if name not in PRICE_COLUMNS}
    if device.sold_on is not None or device.status == "for_parts":
        values = {name: value for name, value in values.items() if name != "status"}
    old_rate = device.currency, device.rate
    try:
        set_values(device, values)
        check_sale(device)
        if device.number is None and device.status not in NOT_HERE_YET:
            with db.no_autoflush:
                device.number = next_number(db, device.got_on)
        # An old device keeps its old rate, which must not become the last one again.
        if device.currency is not None and (device.currency, device.rate) != old_rate:
            remember_rate(db, device.currency, device.rate)
        db.commit()
    except (IntegrityError, SaleDoesNotFit):
        db.rollback()
        raise
    return True


def device_state(device: Device) -> str:
    """The same as long as its price, its sale, its costs, its parts and its photos have not changed.

    The costs of its lot and the other devices there count too, because the last device takes the lot with it.
    So does when they were sold, because their profit changes if they take over its share.
    """
    lot = device.lot
    rows = [[getattr(device, name) for name in PRICE_COLUMNS + SALE_COLUMNS]]
    rows += [[lot.id, lot.total_cents, *((other.id, other.sold_on) for other in lot.devices)]] if lot else []
    costs = [*device.costs, *(lot.costs if lot else ())]
    rows += [[cost.id, cost.amount_cents, cost.currency, cost.rate] for cost in costs]
    rows += [[part.id, part.state, *(getattr(part, name) for name in PRICE)] for part in device.parts]
    rows += [["photo", photo.id] for photo in device.photos]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def delete_device(db: Session, device_id: int, seen: str | None = None) -> None:
    """Delete a device for good, with its own costs, parts, test results and photos. Its number stays used.

    If it was in a lot, the others take over its share. A lot without devices is deleted too, with its costs.
    Raises PartsElsewhere if there are any. With `seen`, raises DeviceChanged if that is not its device_state,
    because something that the page did not show would be gone too.
    """
    if not start_change(db, Device, device_id):
        return
    device = db.get(Device, device_id)
    if seen is not None and device_state(device) != seen:
        db.rollback()
        raise DeviceChanged
    if parts_elsewhere(device):
        db.rollback()
        raise PartsElsewhere
    lot = device.lot
    if lot is not None:
        _hand_on_share(lot, device)
    file_names = [photo.file_name for photo in device.photos]
    db.delete(device)
    db.flush()
    if lot is not None and not db.scalar(select(Device.id).where(Device.lot_id == lot.id).limit(1)):
        db.execute(delete(Cost).where(Cost.lot_id == lot.id))
        db.execute(delete(Lot).where(Lot.id == lot.id))
    commit_without_files(db, file_names)


def commit_without_files(db: Session, file_names: list[str]) -> None:
    """Save, and remove these photo files. If saving fails, every file stays.

    After it was saved, an error can only mean that a file could not be removed.
    """
    try:
        with photos_removed(file_names):
            db.commit()
    except Exception:
        db.rollback()
        raise


def can_be_for_parts(device: Device) -> bool:
    """If a device can be moved to the For parts pile. It has to be here, not sold, and not in there already."""
    return device.number is not None and device.sold_on is None and device.status != "for_parts"


def move_to_for_parts(db: Session, device_id: int, seen: str | None = None) -> bool:
    """Move a device to the For parts pile for good. Returns False if it is gone.

    Raises PartDoesNotFit if it is sold, or not here yet. With `seen`, raises DeviceChanged if that is not
    its waiting_state, because the page did not say what stays with you.
    """
    if not start_change(db, Device, device_id):
        return False
    device = db.get(Device, device_id)
    if device.status == "for_parts":
        db.rollback()
        return True
    if not can_be_for_parts(device):
        db.rollback()
        raise PartDoesNotFit
    if seen is not None and waiting_state(device) != seen:
        db.rollback()
        raise DeviceChanged
    put_in_pile(device)
    db.commit()
    return True


def put_in_pile(device: Device) -> None:
    """Put a device into the For parts pile. Raises PartDoesNotFit if can_be_for_parts says no."""
    if not can_be_for_parts(device):
        raise PartDoesNotFit
    release_parts(device)
    device.status = "for_parts"
    object_session(device).flush()


def parts_elsewhere(device: Device) -> list[Part]:
    """The parts that came out of this device and are not in it now, or that were in another one before.

    Without this device, the prices they moved for would no longer add up.
    """
    came = [part for part in device.parts if any(move.device_id != device.id for move in part.moves)]
    left = [move.part for move in device.taken_out if move.part.device_id != device.id]
    return sorted({*came, *left}, key=lambda part: part.id)


def waiting_state(device: Device) -> str:
    """The same as long as release_parts would do the same. Empty if every part is in the device."""
    waiting = [part for part in device.parts if part.state in NOT_IN_YET]
    return " ".join(f"{part.id}:{'to_order' if part.state == 'to_order' else 'to_stock'}" for part in waiting)


def release_parts(device: Device) -> None:
    """Keep the parts that are not in this device yet, because they do not leave together with it."""
    for part in device.parts:
        if part.state in NOT_IN_YET:
            part.state = "in_stock" if part.state == "arrived" else part.state
            part.device_id = None


def start_change(db: Session, table: type[Base], row_id: int) -> bool:
    """Start to change a row. Returns False if it is gone."""
    db.rollback()
    # This changes nothing, but from here on nobody else can save until this is done.
    if db.execute(update(table).where(table.id == row_id).values(id=table.id)).rowcount:
        return True
    db.rollback()
    return False


def set_values(row: Base, values: dict) -> None:
    """Change these columns of a row."""
    for name, value in values.items():
        getattr(row, name)  # A misspelled name stops here instead of being ignored.
        setattr(row, name, value)


def check_sale(device: Device) -> None:
    """Raise SaleDoesNotFit if the device is sold, but something its sale needs is missing."""
    if device.sold_on is None:
        return
    if device.price_cents is None or device.number is None or device.got_on > device.sold_on:
        raise SaleDoesNotFit


def _hand_on_share(lot: Lot, device: Device) -> None:
    """Split the share of a device over the others, so that they still add up to the total."""
    others = [other for other in lot.devices if other is not device]
    if lot.total_cents is None or not others:
        return
    if is_even(lot.total_cents, [other.price_cents for other in lot.devices]):
        for other, share in zip(others, split_evenly(lot.total_cents, len(others))):
            other.price_cents = share
    else:
        for other, extra in zip(others, split_evenly(device.price_cents, len(others))):
            other.price_cents += extra


def next_number(db: Session, day: date) -> str:
    """The date and that day's next counter, such as 20261224-01."""
    first = insert(NumberDay).values(day=day, last=1)
    counter = db.scalar(
        first.on_conflict_do_update(
            index_elements=[NumberDay.day], set_={"last": NumberDay.last + 1}
        ).returning(NumberDay.last)
    )
    return _number(day, counter)


def keep_number(db: Session, number: str) -> None:
    """Never give out this number or a lower one of that day again. Raises ValueError if it is not a number."""
    match = re.fullmatch(r"([0-9]{8})-([0-9]{2,9})", number)
    if not match:
        raise ValueError(f"This is not a number of a device: {number}")
    day, counter = datetime.strptime(match[1], "%Y%m%d").date(), int(match[2])
    if counter < 1 or _number(day, counter) != number:
        raise ValueError(f"This is not a number of a device: {number}")
    first = insert(NumberDay).values(day=day, last=counter)
    db.execute(
        first.on_conflict_do_update(
            index_elements=[NumberDay.day], set_={"last": func.max(NumberDay.last, counter)}
        )
    )


def _number(day: date, counter: int) -> str:
    return f"{day:%Y%m%d}-{counter:02}"
