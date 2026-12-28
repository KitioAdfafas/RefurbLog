"""Writes files that only the user who runs RefurbLog can read."""

import os
import tempfile
from pathlib import Path


def write_private(target: Path, data: bytes) -> None:
    """Write a file only its owner can read, in one step, so it is never half written."""
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}-")
    try:
        with open(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, target)
    except OSError:
        os.unlink(name)
        raise
