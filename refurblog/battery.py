"""The Battery box on the page of a device, and Charged on the dashboard."""

from collections.abc import Callable

from flask import Blueprint, Flask, abort, redirect, request, url_for

from refurblog.battery_store import BatteryDoesNotFit, set_battery, set_remind
from refurblog.database import get_db, get_settings
from refurblog.device_store import today
from refurblog.device_text import day_text
from refurblog.devices import DEVICE, device_page
from refurblog.models import Device
from refurblog.pages import home_page
from refurblog.reminders import can_remind, due_on
from refurblog.typed import Typed

battery = Blueprint("battery", __name__, url_prefix="/devices")


def init_battery(app: Flask) -> None:
    """Give the app the addresses that save the battery, and what the device page needs to show it."""
    app.register_blueprint(battery)
    app.add_template_filter(charge_text)
    app.jinja_env.globals.update(can_remind=can_remind)


def charge_text(device: Device) -> str:
    """When to charge it, such as "Charge it on 25 December 2026." Empty without a percentage or reminders."""
    due = due_on(device, get_settings())
    if due is None:
        return ""
    if due > today():
        return f"Charge it on {day_text(due)}."
    return "Charge it today." if due == today() else f"Charge it now. It was due on {day_text(due)}."


@battery.post(DEVICE + "/battery")
def charged(device_id: int):
    """The new percentage, from the device page or from the dashboard."""
    typed = Typed(request.form)
    percent = typed.percent("percent")
    if percent is None:
        return _refuse(device_id, typed.errors.get("percent", "Type a number from 0 to 100."))
    return _save(set_battery, device_id, percent)


@battery.post(DEVICE + "/remind")
def remind(device_id: int):
    """The button that turns the reminders of a device on or off."""
    return _save(set_remind, device_id, request.form.get("on") == "yes")


def _save(save: Callable[..., bool], device_id: int, value: int | bool):
    """Save it and lead back to the page where it was tapped."""
    try:
        found = save(get_db(), device_id, value)
    except BatteryDoesNotFit:
        return device_page(_device_or_404(device_id), changed=True), 409
    if not found:
        abort(404)
    if _from_dashboard():
        return redirect(url_for("pages.home"))
    return redirect(url_for("devices.show", device_id=device_id, _anchor="battery"))


def _refuse(device_id: int, message: str):
    """The same page again, with what was typed and this message. Nothing was saved."""
    device = _device_or_404(device_id)
    if not can_remind(device):
        return device_page(device, changed=True), 409
    typed, errors = {"percent": request.form.get("percent", "")}, {"percent": message}
    due = due_on(device, get_settings())
    # If it was charged in the meantime, the dashboard has no place for the message.
    if _from_dashboard() and due and due <= today():
        return home_page(device_id, typed, errors), 422
    return device_page(device, typed, errors), 422


def _from_dashboard() -> bool:
    return request.form.get("from") == "dashboard"


def _device_or_404(device_id: int) -> Device:
    return get_db().get(Device, device_id) or abort(404)
