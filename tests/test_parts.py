import html
import re

import pytest
from conftest import add_device, add_part, fields_in, first_start, read_form, read_token, sell, words
from sqlalchemy import event, select

from refurblog.database import get_db
from refurblog.device_store import delete_device, move_to_for_parts, today
from refurblog.device_text import day_text, month_text
from refurblog.models import Part
from refurblog.part_store import add_part as save_part
from refurblog.part_store import delete_part, part_state, put_in, take_out

EURO = {"price_cents": 1500, "currency": "EUR", "rate": 1_000_000}
NO_PRICE = dict.fromkeys(EURO)
FOR_DELL = {"device": "1", "price": "35"}
CHANGED = "This part was changed in the meantime."
NO_AMOUNT = "Type an amount, such as 120 or 120.50."


@pytest.fixture
def dell(owner):
    """A device for 30 EUR."""
    add_device(owner, price="30", currency="EUR")
    return owner


@pytest.fixture
def moved(app, dell):
    """An SSD that was inside the Old Acer and went into the Dell for 15 EUR."""
    add_device(dell, model="Old Acer", price="35", currency="EUR")
    add_part(dell, name="SSD", kind="drive", where="installed", device="2")
    with app.app_context():
        db = get_db()
        assert take_out(db, 1, EURO, today(), part_state(db.get(Part, 1)), to_device=1)
    return dell


def saved_parts(app):
    """Every saved part, without its form key."""
    with app.app_context():
        return [
            {column.name: getattr(part, column.name) for column in Part.__table__.columns if column.name != "form_key"}
            for part in get_db().scalars(select(Part).order_by(Part.id))
        ]


def place(app):
    """Where the first part is, and what it costs."""
    [part] = saved_parts(app)
    return part["state"], part["device_id"], part["price_cents"]


def plain(part_of_page):
    """The text of a piece of a page, as someone sees it."""
    seen = re.sub(r'<span class="unseen">.*?</span>', "", part_of_page)
    return html.unescape(" ".join(re.sub(r"<[^>]*>", " ", seen).split()))


def lists(client):
    """Every list of the Parts page: its title with the total, and the text of its rows."""
    page = client.get("/parts").text
    found = re.findall(r"<section .*?<h2.*?>(.*?)</h2>(.*?)</section>", page, re.S)
    return {plain(title): [plain(row) for row in re.findall(r"<li>(.*?)</li>", rest, re.S)] for title, rest in found}


def step(client, page, part_id=1, **fields):
    """Open one of the pages of a part, fill in its form and send it."""
    address = f"/parts/{part_id}/{page}"
    return client.post(address, data=read_form(client, address) | fields)


def arrive(client, part_id=1):
    """Tap Arrived in the list."""
    address = f"/parts/{part_id}/arrived"
    return client.post(address, data=fields_in(client.get("/parts"), address))


def cost(client, device_id=1):
    return re.search(r"(Break-even price|Costs so far) (\S+ \S+)", words(client.get(f"/devices/{device_id}")))[2]


# The lists


def test_empty_parts_page(owner):
    page = owner.get("/parts")
    assert "Nothing to order." in words(page) and 'href="/parts/add">Add part</a>' in page.text
    assert lists(owner) == {"To order": []}


def test_shopping_list_of_all_devices(owner):
    add_device(owner, price="30", currency="EUR")
    add_device(owner, model="Latitude E5430")
    add_part(owner, **FOR_DELL, shop_url="shop.com/battery")
    add_part(owner, name="Screen 14\"", kind="screen", device="2", price="12.50")
    add_part(owner, name="Thermal pads", kind="other")
    assert lists(owner) == {"To order 47.50 EUR planned, 1 without a price": [
        'Battery 35 For Dell 14" Shop Ordered',
        'Screen 14" 12.50 For Latitude E5430 Ordered',
        "Thermal pads For stock, no price Ordered",
    ]}
    # Planned money is not spent yet.
    assert cost(owner) == "30 EUR"


def test_total_of_the_shopping_list(owner):
    add_part(owner, price="35")
    assert list(lists(owner)) == ["To order 35 EUR planned"]
    delete_part_page = step(owner, "delete")
    assert (delete_part_page.status_code, delete_part_page.location) == (302, "/parts")
    add_part(owner)
    assert list(lists(owner)) == ["To order 1 without a price"]


def test_order_arrive_and_stock(app, dell):
    add_part(dell, **FOR_DELL)
    add_part(dell, name="RAM 8 GB", kind="ram", price="20", health="weak")
    assert 'href="/parts/1/order"' in dell.get("/parts").text
    for part_id in (1, 2):
        answer = step(dell, "order", part_id)
        assert (answer.status_code, answer.location) == (302, "/parts")
    assert lists(dell) == {
        "To order": [],
        "On the way and arrived": [
            'Battery 35 For Dell 14", ordered Arrived', "RAM 8 GB, weak 20 For stock, ordered Arrived",
        ],
    }
    assert cost(dell) == "65 EUR"
    for part_id in (1, 2):
        answer = arrive(dell, part_id)
        assert (answer.status_code, answer.location) == (302, "/parts")
    assert lists(dell) == {
        "To order": [],
        "On the way and arrived": ['Battery 35 For Dell 14", arrived Put in'],
        "In stock 20 EUR": ["RAM 8 GB, weak 20"],
    }
    assert [(part["state"], part["state_on"], part["device_id"]) for part in saved_parts(app)] == [
        ("arrived", today(), 1), ("in_stock", today(), None),
    ]


def test_stock_says_where_a_part_came_from(app, moved):
    with app.app_context():
        db = get_db()
        assert take_out(db, 1, EURO | {"price_cents": 1200}, today(), part_state(db.get(Part, 1)))
    assert lists(moved) == {"To order": [], "In stock 12 EUR": ['SSD 12 From Dell 14"']}


def test_parts_in_another_currency(client):
    first_start(client, currency="MKD")
    dollars = {"currency": "USD", "rate": "56.9", "rate_for": "USD"}
    add_part(client, price="20", **dollars)
    add_part(client, name="SSD", kind="drive", price="10", where="here", **dollars)
    assert lists(client) == {
        "To order 1,138 MKD planned": ["Battery 1,138 For stock Ordered"], "In stock 569 MKD": ["SSD 569"],
    }
    assert "Planned price 20 USD (1,138 MKD)" in words(client.get("/parts/1"))
    step(client, "order", price="30", rate="50")
    assert "Price 30 USD (1,500 MKD)" in words(client.get("/parts/1"))


# Adding


def test_new_part_starts_with(dell):
    fields = read_form(dell, "/parts/add")
    del fields["csrf_token"], fields["once"]
    assert fields == {
        "name": "", "kind": "battery", "device": "", "where": "to_order", "price": "", "currency": "EUR",
        "shop_url": "", "health": "good",
    }
    page = dell.get("/parts/add?device=1&kind=screen")
    assert {"kind": "screen", "device": "1"}.items() <= fields_in(page, "/parts/add").to_dict().items()
    nonsense = dell.get("/parts/add?device=77&kind=rent")
    assert {"kind": "battery", "device": ""}.items() <= fields_in(nonsense, "/parts/add").to_dict().items()


@pytest.mark.parametrize(("fields", "place_now", "next_page"), [
    ({"where": "to_order"}, ("to_order", None, None), "/parts"),
    ({"where": "to_order", **FOR_DELL}, ("to_order", 1, 3500), "/parts"),
    ({"where": "ordered", "price": "0"}, ("ordered", None, 0), "/parts"),
    ({"where": "here", **FOR_DELL}, ("arrived", 1, 3500), "/parts"),
    ({"where": "here", "price": "20"}, ("in_stock", None, 2000), "/parts"),
    ({"where": "installed", "device": "1"}, ("installed", 1, None), "/parts/1"),
])
def test_where_a_new_part_is(app, dell, fields, place_now, next_page):
    answer = add_part(dell, **fields)
    assert (answer.status_code, answer.location) == (302, next_page)
    assert place(app) == place_now


def test_everything_about_a_new_part_is_saved(app, dell):
    add_part(dell, **FOR_DELL, name=" Battery 45 Wh ", health="weak", shop_url="https://shop.com/b?id=1&x=2")
    assert saved_parts(app) == [{
        "id": 1, "name": "Battery 45 Wh", "kind": "battery", "health": "weak", "state": "to_order",
        "state_on": today(), "price_cents": 3500, "currency": "EUR", "rate": 1_000_000,
        "shop_url": "https://shop.com/b?id=1&x=2", "device_id": 1, "buyer_told": False,
        "sold_cents": None, "sold_currency": None, "sold_rate": None,
    }]


@pytest.mark.parametrize(("field", "fields", "message"), [
    ("name", {"name": " "}, "Type a name, such as Battery 45 Wh."),
    ("name", {"name": "x" * 201}, "Use at most 200 characters."),
    ("kind", {"kind": "rent"}, "Pick what kind of part it is."),
    ("health", {"health": "fine"}, "Pick good, weak or dead."),
    ("where", {"where": "sold"}, "Pick where it is."),
    ("device", {"where": "installed", "device": ""}, "Pick the device it was inside."),
    ("device", {"device": "one"}, "Pick one from the list."),
    ("device", {"device": "77"}, "This device was deleted. Pick another one."),
    ("price", {"where": "installed", "device": "1", "price": "15"}, "It came with the device, so leave this empty."),
    ("price", {"where": "installed", "device": "1", "price": "0"}, "It came with the device, so leave this empty."),
    ("price", {"where": "ordered", "price": ""}, NO_AMOUNT),
    ("price", {"where": "here", "price": ""}, NO_AMOUNT),
    ("price", {"price": "abc"}, NO_AMOUNT),
    ("rate", {"price": "5", "currency": "MKD"}, "Type the rate, such as 61.5."),
    ("currency", {"price": "5", "currency": "XXX"}, "Pick a currency."),
])
def test_part_mistakes(app, dell, field, fields, message):
    answer = add_part(dell, **{"name": "Keep me"} | fields)
    assert answer.status_code == 422 and "Not saved yet." in answer.text
    assert re.search(rf'id="{field}-error">{re.escape(message)}</p>', html.unescape(answer.text))
    assert re.search(rf'aria-describedby="[^"]*{field}-error"[^>]*aria-invalid="true"', answer.text)
    assert "Keep me" in answer.text or "name" in fields
    assert saved_parts(app) == []


def test_currency_without_a_price_does_not_matter(app, dell):
    add_part(dell, currency="MKD")
    [part] = saved_parts(app)
    assert (part["price_cents"], part["currency"], part["rate"]) == (None, None, None)


def test_newest_device_comes_first(dell):
    add_device(dell, model="Old Acer")
    choices = re.search(r'<select id="device".*?</select>', dell.get("/parts/add").text, re.S)[0]
    assert re.findall(r'<option value="([^"]*)"', choices) == ["", "2", "1"]


def test_buttons_of_the_list_say_which_part(owner):
    add_part(owner, shop_url="shop.com")
    add_part(owner, name="Fan", where="ordered", price="9")
    page = " ".join(re.sub(r"<[^>]*>", "", owner.get("/parts").text).split())
    assert "Shop with Battery Ordered, Battery" in page and "Arrived, Fan" in page


def test_sold_device_takes_no_parts(app, dell):
    form = read_form(dell, "/parts/add") | {"name": "SSD", "where": "installed", "device": "1"}
    assert ">Dell 14&#34; (" in dell.get("/parts/add").text
    sell(dell)
    assert "Dell 14" not in dell.get("/parts/add").text
    answer = dell.post("/parts/add", data=form)  # The page was open since before the sale.
    assert answer.status_code == 422 and "It is sold. Undo its sale first." in answer.text and saved_parts(app) == []


def test_device_in_for_parts_only_has_what_was_inside(app, dell):
    with app.app_context():
        assert move_to_for_parts(get_db(), 1)
    answer = add_part(dell, **FOR_DELL)
    assert answer.status_code == 422 and "It is in For parts. Only a part that was inside fits." in answer.text
    assert add_part(dell, where="installed", device="1").status_code == 302 and len(saved_parts(app)) == 1


@pytest.mark.parametrize("link", [
    "javascript:alert(1)", "data:text/html,x", "//evil", "http:/x", " JaVaScRiPt:x", "ftp://shop.com", "shop",
    "https://", "https:shop.com", "https://shop.com@evil.com", "https://shop.com\\@evil.com", "shop.com/a b",
    "javascript://shop.com/%0aalert(1)", "shop.com:x", "shop.com/\x01", "http\u017f://shop.com/x",
])
def test_unsafe_shop_link(app, owner, link):
    answer = add_part(owner, shop_url=link)
    assert answer.status_code == 422 and "Type a web address, such as shop.com/battery." in answer.text
    assert saved_parts(app) == [] and f'href="{link.strip()}' not in answer.text


@pytest.mark.parametrize(("typed", "saved"), [
    ("shop.com/battery", "https://shop.com/battery"),
    (" http://shop.com ", "http://shop.com"),
    ("HTTPS://Shop.com/a?b=c:d#e", "HTTPS://Shop.com/a?b=c:d#e"),
    ("shop.com:8080/x", "https://shop.com:8080/x"),
    ("www.shop.com?id=javascript:x", "https://www.shop.com?id=javascript:x"),
    ("продавница.мк/батерија", "https://продавница.мк/батерија"),
    ("shop.com/" + "x" * 1900, "https://shop.com/" + "x" * 1900),
    ("", ""),
])
def test_shop_links_that_work(app, owner, typed, saved):
    assert add_part(owner, shop_url=typed).status_code == 302
    assert saved_parts(app)[0]["shop_url"] == saved


def test_shop_link_that_is_too_long(app, owner):
    for link in ("shop.com/" + "x" * 2000, "shop.com/" + "x" * 1984):  # The second one is too long with https://.
        answer = add_part(owner, shop_url=link)
        assert answer.status_code == 422 and "Use at most 2000 characters." in answer.text and saved_parts(app) == []


def test_longest_shop_link_can_be_edited(app, owner):
    add_part(owner, shop_url="shop.com/" + "x" * 1983)
    assert len(saved_parts(app)[0]["shop_url"]) == 2000
    assert step(owner, "edit", health="weak").status_code == 302 and saved_parts(app)[0]["health"] == "weak"


def test_shop_link_opens_safely(owner):
    add_part(owner, name="<b>Ad</b>", shop_url='https://shop.com/?a="><b>x</b>')
    for address in ("/parts", "/parts/1"):
        page = owner.get(address).text
        [link] = re.findall(r'<a [^>]*href="https://shop[^>]*>', page)
        assert 'rel="noopener noreferrer"' in link and 'target="_blank"' in link
        assert "&lt;b&gt;Ad&lt;/b&gt;" in page and "<b>" not in page
    for address in ("/parts/1/edit", "/parts/1/order", "/parts/1/delete"):
        assert "&lt;b&gt;Ad&lt;/b&gt;" in owner.get(address).text and "<b>" not in owner.get(address).text


@pytest.mark.parametrize("rest", ["/battery?ref=" + "x" * 1500, "?id=1", "#top", ""])
def test_page_of_a_part_only_names_the_shop(owner, rest):
    add_part(owner, shop_url=f"https://www.shop.com:81{rest}")
    assert "Shop link www.shop.com:81 Ordered" in words(owner.get("/parts/1"))


def test_save_tapped_twice_adds_one_part(app, owner):
    form = read_form(owner, "/parts/add") | {"name": "Battery"}
    assert [owner.post("/parts/add", data=form).location for _ in range(2)] == ["/parts", "/parts"]
    assert len(saved_parts(app)) == 1
    # The same part once more, on a page of its own, is a second part.
    add_part(owner)
    assert len(saved_parts(app)) == 2


# One part


@pytest.mark.parametrize(("fields", "texts", "buttons"), [
    ({**FOR_DELL}, ['To order for Dell 14"', "Planned price 35 EUR"], ["Ordered", "Edit", "Delete"]),
    ({}, ["To order for stock", "Planned price Not noted"], ["Ordered", "Edit", "Delete"]),
    (
        {**FOR_DELL, "where": "ordered"}, ['Ordered for Dell 14"', "Price 35 EUR"],
        ["Arrived", "Cancelled or refunded", "Edit", "Delete"],
    ),
    (
        {**FOR_DELL, "where": "here"}, ['Arrived for Dell 14"'],
        ["Put in", "Throw away", "Cancelled or refunded", "Edit", "Delete"],
    ),
    (
        {"where": "here", "price": "20"}, ["In stock", "Price 20 EUR"],
        ["Put in", "Sell", "Throw away", "Edit", "Delete"],
    ),
    (
        {"where": "installed", "device": "1", "health": "dead"},
        ['Installed in Dell 14"', "Price None, it came with the device", "Health Dead"],
        ["Take out", "Throw away", "Edit", "Delete"],
    ),
])
def test_page_of_a_part(dell, fields, texts, buttons):
    add_part(dell, **fields)
    page = dell.get("/parts/1")
    for text in [*texts, "Kind Battery", f"Since {day_text(today())}"]:
        assert text in words(page)
    assert re.findall(r'class="button[^>]*>([^<]*)<', page.text.split("<main>")[1]) == buttons
    assert ('href="/devices/1"' in page.text) == ("device" in fields)


def test_page_of_a_part_says_where_it_came_from(app, moved):
    assert f"Price 15 EUR Kind Drive Health Good Since {day_text(today())}" in words(moved.get("/parts/1"))
    assert f"Taken out of Old Acer {day_text(today())} 15 EUR" in words(moved.get("/parts/1"))
    assert 'Taken out of <a href="/devices/2">Old Acer</a>' in moved.get("/parts/1").text
    assert 'Installed in <a href="/devices/1">' in " ".join(moved.get("/parts/1").text.split())


def test_price_of_a_bought_part_that_moved(app, dell):
    add_device(dell, model="Old Acer")
    add_part(dell, price="40", where="here")
    with app.app_context():
        db = get_db()
        assert put_in(db, 1, 1, today(), part_state(db.get(Part, 1)))
        assert take_out(db, 1, EURO, today(), part_state(db.get(Part, 1)), to_device=2)
    assert "Price 15 EUR What you paid 40 EUR" in words(dell.get("/parts/1"))
    # The first device paid it, so its profit is the one that would change.
    sell(dell, price="120", sold_on="2026-12-25")
    assert 'This price counts in the profit of Dell 14" in December 2026.' in words(dell.get("/parts/1/edit"))


def test_every_move_in_another_currency(app, client):
    first_start(client, currency="MKD")
    for model in ("Old Acer", "Dell"):
        add_device(client, model=model)
    add_part(client, name="SSD", kind="drive", where="installed", device="1")
    with app.app_context():
        db = get_db()
        for cents, rate, to_device in ((1500, 61_500_000, 2), (1000, 60_000_000, None)):
            price = {"price_cents": cents, "currency": "EUR", "rate": rate}
            assert take_out(db, 1, price, today(), part_state(db.get(Part, 1)), to_device)
    page, day = words(client.get("/parts/1")).replace(" Change this price", ""), day_text(today())
    assert f"Taken out of Dell {day} 10 EUR (600 MKD) Taken out of Old Acer {day} 15 EUR (922.50 MKD)" in page
    assert "In stock Price 10 EUR (600 MKD)" in page


@pytest.mark.parametrize("address", ["", "/edit", "/delete", "/order", "/cancel"])
def test_part_that_does_not_exist(owner, address):
    assert owner.get(f"/parts/7{address}").status_code == 404
    assert owner.get(f"/parts/{10**30}{address}").status_code == 404


def test_part_that_was_deleted_in_the_meantime(app, owner):
    add_part(owner, price="35")
    forms = {name: read_form(owner, f"/parts/1/{name}") for name in ("edit", "order")}
    assert all(form["price"] == "35" for form in forms.values())
    with app.app_context():
        delete_part(get_db(), 1)
    for name, form in (forms | {"arrived": forms["edit"]}).items():
        assert owner.post(f"/parts/1/{name}", data=form).status_code == 404


# Ordering, and orders that go wrong


def test_price_is_asked_when_ordering(app, dell):
    add_part(dell, **FOR_DELL)
    page = dell.get("/parts/1/order")
    assert fields_in(page, "/parts/1/order")["price"] == "35"
    assert 'From now on its price counts in the cost of Dell 14"' in words(page)
    answer = step(dell, "order", price="")
    assert answer.status_code == 422 and NO_AMOUNT in answer.text and place(app) == ("to_order", 1, 3500)
    assert step(dell, "order", price="32.50").location == "/parts"
    assert place(app) == ("ordered", 1, 3250) and cost(dell) == "62.50 EUR"
    # There is nothing left to order, so an old link shows the part.
    assert dell.get("/parts/1/order").location == "/parts/1"


def test_order_a_part_without_a_planned_price(app, owner):
    add_part(owner)
    page = owner.get("/parts/1/order")
    assert fields_in(page, "/parts/1/order")["price"] == "" and "From now on its price counts in Tied up" in words(page)
    answer = step(owner, "order", price="20", currency="MKD")
    assert answer.status_code == 422 and "Type the rate, such as 61.5." in answer.text
    step(owner, "order", price="20")
    assert place(app) == ("ordered", None, 2000)


@pytest.mark.parametrize("nothing", ["", "0", "0.00"])
def test_cancelled_or_refunded(app, dell, nothing):
    add_part(dell, **FOR_DELL, where="ordered")
    page = words(dell.get("/parts/1/cancel"))
    assert "You paid 35 EUR for it." in page and "What you did not get back, in EUR" in page
    assert 'What you lost stays in the cost of Dell 14".' in page
    answer = step(dell, "cancel", lost="35.01")
    assert answer.status_code == 422 and "You paid 35 EUR, so it cannot be more." in answer.text
    assert 'value="35.01"' in answer.text and step(dell, "cancel", lost="some").status_code == 422
    assert place(app) == ("ordered", 1, 3500)
    # Everything came back.
    assert step(dell, "cancel", lost=nothing).location == "/parts"
    assert place(app) == ("to_order", 1, 3500) and cost(dell) == "30 EUR"
    # The next order went wrong.
    step(dell, "order")
    assert step(dell, "cancel", lost="10").location == "/parts/1"
    assert place(app) == ("thrown_away", 1, 1000) and cost(dell) == "40 EUR"
    assert 'Thrown away Its cost stays with Dell 14"' in words(dell.get("/parts/1"))
    assert lists(dell) == {"To order": []}
    assert dell.get("/parts/1/cancel").location == "/parts/1"


def test_arrived_part_can_be_sent_back(app, dell):
    add_part(dell, **FOR_DELL, where="here")
    assert dell.get("/parts/1/cancel").status_code == 200
    assert step(dell, "cancel").location == "/parts" and place(app) == ("to_order", 1, 3500)


def test_all_of_an_order_can_be_lost(app, owner):
    add_part(owner, price="35", where="ordered")
    assert f"What you lost counts as a loss in {month_text(today())}." in words(owner.get("/parts/1/cancel"))
    step(owner, "cancel", lost="35")
    assert place(app) == ("thrown_away", None, 3500)
    assert f"Thrown away This is a loss of 35 EUR in {month_text(today())}." in words(owner.get("/parts/1"))


def test_lost_money_keeps_its_currency(app, client):
    first_start(client, currency="MKD")
    add_part(client, where="ordered", price="20", currency="USD", rate="56.9", rate_for="USD")
    page = words(client.get("/parts/1/cancel"))
    assert "You paid 20 USD (1,138 MKD) for it." in page and "What you did not get back, in USD" in page
    step(client, "cancel", lost="5")
    [part] = saved_parts(app)
    assert (part["price_cents"], part["currency"], part["rate"]) == (500, "USD", 56_900_000)


@pytest.mark.parametrize(("name", "fields", "state"), [
    ("order", {"price": "35"}, "ordered"), ("cancel", {}, "to_order"), ("cancel", {"lost": "10"}, "thrown_away"),
])
def test_step_tapped_twice_is_done_once(app, owner, name, fields, state):
    add_part(owner, price="35", where="to_order" if name == "order" else "ordered")
    address = f"/parts/1/{name}"
    form = read_form(owner, address) | fields
    first, second = (owner.post(address, data=form) for _ in range(2))
    assert (first.status_code, first.location) == (second.status_code, second.location) and first.status_code == 302
    assert place(app)[0] == state


def test_arrived_tapped_twice_is_done_once(app, owner):
    add_part(owner, price="35", where="ordered")
    form = fields_in(owner.get("/parts"), "/parts/1/arrived")
    assert [owner.post("/parts/1/arrived", data=form).location for _ in range(2)] == ["/parts", "/parts"]
    assert place(app)[0] == "in_stock"


# Changing and deleting


def test_change_a_part(app, dell):
    add_part(dell, **FOR_DELL, where="ordered", shop_url="shop.com")
    assert read_form(dell, "/parts/1/edit").items() >= {
        "name": "Battery", "kind": "battery", "price": "35", "currency": "EUR", "shop_url": "https://shop.com",
        "health": "good",
    }.items()
    answer = step(dell, "edit", name="Battery 45 Wh", price="30", health="weak", shop_url="")
    assert (answer.status_code, answer.location) == (302, "/parts/1")
    [part] = saved_parts(app)
    assert (part["name"], part["price_cents"], part["health"], part["shop_url"]) == ("Battery 45 Wh", 3000, "weak", "")
    assert place(app) == ("ordered", 1, 3000) and cost(dell) == "60 EUR"


@pytest.mark.parametrize("where", ["ordered", "here"])
def test_bought_part_keeps_a_price(app, owner, where):
    add_part(owner, price="35", where=where)
    answer = step(owner, "edit", price="")
    assert answer.status_code == 422 and NO_AMOUNT in answer.text and place(app)[2] == 3500


def test_part_to_order_can_get_and_lose_its_price(app, owner):
    add_part(owner)
    step(owner, "edit", price="35")
    assert place(app)[2] == 3500
    step(owner, "edit", price="")
    assert place(app)[2] is None


def test_part_that_was_inside_never_gets_a_price(app, dell):
    add_part(dell, where="installed", device="1")
    page = dell.get("/parts/1/edit")
    assert 'name="price"' not in page.text and "It came with the device, so it has no price of its own." in words(page)
    assert step(dell, "edit", health="weak", price="15").status_code == 302
    assert place(app) == ("installed", 1, None) and saved_parts(app)[0]["health"] == "weak"


def test_edit_does_not_move_a_part(app, dell):
    add_part(dell, **FOR_DELL)
    page = dell.get("/parts/1/edit").text
    assert 'name="device"' not in page and 'name="where"' not in page
    step(dell, "edit", device="", where="installed")
    assert place(app) == ("to_order", 1, 3500)


def test_mistake_on_the_edit_page(app, owner):
    add_part(owner, price="35")
    answer = step(owner, "edit", name="", shop_url="shop")
    assert answer.status_code == 422 and "Type a name, such as Battery 45 Wh." in answer.text
    assert 'value="shop"' in answer.text and saved_parts(app)[0]["name"] == "Battery"


def test_delete_a_part_says_what_changes(app, moved):
    page = moved.get("/parts/1/delete")
    assert 'Dell 14" then costs 15 EUR less, and Old Acer 15 EUR more.' in words(page)
    assert "This cannot be undone." in words(page) and 'href="/parts/1">Keep it</a>' in page.text
    assert (cost(moved, 1), cost(moved, 2)) == ("45 EUR", "20 EUR")
    assert step(moved, "delete").location == "/parts"
    assert (cost(moved, 1), cost(moved, 2)) == ("30 EUR", "35 EUR") and saved_parts(app) == []


@pytest.mark.parametrize(("fields", "text"), [
    ({**FOR_DELL, "where": "ordered"}, 'Dell 14" then costs 35 EUR less.'),
    ({"price": "20", "where": "here"}, "Your stock then costs 20 EUR less."),
    ({"price": "20", "where": "ordered"}, "Your stock then costs 20 EUR less."),
    (FOR_DELL, None),
    ({"price": "0", "where": "here"}, None),
    ({"where": "installed", "device": "1"}, None),
])
def test_what_changes_without_a_part(dell, fields, text):
    add_part(dell, **fields)
    page = words(dell.get("/parts/1/delete"))
    assert "Delete Battery?" in page and "This cannot be undone." in page
    assert text in page if text else "then costs" not in page


def test_deleting_a_lost_part_says_so(owner):
    add_part(owner, price="35", where="ordered")
    step(owner, "cancel", lost="10")
    assert f"Its loss of 10 EUR leaves {month_text(today())}." in words(owner.get("/parts/1/delete"))


def test_part_of_a_sold_device_says_what_happens_to_its_profit(dell):
    add_part(dell, **FOR_DELL, where="ordered")
    step(dell, "cancel", lost="10")
    assert "This price counts in the profit" not in words(dell.get("/parts/1/edit"))
    sell(dell, price="120", sold_on="2026-12-25")
    page = words(dell.get("/parts/1/edit"))
    assert 'This price counts in the profit of Dell 14" in December 2026.' in page
    page = words(dell.get("/parts/1/delete"))
    assert 'The profit of Dell 14" in December 2026 then gets 10 EUR higher.' in page and "then costs" not in page
    assert "Profit +80 EUR" in words(dell.get("/devices/1"))
    step(dell, "delete")
    assert "Profit +90 EUR" in words(dell.get("/devices/1"))


def test_part_that_moved_from_a_sold_device(app, moved):
    sell(moved, 2, price="50", sold_on="2026-12-25")
    page = words(moved.get("/parts/1/delete"))
    assert 'Dell 14" then costs 15 EUR less. The profit of Old Acer in December 2026 then gets 15 EUR lower.' in page


# Deleting a device


@pytest.mark.parametrize(("parts", "text"), [
    ([{"where": "ordered", "price": "35"}], "Its part for 35 EUR is deleted too: Battery."),
    (
        [{"where": "ordered", "price": "35"}, {"name": 'Screen 14"', "where": "here", "price": "40"}, {"name": "Fan"}],
        'Its parts for 75 EUR are deleted too: Battery, Screen 14", Fan.',
    ),
    ([{"where": "installed", "health": "dead"}], "Its part is deleted too: Battery, dead."),
    ([], None),
])
def test_deleting_a_device_names_its_parts(app, dell, parts, text):
    for fields in parts:
        add_part(dell, device="1", **fields)
    page = words(dell.get("/devices/1/delete"))
    assert text in page if text else "deleted too" not in page
    dell.post("/devices/1/delete", data=read_form(dell, "/devices/1/delete"))
    assert saved_parts(app) == []


def test_delete_tapped_twice(app, owner):
    add_part(owner)
    form = read_form(owner, "/parts/1/delete")
    assert [owner.post("/parts/1/delete", data=form).location for _ in range(2)] == ["/parts", "/parts"]
    assert saved_parts(app) == []


# Old tabs


def test_old_tab_says_so(app, dell):
    add_part(dell, **FOR_DELL)
    old = {name: read_form(dell, f"/parts/1/{name}") for name in ("order", "edit")}
    step(dell, "order", price="32")
    old |= {name: read_form(dell, f"/parts/1/{name}") for name in ("cancel",)}
    arrived = fields_in(dell.get("/parts"), "/parts/1/arrived")
    step(dell, "edit", price="33")
    before = saved_parts(app)
    old["edit"]["price"] = ""  # It had none planned, which is a mistake for an ordered part.
    old["cancel"]["lost"] = "32.50"
    for name, form in (old | {"arrived": arrived}).items():
        answer = dell.post(f"/parts/1/{name}", data=form)
        assert answer.status_code == 409 and CHANGED in answer.text, name
        assert "Not saved yet." not in answer.text and saved_parts(app) == before
    # What was typed is still there, but sending it again does not get it through either.
    for name in ("order", "edit"):
        again = fields_in(dell.post(f"/parts/1/{name}", data=old[name] | {"price": "36"}), f"/parts/1/{name}")
        assert again["price"] == "36" and dell.post(f"/parts/1/{name}", data=again).status_code == 409
    assert saved_parts(app) == before


def test_old_delete_page_does_not_remove_new_money(app, dell):
    add_part(dell, **FOR_DELL)
    old = read_form(dell, "/parts/1/delete")
    step(dell, "order")
    assert dell.post("/parts/1/delete", data={"csrf_token": old["csrf_token"]}).status_code == 409
    answer = dell.post("/parts/1/delete", data=old)
    assert answer.status_code == 409 and CHANGED in answer.text and place(app) == ("ordered", 1, 3500)
    # The page now says what it costs, so the same button works.
    assert 'Dell 14" then costs 35 EUR less.' in words(answer)
    assert dell.post("/parts/1/delete", data=fields_in(answer, "/parts/1/delete")).location == "/parts"
    assert saved_parts(app) == []


def test_step_that_does_not_fit_changes_nothing(app, owner):
    add_part(owner, price="35")
    form = read_form(owner, "/parts/1/order")
    for name in ("arrived", "cancel"):
        assert owner.post(f"/parts/1/{name}", data=form).status_code == 409
    assert place(app) == ("to_order", None, 3500)


@pytest.mark.parametrize("fields", [{}, {"where": "installed", "device": "1"}])
@pytest.mark.parametrize("lost", ["abc", "5"])
def test_nothing_to_cancel_without_an_order(app, dell, fields, lost):
    add_part(dell, **fields)
    before = saved_parts(app)
    answer = dell.post("/parts/1/cancel", data=read_form(dell, "/parts/1/edit") | {"lost": lost})
    assert answer.status_code in (409, 422) and CHANGED in answer.text and saved_parts(app) == before


def test_old_tab_of_a_part_that_lost_its_order(app, owner):
    add_part(owner, price="35", where="ordered")
    form = read_form(owner, "/parts/1/cancel") | {"lost": "10"}
    step(owner, "cancel")
    step(owner, "edit", price="")
    answer = owner.post("/parts/1/cancel", data=form)
    assert answer.status_code == 409 and CHANGED in answer.text and place(app) == ("to_order", None, None)


# The way there


def test_parts_link_in_header_and_menu(owner):
    for address in ("/", "/parts", "/parts/add"):
        header, rest = owner.get(address).text.split("</header>")
        for part in (header, rest.split('<div id="menu"')[1].split("</div>")[0]):
            links = re.findall(r'<a href="([^"]*)"( aria-current="page")?>(Devices|Parts|Money)</a>', part)
            pages = [("/", "Devices"), ("/parts", "Parts"), ("/money", "Money")]
            assert [(link, text) for link, _, text in links] == pages
            assert [link for link, here, _ in links if here] == [address] * (address != "/parts/add")


def test_part_pages_need_a_login(app, client):
    first_start(client)
    add_part(client)
    stranger = app.test_client()
    assert "/parts" not in stranger.get("/login").text
    for address in ("", "/add", "/1", "/1/edit", "/1/delete", "/1/order", "/1/cancel"):
        assert stranger.get(f"/parts{address}").location.startswith("/login")
    form = {"csrf_token": read_token(stranger.get("/login")), "name": "Battery", "kind": "battery"}
    for address in ("/add", "/1/edit", "/1/delete", "/1/order", "/1/arrived", "/1/cancel"):
        assert stranger.post(f"/parts{address}", data=form).location.startswith("/login")
        assert client.post(f"/parts{address}").status_code == 400  # Without the hidden value of a form.
    assert len(saved_parts(app)) == 1


def test_part_forms_are_not_kept_by_the_browser(owner):
    add_part(owner, price="35")
    add_part(owner, price="35", where="ordered")
    for address in ("add", "1/edit", "1/order", "2/cancel"):
        answer = owner.get(f"/parts/{address}")
        assert answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store"
        assert " style=" not in answer.text


def test_parts_page_does_not_read_every_part_on_its_own(app, owner):
    asked = []

    def count():
        asked.clear()
        assert owner.get("/parts").status_code == 200
        return len(asked)

    for number in range(12):
        add_device(owner, model=f"Laptop {number}", price="30", currency="EUR")
    with app.app_context():
        db = get_db()
        event.listen(db.get_bind(), "before_cursor_execute", lambda *args: asked.append(args[2]))
        base = {"kind": "drive", "health": "good", "state_on": today(), "shop_url": "", "buyer_told": False}
        few = None
        for number in range(1, 13):
            for state, price in (("to_order", EURO), ("ordered", EURO), ("installed", NO_PRICE)):
                values = base | price | {"name": f"{state} {number}", "state": state, "device_id": number}
                part_id = save_part(db, values, f"{state}-{number}")
            assert take_out(db, part_id, EURO, today(), part_state(db.get(Part, part_id)))
            few = few or count()
    assert count() == few <= 6
    assert [len(rows) for rows in lists(owner).values()] == [12, 12, 12]


def test_deleted_device_takes_its_planned_parts_along(app, dell):
    add_part(dell, **FOR_DELL)
    with app.app_context():
        delete_device(get_db(), 1)
    assert lists(dell) == {"To order": []}
