"""First start, and the one password that opens RefurbLog."""

import secrets
import unicodedata

from flask import Blueprint, Flask, redirect, render_template, request, session, url_for
from flask_wtf import CSRFProtect
from sqlalchemy.exc import IntegrityError
from werkzeug.security import generate_password_hash

from refurblog.database import get_db, get_settings
from refurblog.models import CURRENCIES, Settings

SHORTEST_PASSWORD = 8

login = Blueprint("login", __name__)


def init_login(app: Flask) -> None:
    """Protect every form, and lead to the first start until it is done."""
    # The normal limit is one hour. A form sent after that would lose what you typed.
    app.config["WTF_CSRF_TIME_LIMIT"] = None
    # Other sites cannot send the login cookie along with a form.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    CSRFProtect(app)
    app.before_request(lead_to_first_start)
    app.register_blueprint(login)


def lead_to_first_start():
    # An unknown address has no endpoint and shows its own error page.
    if request.endpoint in (None, "static", "login.start"):
        return None
    return redirect(url_for("login.start")) if get_settings() is None else None


@login.route("/start", methods=["GET", "POST"])
def start():
    """Set the password and the home currency. This works only once."""
    if get_settings() is not None:
        return redirect(url_for("pages.home"))
    if request.method != "POST":
        return render_template("start.html", currencies=CURRENCIES, currency="", errors={})

    password = request.form.get("password", "")
    currency = request.form.get("currency", "")
    errors = {}
    if problem := password_problem(password):
        errors["password"] = problem
    elif one_form(password) != one_form(request.form.get("again", "")):
        errors["again"] = "The two passwords are not the same."
    if currency not in CURRENCIES:
        errors["currency"] = "Pick your home currency."
    if errors:
        page = render_template("start.html", currencies=CURRENCIES, currency=currency, errors=errors)
        return page, 422

    settings = Settings(id=1, home_currency=currency)
    set_password(settings, password)
    db = get_db()
    # End the read from above, so two first starts wait for each other instead of failing.
    db.rollback()
    db.add(settings)
    try:
        db.commit()
    except IntegrityError:
        # Another browser was faster. Its password counts.
        db.rollback()
    else:
        log_in(settings)
    return redirect(url_for("pages.home"))


def password_problem(password: str) -> str | None:
    """Why this password cannot be used, or None if it can."""
    if len(one_form(password)) < SHORTEST_PASSWORD:
        return f"The password needs at least {SHORTEST_PASSWORD} characters."
    return None


def set_password(settings: Settings, password: str) -> None:
    """Store the password as a hash. The new login key ends every older login."""
    settings.password_hash = generate_password_hash(one_form(password), method="scrypt")
    settings.login_key = secrets.token_hex(32)


def log_in(settings: Settings) -> None:
    """Start a fresh session in this browser."""
    session.clear()
    session["login_key"] = settings.login_key


def one_form(password: str) -> str:
    """Phones and PCs can send the same letter as different characters. This makes them equal."""
    return unicodedata.normalize("NFKC", password)
