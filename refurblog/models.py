"""The tables RefurbLog saves."""

from datetime import date

from sqlalchemy import CheckConstraint, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

CURRENCIES = ("EUR", "MKD", "USD", "GBP")

# What the database saves, and how it is shown.
TYPES = {"laptop": "Laptop", "phone": "Phone", "tablet": "Tablet"}
STATUSES = {
    "bought": "Bought",
    "on_the_way": "On the way",
    "arrived": "Arrived",
    "testing": "Testing",
    "waiting": "Waiting for parts",
    "ready": "Ready",
    "listed": "Listed",
    "reserved": "Reserved",
    "kept": "Kept",
}
CONDITIONS = {"untested": "Untested", "working": "Working", "partly": "Partly working", "dead": "Dead"}
GRADES = {
    "A": "Light marks or none",
    "B": "Visible wear",
    "C": "Heavy wear, cracks or broken hinges",
}
DRIVE_TYPES = {"ssd": "SSD", "hdd": "HDD", "emmc": "eMMC", "none": "No drive"}

# A device gets its number when it leaves these.
NOT_HERE_YET = ("bought", "on_the_way")
# The database already knows these, but no page offers them yet.
LATER_STATUSES = ("sold", "for_parts")


def one_of(column: str, codes) -> CheckConstraint:
    """A rule that a column only holds one of these codes. An empty value is fine too."""
    listed = ", ".join(f"'{code}'" for code in codes)
    return CheckConstraint(f"{column} IN ({listed})", name=column)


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


class NumberDay(Base):
    """The last counter used on a day. It stays when a device is deleted, so no number comes back."""

    __tablename__ = "number_days"

    day: Mapped[date] = mapped_column(primary_key=True)
    last: Mapped[int]


class Device(Base):
    """A laptop, phone or tablet."""

    __tablename__ = "devices"
    __table_args__ = (
        one_of("type", TYPES),
        one_of("status", (*STATUSES, *LATER_STATUSES)),
        one_of("condition", CONDITIONS),
        one_of("grade", GRADES),
        one_of("drive_type", DRIVE_TYPES),
        CheckConstraint("ram_gb > 0", name="ram_gb"),
        CheckConstraint("drive_gb > 0", name="drive_gb"),
        CheckConstraint("battery_health BETWEEN 0 AND 100", name="battery_health"),
        CheckConstraint("number IS NOT NULL OR status IN ('bought', 'on_the_way')", name="has_number"),
        # Otherwise SQLite gives the id of a deleted device to the next one.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    form_key: Mapped[str] = mapped_column(unique=True)  # finds a form that was sent twice
    number: Mapped[str | None] = mapped_column(unique=True)
    got_on: Mapped[date | None]
    status: Mapped[str]
    type: Mapped[str]
    brand: Mapped[str] = mapped_column(default="")
    model: Mapped[str]
    serial: Mapped[str] = mapped_column(default="")
    cpu: Mapped[str] = mapped_column(default="")
    ram_gb: Mapped[int | None]
    drive_type: Mapped[str | None]
    drive_gb: Mapped[int | None]
    condition: Mapped[str] = mapped_column(default="untested")
    grade: Mapped[str | None]
    charger: Mapped[bool | None]
    battery_health: Mapped[int | None]
    note: Mapped[str] = mapped_column(default="")
