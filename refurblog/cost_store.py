"""Saves costs. Each belongs to a device or to a lot, or to neither if it is a general cost.

As in device_store, every function ends the read that is still open and then starts with a write.
"""

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from refurblog.device_store import set_values, start_change
from refurblog.models import Cost, Device, Lot
from refurblog.rates import remember_rate


def add_cost(
    db: Session, values: dict, form_key: str, device_id: int | None = None, lot_id: int | None = None
) -> int | None:
    """Save a new cost and return its id, or None if its device or lot is gone.

    The same form sent twice adds one cost.
    """
    db.rollback()
    for table, row_id in ((Device, device_id), (Lot, lot_id)):
        if row_id is not None and not start_change(db, table, row_id):
            return None
    try:
        cost = new_cost(db, values, form_key, device_id, lot_id)
        cost_id = cost.id  # After the commit this would be one more read, which could fail.
        remember_rate(db, cost.currency, cost.rate)
        db.commit()
    except IntegrityError:
        db.rollback()
        first = db.scalar(select(Cost.id).where(Cost.form_key == form_key))
        if first is None:
            raise
        return first
    return cost_id


def new_cost(
    db: Session, values: dict, form_key: str, device_id: int | None = None, lot_id: int | None = None
) -> Cost:
    """Add a cost to this device or lot, or a general one without either."""
    cost = Cost(**values, form_key=form_key, device_id=device_id, lot_id=lot_id)
    db.add(cost)
    db.flush()
    return cost


def change_cost(db: Session, cost_id: int, values: dict) -> bool:
    """Change a cost. It stays with its device or lot. Returns False if it is gone."""
    if not start_change(db, Cost, cost_id):
        return False
    cost = db.get(Cost, cost_id)
    old_rate = cost.currency, cost.rate
    set_values(cost, values)
    try:
        # An old cost keeps its old rate, which must not become the last one again.
        if (cost.currency, cost.rate) != old_rate:
            remember_rate(db, cost.currency, cost.rate)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise
    return True


def delete_cost(db: Session, cost_id: int) -> None:
    """Delete a cost for good."""
    db.rollback()
    db.execute(delete(Cost).where(Cost.id == cost_id))
    db.commit()
