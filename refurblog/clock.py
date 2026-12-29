"""The server's clock. The TZ setting picks its time zone."""

from datetime import datetime, time, timedelta, timezone


def now() -> datetime:
    """The time on the server's clock, together with its time zone."""
    return datetime.now(timezone.utc).astimezone()


def to_saved(moment: datetime) -> datetime:
    """The way the database keeps a moment: in UTC, without a time zone."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def from_saved(saved: datetime) -> datetime:
    """A moment from the database, on the server's clock again."""
    return saved.replace(tzinfo=timezone.utc).astimezone()


def last_time(now: datetime, hour: int) -> datetime:
    """The last moment when the clock showed this full hour. At exactly that hour, it is now.

    Every day has one such moment. When the clock changes, an hour that comes twice counts the first time,
    and an hour that is skipped counts when the clock jumps over it.
    """
    day = now.astimezone().date()
    # Without a time zone, astimezone() looks up what the server's clock did on that very day.
    moment = datetime.combine(day, time(hour)).astimezone()
    if moment > now:
        moment = datetime.combine(day - timedelta(days=1), time(hour)).astimezone()
    return moment
