"""The home page, the error pages and the security headers."""

from flask import Blueprint, Flask, Response, render_template, request
from flask_wtf.csrf import CSRFError
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from werkzeug.exceptions import HTTPException, InternalServerError, NotFound

from refurblog.database import get_db, home_currency
from refurblog.device_list import GROUPS, SORTS, arrange, bought_on, days_ago, read_view
from refurblog.device_store import today
from refurblog.models import Device
from refurblog.sums import home_prices

pages = Blueprint("pages", __name__)

# What went wrong, and what to do or where to look.
PROBLEMS = {
    NotFound: ("This page does not exist.", ""),
    CSRFError: ("This form is no longer valid.", "Go back, reload the page and try again."),
    InternalServerError: ("Something went wrong.", "The details are in RefurbLog's log."),
}
OTHER_PROBLEM = ("That did not work.", "Go back and try again.")


@pages.get("/")
def home():
    """The device list as it was searched, grouped and sorted, with one device open."""
    everything = select(Device).options(selectinload(Device.lot)).order_by(Device.id.desc())
    devices = get_db().scalars(everything).all()
    view = read_view(request.args)
    currency = home_currency()  # Every call is one more read.
    prices = home_prices(devices, currency)
    groups = arrange(devices, prices, view, today())
    # Compared as text, so any nonsense in the address is simply not found.
    asked = next((device for device in devices if str(device.id) == request.args.get("device")), None)
    return render_template(
        "home.html",
        has_devices=bool(devices),
        view=view,
        currency=currency,
        prices=prices,
        groups=groups,
        asked=asked,
        # The search can leave out the device that was open.
        picked=asked if any(asked in group.devices for group in groups) else None,
        today=today(),
    )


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
