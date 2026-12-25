import re

import pytest
from conftest import add_device
from markupsafe import escape

from refurblog.models import STATUSES


def open_panel(page):
    """The text of the one open panel."""
    panels = re.findall(r'<section class="panel"[^>]*>(.*?)</section>', page, re.DOTALL)
    assert len(panels) == 1
    return panels[0]


def drawing(page):
    drawings = re.findall(r'<svg[^>]* role="img".*?</svg>', page, re.DOTALL)
    assert len(drawings) == 1
    return drawings[0]


def test_empty_home_leads_to_adding(owner):
    page = owner.get("/").text
    assert "No devices yet." in page and 'class="panel"' not in page
    assert page.count('href="/devices/add"') == 2  # in the header and in the middle


def test_newest_device_comes_first(owner):
    for model in ("Oldest", "Middle", "Newest"):
        add_device(owner, model=model)
    page = owner.get("/").text
    rows = re.findall(r'class="row[^"]*"[^>]*href="([^"]+)"', page)
    assert rows == [f"/?device={n}#device-{n}" for n in (3, 2, 1)]
    assert all(f'id="device-{n}"' in page for n in (3, 2, 1))
    assert "Newest" in open_panel(page) and "unasked" in page
    assert "No devices yet." not in page


def test_picked_device_opens(owner):
    add_device(owner, model="First", cpu="i5-1135G7", ram_gb="16", drive_type="ssd", drive_gb="240")
    add_device(owner, model="Second")
    page = owner.get("/?device=1").text
    panel = open_panel(page)
    assert "First" in panel and "i5-1135G7, 16 GB, 240 GB SSD" in panel and "20261224-01" in panel
    assert "Arrived" in panel and "Second" not in panel
    assert 'href="/devices/1"' in panel and "unasked" not in page
    assert page.count('aria-current="true"') == 1


@pytest.mark.parametrize("wrong", ["99", "abc", "-1", "9" * 30, "9" * 5000, ""])
def test_unknown_pick_shows_the_plain_list(owner, wrong):
    add_device(owner)
    page = owner.get(f"/?device={wrong}")
    assert page.status_code == 200 and "unasked" in page.text


def test_device_on_the_way_is_listed_without_a_number(owner):
    add_device(owner, status="on_the_way")
    page = owner.get("/").text
    assert "On the way" in open_panel(page) and "20261224" not in page
    assert "None" not in page.split('id="list"')[1]


@pytest.mark.parametrize(
    ("fields", "expected", "missing"),
    [
        ({"battery_health": "78", "charger": "no"}, ["78%", "No charger"], ["not tested"]),
        (
            {"battery_health": "0", "charger": "yes"},
            ["0%", "Charger"],
            ["not tested", "No charger", "Charger not noted"],
        ),
        ({}, ["?", "not tested", "Charger not noted"], ["%", "No charger"]),
    ],
)
@pytest.mark.parametrize("address", ["/", "/devices/1"])
def test_drawing_says_only_what_is_known(owner, address, fields, expected, missing):
    add_device(owner, **fields)
    picture = drawing(owner.get(address).text)
    assert [text for text in expected if text not in picture] == []
    assert [text for text in missing if text in picture] == []


@pytest.mark.parametrize(
    ("fields", "label"),
    [
        ({"battery_health": "78", "charger": "no"}, "Dell at 78% battery, no charger"),
        ({"battery_health": "0", "charger": "yes"}, "Dell at 0% battery, with a charger"),
        ({}, "Dell, battery not tested, charger not noted"),
    ],
)
def test_drawing_can_be_read_aloud(owner, fields, label):
    add_device(owner, model="Dell", **fields)
    assert f'aria-label="{label}"' in drawing(owner.get("/").text)


def test_every_type_has_its_own_drawing(owner):
    pictures = set()
    for number, code in enumerate(("laptop", "phone", "tablet"), start=1):
        add_device(owner, type=code)
        pictures.add(drawing(owner.get(f"/?device={number}").text))
    assert len(pictures) == 3


def test_every_status_has_its_square(owner):
    css = owner.get("/static/app.css").text
    assert all(re.search(rf"\.status-{code}\b", css) for code in STATUSES)
    add_device(owner, status="waiting")
    assert "status-waiting" in owner.get("/").text
    assert "status-waiting" in owner.get("/devices/1").text


@pytest.mark.parametrize("model", ['"><script>alert(1)</script>', 'Лаптоп "ќ"', "x" * 200])
def test_text_shows_as_typed(owner, model):
    add_device(owner, model=model)
    page = owner.get("/").text
    assert str(escape(model)) in open_panel(page) and "<script>" not in page


def test_no_styles_the_browser_would_block(owner):
    add_device(owner)
    for address in ("/", "/devices/add", "/devices/1"):
        assert " style=" not in owner.get(address).text
