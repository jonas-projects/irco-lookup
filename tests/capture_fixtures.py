"""Capture the Boostlingo answers the tests replay. Reads only; run by hand when the fixtures need refreshing.

    .venv/Scripts/python.exe tests/capture_fixtures.py --account "<account name>" --inspect
    .venv/Scripts/python.exe tests/capture_fixtures.py --account "<account name>" --write

It signs in with the login in .env and asks Boostlingo what the New appointment form asks when an account is
picked: the lookup lists, the empty form, the account's settings, form, requesters, policies and notes. The
client is made dry, so it cannot write whatever happens.

Nothing raw touches the disk. --inspect prints the shape of each answer (keys and counts, plus a few entries of
the lookup lists) and writes nothing. --write scrubs every answer and writes tests/fixtures/boostlingo/replies.json:

  - lookup lists (languages, service types, time zones ...) name no person; only the lists the app reads are
    kept, and the long ones are cut down (the languages IRCO books often, the account's own service types, the
    time zones the form offers)
  - the account is renamed, and every other piece of text in its settings is emptied
  - requesters keep their ids; names, emails and phone numbers are made up; a handful are kept
  - the account's notes are replaced by one made-up line
  - the form keeps its questions and options (read the list --write prints: a question's options must not
    name people)
  - the policies keep only this account's entry

Read the file before committing it. tests/test_fixtures_clean.py also checks it for email addresses and phone
numbers that aren't the made-up ones.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "localapp"))

from dotenv import load_dotenv  # noqa: E402

from boostlingo import Boostlingo  # noqa: E402

OUT = HERE / "fixtures" / "boostlingo" / "replies.json"
ACCOUNT_NAME = "Example School Program"   # what the captured account is called in the fixtures
KEEP_REQUESTERS = 6
NOTES = "Bill to the program office. Minimum booking 1 hour."
SAFE_ACCOUNT_STRINGS = {"timezone"}       # text in the account's settings that is kept
GENERAL_LISTS = ("languages", "serviceTypes", "translationTypes", "communicationTypes")
APPOINTMENT_LISTS = ("consumerTypes", "statesInfo", "eventsInfo", "interpreterStatuses", "interpreterStatusNames", "priorities",
                     "serviceSubTypes", "genderPreferences", "recurrences", "appointmentTypes", "appointmentCancellationReasons",
                     "scheduledCallPaymentOptions")
BOOKED_OFTEN = 20                         # languages with at least this many appointments in languages.json are kept
ENGLISH = 9
NUMBER_WORDS = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]


def shape(value, depth: int = 0) -> str:
    """Keys and counts of an answer, never its values."""
    pad = "  " * depth
    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}: {type(v).__name__}[{len(v)}]")
                if depth < 2:
                    lines.append(shape(v, depth + 1))
            else:
                lines.append(f"{pad}{k}: {type(v).__name__}")
        return "\n".join(x for x in lines if x)
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, dict):
            keys: dict[str, None] = {}
            for item in value:
                if isinstance(item, dict):
                    keys.update(dict.fromkeys(item))
            return f"{pad}each: {', '.join(keys)}"
        return f"{pad}each: {type(first).__name__}"
    return ""


def empty_strings(value, keep: set[str], emptied: set[str], key: str = ""):
    """A copy with every string emptied, except under the keys in keep. Numbers, flags and nulls stay."""
    if isinstance(value, dict):
        return {k: empty_strings(v, keep, emptied, k) for k, v in value.items()}
    if isinstance(value, list):
        return [empty_strings(v, keep, emptied, key) for v in value]
    if isinstance(value, str) and key not in keep:
        if value:
            emptied.add(key)
        return ""
    return value


def scrub_account(item: dict, emptied: set[str]) -> dict:
    out = empty_strings(item, SAFE_ACCOUNT_STRINGS, emptied)
    if "name" in out:
        out["name"] = ACCOUNT_NAME
    return out


def scrub_requesters(found: dict, emptied: set[str]) -> dict:
    people = [p for p in found.get("items") or [] if isinstance(p, dict) and p.get("id")][:KEEP_REQUESTERS]
    out_items = []
    for n, p in enumerate(people, start=1):
        row = empty_strings(p, set(), emptied)
        row["name"] = f"Requester {NUMBER_WORDS[n - 1]}"
        row["email"] = f"requester{n}@example.org"
        if "phoneNumber" in row:
            row["phoneNumber"] = f"503-555-01{n:02d}"
        if "disabled" in row:
            row["disabled"] = n == len(people) and len(people) > 1   # the last one is disabled: the form leaves such people out
        out_items.append(row)
    out = {k: v for k, v in found.items() if k != "items"}
    out = empty_strings(out, set(), emptied)
    out["items"] = out_items
    for key in ("totalItems", "totalCount", "total"):
        if key in out:
            out[key] = len(out_items)
    if "totalPages" in out:
        out["totalPages"] = 1
    return out


def booked_languages() -> set[int]:
    counts = json.loads((HERE.parent / "localapp" / "languages.json").read_text(encoding="utf-8"))["languages"]
    return {l["id"] for l in counts if l.get("appointments", 0) >= BOOKED_OFTEN} | {ENGLISH}


def scrub(entry: dict, account_id: int, emptied: set[str], service_types: set[int]) -> dict | None:
    """One recorded request with its answer scrubbed, or None to leave it out."""
    path, reply = entry["path"], copy.deepcopy(entry["reply"])
    out = {"method": entry["method"], "path": path, "q": entry["q"], "body": entry["body"]}
    if path == "/api/web/dictionary/dictionaries":
        keep = booked_languages()
        reply = {k: reply.get(k) for k in GENERAL_LISTS}
        reply["languages"] = [l for l in reply["languages"] or [] if l.get("id") in keep]
    elif path == "/api/web/dictionary/appointment-dictionaries":
        reply = {k: reply.get(k) for k in APPOINTMENT_LISTS}
        reply["serviceSubTypes"] = [s for s in reply["serviceSubTypes"] or [] if s.get("serviceTypeId") in service_types]
    elif path == "/api/web/dictionary/timezones":
        import newform
        offered = set(newform.COMMON_TIMEZONES) | {"UTC"}
        reply = {"ianaToWindowsTimezones": [t for t in reply.get("ianaToWindowsTimezones") or [] if t.get("ianaTimezone") in offered]}
    elif path == "/api/web/appointment/appointment-edit":
        reply = empty_strings(reply, {"timezone", "duration", "startTime", "endTime", "name", "attribute"}, emptied)   # the empty form: its times and property names
    elif path == "/api/web/appointment/client-companies":
        items = [scrub_account(i, emptied) for i in reply.get("items") or [] if isinstance(i, dict) and i.get("id") == account_id]
        reply = {**empty_strings({k: v for k, v in reply.items() if k != "items"}, set(), emptied), "items": items}
        out["q"] = None
        out["any"] = True   # whatever name a test searches for, this is the account it finds
    elif path.startswith("/api/web/appointment/client-company/"):
        reply = scrub_account(reply, emptied)
        for key in ("opiLanguagePolicy", "osiLanguagePolicy", "vriLanguagePolicy", "otherLanguagePolicy"):
            if isinstance(reply.get(key), dict):
                reply[key]["languageConfigs"] = []   # hundreds of rows the app never reads
    elif path.startswith("/api/web/forms/form/appointment/"):
        pass   # the account's questions and their options; printed for review below
    elif path == "/api/web/appointment/clients":
        if (entry["q"] or {}).get("pageIndex") != 1:
            return None   # the first page's handful is all the tests need
        reply = scrub_requesters(reply, emptied)
    elif path.startswith("/api/web/list-policy/company-policy/"):
        mine = [p for p in reply.get("policies") or [] if isinstance(p, dict) and p.get("companyAccountId") == account_id]
        reply = {**{k: v for k, v in reply.items() if k != "policies"}, "policies": mine}
    elif path.startswith("/api/web/company-account/notes/"):
        reply = {**reply, "notes": NOTES} if isinstance(reply, dict) else NOTES
    else:
        print(f"  left out (no rule for it): {path}")
        return None
    out["reply"] = reply
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Capture and scrub the Boostlingo answers the tests replay (reads only).")
    ap.add_argument("--account", required=True, help="a client account, as Boostlingo names it")
    ap.add_argument("--inspect", action="store_true", help="print the shape of each answer; write nothing")
    ap.add_argument("--write", action="store_true", help=f"write {OUT.relative_to(HERE.parent)}")
    a = ap.parse_args()

    load_dotenv(HERE.parent / ".env")
    client = Boostlingo(os.environ.get("BOOSTLINGO_BASE_URL") or "https://irco.interpretmanager.com",
                        os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""), dry_run=True)
    recorded: list[dict] = []
    ask = client._request

    def recording(method, path, q=None, body=None):
        reply = ask(method, path, q=q, body=body)
        recorded.append({"method": method, "path": path, "q": copy.deepcopy(q), "body": copy.deepcopy(body), "reply": copy.deepcopy(reply)})
        return reply
    client._request = recording

    found = client.find_client_companies(a.account, limit=20)
    exact = [c for c in found if str(c.get("name") or "").strip().lower() == a.account.strip().lower()]
    if len(exact) != 1:
        raise SystemExit(f"\"{a.account}\" names {len(exact)} accounts exactly; Boostlingo offers: " + ", ".join(str(c.get("name")) for c in found[:10]))
    account_id = exact[0]["id"]
    client.dictionaries()
    client.new_appointment_defaults()
    client.client_company(account_id)
    form = client.account_form(account_id)
    client.requesters(account_id)
    client.list_policy(1)
    client.list_policy(2)
    client.timezones()
    client.account_notes(account_id)

    if a.inspect:
        for e in recorded:
            print(f"\n{e['method']} {e['path']}  q keys: {sorted(e['q']) if e['q'] else None}  ({len(json.dumps(e['reply']))} characters)")
            print(shape(e["reply"]))
            if e["path"].startswith("/api/web/dictionary/") and isinstance(e["reply"], dict):
                for k, v in e["reply"].items():   # a few entries of each lookup list, to see that it names no person
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        some = [str(i.get("name") or i.get("englishName") or i.get("displayName") or i.get("code") or "")[:30] for i in v[:4]]
                        print(f"      {k}: {some}")

    emptied: set[str] = set()
    service_types = set(client.list_policy(1).get(account_id) or []) | {(client.client_company(account_id) or {}).get("defaultServiceTypeId")}
    entries = [s for s in (scrub(e, account_id, emptied, service_types) for e in recorded) if s]
    print(f"\n{len(recorded)} requests recorded, {len(entries)} kept; text emptied under: {', '.join(sorted(emptied)) or 'nothing'}")
    print("\nThe form's questions (check that no option names a person):")
    for f in form.get("fields") or []:
        options = [str(o.get("name") or o.get("value") or "") for o in f.get("options") or [] if isinstance(o, dict)]
        print(f"  [{f.get('fieldId')}] format {f.get('fieldFormatTypeId')} type {f.get('fieldTypeId')}{' required' if f.get('required') else ''}: "
              f"{f.get('label')}" + (f"  -> {options}" if options else ""))
    if a.write:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps({"account_id": account_id, "account_name": ACCOUNT_NAME, "entries": entries},
                                  ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"\nwrote {OUT} ({OUT.stat().st_size // 1024} KB). Read it before committing.")


if __name__ == "__main__":
    main()
