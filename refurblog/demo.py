"""The demo: RefurbLog with made-up devices, in a folder of its own. It never looks at the real data folder.

It starts over every day, because all its dates are about today. Each day gets a whole new app, and the one that
the server knows passes every request on to it. So a page that is being made at midnight still gets all its data
from the day it began.
"""

import atexit
import gc
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

import click
from flask import Flask, current_app, request
from sqlalchemy.exc import DBAPIError
from werkzeug.exceptions import NotFound

from refurblog.database import get_db
from refurblog.demo_data import HOME, fill_demo
from refurblog.device_store import today
from refurblog.login import set_password
from refurblog.models import Settings
from refurblog.problems import StartProblem

DEMO_PASSWORD = "demo-demo"

ON = ("1", "true", "yes", "on")
OFF = ("", "0", "false", "no", "off")

# On many systems the normal place for such folders is in memory.
PLACE = "/var/tmp"

TRY_AGAIN = 60  # seconds after a new day could not be made

# These could show or change something of the real RefurbLog, so the demo does not have them.
LEFT_OUT = (
    "login.change_password",
    "settings_page.save_backup_folder",
    "settings_page.back_up",
    "settings_page.send_test_email",
)

logger = logging.getLogger(__name__)


def demo_wanted(environ: Mapping[str, str]) -> bool:
    """If this has to be the demo. A typing mistake must not open the real data instead, so it stops the start."""
    value = environ.get("REFURBLOG_DEMO", "").strip().lower()
    if value not in ON + OFF:
        raise StartProblem("REFURBLOG_DEMO has to be 1 for the demo, or empty.")
    return value in ON


class DemoFolder(TemporaryDirectory):
    """Goes away when the process that made it stops. Gunicorn can copy that process, and a copy leaves it alone."""

    def __init__(self, place: str | None):
        super().__init__(prefix="refurblog-demo-", dir=place, ignore_cleanup_errors=True, delete=False)
        self._made_by = os.getpid()
        atexit.register(self.cleanup)

    def cleanup(self) -> None:
        if os.getpid() == self._made_by:
            super().cleanup()
            atexit.unregister(self.cleanup)


def new_demo_folder() -> TemporaryDirectory:
    """A new, empty folder that only this user can open."""
    try:
        return DemoFolder(PLACE)
    except OSError:
        return DemoFolder(None)


def start_demo(build: Callable[[Path], Flask]) -> Flask:
    """The demo as an app for the server. `build` puts an app together in a folder, with init_demo in it."""
    try:
        days = DemoDays(build)
    except (OSError, DBAPIError) as error:
        raise StartProblem(
            "RefurbLog cannot make a folder for the demo.",
            [f"Check that {PLACE} can be written to and has free space, then start it again."],
        ) from error
    return days.front


def init_demo(app: Flask) -> None:
    """Make this app look like the demo. It has to come before the login, so that what is left out really is gone."""
    # A cookie of its own, so that the login of the real app in the same browser stays as it is.
    app.config["SESSION_COOKIE_NAME"] = "refurblog_demo_session"
    app.jinja_env.globals.update(is_demo=True, demo_password=DEMO_PASSWORD)
    app.before_request(leave_out)


def leave_out() -> None:
    """Turn some addresses into ones that do not exist."""
    if request.path in {rule.rule for name in LEFT_OUT for rule in current_app.url_map.iter_rules(name)}:
        request.url_rule, request.routing_exception = None, NotFound()


@dataclass
class DemoDay:
    """The demo of one day. `answer` is what the server would call if this was the only one."""

    day: date
    folder: TemporaryDirectory
    app: Flask
    answer: Callable[[dict, Callable], Iterable[bytes]]
    running: int = 0  # requests that still need the folder


class DemoDays:
    """Stands between the server and the demo of today. The first request of a new day makes a new one."""

    def __init__(self, build: Callable[[Path], Flask]):
        self._build = build
        self._making, self._counting = Lock(), Lock()
        self._try_from = 0.0
        self._now = self._make_day()
        self.front = self._now.app
        self.front.wsgi_app = self
        self.front.cli.add_command(new_password)

    def __call__(self, environ: dict, start_response: Callable) -> Iterable[bytes]:
        if not environ.get("PATH_INFO", "").startswith("/static/"):
            self._check_day()
        with self._counting:
            demo = self._now
            demo.running += 1
        try:
            return demo.answer(environ, start_response)
        finally:
            with self._counting:
                demo.running -= 1
                is_over = demo is not self._now and not demo.running
            if is_over:
                demo.folder.cleanup()

    def _check_day(self) -> None:
        """Start over if the day has changed. Requests that come meanwhile wait, and the ones before them go on.

        If that does not work, yesterday goes on for a minute, and nobody waits.
        """
        if not self._is_due():
            return
        with self._making:
            if not self._is_due():  # Another request was faster, also if it did not work there.
                return
            try:
                new = self._make_day()
            except Exception:
                logger.exception("The demo could not start over.")
                self._try_from = monotonic() + TRY_AGAIN
                return
            new.app.secret_key = self._now.app.secret_key  # Nobody has to log in again.
            with self._counting:
                old, self._now = self._now, new
                is_over = not old.running
            if is_over:
                old.folder.cleanup()
            del old
            gc.collect()  # Python would keep the apps of many days until it does this by itself.

    def _is_due(self) -> bool:
        return self._now.day != today() and monotonic() >= self._try_from

    def _make_day(self) -> DemoDay:
        day, folder = today(), new_demo_folder()
        try:
            app = self._build(Path(folder.name))
            with app.app_context():
                password_hash, login_key = _demo_login()
                get_db().add(Settings(id=1, home_currency=HOME, password_hash=password_hash, login_key=login_key))
                fill_demo(get_db(), day)
        except BaseException:
            folder.cleanup()
            raise
        return DemoDay(day, folder, app, app.wsgi_app)


@cache
def _demo_login() -> tuple[str, str]:
    """The hash of the password and the login key. They stay the same on a new day, like the login itself."""
    settings = Settings()
    set_password(settings, DEMO_PASSWORD)
    return settings.password_hash, settings.login_key


@click.command("new-password", help="Not in the demo.")
def new_password() -> None:
    """Without this, the normal command would say that the password is new, and mean only the demo."""
    raise click.ClickException("This is the demo. Start the command without REFURBLOG_DEMO to set a new password.")
