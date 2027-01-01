"""The connection to the database, with one session per request."""

from pathlib import Path

from flask import Flask, current_app, g
from sqlalchemy import URL, Engine, NullPool, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from refurblog.models import Settings


def make_engine(db_file: Path, foreign_keys: bool = True) -> Engine:
    """Connect to a database file. Table changes are part of the transaction too."""
    engine = create_engine(
        URL.create("sqlite", database=str(db_file)),
        connect_args={"autocommit": False},
        hide_parameters=True,  # An error goes to the log, and the values can be a password hash or a serial number.
        poolclass=NullPool,
    )

    @event.listens_for(engine, "connect")
    def set_foreign_keys(connection, _record):
        # SQLite ignores this setting inside a transaction, so step outside for a moment.
        connection.autocommit = True
        connection.execute(f"PRAGMA foreign_keys = {'ON' if foreign_keys else 'OFF'}")
        connection.autocommit = False

    return engine


def init_database(app: Flask, db_file: Path) -> None:
    """Give the app its database. Every request closes its own session."""
    app.extensions["refurblog_sessions"] = sessionmaker(make_engine(db_file))

    @app.teardown_appcontext
    def close_session(_error):
        session = g.pop("db", None)
        if session is not None:
            session.close()


def get_db() -> Session:
    """The session of this request."""
    if "db" not in g:
        g.db = current_app.extensions["refurblog_sessions"]()
    return g.db


def get_settings() -> Settings | None:
    """The settings, or None before the first start is done."""
    return get_db().get(Settings, 1)


def home_currency() -> str:
    """The currency that totals are shown in. Only for pages that need a login."""
    return get_settings().home_currency
