import html
import re
from datetime import timedelta
from urllib.parse import urlencode

import pytest
from conftest import add_device, add_lot, change_status, edit, fields_in, first_start, words
from sqlalchemy import event
from werkzeug.datastructures import MultiDict

from refurblog.database import get_db
from refurblog.device_list import View, bought_on, days_ago, days_unsold, read_view
from refurblog.device_store import today
from refurblog.lot_store import LotDevice
from refurblog.lot_store import add_lot as save_lot
from refurblog.models import Device, Lot

EACH = {"mode": "each", "price": ""}


def open_list(client, **view):
    page = client.get("/?" + urlencode(view))
    assert page.status_code == 200
    return page


def text_of(part):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", part)).split())


def names(client, **view):
    """The names in the list, from top to bottom."""
    return [text_of(name) for name in re.findall(r'class="row.*?<strong>(.*?)</strong>', open_list(client, **view).text, re.S)]


def grouped(client, **view):
    """Every heading in the list with the names below it."""
    parts = open_list(client, **view).text.split('class="group-title"')[1:]
    return [
        (text_of("<" + part.split("</h2>")[0]), re.findall(r'class="row.*?<strong>(.*?)</strong>', part, re.S))
        for part in parts
    ]


def prices(client, **view):
    return [text_of(price) for price in re.findall(r'<span class="amount">(.*?)</span>', open_list(client, **view).text)]


def panel(page):
    return text_of(re.search(r'<section class="panel".*?</section>', page.text, re.S)[0])


def days_back(days):
    return (today() - timedelta(days=days)).isoformat()


@pytest.fixture
def shop(owner):
    """A lot with a laptop and a phone, and two devices of their own."""
    old = days_back(10)
    add_lot(
        owner, ("Dell 14", "Pixel"), name="December lot", price="100", shares=["60", ""],
        row_type=["laptop", "phone"], bought_on=days_back(5), got_on=days_back(5),
    )
    add_device(owner, model="ThinkPad", price="110", currency="EUR", bought_on=old, got_on=old, status="listed")
    add_device(owner, model="iPad", type="tablet", got_on=days_back(1))
    return owner


# Search


@pytest.mark.parametrize("q", [
    "dell", "DELL", '14"', "14”", "14″", "20261225-01", "25-01", "cn-0abc", "december", "лаптоп", "кабел",
    "dell 14", "14 dell", "  dell  ", "december cn-0", "ｄｅｌｌ",
])
def test_search_finds_it(owner, q):
    add_lot(owner, ("14”",), name="December ЛАПТОП")
    edit(owner, 1, brand="Dell", serial="CN-0ABC", note="Без Кабел")
    add_device(owner, model="Other", got_on="2026-12-24")
    assert names(owner, q=q) == ["Dell 14”"]


@pytest.mark.parametrize(("model", "q"), [("Moto’s", "moto's"), ("Moto's", "MOTO’S"), ("Groß", "GROSS")])
def test_other_signs_and_letters(owner, model, q):
    add_device(owner, model=model)
    assert names(owner, q=q) == [model]


def test_every_word_must_match(shop):
    page = open_list(shop, q="dell thinkpad")
    assert "Nothing found for “dell thinkpad”." in words(page)
    assert 'class="row' not in page.text and 'class="panel"' not in page.text and "No devices yet" not in page.text


def test_words_do_not_run_from_one_field_into_the_next(owner):
    add_device(owner, model="Dell", serial="123")
    assert names(owner, q="dell123") == names(owner, q="1ll") == []


def test_note_of_the_lot_is_searched_too(owner):
    add_lot(owner, ("Dell",), note="From the market")
    add_device(owner, model="Other")
    assert names(owner, q="market") == ["Dell"]


@pytest.mark.parametrize("q", ["<b>x</b>", "%", "_", '" onfocus="alert(1)', "x" * 5000, "ќ’ß"])
def test_search_shows_signs_as_typed(owner, q):
    add_device(owner)
    page = open_list(owner, q=q)
    assert "Nothing found for" in page.text and "<b>x" not in page.text and 'onfocus="' not in page.text
    assert fields_in(page, "/")["q"] == q


@pytest.mark.parametrize("q", ["", "   "])
def test_empty_search_shows_everything(shop, q):
    assert names(shop, q=q) == ["iPad", "ThinkPad", "Pixel", "Dell 14"]


# Sort


def test_newest_first(shop):
    assert names(shop) == ["iPad", "ThinkPad", "Pixel", "Dell 14"]


def test_sort_by_price(client):
    first_start(client, currency="MKD")
    add_device(client, model="Euro", price="50", currency="EUR", rate="61.5", rate_for="EUR")
    add_device(client, model="Nothing")
    add_device(client, model="Denar", price="2000", currency="MKD")
    add_device(client, model="Free", price="0", currency="MKD")
    assert names(client, sort="price") == ["Euro", "Denar", "Free", "Nothing"]
    assert prices(client, sort="price") == ["3,075", "2,000", "0", ""]


def test_equal_prices_stay_newest_first(owner):
    add_lot(owner, ("First", "Second"))
    assert names(owner, sort="price") == ["Second", "First"]


def test_shares_in_the_list_add_up(client):
    # Rounded alone they would be 0.85 each, but the lot costs 2.56.
    first_start(client, currency="EUR")
    add_lot(client, ("Dell", "Acer", "HP"), price="3", currency="USD", rate="1.17", rate_for="USD")
    assert prices(client) == ["0.85", "0.86", "0.85"]
    # Also if the search leaves out the others.
    assert prices(client, q="acer") == ["0.86"]
    assert grouped(client, group="lot")[0][0] == "December laptops 2.56 EUR"


def test_list_rounds_like_the_page_of_a_device(client):
    first_start(client, currency="EUR")
    add_lot(
        client, ("Dell", "Acer", "HP"), price="4.50", shares=["1", "1.50", "2"],
        currency="USD", rate="1.17", rate_for="USD",
    )
    on_pages = [re.search(r"\(([\d.]+) EUR\)", client.get(f"/devices/{place}").text)[1] for place in (3, 2, 1)]
    assert prices(client) == on_pages


def test_sort_by_days_unsold(owner):
    for model, days, status in (("New", 1, "ready"), ("Kept", 90, "kept"), ("Old", 30, "listed"), ("Middle", 9, "ready")):
        add_device(owner, model=model, got_on=days_back(days), status=status)
    add_device(owner, model="Undated", status="on_the_way")
    assert names(owner, sort="days") == ["Old", "Middle", "New", "Undated", "Kept"]


def test_days_count_from_the_right_date():
    day, got = today() - timedelta(days=5), today() - timedelta(days=2)
    cases = [
        (Device(status="ready", got_on=got, lot=Lot(bought_on=day)), day, 5),
        (Device(status="ready", got_on=got, bought_on=day), day, 5),
        (Device(status="ready", got_on=got), got, 2),
        (Device(status="on_the_way", bought_on=day), day, 5),
        (Device(status="bought"), None, None),
        (Device(status="kept", got_on=got), got, None),
        (Device(status="ready", got_on=today() + timedelta(days=1)), today() + timedelta(days=1), 0),
    ]
    for device, bought, days in cases:
        assert (bought_on(device), days_unsold(device, today())) == (bought, days)


# Groups


def test_group_by_lot(shop):
    add_lot(shop, ("HP",), name="Another lot", price="", bought_on=days_back(0), got_on=days_back(0))
    assert grouped(shop, group="lot") == [
        ("Another lot", ["HP"]), ("December lot 100 EUR", ["Pixel", "Dell 14"]), ("No lot", ["iPad", "ThinkPad"]),
    ]
    page = open_list(shop, group="lot").text
    assert re.search(r'<a href="/lots/1">\s*December lot\s*</a>', page) and '<a href="/lots/2">' in page
    assert 'class="group-title"' not in open_list(shop).text


def test_order_of_the_lots_follows_the_list(shop):
    add_lot(shop, ("HP",), name="Another lot", price="10", bought_on=days_back(0), got_on=days_back(0))
    titles = [title for title, _ in grouped(shop, group="lot", sort="price")]
    assert titles == ["December lot 100 EUR", "Another lot 10 EUR", "No lot"]


def test_two_lots_with_the_same_name_stay_apart(owner):
    add_lot(owner, ("Dell",))
    add_lot(owner, ("Acer",))
    assert grouped(owner, group="lot") == [("December laptops 120 EUR", ["Acer"]), ("December laptops 120 EUR", ["Dell"])]


def test_only_devices_without_a_lot(owner):
    add_device(owner, model="Single")
    assert grouped(owner, group="lot") == [("No lot", ["Single"])]


def test_lot_total_stays_whole_while_searching(shop):
    assert grouped(shop, group="lot", q="pixel") == [("December lot 100 EUR", ["Pixel"])]


def test_total_of_a_lot_with_a_price_per_device(owner):
    add_lot(owner, ("Dell", "Acer", "HP"), ["30", "40", ""], **EACH)
    assert grouped(owner, group="lot", q="hp") == [("December laptops 70 EUR", ["HP"])]


def test_group_by_status_and_type(shop):
    change_status(shop, 2, status="testing")
    assert grouped(shop, group="status") == [
        ("Arrived", ["iPad", "Dell 14"]), ("Testing", ["Pixel"]), ("Listed", ["ThinkPad"]),
    ]
    assert grouped(shop, group="type") == [
        ("Laptop", ["ThinkPad", "Dell 14"]), ("Phone", ["Pixel"]), ("Tablet", ["iPad"]),
    ]


def test_all_three_together(shop):
    add_device(shop, model="Dell big", price="300", currency="EUR")
    assert grouped(shop, q="d", group="type", sort="price") == [  # also "December lot"
        ("Laptop", ["Dell big", "ThinkPad", "Dell 14"]), ("Phone", ["Pixel"]), ("Tablet", ["iPad"]),
    ]


# The address


def test_unknown_choices_show_the_plain_list(shop):
    page = open_list(shop, group="x", sort="y")
    form = fields_in(page, "/")
    assert (form["group"], form["sort"]) == ("", "") and 'class="group-title"' not in page.text
    assert read_view(MultiDict({"group": "x", "sort": "y", "q": " a "})) == View("a", "", "")
    assert read_view(MultiDict()) == View("", "", "")


def test_controls_show_what_is_picked(shop):
    form = fields_in(open_list(shop, q='14"', group="lot", sort="days"), "/")
    assert (form["q"], form["group"], form["sort"]) == ('14"', "lot", "days") and "device" not in form
    assert fields_in(open_list(shop, sort="days", device="2"), "/")["device"] == "2"


def test_opening_a_device_keeps_the_view(shop):
    def links(**view):
        found = re.findall(r'class="row[^"]*"[^>]*href="([^"]+)"', open_list(shop, **view).text)
        return [html.unescape(link) for link in found]

    assert links()[0] == "/?device=4#device-4"
    assert links(q="dell 14", group="lot", sort="price") == ["/?device=1&q=dell+14&group=lot&sort=price#device-1"]
    assert links(q="", sort="days", device="1")[0] == "/?device=3&sort=days#device-3"


def test_picked_device_stays_open_in_every_view(shop):
    for view in ({"group": "type"}, {"sort": "price"}, {"q": "dell"}):
        page = open_list(shop, device="1", **view)
        assert "Dell 14" in panel(page) and page.text.count('aria-current="true"') == 1 and "unasked" not in page.text


def test_picked_device_that_is_filtered_out(shop):
    page = open_list(shop, q="pixel", device="1")
    assert "Pixel" in panel(page) and "Dell" not in panel(page) and "unasked" in page.text
    # It is open again when the search is cleared.
    assert fields_in(page, "/")["device"] == "1"


def test_first_device_of_the_first_group_is_open(shop):
    page = open_list(shop, group="type", sort="price")
    assert "ThinkPad" in panel(page) and page.text.count('class="panel"') == 1


# The panel


def test_panel_shows_price_lot_and_age(client):
    first_start(client, currency="MKD")
    add_lot(
        client, ("Dell", "Acer"), price="60", currency="EUR", rate="61.5", rate_for="EUR",
        bought_on=days_back(6), got_on=days_back(0),
    )
    text = panel(client.get("/?device=1"))
    assert "30 EUR (1,845 MKD)" in text and "December laptops, bought 6 days ago" in text


@pytest.mark.parametrize(("days", "text"), [(0, "Bought today"), (1, "Bought 1 day ago"), (400, "Bought 400 days ago"), (-1, "Bought today")])
def test_panel_of_a_single_device(owner, days, text):
    add_device(owner, model="Single", got_on=days_back(days))
    shown = panel(owner.get("/"))
    assert text in shown and "None" not in shown and "EUR" not in shown


def test_panel_without_any_date(owner):
    add_device(owner, status="on_the_way")
    shown = panel(owner.get("/"))
    assert "ought" not in shown and "None" not in shown


def test_days_ago():
    assert [days_ago(today() - timedelta(days=days), today()) for days in (-1, 0, 1, 2)] == [0, 0, 1, 2]


# The controls


def test_form_refreshes_only_the_list(shop):
    page = shop.get("/").text
    form = re.search(r'<form id="view"[^>]*>', page)[0]
    for attribute in (
        'action="/"', 'hx-get="/"', 'hx-trigger="input delay:250ms, submit"', 'hx-target="#list"', 'hx-select="#list"',
        'hx-swap="outerHTML"', 'hx-replace-url="true"', 'hx-sync="this:replace"',
    ):
        assert attribute in form
    controls, below = page.split('<div id="list"')
    assert 'name="q"' in controls and 'name="group"' in controls and 'name="sort"' in controls
    assert 'class="row' in below and page.count('id="list"') == 1
    assert re.search(r"<noscript>\s*<button[^>]*>Show</button>\s*</noscript>", controls)


def test_header_has_a_menu_and_a_search_icon(shop):
    page = shop.get("/").text
    header = page.split("</header>")[0]
    assert 'popovertarget="menu"' in header and '<label for="q"' in header.replace('<label class="icon" for="q"', '<label for="q"')
    assert len(re.findall(r'<div id="menu"[^>]* popover', page)) == 1
    # Everywhere else the menu only has Log out, and there is nothing to search.
    for address in ("/devices/1", "/nothing/here"):
        other = shop.get(address).text
        assert len(re.findall(r'<div id="menu"[^>]* popover', other)) == 1 and 'for="q"' not in other
        assert 'name="group"' not in other and other.count('form="log-out"') == 1


def test_no_controls_without_devices(owner):
    page = owner.get("/").text
    assert 'id="view"' not in page and 'for="q"' not in page
    # A list that is still open in another tab gets this part too.
    assert "No devices yet." in page.split('<div id="list"')[1]
    assert len(re.findall(r'<div id="menu"[^>]* popover', page)) == 1


# Speed


def test_home_with_200_devices_asks_the_database_only_a_few_times(app, owner):
    with app.app_context():
        for lot in range(20):
            values = {"name": f"Lot {lot}", "bought_on": today(), "total_cents": 10000, "currency": "MKD", "rate": 61_500_000}
            rows = [LotDevice(None, 1000, model=f"Laptop {row}") for row in range(10)]
            save_lot(get_db(), values, rows, "arrived", today(), f"key-{lot}")
        engine = get_db().get_bind()
    asked = []
    event.listen(engine, "before_cursor_execute", lambda *args: asked.append(args[2]))
    for view in ({}, {"group": "lot", "sort": "price"}, {"q": "laptop", "group": "lot", "sort": "days"}):
        asked.clear()
        assert len(names(owner, **view)) == 200
        assert len(asked) <= 5, asked
