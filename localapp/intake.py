"""Prefill the New appointment form from an interpreter request.

    python localapp/intake.py --json request.json        (or  --json -  to read stdin)
    python localapp/intake.py --json request.json --no-open --print-url

Takes the details pulled out of a request email (see .claude/skills/interpreter-request-intake),
resolves names to Boostlingo ids with the same read-only lookups the form uses, builds the
form's address (every field of /new lives in its query string), starts IRCO lookup if it
isn't running, and opens the prefilled form in the browser. Nothing is saved or sent to
Boostlingo: the form still shows a preview, and saving stays in Boostlingo.

The JSON keys (all optional except account):

  account            client account name, as Boostlingo lists it (fuzzy; must resolve to one)
  requester          requester's email address or name (someone in the account)
  subject            Boostlingo subject line
  mode               onsite | telephonic | third_party   (video/Zoom/Teams/Meet = third_party)
  interpretation     consecutive | simultaneous | whisper   (onsite type; default consecutive)
  language_to        e.g. "Spanish"      language_from    default English
  gender             e.g. "Female Preferred" (Boostlingo's gender preference names)
  interpreters       number of interpreters on one appointment (Boostlingo's own count; normally 1)
  broadcast          false to leave "Broadcast after creating" unticked; the form ticks it by default (each
                     appointment is then broadcast to every eligible interpreter, banned ones skipped)
  requested_interpreter  full name(s) the email asks for; a broadcast then goes to them first, or only to them
  excluded_interpreters  full name(s) the email says must not get the job (a conflict of interest), as a string or
                     a list; the form's Don't invite box, left out of every broadcast of it
  copies             identical appointments to create for each date, e.g. one per interpreter for the
                     same session (IRCO books one appointment per interpreter)
  appointment_type   "New/Initial" or "Follow-Up"
  service            service type name (otherwise the account's default)
  dates              ["YYYY-MM-DD", ...]   (one appointment per date)
  start, end         "9:30 AM", "14:00" ...      duration   "1:00", "90 min", "1.5 hr"
  timezone           IANA name (otherwise the account's)
  address            street address or place name (onsite: saved locations are tried first)
  suite              apartment, unit, suite, room or floor, as written ("Apt 12"); saved as the address's second line.
                     One left inside address is moved here, because the address is matched to a place on the map
                     and the place has no apartment
  consumer           {"type": "Person", "first": ..., "last": ..., "dob": "YYYY-MM-DD", "phone": ..., "mrn": ..., "email": ...}
  description        client-facing description       notes   internal notes for PM
  fields             {"<question label>": "<answer>"}  the account's own questions, e.g. "Requester Tel #",
                     "Billing Code", "Meeting Link" (text), and questions with options, answered with an option's text.
                     "Will this meeting be recorded?" takes Yes or No: Yes is the records-and-sharing option
                     ("Yes, training" the training one); No, or anything else, is not recorded
  bookings           [{"dates": [...], "start": ..., "end": ..., "duration": ..., "language_to": ...}, ...]
                     further appointments that share everything else (More bookings rows)

Prints what was filled, what couldn't be resolved (left for the scheduler), and the URL.

    python localapp/intake.py --account-info "MECP"

prints the account as Boostlingo resolves it, its notes, and whether it bills travel (IRCO's rule:
only when the notes mention travel without saying no), so the intake skill knows whether to work
out travel before it fills the form.

    python localapp/intake.py --travel "17227 SE Powell Blvd, Portland, OR 97236" --date 2027-01-11

prints the drive from IRCO Main at 5:00 am on that date (Google Routes API, pessimistic traffic),
the travel total by IRCO's rule and the directions link. Needs GOOGLE_MAPS_API_KEY with Routes API.

    python localapp/intake.py --interpreter "Ana" --language Spanish --account "Example Account" --requester requester1@example.org

prints who in Boostlingo each name means and the one that would be picked; with --account and --requester, a
first name that fits several is settled by who was on that requester's bookings, as the New appointment page does.

    python localapp/intake.py --coverage --ohp DM901T2V --date 2027-01-11
    python localapp/intake.py --coverage --last "One" --dob 2015-01-31 --date 2027-01-11 [--dental]

prints a CareOregon client's coverage on that date, as the running IRCO lookup reads it from the
HealthTrio window you are signed in to (the same lookup the paste box makes). Read only: it never
starts the app, opens HealthTrio or signs in; when either isn't ready it says so and exits with 2.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(HERE.parent / ".env")

from boostlingo import Boostlingo, BoostlingoError  # noqa: E402
from places import Places, PlacesError  # noqa: E402
from core.text import (CALL_LINE, LINK_PART, REMINDER_TAG, SCHEDULING_CALL_MINUTES, is_phone, is_scheduling_call, plural,  # noqa: E402
                       requested_first_names, requester_phones, says_who_calls, split_unit, with_call_line, with_link_part,
                       with_reminder_tag, with_requester_phone, family_phones, without_reminder_tag)
import checks  # noqa: E402
import interpreter_names  # noqa: E402
import newform  # noqa: E402
import travel  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("IRCO_TOOLS_PORT", "8765"))
BASE_URL = os.environ.get("BOOSTLINGO_BASE_URL") or "https://irco.interpretmanager.com"
MODES = {"onsite": "onsite", "on site": "onsite", "in person": "onsite", "in-person": "onsite",
         "telephonic": "opi", "phone": "opi", "opi": "opi",
         "third_party": "third", "third party": "third", "third party platform": "third", "virtual": "third",
         "video": "third", "zoom": "third", "teams": "third", "google meet": "third", "meet": "third", "webex": "third",
         "vri": "third"}
ONSITE_TYPES = {"consecutive": 1, "simultaneous": 4, "whisper": 5}


class IntakeError(Exception):
    """A request the form can't be filled from; the message says why, for the scheduler."""


class Report:
    def __init__(self):
        self.filled: list[str] = []
        self.left: list[str] = []

    def ok(self, what: str) -> None:
        self.filled.append(what)

    def skip(self, what: str) -> None:
        self.left.append(what)


def norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def pick(candidates: list[tuple[int, str]], wanted: str, what: str, report: Report) -> int | None:
    """One id for a name: exact, then starts-with, then contains; anything else is left to the scheduler."""
    w = norm(wanted)
    if not w:
        return None
    for test in (lambda n: n == w, lambda n: n.startswith(w), lambda n: w in n, lambda n: n.split(" - ")[0] == w):
        hits = [(i, n) for i, n in candidates if test(norm(n))]
        if len(hits) == 1:
            report.ok(f"{what}: {hits[0][1]}")
            return hits[0][0]
        if len(hits) > 1 and test is not None:
            exact = [h for h in hits if norm(h[1]).split(" - ")[0] == w]
            if len(exact) == 1:
                report.ok(f"{what}: {exact[0][1]}")
                return exact[0][0]
            if len(hits) <= 6:
                report.skip(f"{what}: \"{wanted}\" matches several ({', '.join(n for _, n in hits)})")
                return None
    report.skip(f"{what}: no match for \"{wanted}\"")
    return None


def recorded_option(options: list[tuple[int, str]], answer: str, label: str, report: Report) -> int | None:
    """The option for the "Will this meeting be recorded?" question. A request answers it Yes or No, and the
    form's options are sentences, two of which start with Yes, so matching by name alone left a plain Yes
    unmatched and the booking saved as not recorded. An answer that is an option's own text picks that option.
    A plain Yes is the records-and-sharing option, or the training one when the answer says training. A plain
    No is the not-recorded option, and so is anything that says neither: that is what the form starts at."""
    a = norm(answer)
    exact = [o for o in options if norm(o[1]) == a]
    no = next((o for o in options if "not recorded" in norm(o[1]) or norm(o[1]).startswith("no")), None)
    yes = [o for o in options if norm(o[1]).startswith("yes")]
    understood = True
    if len(exact) == 1:
        chosen = exact[0]
    elif re.match(r"(yes|y|true)\b", a) and yes:
        training = [o for o in yes if "training" in norm(o[1])]
        chosen = (training if "training" in a and training else [o for o in yes if o not in training] or yes)[0]
    else:
        chosen, understood = no, bool(re.match(r"(no|n|not|false)\b", a))
    if not chosen:
        report.skip(f"\"{label}\": no option fits \"{answer}\"")
        return None
    if understood:
        report.ok(f"\"{label}\": {chosen[1]}")
    else:
        report.skip(f"\"{label}\": \"{answer}\" says neither yes nor no; left at \"{chosen[1]}\"")
    return chosen[0]


def parse_time(text) -> str | None:
    """'9:30 AM', '9am', '14:00', '2 pm' -> 'HH:MM'."""
    t = norm(text).replace(".", "")
    if not t:
        return None
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?", t)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap:
        if ap.startswith("p") and h != 12:
            h += 12
        if ap.startswith("a") and h == 12:
            h = 0
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return f"{h:02d}:{mi:02d}"


def parse_duration(text) -> str | None:
    """'1:00', '90 min', '1.5 hr', '2 hours' -> 'HH:MM'."""
    t = norm(text)
    if not t:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours)", t)
    if m:
        minutes = round(float(m.group(1)) * 60)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    m = re.fullmatch(r"(\d+)\s*(m|min|mins|minutes)", t)
    if m:
        minutes = int(m.group(1))
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    return None


def parse_date(text) -> str | None:
    t = str(text or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def minimum_hour(start: str | None, end: str | None, duration: str | None) -> tuple[str | None, str | None, str]:
    """IRCO books at least an hour, counted from the start time: a 7:30–8:00 PM request is booked
    7:30–8:30 PM. Returns (end, duration, note); the note says what was extended, or is empty."""
    def minutes(hhmm):
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    if start and end:
        length = minutes(end) - minutes(start)
        if 0 < length < 60:
            new_end = (minutes(start) + 60) % (24 * 60)
            return f"{new_end // 60:02d}:{new_end % 60:02d}", duration, f"End {end} extended to {new_end // 60:02d}:{new_end % 60:02d}: IRCO's 1-hour minimum from the start time"
    elif duration and 0 < minutes(duration) < 60:
        return end, "01:00", f"Duration {duration} extended to 01:00: IRCO's 1-hour minimum"
    return end, duration, ""


def time_params(prefix: str, hhmm: str | None) -> dict:
    if not hhmm:
        return {}
    if hhmm in newform.TIME_VALUES:
        return {prefix: hhmm}
    return {prefix: newform.OTHER_TIME, f"{prefix}_custom": hhmm}


def app_running() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def ask_app(path: str, body: dict, timeout: float = 200) -> tuple[int, dict]:
    """POST JSON to the running IRCO lookup on this computer: (HTTP status, its answer). Status 0 when it isn't running."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"http://{HOST}:{PORT}{path}", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except (urllib.error.URLError, OSError):
        return 0, {}


def coverage_info(details: dict, ask=ask_app) -> int:
    """Print a CareOregon client's coverage as the running app finds it in HealthTrio. 0 when HealthTrio was
    asked (whatever it found), 2 when it couldn't be."""
    status, answer = ask("/new/coverage", details)
    if status == 0:
        print(f"Coverage: not checked. IRCO lookup isn't running on this computer (port {PORT}). "
              "Start it, sign in to HealthTrio from its header, then run this again.")
        return 2
    if not answer.get("ok"):
        print(f"Coverage: not checked. {answer.get('error') or f'IRCO lookup answered HTTP {status}.'}")
        return 2
    cov = answer["coverage"]
    on = datetime.strptime(cov["asof"], "%Y-%m-%d").strftime("%m/%d/%Y")
    found = f"{cov.get('first', '')} {cov.get('last', '')}".strip()
    print(f"CareOregon coverage on {on} (HealthTrio, through IRCO lookup):")
    if cov.get("status") == "active":
        print(f"Status: active, found by {cov.get('how')}")
        print(f"Member: {found}, born {cov.get('dob') or 'not shown'}, member ID {cov.get('member_id') or 'not shown'}")
        print(f"Benefit plan: {cov.get('plan') or 'not shown'}" + (f" ({cov['product']})" if cov.get("product") else ""))
        if cov.get("start") or cov.get("end"):
            print(f"Plan dates: {cov.get('start') or '?'} - {cov.get('end') or 'open'}")
        if cov.get("member_id"):   # HealthTrio's member ID can carry a plan suffix (EN701G1H_BRG); the OHP id is the part before it
            print(f"OHP/Billing Code: {cov['member_id'].split('_')[0]}")
    elif cov.get("status") == "expired":
        print(f"Status: no eligibility on {on}, found by {cov.get('how')}" + (f": {found}" if found else ""))
        print("Check the client's details and coverage with the requester.")
    else:
        print(f"Status: not found (searched by {cov.get('how') or 'member ID'})")
        print("Check the client's name, date of birth and OHP id with the requester.")
    return 0


def start_app() -> bool:
    env = dict(os.environ, IRCO_TOOLS_NO_BROWSER="1")
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen([sys.executable, str(HERE / "run.py")], env=env, creationflags=flags, close_fds=True)
    for _ in range(40):
        if app_running():
            return True
        time.sleep(0.25)
    return False


def resolve_account(name: str, client: Boostlingo, report: Report) -> int | None:
    found = client.find_client_companies(name, limit=20)
    if not found and " " in name:
        found = client.find_client_companies(" ".join(name.split()[:2]), limit=20)
    account_id = pick([(a["id"], a.get("name") or "") for a in found if a.get("id")], name, "Account", report)
    if account_id is None and found:
        report.left.append("Open the form and choose the account by hand: " + ", ".join((a.get("name") or "") for a in found[:8]))
    return account_id


def account_info(name: str, client: Boostlingo) -> int:
    """Print what the skill needs to know about an account before filling the form."""
    report = Report()
    account_id = resolve_account(name, client, report)
    if account_id is None:
        print("Account: couldn't resolve \"" + name + "\"")
        for line in report.left:
            print("  - " + line)
        return 2
    cc = client.client_company(account_id) or {}
    notes = client.account_notes(account_id)
    travel = newform.travel_policy(notes)
    dicts = client.dictionaries()
    service = next((s.get("name") or s.get("code") for s in dicts.get("serviceTypes") or [] if s.get("id") == cc.get("defaultServiceTypeId")), "")
    print(f"Account: {cc.get('name')} (id {account_id})")
    print(f"Timezone: {cc.get('timezone') or ''}")
    print(f"Default service type: {service}")
    verdict = {"allowed": "yes, the account bills travel", "not allowed": "no, the account doesn't bill travel",
               "not mentioned": "no, the notes don't mention travel"}[travel["status"]]
    print(f"Travel: {verdict}" + (f' ("{travel["evidence"]}")' if travel["evidence"] else ""))
    print("Notes:")
    print("  " + (notes.strip().replace("\n", "\n  ") if notes.strip() else "(none)"))
    return 0


def requester_hits(requester: str, account_id: int, client: Boostlingo) -> list[dict]:
    """The account's active requesters a request's requester means: the one with that email address, else everyone
    whose name holds every word given."""
    want = norm(requester)
    people = [r for r in client.requesters(account_id) if r.get("id") and not r.get("disabled")]
    by_email = [r for r in people if norm(r.get("email")) == want]
    words = [w for w in re.split(r"[\s,]+", want) if w and "@" not in w]
    return by_email or [r for r in people if words and all(w in norm(r.get("name")) for w in words)]


def interpreter_info(requested: str, language: str, client: Boostlingo, account: str = "", requester: str = "") -> int:
    """Print who in Boostlingo each requested name means (the skill's check before it writes requested_interpreter):
    the closest active interpreters, those listed for the language marked, and the one that would be picked. With the
    account and the requester (email or name), a first name that fits several ("Ana") is settled the way the New
    appointment page does it: by who was on that requester's bookings (appointments.requesters.past_interpreters)."""
    report = Report()
    language_id = None
    if language:
        import languages as langlist
        dicts = client.dictionaries()
        choices = [(l["id"], l.get("englishName") or l.get("name") or "") for l in dicts.get("languages") or [] if l.get("enabled") and l.get("id")]
        language_id = langlist.preferred_id(language) or pick(choices, language, "Language", report)
    worked: dict = {}
    if account and requester:
        account_id = resolve_account(account, client, report)
        hits = requester_hits(requester, account_id, client) if account_id else []
        if len(hits) == 1:
            import services
            from appointments.requesters import past_interpreters
            services.client = client   # the app's shared client, set here as create_app() does
            worked = past_interpreters(account_id, hits[0]["id"])
            print(f"Requester: {hits[0].get('name')}: {plural(len(worked), 'interpreter')} on their bookings in this account")
        else:
            print(f"Requester: couldn't tell who \"{requester}\" is in that account, so their past bookings weren't used"
                  + (f" ({len(hits)} match)" if hits else "") + ("; give their email address" if "@" not in requester else ""))
    speaks = {p["id"] for p in client.interpreters(language_id)} if language_id else set()
    matches = interpreter_names.match(requested, client.interpreters(), speaks, worked)
    if not matches:
        print("Interpreter: no name given")
        return 2
    for m in matches:
        picked = next((o for o in m["options"] if o["id"] == m["picked"]), None)
        how = f"picked: on {picked['worked']} of this requester's bookings, the latest {picked['last']}" if picked and m["why"] == "history" else "picked"
        print(f"{m['asked']}: " + (f"{picked['name']} ({how})" if picked else "choose one below" if m["options"] else "nobody in Boostlingo has a name close to this"))
        for o in m["options"]:
            print(f"  - {o['name']}" + (" · listed for the language" if o["speaks"] else "")
                  + (f" · on {o['worked']} of this requester's bookings" if o["worked"] else "") + f" · fit {o['score']:.2f}")
    return 0 if all(m["picked"] for m in matches) else 1


CITY_RE = re.compile(r",\s*([A-Za-z .'-]+?)\s*,?\s+(?:OR|WA|Oregon|Washington)\b", re.I)


def city_of(address: str) -> str:
    """"West Linn" from "Cedaroak Park Primary School, 4515 Cedaroak Dr., West Linn, OR 97068"; "" when unclear."""
    m = CITY_RE.search(address or "")
    return m.group(1).strip() if m else ""


REQUEST_ID = re.compile(r"^\s*(\d{3,8}-[A-Z]{2,6})\s*\|\s*")   # "75138-PPS | ": a LinguistLink id stays first


def with_prefix(subject: str, prefix: str) -> str:
    """The subject with the travel pay prefix in front, after a request id when the subject starts with one."""
    subject = (subject or "").strip()
    if not subject:
        return prefix
    m = REQUEST_ID.match(subject)
    if m:
        return f"{m.group(1)} | {prefix} | {subject[m.end():]}"
    return f"{prefix} | {subject}"


def travel_for(request: dict, account_id: int | None, zone: str, client: Boostlingo, key: str) -> tuple[dict, list[str]]:
    """Field 17 of the intake skill, for a request block the app prepared: whether travel pay applies (the account
    bills travel, the job is on site, the address is outside Portland), the drive from IRCO Main by IRCO's method,
    and the total. When travel applies the subject gets the travel pay prefix and the notes the calculation, the
    way the skill writes them. zone is Claude's reading of the address: "Portland", "Portland edge",
    "outside Portland", "no address" or "not on site". Returns (what was found, flags for the scheduler)."""
    flags: list[str] = []
    subject = str(request.get("subject") or "")
    if norm(request.get("mode")) != "onsite":
        return {"status": "N/A (not on site)"}, flags
    policy = newform.travel_policy(client.account_notes(account_id)) if account_id else {"status": "not mentioned", "evidence": ""}
    if policy["status"] != "allowed":
        why = "account doesn't bill travel" if policy["status"] == "not allowed" else "account notes don't mention travel"
        return {"status": f"N/A ({why})", "evidence": policy["evidence"]}, flags
    found = {"evidence": policy["evidence"]}
    address = str(request.get("address") or "").strip()
    if not address:
        flags.append("Address missing for an on-site job: ask the requester, then work out travel (this account bills it).")
        return {**found, "status": "Unknown - address missing"}, flags
    link = travel.directions_link(address)
    found["link"] = link
    city = city_of(address)
    zone = (zone or "").strip().lower()
    if zone in ("", "unknown", "no address"):
        zone = "portland" if city.lower() == "portland" else ("outside portland" if city else "unknown")
    if zone == "portland":
        return {**found, "status": "No (Portland)"}, flags
    if zone != "outside portland":
        flags.append("Travel: the address may be outside Portland city limits (check it on portlandmaps.com). If it is, "
                     "add +$[check map]hr Travel Pay to the subject and work out the drive from IRCO Main (directions link in Travel).")
        return {**found, "status": "Possibly - verify city limits"}, flags
    first = next((d for d in (parse_date(x) for x in (request.get("dates") or [])) if d), "")
    try:
        on = datetime.strptime(first, "%Y-%m-%d").date() if first else datetime.now(travel.TZ).date()
    except ValueError:
        on = datetime.now(travel.TZ).date()
    hours = None
    try:
        result = travel.drive(address, on, key)
        lines = [l for l in travel.report(result).splitlines() if not l.startswith("Subject prefix")]
        top = result["routes"][0]
        hours = top["hours"]
        prefix = f"+${travel.hours_text(hours)}hr Travel Pay"
        for r in result["routes"][1:]:
            if r["hours"] > hours:   # only when the other route would change the total
                flags.append(f"Travel: another route (via {r['via']}, {r['minutes']} min) would give "
                             f"{travel.hours_text(r['hours'], True)} instead of {travel.hours_text(hours, True)}.")
        if result["moved"]:
            flags.append(f"Travel: 5:00 am on {on:%m/%d/%Y} has passed, so the drive time is for the same weekday next week.")
    except travel.TravelError as exc:
        prefix = "+$[check map]hr Travel Pay"
        lines = [f"Directions from IRCO Main: {link}", f"Couldn't get the drive time: {exc}",
                 "Open the link, choose Depart at 5:00 am on the assignment date, take the biggest time of the top route, "
                 "x 2, 1 hr minimum, rounded up to the next quarter hour."]
        flags.append(f"Travel: couldn't get the drive time ({exc}). The subject says [check map]: fill in the hours from the directions link.")
    if "travel pay" not in subject.lower():
        request["subject"] = with_prefix(subject, prefix)
    notes = str(request.get("notes") or "").strip()
    request["notes"] = (notes + ("\n\n" if notes else "") + f"Travel (IRCO Main to {address}):\n" + "\n".join(lines)).strip()
    return {**found, "status": f"Yes - outside Portland ({city})" if city and city.lower() != "portland" else "Yes - outside Portland", "hours": hours,
            "prefix": prefix, "lines": lines}, flags


def without_unreachable_reminder(q: dict) -> str:
    """The subject of the form's query `q` for an in-person appointment nobody can make a reminder call for: no phone on
    the consumer (`c_phone`, `c_mobile`) and no "Family Contact:" line in the description. Then a "Reminder Call
    Needed" part is left out. Any other appointment's subject is returned as it is."""
    subject = str(q.get("subject") or "")
    if q.get("comm") != "onsite" or str(q.get("c_phone") or "").strip() or str(q.get("c_mobile") or "").strip() \
            or family_phones(q.get("description")):
        return subject
    return without_reminder_tag(subject)


def build(request: dict, client: Boostlingo, places: Places, report: Report) -> dict:
    """The form's query parameters for one request."""
    q: dict = {}
    dicts = client.dictionaries()

    # Account (required: the form is per account)
    name = str(request.get("account") or "").strip()
    if not name:
        raise IntakeError("The request needs an \"account\" (the client account name).")
    account_id = resolve_account(name, client, report)
    if account_id is None:
        raise IntakeError("Couldn't resolve the account; the form can't be prefilled without it.\n" + "\n".join(report.left))
    q["account"] = account_id
    cc = client.client_company(account_id) or {}
    travel = newform.travel_policy(client.account_notes(account_id))
    if travel["status"] != "allowed" and "travel pay" in str(request.get("subject") or "").lower():
        report.skip("Subject has a travel pay prefix, but the account notes "
                    + ("say travel isn't billed" if travel["status"] == "not allowed" else "don't mention travel")
                    + (f' ("{travel["evidence"]}")' if travel["evidence"] else "") + "; remove it unless agreed")

    # Communication type and onsite type
    mode = MODES.get(norm(request.get("mode")))
    if mode:
        q["comm"] = mode
        report.ok(f"Communication type: {dict((k, l) for k, l, _ in newform.COMM_GROUPS)[mode]}")
    elif request.get("mode"):
        report.skip(f"Mode: didn't recognise \"{request['mode']}\"")
    interp = norm(request.get("interpretation"))
    if mode == "onsite":
        q["onsite_type"] = ONSITE_TYPES.get(interp, 1)
        if interp in ONSITE_TYPES:
            report.ok(f"Onsite type: {interp}")
        elif interp:
            report.skip(f"Onsite type: \"{request['interpretation']}\" not recognised; left as Consecutive")

    # Languages, gender, appointment type, service type
    languages = [(l["id"], l.get("englishName") or l.get("name") or "") for l in dicts.get("languages") or [] if l.get("enabled") and l.get("id")]
    if request.get("language_to"):
        import languages as langlist   # the entry IRCO books for a name that fits several (languages.json)
        lt = langlist.preferred_id(request["language_to"])
        if lt and lt in dict(languages):
            report.ok(f"Language To: {dict(languages)[lt]}")
        else:
            lt = pick(languages, request["language_to"], "Language To", report)
        if lt:
            q["lang_to"] = lt
    if request.get("language_from"):
        lf = pick(languages, request["language_from"], "Language From", report)
        if lf:
            q["lang_from"] = lf
    if request.get("gender"):
        g = pick([(x["id"], x.get("displayName") or x.get("name") or "") for x in dicts.get("genderPreferences") or []], request["gender"], "Gender preference", report)
        if g:
            q["gender"] = g
    if request.get("appointment_type"):
        at = pick([(x["id"], x.get("name") or "") for x in dicts.get("appointmentTypes") or []], request["appointment_type"], "Appointment type", report)
        if at:
            q["appointment_type"] = at
    if request.get("service"):
        allowed = client.list_policy(1).get(account_id)
        types = [(s["id"], s.get("name") or s.get("code") or "") for s in dicts.get("serviceTypes") or []
                 if s.get("id") and (allowed is None and s.get("enabled") or allowed is not None and s["id"] in allowed)]
        st = pick(types, request["service"], "Service delivery", report)
        if st:
            q["service_type"] = st
    if request.get("copies"):
        try:
            q["copies"] = max(1, min(int(request["copies"]), 40))
            report.ok(f"Copies: {q['copies']} identical appointments per date")
        except (TypeError, ValueError):
            report.skip(f"Copies: \"{request['copies']}\" isn't a number")
    # The form ticks Broadcast after creating by itself; a request only needs to say so when it should be off
    if "broadcast" in request and request["broadcast"] is not None:
        on = request["broadcast"] is True or str(request["broadcast"]).lower() in ("1", "true", "yes")
        q["broadcast"] = "1" if on else "0"
        report.ok("Broadcast after creating: " + ("on (every eligible interpreter except banned ones)" if on else "off, as the request says"))
    if str(request.get("requested_interpreter") or "").strip():
        q["requested"] = str(request["requested_interpreter"]).strip()
        report.ok(f"Requested interpreter: {q['requested']} (a broadcast goes to them first, or only to them, as usual for the language)")
    excluded = request.get("excluded_interpreters")
    excluded = ", ".join(str(x).strip() for x in excluded if str(x).strip()) if isinstance(excluded, list) else str(excluded or "").strip()
    if excluded:
        q["excluded"] = excluded
        report.ok(f"Don't invite: {excluded} (left out of every broadcast of it)")
    if request.get("interpreters"):
        try:
            q["interpreters"] = max(1, min(int(request["interpreters"]), 20))
            report.ok(f"Interpreters: {q['interpreters']}")
        except (TypeError, ValueError):
            report.skip(f"Interpreters: \"{request['interpreters']}\" isn't a number")

    # Requester
    if request.get("requester"):
        hits = requester_hits(request["requester"], account_id, client)
        if len(hits) == 1:
            q["requester"] = hits[0]["id"]
            report.ok(f"Requestor: {hits[0].get('name')} ({hits[0].get('email')})")
        elif hits:
            report.skip(f"Requestor: \"{request['requester']}\" matches several: " + ", ".join(f"{r.get('name')} <{r.get('email')}>" for r in hits[:6]))
        else:
            report.skip(f"Requestor: nobody in {cc.get('name') or 'the account'} matches \"{request['requester']}\" (invite them in Boostlingo, or pick by hand)")

    # Text fields. The request's notes (travel, coverage, billing lines) are the scheduler's own: they fill Local notes,
    # which stays on this computer. Notes for PM is sent to Boostlingo and holds only what the scheduler types there.
    for key, param, label in (("subject", "subject", "Subject"), ("description", "description", "Description"),
                              ("notes", "local_notes", "Local notes"), ("suite", "suite", "Suite")):
        if str(request.get(key) or "").strip():
            q[param] = str(request[key]).strip()
            report.ok(f"{label}: filled")
    # The subject names a requested interpreter by first name only; the full name is what the broadcast matches, so
    # it is kept in the Requested interpreter box before the subject is shortened.
    if q.get("subject"):
        in_subject = checks.requested_names(q["subject"])
        if in_subject and not q.get("requested"):
            q["requested"] = " or ".join(in_subject)
            report.ok(f"Requested interpreter: {q['requested']} (taken from the subject)")
        short = requested_first_names(q["subject"])
        if short != q["subject"]:
            q["subject"] = short
            report.ok("Subject: only the first name after \"Requested:\"")
        tagged = with_reminder_tag(q["subject"])
        if tagged != q["subject"]:
            q["subject"] = tagged
            report.ok(f"Subject: \"{REMINDER_TAG}\"")
        if mode == "third":   # a virtual appointment's subject says the link to use is the one in the description
            linked = with_link_part(q["subject"])
            if linked != q["subject"]:
                q["subject"] = linked
                report.ok(f"Subject: \"{LINK_PART}\" after the platform")

    # Dates and times
    dates = [d for d in (parse_date(x) for x in (request.get("dates") or [])) if d]
    bad = [x for x in (request.get("dates") or []) if not parse_date(x)]
    if dates:
        q["dates"] = ",".join(sorted(set(dates)))
        report.ok(f"Dates: {len(set(dates))}")
    if bad:
        report.skip(f"Dates not understood: {', '.join(map(str, bad))}")
    start, end = parse_time(request.get("start")), parse_time(request.get("end"))
    duration = parse_duration(request.get("duration"))
    if is_scheduling_call(request.get("subject")):   # 15 minutes, the one exception to the hour minimum
        if not end and not duration:
            duration = f"00:{SCHEDULING_CALL_MINUTES:02d}"
            report.ok(f"Duration: {SCHEDULING_CALL_MINUTES} min, a scheduling call")
    else:
        end, duration, extended = minimum_hour(start, end, duration)
        if extended:
            report.ok(extended)
    q.update(time_params("start", start))
    if start:
        report.ok(f"Start: {start}")
    elif request.get("start"):
        report.skip(f"Start time not understood: \"{request['start']}\"")
    if end:
        q.update(time_params("end", end))
        q["time_mode"] = "end"
        report.ok(f"End: {end}")
    elif duration:
        q["duration"] = duration
        q["time_mode"] = "duration"
        report.ok(f"Duration: {duration}")
    elif request.get("end") or request.get("duration"):
        report.skip("End time / duration not understood")
    if request.get("timezone"):
        q["tz"] = str(request["timezone"]).strip()

    # Location: a saved location of the account first (onsite), then a real place; never free text
    address = str(request.get("address") or "").strip()
    # An apartment or unit written into the address would be lost when the address is matched to a place:
    # it goes into Suite/Room # (beside whatever the request already put there) and the place is looked up without it.
    address, unit = split_unit(address)
    if unit:
        given = str(q.get("suite") or "")
        if not given:
            q["suite"] = unit
        elif unit.lower() not in given.lower():
            q["suite"] = f"{unit}, {given}"
        report.ok(f"Apt/Suite/Room #: \"{q['suite']}\" (the unit was written inside the address)")
    if address:
        chosen = None
        if mode == "onsite":
            saved = client.find_saved_locations(address, limit=12)
            number = re.match(r"\s*(\d+)\b", address)
            number = number.group(1) if number else None

            def fits(s: dict) -> bool:  # the saved location's name is the address, or its street number matches
                loc = s.get("location") or {}
                text = norm(f"{loc.get('displayName') or ''} {loc.get('streetAddress') or ''} {loc.get('addressLine1') or ''}")
                return norm(s.get("name")) == norm(address) or bool(number and re.search(r"\b" + re.escape(number) + r"\b", text))
            mine = [s for s in saved if s.get("companyAccountId") == account_id and s.get("id") and fits(s)]
            if mine:
                s = mine[0]
                loc = s.get("location") or {}
                chosen = (f"saved:{s['id']}", f"{s.get('name')}, {loc.get('displayName') or loc.get('name') or ''}")
                report.ok(f"Location: saved location \"{s.get('name')}\"")
        if not chosen:
            try:
                sugg = places.suggest(address)
            except PlacesError as exc:
                sugg = []
                report.skip(f"Location: address lookup failed ({exc})")
            if sugg:
                top = sugg[0]
                chosen = (top["key"], top["label"] + (", " + top["detail"] if top.get("detail") else ""))
                report.ok(f"Location: {chosen[1]}" + (" (first of several; check it)" if len(sugg) > 1 else ""))
            elif not any("Location" in x for x in report.left):
                report.skip(f"Location: no place found for \"{address}\"; typed into the box to search")
        q["place_q"] = chosen[1] if chosen else address
        if chosen:
            q["place"] = chosen[0]

    # Consumer
    consumer = request.get("consumer") or {}
    if isinstance(consumer, dict) and any(consumer.values()):
        types = [(t["id"], t.get("name") or "") for t in dicts.get("consumerTypes") or [] if t.get("id")]
        ct = pick(types, consumer.get("type") or "Person", "Consumer type", report)
        if ct:
            q["consumer_type"] = ct
        for key, param in (("first", "c_first"), ("last", "c_last"), ("phone", "c_phone"), ("mrn", "c_mrn"),
                           ("email", "c_email"), ("mobile", "c_mobile")):
            if str(consumer.get(key) or "").strip():
                q[param] = str(consumer[key]).strip()
        if consumer.get("dob"):
            dob = parse_date(consumer["dob"])
            if dob:
                q["c_dob"] = dob
            else:
                report.skip(f"Consumer date of birth not understood: \"{consumer['dob']}\"")
        if q.get("c_first"):
            report.ok(f"Consumer: {q['c_first']} {q.get('c_last', '')}".strip())

    # The account's own questions, by label
    fields = request.get("fields") or {}
    if isinstance(fields, dict) and fields:
        form = client.account_form(account_id)
        questions = [f for f in form.get("fields") or [] if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT and f.get("fieldId")]
        for label, answer in fields.items():
            if answer in (None, ""):
                continue
            squash = lambda s: re.sub(r"[^a-z0-9]", "", norm(s))   # "Requester Tel #" is "Requester Tel#" on some accounts
            hits = ([f for f in questions if norm(f.get("label")) == norm(label)]
                    or [f for f in questions if squash(f.get("label")) == squash(label)]
                    or [f for f in questions if norm(label) in norm(f.get("label"))])
            if len(hits) != 1:
                why = "not on this account's form" if not hits else "matches several questions"
                report.skip(f"Question \"{label}\": {why}")
                continue
            f = hits[0]
            opts = [(o.get("id"), o.get("name") or o.get("value") or "") for o in f.get("options") or [] if o.get("id") is not None]
            if opts:
                if "recorded" in norm(f.get("label")):
                    oid = recorded_option(opts, str(answer), f["label"], report)
                else:
                    oid = pick(opts, str(answer), f"\"{f['label']}\"", report)
                if oid:
                    q[f"cf_{f['fieldId']}"] = oid
            elif newform.is_phone_question(f.get("label")) and not is_phone(str(answer)):
                report.skip(f"\"{f['label']}\": \"{str(answer).strip()[:40]}\" isn't a phone number; left empty "
                            "(the form offers the numbers this requester gave before)")
            else:
                q[f"cf_{f['fieldId']}"] = str(answer).strip()
                report.ok(f"\"{f['label']}\": filled")

    # The requester's phone belongs in both places: the account's phone question and the description's Requester line
    phone_q = next((f for f in client.account_form(account_id).get("fields") or [] if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT
                    and f.get("fieldId") and not f.get("options") and newform.is_phone_question(f.get("label"))), None)
    if phone_q:
        key = f"cf_{phone_q['fieldId']}"
        if q.get(key):
            both = with_requester_phone(q.get("description", ""), q[key])
            if both != q.get("description", ""):
                q["description"] = both
                report.ok("Description: the requester's phone added to its Requester line")
        elif requester_phones(q.get("description", "")):
            q[key] = " or ".join(requester_phones(q["description"]))
            report.ok(f"\"{phone_q['label']}\": taken from the description's Requester line")
    # A telephonic appointment says who calls whom, in the subject and the description: IRCO's line with the
    # requester's number, unless the request already states an arrangement (the requester's own stands)
    if mode == "opi":   # telephonic
        number = q.get(f"cf_{phone_q['fieldId']}", "") if phone_q else " or ".join(requester_phones(q.get("description", "")))
        with_line = with_call_line(q.get("subject", ""), q.get("description", ""), number)
        if with_line != (q.get("subject", ""), q.get("description", "")):
            q["subject"], q["description"] = with_line
            report.ok("Subject and description: \"" + CALL_LINE.format(phone=number or "the number given") + "\"")
        elif not says_who_calls(q.get("subject", ""), q.get("description", "")) and not is_scheduling_call(q.get("subject")):
            report.skip("Telephonic: nothing says who calls whom, and there is no phone number for the requester to put in \""
                        + CALL_LINE.format(phone="...") + "\"")

    # A reminder call needs someone to call: an in-person appointment with no phone for the client or family carries no
    # "Reminder Call Needed" in its subject
    untagged = without_unreachable_reminder(q)
    if untagged != q.get("subject", ""):
        q["subject"] = untagged
        report.ok("Subject: no reminder tag, since no phone number was given for the client or family")

    # More bookings
    rows = request.get("bookings") or []
    if rows:
        b = {"b_dates": [], "b_start": [], "b_end": [], "b_duration": [], "b_lang_to": [], "b_copies": []}
        for i, row in enumerate(rows, start=2):
            r_dates = [d for d in (parse_date(x) for x in (row.get("dates") or [])) if d]
            r_start, r_end, r_dur = parse_time(row.get("start")), parse_time(row.get("end")), parse_duration(row.get("duration"))
            r_end, r_dur, extended = minimum_hour(r_start, r_end, r_dur)
            if extended:
                report.ok(f"Row {i}: {extended}")
            r_lang = None
            if row.get("language_to"):
                import languages as langlist
                r_lang = langlist.preferred_id(row["language_to"])
                if r_lang and r_lang in dict(languages):
                    report.ok(f"Row {i} language: {dict(languages)[r_lang]}")
                else:
                    r_lang = pick(languages, row["language_to"], f"Row {i} language", report)
            b["b_dates"].append(",".join(r_dates))
            b["b_start"].append(r_start if r_start in newform.TIME_VALUES else "")
            b["b_end"].append(r_end if r_end in newform.TIME_VALUES else "")
            b["b_duration"].append(r_dur or "")
            b["b_lang_to"].append(r_lang or "")
            b["b_copies"].append(str(row.get("copies") or "") if str(row.get("copies") or "") not in ("", "1") else "")
            if (r_start and r_start not in newform.TIME_VALUES) or (r_end and r_end not in newform.TIME_VALUES):
                report.skip(f"Row {i}: times must be on a 5-minute mark in More bookings; set it by hand")
        q.update(b)
        report.ok(f"More bookings: {len(rows)} row{'s' if len(rows) != 1 else ''}")
    return q


def main() -> None:
    ap = argparse.ArgumentParser(description="Prefill IRCO lookup's New appointment form from a request.")
    ap.add_argument("--json", help="path to the request JSON, or - for stdin")
    ap.add_argument("--account-info", metavar="NAME", help="print an account's notes and whether it bills travel, then exit")
    ap.add_argument("--travel", metavar="ADDRESS", help="print the drive from IRCO Main and the travel total, then exit")
    ap.add_argument("--interpreter", metavar="NAME", help="print who in Boostlingo a requested interpreter's name means, then exit")
    ap.add_argument("--language", help="the appointment's language for --interpreter: those listed for it rank first")
    ap.add_argument("--account", help="the account for --interpreter (with --requester): a name that fits several is settled "
                                      "by who was on the requester's bookings")
    ap.add_argument("--requester", help="the requester's email (or name) for --interpreter, with --account")
    ap.add_argument("--coverage", action="store_true", help="print a CareOregon client's coverage from HealthTrio, through the running app, then exit")
    ap.add_argument("--ohp", help="the client's OHP id for --coverage")
    ap.add_argument("--last", help="the client's last name for --coverage (with --dob, when there is no OHP id)")
    ap.add_argument("--dob", help="the client's date of birth for --coverage, YYYY-MM-DD")
    ap.add_argument("--dental", action="store_true", help="for --coverage: a dental appointment (the dental plan is picked)")
    ap.add_argument("--date", help="assignment date for --travel and --coverage, YYYY-MM-DD (default: today)")
    ap.add_argument("--no-open", action="store_true", help="don't open the browser")
    ap.add_argument("--print-url", action="store_true", help="print the full URL")
    args = ap.parse_args()
    if args.coverage:
        raise SystemExit(coverage_info({"member": args.ohp or "", "last": args.last or "", "dob": args.dob or "",
                                        "date": args.date or "", "dental": args.dental}))
    if args.travel:
        try:
            on = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(travel.TZ).date()
        except ValueError:
            ap.error("--date must be YYYY-MM-DD")
        try:
            print(travel.report(travel.drive(args.travel, on, os.environ.get("GOOGLE_MAPS_API_KEY", ""))))
        except travel.TravelError as exc:
            print(f"Travel: couldn't get the drive time. {exc}")
            print(f"Directions from IRCO Main: {travel.directions_link(args.travel)}")
            raise SystemExit(2)
        raise SystemExit(0)
    if args.interpreter:
        client = Boostlingo(BASE_URL, os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""))
        try:
            raise SystemExit(interpreter_info(args.interpreter, args.language or "", client, args.account or "", args.requester or ""))
        except BoostlingoError as exc:
            raise SystemExit(f"Boostlingo lookup failed: {exc}")
    if args.account_info:
        client = Boostlingo(BASE_URL, os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""))
        try:
            raise SystemExit(account_info(args.account_info, client))
        except BoostlingoError as exc:
            raise SystemExit(f"Boostlingo lookup failed: {exc}")
    if not args.json:
        ap.error("--json is required (or use --account-info NAME, --travel ADDRESS, --interpreter NAME or --coverage)")
    raw = sys.stdin.read() if args.json == "-" else Path(args.json).read_text(encoding="utf-8")
    try:
        request = json.loads(raw)
    except ValueError as exc:
        raise SystemExit(f"The request isn't valid JSON: {exc}")

    client = Boostlingo(BASE_URL, os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""))
    places = Places(os.environ.get("GOOGLE_MAPS_API_KEY", ""))
    report = Report()
    try:
        q = build(request, client, places, report)
    except IntakeError as exc:
        raise SystemExit(str(exc))
    except BoostlingoError as exc:
        raise SystemExit(f"Boostlingo lookup failed: {exc}")
    url = f"http://{HOST}:{PORT}/new?" + urlencode(q, doseq=True)

    print("Filled:")
    for line in report.filled:
        print(f"  - {line}")
    if report.left:
        print("Left for the scheduler:")
        for line in report.left:
            print(f"  - {line}")
    if args.print_url or args.no_open:
        print(f"URL: {url}")
    if not args.no_open:
        if not app_running() and not start_app():
            raise SystemExit(f"IRCO lookup isn't running on port {PORT} and couldn't be started; open it and paste the URL above.")
        webbrowser.open(url)
        print("Opened the prefilled form in the browser. Check the amber fields, then save in Boostlingo.")


if __name__ == "__main__":
    main()
