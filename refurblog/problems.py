"""What happens when RefurbLog cannot start."""

from collections.abc import Sequence

from flask import Flask, render_template


class StartProblem(Exception):
    """A reason why RefurbLog cannot start, and what to do about it."""

    def __init__(self, message: str, steps: Sequence[str] = ()):
        super().__init__(message)
        self.message = message
        self.steps = tuple(steps)


def stopped_app(problem: StartProblem) -> Flask:
    """An app that answers every address with the problem."""
    app = Flask(__package__)

    @app.before_request
    def show_problem():
        return render_template("stopped.html", problem=problem), 503

    return app
