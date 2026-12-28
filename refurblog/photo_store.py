"""Saves photos, always the row and the file together.

As in device_store, every function ends the read that is still open and then starts with a write.
"""

from pathlib import Path

from flask import current_app
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from refurblog.device_store import commit_without_files, start_change
from refurblog.models import Device, Photo, Settings
from refurblog.photo_files import DELETED, photo_dir, remove_photo, write_photo


def add_photo(db: Session, device_id: int, jpeg: bytes, form_key: str) -> bool:
    """Save a photo as the last one of a device. Returns False if the device is gone.

    The same photo sent twice is added once.
    """
    if not start_change(db, Device, device_id):
        return False
    if db.scalar(select(Photo.id).where(Photo.form_key == form_key)) is not None:
        db.rollback()
        return True
    last = db.scalar(select(func.max(Photo.position)).where(Photo.device_id == device_id))
    file_name = write_photo(jpeg)
    try:
        db.add(Photo(form_key=form_key, device_id=device_id, file_name=file_name, position=(last or 0) + 1))
        db.commit()
    except Exception:
        db.rollback()
        remove_photo(file_name)
        raise
    return True


def make_first(db: Session, photo_id: int) -> bool:
    """Put a photo before the others of its device. Returns False if it is gone."""
    if not start_change(db, Photo, photo_id):
        return False
    photo = db.get(Photo, photo_id)
    first = photo.device.photos[0]
    if photo is not first:
        photo.position = first.position - 1
    db.commit()
    return True


def delete_photo(db: Session, photo_id: int) -> None:
    """Delete a photo for good, with its file."""
    if not start_change(db, Photo, photo_id):
        return
    photo = db.get(Photo, photo_id)
    file_name = photo.file_name
    db.delete(photo)
    db.flush()
    commit_without_files(db, [file_name])


def finish_deletes(db: Session) -> None:
    """Finish what a power cut interrupted while photos were deleted. Everything that goes wrong is only logged.

    Only files with the mark of a delete are touched. One that the database simply does not know stays as it is,
    because after an older database was put back, those are the newer photos.
    """
    if not any(photo_dir().glob(f"{DELETED}*")):
        return
    try:
        # This changes nothing, but a delete that is still running ends first, and no other one can start.
        db.execute(update(Settings).values(id=Settings.id))
        for file in list(photo_dir().glob(f"{DELETED}*")):
            _finish_delete(db, file)
    except DBAPIError:
        current_app.logger.exception("Photos that were being deleted could not be checked.")
    db.rollback()


def _finish_delete(db: Session, file: Path) -> None:
    old = file.with_name(file.name.removeprefix(DELETED))
    try:
        if db.scalar(select(Photo.id).where(Photo.file_name == old.name)) is None:
            file.unlink(missing_ok=True)
        elif old.exists():
            current_app.logger.error("%s was left alone, because there is a photo with its old name.", file)
        else:
            file.rename(old)  # The delete was not saved, so the photo comes back.
    except OSError:
        current_app.logger.exception("%s could not be removed or renamed.", file)
