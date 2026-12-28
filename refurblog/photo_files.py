"""The files of the photos. They have a folder of their own inside the data folder."""

import secrets
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from flask import Flask, current_app

from refurblog.private_file import write_private


def init_photo_files(app: Flask, folder: Path) -> None:
    """Tell the app where its photos are."""
    app.extensions["refurblog_photos"] = folder


def photo_dir() -> Path:
    """The folder with the photos. Files that RefurbLog does not know stay in it.

    After an older database was put back, those would be the newer photos.
    """
    return current_app.extensions["refurblog_photos"]


def write_photo(jpeg: bytes) -> str:
    """Save a photo and return the name of its file, which says nothing about where it came from."""
    file_name = f"{secrets.token_hex(16)}.jpg"
    write_private(photo_dir() / file_name, jpeg)
    return file_name


def remove_photo(file_name: str) -> None:
    """Remove the file of a photo. It is fine if it is gone already."""
    (photo_dir() / file_name).unlink(missing_ok=True)


@contextmanager
def photos_removed(file_names: Iterable[str]) -> Iterator[None]:
    """Remove these files for good if everything inside works. Otherwise all of them come back.

    Until then they only have another name. A file that is gone already is fine.
    """
    aside = {}
    try:
        for file_name in file_names:
            file, renamed = photo_dir() / file_name, photo_dir() / f".deleted-{file_name}"
            try:
                file.replace(renamed)
            except FileNotFoundError:
                continue
            aside[renamed] = file
        yield
    except BaseException as problem:
        for renamed, file in aside.items():
            try:
                renamed.replace(file)
            except OSError as error:
                problem.add_note(f"{renamed} did not get its name back: {error}")
        raise
    left = []
    for renamed in aside:
        try:
            renamed.unlink(missing_ok=True)
        except OSError as error:
            left.append(error)
    if left:
        raise left[0]
