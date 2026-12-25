"""The pages for lots. For now only the rate field, which the page of a device uses too."""

from flask import Blueprint, Flask, abort, render_template, request

from refurblog.database import get_db, home_currency
from refurblog.models import CURRENCIES
from refurblog.money import rate_pair, rate_text
from refurblog.rates import last_rate

lots = Blueprint("lots", __name__, url_prefix="/lots")


def init_lots(app: Flask) -> None:
    """Give the app the pages of its lots, and what the price fields need."""
    app.register_blueprint(lots)
    app.jinja_env.globals.update(CURRENCIES=CURRENCIES, home_currency=home_currency, rate_pair=rate_pair)


@lots.get("/rate")
def rate():
    """The rate field for the currency that was just picked, with the last rate filled in."""
    currency = request.args.get("currency")
    if currency not in CURRENCIES:
        abort(404)
    known = last_rate(get_db(), currency)
    typed = {"currency": currency, "rate_for": currency, "rate": rate_text(known) if known else ""}
    return render_template("_rate_field.html", typed=typed, errors={})
