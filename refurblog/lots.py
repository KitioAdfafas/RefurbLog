"""The pages to add, show, change and delete a lot, and the rate field that the page of a device uses too."""

from dataclasses import replace

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for
from markupsafe import Markup
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload, selectinload

from refurblog.database import get_db, home_currency
from refurblog.device_store import SaleDoesNotFit
from refurblog.lot_form import (
    FILL_IN,
    MODES,
    MOST_ROWS,
    TOO_MANY,
    Row,
    change_rows,
    lot_fields,
    new_lot,
    preview,
    read_id,
    read_lot,
    read_rows,
    read_was_in,
    row_for,
    rows_of,
    still_sold,
    unfinished,
)
from refurblog.lot_store import LotChanged, add_lot, change_lot, delete_lot, lot_state
from refurblog.models import CURRENCIES, Device, Lot, Part, PartMove
from refurblog.money import money_text, rate_pair, rate_text
from refurblog.once import form_key, new_key
from refurblog.rates import last_rate
from refurblog.sums import device_sums, lot_sums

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
    )


@lots.route("/add", methods=["GET", "POST"])
def add():
    """Add a lot with its devices, then show it."""
    if request.method != "POST":
        return _form_page(None, new_lot(home_currency()), [Row(), Row()], {}, new_key())
    return _use_form(None)


@lots.get(LOT)
def show(lot_id: int):
    """A lot with all its devices, and how much of its money is back."""
    # A few reads for all devices together. A part can also have been in devices outside this lot.
    moves = selectinload(Part.moves).joinedload(PartMove.device)
    lot = _lot_or_404(lot_id, selectinload(Lot.devices).options(
        selectinload(Device.costs),
        selectinload(Device.parts).options(moves),
        selectinload(Device.taken_out).joinedload(PartMove.part).options(joinedload(Part.device), moves),
    ))
    home = home_currency()
    return render_template("lot.html", lot=lot, sums=lot_sums(lot, home), devices=device_sums(lot.devices, home))


@lots.route(LOT + "/edit", methods=["GET", "POST"])
def edit(lot_id: int):
    """Change a lot, and which devices are in it."""
    lot = _lot_or_404(lot_id)
    if request.method != "POST":
        return _form_page(lot, lot_fields(lot), rows_of(lot), {}, new_key())
    return _use_form(lot)


@lots.route(LOT + "/delete", methods=["GET", "POST"])
def delete(lot_id: int):
    """Ask first, then delete the lot. Its devices stay."""
    if request.method != "POST":
        return render_template("lot_delete.html", lot=_lot_or_404(lot_id))
    # After a double tap the lot is already gone, which is what was asked for.
    delete_lot(get_db(), lot_id)
    return redirect(url_for("pages.home"))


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
    """The Back button then opens a fresh form.

    An identical lot can be added next, and Edit does not bring back old values.
    """
    if request.endpoint in ("lots.add", "lots.edit"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _lot_or_404(lot_id: int, *options) -> Lot:
    return get_db().get(Lot, lot_id, options=options) or abort(404)


def _use_form(lot: Lot | None):
    """What a button of the form does, for a new lot or a saved one. Only the Save button saves."""
    rows = read_rows(request.form)
    do = request.form.get("do", "")
    picked = _free_device(request.form.get("bring", ""), lot)
    if do == "row" and (place := unfinished(rows)) is not None:
        once = request.form.get("once") or new_key()
        return _form_page(lot, _typed(), rows, {f"row_model-{place}": FILL_IN}, once, focus=place)
    if do != "save":
        if lot and (sold := _sold_row(lot, rows, do)):
            return _form_page(lot, _typed(), rows, sold, request.form.get("once") or new_key())
        changed = change_rows(rows, do, picked and row_for(picked))
        full = do in ("row", "bring") and len(rows) >= MOST_ROWS and changed == rows
        errors = {"devices": TOO_MANY} if full else {}
        # Nothing was saved or refused, so this is still the same form.
        once = request.form.get("once") or new_key()
        return _form_page(lot, _typed(), changed, errors, once, focus=len(changed) - 1 if do == "row" else None)
    values, devices, errors = read_lot(request.form, home_currency(), _known(rows))
    rows, errors = _with_sold(lot, rows, errors)
    if picked and picked.id not in [row.device_id for row in rows]:
        errors["bring"] = "Press Put in to add this device, or choose Pick one."
    if errors:
        return _form_page(lot, _typed(), rows, errors, new_key()), 422
    status, got_on = values.pop("status"), values.pop("got_on")
    try:
        if lot is None:
            lot_id = add_lot(get_db(), values, devices, status, got_on, form_key())
        else:
            lot_id = lot.id
            seen = request.form.get("seen", "")
            if not change_lot(get_db(), lot_id, values, devices, seen, status, got_on, form_key()):
                abort(404)
    except LotChanged:
        return _form_page(lot, _typed(), rows, _what_changed(rows, lot), new_key()), 409
    except SaleDoesNotFit:
        # A device was sold in this very moment, so now there is a message.
        _, _, errors = read_lot(request.form, home_currency(), _known(rows))
        return _form_page(lot, _typed(), *_with_sold(lot, rows, errors), new_key()), 422
    return redirect(url_for("lots.show", lot_id=lot_id))


def _sold_row(lot: Lot, rows: list[Row], do: str) -> dict[str, str]:
    """A message if this button would take a sold device out of its lot."""
    left = change_rows(rows, do, None)
    sold = {device.id: still_sold(device) for device in lot.devices if device.sold_on}
    return {
        f"row_model-{place}": sold[row.device_id]
        for place, row in enumerate(rows)
        if row.device_id in sold and row not in left
    }


def _with_sold(lot: Lot | None, rows: list[Row], errors: dict) -> tuple[list[Row], dict]:
    """Put back the sold devices that were taken out before their sale, each with a message."""
    # If the lot is not the one that the page showed, saving says so.
    if lot is None or request.form.get("seen") != lot_state(lot):
        return rows, errors
    listed = [row.device_id for row in rows]
    sold = [device for device in lot.devices if device.sold_on and device.id not in listed]
    if not sold:
        return rows, errors
    # Without these devices, the messages about the whole list are wrong.
    errors = {name: text for name, text in errors.items() if name not in ("devices", "shares")}
    errors |= {f"row_model-{place}": still_sold(device) for place, device in enumerate(sold, len(rows))}
    # With an empty share it could end up with nothing, if the others use up the total.
    back = [replace(row_for(device), share=money_text(device.price_cents)) for device in sold]
    return [*rows, *back], errors


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again."""
    return {name: request.form.get(name, "") for name in new_lot(home_currency())}


def _form_page(
    lot: Lot | None, typed: dict, rows: list[Row], errors: dict, once: str, focus: int | None = None
) -> str:
    """The page to add a lot, or to edit this one."""
    listed = {row.device_id for row in rows if row.device_id is not None}
    was_in = read_was_in(request.form) if request.method == "POST" else listed
    # What was just taken out can be put in again.
    free = Device.lot_id.is_(None)
    if lot:
        free = or_(free, and_(Device.lot_id == lot.id, Device.id.in_(was_in)))
    not_listed = select(Device).where(free, Device.id.not_in(listed)).order_by(Device.id.desc())
    offered = get_db().scalars(not_listed).all()
    return render_template(
        "lot_form.html",
        lot=lot,
        typed=typed,
        rows=rows,
        errors=errors,
        once=once,
        focus=focus,
        address=url_for("lots.edit", lot_id=lot.id) if lot else url_for("lots.add"),
        picked=request.form.get("bring", ""),
        was_in=sorted(was_in),
        seen=request.form.get("seen", "") if request.method == "POST" else lot and lot_state(lot),
        taken=[device for device in offered if device.lot_id is not None],
        free_devices=offered,
        split=preview(typed, rows),
    )


def _free_device(text: str, lot: Lot | None) -> Device | None:
    """The device that was picked to go into this lot, if it is in no other lot."""
    device = get_db().get(Device, read_id(text) or 0)
    return device if device and device.lot_id in (None, lot and lot.id) else None


def _known(rows: list[Row]) -> dict[int, Device]:
    """The devices you already have, by their id."""
    ids = [row.device_id for row in rows if row.device_id is not None]
    return {device.id: device for device in get_db().scalars(select(Device).where(Device.id.in_(ids)))}


def _what_changed(rows: list[Row], lot: Lot | None) -> dict[str, str]:
    """Why a lot without mistakes could not be saved."""
    was_in = read_was_in(request.form)
    gone = "This device is in another lot now, or was deleted. Take it out."
    errors = {
        f"row_model-{place}": gone
        for place, row in enumerate(rows)
        if row.device_id not in {None, *was_in} and not _free_device(str(row.device_id), lot)
    }
    if errors:
        return errors
    if lot:
        changed = Markup('This lot was changed in the meantime. <a href="{}">Open it again.</a>')
        return {"devices": changed.format(url_for("lots.edit", lot_id=lot.id))}
    return {"devices": "This form was already saved, and its lot was deleted since. Save again to add it once more."}
