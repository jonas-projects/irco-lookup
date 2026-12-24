"""Watches: appointments followed until something happens to them (an interpreter confirms, it is still unfilled a
day before, it is canceled), so the scheduler can do what that calls for. The watch file, adding and settling watches,
and the check the timer runs. Nothing here writes to Boostlingo: the check only reads, and what a watch calls for is
done from the Watches page.

A watch is one appointment and one event:

    confirmed  an interpreter confirms it (it is Scheduled with them); the interpreter's name and email are kept
    unfilled   nobody has it yet `hours` before the start
    canceled   it is canceled
    changed    its status is no longer the one it had when the watch was added (`state`, `state_name`)
    reminder   no event: only the reminder below

Any watch may carry `remind_at` (UTC): if its event has not come by then, it fires anyway as a reminder, with the
note. A "reminder" watch has nothing else, and fires at that time whatever became of the appointment.

`purpose` says why it is watched and so what the page offers once it fires: "scheduling_call" (email the interpreter
the call's details, set their pay to 15 minutes), "odds_form" (a reminder the business day before an ODHS ODDS booking:
email the interpreter who confirmed the ODDS form; see odds_watch) or "" (the event alone, with the `note` given when it
was added).
A watch is "watching", then "fired" (waiting for the scheduler), then "done"; or "ended" when the appointment is over
without the event, or "stopped" by hand.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from boostlingo import BoostlingoError
from core.audit import log_lookup
from appointments.view import name_of, state_names
from core.ids import BROADCASTED, CANCELED, CONFIRM, DRAFT_APPROVAL, IN_PROGRESS, NEW, SCHEDULED
from core.store import read_list, write_json
from core.text import is_scheduling_call, text
from core.timefmt import DAY_TZ, fmt_time, parse_utc, zone
import services
import settings

KINDS = {   # what is watched for: the page's words for it
    "confirmed": "an interpreter confirms",
    "unfilled": "still unfilled before the start",
    "canceled": "it is canceled",
    "changed": "its status changes",
    "reminder": "nothing: just remind me at the time below",
}
PURPOSES = {"scheduling_call": "Scheduling call: email the interpreter the details, set their pay to 15 min",
            "odds_form": "ODDS form: email it to the interpreter the business day before"}
PURPOSE_LABELS = {"scheduling_call": "Scheduling call", "odds_form": "ODDS form"}   # the pill on Needs you
ODDS_REMIND_HOUR = 9    # an ODDS form reminder comes up at 9:00 AM Pacific the business day before the booking
DEFAULT_UNFILLED_HOURS = 24
OPEN_STATES = {DRAFT_APPROVAL, NEW, BROADCASTED, CONFIRM}      # nobody has it yet
KEEP_SETTLED_DAYS = 14                                          # settled watches stay listed this long
NOTE_LENGTH = 1000

watch_lock = threading.Lock()
_last_check = 0.0


def read_watches() -> list[dict]:
    return read_list(settings.WATCH_FILE)


def write_watches(items: list[dict]) -> None:
    write_json(settings.WATCH_FILE, items)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_note(note) -> str:
    """A note as kept: its lines (blank ones dropped), each with its spaces tidied, at most NOTE_LENGTH long."""
    lines = (" ".join(line.split()) for line in str(note or "").splitlines())
    return "\n".join(line for line in lines if line)[:NOTE_LENGTH]


def add_watch(appointment: dict, kind: str, purpose: str = "", note: str = "", hours: float | None = None,
              remind_at: str | None = None) -> dict:
    """Start watching an appointment (its full record or a list row: id, accountUniqueId, subject or title, startTime,
    endTime, timezone, and the state). remind_at: a UTC time ("...Z") to fire by in any case; a "reminder" needs one.
    The same appointment and event already watched is not added twice; that watch is returned, with this note and
    reminder if it had none. Reminders are added each time."""
    if kind not in KINDS:
        raise ValueError(f"Not something that can be watched for: {kind}.")
    if kind == "reminder" and not remind_at:
        raise ValueError("A reminder needs a time.")
    appointment_id = int(appointment["id"])
    if not purpose and kind == "confirmed" and is_scheduling_call(appointment.get("subject") or appointment.get("title")):
        purpose = "scheduling_call"   # watched by hand, it still gets the call's follow-ups
    start, end = parse_utc(appointment.get("startTime")), parse_utc(appointment.get("endTime"))
    tz = zone(appointment.get("timezone"))
    item = {"id": f"{appointment_id}-{kind}-{int(time.time() * 1000)}", "appointment_id": appointment_id,
            "number": str(appointment.get("accountUniqueId") or ""), "kind": kind, "purpose": purpose if purpose in PURPOSES else "",
            "note": clean_note(note),
            "subject": text(appointment.get("subject") or appointment.get("title")),
            "account": text(appointment.get("clientCompanyName") or appointment.get("companyName")),
            "when": fmt_time(start, tz) if start else "", "start": appointment.get("startTime"), "end": appointment.get("endTime"),
            "status": "watching", "created_at": _now()}
    if kind == "unfilled":
        item["hours"] = float(hours) if hours else DEFAULT_UNFILLED_HOURS
    if kind == "changed":
        item["state"] = appointment.get("appointmentStateId") or appointment.get("state")
        item["state_name"] = text(appointment.get("appointmentStateName") or appointment.get("stateName"))
    if remind_at:
        item["remind_at"] = remind_at
    if not end and start:
        item["end"] = (start + timedelta(hours=1)).isoformat()
    with watch_lock:
        items = read_watches()
        same = next((w for w in items if w.get("appointment_id") == appointment_id and w.get("kind") == kind != "reminder"
                     and w.get("status") == "watching"), None)
        if same:
            if (item["note"] and not same.get("note")) or (remind_at and not same.get("remind_at")):
                same.update({k: item[k] for k in ("note", "remind_at") if item.get(k) and not same.get(k)})
                write_watches(items)
            return same
        items.append(item)
        write_watches(items)
    log_lookup(f"watch:{appointment_id}", f"watching for: {KINDS[kind]}" + (f" ({purpose})" if item["purpose"] else "")
               + (f"; reminder at {remind_at}" if remind_at else ""))
    return item


def odds_remind_at(start: datetime | None, now: datetime | None = None) -> str:
    """When an ODDS form reminder comes up: ODDS_REMIND_HOUR (Pacific) on the last weekday before the booking's day,
    or now when that has passed (a booking for today or the next morning). A UTC "...Z" time."""
    now = now or datetime.now(timezone.utc)
    if not start:
        return now.strftime("%Y-%m-%dT%H:%M:%SZ")
    day = start.astimezone(DAY_TZ).date() - timedelta(days=1)
    while day.weekday() >= 5:   # Saturday, Sunday: the Friday before
        day -= timedelta(days=1)
    at = datetime(day.year, day.month, day.day, ODDS_REMIND_HOUR, tzinfo=DAY_TZ).astimezone(timezone.utc)
    return max(at, now).strftime("%Y-%m-%dT%H:%M:%SZ")


def odds_watch(appointment: dict) -> dict:
    """Watch an ODHS ODDS booking (checks.is_odds_account) for its ODDS form: a reminder the business day before, which
    then names the interpreter who confirmed and drafts the email (odds_email). Ends by itself if it is canceled."""
    return add_watch(appointment, "reminder", purpose="odds_form",
                     note="ODHS ODDS booking: email the ODDS form to the interpreter who confirmed.",
                     remind_at=odds_remind_at(parse_utc(appointment.get("startTime"))))


def settle(watch_id: str, status: str) -> dict | None:
    """Mark a watch done (what it called for was done) or stopped (no longer wanted). Returns it, or None."""
    if status not in ("done", "stopped"):
        raise ValueError(status)
    with watch_lock:
        items = read_watches()
        found = next((w for w in items if w.get("id") == watch_id), None)
        if not found:
            return None
        found.update(status=status, settled_at=_now())
        write_watches(items)
    log_lookup(f"watch:{found.get('appointment_id')}", status)
    return found


def edit_watch(watch_id: str, note: str, remind_at: str | None) -> dict | None:
    """Change a watch's note and its reminder (a UTC time "...Z"; None takes it off, except from a reminder alone,
    which keeps its time). A watch that fired as a reminder and gets a new time is watched again until then, so a
    reminder can be put off. Returns the watch, or None when it isn't on the list or is settled."""
    with watch_lock:
        items = read_watches()
        found = next((w for w in items if w.get("id") == watch_id and w.get("status") in ("watching", "fired")), None)
        if not found:
            return None
        found["note"] = clean_note(note)
        again = found.get("status") == "fired" and (found.get("event") or {}).get("reminder") and remind_at
        if found.get("status") == "watching" or again:
            if remind_at:
                found["remind_at"] = remind_at
            elif found.get("kind") != "reminder":
                found.pop("remind_at", None)
        if again:
            found["status"] = "watching"
            for key in ("event", "fired_at"):
                found.pop(key, None)
        found["edited_at"] = _now()
        write_watches(items)
    log_lookup(f"watch:{found.get('appointment_id')}", "edited" + (f"; reminder at {found['remind_at']}" if found.get("remind_at") else ""))
    return found


def _confirmed_by(row: dict) -> dict | None:
    """The interpreter an appointment is scheduled with (confirmed), if any."""
    if row.get("state") not in (SCHEDULED, IN_PROGRESS):
        return None
    for i in row.get("interpreters") or []:
        if isinstance(i, dict) and (i.get("status") or {}).get("name") == "Confirmed" and i.get("id"):
            return {"id": i["id"], "name": text(i.get("name"))}
    return None


def _state_name(state, names: dict) -> str:
    return name_of(names, state) if state in names else f"state {state}"


def _event(watch: dict, row: dict | None, now: datetime, names: dict | None = None) -> tuple[str, dict] | None:
    """What became of a watched appointment: ("fired", event), ("ended", event) or None while there is nothing yet.
    names: Boostlingo's state names by id."""
    names = names or {}
    kind = watch.get("kind")
    remind = parse_utc(watch.get("remind_at"))
    due = bool(remind and remind <= now)
    where = f" It is {_state_name(row.get('state'), names)} now." if row else ""
    if watch.get("purpose") == "odds_form":   # the day before: who to send the ODDS form to
        if row is None or row.get("state") == CANCELED:
            return "ended", {"text": "Canceled, so no ODDS form to send." if row else "Boostlingo no longer lists the appointment (deleted?)."}
        if not due:
            return None
        who = _confirmed_by(row)
        start = parse_utc(row.get("startTime") or watch.get("start"))
        when = f" It starts {fmt_time(start, zone(row.get('timezone')))}." if start else ""
        return "fired", ({"text": f"Email {who['name'] or 'the interpreter'} the ODDS form.{when}", "interpreter": who, "reminder": True} if who else
                         {"text": f"ODDS form: nobody has confirmed yet.{when} Remind yourself again, or email it to whoever takes it.", "reminder": True})
    if kind == "reminder":
        return ("fired", {"text": "Your reminder." + where, "reminder": True}) if due else None
    if row is None:
        return "ended", {"text": "Boostlingo no longer lists the appointment (deleted?)."}
    state = row.get("state")
    start, end = parse_utc(row.get("startTime") or watch.get("start")), parse_utc(row.get("endTime") or watch.get("end"))
    if kind == "changed" and watch.get("state") is not None and state != watch.get("state"):
        was = watch.get("state_name") or _state_name(watch.get("state"), names)
        return "fired", {"text": f"Its status changed: {was} → {_state_name(state, names)}."}
    if kind == "canceled" and state == CANCELED:
        return "fired", {"text": "The appointment was canceled."}
    if kind == "confirmed":
        who = _confirmed_by(row)
        if who:
            return "fired", {"text": f"{who['name'] or 'An interpreter'} confirmed it.", "interpreter": who}
        if state == CANCELED:
            return "ended", {"text": "Canceled before anyone confirmed."}
    if kind == "unfilled" and state in OPEN_STATES and start and start - timedelta(hours=float(watch.get("hours") or DEFAULT_UNFILLED_HOURS)) <= now:
        return "fired", {"text": f"Nobody has it yet, and it starts {fmt_time(start, zone(row.get('timezone')))}."}
    if due:
        return "fired", {"text": "Your reminder: nothing it was watched for has happened yet." + where, "reminder": True}
    if (end and end <= now) or (kind == "unfilled" and start and start <= now) or (kind != "canceled" and state == CANCELED):
        return "ended", {"text": "It ended without " + KINDS.get(kind, kind) + "."}
    return None


def check_watches(now: datetime | None = None) -> list[dict]:
    """Read every watched appointment from Boostlingo (one list request) and fire the watches whose event has come.
    A confirmed watch also gets the interpreter's email, and a scheduling call the appointment's description, for
    the page's follow-ups. Reads only. Returns the watches that fired or ended on this pass."""
    global _last_check
    now = now or datetime.now(timezone.utc)
    with watch_lock:
        watching = [w for w in read_watches() if w.get("status") == "watching"]
    _last_check = time.time()
    if not watching:
        return []
    rows = {r.get("id"): r for r in services.client.appointments_by_id(sorted({w["appointment_id"] for w in watching})) if isinstance(r, dict)}
    try:
        names = state_names(services.client.dictionaries())
    except BoostlingoError:
        names = {}   # a status is then given by its number
    outcomes = {}
    for w in watching:
        found = _event(w, rows.get(w["appointment_id"]), now, names)
        if not found:
            continue
        status, event = found
        who = event.get("interpreter")
        if status == "fired" and who:
            try:
                event["interpreter"] = {**who, **{k: v for k, v in services.client.interpreter_contact(who["id"]).items() if v}}
            except BoostlingoError:
                pass   # the page says the email isn't known; the name is
        if status == "fired" and w.get("purpose") == "scheduling_call":
            try:
                event["description"] = text(services.client.appointment(w["appointment_id"]).get("description"))
            except BoostlingoError:
                pass
        outcomes[w["id"]] = {"status": status, "event": event, "fired_at" if status == "fired" else "ended_at": now.isoformat(timespec="seconds")}
    if outcomes:
        with watch_lock:
            items = read_watches()
            for w in items:
                if w.get("id") in outcomes and w.get("status") == "watching":
                    w.update(outcomes[w["id"]])
                    log_lookup(f"watch:{w.get('appointment_id')}", f"{w['status']}: {w['event']['text']}")
            cutoff = now - timedelta(days=KEEP_SETTLED_DAYS)
            items = [w for w in items if w.get("status") in ("watching", "fired")
                     or (parse_utc(w.get("settled_at") or w.get("ended_at")) or now) >= cutoff]
            write_watches(items)
    return [w for w in read_watches() if w.get("id") in outcomes]


def check_if_due() -> None:
    """The timer's call: check when WATCH_CHECK_MINUTES have passed since the last check."""
    if settings.WATCH_CHECK_MINUTES > 0 and time.time() - _last_check >= settings.WATCH_CHECK_MINUTES * 60:
        check_watches()


def last_checked() -> float:
    return _last_check


def interpreter_email(watch: dict) -> dict:
    """The email to send the interpreter who confirmed a scheduling call: {"to", "subject", "body"}. The body gives
    the call's instructions and script as the description has them, and ends with "Thank you," (the signature follows
    in the mail window)."""
    who = (watch.get("event") or {}).get("interpreter") or {}
    first = (str(who.get("name") or "").split() or [""])[0]
    number = watch.get("number") or ""
    details = "\n".join(line for line in str((watch.get("event") or {}).get("description") or "").splitlines()
                        if not line.lower().startswith(("requester:", "requester/provider:", "provider:"))).strip()
    body = (f"{'Hi ' + first if first else 'Hello'},\n\n"
            f"Thank you for accepting appointment {number}, a scheduling call{' on ' + watch['when'].replace(' · ', ' at ') if watch.get('when') else ''}. "
            "Please call the family as described below, then email or call us with the date and time they choose, "
            "or if they need a different day.\n\n"
            + (details + "\n\n" if details else "")
            + "Thank you,")
    return {"to": who.get("email") or "", "subject": f"Scheduling call {number}: details for the call to the family", "body": body}


def odds_email(watch: dict) -> dict:
    """The email that sends the interpreter who confirmed an ODHS ODDS booking its ODDS form: {"to", "subject", "body",
    "attach": True}. The form itself is attached in the mail window."""
    who = (watch.get("event") or {}).get("interpreter") or {}
    first = (str(who.get("name") or "").split() or [""])[0]
    number = watch.get("number") or ""
    when = watch["when"].replace(" · ", " at ") if watch.get("when") else ""
    body = (f"{'Hi ' + first if first else 'Hello'},\n\n"
            f"Thank you for accepting appointment {number}{' on ' + when if when else ''} for {watch.get('account') or 'ODHS ODDS'}. "
            "Attached is the ODDS form for this appointment.\n\n"
            "Thank you,")
    return {"to": who.get("email") or "", "subject": f"ODDS form for appointment {number}" + (f", {when}" if when else ""), "body": body, "attach": True}


def follow_up_email(watch: dict) -> dict | None:
    """The email a fired watch drafts for the interpreter who confirmed, by its purpose; None when it drafts none."""
    if watch.get("status") != "fired":
        return None
    if watch.get("purpose") == "scheduling_call":
        return interpreter_email(watch)
    if watch.get("purpose") == "odds_form" and (watch.get("event") or {}).get("interpreter"):
        return odds_email(watch)
    return None
