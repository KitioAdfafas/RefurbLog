import random
import secrets
from datetime import date

import pytest
from sqlalchemy import select, text
from test_cost_store import spend
from test_lot_store import add, add_single

from refurblog.device_store import change_device
from refurblog.lot_store import LotDevice, delete_lot
from refurblog.models import CURRENCIES, Cost, Device, Lot
from refurblog.money import split_evenly, to_home
from refurblog.sale_store import sell_device, set_expected, undo_sale
from refurblog.sums import device_sums, four_numbers, is_unsold, lot_sums, months

TODAY = date(2026, 12, 25)
MODELS = ('Dell 14"', 'Aspire 3 17"', "Latitude E5430", "Old Acer")
PRICE = {"price_cents": 3500, "currency": "EUR", "rate": 61_500_000}


def example(db):
    """The lot of 4 laptops for 120 EUR and 20 EUR shipping."""
    lot = add(db, devices=[LotDevice(None, 3000, model=model) for model in MODELS])
    spend(db, 2000, lot_id=lot.id)
    return lot


def find(lot, name):
    [device] = [device for device in lot.devices if name in device.model]
    return device


def sell(db, lot, prices, day=TODAY, currency="EUR", rate=61_500_000):
    for name, cents in prices.items():
        sell_one(db, find(lot, name), cents, day, currency, rate)


def sell_one(db, device, cents, day=TODAY, currency="EUR", rate=61_500_000):
    sale = {"sold_cents": cents, "sold_currency": currency, "sold_rate": rate, "sold_on": day}
    assert sell_device(db, device.id, sale)


def expect(db, device, cents, currency="EUR", rate=61_500_000):
    values = {"expected_cents": cents, "expected_currency": currency, "expected_rate": rate}
    assert set_expected(db, device.id, values)


def sums_of(device, home="EUR"):
    return device_sums([device], home)[device.id]


def costs_of(lot, home="EUR"):
    sums = device_sums(lot.devices, home)
    return [sums[device.id].cost for device in lot.devices]


def profits_of(lot, home="EUR"):
    sums = device_sums(lot.devices, home)
    return [sums[device.id].profit for device in lot.devices]


def payback(lot, home="EUR"):
    sums = lot_sums(lot, home)
    return sums.paid, sums.got_back, sums.ahead


def all_devices(db):
    return db.scalars(select(Device).order_by(Device.id.desc())).all()


def numbers(db, home="EUR", today=TODAY):
    return four_numbers(all_devices(db), home, today)


def all_months(db, home="EUR"):
    general = db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None))).all()
    return months(all_devices(db), general, home)


def lines_of(device, home="EUR"):
    return [(line.label, line.cents) for line in sums_of(device, home).lines]


# The example


def test_example_lot(db):
    lot = example(db)
    assert costs_of(lot) == [3500, 3500, 3500, 3500]
    sell(db, lot, {"Dell": 12000, "Aspire": 10000, "Latitude": 7000})
    assert profits_of(lot) == [8500, 6500, 3500, None]
    assert (lot_sums(lot, "EUR").profit, lot_sums(lot, "EUR").sold) == (18500, 3)
    n = numbers(db)
    assert (n.tied_up, n.unsold, n.profit, n.sold) == (3500, 1, 18500, 3)


def test_payback_of_the_example(db):
    lot = example(db)
    assert payback(lot) == (14000, 0, -14000)
    sell(db, lot, {"Dell": 12000})
    assert payback(lot) == (14000, 12000, -2000)
    sell(db, lot, {"Aspire": 10000, "Latitude": 7000})
    assert payback(lot) == (14000, 29000, 15000)


def test_general_costs_stay_out_of_profit(db):
    lot = example(db)
    sell(db, lot, {"Dell": 12000, "Aspire": 10000, "Latitude": 7000})
    spend(db, 2000, kind="supplies")
    [month] = all_months(db)
    assert (month.profit, month.general_total, month.left) == (18500, 2000, 16500)
    assert numbers(db).profit == 18500 and costs_of(lot) == [3500] * 4


# The lines of a cost


def test_lines_of_a_device_in_a_lot(db):
    lot = example(db)
    dell = find(lot, "Dell")
    spend(db, 500, device_id=dell.id, kind="fees")
    assert lines_of(dell) == [("Share of the lot", 3000), ("Shipping, share", 500), ("Fees", 500)]
    assert [line.cost for line in sums_of(dell).lines] == [None, *lot.costs, *dell.costs]
    assert costs_of(lot) == [4000, 3500, 3500, 3500]


def test_lines_of_a_single_device(db):
    device = add_single(db, **PRICE)
    spend(db, 200, device_id=device.id, kind="other", currency="USD", rate=50_000_000)
    assert lines_of(device, "MKD") == [("Price", 215250), ("Other", 10000)]


def test_lot_with_a_price_per_device(db):
    lot = add(db, 3000, None, total_cents=None)
    spend(db, 1000, lot_id=lot.id)
    assert lines_of(lot.devices[0]) == [("Price", 3000), ("Shipping, share", 500)]
    assert lines_of(lot.devices[1]) == [("Shipping, share", 500)]
    assert payback(lot) == (4000, 0, -4000)


def test_costs_of_a_lot_come_by_date(db):
    lot = add(db, 0, 0, total_cents=0)
    spend(db, 600, lot_id=lot.id, kind="customs", spent_on=date(2026, 12, 26))
    spend(db, 400, lot_id=lot.id, kind="fuel", spent_on=date(2026, 12, 24))
    # A free device still has the line of its price.
    assert lines_of(lot.devices[0]) == [("Share of the lot", 0), ("Fuel, share", 200), ("Customs, share", 300)]


# Rounding


def test_uneven_cents_go_to_the_last_device(db):
    lot = add(db, 3333, 3333, 3334, total_cents=10000)
    spend(db, 1000, lot_id=lot.id)
    assert costs_of(lot) == [3666, 3666, 3668]


def test_every_lot_cost_is_split_on_its_own(db):
    lot = add(db, 0, 0, 0, total_cents=0)
    spend(db, 1, lot_id=lot.id)
    spend(db, 1, lot_id=lot.id)
    assert costs_of(lot) == [0, 0, 2]


def test_mixed_currencies(db):
    lot = add(db)
    spend(db, 2000, lot_id=lot.id, currency="USD", rate=56_900_000)
    assert costs_of(lot, "MKD") == [212950] * 4
    sell(db, lot, {"Laptop 1": 700000}, currency="MKD", rate=1_000_000)
    assert profits_of(lot, "MKD") == [487050, None, None, None]


def test_shares_of_a_lot_cost_add_up_in_the_home_currency(db):
    lot = add(db, 0, 0, 0, total_cents=0)
    spend(db, 1000, lot_id=lot.id)
    assert costs_of(lot, "MKD") == [20480, 20479, 20541]


def test_price_shares_add_up_in_the_home_currency(db):
    lot = add(db, 3333, 3333, 3334, total_cents=10000)
    assert costs_of(lot, "MKD") == [204980, 204979, 205041]


def test_every_amount_has_its_own_rate(db):
    device = add_single(db, **PRICE)
    spend(db, 1000, device_id=device.id, rate=61_000_000)
    sell_one(db, device, 12000, rate=62_000_000)
    sums = sums_of(device, "MKD")
    assert (sums.cost, sums.sold_for, sums.profit) == (276250, 744000, 467750)


def test_old_profit_ignores_a_new_rate(db):
    old, new = add_single(db, **PRICE), add_single(db, **PRICE | {"rate": 62_000_000})
    sell_one(db, old, 12000)
    before = sums_of(old, "MKD")
    assert before.profit == 522750
    sell_one(db, new, 12000, rate=62_000_000)
    assert sums_of(old, "MKD") == before
    assert sums_of(new, "MKD").profit == 527000


def test_paid_is_always_the_sum_of_the_costs(db):
    pick = random.Random(4)

    def amount():
        return pick.randint(1, 10 ** pick.randint(1, 7))

    def money():
        return {"currency": pick.choice(CURRENCIES), "rate": pick.randint(500_000, 90_000_000)}

    def cost():
        return Cost(
            form_key=secrets.token_hex(8), kind="other", amount_cents=amount(), spent_on=TODAY, **money()
        )

    lots = []
    for _ in range(200):
        count, total = pick.randint(1, 12), pick.choice([None, 0, amount()])
        shares = [pick.choice([None, amount()]) for _ in range(count)] if total is None else split_evenly(total, count)
        lots.append(Lot(
            form_key=secrets.token_hex(8), name="Made up", bought_on=TODAY, total_cents=total, **money(),
            costs=[cost() for _ in range(pick.randint(0, 3))],
            devices=[
                Device(
                    form_key=secrets.token_hex(8), type="laptop", model="Made up", status="bought", price_cents=share,
                    costs=[cost() for _ in range(pick.choice([0, 0, 1, 2]))],
                )
                for share in shares
            ],
        ))
    db.add_all(lots)
    db.commit()

    for lot in lots:
        home = pick.choice(CURRENCIES)
        price = sum(device.price_cents or 0 for device in lot.devices)
        spent = [*lot.costs, *(cost for device in lot.devices for cost in device.costs)]
        really_paid = to_home(price, lot.currency, lot.rate, home) + sum(
            to_home(cost.amount_cents, cost.currency, cost.rate, home) for cost in spent
        )
        assert lot_sums(lot, home).paid == really_paid == sum(costs_of(lot, home))
        assert min(costs_of(lot, home)) >= 0


def test_deleting_a_lot_keeps_every_cost(db):
    lot = add(db, 3333, 3333, 3334, total_cents=10000)
    spend(db, 1000, lot_id=lot.id)
    spend(db, 1, lot_id=lot.id)
    devices = list(lot.devices)
    sell_one(db, devices[2], 5000)
    delete_lot(db, lot.id)
    sums = device_sums(devices, "EUR")
    assert [sums[device.id].cost for device in devices] == [3666, 3666, 3669]
    assert sums[devices[2].id].profit == 1331


# Sales and months


def test_sale_at_a_loss(db):
    device = add_single(db, **PRICE)
    sell_one(db, device, 2000)
    assert sums_of(device).profit == -1500
    [month] = all_months(db)
    assert (month.profit, month.left, numbers(db).profit) == (-1500, -1500, -1500)


def test_device_of_a_lot_given_away(db):
    lot = example(db)
    sell(db, lot, {"Dell": 0, "Aspire": 10000})
    sums = lot_sums(lot, "EUR")
    assert (sums.sold, sums.got_back, sums.profit) == (2, 10000, 3000)


def test_undone_sale_leaves_the_profit(db):
    lot = example(db)
    sell(db, lot, {"Dell": 12000})
    undo_sale(db, find(lot, "Dell").id, "testing")
    n = numbers(db)
    assert (n.unsold, n.tied_up, n.profit, n.sold) == (4, 14000, 0, 0)
    assert all_months(db) == [] and payback(lot) == (14000, 0, -14000)


def test_month_of_the_sale_date(db):
    first, second = add_single(db, **PRICE), add_single(db, **PRICE)
    sell_one(db, first, 4500, date(2026, 12, 31))
    sell_one(db, second, 5500, date(2027, 1, 1))
    january, december = all_months(db)
    assert (january.first, january.sold) == (date(2027, 1, 1), ((second, 2000),))
    assert (december.first, december.sold) == (date(2026, 12, 1), ((first, 1000),))
    for today, profit in (date(2026, 12, 31), 1000), (date(2027, 1, 31), 2000), (date(2027, 12, 31), 0):
        n = numbers(db, today=today)
        assert (n.profit, n.sold) == (profit, 1 if profit else 0)


def test_newest_comes_first_inside_a_month(db):
    devices = [add_single(db, **PRICE) for _ in range(3)]
    for device, day in zip(devices, (25, 26, 25)):
        sell_one(db, device, 3500, date(2026, 12, day))
        spend(db, day, spent_on=date(2026, 12, day), note=device.number)
    [month] = all_months(db)
    assert [device for device, _ in month.sold] == [devices[1], devices[0], devices[2]]
    assert [cost.note for cost, _ in month.general] == [devices[n].number for n in (1, 0, 2)]


def test_late_cost_changes_the_month_of_the_sale(db):
    device = add_single(db, **PRICE)
    sell_one(db, device, 12000)
    spend(db, 500, device_id=device.id, kind="fees", spent_on=date(2027, 1, 5))
    [month] = all_months(db)
    assert (month.first, month.profit) == (date(2026, 12, 1), 8000)


def test_month_with_only_general_costs(db):
    spend(db, 2000, kind="supplies", spent_on=date(2026, 11, 30))
    [month] = all_months(db)
    assert (month.first, month.profit, month.general_total, month.left) == (date(2026, 11, 1), 0, 2000, -2000)


def test_general_cost_in_another_currency(db):
    cost_id = spend(db, 1000, kind="supplies")
    [month] = all_months(db, "MKD")
    assert month.general == ((db.get(Cost, cost_id), 61500),) and month.general_total == 61500


# What counts where


def test_reserved_and_kept(db):
    lot = example(db)
    sell(db, lot, {"Dell": 12000})
    change_device(db, find(lot, "Aspire").id, {"status": "reserved"})
    change_device(db, find(lot, "Latitude").id, {"status": "kept"})
    n = numbers(db)
    assert (n.unsold, n.tied_up, n.profit) == (2, 7000, 8500)
    assert payback(lot) == (14000, 12000, -2000)


def test_for_parts_is_in_none_of_the_four_numbers(db):
    device = add_single(db, **PRICE)
    db.execute(text("UPDATE devices SET status = 'for_parts'"))
    db.commit()
    n = numbers(db)
    assert not is_unsold(device)
    assert (n.unsold, n.ready, n.without_price, n.tied_up, n.profit, n.sold) == (0, 0, 0, 0, 0, 0)


def test_sold_device_in_the_for_parts_pile_counts_as_sold(db):
    device = add_single(db, **PRICE)
    sell_one(db, device, 4000)
    db.execute(text("UPDATE devices SET status = 'for_parts'"))
    db.commit()
    n = numbers(db)
    assert (n.unsold, n.profit, n.sold) == (0, 500, 1) and all_months(db)[0].profit == 500


@pytest.mark.parametrize(("status", "unsold", "ready"), [
    ("arrived", 1, 0), ("testing", 1, 0), ("waiting", 1, 0),
    ("ready", 1, 1), ("listed", 1, 1), ("reserved", 1, 0), ("kept", 0, 0),
])
def test_ready_counts_ready_and_listed(db, status, unsold, ready):
    add_single(db, **PRICE | {"status": status})
    assert (numbers(db).unsold, numbers(db).ready) == (unsold, ready)


def test_device_on_the_way_is_unsold(db):
    add_single(db, **PRICE | {"status": "on_the_way"})
    assert (numbers(db).unsold, numbers(db).tied_up) == (1, 3500)


# The expected price


def test_expected_profit(db):
    lot = example(db)
    before = numbers(db), all_months(db), lot_sums(lot, "EUR")
    expect(db, find(lot, "Dell"), 12000)
    sums = sums_of(find(lot, "Dell"))
    assert (sums.expected, sums.expected_profit, sums.sold_for, sums.profit) == (12000, 8500, None, None)
    assert (numbers(db), all_months(db), lot_sums(lot, "EUR")) == before
    assert sums_of(find(lot, "Dell"), "MKD").expected == 738000


def test_no_expected_price(db):
    sums = sums_of(add_single(db, **PRICE))
    assert sums.expected is None and sums.expected_profit is None


def test_expecting_nothing_is_a_price_too(db):
    device = add_single(db, **PRICE)
    expect(db, device, 0)
    assert (sums_of(device).expected, sums_of(device).expected_profit) == (0, -3500)


def test_expected_profit_ends_with_the_sale(db):
    device = add_single(db, **PRICE)
    expect(db, device, 12000)
    sell_one(db, device, 10000)
    assert (sums_of(device).expected, sums_of(device).expected_profit) == (None, None)
    undo_sale(db, device.id, "kept")
    assert (sums_of(device).expected, sums_of(device).expected_profit) == (None, None)
    change_device(db, device.id, {"status": "testing"})
    assert (sums_of(device).expected, sums_of(device).expected_profit) == (12000, 8500)


# Gaps


def test_device_without_a_price(db):
    device = add_single(db)
    spend(db, 500, device_id=device.id)
    expect(db, device, 12000)
    sums = sums_of(device)
    assert (sums.has_price, sums.cost, sums.expected, sums.expected_profit) == (False, 500, 12000, None)
    assert sums.price is None
    assert (numbers(db).without_price, numbers(db).tied_up) == (1, 500)


def test_parts_of_what_was_paid_for_a_lot(db):
    lot = example(db)
    spend(db, 700, device_id=lot.devices[0].id)
    sums = lot_sums(lot, "EUR")
    assert (sums.price, sums.own_costs, sums.without_price, sums.paid) == (12000, 700, 0, 14700)


def test_lot_with_missing_prices(db):
    lot = add(db, 3000, None, 0, total_cents=None)
    sums = lot_sums(lot, "EUR")
    assert (sums.price, sums.without_price) == (3000, 1)
    sums = lot_sums(add(db, None, None, total_cents=None), "EUR")
    assert (sums.price, sums.without_price, sums.paid) == (None, 2, 0)


def test_free_device_has_a_price(db):
    device = add_single(db, **PRICE | {"price_cents": 0})
    sell_one(db, device, 0)
    sums = sums_of(device)
    assert (sums.has_price, sums.cost, sums.sold_for, sums.profit) == (True, 0, 0, 0)
    assert numbers(db).sold == 1


def test_only_unsold_devices_miss_a_price(db):
    add_single(db, status="kept")
    assert numbers(db).without_price == 0


def test_one_device_of_a_lot_is_enough(db):
    lot = add(db, 3333, 3333, 3334, total_cents=10000)
    spend(db, 1000, lot_id=lot.id)
    add_single(db, **PRICE)
    everyone = device_sums(all_devices(db), "MKD")
    assert len(everyone) == 4
    for device in lot.devices:
        assert device_sums([device], "MKD") == {device.id: everyone[device.id]}


def test_nothing_at_all(db):
    n = numbers(db)
    assert (n.unsold, n.ready, n.without_price, n.tied_up, n.profit, n.sold, n.to_order) == (0,) * 7
    assert all_months(db) == [] and device_sums([], "EUR") == {}


def test_nothing_to_order_yet(db):
    example(db)
    assert numbers(db).to_order == 0
