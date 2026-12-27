"""The Money page: profit, general costs and lost parts by month, and the money tied up in devices and stock."""

from flask import Blueprint, Flask, render_template
from sqlalchemy import select

from refurblog.database import get_db, home_currency
from refurblog.device_store import every_device, every_part, today
from refurblog.models import Cost
from refurblog.sums import device_sums, four_numbers, is_unsold, months

money_page = Blueprint("money_page", __name__)


def init_money_page(app: Flask) -> None:
    """Give the app its Money page. The pages of general costs are in costs.py."""
    app.register_blueprint(money_page)


@money_page.get("/money")
def show():
    """Every month with a sale, a general cost or a lost part, and every unsold device with what it cost."""
    db = get_db()
    parts = every_part(db)
    devices = every_device(db, parts)
    general = db.scalars(select(Cost).where(Cost.device_id.is_(None), Cost.lot_id.is_(None))).all()
    currency = home_currency()  # Every call is one more read.
    unsold = [device for device in devices if is_unsold(device)]
    # Its price counts from the day it was ordered, so it is not in stock yet.
    on_the_way = any(part.state == "ordered" and part.device_id is None for part in parts)
    return render_template(
        "money.html",
        currency=currency,
        months=months(devices, general, currency, parts),
        numbers=four_numbers(devices, currency, today(), parts),
        unsold=unsold,
        on_the_way=on_the_way,
        sums=device_sums(unsold, currency),
    )
