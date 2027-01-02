"""Backs up and updates the database when RefurbLog starts. An import makes its own copy here too."""

import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError

from refurblog.database import make_engine
from refurblog.problems import StartProblem
from refurblog.storage import folder_lock

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
LOCK_WAIT = 5  # seconds to wait for a program that has locked the database


def update_database(db_file: Path, backup_dir: Path, migrations: Path = MIGRATIONS) -> None:
    """Bring the database up to date. An update works completely or changes nothing."""
    config = Config()
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    scripts = ScriptDirectory.from_config(config)

    try:
        with folder_lock(db_file.parent):
            _update(config, scripts, db_file, backup_dir)
    except OSError as error:
        raise _cannot_open(db_file) from error


def copy_database(db_file: Path, target: Path) -> None:
    """Copy the database, also while it is in use, and check the copy. A bad copy is removed."""
    partial = target.with_name(f"{target.name}.partial")
    # mode=rw stops SQLite from making a new, empty database when the file is missing.
    address = f"{db_file.absolute().as_uri()}?mode=rw"
    try:
        partial.touch(mode=0o600)
        with (
            closing(sqlite3.connect(address, uri=True, timeout=LOCK_WAIT)) as source,
            closing(sqlite3.connect(partial)) as copy,
        ):
            # backup() would wait forever for a locked database. Reading first gives up in time.
            source.execute("BEGIN")
            source.execute("SELECT 1 FROM sqlite_master").fetchone()
            source.backup(copy)
            result = copy.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            damage = sqlite3.DatabaseError(f"The copy is damaged: {result}")
            damage.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
            raise damage
        partial.replace(target)
    except Exception:
        partial.unlink(missing_ok=True)
        partial.with_name(f"{partial.name}-journal").unlink(missing_ok=True)
        raise


def copy_before(db_file: Path, backup_dir: Path, what: str) -> Path:
    """Copy the database into the backup folder before something changes it, and return the copy.

    `what` is "before-update" or "before-import", and the name of the copy starts with it.
    """
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    # Copies that were cut off, for example by a power cut, are of no use.
    for leftover in backup_dir.glob(f"{what}-*.db.partial*"):
        leftover.unlink()
    backup = _unused_name(backup_dir, what)
    copy_database(db_file, backup)
    return backup


def keep_newest(backup_dir: Path, what: str, keep: int, new: Path | None = None) -> None:
    """Delete all but the newest copies of copy_before with this `what`. Any other file stays.

    `new` is the copy that was just made. It always stays, also if the clock was set back and others look newer.
    """
    copies = _copies(backup_dir, what)
    for file in sorted(copies, key=lambda file: (file == new, copies[file]), reverse=True)[keep:]:
        file.unlink(missing_ok=True)


def _copies(backup_dir: Path, what: str) -> dict[Path, tuple[str, int]]:
    """Every copy with this `what`, with its time and its number in that second. 10 comes after 9."""
    pattern = re.compile(rf"{re.escape(what)}-([0-9]{{8}}-[0-9]{{6}})(?:-([0-9]+))?\.db")
    matches = {file: pattern.fullmatch(file.name) for file in backup_dir.iterdir()}
    return {file: (match[1], int(match[2] or 1)) for file, match in matches.items() if match}


def _update(config: Config, scripts: ScriptDirectory, db_file: Path, backup_dir: Path) -> None:
    versions, has_tables = _read_state(db_file, backup_dir)
    if versions == set(scripts.get_heads()):
        return
    if not versions <= {script.revision for script in scripts.walk_revisions()}:
        raise StartProblem(
            "This database was made by a newer version of RefurbLog.",
            [
                "Nothing was changed. Start the newer version of RefurbLog again.",
                "To stay on this older version instead, put back the backup from before the update. "
                f"It is in {backup_dir}. Everything you saved after that update will be missing.",
                *_restore_steps(db_file, "that backup"),
            ],
        )
    backup = _save_backup(db_file, backup_dir) if has_tables else None
    _run_updates(config, db_file, backup)


def _read_state(db_file: Path, backup_dir: Path) -> tuple[set[str], bool]:
    """The versions saved in the database, and if it has any tables."""
    if not db_file.exists():
        return set(), False
    if not os.access(db_file, os.R_OK | os.W_OK):
        raise _cannot_open(db_file)
    try:
        with make_engine(db_file).connect() as connection:
            versions = set(MigrationContext.configure(connection).get_current_heads())
            has_tables = connection.exec_driver_sql("SELECT 1 FROM sqlite_master LIMIT 1").first() is not None
    except DBAPIError as error:
        # A locked file is not a damaged one, and the wrong advice could cost data.
        if not _is_damage(error.orig):
            raise _cannot_open(db_file) from error
        raise StartProblem("The database file is damaged.", _damage_steps(db_file, backup_dir)) from error
    return versions, has_tables


def _is_damage(error: BaseException | None) -> bool:
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _save_backup(db_file: Path, backup_dir: Path) -> Path:
    try:
        return copy_before(db_file, backup_dir, "before-update")
    except (OSError, sqlite3.Error) as error:
        if _is_damage(error):
            steps = [
                "The database itself may be damaged, so do not keep using it with an older version of RefurbLog.",
                *_damage_steps(db_file, backup_dir),
            ]
        else:
            steps = [
                f"Make sure that the disk is not full, that RefurbLog can write to {backup_dir}, "
                "and that no other program uses the database. Then start RefurbLog again.",
                "If that does not help, go back to the version of RefurbLog you used before.",
            ]
        raise StartProblem(
            "RefurbLog could not save a backup, so it did not start the update. Nothing was changed.",
            steps,
        ) from error


def _unused_name(backup_dir: Path, what: str) -> Path:
    """A name with the date and time. Another one in the same second gets the next number.

    A lower number can be free again, but this copy would then look older than the others.
    """
    second = f"{datetime.now():%Y%m%d-%H%M%S}"
    last = max((number for time, number in _copies(backup_dir, what).values() if time == second), default=0)
    return backup_dir / f"{what}-{second}{f'-{last + 1}' if last else ''}.db"


def _run_updates(config: Config, db_file: Path, backup: Path | None) -> None:
    """Run the missing updates in one transaction."""
    try:
        if not db_file.exists():
            db_file.touch(mode=0o600)
        # With links switched on, rebuilding a table would delete the rows that link to it.
        with make_engine(db_file, foreign_keys=False).begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            broken = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
            if broken:
                raise RuntimeError(f"The update left rows that link to nothing: {broken}")
    except Exception as error:
        steps = [
            "Make sure that the disk is not full and that no other program uses the database. "
            "Then start RefurbLog again. Its log says what went wrong.",
        ]
        if backup:
            steps += [
                "If that does not help, go back to the version of RefurbLog you used before, and start it.",
                "If that does not help either, put back the backup from before the update.",
                *_restore_steps(db_file, str(backup)),
            ]
        raise StartProblem(
            "RefurbLog could not update its database. The update was undone, so your data is as it was before.",
            steps,
        ) from error


def _damage_steps(db_file: Path, backup_dir: Path) -> list[str]:
    if any(backup_dir.glob("*.db")):
        return [
            f"Look in {backup_dir} for your newest backup, a file that ends in .db.",
            *_restore_steps(db_file, "that backup"),
        ]
    return [
        f"There is no backup in {backup_dir}. If you have your own copy of the database, use that file.",
        *_restore_steps(db_file, "that file"),
        "Without a copy, only move the damaged file away. RefurbLog then starts with an empty database.",
    ]


def _restore_steps(db_file: Path, backup: str) -> list[str]:
    # SQLite would mix an old journal file into the backup, so it has to move away too.
    return [
        f"Stop RefurbLog. Move {db_file} to another folder and keep it. "
        f"If there is a file named {db_file.name}-journal beside it, move that too.",
        f"Copy {backup} to {db_file}, then start RefurbLog again.",
    ]


def _cannot_open(db_file: Path) -> StartProblem:
    return StartProblem(
        f"RefurbLog cannot open its database: {db_file}",
        [
            "Give the user that runs RefurbLog write access to that file.",
            "Close any other program that uses it, then start RefurbLog again.",
        ],
    )
