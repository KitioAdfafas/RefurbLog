"""If a backup is due, and what the warning says. It only looks at what is saved, and never at the backup folder."""

from datetime import date, datetime, timedelta

from refurblog.clock import from_saved, last_time
from refurblog.device_text import day_text
from refurblog.models import Settings

BACKUP_HOUR = 3
TRY_AGAIN = timedelta(hours=1)
LATE = timedelta(hours=2)  # Without a result after this time, there is a warning.

NONE_YET = "There is no backup yet."
NOT_FINISHED = "The backup has not finished. Is the disk or NAS connected? If it is, restart RefurbLog."


def backup_due(settings: Settings, now: datetime, starting: bool = False) -> bool:
    """If a backup has to be made now. However many nights were missed, one good backup is enough.

    A start tries a failed one again right away, and otherwise that takes an hour.
    """
    good = _good_backup(settings, now)
    if good and good >= last_time(now, BACKUP_HOUR) and not settings.backup_problem:
        return False
    tried = settings.backup_tried_at and from_saved(settings.backup_tried_at)
    return starting or not tried or not timedelta(0) <= now - tried < TRY_AGAIN


def backup_warning(
    settings: Settings, now: datetime, started_at: datetime, running_since: datetime | None = None, problem: str = ""
) -> str:
    """What is wrong with the backups, or nothing. `started_at` is when the app was started.

    The app gets some time for the backup of a night, and also for one that it missed while it was off.
    `problem` is a newer one that could not be saved yet.
    """
    problem = problem or settings.backup_problem
    if running_since and now - running_since >= LATE:
        return NOT_FINISHED
    good, night = _good_backup(settings, now), last_time(now, BACKUP_HOUR)
    if good and good >= night:
        return f"The last backup did not work. {problem}" if problem else ""
    text = f"No backup since {_day(good.date(), now.date())}." if good else NONE_YET
    if problem:
        return f"{text} {problem}"
    # A new install has no backup to miss before its first night.
    counts_from = max(night, started_at) if good or started_at <= night else now
    return text if now - counts_from >= LATE else ""


def last_backup_text(settings: Settings, now: datetime) -> str:
    """When the last good backup was made, such as "today at 03:00"."""
    good = _good_backup(settings, now)
    if not good:
        return "none yet"
    days = (now.date() - good.date()).days
    day = {0: "today", 1: "yesterday"}.get(days) or day_text(good.date())
    return f"{day} at {good:%H:%M}"


def _good_backup(settings: Settings, now: datetime) -> datetime | None:
    """The last backup that worked. One from the future was made while the clock was wrong, so it says nothing."""
    good = settings.backup_ok_at and from_saved(settings.backup_ok_at)
    return good if good and good <= now else None


def _day(day: date, today: date) -> str:
    return day_text(day) if day.year != today.year else f"{day.day} {day:%B}"
