"""What every template can use: the filters that write times, durations and counts one way.

    {{ start | clock }}             7:25 AM
    {{ start | day }}               Fri, Dec 4          (with the year when it is not this year)
    {{ "PT1H15M" | duration }}      1 hr 15 min         (a timedelta works too)
    {{ rows | length | plural("booking") }}             1 booking, 2 bookings

A template never calls strftime itself.
"""

from datetime import date, datetime, timedelta

from core.text import plural
from core.timefmt import clock, day_label, fmt_duration


def duration(value) -> str:
    """"1 hr 15 min" for Boostlingo's ISO duration or for a timedelta."""
    if isinstance(value, timedelta):
        minutes = int(value.total_seconds() // 60)
        value = f"PT{minutes // 60}H{minutes % 60}M"
    return fmt_duration(value)


def day(value, today: date | None = None) -> str:
    """"Fri, Dec 4" for a date or a time; "" for nothing."""
    if not isinstance(value, (date, datetime)):
        return ""
    return day_label(value, today)


def register(app) -> None:
    """Give the app's templates the filters above."""
    app.add_template_filter(lambda value: clock(value) if isinstance(value, datetime) else "", "clock")
    app.add_template_filter(day, "day")
    app.add_template_filter(duration, "duration")
    app.add_template_filter(plural, "plural")
