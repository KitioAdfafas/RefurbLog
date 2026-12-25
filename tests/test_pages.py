import json
import re

from conftest import first_start
from flask_wtf.csrf import CSRFError

from refurblog import create_app


def test_pages_load_nothing_from_other_sites(client):
    page = client.get("/", follow_redirects=True)
    links = re.findall(r'(?:src|href|action)="([^"]*)"', page.text)
    assert links and all(re.match(r"/(?!/)|#", link) for link in links)
    css = client.get("/static/app.css").text
    assert "@import" not in css
    assert all(u.startswith("fonts/") for u in re.findall(r"url\(['\"]?([^'\")]+)", css))


def test_fonts_come_with_the_app(client):
    css = client.get("/static/app.css").text
    fonts = re.findall(r"url\(['\"]?(fonts/[^'\")]+)", css)
    assert len(fonts) == 2
    for font in fonts:
        assert client.get(f"/static/{font}").data.startswith(b"wOF2")
    assert "SIL OPEN FONT LICENSE" in client.get("/static/fonts/OFL.txt").text


def test_htmx_comes_with_the_app(client):
    page = client.get("/", follow_redirects=True).text
    [script] = re.findall(r'<script src="([^"]*)" defer></script>', page)
    assert re.match(r"/static/htmx-[0-9.]+\.min\.js", script)
    assert client.get(script).data.startswith(b"var htmx=")
    # Without these, the security headers would block it, or the browser would keep pages after a logout.
    settings = re.search(r"""<meta name="htmx-config" content='([^']*)'>""", page)[1]
    assert json.loads(settings) == {
        "includeIndicatorStyles": False,
        "allowEval": False,
        "historyCacheSize": 0,
    }


def test_browser_may_only_load_from_refurblog(client):
    headers = client.get("/", follow_redirects=True).headers
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert headers["Referrer-Policy"] == "same-origin"


def test_unknown_address(client):
    page = client.get("/nothing/here")
    assert page.status_code == 404 and "This page does not exist." in page.text


def test_crash_shows_no_technical_details(app, client):
    app.add_url_rule("/crash", "crash", lambda: 1 / 0)
    first_start(client)
    page = client.get("/crash")
    assert page.status_code == 500 and "Something went wrong." in page.text
    assert "ZeroDivisionError" not in page.text


def test_form_that_is_no_longer_valid(app, client):
    def refuse():
        raise CSRFError("The CSRF token is missing.")

    app.add_url_rule("/refused", "refused", refuse)
    first_start(client)
    page = client.get("/refused")
    assert page.status_code == 400 and "This form is no longer valid." in page.text
    assert "Go back, reload the page and try again." in page.text


def test_any_other_problem(client):
    page = client.delete("/")
    assert page.status_code == 405 and "That did not work." in page.text
    assert "Go back and try again." in page.text
    assert "GET" in page.headers["Allow"]


def test_error_pages_are_protected_too(client):
    assert "default-src 'self'" in client.get("/nothing/here").headers["Content-Security-Policy"]


def test_page_that_says_why_it_cannot_start_has_the_same_look(data_dir):
    (data_dir / "refurblog.db").write_bytes(b"not a database" * 100)
    client = create_app(data_dir).test_client()
    page = client.get("/any/address")
    assert page.status_code == 503 and 'href="/static/app.css' in page.text
    assert "default-src 'self'" in page.headers["Content-Security-Policy"]
    css = client.get("/static/app.css")
    assert css.status_code == 200 and css.mimetype == "text/css"
    assert client.get("/static/missing.css").status_code == 503
