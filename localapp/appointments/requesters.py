"""What a requester's earlier appointments say about them: the phone numbers they gave before."""

from concurrent.futures import ThreadPoolExecutor

from core.text import phone_key, phones, text
from core.timefmt import day_label, parse_utc, zone
from newform import is_phone_question
import services

LOOK_AT = 12   # their latest appointments; each is one more read, and a number older than that is likely stale


def past_phones(account_id: int, requester_id: int) -> dict:
    """The phone numbers in the requester's phone question ("Requester Tel #") on their latest appointments in this
    account: {"phones": [{"number", "times", "last"}], "looked_at": how many appointments were read}. The number most
    recently given comes first; two spellings of one number count as one, shown the way it was last written. Answers
    that are not phone numbers are left out. Reads only: one search by the requester's name, then each appointment's
    own record, because the appointment list does not carry the answers."""
    client = services.client
    person = next((r for r in client.requesters(account_id) if r.get("id") == requester_id), None)
    name = text((person or {}).get("name")) or text((person or {}).get("email"))
    if not name:
        return {"phones": [], "looked_at": 0}
    rows = [r for r in client.search_appointments(name) if r.get("clientId") == requester_id and r.get("companyId") == account_id and r.get("id")]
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
