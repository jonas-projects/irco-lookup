"""HealthTrio (CareOregon's provider portal) eligibility lookups, through a Chrome window you sign in to.

HealthTrio sits behind Cloudflare, which turns away plain HTTP clients (python `requests` gets a 403
challenge) and browsers driven by automation tools. So the app starts your installed Chrome as an
ordinary window, with its own profile in %USERPROFILE%\\.irco-tools\\healthtrio-chrome (kept, so a sign-in
lasts as long as HealthTrio allows) and Chrome's local debugging port switched on. You sign in there
yourself; no password passes through this app. Edge can't be used: IRCO's Edge policy
(RemoteDebuggingAllowed = 0) forbids it.

Only once a signed-in HealthTrio tab is open does the app connect to the window. Each lookup is then a
few plain page requests made from inside that tab (fetch, same origin, so they carry its cookies and its
Cloudflare clearance): HealthTrio's own Eligibility search form, then the chosen plan's detail page. No
clicking. When HealthTrio's session ends, a lookup gets its login page back and the page asks you to
sign in again in that window.

Each lookup does what the Katalon "Extract Codes" script did: search Eligibility by member (Medicaid)
ID as of the appointment date, else by last name and birth date; pick the dental plan for a dental
clinic (else CareOregon Advantage, then Bridge, then any other); and read the member's name, birth
date, member ID and benefit plan, or note there's no eligibility on that date.

One thing it does that the script did not: a search by last name and birth date finds everyone who shares
them (siblings born the same day), so the patient's first name, when the caller gives it, says whose plan
is opened (person_rows), and the answer lists who else was found.
"""

import json
import os
import queue
import re
import unicodedata
import socket
import subprocess
import threading
import urllib.request
from concurrent.futures import Future
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin

import settings
from core.audit import log_lookup
from core.text import first_name_fit, name_tokens

BASE = "https://www.healthtrioconnect.com"
HOME_URL = f"{BASE}/app/index.page"
PROFILE = settings.HEALTHTRIO_PROFILE
CHROME_PATHS = [Path(os.environ.get(v, "")) / "Google/Chrome/Application/chrome.exe"
                for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)]
PORT_FILE = "irco-debug-port"
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

# Runs in the HealthTrio tab: one same-origin GET, returning the page's text
FETCH_JS = """async (url) => {
  const r = await fetch(url, {credentials: 'include'});
  return {status: r.status, url: r.url, text: await r.text()};
}"""


# Reads the session token HealthTrio's own script keeps (ht.getSessionToken), else one from a link
TOKEN_JS = """() => {
  try { if (window.ht && ht.getSessionToken) { const t = ht.getSessionToken(); if (t) return String(t); } } catch (e) {}
  const a = document.querySelector("a[href*='xsesschk=']");
  const m = a && a.getAttribute('href').match(/xsesschk=([^&]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}"""


class HealthTrioError(Exception):
    pass


class NotSignedIn(HealthTrioError):
    pass


# --- reading HealthTrio's pages ---------------------------------------------------------------------

class Page(HTMLParser):
    """The parts of a page the lookups need: forms with their fields, tables (id, class, rows of
    cells with each cell's text and links), and every link."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.tables: list[dict] = []
        self.links: list[tuple[str, str]] = []
        self._tables: list[dict] = []    # open tables, innermost last
        self._cell: dict | None = None
        self._link: list | None = None
        self.text_parts: list[str] = []
        self.feed(html)
        self.text = re.sub(r"\s+", " ", " ".join(self.text_parts))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.forms.append({"name": a.get("name", ""), "action": a.get("action", ""), "fields": []})
        elif tag in ("input", "select", "textarea") and self.forms:
            self.forms[-1]["fields"].append({"tag": tag, "type": (a.get("type") or "").lower(), "name": a.get("name", ""),
                                             "id": a.get("id", ""), "value": a.get("value", ""), "checked": "checked" in a})
        elif tag == "table":
            t = {"id": a.get("id", ""), "class": a.get("class", ""), "rows": []}
            self.tables.append(t)
            self._tables.append(t)
        elif tag == "tr" and self._tables:
            self._tables[-1]["rows"].append([])
        elif tag in ("td", "th") and self._tables and self._tables[-1]["rows"]:
            self._cell = {"text": "", "links": []}
            self._tables[-1]["rows"][-1].append(self._cell)
        elif tag == "a":
            self._link = [a.get("href") or "", ""]

    def handle_endtag(self, tag):
        if tag == "table" and self._tables:
            self._tables.pop()
        elif tag in ("td", "th"):
            self._cell = None
        elif tag == "a" and self._link is not None:
            href, label = self._link[0], re.sub(r"\s+", " ", self._link[1]).strip()
            self.links.append((href, label))
            if self._cell is not None:
                self._cell["links"].append((href, label))
            self._link = None

    def handle_data(self, data):
        self.text_parts.append(data)
        if self._cell is not None:
            self._cell["text"] += data
        if self._link is not None:
            self._link[1] += data

    def table(self, id_: str = "", cls: str = "") -> dict | None:
        return next((t for t in self.tables if (id_ and t["id"] == id_) or (cls and cls in t["class"].split())), None)

    def pairs(self, id_: str) -> dict[str, str]:
        """A details table read as label -> value (label and value cells alternate)."""
        out = {}
        for row in (self.table(id_) or {}).get("rows") or []:
            cells = [re.sub(r"\s+", " ", c["text"]).strip() for c in row]
            for i in range(0, len(cells) - 1, 2):
                if cells[i]:
                    out[cells[i]] = cells[i + 1]
        return out


def us_date(text: str) -> str:
    """HealthTrio's "27 Jul 2013" as 07/27/2013 ("" if it isn't one)."""
    m = re.fullmatch(r"(\d{1,2}) ([A-Za-z]{3})[a-z]* (\d{4})", (text or "").strip())
    if not m or m.group(2).lower() not in MONTHS:
        return ""
    return f"{MONTHS[m.group(2).lower()]:02d}/{int(m.group(1)):02d}/{m.group(3)}"


def name_variants(last_name: str) -> list[str]:
    """The spellings to try for a last name, in order: as given; hyphens and apostrophes as spaces, then dropped;
    without accents; and, for a compound name, each part on its own (the birth date narrows the results).
    "Romero-ortiz" -> ["Romero-ortiz", "Romero ortiz", "Romeroortiz", "Romero", "ortiz"]."""
    given = " ".join((last_name or "").split())
    if not given:
        return []
    plain = unicodedata.normalize("NFKD", given).encode("ascii", "ignore").decode()
    out: list[str] = []
    for v in (given, re.sub(r"[-']", " ", given), re.sub(r"[-']", "", given),
              plain, re.sub(r"[-']", " ", plain), re.sub(r"[-']", "", plain)):
        v = " ".join(v.split())
        if v and v.lower() not in (o.lower() for o in out):
            out.append(v)
    words = re.split(r"[\s'-]+", plain)
    if len(words) > 1:
        for part in (w for w in words if len(w) > 2):   # "de" or "la" alone find nothing useful
            if part.lower() not in (o.lower() for o in out):
                out.append(part)
    return out


def title_name(text: str) -> str:
    return re.sub(r"(^|[\s-])(\w)", lambda m: m.group(1) + m.group(2).upper(), (text or "").strip().lower())


def results(page: Page) -> list[dict]:
    """The search results: each row's patient link and cells (Name, Effective Dates, Birth Date, Member ID, Product)."""
    out = []
    for row in (page.table(cls="eligibilitySearchResults") or {}).get("rows") or []:
        link = next((l for c in row for l in c["links"] if "," in l[1]), None)
        if link:
            out.append({"href": link[0], "name": link[1], "cells": [re.sub(r"\s+", " ", c["text"]).strip() for c in row]})
    return out


def pick(found: list[dict], dental: bool) -> dict | None:
    """The plan to open, as the Katalon script chose it."""
    def has(r, word):
        return word.lower() in (r.get("href") or "").lower()
    if dental:
        return next((r for r in found if has(r, "Dental")), None)
    return (next((r for r in found if has(r, "COA")), None) or next((r for r in found if has(r, "BRG")), None)
            or next((r for r in found if not has(r, "Dental") and not has(r, "COA")), None))


def row_dates(row: dict) -> tuple[date | None, date | None]:
    """The effective dates a search row shows ("07 May 2021 - 31 Oct 2025", the end often missing)."""
    cells = row.get("cells") or []
    found = re.findall(r"\d{1,2} [A-Za-z]{3}[a-z]* \d{4}", cells[1] if len(cells) > 1 else "")

    def d(text):
        try:
            return datetime.strptime(us_date(text), "%m/%d/%Y").date() if us_date(text) else None
        except ValueError:
            return None
    return (d(found[0]) if found else None, d(found[1]) if len(found) > 1 else None)


def covering(found: list[dict], asof: date, dental: bool = False) -> dict | None:
    """Of several plans for one member, the one (dental or not, as asked) whose effective dates include the date:
    an expired row beside a current one must not win. Among several, pick() decides; None when none covers it."""
    rows = []
    for r in found:
        is_dental = "dental" in (r.get("href") or "").lower() or "dental" in " ".join(r.get("cells") or []).lower()
        if is_dental != dental:
            continue
        start, end = row_dates(r)
        if start and start <= asof and (end is None or end >= asof):
            rows.append(r)
    return pick(rows, dental) or (rows[0] if rows else None)


def person_rows(found: list[dict], first_name: str) -> list[dict]:
    """Of the rows a search by last name and birth date found, those of the person a first name means. Such a search
    finds everyone who shares the two (siblings born the same day), with a row for each of their plans, and the
    plan alone must not choose between them. The rows whose first name is the given one letter for letter; failing
    that, the rows it fits loosely (core.text.first_name_fit) when they are all one person's. Otherwise every row,
    as found: nothing here tells them apart, and the answer says who else was found so that the booking is held
    until someone has looked (mchd.name_doubt)."""
    if not (first_name or "").strip():
        return found
    fit = [first_name_fit(first_name, r["name"].partition(",")[2]) for r in found]
    exact = [r for r, f in zip(found, fit) if f == 2]
    loose = [r for r, f in zip(found, fit) if f == 1]
    if exact:
        return exact
    return loose if len({" ".join(name_tokens(r["name"])) for r in loose}) == 1 else found


def other_people(found: list[dict], chosen: dict) -> list[dict]:
    """Who else a search found besides the person of the chosen row, each once: [{"first", "last"}]."""
    out, seen = [], {" ".join(name_tokens(chosen["name"]))}
    for r in found:
        key = " ".join(name_tokens(r["name"]))
        if key not in seen:
            seen.add(key)
            last, _, first = r["name"].partition(",")
            out.append({"first": title_name(first), "last": title_name(last)})
    return out


def tab_signed_in(title: str, url: str) -> bool:
    """Whether a tab, by its address and title, shows a signed-in HealthTrio page: "Health Portals - Home",
    not "... Login", "Just a moment..." or an expired session (/app/login/twofactorauth.page is not yet)."""
    title, url = title or "", url or ""
    return ("healthtrioconnect.com" in url and bool(title) and "Login" not in title and "/login" not in url.lower()
            and "Just a moment" not in title and "sessionExpired" not in url)


def looks_signed_out(page: Page, url: str) -> bool:
    return (any(f["type"] == "password" for form in page.forms for f in form["fields"]) or "sessionExpired" in url
            or "Just a moment" in page.text[:500])


# --- the Chrome window ------------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HealthTrio:
    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._jobs: queue.Queue = queue.Queue()
        self._worker = None
        self._browser = None      # Playwright's connection to the window (in the worker thread only)
        self._browser_port: int | None = None   # the debugging port of the window that connection was made to
        self._token = ""          # HealthTrio's xsesschk, which its links and forms carry
        self._last_ping = 0.0     # when the session was last exercised (ping or lookup), and whether it answered signed in
        self._last_ok: bool | None = None
        self._last_problem = ""   # what the last failed ping said, so the log gets it once and not every few seconds

    def _port(self) -> int | None:
        """The window's debugging port, from the file this app writes into its profile when starting it
        (so it survives an app restart), if Chrome is still answering on it."""
        try:
            port = int((PROFILE / PORT_FILE).read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2):
                return port
        except OSError:
            return None

    def _tabs(self) -> list[dict]:
        port = self._port()
        if not port:
            return []
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as r:
                return [t for t in json.loads(r.read()) if t.get("type") == "page"]
        except (OSError, ValueError):
            return []

    def status(self) -> dict:
        """Whether the window is open, and whether a tab in it is signed in to HealthTrio (judged from
        the tabs' addresses and titles, without connecting to the window)."""
        tabs = self._tabs()
        if not tabs and not self._port():
            return {"open": False, "signed_in": False, "signing_in": False, "error": ""}
        import time
        signed_in = any(tab_signed_in(t.get("title"), t.get("url")) for t in tabs)
        # The tab's title can still say signed in after HealthTrio has ended the session server-side; the last
        # request from inside the tab (a lookup or a keep-alive ping) is the better witness. ping() re-checks.
        session_ended = bool(signed_in and self._last_ok is False)
        return {"open": True, "signed_in": signed_in and not session_ended, "signing_in": not signed_in or session_ended,
                "session_ended": session_ended, "error": "",
                "verified_ago": int(time.time() - self._last_ping) if self._last_ping and self._last_ok else None}

    def ping(self) -> bool:
        """Keep the signed-in session alive: one fetch of HealthTrio's home page from inside the tab, which
        HealthTrio counts as activity. True when the session answered as signed in; False when it has ended
        (the status then says so until you sign in again). Nothing is fetched when no window is open."""
        import time
        s = self.status()
        if not s["open"] or not (s["signed_in"] or s["session_ended"]):
            return False   # no window, or its tab is on the login page: nothing to keep alive yet
        try:
            self._run(self._ping)
            self._last_ok, self._last_ping = True, time.time()
            self._last_problem = ""
            return True
        except NotSignedIn as exc:
            self._last_ok, self._last_ping = False, time.time()
            self._log_problem(str(exc))
            return False
        except Exception as exc:  # noqa: BLE001  (the window went away mid-call, Playwright hiccup): the status says nothing new
            self._last_ping = time.time()
            self._log_problem(type(exc).__name__)   # the name only: a browser error's text can hold an address with the session in it
            return False

    def _log_problem(self, problem: str) -> None:
        """Put why a ping failed in the lookup log, once until it changes or a ping succeeds."""
        if problem == self._last_problem:
            return
        self._last_problem = problem
        try:
            log_lookup("healthtrio", f"check failed: {problem}")
        except OSError:
            pass

    def _ping(self) -> None:
        self._get(self._tab(), HOME_URL)

    def open(self) -> dict:
        """Start the HealthTrio Chrome window, or open HealthTrio in it again if it's running."""
        port = self._port()
        if port:
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{HOME_URL}", method="PUT")
                urllib.request.urlopen(req, timeout=3).close()
            except OSError:
                pass
            return self.status()
        chrome = next((p for p in CHROME_PATHS if p.is_file()), None)
        if not chrome:
            return {"open": False, "signed_in": False, "signing_in": False, "error": "Google Chrome isn't installed on this computer."}
        PROFILE.mkdir(parents=True, exist_ok=True)
        port = _free_port()
        (PROFILE / PORT_FILE).write_text(str(port))   # Chrome only writes its own DevToolsActivePort for port 0
        args = [str(chrome), f"--user-data-dir={PROFILE}", f"--remote-debugging-port={port}",
                "--remote-allow-origins=http://127.0.0.1", "--no-first-run", "--no-default-browser-check", "--new-window", HOME_URL]
        # Its own process, not the app's child: the window (and your sign-in) outlives an app restart.
        detached = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          creationflags=detached | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
        except OSError:   # the app runs in a job that doesn't allow breaking away
            self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=detached)
        return {"open": True, "signed_in": False, "signing_in": True, "error": ""}

    # --- lookups, from inside the signed-in tab (one worker thread: Playwright's calls stay on it) ---

    def _run(self, fn, *args):
        if not self._worker or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="healthtrio", daemon=True)
            self._worker.start()
        fut: Future = Future()
        self._jobs.put((fut, fn, args))
        return fut.result(timeout=180)

    def _loop(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            self._pw = pw
            while True:
                fut, fn, args = self._jobs.get()
                try:
                    fut.set_result(fn(*args))
                except Exception as exc:  # noqa: BLE001  (handed back to the caller)
                    fut.set_exception(exc)

    def _tab(self):
        """The window's signed-in HealthTrio tab (connecting to the window the first time). The window can
        hold several HealthTrio tabs (each "Sign in to HealthTrio" opens one), some left on the Login page;
        the one chosen is a signed-in one, by the same rule the header's status uses, else the first."""
        port = self._port()
        if not port:
            self._browser = None
            raise NotSignedIn("Open HealthTrio (Sign in to HealthTrio) and sign in, then check coverage again.")
        # Playwright learns that tabs or the window have closed only while one of its calls runs. Between lookups its
        # list of tabs, and is_connected(), are what they were: a window opened since has another port, and a list
        # without a HealthTrio tab may be an old one. Connect again in both cases, or a new sign-in is never seen.
        pages = []
        if self._browser is not None and self._browser_port == port and self._browser.is_connected():
            pages = self._healthtrio_pages()
        if not pages:
            self._connect(port)
            pages = self._healthtrio_pages()
        if not pages:
            raise NotSignedIn("The HealthTrio window has no HealthTrio tab open; sign in there again.")
        return next((p for p in pages if tab_signed_in(p.title(), p.url)), pages[0])

    def _connect(self, port: int) -> None:
        self._browser, self._token = None, ""   # the token belonged to the session seen through the old connection
        self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        self._browser_port = port

    def _healthtrio_pages(self) -> list:
        return [p for c in self._browser.contexts for p in c.pages if "healthtrioconnect.com" in p.url]

    def _get(self, tab, url: str, params=None) -> Page:
        full = urljoin(BASE, url) + (("&" if "?" in url else "?") + urlencode(params) if params else "")
        got = tab.evaluate(FETCH_JS, full)
        page = Page(got.get("text") or "")
        m = re.search(r"xsesschk=([0-9a-f]{20,}[^&\"']*)", got.get("url") or "")
        if m:
            self._token = m.group(1)
        if got.get("status") != 200 or looks_signed_out(page, got.get("url") or ""):
            self._token = ""
            import time
            self._last_ok, self._last_ping = False, time.time()
            raise NotSignedIn("HealthTrio wants you to sign in again (in its Chrome window), then check coverage again.")
        import time
        self._last_ok, self._last_ping = True, time.time()
        return page

    def _search_form(self, tab) -> tuple[Page, dict]:
        if not self._token:   # HealthTrio's script in the tab adds it to links and forms
            self._token = tab.evaluate(TOKEN_JS) or ""
            if not self._token:
                self._get(tab, "/app/index.page")   # raises NotSignedIn if the session has ended
                raise NotSignedIn("Couldn't find HealthTrio's session in its window; open its Home page there, then try again.")
        page = self._get(tab, "/elg/elgbar.cfm", {"cnid": 29, "showPidBar": "false", "xsesschk": self._token})
        form = next((f for f in page.forms if f["name"] == "elg_bar"), None)
        if not form:
            raise HealthTrioError("HealthTrio's Eligibility search form has changed; tell IRCO lookup's maintainer.")
        return page, form

    def _search(self, tab, by_id: bool, entry: str, asof: date, dob: date | None) -> list[dict]:
        """Fill in and send HealthTrio's own Eligibility search form."""
        _, form = self._search_form(tab)
        params = []
        for f in form["fields"]:
            if not f["name"] or f["type"] in ("reset", "button"):
                continue
            if f["type"] == "radio":
                if f["name"] == "patient_entry_type":
                    if f["id"] == ("memberIDRadioInput" if by_id else "lastnameRadioInput"):
                        params.append((f["name"], f["value"]))
                elif f["checked"]:
                    params.append((f["name"], f["value"]))
                continue
            value = {"patient_entry": entry, "asof": f"{asof:%m/%d/%Y}",
                     "dob": f"{dob:%m/%d/%Y}" if dob and not by_id else ""}.get(f["name"], f["value"])
            params.append((f["name"], value))
        return results(self._get(tab, form["action"] or "/elg/elg_multi.cfm", params))

    def check_member(self, member_id: str, asof: date) -> dict:
        """One member ID, for a list check: what HealthTrio's search row shows (name, effective dates, birth date,
        member ID, product) plus the benefit plan from the plan page when there is coverage. status: active |
        expired | not found. Raises NotSignedIn when HealthTrio wants a sign-in."""
        return self._run(self._check_member, member_id, asof)

    def _check_member(self, member_id: str, asof: date) -> dict:
        tab = self._tab()
        out = {"member_id": member_id, "row_member_id": "", "status": "not found", "name": "", "first": "", "last": "", "dob": "", "start": "", "end": "",
               "product": "", "plan": "", "others": []}
        if not re.fullmatch(r"[A-Za-z0-9]{6,12}", member_id or ""):
            return {**out, "status": "invalid"}
        found = self._search(tab, True, member_id, asof, None)
        if not found:
            return out
        chosen = covering(found, asof) or pick(found, False) or found[0]
        cells = chosen.get("cells") or []
        last, _, first = chosen["name"].partition(",")
        dates = re.findall(r"\d{1,2} [A-Za-z]{3}[a-z]* \d{4}", cells[1] if len(cells) > 1 else "")
        out.update({"name": f"{title_name(first)} {title_name(last)}".strip(), "first": title_name(first), "last": title_name(last),
                    "start": us_date(dates[0]) if dates else "", "end": us_date(dates[1]) if len(dates) > 1 else "",
                    "dob": us_date(cells[2]) if len(cells) > 2 else "", "member_id": (cells[3] if len(cells) > 3 else "") or member_id,
                    "row_member_id": cells[3] if len(cells) > 3 else "",   # as the search row writes it, plan suffix and all (EN701G1H_BRG)
                    "product": cells[4] if len(cells) > 4 else "",
                    "others": [r.get("cells", [""])[-1] for r in found if r is not chosen and r.get("cells")]})
        href = chosen["href"]
        if "xsesschk=" not in href and self._token:
            href += ("&" if "?" in href else "?") + f"xsesschk={self._token}"
        page = self._get(tab, href)
        if "No Eligibility Found" in page.text:
            return {**out, "status": "expired"}
        member, plan = page.pairs("memberInformationTable"), page.pairs("benefitPlanInformationTable")
        if not member:
            raise HealthTrioError("HealthTrio's eligibility page has changed; tell IRCO lookup's maintainer.")
        return {**out, "status": "active", "dob": us_date(member.get("Birth Date", "")) or out["dob"],
                "member_id": member.get("Member ID", "") or out["member_id"], "plan": plan.get("Benefit Plan", ""),
                "product": plan.get("Product", "") or out["product"], "start": us_date(plan.get("Start Date", "")) or out["start"],
                "end": us_date(plan.get("End Date", "")) or out["end"]}

    def lookup(self, member_id: str, asof: date, last_name: str = "", dob: date | None = None, dental: bool = False,
               first_name: str = "") -> dict:
        """Coverage as of a date: {status: active | expired | not found, how, first, last, dob, member_id,
        plan, product, start, end}. A search by last name and birth date finds everyone who shares them: with
        `first_name` the person of that name is taken (person_rows), and "others" lists who else was found.
        Raises NotSignedIn when HealthTrio wants a sign-in."""
        return self._run(self._lookup, member_id, asof, last_name, dob, dental, first_name)

    def _lookup(self, member_id: str, asof: date, last_name: str, dob: date | None, dental: bool, first_name: str = "") -> dict:
        tab = self._tab()
        how, chosen = "", None
        others: list[dict] = []
        def choose(found):   # the plan whose dates cover the day first; else as the Katalon script chose
            return covering(found, asof, dental) or pick(found, dental)
        if member_id and re.fullmatch(r"[A-Za-z0-9]{6,12}", member_id):
            chosen, how = choose(self._search(tab, True, member_id, asof, None)), "member ID"
        tried: list[str] = []
        if not chosen and last_name and dob:
            for variant in name_variants(last_name):   # as typed, then the spellings HealthTrio may hold instead
                tried.append(variant)
                everyone = self._search(tab, False, variant, asof, dob)
                chosen = choose(person_rows(everyone, first_name))      # the person first, then their plan
                if chosen:
                    how = "last name and birth date" + (f" (as {variant!r})" if variant != last_name.strip() else "")
                    others = other_people(everyone, chosen)
                    break
        if not chosen:
            return {"status": "not found", "how": "member ID" + (f", then birth date with the last name as {', '.join(repr(t) for t in tried)}" if tried else "")}
        last, _, first = chosen["name"].partition(",")
        href = chosen["href"]
        if "xsesschk=" not in href and self._token:
            href += ("&" if "?" in href else "?") + f"xsesschk={self._token}"
        page = self._get(tab, href)
        base = {"how": how, "first": title_name(first), "last": title_name(last), **({"others": others} if others else {})}
        if "No Eligibility Found" in page.text:
            return {**base, "status": "expired"}
        member, plan = page.pairs("memberInformationTable"), page.pairs("benefitPlanInformationTable")
        if not member:
            raise HealthTrioError("HealthTrio's eligibility page has changed; tell IRCO lookup's maintainer.")
        return {**base, "status": "active", "dob": us_date(member.get("Birth Date", "")),
                "member_id": member.get("Member ID", ""), "plan": plan.get("Benefit Plan", ""),
                "product": plan.get("Product", ""), "start": us_date(plan.get("Start Date", "")),
                "end": us_date(plan.get("End Date", ""))}
