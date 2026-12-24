"""Possible duplicates: bookings on one day that name the same person, and existing appointments that match one about to be created."""

import collections
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from appointments.view import summarize
from core.ids import CANCELED
from core.text import is_sign_language, text
from core.timefmt import parse_utc, zone
import mchd
import services


# Consumer names that stand for a group rather than one person; two bookings sharing one say nothing.
GENERIC_CONSUMERS = {"", "group meeting", "group", "multiple", "multiple students", "multiple families", "multiple clients",
                     "multiple patients", "multiple parents", "declined", "cr", "n a", "na", "tbd", "tba", "unknown", "none", "various"}
DUP_NEAR_MINUTES = 60   # same person booked again within this many minutes (or overlapping) is a likely duplicate


def consumer_name(row: dict) -> str:
    c = row.get("consumer")
    if not isinstance(c, dict):
        return ""
    return " ".join(p for p in (text(c.get("firstName")), text(c.get("lastName"))) if p)


def consumer_key(row: dict) -> str:
    """The consumer's name written one way (letters only, lower case), or "" when it names a group, not a person."""
    key = unicodedata.normalize("NFKD", consumer_name(row)).encode("ascii", "ignore").decode()
    key = " ".join(re.sub(r"[^a-z ]", " ", key.lower()).split())
    return "" if key in GENERIC_CONSUMERS else key


def flag_duplicates(bookings: list[tuple[dict, dict]]) -> int:
    """Mark one day's bookings that name the same person (consumer) on the same account, so a request that
    was entered twice is caught before two interpreters turn up. Each summary gets a "flags" list, one per
    other booking, with a kind:
      dup  - overlapping or starting within DUP_NEAR_MINUTES: a likely duplicate
      team - overlapping, but meant as a pair: ASL/CDI team bookings, or titles that cite each other's number
      also - the same person later or earlier that day: just worth knowing
    Group names ("Multiple students") are ignored, and so are canceled and archived bookings: on the big clinic
    accounts same-language, same-clinic, overlapping bookings for *different* patients are normal all day, so
    the person's name is the only signal that separates a duplicate from a busy morning. Returns the number of
    bookings with a likely duplicate."""
    for _, x in bookings:
        x["flags"] = []
    by_person: dict[tuple, list[tuple[dict, dict]]] = collections.defaultdict(list)
    for row, x in bookings:
        key = consumer_key(row)
        if key and x["group"] not in ("canceled", "archived") and x["start"]:
            by_person[(row.get("companyId"), key)].append((row, x))
    for group in by_person.values():
        for i, (row_a, a) in enumerate(group):
            for row_b, b in group[i + 1:]:
                start_a, end_a = parse_utc(row_a.get("startTime")), parse_utc(row_a.get("endTime"))
                start_b, end_b = parse_utc(row_b.get("startTime")), parse_utc(row_b.get("endTime"))
                gap = int(abs((start_a - start_b).total_seconds()) // 60)
                overlap = bool(end_a and end_b and start_a < end_b and start_b < end_a)
                cites = (a["number"] and a["number"] in text(row_b.get("title"))) or (b["number"] and b["number"] in text(row_a.get("title")))
                team = overlap and (cites or (is_sign_language(a["language_to"]) and is_sign_language(b["language_to"])))
                kind = "team" if team else "dup" if overlap or gap <= DUP_NEAR_MINUTES else "also"
                for x, other in ((a, b), (b, a)):
                    x["flags"].append({"kind": kind, "number": other["number"], "time": other["time"],
                                       "person": consumer_name(row_a), "same_language": a["language_to"] == b["language_to"]})
    for _, x in bookings:
        x["flags"].sort(key=lambda f: ({"dup": 0, "team": 1, "also": 2}[f["kind"]], f["time"]))
    return sum(1 for _, x in bookings if any(f["kind"] == "dup" for f in x["flags"]))


NEAR_MINUTES = 120  # an existing appointment starting within this of a new one is a likely duplicate


def find_duplicates(payloads: list[dict], labels: list[str]) -> list[dict]:
    """The account's other appointments on each new appointment's day, so a request that is already in
    the system (perhaps at a slightly different time) is caught before it's saved twice. One group per
    distinct new appointment (identical copies share one), each match with the gap in minutes and
    whether the times overlap; overlapping or within NEAR_MINUTES, in the same language, counts as likely
    (busy accounts have other languages' jobs all day), and the same requester ranks first. Canceled ones are
    left out. Groups with no matches are left out too."""
    dicts = services.client.dictionaries()
    days: dict[tuple[str, str], list[dict]] = {}
    groups: list[dict] = []
    seen: dict[tuple, dict] = {}
    for payload, label in zip(payloads, labels):
        start, end = parse_utc(payload.get("startTime")), parse_utc(payload.get("endTime"))
        account = payload.get("clientCompanyId")
        if not start or not account:
            continue
        key = (account, payload.get("startTime"), payload.get("endTime"))
        if key in seen:
            seen[key]["copies"] += 1
            continue
        tz = zone(payload.get("timezone"))
        try:
            local_day = start.astimezone(tz).date()
        except (OverflowError, ValueError):   # no date in the form yet: the payload carries a placeholder time
            continue
        day_key = (str(account), local_day.isoformat())
        if day_key not in days:
            day_start = datetime.combine(local_day, datetime.min.time(), tzinfo=tz)
            rows = services.client.appointments_between(day_start.astimezone(timezone.utc).isoformat(),
                                               (day_start + timedelta(days=1)).astimezone(timezone.utc).isoformat())
            day_end = day_start + timedelta(days=1)
            days[day_key] = [r for r in rows if r.get("companyId") == account and r.get("state") != CANCELED
                             and (parse_utc(r.get("startTime")) or day_end) < day_end and (parse_utc(r.get("startTime")) or day_start) >= day_start]
        matches = []
        for r in days[day_key]:
            r_start, r_end = parse_utc(r.get("startTime")), parse_utc(r.get("endTime"))
            if not r_start:
                continue
            gap = int(abs((r_start - start).total_seconds()) // 60)
            overlap = bool(end and r_end and r_start < end and start < r_end)
            s = summarize(r, dicts)
            same_language = r.get("languageToId") == payload.get("languageToId")
            same_requester = bool(r.get("clientId")) and r.get("clientId") == payload.get("clientAccountId")
            matches.append({"number": s["number"], "time": s["time"], "end_time": s["end_time"], "language": s["language_to"],
                            "requester": s["requester"], "status": s["status"], "subject": s["subject"], "type": s["type"],
                            "assigned": [a for a, _ in s["assigned"]], "boostlingo_url": s["boostlingo_url"],
                            "gap": gap, "overlap": overlap, "same_language": same_language, "same_requester": same_requester,
                            # the same request sent twice keeps its language; a nearby job in another language is just a busy day
                            "likely": (overlap or gap <= NEAR_MINUTES) and same_language})
        matches.sort(key=lambda m: (not m["likely"], not m["same_requester"], m["gap"]))
        group = {"label": label, "copies": 1, "day": f"{local_day:%a}, {local_day:%b} {local_day.day}", "matches": matches}
        seen[key] = group
        if matches:
            groups.append(group)
    return groups


def find_mrn_duplicates(items: list[tuple[dict, str, str]]) -> list[dict]:
    """For each (payload, MRN, label): appointments already in Boostlingo, on any account, for the same MRN
    with the same start and end time. Canceled ones are left out. The day's list doesn't carry the MRN, so
    only the appointments at exactly those times are opened to read it. Items with no match are left out."""
    dicts = services.client.dictionaries()
    days: dict[str, list[dict]] = {}
    mrns: dict[int, str] = {}
    groups: list[dict] = []
    for payload, mrn, label in items:
        start, end = parse_utc(payload.get("startTime")), parse_utc(payload.get("endTime"))
        if not start or not end or not mrn:
            continue
        tz = zone(payload.get("timezone"))
        local_day = start.astimezone(tz).date()
        if local_day.isoformat() not in days:
            day_start = datetime.combine(local_day, datetime.min.time(), tzinfo=tz)
            days[local_day.isoformat()] = services.client.appointments_between(day_start.astimezone(timezone.utc).isoformat(),
                                                                      (day_start + timedelta(days=1)).astimezone(timezone.utc).isoformat())
        matches = []
        for r in days[local_day.isoformat()]:
            if r.get("state") == CANCELED or parse_utc(r.get("startTime")) != start or parse_utc(r.get("endTime")) != end:
                continue
            if r.get("id") not in mrns:
                a = services.client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": r["id"]}) or {}
                field = next((f.get("value") for f in a.get("fieldData") or [] if isinstance(f, dict) and f.get("fieldId") == mchd.MCHD_FIELDS["mrn"]), "")
                mrns[r["id"]] = re.sub(r"\D", "", text((a.get("consumer") or {}).get("mrn")) or text(field))
            if mrns[r["id"]] != mrn:
                continue
            s = summarize(r, dicts)
            matches.append({"number": s["number"], "time": s["time"], "end_time": s["end_time"], "language": s["language_to"],
                            "requester": s["requester"], "account": s["account"], "status": s["status"], "subject": s["subject"],
                            "assigned": [a for a, _ in s["assigned"]], "boostlingo_url": s["boostlingo_url"], "likely": True})
        if matches:
            groups.append({"label": label, "day": f"{local_day:%a}, {local_day:%b} {local_day.day}", "matches": matches})
    return groups


def same_day_bookings(day, tz, first: str, last: str) -> list[dict]:
    """A person's other bookings on one day (in the zone `tz`), on any account and at any time: what a sheet for a visit
    that has already happened is checked against. The day's list carries the consumer's name and nothing else of them, so the match is by
    name: every word of the first and the last name, in any order. Canceled ones are left out."""
    wanted = set(re.sub(r"[^a-z ]", " ", unicodedata.normalize("NFKD", f"{first} {last}").encode("ascii", "ignore").decode().lower()).split())
    if not wanted or not day:
        return []
    day_start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    rows = services.client.appointments_between(day_start.astimezone(timezone.utc).isoformat(),
                                                (day_start + timedelta(days=1)).astimezone(timezone.utc).isoformat())
    dicts = services.client.dictionaries()
    found = []
    for r in rows:
        start = parse_utc(r.get("startTime"))
        if r.get("state") == CANCELED or not start or start.astimezone(tz).date() != day:
            continue
        if not wanted <= set(consumer_key(r).split()):
            continue
        s = summarize(r, dicts)
        found.append({"id": r.get("id"), "number": s["number"], "time": s["time"], "end_time": s["end_time"], "language": s["language_to"],
                      "account": s["account"], "status": s["status"], "state": r.get("state"), "subject": s["subject"],
                      "assigned": [a for a, _ in s["assigned"]], "boostlingo_url": s["boostlingo_url"]})
    return sorted(found, key=lambda m: m["time"])

