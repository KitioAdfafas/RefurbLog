"""The pages to sell a device, to undo that, and to note what you expect to sell it for."""

from collections.abc import Mapping
from datetime import date

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for

from refurblog.database import get_db, home_currency
from refurblog.device_store import SaleDoesNotFit, today
from refurblog.device_text import both_text, month_text
from refurblog.models import CURRENCIES, EXPECTED_COLUMNS, PICK_STATUSES, Device
from refurblog.money import gain_text, money_text, rate_text
from refurblog.sale_store import SaleChanged, sale_state, sell_device, set_expected, undo_sale
from refurblog.sums import device_sums, is_unsold
from refurblog.typed import NO_AMOUNT, Typed

# The biggest id SQLite knows. A longer one is simply an unknown address.
sales = Blueprint("sales", __name__, url_prefix="/devices/<int(max=9223372036854775807):device_id>")


def init_sales(app: Flask) -> None:
    """Give the app the pages of its sales, and what the other pages need to show them."""
    app.register_blueprint(sales)
    app.add_template_filter(both_text)
    app.add_template_filter(gain_text)
    app.add_template_filter(month_text)
    app.jinja_env.globals.update(is_unsold=is_unsold)


@sales.route("/sale", methods=["GET", "POST"])
def sell(device_id: int):
    """Sell a device, or change its sale. Without a number or a price, the page says what is missing."""
    device = _device_or_404(device_id)
    if request.method != "POST":
        return _sale_page(device, _sale_fields(device), {})
    if not _can_be_sold(device):
        return _sale_page(device, {}, {}), 422
    values, errors = _read_sale(request.form, home_currency(), device.got_on)
    if errors:
        return _sale_page(device, _typed("sold_on"), errors), 422
    try:
        return _show(device_id, sell_device(get_db(), device_id, values, request.form.get("seen", "")))
    except SaleChanged:
        return _sale_page(_device_or_404(device_id), _typed("sold_on"), {}, changed=True), 409
    except SaleDoesNotFit:
        # The device was changed in this very moment, so now the page can say why.
        device = _device_or_404(device_id)
        errors = _read_sale(request.form, home_currency(), device.got_on)[1] if _can_be_sold(device) else {}
        return _sale_page(device, _typed("sold_on"), errors), 422


@sales.route("/sale/undo", methods=["GET", "POST"])
def undo(device_id: int):
    """Ask first, then take the sale back. The buyer probably had a reason, so it starts at Testing.

    One from the For parts pile goes back there, so that page asks for no status.
    """
    device = _device_or_404(device_id)
    if device.sold_on is None:
        return _show(device_id)  # After a double tap this is already done.
    if request.method != "POST":
        return _undo_page(device, "testing", {})
    typed = Typed(request.form)
    in_pile = device.status == "for_parts"
    status = device.status if in_pile else typed.pick("status", PICK_STATUSES, "Pick a status.")
    if typed.errors:
        return _undo_page(device, "testing", typed.errors), 422
    try:
        return _show(device_id, undo_sale(get_db(), device_id, status, request.form.get("seen", "")))
    except SaleChanged:
        # The page then shows the sale as it is now, to decide again.
        return _undo_page(_device_or_404(device_id), status, {}, changed=True), 409


@sales.route("/expected", methods=["GET", "POST"])
def expected(device_id: int):
    """Note the price you expect, or remove it by emptying the field."""
    device = _device_or_404(device_id)
    if request.method != "POST":
        cents, currency, rate = (getattr(device, name) for name in EXPECTED_COLUMNS)
        return _expected_page(device, _price_fields(cents, currency, rate), {})
    values, errors = _read_expected(request.form, home_currency())
    if errors:
        return _expected_page(device, _typed(), errors), 422
    return _show(device_id, set_expected(get_db(), device_id, values))


@sales.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form, and does not bring back old values."""
    if request.endpoint in ("sales.sell", "sales.expected"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _device_or_404(device_id: int) -> Device:
    return get_db().get(Device, device_id) or abort(404)


def _can_be_sold(device: Device) -> bool:
    return device.number is not None and device.price_cents is not None


def _show(device_id: int, found: bool = True) -> Response:
    """The page of the device, unless it was deleted in the meantime."""
    if not found:
        abort(404)
    return redirect(url_for("devices.show", device_id=device_id))


def _price_fields(cents: int | None, currency: str | None, rate: int | None) -> dict[str, str]:
    """What the fields of an amount start with. Without one they are empty."""
    return {
        "price": "" if cents is None else money_text(cents),
        "currency": currency or home_currency(),
        "rate": rate_text(rate) if rate else "",
        "rate_for": currency or "",
    }


def _sale_fields(device: Device) -> dict[str, str]:
    fields = _price_fields(device.sold_cents, device.sold_currency, device.sold_rate)
    return fields | {"sold_on": (device.sold_on or today()).isoformat()}


def _typed(*more: str) -> dict[str, str]:
    """What was typed in each field, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in ("price", "currency", "rate", "rate_for", *more)}


def _read_sale(form: Mapping[str, str], home: str, got_on: date) -> tuple[dict, dict]:
    """The sale, and a message for every field with a mistake. With messages, nothing may be saved."""
    typed = Typed(form)
    currency = typed.pick("currency", CURRENCIES, "Pick a currency.")
    values = {
        "sold_cents": typed.money("price"),
        "sold_currency": currency,
        "sold_rate": typed.rate("rate", currency, home),
        "sold_on": typed.day("sold_on", "Type the date you sold it."),
    }
    if values["sold_cents"] is None:
        typed.errors.setdefault("price", NO_AMOUNT)
    if values["sold_on"] and values["sold_on"] < got_on:
        typed.errors.setdefault("sold_on", "This is before the date you got it.")
    return values, typed.errors


def _read_expected(form: Mapping[str, str], home: str) -> tuple[dict, dict]:
    """The same for the expected price, which may be empty."""
    typed = Typed(form)
    if not typed.text("price"):
        return dict.fromkeys(EXPECTED_COLUMNS), {}
    currency = typed.pick("currency", CURRENCIES, "Pick a currency.")
    values = {
        "expected_cents": typed.money("price"),
        "expected_currency": currency,
        "expected_rate": typed.rate("rate", currency, home),
    }
    return values, typed.errors


def _sale_page(device: Device, typed: dict, errors: dict, changed: bool = False) -> str:
    return render_template(
        "sale_form.html",
        device=device,
        can_be_sold=_can_be_sold(device),
        sums=device_sums([device], home_currency())[device.id],
        # The sale when this page was opened, to notice changes in another tab.
        seen=request.form.get("seen", "") if request.method == "POST" else sale_state(device),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _undo_page(device: Device, status: str, errors: dict, changed: bool = False) -> str:
    return render_template(
        "sale_undo.html",
        device=device,
        sums=device_sums([device], home_currency())[device.id],
        seen=sale_state(device),
        changed=changed,
        typed={"status": status},
        errors=errors,
    )


def _expected_page(device: Device, typed: dict, errors: dict) -> str:
    return render_template("expected_form.html", device=device, typed=typed, errors=errors)
