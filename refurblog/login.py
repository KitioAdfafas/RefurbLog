"""First start, and the one password that opens RefurbLog."""

import math
import secrets
import time
import unicodedata
from collections.abc import Callable
from datetime import timedelta
from threading import Lock
from urllib.parse import urlsplit

import click
from flask import (
    Blueprint,
    Flask,
    Response,
    current_app,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf import CSRFProtect
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from refurblog.database import get_db, get_settings
from refurblog.models import CURRENCIES, Settings

SHORTEST_PASSWORD = 8
NOT_RIGHT = "That password is not right."

# The only pages that open without the password.
PUBLIC = {"static", "login.start", "login.login"}

FREE_TRIES = 5
FIRST_WAIT = 30
LONGEST_WAIT = 15 * 60
FORGET_AFTER = 60 * 60

login = Blueprint("login", __name__, cli_group=None)

# Hashing one password needs about 32 MB, so only one is hashed at a time.
hashing = Lock()


def init_login(app: Flask) -> None:
    """Protect every form, and every page that is not public."""
    # The normal limit is one hour. A form sent after that would lose what you typed.
    app.config["WTF_CSRF_TIME_LIMIT"] = None
    # Other sites cannot send the login cookie along with a form.
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    # Every visit starts the 31 days again.
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=31)
    app.extensions["refurblog_login_limiter"] = LoginLimiter()
    # This check comes before the form protection, so a form sent after a logout leads to login.
    app.before_request(check_login)
    CSRFProtect(app)
    app.register_blueprint(login)


def check_login():
    """Lead to the first start until it is done, and to the login page after that."""
    if request.endpoint == "static":
        return None
    settings = get_settings()
    # A new password changes the key, which logs out every phone and PC.
    g.logged_in = settings is not None and session.get("login_key") == settings.login_key
    # Nobody else can save while a read is open, and a large upload can take minutes to arrive.
    get_db().rollback()
    # An unknown address has no endpoint and shows its own error page.
    if request.endpoint is None:
        return None
    if settings is None:
        return None if request.endpoint == "login.start" else _lead_to(url_for("login.start"))
    if g.logged_in and request.endpoint == "login.login":
        # Also for a second login page that was still open in this browser.
        return redirect(safe_next(request.args.get("next")))
    if g.logged_in or request.endpoint in PUBLIC:
        return None
    return _lead_to(url_for("login.login", next=asked_for()))


def _lead_to(address: str) -> Response:
    """Open this address. HTMX would put it into a part of the page, so it gets told to leave the page."""
    if request.headers.get("HX-Request"):
        return Response(status=204, headers={"HX-Redirect": address})
    return redirect(address)


@login.route("/start", methods=["GET", "POST"])
def start():
    """Set the password and the home currency. This works only once."""
    if get_settings() is not None:
        return redirect(url_for("pages.home"))
    if request.method != "POST":
        return render_template("start.html", currencies=CURRENCIES, currency="", errors={})

    password = request.form.get("password", "")
    currency = request.form.get("currency", "")
    errors = new_password_errors(password, request.form.get("again", ""))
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


@login.route("/login", endpoint="login", methods=["GET", "POST"])
def login_page():
    """Ask for the password, then lead to the page you asked for."""
    target = safe_next(request.args.get("next"))
    if request.method != "POST":
        return render_template("login.html", target=target, error="")

    limiter = current_app.extensions["refurblog_login_limiter"]
    settings = get_settings()
    # The count belongs to this password, so a new one can be used right away.
    guesser = f"{request.remote_addr} {settings.login_key}"
    if wait := limiter.start_try(guesser):
        return render_template("login.html", target=target, error=too_many_text(wait)), 429
    # A photo may be shrunk right now, and then the password waits. Nobody could save with a read open that long.
    get_db().rollback()
    if not is_password(settings, request.form.get("password", "")):
        return render_template("login.html", target=target, error=NOT_RIGHT), 422
    limiter.right_password(guesser)
    log_in(settings)
    return redirect(target)


@login.route("/settings/password", methods=["GET", "POST"])
def change_password():
    """Change the password. This browser stays logged in, and every other one has to log in again."""
    if request.method != "POST":
        return _password_page({})
    password = request.form.get("password", "")
    # These say nothing about the old password, so they are no guess.
    if errors := new_password_errors(password, request.form.get("again", "")):
        return _password_page(errors), 422

    db, settings = get_db(), get_settings()
    if settings.login_key != session.get("login_key"):
        return _was_changed()
    # It keeps its values without the database, so that no read is open while a password waits or is hashed.
    db.expunge(settings)
    db.rollback()
    limiter = current_app.extensions["refurblog_login_limiter"]
    # Guesses on the login page count too.
    guesser = f"{request.remote_addr} {settings.login_key}"
    if wait := limiter.start_try(guesser):
        return _password_page({"old_password": too_many_text(wait)}), 429
    if not is_password(settings, request.form.get("old_password", "")):
        return _password_page({"old_password": NOT_RIGHT}), 422
    limiter.right_password(guesser)
    changed = replace_password(password, settings.login_key)
    if changed is None:
        return _was_changed()
    # Only the key is new, so that a form in another tab of this browser can still be sent.
    session["login_key"] = changed.login_key
    return redirect(url_for("settings_page.show", password="changed", _anchor="password"))


def _was_changed() -> Response:
    """Another browser was faster, or this is a double tap. What was saved first counts, and logs out this browser."""
    return redirect(url_for("login.login"))


def _password_page(errors: dict[str, str]) -> str:
    return render_template("password.html", errors=errors, shortest=SHORTEST_PASSWORD)


@login.post("/logout")
def logout():
    """Log out this browser. Others stay logged in."""
    session.clear()
    return redirect(url_for("login.login"))


@login.cli.command("new-password")
def new_password():
    """Set a new password, for when the old one is forgotten."""
    if get_settings() is None:
        raise click.ClickException(
            "There is no password yet. Open RefurbLog in a browser to set it up."
        )
    # End the read from above, so the app can save while this waits for typing.
    get_db().rollback()
    password = click.prompt(
        "New password",
        hide_input=True,
        confirmation_prompt="New password again",
        value_proc=usable_password,
    )
    replace_password(password)
    click.echo("The new password is set. Every phone and PC has to log in again.")


def replace_password(password: str, old_key: str | None = None) -> Settings | None:
    """Save a new password, which logs out every browser. No read may be open.

    With `old_key`, this only works while that is still the login key, and returns None if it is not.
    Otherwise it returns the new password and login key, which are saved by then.
    """
    # Hash first, it takes a moment. Then only write, so SQLite waits if the app is saving.
    changed = Settings()
    set_password(changed, password)
    change = update(Settings).values(password_hash=changed.password_hash, login_key=changed.login_key)
    if old_key is not None:
        change = change.where(Settings.login_key == old_key)
    found = get_db().execute(change).rowcount
    get_db().commit()
    return changed if found else None


def usable_password(password: str) -> str:
    """Let the command ask again when a password cannot be used."""
    if problem := password_problem(password):
        raise click.UsageError(problem)
    return password


def asked_for() -> str | None:
    """The address to open after login, or None if that is simply the home page."""
    if request.headers.get("HX-Request"):
        # The page that is open, and not the address of the part it wanted.
        try:
            parts = urlsplit(request.headers.get("HX-Current-URL", "/"))
        except ValueError:
            return None
    elif request.method in ("GET", "HEAD"):
        parts = urlsplit(request.url)
    else:
        # An address that was sent a form may not open as a page.
        return None
    address = f"{parts.path}?{parts.query}" if parts.query else parts.path
    return None if address in ("", "/") else address


def safe_next(target: str | None) -> str:
    """The address if it is inside RefurbLog, otherwise the home page."""
    # Browsers read a backslash as a slash, and skip tabs and line ends.
    inside = target and target.startswith("/") and not target.startswith("//")
    if not inside or "\\" in target or any(ord(letter) < 32 for letter in target):
        return "/"
    return target


def in_words(seconds: int) -> str:
    """A wait in seconds, or in minutes when it is longer than one."""
    if seconds > 60:
        return f"{math.ceil(seconds / 60)} minutes"
    return "1 second" if seconds == 1 else f"{seconds} seconds"


class LoginLimiter:
    """Slows down guessing. It counts in memory, which works because there is one worker."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = Lock()
        self._tries: dict[str, tuple[int, float]] = {}  # address: number of tries, time of the last

    def start_try(self, address: str) -> int:
        """Count a try before its password is checked. Returns 0, or the seconds left to wait."""
        with self._lock:
            now = self._clock()
            self._tries = {
                key: (count, last)
                for key, (count, last) in self._tries.items()
                if now - last < FORGET_AFTER
            }
            count, last = self._tries.get(address, (0, now))
            if count >= FREE_TRIES:
                wait = min(FIRST_WAIT * 2 ** (count - FREE_TRIES), LONGEST_WAIT)
                if now < last + wait:
                    return math.ceil(last + wait - now)
            self._tries[address] = (count + 1, now)
            return 0

    def right_password(self, address: str) -> None:
        """Forget the wrong tries from this address."""
        with self._lock:
            self._tries.pop(address, None)


def too_many_text(wait: int) -> str:
    """What to say after too many wrong passwords."""
    return f"Too many wrong passwords. Try again in {in_words(wait)}."


def new_password_errors(password: str, again: str) -> dict[str, str]:
    """The message for each of the two fields with a mistake."""
    if problem := password_problem(password):
        return {"password": problem}
    if one_form(password) != one_form(again):
        return {"again": "The two passwords are not the same."}
    return {}


def password_problem(password: str) -> str | None:
    """Why this password cannot be used, or None if it can."""
    if len(one_form(password)) < SHORTEST_PASSWORD:
        return f"The password needs at least {SHORTEST_PASSWORD} characters."
    return None


def set_password(settings: Settings, password: str) -> None:
    """Store the password as a hash. The new login key ends every older login."""
    with hashing:
        settings.password_hash = generate_password_hash(one_form(password), method="scrypt")
    settings.login_key = secrets.token_hex(32)


def is_password(settings: Settings, password: str) -> bool:
    """Check a typed password against the stored hash."""
    with hashing:
        return check_password_hash(settings.password_hash, one_form(password))


def log_in(settings: Settings) -> None:
    """Start a fresh session in this browser."""
    session.clear()
    session.permanent = True
    session["login_key"] = settings.login_key


def one_form(password: str) -> str:
    """Phones and PCs can send the same letter as different characters. This makes them equal."""
    return unicodedata.normalize("NFKC", password)
