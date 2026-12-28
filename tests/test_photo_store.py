import re
import stat
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import pytest
from conftest import all_at_once
from sqlalchemy import delete, event, select
from sqlalchemy.exc import IntegrityError, OperationalError
from test_lot_store import add_single, everything

from refurblog import create_app
from refurblog.device_store import DeviceChanged, delete_device, device_state
from refurblog.models import Photo
from refurblog.photo_files import photos_removed
from refurblog.photo_store import add_photo, delete_photo, make_first
from refurblog.private_file import write_private


@pytest.fixture
def folder(data_dir):
    return data_dir / "photos"


@pytest.fixture
def phone(db):
    return add_single(db)


def add(db, device, *names):
    """Save a photo for each name. The name is also what is in the file."""
    for name in names:
        assert add_photo(db, device.id, name.encode(), f"key {name}")


def order(db, folder, device):
    """What is in the photos of this device, the first one first."""
    db.expire_all()
    return [(folder / photo.file_name).read_text() for photo in device.photos]


def on_disk(folder):
    return sorted(file.read_text() for file in folder.iterdir())


def photo_of(db, name):
    return db.scalar(select(Photo).where(Photo.form_key == f"key {name}"))


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_photo_is_saved_privately(db, folder, phone):
    add(db, phone, "one")
    [photo] = phone.photos
    assert re.fullmatch(r"[0-9a-f]{32}\.jpg", photo.file_name)
    assert [file.name for file in folder.iterdir()] == [photo.file_name]
    assert (folder / photo.file_name).read_bytes() == b"one"
    assert (mode(folder), mode(folder / photo.file_name)) == (0o700, 0o600)


def test_photos_keep_their_order(db, folder, phone):
    add(db, phone, "1", "2", "3")
    assert order(db, folder, phone) == ["1", "2", "3"]
    assert make_first(db, photo_of(db, "3").id)
    assert order(db, folder, phone) == ["3", "1", "2"]
    assert make_first(db, photo_of(db, "2").id)
    assert order(db, folder, phone) == ["2", "3", "1"]
    add(db, phone, "4")
    assert order(db, folder, phone) == ["2", "3", "1", "4"]
    assert make_first(db, photo_of(db, "2").id)
    assert order(db, folder, phone) == ["2", "3", "1", "4"]


def test_order_of_another_device_stays(db, folder, phone):
    other = add_single(db)
    add(db, phone, "1", "2")
    add(db, other, "a", "b")
    make_first(db, photo_of(db, "b").id)
    assert (order(db, folder, phone), order(db, folder, other)) == (["1", "2"], ["b", "a"])


def test_unknown_photo_cannot_be_the_first(db):
    assert make_first(db, 99) is False


def test_photo_sent_twice_is_saved_once(app, db, folder, phone):
    device_id = phone.id
    db.rollback()
    assert all_at_once(app, [lambda db: add_photo(db, device_id, b"one", "same")] * 4) == [True] * 4
    assert (order(db, folder, phone), on_disk(folder)) == (["one"], ["one"])


def test_photo_of_a_deleted_device(db, folder):
    assert add_photo(db, 99, b"one", "key") is False
    assert (db.scalars(select(Photo)).all(), on_disk(folder)) == ([], [])


def test_failed_save_leaves_no_file(db, folder, phone):
    add(db, phone, "1")
    with pytest.raises(IntegrityError):
        add_photo(db, phone.id, b"2", None)  # A photo without a key breaks a rule of the database.
    assert (order(db, folder, phone), on_disk(folder)) == (["1"], ["1"])


def test_deleted_photo_is_gone_from_the_disk(db, folder, phone):
    add(db, phone, "1", "2", "3")
    photo_id = photo_of(db, "2").id
    delete_photo(db, photo_id)
    assert (order(db, folder, phone), on_disk(folder)) == (["1", "3"], ["1", "3"])
    delete_photo(db, photo_id)
    assert (order(db, folder, phone), on_disk(folder)) == (["1", "3"], ["1", "3"])


def test_photo_whose_file_is_missing_can_be_deleted(db, folder, phone):
    add(db, phone, "1", "2")
    (folder / photo_of(db, "1").file_name).unlink()
    delete_photo(db, photo_of(db, "1").id)
    assert order(db, folder, phone) == ["2"]


def test_file_that_cannot_be_removed_keeps_its_photo(db, folder, phone):
    add(db, phone, "1", "2")
    before, photo_id, device_id = everything(db), phone.photos[0].id, phone.id
    folder.chmod(0o500)
    try:
        with pytest.raises(PermissionError):
            delete_photo(db, photo_id)
        with pytest.raises(PermissionError):
            delete_device(db, device_id)
    finally:
        folder.chmod(0o700)
    assert everything(db) == before
    assert on_disk(folder) == ["1", "2"]


@pytest.fixture
def slow_upload(db, phone):
    """Another request reads the database for a long time, so nobody can save. Saves give up quickly here."""
    engine = db.get_bind()
    event.listen(engine, "do_connect", lambda _dialect, _record, _args, options: options.update(timeout=0.1))

    def start():
        db.rollback()
        other = engine.connect()
        other.exec_driver_sql("SELECT * FROM devices").all()
        return other

    return start


@pytest.mark.parametrize("delete", [
    lambda db, device: delete_photo(db, device.photos[1].id), lambda db, device: delete_device(db, device.id)
])
def test_delete_that_cannot_be_saved_loses_no_photo(db, folder, phone, slow_upload, delete):
    add(db, phone, "1", "2", "3")
    before = everything(db)
    with slow_upload(), pytest.raises(OperationalError, match="locked"):
        delete(db, phone)
    db.rollback()
    assert everything(db) == before
    assert order(db, folder, phone) == on_disk(folder) == ["1", "2", "3"]


def test_one_file_that_cannot_be_removed_keeps_the_others(db, folder, phone):
    add(db, phone, "1", "2", "3")
    before = everything(db)
    # A folder is in the way of the second one.
    in_the_way = folder / f".deleted-{phone.photos[1].file_name}"
    in_the_way.mkdir()
    with pytest.raises(OSError):
        delete_device(db, phone.id)
    in_the_way.rmdir()
    assert everything(db) == before
    assert order(db, folder, phone) == on_disk(folder) == ["1", "2", "3"]


def test_one_photo_that_cannot_come_back_does_not_stop_the_others(db, folder, phone):
    add(db, phone, "1", "2", "3")
    first, second, third = [photo.file_name for photo in phone.photos]
    with pytest.raises(ZeroDivisionError) as problem, photos_removed([first, second, third]):
        (folder / first).mkdir()  # A folder is in its way.
        1 / 0
    assert [(folder / name).read_text() for name in (f".deleted-{first}", second, third)] == ["1", "2", "3"]
    assert first in problem.value.__notes__[0]  # So the log says where it is.


def test_one_file_that_stays_does_not_keep_the_others(db, folder, phone):
    add(db, phone, "1", "2", "3")
    names = [photo.file_name for photo in phone.photos]
    with pytest.raises(OSError), photos_removed(names):
        # A folder cannot be removed like a file.
        (folder / f".deleted-{names[0]}").unlink()
        (folder / f".deleted-{names[0]}").mkdir()
    assert [file.name for file in folder.iterdir()] == [f".deleted-{names[0]}"]


def test_id_of_a_deleted_photo_is_not_used_again(db, folder, phone):
    # Otherwise an old tab could delete a newer photo.
    add(db, phone, "1")
    old = photo_of(db, "1").id
    delete_photo(db, old)
    add(db, phone, "2")
    assert photo_of(db, "2").id > old


def test_failed_write_leaves_nothing_behind(tmp_path):
    (tmp_path / "photo.jpg").mkdir()
    with pytest.raises(OSError):
        write_private(tmp_path / "photo.jpg", b"one")
    assert [file.name for file in tmp_path.iterdir()] == ["photo.jpg"]


def test_deleted_device_takes_its_photo_files_along(db, folder, phone):
    other = add_single(db)
    add(db, phone, "1", "2")
    add(db, other, "a")
    delete_device(db, phone.id)
    assert (order(db, folder, other), on_disk(folder)) == (["a"], ["a"])
    assert len(db.scalars(select(Photo)).all()) == 1


def test_new_photo_changes_the_device_state(db, folder, phone):
    add(db, phone, "1")
    seen = device_state(phone)
    add(db, phone, "2")
    with pytest.raises(DeviceChanged):
        delete_device(db, phone.id, seen)
    assert on_disk(folder) == ["1", "2"]


def test_photo_folder_that_cannot_be_used_is_explained(data_dir, folder):
    folder.write_text("a file with the name of the folder")
    page = create_app(data_dir).test_client().get("/")
    assert page.status_code == 503 and str(folder) in page.text


def set_aside(folder, file_name):
    """Leave a photo as a power cut does in the middle of a delete."""
    (folder / file_name).rename(folder / f".deleted-{file_name}")


def test_start_finishes_a_delete(db, data_dir, folder, phone):
    add(db, phone, "1", "2")
    photo = photo_of(db, "1")
    set_aside(folder, photo.file_name)
    db.delete(photo)
    db.commit()
    create_app(data_dir)
    assert order(db, folder, phone) == on_disk(folder) == ["2"]


def test_start_undoes_a_delete_that_was_not_saved(db, data_dir, folder, phone):
    add(db, phone, "1", "2")
    set_aside(folder, photo_of(db, "1").file_name)
    db.rollback()
    create_app(data_dir)
    assert order(db, folder, phone) == on_disk(folder) == ["1", "2"]


def test_start_keeps_every_photo_without_the_mark(db, data_dir, folder, phone):
    # An older database was put back, so the newer photos have no row.
    add(db, phone, "1", "2")
    db.execute(delete(Photo))
    db.commit()
    names = sorted(file.name for file in folder.iterdir())
    (folder / f".deleted-{'0' * 32}.jpg").write_text("3")  # Without one of these, there is nothing to check.
    create_app(data_dir)
    assert sorted(file.name for file in folder.iterdir()) == names and on_disk(folder) == ["1", "2"]


def test_start_never_replaces_a_photo(db, data_dir, folder, phone, caplog):
    add(db, phone, "1")
    name = photo_of(db, "1").file_name
    (folder / f".deleted-{name}").write_text("other")
    db.rollback()
    create_app(data_dir)
    assert (folder / name).read_text() == "1" and (folder / f".deleted-{name}").read_text() == "other"
    assert name in caplog.text


def test_start_goes_on_if_a_file_cannot_be_removed(db, data_dir, folder, phone, caplog):
    add(db, phone, "1", "2", "3")
    first, second, _third = [photo.file_name for photo in phone.photos]
    # A folder cannot be removed like a file.
    (folder / f".deleted-{'0' * 32}.jpg").mkdir()
    for name in (first, second):
        set_aside(folder, name)
    db.delete(phone.photos[1])
    db.commit()
    assert create_app(data_dir).test_client().get("/start").status_code == 200
    assert f".deleted-{'0' * 32}.jpg" in caplog.text
    (folder / f".deleted-{'0' * 32}.jpg").rmdir()
    assert order(db, folder, phone) == on_disk(folder) == ["1", "3"]


def test_start_waits_for_a_delete_that_is_still_running(db, data_dir, folder, phone):
    # Its file has the mark and its row is still there for everyone else, but in a moment it is gone.
    add(db, phone, "1", "2")
    photo = photo_of(db, "1")
    name = photo.file_name
    db.delete(photo)
    db.flush()
    set_aside(folder, name)
    with ThreadPoolExecutor(1) as pool:
        start = pool.submit(create_app, data_dir)
        sleep(0.5)
        assert not start.done() and (folder / f".deleted-{name}").exists()
        db.commit()
        start.result()
    assert order(db, folder, phone) == on_disk(folder) == ["2"]


def test_start_goes_on_if_the_database_stays_locked(db, data_dir, folder, phone, caplog):
    add(db, phone, "1")
    name = photo_of(db, "1").file_name
    set_aside(folder, name)
    db.delete(photo_of(db, "1"))
    db.flush()  # This one never ends.
    assert create_app(data_dir).test_client().get("/start").status_code == 200
    assert "locked" in caplog.text and (folder / f".deleted-{name}").exists()
