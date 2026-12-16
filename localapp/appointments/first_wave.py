"""Broadcasts that went to a first group only and stalled there.

A booking is often broadcast first to a narrow group: the requested interpreter (from here with "first" or "only", or
by hand in Boostlingo), or the interpreters of the preferred gender. Everyone else eligible should follow if nobody in
that group takes it. When the app sends a "first" broadcast it queues the rest itself; this catches the ones where
nothing will follow: still Broadcasted, nobody has accepted, longer than the app itself would wait before inviting
everyone else (newform.requested_first_hours, by how far ahead it starts), fewer than half the eligible interpreters
invited, and no broadcast waiting for it in the queue.

Reads, for each such booking only: its record (who is on it, the gender preference) and its eligible roster (the
same reads "send to the rest" makes). Nothing is written.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from appointments.queue import queued_broadcasts
from appointments.writes import still_to_invite
from boostlingo import BoostlingoError
from checks import parse_duration, requested_names
from core.ids import BROADCASTED, GENDER_PREFERRED
from core.text import plural
from core.timefmt import parse_utc
import newform
import services

CODE = "first_wave_stalled"
READERS = 4   # bookings read at a time; Boostlingo refuses full records asked for much faster


def _ago(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    if hours >= 48:
        return f"{int(hours // 24)} days ago"
    return f"{plural(max(1, round(hours)), 'hour')} ago"


def candidates(rows: list[dict], now: datetime) -> list[tuple[dict, datetime]]:
    """(row, when it was broadcast) for each booking that has waited too long in its first broadcast: Broadcasted,
    nobody on it, not started, in that state longer than the "requested first" wait, and nothing queued for it."""
    queued = {int(q["appointment_id"]) for q in queued_broadcasts() if q.get("status") in ("pending", "sending") and q.get("appointment_id")}
    out = []
    for row in rows:
        start = parse_utc(row.get("startTime"))
        in_state = parse_duration(row.get("timeInAppointmentState"))
        if (row.get("state") != BROADCASTED or row.get("interpreters") or not row.get("id") or int(row["id"]) in queued
                or not start or start <= now or in_state is None):
            continue
        sent = now - in_state
        wait = timedelta(hours=newform.requested_first_hours(start, sent, row.get("timezone") or ""))
        if in_state >= wait:
            out.append((row, sent))
    return out


def stalled(rows: list[dict], now: datetime | None = None) -> dict:
    """Appointment id -> an issue ({"code", "level", "text"}) for each booking whose first broadcast stalled (see the
    module's doc). Bookings Boostlingo can't be asked about are left out quietly: this is a hint."""
    now = now or datetime.now(timezone.utc)
    todo = candidates(rows, now)
    if not todo:
        return {}
    client = services.client

    def one(item):
        row, sent = item
        try:
            record = client.appointment(int(row["id"]))
            roster = client.eligible_interpreters(int(row["id"]))
            left = still_to_invite(record, roster)[0]
        except BoostlingoError:
            return row["id"], None
        invited = [i for i in record.get("interpreters") or [] if isinstance(i, dict)]
        if len(invited) >= len(left):
            return row["id"], None   # half the eligible interpreters or more have it: not a first group, the team has seen it
        preferred = GENDER_PREFERRED.get(record.get("genderPreferenceId"))
        names = requested_names(row.get("title") or "")
        if preferred:
            who = f"Only {preferred} interpreters were invited ({len(invited)})"
        elif names:
            who = f"Only {' or '.join(names)} {'was' if len(invited) == 1 else 'were'} invited" if len(invited) <= len(names) else \
                  f"Only {plural(len(invited), 'interpreter')} {'was' if len(invited) == 1 else 'were'} invited, {' or '.join(names)} requested"
        else:
            who = f"Only {plural(len(invited), 'interpreter')} {'was' if len(invited) == 1 else 'were'} invited"
        return row["id"], {"code": CODE, "level": "warn",
                           "text": f"{who}, {_ago(now - sent)}, and nobody has accepted. {plural(len(left), 'other eligible interpreter')} "
                                   f"{'has' if len(left) == 1 else 'have'}n't been invited."}

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        return {i: issue for i, issue in pool.map(one, todo) if issue}
