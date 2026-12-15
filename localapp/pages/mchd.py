"""MCHD batch: the county's interpreter report read from screenshots, coverage checked in HealthTrio, bookings created and broadcast.
Also the HealthTrio pill's own address (/mchd/healthtrio), which every page's header asks.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from flask import Blueprint, render_template, request, url_for
from werkzeug.datastructures import MultiDict

from appointments.duplicates import find_mrn_duplicates
from appointments.groups import follow_group
from appointments.writes import save_all
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.text import text
from core.timefmt import parse_utc
import healthtrio
import mchd
import newform
from pages.table import scan_lock, TABLE_SCAN_MAX_BYTES
from places import PlacesError
import services
import tablescan

bp = Blueprint("mchd", __name__)


# --- MCHD batch ----------------------------------------------------------------------------------
# The county's interpreter report (screenshots/PDFs) -> coverage checked in HealthTrio -> bookings in
# Boostlingo. Rows live in the page; each step sends them back and gets them re-planned. Nothing is kept.

MCHD_BROADCAST_GAP = timedelta(seconds=int(os.environ.get("IRCO_MCHD_BROADCAST_GAP_SECONDS") or 90))   # between a batch's broadcasts
_clinic_places: dict[str, str] = {}


def _mchd_dupe_label(b: dict) -> str:
    """A booking as the possible-duplicates list titles it: the interpreter's start and end (the times compared), then the visit."""
    return (f"{b['date']} {b['start']}–{b['end']} (visit {b['appt_time']}) · {b['clinic']} · {b['first']} {b['last']}"
            f" · MRN {b['mrn']} · {b['language']}")


def _clinic_place(address: str) -> str:
    """The address search's key for a clinic's address (looked up once, then remembered while running)."""
    if address and address not in _clinic_places:
        try:
            hits = services.places.suggest(address, limit=1)
        except PlacesError:
            hits = []
        _clinic_places[address] = hits[0]["key"] if hits else ""
    return _clinic_places.get(address, "")


def _form_options(account_id: int) -> dict[int, dict[str, int]]:
    """The account's multiple-choice questions: field id -> option name -> option id."""
    return {f["fieldId"]: {text(o.get("name") or o.get("value")): o["id"] for o in f.get("options") or [] if o.get("id") is not None}
            for f in services.client.account_form(account_id).get("fields") or []
            if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT and f.get("options")}


def mchd_plan(rows: list[dict]) -> list[dict]:
    """Each report row with its booking: times, account, problems, and the New appointment link."""
    langs = {i["id"]: text(i.get("name")) for i in services.client.dictionaries().get("languages") or [] if i.get("id") and i.get("enabled", True)}
    out = []
    for row in rows:
        row = {k: v for k, v in row.items() if k != "booking"} if isinstance(row, dict) else {}
        b = mchd.plan_booking(row, newform.SCHEDULER_INITIALS)
        if b["query"]:
            query, more = mchd.resolve_ids(b["query"], langs, _clinic_place(b["query"].get("address", "")),
                                           _form_options(b["query"]["account"]))
            b["query"], b["problems"] = query, b["problems"] + more
            b["new_url"] = url_for("new.page") + "?" + urlencode(query, doseq=True)
        out.append({**row, "booking": b})
    mchd.check_groups([r["booking"] for r in out])
    return out


def _mchd_rows() -> list[dict]:
    data = request.get_json(silent=True) or {}
    rows = data.get("rows")
    return [r for r in rows if isinstance(r, dict)][:300] if isinstance(rows, list) else []


@bp.get("/mchd", endpoint="page")
def mchd_page():
    gap = int(MCHD_BROADCAST_GAP.total_seconds())
    return render_template("mchd.html", initials=newform.SCHEDULER_INITIALS, broadcast_at=newform.next_morning("America/Los_Angeles"),
                           broadcast_hour=newform.BROADCAST_HOUR,
                           broadcast_gap=f"{gap // 60} minute{'s' if gap >= 120 else ''}" if gap % 60 == 0 else f"{gap / 60:g} minutes")


@bp.post("/mchd/scan", endpoint="scan")
def mchd_scan():
    """Read the report's screenshots/PDFs (like Table from image) and plan a booking for each row."""
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return {"error": "That's more than 60 MB; send fewer pages at a time."}, 413
    files = [(f.filename or "pasted image", f.read()) for f in request.files.getlist("files") if f]
    files = [(name, data) for name, data in files if data]
    if not files:
        return {"error": "No image or PDF came through."}, 400
    try:
        with scan_lock:
            found = tablescan.scan(files)
        rows = [r for t in found.get("tables") or [] for r in mchd.rows_from_table(t)]
        if not rows:
            return {"error": "No appointments found: is this the Interpreter Scheduling report?", "problems": found.get("problems")}, 422
        report = [{"headers": t.get("headers") or [], "rows": t.get("rows") or [], "sources": t.get("sources") or []}
                  for t in found.get("tables") or []]   # the report as read, for copying names from
        return {"rows": mchd_plan(rows), "report": report, "previews": found.get("previews") or [], "problems": found.get("problems") or []}
    except tablescan.ScanError as exc:
        return {"error": str(exc)}, 422
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@bp.post("/mchd/plan", endpoint="plan")
def mchd_replan():
    """Plan the rows again after an edit (a cell, gender, requested interpreter, coverage, group).
    With {"suggest_groups": true}, back-to-back appointments are put in groups first."""
    try:
        rows = _mchd_rows()
        if (request.get_json(silent=True) or {}).get("suggest_groups"):
            labels = mchd.suggest_groups([r["booking"] for r in mchd_plan(rows)])
            for row, label in zip(rows, labels):
                row["group"] = label
        return {"rows": mchd_plan(rows)}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@bp.post("/mchd/healthtrio", endpoint="healthtrio")
def mchd_healthtrio():
    """{"action": "open"} opens the HealthTrio sign-in window; {"action": "check"} exercises the session (a fetch
    from inside the tab) and reports; anything else reports from the window's tabs alone."""
    data = request.get_json(silent=True) or {}
    if data.get("action") == "open":
        return services.healthtrio.open()
    if data.get("action") == "check":
        services.healthtrio.ping()
    return services.healthtrio.status()


@bp.post("/mchd/coverage", endpoint="coverage")
def mchd_coverage():
    """Check one row's coverage in HealthTrio as of its visit date, and plan it again."""
    rows = _mchd_rows()
    if len(rows) != 1:
        return {"error": "Send one row."}, 400
    row = rows[0]
    first, last = mchd.split_name(row.get("patient", ""))
    clinic = mchd.clinic_for(row.get("dept", ""))
    day = mchd.parse_date(row.get("date", ""))
    if not day:
        return {"error": "The row has no visit date."}, 400
    try:
        cov = services.healthtrio.lookup(re.sub(r"\s", "", row.get("medicaid") or "").upper(), day, last,
                                       mchd.parse_date(row.get("dob", "")), bool(clinic and clinic.dental))
    except healthtrio.NotSignedIn as exc:
        return {"error": str(exc), "signed_out": True}, 409
    except healthtrio.HealthTrioError as exc:
        return {"error": str(exc)}, 502
    except Exception as exc:  # noqa: BLE001  (a page that didn't look as expected)
        log_lookup("healthtrio", f"{type(exc).__name__}")
        return {"error": f"HealthTrio lookup failed ({type(exc).__name__})."}, 502
    row["coverage"] = cov
    try:
        return {"rows": mchd_plan([row])}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@bp.post("/mchd/save", endpoint="save")
def mchd_save():
    """Create the chosen rows in Boostlingo, each through the New appointment form's own build, after the
    page has shown possible duplicates (acknowledge). Rows with problems aren't sent. With broadcast_when
    "later", each one's broadcast is queued for broadcast_at (local time) instead of sent right away, as on
    the New appointment page; the form's own build checks the time and moves one that has passed."""
    data = request.get_json(silent=True) or {}
    when = {"broadcast_when": "later" if data.get("broadcast_when") == "later" else "now",
            "broadcast_at": str(data.get("broadcast_at") or "").strip()}
    try:
        planned = mchd_plan(_mchd_rows())
        ready, skipped = [], []
        for r in planned:
            b = r["booking"]
            label = f"{b['date']} {b['appt_time']} · {b['clinic']} · {b['first']} {b['last']} · {b['language']}"
            if b["problems"] or not b["query"]:
                skipped.append({"label": label, "error": "; ".join(b["problems"]) or "Nothing to book."})
            else:
                ready.append((b, label))
        # In a group, the earliest ready appointment is broadcast; the others are held for its interpreter.
        firsts: dict[str, dict] = {}
        for b, _ in sorted(ready, key=lambda x: x[0]["visit_at"]):
            if b["group"]:
                firsts.setdefault(b["group"], b)
        held = {id(b) for b, _ in ready if b["group"] and firsts[b["group"]] is not b}
        items = []
        for b, label in ready:
            query = dict(b["query"], **when)
            if id(b) in held:
                query.update(broadcast="", auto_broadcast="off")
            ctx = newform.build(services.client, services.places, MultiDict(list(query.items())))
            if ctx.get("pick") or ctx.get("missing"):
                skipped.append({"label": label, "error": "Still missing: " + ", ".join(ctx.get("missing") or ["account"])})
                continue
            items.append((ctx, label, b))
        if not items:
            return {"results": [], "skipped": skipped}
        if not data.get("acknowledge"):
            groups = find_mrn_duplicates([(p, b["mrn"], _mchd_dupe_label(b)) for ctx, _, b in items for p in ctx["payloads"]])
            if groups:
                return {"needs_ack": True, "duplicates": groups, "skipped": skipped}
        results = []
        saved: dict[str, list[tuple[dict, dict]]] = {}   # group -> (booking, result), the first one first
        # Broadcasts go out one at a time, MCHD_BROADCAST_GAP apart: from now (the first one right away), or
        # from the chosen time. All but an immediate first are queued (see Broadcasts in the header).
        slot, last_due = 0, None
        for ctx, label, b in sorted(items, key=lambda x: (id(x[2]) in held, x[2]["visit_at"])):
            broadcast_at = ctx.get("broadcast_at_utc")
            if ctx.get("broadcast"):
                if broadcast_at:
                    due = parse_utc(broadcast_at) + slot * MCHD_BROADCAST_GAP
                else:   # saving takes a while, so each one is spaced from the last, never from a time already past
                    now = datetime.now(timezone.utc)
                    due = now if last_due is None else max(now, last_due + MCHD_BROADCAST_GAP)
                if broadcast_at or last_due is not None:
                    broadcast_at = due.strftime("%Y-%m-%dT%H:%M:%SZ")
                slot, last_due = slot + 1, due
            got = save_all(ctx["payloads"], [label] * len(ctx["payloads"]), broadcast=bool(ctx.get("broadcast")),
                            requested=ctx.get("requested") or "", broadcast_at=broadcast_at)
            for r in got:
                if b["group"]:
                    r["group"] = b["group"]
                    r["held"] = id(b) in held
                    saved.setdefault(b["group"], []).append((b, r))
            results += got
        for label, members in saved.items():
            follow_group(label, members)
        for n, r in enumerate(results, start=1):
            r["n"] = n
        return {"results": results, "skipped": skipped}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
