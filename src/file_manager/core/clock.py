from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo


@dataclass(frozen=True)
class TimeRange:
    start: datetime
    end: datetime

    def contains(self, timestamp_ns: int) -> bool:
        value = ns_to_datetime(timestamp_ns, self.start.tzinfo)
        return self.start <= value < self.end

    def as_dict(self) -> dict[str, str]:
        return {
            "start": self.start.isoformat(timespec="seconds"),
            "end": self.end.isoformat(timespec="seconds"),
        }


def ns_to_datetime(value_ns: int, tz: tzinfo | None = None) -> datetime:
    seconds, remainder_ns = divmod(int(value_ns), 1_000_000_000)
    utc = datetime.fromtimestamp(seconds, tz=timezone_utc()).replace(microsecond=remainder_ns // 1000)
    return utc.astimezone(tz) if tz is not None else utc.astimezone()


def timezone_utc():
    from datetime import timezone

    return timezone.utc


def local_now(tz: tzinfo | None = None) -> datetime:
    return datetime.now(tz) if tz is not None else datetime.now().astimezone()


def last_week_range(now: datetime | None = None) -> TimeRange:
    """上一个自然周：上周一 00:00（含）至本周一 00:00（不含）。"""

    if now is None:
        current = local_now()
    elif now.tzinfo is None:
        current = now.astimezone()
    else:
        current = now
    this_monday: date = current.date() - timedelta(days=current.weekday())
    last_monday = this_monday - timedelta(days=7)
    start = datetime.combine(last_monday, time.min, tzinfo=current.tzinfo)
    end = datetime.combine(this_monday, time.min, tzinfo=current.tzinfo)
    return TimeRange(start=start, end=end)


def set_mtime_local(path, when: datetime) -> None:
    import os

    timestamp = when.timestamp()
    os.utime(path, (timestamp, timestamp))


def format_local_datetime(timestamp_ns: int, tz: tzinfo | None = None) -> str:
    return ns_to_datetime(timestamp_ns, tz).astimezone().strftime("%Y-%m-%d %H:%M:%S")

