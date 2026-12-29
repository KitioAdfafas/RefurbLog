import shutil
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from conftest import add_device, migrations_up_to
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from refurblog import create_app
from refurblog.database import get_db, get_settings, make_engine
from refurblog.models import Base, Device, Lot, Settings
from refurblog.problems import StartProblem
from refurblog.sums import device_sums, lot_sums
from refurblog.updates import MIGRATIONS, copy_database, update_database

MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = {down_revision!r}


def upgrade():
{body}
"""

FIRST_TABLES = """
    op.create_table("lots", sa.Column("id", sa.Integer, primary_key=True), sa.Column("name", sa.String))
    op.create_table(
        "devices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String),
        sa.Column("lot_id", sa.Integer, sa.ForeignKey("lots.id", ondelete="CASCADE")),
    )
"""

REBUILD_LOTS_TABLE = """
    with op.batch_alter_table("lots", recreate="always") as lots:
        lots.add_column(sa.Column("seller", sa.String))
"""

ADD_COLUMN_DELETE_DEVICES_THEN_CRASH = """
    op.add_column("devices", sa.Column("color", sa.String))
    op.execute("DELETE FROM devices")
    raise RuntimeError("something broke halfway")
"""

SLOW_UPDATE = """
    import time
    time.sleep(0.3)
    op.add_column("devices", sa.Column("color", sa.String))
"""

DELETE_ONLY_THE_LOT = """
    op.execute("DELETE FROM lots")
"""


class OldDatabase:
    """A made-up database at version 0001, with one lot and the devices A and B."""

    def __init__(self, folder):
        self.db_file = folder / "refurblog.db"
        self.backup_dir = folder / "backups"
        self.migrations = folder / "migrations"
        (self.migrations / "versions").mkdir(parents=True)
        shutil.copy(MIGRATIONS / "env.py", self.migrations)
        self._write("0001", None, FIRST_TABLES)
        update_database(self.db_file, self.backup_dir, self.migrations)
        run(self.db_file, "INSERT INTO lots (id, name) VALUES (1, 'Lot')")
        run(self.db_file, "INSERT INTO devices (name, lot_id) VALUES ('A', 1), ('B', 1)")

    def add_update(self, body):
        self._write("0002", "0001", body)

    def _write(self, revision, down_revision, body):
        text = MIGRATION.format(revision=revision, down_revision=down_revision, body=body)
        (self.migrations / f"versions/{revision}.py").write_text(text)


@pytest.fixture
def old(tmp_path):
    return OldDatabase(tmp_path)


def run(db_file, command):
    with closing(sqlite3.connect(db_file)) as connection, connection:
        return connection.execute(command).fetchall()


def version(db_file):
    [(number,)] = run(db_file, "SELECT version_num FROM alembic_version")
    return number


def newest_version():
    return ScriptDirectory(str(MIGRATIONS)).get_current_head()


def set_version(db_file, number):
    run(db_file, f"UPDATE alembic_version SET version_num = '{number}'")


def devices(db_file):
    return [name for (name,) in run(db_file, "SELECT name FROM devices ORDER BY name")]


def device_columns(db_file):
    return [column[1] for column in run(db_file, "PRAGMA table_info(devices)")]


def test_first_start_makes_the_database_without_a_backup(data_dir):
    create_app(data_dir)
    assert (data_dir / "refurblog.db").exists()
    assert not list(data_dir.glob("backups/*"))


def test_second_start_changes_nothing(data_dir):
    create_app(data_dir)
    before = (data_dir / "refurblog.db").read_bytes()
    create_app(data_dir)
    assert (data_dir / "refurblog.db").read_bytes() == before
    assert not list(data_dir.glob("backups/*"))


def test_update_backs_up_first_and_keeps_every_row(old):
    old.add_update(REBUILD_LOTS_TABLE)
    update_database(old.db_file, old.backup_dir, old.migrations)
    [copy] = old.backup_dir.glob("before-update-*.db")
    assert (version(old.db_file), devices(old.db_file)) == ("0002", ["A", "B"])
    assert (version(copy), devices(copy)) == ("0001", ["A", "B"])


@pytest.mark.parametrize("body", [ADD_COLUMN_DELETE_DEVICES_THEN_CRASH, DELETE_ONLY_THE_LOT])
def test_broken_update_changes_nothing(old, body):
    old.add_update(body)
    columns = device_columns(old.db_file)
    with pytest.raises(StartProblem) as stopped:
        update_database(old.db_file, old.backup_dir, old.migrations)
    assert (version(old.db_file), devices(old.db_file)) == ("0001", ["A", "B"])
    assert device_columns(old.db_file) == columns
    [copy] = old.backup_dir.glob("before-update-*.db")
    assert copy.name in " ".join(stopped.value.steps)


def test_no_backup_means_no_update(old):
    old.add_update(REBUILD_LOTS_TABLE)
    old.backup_dir.write_text("a file is in the way")
    with pytest.raises(StartProblem, match="did not start the update"):
        update_database(old.db_file, old.backup_dir, old.migrations)
    assert version(old.db_file) == "0001"


# SQLite notices a fully lost page by itself. Half a page is only found by checking the copy.
@pytest.mark.parametrize("lost", ["whole page", "half a page"])
def test_damaged_backup_is_removed_and_stops_the_update(old, lost):
    old.add_update(REBUILD_LOTS_TABLE)
    [(page_size,)] = run(old.db_file, "PRAGMA page_size")
    [(page,)] = run(old.db_file, "SELECT rootpage FROM sqlite_master WHERE name = 'devices'")
    size = page_size if lost == "whole page" else page_size // 2
    with old.db_file.open("r+b") as file:
        file.seek(page * page_size - size)
        file.write(bytes(size))
    before = old.db_file.read_bytes()
    with pytest.raises(StartProblem, match="did not start the update") as stopped:
        update_database(old.db_file, old.backup_dir, old.migrations)
    assert "The database itself may be damaged" in stopped.value.steps[0]
    assert old.db_file.read_bytes() == before
    assert not list(old.backup_dir.iterdir())


def test_new_backup_never_replaces_an_older_one(old):
    old.add_update(REBUILD_LOTS_TABLE)
    old.backup_dir.mkdir()
    # The same name can come up twice, for example when a server's clock was set back.
    soon = [datetime.now() + timedelta(seconds=n) for n in range(10)]
    older = [old.backup_dir / f"before-update-{time:%Y%m%d-%H%M%S}.db" for time in soon]
    for file in older:
        file.write_text("an older backup")
    update_database(old.db_file, old.backup_dir, old.migrations)
    assert all(file.read_text() == "an older backup" for file in older)
    [copy] = set(old.backup_dir.glob("before-update-*.db")) - set(older)
    assert devices(copy) == ["A", "B"]


def test_two_starts_at_once_update_only_once(old):
    old.add_update(SLOW_UPDATE)
    with ThreadPoolExecutor() as pool:
        starts = [pool.submit(update_database, old.db_file, old.backup_dir, old.migrations) for _ in range(2)]
    assert [start.exception() for start in starts] == [None, None]
    [copy] = old.backup_dir.iterdir()
    assert (version(copy), version(old.db_file)) == ("0001", "0002")


def test_update_blocked_by_another_program_says_so(old):
    old.add_update(REBUILD_LOTS_TABLE)
    with closing(sqlite3.connect(old.db_file)) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(StartProblem, match="could not update") as stopped:
            update_database(old.db_file, old.backup_dir, old.migrations)
    assert "no other program uses the database" in stopped.value.steps[0]
    assert (version(old.db_file), devices(old.db_file)) == ("0001", ["A", "B"])


def test_leftovers_of_an_interrupted_backup_are_removed(old):
    old.add_update(REBUILD_LOTS_TABLE)
    old.backup_dir.mkdir()
    for name in ("before-update-20260101-120000.db.partial", "before-update-20260101-120000.db.partial-journal"):
        (old.backup_dir / name).write_text("half a copy")
    (old.backup_dir / "my own copy.partial").write_text("not made by RefurbLog")
    update_database(old.db_file, old.backup_dir, old.migrations)
    [copy] = old.backup_dir.glob("before-update-*")
    assert version(copy) == "0001"
    assert (old.backup_dir / "my own copy.partial").exists()


def test_copying_a_locked_database_does_not_wait_forever(old, monkeypatch):
    monkeypatch.setattr("refurblog.updates.LOCK_WAIT", 0.1)
    with closing(sqlite3.connect(old.db_file)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            copy_database(old.db_file, old.db_file.with_name("copy.db"))
    assert not list(old.db_file.parent.glob("copy.db*"))


def test_failed_copy_leaves_nothing_behind(tmp_path):
    # SQLite can leave its journal behind when the disk is full.
    (tmp_path / "copy.db.partial-journal").write_text("left behind")
    with pytest.raises(sqlite3.OperationalError):
        copy_database(tmp_path / "missing.db", tmp_path / "copy.db")
    assert not list(tmp_path.iterdir())


def test_database_from_a_newer_version_is_left_alone(data_dir):
    create_app(data_dir)
    set_version(data_dir / "refurblog.db", "9999")
    before = (data_dir / "refurblog.db").read_bytes()
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503 and "newer version of RefurbLog" in page.text
    assert (data_dir / "refurblog.db").read_bytes() == before
    # Copying a backup over the newer database would destroy the only copy of the newer data.
    assert f"Move {data_dir / 'refurblog.db'} to another folder" in page.text
    assert "refurblog.db-journal" in page.text


def test_damaged_database_is_explained(data_dir):
    (data_dir / "refurblog.db").write_bytes(b"not a database" * 100)
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503 and "database file is damaged" in page.text
    assert f"There is no backup in {data_dir / 'backups'}" in page.text


def test_damaged_database_with_a_backup_points_to_it(data_dir):
    (data_dir / "refurblog.db").write_bytes(b"not a database" * 100)
    (data_dir / "backups").mkdir()
    (data_dir / "backups/before-update-20260101-120000.db").touch()
    page = create_app(data_dir).test_client().get("/")
    assert "newest backup" in page.text and "There is no backup" not in page.text


def test_database_that_cannot_be_opened_is_not_called_damaged(data_dir):
    (data_dir / "refurblog.db").mkdir()
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503
    assert "RefurbLog cannot open its database" in page.text and "damaged" not in page.text


def test_read_only_database_is_explained(data_dir):
    create_app(data_dir)
    (data_dir / "refurblog.db").chmod(0o400)
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503 and "RefurbLog cannot open its database" in page.text


def test_empty_database_file_counts_as_a_first_start(data_dir):
    (data_dir / "refurblog.db").touch()
    create_app(data_dir)
    assert version(data_dir / "refurblog.db") == newest_version()


def test_database_and_backups_are_private(old):
    old.add_update(REBUILD_LOTS_TABLE)
    update_database(old.db_file, old.backup_dir, old.migrations)
    [copy] = old.backup_dir.iterdir()
    assert [stat.S_IMODE(file.stat().st_mode) for file in (old.db_file, copy)] == [0o600, 0o600]


def test_data_folder_name_can_have_special_characters(tmp_path):
    folder = tmp_path / "100% my #1 data?"
    create_app(folder)
    assert version(folder / "refurblog.db") == newest_version()
    copy_database(folder / "refurblog.db", folder / "copy.db")
    assert version(folder / "copy.db") == newest_version()


def test_tables_match_the_migrations(data_dir):
    create_app(data_dir)
    with make_engine(data_dir / "refurblog.db").connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_rules_match_the_migrations(data_dir):
    # The comparison above does not look at these.
    create_app(data_dir)
    from_models = create_engine("sqlite://")
    Base.metadata.create_all(from_models)
    from_migrations = make_engine(data_dir / "refurblog.db")
    for table in Base.metadata.tables:
        rules = [
            sorted((rule["name"], rule["sqltext"]) for rule in inspect(engine).get_check_constraints(table))
            for engine in (from_models, from_migrations)
        ]
        assert rules[0] == rules[1]


def test_update_to_lots_keeps_every_device(tmp_path):
    db_file, backups = tmp_path / "refurblog.db", tmp_path / "backups"
    update_database(db_file, backups, migrations_up_to("0002", tmp_path))
    names = (
        "form_key, number, got_on, status, type, brand, model, serial, cpu, ram_gb, drive_type, drive_gb, "
        "condition, grade, charger, battery_health, note"
    )
    full = "'20261224-01', '2026-12-24', 'sold', 'laptop', 'Dell', 'L5430', 'S1', 'i5', 16, 'ssd', 256, 'dead', 'B', 1, 80, 'n'"
    short = "NULL, NULL, 'on_the_way', 'phone', '', 'A52', '', '', NULL, NULL, NULL, 'untested', NULL, NULL, NULL, ''"
    run(db_file, "INSERT INTO settings (id, password_hash, login_key, home_currency) VALUES (1, 'hash', 'key', 'MKD')")
    run(db_file, "INSERT INTO number_days (day, last) VALUES ('2026-12-24', 1)")
    run(db_file, f"INSERT INTO devices ({names}) VALUES ('a', {full}), ('b', {short}), ('c', {short})")
    run(db_file, "DELETE FROM devices WHERE id = 3")
    tables = ("devices", "settings", "number_days")
    before = {table: run(db_file, f"SELECT * FROM {table}") for table in tables}
    assert len(before["devices"]) == 2

    update_database(db_file, backups, migrations_up_to("0003", tmp_path))

    after = {table: run(db_file, f"SELECT * FROM {table}") for table in tables}
    assert device_columns(db_file)[-5:] == ["lot_id", "price_cents", "currency", "rate", "bought_on"]
    assert after == before | {"devices": [device + (None,) * 5 for device in before["devices"]]}
    [copy] = backups.iterdir()
    assert (version(copy), version(db_file)) == ("0002", "0003")
    assert {table: run(copy, f"SELECT * FROM {table}") for table in tables} == before
    # The id of the deleted device does not come back.
    run(db_file, f"INSERT INTO devices ({names}) VALUES ('d', {short})")
    assert run(db_file, "SELECT max(id) FROM devices") == [(4,)]


DEVICE_0003 = (
    "form_key, number, got_on, status, type, brand, model, serial, cpu, condition, note, "
    "lot_id, price_cents, currency, rate, bought_on"
)


def database_with_lots(folder):
    """A database at version 0003, with a lot of two devices and two single ones."""
    db_file = folder / "refurblog.db"
    update_database(db_file, folder / "backups", migrations_up_to("0003", folder))
    rows = (
        "'20261224-01', '2026-12-24', 'ready', 'laptop', 'Dell', 'L5430', 'S1', 'i5', 'working', 'n', 1, 6001, NULL, NULL, NULL",
        "NULL, NULL, 'on_the_way', 'laptop', '', 'E5430', '', '', 'untested', '', 1, 5999, NULL, NULL, NULL",
        "'20261224-02', '2026-12-24', 'kept', 'phone', '', 'A52', '', '', 'dead', '', NULL, 738000, 'MKD', 61500000, '2026-12-20'",
        "'20261224-03', '2026-12-24', 'testing', 'tablet', '', 'Tab', '', '', 'partly', '', NULL, NULL, NULL, NULL, NULL",
    )
    for command in (
        "INSERT INTO settings (id, password_hash, login_key, home_currency) VALUES (1, 'hash', 'key', 'MKD')",
        "INSERT INTO number_days (day, last) VALUES ('2026-12-24', 3)",
        "INSERT INTO last_rates (currency, rate) VALUES ('EUR', 61500000)",
        "INSERT INTO lots (form_key, name, bought_from, bought_on, total_cents, currency, rate, note) "
        "VALUES ('l', 'Lot', 'Shop', '2026-12-20', 12000, 'EUR', 61500000, 'n')",
        "INSERT INTO lots (form_key, name, bought_from, bought_on, currency, rate, note) "
        "VALUES ('m', 'Gone', '', '2026-12-20', 'EUR', 1, '')",
        *(f"INSERT INTO devices ({DEVICE_0003}) VALUES ('{key}', {row})" for key, row in zip("abcd", rows)),
        f"INSERT INTO devices ({DEVICE_0003}) VALUES ('e', {rows[1]})",
        "DELETE FROM devices WHERE id = 5",
        "DELETE FROM lots WHERE id = 2",
    ):
        run(db_file, command)
    return db_file


def all_rows(db_file):
    tables = ("devices", "lots", "last_rates", "settings", "number_days")
    return {table: run(db_file, f"SELECT * FROM {table}") for table in tables}


def test_update_to_costs_keeps_every_lot_and_device(tmp_path):
    db_file = database_with_lots(tmp_path)
    before = all_rows(db_file)
    assert (len(before["devices"]), len(before["lots"])) == (4, 1)

    update_database(db_file, tmp_path / "backups", migrations_up_to("0004", tmp_path))

    assert device_columns(db_file)[-7:] == [
        "expected_cents", "expected_currency", "expected_rate", "sold_cents", "sold_currency", "sold_rate", "sold_on",
    ]
    assert all_rows(db_file) == before | {"devices": [device + (None,) * 7 for device in before["devices"]]}
    assert run(db_file, "SELECT * FROM costs") == []
    [copy] = (tmp_path / "backups").iterdir()
    assert (version(copy), version(db_file)) == ("0003", "0004")
    assert all_rows(copy) == before
    # The ids of the deleted device and lot do not come back.
    run(db_file, "INSERT INTO lots (form_key, name, bought_from, bought_on, currency, rate, note) "
        "VALUES ('n', 'New', '', '2026-12-25', 'EUR', 1, '')")
    run(db_file, f"INSERT INTO devices ({DEVICE_0003}) VALUES ('f', NULL, NULL, 'bought', 'phone', '', 'New', "
        "'', '', 'untested', '', NULL, NULL, NULL, NULL, NULL)")
    assert run(db_file, "SELECT max(id) FROM devices") == [(6,)]
    assert run(db_file, "SELECT max(id) FROM lots") == [(3,)]


def test_sold_device_without_a_sale_stops_the_update(tmp_path):
    # No page could ever save this. If it is there anyway, nothing is guessed and nothing is lost.
    db_file = database_with_lots(tmp_path)
    run(db_file, "UPDATE devices SET status = 'sold' WHERE id = 3")
    before = all_rows(db_file)
    with pytest.raises(StartProblem):
        update_database(db_file, tmp_path / "backups", migrations_up_to("0004", tmp_path))
    assert (version(db_file), all_rows(db_file)) == ("0003", before)


def database_with_sales(folder):
    """The same database at version 0004, with costs, an expected price and a sale."""
    db_file = database_with_lots(folder)
    update_database(db_file, folder / "backups", migrations_up_to("0004", folder))
    names = "form_key, kind, amount_cents, currency, rate, spent_on, note, device_id, lot_id"
    for command in (
        f"INSERT INTO costs ({names}) VALUES ('a', 'shipping', 2000, 'EUR', 61500000, '2026-12-21', 'n', NULL, 1)",
        f"INSERT INTO costs ({names}) VALUES ('b', 'fees', 30000, 'MKD', 1000000, '2026-12-22', '', 3, NULL)",
        f"INSERT INTO costs ({names}) VALUES ('c', 'supplies', 999, 'USD', 56900000, '2026-12-23', '', NULL, NULL)",
        f"INSERT INTO costs ({names}) VALUES ('d', 'other', 1, 'EUR', 1, '2026-12-23', '', NULL, NULL)",
        "DELETE FROM costs WHERE id = 4",
        "UPDATE devices SET expected_cents = 15000, expected_currency = 'EUR', expected_rate = 61500000 WHERE id = 2",
        "UPDATE devices SET status = 'sold', sold_cents = 12000, sold_currency = 'EUR', sold_rate = 61000000, "
        "sold_on = '2026-12-25' WHERE id = 1",
    ):
        run(db_file, command)
    return db_file


def test_update_to_parts_keeps_everything(tmp_path):
    db_file, backups = database_with_sales(tmp_path), tmp_path / "backups"
    old_tables = [name for (name,) in run(db_file, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    old_tables.remove("alembic_version")

    def rows(file):
        # The last ids are in here too, so no id of something deleted can come back.
        return {table: run(file, f"SELECT * FROM {table} ORDER BY 1") for table in old_tables}

    def rules(file):
        return run(file, "SELECT name, sql FROM sqlite_master WHERE tbl_name NOT LIKE 'part%' ORDER BY name")

    before, rules_before, backups_before = rows(db_file), rules(db_file), set(backups.iterdir())
    assert [len(before[table]) for table in ("devices", "lots", "costs")] == [4, 1, 3]
    assert before["sqlite_sequence"] == [("costs", 4), ("devices", 5), ("lots", 2)]

    update_database(db_file, backups, migrations_up_to("0005", tmp_path))

    assert rows(db_file) == before and rules(db_file) == rules_before
    assert run(db_file, "SELECT * FROM parts") == run(db_file, "SELECT * FROM part_moves") == []
    [copy] = set(backups.iterdir()) - backups_before
    assert (version(copy), version(db_file)) == ("0004", "0005")
    assert rows(copy) == before


def database_with_parts(folder):
    """The same database at version 0005, with parts that moved and a device in the For parts pile."""
    db_file = database_with_sales(folder)
    update_database(db_file, folder / "backups", migrations_up_to("0005", folder))
    names = (
        "form_key, name, kind, health, state, state_on, price_cents, currency, rate, shop_url, device_id, buyer_told, "
        "sold_cents, sold_currency, sold_rate"
    )
    rows = (
        "'a', 'SSD', 'drive', 'good', 'installed', '2026-12-26', NULL, NULL, NULL, '', 2, 0, NULL, NULL, NULL",
        "'b', 'Battery', 'battery', 'weak', 'to_order', '2026-12-26', 3500, 'EUR', 61500000, 'https://a.b', 3, 1, "
        "NULL, NULL, NULL",
        "'c', 'RAM', 'ram', 'dead', 'sold', '2026-12-27', NULL, NULL, NULL, '', NULL, 0, 500, 'EUR', 61500000",
        "'d', 'Gone', 'other', 'good', 'in_stock', '2026-12-27', NULL, NULL, NULL, '', NULL, 0, NULL, NULL, NULL",
    )
    moves = "part_id, device_id, price_cents, currency, rate, taken_on"
    for command in (
        "UPDATE devices SET status = 'for_parts' WHERE id = 4",
        *(f"INSERT INTO parts ({names}) VALUES ({row})" for row in rows),
        "DELETE FROM parts WHERE id = 4",
        f"INSERT INTO part_moves ({moves}) VALUES (1, 4, 1500, 'EUR', 61500000, '2026-12-26')",
        f"INSERT INTO part_moves ({moves}) VALUES (3, 4, 200, 'EUR', 61500000, '2026-12-26')",
    ):
        run(db_file, command)
    return db_file


def test_update_to_checks_and_photos_keeps_everything(tmp_path):
    db_file, backups = database_with_parts(tmp_path), tmp_path / "backups"
    old_tables = [name for (name,) in run(db_file, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    old_tables.remove("alembic_version")

    def rows(file):
        # The last ids are in here too, so no id of something deleted can come back.
        return {table: run(file, f"SELECT * FROM {table} ORDER BY 1") for table in old_tables}

    def rules(file):
        return run(file, "SELECT name, sql FROM sqlite_master WHERE tbl_name NOT IN ('checks', 'photos') ORDER BY name")

    before, rules_before, backups_before = rows(db_file), rules(db_file), set(backups.iterdir())
    assert [len(before[table]) for table in ("devices", "lots", "costs", "parts", "part_moves")] == [4, 1, 3, 3, 2]
    assert before["sqlite_sequence"] == [("costs", 4), ("devices", 5), ("lots", 2), ("part_moves", 2), ("parts", 4)]

    update_database(db_file, backups, migrations_up_to("0006", tmp_path))

    assert rows(db_file) == before and rules(db_file) == rules_before
    assert run(db_file, "SELECT * FROM checks") == run(db_file, "SELECT * FROM photos") == []
    [copy] = set(backups.iterdir()) - backups_before
    assert (version(copy), version(db_file)) == ("0005", "0006")
    assert rows(copy) == before


def database_with_photos(folder):
    """The same database at version 0006, with a plain single device, checks and photos."""
    db_file = database_with_parts(folder)
    update_database(db_file, folder / "backups", migrations_up_to("0006", folder))
    single = (
        "'20261224-04', '2026-12-24', 'ready', 'laptop', 'Acer', 'Aspire 3', '', '', 'working', '', "
        "NULL, 5000, 'EUR', 61500000, '2026-12-23'"
    )
    (folder / "photos").mkdir()
    for name in "ab":
        (folder / f"photos/{name * 32}.jpg").write_bytes(f"photo {name}".encode())
    for command in (
        f"INSERT INTO devices ({DEVICE_0003}) VALUES ('g', {single})",
        "UPDATE number_days SET last = 4",
        "UPDATE devices SET battery_health = 85, ram_gb = 8, drive_type = 'ssd', drive_gb = 256, grade = 'B', "
        "charger = 0 WHERE id = 6",
        "INSERT INTO checks (device_id, item, result, note, checked_on) VALUES "
        "(1, 'battery', 'pass', 'holds 2 hours', '2026-12-26'), (1, 'wiped', 'done', '', '2026-12-26'), "
        "(6, 'screen', 'not_tested', 'later', NULL), (6, 'sound', 'fail', '', '2026-12-27')",
        "DELETE FROM checks WHERE id = 4",
        "INSERT INTO photos (form_key, device_id, file_name, position) VALUES "
        f"('a', 1, '{'a' * 32}.jpg', 2), ('b', 1, '{'b' * 32}.jpg', 1), ('c', 6, '{'c' * 32}.jpg', 1)",
        "DELETE FROM photos WHERE id = 3",
    ):
        run(db_file, command)
    return db_file


def test_update_to_reminders_and_backups_keeps_everything(tmp_path):
    db_file, backups = database_with_photos(tmp_path), tmp_path / "backups"
    old_tables = [name for (name,) in run(db_file, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    old_tables.remove("alembic_version")

    def rows(file):
        # The last ids are in here too, so no id of something deleted can come back.
        return {table: run(file, f"SELECT * FROM {table} ORDER BY 1") for table in old_tables}

    def rules(file):
        return dict(run(file, "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))

    def photos():
        return {file.name: file.read_bytes() for file in (tmp_path / "photos").iterdir()}

    before, rules_before, photos_before = rows(db_file), rules(db_file), photos()
    backups_before = set(backups.iterdir())
    assert {table: len(before[table]) for table in old_tables if table != "sqlite_sequence"} == {
        "settings": 1, "number_days": 1, "last_rates": 1, "lots": 1, "devices": 5, "costs": 3, "parts": 3,
        "part_moves": 2, "checks": 3, "photos": 2,
    }
    assert before["sqlite_sequence"] == [
        ("checks", 4), ("costs", 4), ("devices", 6), ("lots", 2), ("part_moves", 2), ("parts", 4), ("photos", 3),
    ]

    update_database(db_file, backups, migrations_up_to("0007", tmp_path))

    # Nothing is made up: no percentage, no date, no backup and no email.
    new_settings = (1, 3, "", None, None, "", None, None, "")
    new_device = (None, None, 1, None)
    assert rows(db_file) == before | {
        "settings": [row + new_settings for row in before["settings"]],
        "devices": [row + new_device for row in before["devices"]],
    }
    # SQLite puts all new columns at one place in the text of a table. Everything around them is as before.
    rules_after = rules(db_file)
    assert rules_after.keys() == rules_before.keys()
    for name, sql in rules_before.items():
        if name in ("settings", "devices"):
            longer, added = rules_after[name], len(rules_after[name]) - len(sql)
            assert sql in {longer[:place] + longer[place + added:] for place in range(len(sql) + 1)}
        else:
            assert rules_after[name] == sql
    [copy] = set(backups.iterdir()) - backups_before
    assert (version(copy), version(db_file)) == ("0006", "0007")
    assert (rows(copy), rules(copy)) == (before, rules_before)

    app = create_app(tmp_path)
    assert photos() == photos_before
    with app.app_context():
        sums = device_sums(get_db().scalars(select(Device)).all(), "MKD")
        lot = lot_sums(get_db().get(Lot, 1), "MKD")
    # Worked out by hand. The lot is 7,380 MKD, split into 3,690.62 and 3,689.38, and each device has half of
    # the shipping of 1,230. The parts that left device 4 took 922.50 and 123 with them, and the first is in device 2.
    assert {device_id: device.cost for device_id, device in sums.items()} == {
        1: 430562, 2: 522688, 3: 768000, 4: -104550, 6: 307500,
    }
    assert {device_id: device.profit for device_id, device in sums.items()} == {
        1: 301438, 2: None, 3: None, 4: None, 6: None,
    }
    assert sums[2].expected_profit == 922500 - 522688
    assert (lot.paid, lot.got_back, lot.profit, lot.sold) == (953250, 732000, 301438, 1)


def test_new_install_starts_without_a_battery_and_with_the_normal_waiting_times(app, data_dir, owner):
    add_device(owner)
    [settings] = run(data_dir / "refurblog.db", f"SELECT {SETTINGS_0007} FROM settings")
    assert settings == (1, 3, "", None, None, "", None, None, "")
    [device] = run(data_dir / "refurblog.db", f"SELECT {DEVICE_0007} FROM devices")
    assert device == (None, None, 1, None)
    assert not list(data_dir.glob("backups/*"))


SETTINGS_0007 = (
    "low_wait_days, high_wait_months, backup_folder, backup_tried_at, backup_ok_at, backup_problem, "
    "email_tried_at, email_sent_on, email_problem"
)
DEVICE_0007 = "battery_percent, battery_on, remind, emailed_on"
DAY = "2026-12-29"


def save_raw(db, table, values):
    """Change a row past every check of the app, so that only the database can refuse it."""
    db.add(Settings(password_hash="hash", login_key="key", home_currency="EUR"))
    db.add(Device(form_key="a", number="20261229-01", status="ready", type="laptop", model="E5430"))
    db.commit()
    changes = ", ".join(f"{column} = :{column}" for column in values)
    db.execute(text(f"UPDATE {table} SET {changes}"), values)


@pytest.mark.parametrize(("table", "wrong", "rule"), [
    ("devices", {"battery_percent": 101, "battery_on": DAY}, "battery_percent"),
    ("devices", {"battery_percent": -1, "battery_on": DAY}, "battery_percent"),
    ("devices", {"battery_percent": 50}, "battery"),
    ("devices", {"battery_on": DAY}, "battery"),
    ("settings", {"low_wait_days": 0}, "low_wait_days"),
    ("settings", {"low_wait_days": 31}, "low_wait_days"),
    ("settings", {"high_wait_months": 0}, "high_wait_months"),
    ("settings", {"high_wait_months": 13}, "high_wait_months"),
])
def test_database_refuses_impossible_reminders(db, table, wrong, rule):
    with pytest.raises(IntegrityError, match=rf"CHECK constraint failed: ck_{table}_{rule}\n"):
        save_raw(db, table, wrong)


@pytest.mark.parametrize(("table", "values"), [
    ("devices", {"battery_percent": 0, "battery_on": DAY}),
    ("devices", {"battery_percent": 100, "battery_on": DAY}),
    ("settings", {"low_wait_days": 1, "high_wait_months": 1}),
    ("settings", {"low_wait_days": 30, "high_wait_months": 12}),
])
def test_database_takes_the_lowest_and_highest_numbers(db, table, values):
    save_raw(db, table, values)


def test_links_between_tables_are_enforced(old):
    with make_engine(old.db_file).connect() as connection, pytest.raises(IntegrityError):
        connection.exec_driver_sql("INSERT INTO devices (name, lot_id) VALUES ('C', 99)")


def test_settings_has_only_one_row(app):
    with app.app_context():
        assert get_settings() is None
        get_db().add(Settings(password_hash="hash", login_key="key", home_currency="MKD"))
        get_db().commit()
    with app.app_context():
        assert (get_settings().id, get_settings().home_currency) == (1, "MKD")
        get_db().add(Settings(id=2, password_hash="hash", login_key="key", home_currency="EUR"))
        with pytest.raises(IntegrityError):
            get_db().commit()


def test_each_request_has_its_own_session(app):
    with app.app_context():
        first = get_db()
        assert get_db() is first
    with app.app_context():
        assert get_db() is not first
