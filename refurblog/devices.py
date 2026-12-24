"""The pages to add a device and to look at one."""

import hashlib
import json
import secrets

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for

from refurblog import device_text
from refurblog.database import get_db
from refurblog.device_form import FOLDED, new_fields, read_device
from refurblog.device_store import add_device
from refurblog.models import CONDITIONS, DRIVE_TYPES, GRADES, STATUSES, TYPES, Device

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
        device_text.day_text,
    ):
        app.add_template_filter(text)
    app.jinja_env.globals.update(
        TYPES=TYPES,
        STATUSES=STATUSES,
        CONDITIONS=CONDITIONS,
        GRADES=GRADES,
        DRIVE_TYPES=DRIVE_TYPES,
        FOLDED=FOLDED,
    )


@devices.route("/add", methods=["GET", "POST"])
def add():
    """Add a device, then show it."""
    if request.method != "POST":
        return _add_page(new_fields(), {})
    values, errors = read_device(request.form)
    if errors:
        typed = {name: request.form.get(name, "") for name in new_fields()}
        return _add_page(typed, errors), 422
    return redirect(url_for("devices.show", device_id=add_device(get_db(), values, _form_key())))


@devices.get(DEVICE)
def show(device_id: int):
    """Everything about one device."""
    device = get_db().get(Device, device_id)
    if device is None:
        abort(404)
    return render_template("device.html", device=device)


@devices.after_request
def forget_add_page(response: Response) -> Response:
    """The Back button then opens a fresh form, so an identical device can be added next."""
    if request.endpoint == "devices.add":
        response.headers["Cache-Control"] = "no-store"
    return response


def _add_page(typed: dict, errors: dict) -> str:
    # The hidden value is new every time, also after a mistake, because nothing was saved yet.
    return render_template(
        "device_add.html", typed=typed, errors=errors, once=secrets.token_hex(16)
    )


def _form_key() -> str:
    """The same for a form that was sent twice, and different for everything else."""
    if not request.form.get("once"):
        return secrets.token_hex(32)
    sent = sorted(
        (name, text) for name, text in request.form.items(multi=True) if name != "csrf_token"
    )
    return hashlib.sha256(json.dumps(sent).encode()).hexdigest()
