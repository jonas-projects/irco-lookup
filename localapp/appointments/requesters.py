"""What a requester's earlier appointments say about them: the phone numbers they gave before, and the interpreters
who worked for them."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from core.text import phone_key, phones, text
from core.timefmt import day_label, parse_utc, zone
from newform import is_phone_question
import services

LOOK_AT = 12   # their latest appointments; each is one more read, and a number older than that is likely stale
KEEP_SECONDS = 600   # past_interpreters is asked again as the Requested interpreter box changes: one search is kept this long
_kept: dict[tuple[int, int, int], tuple[float, dict]] = {}
_kept_lock = threading.Lock()


def _their_rows(account_id: int, requester_id: int) -> list[dict]:
    """The requester's appointments in this account, as the appointment list gives them (one search by their name)."""
    client = services.client
    person = next((r for r in client.requesters(account_id) if r.get("id") == requester_id), None)
    name = text((person or {}).get("name")) or text((person or {}).get("email"))
    if not name:
        return []
    return [r for r in client.search_appointments(name) if r.get("clientId") == requester_id and r.get("companyId") == account_id and r.get("id")]


def past_interpreters(account_id: int, requester_id: int) -> dict[int, dict]:
    """Who has worked for this requester in this account: interpreter id -> {"times": how many of their appointments
    the interpreter was on, "last": the day of the latest one}. From the interpreters the appointment list shows on
    each (assigned ones, not everyone invited), so it reads nothing but the one search; kept for KEEP_SECONDS."""
    key = (id(services.client), int(account_id), int(requester_id))   # a new client (a test's fake) starts afresh
    with _kept_lock:
        hit = _kept.get(key)
        if hit and time.monotonic() - hit[0] < KEEP_SECONDS:
            return hit[1]
    found: dict[int, dict] = {}
    for row in sorted(_their_rows(account_id, requester_id), key=lambda r: str(r.get("startTime") or "")):
        starts = parse_utc(row.get("startTime"))
        for i in row.get("interpreters") or []:
            if isinstance(i, dict) and i.get("id"):
                entry = found.setdefault(i["id"], {"times": 0, "last": ""})
                entry["times"] += 1
                entry["last"] = day_label(starts.astimezone(zone(row.get("timezone")))) if starts else entry["last"]
    with _kept_lock:
        _kept[key] = (time.monotonic(), found)
    return found


def past_phones(account_id: int, requester_id: int) -> dict:
    """The phone numbers in the requester's phone question ("Requester Tel #") on their latest appointments in this
    account: {"phones": [{"number", "times", "last"}], "looked_at": how many appointments were read}. The number most
    recently given comes first; two spellings of one number count as one, shown the way it was last written. Answers
    that are not phone numbers are left out. Reads only: one search by the requester's name, then each appointment's
    own record, because the appointment list does not carry the answers."""
    client = services.client
    rows = _their_rows(account_id, requester_id)
    if not rows:
        return {"phones": [], "looked_at": 0}
    rows.sort(key=lambda r: r["id"], reverse=True)   # ids rise as appointments are made: the latest made first
    latest = rows[:LOOK_AT]
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(lambda r: client.appointment(r["id"]), latest))
    found: dict[str, dict] = {}
    for row, record in zip(latest, records):
        starts = parse_utc(row.get("startTime"))
        last = day_label(starts.astimezone(zone(row.get("timezone")))) if starts else ""
        for field in ((record or {}).get("customForm") or {}).get("fields") or []:
            if not isinstance(field, dict) or not is_phone_question(field.get("label")):
                continue
            for number in phones(field.get("value")):
                entry = found.setdefault(phone_key(number), {"number": number, "times": 0, "last": last})
                entry["times"] += 1
    return {"phones": list(found.values()), "looked_at": len(latest)}
