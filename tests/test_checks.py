import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from threading import Event
from time import sleep

import pytest
from conftest import PASSWORD, add_device, edit, fields_in, read_form, read_token, sell, submit, words
from markupsafe import escape
from sqlalchemy import select, update

from refurblog import check_store
from refurblog.check_store import CheckDoesNotFit
from refurblog.database import get_db
from refurblog.models import Check, Device

LAPTOP = [
    "Powers on", "BIOS lock", "Screen", "Keyboard", "Trackpad", "USB ports", "Video output", "Charging port",
    "Wi-Fi and Bluetooth", "Webcam", "Speakers and microphone", "Battery", "Drive health",
]
PHONE = [
    "Powers on", "iCloud or Google lock", "IMEI check", "Screen and touch", "Buttons", "Cameras",
    "Speakers and microphone", "Charging port", "Wi-Fi and mobile signal", "Battery health",
]
CHANGED = "This device was changed in the meantime."
RESULTS_GO_TOO = "Its test results are deleted too."
TOO_LONG = "Use at most 200 characters."


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Change `clock.day` to go to another day."""

    class Clock:
        day = date(2026, 12, 27)

    monkeypatch.setattr(check_store, "today", lambda: Clock.day)
    return Clock


@dataclass
class Shown:
    """An item as the page shows it: its result, the date, and its note with the word beside that."""

    result: str
    day: str
    note: str
    is_open: bool
    said: str


def plain(text):
    """What someone sees of this text. The names that only screen readers get are left out."""
    text = re.sub(r'<span class="unseen">.*?</span>', "", text)
    return " ".join(re.sub(r"<[^>]*>", " ", text).split())


def lines(page):
    """The checklist on this page, by name and in its order."""
    found = {}
    for part in re.findall(r'<li>\s*<form id="check-.*?</li>', page.text, re.S):
        [name] = re.findall(r"<legend>(.*?)</legend>", part, re.S)
        # Exactly one of the three is picked.
        [result] = re.findall(r'aria-pressed="true"[^>]*>([^<]*)<', part)
        assert re.findall(r'name="result" value="(\w+)"', part) == ["pass", "fail", "not_tested"]
        found[plain(name)] = Shown(
            result=result,
            day="".join(re.findall(r'<p class="hint day">(.*?)</p>', part)),
            note=re.search(r'<input type="text"[^>]* value="([^"]*)"', part)[1],
            is_open="<details open" in part,
            said=plain(re.search(r'<div id="saved-\w+"[^>]*>(.*?)</div>', part, re.S)[1]),
        )
    return found


def marks(page):
    """The checkmarks on this page, each with its date and its button."""
    return [plain(form) for form in re.findall(r'<form id="mark-.*?</form>', page.text, re.S)]


def show(client, device_id=1):
    return client.get(f"/devices/{device_id}")


def send(client, address, **fields):
    """Send a form that is on the page of the first device. `fields` has the button, or what is typed."""
    return client.post(address, data=fields_in(show(client), address).to_dict() | fields)


def tap(client, item, result):
    return send(client, f"/devices/1/checks/{item}", result=result)


def write(client, item, note):
    return send(client, f"/devices/1/checks/{item}/note", note=note)


def mark(client, item, done="yes"):
    return send(client, f"/devices/1/marks/{item}", done=done)


def rows(app):
    """Every saved item, in the order they were added."""
    with app.app_context():
        found = get_db().scalars(select(Check).order_by(Check.id))
        return [(check.item, check.result, check.note) for check in found]


def to_pile(client):
    address = "/devices/1/for-parts"
    assert client.post(address, data=read_form(client, address)).status_code == 302


# The lists


def test_checklist_of_a_laptop(owner):
    add_device(owner)
    page = show(owner)
    assert [(name, item.result) for name, item in lines(page).items()] == [
        ("BIOS lock Pass means no lock" if name == "BIOS lock" else name, "Not tested") for name in LAPTOP
    ]
    assert not any(item.day or item.note or item.is_open or item.said for item in lines(page).values())
    assert "0 of 13 tested" in words(page) and "failed" not in words(page)
    assert marks(page) == ["Vents cleaned Done", "Thermal paste changed Done", "Drive wiped Done"]


@pytest.mark.parametrize("kind", ["phone", "tablet"])
def test_checklist_of_a_phone_and_a_tablet(owner, kind):
    add_device(owner, type=kind)
    page = show(owner)
    hints = {"iCloud or Google lock": " Pass means no lock", "IMEI check": " Pass means not blocked"}
    assert list(lines(page)) == [name + hints.get(name, "") for name in PHONE]
    assert "0 of 10 tested" in words(page)
    assert marks(page) == ["Reset and signed out Done"] and "Vents cleaned" not in page.text


# Results


def test_pass_and_fail(owner, clock):
    add_device(owner)
    tap(owner, "powers_on", "pass")
    clock.day = date(2026, 12, 28)
    tap(owner, "screen", "fail")
    page = show(owner)
    tested = {name: (item.result, item.day) for name, item in lines(page).items() if item.result != "Not tested"}
    assert tested == {"Powers on": ("Pass", "27 December 2026"), "Screen": ("Fail", "28 December 2026")}
    assert "2 of 13 tested, 1 failed" in words(page)
    # A new test of the same item.
    tap(owner, "powers_on", "fail")
    page = show(owner)
    assert (lines(page)["Powers on"].result, lines(page)["Powers on"].day) == ("Fail", "28 December 2026")
    assert "2 of 13 tested, 2 failed" in words(page)


def test_back_to_not_tested(app, owner):
    add_device(owner)
    tap(owner, "screen", "fail")
    write(owner, "screen", "Two bright spots")
    tap(owner, "screen", "not_tested")
    page = show(owner)
    assert lines(page)["Screen"] == Shown("Not tested", "", "Two bright spots", True, "Saved")
    assert "0 of 13 tested" in words(page) and "failed" not in words(page)
    write(owner, "screen", "")
    assert rows(app) == []


# Notes


def test_note(app, owner):
    add_device(owner)
    write(owner, "screen", " Two bright spots, left ")
    assert rows(app) == [("screen", "not_tested", "Two bright spots, left")]
    shown = lines(show(owner))
    assert shown["Screen"] == Shown("Not tested", "", "Two bright spots, left", True, "Saved")
    assert [name for name, item in shown.items() if item.is_open or item.said] == ["Screen"]

    answer = write(owner, "screen", "x" * 201)
    refused = lines(answer)["Screen"]
    assert answer.status_code == 422 and "Not saved yet." in words(answer)
    assert (refused.note, refused.is_open, refused.said) == ("x" * 201, True, TOO_LONG)
    assert answer.text.count(TOO_LONG) == 1
    assert rows(app) == [("screen", "not_tested", "Two bright spots, left")]
    assert write(owner, "screen", "x" * 200).status_code == 302

    write(owner, "screen", "")
    assert rows(app) == []
    assert lines(show(owner))["Screen"] == Shown("Not tested", "", "", False, "")


def test_long_note_of_an_item_without_one(app, owner):
    # Its line is closed as long as it has no note. The message would be hidden in there.
    add_device(owner)
    refused = lines(write(owner, "screen", "x" * 201))["Screen"]
    assert (refused.is_open, refused.said) == (True, TOO_LONG) and rows(app) == []


@pytest.mark.parametrize("note", ['"><script>alert(1)</script>', "Екран 'ќ'"])
def test_note_with_html_is_only_text(owner, note):
    add_device(owner)
    write(owner, "screen", note)
    page = show(owner)
    assert lines(page)["Screen"].note == str(escape(note)) and "<script>" not in page.text
    assert fields_in(page, "/devices/1/checks/screen/note")["note"] == note


# Checkmarks


def test_checkmark_and_undo(owner, clock):
    add_device(owner)
    mark(owner, "vents")
    assert marks(show(owner))[0] == "Vents cleaned 27 December 2026 Undo"
    clock.day = date(2026, 12, 28)
    # A second one comes from an old tab. The first date stays.
    mark(owner, "vents")
    assert marks(show(owner)) == [
        "Vents cleaned 27 December 2026 Undo", "Thermal paste changed Done", "Drive wiped Done"
    ]
    # The button that is on the page now sends what undoes it.
    [value] = re.findall(r'id="mark-vents-button" name="done" value="([^"]*)"', show(owner).text)
    mark(owner, "vents", value)
    assert marks(show(owner))[0] == "Vents cleaned Done"
    mark(owner, "vents")
    assert marks(show(owner))[0] == "Vents cleaned 28 December 2026 Undo"
    assert "0 of 13 tested" in words(show(owner))  # A checkmark is not a test.


# A device that changes


def test_type_change_shows_the_other_list(app, owner):
    add_device(owner)
    for item in ("powers_on", "sound", "charging", "screen"):
        tap(owner, item, "pass")
    write(owner, "sound", "A bit quiet")
    mark(owner, "vents")
    before, laptop = rows(app), words(show(owner))

    edit(owner, 1, type="phone")
    page = show(owner)
    assert len(lines(page)) == 10 and marks(page) == ["Reset and signed out Done"]
    passed = [name for name, item in lines(page).items() if item.result == "Pass"]
    assert passed == ["Powers on", "Speakers and microphone", "Charging port"]
    assert lines(page)["Speakers and microphone"].note == "A bit quiet"
    assert "3 of 10 tested" in words(page) and rows(app) == before

    edit(owner, 1, type="laptop")
    assert words(show(owner)) == laptop and rows(app) == before


@pytest.mark.parametrize(("place", "fields"), [
    ("checks/keyboard", {"result": "pass"}),
    ("checks/keyboard/note", {"note": "Text"}),
    ("checks/keyboard/note", {"note": "x" * 201}),
    ("checks/keyboard", {"result": "maybe"}),
    ("marks/vents", {"done": "yes"}),
    ("marks/vents", {"done": ""}),
    # These were never on any list.
    ("checks/engine", {"result": "pass"}),
    ("checks/vents", {"result": "pass"}),
    ("marks/screen", {"done": "yes"}),
])
def test_item_that_is_not_on_the_list(app, owner, place, fields):
    add_device(owner)
    tap(owner, "keyboard", "fail")
    mark(owner, "vents")
    before, token = rows(app), read_token(show(owner))
    edit(owner, 1, type="tablet")
    answer = owner.post(f"/devices/1/{place}", data={"csrf_token": token} | fields)
    assert answer.status_code == 409 and CHANGED in words(answer)
    assert len(lines(answer)) == 10 and rows(app) == before


def test_type_changed_while_a_result_is_being_saved(app, owner, monkeypatch):
    add_device(owner)

    def too_late(*_):
        raise CheckDoesNotFit

    monkeypatch.setattr("refurblog.checks.set_result", too_late)
    answer = tap(owner, "screen", "pass")
    assert answer.status_code == 409 and CHANGED in words(answer) and rows(app) == []


@pytest.mark.parametrize("fields", [{"result": "maybe"}, {"result": "done"}, {"result": ""}, {}])
def test_unknown_result_is_refused(app, owner, fields):
    add_device(owner)
    tap(owner, "screen", "fail")
    answer = send(owner, "/devices/1/checks/screen", **fields)
    assert answer.status_code == 422 and "Pick Pass, Fail or Not tested." in words(answer)
    assert lines(answer)["Screen"].result == "Fail"
    assert rows(app) == [("screen", "fail", "")]


@pytest.mark.parametrize("state", ["sold", "for parts"])
def test_sold_and_for_parts_devices(app, owner, state):
    add_device(owner, price="35", currency="EUR")
    tap(owner, "powers_on", "pass")
    sell(owner) if state == "sold" else to_pile(owner)
    assert lines(show(owner))["Powers on"].result == "Pass"
    tap(owner, "screen", "fail")
    write(owner, "screen", "Two bright spots")
    mark(owner, "wiped")
    assert rows(app) == [("powers_on", "pass", ""), ("screen", "fail", "Two bright spots"), ("wiped", "done", "")]
    assert "2 of 13 tested, 1 failed" in words(show(owner))


def test_delete_page_names_the_results(app, owner):
    add_device(owner)
    address = "/devices/1/delete"
    assert RESULTS_GO_TOO not in words(owner.get(address))
    tap(owner, "screen", "pass")
    assert RESULTS_GO_TOO in words(owner.get(address))
    tap(owner, "screen", "not_tested")
    assert RESULTS_GO_TOO not in words(owner.get(address))
    # Also one that only comes back with the other type.
    tap(owner, "screen", "pass")
    edit(owner, 1, type="phone")
    assert RESULTS_GO_TOO in words(owner.get(address))
    assert owner.post(address, data=read_form(owner, address)).location == "/" and rows(app) == []


def test_last_of_two_quick_taps_counts(app, owner, monkeypatch):
    """Also if both have to wait, because something else is being saved. SQLite alone would let any of them go first."""
    add_device(owner)
    second = app.test_client()
    submit(second, "/login", password=PASSWORD)
    token, second_token = read_token(show(owner)), read_token(show(second))
    address, save, first_is_here = "/devices/1/checks/screen", check_store.set_result, Event()

    def arrive(*values):
        first_is_here.set()
        return save(*values)

    monkeypatch.setattr("refurblog.checks.set_result", arrive)
    with app.app_context(), ThreadPoolExecutor(2) as pool:
        get_db().execute(update(Device).values(model="Being saved"))
        taps = [pool.submit(owner.post, address, data={"csrf_token": token, "result": "pass"})]
        assert first_is_here.wait(5)
        sleep(0.15)  # The first one looks again after longer and longer breaks.
        taps.append(pool.submit(second.post, address, data={"csrf_token": second_token, "result": "fail"}))
        sleep(0.05)
        get_db().rollback()
        assert [tap.result().status_code for tap in taps] == [302, 302]
    assert rows(app) == [("screen", "fail", "")]


# The login, old tabs and browsers without JavaScript

SAVES = [
    ("/devices/1/checks/screen", {"result": "pass"}),
    ("/devices/1/checks/screen/note", {"note": "Text"}),
    ("/devices/1/marks/vents", {"done": "yes"}),
]


@pytest.mark.parametrize(("address", "fields"), SAVES)
def test_checks_need_the_password_and_a_real_form(app, owner, address, fields):
    add_device(owner)
    stranger = app.test_client()
    assert stranger.post(address, data=fields).location.startswith("/login")
    # HTMX would put the login page into the list, so it is told to leave the page.
    answer = stranger.post(address, data=fields, headers={"HX-Request": "true", "HX-Current-URL": "/devices/1"})
    assert (answer.status_code, answer.headers["HX-Redirect"]) == (204, "/login?next=/devices/1")
    assert owner.post(address, data=fields).status_code == 400
    assert owner.get(address).status_code == 405
    assert rows(app) == []


@pytest.mark.parametrize(("address", "fields"), SAVES)
def test_device_deleted_in_another_tab(app, owner, address, fields):
    add_device(owner)
    token = read_token(show(owner))
    owner.post("/devices/1/delete", data=read_form(owner, "/devices/1/delete"))
    assert owner.post(address, data={"csrf_token": token} | fields).status_code == 404
    too_big = address.replace("/1/", f"/{2**63}/")
    assert owner.post(too_big, data={"csrf_token": token} | fields).status_code == 404
    assert rows(app) == []


def test_everything_works_without_javascript(app, owner):
    add_device(owner)
    page = show(owner).text
    # Enter saves a note, and there is a button for keyboards without it.
    assert page.count('<noscript><button class="button quiet">Save</button></noscript>') == 13
    for address, fields in SAVES:
        answer = send(owner, address, **fields)
        place = "mark-vents" if "marks" in address else "check-screen"
        assert (answer.status_code, answer.location) == (302, f"/devices/1#{place}")
        assert f'id="{place}"' in show(owner).text
    assert rows(app) == [("screen", "pass", "Text"), ("vents", "done", "")]


# With JavaScript


def test_one_tap_replaces_only_its_own_part(owner):
    add_device(owner)
    write(owner, "screen", "Text")
    page = show(owner).text
    ids = re.findall(r'\sid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    forms = [dict(re.findall(r'([\w-]+)="([^"]*)"', form)) for form in re.findall(r"<form ([^>]*hx-post[^>]*)>", page)]
    forms = [form for form in forms if form["action"] != "/devices/1/photos"]  # test_photos.py looks at that one.
    assert len(forms) == 3 + 13 + 13
    for form in forms:
        # Of two quick taps, and of two quick changes of a note, only the last one counts.
        assert form["hx-post"] == form["action"] and form["hx-sync"] == "this:replace"
        if form["action"].endswith("/note"):
            item = form["action"].split("/")[-2]
            assert form["hx-target"] == f"#saved-{item}" and form["hx-select"] == f"#saved-{item} p"
            assert (form["hx-swap"], form["hx-trigger"]) == ("innerHTML", "change, submit")
            assert f"saved-{item}" in ids
        else:
            # The new form works at once, so a quick second tap does not reload the page.
            assert form["hx-select"] == f"#{form['id']}" and form["hx-swap"] == "outerHTML settle:0ms"
            assert "hx-target" not in form
            assert form.get("hx-select-oob") == ("#tested" if "check-" in form["id"] else None)
    assert "tested" in ids
    # HTMX gives the focus back to the button with the same id.
    buttons = re.findall(r'<button [^>]*name="(?:result|done)"[^>]*>', page)
    assert len(buttons) == 3 + 13 * 3 and all(' id="' in button for button in buttons)


def test_no_answer_for_ten_seconds_counts_as_not_saved(owner):
    """On weak Wi-Fi a request can hang. Without a limit, nobody would hear that it was not saved."""
    add_device(owner)
    page = show(owner).text
    sections = re.findall(r"""<section class="checks" hx-request='([^']*)'>(.*?)</section>""", page, re.S)
    assert [json.loads(limit) for limit, _ in sections] == [{"timeout": 10_000}] * 2
    # Every form that HTMX sends is in one of them, but not the one for photos. A large upload can take longer.
    assert sum(text.count("hx-post") for _, text in sections) == page.count("hx-post") - 1 == 3 + 13 + 13
    assert page.count("timeout") == 2 and "htmx:timeout" in owner.get("/static/app.js").text


def test_note_that_is_sent_while_the_page_is_left(app, owner):
    """The script sends the fields of the form by itself then. An answer of 200 is what it takes as saved."""
    add_device(owner)
    address, from_script = "/devices/1/checks/screen/note", {"HX-Request": "true"}
    fields = fields_in(show(owner), address).to_dict()
    assert fields.keys() == {"csrf_token", "note"}

    def leave(client, **changes):
        data = {name: text for name, text in (fields | changes).items() if text is not None}
        return client.post(address, data=data, headers=from_script, follow_redirects=True)

    answer = leave(owner, note="Two bright spots")
    assert answer.status_code == 200 and lines(answer)["Screen"].said == "Saved"
    assert rows(app) == [("screen", "not_tested", "Two bright spots")]
    # What is refused is never a 200, also after a logout.
    assert leave(owner, note="Other", csrf_token=None).status_code == 400
    assert leave(owner, note="x" * 201).status_code == 422
    assert leave(app.test_client(), note="Other").status_code == 204
    assert rows(app) == [("screen", "not_tested", "Two bright spots")]
    assert leave(owner, note="").status_code == 200 and rows(app) == []


def test_script_saves_a_note_when_the_page_is_left(owner):
    script = owner.get("/static/app.js").text
    # A page is hidden before it is closed or left. If Back shows it again as it was, it loads itself once more.
    assert all(f'"{name}"' in script for name in ("visibilitychange", "pageshow"))
    # But not while it shows a note that was not saved, because the text would be gone.
    assert 'if (!persisted || document.querySelector(".saved .error")) return;' in script
    # Without this header, a logout would answer with the login page, and that is a 200 too.
    assert "keepalive: true" in script and '"HX-Request": "true"' in script


def test_script_is_only_on_the_device_page(app, owner):
    add_device(owner)
    script = '<script src="/static/app.js" defer></script>'
    page = show(owner).text
    assert page.count(script) == 1 and page.index("/static/htmx-") < page.index(script)
    assert re.findall(r"<script(?! src=)", page) == [] and " style=" not in page
    assert re.search(r'<p [^>]*id="trouble" role="alert" hidden></p>', page)
    others = ["/", "/devices/add", "/devices/1/edit", "/devices/1/delete", "/devices/1/for-parts", "/parts", "/money"]
    assert [address for address in others if "app.js" in owner.get(address).text] == []
    assert "app.js" not in app.test_client().get("/login").text

    answer = owner.get("/static/app.js")
    assert answer.status_code == 200 and answer.mimetype == "text/javascript"
    assert len(answer.text.splitlines()) <= 70
    assert "This was not saved, because RefurbLog did not answer. Check your connection and try again." in answer.text
    assert "This was not saved. Reload the page and try again." in answer.text
    assert "Not saved. Press Enter to try again." in answer.text
