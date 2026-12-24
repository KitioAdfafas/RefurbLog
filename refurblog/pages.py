"""The home page, the error pages and the security headers."""

from flask import Blueprint, Flask, Response, render_template
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException, InternalServerError, NotFound

pages = Blueprint("pages", __name__)

# What went wrong, and what to do or where to look.
PROBLEMS = {
    NotFound: ("This page does not exist.", ""),
    CSRFError: ("This form is no longer valid.", "Go back, reload the page and try again."),
    InternalServerError: ("Something went wrong.", "The details are in RefurbLog's log."),
}
OTHER_PROBLEM = ("That did not work.", "Go back and try again.")


@pages.get("/")
def home():
    return render_template("home.html")


def init_pages(app: Flask) -> None:
    """Give the app its home page, its error pages and the headers on every answer."""
    app.register_blueprint(pages)
    app.register_error_handler(HTTPException, show_problem)
    app.after_request(add_security_headers)


def show_problem(error: HTTPException) -> Response:
    """A page in plain words. The headers of the error stay, such as Allow."""
    title, text = PROBLEMS.get(type(error), OTHER_PROBLEM)
    response = error.get_response()
    response.data = render_template("problem.html", title=title, text=text)
    return response


def add_security_headers(response: Response) -> Response:
    """The browser may only load from RefurbLog, and tells other sites nothing."""
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
