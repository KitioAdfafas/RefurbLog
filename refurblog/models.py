"""The tables RefurbLog saves."""

from sqlalchemy import CheckConstraint, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

CURRENCIES = ("EUR", "MKD", "USD", "GBP")


class Base(DeclarativeBase):
    # SQLite can only change or remove a rule later if the rule has a name.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Settings(Base):
    """One row for the whole app. No row means first start."""

    __tablename__ = "settings"
    __table_args__ = (CheckConstraint("id = 1", name="one_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    password_hash: Mapped[str]
    login_key: Mapped[str]
    home_currency: Mapped[str]
