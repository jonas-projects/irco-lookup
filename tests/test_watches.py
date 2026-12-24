"""Watches: appointments followed until an event (an interpreter confirms, still unfilled, canceled), and what the page
offers then. The check reads Boostlingo only. Every person, number and address here is made up."""

from datetime import datetime, timezone
from urllib.parse import urlencode

import pytest

import fakes
from core import ids

CONFIRMED = {"id": 4242, "roleId": 5, "name": "Sam Sample", "status": {"id": 5, "name": "Confirmed"}}


def watch_file():
    import settings
    from core.store import read_list
    return read_list(settings.WATCH_FILE)


def row(boostlingo, appointment_id: int, **changes) -> dict:
    """An appointment in the fake's list, Jan 10 2030 10:00-11:00 Pacific, New with nobody on it."""
    r = fakes.list_row(appointment_id, 1000000000000 + appointment_id, "2030-01-10T18:00:00Z", "2030-01-10T19:00:00Z", **{"state": ids.NEW, **changes})
    boostlingo.day.append(r)
    return r


def test_a_saved_scheduling_call_is_watched_and_the_interpreter_who_confirms_gets_the_email(web, boostlingo):
    from test_scheduling_call import CALL_REQUEST, answer_invoice
    from test_new_appointment import paste_and_read
    query = urlencode([tuple(kv) for kv in paste_and_read(web, CALL_REQUEST)["query"]])
    answer_invoice(boostlingo, 800001)
    result, = web.post("/new/save", json={"query": query, "acknowledge": True}).get_json()["results"]
    assert "Watched until an interpreter confirms" in result["billing"]["said"]
    watch, = watch_file()
    assert (watch["appointment_id"], watch["kind"], watch["purpose"], watch["status"]) == (800001, "confirmed", "scheduling_call", "watching")

    # nobody yet: nothing changes
    assert web.post("/watches/check", json={}).get_json()["fired"] == 0
    # then someone confirms
    saved = boostlingo.day[-1]
    saved.update(state=ids.SCHEDULED, interpreters=[dict(CONFIRMED)])
    boostlingo.answer("GET", "/api/web/profile/profile-details/4242",
                      {"requiredName": "Sam Sample", "email": "interpreter1@example.org", "phoneMobile": "503-555-0103"})
    boostlingo.answer("GET", "/api/web/appointment/appointment", {"id": 800001, "description": CALL_REQUEST["description"]})
    writes_before = len(boostlingo.writes)

    checked = web.post("/watches/check", json={}).get_json()

    assert checked["fired"] == 1 and len(boostlingo.writes) == writes_before, "the check only reads"
    watch, = watch_file()
    assert watch["status"] == "fired" and watch["event"]["interpreter"]["email"] == "interpreter1@example.org"
    page = web.get("/watches").get_data(as_text=True)
    assert "Sam Sample confirmed it." in page and "interpreter1@example.org" in page and "Hi Sam," in page
    assert "Family Contact: 503-555-0102" in page and "_Instructions: Interpreter please call the family" in page
    assert "Requester/Provider:" not in page.split("Email the interpreter")[1], "the requester's line is not sent to the interpreter"
    assert "Set the interpreter&#39;s pay to 15 min" in page or "Set the interpreter's pay to 15 min" in page

    assert web.post("/watches/settle", json={"id": watch["id"], "status": "done"}).get_json()["ok"]
    assert watch_file()[0]["status"] == "done"
    assert "Nothing needs you" in web.get("/watches").get_data(as_text=True)


ODDS_ACCOUNT = "ODHS Developmental Disabilities (ODDS) (submit NTP)"


@pytest.mark.parametrize("start, remind", [
    ("2030-01-15T18:00:00Z", "2030-01-14T17:00:00Z"),   # a Tuesday: Monday 9:00 AM Pacific
    ("2030-01-14T18:00:00Z", "2030-01-11T17:00:00Z"),   # a Monday: the Friday before
])
def test_the_odds_form_reminder_comes_the_business_day_before(start, remind):
    from appointments.watches import odds_remind_at
    from core.timefmt import parse_utc
    assert odds_remind_at(parse_utc(start), now=datetime(2030, 1, 1, tzinfo=timezone.utc)) == remind
    assert odds_remind_at(parse_utc(start), now=datetime(2030, 1, 15, 2, tzinfo=timezone.utc)) == "2030-01-15T02:00:00Z", "too late: at once"


def test_saving_an_odds_booking_adds_the_form_to_watches_and_it_names_the_interpreter(app_module, web, boostlingo):
    from appointments.watches import check_watches
    from appointments.writes import save_all
    payload = {"clientCompanyId": 4337, "clientCompanyName": ODDS_ACCOUNT, "startTime": "2030-01-14T18:00:00Z", "endTime": "2030-01-14T19:00:00Z",
               "timezone": "America/Los_Angeles", "languageToId": 35, "subject": "In person for ODHS ODDS"}
    result, = save_all([payload], ["Mon Jan 14"])
    assert result["ok"] and "ODHS ODDS: on Watches from" in result["follow_up"]["said"]
    watch, = watch_file()
    assert (watch["kind"], watch["purpose"], watch["remind_at"]) == ("reminder", "odds_form", "2030-01-11T17:00:00Z")

    check_watches(now=datetime(2030, 1, 10, tzinfo=timezone.utc))
    assert watch_file()[0]["status"] == "watching", "not before the business day before"
    boostlingo.day[-1].update(state=ids.SCHEDULED, interpreters=[dict(CONFIRMED)])
    boostlingo.answer("GET", "/api/web/profile/profile-details/4242", {"requiredName": "Sam Sample", "email": "interpreter1@example.org"})
    check_watches(now=datetime(2030, 1, 11, 17, 1, tzinfo=timezone.utc))
    watch, = watch_file()
    assert watch["status"] == "fired" and watch["event"]["text"].startswith("Email Sam Sample the ODDS form.")
    page = web.get("/watches").get_data(as_text=True)
    assert "ODDS form for appointment" in page and "attach the ODDS form" in page and "Hi Sam," in page and "interpreter1@example.org" in page
    assert "pay to 15 min" not in page, "that is a scheduling call's"
    assert boostlingo.writes == [(boostlingo.SAVE_PATH, payload)], "only the save itself"


def test_an_odds_form_reminder_with_nobody_confirmed_or_canceled(app_module, web, boostlingo):
    from appointments.watches import check_watches, odds_watch
    open_one = odds_watch(row(boostlingo, 11, companyName=ODDS_ACCOUNT))
    canceled = odds_watch(row(boostlingo, 12, companyName=ODDS_ACCOUNT, state=ids.CANCELED))
    check_watches(now=datetime(2030, 1, 9, 18, tzinfo=timezone.utc))
    status = {w["id"]: (w["status"], w["event"]["text"]) for w in watch_file()}
    assert status[open_one["id"]][0] == "fired" and "nobody has confirmed yet" in status[open_one["id"]][1]
    assert status[canceled["id"]] == ("ended", "Canceled, so no ODDS form to send.")


def test_each_kind_fires_on_its_own_event_and_ends_otherwise(app_module, web, boostlingo):
    from appointments.watches import add_watch, check_watches
    unfilled = add_watch(row(boostlingo, 1, title="Unfilled one"), "unfilled", hours=24)
    canceled = add_watch(row(boostlingo, 2, state=ids.CANCELED), "canceled")
    confirm_canceled = add_watch(row(boostlingo, 3, state=ids.CANCELED), "confirmed")
    later = add_watch(row(boostlingo, 4, startTime="2030-02-10T18:00:00Z", endTime="2030-02-10T19:00:00Z"), "unfilled", hours=24)
    gone = add_watch({"id": 5, "accountUniqueId": 1000000000005, "startTime": "2030-01-10T18:00:00Z"}, "confirmed")

    check_watches(now=datetime(2030, 1, 9, 19, 0, tzinfo=timezone.utc))     # 23 hours before the first ones start

    status = {w["id"]: (w["status"], w.get("event", {}).get("text", "")) for w in watch_file()}
    assert status[unfilled["id"]][0] == "fired" and "Nobody has it yet" in status[unfilled["id"]][1]
    assert status[canceled["id"]] == ("fired", "The appointment was canceled.")
    assert status[confirm_canceled["id"]] == ("ended", "Canceled before anyone confirmed.")
    assert status[later["id"]] == ("watching", ""), "a month away: not yet"
    assert status[gone["id"]][0] == "ended" and "no longer lists" in status[gone["id"]][1]
    assert boostlingo.writes == []


def test_the_same_event_is_not_watched_twice(app_module, web, boostlingo):
    from appointments.watches import add_watch
    first = add_watch(row(boostlingo, 6), "confirmed")
    assert add_watch(row(boostlingo, 6), "confirmed")["id"] == first["id"] and len(watch_file()) == 1
    add_watch(row(boostlingo, 6), "canceled")
    assert len(watch_file()) == 2


def test_an_appointment_is_watched_from_the_page_and_stopped(web, boostlingo):
    r = row(boostlingo, 7)
    boostlingo.answer("GET", "/api/web/appointment/appointment", {**r, "subject": r["title"], "clientCompanyName": "Example Account"})

    added = web.post("/watches/add", json={"number": "1000000000007", "kind": "unfilled", "hours": "6", "note": "call the clinic if so"}).get_json()

    assert added["ok"] and "Watching 1000000000007" in added["said"]
    watch, = watch_file()
    assert (watch["kind"], watch["hours"], watch["note"], watch["account"]) == ("unfilled", 6.0, "call the clinic if so", "Example Account")
    page = web.get("/watches").get_data(as_text=True)
    assert "still unfilled before the start (6 hrs)" in page and "call the clinic if so" in page
    assert web.post("/watches/settle", json={"id": watch["id"], "status": "stopped"}).get_json()["ok"]
    assert watch_file()[0]["status"] == "stopped" and boostlingo.writes == []


@pytest.mark.parametrize("body, code", [
    ({"number": "", "kind": "confirmed"}, "no_number"),
    ({"number": "1000000000099", "kind": "sometime"}, "kind"),
    ({"number": "1000000000099", "kind": "unfilled", "hours": "a day"}, "hours"),
    ({"number": "1000000000099", "kind": "confirmed"}, "not_found"),
])
def test_a_watch_that_cannot_be_added_says_why(web, boostlingo, body, code):
    answer = web.post("/watches/add", json=body)
    assert answer.status_code in (400, 404) and answer.get_json()["code"] == code and watch_file() == []


def test_the_details_page_links_to_watch_it(web, boostlingo):
    r = row(boostlingo, 8)
    boostlingo.answer("GET", "/api/web/appointment/appointment", {**r, "subject": r["title"], "location": None, "consumer": None, "interpreters": []})
    boostlingo.answer("GET", f"/api/web/appointment/history/{r['id']}", {"history": []})
    page = web.get("/lookup?n=1000000000008").get_data(as_text=True)
    assert "/watches?n=1000000000008" in page
    assert "1000000000008" in web.get("/watches?n=1000000000008").get_data(as_text=True)


def test_a_scheduling_call_watched_by_hand_gets_its_follow_ups(app_module, web, boostlingo):
    from appointments.watches import add_watch
    from core.text import SCHEDULING_CALL_SUBJECT
    assert add_watch(row(boostlingo, 9, title=SCHEDULING_CALL_SUBJECT), "confirmed")["purpose"] == "scheduling_call"
    assert add_watch(row(boostlingo, 10, title=SCHEDULING_CALL_SUBJECT), "canceled")["purpose"] == ""
    assert add_watch(row(boostlingo, 11), "confirmed")["purpose"] == ""


def test_the_appointments_just_created_are_watched_from_the_new_appointment_page(web, boostlingo):
    """After saving, the New appointment page offers "Add to Watches" for what it created: one post, every number."""
    from test_new_appointment import REQUESTS, paste_and_read
    query = urlencode([tuple(kv) for kv in paste_and_read(web, REQUESTS["onsite_single"])["query"]])
    page = web.get("/new?" + query).get_data(as_text=True)
    assert 'id="save_watch"' in page and 'data-url="/watches/add"' in page and "Add to Watches" in page
    assert 'name="kind"' not in page.split('id="save_watch"')[1].split("</div>\n      </div>")[0], "kept out of the form's query"

    rows = {r["id"]: r for r in (row(boostlingo, 11), row(boostlingo, 12))}
    boostlingo.answer("GET", "/api/web/appointment/appointment",
                      lambda q, body: {**rows[q["appointmentId"]], "subject": rows[q["appointmentId"]]["title"], "clientCompanyName": "Example Account"})
    writes_before = len(boostlingo.writes)

    added = web.post("/watches/add", json={"numbers": ["1000000000011", "1000000000012"], "kind": "confirmed",
                                           "note": "email the requester"}).get_json()

    assert added["ok"] and added["said"] == "Watching 1000000000011 and 1000000000012 until an interpreter confirms."
    assert [(w["number"], w["kind"], w["note"]) for w in watch_file()] == [("1000000000011", "confirmed", "email the requester"),
                                                                           ("1000000000012", "confirmed", "email the requester")]
    assert len(boostlingo.writes) == writes_before


def test_one_wrong_number_adds_none_of_them(web, boostlingo):
    r = row(boostlingo, 13)
    boostlingo.answer("GET", "/api/web/appointment/appointment", {**r, "subject": r["title"]})
    answer = web.post("/watches/add", json={"numbers": ["1000000000013", "1000000000099"], "kind": "canceled"})
    assert answer.status_code == 404 and "1000000000099" in answer.get_json()["error"] and watch_file() == []


# --- a status change, and reminders ----------------------------------------------------------------

def test_a_status_change_fires_with_the_old_and_new_status(app_module, web, boostlingo):
    from appointments.watches import add_watch, check_watches
    r = row(boostlingo, 20, state=ids.BROADCASTED)
    watch = add_watch({**r, "appointmentStateName": "Broadcasted"}, "changed")
    assert (watch["state"], watch["state_name"]) == (ids.BROADCASTED, "Broadcasted")
    check_watches(now=datetime(2030, 1, 9, 12, 0, tzinfo=timezone.utc))
    assert watch_file()[0]["status"] == "watching", "the same status: nothing yet"
    r.update(state=ids.SCHEDULED)
    check_watches(now=datetime(2030, 1, 9, 12, 5, tzinfo=timezone.utc))
    fired, = watch_file()
    assert fired["status"] == "fired" and fired["event"]["text"] == "Its status changed: Broadcasted → Scheduled."
    assert boostlingo.writes == []


def test_a_reminder_fires_at_its_time_whatever_became_of_the_appointment(app_module, web, boostlingo):
    from appointments.watches import add_watch, check_watches
    reminder = add_watch(row(boostlingo, 21), "reminder", note="Requester asked for an update", remind_at="2030-01-08T17:00:00Z")
    gone = add_watch({"id": 22, "accountUniqueId": 1000000000022, "startTime": "2030-01-05T18:00:00Z"}, "reminder",
                     remind_at="2030-01-08T17:00:00Z")
    check_watches(now=datetime(2030, 1, 8, 16, 59, tzinfo=timezone.utc))
    assert {w["status"] for w in watch_file()} == {"watching"}, "not before its time, and a gone appointment does not end it"
    check_watches(now=datetime(2030, 1, 8, 17, 0, tzinfo=timezone.utc))
    status = {w["id"]: w for w in watch_file()}
    assert status[reminder["id"]]["status"] == "fired" and status[reminder["id"]]["event"]["text"] == "Your reminder. It is New now."
    assert status[gone["id"]]["status"] == "fired" and status[gone["id"]]["event"]["text"] == "Your reminder."
    page = web.get("/watches").get_data(as_text=True)
    assert "Requester asked for an update" in page and ">Reminder<" in page


def test_a_watch_with_a_reminder_fires_by_then_if_its_event_has_not_come(app_module, web, boostlingo):
    from appointments.watches import add_watch, check_watches
    add_watch(row(boostlingo, 23), "confirmed", remind_at="2030-01-08T17:00:00Z")
    check_watches(now=datetime(2030, 1, 8, 17, 30, tzinfo=timezone.utc))
    fired, = watch_file()
    assert fired["status"] == "fired" and fired["event"]["text"].startswith("Your reminder: nothing it was watched for has happened yet.")


def test_a_reminder_is_set_from_the_page_in_pacific_time_with_a_note_of_several_lines(web, boostlingo):
    r = row(boostlingo, 24)
    boostlingo.answer("GET", "/api/web/appointment/appointment", {**r, "subject": r["title"], "appointmentStateId": ids.NEW})

    added = web.post("/watches/add", json={"number": "1000000000024", "kind": "reminder", "remind_at": "2030-01-08T09:00",
                                           "note": "Another scheduler has it.\n\n  Write back to   the requester  "}).get_json()

    assert added["ok"] and added["said"] == "Reminder set for Tue, Jan 8, 2030 · 9:00 AM on 1000000000024."
    watch, = watch_file()
    assert watch["remind_at"] == "2030-01-08T17:00:00Z" and watch["note"] == "Another scheduler has it.\nWrite back to the requester"
    again = web.post("/watches/add", json={"number": "1000000000024", "kind": "reminder", "remind_at": "2030-01-09T09:00"}).get_json()
    assert again["ok"] and len(watch_file()) == 2, "a second reminder on the same appointment is its own"
    both = web.post("/watches/add", json={"number": "1000000000024", "kind": "confirmed", "remind_at": "2030-01-09T09:00"}).get_json()
    assert both["said"] == "Watching 1000000000024 until an interpreter confirms, with a reminder at Wed, Jan 9, 2030 · 9:00 AM if that hasn't happened by then."
    page = web.get("/watches").get_data(as_text=True)
    assert "Reminder: Wed, Jan 9, 2030 · 9:00 AM" in page and "a reminder only" in page and boostlingo.writes == []


@pytest.mark.parametrize("body", [
    {"number": "1000000000025", "kind": "reminder"},
    {"number": "1000000000025", "kind": "reminder", "remind_at": "2020-01-01T09:00"},
    {"number": "1000000000025", "kind": "confirmed", "remind_at": "next week"},
])
def test_a_reminder_without_a_good_time_is_refused(web, boostlingo, body):
    answer = web.post("/watches/add", json=body)
    assert answer.status_code == 400 and answer.get_json()["code"] == "remind_at" and watch_file() == []


# --- editing a watch -----------------------------------------------------------------------------------

def test_a_watchs_note_and_reminder_are_edited_from_the_page(web, boostlingo):
    from appointments.watches import add_watch
    watch = add_watch(row(boostlingo, 30), "confirmed", note="first note")
    page = web.get("/watches").get_data(as_text=True)
    assert "watch-edit-open" in page and 'maxlength="1000">first note</textarea>' in page

    saved = web.post("/watches/edit", json={"id": watch["id"], "note": "Requester wrote again.\nWrite back Thursday", "remind_at": "2030-01-08T09:00"}).get_json()

    assert saved == {"ok": True, "said": "Saved. Reminder at Tue, Jan 8, 2030 · 9:00 AM.", "status": "watching"}
    edited, = watch_file()
    assert (edited["note"], edited["remind_at"], edited["kind"]) == ("Requester wrote again.\nWrite back Thursday", "2030-01-08T17:00:00Z", "confirmed")
    assert 'value="2030-01-08T09:00"' in web.get("/watches").get_data(as_text=True), "the form shows the reminder in Pacific time"
    assert web.post("/watches/edit", json={"id": watch["id"], "note": "", "remind_at": ""}).get_json()["ok"]
    assert "remind_at" not in watch_file()[0] and watch_file()[0]["note"] == "" and boostlingo.writes == []


def test_a_reminder_that_came_up_is_put_off_to_a_later_time(app_module, web, boostlingo):
    from appointments.watches import add_watch, check_watches
    watch = add_watch(row(boostlingo, 31), "reminder", note="check for an update", remind_at="2026-01-05T17:00:00Z")
    confirmed = add_watch(row(boostlingo, 32, state=ids.SCHEDULED, interpreters=[dict(CONFIRMED)]), "confirmed")
    boostlingo.answer("GET", "/api/web/profile/profile-details/4242", {"requiredName": "Sam Sample"})
    check_watches(now=datetime(2026, 1, 5, 17, 1, tzinfo=timezone.utc))
    assert {w["status"] for w in watch_file()} == {"fired"}
    assert "Edit or remind me later" in web.get("/watches").get_data(as_text=True)

    same_time = web.post("/watches/edit", json={"id": watch["id"], "note": "no news yet", "remind_at": ""}).get_json()
    assert same_time["status"] == "fired", "a new note alone leaves it where it is"
    later = web.post("/watches/edit", json={"id": watch["id"], "note": "no news yet", "remind_at": "2030-01-09T09:00"}).get_json()

    assert later["said"] == "Put off until Wed, Jan 9, 2030 · 9:00 AM." and later["status"] == "watching"
    again = {w["id"]: w for w in watch_file()}[watch["id"]]
    assert again["status"] == "watching" and "event" not in again and again["note"] == "no news yet"
    kept = web.post("/watches/edit", json={"id": confirmed["id"], "note": "emailed them", "remind_at": "2030-01-09T09:00"}).get_json()
    assert kept["status"] == "fired", "a watch whose event came keeps it: only its note changes"
    assert "remind_at" not in {w["id"]: w for w in watch_file()}[confirmed["id"]]


@pytest.mark.parametrize("change, code", [
    ({"remind_at": "2020-01-01T09:00"}, "remind_at"),
    ({"remind_at": "soon"}, "remind_at"),
    ({"remind_at": ""}, "remind_at"),            # a reminder alone needs its time
    ({"id": "nothing-like-it"}, "not_found"),
])
def test_an_edit_that_cannot_be_saved_says_why(app_module, web, boostlingo, change, code):
    from appointments.watches import add_watch
    watch = add_watch(row(boostlingo, 33), "reminder", note="as it was", remind_at="2030-01-08T17:00:00Z")
    answer = web.post("/watches/edit", json={"id": watch["id"], "note": "changed", **change})
    assert answer.status_code in (400, 404) and answer.get_json()["code"] == code
    assert watch_file()[0]["note"] == "as it was" and watch_file()[0]["remind_at"] == "2030-01-08T17:00:00Z"
