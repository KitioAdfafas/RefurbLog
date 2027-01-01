import logging
import re
import smtplib
import ssl
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest
from conftest import MAIL_PASSWORD, add_device, edit, sell, submit
from test_jobs import hanging, run_all, scheduler, wait_until  # noqa: F401 (two of them are fixtures)

from refurblog import create_app, jobs
from refurblog.battery_store import set_battery
from refurblog.clock import from_saved
from refurblog.database import get_db, get_settings
from refurblog.jobs import alone, run_email
from refurblog.mail import MailProblem, MailSetup, read_setup, send
from refurblog.models import Device

LOGIN = "the mail server did not accept the login"
NO_ANSWER = "the mail server did not answer"
NOT_SAFE = "the mail server does not offer a safe connection"
ADDRESS = "the mail server did not accept the address"
WRONG = "something went wrong"

SETUP = MailSetup("smtp.example.com", 587, "me@example.com", MAIL_PASSWORD, "me@example.com", "you@example.com")
WHOLE = {
    "REFURBLOG_SMTP_HOST": "smtp.example.com",
    "REFURBLOG_SMTP_USER": "me@example.com",
    "REFURBLOG_SMTP_PASSWORD": MAIL_PASSWORD,
    "REFURBLOG_EMAIL_TO": "you@example.com",
}


@pytest.fixture
def laptop(app, owner):
    """A Dell 14" that is due on 1 January 2027."""
    add_device(owner)
    put_away(app, 1, 35, "2026-12-31")
    return owner


def put_away(app, device_id, percent, day, **values):
    """As if this percentage was typed on that day."""
    change(app, device_id, battery_percent=percent, battery_on=date.fromisoformat(day), **values)


def change(app, device_id, **values):
    with app.app_context():
        for name, value in values.items():
            setattr(get_db().get(Device, device_id), name, value)
        get_db().commit()


def charge(app, percent, device_id=1):
    with app.app_context():
        assert set_battery(get_db(), device_id, percent)


def emailed(app, device_id=1):
    """The day this device was last in an email, or None."""
    with app.app_context():
        day = get_db().get(Device, device_id).emailed_on
        return day and day.isoformat()


def state(app):
    """The day of the last daily email, the time of the last try, and the problem."""
    with app.app_context():
        saved = get_settings()
        tried = saved.email_tried_at and f"{from_saved(saved.email_tried_at):%Y-%m-%d %H:%M}"
        return saved.email_sent_on and saved.email_sent_on.isoformat(), tried, saved.email_problem


def names(message):
    """The devices in this email, in their order."""
    return re.findall(r"^- (.*) \(", message.get_content(), re.M)


def sent_on(app, mail_server, clock_at, days):
    """Look at 09:00 on each of these days. Returns the days with an email."""
    found = []
    for day in days:
        before = len(mail_server.emails)
        run_email(app, clock_at(f"{day} 09:00"))
        if len(mail_server.emails) > before:
            found.append(day)
    return found


# What is in it, and when


def test_one_email_for_several_devices(app, owner, mail_server, clock_at):
    add_device(owner, model="Latitude E5430")
    add_device(owner, model="ThinkPad T480")
    add_device(owner, model="Not due yet")
    add_device(owner, model="Aspire 3")
    put_away(app, 1, 61, "2026-09-25")
    put_away(app, 2, 35, "2026-12-28")
    put_away(app, 3, 80, "2026-12-28")
    put_away(app, 4, 0, "2026-12-29")
    run_email(app, clock_at("2026-12-30 09:00"))
    [message] = mail_server.emails
    assert message["Subject"] == "RefurbLog: 3 devices to charge"
    assert (message["From"], message["To"]) == ("me@example.com", "you@example.com")
    with app.app_context():
        one, two, _, four = (get_db().get(Device, number).number for number in (1, 2, 3, 4))
    assert message.get_content() == (
        "These devices need charging:\n\n"
        f"- Latitude E5430 ({one}): 61% on 25 September 2026\n"
        f"- ThinkPad T480 ({two}): 35% on 28 December 2026\n"
        f"- Aspire 3 ({four}): 0% on 29 December 2026\n\n"
        "After charging one, open RefurbLog, tap Charged and type the new percentage.\n"
    )
    assert message.get_content_type() == "text/plain" and not message.is_multipart()
    assert [emailed(app, number) for number in (1, 2, 3, 4)] == ["2026-12-30", "2026-12-30", None, "2026-12-30"]
    assert state(app) == ("2026-12-30", "2026-12-30 09:00", "")


def test_email_for_one_device(app, laptop, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 09:00"))
    [message] = mail_server.emails
    assert message["Subject"] == "RefurbLog: 1 device to charge"
    assert message.get_content().startswith("This device needs charging:\n\n- Dell 14\" (")
    assert message.get_content().endswith("\n\nAfter charging it, open RefurbLog, tap Charged and type the new percentage.\n")


def test_email_waits_until_9(app, laptop, data_dir, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 08:59"))
    run_email(create_app(data_dir), clock_at("2027-01-01 08:59"), starting=True)
    assert mail_server.emails == [] and state(app) == (None, None, "")
    run_email(app, clock_at("2027-01-01 09:00"))
    assert len(mail_server.emails) == 1


def test_start_in_the_afternoon_sends_at_once(app, laptop, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 15:00"), starting=True)
    assert len(mail_server.emails) == 1


def test_9_is_in_the_zone_of_the_server(in_skopje, app, laptop, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 07:59+00:00"))
    assert mail_server.emails == []
    run_email(app, clock_at("2027-01-01 08:00+00:00"))
    assert len(mail_server.emails) == 1


def test_nothing_due_sends_nothing(app, laptop, mail_server, clock_at):
    run_email(app, clock_at("2026-12-31 09:00"))
    assert mail_server.steps == [] and state(app) == (None, None, "")


def test_before_the_first_start_nothing_is_sent(app, mail_server, clock_at, caplog):
    run_email(app, clock_at("2027-01-01 09:00"), starting=True)
    assert mail_server.steps == [] and not caplog.records


# One per day, and again after a week


def test_restart_on_the_same_day(app, laptop, data_dir, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 09:00"))
    for moment in ("2027-01-01 09:05", "2027-01-01 20:00"):
        run_email(create_app(data_dir), clock_at(moment), starting=True)
    assert len(mail_server.emails) == 1


def test_two_processes_send_one_email(app, laptop, data_dir, mail_server, clock_at):
    morning, second = clock_at("2027-01-01 09:00"), create_app(data_dir)
    run_all(lambda: run_email(app, morning), lambda: run_email(second, morning))
    assert len(mail_server.emails) == 1


def test_other_process_sends_right_before_the_lock(app, laptop, data_dir, mail_server, clock_at, monkeypatch):
    """Both saw that an email is due. The second one has to look again once it has the lock."""
    morning, second = clock_at("2027-01-01 09:00"), create_app(data_dir)

    def late(file):
        monkeypatch.setattr(jobs, "alone", alone)
        run_email(second, morning)
        return alone(file)

    monkeypatch.setattr(jobs, "alone", late)
    run_email(app, morning)
    assert len(mail_server.emails) == 1


def test_no_second_email_while_one_is_on_its_way(app, laptop, data_dir, mail_server, clock_at):
    second, morning = create_app(data_dir), clock_at("2027-01-01 09:00")
    mail_server.meanwhile = lambda: (
        run_email(app, morning + timedelta(minutes=1)),
        run_email(second, morning + timedelta(minutes=1), starting=True),
    )
    run_email(app, morning)
    assert len(mail_server.emails) == 1 and mail_server.steps.count("connect") == 1


def test_due_after_the_email_of_today(app, laptop, mail_server, clock_at):
    run_email(app, clock_at("2027-01-01 09:00"))
    add_device(laptop, model="Second")
    put_away(app, 2, 35, "2026-12-30")
    run_email(app, clock_at("2027-01-01 18:00"))
    assert len(mail_server.emails) == 1
    run_email(app, clock_at("2027-01-02 09:00"))
    assert [names(message) for message in mail_server.emails] == [['Dell 14"'], ["Second"]]


def test_ignored_reminder_comes_again_after_a_week(app, laptop, mail_server, clock_at):
    days = [f"2027-01-{day:02}" for day in range(1, 17)]
    assert sent_on(app, mail_server, clock_at, days) == ["2027-01-01", "2027-01-08", "2027-01-15"]


def test_each_reminder_has_its_own_week(app, laptop, mail_server, clock_at):
    add_device(laptop, model="B")
    put_away(app, 2, 35, "2027-01-02")
    days = [f"2027-01-{day:02}" for day in range(1, 11)]
    assert sent_on(app, mail_server, clock_at, days) == ["2027-01-01", "2027-01-03", "2027-01-08", "2027-01-10"]
    assert [names(message) for message in mail_server.emails] == [['Dell 14"'], ["B"], ['Dell 14"'], ["B"]]


def test_charged_starts_from_zero(app, laptop, mail_server, clock_at, monkeypatch):
    run_email(app, clock_at("2027-01-01 09:00"))
    monkeypatch.setattr("refurblog.battery_store.today", lambda: date(2027, 1, 1))
    charge(app, 20)
    assert emailed(app) is None
    assert sent_on(app, mail_server, clock_at, ["2027-01-01", "2027-01-02", "2027-01-03"]) == ["2027-01-02"]


def test_longer_wait_makes_it_due_again(app, laptop, mail_server, clock_at):
    """It was emailed, and then the waiting time was made longer. Its new day counts as a new reminder."""
    run_email(app, clock_at("2027-01-01 09:00"))
    with app.app_context():
        get_settings().low_wait_days = 4
        get_db().commit()
    days = [f"2027-01-{day:02}" for day in range(2, 7)]
    assert sent_on(app, mail_server, clock_at, days) == ["2027-01-04"]


def test_days_from_the_future_count_for_nothing(app, laptop, mail_server, clock_at):
    """The clock was wrong when the last email was sent."""
    run_email(app, clock_at("2031-01-01 09:00"))
    run_email(app, clock_at("2027-01-01 09:00"))
    assert len(mail_server.emails) == 2 and emailed(app) == "2027-01-01"


# When it does not work


def test_failed_email_is_not_marked(app, laptop, mail_server, clock_at):
    mail_server.works_for = 0
    run_email(app, clock_at("2027-01-01 09:00"))
    assert emailed(app) is None and state(app) == (None, "2027-01-01 09:00", NO_ANSWER)


def test_failed_email_is_tried_again(app, laptop, data_dir, mail_server, clock_at):
    mail_server.works_for = 0
    run_email(app, clock_at("2027-01-01 09:00"))
    run_email(app, clock_at("2027-01-01 09:59"))
    assert mail_server.steps.count("send") == 1
    run_email(app, clock_at("2027-01-01 10:00"))
    run_email(create_app(data_dir), clock_at("2027-01-01 10:01"), starting=True)
    assert mail_server.steps.count("send") == 3
    mail_server.works_for = None
    run_email(app, clock_at("2027-01-01 11:00"))
    assert mail_server.emails == []  # The last try was at 10:01.
    run_email(app, clock_at("2027-01-01 11:01"))
    run_email(app, clock_at("2027-01-01 12:30"))
    assert len(mail_server.emails) == 1 and state(app) == ("2027-01-01", "2027-01-01 11:01", "")


def test_failed_until_the_next_day(app, laptop, mail_server, clock_at):
    add_device(laptop, model="B")
    put_away(app, 2, 35, "2027-01-01")
    mail_server.works_for = 0
    for hour in range(9, 24):
        run_email(app, clock_at(f"2027-01-01 {hour:02}:00"))
    mail_server.works_for = None
    run_email(app, clock_at("2027-01-02 08:59"))
    assert mail_server.emails == []
    run_email(app, clock_at("2027-01-02 09:00"))
    assert [names(message) for message in mail_server.emails] == [['Dell 14"', "B"]]


def test_last_try_in_the_future(app, laptop, mail_server, clock_at):
    mail_server.works_for = 0
    run_email(app, clock_at("2031-01-01 09:00"))
    mail_server.works_for = None
    run_email(app, clock_at("2027-01-01 09:00"))
    assert len(mail_server.emails) == 1


def test_charged_while_sending(app, laptop, mail_server, clock_at, monkeypatch):
    monkeypatch.setattr("refurblog.battery_store.today", lambda: date(2027, 1, 1))
    add_device(laptop, model="B")
    put_away(app, 2, 35, "2026-12-31")
    mail_server.meanwhile = lambda: charge(app, 90)  # It also proves that nothing keeps the database busy.
    run_email(app, clock_at("2027-01-01 09:00"))
    with app.app_context():
        assert get_db().get(Device, 1).battery_percent == 90
    assert len(mail_server.emails) == 1 and state(app)[0] == "2027-01-01"
    assert (emailed(app), emailed(app, 2)) == (None, "2027-01-01")


def test_deleted_while_sending(app, laptop, mail_server, clock_at):
    def delete():
        with app.app_context():
            get_db().delete(get_db().get(Device, 1))
            get_db().commit()

    mail_server.meanwhile = delete
    run_email(app, clock_at("2027-01-01 09:00"))
    assert state(app) == ("2027-01-01", "2027-01-01 09:00", "")


def test_database_locked_after_sending(app, laptop, mail_server, clock_at, monkeypatch, caplog):
    with monkeypatch.context() as patch:
        def locked(*_args):
            raise RuntimeError("database is locked")

        patch.setattr(jobs, "start_change", locked)
        run_email(app, clock_at("2027-01-01 09:00"))
        run_email(app, clock_at("2027-01-01 09:01"))
        assert "database is locked" in caplog.text and state(app) == (None, None, "")
    run_email(app, clock_at("2027-01-01 09:02"))
    assert len(mail_server.emails) == 1
    assert state(app) == ("2027-01-01", "2027-01-01 09:00", "") and emailed(app) == "2027-01-01"


def test_newer_result_is_not_forgotten(app, laptop, mail_server, clock_at, monkeypatch):
    """While one thread saves a result, another one can have a newer one."""
    mail_server.works_for = 0
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "start_change", lambda *_args: 1 / 0)
        run_email(app, clock_at("2027-01-01 09:00"))
    known = app.extensions["refurblog_jobs"]
    newer = jobs.EmailResult(known.unsaved_email.email, clock_at("2027-01-01 10:00"), "")
    start_change = jobs.start_change

    def meanwhile(*args):
        known.unsaved_email = newer
        return start_change(*args)

    monkeypatch.setattr(jobs, "start_change", meanwhile)
    jobs._save_email_result(app)
    assert known.unsaved_email is newer


def test_error_after_the_email_was_accepted(app, laptop, mail_server, clock_at):
    """The server took it and then hangs up in a rude way. That is no reason to send it again."""
    mail_server.fails["quit"] = smtplib.SMTPResponseException(421, b"Too busy")
    run_email(app, clock_at("2027-01-01 09:00"))
    run_email(app, clock_at("2027-01-01 10:00"))
    assert len(mail_server.emails) == 1 and state(app)[2] == ""


# When no email is wanted


@pytest.mark.parametrize("stop", ["sold", "kept", "for_parts", "off"])
def test_stopped_reminder_is_not_emailed(app, laptop, mail_server, clock_at, stop):
    if stop == "sold":
        assert edit(laptop, 1, price="30", currency="EUR").status_code == 302
        assert sell(laptop, sold_on="2026-12-31").status_code == 302
    else:
        change(app, 1, **({"remind": False} if stop == "off" else {"status": stop}))
    run_email(app, clock_at("2027-01-01 09:00"))
    assert mail_server.steps == []


def test_no_setup_sends_nothing(app, laptop, mail_server, clock_at, monkeypatch, caplog):
    for name in ("REFURBLOG_EMAIL_TO", *WHOLE):
        monkeypatch.delenv(name, raising=False)
        run_email(app, clock_at("2027-01-01 09:00"), starting=True)
    assert mail_server.steps == [] and state(app) == (None, None, "") and not caplog.records


# The scheduler


def test_start_sends_while_the_nas_hangs(app, laptop, data_dir, mail_server, clock_at, hanging, scheduler):  # noqa: F811
    inside, _ = hanging
    clock_at("2027-01-01 15:00")
    second = scheduler(data_dir)
    assert inside.wait(20)
    wait_until(lambda: state(second)[0] == "2027-01-01")
    assert len(mail_server.emails) == 1


def test_start_tries_a_failed_email_again(app, laptop, data_dir, mail_server, clock_at, scheduler):  # noqa: F811
    mail_server.works_for = 0
    run_email(app, clock_at("2027-01-01 15:00"))
    mail_server.works_for = None
    clock_at("2027-01-01 15:05")
    second = scheduler(data_dir)
    wait_until(lambda: state(second)[0] == "2027-01-01")
    assert len(mail_server.emails) == 1


def test_every_look_also_looks_for_an_email(app, laptop, mail_server, clock_at, hanging):  # noqa: F811
    inside, _ = hanging
    clock_at("2027-01-01 09:00")
    jobs._look(app)
    assert inside.wait(20)
    wait_until(lambda: state(app)[0] == "2027-01-01")


def test_slow_mail_server_does_not_stop_the_backup(app, laptop, mail_server, clock_at):
    answer = threading.Event()
    mail_server.meanwhile = lambda: answer.wait(20)
    clock_at("2027-01-01 09:00")
    jobs._look(app)

    def last_backup():
        with app.app_context():
            return get_settings().backup_ok_at

    wait_until(last_backup)
    assert state(app)[0] is None
    answer.set()
    wait_until(lambda: state(app)[0] == "2027-01-01")


# The setup


def test_setup_from_the_environment():
    assert read_setup({}) == (None, [])
    assert read_setup({"OTHER": "x", "REFURBLOG_SMTP_HOST": " "}) == (None, [])
    assert read_setup(WHOLE) == (SETUP, [])
    more = {"REFURBLOG_SMTP_PORT": " 465 ", "REFURBLOG_EMAIL_FROM": "shop@example.com"}
    setup, _ = read_setup(WHOLE | more)
    assert (setup.port, setup.sender, setup.user) == (465, "shop@example.com", "me@example.com")


@pytest.mark.parametrize("name", WHOLE)
def test_setup_with_a_gap(name):
    assert read_setup({key: value for key, value in WHOLE.items() if key != name}) == (None, [name])
    assert read_setup(WHOLE | {name: " "}) == (None, [name])


@pytest.mark.parametrize("port", ["abc", "0", "70000", "-1", "58.7", "²"])
def test_setup_with_a_wrong_port(port):
    assert read_setup(WHOLE | {"REFURBLOG_SMTP_PORT": port}) == (None, ["REFURBLOG_SMTP_PORT"])


def test_password_is_used_as_it_is():
    setup, _ = read_setup(WHOLE | {"REFURBLOG_SMTP_PASSWORD": " abcd efgh "})
    assert setup.password == " abcd efgh "


# The connection


def test_port_465_and_587(mail_server):
    send(SETUP, "Hi", "Text")
    assert mail_server.steps == ["connect", "starttls", "login", "send", "quit", "close"]
    mail_server.steps.clear()
    send(MailSetup(SETUP.host, 465, SETUP.user, SETUP.password, SETUP.sender, SETUP.to), "Hi", "Text")
    assert mail_server.steps == ["connect", "login", "send", "quit", "close"]
    first, second = mail_server.connections
    assert (first["kind"], first["port"], second["kind"], second["port"]) == ("SMTP", 587, "SMTP_SSL", 465)
    for connection in (first, second):
        assert connection["host"] == SETUP.host and connection["timeout"] == 15
        assert connection["login"] == (SETUP.user, SETUP.password)
        assert connection["context"].verify_mode == ssl.CERT_REQUIRED and connection["context"].check_hostname


def test_slow_answer_to_the_email_itself(app, laptop, mail_server, clock_at):
    """By then the server can have the whole email, so giving up too early would send it again every hour."""
    run_email(app, clock_at("2027-01-01 09:00"))
    assert submit(laptop, "/settings", to="/settings/test-email").status_code == 200
    daily, test = mail_server.connections
    assert daily["timeout"] == test["timeout"] == 15
    assert daily["limit after login"] == 600 and test["limit after login"] == 60  # A page waits for the second one.


@pytest.mark.parametrize("error", [
    smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server."),
    smtplib.SMTPResponseException(454, b"TLS not available"),
    ssl.SSLCertVerificationError("certificate verify failed"),
])
def test_server_without_tls_gets_no_password(mail_server, error):
    mail_server.fails["starttls"] = error
    with pytest.raises(MailProblem) as problem:
        send(SETUP, "Hi", "Text")
    assert problem.value.text == NOT_SAFE
    assert mail_server.steps == ["connect", "starttls", "close"]


@pytest.mark.parametrize(("step", "error", "expected"), [
    ("connect", TimeoutError("timed out"), NO_ANSWER),
    ("connect", ConnectionRefusedError(111, "refused"), NO_ANSWER),
    ("connect", smtplib.SMTPConnectError(421, b"busy"), NO_ANSWER),
    ("connect", ssl.SSLError(1, "wrong version number"), NOT_SAFE),
    ("login", smtplib.SMTPAuthenticationError(535, b"no"), LOGIN),
    ("login", smtplib.SMTPNotSupportedError("AUTH not supported"), LOGIN),
    ("login", smtplib.SMTPServerDisconnected("gone"), NO_ANSWER),
    ("login", UnicodeEncodeError("ascii", MAIL_PASSWORD, 0, 1, "no"), LOGIN),
    ("send", smtplib.SMTPRecipientsRefused({"you@example.com": (550, b"who?")}), ADDRESS),
    ("send", smtplib.SMTPSenderRefused(553, b"not you", "me@example.com"), ADDRESS),
    ("send", smtplib.SMTPDataError(554, b"spam"), WRONG),
    ("send", TimeoutError("timed out"), NO_ANSWER),
    ("send", RuntimeError("Something nobody thought of"), WRONG),
])
def test_problem_texts(mail_server, step, error, expected):
    mail_server.fails[step] = error
    with pytest.raises(MailProblem) as problem:
        send(SETUP, "Hi", "Text")
    assert problem.value.text == expected and mail_server.emails == []


# What must never show


@pytest.mark.parametrize("error", [
    smtplib.SMTPAuthenticationError(535, f"Wrong password {MAIL_PASSWORD}".encode()),
    UnicodeEncodeError("ascii", MAIL_PASSWORD, 0, 1, "no"),
    RuntimeError(MAIL_PASSWORD),
])
def test_password_is_nowhere(app, laptop, data_dir, mail_server, clock_at, caplog, error):
    caplog.set_level(logging.DEBUG)
    mail_server.fails["login"] = error
    run_email(app, clock_at("2027-01-01 09:00"))
    tested = submit(laptop, "/settings", to="/settings/test-email")
    assert LOGIN in state(app)[2] and tested.status_code == 502 and type(error).__name__ in caplog.text
    setup, _ = read_setup(WHOLE)
    for page in (laptop.get("/settings"), laptop.get("/"), tested):
        assert MAIL_PASSWORD not in page.text
    assert MAIL_PASSWORD not in caplog.text and "Traceback" not in caplog.text
    assert MAIL_PASSWORD not in repr(setup) and MAIL_PASSWORD not in str(setup)
    for file in Path(data_dir).rglob("*"):
        assert not file.is_file() or MAIL_PASSWORD.encode() not in file.read_bytes()


def test_problem_does_not_carry_the_answer_of_the_server(mail_server):
    mail_server.fails["login"] = smtplib.SMTPAuthenticationError(535, MAIL_PASSWORD.encode())
    with pytest.raises(MailProblem) as problem:
        send(SETUP, "Hi", "Text")
    assert problem.value.__cause__ is None and problem.value.__context__ is None


def test_name_with_a_line_break(app, laptop, mail_server, clock_at):
    change(app, 1, model="Dell\r\nBcc: thief@example.com\n\n- Fake (1): 2% on 3 May")
    run_email(app, clock_at("2027-01-01 09:00"))
    [message] = mail_server.emails
    assert message["Bcc"] is None and message["To"] == "you@example.com"
    lines = message.get_content().splitlines()
    assert len([line for line in lines if line.startswith("- ")]) == 1 and len(lines) == 5


@pytest.mark.parametrize("field", ["sender", "to"])
def test_address_with_a_line_break(mail_server, field):
    values = {"sender": "me@example.com", "to": "you@example.com"} | {field: "a@example.com\nBcc: thief@example.com"}
    with pytest.raises(MailProblem) as problem:
        send(MailSetup(SETUP.host, 587, SETUP.user, SETUP.password, **values), "Hi", "Text")
    assert problem.value.text == WRONG and mail_server.emails == []


def test_name_in_other_letters(app, laptop, mail_server, clock_at):
    change(app, 1, model="Лаптоп 🔋")
    run_email(app, clock_at("2027-01-01 09:00"))
    [message] = mail_server.emails
    assert "- Лаптоп 🔋 (" in message.get_content()
    assert message.as_bytes().isascii()  # It also goes through a very old mail server.


def test_no_serial_number_in_the_email(app, laptop, mail_server, clock_at):
    change(app, 1, serial="SECRET-SERIAL")
    run_email(app, clock_at("2027-01-01 09:00"))
    assert "SECRET-SERIAL" not in mail_server.emails[0].get_content()
