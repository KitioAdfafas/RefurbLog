import random
import secrets
from datetime import date

import pytest
from conftest import count_devices
from sqlalchemy import event, select
from test_cost_store import spend
from test_lot_store import add, add_single
from test_part_store import DAY, laptops, new_part, price, put, stocked, take
from test_sums import costs_of, example, expect, find, lines_of, payback, profits_of, sell, sell_one, sums_of

from refurblog.database import get_db
from refurblog.device_store import (
    PartDoesNotFit,
    SaleDoesNotFit,
    change_device,
    every_device,
    every_part,
    move_to_for_parts,
    today,
)
from refurblog.lot_store import LotDevice
from refurblog.models import CURRENCIES, PART_STATES, Cost, Device, Lot, Part, PartMove
from refurblog.money import to_home
from refurblog.part_store import (
    cancel_order,
    delete_part,
    order_part,
    part_arrived,
    part_state,
    put_in,
    sell_part,
    take_out,
    throw_away,
    undo_part_sale,
)
from refurblog.sale_store import undo_sale
from refurblog.sums import (
    PileRow,
    device_sums,
    four_numbers,
    is_unsold,
    lot_sums,
    months,
    part_list,
    part_profit,
    part_sold_for,
    part_values,
    pile_left,
    pile_of,
    stock_of,
    without_part,
)

DECEMBER = date(2026, 12, 1)


def inside(db, device, name="SSD", **values):
    """A part that was in this device when it came."""
    return new_part(db, device=device, name=name, **values)


def bought(db, device=None, cents=3500, state="ordered", name="Battery", **values):
    return new_part(db, state, device, cents, name=name, kind="battery", **values)


def move_on(db, part, action, *args, day=DAY):
    """Do one of the steps of part_store that only need the date."""
    assert action(db, part.id, *args, day, part_state(part))


def sell_ssd(db, part, cents=2500, day=DAY):
    move_on(db, part, sell_part, price(cents), day=day)


def numbers(db, home="EUR", today=DAY):
    parts = every_part(db)
    return four_numbers(every_device(db, parts), home, today, parts)


def all_months(db, home="EUR"):
    parts = every_part(db)
    general = db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None))).all()
    return months(every_device(db, parts), general, home, parts)


def pile(db, home="EUR"):
    return pile_of(every_device(db), home)


def stock(db, home="EUR"):
    """What is in stock, and what it is worth together."""
    rows = stock_of(every_part(db), home)
    return [part for part, _ in rows], sum(cents for _, cents in rows)


def where_it_is(db, *devices):
    """The cost of the first device, the stock, and the cost of the others."""
    first, *others = (sums_of(device).cost for device in devices)
    return first, stock(db)[1], *others


# The example lot with parts


def test_example_lot_with_parts(db):
    lot = example(db)
    dell, aspire, acer = (find(lot, name) for name in ("Dell", "Aspire", "Acer"))
    assert move_to_for_parts(db, acer.id)
    assert take(db, inside(db, acer), 1500, to=dell)
    assert take(db, inside(db, acer, "RAM", kind="ram"), 1000, to=aspire)
    assert costs_of(lot)[:3] == [5000, 4500, 3500]
    assert (numbers(db).tied_up, numbers(db).unsold) == (13000, 3)
    assert payback(lot) == (14000, 0, -14000)
    sell(db, lot, {"Dell": 12000})
    assert payback(lot) == (14000, 12000, -2000)
    sell(db, lot, {"Aspire": 10000, "Latitude": 7000})
    assert profits_of(lot) == [7000, 5500, 3500, None]
    assert lot_sums(lot, "EUR").profit == numbers(db).profit == 16000
    [row] = pile(db)
    assert (row.cost, row.left, pile_left([row])) == (3500, 1000, 1000)
    assert payback(lot) == (14000, 29000, 15000)


# Moving


def test_part_that_moves_more_than_once(db):
    a, b, c = laptops(db, "A", "B", "C")
    ssd = inside(db, a)
    seen = [where_it_is(db, a, b, c)]
    for step in (
        lambda: take(db, ssd, 1500),
        lambda: put(db, ssd, b),
        lambda: take(db, ssd, 1200, to=c),
        lambda: take(db, ssd, 800),
    ):
        assert step()
        seen.append(where_it_is(db, a, b, c))
    assert seen == [
        (3500, 0, 3500, 3500),
        (2000, 1500, 3500, 3500),
        (2000, 0, 5000, 3500),
        (2000, 0, 3800, 4700),
        (2000, 800, 3800, 3900),
    ]
    assert {sum(row) for row in seen} == {10500}


def test_lines_of_a_moved_part(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    ssd = inside(db, acer)
    take(db, ssd, 1500, to=dell)
    assert lines_of(acer) == [("Price", 3500), ("SSD, taken out", -1500)]
    assert lines_of(dell) == [("Price", 3500), ("SSD from Old Acer", 1500)]
    take(db, ssd, 1200)
    assert lines_of(dell) == [("Price", 3500), ("SSD from Old Acer", 1500), ("SSD, taken out", -1200)]
    assert [(line.cost, line.part) for line in sums_of(dell).lines] == [(None, None), (None, ssd), (None, ssd)]


def test_lines_say_where_a_bought_part_is(db):
    [dell] = laptops(db, "Dell")
    battery = bought(db, dell)
    seen = [lines_of(dell)[1:]]
    move_on(db, battery, part_arrived)
    seen.append(lines_of(dell)[1:])
    put(db, battery, dell)
    seen.append(lines_of(dell)[1:])
    move_on(db, battery, throw_away)
    seen.append(lines_of(dell)[1:])
    assert seen == [[(f"Battery{state}", 3500)] for state in (", ordered", ", arrived", "", ", thrown away")]


def test_lines_name_the_brand_too(db):
    acer = add_single(db, type="laptop", brand="Acer", model="Aspire 3")
    [dell] = laptops(db, "Dell")
    take(db, inside(db, acer), 1500, to=dell)
    assert lines_of(dell)[1] == ("SSD from Acer Aspire 3", 1500)


def test_part_from_a_device_through_the_stock(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    ssd = stocked(db, acer)
    put(db, ssd, dell)
    assert lines_of(dell)[1:] == [("SSD from Old Acer", 1500)]
    move_on(db, ssd, throw_away)
    assert lines_of(dell)[1:] == [("SSD from Old Acer, thrown away", 1500)]


def test_part_that_comes_back_is_not_from_somewhere_else(db):
    [acer] = laptops(db, "Old Acer")
    put(db, stocked(db, acer), acer)
    assert lines_of(acer)[1:] == [("SSD, taken out", -1500), ("SSD", 1500)]


def test_old_lines_do_not_say_where_the_part_is_now(db):
    dell, aspire = laptops(db, "Dell", "Aspire")
    battery = bought(db, dell, state="arrived")
    put(db, battery, dell)
    take(db, battery, 1500, to=aspire)
    move_on(db, battery, throw_away)
    assert lines_of(dell)[1:] == [("Battery", 3500), ("Battery, taken out", -1500)]
    assert lines_of(aspire)[1:] == [("Battery from Dell, thrown away", 1500)]


def test_lines_of_parts_come_after_the_costs(db):
    [dell] = laptops(db, "Dell")
    first, second = bought(db, dell, 100, name="First"), bought(db, dell, 200, name="Second")
    spend(db, 500, device_id=dell.id)
    move_on(db, second, part_arrived)
    move_on(db, first, part_arrived)
    assert [label for label, _ in lines_of(dell)] == ["Price", "Shipping", "First, arrived", "Second, arrived"]
    assert (sums_of(dell).price, sums_of(dell).own_costs) == (3500, 500)


def test_part_in_another_currency(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    battery = new_part(db, "ordered", dell, **price(3500, "USD", 56_900_000))
    assert sums_of(dell, "MKD").cost == 215250 + 199150 == 414400
    move_on(db, battery, part_arrived)
    put(db, battery, dell)
    take(db, battery, 2000)
    before = sums_of(dell, "MKD"), stock(db, "MKD")
    assert (before[0].cost, before[1][1]) == (291400, 123000)
    bought(db, acer, currency="EUR", rate=70_000_000)
    assert (sums_of(dell, "MKD"), stock(db, "MKD")) == before


def test_everything_is_in_the_home_currency(db):
    dell, acer = laptops(db, "Dell", "Old Acer")
    bought(db, dell, state="to_order")
    bought(db, dell)
    sums = sums_of(dell, "MKD")
    assert (sums.planned, sums.not_in_yet) == (215250, 215250)
    assert numbers(db, "MKD").planned == 215250
    move_to_for_parts(db, acer.id)
    ssd = stocked(db, acer)
    sell_one(db, acer, 800, DAY)
    assert pile(db, "MKD") == [PileRow(acer, 215250, (ssd,), 123000, 49200)]


def test_values_of_a_part(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    ssd = stocked(db, acer)
    put(db, ssd, dell)
    take(db, ssd, 1200)
    assert part_values(ssd, "EUR") == [0, 1500, 1200]
    assert part_values(ssd, "MKD") == [0, 92250, 73800]
    assert part_values(bought(db, dell, 3500), "MKD") == [215250]


# What counts from when


def test_part_inside_costs_nothing(db):
    [dell] = laptops(db, "Dell")
    inside(db, dell)
    assert lines_of(dell) == [("Price", 3500)] and sums_of(dell).cost == 3500


def test_bought_part_counts_from_the_order(db):
    [dell] = laptops(db, "Dell")
    battery = bought(db, dell, state="to_order")
    seen = [sums_of(dell).cost]
    move_on(db, battery, order_part, price(3500))
    seen.append(sums_of(dell).cost)
    move_on(db, battery, part_arrived)
    seen.append(sums_of(dell).cost)
    put(db, battery, dell)
    seen.append(sums_of(dell).cost)
    assert seen == [3500, 7000, 7000, 7000]


def test_free_part_has_a_line_too(db):
    [dell] = laptops(db, "Dell")
    bought(db, dell, 0)
    assert lines_of(dell)[1:] == [("Battery, ordered", 0)]


def test_expected_profit_with_parts_to_order(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    take(db, inside(db, acer), 1500, to=dell)
    expect(db, dell, 12000)
    assert (sums_of(dell).expected_profit, sums_of(dell).expected_with_parts) == (7000, None)
    battery = bought(db, dell, state="to_order")
    sums = sums_of(dell)
    assert (sums.cost, sums.planned, sums.expected_profit, sums.expected_with_parts) == (5000, 3500, 7000, 3500)
    move_on(db, battery, order_part, price(3500))
    sums = sums_of(dell)
    assert (sums.planned, sums.expected_profit, sums.expected_with_parts) == (0, 3500, None)


def test_planned_part_without_a_price(db):
    [dell] = laptops(db, "Dell")
    new_part(db, "to_order", dell)
    sums = sums_of(dell)
    assert (sums.planned, sums.planned_unknown, sums.cost, sums.expected_with_parts) == (0, 1, 3500, None)
    expect(db, dell, 12000)
    assert sums_of(dell).expected_with_parts == 8500
    bought(db, dell, 2000, "to_order")
    sums = sums_of(dell)
    assert (sums.planned, sums.planned_unknown, sums.expected_with_parts) == (2000, 1, 6500)
    n = numbers(db)
    assert (n.to_order, n.planned, n.planned_unknown) == (2, 2000, 1)


def test_expected_with_parts_needs_a_price(db):
    phone = add_single(db)
    expect(db, phone, 12000)
    bought(db, phone, state="to_order")
    assert (sums_of(phone).expected_profit, sums_of(phone).expected_with_parts) == (None, None)


# Thrown away


def test_thrown_away_from_a_device(db):
    [dell] = laptops(db, "Dell")
    battery = bought(db, dell, state="arrived")
    put(db, battery, dell)
    move_on(db, battery, throw_away)
    assert sums_of(dell).cost == 7000 and all_months(db) == []


def test_thrown_away_from_stock_goes_back(db):
    [acer] = laptops(db, "Old Acer")
    ssd = stocked(db, acer)
    assert where_it_is(db, acer) == (2000, 1500)
    move_on(db, ssd, throw_away)
    assert where_it_is(db, acer) == (3500, 0)
    assert lines_of(acer)[1:] == [("SSD, taken out", -1500), ("SSD, thrown away", 1500)]
    assert all_months(db) == []


def test_thrown_away_from_stock_of_a_sold_device(db):
    [acer] = laptops(db, "Old Acer")
    ssd = stocked(db, acer)
    sell_one(db, acer, 12000)
    [month] = all_months(db)
    assert month.profit == 10000
    move_on(db, ssd, throw_away, day=date(2027, 1, 5))
    [month] = all_months(db)
    assert (month.first, month.profit, month.lost) == (DECEMBER, 8500, ())


def test_bought_part_thrown_away_is_a_loss(db):
    keyboard = bought(db, None, 2000, "in_stock", "Keyboard")
    move_on(db, keyboard, throw_away)
    [month] = all_months(db)
    assert (month.first, month.lost, month.parts) == (DECEMBER, ((keyboard, 2000),), ())
    assert (month.lost_total, month.left, month.profit, month.general_total) == (2000, -2000, 0, 0)
    n = numbers(db)
    assert (n.tied_up, n.stock, n.profit, n.sold_parts) == (0, 0, 0, 0)


def test_loss_counts_in_its_own_month(db):
    for cents, day in (100, date(2027, 1, 1)), (200, date(2026, 12, 30)), (400, date(2026, 12, 31)):
        move_on(db, bought(db, None, cents, "in_stock"), throw_away, day=day)
    spend(db, 1000)
    january, december = all_months(db)
    assert (january.first, january.lost_total, january.left) == (date(2027, 1, 1), 100, -100)
    assert [cents for _, cents in december.lost] == [400, 200]
    assert (december.general_total, december.lost_total, december.left) == (1000, 600, -1600)


@pytest.mark.parametrize("cents", [None, 0])
def test_part_that_cost_nothing_is_no_loss(db, cents):
    move_on(db, new_part(db, "in_stock", None, cents), throw_away)
    assert all_months(db) == []


def test_cancelled_order_costs_what_was_lost(db):
    [dell] = laptops(db, "Dell")
    back, lost, alone = bought(db, dell), bought(db, dell), bought(db)
    move_on(db, back, cancel_order, None)
    move_on(db, lost, cancel_order, price(1000))
    move_on(db, alone, cancel_order, price(300))
    assert lines_of(dell)[1:] == [("Battery, thrown away", 1000)] and sums_of(dell).cost == 4500
    [month] = all_months(db)
    assert month.lost == ((alone, 300),) and stock(db) == ([], 0)


# The For parts pile


def test_paid_off(db):
    [acer] = laptops(db, "Old Acer")
    move_to_for_parts(db, acer.id)
    ssd, ram = stocked(db, acer, 2500), stocked(db, acer, 1500)
    assert pile(db) == [PileRow(acer, 3500, (ssd, ram), 0, None)]
    assert stock(db) == ([ssd, ram], 4000)
    assert pile_left(pile(db)) == 0


def test_what_is_left_can_be_sold(db):
    acer, probook = laptops(db, "Old Acer", "HP ProBook")
    for device in acer, probook:
        move_to_for_parts(db, device.id)
    stocked(db, acer, 2500), stocked(db, acer, 1500), stocked(db, probook, 1800)
    assert pile_left(pile(db)) == 1700
    sell_one(db, acer, 800, DAY)
    [month] = all_months(db)
    assert month.sold == ((acer, 1300),) and numbers(db).profit == 1300
    first, second = pile(db)
    assert (first.device, first.left, first.sold_for) == (probook, 1700, None)
    assert (second.device, second.cost, second.sold_for) == (acer, 3500, 800)
    assert pile_left([first, second]) == 1700


def test_sold_from_the_pile_with_something_left(db):
    [acer] = laptops(db, "Old Acer")
    move_to_for_parts(db, acer.id)
    stocked(db, acer, 1000)
    sell_one(db, acer, 0, DAY)
    [row] = pile(db)
    assert (row.left, row.sold_for, pile_left([row])) == (2500, 0, 0)
    assert numbers(db).profit == -2500


def test_pile_without_a_price(db):
    phone = add_single(db)
    move_to_for_parts(db, phone.id)
    stocked(db, phone, 1500)
    [row] = pile(db)
    assert row.left is None and pile_left([row]) == 0


def test_part_put_back_is_not_taken_out(db):
    acer, dell = laptops(db, "Old Acer", "Dell")
    ssd, ram = stocked(db, acer, 1500), stocked(db, acer, 1000)
    put(db, ssd, acer)
    move_to_for_parts(db, acer.id)
    assert pile(db) == [PileRow(acer, 3500, (ram,), 2500, None)]
    move_on(db, ram, throw_away)
    assert pile(db) == [PileRow(acer, 3500, (), 3500, None)]
    take(db, ssd, 700, to=dell)
    assert pile(db) == [PileRow(acer, 3500, (ssd,), 2800, None)]


def test_pile_counts_what_was_put_in(db):
    [acer] = laptops(db, "Old Acer")
    screen = bought(db, acer, 4000, "arrived", "Screen")
    put(db, screen, acer)
    spend(db, 500, device_id=acer.id)
    move_to_for_parts(db, acer.id)
    assert pile(db) == [PileRow(acer, 8000, (), 8000, None)]
    take(db, screen, 3000)
    assert pile(db) == [PileRow(acer, 8000, (screen,), 5000, None)]


def test_only_the_pile_is_in_the_pile(db):
    dell, acer = laptops(db, "Dell", "Old Acer")
    stocked(db, dell)
    assert pile(db) == []
    move_to_for_parts(db, acer.id)
    assert pile(db) == [PileRow(acer, 3500, (), 3500, None)]


def test_cost_left_is_in_no_other_number(db):
    lot = example(db)
    acer = find(lot, "Acer")
    sell(db, lot, {"Dell": 12000})
    without = four_numbers([device for device in lot.devices if device is not acer], "EUR", DAY)
    before = all_months(db), lot_sums(lot, "EUR")
    move_to_for_parts(db, acer.id)
    assert pile_left(pile(db)) == 3500
    assert numbers(db) == without and (without.tied_up, without.unsold, without.profit) == (7000, 2, 8500)
    assert (all_months(db), lot_sums(lot, "EUR")) == before


# Sold parts and stock


def test_sold_part(db):
    [acer] = laptops(db, "Old Acer")
    ssd = stocked(db, acer)
    sell_ssd(db, ssd)
    [month] = all_months(db)
    assert (month.first, month.parts, month.sold) == (DECEMBER, ((ssd, 1000),), ())
    assert (month.profit, month.left) == (1000, 1000)
    n = numbers(db)
    assert (n.profit, n.sold_parts, n.sold, n.stock, n.tied_up) == (1000, 1, 0, 0, 2000)
    move_on(db, ssd, undo_part_sale)
    n = numbers(db)
    assert all_months(db) == [] and (n.profit, n.sold_parts, n.stock, n.tied_up) == (0, 0, 1500, 3500)


def test_sold_part_counts_in_the_month_of_its_sale(db):
    first, second, third = (bought(db, None, 1000, "in_stock") for _ in range(3))
    sell_ssd(db, first, 1500, date(2026, 12, 31))
    sell_ssd(db, second, 700, date(2027, 1, 1))
    sell_ssd(db, third, 1000, date(2026, 12, 30))
    january, december = all_months(db)
    assert (january.parts, january.profit, january.left) == (((second, -300),), -300, -300)
    assert (december.parts, december.profit) == (((first, 500), (third, 0)), 500)
    for day, profit, sold in (DAY, 500, 2), (date(2027, 1, 31), -300, 1), (date(2027, 12, 31), 0, 0):
        n = numbers(db, today=day)
        assert (n.profit, n.sold_parts) == (profit, sold)


def test_every_part_of_a_sale_has_its_own_rate(db):
    [acer] = laptops(db, "Old Acer")
    ssd = stocked(db, acer)
    move_on(db, ssd, sell_part, price(2500, rate=62_000_000))
    [month] = all_months(db, "MKD")
    assert month.parts == ((ssd, 155000 - 92250),)


def test_months_with_everything(db):
    [dell] = laptops(db, "Dell")
    sell_one(db, dell, 12000)
    sell_ssd(db, bought(db, None, 1000, "in_stock"), 1500)
    move_on(db, bought(db, None, 200, "in_stock"), throw_away)
    spend(db, 700)
    [month] = all_months(db)
    assert (month.profit, month.general_total, month.lost_total, month.left) == (9000, 700, 200, 8100)


def test_undone_sale_puts_every_sum_back(db):
    lot = example(db)
    acer, dell = find(lot, "Acer"), find(lot, "Dell")
    ssd, ram = inside(db, acer), bought(db, None, 2000, "in_stock", "RAM")
    take(db, ssd, 1500)
    sell(db, lot, {"Dell": 12000})

    def every_sum():
        parts, devices = every_part(db), every_device(db)
        return (
            numbers(db), all_months(db), lot_sums(lot, "EUR"), stock(db), device_sums(devices, "EUR"),
            [without_part(part, "EUR") for part in parts], [part_values(part, "EUR") for part in parts],
        )

    before = every_sum()
    for part, worth in ((ssd, 1500), (ram, 2000)):
        move_on(db, part, sell_part, price(123_456, "MKD"))
        assert part_sold_for(part, "EUR") == 2007 and part_profit(part, "EUR") == 2007 - worth
        assert every_sum() != before
        move_on(db, part, undo_part_sale)
        assert every_sum() == before
    assert sums_of(dell).profit == 8500


def test_changed_sale_is_in_one_month_only(db):
    ram = bought(db, None, 2000, "in_stock", "RAM")
    for cents, day in ((2500, DAY), (3000, DAY), (3000, date(2026, 11, 30)), (4000, date(2027, 1, 1))):
        move_on(db, ram, sell_part, price(cents), day=day)
        [month] = all_months(db)
        assert (month.first, month.parts, month.profit) == (day.replace(day=1), ((ram, cents - 2000),), cents - 2000)
        assert numbers(db, today=day).profit == cents - 2000 and numbers(db, today=date(2026, 10, 1)).profit == 0


def test_tied_up_in_devices(db):
    [dell] = laptops(db, "Dell")
    bought(db, None, 2000, "in_stock")
    assert (numbers(db).tied_up, numbers(db).in_devices, numbers(db).stock) == (5500, 3500, 2000)
    take(db, inside(db, dell), 4000)
    assert (numbers(db).tied_up, numbers(db).in_devices, numbers(db).stock) == (5500, -500, 6000)


def test_stock_is_tied_up(db):
    [dell] = laptops(db, "Dell")
    kept = [bought(db, None, 100, "in_stock"), bought(db, None, 200, "ordered")]
    bought(db, None, 400, "to_order")
    sell_ssd(db, bought(db, None, 800, "in_stock"))
    move_on(db, bought(db, None, 1600, "in_stock"), throw_away)
    assert stock(db) == (kept, 300)
    kept.append(stocked(db, dell, 3200))
    assert stock(db) == (kept, 3500)
    n = numbers(db)
    assert (n.stock, n.tied_up, n.unsold) == (3500, 3500 + 300, 1)


def test_parts_of_a_kept_device(db):
    lot = example(db)
    dell = find(lot, "Dell")
    change_device(db, dell.id, {"status": "kept"})
    before = numbers(db), all_months(db)
    assert payback(lot) == (14000, 0, -14000)
    put(db, bought(db, dell, state="arrived"), dell)
    assert (numbers(db), all_months(db)) == before
    assert payback(lot) == (17500, 0, -17500)


def test_to_order_counts_every_device(db):
    dell, aspire = laptops(db, "Dell", "Aspire")
    change_device(db, aspire.id, {"status": "kept"})
    for device, cents in (dell, 100), (aspire, 200), (None, 400):
        bought(db, device, cents, "to_order")
    n = numbers(db)
    assert (n.to_order, n.planned, n.planned_unknown) == (3, 700, 0)
    assert (n.tied_up, n.stock) == (3500, 0)


def test_ordered_part_is_not_in_the_profit(db):
    [dell] = laptops(db, "Dell")
    bought(db, dell)
    sums = sums_of(dell)
    assert (sums.cost, sums.not_in_yet, sums.sale_cost) == (7000, 3500, 3500)
    sell_one(db, dell, 12000)
    sums = sums_of(dell)
    assert (sums.cost, sums.not_in_yet, sums.sale_cost, sums.profit) == (3500, 0, 3500, 8500)
    assert (numbers(db).stock, numbers(db).tied_up, numbers(db).profit) == (3500, 3500, 8500)


def test_what_is_not_in_yet(db):
    [dell] = laptops(db, "Dell")
    for state, cents in ("to_order", 100), ("ordered", 200), ("arrived", 400):
        bought(db, dell, cents, state)
    put(db, bought(db, dell, 800, "arrived"), dell)
    move_on(db, bought(db, dell, 1600, "arrived"), throw_away)
    sums = sums_of(dell)
    assert (sums.cost, sums.not_in_yet, sums.sale_cost) == (6500, 600, 5900)


def test_parts_worth_more_than_the_device(db):
    [acer] = laptops(db, "Old Acer")
    stocked(db, acer, 2500), stocked(db, acer, 1500)
    sums = sums_of(acer)
    assert (sums.cost, sums.break_even) == (-500, 0)
    assert (numbers(db).tied_up, numbers(db).stock, numbers(db).unsold) == (3500, 4000, 1)
    # The profit uses the real number, or 5 EUR would be gone.
    sell_one(db, acer, 1000)
    assert sums_of(acer).profit == 1500


def test_break_even_is_the_cost(db):
    [dell] = laptops(db, "Dell")
    bought(db, dell, 1000)
    assert sums_of(dell).break_even == sums_of(dell).cost == 4500


def test_bars_with_a_part_taken_out(db):
    [acer] = laptops(db, "Old Acer")
    spend(db, 1500, device_id=acer.id)
    stocked(db, acer, 4000)
    sums = sums_of(acer)
    assert sums.cost == 1000
    assert [sums.percent(line) for line in sums.lines] == [70, 30, 0]


def test_bars_of_a_free_device(db):
    acer = add_single(db, **price(0))
    stocked(db, acer, 4000)
    sums = sums_of(acer)
    assert [sums.percent(line) for line in sums.lines] == [0, 0]


# The payback of a lot


def lot_with_parts(lot, home="EUR"):
    sums = lot_sums(lot, home)
    return (sums.paid, sums.parts), (sums.got_back, sums.parts_back), (sums.profit, sums.sold, sums.sold_parts)


def test_payback_with_parts_from_outside(db):
    lot = example(db)
    dell = find(lot, "Dell")
    battery = bought(db, dell)
    assert lot_with_parts(lot) == ((17500, 3500), (0, 0), (0, 0, 0))
    move_on(db, battery, part_arrived)
    put(db, battery, dell)
    assert lot_with_parts(lot) == ((17500, 3500), (0, 0), (0, 0, 0))
    sums = lot_sums(lot, "EUR")
    assert (sums.price, sums.own_costs, sums.ahead) == (12000, 0, -17500)


def test_payback_with_a_part_out_of_another_device(db):
    lot = example(db)
    phone, tablet = laptops(db, "Outside", "Outside too")
    ssd = inside(db, phone)
    take(db, ssd, 1500, to=tablet)
    take(db, ssd, 1200, to=find(lot, "Dell"))
    assert lot_with_parts(lot) == ((15200, 1200), (0, 0), (0, 0, 0))


def test_payback_leaves_out_what_is_to_order(db):
    lot = example(db)
    bought(db, find(lot, "Dell"), state="to_order")
    assert payback(lot) == (14000, 0, -14000)


def test_payback_with_parts_to_the_outside(db):
    lot = example(db)
    [phone] = laptops(db, "Outside")
    take(db, inside(db, find(lot, "Acer")), 1500, to=phone)
    assert lot_with_parts(lot) == ((14000, 0), (1500, 1500), (0, 0, 0))


def test_payback_from_one_lot_to_another(db):
    first, second = example(db), example(db)
    ssd = stocked(db, find(first, "Acer"))
    assert payback(first) == (14000, 0, -14000)
    put(db, ssd, find(second, "Dell"))
    assert (payback(first), payback(second)) == ((14000, 1500, -12500), (15500, 0, -15500))
    take(db, ssd, 1200)
    sell_ssd(db, ssd, 2000)
    # The lot it came out of last has the sale.
    assert lot_with_parts(first) == ((14000, 0), (1500, 1500), (0, 0, 0))
    assert lot_with_parts(second) == ((15500, 1500), (2000, 2000), (800, 0, 1))


def test_payback_with_moves_inside_the_lot(db):
    lot = example(db)
    ssd = stocked(db, find(lot, "Acer"))
    put(db, ssd, find(lot, "Dell"))
    take(db, ssd, 1200, to=find(lot, "Aspire"))
    assert lot_with_parts(lot) == ((14000, 0), (0, 0), (0, 0, 0))
    assert sum(costs_of(lot)) == 14000


def test_payback_with_a_part_sold(db):
    lot = example(db)
    ssd = stocked(db, find(lot, "Acer"))
    assert lot_with_parts(lot) == ((14000, 0), (0, 0), (0, 0, 0))
    sell_ssd(db, ssd)
    assert lot_with_parts(lot) == ((14000, 0), (2500, 2500), (1000, 0, 1))
    sell(db, lot, {"Dell": 12000})
    assert lot_with_parts(lot) == ((14000, 0), (14500, 2500), (9500, 1, 1))


def test_payback_of_a_part_that_left_and_came_back(db):
    lot = example(db)
    [phone] = laptops(db, "Outside")
    ssd = inside(db, find(lot, "Acer"))
    take(db, ssd, 1500, to=phone)
    take(db, ssd, 1200, to=find(lot, "Dell"))
    assert lot_with_parts(lot) == ((15200, 1200), (1500, 1500), (0, 0, 0))


def test_payback_of_a_thrown_away_part(db):
    lot = example(db)
    move_on(db, stocked(db, find(lot, "Acer")), throw_away)
    assert payback(lot) == (14000, 0, -14000)


def test_part_sold_from_outside_is_not_in_the_lot(db):
    lot = example(db)
    sell_ssd(db, bought(db, None, 1000, "in_stock"))
    assert lot_with_parts(lot) == ((14000, 0), (0, 0), (0, 0, 0))


# Everything together


class History:
    """A made-up history with two lots, single devices and parts, each amount in a currency of its own."""

    def __init__(self, db, pick):
        self.db, self.pick = db, pick
        self.home = pick.choice(CURRENCIES)
        self.lots = []
        for _ in range(2):
            count, total, money = pick.randint(1, 3), pick.choice([None, self.amount()]), self.price()
            shares = [LotDevice(None, None if total else self.amount(), model="Made up") for _ in range(count)]
            if total:
                shares = [LotDevice(None, cents, model="Made up") for cents in self.split(total, count)]
            self.lots.append(add(
                db, devices=shares, total_cents=total, currency=money["currency"], rate=money["rate"],
            ))
        singles = [add_single(db, **self.price()) for _ in range(pick.randint(1, 2))]
        self.devices = [device for lot in self.lots for device in lot.devices] + singles
        for _ in range(pick.randint(0, 4)):
            owner = pick.choice([{"lot_id": pick.choice(self.lots).id}, {"device_id": pick.choice(self.devices).id}])
            money = self.price()
            spend(db, money["price_cents"], **owner, currency=money["currency"], rate=money["rate"])
        self.parts = [self.new_part() for _ in range(pick.randint(1, 3))]

    def amount(self):
        return self.pick.randint(1, 10 ** self.pick.randint(1, 7))

    def split(self, total, count):
        edges = sorted(self.pick.randint(0, total) for _ in range(count - 1))
        return [end - start for start, end in zip([0, *edges], [*edges, total])]

    def price(self):
        return price(self.amount(), self.pick.choice(CURRENCIES), self.pick.randint(500_000, 90_000_000))

    def new_part(self):
        state = self.pick.choice(["to_order", "ordered", "arrived", "in_stock", "installed", "installed"])
        device = self.pick.choice(self.devices)
        if state == "in_stock" or (state in ("to_order", "ordered") and self.pick.random() < 0.3):
            device = None
        return new_part(self.db, state, device, **({} if state == "installed" else self.price()))

    def step(self):
        try:
            if self.pick.random() < 0.2:
                self.device_step(self.pick.choice(self.devices))
            else:
                self.part_step(self.pick.choice(self.parts))
        except (PartDoesNotFit, SaleDoesNotFit):
            pass  # Not possible from there, so nothing has changed.

    def device_step(self, device):
        if device.sold_on is not None:
            undo_sale(self.db, device.id, "testing")
        elif self.pick.random() < 0.3:
            move_to_for_parts(self.db, device.id)
        else:
            money = self.price()
            sell_one(self.db, device, money["price_cents"], DAY, money["currency"], money["rate"])

    def part_step(self, part):
        db, seen = self.db, part_state(part)
        device_id = self.pick.choice(self.devices).id

        def cancel():
            lost = price(self.pick.randint(1, part.price_cents), part.currency, part.rate)
            cancel_order(db, part.id, self.pick.choice([None, lost]), DAY, seen)

        def arrive():
            part_arrived(db, part.id, DAY, seen)

        def put_it_in():
            put_in(db, part.id, device_id, DAY, seen)

        def take_it_out():
            to = self.pick.choice([None, device_id])
            take_out(db, part.id, self.price(), DAY, seen, None if to == part.device_id else to)

        def sell_it():
            sell_part(db, part.id, self.price(), DAY, seen)

        def throw_it_away():
            throw_away(db, part.id, DAY, seen)

        possible = {
            "to_order": [lambda: order_part(db, part.id, self.price(), DAY, seen)],
            "ordered": [arrive, arrive, cancel],
            "arrived": [put_it_in, put_it_in, put_it_in, throw_it_away, cancel],
            "in_stock": [put_it_in, put_it_in, put_it_in, put_it_in, sell_it, throw_it_away],
            "installed": [take_it_out] * 6 + [throw_it_away],
            "sold": [lambda: undo_part_sale(db, part.id, DAY, seen)],
            "thrown_away": [lambda: None],
        }
        self.pick.choice(possible[part.state])()

    def really_paid(self):
        """Everything that was paid, worked out from the saved amounts and not with sums.py."""
        total = 0
        for lot in self.lots:
            price = sum(device.price_cents or 0 for device in lot.devices)
            total += to_home(price, lot.currency, lot.rate, self.home)
        paid = [(device.price_cents, device.currency, device.rate) for device in self.devices if not device.lot]
        for owner in (*self.lots, *self.devices):
            paid += [(cost.amount_cents, cost.currency, cost.rate) for cost in owner.costs]
        paid += [
            (part.price_cents, part.currency, part.rate)
            for part in self.parts if part.price_cents is not None and part.state != "to_order"
        ]
        return total + sum(to_home(*amount, self.home) for amount in paid)


def test_no_money_twice_and_none_gone(db):
    pick = random.Random(5)
    states, longest, crossed = set(), 0, [0, 0]
    for _ in range(200):
        history = History(db, pick)
        for _ in range(pick.randint(0, 12)):
            history.step()
        home, devices, parts = history.home, history.devices, history.parts
        sums = device_sums(devices, home)
        now = {part.id: part_values(part, home)[-1] for part in parts}
        in_stock = sum(cents for _, cents in stock_of(parts, home))
        sold_parts = sum(now[part.id] for part in parts if part.state == "sold")
        lost = sum(month.lost_total for month in months(devices, [], home, parts))
        costs = sum(own.cost for own in sums.values())
        assert costs + in_stock + sold_parts + lost == history.really_paid()
        for lot in history.lots:
            of_lot = lot_sums(lot, home)
            unsold = sum(sums[device.id].cost for device in lot.devices if device.sold_on is None)
            waiting = sum(
                now[part.id] for part in parts
                if part.state == "in_stock" and part.moves and part.moves[-1].device.lot is lot
            )
            assert of_lot.ahead == of_lot.profit - unsold - waiting
            crossed = [crossed[0] + (of_lot.parts > 0), crossed[1] + (of_lot.parts_back > 0)]
        n = four_numbers(devices, home, DAY, parts)
        assert n.profit == sum(month.profit for month in months(devices, [], home, parts))
        assert n.tied_up == in_stock + sum(sums[device.id].cost for device in devices if is_unsold(device))
        states |= {part.state for part in parts}
        longest = max([longest, *(len(part.moves) for part in parts)])
    # Otherwise the histories would prove less than they seem to.
    assert states == set(PART_STATES) and longest >= 5 and min(crossed) >= 20


# Reading


def test_every_device_fills_the_lists(db):
    lot = example(db)
    acer, dell = find(lot, "Acer"), find(lot, "Dell")
    ssd, ram = inside(db, acer), inside(db, acer, "RAM")
    battery, loose = bought(db, dell), bought(db, None, 100, "in_stock")
    take(db, ram, 1000, to=dell)
    take(db, ssd, 1500, to=dell)
    take(db, ram, 800)

    def lists():
        return [
            [lot.devices, dell.parts, dell.taken_out, acer.parts, acer.taken_out],
            [part.moves for part in (ssd, ram, battery, loose)],
        ]

    # Read again one by one, as every other page does.
    db.expire_all()
    one_by_one = lists()
    assert [len(rows) for rows in one_by_one[0]] == [4, 2, 1, 0, 2]
    db.expire_all()
    parts = every_part(db)
    devices = every_device(db, parts)
    asked = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *args: asked.append(args[2]))
    assert lists() == one_by_one and asked == []
    assert parts == [ssd, ram, battery, loose]
    assert devices == list(reversed(lot.devices))
    # Sold parts and moves lead to their devices without another read too.
    assert [move.part for move in acer.taken_out] == [ram, ssd] and dell.parts[0].device is dell
    assert asked == []


def test_every_device_reads_the_parts_itself(db):
    [acer] = laptops(db, "Old Acer")
    stocked(db, acer)
    [device] = every_device(db)
    asked = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda *args: asked.append(args[2]))
    assert sums_of(device).cost == 2000 and asked == []


def test_every_part_is_one_read(app, owner):
    euros = {"currency": "EUR", "rate": 1_000_000}
    with app.app_context():
        db = get_db()
        db.add_all(
            Lot(
                form_key=f"lot-{lot}", name=f"Lot {lot}", bought_on=today(), total_cents=10000, **euros,
                devices=[
                    Device(
                        form_key=f"device-{lot}-{row}", number=f"{lot}-{row}", got_on=today(), status="testing",
                        type="laptop", model=f"Laptop {lot}-{row}", price_cents=1000,
                    )
                    for row in range(10)
                ],
            )
            for lot in range(20)
        )
        db.commit()
        ids = db.scalars(select(Device.id).order_by(Device.id)).all()
        for row in range(300):
            here, there = ids[row % 200], ids[(row + 7) % 200]
            state, device_id = [("installed", here), ("in_stock", None), ("to_order", here), ("sold", None)][row % 4]
            moves = [there, here, there][: 0 if state == "to_order" else row % 4 + 1]
            sale = {"sold_cents": 900, "sold_currency": "EUR", "sold_rate": 1_000_000} if state == "sold" else {}
            db.add(Part(
                form_key=secrets.token_hex(8), name=f"Part {row}", kind="other", state=state, state_on=today(),
                device_id=device_id, price_cents=500, **euros, **sale,
                moves=[PartMove(device_id=move, price_cents=300, taken_on=today(), **euros) for move in moves],
            ))
        db.commit()
        engine = db.get_bind()
    assert count_devices(app) == 200
    asked = []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    for address in "/", "/money":
        asked.clear()
        page = owner.get(address)
        assert page.status_code == 200 and "Laptop 19-9" in page.text
        assert len(asked) <= 8, asked


@pytest.mark.parametrize("with_parts", [False, True])
def test_lot_page_does_not_read_every_device_on_its_own(app, owner, with_parts):
    with app.app_context():
        db = get_db()
        lots = [add(db, *[1000] * count, total_cents=1000 * count) for count in (3, 30)]
        for device in [device for lot in lots for device in lot.devices] if with_parts else []:
            before, after = laptops(db, "Before", "After")
            take(db, inside(db, before), 500, to=device)
            take(db, inside(db, device, "RAM"), 300, to=after)
            stocked(db, device, 200)
        addresses = [f"/lots/{lot.id}" for lot in lots]
        engine = db.get_bind()
    asked, reads = [], []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    for address in addresses:
        asked.clear()
        assert owner.get(address).status_code == 200
        reads.append(len(asked))
    assert reads[0] == reads[1] <= 11, reads


# The pages


def test_totals_of_the_pages_count_parts(app, owner, monkeypatch):
    monkeypatch.setattr("refurblog.pages.today", lambda: DAY)
    monkeypatch.setattr("refurblog.money_page.today", lambda: DAY)
    with app.app_context():
        db = get_db()
        [acer] = laptops(db, "Old Acer")
        stocked(db, acer, 1100)
        sell_ssd(db, stocked(db, acer, 300), 742)
        bought(db, None, 5000, "to_order")
    home, money = owner.get("/").text, owner.get("/money").text
    # 21 in the Acer and 11 in stock, 4.42 of profit.
    assert "32 EUR" in home and "+4.42 EUR" in home and "1 part<" in home
    assert "32 EUR" in money and "December 2026" in money and "+4.42 EUR" in money


# The lists of the Parts page, and what a deleted part changes


def test_part_list_has_the_worth_of_every_part(db):
    acer, dell = laptops(db, "Acer", "Dell")
    ssd = stocked(db, acer)
    ram = bought(db, cents=2000, state="in_stock", name="RAM")
    battery, screen, free = (
        bought(db, dell, cents, "to_order", name) for name, cents in (("Battery", 3500), ("Screen", None), ("Fan", 0))
    )
    in_stock = part_list(every_part(db), ("in_stock",), "EUR")
    assert (in_stock.rows, in_stock.total, in_stock.without_price) == (((ssd, 1500), (ram, 2000)), 3500, 0)
    planned = part_list(every_part(db), ("to_order",), "EUR")
    assert planned.rows == ((battery, 3500), (screen, None), (free, 0))
    assert (planned.total, planned.without_price) == (3500, 1)
    assert part_list(every_part(db), ("to_order", "in_stock"), "MKD").total == 2 * 215250
    nothing = part_list([], ("to_order",), "EUR")
    assert (nothing.rows, nothing.total, nothing.without_price) == ((), 0, 0)


def test_what_a_deleted_part_changes(db):
    a, b, c = laptops(db, "A", "B", "C")
    ssd = inside(db, a)
    assert without_part(ssd, "EUR") == []
    take(db, ssd, 1500)
    assert without_part(ssd, "EUR") == [(a, 1500)]
    put(db, ssd, b)
    assert without_part(ssd, "EUR") == [(b, -1500), (a, 1500)]
    take(db, ssd, 1200, to=c)
    assert without_part(ssd, "EUR") == [(c, -1200), (b, -300), (a, 1500)]
    # Back where it started, only the difference is left.
    take(db, ssd, 1000, to=a)
    assert without_part(ssd, "EUR") == [(a, 500), (c, -200), (b, -300)]
    battery = bought(db, b, 3500, "to_order")
    assert without_part(battery, "EUR") == []


def test_deleting_changes_exactly_what_the_page_said(db):
    a, b, c = laptops(db, "A", "B", "C")
    others = [bought(db, a), inside(db, b), stocked(db, c, 700)]
    ssd = inside(db, a)
    take(db, ssd, 1500, to=b)
    take(db, ssd, 1200)
    move_on(db, ssd, throw_away)
    said = dict(without_part(ssd, "MKD"))
    before = {device: device_sums([device], "MKD")[device.id].cost for device in (a, b, c)}
    delete_part(db, ssd.id)
    after = {device: device_sums([device], "MKD")[device.id].cost for device in (a, b, c)}
    assert {device: after[device] - before[device] for device in (a, b, c)} == {a: 92250, b: -92250, c: 0}
    assert said == {a: 92250, b: -92250} and len(others) == 3
