"""Times: reading Boostlingo's UTC timestamps, time zones, and how a time is written for the scheduler.

Written forms: a clock time is "7:25 AM"; a day with its time is "Fri, Dec 4, 2026 · 7:25 AM"; a duration is
"1 hr 15 min". Times are shown in the appointment's own zone.
"""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PACIFIC = "America/Los_Angeles"     # IRCO's zone: the default wherever an appointment or account names none
ISO_DURATION = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:[\d.]+S)?")


def parse_utc(value) -> datetime | None:
    """A timestamp as Boostlingo sends it ("2026-12-04T15:25:00Z"), as an aware datetime; None when it isn't one.
    A value without a zone is taken as UTC."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def zone(name) -> ZoneInfo | timezone:
    """The time zone by its IANA name; Pacific when the name is missing or unknown."""
    try:
        return ZoneInfo(name or PACIFIC)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(PACIFIC)


DAY_TZ = zone(PACIFIC)   # IRCO's own zone: the Day view's day, and times shown where no appointment says its own


def clock(dt: datetime) -> str:
    """"7:25 AM": the time of day as written everywhere, in whatever zone dt carries."""
    return dt.strftime("%I:%M %p").lstrip("0")


def day_label(day, today=None) -> str:
    """"Fri, Dec 4" for a date or a time, with the year ("Fri, Dec 4, 2026") when it is not this year's.
    `today` is the day to compare with; left out, it is today."""
    this_year = (today or datetime.now()).year
    return f"{day:%a}, {day:%b} {day.day}" + ("" if day.year == this_year else f", {day.year}")


def fmt_time(dt: datetime, tz) -> str:
    """"Fri, Dec 4, 2026 · 7:25 AM" in the given zone."""
    local = dt.astimezone(tz)
    return f"{local.strftime('%a')}, {local.strftime('%b')} {local.day}, {local.year} · {clock(local)}"


def fmt_duration(value) -> str:
    """"1 hr 15 min" for Boostlingo's ISO duration ("PT1H15M"); anything else is given back as it came."""
    m = ISO_DURATION.fullmatch(str(value or ""))
    if not m or not any(m.groups()):
        return str(value or "")
    d, h, mi = (int(x or 0) for x in m.groups())
    h += d * 24
    parts = ([f"{h} hr"] if h else []) + ([f"{mi} min"] if mi else [])
    return " ".join(parts) or "0 min"
