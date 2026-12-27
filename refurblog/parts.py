"""The shopping list and the stock, and the pages to add, order, move, sell, throw away, change and delete a part."""

from collections.abc import Callable
from datetime import date
from functools import partial

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for
from sqlalchemy import select

from refurblog.database import get_db, home_currency
from refurblog.device_store import PartDoesNotFit, every_device, every_part, today
from refurblog.device_text import kind_text, month_text, part_name, pile_text, site_name
from refurblog.lot_form import read_id
from refurblog.models import HEALTHS, NOT_IN_YET, PART_KINDS, PART_STATES, Device, Part, PartMove
from refurblog.money import gain_text, money_text
from refurblog.once import form_key, new_key
from refurblog.part_form import (
    WHERE,
    can_have_price,
    new_part,
    part_fields,
    price_fields,
    read_lost,
    read_part,
    read_part_sale,
    read_price,
    read_take_out,
    sale_fields,
    take_out_fields,
)
from refurblog.part_store import (
    PartChanged,
    add_part,
    cancel_order,
    change_move,
    change_part,
    delete_part,
    keeps_cost,
    order_part,
    part_arrived,
    part_state,
    put_in,
    sell_part,
    take_out,
    throw_away,
    undo_part_sale,
)
from refurblog.sums import (
    below_zero,
    part_list,
    part_profit,
    part_sold_for,
    part_values,
    pile_left,
    pile_of,
    stock_of,
    without_part,
)

parts = Blueprint("parts", __name__, url_prefix="/parts")

moves = Blueprint("moves", __name__, url_prefix="/moves")

# The biggest id SQLite knows. A longer one is simply an unknown address.
PART = "/<int(max=9223372036854775807):part_id>"
MOVE = "/<int(max=9223372036854775807):move_id>"

FORMS = (
    "parts.add", "parts.edit", "parts.order", "parts.cancel", "parts.put_into", "parts.take_out_of",
    "parts.sell", "moves.change_price",
)
NO_PLACE = "It cannot go into this device now. Pick another one."


def init_parts(app: Flask) -> None:
    """Give the app the pages of its parts, and the lists and texts they show."""
    app.register_blueprint(parts)
    app.register_blueprint(moves)
    app.add_template_filter(below_zero)
    app.add_template_filter(kind_text)
    app.add_template_filter(part_name)
    app.add_template_filter(part_state)
    app.add_template_filter(pile_text)
    app.add_template_filter(site_name)
    app.jinja_env.globals.update(
        HEALTHS=HEALTHS, NOT_IN_YET=NOT_IN_YET, PART_KINDS=PART_KINDS, PART_STATES=PART_STATES, WHERE=WHERE
    )
    app.jinja_env.tests["weak"] = needs_warning


def needs_warning(part: Part) -> bool:
    """If a weak or dead part is in a device, and the buyer does not know about it."""
    return part.state == "installed" and part.health != "good" and not part.buyer_told


@parts.get("")
def show_all():
    """What is to order for all devices, what is on its way, in stock, weak or dead, and the For parts pile."""
    everything, home = every_part(get_db()), home_currency()
    devices = every_device(get_db(), everything)
    pile = sorted(pile_of(devices, home), key=lambda row: row.sold_for is not None)
    return render_template(
        "parts.html",
        currency=home,
        to_order=part_list(everything, ("to_order",), home),
        coming=part_list(everything, ("ordered", "arrived"), home),
        stock=part_list(everything, ("in_stock",), home),
        weak=[part for part in everything if needs_warning(part)],
        devices={device.id: device for device in devices},
        pile=pile,
        # Without any price, nobody knows how much is left.
        left=pile_left(pile) if any(row.left is not None and row.sold_for is None for row in pile) else None,
    )


@parts.route("/add", methods=["GET", "POST"])
def add():
    """Add a part. The address can say for which device and what kind."""
    if request.method != "POST":
        asked = request.args.get("device", ""), request.args.get("kind", "battery")
        fields = new_part(home_currency(), *asked)
        device = get_db().get(Device, read_id(asked[0]) or 0)
        if device and device.status == "for_parts":
            fields["where"] = "installed"  # Nothing else fits there.
        return _form_page(None, fields, {})
    values, errors = read_part(request.form, home_currency())
    if not errors:
        try:
            part_id = add_part(get_db(), values, form_key())
        except PartDoesNotFit:
            part_id = None
        if part_id is not None:
            if request.form.get("from_device") and values["device_id"] is not None:
                return redirect(url_for("devices.show", device_id=values["device_id"]))
            return _next_page(part_id, values["state"])
        errors = {"device": _why_not(values["device_id"])}
    return _form_page(None, _typed(), errors), 422


@parts.get(PART)
def show(part_id: int):
    """Everything about one part, with the buttons for its next step. `moved` says that it just went in or out."""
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
    price, errors = read_price(request.form, home_currency())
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


@parts.route(PART + "/put-in", methods=["GET", "POST"])
def put_into(part_id: int):
    """Put a part into a device, and ask if a weak or dead one of the same kind is thrown away then."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        if part.state not in ("arrived", "in_stock"):
            return _show(part_id)
        return _put_in_page(part, {"device": request.args.get("device", str(part.device_id or ""))}, {})
    device = get_db().get(Device, read_id(request.form.get("device", "")) or 0)
    errors = {}
    if device is None:
        errors["device"] = NO_PLACE if request.form.get("device") else "Pick a device."
    elif request.form.get("asked") != str(device.id) and _old_ones(part, device):
        # Another device was picked, so the page could not ask about its old one yet.
        errors["old"] = f"{device.name} has an old {kind_text(part.kind)}. Pick if you throw it away."
    else:
        # Ticks from the question about another device say nothing about this one.
        ticked = request.form.getlist("old") if request.form.get("asked") == str(device.id) else []
        device_id, old = device.id, tuple(read_id(text) or 0 for text in ticked)
        if _done(put_in, part_id, device_id, today(), replaces=old):
            return _moved(part_id, "in")
        if str(device_id) not in _devices(here=True):
            errors["device"] = NO_PLACE
    return _not_saved(_put_in_page, part_id, errors)


@parts.route(PART + "/take-out", methods=["GET", "POST"])
def take_out_of(part_id: int):
    """Take a part out of its device and ask what it is worth. It goes to stock, or straight into another one."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        if part.state != "installed":
            return _show(part_id)
        return _take_out_page(part, take_out_fields(part, home_currency()), {})
    # After a double tap it is in another device already, and that one can have come later.
    source = part.device if _is_as_seen(part) else None
    price, day, errors = read_take_out(request.form, home_currency(), source)
    typed = request.form.get("device", "")
    to_device = read_id(typed)
    if not errors and bool(typed) == (to_device is not None):
        if _done(take_out, part_id, price, day, to_device=to_device):
            return _moved(part_id, "out")
    if typed and typed not in _devices(here=True, leave_out=_part_or_404(part_id).device_id):
        errors["device"] = NO_PLACE
    return _not_saved(_take_out_page, part_id, errors)


@parts.route(PART + "/sale", methods=["GET", "POST"])
def sell(part_id: int):
    """Sell a part from stock, or change its sale. For one with a device, the page says what comes first."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        if part.state not in ("arrived", "in_stock", "installed", "sold"):
            return _show(part_id)
        return _sale_page(part, sale_fields(part, home_currency()), {})
    price, day, errors = read_part_sale(request.form, home_currency(), part)
    if not errors and _done(sell_part, part_id, price, day):
        return _show(part_id)
    return _not_saved(_sale_page, part_id, errors)


@parts.route(PART + "/sale/undo", methods=["GET", "POST"])
def undo_sale(part_id: int):
    """Ask first, then take the sale back. The part is in stock again."""
    part = _part_or_404(part_id)
    if request.method != "POST":
        return _undo_page(part) if part.state == "sold" else _show(part_id)
    if _done(undo_part_sale, part_id, today()):
        return _show(part_id)
    # The page then shows the sale as it is now, to decide again.
    return _undo_page(_part_or_404(part_id), changed=True), 409


@parts.route(PART + "/throw-away", methods=["GET", "POST"])
def throw(part_id: int):
    """Say who has the cost then, and throw the part away after a yes."""
    part, day = _part_or_404(part_id), today()
    if request.method != "POST":
        if part.state not in ("arrived", "in_stock", "installed"):
            return _show(part_id)
        return _throw_away_page(part, day)
    # A loss counts in the month that the page named, so a page from last month asks again.
    new_month = keeps_cost(part) is None and request.form.get("month") != month_text(day)
    if not new_month and _done(throw_away, part_id, day):
        return _show(part_id)
    part = _part_or_404(part_id)
    why = "A new month has begun." if new_month and _is_as_seen(part) else "This part was changed in the meantime."
    return _throw_away_page(part, day, why), 409


@moves.route(MOVE + "/edit", methods=["GET", "POST"])
def change_price(move_id: int):
    """Change what a part was worth when it was taken out."""
    part_id = (get_db().get(PartMove, move_id) or abort(404)).part_id
    page = partial(_move_page, move_id)
    if request.method != "POST":
        part = _part_or_404(part_id)
        return page(part, price_fields(_move_of(part, move_id), home_currency()), {})
    price, errors = read_price(request.form, home_currency())
    if not errors and _done(change_move, move_id, price):
        return _show(part_id)
    return _not_saved(page, part_id, errors)


@parts.post(PART + "/told")
def told(part_id: int):
    """The button in a warning. The buyer knows that this part is weak or dead."""
    part = _part_or_404(part_id)
    device_id = part.device_id
    if part.state == "installed" and _done(change_part, part_id, {"buyer_told": True}):
        return redirect(url_for("devices.show", device_id=device_id))
    return _part_page(_part_or_404(part_id), changed=True), 409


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
@moves.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form.

    An identical part can be added next, and the others do not bring back old values.
    """
    if request.endpoint in FORMS:
        response.headers["Cache-Control"] = "no-store"
    return response


def _part_or_404(part_id: int) -> Part:
    return get_db().get(Part, part_id) or abort(404)


def _show(part_id: int) -> Response:
    return redirect(url_for("parts.show", part_id=part_id))


def _next_page(part_id: int, state: str) -> Response:
    """The list, because the next step is there too. A part that is not in it shows its own page."""
    return _show(part_id) if state in ("installed", "thrown_away") else redirect(url_for("parts.show_all"))


def _moved(part_id: int, way: str) -> Response:
    """The page of a part that just went "in" or "out", which reminds you of the specs if they changed."""
    return redirect(url_for("parts.show", part_id=part_id, moved=way))


def _other_specs(part: Part, way: str | None) -> list[Device]:
    """The devices whose specs are probably not right any more, because this part just went in or out."""
    if part.kind not in ("drive", "ram") or part.state not in ("installed", "in_stock"):
        return []
    left = [part.moves[-1].device] if way == "out" and part.moves else []
    return [device for device in (*left, part.device if left or way == "in" else None) if device]


def _is_as_seen(part: Part) -> bool:
    """If the part is still what the page showed."""
    return request.form.get("seen") == part_state(part)


def _done(change: Callable[..., bool], row_id: int, *values, **more) -> bool:
    """Save this change. False if the part is gone, or not what the page showed any more."""
    try:
        return change(get_db(), row_id, *values, request.form.get("seen", ""), **more)
    except (PartChanged, PartDoesNotFit):
        return False


def _not_saved(page: Callable[..., str], part_id: int, errors: dict) -> tuple[str, int]:
    """The form again. If the part was changed since it was opened, that matters more than any mistake."""
    part = _part_or_404(part_id)
    if errors and _is_as_seen(part):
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
    if part.state == "sold":
        gain = gain_text(part_profit(part, home), home)
        sentences.append(f"Its sale and the {gain} leave {month_text(part.state_on)}.")
    return sentences


def _who_pays(part: Part, day: date, home: str) -> list[str]:
    """Who has the cost of this part if it is thrown away on this day."""
    device, cents = keeps_cost(part), part_values(part, home)[-1]
    if device is None:
        return [f"This is a loss of {money_text(cents, home)} in {month_text(day)}." if cents
                else "It was free, so nothing is lost."]
    if not cents:
        return [f"The cost of {device.name} stays the same."]
    if part.device:
        return [f"{device.name} keeps its cost of {money_text(cents, home)}."]
    sentences = [f"Its {money_text(cents, home)} go back to {device.name}."]
    if device.sold_on is not None:
        month = month_text(device.sold_on)
        sentences.append(f"The profit of {device.name} in {month} gets {money_text(cents, home)} lower.")
    return sentences


def _loss(part: Part, home: str) -> int:
    """What is lost with a part that was thrown away, if no device keeps its cost."""
    return part_values(part, home)[-1] if part.state == "thrown_away" and part.device_id is None else 0


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in (*new_part(home_currency()), "lost", "taken_on", "sold_on")}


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
        sold_for=part_sold_for(part, home) if part.state == "sold" else None,
        profit=part_profit(part, home) if part.state == "sold" else None,
        seen=part_state(part),
        changed=changed,
        other_specs=_other_specs(part, request.args.get("moved")),
    )


def _form_page(part: Part | None, typed: dict, errors: dict, changed: bool = False) -> str:
    if part is None:
        # The hidden value is new every time, also after a mistake, because nothing was saved yet.
        return render_template(
            "part_form.html",
            typed=typed,
            errors=errors,
            once=new_key(),
            devices=_devices(),
            # Then the way leads back to the page of that device.
            from_device=request.form.get("from_device") if request.method == "POST" else request.args.get("device"),
        )
    return render_template(
        "part_form.html",
        part=part,
        has_price=can_have_price(part),
        # What was paid counts in the first device it was for.
        payer=part.moves[0].device if part.moves else part.device,
        loss=_loss(part, home_currency()),
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _devices(here: bool = False, leave_out: int | None = None) -> dict[str, str]:
    """The devices a new part can be in or meant for, newest first. Two can have the same name.

    With `here`, only the ones that a part can be put into now, and not the one to leave out.
    """
    unsold = select(Device).where(Device.sold_on.is_(None)).order_by(Device.id.desc())
    if here:
        unsold = unsold.where(Device.number.is_not(None), Device.status != "for_parts")
        unsold = unsold.where(Device.id != (leave_out or 0))
    return {
        str(device.id): f"{device.name} ({device.number})" if device.number else device.name
        for device in get_db().scalars(unsold)
    }


def _old_ones(part: Part, device: Device) -> list[Part]:
    """The weak and dead parts in this device that the new one probably replaces."""
    return [
        old for old in device.parts
        if old.state == "installed" and old.kind == part.kind and old.health != "good" and old is not part
    ]


def _put_in_page(part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    if part.state not in ("arrived", "in_stock"):
        return _part_page(part, changed=True)
    devices = _devices(here=True)
    picked = typed["device"] if typed["device"] in devices else ""
    old = _old_ones(part, get_db().get(Device, int(picked))) if picked else []
    # Without another answer, the old ones are thrown away.
    answered = request.method == "POST" and request.form.get("asked") == picked
    return render_template(
        "part_put_in.html",
        part=part,
        devices=devices,
        picked=picked,
        old=old,
        ticked=request.form.getlist("old") if answered else [str(one.id) for one in old],
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _take_out_page(part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    if part.state != "installed":
        return _part_page(part, changed=True)
    return render_template(
        "part_take_out.html",
        part=part,
        devices=_devices(here=True, leave_out=part.device_id),
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _sale_page(part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    if part.state not in ("arrived", "in_stock", "installed", "sold"):
        return _part_page(part, changed=True)
    home = home_currency()
    return render_template(
        "part_sale.html",
        part=part,
        home=home,
        worth=part_values(part, home)[-1],
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


def _undo_page(part: Part, changed: bool = False) -> str:
    if part.state != "sold":
        return _part_page(part, changed=True)
    home = home_currency()
    return render_template(
        "part_sale_undo.html",
        part=part,
        home=home,
        sold_for=part_sold_for(part, home),
        profit=part_profit(part, home),
        changed=changed,
    )


def _throw_away_page(part: Part, day: date, notice: str = "") -> str:
    """The question if this part is thrown away. `notice` says why it is asked again."""
    if part.state not in ("arrived", "in_stock", "installed"):
        return _part_page(part, changed=True)
    return render_template(
        "part_throw_away.html",
        part=part,
        who_pays=_who_pays(part, day, home_currency()),
        month=month_text(day),
        notice=notice,
    )


def _move_of(part: Part, move_id: int) -> PartMove:
    return next(move for move in part.moves if move.id == move_id)


def _move_page(move_id: int, part: Part, typed: dict, errors: dict, changed: bool = False) -> str:
    move = _move_of(part, move_id)
    stops = [*(move.device for move in part.moves), part.device]
    # It came off one device and went to the next stop, so it counts for both. Back in the same one, for neither.
    devices = [move.device, stops[part.moves.index(move) + 1]]
    if devices[0] is devices[1]:
        devices = []
    return render_template(
        "part_move.html",
        part=part,
        move=move,
        sold=[device for device in devices if device and device.sold_on],
        part_is_sold=part.state == "sold" and move is part.moves[-1],
        seen=_seen(part),
        changed=changed,
        typed=typed,
        errors=errors,
    )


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
