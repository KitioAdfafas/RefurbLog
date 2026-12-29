"""Makes backups, checks them and removes the oldest ones.

A backup folder has one copy of the database for each of the last days with a backup, and one copy of every photo
that these copies list. An older copy is only touched after the new one is complete and checked.
"""

import errno
import logging
import os
import re
import secrets
import shutil
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import date
from functools import partial
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from typing import BinaryIO

from refurblog.photo_files import DELETED
from refurblog.private_file import write_private
from refurblog.storage import folder_lock
from refurblog.updates import copy_database

KEEP = 7  # copies of the database
ANSWER_WAIT = 10  # seconds to wait for a folder that was typed
MOUNTS = Path("/proc/self/mounts")

DB_FILE = "refurblog.db"
KEY_FILE = "backup_key"
LOCAL_COPY = ".backup-copy.db"
# The file in a backup folder that says which data folder it belongs to.
MARK = ".refurblog-backups"
HOW_TO = "HOW-TO-RESTORE.txt"
PHOTOS = "photos"
PARTIAL = ".partial"

# Only files with these names, also with .partial behind them, are ever removed from a backup folder.
COPY_NAME = re.compile(r"refurblog-[0-9]{8}\.db")
PHOTO_NAME = re.compile(r"[0-9a-f]{32}\.jpg")
JPEG_END = b"\xff\xd9"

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

TEXTS = {
    FULL: (errno.ENOSPC, errno.EDQUOT),
    CANNOT_WRITE: (errno.EACCES, errno.EPERM, errno.EROFS),
    # What a disk or NAS answers after it went away.
    NOT_THERE: (
        errno.ENOENT, errno.ENOTDIR, errno.ESTALE, errno.ENODEV,
        errno.ENOTCONN, errno.EHOSTDOWN, errno.EHOSTUNREACH,
    ),
}

STEPS = """\
How to restore a RefurbLog backup

1. Stop RefurbLog.
2. Rename the data folder {data}, for example to data-old. Do not delete it.
3. Make a new, empty data folder with the old name.
4. Copy the newest refurblog-....db from {source} into it, and name it refurblog.db.
5. Copy the folder photos from {source} into it.
6. The user that runs RefurbLog must be able to write to the new folder and everything in it.
7. Start RefurbLog and log in with the password from the day of the backup.
8. Check your devices and photos.{last}
"""
SAVE_AGAIN = """ Then open Settings and save the backup folder again. Until then,
   RefurbLog makes no new backups in this folder."""

logger = logging.getLogger(__name__)


class BackupProblem(Exception):
    """A reason why there is no new backup. The text is a sentence for the page."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


class OtherBackups(BackupProblem):
    """The folder has the backups of another data folder."""


def folder_of(data_dir: Path, typed: str) -> Path:
    """The backup folder. If nothing was typed, it is the normal one inside the data folder."""
    return Path(typed) if typed else data_dir / "backups"


def choose_folder(data_dir: Path, typed: str, take_over: bool = False) -> None:
    """Check a folder that was typed and leave the mark in it. The normal folder needs neither.

    `take_over` also accepts a folder with the backups of another data folder, which then stops using it.
    """
    if not typed:
        return
    problems = []
    too_late = Event()

    def work():
        try:
            _leave_mark(data_dir, typed, take_over, too_late)
        except BackupProblem as problem:
            problems.append(problem)

    # A NAS that hangs would keep this waiting forever, and nothing can stop it. So it hangs on its own.
    thread = Thread(target=work, daemon=True)
    thread.start()
    thread.join(ANSWER_WAIT)
    if thread.is_alive():
        too_late.set()
        raise BackupProblem(NO_ANSWER)
    if problems:
        raise problems[0]


def on_same_disk(data_dir: Path, folder: Path) -> bool:
    """If both folders are on one disk, and would be lost together. This waits if the folder does not answer."""
    try:
        mounts = os.fsdecode(MOUNTS.read_bytes()).splitlines()
    except FileNotFoundError:  # Only Linux has this list.
        return data_dir.stat().st_dev == folder.stat().st_dev
    # Not st_dev, because btrfs gives every part of one disk a number of its own.
    return _disk_of(data_dir, mounts) == _disk_of(folder, mounts)


def make_backup(data_dir: Path, typed: str, day: date) -> Path:
    """Make the backup of this day and return the new copy of the database.

    If anything goes wrong before the new copy is complete, all older ones are still there.
    """
    name = f"refurblog-{day:%Y%m%d}.db"
    local = data_dir / LOCAL_COPY
    data_text = partial(_data_text, typed)
    with _explained():
        with _explained(data_text):
            key = _backup_key(data_dir)
        # Another backup of this data folder ends first. The app itself never waits for this lock.
        with folder_lock(data_dir / KEY_FILE), _open_folder(data_dir, typed) as folder:
            check_mark = partial(_check_mark, folder, typed, key)
            check_mark()
            try:
                with _explained(data_text):
                    _remove_local(local)
                    copy_database(data_dir / DB_FILE, local)
                    listed = _read_copy(local)
                check_mark()
                with _photo_folder(folder, data_dir / PHOTOS) as photos:
                    _remove_leftovers(folder, photos)
                    _copy_photos(data_dir / PHOTOS, photos, listed)
                    photos.save_names()
                    folder.save_names()
                    with open(local, "rb") as source, folder.new_file(name, source) as copy:
                        _check_copy(copy)
                        check_mark()
                    # From here on the new backup is complete, so nothing can fail it any more.
                    with _only_logged():
                        folder.save_names()
                        check_mark()
                        _remove_old(folder, photos, name)
                    with _only_logged():
                        check_mark()
                        _write_steps(folder, restore_steps(data_dir, typed))
            finally:
                with _only_logged():
                    _remove_local(local)
    return folder_of(data_dir, typed) / name


def restore_steps(data_dir: Path, typed: str) -> str:
    """How to put a backup back. The text is also in the backup folder."""
    # The normal folder is inside the data folder, so it gets another name together with it.
    source, last = ("this folder", SAVE_AGAIN) if typed else ("data-old/backups", "")
    return STEPS.format(data=data_dir.absolute(), source=source, last=last)


class _Folder:
    """An open folder. It stays the same one, also if its disk goes away and leaves an empty folder with its name."""

    def __init__(self, path: Path, handle: int):
        self.path = path
        self.handle = handle

    def names(self, pattern: re.Pattern, ending: str = "") -> list[str]:
        """The names that RefurbLog gives, with this ending behind them."""
        return [
            name for name in os.listdir(self.handle)
            if name.endswith(ending) and pattern.fullmatch(name.removesuffix(ending))
        ]

    def look(self, name: str) -> os.stat_result | None:
        """What is known about a file, or None if it is missing. A link is not followed."""
        try:
            return os.stat(name, dir_fd=self.handle, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def is_ours(self, name: str) -> bool:
        """If this is a normal file. RefurbLog makes no links and no folders with such names."""
        found = self.look(name)
        return found is not None and stat.S_ISREG(found.st_mode)

    def open(self, name: str, mode: str) -> BinaryIO:
        return open(name, mode, opener=lambda name, flags: os.open(name, flags, 0o600, dir_fd=self.handle))

    def remove(self, name: str) -> None:
        os.unlink(name, dir_fd=self.handle)

    def save_names(self) -> None:
        """Make sure that new and removed files stay that way after a power cut."""
        try:
            os.fsync(self.handle)
        except OSError as error:
            # Some network disks cannot do this for a folder.
            if error.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise

    @contextmanager
    def new_file(self, name: str, source: BinaryIO, unfinished: str = "") -> Iterator[Path]:
        """Write a complete file. It only gets its name if everything inside works, and otherwise it is removed."""
        unfinished = unfinished or name + PARTIAL
        file = self.open(unfinished, "xb")  # x never writes into a file or through a link that is there already.
        try:
            with file:
                shutil.copyfileobj(source, file)
                file.flush()
                os.fsync(file.fileno())
            yield self.path / unfinished
            if self.look(name) and not self.is_ours(name):
                raise FileExistsError(errno.EEXIST, "RefurbLog did not make this", str(self.path / name))
            os.replace(unfinished, name, src_dir_fd=self.handle, dst_dir_fd=self.handle)
        except BaseException:
            with suppress(OSError):
                self.remove(unfinished)
            raise

    def write(self, name: str, source: BinaryIO, unfinished: str = "") -> None:
        with self.new_file(name, source, unfinished):
            pass

    @contextmanager
    def open_photos(self) -> Iterator["_Folder"]:
        """The folder with the photos of the backup."""
        found = self.look(PHOTOS)
        if found and not stat.S_ISDIR(found.st_mode):
            raise FileExistsError(errno.EEXIST, "RefurbLog did not make this", str(self.path / PHOTOS))
        with _opened(self.path / PHOTOS, PHOTOS, os.O_NOFOLLOW, self.handle) as photos:
            yield photos


@contextmanager
def _opened(path: Path, name: str | Path, flags: int = 0, inside: int | None = None) -> Iterator[_Folder]:
    handle = os.open(name, os.O_RDONLY | os.O_DIRECTORY | flags, dir_fd=inside)
    try:
        yield _Folder(path, handle)
    finally:
        os.close(handle)


@contextmanager
def _open_folder(data_dir: Path, typed: str) -> Iterator[_Folder]:
    """Open the backup folder. Only the normal one is made if it is missing."""
    path = folder_of(data_dir, typed)
    if typed:
        _check_place(data_dir, typed)
    else:
        path.mkdir(mode=0o700, exist_ok=True)
    with _opened(path, path) as folder:
        yield folder


@contextmanager
def _photo_folder(folder: _Folder, own_photos: Path) -> Iterator[_Folder]:
    """The folder for the photos of the backup. It is made if needed."""
    with suppress(FileExistsError):
        os.mkdir(PHOTOS, 0o700, dir_fd=folder.handle)
    with folder.open_photos() as photos:
        # The clean-up must never reach the photos of the app itself.
        with suppress(FileNotFoundError):
            if os.path.samestat(os.fstat(photos.handle), own_photos.stat()):
                raise FileExistsError(errno.EEXIST, "These are the photos of the app", str(photos.path))
        yield photos


def _check_place(data_dir: Path, typed: str) -> None:
    if not typed.startswith("/"):
        raise BackupProblem(WHOLE_PATH)
    folder, data_dir = Path(typed).resolve(), data_dir.resolve()
    around = (folder, *folder.parents)
    # Another RefurbLog never looks for a mark in its own data folder, so that one is not free either.
    if data_dir in around or any(os.path.lexists(place / DB_FILE) for place in around):
        raise BackupProblem(OUTSIDE)


def _backup_key(data_dir: Path) -> bytes:
    """The key that marks the backup folders of this data folder. A missing or damaged key is replaced.

    It is not in a backup, so an app that was restored from one does not take over the folder by itself.
    """
    key_file = data_dir / KEY_FILE
    with folder_lock(data_dir):
        try:
            key = key_file.read_bytes().strip()
        except FileNotFoundError:
            key = b""
        if not re.fullmatch(b"[0-9a-f]{64}", key):
            key = secrets.token_hex(32).encode()
            write_private(key_file, key)
    return key


def _leave_mark(data_dir: Path, typed: str, take_over: bool, too_late: Event) -> None:
    with _explained():
        with _open_folder(data_dir, typed) as folder:
            with _explained(partial(_data_text, typed)):
                key = _backup_key(data_dir)
            if _read_mark(folder) not in (b"", key) and not take_over:
                raise OtherBackups(OTHER)
            if not too_late.is_set():
                # Writing it again is also the check that this folder can be written to.
                with folder.new_file(MARK, BytesIO(key), f"{MARK}-{secrets.token_hex(4)}"):
                    # The folder can also stop answering during the write. By now the page may have said so.
                    if too_late.is_set():
                        raise BackupProblem(NO_ANSWER)
                folder.save_names()


def _read_mark(folder: _Folder) -> bytes:
    """The mark in this folder. It is empty if nobody uses the folder yet."""
    try:
        with folder.open(MARK, "rb") as file:
            return file.read().strip() or b"unknown"
    except FileNotFoundError:
        return b"unknown" if _has_backups(folder) else b""


def _has_backups(folder: _Folder) -> bool:
    if folder.names(COPY_NAME):
        return True
    try:
        with folder.open_photos() as photos:
            return bool(photos.names(PHOTO_NAME))
    except FileNotFoundError:
        return False


def _check_mark(folder: _Folder, typed: str, key: bytes) -> None:
    """Nothing is written to a chosen folder without the right mark. An empty one waits for its disk."""
    if not typed:
        return
    mark = _read_mark(folder)
    if not mark:
        raise BackupProblem(NOT_THERE)
    if mark != key:
        raise OtherBackups(OTHER)


def _read_copy(file: Path) -> set[str]:
    """Check a copy of the database without changing anything, and return the photos that it lists."""
    address = f"{file.absolute().as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(address, uri=True)) as copy:
        result = copy.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise sqlite3.DatabaseError(f"The copy is damaged: {result}")
        # An empty file passes the check above, but not this one.
        return {name for (name,) in copy.execute("SELECT file_name FROM photos")}


def _check_copy(file: Path) -> None:
    try:
        _read_copy(file)
    except sqlite3.Error as error:
        logger.exception("The new copy did not pass its check: %s", file)
        # A copy that cannot be opened or read says something about its disk, and not about the copy.
        texts = {sqlite3.SQLITE_CANTOPEN: NOT_THERE, sqlite3.SQLITE_IOERR: DID_NOT_WORK}
        raise BackupProblem(texts.get(getattr(error, "sqlite_errorcode", 0) & 0xFF, DAMAGED_COPY)) from error


def _copy_photos(own_photos: Path, photos: _Folder, listed: set[str]) -> None:
    """Copy every photo that is not in the backup yet. A photo never changes, so its size is enough to compare."""
    for name in sorted(listed):
        source = _open_photo(own_photos, name) if PHOTO_NAME.fullmatch(name) else None
        if source is None:
            logger.warning("There is no file for the photo %s, so the backup did not copy it.", name)
            continue
        with source:
            size = os.fstat(source.fileno()).st_size
            if photos.is_ours(name):
                if photos.look(name).st_size == size:
                    continue
                if not _is_whole(source, size):
                    logger.error("The photo %s is damaged, so the one in the backup was not replaced.", name)
                    continue
            photos.write(name, source)


def _open_photo(own_photos: Path, name: str) -> BinaryIO | None:
    """Open a photo of the app. It has another name while it is being deleted, and that can be undone."""
    with _explained(lambda _error: DID_NOT_WORK):
        for try_name in (name, DELETED + name, name):
            with suppress(FileNotFoundError):
                return open(own_photos / try_name, "rb")
    return None


def _is_whole(photo: BinaryIO, size: int) -> bool:
    photo.seek(max(size - len(JPEG_END), 0))
    end = photo.read()
    photo.seek(0)
    return end == JPEG_END


def _remove_leftovers(folder: _Folder, photos: _Folder) -> None:
    """Remove what a power cut left half written."""
    for place, pattern in ((folder, COPY_NAME), (photos, PHOTO_NAME)):
        for name in place.names(pattern, PARTIAL):
            if place.is_ours(name):
                place.remove(name)


def _remove_old(folder: _Folder, photos: _Folder, new: str) -> None:
    """Keep the newest copies and all photos that they list. A copy that cannot be read does not count as one."""
    good, old, needed, all_read = 0, [], set(), True
    for name in sorted(folder.names(COPY_NAME), reverse=True):
        if good >= KEEP and name != new:
            if folder.is_ours(name):
                old.append(name)
            else:
                all_read = False
            continue
        try:
            if not folder.is_ours(name):
                raise sqlite3.DatabaseError("This is not a normal file.")
            needed |= _read_copy(folder.path / name)
            good += 1
        except sqlite3.Error:
            all_read = False
            logger.exception("This backup cannot be read, so no photos were removed: %s", folder.path / name)
    for name in old:
        folder.remove(name)
    # After a power cut, no copy may come back without its photos.
    folder.save_names()
    if all_read:
        for name in photos.names(PHOTO_NAME):
            if name not in needed and photos.is_ours(name):
                photos.remove(name)


def _write_steps(folder: _Folder, steps: str) -> None:
    with suppress(FileNotFoundError), folder.open(HOW_TO, "rb") as file:
        if file.read() == steps.encode():
            return
    folder.write(HOW_TO, BytesIO(steps.encode()), f".{HOW_TO}-{secrets.token_hex(4)}")


def _remove_local(local: Path) -> None:
    for name in (local.name, f"{local.name}{PARTIAL}", f"{local.name}{PARTIAL}-journal"):
        local.with_name(name).unlink(missing_ok=True)


def _text(error: Exception) -> str:
    """The sentence for a problem with the backup folder."""
    if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_FULL:
        return FULL
    code = getattr(error, "errno", None)
    return next((text for text, codes in TEXTS.items() if code in codes), DID_NOT_WORK)


def _data_text(typed: str, error: Exception) -> str:
    """The sentence for a problem with the data folder. The normal backup folder is on the same disk."""
    if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return DAMAGED_DATABASE
    return DID_NOT_WORK if typed else _text(error)


@contextmanager
def _explained(text_of: Callable[[Exception], str] = _text) -> Iterator[None]:
    """Turn every error into a sentence for the page. The details go to the log."""
    try:
        yield
    except BackupProblem:
        raise
    except Exception as error:
        logger.exception("The backup did not work.")
        raise BackupProblem(text_of(error)) from error


@contextmanager
def _only_logged() -> Iterator[None]:
    try:
        yield
    except Exception:
        logger.exception("Something went wrong while the backup folder was cleaned up.")


def _disk_of(folder: Path, mounts: list[str]) -> str:
    """What is mounted at this folder, such as /dev/sda1 or nas:/export."""
    folder, disk, longest = folder.resolve(), "", -1
    for line in mounts:
        source, place = line.split(" ")[:2]
        # A space in a name is written as \040.
        place = Path(re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), place))
        # Of two that are mounted at one place, the last one is on top.
        if place in (folder, *folder.parents) and len(place.parts) >= longest:
            disk, longest = source, len(place.parts)
    return disk
