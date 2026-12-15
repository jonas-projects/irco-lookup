"""The /save page: paste a payload copied from the New appointment preview, check it, confirm, create it."""

import json
from datetime import datetime, timedelta, timezone

from flask import Blueprint, render_template, request

from appointments.duplicates import find_duplicates
from appointments.view import name_of, names
from appointments.writes import save_all
from boostlingo import BoostlingoError
from core.text import text
from core.timefmt import clock, fmt_time, PACIFIC, parse_utc, zone
import newform
import services
import settings

bp = Blueprint("save", __name__)


@bp.context_processor
def _words():
    """For the page's hint: how long a requested interpreter has an appointment before everyone else."""
    waits = [hours for _, hours in settings.REQUESTED_FIRST_STEPS]
    return {"requested_hours": newform.hours_span(waits), "requested_rule": newform.requested_first_rule()}


def _payloads_from_text(text: str) -> list[dict]:
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"That isn't valid JSON: {exc}")
    items = parsed if isinstance(parsed, list) else [parsed]
    if not items or not all(isinstance(p, dict) for p in items):
        raise ValueError("Expected one appointment object, or a list of them.")
    for p in items:
        if "startTime" not in p or "clientCompanyId" not in p:
            raise ValueError("Each appointment needs at least startTime and clientCompanyId; this doesn't look like the preview's payload.")
    return items


def _payload_summary(items: list[dict]) -> list[dict]:
    dicts = services.client.dictionaries()
    langs = names(dicts, "languages")
    out = []
    for p in items:
        start, end = parse_utc(p.get("startTime")), parse_utc(p.get("endTime"))
        tz = zone(p.get("timezone"))
        when = fmt_time(start, tz) if start else "No start time"
        if start and end:
            when += " – " + clock(end.astimezone(tz))
        detail = " · ".join(x for x in [
            text(p.get("clientCompanyName")), name_of(langs, p.get("languageToId")), text(p.get("subject")),
            "with consumer" if p.get("consumer") else "", f"{len(p.get('invitees') or [])} invitees" if p.get("invitees") else ""] if x)
        out.append({"when": when, "detail": detail})
    return out


@bp.route("/save", methods=["GET", "POST"], endpoint="page")
def save_payload():
    """Paste a payload copied from the preview, see what it holds, confirm, and create it in Boostlingo."""
    payload_text = (request.form.get("payload") or "").strip() if request.method == "POST" else ""
    if request.method == "GET" or not payload_text:
        return render_template("save.html", payload_text=payload_text, error=None if request.method == "GET" else "Paste the payload first.",
                               broadcast_at=newform.next_morning("America/Los_Angeles"))
    try:
        items = _payloads_from_text(payload_text)
    except ValueError as exc:
        return render_template("save.html", payload_text=payload_text, error=str(exc)), 400
    broadcast = request.form.get("broadcast") == "1"
    requested = (request.form.get("requested") or "").strip()
    broadcast_when = "later" if request.form.get("broadcast_when") == "later" else "now"
    broadcast_at = (request.form.get("broadcast_at") or "").strip() or newform.next_morning("America/Los_Angeles")
    broadcast_at_utc = None
    if broadcast_when == "later":
        at = newform.local_datetime(broadcast_at, PACIFIC)
        if not at or at <= datetime.now(timezone.utc) + timedelta(minutes=1):
            broadcast_at = newform.next_morning("America/Los_Angeles")
            at = newform.local_datetime(broadcast_at, PACIFIC)
        broadcast_at_utc = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        summary = _payload_summary(items)
        labels = [f"{b['when']} · {b['detail']}" for b in summary]
        if request.form.get("confirm") != "1" or (request.form.get("acknowledge") != "1" and find_duplicates(items, labels)):
            return render_template("save.html", payload_text=payload_text, summary=summary, broadcast=broadcast, requested=requested,
                                   broadcast_when=broadcast_when, broadcast_at=broadcast_at, duplicates=find_duplicates(items, labels))
        results = save_all(items, labels, broadcast=broadcast, requested=requested, broadcast_at=broadcast_at_utc)
    except BoostlingoError as exc:
        return render_template("save.html", payload_text=payload_text, error=str(exc)), 502
    return render_template("save.html", results=results)
