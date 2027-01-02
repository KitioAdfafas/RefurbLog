"""Export and import in Settings. An import is shown first, and nothing is saved before it is confirmed.

The uploaded file waits in memory, so that Cancel, a closed tab and a restart leave nothing on the disk.
"""

import secrets
import sqlite3
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Lock

from flask import Blueprint, Flask, Response, current_app, redirect, render_template, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from refurblog import clock
from refurblog.csv_export import device_template, tables_of, write_export, write_templates
from refurblog.csv_file import TOO_LARGE, FileProblem, Question, Upload, read_upload, settle
from refurblog.csv_import import Plan, PreviewChanged, preview_import, save_import
from refurblog.database import get_db, home_currency
from refurblog.device_store import today
from refurblog.jobs import data_dir_of
from refurblog.pages import show_problem
from refurblog.settings_page import forget_forms, settings_page_text
from refurblog.updates import copy_before, keep_newest

KEPT = timedelta(hours=1)
COPY = "before-import"
MOST_COPIES = 3
MOST_SHOWN = 100  # lines in each list of the preview

GONE = "This preview is gone. Choose the file again."
CHANGED = "Something changed in the meantime. Nothing was imported. Check the new preview."
NO_COPY = (
    "Nothing was imported, because the copy from before the import could not be saved. "
    "Make sure that the disk is not full, then try again."
)

import_page = Blueprint("import_page", __name__)
import_page.after_request(forget_forms)


@dataclass
class Waiting:
    """An upload that waits for its Confirm. After that, only the numbers of its plan are left."""

    token: str
    upload: Upload | None
    answers: dict[str, str]
    made: datetime
    done: Plan | None = None
    copy: Path | None = None  # the database from before the import


@dataclass
class Imports:
    """The last upload of this app. It works in memory because there is one worker.

    The lock is held for a whole upload, preview or confirm, so two taps on Import cannot import twice.
    """

    waiting: Waiting | None = None
    lock: Lock = field(default_factory=Lock)


def init_import_page(app: Flask) -> None:
    """Give the app its export and import."""
    app.extensions["refurblog_import"] = Imports()
    app.before_request(forget_old)
    app.add_template_filter(count_text)
    app.register_blueprint(import_page)


def forget_old() -> None:
    """Forget an upload that nobody confirmed for an hour. Every page does this, because it takes memory.

    While an import is running, no page waits for it. The next one can do this too.
    """
    imports = _imports()
    if not imports.lock.acquire(blocking=False):
        return
    try:
        waiting = imports.waiting
        if waiting and not waiting.done and clock.now() - waiting.made > KEPT:
            imports.waiting = None
    finally:
        imports.lock.release()


# Export


@import_page.get("/settings/export")
def export():
    """Everything as a ZIP with CSV files."""
    comma = _comma()
    if comma is None:
        return _back_to_settings()
    db, target = get_db(), BytesIO()
    tables = tables_of(db, home_currency())
    db.rollback()  # Nobody else can save while a read is open.
    write_export(tables, target, comma)
    return _download(target, "application/zip", f"refurblog-export-{today().isoformat()}.zip")


@import_page.get("/settings/import/template")
def template():
    """An empty file for a list of devices."""
    comma = _comma()
    if comma is None:
        return _back_to_settings()
    return _download(BytesIO(device_template(comma)), "text/csv", "devices.csv")


@import_page.get("/settings/import/templates")
def templates():
    """All six files, empty."""
    comma = _comma()
    if comma is None:
        return _back_to_settings()
    target = BytesIO()
    write_templates(target, comma)
    return _download(target, "application/zip", "refurblog-templates.zip")


def _comma() -> bool | None:
    """If amounts get a decimal comma. None if that was not picked, because the wrong one turns them into texts."""
    return {"point": False, "comma": True}.get(request.args.get("numbers"))


def _download(content: BytesIO, kind: str, name: str) -> Response:
    content.seek(0)
    return send_file(content, mimetype=kind, as_attachment=True, download_name=name)


# Import


@import_page.post("/settings/import")
def upload():
    """Read the chosen files and lead to their preview. They take the place of an upload before them."""
    files = [file.stream for file in request.files.getlist("files") if file.filename]
    imports = _imports()
    try:
        with imports.lock:
            waiting = Waiting(secrets.token_hex(16), read_upload(files), {}, clock.now())
            imports.waiting = waiting
    except FileProblem as problem:
        return settings_page_text({"files": problem.text}), 422
    return _to_preview(waiting.token)


@import_page.errorhandler(RequestEntityTooLarge)
def too_large(error: RequestEntityTooLarge):
    """The form protection reads the whole upload before the page does, so this can only be answered here."""
    if request.endpoint != "import_page.upload":
        return show_problem(error)
    return settings_page_text({"files": TOO_LARGE}), 413


@import_page.get("/settings/import/<token>")
def show(token: str):
    """What the import would do, or what it did."""
    with _imports().lock:
        waiting = _find(token)
        return _page(waiting) if waiting else _gone()


@import_page.post("/settings/import/<token>/answers")
def answer(token: str):
    """Keep the answers to the questions about this upload, such as if 03/04/2026 is in March or April."""
    with _imports().lock:
        waiting = _find(token)
        if not waiting:
            return _gone()
        if not waiting.done:
            _, questions, _ = settle(waiting.upload, waiting.answers)
            names = {question.name for question in questions}
            waiting.answers |= {name: text for name, text in request.form.items() if name in names}
    return _to_preview(token)


@import_page.post("/settings/import/<token>/confirm")
def confirm(token: str):
    """Import everything, if it still is what the preview showed."""
    with _imports().lock:
        waiting = _find(token)
        if not waiting:
            return _gone()
        if not waiting.done:
            settled, questions, _ = settle(waiting.upload, waiting.answers)
            if questions:
                return _page(waiting), 409
            try:
                _save(waiting, settled, request.form.get("seen", ""))
            except PreviewChanged as changed:
                return _page(waiting, changed.plan, CHANGED), 409
            except CopyFailed:
                current_app.logger.exception("The copy from before an import could not be saved.")
                return _page(waiting, notice=NO_COPY), 500
    return _to_preview(token)


@import_page.post("/settings/import/<token>/cancel")
def cancel(token: str):
    """Forget the upload. What was imported already stays."""
    imports = _imports()
    with imports.lock:
        waiting = _find(token)
        if waiting and waiting.done:
            return _to_preview(token)
        if waiting:
            imports.waiting = None
    return _back_to_settings()


class CopyFailed(Exception):
    """There is no copy from before the import, so nothing was imported."""


def _save(waiting: Waiting, settled: Upload, seen: str) -> None:
    """Copy the database, then import."""
    data_dir = data_dir_of(current_app)
    backup_dir = data_dir / "backups"
    try:
        copy = copy_before(data_dir / "refurblog.db", backup_dir, COPY)
    except (OSError, sqlite3.Error) as error:
        raise CopyFailed from error
    try:
        plan = save_import(get_db(), settled, waiting.token, seen)
    except BaseException:
        # Nothing was imported. This copy would only take the place of an older one that is of use.
        with suppress(OSError):
            copy.unlink()
        raise
    waiting.done = replace(plan, skipped=[], warnings=[], mistakes=[], rates=[])
    waiting.copy, waiting.upload, waiting.answers = copy, None, {}
    try:
        keep_newest(backup_dir, COPY, MOST_COPIES, copy)
    except OSError:
        current_app.logger.exception("The older copies from before an import could not be deleted.")


def _imports() -> Imports:
    return current_app.extensions["refurblog_import"]


def _find(token: str) -> Waiting | None:
    """The upload with this token, if it is still the last one."""
    waiting = _imports().waiting
    return waiting if waiting and waiting.token == token else None


def _page(waiting: Waiting, plan: Plan | None = None, notice: str = "") -> str:
    """The preview, or the result after the import. Without a plan, it finds out now what the import would do."""
    if waiting.done:
        return render_template("import.html", done=True, added=_counted(waiting.done.added), copy=waiting.copy)
    settled, questions, notes = settle(waiting.upload, waiting.answers)
    if not questions and plan is None:
        plan = preview_import(get_db(), settled)
    return render_template(
        "import.html",
        token=waiting.token,
        notice=notice,
        questions=questions,
        answered=_answered(waiting),
        notes=notes,
        unknown=settled.unknown,
        plan=plan,
        # Without an answer no form can read the lines, so only what is wrong in any case is known.
        mistakes=plan.mistakes if plan else settled.mistakes,
        added=_counted(plan.added) if plan else {},
        home=home_currency(),
        most=MOST_SHOWN,
    )


def _answered(waiting: Waiting) -> list[tuple[Question, str]]:
    """The questions with an answer, to see it beside the Import button. The notes already have those about dates."""
    _, questions, _ = settle(waiting.upload, {})
    return [
        (question, question.answers[waiting.answers[question.name]])
        for question in questions
        if waiting.answers.get(question.name) in question.answers and not question.name.endswith("-day")
    ]


def _counted(added: Mapping[str, int]) -> dict[str, int]:
    """How many lines are added. The moves of a part belong to the part, so they do not count."""
    return {table: count for table, count in added.items() if count and table != "taken_out"}


def count_text(added: Mapping[str, int]) -> str:
    """Such as "1 lot, 12 devices"."""
    texts = (f"{count} {table.removesuffix('s') if count == 1 else table}" for table, count in added.items())
    return ", ".join(texts) or "nothing new"


def _gone() -> tuple[str, int]:
    return settings_page_text(message=GONE), 404


def _to_preview(token: str) -> Response:
    return redirect(url_for("import_page.show", token=token))


def _back_to_settings() -> Response:
    return redirect(url_for("settings_page.show", _anchor="csv"))
