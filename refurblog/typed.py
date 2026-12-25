"""Reads what was typed in a form, for devices and lots."""

import re
from collections.abc import Container, Mapping
from datetime import date, timedelta

from refurblog.device_store import today
from refurblog.money import RATE_ONE, read_money, read_rate

LONGEST_TEXT = 200
LONGEST_NOTE = 5000
FIRST_DAY = date(2000, 1, 1)
BIGGEST_SIZE = 1_000_000  # GB


class Typed:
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

    def pick(self, name: str, codes: Container[str], message: str = "") -> str | None:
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

    def money(self, name: str) -> int | None:
        """An amount in cents, or None if the field is empty."""
        text = self.text(name)
        if not text:
            return None
        try:
            return read_money(text)
        except ValueError:
            self.errors[name] = "Type an amount, such as 120 or 120.50."
            return None

    def rate(self, name: str, currency: str | None, home: str) -> int | None:
        """The rate in millionths. The home currency needs none, so whatever was typed does not matter.

        The page can still have the rate of a currency that was picked before. That one is not used.
        """
        if currency == home:
            return RATE_ONE
        try:
            return read_rate(self.text(name) if self.text(f"{name}_for") == currency else "")
        except ValueError:
            self.errors[name] = "Type the rate, such as 61.5."
            return None

    def day(self, name: str, missing: str = "Type the date you got it.") -> date | None:
        try:
            day = date.fromisoformat(self.text(name))
        except ValueError:
            self.errors[name] = missing
            return None
        # One day ahead is fine, because the server can be in another time zone.
        if not FIRST_DAY <= day <= today() + timedelta(days=1):
            self.errors[name] = "The date must be between 1 January 2000 and tomorrow."
        return day
