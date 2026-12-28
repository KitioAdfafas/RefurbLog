"""The test checklist and the checkmarks on the page of a device. One tap saves."""

from collections.abc import Callable
from threading import Lock

from flask import Blueprint, Flask, abort, redirect, render_template, request, url_for

from refurblog.check_store import CheckDoesNotFit, set_mark, set_note, set_result
from refurblog.database import get_db, home_currency
from refurblog.device_form import fields_of
from refurblog.devices import DEVICE
from refurblog.models import CHECKS, MARKS, RESULTS, Check, Device
from refurblog.sums import device_sums
from refurblog.typed import Typed

checks = Blueprint("checks", __name__, url_prefix="/devices")

# What Pass says about the items where the name does not make it clear.
PASS_MEANS = {
    "bios_lock": "Pass means no lock",
    "account_lock": "Pass means no lock",
    "imei": "Pass means not blocked",
}

# Taps are saved in the order they came. If several wait for the database, SQLite lets any of them go first,
# and of two quick taps the first one could win.
saving = Lock()


def init_checks(app: Flask) -> None:
    """Give the app the addresses that save the checklist, and what the device page needs to show it."""
    app.register_blueprint(checks)
    app.add_template_filter(saved_checks)
    app.add_template_filter(tested_text)
    app.jinja_env.globals.update(CHECKS=CHECKS, MARKS=MARKS, RESULTS=RESULTS, PASS_MEANS=PASS_MEANS)


def saved_checks(device: Device) -> dict[str, Check]:
    """Every item and checkmark of its type, with what is saved. One without a row is not tested."""
    saved = {check.item: check for check in device.checks}
    items = [*CHECKS[device.type], *MARKS[device.type]]
    return {item: saved.get(item) or Check(item=item, result="not_tested", note="") for item in items}


def tested_text(device: Device) -> str:
    """How far the checklist is, such as "3 of 13 tested, 1 failed"."""
    items = CHECKS[device.type]
    results = [check.result for check in device.checks if check.item in items]
    failed = results.count("fail")
    text = f"{results.count('pass') + failed} of {len(items)} tested"
    return f"{text}, {failed} failed" if failed else text


@checks.post(DEVICE + "/checks/<item>")
def result(device_id: int, item: str):
    """The buttons Pass, Fail and Not tested."""
    typed = Typed(request.form)
    picked = typed.pick("result", RESULTS, "Pick Pass, Fail or Not tested.")
    if typed.errors:
        return _refuse(device_id, item, "result", typed.errors["result"])
    return _save(set_result, device_id, item, picked, f"check-{item}")


@checks.post(DEVICE + "/checks/<item>/note")
def note(device_id: int, item: str):
    """The note of an item. The page sends it as soon as you go on to something else."""
    typed = Typed(request.form)
    text = typed.text("note")
    if typed.errors:
        return _refuse(device_id, item, "note", typed.errors["note"])
    return _save(set_note, device_id, item, text, f"check-{item}")


@checks.post(DEVICE + "/marks/<item>")
def mark(device_id: int, item: str):
    """The buttons Done and Undo of a checkmark."""
    return _save(set_mark, device_id, item, request.form.get("done") == "yes", f"mark-{item}")


def _save(save: Callable[..., bool], device_id: int, item: str, value: str | bool, place: str):
    """Save it and lead back to its place on the device page. HTMX follows, and takes its part of that page."""
    db = get_db()
    # End the read of the login check. While this one waits, it would keep the one before it from saving.
    db.rollback()
    try:
        with saving:
            found = save(db, device_id, item, value)
    except CheckDoesNotFit:
        return _device_page(_device_or_404(device_id), changed=True), 409
    if not found:
        abort(404)
    return redirect(url_for("devices.show", device_id=device_id, _anchor=place))


def _refuse(device_id: int, item: str, field: str, message: str):
    """The device page with what was typed and this message, unless the item is not on its list any more."""
    device = _device_or_404(device_id)
    if item not in CHECKS[device.type]:
        return _device_page(device, changed=True), 409
    name = f"{field}-{item}"
    return _device_page(device, {name: request.form.get(field, "")}, {name: message}), 422


def _device_or_404(device_id: int) -> Device:
    return get_db().get(Device, device_id) or abort(404)


def _device_page(device: Device, typed: dict | None = None, errors: dict | None = None, changed: bool = False) -> str:
    home = home_currency()
    return render_template(
        "device.html",
        device=device,
        sums=device_sums([device], home)[device.id],
        typed=fields_of(device, home) | (typed or {}),
        errors=errors or {},
        changed=changed,
    )
