"""The pages to add and show a lot, and the rate field that the page of a device uses too."""

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for
from sqlalchemy import select

from refurblog.database import get_db, home_currency
from refurblog.lot_form import (
    MODES,
    MOST_ROWS,
    TOO_MANY,
    Row,
    change_rows,
    new_lot,
    preview,
    read_id,
    read_lot,
    read_rows,
)
from refurblog.lot_store import LotChanged, add_lot
from refurblog.models import CURRENCIES, Device, Lot
from refurblog.money import money_text, rate_pair, rate_text, to_home
from refurblog.once import form_key, new_key
from refurblog.rates import last_rate

lots = Blueprint("lots", __name__, url_prefix="/lots")

# The biggest id SQLite knows. A longer one is simply an unknown address.
LOT = "/<int(max=9223372036854775807):lot_id>"


def init_lots(app: Flask) -> None:
    """Give the app the pages of its lots, and what they and the price fields need."""
    app.register_blueprint(lots)
    app.add_template_filter(money_text)
    app.jinja_env.globals.update(
        CURRENCIES=CURRENCIES,
        MODES=MODES,
        home_currency=home_currency,
        rate_pair=rate_pair,
        to_home=to_home,
    )


@lots.route("/add", methods=["GET", "POST"])
def add():
    """Add a lot with its devices, then show it. Only the Save button saves."""
    if request.method != "POST":
        return _add_page(new_lot(home_currency()), [Row(), Row()], {}, new_key())
    rows = read_rows(request.form)
    do = request.form.get("do", "")
    if do != "save":
        changed = change_rows(rows, do, _single_device(request.form.get("bring", "")))
        full = do in ("row", "bring") and len(rows) >= MOST_ROWS and changed == rows
        errors = {"devices": TOO_MANY} if full else {}
        # Nothing was saved or refused, so this is still the same form.
        once = request.form.get("once") or new_key()
        return _add_page(_typed(), changed, errors, once, focus_last=do == "row")
    values, devices, errors = read_lot(request.form, home_currency(), _known(rows))
    picked = _single_device(request.form.get("bring", ""))
    if picked and picked.id not in [row.device_id for row in rows]:
        errors["bring"] = "Press Put in to add this device, or choose Pick one."
    if errors:
        return _add_page(_typed(), rows, errors, new_key()), 422
    status, got_on = values.pop("status"), values.pop("got_on")
    try:
        lot_id = add_lot(get_db(), values, devices, status, got_on, form_key())
    except LotChanged:
        return _add_page(_typed(), rows, _what_changed(rows), new_key()), 409
    return redirect(url_for("lots.show", lot_id=lot_id))


@lots.get(LOT)
def show(lot_id: int):
    """A lot with all its devices."""
    return render_template("lot.html", lot=get_db().get(Lot, lot_id) or abort(404))


@lots.get("/rate")
def rate():
    """The rate field for the currency that was just picked, with the last rate filled in."""
    currency = request.args.get("currency")
    if currency not in CURRENCIES:
        abort(404)
    known = last_rate(get_db(), currency)
    typed = {"currency": currency, "rate_for": currency, "rate": rate_text(known) if known else ""}
    return render_template("_rate_field.html", typed=typed, errors={})


@lots.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form, so that an identical lot can be added next."""
    if request.endpoint == "lots.add":
        response.headers["Cache-Control"] = "no-store"
    return response


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again."""
    return {name: request.form.get(name, "") for name in new_lot(home_currency())}


def _add_page(typed: dict, rows: list[Row], errors: dict, once: str, focus_last: bool = False) -> str:
    listed = {row.device_id for row in rows}
    single = get_db().scalars(select(Device).where(Device.lot_id.is_(None)).order_by(Device.id.desc()))
    return render_template(
        "lot_form.html",
        typed=typed,
        rows=rows,
        errors=errors,
        once=once,
        focus_last=focus_last,
        address=url_for("lots.add"),
        picked=request.form.get("bring", ""),
        single_devices=[device for device in single if device.id not in listed],
        split=preview(typed, rows),
    )


def _single_device(text: str) -> Device | None:
    """The device that was picked to go into the lot, if it is in no other lot."""
    device = get_db().get(Device, read_id(text) or 0)
    return device if device and device.lot_id is None else None


def _known(rows: list[Row]) -> dict[int, Device]:
    """The devices you already have, by their id."""
    ids = [row.device_id for row in rows if row.device_id is not None]
    return {device.id: device for device in get_db().scalars(select(Device).where(Device.id.in_(ids)))}


def _what_changed(rows: list[Row]) -> dict[str, str]:
    """Why a lot without mistakes could not be saved."""
    gone = "This device is in another lot now, or was deleted. Take it out."
    errors = {
        f"row_model-{place}": gone
        for place, row in enumerate(rows)
        if row.device_id is not None and not _single_device(str(row.device_id))
    }
    deleted = "This form was already saved, and its lot was deleted since. Save again to add it once more."
    return errors or {"devices": deleted}
