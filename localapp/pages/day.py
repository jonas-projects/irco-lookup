"""Day view: every booking on one day by hour, with counts, filters, possible duplicates and warnings."""

import collections
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, render_template, request, url_for

from appointments.duplicates import consumer_name, flag_duplicates
from appointments.view import summarize
from boostlingo import BoostlingoError
import checks
from core.audit import log_lookup
from core.timefmt import DAY_TZ, parse_utc, zone
from pages.lookup import home
import services

bp = Blueprint("day", __name__)


SHOW = {
    "active": ("Active", {"needs", "covered", "other"}),
    "needs": ("Needs attention", {"needs"}),
    "covered": ("Covered", {"covered"}),
    "canceled": ("Canceled", {"canceled"}),
    "archived": ("Archived", {"archived"}),
    "flagged": ("Flagged", {"needs", "covered", "other"}),
    "all": ("Everything", {"needs", "covered", "canceled", "archived", "other"}),
}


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
    show = request.args.get("show") if request.args.get("show") in SHOW else "active"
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
    warned = sum(1 for _, x in bookings if any(i["level"] == "warn" for i in x["issues"]))
    items = [x for _, x in bookings]

    counts = {key: sum(1 for x in items if x["group"] in groups) for key, (_, groups) in SHOW.items()}
    counts["flagged"] = sum(1 for x in items if x["flags"] or x["issues"])
    options = {
        "lang": sorted({x["language_to"] for x in items if x["language_to"]}),
        "type": sorted({x["type"] for x in items if x["type"]}),
        "account": sorted({x["account"] for x in items if x["account"]}),
    }

    def keep(x):
        haystack = " ".join([x["subject"], x["account"], x["language"], x["where"], x["number"], x["requester"],
                             " ".join(n for n, _ in x["assigned"]), " ".join(i["text"] for i in x["issues"])]).lower()
        return (x["group"] in SHOW[show][1] and (show != "flagged" or x["flags"] or x["issues"]) and (not lang or x["language_to"] == lang)
                and (not typ or x["type"] == typ) and (not account or x["account"] == account) and (not q or q in haystack))
    shown = [x for x in items if keep(x)]
    on_page = {x["number"] for x in shown}
    for x in shown:  # a flag links to the other booking on this page when it's shown, else to its details
        for f in x["flags"]:
            f["href"] = f"#b-{f['number']}" if f["number"] in on_page else url_for("lookup.lookup", n=f["number"])

    hours = []
    for x in shown:
        label = x["start"].astimezone(DAY_TZ).strftime("%I %p").lstrip("0")
        if not hours or hours[-1][0] != label:
            hours.append((label, []))
        hours[-1][1].append(x)

    log_lookup(f"day:{day}", f"{len(items)} bookings")
    return render_template(
        "day.html", day=day, today=today, prev=day - timedelta(days=1), next=day + timedelta(days=1),
        hours=hours, shown=len(shown), total=len(items), counts=counts, duplicates=duplicates, warned=warned, show=show, SHOW=SHOW, options=options,
        lang=lang, typ=typ, account=account, q=request.args.get("q", ""),
        filtered=bool(lang or typ or account or q),
    )
