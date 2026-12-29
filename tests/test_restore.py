import shutil
from datetime import date
from io import BytesIO

import pytest
from conftest import (
    PASSWORD,
    add_cost,
    add_device,
    add_lot,
    add_part,
    change_status,
    fields_in,
    read_form,
    read_hidden,
    read_token,
    sell,
    submit,
    words,
)
from PIL import Image
from sqlalchemy import select
from test_backups import (  # noqa: F401 (filled and folder are fixtures)
    back_up,
    contents,
    copies,
    filled,
    folder,
    january,
    listed,
    lose_photo,
    names_in,
    photo,
    rows,
    take_photo,
)

from refurblog import create_app
from refurblog.backups import OtherBackups, choose_folder, make_backup, restore_steps
from refurblog.database import get_db, home_currency
from refurblog.models import Device, Lot
from refurblog.sums import device_sums, lot_sums

STEPS = """\
How to restore a RefurbLog backup

1. Stop RefurbLog.
2. Rename the data folder {data}, for example to data-old. Do not delete it.
3. Make a new, empty data folder with the old name.
4. Copy the newest refurblog-....db from this folder into it, and name it refurblog.db.
5. Copy the folder photos from this folder into it.
6. The user that runs RefurbLog must be able to write to the new folder and everything in it.
7. Start RefurbLog and log in with the password from the day of the backup.
8. Check your devices and photos. Then open Settings and save the backup folder again. Until then,
   RefurbLog makes no new backups in this folder.
"""


def send(client, address, **fields):
    """Fill in the form of the page with this address."""
    answer = client.post(address, data=read_form(client, address) | fields)
    assert answer.status_code == 302, words(answer)


def tap(client, item, result):
    address = f"/devices/1/checks/{item}"
    form = fields_in(client.get("/devices/1"), address).to_dict()
    assert client.post(address, data=form | {"result": result}).status_code < 400


def upload(client, device_id, *colors):
    """Send a photo in each of these colors through the page."""
    files = []
    for color in colors:
        file = BytesIO()
        Image.new("RGB", (60, 40), color).save(file, "JPEG")
        files.append((BytesIO(file.getvalue()), f"{color}.jpg"))
    address = f"/devices/{device_id}/photos"
    page = client.get(f"/devices/{device_id}")
    data = {"csrf_token": read_token(page), "once": read_hidden(page, "once"), "photos": files}
    assert client.post(address, data=data, content_type="multipart/form-data").status_code == 302


def fill_the_shop(client):
    """A lot, single, sold and For parts devices, costs, moved and sold parts, checks and 3 photos."""
    add_lot(client)
    add_cost(client, "/lots/1", price="20")
    add_device(client, model="Pixel 6a", type="phone", price="60", currency="EUR")
    add_device(client, model="ThinkPad T480", price="80", currency="EUR")
    add_cost(client, "/devices/1", price="12.50")
    add_cost(client, "/money", price="9", spent_on="2026-12-25")
    add_part(client, name="SSD", kind="drive", where="installed", device="4")
    add_part(client, name="RAM", kind="ram", where="installed", device="4")
    send(client, "/devices/4/for-parts")
    send(client, "/parts/1/take-out", price="15", taken_on="2026-12-25")
    send(client, "/parts/1/put-in", device="1")
    send(client, "/parts/2/take-out", price="10", taken_on="2026-12-25")
    send(client, "/parts/2/sale", price="25", sold_on="2026-12-26")
    sell(client, 2, price="150", sold_on="2026-12-26")
    sell(client, 6, price="70", sold_on="2026-12-27")
    tap(client, "powers_on", "pass")
    tap(client, "screen", "fail")
    upload(client, 1, "red", "blue")
    upload(client, 5, "lime")


def everything(app, client):
    """All that has to be the same after a restore."""
    data = app.extensions["refurblog_photos"].parent
    with app.app_context():
        home = home_currency()
        devices = get_db().scalars(select(Device).order_by(Device.id)).all()
        photos = [saved.id for device in devices for saved in device.photos]
        money = {
            "devices": {
                device_id: (sums.price, sums.own_costs, sums.part_costs, sums.cost, sums.profit)
                for device_id, sums in device_sums(devices, home).items()
            },
            "lots": [vars(lot_sums(lot, home)) for lot in get_db().scalars(select(Lot).order_by(Lot.id))],
        }
        device_ids = [device.id for device in devices]
    # Every device page shows its costs and profit, and the page of the lot how much is back.
    addresses = ["/money", "/parts", "/lots/1", *(f"/devices/{device_id}" for device_id in device_ids)]
    pages = {}
    for address in addresses:
        page = client.get(address)
        assert page.status_code == 200
        pages[address] = words(page)
    return {
        "rows": rows(data / "refurblog.db"),
        "money": money,
        "pages": pages,
        "photos": {photo_id: client.get(f"/photos/{photo_id}/file").data for photo_id in photos},
        "files": contents(data / "photos"),
    }


def restore(data_dir, backup_folder):
    """Do what HOW-TO-RESTORE.txt says, with nothing but file copies."""
    data_dir.rename(data_dir.with_name("data-old"))
    data_dir.mkdir()
    newest = max(backup_folder.glob("refurblog-*.db"), key=lambda file: file.name)
    shutil.copy(newest, data_dir / "refurblog.db")
    shutil.copytree(backup_folder / "photos", data_dir / "photos")
    return create_app(data_dir)


@pytest.mark.parametrize("normal_folder", [False, True])
def test_full_restore(app, owner, tmp_path, normal_folder):
    data_dir = tmp_path / "data"
    fill_the_shop(owner)
    typed = "" if normal_folder else str(tmp_path / "nas")
    if typed:
        (tmp_path / "nas").mkdir()
        choose_folder(data_dir, typed)
    before = everything(app, owner)
    assert len(before["photos"]) == 3 and all(before["photos"].values())
    assert [device_id for device_id, sums in before["money"]["devices"].items() if sums[-1] is not None] == [2, 6]
    assert len(before["rows"]["devices"]) == 6 and len(before["rows"]["part_moves"]) == 2
    make_backup(data_dir, typed, date(2026, 12, 28))

    lose_photo(app, names_in(data_dir / "photos")[0])
    upload(owner, 1, "white")
    send(owner, "/devices/5/delete")
    add_cost(owner, "/devices/1", price="99")
    change_status(owner, 3, status="kept")
    add_device(owner, model="Too late")
    assert everything(app, owner) != before

    restored = restore(data_dir, tmp_path / "data-old" / "backups" if normal_folder else tmp_path / "nas")
    client = restored.test_client()
    assert submit(client, "/login", password=PASSWORD).status_code == 302
    after = everything(restored, client)
    for part, value in before.items():
        assert after[part] == value, part


def test_every_kept_copy_can_be_restored(app, filled, folder, tmp_path):  # noqa: F811
    then = {}
    for day in range(1, 11):
        new = take_photo(app, f"photo of day {day}")
        then[day] = contents(filled / "photos")
        back_up(filled, folder, day)
        if day % 3:
            lose_photo(app, new)
        if day == 5:
            lose_photo(app, names_in(filled / "photos")[0])
    assert copies(folder) == [4, 5, 6, 7, 8, 9, 10]
    for day in copies(folder):
        copy = folder / f"refurblog-202601{day:02}.db"
        assert listed(copy) == set(then[day])
        data_dir = tmp_path / f"day-{day}"
        data_dir.mkdir()
        shutil.copy(copy, data_dir / "refurblog.db")
        shutil.copytree(folder / "photos", data_dir / "photos")
        client = create_app(data_dir).test_client()
        assert submit(client, "/login", password=PASSWORD).status_code == 302
        with client.application.app_context():
            shown = {saved.id: saved.file_name for saved in get_db().get(Device, 1).photos}
        assert set(shown.values()) == set(then[day])
        for photo_id, name in shown.items():
            assert client.get(f"/photos/{photo_id}/file").data == then[day][name]


def test_restore_does_not_touch_the_good_backups(app, owner, tmp_path):
    data_dir, nas = tmp_path / "data", tmp_path / "nas"
    nas.mkdir()
    add_device(owner)
    take_photo(app, "one")
    choose_folder(data_dir, str(nas))
    back_up(data_dir, nas, *range(1, 8))
    good = contents(nas)

    # Someone tries the backup on a second computer that reaches the same NAS.
    second = tmp_path / "second"
    second.mkdir()
    shutil.copy(nas / "refurblog-20260101.db", second / "refurblog.db")
    shutil.copytree(nas / "photos", second / "photos")
    create_app(second)
    for day in (7, 8, 9):
        with pytest.raises(OtherBackups):
            make_backup(second, str(nas), january(day))
    with pytest.raises(OtherBackups):
        choose_folder(second, str(nas))
    assert contents(nas) == good
    back_up(data_dir, nas, 7)  # The first one goes on.

    choose_folder(second, str(nas), take_over=True)
    back_up(second, nas, 8)
    assert copies(nas) == [2, 3, 4, 5, 6, 7, 8]
    assert (nas / "photos" / names_in(nas / "photos")[0]).read_bytes() == photo("one")


def test_restore_steps_name_the_right_folders(filled, folder):  # noqa: F811
    assert restore_steps(filled, str(folder)) == STEPS.format(data=filled)
    back_up(filled, folder, 1)
    assert (folder / "HOW-TO-RESTORE.txt").read_text() == STEPS.format(data=filled)

    normal = restore_steps(filled, "")
    make_backup(filled, "", january(1))
    assert (filled / "backups" / "HOW-TO-RESTORE.txt").read_text() == normal
    assert f"Rename the data folder {filled}, for example to data-old." in normal
    assert "4. Copy the newest refurblog-....db from data-old/backups into it, and name it refurblog.db." in normal
    assert "5. Copy the folder photos from data-old/backups into it." in normal
    assert normal.endswith("8. Check your devices and photos.\n") and "this folder" not in normal
