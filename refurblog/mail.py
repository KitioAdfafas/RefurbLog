"""Sends one email. What goes wrong is told in plain words, and the password never shows anywhere."""

import logging
import re
import smtplib
import ssl
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import localtime, make_msgid, parseaddr

HOST = "REFURBLOG_SMTP_HOST"
PORT = "REFURBLOG_SMTP_PORT"
USER = "REFURBLOG_SMTP_USER"
PASSWORD = "REFURBLOG_SMTP_PASSWORD"
TO = "REFURBLOG_EMAIL_TO"
FROM = "REFURBLOG_EMAIL_FROM"

NORMAL_PORT = 587
TLS_PORT = 465  # This one is safe from the start. Every other one becomes safe with STARTTLS.
TIME_LIMIT = 15  # seconds for every answer of the mail server until it gets the email
# After that it can need long, such as to look for spam. Giving up too early would send the same email again.
ACCEPT_LIMIT = 600

NO_LOGIN = "the mail server did not accept the login"
NO_ANSWER = "the mail server did not answer"
NOT_SAFE = "the mail server does not offer a safe connection"
NO_ADDRESS = "the mail server did not accept the address"
WENT_WRONG = "something went wrong"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MailSetup:
    """The mail server, the login, and who the emails are from and for."""

    host: str
    port: int
    user: str
    password: str = field(repr=False)
    sender: str
    to: str


class MailProblem(Exception):
    """The email was not sent. `text` says why, for the end of a sentence."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


def read_setup(environ: Mapping[str, str]) -> tuple[MailSetup | None, list[str]]:
    """The setup, or the names that are missing. Both are empty if email is not set up at all.

    The port is in the list if it is not a number that a port can have, because without one it is 587.
    """
    values = {name: environ.get(name, "").strip() for name in (HOST, PORT, USER, PASSWORD, TO, FROM)}
    if not any(values.values()):
        return None, []
    missing = [name for name in (HOST, USER, PASSWORD, TO) if not values[name]]
    port = _port(values[PORT])
    if port is None:
        missing.append(PORT)
    if missing:
        return None, missing
    # Spaces can belong to a password.
    password = environ[PASSWORD]
    return MailSetup(values[HOST], port, values[USER], password, values[FROM] or values[USER], values[TO]), []


def send(setup: MailSetup, subject: str, text: str, accept_limit: int = ACCEPT_LIMIT) -> None:
    """Send this email, or raise a MailProblem. Once the mail server has accepted it, nothing counts as a problem."""
    problem = _try_to_send(setup, subject, text, accept_limit)
    # Raised out here, so that it does not carry the answer of the server with it. That can repeat the login.
    if problem:
        raise MailProblem(problem)


def _try_to_send(setup: MailSetup, subject: str, text: str, accept_limit: int) -> str:
    """Returns the problem, or nothing if it was sent."""
    server, step = None, "message"
    try:
        message = _message(setup, subject, text)
        context = ssl.create_default_context()
        step = "connect"
        if setup.port == TLS_PORT:
            server = smtplib.SMTP_SSL(setup.host, setup.port, timeout=TIME_LIMIT, context=context)
        else:
            server = smtplib.SMTP(setup.host, setup.port, timeout=TIME_LIMIT)
            step = "tls"
            server.starttls(context=context)
        step = "login"
        server.login(setup.user, setup.password)
        step = "send"
        server.sock.settimeout(accept_limit)
        server.send_message(message)
        with suppress(Exception):
            server.quit()
    except Exception as error:
        problem = _problem(error, step)
        # Only the kind of error and its number. The rest can repeat what was sent.
        logger.error("An email was not sent: %s (%s)", problem, f"{type(error).__name__} {_number(error)}".strip())
        return problem
    finally:
        if server:
            with suppress(Exception):
                server.close()
    return ""


def _message(setup: MailSetup, subject: str, text: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = setup.sender
    message["To"] = setup.to
    message["Date"] = localtime()
    # Without a domain, this would be the name of the computer.
    message["Message-ID"] = make_msgid(domain=parseaddr(setup.sender)[1].rpartition("@")[2] or "localhost")
    message["Auto-Submitted"] = "auto-generated"  # An out-of-office reply then does not answer it.
    message.set_content(text, cte=None if text.isascii() else "base64")
    return message


def _problem(error: Exception, step: str) -> str:
    """What went wrong at this step, in plain words."""
    if isinstance(error, ssl.SSLError):
        return NOT_SAFE
    # Every SMTPException is also an OSError.
    is_network = isinstance(error, OSError) and not isinstance(error, smtplib.SMTPException)
    if is_network or isinstance(error, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)):
        return NO_ANSWER
    if step == "tls" and isinstance(error, smtplib.SMTPException):
        return NOT_SAFE
    if step == "login":
        return NO_LOGIN
    if isinstance(error, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused)):
        return NO_ADDRESS
    return WENT_WRONG


def _number(error: Exception) -> int | str:
    """The number of an error, if it has one."""
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return next((code for code, _ in error.recipients.values()), "")
    return getattr(error, "smtp_code", None) or getattr(error, "errno", None) or ""


def _port(text: str) -> int | None:
    if not text:
        return NORMAL_PORT
    port = int(text) if re.fullmatch(r"[0-9]{1,5}", text) else 0
    return port if 1 <= port <= 65535 else None
