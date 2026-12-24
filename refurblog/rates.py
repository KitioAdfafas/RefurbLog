"""The rate that was typed last for each currency."""

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from refurblog.models import LastRate


def last_rate(db: Session, currency: str) -> int | None:
    """The last rate of a currency, or None if there is none yet."""
    return db.scalar(select(LastRate.rate).where(LastRate.currency == currency))


def remember_rate(db: Session, currency: str, rate: int) -> None:
    """Keep this rate for the next time. The caller commits it together with the price."""
    first = insert(LastRate).values(currency=currency, rate=rate)
    db.execute(first.on_conflict_do_update(index_elements=[LastRate.currency], set_={"rate": rate}))
