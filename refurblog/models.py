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
PART_KINDS = {
    "battery": "Battery",
    "drive": "Drive",
    "ram": "RAM",
    "screen": "Screen",
    "keyboard": "Keyboard",
    "charger": "Charger",
    "motherboard": "Motherboard",
    "camera": "Camera",
    "cooling": "Fan or cooling",
    "case": "Case or cover",
    "port": "Port or cable",
    "other": "Other",
}
HEALTHS = {"good": "Good", "weak": "Weak", "dead": "Dead"}
PART_STATES = {
    "to_order": "To order",
    "ordered": "Ordered",
    "arrived": "Arrived",
    "in_stock": "In stock",
    "installed": "Installed",
    "sold": "Sold",
    "thrown_away": "Thrown away",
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

# The price of a part, and of every time it was taken out.
PRICE = ("price_cents", "currency", "rate")
# A part that is meant for a device, but not in it.
NOT_IN_YET = ("to_order", "ordered", "arrived")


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
    # Not delete-orphan, because a part that is taken out would be deleted.
    parts: Mapped[list["Part"]] = relationship(back_populates="device", order_by="Part.id", cascade="all")
    taken_out: Mapped[list["PartMove"]] = relationship(back_populates="device", order_by="PartMove.id")

    @property
    def name(self) -> str:
        """Brand and model, without the brand twice when the model already starts with it."""
        if not self.brand or f"{self.model} ".casefold().startswith(f"{self.brand} ".casefold()):
            return self.model
        return f"{self.brand} {self.model}"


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


class Part(Base):
    """A part to order, in stock or in a device. The price is what was paid for it.

    It is empty for a part that was already inside a device, or while nobody knows the price of one to order.
    """

    __tablename__ = "parts"
    __table_args__ = (
        one_of("kind", PART_KINDS),
        one_of("health", HEALTHS),
        one_of("state", PART_STATES),
        CheckConstraint("price_cents >= 0", name="price_cents"),
        one_of("currency", CURRENCIES),
        CheckConstraint("rate > 0", name="rate"),
        CheckConstraint(
            "(price_cents IS NULL) = (currency IS NULL) AND (currency IS NULL) = (rate IS NULL)", name="price"
        ),
        CheckConstraint("state NOT IN ('ordered', 'arrived') OR price_cents IS NOT NULL", name="bought"),
        CheckConstraint(
            "CASE WHEN state IN ('installed', 'arrived') THEN device_id IS NOT NULL "
            "WHEN state IN ('in_stock', 'sold') THEN device_id IS NULL ELSE 1 END",
            name="place",
        ),
        CheckConstraint("sold_cents >= 0", name="sold_cents"),
        one_of("sold_currency", CURRENCIES),
        CheckConstraint("sold_rate > 0", name="sold_rate"),
        CheckConstraint(
            "CASE WHEN state = 'sold' "
            "THEN sold_cents IS NOT NULL AND sold_currency IS NOT NULL AND sold_rate IS NOT NULL "
            "ELSE sold_cents IS NULL AND sold_currency IS NULL AND sold_rate IS NULL END",
            name="sale",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    form_key: Mapped[str] = mapped_column(unique=True)  # finds a form that was sent twice
    name: Mapped[str]
    kind: Mapped[str]
    health: Mapped[str] = mapped_column(default="good")
    state: Mapped[str]
    state_on: Mapped[date]  # the date of the sale, once it is sold
    price_cents: Mapped[int | None]
    currency: Mapped[str | None]
    rate: Mapped[int | None]
    shop_url: Mapped[str] = mapped_column(default="")
    # The device it is in or meant for. Thrown away, it is the one that keeps the cost.
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), index=True)
    buyer_told: Mapped[bool] = mapped_column(default=False)
    sold_cents: Mapped[int | None]
    sold_currency: Mapped[str | None]
    sold_rate: Mapped[int | None]

    device: Mapped[Device | None] = relationship(back_populates="parts")
    moves: Mapped[list["PartMove"]] = relationship(
        back_populates="part", order_by="PartMove.id", cascade="all, delete-orphan"
    )


class PartMove(Base):
    """One time a part was taken out of a device. The price came off that device and went along with the part."""

    __tablename__ = "part_moves"
    __table_args__ = (
        CheckConstraint("price_cents >= 0", name="price_cents"),
        one_of("currency", CURRENCIES),
        CheckConstraint("rate > 0", name="rate"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id"), index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    price_cents: Mapped[int]
    currency: Mapped[str]
    rate: Mapped[int]
    taken_on: Mapped[date]

    part: Mapped[Part] = relationship(back_populates="moves")
    device: Mapped[Device] = relationship(back_populates="taken_out")
