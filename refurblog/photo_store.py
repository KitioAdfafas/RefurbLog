"""Saves photos, always the row and the file together.

As in device_store, every function ends the read that is still open and then starts with a write.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from refurblog.device_store import commit_without_files, start_change
from refurblog.models import Device, Photo
from refurblog.photo_files import remove_photo, write_photo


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
