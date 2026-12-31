"""The home page, the error pages and the security headers."""

from collections.abc import Mapping
from dataclasses import dataclass

from flask import Blueprint, Flask, Response, render_template, request
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException, InternalServerError, NotFound

from refurblog.database import get_db, get_settings
from refurblog.device_list import GROUPS, SORTS, arrange, bought_on, days_ago, in_list, read_view
from refurblog.device_store import every_device, every_part, today
from refurblog.models import Device
from refurblog.money import money_text
from refurblog.reminders import due_devices, due_on
from refurblog.sums import DeviceSums, bar_parts, device_sums, four_numbers, is_unsold

pages = Blueprint("pages", __name__)

# What went wrong, and what to do or where to look.
PROBLEMS = {
    NotFound: ("This page does not exist.", ""),
    CSRFError: ("This form is no longer valid.", "Go back, reload the page and try again."),
    InternalServerError: ("Something went wrong.", "The details are in RefurbLog's log."),
}
OTHER_PROBLEM = ("That did not work.", "Go back and try again.")

# The statuses with the same color are together in the bar, the ones nearest to a sale first.
BAR_COLORS = (("reserved", "listed", "ready"), ("testing",), ("waiting",), ("arrived", "on_the_way", "bought"))
BAR_PLACES = {status: place for place, statuses in enumerate(BAR_COLORS) for status in statuses}


@dataclass(frozen=True)
class BarPart:
    """An unsold device in the bar, or the stock without one. `start` and `width` are texts such as "12.50%"."""

    device: Device | None
    cents: int
    start: str
    width: str
    has_room: bool  # for its name and amount
    is_open: bool


@pages.get("/")
def home():
    """The device list as it was searched, grouped and sorted, with one device open."""
    return home_page()


def home_page(refused: int | None = None, typed: dict | None = None, errors: dict | None = None) -> str:
    """The dashboard. `refused` is the id of the device whose new percentage was not saved."""
    parts = every_part(get_db())
    everything = every_device(get_db(), parts)
    devices = in_list(everything)
    view = read_view(request.args)
    settings = get_settings()  # Every call is one more read.
    currency = settings.home_currency
    sums = device_sums(devices, currency)
    # Nothing noted is not the same as a cost of 0.
    costs = {device_id: own.cost if own.lines else None for device_id, own in sums.items()}
    day = today()
    groups = arrange(devices, costs, view, day, currency)
    # Compared as text, so any nonsense in the address is simply not found.
    asked = next((device for device in devices if str(device.id) == request.args.get("device")), None)
    # The search can leave out the device that was open.
    picked = asked if any(asked in group.devices for group in groups) else None
    opened = picked or (groups[0].devices[0] if groups else None)
    numbers = four_numbers(everything, currency, day, parts)
    due = [(device, due_on(device, settings)) for device in due_devices(everything, settings, day)]
    return render_template(
        "home.html",
        has_devices=bool(devices),
        has_any=bool(everything or parts),
        has_pile=bool(everything),  # asked while the list is empty, so all of them are in the For parts pile
        view=view,
        currency=currency,
        sums=sums,
        groups=groups,
        asked=asked,
        picked=picked,
        opened=opened,
        numbers=numbers,
        bar=tied_up_bar(devices, sums, opened, numbers.stock),
        today=day,
        due=due,
        refused=refused,
        typed=typed or {},
        errors=errors or {},
    )


def tied_up_bar(
    devices: list[Device], sums: Mapping[int, DeviceSums], opened: Device | None, stock: int
) -> list[BarPart]:
    """Every unsold device, as wide as its cost, and then the stock. One that is too thin to see has no part,
    such as a free one.

    The same goes for one whose parts were worth more than it cost.
    """
    unsold = [device for device in devices if is_unsold(device)]
    unsold.sort(key=lambda device: (BAR_PLACES[device.status], -sums[device.id].cost))
    amounts = [*((device, sums[device.id].break_even) for device in unsold), (None, stock)]
    parts = bar_parts([cents for _, cents in amounts])
    return [
        BarPart(
            device, cents, _percent(start), _percent(width),
            _has_room(width, cents), device is not None and device is opened,
        )
        for (device, cents), (start, width) in zip(amounts, parts)
        if width
    ]


def _percent(hundredths: int) -> str:
    return f"{hundredths // 100}.{hundredths % 100:02}%"


def _has_room(width: int, cents: int) -> bool:
    """If the whole amount fits, because a cut one looks like another amount. The bar is 780px wide at its smallest."""
    return width * 780 // 10_000 >= 9 * len(money_text(cents)) + 14


def init_pages(app: Flask) -> None:
    """Give the app its home page, its error pages and the headers on every answer."""
    app.register_blueprint(pages)
    app.add_template_filter(bought_on)
    app.add_template_filter(days_ago)
    app.jinja_env.globals.update(GROUPS=GROUPS, SORTS=SORTS)
    app.register_error_handler(HTTPException, show_problem)
    app.after_request(add_security_headers)


def show_problem(error: HTTPException) -> Response:
    """A page in plain words. The headers of the error stay, such as Allow."""
    title, text = PROBLEMS.get(type(error), OTHER_PROBLEM)
    response = error.get_response()
    response.data = render_template("problem.html", title=title, text=text)
    return response


def add_security_headers(response: Response) -> Response:
    """The browser may only load from RefurbLog, and tells other sites nothing."""
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
