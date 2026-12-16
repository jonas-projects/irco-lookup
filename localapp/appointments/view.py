"""An appointment as Boostlingo sends it, turned into what a page shows: the full record (describe), a list row (summarize), who created it."""

import re
from datetime import datetime, timezone

from core.ids import (ACCEPTED, ACCEPTED_ON_BEHALF, ARCHIVED, CANCELED, CANCELED_EVENT, COVERED, CREATED_AS_CLONE, CREATED_EVENTS,
                      DECLINED, DROPPED_EVENTS, INVITED, NEEDS_ATTENTION, SCHEDULED_WITH, SCHEDULED_WITH_ALSO)
from core.text import address_tokens, plural, text
from core.timefmt import clock, day_label, fmt_duration, fmt_time, parse_utc, zone
from settings import appointment_url


# --- Turning the appointment record into something readable ---------------------------

def names(dicts: dict, key: str) -> dict:
    return {i.get("id"): (i.get("displayName") or i.get("name") or i.get("englishName")) for i in dicts.get(key) or []
            if isinstance(i, dict)}


def name_of(mapping: dict, value) -> str:
    """A display name for an id, or for a {id, name} record that Boostlingo sometimes sends instead."""
    if isinstance(value, dict):
        return text(value.get("displayName") or value.get("name")) or text(mapping.get(value.get("id")))
    try:
        return text(mapping.get(value))
    except TypeError:  # unhashable: a list or similar
        return text(value)


def address(loc: dict | None) -> str:
    if not loc:
        return ""
    parts = [loc.get("companyAccountLocationName") or loc.get("name"),
             loc.get("streetAddress") or loc.get("addressLine1"), loc.get("addressLine2"), loc.get("suite"),
             ", ".join(p for p in [loc.get("city"), " ".join(p for p in [loc.get("state"), loc.get("zipCode")] if p)] if p)]
    # Boostlingo often says the address two or three times: a place "name" that is the whole address, the street
    # line with the city and country again, then the city line. A part that adds nothing to one already kept is
    # left out, and a fuller part takes the place of a shorter one it contains ("St"/"Street", "USA" and
    # punctuation aside). A one-word part (a suite number, say) is only dropped when it is an exact repeat.
    out: list[str] = []
    for p in parts:
        p = (p or "").strip(" ,")
        if not p:
            continue
        words = set(address_tokens(p))
        if any(p.lower() == o.lower() or (len(words) > 1 and words <= set(address_tokens(o))) for o in out):
            continue
        out = [o for o in out if not (len(address_tokens(o)) > 1 and set(address_tokens(o)) < words)]
        out.append(p)
    return "\n".join(out) or text(loc.get("displayName"))


def rows(*pairs) -> list[tuple[str, str]]:
    return [(label, value) for label, value in pairs if value]


def describe(a: dict, dicts: dict) -> dict:
    tz = zone(a.get("timezone"))
    start, end = parse_utc(a.get("startTime")), parse_utc(a.get("endTime"))
    when = ""
    if start:
        when = fmt_time(start, tz)
        if end:
            when += " – " + clock(end.astimezone(tz))
    langs = names(dicts, "languages")
    consumer = a.get("consumer") or {}
    birth = parse_utc(consumer.get("birthDate")) if consumer.get("birthDate") else None

    # Interpreters grouped by status (e.g. Confirmed, Accepted, Invited), most settled first;
    # big groups such as everyone invited are folded away on the page.
    statuses = names(dicts, "interpreterStatuses")
    groups: dict[str, list[str]] = {}
    for i in a.get("interpreters") or []:
        if not isinstance(i, dict):
            continue
        status = name_of(statuses, i.get("status")) or "No status"
        groups.setdefault(status, []).append(text(i.get("name")) or "(no name)")
    order = ["Confirmed", "Assigned", "Accepted", "Scheduled", "Invited", "Declined", "Rejected", "Canceled", "Cancelled", "Removed"]
    interpreters = [
        {"status": status, "names": sorted(people), "open": len(people) <= 5}
        for status, people in sorted(groups.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 4.5, kv[0]))
    ]

    form = [(f.get("label") or "", text(f.get("value"))) for f in (a.get("customForm") or {}).get("fields") or []]
    form = [(label, value) for label, value in form if label and value]

    number = str(a.get("accountUniqueId") or "")
    return {
        "number": number,
        "requester_email": text(a.get("clientEmail")),
        "subject": text(a.get("subject")),
        "account_name": text(a.get("clientCompanyName")),
        "status": text(a.get("appointmentStateName")),
        "when": when,
        "tz": getattr(tz, "key", ""),
        "boostlingo_url": appointment_url(number),
        "overview": rows(
            ("Length", fmt_duration(a.get("duration"))),
            ("Language", " → ".join(p for p in [name_of(langs, a.get("languageFromId")), name_of(langs, a.get("languageToId"))] if p)),
            ("Type", name_of(names(dicts, "translationTypes"), a.get("translationTypeId"))),
            ("Service", name_of(names(dicts, "serviceTypes"), a.get("serviceTypeId"))),
            ("Appointment type", name_of(names(dicts, "appointmentTypes"), a.get("appointmentTypeId"))),
            ("Interpreters needed", text(a.get("numberOfInterpreters"))),
            ("Gender preference", name_of(names(dicts, "genderPreferences"), a.get("genderPreferenceId"))),
            ("Priority", name_of(names(dicts, "priorities"), a.get("priorityId"))),
            ("Recurring", "Yes" if a.get("isRecurring") else ""),
        ),
        "client": rows(
            ("Organization", text(a.get("clientCompanyName"))),
            ("Requested by", text(a.get("clientRequiredName"))),
            ("Email", text(a.get("clientEmail"))),
            ("Phone", text(a.get("clientPhoneNumber"))),
        ),
        "consumer": rows(
            ("Name", text(consumer.get("fullName") or consumer.get("name"))),
            ("Date of birth", f"{birth:%b} {birth.day}, {birth.year}" if birth else ""),
            ("Phone", text(consumer.get("phone") or consumer.get("mobilePhone"))),
            ("MRN", text(consumer.get("mrn"))),
        ),
        "where": rows(
            ("Address", address(a.get("location"))),
            ("Video link", text(a.get("callJoiningLink"))),
        ),
        "interpreters": interpreters,
        "notes": rows(
            ("Description", text(a.get("description"))),
            ("Notes", text(a.get("notes"))),
            ("Client notes", text(a.get("clientCompanyNotes"))),
        ),
        "form": form,
    }


# --- Who created it: automated or manual --------------------------------------------------

AUTOMATED_CREATOR = re.compile(r"arvin|automation", re.IGNORECASE)


def creation(history: list[dict], tz) -> dict:
    """Who created the appointment, when, and whether that was an automated booking."""
    entry = next((h for h in history if h.get("eventId") in CREATED_EVENTS), None)
    if entry is None:
        return {"kind": "unknown", "label": "Creator unknown", "by": "", "when": "", "clone": False}
    by = text(entry.get("userFullName"))
    at = parse_utc(entry.get("dateOccured"))
    when = ""
    if at:
        local = at.astimezone(tz)
        when = f"{local:%b} {local.day}, {local.year} at {clock(local)}"
    automated = bool(by and AUTOMATED_CREATOR.search(by))
    return {"kind": "automated" if automated else "manual",
            "label": "Automated booking" if automated else "Manual booking",
            "by": by or "(no name recorded)", "when": when, "clone": entry.get("eventId") == CREATED_AS_CLONE}


EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def history_summary(history: list[dict], tz) -> list[dict]:
    """What happened to an appointment, in a few lines for the Day view's panel, oldest first:
    [{"when": "Mon, Jan 5, 9:02 AM", "text": "Invited 12 interpreters"}]. Interpreters' names stay out; who created
    it and a cancel reason are kept, as the Details page shows them."""
    events = sorted(((h, parse_utc(h.get("dateOccured"))) for h in history or [] if isinstance(h, dict)), key=lambda e: e[1] or EPOCH)
    events = [(h, at) for h, at in events if at]
    lines = []   # (when, text)
    made = next(((h, at) for h, at in events if h.get("eventId") in CREATED_EVENTS), None)
    if made:
        by = text(made[0].get("userFullName"))
        lines.append((made[1], ("Created as a copy" if made[0].get("eventId") == CREATED_AS_CLONE else "Created") + (f" by {by}" if by else "")))
    wave = []   # invites seconds apart are one broadcast
    for h, at in events:
        if h.get("eventId") != INVITED:
            continue
        if wave and (at - wave[-1]).total_seconds() > 120:
            lines.append((wave[0], f"Invited {plural(len(wave), 'interpreter')}"))
            wave = []
        wave.append(at)
    if wave:
        lines.append((wave[0], f"Invited {plural(len(wave), 'interpreter')}"))
    declined = [at for h, at in events if h.get("eventId") == DECLINED]
    if declined:
        lines.append((declined[-1], "Declined by one interpreter" if len(declined) == 1 else f"Declined by {len(declined)} interpreters, the last"))
    said = {ACCEPTED: "An interpreter accepted", SCHEDULED_WITH: "Scheduled with an interpreter",
            ACCEPTED_ON_BEHALF: "Accepted for an interpreter, and confirmed", SCHEDULED_WITH_ALSO: "Confirmed"}
    for h, at in events:
        eid = h.get("eventId")
        if eid in said:
            lines.append((at, said[eid]))
        elif eid in DROPPED_EVENTS:
            lines.append((at, "An interpreter came off it"))
        elif eid == CANCELED_EVENT:
            reason = re.search(r" with (.*?)\.?$", text(h.get("comment")))
            lines.append((at, "Canceled" + (f": {reason.group(1)}" if reason else "")))
    out = []
    for at, what in sorted(lines, key=lambda line: line[0]):
        local = at.astimezone(tz)
        out.append({"when": f"{day_label(local)}, {clock(local)}", "text": what})
    return out


def state_names(dicts: dict) -> dict:
    out = {}
    for s in dicts.get("statesInfo") or []:
        shown = [d.get("displayName") for d in s.get("stateDisplayNames") or [] if isinstance(d, dict)]
        out[s.get("id")] = next((x for x in shown if x), "")
    return out


def state_group(state) -> str:
    if state in NEEDS_ATTENTION:
        return "needs"
    if state in COVERED:
        return "covered"
    if state == CANCELED:
        return "canceled"
    if state == ARCHIVED:
        return "archived"
    return "other"


def summarize(row: dict, dicts: dict) -> dict:
    """A short summary of an appointment from the appointment list, including its subject line."""
    tz = zone(row.get("timezone"))
    start, end = parse_utc(row.get("startTime")), parse_utc(row.get("endTime"))
    langs = names(dicts, "languages")
    number = str(row.get("accountUniqueId") or "")
    local = start.astimezone(tz) if start else None
    minutes = int((end - start).total_seconds() // 60) if start and end and end > start else 0
    needed = row.get("numberOfInterpreters")
    return {
        "number": number,
        "when": f"{local:%a}, {local:%b} {local.day}, {local.year}" if local else "",
        "time": clock(local) if local else "",
        "length": " ".join(p for p in [f"{minutes // 60} hr" if minutes >= 60 else "",
                                         f"{minutes % 60} min" if minutes % 60 else ""] if p),
        "language": " → ".join(p for p in [name_of(langs, row.get("languageFromId")), name_of(langs, row.get("languageToId"))] if p),
        "type": name_of(names(dicts, "translationTypes"), row.get("translationTypeId")),
        "appointment_type": name_of(names(dicts, "appointmentTypes"), row.get("appointmentTypeId")),
        "interpreters": f"{needed} interpreters" if isinstance(needed, int) and needed > 1 else "",
        "where": text(row.get("location")),
        "status": name_of(state_names(dicts), row.get("state")),
        "group": state_group(row.get("state")),
        "subject": text(row.get("title")),
        "requester": text(row.get("clientName")),
        "account": text(row.get("companyName")),
        "start": local,
        "end_time": clock(end.astimezone(tz)) if end else "",
        "assigned": [(text(i.get("name")), name_of({}, i.get("status"))) for i in row.get("interpreters") or []
                     if isinstance(i, dict) and name_of({}, i.get("status")) not in ("Invited", "Declined", "Canceled", "Removed")],
        "language_to": name_of(langs, row.get("languageToId")),
        "boostlingo_url": appointment_url(number),
    }
