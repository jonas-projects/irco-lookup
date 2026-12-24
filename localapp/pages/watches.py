"""Watches: appointments followed until something happens to them, and what to do once it has (appointments/watches.py)."""

import re
from datetime import datetime, timezone

from flask import Blueprint, render_template, request

from appointments.watches import (DEFAULT_UNFILLED_HOURS, KINDS, NOTE_LENGTH, PURPOSE_LABELS, PURPOSES, add_watch, check_watches,
                                  edit_watch, follow_up_email, last_checked, read_watches, settle)
from boostlingo import BoostlingoError
from core.timefmt import DAY_TZ, fmt_time, parse_utc
import services
import settings
from settings import appointment_url

bp = Blueprint("watches", __name__)


def _row(w: dict) -> dict:
    r = dict(w)
    r["kind_text"] = KINDS.get(w.get("kind"), w.get("kind"))
    if w.get("kind") == "unfilled":
        r["kind_text"] += f" ({w.get('hours', DEFAULT_UNFILLED_HOURS):g} hrs)"
    if w.get("kind") == "changed" and w.get("state_name"):
        r["kind_text"] += f" (from {w['state_name']})"
    remind = parse_utc(w.get("remind_at"))
    r["remind_text"] = fmt_time(remind, DAY_TZ) if remind else ""
    r["remind_local"] = remind.astimezone(DAY_TZ).strftime("%Y-%m-%dT%H:%M") if remind else ""
    # what Edit may change: the note always; the reminder while watching, or to put off a reminder that came up
    r["can_remind"] = w.get("status") == "watching" or bool((w.get("event") or {}).get("reminder"))
    if w.get("kind") == "reminder":
        r["kind_text"] = "a reminder only"
    r["purpose_text"] = PURPOSES.get(w.get("purpose") or "", "")
    r["purpose_label"] = PURPOSE_LABELS.get(w.get("purpose") or "", "")
    r["boostlingo_url"] = appointment_url(w.get("number"))
    since = parse_utc(w.get("fired_at") or w.get("ended_at") or w.get("settled_at") or w.get("created_at"))
    r["since"] = fmt_time(since, DAY_TZ) if since else ""
    r["interpreter"] = (w.get("event") or {}).get("interpreter") or {}
    r["email"] = follow_up_email(w)
    return r


@bp.get("/watches", endpoint="page")
def watches_page():
    """What needs you (watches whose event came), what is being watched, and what was settled lately."""
    items = read_watches()
    fired = sorted((w for w in items if w.get("status") == "fired"), key=lambda w: w.get("fired_at") or "", reverse=True)
    watching = sorted((w for w in items if w.get("status") == "watching"), key=lambda w: w.get("start") or "")
    settled = sorted((w for w in items if w.get("status") not in ("fired", "watching")),
                     key=lambda w: w.get("settled_at") or w.get("ended_at") or "", reverse=True)[:30]
    checked = last_checked()
    return render_template("watches.html", fired=[_row(w) for w in fired], watching=[_row(w) for w in watching],
                           settled=[_row(w) for w in settled], kinds=KINDS, default_hours=DEFAULT_UNFILLED_HOURS, note_length=NOTE_LENGTH,
                           number=re.sub(r"\D", "", request.args.get("n") or ""), running=not settings.NO_SCHEDULER,
                           minutes=settings.WATCH_CHECK_MINUTES, path=str(settings.WATCH_FILE),
                           checked=fmt_time(datetime.fromtimestamp(checked, DAY_TZ), DAY_TZ) if checked else "")


def _remind_at(value) -> datetime | None:
    """The form's "Remind me at" ("YYYY-MM-DDTHH:MM", Pacific) as UTC; None when empty. ValueError when unreadable."""
    value = str(value or "").strip()
    return datetime.fromisoformat(value).replace(tzinfo=DAY_TZ).astimezone(timezone.utc) if value else None


@bp.post("/watches/add", endpoint="add")
def watches_add():
    """Watch an appointment: {number, kind, hours, note, remind_at}, or several at once with {numbers: [...]} (the
    New appointment page, right after saving). remind_at is a Pacific "YYYY-MM-DDTHH:MM"; kind "reminder" needs it.
    Reads each appointment from Boostlingo; writes only the watch file."""
    data = request.get_json(silent=True) or request.form
    many = data.get("numbers")
    raw = many if isinstance(many, list) else re.split(r"[\s,]+", str(many or data.get("number") or ""))
    numbers = list(dict.fromkeys(n for n in (re.sub(r"\D", "", str(x)) for x in raw) if n))
    kind = str(data.get("kind") or "")
    if not numbers:
        return {"ok": False, "error": "Type the appointment number.", "code": "no_number"}, 400
    if kind not in KINDS:
        return {"ok": False, "error": "Choose what to watch for.", "code": "kind"}, 400
    try:
        hours = float(data.get("hours")) if kind == "unfilled" and str(data.get("hours") or "").strip() else None
    except ValueError:
        return {"ok": False, "error": "Hours must be a number, like 24.", "code": "hours"}, 400
    try:
        remind = _remind_at(data.get("remind_at"))
    except ValueError:
        return {"ok": False, "error": "Couldn't read the reminder's date and time; pick them again.", "code": "remind_at"}, 400
    if kind == "reminder" and not remind:
        return {"ok": False, "error": "Choose when to remind you.", "code": "remind_at"}, 400
    if remind and remind <= datetime.now(timezone.utc):
        return {"ok": False, "error": "The reminder's time has passed; choose a later one.", "code": "remind_at"}, 400
    found = []
    for number in numbers:   # all read first, so a wrong number adds none of them
        try:
            row = services.client.find_appointment(number)
        except BoostlingoError as exc:
            return {"ok": False, "error": f"Couldn't read appointment {number} in Boostlingo: {exc}", "code": "boostlingo"}, 502
        if not row:
            return {"ok": False, "error": f"No appointment {number} in Boostlingo.", "code": "not_found"}, 404
        found.append(row)
    remind_utc = remind.strftime("%Y-%m-%dT%H:%M:%SZ") if remind else None
    watches = [add_watch(row, kind, note=str(data.get("note") or ""), hours=hours, remind_at=remind_utc) for row in found]
    which = " and ".join(numbers) if len(numbers) <= 2 else ", ".join(numbers)
    when = fmt_time(remind, DAY_TZ) if remind else ""
    said = (f"Reminder set for {when} on {which}." if kind == "reminder" else
            f"Watching {which} until {KINDS[kind]}" + (f", with a reminder at {when} if that hasn't happened by then." if when else "."))
    return {"ok": True, "id": watches[0]["id"], "ids": [w["id"] for w in watches], "said": said}


@bp.post("/watches/edit", endpoint="edit")
def watches_edit():
    """Change a watch's note and reminder: {id, note, remind_at} (remind_at a Pacific "YYYY-MM-DDTHH:MM", empty to take
    it off). A reminder that came up and gets a later time is watched again. Writes only the watch file."""
    data = request.get_json(silent=True) or request.form
    watch_id = str(data.get("id") or "")
    current = next((w for w in read_watches() if w.get("id") == watch_id and w.get("status") in ("watching", "fired")), None)
    if not current:
        return {"ok": False, "error": "That watch isn't on the list any more.", "code": "not_found"}, 404
    try:
        remind = _remind_at(data.get("remind_at"))
    except ValueError:
        return {"ok": False, "error": "Couldn't read the reminder's date and time; pick them again.", "code": "remind_at"}, 400
    changed = remind and remind.strftime("%Y-%m-%dT%H:%M:%SZ") != current.get("remind_at")
    if changed and remind <= datetime.now(timezone.utc):
        return {"ok": False, "error": "The reminder's time has passed; choose a later one.", "code": "remind_at"}, 400
    if not remind and current.get("kind") == "reminder" and current.get("status") == "watching":
        return {"ok": False, "error": "A reminder needs a time; use Stop watching to drop it.", "code": "remind_at"}, 400
    keep = remind if remind and (changed or current.get("status") == "watching") else None   # the time it fired at doesn't arm it again
    found = edit_watch(watch_id, str(data.get("note") or ""), keep.strftime("%Y-%m-%dT%H:%M:%SZ") if keep else None)
    if not found:
        return {"ok": False, "error": "That watch isn't on the list any more.", "code": "not_found"}, 404
    again = current.get("status") == "fired" and found.get("status") == "watching"
    when = fmt_time(remind, DAY_TZ) if remind else ""
    said = (f"Put off until {when}." if again else "Saved." + (f" Reminder at {when}." if found.get("remind_at") and when else ""))
    return {"ok": True, "said": said, "status": found.get("status")}


@bp.post("/watches/settle", endpoint="settle")
def watches_settle():
    """Mark a watch done (its follow-ups are done) or stop watching: {id, status: done | stopped}."""
    data = request.get_json(silent=True) or request.form
    status = str(data.get("status") or "")
    if status not in ("done", "stopped"):
        return {"ok": False, "error": "Say done or stopped.", "code": "status"}, 400
    if not settle(str(data.get("id") or ""), status):
        return {"ok": False, "error": "That watch isn't on the list any more.", "code": "not_found"}, 404
    return {"ok": True}


@bp.post("/watches/check", endpoint="check")
def watches_check():
    """Check every watched appointment now instead of at the next timer pass. Reads Boostlingo only."""
    try:
        changed = check_watches()
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read Boostlingo: {exc}", "code": "boostlingo"}, 502
    fired = sum(1 for w in changed if w.get("status") == "fired")
    ended = len(changed) - fired
    said = (f"{fired} need you now" if fired else "Nothing new") + (f"; {ended} ended without the event" if ended else "") + "."
    return {"ok": True, "fired": fired, "ended": ended, "said": said}
