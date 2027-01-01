"""Saves the sale of a device, and what you expect to sell it for.

As in device_store, every function ends the read that is still open and then starts with a write.
"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from refurblog.device_store import (
    SaleDoesNotFit,
    check_sale,
    release_parts,
    set_values,
    start_change,
    waiting_state,
)
from refurblog.models import EXPECTED_COLUMNS, SALE_COLUMNS, Device
from refurblog.rates import remember_rate


class SaleChanged(Exception):
    """The sale, or what stays with you after it, is not what the page showed any more."""


def sell_device(db: Session, device_id: int, sale: dict, seen: str | None = None) -> bool:
    """Sell a device, or change its sale. Returns False if the device is gone.

    `sale` has a value for each of SALE_COLUMNS, and `seen` is the sale_state when its page was opened.
    Parts that are not in it yet stay with you. A device in the For parts pile stays there as a sold one.
    Raises SaleDoesNotFit if the device has no number or no price yet, or came after the sale.
    """
    return _change(db, device_id, {name: sale[name] for name in SALE_COLUMNS} | {"status": "sold"}, seen=seen)


def put_sale(device: Device, sale: dict) -> None:
    """Give a device this sale, or another one than it had. Parts that are not in it yet stay with you.

    One in the For parts pile stays there. Raises SaleDoesNotFit as sell_device does.
    """
    if device.sold_on is None:
        release_parts(device)
    status = "for_parts" if device.status == "for_parts" else "sold"
    set_values(device, {name: sale[name] for name in SALE_COLUMNS} | {"status": status})
    check_sale(device)
    object_session(device).flush()


def undo_sale(db: Session, device_id: int, status: str, seen: str | None = None) -> bool:
    """Take a sale back and give the device this status. Returns False if the device is gone.

    One from the For parts pile goes back there. Its costs stay. Undoing twice does nothing the second time.
    The next buyer does not know yet which of its parts are weak or dead.
    `seen` is the same as in sell_device.
    """
    values = dict.fromkeys(SALE_COLUMNS) | {"status": status}
    return _change(db, device_id, values, only_sold=True, seen=seen)


def set_expected(db: Session, device_id: int, expected: dict) -> bool:
    """Save the expected price, or remove it with None. Returns False if the device is gone."""
    return _change(db, device_id, {name: expected[name] for name in EXPECTED_COLUMNS})


def sale_state(device: Device) -> str:
    """The same as long as the sale has not changed, and no other parts would stay with you.

    Empty for a device that is not sold and has every part in it.
    """
    if device.sold_on is not None:
        return " ".join(str(getattr(device, name)) for name in SALE_COLUMNS)
    return waiting_state(device)


def _change(
    db: Session, device_id: int, values: dict, only_sold: bool = False, seen: str | None = None
) -> bool:
    """Save these values, and remember a rate that is new. `only_sold` leaves an unsold device as it is.

    Raises SaleChanged if the sale is not the one that was seen. With None, that does not matter.
    """
    if not start_change(db, Device, device_id):
        return False
    device = db.get(Device, device_id)
    if only_sold and device.sold_on is None:
        db.rollback()
        return True
    if device.status == "for_parts":
        values = values | {"status": "for_parts"}  # It never comes back from there.
    if seen is not None and sale_state(device) != seen:
        is_saved = all(getattr(device, name) == value for name, value in values.items())
        db.rollback()
        if is_saved:
            return True  # The same form was sent twice.
        raise SaleChanged
    [currency, rate] = [name for name in values if name.endswith(("_currency", "_rate"))]
    old_rate = getattr(device, currency), getattr(device, rate)
    try:
        if values.get("sold_on"):
            put_sale(device, values)
        else:
            if only_sold:
                for part in device.parts:
                    part.buyer_told = False
            set_values(device, values)
            check_sale(device)
        # An old amount keeps its old rate, which must not become the last one again.
        if values[currency] is not None and (values[currency], values[rate]) != old_rate:
            remember_rate(db, values[currency], values[rate])
        db.commit()
    except (IntegrityError, SaleDoesNotFit):
        db.rollback()
        raise
    return True
