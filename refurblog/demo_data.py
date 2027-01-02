"""The made-up devices of the demo. All dates are counted from the day it starts, so none is ever in the future.

It is saved with the same functions as everything else, so the demo can only show what the app really does.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from itertools import count

from sqlalchemy.orm import Session

from refurblog.check_store import put_check
from refurblog.cost_store import new_cost
from refurblog.demo_photos import drawn_photo
from refurblog.device_store import new_device, put_in_pile, set_values
from refurblog.lot_store import LotDevice, new_lot
from refurblog.models import CHECKS, EXPECTED_COLUMNS, MARKS, PRICE, SALE_COLUMNS, Device, Lot, Part
from refurblog.money import RATE_ONE
from refurblog.part_store import SOLD, new_part, put_history
from refurblog.photo_store import add_photo
from refurblog.rates import remember_rate
from refurblog.sale_store import put_sale

HOME = "EUR"
RATES = {"EUR": RATE_ONE, "MKD": 61_500_000, "USD": 1_080_000}


@dataclass(frozen=True)
class Days:
    """Dates that are counted from today."""

    today: date

    def ago(self, days: int) -> date:
        return self.today - timedelta(days=days)

    def this_month(self, days: int) -> date:
        """So many days ago, but not before the 1st of this month."""
        return max(self.ago(days), self.today.replace(day=1))

    def earlier(self, months: int, day: int) -> date:
        """This day of an earlier month. Every month has the days up to the 28th."""
        first = self.today.replace(day=1)
        for _ in range(months):
            first = (first - timedelta(days=1)).replace(day=1)
        return first.replace(day=day)


def fill_demo(db: Session, day: date) -> None:
    """Save everything in one go, and then the photos, which are saved one by one."""
    fill, days = Filler(db), Days(day)
    _older_sales(fill, days)
    _paid_off(fill, days)
    _the_lot(fill, days)
    _in_work(fill, days)
    _for_sale(fill, days)
    _not_here_yet(fill, days)
    _stock_and_general_costs(fill, days)
    for currency, rate in RATES.items():
        if currency != HOME:
            remember_rate(db, currency, rate)  # The forms then start with it.
    db.commit()
    for device_id, kind, number in fill.photos:
        add_photo(db, device_id, drawn_photo(kind, number), fill.key())


def _price(amount: int | None, currency: str = HOME, names: tuple[str, ...] = PRICE) -> dict:
    """The columns for a whole amount, or for none."""
    values = (None, None, None) if amount is None else (amount * 100, currency, RATES[currency])
    return dict(zip(names, values))


class Filler:
    """Adds single rows. Amounts are whole EUR here, if there is no other currency."""

    def __init__(self, db: Session):
        self.photos: list[tuple[int, str, int]] = []  # device, kind and number, to add them at the end
        self._db = db
        self._keys, self._serials = count(1), count(1)

    def key(self) -> str:
        return f"demo-{next(self._keys)}"

    def serial(self) -> str:
        """Nobody can take this for a real serial number or IMEI."""
        return f"DEMO-{next(self._serials):04}"

    def device(
        self, kind: str, name: str, status: str, bought_on: date, got_on: date | None, price: int | None,
        currency: str = HOME, expected: int | None = None, **more,
    ) -> Device:
        """`name` is the brand and the model, with a space between them."""
        brand, _, model = name.partition(" ")
        return new_device(self._db, {
            "type": kind, "brand": brand, "model": model, "serial": self.serial(), "status": status,
            "got_on": got_on, "bought_on": bought_on, **_price(price, currency),
            **_price(expected, names=EXPECTED_COLUMNS), **more,
        }, self.key())

    def lot(self, name: str, price: int, models: list[str], day: date) -> Lot:
        """Laptops that were bought together and arrived the same day, each with the same share."""
        values = {"name": name, "bought_from": "Flea market", "bought_on": day, "note": "Sold together, untested.",
                  "total_cents": price * 100, "currency": HOME, "rate": RATE_ONE}
        devices = [LotDevice(None, price * 100 // len(models), "laptop", model) for model in models]
        return new_lot(self._db, values, devices, "arrived", day, self.key())

    def sell(self, device: Device, price: int, day: date) -> None:
        put_sale(device, _price(price, names=SALE_COLUMNS[:3]) | {"sold_on": day})

    def cost(
        self, kind: str, amount: int, day: date, note: str = "", device: Device | None = None,
        lot: Lot | None = None,
    ) -> None:
        values = {"kind": kind, "amount_cents": amount * 100, "currency": HOME, "rate": RATE_ONE, "spent_on": day}
        new_cost(self._db, values | {"note": note}, self.key(), device and device.id, lot and lot.id)

    def part(
        self, name: str, kind: str, state: str, day: date, device: Device | None = None, price: int | None = None,
        out_of: tuple[Device, int, date] | None = None, sold_for: int | None = None, health: str = "good",
    ) -> Part:
        """`out_of` is the device it was inside before, what it was taken out for, and when."""
        # Every part starts on the list, because put_history checks that it can have come from there to here.
        values = {"name": name, "kind": kind, "health": health, "state": "to_order", "state_on": day}
        part = new_part(self._db, values | _price(price), self.key())
        moves = [{"device_id": out_of[0].id, "taken_on": out_of[2], **_price(out_of[1])}] if out_of else []
        put_history(self._db, part, moves, {
            "state": state, "state_on": day, "device_id": device and device.id, "buyer_told": False,
            **_price(sold_for, names=SOLD),
        })
        return part

    def check(
        self, device: Device, day: date, items: int | None = None, failed: dict[str, str] | None = None,
        marks: bool = False,
    ) -> None:
        """Test the first items of the checklist, or all of them. `failed` has a note for each one that failed."""
        failed = failed or {}
        for item in list(CHECKS[device.type])[:items]:
            put_check(self._db, device, item, "fail" if item in failed else "pass", failed.get(item, ""), day)
        for item in MARKS[device.type] if marks else ():
            put_check(self._db, device, item, "done", "", day)

    def photo(self, device: Device, *numbers: int) -> None:
        self.photos += [(device.id, device.type, number) for number in numbers]


def _older_sales(fill: Filler, days: Days) -> None:
    """Two or three in each of the three months before this one. One of them is a loss."""
    for kind, name, price, sold_for, months, day, more in (
        ("laptop", "Lenovo ThinkPad X250", 45, 89, 3, 8,
         {"cpu": "i5-5300U", "ram_gb": 8, "drive_type": "ssd", "drive_gb": 240, "grade": "C", "battery_health": 58}),
        ("phone", "Apple iPhone 8", 40, 65, 3, 21,
         {"cpu": "A11", "ram_gb": 2, "drive_gb": 64, "grade": "B", "battery_health": 79}),
        ("laptop", "HP EliteBook 840 G3", 70, 125, 2, 6,
         {"cpu": "i5-6300U", "ram_gb": 8, "drive_type": "ssd", "drive_gb": 256, "grade": "B", "battery_health": 71}),
        ("phone", "Samsung Galaxy S10", 55, 90, 2, 15,
         {"cpu": "Exynos 9820", "ram_gb": 8, "drive_gb": 128, "grade": "B", "battery_health": 82}),
        ("tablet", "Samsung Galaxy Tab A7", 50, 42, 2, 24,
         {"cpu": "Snapdragon 662", "ram_gb": 3, "drive_gb": 32, "grade": "C", "note": "Sold with a cracked corner."}),
        ("laptop", "Dell Inspiron 15 3501", 80, 150, 1, 10,
         {"cpu": "i3-1115G4", "ram_gb": 8, "drive_type": "ssd", "drive_gb": 480, "grade": "A", "battery_health": 88}),
        ("phone", "Xiaomi Redmi Note 10", 35, 60, 1, 19,
         {"cpu": "Snapdragon 678", "ram_gb": 4, "drive_gb": 64, "grade": "B", "battery_health": 84}),
    ):
        sold_on = days.earlier(months, day)
        got_on = sold_on - timedelta(days=18)
        device = fill.device(
            kind, name, "listed", got_on - timedelta(days=3), got_on, price, condition="working", charger=True, **more
        )
        fill.check(device, got_on + timedelta(days=4), marks=True)
        if kind == "laptop":
            fill.cost("shipping", 6, got_on, device=device)
        if "Inspiron" in name:
            fill.part("SSD 480 GB", "drive", "installed", got_on + timedelta(days=3), device, price=22)
        fill.sell(device, sold_for, sold_on)


def _paid_off(fill: Filler, days: Days) -> None:
    """A device in the For parts pile whose parts were worth all that it cost. One of them is sold, one is in stock."""
    got_on, taken_on = days.earlier(2, 3), days.earlier(2, 20)
    device = fill.device(
        "laptop", "Toshiba Satellite L50", "arrived", got_on, got_on, 25, condition="dead", charger=False,
        cpu="i3-4005U", note="Water damage, does not turn on.",
    )
    fill.check(device, got_on, items=1, failed={"powers_on": "No light at all"})
    put_in_pile(device)
    fill.part("Screen 15.6 inch", "screen", "sold", days.earlier(1, 12), out_of=(device, 15, taken_on), sold_for=22)
    fill.part("Keyboard L50", "keyboard", "in_stock", taken_on, out_of=(device, 10, taken_on))


def _the_lot(fill: Filler, days: Days) -> None:
    """Four laptops for 140 together. Three are sold this month, and the fourth gave two of them a part."""
    got_on, swapped_on = days.ago(12), days.ago(9)
    lot = fill.lot("Lot of 4 laptops", 120, ['Dell 14"', 'Aspire 3 17"', "Latitude E5430", "Old Acer"], got_on)
    fill.cost("shipping", 20, got_on, lot=lot)
    dell, aspire, latitude, acer = lot.devices
    for device, more in (
        (dell, {"cpu": "i5-1135G7", "ram_gb": 16, "drive_type": "ssd", "drive_gb": 240, "condition": "working",
                "grade": "A", "charger": False, "battery_health": 78}),
        (aspire, {"cpu": "i3-1115G4", "ram_gb": 8, "drive_type": "ssd", "drive_gb": 256, "condition": "working",
                  "grade": "B", "charger": True, "battery_health": 91}),
        (latitude, {"cpu": "i5-3210M", "ram_gb": 4, "drive_type": "hdd", "drive_gb": 320, "condition": "working",
                    "grade": "C", "charger": True, "battery_health": 46}),
        (acer, {"cpu": "Pentium B950", "drive_type": "none", "condition": "partly", "grade": "C", "charger": False,
                "note": "The hinges are broken."}),
    ):
        set_values(device, more | {"serial": fill.serial()})
    fill.part("SSD", "drive", "installed", swapped_on, dell, out_of=(acer, 15, swapped_on))
    fill.part("RAM", "ram", "installed", swapped_on, aspire, out_of=(acer, 10, swapped_on))
    put_in_pile(acer)
    fill.check(acer, got_on, items=3, failed={"screen": "Dark on the left side"})
    for device, price, day in ((dell, 120, 5), (aspire, 100, 3), (latitude, 70, 1)):
        fill.check(device, days.ago(8), marks=True)
        fill.sell(device, price, days.this_month(day))
    fill.photo(dell, 1, 2, 3)


def _in_work(fill: Filler, days: Days) -> None:
    """What is kept, was not looked at yet, is being tested or waits for parts."""
    fill.device(
        "laptop", "Lenovo ThinkPad T430", "kept", days.ago(78), days.ago(75), 40, condition="working", grade="C",
        charger=True, cpu="i5-3320M", ram_gb=8, drive_type="ssd", drive_gb=240, battery_health=54,
        note="Used on the workbench for testing drives.",
    )
    probook = fill.device(
        "laptop", "HP ProBook 450 G7", "testing", days.ago(18), days.ago(15), 95, condition="partly", grade="B",
        charger=True, cpu="i5-10210U", ram_gb=8, drive_type="ssd", drive_gb=256, battery_health=31,
    )
    fill.check(probook, days.ago(3), items=7, failed={"usb": "The left port is loose"})
    fill.part("Battery", "battery", "arrived", days.ago(1), probook, price=24)
    latitude = fill.device(
        "laptop", "Dell Latitude 5490", "waiting", days.ago(16), days.ago(14), 65, condition="partly", grade="B",
        charger=False, cpu="i5-8350U", drive_type="ssd", drive_gb=256, battery_health=42,
        battery_percent=20, battery_on=days.ago(6), note="Came without RAM.",
    )
    fill.check(latitude, days.ago(13), items=1)
    fill.part("Battery", "battery", "installed", days.ago(14), latitude, health="weak")
    fill.part("RAM 8 GB DDR4", "ram", "to_order", days.ago(13), latitude)
    iphone = fill.device(
        "phone", "Apple iPhone 11", "waiting", days.ago(10), days.ago(10), 4305, "MKD", condition="partly", grade="C",
        charger=False, cpu="A13", ram_gb=4, drive_gb=64, battery_health=74, note="The glass is cracked.",
    )
    fill.cost("shipping", 4, days.ago(10), device=iphone)
    fill.check(iphone, days.ago(9), items=5, failed={"touch": "No touch at the top"})
    fill.part("Screen", "screen", "ordered", days.ago(4), iphone, price=32)
    fill.part("Battery", "battery", "to_order", days.ago(4), iphone, price=18)
    fill.photo(iphone, 3, 2)
    aspire = fill.device(
        "laptop", "Acer Aspire 5 A515", "testing", days.ago(4), days.ago(4), None, grade="B", charger=True,
        cpu="Ryzen 5 3500U", ram_gb=8, drive_type="ssd", drive_gb=512, battery_health=80,
        note="Swapped for two old monitors.",
    )
    fill.part("Webcam", "camera", "installed", days.ago(4), aspire, health="dead")
    fill.device(
        "tablet", "Samsung Galaxy Tab A8", "arrived", days.ago(5), days.ago(1), 40, cpu="Unisoc T618", ram_gb=3,
        drive_gb=32,
    )


def _for_sale(fill: Filler, days: Days) -> None:
    """Ready, listed or reserved. Two of them are due for charging, one is in two weeks, and one has no reminders."""
    ipad = fill.device(
        "tablet", "Apple iPad 6", "listed", days.ago(88), days.ago(85), 60, expected=110, condition="working",
        grade="A", charger=True, cpu="A10", ram_gb=2, drive_gb=32, battery_health=86,
        battery_percent=80, battery_on=days.ago(77),
    )
    fill.check(ipad, days.ago(82), marks=True)
    fill.photo(ipad, 1, 2, 3)
    # Two identical ones, which only their numbers tell apart.
    first, second = (
        fill.device(
            "laptop", "Lenovo ThinkPad T480", "ready", days.ago(11), days.ago(9), 85, expected=150,
            condition="working", grade="B", charger=True, cpu="i5-8350U", ram_gb=16, drive_type="ssd", drive_gb=512,
            battery_health=health, battery_percent=percent, battery_on=percent and days.ago(1),
        )
        for health, percent in ((83, 35), (67, None))
    )
    fill.check(first, days.ago(4), failed={"trackpad": "The left button sticks"}, marks=True)
    fill.check(second, days.ago(4), items=10)
    fill.photo(first, 4, 6)
    galaxy = fill.device(
        "phone", "Samsung Galaxy A52", "listed", days.ago(22), days.ago(8), 54, "USD", expected=95,
        condition="working", grade="B", charger=False, cpu="Snapdragon 720G", ram_gb=6, drive_gb=128,
        battery_health=85, battery_percent=30, battery_on=days.ago(7), remind=False,
    )
    fill.check(galaxy, days.ago(7), marks=True)
    pixel = fill.device(
        "phone", "Google Pixel 6a", "reserved", days.ago(9), days.ago(7), 75, expected=130, condition="working",
        grade="A", charger=True, cpu="Tensor", ram_gb=6, drive_gb=128, battery_health=92,
    )
    fill.check(pixel, days.ago(6), marks=True)
    fill.photo(pixel, 4, 5)


def _not_here_yet(fill: Filler, days: Days) -> None:
    fill.device("phone", "Apple iPhone SE 2020", "on_the_way", days.ago(5), None, 45, cpu="A13", drive_gb=64)
    fill.device("laptop", "Apple MacBook Air 13", "bought", days.ago(2), None, 120, cpu="i5-5350U", ram_gb=8)


def _stock_and_general_costs(fill: Filler, days: Days) -> None:
    """A spare part, one that was a loss, and something in every month that belongs to no device."""
    fill.part("SSD 256 GB", "drive", "in_stock", days.ago(20), price=18)
    fill.part("Charger 65 W", "charger", "thrown_away", days.earlier(2, 9), price=8, health="dead")
    fill.cost("fees", 5, days.earlier(3, 12), "Listing fees")
    fill.cost("fuel", 11, days.earlier(2, 3), "Trip to the flea market")
    fill.cost("supplies", 14, days.earlier(1, 5), "Screwdriver set")
    fill.cost("supplies", 6, days.this_month(4), "Cleaning spray and paste")
