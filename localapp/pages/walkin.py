"""Walk-in forms: sheets for visits an interpreter worked without a booking, entered afterwards.

The scheduler adds the sheets (photos or PDFs), enters what each one says into boxes that follow the sheet's own lines
(lists to pick from and date pickers, which also take what is typed), has coverage on the day of the visit looked up in
HealthTrio, and creates the ready ones. Creating is five steps in
Boostlingo (appointments/walkins.py), each read back before the next. The rules are walkin.py's; nothing here decides
what is booked.

A sheet's file and boxes are kept in the work folder until its appointment is finished (see appointments/walkins.py).
This page reads no sheet by itself: a copy with a reader (walkin_readers) offers a button that fills the boxes.
"""

import time
from datetime import datetime

from flask import Blueprint, Response, render_template, request, url_for
from werkzeug.datastructures import MultiDict

from appointments import walkins
from appointments.duplicates import same_day_bookings
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.text import plural, text
from core.timefmt import DAY_TZ, clock, day_label
import healthtrio
import interpreter_names
import languages as booked_languages
import mchd
import newform
import services
import settings
import walkin
import walkin_readers

bp = Blueprint("walkin", __name__)

BOXES = ("interpreter", "language", "date", "start", "end", "clinic", "last", "first", "dob", "mrn", "medicaid", "provider")
TICKS = ("signed", "simultaneous")
CHOICES = {"same_day": ("create", "skip"), "coverage_override": ("COA", "MCHD"), "swap": ("1",)}
PICKS = ("interpreter_id", "language_id")           # the id of what was taken from a box's list
COVERAGE_BOXES = ("date", "last", "first", "dob", "medicaid", "clinic", "swap")     # a change to one of these makes HealthTrio's answer stale
ACCOUNTS = {"COA": "CareOregon Networks", "MCHD": "Multco Health Division"}
SERVICE_NAMES = {mchd.SERVICE_MEDICAL: "Medical", mchd.SERVICE_PLAIN: "Medical (non-certified)", mchd.SERVICE_MCHD: "Multco Priority"}
MAX_ADD_BYTES = 80 * 1024 * 1024
# What the two time boxes offer: every minute of the day as ("16:32", "4:32 PM", "4 PM"), the day starting when a
# clinic's does
TIMES = [(f"{h:02d}:{m:02d}", clock(datetime(2000, 1, 1, h, m)), f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}")
         for h, m in (divmod((n + walkin.OPENS * 60) % (24 * 60), 60) for n in range(24 * 60))]
MOST_BOOKED = 20     # languages listed first in the Language box


# --- One sheet, planned -------------------------------------------------------------------------------------------

def _languages() -> dict[int, str]:
    return {i["id"]: text(i.get("name")) for i in services.client.dictionaries().get("languages") or [] if i.get("id") and i.get("enabled", True)}


_offered_languages: dict = {}       # what the Language box offers, worked out once for Boostlingo's list as it is


def _language_options() -> list[dict]:
    """What the Language box offers: every language Boostlingo has, as [{"id", "name", "entry", "find", "note",
    "group", "interpreters"}]. `name` is what goes into the box: IRCO's own name where the rules turn it into that
    entry ("Cantonese" for Chinese (Cantonese)), else the start of Boostlingo's ("Spanish" for "Spanish - español").
    Boostlingo lists some languages more than once, so two entries can share a name: a pick is kept by its id
    (language_id) and booked as exactly that entry. `interpreters` is how many worked in the entry over the last year
    (languages.json; None for an entry it does not know), which is what tells the entry in use from its namesakes.
    `find` is the other ways it is found: Boostlingo's entry, and the names the rules read as it ("haitiancreole" for
    French Creole). The most booked come first, then all by name."""
    known = _languages()
    key = hash(frozenset(known.items()))
    if _offered_languages.get("key") != key:
        counted = {item.get("id"): item for item in booked_languages.load().get("languages", [])}
        by_rule = lambda name: mchd.language_id(mchd.language_name(name), known)       # noqa: E731  (what a typed name is booked as)
        rows: list[tuple[str, int, bool]] = []      # (name, entry, whether the rules turn the name into the entry)
        for name in sorted(mchd.IRCO_LANGUAGES):
            found = by_rule(name)
            if found:
                rows.append((name, found, True))
        covered = {language for _, language, _ in rows}
        for language, entry in known.items():
            if language not in covered:
                short = entry.split(" - ")[0].strip() or entry
                rows.append((short, language, by_rule(short) == language))
        worked = lambda language: (counted.get(language) or {}).get("interpreters") or 0     # noqa: E731
        times = lambda language: (counted.get(language) or {}).get("appointments") or 0      # noqa: E731

        def option(row: tuple[str, int, bool], group: str) -> dict:
            name, language, ruled = row
            entry = known[language]
            return {"id": language, "name": name, "entry": entry, "group": group,
                    "find": "|".join([entry, *(k for k, v in mchd.LANGUAGE_NAMES.items() if ruled and v == name)]),
                    "note": "" if entry.lower().startswith(name.lower()) else f"{entry} in Boostlingo",
                    "interpreters": worked(language) if language in counted else None}
        top, seen = [], set()
        for row in sorted((r for r in rows if times(r[1])), key=lambda r: (-times(r[1]), r[0])):
            if row[1] not in seen and len(top) < MOST_BOOKED:
                top.append(row)
                seen.add(row[1])
        everyone = sorted(rows, key=lambda r: (r[0].casefold(), -worked(r[1])))        # among namesakes, the one in use first
        _offered_languages.update(key=key, options=[option(r, "Most booked") for r in top]
                                  + [option(r, "All languages" if top else "") for r in everyone])
    return _offered_languages["options"]


def _picked_language(form: dict) -> dict | None:
    """The entry taken from the Language box's list, for as long as the box still says its name (typed over, the
    box is read by the rules again): one of _language_options(), or None."""
    chosen, typed = str(form.get("language_id") or ""), mchd.clean(form.get("language")).casefold()
    if not chosen.isdigit() or not typed:
        return None
    return next((o for o in _language_options() if o["id"] == int(chosen) and o["name"].casefold() == typed), None)


def _speaks(form: dict) -> tuple[str, set[int]]:
    """The sheet's language by name (the picked entry's, else as IRCO names it), and the ids of the interpreters
    Boostlingo lists for it."""
    picked = _picked_language(form)
    name = picked["name"] if picked else mchd.language_name(mchd.clean(form.get("language")))
    language = picked["id"] if picked else mchd.language_id(name, _languages())
    return name, ({p["id"] for p in services.client.interpreters(language)} if language else set())


def _people(form: dict) -> dict:
    """What the Interpreter box offers: {"language", "people": [{"id", "name", "speaks"}]}, those Boostlingo lists for
    the sheet's language first. Placeholder accounts are left out; a name typed for one still finds it."""
    language, speaks = _speaks(form)
    people = [{"id": p["id"], "name": p["name"], "speaks": p["id"] in speaks}
              for p in services.client.interpreters() if not interpreter_names.is_placeholder(p["name"], p["id"])]
    people.sort(key=lambda p: (not p["speaks"], p["name"].casefold()))
    return {"language": language if speaks else "", "people": people}


def _dates(form: dict) -> dict:
    """The sheet's two dates as a date picker takes them (2026-12-15); "" for one that is missing or cannot be read."""
    today = datetime.now(DAY_TZ).date()
    day, born = walkin.parse_day(form.get("date"), today), walkin.parse_birth(form.get("dob"), today)
    return {"date": day.isoformat() if day else "", "dob": born.isoformat() if born else ""}


def _coverage_key(form: dict) -> str:
    return "|".join(mchd.clean(form.get(k)).lower() for k in COVERAGE_BOXES)


def _interpreter(form: dict) -> dict:
    """Who the typed interpreter is in Boostlingo: {"id", "name", "options"}. One clear fit is taken; among several,
    the one the scheduler picked (interpreter_id); otherwise the options are there to pick from."""
    typed = mchd.clean(form.get("interpreter"))
    if not typed:
        return {}
    got = interpreter_names.match(typed, services.client.interpreters(), speaks=_speaks(form)[1])
    if not got:
        return {}
    options = got[0]["options"][:6]
    chosen = str(form.get("interpreter_id") or "")
    picked = int(chosen) if chosen.isdigit() and any(o["id"] == int(chosen) for o in options) else got[0]["picked"]
    return {"id": picked, "name": next((o["name"] for o in options if o["id"] == picked), ""), "options": options}


def _same_day(s: dict, b: dict) -> list[dict]:
    """The patient's other bookings on the day of the visit, read once for a day and a name and then kept with the
    sheet (in memory here; the caller saves the sheet when it may)."""
    key = f"{b['date']}|{b['first']}|{b['last']}".lower()
    kept = s.get("same_day") or {}
    if not (b["date"] and b["first"] and b["last"]):
        return []
    if kept.get("key") != key:
        day = datetime.strptime(b["date"], "%m/%d/%Y").date() if b["date"][:2].isdigit() and len(b["date"]) == 10 else None
        if not day:
            return []
        kept = {"key": key, "rows": same_day_bookings(day, DAY_TZ, b["first"], b["last"])}
        s["same_day"] = kept
    mine = (s.get("job") or {}).get("id")
    return [r for r in kept.get("rows") or [] if r.get("id") != mine]


def _plan(s: dict) -> dict:
    """The sheet as it would be booked: walkin.plan() on its boxes, with the interpreter matched, Boostlingo's ids
    looked up and the day's other bookings of the patient. Reads Boostlingo; writes nothing."""
    form = dict(s.get("form") or {})
    who = _interpreter(form)
    form["interpreter_id"] = who.get("id") or ""
    fresh = s.get("coverage_key") == _coverage_key(form)
    form["coverage"] = s.get("coverage") if fresh else None
    b = walkin.plan(form, newform.SCHEDULER_INITIALS)
    picked = _picked_language(form)     # an entry taken from the list is booked as itself, whatever the rules make of its name
    if b["query"]:
        query, more = mchd.resolve_ids(b["query"], _languages(), mchd.clinic_place(b["query"].get("address", "")), mchd.form_options(b["query"]["account"]))
        if picked:
            query["lang_to"] = picked["id"]
            more = [m for m in more if not m.startswith("Boostlingo has no language matching")]
        b["query"], b["problems"] = query, b["problems"] + more
    booked = picked["id"] if picked else (b["query"] or {}).get("lang_to") or mchd.language_id(b["language"], _languages())
    if picked:
        b["language"] = picked["name"]
    b["language_id"] = picked["id"] if picked else ""
    b["language_entry"] = next((o for o in _language_options() if o["id"] == booked), None)
    b["who"] = who
    b["coverage"] = form["coverage"] or {}
    b["same_day"] = _same_day(s, b)
    choice = form.get("same_day") if form.get("same_day") in CHOICES["same_day"] else ""
    if b["same_day"] and not choice:
        b["problems"].append("This patient has another booking that day: say below whether this sheet is a second visit")
    b["same_day_choice"] = choice
    b["skip"] = bool(b["same_day"]) and choice == "skip"
    b["account_name"] = ACCOUNTS.get(b["kind"], "")
    b["service_name"] = SERVICE_NAMES.get(b["service_type"], "")
    b["fallback_name"] = SERVICE_NAMES.get(b["service_fallback"], "") if b["service_fallback"] else ""
    # HealthTrio is asked for the dental plan at a dental clinic and the medical one elsewhere, so not before the
    # clinic is settled: with two that fit (a medical and a dental one at one address) it would be a guess
    b["can_check"] = bool(b["date"] and b["clinic"] and (mchd.clean(form.get("medicaid")) or (b["last"] and b["dob"])))
    b["file_name"] = (f"{b['prefix']}_{datetime.fromisoformat(b['start_at']):%m.%d.%Y_%H.%M}&(number){s.get('ending', '')}"
                      if b["prefix"] and b["start_at"] else "")
    b["read"] = _read_back(b, who)
    return b


def _read_back(b: dict, who: dict) -> dict:
    """How each loosely typed box was understood, to show under it."""
    day = datetime.strptime(b["date"], "%m/%d/%Y").date() if len(b["date"]) == 10 and b["date"][:2].isdigit() else None
    several = len(who.get("options") or []) > 1 and not who.get("id")
    return {"date": f"{day:%a, %b} {day.day}, {day.year}" if day else "", "start": b["start"], "end": b["visit_end"], "dob": b["dob"],
            "clinic": b["clinic_name"], "language": _booked_as(b["language_entry"]) or b["language"],
            "interpreter": f"{who['name']} in Boostlingo" if who.get("name") else ("Several fit: pick one below" if several else
                                                                                  "Nobody in Boostlingo fits that name" if b["interpreter"] else "")}


def _booked_as(entry: dict | None) -> str:
    """Under the Language box: the entry in Boostlingo it is booked as, and how many interpreters worked in it."""
    if not entry:
        return ""
    worked = "" if entry["interpreters"] is None else f" · {plural(entry['interpreters'], 'interpreter')} in the last year"
    return f"{entry['entry']} in Boostlingo{worked}"


def _state(s: dict, b: dict | None) -> dict:
    """What the list of sheets says of one: {"state", "label", "what"}."""
    job = s.get("job") or {}
    what = job.get("label") or (_what(b) if b else (s.get("summary") or {}).get("what", ""))
    if job.get("finished"):
        return {"state": "done", "label": "Finished: its file is still here, remove it", "what": what}
    if job.get("stopped"):
        return {"state": "stopped", "label": f"Stopped at {walkins.STEP_NAMES[job['stopped']['step']]}", "what": what}
    number = job.get("number") or walkins.created_as(s["id"]).get("number")
    if number:
        return {"state": "running", "label": f"Created as {number}, not finished", "what": what}
    if not b or not any(mchd.clean(v) for v in (s.get("form") or {}).values()):
        return {"state": "todo", "label": "To fill in", "what": "Nothing typed yet"}
    if b["skip"]:
        return {"state": "skip", "label": "Skipped: the same visit is already in Boostlingo", "what": _what(b)}
    if b["problems"]:
        return {"state": "held", "label": f"Held: {b['problems'][0].split(':')[0]}", "what": _what(b)}
    return {"state": "ready", "label": "Ready", "what": _what(b)}


def _listed() -> list[dict]:
    """The sheets as the list shows them. What the list says of a sheet is kept with it; a sheet whose appointment is
    written down but is missing from its own file (the file could not be saved then) says so all the same."""
    listed = walkins.sheets()
    for s in listed:
        if not (s.get("job") or {}).get("number") and walkins.created_as(s["id"]):
            s["summary"] = _state(s, None)
    return listed


def _what(b: dict) -> str:
    day = datetime.strptime(b["date"], "%m/%d/%Y").date() if len(b["date"]) == 10 and b["date"][:2].isdigit() else None
    return " · ".join(p for p in (day_label(day) if day else b["date"], b["start"], b["clinic_name"], b["language"]) if p)


def _sentence(b: dict) -> str:
    """What creating this sheet writes to Boostlingo, in one line."""
    day = datetime.strptime(b["date"], "%m/%d/%Y").date()
    type_part = b["service_name"] + (f", or {b['fallback_name']} if {b['who']['name']} is not listed under it" if b["fallback_name"] else "")
    return (f"{b['account_name']} · {day_label(day)} · {b['start']} – {b['end']} · {b['language']} · {type_part} · {b['who']['name']} put on it · "
            f"marked Completed · signature file {b['file_name']} · tag {walkins.TAG}")


def _remember(s: dict, b: dict) -> None:
    s["summary"] = _state(s, b)
    walkins.save_sheet(s)


def _answer(s: dict, b: dict, people: bool = False) -> dict:
    """What the page's script gets after a change: the parts of the page that follow the boxes, drawn by the server.
    `dates` is what the two date pickers show for the dates as kept. With `people`, the Interpreter box's list is
    drawn again too (the sheet's language changed, and with it who is listed first)."""
    form = s.get("form") or {}
    html = {"plan": render_template("fragments/walkin_plan.html", s=s, b=b, form=form),
            "queue": render_template("fragments/walkin_queue.html", sheets=_listed(), kept=walkins.kept_lines(), current=s["id"])}
    if people:
        html["interpreters"] = render_template("fragments/walkin_interpreters.html", people=_people(form))
    return {"ok": True, "sheet": s["id"], "state": s["summary"]["state"], "read": b["read"], "dates": _dates(form), "html": html}


def _sheet_asked() -> tuple[dict | None, dict]:
    data = request.get_json(silent=True) or {}
    try:
        return walkins.sheet(str(data.get("sheet") or "")), data
    except walkins.SheetError:
        return None, data


NO_SHEET = ({"ok": False, "error": "That sheet is no longer here. Reload the page.", "code": "sheet"}, 404)
CREATED = ({"ok": False, "error": "Its appointment is already created: finish it with Continue.", "code": "created"}, 409)


def _created(s: dict) -> bool:
    """Whether the sheet's appointment exists: by its job, or by the line written down when it was created."""
    return bool((s.get("job") or {}).get("number") or (s.get("job") or {}).get("unsure") or walkins.created_as(s["id"]))


# --- The page -----------------------------------------------------------------------------------------------------

@bp.get("/walkin", endpoint="page")
def page():
    sheets = _listed()
    wanted = request.args.get("sheet", "")
    current = next((s for s in sheets if s["id"] == wanted), None) or next(iter(sheets), None)
    plan, error = None, ""
    form = (current or {}).get("form") or {}
    languages, people = [], {"language": "", "people": []}
    if current:
        try:
            plan = _plan(current)       # nothing is saved on a GET: what was read is kept with the sheet at its next change
            languages, people = _language_options(), _people(form)
        except BoostlingoError as exc:  # the boxes still take what is typed; their lists from Boostlingo are empty
            error = str(exc)
    return render_template("walkin.html", sheets=sheets, kept=walkins.kept_lines(), s=current, b=plan, form=form,
                           error=error, readers=walkin_readers.available(), clinics=sorted(mchd.CLINICS.values(), key=lambda c: c.name),
                           languages=languages, people=people, times=TIMES, dates=_dates(form),
                           today=datetime.now(DAY_TZ).date().isoformat(), initials=newform.SCHEDULER_INITIALS)


@bp.get("/walkin/picture/<sheet_id>", endpoint="picture")
def picture(sheet_id: str):
    try:
        data = walkins.sheet_picture(sheet_id)
    except walkins.SheetError:
        data = b""
    return Response(data, mimetype="image/jpeg") if data else ("", 404)


@bp.post("/walkin/add", endpoint="add")
def add():
    """Keep the files that were added as sheets (a PDF's pages one by one). Nothing is read from them."""
    if (request.content_length or 0) > MAX_ADD_BYTES:
        return {"ok": False, "error": "That's more than 80 MB; add fewer sheets at a time.", "code": "size"}, 413
    files = [(f.filename or "sheet", f.read()) for f in request.files.getlist("files") if f]
    files = [(name, data) for name, data in files if data]
    if not files:
        return {"ok": False, "error": "No image or PDF came through.", "code": "empty"}, 400
    added, problems = [], []
    for name, data in files:
        try:
            added += walkins.add_sheets(name, data)
        except walkins.SheetError as exc:
            problems.append(str(exc))
    if not added:
        return {"ok": False, "error": " ".join(problems), "code": "file"}, 422
    for s in added:
        s["summary"] = _state(s, None)
        walkins.save_sheet(s)
    log_lookup("walk-in:add", f"{plural(len(added), 'sheet')}")
    return {"ok": True, "added": len(added), "open": url_for("walkin.page", sheet=added[0]["id"]), "problems": problems}


@bp.post("/walkin/boxes", endpoint="boxes")
def boxes():
    """Keep what the boxes say and plan the sheet again."""
    s, data = _sheet_asked()
    if not s:
        return NO_SHEET
    if _created(s):
        return CREATED
    sent = data.get("form") if isinstance(data.get("form"), dict) else {}
    form = dict(s.get("form") or {})
    language = (mchd.clean(form.get("language")).lower(), (_picked_language(form) or {}).get("id"))
    for box in BOXES:
        if box in sent:
            form[box] = str(sent[box] or "").strip()[:200]
    for tick in TICKS:
        if tick in sent:
            form[tick] = bool(sent[tick])
    for name, allowed in CHOICES.items():
        if name in sent:
            form[name] = sent[name] if sent[name] in allowed else ""
    for pick in PICKS:
        if pick in sent:
            form[pick] = str(sent[pick] or "") if str(sent[pick] or "").isdigit() else ""
    changed = {}
    if sent.get("clinic_pick") in mchd.CLINICS:      # one of two clinics at an address, picked below the box
        form["clinic"] = changed["clinic"] = sent["clinic_pick"]
    if "," in form.get("last", "") and not form.get("first"):       # a sticker's "Last, First" typed into the last-name box
        form["last"], form["first"] = (part.strip() for part in form["last"].split(",", 1))
        changed.update(last=form["last"], first=form["first"])
    s["form"] = form
    try:
        b = _plan(s)
    except BoostlingoError as exc:
        walkins.save_sheet(s)
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502
    _remember(s, b)
    return {**_answer(s, b, people=(mchd.clean(form.get("language")).lower(), b["language_id"] or None) != language), "set": changed}


@bp.post("/walkin/coverage", endpoint="coverage")
def coverage():
    """Ask HealthTrio about the patient on the day of the visit, keep the answer with the sheet and plan it again."""
    s, _ = _sheet_asked()
    if not s:
        return NO_SHEET
    if _created(s):
        return CREATED
    form = s.get("form") or {}
    day = walkin.parse_day(form.get("date"), datetime.now(DAY_TZ).date())
    if not day:
        return {"ok": False, "error": "The sheet has no date yet.", "code": "details"}, 400
    last = mchd.clean(form.get("first") if form.get("swap") else form.get("last"))
    given = mchd.clean(form.get("last") if form.get("swap") else form.get("first"))    # tells one of that last name and birth date from another
    fits = walkin.clinic_candidates(mchd.clean(form.get("clinic")))
    if len(fits) != 1:      # the clinic says which plan to ask for, dental or medical (as in the MCHD batch): never guessed
        return {"ok": False, "error": "Settle the clinic first: it says whether the dental or the medical plan is looked up.", "code": "details"}, 400
    try:
        cov = services.healthtrio.lookup(mchd.clean(form.get("medicaid")).replace(" ", "").upper(), day, last,
                                         walkin.parse_birth(form.get("dob"), datetime.now(DAY_TZ).date()), fits[0].dental, first_name=given)
    except healthtrio.NotSignedIn as exc:
        return {"ok": False, "error": str(exc), "code": "sign_in"}, 409
    except healthtrio.HealthTrioError as exc:
        return {"ok": False, "error": str(exc), "code": "healthtrio"}, 502
    except Exception as exc:  # noqa: BLE001  (a page that didn't look as expected)
        log_lookup("healthtrio", f"{type(exc).__name__}")
        return {"ok": False, "error": f"HealthTrio lookup failed ({type(exc).__name__}).", "code": "healthtrio"}, 502
    s["coverage"], s["coverage_key"] = cov, _coverage_key(form)
    try:
        b = _plan(s)
    except BoostlingoError as exc:
        walkins.save_sheet(s)
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502
    _remember(s, b)
    return _answer(s, b)


# --- Creating: the confirm step, then each sheet's five steps -----------------------------------------------------------

def _ready() -> tuple[list[tuple[dict, dict]], list[dict]]:
    """The sheets that can be created now, each with its plan, and the others with why not."""
    ready, waiting = [], []
    for s in walkins.sheets():
        if _created(s):
            continue                      # already created (or maybe): Continue finishes it, never Create
        b = _plan(s)
        state = _state(s, b)
        if state["state"] == "ready":
            ready.append((s, b))
        else:
            waiting.append({"name": s["name"], "label": state["label"]})
    return ready, waiting


def _job(s: dict, b: dict) -> tuple[dict | None, str]:
    """The job for a planned sheet, built through the New appointment form's own build; or why it can't be."""
    ctx = newform.build(services.client, services.places, MultiDict(list(b["query"].items())))
    if ctx.get("pick") or ctx.get("missing") or len(ctx.get("payloads") or []) != 1:
        return None, "Still missing: " + ", ".join(ctx.get("missing") or ["the account"])
    return walkins.new_job(ctx["payloads"][0], _what(b), b["kind"], b["start_at"], b["interpreter_id"], b["who"]["name"],
                           original=s["name"] if s["name"].lower().endswith(s.get("ending", "")) else f"sheet{s.get('ending', '')}",
                           service_name=b["service_name"], fallback_name=b["fallback_name"]), ""


def _run(s: dict) -> dict:
    """Do the sheet's remaining steps and keep where it got to. As soon as its appointment has a number, that is
    written down in a file that is only added to (walkins.note_created), so the sheet can never be created a second
    time, whatever happens to its own file. A finished sheet leaves the work folder."""
    job = s["job"]

    def keep(j: dict) -> None:
        s["job"] = j
        if j.get("number") and not s.get("noted"):
            walkins.note_created(s["id"], j)
            s["noted"] = True
        walkins.save_sheet(s)

    trouble = ""
    try:
        walkins.run(job, walkins.sheet_file(s["id"]), s.get("type", ""), save=keep)
    except OSError as exc:      # this computer could not keep the sheet's progress: nothing more is done in Boostlingo
        trouble = (f"This computer could not record where the sheet got to ({type(exc).__name__}), so it stopped"
                   + (f" after creating {job['number']}" if job.get("number") else "") + ". Press Continue.")
        job["stopped"] = {"step": next((step for step in walkins.STEPS if step not in job["done"]), walkins.STEPS[-1]), "error": trouble}
        time.sleep(0.5)
    result = {"name": s["name"], "label": job["label"], "number": job.get("number", ""), "date": job.get("date", ""), "done": job["done"],
              "said": job["said"], "stopped": job.get("stopped"), "finished": bool(job.get("finished")), "dry": bool(job.get("dry")),
              "url": job.get("boostlingo_url", ""), "sheet": s["id"], "file": job.get("file", ""), "unsure": bool(job.get("unsure")), "left": ""}
    try:
        if job.get("finished"):
            s["summary"] = _state(s, None)
            walkins.save_sheet(s)             # should its folder not go, the list says it is finished
            walkins.finish_sheet(s)
        else:
            s["summary"] = _state(s, None)
            walkins.save_sheet(s)
    except walkins.SheetError as exc:
        result["left"] = str(exc)
    except OSError:
        result["left"] = trouble or "This computer could not record where the sheet got to. Its appointment's number is above: keep it."
    log_lookup(f"walk-in:{job.get('id') or '?'}", "finished" if job.get("finished") else f"stopped at {(job.get('stopped') or {}).get('step', '?')}")
    return result


def _results(results: list[dict]) -> dict:
    return {"ok": True, "results": [{k: r[k] for k in ("number", "date", "finished", "sheet")} for r in results],
            "html": {"results": render_template("fragments/walkin_results.html", results=results, steps=walkins.STEPS, names=walkins.STEP_NAMES),
                     "queue": render_template("fragments/walkin_queue.html", sheets=_listed(), kept=walkins.kept_lines(), current="")}}


@bp.post("/walkin/create", endpoint="create")
def create():
    """Create every ready sheet in Boostlingo. Without "confirm" nothing is written: the answer says what would be."""
    data = request.get_json(silent=True) or {}
    try:
        ready, waiting = _ready()
        if not ready:
            return {"ok": False, "error": "No sheet is ready to create.", "code": "none"}, 400
        if data.get("confirm") is not True:
            return {"ok": True, "needs_confirm": True, "count": len(ready), "said": [_sentence(b) for _, b in ready],
                    "html": {"confirm": render_template("fragments/walkin_confirm.html", lines=[(s["name"], _sentence(b), b) for s, b in ready],
                                                        waiting=waiting, count=len(ready))}}
        results = []
        for s, b in ready:
            job, why = _job(s, b)
            if not job:
                results.append({"name": s["name"], "label": _what(b), "number": "", "date": "", "done": [], "said": {}, "finished": False, "dry": False,
                                "url": "", "sheet": s["id"], "file": "", "unsure": False, "left": "", "stopped": {"step": "create", "error": why}})
                continue
            s["job"] = job
            results.append(_run(s))
        return _results(results)
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502


@bp.post("/walkin/continue", endpoint="carry_on")
def carry_on():
    """Carry on with a sheet whose steps stopped, at the step that failed. With "number", the appointment found by hand
    after a create nobody could be sure of; with "not_there", the scheduler looked and it is not in Boostlingo. Both
    need "confirm", like every write."""
    s, data = _sheet_asked()
    if not s:
        return NO_SHEET
    job = s.get("job") or {}
    written = walkins.created_as(s["id"])
    if not job.get("payload") and written:      # its job was lost with its file: made again from the boxes, for the appointment written down
        try:
            b = _plan(s)
            job, why = _job(s, b) if b["query"] else (None, "Its boxes no longer say what to book")
        except BoostlingoError as exc:
            return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502
        if not job:
            return {"ok": False, "error": f"{why}. Its appointment is {written.get('number')}: finish it in Boostlingo.", "code": "details"}, 400
        job.update(id=written.get("id"), number=written.get("number"), date=b["date"], boostlingo_url=settings.appointment_url(written.get("number")))
        s["job"] = job
    if not job:
        return NO_SHEET
    if data.get("confirm") is not True:
        left = [walkins.STEP_NAMES[step] for step in walkins.STEPS if step not in job["done"]]
        return {"ok": True, "needs_confirm": True, "said": [f"{job['label']}: {', '.join(left)}"]}
    number = "".join(ch for ch in str(data.get("number") or "") if ch.isdigit())
    if number:
        walkins.found_it(job, number)
    elif data.get("not_there") is True:
        walkins.not_there(job)
    try:
        return _results([_run(s)])
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc), "code": "boostlingo"}, 502


@bp.post("/walkin/delete", endpoint="delete")
def delete():
    """Take a sheet out of the work folder (its file and boxes), or a finished sheet's line. Boostlingo is not touched."""
    data = request.get_json(silent=True) or {}
    if data.get("number"):
        walkins.forget_line(str(data["number"]))
        return {"ok": True}
    s, _ = _sheet_asked()
    if not s:
        return NO_SHEET
    try:
        walkins.remove_sheet(s["id"])
    except walkins.SheetError as exc:
        return {"ok": False, "error": str(exc), "code": "in_use"}, 409
    log_lookup("walk-in:delete", "a sheet")
    return {"ok": True}
