"""The tables RefurbLog saves."""

from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, MetaData
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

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
    "sold": "Sold",
}
# Only a sale makes a device sold, so no form offers that.
PICK_STATUSES = {code: text for code, text in STATUSES.items() if code != "sold"}
CONDITIONS = {"untested": "Untested", "working": "Working", "partly": "Partly working", "dead": "Dead"}
GRADES = {
    "A": "Light marks or none",
    "B": "Visible wear",
    "C": "Heavy wear, cracks or broken hinges",
}
COST_KINDS = {
    "shipping": "Shipping",
    "fuel": "Fuel",
    "customs": "Customs",
    "fees": "Fees",
    "supplies": "Supplies",
    "other": "Other",
}
DRIVE_TYPES = {"ssd": "SSD", "hdd": "HDD", "emmc": "eMMC", "none": "No drive"}

# A device gets its number when it leaves these.
NOT_HERE_YET = ("bought", "on_the_way")
# The database already knows this one, but no page offers it yet.
LATER_STATUSES = ("for_parts",)

# What a device paid for on its own has. In a lot, these come from the lot, and price_cents is its share.
PRICE_COLUMNS = ("price_cents", "currency", "rate", "bought_on")
# Each of these groups is saved whole or stays empty.
EXPECTED_COLUMNS = ("expected_cents", "expected_currency", "expected_rate")
SALE_COLUMNS = ("sold_cents", "sold_currency", "sold_rate", "sold_on")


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


class LastRate(Base):
    """The rate that was typed last for a currency, to fill it in the next time."""

    __tablename__ = "last_rates"
    __table_args__ = (one_of("currency", CURRENCIES), CheckConstraint("rate > 0", name="rate"))

    currency: Mapped[str] = mapped_column(primary_key=True)
    rate: Mapped[int]


class Lot(Base):
    """Devices that were bought together. Amounts are whole cents and rates whole millionths."""

    __tablename__ = "lots"
    __table_args__ = (
        one_of("currency", CURRENCIES),
        CheckConstraint("rate > 0", name="rate"),
        CheckConstraint("total_cents >= 0", name="total_cents"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    form_key: Mapped[str] = mapped_column(unique=True)  # finds a form that was sent twice
    name: Mapped[str]
    bought_from: Mapped[str] = mapped_column(default="")
    bought_on: Mapped[date]
    total_cents: Mapped[int | None]  # Empty means that every device has its own price.
    currency: Mapped[str]
    rate: Mapped[int]
    note: Mapped[str] = mapped_column(default="")

    devices: Mapped[list["Device"]] = relationship(back_populates="lot", order_by="Device.id")
    costs: Mapped[list["Cost"]] = relationship(order_by="Cost.spent_on, Cost.id", cascade="all, delete-orphan")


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
        CheckConstraint("price_cents >= 0", name="price_cents"),
        one_of("currency", CURRENCIES),
        CheckConstraint("rate > 0", name="rate"),
        # A single device has a full price or none. In a lot, currency, rate and date come from the lot.
        CheckConstraint(
            "CASE WHEN lot_id IS NULL "
            "THEN (price_cents IS NULL) = (currency IS NULL) AND (currency IS NULL) = (rate IS NULL) "
            "ELSE currency IS NULL AND rate IS NULL AND bought_on IS NULL END",
            name="price",
        ),
        CheckConstraint("expected_cents >= 0", name="expected_cents"),
        one_of("expected_currency", CURRENCIES),
        CheckConstraint("expected_rate > 0", name="expected_rate"),
        CheckConstraint(
            "(expected_cents IS NULL) = (expected_currency IS NULL) "
            "AND (expected_currency IS NULL) = (expected_rate IS NULL)",
            name="expected",
        ),
        CheckConstraint("sold_cents >= 0", name="sold_cents"),
        one_of("sold_currency", CURRENCIES),
        CheckConstraint("sold_rate > 0", name="sold_rate"),
        # A sale is complete or empty, and it needs the price that was paid. Otherwise the profit would be wrong.
        CheckConstraint(
            "CASE WHEN sold_on IS NULL "
            "THEN status != 'sold' AND sold_cents IS NULL AND sold_currency IS NULL AND sold_rate IS NULL "
            "ELSE status IN ('sold', 'for_parts') AND sold_cents IS NOT NULL AND sold_currency IS NOT NULL "
            "AND sold_rate IS NOT NULL AND price_cents IS NOT NULL END",
            name="sale",
        ),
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
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("lots.id"), index=True)
    price_cents: Mapped[int | None]  # its own price, or its share in the currency of its lot
    currency: Mapped[str | None]
    rate: Mapped[int | None]
    bought_on: Mapped[date | None]
    expected_cents: Mapped[int | None]  # only a guess, so no total counts it
    expected_currency: Mapped[str | None]
    expected_rate: Mapped[int | None]
    sold_cents: Mapped[int | None]
    sold_currency: Mapped[str | None]
    sold_rate: Mapped[int | None]
    sold_on: Mapped[date | None]

    lot: Mapped[Lot | None] = relationship(back_populates="devices")
    # Without the cascade, the costs of a deleted device would lose their link and become general costs.
    costs: Mapped[list["Cost"]] = relationship(order_by="Cost.spent_on, Cost.id", cascade="all, delete-orphan")


class Cost(Base):
    """Money spent on a device or on a whole lot. One that belongs to neither is a general cost."""

    __tablename__ = "costs"
    __table_args__ = (
        one_of("kind", COST_KINDS),
        CheckConstraint("amount_cents > 0", name="amount_cents"),
        one_of("currency", CURRENCIES),
        CheckConstraint("rate > 0", name="rate"),
        CheckConstraint("device_id IS NULL OR lot_id IS NULL", name="owner"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    form_key: Mapped[str] = mapped_column(unique=True)  # finds a form that was sent twice
    kind: Mapped[str]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    rate: Mapped[int]
    spent_on: Mapped[date]
    note: Mapped[str] = mapped_column(default="")
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), index=True)
    lot_id: Mapped[int | None] = mapped_column(ForeignKey("lots.id"), index=True)
