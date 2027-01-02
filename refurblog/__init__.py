"""RefurbLog keeps track of devices you buy, repair and sell."""

import os
from functools import partial
from pathlib import Path

from flask import Flask

from refurblog.battery import init_battery
from refurblog.checks import init_checks
from refurblog.costs import init_costs
from refurblog.database import get_db, init_database
from refurblog.demo import demo_wanted, init_demo, start_demo
from refurblog.devices import init_devices
from refurblog.import_page import init_import_page
from refurblog.jobs import start_jobs
from refurblog.login import init_login
from refurblog.lots import init_lots
from refurblog.money_page import init_money_page
from refurblog.pages import init_pages
from refurblog.parts import init_parts
from refurblog.photo_files import init_photo_files
from refurblog.photo_store import finish_deletes
from refurblog.photos import init_photos
from refurblog.problems import StartProblem, stopped_app
from refurblog.sales import init_sales
from refurblog.settings_page import init_settings_page
from refurblog.storage import load_secret_key, open_data_dir
from refurblog.updates import update_database

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def create_app(data_dir: Path | None = None) -> Flask:
    """Put the app together. If it cannot start, every page says why."""
    try:
        # This has to come first, because the demo never looks at the real data folder.
        if demo_wanted(os.environ):
            return start_demo(partial(_put_together, is_demo=True))
        return _put_together(data_dir or _chosen_data_dir())
    except StartProblem as problem:
        app = stopped_app(problem)
        app.logger.error("%s", " ".join([problem.message, *problem.steps]), exc_info=problem)
        return app


def _put_together(data_dir: Path, is_demo: bool = False) -> Flask:
    """The app with everything in this folder. Raises StartProblem if it cannot be used."""
    data_dir = open_data_dir(data_dir)
    secret_key = load_secret_key(data_dir)
    photo_dir = open_data_dir(data_dir / "photos")
    db_file = data_dir / "refurblog.db"
    update_database(db_file, data_dir / "backups")

    app = Flask(__name__)
    app.secret_key = secret_key
    # Cookies are shared by all apps on one server, so the name has to be our own.
    app.config["SESSION_COOKIE_NAME"] = "refurblog_session"
    if is_demo:
        init_demo(app)
    init_database(app, db_file)
    init_photo_files(app, photo_dir)
    init_pages(app)
    init_devices(app)
    init_lots(app)
    init_costs(app)
    init_parts(app)
    init_battery(app)
    init_checks(app)
    init_photos(app)
    init_money_page(app)
    init_sales(app)
    init_settings_page(app)
    init_import_page(app)
    init_login(app)
    with app.app_context():
        finish_deletes(get_db())
    start_jobs(app, data_dir, run=not is_demo)
    return app


def _chosen_data_dir() -> Path:
    return Path(os.environ.get("REFURBLOG_DATA") or DEFAULT_DATA_DIR)
