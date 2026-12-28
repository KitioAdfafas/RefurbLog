import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
from conftest import PASSWORD, add_device, change_status, edit, read_form, read_hidden, read_token, sell, submit, words
from photo_samples import SECRET, SIDEWAYS_HEIC, drawing, phone_jpeg
from PIL import Image
from sqlalchemy import select

from refurblog import login
from refurblog.database import get_db
from refurblog.models import Photo
from refurblog.photo_clean import clean_photo

UPLOAD = "/devices/1/photos"
COLORS = {"red": (255, 0, 0), "lime": (0, 255, 0), "blue": (0, 0, 255), "white": (255, 255, 255), "black": (0, 0, 0)}
FROM_SCRIPT = {"HX-Request": "true"}
NOT_A_PHOTO = "is not a photo that RefurbLog can open. Use JPEG, HEIC or PNG."
TOO_LARGE = "These photos are too large together. Choose fewer at a time. The limit is 100 MB."
PDF = b"%PDF-1.7 This is an invoice."


@pytest.fixture
def folder(data_dir):
    return data_dir / "photos"


@pytest.fixture
def device(owner):
    """The browser of the owner, with one device that has no photos yet."""
    add_device(owner)
    return owner


def in_color(color, kind="JPEG"):
    """A small photo with only this color, so that a test knows it again."""
    file = BytesIO()
    Image.new("RGB", (60, 40), color).save(file, kind)
    return file.getvalue()


def fields_of(client, device_id=1):
    """What the form for photos sends, apart from the photos."""
    page = client.get(f"/devices/{device_id}")
    return {"csrf_token": read_token(page), "once": read_hidden(page, "once")}


def send(client, *files, fields=None, address=UPLOAD, **options):
    """Send these files. Each one is its name and what is in it."""
    data = (fields or fields_of(client)) | {"photos": [(BytesIO(content), name) for name, content in files]}
    return client.post(address, data=data, content_type="multipart/form-data", **options)


def upload_body(client, *files):
    """The upload as a browser sends it, in bytes, and the type that goes with it."""
    request = client.application.test_request_context(
        UPLOAD, method="POST", data=fields_of(client) | {"photos": [(BytesIO(c), n) for n, c in files]},
        content_type="multipart/form-data",
    ).request
    return request.environ["wsgi.input"].read(), request.environ["CONTENT_TYPE"]


def add(client, *colors):
    answer = send(client, *((f"{color}.jpg", in_color(color)) for color in colors))
    assert answer.status_code == 302
    return answer


def color_of(client, address):
    answer = client.get(address)
    assert answer.status_code == 200
    seen = Image.open(BytesIO(answer.data)).convert("RGB").getpixel((20, 20))
    return min(COLORS, key=lambda name: sum(abs(a - b) for a, b in zip(COLORS[name], seen, strict=True)))


def photos_on(page):
    """The addresses of the photos on this page, in their order."""
    return re.findall(r'<img[^>]* src="(/photos/\d+/file)"', page.text)


def colors(client, device_id=1):
    """The photos as the device page shows them."""
    return [color_of(client, address) for address in photos_on(client.get(f"/devices/{device_id}"))]


def rows(app):
    with app.app_context():
        return get_db().scalars(select(Photo.file_name).order_by(Photo.id)).all()


def files_in(folder):
    return sorted(file.name for file in folder.iterdir())


def press(client, page_address, address, **changes):
    """Press the button of the form with this address."""
    return client.post(address, data=read_form_on(client, page_address, address) | changes)


def read_form_on(client, page_address, address):
    page = client.get(page_address)
    assert f'action="{address}"' in page.text
    return {"csrf_token": read_token(page)}


def test_add_photos(app, device, folder):
    page = device.get("/devices/1")
    assert "Photos" in words(page) and photos_on(page) == []
    assert add(device, "red", "lime", "blue").location == "/devices/1#photos"
    assert colors(device) == ["red", "lime", "blue"]
    add(device, "white", "black")
    assert colors(device) == ["red", "lime", "blue", "white", "black"]
    assert files_in(folder) == sorted(rows(app))
    alts = [unescape(alt) for alt in re.findall(r'<img[^>]* alt="([^"]*)"', device.get("/devices/1").text)]
    assert alts == [f'Photo {number} of Dell 14"' for number in range(1, 6)]


def test_photos_belong_to_one_device(device):
    add_device(device, model="Other")
    add(device, "red")
    send(device, ("blue.jpg", in_color("blue")), fields=fields_of(device, 2), address="/devices/2/photos")
    assert (colors(device, 1), colors(device, 2)) == (["red"], ["blue"])


def test_photo_is_served_clean(device):
    original = phone_jpeg(800, 600, turn=6)
    assert SECRET in original
    send(device, ("IMG_0001.jpg", original))
    [address] = photos_on(device.get("/devices/1"))
    answer = device.get(address)
    assert answer.mimetype == "image/jpeg" and SECRET not in answer.data
    assert answer.headers["Cache-Control"] == "private, no-cache"
    assert answer.headers["X-Content-Type-Options"] == "nosniff"
    # The phone was held sideways, so the red corner goes from the left to the right.
    photo = Image.open(BytesIO(answer.data))
    assert photo.size == (600, 800) and not photo.getexif()
    red, green, blue = photo.getpixel((580, 20))
    assert red > 200 and green < 50 and blue < 50
    # The browser asks again every time, and then it does not get the same bytes twice.
    again = device.get(address, headers={"If-None-Match": answer.headers["ETag"]})
    assert again.status_code == 304 and again.headers["Cache-Control"] == "private, no-cache"


def test_heic_from_a_pc(device):
    send(device, ("IMG_0002.HEIC", SIDEWAYS_HEIC))
    [address] = photos_on(device.get("/devices/1"))
    answer = device.get(address)
    assert answer.mimetype == "image/jpeg" and answer.data.startswith(b"\xff\xd8\xff")
    assert Image.open(BytesIO(answer.data)).size == (600, 700)


def test_photo_needs_the_password(app, device, folder):
    add(device, "red", "blue")
    fields, before = fields_of(device), (rows(app), files_in(folder))
    stranger = app.test_client()
    answers = [stranger.get(address) for address in ("/photos/1", "/photos/1/file", "/photos/1/delete")]
    answers += [send(stranger, ("lime.jpg", in_color("lime")), fields=fields)]
    answers += [stranger.post(address, data=fields) for address in ("/photos/2/first", "/photos/1/delete")]
    for answer in answers:
        assert answer.status_code == 302 and answer.location.startswith("/login")
        assert b"\xff\xd8" not in answer.data
    assert (rows(app), files_in(folder)) == before and colors(device) == ["red", "blue"]


def test_photos_need_a_real_form(app, device, folder):
    add(device, "red", "blue")
    before = rows(app), files_in(folder)
    assert send(device, ("lime.jpg", in_color("lime")), fields={"once": "1"}).status_code == 400
    assert device.post("/photos/2/first").status_code == device.post("/photos/1/delete").status_code == 400
    assert (rows(app), files_in(folder)) == before and colors(device) == ["red", "blue"]


def test_fake_photo(app, device, folder):
    answer = send(device, ("invoice.jpg", PDF))
    assert answer.status_code == 422
    assert f"invoice.jpg {NOT_A_PHOTO}" in words(answer) and "saved." not in words(answer)
    assert (rows(app), files_in(folder)) == ([], [])


@pytest.mark.parametrize(("good", "sentence"), [
    (["red"], "The other photo was saved."),
    (["red", "lime", "blue", "white"], "The other 4 photos were saved."),
])
def test_one_bad_file_among_good_ones(device, good, sentence):
    files = [(f"{color}.jpg", in_color(color)) for color in good]
    answer = send(device, *files[:1], ("invoice.pdf", PDF), *files[1:])
    assert answer.status_code == 422
    assert f"invoice.pdf {NOT_A_PHOTO} {sentence}" in words(answer)
    # The new photos are on this page already, and its form is a new one.
    assert len(photos_on(answer)) == len(good) and colors(device) == good


def test_every_bad_file_is_named(device):
    answer = send(device, ("a.pdf", PDF), ("b.txt", b"text"), ("empty.jpg", b""))
    assert [f"{name} {NOT_A_PHOTO}" in words(answer) for name in ("a.pdf", "b.txt", "empty.jpg")] == [True] * 3


def test_name_of_a_bad_file_is_only_text(app, device, data_dir, folder):
    database = (data_dir / "refurblog.db").read_bytes()
    answer = send(device, ("<b>x</b>.jpg", PDF), ("../../refurblog.db", PDF), ("a" * 300 + ".jpg", PDF))
    assert "&lt;b&gt;x&lt;/b&gt;.jpg" in answer.text and "<b>x" not in answer.text
    assert "a" * 40 in answer.text and "a" * 80 not in answer.text
    assert (rows(app), files_in(folder)) == ([], []) and (data_dir / "refurblog.db").read_bytes() == database


def test_name_of_a_good_file_is_not_used(app, device, data_dir, folder):
    before = sorted(file.name for file in data_dir.iterdir())
    send(device, ("../../refurblog.db", in_color("red")))
    [name] = files_in(folder)
    assert re.fullmatch(r"[0-9a-f]{32}\.jpg", name) and rows(app) == [name]
    assert sorted(file.name for file in data_dir.iterdir()) == before


@pytest.mark.parametrize("headers", [{}, FROM_SCRIPT])
def test_upload_that_is_too_large(app, device, folder, headers):
    assert app.config["MAX_CONTENT_LENGTH"] == 100_000_000
    add(device, "red")
    fields, before = fields_of(device), rows(app)
    app.config["MAX_CONTENT_LENGTH"] = 1_000_000
    files = [("blue.jpg", in_color("blue")), ("large.jpg", in_color("lime") + bytes(1_000_000))]
    answer = send(device, *files, fields=fields, headers=headers)
    assert answer.status_code == 413 and TOO_LARGE in words(answer)
    # HTMX takes the photos and the form from this answer.
    assert len(photos_on(answer)) == 1 and f'action="{UPLOAD}"' in answer.text
    assert (rows(app), files_in(folder)) == (before, before)


def test_other_forms_that_are_too_large(app, device):
    add(device, "red")
    fields = fields_of(device)
    app.config["MAX_CONTENT_LENGTH"] = 1_000
    for address in ("/devices/99/photos", "/photos/1/first", "/photos/1/delete", "/devices/1/status"):
        answer = send(device, ("large.jpg", bytes(2_000)), fields=fields, address=address)
        assert answer.status_code in (404, 413) and "<h1>" in answer.text


def test_photo_that_needs_too_much_memory(app, device):
    file = BytesIO()
    drawing(2240, 2240).save(file, "PNG", compress_level=1)
    answer = send(device, ("scan.png", file.getvalue()))
    assert answer.status_code == 422
    assert "scan.png is too large to open safely. Make it smaller and try again." in words(answer)
    assert rows(app) == []


def test_nothing_chosen(app, device):
    # A browser sends a field without a file as an empty one without a name.
    for answer in (send(device, ("", b"")), send(device), device.post(UPLOAD, data=fields_of(device))):
        assert answer.status_code == 422 and "Choose a photo first." in words(answer)
    assert rows(app) == []


def test_same_upload_sent_twice(app, device):
    """Such as after the photos were saved, but the answer got lost."""
    fields = fields_of(device)
    files = [(f"{color}.jpg", in_color(color)) for color in ("red", "blue")]
    for _ in range(2):
        assert send(device, *files, fields=fields).status_code == 302
    assert colors(device) == ["red", "blue"]
    # The page is still the old one, but these are other photos. None of them may be taken for an old one.
    send(device, ("lime.jpg", in_color("lime")), files[1], fields=fields)
    assert colors(device) == ["red", "blue", "lime"]
    # A fresh page can add the same photo once more.
    add(device, "red")
    assert colors(device) == ["red", "blue", "lime", "red"]


def test_original_never_gets_a_name(app, device, data_dir, monkeypatch):
    def everything():
        return {path: path.stat().st_size for path in data_dir.rglob("*") if path.is_file()}

    original = phone_jpeg(2000, 1500, quality=100) + bytes(1_000_000)
    content, kind = upload_body(device, ("IMG_0001.jpg", original))
    before, seen = everything(), []
    # The normal folder for such files is in memory on many systems, so it must not be used at all.
    monkeypatch.setattr(tempfile, "tempdir", str(data_dir / "missing"))

    def look(file):
        about = os.fstat(file.fileno())
        seen.append((about.st_nlink, about.st_dev == data_dir.stat().st_dev, about.st_size, everything() == before))
        return clean_photo(file)

    monkeypatch.setattr("refurblog.photos.clean_photo", look)
    answer = device.post(UPLOAD, input_stream=BytesIO(content), content_type=kind, content_length=len(content))
    assert answer.status_code == 302 and colors(device) == ["red"]
    assert seen == [(0, True, len(original), True)]


def test_photo_page(device):
    add(device, "red", "lime", "blue")
    pages = [device.get(f"/photos/{number}") for number in (1, 2, 3)]
    assert [color_of(device, *photos_on(page)) for page in pages] == ["red", "lime", "blue"]
    for number, page in enumerate(pages, 1):
        assert 'Dell 14"' in words(page) and f"Photo {number} of 3" in words(page)
        assert ">Previous</a>" in page.text if number > 1 else "Previous" not in page.text
        assert ">Next</a>" in page.text if number < 3 else "Next" not in page.text
        assert 'href="/devices/1#photos"' in page.text and f'href="/photos/{number}/delete"' in page.text
    assert 'href="/photos/1"' in pages[1].text and 'href="/photos/3"' in pages[1].text
    assert re.findall(r'<a href="(/photos/\d)"', device.get("/devices/1").text) == [f"/photos/{n}" for n in (1, 2, 3)]


def test_unknown_photo(device):
    addresses = ["/photos/99", "/photos/99/file", "/photos/99/delete", "/photos/99999999999999999999"]
    assert [device.get(address).status_code for address in addresses] == [404] * 4
    token = {"csrf_token": read_token(device.get("/devices/1"))}
    assert device.post("/photos/99/first", data=token).status_code == 404
    assert send(device, ("red.jpg", in_color("red")), address="/devices/99/photos").status_code == 404


def test_make_it_the_first(device):
    add(device, "red", "lime", "blue")
    assert "Make it the first" not in device.get("/photos/1").text
    assert press(device, "/photos/3", "/photos/3/first").location == "/photos/3"
    assert colors(device) == ["blue", "red", "lime"]
    page = words(device.get("/photos/3"))
    assert "Photo 1 of 3" in page and "Make it the first" not in page
    # A tab that is still open can send it again.
    device.post("/photos/3/first", data={"csrf_token": read_token(device.get("/photos/3"))})
    assert colors(device) == ["blue", "red", "lime"]


def test_delete_photo_asks_first(app, device, folder):
    add(device, "red", "blue")
    address, before = "/photos/1/delete", rows(app)
    page = device.get(address)
    assert "Delete this photo?" in words(page) and color_of(device, *photos_on(page)) == "red"
    assert (rows(app), files_in(folder)) == (before, sorted(before))
    form = read_form(device, address)
    # A double tap sends it twice, and both lead back to the device.
    assert [device.post(address, data=form).location for _ in range(2)] == ["/devices/1#photos"] * 2
    assert colors(device) == ["blue"] and rows(app) == files_in(folder) == before[1:]


def test_photo_whose_file_is_missing(app, device, folder):
    """Such as after an older copy of the database was put back."""
    add(device, "red", "blue")
    (folder / rows(app)[0]).unlink()
    assert len(photos_on(device.get("/devices/1"))) == 2
    assert device.get("/photos/1/file").status_code == 404 and device.get("/photos/1").status_code == 200
    assert device.post("/photos/1/delete", data=read_form(device, "/photos/1/delete")).status_code == 302
    assert colors(device) == ["blue"]


def test_delete_page_names_the_photos(app, device, folder):
    address = "/devices/1/delete"
    assert "photo" not in words(device.get(address))
    add(device, "red")
    assert "Its photo is deleted too." in words(device.get(address))
    add(device, "lime", "blue")
    assert "Its 3 photos are deleted too." in words(device.get(address))
    old = read_form(device, address)
    add(device, "white")
    answer = device.post(address, data=old)
    assert answer.status_code == 409 and "Its 4 photos are deleted too." in words(answer) and len(rows(app)) == 4
    assert device.post(address, data=read_form(device, address)).location == "/"
    assert (rows(app), files_in(folder)) == ([], [])


def test_photos_of_sold_and_for_parts_devices(device):
    edit(device, 1, price="30")
    sell(device)
    add(device, "red")
    add_device(device, model="Old Acer")
    device.post("/devices/2/for-parts", data=read_form(device, "/devices/2/for-parts"))
    answer = send(device, ("blue.jpg", in_color("blue")), fields=fields_of(device, 2), address="/devices/2/photos")
    assert answer.status_code == 302 and (colors(device, 1), colors(device, 2)) == (["red"], ["blue"])


def test_device_that_is_deleted_during_the_upload(app, device, folder, monkeypatch):
    other = app.test_client()
    submit(other, "/login", password=PASSWORD)

    def delete_first(file):
        assert other.post("/devices/1/delete", data=read_form(other, "/devices/1/delete")).location == "/"
        return clean_photo(file)

    monkeypatch.setattr("refurblog.photos.clean_photo", delete_first)
    assert send(device, ("red.jpg", in_color("red"))).status_code == 404
    assert (rows(app), files_in(folder)) == ([], [])


class SlowBody(BytesIO):
    """An upload that stops in the middle until `go_on` is set."""

    def __init__(self, content):
        super().__init__(content)
        self.is_here, self.go_on = Event(), Event()

    def _wait(self):
        if self.tell() > 0:
            self.is_here.set()
            assert self.go_on.wait(10)

    def read(self, size=-1):
        self._wait()
        return super().read(min(size, 100) if size > 0 else size)

    def readinto(self, buffer):
        self._wait()
        return super().readinto(memoryview(buffer)[:100])


def test_upload_that_is_still_being_sent_blocks_nobody(app, device):
    other = app.test_client()
    submit(other, "/login", password=PASSWORD)
    content, kind = upload_body(device, ("red.jpg", in_color("red")))
    body = SlowBody(content)
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(
            device.post, UPLOAD, input_stream=body, content_type=kind, content_length=len(content)
        )
        try:
            assert body.is_here.wait(5)
            assert change_status(other, 1, status="testing").status_code == 302
        finally:
            body.go_on.set()
        assert answer.result().status_code == 302
    assert colors(device) == ["red"] and "Testing" in words(device.get("/devices/1"))


def test_photo_that_is_being_shrunk_blocks_nobody(app, device, monkeypatch):
    other, is_here, go_on = app.test_client(), Event(), Event()
    submit(other, "/login", password=PASSWORD)

    def slow(file):
        is_here.set()
        assert go_on.wait(10)
        return clean_photo(file)

    monkeypatch.setattr("refurblog.photos.clean_photo", slow)
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(send, device, ("red.jpg", in_color("red")), ("blue.jpg", in_color("blue")))
        try:
            assert is_here.wait(5)
            assert change_status(other, 1, status="testing").status_code == 302
        finally:
            go_on.set()
        assert answer.result().status_code == 302
    assert colors(device) == ["red", "blue"]


def test_login_that_waits_for_a_photo_blocks_nobody(app, device, monkeypatch):
    """A password is never hashed while a photo is shrunk, so the login has to wait. A save does not."""
    other, is_here, check = app.test_client(), Event(), login.is_password

    def arrive(*values):
        is_here.set()
        return check(*values)

    monkeypatch.setattr(login, "is_password", arrive)
    with ThreadPoolExecutor(1) as pool:
        with login.hashing:
            answer = pool.submit(submit, other, "/login", password=PASSWORD)
            assert is_here.wait(5)
            assert change_status(device, 1, status="testing").status_code == 302
        assert answer.result().status_code == 302
    assert other.get("/devices/1").status_code == 200


def test_form_works_with_and_without_the_script(device):
    page = device.get("/devices/1").text
    [section] = re.findall(r'<section[^>]* id="photos".*?</section>', page, re.S)
    [form] = re.findall(r"<form.*?</form>", section, re.S)
    assert 'method="post"' in form and 'enctype="multipart/form-data"' in form
    # HTMX sends it as soon as something is chosen, and takes only this section from the answer.
    for part in (f'hx-post="{UPLOAD}"', 'hx-encoding="multipart/form-data"', 'hx-trigger="change"',
                 'hx-target="#photos"', 'hx-select="#photos"'):
        assert part in form
    camera, chooser = re.findall(r'<input type="file"[^>]*>', form)
    assert 'accept="image/*"' in camera and 'capture="environment"' in camera and "multiple" not in camera
    assert 'accept="image/*"' in chooser and "multiple" in chooser and "capture" not in chooser
    assert "Saving photos..." in form
    assert re.search(r"<noscript>\s*<button[^>]*>Save</button>\s*</noscript>", form)


def test_script_lets_you_choose_the_same_photos_again(owner):
    # A browser says nothing if the same files are chosen twice, so the field is emptied after a failure.
    assert "form.reset(); // So that the same photos can be chosen again." in owner.get("/static/app.js").text


def test_browser_asks_before_photos_that_are_being_sent_are_lost(owner):
    script = owner.get("/static/app.js").text
    assert 'document.addEventListener("htmx:beforeSend", askToStay(true));' in script
    # Not any longer than that. A logout during the upload opens the login page by itself, and nobody has to agree.
    assert '["htmx:beforeOnLoad", "htmx:sendError"]) document.addEventListener(name, askToStay(false));' in script


def test_photo_folder_is_not_in_git():
    project = Path(__file__).resolve().parent.parent
    if not (project / ".git").exists():
        pytest.skip("This copy of RefurbLog is not from git.")
    checked = subprocess.run(["git", "check-ignore", "-q", "data/photos/x.jpg"], cwd=project, check=False)
    assert checked.returncode == 0
