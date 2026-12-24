"""Editing an existing appointment with the New appointment form.

The appointment is loaded the way Boostlingo's Update Appointment form loads it (Boostlingo.edit_model) and turned
into the New appointment form's query string (edit_query), so the Edit page reuses newform.build unchanged: the same
fields, preview, checks and warnings. Only what the scheduler changed is sent back: changes() compares what the form
would now save with the appointment as Boostlingo has it, field by field, and save() posts those changes alone through
Boostlingo.edit_payload, the trimmed body the Update form posts.

Not every kind of change has been checked against what Boostlingo's own form sends. VERIFIED lists the kinds that
have; the page shows any other change but save() refuses it with a sentence saying so, until it is verified.

Every write uses the confirm protocol: save() without confirm answers needs_confirm and the sentence of what will be
written; with confirm it writes.
"""

from __future__ import annotations

import time
from datetime import timedelta

from appointments.writes import refusal_text
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.ids import NEEDS_ATTENTION, SCHEDULED
from core.text import phone_key, text
from core.timefmt import clock, day_label, parse_utc, zone
import newform
import paste
import services

EDITABLE_STATES = NEEDS_ATTENTION | {SCHEDULED}   # Draft approval, New, Broadcasted, Confirm, Scheduled
CURRENT_PLACE = "current"                         # the form's place key for "the address the appointment already has"

# The kinds of change whose edit body has been checked against Boostlingo's own Update form: on 2026-12-17 the form's own
# posts were captured on test bookings (output/edit-capture) and edit_payload matched them key for key. Any other change
# is shown but not saved; a kind joins this list once a real form save of it has been captured and matched.
VERIFIED = {"subject", "description", "notes", "recordId", "clientAccountId", "languageFromId", "languageToId", "translationTypeId",
            "genderPreferenceId", "appointmentTypeId", "serviceTypeId", "serviceSubTypeId", "numberOfInterpreters", "priorityId",
            "specialPriority", "interpreterPriorityId", "interpreterSpecialPriority", "time", "location", "unit", "consumer",
            "consumer_details", "field", "initials"}
# Not yet captured: a saved location of the account, the time zone, the auto-broadcast and auto-confirm switches, the
# rates and the invite list itself (the list is sent back as it stands; changing it here isn't), and a time change on
# an appointment an interpreter is already on.
# Boostlingo's form asks before saving a change to these on a New appointment ("Editing critical fields for a New
# appointment may roll back the appointment status to a draft state", and the rates may be recalculated):
CRITICAL = {"time", "clientAccountId", "consumer", "consumer_details", "field", "translationTypeId", "genderPreferenceId",
            "serviceTypeId", "languageToId", "languageFromId"}

# Top-level properties the form can change, with the label the page shows. Ids are compared as ids, text as text.
SCALARS = [
    ("subject", "Subject"), ("description", "Description"), ("notes", "Notes for PM"), ("recordId", "Record id"),
    ("clientAccountId", "Requester"), ("languageFromId", "Language from"), ("languageToId", "Language"),
    ("translationTypeId", "Communication type"), ("genderPreferenceId", "Gender preference"),
    ("appointmentTypeId", "Appointment type"), ("serviceTypeId", "Service delivery"), ("serviceSubTypeId", "Service sub-type"),
    ("numberOfInterpreters", "Number of interpreters"), ("priorityId", "Priority"), ("specialPriority", "Special priority"),
    ("interpreterPriorityId", "Interpreter priority"), ("interpreterSpecialPriority", "Interpreter special priority"),
    ("timezone", "Time zone"), ("autoBroadcastingEnabled", "Auto broadcast"), ("autoConfirmEnabled", "Auto confirm"),
]
IDS = {"clientAccountId", "languageFromId", "languageToId", "translationTypeId", "genderPreferenceId", "appointmentTypeId",
       "serviceTypeId", "serviceSubTypeId", "numberOfInterpreters", "priorityId", "interpreterPriorityId"}
PLACE_KEYS = ("companyAccountLocationId", "placeId", "addressLine1", "city", "state", "zipCode")
CONSUMER_KEYS = [("consumerTypeId", "type"), ("firstName", "first name"), ("lastName", "last name"), ("phone", "phone"),
                 ("mobilePhone", "mobile"), ("email", "email"), ("mrn", "MRN"), ("pmi", "PMI"), ("employer", "employer"),
                 ("birthDate", "date of birth"), ("incidentDate", "incident date"), ("canContact", "can contact")]


class EditError(Exception):
    """An appointment that can't be opened or saved here, with one sentence saying why."""


# --- loading ---------------------------------------------------------------------------------

class CurrentPlace:
    """The address search, with one more key: CURRENT resolves to the location the appointment already has, so an
    address nobody changed goes back exactly as it was (no new search, no lost saved location)."""

    def __init__(self, places, location: dict | None):
        self._places = places
        self._location = dict(location) if location else None

    def resolve(self, key):
        if key == CURRENT_PLACE:
            return dict(self._location) if self._location else None
        return self._places.resolve(key)

    def __getattr__(self, name):
        return getattr(self._places, name)


def appointment_id(number: str) -> int:
    """Boostlingo's id for an appointment number (or an id given as such)."""
    number = str(number or "").strip()
    if not number.isdigit():
        raise EditError("That isn't an appointment number.")
    if len(number) <= 9:   # an id; appointment numbers are 13 digits
        return int(number)
    try:
        record = services.client.find_appointment(number)
    except BoostlingoError as exc:
        raise EditError(f"Couldn't read the appointment in Boostlingo: {exc}")
    if not record or not record.get("id"):
        raise EditError(f"Boostlingo has no appointment {number}.")
    return int(record["id"])


def edit_query(model: dict) -> dict:
    """The New appointment form's query for this appointment, holding every value it has, so the form's defaults never
    stand in for one: a key left out would be filled with the account's default and look like a change."""
    q, _notes = paste.query_from_payload([model])
    for key in [k for k in q if k.startswith("rec_")] + ["recurrence", "copies"]:   # one occurrence is edited
        q.pop(key, None)
    for key, param in (("languageFromId", "lang_from"), ("languageToId", "lang_to"), ("genderPreferenceId", "gender"),
                       ("appointmentTypeId", "appointment_type"), ("serviceTypeId", "service_type"), ("serviceSubTypeId", "sub_type"),
                       ("priorityId", "priority"), ("interpreterPriorityId", "interpreter_priority"), ("numberOfInterpreters", "interpreters")):
        q[param] = "" if model.get(key) is None else model.get(key)
    if model.get("clientAccountId") in (None, 0, -1):
        q.pop("requester", None)
    loc = model.get("location") or {}
    if loc:
        q["place"] = CURRENT_PLACE
        q["place_q"] = text(loc.get("displayName") or loc.get("streetAddress") or loc.get("name"))
        q["suite"] = text(loc.get("addressLine2"))
    consumer = model.get("consumer") or {}
    if consumer and consumer.get("canContact") is False:
        q["c_can_contact"] = "0"
    q["broadcast"] = "0"   # the Edit page offers its own broadcast, for one still New
    return q


class Args:
    """Form values as newform.build reads them (get, getlist, in), from a dict whose values are one value or a list."""

    def __init__(self, query: dict):
        self._values = {k: [("" if x is None else str(x)) for x in (v if isinstance(v, list) else [v])] for k, v in (query or {}).items()}

    def get(self, key, default=None):
        values = self._values.get(key)
        return values[0] if values else default

    def getlist(self, key) -> list[str]:
        return list(self._values.get(key) or [])

    def __contains__(self, key) -> bool:
        return key in self._values


def as_args(query):
    """A query (a dict, or the request's own MultiDict) as the form values newform.build reads."""
    return query if hasattr(query, "getlist") else Args(query)


def form(model: dict, args) -> dict:
    """newform.build for this appointment and these form values, with the Edit page's own reading of a few parts."""
    ctx = newform.build(services.client, CurrentPlace(services.places, model.get("location")), as_args(args))
    if ctx.get("pick"):
        raise EditError("The form lost the appointment's account; open the appointment again.")
    census = "Address matched by the US Census geocoder"
    ctx["notes_list"] = [n for n in ctx.get("notes_list") or [] if not (n.startswith(census) and ctx.get("place") == CURRENT_PLACE)]
    return ctx


# --- what changed ----------------------------------------------------------------------------

def _same_text(a, b) -> bool:
    return " ".join(text(a).split()) == " ".join(text(b).split())


def _same_id(a, b) -> bool:
    return (a or None) == (b or None) or text(a) == text(b)


def _minutes(iso) -> int | None:
    """An ISO duration ("PT1H30M", "PT2H", "01:30:00") in minutes."""
    value = text(iso).upper()
    if not value:
        return None
    if value.startswith("PT"):
        hours = minutes = 0
        rest = value[2:]
        if "H" in rest:
            h, rest = rest.split("H", 1)
            hours = int(float(h or 0))
        if "M" in rest:
            m, rest = rest.split("M", 1)
            minutes = int(float(m or 0))
        return hours * 60 + minutes
    parts = value.split(":")
    if len(parts) >= 2 and all(p.isdigit() for p in parts[:2]):
        return int(parts[0]) * 60 + int(parts[1])
    return None


def _same_phone(a, b) -> bool:
    return phone_key(a) == phone_key(b) if (text(a) or text(b)) else True


def _field_value(value):
    """A custom field's answer in one shape: a one-item list is its item; ids and text compare as text."""
    if isinstance(value, list):
        value = value[0] if len(value) == 1 else sorted(text(v) for v in value)
    return text(value) if not isinstance(value, list) else value


def _names(ctx: dict) -> dict:
    """Names for the ids the form deals in, to write the changes in words."""
    dicts = services.client.dictionaries()
    tt = {t.get("id"): text(t.get("displayName") or t.get("name")) for t in dicts.get("translationTypes") or [] if isinstance(t, dict)}
    return {
        "clientAccountId": {r["id"]: r["name"] for r in ctx.get("requesters") or []},
        "languageFromId": dict(ctx.get("languages") or []), "languageToId": dict(ctx.get("languages") or []),
        "genderPreferenceId": dict(ctx.get("genders") or []), "appointmentTypeId": dict(ctx.get("appointment_types") or []),
        "serviceTypeId": dict(ctx.get("service_types") or []), "serviceSubTypeId": dict(ctx.get("sub_types") or []),
        "priorityId": dict(ctx.get("priorities") or []), "interpreterPriorityId": dict(ctx.get("priorities") or []),
        "translationTypeId": tt,
    }


def _shown(key: str, value, names: dict) -> str:
    if value in (None, "", 0) and key in IDS:
        return "none"
    if key in names:
        return names[key].get(value) or names[key].get(newform.to_int(value)) or text(value)
    if isinstance(value, bool):
        return "on" if value else "off"
    return text(value) or "none"


def _when(ctx_or_model_start, duration_min, tz) -> str:
    start = parse_utc(ctx_or_model_start)
    if not start:
        return "none"
    local = start.astimezone(zone(tz))
    end = local + timedelta(minutes=duration_min or 0)
    return f"{day_label(local)} {clock(local)} - {clock(end)}"


def changes(model: dict, ctx: dict) -> list[dict]:
    """What saving the form would change in the appointment, field by field: each {kind, label, was, now, verified}
    plus what edit_payload needs ("set": top-level properties, "fields": custom fields by id)."""
    built = (ctx.get("payloads") or [{}])[0]
    names = _names(ctx)
    out: list[dict] = []

    def add(kind, label, was, now, set_=None, fields=None):
        out.append({"kind": kind, "label": label, "was": was, "now": now, "verified": kind in VERIFIED,
                    "set": set_ or {}, "fields": fields or {}})

    for key, label in SCALARS:
        a, b = model.get(key), built.get(key)
        same = _same_id(a, b) if key in IDS else (a == b if isinstance(a, bool) or isinstance(b, bool) else _same_text(a, b))
        if not same:
            add(key, label, _shown(key, a, names), _shown(key, b, names), {key: b})

    # When: the start, and the length (the edit body carries a duration, never an end)
    was_start, now_start = parse_utc(model.get("startTime")), parse_utc(built.get("startTime"))
    was_len, now_len = _minutes(model.get("duration")), _minutes(built.get("duration"))
    if was_start != now_start or was_len != now_len:
        add("time", "Date and time", _when(model.get("startTime"), was_len, model.get("timezone")),
            _when(built.get("startTime"), now_len, built.get("timezone")),
            {"startTime": built.get("startTime"), "duration": built.get("duration")})

    # Where: the place itself, or only the unit in the address's second line
    was_loc, now_loc = model.get("location") or {}, built.get("location") or {}
    moved = bool(was_loc) != bool(now_loc) or any(not _same_text(was_loc.get(k), now_loc.get(k)) for k in PLACE_KEYS)
    if moved and now_loc.get("companyAccountLocationId") and not _same_id(now_loc.get("companyAccountLocationId"), was_loc.get("companyAccountLocationId")):
        add("saved_location", "Address", text(was_loc.get("displayName") or was_loc.get("name")) or "none",
            text(now_loc.get("companyAccountLocationName") or now_loc.get("displayName") or now_loc.get("name")) or "none", {"location": now_loc})
    elif moved:
        # a newly picked place goes with its hidden coordinates at 0, as Boostlingo's own form sends it
        placed = {**now_loc, **{k: now_loc.get(k) or 0 for k in ("obfuscatedLatitude", "obfuscatedLongitude")}} if now_loc else None
        add("location", "Address", text(was_loc.get("displayName") or was_loc.get("name")) or "none",
            text(now_loc.get("displayName") or now_loc.get("name")) or "none", {"location": placed})
    elif was_loc and not _same_text(was_loc.get("addressLine2"), now_loc.get("addressLine2")):
        add("unit", "Apt/Suite/Room #", text(was_loc.get("addressLine2")) or "none", text(now_loc.get("addressLine2")) or "none",
            {"location": {**was_loc, "addressLine2": now_loc.get("addressLine2") or None}})

    # Who: the consumer (a different one, or the same one's details)
    was_c, now_c = model.get("consumer") or {}, built.get("consumer") or {}
    if bool(was_c) != bool(now_c) or (was_c and not _same_id(was_c.get("id"), now_c.get("id"))):
        add("consumer", "Consumer", text(was_c.get("name") or " ".join(x for x in (text(was_c.get("firstName")), text(was_c.get("lastName"))) if x)) or "none",
            " ".join(x for x in (text(now_c.get("firstName")), text(now_c.get("lastName"))) if x) or "none",
            {"consumer": now_c or None})
    elif was_c:
        differ = []
        for key, word in CONSUMER_KEYS:
            a, b = was_c.get(key), now_c.get(key)
            if key in ("phone", "mobilePhone"):
                same = _same_phone(a, b)
            elif key in ("birthDate", "incidentDate"):
                same = text(a)[:10] == text(b)[:10]
            elif key == "canContact":
                same = bool(a) == bool(b)
            elif key == "consumerTypeId":
                same = _same_id(a, b)
            else:
                same = _same_text(a, b)
            if not same:
                differ.append((word, a, b))
        if differ:
            add("consumer_details", "Consumer details", "; ".join(f"{w}: {text(a)[:10] if 'date' in w else text(a) or 'none'}" for w, a, _ in differ),
                "; ".join(f"{w}: {text(b)[:10] if 'date' in w else text(b) or 'none'}" for w, _, b in differ),
                {"consumer": {**was_c, **{k: now_c.get(k) for k, _ in CONSUMER_KEYS}}})

    # The account's own questions
    asked = {o["name"]: o for o in ctx.get("options_fields") or [] if str(o.get("name", "")).startswith("cf_")}
    was_f = {f.get("fieldId"): f.get("value") for f in model.get("fieldData") or [] if isinstance(f, dict)}
    now_f = {f.get("fieldId"): f.get("value") for f in built.get("fieldData") or [] if isinstance(f, dict)}
    for name, o in asked.items():
        fid = newform.to_int(name[3:])
        a, b = was_f.get(fid), now_f.get(fid)
        if _field_value(a) == _field_value(b):
            continue
        kind = "initials" if "scheduler" in o["label"].lower() else "field"
        opts = dict(o.get("options") or [])
        shown = lambda v: ", ".join(opts.get(i, text(i)) for i in (v if isinstance(v, list) else [v])) if opts and v not in (None, "") else (text(v) or "none")  # noqa: E731
        add(kind, o["label"], shown(a), shown(b), fields={fid: b})

    # Rates and the invite list are shown on the form; changing them here isn't supported yet
    def rate_kind(rs):
        rs = rs or {}
        return (rs.get("clientRateInvoiceTypeId") or 1, rs.get("interpreterRateInvoiceTypeId") or 1,
                text(rs.get("clientOverrideRateInvoice")), text(rs.get("interpreterOverrideRateInvoice")))
    if rate_kind(model.get("rateSettings"))[:2] != rate_kind(built.get("rateSettings"))[:2] or (
            rate_kind(built.get("rateSettings"))[0] != 1 or rate_kind(built.get("rateSettings"))[1] != 1) and \
            rate_kind(model.get("rateSettings")) != rate_kind(built.get("rateSettings")):
        add("rates", "Rates", "as before", "changed")
    was_inv = sorted((text(i.get("name")), text(i.get("email")), phone_key(i.get("phone"))) for i in model.get("invitees") or [] if isinstance(i, dict))
    now_inv = sorted((text(i.get("name")), text(i.get("email")), phone_key(i.get("phone"))) for i in built.get("invitees") or [] if isinstance(i, dict))
    if was_inv != now_inv:
        add("invitees", "Invite list", f"{len(was_inv)} on it", f"{len(now_inv)} on it")
    return out


def sentence(changes_: list[dict]) -> str:
    """The one line the confirm step shows: what will be written."""
    if not changes_:
        return "Nothing to change: the form matches the appointment in Boostlingo."
    parts = [f"{c['label']} to “{c['now']}”" if len(c["now"]) <= 60 else c["label"] for c in changes_]
    return "Change " + ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1] + " in Boostlingo."


# --- one appointment on the form -------------------------------------------------------------

_models: dict[int, tuple[float, dict]] = {}   # the form's model of each appointment open here, read when it was opened
MODEL_MAX_AGE = 15 * 60


def load(number: str) -> tuple[int, dict, dict]:
    """Open an appointment: its id, its record (state, interpreters) and the form's model, both read now."""
    aid = appointment_id(number)
    try:
        record = services.client.appointment(aid)
        model = services.client.edit_model(aid)
    except BoostlingoError as exc:
        raise EditError(f"Couldn't read the appointment in Boostlingo: {exc}")
    _models[aid] = (time.monotonic(), model)
    return aid, record, model


def model_for(aid: int) -> dict:
    """The model read when the appointment was opened (the page's live preview compares against it), or a fresh one."""
    kept = _models.get(aid)
    if kept and time.monotonic() - kept[0] < MODEL_MAX_AGE:
        return kept[1]
    try:
        model = services.client.edit_model(aid)
    except BoostlingoError as exc:
        raise EditError(f"Couldn't read the appointment in Boostlingo: {exc}")
    _models[aid] = (time.monotonic(), model)
    return model


def _key(c: dict) -> tuple:
    return c["kind"], c["label"]


def review(model: dict, query) -> dict:
    """The form for these values, and what saving it would change. The form fills a few questions by itself when
    they have no answer (the scheduler's initials, "Will this meeting be recorded?" at No); those are not changes the
    scheduler made, so they are left out, except the initials, which go along with any other change as they do on a
    new appointment. Returns {"ctx", "changes", "gaps"}: gaps are the missing fields the appointment didn't already lack."""
    ctx = form(model, query)
    base = form(model, edit_query(model))
    by_itself = {_key(c): c for c in changes(model, base)}
    found = [c for c in changes(model, ctx) if not (_key(c) in by_itself and by_itself[_key(c)]["now"] == c["now"])]
    initials = [c for c in by_itself.values() if c["kind"] == "initials"]
    if found and initials and not any(c["kind"] == "initials" for c in found):
        found += initials
    gaps = [m for m in ctx.get("missing") or [] if m not in set(base.get("missing") or [])]
    return {"ctx": ctx, "changes": found, "gaps": gaps}


# --- saving ----------------------------------------------------------------------------------

def save(number: str, query, confirm: bool = False) -> tuple[dict, int]:
    """The Edit page's save, with the confirm protocol. Without confirm: what would change (needs_confirm and the
    sentence), nothing written. With confirm: the changes are written as Boostlingo's Update form writes them, the
    appointment read again, and the answer says what took, what didn't and anything else Boostlingo moved."""
    client = services.client
    try:
        aid, record, model = load(number)
    except EditError as exc:
        return {"ok": False, "error": str(exc), "code": "not_found"}, 404
    if record.get("appointmentStateId") not in EDITABLE_STATES:
        return {"ok": False, "code": "state",
                "error": f"It is {text(record.get('appointmentStateName')) or 'past'} in Boostlingo, so it isn't changed from here."}, 409
    try:
        seen = review(model, query)
    except (EditError, BoostlingoError) as exc:
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502
    if seen["gaps"]:
        return {"ok": False, "code": "missing", "error": "Fill in first: " + "; ".join(seen["gaps"]) + "."}, 400
    found, ctx = seen["changes"], seen["ctx"]
    if not found:
        return {"ok": True, "unchanged": True, "summary": sentence(found)}, 200
    unverified = [c for c in found if not c["verified"]]
    if unverified:
        return {"ok": False, "code": "unverified", "changes": found,
                "error": "Not saved: changing " + ", ".join(c["label"].lower() for c in unverified)
                         + " from here hasn't been checked against Boostlingo's own form yet. Change it in Boostlingo, "
                         "or leave it as it was here."}, 400
    interpreters = [i for i in record.get("interpreters") or [] if isinstance(i, dict)]
    cautions = []
    if interpreters and any(c["kind"] in ("time", "languageToId", "translationTypeId", "genderPreferenceId", "location") for c in found):
        cautions.append(f"{len(interpreters)} interpreter{'' if len(interpreters) == 1 else 's'} already on it; Boostlingo may tell them about the change.")
    if interpreters and any(c["kind"] == "time" for c in found):
        return {"ok": False, "code": "unverified", "changes": found,
                "error": "Not saved: moving an appointment an interpreter is already on hasn't been checked from here yet. Change the time in Boostlingo."}, 400
    if any(c["kind"] in CRITICAL for c in found):
        cautions.append("Boostlingo warns that changing this may put the appointment back to Draft and recalculate its rates.")
    if not confirm:
        return {"ok": True, "needs_confirm": True, "summary": sentence(found), "changes": found, "cautions": cautions}, 200

    top, custom = {}, {}
    for c in found:
        top.update(c["set"])
        custom.update(c["fields"])
    try:
        status, body = client.update_appointment(client.edit_payload(model, fields=custom, **top))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502
    if status != 200:
        log_lookup(f"edit:{aid}", f"{', '.join(c['kind'] for c in found)} edit HTTP {status}")
        return {"ok": False, "code": "boostlingo", "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip()}, 502
    if getattr(client, "dry_run", False):
        log_lookup(f"edit:{aid}", f"dry run: {', '.join(c['kind'] for c in found)} not sent")
        return {"ok": True, "dry_run": True, "changes": found, "summary": sentence(found) + " (Dry run: nothing was sent.)"}, 200
    try:   # read it back: each change must show, and nothing else may have moved
        after = client.edit_model(aid)
        _models[aid] = (time.monotonic(), after)
        left = {_key(c) for c in changes(after, ctx)}
    except (BoostlingoError, EditError):
        after, left = {}, set()
    not_taken = [c for c in found if _key(c) in left]
    skip = {"suggestedClientPriorityId", "suggestedInterpreterPriorityId", "editableProperties", "changedProperties",
            "changedCustomFieldIds", "fieldData", "location", "consumer", "endTime", "assignmentDate", "overrideWorkflow"} \
        | {k for c in found for k in c["set"]}
    moved = sorted(k for k in set(model) | set(after) if after and k not in skip and model.get(k) != after.get(k))
    log_lookup(f"edit:{aid}", f"changed {', '.join(c['kind'] for c in found)}" + (f"; not taken: {', '.join(c['kind'] for c in not_taken)}" if not_taken else "")
               + (f"; also moved: {', '.join(moved)}" if moved else ""))
    answer = {"ok": not not_taken, "changes": found, "not_taken": [c["label"] for c in not_taken], "moved": moved,
              "state": text(record.get("appointmentStateName")), "interpreters": len(interpreters),
              "summary": sentence([c for c in found if c not in not_taken])}
    if not_taken:
        answer["error"] = "Boostlingo took the save but still shows the old " + ", ".join(c["label"].lower() for c in not_taken) + ". Change it in Boostlingo."
    if moved:
        answer["warning"] = "Boostlingo also changed: " + ", ".join(moved)
    return answer, 200 if not not_taken else 502
