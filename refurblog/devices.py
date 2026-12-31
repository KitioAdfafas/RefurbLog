"""The pages to add, show, change and delete a device."""

from collections.abc import Sequence

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for

from refurblog import device_text
from refurblog.database import get_db, home_currency
from refurblog.device_form import FOLDED, fields_of, new_fields, read_device, read_status
from refurblog.device_store import (
    DeviceChanged,
    PartDoesNotFit,
    PartsElsewhere,
    SaleDoesNotFit,
    add_device,
    can_be_for_parts,
    change_device,
    delete_device,
    device_state,
    move_to_for_parts,
    parts_elsewhere,
    waiting_state,
)
from refurblog.models import CONDITIONS, DRIVE_TYPES, GRADES, PICK_STATUSES, STATUSES, TYPES, Device, Part
from refurblog.once import form_key, new_key
from refurblog.sums import DeviceSums, device_sums

devices = Blueprint("devices", __name__, url_prefix="/devices")

# The biggest id SQLite knows. A longer one is simply an unknown address.
DEVICE = "/<int(max=9223372036854775807):device_id>"


def init_devices(app: Flask) -> None:
    """Give the app its device pages, and the lists and texts they show."""
    app.register_blueprint(devices)
    for text in (
        device_text.device_name,
        device_text.size_text,
        device_text.drive_text,
        device_text.specs_line,
        device_text.price_text,
        device_text.lot_price,
        device_text.day_text,
        device_text.short_day,
    ):
        app.add_template_filter(text)
    app.jinja_env.globals.update(
        TYPES=TYPES,
        STATUSES=STATUSES,
        PICK_STATUSES=PICK_STATUSES,
        CONDITIONS=CONDITIONS,
        GRADES=GRADES,
        DRIVE_TYPES=DRIVE_TYPES,
        FOLDED=FOLDED,
        can_be_for_parts=can_be_for_parts,
    )


@devices.route("/add", methods=["GET", "POST"])
def add():
    """Add a device, then show it."""
    if request.method != "POST":
        return _add_page(new_fields(home_currency()), {})
    values, errors = read_device(request.form, home_currency())
    if errors:
        return _add_page(_typed(), errors), 422
    return redirect(url_for("devices.show", device_id=add_device(get_db(), values, form_key())))


@devices.get(DEVICE)
def show(device_id: int):
    """Everything about one device."""
    return device_page(_device_or_404(device_id))


@devices.route(DEVICE + "/edit", methods=["GET", "POST"])
def edit(device_id: int):
    """Change everything about a device except its number."""
    device = _device_or_404(device_id)
    if request.method != "POST":
        return _edit_page(device, fields_of(device, home_currency()), {})
    values, errors = read_device(request.form, home_currency(), device)
    if not errors:
        try:
            return _change(device_id, values)
        except SaleDoesNotFit:
            # It was sold in this very moment, so now there is a message.
            _, errors = read_device(request.form, home_currency(), _device_or_404(device_id))
    typed = _typed()
    if "status" not in request.form:
        typed["status"] = device.status  # It was sold or for parts when the page was opened.
    if "price" not in request.form and "bought_on" not in request.form:
        # It was in a lot when the page was opened. Empty fields would now take its price away.
        saved = fields_of(device, home_currency())
        typed |= {name: saved[name] for name in ("price", "currency", "rate", "rate_for", "bought_on")}
    return _edit_page(device, typed, errors), 422


@devices.post(DEVICE + "/status")
def status(device_id: int):
    """The status box on the device page."""
    device = _device_or_404(device_id)
    values, errors = read_status(request.form, device)
    if errors:
        # A status that does not exist cannot be shown in the box, so it shows the saved one.
        typed = _typed() | {"status": values["status"] or device.status}
        return device_page(device, typed, errors), 422
    return _change(device_id, values)


@devices.route(DEVICE + "/for-parts", methods=["GET", "POST"])
def for_parts(device_id: int):
    """Ask first, then move the device to the For parts pile for good."""
    if request.method != "POST":
        device = _device_or_404(device_id)
        # In the pile already, such as after the Back button.
        return _show(device_id) if device.status == "for_parts" else _for_parts_page(device)
    try:
        if not move_to_for_parts(get_db(), device_id, request.form.get("seen", "")):
            abort(404)
    except (DeviceChanged, PartDoesNotFit):
        # The page then says what stays with you now, or why it cannot be moved.
        return _for_parts_page(_device_or_404(device_id), changed=True), 409
    return _show(device_id)


@devices.route(DEVICE + "/delete", methods=["GET", "POST"])
def delete(device_id: int):
    """Ask first, then delete the device for good."""
    if request.method != "POST":
        return _delete_page(_device_or_404(device_id))
    try:
        # After a double tap the device is already gone, which is what was asked for.
        delete_device(get_db(), device_id, request.form.get("seen"))
    except (DeviceChanged, PartsElsewhere):
        # The page then says what is deleted now, or why it cannot be.
        return _delete_page(_device_or_404(device_id), changed=True), 409
    return redirect(url_for("pages.home"))


@devices.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form.

    An identical device can be added next, and Edit does not bring back old values.
    """
    if request.endpoint in ("devices.add", "devices.edit"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _device_or_404(device_id: int) -> Device:
    return get_db().get(Device, device_id) or abort(404)


def _show(device_id: int) -> Response:
    return redirect(url_for("devices.show", device_id=device_id))


def _change(device_id: int, values: dict) -> Response:
    """Save the changes and show the device, unless it was deleted in the meantime."""
    if not change_device(get_db(), device_id, values):
        abort(404)
    return _show(device_id)


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in new_fields(home_currency())}


def _sums(device: Device) -> DeviceSums:
    return device_sums([device], home_currency())[device.id]


def device_page(
    device: Device,
    typed: dict | None = None,
    errors: dict | None = None,
    changed: bool = False,
    photo_problems: Sequence[str] = (),
) -> str:
    """Everything about one device. What was typed is shown in place of what is saved."""
    return render_template(
        "device.html",
        device=device,
        sums=_sums(device),
        typed=fields_of(device, home_currency()) | (typed or {}),
        errors=errors or {},
        changed=changed,
        photo_problems=photo_problems,
        once=new_key(),
    )


def _for_parts_page(device: Device, changed: bool = False) -> str:
    return render_template("for_parts.html", device=device, seen=waiting_state(device), changed=changed)


def _delete_page(device: Device, changed: bool = False) -> str:
    return render_template(
        "device_delete.html",
        device=device,
        sums=_sums(device),
        elsewhere=[(part, _why_it_matters(part, device)) for part in parts_elsewhere(device)],
        other_profits=_other_profits(device),
        seen=device_state(device),
        changed=changed,
    )


def _other_profits(device: Device) -> list[Device]:
    """The sold devices in its lot that would take over a share of its price or of the lot costs."""
    lot = device.lot
    if lot is None or not (lot.costs or (lot.total_cents is not None and device.price_cents)):
        return []
    return [other for other in lot.devices if other.sold_on and other is not device]


def _why_it_matters(part: Part, device: Device) -> str:
    """Where a part of this device is now, or which other one it is from."""
    if part.device_id != device.id:
        return device_text.part_place(part)
    return f"is from {[move.device.name for move in part.moves if move.device_id != device.id][-1]}"


def _edit_page(device: Device, typed: dict, errors: dict) -> str:
    return render_template(
        "device_edit.html",
        device=device,
        typed=typed,
        errors=errors,
        unfolded=True,
        number=device.number,
        sold=device.sold_on is not None,
        in_pile=device.status == "for_parts",
        lot=device.lot,
    )


def _add_page(typed: dict, errors: dict) -> str:
    # The hidden value is new every time, also after a mistake, because nothing was saved yet.
    return render_template(
        "device_add.html", typed=typed, errors=errors, once=new_key()
    )
