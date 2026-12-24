"""What happens when RefurbLog cannot start."""

from collections.abc import Sequence

from flask import Flask, render_template
from werkzeug.exceptions import HTTPException

from refurblog.pages import add_security_headers


class StartProblem(Exception):
    """A reason why RefurbLog cannot start, and what to do about it."""

    def __init__(self, message: str, steps: Sequence[str] = ()):
        super().__init__(message)
        self.message = message
        self.steps = tuple(steps)


def stopped_app(problem: StartProblem) -> Flask:
    """An app that answers every address with the problem."""
    app = Flask(__package__)

    # This app has no pages, only its styles and fonts. Every other address ends up here.
    @app.errorhandler(HTTPException)
    def show_problem(_error):
        return render_template("stopped.html", problem=problem), 503

    app.after_request(add_security_headers)
    return app
