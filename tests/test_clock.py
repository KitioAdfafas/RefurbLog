import os
import smtplib
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from refurblog import _chosen_data_dir
from refurblog.clock import from_saved, last_time, now, to_saved
from refurblog.device_store import today


def set_zone(monkeypatch, zone):
    monkeypatch.setenv("TZ", zone)
    time.tzset()


def local(text):
    """What the server means by a time such as "2026-12-29 03:00"."""
    return datetime.fromisoformat(text).astimezone()


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def nights(first, last, hour=3):
    """Every answer from the first moment to the last one, asked every ten minutes."""
    moment, last, answers = local(first), local(last), []
    while moment <= last:
        answer = last_time(moment, hour)
        assert answer <= moment
        if answer not in answers:
            answers.append(answer)
        moment = (moment.astimezone(timezone.utc) + timedelta(minutes=10)).astimezone()
    return answers


@pytest.mark.parametrize(("moment", "expected"), [
    ("2026-12-29 02:59:59", "2026-12-28 03:00"),
    ("2026-12-29 03:00", "2026-12-29 03:00"),
    ("2026-12-29 23:00", "2026-12-29 03:00"),
    ("2027-01-01 00:00", "2026-12-31 03:00"),
])
def test_last_time_before_at_and_after_the_hour(in_skopje, moment, expected):
    answer = last_time(local(moment), 3)
    assert answer == local(expected)
    assert (answer.hour, answer.minute, answer.utcoffset()) == (3, 0, timedelta(hours=1))


def test_last_time_takes_a_moment_from_any_zone(in_skopje):
    # 02:00 in UTC is 03:00 in Skopje.
    assert last_time(utc("2026-12-29 01:59"), 3) == utc("2026-12-28 02:00")
    assert last_time(utc("2026-12-29 02:00"), 3) == utc("2026-12-29 02:00")
    # It can already be the next day there.
    assert last_time(utc("2026-12-28 23:30"), 0) == utc("2026-12-28 23:00")


def test_last_time_when_the_clock_changes(in_skopje):
    assert nights("2027-03-27 03:00", "2027-03-29 12:00") == [
        utc("2027-03-27 02:00"), utc("2027-03-28 01:00"), utc("2027-03-29 01:00"),
    ]
    assert nights("2027-10-30 03:00", "2027-11-01 12:00") == [
        utc("2027-10-30 01:00"), utc("2027-10-31 02:00"), utc("2027-11-01 02:00"),
    ]


def test_hour_that_is_skipped_or_comes_twice_still_counts_once(in_skopje, monkeypatch):
    # In Sofia the clock jumps from 03:00 to 04:00 in spring, and from 04:00 back to 03:00 in autumn.
    set_zone(monkeypatch, "Europe/Sofia")
    assert nights("2027-03-27 03:00", "2027-03-29 12:00") == [
        utc("2027-03-27 01:00"), utc("2027-03-28 01:00"), utc("2027-03-29 00:00"),
    ]
    assert nights("2027-10-30 03:00", "2027-11-01 12:00") == [
        utc("2027-10-30 00:00"), utc("2027-10-31 00:00"), utc("2027-11-01 01:00"),
    ]


@pytest.mark.parametrize(("moment", "saved"), [
    ("2026-12-29 03:00", datetime(2026, 12, 29, 2)),
    ("2027-07-01 03:00", datetime(2027, 7, 1, 1)),
])
def test_saved_time_comes_back_the_same(in_skopje, moment, saved):
    assert to_saved(local(moment)) == saved
    back = from_saved(saved)
    assert back == local(moment) and back.hour == 3


def test_time_zone_setting_is_used(in_skopje, monkeypatch):
    moment = utc("2026-12-29 12:00")
    assert last_time(moment, 3) == utc("2026-12-29 02:00")
    set_zone(monkeypatch, "Asia/Tokyo")
    assert abs(now() - datetime.now(timezone.utc)) < timedelta(minutes=1)
    assert now().utcoffset() == timedelta(hours=9)
    assert last_time(moment, 3) == utc("2026-12-28 18:00")
    assert today() == datetime.now(timezone(timedelta(hours=9))).date()


# What keeps every test away from the real .env, the real data folder and real emails is in conftest.py.

SHOW_HOST = """
import os
from flask import Flask
app = Flask(__name__)
print("host:", os.environ.get("REFURBLOG_SMTP_HOST"))
"""
LOOK_AROUND = """
import os
from pathlib import Path
import refurblog

def test_look_around(tmp_path):
    assert not [name for name in os.environ if name.startswith(("REFURBLOG_SMTP_", "REFURBLOG_EMAIL_"))]
    assert refurblog._chosen_data_dir().is_relative_to(tmp_path)
"""


def test_flask_does_not_read_env_files_in_tests(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("REFURBLOG_SMTP_HOST=mail.example.com\n")
    (tmp_path / "show_host.py").write_text(SHOW_HOST)
    command = [sys.executable, "-m", "flask", "--app", "show_host", "routes"]

    def answer():
        return subprocess.check_output(command, cwd=tmp_path, text=True).splitlines()[0]

    assert answer() == "host: None"
    # Without the protection the file is read. So the line above can really fail.
    monkeypatch.delenv("FLASK_SKIP_DOTENV")
    assert answer() == "host: mail.example.com"


def test_settings_from_outside_do_not_reach_a_test(tmp_path):
    # A test run of its own, started by someone who has set up RefurbLog for real.
    (tmp_path / "test_inside.py").write_text(LOOK_AROUND)
    names = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM")
    outside = {f"REFURBLOG_{name}": "real" for name in names} | {"REFURBLOG_DATA": str(tmp_path / "real")}
    paths = os.pathsep.join(str(folder) for folder in (Path(__file__).parent, Path(__file__).parent.parent))
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "test_inside.py"]
    run = subprocess.run(
        command, cwd=tmp_path, env=dict(os.environ) | outside | {"PYTHONPATH": paths}, text=True, capture_output=True
    )
    assert run.returncode == 0 and "1 passed" in run.stdout, run.stdout


@pytest.mark.parametrize("chosen", [None, ""])
def test_normal_data_folder_is_a_temporary_one(tmp_path, monkeypatch, chosen):
    if chosen is not None:
        monkeypatch.setenv("REFURBLOG_DATA", chosen)
    assert _chosen_data_dir().is_relative_to(tmp_path)


@pytest.mark.parametrize("server", ["SMTP", "SMTP_SSL"])
def test_real_email_is_refused(server):
    # Without a name, not even the real one would connect to anything.
    with pytest.raises(AssertionError, match="A test tried to send a real email"):
        getattr(smtplib, server)()
