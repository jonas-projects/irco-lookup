"""Saved: the appointments created from this computer, with the subject edit and the broadcast button."""

from datetime import datetime, timezone

from flask import Blueprint, redirect, render_template, request, url_for

from appointments.queue import queued_broadcasts
from appointments.saved import saved_entries, update_saved
from appointments.writes import broadcast_if_new, edit_fields
import checks
from core.timefmt import clock, DAY_TZ, fmt_time, parse_utc, zone
from settings import SAVED_FILE

bp = Blueprint("saved", __name__)


@bp.get("/saved", endpoint="page")
def saved_bookings():
    """Every appointment created in Boostlingo from this computer, newest first."""
    rows = []
    queue = {i.get("appointment_id"): i for i in queued_broadcasts()}
    for e in saved_entries():
        tz = zone(e.get("timezone"))
        start, end = parse_utc(e.get("start")), parse_utc(e.get("end"))
        when = fmt_time(start, tz) if start else "—"
        if start and end:
            when += " – " + clock(end.astimezone(tz))
        saved_at = parse_utc(e.get("saved_at"))
        q = queue.get(e.get("id")) if e.get("broadcast_scheduled") else None
        done_here = bool(e.get("broadcast")) or (q is not None and q.get("status") in ("pending", "sending", "sent"))
        rows.append({**e, "when": when,
                     "can_broadcast": bool(e.get("id")) and not done_here and bool(start) and start > datetime.now(timezone.utc),
                     "can_edit": bool(e.get("id")) and bool(start) and start > datetime.now(timezone.utc),
                     "saved_local": f"{saved_at.astimezone(DAY_TZ):%b} {saved_at.astimezone(DAY_TZ).day}, {clock(saved_at.astimezone(DAY_TZ))}" if saved_at else "",
                     "number": str(e.get("number") or ""), "account": e.get("account") or "", "subject": e.get("subject") or "",
                     "language": e.get("language") or "", "local_notes": e.get("local_notes") or "", "excluded": e.get("excluded") or "", "boostlingo_url": e.get("boostlingo_url") or "",
                     "broadcast": e.get("broadcast") if "broadcast" in e else None, "broadcast_error": e.get("broadcast_error") or "",
                     "queue": q})
    return render_template("saved.html", entries=rows, log_path=str(SAVED_FILE))


@bp.post("/saved/subject", endpoint="subject")
def saved_subject():
    """Change the subject of an appointment created from here, the way Boostlingo's Update Appointment form
    does (e.g. to add the travel pay prefix that was forgotten). The appointment is read first and again
    afterwards: the answer says what Boostlingo now shows, and flags anything other than the subject that
    moved. Interpreters already invited or confirmed stay as they are; a confirmed interpreter may get
    Boostlingo's usual change notice."""
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    saved_id = (request.form.get("id") or "").strip()
    subject = " ".join((request.form.get("subject") or "").split())
    entry = next((e for e in saved_entries() if str(e.get("id")) == saved_id), None) if saved_id.isdigit() else None

    def answer(res: dict, code: int = 200):
        if wants_json:
            return res, code
        return redirect(url_for("saved.page"), code=303)

    if not entry:
        return answer({"ok": False, "error": "That appointment isn't in the saved list."}, 404)
    if not subject:
        return answer({"ok": False, "error": "The subject can't be empty."}, 400)
    res, code = edit_fields(int(saved_id), subject=subject)
    if res.get("ok") and not res.get("unchanged"):
        update_saved(int(saved_id), subject=res["subject"])
    return answer(res, code)


@bp.post("/saved/broadcast", endpoint="broadcast")
def saved_broadcast():
    """Broadcast an appointment created from here that wasn't broadcast at the time. Boostlingo is asked
    first: only an appointment still New (or Draft approval) with nobody invited yet and a start in the
    future is broadcast, so one already broadcast there by hand, scheduled, confirmed or canceled is
    left alone and the page says what Boostlingo shows instead."""
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    saved_id = (request.form.get("id") or "").strip()
    entry = next((e for e in saved_entries() if str(e.get("id")) == saved_id), None) if saved_id.isdigit() else None

    def answer(res: dict, code: int = 200):
        if wants_json:
            return res, code
        return redirect(url_for("saved.page"), code=303)

    if not entry:
        return answer({"ok": False, "error": "That appointment isn't in the saved list."}, 404)
    # Someone asked for by name gets it first (or alone): the name given at save time, else the one in the subject
    requested = entry.get("requested") or ", ".join(checks.requested_names(entry.get("subject") or ""))
    res, code = broadcast_if_new(int(saved_id), "Saved", requested, entry.get("requested_mode") or "",
                                 entry.get("requested_ids") if entry.get("requested") else None)
    if res.get("ok"):
        update_saved(int(saved_id), broadcast=res.get("sent", 0), broadcast_error="",
                     broadcast_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), broadcast_from="saved page")
    return answer(res, code)
