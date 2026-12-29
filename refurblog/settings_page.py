"""The Settings page: the waiting times of the charging reminders, and the home currency."""

import re

from flask import Blueprint, Flask, Response, redirect, render_template, request, url_for

from refurblog.database import get_db, get_settings
from refurblog.models import CURRENCIES, LOW_BATTERY
from refurblog.settings_store import change_currency, change_waits, currency_locked
from refurblog.typed import Typed

# The database has the same limits.
MOST_DAYS = 30
MOST_MONTHS = 12

settings_page = Blueprint("settings_page", __name__)


def init_settings_page(app: Flask) -> None:
    """Give the app its Settings page."""
    app.register_blueprint(settings_page)


@settings_page.get("/settings")
def show():
    """Everything that can be set."""
    return settings_page_text()


@settings_page.post("/settings/reminders")
def save_waits():
    """Change how long a device can wait before it needs charging."""
    typed = Typed(request.form)
    low_days = _whole_number(typed, "low_wait_days", MOST_DAYS)
    high_months = _whole_number(typed, "high_wait_months", MOST_MONTHS)
    if typed.errors:
        return settings_page_text(typed.errors, _typed("low_wait_days", "high_wait_months")), 422
    change_waits(get_db(), low_days, high_months)
    return redirect(url_for("settings_page.show"))


@settings_page.post("/settings/currency")
def save_currency():
    """Change the home currency, as long as there is no price."""
    typed = Typed(request.form)
    currency = typed.pick("currency", CURRENCIES, "Pick your home currency.")
    if typed.errors:
        return settings_page_text(typed.errors, _typed("currency")), 422
    if not change_currency(get_db(), currency):
        message = "The home currency was not changed, because a price was saved in the meantime."
        return settings_page_text(message=message), 409
    return redirect(url_for("settings_page.show"))


@settings_page.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then does not bring back old values."""
    response.headers["Cache-Control"] = "no-store"
    return response


def settings_page_text(errors: dict | None = None, typed: dict | None = None, message: str = "") -> str:
    """The whole page. Every field that is not in `typed` shows what is saved.

    `errors` has a message for every field with a mistake, and `message` is shown above everything.
    """
    settings = get_settings()
    saved = {
        "low_wait_days": settings.low_wait_days,
        "high_wait_months": settings.high_wait_months,
        "currency": settings.home_currency,
    }
    return render_template(
        "settings.html",
        typed=saved | (typed or {}),
        errors=errors or {},
        message=message,
        home=settings.home_currency,
        locked=currency_locked(get_db()),
        low_battery=LOW_BATTERY,
    )


def _whole_number(typed: Typed, name: str, most: int) -> int:
    """A whole number from 1 to `most`. After a mistake there is a message, and the number means nothing."""
    text = typed.text(name)
    number = int(text) if re.fullmatch(r"\d{1,9}", text) else 0
    if not 1 <= number <= most:
        typed.errors[name] = f"Type a whole number from 1 to {most}."
    return number


def _typed(*names: str) -> dict[str, str]:
    """What was typed in these fields, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in names}
