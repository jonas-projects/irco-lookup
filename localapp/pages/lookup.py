"""The look-up pages: the home page with the Gmail buttons, an appointment by its number, who sent an email, and bookings at an address."""

import collections
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, redirect, render_template, request, url_for

from appointments.view import address, creation, describe, summarize
from appointments.writes import short_call_billing
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.text import SCHEDULING_CALL_MINUTES, address_tokens, is_scheduling_call, text
from core.timefmt import DAY_TZ, zone
import services
from settings import PORT

bp = Blueprint("lookup", __name__)


NUMBER = re.compile(r"^\d{6,20}$")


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


# --- Pages ------------------------------------------------------------------------------

def home(number="", error=None, status=200):
    return render_template("index.html", search_url=search_url(), bookmarklet=bookmarklet(), copy_bookmarklet=copy_bookmarklet(),
                           test_bookmarklet=test_bookmarklet(), number=number, error=error), status


@bp.get("/", endpoint="index")
def index():
    return home()


@bp.get("/lookup", endpoint="lookup")
def lookup():
    raw = (request.args.get("n") or "").strip()
    email = EMAIL.search(raw)
    if email:  # an email address: find the account and requester
        return redirect(url_for("lookup.find", **{"from": email.group(0)}))
    if ADDRESS.match(raw):  # a street address: who books there
        return redirect(url_for("lookup.address", q=raw[:150]))
    number = number_from(raw)
    if not NUMBER.match(number):
        if re.search(r"[A-Za-z]{2,}", raw):  # a name or organization
            return redirect(url_for("lookup.find", q=raw[:100]))
        return home(raw, "Enter an appointment number, an email address or a name.", 400)
    try:
        record = services.client.find_appointment(number)
        if record is None:
            log_lookup(number, "not found")
            return home(number, f"No appointment {number} in Boostlingo.", 404)
        view = describe(record, services.client.dictionaries())
        view["id"] = record.get("id")
        view["scheduling_call"] = is_scheduling_call(view.get("subject"))
        try:
            view["created"] = creation(services.client.history(record["id"]), zone(record.get("timezone")))
        except BoostlingoError:
            view["created"] = {"kind": "unknown", "label": "Creator unknown", "by": "",
                               "when": "", "clone": False, "error": True}
    except BoostlingoError as exc:
        log_lookup(number, "error")
        return home(number, str(exc), 502)
    except Exception:  # unexpected data from Boostlingo: say so instead of a blank error page
        services.app.logger.exception("couldn't display appointment")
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


def appointments_for(requester_ids: set, terms: list[str], have: list[dict] | None = None) -> list[dict]:
    """Every booking by these requesters, found by searching each term; newest first, no duplicates."""
    rows, seen = [], set()
    for batch in [have or []] + [services.client.search_appointments(t) for t in dict.fromkeys(t for t in terms if t)]:
        for r in batch:
            if r.get("clientId") in requester_ids and r.get("id") not in seen:
                seen.add(r.get("id"))
                rows.append(r)
    return sorted(rows, key=lambda r: str(r.get("startTime") or ""), reverse=True)


def by_email(email: str, dicts: dict) -> dict | None:
    """The account(s), requester(s) and recent appointments for one email address."""
    accounts = services.client.find_accounts(email, limit=5)
    people = []
    for acc in accounts[:3]:
        found = [r for r in services.client.find_requesters(acc.get("id"), email) if text(r.get("email")).lower() == email]
        if not found:
            # Boostlingo's requester search often misses an email address (5 of 8 real requesters, when tried);
            # the account's user list finds it, and the requester's record is then read by their name and id.
            for u in services.client.find_account_users(acc.get("id"), email):
                if text(u.get("email")).lower() != email:
                    continue
                rec = next((r for r in services.client.find_requesters(acc.get("id"), text(u.get("requiredName")))
                            if r.get("id") == u.get("id")), None)
                found.append(rec or {"id": u.get("id"), "name": u.get("requiredName"), "phoneNumber": u.get("contact")})
        for r in found:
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
    accounts = services.client.find_accounts(term, limit=8)
    rows = services.client.search_appointments(term)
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

    accounts = {a.get("id"): text(a.get("name")) for a in services.client.find_accounts(term, limit=5) if a.get("id")}
    rows = services.client.search_appointments(term)
    for r in rows:
        if same_name(r.get("clientName")) and r.get("companyId"):
            accounts.setdefault(r["companyId"], text(r.get("companyName")))

    def people_in(item):
        acc_id, acc_name = item
        users = {u.get("id"): u for u in services.client.find_account_users(acc_id, term)}
        found = []
        for p in services.client.find_requesters(acc_id, term):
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


@bp.post("/lookup/billing", endpoint="billing")
def lookup_billing():
    """Set a scheduling call's billing to 15 minutes: {"id", "confirm"}. Without confirm nothing is written and the
    answer says what would be. Only an appointment whose subject marks it as a scheduling call is accepted."""
    data = request.get_json(silent=True) or {}
    try:
        appointment_id = int(data.get("id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "No appointment given.", "code": "no_id"}, 400
    try:
        record = services.client.appointment(appointment_id)
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}", "code": "boostlingo"}, 502
    if not is_scheduling_call(record.get("subject")):
        return {"ok": False, "error": "Its subject doesn't mark it as a scheduling call, so its billing is left alone.", "code": "not_scheduling_call"}, 400
    if data.get("confirm") is not True:
        return {"ok": True, "needs_confirm": True,
                "text": f"Set the billing of appointment {text(record.get('accountUniqueId'))} to {SCHEDULING_CALL_MINUTES} minutes in Boostlingo? "
                        f"The account's rate and the rate of each interpreter on it get a {SCHEDULING_CALL_MINUTES}-minute minimum and "
                        f"{SCHEDULING_CALL_MINUTES}-minute rounding; the rates themselves stay as they are."}
    result = short_call_billing(appointment_id)
    if not result["ok"]:
        return {**result, "error": result["said"], "code": "billing"}, 502
    return result


@bp.get("/find", endpoint="find")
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
        dicts = services.client.dictionaries()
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
        services.app.logger.exception("couldn't complete the search")
        log_lookup("find:" + ",".join(emails) if emails else "find:text", "error")
        return home(sender or q, "The search failed. The error is shown in the IRCO tools window.", 500)

    found = sum(len(m["people"]) for m in matches) + len(contacts)
    log_lookup("find:" + ",".join(emails) if emails else "find:text", f"{found} requester(s)")
    return render_template("find.html", sender=sender, name=name, q=q, emails=emails,
                           matches=matches, contacts=contacts, others=others)


# --- Address search ------------------------------------------------------------------------

ADDRESS = re.compile(r"^\s*\d{1,6}[A-Za-z]?\s+(?=[^,]*[A-Za-z]{2})")   # "123 Main St", "4100 SE 82nd Ave" (needs a word)
WINDOW_DAYS = 7                      # Boostlingo refuses longer ranges
_window_cache: dict = {}             # in memory only, for a few minutes; nothing written to disk
_window_lock = threading.Lock()
WINDOW_TTL = 600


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
    rows = services.client.appointments_between(s.astimezone(timezone.utc).isoformat(), e.astimezone(timezone.utc).isoformat())
    with _window_lock:
        _window_cache[start] = (now, rows)
        for k in [k for k, (t, _) in _window_cache.items() if now - t > WINDOW_TTL]:
            _window_cache.pop(k, None)
    return rows


@bp.get("/address", endpoint="address")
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
        dicts = services.client.dictionaries()
        with ThreadPoolExecutor(max_workers=6) as pool:
            batches = list(pool.map(bookings_in_window, windows))
            saved = services.client.find_saved_locations(street)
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
