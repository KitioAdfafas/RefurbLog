"""The photos of a device: adding, showing, ordering and deleting them."""

import hashlib

from flask import Blueprint, Flask, Response, abort, redirect, render_template, request, send_from_directory, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from refurblog.database import get_db
from refurblog.devices import DEVICE, device_page
from refurblog.heic import NotAPhoto, PhotoTooLarge
from refurblog.models import Device, Photo
from refurblog.once import form_key
from refurblog.pages import show_problem
from refurblog.photo_clean import clean_photo
from refurblog.photo_files import UploadRequest, photo_dir
from refurblog.photo_store import add_photo, delete_photo, make_first

photos = Blueprint("photos", __name__)

PHOTO = "/photos/<int(max=9223372036854775807):photo_id>"

# All photos of one upload together. TOO_LARGE_TOGETHER names it too.
MOST_BYTES = 100_000_000
# A longer file name is cut in a message.
LONGEST_NAME = 60

TOO_LARGE_TOGETHER = "These photos are too large together. Choose fewer at a time. The limit is 100 MB."


def init_photos(app: Flask) -> None:
    """Give the app its photo pages, and a limit for what can be sent to it."""
    app.config["MAX_CONTENT_LENGTH"] = MOST_BYTES
    app.request_class = UploadRequest
    app.register_blueprint(photos)


@photos.post(f"/devices{DEVICE}/photos")
def add(device_id: int):
    """Save the chosen photos one after the other, so that a bad file does not stop the others."""
    db = get_db()
    _device_or_404(device_id)
    files = [file for file in request.files.getlist("photos") if file.filename]
    if not files:
        return device_page(_device_or_404(device_id), photo_problems=["Choose a photo first."]), 422
    key, problems = form_key(), []
    for file in files:
        # Nobody else can save while a read is open, and shrinking a photo takes a moment.
        db.rollback()
        try:
            jpeg = clean_photo(file.stream)
        except NotAPhoto as problem:
            problems.append(_problem_text(file.filename, problem))
            continue
        # The photo is a part of the key. Another one from a page that was sent before is not the same.
        if not add_photo(db, device_id, jpeg, hashlib.sha256(key.encode() + jpeg).hexdigest()):
            abort(404)
    if problems:
        if saved := len(files) - len(problems):
            problems.append("The other photo was saved." if saved == 1 else f"The other {saved} photos were saved.")
        return device_page(_device_or_404(device_id), photo_problems=problems), 422
    return _back_to_device(device_id)


@photos.errorhandler(RequestEntityTooLarge)
def too_large(error: RequestEntityTooLarge):
    """The form protection reads the whole upload before the page does, so this can only be answered here."""
    device = get_db().get(Device, request.view_args["device_id"]) if request.endpoint == "photos.add" else None
    if device is None:
        return show_problem(error)
    return device_page(device, photo_problems=[TOO_LARGE_TOGETHER]), 413


@photos.get(PHOTO)
def show(photo_id: int):
    """One photo in full, with the way to the ones beside it."""
    photo = _photo_or_404(photo_id)
    everyone = photo.device.photos
    place = everyone.index(photo)
    return render_template(
        "photo.html",
        photo=photo,
        number=place + 1,
        count=len(everyone),
        before=everyone[place - 1] if place else None,
        after=everyone[place + 1] if place + 1 < len(everyone) else None,
    )


@photos.get(PHOTO + "/file")
def file(photo_id: int) -> Response:
    """The JPEG itself. The browser keeps it, but asks every time if it may still show it."""
    answer = send_from_directory(photo_dir(), _photo_or_404(photo_id).file_name, mimetype="image/jpeg")
    answer.headers["Cache-Control"] = "private, no-cache"
    return answer


@photos.post(PHOTO + "/first")
def first(photo_id: int):
    """Put this photo before the others."""
    if not make_first(get_db(), photo_id):
        abort(404)
    return redirect(url_for("photos.show", photo_id=photo_id))


@photos.route(PHOTO + "/delete", methods=["GET", "POST"])
def delete(photo_id: int):
    """Ask first, then delete the photo for good."""
    if request.method != "POST":
        return render_template("photo_delete.html", photo=_photo_or_404(photo_id))
    delete_photo(get_db(), photo_id)
    # After a double tap the photo is already gone, so the form says where it was.
    device_id = request.form.get("device", type=int)
    return _back_to_device(device_id) if device_id else redirect(url_for("pages.home"))


def _problem_text(name: str, problem: NotAPhoto) -> str:
    if len(name) > LONGEST_NAME:
        name = f"{name[:LONGEST_NAME]}..."
    if isinstance(problem, PhotoTooLarge):
        return f"{name} is too large to open safely. Make it smaller and try again."
    return f"{name} is not a photo that RefurbLog can open. Use JPEG, HEIC or PNG."


def _back_to_device(device_id: int) -> Response:
    return redirect(url_for("devices.show", device_id=device_id, _anchor="photos"))


def _device_or_404(device_id: int) -> Device:
    return get_db().get(Device, device_id) or abort(404)


def _photo_or_404(photo_id: int) -> Photo:
    return get_db().get(Photo, photo_id) or abort(404)
