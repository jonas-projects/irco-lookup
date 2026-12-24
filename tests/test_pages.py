"""Every page answers with the fake clients, and the app's own rules hold: it answers this computer only, a
GET changes nothing and starts nothing, and nothing is written to Boostlingo by looking.
"""

import re
from datetime import datetime

import pytest

import fakes

PAGES = ["/", "/email", "/find?from=requester1@example.org", "/find?q=Example", "/address?q=100+Example+St", "/day", "/day?date=2030-01-07", "/new", f"/new?account={fakes.ACCOUNT_ID}",
         "/save", "/saved", "/broadcasts", "/table", "/ohp", "/mchd", "/walkin", "/watches"]


@pytest.mark.parametrize("path", PAGES)
def test_the_page_answers(web, boostlingo, app_module, path):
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
    elsewhere = {"/intake", "/units"}      # not in every copy; opened by a test file of their own
    assert simple - not_pages - elsewhere <= {p.split("?")[0] for p in PAGES}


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


def test_only_a_possible_duplicate_brings_a_covered_booking_to_needs_attention(web, boostlingo):
    """Same person twice on one account: a team pair (titles citing each other's number) or the same person later that
    day is covered and fine; overlapping without being a pair is a possible duplicate, which needs a look."""
    def row(n, start, end, person, **changes):
        return fakes.list_row(800000 + n, 1000000000000 + n, f"2030-01-07T{start}:00Z", f"2030-01-07T{end}:00Z", state=5,
                              consumer={"consumerTypeId": 2, "firstName": person, "lastName": "Example", "phone": None, "fileId": None}, **changes)
    boostlingo.day = [row(1, "17:00", "18:00", "Client One", title="Team with 1000000000002"), row(2, "17:30", "18:30", "Client One"),
                      row(3, "17:00", "18:00", "Client Two"), row(4, "21:00", "22:00", "Client Two"),
                      row(5, "18:00", "19:00", "Client Three"), row(6, "18:15", "19:15", "Client Three")]
    lines = day_lines(web.get("/day?date=2030-01-07").get_data(as_text=True))
    assert [n for n, shown in lines.items() if shown] == ["1000000000005", "1000000000006"], lines
    active = web.get("/day?date=2030-01-07&show=active").get_data(as_text=True)
    assert active.count("Team booking</span>") == 2 and all(day_lines(active).values()), "the tag still shows, under Active"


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


@pytest.mark.parametrize("path", ["/new/save", "/new/paste", "/new/coverage", "/saved/subject", "/saved/broadcast", "/broadcasts/send", "/mchd/save"])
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
