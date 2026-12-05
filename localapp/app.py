"""IRCO lookup: a read-only helper that runs on this computer only.

- GET /                 lookup box, the Gmail button, and the address-bar shortcut
- GET /lookup?n=<num>   shows a Boostlingo appointment, fetched live (an email address
                        or a name is passed on to /find)
- GET /day?date=YYYY-MM-DD
                        day view: every booking that day by hour, with counts and filters
                        (status, language, type, account, text); bookings naming the same
                        person on one account are tagged as possible duplicates
- GET /find?from=&name=&also=&q=
                        who sent this: the account(s) and requester for an email address,
                        their recent appointments (to open or clone), or similar requesters
                        at the same organization when there's no exact match
- GET /new?account=<id>&…
                        new appointment (mirror): Boostlingo's New Appointment form rebuilt
                        from the same lookups; shows the booking it would save, sends nothing
- GET /new.json?…       the same form state as JSON (lists, what's missing, summary, payload),
                        read by the page's script to update the preview as you type
- GET /new/places.json?q=&account=&onsite=
                        address suggestions (saved locations, then Google Places or the Census geocoder)
- POST /new/paste       fills the form from a pasted request (the intake skill's JSON) or payload
- POST /new/save        creates the form's appointment(s) in Boostlingo (the Save button, after a confirm)
- GET/POST /save        paste a copied payload, check it, confirm, and create it in Boostlingo
- GET /table            table from image: paste or drop screenshots/PDFs of a spreadsheet and get its
                        cells as text to copy into Google Sheets
- POST /table/scan      reads the uploaded images/PDFs with Windows' OCR (on this computer) and
                        returns the table as JSON; the files are read in memory and not kept
- GET /mchd             MCHD batch: the county's interpreter report -> HealthTrio coverage ->
                        Boostlingo bookings (POST /mchd/scan, /plan, /healthtrio, /coverage, /save)

Nothing about appointments or emails is stored here. Each lookup asks Boostlingo,
shows the answer and forgets it. The only writes to Boostlingo are the New
appointment page's Save button, the /save page and the MCHD batch's Create button, each after the scheduler confirms. The only thing written to disk is a short
lookup log (time, appointment number, found or not) in
%USERPROFILE%\\.irco-tools\\lookups.log.

Only requests from this computer, addressed to 127.0.0.1 or localhost, are
answered. Start it with run.py (or "Start IRCO tools.bat").
"""

import collections
import json
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from urllib.parse import parse_qsl, urlencode

from flask import Flask, abort, redirect, render_template, request, url_for
from werkzeug.datastructures import MultiDict

import checks
import healthtrio
import intake
import languages
import mchd
import newform
import paste
import tablescan
from boostlingo import Boostlingo, BoostlingoError
from places import Places, PlacesError

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("IRCO_TOOLS_HOME") or Path.home() / ".irco-tools")
LOG_FILE = HOME / "lookups.log"
SAVED_FILE = HOME / "saved.jsonl"   # one line per appointment created in Boostlingo from here
BROADCAST_FILE = HOME / "broadcasts.json"  # broadcasts waiting for their time, and what became of them
SCHEDULER_SECONDS = 30
BASE_URL = os.environ.get("BOOSTLINGO_BASE_URL") or "https://irco.interpretmanager.com"
APP_ROLE = os.environ.get("BOOSTLINGO_APP_ROLE") or "interpreter"   # the segment after /ng/#/app/
PORT = int(os.environ.get("IRCO_TOOLS_PORT", "8765"))
NUMBER = re.compile(r"^\d{6,20}$")
LOOPBACK = {"127.0.0.1", "::1"}

app = Flask(__name__, static_folder=str(HERE.parent / "webapp" / "static"), static_url_path="/static")
client = Boostlingo(BASE_URL, os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""))


def _bias() -> tuple[float, float]:
    """Where address suggestions are centred (lat,lng), default Portland, OR."""
    try:
        lat, lng = (float(x) for x in (os.environ.get("BOOSTLINGO_PLACES_BIAS") or "45.5231,-122.6765").split(","))
        return lat, lng
    except ValueError:
        return 45.5231, -122.6765


places = Places(os.environ.get("GOOGLE_MAPS_API_KEY", ""), bias=_bias(),
                bias_city=os.environ.get("BOOSTLINGO_PLACES_CITY") or "Portland, OR")
healthtrio_client = healthtrio.HealthTrio()

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")


@app.before_request
def only_this_computer():
    host = request.host.rsplit(":", 1)[0].strip("[]")
    if request.remote_addr not in LOOPBACK or host not in {"127.0.0.1", "localhost", "::1"}:
        abort(403)
    if request.method != "GET":
        # Only the two save actions write, and only from this site's own pages.
        if request.endpoint not in ("new_appointment_save", "save_payload", "new_appointment_paste", "broadcast_send_now", "broadcast_cancel", "broadcast_group_now", "saved_broadcast", "saved_subject",
                                    "table_scan", "mchd_scan", "mchd_replan", "mchd_healthtrio", "mchd_coverage", "mchd_save",
                                    "intake_analyze", "intake_prepare", "intake_done", "intake_created_review", "intake_created_apply", "intake_created_done", "intake_created_broadcast", "intake_created_finish",
                                    "ohp_start", "ohp_run", "ohp_stop", "ohp_delete"):
            abort(405)
        if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            abort(403)


@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = CSP
    if request.endpoint != "static":
        resp.headers["Cache-Control"] = "no-store"  # don't keep appointment pages in the browser cache
    return resp


def log_lookup(number: str, outcome: str) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{stamp}\t{number}\t{outcome}\n")


def bookmarklet() -> str:
    """The Gmail button. On the open email, in this order:
    - selected text (a number, email address or name) -> look that up
    - a "<number> - Created" subject -> that appointment
    - otherwise -> the senders' and other email addresses in the conversation, to find the
      account and requester
    Only reads the page; shows a message instead of failing silently."""
    js = (
        "(()=>{try{"
        f"const B='http://127.0.0.1:{PORT}/',P=/(\\d{{6,20}})\\s*-\\s*Created/i,"
        "E=/[\\w.+-]+@[\\w-]+(\\.[\\w-]+)+/g,I=/@ircoilb\\.org$|no-?reply/i;"
        "const sel=String(getSelection()).trim().slice(0,200);"
        "const h=document.querySelector('h2.hP');"
        "const m=((h&&h.textContent)||'').match(P)||document.title.match(P);"
        "let u;"
        "if(sel){u=B+'lookup?n='+encodeURIComponent(sel);}"
        "else if(m){u=B+'lookup?n='+m[1];}"
        "else{"
        "const s=[...document.querySelectorAll('span.gD[email]')].map(e=>[e.getAttribute('email').toLowerCase(),e.getAttribute('name')||e.textContent]);"
        "const f=s.find(x=>!I.test(x[0]))||s[0];"
        "const t=[...document.querySelectorAll('div.a3s')].map(d=>d.innerText).join(' ');"
        "const a=[...new Set(s.map(x=>x[0]).concat((t.match(E)||[]).map(x=>x.toLowerCase())))]"
        ".filter(x=>!I.test(x)&&(!f||x!==f[0])).slice(0,6);"
        "u=(f||a.length)?B+'find?'+new URLSearchParams({from:f&&!I.test(f[0])?f[0]:'',name:f&&!I.test(f[0])?f[1]:'',also:a.join(',')}):B;}"
        "const w=window.open(u,'irco-lookup');"
        "if(!w)alert('IRCO lookup: the browser blocked the new tab. Allow pop-ups for this site and try again.');"
        "}catch(e){alert('IRCO lookup error: '+e.message);}})()"
    )
    return "javascript:" + js


COPY_EMAIL_JS = "(()=>{try{const B='http://127.0.0.1:{PORT}/';const h=document.querySelector('h2.hP');const subject=((h&&h.textContent)||document.title).trim();let msgs=[...document.querySelectorAll('div.adn.ads')];if(!msgs.length)msgs=[...document.querySelectorAll('div.adn')];const who=e=>e?((e.getAttribute('name')||e.textContent||'').trim()+' <'+(e.getAttribute('email')||'')+'>'):'';const parts=msgs.map(m=>{const s=m.querySelector('span.gD[email]');const d=m.querySelector('span.g3');const b=m.querySelector('div.a3s');const to=[...m.querySelectorAll('span.g2[email]')].map(who).filter(Boolean).join(', ');return 'From: '+(who(s)||'(sender not found)')+'\\n'+(to?'To: '+to+'\\n':'')+(d?'Date: '+d.textContent.trim()+'\\n':'')+'\\n'+(b?b.innerText.trim():'(message text not found - expand the message and try again)');});if(!parts.length){alert('IRCO copy email: open an email first, with the message expanded.');return;}const text='Subject: '+subject+'\\n\\n'+parts.join('\\n\\n----- earlier message in this thread -----\\n\\n');const open=()=>{const w=window.open(B+'email#'+encodeURIComponent(text),'irco-email');if(!w)alert('IRCO copy email: the browser blocked the new tab. Allow pop-ups for this site and try again.');};const toast=t=>{const d=document.createElement('div');d.textContent=t;const st=d.style;st.position='fixed';st.left='50%';st.bottom='32px';st.transform='translateX(-50%)';st.background='#163b5c';st.color='#fff';st.padding='12px 18px';st.borderRadius='999px';st.font='600 14px Inter,system-ui,sans-serif';st.zIndex='2147483647';st.boxShadow='0 8px 24px rgba(0,0,0,.25)';document.body.appendChild(d);setTimeout(()=>d.remove(),3500);};if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(text).then(()=>toast('Copied: subject, sender and message ('+parts.length+'). Paste it into Claude Code.'),open);}else open();}catch(e){alert('IRCO copy email error: '+e.message);}})()"


def copy_bookmarklet() -> str:
    """The "IRCO copy email" button: on the open Gmail message, copies the subject, the sender's name and
    address, the recipients, the date and the message text to the clipboard, labelled, ready to paste into
    Claude Code for the interpreter-request-intake skill. If the clipboard can't be used it opens /email
    with the text in the page's address (the hash never reaches the server)."""
    return "javascript:" + COPY_EMAIL_JS.replace("{PORT}", str(PORT))


@app.get("/email")
def copied_email():
    """Shows an email's text put in the address hash by the copy button, with a Copy button."""
    return render_template("email.html")


def test_bookmarklet() -> str:
    """A do-nothing button: if this message appears, the browser runs bookmark buttons on that page."""
    return "javascript:alert('IRCO test: bookmark buttons work on '+location.hostname)"


def search_url() -> str:
    """For the browser's address-bar shortcut ("site search"): %s is what you type after the keyword."""
    return f"http://127.0.0.1:{PORT}/lookup?n=%s"


def number_from(value: str) -> str:
    """The appointment number from a pasted number or a whole subject like "1234567890123 - Created"."""
    m = re.search(r"\d{6,20}", value or "")
    return m.group(0) if m else re.sub(r"\D", "", value or "")  # e.g. typed with spaces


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


def parse_utc(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def zone(name) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(name or "America/Los_Angeles")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("America/Los_Angeles")


def fmt_time(dt: datetime, tz) -> str:
    local = dt.astimezone(tz)
    hour = local.strftime("%I:%M %p").lstrip("0")
    return f"{local.strftime('%a')}, {local.strftime('%b')} {local.day}, {local.year} · {hour}"


def fmt_duration(value) -> str:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:[\d.]+S)?", str(value or ""))
    if not m or not any(m.groups()):
        return str(value or "")
    d, h, mi = (int(x or 0) for x in m.groups())
    h += d * 24
    parts = ([f"{h} hr"] if h else []) + ([f"{mi} min"] if mi else [])
    return " ".join(parts) or "0 min"


def text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(t for t in (text(v) for v in value) if t)
    if isinstance(value, dict):
        return text(value.get("displayName") or value.get("name") or value.get("value") or "")
    return str(value).strip()


def address(loc: dict | None) -> str:
    if not loc:
        return ""
    parts = [loc.get("companyAccountLocationName") or loc.get("name"),
             loc.get("streetAddress") or loc.get("addressLine1"), loc.get("addressLine2"), loc.get("suite"),
             ", ".join(p for p in [loc.get("city"), " ".join(p for p in [loc.get("state"), loc.get("zipCode")] if p)] if p)]
    seen, out = set(), []
    for p in parts:
        p = (p or "").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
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
            when += " – " + end.astimezone(tz).strftime("%I:%M %p").lstrip("0")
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
        "boostlingo_url": f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{number}",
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

CREATED_EVENTS = {1, 35}            # Created, CreatedAsClone (Boostlingo's AppointmentEventEnum)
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
        when = f"{local:%b} {local.day}, {local.year} at {local.strftime('%I:%M %p').lstrip('0')}"
    automated = bool(by and AUTOMATED_CREATOR.search(by))
    return {"kind": "automated" if automated else "manual",
            "label": "Automated booking" if automated else "Manual booking",
            "by": by or "(no name recorded)", "when": when, "clone": entry.get("eventId") == 35}


# --- Pages ------------------------------------------------------------------------------

def home(number="", error=None, status=200):
    return render_template("index.html", search_url=search_url(), bookmarklet=bookmarklet(), copy_bookmarklet=copy_bookmarklet(),
                           test_bookmarklet=test_bookmarklet(), number=number, error=error), status


@app.get("/")
def index():
    return home()


@app.get("/lookup")
def lookup():
    raw = (request.args.get("n") or "").strip()
    email = EMAIL.search(raw)
    if email:  # an email address: find the account and requester
        return redirect(url_for("find", **{"from": email.group(0)}))
    if ADDRESS.match(raw):  # a street address: who books there
        return redirect(url_for("address_search", q=raw[:150]))
    number = number_from(raw)
    if not NUMBER.match(number):
        if re.search(r"[A-Za-z]{2,}", raw):  # a name or organization
            return redirect(url_for("find", q=raw[:100]))
        return home(raw, "Enter an appointment number, an email address or a name.", 400)
    try:
        record = client.find_appointment(number)
        if record is None:
            log_lookup(number, "not found")
            return home(number, f"No appointment {number} in Boostlingo.", 404)
        view = describe(record, client.dictionaries())
        try:
            view["created"] = creation(client.history(record["id"]), zone(record.get("timezone")))
        except BoostlingoError:
            view["created"] = {"kind": "unknown", "label": "Creator unknown", "by": "",
                               "when": "", "clone": False, "error": True}
    except BoostlingoError as exc:
        log_lookup(number, "error")
        return home(number, str(exc), 502)
    except Exception:  # unexpected data from Boostlingo: say so instead of a blank error page
        app.logger.exception("couldn't display appointment")
        log_lookup(number, "error")
        return home(number, "Found the appointment but couldn't display it. "
                            "The error is shown in the IRCO tools window.", 500)
    log_lookup(number, "found")
    return render_template("lookup.html", a=view)


# --- Who sent this? Accounts, requesters and their appointments ---------------------------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
INTERNAL = re.compile(r"@ircoilb\.org$|no-?reply", re.IGNORECASE)
PUBLIC_DOMAINS = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "icloud.com",
                  "me.com", "aol.com", "comcast.net", "protonmail.com", "proton.me", "ymail.com", "googlemail.com"}
MAX_EMAILS = 4
RECENT = 20            # appointments listed for an exact match
PAST_PER_PERSON = 20   # appointments listed when a possible match is expanded


def state_names(dicts: dict) -> dict:
    out = {}
    for s in dicts.get("statesInfo") or []:
        shown = [d.get("displayName") for d in s.get("stateDisplayNames") or [] if isinstance(d, dict)]
        out[s.get("id")] = next((x for x in shown if x), "")
    return out


NEEDS_ATTENTION = {1, 2, 3, 4}     # Draft Approval, New, Broadcasted, Confirm Interpreters
COVERED = {5, 6, 7}                # Scheduled, In Progress, Completed
CANCELED, ARCHIVED = 8, 9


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
        "time": local.strftime("%I:%M %p").lstrip("0") if local else "",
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
        "end_time": end.astimezone(tz).strftime("%I:%M %p").lstrip("0") if end else "",
        "assigned": [(text(i.get("name")), name_of({}, i.get("status"))) for i in row.get("interpreters") or []
                     if isinstance(i, dict) and name_of({}, i.get("status")) not in ("Invited", "Declined", "Canceled", "Removed")],
        "language_to": name_of(langs, row.get("languageToId")),
        "boostlingo_url": f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{number}",
    }


def appointments_for(requester_ids: set, terms: list[str], have: list[dict] | None = None) -> list[dict]:
    """Every booking by these requesters, found by searching each term; newest first, no duplicates."""
    rows, seen = [], set()
    for batch in [have or []] + [client.search_appointments(t) for t in dict.fromkeys(t for t in terms if t)]:
        for r in batch:
            if r.get("clientId") in requester_ids and r.get("id") not in seen:
                seen.add(r.get("id"))
                rows.append(r)
    return sorted(rows, key=lambda r: str(r.get("startTime") or ""), reverse=True)


def by_email(email: str, dicts: dict) -> dict | None:
    """The account(s), requester(s) and recent appointments for one email address."""
    accounts = client.find_accounts(email, limit=5)
    people = []
    for acc in accounts[:3]:
        for r in client.find_requesters(acc.get("id"), email):
            if text(r.get("email")).lower() == email:
                people.append({"name": text(r.get("name")), "phone": text(r.get("phoneNumber")),
                               "account": text(acc.get("name")), "id": r.get("id"),
                               "disabled": bool(r.get("disabled"))})
    if not people:
        return None  # the account search also matches loosely (e.g. on the domain); only exact requesters count here
    ids = {p["id"] for p in people}
    # Searching by email only finds bookings where the address appears in the text, so also
    # search by the person's name and keep only their bookings.
    rows = appointments_for(ids, [email] + [p["name"] for p in people if p["name"]])
    accounts = [a for a in accounts if text(a.get("name")) in {p["account"] for p in people}] or accounts
    return {
        "email": email,
        "accounts": [{"name": text(a.get("name")), "address": address(a.get("address")) if isinstance(a.get("address"), dict) else text(a.get("address")),
                      "users": text(a.get("numberOfUsers")), "status": text(a.get("status"))} for a in accounts],
        "people": people,
        "appointments": [summarize(r, dicts) for r in rows[:RECENT]],
        "more": max(len(rows) - RECENT, 0),
    }


def similar(label: str, term: str, dicts: dict) -> dict | None:
    """Accounts and past requesters matching a domain, a name or other text."""
    accounts = client.find_accounts(term, limit=8)
    rows = client.search_appointments(term)
    people: dict = {}
    for r in rows:  # newest first
        key = (r.get("clientId"), text(r.get("companyName")))
        p = people.setdefault(key, {"name": text(r.get("clientName")) or "(requester not shown)",
                                    "account": text(r.get("companyName")), "count": 0, "appointments": []})
        p["count"] += 1
        if len(p["appointments"]) < PAST_PER_PERSON:
            p["appointments"].append(summarize(r, dicts))
    if not accounts and not people:
        return None
    ranked = sorted(people.values(), key=lambda p: -p["count"])[:15]
    for p in ranked:
        p["latest"] = p["appointments"][0] if p["appointments"] else None
        p["more"] = max(p["count"] - len(p["appointments"]), 0)
    return {"label": label, "accounts": [text(a.get("name")) for a in accounts], "people": ranked}


def contacts_by_name(term: str, dicts: dict) -> list[dict]:
    """People (requesters) whose name matches every word of `term`, with their details and appointments."""
    words = [w.lower() for w in re.findall(r"[^\W\d_][\w'.-]*", term) if len(w) > 1]
    if not words:
        return []

    def same_name(value) -> bool:
        n = text(value).lower()
        return all(w in n for w in words)

    accounts = {a.get("id"): text(a.get("name")) for a in client.find_accounts(term, limit=5) if a.get("id")}
    rows = client.search_appointments(term)
    for r in rows:
        if same_name(r.get("clientName")) and r.get("companyId"):
            accounts.setdefault(r["companyId"], text(r.get("companyName")))

    def people_in(item):
        acc_id, acc_name = item
        users = {u.get("id"): u for u in client.find_account_users(acc_id, term)}
        found = []
        for p in client.find_requesters(acc_id, term):
            if not same_name(p.get("name")):
                continue
            u = users.get(p.get("id"), {})
            email = text(p.get("email") or u.get("email")).lower()
            mine = appointments_for({p.get("id")}, [email], have=rows)
            found.append({
                "name": text(p.get("name") or u.get("requiredName")), "email": email,
                "phone": text(p.get("phoneNumber")), "contact": text(u.get("contact")),
                "account": acc_name, "disabled": bool(p.get("disabled")),
                "invited_only": bool(u) and not u.get("isAccepted"), "admin": bool(u.get("isAdmin")),
                "count": len(mine), "appointments": [summarize(r, dicts) for r in mine[:PAST_PER_PERSON]],
                "more": max(len(mine) - PAST_PER_PERSON, 0),
            })
        return found

    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = list(pool.map(people_in, list(accounts.items())[:6]))
    return sorted([p for g in groups for p in g], key=lambda p: -p["count"])


@app.get("/find")
def find():
    sender = (request.args.get("from") or "").strip().lower()
    name = (request.args.get("name") or "").strip()[:100]
    q = (request.args.get("q") or "").strip()[:100]
    emails = []
    for e in [sender] + (request.args.get("also") or "").lower().split(","):
        e = e.strip()
        if EMAIL.fullmatch(e) and not INTERNAL.search(e) and e not in emails:
            emails.append(e)
    emails = emails[:MAX_EMAILS]
    if not emails and not name and not q:
        return home("", "No email address or name to look up. Open an email first, or type one above.", 400)

    try:
        dicts = client.dictionaries()
        with ThreadPoolExecutor(max_workers=MAX_EMAILS) as pool:
            matches = [m for m in pool.map(lambda e: by_email(e, dicts), emails) if m]
        # A name (typed, or the sender's display name when their address didn't match): find that person.
        person = q or (name if not matches else "")
        contacts = contacts_by_name(person, dicts) if person and not EMAIL.search(person) else []
        known = {m["email"] for m in matches}
        contacts = [p for p in contacts if p["email"] not in known]
        others = []
        if not matches and not contacts:
            domains = []
            for e in emails:
                d = e.split("@")[-1]
                if d not in PUBLIC_DOMAINS and d not in domains:
                    domains.append(d)
            terms = [(f"Others at {d}", d) for d in domains[:2]]
            if name and not EMAIL.search(name) and not q:
                terms.append((f"Named “{name}”", name))
            if q:
                terms.append((f"Matching “{q}”", q))
            others = [s for s in (similar(label, term, dicts) for label, term in terms) if s]
    except BoostlingoError as exc:
        log_lookup("find:" + ",".join(emails) if emails else "find:text", "error")
        return home(sender or q, str(exc), 502)
    except Exception:
        app.logger.exception("couldn't complete the search")
        log_lookup("find:" + ",".join(emails) if emails else "find:text", "error")
        return home(sender or q, "The search failed. The error is shown in the IRCO tools window.", 500)

    found = sum(len(m["people"]) for m in matches) + len(contacts)
    log_lookup("find:" + ",".join(emails) if emails else "find:text", f"{found} requester(s)")
    return render_template("find.html", sender=sender, name=name, q=q, emails=emails,
                           matches=matches, contacts=contacts, others=others)


# --- Address search ------------------------------------------------------------------------

ADDRESS = re.compile(r"^\s*\d{1,6}[A-Za-z]?\s+(?=[^,]*[A-Za-z]{2})")   # "123 Main St", "4100 SE 82nd Ave" (needs a word)
ABBREVIATIONS = {
    "street": "st", "avenue": "ave", "av": "ave", "boulevard": "blvd", "road": "rd", "drive": "dr",
    "lane": "ln", "court": "ct", "place": "pl", "parkway": "pkwy", "highway": "hwy", "terrace": "ter",
    "circle": "cir", "square": "sq", "way": "way", "suite": "ste", "apartment": "apt", "building": "bldg",
    "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
    "north": "n", "south": "s", "east": "e", "west": "w", "oregon": "or", "washington": "wa",
}
WINDOW_DAYS = 7                      # Boostlingo refuses longer ranges
_window_cache: dict = {}             # in memory only, for a few minutes; nothing written to disk
_window_lock = threading.Lock()
WINDOW_TTL = 600


def address_tokens(value: str) -> list[str]:
    tokens = re.split(r"[\s,.#/()-]+", (value or "").lower())
    return [ABBREVIATIONS.get(t, t) for t in tokens if t and t not in ("usa", "us", "united", "states")]


def same_address(query: list[str], value: str) -> bool:
    """True when every word of the searched address appears in `value` (same house number)."""
    have = address_tokens(value)
    if not query or not have:
        return False
    if query[0].isdigit() and (not have[0].isdigit() or have[0] != query[0]):
        return False
    return set(query) <= set(have)


def bookings_in_window(start: date) -> list[dict]:
    """All bookings in one WINDOW_DAYS window (cached in memory for a few minutes)."""
    now = time.time()
    with _window_lock:
        hit = _window_cache.get(start)
        if hit and now - hit[0] < WINDOW_TTL:
            return hit[1]
    s = datetime(start.year, start.month, start.day, tzinfo=DAY_TZ)
    e = s + timedelta(days=WINDOW_DAYS) - timedelta(seconds=1)
    rows = client.appointments_between(s.astimezone(timezone.utc).isoformat(), e.astimezone(timezone.utc).isoformat())
    with _window_lock:
        _window_cache[start] = (now, rows)
        for k in [k for k, (t, _) in _window_cache.items() if now - t > WINDOW_TTL]:
            _window_cache.pop(k, None)
    return rows


@app.get("/address")
def address_search():
    raw = (request.args.get("q") or "").strip()[:150]
    weeks = request.args.get("weeks", 12, type=int)
    weeks = weeks if weeks in (4, 12, 26, 52) else 12
    # Match on the street part only: cities and zip codes are written inconsistently in bookings.
    street_part = raw.split(",")[0]
    query = address_tokens(street_part)
    query = [t for t in query if not re.fullmatch(r"\d{5}", t) or t == query[0]]  # a typed zip code is ignored
    if len(query) < 2:
        return home(raw, "Enter a street address, like “4100 SE 82nd Ave”.", 400)

    today = datetime.now(DAY_TZ).date()
    first = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks)
    windows = [first + timedelta(days=WINDOW_DAYS * k) for k in range(weeks + 5)]   # through ~4 weeks ahead
    street = " ".join(query[:4])  # short form ("4100 se 82nd ave") matches how saved locations are written
    try:
        dicts = client.dictionaries()
        with ThreadPoolExecutor(max_workers=6) as pool:
            batches = list(pool.map(bookings_in_window, windows))
            saved = client.find_saved_locations(street)
    except BoostlingoError as exc:
        log_lookup("address", "error")
        return home(raw, str(exc), 502)

    places = []
    for p in saved:
        where = address(p.get("location")) if isinstance(p.get("location"), dict) else text(p.get("location"))
        if same_address(query, where) or same_address(query, f"{text(p.get('name'))} {where}"):
            places.append({"name": text(p.get("name")), "account": text(p.get("companyAccountName")),
                           "address": where.replace("\n", ", ")})

    seen, groups = set(), {}
    for r in (r for b in batches for r in b):
        if r.get("id") in seen or not same_address(query, text(r.get("location"))):
            continue
        seen.add(r.get("id"))
        account = text(r.get("companyName")) or "(no account)"
        g = groups.setdefault(account, {"account": account, "count": 0, "requesters": collections.Counter(), "rows": []})
        g["count"] += 1
        if r.get("clientName"):
            g["requesters"][text(r.get("clientName"))] += 1
        g["rows"].append(r)
    accounts = []
    for g in sorted(groups.values(), key=lambda g: -g["count"]):
        rows = sorted(g["rows"], key=lambda r: str(r.get("startTime") or ""), reverse=True)
        accounts.append({"account": g["account"], "count": g["count"],
                         "requesters": g["requesters"].most_common(5),
                         "appointments": [summarize(r, dicts) for r in rows[:PAST_PER_PERSON]],
                         "more": max(len(rows) - PAST_PER_PERSON, 0)})
    log_lookup("address", f"{len(seen)} booking(s)")
    return render_template("address.html", q=raw, weeks=weeks, first=first, last=windows[-1] + timedelta(days=WINDOW_DAYS - 1),
                           places=places, accounts=accounts, total=len(seen))


# --- Day view ---------------------------------------------------------------------------

DAY_TZ = zone("America/Los_Angeles")
SHOW = {
    "active": ("Active", {"needs", "covered", "other"}),
    "needs": ("Needs attention", {"needs"}),
    "covered": ("Covered", {"covered"}),
    "canceled": ("Canceled", {"canceled"}),
    "archived": ("Archived", {"archived"}),
    "flagged": ("Flagged", {"needs", "covered", "other"}),
    "all": ("Everything", {"needs", "covered", "canceled", "archived", "other"}),
}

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


def is_sign_language(name: str) -> bool:
    return "(asl)" in name.lower() or "(cdi)" in name.lower() or name.strip().lower() in ("asl", "cdi")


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


def day_args(**changes) -> dict:
    """The current day-view filters with some changed, for links."""
    args = {k: request.args.get(k, "") for k in ("date", "show", "lang", "type", "account", "q")}
    args.update(changes)
    return {k: v for k, v in args.items() if v}


app.jinja_env.globals["day_args"] = day_args


@app.get("/day")
def day_view():
    today = datetime.now(DAY_TZ).date()
    try:
        day = date.fromisoformat(request.args.get("date") or "")
    except ValueError:
        day = today
    show = request.args.get("show") if request.args.get("show") in SHOW else "active"
    lang, typ, account = (request.args.get(k, "") for k in ("lang", "type", "account"))
    q = (request.args.get("q") or "").strip().lower()

    start = datetime(day.year, day.month, day.day, tzinfo=DAY_TZ)
    end = start + timedelta(hours=23, minutes=59, seconds=59)
    try:
        rows = client.appointments_between(start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat())
        dicts = client.dictionaries()
    except BoostlingoError as exc:
        log_lookup(f"day:{day}", "error")
        return home("", str(exc), 502)

    seen, bookings = set(), []
    for r in rows:
        x = summarize(r, dicts)
        if x["start"] and x["start"].astimezone(DAY_TZ).date() == day and x["number"] not in seen:
            seen.add(x["number"])
            bookings.append((r, x))
    bookings.sort(key=lambda b: (b[1]["start"], b[1]["language_to"], b[1]["number"]))
    duplicates = flag_duplicates(bookings)
    for r, x in bookings:  # the time and mode checks, from the fields the appointment list carries (no description)
        end = parse_utc(r.get("endTime"))
        x["issues"] = [] if x["group"] in ("canceled", "archived") else checks.check_booking(
            start=x["start"], end=end.astimezone(zone(r.get("timezone"))) if end else None, translation_type_id=r.get("translationTypeId"),
            subject=x["subject"], address=x["where"], account=x["account"], copies=None, details_known=False)
        if x["group"] not in ("canceled", "archived"):
            x["issues"] += checks.check_broadcast(state=r.get("state"), in_state=r.get("timeInAppointmentState"), start=x["start"],
                                                  subject=x["subject"], assigned=[n for n, _ in x["assigned"]], now=datetime.now(DAY_TZ))
            x["issues"] += checks.check_details(subject=x["subject"], address=x["where"], suite=None, account=x["account"],
                                                consumer=consumer_name(r), mode=checks.mode_of(r.get("translationTypeId")), details_known=False)
        elif x["group"] == "canceled":
            x["issues"] = checks.check_cancel(state=r.get("state"), state_updated=parse_utc(r.get("appointmentStateUpdatedDate")),
                                              start=x["start"], language=x["language_to"], assigned=[n for n, _ in x["assigned"]])
    same_slot = collections.Counter((x["account"], x["start"], x["end_time"], x["language_to"]) for _, x in bookings)
    for _, x in bookings:  # a long simultaneous booked twice at the same time is the two-interpreter pair, not one alone
        if same_slot[(x["account"], x["start"], x["end_time"], x["language_to"])] > 1:
            x["issues"] = [i for i in x["issues"] if i["code"] != "simultaneous_solo"]
    warned = sum(1 for _, x in bookings if any(i["level"] == "warn" for i in x["issues"]))
    items = [x for _, x in bookings]

    counts = {key: sum(1 for x in items if x["group"] in groups) for key, (_, groups) in SHOW.items()}
    counts["flagged"] = sum(1 for x in items if x["flags"] or x["issues"])
    options = {
        "lang": sorted({x["language_to"] for x in items if x["language_to"]}),
        "type": sorted({x["type"] for x in items if x["type"]}),
        "account": sorted({x["account"] for x in items if x["account"]}),
    }

    def keep(x):
        haystack = " ".join([x["subject"], x["account"], x["language"], x["where"], x["number"], x["requester"],
                             " ".join(n for n, _ in x["assigned"]), " ".join(i["text"] for i in x["issues"])]).lower()
        return (x["group"] in SHOW[show][1] and (show != "flagged" or x["flags"] or x["issues"]) and (not lang or x["language_to"] == lang)
                and (not typ or x["type"] == typ) and (not account or x["account"] == account) and (not q or q in haystack))
    shown = [x for x in items if keep(x)]
    on_page = {x["number"] for x in shown}
    for x in shown:  # a flag links to the other booking on this page when it's shown, else to its details
        for f in x["flags"]:
            f["href"] = f"#b-{f['number']}" if f["number"] in on_page else url_for("lookup", n=f["number"])

    hours = []
    for x in shown:
        label = x["start"].astimezone(DAY_TZ).strftime("%I %p").lstrip("0")
        if not hours or hours[-1][0] != label:
            hours.append((label, []))
        hours[-1][1].append(x)

    log_lookup(f"day:{day}", f"{len(items)} bookings")
    return render_template(
        "day.html", day=day, today=today, prev=day - timedelta(days=1), next=day + timedelta(days=1),
        hours=hours, shown=len(shown), total=len(items), counts=counts, duplicates=duplicates, warned=warned, show=show, SHOW=SHOW, options=options,
        lang=lang, typ=typ, account=account, q=request.args.get("q", ""),
        filtered=bool(lang or typ or account or q),
    )


# --- New appointment (mirror) -----------------------------------------------------------

BOOSTLINGO_FORM_URL = f"{BASE_URL}/ng/#/app/{APP_ROLE}/(scheduling_new/calendar//workspaceOverlay:workspace/appointment/form)"


@app.get("/new")
def new_appointment():
    """Boostlingo's New Appointment form, mirrored: the same sections, lists and defaults, and the
    payload it would save, built from the query string. Read-only: nothing is sent to Boostlingo."""
    try:
        ctx = newform.build(client, places, request.args)
    except BoostlingoError as exc:
        return home("", str(exc), 502)
    if not ctx["pick"]:
        log_lookup(f"new:{ctx['account']['id']}", "preview")
    return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_left=request.args.getlist("_left"), **ctx)


@app.get("/new.json")
def new_appointment_json():
    """The form's dependent parts for the page script: onsite types, service classifications,
    consumer and location matches, computed end time, what's missing, the summary and the payload."""
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)
    try:
        ctx = newform.build(client, places, request.args)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    if ctx["pick"]:
        return {"error": "Choose an account first."}, 400
    return newform.as_json(ctx)


def _id_in(body):
    """The new appointment's id, wherever Boostlingo's save response puts it."""
    if isinstance(body, bool):
        return None
    if isinstance(body, int):
        return body
    if isinstance(body, str) and body.strip().isdigit():
        return int(body.strip())
    if isinstance(body, list) and body:
        return _id_in(body[0])
    if isinstance(body, dict):
        for key in ("id", "appointmentId", "appointmentID", "Id"):
            if isinstance(body.get(key), int) and not isinstance(body.get(key), bool):
                return body[key]
        for key in ("appointment", "result", "data", "item", "model", "value", "appointments"):
            found = _id_in(body.get(key))
            if found:
                return found
    return None


def _find_saved(payload: dict) -> dict | None:
    """The appointment just created, found by its start time and account when the response gave no id."""
    start = parse_utc(payload.get("startTime"))
    if not start:
        return None
    try:
        rows = client.appointments_between((start - timedelta(minutes=1)).isoformat(), (start + timedelta(minutes=1)).isoformat())
    except BoostlingoError:
        return None
    wanted_start = start.strftime("%Y-%m-%dT%H:%M")
    # list rows name the client account companyId/companyName and the subject title
    hits = [r for r in rows if str(r.get("startTime") or "")[:16] == wanted_start
            and (r.get("companyId") == payload.get("clientCompanyId")
                 or text(r.get("companyName")) == text(payload.get("clientCompanyName")))]
    if payload.get("subject"):
        narrower = [r for r in hits if text(r.get("title")) == text(payload.get("subject"))]
        hits = narrower or hits
    hits.sort(key=lambda r: r.get("id") or 0, reverse=True)  # the newest first
    return hits[0] if hits else None


def record_saved(entry: dict) -> None:
    """Remember an appointment created from here (time, Boostlingo id and number, account, start, subject)."""
    HOME.mkdir(parents=True, exist_ok=True)
    with SAVED_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


_saved_lock = threading.Lock()


def update_saved(saved_id: int, **fields) -> bool:
    """Change the record of one appointment created from here (e.g. after it was broadcast from the Saved page)."""
    with _saved_lock:
        if not SAVED_FILE.exists():
            return False
        lines, hit = [], False
        for line in SAVED_FILE.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                lines.append(line)
                continue
            if isinstance(e, dict) and str(e.get("id")) == str(saved_id):
                e.update(fields)
                hit = True
                line = json.dumps(e, ensure_ascii=False)
            lines.append(line)
        if hit:
            tmp = SAVED_FILE.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tmp.replace(SAVED_FILE)
    return hit


def saved_entries() -> list[dict]:
    """Everything recorded by record_saved, newest first."""
    if not SAVED_FILE.exists():
        return []
    out = []
    for line in SAVED_FILE.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    out.reverse()
    return out


def _refusal_text(body) -> str:
    """Boostlingo's validation messages as a sentence, from the shapes it uses:
    {"global": ["..."]}, {"errors": {"field": ["..."]}}, {"message": "..."} or plain text."""
    def lines(d: dict) -> list[str]:
        out = []
        for key, val in d.items():
            label = "" if key in ("global", "errors", "message", "title", "error", "detail") else f"{key}: "
            if isinstance(val, list):
                out.append(label + "; ".join(str(x) for x in val))
            elif isinstance(val, dict):
                out.extend(lines(val))
            elif isinstance(val, str) and val.strip():
                out.append(label + val.strip())
        return out
    if isinstance(body, dict):
        return " ".join(lines(body)) or str(body)[:300]
    if isinstance(body, list):
        return "; ".join(str(x) for x in body)[:300]
    return str(body or "")[:300]


def _name_tokens(name: str) -> list[str]:
    """Lower-case, accent-free words of a name, for matching "Jose" to "José Pérez"."""
    plain = unicodedata.normalize("NFKD", text(name)).encode("ascii", "ignore").decode()
    return [t for t in re.split(r"[^a-z0-9]+", plain.lower()) if t]


def requested_names(requested: str) -> list[str]:
    """The names in a "Requested interpreter" entry: "Shayma or Amira", "Maria Lopez, Jose Lopez"."""
    parts = re.split(r"\s*(?:,|;|/|\bor\b|\band\b|&)\s*", text(requested), flags=re.IGNORECASE)
    return [p.strip(" .") for p in parts if p.strip(" .")]


def match_interpreters(items: list[dict], requested: str) -> tuple[list[dict], list[str]]:
    """Roster entries matching each requested name (every word of the name is a word of theirs, or starts
    one, so "Shayma" finds "Shayma Al-Rashid" and "J. Lopez" finds "Jose Lopez"), and the names nobody matched."""
    found, unmatched = [], []
    for name in requested_names(requested):
        want = _name_tokens(name)
        hits = [i for i in items if want and all(any(h == w or h.startswith(w) and len(w) >= 3 for h in _name_tokens(i.get("requiredName"))) for w in want)]
        if not hits:
            unmatched.append(name)
        for i in hits:
            if i not in found:
                found.append(i)
    return found, unmatched


def _broadcast(appointment_id: int, requested: str = "") -> dict:
    """Invite every interpreter Boostlingo lists as eligible for the appointment, except the banned ones
    (blacklisted for the account). When the account has broadcast-only rules (whitelisted interpreters),
    only those are invited, as the rule intends. Interpreters with a conflict at that time are invited
    like Boostlingo's own "select all" does; they can decline. With a requested interpreter (a name or
    several), only the matching ones are invited; a name nobody matches invites nobody, so it can be
    sorted out in Boostlingo rather than broadcast to the wrong people. Returns what happened, for the page."""
    try:
        roster = client.eligible_interpreters(appointment_id)
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the eligible interpreters: {exc}"}
    items = roster.get("items") or []
    banned = [i for i in items if i.get("blacklisted")]
    allowed = [i for i in items if not i.get("blacklisted")]
    only = [i for i in allowed if i.get("whitelisted")]
    chosen = only or allowed
    unmatched: list[str] = []
    if requested.strip():
        wanted, unmatched = match_interpreters(items, requested)
        banned = [i for i in wanted if i.get("blacklisted")]
        chosen = [i for i in wanted if not i.get("blacklisted")]
        only = []
    conflicts = sum(1 for i in chosen if i.get("unavailable"))
    result = {"sent": len(chosen), "banned": len(banned), "conflicts": conflicts, "broadcast_only": bool(only),
              "names": sorted(text(i.get("requiredName")) for i in chosen),
              **({"requested": requested.strip(), "unmatched": unmatched, "banned_names": [text(i.get("requiredName")) for i in banned]} if requested.strip() else {})}
    if not chosen:
        log_lookup(f"broadcast:{appointment_id}", "nobody eligible" + (f" for requested {requested!r}" if requested.strip() else ""))
        if requested.strip():
            why = (f"{', '.join(unmatched)} isn't in Boostlingo's eligible list for this appointment" if unmatched else "")
            if banned:
                why += (" and " if why else "") + f"{', '.join(result['banned_names'])} is banned for this account"
            return {**result, "ok": False, "error": f"Requested interpreter: {why}; nobody was invited. Check the name, or broadcast from Boostlingo."}
        return {**result, "ok": False, "error": "Boostlingo lists no eligible interpreter to broadcast to"
                + (f" ({len(banned)} banned)" if banned else "") + "."}
    try:
        status, body = client.broadcast(appointment_id, [i["id"] for i in chosen])
    except BoostlingoError as exc:
        return {**result, "ok": False, "error": str(exc)}
    if status != 200:
        log_lookup(f"broadcast:{appointment_id}", f"HTTP {status}")
        return {**result, "ok": False, "error": f"Boostlingo answered HTTP {status}. {_refusal_text(body)}".strip()}
    log_lookup(f"broadcast:{appointment_id}", f"sent to {len(chosen)}; {len(banned)} banned skipped" + (f"; requested {requested!r}" if requested.strip() else ""))
    return {**result, "ok": True}


# --- Delayed broadcasts --------------------------------------------------------------------
# A scheduler can't live in Boostlingo (its auto-broadcast has only a batch size and interval), so it
# lives here: a small queue file, a thread that checks it every half minute while IRCO lookup runs,
# and a page to see, send now or cancel what's waiting. Closed at the time? It sends when next started.

_queue_lock = threading.Lock()


def _read_queue() -> list[dict]:
    if not BROADCAST_FILE.exists():
        return []
    try:
        items = json.loads(BROADCAST_FILE.read_text(encoding="utf-8"))
    except ValueError:
        return []
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _write_queue(items: list[dict]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = BROADCAST_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(BROADCAST_FILE)


def queued_broadcasts() -> list[dict]:
    with _queue_lock:
        return _read_queue()


def _due_text(iso: str) -> str:
    dt = parse_utc(iso)
    return fmt_time(dt, DAY_TZ) if dt else str(iso)


def schedule_broadcast(appointment_id: int, number: str, label: str, account: str, due_utc: str, requested: str = "") -> dict:
    """Queue a broadcast for later. Returns a result in the same shape the page shows for a sent one."""
    item = {"id": f"{appointment_id}-{int(time.time() * 1000)}", "appointment_id": int(appointment_id), "number": str(number or ""),
            "label": label, "account": account, "due": due_utc, "requested": requested or "",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "pending"}
    with _queue_lock:
        items = _read_queue()
        items.append(item)
        _write_queue(items)
    log_lookup(f"broadcast:{appointment_id}", f"scheduled for {due_utc}")
    return {"ok": True, "scheduled": True, "due": _due_text(due_utc), "due_iso": due_utc, "queue_id": item["id"], "requested": requested or ""}


def _send_queued(item: dict) -> dict:
    """Send one queued broadcast now, unless the appointment has moved on (broadcast by hand, scheduled, canceled)."""
    try:
        a = client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": item["appointment_id"]}) or {}
    except BoostlingoError as exc:
        return {"status": "failed", "result": {"ok": False, "error": f"Couldn't read the appointment: {exc}"}}
    state = a.get("appointmentStateId")
    if state not in (1, 2):  # Draft approval, New: anything else was handled already
        return {"status": "skipped", "result": {"ok": False, "error": f"Not sent: the appointment is {a.get('appointmentStateName') or 'no longer New'}."}}
    res = _broadcast(item["appointment_id"], item.get("requested") or "")
    return {"status": "sent" if res.get("ok") else "failed", "result": res}


def run_due_broadcasts(now: datetime | None = None, only_id: str | None = None) -> list[dict]:
    """Send every pending broadcast whose time has come (or the one named, whatever its time). Returns what was done."""
    now = now or datetime.now(timezone.utc)
    with _queue_lock:
        items = _read_queue()
        due = [i for i in items if i.get("status") == "pending" and (i.get("id") == only_id if only_id else (parse_utc(i.get("due")) or now) <= now)]
        for i in due:
            i["status"] = "sending"
        if due:
            _write_queue(items)
    done = []
    for i in due:
        outcome = _send_queued(i)
        with _queue_lock:
            items = _read_queue()
            for j in items:
                if j.get("id") == i["id"]:
                    j.update(outcome, done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                    done.append(j)
            _write_queue(items)
    return done


def cancel_broadcast(queue_id: str) -> bool:
    with _queue_lock:
        items = _read_queue()
        hit = next((i for i in items if i.get("id") == queue_id and i.get("status") == "pending"), None)
        if not hit:
            return False
        hit.update(status="canceled", done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        _write_queue(items)
    log_lookup(f"broadcast:{hit['appointment_id']}", "scheduled broadcast canceled")
    return True


def _scheduler_loop() -> None:
    while True:
        try:
            run_due_broadcasts()
            run_groups()
        except Exception as exc:  # noqa: BLE001  (keep the thread alive whatever Boostlingo or the disk does)
            try:
                log_lookup("broadcast:scheduler", f"{type(exc).__name__}: {exc}")
            except OSError:
                pass
        time.sleep(SCHEDULER_SECONDS)


def _saved_result(n: int, label: str, status: int, body, payload: dict | None = None, broadcast: bool = False, requested: str = "",
                  broadcast_at: str | None = None) -> dict:
    """What one save attempt came to, for the page. With broadcast, the new appointment is also
    broadcast to its eligible interpreters, and the result says to how many."""
    if status == 200:
        shape = sorted(body.keys())[:12] if isinstance(body, dict) else type(body).__name__
        saved_id = _id_in(body)
        number = str(body.get("accountUniqueId") or "") if isinstance(body, dict) else ""
        if not saved_id and payload:  # the response didn't say: look the new appointment up
            found = _find_saved(payload)
            if found:
                saved_id = found.get("id")
                number = str(found.get("accountUniqueId") or "")
        if saved_id and not number:
            try:
                full = client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": saved_id}) or {}
                number = str(full.get("accountUniqueId") or "")
            except BoostlingoError:
                pass
        url = f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{number}" if number else ""
        log_lookup(f"save:{saved_id or '?'}", f"saved; response {json.dumps(shape)}")
        p = payload or {}
        start = parse_utc(p.get("startTime"))
        date = start.astimezone(zone(p.get("timezone"))).strftime("%m/%d/%Y") if start else ""
        try:
            language = name_of(names(client.dictionaries(), "languages"), p.get("languageToId"))
        except BoostlingoError:
            language = ""
        sent = None
        if broadcast and not saved_id:
            sent = {"ok": False, "error": "Boostlingo didn't say which id it got, so it wasn't broadcast; broadcast it there."}
        elif broadcast and broadcast_at:
            sent = schedule_broadcast(saved_id, number, label, text(p.get("clientCompanyName")), broadcast_at, requested)
        elif broadcast:
            sent = _broadcast(saved_id, requested)
        record_saved({"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": saved_id, "number": number,
                      "account": text(p.get("clientCompanyName")), "start": p.get("startTime"), "end": p.get("endTime"),
                      "timezone": p.get("timezone"), "subject": text(p.get("subject")), "language": language,
                      "boostlingo_url": url,
                      **({"broadcast": sent.get("sent", 0) if sent.get("ok") and not sent.get("scheduled") else 0, "broadcast_error": sent.get("error", ""),
                          **({"broadcast_scheduled": sent["due_iso"]} if sent.get("scheduled") else {})} if sent else {})})
        return {"n": n, "label": label, "ok": True, "id": saved_id, "number": number, "date": date, "boostlingo_url": url,
                "note": "" if number else "Created, but Boostlingo didn't say which number it got; find it in Day view.",
                **({"broadcast": sent} if sent else {})}
    detail = _refusal_text(body)
    log_lookup(f"save:{n}", f"HTTP {status} {detail[:120]} payload={json.dumps(payload or {}, ensure_ascii=False)}")
    return {"n": n, "label": label, "ok": False, "status": status, "error": f"Boostlingo answered HTTP {status}. {detail}".strip()}


def _save_all(payloads: list[dict], labels: list[str], broadcast: bool = False, requested: str = "", broadcast_at: str | None = None) -> list[dict]:
    results = []
    for n, (payload, label) in enumerate(zip(payloads, labels), start=1):
        try:
            status, body = client.save_appointment(payload)
        except BoostlingoError as exc:
            results.append({"n": n, "label": label, "ok": False, "error": str(exc)})
            continue
        results.append(_saved_result(n, label, status, body, payload, broadcast, requested, broadcast_at))
    return results


NEAR_MINUTES = 120  # an existing appointment starting within this of a new one is a likely duplicate


def find_duplicates(payloads: list[dict], labels: list[str]) -> list[dict]:
    """The account's other appointments on each new appointment's day, so a request that is already in
    the system (perhaps at a slightly different time) is caught before it's saved twice. One group per
    distinct new appointment (identical copies share one), each match with the gap in minutes and
    whether the times overlap; overlapping or within NEAR_MINUTES, in the same language, counts as likely
    (busy accounts have other languages' jobs all day), and the same requester ranks first. Canceled ones are
    left out. Groups with no matches are left out too."""
    dicts = client.dictionaries()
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
            rows = client.appointments_between(day_start.astimezone(timezone.utc).isoformat(),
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


@app.get("/new/duplicates.json")
def new_duplicates_json():
    """Possible duplicates for the form's current state (the page asks as dates, times or account change)."""
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)
    try:
        ctx = newform.build(client, places, request.args)
        if ctx["pick"]:
            return {"groups": []}
        return {"groups": find_duplicates(ctx["payloads"], ctx["payload_labels"])}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@app.post("/new/paste")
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
            coverage = _careoregon(text, parsed, flags, "paste:careoregon")   # a CareOregon request: coverage checked in HealthTrio
            query, left = paste.query_from_request(parsed, client, places)
            if coverage:
                query.update(coverage.get("query") or {})
                left = flags + left
    except paste.PasteError as exc:
        return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_error=str(exc), paste_text=text,
                               **newform.account_picker(client, request.args)), 400
    except SystemExit as exc:  # the request's account couldn't be resolved
        return render_template("new.html", boostlingo_form_url=BOOSTLINGO_FORM_URL, paste_error=str(exc), paste_text=text,
                               **newform.account_picker(client, request.args)), 400
    except BoostlingoError as exc:
        return home("", str(exc), 502)
    query = {k: v for k, v in query.items() if v not in (None, "", [])}
    if left:
        query["_left"] = left
    log_lookup(f"paste:{query.get('account')}", what)
    return redirect(url_for("new_appointment") + "?" + urlencode(query, doseq=True), code=303)


@app.post("/new/save")
def new_appointment_save():
    """Create the form's appointment(s) in Boostlingo. The page sends its own query string; the payloads
    are rebuilt here from it, so what's saved is exactly what the preview showed."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "")
    if not query:
        return {"error": "Nothing to save."}, 400
    args = MultiDict(parse_qsl(query, keep_blank_values=True))
    try:
        ctx = newform.build(client, places, args)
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
    return {"results": _save_all(ctx["payloads"], labels, broadcast=bool(ctx.get("broadcast")), requested=ctx.get("requested") or "",
                                 broadcast_at=ctx.get("broadcast_at_utc"))}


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
    dicts = client.dictionaries()
    langs = names(dicts, "languages")
    out = []
    for p in items:
        start, end = parse_utc(p.get("startTime")), parse_utc(p.get("endTime"))
        tz = zone(p.get("timezone"))
        when = fmt_time(start, tz) if start else "No start time"
        if start and end:
            when += " – " + end.astimezone(tz).strftime("%I:%M %p").lstrip("0")
        detail = " · ".join(x for x in [
            text(p.get("clientCompanyName")), name_of(langs, p.get("languageToId")), text(p.get("subject")),
            "with consumer" if p.get("consumer") else "", f"{len(p.get('invitees') or [])} invitees" if p.get("invitees") else ""] if x)
        out.append({"when": when, "detail": detail})
    return out


@app.route("/save", methods=["GET", "POST"])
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
        at = newform._local_dt(broadcast_at, "America/Los_Angeles")
        if not at or at <= datetime.now(timezone.utc) + timedelta(minutes=1):
            broadcast_at = newform.next_morning("America/Los_Angeles")
            at = newform._local_dt(broadcast_at, "America/Los_Angeles")
        broadcast_at_utc = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        summary = _payload_summary(items)
        labels = [f"{b['when']} · {b['detail']}" for b in summary]
        if request.form.get("confirm") != "1" or (request.form.get("acknowledge") != "1" and find_duplicates(items, labels)):
            return render_template("save.html", payload_text=payload_text, summary=summary, broadcast=broadcast, requested=requested,
                                   broadcast_when=broadcast_when, broadcast_at=broadcast_at, duplicates=find_duplicates(items, labels))
        results = _save_all(items, labels, broadcast=broadcast, requested=requested, broadcast_at=broadcast_at_utc)
    except BoostlingoError as exc:
        return render_template("save.html", payload_text=payload_text, error=str(exc)), 502
    return render_template("save.html", results=results)


@app.get("/saved")
def saved_bookings():
    """Every appointment created in Boostlingo from this computer, newest first."""
    rows = []
    queue = {i.get("appointment_id"): i for i in queued_broadcasts()}
    for e in saved_entries():
        tz = zone(e.get("timezone"))
        start, end = parse_utc(e.get("start")), parse_utc(e.get("end"))
        when = fmt_time(start, tz) if start else "—"
        if start and end:
            when += " – " + end.astimezone(tz).strftime("%I:%M %p").lstrip("0")
        saved_at = parse_utc(e.get("saved_at"))
        q = queue.get(e.get("id")) if e.get("broadcast_scheduled") else None
        done_here = bool(e.get("broadcast")) or (q is not None and q.get("status") in ("pending", "sending", "sent"))
        rows.append({**e, "when": when,
                     "can_broadcast": bool(e.get("id")) and not done_here and bool(start) and start > datetime.now(timezone.utc),
                     "can_edit": bool(e.get("id")) and bool(start) and start > datetime.now(timezone.utc),
                     "saved_local": f"{saved_at.astimezone(DAY_TZ):%b} {saved_at.astimezone(DAY_TZ).day}, {saved_at.astimezone(DAY_TZ).strftime('%I:%M %p').lstrip('0')}" if saved_at else "",
                     "number": str(e.get("number") or ""), "account": e.get("account") or "", "subject": e.get("subject") or "",
                     "language": e.get("language") or "", "boostlingo_url": e.get("boostlingo_url") or "",
                     "broadcast": e.get("broadcast") if "broadcast" in e else None, "broadcast_error": e.get("broadcast_error") or "",
                     "queue": q})
    return render_template("saved.html", entries=rows, log_path=str(SAVED_FILE))


@app.post("/saved/subject")
def saved_subject():
    """Change the subject of an appointment created from here, the way Boostlingo's Update Appointment form
    does (e.g. to add the travel pay prefix that was forgotten). The appointment is read first and again
    afterwards: the answer says what Boostlingo now shows, and flags anything other than the subject that
    moved. Interpreters already invited or confirmed stay as they are; a confirmed interpreter may get
    Boostlingo's usual change notice."""
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    saved_id = (request.form.get("id") or "").strip()
    subject = " ".join((request.form.get("subject") or "").split())
    entry = next((e for e in saved_entries() if str(e.get("id")) == saved_id), None) if saved_id.isdigit() else None

    def answer(res: dict, code: int = 200):
        if wants_json:
            return res, code
        return redirect(url_for("saved_bookings"), code=303)

    if not entry:
        return answer({"ok": False, "error": "That appointment isn't in the saved list."}, 404)
    if not subject:
        return answer({"ok": False, "error": "The subject can't be empty."}, 400)
    res, code = _edit_fields(int(saved_id), subject=subject)
    if res.get("ok") and not res.get("unchanged"):
        update_saved(int(saved_id), subject=res["subject"])
    return answer(res, code)


def _edit_fields(appointment_id: int, _initials: bool = False, **changes) -> tuple[dict, int]:
    """Change fields of an appointment (subject=..., description=...) the way Boostlingo's Update Appointment
    form does: read the form's model, post it back with the changes, read the appointment again and say what
    Boostlingo now shows, flagging anything else that moved. Interpreters and invitees are untouched by that
    payload; a confirmed interpreter may get Boostlingo's usual change notice. Only an appointment that is
    still Draft, New, Broadcasted, Confirm Interpreters or Scheduled is changed. Returns (answer, HTTP code)."""
    try:
        before = client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": int(appointment_id)}) or {}
        model = client.edit_model(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}, 502
    if before.get("appointmentStateId") not in NEEDS_ATTENTION | {5}:
        return {"ok": False, "error": f"It is {text(before.get('appointmentStateName')) or 'past'} in Boostlingo; change it there if it still should be."}, 200
    wanted = {k: v for k, v in changes.items() if text(v).strip() != text(model.get(k)).strip()}   # ids compare as text too
    custom: dict = {}
    if _initials:   # the account's "Scheduler's Initial" question gets this scheduler's initials, as the New appointment form does
        fid = client.custom_field_id(model.get("clientCompanyId"), "scheduler") if model.get("clientCompanyId") else None
        current = next((f.get("value") for f in model.get("fieldData") or [] if isinstance(f, dict) and f.get("fieldId") == fid), None)
        if fid and text(current).strip() != newform.SCHEDULER_INITIALS:
            custom[fid] = newform.SCHEDULER_INITIALS
    if not wanted and not custom:
        return {"ok": True, "unchanged": True, **{k: text(model.get(k)) for k in changes}}, 200
    try:
        status, body = client.update_appointment(client.edit_payload(model, fields=custom, **wanted))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}, 502
    if status != 200:
        log_lookup(f"edit:{appointment_id}", f"{', '.join(wanted)} edit HTTP {status}")
        return {"ok": False, "error": f"Boostlingo answered HTTP {status}. {_refusal_text(body)}".strip()}, 502
    try:
        after = client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": int(appointment_id)}) or {}
    except BoostlingoError:
        after = {}
    skip = {"edited", "isRevised", "revisedByAdmin", "appointmentStateUpdatedDate", "timeInAppointmentState", "actions",
            "actionLink", "validationMessage", "hiddenFieldIds", "customForm"} | set(changes)
    moved = sorted(k for k in set(before) | set(after) if k not in skip and before.get(k) != after.get(k)) if after else []
    log_lookup(f"edit:{appointment_id}", f"changed {', '.join(list(wanted) + (['initials'] if custom else []))}" + (f"; also moved: {', '.join(moved)}" if moved else ""))
    return {"ok": True, "initials": bool(custom), **{k: (text(after.get(k)) if after else wanted.get(k, text(model.get(k)))) for k in changes},
            "state": text(after.get("appointmentStateName")), "interpreters": len(after.get("interpreters") or []), "moved": moved,
            **({"warning": "Boostlingo also changed: " + ", ".join(moved)} if moved else {})}, 200


@app.post("/saved/broadcast")
def saved_broadcast():
    """Broadcast an appointment created from here that wasn't broadcast at the time. Boostlingo is asked
    first: only an appointment still New (or Draft approval) with nobody invited yet and a start in the
    future is broadcast, so one already broadcast there by hand, scheduled, confirmed or canceled is
    left alone and the page says what Boostlingo shows instead."""
    wants_json = "application/json" in (request.headers.get("Accept") or "")
    saved_id = (request.form.get("id") or "").strip()
    entry = next((e for e in saved_entries() if str(e.get("id")) == saved_id), None) if saved_id.isdigit() else None

    def answer(res: dict, code: int = 200):
        if wants_json:
            return res, code
        return redirect(url_for("saved_bookings"), code=303)

    if not entry:
        return answer({"ok": False, "error": "That appointment isn't in the saved list."}, 404)
    res, code = _broadcast_if_new(int(saved_id), "Saved")
    if res.get("ok"):
        update_saved(int(saved_id), broadcast=res.get("sent", 0), broadcast_error="",
                     broadcast_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), broadcast_from="saved page")
    return answer(res, code)


def _broadcast_if_new(appointment_id: int, where: str, requested: str = "") -> tuple[dict, int]:
    """Read the appointment in Boostlingo and broadcast it only when it is still New (or Draft approval) with
    nobody invited and a start in the future; otherwise say what Boostlingo shows ("already": True). With
    requested (names from the subject's "Requested: ..."), only the matching interpreters are invited, as the
    New appointment form does. Returns (answer, HTTP code)."""
    try:
        a = client._request("GET", "/api/web/appointment/appointment", q={"appointmentId": int(appointment_id)}) or {}
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}, 502
    state_name = text(a.get("appointmentStateName")) or "unknown"
    invited = [i for i in a.get("interpreters") or [] if isinstance(i, dict)]
    start = parse_utc(a.get("startTime"))
    if a.get("appointmentStateId") not in (1, 2) or invited:
        who = f"{len(invited)} interpreter{'' if len(invited) == 1 else 's'} on it" if invited else "nobody invited"
        log_lookup(f"broadcast:{appointment_id}", f"not sent from {where}: {state_name}, {who}")
        return {"ok": False, "already": True, "state": state_name, "invited": len(invited),
                "error": f"Already handled in Boostlingo: it is {state_name} with {who}. Nothing was sent."}, 200
    if start and start <= datetime.now(timezone.utc):
        return {"ok": False, "already": True, "state": state_name, "invited": 0, "error": "That appointment has already started. Nothing was sent."}, 200
    res = _broadcast(int(appointment_id), requested)
    return {**res, "state": state_name}, 200 if res.get("ok") else 502


def _queue_rows(items: list[dict]) -> list[dict]:
    out = []
    for i in items:
        r = dict(i)
        r["due_local"] = _due_text(i.get("due"))
        r["done_local"] = _due_text(i["done_at"]) if i.get("done_at") else ""
        r["boostlingo_url"] = f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{i.get('number')}" if i.get("number") else ""
        res = i.get("result") or {}
        if i.get("status") == "sent":
            r["outcome"] = f"Sent to {res.get('sent', 0)} interpreter{'' if res.get('sent') == 1 else 's'}" + (f" ({res['banned']} banned skipped)" if res.get("banned") else "")
            r["names"] = ", ".join(res.get("names") or [])
        elif i.get("status") in ("failed", "skipped"):
            r["outcome"] = res.get("error") or i["status"]
        elif i.get("status") == "canceled":
            r["outcome"] = "Canceled"
        else:
            r["outcome"] = ""
        out.append(r)
    return out


@app.get("/broadcasts")
def broadcasts_page():
    """Broadcasts waiting for their time, and the recent ones that went out (or didn't)."""
    items = queued_broadcasts()
    pending = sorted([i for i in items if i.get("status") in ("pending", "sending")], key=lambda i: i.get("due") or "")
    done = sorted([i for i in items if i.get("status") not in ("pending", "sending")], key=lambda i: i.get("done_at") or "", reverse=True)[:50]
    return render_template("broadcasts.html", pending=_queue_rows(pending), done=_queue_rows(done), queue_path=str(BROADCAST_FILE),
                           running=not os.environ.get("IRCO_TOOLS_NO_SCHEDULER"), groups=_group_rows())


GROUP_STATUS = {"held": "held until the first is taken", "offered": "offered to {who} only", "taken": "taken",
                "broadcast": "broadcast to everyone", "failed": "not broadcast"}


def _group_rows() -> list[dict]:
    """Groups being followed, then the last few days' finished ones, for the Broadcasts page."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=3)
    out = []
    for g in reversed(_read_groups()):
        if g.get("status") == "done" and (parse_utc(g.get("done_at")) or cutoff) < cutoff:
            continue
        who = (g.get("interpreter") or {}).get("name") or ""
        url = lambda n: f"{BASE_URL}/ng/#/app/{APP_ROLE}/viewer/appointment/{n}" if n else ""
        out.append({**g, "who": who, "until_local": _due_text(g.get("until")), "first_url": url(g["first"].get("number")),
                    "first_due_local": _due_text(g["first"]["due"]) if g["first"].get("due") and not g.get("first_sent") else "",
                    "rest": [{**m, "url": url(m.get("number")), "text": GROUP_STATUS.get(m["status"], m["status"]).format(who=who or "?")
                              + (f" ({m['note']})" if m.get("note") and m["status"] in ("broadcast", "failed", "taken") else "")}
                             for m in g["rest"]]})
    return out[:30]


@app.post("/broadcasts/group")
def broadcast_group_now():
    """Stop waiting on a group: broadcast its remaining appointments to everyone now."""
    run_groups(only_id=request.form.get("id") or "-")
    return redirect(url_for("broadcasts_page"), code=303)


@app.post("/broadcasts/send")
def broadcast_send_now():
    done = run_due_broadcasts(only_id=request.form.get("id") or "")
    log_lookup("broadcast:send-now", f"{len(done)} sent")
    return redirect(url_for("broadcasts_page"), code=303)


@app.post("/broadcasts/cancel")
def broadcast_cancel():
    cancel_broadcast(request.form.get("id") or "")
    return redirect(url_for("broadcasts_page"), code=303)


TABLE_SCAN_MAX_BYTES = 60 * 1024 * 1024
_scan_lock = threading.Lock()   # one scan at a time: it keeps every OCR engine busy


@app.get("/table")
def table_page():
    return render_template("table.html")


@app.post("/table/scan")
def table_scan():
    """Read the table in the uploaded screenshots/PDFs. Files are processed in memory; nothing is kept."""
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return {"error": "That's more than 60 MB; send fewer pages at a time."}, 413
    files = [(f.filename or "pasted image", f.read()) for f in request.files.getlist("files") if f]
    files = [(name, data) for name, data in files if data]
    if not files:
        return {"error": "No image or PDF came through."}, 400
    try:
        with _scan_lock:
            return tablescan.scan(files)
    except tablescan.ScanError as exc:
        return {"error": str(exc)}, 422


# --- MCHD batch ----------------------------------------------------------------------------------
# The county's interpreter report (screenshots/PDFs) -> coverage checked in HealthTrio -> bookings in
# Boostlingo. Rows live in the page; each step sends them back and gets them re-planned. Nothing is kept.

_clinic_places: dict[str, str] = {}


def _clinic_place(address: str) -> str:
    """The address search's key for a clinic's address (looked up once, then remembered while running)."""
    if address and address not in _clinic_places:
        try:
            hits = places.suggest(address, limit=1)
        except PlacesError:
            hits = []
        _clinic_places[address] = hits[0]["key"] if hits else ""
    return _clinic_places.get(address, "")


def _form_options(account_id: int) -> dict[int, dict[str, int]]:
    """The account's multiple-choice questions: field id -> option name -> option id."""
    return {f["fieldId"]: {text(o.get("name") or o.get("value")): o["id"] for o in f.get("options") or [] if o.get("id") is not None}
            for f in client.account_form(account_id).get("fields") or []
            if f.get("fieldFormatTypeId") == newform.CUSTOM_FORMAT and f.get("options")}


def mchd_plan(rows: list[dict]) -> list[dict]:
    """Each report row with its booking: times, account, problems, and the New appointment link."""
    langs = {i["id"]: text(i.get("name")) for i in client.dictionaries().get("languages") or [] if i.get("id") and i.get("enabled", True)}
    out = []
    for row in rows:
        row = {k: v for k, v in row.items() if k != "booking"} if isinstance(row, dict) else {}
        b = mchd.plan_booking(row, newform.SCHEDULER_INITIALS)
        if b["query"]:
            query, more = mchd.resolve_ids(b["query"], langs, _clinic_place(b["query"].get("address", "")),
                                           _form_options(b["query"]["account"]))
            b["query"], b["problems"] = query, b["problems"] + more
            b["new_url"] = url_for("new_appointment") + "?" + urlencode(query, doseq=True)
        out.append({**row, "booking": b})
    mchd.check_groups([r["booking"] for r in out])
    return out


def _mchd_rows() -> list[dict]:
    data = request.get_json(silent=True) or {}
    rows = data.get("rows")
    return [r for r in rows if isinstance(r, dict)][:300] if isinstance(rows, list) else []


# --- OHP check: a workbook of member IDs looked up in HealthTrio (ohpcheck.py) -------------------------
_ohp_threads: dict[str, threading.Event] = {}   # job id -> its stop flag, while it runs
_ohp_lock = threading.Lock()


def _ohp_jobs():
    import ohpcheck
    out = []
    for j in ohpcheck.jobs():
        with _ohp_lock:
            if j["state"] == "running" and j["id"] not in _ohp_threads:
                j["state"] = "stopped"   # the app was restarted mid-check: Continue picks it up
        j["rows_total"] = len((ohpcheck.load(j["id"]) or {}).get("rows", []))
        out.append(j)
    return out


@app.get("/ohp")
def ohp_page():
    import ohpcheck
    return render_template("ohp.html", jobs=_ohp_jobs(), today=date.today().isoformat(), folder=str(ohpcheck.FOLDER),
                           error=request.args.get("error") or "")


@app.post("/ohp/start")
def ohp_start():
    """A new check from an uploaded workbook (IDs in column A of its first sheet) or pasted IDs."""
    import ohpcheck
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return redirect(url_for("ohp_page", error="That file is too big."), code=303)
    f = request.files.get("workbook")
    data = f.read() if f and f.filename else b""
    ids: list[str] = []
    if data:
        try:
            ids = ohpcheck.ids_from_workbook(data)
        except Exception as exc:  # noqa: BLE001
            return redirect(url_for("ohp_page", error=f"Couldn't read the workbook: {exc}"), code=303)
    ids += ohpcheck.ids_from_text(request.form.get("ids") or "")
    if not ids:
        return redirect(url_for("ohp_page", error="No member IDs found: column A of the workbook's first sheet, or paste them."), code=303)
    try:
        asof = date.fromisoformat(request.form.get("asof") or "")
    except ValueError:
        asof = date.today()
    name = (request.form.get("name") or "").strip() or (f.filename if f and f.filename else "")
    job_id = ohpcheck.new_job(name, ids, asof, data or None)
    log_lookup(f"ohp:{job_id}", f"new check: {len(ids)} ids")
    return _ohp_run(job_id)


def _ohp_run(job_id: str):
    import ohpcheck
    with _ohp_lock:
        if job_id in _ohp_threads:
            return redirect(url_for("ohp_page"), code=303)
        stop = threading.Event()
        _ohp_threads[job_id] = stop

    def work():
        try:
            ohpcheck.run(job_id, healthtrio_client, stop, log=lambda m: log_lookup("ohp", m))
        except Exception as exc:  # noqa: BLE001
            j = ohpcheck.load(job_id)
            if j:
                j["state"], j["note"] = "stopped", f"{type(exc).__name__}: {exc}"
                ohpcheck.save(j)
            log_lookup(f"ohp:{job_id}", f"{type(exc).__name__}: {exc}")
        finally:
            with _ohp_lock:
                _ohp_threads.pop(job_id, None)
    threading.Thread(target=work, name=f"ohp-{job_id}", daemon=True).start()
    return redirect(url_for("ohp_page"), code=303)


@app.post("/ohp/run")
def ohp_run():
    return _ohp_run(re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or ""))


@app.post("/ohp/stop")
def ohp_stop():
    with _ohp_lock:
        stop = _ohp_threads.get(re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or ""))
    if stop:
        stop.set()
    return redirect(url_for("ohp_page"), code=303)


@app.get("/ohp/status")
def ohp_status():
    import ohpcheck
    j = ohpcheck.load(re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or ""))
    if not j:
        return {"error": "no such check"}, 404
    with _ohp_lock:
        state = j["state"] if not (j["state"] == "running" and j["id"] not in _ohp_threads) else "stopped"
    return {"state": state, "done": sum(1 for r in j["rows"] if r.get("status")), "total": len(j["rows"]),
            "active": sum(1 for r in j["rows"] if r.get("status") == "active"), "note": j.get("note", "")}


@app.get("/ohp/download")
def ohp_download():
    import ohpcheck
    from flask import Response
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.args.get("job") or "")
    j = ohpcheck.load(job_id)
    if not j:
        abort(404)
    data = ohpcheck.workbook(job_id)
    name = re.sub(r"[^A-Za-z0-9 _.-]", "", j.get("name") or "ohp-check").replace(".xlsx", "") or "ohp-check"
    return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name} - checked.xlsx"'})


@app.post("/ohp/delete")
def ohp_delete():
    import ohpcheck
    job_id = re.sub(r"[^A-Za-z0-9_-]", "", request.form.get("job") or "")
    with _ohp_lock:
        stop = _ohp_threads.get(job_id)
    if stop:
        stop.set()
    ohpcheck.delete(job_id)
    return redirect(url_for("ohp_page"), code=303)


@app.get("/mchd")
def mchd_page():
    return render_template("mchd.html", initials=newform.SCHEDULER_INITIALS, broadcast_at=newform.next_morning("America/Los_Angeles"),
                           broadcast_hour=newform.BROADCAST_HOUR)


@app.post("/mchd/scan")
def mchd_scan():
    """Read the report's screenshots/PDFs (like Table from image) and plan a booking for each row."""
    if (request.content_length or 0) > TABLE_SCAN_MAX_BYTES:
        return {"error": "That's more than 60 MB; send fewer pages at a time."}, 413
    files = [(f.filename or "pasted image", f.read()) for f in request.files.getlist("files") if f]
    files = [(name, data) for name, data in files if data]
    if not files:
        return {"error": "No image or PDF came through."}, 400
    try:
        with _scan_lock:
            found = tablescan.scan(files)
        rows = [r for t in found.get("tables") or [] for r in mchd.rows_from_table(t)]
        if not rows:
            return {"error": "No appointments found: is this the Interpreter Scheduling report?", "problems": found.get("problems")}, 422
        report = [{"headers": t.get("headers") or [], "rows": t.get("rows") or [], "sources": t.get("sources") or []}
                  for t in found.get("tables") or []]   # the report as read, for copying names from
        return {"rows": mchd_plan(rows), "report": report, "previews": found.get("previews") or [], "problems": found.get("problems") or []}
    except tablescan.ScanError as exc:
        return {"error": str(exc)}, 422
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@app.post("/mchd/plan")
def mchd_replan():
    """Plan the rows again after an edit (a cell, gender, requested interpreter, coverage, group).
    With {"suggest_groups": true}, back-to-back appointments are put in groups first."""
    try:
        rows = _mchd_rows()
        if (request.get_json(silent=True) or {}).get("suggest_groups"):
            labels = mchd.suggest_groups([r["booking"] for r in mchd_plan(rows)])
            for row, label in zip(rows, labels):
                row["group"] = label
        return {"rows": mchd_plan(rows)}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@app.post("/mchd/healthtrio")
def mchd_healthtrio():
    """{"action": "open"} opens the HealthTrio sign-in window; {"action": "check"} exercises the session (a fetch
    from inside the tab) and reports; anything else reports from the window's tabs alone."""
    data = request.get_json(silent=True) or {}
    if data.get("action") == "open":
        return healthtrio_client.open()
    if data.get("action") == "check":
        healthtrio_client.ping()
    return healthtrio_client.status()


@app.post("/mchd/coverage")
def mchd_coverage():
    """Check one row's coverage in HealthTrio as of its visit date, and plan it again."""
    rows = _mchd_rows()
    if len(rows) != 1:
        return {"error": "Send one row."}, 400
    row = rows[0]
    first, last = mchd.split_name(row.get("patient", ""))
    clinic = mchd.clinic_for(row.get("dept", ""))
    day = mchd.parse_date(row.get("date", ""))
    if not day:
        return {"error": "The row has no visit date."}, 400
    try:
        cov = healthtrio_client.lookup(re.sub(r"\s", "", row.get("medicaid") or "").upper(), day, last,
                                       mchd.parse_date(row.get("dob", "")), bool(clinic and clinic.dental))
    except healthtrio.NotSignedIn as exc:
        return {"error": str(exc), "signed_out": True}, 409
    except healthtrio.HealthTrioError as exc:
        return {"error": str(exc)}, 502
    except Exception as exc:  # noqa: BLE001  (a page that didn't look as expected)
        log_lookup("healthtrio", f"{type(exc).__name__}")
        return {"error": f"HealthTrio lookup failed ({type(exc).__name__})."}, 502
    row["coverage"] = cov
    try:
        return {"rows": mchd_plan([row])}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


@app.post("/mchd/save")
def mchd_save():
    """Create the chosen rows in Boostlingo, each through the New appointment form's own build, after the
    page has shown possible duplicates (acknowledge). Rows with problems aren't sent. With broadcast_when
    "later", each one's broadcast is queued for broadcast_at (local time) instead of sent right away, as on
    the New appointment page; the form's own build checks the time and moves one that has passed."""
    data = request.get_json(silent=True) or {}
    when = {"broadcast_when": "later" if data.get("broadcast_when") == "later" else "now",
            "broadcast_at": str(data.get("broadcast_at") or "").strip()}
    try:
        planned = mchd_plan(_mchd_rows())
        ready, skipped = [], []
        for r in planned:
            b = r["booking"]
            label = f"{b['date']} {b['appt_time']} · {b['clinic']} · {b['first']} {b['last']} · {b['language']}"
            if b["problems"] or not b["query"]:
                skipped.append({"label": label, "error": "; ".join(b["problems"]) or "Nothing to book."})
            else:
                ready.append((b, label))
        # In a group, the earliest ready appointment is broadcast; the others are held for its interpreter.
        firsts: dict[str, dict] = {}
        for b, _ in sorted(ready, key=lambda x: x[0]["visit_at"]):
            if b["group"]:
                firsts.setdefault(b["group"], b)
        held = {id(b) for b, _ in ready if b["group"] and firsts[b["group"]] is not b}
        items = []
        for b, label in ready:
            query = dict(b["query"], **when)
            if id(b) in held:
                query.update(broadcast="", auto_broadcast="off")
            ctx = newform.build(client, places, MultiDict(list(query.items())))
            if ctx.get("pick") or ctx.get("missing"):
                skipped.append({"label": label, "error": "Still missing: " + ", ".join(ctx.get("missing") or ["account"])})
                continue
            items.append((ctx, label, b))
        if not items:
            return {"results": [], "skipped": skipped}
        payloads = [p for ctx, _, _ in items for p in ctx["payloads"]]
        labels = [label for ctx, label, _ in items for _ in ctx["payloads"]]
        if not data.get("acknowledge"):
            groups = find_duplicates(payloads, labels)
            if groups:
                return {"needs_ack": True, "duplicates": groups, "skipped": skipped}
        results = []
        saved: dict[str, list[tuple[dict, dict]]] = {}   # group -> (booking, result), the first one first
        for ctx, label, b in sorted(items, key=lambda x: (id(x[2]) in held, x[2]["visit_at"])):
            got = _save_all(ctx["payloads"], [label] * len(ctx["payloads"]), broadcast=bool(ctx.get("broadcast")),
                            requested=ctx.get("requested") or "", broadcast_at=ctx.get("broadcast_at_utc"))
            for r in got:
                if b["group"]:
                    r["group"] = b["group"]
                    r["held"] = id(b) in held
                    saved.setdefault(b["group"], []).append((b, r))
            results += got
        for label, members in saved.items():
            follow_group(label, members)
        for n, r in enumerate(results, start=1):
            r["n"] = n
        return {"results": results, "skipped": skipped}
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502


# --- Groups: back-to-back appointments offered to the interpreter who takes the first ------------------
GROUP_FILE = HOME / "groups.json"
GROUP_LEAD_WAIT = timedelta(minutes=int(os.environ.get("IRCO_GROUP_LEAD_MINUTES") or 10))    # for someone to take the first
GROUP_OFFER_WAIT = timedelta(minutes=int(os.environ.get("IRCO_GROUP_OFFER_MINUTES") or 10))  # for them to take the rest
NEW, CONFIRM, SCHEDULED = 2, 4, 5   # Boostlingo appointment states
_group_lock = threading.Lock()


def _read_groups() -> list[dict]:
    try:
        items = json.loads(GROUP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [g for g in items if isinstance(g, dict)] if isinstance(items, list) else []


def _write_groups(items: list[dict]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = GROUP_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-200:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(GROUP_FILE)


def _group_label(b: dict) -> str:
    """A group member as the Broadcasts page shows it (no patient details)."""
    return f"{b['weekday']} {b['date']} {b['appt_time']} · {b['clinic']} · {b['language']}"


def follow_group(label: str, members: list[tuple[dict, dict]]) -> None:
    """After a group is saved: keep following it (its first appointment broadcast, the rest held), or,
    if the first wasn't created, broadcast the rest now. A first whose broadcast is scheduled for later is
    followed from that time: the wait for someone to take it starts when the broadcast goes out, and if
    the queued broadcast is canceled or fails, the rest go to everyone."""
    now = datetime.now(timezone.utc)
    first_b, first_r = members[0]
    rest = [(b, r) for b, r in members[1:] if r.get("ok") and r.get("id")]
    if not rest:
        return
    if first_r.get("held") or not (first_r.get("ok") and first_r.get("id")):
        for b, r in rest:   # nobody to follow: broadcast as usual
            r["broadcast"] = _broadcast(r["id"])
        return
    bc = first_r.get("broadcast") or {}
    due = parse_utc(bc.get("due_iso")) if bc.get("scheduled") else None
    group = {"id": f"{first_r['id']}-{int(time.time())}", "label": label, "created_at": now.isoformat(timespec="seconds"),
             "status": "waiting", "until": ((due or now) + GROUP_LEAD_WAIT).isoformat(timespec="seconds"), "interpreter": None,
             "first": {"id": first_r["id"], "number": first_r.get("number", ""), "label": _group_label(first_b),
                       **({"queue_id": bc.get("queue_id"), "due": bc.get("due_iso")} if due else {})},
             "rest": [{"id": r["id"], "number": r.get("number", ""), "label": _group_label(b), "status": "held"} for b, r in rest]}
    with _group_lock:
        items = _read_groups()
        items.append(group)
        _write_groups(items)
    log_lookup(f"group:{group['id']}", f"following; {len(rest)} held")


def _states(ids: list[int]) -> dict[int, dict]:
    """Each appointment's state and assigned interpreters, from Boostlingo's list."""
    found = client._request("POST", "/api/web/appointment/appointments", body={"appointmentIds": ids}) or {}
    return {r["id"]: r for r in found.get("appointments") or [] if isinstance(r, dict) and r.get("id")}


def _taken_by(row: dict | None) -> dict | None:
    """The interpreter an appointment is scheduled with (confirmed), if any."""
    if not row or row.get("state") not in (SCHEDULED, 6):   # 6: In Progress
        return None
    for i in row.get("interpreters") or []:
        if (i.get("status") or {}).get("name") == "Confirmed" and i.get("id"):
            return {"id": i["id"], "name": text(i.get("name"))}
    return None


def _broadcast_rest(group: dict, why: str, only: list[dict] | None = None) -> None:
    for m in only if only is not None else group["rest"]:
        if m["status"] in ("held", "offered"):
            res = _broadcast(m["id"])
            m.update(status="broadcast" if res.get("ok") else "failed", note=why if res.get("ok") else res.get("error", ""),
                     done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _queued_first(group: dict) -> dict | None:
    """The queue entry for the group's first appointment, when its broadcast was scheduled rather than sent."""
    qid = (group.get("first") or {}).get("queue_id")
    if not qid:
        return None
    return next((i for i in queued_broadcasts() if i.get("id") == qid), None)


def run_groups(now: datetime | None = None, only_id: str | None = None) -> None:
    """One look at every group being followed (the scheduler calls this every half minute):
    - the first one taken (Scheduled): offer the held ones to that interpreter only;
    - not taken in time, or canceled: broadcast the held ones to everyone;
    - an offered one taken: done; turned down (back to New) or not taken in time: broadcast it to everyone.
    `only_id` broadcasts that group's remaining ones now (the Broadcasts page's button)."""
    now = now or datetime.now(timezone.utc)
    with _group_lock:
        items = _read_groups()
        active = [g for g in items if g.get("status") in ("waiting", "offered") and (not only_id or g["id"] == only_id)]
        if not active:
            return
        try:
            states = _states(sorted({g["first"]["id"] for g in active} | {m["id"] for g in active for m in g["rest"]}))
        except BoostlingoError as exc:
            log_lookup("group:check", str(exc))
            return
        for g in active:
            if only_id:
                _broadcast_rest(g, "broadcast by hand")
            elif g["status"] == "waiting":
                first = states.get(g["first"]["id"])
                who = _taken_by(first)
                queued = _queued_first(g)
                if queued and queued.get("status") in ("pending", "sending") and not who:
                    continue    # the first's broadcast hasn't gone out yet: nothing to wait for
                if queued and queued.get("status") == "sent" and not g.get("first_sent"):
                    sent_at = parse_utc(queued.get("done_at")) or now   # the wait starts when it went out, however late
                    g["first_sent"] = sent_at.isoformat(timespec="seconds")
                    g["until"] = max(parse_utc(g["until"]) or now, sent_at + GROUP_LEAD_WAIT).isoformat(timespec="seconds")
                if who:
                    g["interpreter"] = who
                    for m in g["rest"]:
                        status, body = client.broadcast(m["id"], [who["id"]])
                        if status == 200:
                            m.update(status="offered", until=(now + GROUP_OFFER_WAIT).isoformat(timespec="seconds"))
                        else:
                            _broadcast_rest(g, f"couldn't offer it to {who['name']}", only=[m])
                    g["status"] = "offered"
                elif queued and queued.get("status") in ("canceled", "skipped", "failed"):
                    _broadcast_rest(g, "the first's scheduled broadcast was canceled" if queued["status"] == "canceled"
                                    else f"the first wasn't broadcast ({(queued.get('result') or {}).get('error') or queued['status']})")
                elif (parse_utc(g["until"]) or now) <= now or (first and first.get("state") not in (1, NEW, 3, CONFIRM, SCHEDULED)):
                    _broadcast_rest(g, "nobody took the first one in time" if (parse_utc(g["until"]) or now) <= now else "the first one was canceled")
            if g["status"] == "offered":
                for m in g["rest"]:
                    if m["status"] != "offered":
                        continue
                    row = states.get(m["id"])
                    if _taken_by(row):
                        m.update(status="taken", note=f"taken by {_taken_by(row)['name']}", done_at=now.isoformat(timespec="seconds"))
                    elif row and row.get("state") == NEW:
                        _broadcast_rest(g, f"{g['interpreter']['name']} turned it down", only=[m])
                    elif (parse_utc(m.get("until")) or now) <= now and not (row and row.get("state") == CONFIRM):
                        _broadcast_rest(g, f"{g['interpreter']['name']} didn't take it in time", only=[m])
            if all(m["status"] not in ("held", "offered") for m in g["rest"]):
                g["status"] = "done"
                g["done_at"] = now.isoformat(timespec="seconds")
        _write_groups(items)


@app.get("/new/requesters.json")
def new_requesters_json():
    """The account's requesters, re-read from Boostlingo (for the Refresh button after adding someone)."""
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)
    account_id = newform._int(request.args.get("account"))
    if not account_id:
        return {"error": "No account."}, 400
    try:
        people = client.requesters(account_id, fresh=True)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    rows = sorted(({"id": r.get("id"), "name": newform._label(r) or newform._str(r.get("email")), "email": newform._str(r.get("email"))}
                   for r in people if r.get("id") and not r.get("disabled")), key=lambda r: r["name"].lower())
    return {"requesters": [[r["id"], r["name"] + (f" · {r['email']}" if r["email"] else "")] for r in rows]}


@app.get("/new/places.json")
def new_places_json():
    """Address suggestions for the Location box: the account's saved locations (onsite only), then real
    places from Google Places (with GOOGLE_MAPS_API_KEY) or the US Census geocoder. Typed text is never
    saved as an address; one of these has to be picked."""
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        abort(403)
    text = (request.args.get("q") or "").strip()
    account_id = newform._int(request.args.get("account"))
    onsite = request.args.get("onsite") == "1"
    if len(text) < 3 or not account_id:
        return {"suggestions": [], "provider": places.provider}
    try:
        suggestions = newform.place_candidates(client, places, text, account_id, onsite)
    except BoostlingoError as exc:
        return {"error": str(exc)}, 502
    return {"suggestions": suggestions, "provider": places.provider}


@app.errorhandler(403)
def forbidden(_):
    return "IRCO lookup only answers on this computer.", 403


CAREOREGON = re.compile(r"care\s*oregon", re.I)
CAREOREGON_ACCOUNT = "CareOregon Networks"
CAREOREGON_LABELS = {"agency": "CareOregon Requesting Department or Networks Agency Name", "first": "Clients First Name",
                     "last": "Clients Last Name", "ohp": "OHP/Billing Code", "plan": "Benefit Plan",
                     "dob": "Clients Date of Birth (MM/DD/YYYY)", "care": "Type of Care", "setting": "Care Setting"}


def _careoregon(text: str, req: dict, flags: list[str], log_key: str = "careoregon") -> dict | None:
    """A request billed to CareOregon, handled like the MCHD batch does: the client's coverage is checked in
    HealthTrio as of the first date, and with an active plan the booking goes on CareOregon Networks with
    the account's questions filled (agency, client, OHP id, plan, DOB, type of care, care setting) and the
    CareOregon service type and special interpreter priority. Anything billed through CareOregon goes on CareOregon
    Networks, coverage found or not: the flag says what HealthTrio found, so the details can be checked with the
    requester. Returns what was found (for the page), or None when it isn't a CareOregon request."""
    fields = req.get("fields") or {}
    if not (CAREOREGON.search(text) or CAREOREGON.search(req.get("account", "")) or fields.get(CAREOREGON_LABELS["ohp"])):
        return None
    consumer = req.get("consumer") or {}
    first, last = consumer.get("first", ""), consumer.get("last", "")
    if not first and fields.get(CAREOREGON_LABELS["first"]):
        first, last = fields.get(CAREOREGON_LABELS["first"], ""), fields.get(CAREOREGON_LABELS["last"], "")
    dob = None
    for cand in (consumer.get("dob", ""), fields.get(CAREOREGON_LABELS["dob"], "")):
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y"):
            try:
                dob = datetime.strptime(cand.strip(), fmt).date()
                break
            except (ValueError, AttributeError):
                continue
        if dob:
            break
    member = re.sub(r"\s", "", fields.get(CAREOREGON_LABELS["ohp"], "") or "").upper()
    if not mchd.MEDICAID.match(member):   # a CPT/billing code isn't an OHP id; the OHP id is found in HealthTrio
        if member:
            req["notes"] = (req.get("notes", "") + f"\nBilling code given: {member}.").strip()
            fields.pop(CAREOREGON_LABELS["ohp"], None)
        member = ""
    dental = bool(re.search(r"\bdental|dentist|orthodont", text, re.I)) or "dental" in (fields.get(CAREOREGON_LABELS["care"], "") or "").lower()
    first_date = next((d for d in req.get("dates") or [] if d), "")
    try:
        asof = datetime.strptime(first_date, "%Y-%m-%d").date() if first_date else date.today()
    except ValueError:
        asof = date.today()
    result: dict = {"client": f"{first} {last}".strip(), "asof": asof.isoformat(), "member": member, "status": "", "how": "", "plan": "", "note": ""}
    agency = fields.get(CAREOREGON_LABELS["agency"]) or ("" if CAREOREGON.search(req.get("account", "")) else req.get("account", ""))
    try:
        cov = healthtrio_client.lookup(member, asof, last, dob, dental)
    except healthtrio.NotSignedIn:
        result.update(status="not checked", note="HealthTrio isn't signed in: use the Sign in to HealthTrio button, then paste or prepare again.")
        cov = None
    except Exception as exc:  # noqa: BLE001
        result.update(status="not checked", note=f"HealthTrio lookup failed: {exc}")
        cov = None
    if cov:
        result.update(status=cov.get("status", ""), how=cov.get("how", ""), plan=cov.get("plan", ""),
                      member=cov.get("member_id") or member, found=f"{cov.get('first', '')} {cov.get('last', '')}".strip())
    active = bool(cov and cov.get("status") == "active")
    if True:   # billed through CareOregon: always booked on CareOregon Networks; the flag says what the coverage check found
        req["account"] = CAREOREGON_ACCOUNT
        plain = (req.get("language_to", "") in mchd.PLAIN_SERVICE_LANGUAGES
                 or (req.get("language_to", "") in mchd.PLAIN_IF_FEMALE and str(req.get("gender", "")).startswith("Female")))
        fields = dict(fields)
        fields.update({k: v for k, v in {
            CAREOREGON_LABELS["agency"]: agency, CAREOREGON_LABELS["first"]: first, CAREOREGON_LABELS["last"]: last,
            CAREOREGON_LABELS["ohp"]: result["member"], CAREOREGON_LABELS["plan"]: result["plan"],
            CAREOREGON_LABELS["dob"]: f"{dob:%m/%d/%Y}" if dob else fields.get(CAREOREGON_LABELS["dob"], ""),
            CAREOREGON_LABELS["care"]: fields.get(CAREOREGON_LABELS["care"]) or ("Dental" if dental else "Physical"),
            CAREOREGON_LABELS["setting"]: fields.get(CAREOREGON_LABELS["setting"]) or ("Telehealth" if req.get("mode") in ("third_party", "telephonic") else "Office Outpatient"),
        }.items() if v})
        req["fields"] = fields
        result["query"] = {"service_type": mchd.SERVICE_PLAIN if plain else mchd.SERVICE_COA,
                           "interpreter_priority": mchd.PRIORITY_REGULAR if plain else mchd.PRIORITY_SPECIAL,
                           **({} if plain else {"interpreter_special": newform.SCHEDULER_INITIALS})}
        if active:
            flags.insert(0, f"CareOregon coverage active on {asof:%m/%d/%Y}: {result['plan']} (found by {result['how']}); booked on {CAREOREGON_ACCOUNT}.")
        elif cov is None:
            flags.insert(0, f"CareOregon request, coverage NOT verified: {result['note']} Booked on {CAREOREGON_ACCOUNT} meanwhile.")
        else:
            result["note"] = f"No active CareOregon coverage on {asof:%m/%d/%Y} ({cov.get('status')}, searched by {cov.get('how')})."
            flags.insert(0, result["note"] + f" Booked on {CAREOREGON_ACCOUNT} as a CareOregon request; check the member details "
                            "(name, date of birth, OHP id) with the requester before saving.")
    log_lookup(log_key, f"careoregon {result['status']}")
    return result


HEALTHTRIO_KEEPALIVE_MINUTES = int(os.environ.get("HEALTHTRIO_KEEPALIVE_MINUTES") or 10)   # 0 turns it off


def _healthtrio_keepalive_loop() -> None:
    """While a HealthTrio window is signed in, fetch its home page every few minutes from inside the tab, so the
    session doesn't time out between lookups. Nothing happens when the window is closed or signed out."""
    was = None
    while True:
        time.sleep(HEALTHTRIO_KEEPALIVE_MINUTES * 60)
        try:
            s = healthtrio_client.status()
            if s["open"] and (s["signed_in"] or s["session_ended"]):
                ok = healthtrio_client.ping()
                if ok != was:
                    log_lookup("healthtrio", "session alive" if ok else "session ended")
                was = ok
        except Exception as exc:  # noqa: BLE001  (keep the thread alive)
            try:
                log_lookup("healthtrio", f"keepalive: {type(exc).__name__}")
            except OSError:
                pass


if not os.environ.get("IRCO_TOOLS_NO_SCHEDULER"):  # tests set this; the app sends due broadcasts while it runs
    threading.Thread(target=_scheduler_loop, name="broadcasts", daemon=True).start()
    if HEALTHTRIO_KEEPALIVE_MINUTES > 0:   # and keeps a HealthTrio sign-in alive
        threading.Thread(target=_healthtrio_keepalive_loop, name="healthtrio-keepalive", daemon=True).start()
