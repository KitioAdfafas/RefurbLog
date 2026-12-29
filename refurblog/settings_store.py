"""Saves the settings: how long a device can wait before it needs charging, and the home currency.

As in device_store, every function that saves ends the read that is still open and then starts with a write.
"""

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from refurblog.device_store import start_change
from refurblog.models import Cost, Device, LastRate, Lot, Part, PartMove, Settings


def change_waits(db: Session, low_days: int, high_months: int) -> None:
    """Save how long a device can wait with a battery under 40%, and with a fuller one."""
    start_change(db, Settings, 1)
    settings = db.get(Settings, 1)
    settings.low_wait_days, settings.high_wait_months = low_days, high_months
    db.commit()


def currency_locked(db: Session) -> bool:
    """If any price is saved, because its rate leads to this currency. Also one of 0, or one that is only expected.

    A lot has a rate even without a total.
    """
    prices = (
        select(Lot.id),
        select(Cost.id),
        select(PartMove.id),
        select(Device.id).where(_any_saved(Device.price_cents, Device.expected_cents, Device.sold_cents)),
        select(Part.id).where(_any_saved(Part.price_cents, Part.sold_cents)),
    )
    return db.scalar(select(or_(*(rows.exists() for rows in prices))))


def _any_saved(*columns):
    return or_(*(column.is_not(None) for column in columns))


def change_currency(db: Session, currency: str) -> bool:
    """Change the home currency. Returns False if a price locks it by now.

    The last rates were for the old currency, so they are forgotten.
    """
    start_change(db, Settings, 1)
    # From here on nobody else can save, so no price can slip in between.
    if currency_locked(db):
        db.rollback()
        return False
    settings = db.get(Settings, 1)
    if settings.home_currency != currency:
        settings.home_currency = currency
        db.execute(delete(LastRate))
    db.commit()
    return True
