"""New appointment: Boostlingo's form rebuilt (newform.py builds it), the paste box, and Save to Boostlingo."""

from urllib.parse import parse_qsl, urlencode

from flask import Blueprint, redirect, render_template, request, url_for
from werkzeug.datastructures import MultiDict

from appointments.duplicates import find_duplicates
from appointments.view import name_of, names
from appointments.requesters import past_interpreters, past_phones
from appointments.watches import DEFAULT_UNFILLED_HOURS, KINDS as WATCH_KINDS
from appointments.writes import preview_broadcast, save_all
from boostlingo import BoostlingoError
import careoregon
from careoregon import careoregon_coverage
from core.audit import log_lookup
from core.text import split_unit
import healthtrio
import intake
import interpreter_names
import newform
from pages.lookup import home
import paste
import services
from settings import APP_ROLE, BASE_URL

bp = Blueprint("new", __name__)


@bp.context_processor
def _watch_choices() -> dict:
    """What the "Add to Watches" step under the save results offers (the Watches page's own choices)."""
    return {"watch_kinds": WATCH_KINDS, "watch_hours": f"{DEFAULT_UNFILLED_HOURS:g}"}


# --- New appointment (mirror) -----------------------------------------------------------

BOOSTLINGO_FORM_URL = f"{BASE_URL}/ng/#/app/{APP_ROLE}/(scheduling_new/calendar//workspaceOverlay:workspace/appointment/form)"


@bp.get("/new", endpoint="page")
def new_appointment():
    """Boostlingo's New Appointment form, mirrored: the same sections, lists and defaults, and the
    payload it would save, built from the query string. Read-only: nothing is sent to Boostlingo."""
    try:
        ctx = newform.build(services.client, services.places, request.args)
    except BoostlingoError as exc:
        return home("", str(exc), 502)
    if not ctx["pick"]:
        log_lookup(f"new:{ctx['account']['id']}", "preview")
    return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_left=request.args.getlist("_left"), **ctx)


@bp.get("/new.json", endpoint="state")
def new_appointment_json():
    """The form's dependent parts for the page script: onsite types, service classifications,
    consumer and location matches, computed end time, what's missing, the summary and the payload."""
    try:
        ctx = newform.build(services.client, services.places, request.args)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    if ctx["pick"]:
        return {"error": "Choose an account first."}, 400
    return newform.as_json(ctx)


@bp.get("/new/duplicates.json", endpoint="duplicates")
def new_duplicates_json():
    """Possible duplicates for the form's current state (the page asks as dates, times or account change)."""
    try:
        ctx = newform.build(services.client, services.places, request.args)
        if ctx["pick"]:
            return {"groups": []}
        return {"groups": find_duplicates(ctx["payloads"], ctx["payload_labels"])}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@bp.post("/new/paste", endpoint="paste")
def new_appointment_paste():
    """Fill the New appointment form from pasted text: the intake skill's request JSON (names, resolved
    here) or a payload copied from the preview (ids, mapped back). Lands on the usual form, editable."""
    text = request.form.get("payload") or ""
    try:
        parsed = paste.parse(text)
        what = paste.kind(parsed)
        if what == "payload":
            items = parsed if isinstance(parsed, list) else [parsed]
            query, left = paste.query_from_payload(items)
        else:
            flags: list[str] = []
            coverage = careoregon_coverage(text, parsed, flags, "paste:careoregon")   # a CareOregon request: coverage checked in HealthTrio
            query, left = paste.query_from_request(parsed, services.client, services.places)
            if coverage:
                query.update(coverage.get("query") or {})
                left = flags + left
    except paste.PasteError as exc:
        return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_error=str(exc), paste_text=text,
                               **newform.account_picker(services.client, request.args)), 400
    except intake.IntakeError as exc:  # the request's account couldn't be resolved
        return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_error=str(exc), paste_text=text,
                               **newform.account_picker(services.client, request.args)), 400
    except BoostlingoError as exc:
        return home("", str(exc), 502)
    query = {k: v for k, v in query.items() if v not in (None, "", [])}
    if left:
        query["_left"] = left
    log_lookup(f"paste:{query.get('account')}", what)
    return redirect(url_for("new.page") + "?" + urlencode(query, doseq=True), code=303)


@bp.post("/new/coverage", endpoint="coverage")
def new_coverage():
    """A CareOregon client's coverage on a day, for `intake.py --coverage` (the intake skill): read from the
    HealthTrio window you are signed in to, like the paste box's check. It never opens the window or signs in.
    The client's details come in the JSON body, never in the address."""
    data = request.get_json(silent=True) or {}
    try:
        cov = careoregon.coverage_on(str(data.get("member") or ""), str(data.get("last") or ""), str(data.get("dob") or ""),
                                     str(data.get("date") or ""), bool(data.get("dental")))
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "code": "details"}, 400
    except healthtrio.NotSignedIn as exc:
        return {"ok": False, "error": str(exc), "code": "sign_in"}, 409
    except Exception as exc:  # noqa: BLE001  (HealthTrio's page changed, the window went away)
        log_lookup("skill:careoregon", f"{type(exc).__name__}")
        return {"ok": False, "error": f"HealthTrio lookup failed: {exc}", "code": "healthtrio"}, 502
    return {"ok": True, "coverage": cov}


@bp.post("/new/save", endpoint="save")
def new_appointment_save():
    """Create the form's appointment(s) in Boostlingo. The page sends its own query string; the payloads
    are rebuilt here from it, so what's saved is exactly what the preview showed."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "")
    if not query:
        return {"error": "Nothing to save."}, 400
    args = MultiDict(parse_qsl(query, keep_blank_values=True))
    # What is saved is what the page showed. The page always says whether to broadcast and when; a query that doesn't
    # (a page left open from before those defaults, a script) gets neither default: no broadcast, and not later.
    args.setdefault("broadcast", "0")
    args.setdefault("broadcast_when", "now")
    try:
        ctx = newform.build(services.client, services.places, args)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    if ctx["pick"]:
        return {"error": "Choose an account first."}, 400
    if ctx["missing"]:
        return {"error": "Still missing: " + ", ".join(ctx["missing"])}, 400
    labels = ctx["payload_labels"]
    if not data.get("acknowledge"):  # the page sends this once the scheduler has seen the possible duplicates
        groups = find_duplicates(ctx["payloads"], labels)
        if groups:
            return {"needs_ack": True, "duplicates": groups}
    return {"results": save_all(ctx["payloads"], labels, broadcast=bool(ctx.get("broadcast")), requested=ctx.get("requested") or "",
                                 broadcast_at=ctx.get("broadcast_at_utc"), mode=ctx.get("requested_choice") or "",
                                 requested_ids=interpreter_names.ids_of(ctx.get("requested_ids")), local_notes=ctx.get("local_notes") or "",
                                 excluded=ctx.get("excluded") or "", excluded_ids=interpreter_names.ids_of(ctx.get("excluded_ids")))}


@bp.get("/new/broadcast-preview.json", endpoint="broadcast_preview")
def new_broadcast_preview_json():
    """For the save step, before anything is created: about how many interpreters the broadcast would invite, as an
    HTML fragment (appointments.writes.preview_broadcast; bookings of the same account, language, type and gender
    preference share one line). Reads Boostlingo only; empty when the form doesn't broadcast."""
    try:
        ctx = newform.build(services.client, services.places, request.args)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    if ctx["pick"] or not ctx.get("broadcast"):
        return {"html": ""}
    lines, seen = [], set()
    for payload, label in zip(ctx["payloads"], ctx["payload_labels"]):
        key = tuple(payload.get(k) for k in ("clientCompanyId", "languageToId", "translationTypeId", "genderPreferenceId"))
        if key not in seen:
            seen.add(key)
            lines.append((label, preview_broadcast(payload, ctx.get("requested") or "", ctx.get("requested_mode") or "",
                                                   interpreter_names.ids_of(ctx.get("requested_ids")), ctx.get("excluded") or "",
                                                   interpreter_names.ids_of(ctx.get("excluded_ids")))))
    return {"html": render_template("fragments/broadcast_preview.html", lines=lines)}


@bp.get("/new/interpreters.json", endpoint="interpreters")
def new_interpreters_json():
    """Who in Boostlingo the Requested interpreter box means: for each name in it, the closest active interpreters
    (those who have worked for the requester, then those listed for the booking's language, first), one picked when
    that is clear, as a fragment to show under the box, and the picked ids ("ids": "123,456") for the form. ids: the
    picks already on the form, which stay. account and requester (the Requested interpreter box sends them; Don't
    invite doesn't): an "Ana" that fits several is settled by who has worked for this requester before
    (appointments.requesters.past_interpreters). Reads Boostlingo's interpreter list, kept for a few hours, and the
    requester's appointments; nothing is saved."""
    requested = request.args.get("requested") or ""
    if not interpreter_names.split_names(requested):
        return {"html": "", "ids": ""}
    language = newform.to_int(request.args.get("lang_to"))
    try:
        people = services.client.interpreters()
        speaks = {p["id"] for p in services.client.interpreters(language)} if language else set()
        language_name = name_of(names(services.client.dictionaries(), "languages"), language).split(" - ")[0] if language else ""
    except BoostlingoError as exc:
        return {"error": f"Couldn't read Boostlingo's interpreters: {exc}"}, 502
    account_id, requester_id = newform.to_int(request.args.get("account")), newform.to_int(request.args.get("requester"))
    try:
        worked = past_interpreters(account_id, requester_id) if account_id and requester_id else {}
    except BoostlingoError:
        worked = {}   # a hint only: the names are matched without it
    kept = set(interpreter_names.ids_of(request.args.get("ids")))
    matches = interpreter_names.match(requested, people, speaks, worked)
    for m in matches:   # a pick the scheduler made stays while the name does
        m["chosen"] = next((o["id"] for o in m["options"] if o["id"] in kept), m["picked"])
    return {"html": render_template("_requested_picks.html", matches=matches, language=language_name),
            "ids": interpreter_names.ids_text(m["chosen"] for m in matches if m["chosen"])}


@bp.get("/new/requesters.json", endpoint="requesters")
def new_requesters_json():
    """The account's requesters, re-read from Boostlingo (for the Refresh button after adding someone)."""
    account_id = newform.to_int(request.args.get("account"))
    if not account_id:
        return {"error": "No account."}, 400
    try:
        people = services.client.requesters(account_id, fresh=True)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    rows = sorted(({"id": r.get("id"), "name": newform.label_of(r) or newform.to_str(r.get("email")), "email": newform.to_str(r.get("email"))}
                   for r in people if r.get("id") and not r.get("disabled")), key=lambda r: r["name"].lower())
    return {"requesters": [[r["id"], r["name"] + (f" · {r['email']}" if r["email"] else "")] for r in rows]}


@bp.get("/new/requester-phones.json", endpoint="requester_phones")
def new_requester_phones_json():
    """The phone numbers this requester gave on their latest appointments, offered under the phone question."""
    account_id, requester_id = newform.to_int(request.args.get("account")), newform.to_int(request.args.get("requester"))
    if not account_id or not requester_id:
        return {"phones": [], "looked_at": 0}
    try:
        return past_phones(account_id, requester_id)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@bp.get("/new/places.json", endpoint="places")
def new_places_json():
    """Address suggestions for the Location box: the account's saved locations (onsite only), then real
    places from Google Places (with GOOGLE_MAPS_API_KEY) or the US Census geocoder. Typed text is never
    saved as an address; one of these has to be picked. An apartment or unit typed into the address is not
    part of any place: the places are looked up without it, and it comes back as "unit" for the Suite/Room # box."""
    text, unit = split_unit((request.args.get("q") or "").strip())
    account_id = newform.to_int(request.args.get("account"))
    onsite = request.args.get("onsite") == "1"
    if len(text) < 3 or not account_id:
        return {"suggestions": [], "provider": services.places.provider, "unit": unit}
    try:
        suggestions = newform.place_candidates(services.client, services.places, text, account_id, onsite)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    return {"suggestions": suggestions, "provider": services.places.provider, "unit": unit}
