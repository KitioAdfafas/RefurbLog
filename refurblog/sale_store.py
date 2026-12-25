"""Saves the sale of a device, and what you expect to sell it for.

As in device_store, every function ends the read that is still open and then starts with a write.
"""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from refurblog.device_store import SaleDoesNotFit, check_sale, set_values, start_change
from refurblog.models import EXPECTED_COLUMNS, SALE_COLUMNS, Device
from refurblog.rates import remember_rate


def sell_device(db: Session, device_id: int, sale: dict) -> bool:
    """Sell a device, or change its sale. Returns False if the device is gone.

    `sale` has a value for each of SALE_COLUMNS. Raises SaleDoesNotFit if the device has no number or
    no price yet, or came after the sale.
    """
    return _change(db, device_id, {name: sale[name] for name in SALE_COLUMNS} | {"status": "sold"})


def undo_sale(db: Session, device_id: int, status: str) -> bool:
    """Take a sale back and give the device this status. Returns False if the device is gone.

    Its costs stay. Undoing twice does nothing the second time.
    """
    return _change(db, device_id, dict.fromkeys(SALE_COLUMNS) | {"status": status}, only_sold=True)


def set_expected(db: Session, device_id: int, expected: dict) -> bool:
    """Save the expected price, or remove it with None. Returns False if the device is gone."""
    return _change(db, device_id, {name: expected[name] for name in EXPECTED_COLUMNS})


def _change(db: Session, device_id: int, values: dict, only_sold: bool = False) -> bool:
    """Save these values, and remember a rate that is new. `only_sold` leaves an unsold device as it is."""
    if not start_change(db, Device, device_id):
        return False
    device = db.get(Device, device_id)
    if only_sold and device.sold_on is None:
        db.rollback()
        return True
    [currency, rate] = [name for name in values if name.endswith(("_currency", "_rate"))]
    old_rate = getattr(device, currency), getattr(device, rate)
    try:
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
