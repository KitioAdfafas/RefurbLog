"""Turns what was typed about a device into values, or into messages about mistakes."""

import re
from collections.abc import Mapping
from datetime import date, timedelta

from refurblog.device_store import today
from refurblog.models import (
    CONDITIONS,
    DRIVE_TYPES,
    GRADES,
    NOT_HERE_YET,
    STATUSES,
    TYPES,
    Device,
)

LONGEST_TEXT = 200
LONGEST_NOTE = 5000
FIRST_DAY = date(2000, 1, 1)
BIGGEST_SIZE = 1_000_000  # GB
CHARGER = {"yes": True, "no": False}

# The fields under "More details".
FOLDED = (
    "brand",
    "serial",
    "cpu",
    "ram_gb",
    "drive_type",
    "drive_gb",
    "condition",
    "grade",
    "charger",
    "battery_health",
    "note",
)


def new_fields() -> dict[str, str]:
    """What each field of the Add page starts with."""
    return {
        "type": "laptop",
        "model": "",
        "status": "arrived",
        "got_on": today().isoformat(),
        **dict.fromkeys(FOLDED, ""),
        "condition": "untested",
    }


def fields_of(device: Device) -> dict[str, str]:
    """What each field starts with when a device is edited."""
    fields = {name: getattr(device, name) for name in new_fields()}
    fields["got_on"] = (device.got_on or today()).isoformat()
    fields["charger"] = {True: "yes", False: "no"}.get(device.charger)
    return {name: "" if value is None else str(value) for name, value in fields.items()}


def read_device(form: Mapping[str, str]) -> tuple[dict, dict]:
    """The values to save, and a message for every field with a mistake.

    When there are messages, the values are not complete and must not be saved.
    """
    typed = _Typed(form)
    values = {
        "type": typed.pick("type", TYPES, "Pick laptop, phone or tablet."),
        "model": typed.text("model"),
        "status": typed.pick("status", STATUSES, "Pick a status."),
        "brand": typed.text("brand"),
        "serial": typed.text("serial"),
        "cpu": typed.text("cpu"),
        "ram_gb": typed.size("ram_gb"),
        "drive_type": None,
        "drive_gb": typed.size("drive_gb"),
        "condition": typed.pick("condition", CONDITIONS) or "untested",
        "grade": typed.pick("grade", GRADES),
        "charger": CHARGER.get(typed.pick("charger", CHARGER)),
        "battery_health": typed.percent("battery_health"),
        "note": typed.text("note", LONGEST_NOTE),
    }
    if not values["model"]:
        typed.errors.setdefault("model", "Type the model.")
    # The page hides these two when they do not matter, so a mistake there would be a riddle.
    if values["type"] == "laptop":
        values["drive_type"] = typed.pick("drive_type", DRIVE_TYPES)
    if values["status"] not in NOT_HERE_YET:
        values["got_on"] = typed.day("got_on")
    if values["drive_type"] == "none" and values["drive_gb"]:
        typed.errors["drive_gb"] = "Pick a drive type, or leave the size empty."
    return values, typed.errors


def read_status(form: Mapping[str, str], has_number: bool) -> tuple[dict, dict]:
    """The same for the status box, which only asks for the date when a number is due."""
    typed = _Typed(form)
    values = {"status": typed.pick("status", STATUSES, "Pick a status.")}
    if not has_number and values["status"] not in NOT_HERE_YET:
        values["got_on"] = typed.day("got_on")
    return values, typed.errors


class _Typed:
    """Reads one field after the other and collects the mistakes."""

    def __init__(self, form: Mapping[str, str]):
        self._form = form
        self.errors: dict[str, str] = {}

    def text(self, name: str, longest: int = LONGEST_TEXT) -> str:
        # Browsers send two characters for one line break.
        text = self._form.get(name, "").replace("\r\n", "\n").strip()
        if len(text) > longest:
            self.errors[name] = f"Use at most {longest} characters."
        return text

    def pick(self, name: str, codes: Mapping[str, object], message: str = "") -> str | None:
        """One of the codes. Without a message of its own, the field may be empty."""
        code = self._form.get(name, "")
        if code in codes:
            return code
        if code or message:
            self.errors[name] = message or "Pick one from the list."
        return None

    def size(self, name: str) -> int | None:
        """A size in GB. "16 GB" and "1 TB" work too."""
        text = self.text(name)
        if not text:
            return None
        match = re.fullmatch(r"(\d{1,9})\s*(gb|tb)?", text, re.IGNORECASE)
        if match:
            gb = int(match[1]) * (1000 if (match[2] or "").lower() == "tb" else 1)
            if 1 <= gb <= BIGGEST_SIZE:
                return gb
        self.errors[name] = "Type a whole number of GB, such as 16."
        return None

    def percent(self, name: str) -> int | None:
        text = self.text(name)
        if not text:
            return None
        match = re.fullmatch(r"(\d{1,9})\s*%?", text)
        if match and int(match[1]) <= 100:
            return int(match[1])
        self.errors[name] = "Type a number from 0 to 100."
        return None

    def day(self, name: str) -> date | None:
        try:
            day = date.fromisoformat(self.text(name))
        except ValueError:
            self.errors[name] = "Type the date you got it."
            return None
        # One day ahead is fine, because the server can be in another time zone.
        if not FIRST_DAY <= day <= today() + timedelta(days=1):
            self.errors[name] = "The date must be between 1 January 2000 and tomorrow."
        return day
