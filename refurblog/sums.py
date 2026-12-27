"""Calculates what devices cost and earn, and every total of that. Nothing here is ever saved.

Each amount is turned into the home currency once, with its own rate. After that, whole cents are only
added and subtracted, so every total is exactly the sum of its parts.
"""

from collections.abc import Container, Iterable
from dataclasses import dataclass
from datetime import date
from itertools import accumulate, pairwise

from refurblog.models import COST_KINDS, Cost, Device, Lot, Part
from refurblog.money import home_shares, split_evenly, to_home

# How the line of a part ends while it is not simply in its device.
PART_NOW = {"ordered": ", ordered", "arrived": ", arrived", "thrown_away": ", thrown away"}


@dataclass(frozen=True)
class Line:
    """One line of what a device cost. It has a `cost` or a `part`, or neither if it is the price or a share of it.

    A part that was taken out has a line below 0, for the price that came off this device.
    """

    label: str
    cents: int
    cost: Cost | None
    part: Part | None = None


@dataclass(frozen=True)
class DeviceSums:
    """What a device cost and what it brings. Without a price, `cost` is only what was spent on it so far."""

    lines: tuple[Line, ...]
    has_price: bool
    sold_for: int | None
    expected: int | None  # only while it is unsold
    planned: int = 0  # for parts to order, which are not in the cost
    planned_unknown: int = 0  # parts to order without a price
    not_in_yet: int = 0  # the part of the cost for parts that are ordered or arrived

    @property
    def cost(self) -> int:
        """Below 0 if the parts that were taken out were worth more than all of it."""
        return sum(line.cents for line in self.lines)

    @property
    def break_even(self) -> int:
        """The lowest price without a loss."""
        return max(self.cost, 0)

    @property
    def sale_cost(self) -> int:
        """What it would cost if you sold it now, because parts that are not in it yet stay with you."""
        return self.cost - self.not_in_yet

    @property
    def sale_break_even(self) -> int:
        """The lowest price without a loss if you sold it now."""
        return max(self.sale_cost, 0)

    @property
    def price(self) -> int | None:
        """What was paid for it, or its share of the lot."""
        return self.lines[0].cents if self.has_price else None

    @property
    def own_costs(self) -> int:
        """What was spent on this device alone, without its price and its shares."""
        return sum(line.cents for line in self.lines if line.cost and line.cost.device_id is not None)

    @property
    def part_costs(self) -> int:
        """What its parts added to the cost, minus what came off for the ones that were taken out."""
        return sum(line.cents for line in self.lines if line.part)

    def percent(self, line: Line) -> int:
        """How much of everything that was spent a line is, for the width of its bar. 0 for a part taken out."""
        spent = sum(max(line.cents, 0) for line in self.lines)
        return (200 * max(line.cents, 0) + spent) // (2 * spent) if spent else 0

    @property
    def profit(self) -> int | None:
        return None if self.sold_for is None else self.sold_for - self.cost

    @property
    def expected_profit(self) -> int | None:
        return None if self.expected is None or not self.has_price else self.expected - self.cost

    @property
    def expected_with_parts(self) -> int | None:
        """The expected profit after the parts to order, as far as their price is known. None if there are none."""
        if self.expected_profit is None or not (self.planned or self.planned_unknown):
            return None
        return self.expected_profit - self.planned


@dataclass(frozen=True)
class LotSums:
    """How much of the money for a lot is back. `profit` counts the sold devices, and sold parts out of its devices.

    `paid` is the price, the costs of the lot, the devices' own costs and the parts from outside. The price is
    empty if none is noted. A part that leaves the lot is money back, but not while it is in stock.
    """

    price: int | None
    own_costs: int
    without_price: int  # devices, whose price is missing in `paid`
    paid: int
    parts: int  # in `paid`
    got_back: int
    parts_back: int  # in `got_back`
    profit: int
    sold: int
    sold_parts: int

    @property
    def ahead(self) -> int:
        """Below 0 while there is some to go."""
        return self.got_back - self.paid


@dataclass(frozen=True)
class Month:
    """The devices and parts sold in a month with their profit, its general costs, and the parts that were lost.

    The newest come first.
    """

    first: date
    sold: tuple[tuple[Device, int], ...]
    general: tuple[tuple[Cost, int], ...]
    parts: tuple[tuple[Part, int], ...]
    lost: tuple[tuple[Part, int], ...]

    @property
    def profit(self) -> int:
        return sum(profit for _, profit in (*self.sold, *self.parts))

    @property
    def general_total(self) -> int:
        return sum(cents for _, cents in self.general)

    @property
    def lost_total(self) -> int:
        return sum(cents for _, cents in self.lost)

    @property
    def left(self) -> int:
        return self.profit - self.general_total - self.lost_total


@dataclass(frozen=True)
class Numbers:
    """The numbers above the device list. `profit` and what was sold are those of the current month."""

    unsold: int
    ready: int
    without_price: int  # unsold devices, whose price is missing in `tied_up`
    tied_up: int
    stock: int  # in `tied_up`
    on_the_way: bool  # if some of `stock` is only ordered, because its price counts from that day
    profit: int
    sold: int
    sold_parts: int
    to_order: int
    planned: int  # for the parts to order
    planned_unknown: int  # parts to order without a price

    @property
    def in_devices(self) -> int:
        """The rest of `tied_up`. Below 0 if the parts that were taken out were worth more than all of it."""
        return self.tied_up - self.stock

    @property
    def tied_up_shown(self) -> int:
        """Nobody can have less than nothing tied up, also if the parts brought in more than everything cost."""
        return max(self.tied_up, 0)

    @property
    def in_devices_shown(self) -> int:
        """The same for the devices alone."""
        return max(self.in_devices, 0)


@dataclass(frozen=True)
class PileRow:
    """A device in the For parts pile, with the parts that were taken out of it.

    `left` is its cost without them. It is empty if nobody knows what the device cost. Neither is below 0, also
    if a part went out for much and came back for little.
    """

    device: Device
    cost: int
    taken: tuple[Part, ...]
    left: int | None
    sold_for: int | None


@dataclass(frozen=True)
class PartList:
    """Some parts with what each one is worth now, or None while nobody knows the price of one to order."""

    rows: tuple[tuple[Part, int | None], ...]

    @property
    def total(self) -> int:
        return sum(cents or 0 for _, cents in self.rows)

    @property
    def without_price(self) -> int:
        return sum(cents is None for _, cents in self.rows)


def below_zero(cents: int) -> int:
    """How far an amount is below 0. The pages then show 0, and this beside it so that no money disappears."""
    return max(-cents, 0)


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
    lines += [line for part in _parts_of([device]) for line in _part_lines(part, device, home)]
    if price is not None:
        split = device.lot and device.lot.total_cents is not None
        lines.insert(0, Line("Share of the lot" if split else "Price", price, None))
    sold_for = expected = None
    if device.sold_on is not None:
        sold_for = to_home(device.sold_cents, device.sold_currency, device.sold_rate, home)
    elif is_unsold(device) and device.expected_cents is not None:
        expected = to_home(device.expected_cents, device.expected_currency, device.expected_rate, home)
    planned = [part for part in device.parts if part.state == "to_order"]
    not_in_yet = [part for part in device.parts if part.state in ("ordered", "arrived")]
    return DeviceSums(
        tuple(lines), price is not None, sold_for, expected,
        planned=_worth(planned, home),
        planned_unknown=_without_price(planned),
        not_in_yet=_worth(not_in_yet, home),
    )


def part_values(part: Part, home: str) -> list[int]:
    """What was paid for a part, and then the price of every take-out. The last one is what it is worth now.

    Each price is converted once. The same cents come off one place and go onto the next, so none are lost.
    """
    paid = 0 if part.price_cents is None else to_home(part.price_cents, part.currency, part.rate, home)
    return [paid, *(to_home(move.price_cents, move.currency, move.rate, home) for move in part.moves)]


def _stops(part: Part) -> list[Device | None]:
    """Every device a part was in, and then where it is now. It came to each one for the value at the same place."""
    return [*(move.device for move in part.moves), part.device]


def _parts_of(devices: Iterable[Device]) -> list[Part]:
    """Every part that is in one of these devices or meant for it, or that was taken out of it."""
    parts = {part for device in devices for part in (*device.parts, *(move.part for move in device.taken_out))}
    return sorted(parts, key=lambda part: part.id)


def _part_lines(part: Part, device: Device, home: str) -> list[Line]:
    """What a part added to the cost of a device each time it came, and what came off when it was taken out."""
    if part.state == "to_order":
        return []
    lines, values, stops = [], part_values(part, home), _stops(part)
    for place, (before, here) in enumerate(pairwise([None, *stops])):
        if here is not device:
            continue
        is_now = place == len(part.moves)
        # A part that was already inside came with the device.
        if place or part.price_cents is not None:
            origin = f" from {before.name}" if before not in (None, device) else ""
            state = PART_NOW.get(part.state, "") if is_now else ""
            lines.append(Line(f"{part.name}{origin}{state}", values[place], None, part))
        if not is_now:
            lines.append(Line(f"{part.name}, taken out", -values[place + 1], None, part))
    return lines


def _worth(parts: Iterable[Part], home: str) -> int:
    """What these parts are worth now, together."""
    return sum(part_values(part, home)[-1] for part in parts)


def part_list(parts: Iterable[Part], states: Container[str], home: str) -> PartList:
    """The parts that are in one of these states, in the same order."""
    return PartList(tuple(
        (part, None if part.price_cents is None and not part.moves else part_values(part, home)[-1])
        for part in parts
        if part.state in states
    ))


def without_part(part: Part, home: str) -> list[tuple[Device, int]]:
    """How much more each device would cost if this part was deleted, or below 0 how much less.

    The device where the part is now comes first, and then the ones it was in before.
    """
    devices = dict.fromkeys(device for device in reversed(_stops(part)) if device)
    changes = ((device, -sum(line.cents for line in _part_lines(part, device, home))) for device in devices)
    return [(device, cents) for device, cents in changes if cents]


def _without_price(parts: Iterable[Part]) -> int:
    return sum(part.price_cents is None for part in parts)


def lot_sums(lot: Lot, home: str) -> LotSums:
    """The payback of a lot. A device you keep counts too, because it was paid for."""
    sums = device_sums(lot.devices, home).values()
    prices = [device.price for device in sums if device.has_price]
    sold = [device for device in sums if device.sold_for is not None]
    parts = _parts_of(lot.devices)
    crossed = [_across(part, lot, home) for part in parts]
    parts_in, parts_back = sum(came for came, _ in crossed), sum(went for _, went in crossed)
    # The last device a part was taken out of decides which lot has its sale.
    sold_parts = [part for part in parts if part.state == "sold" and part.moves[-1].device.lot_id == lot.id]
    return LotSums(
        price=sum(prices) if prices else None,
        own_costs=sum(device.own_costs for device in sums),
        without_price=len(sums) - len(prices),
        paid=sum(line.cents for device in sums for line in device.lines if line.part is None) + parts_in,
        parts=parts_in,
        got_back=sum(device.sold_for for device in sold) + parts_back,
        parts_back=parts_back,
        profit=sum(device.profit for device in sold) + sum(part_profit(part, home) for part in sold_parts),
        sold=len(sold),
        sold_parts=len(sold_parts),
    )


def _across(part: Part, lot: Lot, home: str) -> tuple[int, int]:
    """What a part brought into a lot from outside, and what it was worth each time it left for good.

    Moves inside the lot are neither. In stock it has not left yet: only a sale or another device decides.
    """
    came = went = 0
    was_in = False
    if part.state != "to_order":
        for device, cents in zip(_stops(part), part_values(part, home)):
            if device is None:
                continue
            is_in = device.lot_id == lot.id
            if is_in and not was_in:
                came += cents
            elif was_in and not is_in:
                went += cents
            was_in = is_in
    if was_in and part.state == "sold":
        went += part_sold_for(part, home)
    return came, went


def part_sold_for(part: Part, home: str) -> int:
    """What a sold part brought in."""
    return to_home(part.sold_cents, part.sold_currency, part.sold_rate, home)


def part_profit(part: Part, home: str) -> int:
    """What a sold part earned: its sale price minus what it was worth."""
    return part_sold_for(part, home) - part_values(part, home)[-1]


def stock_of(parts: Iterable[Part], home: str) -> tuple[tuple[Part, int], ...]:
    """The parts that are in stock or ordered for no device, with what they are worth."""
    return tuple(
        (part, part_values(part, home)[-1])
        for part in parts
        if part.state in ("ordered", "in_stock") and part.device_id is None
    )


def pile_of(devices: Iterable[Device], home: str) -> list[PileRow]:
    """The For parts pile, in the order of these devices. The sold ones are still in it."""
    pile = [device for device in devices if device.status == "for_parts"]
    sums = device_sums(pile, home)
    return [_pile_row(device, sums[device.id]) for device in pile]


def _pile_row(device: Device, sums: DeviceSums) -> PileRow:
    # The last line of a part that is not in it any more is what it was taken out for.
    taken = {line.part: -line.cents for line in sums.lines if line.part and line.part.device_id != device.id}
    left = max(sums.cost, 0) if sums.has_price else None
    return PileRow(device, max(sums.cost + sum(taken.values()), 0), tuple(taken), left, sums.sold_for)


def pile_left(rows: Iterable[PileRow]) -> int:
    """What is left to get back from the pile. A sold device counts in the profit instead."""
    return sum(row.left or 0 for row in rows if row.sold_for is None)


def months(
    devices: Iterable[Device], general: Iterable[Cost], home: str, parts: Iterable[Part] = ()
) -> list[Month]:
    """Every month with a sale, a general cost or a lost part, newest first.

    `general` are the costs of no device or lot, and `parts` are all parts. A thrown away part is lost if you
    paid for it and no device keeps its cost.
    """
    parts = _newest_first(parts, "state_on")
    sold = _newest_first((device for device in devices if device.sold_on is not None), "sold_on")
    general = _newest_first(general, "spent_on")
    sold_parts = [part for part in parts if part.state == "sold"]
    lost = [part for part in parts if part.state == "thrown_away" and part.device_id is None and part.price_cents]
    sums = device_sums(sold, home)
    firsts = {_month(device.sold_on) for device in sold} | {_month(cost.spent_on) for cost in general}
    firsts |= {_month(part.state_on) for part in (*sold_parts, *lost)}
    return [
        Month(
            first,
            tuple((device, sums[device.id].profit) for device in sold if _month(device.sold_on) == first),
            tuple((cost, cost_home(cost, home)) for cost in general if _month(cost.spent_on) == first),
            tuple((part, part_profit(part, home)) for part in sold_parts if _month(part.state_on) == first),
            tuple((part, _worth([part], home)) for part in lost if _month(part.state_on) == first),
        )
        for first in sorted(firsts, reverse=True)
    ]


def four_numbers(devices: Iterable[Device], home: str, today: date, parts: Iterable[Part] = ()) -> Numbers:
    """Tied up, unsold, the profit of this month, and what is still to order. It needs all devices and parts."""
    devices, parts = list(devices), list(parts)
    sums = device_sums(devices, home)
    unsold = [device for device in devices if is_unsold(device)]
    sold = [device for device in devices if device.sold_on is not None and _month(device.sold_on) == _month(today)]
    sold_parts = [part for part in parts if part.state == "sold" and _month(part.state_on) == _month(today)]
    to_order = [part for part in parts if part.state == "to_order"]
    stock_parts = stock_of(parts, home)
    stock = sum(cents for _, cents in stock_parts)
    return Numbers(
        unsold=len(unsold),
        ready=sum(device.status in ("ready", "listed") for device in unsold),
        without_price=sum(not sums[device.id].has_price for device in unsold),
        tied_up=sum(sums[device.id].cost for device in unsold) + stock,
        stock=stock,
        on_the_way=any(part.state == "ordered" for part, _ in stock_parts),
        profit=sum(sums[device.id].profit for device in sold) + sum(part_profit(part, home) for part in sold_parts),
        sold=len(sold),
        sold_parts=len(sold_parts),
        to_order=len(to_order),
        planned=_worth(to_order, home),
        planned_unknown=_without_price(to_order),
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
