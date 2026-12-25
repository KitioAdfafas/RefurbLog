"""How a device and its details read as text."""

from datetime import date

from refurblog.models import DRIVE_TYPES, Device
from refurblog.money import money_text, to_home


def device_name(device: Device) -> str:
    """Brand and model, without the brand twice when the model already starts with it."""
    brand, model = device.brand, device.model
    if not brand or f"{model} ".casefold().startswith(f"{brand} ".casefold()):
        return model
    return f"{brand} {model}"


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
    """The price, such as "30 EUR (1,845 MKD)". Empty if none is noted.

    The second amount also shows a mistake in the rate.
    """
    if device.price_cents is None:
        return ""
    price = money_text(device.price_cents, device.currency)
    if device.currency == home:
        return price
    return f"{price} ({money_text(to_home(device.price_cents, device.currency, device.rate, home), home)})"


def day_text(day: date) -> str:
    """A date such as "24 December 2026"."""
    return f"{day.day} {day:%B %Y}"
