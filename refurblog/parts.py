"""The shopping list and the stock, and the pages to add, order, change and delete a part."""

from collections.abc import Callable

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for
from sqlalchemy import select

from refurblog.database import get_db, home_currency
from refurblog.device_store import PartDoesNotFit, every_part, today
from refurblog.device_text import month_text, part_name, site_name
from refurblog.models import HEALTHS, NOT_IN_YET, PART_KINDS, PART_STATES, Device, Part
from refurblog.money import money_text
from refurblog.once import form_key, new_key
from refurblog.part_form import WHERE, can_have_price, new_part, part_fields, read_lost, read_order, read_part
from refurblog.part_store import (
    PartChanged,
    add_part,
    cancel_order,
    change_part,
    delete_part,
    order_part,
    part_arrived,
    part_state,
)
from refurblog.sums import part_list, part_values, stock_of, without_part

parts = Blueprint("parts", __name__, url_prefix="/parts")

# The biggest id SQLite knows. A longer one is simply an unknown address.
PART = "/<int(max=9223372036854775807):part_id>"


def init_parts(app: Flask) -> None:
    """Give the app the pages of its parts, and the lists and texts they show."""
    app.register_blueprint(parts)
    app.add_template_filter(part_name)
    app.add_template_filter(part_state)
    app.add_template_filter(site_name)
    app.jinja_env.globals.update(
        HEALTHS=HEALTHS, NOT_IN_YET=NOT_IN_YET, PART_KINDS=PART_KINDS, PART_STATES=PART_STATES, WHERE=WHERE
    )


@parts.get("")
def show_all():
    """What is to order for all devices, what is on its way, and what is in stock."""
    everything, home = every_part(get_db()), home_currency()
    return render_template(
        "parts.html",
        currency=home,
        to_order=part_list(everything, ("to_order",), home),
        coming=part_list(everything, ("ordered", "arrived"), home),
        stock=part_list(everything, ("in_stock",), home),
        # One read for all names, and not one for every part.
        devices={device.id: device for device in get_db().scalars(select(Device))} if everything else {},
    )


@parts.route("/add", methods=["GET", "POST"])
def add():
    """Add a part. The address can say for which device and what kind."""
    if request.method != "POST":
        asked = request.args.get("device", ""), request.args.get("kind", "battery")
        return _form_page(None, new_part(home_currency(), *asked), {})
    values, errors = read_part(request.form, home_currency())
    if not errors:
        try:
            part_id = add_part(get_db(), values, form_key())
        except PartDoesNotFit:
            part_id = None
        if part_id is not None:
            return _next_page(part_id, values["state"])
        errors = {"device": _why_not(values["device_id"])}
    return _form_page(None, _typed(), errors), 422


@parts.get(PART)
def show(part_id: int):
    """Everything about one part, with the buttons for its next step."""
    return _part_page(_part_or_404(part_id))


@parts.route(PART + "/edit", methods=["GET", "POST"])
def edit(part_id: int):
    """Change what a part is and what was paid for it, but not where it is."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        return _form_page(part, part_fields(part, home_currency()), {})
    values, errors = read_part(request.form, home_currency(), part)
    if not errors and _done(change_part, part_id, values):
        return _show(part_id)
    return _not_saved(_form_page, part_id, errors)


@parts.route(PART + "/order", methods=["GET", "POST"])
def order(part_id: int):
    """Ask what was paid, because the planned price is only a guess. From then on it counts."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        if part.state != "to_order":
            return _show(part_id)
        return _order_page(part, part_fields(part, home_currency()), {})
    price, errors = read_order(request.form, home_currency())
    if not errors and _done(order_part, part_id, price, today()):
        return _next_page(part_id, "ordered")
    return _not_saved(_order_page, part_id, errors)


@parts.post(PART + "/arrived")
def arrived(part_id: int):
    """The button of an ordered part, in the list and on its page."""
    if _done(part_arrived, part_id, today()):
        return _next_page(part_id, "arrived")
    return _part_page(_part_or_404(part_id), changed=True), 409


@parts.route(PART + "/cancel", methods=["GET", "POST"])
def cancel(part_id: int):
    """An order that was cancelled or refunded, or that never came. Ask what did not come back."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        return _show(part_id) if part.state not in ("ordered", "arrived") else _cancel_page(part, {"lost": ""}, {})
    lost, errors = read_lost(request.form, part)
    if not errors and _done(cancel_order, part_id, lost, today()):
        return _next_page(part_id, "thrown_away" if lost else "to_order")
    return _not_saved(_cancel_page, part_id, errors)


@parts.route(PART + "/delete", methods=["GET", "POST"])
def delete(part_id: int):
    """Ask first and say which costs change, then delete the part for good."""
    if request.method != "POST":
        return _delete_page(_part_or_404(part_id))
    try:
        # After a double tap the part is already gone, which is what was asked for.
        delete_part(get_db(), part_id, request.form.get("seen", ""))
    except PartChanged:
        # The page then says what changes now, to decide again.
        return _delete_page(_part_or_404(part_id), changed=True), 409
    return redirect(url_for("parts.show_all"))


@parts.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form.

    An identical part can be added next, and the others do not bring back old values.
    """
    if request.endpoint in ("parts.add", "parts.edit", "parts.order", "parts.cancel"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _part_or_404(part_id: int) -> Part:
    return get_db().get(Part, part_id) or abort(404)


def _show(part_id: int) -> Response:
    return redirect(url_for("parts.show", part_id=part_id))


def _next_page(part_id: int, state: str) -> Response:
    """The list, because the next step is there too. A part that is not in it shows its own page."""
    return _show(part_id) if state in ("installed", "thrown_away") else redirect(url_for("parts.show_all"))


def _done(change: Callable[..., bool], part_id: int, *values) -> bool:
    """Save this change. False if the part is gone, or not what the page showed any more."""
    try:
        return change(get_db(), part_id, *values, request.form.get("seen", ""))
    except (PartChanged, PartDoesNotFit):
        return False


def _not_saved(page: Callable[..., str], part_id: int, errors: dict) -> tuple[str, int]:
    """The form again. If the part was changed since it was opened, that matters more than any mistake."""
    part = _part_or_404(part_id)
    if errors and request.form.get("seen") == part_state(part):
        return page(part, _typed(), errors), 422
    return page(part, _typed(), {}, changed=True), 409


def _why_not(device_id: int) -> str:
    """Why this device cannot get the new part. The page did not offer it, or it was changed since."""
    device = get_db().get(Device, device_id)
    if device is None:
        return "This device was deleted. Pick another one."
    if device.sold_on is not None:
        return "It is sold. Undo its sale first."
    return "It is in For parts. Only a part that was inside fits."


def _what_changes(part: Part, home: str) -> list[str]:
    """What else changes without this part, such as "Dell then costs 15 EUR less, and Old Acer 15 EUR more."."""
    changes = without_part(part, home)
    costs = [("Your stock", -cents) for _, cents in stock_of([part], home) if cents]
    costs += [(device.name, cents) for device, cents in changes if device.sold_on is None]
    texts = [
        f"{name}{'' if place else ' then costs'} {money_text(abs(cents), home)} {'more' if cents > 0 else 'less'}"
        for place, (name, cents) in enumerate(costs)
    ]
    sentences = [f"{', and '.join(filter(None, [', '.join(texts[:-1]), texts[-1]]))}."] if texts else []
    # An old profit never changes without a word.
    sentences += [
        f"The profit of {device.name} in {month_text(device.sold_on)} then gets "
        f"{money_text(abs(cents), home)} {'lower' if cents > 0 else 'higher'}."
        for device, cents in changes
        if device.sold_on is not None
    ]
    lost = _loss(part, home)
    if lost:
        sentences.append(f"Its loss of {money_text(lost, home)} leaves {month_text(part.state_on)}.")
    return sentences


def _loss(part: Part, home: str) -> int:
    """What is lost with a part that was thrown away, if no device keeps its cost."""
    return part_values(part, home)[-1] if part.state == "thrown_away" and part.device_id is None else 0


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in (*new_part(home_currency()), "lost")}


def _seen(part: Part) -> str:
    """The part when this page was opened, to notice changes in another tab."""
    return request.form.get("seen", "") if request.method == "POST" else part_state(part)


def _part_page(part: Part, changed: bool = False) -> str:
    home = home_currency()
    return render_template(
        "part.html",
        part=part,
        home=home,
        values=part_values(part, home),
        loss=_loss(part, home),
        seen=part_state(part),
        changed=changed,
    )


def _form_page(part: Part | None, typed: dict, errors: dict, changed: bool = False) -> str:
    if part is None:
        # The hidden value is new every time, also after a mistake, because nothing was saved yet.
        return render_template("part_form.html", typed=typed, errors=errors, once=new_key(), devices=_devices())
    return render_template(
        "part_form.html",
        part=part,
        has_price=can_have_price(part),
        # What was paid counts in the first device it was for.
        payer=part.moves[0].device if part.moves else part.device,
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _devices() -> dict[str, str]:
    """The devices a new part can be in or meant for, newest first. Two can have the same name."""
    unsold = select(Device).where(Device.sold_on.is_(None)).order_by(Device.id.desc())
    return {
        str(device.id): f"{device.name} ({device.number})" if device.number else device.name
        for device in get_db().scalars(unsold)
    }


def _order_page(part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    return render_template(
        "part_order.html", part=part, seen=_seen(part), changed=changed, typed=typed, errors=errors
    )


def _delete_page(part: Part, changed: bool = False) -> str:
    return render_template(
        "part_delete.html", part=part, changes=_what_changes(part, home_currency()), changed=changed
    )


def _cancel_page(part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    if changed or part.state not in ("ordered", "arrived"):
        return _part_page(part, changed=True)  # There is no such order any more to ask about.
    home = home_currency()
    return render_template(
        "part_cancel.html",
        part=part,
        home=home,
        paid=part_values(part, home)[0],
        month=today(),
        seen=_seen(part),
        typed=typed,
        errors=errors,
    )
