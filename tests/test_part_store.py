import secrets
from datetime import date

import pytest
from conftest import all_at_once
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from test_cost_store import spend
from test_lot_store import add, add_single, everything
from test_sale_store import PRICE, expected, sale

from refurblog.device_store import (
    PartDoesNotFit,
    PartsElsewhere,
    change_device,
    delete_device,
    move_to_for_parts,
    parts_elsewhere,
)
from refurblog.lot_store import delete_lot
from refurblog.models import Device, Part, PartMove
from refurblog.part_store import (
    PartChanged,
    add_part,
    cancel_order,
    change_move,
    change_part,
    delete_part,
    order_part,
    part_arrived,
    keeps_cost,
    part_state,
    put_in,
    sell_part,
    take_out,
    throw_away,
    undo_part_sale,
)
from refurblog.rates import last_rate
from refurblog.sale_store import sell_device, set_expected, undo_sale

DAY = date(2026, 12, 27)
LATER = date(2026, 12, 28)
RATE = 61_500_000


def price(cents=1500, currency="EUR", rate=RATE):
    return {"price_cents": cents, "currency": currency, "rate": rate}


def part_values(state="installed", device=None, cents=None, **changes):
    paid = dict.fromkeys(("price_cents", "currency", "rate")) if cents is None else price(cents)
    return {
        "name": "SSD", "kind": "drive", "health": "good", "state": state, "state_on": DAY,
        "shop_url": "", "device_id": device and device.id, "buyer_told": False, **paid,
    } | changes


def new_part(db, state="installed", device=None, cents=None, key=None, **changes):
    """Save a part and return it. Without a price it was already inside."""
    return db.get(Part, add_part(db, part_values(state, device, cents, **changes), key or secrets.token_hex(16)))


def take(db, part, cents=1500, to=None, seen=None):
    return take_out(db, part.id, price(cents), DAY, seen or part_state(part), to and to.id)


def put(db, part, device, seen=None, replaces=()):
    return put_in(db, part.id, device.id, DAY, seen or part_state(part), replaces)


def edit(db, part, values, seen=None):
    return change_part(db, part.id, values, seen or part_state(part))


def stocked(db, device, cents=1500):
    """A part that was inside this device and is in stock now."""
    part = new_part(db, device=device)
    assert take(db, part, cents)
    return part


def laptops(db, *models, **values):
    return [add_single(db, type="laptop", model=model, **PRICE | values) for model in models]


def place(part):
    return part.state, part.device_id


def moves_of(part):
    return [(move.device_id, move.price_cents) for move in part.moves]


def refused(db, error, action, *args, **more):
    """This raises the error and changes nothing at all."""
    before = everything(db)
    with pytest.raises(error):
        action(db, *args, **more)
    assert everything(db) == before


# Adding and changing


@pytest.mark.parametrize("state", ["to_order", "ordered", "arrived", "in_stock", "installed"])
def test_add_a_part(db, state):
    [device] = laptops(db, "Dell")
    values = part_values(
        state, None if state == "in_stock" else device, None if state == "installed" else 3500,
        name="Battery 45 Wh", kind="battery", health="weak", shop_url="https://shop.com/b",
    )
    part = db.get(Part, add_part(db, values, "key"))
    assert {name: getattr(part, name) for name in values} == values
    assert (part.form_key, part.moves, part.sold_cents) == ("key", [], None)


def test_same_part_form_twice_adds_one_part(db):
    [device] = laptops(db, "Dell")
    values = part_values("to_order", device)
    assert add_part(db, values, "same") == add_part(db, values, "same") == 1
    assert len(db.scalars(select(Part)).all()) == 1


def test_same_part_form_at_the_same_moment(app, db):
    [device] = laptops(db, "Dell")
    values = part_values("to_order", device)
    db.rollback()
    assert all_at_once(app, [lambda db: add_part(db, values, "same")] * 4) == [1] * 4
    assert len(db.scalars(select(Part)).all()) == 1


def test_part_for_a_device_that_is_gone(db):
    assert add_part(db, part_values("to_order", device_id=99), "key") is None
    assert db.scalars(select(Part)).all() == []


def test_change_a_part(db):
    part = new_part(db, "to_order", cents=3500)
    values = {"name": "Battery", "kind": "battery", "health": "weak", "shop_url": "https://a.b", "buyer_told": True}
    assert edit(db, part, values | price(3000))
    assert {name: getattr(part, name) for name in values | price()} == values | price(3000)
    assert (place(part), part.state_on) == (("to_order", None), DAY)
    assert not change_part(db, 99, values, part_state(part))


def test_price_of_a_planned_part_can_be_unknown(db):
    part = new_part(db, "to_order", cents=3500)
    assert edit(db, part, dict.fromkeys(price()))
    assert part.price_cents is None


def test_price_cannot_come_or_go_later(db):
    # A part that was inside costs nothing extra, and what was paid for one cannot just disappear.
    [device] = laptops(db, "Dell")
    inside, bought = new_part(db, device=device), new_part(db, "arrived", device, 3500)
    refused(db, PartDoesNotFit, edit, inside, price(500))
    refused(db, PartDoesNotFit, edit, bought, dict.fromkeys(price()))
    assert edit(db, bought, price(3000)) and bought.price_cents == 3000


@pytest.mark.parametrize("way", ["ordered for less", "loss"])
def test_old_edit_page_keeps_what_was_paid(db, way):
    part = new_part(db, "to_order" if way == "ordered for less" else "ordered", cents=3500)
    seen = part_state(part)
    if way == "ordered for less":
        order_part(db, part.id, price(3000), DAY, seen)
    else:
        cancel_order(db, part.id, price(1000), DAY, seen)
    refused(db, PartChanged, edit, part, {"name": "Battery", **price(3500)}, seen)


def test_edit_tapped_twice(db):
    part = new_part(db, "to_order", cents=3500)
    seen, values = part_state(part), {"name": "Battery", **price(3000)}
    assert edit(db, part, values, seen) and edit(db, part, values, seen)
    assert (part.name, part.price_cents) == ("Battery", 3000)


@pytest.mark.parametrize(("status", "values"), [
    ("sold", {"state": "installed"}),
    ("sold", {"state": "to_order"}),
    ("for_parts", {"state": "to_order"}),
    ("for_parts", {"state": "arrived", **price()}),
    ("arrived", {"state": "installed", **price()}),
    ("arrived", {"state": "ordered"}),
    ("arrived", {"state": "arrived"}),
])
def test_part_that_cannot_be_added(db, status, values):
    [device] = laptops(db, "Dell")
    if status == "sold":
        sell_device(db, device.id, sale())
    elif status == "for_parts":
        move_to_for_parts(db, device.id)
    refused(db, PartDoesNotFit, add_part, part_values(device=device) | values, "key")


def test_part_inside_a_dead_device_can_be_added(db):
    [acer] = laptops(db, "Acer")
    move_to_for_parts(db, acer.id)
    assert place(new_part(db, device=acer)) == ("installed", acer.id)


# From the shop into a device


def test_from_the_shop_into_a_device(db):
    [device] = laptops(db, "Dell")
    part = new_part(db, "to_order", device)
    assert order_part(db, part.id, price(3500), DAY, part_state(part))
    assert (place(part), part.price_cents, part.state_on) == (("ordered", device.id), 3500, DAY)
    assert part_arrived(db, part.id, LATER, part_state(part))
    assert (place(part), part.state_on) == (("arrived", device.id), LATER)
    assert put(db, part, device)
    assert (place(part), part.price_cents, part.moves) == (("installed", device.id), 3500, [])


def test_part_for_nobody_arrives_in_stock(db):
    part = new_part(db, "ordered", cents=2000)
    assert part_arrived(db, part.id, DAY, part_state(part))
    assert place(part) == ("in_stock", None)


def test_order_needs_a_price(db):
    part = new_part(db, "to_order")
    refused(db, PartDoesNotFit, order_part, part.id, dict.fromkeys(price()), DAY, part_state(part))
    assert order_part(db, part.id, price(0), DAY, part_state(part))
    assert (part.state, part.price_cents) == ("ordered", 0)


def test_part_can_go_into_another_device_than_planned(db):
    dell, aspire = laptops(db, "Dell", "Aspire")
    part = new_part(db, "arrived", dell, 3500)
    assert put(db, part, aspire)
    assert (place(part), part.moves) == (("installed", aspire.id), [])


def test_part_remembers_its_rates(db):
    a, b = laptops(db, "A", "B")
    part = new_part(db, "to_order", cents=3500, rate=60_000_000)
    assert last_rate(db, "EUR") == 60_000_000
    order_part(db, part.id, price(3500, rate=61_000_000), DAY, part_state(part))
    assert last_rate(db, "EUR") == 61_000_000
    part_arrived(db, part.id, DAY, part_state(part))
    put(db, part, a)
    take_out(db, part.id, price(rate=62_000_000), DAY, part_state(part))
    assert last_rate(db, "EUR") == 62_000_000
    sell_part(db, part.id, price(rate=63_000_000), DAY, part_state(part))
    assert last_rate(db, "EUR") == 63_000_000


def test_old_rate_is_not_remembered_again(db):
    [device] = laptops(db, "Dell")
    plan, part = new_part(db, "to_order", cents=3500), stocked(db, device)
    sell_part(db, part.id, price(2000), DAY, part_state(part))
    new_part(db, "to_order", cents=100, rate=70_000_000)
    order_part(db, plan.id, price(3500), DAY, part_state(plan))
    edit(db, plan, price(3000))
    change_move(db, part.moves[0].id, price(1200))
    sell_part(db, part.id, price(2500), DAY, part_state(part))
    assert last_rate(db, "EUR") == 70_000_000
    edit(db, plan, price(3000, rate=71_000_000))
    assert last_rate(db, "EUR") == 71_000_000
    change_move(db, part.moves[0].id, price(1200, rate=72_000_000))
    assert last_rate(db, "EUR") == 72_000_000


# Moving


def test_part_that_moves_more_than_once(db):
    a, b, c = laptops(db, "A", "B", "C")
    part = new_part(db, device=a)
    assert take(db, part, 1500)
    assert place(part) == ("in_stock", None)
    assert put(db, part, b)
    assert place(part) == ("installed", b.id)
    assert take(db, part, 1200, to=c)
    assert place(part) == ("installed", c.id)
    assert take(db, part, 800)
    assert place(part) == ("in_stock", None)
    assert moves_of(part) == [(a.id, 1500), (b.id, 1200), (c.id, 800)]
    assert [(move.currency, move.rate, move.taken_on) for move in part.moves] == [("EUR", RATE, DAY)] * 3
    assert [[move.part for move in device.taken_out] for device in (a, b, c)] == [[part]] * 3
    assert [device.parts for device in (a, b, c)] == [[], [], []]


def test_moving_keeps_what_was_paid(db):
    a, b = laptops(db, "A", "B")
    part = new_part(db, "arrived", a, 3500)
    put(db, part, a)
    take(db, part, 3000, to=b)
    take(db, part, 2000)
    assert (part.price_cents, part.currency, part.rate) == (3500, "EUR", RATE)
    assert moves_of(part) == [(a.id, 3000), (b.id, 2000)]


def test_taken_out_for_nothing(db):
    [device] = laptops(db, "Dell")
    assert moves_of(stocked(db, device, 0)) == [(device.id, 0)]


def test_take_out_into_the_same_device(db):
    [device] = laptops(db, "Dell")
    part = new_part(db, device=device)
    refused(db, PartDoesNotFit, take_out, part.id, price(), DAY, part_state(part), device.id)


@pytest.mark.parametrize("way", ["stock", "direct"])
def test_new_device_has_a_new_buyer(db, way):
    a, b = laptops(db, "A", "B")
    part = new_part(db, device=a, health="weak", buyer_told=True)
    take(db, part, to=b if way == "direct" else None)
    if way == "stock":
        edit(db, part, {"buyer_told": True})
        put(db, part, b)
    assert (place(part), part.health, part.buyer_told) == (("installed", b.id), "weak", False)


def test_put_in_throws_the_old_one_away(db):
    a, b = laptops(db, "A", "B")
    old, other = new_part(db, device=a, health="weak"), new_part(db, device=b)
    part = new_part(db, "in_stock", cents=3500)
    # The other one is not in this device, so nothing happens at all.
    refused(db, PartChanged, put_in, part.id, a.id, DAY, part_state(part), (old.id, other.id))
    refused(db, PartChanged, put_in, part.id, a.id, DAY, part_state(part), (99,))
    assert put(db, part, a, replaces=(old.id,))
    assert place(part) == ("installed", a.id)
    assert (place(old), old.state_on) == (("thrown_away", a.id), DAY)
    assert place(other) == ("installed", b.id)


def test_throwing_the_old_one_away_is_never_skipped(db):
    [device] = laptops(db, "Dell")
    old, part = new_part(db, device=device, health="weak"), new_part(db, "in_stock", cents=3500)
    seen = part_state(part)
    put(db, part, device)
    # The same page again, but now with the old one ticked.
    refused(db, PartChanged, put_in, part.id, device.id, DAY, seen, (old.id,))
    refused(db, PartChanged, put_in, part.id, device.id, DAY, seen, (99,))


def test_putting_in_with_an_old_one_tapped_twice(db):
    [device] = laptops(db, "Dell")
    old, part = new_part(db, device=device, health="weak"), new_part(db, "in_stock", cents=3500)
    seen = part_state(part)
    assert put(db, part, device, seen, (old.id,)) and put(db, part, device, seen, (old.id,))
    assert (part.state, old.state) == ("installed", "thrown_away")


def test_putting_in_tapped_twice_around_a_sale(db):
    [device] = laptops(db, "Dell")
    part = new_part(db, "in_stock", cents=3500)
    seen = part_state(part)
    put(db, part, device)
    sell_device(db, device.id, sale())
    before = everything(db)
    assert put(db, part, device, seen)
    assert everything(db) == before


def test_change_the_price_of_a_move(db):
    a, b = laptops(db, "A", "B")
    part = new_part(db, device=a)
    take(db, part, 1500, to=b)
    take(db, part, 1200)
    assert change_move(db, part.moves[0].id, price(1000))
    assert moves_of(part) == [(a.id, 1000), (b.id, 1200)]
    assert not change_move(db, 99, price())


@pytest.mark.parametrize("why", ["on the way", "sold", "for parts", "gone"])
def test_device_that_takes_no_part(db, why):
    # Bought is the only one without a number yet.
    [source] = laptops(db, "Source")
    [target] = laptops(db, "Target", status="bought" if why == "on the way" else "arrived")
    target_id = 99 if why == "gone" else target.id
    if why == "sold":
        sell_device(db, target.id, sale())
    elif why == "for parts":
        move_to_for_parts(db, target.id)
    inside, spare = new_part(db, device=source), new_part(db, "in_stock", cents=100)
    refused(db, PartDoesNotFit, put_in, spare.id, target_id, DAY, part_state(spare))
    refused(db, PartDoesNotFit, take_out, inside.id, price(), DAY, part_state(inside), target_id)


def test_sold_device_keeps_its_parts(db):
    [device] = laptops(db, "Dell")
    part = new_part(db, device=device)
    sell_device(db, device.id, sale())
    refused(db, PartDoesNotFit, take_out, part.id, price(), DAY, part_state(part))
    refused(db, PartDoesNotFit, throw_away, part.id, DAY, part_state(part))
    undo_sale(db, device.id, "testing")
    assert take(db, part)


def test_parts_come_out_of_the_pile(db):
    acer, dell = laptops(db, "Acer", "Dell")
    ssd, ram = new_part(db, device=acer), new_part(db, device=acer, name="RAM", kind="ram")
    move_to_for_parts(db, acer.id)
    assert take(db, ssd, 1500, to=dell) and take(db, ram, 1000)
    assert (place(ssd), place(ram)) == (("installed", dell.id), ("in_stock", None))
    assert [(move.part.name, move.price_cents) for move in acer.taken_out] == [("SSD", 1500), ("RAM", 1000)]


# Two taps and old tabs

STARTS = {
    "order_part": "to_order",
    "part_arrived": "ordered",
    "cancel_order": "ordered",
    "put_in": "in_stock",
    "take_out": "installed",
    "throw_away": "in_stock",
    "sell_part": "in_stock",
    "undo_part_sale": "sold",
}


def part_to(db, action, device):
    """A part this can be done to."""
    if STARTS[action] == "installed":
        return new_part(db, device=device)
    if STARTS[action] in ("to_order", "ordered"):
        return new_part(db, STARTS[action], device, 3500)
    part = stocked(db, device)
    if STARTS[action] == "sold":
        assert sell_part(db, part.id, price(2500), DAY, part_state(part))
    return part


def do(db, action, part, device, seen):
    return {
        "order_part": lambda: order_part(db, part.id, price(3000), DAY, seen),
        "part_arrived": lambda: part_arrived(db, part.id, DAY, seen),
        "cancel_order": lambda: cancel_order(db, part.id, price(1000), DAY, seen),
        "put_in": lambda: put_in(db, part.id, device.id, DAY, seen),
        "take_out": lambda: take_out(db, part.id, price(1200), DAY, seen, device.id),
        "throw_away": lambda: throw_away(db, part.id, DAY, seen),
        "sell_part": lambda: sell_part(db, part.id, price(2500), DAY, seen),
        "undo_part_sale": lambda: undo_part_sale(db, part.id, DAY, seen),
    }[action]()


@pytest.mark.parametrize("action", STARTS)
def test_double_tap_does_it_once(db, action):
    a, b = laptops(db, "A", "B")
    part = part_to(db, action, a)
    seen, before = part_state(part), everything(db)
    assert do(db, action, part, b, seen)
    after = everything(db)
    assert after != before
    assert do(db, action, part, b, seen)
    assert everything(db) == after


@pytest.mark.parametrize("action", STARTS)
def test_part_that_is_gone(db, action):
    a, b = laptops(db, "A", "B")
    part = part_to(db, action, a)
    seen, part_id = part_state(part), part.id
    delete_part(db, part_id)
    before = everything(db)
    assert do(db, action, Part(id=part_id), b, seen) is False
    assert everything(db) == before


@pytest.mark.parametrize("action", ["put_in", "take_out", "throw_away", "sell_part"])
def test_old_tab_changes_nothing(db, action):
    a, b, c = laptops(db, "A", "B", "C")
    part = part_to(db, action, a)
    seen = part_state(part)
    assert take(db, part, 1500, to=c) if action == "take_out" else put(db, part, c)
    before = everything(db)
    with pytest.raises(PartChanged):
        do(db, action, part, b, seen)
    assert everything(db) == before


def test_old_tab_with_another_price(db):
    [device] = laptops(db, "Dell")
    part = new_part(db, device=device)
    seen = part_state(part)
    take(db, part, 1500)
    refused(db, PartChanged, take_out, part.id, price(1200), DAY, seen)
    refused(db, PartChanged, take_out, part.id, price(1500), LATER, seen)
    refused(db, PartChanged, take_out, part.id, price(1500, rate=1), DAY, seen)
    assert moves_of(part) == [(device.id, 1500)]


def test_old_tab_after_there_and_back(db):
    # It is where the page showed it, but it was somewhere else in the meantime.
    a, b = laptops(db, "A", "B")
    part = new_part(db, device=a)
    seen = part_state(part)
    take(db, part, 1500)
    put(db, part, a)
    refused(db, PartChanged, take_out, part.id, price(1500), DAY, seen)
    take(db, part, 1000, to=b)
    take(db, part, 1200)
    # The newest take-out looks like the one asked for, but it was out of the other device.
    refused(db, PartChanged, take_out, part.id, price(1200), DAY, seen)


def test_old_tab_cannot_cancel_a_newer_order(db):
    part = new_part(db, "ordered", cents=3500)
    seen = part_state(part)
    cancel_order(db, part.id, None, DAY, seen)
    order_part(db, part.id, price(2000), DAY, part_state(part))
    refused(db, PartChanged, cancel_order, part.id, None, DAY, seen)


def test_old_tab_cannot_bring_back_a_sale(db):
    [device] = laptops(db, "Dell")
    part = stocked(db, device)
    sell_part(db, part.id, price(2500), DAY, part_state(part))
    seen = part_state(part)
    sell_part(db, part.id, price(2000), DAY, seen)
    refused(db, PartChanged, sell_part, part.id, price(2600), DAY, seen)
    refused(db, PartChanged, undo_part_sale, part.id, DAY, seen)


def test_two_take_outs_at_the_same_moment(app, db):
    [device] = laptops(db, "Dell")
    part = new_part(db, device=device)
    part_id, seen = part.id, part_state(part)
    db.rollback()
    assert all_at_once(app, [lambda db: take_out(db, part_id, price(), DAY, seen)] * 4) == [True] * 4
    assert moves_of(db.get(Part, part_id)) == [(1, 1500)]


# Throwing away, cancelling and selling


def test_thrown_away_from_a_device(db):
    [device] = laptops(db, "Dell")
    installed, arrived = new_part(db, device=device), new_part(db, "arrived", device, 3500)
    for part in (installed, arrived):
        assert throw_away(db, part.id, LATER, part_state(part))
        assert (place(part), part.state_on, part.moves) == (("thrown_away", device.id), LATER, [])


def test_thrown_away_from_stock_goes_back(db):
    a, b = laptops(db, "A", "B")
    part = new_part(db, device=a)
    take(db, part, 1500, to=b)
    take(db, part, 1200)
    assert throw_away(db, part.id, DAY, part_state(part))
    assert place(part) == ("thrown_away", b.id)
    assert moves_of(part) == [(a.id, 1500), (b.id, 1200)]


def test_thrown_away_from_stock_goes_back_to_a_sold_device(db):
    [device] = laptops(db, "Dell")
    part = stocked(db, device)
    sell_device(db, device.id, sale())
    assert throw_away(db, part.id, DAY, part_state(part))
    assert (place(part), device.status) == (("thrown_away", device.id), "sold")


def test_bought_part_thrown_away_from_stock(db):
    part = new_part(db, "in_stock", cents=2000)
    assert throw_away(db, part.id, DAY, part_state(part))
    assert (place(part), part.price_cents) == (("thrown_away", None), 2000)


@pytest.mark.parametrize("state", ["ordered", "arrived"])
def test_order_without_a_loss_is_to_order_again(db, state):
    [device] = laptops(db, "Dell")
    part = new_part(db, state, device, 3500)
    assert cancel_order(db, part.id, None, LATER, part_state(part))
    assert (place(part), part.price_cents, part.state_on) == (("to_order", device.id), 3500, LATER)


@pytest.mark.parametrize("for_device", [True, False])
def test_order_with_a_loss(db, for_device):
    device = laptops(db, "Dell")[0] if for_device else None
    part = new_part(db, "ordered", device, 3500)
    assert cancel_order(db, part.id, price(1000), LATER, part_state(part))
    assert (place(part), part.price_cents) == (("thrown_away", device and device.id), 1000)


@pytest.mark.parametrize("lost", [price(3501), price(0), price(1000, "USD"), price(1000, rate=1)])
def test_loss_that_cannot_be(db, lost):
    # It is a part of what was paid, so it has the same currency and rate.
    part = new_part(db, "ordered", cents=3500)
    refused(db, PartDoesNotFit, cancel_order, part.id, lost, DAY, part_state(part))
    assert cancel_order(db, part.id, price(3500), DAY, part_state(part))


def test_sell_a_part_and_undo_it(db):
    [device] = laptops(db, "Dell")
    part = stocked(db, device)
    assert sell_part(db, part.id, price(2500), LATER, part_state(part))
    assert (place(part), part.state_on) == (("sold", None), LATER)
    assert (part.sold_cents, part.sold_currency, part.sold_rate) == (2500, "EUR", RATE)
    assert sell_part(db, part.id, price(2000), DAY, part_state(part))
    assert (part.sold_cents, part.state_on) == (2000, DAY)
    assert undo_part_sale(db, part.id, LATER, part_state(part))
    assert (place(part), part.state_on) == (("in_stock", None), LATER)
    assert (part.sold_cents, part.sold_currency, part.sold_rate) == (None, None, None)
    assert moves_of(part) == [(device.id, 1500)]


def test_arrived_part_cannot_be_sold(db):
    # Undoing the sale would put it in stock, and not back into the cost of its device.
    [device] = laptops(db, "Dell")
    part = new_part(db, "arrived", device, 3500)
    refused(db, PartDoesNotFit, sell_part, part.id, price(4000), DAY, part_state(part))
    put(db, part, device)
    take(db, part, 3500)
    assert sell_part(db, part.id, price(4000), DAY, part_state(part))


def test_who_keeps_the_cost_of_a_part(db):
    a, b = laptops(db, "A", "B")
    inside, arrived = new_part(db, device=a), new_part(db, "arrived", b, 3500)
    moved, loose = new_part(db, device=a), new_part(db, "in_stock", cents=2000)
    take(db, moved, 1500, to=b)
    take(db, moved, 1200)
    for part, device in ((inside, a), (arrived, b), (moved, b), (loose, None)):
        assert keeps_cost(part) is device
        assert throw_away(db, part.id, DAY, part_state(part))
        assert part.device is device


@pytest.mark.parametrize(("state", "possible"), [
    ("to_order", ["order_part"]),
    ("ordered", ["part_arrived", "cancel_order"]),
    ("arrived", ["cancel_order", "put_in", "throw_away"]),
    ("in_stock", ["put_in", "throw_away", "sell_part"]),
    ("installed", ["take_out", "throw_away"]),
    ("sold", ["sell_part", "undo_part_sale"]),
    ("thrown_away", []),
])
def test_what_is_possible_from_here(db, state, possible):
    a, b = laptops(db, "A", "B")
    for action in STARTS:
        if state in ("sold", "thrown_away"):
            part = new_part(db, "in_stock", cents=3500)
            if state == "sold":
                sell_part(db, part.id, price(100), DAY, part_state(part))
            else:
                throw_away(db, part.id, DAY, part_state(part))
        else:
            part = new_part(db, state, None if state == "in_stock" else a, None if state == "installed" else 3500)
        if action in possible:
            assert do(db, action, part, b, part_state(part)), action
        else:
            refused(db, PartDoesNotFit, do, action, part, b, part_state(part))


def test_delete_a_part_with_its_moves(db):
    [device] = laptops(db, "Dell")
    part, other = stocked(db, device), stocked(db, device)
    other_id, part_id = other.id, part.id
    delete_part(db, part_id)
    delete_part(db, part_id)
    assert db.scalars(select(Part.id)).all() == [other_id]
    assert db.scalars(select(PartMove.part_id)).all() == [other_id]


# Selling a device, and the For parts pile


def parts_not_in_it_yet(db, device):
    """One part in every place that belongs to this device, by its state."""
    states = {"to_order": 3500, "ordered": 2000, "arrived": 1000, "installed": None}
    return {state: new_part(db, state, device, cents) for state, cents in states.items()}


@pytest.mark.parametrize("why", ["sold", "for parts"])
def test_what_is_not_in_it_stays_with_you(db, why):
    [device] = laptops(db, "Dell")
    parts = parts_not_in_it_yet(db, device)
    gone = new_part(db, device=device)
    throw_away(db, gone.id, DAY, part_state(gone))
    assert sell_device(db, device.id, sale()) if why == "sold" else move_to_for_parts(db, device.id)
    assert {state: place(part) for state, part in parts.items()} == {
        "to_order": ("to_order", None),
        "ordered": ("ordered", None),
        "arrived": ("in_stock", None),
        "installed": ("installed", device.id),
    }
    assert place(gone) == ("thrown_away", device.id)
    assert [part.price_cents for part in parts.values()] == [3500, 2000, 1000, None]


def test_expected_price_keeps_the_parts(db):
    [device] = laptops(db, "Dell")
    parts = parts_not_in_it_yet(db, device)
    set_expected(db, device.id, expected())
    assert [place(part) for part in parts.values()] == [(state, device.id) for state in parts]


def test_sale_that_does_not_fit_keeps_the_parts(db):
    [device] = laptops(db, "Dell")
    parts_not_in_it_yet(db, device)
    refused(db, ValueError, sell_device, device.id, sale(sold_on=date(2026, 12, 1)))


def test_for_parts_is_for_good(db):
    [acer] = laptops(db, "Acer")
    assert move_to_for_parts(db, acer.id)
    assert acer.status == "for_parts"
    assert change_device(db, acer.id, {"status": "ready", "note": "x"})
    assert (acer.status, acer.note) == ("for_parts", "x")


def test_sold_from_the_pile_stays_there(db):
    [acer] = laptops(db, "Acer")
    move_to_for_parts(db, acer.id)
    assert sell_device(db, acer.id, sale())
    assert (acer.status, acer.sold_cents, acer.sold_on) == ("for_parts", 12000, sale()["sold_on"])
    assert sell_device(db, acer.id, sale(sold_cents=800))
    assert (acer.status, acer.sold_cents) == ("for_parts", 800)
    assert undo_sale(db, acer.id, "testing")
    assert (acer.status, acer.sold_on) == ("for_parts", None)


def test_sale_from_the_pile_tapped_twice(db):
    [acer] = laptops(db, "Acer")
    move_to_for_parts(db, acer.id)
    assert sell_device(db, acer.id, sale(), seen="") and sell_device(db, acer.id, sale(), seen="")
    assert acer.status == "for_parts"


@pytest.mark.parametrize("why", ["on the way", "sold"])
def test_for_parts_needs_a_device_that_is_here(db, why):
    [device] = laptops(db, "Acer", status="bought" if why == "on the way" else "arrived")
    if why == "sold":
        sell_device(db, device.id, sale())
    refused(db, PartDoesNotFit, move_to_for_parts, device.id)


def test_moving_to_for_parts_twice(db):
    [acer] = laptops(db, "Acer")
    assert move_to_for_parts(db, acer.id)
    before = everything(db)
    assert move_to_for_parts(db, acer.id)
    assert everything(db) == before
    sell_device(db, acer.id, sale())
    # A double tap that comes after the sale. It is in the pile, which is what was asked for.
    assert move_to_for_parts(db, acer.id)
    assert not move_to_for_parts(db, 99)


# Deleting


@pytest.mark.parametrize("why", ["in stock", "in another", "sold", "thrown away there", "from another", "there and back"])
def test_device_with_parts_elsewhere_stays(db, why):
    lot = add(db)
    acer, dell = lot.devices[:2]
    spend(db, 500, device_id=acer.id)
    if why == "from another":
        part = new_part(db, device=dell)
        take(db, part, to=acer)
    else:
        part = new_part(db, device=acer)
        take(db, part, to=None if why in ("in stock", "sold") else dell)
    if why == "sold":
        sell_part(db, part.id, price(2500), DAY, part_state(part))
    elif why == "thrown away there":
        throw_away(db, part.id, DAY, part_state(part))
    elif why == "there and back":
        take(db, part, 1200, to=acer)
    assert parts_elsewhere(acer) == [part]
    refused(db, PartsElsewhere, delete_device, acer.id)


def test_every_part_elsewhere_is_named_once(db):
    a, b = laptops(db, "A", "B")
    ssd, ram, _ = new_part(db, device=a), new_part(db, device=a), new_part(db, device=a)
    take(db, ram, to=b)
    for _ in range(2):  # Out of the same device twice.
        take(db, ssd)
        put(db, ssd, a)
    take(db, ssd)
    assert parts_elsewhere(a) == [ssd, ram]


def test_deleted_device_takes_its_own_parts_along(db):
    a, b = laptops(db, "A", "B")
    parts_not_in_it_yet(db, a)
    back, gone = stocked(db, a), stocked(db, a)
    put(db, back, a)
    throw_away(db, gone.id, DAY, part_state(gone))
    kept = new_part(db, device=b)
    kept_id, spare_id = kept.id, new_part(db, "in_stock", cents=100).id
    assert parts_elsewhere(a) == []
    delete_device(db, a.id)
    assert db.scalars(select(Device.model)).all() == ["B"]
    assert db.scalars(select(Part.id).order_by(Part.id)).all() == [kept_id, spare_id]
    assert db.scalars(select(PartMove)).all() == []


def test_deleted_lot_changes_no_part(db):
    lot = add(db)
    acer, dell = lot.devices[:2]
    take(db, new_part(db, device=acer), to=dell)
    stocked(db, acer)
    new_part(db, "to_order", dell, 3500)
    before = everything(db)
    delete_lot(db, lot.id)
    after = everything(db)
    assert (after["parts"], after["part_moves"]) == (before["parts"], before["part_moves"])
    assert len(after["parts"]) == 3 and after["lots"] == []


# The rules of the database


def row(**changes):
    return part_values("to_order") | {"form_key": "raw"} | changes


@pytest.mark.parametrize(("wrong", "rule"), [
    ({"state": "ordered"}, "ck_parts_bought"),
    ({"state": "arrived", **price()}, "ck_parts_place"),
    ({"state": "installed"}, "ck_parts_place"),
    ({"state": "in_stock", "device_id": 1}, "ck_parts_place"),
    ({"state": "sold", "device_id": 1, "sold_cents": 5, "sold_currency": "EUR", "sold_rate": 1}, "ck_parts_place"),
    ({"state": "sold"}, "ck_parts_sale"),
    ({"sold_cents": 5}, "ck_parts_sale"),
    ({"state": "sold", "sold_cents": 5, "sold_currency": "EUR"}, "ck_parts_sale"),
    ({"price_cents": 5}, "ck_parts_price"),
    (price(-1), "ck_parts_price_cents"),
    (price(rate=0), "ck_parts_rate"),
    (price(currency="XXX"), "ck_parts_currency"),
    ({"kind": "engine"}, "ck_parts_kind"),
    ({"health": "bad"}, "ck_parts_health"),
    ({"state": "lost"}, "ck_parts_state"),
    ({"device_id": 99}, "FOREIGN KEY"),
])
def test_database_refuses_impossible_parts(db, wrong, rule):
    laptops(db, "Dell")
    db.execute(insert(Part).values(row()))
    with pytest.raises(IntegrityError, match=rf"{rule}\b"):
        db.execute(insert(Part).values(row(form_key="wrong", **wrong)))


@pytest.mark.parametrize(("wrong", "rule"), [
    (price(-1), "ck_part_moves_price_cents"),
    (price(rate=0), "ck_part_moves_rate"),
    (price(currency="XXX"), "ck_part_moves_currency"),
    ({"price_cents": None}, "NOT NULL"),
    ({"device_id": 99}, "FOREIGN KEY"),
    ({"part_id": 99}, "FOREIGN KEY"),
])
def test_database_refuses_impossible_moves(db, wrong, rule):
    [device] = laptops(db, "Dell")
    part = new_part(db, device=device)
    move = {"part_id": part.id, "device_id": device.id, "taken_on": DAY, **price()}
    db.execute(insert(PartMove).values(move))
    with pytest.raises(IntegrityError, match=rf"{rule}\b"):
        db.execute(insert(PartMove).values(move | wrong))
