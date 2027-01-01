"""Saves parts, and every move of a part with its price.

As in device_store, every function ends the read that is still open and then starts with a write.
`seen` is the part_state when the page was opened. If the part or its price has changed since, PartChanged
is raised, but the same form sent twice does it once. PartDoesNotFit means that it is not possible from there.
"""

from collections.abc import Container, Iterator
from contextlib import contextmanager
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from refurblog.device_store import PartDoesNotFit, set_values, start_change
from refurblog.models import NOT_IN_YET, PART_STATES, PRICE, Device, Part, PartMove
from refurblog.rates import remember_rate

SOLD = ("sold_cents", "sold_currency", "sold_rate")


class PartChanged(Exception):
    """The part or its price is not what the page showed any more."""


def part_state(part: Part) -> str:
    """The same as long as the part has not moved, and neither its health nor any of its amounts has changed.

    The sales of the devices it was in count too, because its amounts are then in the profit of a month.
    """
    rest = [part.state_on, part.health, *(getattr(part, name) for name in PRICE + SOLD)]
    rest += [getattr(move, name) for move in part.moves for name in PRICE]
    rest += [device and device.sold_on for device in (*(move.device for move in part.moves), part.device)]
    return " ".join(map(str, (_place(part.state, part.device_id, part.moves), *rest)))


def add_part(db: Session, values: dict, form_key: str) -> int | None:
    """Save a new part and return its id, or None if its device is gone.

    An installed one was already inside, so it has no price. The same form sent twice adds one part.
    """
    db.rollback()
    device_id = values.get("device_id")
    if device_id is not None and not start_change(db, Device, device_id):
        return None
    try:
        part = new_part(db, values, form_key)
        part_id = part.id  # After the commit this would be one more read, which could fail.
        if part.price_cents is not None:
            remember_rate(db, part.currency, part.rate)
        db.commit()
    except IntegrityError:
        db.rollback()
        first = db.scalar(select(Part.id).where(Part.form_key == form_key))
        if first is None:
            raise
        return first
    except PartDoesNotFit:
        db.rollback()
        raise
    return part_id


def new_part(db: Session, values: dict, form_key: str) -> Part:
    """Add a part. Raises PartDoesNotFit if it cannot start like this."""
    part = Part(**values, form_key=form_key)
    _check_new(part, db.get(Device, part.device_id) if part.device_id is not None else None)
    db.add(part)
    db.flush()
    return part


def put_history(db: Session, part: Part, moves: list[dict], now: dict) -> None:
    """Give a new part every move it made, and the place where it is now.

    Each move has a device_id, taken_on and PRICE, the oldest first. `now` has state, state_on, device_id,
    buyer_told and SOLD. Raises PartDoesNotFit if the other functions here could never lead to this.
    """
    _check_history(db, part, moves, now)
    for move in moves:
        part.moves.append(PartMove(device_id=move["device_id"], taken_on=move["taken_on"], **_only_price(move)))
    set_values(part, {name: now[name] for name in ("state", "state_on", "device_id", "buyer_told", *SOLD)})
    db.flush()


def change_part(db: Session, part_id: int, values: dict, seen: str) -> bool:
    """Change what a part is and what was paid for it, but not where it is. Returns False if it is gone.

    An old page would bring back a price from before it was ordered, so `seen` matters here too. Only a
    part to order can get its price later or lose it. For any other one, money would come from nowhere or
    disappear. With another health, the buyer does not know yet.
    """
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    with _all_or_nothing(db):
        if _still_to_do(part, seen, PART_STATES, values):
            if values.get("health", part.health) != part.health:
                values = {"buyer_told": False} | values
            had_price, old_rate = part.price_cents is not None, (part.currency, part.rate)
            set_values(part, values)
            if part.state != "to_order" and (part.price_cents is not None) != had_price:
                raise PartDoesNotFit
            _remember_new_rate(db, (part.currency, part.rate), old_rate)
    return True


def order_part(db: Session, part_id: int, price: dict, day: date, seen: str) -> bool:
    """Order a part. From now on its price counts. Returns False if it is gone."""
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    values = {"state": "ordered", "state_on": day, **_only_price(price)}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("to_order",), values):
            if price["price_cents"] is None:
                raise PartDoesNotFit
            _remember_new_rate(db, (price["currency"], price["rate"]), (part.currency, part.rate))
            set_values(part, values)
    return True


def part_arrived(db: Session, part_id: int, day: date, seen: str) -> bool:
    """An ordered part is here. Without a device it is in stock. Returns False if it is gone."""
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    values = {"state": "in_stock" if part.device_id is None else "arrived", "state_on": day}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("ordered",), values):
            set_values(part, values)
    return True


def cancel_order(db: Session, part_id: int, lost: dict | None, day: date, seen: str) -> bool:
    """An order was cancelled or refunded, or it never came. Returns False if the part is gone.

    Without a loss it is to order again. Otherwise it costs what was lost, for its device if it has one.
    """
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    values = {"state": "to_order", "state_on": day}
    if lost is not None:
        values = {"state": "thrown_away", "state_on": day, **_only_price(lost)}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("ordered", "arrived"), values):
            if lost is not None and not _is_part_of_price(lost, part):
                raise PartDoesNotFit
            set_values(part, values)
    return True


def put_in(
    db: Session, part_id: int, device_id: int, day: date, seen: str, replaces: tuple[int, ...] = ()
) -> bool:
    """Put a part into a device, for the price it has. Returns False if the part is gone.

    `replaces` are the ids of parts inside that device, which are thrown away in the same go.
    """
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    values = {"state": "installed", "state_on": day, "device_id": device_id, "buyer_told": False}
    replaced = [db.get(Part, old_id) for old_id in replaces]
    with _all_or_nothing(db):
        to_do = _still_to_do(part, seen, ("arrived", "in_stock"), values)
        if to_do:
            _check_can_take_parts(db.get(Device, device_id))
        # If the same form already put it in, it threw the old ones away too.
        expected = "installed" if to_do else "thrown_away"
        if any(old is None or (old.state, old.device_id) != (expected, device_id) for old in replaced):
            raise PartChanged
        if to_do:
            for old in replaced:
                set_values(old, {"state": "thrown_away", "state_on": day})
            set_values(part, values)
    return True


def take_out(
    db: Session, part_id: int, price: dict, day: date, seen: str, to_device: int | None = None
) -> bool:
    """Take a part out of its device, into stock or straight into another one. Returns False if it is gone.

    The price comes off the device and moves with the part.
    """
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    if part_state(part) != seen and _was_taken_out(part, price, day, seen, to_device):
        db.rollback()  # The same form was sent twice.
        return True
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("installed",)):
            _check_not_sold(part.device)
            if to_device is not None:
                if to_device == part.device_id:
                    raise PartDoesNotFit
                _check_can_take_parts(db.get(Device, to_device))
            part.moves.append(PartMove(device_id=part.device_id, taken_on=day, **_only_price(price)))
            set_values(part, {
                "state": "in_stock" if to_device is None else "installed",
                "state_on": day, "device_id": to_device, "buyer_told": False,
            })
            remember_rate(db, price["currency"], price["rate"])
    return True


def keeps_cost(part: Part) -> Device | None:
    """The device that has the cost of a part if it is thrown away. Without any, it is a loss.

    From stock, that is the one it came from last.
    """
    return part.device or (part.moves[-1].device if part.moves else None)


def throw_away(db: Session, part_id: int, day: date, seen: str) -> bool:
    """Throw a part away. Returns False if it is gone. The device from keeps_cost has its cost then."""
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    device = keeps_cost(part)
    values = {"state": "thrown_away", "state_on": day, "device_id": device and device.id}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("arrived", "in_stock", "installed"), values):
            if part.state == "installed":
                _check_not_sold(part.device)
            set_values(part, values)
    return True


def sell_part(db: Session, part_id: int, price: dict, day: date, seen: str) -> bool:
    """Sell a part from stock for this price, or change its sale. Returns False if it is gone.

    One that arrived for a device has to go in and out of it first. An undone sale ends in stock, so the
    cost of that device would not be the same again.
    """
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    sale = dict(zip(SOLD, (price[name] for name in PRICE)))
    values = {"state": "sold", "state_on": day, **sale}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("in_stock", "sold"), values):
            _remember_new_rate(db, (price["currency"], price["rate"]), (part.sold_currency, part.sold_rate))
            set_values(part, values)
    return True


def undo_part_sale(db: Session, part_id: int, day: date, seen: str) -> bool:
    """Take the sale of a part back. It is in stock again. Returns False if it is gone."""
    if not start_change(db, Part, part_id):
        return False
    part = db.get(Part, part_id)
    values = {"state": "in_stock", "state_on": day, **dict.fromkeys(SOLD)}
    with _all_or_nothing(db):
        if _still_to_do(part, seen, ("sold",), values):
            set_values(part, values)
    return True


def change_move(db: Session, move_id: int, price: dict, seen: str | None = None) -> bool:
    """Change the price a part was taken out for. Returns False if that is gone.

    With `seen`, raises PartChanged if the part is not what the page showed.
    """
    if not start_change(db, PartMove, move_id):
        return False
    move = db.get(PartMove, move_id)
    price = _only_price(price)
    with _all_or_nothing(db):
        if seen is None or _still_to_do(move.part, seen, PART_STATES, price, move):
            _remember_new_rate(db, (price["currency"], price["rate"]), (move.currency, move.rate))
            set_values(move, price)
    return True


def delete_part(db: Session, part_id: int, seen: str | None = None) -> None:
    """Delete a part for good, with every move of it.

    With `seen`, raises PartChanged if it is not what the page showed, because other costs would change then.
    """
    if not start_change(db, Part, part_id):
        return
    part = db.get(Part, part_id)
    if seen is not None and part_state(part) != seen:
        db.rollback()
        raise PartChanged
    db.delete(part)
    db.commit()


@contextmanager
def _all_or_nothing(db: Session) -> Iterator[None]:
    """Save everything in here together, or nothing after an error."""
    try:
        yield
        db.commit()
    except Exception:
        db.rollback()
        raise


def _still_to_do(
    part: Part, seen: str, states: Container[str], values: dict | None = None, move: PartMove | None = None
) -> bool:
    """False if the part, or this move of it, already is what these values want.

    That happens when the same form was sent twice.
    """
    if part_state(part) != seen:
        if values and all(getattr(move or part, name) == value for name, value in values.items()):
            return False
        raise PartChanged
    if part.state not in states:
        raise PartDoesNotFit
    return True


def _place(state: str, device_id: int | None, moves: list[PartMove]) -> str:
    """Where a part is. The last move tells apart a part that was somewhere else in the meantime."""
    return f"{state} {device_id} {moves[-1].id if moves else 0}"


def _was_taken_out(part: Part, price: dict, day: date, seen: str, to_device: int | None) -> bool:
    """If the last move of the part is the one that this form asked for."""
    if not part.moves or part.device_id != to_device or part.state not in ("in_stock", "installed"):
        return False
    *before, last = part.moves
    asked = {"taken_on": day, **_only_price(price)}
    return seen.startswith(_place("installed", last.device_id, before) + " ") and all(
        getattr(last, name) == value for name, value in asked.items()
    )


def _check_new(part: Part, device: Device | None) -> None:
    if part.state in ("ordered", "arrived") and part.price_cents is None:
        raise PartDoesNotFit
    if part.state == "installed" and part.price_cents is not None:
        raise PartDoesNotFit
    if device is not None:
        _check_not_sold(device)
        if part.state in NOT_IN_YET:
            _check_not_in_pile(device)


def _check_history(db: Session, part: Part, moves: list[dict], now: dict) -> None:
    """Raise PartDoesNotFit if a part cannot have made these moves and then be where it is now."""
    state, device_id, has_price = now["state"], now["device_id"], part.price_cents is not None
    sale = [now[name] is not None for name in SOLD]
    fits = all(sale) if state == "sold" else not any(sale)
    if state in NOT_IN_YET:
        # It was never in a device. Only one to order can be without a price.
        fits = fits and not moves and (has_price or state == "to_order")
    if state in ("arrived", "installed") or (state == "thrown_away" and (moves or not has_price)):
        fits = fits and device_id is not None
    if state in ("in_stock", "sold"):
        # Without a price it came out of a device, and that gave it one.
        fits = fits and device_id is None and bool(moves or has_price)
    if not fits:
        raise PartDoesNotFit
    if state in NOT_IN_YET and device_id is not None:
        device = _device(db, device_id)
        _check_not_sold(device)
        _check_not_in_pile(device)
    if state == "thrown_away" and device_id is not None:
        device = _device(db, device_id)
        # From stock it is the last one it came out of. Any other one had the part inside first.
        if moves and device_id != moves[-1]["device_id"]:
            _check_can_take_parts(device)
    stops = [move["device_id"] for move in moves] + ([device_id] if state == "installed" else [])
    for place, stop in enumerate(stops):
        device = _device(db, stop)
        if place or has_price:
            _check_can_take_parts(device)
        else:
            _check_not_sold(device)  # It was inside already, also if that one is not here yet.


def _device(db: Session, device_id: int) -> Device:
    device = db.get(Device, device_id)
    if device is None:
        raise PartDoesNotFit
    return device


def _check_not_in_pile(device: Device) -> None:
    """A device in the For parts pile gets no more parts."""
    if device.status == "for_parts":
        raise PartDoesNotFit


def _check_not_sold(device: Device) -> None:
    """The parts of a sold device stay as they are, so that its profit does too."""
    if device.sold_on is not None:
        raise PartDoesNotFit


def _check_can_take_parts(device: Device | None) -> None:
    if device is None or device.number is None:
        raise PartDoesNotFit
    _check_not_in_pile(device)
    _check_not_sold(device)


def _is_part_of_price(lost: dict, part: Part) -> bool:
    """If this can be what was lost of the price that was paid. It then has the same currency and rate."""
    same = (lost["currency"], lost["rate"]) == (part.currency, part.rate)
    return same and 0 < lost["price_cents"] <= part.price_cents


def _only_price(price: dict) -> dict:
    return {name: price[name] for name in PRICE}


def _remember_new_rate(db: Session, new: tuple, old: tuple) -> None:
    """An old amount keeps its old rate, which must not become the last one again."""
    if new != old and new[0] is not None:
        remember_rate(db, *new)
