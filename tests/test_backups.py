import errno
import os
import shutil
import sqlite3
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
from threading import Event
from time import sleep

import pytest
from conftest import add_cost, add_device
from sqlalchemy import select, update

from refurblog import backups, create_app
from refurblog.backups import BackupProblem, OtherBackups, choose_folder, folder_of, make_backup, on_same_disk
from refurblog.database import get_db
from refurblog.models import Cost, Device, Photo
from refurblog.photo_store import add_photo, delete_photo

NOT_THERE = "The backup folder is not there. Is the disk or NAS connected?"
FULL = "The disk with the backup folder is full."
CANNOT_WRITE = "RefurbLog cannot write to the backup folder."
OTHER = "These backups belong to another RefurbLog. If you just restored one, save the folder again in Settings."
DAMAGED_COPY = "The new copy was damaged, so it was thrown away."
DAMAGED_DATABASE = "The database is damaged. Do not delete any backup."
DID_NOT_WORK = "The backup did not work. The details are in RefurbLog's log."
WHOLE_PATH = "Type the whole path, such as /mnt/nas/refurblog."
OUTSIDE = "Pick a folder outside the data folder."
NO_ANSWER = "The folder did not answer. Is the disk or NAS connected?"

NO_SPACE = OSError(errno.ENOSPC, "No space left on device")
MARK = ".refurblog-backups"
HOW_TO = "HOW-TO-RESTORE.txt"


def photo(text):
    """Something that begins and ends like a JPEG. Every text has another size."""
    return b"\xff\xd8" + text.encode() + b"\xff\xd9"


@pytest.fixture
def filled(app, owner, data_dir):
    """A data folder with a device, a cost and two photos."""
    add_device(owner)
    add_cost(owner)
    take_photo(app, "one")
    take_photo(app, "photo two")
    return data_dir


@pytest.fixture
def folder(data_dir, tmp_path):
    """A chosen backup folder, as Settings leaves it."""
    chosen = tmp_path / "nas"
    chosen.mkdir()
    choose_folder(data_dir, str(chosen))
    return chosen


def take_photo(app, text):
    """Add a photo to the first device. Returns the name of its file."""
    with app.app_context():
        assert add_photo(get_db(), 1, photo(text), form_key=text)
        return get_db().scalar(select(Photo.file_name).where(Photo.form_key == text))


def lose_photo(app, file_name):
    """Delete a photo in the app."""
    with app.app_context():
        delete_photo(get_db(), get_db().scalar(select(Photo.id).where(Photo.file_name == file_name)))


def january(day):
    return date(2026, 1, day)


def back_up(data_dir, folder, *days):
    for day in days:
        made = make_backup(data_dir, str(folder), january(day))
        assert made == folder / f"refurblog-202601{day:02}.db" and made.is_file()
    return made


def copies(folder):
    """The days in January that have a database copy."""
    return sorted(int(file.name[-5:-3]) for file in folder.glob("refurblog-202601*.db"))


def names_in(folder):
    return sorted(file.name for file in folder.iterdir())


def contents(folder):
    """Every file below this folder, with its bytes."""
    return {str(file.relative_to(folder)): file.read_bytes() for file in folder.rglob("*") if file.is_file()}


def rows(db_file):
    """Every row of every table."""
    with closing(sqlite3.connect(db_file)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        tables = [name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {name: sorted(db.execute(f'SELECT * FROM "{name}"').fetchall(), key=repr) for name in tables}


def listed(db_file):
    """The photos that this copy of the database knows."""
    with closing(sqlite3.connect(db_file)) as db:
        return {name for (name,) in db.execute("SELECT file_name FROM photos")}


def problem_of(data_dir, folder, day=9):
    with pytest.raises(BackupProblem) as caught:
        make_backup(data_dir, str(folder), january(day))
    return caught.value.text


def raises(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


def fails_for(function, part, error, name_of=str):
    """This function, but it fails for a file with this text in its name."""

    def try_it(first, *more, **options):
        if part in name_of(first):
            raise error
        return function(first, *more, **options)

    return try_it


def name_in(folder, handle):
    """The name of an open file, if it is somewhere in this folder."""
    opened = os.fstat(handle)
    return next((file.name for file in folder.rglob("*") if os.path.samestat(file.lstat(), opened)), "")


# Making them


def test_backup_holds_the_database_and_the_photos(filled, folder):
    made = back_up(filled, folder, 1)
    assert rows(made) == rows(filled / "refurblog.db")
    assert len(rows(made)["devices"]) == len(rows(made)["costs"]) == 1
    assert contents(folder / "photos") == contents(filled / "photos") and len(names_in(folder / "photos")) == 2
    assert names_in(folder) == [MARK, HOW_TO, "photos", "refurblog-20260101.db"]
    assert (folder / MARK).read_text() == (filled / "backup_key").read_text()
    assert not list(filled.glob(".backup-copy*"))


def test_backup_while_the_app_is_saving(app, filled, folder):
    stop = Event()

    def save(number):
        """Save the same note for the device and its cost together, and a photo, again and again."""
        count = 0
        while not stop.is_set():
            note = f"{number}-{count}"
            with app.app_context():
                for table in (Device, Cost):
                    get_db().execute(update(table).values(note=note))
                get_db().commit()
            take_photo(app, note)
            count += 1
        return count

    with ThreadPoolExecutor(2) as pool:
        writers = [pool.submit(save, number) for number in range(2)]
        try:
            for day in range(1, 6):
                made = back_up(filled, folder, day)
                with closing(sqlite3.connect(made)) as db:
                    [(device_note, cost_note)] = db.execute("SELECT devices.note, costs.note FROM devices, costs")
                assert device_note == cost_note and rows(made)
                assert listed(made) <= set(names_in(folder / "photos"))
        finally:
            stop.set()
        assert all(writer.result() for writer in writers)


def test_files_are_private(filled, folder):
    back_up(filled, folder, 1)
    make_backup(filled, "", january(1))

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    assert mode(filled / "backups") == 0o700 and mode(filled / "backup_key") == 0o600
    for place in (folder, filled / "backups"):
        assert mode(place / "photos") == 0o700
        files = [file for file in place.rglob("*") if file.is_file()]
        assert len(files) >= 4 and {mode(file) for file in files} == {0o600}


# Cleaning up


def test_eighth_backup_removes_only_the_oldest(filled, folder):
    back_up(filled, folder, *range(1, 8))
    before = contents(folder)
    back_up(filled, folder, 8)
    assert copies(folder) == [2, 3, 4, 5, 6, 7, 8]
    del before["refurblog-20260101.db"]
    assert before.items() <= contents(folder).items()


def test_days_without_a_backup_do_not_count(filled, folder):
    back_up(filled, folder, 1, 2, 9)
    assert copies(folder) == [1, 2, 9]


def test_second_backup_on_a_day_replaces_the_first(owner, filled, folder):
    back_up(filled, folder, 1)
    add_device(owner, model="Pixel 6a")
    made = back_up(filled, folder, 1)
    assert copies(folder) == [1] and len(rows(made)["devices"]) == 2


@pytest.mark.parametrize("chosen", [True, False])
def test_foreign_files_are_never_removed(filled, folder, chosen):
    place = folder if chosen else filled / "backups"
    (place / "photos").mkdir(parents=True, exist_ok=True)
    foreign = [
        "notes.db", "photos/holiday.jpg", "before-update-20250101-120000.db", "refurblog.db.old",
        "refurblog-2025.db", "refurblog-20250101.db.bak", "refurblog-20250101-2.db", "notes.partial",
        "before-update-20250101-120000.db.partial", f"photos/{'A' * 32}.jpg", f"photos/{'0' * 32}.png",
        f"photos/{'0' * 31}.jpg", "refurblog-٢٠٢٥٠١٠١.db", f"{'0' * 32}.jpg",
    ]
    for name in foreign:
        (place / name).write_text(name)
    for day in range(1, 10):
        make_backup(filled, str(folder) if chosen else "", january(day))
    assert copies(place) == [3, 4, 5, 6, 7, 8, 9]
    assert [(place / name).read_text() for name in foreign] == foreign


def test_deleted_photo_stays_until_its_last_copy_is_gone(app, filled, folder):
    gone = take_photo(app, "to be deleted")
    back_up(filled, folder, 1)
    lose_photo(app, gone)
    for day in range(2, 8):
        back_up(filled, folder, day)
        assert (folder / "photos" / gone).read_bytes() == photo("to be deleted")
    back_up(filled, folder, 8)
    assert contents(folder / "photos") == contents(filled / "photos") and gone not in names_in(folder / "photos")


def test_photo_that_is_there_already_is_not_copied_again(app, filled, folder):
    def files():
        return {file.name: (file.stat().st_ino, file.stat().st_mtime_ns) for file in (folder / "photos").iterdir()}

    back_up(filled, folder, 1)
    before = files()
    new = take_photo(app, "a new one")
    back_up(filled, folder, 2)
    after = files()
    assert after.pop(new) and after == before


def test_photo_of_another_size_is_copied_again(filled, folder):
    back_up(filled, folder, 1)
    first, second = sorted((folder / "photos").iterdir())
    first.write_bytes(b"")
    second.write_bytes(second.read_bytes() + b"more")
    back_up(filled, folder, 2)
    assert contents(folder / "photos") == contents(filled / "photos")


def test_cut_off_photo_does_not_replace_the_good_one(filled, folder, caplog):
    back_up(filled, folder, 1)
    good = contents(folder / "photos")
    first, second = sorted((filled / "photos").iterdir())
    first.write_bytes(b"")
    second.write_bytes(second.read_bytes()[:-3])
    back_up(filled, folder, 2)
    assert contents(folder / "photos") == good and first.name in caplog.text and second.name in caplog.text


def test_photo_row_without_a_file(filled, folder, caplog):
    lost, other = names_in(filled / "photos")
    (filled / "photos" / lost).unlink()
    back_up(filled, folder, 1)
    assert names_in(folder / "photos") == [other] and lost in caplog.text and other not in caplog.text


def test_photo_deleted_during_the_backup(app, filled, folder, monkeypatch, caplog):
    copy_database = backups.copy_database
    gone, other = names_in(filled / "photos")

    def copy_then_delete(*places):
        copy_database(*places)
        lose_photo(app, gone)

    monkeypatch.setattr(backups, "copy_database", copy_then_delete)
    back_up(filled, folder, 1)
    assert names_in(folder / "photos") == [other] and gone in caplog.text


def test_photo_whose_delete_is_not_finished(filled, folder):
    name = names_in(filled / "photos")[0]
    good = (filled / "photos" / name).read_bytes()
    (filled / "photos" / name).rename(filled / "photos" / f".deleted-{name}")
    back_up(filled, folder, 1)
    assert (folder / "photos" / name).read_bytes() == good


def test_clock_that_was_in_the_future(filled, folder):
    later = [date(2030, 1, day) for day in range(1, 8)]
    for day in later:
        make_backup(filled, str(folder), day)
    future = [f"refurblog-{day:%Y%m%d}.db" for day in later]
    for day in (1, 2):
        back_up(filled, folder, day)
        assert sorted(file.name for file in folder.glob("*.db")) == [f"refurblog-2026010{day}.db", *future]
        assert contents(folder / "photos") == contents(filled / "photos")


@pytest.mark.parametrize("damage", ["", "This is not a database. " * 500])
def test_damaged_copies_do_not_push_out_good_ones(app, filled, folder, damage, caplog):
    gone = take_photo(app, "to be deleted")
    back_up(filled, folder, 1)
    lose_photo(app, gone)
    back_up(filled, folder, *range(2, 8))
    for day in (3, 5):
        (folder / f"refurblog-2026010{day}.db").write_text(damage)
    back_up(filled, folder, 8)
    # Day 1 is one of the 7 good copies only if the two damaged ones do not count.
    assert copies(folder) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert "refurblog-20260103.db" in caplog.text and "refurblog-20260105.db" in caplog.text
    back_up(filled, folder, 9, 10)
    assert copies(folder) == [2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert gone in names_in(folder / "photos")  # Nobody knows what the damaged copies list.
    back_up(filled, folder, *range(11, 16))
    assert copies(folder) == [9, 10, 11, 12, 13, 14, 15]
    assert contents(folder / "photos") == contents(filled / "photos")


def test_links_in_the_folder_are_left_alone(app, filled, folder, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "important").write_text("important")
    links = ["refurblog-20250101.db", "refurblog-20250102.db.partial", f"photos/{'0' * 32}.jpg", "notes"]
    (folder / "photos").mkdir()
    for name in links:
        (folder / name).symlink_to(outside / "important")
    gone = take_photo(app, "to be deleted")
    back_up(filled, folder, 1)
    lose_photo(app, gone)
    back_up(filled, folder, *range(2, 10))
    assert all((folder / name).is_symlink() for name in links)
    assert contents(outside) == {"important": b"important"} and copies(folder) == [3, 4, 5, 6, 7, 8, 9]
    # The copy behind the link may still need it.
    assert gone in names_in(folder / "photos")


def test_link_among_the_photos_is_left_alone(filled, folder, tmp_path):
    (tmp_path / "important").write_text("important")
    back_up(filled, folder, 1)
    link = folder / "photos" / f"{'0' * 32}.jpg"
    link.symlink_to(tmp_path / "important")
    (folder / "photos" / f"{'1' * 32}.jpg").write_text("not needed any more")
    back_up(filled, folder, 2)
    assert link.is_symlink() and (tmp_path / "important").read_text() == "important"
    assert set(names_in(folder / "photos")) == {link.name, *names_in(filled / "photos")}


@pytest.mark.parametrize("name", ["refurblog-20260109.db", "refurblog-20260109.db.partial", "photo", "photo.partial"])
def test_nothing_is_written_through_a_link(filled, folder, tmp_path, name):
    (folder / "photos").mkdir()
    photo_name = names_in(filled / "photos")[0]
    link = folder / name.replace("photo", f"photos/{photo_name}")
    if name == "photo.partial":
        link = folder / "photos" / f"{photo_name}.partial"
    elif name == "photo":
        link = folder / "photos" / photo_name
    (tmp_path / "important").write_text("important")
    link.symlink_to(tmp_path / "important")
    assert problem_of(filled, folder) == DID_NOT_WORK
    assert link.is_symlink() and (tmp_path / "important").read_text() == "important"


@pytest.mark.parametrize("chosen", [True, False])
def test_photos_of_the_app_are_never_cleaned_up(filled, folder, chosen):
    # The folder for the photos of the backup leads to the photos of the app itself.
    place = folder if chosen else filled / "backups"
    place.mkdir(exist_ok=True)
    (place / "photos").symlink_to(filled / "photos")
    (filled / "photos" / f"{'0' * 32}.jpg").write_text("a newer photo")
    before = contents(filled / "photos")
    with pytest.raises(BackupProblem, match="did not work"):
        make_backup(filled, str(folder) if chosen else "", january(1))
    assert contents(filled / "photos") == before


# Failures


def break_at(monkeypatch, place, folder, error=NO_SPACE):
    """Let the backup fail at this point, after something was already written."""
    if place == "local copy":

        def half_a_copy(_db_file, target):
            target.write_text("half")
            raise error

        monkeypatch.setattr(backups, "copy_database", half_a_copy)
    elif place in ("photo", "database copy"):
        part = ".jpg.partial" if place == "photo" else "refurblog-2026"
        monkeypatch.setattr(os, "fsync", fails_for(os.fsync, part, error, lambda handle: name_in(folder, handle)))
    elif place == "check":
        monkeypatch.setattr(backups, "_read_copy", fails_for(backups._read_copy, "refurblog-2026", error))
    else:
        monkeypatch.setattr(os, "replace", fails_for(os.replace, "refurblog-2026", error))


@pytest.mark.parametrize("breaks_at", ["local copy", "photo", "database copy", "check", "rename"])
def test_failed_backup_leaves_the_old_ones(app, filled, folder, monkeypatch, breaks_at):
    back_up(filled, folder, *range(1, 8))
    take_photo(app, "a new one")
    before = contents(folder)
    for day in (7, 8):  # Also the copy of the same day stays.
        with monkeypatch.context() as patch:
            break_at(patch, breaks_at, folder)
            text = problem_of(filled, folder, day)
        # Only the disk with the data was full while the local copy was made.
        assert text == (DID_NOT_WORK if breaks_at == "local copy" else FULL)
        after = contents(folder)
        assert before.items() <= after.items() and copies(folder) == [1, 2, 3, 4, 5, 6, 7]
        assert not [name for name in after if "partial" in name]
        assert not list(filled.glob(".backup-copy*"))
    back_up(filled, folder, 8)
    assert copies(folder) == [2, 3, 4, 5, 6, 7, 8]
    assert contents(folder / "photos") == contents(filled / "photos")


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (OSError(errno.EDQUOT, "Quota"), FULL),
        (OSError(errno.EACCES, "No access"), CANNOT_WRITE),
        (OSError(errno.EPERM, "Not allowed"), CANNOT_WRITE),
        (OSError(errno.EROFS, "Read-only"), CANNOT_WRITE),
        (OSError(errno.ESTALE, "Stale file handle"), NOT_THERE),
        (OSError(errno.EIO, "Broken disk"), DID_NOT_WORK),
        (RuntimeError("Something else"), DID_NOT_WORK),
    ],
)
def test_text_of_a_problem(filled, folder, monkeypatch, caplog, error, text):
    break_at(monkeypatch, "database copy", folder, error)
    assert problem_of(filled, folder) == text
    assert str(error) in caplog.text


def test_full_disk_with_the_normal_folder(filled, monkeypatch):
    # Here the data and the backups are on the same disk.
    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = sqlite3.SQLITE_FULL
    monkeypatch.setattr(backups, "copy_database", raises(full))
    assert problem_of(filled, "") == FULL


def test_damaged_copy_is_thrown_away(filled, folder, monkeypatch):
    back_up(filled, folder, 1)
    before = contents(folder)
    fsync = os.fsync

    def lose_the_end(handle):
        fsync(handle)
        if name_in(folder, handle).endswith(".db.partial"):
            os.truncate(handle, 0 if day == 1 else os.fstat(handle).st_size // 2)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", lose_the_end)
        for day in (1, 2):
            assert problem_of(filled, folder, day) == DAMAGED_COPY
            assert contents(folder) == before
    back_up(filled, folder, 1, 2)


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (sqlite3.SQLITE_IOERR, DID_NOT_WORK),
        (sqlite3.SQLITE_IOERR_READ, DID_NOT_WORK),
        (sqlite3.SQLITE_CANTOPEN, NOT_THERE),
        (sqlite3.SQLITE_CORRUPT, DAMAGED_COPY),
        (sqlite3.SQLITE_NOTADB, DAMAGED_COPY),
    ],
)
def test_check_that_fails(filled, folder, monkeypatch, caplog, code, text):
    back_up(filled, folder, 1)
    before = contents(folder)
    error = sqlite3.OperationalError("what SQLite says")
    error.sqlite_errorcode = code
    break_at(monkeypatch, "check", folder, error)
    assert problem_of(filled, folder, 1) == text
    assert contents(folder) == before and "what SQLite says" in caplog.text


def test_damaged_database(filled, folder):
    back_up(filled, folder, *range(1, 8))
    before = contents(folder)
    good = (filled / "refurblog.db").read_bytes()
    for damage in (b"This is not a database. " * 500, good[:4096] + b"\x55" * (len(good) - 4096)):
        (filled / "refurblog.db").write_bytes(damage)
        assert problem_of(filled, folder) == DAMAGED_DATABASE
        assert contents(folder) == before


def test_missing_database(filled, folder):
    back_up(filled, folder, 1)
    before = contents(folder)
    (filled / "refurblog.db").unlink()
    assert problem_of(filled, folder) == DID_NOT_WORK
    assert contents(folder) == before and not (filled / "refurblog.db").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="Root can read everything")
def test_photo_that_cannot_be_read(filled, folder):
    # This is not a problem of the backup folder.
    (filled / "photos" / names_in(filled / "photos")[0]).chmod(0)
    assert problem_of(filled, folder) == DID_NOT_WORK


def test_missing_folder(filled, folder):
    shutil.rmtree(folder)
    assert problem_of(filled, folder) == NOT_THERE
    with pytest.raises(BackupProblem, match="not there"):
        choose_folder(filled, str(folder))
    assert not folder.exists()
    folder.write_text("a file")
    assert problem_of(filled, folder) == NOT_THERE


def test_disk_that_is_not_mounted(filled, folder):
    shutil.rmtree(folder)
    folder.mkdir()
    assert problem_of(filled, folder) == NOT_THERE
    assert names_in(folder) == []


@pytest.mark.parametrize("empty_folder_is_left", [True, False])
@pytest.mark.parametrize("moment", ["before the photos", "before the database"])
def test_disk_that_goes_away_during_the_backup(filled, folder, monkeypatch, moment, empty_folder_is_left):
    back_up(filled, folder, 1)
    away = folder.with_name("unplugged")
    function = "copy_database" if moment == "before the photos" else "_copy_photos"
    work = getattr(backups, function)

    def work_then_unplug(*args):
        work(*args)
        folder.rename(away)
        if empty_folder_is_left:
            folder.mkdir()

    monkeypatch.setattr(backups, function, work_then_unplug)
    before = contents(folder)
    assert problem_of(filled, folder, 2) == NOT_THERE
    assert names_in(folder) == [] if empty_folder_is_left else not folder.exists()
    assert before.items() <= contents(away).items() and copies(away) == [1]


def test_nothing_is_written_to_the_normal_folder_instead(filled, folder):
    make_backup(filled, "", january(1))
    before = contents(filled / "backups")
    shutil.rmtree(folder)
    assert problem_of(filled, folder) == NOT_THERE
    assert contents(filled / "backups") == before


@pytest.mark.skipif(os.geteuid() == 0, reason="Nothing is read-only for root")
def test_read_only_folder(filled, folder):
    back_up(filled, folder, 1)
    before = contents(folder)
    folder.chmod(0o500)
    try:
        assert problem_of(filled, folder) == CANNOT_WRITE
        with pytest.raises(BackupProblem) as caught:
            choose_folder(filled, str(folder))
    finally:
        folder.chmod(0o700)
    assert caught.value.text == CANNOT_WRITE and contents(folder) == before


def test_leftovers_of_a_power_cut_are_removed(filled, folder):
    (folder / "photos").mkdir()
    name = names_in(filled / "photos")[0]
    leftovers = [
        folder / "refurblog-20260101.db.partial", folder / "refurblog-20251231.db.partial",
        folder / "photos" / f"{name}.partial", folder / "photos" / f"{'0' * 32}.jpg.partial",
        folder / "photos" / f"{'0' * 32}.jpg",
        filled / ".backup-copy.db", filled / ".backup-copy.db.partial", filled / ".backup-copy.db.partial-journal",
    ]
    for file in leftovers:
        file.write_text("half")
    made = back_up(filled, folder, 1)
    assert not any(file.exists() for file in leftovers)
    assert rows(made) == rows(filled / "refurblog.db")
    assert contents(folder / "photos") == contents(filled / "photos")


def test_failed_clean_up_does_not_fail_the_backup(app, filled, folder, monkeypatch, caplog):
    gone = take_photo(app, "to be deleted")
    back_up(filled, folder, 1)
    lose_photo(app, gone)
    back_up(filled, folder, *range(2, 8))
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", fails_for(os.unlink, "refurblog-20260101.db", OSError(errno.EIO, "Broken disk")))
        back_up(filled, folder, 8)
    # The first copy is still there, so its photo has to be there too.
    assert copies(folder) == [1, 2, 3, 4, 5, 6, 7, 8] and gone in names_in(folder / "photos")
    assert "Broken disk" in caplog.text
    back_up(filled, folder, 8)
    assert copies(folder) == [2, 3, 4, 5, 6, 7, 8] and gone not in names_in(folder / "photos")


def test_two_backups_at_the_same_time(filled, folder, monkeypatch):
    back_up(filled, folder, 1)
    copy_photos = backups._copy_photos
    inside = []

    def slow(*args):
        inside.append("in")
        sleep(0.1)
        copy_photos(*args)
        inside.append("out")

    monkeypatch.setattr(backups, "_copy_photos", slow)
    with ThreadPoolExecutor(3) as pool:
        made = list(pool.map(lambda _: make_backup(filled, str(folder), january(2)), range(3)))
    assert inside == ["in", "out"] * 3 and set(made) == {folder / "refurblog-20260102.db"}
    assert rows(made[0]) == rows(filled / "refurblog.db") and copies(folder) == [1, 2]


def test_normal_folder_is_made_again(filled):
    normal = filled / "backups"
    assert folder_of(filled, "") == normal and not normal.exists()
    choose_folder(filled, "")
    for _ in range(2):
        assert make_backup(filled, "", january(1)) == normal / "refurblog-20260101.db"
        assert names_in(normal) == [HOW_TO, "photos", "refurblog-20260101.db"]
        shutil.rmtree(normal)


# Choosing the folder


@pytest.mark.parametrize(
    "typed",
    [
        "backups", "../x", "DATA", "DATA/photos", "DATA/new", "a link to DATA",
        "OTHER_DATA", "OTHER_DATA/backups", "OTHER_DATA/backups/deeper",
    ],
)
def test_folder_that_cannot_be_used(filled, tmp_path, typed):
    other = tmp_path / "other-data"
    create_app(other)
    (other / "backups" / "deeper").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(filled)
    real = str(link) if typed == "a link to DATA" else typed
    real = real.replace("OTHER_DATA", str(other)).replace("DATA", str(filled))
    before = contents(tmp_path)
    for take_over in (False, True):
        with pytest.raises(BackupProblem) as caught:
            choose_folder(filled, real, take_over)
        assert caught.value.text == (OUTSIDE if real.startswith("/") else WHOLE_PATH)
    assert problem_of(filled, real) == caught.value.text
    after = contents(tmp_path)
    after.pop("data/backup_key", None)
    assert after == before


def test_folder_that_does_not_answer(filled, tmp_path, monkeypatch):
    chosen = tmp_path / "nas"
    chosen.mkdir()
    answers, done = Event(), Event()
    has_backups = backups._has_backups

    def wait(*args):
        answers.wait(10)
        try:
            return has_backups(*args)
        finally:
            done.set()

    monkeypatch.setattr(backups, "_has_backups", wait)
    monkeypatch.setattr(backups, "ANSWER_WAIT", 0.1)
    with pytest.raises(BackupProblem) as caught:
        choose_folder(filled, str(chosen))
    assert caught.value.text == NO_ANSWER
    # The folder wakes up later. By then nobody wants the mark any more.
    answers.set()
    assert done.wait(10)
    sleep(0.1)
    assert names_in(chosen) == []


@pytest.mark.parametrize("take_over", [False, True])
def test_folder_that_stops_answering_during_the_write(filled, tmp_path, other, monkeypatch, take_over):
    chosen = tmp_path / "nas"
    chosen.mkdir()
    if take_over:
        choose_folder(other, str(chosen))
    before = contents(chosen)
    fsync, hangs, answers = os.fsync, Event(), Event()

    def wait(handle):
        if MARK in name_in(chosen, handle):
            hangs.set()
            answers.wait(10)
        fsync(handle)

    monkeypatch.setattr(os, "fsync", wait)
    monkeypatch.setattr(backups, "ANSWER_WAIT", 0.5)
    running = set(threading.enumerate())
    with pytest.raises(BackupProblem) as caught:
        choose_folder(filled, str(chosen), take_over)
    assert caught.value.text == NO_ANSWER and hangs.is_set()
    [late] = set(threading.enumerate()) - running
    answers.set()
    late.join(10)
    assert not late.is_alive() and contents(chosen) == before


@pytest.fixture
def other(tmp_path):
    """The data folder of another RefurbLog."""
    create_app(tmp_path / "other-data")
    return tmp_path / "other-data"


def test_folder_with_other_backups(filled, folder, other):
    back_up(filled, folder, 1)
    before = contents(folder)
    with pytest.raises(OtherBackups) as caught:
        choose_folder(other, str(folder))
    assert caught.value.text == OTHER
    with pytest.raises(OtherBackups):
        make_backup(other, str(folder), january(2))
    assert contents(folder) == before
    choose_folder(other, str(folder), take_over=True)
    back_up(other, folder, 2)
    assert copies(folder) == [1, 2]
    with pytest.raises(OtherBackups):
        make_backup(filled, str(folder), january(3))
    choose_folder(filled, str(folder), take_over=True)
    back_up(filled, folder, 3)


@pytest.mark.parametrize("left", ["database", "photo"])
def test_backups_without_a_mark(filled, folder, left):
    back_up(filled, folder, 1)
    (folder / MARK).unlink()
    if left == "database":
        shutil.rmtree(folder / "photos")
    else:
        (folder / "refurblog-20260101.db").unlink()
    before = contents(folder)
    for work in (lambda: choose_folder(filled, str(folder)), lambda: make_backup(filled, str(folder), january(2))):
        with pytest.raises(OtherBackups):
            work()
    assert contents(folder) == before
    choose_folder(filled, str(folder), take_over=True)
    back_up(filled, folder, 2)


def test_folder_that_is_taken_over_during_a_backup(filled, folder, other, monkeypatch):
    back_up(filled, folder, 1)
    before = contents(folder)
    copy_photos = backups._copy_photos

    def copy_then_lose(*args):
        copy_photos(*args)
        choose_folder(other, str(folder), take_over=True)

    monkeypatch.setattr(backups, "_copy_photos", copy_then_lose)
    with pytest.raises(OtherBackups):
        make_backup(filled, str(folder), january(1))
    del before[MARK]
    after = contents(folder)
    assert after.pop(MARK) == (other / "backup_key").read_bytes() and after == before


def test_folder_that_is_taken_over_right_after_the_rename(app, filled, folder, other, monkeypatch, caplog):
    gone = take_photo(app, "to be deleted")
    back_up(filled, folder, 1)
    lose_photo(app, gone)
    back_up(filled, folder, *range(2, 8))
    replace = os.replace

    def rename_then_lose(name, *more, **options):
        replace(name, *more, **options)
        if "refurblog-2026" in str(name):
            choose_folder(other, str(folder), take_over=True)

    monkeypatch.setattr(os, "replace", rename_then_lose)
    back_up(filled, folder, 8)
    assert copies(folder) == [1, 2, 3, 4, 5, 6, 7, 8] and gone in names_in(folder / "photos")
    assert OTHER in caplog.text


def test_empty_mark(filled, folder):
    # Nobody knows whose folder this is, so it is not an unused one.
    (folder / MARK).write_bytes(b"")
    for work in (lambda: choose_folder(filled, str(folder)), lambda: make_backup(filled, str(folder), january(1))):
        with pytest.raises(OtherBackups):
            work()
    assert contents(folder) == {MARK: b""}


def test_choosing_the_same_folder_again(filled, folder):
    back_up(filled, folder, 1)
    before = contents(folder)
    choose_folder(filled, str(folder))
    assert contents(folder) == before


def test_folder_with_files_of_your_own(filled, tmp_path):
    chosen = tmp_path / "disk"
    (chosen / "photos").mkdir(parents=True)
    (chosen / "photos" / "holiday.jpg").write_text("the sea")
    choose_folder(filled, str(chosen))
    back_up(filled, chosen, 1)
    assert (chosen / "photos" / "holiday.jpg").read_text() == "the sea"


def test_two_folders_on_one_disk(monkeypatch, tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/made-up1 / btrfs rw,subvol=/root 0 0\n"
        "/dev/made-up1 /made-up-home btrfs rw,subvol=/home 0 0\n"
        "systemd-1 /made-up-nas autofs rw 0 0\n"
        "nas:/export /made-up-nas nfs4 rw 0 0\n"
        "/dev/made-up2 /made-up\\040disk ext4 rw 0 0\n"
    )
    monkeypatch.setattr(backups, "MOUNTS", mounts)
    data = Path("/made-up-home/refurblog/data")
    assert on_same_disk(data, Path("/made-up-home/backups"))
    assert on_same_disk(data, Path("/made-up-folder"))  # Another part of the same btrfs.
    assert on_same_disk(data, Path("/made-up-nas-2"))
    assert not on_same_disk(data, Path("/made-up-nas"))
    assert not on_same_disk(data, Path("/made-up-nas/refurblog"))
    assert not on_same_disk(data, Path("/made-up disk/refurblog"))


def test_same_disk_without_a_list_of_mounts(monkeypatch, tmp_path):
    monkeypatch.setattr(backups, "MOUNTS", tmp_path / "missing")
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    assert on_same_disk(tmp_path / "one", tmp_path / "two")
