"""Fill the New appointment form from pasted text.

Two kinds of paste are understood:

- A *request* (what the interpreter-request-intake skill writes): names, not ids.
  Resolved with the same lookups the prefill command uses (see intake.py).
- A *payload*: the AppointmentSaveModel the preview shows, one object or a list.
  Mapped straight back onto the form's fields.

Either way the result is the form's query string, so the scheduler lands on the
usual page with everything filled in and can keep editing before saving.
"""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import newform
from boostlingo import Boostlingo
from places import Places

ONSITE = {1, 4, 5, 8}
COMM_OF = {3: "opi", 2: "vri", 9: "third", 10: "ai"}
RATE_MODE = {1: "standard", 2: "daily", 3: "override"}


class PasteError(ValueError):
    pass


def parse(text: str):
    """The pasted JSON, or a helpful error."""
    text = (text or "").strip()
    if text.startswith("```"):  # a fenced block pasted from chat
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    if not text:
        raise PasteError("Paste the request or payload first.")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise PasteError(f"That isn't valid JSON: {exc}")


def kind(parsed) -> str:
    """'payload' for AppointmentSaveModel(s), 'request' for the skill's request JSON."""
    first = parsed[0] if isinstance(parsed, list) and parsed else parsed
    if isinstance(first, dict) and "startTime" in first and "clientCompanyId" in first:
        return "payload"
    if isinstance(parsed, dict) and parsed.get("account"):
        return "request"
    raise PasteError("That doesn't look like a request (needs \"account\") or a payload (needs startTime and clientCompanyId).")


def _local(iso: str, tz_name: str):
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(ZoneInfo(tz_name or newform.DEFAULT_TZ))
    except (ZoneInfoNotFoundError, ValueError):
        return dt.astimezone(ZoneInfo(newform.DEFAULT_TZ))


def _time(prefix: str, local) -> dict:
    if not local:
        return {}
    hhmm = local.strftime("%H:%M")
    return {prefix: hhmm} if hhmm in newform.TIME_VALUES else {prefix: newform.OTHER_TIME, f"{prefix}_custom": hhmm}


def _text(v) -> str:
    return "" if v is None else str(v)


def query_from_payload(items: list[dict]) -> tuple[dict, list[str]]:
    """Form fields for one or more saved-model payloads. The first fills the form; the others become
    More bookings rows (date, time and language). Returns (query, notes about what couldn't be carried)."""
    p = items[0]
    notes: list[str] = []
    q: dict = {"account": p.get("clientCompanyId")}
    tt = p.get("translationTypeId")
    if tt in ONSITE:
        q["comm"] = "onsite"
        if tt in newform.ONSITE_TYPES:
            q["onsite_type"] = tt
    elif tt in COMM_OF:
        q["comm"] = COMM_OF[tt]
    for key, param in (("languageFromId", "lang_from"), ("languageToId", "lang_to"), ("genderPreferenceId", "gender"),
                       ("appointmentTypeId", "appointment_type"), ("serviceTypeId", "service_type"), ("serviceSubTypeId", "sub_type"),
                       ("priorityId", "priority"), ("interpreterPriorityId", "interpreter_priority"), ("numberOfInterpreters", "interpreters")):
        if p.get(key) not in (None, 0):
            q[param] = p[key]
    if isinstance(p.get("clientAccountId"), int) and p["clientAccountId"] > 0:
        q["requester"] = p["clientAccountId"]
    for key, param in (("subject", "subject"), ("description", "description"), ("notes", "notes"), ("recordId", "record_id"),
                       ("specialPriority", "special_priority"), ("interpreterSpecialPriority", "interpreter_special"), ("timezone", "tz")):
        if _text(p.get(key)):
            q[param] = _text(p[key])
    if p.get("autoBroadcastingEnabled") is not None:
        q["auto_broadcast"] = "on" if p["autoBroadcastingEnabled"] else "off"
    if p.get("autoConfirmEnabled") is not None:
        q["auto_confirm"] = "on" if p["autoConfirmEnabled"] else "off"

    tz = _text(p.get("timezone")) or newform.DEFAULT_TZ
    start, end = _local(p.get("startTime"), tz), _local(p.get("endTime"), tz)
    dates = []
    if start and start.year > 1:
        dates.append(start.date().isoformat())
        q.update(_time("start", start))
    if end and end.year > 1:
        q.update(_time("end", end))
        q["time_mode"] = "end"

    rec = p.get("recurrenceSettings") or {}
    if isinstance(rec, dict) and rec.get("recurrenceId") and rec["recurrenceId"] != newform.ONE_TIME:
        q["recurrence"] = rec["recurrenceId"]
        q["rec_every"] = rec.get("recurrenceInterval") or 1
        if rec.get("recurrenceUntil"):
            q["rec_restrict"], q["rec_until"] = "until", str(rec["recurrenceUntil"])[:10]
        elif rec.get("recurrenceAppointmentsNumber"):
            q["rec_restrict"], q["rec_count"] = "count", rec["recurrenceAppointmentsNumber"]
        days = rec.get("daysOfWeek") or 0
        if rec["recurrenceId"] == newform.WEEKLY and days:
            q["rec_days"] = [f for f, _ in newform.WEEKDAYS if days & f]
        if rec["recurrenceId"] == newform.DAILY and days == newform.WEEKDAYS_MON_FRI:
            q["rec_daily_mode"] = "weekdays"
        if rec["recurrenceId"] == newform.MONTHLY:
            if rec.get("weekOfMonth"):
                q["rec_month_mode"], q["rec_week_of_month"], q["rec_weekday"] = "the", rec["weekOfMonth"], days or 1
            elif rec.get("dayOfMonth"):
                q["rec_month_mode"], q["rec_day_of_month"] = "day", rec["dayOfMonth"]

    loc = p.get("location") or {}
    if isinstance(loc, dict) and loc:
        if loc.get("companyAccountLocationId"):
            q["place"] = f"saved:{loc['companyAccountLocationId']}"
            q["place_q"] = _text(loc.get("companyAccountLocationName")) or _text(loc.get("displayName"))
        elif loc.get("placeId"):
            q["place"] = f"google:{loc['placeId']}"
            q["place_q"] = _text(loc.get("displayName") or loc.get("name"))
        elif loc.get("displayName") or loc.get("name"):
            q["place_q"] = _text(loc.get("displayName") or loc.get("name"))
            notes.append("The location had no saved-location or place id; pick it again from the suggestions.")
        unit = loc.get("addressLine2") or loc.get("suite")   # the second line; a payload copied before 2026-12-08 has it in "suite"
        if unit:
            q["suite"] = _text(unit)

    c = p.get("consumer") or {}
    if isinstance(c, dict) and c:
        q["consumer_type"] = c.get("consumerTypeId") or (c.get("consumerType") or {}).get("id") or 2
        if c.get("id"):
            q["consumer"] = c["id"]
            q["consumer_q"] = " ".join(x for x in [_text(c.get("firstName")), _text(c.get("lastName"))] if x)
        for key, param in (("firstName", "c_first"), ("lastName", "c_last"), ("email", "c_email"), ("phone", "c_phone"),
                           ("mobilePhone", "c_mobile"), ("mrn", "c_mrn"), ("pmi", "c_pmi"), ("employer", "c_employer")):
            if _text(c.get(key)):
                q[param] = _text(c[key])
        for key, param in (("birthDate", "c_dob"), ("incidentDate", "c_incident")):
            if _text(c.get(key)):
                q[param] = _text(c[key])[:10]
        if c.get("canContact"):
            q["c_can_contact"] = "1"

    rs = p.get("rateSettings") or {}
    if isinstance(rs, dict) and rs:
        for party, type_key, over_key in (("acct", "clientRateInvoiceTypeId", "clientOverrideRateInvoice"),
                                          ("int", "interpreterRateInvoiceTypeId", "interpreterOverrideRateInvoice")):
            mode = RATE_MODE.get(rs.get(type_key))
            if mode:
                q[f"{party}_rate_mode"] = mode
            over = rs.get(over_key) or {}
            if isinstance(over, dict) and over:
                for key, param in (("rateAmount", "rate"), ("rateTimeUnitId", "rate_unit"), ("rateRoundingRuleId", "rounding"),
                                   ("rateRoundingDirectionId", "direction"), ("minimum", "min")):
                    if over.get(key) not in (None, 0) or key == "rateAmount":
                        q[f"{party}_{param}"] = over.get(key)
        if rs.get("scheduledCallClientPaymentOption"):
            q["acct_pay_option"] = rs["scheduledCallClientPaymentOption"]
        if rs.get("scheduledCallInterpreterPaymentOption"):
            q["int_pay_option"] = rs["scheduledCallInterpreterPaymentOption"]

    for f in p.get("fieldData") or []:
        if isinstance(f, dict) and f.get("fieldId") is not None and f.get("value") not in (None, ""):
            q[f"cf_{f['fieldId']}"] = f["value"] if isinstance(f["value"], list) else _text(f["value"])

    inv = [i for i in p.get("invitees") or [] if isinstance(i, dict)]
    if inv:
        q["inv_name"] = [_text(i.get("name")) for i in inv]
        q["inv_email"] = [_text(i.get("email")) for i in inv]
        q["inv_phone"] = [_text(i.get("phone")) for i in inv]

    # Further payloads: rows that differ in date, time or language
    rows = {"b_dates": [], "b_start": [], "b_end": [], "b_duration": [], "b_lang_to": [], "b_copies": []}
    on_date = {d: 1 for d in dates}   # how many identical appointments each date of the first booking carries
    for extra in items[1:]:
        s, e = _local(extra.get("startTime"), tz), _local(extra.get("endTime"), tz)
        if not s:
            continue
        if s.date().isoformat() in dates and s.strftime("%H:%M") == (start.strftime("%H:%M") if start else "") and extra.get("languageToId") == p.get("languageToId"):
            on_date[s.date().isoformat()] += 1  # an identical appointment: another copy of the first booking on that date
            continue
        same_time = start and s.strftime("%H:%M") == start.strftime("%H:%M") and (not e or not end or e.strftime("%H:%M") == end.strftime("%H:%M"))
        if same_time and extra.get("languageToId") == p.get("languageToId"):
            dates.append(s.date().isoformat())  # same booking on another day
            on_date[s.date().isoformat()] = 1
            continue
        rows["b_dates"].append(s.date().isoformat())
        rows["b_start"].append(s.strftime("%H:%M") if s.strftime("%H:%M") in newform.TIME_VALUES else "")
        rows["b_end"].append(e.strftime("%H:%M") if e and e.strftime("%H:%M") in newform.TIME_VALUES else "")
        rows["b_duration"].append("")
        rows["b_lang_to"].append(extra.get("languageToId") if extra.get("languageToId") != p.get("languageToId") else "")
        rows["b_copies"].append("")
        if s.strftime("%H:%M") not in newform.TIME_VALUES:
            notes.append(f"Row for {s.date().isoformat()}: its start time isn't on a 5-minute mark; set it by hand.")
    if dates:
        q["dates"] = ",".join(sorted(set(dates)))
    # Copies are per date in the form: two interpreters on each of three dates is 2, not the six payloads counted up.
    copies = max(on_date.values(), default=1)
    if len(set(on_date.values())) > 1:
        notes.append(f"The dates don't all carry the same number of identical appointments; the form books {copies} on each. Check the bookings list.")
    if copies > 1:
        q["copies"] = copies
    if rows["b_dates"]:
        q.update(rows)
    return q, notes


def query_from_request(request: dict, client: Boostlingo, places: Places) -> tuple[dict, list[str]]:
    """Form fields for the skill's request JSON, with the same resolution as the prefill command."""
    import intake  # local: it reads .env on import
    report = intake.Report()
    q = intake.build(request, client, places, report)
    return q, report.left
