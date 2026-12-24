"""The data folder and the secret key inside it."""

import fcntl
import os
import re
import secrets
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from refurblog.problems import StartProblem


def open_data_dir(path: Path) -> Path:
    """Make the data folder if needed, and check that it can be written to."""
    path = path.absolute()
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Really writing is the only sure check. The file is gone right away.
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as error:
        raise _no_access(path) from error
    return path


def load_secret_key(data_dir: Path) -> str:
    """Read the key that signs logins. A missing or damaged key is replaced."""
    key_file = data_dir / "secret_key"
    try:
        with folder_lock(data_dir):
            try:
                key = key_file.read_text(encoding="ascii").strip()
            except (FileNotFoundError, UnicodeDecodeError):
                key = ""
            if not re.fullmatch("[0-9a-f]{64}", key):
                key = secrets.token_hex(32)
                _write_private(key_file, key)
    except OSError as error:
        raise _no_access(data_dir) from error
    return key


@contextmanager
def folder_lock(folder: Path) -> Iterator[None]:
    """Let one start of RefurbLog work in this folder at a time. Others wait here."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)  # This also ends the lock.


def _write_private(target: Path, text: str) -> None:
    """Write a file only its owner can read, in one step, so it is never half written."""
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}-")
    try:
        with open(handle, "w") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, target)
    except OSError:
        os.unlink(name)
        raise


def _no_access(data_dir: Path) -> StartProblem:
    return StartProblem(
        f"RefurbLog cannot write to its data folder: {data_dir}",
        ["Give the user that runs RefurbLog write access to that folder, then start it again."],
    )
