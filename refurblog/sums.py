"""Calculates what devices cost and earn, and every total of that. Nothing here is ever saved.

Each amount is turned into the home currency once, with its own rate. After that, whole cents are only
added and subtracted, so every total is exactly the sum of its parts.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from itertools import accumulate, pairwise

from refurblog.models import COST_KINDS, Cost, Device, Lot
from refurblog.money import home_shares, split_evenly, to_home


@dataclass(frozen=True)
class Line:
    """One part of what a device cost. `cost` is empty for its price or its share of the lot."""

    label: str
    cents: int
    cost: Cost | None


@dataclass(frozen=True)
class DeviceSums:
    """What a device cost and what it brings. Without a price, `cost` is only what was spent on it so far."""

    lines: tuple[Line, ...]
    has_price: bool
    sold_for: int | None
    expected: int | None  # only while it is unsold

    @property
    def cost(self) -> int:
        return sum(line.cents for line in self.lines)

    @property
    def price(self) -> int | None:
        """What was paid for it, or its share of the lot."""
        return self.lines[0].cents if self.has_price else None

    @property
    def own_costs(self) -> int:
        """What was spent on this device alone, without its price and its shares."""
        return sum(line.cents for line in self.lines if line.cost and line.cost.device_id is not None)

    def percent(self, line: Line) -> int:
        """How much of the cost a line is, for the width of its bar."""
        return (200 * line.cents + self.cost) // (2 * self.cost) if self.cost else 0

    @property
    def profit(self) -> int | None:
        return None if self.sold_for is None else self.sold_for - self.cost

    @property
    def expected_profit(self) -> int | None:
        return None if self.expected is None or not self.has_price else self.expected - self.cost


@dataclass(frozen=True)
class LotSums:
    """How much of the money for a lot is back. `profit` only counts the devices that are sold.

    `paid` is the price, the costs of the lot and the devices' own costs. The price is empty if none is noted.
    """

    price: int | None
    own_costs: int
    without_price: int  # devices, whose price is missing in `paid`
    paid: int
    got_back: int
    profit: int
    sold: int

    @property
    def ahead(self) -> int:
        """Below 0 while there is some to go."""
        return self.got_back - self.paid


@dataclass(frozen=True)
class Month:
    """The devices sold in a month with their profit, and its general costs. The newest come first."""

    first: date
    sold: tuple[tuple[Device, int], ...]
    general: tuple[tuple[Cost, int], ...]

    @property
    def profit(self) -> int:
        return sum(profit for _, profit in self.sold)

    @property
    def general_total(self) -> int:
        return sum(cents for _, cents in self.general)

    @property
    def left(self) -> int:
        return self.profit - self.general_total


@dataclass(frozen=True)
class Numbers:
    """The numbers above the device list. `profit` and `sold` are those of the current month."""

    unsold: int
    ready: int
    without_price: int  # unsold devices, whose price is missing in `tied_up`
    tied_up: int
    profit: int
    sold: int
    to_order: int


def known_total(amounts: Iterable[int | None]) -> int | None:
    """The sum of the amounts that are noted, or None if none is."""
    known = [cents for cents in amounts if cents is not None]
    return sum(known) if known else None


def is_unsold(device: Device) -> bool:
    """If you still want to sell it. A sale decides, because a sold device can be in the For parts pile."""
    return device.sold_on is None and device.status not in ("kept", "for_parts")


def home_prices(devices: list[Device], home: str) -> dict[int, int | None]:
    """The price of every device in the home currency, by its id. It needs all devices of a lot."""
    prices, lots = {}, {}
    for device in devices:
        if device.lot:
            lots.setdefault(device.lot, []).append(device)
        elif device.price_cents is None:
            prices[device.id] = None
        else:
            prices[device.id] = to_home(device.price_cents, device.currency, device.rate, home)
    for lot, inside in lots.items():
        # In the order of the lot, so that every page rounds the same way.
        inside.sort(key=lambda device: device.id)
        shares = home_shares([device.price_cents for device in inside], lot.currency, lot.rate, home)
        prices |= {device.id: share for device, share in zip(inside, shares)}
    return prices


def device_sums(devices: Iterable[Device], home: str) -> dict[int, DeviceSums]:
    """The sums of these devices, by their id. The rest of a lot does not have to be among them."""
    devices = list(devices)
    lots = {device.lot for device in devices if device.lot}
    everyone = [device for device in devices if not device.lot] + [device for lot in lots for device in lot.devices]
    prices = home_prices(everyone, home)
    shares = {device.id: [] for device in everyone}
    for lot in lots:
        for cost in lot.costs:
            split = home_shares(split_evenly(cost.amount_cents, len(lot.devices)), cost.currency, cost.rate, home)
            for device, share in zip(lot.devices, split):
                shares[device.id].append(Line(f"{COST_KINDS[cost.kind]}, share", share, cost))
    return {device.id: _sums(device, prices[device.id], shares[device.id], home) for device in devices}


def _sums(device: Device, price: int | None, shares: list[Line], home: str) -> DeviceSums:
    lines = [*shares, *(Line(COST_KINDS[cost.kind], cost_home(cost, home), cost) for cost in device.costs)]
    if price is not None:
        split = device.lot and device.lot.total_cents is not None
        lines.insert(0, Line("Share of the lot" if split else "Price", price, None))
    sold_for = expected = None
    if device.sold_on is not None:
        sold_for = to_home(device.sold_cents, device.sold_currency, device.sold_rate, home)
    elif is_unsold(device) and device.expected_cents is not None:
        expected = to_home(device.expected_cents, device.expected_currency, device.expected_rate, home)
    return DeviceSums(tuple(lines), price is not None, sold_for, expected)


def lot_sums(lot: Lot, home: str) -> LotSums:
    """The payback of a lot. A device you keep counts too, because it was paid for."""
    sums = device_sums(lot.devices, home).values()
    prices = [device.price for device in sums if device.has_price]
    sold = [device for device in sums if device.sold_for is not None]
    return LotSums(
        price=sum(prices) if prices else None,
        own_costs=sum(device.own_costs for device in sums),
        without_price=len(sums) - len(prices),
        paid=sum(device.cost for device in sums),
        got_back=sum(device.sold_for for device in sold),
        profit=sum(device.profit for device in sold),
        sold=len(sold),
    )


def months(devices: Iterable[Device], general: Iterable[Cost], home: str) -> list[Month]:
    """Every month with a sale or a general cost, newest first. `general` are the costs of no device or lot."""
    sold = _newest_first((device for device in devices if device.sold_on is not None), "sold_on")
    general = _newest_first(general, "spent_on")
    sums = device_sums(sold, home)
    firsts = {_month(device.sold_on) for device in sold} | {_month(cost.spent_on) for cost in general}
    return [
        Month(
            first,
            tuple((device, sums[device.id].profit) for device in sold if _month(device.sold_on) == first),
            tuple((cost, cost_home(cost, home)) for cost in general if _month(cost.spent_on) == first),
        )
        for first in sorted(firsts, reverse=True)
    ]


def four_numbers(devices: Iterable[Device], home: str, today: date) -> Numbers:
    """Tied up, unsold, the profit of this month, and what is still to order. `devices` are all of them."""
    devices = list(devices)
    sums = device_sums(devices, home)
    unsold = [device for device in devices if is_unsold(device)]
    sold = [device for device in devices if device.sold_on is not None and _month(device.sold_on) == _month(today)]
    return Numbers(
        unsold=len(unsold),
        ready=sum(device.status in ("ready", "listed") for device in unsold),
        without_price=sum(not sums[device.id].has_price for device in unsold),
        tied_up=sum(sums[device.id].cost for device in unsold),
        profit=sum(sums[device.id].profit for device in sold),
        sold=len(sold),
        to_order=0,  # There are no parts yet.
    )


def bar_parts(amounts: list[int]) -> list[tuple[int, int]]:
    """Where each amount starts in a bar and how wide it is, in hundredths of a percent. Together exactly 100%."""
    total = sum(amounts) or 1
    edges = [10_000 * so_far // total for so_far in accumulate(amounts, initial=0)]
    return [(start, end - start) for start, end in pairwise(edges)]


def cost_home(cost: Cost, home: str) -> int:
    """A whole cost in the home currency."""
    return to_home(cost.amount_cents, cost.currency, cost.rate, home)


def _month(day: date) -> date:
    return day.replace(day=1)


def _newest_first(rows: Iterable, day: str) -> list:
    """On the same day, the one that was added first comes first."""
    return sorted(rows, key=lambda row: (-getattr(row, day).toordinal(), row.id))
