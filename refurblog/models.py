"""The tables RefurbLog saves."""

from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, MetaData, UniqueConstraint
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
    "for_parts": "For parts",
}
# Only a sale makes a device sold, and For parts is for good and asks first. So no form offers these two.
PICK_STATUSES = {code: text for code, text in STATUSES.items() if code not in ("sold", "for_parts")}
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
# The test checklist and the checkmarks of each type. An item with the same name has the same code,
# so it keeps its result when the type of a device changes.
_HAND_CHECKS = {
    "powers_on": "Powers on",
    "account_lock": "iCloud or Google lock",
    "imei": "IMEI check",
    "touch": "Screen and touch",
    "buttons": "Buttons",
    "cameras": "Cameras",
    "sound": "Speakers and microphone",
    "charging": "Charging port",
    "signal": "Wi-Fi and mobile signal",
    "battery_health": "Battery health",
}
CHECKS = {
    "laptop": {
        "powers_on": "Powers on",
        "bios_lock": "BIOS lock",
        "screen": "Screen",
        "keyboard": "Keyboard",
        "trackpad": "Trackpad",
        "usb": "USB ports",
        "video": "Video output",
        "charging": "Charging port",
        "wifi": "Wi-Fi and Bluetooth",
        "webcam": "Webcam",
        "sound": "Speakers and microphone",
        "battery": "Battery",
        "drive": "Drive health",
    },
    "phone": _HAND_CHECKS,
    "tablet": _HAND_CHECKS,
}
_HAND_MARKS = {"reset": "Reset and signed out"}
MARKS = {
    "laptop": {"vents": "Vents cleaned", "paste": "Thermal paste changed", "wiped": "Drive wiped"},
    "phone": _HAND_MARKS,
    "tablet": _HAND_MARKS,
}
RESULTS = {"pass": "Pass", "fail": "Fail", "not_tested": "Not tested"}
DRIVE_TYPES = {"ssd": "SSD", "hdd": "HDD", "emmc": "eMMC", "none": "No drive"}

# A device gets its number when it leaves these.
NOT_HERE_YET = ("bought", "on_the_way")

# What a device paid for on its own has. In a lot, these come from the lot, and price_cents is its share.
PRICE_COLUMNS = ("price_cents", "currency", "rate", "bought_on")
# Each of these groups is saved whole or stays empty.
EXPECTED_COLUMNS = ("expected_cents", "expected_currency", "expected_rate")
SALE_COLUMNS = ("sold_cents", "sold_currency", "sold_rate", "sold_on")

# The price of a part, and of every time it was taken out.
PRICE = ("price_cents", "currency", "rate")
# A part that is meant for a device, but not in it.
NOT_IN_YET = ("to_order", "ordered", "arrived")

# Below this percentage, a battery that was put away needs charging after days. From here on, after months.
LOW_BATTERY = 40


def is_in(column: str, codes) -> str:
    """The SQL that asks if a column holds one of these codes."""
    return f"{column} IN ({', '.join(f"'{code}'" for code in codes)})"


def one_of(column: str, codes) -> CheckConstraint:
    """A rule that a column only holds one of these codes. An empty value is fine too."""
    return CheckConstraint(is_in(column, codes), name=column)


def codes_of(lists) -> list[str]:
    """Every code in the lists of all types, each one once."""
    return list(dict.fromkeys(code for items in lists.values() for code in items))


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
    __table_args__ = (
        CheckConstraint("id = 1", name="one_row"),
        CheckConstraint("low_wait_days BETWEEN 1 AND 30", name="low_wait_days"),
        CheckConstraint("high_wait_months BETWEEN 1 AND 12", name="high_wait_months"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    password_hash: Mapped[str]
    login_key: Mapped[str]
    home_currency: Mapped[str]
    # How long a device can wait before it needs charging, below LOW_BATTERY and from there on.
    low_wait_days: Mapped[int] = mapped_column(default=1)
    high_wait_months: Mapped[int] = mapped_column(default=3)
    backup_folder: Mapped[str] = mapped_column(default="")  # Empty means the folder "backups" with the data.
    # When it was last tried and when it last worked, in UTC. The problem is empty if the last try worked.
    backup_tried_at: Mapped[datetime | None]
    backup_ok_at: Mapped[datetime | None]
    backup_problem: Mapped[str] = mapped_column(default="")
    email_tried_at: Mapped[datetime | None]
    email_sent_on: Mapped[date | None]
    email_problem: Mapped[str] = mapped_column(default="")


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
        one_of("status", STATUSES),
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
        CheckConstraint("battery_percent BETWEEN 0 AND 100", name="battery_percent"),
        CheckConstraint("(battery_percent IS NULL) = (battery_on IS NULL)", name="battery"),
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
    battery_percent: Mapped[int | None]  # how full it was when the device was put away, on battery_on
    battery_on: Mapped[date | None]
    remind: Mapped[bool] = mapped_column(default=True)
    emailed_on: Mapped[date | None]  # the last email with this reminder

    lot: Mapped[Lot | None] = relationship(back_populates="devices")
    # Without the cascade, the costs of a deleted device would lose their link and become general costs.
    costs: Mapped[list["Cost"]] = relationship(order_by="Cost.spent_on, Cost.id", cascade="all, delete-orphan")
    # Not delete-orphan, because a part that is taken out would be deleted.
    parts: Mapped[list["Part"]] = relationship(back_populates="device", order_by="Part.id", cascade="all")
    taken_out: Mapped[list["PartMove"]] = relationship(back_populates="device", order_by="PartMove.id")
    checks: Mapped[list["Check"]] = relationship(order_by="Check.id", cascade="all, delete-orphan")
    photos: Mapped[list["Photo"]] = relationship(
        back_populates="device", order_by="Photo.position, Photo.id", cascade="all, delete-orphan"
    )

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


class Check(Base):
    """The result of one item of the test checklist, or a checkmark. An item without a row is not tested."""

    __tablename__ = "checks"
    __table_args__ = (
        UniqueConstraint("device_id", "item"),
        one_of("item", codes_of(CHECKS) + codes_of(MARKS)),
        one_of("result", [*RESULTS, "done"]),
        # Only a checkmark is done, and it is nothing else.
        CheckConstraint(f"(result = 'done') = ({is_in('item', codes_of(MARKS))})", name="mark"),
        CheckConstraint("(result = 'not_tested') = (checked_on IS NULL)", name="day"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    item: Mapped[str]
    result: Mapped[str]
    note: Mapped[str] = mapped_column(default="")
    checked_on: Mapped[date | None]


class Photo(Base):
    """A photo of a device. Its file is in the photo folder, under a name that the app made up."""

    __tablename__ = "photos"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(primary_key=True)
    form_key: Mapped[str] = mapped_column(unique=True)  # finds a photo that was sent twice
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    file_name: Mapped[str] = mapped_column(unique=True)
    position: Mapped[int]  # The lowest one comes first.

    device: Mapped[Device] = relationship(back_populates="photos")
