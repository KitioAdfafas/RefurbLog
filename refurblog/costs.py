"""The pages to add, change and delete a cost of a device or a lot."""

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, url_for

from refurblog.cost_form import cost_fields, new_cost, read_cost
from refurblog.cost_store import add_cost, change_cost, delete_cost
from refurblog.database import get_db, home_currency
from refurblog.device_text import cost_text, device_name
from refurblog.models import COST_KINDS, Cost, Device, Lot
from refurblog.money import signed_text
from refurblog.once import form_key, new_key

costs = Blueprint("costs", __name__)

# The biggest id SQLite knows. A longer one is simply an unknown address.
ID = "int(max=9223372036854775807)"
COST = f"/costs/<{ID}:cost_id>"


def init_costs(app: Flask) -> None:
    """Give the app the pages of its costs, and what the pages of devices and lots need to show them."""
    app.register_blueprint(costs)
    app.add_template_filter(cost_text)
    app.add_template_filter(signed_text)
    app.jinja_env.globals.update(COST_KINDS=COST_KINDS)


@costs.route(f"/devices/<{ID}:device_id>/costs/add", methods=["GET", "POST"])
@costs.route(f"/lots/<{ID}:lot_id>/costs/add", methods=["GET", "POST"])
def add(device_id: int | None = None, lot_id: int | None = None):
    """Add a cost to a device or a lot, then show that."""
    owner = _owner(device_id, lot_id) or abort(404)
    if request.method != "POST":
        return _form_page(owner, None, new_cost(home_currency()), {})
    values, errors = read_cost(request.form, home_currency())
    if errors:
        return _form_page(owner, None, _typed(), errors), 422
    if add_cost(get_db(), values, form_key(), device_id=device_id, lot_id=lot_id) is None:
        abort(404)
    return redirect(_address(device_id, lot_id))


@costs.route(f"{COST}/edit", methods=["GET", "POST"])
def edit(cost_id: int):
    """Change a cost. It stays with its device or lot."""
    cost = _cost_or_404(cost_id)
    device_id, lot_id = cost.device_id, cost.lot_id
    owner = _owner(device_id, lot_id)
    if request.method != "POST":
        return _form_page(owner, cost, cost_fields(cost), {})
    values, errors = read_cost(request.form, home_currency())
    if errors:
        return _form_page(owner, cost, _typed(), errors), 422
    if not change_cost(get_db(), cost_id, values):
        abort(404)
    return redirect(_address(device_id, lot_id))


@costs.route(f"{COST}/delete", methods=["GET", "POST"])
def delete(cost_id: int):
    """Ask first, then delete the cost for good."""
    if request.method != "POST":
        cost = _cost_or_404(cost_id)
        return render_template(
            "cost_delete.html",
            cost=cost,
            name=_name(_owner(cost.device_id, cost.lot_id)),
            back=_address(cost.device_id, cost.lot_id),
        )
    # After a double tap the cost is already gone, which is what was asked for. The address still knows its owner.
    delete_cost(get_db(), cost_id)
    return redirect(_address(request.args.get("device", type=int), request.args.get("lot", type=int)))


@costs.after_request
def forget_forms(response: Response) -> Response:
    """The Back button then opens a fresh form.

    An identical cost can be added next, and Edit does not bring back old values.
    """
    if request.endpoint in ("costs.add", "costs.edit"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _cost_or_404(cost_id: int) -> Cost:
    return get_db().get(Cost, cost_id) or abort(404)


def _owner(device_id: int | None, lot_id: int | None) -> Device | Lot | None:
    """What the cost belongs to. None for a general cost, or if it is gone."""
    if device_id is not None:
        return get_db().get(Device, device_id)
    return None if lot_id is None else get_db().get(Lot, lot_id)


def _name(owner: Device | Lot | None) -> str:
    return owner.name if isinstance(owner, Lot) else device_name(owner) if owner else ""


def _address(device_id: int | None, lot_id: int | None) -> str:
    """The page that shows the cost."""
    if device_id is not None:
        return url_for("devices.show", device_id=device_id)
    return url_for("pages.home") if lot_id is None else url_for("lots.show", lot_id=lot_id)


def _typed() -> dict[str, str]:
    """What was typed in each field, to show it again after a mistake."""
    return {name: request.form.get(name, "") for name in new_cost(home_currency())}


def _form_page(owner: Device | Lot | None, cost: Cost | None, typed: dict, errors: dict) -> str:
    # The hidden value is new every time, also after a mistake, because nothing was saved yet.
    return render_template(
        "cost_form.html",
        name=_name(owner),
        shared_by=len(owner.devices) if isinstance(owner, Lot) else 1,
        cost=cost,
        typed=typed,
        errors=errors,
        once=new_key(),
    )
