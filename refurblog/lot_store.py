"""Saves lots together with their devices.

A lot and its devices are saved in one go or not at all. As in device_store, every function ends
the read that is still open and then starts with a write.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from refurblog.device_store import SaleDoesNotFit, check_sale, next_number, set_values, start_change
from refurblog.models import NOT_HERE_YET, Cost, Device, Lot
from refurblog.money import split_evenly
from refurblog.rates import remember_rate


class LotChanged(Exception):
    """The lot or one of its devices was changed in the meantime, for example in another tab."""


@dataclass(frozen=True)
class LotDevice:
    """One device of a lot: a saved one with its id, or a new one with a type and a model."""

    device_id: int | None
    price_cents: int | None  # its share of the total, or its own price
    type: str = "laptop"
    model: str = ""


def add_lot(
    db: Session, values: dict, devices: list[LotDevice], status: str, got_on: date | None, form_key: str
) -> int:
    """Save a new lot and return its id. The same form sent twice adds one lot."""
    _check(values, devices)
    db.rollback()
    try:
        lot = new_lot(db, values, devices, status, got_on, form_key)
        lot_id = lot.id
        if _has_price(lot, devices):
            remember_rate(db, lot.currency, lot.rate)
        db.commit()
    except IntegrityError:
        db.rollback()
        first = db.scalar(select(Lot.id).where(Lot.form_key == form_key))
        if first is None:
            raise
        return first
    except (LotChanged, SaleDoesNotFit):
        db.rollback()
        raise
    return lot_id


def new_lot(
    db: Session, values: dict, devices: list[LotDevice], status: str, got_on: date | None, form_key: str
) -> Lot:
    """Add a lot with its devices. Raises LotChanged or SaleDoesNotFit if one of them cannot be in it."""
    _check(values, devices)
    lot = Lot(**values, form_key=form_key)
    db.add(lot)
    db.flush()
    if _already_added(db, devices, form_key):
        raise LotChanged  # The lot of this form was deleted in the meantime, but its devices stayed.
    _save_devices(db, lot, devices, status, got_on, form_key)
    db.flush()
    return lot


def change_lot(
    db: Session,
    lot_id: int,
    values: dict,
    devices: list[LotDevice],
    seen: str,
    status: str,
    got_on: date | None,
    form_key: str,
) -> bool:
    """Change a lot. Returns False if it is gone.

    `seen` is the lot_state when its page was opened. Devices that are not listed any more are taken out.
    Raises SaleDoesNotFit if a sold device would lose its price, which also happens when it is taken out.
    """
    _check(values, devices)
    if not start_change(db, Lot, lot_id):
        return False
    try:
        if _already_added(db, devices, form_key):
            db.rollback()  # The same form was sent twice.
            return True
        lot = db.get(Lot, lot_id)
        if lot_state(lot) != seen:
            if not _is_saved(lot, values, devices):
                raise LotChanged
            db.rollback()  # The same form was sent twice here too.
            return True
        old_rate, old_day = (lot.currency, lot.rate), lot.bought_on
        set_values(lot, values)
        listed = {device.device_id for device in devices}
        for device in lot.devices:
            if device.id in listed:
                continue
            _make_single(device, lot, None)
            check_sale(device)
            if device.got_on and device.got_on < lot.bought_on:
                device.bought_on = old_day  # The new date is for the others. It got here before that.
        _save_devices(db, lot, devices, status, got_on, form_key)
        if _has_price(lot, devices) and (lot.currency, lot.rate) != old_rate:
            remember_rate(db, lot.currency, lot.rate)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def delete_lot(db: Session, lot_id: int) -> None:
    """Delete a lot. Its devices stay, each with its share of the price and of every lot cost as its own."""
    if not start_change(db, Lot, lot_id):
        return
    lot = db.get(Lot, lot_id)
    for device in lot.devices:
        _make_single(device, lot, device.price_cents)
    for cost in lot.costs:
        _split_cost(db, cost, lot.devices)
    db.flush()
    db.execute(delete(Cost).where(Cost.lot_id == lot_id))
    db.execute(delete(Lot).where(Lot.id == lot_id))
    db.commit()


def lot_state(lot: Lot) -> str:
    """The same as long as nothing on the Edit page of this lot has changed."""
    state = [lot.name, lot.bought_from, lot.bought_on.isoformat(), lot.total_cents, lot.currency, lot.rate, lot.note]
    state += [(device.id, device.price_cents) for device in lot.devices]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


def _is_saved(lot: Lot, values: dict, devices: list[LotDevice]) -> bool:
    """If the lot already is exactly what this form wants to save."""
    listed = {device.device_id: device.price_cents for device in devices}
    return listed == {device.id: device.price_cents for device in lot.devices} and all(
        getattr(lot, name) == value for name, value in values.items()
    )


def _check(values: dict, devices: list[LotDevice]) -> None:
    """The form already explains these mistakes. This makes sure that none of them is ever saved."""
    if not devices:
        raise ValueError("A lot needs at least one device")
    saved = [device.device_id for device in devices if device.device_id is not None]
    if len(saved) != len(set(saved)):
        raise ValueError("A device is in the list twice")
    shares = [device.price_cents for device in devices]
    total = values["total_cents"]
    if total is not None and (None in shares or sum(shares) != total):
        raise ValueError("The shares do not add up to the total")


def _already_added(db: Session, devices: list[LotDevice], form_key: str) -> bool:
    """If the new devices of this form are already saved."""
    new_keys = [_row_key(form_key, row) for row, device in enumerate(devices) if device.device_id is None]
    return db.scalar(select(Device.id).where(Device.form_key.in_(new_keys)).limit(1)) is not None


def _save_devices(
    db: Session, lot: Lot, devices: list[LotDevice], status: str, got_on: date | None, form_key: str
) -> None:
    """Give every listed device its share. New devices are added, and single ones move into the lot."""
    for row, listed in enumerate(devices):
        if listed.device_id is None:
            device = Device(type=listed.type, model=listed.model, status=status, form_key=_row_key(form_key, row))
            if status not in NOT_HERE_YET:
                device.got_on = got_on
                device.number = next_number(db, got_on)
            db.add(device)
        else:
            device = db.get(Device, listed.device_id)
            if device is None or device.lot_id not in (None, lot.id):
                raise LotChanged
            device.currency = device.rate = device.bought_on = None
        device.lot_id = lot.id
        device.price_cents = listed.price_cents
        check_sale(device)


def _make_single(device: Device, lot: Lot, price_cents: int | None) -> None:
    """Take a device out of its lot. It keeps the purchase date of the lot, and this price."""
    device.lot_id = None
    device.bought_on = lot.bought_on
    device.price_cents = price_cents
    if price_cents is not None:
        device.currency, device.rate = lot.currency, lot.rate


def _split_cost(db: Session, cost: Cost, devices: list[Device]) -> None:
    """Give every device its share of a lot cost as a cost of its own."""
    for device, share in zip(devices, split_evenly(cost.amount_cents, len(devices))):
        if share:
            db.add(
                Cost(
                    form_key=f"lot-cost-{cost.id}-{device.id}",
                    kind=cost.kind,
                    amount_cents=share,
                    currency=cost.currency,
                    rate=cost.rate,
                    spent_on=cost.spent_on,
                    note=cost.note,
                    device_id=device.id,
                )
            )


def _has_price(lot: Lot, devices: list[LotDevice]) -> bool:
    return lot.total_cents is not None or any(device.price_cents is not None for device in devices)


def _row_key(form_key: str, row: int) -> str:
    return f"{form_key}-{row}"
