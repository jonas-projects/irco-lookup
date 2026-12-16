"""Every page answers with the fake clients, and the app's own rules hold: it answers this computer only, a
GET changes nothing and starts nothing, and nothing is written to Boostlingo by looking.
"""

import re
import threading
from datetime import datetime

import pytest

import fakes

PAGES = ["/", "/email", "/find?from=requester1@example.org", "/find?q=Example", "/address?q=100+Example+St", "/day", "/day?date=2030-01-07", "/new", f"/new?account={fakes.ACCOUNT_ID}",
         "/save", "/saved", "/broadcasts", "/table", "/ohp", "/mchd", "/intake", "/units", "/watches"]


def has_route(app_module, path: str) -> bool:
    return any(rule.rule == path for rule in app_module.app.url_map.iter_rules())


@pytest.mark.parametrize("path", PAGES)
def test_the_page_answers(web, boostlingo, app_module, path):
    if not has_route(app_module, path.split("?")[0]):
        pytest.skip("this copy has no such page")     # the shared copy has no Intake
    answer = web.get(path)
    assert answer.status_code == 200, answer.get_data(as_text=True)[:300]
    page = answer.get_data(as_text=True)
    assert "<title>" in page and "IRCO lookup" in page
    assert boostlingo.writes == [], "opening a page must not write to Boostlingo"


def test_every_page_is_in_the_list_above(app_module):
    """A new page gets a line in PAGES, so it is opened by the tests too."""
    simple = {r.rule for r in app_module.app.url_map.iter_rules()
              if "GET" in r.methods and not r.arguments and r.endpoint != "static" and not r.rule.endswith(".json")}
    not_pages = {"/lookup", "/ohp/status", "/ohp/download"}      # they answer a question or hand out a file
    assert simple - not_pages <= {p.split("?")[0] for p in PAGES}


def test_the_day_view_lists_the_days_bookings(web, boostlingo):
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z"),
                      fakes.list_row(800002, 1000000000002, "2030-01-07T17:30:00Z", "2030-01-07T18:30:00Z", state=5,
                                     interpreters=[{"id": 1, "roleId": 4, "adminRole": None, "name": "Alex Example", "automaticallyAssigned": False,
                                                    "automaticallyScheduled": False, "status": 3, "isTrainer": False}])]
    page = web.get("/day?date=2030-01-07&show=active").get_data(as_text=True)
    assert "1000000000001" in page and "1000000000002" in page and fakes.ACCOUNT_NAME in page


def day_lines(page: str) -> dict[str, bool]:
    """The Day view's lines: booking number -> shown (True) or hidden by the filter (False). Every booking of the day
    is on the page; the filter hides the others, so the page's script can show them again without a reload."""
    return {m.group(1): " hidden" not in m.group(2) for m in re.finditer(r'<li class="line[^"]*" id="b-(\d+)"(.*?)>', page, re.S)}


def test_the_day_view_shows_what_needs_attention_unless_asked_for_more(web, boostlingo):
    """By default: no interpreter yet, or covered but flagged (here a 5 AM start). Not: covered and fine, or canceled."""
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z"),
                      fakes.list_row(800002, 1000000000002, "2030-01-07T17:30:00Z", "2030-01-07T18:30:00Z", state=5),
                      fakes.list_row(800003, 1000000000003, "2030-01-07T13:00:00Z", "2030-01-07T14:00:00Z", state=5),
                      fakes.list_row(800004, 1000000000004, "2030-01-07T13:00:00Z", "2030-01-07T14:00:00Z", state=8)]
    for path in ("/day?date=2030-01-07", "/day?date=2030-01-07&show=flagged"):   # the former Flagged filter is the same
        lines = day_lines(web.get(path).get_data(as_text=True))
        assert lines == {"1000000000001": True, "1000000000002": False, "1000000000003": True, "1000000000004": False}
    lines = day_lines(web.get("/day?date=2030-01-07&show=active").get_data(as_text=True))
    assert [n for n, shown in lines.items() if shown] == ["1000000000003", "1000000000001", "1000000000002"]   # by start time


def test_a_day_view_line_opens_its_panel_and_its_history_is_read_on_demand(web, boostlingo):
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z", state=3)]
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert '<template id="d-1000000000001">' in page and 'data-history="/day/history/800001.json"' in page
    assert not [p for p in boostlingo.paths_asked() if "/history/" in p]   # nothing read until the panel opens
    boostlingo.answer("GET", "/api/web/appointment/history/800001", {"history": [
        {"eventId": 1, "dateOccured": "2029-12-20T16:00:00Z", "userFullName": "Scheduler One"},
        {"eventId": 11, "dateOccured": "2029-12-20T16:00:01Z"}, {"eventId": 11, "dateOccured": "2029-12-20T16:00:02Z"},
        {"eventId": 17, "dateOccured": "2029-12-21T17:00:00Z"}]})
    answer = web.get("/day/history/800001.json", headers={"Sec-Fetch-Site": "same-origin"}).get_json()
    assert answer["ok"] is True
    html = answer["html"]["history"]
    assert "Created by Scheduler One" in html and "Invited 2 interpreters" in html and "Declined by one interpreter" in html
    assert "Fri, Dec 21, 2029, 9:00 AM" in html   # Pacific, with the year as it is not this one
    assert boostlingo.writes == []


def test_a_number_nobody_has_says_so(web, boostlingo):
    answer = web.get("/lookup?n=1000000000009")
    assert answer.status_code in (200, 404)
    assert boostlingo.writes == []


def test_a_look_up_is_logged_without_details(web):
    import settings
    web.get("/lookup?n=1000000000009")
    log = settings.LOG_FILE.read_text(encoding="utf-8")
    assert "1000000000009" in log and len(log.splitlines()) == 1


# --- who is answered ------------------------------------------------------------------------------

def test_another_computer_is_refused(web):
    assert web.get("/", environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403


def test_another_host_name_is_refused(web):
    assert web.get("/", headers={"Host": "irco.example.org"}).status_code == 403


@pytest.mark.parametrize("path", ["/new/save", "/new/paste", "/saved/subject", "/saved/broadcast", "/broadcasts/send", "/mchd/save"])
def test_a_post_from_another_site_is_refused(web, boostlingo, path):
    assert web.post(path, data={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert boostlingo.writes == []


@pytest.mark.parametrize("path", ["/", "/day", "/saved", "/new", "/new.json"])
def test_pages_that_only_show_take_no_post(web, path):
    assert web.post(path, data={}).status_code == 405


def test_the_headers_every_answer_carries(web):
    answer = web.get("/")
    policy = answer.headers["Content-Security-Policy"]
    assert "script-src 'self'" in policy and "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
    assert answer.headers["Cache-Control"] == "no-store"
    assert answer.headers["X-Frame-Options"] == "DENY" and answer.headers["Referrer-Policy"] == "no-referrer"


# --- opening the Intake page starts nothing --------------------------------------------------------

@pytest.fixture
def intake_with_work_waiting(app_module, monkeypatch):
    """The Intake page with one email not read yet and one requester-made appointment not reviewed yet."""
    if not has_route(app_module, "/intake"):
        pytest.skip("this copy has no Intake page")
    at = datetime(2030, 1, 7, 9, 0)
    email = {"id": "abc123", "subject": "Interpreter needed", "from_": "Requester One <requester1@example.org>", "received": "01/07/2030",
             "sender": "Requester One", "at": at, "when": "Jan 7", "snippet": "A made-up request", "reason": "a new request", "unread": "yes",
             "state": "", "action": "", "body": "A made-up request", "prepared": None}
    notice = {"id": "def456", "number": "1000000000003", "at": at, "when": "Jan 7", "received": "01/07/2030", "reason": "a requester's appointment",
              "review": None}
    started = []
    import pages.intake_todo as page
    monkeypatch.setattr(page, "_intake_ready", lambda: "")
    monkeypatch.setattr(page, "_intake_rows", lambda: (None, ["Message id", "Unread in inbox", "In inbox"], [dict(email)], [], [dict(notice)]))
    for name in ("_prepare_pending", "_review_created_pending", "intake_check", "_prepare"):
        monkeypatch.setattr(page, name, lambda *a, _name=name, **k: started.append(_name))
    return started


def test_opening_intake_starts_nothing(web, boostlingo, intake_with_work_waiting):
    threads = threading.active_count()
    for _ in range(2):                       # a load, then a reload
        answer = web.get("/intake")
        assert answer.status_code == 200
    page = answer.get_data(as_text=True)
    assert "Not read yet" in page and "Not reviewed yet" in page
    assert "Read at the next check, within 5 minutes" not in page, "this copy has the timed check off, and the page must say so"
    assert "The timed check is off in this copy" in page
    assert intake_with_work_waiting == [], f"a page load started: {intake_with_work_waiting}"
    assert threading.active_count() == threads, "a page load started a thread"
    assert boostlingo.asked == [] and boostlingo.writes == []


def test_a_row_being_read_right_now_says_so(web, app_module, intake_with_work_waiting):
    import pages.intake_todo as todo
    todo._preparing.add("abc123")
    todo._reviewing.add("1000000000003")
    try:
        page = web.get("/intake").get_data(as_text=True)
    finally:
        todo._preparing.discard("abc123")
        todo._reviewing.discard("1000000000003")
    assert "Preparing…" in page and "Claude is reviewing it" in page and "Not read yet" not in page.split("<main>")[-1].split("mail-open")[1]


# --- what the Intake page's To do list holds --------------------------------------------------------

@pytest.fixture
def intake_page_module(app_module):
    if not has_route(app_module, "/intake"):
        pytest.skip("this copy has no Intake page")
    import pages.intake_todo as page
    return page


def sheet_row(message_id: str, tags: str, unread: str = "yes", in_inbox: str | None = "yes", **more) -> dict:
    """One row of the Sheet as the page reads it. in_inbox=None is a Sheet without that column."""
    row = {"Message id": message_id, "Tags": tags, "Unread in inbox": unread, "Intake": "", "Action": "", "Reason": "ready",
           "From": "Requester One <requester1@example.org>", "Subject": "Interpreter needed", "Received": "01/07/2030 09:00:00",
           "Body": "A made-up request"}
    if in_inbox is not None:
        row["In inbox"] = in_inbox
    return {**row, **more}


def test_to_do_is_the_request_label_in_the_inbox_read_or_unread(intake_page_module):
    import intake_sheet
    label, name = intake_sheet.REQUEST_TAG, intake_sheet.OWNER
    rows = [sheet_row("a1", label),                                             # unread in the inbox
            sheet_row("a2", label, unread="no"),                                 # opened in Gmail, still in the inbox
            sheet_row("a3", f"Sam, {label.upper()} ", unread="no"),              # someone else's name beside it; case and spaces don't matter
            sheet_row("a4", name),                                               # a scheduler's name, but not the label
            sheet_row("a5", label, unread="no", in_inbox="no"),                  # archived or moved in Gmail
            sheet_row("a6", f"{name}, {label}", Intake="done"),                  # marked done on the page
            sheet_row("a7", label, From="no-reply.irco@interpretmanager.com"),   # Boostlingo's own notice, tagged for the record
            sheet_row("", label)]                                                # a row without a message id can't be acted on
    pending, done, created = intake_page_module._sort_rows(rows, {}, {}, datetime(2030, 1, 7, 12, 0))
    assert sorted(e["id"] for e in pending) == ["a1", "a2", "a3"]
    assert {e["id"]: e["action"] for e in done} == {"a5": "handled in the inbox", "a6": ""}
    assert created == []


def test_a_sheet_without_the_in_inbox_column_goes_by_unread(intake_page_module):
    """An older IntakeSheet.gs fills no "In inbox" column: then the list is what it was, the unread mail."""
    import intake_sheet
    label = intake_sheet.REQUEST_TAG
    rows = [sheet_row("b1", label, in_inbox=None), sheet_row("b2", label, unread="no", in_inbox=None),
            sheet_row("b3", label, in_inbox="")]                                 # the column is there, the script hasn't filled this row yet
    pending, done, _ = intake_page_module._sort_rows(rows, {}, {}, datetime(2030, 1, 7, 12, 0))
    assert sorted(e["id"] for e in pending) == ["b1", "b3"] and [e["id"] for e in done] == ["b2"]


def test_the_page_says_when_the_sheet_has_no_in_inbox_column(web, monkeypatch, intake_with_work_waiting):
    import pages.intake_todo as page
    note = 'The Sheet has no "In inbox" column yet'
    assert note not in web.get("/intake").get_data(as_text=True)
    monkeypatch.setattr(page, "_intake_rows", lambda: (None, ["Message id", "Unread in inbox"], [], [], []))
    assert note in web.get("/intake").get_data(as_text=True)


# --- what every page is built from -------------------------------------------------------------------

def test_no_template_carries_a_style_attribute():
    """The app's content-security policy blocks style attributes without a word, so a template must not rely on one."""
    from pathlib import Path
    templates = Path(__file__).resolve().parents[1] / "localapp" / "templates"
    offenders = [f"{p.name}:{n}" for p in sorted(templates.glob("*.html")) for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if " style=" in line]
    assert offenders == []


def test_the_stylesheet_has_no_stray_brace():
    """A closing brace with nothing open makes the browser drop the rule after it without a word. One left behind
    by a clean-up took the New appointment page's two columns away, so the preview fell below the form."""
    import re
    from pathlib import Path
    sheet = Path(__file__).resolve().parents[1] / "localapp" / "static" / "site.css"
    lines = re.sub(r"/\*.*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group(0)), sheet.read_text(encoding="utf-8"), flags=re.S).splitlines()
    depth, stray = 0, []
    for number, line in enumerate(lines, 1):
        for ch in line:
            if ch == "{":
                depth += 1
            elif ch == "}" and depth == 0:
                stray.append(number)
            elif ch == "}":
                depth -= 1
    assert stray == [], f"site.css: a closing brace with nothing open at line {stray}"
    assert depth == 0, "site.css: a block is never closed"
    css = "\n".join(lines)
    assert re.search(r"(?m)^\.nf-layout \{[^}]*grid-template-columns: minmax\(0, 1fr\) \d+px", css), "the form and its preview sit side by side"


def test_the_header_links_come_from_one_list(web, app_module):
    """NAV in app.py: single links, and two menus (Batch, History) that hold the rest."""
    routes = {rule.endpoint for rule in app_module.app.url_map.iter_rules()}
    here = []       # NAV as this copy shows it: a page it doesn't have is left out (the shared copy has no Intake), and a menu keeps the rest
    for label, endpoint, lit, pages in app_module.NAV:
        if pages:
            pages = tuple(p for p in pages if p[1] in routes)
            if pages:
                here.append((label, None, tuple(e for p in pages for e in p[2]), pages))
        elif endpoint in routes:
            here.append((label, endpoint, lit, ()))
    links = [page for entry in here for page in (entry[3] or (entry,))]
    assert [label for label, endpoint, lit, pages in here if pages] == ["Batch", "History"]
    assert [label for label, _, _, _ in links][:3] == ["Look up", "Day view", "New appointment"]
    for label, endpoint, lit, _ in links:
        assert endpoint in lit and set(lit) <= routes, f"{label} names a page that doesn't exist"

    page = web.get("/saved").get_data(as_text=True)
    for label, _, _, _ in links:
        assert f">{label}</a>" in page
    assert page.count('aria-current="page"') == 1 and 'aria-current="page">Saved</a>' in page
    assert page.count('<details class="menu has-current">') == 1, "the menu holding the current page is marked"
    assert 'aria-current' in web.get("/day").get_data(as_text=True) and "has-current" not in web.get("/day").get_data(as_text=True)


def test_the_page_header_macro(app_module):
    """The compact band every page starts with: title, a line of help, and actions when the page has some."""
    render = app_module.app.jinja_env.from_string
    plain = render('{% from "_ui.html" import page_header %}{{ page_header("Saved", "A line of help.") }}').render()
    assert "<h1>Saved</h1>" in plain and '<p class="lead">A line of help.</p>' in plain and 'class="actions"' not in plain
    with_actions = render('{% from "_ui.html" import page_header %}{% call page_header("Saved", kicker="History") %}<a class="btn">Go</a>{% endcall %}').render()
    assert '<div class="actions"><a class="btn">Go</a></div>' in with_actions and '<p class="kicker">History</p>' in with_actions
    escaped = render('{% from "_ui.html" import page_header %}{{ page_header(t) }}').render(t="<b>x</b>")
    assert "&lt;b&gt;x&lt;/b&gt;" in escaped, "a title is text, never markup"


def test_the_small_building_blocks(app_module):
    render = app_module.app.jinja_env.from_string
    out = render('{% from "_ui.html" import pill, state_pill, notice, fold, empty %}'
                 '{{ pill("12 to settle", "warn") }}|{{ state_pill(2, "New") }}|{{ state_pill(5, "Scheduled") }}|{{ state_pill(8, "Canceled") }}|'
                 '{{ notice("Saved.", "ok") }}|{{ notice("Not saved.", "bad") }}|{% call fold("More") %}<p>text</p>{% endcall %}|{{ empty("Nothing yet.") }}').render()
    parts = out.split("|")
    assert parts[0] == '<span class="pill warn">12 to settle</span>'
    assert parts[1] == '<span class="pill state-new">New</span>' and parts[2] == '<span class="pill state-scheduled">Scheduled</span>'
    assert parts[3] == '<span class="pill state-canceled">Canceled</span>'
    assert parts[4] == '<p class="notice ok">Saved.</p>' and parts[5] == '<p class="notice bad" role="alert">Not saved.</p>'
    assert "<summary>More</summary>" in parts[6] and "<p>text</p>" in parts[6] and parts[7] == '<p class="empty">Nothing yet.</p>'


def test_every_page_starts_with_the_compact_header(web, app_module):
    for path in PAGES:
        if not has_route(app_module, path.split("?")[0]):
            continue
        page = web.get(path).get_data(as_text=True)
        assert page.count('<section class="page-head">') == 1 and page.count("<h1>") == 1, path
        assert 'class="hero' not in page, path


def test_every_page_loads_the_shared_script_and_the_pill_knows_its_address(web):
    page = web.get("/").get_data(as_text=True)
    assert '<script type="module" src="/static/js/core.js"></script>' in page
    assert 'id="ht-pill" data-url="/mchd/healthtrio"' in page
    assert web.get("/static/js/core.js").status_code == 200 and web.get("/static/site.css").status_code == 200
    assert web.get("/static/healthtrio.js").status_code == 404, "the pill's old script is gone"


def test_the_template_filters(app_module):
    from datetime import date, datetime, timedelta
    render = app_module.app.jinja_env.from_string
    at = datetime(2026, 12, 4, 7, 25)
    assert render("{{ at | clock }}").render(at=at) == "7:25 AM"
    assert render("{{ at | day(today) }} / {{ at | day(later) }}").render(at=at, today=date(2026, 1, 1), later=date(2027, 1, 1)) == "Fri, Dec 4 / Fri, Dec 4, 2026"
    assert render("{{ 'PT1H15M' | duration }} / {{ span | duration }}").render(span=timedelta(minutes=90)) == "1 hr 15 min / 1 hr 30 min"
    assert render("{{ 1 | plural('booking') }}, {{ 2 | plural('booking') }}, {{ 0 | plural('copy', 'copies') }}").render() == "1 booking, 2 bookings, 0 copies"
    assert render("{{ nothing | clock }}{{ nothing | day }}").render(nothing=None) == ""


# --- New appointment: the numbers a requester gave before ---------------------------------------------

def test_the_numbers_a_requester_gave_before(web, boostlingo):
    """Read from the phone question on their latest appointments: the latest first, one entry a number however it
    was written, and nothing that isn't a phone number."""
    answers = {800004: "see email", 800003: "503-555-0101", 800002: "(503) 555-0101", 800001: "971-555-0102 x4", 800005: "503-555-0177"}

    def record(q, body):   # one appointment's own record: the form's questions with their answers
        return {"id": q["appointmentId"], "customForm": {"fieldPolicyId": 1, "fields": [
            {"fieldId": 1307, "label": "Requester Tel #", "value": answers[q["appointmentId"]]},
            {"fieldId": 9230, "label": "Meeting Link", "value": "503-555-0199"}]}}
    boostlingo.answer("GET", "/api/web/appointment/appointment", record)
    boostlingo.day = [fakes.list_row(800001, 1000000000001, "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z"),
                      fakes.list_row(800003, 1000000000003, "2030-01-09T17:00:00Z", "2030-01-09T18:00:00Z"),
                      fakes.list_row(800002, 1000000000002, "2030-01-08T17:00:00Z", "2030-01-08T18:00:00Z"),
                      fakes.list_row(800004, 1000000000004, "2030-01-10T17:00:00Z", "2030-01-10T18:00:00Z"),
                      fakes.list_row(800005, 1000000000005, "2030-01-11T17:00:00Z", "2030-01-11T18:00:00Z", clientId=999999)]   # someone else's
    answer = web.get("/new/requester-phones.json", query_string={"account": fakes.ACCOUNT_ID, "requester": fakes.REQUESTER["id"]})
    assert answer.status_code == 200, answer.get_data(as_text=True)[:300]
    found = answer.get_json()
    assert found["looked_at"] == 4, "the other requester's appointment is not read"
    assert [(p["number"], p["times"]) for p in found["phones"]] == [("503-555-0101", 2), ("971-555-0102 x4", 1)]
    assert found["phones"][0]["last"] == "Wed, Jan 9, 2030" and found["phones"][1]["last"] == "Mon, Jan 7, 2030"
    assert boostlingo.writes == []


def test_no_requester_no_lookup(web, boostlingo):
    before = len(boostlingo.asked)
    assert web.get("/new/requester-phones.json", query_string={"account": fakes.ACCOUNT_ID}).get_json() == {"phones": [], "looked_at": 0}
    assert len(boostlingo.asked) == before, "nothing is read from Boostlingo until a requester is chosen"


def test_the_form_has_a_phone_box_and_a_unit_box(web):
    page = web.get(f"/new?account={fakes.ACCOUNT_ID}").get_data(as_text=True)
    assert 'type="tel"' in page and 'name="cf_1307"' in page and 'id="past_phones"' in page
    assert "Apt/Suite/Room #" in page and "/new/requester-phones.json" in page


# --- the email telling a requester their appointment was broadcast --------------------------------------

REVIEWED = {"id": 900003, "rules": 0, "created_by": "Requester One", "error": "", "skip": "", "issues": [], "travel": None, "language": None,
            "record": {"number": "1000000000003", "requester": "Requester One", "requester_email": "requester1@example.org",
                       "language_to": "Spanish", "date": "2030-01-09", "start": "9:00 AM", "end": "10:00 AM", "mode": "onsite",
                       "subject": "In person for a meeting | Requested: Sam | No Reminder Call Needed"},
            "review": {"subject": "In person for a meeting | Requested: Sam | No Reminder Call Needed", "description": "", "summary": "a meeting",
                       "changes": [], "flags": [], "email": None, "subject_same": True, "description_same": True}}


@pytest.mark.parametrize("broadcast", [None, {"sent": 1, "names": ["Sam Sample"], "requested": "Sam"}])
def test_a_reviewed_requester_appointment_carries_the_broadcast_email(web, monkeypatch, intake_page_module, broadcast):
    entry = {**REVIEWED, "broadcast": broadcast}
    notice = {"id": "def456", "number": "1000000000003", "at": datetime(2030, 1, 7, 9, 0), "when": "Jan 7", "received": "01/07/2030",
              "reason": "a requester's appointment", "review": entry, "confirm": intake_page_module._confirmation(entry)}
    monkeypatch.setattr(intake_page_module, "_intake_ready", lambda: "")
    monkeypatch.setattr(intake_page_module, "_intake_rows", lambda: (None, ["Message id", "In inbox"], [], [], [notice]))
    page = web.get("/intake").get_data(as_text=True)
    box = page.split('class="mail-draft confirm-draft"')[1].split("</div>\n      </div>")[0]
    assert "Tell the requester it was broadcast" in box and "requester1@example.org" in box
    assert "offered it to the interpreter you requested" in box, "the subject names Sam, so the broadcast went to Sam only"
    assert box.lstrip().split(">")[0].endswith("hidden") is (broadcast is None), "shown once broadcast, hidden until then"


def test_broadcasting_a_requester_appointment_answers_with_the_email(web, boostlingo, monkeypatch, intake_page_module):
    import created_review
    created_review.update("1000000000003", **{**REVIEWED, "rules": created_review.RULES_VERSION})
    monkeypatch.setattr(boostlingo, "appointment", lambda _id: {"subject": REVIEWED["record"]["subject"]})
    monkeypatch.setattr(intake_page_module, "broadcast_if_new", lambda _id, _why, requested: ({"ok": True, "sent": 1, "names": ["Sam Sample"]}, 200))
    answer = web.post("/intake/created/broadcast", data={"id": "1000000000003"}).get_json()
    assert answer["ok"] and answer["email"]["to"] == "requester1@example.org"
    assert answer["email"]["body"].startswith("Hi Requester,\n\nWe have received your request for a Spanish interpreter on Wednesday, January 9")
    assert created_review.load()["1000000000003"]["broadcast"]["requested"] == "Sam"
    assert boostlingo.writes == []


# --- ASL requests have their own process and stay off the Intake page ------------------------------------

def test_asl_requests_appear_nowhere_on_the_intake_page(intake_page_module):
    import intake_sheet
    label = intake_sheet.REQUEST_TAG
    asl_request = {"request": {"language_to": "American Sign Language (ASL)"}}
    rows = [sheet_row("e1", label),                                                           # a spoken-language request
            sheet_row("e2", label, Reason="ASL request: left for a person (score 0.91)"),     # the judgment said so, and someone tagged it anyway
            sheet_row("e3", label, Subject="ASL interpreter needed Jan 9"),
            sheet_row("e4", label, Subject="Sign Language interpreter request", Intake="done"),
            sheet_row("e5", label),                                                           # prepared: Claude read ASL out of it
            sheet_row("e6", label, Body="Spanish, Jan 9.\n\nFree sign language interpreters are available on request."),
            sheet_row("n1", "", Subject="1000000000004 - Created", From="no-reply.irco@interpretmanager.com"),
            sheet_row("n2", "", Subject="1000000000005 - Created", From="no-reply.irco@interpretmanager.com")]
    reviews = {"1000000000004": {"record": {"language_to": "Certified Deaf Interpreter (CDI)"}, "review": None},   # reviewed before the rule
               "1000000000005": {"record": {"language_to": "Spanish"}, "review": None}}
    pending, done, created = intake_page_module._sort_rows(rows, {"e5": asl_request}, reviews, datetime(2030, 1, 7, 12, 0))
    assert sorted(e["id"] for e in pending) == ["e1", "e6"], "a footer offering sign language interpreters isn't an ASL request"
    assert done == []
    assert [c["number"] for c in created] == ["1000000000005"]


def test_a_requester_made_asl_appointment_is_not_reviewed(web, monkeypatch, intake_page_module):
    import created_review
    import intake_llm

    class Client:
        def find_appointment(self, number): return {"id": 900004, "timezone": "America/Los_Angeles"}
        def history(self, _id): return [{"eventId": 1, "userFullName": "Requester One"}]
        def dictionaries(self): return {}

    monkeypatch.setattr(created_review, "record_of", lambda a, d: {"language_to": "American Sign Language (ASL)", "mode": "onsite"})
    monkeypatch.setattr(intake_llm, "review_created", lambda *a, **k: pytest.fail("Claude was asked about an ASL appointment"))
    entry = created_review.review("1000000000004", Client(), "")
    assert entry["asl"] and "ASL requests have their own process" in entry["skip"] and entry["review"] is None


def test_a_requester_created_notice_gets_the_created_tag_once(monkeypatch, intake_page_module):
    """Every notice the Created list keeps gets the created tag in the Sheet (the Apps Script adds the owner beside it);
    one the review takes off the list (a scheduler's) does not, and one that has it already isn't written again."""
    import intake_sheet
    import created_review
    page = intake_page_module
    tag = intake_sheet.CREATED_TAG
    notice = lambda mid, number, tags="", review=None: {"id": mid, "number": number, "tags": tags, "review": review}   # noqa: E731
    created = [notice("n1", "1000000000001"),                                      # not reviewed yet; a requester's
               notice("n2", "1000000000002"),                                      # not reviewed yet; a scheduler's
               notice("n3", "1000000000003", tags="Sam", review={"review": {}}),    # reviewed before the tag existed
               notice("n4", "1000000000004", tags=f"{tag}, Jonas", review={"review": {}})]   # tagged already
    monkeypatch.setattr(page, "_intake_rows", lambda: ("ws", ["Message id", "Tags", "Intake"], [], [], created))
    monkeypatch.setattr(created_review, "review",
                        lambda number, *a: {"skip": "created by a scheduler"} if number == "1000000000002" else {"created_by": "Requester One"})
    writes = []
    monkeypatch.setattr(intake_sheet, "write_owned", lambda ws, headers, updates: writes.append(updates) or len(updates))

    assert page._review_created_pending() == 2

    assert writes == [{"n2": {"Intake": "done"}}, {"n1": {"Tags": tag}, "n3": {"Tags": f"Sam, {tag}"}}]


def test_a_requester_made_telephonic_booking_gets_the_call_line_whatever_claude_wrote(web, boostlingo, monkeypatch, intake_page_module):
    """A telephonic booking is the interpreter calling the requester: the review puts "Interpreter please call requester
    at ... upon start time" in the proposed subject and description even when Claude's answer leaves it out, and the
    review is stored under the current rules (an older one is reviewed again)."""
    import created_review
    import intake_llm
    from core import ids
    row = fakes.list_row(5100, 1000000000051, "2030-01-10T18:00:00Z", "2030-01-10T19:00:00Z", state=ids.NEW, translationTypeId=3,
                         title="Phone call about services")
    boostlingo.day.append(row)
    boostlingo.answer("GET", "/api/web/appointment/appointment",
                      {**row, "subject": row["title"], "description": "Requester: Requester One", "clientCompanyName": fakes.ACCOUNT_NAME,
                       "clientRequiredName": "Requester One", "clientPhoneNumber": "5035550101", "consumer": None, "location": None})
    boostlingo.answer("GET", "/api/web/appointment/history/5100",
                      {"history": [{"eventId": 1, "userFullName": "Requester One", "dateOccured": "2030-01-02T17:00:00Z"}]})
    answer = intake_llm.Review(subject="Telephonic for a call about services | Reminder Call Needed 1 day before meeting",
                               description="Requester: Requester One", reminder_call="Needed", travel_zone="not on site", large_group="",
                               changes=[], flags=[], summary="Spanish, telephonic", reply_subject="", reply="")
    monkeypatch.setattr(intake_llm, "review_created", lambda *a: answer)

    entry = created_review.review("1000000000051", boostlingo, "")

    proposal = entry["review"]
    line = "Interpreter please call requester at 503-555-0101 upon start time"
    assert proposal["subject"] == f"Telephonic for a call about services | {line} | Reminder Call Needed 1 day before meeting"
    assert proposal["description"] == f"Requester: Requester One 503-555-0101\n{line}"
    assert entry["rules"] == created_review.RULES_VERSION and boostlingo.writes == []


def test_the_rules_say_a_telephonic_job_needs_no_dial_in_or_client_phone(intake_page_module):
    """Most requester-made telephonic bookings have no client phone because the interpreter calls the requester:
    the review must not flag that or ask for a dial-in."""
    import intake_llm
    for prompt in (intake_llm.REVIEW_SYSTEM, intake_llm.SYSTEM):
        assert "a virtual or telephonic job with no link or dial-in" not in prompt
        assert "a telephonic job with no dial-in only when the email says the interpreter is to dial in" in prompt
        assert "never on a telephonic job where the interpreter calls the requester" in prompt
    assert "a missing dial-in or a missing client or family phone number is normal there" in intake_llm.REVIEW_SYSTEM


@pytest.mark.parametrize("consumer_phone, description, keeps_tag", [
    (None, "Requester: Requester One", False),                                          # nobody to call: no tag
    ("5035550109", "Requester: Requester One", True),                                   # the consumer's phone in Boostlingo
    (None, "Requester: Requester One\nFamily Contact: 503-555-0109", True),              # a family number in the description
])
def test_an_in_person_booking_keeps_the_reminder_tag_only_with_a_client_phone(web, boostlingo, monkeypatch, intake_page_module,
                                                                              consumer_phone, description, keeps_tag):
    """An in-person appointment a requester made with no phone number for the client or family gets no "Reminder Call
    Needed" in the proposed subject, whatever Claude wrote: there is nobody to make the call to."""
    import created_review
    import intake_llm
    from core import ids
    row = fakes.list_row(5200, 1000000000052, "2030-01-10T18:00:00Z", "2030-01-10T19:00:00Z", state=ids.NEW,
                         title="Client appointment")
    boostlingo.day.append(row)
    boostlingo.answer("GET", "/api/web/appointment/appointment",
                      {**row, "subject": row["title"], "description": "Requester: Requester One", "clientCompanyName": fakes.ACCOUNT_NAME,
                       "clientRequiredName": "Requester One", "clientPhoneNumber": "5035550101",
                       "consumer": {"firstName": "Client", "lastName": "One", "phone": consumer_phone}, "location": None})
    boostlingo.answer("GET", "/api/web/appointment/history/5200",
                      {"history": [{"eventId": 1, "userFullName": "Requester One", "dateOccured": "2030-01-02T17:00:00Z"}]})
    answer = intake_llm.Review(subject="In person at Example Clinic for a client appointment | Reminder Call Needed 1 day before meeting",
                               description=description, reminder_call="Needed", travel_zone="Portland", large_group="",
                               changes=[], flags=[], summary="Spanish, in person", reply_subject="", reply="")
    monkeypatch.setattr(intake_llm, "review_created", lambda *a: answer)

    proposal = created_review.review("1000000000052", boostlingo, "")["review"]

    tagged = "In person at Example Clinic for a client appointment | Reminder Call Needed 1 day before meeting"
    assert proposal["subject"] == (tagged if keeps_tag else "In person at Example Clinic for a client appointment")
    assert any("no reminder tag" in c for c in proposal["changes"]) != keeps_tag
    assert boostlingo.writes == []


@pytest.mark.parametrize("location, unit", [
    ({"addressLine1": "100 Example St #12", "addressLine2": None, "city": "Portland", "state": "OR", "zipCode": "97201"}, "#12"),
    ({"addressLine1": "100 Example St Apt 12", "addressLine2": "", "city": "Portland", "state": "OR", "zipCode": "97201"}, "Apt 12"),
    ({"addressLine1": "100 Example St #12", "addressLine2": "Apt 12", "city": "Portland", "state": "OR", "zipCode": "97201"}, ""),  # the box has it
    ({"addressLine1": "100 Example St", "addressLine2": None, "city": "Portland", "state": "OR", "zipCode": "97201"}, ""),
])
def test_a_unit_in_a_requester_made_street_address_is_proposed_for_the_suite_box(web, boostlingo, monkeypatch, intake_page_module,
                                                                                   location, unit):
    """A requester who types the unit into the street line leaves Boostlingo's Apt/Suite/Room # box (the address's
    second line) empty, and interpreters look for it there: the review proposes it for that box."""
    import created_review
    import intake_llm
    from core import ids
    row = fakes.list_row(5300, 1000000000053, "2030-01-10T18:00:00Z", "2030-01-10T19:00:00Z", state=ids.NEW, title="Client appointment")
    boostlingo.day.append(row)
    boostlingo.answer("GET", "/api/web/appointment/appointment",
                      {**row, "subject": row["title"], "description": "Requester: Requester One", "clientCompanyName": fakes.ACCOUNT_NAME,
                       "clientRequiredName": "Requester One", "clientPhoneNumber": "5035550101", "consumer": None, "location": location})
    boostlingo.answer("GET", "/api/web/appointment/history/5300",
                      {"history": [{"eventId": 1, "userFullName": "Requester One", "dateOccured": "2030-01-02T17:00:00Z"}]})
    answer = intake_llm.Review(subject="In person at a home for a client appointment | No Reminder Call Needed", description="Requester: Requester One",
                               reminder_call="Not needed (per requester)", travel_zone="not on site", large_group="", changes=[], flags=[],
                               summary="Spanish, in person", reply_subject="", reply="")
    monkeypatch.setattr(intake_llm, "review_created", lambda *a: answer)

    proposal = created_review.review("1000000000053", boostlingo, "")["review"]

    assert proposal["unit"] == unit
    assert any("Apt/Suite/Room #" in c for c in proposal["changes"]) == bool(unit)
    assert boostlingo.writes == []


def test_applying_the_unit_writes_the_second_address_line_only(web, boostlingo, intake_page_module):
    """"Apply unit" on a requester-made appointment puts the unit in the address's second line, as the Missing units
    page does, and the row remembers it was applied."""
    import created_review
    from test_missing_units import serve
    serve(boostlingo)
    created_review.update("1000000000001", id=800001, record={"mode": "onsite", "subject": "In person for a visit"},
                          review={"subject": "In person for a visit", "subject_same": True, "description": "", "description_same": True,
                                  "unit": "#12", "changes": [], "flags": []})

    res = web.post("/intake/created/apply", data={"id": "1000000000001", "field": "unit", "value": " #12 "})

    assert res.status_code == 200 and res.get_json()["ok"], res.get_json()
    assert [p["location"]["addressLine2"] for _, p in boostlingo.writes] == ["#12"]
    entry = created_review.load()["1000000000001"]
    assert entry["record"]["unit"] == "#12" and "unit" in entry["applied"]


@pytest.mark.parametrize("applied", [None, {"unit": "2030-01-07T17:00:00+00:00"}])
def test_a_row_with_a_unit_proposal_offers_apply_unit(web, monkeypatch, intake_page_module, applied):
    entry = {**REVIEWED, "applied": applied, "review": {**REVIEWED["review"], "unit": "#12"}}
    notice = {"id": "def457", "number": "1000000000003", "at": datetime(2030, 1, 7, 9, 0), "when": "Jan 7", "received": "01/07/2030",
              "reason": "a requester's appointment", "review": entry, "confirm": intake_page_module._confirmation(entry)}
    monkeypatch.setattr(intake_page_module, "_intake_ready", lambda: "")
    monkeypatch.setattr(intake_page_module, "_intake_rows", lambda: (None, ["Message id", "In inbox"], [], [], [notice]))
    page = web.get("/intake").get_data(as_text=True)
    assert "Apt/Suite/Room #" in page
    assert ('name="field" value="unit"' in page and 'value="#12"' in page and "1 to apply" in page) is (applied is None)
