"""Day view: every booking on one day, one line each, with filters that act at once, the checks, possible duplicates,
the risk of going unfilled, and a panel beside the list for the booking picked (its history read on demand)."""

import collections
import json
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, url_for

from appointments import first_wave
from appointments.duplicates import consumer_name, flag_duplicates
from appointments.view import history_summary, summarize
from boostlingo import BoostlingoError
import checks
from core.audit import log_lookup
import fillrisk
from core.timefmt import DAY_TZ, parse_utc, zone
from pages.lookup import home
import services

bp = Blueprint("day", __name__)


SHOW = {
    # Needs attention: active bookings with no interpreter set yet, and active ones the page flagged (a possible
    # duplicate, or a check's warning or note), whatever their state. See needs_attention().
    "needs": ("Needs attention", {"needs", "covered", "other"}),
    "active": ("Active", {"needs", "covered", "other"}),
    "covered": ("Covered", {"covered"}),
    "canceled": ("Canceled", {"canceled"}),
    "archived": ("Archived", {"archived"}),
    "all": ("Everything", {"needs", "covered", "canceled", "archived", "other"}),
}
DEFAULT_SHOW = "needs"   # what the Day view shows with no ?show=: the bookings that still need something done
FORMER_SHOW = {"flagged": "needs"}   # filters merged into another, so saved links keep working


def needs_attention(x: dict) -> bool:
    """No interpreter set yet, or flagged by the page; canceled and archived never. A team pair or the same person later
    that day is only something to know (its tag still shows under Active): a covered booking with nothing else is fine."""
    return x["group"] in SHOW["needs"][1] and (x["group"] == "needs" or any(f["kind"] == "dup" for f in x["flags"]) or bool(x["issues"]))


def mark(x: dict) -> tuple[str, str] | None:
    """The one thing to know about a booking, shown at the end of its line: (pill kind, words). None: its state."""
    if any(f["kind"] == "dup" for f in x["flags"]):
        return "bad", "Possible duplicate"
    if any(i["code"] == first_wave.CODE for i in x["issues"]):
        return "warn", "Not sent to all"
    if x["risk"]:
        return {"high": "bad", "medium": "warn"}.get(x["risk"]["level"], "quiet"), f"{x['risk']['level'].capitalize()} risk · {x['risk']['percent']}%"
    for level, kind in (("warn", "warn"), ("note", "quiet")):
        issue = next((i for i in x["issues"] if i["level"] == level), None)
        if issue:
            return kind, "Not broadcast" if issue["code"] == "not_broadcast" else "Warning" if level == "warn" else "Note"
    if any(f["kind"] == "team" for f in x["flags"]):
        return "quiet", "Team booking"
    return None


def day_args(**changes) -> dict:
    """The current day-view filters with some changed, for links."""
    args = {k: request.args.get(k, "") for k in ("date", "show", "lang", "type", "account", "q")}
    args.update(changes)
    return {k: v for k, v in args.items() if v}


bp.add_app_template_global(day_args, "day_args")   # the Day view's links, for its template


@bp.get("/day", endpoint="view")
def day_view():
    today = datetime.now(DAY_TZ).date()
    try:
        day = date.fromisoformat(request.args.get("date") or "")
    except ValueError:
        day = today
    show = FORMER_SHOW.get(request.args.get("show"), request.args.get("show"))
    show = show if show in SHOW else DEFAULT_SHOW
    lang, typ, account = (request.args.get(k, "") for k in ("lang", "type", "account"))
    q = (request.args.get("q") or "").strip().lower()

    start = datetime(day.year, day.month, day.day, tzinfo=DAY_TZ)
    end = start + timedelta(hours=23, minutes=59, seconds=59)
    try:
        rows = services.client.appointments_between(start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat())
        dicts = services.client.dictionaries()
    except BoostlingoError as exc:
        log_lookup(f"day:{day}", "error")
        return home("", str(exc), 502)

    seen, bookings = set(), []
    for r in rows:
        x = summarize(r, dicts)
        if x["start"] and x["start"].astimezone(DAY_TZ).date() == day and x["number"] not in seen:
            seen.add(x["number"])
            bookings.append((r, x))
    bookings.sort(key=lambda b: (b[1]["start"], b[1]["language_to"], b[1]["number"]))
    duplicates = flag_duplicates(bookings)
    for r, x in bookings:  # the time and mode checks, from the fields the appointment list carries (no description)
        end = parse_utc(r.get("endTime"))
        x["issues"] = [] if x["group"] in ("canceled", "archived") else checks.check_booking(
            start=x["start"], end=end.astimezone(zone(r.get("timezone"))) if end else None, translation_type_id=r.get("translationTypeId"),
            subject=x["subject"], address=x["where"], account=x["account"], copies=None, details_known=False)
        if x["group"] not in ("canceled", "archived"):
            x["issues"] += checks.check_broadcast(state=r.get("state"), in_state=r.get("timeInAppointmentState"), start=x["start"],
                                                  subject=x["subject"], assigned=[n for n, _ in x["assigned"]], now=datetime.now(DAY_TZ))
            x["issues"] += checks.check_details(subject=x["subject"], address=x["where"], suite=None, account=x["account"],
                                                consumer=consumer_name(r), mode=checks.mode_of(r.get("translationTypeId")), details_known=False)
        elif x["group"] == "canceled":
            x["issues"] = checks.check_cancel(state=r.get("state"), state_updated=parse_utc(r.get("appointmentStateUpdatedDate")),
                                              start=x["start"], language=x["language_to"], assigned=[n for n, _ in x["assigned"]])
    same_slot = collections.Counter((x["account"], x["start"], x["end_time"], x["language_to"]) for _, x in bookings)
    for _, x in bookings:  # a long simultaneous booked twice at the same time is the two-interpreter pair, not one alone
        if same_slot[(x["account"], x["start"], x["end_time"], x["language_to"])] > 1:
            x["issues"] = [i for i in x["issues"] if i["code"] != "simultaneous_solo"]
    if day >= today:   # a first broadcast (requested interpreter, preferred gender) that nobody took, and nothing follows
        stalls = first_wave.stalled([r for r, x in bookings if x["group"] == "needs"])
        for r, x in bookings:
            if r.get("id") in stalls:
                x["issues"] = [i for i in x["issues"] if i["code"] != "requested_open"] + [stalls[r["id"]]]
    warned = sum(1 for _, x in bookings if any(i["level"] == "warn" for i in x["issues"]))
    risks = fillrisk.score_open([r for r, x in bookings if x["group"] == "needs"]) if day >= today else {}
    for r, x in bookings:
        x["risk"] = risks.get(r.get("id"))
    at_risk = sum(1 for _, x in bookings if x["risk"] and x["risk"]["level"] == "high")
    items = [x for _, x in bookings]

    counts = {key: sum(1 for x in items if x["group"] in groups) for key, (_, groups) in SHOW.items()}
    counts["needs"] = sum(1 for x in items if needs_attention(x))
    options = {
        "lang": sorted({x["language_to"] for x in items if x["language_to"]}),
        "type": sorted({x["type"] for x in items if x["type"]}),
        "account": sorted({x["account"] for x in items if x["account"]}),
    }

    def keep(x):
        return (x["group"] in SHOW[show][1] and (show != "needs" or x["needs"]) and (not lang or x["language_to"] == lang)
                and (not typ or x["type"] == typ) and (not account or x["account"] == account) and (not q or q in x["text"]))
    now = datetime.now(DAY_TZ)
    now_drawn = day != today
    for (r, x) in bookings:
        x["id"], x["state"] = r.get("id"), r.get("state")
        x["needs"] = needs_attention(x)
        x["text"] = " ".join([x["subject"], x["account"], x["language"], x["where"], x["number"], x["requester"],
                              " ".join(n for n, _ in x["assigned"]), " ".join(i["text"] for i in x["issues"])]).lower()
        x["shown"] = keep(x)
        x["hour"] = x["start"].astimezone(DAY_TZ).strftime("%I %p").lstrip("0")
        x["past"] = day < today or (day == today and x["start"] + timedelta(hours=1) < now)
        x["mark"] = mark(x)
        x["lang_short"] = x["language_to"].split(" - ")[0]   # "Karen", not "Karen - Karen": the line is narrow
        x["language_short"] = " → ".join(part.split(" - ")[0] for part in x["language"].split(" → "))
        x["type_short"] = "Third party" if x["type"].lower().startswith("third party") else x["type"].split(" ")[0]
        x["now_before"] = not now_drawn and x["start"] > now   # today: the "now" line goes before the first one still to start
        now_drawn = now_drawn or x["now_before"]
        for f in x["flags"]:   # a flag goes to the other booking's line; with no script, to its details if that line is hidden
            f["href"] = f"#b-{f['number']}"
    shown = [x for x in items if x["shown"]]
    on_page = {x["number"] for x in shown}
    for x in items:
        for f in x["flags"]:
            if f["number"] not in on_page:
                f["href"] = url_for("lookup.lookup", n=f["number"])
    last = None
    for x in items:   # the hour is written on the first line of each hour that is shown (the script redoes it as it filters)
        x["first_in_hour"] = x["shown"] and x["hour"] != last
        last = x["hour"] if x["shown"] else last

    log_lookup(f"day:{day}", f"{len(items)} bookings")
    return render_template(
        "day.html", day=day, today=today, prev=day - timedelta(days=1), next=day + timedelta(days=1),
        items=items, shown=len(shown), total=len(items), counts=counts, groups=json.dumps({k: sorted(v[1]) for k, v in SHOW.items()}), duplicates=duplicates, warned=warned, at_risk=at_risk, scored=bool(risks), show=show, default_show=DEFAULT_SHOW, SHOW=SHOW, options=options,
        lang=lang, typ=typ, account=account, q=request.args.get("q", ""),
        filtered=bool(lang or typ or account or q),
    )


@bp.get("/day/history/<int:appointment_id>.json", endpoint="history")
def booking_history(appointment_id: int):
    """What happened to one booking, for the panel beside the Day view's list: an HTML fragment. One read."""
    try:
        history = services.client.history(appointment_id)
    except BoostlingoError as exc:
        return jsonify({"ok": False, "error": str(exc), "code": "boostlingo"}), 502
    html = render_template("fragments/day_history.html", lines=history_summary(history, DAY_TZ))
    return jsonify({"ok": True, "html": {"history": html}})
