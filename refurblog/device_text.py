"""How a device and its details read as text."""

import re
from datetime import date

from refurblog.models import DRIVE_TYPES, HEALTHS, PART_KINDS, Cost, Device, Lot, Part
from refurblog.money import money_text
from refurblog.sums import PileRow, cost_home, home_prices


def device_name(device: Device) -> str:
    """Brand and model."""
    return device.name


def size_text(gb: int) -> str:
    """GB, or TB from 1000 GB on. Both 1000 and 1024 GB are 1 TB."""
    if gb < 1000:
        return f"{gb} GB"
    if gb % 1024 == 0:
        return f"{gb // 1024} TB"
    return f"{gb / 1000:.1f}".removesuffix(".0") + " TB"


def drive_text(device: Device) -> str:
    """Size and type of the drive, such as "240 GB SSD". Empty if nothing is noted."""
    if device.drive_type == "none":
        return DRIVE_TYPES["none"]
    size = size_text(device.drive_gb) if device.drive_gb else ""
    return f"{size} {DRIVE_TYPES.get(device.drive_type, '')}".strip()


def specs_line(device: Device) -> str:
    """The specs in one line, such as "i5-1135G7, 16 GB, 240 GB SSD"."""
    ram = size_text(device.ram_gb) if device.ram_gb else ""
    drive = "no drive" if device.drive_type == "none" else drive_text(device)
    return ", ".join(filter(None, [device.cpu, ram, drive])) or "No specs yet"


def price_text(device: Device, home: str) -> str:
    """The price or the share of the lot, such as "30 EUR (1,845 MKD)". Empty if none is noted.

    The second amount also shows a mistake in the rate.
    """
    if device.price_cents is None:
        return ""
    lot = device.lot
    currency = lot.currency if lot else device.currency
    price = money_text(device.price_cents, currency)
    if currency == home:
        return price
    # All devices of a lot together, so that they add up to what the lot costs in the home currency.
    cents = home_prices(lot.devices if lot else [device], home)[device.id]
    return f"{price} ({money_text(cents, home)})"


def cost_text(cost: Cost, home: str) -> str:
    """The amount of a cost, such as "20 USD (1,138 MKD)"."""
    return both_text(cost.amount_cents, cost.currency, cost_home(cost, home), home)


def both_text(cents: int, currency: str, home_cents: int, home: str) -> str:
    """An amount as it was typed, and in the home currency if that is another one."""
    amount = money_text(cents, currency)
    return amount if currency == home else f"{amount} ({money_text(home_cents, home)})"


def part_name(part: Part) -> str:
    """The name of a part, and its health if that is not good, such as "Battery, weak"."""
    return part.name if part.health == "good" else f"{part.name}, {HEALTHS[part.health].lower()}"


def kind_text(kind: str) -> str:
    """The kind of a part inside a sentence, such as "battery" or "RAM"."""
    text = PART_KINDS[kind]
    return "part" if kind == "other" else text if text.isupper() else text.lower()


def part_place(part: Part) -> str:
    """Where a part is that came out of a device, such as "is in stock". For a sentence that starts with it."""
    if part.state == "installed":
        return f"is in {part.device.name}"
    return {"in_stock": "is in stock", "sold": "was sold"}.get(part.state, "was thrown away")


def pile_text(row: PileRow) -> str:
    """What a device in the For parts pile cost and gave, such as "Cost 35, took out SSD and RAM"."""
    names = [part.name for part in row.taken]
    taken = "nothing taken out yet"
    if names:
        taken = f"took out {' and '.join(names) if len(names) < 3 else f'{len(names)} parts'}"
    return f"{taken[0].upper()}{taken[1:]}" if row.left is None else f"Cost {money_text(row.cost)}, {taken}"


def site_name(link: str) -> str:
    """Where a shop link leads, such as "shop.com". The rest of the address can be very long."""
    return re.split("[/?#]", link)[2]


def month_text(day: date) -> str:
    """The month of a date, such as "December 2026"."""
    return f"{day:%B %Y}"


def lot_price(lot: Lot) -> int | None:
    """What a lot costs, in cents of its currency. Without a total, these are the prices of its devices."""
    if lot.total_cents is not None:
        return lot.total_cents
    prices = [device.price_cents for device in lot.devices if device.price_cents is not None]
    return sum(prices) if prices else None


def day_text(day: date) -> str:
    """A date such as "24 December 2026"."""
    return f"{day.day} {day:%B %Y}"


def short_day(day: date, today: date) -> str:
    """A date such as "24 December". One in another year also says which year."""
    return day_text(day) if day.year != today.year else f"{day.day} {day:%B}"
